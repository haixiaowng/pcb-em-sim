"""Free-text and labelled-line patterns: quantities next to parameter keywords.

Each text block (bullet item or paragraph, one column) is scanned for quantities (``15-ns``, ``700 kHz``) and
ranges (``4 V to 60 V``). A quantity takes the nearest compatible parameter keyword in the same sentence
(before it within 60 characters, after it within 30), unless a role word right after it decides
(``1.4-A Sink`` / ``1.3-A Source``). ``up to 600 mA`` fills maximum-type parameters. A variant written next to
the quantity (``0.7 MHz (X version)``, ``... LMR16006Y``) tags the value with that variant.
"""
from __future__ import annotations

import re

from .candidates import BASE_CONFIDENCE, Candidate
from .layout import Block, PageLayout
from .units import QUANTITY_RE, to_si
from .vocab import EXAMPLE_SECTIONS, EXCLUDED_SECTIONS, SPEC_BY_NAME, SPECS, ParamSpec

_RANGE_SEP = re.compile(r"^\s*(?:to|–|—|-|…|\.\.\.?)\s*$", re.I)
_ROLE = re.compile(r"^\s*(?:peak\s*)?(sink|source)", re.I)
_SENTENCE_END = re.compile(r"\.\s+[A-Z(]|;\s")
_VARIANT_PAREN = re.compile(r"^\s*\(\s*([A-Z0-9]{1,3})[\s\-]*(?:version|variant|option|device)s?\s*\)", re.I)
BEFORE_WINDOW = 60
AFTER_WINDOW = 30
_LABELLED_MAX_WORDS = 14


def _keyword_hits(text: str) -> list[tuple[int, int, ParamSpec]]:
    hits = []
    low = text.lower()
    for spec in SPECS:
        for rx in spec.keywords:
            for m in rx.finditer(low):
                ctx = low[max(0, m.start() - 20):m.end() + 15]
                if any(x.search(ctx) for x in spec.exclude):
                    continue
                hits.append((m.start(), m.end(), spec))
    return hits


def _blocked(text: str, a: int, b: int) -> bool:
    """True when a sentence boundary lies between positions a < b."""
    return bool(_SENTENCE_END.search(text[a:b]))


def _variant_after(text: str, end: int, base: str | None, part_names: set[str]) -> tuple[str, ...]:
    tail = text[end:end + 30]
    m = _VARIANT_PAREN.match(tail)
    if m and base:
        name = base + m.group(1).upper()
        if name in part_names:
            return (name,)
    for tok in re.findall(r"[A-Z][A-Z0-9]{3,}", tail[:22].upper()):
        if tok in part_names and tok != base:
            return (tok,)
    return ()


def block_candidates(page: PageLayout, block: Block, section: str | None, base: str | None,
                     part_names: set[str]) -> list[Candidate]:
    """Candidates from one text block."""
    if section in EXCLUDED_SECTIONS or section in EXAMPLE_SECTIONS:
        return []
    text = block.text
    qs = [m for m in QUANTITY_RE.finditer(text)]
    if not qs:
        return []
    kws = _keyword_hits(text)
    labelled = block.bullet or len(block.words) <= _LABELLED_MAX_WORDS
    method = "labelled_line" if labelled else "free_text"
    out: list[Candidate] = []
    used: set[int] = set()
    for i, q in enumerate(qs):
        if i in used:
            continue
        conv = to_si(float(q.group("num").replace("−", "-").replace("–", "-")), q.group("unit"))
        if conv is None:
            continue
        val, dim = conv
        # range "A to B" (second quantity right after a separator)
        rng = None
        if i + 1 < len(qs) and _RANGE_SEP.match(text[q.end():qs[i + 1].start()]):
            c2 = to_si(float(qs[i + 1].group("num").replace("−", "-").replace("–", "-")),
                       qs[i + 1].group("unit"))
            if c2 and c2[1] == dim:
                rng = (qs[i + 1], c2[0])
        # a single number followed by a unit range "4 to 60 V" is matched by QUANTITY_RE only for the second
        end = rng[0].end() if rng else q.end()
        upto = bool(re.search(r"up\s*to\s*$", text[max(0, q.start() - 8):q.start()], re.I))
        role = _ROLE.match(text[end:end + 12])
        specs: list[tuple[ParamSpec, int, int]] = []
        if role and dim == "A":
            name = "i_peak_sink" if role.group(1).lower() == "sink" else "i_peak_source"
            specs = [(SPEC_BY_NAME[name], end, end + role.end())]
        else:
            best = None
            for a, b, spec in kws:
                if spec.dim != dim:
                    continue
                if b <= q.start():
                    d = q.start() - b
                    if d > BEFORE_WINDOW or _blocked(text, b, q.start()):
                        continue
                elif a >= end:
                    d = a - end
                    if d > AFTER_WINDOW or _blocked(text, end, a):
                        continue
                else:
                    continue
                if best is None or d < best[0]:
                    best = (d, [(spec, a, b)])
                elif d == best[0]:
                    best[1].append((spec, a, b))
            if best:
                specs = best[1]
                # "Rise and Fall Times" matches both t_rise and t_fall at the same spot
        if not specs:
            continue
        if rng:
            used.add(i + 1)
        tags = _variant_after(text, end, base, part_names)
        for spec, a, b in specs:
            if method == "free_text" and not spec.free_text:
                continue
            lo, hi = min(a, q.start()), max(b, end)
            snippet = text[lo:hi]
            # extend to the whole word span for readability
            snippet = block.text_of(lo, hi) or snippet
            bbox = block.bbox_of(lo, hi)
            conf = BASE_CONFIDENCE[method]
            notes: list[str] = []
            picks: list[tuple[str, float]] = []
            if spec.ranged:
                if rng:
                    picks = [(spec.name + "_min", val), (spec.name + "_max", rng[1])]
                elif upto:
                    picks = [(spec.name + "_max", val)]
            else:
                if rng:
                    if spec.upto:
                        picks = [(spec.name, rng[1])]
                        notes.append("upper end of a stated range")
                    else:
                        continue
                else:
                    picks = [(spec.name, val)]
                if upto and spec.upto:
                    notes.append("'up to' value")
            for pname, v in picks:
                out.append(Candidate(pname, v, dim, page.number, bbox, snippet, method, conf, tags=tags,
                                     section=section, value_bbox=block.bbox_of(q.start(), end), notes=list(notes)))
    return out
