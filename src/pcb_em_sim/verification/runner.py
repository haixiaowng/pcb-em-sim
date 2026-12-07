"""Benchmark runner: ``pcb-em-sim benchmarks [--quick] [--only ...] [--json OUT] [--maps-dir DIR]``.

Cases run in parallel worker processes (gmsh keeps global state, so one model per process; SuperLU is
single-threaded, so processes are also the fastest way to use the cores). The result is the
``pcbem.benchmarks/1`` document of interfaces.md section 5 plus a printed pass/fail table in which SELF-REF rows
are never labelled PASS.
"""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import math
import multiprocessing as mp
import os
import sys
import time
import traceback
from pathlib import Path
from typing import TextIO

from .. import __version__
from ..env import machine_info
from .registry import Case, cases, select

SCHEMA = "pcbem.benchmarks/1"


def _worker(case_id: str, profile: str, maps_dir: str | None) -> tuple[str, list[dict], float, str | None]:
    os.environ.setdefault("OMP_NUM_THREADS", "2")
    t0 = time.perf_counter()
    try:
        c = cases()[case_id]
        rows = c.run(profile, Path(maps_dir) if maps_dir else None)
        return case_id, rows, time.perf_counter() - t0, None
    except Exception as e:  # noqa: BLE001
        return case_id, [], time.perf_counter() - t0, f"{type(e).__name__}: {e}\n{traceback.format_exc()}"


def _error_rows(c: Case, err: str) -> list[dict]:
    first = err.splitlines()[0] if err else "unknown error"
    return [{"benchmark": c.id, "quantity": q, "tool_value": None, "reference_value": None, "unit": None,
             "error_pct": None, "tolerance_pct": None, "status": "FAIL", "self_ref_ok": None if c.kind == "exact"
             else False, "reference_source": f"solver error: {first}", "tool_location_m": None,
             "peak_location_error_mm": None, "map_file": None, "provenance": {"error": err}} for q in c.quantities]


def run_benchmarks(profile: str = "quick", only: str | None = None, maps_dir: Path | None = None,
                   json_path: Path | None = None, workers: int | None = None, progress: TextIO | None = None
                   ) -> dict:
    """Run the selected cases and return the benchmarks document (also written to ``json_path``)."""
    sel, unknown = select(only)
    if unknown:
        known = sorted({c.group for c in cases().values()} | set(cases()))
        raise ValueError(f"unknown benchmark id(s) {', '.join(unknown)}; available: {', '.join(known)}")
    if maps_dir is None and json_path is not None:
        maps_dir = Path(json_path).parent / "maps"
    nw = workers or max(1, min(len(sel), max(1, (os.cpu_count() or 2) // 2)))
    t0 = time.perf_counter()
    results: dict[str, tuple[list[dict], float, str | None]] = {}
    order = sorted(sel, key=lambda c: -c.weight)
    if nw == 1:
        for c in order:
            cid, rows, rt, err = _worker(c.id, profile, str(maps_dir) if maps_dir else None)
            results[cid] = (rows, rt, err)
            if progress:
                print(f"  {cid:<5} done in {rt:6.1f} s" + (" (ERROR)" if err else ""), file=progress, flush=True)
    else:
        ctx = mp.get_context("spawn")
        with cf.ProcessPoolExecutor(max_workers=nw, mp_context=ctx) as ex:
            futs = {ex.submit(_worker, c.id, profile, str(maps_dir) if maps_dir else None): c for c in order}
            for f in cf.as_completed(futs):
                cid, rows, rt, err = f.result()
                results[cid] = (rows, rt, err)
                if progress:
                    print(f"  {cid:<5} done in {rt:6.1f} s" + (" (ERROR)" if err else ""), file=progress, flush=True)
    rows: list[dict] = []
    case_info = []
    for c in sel:
        r, rt, err = results[c.id]
        if err:
            r = _error_rows(c, err)
        rows.extend(r)
        case_info.append({"id": c.id, "group": c.group, "title": c.title, "kind": c.kind, "runtime_s": rt,
                          "error": err.splitlines()[0] if err else None})
    doc = {"schema": SCHEMA, "profile": profile, "created": dt.datetime.now(dt.timezone.utc).isoformat(),
           "tool_version": __version__, "machine": machine_info(), "wall_time_s": time.perf_counter() - t0,
           "workers": nw, "cases": case_info, "rows": rows,
           "summary": summarise(rows)}
    if json_path is not None:
        json_path = Path(json_path)
        json_path.parent.mkdir(parents=True, exist_ok=True)
        for r in rows:
            if r.get("map_file"):
                mf = Path(r["map_file"])
                try:
                    r["map_file"] = os.path.relpath(mf, json_path.parent)
                except ValueError:
                    r["map_file"] = str(mf)
        import json
        json_path.write_text(json.dumps(doc, indent=1, default=_json_default))
    return doc


def _json_default(o):
    import numpy as np
    if isinstance(o, (np.floating, np.integer)):
        return o.item()
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, complex):
        return [o.real, o.imag]
    raise TypeError(type(o))


def summarise(rows: list[dict]) -> dict:
    n_pass = sum(r["status"] == "PASS" for r in rows)
    n_fail = sum(r["status"] == "FAIL" for r in rows)
    n_sr = sum(r["status"] == "SELF-REF" for r in rows)
    n_sr_ok = sum(r["status"] == "SELF-REF" and r.get("self_ref_ok") is True for r in rows)
    n_nr = sum(r["status"] == "NOT RUN" for r in rows)
    return {"passed": n_pass, "failed": n_fail, "self_ref": n_sr, "self_ref_converged": n_sr_ok, "not_run": n_nr}


# ---------------------------------------------------------------------------------------------
# printing
# ---------------------------------------------------------------------------------------------
def _fmt(v, unit: str | None) -> str:
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return "-"
    a = abs(v)
    if unit in ("ohm", "1", None) and 1e-3 <= a < 1e5:
        return f"{v:.5g}"
    return f"{v:.5e}"


def print_table(doc: dict, out: TextIO = sys.stdout) -> None:
    """The pass/fail table. SELF-REF rows show 'SELF-REF ok' / 'SELF-REF NOT CONVERGED', never PASS."""
    hdr = (f"{'benchmark':<9} {'quantity':<10} {'tool value':>13} {'reference':>13} {'unit':<6} {'error %':>9} "
           f"{'tol %':>6}  {'status':<28} {'loc. err mm':>11}  reference source")
    m = doc["machine"]
    print(f"pcb-em-sim {doc['tool_version']} benchmarks, profile {doc['profile']}, {str(doc.get('created', ''))[:19]} "
          f"UTC; machine: {m.get('cpu')} ({m.get('cores')} cores, {m.get('ram_gb', 0):g} GB, {m.get('os')}, Python "
          f"{m.get('python')}), {doc.get('workers')} workers; wall time {doc['wall_time_s']:.1f} s", file=out)
    print(hdr, file=out)
    print("-" * len(hdr), file=out)
    for r in doc["rows"]:
        if r["status"] == "SELF-REF":
            st = "SELF-REF ok" if r.get("self_ref_ok") else "SELF-REF NOT CONVERGED"
            if r.get("convergence_note"):
                st += f" ({r['convergence_note']})"
            src = "own converged solution (not validated)"
        else:
            st = r["status"]
            src = r.get("reference_source") or ""
        is_l2 = r["quantity"].endswith("L2")       # map rows: the value IS the relative L2 difference
        err = "-" if r.get("error_pct") is None else (f"L2 {abs(r['error_pct']):.3f}" if is_l2
                                                      else f"{r['error_pct']:+.3f}")
        tol = "-" if r.get("tolerance_pct") is None else f"{r['tolerance_pct']:g}"
        if r.get("tolerance_source") == "tool":
            tol += "*"           # the tool's own self-ref acceptance level (not from the brief)
        loc = "-" if r.get("peak_location_error_mm") is None else f"{r['peak_location_error_mm']:.4f}"
        print(f"{r['benchmark']:<9} {r['quantity']:<10} {_fmt(r.get('tool_value'), r.get('unit')):>13} "
              f"{'-' if is_l2 else _fmt(r.get('reference_value'), r.get('unit')):>13} {str(r.get('unit') or '-'):<6} {err:>9} "
              f"{tol:>6}  {st:<28} {loc:>11}  {src[:70]}", file=out)
    s = doc["summary"]
    print("-" * len(hdr), file=out)
    print(f"{s['passed']} passed, {s['failed']} failed; {s['self_ref']} SELF-REF rows "
          f"({s['self_ref_converged']} converged within tolerance; self-referenced, not validated against "
          f"COMSOL/Maxwell)", file=out)
    if s.get("not_run"):
        print(f"{s['not_run']} optional row(s) NOT RUN (tier 2 needs DOLFINx: create the conda environment from "
              "environment.yml, see README)", file=out)
    if any(r["quantity"].endswith("L2") for r in doc["rows"]):
        print("map rows (..._L2): the value is the relative L2 difference of the map itself; the error column shows "
              "it in % ('L2 x'), against the 10 % tolerance", file=out)
    if any(r.get("tolerance_source") == "tool" for r in doc["rows"]):
        print("* tool's own self-ref acceptance level (C/L matrix entries 3 %, NEXT/FEXT 10 %); the brief fixes "
              "none for these quantities", file=out)
    errs = [c for c in doc.get("cases", []) if c.get("error")]
    for c in errs:
        print(f"error in {c['id']}: {c['error']}", file=out)
