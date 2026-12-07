"""verify (J6): reference readers (CSV + COMSOL table/data exports), matching, map comparison, exit codes."""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from pcb_em_sim.cli import main
from pcb_em_sim.verification.refs_io import (RefFileError, load_refs, read_comsol_map, read_comsol_table,
                                             read_scalar_csv, to_si)
from pcb_em_sim.verification.verify import compare, run_verify

HEADER = "benchmark_id,quantity,unit,value,x,y,z,source,solver,solver_version,mesh_info"


def _field(x, y, z):
    """A smooth vector field (A/m) for the synthetic maps."""
    r = np.hypot(x - 0.002, y + 0.001) + 3e-3
    return np.stack([np.sin(400 * x) / r, np.cos(300 * y) / r, np.full_like(x, 5.0)], axis=-1)


@pytest.fixture()
def bench(tmp_path):
    """A small pcbem.benchmarks/1 document: V2 Z0 (PASS), V3 C11 (SELF-REF), V7a E_peak with location, V8b map."""
    n = 41
    xs = np.linspace(-0.01, 0.01, n)
    X, Y = np.meshgrid(xs, xs)
    Z = np.full_like(X, 0.005)
    F = _field(X, Y, Z)
    maps = tmp_path / "maps"
    maps.mkdir()
    lines = ["x,y,z,Hx,Hy,Hz"] + [",".join(repr(float(v)) for v in (x, y, z, *f))
                                    for x, y, z, f in zip(X.ravel(), Y.ravel(), Z.ravel(), F.reshape(-1, 3))]
    (maps / "V8b_H.csv").write_text("\n".join(lines) + "\n")
    rows = [
        {"benchmark": "V2", "quantity": "Z0", "tool_value": 50.0, "unit": "ohm", "tolerance_pct": 3.0,
         "status": "PASS", "provenance": {}},
        {"benchmark": "V3", "quantity": "C11", "tool_value": 1.0e-10, "unit": "F/m", "tolerance_pct": 3.0,
         "status": "SELF-REF", "provenance": {}},
        {"benchmark": "V5b", "quantity": "L_dc", "tool_value": 22.0e-9, "unit": "H", "tolerance_pct": 5.0,
         "status": "SELF-REF", "provenance": {}},
        {"benchmark": "V7a", "quantity": "E_peak", "tool_value": 4.0e5, "unit": "V/m", "tolerance_pct": 10.0,
         "status": "PASS", "tool_location_m": [0.001, 0.0, 0.0], "provenance": {"h_peak_m": 1e-5}},
        {"benchmark": "V8b", "quantity": "map_L2", "tool_value": 0.001, "unit": "1", "tolerance_pct": 10.0,
         "status": "PASS", "map_file": "maps/V8b_H.csv", "provenance": {}},
    ]
    doc = {"schema": "pcbem.benchmarks/1", "profile": "quick", "tool_version": "test", "rows": rows}
    p = tmp_path / "bench.json"
    p.write_text(json.dumps(doc))
    return p, (X, Y, Z, F)


def _write_csv_refs(d: Path, f: float, map_scale: float = 1.0, grid=None):
    d.mkdir(parents=True, exist_ok=True)
    (d / "V2.csv").write_text(f"{HEADER}\nV2,Z0,ohm,{50.0 * f!r},,,,test,s,1,m\n")
    (d / "V3.csv").write_text(f"{HEADER}\nV3,C11,pF/m,{100.0 * f!r},,,,test,s,1,m\n")      # pF/m -> F/m
    (d / "V5b.csv").write_text(f"{HEADER}\nV5b,L_dc,nH,{22.0 * f!r},,,,test,s,1,m\n")
    (d / "V7a.csv").write_text(f"{HEADER}\nV7a,E_peak,V/m,{4.0e5 * f!r},0.001,0.0,0.0,test,s,1,m\n")
    X, Y, Z, F = grid
    lines = ["x,y,z,Hx,Hy,Hz"] + [",".join(repr(float(v)) for v in (x, y, z, *(fv * map_scale)))
                                    for x, y, z, fv in zip(X.ravel(), Y.ravel(), Z.ravel(), F.reshape(-1, 3))]
    (d / "V8b_H.csv").write_text("\n".join(lines) + "\n")


def test_csv_pass_and_self_ref_becomes_pass(bench, tmp_path):
    p, grid = bench
    d = tmp_path / "good"
    _write_csv_refs(d, 1.01, 1.02, grid)
    doc = run_verify(d, p)
    st = {(r["benchmark"], r["quantity"]): r["status"] for r in doc["rows"]}
    assert st[("V2", "Z0")] == "PASS" and st[("V3", "C11")] == "PASS" and st[("V5b", "L_dc")] == "PASS"
    assert st[("V8b", "map_L2")] == "PASS" and st[("V8b", "H_map_peak")] == "PASS"
    assert doc["summary"]["failed"] == 0 and doc["summary"]["self_ref_now_checked"] == 2
    l2 = next(r for r in doc["rows"] if r["quantity"] == "map_L2")
    assert l2["tool_value"] == pytest.approx(0.02 / 1.02, rel=1e-6)


def test_csv_fail_and_exit_code(bench, tmp_path, capsys):
    p, grid = bench
    d = tmp_path / "bad"
    _write_csv_refs(d, 1.2, 1.5, grid)
    rc = main(["verify", "--refs", str(d), "--results", str(p)])
    out = capsys.readouterr().out
    assert rc == 1
    assert "V2" in out and "FAIL" in out and "failed" in out
    rc = main(["verify", "--refs", str(tmp_path / "missing"), "--results", str(p)])
    assert rc == 1


def test_location_check(bench, tmp_path):
    p, grid = bench
    d = tmp_path / "loc"
    _write_csv_refs(d, 1.0, 1.0, grid)
    (d / "V7a.csv").write_text(f"{HEADER}\nV7a,E_peak,V/m,400000.0,0.0015,0.0,0.0,test,s,1,m\n")
    doc = run_verify(d, p)
    r = next(r for r in doc["rows"] if r["benchmark"] == "V7a")
    assert r["status"] == "FAIL" and r["peak_location_error_mm"] == pytest.approx(0.5)


def test_comsol_formats_with_units_and_interpolation(bench, tmp_path):
    p, grid = bench
    d = tmp_path / "comsol"
    d.mkdir()
    (d / "V2.txt").write_text("% Model:   V2.mph\n% Version: COMSOL 6.2.0.290\n% Z0 (Ω)\n50.5\n")
    (d / "V3.txt").write_text("% Model:   V3.mph\n% es.C11 (pF/m)    other (1)\n99.0    3\n101.0   4\n")
    # coarser, offset reference grid in mm with physics-prefixed columns: interpolated onto the tool grid
    xs = np.linspace(-11, 11, 89)
    X, Y = np.meshgrid(xs, xs)
    F = _field(X * 1e-3, Y * 1e-3, np.full_like(X, 0.005))
    body = [f"{x:.9g} {y:.9g} 5 {fx:.12g} {fy:.12g} {fz:.12g}" for x, y, (fx, fy, fz)
            in zip(X.ravel(), Y.ravel(), F.reshape(-1, 3))]
    head = ["% Model:              V8b.mph", "% Version:            COMSOL 6.2.0.290", "% Dimension:          3",
            f"% Nodes:              {len(body)}", "% Length unit:        mm",
            "% x                       y                        z                        mf.Hx (A/m)              "
            "mf.Hy (A/m)              mf.Hz (A/m)"]
    (d / "V8b_H.txt").write_text("\n".join(head + body) + "\n")
    doc = run_verify(d, p)
    st = {(r["benchmark"], r["quantity"]): r for r in doc["rows"]}
    assert st[("V2", "Z0")]["status"] == "PASS"
    assert st[("V3", "C11")]["reference_value"] == pytest.approx(1.01e-10)       # last row, pF/m -> F/m
    m = st[("V8b", "map_L2")]
    assert m["status"] == "PASS" and m["tool_value"] < 0.01
    assert "interpolation" in m["map"]["interpolation"]


def test_magnitude_only_map(bench, tmp_path):
    p, (X, Y, Z, F) = bench
    d = tmp_path / "mag"
    d.mkdir()
    body = [f"{float(x)!r} {float(y)!r} {float(z)!r} {float(np.linalg.norm(f))!r}" for x, y, z, f in zip(X.ravel(), Y.ravel(), Z.ravel(),
                                                                             F.reshape(-1, 3))]
    (d / "V8b_H.txt").write_text("% Dimension: 3\n% Length unit: m\n% x y z mf.normH (A/m)\n" + "\n".join(body))
    doc = run_verify(d, p)
    m = next(r for r in doc["rows"] if r["quantity"] == "map_L2")
    assert m["map"]["magnitude_only"] and m["tool_value"] < 1e-9


def test_malformed_files_name_file_and_line(tmp_path):
    f = tmp_path / "V2.csv"
    f.write_text(f"{HEADER}\nV2,Z0,ohm,abc,,,,s,s,1,m\n")
    with pytest.raises(RefFileError, match=r"V2.csv:2: value 'abc' is not a number"):
        read_scalar_csv(f)
    f.write_text("benchmark,quantity\nV2,Z0\n")
    with pytest.raises(RefFileError, match=r"V2.csv:1: header lacks"):
        read_scalar_csv(f)
    f.write_text(f"{HEADER}\nV2,Z0,furlongs,1.0,,,,s,s,1,m\n")
    with pytest.raises(RefFileError, match=r"V2.csv:2: unit 'furlongs'"):
        read_scalar_csv(f, {("V2", "Z0"): "ohm"})
    t = tmp_path / "V2.txt"
    t.write_text("% Z0 (ohm)   eeff (1)\n50.0\n")
    with pytest.raises(RefFileError, match=r"V2.txt:2: 1 values but the header"):
        read_comsol_table(t, "V2")
    mp = tmp_path / "V8b_H.txt"
    mp.write_text("% Dimension: 3\n% Length unit: m\n% x y z mf.Hx (A/m) mf.Hy (A/m) mf.Hz (A/m)\n0 0 0 1 2\n")
    with pytest.raises(RefFileError, match=r"V8b_H.txt:4"):
        read_comsol_map(mp, "V8b")
    refs = load_refs(tmp_path, ["V2", "V8b"])
    assert len(refs.errors) >= 2


def test_malformed_counts_as_failure(bench, tmp_path, capsys):
    p, grid = bench
    d = tmp_path / "mixed"
    _write_csv_refs(d, 1.0, 1.0, grid)
    (d / "V3.csv").write_text(f"{HEADER}\nV3,C11,F/m,not-a-number,,,,s,s,1,m\n")
    rc = main(["verify", "--refs", str(d), "--results", str(p)])
    out = capsys.readouterr().out
    assert rc == 1 and "V3.csv:2" in out and "malformed" in out and "Traceback" not in out


def test_units():
    assert to_si(5.0, "nH", "H")[0] == pytest.approx(5e-9)
    assert to_si(2.0, "V/mm", "V/m")[0] == pytest.approx(2000.0)
    assert to_si(3.0, "A/mm^2", "A/m^2")[0] == pytest.approx(3e6)
    assert to_si(4.0, "mΩ", "ohm")[0] == pytest.approx(4e-3)
    assert to_si(1.0, "1", "1")[0] == 1.0
    with pytest.raises(ValueError):
        to_si(1.0, "H", "F/m")


def test_compare_ignores_unknown_and_reports_unmatched(bench, tmp_path):
    p, grid = bench
    d = tmp_path / "extra"
    _write_csv_refs(d, 1.0, 1.0, grid)
    (d / "V2.csv").write_text(f"{HEADER}\nV2,Z0,ohm,50.0,,,,t,s,1,m\nV2,Zdiff,ohm,1.0,,,,t,s,1,m\n")
    bdoc = json.loads(p.read_text())
    refs = load_refs(d, ["V2", "V3", "V5b", "V7a", "V8b"])
    doc = compare(bdoc, p, refs)
    assert any(u["quantity"] == "Zdiff" for u in doc["unmatched"])
    assert all(math.isfinite(r["error_pct"]) for r in doc["rows"])


def test_nothing_matched_is_an_error(bench, tmp_path, capsys):
    """An empty or mismatched refs folder must not report '0 passed, 0 failed' with exit 0."""
    p, _ = bench
    empty = tmp_path / "empty"
    empty.mkdir()
    rc = main(["verify", "--refs", str(empty), "--results", str(p)])
    out = capsys.readouterr().out
    assert rc == 1 and "no reference value matched any tool row" in out
    wrong = tmp_path / "wrong"
    wrong.mkdir()
    (wrong / "V2.csv").write_text(f"{HEADER}\nV2,Zdiff,ohm,50.0,,,,t,s,1,m\n")      # benchmark ok, quantity unknown
    rc = main(["verify", "--refs", str(wrong), "--results", str(p)])
    out = capsys.readouterr().out
    assert rc == 1 and "1 unmatched" in out and "benchmarks --list" in out
    doc = run_verify(wrong, p)
    assert doc["summary"]["nothing_compared"] and doc["summary"]["failed"] == 0


def test_readme_worked_example():
    """docs/verification/example_refs against the committed full record gives the README's numbers."""
    root = Path(__file__).resolve().parents[2]
    ex, full = root / "docs" / "verification" / "example_refs", root / "docs" / "verification" / "benchmarks_full.json"
    if not (ex.exists() and full.exists()):
        pytest.skip("example not committed")
    doc = run_verify(ex, full)
    s = doc["summary"]
    assert (s["passed"], s["failed"], s["self_ref_now_checked"]) == (7, 0, 4)
    m = next(r for r in doc["rows"] if r["quantity"] == "map_L2")
    assert "interpolation" in m["map"]["interpolation"] and m["tool_value"] < 0.01
    assert "7 passed, 0 failed" in (root / "docs" / "verification" / "README.md").read_text()


def test_coil_inductance_row_is_a_consistency_note(bench, tmp_path):
    p, grid = bench
    d = tmp_path / "lcoil"
    _write_csv_refs(d, 1.0, 1.0, grid)
    (d / "V5b.csv").write_text(f"{HEADER}\nV5b,L_dc,nH,22.0,,,,t,s,1,m\nV5b,L_dc_LCoil,nH,22.11,,,,t,s,1,m\n")
    doc = run_verify(d, p)
    assert not any(u["quantity"] == "L_dc_LCoil" for u in doc["unmatched"])
    assert any("coil inductance" in n and "+0.50 %" in n for n in doc["notes"])


def test_html_report(bench, tmp_path):
    p, grid = bench
    d = tmp_path / "good"
    _write_csv_refs(d, 1.01, 1.02, grid)
    page = tmp_path / "report" / "verify.html"
    rc = main(["verify", "--refs", str(d), "--results", str(p), "--html", str(page), "--json",
               str(tmp_path / "v.json")])
    assert rc == 0
    txt = page.read_text()
    assert "PASS (was SELF-REF)" in txt and "V2.csv:2" in txt and "href='../good/V2.csv'" in txt
    png = tmp_path / "report" / "verify_figures" / "V8b_H_diff.png"
    assert png.exists() and png.stat().st_size > 10_000 and "verify_figures/V8b_H_diff.png" in txt
    assert "_map_arrays" not in (tmp_path / "v.json").read_text()
