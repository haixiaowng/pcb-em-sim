"""Collect every trial into results.json (the gate-test format) and results_tables.md (tables for the report).

Run after the trial scripts:  python make_results.py
"""
import json
import math
from pathlib import Path

import benchmarks as B

HERE = Path(__file__).resolve().parent
ref = B.references()
trials = []


def add(candidate, solver, version, bench, qty, unit, refv, refsrc, sim, runtime, settings, install, issues):
    trials.append(dict(candidate=candidate, solver=solver, solver_version=version, benchmark=bench, quantity=qty,
                       unit=unit, reference_value=refv, reference_source=refsrc, simulated_value=sim,
                       error_pct=round(100.0 * (sim - refv) / refv, 4), runtime_s=round(runtime, 4),
                       settings=settings, install_minutes=install, issues=issues))


# ---------------- 2D FEM (scikit-fem) ----------------
f2 = json.loads((HERE / "fem2d-skfem" / "results_fem2d.json").read_text())
FEM2_ISSUES = ("Cohn reference typo found via FEM mismatch; open-boundary box must be >=200 mm; curved-boundary facet "
               "tolerance bug (fixed); peak-E needs consistent flux recovery; OOM at finest level for all benchmarks")
settings2 = {
    "B1 ": "P2 triangles, 657,833 DOFs (finest of 4 levels), 200 mm Dirichlet box, quasi-static, C from energy with/without dielectric",
    "B1b": "P2, 164,404 DOFs, 200 mm box, strip as embedded line",
    "B2 ": "P2, 203,963 DOFs, 30 mm wide box between grounds",
    "B5 ": "P2, 1,029,861 DOFs (finest of 4 levels), half domain, 60 mm far boundary, consistent boundary-flux recovery",
    "B9 ": "P2 complex A_z, 166,903 DOFs, elements delta/12 at surface, A=0 at r=2a (coax return, exact by symmetry), 1 MHz",
    "B4b": "axisymmetric psi=rA_phi, P2, 42,893 DOFs, 200 mm far boundary, uniform DC current",
    "B6 ": "axisymmetric psi=rA_phi, P2, probe refined to 25 um, Bz=2psi/r^2 at r=0.2 mm",
}
for r in f2["rows"]:
    if r.get("reference_value") is None:
        continue
    key = r["benchmark"][:3]
    add("fem2d-skfem", "scikit-fem 2D/axisymmetric FEM + gmsh", f2["solver"], r["benchmark"], r["quantity"], r["unit"],
        r["reference_value"], r["reference_source"], r["simulated_value"], r["runtime_s"],
        settings2.get(key, "P2 triangles"), 3, FEM2_ISSUES)
dc = json.loads((HERE / "fem2d-skfem" / "results_dc_sheet.json").read_text())
ann = dc["annulus"][-1]
add("fem2d-skfem", "scikit-fem 2.5D sheet conduction (DC IR drop)", f2["solver"], "B11 via (r 0.15 mm) in a 35 um Cu plane, rim r 10 mm",
    "R", "ohm", ref["annulus_R"][0], ref["annulus_R"][2], ann["R"], ann["runtime_s"],
    f"P2 triangles, {ann['ndofs']:,} DOFs, sheet conductance t/rho, 1 V on via barrel, 0 V on rim", 3, FEM2_ISSUES)
bd4 = json.loads((HERE / "fem2d-skfem" / "results_dc_board4.json").read_text())["runs"]
v = [r["load_drop_mV"][0] for r in bd4]                       # h = 0.8, 0.4, 0.2 mm
ratio = (v[1] - v[0]) / (v[2] - v[1])
rich = v[2] + (v[2] - v[1]) / (ratio - 1)
mid = bd4[1]
add("fem2d-skfem", "scikit-fem 2.5D coupled 4-layer sheet conduction (DC IR drop)", f2["solver"],
    "B14 4-layer 100x100 mm board, 50 via links, 10 A: IR drop at load 1", "V", "V", rich * 1e-3,
    f"Richardson extrapolation of the same model over h = 0.8/0.4/0.2 mm (observed order {math.log2(ratio):.2f}); self-referential",
    v[1] * 1e-3, mid["runtime_s"], f"P1, h = 0.4 mm, {mid['ndofs_total']:,} DOFs over 4 coupled layers, SuperLU; "
    f"h = 0.2 mm: {bd4[2]['ndofs_total']:,} DOFs in {bd4[2]['runtime_s']:.1f} s", 3, FEM2_ISSUES)
b9s_fem = [r for r in f2["rows"] if r["benchmark"].startswith("B9s")][0]["simulated_value"]
odd_fem = [r for r in f2["rows"] if r["benchmark"].startswith("B10")][0]["simulated_value"]

# ---------------- FastHenry ----------------
fh = json.loads((HERE / "fasthenry" / "results_fasthenry.json").read_text())
FH_ISSUES = ("licence: MIT notice allows internal noncommercial use only, no redistribution; config script bashism; "
             "K&R C needs -std=gnu89 -fcommon; element names must start with E; stale Zc.mat after failed runs")
for r in fh["rows"]:
    if r["benchmark"].startswith("B9s"):
        add("fasthenry", "FastHenry (PEEC, multipole-accelerated)", fh["solver"], r["benchmark"], r["quantity"], r["unit"],
            b9s_fem, "scikit-fem 2D eddy-current solve of the same 1x1 mm section (exact-Bessel-validated to 0.001 % on round wire)",
            r["simulated_value"], r["runtime_s"], r["settings"], 4, FH_ISSUES)
    else:
        add("fasthenry", "FastHenry (PEEC, multipole-accelerated)", fh["solver"], r["benchmark"], r["quantity"], r["unit"],
            r["reference_value"], r["reference_source"], r["simulated_value"], r["runtime_s"], r["settings"], 4, FH_ISSUES)

# ---------------- DOLFINx 3D ----------------
fx = json.loads((HERE / "fenicsx" / "results_loop3d_p1.json").read_text())
best = fx["runs"][-1]
FX_ISSUES = ("JIT needs conda gcc on PATH; 2nd-order Nedelec + AMS segfaulted (not debugged); first-order convergence "
             "slow (-12 % at 20k cells, -1.3 % at 1.2M cells); point H from DG0 curl noisy on coarse meshes")
st = (f"N1curl p=1, {best['cells']:,} tets, {best['ndofs']:,} DOFs, 200 mm air cube n x A=0, CG+hypre AMS "
      f"({best['cg_iterations']} its), mesh scale {best['scale']}, DC; equal-GMD square wire, mitred corners")
add("fenicsx", "FEniCSx/DOLFINx 3D magnetostatic FEM", fx["solver"], "B4 rectangular loop 20x10 mm, r0.25 mm (DC)", "L", "H",
    ref["rect_loop_L_dc"][0], ref["rect_loop_L_dc"][2], best["L"], best["runtime_s"], st, 5, FX_ISSUES)
add("fenicsx", "FEniCSx/DOLFINx 3D magnetostatic FEM", fx["solver"], "B7 H 5 mm above centre of 20x10 mm loop, 1 A", "H", "A/m",
    ref["rect_center_H"][0], ref["rect_center_H"][2], best["Hz"], best["runtime_s"], st + "; probe cell 0.2 mm", 5, FX_ISSUES)

# ---------------- DOLFINx 3D with slab refinement + mean-value H recovery ----------------
fxs_path = HERE / "fenicsx" / "results_loop3d_p1_slab.json"
if fxs_path.exists():
    fxs = json.loads(fxs_path.read_text())
    bs = fxs["runs"][-1]
    sts = (f"N1curl p=1, {bs['cells']:,} tets, {bs['ndofs']:,} DOFs, slab refinement {0.8 * bs['scale']:.2f} mm over the loop-to-probe "
           f"region, CG+AMS ({bs['cg_iterations']} its); H = mean of curl A over a 1.5 mm ball ({bs['ball_cells']} cells); "
           f"H-map rel. L2 error {100 * bs['map_rel_L2']:.1f} % on 31x21 points at z=5 mm")
    add("fenicsx", "FEniCSx/DOLFINx 3D magnetostatic FEM (slab-refined)", fxs["solver"], "B4 rectangular loop 20x10 mm, r0.25 mm (DC)",
        "L", "H", ref["rect_loop_L_dc"][0], ref["rect_loop_L_dc"][2], bs["L"], bs["runtime_s"], sts, 5, FX_ISSUES)
    add("fenicsx", "FEniCSx/DOLFINx 3D magnetostatic FEM (slab-refined)", fxs["solver"],
        "B7 H 5 mm above centre of 20x10 mm loop, 1 A (ball-average recovery)", "H", "A/m",
        ref["rect_center_H"][0], ref["rect_center_H"][2], bs["Hz_ball"], bs["runtime_s"], sts, 5, FX_ISSUES)

# ---------------- windowed PEEC on a 100 x 100 mm board ----------------
pw = json.loads((HERE / "peec-window" / "results_window.json").read_text())
PW_ISSUES = ("voxel indices must be taken from trace edges (first geometry 0.5 mm off-centre); W=20 mm window too small for "
             "the vias; PyPEEC and FastHenry differ by 2.7-4.6 % and neither is mesh-converged (1-3 % per halving)")
for eng, W, label in (("pypeec_0.25mm", 40.0, "PyPEEC 5.8.0 (0.25 mm voxels)"), ("pypeec", 30.0, "PyPEEC 5.8.0 (0.5 mm voxels)"),
                      ("fasthenry", 30.0, "FastHenry 3.0.1 (0.5 mm plane mesh)")):
    win = [r for r in pw["runs"] if r["engine"] == eng and r["W_mm"] == W][0]
    full = [r for r in pw["runs"] if r["engine"] == eng and r["W_mm"] == 100.0][0]
    add("peec-window", label + ", windowed hot loop", label.split(" (")[0],
        f"B12w hot loop (1 mm x 35 um U-trace 20x10 mm + vias, plane 0.2 mm below) on a {W:g} mm plane window, 1 MHz", "L", "H",
        full["L"], f"same engine on the full 100 x 100 mm plane ({full['runtime_s']:.1f} s): measures the windowing error only",
        win["L"], win["runtime_s"], f"window {W:g} x {W:g} mm centred on the loop; " + (
            f"voxels {win['pitch_mm']} x {win['pitch_mm']} x 0.04 mm" if "pypeec" in eng else "uniform plane mesh 0.5 mm, 3 filaments across trace"),
        0 if "pypeec" in eng else 4, PW_ISSUES)

# ---------------- third engine: 3D FEM of the board hot loop at DC ----------------
ul = json.loads((HERE / "fenicsx-uloop" / "results_uloop.json").read_text())
pwdc = json.loads((HERE / "peec-window" / "results_window_f1Hz.json").read_text())["runs"]
Lfem = ul["richardson"]["L"]
UL_ISSUES = ("real-valued PETSc: DC only (no 1 MHz eddy-current FEM); eps-gauge makes int J.A meaningless, L from energy; "
             "flat tets through 35 um copper")
fb = ul["runs"][-1]
add("fenicsx-uloop", "FEniCSx/DOLFINx 3D DC conduction + magnetostatics", ul["solver"],
    "B12w-DC hot loop on a 30 mm plane window, DC (port 0.3 mm)", "L", "H", Lfem,
    "Richardson extrapolation of the same 3D FEM (scales 1.0/0.7/0.5); self-referential", fb["L_energy"], fb["runtime_s"],
    f"N1curl p=1, {fb['cells']:,} tets, {fb['ndofs']:,} DOFs, CG+AMS ({fb['cg_iterations']} its), L = 2W/I^2", 5, UL_ISSUES)
for eng, label in (("fasthenry_0.25mm_nw9", "FastHenry 3.0.1 (point port, 0.25 mm plane mesh)"),
                   ("pypeec_0.125mm_fhport", "PyPEEC 5.8.0 (1 mm port across the gap, 0.125 mm voxels)")):
    r = [x for x in pwdc if x["engine"] == eng][0]
    add("peec-window", label + ", DC cross-check vs 3D FEM", label.split(" (")[0],
        "B12w-DC hot loop on a 30 mm plane window, DC (1 Hz)", "L", "H", Lfem,
        "3D FEM (fenicsx-uloop, Richardson, 0.3 mm port): independent engine", r["L"], r["runtime_s"],
        f"1 Hz; window 30 mm; pitch {r['pitch_mm']} mm", 0 if "pypeec" in eng else 4, PW_ISSUES)

# ---------------- PyPEEC ----------------
pp = json.loads((HERE / "pypeec" / "results_pypeec.json").read_text())
bp = pp["runs"][-1]
add("pypeec", "PyPEEC voxel PEEC (FFT)", pp["solver"], "B4 rectangular loop 20x10 mm, r0.25 mm (DC)", "L", "H",
    ref["rect_loop_L_dc"][0], ref["rect_loop_L_dc"][2], bp["L"], bp["runtime_s"],
    f"k={bp['k']} voxels per wire side ({bp['voxel_mm']:.4f} mm voxels, {bp['n_voxels']} voxels), 1 kHz, SciPy FFT + SuperLU, one-voxel terminal gap",
    3, "no tolerance.yaml in the wheel (copied from examples); O(1/k) voxel-staircase convergence; Python >=3.10 only")

# ---------------- closed form ----------------
for r in json.loads((HERE / "closed-form" / "results_closed_form.json").read_text()):
    add("closed-form", r["model"], "formula (see benchmarks.py)", r["benchmark"], r["quantity"], r["unit"], r["reference_value"],
        r["reference_source"], r["simulated_value"], r["runtime_s"], "closed form; " + (r["settings"] or "no mesh"), 0,
        "valid only inside each formula's stated range")

# ---------------- LLM only ----------------
LLM = {  # verbatim numbers from llm-only/answers_raw.md (converted to the reference unit)
    "Claude Opus 5.5": [50.5, 3.32, 42.1, 38.5e-9, 0.80e6, 35.8, 36.4, 0.197, 4.0, 33.0],
    "Claude Sonnet 5.5": [50.0, 3.3, 28.0, 45e-9, 1.9e6, 14.0, 33.0, 0.197, 3.9, 38.0],
    "Claude Haiku 5.5": [50.0, 3.3, 45.0, 41e-9, 0.68e6, 36.0, 36.0, 0.197, 3.9, 39.0],
}
FEMSRC = "converged 2D FEM (scikit-fem P2, Richardson over 4 meshes; validated vs HJ t=0 to 0.05 %)"
QREF = [
    ("Q1 microstrip w3.0/h1.6/t35um/er4.4", "Z0", "ohm", f2["richardson_B1"]["Z0"], FEMSRC),
    ("Q2 same microstrip", "eps_eff", "-", f2["richardson_B1"]["eeff"], FEMSRC),
    ("Q3 stripline w0.5/b1.0/t0/er4.4", "Z0", "ohm", ref["stripline_Z0"][0], ref["stripline_Z0"][2]),
    ("Q4 rectangular loop 20x10 mm, r0.25 mm, HF", "L", "H", ref["rect_loop_L_hf"][0], ref["rect_loop_L_hf"][2]),
    ("Q5 two cylinders d1.0/D3.0 mm, 1000 V", "E_peak", "V/m", ref["two_wire_Emax"][0], ref["two_wire_Emax"][2]),
    ("Q6 H on axis of R10 mm loop at z5 mm, 1 A", "H", "A/m", ref["loop_axis_H"][0], ref["loop_axis_H"][2]),
    ("Q7 H 5 mm above centre of 20x10 mm loop, 1 A", "H", "A/m", ref["rect_center_H"][0], ref["rect_center_H"][2]),
    ("Q8 trace 0.25 mm x 35 um x 100 mm DC R", "R", "ohm", ref["trace_Rdc"][0], ref["trace_Rdc"][2]),
    ("Q9 round wire d1.0 mm Rac/Rdc @1 MHz", "Rac/Rdc", "-", ref["wire_RacRdc"][0], ref["wire_RacRdc"][2]),
    ("Q10 coupled microstrip w3.0/s0.2/h1.6 odd-mode", "Z0_odd", "ohm", odd_fem,
     "2D FEM (scikit-fem P2, 209k DOFs, half domain with odd symmetry); self-converged, no independent reference"),
]
for model, answers in LLM.items():
    for (bench, qty, unit, rv, src), ans in zip(QREF, answers):
        add("llm-only", model, model + " via Claude Code sub-agent, no tools, 2026-12-06", bench, qty, unit, rv, src, ans, 0,
            "questions.md verbatim; instructed: no tools, no code, no step-by-step working (0 tool calls recorded)", 0,
            "model still did mental arithmetic in its justification; see answers_raw.md")

(HERE / "results.json").write_text(json.dumps(dict(
    machine="AMD Ryzen 7 9800X3D 8-core/16-thread, 15 GiB RAM, Linux 6.18 WSL2",
    generated_by="docs/research/trials/make_results.py", trials=trials), indent=1))

# markdown tables
lines = ["| Candidate | Solver | Benchmark | Qty | Reference (source) | Simulated | Error % | Run time s | Install min |",
         "|---|---|---|---|---|---|---|---|---|"]
for t in trials:
    if t["candidate"] == "llm-only":
        continue
    lines.append(f"| {t['candidate']} | {t['solver']} | {t['benchmark']} | {t['quantity']} | {t['reference_value']:.5g} {t['unit']} | "
                 f"{t['simulated_value']:.5g} | {t['error_pct']:+.3f} | {t['runtime_s']:.3g} | {t['install_minutes']} |")
lines += ["", "| Question | Qty | Reference | Opus | err % | Sonnet | err % | Haiku | err % |", "|---|---|---|---|---|---|---|---|---|"]
llm = [t for t in trials if t["candidate"] == "llm-only"]
for i in range(len(QREF)):
    row = [llm[i], llm[i + len(QREF)], llm[i + 2 * len(QREF)]]
    lines.append(f"| {QREF[i][0]} | {QREF[i][1]} | {QREF[i][3]:.4g} {QREF[i][2]} | " + " | ".join(
        f"{t['simulated_value']:.4g} | {t['error_pct']:+.1f}" for t in row) + " |")
(HERE / "results_tables.md").write_text("\n".join(lines) + "\n")
print("\n".join(lines))
print(len(trials), "trials")
