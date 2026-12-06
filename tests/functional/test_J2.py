#!/usr/bin/env python3
"""J2 gate: environment, package, board model and importers (KiCad 5-9, Gerber+Excellon, stackup.yaml).

Checks through `pcb-em-sim import ... --json` (docs/design/interfaces.md section 3) against the facts the
planner read from the example boards (tests/functional/expected_boards.json).
"""
import re
import shutil
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (ROOT, ESP, ESP_GERBERS, MPPT, FUNC, check, die, fail, finish, is_num, load_json,  # noqa: E402
                     rel_err, require_env, tmpdir, tool)

exp = load_json(FUNC / "expected_boards.json", "expected boards")["boards"]

# ---- environment file pins every dependency ----
env_file = ROOT / "environment.yml"
if check(env_file.exists(), "environment.yml missing at the repository root"):
    in_deps = False
    unpinned = []
    n = 0
    for line in env_file.read_text().splitlines():
        s = line.split("#", 1)[0].rstrip()
        if re.match(r"^dependencies\s*:", s):
            in_deps = True
            continue
        if in_deps and re.match(r"^\S", s):
            in_deps = False
        m = re.match(r"^\s*-\s+(.+)$", s) if in_deps else None
        if not m:
            continue
        spec = m.group(1).strip()
        if spec.endswith(":") or spec == "pip:" or spec.startswith("pip:"):
            continue
        n += 1
        if not re.search(r"(==|=)\s*[0-9A-Za-z]", spec):
            unpinned.append(spec)
    check(n >= 10, f"environment.yml lists only {n} dependencies")
    check(not unpinned, f"environment.yml has unpinned dependencies: {unpinned}")
check((ROOT / "pyproject.toml").exists(), "pyproject.toml missing")

version = require_env()
print("pcb_em_sim", version)
r = tool("--version")
check(version in r.stdout + r.stderr, "`pcb-em-sim --version` does not print the package version")

# DOLFINx and the other solver libraries are importable in the environment
r = tool("--help")
for cmd in ("import", "analyse", "benchmarks", "verify", "export-reference", "ui", "datasheets"):
    check(cmd in r.stdout, f"`pcb-em-sim --help` does not list the command '{cmd}'")
import subprocess  # noqa: E402
from _common import PY  # noqa: E402
probe = subprocess.run([str(PY), "-c", "import dolfinx, gmsh, skfem, gerbonara, pdfplumber, scipy, numpy; print(dolfinx.__version__)"],
                       capture_output=True, text=True, timeout=300)
check(probe.returncode == 0, f"solver/import libraries not importable in the environment: {probe.stderr[-800:]}")

out = tmpdir("J2")


def summary(board, name, *extra):
    js = out / f"{name}.json"
    tool("import", board, *extra, "--json", js, timeout=180)
    return load_json(js, f"import summary {name}")


def common_checks(s, e, name, size_tol_mm=0.1):
    check(s.get("schema") == "pcbem.board_summary/1", f"{name}: schema is {s.get('schema')!r}")
    check(s.get("n_copper_layers") == e["n_copper_layers"], f"{name}: n_copper_layers {s.get('n_copper_layers')} != {e['n_copper_layers']}")
    size = s.get("board_size_m") or [0, 0]
    check(len(size) == 2 and all(abs(size[i] * 1e3 - e["board_size_mm"][i]) <= size_tol_mm for i in range(2)),
          f"{name}: board_size_m {size} != {e['board_size_mm']} mm")
    cl = s.get("copper_layers") or []
    check(len(cl) == e["n_copper_layers"], f"{name}: copper_layers has {len(cl)} entries")
    area_board = (e["board_size_mm"][0] * e["board_size_mm"][1]) * 1e-6
    for L in cl:
        a = L.get("copper_area_m2")
        check(is_num(a) and 0 < a <= area_board * 1.0001, f"{name}: layer {L.get('name')} copper_area_m2={a} not in (0, board area]")
    check(isinstance(s.get("assumptions"), list), f"{name}: assumptions list missing")
    for a in s.get("assumptions", []):
        check(all(k in a for k in ("field", "value", "reason")), f"{name}: assumption without field/value/reason: {a}")


# ---- primary board: KiCad 5, no stackup block ----
e = exp["mppt-2420-hc"]
s = summary(MPPT, "mppt")
common_checks(s, e, "mppt (KiCad 5)")
check([L.get("name") for L in s.get("copper_layers", [])] == e["copper_layer_names"],
      f"mppt: copper layer names/order {[L.get('name') for L in s.get('copper_layers', [])]} != {e['copper_layer_names']}")
check(s.get("n_nets") == e["n_nets"], f"mppt: n_nets {s.get('n_nets')} != {e['n_nets']} (named nets, net 0 excluded)")
check(s.get("n_footprints") == e["n_footprints"], f"mppt: n_footprints {s.get('n_footprints')} != {e['n_footprints']}")
check(s.get("n_vias") == e["n_vias"], f"mppt: n_vias {s.get('n_vias')} != {e['n_vias']}")
check(is_num(s.get("thickness_m")) and abs(s["thickness_m"] - 1.6e-3) < 1e-6, f"mppt: thickness_m {s.get('thickness_m')} != 1.6e-3")
vals = {f.get("value") for f in s.get("footprints", [])}
for p in e["parts"]:
    check(p in vals, f"mppt: footprint with value {p} not found")
bb = s.get("board_bbox_m") or [0, 0, 0, 0]
inside = [f for f in s.get("footprints", []) if is_num(f.get("x_m")) and bb[0] - 1e-3 <= f["x_m"] <= bb[2] + 1e-3 and bb[1] - 1e-3 <= f["y_m"] <= bb[3] + 1e-3]
check(len(inside) >= 0.9 * max(1, len(s.get("footprints", []))), "mppt: most footprint positions are outside the board bbox (frame/units wrong?)")
fields = " ".join(str(a.get("field", "")).lower() for a in s.get("assumptions", []))
check(re.search(r"\ber\b|epsilon|permittiv", fields), "mppt: no assumption flags the defaulted εr (file has no stackup block)")
check("loss" in fields or "tan" in fields, "mppt: no assumption flags the defaulted loss tangent")
check(re.search(r"thick|copper|weight", fields), "mppt: no assumption flags the defaulted copper/dielectric thickness")
diel = [L for L in s.get("stackup", []) if L.get("type") == "dielectric"]
check(diel and all(L.get("source") == "default" for L in diel), "mppt: dielectric stackup entries should have source 'default'")

# ---- second board: KiCad 7 with a full stackup ----
e = exp["esp32-poe-m1"]
k = summary(ESP, "esp_kicad")
common_checks(k, e, "esp32 (KiCad 7)")
check([L.get("name") for L in k.get("copper_layers", [])] == e["copper_layer_names"], "esp32: copper layer names/order wrong")
check(k.get("n_nets") == e["n_nets"], f"esp32: n_nets {k.get('n_nets')} != {e['n_nets']}")
check(k.get("n_footprints") == e["n_footprints"], f"esp32: n_footprints {k.get('n_footprints')} != {e['n_footprints']}")
check(k.get("n_vias") == e["n_vias"], f"esp32: n_vias {k.get('n_vias')} != {e['n_vias']}")
diel = [L for L in k.get("stackup", []) if L.get("type") == "dielectric"]
check(len(diel) == 3, f"esp32: expected 3 dielectric layers in the stackup, got {len(diel)}")
for L in diel:
    check(L.get("source") == "file", f"esp32: dielectric {L.get('name')} source {L.get('source')!r}, expected 'file'")
    check(is_num(L.get("er")) and abs(L["er"] - 4.5) < 1e-9, f"esp32: dielectric er {L.get('er')} != 4.5 (read from stackup block)")
    check(is_num(L.get("thickness_m")) and abs(L["thickness_m"] - 0.48e-3) < 1e-9, f"esp32: dielectric thickness {L.get('thickness_m')} != 0.48 mm")
    check(is_num(L.get("loss_tangent")) and abs(L["loss_tangent"] - 0.02) < 1e-9, "esp32: loss tangent not 0.02")

# ---- Gerber + Excellon (directory and zip) vs KiCad copper area ----
g = summary(ESP_GERBERS, "esp_gerber_dir")
common_checks(g, e, "esp32 (Gerber dir)", size_tol_mm=0.15)
zpath = out / "esp32_gerbers.zip"
with zipfile.ZipFile(zpath, "w") as z:
    for f in sorted(ESP_GERBERS.iterdir()):
        z.write(f, f"gerbers/{f.name}")
gz = summary(zpath, "esp_gerber_zip")
check(gz.get("n_copper_layers") == 4, "esp32 Gerber zip: n_copper_layers != 4")
for i, (lk, lg) in enumerate(zip(k.get("copper_layers", []), g.get("copper_layers", []))):
    ak, ag = lk.get("copper_area_m2"), lg.get("copper_area_m2")
    if is_num(ak) and is_num(ag):
        err = rel_err(ag, ak) * 100
        print(f"  copper area layer {i} {lk.get('name')}: KiCad {ak*1e6:.2f} mm2, Gerber {ag*1e6:.2f} mm2, diff {err:.3f} %")
        check(err <= 1.0, f"esp32 layer {lk.get('name')}: Gerber copper area differs from KiCad by {err:.2f} % (> 1 %)")
fields = " ".join(str(a.get("field", "")).lower() for a in g.get("assumptions", []))
check(re.search(r"\ber\b|epsilon|permittiv", fields), "esp32 Gerber (no .gbrjob): defaulted εr not flagged in assumptions")

# ---- user stackup.yaml overrides defaults ----
yml = out / "stackup.yaml"
yml.write_text("""board_thickness_m: 1.6e-3
layers:
  - {name: F.Cu, type: copper, thickness_m: 35e-6}
  - {name: core1, type: dielectric, thickness_m: 0.5e-3, er: 4.2, loss_tangent: 0.015, material: FR4}
  - {name: In1.Cu, type: copper, thickness_m: 17.5e-6}
  - {name: core2, type: dielectric, thickness_m: 0.5e-3, er: 4.2, loss_tangent: 0.015, material: FR4}
  - {name: In2.Cu, type: copper, thickness_m: 17.5e-6}
  - {name: core3, type: dielectric, thickness_m: 0.5e-3, er: 4.2, loss_tangent: 0.015, material: FR4}
  - {name: B.Cu, type: copper, thickness_m: 35e-6}
""")
u = summary(ESP_GERBERS, "esp_gerber_user", "--stackup", yml)
diel = [L for L in u.get("stackup", []) if L.get("type") == "dielectric"]
check(len(diel) == 3 and all(abs((L.get("er") or 0) - 4.2) < 1e-9 and L.get("source") == "user" for L in diel),
      f"stackup.yaml: dielectric er 4.2 with source 'user' expected, got {[(L.get('er'), L.get('source')) for L in diel]}")
cu = u.get("copper_layers", [])
check(len(cu) == 4 and is_num(cu[1].get("thickness_m")) and abs(cu[1]["thickness_m"] - 17.5e-6) < 1e-12,
      "stackup.yaml: inner copper thickness 17.5 µm not applied")

# ---- parse errors are reported with file and line ----
bad = out / "broken.kicad_pcb"
txt = MPPT.read_text()
bad.write_text(txt[: len(txt) // 2] + "\n  (segment (start 1 2) (end oops\n")
r = tool("import", bad, "--json", out / "bad.json", expect_ok=False, timeout=120)
msg = (r.stdout + r.stderr)
check(r.returncode != 0, "importing a truncated .kicad_pcb did not fail")
check("broken.kicad_pcb" in msg and re.search(r"line\s*\d+", msg, re.I), f"parse error message does not name the file and line: {msg[-400:]}")
check("Traceback" not in msg, "parse error printed a Python traceback instead of a clear message")
r = tool("import", out / "nonexistent.kicad_pcb", expect_ok=False, timeout=60)
check(r.returncode != 0 and "Traceback" not in r.stdout + r.stderr, "missing file: expected a clear error, non-zero exit")

shutil.rmtree(out, ignore_errors=True)
finish("J2")
