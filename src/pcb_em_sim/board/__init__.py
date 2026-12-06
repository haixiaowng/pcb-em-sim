"""Unified board model and importers (KiCad 5-9, Gerber/Excellon, ODB++, IPC-2581).

Typical use::

    from pcb_em_sim.board import load_board
    board = load_board("board.kicad_pcb", stackup=None)
    board.copper_area("F.Cu")
"""
from .loader import detect_format, load_board
from .model import Board

__all__ = ["Board", "load_board", "detect_format"]
