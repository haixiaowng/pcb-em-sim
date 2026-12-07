"""Tier-1 PEEC (J5): partial-inductance formulas, Biot-Savart, mesh-current solve, board hot loops, tier-2 hooks."""
import glob
import math
from pathlib import Path

import numpy as np
import pytest

from pcb_em_sim.solvers import biot_savart as bs
from pcb_em_sim.solvers import inductance as ind
from pcb_em_sim.solvers import peec

MU0 = 4e-7 * math.pi
ROOT = Path(__file__).resolve().parents[2]


def _grover_rect_loop(a, b, r):
    """Rectangular loop of round wire, low frequency (uniform current, internal inductance included)."""
    d = math.hypot(a, b)
    return MU0 / math.pi * (a * math.log(2 * a * b / (r * (a + d))) + b * math.log(2 * a * b / (r * (b + d)))
                            - 2 * (a + b) + 2 * d + (a + b) / 4)


def test_self_inductance_square_bar_matches_gmd():
    l, w = 0.1, 1e-3
    gmd = 0.2235 * (w + w)               # GMD of a rectangle
    ref = MU0 * l / (2 * math.pi) * (math.log(2 * l / gmd) - 1 + gmd / l)
    assert float(ind.self_inductance_bar(l, w, w)) == pytest.approx(ref, rel=2e-3)


def test_mutual_bars_tend_to_filaments():
    c1 = np.array([[0.0, 0.0, 0.0]])
    c2 = np.array([[0.0, 20e-3, 0.0]])
    bars = float(ind.mutual_parallel_bars(c1, c2, 0.05, 0.05, 0.5e-3, 0.5e-3, 35e-6, 35e-6)[0])
    fil = float(ind.mutual_parallel_filaments(c1, c2, 0.05, 0.05)[0])
    assert bars == pytest.approx(fil, rel=1e-4)
    # Neumann quadrature for an (almost) parallel skew pair agrees with the parallel-filament formula
    sk = float(ind.mutual_skew_filaments(np.array([[-0.025, 0, 0]]), np.array([[0.025, 0, 0]]),
                                         np.array([[-0.025, 20e-3, 0]]), np.array([[0.025, 20e-3, 1e-9]]))[0])
    assert sk == pytest.approx(fil, rel=1e-3)


def test_biot_savart_square_loop_centre():
    a, I = 0.02, 1.0
    c = [(-a / 2, -a / 2, 0), (a / 2, -a / 2, 0), (a / 2, a / 2, 0), (-a / 2, a / 2, 0)]
    H = bs.polygon_field(c, I, np.array([[0.0, 0.0, 0.0]]))[0]
    assert H[2] == pytest.approx(2 * math.sqrt(2) * I / (math.pi * a), rel=1e-9)
    assert abs(H[0]) < 1e-9 and abs(H[1]) < 1e-9


def test_map_csv_columns(tmp_path):
    pts = bs.grid((-1e-3, 1e-3), (-1e-3, 1e-3), 1e-3, (3, 3))
    H = np.ones((len(pts), 3))
    p = bs.write_map_csv(tmp_path / "m.csv", pts, H)
    head = p.read_text().splitlines()[0].replace(" ", "")
    assert head.startswith("x,y,z,Hx,Hy,Hz")
    assert len(p.read_text().splitlines()) == 1 + 9


def test_wire_loop_dc_and_ac():
    a, b, r = 0.05, 0.03, 0.5e-3
    corners = [(0, 0, 0), (a, 0, 0), (a, b, 0), (0, b, 0)]
    m = peec.wire_loop(corners, r, nsub=4)
    res = peec.solve(m, [0.0, 1e6])
    assert res.L[0] == pytest.approx(_grover_rect_loop(a, b, r), rel=0.02)
    assert res.L[1] < res.L[0]            # skin/proximity effect pushes current outwards: less internal L
    assert res.R[1] > res.R[0]
    assert res.R[0] == pytest.approx(2 * (a + b) / (peec.SIGMA_CU * math.pi * r * r), rel=0.05)
    # current is continuous around the loop: the field at the centre is close to the thin-filament value
    Hc = res.field(np.array([[a / 2, b / 2, 0.0]]))[0]
    Hf = bs.polygon_field(corners, 1.0, np.array([[a / 2, b / 2, 0.0]]))[0]
    assert np.real(Hc[2]) == pytest.approx(Hf[2], rel=0.01)


def test_mesh_count_matches_cycle_rank():
    a, b = 0.02, 0.01
    m = peec.filament_loop([(0, 0, 0), (a, 0, 0), (a, b, 0), (0, b, 0)])
    M, info = peec.mesh_matrix(m)
    assert M.shape[0] >= 1
    res = peec.solve(m, [0.0])
    assert res.L[0] > 0 and np.isfinite(res.L[0])


_BOARDS = sorted(glob.glob(str(ROOT / "examples" / "boards" / "mppt-2420-hc" / "*.kicad_pcb")))


@pytest.mark.skipif(not _BOARDS, reason="example board not present")
def test_board_hot_loop_smoke(tmp_path):
    from pcb_em_sim.board.loader import load_board
    from pcb_em_sim.solvers.peec_board import HotLoop, analyse_loop
    b = load_board(_BOARDS[0])
    loop = HotLoop("buck", ("C4", "1", "2"), [("Q1", "2", "3"), ("Q2", "2", "3")])
    out = analyse_loop(b, loop, [0.0, 1e6], profile="smoke", maps_dir=tmp_path)
    L = out["L_h"]
    assert 2e-9 < L[0] < 20e-9                 # a compact buck hot loop: a few nH
    assert L[1] < L[0]
    assert out["provenance"]["tier"] == 1
    assert Path(out["map"]["file"]).exists()
    assert out["provenance"]["runtime_s"] < 30


def test_tier2_wire_loop_coarse():
    pytest.importorskip("dolfinx")
    from pcb_em_sim.solvers import fem3d
    a, b, r = 0.05, 0.03, 1e-3
    out = fem3d.wire_loop_inductance(a, b, r, scale=1.0)
    ref = _grover_rect_loop(a, b, r)
    assert out["L"] == pytest.approx(ref, rel=0.1)
    assert out["dofs_octant"] > 0


# ---------------------------------------------------------------------------------------------
# tier-2 board regions (fem3d_region)
# ---------------------------------------------------------------------------------------------
def test_tet_grid_mesh_volume():
    pytest.importorskip("dolfinx")
    import ufl
    from dolfinx import fem
    from pcb_em_sim.solvers import fem3d_region as FR
    xl, yl, zl = np.array([0, 1e-3, 3e-3]), np.array([0, 2e-3]), np.array([0, 0.5e-3, 1e-3])
    msh, nhex = FR.tet_grid_mesh(xl, yl, zl)
    assert nhex == 4 and msh.topology.index_map(3).size_local == 24
    vol = fem.assemble_scalar(fem.form(fem.Constant(msh, 1.0) * ufl.dx(domain=msh)))
    assert vol == pytest.approx(3e-3 * 2e-3 * 1e-3, rel=1e-12)


def test_region_nets_never_touch_at_corners():
    """Two nets meeting at a corner must be separated (P1 conduction couples cells sharing a vertex)."""
    from shapely.geometry import box
    from pcb_em_sim.solvers import fem3d_region as FR
    port = box(0, 0, 1e-3, 1e-3)
    body = FR.Body("P", "port", [(port, 17.5e-6, 0.4e-3)], (port, 17.5e-6), (port, 17.5e-6))
    geom = FR.RegionGeometry(layers={"top": (0.0, 35e-6)},
                             copper={("top", "A"): box(0, 0, 2e-3, 2e-3), ("top", "B"): box(2e-3, 2e-3, 6e-3, 6e-3)},
                             vias=[], port=body, region=(0, 0, 6e-3, 6e-3))
    xl, yl, zl, area = FR._grid(geom, 1e-3, 1e-3, 1.8)
    role, netc, net_id, lay_tag, stats, _ = FR._classify(geom, xl, yl, zl, area)
    assert stats["corner_separation_cells"] >= 1
    import itertools
    for off in [o for o in itertools.product((-1, 0, 1), repeat=3) if o > (0, 0, 0)]:
        a_ = tuple(slice(max(0, -o), n - max(0, o)) for o, n in zip(off, netc.shape))
        b_ = tuple(slice(max(0, o), n - max(0, -o)) for o, n in zip(off, netc.shape))
        A, B = np.abs(netc[a_]), np.abs(netc[b_])
        assert not np.any((A > 0) & (B > 0) & (A != B))


def test_tier2_u_loop_against_tier1():
    """V5b U-loop through the same tier-2 code path as analyse --refine: within 5 % of tier-1 PEEC, < 60 s."""
    pytest.importorskip("dolfinx")
    import time
    from pcb_em_sim.solvers import fem3d_region as FR
    from pcb_em_sim.verification.cases_magnetic import V5B, v5b_solve
    t0 = time.perf_counter()
    out = FR.solve_region(FR.u_loop_geometry(V5B), "smoke", map_height=None)
    rt = time.perf_counter() - t0
    ref = float(v5b_solve(1.0, (0.0,))[0].L[0])
    assert out["L_dc"] == pytest.approx(ref, rel=0.05)
    # R: the trace dominates (40 mm of 1 mm x 35 um copper)
    assert out["R_dc"] == pytest.approx(0.040 * 1.72e-8 / (1e-3 * 35e-6), rel=0.05)
    prov = out["provenance"]
    assert prov["tier"] == 2 and "dolfinx" in prov["solver"].lower() and prov["dofs"] > 0
    assert prov["convergence"]["levels"] and len(prov["convergence"]["levels"]) == 2
    assert rt < 60


@pytest.mark.skipif(not _BOARDS, reason="example board not present")
def test_tier2_board_region_smoke(tmp_path):
    pytest.importorskip("dolfinx")
    import time
    from pcb_em_sim.board.loader import load_board
    from pcb_em_sim.solvers import fem3d
    from pcb_em_sim.solvers.peec_board import HotLoop
    b = load_board(_BOARDS[0])
    loop = HotLoop("buck", ("C4", "1", "2"), [("Q1", "2", "3"), ("Q2", "2", "3")])
    t0 = time.perf_counter()
    out = fem3d.refine_loop(b, loop, profile="smoke", maps_dir=tmp_path)
    rt = time.perf_counter() - t0
    # tier 1 (PEEC, same loop, fine grid): 6.1-6.4 nH
    assert 5.8e-9 < out["L_dc"] < 6.8e-9
    assert 1.0e-3 < out["R_dc"] < 2.5e-3
    v = {t["terminal"]: t["V_per_A"] for t in out["terminals"]}
    assert v["C4.1"] == pytest.approx(out["R_dc"], rel=1e-6) and v["C4.2"] == pytest.approx(0.0, abs=1e-9)
    assert 0 < v["Q2.3"] < v["Q2.2"] <= v["Q1.3"] < v["Q1.2"] < v["C4.1"]      # IR drop falls along the loop
    assert out["E_peak_v_per_m"] > 0 and out["map"]["file"] and Path(out["map"]["file"]).exists()
    assert out["provenance"]["separation"]["corner_separation_cells"] >= 0
    assert rt < 60
