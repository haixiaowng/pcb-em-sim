"""``datasheet_overrides.yaml``: values for the user to confirm, and confirmed / overridden values read back.

Format (docs/design/interfaces.md section 4)::

    overrides:
      - {file: lmr16006.pdf, part: LMR16006X, parameter: f_sw, value: 700e3, unit: Hz, status: confirmed}
      - {file: lmr16006.pdf, part: LMR16006X, parameter: f_sw, value: 2.1e6, unit: Hz, status: overridden}

The tool writes every *selected* value whose confidence is below the threshold with ``status: needs_review``
(plus page, confidence and the matched text as context); the user changes the status to ``confirmed`` (keep the
value) or ``overridden`` (with a new ``value``). Entries with any other status are ignored when read back.
``value`` may be a number in SI units or a string with a unit (``"700 kHz"``).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..errors import InputFileError
from .units import QUANTITY_RE, fmt_si, num_float, to_si
from .vocab import CANONICAL

APPLY_STATUSES = ("confirmed", "overridden")
_UNITS = {"Hz", "s", "A", "V"}


def _parse_value(v: Any, unit: str, where: str, path: Path) -> float:
    """Value of an override in SI units; a string with a unit must have the parameter's dimension (``unit``)."""
    if isinstance(v, bool) or v is None:
        raise InputFileError(path, f"{where}: 'value' must be a number (SI units) or a string like '700 kHz'")
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    try:
        return float(s)
    except ValueError:
        pass
    m = QUANTITY_RE.fullmatch(s) or QUANTITY_RE.search(s)
    if m:
        try:
            conv = to_si(num_float(m.group("num")), m.group("unit"))
        except ValueError:
            conv = None
        if conv and conv[1] != unit:
            raise InputFileError(path, f"{where}: value {v!r} is in {conv[1]}, but this parameter is in {unit}")
        if conv:
            return conv[0]
    raise InputFileError(path, f"{where}: cannot read value {v!r}",
                         "write a number in SI units (700e3) or a quantity with a unit ('700 kHz')")


def param_unit(parameter: str) -> str:
    """SI unit of a canonical parameter (``f_sw`` -> ``Hz``, ``v_in_min`` -> ``V``)."""
    from .vocab import SPEC_BY_NAME
    base = parameter[:-4] if parameter.endswith(("_min", "_max")) and parameter[:-4] in SPEC_BY_NAME else parameter
    return SPEC_BY_NAME[base].dim


def read_overrides(path: str | Path) -> list[dict]:
    """Read and validate an overrides file; returns the entries with status confirmed/overridden."""
    import yaml

    path = Path(path)
    if not path.exists():
        raise InputFileError(path, "overrides file not found")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f"line {mark.line + 1}, column {mark.column + 1}: " if mark else ""
        raise InputFileError(path, f"{where}invalid YAML ({getattr(e, 'problem', e)})") from e
    if not isinstance(data, dict) or not isinstance(data.get("overrides", []), list):
        raise InputFileError(path, "expected a mapping with a list 'overrides:' at the top level")
    out = []
    for i, e in enumerate(data.get("overrides") or []):
        where = f"overrides[{i}]"
        if not isinstance(e, dict):
            raise InputFileError(path, f"{where}: each entry must be a mapping {{file, part, parameter, value, unit, status}}")
        status = str(e.get("status", "")).strip()
        if status not in APPLY_STATUSES:
            continue
        if not e.get("parameter"):
            raise InputFileError(path, f"{where}: missing 'parameter'")
        if not e.get("file") and not e.get("part"):
            raise InputFileError(path, f"{where}: needs 'file' (the datasheet) or, for a part without a datasheet, "
                                       "'part' (and optionally 'ref')")
        if e["parameter"] not in CANONICAL:
            raise InputFileError(path, f"{where}: unknown parameter {e['parameter']!r}",
                                 "use one of " + ", ".join(CANONICAL))
        unit = e.get("unit")
        expected = param_unit(e["parameter"])
        if unit is not None and unit not in _UNITS:
            raise InputFileError(path, f"{where}: unit {unit!r} is not an SI base unit (Hz, s, A, V)",
                                 "give the value in SI units, e.g. value: 700e3, unit: Hz")
        if unit is not None and unit != expected:
            raise InputFileError(path, f"{where}: {e['parameter']} is in {expected}, not {unit}")
        unit = expected
        if "value" not in e and status == "overridden":
            raise InputFileError(path, f"{where}: status 'overridden' needs a 'value'")
        val = _parse_value(e["value"], expected, where, path) if "value" in e else None
        out.append({"file": Path(str(e["file"])).name if e.get("file") else None,
                    "part": str(e.get("part") or "") or None, "ref": e.get("ref"),
                    "parameter": e["parameter"], "value": val, "unit": unit, "status": status,
                    "note": e.get("note"), "index": i})
    return out


def apply_overrides(values: list[dict], overrides: list[dict], units: dict[str, str]) -> list[str]:
    """Apply confirmed / overridden entries to the selected values in place. Returns log messages.

    The selected value for (file, part, parameter) is updated; it keeps its provenance (file, page, bbox, text)
    and records ``original_value``. An override for a parameter that was not extracted is added as a new
    value with ``method: user`` and no page.
    """
    log = []
    for o in overrides:
        sel = [v for v in values if v["file"] == o["file"] and v["parameter"] == o["parameter"]
               and v["role"] == "selected" and (o["part"] is None or v["part"] == o["part"])] if o["file"] else []
        if not sel and o["part"] and o["file"]:
            sel = [v for v in values if v["file"] == o["file"] and v["parameter"] == o["parameter"]
                   and v["role"] == "selected" and (v["part"].startswith(o["part"]) or o["part"].startswith(v["part"]))]
        if sel:
            v = sel[0]
            if o["status"] == "confirmed":
                if o["value"] is not None and abs(o["value"] - v["value"]) > 1e-9 * max(1.0, abs(v["value"])):
                    v["original_value"] = v["value"]
                    v["value"] = o["value"]
                    v["status"] = "overridden"
                    log.append(f"{o['file']} {v['part']} {o['parameter']}: 'confirmed' with a different value, "
                               f"treated as overridden ({fmt_si(v['original_value'], v['unit'])} -> "
                               f"{fmt_si(v['value'], v['unit'])})")
                else:
                    v["status"] = "confirmed"
                    log.append(f"{o['file']} {v['part']} {o['parameter']}: confirmed {fmt_si(v['value'], v['unit'])}")
            else:
                v["original_value"] = v["value"]
                v["value"] = o["value"]
                v["status"] = "overridden"
                log.append(f"{o['file']} {v['part']} {o['parameter']}: overridden "
                           f"{fmt_si(v['original_value'], v['unit'])} -> {fmt_si(v['value'], v['unit'])}")
            if o.get("note"):
                v["override_note"] = str(o["note"])
            v["override_source"] = "datasheet_overrides.yaml"
        else:
            if o["value"] is None:
                log.append(f"{o['file']} {o['part']} {o['parameter']}: confirmed, but no such value was extracted; ignored")
                continue
            unit = o["unit"] or units.get(o["parameter"], "")
            values.append({
                "part": o["part"] or "", "parameter": o["parameter"], "value": o["value"], "unit": unit,
                "file": o["file"], "page": None, "bbox": None, "text": "user value (no datasheet text)",
                "confidence": 1.0, "method": "user", "status": "overridden", "original_value": None,
                "role": "selected", "variant": None, "column": None, "section": None, "value_bbox": None,
                "notes": ["value supplied in the overrides file; not found in the datasheet" if o["file"] else
                          f"value supplied in the overrides file for {o['part']}" + (f" ({o['ref']})" if o.get("ref") else "")
                          + "; no datasheet"],
                "ref": o.get("ref"),
                "override_note": o.get("note"), "override_source": "datasheet_overrides.yaml"})
            log.append(f"{o['file'] or 'no datasheet'} {o['part']} {o['parameter']}: added from overrides "
                       f"({fmt_si(o['value'], unit)})")
    return log


_HEADER = """\
# pcb-em-sim datasheet overrides (written by `pcb-em-sim datasheets`; read back with --overrides FILE,
# also by `pcb-em-sim analyse --overrides FILE`).
#
# Every entry with status needs_review is a value the extractor found with a confidence below {threshold:g}.
# Check it in the PDF (file, page and the quoted text are given), then set
#   status: confirmed    to accept the value as it is, or
#   status: overridden   and write the correct value (SI units: Hz, s, A, V; or a string like "700 kHz").
# Entries left at needs_review are ignored. Earlier confirmed / overridden entries are kept below.
# Entries with status default are values the tool assumed because no datasheet states them (edges of a regulator,
# the PWM frequency of a gate driver, parts without a datasheet); give the real value with status: overridden.
"""


def _yaml_scalar(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        r = repr(float(v))
        return r if ("e" in r or "." in r) else r + ".0"
    s = str(v)
    if re.fullmatch(r"[A-Za-z0-9_.\-/]+", s) and not re.fullmatch(r"(?i)(yes|no|on|off|true|false|null|~|[-+.\d].*)", s):
        return s
    return json.dumps(s, ensure_ascii=True)  # a valid YAML double-quoted scalar; control characters escaped


def _comment(text: str, width: int = 200) -> str:
    """One YAML comment line: control characters and line breaks removed, long text shortened at a word."""
    t = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text)).strip()
    if len(t) > width:
        t = t[:width].rsplit(" ", 1)[0] + " ..."
    return f"  # {t}"


def write_overrides(path: str | Path, values: list[dict], threshold: float, defaults: list[dict] | None = None) -> int:
    """Write the overrides file: needs-review selected values, already confirmed/overridden ones, and the
    default values the tool had to assume (``status: default``; change to ``overridden`` with the real value).

    Returns the number of entries that need review.
    """
    path = Path(path)
    lines = [_HEADER.format(threshold=threshold), "overrides:"]
    n_review = 0
    entries = [v for v in values if v.get("role") == "selected" and v["status"] in ("needs_review", "confirmed", "overridden")]
    entries.sort(key=lambda v: (v["status"] != "needs_review", v["file"] or "", v["part"] or "",
                                CANONICAL.index(v["parameter"])))
    for v in entries:
        if v["status"] == "needs_review":
            n_review += 1
        d = {"file": v["file"], "part": v["part"], "parameter": v["parameter"], "value": v["value"], "unit": v["unit"],
             "status": v["status"]}
        ctx = {"page": v.get("page"), "confidence": v.get("confidence"), "method": v.get("method"),
               "text": (v.get("text") or "")[:160]}
        if v.get("original_value") is not None:
            ctx["original_value"] = v["original_value"]
        if v.get("override_note"):
            d["note"] = v["override_note"]
        human = fmt_si(v["value"], v["unit"]) if isinstance(v["value"], (int, float)) else str(v["value"])
        lines.append(_comment(f"{v['file']} p.{v.get('page')}: {v['part']} {v['parameter']} = {human}"
                              + (f"  (notes: {'; '.join(v.get('notes') or [])})" if v.get("notes") else "")))
        body = ", ".join(f"{k}: {_yaml_scalar(x)}" for k, x in {**d, **ctx}.items() if x is not None)
        lines.append(f"  - {{{body}}}")
    if defaults:
        lines.append("  # ---- defaults: values no datasheet states; set status: overridden and the real value ----")
        for d in defaults:
            e = {"file": d.get("file"), "part": d["part"], "ref": d.get("ref"), "parameter": d["parameter"],
                 "value": d["value"], "unit": d["unit"], "status": "default"}
            lines.append(_comment(d["reason"]))
            lines.append("  - {" + ", ".join(f"{k}: {_yaml_scalar(x)}" for k, x in e.items() if x is not None) + "}")
    if not entries and not defaults:
        lines[-1] = "overrides: []"
        lines.append("# nothing to review: every selected value reached the confidence threshold")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return n_review
