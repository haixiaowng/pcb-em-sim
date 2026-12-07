"""Parameter tables (MIN/TYP/MAX columns) and pin-function tables.

Values are read from the words of each table row (or text line under a column header), mapping every number to
the nearest header column by x position. That is robust where pdfplumber's cell split merges MIN, TYP and MAX
into one cell (TI tables have no vertical rules between them). Rows without a parameter label continue the
previous row (``LMR16006Y`` under ``fSW Switching frequency LMR16006X``); rows without a unit take it from the
nearest row of the same table that has one (vertically merged unit cells).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .candidates import (BASE_CONFIDENCE, FALLBACK_COLUMN_PENALTY, SYMBOL_ONLY_PENALTY, UNIT_INFERRED_PENALTY,
                         Candidate)
from .layout import PageLayout, Row, Word, union_bbox
from .parts import part_token
from .units import parse_number, parse_unit
from .vocab import EXAMPLE_SECTIONS, EXCLUDED_SECTIONS, match_label

_HDR = re.compile(r"^(MIN|MINIMUM|TYP|TYPICAL|NOM|NOMINAL|MAX|MAXIMUM|UNITS?|VALUE|RATING|LIMITS?)\.?(\(\d\))?$", re.I)
_HDR_NAME = {"MIN": "min", "MINIMUM": "min", "TYP": "typ", "TYPICAL": "typ", "NOM": "nom", "NOMINAL": "nom",
             "MAX": "max", "MAXIMUM": "max", "UNIT": "unit", "UNITS": "unit", "VALUE": "value", "RATING": "value",
             "LIMIT": "value", "LIMITS": "value"}
VALUE_COLS = ("min", "typ", "nom", "max", "value")


def _group(col: str) -> str:
    """TYP, NOM and VALUE columns are equivalent for single-valued parameters."""
    return "typ" if col in ("typ", "nom", "value") else col


@dataclass
class Header:
    """Column positions of a parameter table header."""

    cols: dict[str, float]  # column name -> x centre
    cond_x0: float | None
    top: float
    left: float = 0.0  # left edge of the value region
    unit_left: float = 0.0
    last_label: str = ""
    last_symbols: list[str] = field(default_factory=list)
    last_tags: tuple[str, ...] = ()
    last_unit: str | None = None
    table: int | None = None

    def finish(self) -> "Header":
        xs = sorted(x for k, x in self.cols.items() if k in VALUE_COLS)
        gaps = [b - a for a, b in zip(xs, xs[1:])]
        half = 0.5 * min(gaps) if gaps else 16.0
        half = min(max(half, 9.0), 30.0)
        self.left = xs[0] - half if xs else 0.0
        self.unit_left = (xs[-1] + half) if xs else 0.0
        return self


def detect_header(row: Row) -> Header | None:
    """A row is a column header when it names MIN/TYP/MAX (two of them) or one of them plus UNIT."""
    cols: dict[str, float] = {}
    for w in row.words:
        m = _HDR.match(w.text)
        if m:
            name = _HDR_NAME[m.group(1).upper()]
            cols.setdefault(name, w.xc)
    nval = len([c for c in cols if c in VALUE_COLS])
    if not (nval >= 2 or (nval >= 1 and "unit" in cols)):
        return None
    cond_x0 = None
    for i, w in enumerate(row.words):
        if w.text.upper().startswith("CONDITION"):
            cond_x0 = w.x0
            if i > 0 and row.words[i - 1].text.upper() in ("TEST",) and w.x0 - row.words[i - 1].x1 < 8:
                cond_x0 = row.words[i - 1].x0
            # header text is centred in its column: use the cell's left edge when the table has cells
            for b in row.cell_boxes or []:
                if b is not None and b[0] - 0.5 <= w.xc <= b[2] + 0.5:
                    cond_x0 = b[0]
                    break
            else:
                if cond_x0 is not None:
                    cond_x0 -= 25.0
            break
    if cond_x0 is not None and cols and cond_x0 > min(cols.values()):
        cond_x0 = None
    return Header(cols, cond_x0, row.top, table=row.table).finish()


_SYMBOL_RE = re.compile(r"^[A-Za-zθψ][A-Za-z0-9_(),]{0,14}$")


def _part_tags(text: str, part_names: set[str]) -> tuple[str, ...]:
    toks = {part_token(t) for t in re.findall(r"[A-Z][A-Za-z0-9]{3,}", text)}
    found = sorted(t for t in toks if t in part_names)
    # keep the most specific names only (LMR16006X wins over LMR16006 in the same row)
    return tuple(t for t in found if not any(o != t and o.startswith(t) for o in found))


_MINUS_ONLY = re.compile(r"^[\u2212\u2013\-]$")


def _join_signs(words: list[Word]) -> list[Word]:
    """``−`` and ``5`` printed as two words (onsemi) -> ``−5``."""
    out: list[Word] = []
    for w in words:
        if out and _MINUS_ONLY.match(out[-1].text) and parse_number(w.text) is not None and \
                0 <= w.x0 - out[-1].x1 < 0.6 * max(w.size, 4.0) and abs(w.yc - out[-1].yc) < 0.5 * w.size:
            m = out.pop()
            out.append(Word("-" + w.text.lstrip("+"), m.x0, min(m.top, w.top), w.x1, max(m.bottom, w.bottom), w.size,
                            w.bold))
        else:
            out.append(w)
    return out


def _value_range(words: list[Word], hdr: Header):
    """``4.5 to 20`` written in one value cell (onsemi "Rating" column) -> ((4.5, w), (20, w))."""
    vals = [w for w in words if w.xc >= hdr.left - 20]
    for a, t, b in zip(vals, vals[1:], vals[2:]):
        if t.text.lower() == "to" and parse_number(a.text) is not None and parse_number(b.text) is not None:
            return (parse_number(a.text), a), (parse_number(b.text), b)
    return None


def row_candidates(page: PageLayout, row: Row, hdr: Header, unit_rows: list[tuple[float, str]],
                   section: str | None, part_names: set[str]) -> list[Candidate]:
    """Candidates from one data row under header ``hdr`` (updates the header's continuation state)."""
    value_words: list[tuple[str, float, Word]] = []
    unit_word: Word | None = None
    label_words: list[Word] = []
    cond_words: list[Word] = []
    unit_x = hdr.cols.get("unit")
    words = _join_signs(row.words)
    range_pair = _value_range(words, hdr)
    for w in words:
        if w.xc >= hdr.left:
            if unit_x is not None and w.xc >= hdr.unit_left - 2 and parse_unit(w.text):
                unit_word = unit_word or w
                continue
            num = parse_number(w.text)
            if num is not None:
                col = min((c for c in hdr.cols if c in VALUE_COLS), key=lambda c: abs(hdr.cols[c] - w.xc))
                if all(c != col for c, _, _ in value_words):
                    value_words.append((col, num, w))
            elif parse_unit(w.text) and unit_word is None:
                unit_word = w
        elif hdr.cond_x0 is not None and w.x0 >= hdr.cond_x0 - 2:
            cond_words.append(w)
        else:
            label_words.append(w)
    label = " ".join(w.text for w in label_words).strip()
    label = re.sub(r"\(\d\)", "", label).strip()
    cond = " ".join(w.text for w in cond_words)
    tags = _part_tags(label + " " + cond, part_names)
    if not value_words:
        if label:
            hdr.last_label, hdr.last_symbols, hdr.last_tags = label, [w.text for w in label_words], tags
        return []
    inherited = False
    if not label or not re.search(r"[A-Za-z]{2}", label):
        label, symbols, inherited = hdr.last_label, hdr.last_symbols, True
    else:
        symbols = [w.text for w in label_words]
        hdr.last_label, hdr.last_symbols, hdr.last_tags = label, symbols, tags
        hdr.last_unit = None
    if not label:
        return []
    unit_tok, unit_inferred = (unit_word.text if unit_word else None), False
    if unit_tok is not None:
        hdr.last_unit = unit_tok
    elif inherited and hdr.last_unit:
        unit_tok, unit_inferred = hdr.last_unit, True  # continuation row under a merged unit cell
    if unit_tok is None and unit_rows:
        y = row.bbox[1]
        unit_tok = min(unit_rows, key=lambda u: abs(u[0] - y))[1]
        unit_inferred = True
    if unit_tok is None:
        return []
    pu = parse_unit(unit_tok)
    if pu is None:
        return []
    scale, base = pu
    symbol = next((s for s in symbols if _SYMBOL_RE.match(s) and any(c.isupper() for c in s[:2]) or
                   re.match(r"^[ft][A-Z]", s)), None) if symbols else None
    matches = match_label(label, None)
    if not matches:
        for s in symbols:
            if _SYMBOL_RE.match(s):
                matches = [m for m in match_label(label, s) if m[3]]
                if matches:
                    symbol = s
                    break
    out: list[Candidate] = []
    if any(m[0].name == "v_supply" for m in matches) and any(re.match(r"^v\(?in\)?$", x, re.I) for x in symbols):
        from .vocab import SPEC_BY_NAME
        matches = [(SPEC_BY_NAME["v_in"], 0, 0, False) if m[0].name == "v_supply" else m for m in matches]
    cols = {c: (v, w) for c, v, w in value_words}
    if range_pair and "min" not in cols and "max" not in cols:
        cols = {"min": range_pair[0], "max": range_pair[1]}
    text = (f"{label} | " if inherited else "") + row.text
    for spec, _a, _b, by_symbol in matches:
        if spec.dim != base:
            continue
        picks: list[tuple[str, str, float, Word, bool]] = []  # (parameter, column, value, word, fallback)
        if spec.ranged:
            if "min" in cols:
                picks.append((spec.name + "_min", "min", *cols["min"], False))
            if "max" in cols:
                picks.append((spec.name + "_max", "max", *cols["max"], False))
        else:
            order = list(spec.columns)
            for i, c in enumerate(order):
                if c in cols:
                    picks.append((spec.name, c, *cols[c], _group(c) != _group(order[0])))
                    break
            else:
                if len(cols) == 1:
                    c = next(iter(cols))
                    picks.append((spec.name, c, *cols[c], True))
        for pname, col, num, w, fallback in picks:
            conf = BASE_CONFIDENCE["table"]
            notes = []
            if by_symbol:
                conf -= SYMBOL_ONLY_PENALTY
                notes.append(f"label recognised by symbol {symbol!r}")
            if unit_inferred:
                conf -= UNIT_INFERRED_PENALTY
                notes.append(f"unit {unit_tok!r} taken from a neighbouring row (merged cell)")
            if fallback:
                conf -= FALLBACK_COLUMN_PENALTY
                notes.append(f"{col.upper()} column used (no {spec.columns[0].upper()} value)")
            if inherited:
                notes.append("parameter label continued from the row above")
            out.append(Candidate(pname, num * scale, base, page.number, row.bbox, text, "table", conf,
                                 tags=tags, section=section, column=col, value_bbox=w.bbox, notes=notes))
    return out


def table_candidates(page: PageLayout, section_at, part_names: set[str]) -> tuple[list[Candidate], set[int]]:
    """All table candidates of a page; also returns the ids of line rows consumed as table rows."""
    out: list[Candidate] = []
    consumed: set[int] = set()
    headers: dict[int | None, Header] = {}
    line_hdr: Header | None = None
    # units present per table (for merged unit cells)
    unit_rows: dict[int | None, list[tuple[float, str]]] = {}
    # first pass: a header per table - its own header row, else the last header above it on the page
    # (onsemi / ST split one parameter table into several ruled tables under a single header)
    last_hdr: Header | None = None
    for r in page.rows:
        h = detect_header(r)
        if h:
            last_hdr = h
            if r.kind == "table" and r.table not in headers:
                headers[r.table] = h
            continue
        if r.kind == "table" and r.table not in headers and last_hdr is not None:
            headers[r.table] = Header(dict(last_hdr.cols), last_hdr.cond_x0, last_hdr.top, table=r.table).finish()
    for r in page.rows:
        if r.kind == "table" and r.table in headers:
            h = headers[r.table]
            for w in r.words:
                if w.xc >= h.unit_left - 2 and parse_unit(w.text):
                    unit_rows.setdefault(r.table, []).append((r.bbox[1], w.text))
    seen_hdr: set[int | None] = set()
    rows = _merge_value_only_rows(page.rows, headers)
    for r in rows:
        sec = section_at(page.number, r.top)
        if r.kind == "table":
            h = headers.get(r.table)
            if h is None:
                continue
            if r.table not in seen_hdr and detect_header(r):
                seen_hdr.add(r.table)
                continue
            seen_hdr.add(r.table)
            if sec in EXCLUDED_SECTIONS or sec in EXAMPLE_SECTIONS:
                continue
            out.extend(row_candidates(page, r, h, unit_rows.get(r.table, []), sec, part_names))
        else:
            h = detect_header(r)
            if h:
                line_hdr = h
                consumed.add(id(r))
                continue
            if line_hdr is None:
                continue
            if r.top - line_hdr.top > 260 or (len(r.words) > 14 and not any(parse_number(w.text) is not None
                                                                             and w.xc >= line_hdr.left
                                                                             for w in r.words)):
                line_hdr = None
                continue
            consumed.add(id(r))
            if sec in EXCLUDED_SECTIONS or sec in EXAMPLE_SECTIONS:
                continue
            units = [(r.bbox[1], w.text) for w in r.words if w.xc >= line_hdr.unit_left - 2 and parse_unit(w.text)]
            out.extend(row_candidates(page, r, line_hdr, units, sec, part_names))
    return out, consumed


def _merge_value_only_rows(rows: list[Row], headers: dict[int | None, Header]) -> list[Row]:
    """Fold a table row that holds only numbers (no label, no condition) into the row above when it fills
    columns the row above left empty (TI writes "1200 ... mA" and then "1700" under MAX on a sub-row)."""
    out: list[Row] = []
    for r in rows:
        h = headers.get(r.table) if r.kind == "table" else None
        prev = out[-1] if out else None
        if h is not None and prev is not None and prev.kind == "table" and prev.table == r.table and \
                all(w.xc >= h.left for w in r.words) and all(parse_number(w.text) is not None for w in r.words):
            def col(w: Word) -> str:
                return min((c for c in h.cols if c in VALUE_COLS), key=lambda c: abs(h.cols[c] - w.xc))
            taken = {col(w) for w in prev.words if w.xc >= h.left and parse_number(w.text) is not None}
            if taken and not ({col(w) for w in r.words} & taken):
                out[-1] = Row(prev.words + r.words, prev.kind, prev.table, prev.index, prev.cell_boxes)
                continue
        out.append(r)
    return out


# ---------------------------------------------------------------------------------------------------------
# pin-function tables
# ---------------------------------------------------------------------------------------------------------
_PKG = re.compile(r"(SOIC|WSON|QFN|DFN|SOT|TSOT|MSOP|SSOP|TSSOP|VSON|WQFN|BGA|LGA|DIP|DRL|DDC|DDA|NGT|HSOIC|"
                  r"PDIP|SON|CSP|\d+-?PIN|^[A-Z]{2,4}\d?$)", re.I)
_PIN_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_/+\-\u2212#]{0,15}( [A-Za-z0-9]+){0,2}$")


def _roles(header_texts: list[str]) -> dict[int, str]:
    roles: dict[int, str] = {}
    for i, t in enumerate(header_texts):
        lt = t.lower()
        if "name" in lt or re.search(r"\bsymbol\b|\bsignal\b|mnemonic", lt):
            roles[i] = "name"
        elif re.search(r"i/o|\btype\b", lt):
            roles[i] = "type"
        elif re.search(r"description|function|application", lt):
            roles[i] = "function"
        elif re.search(r"\bno\b\.?|number|\bnum\b|#", lt) or (t.strip() and _PKG.search(t.strip())):
            roles[i] = "number"
        elif lt.strip() == "pin":
            roles[i] = "name"
    return roles


def pin_rows(page: PageLayout, section_at, part: str, file: str) -> list[dict]:
    """Pin-function rows of the page's tables that look like pin tables (or sit in a pin-functions section)."""
    out: list[dict] = []
    by_table: dict[int, list[Row]] = {}
    for r in page.rows:
        if r.kind == "table" and r.cell_boxes:
            by_table.setdefault(r.table, []).append(r)
    for ti, rows in by_table.items():
        rows.sort(key=lambda r: r.index)
        ncol = max(len(r.cell_boxes or []) for r in rows)
        head_texts = [""] * ncol
        nhead = 0
        for r in rows[:4]:
            cells = [r.cell_text(b) for b in (r.cell_boxes or [])]
            if any(re.fullmatch(r"\d{1,3}", c.strip()) for c in cells):
                break  # a data row (pin numbers)
            for i, c in enumerate(cells):
                if i < ncol:
                    head_texts[i] = (head_texts[i] + " " + c).strip()
            nhead += 1
        if nhead == 0 or not re.search(r"\bpin\b|name|terminal", " ".join(head_texts).lower()):
            continue
        roles = _roles(head_texts)
        sec = section_at(page.number, rows[0].top)
        if "name" not in roles.values() or "function" not in roles.values():
            continue
        if sec != "pin_functions" and "number" not in roles.values():
            continue
        name_col = next(i for i, r in roles.items() if r == "name")
        num_cols = [i for i, r in roles.items() if r == "number"]
        type_col = next((i for i, r in roles.items() if r == "type"), None)
        fn_cols = [i for i, r in roles.items() if r == "function"]
        last: dict | None = None
        for r in rows[nhead:]:
            boxes = r.cell_boxes or []

            def cell(i: int | None) -> str:
                return r.cell_text(boxes[i]) if i is not None and i < len(boxes) else ""

            name = re.sub(r"\(\d\)", "", cell(name_col)).strip()
            name = re.sub(r"\s*([+\-\u2212/])\s*", r"\1", name)  # "IN −" -> "IN−", "VOUT / FB" -> "VOUT/FB"
            fn = " ".join(t for t in (cell(i).strip() for i in fn_cols) if t)
            if not name:
                if last is not None and fn:
                    last["function"] = (last["function"] + " " + fn).strip()
                continue
            if not _PIN_NAME.match(name):
                continue
            numbers = {}
            for i in num_cols:
                v = cell(i).strip()
                label = head_texts[i].strip() or "number"
                label = re.sub(r"(?i)^pin\s*(number|no\.?)?\s*", "", label).strip() or "number"
                if v:
                    numbers[label] = v
            first = next((v for v in numbers.values() if re.search(r"\w", v)), None)
            last = {"part": part, "pin": first, "name": name, "type": cell(type_col).strip() or None,
                    "function": fn, "file": file, "page": page.number,
                    "bbox": [round(v, 2) for v in r.bbox], "numbers": numbers}
            out.append(last)
    return out


def bbox_of(words: list[Word]):
    return union_bbox(w.bbox for w in words)
