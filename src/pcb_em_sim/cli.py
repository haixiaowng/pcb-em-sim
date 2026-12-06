"""Command-line interface: ``pcb-em-sim <command> ...`` (also ``python -m pcb_em_sim``).

Commands (docs/design/interfaces.md): ``import``, ``datasheets``, ``analyse``, ``benchmarks``,
``verify``, ``export-reference``, ``ui``, plus ``doctor`` (environment check). Commands that later
jobs implement exit with status 2 and "not implemented yet" until then.

User errors (bad files, parse errors) are printed as one clear message without a traceback; set
``PCBEM_DEBUG=1`` to see tracebacks.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Callable, Sequence

from . import __version__
from .errors import PcbEmError

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_NOT_IMPLEMENTED = 2


# ---------------------------------------------------------------------------------------------
# import
# ---------------------------------------------------------------------------------------------
def _fmt_m(v: float | None, unit: str = "mm", scale: float = 1e3, nd: int = 3) -> str:
    return "-" if v is None else f"{v * scale:.{nd}f} {unit}"


def print_board_summary(s: dict, out=sys.stdout) -> None:
    src = s["source"]
    w, h = s["board_size_m"]
    print(f"Board    {s.get('name')}  ({src['format']} {src.get('format_version') or ''}, {src['path']})", file=out)
    print(f"Size     {w * 1e3:.3f} x {h * 1e3:.3f} mm, thickness {_fmt_m(s.get('thickness_m'))}"
          f" [{s.get('thickness_source')}]", file=out)
    print(f"Counts   {s['n_copper_layers']} copper layers, {s['n_nets']} nets, {s['n_footprints']} footprints, "
          f"{s['n_pads']} pads, {s['n_vias']} vias, {s['n_tracks']} tracks, {s['n_zones']} zones", file=out)
    conf = s.get("stackup_confidence")
    print("Stackup (top -> bottom)" + (f", confidence: {conf}" if conf else "") + ":", file=out)
    print(f"  {'layer':<16} {'type':<10} {'thickness':>11} {'er':>6} {'tan d':>7}  {'material':<10} source", file=out)
    area = {L["name"]: L["copper_area_m2"] for L in s["copper_layers"]}
    for L in s["stackup"]:
        er = "" if L.get("er") is None else f"{L['er']:.3g}"
        td = "" if L.get("loss_tangent") is None else f"{L['loss_tangent']:.3g}"
        th = "-" if L.get("thickness_m") is None else f"{L['thickness_m'] * 1e6:.1f} um"
        extra = f"  copper {area[L['name']] * 1e6:.1f} mm2" if L["name"] in area else ""
        flag = " *" if L.get("source") == "default" else ""
        print(f"  {L['name']:<16} {L['type']:<10} {th:>11} {er:>6} {td:>7}  {str(L.get('material') or ''):<10} "
              f"{L.get('source')}{flag}{extra}", file=out)
    if s["assumptions"]:
        print(f"Assumptions ({len(s['assumptions'])}, * = default value not read from the input):", file=out)
        for a in s["assumptions"]:
            tag = " [CAD default]" if a.get("category") == "cad_default" else ""
            print(f"  - {a['field']} = {a['value']:.6g} {a.get('unit') or ''}{tag}: {a['reason']}"
                  if isinstance(a["value"], float) else
                  f"  - {a['field']} = {a['value']} {a.get('unit') or ''}{tag}: {a['reason']}", file=out)
    for wmsg in s["warnings"]:
        print(f"Warning: {wmsg}", file=out)


def cmd_import(a: argparse.Namespace) -> int:
    from .board import load_board
    from .board.export import board_geometry, board_summary, write_json

    t0 = time.perf_counter()
    board = load_board(a.board, stackup=a.stackup)
    s = board_summary(board)
    s["import_time_s"] = round(time.perf_counter() - t0, 3)
    if not a.quiet:
        print_board_summary(s)
        print(f"Imported in {s['import_time_s']:.2f} s")
    if a.json:
        write_json(s, a.json)
        if not a.quiet:
            print(f"Summary written to {a.json}")
    if a.geometry:
        write_json(board_geometry(board, lod=a.geometry_lod, encoding=a.geometry_encoding), a.geometry)
        if not a.quiet:
            print(f"Geometry written to {a.geometry}")
    if a.preview:
        from .board.plot import plot_board
        plot_board(board, a.preview)
        if not a.quiet:
            print(f"Preview written to {a.preview}")
    return EXIT_OK


# ---------------------------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------------------------
def cmd_doctor(a: argparse.Namespace) -> int:
    from .env import environment_report

    rep = environment_report()
    if a.json:
        print(json.dumps(rep, indent=1))
        return EXIT_OK
    print(f"pcb-em-sim {__version__}, Python {rep['python']} ({rep['prefix']})")
    m = rep["machine"]
    print(f"Machine: {m['cpu']}, {m['cores']} cores, {m['ram_gb']} GB RAM, {m['os']}")
    for g, pk in rep["groups"].items():
        print(f"[{g}]")
        for n, v in pk.items():
            print(f"  {n:<18} {v or 'not installed'}")
    print("Tier 2 (DOLFINx): " + ("available" if rep["tier2_available"] else "NOT available (conda environment needed)"))
    return EXIT_OK


# ---------------------------------------------------------------------------------------------
# commands filled by later jobs
# ---------------------------------------------------------------------------------------------
def _not_implemented(name: str) -> Callable[[argparse.Namespace], int]:
    def run(a: argparse.Namespace) -> int:
        print(f"pcb-em-sim {name}: not implemented yet", file=sys.stderr)
        return EXIT_NOT_IMPLEMENTED
    return run


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pcb-em-sim",
        description="Tiered PCB electromagnetic field simulator: import a board, analyse it (closed forms, "
                    "2D/2.5D FEM, PEEC, local 3D FEM), verify against references, browse results in a local UI.")
    p.add_argument("--version", action="version", version=f"pcb-em-sim {__version__}")
    sub = p.add_subparsers(dest="command", metavar="COMMAND")

    s = sub.add_parser("import", help="import a board (KiCad, Gerber/Excellon dir or zip, ODB++, IPC-2581) and "
                                      "print its summary", description="Import a board into the unified model.")
    s.add_argument("board", type=Path, help=".kicad_pcb, Gerber/Excellon folder or .zip, ODB++ folder/.tgz, IPC-2581 .xml")
    s.add_argument("--stackup", type=Path, help="user stackup.yaml overriding file values and defaults")
    s.add_argument("--json", type=Path, help="write the board summary (pcbem.board_summary/1)")
    s.add_argument("--geometry", type=Path, help="write the render geometry (pcbem.geometry/1)")
    s.add_argument("--geometry-lod", choices=["full", "ui", "overview"], default="full",
                   help="copper simplification for --geometry: full 0.5 um (default), ui 5 um, overview 25 um")
    s.add_argument("--geometry-encoding", choices=["nested", "flat"], default="nested",
                   help="copper polygons as nested [x, y] lists (default) or flat integer arrays (compact, fast in a browser)")
    s.add_argument("--preview", type=Path, help="write a PNG preview of every copper layer")
    s.add_argument("--quiet", "-q", action="store_true", help="no console summary")
    s.set_defaults(func=cmd_import)

    s = sub.add_parser("datasheets", help="extract key parameters from datasheet PDFs")
    s.add_argument("pdfs", nargs="+", type=Path, help="PDF files or folders")
    s.add_argument("--board", type=Path)
    s.add_argument("--overrides", type=Path)
    s.add_argument("--out", type=Path)
    s.add_argument("--json", type=Path)
    s.set_defaults(func=_not_implemented("datasheets"))

    s = sub.add_parser("analyse", aliases=["analyze"], help="run the field analysis on a board and write a run folder")
    s.add_argument("board", type=Path)
    s.add_argument("--datasheets", type=Path)
    s.add_argument("--stackup", type=Path)
    s.add_argument("--overrides", type=Path)
    s.add_argument("--thresholds", type=Path)
    s.add_argument("--analyses", default="dc,loops,clearance,impedance,acr")
    s.add_argument("--profile", choices=["smoke", "full"], default="full")
    s.add_argument("--smoke", action="store_const", dest="profile", const="smoke")
    s.add_argument("--refine", action="append", default=[], metavar="REGION")
    s.add_argument("--out", type=Path)
    s.set_defaults(func=_not_implemented("analyse"))

    s = sub.add_parser("benchmarks", help="run the verification benchmark suite V1-V8")
    s.add_argument("--quick", action="store_true")
    s.add_argument("--only")
    s.add_argument("--json", type=Path)
    s.add_argument("--maps-dir", type=Path)
    s.set_defaults(func=_not_implemented("benchmarks"))

    s = sub.add_parser("verify", help="compare benchmark results with COMSOL/Maxwell reference files")
    s.add_argument("--refs", type=Path, required=True)
    s.add_argument("--results", type=Path)
    s.set_defaults(func=_not_implemented("verify"))

    s = sub.add_parser("export-reference", help="write MPh / COMSOL Java / PyAEDT reference scripts")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--benchmark")
    g.add_argument("--all", action="store_true")
    g.add_argument("--run", type=Path)
    s.add_argument("--region")
    s.add_argument("--out", type=Path, required=False)
    s.set_defaults(func=_not_implemented("export-reference"))

    s = sub.add_parser("ui", help="start the local web UI on 127.0.0.1")
    s.add_argument("--port", type=int, default=0)
    s.add_argument("--runs", type=Path)
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(func=_not_implemented("ui"))

    s = sub.add_parser("doctor", help="show dependency versions and which tiers can run here")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_doctor)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    a = parser.parse_args(argv)
    if not getattr(a, "func", None):
        parser.print_help()
        return EXIT_ERROR
    try:
        return int(a.func(a) or 0)
    except PcbEmError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except Exception as e:  # noqa: BLE001
        if os.environ.get("PCBEM_DEBUG"):
            raise
        print(f"internal error: {type(e).__name__}: {e} (set PCBEM_DEBUG=1 for a traceback and please report it)",
              file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
