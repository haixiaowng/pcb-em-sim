"""HTML report (J7): self-contained page from a synthetic results document, unit formatting."""
from __future__ import annotations

import html
import json
import re

import pytest

from pcb_em_sim.report.html import fmt_num, fmt_value, render_from_run, write_report

LAYERS = ["F.Cu", "In1.Cu", "B.Cu"]


def _prov(tier=1):
    return {"tier": tier, "method": "synthetic", "solver": "test", "solver_version": "0", "mesh": "3 x 3",
            "dofs": 9, "frequency_hz": 0.0, "boundary_conditions": "none",
            "convergence": {"method": "Richardson", "levels": [{"value": 1.0, "dofs": 4}, {"value": 1.01, "dofs": 9}],
                            "error_estimate_pct": 1.0}, "entities": [{"kind": "net", "name": "GND"}]}


@pytest.fixture()
def run(tmp_path):
    (tmp_path / "maps").mkdir()
    vals = [[None, 1e6, 2e6, 3e6], [0.0, 5e6, 4e7, None], [1e5, 2e5, 3e5, 4e5]]
    m = {"schema": "pcbem.map/1", "id": "dc_J_F.Cu", "quantity": "J", "unit": "A/m^2", "layer": "F.Cu",
         "x0": 0.01, "y0": 0.02, "dx": 0.001, "dy": 0.001, "nx": 4, "ny": 3, "height_m": None, "signed": False,
         "description": "synthetic |J|", "min": 0.0, "max": 4e7, "values": vals}
    (tmp_path / "maps" / "dc_J_F.Cu.json").write_text(json.dumps(m))
    sv = dict(m, id="sv", quantity="V_drop", unit="V", signed=True, min=-1e-3, max=2e-3,
              values=[[-1e-3, 0.0, 1e-3, 2e-3]] * 3)
    (tmp_path / "maps" / "sv.json").write_text(json.dumps(sv))
    results = [
        {"id": "J_max:GND", "quantity": "J_max", "value": 4.25e7, "unit": "A/m^2", "tier": 1, "nets": ["GND"],
         "location": {"x_m": 0.012, "y_m": 0.021, "layer": "F.Cu", "bbox_m": None}, "provenance": _prov()},
        {"id": "J_max:GND:after", "quantity": "J_max", "value": 3.0e7, "unit": "A/m^2", "tier": 1, "nets": ["GND"],
         "location": None, "provenance": _prov()},
        {"id": "loop_L:a:dc", "quantity": "loop_L", "value": 2.67e-9, "unit": "H", "tier": 1, "nets": [],
         "location": None, "provenance": _prov()},
        {"id": "loop_L:a:tier2", "quantity": "loop_L", "value": 2.70e-9, "unit": "H", "tier": 2, "nets": [],
         "location": None, "provenance": _prov(2)},
    ]
    title = 'Current density 43 A/mm^2 on <GND> & "x" (F.Cu)'
    doc = {
        "schema": "pcbem.results/1", "run_id": "t1", "created": "2026-01-01T00:00:00+00:00", "tool_version": "0",
        "board": {"name": "synth", "path": "nowhere.kicad_pcb", "bbox_m": [0.0, 0.0, 0.03, 0.03], "layers": LAYERS},
        "settings": {"profile": "smoke", "analyses": ["dc", "loops"]},
        "assumptions": [{"field": "copper_thickness[F.Cu]", "value": 3.5e-5, "unit": "m", "reason": "default",
                         "category": "stackup"},
                        {"field": "stage[x].f_sw", "value": 1e5, "unit": "Hz", "reason": "guess",
                         "category": "datasheet", "uncertain": True}],
        "thresholds": {"current_density_max_outer": {"value": 5e7, "unit": "A/m^2", "description": "peak |J|",
                                                     "source": "default"},
                       "loop_L_max": {"value": 5e-9, "unit": "H", "description": "loop L", "source": "user"}},
        "results": results,
        "findings": [{"id": "dc:J_max:GND", "rank": 1, "severity": "high", "physics": "dc", "title": title,
                      "nets": ["GND"], "location": {"x_m": 0.012, "y_m": 0.021, "layer": "F.Cu", "bbox_m": None},
                      "value": 4.25e7, "unit": "A/m^2",
                      "threshold": {"name": "current_density_max_outer", "value": 5e7, "unit": "A/m^2"},
                      "result_id": "J_max:GND",
                      "suggestion": {"text": "widen it", "action": "widen_track",
                                     "before": {"value": 4.25e7, "unit": "A/m^2", "result_id": "J_max:GND"},
                                     "after": {"value": 3.0e7, "unit": "A/m^2", "result_id": "J_max:GND:after"},
                                     "improvement_pct": 29.4}}],
        "field_maps": [{"id": "dc_J_F.Cu", "layer": "F.Cu", "quantity": "J", "unit": "A/m^2",
                        "file": "maps/dc_J_F.Cu.json", "min": 0.0, "max": 4e7, "height_m": None,
                        "provenance": {"tier": 1, "method": "synthetic", "result_ids": ["J_max:GND"]}},
                       {"id": "sv", "layer": "B.Cu", "quantity": "V_drop", "unit": "V", "file": "maps/sv.json",
                        "min": -1e-3, "max": 2e-3},
                       {"id": "missing", "layer": "B.Cu", "quantity": "H", "unit": "A/m", "file": "maps/nope.json"}],
        "tables": {"impedance": [], "ir_drop": [], "clearance": [],
                   "loop_inductance": [{"loop": "a", "description": "C1 -> U1", "L_dc_h": 2.67e-9,
                                        "result_id_dc": "loop_L:a:dc", "L_1MHz_h": None, "R_dc_ohm": 1.4e-3}],
                   "ac_resistance": []},
        "refinements": [{"id": "refine_1", "loop": "a", "quantity": "loop_L", "region": {"bbox_m": [0, 0, 0.01, 0.01]},
                         "tier1": {"value": 2.67e-9, "unit": "H", "result_id": "loop_L:a:dc", "provenance": _prov()},
                         "tier2": {"value": 2.70e-9, "unit": "H", "result_id": "loop_L:a:tier2",
                                   "provenance": _prov(2)},
                         "difference_pct": 1.1, "also": [{"quantity": "loop_R", "tier1": {"value": 1e-3, "unit": "ohm"},
                                                          "tier2": {"value": 1.1e-3, "unit": "ohm"},
                                                          "difference_pct": 10.0}]}],
        "refinements_not_run": [{"spec": "1,2,3,4", "status": "no_hot_loop", "message": "no loop in region"}],
        "recognition": {"stages": [], "power_nets": [{"net": "GND", "kind": "ground", "voltage_v": 0.0,
                                                      "voltage_reason": "name", "current_a": 2.0}]},
        "verification": {"source": "packaged", "created": "2026-01-01", "note": "SELF-REF rows are not validated",
                         "rows": [{"benchmark": "V1a", "quantity": "Z0", "tool_value": 50.6, "reference_value": 50.6,
                                   "unit": "ohm", "error_pct": 0.01, "tolerance_pct": 3.0, "status": "PASS"},
                                  {"benchmark": "V1b", "quantity": "Z0", "tool_value": 50.1, "reference_value": 50.1,
                                   "unit": "ohm", "error_pct": 0.0, "tolerance_pct": 3.0, "status": "SELF-REF",
                                   "self_ref_ok": True}]},
        "accuracy_limits": [{"tier": 1, "physics": "dc", "limit": "about 1 %"}],
    }
    manifest = {"run_id": "t1", "created": doc["created"], "board": {"name": "synth", "path": "nowhere.kicad_pcb"},
                "settings": doc["settings"], "status": "done", "steps": [{"name": "dc", "status": "done",
                                                                          "elapsed_s": 1.0, "message": "ok"}],
                "wall_time_s": 3.0, "machine": {"cpu": "test"}, "tool_version": "0"}
    (tmp_path / "results.json").write_text(json.dumps(doc))
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    return tmp_path, doc, manifest


def test_report_self_contained(run):
    path, doc, manifest = run
    out = write_report(path, doc, manifest, None)
    assert out == path / "report.html"
    h = out.read_text()
    assert not list(path.glob("*.tmp"))
    assert not re.search(r"""<(script|link|img)[^>]+(src|href)\s*=\s*["']https?://""", h, re.I)
    assert "data:image/png;base64," in h
    for L in LAYERS:
        assert L in h
    for k in doc["thresholds"]:
        assert k in h
    f = doc["findings"][0]
    assert html.escape(f["title"]) in h and f["title"] not in h  # escaped
    assert "SELF-REF (converged, not validated)" in h and "Verification" in h
    assert "Assumptions, defaults and uncertain datasheet values" in h and "uncertain" in h
    assert "Tier-2 refinements" in h and "no loop in region" in h
    assert "42.5 A/mm²" in h and "30.0 A/mm²" in h and "2.67 nH" in h
    # log-scale toggle: two images for the magnitude map; signed map gets one
    assert h.count('class="logimg"') == 1 and 'class="logt"' in h
    assert "could not be read" in h  # a missing map file is reported, not fatal
    # every provenance link resolves to an anchor
    for a in set(re.findall(r'href="#(res-\d+)"', h)):
        assert f'id="{a}"' in h


def test_render_from_run_without_board(run):
    path, _, _ = run
    out = render_from_run(path)  # board path does not exist -> board None, must not crash
    assert out.exists() and "<html" in out.read_text()


def test_no_refinements_hint(run):
    path, doc, manifest = run
    doc = dict(doc, refinements=[], refinements_not_run=[], findings=[], field_maps=[])
    h = write_report(path, doc, manifest, None).read_text()
    assert "--refine x0,y0,x1,y1" in h and "finding:&lt;id&gt;" in h
    for L in LAYERS:
        assert L in h


@pytest.mark.parametrize("value,unit,expected", [
    (1212285.2, "V/m", "1.21 kV/mm"),
    (42518486.25, "A/m^2", "42.5 A/mm²"),
    (2.6661e-9, "H", "2.67 nH"),
    (89.6004, "ohm", "89.6 Ω"),
    (1.3928e-3, "ohm", "1.39 mΩ"),
    (0.0123021, "V", "12.3 mV"),
    (1.777, "V", "1.78 V"),
    (1e5, "Hz", "100 kHz"),
    (1.5e-8, "s", "15.0 ns"),
    (2e-4, "m", "0.200 mm"),
    (3.5e-5, "m", "35.0 µm"),
    (0.014645, "m^2", "14645 mm²"),
    (2.0, "%", "2.00 %"),
    (2.938, "1", "2.94"),
    (78.01, "A/m", "78.0 A/m"),
    (0.0, "H", "0 H"),
    (999.96, "V", "1.00 kV"),
    (None, "V", "–"),
    (True, "", "yes"),
    ("C19.1/2", "", "C19.1/2"),
    ([1.0, 2.0], "V", "1.00 V, 2.00 V"),
])
def test_fmt_value(value, unit, expected):
    assert fmt_value(value, unit) == expected


def test_fmt_num():
    assert fmt_num(9.996) == "10.0"
    assert fmt_num(-0.5) == "-0.500"
    assert fmt_num(1739.0) == "1739"
    assert fmt_num(1.3e-4) == "1.30e-04"
