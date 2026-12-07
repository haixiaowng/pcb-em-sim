"""Benchmarks solved by the tier-1 2.5D DC sheet FEM: V4a (via in a disc, exact) and V4b (50 x 50 mm plane,
2 A in at one via, out at four vias: 9 probe voltages and a |J| map, self-ref).
"""
from __future__ import annotations

import csv
import time
from pathlib import Path

import numpy as np
from shapely.geometry import Point, box

from ..provenance import fem_versions, provenance
from ..solvers.convergence import richardson
from ..solvers.sheet_dc import SheetDCModel, SheetLayer, Terminal, ViaLink, exclude_near, grid_points, solve_sheet_dc
from ..tier0 import closed_forms as T0
from .model import COPPER, ReferenceModel
from .registry import Case, exact_row, register, self_ref_row

SOLVER = "pcb-em-sim sheet_dc (scikit-fem P2 + gmsh + SciPy SuperLU)"

V4A = dict(a=0.15e-3, b=10e-3, t=35e-6, rho=1.72e-8, I=1.0)
V4B = dict(L=50e-3, t=35e-6, rho=1.72e-8, drill=0.3e-3, I=2.0,
           source=(-15e-3, -15e-3), sinks=[(15e-3, 15e-3), (15e-3, -5e-3), (-5e-3, 15e-3), (5e-3, 5e-3)],
           probes=[(x, y) for y in (-12.5e-3, 0.0, 12.5e-3) for x in (-12.5e-3, 0.0, 12.5e-3)],
           grid_n=41, exclude=0.2e-3)


def _prov(method: str, res, conv: dict | None, case: str, rt: float, **extra) -> dict:
    nt = sum(lm.fm.n_triangles for lm in res.meshes)
    return provenance(1, method, solver=SOLVER, solver_version=fem_versions(),
                      mesh=f"gmsh triangles, {nt} elements, h = {res.model.h * 1e3:.3g} mm, "
                           f"{(res.model.h_terminal or res.model.h / 4) * 1e6:.3g} um at terminals",
                      dofs=res.dofs, frequency_hz=0.0, convergence=conv, entities=[{"benchmark": case}],
                      boundary_conditions="equipotential terminals; insulating copper edges", runtime_s=rt,
                      current_balance_rel=res.balance_rel, **extra)


# ---------------------------------------------------------------------------------------------
# V4a
# ---------------------------------------------------------------------------------------------
def _v4a_model() -> ReferenceModel:
    p = dict(V4A)
    return ReferenceModel(
        "V4a", f"Via r {p['a'] * 1e3:g} mm in a {p['t'] * 1e6:g} um Cu disc, rim r {p['b'] * 1e3:g} mm at 0 V",
        "2.5d", "dc_conduction", 0.0,
        geometry=[{"type": "circle", "name": "disc", "x": 0.0, "y": 0.0, "radius": p["b"], "z": 0.0,
                   "thickness": p["t"], "material": "copper", "role": "conductor"},
                  {"type": "circle", "name": "via_hole", "x": 0.0, "y": 0.0, "radius": p["a"], "role": "hole"}],
        materials=[dict(COPPER, sigma=1 / p["rho"])],
        excitations=[{"type": "current", "target": "via_hole", "value": p["I"]},
                     {"type": "ground", "target": "disc_rim"}],
        probes=[{"type": "global", "quantity": "V_via"}],
        outputs=[{"quantity": "R_dc", "unit": "ohm", "how": "V_via / I"}], parameters=p,
        reference={"kind": "exact"})


def _run_v4a(profile: str, maps_dir: Path | None = None) -> list[dict]:
    p = V4A
    a, b, t = p["a"], p["b"], p["t"]
    # disc slightly larger than b: the 0 V terminal is the ring b..b+eps, so the held rim is exactly r = b
    eps = b * 0.002
    disc = Point(0, 0).buffer(b + eps, quad_segs=64)
    ring = disc.difference(Point(0, 0).buffer(b, quad_segs=64))
    scales = (2.0, 1.0, 0.5) if profile == "quick" else (1.0, 0.5, 0.25)
    vals, dofs, t0 = [], [], time.perf_counter()
    res = None
    for s in scales:
        m = SheetDCModel([SheetLayer("disc", disc, t, 0.0, p["rho"])], [ViaLink(0, 0, 2 * a, ["disc"], name="via")],
                         [Terminal("via", layer="disc", via="via", current=p["I"]),
                          Terminal("rim", layer="disc", shape=ring, voltage=0.0)],
                         h=b / 8 * s, h_terminal=a / 6 * s, order=2, circle_segments=256)
        res = solve_sheet_dc(m)
        vals.append(res.terminal_voltage["via"] / p["I"])
        dofs.append(res.dofs)
    conv = richardson(vals, scales, dofs)
    prov = _prov("2.5D DC sheet FEM (P2), equipotential via rim with 1 A, rim at 0 V", res, conv, "V4a",
                 time.perf_counter() - t0,
                 cross_checks=[{"method": "rho ln(b/a) / (2 pi t) (tier 0, exact)",
                                "value": T0.annulus_resistance(a, b, t, p["rho"]).value}])
    return [exact_row("V4a", "R_dc", vals[-1], "ohm", prov)]


# ---------------------------------------------------------------------------------------------
# V4b
# ---------------------------------------------------------------------------------------------
def _v4b_model() -> ReferenceModel:
    p = V4B
    L, d = p["L"], p["drill"]
    geo = [{"type": "rectangle", "name": "plane", "x": -L / 2, "y": -L / 2, "width": L, "height": L, "z": 0.0,
            "thickness": p["t"], "material": "copper", "role": "conductor"},
           {"type": "circle", "name": "via_in", "x": p["source"][0], "y": p["source"][1], "radius": d / 2,
            "role": "hole"}]
    exc = [{"type": "current", "target": "via_in", "value": p["I"]}]
    for k, (x, y) in enumerate(p["sinks"], 1):
        geo.append({"type": "circle", "name": f"via_out{k}", "x": x, "y": y, "radius": d / 2, "role": "hole"})
        exc.append({"type": "ground", "target": f"via_out{k}"})
    probes = [{"type": "point", "name": f"V_probe{k}", "x": x, "y": y, "z": 0.0, "quantity": "V"}
              for k, (x, y) in enumerate(p["probes"], 1)]
    probes.append({"type": "grid", "name": "J_map", "quantity": "J", "x0": -L / 2, "x1": L / 2, "y0": -L / 2,
                   "y1": L / 2, "z": 0.0, "nx": p["grid_n"], "ny": p["grid_n"], "exclude_within_m": p["exclude"]})
    return ReferenceModel(
        "V4b", "50 x 50 mm 1 oz Cu plane, 2 A injected at one 0.3 mm via, extracted at four 0.3 mm vias held at "
               "0 V; 9 probe voltages and the |J| map", "2.5d", "dc_conduction", 0.0,
        geometry=geo, materials=[dict(COPPER, sigma=1 / p["rho"])], excitations=exc, probes=probes,
        outputs=[{"quantity": f"V_probe{k}", "unit": "V"} for k in range(1, 10)] +
                [{"quantity": "J_map", "unit": "A/m^2", "file": "V4b_J.csv", "format": "x,y,z,Jx,Jy,Jz"}],
        parameters={k: (list(map(list, v)) if k in ("sinks", "probes") else (list(v) if k == "source" else v))
                    for k, v in p.items()},
        reference={"kind": "self-ref"},
        notes=["the four extraction vias are held at 0 V (common ideal return); the injection via carries +2 A",
               "J is the volume current density (sheet current / t) at the plane's mid-plane z = 0",
               "map L2 excludes grid points within 0.2 mm of via holes and of the plane edge"])


def _run_v4b(profile: str, maps_dir: Path | None = None) -> list[dict]:
    p = V4B
    L, d = p["L"], p["drill"]
    plane = box(-L / 2, -L / 2, L / 2, L / 2)
    vias = [ViaLink(*p["source"], d, ["plane"], name="in")] + \
        [ViaLink(x, y, d, ["plane"], name=f"out{k}") for k, (x, y) in enumerate(p["sinks"], 1)]
    terms = [Terminal("in", layer="plane", via="in", current=p["I"])] + \
        [Terminal(f"out{k}", layer="plane", via=f"out{k}", voltage=0.0) for k in range(1, 5)]
    pts = grid_points((-L / 2, -L / 2, L / 2, L / 2), (p["grid_n"], p["grid_n"]))
    holes = [Point(v.x, v.y).buffer(d / 2) for v in vias]
    keep = exclude_near(pts, holes + [plane.exterior], p["exclude"])
    probes = np.array(p["probes"])
    scales = (2.0, 1.0, 0.5) if profile == "quick" else (1.0, 0.5, 0.25)
    V, J, dofs, t0 = [], [], [], time.perf_counter()
    res = None
    for s in scales:
        m = SheetDCModel([SheetLayer("plane", plane, p["t"], 0.0, p["rho"])], vias, terms,
                         h=1.0e-3 * s, h_terminal=d / 8 * s, order=2, circle_segments=64)
        res = solve_sheet_dc(m)
        V.append(res.sample("plane", probes)["V"])
        smp = res.sample("plane", pts)
        J.append(np.column_stack([smp["Jx"], smp["Jy"]]))
        dofs.append(res.dofs)
    rt = time.perf_counter() - t0
    rows = []
    for k in range(len(probes)):
        conv = richardson([v[k] for v in V], scales, dofs)
        prov = _prov("2.5D DC sheet FEM (P2): probe potential", res, conv, "V4b", rt,
                     probe_m=[float(probes[k][0]), float(probes[k][1]), 0.0])
        rows.append(self_ref_row("V4b", f"V_probe{k + 1}", float(V[-1][k]), "V", prov,
                                 location=[float(probes[k][0]), float(probes[k][1]), 0.0]))
    # converged map: pointwise Richardson with the observed order of the map norm
    ok = keep & np.all(np.isfinite(np.hstack(J)), axis=1)
    j0, j1, j2 = (j[ok] for j in J)
    d1, d2 = np.linalg.norm(j1 - j0), np.linalg.norm(j2 - j1)
    r = scales[-2] / scales[-1]
    q = d2 / d1 if d1 > 0 else 0.0
    monotone = bool(0 < q < 1)
    if monotone:
        pord = np.log(1 / q) / np.log(r)
        jref = j2 + (j2 - j1) / (r**pord - 1)
        l2 = float(np.linalg.norm(j2 - jref) / np.linalg.norm(jref))
    else:
        # no extrapolation: the finest map against itself would give 0; use the largest recent mesh change
        pord, jref = None, j2
        l2 = float(max(d1, d2) / np.linalg.norm(j2))
    l2_levels = [float(np.linalg.norm(j - jref) / np.linalg.norm(jref)) for j in (j0, j1, j2)]
    map_file = None
    if maps_dir is not None:
        maps_dir = Path(maps_dir)
        maps_dir.mkdir(parents=True, exist_ok=True)
        fpath = maps_dir / "V4b_J.csv"
        with fpath.open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["x", "y", "z", "Jx", "Jy", "Jz"])
            for (x, y), (jx, jy) in zip(pts, J[-1]):
                w.writerow([f"{x:.9g}", f"{y:.9g}", "0", f"{jx:.9g}", f"{jy:.9g}", "0"])
        map_file = str(fpath)
    conv = {"method": "relative L2 of the J map vs its pointwise Richardson extrapolation (order from the map "
                      "norms)", "levels": [{"scale": s, "dofs": n, "map_L2_vs_converged": e}
                                           for s, n, e in zip(scales, dofs, l2_levels)],
            "observed_order": pord, "extrapolated": 0.0, "error_estimate_pct": 100 * l2, "monotone": monotone,
            "map_change_last_two_pct": [float(100 * d1 / np.linalg.norm(j2)), float(100 * d2 / np.linalg.norm(j2))],
            "grid": f"{p['grid_n']} x {p['grid_n']}, {int(ok.sum())} points used (excluded within "
                    f"{p['exclude'] * 1e3:g} mm of via holes and the plane edge)"}
    prov = _prov("2.5D DC sheet FEM (P2): |J| map on the 41 x 41 grid, J recovered by L2 projection", res, conv,
                 "V4b", rt, J_max_A_per_m2=float(np.nanmax(np.hypot(J[-1][:, 0], J[-1][:, 1]))))
    row = self_ref_row("V4b", "J_map_L2", l2, "1", prov, converged=0.0, error_pct=100 * l2, map_file=map_file)
    if not monotone:
        row["convergence_note"] = "non-monotone"
    rows.append(row)
    return rows


register(Case("V4a", "V4", "Via in a 35 um disc, DC resistance (exact)", "exact", ["R_dc"], _v4a_model,
              _run_v4a, 1))
register(Case("V4b", "V4", "50 x 50 mm plane, 2 A via-to-4-vias: probes and |J| map", "self-ref",
              [f"V_probe{i}" for i in range(1, 10)] + ["J_map_L2"], _v4b_model, _run_v4b, 3))
