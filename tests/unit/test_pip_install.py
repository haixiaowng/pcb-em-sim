"""Opt-in check of the documented pip-only install (``pip install -e ".[core,ui]"`` in a clean venv).

Needs network access and about a minute, so it only runs with ``PCBEM_PIP_CHECK=1``:

    PCBEM_PIP_CHECK=1 python -m pytest tests/unit/test_pip_install.py

The last result is committed in docs/design/pip_install_check.log (scripts/check_pip_install.py).
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LOG = ROOT / "docs/design/pip_install_check.log"


def test_committed_log_passed():
    """The committed log of the last pip-only check must exist and say PASS."""
    text = LOG.read_text(encoding="utf-8")
    assert "RESULT: PASS" in text
    for step in ('pip install -e ".[core,ui]" succeeds', "doctor reports tier 2 (DOLFINx) unavailable",
                 "import_dolfinx() raises the clear message", "import of the 100 x 100 mm board"):
        assert step in text
    assert "installed versions equal the constraints file" in text


@pytest.mark.skipif(os.environ.get("PCBEM_PIP_CHECK") != "1", reason="set PCBEM_PIP_CHECK=1 (needs network, ~1 min)")
def test_pip_only_install(tmp_path):
    base = os.environ.get("PCBEM_PIP_PYTHON", sys.executable)  # e.g. a python.org or Homebrew 3.12
    r = subprocess.run([sys.executable, str(ROOT / "scripts/check_pip_install.py"), "--python", base,
                        "--constraints", str(ROOT / "scripts/constraints-pip.txt"), "--log", str(tmp_path / "log.txt")],
                       capture_output=True, text=True, timeout=1200)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
