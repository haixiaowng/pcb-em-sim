"""Third, independent engine for the board hot loop: 3D FEM (DOLFINx 0.11) of the PEEC-window U-loop, at DC.

Why DC: FastHenry and PyPEEC disagree by 4-6 % at 1 MHz on this loop (trial ../peec-window). The installed PETSc is
real-valued, so a 1 MHz complex eddy-current FEM is not available here. Instead all three engines are compared at DC
(FastHenry/PyPEEC at 1 Hz) on identical geometry. Any modelling error of a PEEC engine (plane discretisation, contacts,
staircasing) shows up at DC as well, so the comparison tells which engine models the geometry correctly.

Geometry (same as peec-window, 30 x 30 mm plane window):
  - trace 1 mm x 35 um, centre lines x = +-10 mm, y = +-5 mm (U open at y = -5 mm), centred at z = 0;
  - solid 35 um plane 30 x 30 mm centred at z = -0.2 mm;
  - right via: 0.3 x 0.3 mm column from the plane top to the trace bottom at (10, -5) mm;
  - port: a column of the same footprint at (-10, -5) mm (FastHenry convention: port across the gap, no left via).
    Its side length is --port (mm); 0.3 mm by default.

Method (two steps on one tetrahedral mesh; the copper is meshed with flat tets, one layer through the thickness):
  1. DC conduction in the copper submesh, P1: div(sigma grad V) = 0, V = 1 on the trace-end face over the port and
     V = 0 on the plane face under it. Then J = -sigma grad V, normalised to 1 A. The port column carries a uniform
     1 A vertical current that closes the loop.
  2. Magnetostatics, N1curl p=1: curl(1/mu0 curl A) + eps A = J in a 120 mm air cube, n x A = 0, CG + hypre AMS.
     The tiny eps gauge absorbs the small discrete divergence of J at the port faces; B = curl A does not depend on it.
     L = 2 W / I^2 with W = int |B|^2 / (2 mu0) dV.

Run:  python run_uloop.py [scale ...] [--port MM]   (default scales 2.0 1.4 1.0 0.7)  -> results_uloop[_portX].json
"""
import json
import math
import sys
import time
from pathlib import Path

import gmsh
import numpy as np
import ufl
from dolfinx import fem, mesh as dmesh
from dolfinx.fem.petsc import LinearProblem, discrete_gradient
from dolfinx.io import gmsh as gmshio
from mpi4py import MPI
from petsc4py import PETSc

HERE = Path(__file__).resolve().parent
MU0 = 4e-7 * math.pi
RHO = 1.72e-8
A, BH, W, T, D = 20e-3, 10e-3, 1e-3, 35e-6, 0.2e-3
WIN = 30e-3
VIA = 0.3e-3
BOX = 60e-3
ZT0, ZT1 = -T / 2, T / 2                 # trace
ZP0, ZP1 = -D - T / 2, -D + T / 2         # plane


def build_mesh(scale, port):
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("uloop")
    occ = gmsh.model.occ
    legs = [occ.addBox(-A / 2 - W / 2, -BH / 2 - W / 2, ZT0, W, BH + W, T),          # left leg
            occ.addBox(-A / 2 - W / 2, BH / 2 - W / 2, ZT0, A + W, W, T),           # top leg
            occ.addBox(A / 2 - W / 2, -BH / 2 - W / 2, ZT0, W, BH + W, T)]          # right leg
    plane = occ.addBox(-WIN / 2, -WIN / 2, ZP0, WIN, WIN, T)
    via = occ.addBox(A / 2 - VIA / 2, -BH / 2 - VIA / 2, ZP1, VIA, VIA, ZT0 - ZP1)
    prt = occ.addBox(-A / 2 - port / 2, -BH / 2 - port / 2, ZP1, port, port, ZT0 - ZP1)
    cu, _ = occ.fuse([(3, legs[0])], [(3, legs[1]), (3, legs[2]), (3, plane), (3, via)])
    box = occ.addBox(-BOX, -BOX, -BOX, 2 * BOX, 2 * BOX, 2 * BOX)
    out, omap = occ.fragment([(3, box)], cu + [(3, prt)])
    occ.synchronize()
    ncu = len(cu)
    cu_tags = [t for i in range(ncu) for d, t in omap[1 + i]]
    port_tags = [t for d, t in omap[1 + ncu]]
    air = [t for d, t in gmsh.model.getEntities(3) if t not in cu_tags + port_tags]
    gmsh.model.addPhysicalGroup(3, cu_tags, 1)
    gmsh.model.addPhysicalGroup(3, port_tags, 2)
    gmsh.model.addPhysicalGroup(3, air, 3)
    outer = []
    for d, t in gmsh.model.getBoundary([(3, t) for t in air], oriented=False):
        c = occ.getCenterOfMass(2, t)
        if max(abs(c[0]), abs(c[1]), abs(c[2])) > BOX - 1e-9:
            outer.append(t)
    gmsh.model.addPhysicalGroup(2, outer, 20)
    # size fields: fine around trace/vias/port (whose distance field also covers the plane strip under the trace)
    surf_tr = [t for d, t in gmsh.model.getEntitiesInBoundingBox(-A / 2 - W, -BH / 2 - W, ZP1 - 1e-7, A / 2 + W,
                                                                 BH / 2 + W, ZT1 + 1e-7, 2)]
    f = gmsh.model.mesh.field
    d1 = f.add("Distance")
    f.setNumbers(d1, "SurfacesList", surf_tr)
    f.setNumber(d1, "Sampling", 60)
    t1 = f.add("Threshold")
    f.setNumber(t1, "InField", d1)
    f.setNumber(t1, "SizeMin", 0.2e-3 * scale)
    f.setNumber(t1, "SizeMax", 8e-3 * scale)
    f.setNumber(t1, "DistMin", 0.4e-3)
    f.setNumber(t1, "DistMax", 30e-3)
    bx = f.add("Box")                     # moderate size over the whole plane slab
    f.setNumber(bx, "VIn", 0.8e-3 * scale)
    f.setNumber(bx, "VOut", 8e-3 * scale)
    for k, v in (("XMin", -WIN / 2), ("XMax", WIN / 2), ("YMin", -WIN / 2), ("YMax", WIN / 2), ("ZMin", ZP0 - 0.5e-3),
                 ("ZMax", ZT1 + 0.5e-3)):
        f.setNumber(bx, k, v)
    f.setNumber(bx, "Thickness", 5e-3)
    mn = f.add("Min")
    f.setNumbers(mn, "FieldsList", [t1, bx])
    f.setAsBackgroundMesh(mn)
    for opt in ("Mesh.MeshSizeExtendFromBoundary", "Mesh.MeshSizeFromPoints", "Mesh.MeshSizeFromCurvature"):
        gmsh.option.setNumber(opt, 0)
    gmsh.option.setNumber("Mesh.Algorithm3D", 10)
    gmsh.model.mesh.generate(3)
    data = gmshio.model_to_mesh(gmsh.model, MPI.COMM_WORLD, 0, gdim=3)
    gmsh.finalize()
    return data


def solve(scale, port):
    t0 = time.perf_counter()
    data = build_mesh(scale, port)
    msh, ct, ft = data.mesh, data.cell_tags, data.facet_tags
    t_mesh = time.perf_counter() - t0
    ncells = msh.topology.index_map(3).size_local

    # ---- step 1: DC conduction on the copper submesh
    cu_cells = ct.find(1)
    sub, emap, _, _ = dmesh.create_submesh(msh, 3, cu_cells)
    Vs = fem.functionspace(sub, ("Lagrange", 1))
    tol = 1e-7

    def on_port(x, z):
        return (np.abs(x[0] + A / 2) <= port / 2 + tol) & (np.abs(x[1] + BH / 2) <= port / 2 + tol) & (np.abs(x[2] - z) < tol)

    d_hi = fem.locate_dofs_geometrical(Vs, lambda x: on_port(x, ZT0))
    d_lo = fem.locate_dofs_geometrical(Vs, lambda x: on_port(x, ZP1))
    assert len(d_hi) > 3 and len(d_lo) > 3, (len(d_hi), len(d_lo))
    one, zero = fem.Function(Vs), fem.Function(Vs)
    one.x.array[:] = 1.0
    bcs = [fem.dirichletbc(one, d_hi), fem.dirichletbc(zero, d_lo)]
    u, v = ufl.TrialFunction(Vs), ufl.TestFunction(Vs)
    sig = 1.0 / RHO
    zf = fem.Function(Vs)
    pc_ = LinearProblem(sig * ufl.inner(ufl.grad(u), ufl.grad(v)) * ufl.dx, ufl.inner(zf, v) * ufl.dx, bcs=bcs,
                        petsc_options_prefix="cond_",
                        petsc_options={"ksp_type": "cg", "ksp_rtol": 1e-12, "pc_type": "hypre", "pc_hypre_type": "boomeramg"})
    Vh = pc_.solve()
    P = fem.assemble_scalar(fem.form(sig * ufl.inner(ufl.grad(Vh), ufl.grad(Vh)) * ufl.dx))
    I_cond = P / 1.0                                       # P = V0 * I with V0 = 1 V
    R_dc = 1.0 / I_cond
    DGs = fem.functionspace(sub, ("DG", 0, (3,)))
    Js = fem.Function(DGs)
    Js.interpolate(fem.Expression(-sig * ufl.grad(Vh) / I_cond, DGs.element.interpolation_points))

    # ---- transfer J to the parent mesh; port column carries +z current 1 A
    DG = fem.functionspace(msh, ("DG", 0, (3,)))
    J = fem.Function(DG)
    arr = J.x.array.reshape(-1, 3)
    nsub = sub.topology.index_map(3).size_local
    parent = emap.sub_topology_to_topology(np.arange(nsub, dtype=np.int32), False)
    arr[parent] = Js.x.array.reshape(-1, 3)[:nsub]
    arr[ct.find(2)] = np.array([0.0, 0.0, 1.0 / port**2])
    J.x.scatter_forward()

    # ---- step 2: magnetostatics
    V = fem.functionspace(msh, ("N1curl", 1))
    Au, Av = ufl.TrialFunction(V), ufl.TestFunction(V)
    eps = 1e-6 / (MU0 * (10e-3) ** 2)
    a = (1 / MU0) * ufl.inner(ufl.curl(Au), ufl.curl(Av)) * ufl.dx + eps * ufl.inner(Au, Av) * ufl.dx
    msh.topology.create_connectivity(2, 3)
    bc = fem.dirichletbc(fem.Function(V), fem.locate_dofs_topological(V, 2, ft.find(20)))
    prob = LinearProblem(a, ufl.inner(J, Av) * ufl.dx, bcs=[bc], petsc_options_prefix="mag_",
                         petsc_options={"ksp_type": "cg", "ksp_rtol": 1e-10, "pc_type": "hypre", "pc_hypre_type": "ams",
                                        "ksp_max_it": 3000})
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
    t1 = time.perf_counter()
    Ah = prob.solve()
    t_solve = time.perf_counter() - t1
    its = prob.solver.getIterationNumber()
    reason = prob.solver.getConvergedReason()
    W2 = fem.assemble_scalar(fem.form((1 / MU0) * ufl.inner(ufl.curl(Ah), ufl.curl(Ah)) * ufl.dx))
    L_energy = W2                                          # 2W / I^2 with I = 1 A
    L_JA = fem.assemble_scalar(fem.form(ufl.inner(J, Ah) * ufl.dx))
    L_JA_cu = fem.assemble_scalar(fem.form(ufl.inner(J, Ah) * ufl.Measure("dx", domain=msh, subdomain_data=ct)(1)))
    return dict(scale=scale, port_mm=port * 1e3, cells=int(ncells), cu_cells=int(len(cu_cells)), ndofs=int(V.dofmap.index_map.size_global),
                R_dc=float(R_dc), L_energy=float(L_energy), L_JA=float(L_JA), L_JA_copper_only=float(L_JA_cu),
                cg_iterations=int(its), converged_reason=int(reason), t_mesh_s=t_mesh, t_solve_s=t_solve,
                runtime_s=time.perf_counter() - t0)


def main():
    port = 0.3e-3
    args = sys.argv[1:]
    if "--port" in args:
        i = args.index("--port")
        port = float(args[i + 1]) * 1e-3
        del args[i:i + 2]
    scales = [float(s) for s in args] or [2.0, 1.4, 1.0, 0.7]
    res = []
    for s in scales:
        r = solve(s, port)
        res.append(r)
        print(json.dumps(r), flush=True)
    name = "results_uloop.json" if abs(port - 0.3e-3) < 1e-9 else f"results_uloop_port{port * 1e3:g}.json"
    (HERE / name).write_text(json.dumps(dict(
        solver=f"DOLFINx {__import__('dolfinx').__version__}, PETSc {'.'.join(map(str, PETSc.Sys.getVersion()))}, gmsh {gmsh.__version__}",
        geometry="peec-window U-loop: 1 mm x 35 um trace, 20 x 10 mm, plane 30 x 30 mm x 35 um at 0.2 mm, 0.3 mm right via, port column",
        frequency="DC", runs=res), indent=1))


if __name__ == "__main__":
    main()
