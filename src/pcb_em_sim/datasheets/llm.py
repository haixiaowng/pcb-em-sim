"""Optional Anthropic layer: Claude proposes values the patterns missed, each backed by a verified citation.

Used only when ``ANTHROPIC_API_KEY`` is set (or a client is passed in, as the unit tests do). The PDF is sent as
a document block with citations enabled; Claude answers one line per proposal::

    PROPOSAL | <parameter> | <part> | <number> | <unit>

and cites the datasheet text that states the number. A proposal is **accepted** only if

1. one of its citations is a ``page_location`` whose ``cited_text`` matches pdfplumber's text of that page
   (whitespace normalised: runs of whitespace collapsed, and compared with all whitespace removed because
   pdfplumber and the API extract spacing differently), and
2. the proposed number appears in the cited text (same SI value), so the LLM never contributes a number of
   its own, and
3. the cited text can be located in the page's words, which gives the bbox.

Accepted values get ``method: llm_cited``, confidence 0.60 and always ``status: needs_review``. Everything
else is dropped and logged with the reason. The LLM never produces a number that is not printed in the PDF.
"""
from __future__ import annotations

import base64
import os
import re
from typing import Any

from .candidates import BASE_CONFIDENCE, Candidate
from .layout import PageLayout, union_bbox
from .parts import part_token
from .units import QUANTITY_RE, num_float, parse_unit, same_value
from .vocab import CANONICAL

#: Latest Claude model at build time; override with PCBEM_LLM_MODEL.
DEFAULT_MODEL = "claude-opus-5-5"
MAX_TOKENS = 4096
_PROPOSAL = re.compile(r"PROPOSAL\s*\|\s*([a-z_]+)\s*\|\s*([^|]*?)\s*\|\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*\|"
                       r"\s*([A-Za-zµμ]+)")

PARAM_HELP = {
    "f_sw": "switching frequency", "t_rise": "output/switch-node rise time", "t_fall": "output/switch-node fall time",
    "t_prop": "propagation delay", "i_peak_source": "peak source (pull-up) output current",
    "i_peak_sink": "peak sink (pull-down) output current", "i_out_max": "maximum continuous output current",
    "i_limit": "peak (high-side) switch current limit", "v_in_min": "minimum operating input voltage",
    "v_in_max": "maximum operating input voltage", "v_out": "fixed output voltage (fixed-output parts only)",
    "v_fb": "feedback / reference voltage", "v_supply_min": "minimum supply (VDD/VCC) voltage",
    "v_supply_max": "maximum supply (VDD/VCC) voltage",
}


def llm_enabled() -> bool:
    """True when the optional layer may run (``ANTHROPIC_API_KEY`` set)."""
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def model_name() -> str:
    return os.environ.get("PCBEM_LLM_MODEL") or DEFAULT_MODEL


def normalise_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _compact(s: str) -> str:
    return re.sub(r"\s+", "", s)


def citation_matches(cited: str, page_text: str) -> bool:
    """Whitespace-normalised containment of the cited text in pdfplumber's page text.

    ``page_text`` may hold several reading orders of the same page separated by form feeds (line order and
    column order); the citation must lie inside one of them, never across the separator."""
    c = normalise_ws(cited)
    if not c:
        return False
    cc = _compact(c)
    for part in page_text.split("\f"):
        if c in normalise_ws(part) or (len(cc) >= 4 and cc in _compact(part)):
            return True
    return False


def locate(cited: str, page: PageLayout):
    """Bbox of the run of page words whose text contains the cited text (whitespace ignored).

    Tries the page's text-line order first, then column-block order (two-column first pages)."""
    target = _compact(cited)
    if not target:
        return None
    orders = [[w for r in page.rows for w in r.words], [w for b in page.blocks for w in b.words]]
    for words in orders:
        joined, starts = "", []
        for w in words:
            starts.append(len(joined))
            joined += _compact(w.text)
        i = joined.find(target)
        if i < 0:
            continue
        j = i + len(target)
        sel = [w for w, s in zip(words, starts) if s < j and s + len(_compact(w.text)) > i]
        if sel:
            return union_bbox(w.bbox for w in sel)
    return None


def _number_in_text(value: float, unit: str, text: str) -> bool:
    """True when the cited text prints ``value`` in ``unit``'s dimension.

    A quantity with a unit must agree in SI value and dimension. A bare number (a table cell such as
    "595 700 805 kHz") counts only when the proposed unit itself is printed in the citation and no quantity of
    another dimension is: "700" with "MHz" in a kHz row, or "4.5" from a voltage row, is rejected."""
    pu = parse_unit(unit)
    if pu is None:
        return False
    spans = []
    other_dim = False
    for m in QUANTITY_RE.finditer(text):
        spans.append((m.start(), m.end()))
        conv = parse_unit(m.group("unit"))
        try:
            num = num_float(m.group("num"))
        except ValueError:
            continue
        if conv and conv[1] == pu[1] and same_value(num * conv[0], value * pu[0], 1e-6):
            return True
        if conv and (conv[1] != pu[1] or conv[0] != pu[0]):
            other_dim = True
    if other_dim or not re.search(r"(?<![A-Za-zµμ])" + re.escape(unit) + r"(?![A-Za-z])", text):
        return False
    for m in re.finditer(r"(?<![\w.,])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![\w.])", text):
        if any(a <= m.start() < b for a, b in spans):
            continue
        if same_value(num_float(m.group(0)), value, 1e-9):
            return True
    return False


def build_request(pdf_bytes: bytes, file_name: str, part: str, found: list[str], model: str) -> dict:
    """Keyword arguments for ``client.messages.create`` (official anthropic SDK, PDF + citations)."""
    missing = [p for p in CANONICAL if p not in found]
    plist = "\n".join(f"- {p}: {PARAM_HELP[p]}" for p in missing)
    prompt = (
        f"This is the datasheet of {part}. The following parameters were NOT found by a rule-based extractor:\n"
        f"{plist}\n\n"
        "For each of them that the datasheet states explicitly as a number, write exactly one line\n"
        "PROPOSAL | <parameter> | <part or variant the value applies to> | <number as printed> | <unit as printed>\n"
        "and cite the exact sentence or table row of the datasheet that prints this number. Copy numbers exactly "
        "as printed; never compute, convert, estimate or infer a value. Skip parameters the datasheet does not "
        "state. If there is nothing to propose, answer NONE.")
    return {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "messages": [{"role": "user", "content": [
            {"type": "document", "title": file_name, "citations": {"enabled": True},
             "source": {"type": "base64", "media_type": "application/pdf",
                        "data": base64.standard_b64encode(pdf_bytes).decode("ascii")}},
            {"type": "text", "text": prompt},
        ]}],
    }


def _get(o: Any, k: str, default=None):
    return o.get(k, default) if isinstance(o, dict) else getattr(o, k, default)


def parse_response(resp: Any) -> list[dict]:
    """Proposal lines with the citations attached to the text blocks that make up each line."""
    lines: list[dict] = [{"text": "", "citations": []}]
    for block in _get(resp, "content", []) or []:
        if _get(block, "type") != "text":
            continue
        text = _get(block, "text", "") or ""
        cits = list(_get(block, "citations", None) or [])
        pieces = text.split("\n")
        targets: list[int] = []
        for k, piece in enumerate(pieces):
            if k > 0:
                lines.append({"text": "", "citations": []})
            lines[-1]["text"] += piece
            if piece.strip():
                targets.append(len(lines) - 1)
        # a block spanning several lines cites all of them; each proposal must still find its own number (in its
        # own unit) in the cited text, so one line's citation cannot vouch for another line's number
        for t in targets or [len(lines) - 1]:
            lines[t]["citations"].extend(cits)
    out = []
    for i, L in enumerate(lines):
        m = _PROPOSAL.search(L["text"])
        if not m:
            continue
        cits = L["citations"]
        # citations of a proposal often arrive in the block right after the line
        if not cits and i + 1 < len(lines) and not _PROPOSAL.search(lines[i + 1]["text"]):
            cits = lines[i + 1]["citations"]
        out.append({"parameter": m.group(1), "part": m.group(2).strip(), "number": float(m.group(3)),
                    "unit": m.group(4), "line": L["text"].strip(), "citations": cits})
    return out


def propose(res, found: list[str], client=None, model: str | None = None) -> tuple[list[Candidate], dict]:
    """Ask Claude for missed values of one datasheet and verify them. Returns (candidates, log)."""
    model = model or model_name()
    log: dict = {"file": res.name, "model": model, "proposals": 0, "accepted": [], "dropped": [], "error": None}
    if client is None:
        try:
            import anthropic
        except ImportError as e:  # pragma: no cover - optional dependency
            log["error"] = f"anthropic SDK not installed ({e})"
            return [], log
        client = anthropic.Anthropic()
    req = build_request(res.path.read_bytes(), res.name, res.info.primary, found, model)
    try:
        resp = client.messages.create(**req)
    except Exception as e:  # noqa: BLE001 - network / API errors must not stop the offline result
        log["error"] = f"{type(e).__name__}: {e}"
        return [], log
    props = parse_response(resp)
    log["proposals"] = len(props)
    out: list[Candidate] = []
    for p in props:
        rec = {"parameter": p["parameter"], "part": p["part"], "value": p["number"], "unit": p["unit"], "line": p["line"]}
        pu = parse_unit(p["unit"])
        if p["parameter"] not in CANONICAL:
            log["dropped"].append({**rec, "reason": "unknown parameter"})
            continue
        if p["parameter"] in found:
            log["dropped"].append({**rec, "reason": "already found by the patterns"})
            continue
        if pu is None:
            log["dropped"].append({**rec, "reason": f"unit {p['unit']!r} not understood"})
            continue
        if not p["citations"]:
            log["dropped"].append({**rec, "reason": "no citation"})
            continue
        accepted = None
        why = "no page citation"
        for c in p["citations"]:
            if _get(c, "type") != "page_location":
                why = f"citation type {_get(c, 'type')!r} has no page"
                continue
            cited = _get(c, "cited_text", "") or ""
            start = int(_get(c, "start_page_number", 0) or 0)
            end = int(_get(c, "end_page_number", start + 1) or start + 1)
            pages = [pg for pg in range(start, max(end, start + 1)) if pg in res.page_text]
            match = next((pg for pg in pages if citation_matches(cited, res.page_text[pg])), None)
            if match is None:
                why = f"cited text does not match pdfplumber's text of page(s) {pages or [start]}"
                continue
            if not _number_in_text(p["number"], p["unit"], cited):
                why = "the proposed number is not in the cited text"
                continue
            bbox = locate(cited, res.layouts[match]) if match in res.layouts else None
            if bbox is None:
                why = f"cited text not located in the words of page {match}"
                continue
            accepted = (match, cited, bbox)
            break
        if accepted is None:
            log["dropped"].append({**rec, "reason": why,
                                   "cited_text": [normalise_ws(_get(c, "cited_text", "") or "")[:200] for c in p["citations"]]})
            continue
        page, cited, bbox = accepted
        tag = part_token(p["part"].replace(" ", "")) if p["part"] else ""
        tags = (tag,) if tag and tag in res.info.names and tag != res.info.generic else ()
        dim = pu[1]
        out.append(Candidate(p["parameter"], p["number"] * pu[0], dim, page, bbox, normalise_ws(cited), "llm_cited",
                             BASE_CONFIDENCE["llm_cited"], tags=tags, section=None,
                             notes=[f"proposed by {model}; citation verified against pdfplumber text of page {page}"]))
        log["accepted"].append({**rec, "page": page})
    return out, log
