"""Hands-on trial: 3D magnetostatic FEM with FEniCSx/DOLFINx 0.11 (Nedelec edge elements, PETSc CG + hypre AMS).

Benchmark B4 (same as FastHenry): rectangular loop 20 x 10 mm (centre line) of round wire r = 0.25 mm, DC.
The wire is modelled with the equal-GMD square cross-section s = 0.4355 mm used for FastHenry, as four mitred
prisms. With uniform J along each prism the source is *exactly* divergence-free (normal J is continuous across
the 45-degree mitre planes), so the singular curl-curl system is consistent and needs no gauge term.
Also B7: H at 5 mm above the loop centre (reference: exact Biot-Savart for the centre-line filament).

  curl (1/mu0 curl A) = J  in a 200 mm air cube, n x A = 0 on the outer boundary;  L = (1/I^2) int J.A dV.

Run:  python run_loop3d.py [--slab] [scale ...]   (default 2.0 1.4 1.0)  -> results_loop3d_p1[_slab].json
  --slab refines the whole region between the loop and the H-map plane (needed for steady near-H convergence).
Also reported: H by mean-value (ball-average) recovery, and the relative L2 / max error of the H map on the
30 x 20 mm plane 5 mm above the loop vs exact Biot-Savart (backs the 10 % field-map tolerance).
"""
import json
import math
import sys
import time
from pathlib import Path

import gmsh
import numpy as np
import ufl
from dolfinx import fem, geometry
from dolfinx.fem.petsc import LinearProblem, discrete_gradient
from dolfinx.io import gmsh as gmshio
from mpi4py import MPI
from petsc4py import PETSc

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import benchmarks as B  # noqa: E402

HERE = Path(__file__).resolve().parent
a, b = B.RLOOP["a"], B.RLOOP["b"]
S = math.exp(-0.25) * B.RLOOP["r"] / 0.44705       # equal-GMD square side, 0.4355 mm
BOX = 0.1                                           # half-size of the air cube
ZP = B.HRECT["z"]
SLAB_H = 0.8e-3                                     # slab element size at scale 1
R_BALL = 1.5e-3                                     # ball radius for the mean-value H recovery
MAP_X, MAP_Y = np.linspace(-15e-3, 15e-3, 31), np.linspace(-10e-3, 10e-3, 21)


def build_mesh(scale, slab=False):
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("loop")
    occ = gmsh.model.occ
    ao, ai, bo, bi = a / 2 + S / 2, a / 2 - S / 2, b / 2 + S / 2, b / 2 - S / 2
    quads = {  # (outer-left, outer-right, inner-right, inner-left) in xy, counter-clockwise current direction
        "bottom": [(-ao, -bo), (ao, -bo), (ai, -bi), (-ai, -bi)],
        "right": [(ao, -bo), (ao, bo), (ai, bi), (ai, -bi)],
        "top": [(ao, bo), (-ao, bo), (-ai, bi), (ai, bi)],
        "left": [(-ao, bo), (-ao, -bo), (-ai, -bi), (-ai, bi)],
    }
    vols = []
    for name, q in quads.items():
        pts = [occ.addPoint(x, y, -S / 2) for x, y in q]
        lines = [occ.addLine(pts[i], pts[(i + 1) % 4]) for i in range(4)]
        surf = occ.addPlaneSurface([occ.addCurveLoop(lines)])
        ext = occ.extrude([(2, surf)], 0, 0, S)
        vols.append([e for e in ext if e[0] == 3][0])
    probe = occ.addPoint(0, 0, ZP)
    box = occ.addBox(-BOX, -BOX, -BOX, 2 * BOX, 2 * BOX, 2 * BOX)
    out, omap = occ.fragment([(3, box)], vols + [(0, probe)])
    occ.synchronize()
    wire_tags = [omap[1 + i][0][1] for i in range(4)]
    all_vols = [t for d, t in gmsh.model.getEntities(3)]
    air = [t for t in all_vols if t not in wire_tags]
    for i, t in enumerate(wire_tags):
        gmsh.model.addPhysicalGroup(3, [t], i + 1)
    gmsh.model.addPhysicalGroup(3, air, 10)
    outer = [t for d, t in gmsh.model.getBoundary([(3, t) for t in air], oriented=False)
             if abs(abs(gmsh.model.occ.getCenterOfMass(2, t)[0]) - BOX) < 1e-9
             or abs(abs(gmsh.model.occ.getCenterOfMass(2, t)[1]) - BOX) < 1e-9
             or abs(abs(gmsh.model.occ.getCenterOfMass(2, t)[2]) - BOX) < 1e-9]
    gmsh.model.addPhysicalGroup(2, outer, 20)
    wire_surfs = [t for d, t in gmsh.model.getBoundary([(3, t) for t in wire_tags], oriented=False, combined=False)]
    f = gmsh.model.mesh.field
    d1 = f.add("Distance")
    f.setNumbers(d1, "SurfacesList", wire_surfs)
    t1 = f.add("Threshold")
    f.setNumber(t1, "InField", d1)
    f.setNumber(t1, "SizeMin", S / 2 * scale)
    f.setNumber(t1, "SizeMax", 12e-3 * scale)
    f.setNumber(t1, "DistMin", S / 2)
    f.setNumber(t1, "DistMax", 60e-3)
    d2 = f.add("Distance")
    f.setNumbers(d2, "PointsList", [probe])
    t2 = f.add("Threshold")
    f.setNumber(t2, "InField", d2)
    f.setNumber(t2, "SizeMin", 0.4e-3 * scale)
    f.setNumber(t2, "SizeMax", 12e-3 * scale)
    f.setNumber(t2, "DistMin", 1e-3)
    f.setNumber(t2, "DistMax", 30e-3)
    fields = [t1, t2]
    if slab:  # refine the whole region between the loop and the H-map plane (x +-16, y +-11, z -1..6.5 mm)
        bx = f.add("Box")
        f.setNumber(bx, "VIn", SLAB_H * scale)
        f.setNumber(bx, "VOut", 12e-3 * scale)
        for k, v in (("XMin", -16e-3), ("XMax", 16e-3), ("YMin", -11e-3), ("YMax", 11e-3), ("ZMin", -1e-3), ("ZMax", 6.5e-3)):
            f.setNumber(bx, k, v)
        f.setNumber(bx, "Thickness", 8e-3)
        fields.append(bx)
    mn = f.add("Min")
    f.setNumbers(mn, "FieldsList", fields)
    f.setAsBackgroundMesh(mn)
    for opt in ("Mesh.MeshSizeExtendFromBoundary", "Mesh.MeshSizeFromPoints", "Mesh.MeshSizeFromCurvature"):
        gmsh.option.setNumber(opt, 0)
    gmsh.option.setNumber("Mesh.Algorithm3D", 10)  # HXT, multithreaded
    gmsh.model.mesh.generate(3)
    data = gmshio.model_to_mesh(gmsh.model, MPI.COMM_WORLD, 0, gdim=3)
    gmsh.finalize()
    return data


def solve(scale, degree=1, slab=False):
    t0 = time.perf_counter()
    data = build_mesh(scale, slab)
    msh, ct, ft = data.mesh, data.cell_tags, data.facet_tags
    t_mesh = time.perf_counter() - t0
    ncells = msh.topology.index_map(3).size_global

    V = fem.functionspace(msh, ("N1curl", degree))
    DG = fem.functionspace(msh, ("DG", 0, (3,)))
    J = fem.Function(DG)
    J0 = 1.0 / S**2
    dirs = {1: (1, 0, 0), 2: (0, 1, 0), 3: (-1, 0, 0), 4: (0, -1, 0)}
    arr = J.x.array.reshape(-1, 3)
    for tag, dvec in dirs.items():
        cells = ct.find(tag)
        arr[cells] = np.array(dvec) * J0
    J.x.scatter_forward()

    A, v = ufl.TrialFunction(V), ufl.TestFunction(V)
    aform = (1 / B.MU0) * ufl.inner(ufl.curl(A), ufl.curl(v)) * ufl.dx
    Lform = ufl.inner(J, v) * ufl.dx
    msh.topology.create_connectivity(2, 3)
    bdofs = fem.locate_dofs_topological(V, 2, ft.find(20))
    zero = fem.Function(V)
    bc = fem.dirichletbc(zero, bdofs)

    problem = LinearProblem(aform, Lform, bcs=[bc], petsc_options_prefix="loop3d_",
                            petsc_options={"ksp_type": "cg", "ksp_rtol": 1e-10, "pc_type": "hypre",
                                           "pc_hypre_type": "ams", "ksp_max_it": 2000})
    ksp = problem.solver
    pc = ksp.getPC()
    Q = fem.functionspace(msh, ("Lagrange", degree))
    G = discrete_gradient(Q, V)
    G.assemble()
    pc.setHYPREDiscreteGradient(G)
    cvecs = []
    for k in range(3):
        c = fem.Function(V)
        c.interpolate(lambda x, k=k: np.vstack([np.full(x.shape[1], 1.0 if i == k else 0.0) for i in range(3)]))
        cvecs.append(c.x.petsc_vec)
    if degree == 1:
        pc.setHYPRESetEdgeConstantVectors(*cvecs)
    else:  # AMS for higher order needs the interpolation operator onto vector P1 (Pi) instead of constant vectors
        from dolfinx.fem.petsc import interpolation_matrix
        Qv = fem.functionspace(msh, ("Lagrange", degree, (3,)))   # must match G (P_degree); P1 here segfaulted
        Pi = interpolation_matrix(Qv, V)
        Pi.assemble()
        pc.setHYPRESetInterpolations(msh.geometry.dim, None, None, Pi, None)
    pc.setHYPRESetBetaPoissonMatrix(None)   # no mass term: pure curl-curl (magnetostatics)
    t1 = time.perf_counter()
    Ah = problem.solve()
    t_solve = time.perf_counter() - t1
    its = ksp.getIterationNumber()

    W2 = fem.assemble_scalar(fem.form(ufl.inner(J, Ah) * ufl.dx))
    L = msh.comm.allreduce(W2, op=MPI.SUM) / 1.0**2   # I = 1 A

    # H at probe: curl A interpolated to DG0, evaluated at the probe point
    Bf = fem.Function(DG)
    Bf.interpolate(fem.Expression(ufl.curl(Ah), DG.element.interpolation_points))
    tree = geometry.bb_tree(msh, 3)
    pts = np.array([[0.0, 0.0, ZP]])
    cand = geometry.compute_collisions_points(tree, pts)
    cells = geometry.compute_colliding_cells(msh, cand, pts)
    Bz = Bf.eval(pts, np.array([cells.links(0)[0]], dtype=np.int32))[2]
    Hz = Bz / B.MU0

    # (2) mean-value recovery: B is harmonic in the source-free air, so its average over a ball equals the point value.
    # Average curl A over the cells whose midpoints lie within R_BALL of the probe.
    from dolfinx import mesh as dmesh
    nloc = msh.topology.index_map(3).size_local
    mids = dmesh.compute_midpoints(msh, 3, np.arange(nloc, dtype=np.int32))
    sel = np.flatnonzero(np.linalg.norm(mids - np.array([0.0, 0.0, ZP]), axis=1) < R_BALL).astype(np.int32)
    tags = dmesh.meshtags(msh, 3, sel, np.ones(len(sel), dtype=np.int32))
    dxb = ufl.Measure("dx", domain=msh, subdomain_data=tags)
    vol = fem.assemble_scalar(fem.form(fem.Constant(msh, 1.0) * dxb(1)))
    Hz_ball = fem.assemble_scalar(fem.form(ufl.curl(Ah)[2] * dxb(1))) / vol / B.MU0

    # (3) H map on the plane z = ZP (31 x 21 points, 30 x 20 mm) vs exact Biot-Savart of the centre-line filament
    X, Y = np.meshgrid(MAP_X, MAP_Y)
    mp = np.column_stack([X.ravel(), Y.ravel(), np.full(X.size, ZP)])
    cand = geometry.compute_collisions_points(tree, mp)
    coll = geometry.compute_colliding_cells(msh, cand, mp)
    cidx = np.array([coll.links(i)[0] for i in range(len(mp))], dtype=np.int32)
    Hfem = Bf.eval(mp, cidx) / B.MU0
    loop = [(-a / 2, -b / 2, 0), (a / 2, -b / 2, 0), (a / 2, b / 2, 0), (-a / 2, b / 2, 0)]
    Href = np.array([B.biot_savart_polyline(loop, 1.0, p) for p in mp])
    map_l2 = float(np.sqrt(np.sum((Hfem - Href) ** 2) / np.sum(Href ** 2)))
    map_max = float(np.max(np.linalg.norm(Hfem - Href, axis=1)) / np.max(np.linalg.norm(Href, axis=1)))
    return dict(scale=scale, degree=degree, slab=slab, Hz_ball=float(Hz_ball), ball_cells=int(len(sel)),
                map_rel_L2=map_l2, map_rel_max=map_max, cells=int(ncells), ndofs=int(V.dofmap.index_map.size_global), L=float(L), Hz=float(Hz),
                cg_iterations=int(its), t_mesh_s=t_mesh, t_solve_s=t_solve, runtime_s=time.perf_counter() - t0)


def main():
    degree = 2 if "--p2" in sys.argv else 1
    slab = "--slab" in sys.argv
    scales = [float(s) for s in sys.argv[1:] if not s.startswith("--")] or [2.0, 1.4, 1.0]
    ref = B.references()
    res = []
    for s in scales:
        r = solve(s, degree, slab)
        r["L_err_pct"] = 100 * (r["L"] / ref["rect_loop_L_dc"][0] - 1)
        r["H_err_pct"] = 100 * (r["Hz"] / ref["rect_center_H"][0] - 1)
        r["H_ball_err_pct"] = 100 * (r["Hz_ball"] / ref["rect_center_H"][0] - 1)
        res.append(r)
        print(json.dumps(r), flush=True)
    (HERE / f"results_loop3d_p{degree}{'_slab' if slab else ''}.json").write_text(json.dumps(dict(
        solver=f"DOLFINx {__import__('dolfinx').__version__}, PETSc {'.'.join(map(str, PETSc.Sys.getVersion()))}, gmsh {gmsh.__version__}",
        reference_L=ref["rect_loop_L_dc"], reference_H=ref["rect_center_H"], runs=res), indent=1))


if __name__ == "__main__":
    main()
