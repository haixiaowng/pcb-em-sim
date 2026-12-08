"""Nice-to-have benchmarks (J10), each against an exact closed form with its own 5 % tolerance:

* **T1** - the 2.5D heat-spreading FEM (:mod:`pcb_em_sim.solvers.thermal`) on geometries with exact solutions:
  a uniformly heated 35 um copper strip with both ends at ambient and convection on both faces (1D fin), the same
  fin with the copper temperature coefficient coupled (the TCR makes it a fin with ``H' = H - q alpha``), a
  uniformly heated disc with its rim at ambient (``q R^2 / (4 k t)``) and two strips coupled through a dielectric
  layer, the top one heated and the bottom one convecting (2 x 2 eigen-decomposition of the coupled fin ODEs).
* **P1** - the plane-pair cavity FEM (:mod:`pcb_em_sim.solvers.pdn`): a 100 x 60 mm rectangular cavity
  (d = 0.487 mm, er 4.4): lowest resonances ``f_mn = c / (2 sqrt(er)) sqrt((m/a)^2 + (n/b)^2)`` from the FEM
  eigenproblem and from the peak of the swept |Z(f)|, the low-frequency |Z| against ``1 / (2 pi f C)``, and the
  radial spreading impedance of a via in a shorted disc cavity against ``Z_s ln(b/a) / (2 pi)``.
"""
from __future__ import annotations

import math
import time
from pathlib import Path

import numpy as np
from shapely.geometry import Point, box

from ..provenance import fem_versions, provenance
from ..solvers.convergence import richardson
from ..solvers import pdn as PD
from ..solvers import thermal as TH
from .model import COPPER, ReferenceModel, fr4
from .registry import Case, analytic_row, register

TOL_PCT = 5.0
T1 = dict(L=40e-3, W=4e-3, t=35e-6, q=1000.0, h_top=10.0, h_bottom=10.0, R=10e-3, g=200.0, h_two=10.0)
P1 = dict(a=100e-3, b=60e-3, d=0.487e-3, er=4.4, tan_d=0.02, port=(5e-3, 5e-3), r_via=0.15e-3, f_low=1e4,
          A=0.3e-3, B=10e-3, f_spread=1e6)


# ---------------------------------------------------------------------------------------------
# T1
# ---------------------------------------------------------------------------------------------
def _t1_model() -> ReferenceModel:
    p = dict(T1)
    return ReferenceModel(
        "T1", "Uniformly heated 35 um Cu strip / disc / two coupled strips (exact fin and disc solutions)",
        "2.5d", "heat_transfer", 0.0,
        geometry=[{"type": "rectangle", "name": "strip", "x": -p["L"] / 2, "y": -p["W"] / 2, "width": p["L"],
                   "height": p["W"], "thickness": p["t"], "material": "copper", "role": "conductor"},
                  {"type": "circle", "name": "disc", "x": 0.0, "y": 0.0, "radius": p["R"], "thickness": p["t"],
                   "material": "copper", "role": "conductor"}],
        materials=[dict(COPPER, k=TH.K_CU)],
        excitations=[{"type": "heat_source", "target": "strip", "value": p["q"]},
                     {"type": "temperature", "target": "strip_ends", "value": 0.0}],
        probes=[{"type": "point", "name": "centre", "x": 0.0, "y": 0.0, "z": 0.0, "quantity": "T_rise"}],
        outputs=[{"quantity": q, "unit": "K"} for q in ("T_fin", "T_fin_tcr", "T_disc", "T_two_top", "T_two_bottom")],
        parameters=p, reference={"kind": "exact"})


def _t1_prov(res, conv, rt, method, **extra) -> dict:
    return res.provenance(convergence=dict(conv, picard_iterations=res.iterations,
                                           heat_balance_rel=res.balance_rel),
                          entities=[{"benchmark": "T1"}], runtime_s=rt, method_detail=method, **extra)


def _run_t1(profile: str, maps_dir: Path | None = None) -> list[dict]:
    p = T1
    L, W, t, q = p["L"], p["W"], p["t"], p["q"]
    kt = TH.K_CU * t
    strip = box(-L / 2, -W / 2, L / 2, W / 2)
    ends = box(-L / 2 - 1e-3, -1, -L / 2 + 1e-9, 1).union(box(L / 2 - 1e-9, -1, L / 2 + 1e-3, 1))
    H = p["h_top"] + p["h_bottom"]
    scales = (2.0, 1.0, 0.5) if profile == "quick" else (1.0, 0.5, 0.25)
    h0 = 1.0e-3
    centre = np.array([[0.0, 0.0]])
    rows = []

    def run(build, probe_layers, name, ref, src, method):
        vals, dofs, res = {k: [] for k in probe_layers}, [], None
        t0 = time.perf_counter()
        for s in scales:
            res = TH.solve_thermal(build(h0 * s))
            for k in probe_layers:
                vals[k].append(float(res.sample(k, centre)[0]))
            dofs.append(res.dofs)
        rt = time.perf_counter() - t0
        for (k, qname), rv in zip(name, ref):
            conv = richardson(vals[k], scales, dofs)
            rows.append(analytic_row("T1", qname, vals[k][-1], rv, "K", _t1_prov(res, conv, rt, method),
                                     tolerance_pct=TOL_PCT, source=src))

    run(lambda h: TH.ThermalModel(strip, [TH.ThermalLayer("cu", kt, source=q)], [], h_top=p["h_top"],
                                  h_bottom=p["h_bottom"], dirichlet={"cu": ends}, h=h),
        ["cu"], [("cu", "T_fin")], [TH.fin_center_rise(q, kt, H, L)],
        "exact 1D fin: q/H (1 - 1/cosh(m L/2)), m = sqrt(H / k t)", "uniformly heated strip, ends at ambient")
    a = TH.ALPHA_CU
    q_tcr = q * (1 + a * (298.15 - TH.T_REF_RHO))
    run(lambda h: TH.ThermalModel(strip, [TH.ThermalLayer("cu", kt, source=q)], [], h_top=p["h_top"],
                                  h_bottom=p["h_bottom"], dirichlet={"cu": ends}, h=h, tcr=True),
        ["cu"], [("cu", "T_fin_tcr")], [TH.fin_center_rise(q_tcr, kt, H - q * a, L)],
        "exact 1D fin with rho(T) = rho20 (1 + alpha (T - 20 C)) at fixed current: a fin with H' = H - q alpha and "
        "q' = q (1 + alpha (T_amb - 20 C))", "fin with the copper TCR coupled (Picard)")
    R = p["R"]
    disc = Point(0, 0).buffer(R, quad_segs=64)
    rim = Point(0, 0).buffer(R * 1.01).difference(Point(0, 0).buffer(R * 0.99))
    run(lambda h: TH.ThermalModel(disc, [TH.ThermalLayer("cu", kt, source=q)], [], h_top=0.0, h_bottom=0.0,
                                  dirichlet={"cu": rim}, h=h),
        ["cu"], [("cu", "T_disc")], [q * R ** 2 / (4 * kt)],
        "exact: q R^2 / (4 k t) at the centre", "uniformly heated disc, rim at ambient, no convection")
    top, bot = TH.two_layer_fin(q, (kt, kt), p["g"], p["h_two"], L)
    run(lambda h: TH.ThermalModel(strip, [TH.ThermalLayer("top", kt, source=q), TH.ThermalLayer("bottom", kt)],
                                  [p["g"]], h_top=0.0, h_bottom=p["h_two"], dirichlet={"top": ends, "bottom": ends},
                                  h=h),
        ["top", "bottom"], [("top", "T_two_top"), ("bottom", "T_two_bottom")], [top, bot],
        "exact coupled fins: eigen-decomposition of k_i theta_i'' = A theta - q (2 x 2)",
        f"two strips coupled by g = {p['g']:g} W/m^2K, top heated, bottom convecting {p['h_two']:g} W/m^2K")
    return rows


# ---------------------------------------------------------------------------------------------
# P1
# ---------------------------------------------------------------------------------------------
def _p1_model() -> ReferenceModel:
    p = dict(P1)
    return ReferenceModel(
        "P1", "100 x 60 mm plane pair, d 0.487 mm, er 4.4: cavity resonances and low-frequency |Z| (exact)",
        "2.5d", "plane_pair_cavity", None,
        geometry=[{"type": "rectangle", "name": "plane", "x": 0.0, "y": 0.0, "width": p["a"], "height": p["b"],
                   "material": "FR4", "role": "domain", "thickness": p["d"]},
                  {"type": "via", "name": "port", "x": p["port"][0], "y": p["port"][1], "drill": 2 * p["r_via"],
                   "z0": 0.0, "z1": p["d"]}],
        materials=[fr4(p["er"], p["tan_d"]), COPPER],
        excitations=[{"type": "current", "target": "port", "value": 1.0}],
        probes=[{"type": "global", "quantity": "Z_port"}],
        outputs=[{"quantity": q, "unit": u} for q, u in (("f_10", "Hz"), ("f_01", "Hz"), ("f_11", "Hz"),
                                                          ("f_10_sweep", "Hz"), ("Z_low", "ohm"),
                                                          ("Z_spread", "ohm"))],
        parameters=p, reference={"kind": "exact"})


def _golden_peak(fun, a: float, b: float, n: int = 30) -> tuple[float, float]:
    """Maximum of a unimodal ``fun`` on [a, b] (log axis) by golden-section search."""
    gr = (math.sqrt(5) - 1) / 2
    la, lb = math.log(a), math.log(b)
    c, d = lb - gr * (lb - la), la + gr * (lb - la)
    fc, fd = fun(math.exp(c)), fun(math.exp(d))
    for _ in range(n):
        if fc > fd:
            lb, d, fd = d, c, fc
            c = lb - gr * (lb - la)
            fc = fun(math.exp(c))
        else:
            la, c, fc = c, d, fd
            d = la + gr * (lb - la)
            fd = fun(math.exp(d))
    x = math.exp((la + lb) / 2)
    return x, fun(x)


def _run_p1(profile: str, maps_dir: Path | None = None) -> list[dict]:
    p = P1
    a, b, d, er = p["a"], p["b"], p["d"], p["er"]
    rows = []
    hs = (4e-3, 2e-3, 1e-3) if profile == "quick" else (2e-3, 1e-3, 0.5e-3)
    t0 = time.perf_counter()
    eig, dofs, solver = [], [], None
    for h in hs:
        m = PD.PlanePairModel(box(0, 0, a, b), [PD.CavityRegion(None, [PD.Cavity(d, er, p["tan_d"])], "cavity")],
                              [PD.Lumped("port", *p["port"], kind="port", radius=p["r_via"])], h=h,
                              description="P1 rectangular cavity")
        solver = PD.PlanePairSolver(m)
        eig.append(solver.eigenmodes(4))
        dofs.append(solver.dofs)
    rt = time.perf_counter() - t0
    ana = PD.rect_modes(a, b, er, 4)
    src = "analytic plane-pair cavity f_mn = c / (2 sqrt(er)) sqrt((m/a)^2 + (n/b)^2) (open edges)"
    for k, name in enumerate(("f_10", "f_01", "f_11")):
        mode = next(r for r in ana if (r["m"], r["n"]) == {"f_10": (1, 0), "f_01": (0, 1), "f_11": (1, 1)}[name])
        idx = int(np.argmin([abs(f - mode["f_hz"]) for f in eig[-1]]))
        vals = [min(e, key=lambda f: abs(f - mode["f_hz"])) for e in eig]
        conv = richardson(vals, [h / hs[0] for h in hs], dofs)
        prov = solver.provenance(convergence=conv, entities=[{"benchmark": "P1"}], runtime_s=rt,
                                 method_detail=f"lossless generalised eigenproblem K v = w^2 M v, mode {idx + 1}")
        prov["frequency_hz"] = vals[-1]
        rows.append(analytic_row("P1", name, vals[-1], mode["f_hz"], "Hz", prov, tolerance_pct=TOL_PCT,
                                 source=src + f", (m, n) = ({mode['m']}, {mode['n']})"))
    # swept |Z| peak near f_10 (lossy, tan d 0.02): golden-section refinement of the log sweep's peak
    t1 = time.perf_counter()
    freqs = PD.log_frequencies(1e7, 1e9, 61)
    z = np.abs(solver.impedance(freqs))
    f10 = ana[0]["f_hz"]
    band = (freqs > 0.5 * f10) & (freqs < 0.5 * (f10 + ana[1]["f_hz"]))
    kk = np.flatnonzero(band)[int(np.argmax(z[band]))]
    fp, zp = _golden_peak(lambda f: float(abs(solver.impedance([f])[0])), freqs[kk - 1], freqs[kk + 1], 25)
    prov = solver.provenance(freqs, entities=[{"benchmark": "P1"}], runtime_s=time.perf_counter() - t1,
                             method_detail="peak of |Z_port(f)| (tan d 0.02, copper plates): 61-point log sweep, then "
                                           "golden-section search", Z_peak_ohm=zp,
                             convergence={"method": "golden-section search on the log-frequency axis, 25 steps",
                                          "bracket_hz": [float(freqs[kk - 1]), float(freqs[kk + 1])]})
    rows.append(analytic_row("P1", "f_10_sweep", fp, f10, "Hz", prov, tolerance_pct=TOL_PCT,
                             source=src + " (1, 0); the lossy peak sits within ~0.1 % of the lossless mode"))
    # low-frequency |Z| = 1 / (2 pi f C)
    f = p["f_low"]
    zl = abs(solver.impedance([f])[0])
    C = PD.EPS0 * er * a * b / d
    prov = solver.provenance([f], entities=[{"benchmark": "P1"}], method_detail="|Z_port| at 10 kHz",
                             convergence={"method": "mesh levels", "levels": [{"h_m": h} for h in hs]},
                             C_plane_f=solver.capacitance())
    rows.append(analytic_row("P1", "Z_low", zl, 1.0 / (2 * math.pi * f * C * math.hypot(1, p["tan_d"])), "ohm", prov,
                             tolerance_pct=TOL_PCT,
                             source="parallel-plate capacitor |Z| = 1 / (2 pi f C |1 - j tan d|), C = eps0 er a b / d"))
    # radial spreading impedance of a via in a shorted disc cavity (k r << 1): Z = Z_s ln(B/A) / (2 pi)
    A, B, fs = p["A"], p["B"], p["f_spread"]
    outer = Point(0, 0).buffer(B * 1.002, quad_segs=64)
    ring = outer.difference(Point(0, 0).buffer(B, quad_segs=64))
    ms = PD.PlanePairModel(outer, [PD.CavityRegion(None, [PD.Cavity(d, er, 0.0)], "disc")],
                           [PD.Lumped("port", 0, 0, kind="port", radius=A),
                            PD.Lumped("rim", 0, 0, kind="short", shape=ring)],
                           h=0.5e-3 if profile == "quick" else 0.25e-3, h_fine=A / 3, circle_segments=64)
    t2 = time.perf_counter()
    ss = PD.PlanePairSolver(ms)
    zs_ = abs(ss.impedance([fs])[0])
    zs_ref = abs((1j * 2 * math.pi * fs * PD.MU0 * d + 2 * PD.surface_impedance(fs, ms.t_cu, ms.rho))
                 * math.log(B / A) / (2 * math.pi))
    prov = ss.provenance([fs], entities=[{"benchmark": "P1"}], runtime_s=time.perf_counter() - t2,
                         method_detail="via (r 0.3 mm) at the centre of a disc cavity shorted at r 10 mm, 1 MHz")
    rows.append(analytic_row("P1", "Z_spread", zs_, zs_ref, "ohm", prov, tolerance_pct=TOL_PCT,
                             source="radial line, k r << 1: |Z| = |(j w mu0 d + 2 Z_surf) ln(b/a) / (2 pi)| "
                                    "(spreading inductance mu0 d ln(b/a) / 2 pi plus plate impedance)"))
    return rows


register(Case("T1", "T1", "2.5D heat spreading: heated strip / disc / coupled strips (exact)", "exact",
              ["T_fin", "T_fin_tcr", "T_disc", "T_two_top", "T_two_bottom"], _t1_model, _run_t1, 0.5,
              exportable=False))
register(Case("P1", "P1", "Plane-pair cavity: resonances and |Z| (exact)", "exact",
              ["f_10", "f_01", "f_11", "f_10_sweep", "Z_low", "Z_spread"], _p1_model, _run_p1, 0.8,
              exportable=False))
