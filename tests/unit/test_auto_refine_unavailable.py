"""Full profile without DOLFINx: the automatic tier-2 refinement is skipped, not fatal (J9)."""
from pcb_em_sim.analysis.orchestrator import auto_refinements_unavailable


def test_auto_refinement_without_tier2_is_reported_not_run():
    findings = [{"id": "loops:loop_L:buck:1MHz", "loop": "buck_Q1_Q2_commutation"}]
    out = auto_refinements_unavailable(["finding:loops:loop_L:buck:1MHz"], findings)
    assert len(out) == 1
    r = out[0]
    assert r["status"] == "tier2_unavailable" and r["auto"] is True
    assert r["loop"] == "buck_Q1_Q2_commutation" and r["difference_pct"] is None
    assert "environment.yml" in r["message"]
