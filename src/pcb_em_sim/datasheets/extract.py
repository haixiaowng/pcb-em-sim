"""Datasheet extraction pipeline (report "Datasheet extraction options", steps 1-3 and 5).

1. pdfplumber text, words with boxes and tables of every page (:mod:`.layout`);
2. unit-aware table and text patterns (:mod:`.tables`, :mod:`.text`), section headings, pin tables;
3. every value keeps file, 1-based page, bbox, matched text, method and confidence (:mod:`.candidates`);
4. (optional, :mod:`.llm`) cited proposals from Claude, verified against the page text;
5. values below the threshold get ``needs_review`` and go to ``datasheet_overrides.yaml`` (:mod:`.overrides`).

Selection: for the file's part (the board's variant when ``--board`` is given), all candidates that apply to
it are clustered by value (2 %); the best-supported cluster wins (sum of confidences), its best member is the
*selected* value (``accepted`` or ``needs_review``). Every other candidate stays in the output with status
``alternative`` and a ``role``: ``supporting`` (agrees), ``conflicting`` (disagrees) or ``other_variant``
(belongs to a variant that is not the selected part, e.g. LMR16006Y's 2.1 MHz when the board has LMR16006X).
"""
from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..errors import InputFileError
from .candidates import (AGREEMENT_BONUS, AGREEMENT_MAX, CONFLICT_PENALTY, Candidate)
from .layout import PageLayout, page_layout, round_bbox, split_segments
from .parts import PartInfo, choose_primary, identify
from .tables import pin_rows, table_candidates
from .text import block_candidates
from .units import same_value
from .vocab import CANONICAL, section_kind

SCHEMA = "pcbem.datasheet_values/1"
DEFAULT_THRESHOLD = 0.8
CONFLICT_REL = 0.10  # values closer than this are condition variants, not conflicts
CONFLICT_SUPPORT = 0.4  # a rival cluster with at least this share of the winner's support makes it ambiguous
_DOT_LEADER = re.compile(r"\.{4,}|(\.\s){4,}")
_NUMBERED = re.compile(r"^(\d+(\.\d+){0,4}\.?|Table\s+\d+[\-.]?\d*\.?)\s+[A-Z]")


@dataclass
class Section:
    kind: str | None
    title: str
    page: int
    top: float
    bbox: tuple
    excerpt: str = ""
    end_page: int = 0
    parent_kind: str | None = None  # kind inherited from the enclosing numbered section ("9.2.2" under "9")


def _inherit_kinds(sections: list["Section"]) -> None:
    """Unrecognised numbered sub-headings inherit their parent's kind (9.2.2 Detailed Design under 9 Application)."""
    known: dict[str, str] = {}
    for s in sections:
        m = re.match(r"^(\d+(?:\.\d+)*)", s.title)
        if not m:
            continue
        num = m.group(1)
        if s.kind:
            known[num] = s.kind
            continue
        parts = num.split(".")
        for k in range(len(parts) - 1, 0, -1):
            pk = ".".join(parts[:k])
            if pk in known:
                s.parent_kind = known[pk]
                break


@dataclass
class FileResult:
    """Everything extracted from one PDF."""

    path: Path
    sha256: str
    pages: int
    title: str
    info: PartInfo
    candidates: list[Candidate]
    sections: list[Section]
    pins: list[dict]
    page_text: dict[int, str] = field(default_factory=dict)  # line order + "\f" + column order, per page
    layouts: dict[int, PageLayout] = field(default_factory=dict)
    seconds: float = 0.0
    cached: bool = False

    @property
    def name(self) -> str:
        return self.path.name


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _headings(page: PageLayout) -> list[Section]:
    out = []
    lines = [r for r in page.rows if r.kind == "line"]
    for k, r in enumerate(lines):
        nxt = lines[k + 1].text if k + 1 < len(lines) else ""
        if _DOT_LEADER.search(nxt) and _DOT_LEADER.search(r.text) is None and len(r.text) < 60:
            continue  # wrapped table-of-contents entry ("12 Mechanical, Packaging, and Orderable" / "Information....18")
        for seg in split_segments(r.words, gap_em=2.5):
            text = " ".join(w.text for w in seg).strip()
            if not text or len(text) > 100 or len(seg) > 14 or _DOT_LEADER.search(text):
                continue
            size = max(w.size for w in seg)
            strong = all(w.bold for w in seg) or size >= 1.15 * page.body_size
            if not strong:
                continue
            if re.match(r"^(Figure|Fig\.)\s", text):
                continue  # figure captions are not sections
            numbered = bool(_NUMBERED.match(text))
            kind = section_kind(text)
            if not (numbered or kind):
                continue
            if not numbered and kind == "application_information":
                continue  # "Typical Application" figure titles on page 1 do not open the example-design section
            if not numbered and len(seg) > 8:
                continue
            bbox = (min(w.x0 for w in seg), min(w.top for w in seg), max(w.x1 for w in seg),
                    max(w.bottom for w in seg))
            out.append(Section(kind, text, page.number, bbox[1], bbox))
    return out


def extract_file(path: str | Path, board_values: list[tuple[str, str]] | None = None,
                 keep_layouts: bool = False) -> FileResult:
    """Run the deterministic extractor on one PDF."""
    import pdfplumber

    path = Path(path)
    t0 = time.perf_counter()
    try:
        pdf = pdfplumber.open(path)
    except Exception as e:  # noqa: BLE001 - pdfminer raises many types for bad files
        raise InputFileError(path, f"cannot open as PDF ({type(e).__name__}: {e})",
                             "check that the file is a text PDF datasheet, not an image or a web page") from e
    layouts: list[PageLayout] = []
    with pdf:
        title = str((pdf.metadata or {}).get("Title") or "").replace("\t", " ")
        for i, p in enumerate(pdf.pages):
            try:
                layouts.append(page_layout(p, i + 1))
            finally:
                if hasattr(p, "close"):
                    p.close()
    if not any(L.words for L in layouts):
        raise InputFileError(path, "no text found in the PDF (scanned image?)",
                             "OCR is not part of the core; use a text PDF from the manufacturer's site")
    texts = [L.text for L in layouts]
    heads = [" ".join(w.text for w in L.words if w.top < 0.09 * L.height) for L in layouts]
    info = identify(title, path.stem, texts, heads)
    choose_primary(info, path.stem, board_values)

    # sections: headings in page order; a row belongs to the last heading above it
    sections: list[Section] = []
    for L in layouts:
        sections.extend(_headings(L))
    _inherit_kinds(sections)
    marks = [((s.page, s.top), s.kind or s.parent_kind) for s in sections]

    def section_at(page: int, top: float) -> str | None:
        cur = None
        for (pg, tp), kind in marks:
            if (pg, tp) <= (page, top + 0.5):
                cur = kind
            else:
                break
        return cur

    names = set(info.names)
    cands: list[Candidate] = []
    pins: list[dict] = []
    for L in layouts:
        tc, consumed = table_candidates(L, section_at, names)
        cands.extend(tc)
        for b in L.blocks:
            if any(id(r) in consumed for r in L.rows if r.kind == "line" and b.words and b.words[0] in r.words):
                continue
            cands.extend(block_candidates(L, b, section_at(L.number, b.words[0].top), info.generic, names))
        pins.extend(pin_rows(L, section_at, info.primary, path.name))
    for k, c in enumerate(cands):
        c.key = k
    _fill_sections(sections, layouts)
    res = FileResult(path, _sha256(path), len(layouts), title, info, cands, sections, pins,
                     page_text={L.number: L.text + "\n\f\n" + L.column_text for L in layouts})
    if keep_layouts:
        res.layouts = {L.number: L for L in layouts}
    res.seconds = time.perf_counter() - t0
    return res


def _fill_sections(sections: list[Section], layouts: list[PageLayout]) -> None:
    """End page and a text excerpt (first ~800 characters) of every recognised section."""
    by_page = {L.number: L for L in layouts}
    for i, s in enumerate(sections):
        nxt = sections[i + 1] if i + 1 < len(sections) else None
        s.end_page = nxt.page if nxt else layouts[-1].number
        if s.kind is None:
            continue
        parts: list[str] = []
        n = 0
        for pg in range(s.page, s.end_page + 1):
            L = by_page[pg]
            for r in L.rows:
                if pg == s.page and r.top <= s.top + 1:
                    continue
                if nxt and pg == nxt.page and r.top >= nxt.top - 0.5:
                    break
                if r.top < 0.07 * L.height or r.top > 0.93 * L.height:
                    continue  # running headers / footers
                parts.append(r.text)
                n += len(r.text)
                if n > 800:
                    break
            if n > 800:
                break
        s.excerpt = " ".join(parts)[:800]


# ---------------------------------------------------------------------------------------------------------
# selection and output
# ---------------------------------------------------------------------------------------------------------
def _retag_generic(cands: list[Candidate], info: PartInfo) -> None:
    """Attribute untagged mentions to a variant when their value matches exactly one variant's value.

    ``0.7 MHz and 2.1 MHz switching frequency`` on page 1 becomes support for LMR16006X (700 kHz) and
    LMR16006Y (2.1 MHz) once the electrical table states those values per variant.
    """
    by_param: dict[str, list[Candidate]] = {}
    for c in cands:
        by_param.setdefault(c.parameter, []).append(c)
    for _p, cs in by_param.items():
        tagged = [c for c in cs if c.tags and not (len(c.tags) == 1 and c.tags[0] == info.generic)]
        variants: dict[str, list[float]] = {}
        for c in tagged:
            for t in c.tags:
                variants.setdefault(t, []).append(c.value)
        if len(variants) < 2:
            continue
        distinct = []
        for vs in variants.values():
            for v in vs:
                if not any(same_value(v, d) for d in distinct):
                    distinct.append(v)
        if len(distinct) < 2:
            continue
        for c in cs:
            if c.tags and c not in tagged:
                continue
            if c.tags:
                continue
            hits = [t for t, vs in variants.items() if any(same_value(c.value, v) for v in vs)]
            if len(hits) >= 1 and len({tuple(sorted(variants[h])) for h in hits}) == 1 and \
                    not any(same_value(c.value, v) for t, vs in variants.items() if t not in hits for v in vs):
                c.tags = tuple(sorted(hits))
                c.notes.append(f"attributed to {', '.join(c.tags)} by matching value")


def _targets(info: PartInfo, cands: list[Candidate]) -> list[str]:
    targets = [info.primary]
    if info.primary == info.generic:
        tags = sorted({t for c in cands for t in c.tags if t != info.generic})
        # a tag that covers the primary (TPS62A02 for TPS62A02A) is not a separate target
        targets += [t for t in tags if not info.primary.startswith(t)]
    return targets


def select(res: FileResult, threshold: float = DEFAULT_THRESHOLD) -> list[dict]:
    """Choose one value per (part, parameter) and return all candidates as output records."""
    info = res.info
    cands = res.candidates
    _retag_generic(cands, info)
    targets = _targets(info, cands)
    role: dict[int, tuple[str, str, str]] = {}  # key -> (status_role, part, note)
    selected: dict[int, str] = {}
    conf: dict[int, float] = {c.key: c.base_confidence for c in cands}

    def applies(c: Candidate, target: str) -> bool:
        if not c.tags:
            return True
        return any(info.applies(t, target) or t == info.generic for t in c.tags)

    for target in targets:
        for param in CANONICAL:
            if target != info.primary:
                # another variant (no board): only values written for that variant
                pool = [c for c in cands if c.parameter == param and c.tags
                        and any(t != info.generic and info.applies(t, target) for t in c.tags)]
            else:
                pool = [c for c in cands if c.parameter == param and applies(c, target)]
            pool = [c for c in pool if c.key not in selected]  # one candidate is selected for one target only
            if not pool:
                continue
            clusters: list[list[Candidate]] = []
            for c in sorted(pool, key=lambda c: (-c.rank, -c.base_confidence, c.page)):
                for cl in clusters:
                    if same_value(cl[0].value, c.value):
                        cl.append(c)
                        break
                else:
                    clusters.append([c])

            def support(cl: list[Candidate]) -> float:
                pages = {}
                for c in cl:
                    pages[c.page] = max(pages.get(c.page, 0.0), c.base_confidence)
                tagged_bonus = 0.05 if any(c.tags and target.startswith(c.tags[0]) for c in cl) else 0.0
                return sum(pages.values()) + tagged_bonus

            # tables beat text (report: exact table cell > labelled line > free text); then support
            clusters.sort(key=lambda cl: (-max(c.rank for c in cl), -round(support(cl), 6), -len(cl)))
            for cl in clusters:
                npages = len({c.page for c in cl})
                for c in cl:
                    other_pages = len({x.page for x in cl if x.page != c.page})
                    conf[c.key] = max(conf[c.key], min(0.99, c.base_confidence +
                                                       min(AGREEMENT_MAX, AGREEMENT_BONUS * other_pages)))
                del npages
            win = clusters[0]
            best = max(win, key=lambda c: (conf[c.key], c.rank, -c.page))
            win_rank = max(c.rank for c in win)
            # a real conflict: an equally reliable source (same method rank) with a clearly different value
            # (> 10 %: 27 ns vs 29 ns turn-off/turn-on delays are conditions, not a conflict) and comparable support
            rivals = [cl for cl in clusters[1:] if max(c.rank for c in cl) >= win_rank
                      and not same_value(cl[0].value, win[0].value, CONFLICT_REL)
                      and support(cl) >= CONFLICT_SUPPORT * support(win)]
            if rivals:
                conf[best.key] = max(0.0, conf[best.key] - CONFLICT_PENALTY)
                best.notes.append(
                    "conflicting value(s) " + ", ".join(sorted({f'{c.value:.4g} {c.unit} (p. {c.page})'
                                                                for c in rivals[0]})) + " for the same part")
            if best.key in selected:
                continue
            selected[best.key] = target
            for c in pool:
                if c.key == best.key or c.key in selected:
                    continue
                agree = same_value(c.value, best.value)
                prev = role.get(c.key)
                r = ("supporting" if agree else "conflicting", target, "")
                if prev is None or (prev[0] == "conflicting" and agree):
                    role[c.key] = r
    out: list[dict] = []
    for c in cands:
        if c.key in selected:
            part = selected[c.key]
            status = "accepted" if conf[c.key] >= threshold - 1e-9 and c.method != "llm_cited" else "needs_review"
            rl = "selected"
        elif c.key in role:
            rl, part, _ = role[c.key]
            status = "alternative"
            if c.tags and not any(info.applies(t, part) for t in c.tags):
                part = c.tags[0]
        else:
            rl, status = "other_variant", "alternative"
            part = c.tags[0] if c.tags else info.generic
        if rl != "selected" and c.tags and len(c.tags) == 1 and part == info.primary and c.tags[0] != part:
            part = c.tags[0] if not info.primary.startswith(c.tags[0]) else part
        out.append(_record(res, c, part, round(conf[c.key], 3), status, rl))
    out.sort(key=lambda v: (v["part"], CANONICAL.index(v["parameter"]), _ROLE_ORDER[v["role"]], -v["confidence"],
                            v["page"]))
    return out


_ROLE_ORDER = {"selected": 0, "supporting": 1, "conflicting": 2, "other_variant": 3}


def _record(res: FileResult, c: Candidate, part: str, conf: float, status: str, role: str) -> dict:
    return {
        "part": part, "parameter": c.parameter, "value": float(c.value), "unit": c.unit, "file": res.name,
        "page": int(c.page), "bbox": round_bbox(c.bbox), "text": c.text.strip(), "confidence": conf,
        "method": c.method, "status": status, "original_value": None, "role": role,
        "variant": list(c.tags) or None, "column": c.column, "section": c.section,
        "value_bbox": round_bbox(c.value_bbox) if c.value_bbox else None, "notes": list(c.notes),
    }


def section_records(res: FileResult) -> list[dict]:
    """Recognised sections (kind != None), one per kind and page."""
    seen = set()
    out = []
    for s in res.sections:
        if s.kind is None or (s.kind, s.page) in seen:
            continue
        seen.add((s.kind, s.page))
        out.append({"file": res.name, "part": res.info.primary, "kind": s.kind, "title": s.title, "page": s.page,
                    "end_page": s.end_page, "bbox": round_bbox(s.bbox), "excerpt": s.excerpt})
    return out


def file_record(res: FileResult) -> dict:
    i = res.info
    return {"file": res.name, "path": str(res.path), "sha256": res.sha256, "pages": res.pages, "part": i.primary,
            "generic_part": i.generic, "part_source": i.source, "family": i.family,
            "variants": sorted(i.names), "board_refs": i.board_refs, "title": res.title,
            "extraction_s": round(res.seconds, 3), "cached": bool(res.cached)}
