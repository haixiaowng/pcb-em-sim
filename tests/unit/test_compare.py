"""Unit tests of the run comparison (pcb_em_sim.analysis.compare, report.compare_html, the CLI and the UI API)
on small synthetic run folders (no solver run needed)."""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from pcb_em_sim.analysis.compare import compare_runs, delta_pct, diff_findings, resample, Run
from pcb_em_sim.cli import main
from pcb_em_sim.errors import PcbEmError


def _map(mid, layer, q, unit, f, x0=0.0, y0=0.0, d=1e-3, n=11, hole=None):
    vals = []
    for j in range(n):
        row = []
        for i in range(n):
            x, y = x0 + i * d, y0 + j * d
            row.append(None if hole and hole(i, j) else f(x, y))
        vals.append(row)
    flat = [v for r in vals for v in r if v is not None]
    return {"schema": "pcbem.map/1", "id": mid, "quantity": q, "unit": unit, "layer": layer, "x0": x0, "y0": y0,
            "dx": d, "dy": d, "nx": n, "ny": n, "height_m": None, "signed": False, "min": min(flat), "max": max(flat),
            "values": vals}


def _finding(fid, rid, value, sev, x, y, nets, layer="Top", rank=1, thr=50e6, action="widen_copper"):
    return {"id": fid, "rank": rank, "severity": sev, "physics": "dc", "title": f"J {value:.3g} on {nets[0]}",
            "nets": nets, "location": {"x_m": x, "y_m": y, "layer": layer, "bbox_m": [x - 1e-3, y - 1e-3, x + 1e-3, y + 1e-3]},
            "value": value, "unit": "A/m^2", "threshold": {"name": "current_density_max_outer", "value": thr, "unit": "A/m^2"},
            "result_id": rid, "suggestion": {"text": "widen", "action": action, "before": {}, "after": None}}


def _result(rid, q, v, unit, nets, x=0.005, y=0.005, layer="Top", scenario=None):
    r = {"id": rid, "quantity": q, "value": v, "unit": unit, "tier": 1, "nets": nets,
         "location": {"x_m": x, "y_m": y, "layer": layer}, "provenance": {"tier": 1, "method": "2.5D sheet FEM", "dofs": 100}}
    if scenario:
        r["scenario"] = scenario
    return r


def _run(root: Path, name: str, scale: float, findings, results, cu_t=35e-6, extra_map=True, maps_shift=0.0):
    p = root / name
    (p / "maps").mkdir(parents=True)
    maps = []
    for layer in ("Top", "Bottom"):
        m = _map(f"dc_V_drop_{layer}", layer, "V_drop", "V", lambda x, y: scale * (1e-3 + x), x0=maps_shift, y0=maps_shift,
                 hole=lambda i, j: i == 0 and j == 0)
        (p / "maps" / f"{m['id']}.json").write_text(json.dumps(m))
        maps.append({k: m[k] for k in ("id", "layer", "quantity", "unit", "min", "max", "height_m")} | {"file": f"maps/{m['id']}.json"})
    if extra_map:
        maps.append({"id": "E_xs_a__b_Top", "layer": "Top", "quantity": "E", "unit": "V/m", "file": "maps/x.json",
                     "frame": "cross_section"})
    res = {"schema": "pcbem.results/1", "run_id": name, "board": {"name": "toy", "layers": ["Top", "Bottom"]},
           "thresholds": {"current_density_max_outer": {"value": 50e6, "unit": "A/m^2"}}, "defaults": {"x": 1},
           "results": results, "findings": findings, "field_maps": maps, "tables": {}}
    (p / "results.json").write_text(json.dumps(res))
    man = {"schema": "pcbem.run/1", "run_id": name, "status": "done", "created": "2026-12-08T10:00:00",
           "board": {"name": "toy", "sha256": "abc", "path": "/x/toy.kicad_pcb"},
           "settings": {"profile": "smoke", "analyses": ["dc"], "stackup": None if cu_t == 35e-6 else "s.yaml"}}
    (p / "manifest.json").write_text(json.dumps(man))
    stack = [{"name": "Top", "type": "copper", "thickness_m": cu_t, "source": "default"},
             {"name": "dielectric 1", "type": "dielectric", "thickness_m": 1.5e-3, "er": 4.4},
             {"name": "Bottom", "type": "copper", "thickness_m": cu_t, "source": "default"}]
    (p / "board.json").write_text(json.dumps({"stackup": stack}))
    return p


@pytest.fixture
def pair(tmp_path):
    fa = [_finding("dc:J_max:N1", "J_max:N1", 90e6, "high", 0.010, 0.010, ["N1"], rank=1),
          _finding("dc:J_max:N2", "J_max:N2", 60e6, "medium", 0.020, 0.020, ["N2"], rank=2),
          _finding("dc:J_max:N3", "J_max:N3", 55e6, "medium", 0.030, 0.030, ["N3"], rank=3)]
    ra = [_result("ir_drop:N1", "ir_drop", 0.020, "V", ["N1"]), _result("J_max:N1", "J_max", 90e6, "A/m^2", ["N1"]),
          _result("J_max:N2", "J_max", 60e6, "A/m^2", ["N2"]), _result("J_max:N3", "J_max", 55e6, "A/m^2", ["N3"]),
          _result("ir_drop:N1:after_x", "ir_drop", 0.019, "V", ["N1"], scenario="after")]
    # B: N1 lower (same id); N2 renamed id but same nets and nearby -> matched by nets + location; N3 gone (below
    # threshold, result still there); N4 new
    fb = [_finding("dc:J_max:N1", "J_max:N1", 45e6, "medium", 0.010, 0.010, ["N1"], rank=1),
          _finding("dc:J_max:N2_other", "J_max:N2b", 60.3e6, "medium", 0.0203, 0.020, ["N2"], rank=2),
          _finding("dc:J_max:N4", "J_max:N4", 52e6, "low", 0.040, 0.040, ["N4"], rank=3)]
    rb = [_result("ir_drop:N1", "ir_drop", 0.011, "V", ["N1"]), _result("J_max:N1", "J_max", 45e6, "A/m^2", ["N1"]),
          _result("J_max:N2b", "J_max", 60.3e6, "A/m^2", ["N2"]), _result("J_max:N3", "J_max", 30e6, "A/m^2", ["N3"]),
          _result("J_max:N4", "J_max", 52e6, "A/m^2", ["N4"]),
          _result("ir_drop:N1:after_x", "ir_drop", 0.010, "V", ["N1"], scenario="after")]
    a = _run(tmp_path, "a", 1.0, fa, ra)
    b = _run(tmp_path, "b", 0.5, fb, rb, cu_t=70e-6)
    return a, b, tmp_path


def test_delta_pct():
    assert delta_pct(2.0, 1.0) == pytest.approx(-50.0)
    assert delta_pct(-2.0, -1.0) == pytest.approx(50.0)
    assert delta_pct(0.0, 0.0) == 0.0
    assert delta_pct(0.0, 1.0) is None and delta_pct(None, 1.0) is None


def test_findings_diff_classes(pair):
    a, b, _ = pair
    fd = diff_findings(Run(a), Run(b))
    assert {k: len(v) for k, v in fd.items()} == {"added": 1, "removed": 1, "changed": 1, "unchanged": 1}
    ch = fd["changed"][0]
    assert ch["a"]["id"] == "dc:J_max:N1" and ch["delta_pct"] == pytest.approx(-50.0)
    assert "severity" in ch["changes"] and ch["severity_change"] == "high -> medium" and ch["better"] is True
    un = fd["unchanged"][0]               # different id, matched by nets + location (0.3 mm), +0.5 % < 1 %
    assert un["a"]["id"] == "dc:J_max:N2" and un["b"]["id"] == "dc:J_max:N2_other"
    assert "nets" in un["match"]["by"] and "location" in un["match"]["by"]
    rm = fd["removed"][0]
    assert rm["a"]["id"] == "dc:J_max:N3" and rm["b_result"]["value"] == 30e6
    assert "no longer above the threshold" in rm["note"]
    ad = fd["added"][0]
    assert ad["b"]["id"] == "dc:J_max:N4" and ad["a_result"] is None


def test_compare_runs_json_maps_html(pair):
    a, b, tmp = pair
    out = tmp / "cmp"
    doc = compare_runs(a, b, out)
    assert doc["schema"] == "pcbem.compare/1"
    on_disk = json.loads((out / "compare.json").read_text())
    assert on_disk["findings_diff"].keys() == {"added", "removed", "changed", "unchanged"}
    rd = {r["id_a"]: r for r in doc["result_diffs"]}
    assert rd["ir_drop:N1"]["a"] == 0.020 and rd["ir_drop:N1"]["b"] == 0.011
    assert rd["ir_drop:N1"]["delta_pct"] == pytest.approx(-45.0)
    assert rd["J_max:N2"]["id_b"] == "J_max:N2b"                       # matched by quantity + nets
    assert rd["ir_drop:N1:after_x"]["scenario"] == "after"
    assert doc["result_diffs"][0]["quantity"] == "ir_drop"            # IR drop first, scenarios last
    assert doc["result_diffs"][-1]["scenario"] == "after"
    assert [r["id"] for r in doc["results_only_b"]] == ["J_max:N4"]
    # maps: two layers, cross-section map skipped with a reason
    assert {m["layer"] for m in doc["map_diffs"]} == {"Top", "Bottom"}
    assert any("cross-section" in s["reason"] for s in doc["maps_not_compared"])
    m = doc["map_diffs"][0]
    d = json.loads((out / m["file"]).read_text())
    r = json.loads((out / m["rel_file"]).read_text())
    assert d["signed"] and d["kind"] == "difference" and d["values"][0][0] is None
    va = np.array([[v for v in row] for row in d["values"][1:]], float)
    xs = 1e-3 * np.arange(11)
    assert np.allclose(va, -0.5 * (1e-3 + xs)[None, :], rtol=1e-5)      # B - A = -A/2
    rel = np.array([[np.nan if v is None else v for v in row] for row in r["values"]], float)
    assert np.allclose(rel[np.isfinite(rel)], -50.0)
    assert m["l2_rel"] == pytest.approx(0.5, rel=1e-5) and m["peak_delta_pct"] == pytest.approx(-50.0)
    assert m["max_decrease"]["x_m"] == pytest.approx(0.010) and m["max_increase"] is None
    # inputs: copper thickness differs on both copper layers, dielectric matched by position
    fields = {x["field"] for x in doc["input_diffs"]}
    assert {"Top.thickness_m", "Bottom.thickness_m", "stackup"} <= fields
    assert not any("dielectric" in f for f in fields)
    html = (out / "compare.html").read_text()
    assert "Findings diff" in html and "data:image/png;base64," in html and "http://" not in html.split("<body>")[1][:200]
    assert "resolved" in html and "IR drop" in html


def test_resample_shifted_grid_bilinear_exact_for_linear_field():
    f = lambda x, y: 3.0 + 2.0 * x - 5.0 * y  # noqa: E731
    src = _map("s", "Top", "V_drop", "V", f, x0=0.0, y0=0.0, d=1e-3, n=11)
    dst = _map("d", "Top", "V_drop", "V", f, x0=0.25e-3, y0=0.4e-3, d=0.7e-3, n=11)
    v, resampled = resample(src, dst)
    assert resampled
    xs = 0.25e-3 + 0.7e-3 * np.arange(11)
    ys = 0.4e-3 + 0.7e-3 * np.arange(11)
    ok = np.isfinite(v)
    exact = f(xs[None, :], ys[:, None])
    assert ok.sum() > 90 and np.allclose(v[ok], exact[ok])
    same, rs = resample(src, src)
    assert not rs and np.allclose(same, np.array(src["values"], float))


def test_resample_drops_no_data_corners():
    src = _map("s", "Top", "J", "A/m^2", lambda x, y: 1.0, n=5, hole=lambda i, j: i >= 3)
    dst = dict(src, x0=0.5e-3)
    v, _ = resample(src, dst)
    assert np.allclose(v[:, :2], 1.0) and np.isfinite(v[:, 2]).all()   # cell 2.5 -> half weight on valid cell 2
    assert np.isnan(v[:, 3:]).all()


def test_cli_compare_and_errors(pair, capsys):
    a, b, tmp = pair
    assert main(["compare", str(a), str(b), "--out", str(tmp / "c2"), "--no-html"]) == 0
    out = capsys.readouterr().out
    assert "Findings: 1 resolved, 1 new, 1 changed, 1 unchanged" in out and "ir_drop" in out
    assert (tmp / "c2" / "compare.json").exists() and not (tmp / "c2" / "compare.html").exists()
    (b / "results.json").unlink()
    assert main(["compare", str(a), str(b), "--out", str(tmp / "c3")]) == 1
    assert "only finished runs can be compared" in capsys.readouterr().err
    with pytest.raises(PcbEmError, match="one of the run folders"):
        compare_runs(a, a, a)


def test_ui_compare_api(pair):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from pcb_em_sim.ui.server import create_app
    a, b, tmp = pair
    c = TestClient(create_app(tmp))
    r = c.get("/api/compare", params={"a": "a", "b": "b"}).json()
    assert r["ok"] and r["compare"]["schema"] == "pcbem.compare/1"
    md = r["compare"]["map_diffs"][0]
    name = Path(md["file"]).stem
    mj = c.get(r["map_base"] + name).json()
    assert mj["kind"] == "difference" and mj["nx"] == 11
    assert c.get(r["map_base"] + "manifest").json().get("ok") is False   # only diff_*/rel_* map files
    assert c.get(r["map_base"] + "diff_nothere").json().get("ok") is False
    h = c.get(r["html_url"])
    assert h.status_code == 200 and "Run comparison" in h.text
    assert c.get("/api/compare", params={"a": "a", "b": "nope"}).json()["ok"] is False
    runs = c.get("/api/runs").json()["runs"]
    assert {x["run_id"] for x in runs} == {"a", "b"}         # the comparison folder is not listed as a run
    assert not math.isnan(md["l2_rel"])
    # the compare.html error page escapes the message (it may echo a run id)
    e = c.get("/api/compare/a/%3Cimg%20src%3Dx%3E/compare.html")
    assert e.status_code == 404 and "<img" not in e.text and "&lt;img" in e.text


def test_geometry_change_on_a_different_grid(tmp_path):
    """Board geometry really changed: B's maps live on another grid (other origin, pitch and size) with copper
    removed and added, a finding moved 3 mm under a new id, one finding is new. End to end through compare_runs."""
    f = lambda x, y: 2e-3 + 0.5 * x + 0.25 * y  # noqa: E731  linear field: bilinear resampling is exact
    fa = [_finding("dc:J_max:N1", "J_max:N1", 90e6, "high", 0.010, 0.010, ["N1"], rank=1)]
    ra = [_result("J_max:N1", "J_max", 90e6, "A/m^2", ["N1"], x=0.010, y=0.010),
          _result("ir_drop:N1", "ir_drop", 0.020, "V", ["N1"])]
    a = _run(tmp_path, "a", 1.0, fa, ra, extra_map=False)
    fb = [_finding("dc:J_max:N1_moved", "J_max:N1m", 70e6, "high", 0.013, 0.010, ["N1"], rank=1),
          _finding("dc:J_max:N5", "J_max:N5", 60e6, "medium", 0.004, 0.006, ["N5"], rank=2)]
    rb = [_result("J_max:N1m", "J_max", 70e6, "A/m^2", ["N1"], x=0.013, y=0.010),
          _result("J_max:N5", "J_max", 60e6, "A/m^2", ["N5"]), _result("ir_drop:N1", "ir_drop", 0.018, "V", ["N1"])]
    b = _run(tmp_path, "b", 1.0, fb, rb, extra_map=False)
    # replace B's maps: grid origin (-0.3, 0.2) mm, pitch 0.6 mm, 21 x 21, copper removed at x > 7 mm (it is in A)
    # and added at x < 0 (not in A)
    for layer in ("Top", "Bottom"):
        m = _map(f"dc_V_drop_{layer}", layer, "V_drop", "V", f, x0=-0.3e-3, y0=0.2e-3, d=0.6e-3, n=21,
                 hole=lambda i, j: -0.3e-3 + 0.6e-3 * i > 7.05e-3)
        (b / "maps" / f"dc_V_drop_{layer}.json").write_text(json.dumps(m))
    doc = compare_runs(a, b, tmp_path / "cmp_geo")
    fd = doc["findings_diff"]
    assert len(fd["changed"]) == 1 and len(fd["added"]) == 1 and not fd["removed"]
    ch = fd["changed"][0]
    assert ch["a"]["id"] == "dc:J_max:N1" and ch["b"]["id"] == "dc:J_max:N1_moved"
    assert ch["match"]["by"][:2] == ["nets", "location"] and "location" in ch["changes"]
    assert ch["distance_m"] == pytest.approx(3e-3) and ch["delta_pct"] == pytest.approx(-100 * 20 / 90)
    assert fd["added"][0]["b"]["id"] == "dc:J_max:N5" and fd["added"][0]["a_result"] is None
    rd = {r["id_a"]: r for r in doc["result_diffs"]}
    assert rd["J_max:N1"]["id_b"] == "J_max:N1m" and rd["J_max:N1"]["moved_m"] == pytest.approx(3e-3)
    assert any("different board files" in n or "copper geometry" in n for n in doc["notes"]) is False  # same sha here
    for m in doc["map_diffs"]:
        assert m["resampled"] is True
        assert m["n_only_a"] > 0                       # A has copper where B's was removed (x > 7 mm)
        d = json.loads((tmp_path / "cmp_geo" / m["file"]).read_text())
        assert (d["nx"], d["ny"], d["x0"], d["dx"]) == (11, 11, 0.0, 1e-3)   # on A's grid
        va = np.array([[np.nan if v is None else v for v in row] for row in d["values"]], float)
        xs = 1e-3 * np.arange(11)
        a_vals = (1e-3 + xs)[None, :] * np.ones((11, 1))                       # run A's field (scale 1)
        b_vals = f(xs[None, :], xs[:, None])
        ok = np.isfinite(va)
        exp = np.zeros_like(ok)
        exp[:, :8] = True
        exp[0, 0] = False                                                      # A's own no-data cell
        exp[:, 7] = ok[:, 7]                                                   # edge cell: half-weight rule
        assert (ok == exp).all()                                               # removed copper -> no difference
        inner = ok.copy()
        inner[0, :] = False           # row y = 0 lies within half a B cell outside its grid: clamped to the edge
        inner[:, 7] = False           # next to the removed copper only one side has data (renormalised weights)
        assert np.allclose(va[inner], (b_vals - a_vals)[inner], rtol=1e-5, atol=1e-9)
    html = (tmp_path / "cmp_geo" / "compare.html").read_text()
    assert "B resampled onto A" in html and "cells with data only in A" in html
