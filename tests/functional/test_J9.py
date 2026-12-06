#!/usr/bin/env python3
"""J9 gate: README (install for Linux/WSL2 and macOS, every command, worked example with screenshots,
dependency licences, accuracy limits per tier), pinned environment, fresh-install log, console script."""
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import PY, ROOT, check, finish, require_env  # noqa: E402

version = require_env()
readme_p = ROOT / "README.md"
check(readme_p.exists(), "README.md missing")
readme = readme_p.read_text() if readme_p.exists() else ""
low = readme.lower()
blocks = re.findall(r"```(?:bash|sh|shell|console|zsh)?\n(.*?)```", readme, re.S)
code = "\n".join(blocks)

# install sections
check(re.search(r"^#+ .*(linux|wsl)", readme, re.I | re.M), "README has no Linux/WSL2 install heading")
check(re.search(r"^#+ .*(macos|apple silicon)", readme, re.I | re.M), "README has no macOS (Apple Silicon) install heading")
check("micromamba" in code and "environment.yml" in code, "README install code blocks do not use micromamba + environment.yml")
check(re.search(r"linux-64|linux-aarch64", code) and re.search(r"osx-arm64", code), "README lacks the per-platform micromamba downloads (linux-64 and osx-arm64)")
check("pip install" in code, "README lacks the pip install path (tier 0/1 + UI without DOLFINx)")
check(re.search(r"playwright install", code), "README does not say how to install the Playwright browsers (UI tests)")
# every command documented with a runnable example
for cmd in ("pcb-em-sim analyse", "pcb-em-sim benchmarks", "pcb-em-sim verify", "pcb-em-sim export-reference", "pcb-em-sim ui", "pcb-em-sim import", "pcb-em-sim datasheets"):
    check(cmd in code, f"README has no code example for `{cmd}`")
# worked example with screenshots
check(re.search(r"mppt[- ]2420", low), "README has no worked example on LibreSolar MPPT 2420 HC")
imgs = re.findall(r"!\[[^\]]*\]\(([^)]+)\)", readme)
shots = [i for i in imgs if "screenshots/" in i]
check(len(shots) >= 4, f"README embeds {len(shots)} UI screenshots, expected >= 4")
for i in shots:
    check((ROOT / i).exists(), f"README screenshot {i} does not exist")
# dependencies with version + licence
env = (ROOT / "environment.yml").read_text() if (ROOT / "environment.yml").exists() else ""
deps = []
for line in env.splitlines():
    m = re.match(r"^\s*-\s+([A-Za-z0-9_.\-]+)\s*(==|=)\s*([0-9][^\s#]*)", line)
    if m:
        deps.append((m.group(1), m.group(3)))
check(len(deps) >= 10, f"environment.yml: only {len(deps)} pinned dependencies parsed")
missing = [n for n, v in deps if n.lower() not in low]
check(not missing, f"README dependency/licence table does not list: {missing}")
for n, v in deps:
    if n.lower() in ("python", "pip"):
        continue
    if n.lower() in low:
        rows = [l for l in readme.splitlines() if n.lower() in l.lower() and "|" in l]
        check(any(v in l for l in rows), f"README dependency table: no row for {n} with its pinned version {v}")
check(re.search(r"\bGPL\b", readme) and re.search(r"licen[cs]e", low), "README does not state licences / GPL implications")
check(re.search(r"fasthenry", low) and re.search(r"not bundled|never bundled|user-installed|optional", low), "README does not state FastHenry is optional and not bundled")
# accuracy limits per tier
for t in ("tier 0", "tier 1", "tier 2"):
    check(t in low, f"README accuracy section does not cover {t}")
check(re.search(r"self-ref", low) and re.search(r"v5b", low), "README does not explain self-ref cases and the pending V5b loop-L check")
check(re.search(r"(linux|wsl).*(spot[- ]check|not tested on this machine|untested)|(spot[- ]check).*(linux|wsl)", low, re.S),
      "README does not say Linux/WSL2 is documented but spot-checked by Haixiao (this machine is macOS)")

# fresh-install log from this machine
logs = sorted((ROOT / "docs" / "install").glob("install_log_*.txt"))
check(logs, "no docs/install/install_log_*.txt committed")
if logs:
    log = "\n".join(p.read_text(errors="replace") for p in logs)
    check("micromamba" in log and re.search(r"create", log), "install log does not show the micromamba environment being created")
    check(version in log, f"install log does not show the installed tool version {version}")
    check(re.search(r"arm64|aarch64|x86_64", log), "install log does not record the architecture (uname -m)")
    check(re.search(r"(\d+)\s+passed,\s+0\s+failed|benchmarks.*(PASS|ok)", log, re.I), "install log does not end with a passing smoke check (e.g. benchmarks --quick)")
    check(re.search(r"\.yml|environment", log), "install log does not show the pinned environment file being used")

# console script in the environment
exe = PY.parent / "pcb-em-sim"
r = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=120) if exe.exists() else None
check(r is not None and r.returncode == 0 and version in r.stdout + r.stderr, f"console script {exe} missing or does not print the version")
finish("J9")
