"""export-reference (J6): model JSON + MPh / COMSOL Java / PyAEDT scripts per benchmark and for a board region.

Checks beyond the gate: every model number is in the *code* of each script (comments and docstrings removed),
the Java files type-check with javac against a compile-only stub of the COMSOL API calls they use, and every
Python script runs end to end against fake MPh / PyAEDT modules (tests/unit/fixtures/fake_solvers: no physics,
dummy numbers) and writes refs/ files that `verify` reads without a format error.
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from pcb_em_sim.verification.export import export_cli, export_model
from pcb_em_sim.verification.registry import cases
from pcb_em_sim.verification.refs_io import SCALAR_HEADER_LINE, load_refs

ROOT = Path(__file__).resolve().parents[2]
FIX = Path(__file__).resolve().parent / "fixtures"
NUM = re.compile(r"(?<![A-Za-z_])[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?")
MPPT = ROOT / "examples" / "boards" / "mppt-2420-hc" / "mppt-2420-hc.kicad_pcb"


def _numbers(o, acc):
    if isinstance(o, dict):
        for v in o.values():
            _numbers(v, acc)
    elif isinstance(o, list):
        for v in o:
            _numbers(v, acc)
    elif isinstance(o, (int, float)) and not isinstance(o, bool) and o != 0:
        acc.append(float(o))
    return acc


def _code_only(path: Path) -> str:
    txt = path.read_text()
    if path.suffix == ".java":
        return re.sub(r"//[^\n]*", "", re.sub(r"/\*.*?\*/", "", txt, flags=re.S))
    tree = ast.parse(txt)
    if tree.body and isinstance(tree.body[0], ast.Expr):
        tree.body = tree.body[1:]
    return ast.unparse(tree)


def _missing(model: dict, text: str) -> list[float]:
    want = _numbers({k: model[k] for k in ("geometry", "materials", "excitations", "probes")}, [])
    have = sorted({abs(float(x)) for x in NUM.findall(text)})
    import bisect
    out = []
    for w in want:
        a = abs(w)
        i = bisect.bisect_left(have, a * (1 - 1e-6))
        if not (i < len(have) and abs(have[i] - a) <= 1e-6 * a):
            out.append(w)
    return out


_EXPORTABLE = [k for k, c in cases().items() if c.exportable]      # T1/P1 (J10) have no export

@pytest.fixture(scope="module")
def exported(tmp_path_factory):
    out = tmp_path_factory.mktemp("export")
    written = export_cli(all_=True, out=out)
    return out, written


def test_all_benchmarks_exported(exported):
    out, written = exported
    exportable = {k for k, c in cases().items() if c.exportable}      # T1/P1 (J10): exact closed forms, no export
    assert set(written) == exportable
    for bid in exportable:
        for suffix in ("_model.json", "_mph.py", "_comsol.java", "_pyaedt.py"):
            assert (out / f"{bid}{suffix}").exists(), f"{bid}{suffix}"
        m = json.loads((out / f"{bid}_model.json").read_text())
        assert m["schema"] == "pcbem.reference_model/1" and m["units"] == "SI"


@pytest.mark.parametrize("bid", _EXPORTABLE)
def test_numbers_in_code(exported, bid):
    out, _ = exported
    m = json.loads((out / f"{bid}_model.json").read_text())
    for f in (out / f"{bid}_mph.py", out / f"{bid}_comsol.java", out / f"{bid}_pyaedt.py"):
        txt = f.read_text()
        assert SCALAR_HEADER_LINE in txt
        assert "How to run" in txt and "What to check" in txt
        missing = _missing(m, _code_only(f))
        assert not missing, f"{f.name}: {missing[:5]}"


def test_java_compiles_against_stub(exported, tmp_path):
    javac = shutil.which("javac")
    if javac is None:
        pytest.skip("javac not installed")
    out, _ = exported
    r = subprocess.run([javac, "-d", str(tmp_path), "-sourcepath", str(FIX / "comsol_stub"),
                        *map(str, sorted(out.glob("*.java")))], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-3000:]


def _run_scripts(folder: Path, pattern: str) -> None:
    env = dict(os.environ, PYTHONPATH=str(FIX / "fake_solvers"))
    for f in sorted(folder.glob(pattern)):
        r = subprocess.run([sys.executable, str(f)], cwd=str(folder), env=env, capture_output=True, text=True,
                           timeout=120)
        assert r.returncode == 0, f"{f.name}:\n{r.stderr[-2500:]}"


@pytest.mark.parametrize("pattern", ["*_mph.py", "*_pyaedt.py"])
def test_scripts_run_against_fakes_and_write_refs(exported, tmp_path, pattern):
    out, _ = exported
    work = tmp_path / "w"
    shutil.copytree(out, work)
    _run_scripts(work, pattern)
    refs = load_refs(work / "refs", _EXPORTABLE)
    assert not refs.errors, [str(e) for e in refs.errors]
    got = {(r.benchmark, r.quantity) for r in refs.scalars}
    for bid, c in cases().items():
        if not c.exportable:
            continue
        for q in c.quantities:
            if q.endswith("L2") or q == "L_dc_tier2":
                continue
            assert (bid, q) in got, f"{pattern}: {bid} {q} not written"
    assert {(mp.benchmark, mp.field) for mp in refs.maps} >= {("V4b", "J"), ("V8b", "H")}


def test_mph_script_uses_documented_calls(exported):
    out, _ = exported
    txt = (out / "V5b_mph.py").read_text()
    for call in ("mph.start(", "client.create(", "pymodel.java", '"InductionCurrents"', '"Coil"', '"GapFeed"',
                 "pymodel.save("):
        assert call in txt, call
    j = (out / "V4a_comsol.java").read_text()
    assert "public class V4a_comsol" in j and '"ConductiveMedia"' in j and '"Terminal"' in j
    p = (out / "V3_pyaedt.py").read_text()
    for call in ("Maxwell2d(", "assign_matrix(MatrixElectric(", "create_setup(", "get_solution_data("):
        assert call in p, call


def test_region_export_mppt(tmp_path):
    if not MPPT.exists():
        pytest.skip("example board missing")
    written = export_cli(board=MPPT, region="118,77,132,91", port="C4:1:2", shorts=["Q1:2:3", "Q2:2:3"],
                         out=tmp_path, name="mppt_buck")
    files = written["mppt_buck"]
    m = json.loads((tmp_path / "mppt_buck_model.json").read_text())
    kinds = {g["type"] for g in m["geometry"]}
    assert {"polygon", "via", "prism", "cut", "box"} <= kinds
    assert m["reference"]["kind"] == "board_region"
    assert {g["net"] for g in m["geometry"] if g["type"] == "polygon"}
    for f in files[1:]:
        assert not _missing(m, _code_only(f)), f.name
    javac = shutil.which("javac")
    if javac:
        r = subprocess.run([javac, "-d", str(tmp_path / "cls"), "-sourcepath", str(FIX / "comsol_stub"),
                            str(tmp_path / "mppt_buck_comsol.java")], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-2000:]
    _run_scripts(tmp_path, "mppt_buck_*.py")
    refs = load_refs(tmp_path / "refs", ["mppt_buck"])
    assert not refs.errors
    assert {r.quantity for r in refs.scalars} == {"R_dc", "L_dc"}


def test_region_errors(tmp_path):
    from pcb_em_sim.errors import PcbEmError
    if not MPPT.exists():
        pytest.skip("example board missing")
    with pytest.raises(PcbEmError, match="outside --region"):
        export_cli(board=MPPT, region="0,0,1,1", port="C4:1:2", out=tmp_path)
    with pytest.raises(PcbEmError, match="REF:PAD_A:PAD_B"):
        export_cli(board=MPPT, region="118,77,132,91", port="C4", out=tmp_path)
    with pytest.raises(PcbEmError, match="x0,y0,x1,y1"):
        export_cli(board=MPPT, region="1,2,3", port="C4:1:2", out=tmp_path)
    with pytest.raises(PcbEmError, match="--port"):
        export_cli(board=MPPT, region="118,77,132,91", out=tmp_path)


def test_export_single_and_unknown(tmp_path):
    from pcb_em_sim.errors import PcbEmError
    w = export_cli(benchmark="V7", out=tmp_path)
    assert set(w) == {"V7a", "V7b"}
    with pytest.raises(PcbEmError, match="unknown benchmark"):
        export_cli(benchmark="V99", out=tmp_path)


def test_export_model_roundtrip(tmp_path):
    from pcb_em_sim.verification.model import ReferenceModel
    m = cases()["V2"].model()
    export_model(m, tmp_path)
    back = ReferenceModel.from_json(json.loads((tmp_path / "V2_model.json").read_text()))
    assert back.geometry == m.geometry and back.excitations == m.excitations


_FAKE_CASES = {
    "material_override": """
j.component('comp1').geom().create('geom1', 2)
j.component('comp1').selection().create('sel_cu', 'Box')
j.component('comp1').selection('sel_cu').set('entitydim', 2)
j.component('comp1').material().create('mat_copper', 'Common')
j.component('comp1').material('mat_copper').selection().named('sel_cu')
j.component('comp1').material().create('mat_air', 'Common')
j.component('comp1').material('mat_air').selection().all()
""",
    "named_before_created": """
j.component('comp1').mesh('mesh1').feature('bl1').feature('blp1').selection().named('sel_copper_bnd')
j.component('comp1').selection().create('sel_copper_bnd', 'Adjacent')
""",
    "unknown_input": """
j.component('comp1').selection().create('sel_u', 'Union')
j.component('comp1').selection('sel_u').set('input', ['sel_nope'])
""",
    "material_on_edges": """
j.component('comp1').geom().create('geom1', 3)
j.component('comp1').selection().create('sel_loop', 'Box')
j.component('comp1').selection('sel_loop').set('entitydim', 1)
j.component('comp1').material().create('mat_copper', 'Common')
j.component('comp1').material('mat_copper').selection().named('sel_loop')
""",
    "edge_currents_cancel": """
j.component('comp1').geom().create('geom1', 3)
c = j.component('comp1')
for tag, (x0, y0, x1, y1) in {'sel_bottom': (-0.01, -0.005, 0.01, -0.005), 'sel_top': (0.01, 0.005, -0.01, 0.005)}.items():
    c.selection().create(tag, 'Box')
    c.selection(tag).set('entitydim', 1)
    for k, v in zip(('xmin', 'ymin', 'xmax', 'ymax'), (min(x0, x1) - 1e-6, y0 - 1e-6, max(x0, x1) + 1e-6, y0 + 1e-6)):
        c.selection(tag).set(k, v)
c.selection().create('sel_filament', 'Union')
c.selection('sel_filament').set('input', ['sel_bottom', 'sel_top'])
c.physics('mf').create('edc1', 'EdgeCurrent', 1)
c.physics('mf').feature('edc1').selection().named('sel_filament')
c.physics('mf').feature('edc1').set('Ie', 'I_side1')
j.result().numerical('pev').set('expr', ['mf.Hz'])
j.result().numerical('pev').getReal()
""",
}


@pytest.mark.parametrize("case", list(_FAKE_CASES))
def test_fake_mph_enforces_comsol_rules(case, tmp_path):
    """The fake refuses what real COMSOL rejects or silently mis-solves (so the script tests have teeth)."""
    code = "import mph\nj = mph.start().create('t').java\n" + _FAKE_CASES[case]
    env = dict(os.environ, PYTHONPATH=str(FIX / "fake_solvers"))
    r = subprocess.run([sys.executable, "-c", code], cwd=str(tmp_path), env=env, capture_output=True, text=True)
    assert r.returncode != 0 and "FakeComsolError" in r.stderr, (case, r.stderr[-800:])


@pytest.mark.parametrize("bid", _EXPORTABLE)
def test_comsol_material_order(exported, bid):
    """Background material (all domains) first, conductors / dielectrics after it (COMSOL: lower overrides upper)."""
    out, _ = exported
    for f in (out / f"{bid}_mph.py", out / f"{bid}_comsol.java"):
        txt = f.read_text()
        created = re.findall(r'material\(\)\.create\("(mat_\w+)"', txt)
        alls = re.findall(r'material\("(mat_\w+)"\)\.selection\(\)\.all\(\)', txt)
        assert len(alls) <= 1, (f.name, alls)
        if alls and len(created) > 1:
            assert created[0] == alls[0], (f.name, created, alls)
        # every selection is created before it is referenced
        for tag in set(re.findall(r'\.named\("(sel_\w+)"\)', txt)):
            first_use = txt.index(f'.named("{tag}")')
            assert f'selection().create("{tag}"' in txt[:first_use], (f.name, tag)


def test_v5b_port_column_is_copper(exported):
    out, _ = exported
    for f in (out / "V5b_mph.py", out / "V5b_comsol.java"):
        txt = f.read_text()
        line = next(ln for ln in txt.splitlines() if 'selection("sel_mat_copper").set("input"' in ln)
        assert '"sel_port"' in line, f.name
        assert '"sel_port"' in next(ln for ln in txt.splitlines() if 'selection("sel_copper").set("input"' in ln)


def test_committed_reference_scripts_are_current(exported):
    """docs/verification/reference_scripts must equal a fresh `export-reference --all` (regenerate if this fails)."""
    out, _ = exported
    ref = ROOT / "docs" / "verification" / "reference_scripts"
    if not ref.exists():
        pytest.skip("no committed reference scripts")
    stale = [p.name for p in sorted(out.glob("*_*.*")) if p.is_file()
             and (not (ref / p.name).exists() or (ref / p.name).read_text() != p.read_text())]
    assert not stale, ("regenerate: pcb-em-sim export-reference --all --out docs/verification/reference_scripts",
                       stale)


def test_skin_depth_meshing(exported):
    """Boundary layers only where delta < half the smallest conductor size; thin copper swept / sized otherwise."""
    out, _ = exported
    for bid in ("V5a", "V6a", "V6b"):                      # wires r >= 250 um, delta = 66 um at 1 MHz
        assert '"BndLayer"' in (out / f"{bid}_mph.py").read_text(), bid
    for f in ("V5b_mph.py", "V5b_comsol.java"):            # 35 um copper, delta = 66 um: swept, 3 layers
        t = (out / f).read_text()
        assert '"BndLayer"' not in t and '"Sweep"' in t and '"numelem", ' in t
        i_sw, i_ft = t.index('create("swe_cu", "Sweep")'), t.index('create("fm1", "FreeTet")')
        assert i_sw < i_ft                                  # swept copper meshed before the free tets
    t = (out / "V6c_mph.py").read_text()                   # 35 um at 10 MHz (delta 21 um): sized, no layers
    assert '"BndLayer"' not in t and "min(" in t and "/3, delta/2)" in t


def test_no_user_mu0_and_coil_inductance_rows(exported):
    out, _ = exported
    for f in sorted(out.glob("*_mph.py")) + sorted(out.glob("*_comsol.java")):
        assert 'param().set("mu0_const"' not in f.read_text(), f.name   # COMSOL built-in constant
    for bid in ("V5a", "V5b"):
        assert 'add_coil_inductance(model, "L_dc"' in (out / f"{bid}_mph.py").read_text()
        assert 'addCoilInductance(model, "L_1MHz"' in (out / f"{bid}_comsol.java").read_text()


FULL = ROOT / "docs" / "verification" / "benchmarks_full.json"


def _runner_env():
    pp = os.pathsep.join([str(FIX / "fake_solvers"), str(ROOT / "src"), os.environ.get("PYTHONPATH", "")])
    return dict(os.environ, PYTHONPATH=pp, PYTHON=sys.executable, PCBEM="no-such-pcbem-binary",
                RESULTS=str(FULL))


def test_run_all_comsol_runner(exported, tmp_path):
    """run_all_comsol.sh runs every MPh script (fake), collects refs_comsol/ and calls verify (table/JSON/HTML)."""
    bash = shutil.which("bash")
    if bash is None or not FULL.exists():
        pytest.skip("bash or committed full record missing")
    out, _ = exported
    work = tmp_path / "w"
    shutil.copytree(out, work)
    sh = work / "run_all_comsol.sh"
    assert os.access(sh, os.X_OK)
    assert subprocess.run([bash, "-n", str(sh)]).returncode == 0
    r = subprocess.run([bash, str(sh), "mph", "V2", "V5b", "V8b"], cwd=str(tmp_path), env=_runner_env(),
                       capture_output=True, text=True, timeout=300)
    refs = work / "refs_comsol"
    assert {"V2.csv", "V5b.csv", "V8b.csv", "V8b_H.csv"} <= {p.name for p in refs.iterdir()}, r.stdout + r.stderr
    assert r.stdout.count(" ok (") == 3 and "FAILED" not in r.stdout.split("benchmark |")[0]
    assert (refs / "verify.html").exists() and (refs / "verify.json").exists() and (refs / "verify.txt").exists()
    assert "passed" in (refs / "verify.txt").read_text()
    assert r.returncode == 1                     # the fake's dummy numbers fail against the real tool values
    assert not (work / "refs").exists()          # everything went to refs_comsol/


def test_run_all_maxwell_runner(exported, tmp_path):
    if not FULL.exists():
        pytest.skip("committed full record missing")
    out, _ = exported
    work = tmp_path / "w"
    shutil.copytree(out, work)
    r = subprocess.run([sys.executable, str(work / "run_all_maxwell.py"), "V2", "V6c", "--results", str(FULL)],
                       cwd=str(tmp_path), env=_runner_env(), capture_output=True, text=True, timeout=300)
    refs = work / "refs_pyaedt"
    assert (refs / "V2.csv").exists() and (refs / "V6c.csv").exists(), r.stdout + r.stderr
    assert r.stdout.count(" ok (") == 2 and (refs / "verify.html").exists()
    assert "V6c" in (refs / "verify.txt").read_text()


@pytest.mark.parametrize("bid", ["V8a", "V8b"])
def test_v8_edge_current_signs_and_biot_savart_check(exported, tmp_path, bid):
    """One edge current per side / arc, signs from the integrated tangent (the fake orients edges from the lower to
    the higher vertex, so some sides come out reversed), then Hz at the centre vs the exported Biot-Savart value."""
    out, _ = exported
    work = tmp_path / "w"
    shutil.copytree(out, work)
    env = dict(os.environ, PYTHONPATH=str(FIX / "fake_solvers"))
    r = subprocess.run([sys.executable, str(work / f"{bid}_mph.py")], cwd=str(work), env=env, capture_output=True,
                       text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    lines = [ln for ln in r.stdout.splitlines() if ln.startswith("Ie_")]
    assert len(lines) == 4
    assert any("clockwise -> current sign -" in ln and "counter" not in ln for ln in lines)   # a reversed edge fixed
    assert all(("counter-clockwise" in ln) == ln.endswith("+") for ln in lines)
    assert "H check: Hz at" in r.stdout and "WARNING" in r.stdout        # the fake's 1 A/m is far from Biot-Savart
    txt = (work / f"{bid}_mph.py").read_text()
    exact = {"V8a": 35.7771, "V8b": 36.3859}[bid]
    hz = float(re.search(r"hz_bs = ([0-9.eE+-]+)", txt).group(1))
    assert hz == pytest.approx(exact, rel=1e-4)
    j = (work / f"{bid}_comsol.java").read_text()
    assert j.count('"EdgeCurrent", 1)') == 4 and "hzDev > 0.01" in j
