#!/usr/bin/env python3
"""Build the two committed `pcb-em-sim compare` examples on LibreSolar MPPT 2420 HC (smoke profile, DC only).

1. ``docs/analysis/compare_copper/``: 35 µm (board file) vs 70 µm copper on all four layers (stackup.yaml).
2. ``docs/analysis/compare_vias/``: a real geometry change. The 35 µm run's top finding suggests (and rejects,
   after re-simulating it) four stitching vias next to the /DCDC_HV+ hot spot on 3V3. This script writes a copy of
   the board with exactly those vias added as KiCad blind vias, analyses it and compares, so the re-simulated
   "after" value of run A can be checked against a full run on the modified board.

Only ``compare.json`` and the self-contained ``compare.html`` (+ the modified board's via list) are committed;
the run folders go to ``--work`` (default ``runs/compare_examples``).

    ~/opt/envs/pcbem/bin/python scripts/make_compare_examples.py
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOARD = ROOT / "examples" / "boards" / "mppt-2420-hc" / "mppt-2420-hc.kicad_pcb"
OUT = ROOT / "docs" / "analysis"

STACKUP_70UM = """board_thickness_m: 1.6e-3
layers:
  - {name: Top, type: copper, thickness_m: 70e-6}
  - {name: d1, type: dielectric, thickness_m: 0.48e-3, er: 4.4, loss_tangent: 0.02}
  - {name: GND, type: copper, thickness_m: 70e-6}
  - {name: d2, type: dielectric, thickness_m: 0.48e-3, er: 4.4, loss_tangent: 0.02}
  - {name: 3V3, type: copper, thickness_m: 70e-6}
  - {name: d3, type: dielectric, thickness_m: 0.48e-3, er: 4.4, loss_tangent: 0.02}
  - {name: Bottom, type: copper, thickness_m: 70e-6}
"""


def tool(*args: str) -> None:
    cmd = [sys.executable, "-m", "pcb_em_sim", *args]
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, cwd=ROOT)


def add_vias(board_text: str, net: str, vias: list[dict]) -> str:
    """Insert KiCad 5 blind vias (in mm) of ``net`` before the board's closing parenthesis."""
    m = re.search(r"\(net (\d+) \"?%s\"?\)" % re.escape(net), board_text)
    if not m:
        raise SystemExit(f"net {net} not found in {BOARD}")
    code = m.group(1)
    lines = []
    for v in vias:
        size = 2 * float(v["drill_m"]) * 1e3          # annular ring: pad 2 x drill
        lay = " ".join(v["layers"])
        lines.append(f"  (via blind (at {v['x'] * 1e3:.4f} {v['y'] * 1e3:.4f}) (size {size:.3f}) "
                     f"(drill {float(v['drill_m']) * 1e3:.3f}) (layers {lay}) (net {code}))")
    i = board_text.rstrip().rfind(")")
    return board_text[:i] + "\n".join(lines) + "\n" + board_text[i:]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--work", type=Path, default=ROOT / "runs" / "compare_examples")
    a = ap.parse_args()
    w = a.work
    w.mkdir(parents=True, exist_ok=True)
    common = ["--profile", "smoke", "--analyses", "dc"]
    ra, rb, rc = w / "mppt_35um", w / "mppt_70um", w / "mppt_35um_vias"
    tool("analyse", str(BOARD), *common, "--out", str(ra))
    (w / "stackup_70um.yaml").write_text(STACKUP_70UM)
    tool("analyse", str(BOARD), *common, "--stackup", str(w / "stackup_70um.yaml"), "--out", str(rb))

    # the add-vias alternative of the top finding of run A, applied to a copy of the board
    res = json.loads((ra / "results.json").read_text())
    f = next(x for x in res["findings"] if (x.get("suggestion") or {}).get("rejected_alternative", {}).get("action")
             == "add_vias")
    alt = f["suggestion"]["rejected_alternative"]
    vias = alt["modification"]["vias"]
    net = f["nets"][0]
    mod = w / "mppt-2420-hc_vias.kicad_pcb"
    mod.write_text(add_vias(BOARD.read_text(), net, vias))
    tool("analyse", str(mod), *common, "--out", str(rc))

    for name, (x, y) in {"compare_copper": (ra, rb), "compare_vias": (ra, rc)}.items():
        tmp = w / name
        tool("compare", str(x), str(y), "--out", str(tmp))
        dst = OUT / name
        dst.mkdir(parents=True, exist_ok=True)
        for fn in ("compare.json", "compare.html"):
            shutil.copy2(tmp / fn, dst / fn)
    (OUT / "compare_vias" / "modification.json").write_text(json.dumps(
        {"board": str(BOARD.relative_to(ROOT)), "net": net, "finding": f["id"], "vias": vias,
         "rerun_of_suggestion": {"before": alt["before"], "after": alt["after"]}}, indent=1))
    print(f"wrote {OUT / 'compare_copper'} and {OUT / 'compare_vias'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
