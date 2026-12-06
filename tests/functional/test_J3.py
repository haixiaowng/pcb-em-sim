#!/usr/bin/env python3
"""J3 gate: datasheet extraction with page provenance, overrides round trip, licence hygiene.

Runs `pcb-em-sim datasheets examples/datasheets --board <primary> ...` offline (ANTHROPIC_API_KEY removed) and
checks the values the planner recorded by hand (tests/functional/expected_datasheets.json).
"""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (DATASHEETS, FUNC, MPPT, PY, check, finish, is_num, load_json, rel_err,  # noqa: E402
                     require_env, tmpdir, tool)

require_env()
exp = load_json(FUNC / "expected_datasheets.json", "expected datasheet values")
tol = exp["rel_tol"]
env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
out = tmpdir("J3")

tool("datasheets", DATASHEETS, "--board", MPPT, "--out", out, "--json", out / "v.json", env=env, timeout=400)
d = load_json(out / "v.json", "datasheet values")
check(d.get("schema") == "pcbem.datasheet_values/1", f"schema is {d.get('schema')!r}")
check((out / "datasheet_values.json").exists(), "datasheet_values.json not written to --out")
check((out / "datasheet_overrides.yaml").exists(), "datasheet_overrides.yaml not written to --out")
values = d.get("values", [])
check(len(values) >= 13, f"only {len(values)} values extracted")

for v in values:
    where = f"value {v.get('file')}:{v.get('parameter')}"
    check(isinstance(v.get("page"), int) and v["page"] >= 1, f"{where}: page missing")
    bb = v.get("bbox")
    check(isinstance(bb, list) and len(bb) == 4 and all(is_num(x) for x in bb), f"{where}: bbox must be 4 numbers, got {bb}")
    check(isinstance(v.get("text"), str) and v["text"].strip(), f"{where}: matched text missing")
    check(is_num(v.get("confidence")) and 0 <= v["confidence"] <= 1, f"{where}: confidence not in [0, 1]")
    check(v.get("method") != "llm_cited", f"{where}: llm_cited value although ANTHROPIC_API_KEY was not set")

for e in exp["values"]:
    hits = [v for v in values if v.get("file") == e["file"] and v.get("parameter") == e["parameter"]
            and is_num(v.get("value")) and rel_err(v["value"], e["value"]) <= tol]
    ok = check(hits, f"{e['file']}: {e['parameter']} = {e['value']} {e['unit']} not found (expected on pages {e['pages']})")
    if ok:
        check(any(v.get("page") in e["pages"] for v in hits),
              f"{e['file']}: {e['parameter']} found but cited on page(s) {[v.get('page') for v in hits]}, expected one of {e['pages']}")
# The board uses LMR16006X: the accepted f_sw for lmr16006.pdf must be 700 kHz, not 2.1 MHz.
acc = [v for v in values if v.get("file") == "lmr16006.pdf" and v.get("parameter") == "f_sw" and v.get("status") in ("accepted", "confirmed")]
check(acc and all(abs(v["value"] - 700e3) < 1e3 for v in acc), f"lmr16006 accepted f_sw should be the X variant's 700 kHz, got {[v.get('value') for v in acc]}")

for s in exp["sections"]:
    hits = [x for x in d.get("sections", []) if x.get("file") == s["file"] and x.get("kind") == s["kind"]]
    check(any(x.get("page") in s["pages"] for x in hits), f"{s['file']}: section {s['kind']} not found on page {s['pages']}")
pins = [p for p in d.get("pins", []) if p.get("file") == "tps62a02a.pdf" and p.get("page") == 3]
check(len(pins) >= 4, f"tps62a02a.pdf: expected >= 4 pin-function rows from page 3, got {len(pins)}")

# ---- overrides round trip ----
ov = out / "my_overrides.yaml"
ov.write_text("overrides:\n  - {file: lmr16006.pdf, part: LMR16006X, parameter: f_sw, value: 2.1e6, unit: Hz, status: overridden, note: test}\n")
tool("datasheets", DATASHEETS, "--board", MPPT, "--overrides", ov, "--out", out / "o", "--json", out / "v2.json", env=env, timeout=400)
d2 = load_json(out / "v2.json", "datasheet values with overrides")
o = [v for v in d2.get("values", []) if v.get("file") == "lmr16006.pdf" and v.get("parameter") == "f_sw" and v.get("status") == "overridden"]
check(o and abs(o[0]["value"] - 2.1e6) < 1, f"override not applied: {o}")
if o:
    check(is_num(o[0].get("original_value")) and abs(o[0]["original_value"] - 700e3) < 1e3, "overridden value lost original_value (700 kHz)")
    check(o[0].get("page") in (1, 5, 6), "overridden value lost its page provenance")

# ---- licence hygiene: no PyMuPDF / marker in the environment ----
r = subprocess.run([str(PY), "-c", "import importlib.util as u; print([m for m in ('fitz','pymupdf','marker') if u.find_spec(m)])"],
                   capture_output=True, text=True, timeout=120)
check(r.stdout.strip() == "[]", f"AGPL/restricted packages importable in the environment: {r.stdout.strip()} {r.stderr[-300:]}")

finish("J3")
