"""Mesh-convergence figure for the report: |error| vs number of unknowns, one line per trial.

Run after the trials:  python plot_convergence.py  -> convergence.png
"""
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

import benchmarks as B  # noqa: E402

HERE = Path(__file__).resolve().parent
ref = B.references()
f2 = json.loads((HERE / "fem2d-skfem/results_fem2d.json").read_text())
fx = json.loads((HERE / "fenicsx/results_loop3d_p1.json").read_text())
pp = json.loads((HERE / "pypeec/results_pypeec.json").read_text())
fs = json.loads((HERE / "fenicsx/results_loop3d_p1_slab.json").read_text())

series = [  # fixed categorical order (reference palette slots 1-4), marker shape as secondary encoding
    ("2D FEM, peak E two cylinders (B5)", "#257de0", "o",
     [c["ndofs"] for c in f2["convergence_B5"]], [abs(c["err_pct"]) for c in f2["convergence_B5"]]),
    ("2D FEM, microstrip Z0 t=35 µm (B1, vs Richardson)", "#f47230", "s",
     [c["ndofs"] for c in f2["convergence_B1"]],
     [abs(100 * (c["Z0"] / f2["richardson_B1"]["Z0"] - 1)) for c in f2["convergence_B1"]]),
    ("3D FEM (DOLFINx N1), loop L (B4)", "#00b894", "^",
     [r["ndofs"] for r in fx["runs"]], [abs(r["L_err_pct"]) for r in fx["runs"]]),
    ("Voxel PEEC (PyPEEC), loop L (B4)", "#f2a600", "D",
     [r["n_voxels"] for r in pp["runs"]], [abs(r["L_err_pct"]) for r in pp["runs"]]),
    ("3D FEM (slab-refined), H-map rel. L2, 30x20 mm plane at z=5 mm", "#ee7fac", "v",
     [r["ndofs"] for r in fs["runs"]], [100 * r["map_rel_L2"] for r in fs["runs"]]),
]

fig, ax = plt.subplots(figsize=(8, 4.8), dpi=150)
for name, col, mk, x, y in series:
    ax.loglog(x, y, color=col, lw=2, marker=mk, ms=8, mec="white", mew=1.5, label=name)
    ax.annotate(f"{y[-1]:.2f} %", (x[-1], y[-1]), xytext=(6, -2), textcoords="offset points", fontsize=8, color="#333333")
for tol, lab in ((3, "Z0 / DC tolerance 3 %"), (5, "loop L tolerance 5 %"), (10, "field-map L2 tolerance 10 %")):
    ax.axhline(tol, color="#9c9c9c", lw=1, ls="--")
    ax.text(1.3e2, tol * 1.08, lab, fontsize=8, color="#555555")
ax.set_xlabel("unknowns (DOFs or voxels)")
ax.set_ylabel("|error| vs reference, %")
ax.set_title("Mesh convergence of the hands-on trials (Ryzen 7 9800X3D, WSL2)", fontsize=11, loc="left")
ax.grid(True, which="major", color="#e6e6e6", lw=0.8)
for s in ("top", "right"):
    ax.spines[s].set_visible(False)
ax.legend(fontsize=8, frameon=False, loc="lower left")
fig.tight_layout()
fig.savefig(HERE / "convergence.png")
print("wrote convergence.png")
