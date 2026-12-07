"""Tier 2: local 3D FEM with FEniCSx/DOLFINx (gmsh meshes, PETSc Krylov solvers with hypre preconditioners).

Physics (reused and cleaned from the J1 trials ``fenicsx/run_loop3d.py`` and ``fenicsx-uloop/run_uloop.py``):

* **Magnetostatics** (A formulation, first-order Nedelec edge elements, CG + hypre AMS with the discrete
  gradient and the edge constant vectors): ``curl(1/mu0 curl A) [+ eps A] = J``, ``n x A = 0`` on the outer box
  (and on odd symmetry planes). Loop ``L = 2 W / I^2`` from the magnetic energy (gauge independent). ``H`` at a
  point is the mean of ``curl A / mu0`` over a ball around it (mean-value property of a harmonic field; the J1
  trial showed raw point values swing +-4.5 % while the ball average stays within +-0.5 %).
* **DC conduction** in the copper (P1 Lagrange on the copper submesh, CG + BoomerAMG): current density,
  resistance and IR drop; its current density is the source of the magnetostatic step for board regions.
* **Electrostatics** (P2 Lagrange, CG + BoomerAMG): peak |E| at copper corners for clearance checks.

Second-order Nedelec with AMS segfaulted in the trial, so first order is used with mesh refinement near the
copper and a two/three-mesh Richardson estimate. DOLFINx JIT needs the environment's compiler on ``PATH``:
:func:`pcb_em_sim.env.import_dolfinx` arranges that and raises a clear error when DOLFINx is missing (pip-only
installs).
"""
from __future__ import annotations

import math
import os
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


def _generate_3d(gmsh) -> str:
    """Generate the 3D mesh with HXT; fall back to Delaunay, then to the frontal mesher, on failure (thin copper
    and many small features occasionally defeat one of them). Returns the mesher used."""
    last = None
    for algo, name in ((10, "HXT"), (1, "Delaunay"), (4, "Frontal")):
        try:
            gmsh.option.setNumber("Mesh.Algorithm3D", algo)
            gmsh.model.mesh.clear()
            gmsh.model.mesh.generate(3)
            return name
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"tier 2: gmsh could not mesh the region ({last})")


# ---------------------------------------------------------------------------------------------
# board regions (analyse --refine)
# ---------------------------------------------------------------------------------------------


#: region mesh settings: in-plane cell size at copper edges / largest in-plane copper cell / air growth
REGION_PROFILES = {"smoke": {"h_min": 0.4e-3, "h_max": 2.0e-3, "growth": 1.7},
                   "full": {"h_min": 0.2e-3, "h_max": 1.0e-3, "growth": 1.5}}


def _grow(a: float, b: float, h0: float, growth: float, h_cap: float) -> list[float]:
    """Points from a towards b (exclusive of a, inclusive of b) with sizes growing from h0 by ``growth``."""
    out, x, h, sgn = [], a, h0, 1.0 if b > a else -1.0
    while abs(b - x) > 1.5 * h:
        x += sgn * h
        out.append(x)
        h = min(h * growth, h_cap)
    out.append(b)
    return out


def _hex_mesh(xl: np.ndarray, yl: np.ndarray, zl: np.ndarray):
    """DOLFINx hexahedral mesh of a tensor grid (lexicographic vertex order of Basix hexahedra)."""
    import basix.ufl
    import ufl
    from dolfinx import mesh as dmesh
    from mpi4py import MPI
    nx, ny, nz = len(xl), len(yl), len(zl)
    X, Y, Z = np.meshgrid(xl, yl, zl, indexing="ij")
    pts = np.column_stack([X.ravel(), Y.ravel(), Z.ravel()])
    vid = np.arange(nx * ny * nz).reshape(nx, ny, nz)
    v = [vid[:-1, :-1, :-1], vid[1:, :-1, :-1], vid[:-1, 1:, :-1], vid[1:, 1:, :-1],
         vid[:-1, :-1, 1:], vid[1:, :-1, 1:], vid[:-1, 1:, 1:], vid[1:, 1:, 1:]]
    cells = np.stack([c.ravel() for c in v], axis=1).astype(np.int64)
    el = ufl.Mesh(basix.ufl.element("Lagrange", "hexahedron", 1, shape=(3,)))
    msh = dmesh.create_mesh(MPI.COMM_SELF, cells, el, pts)
    return msh, cells


def refine_loop(board, loop, *, bbox: tuple[float, float, float, float] | None = None, profile: str = "smoke",
                body_height: float | None = None) -> dict:
    """Tier-2 DC loop inductance and resistance of a board hot loop in a cut region (DOLFINx 3D FEM).

    Region: ``bbox`` (default: the loop's pads) grown by a margin of 3 x the board thickness; the copper of the
    loop's nets inside it (all layers, real thickness), the via barrels (columns of equal cross-section and
    barrel conductance), and the port component and closed switches as the same post + bridge bodies as tier 1,
    in graded air extending one region size beyond it. Mesh: a graded tensor-product hexahedral grid with lines
    on every copper edge, pad, via and copper surface (Manhattan copper exact, other edges within one edge cell;
    gmsh/OCC booleans on real pours with hundreds of features proved fragile, see the J5 notes).
    Step 1: DC conduction in copper + vias + switches (Q1, CG + BoomerAMG), V = 1 / 0 on the port pads -> R, J
    for 1 A. Step 2: the port body carries the 1 A back (own conduction solve). Step 3: magnetostatics on the
    whole box (first-order Nedelec on hexahedra, CG + hypre AMS, tiny mass gauge), ``L = 2 W / I^2``.
    """
    dolfinx = import_dolfinx()
    import shapely
    import ufl
    from dolfinx import fem
    from dolfinx import mesh as dmesh
    from dolfinx.fem.petsc import LinearProblem
    from shapely.geometry import box as sbox

    from .peec_board import BODY_HEIGHT_M, VIA_PLATING_M, _edge_keys, _pad_poly, _side_layer, graded_lines, \
        loop_window
    from .sheet_dc import _board_layer_names, _copper_z

    body_height = BODY_HEIGHT_M if body_height is None else body_height
    prof = REGION_PROFILES.get(profile, REGION_PROFILES["smoke"])
    t0 = time.perf_counter()
    stack = board.thickness_m or 1.6e-3
    margin = 3 * stack
    if bbox is None:
        bbox = loop_window(board, loop, side_min=0.0, side_max=0.0, margin=0.0)
    R = (bbox[0] - margin, bbox[1] - margin, bbox[2] + margin, bbox[3] + margin)
    Rg = sbox(*R)
    size = max(R[2] - R[0], R[3] - R[1])
    nets = list(loop.nets)
    for ref, *pads in [loop.port] + list(loop.shorts):
        for n in pads:
            net = board.pad(ref, n).net
            if net and net not in nets:
                nets.append(net)
    zt = _copper_z(board)
    zlay = {lay: (-(zt.get(lay, (0.0, 35e-6))[0] or 0.0), zt.get(lay, (0.0, 35e-6))[1] or 35e-6)
            for lay in board.copper_layer_names}
    zs_all = [v[0] for v in zlay.values()]
    zmid = 0.5 * (max(zs_all) + min(zs_all))
    # ---- geometry in the region
    copper = {}
    for lay in board.copper_layer_names:
        geo = board.net_geometry(lay)
        for net in nets:
            g = geo.get(net)
            if g is not None and not g.is_empty:
                g = g.intersection(Rg)
                if not g.is_empty:
                    copper[(lay, net)] = g
    vias = []
    for net in nets:
        for v in board.vias_of_net(net):
            if Rg.contains(shapely.Point(*v.at)):
                ls = [l for l in _board_layer_names(board, v.layers) if (l, net) in copper]
                if len(ls) >= 2:
                    vias.append((v.at[0], v.at[1], v.drill, ls, net))
        for p in board.pads_of_net(net):
            if p.kind == "thru_hole" and p.drill and p.drill[0] > 0 and Rg.contains(shapely.Point(*p.at)):
                ls = [l for l in _board_layer_names(board, p.layers) if (l, net) in copper]
                if len(ls) >= 2:
                    vias.append((p.at[0], p.at[1], min(p.drill), ls, net))
    bodies = []                                   # (role, layer, sgn, surf, rect_a, rect_b, name_a, name_b)
    for role, (ref, a, b) in [("port", loop.port)] + [("short", sh) for sh in loop.shorts]:
        lay = _side_layer(board, ref)
        z, t = zlay[lay]
        sgn = 1.0 if z >= zmid else -1.0
        pa, pb = _pad_poly(board.pad(ref, a)), _pad_poly(board.pad(ref, b))
        bodies.append((role, lay, sgn, z + sgn * t / 2, pa, pb, f"{ref}.{a}", f"{ref}.{b}"))
    # ---- grid lines
    tol = prof["h_min"] / 2
    # grid lines on the forward-path copper (every net but the one with the largest area, normally the return
    # plane, which the cells follow), the body pads and the vias
    area: dict[str, float] = {}
    for (lay, net), g in copper.items():
        area[net] = area.get(net, 0.0) + g.area
    ret = max(area, key=area.get) if area else None
    fwd = [g.simplify(prof["h_max"] / 2, preserve_topology=False) for (lay, net), g in copper.items() if net != ret]
    kx, ky = _edge_keys(fwd + [b_[4].envelope for b_ in bodies] + [b_[5].envelope for b_ in bodies], tol)
    for b_ in bodies:                              # bridge edges
        for pp in (b_[4], b_[5]):
            c = pp.centroid
            kx.append(c.x)
            ky.append(c.y)
    xin = graded_lines(kx, R[0], R[2], prof["h_min"], prof["h_max"], 1.6)
    yin = graded_lines(ky, R[1], R[3], prof["h_min"], prof["h_max"], 1.6)
    hx_air = 8 * prof["h_max"]
    xl = np.array(_grow(R[0], R[0] - size, xin[1] - xin[0], prof["growth"], hx_air)[::-1] + list(xin)
                  + _grow(R[2], R[2] + size, xin[-1] - xin[-2], prof["growth"], hx_air))
    yl = np.array(_grow(R[1], R[1] - size, yin[1] - yin[0], prof["growth"], hx_air)[::-1] + list(yin)
                  + _grow(R[3], R[3] + size, yin[-1] - yin[-2], prof["growth"], hx_air))
    xl, yl = np.unique(xl), np.unique(yl)
    # z: one cell through each copper layer, the body posts/bridge, graded dielectric and air
    zk = []
    for lay, (z, t) in zlay.items():
        zk += [z - t / 2, z + t / 2]
    for b_ in bodies:
        zk += [b_[3] + b_[2] * body_height, b_[3] + b_[2] * (body_height + 0.1e-3)]
    zk = np.unique(np.round(zk, 9))
    zin = [zk[0]]
    for za, zb in zip(zk[:-1], zk[1:]):
        g = zb - za
        n = max(1, int(math.ceil(g / max(prof["h_min"], 1e-9))))
        zin += list(za + g * np.arange(1, n + 1) / n)
    hz0 = prof["h_min"]
    zl = np.unique(np.array(_grow(zin[0], zin[0] - size, hz0, prof["growth"], hx_air)[::-1] + list(zin)
                            + _grow(zin[-1], zin[-1] + size, hz0, prof["growth"], hx_air)))
    msh, cells = _hex_mesh(xl, yl, zl)
    nx, ny, nz = len(xl) - 1, len(yl) - 1, len(zl) - 1
    cx, cy, cz = (xl[:-1] + xl[1:]) / 2, (yl[:-1] + yl[1:]) / 2, (zl[:-1] + zl[1:]) / 2
    # ---- classify cells: 0 air, 10+i copper of layer i, 2 via, 3 switch body, 4 port body
    role = np.zeros((nx, ny, nz), np.int32)
    CX, CY = np.meshgrid(cx, cy, indexing="ij")
    lay_tag = {lay: 10 + i for i, lay in enumerate(board.copper_layer_names)}
    net_id = {n: i + 1 for i, n in enumerate(sorted(nets, key=lambda n: area.get(n, 0.0)))}   # return net last
    n_sep = 0
    ids_by_layer = {}
    for lay in board.copper_layer_names:
        z, t = zlay[lay]
        ids = np.zeros(CX.shape, np.int32)
        ids_by_layer[lay] = ids
        for (l2, net), g in copper.items():
            if l2 == lay:
                ids[shapely.contains_xy(g, CX, CY) & (ids == 0)] = net_id[net]
        # cells of different nets must not touch (a shared face would conduct): where they do, the cell of the
        # larger-area net (normally the return plane) becomes a gap; the clearance grows to at most one cell
        for _ in range(2):
            bad = np.zeros(CX.shape, bool)
            for a_, b_ in (((slice(None, -1), slice(None)), (slice(1, None), slice(None))),
                           ((slice(None), slice(None, -1)), (slice(None), slice(1, None)))):
                A, B = ids[a_], ids[b_]
                clash = (A > 0) & (B > 0) & (A != B)
                ba = np.zeros(CX.shape, bool)
                ba[a_] |= clash & (A > B)
                ba[b_] |= clash & (B > A)
                bad |= ba
            n_sep += int(bad.sum())
            ids[bad] = 0
        ks = np.flatnonzero((cz > z - t / 2) & (cz < z + t / 2))
        for k in ks:
            role[:, :, k][ids > 0] = lay_tag[lay]
    n_antipad = 0
    for x, y, d, ls, vnet in vias:
        r = (d / 2 + VIA_PLATING_M) * math.sqrt(math.pi) / 2
        zz = [zlay[l][0] for l in ls]
        m2 = (np.abs(CX - x) < r) & (np.abs(CY - y) < r)
        if not m2.any():                                 # via narrower than the cells: its column of cells
            i = int(np.clip(np.searchsorted(xl, x) - 1, 0, len(cx) - 1))
            j = int(np.clip(np.searchsorted(yl, y) - 1, 0, len(cy) - 1))
            m2 = np.zeros(CX.shape, bool)
            m2[i, j] = True
        tl = max(zlay[l][1] for l in ls)
        # antipads: copper of other nets on the layers the barrel passes is cleared around the column (and one
        # cell beyond), otherwise an unresolved antipad would short the via into e.g. the ground plane
        dil = m2.copy()
        dil[1:, :] |= m2[:-1, :]
        dil[:-1, :] |= m2[1:, :]
        dil[:, 1:] |= m2[:, :-1]
        dil[:, :-1] |= m2[:, 1:]
        for lay2, (z2, t2) in zlay.items():
            if not (min(zz) - tl / 2 <= z2 <= max(zz) + tl / 2):
                continue
            lid = ids_by_layer[lay2]
            clear = dil & (lid > 0) & (lid != net_id[vnet])
            if clear.any():
                n_antipad += int(clear.sum())
                lid[clear] = 0
                for k in np.flatnonzero((cz > z2 - t2 / 2) & (cz < z2 + t2 / 2)):
                    role[:, :, k][clear] = 0
        ks = np.flatnonzero((cz > min(zz) - tl / 2) & (cz < max(zz) + tl / 2))    # through the drill hole too
        for k in ks:
            sl = role[:, :, k]
            sl[m2 & (sl == 0)] = 2
    for rl, lay, sgn, surf, pa, pb, na, nb in bodies:
        code = 4 if rl == "port" else 3
        lo, hi = sorted([surf, surf + sgn * body_height])
        ks = np.flatnonzero((cz > lo) & (cz < hi))
        for pp in (pa, pb):
            m2 = shapely.contains_xy(pp, CX, CY)
            for k in ks:
                sl = role[:, :, k]
                sl[m2 & (sl == 0)] = code
        ca, cb = pa.centroid, pb.centroid
        ba, bb = pa.bounds, pb.bounds
        wbr = max(min(ba[2] - ba[0], ba[3] - ba[1], bb[2] - bb[0], bb[3] - bb[1]), 0.2e-3)
        bridge = shapely.LineString([(ca.x, ca.y), (cb.x, cb.y)]).buffer(wbr / 2, cap_style="flat").union(
            pa.intersection(pb.convex_hull)).union(shapely.Point(ca.x, ca.y).buffer(wbr / 2)).union(
            shapely.Point(cb.x, cb.y).buffer(wbr / 2))
        blo, bhi = sorted([surf + sgn * body_height, surf + sgn * (body_height + 0.1e-3)])
        m2 = shapely.contains_xy(bridge, CX, CY)
        for k in np.flatnonzero((cz > blo) & (cz < bhi)):
            sl = role[:, :, k]
            sl[m2 & (sl == 0)] = code
    flat = role.ravel()                                  # same (i, j, k) ordering as the cells array
    if os.environ.get("PCBEM_FEM3D_DEBUG"):
        print("grid", nx, ny, nz, nx * ny * nz, "t", time.perf_counter() - t0, flush=True)
        from scipy import ndimage
        lab, nl = ndimage.label((role >= 10) | (role == 2) | (role == 3))
        print("components", nl, "port cells", int((role == 4).sum()), "short cells", int((role == 3).sum()),
              "via cells", int((role == 2).sum()))
        for rl, lay, sgn, surf, pa, pb, na, nb in bodies:
            for nm, pp in ((na, pa), (nb, pb)):
                c = pp.centroid
                i = int(np.searchsorted(xl, c.x) - 1); j = int(np.searchsorted(yl, c.y) - 1)
                k = int(np.searchsorted(zl, surf - sgn * 1e-6) - 1)
                print(rl, nm, "role below", role[i, j, k], "label", lab[i, j, k], "role above",
                      role[i, j, int(np.searchsorted(zl, surf + sgn * 1e-6) - 1)])
    ncells = len(flat)
    t_mesh = time.perf_counter() - t0
    sigma_cu = 1.0 / 1.72e-8
    # ---- step 1: DC conduction
    # map dolfinx cell numbering -> our (i, j, k) numbering through the original cell index
    orig = msh.topology.original_cell_index
    role_d0 = flat[orig]
    cond = np.flatnonzero((role_d0 >= 10) | (role_d0 == 2) | (role_d0 == 3)).astype(np.int32)
    sub, emap, _, _ = dmesh.create_submesh(msh, 3, cond)
    nsub = sub.topology.index_map(3).size_local
    parent = emap.sub_topology_to_topology(np.arange(nsub, dtype=np.int32), False)
    sig_orig = np.zeros(ncells)
    sig_orig[flat >= 10] = sigma_cu
    via_area = None
    for x, y, d, ls, _ in vias[:1]:
        r_in = d / 2
        via_area = (math.pi * ((r_in + VIA_PLATING_M) ** 2 - r_in ** 2), math.pi * (r_in + VIA_PLATING_M) ** 2)
    sig_orig[flat == 2] = sigma_cu * ((via_area[0] / via_area[1]) if via_area else 1.0)
    via_cell_note = ("vias: columns of the cells they fall in (or a square of the barrel's outer area when the "
                     "grid resolves it), conductivity scaled by barrel area / solid area")
    sig_orig[flat == 3] = sigma_cu * 1e3
    role_d = flat[orig]                                  # role per dolfinx cell
    sig_d = sig_orig[orig]
    if not np.any(role_d == 4):
        raise RuntimeError("tier 2: the port body is not resolved by the region grid")
    S0 = fem.functionspace(sub, ("DG", 0))
    sig = fem.Function(S0)
    sig.x.array[:nsub] = sig_d[parent]
    Vs = fem.functionspace(sub, ("Lagrange", 1))
    (_, plays, psgn, psurf, ppa, ppb, _, _) = bodies[0]
    ztol = 1e-9

    def on_pad(poly, z):
        def pred(x):
            return (np.abs(x[2] - z) < ztol) & shapely.contains_xy(poly.buffer(1e-7), x[0], x[1])
        return pred

    d_hi = fem.locate_dofs_geometrical(Vs, on_pad(ppa, psurf))
    d_lo = fem.locate_dofs_geometrical(Vs, on_pad(ppb, psurf))
    if len(d_hi) < 1 or len(d_lo) < 1:
        raise RuntimeError(f"tier 2: port pads not found in the region mesh ({len(d_hi)}, {len(d_lo)} nodes)")
    one, zero = fem.Function(Vs), fem.Function(Vs)
    one.x.array[:] = 1.0
    u, v = ufl.TrialFunction(Vs), ufl.TestFunction(Vs)
    prob = LinearProblem(sig * ufl.inner(ufl.grad(u), ufl.grad(v)) * ufl.dx,
                         ufl.inner(fem.Function(Vs), v) * ufl.dx,
                         bcs=[fem.dirichletbc(one, d_hi), fem.dirichletbc(zero, d_lo)],
                         petsc_options_prefix=f"pcbem_cond{id(sub)}_",
                         petsc_options={"ksp_type": "cg", "ksp_rtol": 1e-12, "pc_type": "hypre",
                                        "pc_hypre_type": "boomeramg", "ksp_max_it": 5000})
    Vh = prob.solve()
    cond_its = prob.solver.getIterationNumber()
    P = fem.assemble_scalar(fem.form(sig * ufl.inner(ufl.grad(Vh), ufl.grad(Vh)) * ufl.dx))
    R_dc = 1.0 / P
    if os.environ.get("PCBEM_FEM3D_DEBUG"):
        print("cond dbg", len(d_hi), len(d_lo), float(Vh.x.array.min()), float(Vh.x.array.max()),
              float(sig.x.array.min()), float(sig.x.array.max()), nsub, psurf, flush=True)
    D3 = fem.functionspace(sub, ("DG", 0, (3,)))
    Js = fem.Function(D3)
    Js.interpolate(fem.Expression(-sig * ufl.grad(Vh) / P, D3.element.interpolation_points))
    DG = fem.functionspace(msh, ("DG", 0, (3,)))
    J = fem.Function(DG)
    arr = J.x.array.reshape(-1, 3)
    arr[parent] = Js.x.array.reshape(-1, 3)[:nsub]
    # ---- step 2: port body carries 1 A from the minus pad back to the plus pad
    pcells = np.flatnonzero(role_d == 4).astype(np.int32)
    psub, pmap, _, _ = dmesh.create_submesh(msh, 3, pcells)
    npsub = psub.topology.index_map(3).size_local
    pparent = pmap.sub_topology_to_topology(np.arange(npsub, dtype=np.int32), False)
    Vp = fem.functionspace(psub, ("Lagrange", 1))
    e_hi = fem.locate_dofs_geometrical(Vp, on_pad(ppb, psurf))
    e_lo = fem.locate_dofs_geometrical(Vp, on_pad(ppa, psurf))
    onep, zerop = fem.Function(Vp), fem.Function(Vp)
    onep.x.array[:] = 1.0
    up, vp = ufl.TrialFunction(Vp), ufl.TestFunction(Vp)
    probp = LinearProblem(ufl.inner(ufl.grad(up), ufl.grad(vp)) * ufl.dx, ufl.inner(fem.Function(Vp), vp) * ufl.dx,
                          bcs=[fem.dirichletbc(onep, e_hi), fem.dirichletbc(zerop, e_lo)],
                          petsc_options_prefix=f"pcbem_port{id(psub)}_",
                          petsc_options={"ksp_type": "cg", "ksp_rtol": 1e-12, "pc_type": "hypre",
                                         "pc_hypre_type": "boomeramg"})
    Vph = probp.solve()
    Pp = fem.assemble_scalar(fem.form(ufl.inner(ufl.grad(Vph), ufl.grad(Vph)) * ufl.dx))
    Dp = fem.functionspace(psub, ("DG", 0, (3,)))
    Jp = fem.Function(Dp)
    Jp.interpolate(fem.Expression(-ufl.grad(Vph) / Pp, Dp.element.interpolation_points))
    arr[pparent] = Jp.x.array.reshape(-1, 3)[:npsub]
    J.x.scatter_forward()
    # ---- step 3: magnetostatics
    x0, x1, y0, y1, z0, z1 = xl[0], xl[-1], yl[0], yl[-1], zl[0], zl[-1]
    tb = 1e-9
    facets = _facets_where(msh, lambda x: (np.abs(x[0] - x0) < tb) | (np.abs(x[0] - x1) < tb)
                           | (np.abs(x[1] - y0) < tb) | (np.abs(x[1] - y1) < tb)
                           | (np.abs(x[2] - z0) < tb) | (np.abs(x[2] - z1) < tb))
    if os.environ.get("PCBEM_FEM3D_DEBUG"):
        print("conduction done", R_dc, cond_its, "t", time.perf_counter() - t0, flush=True)
    mag = magnetostatic(msh, J, facets, eps_gauge=1e-6 / (MU0 * (10e-3) ** 2))
    rt = time.perf_counter() - t0
    return {"L_dc": mag["two_W"], "R_dc": float(R_dc), "region_m": list(R), "bbox_m": list(bbox),
            "margin_m": margin, "cells": int(ncells), "dofs": mag["dofs"],
            "dofs_conduction": int(Vs.dofmap.index_map.size_global), "iterations": mag["iterations"],
            "converged_reason": mag["converged_reason"], "cond_iterations": int(cond_its), "vias": len(vias),
            "grid": [nx, ny, nz], "h_min_m": prof["h_min"], "h_max_m": prof["h_max"], "t_mesh_s": t_mesh,
            "t_solve_s": mag["t_solve_s"], "runtime_s": rt, "nets": nets, "dolfinx": dolfinx.__version__,
            "body_height_m": body_height, "copper_cells": int(np.sum(flat >= 10)), "net_separation_cells": n_sep, "antipad_cells": n_antipad,
            "air_box_m": [float(v) for v in (x0, y0, z0, x1, y1, z1)], "tier": 2, "solver": SOLVER,
            "method": "dolfinx hex tensor grid: P1 DC conduction (BoomerAMG) + N1curl magnetostatics (AMS), "
                      "L = 2W/I^2",
            "status": "experimental",
            "note": ("tier-2 board regions are experimental: on the MPPT buck loop (smoke grid) L_dc came out "
                     "1.14 nH against 6.4-6.8 nH from tier-1 PEEC, and the solve took ~5 min instead of < 60 s; "
                     "R_dc (0.74 mOhm) is plausible. Use tier-1 analyse_loop values; the V5a tier-2 benchmark "
                     "(tet mesh, wire loop) is the validated tier-2 path"),
            "via_model": via_cell_note}
