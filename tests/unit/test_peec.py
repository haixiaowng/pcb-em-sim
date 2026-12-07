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
    # R_dc from the conforming sheet-DC FEM (the cell grid's staircase over-estimates it by 10-20 % here)
    fem = out["R_dc_fem"]
    assert fem is not None and [p["net"] for p in fem["per_net"]] == ["/DCDC_HV+", "/DC/DC/SW_NODE", "GND"]
    assert out["R_ohm"][0] == pytest.approx(fem["R_dc"], rel=1e-9) and 1.3e-3 < fem["R_dc"] < 1.7e-3
    assert out["R_ohm_grid"][0] > out["R_ohm"][0]
    # measured 7-12 s on an 8-core laptop under load (brief: about 1-5 s; deviation logged)
    assert out["provenance"]["runtime_s"] < 20


@pytest.mark.skipif(not _BOARDS, reason="example board not present")
def test_board_loop_stays_closed_on_fine_grids():
    """Through-hole barrels meet the whole pad ring: with cells smaller than the drill the barrel's own cell used
    to be an island in the drilled-out hole and the loop opened (0.25 mm cells, MPPT buck loop)."""
    from pcb_em_sim.board.loader import load_board
    from pcb_em_sim.solvers.peec_board import GridSpec, HotLoop, loop_from_board
    b = load_board(_BOARDS[0])
    loop = HotLoop("buck", ("C4", "1", "2"), [("Q1", "2", "3"), ("Q2", "2", "3")])
    m, info, _ = loop_from_board(b, loop, grid=GridSpec(h_min=0.25e-3, h_max=1.25e-3), max_filaments=None)
    M, minfo = peec.mesh_matrix(m)               # raises "the loop is open" when a barrel is cut off
    assert M.shape[0] > 0


def test_loop_chain_and_strip_resistance():
    """loop_chain orders the nets of a series loop; the cut-cell option conducts a 45-degree strip within 7 %."""
    from shapely import affinity
    from shapely.geometry import box
    from pcb_em_sim.solvers import peec_board as PB

    class _Pad:
        def __init__(self, net):
            self.net = net

    class _Board:
        nets = {("C", "1"): "VIN", ("C", "2"): "GND", ("Q1", "2"): "VIN", ("Q1", "3"): "SW", ("Q2", "2"): "SW",
                ("Q2", "3"): "GND"}

        def pad(self, r, n):
            return _Pad(self.nets[(r, n)])
    loop = PB.HotLoop("x", ("C", "1", "2"), [("Q2", "2", "3"), ("Q1", "2", "3")])
    ch = PB.loop_chain(_Board(), loop)
    assert [c[0] for c in ch] == ["VIN", "SW", "GND"]
    assert ch[0][1] == ("C", "1") and ch[0][2] == ("Q1", "2") and ch[-1][2] == ("C", "2")
    par = PB.HotLoop("p", ("C", "1", "2"), [("Q1", "2", "3"), ("Q1", "2", "3"), ("Q2", "2", "3")])
    assert PB.loop_chain(_Board(), par) is None
    # 45-degree strip, 20 mm x 2 mm, pads 1 mm long at both ends, 0.5 mm cells
    import scipy.sparse as sp
    import scipy.sparse.linalg as spl
    Lh, w, t = 20e-3, 2e-3, 35e-6
    rot = lambda g: affinity.rotate(g, 45, origin=(0, 0))      # noqa: E731
    res = {}
    for cut in (False, True):
        old = PB.CUT_CELLS
        PB.CUT_CELLS = cut
        try:
            m, _ = PB.loop_model([PB.SheetLayer("s", 0.0, t, rot(box(-Lh / 2, -w / 2, Lh / 2, w / 2)))],
                                 (-12e-3, -12e-3, 12e-3, 12e-3),
                                 pads=[PB.PadSpec("a", "s", rot(box(-Lh / 2, -w / 2, -Lh / 2 + 1e-3, w / 2))),
                                       PB.PadSpec("b", "s", rot(box(Lh / 2 - 1e-3, -w / 2, Lh / 2, w / 2)))],
                                 port=("a", "b"), grid=PB.GridSpec(h_min=0.5e-3, h_max=0.5e-3),
                                 copper_edge_keys=False)
        finally:
            PB.CUT_CELLS = old
        a = m.arrays()
        M, inf = peec.mesh_matrix(m)
        Mf = M[:, :m.n_filaments].tocsr()
        rhs = np.zeros(M.shape[0])
        rhs[inf["port_mesh"]] = 1.0
        Im = spl.spsolve((Mf @ sp.diags(a["R"]) @ Mf.T).tocsc(), rhs)
        I = (Mf.T @ Im) / Im[inf["port_mesh"]]
        res[cut] = float(I @ (a["R"] * I)) / (1.72e-8 * (Lh - 2e-3) / (w * t))
    assert res[True] == pytest.approx(1.0, abs=0.07)
    assert res[False] > res[True]                 # centre sampling: the staircase conducts worse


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
    # R_dc agrees with the conforming sheet-DC FEM of the same copper cut within 3 %
    chk = out["R_dc_check"]
    assert chk is not None and chk["status"] == "agrees" and abs(chk["diff_pct"]) <= 3.0
    assert "N1curl" not in out["provenance"]["solver"]          # smoke: no field solve, the provenance says so
    assert out["provenance"]["convergence"]["levels"][0]["scale"] >= 1.6
    assert out["provenance"]["separation"]["corner_separation_cells"] >= 0
    assert rt < 60


def test_tier2_rows_not_run_without_dolfinx(monkeypatch):
    """A pip-only install (no DOLFINx): the tier-2 benchmark rows say NOT RUN with the install hint, not FAIL."""
    from pcb_em_sim.errors import FeatureUnavailable
    from pcb_em_sim.solvers import fem3d, fem3d_region
    from pcb_em_sim.verification import cases_magnetic as CM
    from pcb_em_sim.verification.runner import summarise

    def _missing():
        raise FeatureUnavailable("tier 2 (local 3D FEM) needs FEniCSx/DOLFINx ... see README")
    monkeypatch.setattr(fem3d, "import_dolfinx", _missing)
    monkeypatch.setattr(fem3d_region, "import_dolfinx", _missing)
    rows = [CM._tier2_or_not_run("V5a", "L_dc_tier2", "H", lambda: CM._run_v5a_tier2("quick")),
            CM._tier2_or_not_run("V5b", "L_dc_tier2", "H", lambda: CM._run_v5b_tier2("quick", 22e-9))]
    for r in rows:
        assert r["status"] == "NOT RUN" and "DOLFINx" in r["provenance"]["reason"]
    s = summarise(rows)
    assert s["failed"] == 0 and s["not_run"] == 2
