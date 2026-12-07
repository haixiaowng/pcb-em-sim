"""``pcb-em-sim verify --refs DIR [--results BENCHMARKS_JSON]`` (interfaces.md section 7).

Compares the tool's benchmark rows with external (COMSOL / Maxwell / hand-made) reference files:

* scalars: every reference value whose (benchmark, quantity) matches a tool row gives one row with the signed
  error ``100 (tool - ref) / ref`` against the row's tolerance (the brief's fixed tolerances; the tool's own
  acceptance levels for C/L matrix entries and NEXT/FEXT). A reference with x, y, z for a row that has a tool
  location (peak E/H) also checks the peak location within max(0.1 mm, 2 mesh cells).
* maps: the reference map is interpolated onto the tool's grid (exact point match when the grids coincide, else
  linear interpolation in the map plane / volume; tool points outside the reference's hull are dropped and
  counted), points within the model's exclusion distance of conductors are excluded (report Tolerances,
  clarification 3), then three rows: relative L2 of the vector field (``map_L2``-type row, 10 %), the peak |F|
  error (10 %) and the peak-location distance.

A SELF-REF row with an external reference becomes PASS/FAIL against it. The printed table ends with
``N passed, M failed``; the exit code is non-zero on any FAIL or any malformed reference file.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import sys
import tempfile
from pathlib import Path
from typing import TextIO

import numpy as np

from ..errors import PcbEmError
from .references import tolerance
from .refs_io import RefFileError, RefMap, RefSet, load_refs, read_map_csv

SCHEMA = "pcbem.verify/1"
MAP_TOL_PCT = 10.0
PEAK_TOL_PCT = 10.0


# ---------------------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------------------
def _resolve(base: Path, p: str) -> Path:
    q = Path(p)
    return q if q.is_absolute() else Path(base).parent / q


def _tool_map(row: dict, results_path: Path) -> RefMap | None:
    if not row.get("map_file"):
        return None
    p = _resolve(results_path, row["map_file"])
    if not p.exists():
        return None
    return read_map_csv(p, row["benchmark"])


def _model_exclusion(bid: str, pts: np.ndarray) -> tuple[np.ndarray, str]:
    """Mask of map points to keep: not within the model's ``exclude_within_m`` of a conductor/hole/plane edge."""
    try:
        from .registry import cases
        m = cases()[bid].model()
    except Exception:  # noqa: BLE001 - region ids or unknown models: no geometric exclusion
        return np.ones(len(pts), bool), "no model: no exclusion"
    grid = next((p for p in m.probes if p.get("type") == "grid"), None)
    ex = float(grid.get("exclude_within_m") or 0.0) if grid else 0.0
    if ex <= 0:
        return np.ones(len(pts), bool), "no exclusion"
    d = np.full(len(pts), np.inf)
    for g in m.geometry:
        t = g.get("type")
        if g.get("role") not in ("conductor", "hole"):
            continue
        if t in ("segment", "wire") and "z0" in g:
            a = np.array([g["x0"], g["y0"], g["z0"]])
            b = np.array([g["x1"], g["y1"], g["z1"]])
            ab = b - a
            s = np.clip(((pts - a) @ ab) / max(ab @ ab, 1e-30), 0, 1)
            dist = np.linalg.norm(pts - (a + s[:, None] * ab), axis=1) - float(g.get("radius", 0.0))
        elif t == "circle":
            dist = np.abs(np.hypot(pts[:, 0] - g["x"], pts[:, 1] - g["y"]) - g["radius"])
            if g.get("role") == "hole":
                dist = np.where(np.hypot(pts[:, 0] - g["x"], pts[:, 1] - g["y"]) < g["radius"], 0.0, dist)
        elif t == "rectangle":
            x0, y0, x1, y1 = g["x"], g["y"], g["x"] + g["width"], g["y"] + g["height"]
            dx = np.minimum(np.abs(pts[:, 0] - x0), np.abs(pts[:, 0] - x1))
            dy = np.minimum(np.abs(pts[:, 1] - y0), np.abs(pts[:, 1] - y1))
            dist = np.minimum(dx, dy)                    # distance to the edge lines (plane edges)
        else:
            continue
        d = np.minimum(d, dist)
    return d > ex, f"points within {ex * 1e3:g} mm of conductors excluded"


def interpolate(ref: RefMap, pts: np.ndarray) -> tuple[np.ndarray, str]:
    """Reference values at the tool's points: exact match, else linear interpolation (NaN outside the hull)."""
    rp, rv = ref.points, ref.values
    scale = max(float(np.ptp(rp, axis=0).max()), 1e-12)
    key = lambda a: [tuple(np.round(r / scale, 7)) for r in a]   # noqa: E731
    lut = {k: i for i, k in enumerate(key(rp))}
    idx = [lut.get(k, -1) for k in key(pts)]
    if all(i >= 0 for i in idx):
        return rv[np.array(idx)], "reference grid = tool grid (no interpolation)"
    from scipy.interpolate import LinearNDInterpolator
    span = np.ptp(np.vstack([rp, pts]), axis=0)
    axes = [k for k in range(3) if span[k] > 1e-9 * scale]
    if len(axes) < 2:
        raise PcbEmError(f"{ref.file}: reference map points are collinear; cannot interpolate")
    f = LinearNDInterpolator(rp[:, axes], rv)
    return f(pts[:, axes]), f"linear interpolation of the reference ({len(rp)} points) onto the tool grid"


def compare_map(tool: RefMap, ref: RefMap, bid: str) -> dict:
    """Relative L2, peak error and peak-location distance of ``tool`` vs ``ref`` on the tool's grid."""
    rv, how = interpolate(ref, tool.points)
    tv = tool.values
    if ref.magnitude_only:
        tv = np.linalg.norm(tv, axis=1, keepdims=True)
    keep, exnote = _model_exclusion(bid, tool.points)
    ok = keep & np.all(np.isfinite(tv), axis=1) & np.all(np.isfinite(rv), axis=1)
    n_out = int((keep & np.all(np.isfinite(tv), axis=1) & ~np.all(np.isfinite(rv), axis=1)).sum())
    if ok.sum() < 3:
        raise PcbEmError(f"{ref.file}: fewer than 3 reference points overlap the tool's map grid")
    diff = tv[ok] - rv[ok]
    l2 = float(np.sqrt((diff ** 2).sum() / max((rv[ok] ** 2).sum(), 1e-300)))
    mt, mr = np.linalg.norm(tv[ok], axis=1), np.linalg.norm(rv[ok], axis=1)
    it, ir = int(np.argmax(mt)), int(np.argmax(mr))
    P = tool.points[ok]
    # symmetric maps have several equal peaks: the reference's peak location is any point within 1e-6 of its max
    ties = np.flatnonzero(mr >= mr[ir] * (1 - 1e-6))
    dloc = float(min(np.linalg.norm(P[it] - P[j]) for j in ties))
    xs = np.unique(np.round(tool.points[:, 0], 12))
    h = float(np.min(np.diff(xs))) if len(xs) > 1 else 0.0
    return {"L2": l2, "peak_tool": float(mt[it]), "peak_ref": float(mr[ir]),
            "peak_err_pct": 100 * (mt[it] - mr[ir]) / mr[ir] if mr[ir] else math.nan,
            "loc_tool_m": P[it].tolist(), "loc_ref_m": P[ir].tolist(), "loc_err_mm": dloc * 1e3,
            "loc_tol_mm": max(0.1, 2 * h * 1e3), "n_used": int(ok.sum()), "n_total": len(tool.points),
            "n_outside_ref": n_out, "interpolation": how, "exclusion": exnote,
            "magnitude_only": ref.magnitude_only,
            "_arrays": {"points": tool.points, "tool": tv, "ref": rv, "ok": ok}}


# ---------------------------------------------------------------------------------------------
# main comparison
# ---------------------------------------------------------------------------------------------
def _status(err: float, tol: float) -> str:
    return "PASS" if math.isfinite(err) and abs(err) <= tol else "FAIL"


def _src(r) -> str:
    s = r.source or "external"
    if r.solver:
        s += f" ({r.solver}{' ' + r.solver_version if r.solver_version else ''})"
    return s


def compare(bench: dict, results_path: Path, refs: RefSet) -> dict:
    """The verify document: rows, summary, unmatched references and file errors."""
    tool_rows = {(r["benchmark"], r["quantity"]): r for r in bench.get("rows", [])}
    out, unmatched, notes = [], [], []
    arrays: dict = {}                  # map arrays for the HTML figure (not serialised)
    used = set()
    by_q = {(x.benchmark, x.quantity): x for x in refs.scalars}
    for ref in refs.scalars:
        if ref.quantity.endswith("_LCoil"):
            # the reference solver's own coil inductance (COMSOL mf.LCoil): a consistency check of its energy-based L
            base = by_q.get((ref.benchmark, ref.quantity[:-len("_LCoil")]))
            if base is not None and base.value:
                d = 100 * (ref.value - base.value) / abs(base.value)
                notes.append(f"{ref.benchmark} {base.quantity}: reference coil inductance {ref.value:.6g} H vs its "
                             f"energy-based {base.value:.6g} H ({d:+.2f} %; above 1 % the reference model is not "
                             f"converged or the coil current path is not closed)")
            continue
        r = tool_rows.get((ref.benchmark, ref.quantity))
        if r is None or r.get("tool_value") is None:
            unmatched.append({"benchmark": ref.benchmark, "quantity": ref.quantity, "file": ref.file,
                              "line": ref.line, "reason": "no tool row" if r is None else "tool row has no value"})
            continue
        used.add((ref.benchmark, ref.quantity))
        tv = float(r["tool_value"])
        tol = r.get("tolerance_pct") or tolerance(ref.quantity)
        err = 100 * (tv - ref.value) / abs(ref.value) if ref.value else math.nan
        st = _status(err, tol)
        loc_err = None
        loc_tol = None
        if ref.xyz is not None and r.get("tool_location_m"):
            loc_err = 1e3 * math.dist(r["tool_location_m"][:2], ref.xyz[:2])
            h = (r.get("provenance") or {}).get("h_peak_m") or 0.0
            loc_tol = max(0.1, 2e3 * h)
            if loc_err > loc_tol:
                st = "FAIL"
        out.append({"benchmark": ref.benchmark, "quantity": ref.quantity, "tool_value": tv,
                    "reference_value": ref.value, "unit": r.get("unit") or ref.unit, "error_pct": err,
                    "tolerance_pct": tol, "status": st, "peak_location_error_mm": loc_err,
                    "location_tolerance_mm": loc_tol, "tool_status": r.get("status"),
                    "reference_source": _src(ref), "reference_file": f"{Path(ref.file).name}:{ref.line}",
                    "reference_path": str(ref.file), "reference_line": ref.line})
    map_rows = [r for r in bench.get("rows", []) if r.get("map_file") and r["quantity"].endswith("L2")]
    for ref in refs.maps:
        cand = [r for r in map_rows if r["benchmark"] == ref.benchmark]
        tm = None
        row = None
        for r in cand:
            try:
                m = _tool_map(r, results_path)
            except RefFileError as e:
                notes.append(f"tool map {r['map_file']}: {e}")
                continue
            if m is not None and (m.field.lower() == (ref.field or "").lower() or len(cand) == 1):
                tm, row = m, r
                break
        if tm is None:
            unmatched.append({"benchmark": ref.benchmark, "quantity": f"{ref.field} map", "file": ref.file,
                              "line": None, "reason": "no tool map for this benchmark/field in the results"})
            continue
        try:
            c = compare_map(tm, ref, ref.benchmark)
        except PcbEmError as e:
            refs.errors.append(RefFileError(ref.file, None, str(e)))
            continue
        used.add((ref.benchmark, row["quantity"]))
        src = ref.source + (f" ({ref.solver})" if ref.solver else "")
        fld = ref.field or tm.field
        unit = ref.unit or ("A/m" if fld.upper() == "H" else "")
        arrays[(ref.benchmark, row["quantity"])] = {**c.pop("_arrays"), "field": fld, "unit": unit}
        base = {"benchmark": ref.benchmark, "tool_status": row.get("status"), "reference_source": src,
                "reference_file": Path(ref.file).name, "reference_path": str(ref.file), "map": c}
        out.append({**base, "quantity": row["quantity"], "label": f"{row['quantity']} ({fld} map rel. L2)",
                    "tool_value": c["L2"], "reference_value": 0.0, "unit": "1", "error_pct": 100 * c["L2"],
                    "tolerance_pct": MAP_TOL_PCT, "status": _status(100 * c["L2"], MAP_TOL_PCT),
                    "peak_location_error_mm": None, "location_tolerance_mm": None})
        st = _status(c["peak_err_pct"], PEAK_TOL_PCT)
        if c["loc_err_mm"] > c["loc_tol_mm"]:
            st = "FAIL"
        out.append({**base, "quantity": f"{fld}_map_peak", "label": f"{fld}_map_peak (max |{fld}| on the map)",
                    "tool_value": c["peak_tool"], "reference_value": c["peak_ref"], "unit": unit,
                    "error_pct": c["peak_err_pct"], "tolerance_pct": PEAK_TOL_PCT, "status": st,
                    "peak_location_error_mm": c["loc_err_mm"], "location_tolerance_mm": c["loc_tol_mm"]})
    not_compared = [{"benchmark": b, "quantity": q, "status": r.get("status")} for (b, q), r in tool_rows.items()
                    if (b, q) not in used and any(x.benchmark == b for x in refs.scalars + refs.maps)]
    n_pass = sum(r["status"] == "PASS" for r in out)
    n_fail = sum(r["status"] == "FAIL" for r in out) + len(refs.errors)
    nothing = None
    if not out:
        ids = sorted({b for b, _ in tool_rows})
        nothing = (f"no reference value matched any tool row: {len(refs.scalars)} scalar(s) and {len(refs.maps)} "
                   f"map(s) read, {len(unmatched)} unmatched. Reference file names must start with a benchmark id "
                   f"of the results ({', '.join(ids[:8])}{' ...' if len(ids) > 8 else ''}) and quantities use the "
                   "tool's names (`pcb-em-sim benchmarks --list`); see docs/verification/README.md")
    return {"schema": SCHEMA, "created": dt.datetime.now(dt.timezone.utc).isoformat(),
            "results": str(results_path), "tool_version": bench.get("tool_version"),
            "benchmarks_profile": bench.get("profile"), "rows": out,
            "summary": {"passed": n_pass, "failed": n_fail, "file_errors": len(refs.errors),
                        "self_ref_now_checked": sum(r["status"] in ("PASS", "FAIL") and r.get("tool_status") ==
                                                    "SELF-REF" for r in out),
                        "unmatched_references": len(unmatched), "tool_rows_without_reference": len(not_compared),
                        "nothing_compared": nothing is not None},
            "nothing_compared_reason": nothing,
            "errors": [str(e) for e in refs.errors], "unmatched": unmatched, "not_compared": not_compared,
            "ignored_files": [{"file": f, "reason": r} for f, r in refs.ignored], "notes": notes,
            "_map_arrays": arrays}


def _fmt(v, unit=None) -> str:
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return "-"
    a = abs(v)
    if 1e-3 <= a < 1e5 or v == 0:
        return f"{v:.6g}"
    return f"{v:.5e}"


def print_report(doc: dict, out: TextIO | None = None) -> None:
    """The report's table: benchmark | quantity | tool value | reference value | unit | error % | tolerance % |
    PASS/FAIL | peak location error (mm) | reference source, then ``N passed, M failed``."""
    out = out or sys.stdout
    cols = ["benchmark", "quantity", "tool value", "reference value", "unit", "error %", "tol %", "status",
            "peak loc. err mm", "reference source"]
    rows = []
    for r in doc["rows"]:
        st = r["status"]
        if r.get("tool_status") == "SELF-REF":
            st += " (was SELF-REF)"
        loc = "-" if r.get("peak_location_error_mm") is None else (
            f"{r['peak_location_error_mm']:.3f} (tol {r['location_tolerance_mm']:.3g})")
        is_l2 = r["quantity"].endswith("L2")       # the value IS the relative L2 difference of the maps
        rows.append([r["benchmark"], r.get("label") or r["quantity"], _fmt(r["tool_value"]),
                     "-" if is_l2 else _fmt(r["reference_value"]), str(r.get("unit") or "-"),
                     "-" if not math.isfinite(r["error_pct"]) else (
                         f"L2 {abs(r['error_pct']):.3f}" if is_l2 else f"{r['error_pct']:+.3f}"),
                     f"{r['tolerance_pct']:g}", st, loc,
                     f"{r.get('reference_source', '')} [{r.get('reference_file', '')}]"])
    w = [max(len(c), *(len(x[i]) for x in rows)) if rows else len(c) for i, c in enumerate(cols)]
    w[-1] = len(cols[-1])
    line = lambda xs: " | ".join(x.ljust(w[i]) if i < len(xs) - 1 else x for i, x in enumerate(xs))  # noqa: E731
    print(f"pcb-em-sim verify: tool results {doc['results']} ({doc.get('benchmarks_profile')} profile) vs "
          f"external references", file=out)
    print(line(cols), file=out)
    print("-" * (sum(w[:-1]) + 3 * (len(w) - 1) + 20), file=out)
    for x in rows:
        print(line(x), file=out)
    for r in doc["rows"]:
        if r.get("map"):
            c = r["map"]
            if r["quantity"].endswith("L2"):
                print(f"  {r['benchmark']} map: {c['n_used']} of {c['n_total']} grid points compared "
                      f"({c['exclusion']}; {c['n_outside_ref']} outside the reference); {c['interpolation']}"
                      + ("; magnitude only" if c["magnitude_only"] else ""), file=out)
    if doc["errors"]:
        print("Reference file errors (each counts as a failure):", file=out)
        for e in doc["errors"]:
            print(f"  error: {e}", file=out)
    for u in doc["unmatched"]:
        loc = f"{Path(u['file']).name}" + (f":{u['line']}" if u.get("line") else "")
        print(f"  note: reference {u['benchmark']} {u['quantity']} ({loc}) not compared: {u['reason']}", file=out)
    for n in doc.get("notes", []):
        print(f"  note: {n}", file=out)
    for f in doc.get("ignored_files", []):
        print(f"  note: ignored {f['file']}: {f['reason']}", file=out)
    s = doc["summary"]
    nc = s["tool_rows_without_reference"]
    if s.get("nothing_compared"):
        print(f"error: {doc.get('nothing_compared_reason')}", file=out)
    print(f"{s['passed']} passed, {s['failed']} failed"
          + (f" ({s['file_errors']} malformed reference file(s))" if s["file_errors"] else "")
          + (f"; {s['self_ref_now_checked']} former SELF-REF row(s) now checked against an external reference"
             if s["self_ref_now_checked"] else "")
          + (f"; {nc} tool row(s) of these benchmarks have no reference value" if nc else "")
          + ("; nothing compared (exit status 1)" if s.get("nothing_compared") else ""), file=out)


def _ids_and_units(bench: dict) -> tuple[list[str], dict, dict]:
    ids = sorted({r["benchmark"] for r in bench.get("rows", [])})
    units = {(r["benchmark"], r["quantity"]): r.get("unit") for r in bench.get("rows", []) if r.get("unit")}
    known: dict = {}
    for r in bench.get("rows", []):
        known.setdefault(r["benchmark"], set()).add(r["quantity"])
    return ids, units, known


def run_verify(refs_dir: Path, results: Path | None = None, *, workers: int | None = None,
               progress: TextIO | None = None, json_out: Path | None = None,
               html_out: Path | None = None) -> dict:
    """Read the references, get the tool rows (``results`` or a fresh ``benchmarks --quick`` of the referenced
    benchmarks) and compare."""
    from .registry import cases
    all_ids = list(cases())
    if results is not None:
        results = Path(results)
        if not results.exists():
            raise PcbEmError(f"--results {results}: file not found")
        try:
            bench = json.loads(results.read_text())
        except json.JSONDecodeError as e:
            raise PcbEmError(f"--results {results}: not valid JSON (line {e.lineno}: {e.msg})") from None
        if bench.get("schema") != "pcbem.benchmarks/1":
            raise PcbEmError(f"--results {results}: schema {bench.get('schema')!r}, expected pcbem.benchmarks/1 "
                             "(the JSON written by `pcb-em-sim benchmarks --json`)")
    else:
        pre = load_refs(refs_dir, all_ids)
        ids = sorted({r.benchmark for r in pre.scalars} | {m.benchmark for m in pre.maps})
        ids = [i for i in ids if i in all_ids]
        if not ids:
            if pre.errors:
                bench = {"rows": []}
            else:
                raise PcbEmError(f"--refs {refs_dir}: no reference file names a known benchmark "
                                 f"({', '.join(all_ids)})")
        if ids:
            from .runner import run_benchmarks
            tmp = Path(tempfile.mkdtemp(prefix="pcbem_verify_"))
            results = tmp / "benchmarks.json"
            if progress:
                print(f"No --results: running benchmarks --quick --only {','.join(ids)} ...", file=progress,
                      flush=True)
            bench = run_benchmarks("quick", ",".join(ids), tmp / "maps", results, workers=workers,
                                   progress=progress)
        else:
            results = Path(refs_dir) / "benchmarks.json"
    ids, units, known = _ids_and_units(bench)
    refs = load_refs(refs_dir, sorted(set(ids) | set(all_ids)), units, known)
    doc = compare(bench, results, refs)
    if doc["summary"].get("nothing_compared"):
        doc["nothing_compared_reason"] = f"--refs {refs_dir}: {doc['nothing_compared_reason']}"
    if json_out is not None:
        Path(json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(json_out).write_text(json.dumps({k: v for k, v in doc.items() if not k.startswith("_")}, indent=1,
                                             default=float))
    if html_out is not None:
        from .verify_html import write_html
        write_html(doc, Path(html_out), refs_dir=Path(refs_dir))
    return doc
