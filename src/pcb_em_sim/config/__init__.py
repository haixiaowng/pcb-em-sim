"""Configuration: finding thresholds and assumption defaults (``thresholds.yaml``)."""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

from ..errors import InputFileError

THRESHOLDS_FILE = Path(__file__).with_name("thresholds.yaml")


def _read(path: Path) -> dict:
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" line {mark.line + 1}" if mark is not None else ""
        raise InputFileError(path, f"YAML parse error{where}: {getattr(e, 'problem', e)}") from None
    except OSError as e:
        raise InputFileError(path, f"cannot read ({e})") from None
    if not isinstance(doc, dict):
        raise InputFileError(path, "expected a mapping with 'thresholds:' and/or 'defaults:'")
    return doc


def load_thresholds(user: str | Path | None = None) -> tuple[dict[str, dict], dict[str, Any], list[str]]:
    """``(thresholds, defaults, notes)``: the packaged file merged with an optional user file.

    A user entry may be a full ``{value, unit, description}`` mapping or a bare number (value only). Unknown
    names are rejected with the list of valid ones (a typo must not silently keep the default)."""
    base = _read(THRESHOLDS_FILE)
    th = copy.deepcopy(base.get("thresholds") or {})
    de = copy.deepcopy(base.get("defaults") or {})
    for v in th.values():
        v["source"] = "default"
    notes: list[str] = []
    if user is not None:
        p = Path(user)
        doc = _read(p)
        for k, v in (doc.get("thresholds") or {}).items():
            if k not in th:
                raise InputFileError(p, f"unknown threshold {k!r}", "valid names: " + ", ".join(sorted(th)))
            val = v.get("value") if isinstance(v, dict) else v
            if isinstance(val, str):          # YAML 1.1 reads 2.0e6 (no sign in the exponent) as a string
                try:
                    val = float(val)
                except ValueError:
                    pass
            if not isinstance(val, (int, float)) or isinstance(val, bool):
                raise InputFileError(p, f"threshold {k!r}: value {val!r} is not a number")
            th[k]["value"] = float(val)
            th[k]["source"] = "user"
            notes.append(f"threshold {k} = {val} {th[k]['unit']} from {p.name}")
        for k, v in (doc.get("defaults") or {}).items():
            if k not in de:
                raise InputFileError(p, f"unknown default {k!r}", "valid names: " + ", ".join(sorted(de)))
            de[k] = v
            de.setdefault("_user_keys", []).append(k)
            notes.append(f"default {k} = {v} from {p.name}")
    return th, de, notes
