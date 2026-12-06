#!/usr/bin/env python3
"""J4 gate: tier 0/1 electrostatic, DC and AC-R solvers through the benchmark suite (V1, V2, V3, V4, V6, V7).

Runs `pcb-em-sim benchmarks --quick --only V1,V2,V3,V4,V6,V7 --json ...` and checks every row against
the pinned references (src/pcb_em_sim/data/reference_values.json) and the SELF-REF labelling rules.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import check, check_bench, finish, is_num, load_json, require_env, tmpdir, tool  # noqa: E402

require_env()
out = tmpdir("J4")
js = out / "bench.json"
r = tool("benchmarks", "--quick", "--only", "V1,V2,V3,V4,V6,V7", "--json", js, "--maps-dir", out / "maps", timeout=540)
b = load_json(js, "benchmarks JSON")
check(b.get("schema") == "pcbem.benchmarks/1", f"schema is {b.get('schema')!r}")
check(b.get("profile") == "quick", "profile should be 'quick'")
rows = check_bench(b, ["V1a", "V1b", "V2", "V3", "V4a", "V4b", "V6a", "V6b", "V6c", "V7a", "V7b"])

# printed table: labels visible, no PASS label on self-ref cases
txt = r.stdout
check("SELF-REF" in txt.upper(), "printed table has no SELF-REF label")
for line in txt.splitlines():
    if line.strip().startswith(("V3", "V4b", "V6b", "V6c", "V7b", "V1b")):
        check(" PASS" not in line.upper(), f"self-ref case printed as PASS: {line.strip()}")

# physics sanity on self-ref rows (their values must be physical, not just converged)
v3 = {q: rows.get(("V3", q), {}).get("tool_value") for q in ("Z0_even", "Z0_odd", "C11", "C12")}
if all(is_num(v) for v in v3.values()):
    check(v3["Z0_even"] > v3["Z0_odd"] > 0, f"V3: expected Z0_even > Z0_odd > 0, got {v3}")
    check(v3["C11"] > 0 and v3["C12"] < 0, f"V3: Maxwell capacitance matrix signs wrong (C11>0, C12<0): {v3}")
v1b = rows.get(("V1b", "Z0"), {}).get("tool_value")
if is_num(v1b):
    check(49.0 < v1b < 51.5, f"V1b (t = 35 µm) Z0 {v1b} outside 49-51.5 Ω (J1 measured 50.155 Ω)")
for bid in ("V6b", "V6c"):
    v = rows.get((bid, "Rac_Rdc"), {}).get("tool_value")
    check(is_num(v) and v > 1.0, f"{bid}: Rac/Rdc {v} should exceed 1 at its frequency")
probes = [rows.get(("V4b", f"V_probe{i}"), {}).get("tool_value") for i in range(1, 10)]
check(all(is_num(p) for p in probes) and len(set(round(p, 12) for p in probes)) > 1, "V4b: probe voltages missing or all equal")

finish("J4")
