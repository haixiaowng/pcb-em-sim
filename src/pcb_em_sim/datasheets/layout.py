"""Page layout from pdfplumber: words with boxes, subscript merging, table rows, text lines and blocks.

pdfplumber gives characters with positions. This module turns one page into

* ``words``  - upright words (``x_tolerance=1`` so that tightly kerned TI PDFs keep their spaces), with
  subscripts merged into the symbol they belong to (``V`` + small ``IN`` below -> ``VIN``, ``f`` + ``SW``
  -> ``fSW``);
* ``rows``   - table rows (pdfplumber ``find_tables`` row boxes, which follow the ruling lines) and, for the
  rest of the page, text lines; rows keep their words so the extractor can map numbers to the MIN/TYP/MAX
  columns by x position (pdfplumber's own cell split merges those columns when they have no vertical rules);
* ``blocks`` - runs of text lines in one column (bullets, paragraphs) for the free-text patterns.

All boxes are PDF points ``[x0, top, x1, bottom]`` with the origin at the top-left of the page (pdfplumber's
convention), which is what ``datasheet_values.json`` records.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from statistics import median
from typing import Iterable

BBox = tuple[float, float, float, float]


@dataclass
class Word:
    """One word on a page."""

    text: str
    x0: float
    top: float
    x1: float
    bottom: float
    size: float
    bold: bool = False

    @property
    def xc(self) -> float:
        return 0.5 * (self.x0 + self.x1)

    @property
    def yc(self) -> float:
        return 0.5 * (self.top + self.bottom)

    @property
    def bbox(self) -> BBox:
        return (self.x0, self.top, self.x1, self.bottom)


@dataclass
class Row:
    """A table row or a text line: its words in reading order and its box."""

    words: list[Word]
    kind: str  # "table" | "line"
    table: int | None = None  # index of the pdfplumber table on the page
    index: int = 0  # row index inside the table / line index on the page
    cell_boxes: list[BBox | None] | None = None  # pdfplumber cell boxes (table rows only)

    def cell_text(self, box: BBox | None) -> str:
        """Text of the words of this row whose centre lies in ``box`` (subscripts already merged)."""
        if box is None:
            return ""
        return " ".join(w.text for w in self.words if _in_box(w, box))

    @property
    def bbox(self) -> BBox:
        return union_bbox(w.bbox for w in self.words)

    @property
    def top(self) -> float:
        return min(w.top for w in self.words)

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def size(self) -> float:
        return median(w.size for w in self.words)


@dataclass
class Block:
    """A run of text lines in one column (a bullet item or a paragraph)."""

    words: list[Word] = field(default_factory=list)
    bullet: bool = False

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    def spans(self) -> list[tuple[int, int]]:
        """Character span of every word inside :attr:`text`."""
        out, pos = [], 0
        for w in self.words:
            out.append((pos, pos + len(w.text)))
            pos += len(w.text) + 1
        return out

    def bbox_of(self, start: int, end: int) -> BBox:
        ws = [w for w, (a, b) in zip(self.words, self.spans()) if b > start and a < end]
        return union_bbox(w.bbox for w in (ws or self.words))

    def text_of(self, start: int, end: int) -> str:
        sp = self.spans()
        ws = [w for w, (a, b) in zip(self.words, sp) if b > start and a < end]
        return " ".join(w.text for w in ws)


@dataclass
class PageLayout:
    """Everything the extractor needs from one page."""

    number: int  # 1-based
    width: float
    height: float
    words: list[Word]
    rows: list[Row]
    blocks: list[Block]
    text: str  # plain text of the page (lines joined with newlines), used for LLM citation matching
    body_size: float

    @property
    def column_text(self) -> str:
        """The page text in column order (text blocks, then table rows): two-column pages read correctly."""
        return "\n".join([b.text for b in self.blocks] + [r.text for r in self.rows if r.kind == "table"])


def union_bbox(boxes: Iterable[BBox]) -> BBox:
    bs = list(boxes)
    if not bs:
        return (0.0, 0.0, 0.0, 0.0)
    return (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))


def round_bbox(b: BBox) -> list[float]:
    return [round(float(v), 2) for v in b]


# ---------------------------------------------------------------------------------------------------------
def _words(page) -> list[Word]:
    raw = page.extract_words(x_tolerance=1, y_tolerance=2, keep_blank_chars=False, use_text_flow=False,
                             extra_attrs=["size", "fontname", "upright"])
    out = []
    for w in raw:
        if not w.get("upright", True):
            continue
        t = w["text"].replace(" ", " ").strip()
        if not t or re.fullmatch(r"\(cid:\d+\)", t):
            continue
        out.append(Word(t, float(w["x0"]), float(w["top"]), float(w["x1"]), float(w["bottom"]),
                        float(w.get("size") or 0.0), "bold" in str(w.get("fontname", "")).lower()))
    return out


def merge_subscripts(words: list[Word]) -> list[Word]:
    """Attach subscripts to the symbol before them: ``V``(9 pt) + ``IN``(7 pt, lower, abutting) -> ``VIN``.

    A word is a subscript when it is at least 10 % smaller, starts within 1.5 pt of the end of a larger word,
    and sits lower than that word's top but overlaps it vertically.
    """
    by_end: dict[int, list[int]] = {}
    for i, w in enumerate(words):
        by_end.setdefault(int(round(w.x1)), []).append(i)
    absorbed: set[int] = set()
    parent: dict[int, int] = {}
    for j, s in enumerate(words):
        if len(s.text) > 8:
            continue
        best = None
        for key in (int(round(s.x0)) - 1, int(round(s.x0)), int(round(s.x0)) + 1, int(round(s.x0)) - 2):
            for i in by_end.get(key, ()):
                p = words[i]
                if i == j or i in absorbed or s.size >= 0.9 * p.size:
                    continue
                if not (-0.6 <= s.x0 - p.x1 <= 1.6):
                    continue
                if not (s.top > p.top + 0.15 * p.size and s.top < p.bottom):
                    continue
                if len(p.text) > 6 or not re.match(r"^[A-Za-zθψ]", p.text):
                    continue
                best = i
                break
            if best is not None:
                break
        if best is not None:
            parent[j] = best
            absorbed.add(j)
    if not parent:
        return words
    merged = list(words)
    for j, i in sorted(parent.items(), key=lambda kv: words[kv[0]].x0):
        p, s = merged[i], words[j]
        merged[i] = Word(p.text + s.text, p.x0, p.top, max(p.x1, s.x1), max(p.bottom, s.bottom), p.size, p.bold)
    return [w for k, w in enumerate(merged) if k not in absorbed]


def _cluster_lines(words: list[Word]) -> list[list[Word]]:
    """Group words into text lines by vertical centre (tolerance 40 % of the font size)."""
    lines: list[list[Word]] = []
    for w in sorted(words, key=lambda w: (round(w.yc, 1), w.x0)):
        if lines:
            L = lines[-1]
            yc = median(x.yc for x in L)
            if abs(w.yc - yc) <= 0.4 * max(w.size, L[0].size):
                L.append(w)
                continue
        lines.append([w])
    return [sorted(L, key=lambda w: w.x0) for L in lines]


def split_segments(line: list[Word], gap_em: float = 1.6) -> list[list[Word]]:
    """Split a line at horizontal gaps wider than ``gap_em`` font sizes (column gutters, table cells)."""
    segs: list[list[Word]] = []
    for w in line:
        if segs and w.x0 - segs[-1][-1].x1 <= gap_em * max(w.size, 4.0):
            segs[-1].append(w)
        else:
            segs.append([w])
    return segs


def _in_box(w: Word, b: BBox, pad: float = 0.5) -> bool:
    return b[0] - pad <= w.xc <= b[2] + pad and b[1] - pad <= w.yc <= b[3] + pad


def _reading_order(words: list[Word]) -> list[Word]:
    return [w for L in _cluster_lines(words) for w in L]


def page_layout(page, number: int) -> PageLayout:
    """Build the :class:`PageLayout` of one pdfplumber page."""
    words = merge_subscripts(_words(page))
    body = median(w.size for w in words) if words else 9.0
    rows: list[Row] = []
    used: set[int] = set()
    try:
        tables = page.find_tables()
    except Exception:  # noqa: BLE001 - malformed graphics should not stop text extraction
        tables = []
    for ti, t in enumerate(tables):
        # assign each word to the smallest cell containing it: a vertically merged cell (label or unit spanning
        # several rows) belongs to its first row, while the other rows keep their own small cells
        cells = [(ri, b) for ri, r in enumerate(t.rows) for b in r.cells if b is not None]
        groups: dict[int, list[int]] = {}
        for k, w in enumerate(words):
            if k in used or not _in_box(w, t.bbox, 1.0):
                continue
            best = None
            for ri, b in cells:
                if _in_box(w, b):
                    area = (b[2] - b[0]) * (b[3] - b[1])
                    if best is None or area < best[0]:
                        best = (area, ri)
            if best is None:
                best = (0.0, min(range(len(t.rows)), key=lambda i: abs(0.5 * (t.rows[i].bbox[1] + t.rows[i].bbox[3]) - w.yc)))
            groups.setdefault(best[1], []).append(k)
            used.add(k)
        for ri, idx in sorted(groups.items()):
            rows.append(Row(_reading_order([words[k] for k in idx]), "table", ti, ri, list(t.rows[ri].cells)))
    rest = [w for k, w in enumerate(words) if k not in used]
    for li, L in enumerate(_cluster_lines(rest)):
        rows.append(Row(L, "line", None, li))
    rows.sort(key=lambda r: (r.top, r.bbox[0]))
    blocks = _blocks([r for r in rows if r.kind == "line"])
    text = "\n".join(" ".join(w.text for w in L) for L in _cluster_lines(words))
    return PageLayout(number, float(page.width), float(page.height), words, rows, blocks, text, body)


def _blocks(lines: list[Row]) -> list[Block]:
    """Group line segments into column blocks; a bullet (``•``) or a wide vertical gap starts a new block."""
    segs: list[list[Word]] = []
    for r in lines:
        segs.extend(split_segments(r.words))
    segs.sort(key=lambda s: (s[0].top, s[0].x0))
    open_blocks: list[Block] = []
    done: list[Block] = []
    for s in segs:
        size = max(w.size for w in s)
        x0, top = s[0].x0, min(w.top for w in s)
        bullet = s[0].text in ("•", "–", "-", "▪") and len(s) > 1
        target = None
        if not bullet:
            for b in reversed(open_blocks):
                last = b.words[-1]
                bx0 = b.words[0].x0 if not b.bullet else (b.words[1].x0 if len(b.words) > 1 else b.words[0].x0)
                dy = top - max(w.bottom for w in b.words[-12:])
                if -0.5 * size <= dy <= 0.9 * size and (abs(x0 - bx0) < 3 * size or abs(x0 - b.words[0].x0) < 3 * size) \
                        and abs(last.size - size) < 1.5:
                    target = b
                    break
        if target is None:
            target = Block(bullet=bullet)
            open_blocks.append(target)
        target.words.extend(s)
        # retire blocks that are far above
        keep = []
        for b in open_blocks:
            if top - max(w.bottom for w in b.words[-12:]) > 3 * size and b is not target:
                done.append(b)
            else:
                keep.append(b)
        open_blocks = keep
    done.extend(open_blocks)
    return done
