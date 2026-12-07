"""Datasheet extraction with page-level provenance (``pcb-em-sim datasheets``).

Public API::

    doc = extract_datasheets(["examples/datasheets"], board="board.kicad_pcb")
    write_outputs(doc, out_dir="run/")          # datasheet_values.json + datasheet_overrides.yaml

``doc`` follows ``pcbem.datasheet_values/1`` (docs/design/interfaces.md section 4). The pipeline is the
report's "Datasheet extraction options": pdfplumber text/words/tables, unit-aware table and text patterns,
confidence per value, an optional cited LLM layer, and an overrides file for low-confidence values.
"""
from __future__ import annotations

from .api import extract_datasheets, find_pdfs, load_values, selected_values, write_outputs
from .extract import DEFAULT_THRESHOLD, SCHEMA
from .overrides import read_overrides, write_overrides
from .vocab import CANONICAL

__all__ = ["extract_datasheets", "write_outputs", "find_pdfs", "load_values", "read_overrides", "selected_values", "write_overrides",
           "CANONICAL", "DEFAULT_THRESHOLD", "SCHEMA"]
