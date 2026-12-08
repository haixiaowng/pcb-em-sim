"""Local web UI backend: ``pcb-em-sim ui [--port N] [--runs DIR] [--no-browser]``.

A FastAPI (Starlette) app served by uvicorn on 127.0.0.1 only. It never computes physics: uploads are imported
with the same board / datasheet code as the CLI, runs are ``pcb-em-sim analyse`` (and ``benchmarks``,
``verify``, ``export-reference``) child processes writing ordinary run folders under ``--runs``, and every number
the browser shows is read from those folders' JSON files. The frontend (``ui/static``) is plain ES modules with
no build step and no external requests.

Layout of the runs folder::

    RUNS/<run_id>/            run folders (CLI- or UI-written; one per analyse run)
    RUNS/benchmarks/          benchmarks_<time>.json (+ .log) written by the run-benchmarks button
    RUNS/.ui/uploads/<id>/    uploaded inputs (board, datasheets, stackup.yaml, overrides, thresholds)
    RUNS/.ui/jobs/            stdout of child processes, verify / export outputs
"""
from __future__ import annotations

import html
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI, File, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .. import __version__
from ..errors import InputFileError, PcbEmError

STATIC = Path(__file__).with_name("static")
LOOPBACK = ("127.0.0.1", "localhost", "::1")

# upload rules (client and server use the same table; the client copy is in static/app.js)
UPLOAD_RULES = {
    ".kicad_pcb": ("board", 200 << 20),
    ".zip": ("board", 500 << 20),
    ".gbrjob": ("gbrjob", 5 << 20),
    ".yaml": ("stackup", 1 << 20),
    ".yml": ("stackup", 1 << 20),
    ".pdf": ("datasheet", 100 << 20),
}
ANALYSES = ["dc", "loops", "clearance", "impedance", "acr", "thermal", "pdn"]   # thermal, pdn: J10 nice-to-haves
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+\-]{0,200}$")


def _ext(name: str) -> str:
    n = name.lower()
    return ".kicad_pcb" if n.endswith(".kicad_pcb") else Path(n).suffix


def _safe_name(name: str) -> str:
    base = Path(name.replace("\\", "/")).name
    base = re.sub(r"[^A-Za-z0-9._+\-() ]", "_", base).strip() or "file"
    return base[:180]


def _err_text(e: BaseException, names: dict[str, str] | None = None) -> str:
    """A user error with server paths replaced by the uploaded file names."""
    if isinstance(e, InputFileError):
        txt = str(e)
    elif isinstance(e, PcbEmError):
        txt = str(e)
    else:
        txt = f"{type(e).__name__}: {e}"
    for full, short in (names or {}).items():
        txt = txt.replace(full, short)
    return txt


def _read_json(p: Path) -> Any:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError):
        return False
    return True


class State:
    """Server state: runs folder, child processes, caches."""

    def __init__(self, runs: Path):
        self.runs = runs.resolve()
        self.runs.mkdir(parents=True, exist_ok=True)
        self.ui = self.runs / ".ui"
        (self.ui / "uploads").mkdir(parents=True, exist_ok=True)
        (self.ui / "jobs").mkdir(parents=True, exist_ok=True)
        (self.runs / "benchmarks").mkdir(exist_ok=True)
        self.procs: dict[str, subprocess.Popen] = {}
        self.cancelled: set[str] = set()
        self.bench: dict[str, Any] = {}
        self.lock = threading.Lock()
        self.scene_cache: dict[str, tuple[float, bytes]] = {}

    # ---- runs -----------------------------------------------------------------------------------
    def run_dir(self, run_id: str) -> Path:
        if not RUN_ID_RE.match(run_id) or run_id.startswith("."):
            raise KeyError(run_id)
        p = self.runs / run_id
        if not (p / "manifest.json").exists() and run_id not in self.procs:
            raise KeyError(run_id)
        return p

    def list_runs(self) -> list[dict]:
        out = []
        for m in self.runs.glob("*/manifest.json"):
            if m.parent.name.startswith("."):
                continue
            d = _read_json(m)
            if not isinstance(d, dict):
                continue
            out.append(self.run_row(m.parent, d))
        for rid, p in self.procs.items():         # started but no manifest yet
            if not (self.runs / rid / "manifest.json").exists():
                out.append({"run_id": rid, "status": "queued" if p.poll() is None else "failed", "board": "",
                            "created": None, "profile": None, "analyses": [], "wall_time_s": None})
        out.sort(key=lambda r: r.get("created") or "", reverse=True)
        return out

    def run_row(self, path: Path, man: dict) -> dict:
        st = man.get("status")
        live = path.name in self.procs and self.procs[path.name].poll() is None
        if st in ("running", "queued") and not live and not _pid_alive(man.get("pid")):
            st = "stale"          # the process is gone without finishing the manifest
        settings = man.get("settings") or {}
        res = path / "results.json"
        n_find = None
        if res.exists() and st == "done":
            n_find = self._findings_count(res)
        parent = settings.get("ui_parent") or (path.name.split("__refine")[0] if "__refine" in path.name else None)
        return {"run_id": man.get("run_id") or path.name, "board": (man.get("board") or {}).get("name"),
                "board_path": (man.get("board") or {}).get("path"), "created": man.get("created"),
                "finished": man.get("finished"), "status": st, "profile": settings.get("profile"),
                "analyses": settings.get("analyses") or [], "refine": settings.get("refine") or [],
                "wall_time_s": man.get("wall_time_s"), "error": man.get("error"), "n_findings": n_find,
                "current_step": man.get("current_step"), "tool_version": man.get("tool_version"),
                "size_mm": [round(v * 1e3, 2) for v in ((man.get("board") or {}).get("size_m") or [])],
                "n_copper_layers": (man.get("board") or {}).get("n_copper_layers"), "parent": parent,
                "has_report": (path / "report.html").exists(), "machine": man.get("machine")}

    _fcache: dict[str, tuple[float, int]] = {}

    def _findings_count(self, res: Path) -> int | None:
        k = str(res)
        mt = res.stat().st_mtime
        c = self._fcache.get(k)
        if c and c[0] == mt:
            return c[1]
        d = _read_json(res)
        n = len(d.get("findings") or []) if isinstance(d, dict) else None
        self._fcache[k] = (mt, n)
        return n

    def new_run_id(self, board_name: str, suffix: str = "") -> str:
        base = re.sub(r"[^A-Za-z0-9._+\-]", "_", board_name)[:80] or "board"
        rid = f"{base}_{datetime.now().strftime('%Y%m%d-%H%M%S')}{suffix}"
        k = 2
        while (self.runs / rid).exists() or rid in self.procs:
            rid = f"{base}_{datetime.now().strftime('%Y%m%d-%H%M%S')}{suffix}-{k}"
            k += 1
        return rid

    def spawn(self, key: str, args: list[str], log_name: str) -> subprocess.Popen:
        """Start ``python -m pcb_em_sim ARGS`` in its own process group (so cancel reaches its workers)."""
        logf = open(self.ui / "jobs" / log_name, "w", encoding="utf-8")
        env = dict(os.environ, PCBEM_QUIET="1", PYTHONUNBUFFERED="1")
        p = subprocess.Popen([sys.executable, "-m", "pcb_em_sim", *args], stdout=logf, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, start_new_session=True, env=env, cwd=os.getcwd())
        logf.close()
        with self.lock:
            self.procs[key] = p
        return p

    def cancel(self, run_id: str) -> dict:
        """SIGTERM the analyse process (it writes status ``cancelled``), then its process group; if the manifest
        still says running after the process is gone, mark it cancelled here so the folder is never stuck."""
        path = self.runs / run_id
        man = _read_json(path / "manifest.json") or {}
        p = self.procs.get(run_id)
        pid = p.pid if p is not None else man.get("pid")
        if p is not None and p.poll() is not None:
            pid = None
        if not pid or not _pid_alive(pid):
            if man.get("status") in ("running", "queued"):
                self._mark_cancelled(path, man)
            return {"ok": True, "status": "cancelled"}
        self.cancelled.add(run_id)
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass

        def reap():
            t0 = time.time()
            while time.time() - t0 < 20:
                if (p.poll() is not None) if p is not None else not _pid_alive(pid):
                    break
                time.sleep(0.2)
            try:                                    # any worker left in the group
                pg = os.getpgid(pid) if _pid_alive(pid) else None
            except OSError:
                pg = None
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    if p is not None:
                        os.killpg(p.pid, sig)       # session leader: pgid == pid
                    elif pg:
                        os.killpg(pg, sig)
                except OSError:
                    break
                time.sleep(1.0)
            if p is not None:
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            m2 = _read_json(path / "manifest.json") or {}
            if m2.get("status") in ("running", "queued"):
                self._mark_cancelled(path, m2)
        threading.Thread(target=reap, daemon=True).start()
        return {"ok": True, "status": "cancelling"}

    @staticmethod
    def _mark_cancelled(path: Path, man: dict) -> None:
        from ..analysis.runfolder import atomic_write_json, now_iso
        man["status"] = "cancelled"
        man["error"] = man.get("error") or "cancelled from the UI (process ended before writing its status)"
        man["finished"] = now_iso()
        man["current_step"] = None
        for s in man.get("steps") or []:
            if s.get("status") in ("pending", "running"):
                s["status"] = "cancelled"
        if path.exists():
            atomic_write_json(path / "manifest.json", man)

    # ---- scene ----------------------------------------------------------------------------------
    def scene(self, geo_path: Path) -> bytes:
        from .scene import build_scene
        mt = geo_path.stat().st_mtime
        k = str(geo_path)
        c = self.scene_cache.get(k)
        if c and c[0] == mt:
            return c[1]
        blob = build_scene(json.loads(geo_path.read_text(encoding="utf-8")))
        with self.lock:
            if len(self.scene_cache) > 12:
                self.scene_cache.pop(next(iter(self.scene_cache)))
            self.scene_cache[k] = (mt, blob)
        return blob

    # ---- uploads --------------------------------------------------------------------------------
    def upload_dir(self, uid: str) -> Path:
        if not re.match(r"^[a-f0-9]{12}$", uid):
            raise KeyError(uid)
        p = self.ui / "uploads" / uid
        if not p.is_dir():
            raise KeyError(uid)
        return p

    # ---- benchmarks -----------------------------------------------------------------------------
    def latest_benchmarks(self) -> tuple[dict, str, Path | None]:
        cands = sorted((self.runs / "benchmarks").glob("benchmarks*.json"), key=lambda p: p.stat().st_mtime,
                       reverse=True)
        for c in cands:
            d = _read_json(c)
            if isinstance(d, dict) and d.get("rows"):
                return d, f"runs folder: benchmarks/{c.name}", c
        from ..verification import full_record, full_record_dir
        return full_record(), "packaged record of the last full benchmark run (docs/verification/benchmarks_full.json)", \
            full_record_dir() / "benchmarks_full.json"


# ------------------------------------------------------------------------------------------------
# upload processing (board import + datasheet extraction, same code as the CLI)
# ------------------------------------------------------------------------------------------------
def process_upload(st: State, uid: str) -> dict:
    """Import the board of upload ``uid`` (with its stackup.yaml), write board.json / geometry.json and extract
    the datasheets. Returns the document the upload page shows."""
    from ..board import load_board
    from ..board.export import board_geometry, board_summary, write_json
    d = st.upload_dir(uid)
    meta = _read_json(d / "upload.json") or {}
    names = {str(d / "board"): "", str((d / "board").resolve()): ""}
    board_path = Path(meta["board"]) if meta.get("board") else None
    stackup = d / "stackup.yaml" if (d / "stackup.yaml").exists() else None
    out: dict[str, Any] = {"upload_id": uid, "files": meta.get("files", []), "warnings": [], "errors": []}
    if board_path is None:
        out["errors"].append("no board file in the upload (.kicad_pcb, or a .zip of Gerber + Excellon files)")
        return out
    t0 = time.perf_counter()
    try:
        board = load_board(board_path, stackup=stackup, workdir=d / "extract" if board_path.suffix == ".zip" else None)
    except Exception as e:  # noqa: BLE001  (a bad file must never take the server down)
        msg = _err_text(e)
        for full in sorted({str(board_path), str(board_path.resolve()), str(d / "board") + "/",
                            str((d / "board").resolve()) + "/", str(d) + "/", str(d.resolve()) + "/",
                            str(stackup) if stackup else "\0"}, key=len, reverse=True):
            msg = msg.replace(full, "" if full.endswith("/") else Path(full).name)
        out["errors"].append(msg)
        return out
    finally:
        shutil.rmtree(d / "extract", ignore_errors=True)
    s = board_summary(board)
    s["import_time_s"] = round(time.perf_counter() - t0, 3)
    write_json(s, d / "board.json")
    write_json(board_geometry(board, lod="ui", encoding="flat"), d / "geometry.json")
    out["summary"] = s
    pdfs = sorted((d / "datasheets").glob("*.pdf"))
    if pdfs:
        from ..datasheets.api import extract_datasheets
        try:
            ov = d / "datasheet_overrides_user.yaml"
            doc = extract_datasheets(pdfs, board=board, overrides=ov if ov.exists() else None, llm=False)
            write_json(doc, d / "datasheet_values.json")
            out["datasheets"] = _datasheet_view(doc)
        except Exception as e:  # noqa: BLE001
            out["errors"].append(f"datasheets: {_err_text(e)}")
    meta["imported"] = True
    meta["board_name"] = s.get("name")
    (d / "upload.json").write_text(json.dumps(meta, indent=1))
    out["has_stackup_yaml"] = stackup is not None
    out["has_overrides"] = (d / "datasheet_overrides_user.yaml").exists()
    out["has_thresholds"] = (d / "thresholds.yaml").exists()
    return out


def _datasheet_view(doc: dict) -> dict:
    sel = [v for v in doc.get("values") or [] if v.get("role", "selected") == "selected"]
    keep = ("part", "parameter", "value", "unit", "file", "page", "text", "confidence", "method", "status",
            "original_value", "column", "notes", "variant", "override_note")
    return {"threshold": doc.get("threshold"), "files": [{k: f.get(k) for k in ("file", "part", "pages", "family",
                                                                                 "board_refs", "title")}
                                                         for f in doc.get("files") or []],
            "values": [{k: v.get(k) for k in keep} for v in sel],
            "defaults": doc.get("defaults") or [], "parts_without_datasheet": doc.get("parts_without_datasheet") or [],
            "assumptions": doc.get("assumptions") or []}


def write_stackup_yaml(path: Path, board_json: dict, edits: dict[str, dict]) -> None:
    """``stackup.yaml`` with every layer of the board in order and only the edited values (the others keep their
    file / default source, see :func:`pcb_em_sim.board.stackup.apply_user_stackup`)."""
    layers = []
    for L in board_json["stackup"]:
        if L["type"] not in ("copper", "dielectric"):
            continue
        row = {"name": L["name"], "type": L["type"]}
        for k, v in (edits.get(L["name"]) or {}).items():
            if k not in ("thickness_m", "er", "loss_tangent", "material"):
                raise PcbEmError(f"stackup: {k} cannot be edited")
            if k == "material":
                row[k] = str(v)
                continue
            fv = float(v)
            if not (fv > 0) or (k == "thickness_m" and fv > 0.02) or (k == "er" and not 1 <= fv <= 100) or \
                    (k == "loss_tangent" and fv > 1):
                raise PcbEmError(f"stackup layer {L['name']}: {k} = {v} is out of range")
            if k == "er" and L["type"] == "copper":
                continue
            row[k] = fv
        layers.append(row)
    doc = {"layers": layers}
    path.write_text("# written by the pcb-em-sim UI: edited values only (others keep their source)\n"
                    + yaml.safe_dump(doc, sort_keys=False))


def write_overrides_yaml(path: Path, rows: list[dict]) -> int:
    entries = []
    for r in rows:
        status = r.get("status")
        if status not in ("confirmed", "overridden"):
            continue
        val = r["value"]
        if isinstance(val, str):
            try:
                val = float(val)
            except ValueError:
                val = val.strip()            # "650 kHz": parsed with its unit by datasheets.overrides
                if not val:
                    raise ValueError(f"{r['part']} {r['parameter']}: empty override value")
        else:
            val = float(val)
        e = {"part": r["part"], "parameter": r["parameter"], "value": val, "unit": r.get("unit") or "",
             "status": status}
        if r.get("file"):
            e = {"file": r["file"], **e}
        entries.append(e)
    path.write_text("# written by the pcb-em-sim UI (confirmed / overridden datasheet values)\n"
                    + yaml.safe_dump({"overrides": entries}, sort_keys=False))
    return len(entries)


# ------------------------------------------------------------------------------------------------
# app
# ------------------------------------------------------------------------------------------------
LOCAL_NAMES = {"127.0.0.1", "localhost", "::1", "testserver"}   # testserver: Starlette's TestClient


def _host_name(hostport: str) -> str:
    """'127.0.0.1:8765' -> '127.0.0.1', '[::1]:8765' -> '::1', 'localhost' -> 'localhost' (lower case)."""
    h = hostport.strip().split("/", 1)[0].lower()
    if h.startswith("["):
        return h[1:].split("]", 1)[0]
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


def create_app(runs: Path):
    st = State(runs)
    app = FastAPI(title="pcb-em-sim UI", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.st = st

    def ok(**kw) -> JSONResponse:
        return JSONResponse({"ok": True, **kw})

    def bad(msg: str, **kw) -> JSONResponse:
        # user errors answer 200 + ok:false so the browser logs no failed-resource console error
        return JSONResponse({"ok": False, "error": msg, **kw})

    @app.middleware("http")
    async def loopback_only(request: Request, call_next):
        host = (request.client.host if request.client else "") or ""
        if host not in LOOPBACK and host != "testclient":
            return Response("loopback only", status_code=403)
        # DNS rebinding: a page on evil.example resolved to 127.0.0.1 still sends Host: evil.example
        if _host_name(request.headers.get("host", "")) not in LOCAL_NAMES:
            return Response("unexpected Host header (the UI answers only to 127.0.0.1 / localhost)", status_code=403)
        # cross-site requests that change state (upload, run, cancel, refine, ...) from another site's page
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin and origin != "null" and _host_name(origin.split("://", 1)[-1]) not in LOCAL_NAMES:
                return Response("cross-site request refused", status_code=403)
            if origin == "null" or request.headers.get("sec-fetch-site") == "cross-site":
                return Response("cross-site request refused", status_code=403)
        resp = await call_next(request)
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cache-Control"] = "no-store" if request.url.path.startswith("/api/") else "no-cache"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    @app.get("/", response_class=HTMLResponse)
    def index():
        return HTMLResponse((STATIC / "index.html").read_text(encoding="utf-8"))

    @app.get("/favicon.ico")
    def favicon():
        return FileResponse(STATIC / "favicon.svg", media_type="image/svg+xml")

    app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")

    @app.get("/api/info")
    def info():
        from ..env import machine_info
        return ok(version=__version__, runs=str(st.runs), analyses=ANALYSES, machine=machine_info(),
                  upload_rules={k: {"kind": v[0], "max_bytes": v[1]} for k, v in UPLOAD_RULES.items()})

    # ---- uploads ---------------------------------------------------------------------------------
    @app.post("/api/upload")
    def upload(files: list[UploadFile] = File(...), upload_id: str | None = None):
        errors, kept = [], []
        for f in files:
            name = _safe_name(f.filename or "file")
            ext = _ext(name)
            if ext not in UPLOAD_RULES:
                errors.append(f"{name}: unsupported file type '{ext or '(none)'}' - upload a .kicad_pcb, a .zip of "
                              f"Gerber + Excellon files (optional .gbrjob), a stackup.yaml or datasheet PDFs")
                continue
            kept.append((f, name, ext))
        boards = [k for k in kept if UPLOAD_RULES[k[2]][0] == "board"]
        if len(boards) > 1:
            errors.append(f"{', '.join(b[1] for b in boards)}: more than one board in one upload - upload one "
                          f".kicad_pcb or one Gerber zip")
        if errors:
            return bad("; ".join(errors), errors=errors)
        if not kept:
            return bad("no files")
        # new upload when a board is included, else add to the given upload (e.g. datasheets afterwards)
        if boards or not upload_id:
            uid = uuid.uuid4().hex[:12]
            d = st.ui / "uploads" / uid
            d.mkdir(parents=True)
            meta = {"upload_id": uid, "created": datetime.now().isoformat(timespec="seconds"), "files": [],
                    "board": None}
        else:
            try:
                d = st.upload_dir(upload_id)
            except KeyError:
                return bad(f"upload {upload_id} not found - upload the board again")
            uid = upload_id
            meta = _read_json(d / "upload.json") or {"files": []}
        for f, name, ext in kept:
            kind, limit = UPLOAD_RULES[ext]
            sub = {"board": "board", "gbrjob": "board", "stackup": ".", "datasheet": "datasheets"}[kind]
            target = (d / sub / ("stackup.yaml" if kind == "stackup" else name)).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            n = 0
            with open(target, "wb") as out:
                while True:
                    chunk = f.file.read(1 << 20)
                    if not chunk:
                        break
                    n += len(chunk)
                    if n > limit:
                        out.close()
                        target.unlink(missing_ok=True)
                        return bad(f"{name}: file is larger than the {limit >> 20} MB limit for {ext} files")
                    out.write(chunk)
            if n == 0:
                target.unlink(missing_ok=True)
                return bad(f"{name}: file is empty")
            if kind == "datasheet":
                with open(target, "rb") as fh:
                    if not fh.read(5).startswith(b"%PDF"):
                        target.unlink(missing_ok=True)
                        return bad(f"{name}: not a PDF file (no %PDF header)")
            if kind == "board" and ext == ".zip":
                if not zipfile.is_zipfile(target):
                    return bad(f"{name}: not a valid zip archive")
                from ..board.safezip import extract_zip
                try:                          # validate (traversal, links, sizes, ratio) before the import
                    tmp = d / "zipcheck"
                    extract_zip(target, tmp)
                except InputFileError as e:
                    target.unlink(missing_ok=True)
                    return bad(f"{name}: {e.message}" + (f" ({e.hint})" if e.hint else ""))
                finally:
                    shutil.rmtree(d / "zipcheck", ignore_errors=True)
            if kind == "board":
                meta["board"] = str(target)
            meta["files"] = [x for x in meta["files"] if x["name"] != name] + [{"name": name, "kind": kind, "bytes": n}]
        # a .gbrjob next to a zip: unpack the zip into board/ so the loader sees both
        bpath = Path(meta["board"]) if meta.get("board") else None
        if bpath and bpath.suffix == ".zip" and list((d / "board").glob("*.gbrjob")):
            from ..board.safezip import extract_zip
            gdir = d / "board" / "gerbers"
            extract_zip(bpath, gdir)
            for j in (d / "board").glob("*.gbrjob"):
                shutil.copy2(j, gdir / j.name)
            meta["board"] = str(gdir)
        (d / "upload.json").write_text(json.dumps(meta, indent=1))
        res = process_upload(st, uid)
        if res["errors"] and "summary" not in res:
            return bad("; ".join(res["errors"]), **res)
        return ok(**res)

    @app.get("/api/uploads/{uid}")
    def get_upload(uid: str):
        try:
            d = st.upload_dir(uid)
        except KeyError:
            return bad("upload not found")
        s = _read_json(d / "board.json")
        dv = _read_json(d / "datasheet_values.json")
        return ok(upload_id=uid, summary=s, datasheets=_datasheet_view(dv) if dv else None,
                  files=(_read_json(d / "upload.json") or {}).get("files", []))

    @app.get("/api/uploads/{uid}/scene")
    def upload_scene(uid: str):
        try:
            d = st.upload_dir(uid)
        except KeyError:
            return bad("upload not found")
        return Response(st.scene(d / "geometry.json"), media_type="application/octet-stream")

    @app.get("/api/uploads/{uid}/pdf/{name}")
    def upload_pdf(uid: str, name: str):
        try:
            d = st.upload_dir(uid)
        except KeyError:
            return bad("upload not found")
        p = (d / "datasheets" / _safe_name(name))
        if not p.exists():
            return bad("file not found")
        return FileResponse(p, media_type="application/pdf", headers={"Content-Disposition": f"inline; filename=\"{p.name}\""})

    @app.post("/api/uploads/{uid}/stackup")
    async def save_stackup(uid: str, request: Request):
        try:
            d = st.upload_dir(uid)
        except KeyError:
            return bad("upload not found")
        body = await request.json()
        bj = _read_json(d / "board.json")
        edits = body.get("edits") or {}
        try:
            if not edits:
                (d / "stackup.yaml").unlink(missing_ok=True)
            else:
                write_stackup_yaml(d / "stackup.yaml", bj, edits)
        except (PcbEmError, ValueError, TypeError) as e:
            return bad(str(e))
        res = process_upload(st, uid)
        if res["errors"] and "summary" not in res:
            return bad("; ".join(res["errors"]), **res)
        return ok(**res)

    @app.post("/api/uploads/{uid}/overrides")
    async def save_overrides(uid: str, request: Request):
        try:
            d = st.upload_dir(uid)
        except KeyError:
            return bad("upload not found")
        body = await request.json()
        try:
            n = write_overrides_yaml(d / "datasheet_overrides_user.yaml", body.get("rows") or [])
        except (KeyError, ValueError, TypeError) as e:
            return bad(f"overrides: {e}")
        if n == 0:
            (d / "datasheet_overrides_user.yaml").unlink(missing_ok=True)
        res = process_upload(st, uid)
        return ok(n=n, **res)

    @app.get("/api/thresholds")
    def thresholds():
        from ..config import load_thresholds
        th, _de, _ = load_thresholds()
        return ok(thresholds=th)

    @app.post("/api/uploads/{uid}/thresholds")
    async def save_thresholds(uid: str, request: Request):
        from ..config import load_thresholds
        try:
            d = st.upload_dir(uid)
        except KeyError:
            return bad("upload not found")
        body = await request.json()
        vals = body.get("values") or {}
        th, _de, _ = load_thresholds()
        clean = {}
        for k, v in vals.items():
            if k not in th:
                return bad(f"unknown threshold {k}")
            try:
                fv = float(v)
            except (TypeError, ValueError):
                return bad(f"threshold {k}: {v!r} is not a number")
            if fv != th[k]["value"]:
                clean[k] = fv
        p = d / "thresholds.yaml"
        if clean:
            p.write_text("# written by the pcb-em-sim UI\n" + yaml.safe_dump({"thresholds": clean}, sort_keys=False))
            try:
                load_thresholds(p)
            except PcbEmError as e:
                p.unlink(missing_ok=True)
                return bad(str(e))
        else:
            p.unlink(missing_ok=True)
        return ok(n=len(clean))

    # ---- runs ------------------------------------------------------------------------------------
    @app.get("/api/runs")
    def runs_list():
        return ok(runs=st.list_runs(), runs_dir=str(st.runs))

    @app.post("/api/runs")
    async def start_run(request: Request):
        body = await request.json()
        uid = body.get("upload_id")
        try:
            d = st.upload_dir(uid or "")
        except KeyError:
            return bad("upload the board first")
        meta = _read_json(d / "upload.json") or {}
        if not meta.get("board") or not (d / "board.json").exists():
            return bad("the upload has no imported board")
        profile = body.get("profile") or "smoke"
        if profile not in ("smoke", "full"):
            return bad(f"profile {profile!r}: choose smoke or full")
        an = [a for a in (body.get("analyses") or ANALYSES) if a in ANALYSES]
        if not an:
            return bad("choose at least one analysis")
        rid = st.new_run_id(meta.get("board_name") or Path(meta["board"]).stem)
        args = ["analyse", meta["board"], "--out", str(st.runs / rid), "--profile", profile, "--analyses", ",".join(an)]
        if (d / "datasheets").is_dir() and list((d / "datasheets").glob("*.pdf")):
            args += ["--datasheets", str(d / "datasheets")]
        for opt, fn in (("--stackup", "stackup.yaml"), ("--overrides", "datasheet_overrides_user.yaml"),
                        ("--thresholds", "thresholds.yaml")):
            if (d / fn).exists():
                args += [opt, str(d / fn)]
        for r in body.get("refine") or []:
            args += ["--refine", str(r)]
        proc = st.spawn(rid, args, f"{rid}.out")
        # wait (briefly) for the run's manifest so the page can show the planned steps at once
        man = None
        t0 = time.time()
        while time.time() - t0 < 15 and proc.poll() is None:
            man = _read_json(st.runs / rid / "manifest.json")
            if man and man.get("steps"):
                break
            time.sleep(0.1)
        return ok(run_id=rid, status=(man or {}).get("status", "queued"), steps=(man or {}).get("steps", []))

    def _run_or_404(run_id: str) -> Path | None:
        try:
            return st.run_dir(run_id)
        except KeyError:
            return None

    @app.get("/api/runs/{run_id}/status")
    def run_status(run_id: str, log_lines: int = 40):
        p = _run_or_404(run_id)
        if p is None:
            return bad(f"run {run_id} not found")
        man = _read_json(p / "manifest.json")
        proc = st.procs.get(run_id)
        exit_code = proc.poll() if proc else None
        if man is None:
            status = "queued" if exit_code is None else "failed"
            out = (st.ui / "jobs" / f"{run_id}.out")
            err = out.read_text(errors="replace")[-3000:] if out.exists() and exit_code is not None else None
            return ok(run_id=run_id, status=status, steps=[], log=[], error=err)
        row = st.run_row(p, man)
        log = []
        lp = p / "log.txt"
        if lp.exists():
            with open(lp, "rb") as fh:
                fh.seek(0, 2)
                size = fh.tell()
                fh.seek(max(0, size - 20000))
                log = fh.read().decode("utf-8", "replace").splitlines()[-log_lines:]
        err = man.get("error")
        if row["status"] in ("failed", "stale") and exit_code not in (None, 0):
            out = st.ui / "jobs" / f"{run_id}.out"
            if out.exists() and not err:
                err = out.read_text(errors="replace")[-3000:]
        return ok(run_id=run_id, status=row["status"], steps=man.get("steps") or [], log=log, error=err,
                  wall_time_s=man.get("wall_time_s"), current_step=man.get("current_step"),
                  created=man.get("created"), settings=man.get("settings"), exit_code=exit_code)

    @app.post("/api/runs/{run_id}/cancel")
    def run_cancel(run_id: str):
        p = _run_or_404(run_id)
        if p is None:
            return bad(f"run {run_id} not found")
        return JSONResponse(st.cancel(run_id))

    @app.get("/api/runs/{run_id}/manifest")
    def run_manifest(run_id: str):
        p = _run_or_404(run_id)
        if p is None:
            return bad(f"run {run_id} not found")
        return JSONResponse(_read_json(p / "manifest.json") or {})

    @app.get("/api/runs/{run_id}/results")
    def run_results(run_id: str):
        p = _run_or_404(run_id)
        if p is None or not (p / "results.json").exists():
            return bad(f"run {run_id} has no results.json")
        return FileResponse(p / "results.json", media_type="application/json")

    @app.get("/api/runs/{run_id}/board")
    def run_board(run_id: str):
        p = _run_or_404(run_id)
        if p is None or not (p / "board.json").exists():
            return bad(f"run {run_id} has no board.json")
        return FileResponse(p / "board.json", media_type="application/json")

    @app.get("/api/runs/{run_id}/datasheets")
    def run_datasheets(run_id: str):
        p = _run_or_404(run_id)
        if p is None or not (p / "datasheet_values.json").exists():
            return ok(datasheets=None)
        return ok(datasheets=_datasheet_view(_read_json(p / "datasheet_values.json") or {}))

    @app.get("/api/runs/{run_id}/scene")
    def run_scene(run_id: str):
        p = _run_or_404(run_id)
        if p is None or not (p / "geometry.json").exists():
            return bad(f"run {run_id} has no geometry.json")
        return Response(st.scene(p / "geometry.json"), media_type="application/octet-stream")

    @app.get("/api/runs/{run_id}/map/{map_id}")
    def run_map(run_id: str, map_id: str):
        p = _run_or_404(run_id)
        if p is None:
            return bad("run not found")
        res = _read_json(p / "results.json") or {}
        m = next((m for m in res.get("field_maps") or [] if m.get("id") == map_id), None)
        if m is None:
            return bad(f"field map {map_id} not in results.json")
        f = (p / m["file"]).resolve()
        if p.resolve() not in f.parents or not f.exists():
            return bad(f"field map file {m['file']} missing")
        return FileResponse(f, media_type="application/json")

    @app.get("/api/runs/{run_id}/pdf/{name}")
    def run_pdf(run_id: str, name: str):
        p = _run_or_404(run_id)
        if p is None:
            return bad("run not found")
        man = _read_json(p / "manifest.json") or {}
        for dsf in man.get("datasheets") or []:
            if dsf.get("file") == name and dsf.get("path") and Path(dsf["path"]).exists():
                return FileResponse(dsf["path"], media_type="application/pdf",
                                    headers={"Content-Disposition": f"inline; filename=\"{name}\""})
        return bad("datasheet not found")

    @app.get("/api/runs/{run_id}/report.html")
    def run_report(run_id: str, download: int = 1):
        p = _run_or_404(run_id)
        if p is None or not (p / "report.html").exists():
            return HTMLResponse("<p>This run has no report.html (not finished).</p>")
        h = {"Content-Disposition": f"attachment; filename=\"report_{run_id}.html\""} if download else {}
        return FileResponse(p / "report.html", media_type="text/html", headers=h)

    @app.get("/api/runs/{run_id}/zip")
    def run_zip(run_id: str):
        p = _run_or_404(run_id)
        if p is None:
            return bad("run not found")
        tmp = st.ui / "jobs" / f"zip_{uuid.uuid4().hex[:8]}.zip"
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=5) as z:
            for f in sorted(p.rglob("*")):
                if f.is_file() and not f.is_symlink():
                    z.write(f, f"{run_id}/{f.relative_to(p).as_posix()}")

        def stream():
            try:
                with open(tmp, "rb") as fh:
                    while True:
                        b = fh.read(1 << 20)
                        if not b:
                            break
                        yield b
            finally:
                tmp.unlink(missing_ok=True)
        return StreamingResponse(stream(), media_type="application/zip",
                                 headers={"Content-Disposition": f"attachment; filename=\"{run_id}.zip\"",
                                          "Content-Length": str(tmp.stat().st_size)})

    @app.post("/api/runs/{run_id}/refine")
    async def run_refine(run_id: str, request: Request):
        """Tier 2 on a region of a finished run: a child ``analyse --analyses loops --refine REGION`` run (same
        board, datasheets, stackup and overrides as the parent)."""
        p = _run_or_404(run_id)
        if p is None:
            return bad("run not found")
        body = await request.json()
        man = _read_json(p / "manifest.json") or {}
        board = (man.get("board") or {}).get("path")
        if not board or not Path(board).exists():
            return bad(f"the board file of run {run_id} is no longer at {board}")
        region = body.get("region_mm")
        if region:
            try:
                x0, y0, x1, y1 = (float(v) for v in region)
            except (TypeError, ValueError):
                return bad("region_mm must be [x0, y0, x1, y1] in mm")
            if abs(x1 - x0) < 0.5 or abs(y1 - y0) < 0.5:
                return bad("the region is smaller than 0.5 mm")
            spec = f"{min(x0, x1):.3f},{min(y0, y1):.3f},{max(x0, x1):.3f},{max(y0, y1):.3f}"
        elif body.get("finding_id"):
            res = _read_json(p / "results.json") or {}
            f = next((f for f in res.get("findings") or [] if f["id"] == body["finding_id"]), None)
            if f is None:
                return bad("finding not found")
            if f.get("tier2_refinable") is False:
                return bad(f.get("tier2_note") or "tier 2 has no hot loop to solve in this finding's region")
            rr = f.get("refine_region_mm")
            if rr:
                spec = rr if isinstance(rr, str) else ",".join(f"{v:.3f}" for v in rr)
            else:
                bb = (f.get("location") or {}).get("bbox_m")
                if not bb:
                    x, y = f["location"]["x_m"] * 1e3, f["location"]["y_m"] * 1e3
                    bb_mm = [x - 3, y - 3, x + 3, y + 3]
                else:
                    bb_mm = [v * 1e3 for v in bb]
                spec = ",".join(f"{v:.3f}" for v in bb_mm)
        else:
            return bad("give region_mm or finding_id")
        k = 1
        while (st.runs / f"{run_id}__refine{k}").exists() or f"{run_id}__refine{k}" in st.procs:
            k += 1
        rid = f"{run_id}__refine{k}"
        settings = man.get("settings") or {}
        args = ["analyse", str(Path(board).resolve()), "--out", str(st.runs / rid), "--profile", "smoke",
                "--analyses", "loops", "--refine", spec]
        # datasheets: the parent's absolute PDF paths (its settings may hold a path relative to the CLI's cwd)
        pdfs = [Path(x["path"]) for x in man.get("datasheets") or [] if x.get("path") and Path(x["path"]).is_file()]
        dirs = {q.parent for q in pdfs}
        if len(dirs) == 1:
            args += ["--datasheets", str(dirs.pop())]
        for opt, key in (("--stackup", "stackup"), ("--overrides", "overrides"), ("--thresholds", "thresholds")):
            v = settings.get(key)
            if v and Path(str(v)).is_file():
                args += [opt, str(Path(str(v)).resolve())]
        st.spawn(rid, args, f"{rid}.out")
        return ok(run_id=rid, region=spec)

    # ---- verification ----------------------------------------------------------------------------
    @app.get("/api/verification")
    def verification():
        doc, source, path = st.latest_benchmarks()
        rows = doc.get("rows") or []
        keep = ("benchmark", "quantity", "tool_value", "reference_value", "unit", "error_pct", "tolerance_pct",
                "status", "self_ref_ok", "reference_source", "tolerance_source", "convergence_note",
                "peak_location_error_mm", "location_tolerance_mm", "error_estimate_pct")
        slim = []
        for r in rows:
            s = {k: r.get(k) for k in keep}
            pv = r.get("provenance") or {}
            s["provenance"] = {k: pv.get(k) for k in ("tier", "method", "solver", "solver_version", "mesh", "dofs",
                                                      "frequency_hz", "boundary_conditions", "runtime_s")}
            slim.append(s)
        cases = [{"id": c.get("id"), "title": c.get("title"), "kind": c.get("kind"), "group": c.get("group")}
                 for c in doc.get("cases") or []]
        return ok(source=source, file=str(path) if path else None, created=doc.get("created"),
                  profile=doc.get("profile"), machine=doc.get("machine"), tool_version=doc.get("tool_version"),
                  wall_time_s=doc.get("wall_time_s"), summary=doc.get("summary"), rows=slim, cases=cases,
                  running=_bench_status(st))

    def _bench_status(st: State) -> dict | None:
        b = st.bench
        if not b:
            return None
        p = b["proc"]
        code = p.poll()
        log = []
        lp = Path(b["log"])
        if lp.exists():
            log = lp.read_text(errors="replace").splitlines()[-30:]
        return {"profile": b["profile"], "started": b["started"], "elapsed_s": round(time.time() - b["t0"], 1),
                "exit_code": code, "running": code is None, "log": log, "json": b["json"]}

    @app.post("/api/benchmarks")
    async def run_benchmarks(request: Request):
        body = await request.json()
        prof = body.get("profile", "quick")
        if prof not in ("quick", "full"):
            return bad("profile must be quick or full")
        if st.bench and st.bench["proc"].poll() is None:
            return bad("a benchmark run is already running")
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        j = st.runs / "benchmarks" / f"benchmarks_{prof}_{ts}.json"
        args = ["benchmarks", "--json", str(j), "--maps-dir", str(st.runs / "benchmarks" / f"maps_{ts}")]
        if prof == "quick":
            args.insert(1, "--quick")
        log = f"benchmarks_{ts}.log"
        p = st.spawn(f"bench_{ts}", args, log)
        st.bench = {"proc": p, "profile": prof, "started": datetime.now().isoformat(timespec="seconds"),
                    "t0": time.time(), "log": str(st.ui / "jobs" / log), "json": str(j)}
        return ok(status=_bench_status(st))

    @app.get("/api/benchmarks/status")
    def bench_status():
        return ok(status=_bench_status(st))

    @app.post("/api/benchmarks/cancel")
    def bench_cancel():
        if st.bench and st.bench["proc"].poll() is None:
            try:
                os.killpg(st.bench["proc"].pid, signal.SIGTERM)
            except OSError:
                pass
        return ok()

    @app.post("/api/verify")
    def verify_refs(files: list[UploadFile] = File(...)):
        """Reference CSV / COMSOL text exports -> ``pcb-em-sim verify --refs DIR --results <latest benchmarks>``."""
        ts = datetime.now().strftime("%Y%m%d-%H%M%S") + "_" + uuid.uuid4().hex[:4]
        d = st.ui / "jobs" / f"verify_{ts}"
        refs = d / "refs"
        refs.mkdir(parents=True)
        for f in files:
            name = _safe_name(f.filename or "ref")
            if _ext(name) not in (".csv", ".txt"):
                return bad(f"{name}: unsupported reference file type - upload <id>.csv / <id>_<field>.csv or the "
                           f"COMSOL plain-text exports <id>.txt / <id>_<field>.txt")
            data = f.file.read(50 << 20 + 1)
            if len(data) > 50 << 20:
                return bad(f"{name}: larger than 50 MB")
            (refs / name).write_bytes(data)
        _doc, _src, bpath = st.latest_benchmarks()
        out_json = d / "verify.json"
        cmd = [sys.executable, "-m", "pcb_em_sim", "verify", "--refs", str(refs), "--json", str(out_json), "-q"]
        if bpath is not None:
            cmd += ["--results", str(bpath)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=900, cwd=str(d),
                           env=dict(os.environ, PCBEM_QUIET="1"))
        doc = _read_json(out_json)
        text = (r.stdout + r.stderr).replace(str(refs) + "/", "")
        return ok(exit_code=r.returncode, verify=doc, text=text[-20000:], results=str(bpath))

    @app.post("/api/export-reference")
    async def export_reference(request: Request):
        """Write export-reference scripts (a benchmark, or a region of a run) and return a download URL."""
        body = await request.json()
        tok = uuid.uuid4().hex[:10]
        d = st.ui / "jobs" / f"export_{tok}"
        args = ["export-reference", "--out", str(d / "scripts")]
        if body.get("benchmark"):
            b = str(body["benchmark"])
            if not re.match(r"^[A-Za-z0-9,]+$", b):
                return bad("bad benchmark id")
            args += ["--all"] if b == "all" else ["--benchmark", b]
            name = f"reference_scripts_{b}"
        elif body.get("run_id") and body.get("region_mm"):
            p = _run_or_404(body["run_id"])
            if p is None:
                return bad("run not found")
            try:
                x0, y0, x1, y1 = (float(v) for v in body["region_mm"])
            except (TypeError, ValueError):
                return bad("region_mm must be [x0, y0, x1, y1]")
            args += ["--run", str(p), "--region", f"{min(x0, x1):.3f},{min(y0, y1):.3f},{max(x0, x1):.3f},"
                                                   f"{max(y0, y1):.3f}"]
            name = f"reference_scripts_{body['run_id']}_region"
        else:
            return bad("give a benchmark or a run region")
        r = subprocess.run([sys.executable, "-m", "pcb_em_sim", *args], capture_output=True, text=True, timeout=600,
                           cwd=str(st.ui / "jobs"))
        if r.returncode != 0 or not (d / "scripts").exists():
            msg = (r.stderr or r.stdout).strip().splitlines()
            return bad("export-reference failed: " + (msg[-1] if msg else f"exit {r.returncode}"))
        zp = d / f"{name}.zip"
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted((d / "scripts").rglob("*")):
                if f.is_file():
                    z.write(f, f"{name}/{f.relative_to(d / 'scripts').as_posix()}")
        files = sorted(f.name for f in (d / "scripts").rglob("*") if f.is_file())
        return ok(url=f"/api/download/{tok}/{zp.name}", files=files, log=r.stdout[-3000:])

    @app.get("/api/download/{tok}/{name}")
    def download(tok: str, name: str):
        if not re.match(r"^[a-f0-9]{10}$", tok):
            return bad("bad token")
        p = st.ui / "jobs" / f"export_{tok}" / _safe_name(name)
        if not p.exists():
            return bad("file not found")
        return FileResponse(p, media_type="application/zip", filename=p.name)

    @app.get("/api/benchmark-ids")
    def benchmark_ids():
        doc, _s, _p = st.latest_benchmarks()
        ids = sorted({r["benchmark"] for r in doc.get("rows") or []})
        return ok(ids=ids)

    # ---- compare two runs (J11): the engine is `pcb-em-sim compare` in a child process; the UI shows its JSON ----
    compare_locks: dict[str, threading.Lock] = {}

    def _compare_dir(a: str, b: str) -> tuple[Path, Path, Path]:
        pa, pb = st.run_dir(a), st.run_dir(b)          # KeyError for unknown / malformed ids
        return pa, pb, st.ui / "compare" / f"{a}__vs__{b}"

    def _compare_fresh(out: Path, pa: Path, pb: Path, need_html: bool) -> bool:
        cj = out / "compare.json"
        if not cj.exists() or (need_html and not (out / "compare.html").exists()):
            return False
        t = cj.stat().st_mtime
        if any(not (p / "results.json").exists() or (p / "results.json").stat().st_mtime > t for p in (pa, pb)):
            return False
        d = _read_json(cj) or {}
        return d.get("tool_version") == __version__

    def _run_compare(a: str, b: str, html: bool, refresh: bool = False) -> tuple[Path | None, str | None]:
        try:
            pa, pb, out = _compare_dir(a, b)
        except KeyError as ex:
            return None, f"run {ex.args[0]} not found"
        for rid, p in ((a, pa), (b, pb)):
            if not (p / "results.json").exists():
                man = _read_json(p / "manifest.json") or {}
                return None, (f"run {rid} has no results (status: {man.get('status', 'unknown')}); only finished "
                              f"runs can be compared")
        lock = compare_locks.setdefault(out.name, threading.Lock())
        with lock:
            if refresh or not _compare_fresh(out, pa, pb, html):
                out.parent.mkdir(parents=True, exist_ok=True)
                cmd = [sys.executable, "-m", "pcb_em_sim", "compare", str(pa), str(pb), "--out", str(out), "--quiet"]
                if not html:
                    cmd.append("--no-html")
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL,
                                   env=dict(os.environ, PCBEM_QUIET="1"))
                if r.returncode != 0:
                    msg = (r.stderr or r.stdout).strip().splitlines()
                    return None, (msg[-1] if msg else f"compare failed (exit {r.returncode})")
        return out, None

    @app.get("/api/compare")
    def compare(a: str, b: str, refresh: int = 0):
        out, err = _run_compare(a, b, html=False, refresh=bool(refresh))
        if err:
            return bad(err)
        doc = _read_json(out / "compare.json")
        if not isinstance(doc, dict):
            return bad("compare.json could not be read")
        base = f"/api/compare/{a}/{b}"
        return ok(compare=doc, map_base=f"{base}/map/", html_url=f"{base}/compare.html")

    @app.get("/api/compare/{a}/{b}/map/{name}")
    def compare_map(a: str, b: str, name: str):
        if not re.match(r"^(diff|rel)_[A-Za-z0-9._+\-]{1,200}$", name):
            return bad("bad map name")
        try:
            _pa, _pb, out = _compare_dir(a, b)
        except KeyError:
            return bad("run not found")
        f = out / "maps" / f"{name}.json"
        if not f.exists():
            return bad(f"comparison map {name} not found (open the comparison first)")
        return FileResponse(f, media_type="application/json")

    @app.get("/api/compare/{a}/{b}/compare.html")
    def compare_html(a: str, b: str, download: int = 0):
        out, err = _run_compare(a, b, html=True)
        if err:
            return HTMLResponse(f"<p>{html.escape(str(err))}</p>", status_code=404)
        h = {"Content-Disposition": f"attachment; filename=\"compare_{a}__{b}.html\""} if download else {}
        return FileResponse(out / "compare.html", media_type="text/html", headers=h)

    return app


# ------------------------------------------------------------------------------------------------
# entry point
# ------------------------------------------------------------------------------------------------
def serve(port: int = 0, runs: str | Path | None = None, open_browser: bool = True, host: str = "127.0.0.1") -> int:
    """Run the UI server until interrupted. Only loopback addresses are accepted."""
    import socket

    import uvicorn
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise PcbEmError(f"--host {host}: the UI serves on 127.0.0.1 only (local, single user)")
    host = "127.0.0.1"
    runs = Path(runs) if runs else Path("runs")
    app = create_app(runs)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, int(port or 0)))
    except OSError as e:
        raise PcbEmError(f"cannot listen on {host}:{port} ({e.strerror}); choose another --port") from None
    port = sock.getsockname()[1]
    url = f"http://{host}:{port}/"
    config = uvicorn.Config(app, log_level="warning", access_log=False, lifespan="off")
    server = uvicorn.Server(config)

    def announce():
        while not server.started:
            time.sleep(0.05)
        print(f"Serving on http://{host}:{port}  (runs folder {app.state.st.runs}; Ctrl+C to stop)", flush=True)
        if open_browser:
            import webbrowser
            webbrowser.open(url)
    threading.Thread(target=announce, daemon=True).start()
    try:
        server.run(sockets=[sock])
    finally:
        st: State = app.state.st
        for p in list(st.procs.values()):
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except OSError:
                    pass
    return 0
