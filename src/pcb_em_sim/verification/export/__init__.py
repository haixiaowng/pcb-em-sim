"""``pcb-em-sim export-reference``: write each benchmark (or board-region) model as ``<id>_model.json`` and render
it into three scripts that build and solve the same model in COMSOL and Ansys Maxwell:

* ``<id>_mph.py``      MPh 1.4 (Python, drives COMSOL's Java API through ``model.java``),
* ``<id>_comsol.java`` the same calls as a COMSOL Java file for ``comsolcompile`` / ``comsolbatch``,
* ``<id>_pyaedt.py``   PyAEDT 1.11 (Maxwell 2D / 3D).

Every number of the model's geometry, materials, excitations and probes appears as a literal in each script
(COMSOL: named parameters; PyAEDT: the model data block), and every script writes ``refs/<id>.csv`` (+ map CSVs)
in the format ``pcb-em-sim verify --refs`` reads (interfaces.md sections 6 and 7).
"""
from __future__ import annotations

from pathlib import Path

from ...errors import PcbEmError
from ..model import ReferenceModel
from .comsol import render_java, render_mph
from .common import ident
from .pyaedt_gen import render_pyaedt


def export_model(m: ReferenceModel, out: Path) -> list[Path]:
    """Write ``<id>_model.json`` and the three scripts for ``m`` into ``out``; returns the paths."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    mid = ident(m.id)
    files = [m.write(out / f"{mid}_model.json")]
    for name, render in ((f"{mid}_mph.py", render_mph), (f"{mid}_comsol.java", render_java),
                         (f"{mid}_pyaedt.py", render_pyaedt)):
        p = out / name
        p.write_text(render(m))
        files.append(p)
    return files


def benchmark_models(ids: list[str] | None = None) -> list[ReferenceModel]:
    """Models of the registered benchmarks (all, or the given ids / groups)."""
    from ..registry import cases, select
    if not ids:
        return [c.model() for c in cases().values() if c.exportable]
    sel, unknown = select(",".join(ids))
    if unknown:
        raise PcbEmError(f"unknown benchmark id(s) {', '.join(unknown)}; available: {', '.join(cases())}")
    noexp = [c.id for c in sel if not c.exportable]
    if noexp:
        raise PcbEmError(f"{', '.join(noexp)}: these benchmarks compare with exact closed forms (thermal fin/disc, "
                         "plane-pair cavity modes) and have no COMSOL/Maxwell export; export-reference covers V1-V8 "
                         "and board regions")
    return [c.model() for c in sel]


def export_cli(*, benchmark: str | None = None, all_: bool = False, run: Path | None = None,
               board: Path | None = None, region: str | None = None, port: str | None = None,
               shorts: list[str] | None = None, nets: str | None = None, out: Path,
               name: str | None = None) -> dict[str, list[Path]]:
    """The command: benchmarks (``--benchmark`` / ``--all``) or a board region (``--run`` / ``--board`` with
    ``--region``)."""
    if run is not None or board is not None:
        if not region:
            raise PcbEmError("--run/--board need --region x0,y0,x1,y1 (mm, board frame)")
        from .region import region_model
        m = region_model(run=run, board=board, region=region, port=port, shorts=shorts or [], nets=nets, name=name)
        return {m.id: export_model(m, out)}
    if region:
        raise PcbEmError("--region needs --run RUN_DIR (or --board BOARD)")
    ids = [t.strip() for t in benchmark.split(",")] if benchmark else None
    models = benchmark_models(None if all_ else ids)
    written = {m.id: export_model(m, out) for m in models}
    from .runners import write_runners
    write_runners(out, [ident(m.id) for m in models])      # run_all_comsol.sh / run_all_maxwell.py
    return written
