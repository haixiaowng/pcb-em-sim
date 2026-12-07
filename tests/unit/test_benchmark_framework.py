"""Benchmark framework: registry, model JSON, row statuses, table labels (job J4)."""
import io
import json

import pytest

from pcb_em_sim.verification import registry as R
from pcb_em_sim.verification.model import SCHEMA, ReferenceModel
from pcb_em_sim.verification.runner import print_table, summarise

J4_CASES = ["V1a", "V1b", "V2", "V3", "V4a", "V4b", "V6a", "V6b", "V6c", "V7a", "V7b"]


def test_registry_has_j4_cases_and_selection():
    ids = set(R.cases())
    assert set(J4_CASES) <= ids
    sel, unknown = R.select("V1,V4b,v7")
    assert [c.id for c in sel] == ["V1a", "V1b", "V4b", "V7a", "V7b"] and not unknown
    assert R.select("V99")[1] == ["V99"]


@pytest.mark.parametrize("cid", J4_CASES)
def test_models_serialise_with_numbers_in_si(cid):
    m = R.cases()[cid].model()
    d = json.loads(json.dumps(m.to_json()))
    assert d["schema"] == SCHEMA and d["id"] == cid and d["units"] == "SI"
    for k in ("geometry", "materials", "excitations", "probes", "outputs"):
        assert isinstance(d[k], list) and d[k], f"{cid}: {k} empty"
    names = {g["name"] for g in d["geometry"]}
    for e in d["excitations"]:
        assert e["target"] in names or e["target"].endswith("_rim"), f"{cid}: excitation target {e['target']}"
    assert ReferenceModel.from_json(d).id == cid


def _prov():
    return {"tier": 1, "method": "m", "solver": "s", "solver_version": "v", "mesh": "x", "dofs": 1,
            "boundary_conditions": "b", "convergence": {"extrapolated": 2.0, "levels": [{}, {}, {}]}}


def test_rows_and_table_never_print_pass_for_self_ref():
    rows = [R.exact_row("V2", "Z0", 47.9, "ohm", _prov()),
            R.self_ref_row("V1b", "Z0", 2.01, "ohm", _prov()),
            R.self_ref_row("V3", "NEXT", 2.5, "1", _prov())]
    assert rows[0]["status"] == "PASS" and rows[0]["error_pct"] == pytest.approx(100 * (47.9 / 47.91243840299214 - 1), rel=1e-9)
    assert rows[1]["status"] == "SELF-REF" and rows[1]["self_ref_ok"] is True
    assert rows[2]["self_ref_ok"] is False                       # 25 % off its converged value
    doc = {"tool_version": "t", "profile": "quick", "machine": {"cpu": "c", "cores": 1}, "wall_time_s": 1.0,
           "rows": rows, "summary": summarise(rows)}
    buf = io.StringIO()
    print_table(doc, buf)
    for line in buf.getvalue().splitlines():
        if line.startswith(("V1b", "V3")):
            assert " PASS" not in line.upper() and "SELF-REF" in line
    assert "1 passed, 0 failed" in buf.getvalue()


def test_peak_location_check_fails_far_location():
    p = _prov() | {"h_peak_m": 1e-6}
    ok = R.exact_row("V7a", "E_peak", 8.03e5, "V/m", p, location=[0.001, 0.0])
    bad = R.exact_row("V7a", "E_peak", 8.03e5, "V/m", p, location=[0.0015, 0.0005])
    assert ok["status"] == "PASS" and bad["status"] == "FAIL" and bad["peak_location_error_mm"] > 0.1


def test_swinging_sequence_is_not_reported_converged():
    """A non-monotone mesh sequence has no extrapolation: the self-ref error must be the mesh-to-mesh swing,
    not 0 % (finest value compared with itself)."""
    from pcb_em_sim.solvers.convergence import richardson
    conv = richardson([50.0, 54.0, 50.5], [4, 2, 1])               # swings by 8 %, more than the 3 % Z0 tolerance
    assert conv["monotone"] is False and conv["error_estimate_pct"] > 7
    row = R.self_ref_row("V1b", "Z0", 50.5, "ohm", _prov() | {"convergence": conv})
    assert row["self_ref_ok"] is False and row["convergence_note"] == "non-monotone"
    assert row["error_pct"] == pytest.approx(conv["error_estimate_pct"])
    small = richardson([50.0, 50.02, 50.01], [4, 2, 1])             # tiny swing: fine, but still labelled
    ok = R.self_ref_row("V1b", "Z0", 50.01, "ohm", _prov() | {"convergence": small})
    assert ok["self_ref_ok"] is True and ok["convergence_note"] == "non-monotone" and ok["error_pct"] > 0
    stalled = richardson([50.0, 51.0, 51.0], [4, 2, 1])             # d2 == 0: uncertainty from the earlier change
    assert stalled["error_estimate_pct"] == pytest.approx(100 / 51, rel=1e-6)
    buf = io.StringIO()
    print_table({"tool_version": "t", "profile": "quick", "machine": {"cpu": "c", "cores": 1}, "wall_time_s": 1.0,
                 "rows": [row], "summary": summarise([row])}, buf)
    assert "NOT CONVERGED (non-monotone)" in buf.getvalue()


def test_tool_acceptance_levels_are_marked():
    from pcb_em_sim.verification.references import tolerance_source
    assert tolerance_source("NEXT") == "tool" and tolerance_source("C12") == "tool" and tolerance_source("Z0") == "brief"
    row = R.self_ref_row("V3", "FEXT", 1.0, "1", _prov())
    assert row["tolerance_source"] == "tool" and row["tolerance_pct"] == 10.0
