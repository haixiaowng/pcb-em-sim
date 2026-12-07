"""Tier-1 2D cross-section FEM on coarse meshes (fast): signs, symmetry, accuracy envelopes (job J4)."""
import numpy as np
import pytest

from pcb_em_sim.solvers import fem2d as F
from pcb_em_sim.solvers import xsection as X
from pcb_em_sim.solvers.convergence import richardson
from pcb_em_sim.tier0 import closed_forms as T0


def test_richardson_second_order():
    vals = [1 + 0.04, 1 + 0.01, 1 + 0.0025]       # error ~ h^2
    c = richardson(vals, [4, 2, 1])
    assert c["observed_order"] == pytest.approx(2.0)
    assert c["extrapolated"] == pytest.approx(1.0)
    assert c["monotone"] is True
    osc = richardson([1.0, 1.1, 1.05], [4, 2, 1])
    assert osc["monotone"] is False and osc["extrapolated"] == 1.05


def test_microstrip_coarse_within_tolerance():
    w, h, er, W = 3e-3, 1.6e-3, 4.4, 0.2
    xs = F.CrossSection(("box", -W, 0, W, W), [F.Conductor("s", "strip", -w / 2, h, w)],
                        [F.Region("sub", "rect", (-W, 0, W, h), er)])
    r = F.capacitance_matrix(xs, F.MeshSpec(w / 150, W / 20, w / 20, W / 2).scaled(2))
    lp = F.line_parameters(r["C"], r["C0"])
    z, ee = T0.hammerstad_jensen_raw(w, h, 0, er)
    assert lp["Z0"] == pytest.approx(z, rel=0.005)
    assert lp["eeff"] == pytest.approx(ee, rel=0.005)


def test_coupled_matrix_signs_and_symmetry():
    w, s, h, er, W = 3e-3, 0.2e-3, 1.6e-3, 4.4, 0.2
    xs = F.CrossSection(("box", -W, 0, W, W), [F.Conductor("a", "strip", -s / 2 - w, h, w),
                                                F.Conductor("b", "strip", s / 2, h, w)],
                        [F.Region("sub", "rect", (-W, 0, W, h), er)])
    r = F.capacitance_matrix(xs, F.MeshSpec(s / 20, W / 20, s / 4, W / 2).scaled(2))
    C = r["C"]
    assert C[0, 0] > 0 and C[0, 1] < 0 and C[0, 1] == pytest.approx(C[1, 0], rel=1e-9)
    lp = F.line_parameters(r["C"], r["C0"])
    assert lp["Z0_even"] > lp["Z0_odd"] > 0 and lp["L12"] > 0
    assert 0 < lp["NEXT"] < 0.5 and lp["FEXT"] < 0            # inhomogeneous microstrip: FEXT negative


def test_peak_field_two_cylinders_and_location():
    a, D, V, Rb = 0.5e-3, 3e-3, 1000.0, 60e-3
    xs = F.CrossSection(("half_disk", Rb), [F.Conductor("c", "circle", D / 2, 0, r=a)], symmetry="odd")
    r = F.peak_surface_field(xs, F.MeshSpec(a / 100, Rb / 15, a / 10, Rb / 2).scaled(2), {"c": V / 2})
    assert r["E_peak"] == pytest.approx(T0.two_cylinder_peak_e(a, D, V), rel=0.04)
    assert np.hypot(r["location"][0] - (D / 2 - a), r["location"][1]) < 1e-4


def test_stadium_conductor_on_laminate_converges():
    r = X.clearance_gap(100.0, 0.3e-3, h=0.8e-3, scales=(1.0, 0.5))
    e = r["E_peak"]
    assert abs(e["provenance"]["convergence"]["last_change_pct"]) < 5
    assert e["value"] > 100 / 0.3e-3                    # peak above the average V/gap
    assert e["provenance"]["h_peak_m"] < 2e-6


def test_ac_resistance_round_wire_and_pair():
    d, f = 1e-3, 1e6
    dl = T0.skin_depth(f)
    xs = F.CrossSection(("disk", d), [F.Conductor("w", "circle", 0, 0, r=d / 2)])
    r = F.ac_resistance(xs, F.MeshSpec(dl / 6, d / 16, 2 * dl, 0.3 * d, lc_inside=d / 16).scaled(4), f, {"w": 1.0})
    assert r["per_conductor"]["w"]["Rac_Rdc"] == pytest.approx(T0.wire_rac_ratio_raw(d, f)[0], rel=0.01)
    xs2 = F.CrossSection(("disk", 20e-3), [F.Conductor("a", "circle", -0.75e-3, 0, r=d / 2),
                                           F.Conductor("b", "circle", 0.75e-3, 0, r=d / 2)])
    r2 = F.ac_resistance(xs2, F.MeshSpec(dl / 6, 1e-3, 2 * dl, 5e-3, lc_inside=d / 16).scaled(4), f,
                         {"a": 1.0, "b": -1.0})
    # proximity effect raises the ratio above the isolated wire's
    assert r2["per_conductor"]["a"]["Rac_Rdc"] > r["per_conductor"]["w"]["Rac_Rdc"] * 1.1
    assert r2["L_loop_per_m"] > 0


def test_xsection_microstrip_with_mask_lowers_z0():
    a = X.microstrip(0.3e-3, 0.2e-3, 35e-6, 4.2, scales=(2.0,))
    b = X.microstrip(0.3e-3, 0.2e-3, 35e-6, 4.2, mask=(20e-6, 3.5), scales=(2.0,))
    assert b["Z0"]["value"] < a["Z0"]["value"] and b["eeff"]["value"] > a["eeff"]["value"]
    assert a["Z0"]["provenance"]["tier"] == 1 and a["Z0"]["provenance"]["dofs"] > 0


def test_clearance_wide_traces_wide_gap_converges_and_bound_holds():
    """Regression: 5 mm traces 3 mm apart once gave 7e7 V/m on the coarse level (slivers from a too steep size
    grading in the large box) and 3e6 V/m on the fine one (sparse distance sampling along long edges)."""
    r = X.clearance_gap(100.0, 3e-3, t=35e-6, w1=5e-3)["E_peak"]
    lv = [L["value"] for L in r["provenance"]["convergence"]["levels"]]
    assert abs(lv[0] / lv[1] - 1) < 0.05 and 2.0e5 < r["value"] < 3.2e5
    assert abs(r["provenance"]["location_local_m"][0]) == pytest.approx(1.5e-3, abs=50e-6)   # gap-facing edge
    bound = [c for c in r["provenance"]["cross_checks"] if "bound" in c["method"]][0]["value"]
    assert bound > r["value"]
