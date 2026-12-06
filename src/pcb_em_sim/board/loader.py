"""Format detection and the single entry point :func:`load_board`."""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from ..errors import InputFileError
from .model import Board
from .stackup import apply_user_stackup, complete_stackup, flag_cad_default_stackup

GERBER_EXT = {".gbr", ".ger", ".gtl", ".gbl", ".gto", ".gbo", ".gts", ".gbs", ".gtp", ".gbp", ".gm1", ".gko",
              ".gml", ".gbrjob", ".drl", ".xln", ".exc", ".txt", ".nc", ".cmp", ".sol", ".art", ".pho"}
GERBER_EXT |= {f".g{i}" for i in range(1, 33)} | {f".gp{i}" for i in range(1, 33)}


def detect_format(path: Path) -> str:
    """Return ``kicad``, ``gerber``, ``odbpp``, ``ipc2581``, ``zip`` or ``tar`` for ``path``."""
    if path.is_dir():
        if (path / "matrix" / "matrix").exists() or any(path.glob("*/matrix/matrix")):
            return "odbpp"
        files = [p for p in path.rglob("*") if p.is_file()]
        if any(p.suffix.lower() == ".kicad_pcb" for p in files) and not any(p.suffix.lower() in GERBER_EXT - {".txt"} for p in files):
            return "kicad_dir"
        if any(p.suffix.lower() in GERBER_EXT for p in files):
            return "gerber"
        raise InputFileError(path, "folder contains no recognisable board files",
                             "expected Gerber/Excellon files, an ODB++ tree (matrix/matrix) or a .kicad_pcb")
    name = path.name.lower()
    if name.endswith(".kicad_pcb"):
        return "kicad"
    if name.endswith(".zip"):
        return "zip"
    if name.endswith((".tgz", ".tar.gz", ".tar")):
        return "tar"
    if name.endswith((".xml", ".cvg")) or name.endswith(".ipc2581"):
        return "ipc2581"
    head = path.read_bytes()[:512]
    if head.lstrip().startswith(b"(kicad_pcb"):
        return "kicad"
    if b"<IPC-2581" in head or b"IPC-2581" in head:
        return "ipc2581"
    raise InputFileError(path, "unsupported board file type",
                         "use a .kicad_pcb, a Gerber/Excellon folder or .zip, an ODB++ folder/.tgz, or an IPC-2581 .xml")


def load_board(path: str | Path, stackup: str | Path | None = None, workdir: str | Path | None = None) -> Board:
    """Import any supported board input into a :class:`Board` with a complete, flagged stackup.

    ``stackup`` is an optional user ``stackup.yaml`` whose values win over the file and the defaults.
    Archives are extracted (safely) into ``workdir`` or a temporary folder that is removed afterwards.
    """
    path = Path(path)
    if not path.exists():
        raise InputFileError(path, "file not found", "check the path")
    fmt = detect_format(path)
    tmp: Path | None = None
    try:
        if fmt in ("zip", "tar"):
            from .safezip import extract_tar, extract_zip
            tmp = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="pcbem_import_"))
            (extract_zip if fmt == "zip" else extract_tar)(path, tmp)
            try:
                inner = _archive_root(tmp)
                fmt_inner = detect_format(inner)
                board = _load_plain(inner, fmt_inner)
            except InputFileError as e:
                # name the uploaded archive (and the member), not the temporary extraction folder
                for root in {str(tmp), str(tmp.resolve())}:
                    e.path = e.path.replace(root, f"{path}!").replace("!/", "!")
                    e.args = (str(e.args[0]).replace(root, f"{path}!").replace("!/", "!"),)
                if e.path.endswith("!"):
                    e.path = str(path)
                    e.args = (str(e.args[0]).replace(f"{path}!:", f"{path}:").replace("folder contains", "archive contains")
                              .replace("Gerber layer could be identified", "Gerber layer could be identified in the archive"),)
                raise
            board.source.path = str(path)
            board.source.files = [str(path)]
            if not board.name or board.name.startswith("pcbem_") or board.name in ("job", "odb"):
                import re
                board.name = re.sub(r"(_odb\d*|_gerbers?|_ipc2581)$", "", path.name.split(".")[0])
        else:
            board = _load_plain(path, fmt)
    finally:
        if tmp is not None and workdir is None:
            shutil.rmtree(tmp, ignore_errors=True)
    if stackup is not None:
        apply_user_stackup(board, stackup)
    complete_stackup(board, board.meta.get("stackup_reason", "the input has no stackup data"))
    flag_cad_default_stackup(board)
    board.add_canonical_layer_aliases()
    board.invalidate()
    return board


def _archive_root(d: Path) -> Path:
    """Descend through single wrapper folders of an extracted archive."""
    cur = d
    while True:
        entries = [p for p in cur.iterdir() if not p.name.startswith(".") and p.name != "__MACOSX"]
        if len(entries) == 1 and entries[0].is_dir() and not (entries[0] / "matrix").exists():
            cur = entries[0]
            continue
        if len(entries) == 1 and entries[0].is_file() and entries[0].suffix.lower() in (".kicad_pcb", ".xml", ".cvg", ".tgz"):
            return entries[0]
        return cur


def _load_plain(path: Path, fmt: str) -> Board:
    if fmt == "kicad":
        from .kicad import read_kicad
        return read_kicad(path)
    if fmt == "kicad_dir":
        pcbs = sorted(path.rglob("*.kicad_pcb"))
        if len(pcbs) > 1:
            raise InputFileError(path, f"contains {len(pcbs)} .kicad_pcb files", "upload exactly one board")
        from .kicad import read_kicad
        return read_kicad(pcbs[0])
    if fmt == "gerber":
        from .gerber import read_gerber
        return read_gerber(path)
    if fmt == "odbpp":
        from .odbpp import read_odbpp
        return read_odbpp(path)
    if fmt == "tar":
        from .odbpp import read_odbpp
        return read_odbpp(path)
    if fmt == "ipc2581":
        from .ipc2581 import read_ipc2581
        return read_ipc2581(path)
    raise InputFileError(path, f"unsupported format {fmt}")
