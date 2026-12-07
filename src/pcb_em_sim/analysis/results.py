"""Result registry and field-map files of a run (``results.json``, ``maps/``)."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

import numpy as np

from .runfolder import atomic_write_json

PROV_KEYS = ("tier", "method", "solver", "solver_version", "mesh", "dofs", "frequency_hz", "boundary_conditions",
             "convergence", "entities")


def _clean(o: Any) -> Any:
    """JSON-safe copy: numpy scalars/arrays to Python, NaN/inf to None, tuples to lists."""
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, np.ndarray):
        return _clean(o.tolist())
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return f if math.isfinite(f) else None
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, Path):
        return str(o)
    if isinstance(o, complex):
        return {"re": o.real, "im": o.imag}
    return o


def normalise_provenance(prov: dict | None, tier: int) -> dict:
    p = dict(prov or {})
    p.setdefault("tier", tier)
    for k in PROV_KEYS:
        p.setdefault(k, None if k != "entities" else [])
    if p.get("boundary_conditions") is None:
        p["boundary_conditions"] = "n/a (closed form)" if tier == 0 else "see method"
    return _clean(p)


def slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.:|+-]+", "_", s).strip("_")


class Results:
    """Ordered registry of result records with unique ids."""

    def __init__(self) -> None:
        self.items: list[dict] = []
        self._ids: set[str] = set()

    def add(self, rid: str, quantity: str, value: float, unit: str, provenance: dict, *, tier: int | None = None,
            nets: list[str] | None = None, location: dict | None = None, **extra: Any) -> str:
        tier = int(provenance.get("tier", 0) if tier is None else tier)
        base = slug(rid)
        rid, k = base, 2
        while rid in self._ids:
            rid = f"{base}#{k}"
            k += 1
        self._ids.add(rid)
        rec = {"id": rid, "quantity": quantity, "value": float(value), "unit": unit, "tier": tier,
               "nets": list(nets or []), "location": _clean(location) if location else None,
               "provenance": normalise_provenance(provenance, tier)}
        rec.update(_clean(extra))
        self.items.append(rec)
        return rid

    def get(self, rid: str) -> dict:
        return next(r for r in self.items if r["id"] == rid)

    def by_quantity(self, q: str) -> list[dict]:
        return [r for r in self.items if r["quantity"] == q]


def loc(x: float, y: float, layer: str | None, bbox: list[float] | None = None) -> dict:
    return {"x_m": float(x), "y_m": float(y), "layer": layer,
            "bbox_m": [float(v) for v in bbox] if bbox is not None else None}


class MapGrid:
    """Regular grid over the board: cell centres x0 + i dx, y0 + j dy (board frame, metres)."""

    def __init__(self, bbox, step: float):
        x0, y0, x1, y1 = bbox
        self.step = step
        self.nx = max(2, int(math.ceil((x1 - x0) / step)) + 1)
        self.ny = max(2, int(math.ceil((y1 - y0) / step)) + 1)
        self.x0, self.y0 = x0, y0
        xs = x0 + step * np.arange(self.nx)
        ys = y0 + step * np.arange(self.ny)
        X, Y = np.meshgrid(xs, ys)
        self.pts = np.column_stack([X.ravel(), Y.ravel()])

    def subset(self, bbox) -> np.ndarray:
        x0, y0, x1, y1 = bbox
        p = self.pts
        return np.flatnonzero((p[:, 0] >= x0) & (p[:, 0] <= x1) & (p[:, 1] >= y0) & (p[:, 1] <= y1))

    def empty(self) -> np.ndarray:
        return np.full(self.nx * self.ny, np.nan)


def write_map(path: Path, *, mid: str, quantity: str, unit: str, layer: str | None, x0: float, y0: float,
              dx: float, dy: float, nx: int, ny: int, values: np.ndarray, height_m: float | None = None,
              description: str = "", signed: bool = False, extra: dict | None = None) -> dict:
    """Write a map JSON (``pcbem.map/1``: row-major, y outer / x inner, ``null`` = no copper / not computed) and
    return its ``field_maps`` entry fields (min, max over the finite values)."""
    v = np.asarray(values, float).reshape(ny, nx)
    fin = v[np.isfinite(v)]
    vmin = float(fin.min()) if fin.size else 0.0
    vmax = float(fin.max()) if fin.size else 0.0
    sig = max(abs(vmin), abs(vmax), 1e-300)
    q = np.where(np.isfinite(v), np.round(v / sig, 5) * sig, np.nan)
    doc = {"schema": "pcbem.map/1", "id": mid, "quantity": quantity, "unit": unit, "layer": layer,
           "x0": x0, "y0": y0, "dx": dx, "dy": dy, "nx": nx, "ny": ny, "height_m": height_m,
           "description": description, "signed": signed, "min": vmin, "max": vmax,
           "values": [[None if not math.isfinite(a) else float(f"{a:.6g}") for a in row] for row in q]}
    if extra:
        doc.update(_clean(extra))
    atomic_write_json(path, doc)
    return {"min": vmin, "max": vmax}


def read_map(path: Path) -> dict:
    doc = json.loads(Path(path).read_text())
    doc["array"] = np.array([[np.nan if a is None else a for a in row] for row in doc["values"]], float)
    return doc
