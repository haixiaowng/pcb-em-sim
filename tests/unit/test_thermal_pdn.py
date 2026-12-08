"""J10: 2.5D heat spreading, Joule-heat deposition, plane-pair cavity PDN, capacitor models, report plot."""
from __future__ import annotations

import math
from types import SimpleNamespace

import numpy as np
import pytest
from shapely.geometry import Point, box

from pcb_em_sim.solvers import pdn as PD
from pcb_em_sim.solvers import thermal as TH


# ---------------------------------------------------------------------------------------------- thermal
def _strip(L=40e-3, W=4e-3):
    ends = box(-L / 2 - 1e-3, -1, -L / 2 + 1e-9, 1).union(box(L / 2 - 1e-9, -1, L / 2 + 1e-3, 1))
    return box(-L / 2, -W / 2, L / 2, W / 2), ends


def test_fin_matches_exact():
    strip, ends = _strip()
    kt = TH.K_CU * 35e-6
    r = TH.solve_thermal(TH.ThermalModel(strip, [TH.ThermalLayer("cu", kt, source=1000.0)], [], h_top=10,
                                         h_bottom=10, dirichlet={"cu": ends}, h=1e-3))
    t0 = r.sample("cu", np.array([[0.0, 0.0]]))[0]
    assert t0 == pytest.approx(TH.fin_center_rise(1000.0, kt, 20.0, 40e-3), rel=2e-3)
    assert r.balance_rel < 1e-9


def test_disc_and_two_layer_exact():
    kt = TH.K_CU * 35e-6
    R = 10e-3
    rim = Point(0, 0).buffer(R * 1.01).difference(Point(0, 0).buffer(R * 0.99))
    r = TH.solve_thermal(TH.ThermalModel(Point(0, 0).buffer(R, quad_segs=64), [TH.ThermalLayer("cu", kt, source=1e3)],
                                         [], h_top=0, h_bottom=0, dirichlet={"cu": rim}, h=1e-3))
    assert r.sample("cu", np.array([[0.0, 0.0]]))[0] == pytest.approx(1e3 * R ** 2 / (4 * kt), rel=2e-3)
    strip, ends = _strip()
    r2 = TH.solve_thermal(TH.ThermalModel(strip, [TH.ThermalLayer("a", kt, source=1e3), TH.ThermalLayer("b", kt)],
                                          [200.0], h_top=0, h_bottom=10, dirichlet={"a": ends, "b": ends}, h=1e-3))
    top, bot = TH.two_layer_fin(1e3, (kt, kt), 200.0, 10.0, 40e-3)
    assert r2.sample("a", np.array([[0.0, 0.0]]))[0] == pytest.approx(top, rel=2e-3)
    assert r2.sample("b", np.array([[0.0, 0.0]]))[0] == pytest.approx(bot, rel=2e-3)


def test_radiation_heat_balance_and_tcr_raises_temperature():
    kt = TH.K_CU * 35e-6
    dom = box(0, 0, 0.02, 0.02)
    base = dict(h_top=10, h_bottom=5, emissivity_top=0.9, emissivity_bottom=0.9, h=2e-3)
    r = TH.solve_thermal(TH.ThermalModel(dom, [TH.ThermalLayer("a", kt, source=2000.0), TH.ThermalLayer("b", kt)],
                                         [200.0], **base))
    assert r.balance_rel < 1e-4
    assert any(k.startswith("radiation") for k in r.heat_out_w)
    r_tcr = TH.solve_thermal(TH.ThermalModel(dom, [TH.ThermalLayer("a", kt, source=2000.0),
                                                   TH.ThermalLayer("b", kt)], [200.0], tcr=True, **base))
    assert r_tcr.layer_max("a")[0] > r.layer_max("a")[0]
    assert r_tcr.iterations > 1


def test_barrel_link_couples_layers():
    kt = TH.K_CU * 35e-6
    dom = box(0, 0, 0.02, 0.02)
    lay = [TH.ThermalLayer("a", kt, source=TH.grid_field(0.0, 0.0, 1e-3, np.pad(np.ones((3, 3)), 8) * 1e4)),
           TH.ThermalLayer("b", kt)]
    m0 = TH.ThermalModel(dom, lay, [1.0], h_top=0, h_bottom=10, h=1e-3)
    m1 = TH.ThermalModel(dom, lay, [1.0], [TH.ThermalLink(0.009, 0.009, "a", "b", 0.05)], h_top=0, h_bottom=10, h=1e-3)
    d0 = m0 and TH.solve_thermal(m0)
    d1 = TH.solve_thermal(m1)
    assert d1.layer_max("a")[0] < d0.layer_max("a")[0]          # the barrel drains the heated top sheet


def test_grid_field_lookup():
    f = TH.grid_field(0.0, 0.0, 1.0, np.array([[1.0, 2.0], [3.0, 4.0]]), fill=-1.0)
    assert f(np.array([0.1, 1.2, 0.0, 5.0]), np.array([0.0, 0.1, 1.1, 5.0])).tolist() == [1.0, 2.0, 3.0, -1.0]


# ---------------------------------------------------------------------------------------------- Joule heat
def test_deposit_joule_conserves_power():
    from pcb_em_sim.analysis.results import MapGrid
    from pcb_em_sim.analysis.thermal_pdn import deposit_joule
    from pcb_em_sim.solvers.sheet_dc import SheetDCModel, SheetLayer, Terminal, solve_sheet_dc
    strip = box(0, 0, 20e-3, 2e-3)
    a, b = box(-1e-3, 0, 1e-3, 2e-3), box(19e-3, 0, 21e-3, 2e-3)
    m = SheetDCModel([SheetLayer("cu", strip, 35e-6, 0.0)], [],
                     [Terminal("src", layer="cu", shape=a, voltage=0.0), Terminal("snk", layer="cu", shape=b,
                                                                                  current=-2.0)], h=0.5e-3)
    res = solve_sheet_dc(m)
    ctx = SimpleNamespace(grid=MapGrid((0, 0, 20e-3, 2e-3), 0.5e-3), heat={})
    p = deposit_joule(ctx, m, res, "N")
    R = 1.72e-8 * 18e-3 / (35e-6 * 2e-3)
    assert p["P_terminals_w"] == pytest.approx(4.0 * R, rel=0.02)
    assert p["P_sheets_w"] == pytest.approx(p["P_terminals_w"], rel=1e-6)
    assert ctx.heat["N"]["cu"].sum() == pytest.approx(p["P_sheets_w"], rel=1e-9)


# ---------------------------------------------------------------------------------------------- PDN
def _rect_solver(h=3e-3, elements=None):
    m = PD.PlanePairModel(box(0, 0, 0.1, 0.06), [PD.CavityRegion(None, [PD.Cavity(0.487e-3, 4.4, 0.0)])],
                          elements or [PD.Lumped("port", 5e-3, 5e-3, "port", radius=0.15e-3)], h=h)
    return PD.PlanePairSolver(m)


def test_cavity_modes_and_low_frequency_capacitance():
    s = _rect_solver()
    fm = s.eigenmodes(3)
    ana = PD.rect_modes(0.1, 0.06, 4.4, 3)
    for a, b in zip(fm, ana):
        assert a == pytest.approx(b["f_hz"], rel=5e-3)
    C = PD.EPS0 * 4.4 * 0.1 * 0.06 / 0.487e-3
    assert s.capacitance() == pytest.approx(C, rel=1e-3)
    assert abs(s.impedance([1e4])[0]) == pytest.approx(1 / (2 * math.pi * 1e4 * C), rel=1e-3)


def test_decap_at_port_is_parallel_combination():
    els = [PD.Lumped("port", 0.05, 0.03, "port", radius=0.15e-3),
           PD.Lumped("C1", 0.05, 0.03, "decap", R=0.01, L=1e-9, C=1e-6, radius=0.15e-3)]
    s = _rect_solver(elements=els)
    f = 1e5
    zc = els[1].impedance(f)
    zp = 1 / (1j * 2 * math.pi * f * s.capacitance())
    assert abs(s.impedance([f])[0]) == pytest.approx(abs(zc * zp / (zc + zp)), rel=5e-3)


def test_surface_impedance_limits():
    assert PD.surface_impedance(0.0, 35e-6) == pytest.approx(1.72e-8 / 35e-6)
    zs = PD.surface_impedance(1e9, 35e-6)
    delta = math.sqrt(1.72e-8 / (math.pi * 1e9 * PD.MU0))
    assert zs.real == pytest.approx(1.72e-8 / delta, rel=1e-3)        # thick-plate skin resistance


def test_parse_capacitance_and_models():
    from pcb_em_sim.analysis.thermal_pdn import cap_model, mounting_inductance, parse_capacitance
    assert parse_capacitance("100nF") == pytest.approx(100e-9)
    assert parse_capacitance("4.7µF") == pytest.approx(4.7e-6)
    assert parse_capacitance("4u7") == pytest.approx(4.7e-6)
    assert parse_capacitance("10u") == pytest.approx(10e-6)
    assert parse_capacitance("22p") == pytest.approx(22e-12)
    assert parse_capacitance("0.22µF") == pytest.approx(0.22e-6)
    assert parse_capacitance("1F") == pytest.approx(1.0)
    assert parse_capacitance("STM32") is None
    fp = SimpleNamespace(lib_id="Capacitor_SMD:C_0603_1608Metric")
    assert cap_model(fp, 100e-9)["package"] == "MLCC 0603"
    assert cap_model(SimpleNamespace(lib_id="LibreSolar:CP_Radial_D10.0mm_P5.00mm"), 680e-6)["esl_body_h"] > 2e-9
    L = mounting_inductance(0.78e-3, 1.6e-3, 0.15e-3)
    assert L == pytest.approx(PD.MU0 * 0.78e-3 / math.pi * math.log(1.6 / 0.15))


def test_peaks_and_band_edge():
    from pcb_em_sim.analysis.thermal_pdn import _peaks
    f = np.logspace(4, 9, 51)
    z = 0.01 * (f / 1e6)
    z[20] = 1.0
    pk = _peaks(f, z, 0.1, 1e8)
    assert pk[0]["k"] == 20 and pk[0]["kind"] == "resonance"
    assert any(p.get("band_edge") for p in pk)


def test_pdn_svg_and_analyses_parsing():
    from pcb_em_sim.analysis.orchestrator import parse_analyses
    from pcb_em_sim.report.pdn_plot import pdn_svg
    f = list(np.logspace(4, 9, 60))
    svg = pdn_svg({"net": "+3V3", "frequency_hz": f, "z_ohm": [0.1] * 60, "z_after_ohm": [0.05] * 60,
                   "target_ohm": 0.2, "band_max_hz": 1e8, "cavity_modes_fem_hz": [7e8],
                   "peaks": [{"f_hz": 1e6, "z_ohm": 0.1}]})
    assert svg.startswith("<svg") and svg.count("<polyline") == 2 and "target" in svg
    assert parse_analyses("thermal,pdn")[:1] == ["dc"]


def test_t1_p1_registered_not_exportable():
    from pcb_em_sim.verification.export import benchmark_models
    from pcb_em_sim.verification.registry import cases
    cs = cases()
    assert not cs["T1"].exportable and not cs["P1"].exportable
    assert {m.id for m in benchmark_models()}.isdisjoint({"T1", "P1"})
