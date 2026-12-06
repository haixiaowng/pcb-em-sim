#!/usr/bin/env python3
"""J8 gate: headless Playwright test of the local web UI (Chromium, plus a WebKit/Safari-engine pass).

Started with the system python3; it re-executes itself with the tool environment's interpreter
($PCBEM_PYTHON), which must have `playwright` and its chromium + webkit browsers installed.
DOM hooks: docs/design/interfaces.md section 9. Screenshots go to docs/screenshots/ui_*.png.
"""
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (DATASHEETS, MPPT, PY, ROOT, check, die, finish, is_num, load_json, rel_err,  # noqa: E402
                     require_env, tmpdir, tool_cmd)

if os.environ.get("PCBEM_J8_INNER") != "1":
    require_env()
    r = subprocess.run([str(PY), "-c", "import playwright.sync_api"], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        die(f"playwright is not installed in the tool environment ({PY}): {r.stderr.strip()[-400:]}")
    env = dict(os.environ, PCBEM_J8_INNER="1")
    os.execve(str(PY), [str(PY), str(Path(__file__).resolve())], env)

from playwright.sync_api import sync_playwright  # noqa: E402

SHOTS = ROOT / "docs" / "screenshots"
SHOTS.mkdir(parents=True, exist_ok=True)
runs = tmpdir("J8_runs")
work = tmpdir("J8_work")

# A CLI-written run that the UI must list and open (runs in parallel with the UI run).
cli_run = runs / "cli-run"
cli = subprocess.Popen(tool_cmd("analyse", MPPT, "--datasheets", DATASHEETS, "--profile", "smoke", "--out", cli_run),
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=str(ROOT))

s = socket.socket()
s.bind(("127.0.0.1", 0))
port = s.getsockname()[1]
s.close()
srv = subprocess.Popen(tool_cmd("ui", "--port", port, "--runs", runs, "--no-browser"), stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, text=True, cwd=str(ROOT))
srv_log = []
ready = threading.Event()


def pump():
    for line in srv.stdout:
        srv_log.append(line)
        if f"Serving on http://127.0.0.1:{port}" in line:
            ready.set()


threading.Thread(target=pump, daemon=True).start()
if not ready.wait(90):
    srv.kill()
    die(f"`pcb-em-sim ui` did not print 'Serving on http://127.0.0.1:{port}' within 90 s:\n{''.join(srv_log)[-2000:]}")
URL = f"http://127.0.0.1:{port}/"
print("UI at", URL, flush=True)

console_errors, external = [], []
phase = {"bad_file": False}


def attach(page, tag):
    def on_console(m):
        if m.type == "error" and not phase["bad_file"]:
            console_errors.append(f"[{tag}] {m.text}")
    page.on("console", on_console)
    page.on("pageerror", lambda e: console_errors.append(f"[{tag}] pageerror: {e}"))

    def on_req(req):
        host = re.sub(r"^[a-z]+://", "", req.url).split("/")[0].split(":")[0]
        if req.url.startswith(("http://", "https://", "ws://", "wss://")) and host not in ("127.0.0.1", "localhost"):
            external.append(req.url)
    page.on("request", on_req)


def tid(page, name):
    return page.locator(f"[data-testid={name}]")


def show(page, name, tab=None, timeout=15000):
    loc = tid(page, name).first
    if tab and not loc.is_visible():
        t = tid(page, tab).first
        if t.count():
            t.click()
    loc.wait_for(state="visible", timeout=timeout)
    return loc


def goto_tab(page, tab):
    t = tid(page, tab).first
    if t.count() and t.is_visible():
        t.click()
        page.wait_for_timeout(300)


def shot(page, name):
    page.screenshot(path=str(SHOTS / f"ui_{name}.png"), full_page=False)


def wait_status(page, want, timeout_s):
    t0 = time.time()
    txt = ""
    while time.time() - t0 < timeout_s:
        txt = (tid(page, "run-status").first.inner_text() or "").lower()
        if want in txt:
            return True
        if "failed" in txt and want != "failed":
            die(f"run failed in the UI: {txt}\nserver log:\n{''.join(srv_log)[-2000:]}")
        time.sleep(1)
    die(f"run status did not become '{want}' within {timeout_s} s (last: {txt!r})")


def newest_done_run(exclude):
    best = None
    for m in runs.glob("**/manifest.json"):
        if m.parent == exclude:
            continue
        try:
            d = json.loads(m.read_text())
        except Exception:  # noqa: BLE001
            continue
        if d.get("status") == "done" and (best is None or m.stat().st_mtime > best[0]):
            best = (m.stat().st_mtime, m.parent)
    return best[1] if best else None


with sync_playwright() as p:
    try:
        browser = p.chromium.launch()
    except Exception as e:  # noqa: BLE001
        die(f"cannot launch Playwright chromium (run `python -m playwright install chromium webkit` in the env): {e}")
    ctx = browser.new_context(viewport={"width": 1600, "height": 1000}, accept_downloads=True)
    page = ctx.new_page()
    attach(page, "chromium")
    t0 = time.time()
    page.goto(URL)
    page.wait_for_load_state("networkidle")
    print(f"  page loaded in {time.time()-t0:.1f} s")

    # ---- upload board + datasheets, import summary ----
    goto_tab(page, "tab-upload")
    tid(page, "upload-input").first.set_input_files([str(MPPT), str(DATASHEETS / "lm5107.pdf"), str(DATASHEETS / "lmr16006.pdf")])
    summ = show(page, "import-summary", "tab-upload", timeout=60000)
    st = summ.inner_text()
    for n in ("4", "99", "172"):
        check(re.search(rf"\b{n}\b", st), f"import summary does not show {n} (layers / nets / components): {st[:300]!r}")
    check(re.search(r"default", st, re.I) or tid(page, "stackup-table").count(), "import summary does not flag stackup defaults")
    shot(page, "01_import")
    if tid(page, "datasheet-table").count():
        dt = tid(page, "datasheet-table").first.inner_text()
        check(re.search(r"lm5107|lmr16006", dt, re.I), "datasheet table does not list the uploaded datasheets")

    # ---- run analyse (smoke) ----
    show(page, "profile-select", "tab-upload").select_option("smoke")
    show(page, "start-run", "tab-upload").click()
    show(page, "run-status", timeout=30000)
    check(tid(page, "step-progress").count() > 0, "no per-step progress shown while running")
    wait_status(page, "done", 300)
    shot(page, "02_run_done")
    ui_run = newest_done_run(cli_run)
    if ui_run is None:
        die("the UI run did not write a run folder with status 'done' into --runs")
    res = load_json(ui_run / "results.json", "UI run results")

    # ---- board view, layers ----
    bv = show(page, "board-view", "tab-board", timeout=30000)
    toggles = tid(page, "layer-toggle")
    check(toggles.count() == 4, f"expected 4 layer toggles, found {toggles.count()}")
    if toggles.count():
        lay = toggles.nth(0).get_attribute("data-layer")
        before = bv.get_attribute("data-visible-layers") or ""
        toggles.nth(0).click()
        page.wait_for_timeout(400)
        after = bv.get_attribute("data-visible-layers") or ""
        check(lay in before.split(",") and lay not in after.split(","), f"layer toggle {lay} did not hide the layer ({before!r} -> {after!r})")
        toggles.nth(0).click()
        page.wait_for_timeout(400)
        check(lay in (bv.get_attribute("data-visible-layers") or "").split(","), "layer toggle did not show the layer again")

    # ---- field map + colour bar ----
    fsel = show(page, "field-select", "tab-board")
    maps = {m["id"]: m for m in res.get("field_maps", [])}
    opts = [o for o in fsel.locator("option").evaluate_all("els => els.map(e => e.value)") if o in maps]
    check(len(opts) >= 4, f"field-select offers {len(opts)} field maps from results.json (expected >= 4)")
    if opts:
        m = maps[opts[0]]
        fsel.select_option(opts[0])
        page.wait_for_timeout(800)
        cb = show(page, "colorbar")
        unit = cb.get_attribute("data-unit") or ""
        check(unit == m.get("unit"), f"colour bar unit {unit!r} != results.json {m.get('unit')!r}")
        for k in ("min", "max"):
            v = cb.get_attribute(f"data-{k}")
            check(v is not None and is_num(float(v)) and rel_err(float(v), m[k]) < 1e-6, f"colour bar {k} {v} != results.json {m[k]}")
        ct = cb.inner_text()
        check(unit and (unit in ct or unit.replace("^2", "²").replace("^3", "³") in ct), f"colour bar text does not show the unit {unit!r}: {ct!r}")
        shot(page, "03_field_map")

    # ---- findings ----
    fs = res.get("findings", [])
    items = tid(page, "finding")
    if not items.count() and tid(page, "tab-results").count():
        tid(page, "tab-results").first.click()
    check(items.count() == len(fs), f"UI shows {items.count()} findings, results.json has {len(fs)}")
    byid = {f["id"]: f for f in fs}
    for i in range(items.count()):
        el = items.nth(i)
        f = byid.get(el.get_attribute("data-finding-id"))
        if check(f is not None, f"UI finding {el.get_attribute('data-finding-id')} not in results.json"):
            v = el.get_attribute("data-value")
            check(v is not None and rel_err(float(v), f["value"]) < 1e-9, f"finding {f['id']}: UI value {v} != results.json {f['value']}")
    if items.count():
        el = items.nth(0)
        f = byid.get(el.get_attribute("data-finding-id"), {})
        el.click()
        tx, ty = f["location"]["x_m"] * 1e3, f["location"]["y_m"] * 1e3
        ok, cx, cy = False, None, None
        for _ in range(30):
            page.wait_for_timeout(100)
            cx, cy = float(bv.get_attribute("data-center-x-mm") or "nan"), float(bv.get_attribute("data-center-y-mm") or "nan")
            if abs(cx - tx) <= 1.0 and abs(cy - ty) <= 1.0:
                ok = True
                break
        check(ok, f"clicking finding {f.get('id')} did not centre the view on ({tx:.2f}, {ty:.2f}) mm; centre is ({cx}, {cy})")
        prov = show(page, "provenance").inner_text()
        rp = next((r["provenance"] for r in res["results"] if r["id"] == f.get("result_id")), {})
        for k in ("method", "solver"):
            check(str(rp.get(k, "")) in prov, f"provenance panel does not show {k} {rp.get(k)!r}")
        check(re.search(r"mesh|dof", prov, re.I), "provenance panel does not show the mesh / DOFs")
        shot(page, "04_finding")

    # ---- load an existing (CLI-written) run ----
    try:
        cli.wait(timeout=300)
    except subprocess.TimeoutExpired:
        cli.kill()
        die("the CLI smoke run for the runs list did not finish in 300 s")
    check(cli.returncode == 0, f"CLI smoke run failed: {cli.stdout.read()[-1500:] if cli.stdout else ''}")
    cli_res = load_json(cli_run / "results.json", "CLI run results")
    cli_id = load_json(cli_run / "manifest.json", "CLI manifest").get("run_id")
    page.reload()
    page.wait_for_load_state("networkidle")
    show(page, "runs-tab").click()
    rows = tid(page, "run-row")
    rows.first.wait_for(state="visible", timeout=15000)
    check(rows.count() >= 2, f"runs list shows {rows.count()} runs, expected >= 2 (UI run + CLI run)")
    row = page.locator(f"[data-testid=run-row][data-run-id='{cli_id}']")
    if check(row.count() == 1, f"CLI run {cli_id} not in the runs list"):
        rt = row.inner_text()
        check(re.search(r"mppt|2420", rt, re.I) and re.search(r"done", rt, re.I), f"run row lacks board name / status: {rt!r}")
        row.click()
        page.wait_for_timeout(1500)
        if not tid(page, "finding").first.is_visible():
            for t in ("tab-board", "tab-results"):
                if tid(page, t).count():
                    tid(page, t).first.click()
        check(tid(page, "finding").count() == len(cli_res.get("findings", [])), "opened CLI run: findings count differs from its results.json")
        shot(page, "05_loaded_run")

    # ---- verification ----
    show(page, "tab-verification").click()
    vt = show(page, "verification-table", timeout=20000).inner_text()
    check(re.search(r"self-ref", vt, re.I) and "PASS" in vt.upper(), "verification table lacks PASS and SELF-REF labels")
    check(re.search(r"V1", vt) and re.search(r"V8", vt), "verification table does not list V1..V8")
    shot(page, "06_verification")

    # ---- downloads ----
    for t in ("tab-board", "tab-results"):
        if not tid(page, "download-report").first.is_visible() and tid(page, t).count():
            tid(page, t).first.click()
    with page.expect_download(timeout=60000) as d:
        show(page, "download-report").click()
    rep = Path(d.value.path()).read_text(errors="replace")
    check("<html" in rep.lower() and len(rep) > 5000, "downloaded report is not an HTML report")
    with page.expect_download(timeout=120000) as d:
        show(page, "download-run-zip").click()
    try:
        names = zipfile.ZipFile(d.value.path()).namelist()
        check(any(n.endswith("manifest.json") for n in names) and any(n.endswith("results.json") for n in names), "run zip lacks manifest/results")
    except zipfile.BadZipFile:
        check(False, "downloaded run folder is not a zip")

    # ---- cancel a run ----
    goto_tab(page, "tab-upload")
    tid(page, "upload-input").first.set_input_files([str(MPPT)])
    show(page, "import-summary", "tab-upload", timeout=60000)
    show(page, "profile-select", "tab-upload").select_option("smoke")
    show(page, "start-run", "tab-upload").click()
    page.wait_for_timeout(3000)
    show(page, "cancel-run").click()
    wait_status(page, "cancelled", 60)
    shot(page, "07_cancelled")
    check(srv.poll() is None, "UI server died after cancelling a run")

    check(not console_errors, f"browser console errors: {console_errors[:5]}")
    check(not external, f"requests left 127.0.0.1 (UI must be fully offline): {external[:5]}")

    # ---- bad file: clear error naming the file ----
    phase["bad_file"] = True
    bad = work / "notes.txt"
    bad.write_text("not a board")
    goto_tab(page, "tab-upload")
    tid(page, "upload-input").first.set_input_files([str(bad)])
    err = show(page, "error-message", timeout=15000).inner_text()
    check("notes.txt" in err, f"error message does not name the bad file: {err!r}")
    shot(page, "08_bad_file")
    browser.close()

    # ---- WebKit (Safari engine) pass ----
    phase["bad_file"] = False
    try:
        wk = p.webkit.launch()
    except Exception as e:  # noqa: BLE001
        die(f"cannot launch Playwright webkit (Safari engine): {e}")
    wpage = wk.new_page(viewport={"width": 1440, "height": 900})
    attach(wpage, "webkit")
    wpage.goto(URL)
    wpage.wait_for_load_state("networkidle")
    show(wpage, "runs-tab").click()
    wrow = wpage.locator(f"[data-testid=run-row][data-run-id='{cli_id}']")
    if check(wrow.count() == 1, "webkit: CLI run not listed"):
        wrow.click()
        wpage.wait_for_timeout(1500)
        show(wpage, "board-view", "tab-board", timeout=30000)
        check(tid(wpage, "layer-toggle").count() == 4, "webkit: layer toggles missing")
        wpage.screenshot(path=str(SHOTS / "ui_09_webkit.png"))
    wk.close()
    check(not console_errors, f"webkit console errors: {console_errors[:5]}")

srv.terminate()
try:
    srv.wait(timeout=10)
except subprocess.TimeoutExpired:
    srv.kill()
check(len(list(SHOTS.glob("ui_*.png"))) >= 8, "fewer than 8 screenshots saved to docs/screenshots/")
finish("J8")
