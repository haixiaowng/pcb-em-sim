#!/usr/bin/env python3
"""Write docs/verification/example_refs/: a SYNTHETIC reference folder in the formats a first real COMSOL run
produces, for the worked example in docs/verification/README.md.

* ``V2.txt``   COMSOL Results > Table export (Global Evaluation), Z0 in ohm;
* ``V5b.txt``  COMSOL table export with the loop inductances in nH (two SELF-REF rows of the tool);
* ``V1b.csv``  the export-reference CSV format (what the generated scripts write);
* ``V8b_H.txt`` COMSOL Results > Export > Data, ``% Length unit: mm``, physics-prefixed columns, on a 45 x 45 grid
  that does not coincide with the tool's 41 x 41 map (so ``verify`` interpolates). The field is the exact
  Biot-Savart field of the V8b filament (``polygon_field``), i.e. what a converged COMSOL Edge Current model gives.

The scalar values are NOT COMSOL results: they are plausible numbers (within a fraction of a percent of the exact
or converged values) chosen to show the formats and the table; replace the folder with your own refs/.

    python scripts/make_verify_example.py
    pcb-em-sim verify --refs docs/verification/example_refs --results docs/verification/benchmarks_full.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from pcb_em_sim.solvers.biot_savart import polygon_field

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "verification" / "example_refs"
HEADER = "benchmark_id,quantity,unit,value,x,y,z,source,solver,solver_version,mesh_info"
STAMP = ["% Version:            COMSOL 6.2.0.290", "% Date:               Dec 7 2026, 10:00"]
NOTE = "% Description:        SYNTHETIC example for docs/verification/README.md (not a COMSOL result)"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "V2.txt").write_text("\n".join(["% Model:              V2.mph", *STAMP, NOTE,
                                           "% Table:              Global Evaluation 1 - Z0", "% Z0 (Ω)",
                                           "47.951"]) + "\n", encoding="utf-8")
    (OUT / "V5b.txt").write_text("\n".join(["% Model:              V5b.mph", *STAMP, NOTE,
                                            "% Table:              Global Evaluation 1 - loop inductance",
                                            "% mesh_scale (1)   L_dc (nH)    L_1MHz (nH)",
                                            "1                  22.31        6.548",
                                            "0.5                22.27        6.531"]) + "\n", encoding="utf-8")
    (OUT / "V1b.csv").write_text(f"{HEADER}\nV1b,Z0,ohm,50.21,,,,SYNTHETIC example (not a COMSOL result),"
                                 "COMSOL Multiphysics,6.2.0.290,mesh1 61044 elements\n"
                                 "V1b,eeff,1,3.2991,,,,SYNTHETIC example (not a COMSOL result),"
                                 "COMSOL Multiphysics,6.2.0.290,mesh1 61044 elements\n", encoding="utf-8")
    m = json.loads((ROOT / "docs" / "verification" / "reference_scripts" / "V8b_model.json").read_text())
    corners = [[g["x0"], g["y0"], g["z0"]] for g in m["geometry"] if g["type"] == "segment"]
    current = next(x["value"] for x in m["excitations"] if x["type"] == "current")
    xs = np.linspace(-12.0, 12.0, 45)                                     # mm, 0.545 mm: not the tool grid
    X, Y = np.meshgrid(xs, xs)
    pts = np.column_stack([X.ravel(), Y.ravel(), np.full(X.size, 5.0)]) * 1e-3
    H = polygon_field(corners, current, pts)
    lines = ["% Model:              V8b.mph", *STAMP, NOTE, "% Dimension:          3",
             f"% Nodes:              {len(pts)}", "% Expressions:        3", "% Length unit:        mm",
             "% x                       y                        z                        mf.Hx (A/m)              "
             "mf.Hy (A/m)              mf.Hz (A/m)"]
    lines += [f"{x * 1e3:<24.10g} {y * 1e3:<24.10g} {z * 1e3:<24.10g} {hx:<24.12g} {hy:<24.12g} {hz:.12g}"
              for (x, y, z), (hx, hy, hz) in zip(pts, H)]
    (OUT / "V8b_H.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
