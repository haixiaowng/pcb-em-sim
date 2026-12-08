"""``pcb-em-sim analyse``: board + datasheets -> run folder (docs/design/interfaces.md section 8).

Steps (each with live status and elapsed time in ``manifest.json``): import, datasheets, recognize, the physics
(``dc``, ``loops``, ``clearance``, ``impedance``, ``acr``; the 2D cross-section solves of clearance, impedance and
AC R run in worker processes while the main process runs the sheet DC and PEEC), ``cross-sections`` (collects the
2D results), ``re-simulate`` (suggested layout changes), ``findings``, ``refine`` (tier 2 on ``--refine``
regions, and in the full profile automatically on the top hot-loop finding), ``report``.
"""
from __future__ import annotations

import hashlib
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from .. import __version__
from ..errors import InputFileError, PcbEmError
from .runfolder import Cancelled, RunFolder, atomic_write_json, cancellation

ANALYSES = ("dc", "loops", "clearance", "impedance", "acr")
EXTRA_ANALYSES = ("thermal", "pdn")          # nice-to-haves (J10), on request: --analyses ...,thermal,pdn
EXIT_CANCELLED = 3


def _sha256(p: Path) -> str | None:
    h = hashlib.sha256()
    try:
        if p.is_dir():
            for q in sorted(p.rglob("*")):
                if q.is_file():
                    h.update(q.name.encode())
                    h.update(q.read_bytes())
        else:
            h.update(p.read_bytes())
    except OSError:
        return None
    return h.hexdigest()


def default_out(board: Path) -> Path:
    return Path("runs") / f"{board.stem}_{datetime.now().strftime('%Y%m%d-%H%M%S')}"


def parse_analyses(spec: str | None) -> list[str]:
    if not spec:
        return list(ANALYSES)
    out = [a.strip() for a in spec.split(",") if a.strip()]
    bad = [a for a in out if a not in ANALYSES + EXTRA_ANALYSES]
    if bad:
        raise PcbEmError(f"--analyses: unknown analysis {', '.join(bad)} (choose from "
                         f"{', '.join(ANALYSES + EXTRA_ANALYSES)})")
    if "thermal" in out and "dc" not in out:
        out.insert(0, "dc")        # the thermal map is heated by the DC solutions
    return out


def _net_voltage_overrides(path: Path | None) -> dict:
    if not path:
        return {}
    try:
        doc = yaml.safe_load(Path(path).read_text()) or {}
    except (OSError, yaml.YAMLError) as e:
        raise InputFileError(path, f"cannot read overrides ({e})") from None
    nv = doc.get("net_voltages") or {}
    if not isinstance(nv, dict):
        raise InputFileError(path, "net_voltages must be a mapping {net: volts}")
    return {str(k): float(v) for k, v in nv.items()}


def _overrides_doc(path) -> dict:
    """The --overrides YAML as a dict (thermal / PDN read component_power_w, decaps, pdn_target_ohm)."""
    if not path:
        return {}
    try:
        doc = yaml.safe_load(Path(path).read_text()) or {}
    except (OSError, yaml.YAMLError) as e:
        raise InputFileError(path, f"cannot read overrides ({e})") from None
    if not isinstance(doc, dict):
        return {}
    for key in ("component_power_w", "decaps", "pdn_target_ohm"):
        if key in doc and not isinstance(doc[key], dict):
            raise InputFileError(path, f"{key} must be a mapping ({'{REF: W}' if key == 'component_power_w' else '{...}'})")
    return doc


def analyse(board_path: str | Path, *, datasheets: str | Path | None = None, stackup: str | Path | None = None,
            overrides: str | Path | None = None, thresholds: str | Path | None = None,
            analyses: str | list[str] | None = None, profile: str = "full", refine: list[str] | None = None,
            out: str | Path | None = None, workers: int | None = None) -> tuple[int, Path]:
    """Run the first pass and write the run folder. Returns ``(exit code, run folder)``: 0 done, 1 failed,
    3 cancelled."""
    from ..env import machine_info
    board_path = Path(board_path)
    if profile not in ("smoke", "full"):
        raise PcbEmError(f"--profile {profile!r}: choose smoke or full")
    an = parse_analyses(",".join(analyses) if isinstance(analyses, list) else analyses)
    refine = list(refine or [])
    run_dir = Path(out) if out else default_out(board_path)
    ds_files = []
    if datasheets:
        dp = Path(datasheets)
        ds_files = [{"file": q.name, "path": str(q.resolve()), "sha256": _sha256(q)} for q in
                    (sorted(dp.rglob("*.pdf")) if dp.is_dir() else [dp])]
    from ..config import load_thresholds
    run = RunFolder(run_dir, board={"path": str(board_path.resolve()), "name": board_path.stem,
                                    "sha256": _sha256(board_path), "format": None},
                    datasheets=ds_files,
                    settings={"profile": profile, "analyses": an, "thresholds": str(thresholds) if thresholds
                              else "packaged config/thresholds.yaml", "refine": refine,
                              "stackup": str(stackup) if stackup else None,
                              "overrides": str(overrides) if overrides else None,
                              "datasheets": str(datasheets) if datasheets else None},
                    machine=machine_info(), tool_version=__version__)
    planned = ["import", "datasheets", "recognize"] + [a for a in ANALYSES + EXTRA_ANALYSES if a in an] + \
              ["cross-sections", "re-simulate", "findings"] + (["refine"] if refine or profile == "full" else []) + \
              ["report"]
    run.add_pending(planned)
    pool = None
    with cancellation():
        try:
            _run(run, board_path, datasheets, stackup, overrides, thresholds, an, profile, refine, workers,
                        load_thresholds)
            while _POOLS:                       # idle workers exit cleanly (no SIGTERM noise from PETSc)
                _shutdown(_POOLS.pop(), graceful=True)
            run.finish("done")
            return 0, run.path
        except Cancelled as e:
            run.finish("cancelled", str(e))
            return EXIT_CANCELLED, run.path
        except PcbEmError as e:
            run.finish("failed", str(e))
            raise
        except Exception as e:  # noqa: BLE001
            run.finish("failed", f"{type(e).__name__}: {e}")
            raise
        finally:
            while _POOLS:
                _shutdown(_POOLS.pop())


def _make_pool(workers: int | None):
    import multiprocessing as mp
    from concurrent.futures import ProcessPoolExecutor
    n = workers if workers is not None else max(1, min(4, (os.cpu_count() or 2) // 2))
    if n <= 0:
        return None
    # BLAS/OpenMP threads per worker: the spawned workers inherit the environment and read it when they import
    # numpy; without a cap each worker starts one OpenBLAS thread per core and the busy-waiting threads of 4-5
    # processes multiply the run time instead of dividing it. Values set by the user are kept.
    per = str(max(2, (os.cpu_count() or 2) // (n + 1)))
    for k in THREAD_VARS:
        if k not in os.environ:
            os.environ[k] = per
            _ENV_SET.append(k)
    return ProcessPoolExecutor(max_workers=n, mp_context=mp.get_context("spawn"))


THREAD_VARS = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS")
_ENV_SET: list = []


def _shutdown(pool, graceful: bool = False) -> None:
    while _ENV_SET:
        os.environ.pop(_ENV_SET.pop(), None)
    if pool is None:
        return
    if graceful:        # idle workers exit on their own; bounded, then terminated like on cancellation
        try:
            procs = list(getattr(pool, "_processes", {}).values())
            pool.shutdown(wait=False)
            deadline = time.monotonic() + 10.0
            for p in procs:
                p.join(max(0.0, deadline - time.monotonic()))
        except Exception:  # noqa: BLE001
            pass
    try:
        procs = list(getattr(pool, "_processes", {}).values())
        pool.shutdown(wait=False, cancel_futures=True)
        for p in procs:
            if p.is_alive():
                p.terminate()
    except Exception:  # noqa: BLE001
        pass


def _run(run: RunFolder, board_path, datasheets, stackup, overrides, thresholds_file, an, profile, refine, workers,
         load_thresholds) -> None:
    from ..board import load_board
    from ..board.export import board_geometry, board_summary
    from . import physics as PH
    from .findings import build_findings, refine_region
    from .recognize import recognize
    from .results import MapGrid, Results

    th, de, th_notes = load_thresholds(thresholds_file)
    for n in th_notes:
        run.log(n)
    # ---- import ------------------------------------------------------------------------------------
    with run.step("import") as st:
        t0 = time.perf_counter()
        board = load_board(board_path, stackup=stackup)
        summ = board_summary(board)
        summ["import_time_s"] = round(time.perf_counter() - t0, 3)
        atomic_write_json(run.path / "board.json", summ)
        atomic_write_json(run.path / "geometry.json", board_geometry(board, lod="ui", encoding="flat"))
        run.manifest["board"]["format"] = summ["source"]["format"]
        run.manifest["board"]["n_copper_layers"] = summ["n_copper_layers"]
        run.manifest["board"]["size_m"] = summ["board_size_m"]
        st["message"] = (f"{summ['n_copper_layers']} copper layers, {summ['n_nets']} nets, "
                         f"{summ['n_footprints']} footprints, {len(summ['assumptions'])} stackup assumptions")
    # ---- datasheets ---------------------------------------------------------------------------------
    ds_doc = None
    with run.step("datasheets") as st:
        if datasheets:
            from ..datasheets.api import extract_datasheets, write_outputs
            ds_doc = extract_datasheets([datasheets], board=board, overrides=overrides, llm=None)
            write_outputs(ds_doc, run.path)
            run.manifest["datasheets"] = [dict(f, **{k: v for k, v in x.items() if k in ("part", "pages")})
                                          for f in run.manifest["datasheets"] for x in ds_doc["files"]
                                          if x["file"] == f["file"]] or run.manifest["datasheets"]
            sel = [v for v in ds_doc["values"] if v.get("role") == "selected"]
            st["message"] = (f"{len(ds_doc['files'])} datasheets, {len(sel)} selected values, "
                             f"{sum(1 for v in sel if v.get('status') == 'needs_review')} need review")
        else:
            st["status"] = "skipped"
            st["message"] = "no --datasheets: every part is treated as having no datasheet"
    # ---- recognition -----------------------------------------------------------------------------
    with run.step("recognize") as st:
        rec = recognize(board, ds_doc, de, profile=profile, net_voltage_overrides=_net_voltage_overrides(overrides))
        st["message"] = (f"{len(rec.stages)} switching stages, {len(rec.loops)} hot loops, {len(rec.ir_paths)} "
                         f"IR-drop paths, {len(rec.gaps)} high-voltage gaps, {len(rec.trace_classes)} trace classes")
        atomic_write_json(run.path / "recognition.json", rec.to_dict())
    results = Results()
    bb = board.bbox()
    ctx = PH.Context(board=board, rec=rec, profile=profile, thresholds=th, defaults=de, results=results, run=run)
    ctx.grid = MapGrid(bb, PH.PROFILES[profile]["map_step"])
    ctx.board_src = (str(board_path), str(stackup) if stackup else None)
    ctx.heat_enabled = "thermal" in an
    ctx.overrides = _overrides_doc(overrides)
    needs_pool = any(a in an for a in ("clearance", "impedance", "acr", "loops"))
    if needs_pool:
        ctx.pool = _make_pool(workers)
        _POOLS.append(ctx.pool)
    try:
        if "loops" in an:
            PH.start_loops(ctx)     # commutation-loop PEEC in workers, alongside the DC step
        # 2D jobs first (they run in the workers while DC and PEEC run here)
        for name in ("clearance", "impedance", "acr", "dc", "loops", "thermal", "pdn"):
            if name not in an:
                continue
            with run.step(name) as st:
                n0 = len(results.items)
                PH.STEPS[name](ctx)
                st["message"] = (f"{len(results.items) - n0} results" + (
                    f", {len(ctx.pending)} cross-section solves queued" if name in ("clearance", "impedance", "acr")
                    else ""))
        with run.step("cross-sections") as st:
            n_jobs = len(ctx.pending)
            ctx.collect()               # callbacks may queue re-simulations; collect() waits for those too
            if "clearance" in an:
                PH.clearance_maps(ctx)  # per-layer |E| of the gaps (needs the collected 2D peaks)
            st["message"] = f"{ctx.n_submitted} 2D FEM solves ({n_jobs} queued before this step, the rest re-simulations)"
        with run.step("re-simulate") as st:
            done = 0
            if "loops" in an:
                from .findings import NEAR_THRESHOLD
                def urgency(c):
                    return max(c["ratio"], (c.get("_peer") or {}).get("ratio", 0.0))
                kinds = {lp_.name: lp_.kind for lp_ in rec.loops}
                main = max(rec.stages, key=lambda s_: s_.current_a or 0.0, default=None)
                main_loop = next((lp_.name for lp_ in main.loops if lp_.kind == "commutation"), None) if main \
                    else None
                # commutation loops (the capacitor move is their fix) near / over their L or overshoot threshold;
                # in the full profile also the main stage's loop (its before/after is the most useful number of
                # a power board)
                sel = [c for c in ctx.candidates if c.get("loop_L") and c.get("suggestion")
                       and c["suggestion"].get("action") == "shrink_loop"
                       and kinds.get(c["loop"]) == "commutation"
                       and (urgency(c) >= NEAR_THRESHOLD or (profile == "full" and c["loop"] == main_loop))]
                for c in sorted(sel, key=lambda c: -urgency(c))[: 1 if profile == "smoke" else 2]:
                    c["min_severity"] = "info"
                    lp = next(l for l in rec.loops if l.name == c["loop"])
                    ok = False
                    try:
                        ok = PH.resim_loop_move(ctx, lp, c)
                        if ok:
                            done += 1
                    except Exception as e:  # noqa: BLE001
                        run.log(f"re-simulate loop {lp.name}: {type(e).__name__}: {e}")
                    # the move blocked or worth < 3 %: re-simulate the extra capacitor across the switches
                    if not ok or (c["suggestion"].get("improvement_pct") or 0.0) < 3.0:
                        try:
                            if PH.resim_loop_extra_cap(ctx, lp, c):
                                done += 0 if ok else 1
                        except Exception as e:  # noqa: BLE001
                            run.log(f"re-simulate loop {lp.name} (extra capacitor): {type(e).__name__}: {e}")
            st["message"] = f"{done} loop change(s) re-simulated (DC, clearance and impedance changes run in their steps)"
        with run.step("findings") as st:
            findings = build_findings(ctx)
            st["message"] = (f"{len(findings)} findings ({sum(f['severity'] == 'high' for f in findings)} high, "
                             f"{sum(f['severity'] == 'medium' for f in findings)} medium), "
                             f"{sum(1 for f in findings if (f.get('suggestion') or {}).get('after'))} with a "
                             "re-simulated after value")
        refinements = []
        if refine or profile == "full":
            with run.step("refine") as st:
                from ..env import tier2_available
                specs = list(refine)
                skipped = []
                if profile == "full" and not refine:
                    kinds = {lp_.name: lp_.kind for lp_ in rec.loops}
                    for f in findings:
                        if f["physics"] != "loops" or not f.get("loop") or f["severity"] not in ("high", "medium"):
                            continue
                        if kinds.get(f["loop"]) == "gate_drive":
                            skipped.append({"spec": f"finding:{f['id']}", "auto": True, "loop": f["loop"],
                                            "status": "not_resolvable", "quantity": "loop_L", "tier1": None,
                                            "tier2": None, "difference_pct": None,
                                            "message": "gate-drive loop: its 0.25-0.3 mm traces are below the tier-2 "
                                                       "hex grid (0.4 mm smoke cells) and open the loop there, and a "
                                                       "0.12 mm tier-2 grid in the gate window did not finish within "
                                                       "30 min (Apple M3); the tier-1 value uses a 0.25 mm cut-cell "
                                                       "PEEC grid instead - export the region (export-reference) for "
                                                       "a COMSOL/Maxwell check"})
                            continue
                        specs.append(f"finding:{f['id']}")
                        break
                if specs and not tier2_available():
                    if refine:
                        raise PcbEmError("--refine needs tier 2 (DOLFINx), which is not installed in this environment "
                                         "(conda environment.yml)")
                    # automatic refinement of the full profile: skip it (pip-only install), never fail the run
                    skipped += auto_refinements_unavailable(specs, findings)
                    specs = []
                for spec in specs:
                    refinements.append(refine_region(ctx, spec, findings, auto=spec not in refine))
                refinements += skipped
                st["message"] = (f"{len(refinements)} region(s): " + "; ".join(
                    f"{r.get('loop')}: {r['difference_pct']:+.2f} %" if r.get("difference_pct") is not None else
                    f"{r.get('loop') or r.get('spec')}: {r.get('status', '')}" for r in refinements)) \
                    if refinements else "no loop finding over its threshold needs tier 2"
    except BaseException:
        _shutdown(ctx.pool)
        raise
    else:
        _shutdown(ctx.pool, graceful=True)
    # ---- results.json -----------------------------------------------------------------------------
    assumptions = _assumptions(summ, ds_doc, rec, ctx)
    doc = {"schema": "pcbem.results/1", "run_id": run.path.name, "created": run.manifest["created"],
           "tool_version": __version__, "board": {"name": summ.get("name"), "path": str(board_path),
                                                  "bbox_m": summ["board_bbox_m"], "layers": board.copper_layer_names},
           "settings": run.manifest["settings"], "assumptions": assumptions,
           "thresholds": {k: {"value": v["value"], "unit": v["unit"], "description": v["description"],
                              "source": v.get("source", "default")} for k, v in th.items()},
           "defaults": de, "results": results.items, "findings": findings, "field_maps": ctx.field_maps,
           "tables": {k: v for k, v in ctx.tables.items() if not k.startswith("_")},
           "refinements": [r for r in refinements if r.get("status") == "ok"],
           "refinements_not_run": [r for r in refinements if r.get("status") != "ok"],
           "recognition": {"stages": [{"id": s.id, "kind": s.kind, "controller": s.controller, "part": s.part,
                                       "rail_net": s.rail_net, "sw_net": s.sw_net, "out_net": s.out_net,
                                       "gnd_net": s.gnd_net, "inductor": s.inductor, "switches": s.switches,
                                       "current_a": s.current_a, "current_source": s.current_source,
                                       "f_sw_hz": s.f_sw_hz, "f_sw_source": s.f_sw_source, "t_rise_s": s.t_rise_s,
                                       "t_rise_source": s.t_rise_source, "loops": [l.name for l in s.loops]}
                                      for s in rec.stages],
                           "power_nets": [{"net": n.name, "kind": n.kind, "voltage_v": n.voltage_v,
                                           "voltage_reason": n.voltage_reason, "current_a": n.current_a,
                                           "reasons": n.reasons, "area_m2": n.area_m2}
                                          for n in rec.nets.values() if n.kind in ("power", "ground", "switch")]},
           "verification": verification_status(),
           "accuracy_limits": ACCURACY_LIMITS}
    from .results import _clean
    doc = _clean(doc)
    with run.step("report") as st:
        from ..report.html import write_report
        atomic_write_json(run.path / "results.json", doc)
        # the report is the run's last step: render it with the run as it will finish (status done, this
        # step done, wall time so far) instead of the live 'running' state
        import copy as _copy
        snap = _copy.deepcopy(run.manifest)
        snap["status"] = "done"
        snap["current_step"] = None
        for s_ in snap.get("steps", []):
            if s_.get("name") == "report":
                s_["status"] = "done"
                s_["message"] = "this report"
        snap["wall_time_s"] = round(time.perf_counter() - run.t0, 2)
        write_report(run.path, doc, snap, board)
        st["message"] = f"report.html {(run.path / 'report.html').stat().st_size / 1e6:.1f} MB"


_POOLS: list = []

def auto_refinements_unavailable(specs: list[str], findings: list[dict]) -> list[dict]:
    """``refinements_not_run`` entries for automatic ``finding:<id>`` refinements when DOLFINx is missing.

    A pip-only install has no tier 2; the full profile's automatic refinement is then reported as not run
    (status ``tier2_unavailable``) instead of failing the whole run. User-requested ``--refine`` still errors.
    """
    out = []
    for spec in specs:
        fid = spec.split(":", 1)[1] if spec.startswith("finding:") else None
        f = next((x for x in findings if x.get("id") == fid), {})
        out.append({"spec": spec, "auto": True, "loop": f.get("loop"), "status": "tier2_unavailable",
                    "quantity": "loop_L", "tier1": None, "tier2": None, "difference_pct": None,
                    "message": "tier 2 (DOLFINx) is not installed in this environment (pip-only install); "
                               "create the conda environment from environment.yml to refine this loop"})
    return out


ACCURACY_LIMITS = [
    {"tier": 0, "physics": "all", "limit": "closed forms: stated accuracy within their validity range (flagged when "
                                           "out of range); the clearance V/gap value is a screen, never a peak field"},
    {"tier": 1, "physics": "impedance", "limit": "2D cross-section FEM: Z0 / eps_eff < 0.5-1 % (V1/V2 within 0.1 %); "
                                                 "no solder mask, ideal reference plane under the trace"},
    {"tier": 1, "physics": "dc", "limit": "2.5D sheet FEM: IR drop < 1-2 % (V4a within 0.1 %); barrels 25 um "
                                          "plating assumed; pads and pins as equipotential terminals"},
    {"tier": 1, "physics": "loops", "limit": "PEEC: loop L about 1-2 % at DC and about 3-5 % at 1 MHz until V5b is run "
                                             "against COMSOL/Maxwell; the cell grid follows copper as a staircase"},
    {"tier": 1, "physics": "clearance", "limit": "2D cross-section FEM with rounded edges (r = t/2): peak E 2-5 % "
                                                 "(V7a); real 3D corners and pad ends can be higher"},
    {"tier": 1, "physics": "acr", "limit": "2D eddy-current FEM per trace class: AC R < 5 % (V6a); straight-trace "
                                           "approximation, proximity to neighbours not modelled"},
    {"tier": 1, "physics": "thermal", "limit": "2.5D heat spreading: T1 within 0.1 % of exact fin/disc solutions; "
                                               "on a board the rise is as good as its inputs: convection h (+-30 %), "
                                               "copper Joule heat only (part losses via component_power_w), fill "
                                               "fraction on the map grid, adiabatic edges, no enclosure"},
    {"tier": 1, "physics": "pdn", "limit": "plane-pair cavity FEM: P1 modes within 0.1 %, |Z| within 0.5 %; on a "
                                           "board dominated by the capacitor models (ESR/ESL defaults by package, no "
                                           "DC-bias derating) and the via-pair mounting inductance closed form "
                                           "(+-30 %); IC package / on-die capacitance and trace-only connections not "
                                           "modelled; trusted to ~100-300 MHz"},
    {"tier": 2, "physics": "loops", "limit": "DOLFINx 3D region: L_dc -2.8 % vs tier 1 on V5b, R_dc within 3 % of the "
                                             "sheet-DC FEM; staircase copper; E peak per volt is a screening value"},
]


def _assumptions(summ: dict, ds_doc: dict | None, rec, ctx) -> list[dict]:
    out = []
    for a in summ.get("assumptions", []):
        cat = a.get("category", "stackup")
        out.append(dict(a, category="stackup", source_category=cat))
    for w in summ.get("warnings", [])[:20]:
        out.append({"field": "board_warning", "value": None, "unit": "", "reason": w, "category": "geometry"})
    if ds_doc is not None:
        for a in ds_doc.get("assumptions", []):
            out.append(dict(a, category="datasheet"))
        for v in ds_doc.get("values", []):
            if v.get("role") == "selected" and v.get("status") == "needs_review":
                out.append({"field": f"{v['part']}.{v['parameter']}", "value": v["value"], "unit": v["unit"],
                            "reason": f"uncertain datasheet value (confidence {v['confidence']:.2f} below the "
                                      f"threshold): {v['file']} p.{v['page']}: {v['text'][:80]}",
                            "category": "datasheet", "uncertain": True})
    else:
        out.append({"field": "datasheets", "value": None, "unit": "", "reason": "no datasheets given: switching "
                    "frequencies, edge times and currents are defaults", "category": "datasheet", "uncertain": True})
    out.extend(rec.assumptions)
    out.extend(ctx.assumptions)
    return out


def verification_status() -> dict:
    """Latest benchmark results: ``$PCBEM_BENCHMARKS`` if set, else the packaged full-profile record."""
    import json
    doc, src = None, None
    p = os.environ.get("PCBEM_BENCHMARKS")
    if p and Path(p).exists():
        doc, src = json.loads(Path(p).read_text()), p
    else:
        try:
            from ..verification import full_record
            doc, src = full_record(), "packaged docs/verification/benchmarks_full.json"
        except Exception:  # noqa: BLE001
            return {"source": None, "created": None, "rows": [], "note": "no benchmark results found"}
    keep = ("benchmark", "quantity", "tool_value", "reference_value", "unit", "error_pct", "tolerance_pct", "status",
            "self_ref_ok", "reference_source")
    rows = [{k: r.get(k) for k in keep} for r in doc.get("rows", [])]
    return {"source": src, "created": doc.get("created"), "profile": doc.get("profile"), "rows": rows,
            "summary": doc.get("summary"), "machine": doc.get("machine"),
            "note": "SELF-REF rows compare the tool with its own converged (Richardson) solution: converged, NOT "
                    "validated against an external reference until COMSOL/Maxwell results are fed to verify"}
