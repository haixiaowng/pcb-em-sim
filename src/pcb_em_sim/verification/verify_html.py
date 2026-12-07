"""``pcb-em-sim verify --html OUT``: the verify table as a styled page. Each row links to its reference file (and
shows the line); each compared map gets a figure (tool |F|, reference |F| on the tool grid, and the difference
|F_tool - F_ref| / max |F_ref|) written to ``<OUT stem>_figures/`` next to the page."""
from __future__ import annotations

import html
import math
import os
from pathlib import Path

import numpy as np

CSS = """body{font:14px/1.45 -apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;margin:24px 32px;
color:#1d2125;background:#fafafa} h1{font-size:22px;margin:0 0 4px} h2{font-size:18px;margin:26px 0 8px}
.meta{color:#5b636b;margin-bottom:14px} table{border-collapse:collapse;background:#fff;font-size:12.5px;
font-variant-numeric:tabular-nums} th,td{border:1px solid #d9dde1;padding:3px 7px;text-align:right;white-space:nowrap}
th{background:#eef1f4;text-align:center} td.l{text-align:left} td.src{text-align:left;white-space:normal;max-width:420px;
color:#454c53} tr.PASS td.st{background:#dff3e3;color:#11632a;font-weight:600} tr.FAIL td.st{background:#fbe0e0;
color:#9b1c1c;font-weight:600} .kpi{display:inline-block;background:#fff;border:1px solid #d0d7de;border-radius:6px;
padding:8px 14px;margin:0 10px 10px 0} .kpi b{font-size:20px;display:block} .kpi.bad b{color:#9b1c1c}
.kpi.good b{color:#11632a} ul{margin:4px 0 12px} li{margin:2px 0} .err{color:#9b1c1c} .note{color:#454c53;max-width:1100px}
figure{margin:8px 0 18px;background:#fff;border:1px solid #d0d7de;border-radius:6px;padding:8px;display:inline-block}
figcaption{color:#454c53;font-size:12.5px;max-width:1150px}"""


def _fmt(v) -> str:
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return "-"
    a = abs(v)
    return f"{v:.6g}" if a == 0 or 1e-3 <= a < 1e5 else f"{v:.5e}"


def _link(path: str | None, label: str, page: Path) -> str:
    if not path:
        return html.escape(label)
    try:
        href = os.path.relpath(Path(path).resolve(), page.parent.resolve())
    except ValueError:                                   # other drive (Windows)
        href = Path(path).resolve().as_uri()
    return f"<a href='{html.escape(Path(href).as_posix())}'>{html.escape(label)}</a>"


def map_figure(arr: dict, title: str, png: Path) -> Path:
    """Three panels on the tool grid: |F| tool, |F| reference, |F_tool - F_ref| / max |F_ref| (%)."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    ok = arr["ok"]
    P = arr["points"][ok] * 1e3
    tv, rv = arr["tool"][ok], arr["ref"][ok]
    mt, mr = np.linalg.norm(tv, axis=1), np.linalg.norm(rv, axis=1)
    scale = float(mr.max()) or 1.0
    d = 100 * np.linalg.norm(tv - rv, axis=1) / scale
    unit, fld = arr.get("unit") or "", arr.get("field") or "F"
    fig, axs = plt.subplots(1, 3, figsize=(15, 4.4), constrained_layout=True)
    vmax = float(max(mt.max(), mr.max()))
    panels = [(mt, f"|{fld}| tool ({unit})", "viridis", 0, vmax), (mr, f"|{fld}| reference ({unit})", "viridis", 0, vmax),
              (d, f"|{fld}_tool - {fld}_ref| / max|{fld}_ref| (%)", "magma", 0, max(float(d.max()), 1e-12))]
    for ax, (v, lab, cmap, lo, hi) in zip(axs, panels):
        t = ax.tricontourf(P[:, 0], P[:, 1], v, levels=np.linspace(lo, hi, 41), cmap=cmap, extend="max")
        fig.colorbar(t, ax=ax, shrink=0.9).set_label(lab)
        ax.set_aspect("equal")
        ax.set_xlabel("x (mm)")
        ax.set_ylabel("y (mm)")
        ax.set_title(lab, fontsize=10)
    it, ir = int(np.argmax(mt)), int(np.argmax(mr))
    axs[0].plot(*P[it, :2], "r+", ms=12, mew=2, label="tool peak")
    axs[1].plot(*P[ir, :2], "wx", ms=10, mew=2, label="reference peak")
    for ax in axs[:2]:
        ax.legend(loc="lower right", fontsize=8)
    l2 = float(np.sqrt(((tv - rv) ** 2).sum() / max((rv ** 2).sum(), 1e-300)))
    fig.suptitle(f"{title}: rel. L2 {100 * l2:.3g} %, max difference {d.max():.3g} % of max|{fld}_ref|", fontsize=11)
    png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(png, dpi=110)
    plt.close(fig)
    return png


def write_html(doc: dict, out: Path, refs_dir: Path | None = None) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    s = doc["summary"]
    rows = []
    for r in doc["rows"]:
        st = r["status"] + (" (was SELF-REF)" if r.get("tool_status") == "SELF-REF" else "")
        err = r.get("error_pct")
        loc = r.get("peak_location_error_mm")
        loc_s = "-" if loc is None else f"{loc:.3f} (tol {r.get('location_tolerance_mm') or 0:.3g})"
        rows.append(
            f"<tr class={r['status']}><td class=l>{html.escape(r['benchmark'])}</td>"
            f"<td class=l>{html.escape(r.get('label') or r['quantity'])}</td><td>{_fmt(r.get('tool_value'))}</td>"
            f"<td>{'-' if r['quantity'].endswith('L2') else _fmt(r.get('reference_value'))}</td><td class=l>{html.escape(str(r.get('unit') or '-'))}</td>"
            f"<td>{'-' if err is None or not math.isfinite(err) else (f'L2 {abs(err):.3f}' if r['quantity'].endswith('L2') else f'{err:+.3f}')}</td>"
            f"<td>{r['tolerance_pct']:g}</td><td class=st>{html.escape(st)}</td><td>{loc_s}</td>"
            f"<td class=src>{html.escape(r.get('reference_source') or '')}<br>"
            f"{_link(r.get('reference_path'), r.get('reference_file') or '', out)}</td></tr>")
    kpis = [("passed", s["passed"], "good"), ("failed", s["failed"], "bad" if s["failed"] else "good"),
            ("former SELF-REF now checked", s["self_ref_now_checked"], ""),
            ("malformed files", s["file_errors"], "bad" if s["file_errors"] else ""),
            ("tool rows without reference", s["tool_rows_without_reference"], "")]
    kpi = "".join(f"<div class='kpi {c}'><b>{v}</b>{k}</div>" for k, v, c in kpis)
    figs = []
    fdir = out.parent / f"{out.stem}_figures"
    for (bid, q), arr in (doc.get("_map_arrays") or {}).items():
        row = next((r for r in doc["rows"] if r["benchmark"] == bid and r["quantity"] == q), None)
        try:
            png = map_figure(arr, f"{bid} {arr.get('field')} map", fdir / f"{bid}_{arr.get('field')}_diff.png")
        except Exception as e:                           # a figure must never break the verify page
            figs.append(f"<p class=err>{html.escape(bid)} map figure failed: {html.escape(str(e))}</p>")
            continue
        c = (row or {}).get("map") or {}
        figs.append(
            f"<figure><img src='{html.escape(os.path.relpath(png, out.parent))}' style='width:1150px;max-width:100%'>"
            f"<figcaption>{html.escape(bid)}: {c.get('n_used', '?')} of {c.get('n_total', '?')} tool grid points "
            f"compared ({html.escape(str(c.get('exclusion', '')))}; {c.get('n_outside_ref', 0)} outside the "
            f"reference); {html.escape(str(c.get('interpolation', '')))}"
            f"{'; magnitude only' if c.get('magnitude_only') else ''}. Reference: "
            f"{_link((row or {}).get('reference_path'), (row or {}).get('reference_file') or '', out)}"
            "</figcaption></figure>")
    lists = []
    if doc.get("nothing_compared_reason"):
        lists.append(f"<p class=err><b>error:</b> {html.escape(doc['nothing_compared_reason'])}</p>")
    if doc["errors"]:
        lists.append("<h2>Reference file errors (each counts as a failure)</h2><ul>"
                     + "".join(f"<li class=err>{html.escape(e)}</li>" for e in doc["errors"]) + "</ul>")
    notes = [html.escape(n) for n in doc.get("notes", [])]
    notes += [html.escape(f"reference {u['benchmark']} {u['quantity']} ({Path(u['file']).name}"
                          + (f":{u['line']}" if u.get("line") else "") + f") not compared: {u['reason']}")
              for u in doc.get("unmatched", [])]
    notes += [html.escape(f"ignored {f['file']}: {f['reason']}") for f in doc.get("ignored_files", [])]
    if notes:
        lists.append("<h2>Notes</h2><ul>" + "".join(f"<li>{n}</li>" for n in notes) + "</ul>")
    nc = doc.get("not_compared") or []
    if nc:
        lists.append("<h2>Tool rows of these benchmarks without a reference value</h2><p class=note>"
                     + ", ".join(html.escape(f"{x['benchmark']} {x['quantity']}") for x in nc) + "</p>")
    verdict = ("nothing compared" if s.get("nothing_compared") else
               "all compared rows pass" if not s["failed"] else f"{s['failed']} failure(s)")
    page = f"""<!doctype html><html lang=en><meta charset=utf-8><title>pcb-em-sim verify: {html.escape(verdict)}</title>
<style>{CSS}</style><body>
<h1>pcb-em-sim verify: tool vs external reference</h1>
<div class=meta>tool results {_link(doc.get('results'), str(doc.get('results')), out)}
({html.escape(str(doc.get('benchmarks_profile')))} profile, pcb-em-sim {html.escape(str(doc.get('tool_version')))})
&middot; references {_link(str(refs_dir) if refs_dir else None, str(refs_dir or ''), out)}
&middot; {html.escape(str(doc.get('created', ''))[:19])} UTC</div>
{kpi}
<p class=note>error % = 100 (tool - reference) / reference (map rows: "L2 x" = the relative L2 difference of the maps in %); tolerances fixed (Z0/&epsilon;<sub>eff</sub> 3 %, DC R and IR
drop 3 %, loop L 5 %, AC R 10 %, peak E/H 10 %, map L2 10 %; C/L matrix entries 3 % and NEXT/FEXT 10 % are the
tool's own acceptance levels). A row the tool labels SELF-REF becomes PASS/FAIL here against the external
reference.</p>
<table><tr><th>benchmark</th><th>quantity</th><th>tool value</th><th>reference value</th><th>unit</th><th>error %</th>
<th>tol %</th><th>status</th><th>peak loc. err mm</th><th>reference source / file:line</th></tr>
{''.join(rows)}</table>
{''.join(lists)}
{'<h2>Field maps</h2>' + ''.join(figs) if figs else ''}
</body></html>
"""
    out.write_text(page, encoding="utf-8")
    return out
