"""Tier-0 closed forms: pinned references reproduce, validity ranges flag out-of-range use (job J4)."""
import json
import math
from pathlib import Path

import numpy as np
import pytest

from pcb_em_sim.tier0 import closed_forms as T0

REFS = {(c["id"], c["quantity"]): c for c in json.loads(
    (Path(__file__).resolve().parents[2] / "src/pcb_em_sim/data/reference_values.json").read_text())["cases"]}


def test_hammerstad_jensen_matches_pinned_v1a():
    r = T0.hammerstad_jensen(3e-3, 1.6e-3, 0.0, 4.4)
    assert r["Z0"].value == pytest.approx(REFS[("V1a", "Z0")]["value"], rel=1e-12)
    assert r["eeff"].value == pytest.approx(REFS[("V1a", "eeff")]["value"], rel=1e-12)
    p = r["Z0"].provenance
    assert p["tier"] == 0 and "Hammerstad" in p["method"] and p["validity"]["in_range"]


def test_hammerstad_jensen_thickness_correction_matches_j1():
    z, ee = T0.hammerstad_jensen_raw(3e-3, 1.6e-3, 35e-6, 4.4)
    assert z == pytest.approx(50.166, abs=2e-3)       # J1 trial table
    assert ee == pytest.approx(3.3008, abs=2e-4)


def test_cohn_and_ipc_comparison_label():
    assert T0.cohn_stripline(0.5e-3, 1e-3, 4.4).value == pytest.approx(REFS[("V2", "Z0")]["value"], rel=1e-12)
    ipc = T0.ipc2141_stripline(0.5e-3, 1e-3, 0.0, 4.4)
    assert ipc.provenance["comparison_only"] is True
    assert 100 * (ipc.value / REFS[("V2", "Z0")]["value"] - 1) == pytest.approx(-6.98, abs=0.05)


def test_out_of_range_is_flagged():
    v = T0.ipc2141_microstrip(10e-3, 1e-3, 35e-6, 4.4)      # w/h = 10 > 2
    assert not v.in_range
    assert any("w_over_h" in s for s in v.provenance["validity"]["violations"])
    kj = T0.kirschning_jansen_coupled(3e-3, 0.2e-3, 1.6e-3, 4.4, t=35e-6)
    assert not kj["Z0_odd"].in_range                        # thickness not modelled


def test_kirschning_jansen_close_to_fem():
    r = T0.kirschning_jansen_coupled_raw(3e-3, 0.2e-3, 1.6e-3, 4.4)
    assert r["Z0_odd"] == pytest.approx(31.61, rel=0.006)  # J1 2D FEM, KJ stated accuracy 0.6 %
    assert r["Z0_even"] > r["Z0_odd"]


def test_exact_references():
    assert T0.wire_rac_ratio(1e-3, 1e6).value == pytest.approx(REFS[("V6a", "Rac_Rdc")]["value"], rel=1e-12)
    assert T0.annulus_resistance(0.15e-3, 10e-3, 35e-6).value == pytest.approx(REFS[("V4a", "R_dc")]["value"])
    assert T0.two_cylinder_peak_e(0.5e-3, 3e-3, 1000) == pytest.approx(REFS[("V7a", "E_peak")]["value"])
    assert T0.rect_loop_inductance(0.02, 0.01, 0.25e-3, dc=True).value == pytest.approx(
        REFS[("V5a", "L_dc")]["value"], rel=1e-12)
    assert T0.loop_axis_h(0.01, 0.005, 1.0) == pytest.approx(REFS[("V8a", "H")]["value"])


def test_biot_savart_rectangle_and_vectorised():
    corners = REFS[("V8b", "H_peak")]["geometry"]["loop_corners_m"]
    H = T0.biot_savart_polyline(corners, 1.0, [0, 0, 0.005])
    assert H[2] == pytest.approx(REFS[("V8b", "H_center")]["value"], rel=1e-12)
    pts = np.array([[0, 0, 0.005], [0.001, 0.002, 0.005]])
    assert T0.biot_savart_polyline(corners, 1.0, pts).shape == (2, 3)


def test_trace_rdc_and_skin():
    assert T0.trace_rdc(0.25e-3, 35e-6, 0.1).value == pytest.approx(0.1966, rel=1e-3)
    d = T0.skin_depth(1e6)
    assert d == pytest.approx(66.0e-6, rel=1e-2)
    assert T0.trace_rac(1e-3, 35e-6, 1e3).value == pytest.approx(1.0)     # thin vs skin depth -> 1
    assert T0.trace_rac(1e-3, 35e-6, 100e6).value > 1.5


def test_clearance_screen_is_screen_only():
    v = T0.clearance_screen(1000, 2e-3, e_limit=1e6)
    assert v.value == 5e5 and v.provenance["screen_only"] and v.provenance["flag"] is True
    assert v.provenance["copper_t_assumed"] is True
    assert T0.clearance_screen(100, 2e-3, e_limit=1e6).provenance["flag"] is False
    # V7b (1 oz, 0.5 mm, 1000 V): the FEM peak is 6.94 MV/m = 3.5 x V/gap, so 3 x V/gap alone would miss it;
    # the rounded-edge bound must stay above the FEM peak
    b = T0.clearance_screen(1000, 0.5e-3, e_limit=6.5e6, copper_t=35e-6)
    assert b.provenance["E_bound_v_per_m"] > 6.94e6 and b.provenance["flag"] is True
    # a nearby plane raises the bound (edge-to-plane field at the full voltage)
    pl = T0.clearance_screen(100, 2e-3, copper_t=35e-6, plane_distance=0.1e-3)
    assert pl.provenance["E_bound_v_per_m"] > 1.34e6 * 1.2
    assert math.isclose(100 * (v.value / T0.two_cylinder_peak_e(0.5e-3, 2.5e-3, 1000) - 1), -37.7, abs_tol=50)


def test_skin_shell_cross_check_not_applicable_when_misleading():
    thin = T0.trace_rac_cross_check(1e-3, 35e-6, 10e6, return_plane=True)      # V6c: delta 20.9 um > t/2
    assert thin["value"] is None and thin["applicable"] is False and "t/delta" in thin["note"]
    thick = T0.trace_rac_cross_check(1e-3, 105e-6, 100e6)                     # t/delta = 16, isolated
    assert thick["applicable"] is True and thick["value"] > 1.5
