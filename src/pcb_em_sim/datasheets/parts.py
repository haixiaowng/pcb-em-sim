"""Part identification (PDF title / first page), variants and matching to board footprints.

A datasheet usually covers a family (``TPS62A0x``: TPS62A01, TPS62A02A, ...) or a part with variants
(``LMR16006X`` 700 kHz / ``LMR16006Y`` 2.1 MHz). The extractor tags values with the variant written next to
them; this module decides which part of the file is *the* part (the one on the board, else the file name /
title) and which tags apply to it (a tag applies to every part name it is a prefix of: ``TPS62A02`` covers
``TPS62A02A``).

Board side: footprint values are normalised (``TPS62A02ADRLR(SOT-563-6)`` -> ``TPS62A02ADRLR``) and matched to
the part names of each datasheet. ICs left without a datasheet are reported as assumptions; ICs that share a
net with an inductor are treated as switching parts and get explicit default values (f_sw, edges, current).
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

_PART_RE = re.compile(r"\b([A-Z]{1,6}[0-9][A-Z0-9]{2,15})\b")
_PART_RE_CASE = re.compile(r"\b([A-Z]{1,6}[0-9][A-Za-z0-9]{2,15})\b")
#: document numbers that look like part numbers (TI literature numbers, ST "DS13554", revisions)
_DOC_NUMBER = re.compile(r"^(DS\d{4,}|SN[A-Z]{2}\d{3}|SL[A-Z]{2}\d{3}|SB[A-Z]{2}\d{3}|SC[A-Z]{2}\d{3}|AN\d{3,}|UG\d+|REV\d+)", re.I)


def part_token(tok: str) -> str:
    """Canonical form of a part token: upper case, except a lower-case ``x`` after a digit or capital, which
    datasheets use as a wildcard (``TPS62A02xDRL`` = TPS62A02 in DRL package, any option)."""
    if not any(c.isupper() for c in tok):
        return tok.upper()  # an all-lower-case token (file name) has no wildcard convention
    out = []
    for i, ch in enumerate(tok):
        if ch == "x" and i > 0 and (tok[i - 1].isdigit() or tok[i - 1].isupper()) and \
                (i + 1 == len(tok) or tok[i + 1].isupper() or tok[i + 1].isdigit()):
            out.append("x")
        else:
            out.append(ch.upper())
    return "".join(out)


def tag_matches(tag: str, name: str) -> bool:
    """True when a value tagged ``tag`` holds for part (or footprint value) ``name``.

    ``tag`` is a prefix of the name (``TPS62A02`` covers ``TPS62A02A``) with ``x`` as a one-character
    wildcard (``TPS62A02xDRL`` covers ``TPS62A02ADRLR``)."""
    rx = "".join("[A-Z0-9]?" if ch == "x" else re.escape(ch) for ch in tag)
    return re.match(rx, name.upper()) is not None
_TITLE_TOKEN = re.compile(r"\b([A-Z]{1,6}[0-9][A-Za-z0-9]{2,15})\b")


@dataclass
class PartInfo:
    """Part names found in one datasheet and the part chosen for the board."""

    family: list[str]  # title / header part names (``LMR16006``)
    names: set[str]  # every part name of the family found in the document
    device_names: set[str]  # names in the title, page headers or first page (no orderable codes)
    primary: str = ""
    generic: str = ""
    board_refs: list[dict] = field(default_factory=list)  # [{ref, value}] footprints matched to this file
    source: str = ""  # how ``primary`` was chosen

    def applies(self, tag: str, target: str) -> bool:
        """True when a value tagged ``tag`` holds for part ``target`` (or the board's full part number)."""
        if tag_matches(tag, target):
            return True
        if target == self.primary and "x" in tag:
            return any(tag_matches(tag, normalise_value(b["value"])) for b in self.board_refs)
        return False


def normalise_value(v: str) -> str:
    """Footprint value -> part-number core: upper case, package suffix in parentheses removed."""
    v = v.strip().upper()
    m = re.match(r"^(?:NA|DNP|NF)\((.*)\)$", v)
    if m:
        v = m.group(1)
    v = re.sub(r"\(.*$", "", v).strip()
    return re.sub(r"[\s]+", "", v)


def identify(title: str, stem: str, page_texts: list[str], header_texts: list[str]) -> PartInfo:
    """Find the part family and its member names in a datasheet."""
    stems: list[str] = []
    counts: Counter = Counter()
    for t in page_texts:
        counts.update(part_token(x) for x in _PART_RE_CASE.findall(t))
    st = stem.upper()
    if _PART_RE.fullmatch(st) and st in counts and not _DOC_NUMBER.match(st):
        stems.append(st)  # the file is named after the part
    for tok in _TITLE_TOKEN.findall(title or ""):
        if _DOC_NUMBER.match(tok):
            continue
        core = re.split(r"x", tok, maxsplit=1)[0] if re.search(r"[0-9]x", tok) else tok
        core = core.upper()
        if len(core) >= 4 and core not in stems:
            stems.append(core)
    if not stems and page_texts:
        first = Counter(t for t in _PART_RE.findall(page_texts[0]) if not _DOC_NUMBER.match(t))
        if first:
            stems = [first.most_common(1)[0][0]]
    if not stems and _PART_RE.fullmatch(st):
        stems = [st]
    names = {n for n in counts if any(n.upper().startswith(s) for s in stems)}
    names |= {s for s in stems if s in counts}
    dev: set[str] = set()
    for t in [title.upper()] + header_texts + page_texts[:1]:
        dev |= {n for n in _PART_RE.findall(t.upper()) if n in names}
    # the family comes from the title / first page, not from the file name (tps62a02a.pdf covers TPS62A0x)
    title_stems = [x for x in stems if x != st] or stems
    family = [x for x in title_stems if x in names]
    return PartInfo(family=family or title_stems, names=names, device_names=dev or set(family))


def choose_primary(info: PartInfo, stem: str, board_values: list[tuple[str, str]] | None) -> None:
    """Set ``info.primary`` / ``info.generic``: the board's part if one matches, else the file name or title."""
    st = stem.upper()
    if board_values:
        best: tuple[int, str, list[dict]] | None = None
        for ref, value in board_values:
            v = normalise_value(value)
            if not v:
                continue
            exact = v if v in info.names else None
            pref_dev = max((n for n in info.device_names if v.startswith(n)), key=len, default=None)
            pref_any = max((n for n in info.names if v.startswith(n)), key=len, default=None)
            name = None
            if exact and (pref_dev is None or len(exact) - len(pref_dev) <= 2 or exact in info.device_names):
                name = exact
            elif pref_dev:
                name = pref_dev
                longer = [n for n in info.names if v.startswith(n) and len(n) > len(pref_dev)
                          and len(n) - len(pref_dev) <= 2]
                if longer:
                    name = max(longer, key=len)
            elif pref_any:
                name = pref_any
            if name:
                score = len(name)
                if best is None or score > best[0]:
                    best = (score, name, [])
                if best[1] == name:
                    best[2].append({"ref": ref, "value": value})
        if best:
            info.primary, info.board_refs, info.source = best[1], best[2], "board"
    if not info.primary:
        if st in info.names:
            info.primary, info.source = st, "file name"
        elif info.family:
            info.primary, info.source = info.family[0], "title"
        else:
            info.primary, info.source = st, "file name (no part number found in the PDF)"
    gens = [n for n in info.device_names | (set(info.family) & info.names) if info.primary.startswith(n)]
    gens = [g for g in gens if g in info.family] or gens
    info.generic = min(gens, key=len) if gens else info.primary


# ---------------------------------------------------------------------------------------------------------
# board side
# ---------------------------------------------------------------------------------------------------------
#: Values assumed for a switching part that has no datasheet. They are deliberately typical, flagged as
#: assumptions everywhere, and should be replaced by datasheet values (add the PDF) or overrides.
DEFAULTS_NO_DATASHEET = {
    "f_sw": (500e3, "Hz", "typical small buck converter switching frequency"),
    "t_rise": (10e-9, "s", "typical switch-node edge of an integrated-FET buck"),
    "t_fall": (10e-9, "s", "typical switch-node edge of an integrated-FET buck"),
    "i_out_max": (1.0, "A", "typical rating of a small integrated buck"),
}

SWITCH_NODE_MAX_PADS = 6
_IC_REF = re.compile(r"^(U|IC|PS|VR|REG)\d+", re.I)
_INDUCTOR_REF = re.compile(r"^L\d+", re.I)
_GROUND = re.compile(r"^(\/)?(GND|AGND|PGND|DGND|VSS|0V|EARTH|GNDPWR)\b", re.I)


def board_parts(board) -> list[tuple[str, str]]:
    """``(ref, value)`` of every footprint of a board model."""
    return [(f.ref, f.value) for f in board.footprints]


#: Values assumed when a matched datasheet does not state them, by part class.
DEFAULTS_MISSING = {
    "regulator": {
        "t_rise": (10e-9, "s", "switch-node rise time is not stated in the datasheet; typical integrated-FET buck edge"),
        "t_fall": (10e-9, "s", "switch-node fall time is not stated in the datasheet; typical integrated-FET buck edge"),
    },
    "gate_driver": {
        "f_sw": (100e3, "Hz", "a gate driver's PWM frequency is set by the controller, not stated in its datasheet; "
                              "typical discrete-MOSFET synchronous buck frequency"),
    },
}


def part_class(selected_params: set[str]) -> str | None:
    """``regulator`` (states f_sw or v_fb), ``gate_driver`` (peak source/sink currents) or ``None``."""
    if selected_params & {"i_peak_sink", "i_peak_source"}:
        return "gate_driver"
    if selected_params & {"f_sw", "v_fb"}:
        return "regulator"
    return None


def missing_value_defaults(files: list[dict], values: list[dict]) -> list[dict]:
    """Defaults for parameters a matched datasheet does not state (switch-node edges, controller-set f_sw)."""
    out = []
    for f in files:
        part = f["part"]
        have = {v["parameter"] for v in values if v["role"] == "selected" and v["part"] == part
                and v.get("file") in (f["file"], None)}
        have |= {v["parameter"] for v in values if v["role"] == "selected" and v.get("file") == f["file"]
                 and v["part"] == f.get("generic_part")}
        cls = part_class(have)
        refs = [b["ref"] for b in f.get("board_refs") or []]
        for p, (val, unit, why) in DEFAULTS_MISSING.get(cls, {}).items():
            if p in have:
                continue
            out.append({"file": f["file"], "part": part, "ref": ", ".join(refs) or None, "parameter": p, "value": val,
                        "unit": unit, "kind": "missing_in_datasheet", "part_class": cls,
                        "reason": f"{why} ({f['file']})"})
    return out


def missing_datasheet_assumptions(board, matched_refs: set[str], supplied: set[tuple[str, str]] | None = None
                                  ) -> tuple[list[dict], list[dict]]:
    """Assumptions for board ICs without a datasheet, and the list of those parts.

    An IC that shares a small non-ground net (at most ``SWITCH_NODE_MAX_PADS`` pads: IC pin, inductor, diode or
    bootstrap capacitor) with an inductor is a switching candidate - that net is its switch node; it gets one
    assumption per defaulted parameter. Supply rails that merely pass through a filter inductor have many pads
    and do not count. Other ICs get one informational assumption each.
    """
    pads_per_net: dict[str, int] = {}
    for f in board.footprints:
        for p in f.pads:
            if p.net:
                pads_per_net[p.net] = pads_per_net.get(p.net, 0) + 1
    inductor_nets: dict[str, str] = {}
    for f in board.footprints:
        if _INDUCTOR_REF.match(f.ref):
            for p in f.pads:
                if p.net and not _GROUND.match(p.net.split("/")[-1]) and \
                        pads_per_net.get(p.net, 0) <= SWITCH_NODE_MAX_PADS:
                    inductor_nets.setdefault(p.net, f.ref)
    assumptions: list[dict] = []
    parts: list[dict] = []
    for f in sorted(board.footprints, key=lambda f: _natural(f.ref)):
        if not _IC_REF.match(f.ref) or f.ref in matched_refs:
            continue
        nets = sorted({p.net for p in f.pads if p.net in inductor_nets})
        switching = bool(nets)
        value = normalise_value(f.value) or f.value
        entry = {"ref": f.ref, "value": f.value, "part": value, "switching_candidate": switching,
                 "evidence": (f"net {nets[0]} ({pads_per_net[nets[0]]} pads) joins it to inductor "
                              f"{inductor_nets[nets[0]]}: likely switch node" if switching else
                              "no switch-node-like net shared with an inductor")}
        parts.append(entry)
        if switching:
            for p, (v, unit, why) in DEFAULTS_NO_DATASHEET.items():
                if supplied and (value, p) in supplied:
                    continue  # the user gave this value in the overrides file
                assumptions.append({
                    "field": f"{f.ref} {value}: {p}", "value": v, "unit": unit, "category": "datasheet",
                    "ref": f.ref, "part": value, "parameter": p,
                    "reason": f"no datasheet for {value} ({f.ref}, {entry['evidence']}); default {p} used "
                              f"({why}). Add its datasheet PDF or an override to replace it."})
        else:
            assumptions.append({
                "field": f"{f.ref} {value}", "value": None, "unit": "", "category": "datasheet",
                "ref": f.ref, "part": value, "parameter": None,
                "reason": f"no datasheet for {value} ({f.ref}); not identified as a switching part "
                          f"({entry['evidence']}), so no datasheet values are used for it"})
    return assumptions, parts


def _natural(ref: str):
    m = re.match(r"^([A-Za-z_\-]*)(\d*)", ref)
    return (m.group(1), int(m.group(2)) if m and m.group(2) else 0, ref)


# ---------------------------------------------------------------------------------------------------------
# datasheet pins -> board pads -> nets
# ---------------------------------------------------------------------------------------------------------
def _alnum(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", s.upper())


def _pick_package_column(columns: list[str], footprint, pins: list[dict]) -> tuple[str | None, str]:
    """Which pin-number column of the datasheet applies to this footprint, and how it was decided."""
    if not columns:
        return None, "none"
    if len(columns) == 1:
        return columns[0], "only column"
    hay = _alnum(f"{footprint.lib_id} {footprint.value}")
    for c in sorted(columns, key=len, reverse=True):
        core = _alnum(re.sub(r"\(\d\)", "", c))
        if core and core in hay:
            return c, f"package {c!r} matches footprint {footprint.lib_id or footprint.value!r}"
        # "SOT23-6" vs footprint "SOT-23-6"; "WSON" vs "WSON-8"
        tok = re.match(r"[A-Z]+", core or "")
        if tok and len(tok.group(0)) >= 3 and tok.group(0) in hay and core.rstrip("0123456789") in hay:
            return c, f"package family {tok.group(0)!r} matches footprint {footprint.lib_id or footprint.value!r}"
    pads = {p.number for p in footprint.pads if p.number}
    fits = [c for c in columns if {str(p['numbers'].get(c)) for p in pins if p['numbers'].get(c, '').isdigit()} <= pads]
    if len(fits) == 1:
        return fits[0], "only column whose pin numbers exist on the footprint"
    return columns[0], "first column (package not identified; check)"


def board_pin_map(board, files: list[dict], pins: list[dict]) -> list[dict]:
    """Nets of the datasheet pins of every board part matched to a datasheet.

    Each entry: ``{ref, part, file, page, pin, name, type, net, package_column, column_choice, check}``.
    ``check`` flags a ground pin on a non-ground net (or the reverse), which points to a wrong package column
    or an unusual connection worth a look.
    """
    by_ref = {f.ref: f for f in board.footprints}
    out: list[dict] = []
    for fr in files:
        fpins = [p for p in pins if p["file"] == fr["file"]]
        if not fpins:
            continue
        cols = []
        for p in fpins:
            for c in (p.get("numbers") or {}):
                if c not in cols:
                    cols.append(c)
        for b in fr.get("board_refs") or []:
            fp = by_ref.get(b["ref"])
            if fp is None:
                continue
            col, why = _pick_package_column(cols, fp, fpins)
            nets: dict[str, str] = {}
            for pad in fp.pads:
                if pad.number and pad.number not in nets:
                    nets[pad.number] = pad.net
            for p in fpins:
                num = str((p.get("numbers") or {}).get(col, "") if col else (p.get("pin") or "")).strip()
                if not num or num not in nets:
                    continue
                net = nets[num]
                gnd_pin = bool(re.fullmatch(r"(P|A|D|S)?GND\d*|VSS|EP|PAD|GROUND", _alnum(p["name"])))
                gnd_net = bool(net) and bool(_GROUND.match(net.split("/")[-1]))
                check = None
                if gnd_pin and net and not gnd_net:
                    check = f"ground pin {p['name']} is on net {net!r}"
                elif gnd_net and not gnd_pin and p["name"].upper() not in ("EN", "SHDN", "MODE", "SYNC", "PG", "NC"):
                    check = f"pin {p['name']} is tied to ground net {net!r}"
                out.append({"ref": b["ref"], "part": fr["part"], "file": fr["file"], "page": p["page"], "pin": num,
                            "name": p["name"], "type": p.get("type"), "net": net or None, "package_column": col,
                            "column_choice": why, "check": check})
    return out
