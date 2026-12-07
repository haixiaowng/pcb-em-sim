#!/usr/bin/env python
"""Publish example ``analyse`` runs under docs/analysis/: each run's self-contained report, a summary.json and
an index page with the top findings per run.

    ~/opt/envs/pcbem/bin/python scripts/analysis_examples.py LABEL=RUN_DIR [LABEL=RUN_DIR ...]

LABEL becomes the folder name (e.g. ``mppt-2420-hc_full=/tmp/pcbem_timing_full2``). The committed timing record
(docs/timing/first_pass_mppt-2420-hc.json) is summarised on the page when present.
"""
from __future__ import annotations

import html
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "analysis"
TIMING = ROOT / "docs" / "timing" / "first_pass_mppt-2420-hc.json"
SEV_COL = {"high": "#b42318", "medium": "#b54708", "low": "#475467"}


CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def _chrome_shot(url: str, png: Path, width: int, height: int) -> bool:
    """Headless Chrome screenshot (the virtual-time budget lets the multi-MB report finish loading)."""
    import subprocess
    exe = shutil.which("google-chrome") or shutil.which("chromium") or (str(CHROME) if CHROME.exists() else None)
    if exe is None:
        return False
    r = subprocess.run([exe, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--virtual-time-budget=15000",
                        f"--window-size={width},{height}", f"--screenshot={png}", url],
                       capture_output=True, timeout=180)
    return r.returncode == 0 and png.exists() and png.stat().st_size > 20000


def screenshots(dst: Path) -> list[str]:
    """report_top.png (summary + findings) and report_maps.png (the field-map section on its own page, with the
    report's styles) of ``dst/report.html``; returns the written file names."""
    page = (dst / "report.html").read_text(encoding="utf-8")
    out = []
    if _chrome_shot((dst / "report.html").resolve().as_uri(), dst / "report_top.png", 1280, 2400):
        out.append("report_top.png")
    i, j = page.find('<section id="maps"'), -1
    if i >= 0:
        j = page.find("</section>", i)
    if i >= 0 and j > i:
        head = page[: page.find("<body")] if "<body" in page else "<html><head><meta charset=utf-8></head>"
        n_fig = page.count('<figure class="map', i, j)
        tmp = dst / "_maps_only.html"
        tmp.write_text(head + "<body><main>" + page[i: j + len("</section>")] + "</main></body></html>",
                       encoding="utf-8")
        try:
            if _chrome_shot(tmp.resolve().as_uri(), dst / "report_maps.png", 1280, max(1600, 560 * (n_fig + 1) // 2)):
                out.append("report_maps.png")
        finally:
            tmp.unlink(missing_ok=True)
    return out


def main(argv: list[str]) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    runs, sections = [], []
    shots = "--no-screenshots" not in argv
    argv = [a for a in argv if not a.startswith("--")]
    for arg in argv:
        label, _, d = arg.partition("=")
        run = Path(d)
        man = json.loads((run / "manifest.json").read_text())
        res = json.loads((run / "results.json").read_text())
        if man["status"] != "done":
            print(f"{run}: status {man['status']}, skipped", file=sys.stderr)
            continue
        dst = OUT / label
        dst.mkdir(exist_ok=True)
        shutil.copyfile(run / "report.html", dst / "report.html")
        pngs = screenshots(dst) if shots else [p.name for p in sorted(dst.glob("report_*.png"))]
        fs = res["findings"]
        n_after = sum(1 for f in fs if (f.get("suggestion") or {}).get("after"))
        board = res["board"].get("name") or label
        refs = res.get("refinements") or []
        st = man["settings"]
        runs.append({"label": label, "board": board, "profile": st["profile"], "analyses": st["analyses"],
                     "refine": st.get("refine") or [], "wall_time_s": man["wall_time_s"], "n_findings": len(fs),
                     "n_after": n_after, "n_results": len(res["results"]), "n_refinements": len(refs),
                     "cpu": man["machine"].get("cpu"), "created": man["created"]})
        rows = []
        for f in fs[:8]:
            s = f.get("suggestion") or {}
            a = s.get("after")
            col = SEV_COL.get(f["severity"], "#475467")
            rows.append(f"<tr><td>{f['rank']}</td><td style='color:{col};font-weight:600'>{f['severity']}</td>"
                        f"<td class=l>{html.escape(f['title'])}</td><td class=l>{html.escape(s.get('text', ''))}</td>"
                        f"<td>{'yes' if a else '-'}</td></tr>")
        ref_txt = "".join(
            f"<li>{html.escape(r.get('quantity', ''))} of loop {html.escape(str(r.get('loop', '')))}: tier 1 "
            f"{r['tier1']['value']:.4g} vs tier 2 {r['tier2']['value']:.4g} {html.escape(r['tier1'].get('unit', ''))} "
            f"({r['difference_pct']:+.1f} %)</li>" for r in refs if r.get("tier1") and r.get("tier2"))
        sections.append(
            f"<h2>{html.escape(board)} &middot; {st['profile']} profile"
            f"{' &middot; ' + html.escape(' + '.join(st['analyses'])) + ' only' if len(st['analyses']) < 5 else ''}"
            f"{' &middot; refine ' + html.escape(', '.join(st['refine'])) if st.get('refine') else ''}</h2>"
            f"<p><a href='{label}/report.html'><b>open the full report</b></a> (single self-contained file) &middot; "
            + "".join(f"<a href='{label}/{p}'>screenshot: {'summary + findings' if 'top' in p else 'field maps'}"
                      f"</a> &middot; " for p in pngs) +
            f"{man['wall_time_s']:.0f} s on {html.escape(str(man['machine'].get('cpu')))} &middot; "
            f"{len(res['results'])} results, {len(fs)} findings ({n_after} with a re-simulated after value), "
            f"{len(res['field_maps'])} field maps</p>"
            + (f"<ul>{ref_txt}</ul>" if ref_txt else "")
            + ("<table><tr><th>#</th><th>severity</th><th>finding</th><th>suggestion</th><th>re-sim</th></tr>"
               + "".join(rows) + "</table>" if rows else
               f"<p><i>No findings: analyses {html.escape(', '.join(st['analyses']))} stay below their "
               "thresholds (the report lists every value with its threshold).</i></p>"))
    timing = None
    if TIMING.exists():
        t = json.loads(TIMING.read_text())
        timing = {k: t[k] for k in ("cpu", "cores", "ram_gb", "wall_time_s", "within_budget")}
        sections.insert(0, f"<p class=box><b>Timing record</b> (docs/timing/first_pass_mppt-2420-hc.json): full first "
                           f"pass on {html.escape(t['cpu'])}, {t['cores']} cores, {t['ram_gb']} GB: "
                           f"<b>{t['wall_time_s']:.0f} s</b> (budget 600 s). "
                           f"{html.escape(t['comparison_to_j1_machine'])}</p>")
    (OUT / "summary.json").write_text(json.dumps({"runs": runs, "timing": timing}, indent=1))
    css = ("body{font:14px/1.45 system-ui,sans-serif;margin:24px auto;max-width:1200px;color:#1f2328;padding:0 16px}"
           "table{border-collapse:collapse;width:100%;margin:8px 0 20px}td,th{border:1px solid #d0d7de;padding:4px 7px;"
           "vertical-align:top;text-align:center}th{background:#f6f8fa}td.l{text-align:left}h2{margin-top:28px;"
           "font-size:19px}.box{background:#f6f8fa;border:1px solid #d0d7de;border-radius:6px;padding:10px 14px}")
    page = ("<!doctype html><html lang=en><meta charset=utf-8><title>pcb-em-sim analyse: example reports</title>"
            f"<style>{css}</style><body><h1>pcb-em-sim analyse: example reports</h1>"
            "<p>Each run below is <code>pcb-em-sim analyse BOARD --datasheets examples/datasheets ...</code> on one of "
            "the example boards; the linked report is the run's report.html. Findings use the thresholds in "
            "src/pcb_em_sim/config/thresholds.yaml.</p>" + "".join(sections) + "</body></html>")
    (OUT / "index.html").write_text(page, encoding="utf-8")
    print(f"wrote {OUT / 'index.html'} ({len(runs)} runs)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
