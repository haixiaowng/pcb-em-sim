"""Unit-aware number parsing for datasheet text.

Datasheets write numbers with SI prefixes (``700 kHz``, ``15-ns``, ``1.4-A``, ``600 mA``, ``28 µA``), Unicode
minus signs (``−0.3``, ``–40``) and footnote markers (``38.9(3)``). Everything here converts to SI base units
(Hz, s, A, V) so values from different pages and formats compare directly.
"""
from __future__ import annotations

import re

#: SI prefix multipliers as they appear in datasheets (``u`` is the ASCII stand-in for ``µ``).
PREFIX = {"": 1.0, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "m": 1e-3, "µ": 1e-6, "μ": 1e-6, "u": 1e-6,
          "n": 1e-9, "p": 1e-12}

#: Base units the extractor understands, with their physical dimension.
BASE_UNITS = {"Hz": "Hz", "s": "s", "A": "A", "V": "V"}

_UNIT_RE = re.compile(r"^(?P<prefix>[kKMGmµμunp]?)(?P<base>Hz|V|A|s)$")
_MINUS = "−–—‒"  # − – — ‒
NUMBER_RE = re.compile(r"^[" + _MINUS + r"+\-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:[.,]\d+)?(?:\(\d\))?%?$")
_THOUSANDS = re.compile(r"^[" + _MINUS + r"+\-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")


def num_float(s: str) -> float:
    """``float()`` for a matched number: any Unicode minus/dash, thousands separators ("1,200") removed."""
    t = s.strip()
    for ch in _MINUS:
        t = t.replace(ch, "-")
    return float(t.replace(",", ""))
_NUM_CORE = re.compile(r"[" + _MINUS + r"+\-]?\d+(?:\.\d+)?")


def parse_unit(token: str) -> tuple[float, str] | None:
    """``'kHz'`` -> ``(1e3, 'Hz')``; ``'mA'`` -> ``(1e-3, 'A')``; anything else -> ``None``.

    Bare prefixed seconds such as ``ms`` are accepted; ``m`` alone (metres) and ``°C`` are not units here.
    """
    t = token.strip().rstrip(".,;:)")
    if t in ("sec",):
        return 1.0, "s"
    m = _UNIT_RE.match(t)
    if not m:
        return None
    return PREFIX[m.group("prefix")], BASE_UNITS[m.group("base")]


def parse_number(token: str) -> float | None:
    """Parse a table/text number: handles Unicode minus, decimal comma, footnote ``(1)``; ``None`` if not a number.

    Percentages and bare dashes return ``None`` (they are not values of the canonical parameters).
    """
    t = token.strip()
    if not t or t.endswith("%") or not NUMBER_RE.match(t):
        return None
    t = re.sub(r"\(\d\)$", "", t)
    if _THOUSANDS.match(t):
        t = t.replace(",", "")  # "1,200" is twelve hundred, not 1.2
    for ch in _MINUS:
        t = t.replace(ch, "-")
    t = t.replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def to_si(number: float, unit_token: str) -> tuple[float, str] | None:
    """Convert ``number`` given in ``unit_token`` to SI: ``to_si(700, 'kHz') == (700e3, 'Hz')``."""
    u = parse_unit(unit_token)
    if u is None:
        return None
    return number * u[0], u[1]


def fmt_si(value: float, unit: str) -> str:
    """Engineering formatting for logs and tables: ``fmt_si(7e5, 'Hz') == '700 kHz'``."""
    if value == 0:
        return f"0 {unit}"
    for p, f in (("G", 1e9), ("M", 1e6), ("k", 1e3), ("", 1.0), ("m", 1e-3), ("µ", 1e-6), ("n", 1e-9), ("p", 1e-12)):
        if abs(value) >= f * 0.9995:
            return f"{value / f:.4g} {p}{unit}"
    return f"{value:.4g} {unit}"


def same_value(a: float, b: float, rel: float = 0.02) -> bool:
    """True when two SI values agree within ``rel`` (relative to the larger magnitude)."""
    scale = max(abs(a), abs(b))
    return scale == 0 or abs(a - b) <= rel * scale


#: Regex fragment for a quantity in running text: number, optional hyphen ("15-ns"), unit.
QUANTITY_RE = re.compile(
    r"(?<![\w.])(?P<num>[" + _MINUS + r"\-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s?-?\s?(?P<unit>[kKMGmµμunp]?(?:Hz|V|A|s))(?![A-Za-z0-9])")
