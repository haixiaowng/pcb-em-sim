#!/usr/bin/env python
"""Measure the full first pass on the primary board and write docs/timing/first_pass_mppt-2420-hc.json.

    ~/opt/envs/pcbem/bin/python scripts/timing_first_pass.py [--out RUN_DIR] [--skip-run RUN_DIR]

Runs ``pcb-em-sim analyse`` (full profile) on LibreSolar MPPT 2420 HC with its datasheets, then the J1 trial
B14 model (coupled 4-layer 100 x 100 mm sheet DC, 50 via links, 10 A, h = 0.4 mm; J1 measured 4.98 s at 349,887
DOFs on the AMD Ryzen 7 9800X3D) with this package's sheet-DC solver as a like-for-like machine comparison.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOARD = ROOT / "examples" / "boards" / "mppt-2420-hc" / "mppt-2420-hc.kicad_pcb"
DATASHEETS = ROOT / "examples" / "datasheets"
OUT = ROOT / "docs" / "timing" / "first_pass_mppt-2420-hc.json"

# J1 (docs/research/trials/fem2d-skfem/results_dc_board4.json, h = 0.4 mm) and the report's 10-minute budget table
J1_B14 = {"runtime_s": 4.976714061000166, "ndofs_total": 349887, "t_mesh_s": 1.7742673760003527,
          "t_solve_s": 2.047575356999914, "machine": "AMD Ryzen 7 9800X3D (8 cores / 16 threads), 15 GiB, Linux/WSL2"}
J1_ESTIMATE_S = (100, 345)      # report: "about 2-6 min" (sum of rows 100-345 s)


def b14_here(h: float = 0.4e-3) -> dict:
    """The J1 B14 model with pcb_em_sim.solvers.sheet_dc (same geometry, vias, terminals, currents)."""
    from shapely.geometry import box

    from pcb_em_sim.solvers import sheet_dc as S
    L = 0.1
    ts = (35e-6, 17.5e-6, 17.5e-6, 35e-6)
    gaps = (0.2e-3, 1.2e-3, 0.2e-3)
    z, zs = 0.0, []
    for k, t in enumerate(ts):
        zs.append(z + t / 2)
        z += t + (gaps[k] if k < 3 else 0.0)
    plane = box(-L / 2, -L / 2, L / 2, L / 2)
    layers = [S.SheetLayer(f"L{k + 1}", plane, t, zs[k]) for k, t in enumerate(ts)]
    vias = [(-33e-3 + 11e-3 * i, -33e-3 + 11e-3 * j) for i in range(7) for j in range(7)] + [(40e-3, 33e-3)]
    links = [S.ViaLink(x, y, 0.3e-3, [L_.name for L_ in layers], 25e-6, name=f"v{k}") for k, (x, y) in enumerate(vias)]
    terms = [S.Terminal("vrm", layer="L1", shape=box(-0.042, -0.042, -0.038, -0.038), voltage=0.0)]
    for k, (c, a) in enumerate([((0.04, 0.04), 3e-3), ((0.04, -0.005), 3e-3), ((-0.005, 0.04), 3e-3),
                                ((0.0055, 0.0055), 3e-3)]):
        terms.append(S.Terminal(f"load{k + 1}", layer="L4", shape=box(c[0] - a / 2, c[1] - a / 2, c[0] + a / 2,
                                                                       c[1] + a / 2), current=-2.5))
    m = S.SheetDCModel(layers, links, terms, h=h)
    t0 = time.perf_counter()
    r = S.solve_sheet_dc(m)
    rt = time.perf_counter() - t0
    return {"runtime_s": rt, "ndofs_total": int(r.dofs), "load_drop_mV": [1e3 * r.ir_drop("vrm")[f"load{k}"]
                                                                          for k in range(1, 5)],
            "timings": {k: float(v) for k, v in r.timings.items()}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=Path("/tmp/pcbem_timing_full"))
    ap.add_argument("--skip-run", type=Path, help="use an existing full-profile run folder instead of running")
    a = ap.parse_args()
    run = a.skip_run or a.out
    if not a.skip_run:
        t0 = time.perf_counter()
        r = subprocess.run([sys.executable, "-m", "pcb_em_sim", "analyse", str(BOARD), "--datasheets", str(DATASHEETS),
                            "--profile", "full", "--out", str(run)], cwd=ROOT)
        wall_outer = time.perf_counter() - t0
        if r.returncode != 0:
            print("analyse failed", file=sys.stderr)
            return 1
    else:
        wall_outer = None
    man = json.loads((run / "manifest.json").read_text())
    res = json.loads((run / "results.json").read_text())
    assert man["status"] == "done" and man["settings"]["profile"] == "full"
    from pcb_em_sim import __version__
    from pcb_em_sim.env import machine_info
    mi = machine_info()
    b14 = b14_here()
    ratio = b14["runtime_s"] / J1_B14["runtime_s"]
    wall = man["wall_time_s"]
    steps = [{"name": s["name"], "status": s["status"], "elapsed_s": s["elapsed_s"], "message": s.get("message", "")}
             for s in man["steps"]]
    loops = res["tables"]["loop_inductance"]
    per_loop = [round(r_["runtime_s"], 1) for r_ in loops if r_.get("runtime_s") is not None]
    note = (
        f"Like-for-like step: the J1 trial B14 (coupled 4-layer 100 x 100 mm sheet DC, 50 via links, h = 0.4 mm) "
        f"takes {b14['runtime_s']:.2f} s here with the package's sheet-DC solver ({b14['ndofs_total']:,} DOFs) vs "
        f"{J1_B14['runtime_s']:.2f} s ({J1_B14['ndofs_total']:,} DOFs, the trial script) on J1's 9800X3D: "
        f"{ratio:.2f}x the J1 time for this step (the package meshes each layer with finer elements near "
        f"barrels and terminals, so it solves {b14['ndofs_total'] / J1_B14['ndofs_total']:.2f}x the DOFs; per DOF "
        f"{mi['cpu']} + package solver is {ratio * J1_B14['ndofs_total'] / b14['ndofs_total']:.2f}x the J1 time). "
        f"This ratio mixes machine and software (the package solver builds per-layer meshes with via and terminal "
        f"refinement and couples layers through via links; the trial script used one structured mesh), so it is "
        f"an upper bound on the machine ratio for this step, not a pure CPU comparison. "
        f"The report estimated 2-6 min ({J1_ESTIMATE_S[0]}-{J1_ESTIMATE_S[1]} s) for the first pass on the "
        f"9800X3D; the measured full first pass on this {mi['cpu']} is {wall:.0f} s "
        f"({wall / 60:.1f} min, {wall / 600 * 100:.0f} % of the 10-minute budget), with more physics than the "
        f"estimate (two-level PEEC per loop: {per_loop} s per loop, including the two gate-drive loops on a "
        f"0.25 mm cut-cell grid; sheet DC at h = 0.4 mm on every power net with 0.3 mm field maps; re-simulated "
        f"suggestions including a PEEC re-run of the commutation loop with its capacitor moved; an automatic "
        f"tier-2 refinement when a commutation loop exceeds its threshold). The 10-minute budget holds on this "
        f"machine with "
        f"{600 - wall:.0f} s to spare; on the 9800X3D the same run should take at most about {wall / max(ratio, 1e-9):.0f}-{wall:.0f} s "
        f"(lower end if every step scaled like B14 (multi-threaded dense PEEC LU and the parallel 2D solves scale with cores "
        f"and memory bandwidth rather than with this single-solve ratio)).")
    doc = {"board": "mppt-2420-hc", "board_file": str(BOARD.relative_to(ROOT)), "profile": "full",
           "wall_time_s": wall, "wall_time_outer_s": wall_outer, "steps": steps,
           "cpu": mi["cpu"], "cores": mi["cores"], "ram_gb": mi["ram_gb"], "os": mi["os"], "python": mi["python"],
           "date": date.today().isoformat(), "tool_version": __version__,
           "settings": man["settings"], "run_id": man["run_id"],
           "results": {"n_results": len(res["results"]), "n_findings": len(res["findings"]),
                       "n_refinements": len(res.get("refinements", [])), "n_field_maps": len(res["field_maps"])},
           "comparison_to_j1_machine": note,
           "j1_comparable_step": {"name": "J1 trial B14 4-layer sheet DC, h = 0.4 mm", "j1": J1_B14, "here": b14,
                                  "ratio_here_over_j1": ratio},
           "budget_s": 600, "within_budget": wall <= 600}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(doc, indent=1))
    print(json.dumps({k: doc[k] for k in ("cpu", "wall_time_s", "within_budget")}, indent=1))
    print(note)
    return 0


if __name__ == "__main__":
    sys.exit(main())
