"""Cross-format import tests: KiCad 9, Gerber (+ .gbrjob, with and without X2), ODB++ and IPC-2581
fixtures (tests/fixtures/README.md) must reproduce the KiCad import of the same board."""
from __future__ import annotations

from pathlib import Path

import pytest

from pcb_em_sim.board import load_board
from pcb_em_sim.board.export import board_geometry, board_summary
from pcb_em_sim.errors import FeatureUnavailable

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "tests/fixtures"
MPPT = ROOT / "examples/boards/mppt-2420-hc/mppt-2420-hc.kicad_pcb"
ESP = ROOT / "examples/boards/esp32-poe-m1/ESP32-PoE_Rev_M1.kicad_pcb"

TOL = 0.01  # 1 % copper-area agreement (the J2 acceptance tolerance); observed < 0.1 %


@pytest.fixture(scope="module")
def ref():
    return {"mppt": load_board(MPPT), "esp": load_board(ESP)}


def _areas(b):
    return [b.copper_area(n) for n in b.copper_layer_names]


CASES = [
    ("mppt", "mppt-2420-hc_kicad9.zip", "kicad", True),
    ("mppt", "mppt-2420-hc_gerbers.zip", "gerber", True),
    ("mppt", "mppt-2420-hc_odb.tgz", "odbpp", True),
    ("mppt", "mppt-2420-hc_ipc2581.zip", "ipc2581", True),
    ("esp", "esp32-poe-m1_odb.tgz", "odbpp", True),
    ("esp", "esp32-poe-m1_ipc2581.zip", "ipc2581", True),
    ("esp", "esp32-poe-m1_gerbers_nox2.zip", "gerber", False),
]


@pytest.mark.parametrize("board,fixture,fmt,has_nets", CASES)
def test_format_matches_kicad(ref, board, fixture, fmt, has_nets):
    k = ref[board]
    b = load_board(FIX / fixture)
    assert b.source.format == fmt
    assert len(b.copper_layers) == len(k.copper_layers)
    kb, bb = k.bbox(), b.bbox()
    assert abs((bb[2] - bb[0]) - (kb[2] - kb[0])) < 0.15e-3 and abs((bb[3] - bb[1]) - (kb[3] - kb[1])) < 0.15e-3
    for a, c in zip(_areas(k), _areas(b)):
        assert abs(c - a) / a < TOL
    if has_nets:
        assert len(b.nets) == len(k.nets)
        assert len(b.vias) == len(k.vias)
    else:
        assert not b.has_nets and any("no netlist" in w for w in b.warnings)
        assert b.vias  # inferred from plated holes
    s = board_summary(b)
    assert s["schema"] == "pcbem.board_summary/1" and s["source"]["format"] == fmt


def test_kicad9_layer_names_and_ids(ref):
    b = load_board(FIX / "mppt-2420-hc_kicad9.zip")
    assert b.source.format_version == "20241229"
    assert b.copper_layer_names == ["Top", "GND", "3V3", "Bottom"]  # the designer's names, as in KiCad 5
    assert b.layer("F.Cu").name == "Top" and b.layer("In2.Cu").name == "3V3" and b.layer("B.Cu").name == "Bottom"
    assert len(b.footprints) == 172 and len(b.tracks) + len(b.arcs) == 1263


def test_gbrjob_stackup_and_names():
    b = load_board(FIX / "mppt-2420-hc_gerbers.zip")
    assert b.copper_layer_names == ["Top", "GND", "3V3", "Bottom"]
    cu = [L for L in b.stackup if L.type == "copper"]
    assert all(L.source == "file" and L.thickness_m == pytest.approx(35e-6) for L in cu)
    d = [L for L in b.stackup if L.type == "dielectric"]
    assert all(L.thickness_m == pytest.approx(0.48e-3) and L.sources["thickness_m"] == "file" for L in d)
    # the job file has no Dk/Df: still flagged as defaults
    assert all(L.er == 4.4 and L.sources["er"] == "default" for L in d)
    assert b.thickness_source == "file" and b.thickness_m == pytest.approx(1.6e-3)


def test_ipc2581_stackup_values():
    b = load_board(FIX / "esp32-poe-m1_ipc2581.zip")
    d = [L for L in b.stackup if L.type == "dielectric"]
    assert len(d) == 3 and all(L.er == 4.5 and L.loss_tangent == 0.02 and L.source == "file" for L in d)
    assert all(L.thickness_m == pytest.approx(0.48e-3) for L in d)
    refs = {f.ref: f for f in b.footprints}
    assert refs["U6"].pads and refs["U6"].side == "top"


def test_odbpp_components_and_nets():
    b = load_board(FIX / "mppt-2420-hc_odb.tgz")
    vals = {f.value for f in b.footprints}
    assert "LM5107" in vals
    gnd = b.net_geometry("GND").get("GND")
    assert gnd is not None and gnd.area > 0.5 * b.copper_area("GND")
    # footprints' positions come out in the KiCad frame (y down, same numbers as the KiCad file)
    k = {f.ref: f.at for f in load_board(MPPT).footprints}
    o = {f.ref: f.at for f in b.footprints}
    common = [r for r in o if r in k]
    assert len(common) > 150
    assert max(abs(o[r][0] - k[r][0]) + abs(o[r][1] - k[r][1]) for r in common) < 1e-6


def test_geometry_export_every_format():
    for f in ("mppt-2420-hc_odb.tgz", "esp32-poe-m1_ipc2581.zip", "esp32-poe-m1_gerbers_nox2.zip"):
        g = board_geometry(load_board(FIX / f))
        assert g["schema"] == "pcbem.geometry/1" and len(g["layers"]) == 4
        assert all(L["nets"] for L in g["layers"])


def test_import_speed_100mm_board():
    import time
    t = time.perf_counter()
    b = load_board(MPPT)
    _ = [b.copper_area(n) for n in b.copper_layer_names]
    assert time.perf_counter() - t < 10.0


def test_tier2_unavailable_message(monkeypatch):
    import sys

    from pcb_em_sim import env
    monkeypatch.setitem(sys.modules, "dolfinx", None)
    with pytest.raises(FeatureUnavailable, match="DOLFINx"):
        env.import_dolfinx()


ESP32_PCB = ROOT / "examples/boards/esp32-poe-m1/ESP32-PoE_Rev_M1.kicad_pcb"


def _cad_default(b):
    return [a for a in b.assumptions if a.category == "cad_default"]


@pytest.mark.parametrize("path", [ESP32_PCB, FIX / "esp32-poe-m1_ipc2581.zip", FIX / "mppt-2420-hc_ipc2581.zip"])
def test_kicad_default_stackup_flagged(path):
    """KiCad writes its default stackup (εr 4.5, tan δ 0.02, 3 x 0.48 mm) into the board and its exports:
    values stay tagged 'file' but are listed as low-confidence assumptions with a warning."""
    b = load_board(path)
    diel = [L for L in b.stackup if L.type == "dielectric"]
    assert all(L.sources["er"] == "file" and L.er == pytest.approx(4.5) for L in diel)
    flagged = {a.field.split("[")[0] for a in _cad_default(b)}
    assert flagged == {"er", "loss_tangent", "dielectric_thickness"}
    assert len(_cad_default(b)) == 3 * len(diel)
    assert any("KiCad's built-in default" in w for w in b.warnings)
    assert board_summary(b)["stackup_confidence"] == "cad_default"


def test_gbrjob_default_thicknesses_flagged():
    b = load_board(FIX / "mppt-2420-hc_gerbers.zip")
    fields = {a.field.split("[")[0] for a in _cad_default(b)}
    assert fields == {"dielectric_thickness"}  # the job file carries no εr: that one is a plain default
    w = next(w for w in b.warnings if "KiCad's built-in default" in w)
    assert "εr 4.5" not in w


def test_designer_stackup_not_flagged(tmp_path):
    text = ESP32_PCB.read_text(encoding="utf-8").replace("(epsilon_r 4.5)", "(epsilon_r 4.3)", 1)
    p = tmp_path / "edited.kicad_pcb"
    p.write_text(text, encoding="utf-8")
    b = load_board(p)
    assert not _cad_default(b)
    assert board_summary(b)["stackup_confidence"] == "file"


def test_user_stackup_clears_cad_default(tmp_path):
    y = tmp_path / "stackup.yaml"
    y.write_text("layers:\n" + "".join(
        f"  - {{name: {n}, type: copper, thickness_m: 35e-6}}\n" + (
            f"  - {{name: d{i}, type: dielectric, thickness_m: 0.2e-3, er: 4.2, loss_tangent: 0.015}}\n" if i < 3 else "")
        for i, n in enumerate(["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"])))
    b = load_board(ESP32_PCB, stackup=y)
    assert not _cad_default(b)
    assert board_summary(b)["stackup_confidence"] == "user"


def test_odbpp_without_stackup_values_warns():
    b = load_board(FIX / "esp32-poe-m1_odb.tgz")
    assert any("ODB++ job carries no stackup values" in w for w in b.warnings)
    diel = [L for L in b.stackup if L.type == "dielectric"]
    assert len(diel) == 3 and all(L.sources["er"] == "default" for L in diel)
    assert not _cad_default(b)
    assert board_summary(b)["stackup_confidence"] == "default"


@pytest.mark.parametrize("fixture", ["mppt-2420-hc_gerbers.zip", "mppt-2420-hc_odb.tgz", "mppt-2420-hc_ipc2581.zip"])
def test_only_copperless_footprints_go_missing(ref, fixture):
    """Footprints a format drops must be the ones without copper (logos, NPTH mounting holes)."""
    b = load_board(FIX / fixture)
    have = {f.ref for f in b.footprints}
    for f in ref["mppt"].footprints:
        if f.ref not in have:
            assert all(p.kind == "np_thru_hole" for p in f.pads), f"{fixture}: {f.ref} with copper pads missing"
    assert len(b.footprints) >= len(ref["mppt"].footprints) - 7


ALL_MPPT = [MPPT, FIX / "mppt-2420-hc_kicad9.zip", FIX / "mppt-2420-hc_gerbers.zip", FIX / "mppt-2420-hc_odb.tgz",
            FIX / "mppt-2420-hc_ipc2581.zip"]


@pytest.mark.parametrize("path", ALL_MPPT)
def test_same_layer_addresses_in_every_format(path):
    """Canonical KiCad names and the designer's names address the same layer whatever the input format
    (ODB++ upper-cases names: TOP / BOTTOM)."""
    b = load_board(path)
    for i, (canon, user) in enumerate([("F.Cu", "Top"), ("In1.Cu", "GND"), ("In2.Cu", "3V3"), ("B.Cu", "Bottom")]):
        assert b.layer(canon).index == i
        assert b.layer(user).index == i
        assert b.layer(canon.upper()).index == i
        assert b.layer(canon).name not in b.layer(canon).aliases
    g = board_geometry(b)
    assert [("F.Cu" in L["aliases"] or L["name"] == "F.Cu") for L in g["layers"]] == [True, False, False, False]
    with pytest.raises(KeyError):
        b.layer("In3.Cu")


def _decode_flat(net, q):
    from shapely.geometry import Polygon
    xy, rings, polys = net["xy"], net["rings"], net["polys"]
    pts = [(xy[2 * i] * q, xy[2 * i + 1] * q) for i in range(len(xy) // 2)]
    ring = [pts[rings[k]:rings[k + 1]] for k in range(len(rings) - 1)]
    return [Polygon(ring[polys[j]], ring[polys[j] + 1:polys[j + 1]]) for j in range(len(polys) - 1)]


@pytest.mark.parametrize("lod,tol", [("full", 1e-4), ("ui", 2e-3), ("overview", 1e-2)])
def test_geometry_flat_encoding_round_trip(ref, lod, tol):
    b = ref["mppt"]
    g = board_geometry(b, lod=lod, encoding="flat")
    assert g["encoding"] == "flat" and g["lod"] == lod and g["quantum_m"] > 0
    for L in g["layers"]:
        area = sum(p.area for n in L["nets"] for p in _decode_flat(n, g["quantum_m"]))
        assert area == pytest.approx(L["copper_area_m2"], rel=tol)
        for n in L["nets"]:
            assert all(isinstance(v, int) for v in n["xy"][:50])
            assert n["rings"][-1] == len(n["xy"]) // 2 and n["polys"][-1] == len(n["rings"]) - 1


def test_geometry_lod_shrinks_output(ref):
    import json
    b = ref["mppt"]
    full = len(json.dumps(board_geometry(b)))
    small = len(json.dumps(board_geometry(b, lod="ui", encoding="flat")))
    assert small < 0.5 * full
    with pytest.raises(ValueError):
        board_geometry(b, lod="tiny")


@pytest.mark.parametrize("path", [FIX / "mppt-2420-hc_gerbers.zip", ROOT / "examples/boards/esp32-poe-m1/Gerbers"])
def test_synthetic_nets_match_real_nets(path):
    """Island connectivity (ignoring the X2 nets) reproduces the real netlist: no synthetic net mixes two real
    nets and no real net is split over several synthetic nets."""
    from pcb_em_sim.board.islands import island_nets
    b = load_board(path)
    r = island_nets(b)
    real_of: dict[str, set] = {}
    for L in b.copper_layer_names:
        ng = {n: g for n, g in b.net_geometry(L).items() if n}
        for iid, g in r.islands[L]:
            inner = g.buffer(-1e-6)
            real_of.setdefault(r.net_of[iid], set()).update(n for n, rg in ng.items() if rg.intersects(inner))
    assert all(len(v) <= 1 for v in real_of.values())
    groups_per_net: dict[str, int] = {}
    for v in real_of.values():
        for n in v:
            groups_per_net[n] = groups_per_net.get(n, 0) + 1
    assert set(groups_per_net) == {n for n in b.nets if any(n in b.net_geometry(L) for L in b.copper_layer_names)}
    assert max(groups_per_net.values()) == 1


def test_synthetic_nets_in_geometry_without_x2():
    b = load_board(FIX / "esp32-poe-m1_gerbers_nox2.zip")
    assert not b.has_nets
    g = board_geometry(b)
    assert g["nets_synthetic"] and len(g["nets"]) > 100
    ids = [e["island"] for L in g["layers"] for e in L["nets"]]
    assert len(ids) == len(set(ids)) and ids[0] == "island:L1:1"
    assert set(g["islands"]) == set(g["nets"])
    assert sum(1 for v in g["vias"] if v["net"]) >= len(g["vias"]) - 5
    s = board_summary(b)
    assert s["synthetic_nets"]["n_nets"] == len(g["nets"])
    again = board_geometry(load_board(FIX / "esp32-poe-m1_gerbers_nox2.zip"))
    assert again["islands"] == g["islands"]  # stable ids and groups
    # boards with a netlist keep their real nets
    assert board_geometry(load_board(FIX / "mppt-2420-hc_gerbers.zip"))["nets_synthetic"] is False
