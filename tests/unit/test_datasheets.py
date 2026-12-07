"""Unit tests for pcb_em_sim.datasheets (J3): units, vocabulary, patterns, tables, parts, overrides, LLM layer."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from pcb_em_sim.datasheets import CANONICAL, extract_datasheets, read_overrides, write_outputs
from pcb_em_sim.datasheets.candidates import Candidate
from pcb_em_sim.datasheets.extract import extract_file, select
from pcb_em_sim.datasheets.layout import Block, Row, Word, merge_subscripts
from pcb_em_sim.datasheets.llm import (build_request, citation_matches, parse_response, propose)
from pcb_em_sim.datasheets.overrides import apply_overrides, write_overrides
from pcb_em_sim.datasheets.parts import (PartInfo, choose_primary, normalise_value, part_token, tag_matches)
from pcb_em_sim.datasheets.tables import detect_header, row_candidates
from pcb_em_sim.datasheets.text import block_candidates
from pcb_em_sim.datasheets.units import QUANTITY_RE, fmt_si, parse_number, parse_unit, same_value, to_si
from pcb_em_sim.datasheets.vocab import match_label, section_kind
from pcb_em_sim.errors import InputFileError

ROOT = Path(__file__).resolve().parents[2]
DS = ROOT / "examples" / "datasheets"
LMR = DS / "lmr16006.pdf"
LM5107 = DS / "lm5107.pdf"
ESP = ROOT / "examples" / "boards" / "esp32-poe-m1" / "ESP32-PoE_Rev_M1.kicad_pcb"
needs_pdfs = pytest.mark.skipif(not LMR.exists(), reason="example datasheets not present")


@pytest.fixture(autouse=True)
def _private_cache(tmp_path_factory, monkeypatch):
    """Keep the extraction cache of the tests out of ~/.cache."""
    monkeypatch.setenv("PCBEM_CACHE_DIR", str(tmp_path_factory.getbasetemp() / "pcbem-cache"))


# ---------------------------------------------------------------------------------------------------------
# units
# ---------------------------------------------------------------------------------------------------------
def test_units_and_numbers():
    assert parse_unit("kHz") == (1e3, "Hz")
    assert parse_unit("mA") == (1e-3, "A")
    assert parse_unit("µs") == (1e-6, "s")
    assert parse_unit("KHz") == (1e3, "Hz")  # ST writes KHz
    assert parse_unit("°C") is None and parse_unit("m") is None and parse_unit("mΩ") is None
    assert parse_number("−0.3") == -0.3 and parse_number("–40") == -40
    assert parse_number("38.9(3)") == 38.9
    assert parse_number("96%") is None and parse_number("–") is None and parse_number("VIN") is None
    assert to_si(700, "kHz") == (700e3, "Hz")
    assert fmt_si(7e5, "Hz") == "700 kHz" and fmt_si(1.5e-8, "s") == "15 ns"
    assert same_value(700e3, 705e3) and not same_value(700e3, 2.1e6)


def test_quantity_regex():
    t = "Drives 1000 pF Load With 15-ns Rise and Fall Times; 4 V to 60 V; 2.4MHz switching; TPS62A02 1A, 2A"
    found = [(m.group("num"), m.group("unit")) for m in QUANTITY_RE.finditer(t)]
    assert ("15", "ns") in found and ("4", "V") in found and ("60", "V") in found and ("2.4", "MHz") in found
    assert ("62", "A") not in found  # part numbers are not quantities
    assert ("1", "A") in found and ("2", "A") in found


# ---------------------------------------------------------------------------------------------------------
# vocabulary and sections
# ---------------------------------------------------------------------------------------------------------
def _names(label, symbol=None):
    return sorted(m[0].name for m in match_label(label, symbol))


def test_vocabulary():
    assert _names("Peak Pulldown Current") == ["i_peak_sink"]
    assert _names("Peak Pullup Current") == ["i_peak_source"]
    assert _names("Either Output Rise/Fall Time") == ["t_fall", "t_rise"]
    assert _names("Lower Turn-Off Propagation Delay") == ["t_prop"]
    assert _names("Delay Matching: Lower Turn-On and Upper Turn-Off Propagation Delay") == []
    assert _names("High-Level Input Voltage Threshold") == []
    assert _names("Input supply voltage range") == ["v_in"]
    assert _names("Switching frequency") == ["f_sw"]
    assert _names("Peak Current limit") == ["i_limit"]
    assert _names("Low-side valley current limit") == []
    assert _names("Shutdown supply current") == []
    assert _names("VDD", "VDD") == ["v_supply"]
    assert _names("FB voltage", "VFB") == ["v_fb"]


def test_section_kinds():
    assert section_kind("11.1 Layout Guidelines") == "layout_guidelines"
    assert section_kind("6 Pin Configuration and Functions") == "pin_functions"
    assert section_kind("Table 5-1. Pin Functions") == "pin_functions"
    assert section_kind("7.5 Electrical Characteristics") == "electrical_characteristics"
    assert section_kind("6.6 Switching Characteristics") == "switching_characteristics"
    assert section_kind("7.3 Recommended Operating Conditions") == "recommended_operating_conditions"
    assert section_kind("7.1 Absolute Maximum Ratings (1)") == "absolute_maximum_ratings"
    assert section_kind("1 Features") is None


# ---------------------------------------------------------------------------------------------------------
# layout helpers, tables and text patterns on synthetic words
# ---------------------------------------------------------------------------------------------------------
def W(text, x0, top=100.0, size=9.0, width=None):
    w = width if width is not None else 0.5 * size * len(text)
    return Word(text, x0, top, x0 + w, top + size, size)


def test_subscript_merge():
    v = W("V", 50, 100, 9.0, 6.0)
    sub = Word("IN", 56.2, 104.0, 63.0, 110.0, 7.0)
    out = merge_subscripts([v, sub, W("Operating", 120)])
    assert [w.text for w in out] == ["VIN", "Operating"]


def _hdr_row():
    words = [W("PARAMETER", 60), W("TEST", 200), W("CONDITIONS", 222), W("MIN", 330), W("TYP", 370), W("MAX", 410),
             W("UNIT", 450)]
    return Row(words, "table", 0, 0)


def test_table_row_min_typ_max_and_variants():
    hdr = detect_header(_hdr_row())
    assert hdr and set(hdr.cols) == {"min", "typ", "max", "unit"}
    assert hdr.cond_x0 is not None and hdr.cond_x0 < 200
    page = SimpleNamespace(number=5)
    names = {"LMR16006", "LMR16006X", "LMR16006Y"}
    r1 = Row([W("fSW", 60, 120), W("Switching", 90, 120), W("frequency", 130, 120), W("LMR16006X", 200, 120),
              W("595", 330, 120), W("700", 370, 120), W("805", 410, 120), W("kHz", 450, 120)], "table", 0, 1)
    c1 = row_candidates(page, r1, hdr, [(120.0, "kHz")], "electrical_characteristics", names)
    assert len(c1) == 1 and c1[0].parameter == "f_sw" and c1[0].value == pytest.approx(700e3)
    assert c1[0].tags == ("LMR16006X",) and c1[0].column == "typ" and c1[0].method == "table"
    # continuation row: no label, own variant, unit from the merged cell above
    r2 = Row([W("LMR16006Y", 200, 134), W("1785", 330, 134), W("2100", 370, 134), W("2415", 410, 134)], "table", 0, 2)
    c2 = row_candidates(page, r2, hdr, [(120.0, "kHz")], "electrical_characteristics", names)
    assert len(c2) == 1 and c2[0].value == pytest.approx(2.1e6) and c2[0].tags == ("LMR16006Y",)
    assert c2[0].base_confidence < c1[0].base_confidence  # unit inferred from the neighbouring row


def test_table_row_range_parameter():
    hdr = detect_header(Row([W("MIN", 330), W("NOM", 370), W("MAX", 410), W("UNIT", 450)], "table", 0, 0))
    r = Row([W("VIN", 60, 120), W("Input", 90, 120), W("supply", 115, 120), W("voltage", 145, 120),
             W("range", 180, 120), W("2.5", 330, 120), W("5.5", 410, 120), W("V", 452, 120)], "table", 0, 1)
    cs = row_candidates(SimpleNamespace(number=4), r, hdr, [], "recommended_operating_conditions", set())
    got = {c.parameter: c.value for c in cs}
    assert got == {"v_in_min": 2.5, "v_in_max": 5.5}


def _block(text, bullet=True):
    words, x = [], 60.0
    for t in text.split():
        words.append(W(t, x, 100.0, 9.0))
        x += 0.5 * 9.0 * len(t) + 2.5
    return Block(words, bullet)


def test_free_text_patterns():
    page = SimpleNamespace(number=1)
    got = {(c.parameter, round(c.value, 12)) for c in
           block_candidates(page, _block("• High Peak Output Current (1.4-A Sink / 1.3-A Source)"), None, "LM5107", set())}
    assert got == {("i_peak_sink", 1.4), ("i_peak_source", 1.3)}
    got = {c.parameter: c.value for c in
           block_candidates(page, _block("• Drives 1000 pF Load With 15-ns Rise and Fall Times"), None, None, set())}
    assert got == {"t_rise": pytest.approx(15e-9), "t_fall": pytest.approx(15e-9)}
    got = {c.parameter: c.value for c in
           block_candidates(page, _block("• Input Voltage Range 4 V to 60 V"), None, None, set())}
    assert got == {"v_in_min": 4.0, "v_in_max": 60.0}
    cs = block_candidates(page, _block("• Output Current up to 600 mA"), None, None, set())
    assert [(c.parameter, c.value, c.method) for c in cs] == [("i_out_max", pytest.approx(0.6), "labelled_line")]
    # variant written after the value
    cs = block_candidates(page, _block("Operating frequency is fixed at 0.7 MHz (X version) and 2.1 MHz (Y version) "
                                       "allowing the use of small external components while still being able to "
                                       "have low output ripple voltage.", bullet=False), None, "LMR16006",
                          {"LMR16006X", "LMR16006Y"})
    assert {(c.tags, c.value) for c in cs} == {(("LMR16006X",), 0.7e6), (("LMR16006Y",), 2.1e6)}
    assert all(c.method == "free_text" for c in cs)
    # threshold lines and example-design sections give nothing
    assert block_candidates(page, _block("• Input Voltage Threshold 1.8 V"), None, None, set()) == []
    assert block_candidates(page, _block("• Output current of 2 A"), "application_information", None, set()) == []


def test_block_bbox_is_union_of_matched_words():
    b = _block("• Input Voltage Range 4 V to 60 V")
    c = block_candidates(SimpleNamespace(number=1), b, None, None, set())[0]
    assert c.bbox[0] >= b.words[1].x0 - 1e-9 and c.bbox[2] <= b.words[-1].x1 + 1e-9


# ---------------------------------------------------------------------------------------------------------
# parts
# ---------------------------------------------------------------------------------------------------------
def test_part_helpers():
    assert normalise_value("TPS62A02ADRLR(SOT-563-6)") == "TPS62A02ADRLR"
    assert normalise_value("NA(SN74LVC1G04DBVR(SOT23-5))") == "SN74LVC1G04DBVR"
    assert part_token("TPS62A02xDRL") == "TPS62A02xDRL" and part_token("lmr16006x") == "LMR16006X"
    assert tag_matches("TPS62A02", "TPS62A02A") and not tag_matches("TPS62A01", "TPS62A02A")
    assert tag_matches("TPS62A02xDRL", "TPS62A02ADRLR") and not tag_matches("TPS62A02xDDC", "TPS62A02ADRLR")


def test_choose_primary_variant_from_board():
    info = PartInfo(family=["LMR16006"], names={"LMR16006", "LMR16006X", "LMR16006Y", "LMR16006XDDCR"},
                    device_names={"LMR16006"})
    choose_primary(info, "lmr16006", [("U4", "LMR16006X"), ("R1", "10k")])
    assert info.primary == "LMR16006X" and info.generic == "LMR16006" and info.source == "board"
    assert info.board_refs == [{"ref": "U4", "value": "LMR16006X"}]
    info2 = PartInfo(family=["LMR16006"], names=set(info.names), device_names={"LMR16006"})
    choose_primary(info2, "lmr16006", None)
    assert info2.primary == "LMR16006" and info2.source == "file name"


# ---------------------------------------------------------------------------------------------------------
# selection on real PDFs
# ---------------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def lmr_board():
    return extract_file(LMR, [("U4", "LMR16006X")], keep_layouts=True)


@needs_pdfs
def test_variant_selection_with_board(lmr_board):
    vals = select(lmr_board)
    fsw = [v for v in vals if v["parameter"] == "f_sw"]
    sel = [v for v in fsw if v["role"] == "selected"]
    assert len(sel) == 1 and sel[0]["value"] == pytest.approx(700e3) and sel[0]["status"] == "accepted"
    assert sel[0]["part"] == "LMR16006X" and sel[0]["method"] == "table" and sel[0]["page"] == 5
    y = [v for v in fsw if v["part"] == "LMR16006Y"]
    assert y and all(v["status"] == "alternative" and v["role"] == "other_variant" for v in y)
    assert any(v["value"] == pytest.approx(2.1e6) and v["page"] == 5 for v in y)
    for v in vals:
        assert v["page"] >= 1 and len(v["bbox"]) == 4 and v["text"] and 0 <= v["confidence"] <= 1
        assert v["parameter"] in CANONICAL


@needs_pdfs
def test_variant_selection_without_board():
    vals = select(extract_file(LMR, None))
    sel = {(v["part"], v["parameter"]): v["value"] for v in vals if v["role"] == "selected"}
    assert sel[("LMR16006X", "f_sw")] == pytest.approx(700e3)
    assert sel[("LMR16006Y", "f_sw")] == pytest.approx(2.1e6)
    assert sel[("LMR16006", "v_in_max")] == pytest.approx(60.0)


@needs_pdfs
def test_sections_pins_and_agreement(lmr_board):
    from pcb_em_sim.datasheets.extract import section_records
    secs = section_records(lmr_board)
    kinds = {(s["kind"], s["page"]) for s in secs}
    assert ("layout_guidelines", 17) in kinds and ("pin_functions", 3) in kinds
    lg = next(s for s in secs if s["kind"] == "layout_guidelines")
    assert "feedback" in lg["excerpt"].lower()
    assert {p["name"] for p in lmr_board.pins} >= {"CB", "GND", "FB", "SHDN", "VIN", "SW"}
    vin = next(p for p in lmr_board.pins if p["name"] == "VIN")
    assert vin["pin"] == "5" and vin["page"] == 3 and vin["type"] == "I"
    # v_in on p.1 (features), p.4 (rec. op.) and p.5 (electrical) agree -> confidence above the table base
    v = next(v for v in select(lmr_board) if v["parameter"] == "v_in_max" and v["role"] == "selected")
    assert v["confidence"] > 0.9


def test_conflict_lowers_confidence():
    info = PartInfo(family=["X1000"], names={"X1000"}, device_names={"X1000"}, primary="X1000", generic="X1000")
    a = Candidate("i_limit", 1.2, "A", 5, (0, 0, 1, 1), "Current limit 1.2 A", "table", 0.9, key=0)
    b = Candidate("i_limit", 2.0, "A", 6, (0, 0, 1, 1), "Current limit 2.0 A", "table", 0.9, key=1)
    res = SimpleNamespace(info=info, candidates=[a, b], name="x.pdf")
    vals = select(res)
    sel = [v for v in vals if v["role"] == "selected"][0]
    assert sel["status"] == "needs_review" and sel["confidence"] < 0.8
    assert any("conflicting" in n for n in sel["notes"])


# ---------------------------------------------------------------------------------------------------------
# overrides
# ---------------------------------------------------------------------------------------------------------
def _sel(value=700e3, status="accepted"):
    return {"part": "LMR16006X", "parameter": "f_sw", "value": value, "unit": "Hz", "file": "lmr16006.pdf", "page": 5,
            "bbox": [1, 2, 3, 4], "text": "fSW ...", "confidence": 0.7, "method": "table", "status": status,
            "original_value": None, "role": "selected", "notes": []}


def test_overrides_round_trip(tmp_path):
    vals = [_sel(status="needs_review")]
    p = tmp_path / "datasheet_overrides.yaml"
    assert write_overrides(p, vals, 0.8) == 1
    text = p.read_text()
    assert "needs_review" in text and "lmr16006.pdf" in text
    assert read_overrides(p) == []  # needs_review entries are not applied
    p.write_text(text.replace("status: needs_review", "status: overridden").replace("value: 700000.0", 'value: "2.1 MHz"'))
    ov = read_overrides(p)
    assert len(ov) == 1 and ov[0]["value"] == pytest.approx(2.1e6)
    log = apply_overrides(vals, ov, {"f_sw": "Hz"})
    assert vals[0]["status"] == "overridden" and vals[0]["original_value"] == pytest.approx(700e3)
    assert vals[0]["page"] == 5 and vals[0]["text"] == "fSW ..." and log
    # the rewritten file keeps the overridden entry so it round-trips
    write_overrides(p, vals, 0.8)
    assert read_overrides(p)[0]["value"] == pytest.approx(2.1e6)


def test_overrides_confirm_and_add(tmp_path):
    p = tmp_path / "o.yaml"
    p.write_text("overrides:\n  - {file: lmr16006.pdf, part: LMR16006X, parameter: f_sw, value: 700e3, unit: Hz, status: confirmed}\n"
                 "  - {file: lmr16006.pdf, part: LMR16006X, parameter: t_rise, value: 5e-9, unit: s, status: overridden}\n")
    vals = [_sel()]
    ov = read_overrides(p)
    assert ov[0]["value"] == pytest.approx(700e3)  # "700e3" is a string for YAML 1.1; still read as a number
    apply_overrides(vals, ov, {"f_sw": "Hz", "t_rise": "s"})
    assert vals[0]["status"] == "confirmed" and vals[0]["original_value"] is None
    added = [v for v in vals if v["parameter"] == "t_rise"][0]
    assert added["method"] == "user" and added["status"] == "overridden" and added["page"] is None


@pytest.mark.parametrize("body,msg", [
    ("overrides: [", "invalid YAML"),
    ("- a\n- b\n", "expected a mapping"),
    ("overrides:\n  - {file: a.pdf, parameter: f_sw, value: 1, unit: kHz, status: overridden}\n", "not an SI base unit"),
    ("overrides:\n  - {file: a.pdf, parameter: fsw, value: 1, unit: Hz, status: overridden}\n", "unknown parameter"),
    ("overrides:\n  - {file: a.pdf, parameter: f_sw, value: fast, unit: Hz, status: overridden}\n", "cannot read value"),
])
def test_overrides_errors(tmp_path, body, msg):
    p = tmp_path / "bad.yaml"
    p.write_text(body)
    with pytest.raises(InputFileError, match=msg):
        read_overrides(p)


# ---------------------------------------------------------------------------------------------------------
# optional LLM layer with a mocked client
# ---------------------------------------------------------------------------------------------------------
def _cit(text, page):
    return SimpleNamespace(type="page_location", cited_text=text, start_page_number=page, end_page_number=page + 1,
                           document_index=0)


class FakeClient:
    """Records the request and answers with canned text blocks + citations (no network)."""

    def __init__(self, blocks):
        self.blocks = blocks
        self.requests = []
        self.messages = self

    def create(self, **kw):
        self.requests.append(kw)
        return SimpleNamespace(content=self.blocks, stop_reason="end_turn")


def _tb(text, cits=()):
    return SimpleNamespace(type="text", text=text, citations=list(cits))


def test_citation_matching():
    page = "Operating frequency is fixed at 0.7 MHz (X version)\nand 2.1 MHz (Y version)"
    assert citation_matches("fixed at 0.7 MHz (X version) and 2.1 MHz", page)
    assert citation_matches("fixedat0.7MHz", page)  # whitespace-insensitive
    assert not citation_matches("fixed at 0.9 MHz", page)


def test_parse_response_attaches_citations():
    resp = SimpleNamespace(content=[
        _tb("Here are the values.\nPROPOSAL | f_sw | LMR16006X | 0.7 | MHz"),
        _tb(" ", [_cit("frequency is fixed at 0.7 MHz", 1)]),
        _tb("\nPROPOSAL | t_rise | LMR16006 | 3 | ns\n"),
    ])
    props = parse_response(resp)
    assert [p["parameter"] for p in props] == ["f_sw", "t_rise"]
    assert len(props[0]["citations"]) == 1 and props[1]["citations"] == []


@needs_pdfs
def test_llm_layer_accepts_only_verified_citations(lmr_board):
    page1 = lmr_board.page_text[1]
    assert "0.7 MHz" in page1
    blocks = [
        _tb("PROPOSAL | f_sw | LMR16006X | 0.7 | MHz", [_cit("Operating frequency is fixed at 0.7 MHz (X version)", 1)]),
        _tb("\nPROPOSAL | t_rise | LMR16006 | 12 | ns", [_cit("rise time is 12 ns typical", 5)]),  # not in the PDF
        _tb("\nPROPOSAL | t_fall | LMR16006 | 40 | ns", [_cit("Operating frequency is fixed at 0.7 MHz", 1)]),  # wrong number
        _tb("\nPROPOSAL | t_prop | LMR16006 | 30 | ns"),  # no citation
        _tb("\nPROPOSAL | v_in_max | LMR16006 | 60 | V", [_cit("Input Voltage Range 4 V to 60 V", 1)]),  # already found
    ]
    client = FakeClient(blocks)
    found = ["v_in_min", "v_in_max", "v_fb", "i_out_max", "i_limit"]
    cands, log = propose(lmr_board, found, client=client, model="test-model")
    req = client.requests[0]
    doc = req["messages"][0]["content"][0]
    assert doc["type"] == "document" and doc["citations"] == {"enabled": True}
    assert doc["source"]["media_type"] == "application/pdf" and req["model"] == "test-model"
    assert len(cands) == 1
    c = cands[0]
    assert c.parameter == "f_sw" and c.value == pytest.approx(700e3) and c.method == "llm_cited" and c.page == 1
    assert c.tags == ("LMR16006X",) and c.bbox[2] > c.bbox[0] and c.bbox[3] > c.bbox[1]
    reasons = {d["parameter"]: d["reason"] for d in log["dropped"]}
    assert "does not match" in reasons["t_rise"]
    assert "number is not in the cited text" in reasons["t_fall"]
    assert reasons["t_prop"] == "no citation"
    assert reasons["v_in_max"] == "already found by the patterns"


def test_llm_request_shape():
    req = build_request(b"%PDF-1.4", "x.pdf", "X1000", ["f_sw"], "claude-opus-5-5")
    content = req["messages"][0]["content"]
    assert content[0]["source"]["type"] == "base64" and content[1]["type"] == "text"
    assert "f_sw" not in content[1]["text"].split("NOT found")[1].split("For each")[0]
    assert "never compute" in content[1]["text"]


@needs_pdfs
def test_llm_values_always_need_review(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    client = FakeClient([_tb("PROPOSAL | t_rise | LM5107 | 15 | ns", [_cit("15-ns Rise and Fall", 1)]),
                         _tb("\nPROPOSAL | v_out | LMR16006 | 0.765 | V",
                             [_cit("It has a 0.765 V typical feedback voltage.", 1)])])
    doc = extract_datasheets([LMR], llm_client=client)
    llm_vals = [v for v in doc["values"] if v["method"] == "llm_cited"]
    assert len(llm_vals) == 1 and llm_vals[0]["parameter"] == "v_out"
    assert llm_vals[0]["status"] == "needs_review" and llm_vals[0]["page"] == 1
    assert doc["llm"]["enabled"] and doc["llm"]["files"][0]["accepted"]
    w = write_outputs(doc, tmp_path)
    assert w["needs_review"] >= 1 and "v_out" in (tmp_path / "datasheet_overrides.yaml").read_text()


@needs_pdfs
def test_no_llm_without_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    doc = extract_datasheets([LM5107])
    assert doc["llm"]["enabled"] is False and all(v["method"] != "llm_cited" for v in doc["values"])


# ---------------------------------------------------------------------------------------------------------
# board: parts without a datasheet, CLI, licence hygiene
# ---------------------------------------------------------------------------------------------------------
@needs_pdfs
@pytest.mark.skipif(not ESP.exists(), reason="ESP32 example board not present")
def test_missing_datasheet_assumptions_and_board_match(tmp_path):
    doc = extract_datasheets([DS / "tps62a02a.pdf"], board=ESP)
    f = doc["files"][0]
    assert f["part"] == "TPS62A02A" and f["board_refs"][0]["ref"] == "U7"
    tx = [a for a in doc["assumptions"] if a.get("part") == "TX4138"]
    assert {a["parameter"] for a in tx} == {"f_sw", "t_rise", "t_fall", "i_out_max"}
    assert all(a["category"] == "datasheet" and "no datasheet" in a["reason"] for a in tx)
    u7 = [a for a in doc["assumptions"] if a.get("ref") == "U7"]
    assert u7 and all("no datasheet" not in a["reason"] for a in u7)  # only edge-time defaults for the matched part
    assert {a["parameter"] for a in u7} == {"t_rise", "t_fall"}
    # a supply rail through a filter inductor does not make a part a switching candidate
    esp = [p for p in doc["parts_without_datasheet"] if p["ref"] == "U6"]
    assert esp and not esp[0]["switching_candidate"]


@needs_pdfs
def test_cli_datasheets(tmp_path, capsys):
    from pcb_em_sim.cli import main
    rc = main(["datasheets", str(LMR), "--out", str(tmp_path), "--json", str(tmp_path / "v.json"), "--no-llm"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "LMR16006" in out and "f_sw" in out
    d = json.loads((tmp_path / "v.json").read_text())
    assert d["schema"] == "pcbem.datasheet_values/1" and (tmp_path / "datasheet_overrides.yaml").exists()
    assert main(["datasheets", str(tmp_path / "nope.pdf")]) == 1


def test_no_agpl_pdf_libraries():
    assert [m for m in ("fitz", "pymupdf", "marker") if importlib.util.find_spec(m)] == []


@needs_pdfs
def test_cache_reuses_extraction_and_redoes_board_choice():
    a = extract_datasheets([LMR], board=None)
    b = extract_datasheets([LMR], board=None)
    assert b["files"][0]["cached"]  # the second run reads the cache written by the first (or an earlier test)
    strip = lambda d: [(v["part"], v["parameter"], v["value"], v["page"], v["status"], v["role"]) for v in d["values"]]
    assert strip(a) == strip(b)
    from pcb_em_sim.datasheets.api import extract_cached
    res = extract_cached(LMR, [("U4", "LMR16006X")])
    assert res.cached and res.info.primary == "LMR16006X" and all(p["part"] == "LMR16006X" for p in res.pins)
    res2 = extract_cached(LMR, None)
    assert res2.info.primary == "LMR16006" and res2.info.board_refs == []


def test_pin_table_with_symbol_column():
    from pcb_em_sim.datasheets.tables import pin_rows
    def row(i, cells, y):
        ws, boxes, x = [], [], 50.0
        for c in cells:
            boxes.append((x, y, x + 90, y + 12))
            for k, t in enumerate(c.split()):
                ws.append(W(t, x + 2 + 20 * k, y + 2, 7.0, 15))
            x += 90
        return Row(ws, "table", 0, i, boxes)
    rows = [row(0, ["Pin No.", "Symbol", "Description"], 100), row(1, ["1", "IN +", "Non inverting input"], 114),
            row(2, ["2", "GND", "Ground"], 128), row(3, ["3", "OUTH", "Source pin"], 142)]
    page = SimpleNamespace(number=3, rows=rows)
    pins = pin_rows(page, lambda p, t: "pin_functions", "NCP81074", "x.pdf")
    assert [(p["pin"], p["name"]) for p in pins] == [("1", "IN+"), ("2", "GND"), ("3", "OUTH")]


@needs_pdfs
@pytest.mark.skipif(not ESP.exists(), reason="ESP32 example board not present")
def test_defaults_are_written_and_replaceable(tmp_path):
    doc = extract_datasheets([DS], board=ESP)
    d = {(x["part"], x["parameter"]): x for x in doc["defaults"]}
    assert ("TX4138", "f_sw") in d and d[("TX4138", "f_sw")]["kind"] == "no_datasheet"
    assert ("LMR16006", "t_rise") in d and d[("LMR16006", "t_rise")]["kind"] == "missing_in_datasheet"
    assert ("LM5107", "f_sw") in d and d[("LM5107", "f_sw")]["part_class"] == "gate_driver"
    assert ("LM5107", "t_rise") not in d  # stated in the datasheet
    write_outputs(doc, tmp_path)
    text = (tmp_path / "datasheet_overrides.yaml").read_text()
    assert "status: default" in text and read_overrides(tmp_path / "datasheet_overrides.yaml") == []
    # the user replaces two defaults
    edited = text.replace("{part: TX4138, ref: U5, parameter: f_sw, value: 500000.0, unit: Hz, status: default}",
                          "{part: TX4138, ref: U5, parameter: f_sw, value: 1.2e6, unit: Hz, status: overridden}")
    edited = edited.replace("{file: lmr16006.pdf, part: LMR16006, parameter: t_rise, value: 1e-08, unit: s, status: default}",
                            "{file: lmr16006.pdf, part: LMR16006, parameter: t_rise, value: \"6 ns\", unit: s, status: overridden}")
    assert edited != text
    (tmp_path / "edited.yaml").write_text(edited)
    doc2 = extract_datasheets([DS], board=ESP, overrides=tmp_path / "edited.yaml")
    d2 = {(x["part"], x["parameter"]) for x in doc2["defaults"]}
    assert ("TX4138", "f_sw") not in d2 and ("LMR16006", "t_rise") not in d2 and ("TX4138", "t_rise") in d2
    user = {(v["part"], v["parameter"]): v for v in doc2["values"] if v["method"] == "user"}
    assert user[("TX4138", "f_sw")]["value"] == pytest.approx(1.2e6) and user[("TX4138", "f_sw")]["file"] is None
    assert user[("LMR16006", "t_rise")]["value"] == pytest.approx(6e-9)
    assert not any(a.get("part") == "TX4138" and a.get("parameter") == "f_sw" for a in doc2["assumptions"])


# ---------------------------------------------------------------------------------------------------------
# regressions from the independent review
# ---------------------------------------------------------------------------------------------------------
def test_llm_number_check_respects_units():
    from pcb_em_sim.datasheets.llm import _number_in_text
    assert _number_in_text(700, "kHz", "fSW Switching frequency LMR16006X 595 700 805 kHz")
    assert not _number_in_text(700, "MHz", "fSW Switching frequency LMR16006X 595 700 805 kHz")
    assert not _number_in_text(4.5, "MHz", "VIN Input voltage 4.5 V")
    assert _number_in_text(0.7, "MHz", "fixed at 0.7 MHz (X version)")
    assert not _number_in_text(200, "mA", "peak current 1,200 mA")
    assert _number_in_text(1200, "mA", "peak current 1,200 mA")


def test_dash_minus_and_thousands():
    assert parse_number("1,200") == 1200 and parse_number("0,5") == 0.5
    cs = block_candidates(SimpleNamespace(number=1), _block("• Input voltage range —0.3 V to 6 V"), None, None, set())
    assert {c.parameter: c.value for c in cs} == {"v_in_min": -0.3, "v_in_max": 6.0}
    cs = block_candidates(SimpleNamespace(number=1), _block("• Output current up to 1,200 mA"), None, None, set())
    assert [c.value for c in cs] == [pytest.approx(1.2)]


def test_override_unit_checks(tmp_path):
    p = tmp_path / "o.yaml"
    p.write_text("overrides:\n  - {file: a.pdf, parameter: f_sw, value: \"5 V\", status: overridden}\n")
    with pytest.raises(InputFileError, match="is in V, but this parameter is in Hz"):
        read_overrides(p)
    p.write_text("overrides:\n  - {file: a.pdf, parameter: v_fb, value: 0.8, unit: Hz, status: overridden}\n")
    with pytest.raises(InputFileError, match="v_fb is in V"):
        read_overrides(p)
    p.write_text("overrides:\n  - {file: a.pdf, parameter: v_in_min, value: \"–0.3 V\", status: overridden}\n")
    assert read_overrides(p)[0]["value"] == pytest.approx(-0.3) and read_overrides(p)[0]["unit"] == "V"


def test_overrides_mixed_file_and_part_only_entries_and_odd_text(tmp_path):
    vals = [_sel(status="overridden") | {"original_value": 1.0, "text": "bad \x0c text \x01 with \"quotes\"\nand lines"},
            {**_sel(status="overridden"), "file": None, "part": "TX4138", "parameter": "f_sw", "method": "user",
             "page": None, "notes": ["note \x02 with control"]}]
    p = tmp_path / "o.yaml"
    write_overrides(p, vals, 0.8)
    got = read_overrides(p)  # parses (no control characters leak into the YAML)
    assert {(o["file"], o["part"]) for o in got} == {("lmr16006.pdf", "LMR16006X"), (None, "TX4138")}


def test_no_board_variant_selection_with_generic_tagged_value():
    info = PartInfo(family=["LMR16006"], names={"LMR16006", "LMR16006X", "LMR16006Y"}, device_names={"LMR16006"},
                    primary="LMR16006", generic="LMR16006")
    mk = lambda k, v, tags: Candidate("f_sw", v, "Hz", 5, (0, 0, 1, 1), "fSW", "table", 0.9, tags=tags, key=k)
    cands = [mk(0, 700e3, ("LMR16006",)), mk(1, 700e3, ("LMR16006X",)), mk(2, 2.1e6, ("LMR16006Y",))]
    vals = select(SimpleNamespace(info=info, candidates=cands, name="lmr16006.pdf"))
    sel = {v["part"]: v["value"] for v in vals if v["role"] == "selected"}
    assert sel.get("LMR16006X") == pytest.approx(700e3) and sel.get("LMR16006Y") == pytest.approx(2.1e6)


@needs_pdfs
@pytest.mark.skipif(not ESP.exists(), reason="ESP32 example board not present")
def test_board_pins_map_datasheet_pins_to_nets():
    doc = extract_datasheets([DS / "tps62a02a.pdf"], board=ESP)
    pins = {p["name"]: p for p in doc["board_pins"] if p["ref"] == "U7"}
    assert pins["SW"]["pin"] == "2" and pins["SW"]["net"] == "Net-(U7-SW)"  # SOT563 column, not SOT23
    assert pins["GND"]["net"] == "GND" and pins["SW"]["package_column"] == "SOT563-6"
    assert not any(p["check"] for p in pins.values())
