"""Hands-on trial: 2D / axisymmetric FEM with scikit-fem (P2 Lagrange) + gmsh meshing.

Benchmarks (geometry in ../benchmarks.py, identical for every candidate):
  B1  microstrip Z0, eps_eff (t=35 um), with mesh-convergence study
  B1b microstrip Z0, eps_eff (t=0) vs Hammerstad-Jensen (stated accuracy 0.2 %)
  B2  stripline Z0 (t=0) vs Cohn exact
  B10 coupled microstrip odd/even-mode Z0
  B5  peak E-field, two parallel cylinders vs exact
  B9  Rac/Rdc of a round wire at 1 MHz (2D eddy-current A-formulation) vs exact Bessel solution
  B4b circular loop inductance (axisymmetric magnetostatics, DC) vs ring formula
  B6  H on the axis of the circular loop vs Biot-Savart

Run:  python run_fem2d.py  [--quick]      -> writes results_fem2d.json + prints a table
"""
import json
import math
import sys
import time
from pathlib import Path

import gmsh
import numpy as np
from scipy.sparse.linalg import spsolve
from skfem import Basis, BilinearForm, FacetBasis, ElementTriP0, ElementTriP2, LinearForm, MeshTri, asm, condense, solve
from skfem.helpers import dot, grad

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import benchmarks as B  # noqa: E402

HERE = Path(__file__).resolve().parent
QUICK = "--quick" in sys.argv


# ------------------------------------------------------------------ meshing helper
def mesh_from_gmsh(build, refine_boxes, lc_min, lc_max, dmin, dmax, refine_points=()):
    """build(): creates OCC geometry and synchronises. refine_boxes: list of bboxes whose curves get lc_min.
    refine_points: list of (point_tag, lc, dist) for extra local refinement around geometry points."""
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("m")
    build()
    curves = []
    for bb in refine_boxes:
        curves += [tag for dim, tag in gmsh.model.getEntitiesInBoundingBox(*bb, 1)]
    f = gmsh.model.mesh.field.add("Distance")
    gmsh.model.mesh.field.setNumbers(f, "CurvesList", sorted(set(curves)))
    gmsh.model.mesh.field.setNumber(f, "Sampling", 400)
    t = gmsh.model.mesh.field.add("Threshold")
    gmsh.model.mesh.field.setNumber(t, "InField", f)
    gmsh.model.mesh.field.setNumber(t, "SizeMin", lc_min)
    gmsh.model.mesh.field.setNumber(t, "SizeMax", lc_max)
    gmsh.model.mesh.field.setNumber(t, "DistMin", dmin)
    gmsh.model.mesh.field.setNumber(t, "DistMax", dmax)
    fields = [t]
    for ptag, lc, dist in (refine_points() if callable(refine_points) else refine_points):
        fp = gmsh.model.mesh.field.add("Distance")
        gmsh.model.mesh.field.setNumbers(fp, "PointsList", [ptag])
        tp = gmsh.model.mesh.field.add("Threshold")
        gmsh.model.mesh.field.setNumber(tp, "InField", fp)
        gmsh.model.mesh.field.setNumber(tp, "SizeMin", lc)
        gmsh.model.mesh.field.setNumber(tp, "SizeMax", lc_max)
        gmsh.model.mesh.field.setNumber(tp, "DistMin", dist)
        gmsh.model.mesh.field.setNumber(tp, "DistMax", 20 * dist)
        fields.append(tp)
    if len(fields) > 1:
        t = gmsh.model.mesh.field.add("Min")
        gmsh.model.mesh.field.setNumbers(t, "FieldsList", fields)
    gmsh.model.mesh.field.setAsBackgroundMesh(t)
    for opt in ("Mesh.MeshSizeExtendFromBoundary", "Mesh.MeshSizeFromPoints", "Mesh.MeshSizeFromCurvature"):
        gmsh.option.setNumber(opt, 0)
    gmsh.model.mesh.generate(2)
    tags, xyz, _ = gmsh.model.mesh.getNodes()
    _, _, enodes = gmsh.model.mesh.getElements(2)
    gmsh.finalize()
    idx = np.zeros(int(tags.max()) + 1, dtype=np.int64)
    idx[tags.astype(np.int64)] = np.arange(len(tags))
    tri = idx[enodes[0].astype(np.int64)].reshape(-1, 3)
    pts = xyz.reshape(-1, 3)[:, :2]
    used = np.unique(tri)  # drop orphan nodes (e.g. geometry points not in mesh)
    remap = -np.ones(len(pts), dtype=np.int64)
    remap[used] = np.arange(len(used))
    return MeshTri(pts[used].T.copy(), remap[tri].T.copy())


occ = lambda: gmsh.model.occ  # noqa: E731


def elem_indicator(basis, fn):
    """Piecewise-constant (per element, decided at the centroid) indicator as a DiscreteField."""
    b0 = basis.with_element(ElementTriP0())
    cen = basis.mesh.p[:, basis.mesh.t].mean(axis=1)
    return b0.interpolate(fn(cen).astype(float))


def electrostatic_energy(mesh, eps_fn, dirichlet):
    """dirichlet: list of (facet_test(x) -> bool mask, value). Returns (sum eps|grad u|^2, basis, u, ndofs)."""
    basis = Basis(mesh, ElementTriP2())

    @BilinearForm
    def a(u, v, w):
        return eps_fn(w.x) * dot(grad(u), grad(v))

    K = asm(a, basis)
    u = basis.zeros()
    D = []
    for test, val in dirichlet:
        dofs = basis.get_dofs(mesh.facets_satisfying(test)).all()
        u[dofs] = val
        D.append(dofs)
    D = np.unique(np.concatenate(D))
    u = solve(*condense(K, x=u, D=D))
    return float(u @ (K @ u)), basis, u, basis.N


# ------------------------------------------------------------------ B1 / B1b microstrip
def microstrip(w, h, t, er, scale=1.0, box=200e-3):
    W, H = box, box
    tt = max(t, 0.0)

    def build():
        sub = occ().addRectangle(-W, 0, 0, 2 * W, h)
        air = occ().addRectangle(-W, h, 0, 2 * W, H)
        if tt > 0:
            strip = occ().addRectangle(-w / 2, h, 0, w, tt)
            air_cut, _ = occ().cut([(2, air)], [(2, strip)])
            occ().fragment([(2, sub)], air_cut)
        else:
            line = occ().addLine(occ().addPoint(-w / 2, h, 0), occ().addPoint(w / 2, h, 0))
            occ().fragment(occ().getEntities(2), [(1, line)])
        occ().removeAllDuplicates()
        occ().synchronize()

    e = 2e-6
    mesh = mesh_from_gmsh(build, [(-w / 2 - e, h - e, -1, w / 2 + e, h + tt + e, 1)],
                          lc_min=w / 150 * scale, lc_max=W / 20 * scale, dmin=w / 20, dmax=W / 2)
    on_strip = lambda x: (np.abs(x[0]) <= w / 2 + 1e-9) & (x[1] >= h - 1e-9) & (x[1] <= h + tt + 1e-9)  # noqa: E731
    outer = lambda x: (np.abs(np.abs(x[0]) - W) < 1e-9) | (x[1] < 1e-9) | (np.abs(x[1] - h - H) < 1e-9)  # noqa: E731
    bc = [(outer, 0.0), (on_strip, 1.0)]
    E1, basis, u, n = electrostatic_energy(mesh, lambda x: np.where(x[1] < h, er, 1.0), bc)
    E0, *_ = electrostatic_energy(mesh, lambda x: np.ones_like(x[0]), bc)
    C, C0 = B.EPS0 * E1, B.EPS0 * E0
    return 1 / (B.C0 * math.sqrt(C * C0)), C / C0, n


# ------------------------------------------------------------------ B2 stripline
def stripline(w, b, er, scale=1.0, box_w=15e-3):
    W = box_w

    def build():
        r = occ().addRectangle(-W, 0, 0, 2 * W, b)
        line = occ().addLine(occ().addPoint(-w / 2, b / 2, 0), occ().addPoint(w / 2, b / 2, 0))
        occ().fragment([(2, r)], [(1, line)])
        occ().synchronize()

    e = 2e-6
    mesh = mesh_from_gmsh(build, [(-w / 2 - e, b / 2 - e, -1, w / 2 + e, b / 2 + e, 1)],
                          lc_min=w / 200 * scale, lc_max=b / 8 * scale, dmin=w / 20, dmax=w * 2)
    strip = lambda x: (np.abs(x[0]) <= w / 2 + 1e-9) & (np.abs(x[1] - b / 2) < 1e-9)  # noqa: E731
    gnd = lambda x: (x[1] < 1e-9) | (np.abs(x[1] - b) < 1e-9) | (np.abs(np.abs(x[0]) - W) < 1e-9)  # noqa: E731
    E1, basis, u, n = electrostatic_energy(mesh, lambda x: er * np.ones_like(x[0]), [(gnd, 0.0), (strip, 1.0)])
    C = B.EPS0 * E1
    C0 = C / er
    return 1 / (B.C0 * math.sqrt(C * C0)), n


# ------------------------------------------------------------------ B10 coupled microstrip (half domain)
def coupled(w, s, h, er, scale=1.0, box=200e-3):
    W, H = box, box
    x1, x2 = s / 2, s / 2 + w

    def build():
        sub = occ().addRectangle(0, 0, 0, W, h)
        air = occ().addRectangle(0, h, 0, W, H)
        line = occ().addLine(occ().addPoint(x1, h, 0), occ().addPoint(x2, h, 0))
        occ().fragment([(2, sub), (2, air)], [(1, line)])
        occ().removeAllDuplicates()
        occ().synchronize()

    e = 2e-6
    mesh = mesh_from_gmsh(build, [(x1 - e, h - e, -1, x2 + e, h + e, 1)],
                          lc_min=s / 20 * scale, lc_max=W / 20 * scale, dmin=s / 4, dmax=W / 2)
    strip = lambda x: (x[0] >= x1 - 1e-9) & (x[0] <= x2 + 1e-9) & (np.abs(x[1] - h) < 1e-9)  # noqa: E731
    outer = lambda x: (np.abs(x[0] - W) < 1e-9) | (x[1] < 1e-9) | (np.abs(x[1] - h - H) < 1e-9)  # noqa: E731
    sym = lambda x: np.abs(x[0]) < 1e-9  # noqa: E731
    epsr = lambda x: np.where(x[1] < h, er, 1.0)  # noqa: E731
    one = lambda x: np.ones_like(x[0])  # noqa: E731
    out = {}
    for mode, bcs in (("odd", [(outer, 0.0), (sym, 0.0), (strip, 1.0)]), ("even", [(outer, 0.0), (strip, 1.0)])):
        E1, _, _, n = electrostatic_energy(mesh, epsr, bcs)
        E0, *_ = electrostatic_energy(mesh, one, bcs)
        C, C0 = B.EPS0 * E1, B.EPS0 * E0
        out[mode] = 1 / (B.C0 * math.sqrt(C * C0))
    return out["odd"], out["even"], n


# ------------------------------------------------------------------ B5 two cylinders, peak E
def two_wire(a, D, V, scale=1.0, Rb=60e-3):
    xc = D / 2

    def build():
        half = occ().addDisk(0, 0, 0, Rb, Rb)
        box = occ().addRectangle(0, -Rb, 0, Rb, 2 * Rb)
        dom = occ().intersect([(2, half)], [(2, box)])[0]
        hole = occ().addDisk(xc, 0, 0, a, a)
        occ().cut(dom, [(2, hole)])
        occ().synchronize()

    e = a / 20
    mesh = mesh_from_gmsh(build, [(xc - a - e, -a - e, -1, xc + a + e, a + e, 1)],
                          lc_min=a / 100 * scale, lc_max=Rb / 15 * scale, dmin=a / 10, dmax=Rb / 2)
    cyl = lambda x: np.hypot(x[0] - xc, x[1]) <= a * (1 + 1e-6)  # noqa: E731
    sym = lambda x: np.abs(x[0]) < 1e-9  # noqa: E731
    far = lambda x: np.hypot(x[0], x[1]) >= Rb * (1 - 2e-3)  # noqa: E731
    _, basis, u, n = electrostatic_energy(mesh, lambda x: np.ones_like(x[0]), [(sym, 0.0), (far, 0.0), (cyl, V / 2)])
    # Surface E from consistent flux recovery: the residual r = K u at the Dirichlet dofs of the cylinder is the
    # weak normal flux; dividing by the boundary 'mass' of each basis function gives the nodal normal field.
    K = asm(BilinearForm(lambda uu, v, p: dot(grad(uu), grad(v))), basis)
    fac = mesh.facets_satisfying(cyl)
    fb = FacetBasis(mesh, ElementTriP2(), facets=fac)
    Mb = asm(BilinearForm(lambda uu, v, p: uu * v), fb).tocsr()
    dofs = basis.get_dofs(fac).all()
    lam = spsolve(Mb[dofs][:, dofs].tocsc(), (K @ u)[dofs])   # consistent (not lumped) boundary projection
    En = np.abs(lam)
    vert = dofs < mesh.p.shape[1]
    return float(En[vert].max()), n


# ------------------------------------------------------------------ B9 round wire / square bar Rac/Rdc
def wire_ac(d, f, rho, scale=1.0, shape="round"):
    """Isolated conductor, 2D A_z eddy-current solve. Return conductor modelled as a coaxial shell at Rb (A=0),
    which for the round wire leaves the current distribution exactly unchanged (axisymmetry); for the square bar
    Rb = 10 d makes the influence negligible."""
    a = d / 2
    Rb = 2 * a if shape == "round" else 10 * d
    delta = math.sqrt(rho / (math.pi * f * B.MU0))

    def build():
        outer = occ().addDisk(0, 0, 0, Rb, Rb)
        inner = occ().addDisk(0, 0, 0, a, a) if shape == "round" else occ().addRectangle(-a, -a, 0, d, d)
        occ().fragment([(2, outer)], [(2, inner)])
        occ().synchronize()

    e = 1e-6
    mesh = mesh_from_gmsh(build, [(-a - e, -a - e, -1, a + e, a + e, 1)],
                          lc_min=delta / 6 * scale, lc_max=(a / 8 if shape == "round" else Rb / 15) * scale,
                          dmin=2 * delta, dmax=a * 0.6 if shape == "round" else Rb / 2)
    basis = Basis(mesh, ElementTriP2())
    sigma = 1 / rho
    w = 2 * math.pi * f
    inside = (lambda x: np.hypot(x[0], x[1]) < a) if shape == "round" else (lambda x: (np.abs(x[0]) < a) & (np.abs(x[1]) < a))
    c = elem_indicator(basis, inside)
    K = asm(BilinearForm(lambda u, v, p: dot(grad(u), grad(v)) / B.MU0), basis)
    M = asm(BilinearForm(lambda u, v, p: sigma * p.c * u * v), basis, c=c)
    F = asm(LinearForm(lambda v, p: sigma * p.c * v), basis, c=c)  # E0 = 1 V/m
    area = asm(LinearForm(lambda v, p: p.c * v), basis, c=c).sum()
    A = (K + 1j * w * M).tocsr().astype(complex)
    D = basis.get_dofs(mesh.facets_satisfying(lambda x: np.hypot(x[0], x[1]) > Rb * (1 - 2e-3))).all()
    assert len(D) > 0
    I_ = np.setdiff1d(np.arange(basis.N), D)
    sol = np.zeros(basis.N, complex)
    sol[I_] = spsolve(A[I_][:, I_].tocsc(), F[I_].astype(complex))
    current = sigma * area - 1j * w * (F @ sol)   # I = int sigma (E0 - j w A)
    Z = 1.0 / current
    Rdc = 1 / (sigma * area)
    return float(Z.real / Rdc), basis.N, delta


# ------------------------------------------------------------------ B4b / B6 axisymmetric loop
def axisym_loop(R, r, I, z_probe, scale=1.0, Rb=0.2):
    def build():
        q = occ().addDisk(0, 0, 0, Rb, Rb)
        box = occ().addRectangle(0, 0, 0, Rb, Rb)
        dom = occ().intersect([(2, q)], [(2, box)])[0]
        wd = occ().addDisk(R, 0, 0, r, r)
        wb = occ().addRectangle(R - 2 * r, 0, 0, 4 * r, 2 * r)
        wire = occ().intersect([(2, wd)], [(2, wb)])[0]
        pp = occ().addPoint(0, z_probe, 0)
        occ().fragment(dom, wire + [(0, pp)])
        occ().synchronize()

    e = r / 20
    mesh = mesh_from_gmsh(build, [(R - r - e, -e, -1, R + r + e, r + e, 1)],
                          lc_min=r / 20 * scale, lc_max=Rb / 25 * scale, dmin=r / 2, dmax=30 * r,
                          refine_points=lambda: [(gmsh.model.getEntitiesInBoundingBox(-1e-9, z_probe - 1e-9, -1, 1e-9, z_probe + 1e-9, 1, 0)[0][1],
                                          0.05e-3 * scale, 0.5e-3)])
    basis = Basis(mesh, ElementTriP2())
    c = elem_indicator(basis, lambda x: np.hypot(x[0] - R, x[1]) < r)
    half_area = asm(LinearForm(lambda v, p: p.c * v), basis, c=c).sum()
    J = I / (2 * half_area)   # uniform DC current density over the (meshed) wire cross-section
    K = asm(BilinearForm(lambda u, v, p: dot(grad(u), grad(v)) / (B.MU0 * p.x[0])), basis)
    F = asm(LinearForm(lambda v, p: J * p.c * v), basis, c=c)
    D = basis.get_dofs(mesh.facets_satisfying(lambda x: (x[0] < 1e-12) | (np.hypot(x[0], x[1]) > Rb * (1 - 2e-3)))).all()
    psi = solve(*condense(K, F, D=D))
    L = 4 * math.pi * float(F @ psi) / I**2
    r0 = 0.2e-3
    P = basis.probes(np.array([[r0], [z_probe]]))
    Bz = 2 * float((P @ psi)[0]) / r0**2
    return L, Bz / B.MU0, basis.N


# ------------------------------------------------------------------ driver
def timed(fn, *a, **k):
    t0 = time.perf_counter()
    out = fn(*a, **k)
    return out, time.perf_counter() - t0


def main():
    ref = B.references()
    rows, conv = [], []
    scales = [2.0, 1.0, 0.5] if QUICK else [2.0, 1.0, 0.5, 0.25]

    # B1 convergence (t = 35 um)
    for s in scales:
        (z0, ee, n), dt = timed(microstrip, **B.MSTRIP, scale=s)
        conv.append(dict(scale=s, ndofs=n, Z0=z0, eeff=ee, runtime_s=dt))
        print(f"B1 conv scale={s}: ndofs={n} Z0={z0:.4f} eeff={ee:.4f} ({dt:.2f}s)", flush=True)
    # box-size sensitivity at scale 1
    (zb, eb, nb), dtb = timed(microstrip, **B.MSTRIP, scale=1.0, box=400e-3)
    print(f"B1 box 400 mm: Z0={zb:.4f} eeff={eb:.4f} ({dtb:.2f}s)")
    # Richardson-style extrapolation on the last 3 levels (h-ratio 2)
    z = [c["Z0"] for c in conv[-3:]]
    ee = [c["eeff"] for c in conv[-3:]]

    def rich(v):
        d1, d2 = v[1] - v[0], v[2] - v[1]
        if d1 == 0 or d2 / d1 <= 0 or d2 / d1 >= 1:
            return v[2]
        return v[2] + d2 * (d2 / d1) / (1 - d2 / d1)
    z_ext, ee_ext = rich(z), rich(ee)
    print(f"B1 Richardson: Z0={z_ext:.4f} eeff={ee_ext:.4f}")
    best = conv[-1]
    hjz, hje = B.hammerstad_jensen(**B.MSTRIP)
    rows.append(dict(benchmark="B1 microstrip w3.0/h1.6/t35um/er4.4", quantity="Z0", unit="ohm",
                     reference_value=hjz, reference_source="Hammerstad-Jensen 1980 incl. thickness correction "
                     "(t=0 part <0.2 %; thickness correction adds uncertainty, est. <0.5 %)",
                     simulated_value=best["Z0"], runtime_s=best["runtime_s"], ndofs=best["ndofs"]))
    rows.append(dict(benchmark="B1 microstrip w3.0/h1.6/t35um/er4.4", quantity="eps_eff", unit="-",
                     reference_value=hje, reference_source="Hammerstad-Jensen 1980 incl. thickness correction",
                     simulated_value=best["eeff"], runtime_s=best["runtime_s"], ndofs=best["ndofs"]))

    (z0, ee0, n), dt = timed(microstrip, **B.MSTRIP_T0, scale=0.5)
    rows.append(dict(benchmark="B1b microstrip t=0", quantity="Z0", unit="ohm", reference_value=ref["microstrip_t0_Z0"][0],
                     reference_source=ref["microstrip_t0_Z0"][2], simulated_value=z0, runtime_s=dt, ndofs=n))
    rows.append(dict(benchmark="B1b microstrip t=0", quantity="eps_eff", unit="-", reference_value=ref["microstrip_t0_eeff"][0],
                     reference_source=ref["microstrip_t0_eeff"][2], simulated_value=ee0, runtime_s=dt, ndofs=n))
    print("B1b", z0, ee0, dt)

    (zs, n), dt = timed(stripline, B.SLINE["w"], B.SLINE["b"], B.SLINE["er"], scale=0.5)
    rows.append(dict(benchmark="B2 stripline w0.5/b1.0/t0/er4.4", quantity="Z0", unit="ohm", reference_value=ref["stripline_Z0"][0],
                     reference_source=ref["stripline_Z0"][2], simulated_value=zs, runtime_s=dt, ndofs=n))
    print("B2", zs, dt)

    (zo, ze, n), dt = timed(coupled, **{k: B.CPL[k] for k in ("w", "s", "h", "er")}, scale=0.5)
    rows.append(dict(benchmark="B10 coupled microstrip w3.0/s0.2/h1.6/t0/er4.4", quantity="Z0_odd", unit="ohm",
                     reference_value=None, reference_source="self-converged (no closed-form reference of stated accuracy)",
                     simulated_value=zo, runtime_s=dt, ndofs=n, Z0_even=ze))
    print("B10", zo, ze, dt)

    conv_e = []
    for s_ in scales:
        (em, n), dt = timed(two_wire, **B.TWOWIRE, scale=s_)
        conv_e.append(dict(scale=s_, ndofs=n, E_peak=em, err_pct=100 * (em / ref["two_wire_Emax"][0] - 1), runtime_s=dt))
        print(f"B5 conv scale={s_}: ndofs={n} E={em:.1f} ({dt:.2f}s)", flush=True)
    rows.append(dict(benchmark="B5 two cylinders a0.5/D3.0 mm, 1000 V", quantity="E_peak", unit="V/m",
                     reference_value=ref["two_wire_Emax"][0], reference_source=ref["two_wire_Emax"][2],
                     simulated_value=em, runtime_s=dt, ndofs=n))
    print("B5", em, dt)

    (racr, n, dl), dt = timed(wire_ac, **B.WIRE_AC, scale=0.5)
    rows.append(dict(benchmark="B9 round wire d1.0 mm @1 MHz", quantity="Rac/Rdc", unit="-",
                     reference_value=ref["wire_RacRdc"][0], reference_source=ref["wire_RacRdc"][2],
                     simulated_value=racr, runtime_s=dt, ndofs=n))
    print("B9", racr, dt)

    (rsq, n, dl), dt = timed(wire_ac, 1e-3, 1e6, B.RHO_CU, scale=0.5, shape="square")
    rows.append(dict(benchmark="B9s square Cu bar 1x1 mm @1 MHz", quantity="Rac/Rdc", unit="-", reference_value=None,
                     reference_source="self (cross-check for FastHenry)", simulated_value=rsq, runtime_s=dt, ndofs=n))
    print("B9s", rsq, dt)

    (L, Hax, n), dt = timed(axisym_loop, B.CLOOP["R"], B.CLOOP["r"], 1.0, B.HAXIS["z"], scale=0.5)
    rows.append(dict(benchmark="B4b circular loop R10/r0.25 mm (DC)", quantity="L", unit="H",
                     reference_value=ref["circ_loop_L_dc"][0], reference_source=ref["circ_loop_L_dc"][2],
                     simulated_value=L, runtime_s=dt, ndofs=n))
    rows.append(dict(benchmark="B6 H on loop axis, R10 mm, z5 mm, 1 A", quantity="H", unit="A/m",
                     reference_value=ref["loop_axis_H"][0], reference_source=ref["loop_axis_H"][2],
                     simulated_value=Hax, runtime_s=dt, ndofs=n))
    print("B4b/B6", L, Hax, dt)

    for r in rows:
        if r["reference_value"]:
            r["error_pct"] = 100 * (r["simulated_value"] - r["reference_value"]) / r["reference_value"]
    out = dict(solver="scikit-fem " + __import__("skfem").__version__ + " + gmsh " + gmsh.__version__,
               element="P2 Lagrange triangles", convergence_B1=conv, convergence_B5=conv_e, richardson_B1=dict(Z0=z_ext, eeff=ee_ext),
               box400mm_B1=dict(Z0=zb, eeff=eb), rows=rows)
    (HERE / "results_fem2d.json").write_text(json.dumps(out, indent=1, default=float))
    print("\n%-48s %-8s %14s %14s %8s %7s %8s" % ("benchmark", "qty", "ref", "sim", "err%", "t[s]", "dofs"))
    for r in rows:
        print("%-48s %-8s %14.6g %14.6g %8s %7.2f %8d" % (r["benchmark"][:48], r["quantity"], r["reference_value"] or float("nan"),
              r["simulated_value"], ("%.3f" % r["error_pct"]) if "error_pct" in r else "-", r["runtime_s"], r["ndofs"]))


if __name__ == "__main__":
    main()
