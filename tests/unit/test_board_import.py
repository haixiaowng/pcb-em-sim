"""Unit tests for the board import layer (parser, geometry, stackup, archives, importers)."""
from __future__ import annotations

import math
import zipfile
from pathlib import Path

import pytest

from pcb_em_sim.board import geometry as G
from pcb_em_sim.board import load_board
from pcb_em_sim.board.export import board_geometry, board_summary
from pcb_em_sim.board.safezip import extract_tar, extract_zip
from pcb_em_sim.board.sexpr import Source, parse
from pcb_em_sim.errors import BoardParseError, InputFileError

ROOT = Path(__file__).resolve().parents[2]
MPPT = ROOT / "examples/boards/mppt-2420-hc/mppt-2420-hc.kicad_pcb"
ESP = ROOT / "examples/boards/esp32-poe-m1/ESP32-PoE_Rev_M1.kicad_pcb"
ESP_GERBERS = ROOT / "examples/boards/esp32-poe-m1/Gerbers"
FIX = ROOT / "tests/fixtures"


# ---------------------------------------------------------------- s-expressions
def _parse(text):
    return parse(text, Source("t.kicad_pcb", text))


def test_sexpr_basic_and_escapes():
    t = _parse('(a (b 1 2) (c "x \\"y\\" z") unquoted/name)')
    assert t.head == "a"
    assert t.find("b")[1:] == ["1", "2"]
    assert t.find("c")[1] == 'x "y" z'
    assert t[-1] == "unquoted/name"


@pytest.mark.parametrize("text,line,frag", [
    ("(a\n (b 1\n", 2, "never closed"),
    ("(a)\n)", 2, "unbalanced"),
    ('(a "abc\n)', 1, "unterminated"),
    ("(a) (b)", 1, "after the end"),
])
def test_sexpr_errors_name_line(text, line, frag):
    with pytest.raises(BoardParseError) as e:
        _parse(text)
    assert e.value.line == line
    assert frag in str(e.value)
    assert "t.kicad_pcb" in str(e.value)


# ---------------------------------------------------------------- geometry helpers
def test_rotate_kicad_convention():
    # KiCad: +90 deg turns (1, 0) to (0, -1) in the y-down frame (counter-clockwise on screen)
    x, y = G.rotate_kicad(1.0, 0.0, 90.0)
    assert abs(x) < 1e-12 and abs(y + 1.0) < 1e-12


def test_arc_three_points_quarter():
    pts = G.arc_three_points((1.0, 0.0), (math.sqrt(0.5), math.sqrt(0.5)), (0.0, 1.0))
    assert pts[0] == (1.0, 0.0) and pts[-1] == (0.0, 1.0)
    assert all(abs(math.hypot(*p) - 1.0) < 1e-9 for p in pts)
    # sagitta below 1 µm
    assert len(pts) > 100


def test_kicad5_arc_direction():
    # MPPT corner: centre (103,137), start (100,137), angle -90 -> ends at (103,140)
    pts = G.arc_from_center((103.0, 137.0), (100.0, 137.0), -90.0)
    assert abs(pts[-1][0] - 103.0) < 1e-9 and abs(pts[-1][1] - 140.0) < 1e-9


def _rel(a, b):
    return abs(a - b) / abs(b)


def test_pad_shapes_area():
    mm = 1e-3
    assert _rel(G.rounded_rect(2 * mm, 1 * mm, 0.0).area, 2 * mm * mm) < 1e-12
    r = 0.25 * mm
    assert _rel(G.rounded_rect(2 * mm, 1 * mm, r).area, 2 * mm * mm - (4 - math.pi) * r * r) < 1e-3
    assert _rel(G.oval(2 * mm, 1 * mm).area, (1.0 + math.pi * 0.25) * mm * mm) < 1e-3
    assert _rel(G.trapezoid(2 * mm, 1 * mm, 0.0, 0.4 * mm).area, 2 * mm * mm) < 1e-12
    assert _rel(G.circle_polygon((0, 0), 1 * mm).area, math.pi * mm * mm) < 1e-3


def test_stroke_track_area():
    w, L = 0.2e-3, 10e-3
    a = G.stroke([(0, 0), (L, 0)], w).area
    assert abs(a - (w * L + math.pi * w * w / 4)) / a < 1e-3


# ---------------------------------------------------------------- KiCad importer (example boards)
@pytest.fixture(scope="module")
def mppt():
    return load_board(MPPT)


@pytest.fixture(scope="module")
def esp():
    return load_board(ESP)


def test_mppt_counts(mppt):
    s = board_summary(mppt)
    assert s["n_copper_layers"] == 4
    assert [L["name"] for L in s["copper_layers"]] == ["Top", "GND", "3V3", "Bottom"]
    assert s["n_nets"] == 99 and s["n_footprints"] == 172 and s["n_vias"] == 282
    assert abs(s["board_size_m"][0] - 0.1) < 1e-6 and abs(s["board_size_m"][1] - 0.1) < 1e-6
    assert abs(s["thickness_m"] - 1.6e-3) < 1e-12
    assert {"LM5107", "LMR16006X"} <= {f["value"] for f in s["footprints"]}


def test_mppt_defaults_flagged(mppt):
    fields = {a.field for a in mppt.assumptions}
    assert any(f.startswith("er[") for f in fields)
    assert any(f.startswith("loss_tangent[") for f in fields)
    assert any(f.startswith("copper_thickness[") for f in fields)
    assert all(L.source == "default" for L in mppt.stackup if L.type == "dielectric")
    # the board thickness came from the file and is not an assumption
    assert "board_thickness" not in fields and mppt.thickness_source == "file"


def test_mppt_outline_has_slots_and_rounded_corners(mppt):
    poly = mppt.outline_polygon()
    assert poly.geom_type == "Polygon"
    # rounded corners and edge slots make the area a little smaller than 100 x 100 mm
    assert 0.0098 < poly.area < 0.01


def test_mppt_footprint_side_and_position(mppt):
    x0, y0, x1, y1 = mppt.bbox()
    for f in mppt.footprints:
        assert f.side in ("top", "bottom")
        assert x0 - 1e-3 <= f.at[0] <= x1 + 1e-3 and y0 - 1e-3 <= f.at[1] <= y1 + 1e-3


def test_esp_stackup_from_file(esp):
    d = [L for L in esp.stackup if L.type == "dielectric"]
    assert len(d) == 3
    for L in d:
        assert L.source == "file" and L.er == 4.5 and L.thickness_m == pytest.approx(0.48e-3) and L.loss_tangent == 0.02
    # read from the file (no report default), but flagged as KiCad's built-in default stackup
    assert all(a.category == "cad_default" for a in esp.assumptions if a.field.startswith("er["))


def test_per_net_union_matches_layer_area(esp):
    for L in esp.copper_layer_names:
        nets = esp.net_geometry(L)
        assert abs(sum(g.area for g in nets.values()) - esp.copper_area(L)) / esp.copper_area(L) < 0.01
    assert "GND" in esp.net_geometry("In1.Cu")


def test_geometry_export_schema(esp):
    g = board_geometry(esp)
    assert g["schema"] == "pcbem.geometry/1"
    assert [L["name"] for L in g["layers"]] == ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]
    assert g["outline"]["polygons"] and g["pads"] and g["vias"] and g["footprints"]
    fp = g["footprints"][0]
    assert {"ref", "value", "x", "y", "bbox", "courtyard"} <= set(fp)


# ---------------------------------------------------------------- Gerber
def test_gerber_matches_kicad_area(esp):
    g = load_board(ESP_GERBERS)
    assert len(g.copper_layers) == 4
    for a, b in zip(esp.copper_layer_names, g.copper_layer_names):
        ea, ga = esp.copper_area(a), g.copper_area(b)
        assert abs(ga - ea) / ea < 0.01
    fields = {a.field for a in g.assumptions}
    assert any(f.startswith("er[") for f in fields) and "board_thickness" in fields
    assert g.has_nets and "GND" in g.nets  # from X2 .N attributes


def test_user_stackup_overrides(tmp_path):
    y = tmp_path / "stackup.yaml"
    y.write_text("board_thickness_m: 1.6e-3\nlayers:\n"
                 "  - {name: F.Cu, type: copper, thickness_m: 70e-6}\n"
                 "  - {name: c1, type: dielectric, thickness_m: 0.5e-3, er: 4.2}\n"
                 "  - {name: In1.Cu, type: copper}\n"
                 "  - {name: c2, type: dielectric, thickness_m: 0.5e-3, er: 4.2, loss_tangent: 0.01}\n"
                 "  - {name: In2.Cu, type: copper, thickness_m: 17.5e-6}\n"
                 "  - {name: c3, type: dielectric, thickness_m: 0.5e-3, er: 4.2, loss_tangent: 0.01}\n"
                 "  - {name: B.Cu, type: copper, thickness_m: 70e-6}\n")
    b = load_board(ESP, stackup=y)
    d = [L for L in b.stackup if L.type == "dielectric"]
    assert all(L.er == 4.2 for L in d)
    # c1 has no loss tangent in the yaml: keeps the file's 0.02 with source "file"
    assert d[0].loss_tangent == 0.02 and d[0].sources["loss_tangent"] == "file" and d[0].sources["er"] == "user"
    assert b.copper_layers[0].thickness_m == pytest.approx(70e-6) and b.copper_layers[0].source == "user"
    assert b.copper_layers[1].thickness_m == pytest.approx(35e-6) and b.copper_layers[1].source == "file"


def test_user_stackup_bad_layer_count(tmp_path):
    y = tmp_path / "s.yaml"
    y.write_text("layers:\n  - {name: F.Cu, type: copper}\n")
    with pytest.raises(InputFileError, match="copper layers"):
        load_board(ESP, stackup=y)


# ---------------------------------------------------------------- archives
def test_zip_traversal_rejected(tmp_path):
    z = tmp_path / "evil.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("../evil.txt", "x")
    with pytest.raises(InputFileError, match="traversal"):
        extract_zip(z, tmp_path / "out")
    z2 = tmp_path / "abs.zip"
    with zipfile.ZipFile(z2, "w") as f:
        f.writestr("/etc/evil.txt", "x")
    with pytest.raises(InputFileError, match="absolute"):
        extract_zip(z2, tmp_path / "out2")


def test_gerber_zip_import(tmp_path):
    z = tmp_path / "g.zip"
    with zipfile.ZipFile(z, "w") as f:
        for p in sorted(ESP_GERBERS.iterdir()):
            f.write(p, f"wrap/{p.name}")
    b = load_board(z)
    assert len(b.copper_layers) == 4 and b.source.path == str(z)


def test_missing_and_unsupported(tmp_path):
    with pytest.raises(InputFileError, match="not found"):
        load_board(tmp_path / "nope.kicad_pcb")
    p = tmp_path / "x.step"
    p.write_text("ISO-10303-21;")
    with pytest.raises(InputFileError, match="unsupported"):
        load_board(p)


def test_truncated_kicad_reports_line(tmp_path):
    txt = MPPT.read_text()
    bad = tmp_path / "broken.kicad_pcb"
    bad.write_text(txt[: len(txt) // 3])
    with pytest.raises(BoardParseError) as e:
        load_board(bad)
    assert e.value.line and "broken.kicad_pcb" in str(e.value)


# ---------------------------------------------------------------- synthetic KiCad 8 board
KICAD8 = '''(kicad_pcb (version 20240108) (generator "pcbnew") (generator_version "8.0")
  (general (thickness 1.6))
  (layers (0 "F.Cu" signal) (1 "In1.Cu" signal) (2 "In2.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (net 0 "") (net 1 "A") (net 2 "GND")
  (gr_rect (start 0 0) (end 10 10) (stroke (width 0.1) (type default)) (fill none) (layer "Edge.Cuts"))
  (segment (start 2 5) (end 5 5) (width 0.25) (layer "F.Cu") (net 1))
  (arc (start 5 5) (mid 6.5 3.5) (end 8 5) (width 0.25) (layer "B.Cu") (net 1))
  (via (at 5 5) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (remove_unused_layers yes) (keep_end_layers yes) (net 1))
  (via (at 7 7) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 2))
  (zone (net 2) (net_name "GND") (layer "In1.Cu") (hatch edge 0.5) (connect_pads (clearance 0.2))
    (min_thickness 0.25) (filled_areas_thickness no) (fill yes)
    (polygon (pts (xy 6 6) (xy 9 6) (xy 9 9) (xy 6 9)))
    (filled_polygon (layer "In1.Cu") (pts (xy 6 6) (xy 9 6) (xy 9 9) (xy 6 9))))
  (footprint "R_0603" (layer "B.Cu") (at 3 8 90)
    (property "Reference" "R1" (at 0 0 0) (layer "B.SilkS"))
    (property "Value" "10k" (at 0 0 0) (layer "B.Fab"))
    (pad "1" smd roundrect (at -0.8 0 90) (size 0.9 0.95) (layers "B.Cu" "B.Mask") (roundrect_rratio 0.25) (net 1 "A"))
    (pad "2" smd roundrect (at 0.8 0 90) (size 0.9 0.95) (layers "B.Cu" "B.Mask") (roundrect_rratio 0.25) (net 2 "GND"))
    (fp_line (start -1.5 -0.8) (end 1.5 -0.8) (stroke (width 0.05) (type solid)) (layer "B.CrtYd")))
)'''


def test_synthetic_kicad8(tmp_path):
    p = tmp_path / "k8.kicad_pcb"
    p.write_text(KICAD8)
    b = load_board(p)
    assert b.copper_layer_names == ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]
    assert set(b.nets) == {"A", "GND"}
    v1, v2 = b.vias
    # remove_unused_layers: annulus only where net A connects (outer layers kept)
    assert v1.pad_layers == ["F.Cu", "B.Cu"] and v2.pad_layers is None
    assert v1.layers == ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]
    # In2.Cu holds only the GND via annulus (0.6 mm pad minus 0.3 mm hole)
    ann = math.pi * (0.3e-3 ** 2 - 0.15e-3 ** 2)
    assert abs(b.copper_area("In2.Cu") - ann) / ann < 0.01
    # the arc track is a half circle of radius 1.5 mm
    a = b.arcs[0]
    assert all(abs(math.dist(q, (6.5e-3, 5e-3)) - 1.5e-3) < 1e-9 for q in a.points)
    fp = b.footprints[0]
    assert fp.ref == "R1" and fp.value == "10k" and fp.side == "bottom" and fp.rotation_deg == 90
    # pad 1 at local (-0.8, 0) rotated by 90 deg (KiCad sense) -> global (3, 8.8)
    p1 = fp.pads[0]
    assert abs(p1.at[0] - 3e-3) < 1e-12 and abs(p1.at[1] - 8.8e-3) < 1e-12
    assert fp.courtyard and fp.bbox is not None
    assert b.bbox() == pytest.approx((0.0, 0.0, 0.01, 0.01))


def test_net_classes_and_queries(mppt):
    assert set(mppt.net_classes) == {"Default", "Power"}
    assert mppt.net_classes["Power"]["track_width_m"] == pytest.approx(0.4e-3)
    assert mppt.net_class("GND") == "Power" and mppt.net_class("/BAT+") == "Default"
    assert mppt.footprint("U1") is not None
    assert {"LM5107", "LMR16006X"} <= {f.value for f in mppt.footprints}
    assert len(mppt.vias_of_net("GND")) > 10 and mppt.pads_of_net("GND")
    assert "GND" in mppt.net_layers("GND")
    s = board_summary(mppt)
    assert {c["name"] for c in s["net_classes"]} == {"Default", "Power"}
    assert all(L["n_islands"] >= 1 for L in s["copper_layers"])


def test_errors_inside_archives_name_the_archive(tmp_path):
    z = tmp_path / "badk.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("proj/board.kicad_pcb", '(kicad_pcb (version 20221018)\n (layers (0 "F.Cu" signal))\n'
                                           ' (segment (start 1 x) (end 2 2) (width 0.2) (layer "F.Cu"))\n)')
    with pytest.raises(BoardParseError) as e:
        load_board(z)
    assert f"{z}!proj/board.kicad_pcb" in str(e.value) and e.value.line == 3
    empty = tmp_path / "empty.zip"
    zipfile.ZipFile(empty, "w").close()
    with pytest.raises(InputFileError, match="archive contains no recognisable board files"):
        load_board(empty)


def _tgz(path, entries):
    """Build a .tgz from (name, kind, payload) with kind in file|dir|sym|hard|fifo."""
    import io
    import tarfile
    with tarfile.open(path, "w:gz") as tf:
        for name, kind, payload in entries:
            ti = tarfile.TarInfo(name)
            if kind == "file":
                data = payload.encode() if isinstance(payload, str) else payload
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
                continue
            ti.type = {"dir": tarfile.DIRTYPE, "sym": tarfile.SYMTYPE, "hard": tarfile.LNKTYPE,
                       "fifo": tarfile.FIFOTYPE}[kind]
            ti.linkname = payload or ""
            tf.addfile(ti)
    return path


@pytest.mark.parametrize("entries,expect", [
    ([("../evil.txt", "file", "x")], "path traversal"),
    ([("odb/../../evil.txt", "file", "x")], "path traversal"),
    ([("/etc/evil.txt", "file", "x")], "absolute path"),
    ([("odb/link", "sym", "/etc/passwd")], "links are not allowed"),
    ([("odb/a.txt", "file", "x"), ("odb/hard", "hard", "odb/a.txt")], "links are not allowed"),
    ([("odb/pipe", "fifo", None)], "devices and FIFOs"),
])
def test_tar_unsafe_members_rejected(tmp_path, entries, expect):
    arc = _tgz(tmp_path / "bad.tgz", entries)
    dest = tmp_path / "out"
    with pytest.raises(InputFileError, match=expect):
        extract_tar(arc, dest)
    assert not dest.exists() or not any(dest.rglob("*"))  # nothing written before validation
    assert not (tmp_path / "evil.txt").exists()


def test_tar_rejected_through_load_board(tmp_path):
    arc = _tgz(tmp_path / "board_odb.tgz", [("odb/matrix/matrix", "file", ""), ("odb/x", "sym", "../../secret")])
    with pytest.raises(InputFileError, match="links are not allowed") as ei:
        load_board(arc)
    assert "board_odb.tgz" in str(ei.value)


def test_tar_streams_large_member(tmp_path, monkeypatch):
    import pcb_em_sim.board.safezip as sz
    payload = b"0123456789abcdef" * (3 << 16)  # 3 MB: several 1 MB chunks
    arc = _tgz(tmp_path / "ok.tgz", [("odb", "dir", None), ("odb/big.bin", "file", payload)])
    out = extract_tar(arc, tmp_path / "out")
    assert (out / "odb/big.bin").read_bytes() == payload
    monkeypatch.setattr(sz, "MAX_MEMBER_BYTES", 1 << 20)
    with pytest.raises(InputFileError, match="limit"):
        extract_tar(arc, tmp_path / "out2")
    monkeypatch.setattr(sz, "MAX_MEMBER_BYTES", 300 << 20)
    monkeypatch.setattr(sz, "MAX_MEMBERS", 1)
    with pytest.raises(InputFileError, match="more than 1 members"):
        extract_tar(arc, tmp_path / "out3")


def test_tar_corrupt(tmp_path):
    p = tmp_path / "junk.tgz"
    p.write_bytes(b"\x1f\x8b\x08\x00" + b"not really gzip" * 20)
    with pytest.raises(InputFileError, match="tar archive"):
        extract_tar(p, tmp_path / "o")
