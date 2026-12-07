"""Tier 2: local 3D FEM with FEniCSx/DOLFINx (PETSc Krylov solvers with hypre preconditioners).

Physics (reused and cleaned from the J1 trials ``fenicsx/run_loop3d.py`` and ``fenicsx-uloop/run_uloop.py``):

* **Magnetostatics** (A formulation, first-order Nedelec edge elements, CG + hypre AMS with the discrete
  gradient and the edge constant vectors): ``curl(1/mu0 curl A) [+ eps A] = J``, ``n x A = 0`` on the outer box
  (and on odd symmetry planes). Loop ``L = 2 W / I^2`` from the magnetic energy (gauge independent). ``H`` at a
  point is the mean of ``curl A / mu0`` over a ball around it (mean-value property of a harmonic field; the J1
  trial showed raw point values swing +-4.5 % while the ball average stays within +-0.5 %).
* **DC conduction** in the copper (P1 Lagrange on the copper submesh, CG + BoomerAMG): current density,
  resistance and IR drop; its current density is the source of the magnetostatic step for board regions.
* **Electrostatics** (P1 Lagrange, CG + BoomerAMG): peak |E| in a board region for given net potentials
  (:mod:`pcb_em_sim.solvers.fem3d_region`).

Second-order Nedelec with AMS segfaulted in the trial, so first order is used with mesh refinement near the
copper and a two/three-mesh Richardson estimate. DOLFINx JIT needs the environment's compiler on ``PATH``:
:func:`pcb_em_sim.env.import_dolfinx` arranges that and raises a clear error when DOLFINx is missing (pip-only
installs).
"""
from __future__ import annotations

import math
import time
from typing import Callable

import numpy as np

from ..constants import MU0
from ..env import import_dolfinx


def versions() -> str:
    """``DOLFINx 0.11.0 + PETSc 3.x + gmsh 4.x`` of this environment."""
    dolfinx = import_dolfinx()
    import gmsh
    from petsc4py import PETSc
    return (f"DOLFINx {dolfinx.__version__} + PETSc {'.'.join(map(str, PETSc.Sys.getVersion()))} + "
            f"gmsh {gmsh.__version__}")


SOLVER = "DOLFINx (FEniCSx) N1curl + PETSc CG/hypre AMS"


# ---------------------------------------------------------------------------------------------
# generic magnetostatic solve
# ---------------------------------------------------------------------------------------------
def magnetostatic(msh, J, dirichlet_facets: np.ndarray, *, eps_gauge: float = 0.0, rtol: float = 1e-10) -> dict:
    """Solve curl(1/mu0 curl A) + eps A = J with n x A = 0 on the given facets. Returns A, energy and stats."""
    import_dolfinx()
    import ufl
    from dolfinx import fem
    from dolfinx.fem.petsc import LinearProblem, discrete_gradient

    V = fem.functionspace(msh, ("N1curl", 1))
    A, v = ufl.TrialFunction(V), ufl.TestFunction(V)
    a = (1 / MU0) * ufl.inner(ufl.curl(A), ufl.curl(v)) * ufl.dx
    if eps_gauge:
        a = a + eps_gauge * ufl.inner(A, v) * ufl.dx
    msh.topology.create_connectivity(2, 3)
    bc = fem.dirichletbc(fem.Function(V), fem.locate_dofs_topological(V, 2, dirichlet_facets))
    prob = LinearProblem(a, ufl.inner(J, v) * ufl.dx, bcs=[bc], petsc_options_prefix=f"pcbem_mag{id(msh)}_",
                         petsc_options={"ksp_type": "cg", "ksp_rtol": rtol, "pc_type": "hypre",
                                        "pc_hypre_type": "ams", "ksp_max_it": 3000})
    pc = prob.solver.getPC()
    G = discrete_gradient(fem.functionspace(msh, ("Lagrange", 1)), V)
    G.assemble()
    pc.setHYPREDiscreteGradient(G)
    cv = []
    for k in range(3):
        c = fem.Function(V)
        c.interpolate(lambda x, k=k: np.vstack([np.full(x.shape[1], 1.0 if i == k else 0.0) for i in range(3)]))
        cv.append(c.x.petsc_vec)
    pc.setHYPRESetEdgeConstantVectors(*cv)
    if not eps_gauge:
        pc.setHYPRESetBetaPoissonMatrix(None)
    t0 = time.perf_counter()
    Ah = prob.solve()
    ts = time.perf_counter() - t0
    its = prob.solver.getIterationNumber()
    reason = prob.solver.getConvergedReason()
    W2 = fem.assemble_scalar(fem.form((1 / MU0) * ufl.inner(ufl.curl(Ah), ufl.curl(Ah)) * ufl.dx))
    return {"A": Ah, "two_W": float(W2), "dofs": int(V.dofmap.index_map.size_global), "iterations": int(its),
            "converged_reason": int(reason), "t_solve_s": ts,
            "cells": int(msh.topology.index_map(3).size_global)}


def ball_average_curl(msh, Ah, point, radius: float) -> np.ndarray:
    """Mean of curl A over the cells whose midpoints lie within ``radius`` of ``point`` (B in T)."""
    import ufl
    from dolfinx import fem
    from dolfinx import mesh as dmesh
    nloc = msh.topology.index_map(3).size_local
    mids = dmesh.compute_midpoints(msh, 3, np.arange(nloc, dtype=np.int32))
    sel = np.flatnonzero(np.linalg.norm(mids - np.asarray(point), axis=1) < radius).astype(np.int32)
    if len(sel) == 0:
        return np.full(3, np.nan)
    tags = dmesh.meshtags(msh, 3, sel, np.ones(len(sel), dtype=np.int32))
    dxb = ufl.Measure("dx", domain=msh, subdomain_data=tags)
    vol = fem.assemble_scalar(fem.form(fem.Constant(msh, 1.0) * dxb(1)))
    return np.array([fem.assemble_scalar(fem.form(ufl.curl(Ah)[k] * dxb(1))) / vol for k in range(3)])


def _facets_where(msh, pred: Callable[[np.ndarray], np.ndarray]) -> np.ndarray:
    from dolfinx import mesh as dmesh
    msh.topology.create_connectivity(2, 3)
    return dmesh.locate_entities_boundary(msh, 2, pred)


# ---------------------------------------------------------------------------------------------
# V5a: rectangular loop of round wire (octant model)
# ---------------------------------------------------------------------------------------------
def wire_loop_inductance(a: float, b: float, r: float, *, scale: float = 1.0, box: float = 0.1,
                         probe_z: float | None = None, ball: float = 1.5e-3, threads: int = 4) -> dict:
    """DC loop inductance of a rectangular loop (centre line a x b) of round wire radius r by 3D magnetostatics.

    The loop's two mirror planes and its own plane are symmetry planes, so one octant is meshed:
    ``n x A = 0`` on x = 0 and y = 0 (the current crosses them), natural ``n x H = 0`` on z = 0 (the current lies in
    it) and ``n x A = 0`` on the outer faces of a ``box``-sized cube. The wire is built from two mitred cylinders
    (45-degree mitre at the corner) with uniform J along each, which is exactly divergence free, so no gauge term
    is needed. ``L = 8 (1/mu0) int_octant |curl A|^2`` for 1 A. Optionally H at (0, 0, probe_z) by ball average.
    """
    dolfinx = import_dolfinx()
    import gmsh
    from dolfinx.io import gmsh as gmshio
    from mpi4py import MPI
    from dolfinx import fem

    t0 = time.perf_counter()
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("General.NumThreads", threads)
        gmsh.model.add("v5a_octant")
        occ = gmsh.model.occ
        ao, ai, bo, bi = a / 2 + r, a / 2 - r, b / 2 + r, b / 2 - r
        # top side (y = b/2, current -x), right side (x = a/2, current +y); mitre quads in xy
        quads = {"top": [(0.0, bo), (0.0, bi), (ai, bi), (ao, bo)],
                 "right": [(ao, 0.0), (ao, bo), (ai, bi), (ai, 0.0)]}
        cyl = {"top": occ.addCylinder(0.0, b / 2, 0.0, ao + r, 0, 0, r),
               "right": occ.addCylinder(a / 2, 0.0, 0.0, 0, bo + r, 0, r)}
        pieces = {}
        for name, q in quads.items():
            pts = [occ.addPoint(x, y, 0.0) for x, y in q]
            lines = [occ.addLine(pts[i], pts[(i + 1) % 4]) for i in range(4)]
            surf = occ.addPlaneSurface([occ.addCurveLoop(lines)])
            ext = occ.extrude([(2, surf)], 0, 0, 2 * r)
            prism = [e for e in ext if e[0] == 3][0]
            out, _ = occ.intersect([(3, cyl[name])], [prism])
            pieces[name] = out[0][1]
        probe = []
        if probe_z is not None:
            probe = [(0, occ.addPoint(0.0, 0.0, probe_z))]
        dom = occ.addBox(0, 0, 0, box, box, box)
        out, omap = occ.fragment([(3, dom)], [(3, pieces["top"]), (3, pieces["right"])] + probe)
        occ.synchronize()
        top_t = [t for d, t in omap[1]]
        right_t = [t for d, t in omap[2]]
        air = [t for d, t in gmsh.model.getEntities(3) if t not in top_t + right_t]
        gmsh.model.addPhysicalGroup(3, top_t, 1)
        gmsh.model.addPhysicalGroup(3, right_t, 2)
        gmsh.model.addPhysicalGroup(3, air, 3)
        wire_s = [t for d, t in gmsh.model.getBoundary([(3, t) for t in top_t + right_t], oriented=False,
                                                       combined=False)]
        f = gmsh.model.mesh.field
        d1 = f.add("Distance")
        f.setNumbers(d1, "SurfacesList", wire_s)
        f.setNumber(d1, "Sampling", 40)
        t1 = f.add("Threshold")
        f.setNumber(t1, "InField", d1)
        f.setNumber(t1, "SizeMin", 0.5 * r * scale)
        f.setNumber(t1, "SizeMax", 12e-3 * scale)
        f.setNumber(t1, "DistMin", 0.5 * r)
        f.setNumber(t1, "DistMax", 0.6 * box)
        fields = [t1]
        if probe:
            d2 = f.add("Distance")
            f.setNumbers(d2, "PointsList", [probe[0][1]])
            t2 = f.add("Threshold")
            f.setNumber(t2, "InField", d2)
            f.setNumber(t2, "SizeMin", 0.4e-3 * scale)
            f.setNumber(t2, "SizeMax", 12e-3 * scale)
            f.setNumber(t2, "DistMin", 1.5 * ball)
            f.setNumber(t2, "DistMax", 30e-3)
            fields.append(t2)
        mn = f.add("Min")
        f.setNumbers(mn, "FieldsList", fields)
        f.setAsBackgroundMesh(mn)
        for opt in ("Mesh.MeshSizeExtendFromBoundary", "Mesh.MeshSizeFromPoints", "Mesh.MeshSizeFromCurvature"):
            gmsh.option.setNumber(opt, 0)
        gmsh.option.setNumber("Mesh.Algorithm3D", 10)
        gmsh.model.mesh.generate(3)
        data = gmshio.model_to_mesh(gmsh.model, MPI.COMM_SELF, 0, gdim=3)
    finally:
        gmsh.finalize()
    t_mesh = time.perf_counter() - t0
    msh, ct = data.mesh, data.cell_tags
    DG = fem.functionspace(msh, ("DG", 0, (3,)))
    J = fem.Function(DG)
    arr = J.x.array.reshape(-1, 3)
    J0 = 1.0 / (math.pi * r * r)
    arr[ct.find(1)] = (-J0, 0.0, 0.0)
    arr[ct.find(2)] = (0.0, J0, 0.0)
    J.x.scatter_forward()
    tol = 1e-9 * box
    facets = _facets_where(msh, lambda x: (np.abs(x[0]) < tol) | (np.abs(x[1]) < tol) | (np.abs(x[0] - box) < tol)
                           | (np.abs(x[1] - box) < tol) | (np.abs(x[2] - box) < tol))
    # faceted cylinder walls are not exactly parallel to J: a tiny mass (gauge) term absorbs the discrete divergence
    res = magnetostatic(msh, J, facets, eps_gauge=1e-6 / (MU0 * (10e-3) ** 2))
    out = {"L": 8.0 * res["two_W"], "dofs_octant": res["dofs"], "cells_octant": res["cells"],
           "iterations": res["iterations"], "converged_reason": res["converged_reason"],
           "h_min_m": 0.5 * r * scale, "t_mesh_s": t_mesh, "t_solve_s": res["t_solve_s"],
           "runtime_s": time.perf_counter() - t0, "dolfinx": dolfinx.__version__}
    if probe_z is not None:
        Bv = ball_average_curl(msh, res["A"], (0.0, 0.0, probe_z), ball)
        out["H_probe"] = (Bv / MU0).tolist()
    return out


# ---------------------------------------------------------------------------------------------
# board regions (analyse --refine): see pcb_em_sim.solvers.fem3d_region
# ---------------------------------------------------------------------------------------------
def refine_loop(board, loop, *, bbox=None, profile: str = "smoke", body_height: float | None = None,
                voltages: dict | None = None, map_height: float | None = 1e-3, maps_dir=None) -> dict:
    """Tier-2 refinement of a board hot loop in a cut region (L_dc, R_dc, |J|, IR drop, peak |E|, |H| map,
    two-level convergence). Implemented in :func:`pcb_em_sim.solvers.fem3d_region.refine_loop`."""
    from .fem3d_region import refine_loop as _refine
    return _refine(board, loop, bbox=bbox, profile=profile, body_height=body_height, voltages=voltages,
                   map_height=map_height, maps_dir=maps_dir)
