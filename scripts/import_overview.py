#!/usr/bin/env python3
"""Import cross-check page: imports both example boards in every supported format and writes
``docs/index.html`` (a table comparing each format with the KiCad import) plus layer previews in
``docs/import/``.

Run with the project environment:  ~/opt/envs/pcbem/bin/python scripts/import_overview.py
"""
from __future__ import annotations

import html
import time
from datetime import date
from pathlib import Path

from pcb_em_sim import __version__
from pcb_em_sim.board import load_board
from pcb_em_sim.board.plot import plot_board
from pcb_em_sim.env import machine_info

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs"
IMG = OUT / "import"

BOARDS = {
    "mppt-2420-hc": {
        "title": "LibreSolar MPPT 2420 HC (primary, KiCad 5)",
        "reference": ROOT / "examples/boards/mppt-2420-hc/mppt-2420-hc.kicad_pcb",
        "others": [("KiCad 9 (re-saved)", ROOT / "tests/fixtures/mppt-2420-hc_kicad9.zip"),
                   ("Gerber X2 + Excellon + .gbrjob", ROOT / "tests/fixtures/mppt-2420-hc_gerbers.zip"),
                   ("ODB++", ROOT / "tests/fixtures/mppt-2420-hc_odb.tgz"),
                   ("IPC-2581", ROOT / "tests/fixtures/mppt-2420-hc_ipc2581.zip")],
    },
    "esp32-poe-m1": {
        "title": "Olimex ESP32-PoE rev M1 (second board, KiCad 7 with stackup)",
        "reference": ROOT / "examples/boards/esp32-poe-m1/ESP32-PoE_Rev_M1.kicad_pcb",
        "others": [("Gerber X2 + Excellon (repository)", ROOT / "examples/boards/esp32-poe-m1/Gerbers"),
                   ("Gerber without X2 / netlist", ROOT / "tests/fixtures/esp32-poe-m1_gerbers_nox2.zip"),
                   ("ODB++", ROOT / "tests/fixtures/esp32-poe-m1_odb.tgz"),
                   ("IPC-2581", ROOT / "tests/fixtures/esp32-poe-m1_ipc2581.zip")],
    },
}

CSS = """
body{font:14px/1.45 -apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;margin:24px 32px;color:#1d2125;background:#fafafa}
h1{font-size:22px;margin:0 0 4px} h2{font-size:18px;margin:28px 0 8px} .meta{color:#5b636b;margin-bottom:18px}
table{border-collapse:collapse;background:#fff;margin:8px 0 14px;font-variant-numeric:tabular-nums;font-size:12.5px}
th,td{border:1px solid #d9dde1;padding:3px 6px;text-align:right;white-space:nowrap} th{background:#eef1f4;text-align:center;white-space:normal;vertical-align:bottom}
td.w{white-space:normal;max-width:130px} td.r{white-space:normal;text-align:left;min-width:420px}
td.l{text-align:left} td.jw{white-space:normal;min-width:320px;max-width:560px} td.jc{white-space:normal;overflow-wrap:anywhere;max-width:300px} td.jc code{white-space:normal}.ok{color:#1a7f37;font-weight:600} .bad{color:#b42318;font-weight:600} .def{background:#fff4d6} .cad{background:#eef4ff}
img{max-width:100%;border:1px solid #d9dde1;background:#fff} .note{color:#5b636b;font-size:13px;max-width:1100px}
figure{margin:10px 0 24px} h3{font-size:15px;margin:18px 0 6px} .warns{max-width:1100px;font-size:13px} details{margin:2px 0} details ul{margin:4px 0 8px;color:#3d444b} figcaption{color:#5b636b;font-size:13px}
"""


def _missing_footprints(b, ref) -> str:
    """Explain which reference footprints an import lacks, grouped by why (empty when complete)."""
    have = {f.ref for f in b.footprints}
    groups: dict[str, list[str]] = {}
    for f in ref.footprints:
        if f.ref in have:
            continue
        if not f.pads:
            why = "no pads (logos, signs, graphics only): the export has no component record without pins"
        elif all(p.kind == "np_thru_hole" for p in f.pads):
            why = ("only a non-plated hole (mounting holes): the drill file has the hole but no pin attribute, "
                   "so no component can be formed")
        else:
            why = "copper pads that were not matched to a component (check the importer)"
        groups.setdefault(why, []).append(f.ref)
    return "; ".join(f"{len(refs)} with {why} ({', '.join(sorted(refs))})" for why, refs in groups.items())


def _row(label, b, ref, t):
    s = []
    areas = [b.copper_area(n) for n in b.copper_layer_names]
    rareas = [ref.copper_area(n) for n in ref.copper_layer_names]
    diffs = [100 * (a - r) / r for a, r in zip(areas, rareas)]
    worst = max(abs(d) for d in diffs) if diffs else float("nan")
    x0, y0, x1, y1 = b.bbox()
    n_def = sum(1 for a in b.assumptions if a.category != "cad_default")
    n_cad = sum(1 for a in b.assumptions if a.category == "cad_default")
    er = sorted({L.er for L in b.stackup if L.type == "dielectric"})
    er_src = sorted({L.sources.get("er", L.source) for L in b.stackup if L.type == "dielectric"})
    s.append(f"<td class=l>{html.escape(label)}</td><td class=l>{b.source.format} {html.escape(b.source.format_version)}</td>")
    s.append(f"<td>{len(b.copper_layers)}</td><td class='l w'>{html.escape(', '.join(b.copper_layer_names))}</td>")
    s.append(f"<td>{(x1 - x0) * 1e3:.2f} x {(y1 - y0) * 1e3:.2f}</td><td>{(b.thickness_m or 0) * 1e3:.3f}</td>")
    s.append(f"<td>{len(b.nets) if b.has_nets else '(none)'}</td><td>{len(b.footprints)}</td><td>{len(b.vias)}</td>")
    s.append("<td class=w>" + " / ".join(f"{a * 1e6:.1f}" for a in areas) + "</td>")
    cls = "ok" if worst <= 1.0 else "bad"
    s.append(f"<td class={cls}>{worst:.3f} %</td>")
    cad = b.meta.get("stackup_confidence") == "cad_default"
    cad_er = cad and any(a.category == "cad_default" and a.field.startswith("er[") for a in b.assumptions)
    src_txt = "KiCad default" if cad_er else ", ".join(er_src)
    cls_er = "def" if "default" in er_src else ("cad" if cad_er else "")
    s.append(f"<td class='{cls_er} w'>{', '.join(f'{e:g}' for e in er)} ({src_txt})</td>")
    s.append(f"<td>{n_def}{f' + {n_cad} CAD default' if n_cad else ''}</td><td>{t:.2f}</td>")
    return "<tr>" + "".join(s) + "</tr>"


def _job_status() -> str:
    """Status per job, with the command it delivers and its page."""
    jobs = [
        ("J2", "board import", "<code>import</code> (KiCad, Gerber X2 + Excellon, ODB++, IPC-2581)", "done",
         "#j2", "this page, below"),
        ("J3", "datasheet extraction", "<code>datasheets</code>", "done", "datasheets/datasheet_review.html",
         "datasheet review"),
        ("J4", "tier-0/1 solvers + benchmarks V1-V4, V6, V7", "<code>benchmarks</code>", "done",
         "verification/index.html", "solver verification"),
        ("J5", "loop inductance (PEEC), H maps, tier-2 3D FEM, V5/V8", "<code>benchmarks</code>", "done",
         "verification/magnetic.html", "magnetic"),
        ("J6", "full benchmark record, COMSOL / Maxwell reference scripts, verify",
         "<code>export-reference</code>, <code>verify</code>", "done", "verification/full.html",
         "full benchmarks"),
        ("J7", "board analysis pipeline: recognition, tiered physics, findings, report", "<code>analyse</code>",
         "done", "analysis/index.html", "example reports"),
        ("J8", "local web UI: upload, configure, run, board / field-map viewer, findings, tier-2 refine, "
               "verification", "<code>ui</code>", "done", "#j8", "this page, below"),
        ("J9", "README (install for macOS and Linux/WSL2, every command, worked example, accuracy limits per tier, "
               "dependency licences); fresh install verified on macOS; Linux spot check pending (Haixiao)",
         "<code>--version</code>, <code>doctor</code>", "done", "install/install_log_macos.txt",
         "fresh-install log</a> &middot; <a href='../README.md'>README"),
        ("J10", "nice-to-haves 1-2: thermal maps, PDN |Z(f)|; benchmarks T1 / P1; export-reference unit tests",
         "<code>analyse --analyses thermal,pdn</code>", "done", "#j10",
         "this page, below"),
        ("J11", "nice-to-have 4: compare two runs (findings diff, result deltas, map differences): CLI, report, UI",
         "<code>compare</code>", "done", "#j11",
         "this page, below"),
    ]
    rows = "".join(
        f"<tr><td class=l><b>{j}</b></td><td class='l jw'>{what}</td><td class='l jc'>{cmd}</td>"
        f"<td class=l style='color:{'#11632a' if st == 'done' else '#7a5600'};font-weight:600'>{st}</td>"
        f"<td class=l>{f'<a href={chr(39)}{href}{chr(39)}>{label}</a>' if href else '-'}</td></tr>"
        for j, what, cmd, st, href, label in jobs)
    return ("<table><tr><th>job</th><th>what</th><th>command</th><th>status</th><th>page</th></tr>"
            + rows + "</table>")


def _ui_perf() -> dict:
    import json
    f = OUT / "timing" / "ui_performance.json"
    try:
        return json.loads(f.read_text()) if f.exists() else {}
    except ValueError:
        return {}


def _perf_line(key: str, p: dict) -> str:
    z, pa = p.get("zoom") or {}, p.get("pan") or {}
    return (f"{html.escape(key.replace('_', ' '))}: zoom <b>{z.get('fps_mean', '?')} fps</b> (p95 {z.get('p95_ms', '?')} ms), "
            f"pan <b>{pa.get('fps_mean', '?')} fps</b>, board open {p.get('board_open_s', '?')} s")


def _ui_card(card: str) -> str:
    """J8 card: how to launch the UI, its measured frame rates and a screenshot."""
    perf = _ui_perf()
    lines = "".join(f"<br>{_perf_line(k, v)}" for k, v in perf.items() if isinstance(v, dict) and "zoom" in v)
    shot = OUT / "screenshots" / "ui_tour_01_H_map.png"
    thumb = (f"<a href='#j8'><img src='screenshots/{shot.name}' alt='web UI board view with an |H| map' "
             "style='display:block;width:100%;margin-top:6px;border:1px solid #ddd'></a>" if shot.exists() else "")
    return card.format(w=440, body=(
        "<a href='#j8'><b>J8: local web UI (<code>pcb-em-sim ui</code>)</b></a><br>upload a board + datasheet PDFs, "
        "edit the stackup and datasheet values, run analyses with live progress, WebGL board with field maps, "
        "findings with provenance, tier-2 refine, benchmarks and verify"
        "<br><code>pcb-em-sim ui [--port 8765] [--runs runs] [--no-browser]</code> &rarr; http://127.0.0.1:8765 "
        "(loopback only)" + (f"<br><b>measured frame rates</b> (docs/timing/ui_performance.json):{lines}" if lines else "")
        + thumb))


UI_SHOTS = [
    ("ui_01_import.png", "Upload & run: import summary, editable stackup (defaults highlighted), datasheet values with "
                         "PDF page links, confirm / override"),
    ("ui_02_run_done.png", "a finished run with per-step progress"),
    ("ui_tour_01_H_map.png", "board view: |H| map of the buck commutation loop, colour bar, findings, tier-2 region"),
    ("ui_04_finding.png", "a finding: fly-to, |J| map, suggestion, sensitivity, provenance"),
    ("ui_tour_03_cross_section.png", "the 2D cross-section behind a clearance number"),
    ("ui_tour_05_results_tables.png", "Results tab: impedance, IR drop, loops, clearance tables"),
    ("ui_tour_06_refinement.png", "tier 1 vs tier 2 refinement"),
    ("ui_tour_07_verify.png", "Verification: benchmark table and a verify upload"),
]


def _ui_section() -> str:
    figs = "".join(
        f"<figure style='display:inline-block;width:48%;margin:0 1% 14px 0;vertical-align:top'>"
        f"<a href='screenshots/{f}'><img src='screenshots/{f}' alt='{html.escape(c)}'></a>"
        f"<figcaption>{html.escape(c)}</figcaption></figure>"
        for f, c in UI_SHOTS if (OUT / "screenshots" / f).exists())
    perf = _ui_perf()
    rows = "".join(
        f"<tr><td class=l>{html.escape(k)}</td><td class=l>{html.escape(str(v.get('renderer', '')))[:70]}</td>"
        f"<td>{(v.get('zoom') or {}).get('fps_mean', '')}</td><td>{(v.get('zoom') or {}).get('p95_ms', '')}</td>"
        f"<td>{(v.get('pan') or {}).get('fps_mean', '')}</td><td>{(v.get('pan') or {}).get('p95_ms', '')}</td>"
        f"<td>{v.get('raf_idle_fps', '')}</td><td>{v.get('board_open_s', '')}</td></tr>"
        for k, v in perf.items() if isinstance(v, dict) and "zoom" in v)
    table = ("<table><tr><th>browser</th><th>WebGL renderer</th><th>zoom fps</th><th>zoom p95 (ms)</th><th>pan fps</th>"
             "<th>pan p95 (ms)</th><th>idle rAF fps</th><th>board open (s)</th></tr>" + rows + "</table>"
             "<p class=note>Frame times measured with requestAnimationFrame while wheel-zooming / drag-panning the "
             "4-layer MPPT board (83k copper triangles) by <code>scripts/ui_tour.py</code>. The idle rAF column is "
             "the browser's own frame pacing with nothing to draw: headless Chromium throttles it, so its numbers are "
             "a lower bound; WebKit paces at 60 Hz.</p>") if rows else ""
    return ("<h2 id=j8 style='font-size:20px;margin-top:30px'>Local web UI (J8)</h2>"
            "<p class=note>Launch with <code>pcb-em-sim ui</code> (prints <code>Serving on http://127.0.0.1:&lt;port&gt;"
            "</code> and opens the browser; <code>--no-browser</code>, <code>--port N</code>, <code>--runs DIR</code>). "
            "The server binds to 127.0.0.1 only, uses no CDN, and every number on screen is read from a run's "
            "results.json. Keyboard: <code>f</code> fit, <code>l</code> layers, <code>/</code> net search, "
            "<code>1-9</code> layer toggles, <code>r</code> draw a refine region, <code>n</code>/<code>p</code> "
            "next / previous finding, <code>?</code> help.</p>" + table + "<div>" + figs + "</div>")


def _compare_record(name: str) -> dict | None:
    import json
    f = OUT / "analysis" / name / "compare.json"
    try:
        return json.loads(f.read_text()) if f.exists() else None
    except ValueError:
        return None


def _rd(doc: dict, quantity: str) -> list[dict]:
    return [r for r in doc.get("result_diffs") or [] if r["quantity"] == quantity and r.get("scenario") is None]


def _new_job_cards(card: str) -> list[str]:
    """J11 (compare, with the 35 vs 70 µm headline numbers) and J10 (thermal / PDN, T1 / P1) cards."""
    import json
    from pcb_em_sim.report.html import fmt_value
    out = []
    cu, vi = _compare_record("compare_copper"), _compare_record("compare_vias")
    lp = _compare_record("compare_loop")
    if cu:
        fd = cu["findings_diff"]
        ir = _rd(cu, "ir_drop")
        jm = _rd(cu, "J_max")
        irl = "".join(f"<br>&nbsp;&nbsp;{html.escape(', '.join(r['nets']))}: {fmt_value(r['a'], 'V')} &rarr; "
                      f"{fmt_value(r['b'], 'V')} (<b>{r['delta_pct']:+.1f} %</b>)" for r in ir)
        vline = ""
        if vi:
            j = next((r for r in _rd(vi, "J_max") if r["nets"] == ["/DCDC_HV+"]), None)
            if j:
                vline = (f"<br><b>geometry change</b> (the rejected add-vias suggestion applied to a board copy): |J| on "
                         f"/DCDC_HV+ {fmt_value(j['a'], 'A/m^2')} &rarr; {fmt_value(j['b'], 'A/m^2')} "
                         f"({j['delta_pct']:+.1f} %), matching the in-run re-simulation; "
                         f"<a href='analysis/compare_vias/compare.html'>compare.html</a>")
        if lp:
            ll = next((r for r in _rd(lp, "loop_L") if r["id_a"].endswith(":1MHz")), None)
            hp = next(iter(_rd(lp, "H_peak")), None)
            if ll and hp:
                vline += (f"<br><b>magnetic</b> (hot-loop return plane 0.487 &rarr; 0.200 mm under Top): loop L at 1 MHz "
                          f"{fmt_value(ll['a'], 'H')} &rarr; {fmt_value(ll['b'], 'H')} ({ll['delta_pct']:+.1f} %), peak "
                          f"|H| {hp['delta_pct']:+.1f} %; <a href='analysis/compare_loop/compare.html'>compare.html</a>")
        shot = OUT / "screenshots" / "ui_10_compare.png"
        thumb = (f"<a href='#j11'><img src='screenshots/{shot.name}' alt='UI compare view' style='display:block;"
                 "width:100%;margin-top:6px;border:1px solid #ddd'></a>" if shot.exists() else "")
        out.append(card.format(w=440, body=(
            "<a href='#j11'><b>J11: compare two runs (<code>compare</code>)</b></a><br><code>pcb-em-sim compare RUN_A "
            "RUN_B --out DIR</code> &rarr; compare.json, map differences, <a href='analysis/compare_copper/compare.html'>"
            "compare.html</a>; UI: Compare tab, <code>/?compare=A,B</code><br><b>35 &micro;m vs 70 &micro;m copper</b> "
            f"(MPPT 2420 HC, smoke DC): findings {len(fd['removed'])} resolved, {len(fd['added'])} new, "
            f"{len(fd['changed'])} changed; peak |J| {min(r['delta_pct'] for r in jm):+.1f} to "
            f"{max(r['delta_pct'] for r in jm):+.1f} %; IR drops:{irl}" + vline + thumb)))
    full = OUT / "verification" / "benchmarks_full.json"
    rows = []
    if full.exists():
        try:
            rows = [r for r in json.loads(full.read_text())["rows"] if r["benchmark"] in ("T1", "P1")]
        except (ValueError, KeyError):
            rows = []
    if rows:
        npass = sum(r["status"] == "PASS" for r in rows)
        worst = max(abs(r.get("error_pct") or 0.0) for r in rows)
        shot = OUT / "screenshots" / "ui_j10_thermal_map.png"
        thumb = (f"<a href='#j10'><img src='screenshots/{shot.name}' alt='temperature-rise map' style='display:block;"
                 "width:100%;margin-top:6px;border:1px solid #ddd'></a>" if shot.exists() else "")
        out.append(card.format(w=330, body=(
            "<a href='#j10'><b>J10: thermal map + PDN |Z(f)|</b></a><br>Joule heat of the DC solutions &rarr; 2.5D "
            "heat spreading per layer, IR drop at operating temperature; plane-pair cavity FEM with decaps, VRM and "
            f"target impedance<br><b>T1 / P1: {npass} of {len(rows)} PASS</b> against exact closed forms (worst "
            f"{worst:.2f} %, tolerance 5 %); export-reference unit tests cover the exportable benchmarks (T1 / P1 "
            "compare to closed forms in the case)" + thumb)))
    return out


def _new_job_sections() -> str:
    figs = [("ui_10_compare.png", "Compare: IR drop on Top, 35 µm (A) vs 70 µm (B) on one colour scale, B − A, the "
                                  "per-layer map-difference table, findings diff and result deltas"),
            ("ui_11_compare_vias.png", "Compare of a real geometry change: four stitching vias added next to the "
                                       "/DCDC_HV+ hot spot; |J| on 3V3 rises +15 %, current crowds between vias and neck"),
            ("ui_13_compare_loop.png", "Compare of a hot-loop change: the commutation loop's GND return plane 0.2 mm "
                                       "under Top instead of 0.487 mm; |H| 1 mm above Top, loop L at 1 MHz -9.8 %"),
            ("ui_12_compare_hover.png", "Compare hover readout: A, B, B − A and the relative % at the same point in "
                                        "all three synced panels"),
            ("ui_j10_thermal_map.png", "J10: temperature-rise map on 3V3"),
            ("ui_j10_pdn.png", "J10: PDN |Z(f)| of +3V3 with target and the after curve")]
    fig = "".join(f"<figure style='display:inline-block;width:48%;margin:0 1% 14px 0;vertical-align:top'>"
                  f"<a href='screenshots/{f}'><img src='screenshots/{f}' alt='{html.escape(c)}'></a>"
                  f"<figcaption>{html.escape(c)}</figcaption></figure>"
                  for f, c in figs if (OUT / "screenshots" / f).exists())
    return ("<h2 id=j11 style='font-size:20px;margin-top:30px'>Compare two runs (J11) and thermal / PDN (J10)</h2>"
            "<p class=note><code>pcb-em-sim compare RUN_A RUN_B --out DIR</code> matches findings by physics, nets and "
            "location (resolved / new / changed / unchanged), results by quantity and entities, and differences the "
            "field maps per layer on run A's grid; no new solve. Records: "
            "<a href='analysis/compare_copper/compare.html'>35 vs 70 &micro;m copper</a> &middot; "
            "<a href='analysis/compare_vias/compare.html'>add-vias geometry change</a> &middot; "
            "<a href='analysis/compare_loop/compare.html'>hot-loop return plane (loop L, |H|)</a> "
            "(<code>scripts/make_compare_examples.py</code>).</p><a id=j10></a><div>" + fig + "</div>")


def _project_cards() -> str:
    """Cards linking the other project pages, with the J5 benchmark summary and H-map thumbnail when present."""
    import json
    ver = OUT / "verification"
    j5 = ver / "j5_benchmarks_quick.json"
    summ = ""
    if j5.exists():
        try:
            s_ = json.loads(j5.read_text())["summary"]
            summ = (f"<br><b>V5/V8 quick: {s_['passed']} PASS, {s_['failed']} FAIL, {s_['self_ref']} SELF-REF "
                    f"({s_['self_ref_converged']} converged)</b>")
        except (ValueError, KeyError):
            summ = ""
    thumb = ("<img src='verification/figures/loop_hmap.png' alt='buck loop |H| map and L(f)' style='display:block;"
             "width:100%;margin-top:6px;border:1px solid #ddd'>" if (ver / "figures" / "loop_hmap.png").exists() else "")
    card = ("<div style='display:inline-block;vertical-align:top;background:#fff;border:1px solid #d0d7de;"
            "border-radius:6px;padding:8px 12px;margin:0 10px 10px 0;width:{w}px;min-height:96px'>{body}</div>")
    full = ver / "benchmarks_full.json"
    cards = []
    ana = OUT / "analysis" / "summary.json"
    if ana.exists():
        try:
            a_ = json.loads(ana.read_text())
            def _lab(b_):
                parts_ = [b_["profile"]]
                if len(b_.get("analyses") or []) < 5:
                    parts_.append(" + ".join(b_["analyses"]) + " only")
                if b_.get("refine"):
                    parts_.append("--refine")
                return ", ".join(parts_)
            rows_ = "".join(f"<br>{html.escape(b_['board'])} ({html.escape(_lab(b_))}): <b>{b_['n_findings']} "
                            f"findings</b> ({b_['n_after']} re-simulated"
                            + (f", {b_['n_refinements']} tier-2 refinement" if b_.get("n_refinements") else "")
                            + f"), {b_['wall_time_s']:.0f} s" for b_ in a_["runs"])
            tm_ = a_.get("timing")
            tline = (f"<br>full first pass on {html.escape(str(tm_['cpu']))}: <b>{tm_['wall_time_s']:.0f} s</b> "
                     f"of the 600 s budget" if tm_ else "")
            cards.append(card.format(w=330, body=(
                "<a href='analysis/index.html'><b>J7: board analysis (<code>analyse</code>)</b></a><br>net and "
                "loop recognition, sheet DC, PEEC loops, clearance / impedance / AC-R cross-sections, ranked "
                "findings with re-simulated suggestions" + rows_ + tline)))
        except (ValueError, KeyError):
            pass
    if full.exists():
        try:
            d_ = json.loads(full.read_text())
            s_, m_ = d_["summary"], d_.get("machine", {})
            cards.append(card.format(w=300, body=(
                "<a href='verification/full.html'><b>J6: full benchmarks + COMSOL/Maxwell check</b></a><br>"
                f"V1-V8 full profile on {html.escape(str(m_.get('cpu')))}: <b>{s_['passed']} PASS, {s_['failed']} FAIL, "
                f"{s_['self_ref']} SELF-REF ({s_['self_ref_converged']} converged)</b>, {d_.get('wall_time_s', 0):.0f} s"
                "<br><code>export-reference</code> writes MPh / COMSOL Java / PyAEDT scripts; <code>verify</code> "
                "turns SELF-REF rows into PASS/FAIL")))
        except (ValueError, KeyError):
            pass
    ui = _ui_card(card)
    if ui:
        cards.insert(0, ui)
    cards[:0] = _new_job_cards(card)
    cards += [
        card.format(w=440, body="<a href='verification/magnetic.html'><b>J5: loop inductance and H maps</b></a>"
                    "<br>tier-1 PEEC (L(f), R(f), |H| maps), tier-2 3D FEM region refinement (L, R, IR drop, "
                    "|J|, peak E), PyPEEC/FastHenry cross-checks" + summ + thumb),
        card.format(w=250, body="<a href='verification/index.html'><b>J4: solver verification</b></a><br>tier-0/1 "
                    "benchmarks V1-V4, V6-V7, cross-section field figures, board |J| maps"),
        card.format(w=200, body="<a href='datasheets/datasheet_review.html'><b>J3: datasheet review</b></a><br>"
                    "extracted component values for review")]
    return "<div>" + "".join(cards) + "</div>"


def main() -> None:
    IMG.mkdir(parents=True, exist_ok=True)
    m = machine_info()
    parts = [f"<!doctype html><html lang=en><meta charset=utf-8><title>pcb-em-sim project overview</title>"
             f"<style>{CSS}</style><body>",
             "<h1>pcb-em-sim: project overview</h1>",
             f"<div class=meta>pcb-em-sim {__version__} &middot; {date.today().isoformat()} &middot; "
             f"{html.escape(str(m['cpu']))}, {m['cores']} cores, {m['ram_gb']} GB, {html.escape(m['os'])}</div>",
             _job_status(),
             _project_cards(),
             _new_job_sections(),
             _ui_section(),
             "<h2 id=j2 style='font-size:20px;margin-top:30px'>Board import cross-check (J2)</h2>",
             "<p class=note>Every format is imported into the same board model (SI units, KiCad frame) and compared "
             "with the KiCad import of the same board. Copper area = union of all copper per layer, drilled holes "
             "removed. Acceptance: copper area within 1 % of the KiCad import. Yellow cells: values not read from the "
             "input (report defaults, listed as assumptions). Gerber, ODB++ and IPC-2581 fixtures were exported with "
             "KiCad 9.0.9 (tests/fixtures/README.md). The remaining 0.02-0.06 % difference is copper text "
             "(e.g. the '70µm' label on the MPPT top layer), which the exported formats contain and the KiCad importer "
             "skips with a warning. Blue cells: values read from the file that equal KiCad's built-in default stackup "
             "(εr 4.5, tan δ 0.02, equal dielectric split); KiCad writes it whether or not the designer set it, so they "
             "are counted as low-confidence 'CAD default' assumptions. KiCad's ODB++ export carries no stackup values at all.</p>"]
    for key, spec in BOARDS.items():
        t0 = time.perf_counter()
        ref = load_board(spec["reference"])
        _ = [ref.copper_area(n) for n in ref.copper_layer_names]
        tref = time.perf_counter() - t0
        rows = [_row("KiCad (reference)", ref, ref, tref)]
        notes = []
        warn_lists = [("KiCad (reference)", ref.warnings)]
        nonet = None
        for label, p in spec["others"]:
            t0 = time.perf_counter()
            b = load_board(p)
            warn_lists.append((label, b.warnings))
            if not b.has_nets and nonet is None:
                nonet = (label, b)
            _ = [b.copper_area(n) for n in b.copper_layer_names]
            rows.append(_row(label, b, ref, time.perf_counter() - t0))
            if b.footprints:
                miss = _missing_footprints(b, ref)
                notes.append(f"<li><b>{html.escape(label)}</b>: {len(b.footprints)} of {len(ref.footprints)} footprints"
                             + (f"; missing {html.escape(miss)}." if miss else " (complete).") + "</li>")
            else:
                notes.append(f"<li><b>{html.escape(label)}</b>: no footprints (Gerbers without X2 pin attributes carry "
                             "no component data); copper, holes and vias are still imported.</li>")
        img = IMG / f"{key}_layers.png"
        plot_board(ref, img, dpi=90)
        parts.append(f"<h2>{html.escape(spec['title'])}</h2>")
        parts.append("<table><tr><th>input</th><th>format</th><th>Cu layers</th><th>names (top to bottom)</th>"
                     "<th>size (mm)</th><th>thick&shy;ness (mm)</th><th>nets</th><th>foot&shy;prints</th><th>vias</th>"
                     "<th>copper area per layer (mm&sup2;, top to bottom)</th><th>max area diff vs KiCad</th><th>&epsilon;r (source)</th>"
                     "<th>assump&shy;tions</th><th>import (s)</th></tr>" + "".join(rows) + "</table>")
        parts.append("<div class=note>Footprint counts vs the KiCad import (footprints without copper pads "
                     "do not change the copper areas above):<ul>" + "".join(notes) + "</ul></div>")
        parts.append(f"<figure><img src='import/{img.name}' alt='{key} copper layers'><figcaption>{html.escape(ref.name)}: "
                     "copper per layer coloured by net (KiCad import), drilled holes black, board outline grey, "
                     "reference designators on the outer layers. Coordinates in mm, KiCad frame (y down).</figcaption></figure>")
        if nonet is not None:
            label, nb = nonet
            img2 = IMG / f"{key}_synthetic_nets.png"
            plot_board(nb, img2, dpi=90)
            from pcb_em_sim.board.islands import island_nets
            r = island_nets(nb)
            parts.append(f"<figure><img src='import/{img2.name}' alt='{key} synthetic nets'><figcaption>{html.escape(label)}: "
                         f"no net data in the files, so the {sum(len(v) for v in r.islands.values())} copper islands are "
                         f"joined through vias and plated holes into {len(r.members)} synthetic nets (one colour each). "
                         f"Checked against the X2 netlist of the same board: no synthetic net mixes two real nets and "
                         f"no real net is split (tests/unit/test_import_formats.py).</figcaption></figure>")
        items = []
        for label, ws in warn_lists:
            body = "".join(f"<li>{html.escape(w)}</li>" for w in ws) or "<li><i>none</i></li>"
            items.append(f"<details><summary><b>{html.escape(label)}</b>: {len(ws)} warning{'s' if len(ws) != 1 else ''}"
                         f"</summary><ul>{body}</ul></details>")
        parts.append("<h3>Import warnings per format</h3><div class=warns>" + "".join(items) + "</div>")
        if ref.assumptions:
            parts.append("<table><tr><th>assumption (KiCad import)</th><th>value</th><th>unit</th><th>reason</th></tr>" +
                         "".join(f"<tr class={'cad' if a.category == 'cad_default' else 'def'}><td class=l>{html.escape(a.field)}</td><td>{a.value:.4g}</td>"
                                 f"<td>{html.escape(a.unit)}</td><td class=r>{html.escape(a.reason)}</td></tr>"
                                 for a in ref.assumptions) + "</table>")
    parts.append("</body></html>")
    page = "\n".join(parts)
    (OUT / "index.html").write_text(page, encoding="utf-8")
    # the project root page (served by the review gate) is the same page with paths relative to the root
    (ROOT / "index.html").write_text(page.replace("src='import/", "src='docs/import/").replace("src='verification/", "src='docs/verification/").replace("href='verification/", "href='docs/verification/").replace("src='screenshots/", "src='docs/screenshots/").replace("href='screenshots/", "href='docs/screenshots/")
                                  .replace("href='datasheets/", "href='docs/datasheets/")
                                  .replace("href='analysis/", "href='docs/analysis/")
                                  .replace("href='install/", "href='docs/install/")
                                  .replace("href='../README.md'", "href='README.md'"), encoding="utf-8")
    print(f"wrote {OUT / 'index.html'} and {ROOT / 'index.html'}")


if __name__ == "__main__":
    main()
