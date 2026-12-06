"""Shared helpers for the locked functional tests (planner, job 108).

Tests run with the system python3 (stdlib only) and call the tool through the project
environment's interpreter: $PCBEM_PYTHON, default ~/opt/envs/pcbem/bin/python.
The interface contract they check is docs/design/interfaces.md.
"""
import json
import math
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples"
FUNC = Path(__file__).resolve().parent
PY = Path(os.environ.get("PCBEM_PYTHON", str(Path.home() / "opt" / "envs" / "pcbem" / "bin" / "python"))).expanduser()
MPPT = EXAMPLES / "boards" / "mppt-2420-hc" / "mppt-2420-hc.kicad_pcb"
ESP = EXAMPLES / "boards" / "esp32-poe-m1" / "ESP32-PoE_Rev_M1.kicad_pcb"
ESP_GERBERS = EXAMPLES / "boards" / "esp32-poe-m1" / "Gerbers"
DATASHEETS = EXAMPLES / "datasheets"

_failures = []


def fail(msg):
    _failures.append(msg)
    print("FAIL:", msg, flush=True)


def check(cond, msg):
    if not cond:
        fail(msg)
    return bool(cond)


def die(msg, code=2):
    print("FAIL:", msg, flush=True)
    for f in _failures:
        print("  earlier failure:", f)
    sys.exit(code)


def finish(name):
    if _failures:
        print(f"\n{name}: {len(_failures)} failure(s):")
        for f in _failures:
            print("  -", f)
        sys.exit(1)
    print(f"\n{name}: PASS")
    sys.exit(0)


def require_env():
    """Fail with a clear message (not a crash) if the tool environment is missing."""
    if not PY.exists():
        die(f"tool environment not found: {PY} does not exist. Create it with micromamba from environment.yml "
            f"(README / job J2), or point PCBEM_PYTHON at the environment's python.")
    try:
        r = subprocess.run([str(PY), "-c", "import pcb_em_sim; print(pcb_em_sim.__version__)"],
                           capture_output=True, text=True, timeout=180, cwd=str(ROOT))
    except subprocess.TimeoutExpired:
        die(f"importing pcb_em_sim with {PY} took more than 180 s")
    if r.returncode != 0:
        die(f"package pcb_em_sim is not importable with {PY}:\n{r.stderr.strip()[-1500:]}")
    return r.stdout.strip()


def tool_cmd(*args):
    return [str(PY), "-m", "pcb_em_sim", *[str(a) for a in args]]


def tool(*args, timeout=300, expect_ok=True, env=None, cwd=None):
    cmd = tool_cmd(*args)
    t0 = time.time()
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=str(cwd or ROOT),
                           env=env if env is not None else os.environ.copy())
    except subprocess.TimeoutExpired:
        die(f"timeout after {timeout} s: pcb-em-sim {' '.join(map(str, args))}")
    r.elapsed = time.time() - t0
    print(f"[{r.elapsed:6.1f} s] rc={r.returncode}  pcb-em-sim {' '.join(map(str, args))}", flush=True)
    if expect_ok and r.returncode != 0:
        die(f"command failed (rc={r.returncode}): pcb-em-sim {' '.join(map(str, args))}\n"
            f"--- stdout (tail) ---\n{r.stdout[-2000:]}\n--- stderr (tail) ---\n{r.stderr[-3000:]}")
    return r


def load_json(path, what):
    path = Path(path)
    if not path.exists():
        die(f"{what}: file not found: {path}")
    try:
        return json.loads(path.read_text())
    except Exception as e:  # noqa: BLE001
        die(f"{what}: {path} is not valid JSON: {e}")


def tmpdir(prefix):
    return Path(tempfile.mkdtemp(prefix=f"pcbem_{prefix}_"))


def is_num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def rel_err(a, b):
    return abs(a - b) / abs(b) if b else abs(a)


def machine_cpu():
    if platform.system() == "Darwin":
        r = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True)
        return r.stdout.strip()
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor()


def references():
    data = load_json(ROOT / "src" / "pcb_em_sim" / "data" / "reference_values.json", "pinned reference values")
    return {(c["id"], c["quantity"]): c for c in data["cases"]}


def rows_by_key(bench):
    out = {}
    for r in bench.get("rows", []):
        out[(r.get("benchmark"), r.get("quantity"))] = r
    return out


PROV_KEYS = ("tier", "method", "solver", "solver_version")


def check_provenance(prov, where):
    if not check(isinstance(prov, dict), f"{where}: provenance missing"):
        return
    for k in PROV_KEYS:
        check(prov.get(k) not in (None, ""), f"{where}: provenance.{k} missing")
    check(prov.get("mesh") not in (None, "") or prov.get("dofs") not in (None, "", 0) or prov.get("tier") == 0
          or "closed" in str(prov.get("method", "")).lower() or "analytic" in str(prov.get("method", "")).lower(),
          f"{where}: provenance has neither mesh nor dofs (and is not a closed form)")
    check("boundary_conditions" in prov, f"{where}: provenance.boundary_conditions missing")


def read_map_csv(path):
    """Read x,y,z,Fx,Fy,Fz CSV -> list of tuples of 6 floats, plus header."""
    lines = [l for l in Path(path).read_text().splitlines() if l.strip()]
    header = [h.strip() for h in lines[0].split(",")]
    rows = []
    for l in lines[1:]:
        vals = [float(v) for v in l.split(",")]
        rows.append(tuple(vals[:6]))
    return header, rows


def resolve(base_json_path, p):
    p = Path(p)
    return p if p.is_absolute() else Path(base_json_path).parent / p


# benchmark id -> (quantities, expected status) ; docs/design/interfaces.md section 5
BENCH_SPEC = {
    "V1a": (["Z0", "eeff"], "PASS"),
    "V1b": (["Z0", "eeff"], "SELF-REF"),
    "V2": (["Z0"], "PASS"),
    "V3": (["Z0_even", "Z0_odd", "C11", "C12", "L11", "L12", "NEXT", "FEXT"], "SELF-REF"),
    "V4a": (["R_dc"], "PASS"),
    "V4b": ([f"V_probe{i}" for i in range(1, 10)] + ["J_map_L2"], "SELF-REF"),
    "V5a": (["L_dc", "L_1MHz", "L_dc_tier2"], "PASS"),
    "V5b": (["L_dc", "L_1MHz"], "SELF-REF"),
    "V6a": (["Rac_Rdc"], "PASS"),
    "V6b": (["Rac_Rdc"], "SELF-REF"),
    "V6c": (["Rac_Rdc"], "SELF-REF"),
    "V7a": (["E_peak"], "PASS"),
    "V7b": (["E_peak"], "SELF-REF"),
    "V8a": (["H"], "PASS"),
    "V8b": (["H_center", "H_peak", "map_L2"], "PASS"),
}
# pinned-reference key for rows whose reference is not (id, quantity) itself
REF_ALIAS = {("V5a", "L_dc_tier2"): ("V5a", "L_dc")}


def check_bench(bench, ids, json_path=None):
    """Check rows of the given benchmark ids against BENCH_SPEC and the pinned references.
    Returns the rows dict."""
    refs = references()
    rows = rows_by_key(bench)
    for bid in ids:
        qs, status = BENCH_SPEC[bid]
        for q in qs:
            r = rows.get((bid, q))
            where = f"{bid} {q}"
            if not check(r is not None, f"{where}: row missing from benchmarks JSON"):
                continue
            check(r.get("status") == status, f"{where}: status {r.get('status')!r}, expected {status}")
            tv = r.get("tool_value")
            check(is_num(tv), f"{where}: tool_value not a number: {tv!r}")
            check_provenance(r.get("provenance"), where)
            if status == "SELF-REF":
                check(r.get("self_ref_ok") is True, f"{where}: SELF-REF case not converged within tolerance (self_ref_ok={r.get('self_ref_ok')})")
                continue
            ref = refs.get(REF_ALIAS.get((bid, q), (bid, q)))
            if ref is None or not is_num(tv):
                continue
            if q == "map_L2":
                check(tv <= ref["tolerance_pct"] / 100.0 + 1e-12, f"{where}: map relative L2 {tv:.4f} > {ref['tolerance_pct']} %")
                continue
            err = 100 * (tv - ref["value"]) / ref["value"]
            print(f"  {where:16s} tool {tv:.6g}  ref {ref['value']:.6g}  err {err:+.3f} %  (tol {ref['tolerance_pct']} %)")
            check(abs(err) <= ref["tolerance_pct"], f"{where}: error {err:+.2f} % vs pinned reference exceeds {ref['tolerance_pct']} %")
            check(is_num(r.get("reference_value")) and rel_err(r["reference_value"], ref["value"]) < 1e-6,
                  f"{where}: reference_value {r.get('reference_value')} differs from the pinned {ref['value']}")
            if "peak_location_m" in ref:
                loc = r.get("tool_location_m")
                if check(isinstance(loc, list) and len(loc) >= 2, f"{where}: tool_location_m missing"):
                    cands = ref["peak_location_m"]
                    if isinstance(cands[0], (int, float)):
                        cands = [cands]
                    # include mirror images (symmetric geometries have several equal peaks)
                    allc = []
                    for c in cands:
                        for sx in (1, -1):
                            for sy in (1, -1):
                                allc.append((sx * c[0], sy * c[1]))
                    d = min(math.hypot(loc[0] - c[0], loc[1] - c[1]) for c in allc)
                    # tolerance max(0.1 mm, 2 mesh cells); the cell size at the peak is provenance.h_peak_m
                    h = (r.get("provenance") or {}).get("h_peak_m")
                    lt = max(1e-4, 2 * h if is_num(h) else 0.0)
                    check(d <= lt + 1e-12, f"{where}: peak location off by {d*1e3:.3f} mm (> {lt*1e3:.3f} mm)")
    return rows
