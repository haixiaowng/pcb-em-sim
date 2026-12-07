"""Benchmarks solved by the tier-1 2D cross-section FEM: V1a, V1b, V2, V3 (impedance / crosstalk),
V6a-c (AC resistance), V7a-b (clearance peak E). Geometries from the report's Verification plan table.

Each case builds its :class:`ReferenceModel` and the solver's :class:`CrossSection` from one parameter dict,
solves on three mesh levels (h ratio 2 or sqrt 2), reports the finest level as the tool value and the Richardson
extrapolation in ``provenance.convergence``.
"""
from __future__ import annotations

import time

from ..provenance import fem_versions, provenance
from ..solvers import fem2d as F
from ..solvers.convergence import richardson
from ..tier0 import closed_forms as T0
from .model import AIR, COPPER, ReferenceModel, fr4
from .registry import Case, exact_row, register, self_ref_row

SOLVER = "pcb-em-sim fem2d (scikit-fem P2 Lagrange + gmsh)"


def _levels(profile: str, quick: tuple, full: tuple) -> tuple:
    return quick if profile == "quick" else full


def _prov(method: str, *, mesh: str, dofs: int, bc: str, conv: dict | None, freq: float | None = 0.0,
          case: str, spec: F.MeshSpec, runtime: float, **extra) -> dict:
    return provenance(1, method, solver=SOLVER, solver_version=fem_versions(), mesh=mesh, dofs=dofs,
                      frequency_hz=freq, boundary_conditions=bc, convergence=conv,
                      entities=[{"benchmark": case}], mesh_spec_finest=spec.to_dict(), runtime_s=runtime, **extra)


def _cc(method: str, value: float, tool: float, **extra) -> dict:
    return {"method": method, "value": value, "diff_pct_tool_vs_this": 100 * (tool - value) / value, **extra}


# =============================================================================================
# V1 microstrip, V2 stripline
# =============================================================================================
V1 = dict(w=3.0e-3, h=1.6e-3, er=4.4, box=0.2)


def _microstrip(t: float) -> tuple[ReferenceModel, F.CrossSection]:
    p = dict(V1, t=t)
    w, h, er, W = p["w"], p["h"], p["er"], p["box"]
    cid = "V1a" if t == 0 else "V1b"
    strip = ({"type": "segment", "name": "strip", "x0": -w / 2, "y0": h, "x1": w / 2, "y1": h, "material": "copper",
              "role": "conductor"} if t == 0 else
             {"type": "rectangle", "name": "strip", "x": -w / 2, "y": h, "width": w, "height": t,
              "material": "copper", "role": "conductor"})
    model = ReferenceModel(
        cid, f"Microstrip w {w * 1e3:g} mm, h {h * 1e3:g} mm, t {t * 1e6:g} um, er {er:g}; 2 x {W * 1e3:g} mm open box",
        "2d", "electrostatics", None,
        geometry=[{"type": "rectangle", "name": "air_box", "x": -W, "y": 0.0, "width": 2 * W, "height": W,
                   "material": "air", "role": "domain"},
                  {"type": "rectangle", "name": "substrate", "x": -W, "y": 0.0, "width": 2 * W, "height": h,
                   "material": "FR4", "role": "dielectric"},
                  {"type": "segment", "name": "ground_plane", "x0": -W, "y0": 0.0, "x1": W, "y1": 0.0,
                   "material": "copper", "role": "conductor"}, strip],
        materials=[COPPER, fr4(er), AIR],
        excitations=[{"type": "voltage", "target": "strip", "value": 1.0},
                     {"type": "ground", "target": "ground_plane"},
                     {"type": "open_boundary", "target": "air_box", "value": 0.0}],
        probes=[{"type": "global", "quantity": "C"}, {"type": "global", "quantity": "C0"}],
        outputs=[{"quantity": "Z0", "unit": "ohm", "how": "1 / (c0 sqrt(C C0)), C0 = capacitance with er = 1"},
                 {"quantity": "eeff", "unit": "1", "how": "C / C0"}],
        parameters=p, reference={"kind": "exact" if t == 0 else "self-ref"})
    cond = F.Conductor("strip", "strip" if t == 0 else "rect", -w / 2, h, w, t)
    xs = F.CrossSection(("box", -W, 0.0, W, W), [cond], [F.Region("substrate", "rect", (-W, 0, W, h), er)])
    return model, xs


def _run_microstrip(t: float, profile: str) -> list[dict]:
    model, xs = _microstrip(t)
    p = model.parameters
    base = F.with_corner_balls(F.MeshSpec(p["w"] / 150, p["box"] / 20, p["w"] / 20, p["box"] / 2), xs)
    scales = _levels(profile, (2.0, 1.0, 0.5), (1.0, 0.5 ** 0.5, 0.5))
    res, t0 = [], time.perf_counter()
    for s in scales:
        r = F.capacitance_matrix(xs, base.scaled(s))
        res.append((r, F.line_parameters(r["C"], r["C0"])))
    rt = time.perf_counter() - t0
    fin = res[-1][0]
    rows = []
    hj = T0.hammerstad_jensen(p["w"], p["h"], t, p["er"])
    ipc = T0.ipc2141_microstrip(p["w"], p["h"], t, p["er"])
    for q, unit in (("Z0", "ohm"), ("eeff", "1")):
        vals = [lp[q] for _, lp in res]
        conv = richardson(vals, scales, [r["dofs"] for r, _ in res])
        cross = [_cc("Hammerstad-Jensen (tier 0)", hj[q].value, vals[-1])]
        if q == "Z0":
            cross.append(_cc("IPC-2141 (labelled comparison only)", ipc.value, vals[-1]))
        prov = _prov("2D cross-section electrostatics, C with and without dielectric (Maxwell C matrix)",
                     mesh=fin["mesh"], dofs=fin["dofs"], conv=conv, case=model.id, spec=base.scaled(scales[-1]),
                     runtime=rt, bc="strip 1 V; ground plane and open-box boundary (200 mm) 0 V",
                     cross_checks=cross)
        rows.append(exact_row(model.id, q, vals[-1], unit, prov) if t == 0 else
                    self_ref_row(model.id, q, vals[-1], unit, prov))
    return rows


V2 = dict(w=0.5e-3, b=1.0e-3, er=4.4, box_half_width=15e-3)


def _stripline() -> tuple[ReferenceModel, F.CrossSection]:
    p = dict(V2)
    w, b, er, W = p["w"], p["b"], p["er"], p["box_half_width"]
    model = ReferenceModel(
        "V2", f"Symmetric stripline w {w * 1e3:g} mm between planes {b * 1e3:g} mm apart, t = 0, er {er:g}",
        "2d", "electrostatics", None,
        geometry=[{"type": "rectangle", "name": "dielectric", "x": -W, "y": 0.0, "width": 2 * W, "height": b,
                   "material": "FR4", "role": "domain"},
                  {"type": "segment", "name": "bottom_plane", "x0": -W, "y0": 0.0, "x1": W, "y1": 0.0,
                   "material": "copper", "role": "conductor"},
                  {"type": "segment", "name": "top_plane", "x0": -W, "y0": b, "x1": W, "y1": b,
                   "material": "copper", "role": "conductor"},
                  {"type": "segment", "name": "strip", "x0": -w / 2, "y0": b / 2, "x1": w / 2, "y1": b / 2,
                   "material": "copper", "role": "conductor"}],
        materials=[COPPER, fr4(er)],
        excitations=[{"type": "voltage", "target": "strip", "value": 1.0},
                     {"type": "ground", "target": "bottom_plane"}, {"type": "ground", "target": "top_plane"},
                     {"type": "open_boundary", "target": "dielectric", "value": 0.0}],
        probes=[{"type": "global", "quantity": "C"}],
        outputs=[{"quantity": "Z0", "unit": "ohm", "how": "sqrt(er) / (c0 C) (homogeneous dielectric)"}],
        parameters=p, reference={"kind": "exact"})
    xs = F.CrossSection(("box", -W, 0.0, W, b), [F.Conductor("strip", "strip", -w / 2, b / 2, w)],
                        [F.Region("dielectric", "rect", (-W, 0, W, b), er)])
    return model, xs


def _run_stripline(profile: str) -> list[dict]:
    model, xs = _stripline()
    p = model.parameters
    base = F.with_corner_balls(F.MeshSpec(p["w"] / 200, p["b"] / 8, p["w"] / 20, 2 * p["w"]), xs)
    scales = _levels(profile, (2.0, 1.0, 0.5), (1.0, 0.5 ** 0.5, 0.5))
    res, t0 = [], time.perf_counter()
    for s in scales:
        r = F.capacitance_matrix(xs, base.scaled(s))
        res.append((r, F.line_parameters(r["C"], r["C0"])))
    vals = [lp["Z0"] for _, lp in res]
    conv = richardson(vals, scales, [r["dofs"] for r, _ in res])
    ipc = T0.ipc2141_stripline(p["w"], p["b"], 0.0, p["er"])
    prov = _prov("2D cross-section electrostatics, homogeneous dielectric", mesh=res[-1][0]["mesh"],
                 dofs=res[-1][0]["dofs"], conv=conv, case="V2", spec=base.scaled(scales[-1]),
                 runtime=time.perf_counter() - t0,
                 bc="strip 1 V; both planes 0 V; side walls at +-15 mm 0 V (30 b, negligible)",
                 cross_checks=[_cc("Cohn 1954 (tier 0, exact)", T0.cohn_stripline_raw(p["w"], p["b"], p["er"]), vals[-1]),
                               _cc("IPC-2141 (labelled comparison only)", ipc.value, vals[-1])])
    return [exact_row("V2", "Z0", vals[-1], "ohm", prov)]


# =============================================================================================
# V3 coupled microstrip: C/L matrices, Z0 even/odd, NEXT/FEXT
# =============================================================================================
V3 = dict(w=3.0e-3, s=0.2e-3, h=1.6e-3, er=4.4, box=0.2)


def _coupled() -> tuple[ReferenceModel, F.CrossSection]:
    p = dict(V3)
    w, s, h, er, W = p["w"], p["s"], p["h"], p["er"], p["box"]
    model = ReferenceModel(
        "V3", f"Coupled microstrips w {w * 1e3:g} mm, gap {s * 1e3:g} mm, h {h * 1e3:g} mm, t = 0, er {er:g}",
        "2d", "electrostatics", None,
        geometry=[{"type": "rectangle", "name": "air_box", "x": -W, "y": 0.0, "width": 2 * W, "height": W,
                   "material": "air", "role": "domain"},
                  {"type": "rectangle", "name": "substrate", "x": -W, "y": 0.0, "width": 2 * W, "height": h,
                   "material": "FR4", "role": "dielectric"},
                  {"type": "segment", "name": "ground_plane", "x0": -W, "y0": 0.0, "x1": W, "y1": 0.0,
                   "material": "copper", "role": "conductor"},
                  {"type": "segment", "name": "line1", "x0": -s / 2 - w, "y0": h, "x1": -s / 2, "y1": h,
                   "material": "copper", "role": "conductor"},
                  {"type": "segment", "name": "line2", "x0": s / 2, "y0": h, "x1": s / 2 + w, "y1": h,
                   "material": "copper", "role": "conductor"}],
        materials=[COPPER, fr4(er), AIR],
        excitations=[{"type": "terminal", "target": "line1", "value": 1.0},
                     {"type": "terminal", "target": "line2", "value": 1.0},
                     {"type": "ground", "target": "ground_plane"},
                     {"type": "open_boundary", "target": "air_box", "value": 0.0}],
        probes=[{"type": "global", "quantity": "C_matrix"}, {"type": "global", "quantity": "C0_matrix"}],
        outputs=[{"quantity": q, "unit": u} for q, u in (("Z0_even", "ohm"), ("Z0_odd", "ohm"), ("C11", "F/m"),
                                                          ("C12", "F/m"), ("L11", "H/m"), ("L12", "H/m"),
                                                          ("NEXT", "1"), ("FEXT", "1"))],
        parameters=p, reference={"kind": "self-ref", "cross_check": "Kirschning-Jansen 1984 (0.6 %)"},
        notes=["C: Maxwell capacitance matrix per metre (C12 < 0); L = mu0 eps0 inv(C0)",
               "NEXT = (L12/L11 - C12/C11)/4 (saturated backward coefficient); FEXT = -(L12/L11 + C12/C11)/2 "
               "(multiply by flight time / rise time for the far-end amplitude)"])
    xs = F.CrossSection(("box", -W, 0.0, W, W),
                        [F.Conductor("line1", "strip", -s / 2 - w, h, w), F.Conductor("line2", "strip", s / 2, h, w)],
                        [F.Region("substrate", "rect", (-W, 0, W, h), er)])
    return model, xs


def _run_coupled(profile: str) -> list[dict]:
    model, xs = _coupled()
    p = model.parameters
    base = F.with_corner_balls(F.MeshSpec(p["s"] / 20, p["box"] / 20, p["s"] / 4, p["box"] / 2), xs)
    scales = _levels(profile, (2.0, 1.0, 0.5), (1.0, 0.5 ** 0.5, 0.5))
    res, t0 = [], time.perf_counter()
    for s in scales:
        r = F.capacitance_matrix(xs, base.scaled(s))
        res.append((r, F.line_parameters(r["C"], r["C0"])))
    rt = time.perf_counter() - t0
    kj = T0.kirschning_jansen_coupled_raw(p["w"], p["s"], p["h"], p["er"])
    units = {"Z0_even": "ohm", "Z0_odd": "ohm", "C11": "F/m", "C12": "F/m", "L11": "H/m", "L12": "H/m",
             "NEXT": "1", "FEXT": "1"}
    rows = []
    for q, unit in units.items():
        vals = [float(lp[q]) for _, lp in res]
        conv = richardson(vals, scales, [r["dofs"] for r, _ in res])
        cross = [_cc("Kirschning-Jansen 1984 (tier 0, stated 0.6 %)", kj[q], vals[-1])] if q in kj else []
        prov = _prov("2D multi-conductor electrostatics: Maxwell C (with dielectric) and C0 (air) matrices, "
                     "L = mu0 eps0 inv(C0)", mesh=res[-1][0]["mesh"], dofs=res[-1][0]["dofs"], conv=conv,
                     case="V3", spec=base.scaled(scales[-1]), runtime=rt,
                     bc="one line at 1 V, the other 0 V (per excitation); ground plane and open box 0 V",
                     cross_checks=cross)
        rows.append(self_ref_row("V3", q, vals[-1], unit, prov))
    return rows


# =============================================================================================
# V6 AC resistance (2D eddy currents)
# =============================================================================================
V6A = dict(d=1.0e-3, f=1e6, rho=1.72e-8)
V6B = dict(d=1.0e-3, spacing=1.5e-3, f=1e6, rho=1.72e-8, box_radius=30e-3)
V6C = dict(w=1.0e-3, t=35e-6, h=0.2e-3, plane_width=20e-3, plane_t=35e-6, f=10e6, rho=1.72e-8, er=4.4,
           box_radius=40e-3)


def _v6_model(cid: str) -> tuple[ReferenceModel, F.CrossSection, dict]:
    if cid == "V6a":
        p = dict(V6A)
        a, Rb = p["d"] / 2, p["d"]
        cu = dict(COPPER, sigma=1 / p["rho"])
        model = ReferenceModel(
            "V6a", f"Isolated round Cu wire d {p['d'] * 1e3:g} mm at {p['f'] / 1e6:g} MHz (coaxial return at r = d)",
            "2d", "magnetoquasistatic", p["f"],
            geometry=[{"type": "circle", "name": "air", "x": 0.0, "y": 0.0, "radius": Rb, "material": "air",
                       "role": "domain"},
                      {"type": "circle", "name": "wire", "x": 0.0, "y": 0.0, "radius": a, "material": "copper",
                       "role": "conductor"}],
            materials=[cu, AIR],
            excitations=[{"type": "current", "target": "wire", "value": 1.0},
                         {"type": "open_boundary", "target": "air", "value": 0.0}],
            probes=[{"type": "global", "quantity": "R_ac"}],
            outputs=[{"quantity": "Rac_Rdc", "unit": "1", "how": "loss / (I^2 R_dc), R_dc = 1 / (sigma area)"}],
            parameters=p, reference={"kind": "exact"},
            notes=["A_z = 0 at r = d: a coaxial return leaves the axisymmetric current distribution unchanged"])
        xs = F.CrossSection(("disk", Rb), [F.Conductor("wire", "circle", 0.0, 0.0, r=a, sigma=1 / p["rho"])])
        return model, xs, {"wire": 1.0}
    if cid == "V6b":
        p = dict(V6B)
        a, s, Rb = p["d"] / 2, p["spacing"], p["box_radius"]
        cu = dict(COPPER, sigma=1 / p["rho"])
        model = ReferenceModel(
            "V6b", f"Go-return pair of {p['d'] * 1e3:g} mm Cu wires, {s * 1e3:g} mm centre spacing, "
                   f"{p['f'] / 1e6:g} MHz (skin + proximity)", "2d", "magnetoquasistatic", p["f"],
            geometry=[{"type": "circle", "name": "air", "x": 0.0, "y": 0.0, "radius": Rb, "material": "air",
                       "role": "domain"},
                      {"type": "circle", "name": "go", "x": -s / 2, "y": 0.0, "radius": a, "material": "copper",
                       "role": "conductor"},
                      {"type": "circle", "name": "return", "x": s / 2, "y": 0.0, "radius": a, "material": "copper",
                       "role": "conductor"}],
            materials=[cu, AIR],
            excitations=[{"type": "current", "target": "go", "value": 1.0},
                         {"type": "current", "target": "return", "value": -1.0},
                         {"type": "open_boundary", "target": "air", "value": 0.0}],
            probes=[{"type": "global", "quantity": "R_ac"}],
            outputs=[{"quantity": "Rac_Rdc", "unit": "1", "how": "loop loss / (I^2 loop R_dc)"}],
            parameters=p, reference={"kind": "self-ref"})
        xs = F.CrossSection(("disk", Rb), [F.Conductor("go", "circle", -s / 2, 0.0, r=a, sigma=1 / p["rho"]),
                                           F.Conductor("return", "circle", s / 2, 0.0, r=a, sigma=1 / p["rho"])])
        return model, xs, {"go": 1.0, "return": -1.0}
    p = dict(V6C)
    w, t, h, Wp, tp, Rb = p["w"], p["t"], p["h"], p["plane_width"], p["plane_t"], p["box_radius"]
    cu = dict(COPPER, sigma=1 / p["rho"])
    model = ReferenceModel(
        "V6c", f"1 oz trace {w * 1e3:g} mm wide, {h * 1e3:g} mm above a {Wp * 1e3:g} mm wide 1 oz return plane, "
               f"{p['f'] / 1e6:g} MHz", "2d", "magnetoquasistatic", p["f"],
        geometry=[{"type": "circle", "name": "air", "x": 0.0, "y": 0.0, "radius": Rb, "material": "air",
                   "role": "domain"},
                  {"type": "rectangle", "name": "dielectric", "x": -Wp / 2, "y": 0.0, "width": Wp, "height": h,
                   "material": "FR4", "role": "dielectric"},
                  {"type": "rectangle", "name": "trace", "x": -w / 2, "y": h, "width": w, "height": t,
                   "material": "copper", "role": "conductor"},
                  {"type": "rectangle", "name": "plane", "x": -Wp / 2, "y": -tp, "width": Wp, "height": tp,
                   "material": "copper", "role": "conductor"}],
        materials=[cu, fr4(p["er"]), AIR],
        excitations=[{"type": "current", "target": "trace", "value": 1.0},
                     {"type": "current", "target": "plane", "value": -1.0},
                     {"type": "open_boundary", "target": "air", "value": 0.0}],
        probes=[{"type": "global", "quantity": "R_ac_trace"}],
        outputs=[{"quantity": "Rac_Rdc", "unit": "1", "how": "trace loss / (I^2 trace R_dc) (trace class ratio)"}],
        parameters=p, reference={"kind": "self-ref"},
        notes=["Rac_Rdc is the trace's own ratio (loss in the trace); the loop and plane ratios are in provenance"])
    xs = F.CrossSection(("disk", Rb), [F.Conductor("trace", "rect", -w / 2, h, w, t, sigma=1 / p["rho"]),
                                       F.Conductor("plane", "rect", -Wp / 2, -tp, Wp, tp, sigma=1 / p["rho"])],
                        [F.Region("dielectric", "rect", (-Wp / 2, 0.0, Wp / 2, h), p["er"])])
    return model, xs, {"trace": 1.0, "plane": -1.0}


def _run_v6(cid: str, profile: str) -> list[dict]:
    model, xs, currents = _v6_model(cid)
    p = model.parameters
    f = p["f"]
    dl = T0.skin_depth(f, p["rho"])
    if cid == "V6a":
        a = p["d"] / 2
        base = F.MeshSpec(dl / 6, a / 8, 2 * dl, 0.6 * a, lc_inside=a / 8)
        scales = _levels(profile, (4.0, 2.0, 1.0), (2.0, 1.0, 0.5))
    elif cid == "V6b":
        a = p["d"] / 2
        base = F.MeshSpec(dl / 6, p["box_radius"] / 15, 2 * dl, 10e-3, lc_inside=a / 8)
        scales = _levels(profile, (4.0, 2.0, 1.0), (2.0, 1.0, 0.5))
    else:
        base = F.MeshSpec(dl / 4, p["box_radius"] / 15, dl, 4e-3, lc_inside=p["plane_t"] / 2.5)
        # the 20 mm plane is resolved to dl/4 along its whole surface: (2, 1, 0.5) means 1.4M DOFs for a value
        # already converged to 0.02 % at (4, 2, 1)
        scales = _levels(profile, (4.0, 2.0, 1.0), (2.0, 2 ** 0.5, 1.0))
    res, t0 = [], time.perf_counter()
    for s in scales:
        res.append(F.ac_resistance(xs, base.scaled(s), f, currents))
    rt = time.perf_counter() - t0
    key = {"V6a": "wire", "V6b": "go", "V6c": "trace"}[cid]
    vals = [r["per_conductor"][key]["Rac_Rdc"] for r in res]
    conv = richardson(vals, scales, [r["dofs"] for r in res])
    fin = res[-1]
    cross = []
    if cid == "V6a":
        cross.append(_cc("skin-depth shell r/(2 delta) + 1/4 (tier 0)", p["d"] / 2 / (2 * dl) + 0.25, vals[-1]))
    elif cid == "V6c":
        cross.append(_cc("skin-depth shell, no proximity (tier 0)", T0.trace_rac(p["w"], p["t"], f, p["rho"]).value,
                         vals[-1]))
    extra = {"skin_depth_m": dl, "loop": {"R_ac_ohm_per_m": fin["R_loop"], "R_dc_ohm_per_m": fin["Rdc_loop"],
                                          "Rac_Rdc": fin["Rac_Rdc_loop"], "L_ohm_per_m": fin["L_loop_per_m"]},
             "per_conductor": {k: {kk: (vv if not isinstance(vv, complex) else [vv.real, vv.imag])
                                   for kk, vv in d.items()} for k, d in fin["per_conductor"].items()}}
    prov = _prov("2D eddy-current A_z (frequency domain), imposed conductor currents, loss integral", mesh=fin["mesh"],
                 dofs=fin["dofs"], conv=conv, case=cid, spec=base.scaled(scales[-1]), runtime=rt, freq=f,
                 bc="A_z = 0 on the outer circle; total current imposed per conductor (uniform driving field)",
                 cross_checks=cross, **extra)
    if cid == "V6a":
        return [exact_row(cid, "Rac_Rdc", vals[-1], "1", prov)]
    return [self_ref_row(cid, "Rac_Rdc", vals[-1], "1", prov)]


# =============================================================================================
# V7 clearance peak E
# =============================================================================================
V7A = dict(a=0.5e-3, D=3.0e-3, V=1000.0, box_radius=60e-3)
V7B = dict(w=1.0e-3, t=35e-6, r=17.5e-6, gap=0.5e-3, h=1.6e-3, er=4.4, V=1000.0, box_radius=60e-3)


def _v7_model(cid: str) -> tuple[ReferenceModel, F.CrossSection, dict]:
    if cid == "V7a":
        p = dict(V7A)
        a, D, V, Rb = p["a"], p["D"], p["V"], p["box_radius"]
        model = ReferenceModel(
            "V7a", f"Two parallel cylinders r {a * 1e3:g} mm, centres {D * 1e3:g} mm apart, {V:g} V", "2d",
            "electrostatics", None,
            geometry=[{"type": "circle", "name": "air", "x": 0.0, "y": 0.0, "radius": Rb, "material": "air",
                       "role": "domain"},
                      {"type": "circle", "name": "cyl_pos", "x": D / 2, "y": 0.0, "radius": a, "material": "copper",
                       "role": "conductor"},
                      {"type": "circle", "name": "cyl_neg", "x": -D / 2, "y": 0.0, "radius": a,
                       "material": "copper", "role": "conductor"}],
            materials=[COPPER, AIR],
            excitations=[{"type": "voltage", "target": "cyl_pos", "value": V / 2},
                         {"type": "voltage", "target": "cyl_neg", "value": -V / 2},
                         {"type": "open_boundary", "target": "air", "value": 0.0}],
            probes=[{"type": "boundary_max", "target": "cyl_pos", "quantity": "normE"}],
            outputs=[{"quantity": "E_peak", "unit": "V/m"}, {"quantity": "E_peak_location", "unit": "m"}],
            parameters=p, reference={"kind": "exact"},
            notes=["solved as the half x >= 0 with V = 0 on x = 0 (exact by antisymmetry)"])
        xs = F.CrossSection(("half_disk", Rb), [F.Conductor("cyl_pos", "circle", D / 2, 0.0, r=a)], symmetry="odd")
        return model, xs, {"cyl_pos": V / 2}
    p = dict(V7B)
    w, t, r, g, h, er, V, Rb = p["w"], p["t"], p["r"], p["gap"], p["h"], p["er"], p["V"], p["box_radius"]
    model = ReferenceModel(
        "V7b", f"Two coplanar 1 oz traces w {w * 1e3:g} mm, edge radius {r * 1e6:g} um, gap {g * 1e3:g} mm, "
               f"on {h * 1e3:g} mm FR-4 (resin up to half the copper height), {V:g} V", "2d", "electrostatics", None,
        geometry=[{"type": "circle", "name": "air", "x": 0.0, "y": 0.0, "radius": Rb, "material": "air",
                   "role": "domain"},
                  {"type": "rectangle", "name": "laminate", "x": -Rb, "y": -h, "width": 2 * Rb, "height": h + t / 2,
                   "material": "FR4", "role": "dielectric"},
                  {"type": "rectangle", "name": "trace_pos", "x": g / 2, "y": 0.0, "width": w, "height": t,
                   "corner_radius": r, "material": "copper", "role": "conductor"},
                  {"type": "rectangle", "name": "trace_neg", "x": -g / 2 - w, "y": 0.0, "width": w, "height": t,
                   "corner_radius": r, "material": "copper", "role": "conductor"}],
        materials=[COPPER, fr4(er), AIR],
        excitations=[{"type": "voltage", "target": "trace_pos", "value": V / 2},
                     {"type": "voltage", "target": "trace_neg", "value": -V / 2},
                     {"type": "open_boundary", "target": "air", "value": 0.0}],
        probes=[{"type": "boundary_max", "target": "trace_pos", "quantity": "normE"}],
        outputs=[{"quantity": "E_peak", "unit": "V/m"}, {"quantity": "E_peak_location", "unit": "m"}],
        parameters=p, reference={"kind": "self-ref"},
        notes=["edges fully rounded (r = t/2) so the peak field is mesh-independent (report Tolerances, "
               "clarification 1)",
               "the laminate surface is at half the copper height (resin pressed around the lower rounded edge): "
               "it meets the copper at right angles, a well-posed junction; a copper edge resting tangentially on "
               "the laminate leaves an air cusp whose field does not converge",
               "solved as the half x >= 0 with V = 0 on x = 0 (antisymmetry)"])
    xs = F.CrossSection(("half_disk", Rb), [F.Conductor("trace_pos", "rect", g / 2, 0.0, w, t, r=r)],
                        [F.Region("laminate", "rect", (0.0, -h, Rb, t / 2), er)], symmetry="odd")
    return model, xs, {"trace_pos": V / 2}


def _run_v7(cid: str, profile: str) -> list[dict]:
    model, xs, volts = _v7_model(cid)
    p = model.parameters
    if cid == "V7a":
        a, Rb = p["a"], p["box_radius"]
        base = F.MeshSpec(a / 100, Rb / 15, a / 10, Rb / 2)
        # ratio-2 levels: gmsh meshes are not nested, and with a sqrt(2) ratio the mesh noise in the two
        # differences dominates the observed order of this first-order (recovered peak) quantity
        scales = _levels(profile, (2.0, 1.0, 0.5), (1.0, 0.5, 0.25))
    else:
        r, g = p["r"], p["gap"]
        base = F.MeshSpec(r / 4, p["box_radius"] / 15, r, 3e-3, balls=[(g / 2 + r, r, 1.3 * r, r / 40)])
        scales = _levels(profile, (1.0, 0.5, 0.25), (0.5, 0.25 * 2 ** 0.5, 0.25))
    res, t0 = [], time.perf_counter()
    for s in scales:
        res.append(F.peak_surface_field(xs, base.scaled(s), volts))
    rt = time.perf_counter() - t0
    vals = [r["E_peak"] for r in res]
    conv = richardson(vals, scales, [r["dofs"] for r in res])
    fin = res[-1]
    loc = fin["location"]
    gap = (p["D"] - 2 * p["a"]) if cid == "V7a" else p["gap"]
    naive = T0.clearance_screen(p["V"], gap, copper_t=p.get("t", 2 * p.get("a", 0.0)))
    cross = [_cc("naive V/gap screen (tier 0, screen only)", naive.value, vals[-1]),
             _cc("tier-0 conservative flag bound (rounded-edge two-cylinder model x 1.25)",
                 naive.provenance["E_bound_v_per_m"], vals[-1])]
    if cid == "V7a":
        cross.append(_cc("exact image solution", T0.two_cylinder_peak_e(p["a"], p["D"], p["V"]), vals[-1]))
    prov = _prov("2D electrostatics, peak |E| on the conductor surface by consistent flux recovery "
                 "(eps-weighted boundary projection of the FE residual)", mesh=fin["mesh"], dofs=fin["dofs"],
                 conv=conv, case=cid, spec=base.scaled(scales[-1]), runtime=rt,
                 bc="conductors at +-V/2 (half model: V = 0 on the symmetry line x = 0); open circle 0 V",
                 cross_checks=cross, h_peak_m=fin["h_cell"], peak_conductor=fin["conductor"],
                 er_at_peak=fin["per_conductor"][fin["conductor"]].get("er_at_peak"))
    if cid == "V7a":
        return [exact_row(cid, "E_peak", vals[-1], "V/m", prov, location=loc)]
    return [self_ref_row(cid, "E_peak", vals[-1], "V/m", prov, location=loc)]


# =============================================================================================
# registration
# =============================================================================================
register(Case("V1a", "V1", "Microstrip Z0 / eps_eff, t = 0 (Hammerstad-Jensen)", "exact", ["Z0", "eeff"],
              lambda: _microstrip(0.0)[0], lambda prof, md=None: _run_microstrip(0.0, prof), 2))
register(Case("V1b", "V1", "Microstrip Z0 / eps_eff, t = 35 um (converged FEM)", "self-ref", ["Z0", "eeff"],
              lambda: _microstrip(35e-6)[0], lambda prof, md=None: _run_microstrip(35e-6, prof), 2))
register(Case("V2", "V2", "Stripline Z0 (Cohn exact)", "exact", ["Z0"],
              lambda: _stripline()[0], lambda prof, md=None: _run_stripline(prof), 2))
register(Case("V3", "V3", "Coupled microstrip C/L matrices, Z0 even/odd, NEXT/FEXT", "self-ref",
              ["Z0_even", "Z0_odd", "C11", "C12", "L11", "L12", "NEXT", "FEXT"],
              lambda: _coupled()[0], lambda prof, md=None: _run_coupled(prof), 4))
for _cid, _kind, _title in (("V6a", "exact", "Rac/Rdc isolated round wire 1 MHz (Bessel exact)"),
                            ("V6b", "self-ref", "Rac/Rdc go-return wire pair 1 MHz"),
                            ("V6c", "self-ref", "Rac/Rdc 1 oz trace over plane 10 MHz")):
    register(Case(_cid, "V6", _title, _kind, ["Rac_Rdc"], (lambda c=_cid: _v6_model(c)[0]),
                  (lambda prof, md=None, c=_cid: _run_v6(c, prof)), 3))
for _cid, _kind, _title in (("V7a", "exact", "Peak E two cylinders (exact images)"),
                            ("V7b", "self-ref", "Peak E coplanar traces with rounded edges")):
    register(Case(_cid, "V7", _title, _kind, ["E_peak"], (lambda c=_cid: _v7_model(c)[0]),
                  (lambda prof, md=None, c=_cid: _run_v7(c, prof)), 2))

