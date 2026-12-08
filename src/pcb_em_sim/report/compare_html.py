"""Self-contained static diff report ``compare.html`` for ``pcb-em-sim compare`` (pcbem.compare/1).

Sections: the two runs and what changed in their inputs, a headline summary, the findings diff (resolved / new /
changed / unchanged), the result deltas per quantity, and per layer the field maps of run A and run B on one shared
colour scale next to their signed difference (diverging colour map) and relative difference. Every number comes from
``compare.json`` (which only holds values from the two runs' results.json files and arithmetic on them).
"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
from typing import Any

from .html import _CSS, _Overlay, _img, _map_display, _sev_badge, _table, _td, _tdh, e, fmt_num, fmt_value

_EXTRA_CSS = """
.cmp-status{display:inline-block;padding:0 6px;border-radius:3px;font-size:11px;font-weight:600;line-height:17px;
 color:#fff;white-space:nowrap}
.cs-removed{background:#2e7d32}.cs-added{background:#b42318}.cs-changed{background:#1f5f99}.cs-unchanged{background:#8a9199}
.dbar{display:inline-block;height:8px;border-radius:2px;vertical-align:middle;margin-left:6px}
.dbar.better{background:#2e7d32}.dbar.worse{background:#b42318}.dbar.neutral{background:#7a8691}
.runs td,.runs th{white-space:nowrap}
figure.cmp{margin:0 0 14px;border:1px solid var(--bd);border-radius:4px;padding:6px;break-inside:avoid}
figure.cmp img{max-width:100%;height:auto;display:block;margin:0 auto}
.headline li{margin:2px 0}
"""


def _status(s: str) -> str:
    lab = {"removed": "resolved", "added": "new"}.get(s, s)
    return f'<span class="cmp-status cs-{e(s)}">{e(lab)}</span>'


def _pct(d: Any, better: Any = None, bar: bool = True) -> str:
    if d is None:
        return "–"
    cls = "better" if better is True else "worse" if better is False else ""
    txt = f'<span class="{cls}">{"+" if d >= 0 else ""}{fmt_num(d, 3)} %</span>'
    if bar:
        w = min(80.0, abs(d) * 0.8)
        txt += f'<span class="dbar {cls or "neutral"}" style="width:{w:.1f}px"></span>'
    return txt


def _loc(loc: dict | None) -> str:
    if not loc or loc.get("x_m") is None:
        return "–"
    s = f"({loc['x_m'] * 1e3:.2f}, {loc['y_m'] * 1e3:.2f}) mm"
    return s + (f" {loc['layer']}" if loc.get("layer") else "")


def _val(v: Any, u: Any) -> str:
    return fmt_value(v, u) if v is not None else "–"


# ---------------------------------------------------------------------------------------------------------
def _runs(doc: dict) -> str:
    rows = []
    for k in ("run_a", "run_b"):
        r = doc[k]
        rows.append([_tdh(f"<b>{'A' if k == 'run_a' else 'B'}</b>"), _td(r.get("run_id")), _td(r.get("board")),
                     _td(r.get("created")), _td(r.get("profile")), _td(", ".join(r.get("analyses") or [])),
                     _td(r.get("stackup") or "board file"), _td(r.get("n_findings"), "num"),
                     _td(None if r.get("wall_time_s") is None else f"{r['wall_time_s']:.1f} s", "num"),
                     _td(r.get("tool_version"))])
    t = _table(["", "run", "board", "created", "profile", "analyses", "stackup", "findings", "run time", "tool"],
               rows, num=(7, 8), cls="runs")
    notes = "".join(f'<p class="note">{e(n)}</p>' for n in doc.get("notes") or [])
    return f'<section id="runs"><h2>Runs</h2>{t}{notes}</section>'


def _inputs(doc: dict) -> str:
    rows = []
    for d in doc.get("input_diffs") or []:
        u = d.get("unit") or ""
        a = _val(d.get("a"), u) if isinstance(d.get("a"), (int, float)) and not isinstance(d.get("a"), bool) else str(d.get("a"))
        b = _val(d.get("b"), u) if isinstance(d.get("b"), (int, float)) and not isinstance(d.get("b"), bool) else str(d.get("b"))
        src = ""
        if d.get("source_a") or d.get("source_b"):
            src = f"{d.get('source_a')} → {d.get('source_b')}"
        rows.append([_td(d.get("category")), _td(d.get("field")), _td(a), _td(b), _td(src or d.get("note"))])
    if not rows:
        return ('<section id="inputs"><h2>What changed in the inputs</h2><p class="muted">No difference in the board '
                'file, settings, stackup, thresholds or defaults: the deltas below are numerical only.</p></section>')
    return (f'<section id="inputs"><h2>What changed in the inputs</h2>'
            + _table(["category", "field", "run A", "run B", "source"], rows) + "</section>")


def _summary(doc: dict) -> str:
    s = doc["summary"]
    f = s["findings"]
    tiles = "".join(f'<div class="tile">{_status(k)}<b>{f[k]}</b></div>' for k in ("removed", "added", "changed", "unchanged"))
    hl = "".join(f"<li>{e(x)}</li>" for x in s.get("headline") or [])
    return (f'<section id="summary"><h2>Summary</h2><div class="tiles">{tiles}'
            f'<div class="tile">findings <b>{s["n_findings_a"]} → {s["n_findings_b"]}</b></div>'
            f'<div class="tile">result deltas <b>{s["n_result_diffs"]}</b></div>'
            f'<div class="tile">map differences <b>{s["n_map_diffs"]}</b></div></div><ul class="headline">{hl}</ul>'
            "</section>")


def _findings(doc: dict) -> str:
    fd = doc["findings_diff"]
    rows = []
    for st in ("removed", "added", "changed", "unchanged"):
        for f in fd.get(st) or []:
            a, b = f.get("a") or {}, f.get("b") or {}
            sev = (_sev_badge(a["severity"]) if a else "–") + " → " + (_sev_badge(b["severity"]) if b else "–")
            va = a.get("value") if a else (f.get("a_result") or {}).get("value")
            vb = b.get("value") if b else (f.get("b_result") or {}).get("value")
            u = f.get("unit")
            thr = (b or a).get("threshold") or {}
            title = e(str(f.get("title") or ""))
            extra = []
            if f.get("note"):
                extra.append(e(f["note"]))
            if f.get("changes"):
                extra.append("changed: " + e(", ".join(f["changes"])))
            if f.get("match"):
                extra.append("matched by " + e(" + ".join(f["match"]["by"])))
            rows.append([_tdh(_status(st)), _td(f.get("physics")), _td(", ".join(f.get("nets") or [])),
                         _td(_loc((b or a).get("location"))), _tdh(sev),
                         _td(_val(va, u) + ("" if a else " (below threshold)") if va is not None else "–", "num"),
                         _td(_val(vb, u) + ("" if b else " (below threshold)") if vb is not None else "–", "num"),
                         _tdh(_pct(f.get("delta_pct"), f.get("better")), "num"),
                         _td(_val(thr.get("value"), thr.get("unit")), "num"),
                         _tdh(f'{title}<br><span class="small">{" · ".join(extra)}</span>')])
    t = _table(["status", "physics", "nets", "location", "severity A → B", "A", "B", "Δ", "threshold", "finding"],
               rows, num=(5, 6, 7, 8)) if rows else '<p class="muted">Neither run has findings.</p>'
    return (f'<section id="findings"><h2>Findings diff</h2><p class="small">{e(doc["method"]["findings"])}. '
            f'“resolved” = in A, not in B; “new” = in B only.</p>{t}</section>')


def _results(doc: dict) -> str:
    def rows_of(ds):
        out = []
        for d in ds:
            pa, pb = d.get("provenance_a") or {}, d.get("provenance_b") or {}
            meth = pa.get("method") or ""
            if pb.get("method") and pb.get("method") != meth:
                meth += f" → {pb['method']}"
            out.append([_td(d.get("label")), _td(", ".join(d.get("nets") or [])), _td(_loc(d.get("location"))),
                        _td(_val(d.get("a"), d.get("unit")), "num"), _td(_val(d.get("b"), d.get("unit")), "num"),
                        _td(_val(d.get("delta"), d.get("unit")), "num"),
                        _tdh(_pct(d.get("delta_pct"), d.get("better")), "num"),
                        _tdh(f'<code>{e(d["id_a"])}</code>' + ("" if d["id_b"] == d["id_a"] else f' / <code>{e(d["id_b"])}</code>')),
                        _tdh(f'<span class="small">tier {e(str(d.get("tier_a")))} · {e(meth[:120])}</span>')])
        return out
    hdr = ["quantity", "nets", "location (A)", "A", "B", "B − A", "Δ %", "result id", "provenance"]
    base = [d for d in doc["result_diffs"] if d.get("scenario") is None]
    scen = [d for d in doc["result_diffs"] if d.get("scenario") is not None]
    html = _table(hdr, rows_of(base), num=(3, 4, 5, 6)) if base else '<p class="muted">No common results.</p>'
    if scen:
        html += (f"<details><summary>Re-simulated suggestion scenarios ({len(scen)})</summary>"
                 + _table(hdr, rows_of(scen), num=(3, 4, 5, 6)) + "</details>")
    for k, lab in (("results_only_a", "only in run A"), ("results_only_b", "only in run B")):
        rs = doc.get(k) or []
        if rs:
            html += (f"<details><summary>Results {lab} ({len(rs)})</summary>"
                     + _table(["id", "quantity", "value", "nets"],
                              [[_tdh(f"<code>{e(r['id'])}</code>"), _td(r.get("quantity")),
                                _td(_val(r.get("value"), r.get("unit")), "num"), _td(", ".join(r.get("nets") or []))]
                               for r in rs], num=(2,)) + "</details>")
    return (f'<section id="results"><h2>Result deltas</h2><p class="small">{e(doc["method"]["results"])}; green = '
            f'better (lower IR drop, current density, inductance, field, temperature), red = worse.</p>{html}</section>')


# ---------------------------------------------------------------------------------------------------------
def _render_quad(ma: dict, mb: dict, md: dict, mr: dict, ov: _Overlay, entry: dict) -> bytes:
    """One figure: A | B (shared colour scale) | B - A (diverging) | relative %."""
    import matplotlib
    matplotlib.use("Agg", force=False)
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.collections import LineCollection
    from matplotlib.colors import Normalize

    lab, scale, unit, cmap_name = _map_display(ma)

    def arr(m):
        nx, ny = int(m["nx"]), int(m["ny"])
        return np.array([[np.nan if v is None else float(v) for v in row] for row in m["values"]], float).reshape(ny, nx)

    def ext(m):
        x0, y0, dx, dy = (float(m[k]) * 1e3 for k in ("x0", "y0", "dx", "dy"))
        nx, ny = int(m["nx"]), int(m["ny"])
        return (x0 - dx / 2, x0 + (nx - 0.5) * dx, y0 + (ny - 0.5) * dy, y0 - dy / 2)

    va, vb, vd, vr = arr(ma) * scale, arr(mb) * scale, arr(md) * scale, arr(mr)
    hi = max(np.nanmax(va) if np.isfinite(va).any() else 0.0, np.nanmax(vb) if np.isfinite(vb).any() else 0.0) or 1.0
    lo = min(0.0, np.nanmin(va) if np.isfinite(va).any() else 0.0)
    dr = float(entry.get("range_abs") or 0.0) * scale
    if not dr and np.isfinite(vd).any():
        dr = float(np.nanmax(np.abs(vd)))
    dr = dr or 1.0
    rr = float(entry.get("rel_range_abs") or 0.0) or 1.0
    e0 = ext(ma)
    map_area = abs(e0[1] - e0[0]) * abs(e0[2] - e0[3])
    if ov.extent and map_area < 0.35 * abs((ov.extent[2] - ov.extent[0]) * (ov.extent[3] - ov.extent[1])):
        # a local map (e.g. the |H| window around one hot loop): zoom to it instead of drawing it small on the board
        pad = 0.08 * max(abs(e0[1] - e0[0]), abs(e0[2] - e0[3]))
        lim = (min(e0[0], e0[1]) - pad, max(e0[0], e0[1]) + pad, max(e0[2], e0[3]) + pad, min(e0[2], e0[3]) - pad)
    elif ov.extent:
        bx0, by0, bx1, by1 = ov.extent
        pad = 0.02 * max(bx1 - bx0, by1 - by0)
        lim = (min(bx0, e0[0]) - pad, max(bx1, e0[1]) + pad, max(by1, e0[2]) + pad, min(by0, e0[3]) - pad)
    else:
        lim = e0
    ar = abs(lim[2] - lim[3]) / max(abs(lim[1] - lim[0]), 1e-9)
    fig, axes = plt.subplots(1, 4, figsize=(15.5, max(3.3, 3.2 * ar + 1.0)), dpi=100)
    lay = ov.layer(ma.get("layer")) if ma.get("layer") else {"copper": [], "pads": []}
    panels = [(va, ext(ma), plt.get_cmap(cmap_name), Normalize(lo, hi), f"A · {lab} ({unit})"),
              (vb, ext(mb), plt.get_cmap(cmap_name), Normalize(lo, hi), f"B · {lab} ({unit})"),
              (vd, ext(md), plt.get_cmap("RdBu_r"), Normalize(-dr, dr), f"B − A ({unit})"),
              (vr, ext(mr), plt.get_cmap("RdBu_r"), Normalize(-rr, rr), "(B − A) / |A| (%)")]
    for ax, (v, ex, cm, norm, title) in zip(axes, panels):
        im = ax.imshow(v, extent=ex, origin="upper", cmap=cm.with_extremes(bad=(1, 1, 1, 0)), norm=norm,
                       interpolation="nearest", zorder=1)
        if lay["copper"]:
            ax.add_collection(LineCollection(lay["copper"], colors="#8d8d8d", linewidths=0.25, alpha=0.7, zorder=2))
        if lay["pads"]:
            ax.add_collection(LineCollection(lay["pads"], colors="#3a3a3a", linewidths=0.3, alpha=0.7, zorder=3))
        if ov.outline:
            ax.add_collection(LineCollection(ov.outline, colors="black", linewidths=0.9, zorder=4))
        ax.set_xlim(lim[0], lim[1])
        ax.set_ylim(lim[2], lim[3])
        ax.set_aspect("equal")
        ax.tick_params(labelsize=6.5)
        ax.set_title(title, fontsize=8.5)
        cb = fig.colorbar(im, ax=ax, fraction=0.046, pad=0.02, shrink=0.85, extend="both" if v is vd or v is vr else "neither")
        cb.ax.tick_params(labelsize=6.5)
    for pt, mk in ((entry.get("max_increase"), "^"), (entry.get("max_decrease"), "v")):
        if pt:
            axes[2].plot(pt["x_m"] * 1e3, pt["y_m"] * 1e3, marker=mk, ms=7, mfc="none", mec="black", mew=1.2, zorder=6)
    fig.suptitle(f"{ma.get('layer', '')} · {lab}", fontsize=10, x=0.01, ha="left")
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=100, bbox_inches="tight", pad_inches=0.04)
    plt.close(fig)
    return buf.getvalue()


def _maps(doc: dict, out: Path, run_a: Path, run_b: Path) -> str:
    try:
        res_a = json.loads((run_a / "results.json").read_text())
    except Exception:
        res_a = {}
    ov = _Overlay(run_a, None, res_a)
    figs = []
    for m in doc.get("map_diffs") or []:
        src = (json.loads((out / m["file"]).read_text()).get("source") or {})
        try:
            ma = json.loads((run_a / src["a"]["file"]).read_text())
            mb = json.loads((run_b / src["b"]["file"]).read_text())
            md = json.loads((out / m["file"]).read_text())
            mr = json.loads((out / m["rel_file"]).read_text())
            png = _render_quad(ma, mb, md, mr, ov, m)
        except Exception as ex:  # a broken map must not kill the report
            figs.append(f'<figure class="cmp"><figcaption><b>{e(m["id"])}</b>: could not be rendered '
                        f'({e(type(ex).__name__)}: {e(str(ex))[:200]})</figcaption></figure>')
            continue
        u = m.get("unit")
        cap = [f"<b>{e(m['id'])}</b> · {e(m.get('label') or '')} on {e(m.get('layer') or '')}",
               f"peak A {_val(m.get('a_peak'), u)} → B {_val(m.get('b_peak'), u)} ({_pct(m.get('peak_delta_pct'), None, False)})",
               f"relative L2 of B − A: {fmt_num(100 * m['l2_rel'], 3) + ' %' if m.get('l2_rel') is not None else '–'}",
               f"B − A from {_val(m.get('min'), u)} to {_val(m.get('max'), u)} (colour ±{_val(m.get('range_abs'), u)}, "
               f"extremes saturate)"]
        if m.get("max_increase"):
            p = m["max_increase"]
            cap.append(f"largest increase ▲ {_val(p['value'], u)} at ({p['x_m'] * 1e3:.2f}, {p['y_m'] * 1e3:.2f}) mm")
        if m.get("max_decrease"):
            p = m["max_decrease"]
            cap.append(f"largest decrease ▼ {_val(p['value'], u)} at ({p['x_m'] * 1e3:.2f}, {p['y_m'] * 1e3:.2f}) mm")
        if m.get("n_only_a") or m.get("n_only_b"):
            cap.append(f"cells with data only in A: {m['n_only_a']}, only in B: {m['n_only_b']} (copper added/removed)")
        cap.append("B resampled onto A's grid" if m.get("resampled") else "same grid in both runs")
        figs.append(f'<figure class="cmp" id="map-{e(m["id"])}">{_img(png, "lin", m["id"])}'
                    f'<figcaption>{" · ".join(cap)}</figcaption></figure>')
    skipped = doc.get("maps_not_compared") or []
    sk = ""
    if skipped:
        sk = ("<details><summary>Maps not compared (" + str(len(skipped)) + ")</summary><ul>"
              + "".join(f"<li><code>{e(s['id'])}</code> (run {e(s['run'].upper())}): {e(s['reason'])}</li>" for s in skipped)
              + "</ul></details>")
    body = "".join(figs) or '<p class="muted">No field maps in common.</p>'
    return (f'<section id="maps"><h2>Field-map differences</h2><p class="small">{e(doc["method"]["maps"])}. A and B '
            f'share one colour scale (viridis/cividis); differences use a diverging map (red = higher in B, blue = '
            f'lower).</p>{body}{sk}</section>')


def write_compare_html(out: str | Path, doc: dict, run_a: str | Path, run_b: str | Path) -> Path:
    """Write ``out/compare.html`` (atomically) from the compare document and the two run folders."""
    out, run_a, run_b = Path(out), Path(run_a), Path(run_b)
    a, b = doc["run_a"], doc["run_b"]
    nav_items = [("runs", "Runs"), ("inputs", "Inputs"), ("summary", "Summary"), ("findings", "Findings"),
                 ("results", "Results"), ("maps", "Maps"), ("method", "Method")]
    nav = (f"<nav><b>pcb-em-sim · compare</b>" + "".join(f'<a href="#{i}">{e(t)}</a>' for i, t in nav_items) + "</nav>")
    meth = "".join(f"<li><b>{e(k)}</b>: {e(v)}</li>" for k, v in doc["method"].items())
    sections = [_runs(doc), _inputs(doc), _summary(doc), _findings(doc), _results(doc), _maps(doc, out, run_a, run_b),
                f'<section id="method"><h2>Method</h2><ul>{meth}</ul></section>']
    text = ("<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<title>compare {e(str(a['run_id']))} → {e(str(b['run_id']))} · pcb-em-sim</title>"
            f"<style>{_CSS}{_EXTRA_CSS}</style></head><body>{nav}<main>"
            f"<h1>Run comparison: {e(str(a['run_id']))} → {e(str(b['run_id']))}</h1>"
            f'<p class="muted">{e(str(a.get("board") or ""))} · pcb-em-sim {e(str(doc.get("tool_version")))} · schema '
            f'{e(doc["schema"])} · created {e(str(doc.get("created")))}</p>' + "".join(sections)
            + f"<footer>Generated by pcb-em-sim {e(str(doc.get('tool_version')))} compare. Self-contained file: no "
              f"external resources. No physics is computed by the comparison.</footer></main></body></html>\n")
    p = out / "compare.html"
    tmp = out / f".compare.html.{os.getpid()}.tmp"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, p)
    return p
