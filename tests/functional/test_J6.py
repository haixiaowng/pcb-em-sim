#!/usr/bin/env python3
"""J6 gate: export-reference (MPh, comsolbatch Java, PyAEDT) and verify (CSV + COMSOL text), full benchmark record.

1. docs/verification/benchmarks_full.json: full-profile run of V1-V8 on this machine, every row within tolerance.
2. `export-reference --all`: per benchmark the model JSON and three scripts; every number of the model's
   geometry/materials/excitations/probes appears in each script; Python scripts parse; CSV header present.
3. `verify --refs`: synthetic references that should pass -> PASS rows, exit 0; that should fail -> FAIL rows,
   exit != 0; both in the CSV format and the COMSOL plain-text format.
"""
import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (BENCH_SPEC, ROOT, check, check_bench, die, finish, is_num, load_json, machine_cpu,  # noqa: E402
                     read_map_csv, require_env, resolve, tmpdir, tool)

require_env()
out = tmpdir("J6")

# ---- 1. committed full run ----
full_path = ROOT / "docs" / "verification" / "benchmarks_full.json"
full = load_json(full_path, "committed full benchmark run")
check(full.get("profile") == "full", "benchmarks_full.json: profile must be 'full'")
cpu = (full.get("machine") or {}).get("cpu", "")
check(cpu and cpu == machine_cpu(), f"benchmarks_full.json was not run on this machine (cpu {cpu!r} vs {machine_cpu()!r})")
check_bench(full, list(BENCH_SPEC))
check(not [r for r in full.get("rows", []) if r.get("status") == "FAIL"], "benchmarks_full.json contains FAIL rows")

# ---- 2. export-reference ----
NUM = re.compile(r"(?<![A-Za-z_])[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?")
HEADER = "benchmark_id,quantity,unit,value,x,y,z,source,solver,solver_version,mesh_info"
exp_dir = out / "export"
tool("export-reference", "--all", "--out", exp_dir, timeout=300)


def numbers(obj, acc):
    if isinstance(obj, dict):
        for v in obj.values():
            numbers(v, acc)
    elif isinstance(obj, list):
        for v in obj:
            numbers(v, acc)
    elif is_num(obj) and obj != 0:
        acc.append(float(obj))
    return acc


for bid in BENCH_SPEC:
    model_p = exp_dir / f"{bid}_model.json"
    files = {"mph": exp_dir / f"{bid}_mph.py", "java": exp_dir / f"{bid}_comsol.java", "pyaedt": exp_dir / f"{bid}_pyaedt.py"}
    if not check(model_p.exists(), f"export-reference: {model_p.name} missing"):
        continue
    m = load_json(model_p, f"{bid} model")
    check(m.get("schema") == "pcbem.reference_model/1", f"{bid}: model schema {m.get('schema')!r}")
    for k in ("geometry", "materials", "excitations", "probes"):
        check(m.get(k), f"{bid}: model has no {k}")
    want = numbers({k: m.get(k) for k in ("geometry", "materials", "excitations", "probes")}, [])
    for kind, f in files.items():
        if not check(f.exists(), f"export-reference: {f.name} missing"):
            continue
        txt = f.read_text()
        if kind != "java":
            try:
                ast.parse(txt)
            except SyntaxError as e:
                check(False, f"{f.name} is not valid Python: {e}")
        else:
            check("class " in txt and "model" in txt, f"{f.name} does not look like a COMSOL Java model file")
        check(HEADER in txt, f"{f.name} does not write the documented reference CSV header")
        have = [abs(float(x)) for x in NUM.findall(txt)]
        missing = [w for w in want if not any(abs(abs(w) - h) <= 1e-6 * abs(w) for h in have)]
        check(not missing, f"{f.name}: {len(missing)} model numbers not found in the script, e.g. {missing[:5]}")

# ---- 3. verify with synthetic references ----
bj = out / "bench.json"
tool("benchmarks", "--quick", "--only", "V1,V2,V3,V8", "--json", bj, "--maps-dir", out / "maps", timeout=400)
bench = load_json(bj, "benchmarks JSON")
rows = [r for r in bench.get("rows", []) if is_num(r.get("tool_value"))]
scalars = [r for r in rows if not r["quantity"].endswith("L2")]
mrow = next((r for r in rows if r["benchmark"] == "V8b" and r.get("map_file")), None)
if mrow is None:
    die("V8b row with map_file missing in benchmarks JSON")
mheader, mpts = read_map_csv(resolve(bj, mrow["map_file"]))


def write_refs(d, fmt, bad):
    d.mkdir(parents=True)
    by = {}
    for r in scalars:
        tol = r.get("tolerance_pct") or 3.0
        f = 1 + 0.3 * tol / 100
        if bad and r["benchmark"] == "V2" and r["quantity"] == "Z0":
            f = 1 + 3 * tol / 100
        by.setdefault(r["benchmark"], []).append((r["quantity"], r.get("unit") or "1", r["tool_value"] * f))
    for bid, qs in by.items():
        if fmt == "csv":
            lines = [HEADER] + [f"{bid},{q},{u},{v!r},,,,synthetic,test,0,none" for q, u, v in qs]
            (d / f"{bid}.csv").write_text("\n".join(lines) + "\n")
        else:
            head = ["% Model:              " + bid + ".mph", "% Version:            COMSOL 6.2.0.290",
                    "% Date:               Dec 6 2026, 12:00", "% Table:              Global Evaluation 1",
                    "% " + "    ".join(f"{q} ({u})" for q, u, _ in qs)]
            (d / f"{bid}.txt").write_text("\n".join(head + ["    ".join(repr(v) for _, _, v in qs)]) + "\n")
    s = 1.5 if bad else 1.02
    if fmt == "csv":
        lines = ["x,y,z,Hx,Hy,Hz"] + [",".join(repr(v) for v in (x, y, z, hx * s, hy * s, hz * s)) for x, y, z, hx, hy, hz in mpts]
        (d / "V8b_H.csv").write_text("\n".join(lines) + "\n")
    else:
        head = ["% Model:              V8b.mph", "% Version:            COMSOL 6.2.0.290", "% Date:               Dec 6 2026, 12:00",
                "% Dimension:          3", f"% Nodes:              {len(mpts)}", "% Expressions:        3",
                "% Description:        Magnetic field, x component, Magnetic field, y component, Magnetic field, z component",
                "% Length unit:        m",
                "% x                       y                        z                        mf.Hx (A/m)              mf.Hy (A/m)              mf.Hz (A/m)"]
        body = ["  ".join(f"{v:.12g}" for v in (x, y, z, hx * s, hy * s, hz * s)) for x, y, z, hx, hy, hz in mpts]
        (d / "V8b_H.txt").write_text("\n".join(head + body) + "\n")


SUM = re.compile(r"(\d+)\s+passed,\s+(\d+)\s+failed", re.I)
for fmt in ("csv", "comsol"):
    good, bad = out / f"refs_good_{fmt}", out / f"refs_bad_{fmt}"
    write_refs(good, fmt, False)
    write_refs(bad, fmt, True)
    r = tool("verify", "--refs", good, "--results", bj, expect_ok=False, timeout=300)
    txt = r.stdout + r.stderr
    m = SUM.search(txt)
    check(r.returncode == 0, f"verify ({fmt}, passing data) exited {r.returncode}:\n{txt[-1500:]}")
    check(m and int(m.group(2)) == 0 and int(m.group(1)) >= len(scalars), f"verify ({fmt}, passing data): summary line wrong: {m.group(0) if m else 'missing'}")
    fail_rows = [l for l in txt.splitlines() if re.match(r"\s*\|?\s*V\d", l) and re.search(r"\bFAIL\b", l)]
    check("PASS" in txt and not fail_rows, f"verify ({fmt}, passing data): expected PASS rows and no FAIL rows, got {fail_rows[:3]}")
    check(re.search(r"V8b.*(L2|map)", txt, re.I), f"verify ({fmt}): no map (relative L2) row for V8b")
    r = tool("verify", "--refs", bad, "--results", bj, expect_ok=False, timeout=300)
    txt = r.stdout + r.stderr
    m = SUM.search(txt)
    check(r.returncode != 0, f"verify ({fmt}, failing data) exited 0")
    check(m and int(m.group(2)) >= 2, f"verify ({fmt}, failing data): expected >= 2 failures (V2 Z0, V8b map), summary {m.group(0) if m else 'missing'}")
    check(re.search(r"V2.*Z0.*FAIL", txt), f"verify ({fmt}, failing data): no FAIL row for V2 Z0")
    check("Traceback" not in txt, f"verify ({fmt}) printed a traceback")

finish("J6")
