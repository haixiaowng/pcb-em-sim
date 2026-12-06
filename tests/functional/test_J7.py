#!/usr/bin/env python3
"""J7 gate: `analyse` orchestration, findings + suggestions with before/after, HTML report, --refine, timing record.

Smoke runs on both example boards, then a tier-2 refinement of the primary board's hottest loop, then
export-reference for that region. Also checks the committed full-profile timing record (<= 600 s, this machine).
"""
import html as _html
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (DATASHEETS, ESP, FUNC, MPPT, ROOT, check, check_provenance, die, finish, is_num,  # noqa: E402
                     load_json, machine_cpu, rel_err, require_env, tmpdir, tool)

require_env()
exp = load_json(FUNC / "expected_boards.json", "expected boards")["boards"]
out = tmpdir("J7")

# ---- timing record of the full first pass (measured once by the builder) ----
t = load_json(ROOT / "docs" / "timing" / "first_pass_mppt-2420-hc.json", "timing record")
check(t.get("profile") == "full", "timing record: profile must be 'full'")
check(is_num(t.get("wall_time_s")) and 0 < t["wall_time_s"] <= 600, f"timing record: wall_time_s {t.get('wall_time_s')} not in (0, 600]")
check(t.get("cpu") == machine_cpu(), f"timing record not measured on this machine: cpu {t.get('cpu')!r} vs {machine_cpu()!r}")
for k in ("cores", "ram_gb", "os", "steps", "comparison_to_j1_machine"):
    check(t.get(k) not in (None, "", []), f"timing record: '{k}' missing")


def run_checks(run, name, board_exp, expect_quantities):
    man = load_json(run / "manifest.json", f"{name} manifest")
    res = load_json(run / "results.json", f"{name} results")
    check(man.get("schema") == "pcbem.run/1" and man.get("status") == "done", f"{name}: manifest schema/status {man.get('schema')}/{man.get('status')}")
    check(man.get("steps") and all(is_num(s.get("elapsed_s")) for s in man["steps"]), f"{name}: manifest steps without elapsed_s")
    for f in ("board.json", "geometry.json", "report.html", "log.txt"):
        check((run / f).exists(), f"{name}: run folder lacks {f}")
    check(res.get("schema") == "pcbem.results/1", f"{name}: results schema {res.get('schema')!r}")
    results = {r.get("id"): r for r in res.get("results", [])}
    check(results, f"{name}: no results")
    for rid, r in results.items():
        check(is_num(r.get("value")) and r.get("unit") is not None, f"{name}: result {rid} without numeric value/unit")
        check_provenance(r.get("provenance"), f"{name}: result {rid}")
    qs = {r.get("quantity") for r in results.values()}
    for q in expect_quantities:
        check(q in qs, f"{name}: no result with quantity '{q}' (has {sorted(q for q in qs if q)})")
    check(any((r.get("provenance") or {}).get("tier") == 1 for r in results.values()), f"{name}: no tier-1 results")
    # per-layer field maps
    fm = res.get("field_maps", [])
    layers = {m.get("layer") for m in fm}
    for L in board_exp["copper_layer_names"]:
        check(L in layers, f"{name}: no field map for copper layer {L}")
    for m in fm:
        check((run / m.get("file", "")).exists() if m.get("file") else False, f"{name}: field map file missing: {m.get('file')}")
        check(m.get("unit") and is_num(m.get("min")) and is_num(m.get("max")), f"{name}: field map {m.get('id')} lacks unit/min/max")
    # thresholds, assumptions
    th = res.get("thresholds") or {}
    check(len(th) >= 5, f"{name}: fewer than 5 thresholds in results.json")
    html = (run / "report.html").read_text(errors="replace") if (run / "report.html").exists() else ""
    check(not re.search(r"""<(script|link|img)[^>]+(src|href)\s*=\s*["']https?://""", html, re.I), f"{name}: report.html loads external resources")
    check("<svg" in html or "data:image" in html, f"{name}: report.html has no embedded maps (svg or data:image)")
    for L in board_exp["copper_layer_names"]:
        check(L in html, f"{name}: report.html does not mention layer {L}")
    for tn in list(th)[:5]:
        check(tn in html, f"{name}: threshold '{tn}' not shown in report.html")
    check(re.search(r"self-ref", html, re.I) and re.search(r"verification", html, re.I), f"{name}: report.html lacks the verification status (with self-ref labels)")
    check(re.search(r"assumption", html, re.I), f"{name}: report.html lacks the assumptions section")
    return man, res, results, html


def finding_checks(res, results, html, name, bbox):
    fs = res.get("findings", [])
    check(fs, f"{name}: no findings")
    check([f.get("rank") for f in fs] == list(range(1, len(fs) + 1)), f"{name}: findings not ranked 1..n in order")
    for f in fs:
        w = f"{name}: finding {f.get('id')}"
        check(f.get("severity") in ("high", "medium", "low", "info"), f"{w}: severity {f.get('severity')!r}")
        check(f.get("result_id") in results, f"{w}: result_id does not point into results")
        loc = f.get("location") or {}
        check(is_num(loc.get("x_m")) and bbox[0] - 1e-3 <= loc["x_m"] <= bbox[2] + 1e-3 and bbox[1] - 1e-3 <= loc.get("y_m", -1) <= bbox[3] + 1e-3,
              f"{w}: location {loc} outside the board")
        th = f.get("threshold") or {}
        check(th.get("name") and is_num(th.get("value")), f"{w}: threshold missing")
        check(isinstance(f.get("nets"), list), f"{w}: nets missing")
        if f.get("result_id") in results:
            check(is_num(f.get("value")) and rel_err(f["value"], results[f["result_id"]]["value"]) < 1e-9, f"{w}: value differs from its result")
        check(f.get("title") and (f["title"] in html or _html.escape(f["title"]) in html), f"{w}: title not in report.html")
    ba = [f for f in fs if (f.get("suggestion") or {}).get("after")]
    check(ba, f"{name}: no finding has a suggestion with a re-simulated 'after' value")
    for f in ba:
        s = f["suggestion"]
        b, a = s.get("before") or {}, s.get("after") or {}
        check(is_num(b.get("value")) and is_num(a.get("value")) and b["value"] != a["value"], f"{name}: finding {f.get('id')} before/after not two different numbers")
        check(a.get("result_id") in results, f"{name}: finding {f.get('id')} 'after' has no result with provenance")
        check(s.get("text") and len(s["text"]) > 20, f"{name}: finding {f.get('id')} suggestion text too short")
    return fs


# ---- primary board ----
e = exp["mppt-2420-hc"]
run1 = out / "mppt"
r = tool("analyse", MPPT, "--datasheets", DATASHEETS, "--profile", "smoke", "--out", run1, timeout=150)
man, res, results, html = run_checks(run1, "mppt smoke", e, ["ir_drop", "loop_L", "E_peak", "Z0", "Rac_Rdc"])
bbox = load_json(run1 / "board.json", "board.json").get("board_bbox_m") or [0, 0, 1, 1]
finding_checks(res, results, html, "mppt smoke", bbox)
cats = {a.get("category") for a in res.get("assumptions", [])}
check("stackup" in cats, "mppt: stackup defaults not listed in results.json assumptions")
check("datasheet" in cats or any("datasheet" in str(a).lower() for a in res.get("assumptions", [])),
      "mppt: no datasheet assumptions/uncertain values listed (TX/LM parts, low-confidence values)")

# ---- second board ----
e2 = exp["esp32-poe-m1"]
run2 = out / "esp32"
tool("analyse", ESP, "--datasheets", DATASHEETS, "--profile", "smoke", "--out", run2, timeout=150)
man2, res2, results2, html2 = run_checks(run2, "esp32 smoke", e2, ["ir_drop", "Z0"])

# ---- refine the hottest loop ----
loops = [r for r in results.values() if r.get("quantity") == "loop_L"]
if not loops:
    die("no loop_L results to refine")
hot = max(loops, key=lambda r: r["value"])
bb = (hot.get("location") or {}).get("bbox_m")
if not (isinstance(bb, list) and len(bb) == 4):
    x, y = hot["location"]["x_m"], hot["location"]["y_m"]
    bb = [x - 5e-3, y - 5e-3, x + 5e-3, y + 5e-3]
region = ",".join(f"{v*1e3:.3f}" for v in bb)
run3 = out / "refine"
tool("analyse", MPPT, "--datasheets", DATASHEETS, "--profile", "smoke", "--analyses", "loops", "--refine", region, "--out", run3, timeout=240)
res3 = load_json(run3 / "results.json", "refine results")
ids3 = {r.get("id"): r for r in res3.get("results", [])}
refs = res3.get("refinements", [])
if check(refs, "refine: results.json has no refinements"):
    rf = refs[0]
    t1, t2 = rf.get("tier1") or {}, rf.get("tier2") or {}
    check(is_num(t1.get("value")) and is_num(t2.get("value")), f"refine: tier1/tier2 values missing: {rf}")
    if is_num(t1.get("value")) and is_num(t2.get("value")) and t1["value"]:
        d = 100 * (t2["value"] - t1["value"]) / t1["value"]
        check(is_num(rf.get("difference_pct")) and abs(rf["difference_pct"] - d) < 0.01, f"refine: difference_pct {rf.get('difference_pct')} != {d:.3f}")
        print(f"  refine {rf.get('quantity')}: tier1 {t1['value']:.4g}, tier2 {t2['value']:.4g}, diff {d:+.2f} %")
        check(abs(d) < 50, f"refine: tiers differ by {d:.1f} % (> 50 %): one of them is wrong")
    p2 = t2.get("provenance") or (ids3.get(t2.get("result_id")) or {}).get("provenance") or {}
    check(p2.get("tier") == 2 and "dolfinx" in str(p2.get("solver", "")).lower(), f"refine: tier-2 provenance is not DOLFINx: {p2}")
    check(t2.get("result_id") in ids3 and t1.get("result_id") in ids3, "refine: tier1/tier2 result_id not in results")
html3 = (run3 / "report.html").read_text(errors="replace")
check(re.search(r"tier[- ]?2", html3, re.I), "refine: report.html does not show the tier-2 value")

# ---- export the refined region for COMSOL/Maxwell ----
exp_dir = out / "region_export"
tool("export-reference", "--run", run3, "--region", region, "--out", exp_dir, timeout=200)
check(any(exp_dir.glob("*_mph.py")) and any(exp_dir.glob("*_pyaedt.py")) and any(exp_dir.glob("*_model.json")),
      "export-reference --region wrote no model/MPh/PyAEDT files")

finish("J7")
