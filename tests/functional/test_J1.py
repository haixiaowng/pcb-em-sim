#!/usr/bin/env python3
"""Functional gate for J1: research report, sources and hands-on trial results.

Checks the committed outputs of the research job:
  docs/research/approaches_report.md
  docs/research/sources.md
  docs/research/trials/results.json  (+ one folder per trialled candidate)
Exits 0 on pass, 1 with a list of every failure otherwise.
"""
import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RESEARCH = ROOT / "docs" / "research"
REPORT = RESEARCH / "approaches_report.md"
SOURCES = RESEARCH / "sources.md"
RESULTS = RESEARCH / "trials" / "results.json"

failures = []


def fail(msg):
    failures.append(msg)


def norm(s):
    return re.sub(r"\s+", " ", s.lower())


# Labels every approach section must contain (any of the alternatives, case-insensitive).
FIELDS = {
    "How it works": [r"how it works"],
    "Physics covered": [r"physics covered"],
    "Accuracy vs COMSOL / Maxwell": [r"accuracy"],
    "Speed on a realistic board": [r"speed"],
    "PCB input support": [r"pcb input"],
    "Maturity and maintenance": [r"maturity"],
    "Licence": [r"licen[cs]e"],
    "Platform support": [r"platform"],
    "Effort and risk to build": [r"effort"],
    "Advantages": [r"advantages"],
    "Disadvantages": [r"disadvantages"],
}

# Approach families from Must have 1; each must appear in at least one '## Approach' heading.
FAMILIES = {
    "(a) 3D FEM": r"\bfem\b|finite[- ]element",
    "(b) 2D / 2.5D cross-section / magnetics / BEM / MoM": r"2d|2\.5d|cross[- ]section|boundary[- ]element|\bbem\b|moment|\bmom\b",
    "(c) FDTD": r"fdtd|finite[- ]difference",
    "(d) PEEC / partial inductance": r"peec|partial[- ]element|partial inductance|fasthenry",
    "(e) closed-form / empirical": r"closed[- ]form|empirical|analytic",
    "(f/g) LLM": r"\bllm\b|language model",
    "(h) surrogate / ML": r"surrogate|machine learning|\bml\b|neural",
    "(i) hybrid tiered": r"hybrid|tiered",
}

# Named tools/models from the brief that the report must discuss.
NAMES = {
    "Elmer": r"elmer",
    "FEniCSx/DOLFINx": r"fenicsx|dolfinx",
    "Palace": r"\bpalace\b",
    "GetDP/ONELAB": r"getdp|onelab",
    "MFEM": r"\bmfem\b",
    "NGSolve": r"ngsolve",
    "gmsh": r"gmsh",
    "FEMM": r"\bfemm\b|pyfemm",
    "openEMS": r"openems",
    "gerber2ems": r"gerber2ems",
    "MEEP": r"\bmeep\b",
    "FastHenry": r"fasthenry",
    "FastCap/FasterCap": r"fastcap|fastercap",
    "IPC-2141": r"ipc[- ]?2141",
    "Wheeler": r"wheeler",
    "Hammerstad-Jensen": r"hammerstad",
    "COMSOL": r"comsol",
    "Maxwell": r"maxwell",
    "PyAEDT": r"pyaedt",
    "MPh": r"\bmph\b",
    "ODB++": r"odb\+\+",
    "IPC-2581": r"ipc[- ]?2581",
    "Excellon": r"excellon",
    "kicad_pcb": r"kicad",
}

REQUIRED_SECTIONS = [
    "Input import options",
    "Datasheet extraction options",
    "Nice-to-have support",
    "Comparison matrix",
    "Hands-on trial results",
    "Tolerances",
    "Ranked recommendation",
    "Verification plan",
]

# Must-have-6 benchmarks the verification plan must address.
BENCHMARKS = {
    "microstrip": r"microstrip",
    "stripline": r"stripline",
    "effective permittivity": r"effective permittivity|eps_?eff|ε_?eff|e_?eff",
    "crosstalk / coupled lines": r"crosstalk|coupled",
    "IR drop with vias": r"ir drop",
    "hot-loop inductance": r"loop inductance|hot[- ]loop",
    "AC resistance / skin / proximity": r"ac resistance|skin",
    "peak E-field at gap": r"e[- ]field|electric field",
    "H-field above loop": r"h[- ]field|magnetic field",
}


def split_sections(text, level):
    """Return list of (heading, body) for headings of exactly `level` hashes."""
    pat = re.compile(r"^(#{%d})\s+(.+?)\s*$" % level, re.M)
    out = []
    matches = list(pat.finditer(text))
    for i, m in enumerate(matches):
        end = len(text)
        # body ends at next heading of same or higher level
        nxt = re.compile(r"^#{1,%d}\s+" % level, re.M).search(text, m.end())
        if nxt:
            end = nxt.start()
        out.append((m.group(2), text[m.end():end]))
    return out


def table_rows(body):
    rows = [l for l in body.splitlines() if l.strip().startswith("|")]
    data = [r for r in rows if not re.match(r"^\s*\|[\s:\-|]+\|\s*$", r)]
    return max(0, len(data) - 1)  # minus header row


def check_report():
    if not REPORT.is_file():
        fail(f"missing {REPORT.relative_to(ROOT)}")
        return
    text = REPORT.read_text(encoding="utf-8", errors="replace")
    low = text.lower()

    words = len(re.findall(r"\w+", text))
    if words < 8000:
        fail(f"report has {words} words, need >= 8000 for the depth the brief asks for")

    approaches = [(h, b) for h, b in split_sections(text, 2) if h.lower().startswith("approach")]
    if len(approaches) < 9:
        fail(f"report has {len(approaches)} '## Approach ...' sections, need >= 9")
    for head, body in approaches:
        bl = body.lower()
        missing = [name for name, alts in FIELDS.items() if not any(re.search(a, bl) for a in alts)]
        if missing:
            fail(f"approach section '{head}' lacks fields: {', '.join(missing)}")
        if len(re.findall(r"\w+", body)) < 300:
            fail(f"approach section '{head}' is under 300 words")
        if not re.search(r"\[S\d+\]", body):
            fail(f"approach section '{head}' cites no [S<n>] source")
        phys = bl
        for dom, pat in [("electrostatics", r"electrostatic"),
                         ("DC current / IR drop", r"ir drop|dc current"),
                         ("magnetostatics / MQS", r"magneto"),
                         ("full-wave / radiation", r"full[- ]wave|radiation")]:
            if not re.search(pat, phys):
                fail(f"approach section '{head}' does not state coverage of {dom}")

    headings = " || ".join(h.lower() for h, _ in approaches)
    for fam, pat in FAMILIES.items():
        if not re.search(pat, headings):
            fail(f"no '## Approach' heading covers family {fam}")

    for name, pat in NAMES.items():
        if not re.search(pat, low):
            fail(f"report never mentions {name}")

    sections = {h.strip().lower(): b for h, b in split_sections(text, 2)}

    def section(name):
        for h, b in sections.items():
            if h.startswith(name.lower()):
                return b
        return None

    for name in REQUIRED_SECTIONS:
        if section(name) is None:
            fail(f"report lacks a '## {name}' section")

    matrix = section("Comparison matrix")
    if matrix is not None:
        n = table_rows(matrix)
        if n < 9:
            fail(f"comparison matrix has {n} data rows, need >= 9 (one per approach)")

    trials = section("Hands-on trial results")
    if trials is not None:
        if table_rows(trials) < 3:
            fail("hands-on trial results section has no table with at least 3 rows")
        if not re.search(r"llm", trials.lower()):
            fail("hands-on trial results section does not report the LLM-alone test")

    rec = section("Ranked recommendation")
    if rec is not None:
        ranks = re.findall(r"^\s*(?:#{3,4}\s*)?(\d+)[.)]\s+\S", rec, re.M)
        if len({r for r in ranks}) < 3:
            fail("ranked recommendation does not list at least 3 numbered options")

    ver = section("Verification plan")
    if ver is not None:
        vl = ver.lower()
        for b, pat in BENCHMARKS.items():
            if not re.search(pat, vl):
                fail(f"verification plan does not cover benchmark: {b}")
        if not re.search(r"pyaedt", vl) or not re.search(r"comsol", vl):
            fail("verification plan does not say how COMSOL and PyAEDT scripts mirror the model")

    tol = section("Tolerances")
    if tol is not None and not re.search(r"\d\s*%", tol):
        fail("tolerances section states no percentage values")

    cited = set(re.findall(r"\[S(\d+)\]", text))
    if len(cited) < 30:
        fail(f"report cites {len(cited)} distinct [S<n>] sources, need >= 30")
    return cited


def check_sources(cited):
    if not SOURCES.is_file():
        fail(f"missing {SOURCES.relative_to(ROOT)}")
        return
    text = SOURCES.read_text(encoding="utf-8", errors="replace")
    urls = set(u.rstrip(").,>]") for u in re.findall(r"https?://[^\s)>\]]+", text))
    if len(urls) < 40:
        fail(f"sources.md lists {len(urls)} distinct URLs, need >= 40")
    ids = set(re.findall(r"\[S(\d+)\]", text))
    if len(ids) < 40:
        fail(f"sources.md has {len(ids)} [S<n>] entries, need >= 40")
    if cited:
        dangling = sorted(cited - ids, key=int)
        if dangling:
            fail("report cites sources missing from sources.md: " + ", ".join("S" + d for d in dangling[:15]))


TRIAL_FIELDS = ["candidate", "solver", "solver_version", "benchmark", "quantity", "unit",
                "reference_value", "reference_source", "simulated_value", "error_pct",
                "runtime_s", "settings", "install_minutes", "issues"]


def num(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def check_results():
    if not RESULTS.is_file():
        fail(f"missing {RESULTS.relative_to(ROOT)}")
        return
    try:
        data = json.loads(RESULTS.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        fail(f"results.json is not valid JSON: {e}")
        return
    trials = data.get("trials") if isinstance(data, dict) else None
    if not isinstance(trials, list) or not trials:
        fail("results.json has no non-empty 'trials' list")
        return
    by_cand = {}
    for i, t in enumerate(trials):
        if not isinstance(t, dict):
            fail(f"trial #{i} is not an object")
            continue
        missing = [f for f in TRIAL_FIELDS if f not in t]
        if missing:
            fail(f"trial #{i} ({t.get('candidate')}) lacks fields: {', '.join(missing)}")
            continue
        cand = str(t["candidate"]).strip().lower()
        by_cand.setdefault(cand, []).append(t)
        ref, sim, err = num(t["reference_value"]), num(t["simulated_value"]), num(t["error_pct"])
        if ref is None or sim is None or err is None or ref == 0:
            fail(f"trial #{i} ({cand}, {t['benchmark']}): reference/simulated/error_pct not numeric or reference is 0")
            continue
        expect = 100.0 * (sim - ref) / ref
        if abs(expect - err) > max(0.15, 0.02 * abs(expect)):
            fail(f"trial #{i} ({cand}, {t['benchmark']}): error_pct {err} != 100*(sim-ref)/ref = {expect:.3f}")
        if not str(t["reference_source"]).strip():
            fail(f"trial #{i} ({cand}): empty reference_source")
        rt = num(t["runtime_s"])
        if rt is None or rt < 0:
            fail(f"trial #{i} ({cand}): runtime_s not a non-negative number")
        elif cand not in ("llm-only", "closed-form") and rt <= 0:
            fail(f"trial #{i} ({cand}): solver runtime_s must be > 0")

    llm = by_cand.get("llm-only", [])
    if len(llm) < 5:
        fail(f"{len(llm)} llm-only entries, need >= 5 to show the LLM-alone result with numbers")
    if "closed-form" not in by_cand:
        fail("no closed-form baseline entries in results.json")
    solvers = [c for c in by_cand if c not in ("llm-only", "closed-form")]
    if len(solvers) < 2:
        fail(f"hands-on trials for {len(solvers)} solver candidates, need >= 2")
    for c in solvers:
        folder = RESULTS.parent / c
        if not folder.is_dir():
            fail(f"no trial folder docs/research/trials/{c}/ for candidate '{c}'")
            continue
        if not (folder / "README.md").is_file():
            fail(f"docs/research/trials/{c}/README.md missing (install commands, rerun script, what broke)")
        scripts = [p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in
                   (".py", ".sh", ".sif", ".pro", ".geo", ".lua", ".m", ".ctl", ".scm", ".inp", ".xml", ".jl", ".in")]
        if not scripts:
            fail(f"docs/research/trials/{c}/ contains no trial script")


def main():
    cited = check_report()
    check_sources(cited)
    check_results()
    if failures:
        print(f"FAIL test_J1: {len(failures)} problem(s):")
        for f in failures:
            print("  - " + f)
        return 1
    print("PASS test_J1: report, sources and trial results meet the J1 floor")
    return 0


if __name__ == "__main__":
    sys.exit(main())
