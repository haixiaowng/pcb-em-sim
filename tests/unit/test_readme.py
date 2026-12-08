"""README consistency (job J9): dependency table vs environment.yml, install blocks, links, screenshots."""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
README = (ROOT / "README.md").read_text(encoding="utf-8")


def _env_pins() -> list[tuple[str, str, str]]:
    env = yaml.safe_load((ROOT / "environment.yml").read_text(encoding="utf-8"))
    pins = []
    for dep in env["dependencies"]:
        if isinstance(dep, dict):
            for p in dep["pip"]:
                name, ver = p.split("==")
                pins.append((name, ver, "pip"))
        elif dep != "pip":
            name, ver = dep.split("=")
            pins.append((name, ver, "conda-forge"))
    return pins


def _deps_table() -> dict[str, tuple[str, str, str]]:
    block = README.split("<!-- deps:begin -->")[1].split("<!-- deps:end -->")[0]
    rows = {}
    for line in block.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 4 and cells[0] not in ("Package", "") and not set(cells[0]) <= {"-"}:
            rows[cells[0]] = (cells[1], cells[2], cells[3])
    return rows


def _block(name: str) -> list[str]:
    body = README.split(f"<!-- install:{name}:begin -->")[1].split(f"<!-- install:{name}:end -->")[0]
    return [ln for ln in body.splitlines() if not ln.startswith("```")]


def test_every_environment_pin_is_in_the_dependency_table_with_its_version_and_licence():
    rows = _deps_table()
    pins = _env_pins()
    assert len(pins) >= 40
    for name, ver, source in pins:
        assert name in rows, f"{name} missing from the README dependency table"
        assert rows[name][0] == ver, f"{name}: README {rows[name][0]} vs environment.yml {ver}"
        assert rows[name][1], f"{name}: no licence"
        assert rows[name][2] == source, f"{name}: source {rows[name][2]} vs {source}"
    assert set(rows) == {p[0] for p in pins}, "table rows that are not in environment.yml"


def test_gpl_packages_are_marked_and_explained():
    rows = _deps_table()
    for name in ("gmsh", "python-gmsh", "make"):
        assert "GPL" in rows[name][1] and "LGPL" not in rows[name][1]
    for name in ("fenics-dolfinx", "fenics-ffcx", "fenics-ufl"):
        assert "LGPL" in rows[name][1]
    assert "process separation" in README and "internal use" in README.lower()


def test_environment_never_uses_the_defaults_channel():
    env = yaml.safe_load((ROOT / "environment.yml").read_text(encoding="utf-8"))
    assert env["channels"] == ["conda-forge", "nodefaults"]


def test_install_blocks_differ_only_in_the_platform():
    mac, lin = _block("macos"), _block("linux")
    assert len(mac) == len(lin)
    for a, b in zip(mac, lin):
        if a.lstrip().startswith("#"):
            continue
        assert a.replace("osx-arm64", "linux-64").replace("must print arm64", "must print x86_64").split("#")[0] \
            == b.split("#")[0], (a, b)
    text = "\n".join(mac)
    for needed in ("micromamba create", "-f environment.yml", "pip install --no-deps -e .",
                   "playwright install chromium webkit", "pcb-em-sim --version", "benchmarks --quick", "uname -m"):
        assert needed in text, needed


def test_install_blocks_are_valid_bash():
    import shutil
    import subprocess
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    for name in ("macos", "linux"):
        r = subprocess.run([bash, "-n"], input="\n".join(_block(name)), text=True, capture_output=True)
        assert r.returncode == 0, r.stderr


def test_linked_files_and_images_exist():
    targets = re.findall(r"\]\(((?!https?:|#)[^)\s]+)\)", README)
    assert targets
    for t in targets:
        assert (ROOT / t.split("#")[0]).exists(), f"README links to missing {t}"
    shots = set(re.findall(r"!\[[^\]]*\]\((docs/screenshots/[^)]+\.png)\)", README))
    assert len(shots) >= 4


def test_readme_states_accuracy_limits_and_platform_status():
    low = README.lower()
    for tier in ("| 0 |", "| 1 |", "| 2 |"):
        assert tier in README
    assert "3-5 % at 1 MHz until V5b" in README
    assert "self-referenced cases are not validated" in low
    assert "spot-check" in low and "not been run on linux" in low
    assert "native windows is unsupported" in low
    assert "fasthenry" in low and "never bundled" in low


def test_trim_install_log_keeps_commands_and_marks_trimmed_runs():
    spec = importlib.util.spec_from_file_location("trim_install_log", ROOT / "scripts" / "trim_install_log.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    raw = ["### header", "[    1s] \"$PCBEM_OPT/bin/micromamba\" create -y -p x -f environment.yml",
           "[    2s] Linking a-1.0", "[    2s] Linking b-1.0", "[    3s] ld: warning: duplicate -rpath 'x' ignored",
           "[    4s] 13 passed, 0 failed; 26 SELF-REF rows"]
    out = mod.trim(raw)
    assert out[0] == "### header" and "micromamba\" create" in out[1]
    assert "[... 2 lines trimmed: micromamba download" in out[2]
    assert "1 line trimmed: DOLFINx JIT linker warning" in out[3]
    assert out[-1].endswith("13 passed, 0 failed; 26 SELF-REF rows")
