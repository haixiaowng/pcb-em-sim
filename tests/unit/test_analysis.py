"""Unit tests for the analyse orchestration (J7): thresholds, recognition, findings, run folder, cancellation."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
MPPT = ROOT / "examples" / "boards" / "mppt-2420-hc" / "mppt-2420-hc.kicad_pcb"
ESP = ROOT / "examples" / "boards" / "esp32-poe-m1" / "ESP32-PoE_Rev_M1.kicad_pcb"
DS = ROOT / "examples" / "datasheets"


# ---- thresholds ----------------------------------------------------------------------------------
def test_thresholds_default_and_override(tmp_path):
    from pcb_em_sim.config import load_thresholds
    from pcb_em_sim.errors import InputFileError
    th, de, notes = load_thresholds()
    assert len(th) >= 5 and all({"value", "unit", "description"} <= set(v) for v in th.values())
    assert de["power_stage_current_a"] > 0 and not notes
    f = tmp_path / "t.yaml"
    f.write_text("thresholds:\n  loop_L_max: 3.0e-9\n  E_peak_max_outer: {value: 2.0e6}\ndefaults:\n"
                 "  power_stage_current_a: 20\n")
    th2, de2, notes2 = load_thresholds(f)
    assert th2["loop_L_max"]["value"] == 3e-9 and th2["loop_L_max"]["source"] == "user"
    assert th2["E_peak_max_outer"]["value"] == 2e6 and de2["power_stage_current_a"] == 20 and len(notes2) == 3
    f.write_text("thresholds:\n  loop_l_max: 3\n")
    with pytest.raises(InputFileError, match="unknown threshold 'loop_l_max'"):
        load_thresholds(f)
    f.write_text("thresholds: [1, 2\n")
    with pytest.raises(InputFileError, match="line"):
        load_thresholds(f)


def test_parse_ohms():
    from pcb_em_sim.analysis.recognize import parse_ohms
    assert parse_ohms("2m") == pytest.approx(2e-3)
    assert parse_ohms("0R002") == pytest.approx(0.002)
    assert parse_ohms("10k") == pytest.approx(1e4)
    assert parse_ohms("4k7") == pytest.approx(4700)
    assert parse_ohms("100nF") is None or parse_ohms("100nF") > 1     # not a shunt


# ---- recognition on the primary board ------------------------------------------------------------
@pytest.fixture(scope="module")
def mppt_rec():
    from pcb_em_sim.analysis.recognize import recognize
    from pcb_em_sim.board import load_board
    from pcb_em_sim.config import load_thresholds
    from pcb_em_sim.datasheets.api import extract_datasheets
    b = load_board(MPPT)
    ds = extract_datasheets([DS], board=b)
    _, de, _ = load_thresholds()
    return b, recognize(b, ds, de, profile="full")


def test_recognize_half_bridge_and_loops(mppt_rec):
    b, rec = mppt_rec
    st = next(s for s in rec.stages if s.kind == "half_bridge")
    assert st.switches == ["Q1", "Q2"] and st.sw_net == "/DC/DC/SW_NODE" and st.rail_net == "/DCDC_HV+"
    assert st.controller == "U1" and st.part == "LM5107" and st.inductor == "L1"
    assert st.t_rise_s == pytest.approx(15e-9)            # LM5107 datasheet
    com = next(lp for lp in st.loops if lp.kind == "commutation")
    assert com.port[0] in ("C3", "C4") and [s[0] for s in com.shorts] == ["Q1", "Q2"]
    gates = [lp for lp in st.loops if lp.kind == "gate_drive"]
    assert {lp.port[1] for lp in gates} == {"7", "5"}       # HO and LO pins of U1
    buck = next(s for s in rec.stages if s.controller == "U4")
    assert buck.f_sw_hz == pytest.approx(700e3) and buck.current_a == pytest.approx(0.6)
    # every pad of a loop lies inside its bbox (export-reference --region relies on it)
    for lp in rec.loops:
        for ref, *pads in [lp.port] + lp.shorts:
            for n in pads:
                x, y = b.pad(ref, n).at
                assert lp.bbox_m[0] < x < lp.bbox_m[2] and lp.bbox_m[1] < y < lp.bbox_m[3]


def test_recognize_voltages_paths_gaps(mppt_rec):
    b, rec = mppt_rec
    n = rec.nets
    assert n["GND"].kind == "ground" and n["/DCDC_HV+"].voltage_v == 100.0 and n["+3V3"].voltage_v == 3.3
    assert n["+12V"].voltage_v == 12.0 and n["/DC/DC/SW_NODE"].voltage_v == 100.0
    assert n["VBUS"].voltage_v == 30.0 and "XF1" in n["VBUS"].voltage_reason
    assert n["/DCDC_HV-"].voltage_v == 0.0
    hv = next(p for p in rec.ir_paths if p.net == "/DCDC_HV+")
    assert hv.source == ("J1", "1") and hv.sink == ("Q1", "2")
    chain = [p.net for p in rec.ir_paths if p.role == "output"]
    assert chain[:2] == ["/DC/DC/SHUNT_DCDC_P", "VBUS"] and "/BAT+" in chain
    assert rec.gaps and rec.gaps[0].net_a in ("/DCDC_HV+", "/DC/DC/SW_NODE")
    assert all(g.gap_m <= 1e-3 for g in rec.gaps)
    cats = {a["category"] for a in rec.assumptions}
    assert {"datasheet", "geometry"} <= cats


# ---- findings ------------------------------------------------------------------------------------
def test_severity_and_ranking():
    from types import SimpleNamespace

    from pcb_em_sim.analysis.findings import build_findings, parse_region, severity
    from pcb_em_sim.errors import PcbEmError
    assert severity(2.5) == "high" and severity(1.2) == "medium" and severity(0.85) == "low" and severity(0.5) is None
    th = {"name": "x", "value": 1.0, "unit": "1"}
    L = {"x_m": 0.01, "y_m": 0.02, "layer": "Top", "bbox_m": [0, 0, 0.02, 0.03]}
    cands = [{"physics": "impedance", "ratio": 1.5, "result_id": "a", "value": 1, "unit": "1", "threshold": th,
              "title": "imp", "nets": [], "location": L},
             {"physics": "clearance", "ratio": 1.5, "result_id": "b", "value": 1, "unit": "1", "threshold": th,
              "title": "clr", "nets": [], "location": L},
             {"physics": "dc", "ratio": 3.0, "result_id": "c", "value": 1, "unit": "1", "threshold": th,
              "title": "dc", "nets": [], "location": L},
             {"physics": "acr", "ratio": 0.3, "result_id": "d", "value": 1, "unit": "1", "threshold": th,
              "title": "no", "nets": [], "location": L}]
    fs = build_findings(SimpleNamespace(candidates=cands))
    assert [f["title"] for f in fs] == ["dc", "clr", "imp"] and [f["rank"] for f in fs] == [1, 2, 3]
    assert fs[0]["severity"] == "high" and fs[1]["refine_region_mm"] == "0.000,0.000,20.000,30.000"
    assert parse_region("1,2,3,4", fs)[0] == pytest.approx([1e-3, 2e-3, 3e-3, 4e-3])
    assert parse_region(f"finding:{fs[1]['id']}", fs)[1] is fs[1]
    with pytest.raises(PcbEmError):
        parse_region("3,2,1,4", fs)
    with pytest.raises(PcbEmError, match="no finding"):
        parse_region("finding:nope", fs)


# ---- run folder ----------------------------------------------------------------------------------
def test_runfolder_steps(tmp_path):
    from pcb_em_sim.analysis.runfolder import RunFolder
    os.environ["PCBEM_QUIET"] = "1"
    r = RunFolder(tmp_path / "run", board={"path": "x"}, datasheets=[], settings={}, machine={}, tool_version="t")
    r.add_pending(["a", "b", "c"])
    with r.step("a") as st:
        st["message"] = "ok"
    with pytest.raises(ValueError):
        with r.step("b"):
            raise ValueError("boom")
    r.finish("failed", "boom")
    m = json.loads((tmp_path / "run" / "manifest.json").read_text())
    assert m["schema"] == "pcbem.run/1" and m["status"] == "failed" and m["error"] == "boom"
    assert [(s["name"], s["status"]) for s in m["steps"]] == [("a", "done"), ("b", "failed"), ("c", "not run")]
    assert "ValueError: boom" in m["steps"][1]["message"] and all(isinstance(s["elapsed_s"], float) for s in m["steps"])
    assert "step b: FAILED" in (tmp_path / "run" / "log.txt").read_text()
    assert not (tmp_path / "run" / "results.json").exists()


def test_bad_input_fails_cleanly(tmp_path):
    bad = tmp_path / "bad.kicad_pcb"
    bad.write_text("(kicad_pcb (version 20221018)\n (general (thickness 1.6)\n")
    r = subprocess.run([sys.executable, "-m", "pcb_em_sim", "analyse", str(bad), "--profile", "smoke", "--out",
                        str(tmp_path / "run")], capture_output=True, text=True, timeout=120)
    assert r.returncode != 0 and "bad.kicad_pcb" in r.stderr
    m = json.loads((tmp_path / "run" / "manifest.json").read_text())
    assert m["status"] == "failed" and "bad.kicad_pcb" in m["error"]
    assert m["steps"][0]["name"] == "import" and m["steps"][0]["status"] == "failed"
    assert not (tmp_path / "run" / "results.json").exists()


def test_sigterm_cancels(tmp_path):
    run = tmp_path / "run"
    p = subprocess.Popen([sys.executable, "-m", "pcb_em_sim", "analyse", str(MPPT), "--datasheets", str(DS),
                          "--profile", "smoke", "--out", str(run)], stdout=subprocess.DEVNULL,
                         stderr=subprocess.PIPE, text=True)
    t0 = time.time()
    while time.time() - t0 < 60:
        if (run / "manifest.json").exists():
            m = json.loads((run / "manifest.json").read_text())
            if any(s["name"] in ("dc", "loops") and s["status"] == "running" for s in m["steps"]):
                break
        time.sleep(0.2)
    p.send_signal(signal.SIGTERM)
    rc = p.wait(timeout=60)
    m = json.loads((run / "manifest.json").read_text())
    assert rc == 3 and m["status"] == "cancelled" and "SIGTERM" in (m["error"] or "")
    assert any(s["status"] == "cancelled" for s in m["steps"])
    assert not (run / "results.json").exists() and not (run / "report.html").exists()


def test_analyse_impedance_only(tmp_path):
    """A narrow run end to end: impedance only, no worker pool."""
    from pcb_em_sim.analysis.orchestrator import analyse
    os.environ["PCBEM_QUIET"] = "1"
    code, run = analyse(ESP, datasheets=DS, profile="smoke", analyses="impedance", out=tmp_path / "r", workers=0)
    assert code == 0
    res = json.loads((run / "results.json").read_text())
    assert res["schema"] == "pcbem.results/1" and res["run_id"] == "r"
    z = [r for r in res["results"] if r["quantity"] == "Z0"]
    assert any(r["tier"] == 1 for r in z) and any(r["tier"] == 0 for r in z)
    for r in res["results"]:
        assert {"tier", "method", "solver", "solver_version", "boundary_conditions"} <= set(r["provenance"])
    assert res["tables"]["impedance"] and len(res["thresholds"]) >= 5
    page = (run / "report.html").read_text()
    assert ">running<" not in page and ">done<" in page        # rendered as finished, not mid-step
    assert (run / "report.html").exists() and (run / "board.json").exists() and (run / "geometry.json").exists()
    m = json.loads((run / "manifest.json").read_text())
    assert m["status"] == "done" and {s["name"] for s in m["steps"]} >= {"import", "impedance", "report"}


def test_clearance_e_maps(tmp_path):
    """|E| field maps for the clearance regions: a cross-section map per 2D clearance solve (field, potential,
    geometry) and a per-layer board map of the gaps, listed in field_maps and drawn in the report."""
    from pcb_em_sim.analysis.orchestrator import analyse
    from pcb_em_sim.analysis.results import read_map
    os.environ["PCBEM_QUIET"] = "1"
    code, run = analyse(MPPT, datasheets=DS, profile="smoke", analyses="clearance", out=tmp_path / "c", workers=0)
    assert code == 0
    res = json.loads((run / "results.json").read_text())
    em = [m for m in res["field_maps"] if m["quantity"] == "E"]
    xs = [m for m in em if m.get("frame") == "cross_section"]
    board = [m for m in em if m.get("frame") != "cross_section"]
    assert xs and board
    peaks = {r["id"]: r["value"] for r in res["results"] if r["quantity"] == "E_peak"}
    for m in em:
        assert m["unit"] == "V/m" and 0 <= m["min"] <= m["max"] and m["provenance"]["result_ids"]
        d = read_map(run / m["file"])
        assert d["array"].shape == (d["ny"], d["nx"]) and abs(float(np.nanmax(d["array"])) - m["max"]) <= 1e-4 * m["max"]
    for m in xs:
        d = read_map(run / m["file"])
        assert len(d["conductors"]) == 2 and len(d["potential_v"]) == d["ny"]
        # the element-mean map stays below the flux-recovered edge peak, within a factor 2
        assert 0.5 * peaks[m["result_id"]] <= m["max"] <= 1.05 * peaks[m["result_id"]]
        assert any(np.isnan(d["array"]).ravel())                      # copper cells are blank
    top = max(board, key=lambda m: m["max"])
    d = read_map(run / top["file"])
    assert d["gaps"] and abs(top["max"] - max(g["E_v_per_m"] for g in d["gaps"])) <= 1e-4 * top["max"]
    assert any(g["tier"] == 1 for g in d["gaps"]) and np.isnan(d["array"]).mean() > 0.9   # gaps only
    page = (run / "report.html").read_text()
    assert 'id="xs-maps"' in page and f'id="map-{xs[0]["id"]}"' in page and f'id="map-{top["id"]}"' in page


def test_extra_capacitor_resim(mppt_rec):
    """The extra 100 nF across the switches: placed where the input rail and ground copper meet next to Q1/Q2,
    clear of other pads, re-simulated with the PEEC; the after value replaces the weaker move."""
    from types import SimpleNamespace
    from pcb_em_sim.analysis import physics as PH
    from pcb_em_sim.analysis.results import Results
    board, rec = mppt_rec
    lp = next(l for l in rec.loops if l.kind == "commutation" and "Q1" in l.name)
    logs = []
    ctx = SimpleNamespace(board=board, rec=rec, P=PH.PROFILES["smoke"], results=Results(), tables={},
                          run=SimpleNamespace(log=logs.append))
    cand = {"value": 2.68e-9, "location": None, "suggestion": {"text": "T", "after": None}}
    assert PH.resim_loop_extra_cap(ctx, lp, cand)
    s = cand["suggestion"]
    assert s["action"] == "add_capacitor" and 1e-9 < s["after"]["value"] < 2.68e-9
    assert "upper bound" in s["text"] and s["modification"]["nets"] == ["/DCDC_HV+", "GND"]
    r = ctx.results.get(s["after"]["result_id"])
    assert r["scenario"] == "after" and r["provenance"]["modified_geometry"]["added_component"] == "C_extra"


def test_dc_parallel_path_reported(tmp_path):
    """A DC neck whose local fixes do not help gets the parallel path re-simulated and named, not a generic text."""
    from pcb_em_sim.analysis.orchestrator import analyse
    os.environ["PCBEM_QUIET"] = "1"
    code, run = analyse(MPPT, datasheets=DS, profile="smoke", analyses="dc", out=tmp_path / "d", workers=0)
    assert code == 0
    res = json.loads((run / "results.json").read_text())
    f = next(f for f in res["findings"] if "/DCDC_HV+" in f["nets"] and f["unit"] == "A/m^2")
    s = f["suggestion"]
    alts = s.get("rejected_alternatives") or []
    assert any(a["action"] == "parallel_path" for a in alts) or s["action"] == "parallel_path"
    pp = next(a for a in alts + [s] if a["action"] == "parallel_path")
    m = pp["modification"]["parallel_path"]
    assert len(m["vias"]) == 4 and m["layer"] != m["from_layer"] and m["area_m2"] > 1e-6
    assert any(r["id"] == pp["after"]["result_id"] and r["scenario"] == "after" for r in res["results"])
    assert "parallel path" in s["text"]


# ---- review round: topology voltages, stage current, interfaces, finding texts -------------------
def test_gate_drive_voltages_and_stage_current(mppt_rec):
    from pcb_em_sim.analysis.recognize import gap_voltage
    b, rec = mppt_rec
    st = next(s for s in rec.stages if s.kind == "half_bridge")
    assert st.current_a == pytest.approx(20.0) and "F1" in st.current_source           # 25 A fuse / 1.25
    assert next(s for s in rec.stages if s.controller == "U4").current_a == pytest.approx(0.6)   # datasheet
    hs = rec.nets["/DC/DC/HS_DRV"]
    assert hs.ref_net == "/DC/DC/SW_NODE" and hs.v_rel == pytest.approx(14.0)              # LM5107 VDD max
    assert "Net-(D14-Pad2)" in st.drive_nets["high"] and "/DC/DC/LS_DRV" in st.drive_nets["low"]
    n = rec.nets
    assert gap_voltage(n, "/DC/DC/SW_NODE", "/DC/DC/HS_DRV")[0] == pytest.approx(14.0)
    assert gap_voltage(n, "/DC/DC/HS_DRV", "GND")[0] == pytest.approx(114.0)
    assert gap_voltage(n, "/DC/DC/SW_NODE", "/DCDC_HV+")[0] == pytest.approx(100.0)    # low side on
    assert gap_voltage(n, "/DC/DC/HS_DRV", "Net-(D14-Pad2)")[0] == pytest.approx(0.0)
    assert not any({g.net_a, g.net_b} == {"/DC/DC/SW_NODE", "/DC/DC/HS_DRV"} for g in rec.gaps)


def test_interfaces_and_pairs():
    from pcb_em_sim.analysis.recognize import diff_pairs, interface_of
    assert interface_of("/CAN_H")["target_ohm"] == 120 and interface_of("/CAN/CAN_TX") is None
    assert interface_of("/GPIO19\\EMAC_TXD0(RMII)")["interface"] == "RMII"
    assert interface_of("/GPIO18\\MDIO(RMII)") is None and interface_of("/GPIO32") is None
    assert interface_of("/D+")["target_ohm"] == 90 and interface_of("/TD-")["interface"] == "Ethernet MDI"
    pairs = diff_pairs(["/TD+", "/TD-", "/RD+", "/RD-", "/D+", "/D-", "/CAN_H", "/CAN_L", "/GPIO2"])
    assert {(a, b) for a, b, _ in pairs} == {("/TD+", "/TD-"), ("/RD+", "/RD-"), ("/D+", "/D-"),
                                             ("/CAN_H", "/CAN_L")}


def test_finding_caps_and_texts():
    from types import SimpleNamespace

    from pcb_em_sim.analysis.findings import build_findings
    th = {"name": "x", "value": 1.0, "unit": "1"}
    L = {"x_m": 0.0, "y_m": 0.0, "layer": "Top"}
    base = {"value": 1.0, "unit": "1", "threshold": th, "nets": [], "location": L}
    cands = [dict(base, physics="impedance", ratio=5.0, result_id="z", title="z", severity_cap="info",
                  suggestion={"text": "no change", "action": "none", "after": None}),
             dict(base, physics="acr", ratio=0.85, result_id="a", title="a", value=1.27),
             dict(base, physics="loops", ratio=0.5, result_id="l", title="l", min_severity="info",
                  suggestion={"text": "moved", "action": "move_component", "after": {"value": 0.9}}),
             dict(base, physics="loops", ratio=0.5, result_id="m", title="m", min_severity="info",
                  suggestion={"text": "x", "action": "shrink_loop", "after": None})]
    fs = {f["result_id"]: f for f in build_findings(SimpleNamespace(candidates=cands))}
    assert fs["z"]["severity"] == "info" and fs["l"]["severity"] == "info" and "m" not in fs
    assert "exceeds" not in fs["a"]["suggestion"]["text"] and "acceptable" in fs["a"]["suggestion"]["text"]
    assert fs["l"]["suggestion"]["text"].startswith("Below the threshold")
