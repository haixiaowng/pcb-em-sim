"""Command-line interface: ``pcb-em-sim <command> ...`` (also ``python -m pcb_em_sim``).

Commands (docs/design/interfaces.md): ``import``, ``datasheets``, ``analyse``, ``compare``, ``benchmarks``,
``verify``, ``export-reference``, ``ui``, plus ``doctor`` (environment check). Commands that later
jobs implement exit with status 2 and "not implemented yet" until then.

User errors (bad files, parse errors) are printed as one clear message without a traceback; set
``PCBEM_DEBUG=1`` to see tracebacks.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Callable, Sequence

from . import __version__
from .errors import PcbEmError

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_NOT_IMPLEMENTED = 2


# ---------------------------------------------------------------------------------------------
# import
# ---------------------------------------------------------------------------------------------
def _fmt_m(v: float | None, unit: str = "mm", scale: float = 1e3, nd: int = 3) -> str:
    return "-" if v is None else f"{v * scale:.{nd}f} {unit}"


def print_board_summary(s: dict, out=None) -> None:
    out = out or sys.stdout
    src = s["source"]
    w, h = s["board_size_m"]
    print(f"Board    {s.get('name')}  ({src['format']} {src.get('format_version') or ''}, {src['path']})", file=out)
    print(f"Size     {w * 1e3:.3f} x {h * 1e3:.3f} mm, thickness {_fmt_m(s.get('thickness_m'))}"
          f" [{s.get('thickness_source')}]", file=out)
    print(f"Counts   {s['n_copper_layers']} copper layers, {s['n_nets']} nets, {s['n_footprints']} footprints, "
          f"{s['n_pads']} pads, {s['n_vias']} vias, {s['n_tracks']} tracks, {s['n_zones']} zones", file=out)
    conf = s.get("stackup_confidence")
    print("Stackup (top -> bottom)" + (f", confidence: {conf}" if conf else "") + ":", file=out)
    print(f"  {'layer':<16} {'type':<10} {'thickness':>11} {'er':>6} {'tan d':>7}  {'material':<10} source", file=out)
    area = {L["name"]: L["copper_area_m2"] for L in s["copper_layers"]}
    for L in s["stackup"]:
        er = "" if L.get("er") is None else f"{L['er']:.3g}"
        td = "" if L.get("loss_tangent") is None else f"{L['loss_tangent']:.3g}"
        th = "-" if L.get("thickness_m") is None else f"{L['thickness_m'] * 1e6:.1f} um"
        extra = f"  copper {area[L['name']] * 1e6:.1f} mm2" if L["name"] in area else ""
        flag = " *" if L.get("source") == "default" else ""
        print(f"  {L['name']:<16} {L['type']:<10} {th:>11} {er:>6} {td:>7}  {str(L.get('material') or ''):<10} "
              f"{L.get('source')}{flag}{extra}", file=out)
    if s["assumptions"]:
        print(f"Assumptions ({len(s['assumptions'])}, * = default value not read from the input):", file=out)
        for a in s["assumptions"]:
            tag = " [CAD default]" if a.get("category") == "cad_default" else ""
            print(f"  - {a['field']} = {a['value']:.6g} {a.get('unit') or ''}{tag}: {a['reason']}"
                  if isinstance(a["value"], float) else
                  f"  - {a['field']} = {a['value']} {a.get('unit') or ''}{tag}: {a['reason']}", file=out)
    for wmsg in s["warnings"]:
        print(f"Warning: {wmsg}", file=out)


def cmd_import(a: argparse.Namespace) -> int:
    from .board import load_board
    from .board.export import board_geometry, board_summary, write_json

    t0 = time.perf_counter()
    board = load_board(a.board, stackup=a.stackup)
    s = board_summary(board)
    s["import_time_s"] = round(time.perf_counter() - t0, 3)
    if not a.quiet:
        print_board_summary(s)
        print(f"Imported in {s['import_time_s']:.2f} s")
    if a.json:
        write_json(s, a.json)
        if not a.quiet:
            print(f"Summary written to {a.json}")
    if a.geometry:
        write_json(board_geometry(board, lod=a.geometry_lod, encoding=a.geometry_encoding), a.geometry)
        if not a.quiet:
            print(f"Geometry written to {a.geometry}")
    if a.preview:
        from .board.plot import plot_board
        plot_board(board, a.preview)
        if not a.quiet:
            print(f"Preview written to {a.preview}")
    return EXIT_OK


# ---------------------------------------------------------------------------------------------
# datasheets
# ---------------------------------------------------------------------------------------------
def print_datasheet_summary(doc: dict, out=None) -> None:
    out = out or sys.stdout
    from .datasheets.units import fmt_si

    for f in doc["files"]:
        refs = ", ".join(f"{b['ref']} ({b['value']})" for b in f["board_refs"]) or "-"
        how = "from cache" if f.get("cached") else f"{f['extraction_s']:.1f} s"
        print(f"{f['file']}: part {f['part']} (from {f['part_source']}; board {refs}; {f['pages']} pages, {how})",
              file=out)
        sel = [v for v in doc["values"] if v["file"] == f["file"] and v["role"] == "selected"]
        for v in sel:
            page = f"p.{v['page']}" if v.get("page") else "user"
            mark = {"accepted": " ", "needs_review": "?", "confirmed": "C", "overridden": "O"}.get(v["status"], " ")
            orig = (f" (was {fmt_si(v['original_value'], v['unit'])})" if v.get("original_value") is not None else "")
            print(f"  {mark} {v['part']:<11} {v['parameter']:<14} {fmt_si(v['value'], v['unit']):>11}{orig}  "
                  f"{v['confidence']:.2f} {v['method']:<13} {page:<6} {v['text'][:70]}", file=out)
        others = [v for v in doc["values"] if v["file"] == f["file"] and v["role"] == "other_variant"]
        if others:
            seen = set()
            for v in others:
                k = (v["part"], v["parameter"])
                if k in seen:
                    continue
                seen.add(k)
                print(f"    other variant {v['part']}: {v['parameter']} = {fmt_si(v['value'], v['unit'])} "
                      f"(p.{v['page']}, not on the board)", file=out)
        secs = [s for s in doc["sections"] if s["file"] == f["file"] and s["kind"] in
                ("layout_guidelines", "pin_functions", "electrical_characteristics", "switching_characteristics",
                 "recommended_operating_conditions")]
        if secs:
            print("  sections: " + ", ".join(f"{s['kind']} p.{s['page']}" for s in secs), file=out)
        npins = [p for p in doc["pins"] if p["file"] == f["file"]]
        if npins:
            print(f"  pins: {len(npins)} rows (" + ", ".join(sorted({p['name'] for p in npins})[:12]) + ")", file=out)
    refs: dict[str, list[dict]] = {}
    for p in doc.get("board_pins") or []:
        refs.setdefault(p["ref"], []).append(p)
    for ref, ps in refs.items():
        print(f"Board pins {ref} ({ps[0]['part']}, {ps[0]['package_column']}): "
              + ", ".join(f"{p['name']}({p['pin']})={p['net'] or '-'}" for p in ps), file=out)
        for p in ps:
            if p.get("check"):
                print(f"  check: {p['check']}", file=out)
    for a in doc["assumptions"]:
        print(f"Assumption: {a['field']}: {a['reason']}", file=out)
    for line in doc["overrides"]["applied"]:
        print(f"Override: {line}", file=out)
    llm = doc["llm"]
    if llm["enabled"]:
        for L in llm["files"]:
            print(f"LLM ({llm['model']}) {L['file']}: {L['proposals']} proposals, {len(L['accepted'])} accepted "
                  f"(needs review), {len(L['dropped'])} dropped" + (f", error: {L['error']}" if L.get("error") else ""),
                  file=out)
            for d in L["dropped"]:
                print(f"    dropped {d['parameter']} = {d['value']} {d['unit']}: {d['reason']}", file=out)
    s = doc["summary"]
    print(f"{s['files']} datasheets, {s['selected']} parameters ({s['accepted']} accepted, {s['needs_review']} need "
          f"review, {s['confirmed']} confirmed, {s['overridden']} overridden), {s['values']} values with provenance, "
          f"{s['sections']} sections, {s['pins']} pin rows in {s['seconds']:.1f} s", file=out)


def cmd_datasheets(a: argparse.Namespace) -> int:
    from .datasheets import extract_datasheets, write_outputs

    if not 0.0 <= a.threshold <= 1.0:
        print("error: --threshold must be between 0 and 1", file=sys.stderr)
        return EXIT_ERROR
    llm = False if a.no_llm else None
    progress = None if a.quiet else (lambda m: print(m, file=sys.stderr, flush=True))
    doc = extract_datasheets(a.pdfs, board=a.board, overrides=a.overrides, threshold=a.threshold, llm=llm,
                             progress=progress, use_cache=not a.no_cache)
    out_dir = a.out if a.out is not None else (None if a.json else Path("."))
    written = write_outputs(doc, out_dir, a.json)
    if a.html:
        from .datasheets.review import write_review_html
        written["html"] = str(write_review_html(doc, a.html))
    if not a.quiet:
        print_datasheet_summary(doc)
        for k in ("values", "overrides", "json", "html"):
            if k in written:
                print(f"Written: {written[k]}")
        if written.get("needs_review"):
            print(f"{written['needs_review']} value(s) need review: edit {written['overrides']} and re-run with "
                  f"--overrides {written['overrides']}")
    return EXIT_OK


# ---------------------------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------------------------
def cmd_doctor(a: argparse.Namespace) -> int:
    from .env import environment_report

    rep = environment_report()
    if a.json:
        print(json.dumps(rep, indent=1))
        return EXIT_OK
    print(f"pcb-em-sim {__version__}, Python {rep['python']} ({rep['prefix']})")
    m = rep["machine"]
    print(f"Machine: {m['cpu']}, {m['cores']} cores, {m['ram_gb']} GB RAM, {m['os']}")
    for g, pk in rep["groups"].items():
        print(f"[{g}]")
        for n, v in pk.items():
            print(f"  {n:<18} {v or 'not installed'}")
    print("Tier 2 (DOLFINx): " + ("available" if rep["tier2_available"] else "NOT available (conda environment needed)"))
    return EXIT_OK


# ---------------------------------------------------------------------------------------------
# benchmarks
# ---------------------------------------------------------------------------------------------
def cmd_benchmarks(a: argparse.Namespace) -> int:
    from .verification.registry import cases
    from .verification.runner import print_table, run_benchmarks

    if a.list:
        for c in cases().values():
            print(f"{c.id:<5} {c.group:<4} {c.kind:<9} {', '.join(c.quantities)[:60]:<60}  {c.title}")
        return EXIT_OK
    profile = "quick" if a.quick else "full"
    if not a.quiet:
        print(f"Running benchmarks ({profile} profile{', ' + a.only if a.only else ''}) ...", flush=True)
    try:
        doc = run_benchmarks(profile, a.only, a.maps_dir, a.json, workers=a.workers,
                             progress=None if a.quiet else sys.stdout)
    except ValueError as e:
        raise PcbEmError(str(e)) from None
    print_table(doc)
    if a.json:
        print(f"JSON written to {a.json}")
    return EXIT_ERROR if doc["summary"]["failed"] else EXIT_OK


# ---------------------------------------------------------------------------------------------
# verify / export-reference
# ---------------------------------------------------------------------------------------------
def cmd_verify(a: argparse.Namespace) -> int:
    from .verification.verify import print_report, run_verify

    doc = run_verify(a.refs, a.results, workers=a.workers, progress=None if a.quiet else sys.stderr,
                     json_out=a.json, html_out=a.html)
    print_report(doc)
    if a.json:
        print(f"JSON written to {a.json}")
    if a.html:
        print(f"HTML written to {a.html}")
    s = doc["summary"]
    return EXIT_ERROR if s["failed"] or s.get("nothing_compared") else EXIT_OK


def cmd_export_reference(a: argparse.Namespace) -> int:
    from .verification.export import export_cli

    written = export_cli(benchmark=a.benchmark, all_=a.all, run=a.run, board=a.board, region=a.region,
                         port=a.port, shorts=a.short, nets=a.nets, out=a.out, name=a.name)
    for mid, files in written.items():
        print(f"{mid}: " + ", ".join(Path(f).name for f in files))
    print(f"{len(written)} model(s) exported to {a.out}. Run a script in your COMSOL/Ansys environment (see its "
          f"header), then: pcb-em-sim verify --refs {Path(a.out) / 'refs'} --results BENCHMARKS_JSON")
    if (Path(a.out) / "run_all_comsol.sh").exists() and not (a.run or a.board):
        print(f"All at once: {Path(a.out) / 'run_all_comsol.sh'} [mph|java]  or  python "
              f"{Path(a.out) / 'run_all_maxwell.py'}  (run every script, collect refs_comsol/ or refs_pyaedt/, verify)")
    return EXIT_OK


# ---------------------------------------------------------------------------------------------
# analyse
# ---------------------------------------------------------------------------------------------
def cmd_analyse(a: argparse.Namespace) -> int:
    from .analysis.orchestrator import analyse

    code, run = analyse(a.board, datasheets=a.datasheets, stackup=a.stackup, overrides=a.overrides,
                        thresholds=a.thresholds, analyses=a.analyses, profile=a.profile, refine=a.refine,
                        out=a.out, workers=a.workers)
    if code == 0:
        print_run_summary(run)
    else:
        print(f"run {run.name}: {'cancelled' if code == 3 else 'failed'} (see {run / 'log.txt'})", file=sys.stderr)
    return code


def print_run_summary(run: Path, out=None) -> None:
    out = out or sys.stdout
    res = json.loads((run / "results.json").read_text())
    man = json.loads((run / "manifest.json").read_text())
    print(f"\nRun {res['run_id']} ({man['settings']['profile']} profile): {man['status']} in "
          f"{man['wall_time_s']:.1f} s -> {run}", file=out)
    for s in man["steps"]:
        print(f"  {s['name']:<15} {s['status']:<9} {s['elapsed_s']:7.2f} s  {s.get('message', '')[:90]}", file=out)
    fs = res["findings"]
    print(f"Findings ({len(fs)}):", file=out)
    for f in fs[:15]:
        sug = f.get("suggestion") or {}
        ba = ""
        if sug.get("after"):
            ba = f"  [re-simulated: {sug['before']['value']:.4g} -> {sug['after']['value']:.4g} {sug['after']['unit']}]"
        print(f"  {f['rank']:>2}. [{f['severity']:<6}] {f['title'][:110]}{ba}", file=out)
    for r in res.get("refinements", []):
        print(f"Refinement {r['loop']}: tier 1 {r['tier1']['value'] * 1e9:.3f} nH, tier 2 "
              f"{r['tier2']['value'] * 1e9:.3f} nH ({r['difference_pct']:+.2f} %)", file=out)
    print(f"Report: {run / 'report.html'}", file=out)


# ---------------------------------------------------------------------------------------------
# compare
# ---------------------------------------------------------------------------------------------
def cmd_compare(a: argparse.Namespace) -> int:
    from .analysis.compare import compare_runs
    from .report.html import fmt_value

    out = a.out if a.out is not None else Path(a.run_b).parent / f"compare_{Path(a.run_a).name}__{Path(a.run_b).name}"
    doc = compare_runs(a.run_a, a.run_b, out, html=not a.no_html)
    if a.quiet:
        return EXIT_OK
    ra, rb = doc["run_a"], doc["run_b"]
    print(f"Compare A = {ra['run_id']} ({ra.get('board')}, {ra.get('profile')})  ->  B = {rb['run_id']} "
          f"({rb.get('board')}, {rb.get('profile')})")
    for n in doc["notes"]:
        print(f"Note: {n}")
    if doc["input_diffs"]:
        print("Inputs that differ:")
        for d in doc["input_diffs"][:20]:
            u = d.get("unit") or ""
            fa = fmt_value(d["a"], u) if isinstance(d.get("a"), (int, float)) and not isinstance(d.get("a"), bool) else d.get("a")
            fb = fmt_value(d["b"], u) if isinstance(d.get("b"), (int, float)) and not isinstance(d.get("b"), bool) else d.get("b")
            print(f"  {d['category']:<9} {d['field']:<44} {fa}  ->  {fb}")
    fd = doc["findings_diff"]
    print(f"Findings: {len(fd['removed'])} resolved, {len(fd['added'])} new, {len(fd['changed'])} changed, "
          f"{len(fd['unchanged'])} unchanged")
    for st, tag in (("removed", "resolved"), ("added", "new"), ("changed", "changed"), ("unchanged", "same")):
        for f in fd[st]:
            side = f["b"] or f["a"]
            dp = "" if f.get("delta_pct") is None else f"  ({f['delta_pct']:+.1f} %)"
            sev = f"{(f['a'] or {}).get('severity', '-')} -> {(f['b'] or {}).get('severity', '-')}"
            print(f"  [{tag:<8}] {f['physics']:<9} {sev:<17} {str(side.get('title'))[:90]}{dp}")
    base = [d for d in doc["result_diffs"] if d.get("scenario") is None]
    if base:
        print("Result deltas (A -> B):")
        print(f"  {'quantity':<10} {'nets':<28} {'A':>13} {'B':>13} {'delta':>9}")
        for d in base:
            dp = "-" if d.get("delta_pct") is None else f"{d['delta_pct']:+.2f} %"
            print(f"  {d['quantity']:<10} {', '.join(d['nets'])[:28]:<28} {fmt_value(d['a'], d['unit']):>13} "
                  f"{fmt_value(d['b'], d['unit']):>13} {dp:>9}")
        ns = len(doc["result_diffs"]) - len(base)
        if ns:
            print(f"  (+ {ns} re-simulated suggestion scenarios in compare.json)")
    if doc["map_diffs"]:
        print("Field-map differences (B - A on A's grid):")
        for m in doc["map_diffs"]:
            l2 = "-" if m.get("l2_rel") is None else f"{100 * m['l2_rel']:.1f} %"
            pk = "-" if m.get("peak_delta_pct") is None else f"{m['peak_delta_pct']:+.1f} %"
            print(f"  {m['id']:<24} {m['layer']:<8} peak {pk:>8}  rel. L2 {l2:>7}  -> {m['file']}")
    print(f"Written: {Path(out) / 'compare.json'}" + ("" if a.no_html else f", {Path(out) / 'compare.html'}")
          + f" ({doc['elapsed_s']:.1f} s)")
    return EXIT_OK


# ---------------------------------------------------------------------------------------------
# ui
# ---------------------------------------------------------------------------------------------
def cmd_ui(a: argparse.Namespace) -> int:
    from .ui.server import serve

    try:
        return serve(port=a.port, runs=a.runs, open_browser=not a.no_browser, host=a.host)
    except KeyboardInterrupt:
        return EXIT_OK


# ---------------------------------------------------------------------------------------------
# commands filled by later jobs
# ---------------------------------------------------------------------------------------------
def _not_implemented(name: str) -> Callable[[argparse.Namespace], int]:
    def run(a: argparse.Namespace) -> int:
        print(f"pcb-em-sim {name}: not implemented yet", file=sys.stderr)
        return EXIT_NOT_IMPLEMENTED
    return run


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pcb-em-sim",
        description="Tiered PCB electromagnetic field simulator: import a board, analyse it (closed forms, "
                    "2D/2.5D FEM, PEEC, local 3D FEM), verify against references, browse results in a local UI.")
    p.add_argument("--version", action="version", version=f"pcb-em-sim {__version__}")
    sub = p.add_subparsers(dest="command", metavar="COMMAND")

    s = sub.add_parser("import", help="import a board (KiCad, Gerber/Excellon dir or zip, ODB++, IPC-2581) and "
                                      "print its summary", description="Import a board into the unified model.")
    s.add_argument("board", type=Path, help=".kicad_pcb, Gerber/Excellon folder or .zip, ODB++ folder/.tgz, IPC-2581 .xml")
    s.add_argument("--stackup", type=Path, help="user stackup.yaml overriding file values and defaults")
    s.add_argument("--json", type=Path, help="write the board summary (pcbem.board_summary/1)")
    s.add_argument("--geometry", type=Path, help="write the render geometry (pcbem.geometry/1)")
    s.add_argument("--geometry-lod", choices=["full", "ui", "overview"], default="full",
                   help="copper simplification for --geometry: full 0.5 um (default), ui 5 um, overview 25 um")
    s.add_argument("--geometry-encoding", choices=["nested", "flat"], default="nested",
                   help="copper polygons as nested [x, y] lists (default) or flat integer arrays (compact, fast in a browser)")
    s.add_argument("--preview", type=Path, help="write a PNG preview of every copper layer")
    s.add_argument("--quiet", "-q", action="store_true", help="no console summary")
    s.set_defaults(func=cmd_import)

    s = sub.add_parser("datasheets", help="extract key parameters from datasheet PDFs (with page/bbox provenance)",
                       description="Extract f_sw, edge times, currents and voltages, pin functions and layout-guideline "
                                   "sections from datasheet PDFs with pdfplumber. Every value records file, page, "
                                   "bbox, matched text and confidence; low-confidence values go to "
                                   "datasheet_overrides.yaml for confirmation. If ANTHROPIC_API_KEY is set, Claude "
                                   "proposes missed values with citations that are verified against the PDF text.")
    s.add_argument("pdfs", nargs="+", type=Path, help="PDF files or folders")
    s.add_argument("--board", type=Path, help="board file: match parts and variants to footprint values")
    s.add_argument("--overrides", type=Path, help="datasheet_overrides.yaml with confirmed/overridden values")
    s.add_argument("--out", type=Path, help="folder for datasheet_values.json and datasheet_overrides.yaml "
                                            "(default: current folder unless only --json is given)")
    s.add_argument("--json", type=Path, help="also write the values JSON here")
    s.add_argument("--threshold", type=float, default=0.8, help="confidence below which values need review (0.8)")
    s.add_argument("--no-llm", action="store_true", help="never call the Anthropic API, even if ANTHROPIC_API_KEY is set")
    s.add_argument("--html", type=Path, help="also write a review page: every value next to a crop of its PDF page")
    s.add_argument("--no-cache", action="store_true", help="re-parse every PDF (default: reuse ~/.cache/pcb-em-sim "
                                                           "results for unchanged PDFs and extractor code)")
    s.add_argument("--quiet", "-q", action="store_true")
    s.set_defaults(func=cmd_datasheets)

    s = sub.add_parser("analyse", aliases=["analyze"], help="run the field analysis on a board and write a run folder",
                       description="First-pass field analysis: tier-0 closed forms on everything, tier-1 2D/2.5D FEM "
                                   "and PEEC where it matters (power nets, hot loops, high-voltage gaps, fast-edge "
                                   "trace classes), tier-2 DOLFINx on --refine regions; ranked findings with "
                                   "re-simulated suggestions and a self-contained report.html in the run folder.")
    s.add_argument("board", type=Path, help=".kicad_pcb, Gerber/Excellon folder or .zip, ODB++, IPC-2581")
    s.add_argument("--datasheets", type=Path, help="folder (or PDF) with the datasheets of the board's parts")
    s.add_argument("--stackup", type=Path, help="stackup.yaml overriding the board's stackup")
    s.add_argument("--overrides", type=Path, help="datasheet_overrides.yaml (confirmed/overridden values; optional "
                                                  "net_voltages: {net: V})")
    s.add_argument("--thresholds", type=Path, help="YAML with thresholds:/defaults: entries overriding "
                                                   "config/thresholds.yaml")
    s.add_argument("--analyses", default="dc,loops,clearance,impedance,acr",
                   help="comma-separated subset of dc,loops,clearance,impedance,acr")
    s.add_argument("--profile", choices=["smoke", "full"], default="full",
                   help="smoke: coarse meshes, commutation loops only (about a minute); full: the first pass (default)")
    s.add_argument("--smoke", action="store_const", dest="profile", const="smoke", help="= --profile smoke")
    s.add_argument("--refine", action="append", default=[], metavar="REGION",
                   help="tier-2 region x0,y0,x1,y1 in mm (board frame) or finding:<id> (repeatable)")
    s.add_argument("--out", type=Path, help="run folder (default runs/<board>_<date-time>)")
    s.add_argument("--workers", type=int, help="worker processes for the commutation-loop PEEC and 2D "
                                               "cross-section solves (default: half the cores, at most 4; 0 = none)")
    s.set_defaults(func=cmd_analyse)

    s = sub.add_parser("benchmarks", help="run the verification benchmark suite V1-V8",
                       description="Run the verification benchmarks (report Verification plan): every case is solved "
                                   "on three mesh levels; exact-reference cases print PASS/FAIL against the pinned "
                                   "references, self-referenced cases print SELF-REF with their convergence. "
                                   "Exit code 1 if any row FAILs.")
    s.add_argument("--quick", action="store_true", help="coarser mesh levels (still within every tolerance)")
    s.add_argument("--only", help="comma-separated groups or cases, e.g. V1,V4b,V7")
    s.add_argument("--json", type=Path, help="write the pcbem.benchmarks/1 JSON here")
    s.add_argument("--maps-dir", type=Path, help="folder for field-map CSVs (default: <json folder>/maps)")
    s.add_argument("--workers", type=int, help="parallel worker processes (default: half the cores)")
    s.add_argument("--list", action="store_true", help="list the registered cases and exit")
    s.add_argument("--quiet", "-q", action="store_true", help="no progress lines")
    s.set_defaults(func=cmd_benchmarks)

    s = sub.add_parser("verify", help="compare benchmark results with COMSOL/Maxwell reference files",
                       description="Read reference files (refs/<id>.csv scalars and refs/<id>_<field>.csv maps, or "
                                   "the COMSOL plain-text table/data exports <id>.txt / <id>_<field>.txt), match them "
                                   "to the tool's benchmark rows and print the pass/fail table with the summary line "
                                   "'N passed, M failed'. Maps: relative L2, peak error and peak-location distance on "
                                   "the tool's grid. SELF-REF rows with an external reference become PASS/FAIL. Exit "
                                   "code 1 on any FAIL or malformed reference file. Formats: docs/verification/README.md.")
    s.add_argument("--refs", type=Path, required=True, help="folder with the reference files (e.g. the scripts' refs/)")
    s.add_argument("--results", type=Path, help="pcbem.benchmarks/1 JSON (default: run benchmarks --quick for the "
                                                "benchmarks the reference files name)")
    s.add_argument("--json", type=Path, help="also write the comparison as JSON (pcbem.verify/1)")
    s.add_argument("--html", type=Path, help="also write the table as a styled page (source links, map difference "
                                             "figure); figures go next to it")
    s.add_argument("--workers", type=int, help="worker processes when benchmarks are run")
    s.add_argument("--quiet", "-q", action="store_true", help="no progress lines")
    s.set_defaults(func=cmd_verify)

    s = sub.add_parser("export-reference", help="write MPh / COMSOL Java / PyAEDT reference scripts",
                       description="From the tool's model object of a benchmark (or a tier-2 board region) write "
                                   "<id>_model.json (pcbem.reference_model/1) and three scripts that build and solve "
                                   "the same model: <id>_mph.py (MPh 1.4, COMSOL), <id>_comsol.java (comsolbatch) and "
                                   "<id>_pyaedt.py (PyAEDT 1.11, Maxwell 2D/3D). Each writes refs/<id>.csv (+ maps) "
                                   "for `pcb-em-sim verify --refs`.")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--benchmark", help="one benchmark id, e.g. V5b (comma-separated list allowed)")
    g.add_argument("--all", action="store_true", help="all registered benchmarks (V1a ... V8b)")
    g.add_argument("--run", type=Path, help="run folder (its manifest names the board) for a --region export")
    g.add_argument("--board", type=Path, help="board file for a --region export without a run folder")
    s.add_argument("--region", help="x0,y0,x1,y1 in mm (board frame): the tier-2 region box (grown by 3 x the "
                                    "board thickness, as tier 2 does)")
    s.add_argument("--port", help="REF:PAD+:PAD- of the loop's port component (default: from the run's hot-loop "
                                  "table when it has one inside the region)")
    s.add_argument("--short", action="append", default=[], metavar="REF:PADA:PADB",
                   help="closed switch of the loop (repeatable)")
    s.add_argument("--nets", help="comma-separated nets of the region model (default: the port/short pads' nets)")
    s.add_argument("--name", help="model id for a region export (default: region_<x0>_<y0>_<x1>_<y1>)")
    s.add_argument("--out", type=Path, required=True, help="output folder")
    s.set_defaults(func=cmd_export_reference)

    s = sub.add_parser("compare", help="compare two run folders (before/after a design change)",
                       description="Compare two finished run folders: findings matched by physics, nets and location "
                                   "(resolved / new / changed / unchanged with value deltas), results matched by "
                                   "quantity and entities (a, b, delta %), and per-layer field-map differences (B "
                                   "resampled onto A's grid: signed B - A and relative difference). Writes "
                                   "compare.json (pcbem.compare/1), maps/diff_*.json + maps/rel_*.json and a "
                                   "self-contained compare.html. No new solve: every number comes from the two runs.")
    s.add_argument("run_a", type=Path, help="run folder A (before)")
    s.add_argument("run_b", type=Path, help="run folder B (after)")
    s.add_argument("--out", type=Path, help="output folder (default: <runs>/compare_<A>__<B> next to run B)")
    s.add_argument("--no-html", action="store_true", help="skip compare.html (compare.json and the maps only)")
    s.add_argument("--quiet", "-q", action="store_true")
    s.set_defaults(func=cmd_compare)

    s = sub.add_parser("ui", help="start the local web UI on 127.0.0.1",
                       description="Serve the local web UI (upload, configure, run with live progress, board and "
                                   "field-map viewer, findings, refine, verification, downloads) on 127.0.0.1 only. "
                                   "Runs are ordinary run folders under --runs, shared with the CLI.")
    s.add_argument("--port", type=int, default=0, help="TCP port (default: a free port)")
    s.add_argument("--runs", type=Path, default=Path("runs"), help="runs folder (default ./runs)")
    s.add_argument("--host", default="127.0.0.1", help="loopback address only (127.0.0.1 / localhost); "
                                                       "anything else is refused")
    s.add_argument("--no-browser", action="store_true", help="do not open a browser window")
    s.set_defaults(func=cmd_ui)

    s = sub.add_parser("doctor", help="show dependency versions and which tiers can run here")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_doctor)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    a = parser.parse_args(argv)
    if not getattr(a, "func", None):
        parser.print_help()
        return EXIT_ERROR
    try:
        return int(a.func(a) or 0)
    except PcbEmError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except Exception as e:  # noqa: BLE001
        if os.environ.get("PCBEM_DEBUG"):
            raise
        print(f"internal error: {type(e).__name__}: {e} (set PCBEM_DEBUG=1 for a traceback and please report it)",
              file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
