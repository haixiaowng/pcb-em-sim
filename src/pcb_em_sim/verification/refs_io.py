"""Readers for external reference files (interfaces.md section 7, report "Reference-result file format").

Two formats are accepted for each kind of file:

* **Scalars** - ``<id>.csv`` with the header
  ``benchmark_id,quantity,unit,value,x,y,z,source,solver,solver_version,mesh_info`` (coordinates blank for global
  quantities), or ``<id>.txt``, a COMSOL *table export*: ``%`` header lines, the last of which names the columns as
  ``quantity (unit)``, then whitespace-separated value rows.
* **Field maps** - ``<id>_<field>.csv`` with the header ``x,y,z,<f>x,<f>y,<f>z`` (SI), or ``<id>_<field>.txt``, a
  COMSOL *data export*: ``%`` header lines (``% Length unit: m``, ...), the last one like
  ``% x  y  z  mf.Hx (A/m)  mf.Hy (A/m)  mf.Hz (A/m)``, then whitespace-separated rows. Physics prefixes (``mf.``,
  ``ec.``, ``es.``) are stripped; a map that has only a norm column (``mf.normH``) is compared by magnitude.

Values are converted to SI on read (``nH`` -> ``H``, ``mm`` coordinates -> ``m``, ``V/mm`` -> ``V/m``). Every
problem raises :class:`RefFileError` naming the file and line.
"""
from __future__ import annotations

import csv
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ..errors import PcbEmError

SCALAR_HEADER = ["benchmark_id", "quantity", "unit", "value", "x", "y", "z", "source", "solver", "solver_version",
                 "mesh_info"]
SCALAR_HEADER_LINE = ",".join(SCALAR_HEADER)


class RefFileError(PcbEmError):
    """A malformed reference file: ``file:line: what is wrong`` plus what to do."""

    def __init__(self, path: Path | str, line: int | None, msg: str, hint: str = ""):
        self.path, self.line, self.msg = Path(path), line, msg
        loc = f"{path}:{line}" if line else str(path)
        super().__init__(f"{loc}: {msg}" + (f" ({hint})" if hint else ""))


@dataclass
class RefScalar:
    benchmark: str
    quantity: str
    unit: str                      # SI unit after conversion
    value: float
    xyz: tuple | None              # m, or None for global quantities
    source: str = ""
    solver: str = ""
    solver_version: str = ""
    mesh_info: str = ""
    file: str = ""
    line: int = 0


@dataclass
class RefMap:
    benchmark: str
    field: str                     # H, J, E, B ...
    points: np.ndarray             # (n, 3) m
    values: np.ndarray             # (n, 3) vector components, or (n, 1) magnitude only
    unit: str = ""
    magnitude_only: bool = False
    source: str = ""
    solver: str = ""
    file: str = ""
    notes: list = field(default_factory=list)


# ---------------------------------------------------------------------------------------------
# units
# ---------------------------------------------------------------------------------------------
_PREFIX = {"": 1.0, "f": 1e-15, "p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3, "c": 1e-2,
           "k": 1e3, "M": 1e6, "G": 1e9}
_BASES = ["ohm", "Ω", "H", "F", "V", "A", "m", "S", "Hz", "T", "W", "J", "C"]
_ALIASES = {"Ω": "ohm", "Ohm": "ohm", "ohms": "ohm", "": "1", "-": "1", "1": "1", "A/m²": "A/m^2", "m²": "m^2"}


def _split_prefix(tok: str) -> tuple[float, str]:
    tok = _ALIASES.get(tok, tok)
    if tok in _BASES or tok == "1":
        return 1.0, tok
    for b in sorted(_BASES, key=len, reverse=True):
        if tok.endswith(b) and tok[: -len(b)] in _PREFIX:
            return _PREFIX[tok[: -len(b)]], b
    raise ValueError(tok)


def _parse_unit(u: str) -> tuple[float, str]:
    """``'nH/m'`` -> (1e-9, ``'H/m'``); ``'A/mm^2'`` -> (1e6, ``'A/m^2'``). Raises ValueError if unknown."""
    u = (u or "").strip().replace(" ", "").replace("²", "^2").replace("Ω", "ohm")
    u = _ALIASES.get(u, u)
    if u == "1":
        return 1.0, "1"
    num, _, den = u.partition("/")
    f = 1.0
    parts = []
    for tok, sign in ((num, 1), (den, -1)):
        if not tok:
            continue
        powm = re.fullmatch(r"(.+?)\^?([23])?", tok)
        base, pw = powm.group(1), int(powm.group(2) or 1)
        s, b = _split_prefix(base)
        f *= (s ** pw) ** sign
        parts.append(b + (f"^{pw}" if pw > 1 else ""))
    return f, "/".join(parts) if parts else "1"


def to_si(value: float, unit: str, target: str | None) -> tuple[float, str]:
    """Convert ``value`` in ``unit`` to the tool's SI unit ``target`` (or to plain SI when target is None)."""
    f, base = _parse_unit(unit)
    if target is not None:
        ft, tbase = _parse_unit(target)
        if tbase != base:
            raise ValueError(f"unit {unit!r} is not convertible to {target!r}")
        return value * f / ft, target
    return value * f, base


def _num(s: str) -> float:
    """Float, also COMSOL complex ``1.2E-9+3.4E-12i`` (real part)."""
    s = s.strip()
    try:
        return float(s)
    except ValueError:
        m = re.fullmatch(r"([-+]?[\d.]+(?:[eE][-+]?\d+)?)([-+][\d.]+(?:[eE][-+]?\d+)?)[ij]", s)
        if m:
            return float(m.group(1))
        if s.lower() in ("nan", "-nan"):
            return math.nan
        raise


# ---------------------------------------------------------------------------------------------
# scalars
# ---------------------------------------------------------------------------------------------
def read_scalar_csv(path: Path, units: dict | None = None) -> list[RefScalar]:
    """``<id>.csv``. ``units``: {(benchmark, quantity): tool unit} for conversion to the tool's unit."""
    units = units or {}
    lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    rows = [(i + 1, l) for i, l in enumerate(lines) if l.strip() and not l.lstrip().startswith("#")]
    if not rows:
        raise RefFileError(path, None, "file is empty", f"expected the header {SCALAR_HEADER_LINE}")
    n0, head = rows[0]
    cols = [c.strip().lower() for c in next(csv.reader([head]))]
    missing = [c for c in ("benchmark_id", "quantity", "value") if c not in cols]
    if missing:
        raise RefFileError(path, n0, f"header lacks column(s) {', '.join(missing)}",
                           f"expected {SCALAR_HEADER_LINE}")
    out = []
    for n, l in rows[1:]:
        vals = next(csv.reader([l]))
        if len(vals) < len(cols):
            vals += [""] * (len(cols) - len(vals))
        d = {c: v.strip() for c, v in zip(cols, vals)}
        try:
            v = _num(d["value"])
        except ValueError:
            raise RefFileError(path, n, f"value {d['value']!r} is not a number") from None
        if not math.isfinite(v):
            raise RefFileError(path, n, f"value {d['value']!r} is not finite")
        bid, q = d["benchmark_id"], d["quantity"]
        if not bid or not q:
            raise RefFileError(path, n, "benchmark_id and quantity must not be empty")
        unit = d.get("unit", "") or "1"
        try:
            v, unit = to_si(v, unit, units.get((bid, q)))
        except ValueError as e:
            raise RefFileError(path, n, f"unit {unit!r}: {e}", "use SI units, e.g. ohm, H, F/m, V/m, A/m") from None
        xyz = None
        if any(d.get(k) for k in ("x", "y", "z")):
            try:
                xyz = tuple(float(d.get(k) or 0.0) for k in ("x", "y", "z"))
            except ValueError:
                raise RefFileError(path, n, "x, y, z must be numbers in m (or blank)") from None
        out.append(RefScalar(bid, q, unit, v, xyz, d.get("source", ""), d.get("solver", ""),
                             d.get("solver_version", ""), d.get("mesh_info", ""), str(path), n))
    return out


_COL = re.compile(r"([^\s(]+(?:\s+[^\s(]+)*?)\s*\(([^)]*)\)|(\S+)")


def _columns(line: str) -> list[tuple[str, str]]:
    """``'% Z0 (ohm)    eeff (1)'`` -> [('Z0', 'ohm'), ('eeff', '1')]; ``'% x  y  mf.Hx (A/m)'`` ->
    [('x', ''), ('y', ''), ('mf.Hx', 'A/m')]. Names without units must not contain blanks."""
    body = line.lstrip("%").strip()
    out = []
    for m in re.finditer(r"(\S+)(?:\s*\(([^)]*)\))?", body):
        out.append((m.group(1), (m.group(2) or "").strip()))
    return out


def _comsol_header(path: Path) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    lines = Path(path).read_text(encoding="utf-8-sig", errors="replace").splitlines()
    head = [(i + 1, l) for i, l in enumerate(lines) if l.lstrip().startswith("%")]
    body = [(i + 1, l) for i, l in enumerate(lines) if l.strip() and not l.lstrip().startswith("%")]
    return head, body


def _meta(head: list[tuple[int, str]]) -> dict:
    meta = {}
    for _, l in head:
        m = re.match(r"%\s*([A-Za-z][A-Za-z ]*?):\s+(.*)$", l)
        if m:
            meta[m.group(1).strip().lower()] = m.group(2).strip()
    return meta


def strip_prefix(name: str) -> str:
    """``mf.Hx`` -> ``Hx``; ``comp1.es.normE`` -> ``normE``."""
    return name.split(".")[-1]


def is_comsol_data_export(path: Path) -> bool:
    """True for a COMSOL data export (map), False for a table export (scalars)."""
    head, _ = _comsol_header(path)
    meta = _meta(head)
    if "nodes" in meta or "dimension" in meta or "length unit" in meta:
        return True
    if head:
        names = [strip_prefix(n).lower() for n, _ in _columns(head[-1][1])]
        return len(names) >= 3 and names[:2] == ["x", "y"]
    return False


def read_comsol_table(path: Path, benchmark: str, units: dict | None = None,
                      known: set | None = None) -> list[RefScalar]:
    """COMSOL table export (``Global Evaluation`` etc.): the last ``%`` line names the columns ``quantity (unit)``.
    If several value rows exist, the last row is used (e.g. the finest mesh of a refinement sweep). Column names are
    matched to tool quantities as written, then without the physics prefix (``es.Z0`` -> ``Z0``)."""
    units = units or {}
    head, body = _comsol_header(path)
    if not head:
        raise RefFileError(path, 1, "no '%' header lines: not a COMSOL table export",
                           "export the table with headers, or write the CSV format")
    hn, hl = head[-1]
    cols = _columns(hl)
    if not body:
        raise RefFileError(path, hn, "header but no value rows")
    rows = []
    for n, l in body:
        toks = l.split()
        if len(toks) != len(cols):
            raise RefFileError(path, n, f"{len(toks)} values but the header (line {hn}) names {len(cols)} columns",
                               "each column header must be 'name (unit)' with no blanks in the name")
        try:
            rows.append((n, [_num(t) for t in toks]))
        except ValueError as e:
            raise RefFileError(path, n, f"not a number: {e}") from None
    n, vals = rows[-1]
    meta = _meta(head)
    solver = meta.get("version", "COMSOL")
    out = []
    for (name, unit), v in zip(cols, vals):
        q = name
        if known is not None and q not in known and strip_prefix(q) in known:
            q = strip_prefix(q)
        try:
            v, u = to_si(v, unit or "1", units.get((benchmark, q)))
        except ValueError as e:
            raise RefFileError(path, hn, f"column {name!r}: {e}") from None
        out.append(RefScalar(benchmark, q, u, v, None, f"COMSOL table export {Path(path).name}",
                             solver.split()[0] if solver else "COMSOL", " ".join(solver.split()[1:]),
                             meta.get("model", ""), str(path), n))
    return out


# ---------------------------------------------------------------------------------------------
# maps
# ---------------------------------------------------------------------------------------------
def _field_cols(names: list[str], path: Path, line: int) -> tuple[str, list[int], bool]:
    """Indices of the x/y/z components of the field (or a single norm column)."""
    comps = {}
    norm = None
    fname = None
    for i, n in enumerate(names):
        s = strip_prefix(n)
        low = s.lower()
        if low in ("x", "y", "z"):
            continue
        if low.startswith("norm") and len(s) > 4:
            norm, fname = i, s[4:]
            continue
        if low.endswith("_im") or low.endswith("im)"):
            continue
        if len(s) >= 2 and s[-1].lower() in "xyz":
            comps[s[-1].lower()] = i
            fname = fname or s[:-1]
    if len(comps) >= 2:
        return fname or "F", [comps.get(c, -1) for c in "xyz"], False
    if norm is not None:
        return fname, [norm], True
    raise RefFileError(path, line, f"no field component columns in {names}",
                       "expected e.g. 'x,y,z,Hx,Hy,Hz' or COMSOL 'mf.Hx (A/m) mf.Hy (A/m) mf.Hz (A/m)'")


def _assemble(path, bid, fld, pts, vals, cols, mag, unit, notes, source, solver):
    pts = np.asarray(pts, float)
    if pts.shape[1] == 2:
        pts = np.column_stack([pts, np.zeros(len(pts))])
        notes.append("2D export: z = 0")
    if mag:
        v = np.asarray(vals, float)[:, cols[0]:cols[0] + 1]
    else:
        arr = np.asarray(vals, float)
        v = np.column_stack([arr[:, c] if c >= 0 else np.zeros(len(arr)) for c in cols])
    return RefMap(bid, fld, pts, v, unit, mag, source, solver, str(path), notes)


def read_map_csv(path: Path, benchmark: str, field: str | None = None, unit: str | None = None) -> RefMap:
    """``<id>_<field>.csv``: header ``x,y,z,<f>x,<f>y,<f>z`` (SI; extra columns such as ``Hx_im`` are ignored)."""
    lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    rows = [(i + 1, l) for i, l in enumerate(lines) if l.strip() and not l.lstrip().startswith("#")]
    if not rows:
        raise RefFileError(path, None, "file is empty", "expected the header x,y,z,Fx,Fy,Fz")
    n0, head = rows[0]
    names = [c.strip() for c in head.split(",")]
    low = [c.lower() for c in names]
    if low[:3] != ["x", "y", "z"]:
        raise RefFileError(path, n0, f"header starts with {names[:3]}, expected x,y,z",
                           "field-map CSV header: x,y,z,<f>x,<f>y,<f>z in SI units")
    fld, cols, mag = _field_cols(names, path, n0)
    pts, vals = [], []
    for n, l in rows[1:]:
        t = l.split(",")
        if len(t) != len(names):
            raise RefFileError(path, n, f"{len(t)} values, header has {len(names)} columns")
        try:
            v = [_num(x) for x in t]
        except ValueError as e:
            raise RefFileError(path, n, f"not a number: {e}") from None
        pts.append(v[:3])
        vals.append(v)
    if not pts:
        raise RefFileError(path, n0, "no data rows")
    return _assemble(path, benchmark, field or fld, pts, vals, cols, mag, unit or "", [], f"CSV map {Path(path).name}",
                     "")


def read_comsol_map(path: Path, benchmark: str, field: str | None = None, unit_target: str | None = None) -> RefMap:
    """COMSOL data export (``% x y z mf.Hx (A/m) ...``); coordinates scaled from ``% Length unit``, field values to
    SI. Without a parsable column header, the columns are taken as x, y[, z] (``% Dimension``) then the components."""
    head, body = _comsol_header(path)
    if not head:
        raise RefFileError(path, 1, "no '%' header lines: not a COMSOL data export")
    meta = _meta(head)
    lu = meta.get("length unit", "m")
    try:
        lscale, lb = _parse_unit(lu)
        if lb != "m":
            raise ValueError(lu)
    except ValueError:
        raise RefFileError(path, next(n for n, l in head if "ength unit" in l), f"length unit {lu!r} not understood")
    hn, hl = head[-1]
    cols = _columns(hl)
    names = [c for c, _ in cols]
    if not body:
        raise RefFileError(path, hn, "header but no data rows")
    notes = []
    low = [strip_prefix(n).lower() for n in names]
    header_ok = len(names) >= 4 and low[:2] == ["x", "y"]
    ncol = len(names) if header_ok else len(body[0][1].split())
    if len(names) != ncol:
        dim = int(meta.get("dimension", "3") or 3)
        if ncol - dim not in (1, 3):
            raise RefFileError(path, hn, f"{ncol} data columns but the header names {len(names)}",
                               "export with 'Include header' on and expressions without blanks")
        comps = ["Fx", "Fy", "Fz"][: ncol - dim] if ncol - dim == 3 else ["normF"]
        names = ["x", "y", "z"][:dim] + comps
        cols = [(n, "") for n in names]
        notes.append(f"column header not parsable; assumed {', '.join(names)}")
    dimc = sum(1 for n in names if strip_prefix(n).lower() in ("x", "y", "z"))
    fld, fcols, mag = _field_cols(names, path, hn)
    units = [u for (n, u), i in zip(cols, range(len(cols))) if i in fcols]
    vscale, vunit = 1.0, unit_target or ""
    if units and units[0]:
        try:
            vscale = to_si(1.0, units[0], unit_target)[0]
            vunit = unit_target or _parse_unit(units[0])[1]
        except ValueError as e:
            raise RefFileError(path, hn, f"field unit {units[0]!r}: {e}") from None
    pts, vals = [], []
    for n, l in body:
        t = l.split()
        if len(t) != ncol:
            raise RefFileError(path, n, f"{len(t)} values, expected {ncol}")
        try:
            v = [_num(x) for x in t]
        except ValueError as e:
            raise RefFileError(path, n, f"not a number: {e}") from None
        pts.append([c * lscale for c in v[:dimc]])
        vals.append([x * vscale for x in v])
    solver = meta.get("version", "COMSOL")
    return _assemble(path, benchmark, field or fld, pts, vals, fcols, mag, vunit, notes,
                     f"COMSOL data export {Path(path).name}", solver)


# ---------------------------------------------------------------------------------------------
# folder
# ---------------------------------------------------------------------------------------------
@dataclass
class RefSet:
    scalars: list = field(default_factory=list)
    maps: list = field(default_factory=list)
    errors: list = field(default_factory=list)       # RefFileError
    ignored: list = field(default_factory=list)      # (file, reason)


def split_name(stem: str, ids: list[str]) -> tuple[str | None, str | None]:
    """``V8b_H`` -> ('V8b', 'H'); ``V2`` -> ('V2', None); the longest known id that prefixes the stem wins."""
    for bid in sorted(ids, key=len, reverse=True):
        if stem == bid:
            return bid, None
        if stem.startswith(bid + "_"):
            return bid, stem[len(bid) + 1:]
    m = re.fullmatch(r"(V\d+[a-z]?)(?:_(\w+))?", stem)
    return (m.group(1), m.group(2)) if m else (None, None)


def load_refs(folder: Path, ids: list[str], units: dict | None = None, known: dict | None = None) -> RefSet:
    """Read every ``*.csv`` / ``*.txt`` in ``folder`` (non-recursive; a ``refs/`` subfolder is used if the folder
    itself has none). ``ids``: benchmark ids the results know; ``known``: {benchmark: set(quantities)}."""
    folder = Path(folder)
    if not folder.is_dir():
        raise PcbEmError(f"--refs {folder}: not a folder")
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() in (".csv", ".txt") and p.is_file())
    if not files and (folder / "refs").is_dir():
        files = sorted(p for p in (folder / "refs").iterdir() if p.suffix.lower() in (".csv", ".txt"))
    rs = RefSet()
    for p in files:
        try:
            first = next((l for l in p.read_text(encoding="utf-8-sig", errors="replace").splitlines() if l.strip()),
                         "")
            bid, fld = split_name(p.stem, ids)
            if p.suffix.lower() == ".csv":
                low = first.lower().replace(" ", "")
                if low.startswith("benchmark_id"):
                    rs.scalars += read_scalar_csv(p, units)
                elif low.startswith("x,y"):
                    if bid is None:
                        raise RefFileError(p, None, "cannot tell the benchmark id from the file name",
                                           "name maps <id>_<field>.csv, e.g. V8b_H.csv")
                    rs.maps.append(read_map_csv(p, bid, fld))
                else:
                    raise RefFileError(p, 1, f"unknown CSV header {first[:60]!r}",
                                       f"scalars: {SCALAR_HEADER_LINE}; maps: x,y,z,Fx,Fy,Fz")
            else:
                if bid is None:
                    rs.ignored.append((str(p), "file name is not <benchmark id>[_<field>].txt"))
                    continue
                if is_comsol_data_export(p):
                    rs.maps.append(read_comsol_map(p, bid, fld))
                else:
                    rs.scalars += read_comsol_table(p, bid, units, (known or {}).get(bid))
        except RefFileError as e:
            rs.errors.append(e)
        except (OSError, UnicodeError) as e:
            rs.errors.append(RefFileError(p, None, f"cannot read: {e}"))
    return rs
