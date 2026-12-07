"""Verification: benchmark suite V1-V8 (``registry``, ``runner``, ``cases_*``), the reference model
(``model``), ``export-reference`` (``export``) and ``verify`` (``refs_io``, ``verify``).

:func:`full_record` returns the committed full-profile benchmark run (``docs/verification/benchmarks_full.json``,
packaged as ``pcb_em_sim/data/verification/``) for the UI's verification page.
"""
from __future__ import annotations

import json
from importlib import resources
from pathlib import Path


def full_record_dir() -> Path:
    """Folder of the packaged full benchmark record (JSON, printed table, field maps)."""
    return Path(str(resources.files("pcb_em_sim.data").joinpath("verification")))


def full_record() -> dict:
    """The committed full-profile benchmarks document (``pcbem.benchmarks/1``); its ``map_file`` entries are
    relative to :func:`full_record_dir`."""
    return json.loads((full_record_dir() / "benchmarks_full.json").read_text())
