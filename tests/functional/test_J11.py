#!/usr/bin/env python3
"""J11 gate (nice-to-have 4): compare two runs (before/after a design change).

Two smoke DC runs of the primary board, the second with 70 µm instead of 35 µm copper (stackup.yaml), then
`pcb-em-sim compare RUN_A RUN_B --out DIR` -> compare.json with a findings diff and per-layer map differences.
IR drops must fall in run B. Also checks the UI has a compare view (Playwright, under the tool env).
"""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import MPPT, PY, check, die, finish, is_num, load_json, require_env, tmpdir, tool, tool_cmd  # noqa: E402

require_env()
out = tmpdir("J11")
stack = out / "stackup_70um.yaml"
lines = ["board_thickness_m: 1.6e-3", "layers:"]
names = ["Top", "GND", "3V3", "Bottom"]
for i, n in enumerate(names):
    lines.append(f"  - {{name: {n}, type: copper, thickness_m: 70e-6}}")
    if i < 3:
        lines.append(f"  - {{name: d{i+1}, type: dielectric, thickness_m: 0.48e-3, er: 4.4, loss_tangent: 0.02}}")
stack.write_text("\n".join(lines) + "\n")
runs = out / "runs"
a, b = runs / "a_35um", runs / "b_70um"
tool("analyse", MPPT, "--profile", "smoke", "--analyses", "dc", "--out", a, timeout=150)
tool("analyse", MPPT, "--profile", "smoke", "--analyses", "dc", "--stackup", stack, "--out", b, timeout=150)
tool("compare", a, b, "--out", out / "cmp", timeout=120)
c = load_json(out / "cmp" / "compare.json", "compare.json")
check(c.get("schema") == "pcbem.compare/1", f"compare schema {c.get('schema')!r}")
fd = c.get("findings_diff") or {}
for k in ("added", "removed", "changed", "unchanged"):
    check(isinstance(fd.get(k), list), f"findings_diff.{k} missing")
md = c.get("map_diffs") or []
check(len({m.get("layer") for m in md}) >= 4, "map_diffs should cover the 4 copper layers")
for m in md:
    check(m.get("file") and (out / "cmp" / m["file"]).exists(), f"map diff file missing: {m.get('file')}")
rd = [r for r in c.get("result_diffs", []) if r.get("quantity") == "ir_drop"]
check(rd, "result_diffs has no ir_drop entries")
dec = [r for r in rd if is_num(r.get("a")) and is_num(r.get("b")) and r["b"] < r["a"]]
check(len(dec) >= max(1, len(rd) // 2), "doubling the copper thickness did not lower the IR drops in the comparison")
check((out / "cmp" / "compare.html").exists(), "compare.html (static diff report) missing")

# UI compare view
script = out / "ui_compare.py"
script.write_text(f'''
import socket, subprocess, sys, time
from playwright.sync_api import sync_playwright
s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
srv = subprocess.Popen({tool_cmd("ui", "--no-browser", "--runs", runs)!r} + ["--port", str(port)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
t0 = time.time()
while time.time() - t0 < 90:
    line = srv.stdout.readline()
    if "Serving on" in line: break
else:
    print("ui did not start"); sys.exit(3)
errs = []
with sync_playwright() as p:
    br = p.chromium.launch(); pg = br.new_page(viewport={{"width": 1600, "height": 1000}})
    pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    pg.goto(f"http://127.0.0.1:{{port}}/?compare=a_35um,b_70um"); pg.wait_for_load_state("networkidle")
    cv = pg.locator("[data-testid=compare-view]").first
    cv.wait_for(state="visible", timeout=30000)
    txt = cv.inner_text()
    pg.screenshot(path={str(Path(__file__).resolve().parents[2] / "docs" / "screenshots" / "ui_10_compare.png")!r})
    br.close()
srv.terminate()
if errs: print("console errors:", errs[:3]); sys.exit(4)
if "ir" not in txt.lower(): print("compare view does not show IR drop differences"); sys.exit(5)
print("ui compare ok")
''')
r = subprocess.run([str(PY), str(script)], capture_output=True, text=True, timeout=200, env=dict(os.environ))
check(r.returncode == 0, f"UI compare view check failed: {r.stdout[-800:]} {r.stderr[-800:]}")
finish("J11")
