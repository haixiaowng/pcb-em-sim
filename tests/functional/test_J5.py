#!/usr/bin/env python3
"""J5 gate: in-house filament PEEC (loop L, AC), Biot-Savart H maps, tier-2 DOLFINx (V5, V8).

Runs `pcb-em-sim benchmarks --quick --only V5,V8 --json ... --maps-dir ...`, checks the rows against the pinned
references and recomputes the V8b map error independently with an exact Biot-Savart (stdlib only).
"""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (check, check_bench, finish, is_num, load_json, read_map_csv, references,  # noqa: E402
                     require_env, resolve, tmpdir, tool)

require_env()
out = tmpdir("J5")
js = out / "bench.json"
tool("benchmarks", "--quick", "--only", "V5,V8", "--json", js, "--maps-dir", out / "maps", timeout=540)
b = load_json(js, "benchmarks JSON")
rows = check_bench(b, ["V5a", "V5b", "V8a", "V8b"])

# tier and engine labelling
r = rows.get(("V5a", "L_dc"), {})
p = r.get("provenance") or {}
check(p.get("tier") == 1 and "peec" in str(p.get("method", "")).lower(), f"V5a L_dc must come from the tier-1 PEEC, provenance {p}")
check("fasthenry" not in str(p.get("solver", "")).lower(), "V5a L_dc must not come from FastHenry (optional external validator only)")
r = rows.get(("V5a", "L_dc_tier2"), {})
p = r.get("provenance") or {}
check(p.get("tier") == 2 and "dolfinx" in str(p.get("solver", "")).lower(), f"V5a L_dc_tier2 must come from DOLFINx (tier 2), provenance {p}")
check(is_num(p.get("dofs")) and p["dofs"] > 0, "V5a L_dc_tier2: provenance.dofs missing")
p5b = rows.get(("V5b", "L_1MHz"), {}).get("provenance") or {}
check(is_num(p5b.get("frequency_hz")) and abs(p5b["frequency_hz"] - 1e6) < 1, "V5b L_1MHz: provenance.frequency_hz != 1e6")
l_dc, l_ac = rows.get(("V5b", "L_dc"), {}).get("tool_value"), rows.get(("V5b", "L_1MHz"), {}).get("tool_value")
if is_num(l_dc) and is_num(l_ac):
    check(0 < l_ac < l_dc, f"V5b: L(1 MHz) {l_ac} should be below L(DC) {l_dc} (current redistribution)")

# ---- V8b map: independent exact Biot-Savart check ----
ref = references()[("V8b", "H_peak")]
corners = ref["geometry"]["loop_corners_m"]
row = rows.get(("V8b", "map_L2"), {}) or rows.get(("V8b", "H_peak"), {})
mf = row.get("map_file") or rows.get(("V8b", "H_peak"), {}).get("map_file")
if check(mf, "V8b: map_file missing"):
    path = resolve(js, mf)
    if check(path.exists(), f"V8b map file not found: {path}"):
        header, pts = read_map_csv(path)
        check([h.lower() for h in header[:6]] == ["x", "y", "z", "hx", "hy", "hz"], f"V8b map header {header} != x,y,z,Hx,Hy,Hz")
        check(len(pts) == 41 * 41, f"V8b map has {len(pts)} points, expected 41 x 41 = 1681")

        def bs(obs):
            H = [0.0, 0.0, 0.0]
            n = len(corners)
            for i in range(n):
                p1, p2 = corners[i], corners[(i + 1) % n]
                r1 = [obs[k] - p1[k] for k in range(3)]
                r2 = [obs[k] - p2[k] for k in range(3)]
                n1, n2 = math.sqrt(sum(c * c for c in r1)), math.sqrt(sum(c * c for c in r2))
                cr = [r1[1] * r2[2] - r1[2] * r2[1], r1[2] * r2[0] - r1[0] * r2[2], r1[0] * r2[1] - r1[1] * r2[0]]
                den = n1 * n2 * (n1 * n2 + sum(r1[k] * r2[k] for k in range(3)))
                if den > 0:
                    for k in range(3):
                        H[k] += cr[k] * (n1 + n2) / den / (4 * math.pi)
            return H
        num = den = 0.0
        for x, y, z, hx, hy, hz in pts:
            e = bs((x, y, z))
            num += (hx - e[0]) ** 2 + (hy - e[1]) ** 2 + (hz - e[2]) ** 2
            den += e[0] ** 2 + e[1] ** 2 + e[2] ** 2
        l2 = math.sqrt(num / den) if den else 1.0
        print(f"  V8b map relative L2 (independent check): {l2*100:.3f} %")
        check(l2 <= 0.10, f"V8b map relative L2 {l2*100:.2f} % > 10 %")
        zs = {round(p[2], 9) for p in pts}
        check(zs == {round(ref['geometry']['map']['z_m'], 9)}, f"V8b map not at z = 5 mm: {sorted(zs)[:3]}")

finish("J5")
