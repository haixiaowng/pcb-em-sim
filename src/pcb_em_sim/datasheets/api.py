"""Top-level datasheet API used by the CLI, ``analyse`` and the UI."""
from __future__ import annotations

import hashlib
import json
import os
import pickle
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .. import __version__
from ..errors import InputFileError
from .extract import DEFAULT_THRESHOLD, SCHEMA, FileResult, _sha256, extract_file, file_record, section_records, select
from .overrides import apply_overrides, read_overrides, write_overrides
from .parts import board_parts, board_pin_map, choose_primary, missing_datasheet_assumptions, missing_value_defaults
from .vocab import CANONICAL, SPEC_BY_NAME

PARAM_UNITS = {p: SPEC_BY_NAME[p.rsplit("_", 1)[0] if p.endswith(("_min", "_max")) and p.rsplit("_", 1)[0] in SPEC_BY_NAME
                               else p].dim for p in CANONICAL}


def find_pdfs(inputs: Iterable[str | Path]) -> list[Path]:
    """PDF files from a mix of files and folders (folders searched recursively, sorted by name)."""
    out: list[Path] = []
    for i in inputs:
        p = Path(i)
        if p.is_dir():
            out.extend(sorted(q for q in p.rglob("*") if q.suffix.lower() == ".pdf" and q.is_file()))
        elif p.is_file():
            if p.suffix.lower() != ".pdf":
                raise InputFileError(p, "not a PDF file", "datasheets must be PDF files (or folders of PDFs)")
            out.append(p)
        else:
            raise InputFileError(p, "file or folder not found")
    seen: dict[str, Path] = {}
    uniq = []
    for p in out:
        if p.name in seen:
            if seen[p.name].resolve() == p.resolve():
                continue
            raise InputFileError(p, f"two datasheets share the file name {p.name!r} ({seen[p.name]})",
                                 "values are keyed by file name; rename one of them")
        seen[p.name] = p
        uniq.append(p)
    if not uniq:
        raise InputFileError(", ".join(str(i) for i in inputs), "no PDF datasheets found")
    return uniq


_CODE_HASH: str | None = None


def _code_hash() -> str:
    """Hash of the extractor's source: a cache entry is reused only by the code that wrote it."""
    global _CODE_HASH
    if _CODE_HASH is None:
        h = hashlib.sha256(__version__.encode())
        h.update(json.dumps(_versions(), sort_keys=True).encode())  # pdfplumber / pdfminer upgrades invalidate
        for f in sorted(Path(__file__).parent.glob("*.py")):
            h.update(f.read_bytes())
        _CODE_HASH = h.hexdigest()[:16]
    return _CODE_HASH


def cache_dir() -> Path:
    """``$PCBEM_CACHE_DIR/datasheets`` (default ``~/.cache/pcb-em-sim/datasheets``)."""
    base = os.environ.get("PCBEM_CACHE_DIR") or str(Path.home() / ".cache" / "pcb-em-sim")
    return Path(base).expanduser() / "datasheets"


def extract_cached(pdf: Path, board_values, use_cache: bool = True) -> FileResult:
    """:func:`extract_file` with a content-addressed cache (PDF sha256 + extractor code hash).

    The cached extraction is board-independent; the part/variant choice for the board is redone each time.
    """
    if not use_cache or os.environ.get("PCBEM_NO_CACHE"):
        return extract_file(pdf, board_values)
    t0 = time.perf_counter()
    path = cache_dir() / f"{_sha256(pdf)}-{_code_hash()}.pickle"
    res = None
    if path.exists():
        try:
            with open(path, "rb") as f:
                res = pickle.load(f)
            res.path = Path(pdf)
            res.cached = True
            res.seconds = time.perf_counter() - t0
        except Exception:  # noqa: BLE001 - a broken cache entry is just re-extracted
            res = None
    if res is None:
        res = extract_file(pdf, None)
        res.layouts = {}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".tmp{os.getpid()}")
            with open(tmp, "wb") as f:
                pickle.dump(res, f, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp, path)
        except OSError:
            pass
    info = res.info
    info.primary, info.generic, info.board_refs, info.source = "", "", [], ""
    choose_primary(info, Path(pdf).stem, board_values)
    for p in res.pins:
        p["part"] = info.primary
    return res


def extract_datasheets(inputs: Iterable[str | Path], board=None, overrides: str | Path | None = None,
                       threshold: float = DEFAULT_THRESHOLD, llm: bool | None = None, llm_client=None,
                       progress=None, use_cache: bool = True) -> dict:
    """Extract every PDF in ``inputs`` and return the ``pcbem.datasheet_values/1`` document.

    ``board`` is a path or a loaded :class:`~pcb_em_sim.board.model.Board`; when given, each datasheet's part is
    matched to the board's footprint values (variant selection) and board ICs without a datasheet are listed
    as assumptions. ``llm=None`` runs the optional Anthropic layer only if ``ANTHROPIC_API_KEY`` is set (or a
    client is passed). ``progress(msg)`` receives one line per file. ``use_cache=False`` re-parses every PDF
    (the cache is also skipped when the LLM layer runs, which needs the page layouts).
    """
    from .llm import llm_enabled, model_name, propose

    t0 = time.perf_counter()
    pdfs = find_pdfs(inputs)
    board_obj = None
    if board is not None:
        if isinstance(board, (str, Path)):
            from ..board import load_board
            board_obj = load_board(board)
        else:
            board_obj = board
    bvalues = board_parts(board_obj) if board_obj is not None else None
    use_llm = (llm_enabled() or llm_client is not None) if llm is None else bool(llm)
    ov = read_overrides(overrides) if overrides else []

    files, values, sections, pins, llm_logs = [], [], [], [], []
    matched_refs: set[str] = set()
    for pdf in pdfs:
        res = extract_file(pdf, bvalues, keep_layouts=True) if use_llm else extract_cached(pdf, bvalues, use_cache)
        if use_llm:
            found = sorted({c.parameter for c in res.candidates
                            if not c.tags or any(res.info.applies(t, res.info.primary) for t in c.tags)})
            extra, log = propose(res, found, client=llm_client)
            for k, c in enumerate(extra):
                c.key = len(res.candidates) + k
            res.candidates.extend(extra)
            llm_logs.append(log)
            res.layouts = {}
        vals = select(res, threshold)
        files.append(file_record(res))
        values.extend(vals)
        sections.extend(section_records(res))
        pins.extend(res.pins)
        matched_refs |= {b["ref"] for b in res.info.board_refs}
        if progress:
            sel = [v for v in vals if v["role"] == "selected"]
            how = "cached" if getattr(res, "cached", False) else f"{res.seconds:.1f} s"
            progress(f"{res.name}: {res.info.primary} ({res.pages} pages, {how}): {len(sel)} parameters, "
                     f"{len(vals)} values, {sum(v['status'] == 'needs_review' for v in sel)} to review")
    override_log = apply_overrides(values, ov, PARAM_UNITS) if ov else []

    assumptions: list[dict] = []
    parts_without: list[dict] = []
    supplied = {(v["part"], v["parameter"]) for v in values if v.get("method") == "user"}
    if board_obj is not None:
        assumptions, parts_without = missing_datasheet_assumptions(board_obj, matched_refs, supplied)
    defaults = [{"file": None, "part": a["part"], "ref": a["ref"], "parameter": a["parameter"], "value": a["value"],
                 "unit": a["unit"], "kind": "no_datasheet", "part_class": "switching", "reason": a["reason"]}
                for a in assumptions if a.get("parameter")]
    for d in missing_value_defaults(files, values):
        defaults.append(d)
        assumptions.append({"field": f"{d['part']}: {d['parameter']}", "value": d["value"], "unit": d["unit"],
                            "category": "datasheet", "ref": d["ref"], "part": d["part"], "parameter": d["parameter"],
                            "reason": f"default {d['parameter']} used: {d['reason']}. Replace it in "
                                      f"datasheet_overrides.yaml (status: overridden) if known."})
    for v in values:
        if v["role"] == "selected" and v["status"] == "needs_review":
            assumptions.append({
                "field": f"{v['part']} {v['parameter']}", "value": v["value"], "unit": v["unit"],
                "category": "datasheet", "ref": None, "part": v["part"], "parameter": v["parameter"],
                "reason": f"low-confidence datasheet value ({v['confidence']:.2f} < {threshold:g}, {v['method']}, "
                          f"{v['file']} p.{v['page']}): confirm or override it in datasheet_overrides.yaml"})
    sel = [v for v in values if v["role"] == "selected"]
    doc = {
        "schema": SCHEMA,
        "tool": {"name": "pcb-em-sim", "version": __version__, "extractor": _versions()},
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "threshold": threshold,
        "board": ({"path": str(board) if isinstance(board, (str, Path)) else getattr(board_obj.source, "path", None),
                   "matched": [{"ref": b["ref"], "value": b["value"], "file": f["file"], "part": f["part"]}
                               for f in files for b in f["board_refs"]]} if board_obj is not None else None),
        "files": files,
        "values": values,
        "sections": sections,
        "pins": pins,
        "assumptions": assumptions,
        "parts_without_datasheet": parts_without,
        "defaults": defaults,
        "board_pins": board_pin_map(board_obj, files, pins) if board_obj is not None else [],
        "overrides": {"file": str(overrides) if overrides else None, "applied": override_log},
        "llm": {"enabled": use_llm, "model": model_name() if use_llm else None, "files": llm_logs,
                "note": None if use_llm else "ANTHROPIC_API_KEY not set: deterministic extraction only"},
        "summary": {"files": len(files), "values": len(values), "selected": len(sel),
                    "accepted": sum(v["status"] == "accepted" for v in sel),
                    "needs_review": sum(v["status"] == "needs_review" for v in sel),
                    "confirmed": sum(v["status"] == "confirmed" for v in sel),
                    "overridden": sum(v["status"] == "overridden" for v in sel),
                    "sections": len(sections), "pins": len(pins), "seconds": round(time.perf_counter() - t0, 2)},
    }
    return doc


def _versions() -> dict:
    out = {}
    for mod in ("pdfplumber", "pdfminer"):
        try:
            m = __import__(mod)
            out[mod] = getattr(m, "__version__", "?")
        except ImportError:  # pragma: no cover
            out[mod] = None
    return out


def write_outputs(doc: dict, out_dir: str | Path | None = None, json_path: str | Path | None = None) -> dict:
    """Write ``datasheet_values.json`` and ``datasheet_overrides.yaml`` to ``out_dir`` (and ``json_path``)."""
    written = {}
    text = json.dumps(doc, indent=1, ensure_ascii=False)
    if out_dir is not None:
        d = Path(out_dir)
        d.mkdir(parents=True, exist_ok=True)
        (d / "datasheet_values.json").write_text(text, encoding="utf-8")
        written["values"] = str(d / "datasheet_values.json")
        n = write_overrides(d / "datasheet_overrides.yaml", doc["values"], doc["threshold"], doc.get("defaults"))
        written["overrides"] = str(d / "datasheet_overrides.yaml")
        written["needs_review"] = n
    if json_path is not None:
        p = Path(json_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        written["json"] = str(p)
    return written


def load_values(path: str | Path) -> dict:
    """Read a ``datasheet_values.json`` back (schema checked)."""
    p = Path(path)
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise InputFileError(p, f"cannot read datasheet values ({e})") from e
    if doc.get("schema") != SCHEMA:
        raise InputFileError(p, f"schema is {doc.get('schema')!r}, expected {SCHEMA!r}")
    return doc


def selected_values(doc: dict, part: str | None = None) -> dict[str, dict]:
    """``{parameter: value record}`` of the selected values (optionally of one part), for the analyses."""
    out = {}
    for v in doc.get("values", []):
        if v.get("role") == "selected" and (part is None or v.get("part") == part):
            out.setdefault(v["parameter"], v)
    return out
