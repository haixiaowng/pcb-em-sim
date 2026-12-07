"""Pinned benchmark references (``src/pcb_em_sim/data/reference_values.json``, read only) and tolerances."""
from __future__ import annotations

import functools
import json
from importlib import resources

#: tolerance (%) per quantity for rows that have no pinned entry (self-ref cases); the brief's fixed values
TOLERANCE_PCT = {
    "Z0": 3.0, "eeff": 3.0, "Z0_even": 3.0, "Z0_odd": 3.0, "C11": 3.0, "C12": 3.0, "L11": 3.0, "L12": 3.0,
    "NEXT": 10.0, "FEXT": 10.0, "R_dc": 3.0, "V_probe": 3.0, "J_map_L2": 10.0, "L_dc": 5.0, "L_1MHz": 5.0,
    "Rac_Rdc": 10.0, "E_peak": 10.0, "H": 10.0, "H_center": 10.0, "H_peak": 10.0, "map_L2": 10.0,
}


# quantities whose acceptance level is the tool's own choice for SELF-REF rows (the brief fixes none for them)
TOOL_ACCEPTANCE = {"C11", "C12", "C22", "L11", "L12", "L22", "NEXT", "FEXT"}


def tolerance_source(quantity: str) -> str:
    """'brief' for the fixed tolerances of the brief, 'tool' for the tool's own self-ref acceptance levels."""
    return "tool" if quantity in TOOL_ACCEPTANCE else "brief"


@functools.lru_cache(maxsize=1)
def pinned() -> dict:
    """The pinned reference file as a dict."""
    txt = resources.files("pcb_em_sim.data").joinpath("reference_values.json").read_text()
    return json.loads(txt)


def reference(case_id: str, quantity: str) -> dict | None:
    """Pinned entry for (case, quantity) or None (self-ref cases have none)."""
    for c in pinned()["cases"]:
        if c["id"] == case_id and c["quantity"] == quantity:
            return c
    return None


def tolerance(quantity: str) -> float:
    """Tolerance in % for a quantity (``V_probe3`` -> ``V_probe``)."""
    q = quantity.rstrip("0123456789") if quantity.startswith("V_probe") else quantity
    return TOLERANCE_PCT.get(q, 10.0)
