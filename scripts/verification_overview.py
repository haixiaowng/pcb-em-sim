"""Build the tier-0/tier-1 verification overview page (job J4): benchmark tables (quick and full profiles),
cross-section field figures of V1b, V3, V6b, V6c, V7b, the V4b |J| map and a 4-layer board DC demonstration.

    ~/opt/envs/pcbem/bin/python scripts/verification_overview.py \
        --quick docs/verification/j4_benchmarks_quick.json --full docs/verification/j4_benchmarks_full.json

Writes docs/verification/index.html (figures in docs/verification/figures/) and the same page as the repository's
root index.html (figure paths prefixed), with links to the J2 import cross-check page.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import math
import time
from pathlib import Path

import numpy as np

from pcb_em_sim import __version__
from pcb_em_sim.env import machine_info
from pcb_em_sim.report import xsection_figures as XF
from pcb_em_sim.solvers import fem2d as F
from pcb_em_sim.tier0 import closed_forms as T0
from pcb_em_sim.verification import cases_dc as CD
from pcb_em_sim.verification import cases_fem2d as CF

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "verification"
FIG = OUT / "figures"
MPPT = ROOT / "examples" / "boards" / "mppt-2420-hc" / "mppt-2420-hc.kicad_pcb"


def fig_v1b():
    model, xs = CF._microstrip(35e-6)
    p = model.parameters
    r = F.capacitance_matrix(xs, F.MeshSpec(p["w"] / 150, p["box"] / 20, p["w"] / 20, p["box"] / 2))
    lp = F.line_parameters(r["C"], r["C0"])
    XF.electrostatic_figure(xs, r, FIG / "v1b_microstrip.png", window=(-6e-3, 0, 6e-3, 5e-3),
                            field_window=(-2.2e-3, 1.0e-3, -0.8e-3, 2.2e-3),
                            title=f"V1b microstrip w 3 mm / h 1.6 mm / t 35 µm / er 4.4: Z0 {lp['Z0']:.2f} ohm, "
                                  f"eps_eff {lp['eeff']:.4f} ({r['dofs']} P2 DOFs, {r['runtime_s']:.1f} s)")


def fig_v3():
    model, xs = CF._coupled()
    p = model.parameters
    r = F.capacitance_matrix(xs, F.MeshSpec(p["s"] / 20, p["box"] / 20, p["s"] / 4, p["box"] / 2))
    lp = F.line_parameters(r["C"], r["C0"])
    XF.electrostatic_figure(xs, r, FIG / "v3_coupled.png", window=(-8e-3, 0, 8e-3, 5e-3), excitation="line1",
                            field_window=(-1.2e-3, 1.0e-3, 1.2e-3, 2.2e-3),
                            title=f"V3 coupled microstrips, line 1 at 1 V, line 2 at 0 V: Z0 even {lp['Z0_even']:.2f} / "
                                  f"odd {lp['Z0_odd']:.2f} ohm, NEXT {lp['NEXT']:.4f}, FEXT {lp['FEXT']:.4f}")


def fig_v7b():
    model, xs, volts = CF._v7_model("V7b")
    p = model.parameters
    r_, g = p["r"], p["gap"]
    spec = F.MeshSpec(r_ / 4, p["box_radius"] / 15, r_, 3e-3, balls=[(g / 2 + r_, r_, 1.3 * r_, r_ / 40)]).scaled(0.5)
    r = F.peak_surface_field(xs, spec, volts)
    XF.electrostatic_figure(xs, r, FIG / "v7b_clearance.png", window=(-1.6e-3, -0.8e-3, 1.6e-3, 0.8e-3),
                            field_window=(0.17e-3, -0.06e-3, 0.37e-3, 0.09e-3), peak=r["location"],
                            title=f"V7b clearance: 1 oz traces, rounded edges r = 17.5 µm, gap 0.5 mm, ±500 V: peak |E| "
                                  f"{r['E_peak'] / 1e6:.2f} MV/m at x = {r['location'][0] * 1e3:.4f} mm "
                                  f"(naive V/gap {T0.clearance_screen(1000, 0.5e-3).value / 1e6:.1f} MV/m)")
    return r


def fig_v6():
    model, xs, cur = CF._v6_model("V6c")
    p = model.parameters
    dl = T0.skin_depth(p["f"], p["rho"])
    r = F.ac_resistance(xs, F.MeshSpec(dl / 4, p["box_radius"] / 15, dl, 4e-3, lc_inside=p["plane_t"] / 2.5), p["f"], cur)
    XF.eddy_figure(xs, r, FIG / "v6c_trace_plane.png", window=(-0.75e-3, -0.05e-3, 0.75e-3, 0.25e-3),
                   windows_extra=[(-6e-3, -0.045e-3, 6e-3, 0.01e-3)],
                   title=f"V6c 1 oz trace 1 mm over a return plane at 10 MHz: trace Rac/Rdc "
                         f"{r['per_conductor']['trace']['Rac_Rdc']:.3f}, plane {r['per_conductor']['plane']['Rac_Rdc']:.2f} "
                         f"(skin depth {dl * 1e6:.1f} µm; right: plane current crowding under the trace)")
    model, xs, cur = CF._v6_model("V6b")
    p = model.parameters
    dl = T0.skin_depth(p["f"], p["rho"])
    r = F.ac_resistance(xs, F.MeshSpec(dl / 6, p["box_radius"] / 15, 2 * dl, 10e-3, lc_inside=p["d"] / 16), p["f"], cur)
    XF.eddy_figure(xs, r, FIG / "v6b_pair.png", window=(-1.4e-3, -0.65e-3, 1.4e-3, 0.65e-3),
                   title=f"V6b go-return pair, 1 mm wires, 1.5 mm spacing, 1 MHz: Rac/Rdc "
                         f"{r['per_conductor']['go']['Rac_Rdc']:.3f} (isolated wire 4.050: proximity effect)")


def fig_v4b():
    from shapely.geometry import box
    from pcb_em_sim.solvers.sheet_dc import SheetDCModel, SheetLayer, Terminal, ViaLink, solve_sheet_dc
    p = CD.V4B
    L, d = p["L"], p["drill"]
    vias = [ViaLink(*p["source"], d, ["plane"], name="in")] + \
        [ViaLink(x, y, d, ["plane"], name=f"out{k}") for k, (x, y) in enumerate(p["sinks"], 1)]
    terms = [Terminal("in", layer="plane", via="in", current=p["I"])] + \
        [Terminal(f"out{k}", layer="plane", via=f"out{k}", voltage=0.0) for k in range(1, 5)]
    m = SheetDCModel([SheetLayer("plane", box(-L / 2, -L / 2, L / 2, L / 2), p["t"], 0.0)], vias, terms,
                     h=0.5e-3, h_terminal=d / 8, order=2, circle_segments=64)
    res = solve_sheet_dc(m)
    marks = [(*p["source"], "+2 A")] + [(x, y, "0 V") for x, y in p["sinks"]] + \
        [(x, y, f"P{k}") for k, (x, y) in enumerate(p["probes"], 1)]
    XF.sheet_map_figure(res, FIG / "v4b_plane.png", markers=marks, n=300,
                        title=f"V4b 50 x 50 mm 1 oz plane, 2 A in at one via, out at four vias (0 V): |J| "
                              f"({res.dofs} P2 DOFs, current balance {res.balance_rel:.1e})")


def fig_board():
    from pcb_em_sim.board import load_board
    from pcb_em_sim.solvers.sheet_dc import model_from_board, pad_terminal, solve_sheet_dc
    b = load_board(MPPT)
    t0 = time.perf_counter()
    m, assumptions = model_from_board(b, "GND", h=0.4e-3)
    m.terminals = [pad_terminal(b, m, "J2", "2", voltage=0.0), pad_terminal(b, m, "J3", "2", voltage=0.0),
                   pad_terminal(b, m, "Q2", "3", current=10.0), pad_terminal(b, m, "Q3", "3", current=10.0)]
    res = solve_sheet_dc(m)
    total = time.perf_counter() - t0
    drops = res.ir_drop("J2.2")
    marks = []
    for t in m.terminals:
        pad = b.pad(*t.name.split("."))
        marks.append((pad.at[0], pad.at[1], t.name))
    XF.sheet_map_figure(res, FIG / "board_gnd_dc.png", markers=marks, n=320, outline=b.outline_polygon(), y_down=True,
                        title="MPPT 2420 HC, net GND on 4 layers (solver demonstration, illustrative injections: +10 A at "
                              "Q2.3 and Q3.3, J2.2 and J3.2 at 0 V)")
    stats = res.layer_stats()
    return {"dofs": res.dofs, "timings": res.timings, "total_s": total, "balance": res.balance_rel,
            "drops_mV": {k: -v * 1e3 for k, v in drops.items()}, "stats": stats, "n_vias": len(m.vias),
            "n_layers": len(m.layers), "assumptions": assumptions,
            "currents": res.terminal_current}


# ---------------------------------------------------------------------------------------------
def _fmt(v, unit):
    if v is None:
        return "-"
    if isinstance(v, float) and not math.isfinite(v):
        return "-"
    a = abs(v)
    if unit in ("ohm", "1") and 1e-3 <= a < 1e5:
        return f"{v:.5g}"
    return f"{v:.4e}"


def bench_table(doc: dict) -> str:
    rows = []
    for r in doc["rows"]:
        if r["status"] == "SELF-REF":
            st = ('<span class="sr">SELF-REF</span> ' +
                  ('<span class=ok>converged</span>' if r.get("self_ref_ok") else '<span class=bad>not converged</span>'))
            src = "tool's own Richardson extrapolation (not validated against COMSOL/Maxwell)"
        else:
            st = f'<span class={"ok" if r["status"] == "PASS" else "bad"}>{r["status"]}</span>'
            src = html.escape(r.get("reference_source") or "")
        prov = r.get("provenance") or {}
        conv = prov.get("convergence") or {}
        cc = "; ".join(f"{html.escape(c['method'])}: {_fmt(c['value'], r.get('unit'))}"
                       for c in prov.get("cross_checks", [])[:2])
        if r["quantity"] == "J_map_L2":     # the value is itself a relative error of the map vs its extrapolation
            tv, rv = f"{100 * r['tool_value']:.3f} %", "extrapolated map"
        else:
            tv, rv = _fmt(r.get("tool_value"), r.get("unit")), _fmt(r.get("reference_value"), r.get("unit"))
        err = "-" if r.get("error_pct") is None else f"{r['error_pct']:+.3f}"
        order = "" if conv.get("observed_order") is None else f"{conv['observed_order']:.2f}"
        loc = "" if r.get("peak_location_error_mm") is None else f"{r['peak_location_error_mm'] * 1e3:.1f} µm"
        rows.append(f"<tr><td class=l>{r['benchmark']}</td><td class=l>{r['quantity']}</td>"
                    f"<td>{tv}</td><td>{rv}</td>"
                    f"<td class=l>{html.escape(str(r.get('unit') or ''))}</td>"
                                        f"<td>{err}</td>"
                    f"<td>{r.get('tolerance_pct') or '-'}</td><td class=l>{st}</td><td>{loc}</td>"
                    f"<td>{prov.get('dofs') or ''}</td>"
                                        f"<td>{order}</td>"
                    f"<td class=r>{src}</td><td class=r>{cc}</td></tr>")
    s = doc["summary"]
    m = doc["machine"]
    head = (f"<p class=meta>profile <b>{doc['profile']}</b> &middot; {s['passed']} PASS, {s['failed']} FAIL, "
            f"{s['self_ref']} SELF-REF ({s['self_ref_converged']} converged) &middot; wall time "
            f"<b>{doc['wall_time_s']:.1f} s</b> with {doc.get('workers')} worker processes &middot; {html.escape(str(m.get('cpu')))}, "
            f"{m.get('cores')} cores, {m.get('ram_gb')} GB, {html.escape(str(m.get('os')))} &middot; {doc['created'][:19]} UTC</p>")
    return head + ("<div class=tw><table><tr><th>case</th><th>quantity</th><th>tool value<br>(finest mesh)</th><th>reference</th>"
                   "<th>unit</th><th>error %</th><th>tol %</th><th>status</th><th>peak loc. error</th><th>DOFs</th>"
                   "<th>observed order</th><th>reference source</th><th>tier-0 cross-checks</th></tr>"
                   + "".join(rows) + "</table></div>")


def case_runtimes(doc: dict) -> str:
    cells = "".join(f"<td>{c['id']}<br><b>{c['runtime_s']:.1f} s</b></td>" for c in doc.get("cases", []))
    return f"<div class=tw><table><tr>{cells}</tr></table></div>"


CSS = """body{font:14px/1.45 -apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;margin:24px 32px;color:#1d2125;background:#fafafa}
h1{font-size:22px;margin:0 0 4px} h2{font-size:18px;margin:30px 0 8px;border-bottom:1px solid #d9dde1;padding-bottom:4px} h3{font-size:15px;margin:18px 0 6px}
.meta{color:#5b636b;margin:4px 0 10px} nav a{margin-right:16px}
table{border-collapse:collapse;background:#fff;margin:8px 0 14px;font-variant-numeric:tabular-nums;font-size:12.5px}
th,td{border:1px solid #d9dde1;padding:3px 6px;text-align:right;white-space:nowrap} th{background:#eef1f4;text-align:center;white-space:normal;vertical-align:bottom}
td.l{text-align:left} td.r{text-align:left;white-space:normal;min-width:220px;max-width:360px;color:#3d444b}
.ok{color:#1a7f37;font-weight:600} .bad{color:#b42318;font-weight:600} .sr{background:#eef4ff;color:#1f4fa3;font-weight:600;padding:0 4px;border-radius:3px}
img{max-width:min(100%,1150px);border:1px solid #d9dde1;background:#fff} figure{margin:8px 0 22px} figcaption{color:#5b636b;font-size:13px;max-width:1150px}
.note{color:#3d444b;max-width:1150px} .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(560px,100%),1fr));gap:14px}
.kpi{display:flex;gap:14px;flex-wrap:wrap;margin:10px 0} .kpi div{background:#fff;border:1px solid #d9dde1;border-radius:6px;padding:8px 14px}
.kpi b{font-size:20px;display:block} .tw{overflow-x:auto;max-width:100%}
@media (max-width:700px){body{margin:14px 12px} .grid{grid-template-columns:1fr}}"""


def page(quick: dict, full: dict | None, board: dict, prefix: str) -> str:
    fig = lambda name, cap: (f'<figure><a href="{prefix}figures/{name}"><img src="{prefix}figures/{name}" alt="{html.escape(cap)}" loading=lazy></a>'  # noqa: E731
                             f"<figcaption>{cap}</figcaption></figure>")
    mi = machine_info()
    q = quick["summary"]
    dr = board["drops_mV"]
    st = {s["layer"]: s for s in board["stats"]}
    links = (f'<nav><a href="{prefix}../index.html">Board import cross-check (J2)</a>'
             f'<a href="{prefix}../datasheets/datasheet_review.html">Datasheet review (J3)</a>'
             f'<a href="{prefix}j4_benchmarks_quick.json">quick JSON</a>'
             + (f'<a href="{prefix}j4_benchmarks_full.json">full JSON</a>' if full else "") + "</nav>")
    out = [f"<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>pcb-em-sim tier 0/1 verification (J4)</title>"
           f"<style>{CSS}</style><body>",
           "<h1>pcb-em-sim: tier-0 screens and tier-1 2D / 2.5D FEM verification (J4)</h1>",
           f"<div class=meta>pcb-em-sim {__version__} &middot; {dt.date.today().isoformat()} &middot; "
           f"{html.escape(str(mi['cpu']))}, {mi['cores']} cores, {mi['ram_gb']} GB, {html.escape(mi['os'])}</div>", links,
           "<div class=kpi>"
           f"<div>exact-reference cases<b class=ok>{q['passed']} PASS / {q['failed']} FAIL</b></div>"
           f"<div>self-referenced rows<b><span class=sr>SELF-REF</span> {q['self_ref_converged']}/{q['self_ref']} converged</b></div>"
           f"<div>J4 suite, quick profile<b>{quick['wall_time_s']:.0f} s</b></div>"
           + (f"<div>J4 suite, full profile<b>{full['wall_time_s']:.0f} s</b></div>" if full else "") +
           f"<div>4-layer 100 x 100 mm DC, h 0.4 mm<b>{board['total_s']:.1f} s</b>{board['dofs']:,} DOFs</div></div>",
           "<p class=note>Every case is solved on three meshes; the tool value is the finest mesh, the Richardson "
           "extrapolation and the observed order are in each row's <code>provenance.convergence</code>. Cases with exact "
           "or published references (V1a Hammerstad-Jensen, V2 Cohn, V4a annulus, V6a Bessel, V7a image charges) show "
           "PASS/FAIL against the pinned values in <code>src/pcb_em_sim/data/reference_values.json</code>. The other "
           "cases are compared with the tool's own converged solution and are labelled <span class=sr>SELF-REF</span>: "
           "they show self-consistency and convergence, <b>not</b> agreement with COMSOL/Maxwell, until reference files "
           "from the export-reference scripts are verified. Tolerances are fixed: Z0/eps_eff 3 %, DC R and IR drop 3 %, "
           "AC R 10 %, peak E 10 %, map L2 10 %.</p>",
           "<h2>Benchmarks, quick profile (<code>pcb-em-sim benchmarks --quick --only V1,V2,V3,V4,V6,V7</code>)</h2>",
           bench_table(quick), "<h3>Run time per case (parallel worker processes)</h3>", case_runtimes(quick)]
    if full:
        out += ["<h2>Benchmarks, full profile</h2>", bench_table(full), case_runtimes(full)]
    out += ["<h2>Cross-section fields (tier-1 2D FEM, scikit-fem P2 + gmsh)</h2><div class=grid>",
            fig("v1b_microstrip.png", "V1b: potential with equipotentials (left) and |E| at the strip edge (right, log). "
                "The 200 mm graded open box is outside the window; dashed: substrate."),
            fig("v3_coupled.png", "V3: line 1 excited; the C and L matrices give even/odd Z0 and the NEXT/FEXT "
                "coefficients (cross-checked against Kirschning-Jansen in each row)."),
            fig("v7b_clearance.png", "V7b: peak |E| sits where the laminate meets the gap-facing rounded edge; the red "
                "circle is the recovered peak (consistent flux recovery, local cell size in provenance.h_peak_m)."),
            fig("v6b_pair.png", "V6b: current crowds to the facing sides of a go-return pair (proximity effect)."),
            "</div>",
            fig("v6c_trace_plane.png", "V6c: at 10 MHz the trace current flows in a skin on all faces, strongest at the "
                "lower corners; the return current in the plane concentrates under the trace."),
            "<h2>2.5D DC sheet FEM</h2>",
            fig("v4b_plane.png", "V4b: |J| in the 50 x 50 mm plane (log scale) with the injection via (+2 A), the four "
                "0 V vias and the nine probe points P1-P9; the J map CSV (x,y,z,Jx,Jy,Jz) is written by "
                "<code>benchmarks --maps-dir</code>."),
            fig("board_gnd_dc.png", "Solver demonstration on the primary board (not an analysis finding: the analyse "
                "job chooses sources and loads): net GND on all four copper layers coupled through "
                f"{board['n_vias']} via and through-hole barrels, illustrative +10 A at the sources of Q2 and Q3 returning "
                "to the J2/J3 ground terminals. KiCad frame (y down)."),
            "<table><tr><th>terminal</th><th>current into copper (A)</th><th>IR drop vs J2.2 (mV)</th></tr>"
            + "".join(f"<tr><td class=l>{k}</td><td>{board['currents'][k]:+.4f}</td><td>{abs(v) if abs(v) < 5e-7 else v:.3f}</td></tr>"
                      for k, v in dr.items()) + "</table>"
            "<table><tr><th>layer</th><th>max |J| (A/mm²)</th><th>DOFs</th><th>triangles</th></tr>"
            + "".join(f"<tr><td class=l>{k}</td><td>{s['J_max'] / 1e6:.2f}</td><td>{s['dofs']:,}</td>"
                      f"<td>{s['triangles']:,}</td></tr>" for k, s in st.items()) + "</table>"
            f"<p class=note>Timing on this machine: mesh {board['timings']['mesh_s']:.1f} s, assembly "
            f"{board['timings']['assemble_s']:.1f} s, solve {board['timings']['solve_s']:.1f} s, total "
            f"{board['total_s']:.1f} s for {board['dofs']:,} DOFs (P1, h = 0.4 mm). Current balance closes to "
            f"{board['balance']:.1e} (relative). J1 measured 5.0 s for its synthetic 4-layer board (350k DOFs, single "
            "net plane on every layer) on the Ryzen 7 9800X3D. Solver assumptions: "
            + "; ".join(f"{html.escape(a['field'])} = {a['value']:g} {html.escape(a['unit'])}" for a in board["assumptions"])
            + ".</p>",
            "</body></html>"]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--quick", type=Path, default=OUT / "j4_benchmarks_quick.json")
    ap.add_argument("--full", type=Path, default=OUT / "j4_benchmarks_full.json")
    a = ap.parse_args()
    quick = json.loads(a.quick.read_text())
    full = json.loads(a.full.read_text()) if a.full.exists() else None
    t0 = time.perf_counter()
    fig_v1b()
    fig_v3()
    fig_v7b()
    fig_v6()
    fig_v4b()
    board = fig_board()
    print(f"figures in {time.perf_counter() - t0:.1f} s")
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "index.html").write_text(page(quick, full, board, ""))
    (ROOT / "index.html").write_text(page(quick, full, board, "docs/verification/")
                                     .replace('href="docs/verification/../index.html"', 'href="docs/index.html"')
                                     .replace('href="docs/verification/../datasheets/', 'href="docs/datasheets/'))
    print("wrote", OUT / "index.html", "and", ROOT / "index.html")


if __name__ == "__main__":
    main()
