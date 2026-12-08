"""Unit tests of the local web UI backend (pcb_em_sim.ui.server / scene) through Starlette's TestClient.

The browser side is covered by the locked Playwright gate tests/functional/test_J8.py.
"""
from __future__ import annotations

import io
import json
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from pcb_em_sim.errors import PcbEmError  # noqa: E402
from pcb_em_sim.ui.scene import build_scene, scene_summary  # noqa: E402
from pcb_em_sim.ui.server import create_app, serve, write_stackup_yaml  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
MPPT = ROOT / "examples" / "boards" / "mppt-2420-hc" / "mppt-2420-hc.kicad_pcb"
DS = ROOT / "examples" / "datasheets"


@pytest.fixture()
def client(tmp_path):
    return TestClient(create_app(tmp_path / "runs")), tmp_path / "runs"


@pytest.fixture(scope="module")
def mppt_upload(tmp_path_factory):
    runs = tmp_path_factory.mktemp("ui") / "runs"
    c = TestClient(create_app(runs))
    with open(MPPT, "rb") as fb, open(DS / "lm5107.pdf", "rb") as fd:
        r = c.post("/api/upload", files=[("files", (MPPT.name, fb)), ("files", ("lm5107.pdf", fd))])
    d = r.json()
    assert r.status_code == 200 and d["ok"], d
    return c, runs, d


def test_index_and_static_are_local(client):
    c, _ = client
    html = c.get("/").text
    assert 'data-testid="board-view"' in html and "upload-input" in html
    # no external URLs anywhere in the shipped frontend
    for f in (ROOT / "src/pcb_em_sim/ui/static").iterdir():
        if f.suffix in (".html", ".js", ".css"):
            txt = f.read_text()
            assert "http://" not in txt.replace("http://127.0.0.1", "") and "https://" not in txt, f.name
    assert c.get("/static/app.js").status_code == 200
    assert c.get("/favicon.ico").status_code == 200


def test_upload_summary_and_datasheets(mppt_upload):
    _c, _runs, d = mppt_upload
    s = d["summary"]
    assert (s["n_copper_layers"], s["n_nets"], s["n_footprints"]) == (4, 99, 172)
    assert any(a["field"].startswith("er[") for a in s["assumptions"])          # defaults are listed
    vals = d["datasheets"]["values"]
    assert any(v["file"] == "lm5107.pdf" and v["page"] for v in vals)


def test_upload_rejects_bad_files(client, tmp_path):
    c, _ = client
    r = c.post("/api/upload", files=[("files", ("notes.txt", io.BytesIO(b"hello")))]).json()
    assert not r["ok"] and r["error"].startswith("notes.txt: unsupported file type")
    r = c.post("/api/upload", files=[("files", ("fake.pdf", io.BytesIO(b"not a pdf")))]).json()
    assert not r["ok"] and "fake.pdf" in r["error"]
    bad = tmp_path / "bad.kicad_pcb"
    bad.write_text("(kicad_pcb (version 20171130)\n (general (thickness 1.6)\n")
    with open(bad, "rb") as f:
        r = c.post("/api/upload", files=[("files", ("bad.kicad_pcb", f))]).json()
    assert not r["ok"] and "bad.kicad_pcb" in r["error"] and "line" in r["error"], r
    assert "/" not in r["error"].split(":")[0]           # the server path is not shown, only the file name


def test_upload_zip_traversal_refused(client):
    c, _ = client
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../evil.gbr", "G04*")
    r = c.post("/api/upload", files=[("files", ("gerbers.zip", io.BytesIO(buf.getvalue())))]).json()
    assert not r["ok"] and "gerbers.zip" in r["error"] and "traversal" in r["error"]


def test_scene_binary(mppt_upload):
    c, _runs, d = mppt_upload
    blob = c.get(f"/api/uploads/{d['upload_id']}/scene").content
    h = scene_summary(blob)
    assert [L["name"] for L in h["layers"]] == ["Top", "GND", "3V3", "Bottom"]
    n = int.from_bytes(blob[:4], "little")
    assert (len(blob) - 4 - n) == 8 * h["n_vertices"]                 # float32 x, y
    assert h["n_vertices"] % 3 == 0 or h["outline"][1] % 2 == 0
    assert abs(h["size_mm"][0] - 100) < 1 and h["footprints"] and h["pads"]
    for L in h["layers"]:
        assert sum(c_ for _, _, c_ in L["nets"]) == L["count"]


def test_build_scene_small_geometry():
    geo = {"bbox_m": [0, 0, 0.01, 0.01], "encoding": "nested", "nets": ["A"],
           "layers": [{"name": "F.Cu", "nets": [{"net": "A", "polygons": [
               {"exterior": [[0, 0], [0.01, 0], [0.01, 0.01], [0, 0.01]], "holes": [[[0.004, 0.004], [0.006, 0.004], [0.006, 0.006], [0.004, 0.006]]]}]}]}],
           "outline": {"polygons": [{"exterior": [[0, 0], [0.01, 0], [0.01, 0.01], [0, 0.01]]}]},
           "vias": [{"x": 0.002, "y": 0.002, "d": 6e-4, "drill": 3e-4, "net": "A"}], "holes": [], "pads": [],
           "footprints": []}
    blob = build_scene(geo)
    h = scene_summary(blob)
    import numpy as np
    n = int.from_bytes(blob[:4], "little")
    v = np.frombuffer(blob[4 + n:], dtype=np.float32).reshape(-1, 2)
    L = h["layers"][0]
    tri = v[L["start"]:L["start"] + L["count"]].reshape(-1, 3, 2).astype(float)
    a, b = tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
    area = 0.5 * np.abs(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]).sum()
    assert area == pytest.approx(100 - 4, rel=1e-6)                   # mm^2, the hole is not filled
    assert h["holes"][1] == 12 * 3 and h["outline"][1] == 8


def test_stackup_yaml_only_edited_values(tmp_path):
    bj = {"stackup": [{"name": "F.Cu", "type": "copper"}, {"name": "d1", "type": "dielectric"},
                      {"name": "B.Cu", "type": "copper"}]}
    p = tmp_path / "s.yaml"
    write_stackup_yaml(p, bj, {"d1": {"er": 4.2}})
    import yaml
    doc = yaml.safe_load(p.read_text())
    assert doc["layers"][1] == {"name": "d1", "type": "dielectric", "er": 4.2}
    assert doc["layers"][0] == {"name": "F.Cu", "type": "copper"}
    with pytest.raises(PcbEmError):
        write_stackup_yaml(p, bj, {"d1": {"er": 0.5}})


def test_stackup_edit_reimports_as_user(mppt_upload):
    c, _runs, d = mppt_upload
    die = next(L["name"] for L in d["summary"]["stackup"] if L["type"] == "dielectric")
    r = c.post(f"/api/uploads/{d['upload_id']}/stackup", json={"edits": {die: {"er": 4.1}}}).json()
    assert r["ok"], r
    L = next(L for L in r["summary"]["stackup"] if L["name"] == die)
    assert L["er"] == pytest.approx(4.1) and L["sources"]["er"] == "user"
    c.post(f"/api/uploads/{d['upload_id']}/stackup", json={"edits": {}})


def test_thresholds_and_overrides(mppt_upload):
    c, runs, d = mppt_upload
    th = c.get("/api/thresholds").json()["thresholds"]
    k = next(iter(th))
    r = c.post(f"/api/uploads/{d['upload_id']}/thresholds", json={"values": {k: th[k]["value"] * 2}}).json()
    assert r["ok"] and r["n"] == 1
    assert c.post(f"/api/uploads/{d['upload_id']}/thresholds", json={"values": {"nope": 1}}).json()["ok"] is False
    v = d["datasheets"]["values"][0]
    r = c.post(f"/api/uploads/{d['upload_id']}/overrides", json={"rows": [{**v, "status": "confirmed"}]}).json()
    assert r["ok"] and r["n"] == 1
    up = runs / ".ui" / "uploads" / d["upload_id"]
    assert "confirmed" in (up / "datasheet_overrides_user.yaml").read_text()
    sel = [x for x in r["datasheets"]["values"] if x["parameter"] == v["parameter"] and x["part"] == v["part"]]
    assert sel and sel[0]["status"] == "confirmed"


def _fake_run(runs: Path, rid: str, status: str, pid: int | None = None) -> Path:
    p = runs / rid
    (p / "maps").mkdir(parents=True)
    man = {"schema": "pcbem.run/1", "run_id": rid, "created": "2026-12-08T00:00:00", "status": status,
           "board": {"name": "demo", "path": "/x/demo.kicad_pcb"}, "settings": {"profile": "smoke", "analyses": ["dc"]},
           "steps": [{"name": "import", "status": "done", "elapsed_s": 1.0, "started": "x", "message": ""}],
           "wall_time_s": 2.0, "pid": pid}
    (p / "manifest.json").write_text(json.dumps(man))
    (p / "results.json").write_text(json.dumps({"findings": [{"id": "a"}], "field_maps": [
        {"id": "m1", "file": "maps/m1.json", "unit": "V", "min": 0, "max": 1}]}))
    (p / "maps" / "m1.json").write_text(json.dumps({"nx": 1, "ny": 1, "values": [[0.5]]}))
    (p / "report.html").write_text("<html>" + "x" * 6000 + "</html>")
    return p


def test_runs_list_files_and_downloads(client):
    c, runs = client
    _fake_run(runs, "cli-run", "done")
    _fake_run(runs, "ghost", "running", pid=None)
    rows = {r["run_id"]: r for r in c.get("/api/runs").json()["runs"]}
    assert rows["cli-run"]["status"] == "done" and rows["cli-run"]["n_findings"] == 1
    assert rows["ghost"]["status"] == "stale"                        # running without a live process
    assert c.get("/api/runs/cli-run/map/m1").json()["values"] == [[0.5]]
    assert c.get("/api/runs/cli-run/map/../../etc").status_code in (200, 404)
    assert c.get("/api/runs/cli-run/map/nope").json()["ok"] is False
    r = c.get("/api/runs/cli-run/report.html")
    assert "attachment" in r.headers["content-disposition"] and "<html" in r.text
    z = zipfile.ZipFile(io.BytesIO(c.get("/api/runs/cli-run/zip").content))
    assert {"cli-run/manifest.json", "cli-run/results.json"} <= set(z.namelist())
    r = c.get("/api/runs/..%2F..%2Fetc/manifest")
    assert r.status_code == 404 or r.json().get("ok") is False


def test_cancel_marks_stale_run_cancelled(client):
    c, runs = client
    p = _fake_run(runs, "dead", "running", pid=None)
    assert c.post("/api/runs/dead/cancel").json()["ok"]
    assert json.loads((p / "manifest.json").read_text())["status"] == "cancelled"


def test_cancel_terminates_process_group(client):
    c, runs = client
    st = c.app.state.st
    p = _fake_run(runs, "live", "running")
    # a long sleeper in its own process group stands in for the analyse child (it ignores the manifest)
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    st.procs["live"] = sleeper
    man = json.loads((p / "manifest.json").read_text())
    man["pid"] = sleeper.pid
    (p / "manifest.json").write_text(json.dumps(man))
    assert c.post("/api/runs/live/cancel").json()["ok"]
    sleeper.wait(timeout=15)
    t0 = time.time()
    while time.time() - t0 < 10 and json.loads((p / "manifest.json").read_text())["status"] != "cancelled":
        time.sleep(0.2)
    assert json.loads((p / "manifest.json").read_text())["status"] == "cancelled"


def test_verification_endpoint_has_pass_and_selfref(client):
    c, _ = client
    d = c.get("/api/verification").json()
    st = {r["status"] for r in d["rows"]}
    assert {"PASS", "SELF-REF"} <= st and d["created"]
    assert {"V1a", "V8b"} <= {r["benchmark"] for r in d["rows"]}


def test_export_reference_benchmark_zip(client):
    c, _ = client
    d = c.post("/api/export-reference", json={"benchmark": "V1a"}).json()
    assert d["ok"], d
    z = zipfile.ZipFile(io.BytesIO(c.get(d["url"]).content))
    names = z.namelist()
    assert any(n.endswith("V1a_mph.py") for n in names) and any(n.endswith("V1a_model.json") for n in names)


def test_serve_refuses_non_loopback(tmp_path):
    with pytest.raises(PcbEmError, match="127.0.0.1 only"):
        serve(port=0, runs=tmp_path, open_browser=False, host="0.0.0.0")


def test_non_loopback_client_refused(tmp_path):
    c = TestClient(create_app(tmp_path / "runs"), client=("10.0.0.5", 1234))
    assert c.get("/api/info").status_code == 403


def test_gerber_zip_upload(client, tmp_path):
    c, _ = client
    gdir = ROOT / "examples" / "boards" / "esp32-poe-m1" / "Gerbers"
    zp = tmp_path / "esp32_gerbers.zip"
    with zipfile.ZipFile(zp, "w") as z:
        for f in sorted(gdir.iterdir()):
            z.write(f, f"Gerbers/{f.name}")
    with open(zp, "rb") as f:
        d = c.post("/api/upload", files=[("files", (zp.name, f))]).json()
    assert d["ok"], d
    s = d["summary"]
    assert s["source"]["format"] == "gerber" and s["n_copper_layers"] == 4
    blob = c.get(f"/api/uploads/{d['upload_id']}/scene").content
    assert scene_summary(blob)["n_vertices"] > 1000


def test_datasheet_pdf_served_inline(mppt_upload):
    c, _runs, d = mppt_upload
    r = c.get(f"/api/uploads/{d['upload_id']}/pdf/lm5107.pdf")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf" and r.content[:4] == b"%PDF"
    assert c.get(f"/api/uploads/{d['upload_id']}/pdf/nothere.pdf").json().get("ok") is False


def test_host_and_origin_checks(tmp_path):
    """DNS rebinding (foreign Host) and cross-site POSTs (foreign Origin) are refused; same-origin requests pass."""
    from fastapi.testclient import TestClient

    from pcb_em_sim.ui.server import _host_name, create_app
    c = TestClient(create_app(tmp_path / "runs"))
    assert c.get("/api/info").status_code == 200
    assert c.get("/api/info", headers={"host": "127.0.0.1:8765"}).status_code == 200
    assert c.get("/api/info", headers={"host": "localhost:8765"}).status_code == 200
    assert c.get("/api/info", headers={"host": "evil.example:8765"}).status_code == 403
    assert c.post("/api/runs", json={}, headers={"origin": "https://evil.example"}).status_code == 403
    assert c.post("/api/runs", json={}, headers={"origin": "null"}).status_code == 403
    assert c.post("/api/runs", json={}, headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert c.post("/api/runs", json={}, headers={"origin": "http://127.0.0.1:8765"}).status_code == 200
    assert (_host_name("[::1]:80"), _host_name("LOCALHOST"), _host_name("a.b:1")) == ("::1", "localhost", "a.b")
