#!/usr/bin/env python3
"""Write docs/verification/full.html: the committed full-profile benchmark run (J6) as a table, with the
"export the reference scripts, run them, verify" workflow. Reads docs/verification/benchmarks_full.json.

    python scripts/verification_full_page.py
"""
from __future__ import annotations

import html
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VER = ROOT / "docs" / "verification"

CSS = """body{font:14px/1.45 -apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;margin:24px 32px;
color:#1d2125;background:#fafafa} h1{font-size:22px;margin:0 0 4px} h2{font-size:18px;margin:26px 0 8px}
.meta{color:#5b636b;margin-bottom:14px} table{border-collapse:collapse;background:#fff;font-size:12.5px;
font-variant-numeric:tabular-nums} th,td{border:1px solid #d9dde1;padding:3px 7px;text-align:right;white-space:nowrap}
th{background:#eef1f4;text-align:center} td.l{text-align:left} td.src{text-align:left;white-space:normal;max-width:430px;
color:#454c53} tr.PASS td.st{background:#dff3e3;color:#11632a;font-weight:600} tr.FAIL td.st{background:#fbe0e0;
color:#9b1c1c;font-weight:600} tr.SELF td.st{background:#fff4d6;color:#7a5600} tr.NOTRUN td.st{background:#eee;color:#555}
.kpi{display:inline-block;background:#fff;border:1px solid #d0d7de;border-radius:6px;padding:8px 14px;margin:0 10px 10px 0}
.kpi b{font-size:20px;display:block} pre{background:#fff;border:1px solid #d0d7de;border-radius:6px;padding:10px 12px;
font-size:12.5px;overflow:auto} .note{color:#454c53;max-width:1100px}"""


def _fmt(v) -> str:
    if v is None:
        return "-"
    if isinstance(v, (int, float)):
        a = abs(v)
        return f"{v:.6g}" if a == 0 or 1e-3 <= a < 1e5 else f"{v:.5e}"
    return html.escape(str(v))


def _status(r: dict) -> tuple[str, str]:
    st = r.get("status") or "-"
    if st == "SELF-REF":
        ok = r.get("self_ref_ok")
        return "SELF", "SELF-REF " + ("converged" if ok else "not converged" if ok is False else "")
    if st == "NOT RUN":
        return "NOTRUN", st
    return st, st


def _source(r: dict) -> str:
    src = r.get("reference_source") or ""
    if r.get("status") == "SELF-REF" and src.startswith("SELF-REF: the tool's own converged solution"):
        return "own converged solution, Richardson over 3 mesh levels (not validated)"
    return src


def page(doc: dict) -> str:
    s, m = doc["summary"], doc.get("machine", {})
    rows = []
    for r in doc["rows"]:
        cls, st = _status(r)
        err = r.get("error_pct")
        l2 = r["quantity"].endswith("L2")
        loc = r.get("peak_location_error_mm")
        rows.append(
            f"<tr class={cls}><td class=l>{html.escape(r['benchmark'])}</td><td class=l>{html.escape(r['quantity'])}</td>"
            f"<td>{_fmt(r.get('tool_value'))}</td><td>{'-' if l2 else _fmt(r.get('reference_value'))}</td>"
            f"<td class=l>{html.escape(r.get('unit') or '')}</td>"
            f"<td>{'-' if err is None else (f'L2 {abs(err):.3f}' if l2 else f'{err:+.3f}')}</td><td>{_fmt(r.get('tolerance_pct'))}</td>"
            f"<td class=st>{html.escape(st)}</td><td>{'-' if loc is None else f'{loc:.3f}'}</td>"
            f"<td class=src>{html.escape(_source(r))}</td></tr>")
    kpi = "".join(f"<div class=kpi><b>{v}</b>{k}</div>" for k, v in [
        ("PASS (exact / published reference)", s["passed"]), ("FAIL", s["failed"]),
        ("SELF-REF (own converged solution)", s["self_ref"]), ("SELF-REF converged", s["self_ref_converged"]),
        ("wall time", f"{doc.get('wall_time_s', 0):.0f} s")])
    return f"""<!doctype html><html lang=en><meta charset=utf-8><title>pcb-em-sim full benchmark run</title>
<style>{CSS}</style><body>
<h1>pcb-em-sim: full benchmark profile (J6)</h1>
<p class=meta><a href='../index.html'>board import (J2)</a> &middot; <a href='index.html'>solver verification (J4)</a>
&middot; <a href='magnetic.html'>magnetic (J5)</a> &middot; <a href='README.md'>reference file formats and workflow</a>
&middot; data: <a href='benchmarks_full.json'>benchmarks_full.json</a>, <a href='benchmarks_full.txt'>.txt</a></p>
<div class=meta>pcb-em-sim {html.escape(str(doc.get('tool_version')))} &middot; profile {html.escape(str(doc.get('profile')))}
&middot; {html.escape(str(doc.get('created', ''))[:19])} UTC &middot; {html.escape(str(m.get('cpu')))}, {m.get('cores')} cores,
{m.get('ram_gb')} GB, {html.escape(str(m.get('os')))}, Python {html.escape(str(m.get('python')))} &middot; {doc.get('workers')} workers</div>
{kpi}
<p class=note>All V1-V8 cases at the full profile. <b>PASS/FAIL</b> rows compare with an exact or published
reference at the fixed tolerances (Z0/&epsilon;<sub>eff</sub> 3 %, DC R and IR drop 3 %, loop L 5 %, AC R 10 %, peak
E/H 10 %, map L2 10 %; * = the tool's own acceptance level for C/L matrix entries and NEXT/FEXT).
<b>SELF-REF</b> rows have no independent reference here: they are compared with the tool's own
Richardson-extrapolated solution and are <i>not</i> validated until COMSOL or Maxwell numbers are checked with
<code>pcb-em-sim verify</code>.</p>
<table><tr><th>benchmark</th><th>quantity</th><th>tool value</th><th>reference</th><th>unit</th><th>error %</th>
<th>tol %</th><th>status</th><th>peak loc. err mm</th><th>reference source</th></tr>
{''.join(rows)}</table>
<h2>Turning SELF-REF into PASS/FAIL</h2>
<pre>cd docs/verification/reference_scripts     # committed export of all 15 benchmarks
./run_all_comsol.sh                         # COMSOL via MPh (or: ./run_all_comsol.sh java)  -> refs_comsol/verify.html
python run_all_maxwell.py                   # Ansys Maxwell via PyAEDT                       -> refs_pyaedt/verify.html
# or by hand: pcb-em-sim verify --refs DIR --results docs/verification/benchmarks_full.json --html verify.html</pre>
<p class=note>What the verify page looks like (synthetic reference folder): <a href='example_verify.html'>example_verify.html</a>.</p>
<p class=note>The scripts have been checked here for syntax, against a stub of the COMSOL API and against fake
MPh / PyAEDT modules, and for every model number appearing in the code. They have not been run against a
licensed COMSOL or Maxwell installation.</p>
</body></html>
"""


def main() -> None:
    doc = json.loads((VER / "benchmarks_full.json").read_text())
    (VER / "full.html").write_text(page(doc), encoding="utf-8")
    print(f"wrote {VER / 'full.html'}")


if __name__ == "__main__":
    main()
