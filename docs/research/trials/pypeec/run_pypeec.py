"""Hands-on trial: PyPEEC 5.8.0 (voxel PEEC, FFT-accelerated, MPL-2.0), pip-installed.

Benchmark B4 (same as FastHenry and DOLFINx): rectangular loop 20 x 10 mm (centre line) made of the equal-GMD
square wire s = 0.4355 mm (stands for round wire r = 0.25 mm). The wire cross-section is k x k voxels.
A current-source terminal and a grounded terminal sit in the middle of the bottom side, separated by a one-voxel
gap. L = Im(V/I) / omega at 1 kHz (skin depth 2 mm >> wire, i.e. DC current distribution).

Run:  python run_pypeec.py [k ...]   (default 1 2 3)  -> results_pypeec.json
"""
import json
import math
import sys
import time
from pathlib import Path

import numpy as np
import pypeec

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import benchmarks as B  # noqa: E402

HERE = Path(__file__).resolve().parent
a, b = B.RLOOP["a"], B.RLOOP["b"]
S = math.exp(-0.25) * B.RLOOP["r"] / 0.44705
FREQ = 1e3


def geometry(k):
    d = S / k
    na, nb = int(round(a / d)), int(round(b / d))     # centre-line length in voxels
    nx, ny, nz = na + k, nb + k, k
    wire, src, sink = [], [], []
    xc = nx // 2
    for iz in range(nz):
        for iy in range(ny):
            for ix in range(nx):
                on_ring = ix < k or ix >= nx - k or iy < k or iy >= ny - k
                if not on_ring:
                    continue
                idx = ix + iy * nx + iz * nx * ny
                if iy < k and ix == xc - 1:
                    src.append(idx)
                elif iy < k and ix == xc + 1:
                    sink.append(idx)
                elif iy < k and ix == xc:
                    continue                      # one-voxel gap between the terminals
                else:
                    wire.append(idx)
    geo = {
        "mesh_type": "voxel",
        "data_voxelize": {"param": {"n": [nx, ny, nz], "d": [d, d, d], "c": [0.0, 0.0, 0.0]},
                          "domain_index": {"wire": wire, "src": src, "sink": sink}},
        "data_point": {"check_cloud": True, "filter_cloud": True, "pts_cloud": [[0.0, 0.0, B.HRECT["z"]]]},
        "data_resampling": {"use_reduce": False, "use_resample": False, "resampling_factor": [1, 1, 1]},
        "data_conflict": {"resolve_rules": False, "resolve_random": False, "conflict_rules": []},
        "data_integrity": {"check_integrity": True,
                           "domain_connected": {"conductor": {"domain_group": [["wire"], ["src"], ["sink"]], "connected": True}},
                           "domain_adjacent": {"terminal": {"domain_group": [["src"], ["sink"]], "connected": False}}},
    }
    return geo, d, len(wire) + len(src) + len(sink)


def problem():
    mat = {"copper": {"rho_re": B.RHO_CU, "rho_im": 0.0}}
    src = {"src": {"I_re": 1.0, "I_im": 0.0, "Y_re": 0.0, "Y_im": 0.0},
           "sink": {"V_re": 0.0, "V_im": 0.0, "Z_re": 0.0, "Z_im": 0.0}}
    return {
        "material_def": {"copper": {"domain_list": ["src", "sink", "wire"], "material_type": "electric",
                                    "orientation_type": "isotropic", "var_type": "lumped"}},
        "source_def": {"src": {"domain_list": ["src"], "source_type": "current", "var_type": "lumped"},
                       "sink": {"domain_list": ["sink"], "source_type": "voltage", "var_type": "lumped"}},
        "sweep_solver": {"sim_ac": {"init": None, "param": {"freq": FREQ, "material_val": mat, "source_val": src}}},
    }


def tolerance():
    """Numerical options: the default tolerance.yaml shipped with the PyPEEC examples (copied here unchanged)."""
    import yaml
    return yaml.safe_load((HERE / "tolerance.yaml").read_text())


def main():
    ks = [int(x) for x in sys.argv[1:]] or [1, 2, 3]
    ref = B.references()
    tol = tolerance()
    runs = []
    for k in ks:
        t0 = time.perf_counter()
        geo, d, nvox = geometry(k)
        vox = pypeec.run_mesher_data(geo)
        sol = pypeec.run_solver_data(vox, problem(), tol)
        dt = time.perf_counter() - t0
        sweep = sol["data_sweep"]["sim_ac"]
        term = sweep["source_values"]["src"]
        V, I = complex(term["V"]), complex(term["I"])
        Z = V / I
        L = Z.imag / (2 * math.pi * FREQ)
        Hpts = sweep.get("cloud_values", {}).get("H_points") if isinstance(sweep.get("cloud_values"), dict) else None
        r = dict(k=k, voxel_mm=d * 1e3, n_voxels=nvox, L=L, R=Z.real, runtime_s=dt,
                 L_err_pct=100 * (L / ref["rect_loop_L_dc"][0] - 1), H_points=str(Hpts)[:200])
        runs.append(r)
        print(json.dumps(r), flush=True)
    (HERE / "results_pypeec.json").write_text(json.dumps(dict(solver=f"PyPEEC {pypeec.__version__}", reference_L=ref["rect_loop_L_dc"],
                                                              runs=runs), indent=1, default=str))


if __name__ == "__main__":
    main()
