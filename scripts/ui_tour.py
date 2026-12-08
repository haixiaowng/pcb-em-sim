"""Drive the local web UI through its main views with Playwright, save screenshots and measure performance.

    ~/opt/envs/pcbem/bin/python scripts/ui_tour.py --runs RUNS_DIR --run RUN_ID [--refine] [--browser chromium|webkit]

Writes docs/screenshots/ui_tour_*.png and docs/timing/ui_performance.json (board open time, frame times while
panning and zooming, the WebGL renderer). RUN_ID must be a finished analyse run in RUNS_DIR (e.g. a smoke run of
the MPPT board). With --refine it also draws a region around the first hot loop and runs tier 2 on it.
"""
from __future__ import annotations

import argparse
import json
import platform
import socket
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SHOTS = ROOT / "docs" / "screenshots"
PERF = ROOT / "docs" / "timing" / "ui_performance.json"

PERF_JS = """async ([kind, n]) => {
  const el = document.querySelector('[data-testid=board-view]');
  const r = el.getBoundingClientRect();
  const times = [];
  let last = performance.now();
  return await new Promise((resolve) => {
    let i = 0;
    function frame(now) {
      times.push(now - last); last = now;
      const x = r.left + r.width / 2 + 120 * Math.sin(i / 9), y = r.top + r.height / 2 + 80 * Math.cos(i / 11);
      if (kind === 'zoom') el.dispatchEvent(new WheelEvent('wheel', {deltaY: (i % 40 < 20 ? -40 : 40), clientX: x, clientY: y, bubbles: true, cancelable: true}));
      else {
        if (i === 0) el.dispatchEvent(new MouseEvent('mousedown', {button: 0, clientX: x, clientY: y, bubbles: true}));
        window.dispatchEvent(new MouseEvent('mousemove', {clientX: x + 3 * i % 200, clientY: y, bubbles: true}));
      }
      if (++i < n) requestAnimationFrame(frame);
      else { if (kind !== 'zoom') window.dispatchEvent(new MouseEvent('mouseup', {clientX: x, clientY: y, bubbles: true})); resolve(times.slice(5)); }
    }
    requestAnimationFrame(frame);
  });
}"""


def stats(t):
    t = sorted(t)
    mean = sum(t) / len(t)
    return {"frames": len(t), "mean_ms": round(mean, 2), "p95_ms": round(t[int(0.95 * (len(t) - 1))], 2),
            "fps_mean": round(1000 / mean, 1)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--runs", type=Path, required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--refine", action="store_true")
    ap.add_argument("--browser", default="chromium")
    ap.add_argument("--headed", action="store_true", help="real window instead of headless")
    ap.add_argument("--no-gpu", dest="gpu", action="store_false", help="Chromium: keep the software WebGL renderer")
    a = ap.parse_args()
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    srv = subprocess.Popen([sys.executable, "-m", "pcb_em_sim", "ui", "--port", str(port), "--runs", str(a.runs),
                            "--no-browser"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    print(srv.stdout.readline().strip())
    errors = []
    SHOTS.mkdir(parents=True, exist_ok=True)
    perf = {}
    try:
        with sync_playwright() as p:
            # headless Chromium defaults to the SwiftShader software renderer; ask for the GPU (ANGLE/Metal on macOS)
            args = ["--use-angle=metal", "--enable-gpu", "--ignore-gpu-blocklist"] if (a.browser == "chromium" and a.gpu) else []
            b = getattr(p, a.browser).launch(headless=not a.headed, args=args)
            pg = b.new_page(viewport={"width": 1600, "height": 1000})
            pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            pg.on("pageerror", lambda e: errors.append(str(e)))
            t0 = time.time()
            pg.goto(f"http://127.0.0.1:{port}/#run={a.run}")
            pg.click("[data-testid=tab-board]")
            pg.wait_for_function("document.querySelectorAll('[data-testid=layer-toggle]').length > 0 && "
                                 "document.querySelector('#board-loading').hidden")
            perf["board_open_s"] = round(time.time() - t0, 2)
            perf["renderer"] = pg.evaluate("""() => { const gl = document.createElement('canvas').getContext('webgl');
                const e = gl && gl.getExtension('WEBGL_debug_renderer_info');
                return e ? gl.getParameter(e.UNMASKED_RENDERER_WEBGL) : (gl ? gl.getParameter(gl.RENDERER) : 'none'); }""")
            pg.keyboard.press("f")
            pg.wait_for_timeout(600)
            # the browser's own frame pacing with nothing to draw (headless Chromium throttles this)
            perf["raf_idle_fps"] = round(1000 / pg.evaluate("""() => new Promise(res => { const t = []; let l = performance.now(), i = 0;
                function f(n) { t.push(n - l); l = n; if (++i < 90) requestAnimationFrame(f); else res(t.slice(5).reduce((a, b) => a + b) / 85); }
                requestAnimationFrame(f); })"""), 1)
            perf["zoom"] = stats(pg.evaluate(PERF_JS, ["zoom", 180]))
            perf["pan"] = stats(pg.evaluate(PERF_JS, ["pan", 180]))
            pg.keyboard.press("f")
            pg.wait_for_timeout(600)
            res = json.loads((a.runs / a.run / "results.json").read_text())
            hmap = next((m["id"] for m in res["field_maps"] if m["quantity"] == "H"), None)
            if hmap:
                pg.select_option("[data-testid=field-select]", hmap)
                pg.wait_for_timeout(700)
                pg.screenshot(path=str(SHOTS / "ui_tour_01_H_map.png"))
            pg.select_option("[data-testid=field-select]", next(m["id"] for m in res["field_maps"] if m["quantity"] == "V_drop"))
            pg.select_option("#map-scale", "log")
            pg.wait_for_timeout(700)
            pg.screenshot(path=str(SHOTS / "ui_tour_02_ir_drop_log.png"))
            pg.select_option("#map-scale", "linear")
            xs = next((m["id"] for m in res["field_maps"] if m.get("frame") == "cross_section"), None)
            if xs:
                pg.select_option("[data-testid=field-select]", xs)
                pg.wait_for_timeout(700)
                pg.screenshot(path=str(SHOTS / "ui_tour_03_cross_section.png"))
                pg.click("#xs-close")
            # net search + highlight
            pg.select_option("[data-testid=field-select]", "")
            pg.keyboard.press("/")
            pg.keyboard.type("SW_NODE")
            pg.keyboard.press("Enter")
            pg.keyboard.press("Escape")
            pg.wait_for_timeout(500)
            pg.screenshot(path=str(SHOTS / "ui_tour_04_net_highlight.png"))
            pg.click("[data-testid=tab-results]")
            pg.wait_for_timeout(500)
            pg.screenshot(path=str(SHOTS / "ui_tour_05_results_tables.png"))
            if a.refine and res["tables"].get("loop_inductance"):
                lp = res["tables"]["loop_inductance"][0]
                x0, y0, x1, y1 = (v * 1e3 for v in lp["location"]["bbox_m"])
                pg.click("[data-testid=tab-board]")
                pg.keyboard.press("Escape")
                bv = pg.locator("[data-testid=board-view]")
                box = bv.bounding_box()
                cx, cy, z = (float(bv.get_attribute(k)) for k in ("data-center-x-mm", "data-center-y-mm", "data-zoom"))
                scr = lambda x, y: (box["x"] + (x - cx) * z + box["width"] / 2, box["y"] + (y - cy) * z + box["height"] / 2)  # noqa: E731
                pg.keyboard.press("r")
                pg.mouse.move(*scr(x0 - 1, y0 - 1))
                pg.mouse.down()
                pg.mouse.move(*scr(x1 + 1, y1 + 1), steps=8)
                pg.mouse.up()
                before = set(a.runs.glob(f"{a.run}__refine*"))
                pg.click("#region-refine")
                pg.locator("[data-testid=finding]").first.click()
                t1 = time.time()
                while time.time() - t1 < 400:
                    runs = [d / "manifest.json" for d in set(a.runs.glob(f"{a.run}__refine*")) - before
                            if (d / "manifest.json").exists()]
                    st = [json.loads(m.read_text()).get("status") for m in runs]
                    if st and all(x in ("done", "failed", "cancelled") for x in st):
                        break
                    time.sleep(2)
                pg.wait_for_timeout(2500)
                pg.click("[data-testid=tab-results]")
                pg.wait_for_timeout(800)
                pg.evaluate("""() => { const h = [...document.querySelectorAll('#results-wrap h2')]
                    .find((e) => e.textContent.startsWith('Tier-1 vs tier-2')); if (h) h.closest('.card').scrollIntoView({block: 'start'}); }""")
                pg.wait_for_timeout(300)
                pg.screenshot(path=str(SHOTS / "ui_tour_06_refinement.png"))
            pg.click("[data-testid=tab-verification]")
            pg.wait_for_selector("[data-testid=verification-table] tr")
            refs = sorted((ROOT / "docs" / "verification" / "example_refs").glob("*.*"))
            pg.set_input_files("#refs-input", [str(r) for r in refs])
            pg.wait_for_selector("#verify-out table", timeout=300000)
            pg.screenshot(path=str(SHOTS / "ui_tour_07_verify.png"))
            b.close()
    finally:
        srv.terminate()
    from pcb_em_sim.env import machine_info
    perf.update({"browser": a.browser, "headless": not a.headed, "board": a.run, "date": time.strftime("%Y-%m-%d"),
                 "machine": machine_info(), "python": platform.python_version(),
                 "note": "frame times measured with requestAnimationFrame while wheel-zooming / drag-panning the "
                         "4-layer 100 x 100 mm MPPT board (83k copper triangles, 172 reference labels); 'renderer' is the "
                         "WebGL backend (SwiftShader = CPU software rendering, as in a headless CI browser)"})
    PERF.parent.mkdir(parents=True, exist_ok=True)
    out = json.loads(PERF.read_text()) if PERF.exists() else {}
    out[f"{a.browser}{'' if a.headed else '_headless'}{'' if a.gpu or a.browser != 'chromium' else '_software_gl'}"] = perf
    PERF.write_text(json.dumps(out, indent=1))
    print(json.dumps(perf, indent=1))
    print("console errors:", errors)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
