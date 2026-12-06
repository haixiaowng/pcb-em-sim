#!/usr/bin/env python3
"""J10 gate (nice-to-haves 1 and 2): Joule-heating thermal map and PDN impedance |Z(f)|.

- Benchmarks T1 (2.5D heat spreading vs an exact solution) and P1 (plane-pair cavity: first resonance vs
  f_mn = c / (2 sqrt(er)) sqrt((m/a)^2 + (n/b)^2), and low-frequency |Z| vs 1/(2 pi f C)) are PASS within 5 %.
- `analyse --analyses dc,thermal,pdn` on the primary board: per-layer temperature maps, T_rise results with
  provenance, a pdn_Z table over frequency, both in report.html.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (DATASHEETS, MPPT, check, check_provenance, finish, is_num, load_json,  # noqa: E402
                     require_env, tmpdir, tool)

require_env()
out = tmpdir("J10")
tool("benchmarks", "--quick", "--only", "T1,P1", "--json", out / "b.json", timeout=240)
b = load_json(out / "b.json", "benchmarks JSON")
for bid in ("T1", "P1"):
    rows = [r for r in b.get("rows", []) if r.get("benchmark") == bid]
    check(rows, f"benchmark {bid} has no rows")
    for r in rows:
        check(r.get("status") == "PASS", f"{bid} {r.get('quantity')}: status {r.get('status')}")
        check(is_num(r.get("error_pct")) and abs(r["error_pct"]) <= 5, f"{bid} {r.get('quantity')}: error {r.get('error_pct')} % > 5 %")
        check_provenance(r.get("provenance"), f"{bid} {r.get('quantity')}")

run = out / "run"
tool("analyse", MPPT, "--datasheets", DATASHEETS, "--profile", "smoke", "--analyses", "dc,thermal,pdn", "--out", run, timeout=240)
res = load_json(run / "results.json", "results")
results = res.get("results", [])
tr = [r for r in results if r.get("quantity") == "T_rise"]
check(tr, "no T_rise results")
for r in tr:
    check(is_num(r.get("value")) and 0 <= r["value"] < 500 and r.get("unit") == "K", f"T_rise {r.get('id')}: implausible value/unit {r.get('value')} {r.get('unit')}")
    check_provenance(r.get("provenance"), f"T_rise {r.get('id')}")
tmaps = {m.get("layer") for m in res.get("field_maps", []) if m.get("quantity") == "T"}
check(len(tmaps) >= 4, f"temperature maps for {len(tmaps)} layers, expected 4")
pdn = (res.get("tables") or {}).get("pdn_impedance") or []
check(pdn, "results.json tables.pdn_impedance missing")
for row in pdn[:3]:
    f, z = row.get("frequency_hz"), row.get("z_ohm")
    check(isinstance(f, list) and isinstance(z, list) and len(f) == len(z) >= 50, "pdn_impedance row needs frequency_hz and z_ohm arrays (>= 50 points)")
    if isinstance(f, list) and len(f) > 1:
        check(all(f[i] < f[i + 1] for i in range(len(f) - 1)), "pdn frequencies not increasing")
html = (run / "report.html").read_text(errors="replace")
check("PDN" in html and ("T_rise" in html or "temperature" in html.lower()), "report.html lacks the PDN plot or the thermal map")
finish("J10")
