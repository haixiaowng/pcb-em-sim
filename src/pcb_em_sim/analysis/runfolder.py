"""Run folder of ``pcb-em-sim analyse`` (docs/design/interfaces.md section 8).

``manifest.json`` is rewritten atomically at every step change, so a UI can poll it while the run is going;
``results.json`` and ``report.html`` are written only when the run finishes (also atomically), so a cancelled
or failed run never leaves a file that looks like a result. SIGTERM / SIGINT raise :class:`Cancelled` in the
main thread; the run then records ``status: cancelled`` and the step that was interrupted.
"""
from __future__ import annotations

import json
import os
import signal
import time
import traceback
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA = "pcbem.run/1"


class Cancelled(BaseException):
    """The run received SIGTERM / SIGINT. A BaseException (like KeyboardInterrupt) so that the broad
    ``except Exception`` guards around single solves (one failing loop or path must not end the run) never
    swallow a cancellation."""


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def atomic_write_text(path: Path, text: str) -> None:
    """Write via a temporary file and rename (readers never see a half-written file)."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.tmp{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def atomic_write_json(path: Path, obj: Any) -> None:
    atomic_write_text(path, json.dumps(obj, indent=1, ensure_ascii=False, default=_json_default))


def _json_default(o: Any):
    try:
        import numpy as np
        if isinstance(o, np.integer):
            return int(o)
        if isinstance(o, np.floating):
            return float(o)
        if isinstance(o, np.ndarray):
            return o.tolist()
    except ImportError:  # pragma: no cover
        pass
    if isinstance(o, Path):
        return str(o)
    if isinstance(o, (set, tuple)):
        return list(o)
    return str(o)


class RunFolder:
    """One analysis run: manifest with live step status, log file, maps folder."""

    def __init__(self, path: str | Path, *, board: dict, datasheets: list, settings: dict, machine: dict,
                 tool_version: str):
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)
        (self.path / "maps").mkdir(exist_ok=True)
        for stale in ("results.json", "report.html"):          # a reused folder must not show old results
            if (self.path / stale).exists():
                (self.path / stale).unlink()
        self.t0 = time.perf_counter()
        self.manifest: dict[str, Any] = {
            "schema": SCHEMA, "run_id": self.path.name, "created": now_iso(), "board": board,
            "datasheets": datasheets, "settings": settings, "status": "running", "current_step": None,
            "steps": [], "wall_time_s": None, "machine": machine, "tool_version": tool_version, "error": None,
            "pid": os.getpid()}
        self._log = open(self.path / "log.txt", "w", encoding="utf-8")
        self.log(f"run {self.path.name} started (pid {os.getpid()})")
        self.save()

    # ---- logging / manifest ------------------------------------------------------------------------
    def log(self, msg: str) -> None:
        t = time.perf_counter() - self.t0
        line = f"[{t:7.1f} s] {msg}"
        self._log.write(line + "\n")
        self._log.flush()
        if os.environ.get("PCBEM_QUIET") != "1":
            print(line, flush=True)

    def save(self) -> None:
        self.manifest["wall_time_s"] = round(time.perf_counter() - self.t0, 2)
        atomic_write_json(self.path / "manifest.json", self.manifest)

    def add_pending(self, names: list[str]) -> None:
        """List the planned steps up front (status ``pending``) so a UI can show the whole plan."""
        for n in names:
            self.manifest["steps"].append({"name": n, "status": "pending", "started": None, "elapsed_s": 0.0,
                                           "message": ""})
        self.save()

    def _step_row(self, name: str) -> dict:
        for s in self.manifest["steps"]:
            if s["name"] == name and s["status"] == "pending":
                return s
        row = {"name": name, "status": "pending", "started": None, "elapsed_s": 0.0, "message": ""}
        self.manifest["steps"].append(row)
        return row

    @contextmanager
    def step(self, name: str) -> Iterator[dict]:
        """``with run.step("dc") as st: ...; st["message"] = "..."``: status running -> done / failed /
        cancelled with the elapsed time. A failing step raises (the run fails) unless ``st["optional"]``."""
        row = self._step_row(name)
        row.update(status="running", started=now_iso())
        self.manifest["current_step"] = name
        self.save()
        self.log(f"step {name}: started")
        t = time.perf_counter()
        try:
            yield row
        except Cancelled:
            row.update(status="cancelled", elapsed_s=round(time.perf_counter() - t, 3))
            self.save()
            raise
        except Exception as e:  # noqa: BLE001
            row.update(status="failed", elapsed_s=round(time.perf_counter() - t, 3),
                       message=f"{type(e).__name__}: {e}")
            self.log(f"step {name}: FAILED {type(e).__name__}: {e}")
            self._log.write(traceback.format_exc() + "\n")
            self.save()
            if row.get("optional"):
                row["status"] = "failed"
                return
            raise
        row.pop("optional", None)
        row.update(status="done" if row.get("status") == "running" else row["status"],
                   elapsed_s=round(time.perf_counter() - t, 3))
        self.manifest["current_step"] = None
        self.log(f"step {name}: {row['status']} in {row['elapsed_s']:.2f} s" + (f" - {row['message']}"
                                                                              if row.get("message") else ""))
        self.save()

    def skip(self, name: str, reason: str) -> None:
        row = self._step_row(name)
        row.update(status="skipped", message=reason, elapsed_s=0.0)
        self.log(f"step {name}: skipped ({reason})")
        self.save()

    def finish(self, status: str, error: str | None = None) -> None:
        self.manifest["status"] = status
        self.manifest["error"] = error
        self.manifest["current_step"] = None
        self.manifest["finished"] = now_iso()
        for s in self.manifest["steps"]:
            if s["status"] in ("pending", "running"):
                s["status"] = "cancelled" if status == "cancelled" else ("not run" if s["status"] == "pending"
                                                                         else "failed")
        self.log(f"run {status}" + (f": {error}" if error else "")
                 + f" (wall time {time.perf_counter() - self.t0:.1f} s)")
        self.save()
        self._log.close()


@contextmanager
def cancellation() -> Iterator[None]:
    """Turn SIGTERM (and SIGINT) into :class:`Cancelled` in the main thread for the duration of the block."""
    def handler(signum, frame):  # noqa: ARG001
        raise Cancelled(f"received {signal.Signals(signum).name}")
    old = {}
    for s in (signal.SIGTERM, signal.SIGINT):
        try:
            old[s] = signal.signal(s, handler)
        except ValueError:          # not the main thread (e.g. called from a UI worker thread)
            pass
    try:
        yield
    finally:
        for s, h in old.items():
            signal.signal(s, h)
