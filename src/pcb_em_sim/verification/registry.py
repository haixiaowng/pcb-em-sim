"""Benchmark registry and result rows (interfaces.md section 5).

A benchmark case registers a :class:`Case` with ``@register``: its id (``V1a``), group (``V1``), whether its
reference is exact (``exact``) or the tool's own converged solution (``self-ref``), a model builder returning
the :class:`~pcb_em_sim.verification.model.ReferenceModel` and a ``run(profile, maps_dir)`` returning rows.
Case modules are listed in :data:`CASE_MODULES`; later jobs append theirs.
"""
from __future__ import annotations

import importlib
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .model import ReferenceModel
from .references import reference, tolerance, tolerance_source

#: modules that register cases when imported (J5 adds the PEEC / Biot-Savart / tier-2 cases)
CASE_MODULES = ["pcb_em_sim.verification.cases_fem2d", "pcb_em_sim.verification.cases_dc",
                "pcb_em_sim.verification.cases_magnetic", "pcb_em_sim.verification.cases_thermal_pdn"]

PROFILES = ("quick", "full")


@dataclass
class Case:
    id: str
    group: str
    title: str
    kind: str                                      # exact | self-ref
    quantities: list[str]
    model: Callable[[], ReferenceModel]
    run: Callable[[str, Path | None], list[dict]]
    weight: float = 1.0                            # rough relative run time (scheduling: longest first)
    exportable: bool = True                        # export-reference renders it (T1/P1: closed-form references)


_REGISTRY: dict[str, Case] = {}


def register(case: Case) -> Case:
    _REGISTRY[case.id] = case
    return case


def cases() -> dict[str, Case]:
    """All registered cases (imports the case modules once)."""
    for mod in CASE_MODULES:
        try:
            importlib.import_module(mod)
        except ModuleNotFoundError as e:
            if e.name != mod:
                raise
    return dict(sorted(_REGISTRY.items(), key=lambda kv: _sort_key(kv[0])))


def _sort_key(cid: str) -> tuple:
    num = int("".join(ch for ch in cid[1:] if ch.isdigit()) or 0)
    return (cid[0], num, cid)


def select(only: str | None) -> tuple[list[Case], list[str]]:
    """Cases for ``--only V1,V4b,...`` (group or case ids); returns (cases, unknown ids)."""
    allc = cases()
    if not only:
        return list(allc.values()), []
    out, unknown = [], []
    for tok in [t.strip() for t in only.split(",") if t.strip()]:
        hit = [c for c in allc.values() if c.id.lower() == tok.lower() or c.group.lower() == tok.lower()]
        if not hit:
            unknown.append(tok)
        for c in hit:
            if c not in out:
                out.append(c)
    return sorted(out, key=lambda c: _sort_key(c.id)), unknown


# ---------------------------------------------------------------------------------------------
# rows
# ---------------------------------------------------------------------------------------------
def exact_row(case_id: str, quantity: str, value: float, unit: str, prov: dict, *,
              location: list[float] | None = None, map_file: str | None = None,
              ref_quantity: str | None = None, mirror_xy: bool = False) -> dict:
    """A row compared against the pinned reference: PASS/FAIL within the pinned tolerance (``ref_quantity``:
    compare against another quantity's pinned value, e.g. V5a ``L_dc_tier2`` against ``L_dc``). ``mirror_xy``: the
    geometry is symmetric about x = 0 and y = 0, so the mirror images of the pinned peak location are equally valid
    (a map of a centred loop has two or four equal peaks; which grid point wins the tie is rounding)."""
    ref = reference(case_id, ref_quantity or quantity)
    if ref is None:
        raise KeyError(f"no pinned reference for {case_id} {quantity}")
    tol = float(ref["tolerance_pct"])
    err = 100.0 * (value - ref["value"]) / abs(ref["value"]) if ref["value"] else float("nan")
    row = {"benchmark": case_id, "quantity": quantity, "tool_value": float(value),
           "reference_value": float(ref["value"]), "unit": unit, "error_pct": err, "tolerance_pct": tol, "tolerance_source": tolerance_source(quantity),
           "status": "PASS" if abs(err) <= tol else "FAIL", "self_ref_ok": None,
           "reference_source": ref["source"], "tool_location_m": location, "peak_location_error_mm": None,
           "map_file": map_file, "provenance": prov}
    if location is not None and "peak_location_m" in ref:
        cands = ref["peak_location_m"]
        if isinstance(cands[0], (int, float)):
            cands = [cands]
        if mirror_xy:
            cands = [[sx * c[0], sy * c[1]] for c in cands for sx in (1, -1) for sy in (1, -1)]
        d = min(math.dist(location[:2], c[:2]) for c in cands)
        row["peak_location_error_mm"] = d * 1e3
        lt = max(ref.get("location_tolerance_m", 1e-4), 2 * (prov.get("h_peak_m") or 0.0))
        row["location_tolerance_mm"] = lt * 1e3
        if d > lt:
            row["status"] = "FAIL"
    return row


def self_ref_row(case_id: str, quantity: str, value: float, unit: str, prov: dict, *,
                 converged: float | None = None, tol: float | None = None, location: list[float] | None = None,
                 map_file: str | None = None, error_pct: float | None = None) -> dict:
    """A SELF-REF row: compared with the tool's own converged (Richardson) value from ``prov["convergence"]``
    (or ``converged``); never PASS. ``self_ref_ok`` = |error| within the quantity's tolerance."""
    tol = tolerance(quantity) if tol is None else tol
    conv = prov.get("convergence") or {}
    ref = conv.get("extrapolated") if converged is None else converged
    non_monotone = converged is None and error_pct is None and conv.get("monotone") is False
    if non_monotone:
        # no extrapolation exists: comparing the finest value with itself would always give 0 %; use the
        # largest recent mesh-to-mesh change instead
        error_pct = float(conv.get("error_estimate_pct") or 0.0)
    elif error_pct is None:
        error_pct = 100.0 * (value - ref) / abs(ref) if ref else float("nan")
    est = conv.get("error_estimate_pct")
    ok = bool(math.isfinite(error_pct) and abs(error_pct) <= tol and (est is None or est <= tol))
    nlev = len(conv.get("levels", []))
    return {"benchmark": case_id, "quantity": quantity, "tool_value": float(value),
            "reference_value": None if ref is None else float(ref), "unit": unit, "error_pct": error_pct,
            "tolerance_pct": tol, "tolerance_source": tolerance_source(quantity), "status": "SELF-REF", "self_ref_ok": ok,
            "convergence_note": "non-monotone" if non_monotone else None,
            "error_estimate_pct": est,
            "reference_source": f"SELF-REF: the tool's own converged solution (Richardson over {nlev} mesh levels); "
                                "not validated against COMSOL/Maxwell until reference files are supplied",
            "tool_location_m": location, "peak_location_error_mm": None, "map_file": map_file,
            "provenance": prov}


def analytic_row(case_id: str, quantity: str, value: float, reference_value: float, unit: str, prov: dict, *,
                 tolerance_pct: float, source: str) -> dict:
    """A row compared against a closed-form reference computed in the case itself (T1, P1: nice-to-have
    benchmarks with their own tolerance, not in the pinned V1-V8 reference file). PASS when |error| <= tolerance."""
    err = 100.0 * (value - reference_value) / abs(reference_value) if reference_value else float("nan")
    return {"benchmark": case_id, "quantity": quantity, "tool_value": float(value),
            "reference_value": float(reference_value), "unit": unit, "error_pct": err,
            "tolerance_pct": float(tolerance_pct), "tolerance_source": "brief (J10: T1/P1 own 5 % tolerance)",
            "status": "PASS" if math.isfinite(err) and abs(err) <= tolerance_pct else "FAIL", "self_ref_ok": None,
            "reference_source": source, "tool_location_m": None, "peak_location_error_mm": None, "map_file": None,
            "provenance": prov}
