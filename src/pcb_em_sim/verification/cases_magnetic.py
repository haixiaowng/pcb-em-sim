"""Loop-inductance and near-field benchmarks: V5a/V5b (tier-1 PEEC, tier-2 DOLFINx) and V8a/V8b (Biot-Savart).

* V5a: 20 x 10 mm rectangular loop of round wire r 0.25 mm. Tier-1 PEEC L at DC and 1 MHz (Richardson over the
  wire's filament subdivision) against the pinned thin-wire references, plus ``L_dc_tier2`` from the DOLFINx 3D
  magnetostatic octant model (PASS within 5 %).
* V5b: PCB U-loop, 1 mm x 35 um trace over a 30 x 20 mm, 35 um return plane 0.2 mm below (centre to centre),
  closed by a 0.3 mm via; port across the gap at the open end, sized to the 1 x 1 mm trace-end footprint, with
  its current column. SELF-REF (Richardson over three sheet-grid refinements) until COMSOL/Maxwell results exist.
* V8a: circular filament loop R 10 mm, 1 A, H on the axis at 5 mm (polygon refinement 32/64/128 segments).
* V8b: the V5a loop carrying 1 A: H at the centre and the 41 x 41 |H| map at z = 5 mm from the PEEC filament
  currents by Biot-Savart (``V8b_H.csv``); the map L2 is against the exact filament field.
"""
from __future__ import annotations

import math
import time
from pathlib import Path

import numpy as np
from shapely.geometry import box
from shapely.ops import unary_union

from .. import __version__
from ..provenance import provenance, solver_versions
from ..solvers import biot_savart as bs
from ..solvers import peec
from ..solvers.convergence import richardson
from ..solvers.peec_board import GridSpec, PadSpec, SheetLayer, ViaSpec, loop_model
from ..tier0 import closed_forms as T0
from .model import AIR, COPPER, ReferenceModel
from .references import reference
from .registry import Case, exact_row, register, self_ref_row

PEEC_SOLVER = "pcb-em-sim PEEC (filament partial inductances + dense mesh-current LU)"
ACCURACY_NOTE = ("Tier-1 PCB loop-L accuracy: about 1-2 % at DC (three engines agree in the J1 trials) and "
                 "about 3-5 % at 1 MHz until V5b is run against COMSOL/Maxwell (the 1 MHz return-current "
                 "redistribution is the uncertain part).")

V5A = dict(a=0.02, b=0.01, r=0.25e-3, rho=1.72e-8, f=1e6)
V5B = dict(loop_w=20e-3, loop_h=10e-3, trace_w=1e-3, t=35e-6, gap=0.2e-3, plane_x=30e-3, plane_y=20e-3,
           via_drill=0.3e-3, port_size=1e-3, rho=1.72e-8, f=1e6)
V8A = dict(R=0.01, z=0.005, I=1.0)


def _peec_versions() -> str:
    return f"pcb-em-sim {__version__}; " + solver_versions("numpy", "scipy", "shapely")


def _rect_corners(a: float, b: float) -> list[tuple[float, float, float]]:
    return [(-a / 2, -b / 2, 0.0), (a / 2, -b / 2, 0.0), (a / 2, b / 2, 0.0), (-a / 2, b / 2, 0.0)]


# ---------------------------------------------------------------------------------------------
# models (export-reference)
# ---------------------------------------------------------------------------------------------
def _v5a_model() -> ReferenceModel:
    p = V5A
    a, b, r = p["a"], p["b"], p["r"]
    segs = []
    for k, (c0, c1) in enumerate(zip(_rect_corners(a, b), _rect_corners(a, b)[1:] + _rect_corners(a, b)[:1])):
        segs.append({"type": "wire", "name": f"side{k + 1}", "x0": c0[0], "y0": c0[1], "z0": 0.0,
                     "x1": c1[0], "y1": c1[1], "z1": 0.0, "radius": r, "material": "copper",
                     "role": "conductor"})
    return ReferenceModel(
        "V5a", "20 x 10 mm rectangular loop (centre line) of round copper wire r 0.25 mm: loop L at DC and 1 MHz",
        "3d", "magnetoquasistatic", p["f"], geometry=segs + [{"type": "box", "name": "air", "x": -0.1, "y": -0.1,
                                                              "z": -0.1, "width": 0.2, "height": 0.2, "depth": 0.2,
                                                              "material": "air", "role": "domain"}],
        materials=[dict(COPPER, sigma=1 / p["rho"]), AIR],
        excitations=[{"type": "current", "target": "side1", "value": 1.0},
                     {"type": "open_boundary", "target": "air", "value": 0.0}],
        probes=[{"type": "global", "quantity": "L_dc"}, {"type": "global", "quantity": "L_1MHz"}],
        outputs=[{"quantity": "L_dc", "unit": "H"}, {"quantity": "L_1MHz", "unit": "H"}],
        parameters=dict(p), reference={"kind": "exact"},
        notes=["closed loop; a coil-domain current of 1 A circulates counter-clockwise (+x along side1)",
               "the tool's tier-2 run meshes one octant (two mirror planes and the loop plane are symmetry planes)",
               ACCURACY_NOTE])


def _v5b_geometry():
    p = V5B
    mm = 1e-3
    xw, yh, w = p["loop_w"] / 2, p["loop_h"] / 2, p["trace_w"] / 2
    trace = unary_union([box(-xw - w, -yh - w, -xw + w, yh + w), box(-xw - w, yh - w, xw + w, yh + w),
                         box(xw - w, -yh - w, xw + w, yh + w)])
    plane = box(-p["plane_x"] / 2, -p["plane_y"] / 2, p["plane_x"] / 2, p["plane_y"] / 2)
    s = p["port_size"] / 2
    port = box(-xw - s, -yh - s, -xw + s, -yh + s)
    del mm
    return trace, plane, port


def _v5b_model() -> ReferenceModel:
    p = V5B
    xw, yh, w = p["loop_w"] / 2, p["loop_h"] / 2, p["trace_w"]
    t, g = p["t"], p["gap"]
    geo = [
        {"type": "box", "name": "trace_left", "x": -xw - w / 2, "y": -yh - w / 2, "z": -t / 2, "width": w,
         "height": p["loop_h"] + w, "depth": t, "material": "copper", "role": "conductor"},
        {"type": "box", "name": "trace_top", "x": -xw - w / 2, "y": yh - w / 2, "z": -t / 2,
         "width": p["loop_w"] + w, "height": w, "depth": t, "material": "copper", "role": "conductor"},
        {"type": "box", "name": "trace_right", "x": xw - w / 2, "y": -yh - w / 2, "z": -t / 2, "width": w,
         "height": p["loop_h"] + w, "depth": t, "material": "copper", "role": "conductor"},
        {"type": "box", "name": "plane", "x": -p["plane_x"] / 2, "y": -p["plane_y"] / 2, "z": -g - t / 2,
         "width": p["plane_x"], "height": p["plane_y"], "depth": t, "material": "copper", "role": "conductor"},
        {"type": "cylinder", "name": "via", "x": xw, "y": -yh, "z": -g + t / 2, "radius": p["via_drill"] / 2,
         "height": g - t, "material": "copper", "role": "conductor"},
        {"type": "box", "name": "port", "x": -xw - p["port_size"] / 2, "y": -yh - p["port_size"] / 2,
         "z": -g + t / 2, "width": p["port_size"], "height": p["port_size"], "depth": g - t, "role": "port"},
        {"type": "box", "name": "air", "x": -0.06, "y": -0.06, "z": -0.06, "width": 0.12, "height": 0.12,
         "depth": 0.12, "material": "air", "role": "domain"}]
    return ReferenceModel(
        "V5b", "PCB U-loop: 1 mm x 35 um trace (20 x 10 mm) over a 30 x 20 mm 35 um return plane 0.2 mm below, "
               "closed by a 0.3 mm via; lumped port across the gap at the open end (1 x 1 mm trace-end footprint)",
        "3d", "magnetoquasistatic", p["f"], geometry=geo, materials=[dict(COPPER, sigma=1 / p["rho"]), AIR],
        excitations=[{"type": "current", "target": "port", "value": 1.0},
                     {"type": "open_boundary", "target": "air", "value": 0.0}],
        probes=[{"type": "global", "quantity": "L_dc"}, {"type": "global", "quantity": "L_1MHz"}],
        outputs=[{"quantity": "L_dc", "unit": "H"}, {"quantity": "L_1MHz", "unit": "H"}],
        parameters=dict(p), reference={"kind": "self-ref"},
        notes=["z = 0 is the trace's mid-plane; the plane's mid-plane is at z = -0.2 mm",
               "port convention (approaches report decision): the port spans the gap between the trace end and the "
               "plane, sized to the 1 x 1 mm trace-end footprint; the faces over/under the port are equipotential "
               "and the port column carries a uniform 1 A",
               ACCURACY_NOTE])


def _v8a_model() -> ReferenceModel:
    p = V8A
    return ReferenceModel(
        "V8a", "Circular filament loop R 10 mm, 1 A: H on the axis at z = 5 mm", "3d", "magnetostatics", 0.0,
        geometry=[{"type": "circle_filament", "name": "loop", "x": 0.0, "y": 0.0, "z": 0.0, "radius": p["R"],
                   "material": "copper", "role": "conductor"}],
        materials=[COPPER, AIR], excitations=[{"type": "current", "target": "loop", "value": p["I"]}],
        probes=[{"type": "point", "name": "H", "x": 0.0, "y": 0.0, "z": p["z"], "quantity": "H"}],
        outputs=[{"quantity": "H", "unit": "A/m"}], parameters=dict(p), reference={"kind": "exact"},
        notes=["the tool uses a polygonal filament (32/64/128 segments, Richardson in 1/N)"])


def _v8b_model() -> ReferenceModel:
    ref = reference("V8b", "H_peak")
    g = ref["geometry"]
    m = g["map"]
    c = g["loop_corners_m"]
    segs = [{"type": "segment", "name": f"side{k + 1}", "x0": c[k][0], "y0": c[k][1], "z0": c[k][2],
             "x1": c[(k + 1) % 4][0], "y1": c[(k + 1) % 4][1], "z1": c[(k + 1) % 4][2], "material": "copper",
             "role": "conductor"} for k in range(4)]
    return ReferenceModel(
        "V8b", "20 x 10 mm rectangular loop, 1 A: H at the centre and the 41 x 41 |H| map at z = 5 mm", "3d",
        "magnetostatics", 0.0, geometry=segs, materials=[COPPER, AIR],
        excitations=[{"type": "current", "target": "side1", "value": g["I"]}],
        probes=[{"type": "point", "name": "H_center", "x": 0.0, "y": 0.0, "z": g["z"], "quantity": "H"},
                {"type": "grid", "name": "H_map", "quantity": "H", "x0": m["x_m"][0], "x1": m["x_m"][1],
                 "y0": m["y_m"][0], "y1": m["y_m"][1], "z": m["z_m"], "nx": m["n"][0], "ny": m["n"][1],
                 "exclude_within_m": m["exclude_within_m_of_conductor"]}],
        outputs=[{"quantity": "H_center", "unit": "A/m"}, {"quantity": "H_peak", "unit": "A/m"},
                 {"quantity": "H_map", "unit": "A/m", "file": "V8b_H.csv", "format": "x,y,z,Hx,Hy,Hz"}],
        parameters={"a": g["a"], "b": g["b"], "z": g["z"], "I": g["I"]}, reference={"kind": "exact"},
        notes=["the tool computes the map from the tier-1 PEEC currents of the V5a wire loop (r 0.25 mm) by "
               "Biot-Savart; outside a round wire the field equals the centre-line filament's"])


# ---------------------------------------------------------------------------------------------
# runs
# ---------------------------------------------------------------------------------------------
def _wire_levels(profile: str) -> tuple[int, ...]:
    return (4, 8, 12) if profile == "quick" else (8, 12, 16)


def _peec_prov(method: str, res: peec.PeecResult, conv: dict | None, case: str, f: float, rt: float,
               **extra) -> dict:
    i = res.info
    return provenance(1, method, solver=PEEC_SOLVER, solver_version=_peec_versions(),
                      mesh=f"{i['n_filaments']} filaments, {i['n_nodes']} nodes, {i['n_meshes']} mesh currents",
                      dofs=i["n_meshes"], frequency_hz=f, convergence=conv, entities=[{"benchmark": case}],
                      boundary_conditions="open space (PEEC: no truncation); 1 V lumped port, 1 A normalised",
                      runtime_s=rt, accuracy_note=ACCURACY_NOTE, **extra)


def _run_v5a(profile: str, maps_dir: Path | None = None) -> list[dict]:
    p = V5A
    corners = _rect_corners(p["a"], p["b"])
    levels = _wire_levels(profile)
    t0 = time.perf_counter()
    Ls, res = [], None
    for n in levels:
        res = peec.solve(peec.wire_loop(corners, p["r"], sigma=1 / p["rho"], nsub=n), [0.0, p["f"]])
        Ls.append(res.L)
    rt = time.perf_counter() - t0
    scales = [levels[0] / n for n in levels]
    dofs = None
    cc_dc = [{"method": "Ruehli/Grover thin-wire partial inductance + mu0/8pi internal (tier 0)",
              "value": T0.rect_loop_inductance(p["a"], p["b"], p["r"], dc=True).value}]
    cc_ac = [{"method": "Ruehli/Grover thin-wire partial inductance, surface current (tier 0, f -> inf)",
              "value": T0.rect_loop_inductance(p["a"], p["b"], p["r"], dc=False).value}]
    from . import peec_validators as PV
    xc = PV.cross_checks_wire_loop(p["a"], p["b"], p["r"], profile)
    rows = []
    for k, (q, f, cc) in enumerate((("L_dc", 0.0, cc_dc), ("L_1MHz", p["f"], cc_ac))):
        conv = richardson([L[k] for L in Ls], scales, dofs)
        crs = [dict(c, diff_pct_tool_vs_this=100 * (Ls[-1][k] - c["value"]) / c["value"]) for c in cc]
        crs += [dict(c, diff_pct_tool_vs_this=100 * (Ls[-1][k] - c["value"]) / c["value"])
                for c in xc.get(q, []) if c.get("value")] + [c for c in xc.get(q, []) if not c.get("value")]
        prov = _peec_prov(f"tier-1 filament PEEC (round wire as {res.model.n_filaments // 4} square filaments per "
                          "side, exact Hoer-Love/Ruehli partial inductances), loop L = "
                          + ("I^T Lp I with the DC current distribution" if f == 0 else "Im(Z)/omega"),
                          res, conv, "V5a", f, rt, cross_checks=crs,
                          R_ohm=float(res.R[k]), subdivision_levels=list(levels))
        rows.append(exact_row("V5a", q, float(Ls[-1][k]), "H", prov))
    # tier 2 (optional: a pip-only install has no DOLFINx; the tier-1 rows above stay valid)
    rows.append(_tier2_or_not_run("V5a", "L_dc_tier2", "H", lambda: _run_v5a_tier2(profile)))
    return rows


def _tier2_or_not_run(case_id: str, quantity: str, unit: str, run) -> dict:
    """Run a tier-2 row; without DOLFINx return a 'NOT RUN' row (not a failure) carrying the install hint."""
    from ..errors import FeatureUnavailable
    try:
        return run()
    except FeatureUnavailable as e:
        return {"benchmark": case_id, "quantity": quantity, "tool_value": None, "reference_value": None,
                "unit": unit, "error_pct": None, "tolerance_pct": None, "status": "NOT RUN", "self_ref_ok": None,
                "reference_source": "not run: DOLFINx unavailable (tier 2 is optional)",
                "tool_location_m": None, "peak_location_error_mm": None, "map_file": None,
                "provenance": {"tier": 2, "not_run": True, "reason": str(e)}}


def _run_v5a_tier2(profile: str) -> dict:
    from ..solvers import fem3d
    p = V5A
    scales = (1.0, 0.7, 0.5) if profile == "quick" else (0.7, 0.5, 0.35)
    t0 = time.perf_counter()
    out = [fem3d.wire_loop_inductance(p["a"], p["b"], p["r"], scale=s) for s in scales]
    rt = time.perf_counter() - t0
    conv = richardson([o["L"] for o in out], scales, [o["dofs_octant"] for o in out])
    f = out[-1]
    prov = provenance(
        2, "tier-2 3D magnetostatic FEM (A formulation), first-order Nedelec, L = 2W/I^2 from the field energy",
        solver=fem3d.SOLVER, solver_version=fem3d.versions(),
        mesh=f"gmsh tetrahedra, octant model: {f['cells_octant']} cells, {f['h_min_m'] * 1e3:.3g} mm at the wire, "
             f"graded to {12 * scales[-1]:.3g} mm",
        dofs=f["dofs_octant"], frequency_hz=0.0, convergence=conv, entities=[{"benchmark": "V5a"}],
        boundary_conditions="n x A = 0 on the 100 mm octant box and on the x = 0 / y = 0 mirror planes; "
                            "n x H = 0 on the loop plane z = 0; uniform J in two mitred cylinders",
        runtime_s=rt, solver_detail={"ksp": "cg", "pc": "hypre AMS (discrete gradient, edge constant vectors)",
                                     "rtol": 1e-10, "iterations": f["iterations"],
                                     "converged_reason": f["converged_reason"],
                                     "gauge": "eps A mass term 1e-6/(mu0 (10 mm)^2) (absorbs the discrete "
                                              "divergence of J on the faceted wire surface)"},
        symmetry="octant (x >= 0, y >= 0, z >= 0); L = 8 x octant energy",
        cross_checks=[{"method": "tier-1 PEEC (same loop)", "value": None,
                       "note": "see the V5a L_dc row"}])
    row = exact_row("V5a", "L_dc_tier2", float(f["L"]), "H", prov, ref_quantity="L_dc")
    # the finest mesh is the tool value (a lower bound: the conforming A formulation underestimates W); the
    # Richardson value is reported beside it when the three levels converge monotonically at a stable order
    ext, order = conv.get("extrapolated"), conv.get("observed_order")
    if ext is not None and conv.get("monotone") and order and 0.5 <= order <= 3.0:
        ref = row.get("reference_value")
        row["provenance"]["extrapolated"] = {
            "value": float(ext), "observed_order": float(order),
            "error_pct": 100 * (float(ext) - ref) / ref if ref else None,
            "note": "Richardson extrapolation of the three mesh levels; the row's tool value stays the finest mesh"}
    return row


def v5b_solve(scale: float, freqs=(0.0, 1e6)) -> tuple[peec.PeecResult, dict]:
    """Solve the V5b U-loop at one grid level (h_min = 0.1 mm x scale, h_max = 1 mm x scale)."""
    p = V5B
    trace, plane, port = _v5b_geometry()
    xw, yh = p["loop_w"] / 2, p["loop_h"] / 2
    win = (-p["plane_x"] / 2, -p["plane_y"] / 2, p["plane_x"] / 2, p["plane_y"] / 2)
    m, info = loop_model([SheetLayer("trace", 0.0, p["t"], trace, 1 / p["rho"]),
                          SheetLayer("plane", -p["gap"], p["t"], plane, 1 / p["rho"])], win,
                         vias=[ViaSpec(xw, -yh, p["via_drill"], ["trace", "plane"], name="via")],
                         pads=[PadSpec("port+", "trace", port), PadSpec("port-", "plane", port)],
                         port=("port+", "port-"), port_column=True,
                         grid=GridSpec(h_min=0.1e-3 * scale, h_max=1.0e-3 * scale),
                         description="V5b PCB U-loop")
    return peec.solve(m, freqs), m.meta


def _run_v5b(profile: str, maps_dir: Path | None = None) -> list[dict]:
    p = V5B
    scales = (4.0, 2.0, 1.0) if profile == "quick" else (2.0, 1.0, 0.5)
    t0 = time.perf_counter()
    Ls, Rs, dofs, res, meta = [], [], [], None, None
    for s in scales:
        res, meta = v5b_solve(s, (0.0, p["f"]))
        Ls.append(res.L)
        Rs.append(res.R)
        dofs.append(res.info["n_meshes"])
    rt = time.perf_counter() - t0
    from . import peec_validators as PV
    xc = PV.cross_checks_v5b(profile)
    rows = []
    for k, (q, f) in enumerate((("L_dc", 0.0), ("L_1MHz", p["f"]))):
        conv = richardson([L[k] for L in Ls], scales, dofs)
        crs = [dict(c, diff_pct_tool_vs_this=100 * (Ls[-1][k] - c["value"]) / c["value"]) if c.get("value")
               else c for c in xc.get(q, [])]
        vals = [float(Ls[-1][k])] + [c["value"] for c in crs if c.get("value")]
        spread = None
        if len(vals) >= 2:
            spread = {"methods": ["tool (tier-1 PEEC)"] + [c["method"].split(",")[0] for c in crs if c.get("value")],
                      "values": vals, "spread_pct": 100 * (max(vals) - min(vals)) / (sum(vals) / len(vals)),
                      "note": "spread (max - min) / mean of the tool and the available PEEC cross-checks: an "
                              "uncertainty indicator until a COMSOL/Maxwell reference exists"}
        crs.append({"method": "Ruehli/Grover rectangular trace loop without a return plane (tier 0)",
                    "value": None, "applicable": False,
                    "note": "a return plane 0.2 mm below changes L completely; no closed form applies"})
        g = meta["grid"]
        prov = _peec_prov(
            "tier-1 sheet-grid filament PEEC (trace and plane as graded cell grids, via barrel, pad-sized port "
            "with its current column), loop L = " + ("I^T Lp I with the DC current distribution" if f == 0
                                                       else "Im(Z)/omega"),
            res, conv, "V5b", f, rt, cross_checks=crs, R_ohm=float(Rs[-1][k]),
            grid={"h_min_m": g["h_min"], "h_max_m": g["h_max"], "nx": g["nx"], "ny": g["ny"]},
            levels_R_ohm=[float(R[k]) for R in Rs], cross_check_spread=spread)
        rows.append(self_ref_row("V5b", q, float(Ls[-1][k]), "H", prov))
    L1 = float(Ls[-1][0])
    rows.append(_tier2_or_not_run("V5b", "L_dc_tier2", "H", lambda: _run_v5b_tier2(profile, L1)))
    return rows


def _run_v5b_tier2(profile: str, L_tier1: float) -> dict:
    """V5b with the tier-2 board-region solver (the same code path as ``analyse --refine``), compared with the
    tier-1 PEEC value of the same loop (cross-tier SELF-REF, 5 %)."""
    from ..solvers import fem3d_region as FR
    geom = FR.u_loop_geometry(V5B)
    out = FR.solve_region(geom, "smoke" if profile == "quick" else "full", map_height=None)
    prov = dict(out["provenance"])
    prov.update(entities=[{"benchmark": "V5b"}], quantity_note="tier-2 L_dc of the U-loop over its return plane",
                cross_checks=list(prov.get("cross_checks", [])) + [
                    {"method": "tier-1 sheet-grid PEEC (V5b L_dc row, finest grid)", "value": L_tier1,
                     "diff_pct_tool_vs_this": 100 * (out["L_dc"] - L_tier1) / L_tier1}])
    row = self_ref_row("V5b", "L_dc_tier2", float(out["L_dc"]), "H", prov, converged=L_tier1, tol=5.0)
    row["reference_source"] = ("SELF-REF across tiers: the tool's own tier-1 PEEC value of the same loop "
                               "(not validated against COMSOL/Maxwell)")
    return row


def _run_v8a(profile: str, maps_dir: Path | None = None) -> list[dict]:
    p = V8A
    ns = (16, 32, 64) if profile == "quick" else (32, 64, 128)
    t0 = time.perf_counter()
    vals, res = [], None
    pt = np.array([[0.0, 0.0, p["z"]]])
    for n in ns:
        ang = 2 * np.pi * np.arange(n) / n
        corners = np.column_stack([p["R"] * np.cos(ang), p["R"] * np.sin(ang), np.zeros(n)])
        res = peec.solve(peec.filament_loop(corners), [0.0])
        vals.append(float(np.linalg.norm(res.field(pt, 0)[0])) * p["I"])
    conv = richardson(vals, [ns[0] / n for n in ns])
    prov = _peec_prov("tier-1 PEEC filament currents + exact Biot-Savart of straight segments (polygonal loop)",
                      res, conv, "V8a", 0.0, time.perf_counter() - t0,
                      cross_checks=[{"method": "exact on-axis formula I R^2 / (2 (R^2 + z^2)^1.5) (tier 0)",
                                     "value": T0.loop_axis_h(p["R"], p["z"], p["I"])}], probe_m=[0, 0, p["z"]])
    prov["cross_checks"][0]["diff_pct_tool_vs_this"] = 100 * (vals[-1] / prov["cross_checks"][0]["value"] - 1)
    return [exact_row("V8a", "H", float(vals[-1]), "A/m", prov, location=[0.0, 0.0, p["z"]])]


def _run_v8b(profile: str, maps_dir: Path | None = None) -> list[dict]:
    ref = reference("V8b", "H_peak")
    g = ref["geometry"]
    m = g["map"]
    a, b, z, I = g["a"], g["b"], g["z"], g["I"]
    nsub = 8 if profile == "quick" else 12
    t0 = time.perf_counter()
    res = peec.solve(peec.wire_loop(_rect_corners(a, b), V5A["r"], nsub=nsub), [0.0])
    pts = bs.grid(m["x_m"], m["y_m"], m["z_m"], m["n"])
    H = res.field(pts, 0) * I
    Hc = res.field(np.array([[0.0, 0.0, z]]), 0)[0] * I
    exact = bs.polygon_field(g["loop_corners_m"], I, pts)
    dist = res.conductor_distance(pts)
    keep = dist > m["exclude_within_m_of_conductor"]
    mag = np.linalg.norm(H, axis=1)
    l2 = float(np.sqrt(np.sum((H[keep] - exact[keep]) ** 2) / np.sum(exact[keep] ** 2)))
    ipk = int(np.argmax(np.where(keep, mag, -1)))
    rt = time.perf_counter() - t0
    map_file = None
    if maps_dir is not None:
        map_file = str(bs.write_map_csv(Path(maps_dir) / "V8b_H.csv", pts, H))
    h_grid = (m["x_m"][1] - m["x_m"][0]) / (m["n"][0] - 1)
    base = dict(cross_checks=[], grid=f"{m['n'][0]} x {m['n'][1]} points, z = {z * 1e3:g} mm, "
                f"{int(keep.sum())} used (excluded within {m['exclude_within_m_of_conductor'] * 1e3:g} mm of copper)")
    conv = {"method": "single PEEC solution (currents of a series loop are exact); the field is exact "
                      "Biot-Savart of the filament currents", "levels": [], "extrapolated": None,
            "error_estimate_pct": None, "monotone": None, "observed_order": None, "last_change_pct": None,
            "extrapolation_band_pct": None}
    meth = (f"tier-1 PEEC currents of the round-wire loop (r {V5A['r'] * 1e3:g} mm, {res.model.n_filaments} "
            "filaments) + exact Biot-Savart per filament")
    rows = []
    p1 = _peec_prov(meth, res, conv, "V8b", 0.0, rt, probe_m=[0.0, 0.0, z], **base)
    p1["cross_checks"] = [{"method": "exact Biot-Savart of the centre-line filament (tier 0)",
                           "value": float(np.linalg.norm(T0.biot_savart_polyline(g["loop_corners_m"], I,
                                                                                [0.0, 0.0, z])))}]
    rows.append(exact_row("V8b", "H_center", float(np.linalg.norm(Hc)), "A/m", p1, location=[0.0, 0.0, z]))
    p2 = _peec_prov(meth + "; peak of |H| over the map grid", res, conv, "V8b", 0.0, rt, h_peak_m=h_grid / 2, **base)
    rows.append(exact_row("V8b", "H_peak", float(mag[ipk]), "A/m", p2, location=[float(v) for v in pts[ipk]],
                          map_file=map_file, mirror_xy=True))
    p3 = _peec_prov(meth + "; relative L2 of the H map vs exact filament Biot-Savart", res, conv, "V8b", 0.0, rt, **base)
    row = exact_row("V8b", "map_L2", l2, "1", p3, map_file=map_file)
    row["error_pct"] = 100 * l2
    row["status"] = "PASS" if 100 * l2 <= row["tolerance_pct"] else "FAIL"
    rows.append(row)
    return rows


register(Case("V5a", "V5", "Rectangular wire loop 20 x 10 mm, r 0.25 mm: L at DC / 1 MHz (PEEC) + DOLFINx",
              "exact", ["L_dc", "L_1MHz", "L_dc_tier2"], _v5a_model, _run_v5a, 4))
register(Case("V5b", "V5", "PCB U-loop over a 30 x 20 mm return plane: L at DC / 1 MHz (PEEC) + DOLFINx region",
              "self-ref", ["L_dc", "L_1MHz", "L_dc_tier2"], _v5b_model, _run_v5b, 4))
register(Case("V8a", "V8", "Circular loop R 10 mm: H on the axis at 5 mm", "exact", ["H"], _v8a_model, _run_v8a,
              0.5))
register(Case("V8b", "V8", "Rectangular loop 20 x 10 mm: H centre, peak and 41 x 41 map at 5 mm", "exact",
              ["H_center", "H_peak", "map_L2"], _v8b_model, _run_v8b, 0.5))
