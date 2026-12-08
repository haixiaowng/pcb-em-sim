"""Compare two run folders (before / after a design change): findings diff, result deltas, field-map differences.

``pcb-em-sim compare RUN_A RUN_B --out DIR`` (docs/design/interfaces.md section 10) writes

* ``DIR/compare.json`` (``schema: "pcbem.compare/1"``),
* ``DIR/maps/diff_<map id>.json`` (signed difference B - A, in the map's SI unit) and
  ``DIR/maps/rel_<map id>.json`` (relative difference 100 (B - A) / |A| in %, only where |A| carries a meaningful
  value), both ``pcbem.map/1`` on run A's grid,
* ``DIR/compare.html`` (self-contained static diff report, :mod:`pcb_em_sim.report.compare_html`).

No physics is computed here: every number is a solver / closed-form value from one of the two ``results.json``
files, or arithmetic on two of them (differences, ratios, the relative L2 norm of a map difference). Run B's maps are
resampled onto run A's grid with a normalised bilinear interpolation (no-data corners dropped; a point needs at least
half of its interpolation weight on valid cells), which is the identity when both runs used the same grid.

Matching rules
--------------
Findings are matched within the same physics and the same result quantity: an identical finding id (ids are stable
between runs of the same board) scores highest; otherwise net overlap (Jaccard) and location proximity (within
``FINDING_MATCH_RADIUS_M``, same layer preferred) decide; pairs are taken greedily by score. A matched pair is
``changed`` when its value moved by at least ``CHANGE_PCT`` %, its severity changed or it moved by more than
``MOVE_TOL_M``; else ``unchanged``. Unmatched A findings are ``removed`` (with run B's value of the same result
when B has one, e.g. now below the threshold), unmatched B findings ``added``.

Results are matched by id first, then by (quantity, nets, scenario, loop) with the nearest location.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
from pathlib import Path
from typing import Any, Iterable

from .. import __version__
from ..errors import PcbEmError

SCHEMA = "pcbem.compare/1"
CHANGE_PCT = 1.0                 # |delta| >= 1 % -> "changed"
MOVE_TOL_M = 0.5e-3              # a finding that moved more than 0.5 mm is "changed"
FINDING_MATCH_RADIUS_M = 15e-3   # nets + location matching radius for findings without an identical id
REL_FLOOR_FRACTION = 0.01        # relative map: only where |A| >= 1 % of max |A| (elsewhere the ratio is noise)
ROBUST_PERCENTILE = 99.5         # colour range of the difference maps (extremes saturate; true min/max kept)

# quantity -> True if a smaller value is better (None: neither, e.g. Z0 has a target)
LOWER_IS_BETTER = {
    "ir_drop": True, "J_max": True, "loop_L": True, "loop_R": True, "H_peak": True, "E_peak": True,
    "E_gap_screen": True, "V_overshoot": True, "T_rise": True, "pdn_Z": True, "Rac_Rdc": True,
    "Z0": None, "Zdiff": None, "eeff": None, "NEXT": None, "FEXT": None, "f_res": None,
}
QUANTITY_ORDER = ["ir_drop", "J_max", "loop_L", "loop_R", "H_peak", "V_overshoot", "E_peak", "E_gap_screen",
                  "T_rise", "pdn_Z", "f_res", "Z0", "Zdiff", "eeff", "NEXT", "FEXT", "Rac_Rdc"]
QUANTITY_LABEL = {
    "ir_drop": "IR drop", "J_max": "peak current density", "loop_L": "loop inductance", "loop_R": "loop resistance",
    "H_peak": "peak |H|", "V_overshoot": "L di/dt overshoot", "E_peak": "peak |E|", "E_gap_screen": "V/gap screen",
    "T_rise": "temperature rise", "pdn_Z": "PDN |Z| max", "f_res": "cavity resonance", "Z0": "Z0", "Zdiff": "Zdiff",
    "eeff": "effective permittivity", "NEXT": "NEXT", "FEXT": "FEXT", "Rac_Rdc": "Rac/Rdc",
}
MAP_LABEL = {"J": "|J|", "V_drop": "IR drop", "H": "|H|", "E": "|E|", "T": "temperature rise"}


# ---------------------------------------------------------------------------------------------------------
# loading
# ---------------------------------------------------------------------------------------------------------
def _read_json(p: Path, what: str) -> Any:
    try:
        return json.loads(Path(p).read_text())
    except FileNotFoundError:
        raise PcbEmError(f"{p}: {what} not found") from None
    except json.JSONDecodeError as ex:
        raise PcbEmError(f"{p}: {what} is not valid JSON (line {ex.lineno}: {ex.msg})") from None


class Run:
    """One finished run folder: results.json, manifest.json and (optionally) board.json."""

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()
        if not self.path.is_dir():
            raise PcbEmError(f"{path}: run folder not found")
        man_p = self.path / "manifest.json"
        self.manifest = _read_json(man_p, "manifest.json") if man_p.exists() else {}
        res_p = self.path / "results.json"
        if not res_p.exists():
            st = self.manifest.get("status", "unknown")
            raise PcbEmError(f"{path}: no results.json (run status: {st}) - only finished runs can be compared; "
                             f"re-run the analysis or pick another run")
        self.results = _read_json(res_p, "results.json")
        if self.results.get("schema") != "pcbem.results/1":
            raise PcbEmError(f"{res_p}: schema {self.results.get('schema')!r}, expected 'pcbem.results/1'")
        bj = self.path / "board.json"
        try:
            self.board = json.loads(bj.read_text()) if bj.exists() else {}
        except Exception:
            self.board = {}
        self.run_id = self.manifest.get("run_id") or self.results.get("run_id") or self.path.name
        self.by_id = {r["id"]: r for r in self.results.get("results") or [] if r.get("id")}

    def summary(self) -> dict:
        m, r = self.manifest, self.results
        b = m.get("board") or {}
        st = m.get("settings") or r.get("settings") or {}
        return {"run_id": self.run_id, "path": str(self.path), "board": b.get("name") or (r.get("board") or {}).get("name"),
                "board_sha256": b.get("sha256"), "board_path": b.get("path"), "created": m.get("created") or r.get("created"),
                "status": m.get("status"), "profile": st.get("profile"), "analyses": st.get("analyses"),
                "stackup": st.get("stackup"), "overrides": st.get("overrides"), "thresholds": st.get("thresholds"),
                "wall_time_s": m.get("wall_time_s"), "tool_version": m.get("tool_version") or r.get("tool_version"),
                "n_findings": len(r.get("findings") or []), "n_results": len(r.get("results") or [])}

    def map_data(self, fm: dict) -> dict:
        return _read_json(self.path / fm["file"], f"field map {fm.get('id')}")


# ---------------------------------------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------------------------------------
def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    v = float(v)
    return v if math.isfinite(v) else None


def delta_pct(a: Any, b: Any) -> float | None:
    """100 (b - a) / |a|; None when either is missing or a == 0."""
    a, b = _num(a), _num(b)
    if a is None or b is None:
        return None
    if a == 0.0:
        return 0.0 if b == 0.0 else None
    return 100.0 * (b - a) / abs(a)


def _loc_xy(loc: dict | None) -> tuple[float, float] | None:
    if not loc:
        return None
    x, y = _num(loc.get("x_m")), _num(loc.get("y_m"))
    return None if x is None or y is None else (x, y)


def _dist(la: dict | None, lb: dict | None) -> float | None:
    a, b = _loc_xy(la), _loc_xy(lb)
    return None if a is None or b is None else math.hypot(a[0] - b[0], a[1] - b[1])


def _jaccard(a: Iterable, b: Iterable) -> float:
    sa, sb = set(a or []), set(b or [])
    if not sa and not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def _quantity_of_finding(f: dict, run: Run) -> str:
    r = run.by_id.get(f.get("result_id") or "")
    if r:
        return str(r.get("quantity"))
    return str(f.get("result_id") or "").split(":")[0]


def _better(quantity: str, d: float | None) -> bool | None:
    lib = LOWER_IS_BETTER.get(quantity)
    if lib is None or d is None or abs(d) < CHANGE_PCT / 10:
        return None
    return (d < 0) == lib


# ---------------------------------------------------------------------------------------------------------
# findings diff
# ---------------------------------------------------------------------------------------------------------
def _finding_side(f: dict) -> dict:
    sug = f.get("suggestion") or {}
    return {"id": f.get("id"), "rank": f.get("rank"), "severity": f.get("severity"), "title": f.get("title"),
            "value": f.get("value"), "unit": f.get("unit"), "result_id": f.get("result_id"),
            "location": f.get("location"), "threshold": f.get("threshold"), "nets": f.get("nets") or [],
            "ratio_to_threshold": f.get("ratio_to_threshold"), "suggestion_action": sug.get("action"),
            "suggestion_text": sug.get("text")}


def _counterpart_result(f: dict, src: Run, other: Run) -> dict | None:
    """The other run's value of a finding's result (same id, else same quantity + nets + scenario, nearest)."""
    r = src.by_id.get(f.get("result_id") or "")
    if r is None:
        return None
    o = other.by_id.get(r["id"])
    if o is None:
        cands = [x for x in other.by_id.values() if x.get("quantity") == r.get("quantity")
                 and set(x.get("nets") or []) == set(r.get("nets") or []) and x.get("scenario") == r.get("scenario")]
        if cands:
            o = min(cands, key=lambda x: _dist(x.get("location"), r.get("location")) or 0.0)
    if o is None:
        return None
    return {"result_id": o["id"], "value": o.get("value"), "unit": o.get("unit"), "location": o.get("location"),
            "delta_pct": delta_pct(r.get("value"), o.get("value"))}


def diff_findings(A: Run, B: Run) -> dict:
    """Match the findings of two runs -> {"added", "removed", "changed", "unchanged"} (lists of entries)."""
    fa = list(A.results.get("findings") or [])
    fb = list(B.results.get("findings") or [])
    qa = [_quantity_of_finding(f, A) for f in fa]
    qb = [_quantity_of_finding(f, B) for f in fb]
    pairs = []
    for i, f in enumerate(fa):
        for j, g in enumerate(fb):
            if f.get("physics") != g.get("physics") or qa[i] != qb[j]:
                continue
            same_id = bool(f.get("id")) and f.get("id") == g.get("id")
            jac = _jaccard(f.get("nets"), g.get("nets"))
            d = _dist(f.get("location"), g.get("location"))
            near = d is not None and d <= FINDING_MATCH_RADIUS_M
            if not same_id and not (near and (jac > 0 or not (f.get("nets") or g.get("nets")))):
                continue
            same_layer = (f.get("location") or {}).get("layer") == (g.get("location") or {}).get("layer")
            score = (3.0 if same_id else 0.0) + 2.0 * jac + (1.0 - d / FINDING_MATCH_RADIUS_M if near else 0.0) \
                + (0.3 if same_layer else 0.0)
            by = (["id"] if same_id else []) + (["nets"] if jac > 0 else []) + (["location"] if near else []) \
                + (["layer"] if same_layer else [])
            pairs.append((score, i, j, by, d))
    pairs.sort(key=lambda p: (-p[0], p[1], p[2]))
    used_a, used_b, matched = set(), set(), []
    for score, i, j, by, d in pairs:
        if i in used_a or j in used_b:
            continue
        used_a.add(i)
        used_b.add(j)
        matched.append((i, j, score, by, d))

    out: dict[str, list] = {"added": [], "removed": [], "changed": [], "unchanged": []}
    for i, j, score, by, d in sorted(matched, key=lambda m: (fa[m[0]].get("rank") or 0)):
        f, g = fa[i], fb[j]
        dp = delta_pct(f.get("value"), g.get("value"))
        changes = []
        if dp is None or abs(dp) >= CHANGE_PCT:
            changes.append("value")
        if f.get("severity") != g.get("severity"):
            changes.append("severity")
        if d is not None and d > MOVE_TOL_M:
            changes.append("location")
        if (f.get("suggestion") or {}).get("action") != (g.get("suggestion") or {}).get("action"):
            changes.append("suggestion")
        status = "changed" if changes else "unchanged"
        out[status].append({
            "status": status, "physics": f.get("physics"), "quantity": qa[i],
            "nets": sorted(set(f.get("nets") or []) | set(g.get("nets") or [])),
            "title": g.get("title"), "a": _finding_side(f), "b": _finding_side(g), "unit": g.get("unit") or f.get("unit"),
            "delta_pct": dp, "better": _better(qa[i], dp), "distance_m": d, "changes": changes,
            "severity_change": None if f.get("severity") == g.get("severity") else f"{f.get('severity')} -> {g.get('severity')}",
            "match": {"by": by, "score": round(score, 3)}})
    for i, f in enumerate(fa):
        if i in used_a:
            continue
        cp = _counterpart_result(f, A, B)
        out["removed"].append({
            "status": "removed", "physics": f.get("physics"), "quantity": qa[i], "nets": f.get("nets") or [],
            "title": f.get("title"), "a": _finding_side(f), "b": None, "unit": f.get("unit"),
            "b_result": cp, "delta_pct": cp["delta_pct"] if cp else None,
            "better": _better(qa[i], cp["delta_pct"]) if cp else None,
            "note": (f"run B: {cp['result_id']} = {_fmt(cp['value'], cp['unit'])}, no longer above the threshold "
                     f"{_fmt((f.get('threshold') or {}).get('value'), (f.get('threshold') or {}).get('unit'))}"
                     if cp and _num(cp.get("value")) is not None else
                     "run B has no result for this finding (not analysed there, or the geometry is gone)")})
    for j, g in enumerate(fb):
        if j in used_b:
            continue
        cp = _counterpart_result(g, B, A)
        dp = None if not cp else delta_pct(cp.get("value"), g.get("value"))
        out["added"].append({
            "status": "added", "physics": g.get("physics"), "quantity": qb[j], "nets": g.get("nets") or [],
            "title": g.get("title"), "a": None, "b": _finding_side(g), "unit": g.get("unit"),
            "a_result": cp, "delta_pct": dp, "better": _better(qb[j], dp),
            "note": (f"run A: {cp['result_id']} = {_fmt(cp['value'], cp['unit'])} (below the threshold there)"
                     if cp and _num(cp.get("value")) is not None else "new in run B (no counterpart result in run A)")})
    return out


# ---------------------------------------------------------------------------------------------------------
# result diffs
# ---------------------------------------------------------------------------------------------------------
def _rkey(r: dict) -> tuple:
    return (r.get("quantity"), tuple(sorted(r.get("nets") or [])), r.get("scenario"),
            (r.get("loop") or {}).get("name") if isinstance(r.get("loop"), dict) else r.get("loop"))


def _prov_brief(r: dict) -> dict:
    p = r.get("provenance") or {}
    return {"tier": r.get("tier", p.get("tier")), "method": p.get("method"), "solver": p.get("solver"),
            "dofs": p.get("dofs"), "mesh": p.get("mesh")}


def diff_results(A: Run, B: Run) -> tuple[list[dict], list[dict], list[dict]]:
    """-> (result_diffs, results_only_a, results_only_b)."""
    ra = list(A.results.get("results") or [])
    rb = list(B.results.get("results") or [])
    used_b: set[str] = set()
    pairs: list[tuple[dict, dict, str]] = []
    rest_a = []
    for r in ra:
        o = B.by_id.get(r.get("id"))
        if o is not None and _rkey(o)[0] == r.get("quantity"):
            pairs.append((r, o, "id"))
            used_b.add(o["id"])
        else:
            rest_a.append(r)
    by_key: dict[tuple, list[dict]] = {}
    for o in rb:
        if o["id"] not in used_b:
            by_key.setdefault(_rkey(o), []).append(o)
    only_a = []
    for r in rest_a:
        cands = [o for o in by_key.get(_rkey(r), []) if o["id"] not in used_b]
        if not cands:
            only_a.append(r)
            continue
        o = min(cands, key=lambda x: _dist(x.get("location"), r.get("location")) or 0.0)
        used_b.add(o["id"])
        pairs.append((r, o, "quantity+nets+scenario"))
    only_b = [o for o in rb if o["id"] not in used_b]

    diffs = []
    for r, o, by in pairs:
        a, b = _num(r.get("value")), _num(o.get("value"))
        dp = delta_pct(a, b)
        q = str(r.get("quantity"))
        unit_ok = (r.get("unit") or "") == (o.get("unit") or "")
        diffs.append({
            "quantity": q, "label": QUANTITY_LABEL.get(q, q), "id_a": r["id"], "id_b": o["id"], "a": a, "b": b,
            "unit": r.get("unit"), "delta": (b - a) if (a is not None and b is not None and unit_ok) else None,
            "delta_pct": dp if unit_ok else None, "better": _better(q, dp) if unit_ok else None,
            "lower_is_better": LOWER_IS_BETTER.get(q), "nets": r.get("nets") or [], "scenario": r.get("scenario"),
            "location": r.get("location"), "location_b": o.get("location"),
            "moved_m": _dist(r.get("location"), o.get("location")), "tier_a": r.get("tier"), "tier_b": o.get("tier"),
            "provenance_a": _prov_brief(r), "provenance_b": _prov_brief(o), "matched_by": by,
            **({} if unit_ok else {"note": f"units differ ({r.get('unit')} vs {o.get('unit')}): not compared"})})

    def order(d: dict) -> tuple:
        q = d["quantity"]
        return (d.get("scenario") is not None, QUANTITY_ORDER.index(q) if q in QUANTITY_ORDER else 99, q,
                -abs(d["delta_pct"]) if d.get("delta_pct") is not None else 0.0, d["id_a"])

    diffs.sort(key=order)

    def brief(r: dict) -> dict:
        return {"id": r["id"], "quantity": r.get("quantity"), "value": r.get("value"), "unit": r.get("unit"),
                "nets": r.get("nets") or [], "scenario": r.get("scenario"), "location": r.get("location")}
    return diffs, [brief(r) for r in only_a], [brief(r) for r in only_b]


# ---------------------------------------------------------------------------------------------------------
# map diffs
# ---------------------------------------------------------------------------------------------------------
def _grid(m: dict):
    import numpy as np
    nx, ny = int(m["nx"]), int(m["ny"])
    v = np.array([[np.nan if x is None else float(x) for x in row] for row in m["values"]], float).reshape(ny, nx)
    return v


def resample(src: dict, dst: dict):
    """Values of map ``src`` at the grid points of map ``dst`` (ny x nx of dst; NaN = no data).

    Normalised bilinear interpolation: corners without data are dropped and the remaining weights renormalised; a
    point needs at least half of its weight on valid corners. Identity when the grids coincide.
    """
    import numpy as np
    vs = _grid(src)
    nxs, nys = vs.shape[1], vs.shape[0]
    same = all(abs(float(src[k]) - float(dst[k])) <= 1e-12 for k in ("x0", "y0", "dx", "dy")) \
        and int(src["nx"]) == int(dst["nx"]) and int(src["ny"]) == int(dst["ny"])
    if same:
        return vs, False
    xs = float(dst["x0"]) + float(dst["dx"]) * np.arange(int(dst["nx"]))
    ys = float(dst["y0"]) + float(dst["dy"]) * np.arange(int(dst["ny"]))
    fi = (xs - float(src["x0"])) / float(src["dx"])
    fj = (ys - float(src["y0"])) / float(src["dy"])
    FI, FJ = np.meshgrid(fi, fj)
    inside = (FI >= -0.5) & (FI <= nxs - 0.5) & (FJ >= -0.5) & (FJ <= nys - 0.5)
    FI = np.clip(FI, 0.0, nxs - 1.0)
    FJ = np.clip(FJ, 0.0, nys - 1.0)
    i0 = np.minimum(np.floor(FI).astype(int), max(nxs - 2, 0))
    j0 = np.minimum(np.floor(FJ).astype(int), max(nys - 2, 0))
    i1 = np.minimum(i0 + 1, nxs - 1)
    j1 = np.minimum(j0 + 1, nys - 1)
    tx, ty = FI - i0, FJ - j0
    acc = np.zeros(FI.shape)
    wsum = np.zeros(FI.shape)
    for (jj, ii, w) in ((j0, i0, (1 - tx) * (1 - ty)), (j0, i1, tx * (1 - ty)), (j1, i0, (1 - tx) * ty),
                        (j1, i1, tx * ty)):
        v = vs[jj, ii]
        ok = np.isfinite(v)
        acc += np.where(ok, v, 0.0) * w
        wsum += np.where(ok, w, 0.0)
    out = np.where(inside & (wsum >= 0.5 - 1e-9), acc / np.maximum(wsum, 1e-30), np.nan)
    return out, True


def _vals_list(v) -> list:
    import numpy as np
    return [[None if not np.isfinite(x) else float(f"{x:.7g}") for x in row] for row in v]


def _extreme(v, xs, ys, fn) -> dict | None:
    import numpy as np
    if not np.isfinite(v).any():
        return None
    j, i = divmod(int(fn(v)), v.shape[1])   # np.nanargmax / np.nanargmin skip the no-data cells
    return {"value": float(v[j, i]), "x_m": float(xs[i]), "y_m": float(ys[j])}


def _map_key(fm: dict) -> tuple:
    return (fm.get("quantity"), fm.get("layer"), fm.get("loop"),
            None if fm.get("height_m") is None else round(float(fm["height_m"]), 6))


def _write_map(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, separators=(",", ":"), allow_nan=False))
    os.replace(tmp, path)


def diff_maps(A: Run, B: Run, out: Path) -> tuple[list[dict], list[dict]]:
    """Per-layer map differences -> (map_diffs, maps_not_compared); writes the map files under ``out/maps``."""
    import numpy as np
    maps_a = [m for m in A.results.get("field_maps") or [] if m.get("file")]
    maps_b = [m for m in B.results.get("field_maps") or [] if m.get("file")]
    b_by_id = {m["id"]: m for m in maps_b}
    b_by_key: dict[tuple, dict] = {}
    for m in maps_b:
        b_by_key.setdefault(_map_key(m), m)
    used_b: set[str] = set()
    diffs, skipped = [], []
    for fa in maps_a:
        if fa.get("frame") == "cross_section":
            skipped.append({"id": fa["id"], "run": "a", "reason": "cross-section map (own 2D frame): compared "
                            "through its E_peak result in result_diffs"})
            continue
        fb = b_by_id.get(fa["id"])
        if fb is None or fb.get("quantity") != fa.get("quantity"):
            fb = b_by_key.get(_map_key(fa))
        if fb is None or fb["id"] in used_b:
            skipped.append({"id": fa["id"], "run": "a", "reason": "no map of the same quantity and layer in run B"})
            continue
        if (fb.get("unit") or "") != (fa.get("unit") or ""):
            skipped.append({"id": fa["id"], "run": "a", "reason": f"units differ ({fa.get('unit')} vs {fb.get('unit')})"})
            continue
        used_b.add(fb["id"])
        ma, mb = A.map_data(fa), B.map_data(fb)
        va = _grid(ma)
        vb, resampled = resample(mb, ma)
        xs = float(ma["x0"]) + float(ma["dx"]) * np.arange(int(ma["nx"]))
        ys = float(ma["y0"]) + float(ma["dy"]) * np.arange(int(ma["ny"]))
        both = np.isfinite(va) & np.isfinite(vb)
        d = np.where(both, vb - va, np.nan)
        amax = float(np.nanmax(np.abs(va))) if np.isfinite(va).any() else 0.0
        floor = REL_FLOOR_FRACTION * amax
        relok = both & (np.abs(va) >= floor) & (floor > 0)
        rel = np.where(relok, 100.0 * (vb - va) / np.where(relok, np.abs(va), 1.0), np.nan)
        dd = d[both]
        na = float(np.sqrt(np.sum(va[both] ** 2))) if both.any() else 0.0
        l2 = float(np.sqrt(np.sum(dd ** 2)) / na) if na > 0 else None
        robust = float(np.percentile(np.abs(dd), ROBUST_PERCENTILE)) if dd.size else 0.0
        rr = rel[np.isfinite(rel)]
        rel_robust = float(np.percentile(np.abs(rr), ROBUST_PERCENTILE)) if rr.size else 0.0
        a_peak = float(np.nanmax(va)) if np.isfinite(va).any() else None
        b_peak = float(np.nanmax(_grid(mb))) if np.isfinite(_grid(mb)).any() else None
        mid = fa["id"]
        label = MAP_LABEL.get(fa.get("quantity"), fa.get("quantity"))
        src = {"a": {"run_id": A.run_id, "map_id": fa["id"], "file": fa["file"]},
               "b": {"run_id": B.run_id, "map_id": fb["id"], "file": fb["file"]}}
        prov = {"method": "difference of two runs' field maps: B resampled onto A's grid "
                          + ("(normalised bilinear)" if resampled else "(same grid, no resampling)") + ", then B - A",
                "solver": f"pcb-em-sim {__version__} compare (no new solve)",
                "source_provenance_a": (fa.get("provenance") or {}).get("method"),
                "source_provenance_b": (fb.get("provenance") or {}).get("method"),
                "entities": [src["a"], src["b"]]}
        common = {"schema": "pcbem.map/1", "quantity": fa.get("quantity"), "layer": fa.get("layer"),
                  "x0": ma["x0"], "y0": ma["y0"], "dx": ma["dx"], "dy": ma["dy"], "nx": ma["nx"], "ny": ma["ny"],
                  "height_m": fa.get("height_m"), "signed": True, "source": src, "provenance": prov}
        safe = re.sub(r"[^A-Za-z0-9._+\-]", "_", mid)
        dfile, rfile = f"maps/diff_{safe}.json", f"maps/rel_{safe}.json"
        dmin = float(np.nanmin(d)) if both.any() else 0.0
        dmax = float(np.nanmax(d)) if both.any() else 0.0
        rmin = float(rr.min()) if rr.size else 0.0
        rmax = float(rr.max()) if rr.size else 0.0
        _write_map(out / dfile, dict(common, id=f"diff_{mid}", kind="difference", unit=fa.get("unit"),
                                     description=f"{label} B - A ({B.run_id} minus {A.run_id})",
                                     min=dmin, max=dmax, range_abs=robust, values=_vals_list(d)))
        _write_map(out / rfile, dict(common, id=f"rel_{mid}", kind="relative_difference", unit="%",
                                     description=f"{label} 100 (B - A) / |A| where |A| >= {REL_FLOOR_FRACTION:.0%} "
                                                 f"of max |A|", min=rmin, max=rmax, range_abs=rel_robust,
                                     floor=floor, values=_vals_list(rel)))
        diffs.append({
            "id": f"diff_{mid}", "map_id_a": fa["id"], "map_id_b": fb["id"], "layer": fa.get("layer"),
            "quantity": fa.get("quantity"), "label": label, "unit": fa.get("unit"), "file": dfile,
            "min": dmin, "max": dmax, "range_abs": robust, "rel_file": rfile, "rel_unit": "%", "rel_min": rmin,
            "rel_max": rmax, "rel_range_abs": rel_robust, "rel_floor": floor, "height_m": fa.get("height_m"),
            "loop": fa.get("loop"), "description": fa.get("description"), "resampled": resampled,
            "a_min": fa.get("min"), "a_max": fa.get("max"), "b_min": fb.get("min"), "b_max": fb.get("max"),
            "a_peak": a_peak, "b_peak": b_peak, "peak_delta_pct": delta_pct(a_peak, b_peak),
            "mean_delta": float(dd.mean()) if dd.size else None,
            "l2_rel": l2, "n_cells": int(both.sum()),
            "n_only_a": int((np.isfinite(va) & ~np.isfinite(vb)).sum()),
            "n_only_b": int((~np.isfinite(va) & np.isfinite(vb)).sum()),
            "max_increase": _extreme(d, xs, ys, np.nanargmax) if dmax > 0 else None,
            "max_decrease": _extreme(d, xs, ys, np.nanargmin) if dmin < 0 else None,
            "provenance": prov})
    for fb in maps_b:
        if fb["id"] not in used_b and fb.get("frame") != "cross_section":
            skipped.append({"id": fb["id"], "run": "b", "reason": "no map of the same quantity and layer in run A"})
    qorder = {"V_drop": 0, "J": 1, "T": 2, "H": 3, "E": 4}
    layers = list((A.results.get("board") or {}).get("layers") or [])
    diffs.sort(key=lambda m: (qorder.get(m["quantity"], 9), layers.index(m["layer"]) if m["layer"] in layers else 99,
                              m["id"]))
    return diffs, skipped


# ---------------------------------------------------------------------------------------------------------
# input differences (what changed between the runs)
# ---------------------------------------------------------------------------------------------------------
def diff_inputs(A: Run, B: Run) -> list[dict]:
    out: list[dict] = []
    sa, sb = A.summary(), B.summary()
    if sa.get("board_sha256") and sb.get("board_sha256") and sa["board_sha256"] != sb["board_sha256"]:
        out.append({"category": "board", "field": "board file", "a": sa.get("board_path"), "b": sb.get("board_path"),
                    "note": "different board files (sha256 differ): geometry changes are compared by matching"})
    for k in ("profile", "analyses", "stackup", "overrides", "thresholds"):
        if sa.get(k) != sb.get(k):
            out.append({"category": "settings", "field": k, "a": sa.get(k), "b": sb.get(k)})
    def keyed(stack: list) -> dict:
        # copper layers by name; dielectrics by their position (a stackup.yaml often renames them)
        out_, k = {}, 0
        for L in stack or []:
            if L.get("type") == "copper":
                out_[L.get("name")] = L
            else:
                k += 1
                out_[f"dielectric #{k}"] = L
        return out_
    la, lb = keyed(A.board.get("stackup")), keyed(B.board.get("stackup"))
    for name in list(la) + [n for n in lb if n not in la]:
        x, y = la.get(name), lb.get(name)
        if x is not None and y is not None and x.get("name") != y.get("name"):
            name = f"{name} ({x.get('name')} / {y.get('name')})" if name.startswith("dielectric #") else name
        if x is None or y is None:
            out.append({"category": "stackup", "field": f"layer {name}", "a": "present" if x else "absent",
                        "b": "present" if y else "absent"})
            continue
        for k, unit in (("thickness_m", "m"), ("er", ""), ("loss_tangent", ""), ("copper_weight_oz", "oz"),
                        ("material", "")):
            if x.get(k) != y.get(k) and not (_num(x.get(k)) is not None and _num(y.get(k)) is not None
                                             and abs(x[k] - y[k]) <= 1e-12 * max(abs(x[k]), abs(y[k]), 1e-30)):
                out.append({"category": "stackup", "field": f"{name}.{k}", "a": x.get(k), "b": y.get(k), "unit": unit,
                            "layer": name, "source_a": x.get("source"), "source_b": y.get("source")})
    ta, tb = A.results.get("thresholds") or {}, B.results.get("thresholds") or {}
    for k in sorted(set(ta) | set(tb)):
        va = (ta.get(k) or {}).get("value")
        vb = (tb.get(k) or {}).get("value")
        if va != vb:
            out.append({"category": "threshold", "field": k, "a": va, "b": vb, "unit": (ta.get(k) or tb.get(k) or {}).get("unit")})
    da, db = A.results.get("defaults") or {}, B.results.get("defaults") or {}
    for k in sorted(set(da) | set(db)):
        if da.get(k) != db.get(k):
            out.append({"category": "default", "field": k, "a": da.get(k), "b": db.get(k)})
    return out


# ---------------------------------------------------------------------------------------------------------
# headline + top level
# ---------------------------------------------------------------------------------------------------------
def _fmt(v: Any, unit: str | None) -> str:
    from ..report.html import fmt_value
    return fmt_value(v, unit)


def _headline(doc: dict) -> list[str]:
    lines = []
    fd = doc["findings_diff"]
    lines.append(f"Findings: {len(fd['removed'])} resolved, {len(fd['added'])} new, {len(fd['changed'])} changed, "
                 f"{len(fd['unchanged'])} unchanged")
    base = [d for d in doc["result_diffs"] if d.get("scenario") is None and d.get("delta_pct") is not None]
    for q in QUANTITY_ORDER:
        ds = [d for d in base if d["quantity"] == q]
        if not ds:
            continue
        lo, hi = min(d["delta_pct"] for d in ds), max(d["delta_pct"] for d in ds)
        top = max(ds, key=lambda d: abs(d["delta_pct"]))
        rng = f"{lo:+.1f} %" if abs(hi - lo) < 0.05 else f"{lo:+.1f} % to {hi:+.1f} %"
        lines.append(f"{QUANTITY_LABEL.get(q, q)} ({len(ds)}): {rng}; largest on {', '.join(top['nets']) or top['id_a']}: "
                     f"{_fmt(top['a'], top['unit'])} -> {_fmt(top['b'], top['unit'])}")
        if len(lines) >= 6:
            break
    return lines


def compare_runs(run_a: str | Path, run_b: str | Path, out: str | Path, *, html: bool = True) -> dict:
    """Compare two run folders; write ``out/compare.json``, the map difference files and ``out/compare.html``.

    Returns the compare document (``schema: "pcbem.compare/1"``).
    """
    t0 = time.perf_counter()
    A, B = Run(run_a), Run(run_b)
    out = Path(out).expanduser().resolve()
    if out in (A.path, B.path):
        raise PcbEmError(f"--out {out} is one of the run folders; choose a separate folder")
    out.mkdir(parents=True, exist_ok=True)
    old = out / "maps"
    if old.is_dir():                    # a reused output folder never keeps stale map files
        for p in old.glob("*.json"):
            p.unlink()
    notes = []
    sa, sb = A.summary(), B.summary()
    if A.path == B.path:
        notes.append("run A and run B are the same folder: every finding is unchanged")
    if sa.get("profile") != sb.get("profile"):
        notes.append(f"profiles differ ({sa.get('profile')} vs {sb.get('profile')}): part of every delta is mesh / "
                     f"settings, not the design change")
    if sa.get("board") != sb.get("board") or (sa.get("board_sha256") and sa.get("board_sha256") != sb.get("board_sha256")):
        notes.append(f"different board files ({sa.get('board')} vs {sb.get('board')}): the copper geometry changed; "
                     f"findings are matched by id where it agrees, else by physics, nets and location, and the map "
                     f"cells with copper in only one run are counted (n_only_a / n_only_b)")
    fd = diff_findings(A, B)
    rd, only_a, only_b = diff_results(A, B)
    md, skipped = diff_maps(A, B, out)
    doc = {
        "schema": SCHEMA, "tool_version": __version__, "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "run_a": sa, "run_b": sb, "same_board": sa.get("board_sha256") == sb.get("board_sha256"),
        "input_diffs": diff_inputs(A, B), "notes": notes,
        "summary": {"findings": {k: len(v) for k, v in fd.items()}, "n_findings_a": sa["n_findings"],
                    "n_findings_b": sb["n_findings"], "n_result_diffs": len(rd), "n_map_diffs": len(md),
                    "results_only_a": len(only_a), "results_only_b": len(only_b)},
        "findings_diff": fd, "result_diffs": rd, "results_only_a": only_a, "results_only_b": only_b,
        "map_diffs": md, "maps_not_compared": skipped,
        "method": {"findings": "matched within physics + result quantity: identical id, else net overlap (Jaccard) and "
                               f"location within {FINDING_MATCH_RADIUS_M * 1e3:g} mm; changed = |delta| >= {CHANGE_PCT:g} "
                               f"%, a severity change or a move > {MOVE_TOL_M * 1e3:g} mm",
                   "results": "matched by result id, else by quantity + nets + scenario + loop (nearest location); "
                              "delta_pct = 100 (b - a) / |a|",
                   "maps": "B resampled onto A's grid (normalised bilinear), signed difference B - A; relative "
                           f"difference 100 (B - A) / |A| where |A| >= {REL_FLOOR_FRACTION:.0%} of max |A|; l2_rel = "
                           "||B - A||_2 / ||A||_2 over the cells both maps cover; colour range = "
                           f"{ROBUST_PERCENTILE:g}th percentile of |difference|",
                   "physics": "none: every number is a value from one of the two results.json files or arithmetic on two"},
    }
    doc["summary"]["headline"] = _headline(doc)
    tmp = out / f".compare.json.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(doc, indent=1, allow_nan=False, default=str))
    os.replace(tmp, out / "compare.json")
    if html:
        from ..report.compare_html import write_compare_html
        write_compare_html(out, doc, A.path, B.path)
    elif (out / "compare.html").exists():
        (out / "compare.html").unlink()       # never leave a compare.html that does not match compare.json
    doc["elapsed_s"] = round(time.perf_counter() - t0, 3)
    return doc
