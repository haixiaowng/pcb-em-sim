"""2.5D multilayer DC sheet solver: exact annulus, multilayer coupling, current balance (job J4)."""
import math

import numpy as np
import pytest
from shapely.geometry import Point, box

from pcb_em_sim.solvers.sheet_dc import (SheetDCModel, SheetLayer, Terminal, ViaLink, clean_geometry,
                                         solve_sheet_dc)
from pcb_em_sim.tier0 import closed_forms as T0


def test_annulus_exact():
    a, b, t = 0.15e-3, 10e-3, 35e-6
    disc = Point(0, 0).buffer(b * 1.002, quad_segs=64)
    ring = disc.difference(Point(0, 0).buffer(b, quad_segs=64))
    m = SheetDCModel([SheetLayer("P", disc, t, 0.0)], [ViaLink(0, 0, 2 * a, ["P"], name="v")],
                     [Terminal("in", layer="P", via="v", current=1.0), Terminal("rim", layer="P", shape=ring, voltage=0)],
                     h=b / 6, h_terminal=a / 4, order=2, circle_segments=128)
    r = solve_sheet_dc(m)
    assert r.terminal_voltage["in"] == pytest.approx(T0.annulus_resistance(a, b, t).value, rel=2e-3)
    assert r.balance_rel < 1e-9


def test_two_layers_through_barrel_series_resistance():
    """A strip on layer A, a via to layer B, a strip back: V = I (R_A + R_barrel + R_B) approximately."""
    t, rho, w, L = 35e-6, 1.72e-8, 2e-3, 20e-3
    sa = box(0, 0, L, w)
    sb = box(0, 0, L, w)
    vias = [ViaLink(L - 1e-3, w / 2, 0.4e-3, ["A", "B"], plating=25e-6, name="v")]
    pad_in = box(0, 0, 0.5e-3, w)
    pad_out = box(0, 0, 0.5e-3, w)
    m = SheetDCModel([SheetLayer("A", sa, t, 0.0), SheetLayer("B", sb, t, 1.0e-3)], vias,
                     [Terminal("in", layer="A", shape=pad_in, current=1.0),
                      Terminal("out", layer="B", shape=pad_out, voltage=0.0)], h=0.5e-3, order=1)
    r = solve_sheet_dc(m)
    r_strip = rho * (L - 1e-3 - 0.5e-3) / (w * t)
    rr = 0.2e-3
    r_barrel = rho * 1e-3 / (math.pi * (rr**2 - (rr - 25e-6) ** 2))
    v = r.terminal_voltage["in"]
    assert v == pytest.approx(2 * r_strip + r_barrel, rel=0.08)   # spreading at the via adds a little
    assert v > 2 * r_strip + r_barrel
    assert r.balance_rel < 1e-9
    assert r.via_current["v"][0] == pytest.approx(1.0, rel=1e-9)


def test_current_only_terminals_auto_reference_and_sampling():
    plane = box(0, 0, 10e-3, 10e-3)
    m = SheetDCModel([SheetLayer("P", plane, 35e-6, 0.0)], [],
                     [Terminal("src", layer="P", shape=box(0, 0, 1e-3, 10e-3), current=1.0),
                      Terminal("snk", layer="P", shape=box(9e-3, 0, 10e-3, 10e-3), current=-1.0)], h=1e-3)
    r = solve_sheet_dc(m)
    assert r.balance_rel < 1e-9
    # uniform current: R = rho L / (w t) over the 8 mm between the pads
    assert r.ir_drop("src")["snk"] == pytest.approx(1.72e-8 * 8e-3 / (10e-3 * 35e-6), rel=1e-6)
    s = r.sample("P", np.array([[5e-3, 5e-3], [20e-3, 5e-3]]))
    assert s["J"][0] == pytest.approx(1.0 / (10e-3 * 35e-6), rel=1e-6) and np.isnan(s["J"][1])


def test_errors_are_specific():
    plane = box(0, 0, 10e-3, 10e-3)
    with pytest.raises(ValueError, match="no terminals"):
        solve_sheet_dc(SheetDCModel([SheetLayer("P", plane, 35e-6, 0.0)]))
    m = SheetDCModel([SheetLayer("P", plane, 35e-6, 0.0)], [],
                     [Terminal("far", layer="P", shape=box(50e-3, 0, 51e-3, 1e-3), voltage=0.0)], h=1e-3)
    with pytest.raises(ValueError, match="far"):
        solve_sheet_dc(m)


def test_clean_geometry_drops_specks_and_duplicates():
    g = box(0, 0, 1e-3, 1e-3).union(box(5e-3, 0, 5.00001e-3, 1e-5))
    c = clean_geometry(g, 0.1e-3)
    assert c.area == pytest.approx(1e-6, rel=1e-6)


def test_sampling_large_grid_with_holes_is_bounded():
    """Grid sampling over copper with holes: points in the holes are NaN and the locator never falls back to
    an all-elements search (skfem's finder did, needing GBs for 1e5 points)."""
    plane = box(0, 0, 20e-3, 20e-3).difference(Point(10e-3, 10e-3).buffer(3e-3))
    m = SheetDCModel([SheetLayer("P", plane, 35e-6, 0.0)], [],
                     [Terminal("src", layer="P", shape=box(0, 0, 1e-3, 20e-3), current=1.0),
                      Terminal("snk", layer="P", shape=box(19e-3, 0, 20e-3, 20e-3), voltage=0.0)], h=1e-3)
    r = solve_sheet_dc(m)
    xs = np.linspace(0, 20e-3, 300)
    pts = np.array([(x, y) for x in xs for y in xs])
    s = r.sample("P", pts)
    hole = np.hypot(pts[:, 0] - 10e-3, pts[:, 1] - 10e-3) < 2.9e-3
    meshed = (np.hypot(pts[:, 0] - 10e-3, pts[:, 1] - 10e-3) > 3.05e-3) & (pts[:, 0] > 1.05e-3) & (pts[:, 0] < 18.95e-3)
    assert np.isnan(s["J"][hole]).all()             # terminal pads are cut out too (equipotential rims): NaN there
    assert np.isfinite(s["J"][meshed]).all()
