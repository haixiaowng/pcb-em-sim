#!/usr/bin/env python3
"""Check the pip-only install path verbatim in a fresh virtual environment (no conda, no DOLFINx).

    python scripts/check_pip_install.py [--log docs/design/pip_install_check.log] [--python PYTHON]

Steps (each command is run exactly as the README documents it, from the repository root):
  1. ``PYTHON -m venv VENV`` (a clean venv without system site-packages; the folder is removed afterwards)
  2. ``VENV/bin/python -m pip install -e ".[core,ui]"``
  3. ``pcb-em-sim --version``
  4. ``pcb-em-sim import examples/boards/mppt-2420-hc/mppt-2420-hc.kicad_pcb --json OUT`` (summary checked)
  5. ``pcb-em-sim doctor --json`` -> ``tier2_available`` must be false
  6. ``pcb_em_sim.env.import_dolfinx()`` must raise ``FeatureUnavailable`` with the conda advice
Needs network access to PyPI. Exit status 0 = every check passed; the log records versions and timings.
"""
from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOARD = ROOT / "examples/boards/mppt-2420-hc/mppt-2420-hc.kicad_pcb"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--log", type=Path, default=ROOT / "docs/design/pip_install_check.log")
    ap.add_argument("--python", default=sys.executable, help="interpreter used to create the venv")
    ap.add_argument("--constraints", type=Path, default=None,
                    help='install with "-c FILE" (the reproducible pip path, e.g. scripts/constraints-pip.txt)')
    ap.add_argument("--write-constraints", type=Path, default=None,
                    help="after a successful install, write the venv's pip freeze as a constraints file")
    a = ap.parse_args()
    lines: list[str] = []
    failures: list[str] = []

    redact: list[tuple[str, str]] = [(str(Path.home()), "~")]

    def log(msg: str = "") -> None:
        for real, shown in redact:
            msg = msg.replace(real, shown)
        print(msg, flush=True)
        lines.append(msg)

    def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
        t0 = time.perf_counter()
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, **kw)
        shown = " ".join(c if " " not in c else f"'{c}'" for c in cmd).replace(str(ROOT) + "/", "")
        log(f"$ {shown}   [rc={r.returncode}, {time.perf_counter() - t0:.1f} s]")
        return r

    def check(ok: bool, what: str) -> None:
        log(("  ok    " if ok else "  FAIL  ") + what)
        if not ok:
            failures.append(what)

    log(f"pip-only install check, {datetime.now().isoformat(timespec='seconds')}")
    log(f"host: {platform.platform()}, {platform.machine()}; base python {a.python}")
    with tempfile.TemporaryDirectory(prefix="pcbem_pipcheck_") as td:
        redact.insert(0, (str(Path(td).resolve()), "<tmp>"))
        redact.insert(0, (td, "<tmp>"))
        venv = Path(td) / "venv"
        r = run([a.python, "-m", "venv", str(venv)])
        check(r.returncode == 0, "venv created")
        py = str(venv / "bin" / "python")
        exe = str(venv / "bin" / "pcb-em-sim")
        r = run([py, "-c", "import sys; print(sys.version.split()[0])"])
        log(f"  venv python {r.stdout.strip()}")
        r = run([py, "-c", "import sys; print(sys.prefix != sys.base_prefix, sys.base_prefix)"])
        log(f"  isolated venv over base prefix: {r.stdout.strip()}")
        cmd = [py, "-m", "pip", "install", "-q", "-e", ".[core,ui]"]
        if a.constraints:
            cmd += ["-c", str(a.constraints.resolve().relative_to(ROOT))]
        r = run(cmd)
        check(r.returncode == 0, 'pip install -e ".[core,ui]" succeeds' + (" with the constraints file" if a.constraints else ""))
        if r.returncode != 0:
            log(r.stdout[-3000:] + r.stderr[-3000:])
        else:
            r = run([exe, "--version"])
            check(r.returncode == 0 and r.stdout.strip().startswith("pcb-em-sim"), f"--version -> {r.stdout.strip()}")
            out = Path(td) / "mppt.json"
            r = run([exe, "import", str(BOARD), "--json", str(out), "-q"])
            ok = r.returncode == 0 and out.exists()
            s = json.loads(out.read_text()) if ok else {}
            check(ok and s.get("n_copper_layers") == 4 and s.get("n_nets", 0) > 90,
                  f"import of the 100 x 100 mm board: {s.get('n_copper_layers')} copper layers, {s.get('n_nets')} nets, "
                  f"{s.get('import_time_s')} s")
            if r.returncode != 0:
                log(r.stderr[-2000:])
            r = run([exe, "doctor", "--json"])
            d = json.loads(r.stdout) if r.returncode == 0 else {}
            check(r.returncode == 0 and d.get("tier2_available") is False, "doctor reports tier 2 (DOLFINx) unavailable")
            versions = {k: v for g in d.get("groups", {}).values() for k, v in g.items() if v}
            log("  installed: " + ", ".join(f"{k} {v}" for k, v in sorted(versions.items())))
            fr = subprocess.run([py, "-m", "pip", "freeze", "--exclude-editable"], capture_output=True, text=True)
            frozen = sorted(l for l in fr.stdout.splitlines() if "==" in l and not l.startswith("pip=="))
            log(f"  pip freeze ({len(frozen)} packages): " + ", ".join(frozen))
            if a.constraints:
                want = {l.split("==")[0].lower(): l.split("==")[1] for l in a.constraints.read_text().splitlines()
                        if "==" in l and not l.lstrip().startswith("#")}
                got = {l.split("==")[0].lower(): l.split("==")[1] for l in frozen}
                diff = sorted(k for k in got if k in want and got[k] != want[k])
                check(not diff, f"installed versions equal the constraints file ({len(want)} pins){': ' + str(diff) if diff else ''}")
            if a.write_constraints:
                a.write_constraints.write_text(
                    "# pip constraints for the pip-only path, generated by scripts/check_pip_install.py "
                    f"--write-constraints on {datetime.now().date().isoformat()}\n"
                    f"# from a fresh venv over {platform.python_implementation()} {platform.python_version()} "
                    f"({platform.system()} {platform.machine()}). Use:\n"
                    '#   python -m pip install -e ".[core,ui]" -c scripts/constraints-pip.txt\n'
                    + "\n".join(frozen) + "\n", encoding="utf-8")
                log(f"  constraints written: {a.write_constraints.name} ({len(frozen)} pins)")
            r = run([py, "-c", "import importlib.util as u; print(u.find_spec('dolfinx') is None)"])
            check(r.stdout.strip() == "True", "dolfinx is not importable in the venv")
            code = ("from pcb_em_sim.env import import_dolfinx\n"
                    "from pcb_em_sim.errors import FeatureUnavailable\n"
                    "try:\n    import_dolfinx()\n    print('NO ERROR')\n"
                    "except FeatureUnavailable as e:\n    print('FeatureUnavailable:', e)\n")
            r = run([py, "-c", code])
            msg = r.stdout.strip()
            check(msg.startswith("FeatureUnavailable:") and "conda" in msg.lower(), "import_dolfinx() raises the clear message")
            log(f"  message: {msg}")
    log()
    log("RESULT: " + ("PASS" if not failures else f"FAIL ({'; '.join(failures)})"))
    if a.log:
        a.log.parent.mkdir(parents=True, exist_ok=True)
        a.log.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"log written to {a.log}")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
