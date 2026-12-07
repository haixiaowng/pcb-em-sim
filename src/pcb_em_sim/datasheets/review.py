"""Self-contained HTML review page of extracted datasheet values (``pcb-em-sim datasheets --html FILE``).

For every selected value the page shows the number, its confidence and status next to a rendered crop of the
PDF page with the matched text outlined (bbox) and the number itself highlighted (value_bbox), so a reviewer
can check each value against the datasheet without opening the PDF. Supporting, conflicting and other-variant
values, sections (with the layout-guideline excerpts), pin tables, board parts without a datasheet and the LLM
log follow. Rendering uses pdfplumber's page images (pypdfium2, BSD/Apache); the page is offline and has no
scripts.

:func:`render_crop` is the reusable piece for the UI ("show me where this value comes from").
"""
from __future__ import annotations

import base64
import html
import io
from datetime import datetime
from pathlib import Path

from .units import fmt_si
from .vocab import CANONICAL

LABELS = {
    "f_sw": "Switching frequency", "t_rise": "Rise time", "t_fall": "Fall time", "t_prop": "Propagation delay",
    "i_peak_source": "Peak source current", "i_peak_sink": "Peak sink current", "i_out_max": "Max. output current",
    "i_limit": "Current limit", "v_in_min": "Input voltage min", "v_in_max": "Input voltage max",
    "v_out": "Output voltage", "v_fb": "Feedback voltage", "v_supply_min": "Supply voltage min",
    "v_supply_max": "Supply voltage max",
}


def render_crop(pdf_path: str | Path, page: int, bbox, value_bbox=None, margin_y: float = 26.0,
                resolution: int = 144, full_width: bool = False, pdf=None) -> bytes:
    """PNG of the page region around ``bbox`` (PDF points, top-left origin) with the match outlined.

    The crop spans the matched row (bbox and value box) +- 18 pt horizontally, or the whole page width with
    ``full_width``.
    Pass an open pdfplumber ``pdf`` to avoid reopening the file for every crop.
    """
    import pdfplumber

    own = pdf is None
    pdf = pdf or pdfplumber.open(pdf_path)
    try:
        p = pdf.pages[page - 1]
        x0, top, x1, bottom = bbox
        if value_bbox:
            x0c, x1c = min(x0, value_bbox[0]), max(x1, value_bbox[2])
        else:
            x0c, x1c = x0, x1
        if x1c - x0c < 260:  # short matches (a bullet): keep some context, same scale as table rows
            mid = 0.5 * (x0c + x1c)
            x0c, x1c = mid - 130, mid + 130
        cx0 = 0.0 if full_width else max(0.0, x0c - 18)
        cx1 = float(p.width) if full_width else min(float(p.width), x1c + 18)
        crop = (cx0, max(0.0, top - margin_y), cx1, min(float(p.height), bottom + margin_y))
        img = p.crop(crop).to_image(resolution=resolution, antialias=True)
        pad = 1.5
        img.draw_rect((x0 - pad, top - pad, x1 + pad, bottom + pad), fill=(255, 196, 0, 40), stroke=(214, 120, 0, 255),
                      stroke_width=2)
        if value_bbox:
            a, b, c, d = value_bbox
            img.draw_rect((a - 1, b - 1, c + 1, d + 1), fill=(0, 114, 178, 60), stroke=(0, 90, 150, 255), stroke_width=2)
        buf = io.BytesIO()
        img.save(buf, format="PNG", quantize=False)
        return buf.getvalue()
    finally:
        if own:
            pdf.close()


_CSS = """
body{font:14px/1.45 -apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;margin:24px 32px;color:#1d2125;background:#fafafa}
h1{font-size:22px;margin:0 0 4px} h2{font-size:18px;margin:30px 0 6px;padding-top:6px;border-top:1px solid #d9dde1}
h3{font-size:15px;margin:18px 0 6px} .meta{color:#5b636b;margin-bottom:14px} .note{color:#5b636b;font-size:13px;max-width:1100px}
table{border-collapse:collapse;background:#fff;margin:6px 0 14px;font-variant-numeric:tabular-nums;font-size:12.5px}
th,td{border:1px solid #d9dde1;padding:4px 7px;vertical-align:top;text-align:left} th{background:#eef1f4}
td.num{text-align:right;white-space:nowrap;font-weight:600} td.crop{padding:2px;background:#fff}
td.crop img{display:block;max-width:640px;max-height:150px;width:auto;height:auto;border:0}
.chip{display:inline-block;padding:1px 7px;border-radius:9px;font-size:11.5px;font-weight:600;white-space:nowrap}
.accepted{background:#dcf3e3;color:#11632b}.needs_review{background:#fff1c7;color:#7a4b00}.confirmed{background:#dbe9ff;color:#173f8a}
.overridden{background:#e9ddff;color:#4b2a91}.alternative{background:#eef1f4;color:#47505a}
.bar{width:64px;height:7px;background:#e5e8eb;border-radius:4px;display:inline-block;vertical-align:middle;margin-right:5px}
.bar i{display:block;height:7px;border-radius:4px;background:#2f7d4f} .bar i.low{background:#c98a00}
.q{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11.5px;color:#30363d;max-width:420px}
.small{font-size:12px;color:#5b636b} details{margin:4px 0 10px} summary{cursor:pointer;color:#234;font-weight:600}
.cards{display:flex;flex-wrap:wrap;gap:10px;margin:8px 0} .card{background:#fff;border:1px solid #d9dde1;border-radius:6px;padding:8px 12px;min-width:150px}
.card b{display:block;font-size:20px} .warn{background:#fff8e6}
"""


def _e(s) -> str:
    return html.escape("" if s is None else str(s))


def _val(v: dict) -> str:
    try:
        return fmt_si(float(v["value"]), v["unit"])
    except (TypeError, ValueError):
        return _e(v.get("value"))


def _conf(c: float, thr: float) -> str:
    cls = "" if c >= thr else " class=low"
    return f'<span class=bar><i{cls} style="width:{max(2, int(round(64 * c)))}px"></i></span>{c:.2f}'


def write_review_html(doc: dict, path: str | Path, crops: bool = True) -> Path:
    """Write the review page for a ``pcbem.datasheet_values/1`` document."""
    import pdfplumber

    path = Path(path)
    thr = float(doc.get("threshold", 0.8))
    s = doc["summary"]
    out: list[str] = [f"<!doctype html><html lang=en><meta charset=utf-8><title>pcb-em-sim datasheet review</title>"
                      f"<style>{_CSS}</style><body>"]
    out.append("<h1>pcb-em-sim: datasheet values with page provenance</h1>")
    when = doc.get("created") or datetime.now().isoformat(timespec="seconds")
    board = doc.get("board")
    out.append(f"<div class=meta>pcb-em-sim {_e(doc.get('tool', {}).get('version'))} &middot; {_e(when)} &middot; "
               f"confidence threshold {thr:g}" + (f" &middot; board {_e(Path(board['path']).name)}" if board and board.get('path') else "")
               + "</div>")
    out.append("<div class=cards>" + "".join(
        f"<div class=card><b>{n}</b>{_e(t)}</div>" for n, t in (
            (s["files"], "datasheets"), (s["selected"], "parameters"), (s["accepted"], "accepted"),
            (s["needs_review"], "need review"), (s["confirmed"] + s["overridden"], "confirmed / overridden"),
            (s["values"], "values with provenance"), (s["pins"], "pin rows"))) + "</div>")
    out.append("<p class=note>Each crop is rendered from the PDF page cited: the orange box is the matched text "
               "(bbox), the blue box the number itself. Confidence: table 0.90, labelled line 0.80, free text 0.65, "
               "LLM citation 0.60, raised by agreement on other pages and lowered by conflicts (see notes). Values "
               f"below {thr:g} are listed in <code>datasheet_overrides.yaml</code> for confirmation.</p>")
    llm = doc.get("llm") or {}
    out.append(f"<p class=note>LLM layer: {'enabled, model ' + _e(llm.get('model')) if llm.get('enabled') else _e(llm.get('note') or 'off')}."
               "</p>")

    for f in doc["files"]:
        vals = [v for v in doc["values"] if v["file"] == f["file"]]
        sel = sorted([v for v in vals if v["role"] == "selected"],
                     key=lambda v: (v["part"], CANONICAL.index(v["parameter"])))
        refs = ", ".join(f"{b['ref']} ({b['value']})" for b in f.get("board_refs") or []) or "not on the board"
        out.append(f"<h2 id='{_e(f['file'])}'>{_e(f['file'])}: {_e(f['part'])}</h2>")
        out.append(f"<div class=small>{_e(f.get('title'))}<br>part from {_e(f.get('part_source'))}; board: {_e(refs)}; "
                   f"{f['pages']} pages, extracted in {f.get('extraction_s', 0):.1f} s; sha256 {_e(f['sha256'][:16])}&hellip;</div>")
        pdf = None
        if crops and f.get("path") and Path(f["path"]).exists():
            pdf = pdfplumber.open(f["path"])
        try:
            out.append("<table><tr><th>part</th><th>parameter</th><th>value</th><th>confidence</th><th>status</th>"
                       "<th>method</th><th>page</th><th>matched text / notes</th><th>where in the PDF</th></tr>")
            for v in sel:
                img = ""
                if pdf is not None and v.get("page") and v.get("bbox"):
                    try:
                        png = render_crop(f["path"], v["page"], v["bbox"], v.get("value_bbox"), pdf=pdf)
                        img = f"<img alt='p.{v['page']}' src='data:image/png;base64,{base64.b64encode(png).decode()}'>"
                    except Exception as e:  # noqa: BLE001 - a crop failure must not lose the table
                        img = f"<span class=small>crop failed: {_e(e)}</span>"
                orig = f"<div class=small>was {_val({'value': v['original_value'], 'unit': v['unit']})}</div>" \
                    if v.get("original_value") is not None else ""
                notes = "".join(f"<div class=small>&bull; {_e(n)}</div>" for n in v.get("notes") or [])
                cls = " class=warn" if v["status"] == "needs_review" else ""
                out.append(f"<tr{cls}><td>{_e(v['part'])}</td><td>{_e(LABELS.get(v['parameter'], v['parameter']))}"
                           f"<div class=small>{_e(v['parameter'])}</div></td><td class=num>{_val(v)}{orig}</td>"
                           f"<td>{_conf(v['confidence'], thr)}</td><td><span class='chip {v['status']}'>"
                           f"{_e(v['status'].replace('_', ' '))}</span></td><td>{_e(v['method'])}"
                           f"{'<div class=small>' + _e(v['column']) + ' column</div>' if v.get('column') else ''}</td>"
                           f"<td>{_e(v.get('page') or '-')}</td><td class=q>{_e(v['text'])}{notes}</td>"
                           f"<td class=crop>{img}</td></tr>")
            out.append("</table>")
        finally:
            if pdf is not None:
                pdf.close()
        others = [v for v in vals if v["role"] != "selected"]
        if others:
            out.append(f"<details><summary>{len(others)} further values (supporting, conflicting, other variants)</summary>"
                       "<table><tr><th>part</th><th>parameter</th><th>value</th><th>role</th><th>confidence</th>"
                       "<th>method</th><th>page</th><th>matched text</th></tr>")
            for v in sorted(others, key=lambda v: (v["part"], CANONICAL.index(v["parameter"]), v["role"], v["page"])):
                out.append(f"<tr><td>{_e(v['part'])}</td><td>{_e(v['parameter'])}</td><td class=num>{_val(v)}</td>"
                           f"<td>{_e(v['role'].replace('_', ' '))}</td><td>{v['confidence']:.2f}</td>"
                           f"<td>{_e(v['method'])}</td><td>{_e(v['page'])}</td><td class=q>{_e(v['text'])}</td></tr>")
            out.append("</table></details>")
        secs = [x for x in doc["sections"] if x["file"] == f["file"] and x["kind"] not in
                ("mechanical", "ordering", "revision_history")]
        if secs:
            out.append("<h3>Sections</h3><table><tr><th>kind</th><th>title</th><th>pages</th><th>excerpt</th></tr>")
            for x in secs:
                ex = x.get("excerpt") or ""
                ex = ex if x["kind"] in ("layout_guidelines", "layout_example", "power_supply_recommendations") else ""
                pages = f"{x['page']}" + (f"-{x['end_page']}" if x.get("end_page") and x["end_page"] != x["page"] else "")
                out.append(f"<tr><td>{_e(x['kind'])}</td><td>{_e(x['title'])}</td><td>{pages}</td>"
                           f"<td class=q>{_e(ex[:500])}{'&hellip;' if len(ex) > 500 else ''}</td></tr>")
            out.append("</table>")
        pins = [p for p in doc["pins"] if p["file"] == f["file"]]
        if pins:
            out.append(f"<h3>Pin functions ({len(pins)} rows)</h3><table><tr><th>pin</th><th>name</th><th>type</th>"
                       "<th>numbers per package</th><th>function</th><th>page</th></tr>")
            for p in pins:
                nums = ", ".join(f"{k}: {v}" for k, v in (p.get("numbers") or {}).items())
                out.append(f"<tr><td>{_e(p.get('pin') or '-')}</td><td><b>{_e(p['name'])}</b></td><td>{_e(p.get('type'))}</td>"
                           f"<td>{_e(nums)}</td><td class=q>{_e(p['function'])}</td><td>{p['page']}</td></tr>")
            out.append("</table>")

    if doc.get("board_pins"):
        out.append("<h2>Datasheet pins on the board</h2><p class=note>Pin numbers from the datasheet's pin table "
                   "(package column chosen from the footprint), nets from the board.</p><table><tr><th>ref</th>"
                   "<th>part</th><th>pin</th><th>name</th><th>net</th><th>package column</th><th>check</th></tr>")
        for p in doc["board_pins"]:
            cls = " class=warn" if p.get("check") else ""
            out.append(f"<tr{cls}><td>{_e(p['ref'])}</td><td>{_e(p['part'])}</td><td>{_e(p['pin'])}</td>"
                       f"<td><b>{_e(p['name'])}</b></td><td>{_e(p['net'])}</td><td>{_e(p['package_column'])}"
                       f"<div class=small>{_e(p['column_choice'])}</div></td><td>{_e(p.get('check') or '')}</td></tr>")
        out.append("</table>")
    if doc.get("assumptions"):
        out.append("<h2>Assumptions (datasheet)</h2><table><tr><th>what</th><th>value</th><th>reason</th></tr>")
        for a in doc["assumptions"]:
            v = "-" if a.get("value") is None else (fmt_si(a["value"], a["unit"]) if isinstance(a["value"], (int, float))
                                                    else _e(a["value"]))
            cls = " class=warn" if a.get("value") is not None else ""
            what = a["field"] if not a.get("ref") or str(a["field"]).startswith(str(a["ref"])) else f"{a['ref']} {a['field']}"
            out.append(f"<tr{cls}><td>{_e(what)}</td><td class=num>{v}</td><td>{_e(a['reason'])}</td></tr>")
        out.append("</table>")
    if llm.get("enabled"):
        out.append("<h2>LLM proposals</h2>")
        for L in llm.get("files", []):
            out.append(f"<h3>{_e(L['file'])}: {L['proposals']} proposals, {len(L['accepted'])} accepted, "
                       f"{len(L['dropped'])} dropped{(' - error: ' + _e(L['error'])) if L.get('error') else ''}</h3>")
            if L["dropped"]:
                out.append("<table><tr><th>parameter</th><th>value</th><th>reason dropped</th></tr>" + "".join(
                    f"<tr><td>{_e(d['parameter'])}</td><td>{_e(d['value'])} {_e(d['unit'])}</td><td>{_e(d['reason'])}</td></tr>"
                    for d in L["dropped"]) + "</table>")
    if doc.get("overrides", {}).get("applied"):
        out.append("<h2>Overrides applied</h2><ul>" + "".join(f"<li>{_e(x)}</li>" for x in doc["overrides"]["applied"])
                   + "</ul>")
    out.append("</body></html>")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out), encoding="utf-8")
    return path
