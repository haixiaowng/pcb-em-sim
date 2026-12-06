"""Hands-on trial: windowed PEEC extraction of a PCB hot loop over a 100 x 100 mm return plane.

Question answered: the 10-minute budget assumes each power loop can be solved with only a *window* of the return
plane around it (approaches report, approach 7). How large must the window be, what error does it cost against
the full 100 x 100 mm plane, and how long does each solve take?

Geometry (same as FastHenry B12, but on a 100 x 100 mm board): 1 mm wide, 35 um thick top-layer trace forming a
U (20 mm across, 10 mm high) whose two ends drop through vias to a solid 35 um Cu plane 0.2 mm below. The plane is a
square window of side W centred on the loop; W = 100 mm is the whole board (the reference). 1 MHz (the return
current is inductively confined: omega*L >> plane sheet resistance).

Two engines, same geometry:
  * FastHenry 3.0.1 (multipole PEEC, C): uniform plane mesh at 0.5 mm pitch -> independent physics check.
  * PyPEEC 5.8.0 (voxel PEEC, FFT + GMRES, pure Python/NumPy): stands in for the Python-native engine the report
    recommends; voxels 0.5 x 0.5 x 0.04 mm (copper one 40 um voxel thick with rho scaled by 40/35 to keep the 35 um sheet
    resistance; trace 2 voxels wide; plane-to-trace centre spacing 0.2 mm as in FastHenry). --pp-pitch 0.25 halves dx, dy.

Run:  python run_window.py [--fh PATH] [--engines fh,pp] [--widths 20,30,40,60,100]  -> results_window.json
"""
import argparse
import json
import math
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
sys.path.insert(0, str(HERE.parent))
import benchmarks as B  # noqa: E402

A, BH, W_TR, T, D = 20e-3, 10e-3, 1e-3, 35e-6, 0.2e-3   # loop across, loop height, trace width, Cu thickness, gap
FREQ = 1e6
PITCH = 0.5e-3


# ---------------------------------------------------------------- FastHenry
def fh_deck(W, pitch=PITCH, nw=3):
    seg = int(round(W / pitch))
    h = W / 2
    s = ["* windowed hot loop", ".units m", f".default sigma={1 / B.RHO_CU:.6e}",
         f"g1 x1={-h} y1={-h} z1={-D} x2={h} y2={-h} z2={-D} x3={h} y3={h} z3={-D}",
         f"+ thick={T} seg1={seg} seg2={seg}",
         f"+ nin1 ({-A / 2:.6e},{-BH / 2:.6e},{-D})", f"+ nin2 ({A / 2:.6e},{-BH / 2:.6e},{-D})",
         f"N1 x={-A / 2} y={-BH / 2} z=0", f"N2 x={-A / 2} y={BH / 2} z=0", f"N3 x={A / 2} y={BH / 2} z=0",
         f"N4 x={A / 2} y={-BH / 2} z=0", f"N5 x={-A / 2} y={-BH / 2} z={-D}", f"N6 x={A / 2} y={-BH / 2} z={-D}",
         f"E1 N1 N2 w={W_TR} h={T} nhinc=1 nwinc={nw}", f"E2 N2 N3 w={W_TR} h={T} nhinc=1 nwinc={nw}",
         f"E3 N3 N4 w={W_TR} h={T} nhinc=1 nwinc={nw}",
         "E4 N4 N6 w=0.3e-3 h=0.3e-3", ".equiv N5 nin1", ".equiv N6 nin2", ".external N1 N5",
         f".freq fmin={FREQ} fmax={FREQ} ndec=1", ".end"]
    return "\n".join(s) + "\n", seg


def run_fh(fh, W, pitch=PITCH, nw=3):
    OUT.mkdir(exist_ok=True)
    text, seg = fh_deck(W, pitch, nw)
    name = f"win_{int(W * 1e3)}mm_{pitch * 1e3:g}_{nw}"
    (OUT / f"{name}.inp").write_text(text)
    (OUT / "Zc.mat").unlink(missing_ok=True)
    t0 = time.perf_counter()
    p = subprocess.run(["/usr/bin/time", "-v", fh, f"{name}.inp"], cwd=OUT, capture_output=True, text=True)
    dt = time.perf_counter() - t0
    (OUT / f"{name}.log").write_text(p.stdout + p.stderr)
    if p.returncode != 0 or not (OUT / "Zc.mat").exists():
        raise RuntimeError(f"FastHenry failed for W={W}: see out/{name}.log")
    zc = (OUT / "Zc.mat").read_text()
    m = re.search(r"frequency\s*=\s*([0-9.eE+-]+).*?\n\s*([0-9.eE+-]+)\s*([+-][0-9.eE+-]+)j", zc, re.S)
    R, X = float(m.group(2)), float(m.group(3))
    rss = re.search(r"Maximum resident set size \(kbytes\):\s*(\d+)", p.stderr)
    return dict(engine="fasthenry" if (pitch, nw) == (PITCH, 3) else f"fasthenry_{pitch * 1e3:g}mm_nw{nw}", W_mm=W * 1e3, pitch_mm=pitch * 1e3, trace_nwinc=nw, plane_seg=seg, plane_nodes=(seg + 1) ** 2, L=X / (2 * math.pi * FREQ),
                R=R, runtime_s=dt, peak_rss_MB=int(rss.group(1)) / 1024 if rss else None)


# ---------------------------------------------------------------- PyPEEC
def pp_geometry(W, dx=PITCH, fhlike=False):
    dz = 40e-6
    n = int(round(W / dx))
    if n % 2:
        n += 1
    nz = int(round(D / dz)) + 1                          # plane, gap layers, trace: centre-to-centre spacing = D
    ztr = nz - 1

    def idx(ix, iy, iz):
        return ix + iy * n + iz * n * n

    def lo(x):                                           # index of the voxel whose lower edge is at x (grid centred on 0)
        return int(round((x + n * dx / 2) / dx))

    # trace centre lines exactly at x = +-A/2 and y = +-BH/2, as in the FastHenry deck; vias centred at y = -BH/2
    xl, xr = lo(-A / 2 - W_TR / 2), lo(A / 2 - W_TR / 2)
    yb, yt = lo(-BH / 2 - W_TR / 2), lo(BH / 2 - W_TR / 2)
    plane = [idx(ix, iy, 0) for iy in range(n) for ix in range(n)]
    trace, via, src, sink = set(), [], [], []
    k = max(1, int(round(W_TR / dx)))                   # trace width in voxels (2 at 0.5 mm, 4 at 0.25 mm)
    if not fhlike:
        for x0 in (xl, xr):                              # two vias (k x k voxels), plane -> trace
            for iz in range(1, ztr):
                via += [idx(x0 + i, yb + j, iz) for i in range(k) for j in range(k)]
        # left via top: sink terminal; gap of one voxel row; src terminal; then the trace continues
        sink = [idx(xl + i, yb + j, ztr) for i in range(k) for j in range(k)]
        src = [idx(xl + i, yb + k + 1, ztr) for i in range(k)]
        y_left = yb + k + 2
    else:
        # FastHenry-like port: no left via; the port spans the vertical gap between the trace end (src) and the
        # plane voxels right below it (sink). Right via: a ~0.3 mm square column at the trace-end centre.
        src = [idx(xl + i, yb + j, ztr) for i in range(k) for j in range(k)]
        sink = [idx(xl + i, yb + j, 0) for i in range(k) for j in range(k)]
        plane = sorted(set(plane) - set(sink))
        mv = max(1, int(round(0.3e-3 / dx)))
        o = (k - mv) // 2
        for iz in range(1, ztr):
            via += [idx(xr + o + i, yb + o + j, iz) for i in range(mv) for j in range(mv)]
        y_left = yb + k
    for iy in range(y_left, yt + k):                     # left leg
        trace.update(idx(xl + i, iy, ztr) for i in range(k))
    for ix in range(xl, xr + k):                         # top leg
        trace.update(idx(ix, yt + j, ztr) for j in range(k))
    for iy in range(yb, yt + k):                         # right leg down to the right via
        trace.update(idx(xr + i, iy, ztr) for i in range(k))
    geo = {
        "mesh_type": "voxel",
        "data_voxelize": {"param": {"n": [n, n, nz], "d": [dx, dx, dz], "c": [0.0, 0.0, 0.0]},
                          "domain_index": {"plane": plane, "via": via, "trace": sorted(trace), "src": src, "sink": sink}},
        "data_point": {"check_cloud": False, "filter_cloud": False, "pts_cloud": []},
        "data_resampling": {"use_reduce": False, "use_resample": False, "resampling_factor": [1, 1, 1]},
        "data_conflict": {"resolve_rules": False, "resolve_random": False, "conflict_rules": []},
        "data_integrity": {"check_integrity": True,
                           "domain_connected": {"conductor": {"domain_group": [["plane", "via", "trace", "src", "sink"]],
                                                              "connected": True}},
                           "domain_adjacent": {"terminal": {"domain_group": [["src"], ["sink"]], "connected": False}}},
    }
    return geo, n, nz, len(plane) + len(via) + len(trace) + len(src) + len(sink)


def pp_problem():
    # copper is one 40 um voxel thick; scale rho by 40/35 so the sheet resistance equals 35 um copper
    mat = {"copper": {"rho_re": B.RHO_CU * 40e-6 / T, "rho_im": 0.0}}
    src = {"src": {"I_re": 1.0, "I_im": 0.0, "Y_re": 0.0, "Y_im": 0.0},
           "sink": {"V_re": 0.0, "V_im": 0.0, "Z_re": 0.0, "Z_im": 0.0}}
    return {
        "material_def": {"copper": {"domain_list": ["plane", "via", "trace", "src", "sink"], "material_type": "electric",
                                    "orientation_type": "isotropic", "var_type": "lumped"}},
        "source_def": {"src": {"domain_list": ["src"], "source_type": "current", "var_type": "lumped"},
                       "sink": {"domain_list": ["sink"], "source_type": "voltage", "var_type": "lumped"}},
        "sweep_solver": {"sim_ac": {"init": None, "param": {"freq": FREQ, "material_val": mat, "source_val": src}}},
    }


def run_pp(W, dx=PITCH, fhlike=False):
    import pypeec
    import resource
    import yaml
    tol = yaml.safe_load((HERE.parent / "pypeec" / "tolerance.yaml").read_text())
    t0 = time.perf_counter()
    geo, n, nz, nvox = pp_geometry(W, dx, fhlike)
    vox = pypeec.run_mesher_data(geo)
    sol = pypeec.run_solver_data(vox, pp_problem(), tol)
    dt = time.perf_counter() - t0
    sweep = sol["data_sweep"]["sim_ac"]
    term = sweep["source_values"]["src"]
    Z = complex(term["V"]) / complex(term["I"])
    status = sol.get("status", None)
    return dict(engine=("pypeec" if dx == PITCH else f"pypeec_{dx * 1e3:g}mm") + ("_fhport" if fhlike else ""), W_mm=W * 1e3, pitch_mm=dx * 1e3, grid=[n, n, nz], n_conductor_voxels=nvox, L=Z.imag / (2 * math.pi * FREQ),
                R=Z.real, runtime_s=dt, solver_ok=status,
                peak_rss_MB=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fh", default=str(Path.home() / "opt/src/FastHenry2/bin/fasthenry"))
    ap.add_argument("--engines", default="fh,pp")
    ap.add_argument("--widths", default="24,30,40,60,100")
    ap.add_argument("--fh-pitch", type=float, default=0.5, help="FastHenry plane pitch in mm")
    ap.add_argument("--fh-nw", type=int, default=3, help="FastHenry trace filaments across the width")
    ap.add_argument("--freq", type=float, default=1e6, help="frequency in Hz (1 for the DC comparison with ../fenicsx-uloop)")
    ap.add_argument("--pp-fhport", action="store_true", help="PyPEEC with a FastHenry-like port and 0.3 mm right via")
    ap.add_argument("--pp-pitch", type=float, default=0.5, help="PyPEEC voxel pitch in mm")
    args = ap.parse_args()
    widths = [float(w) * 1e-3 for w in args.widths.split(",")]
    global FREQ
    FREQ = args.freq
    path = HERE / ("results_window.json" if FREQ == 1e6 else f"results_window_f{FREQ:g}Hz.json")
    old = json.loads(path.read_text())["runs"] if path.exists() else []
    runs = []
    for eng in args.engines.split(","):
        for W in widths:
            r = run_fh(args.fh, W, args.fh_pitch * 1e-3, args.fh_nw) if eng == "fh" else run_pp(W, args.pp_pitch * 1e-3, args.pp_fhport)
            runs.append(r)
            print(json.dumps(r, default=str), flush=True)
    keep = [o for o in old if (o["engine"], o["W_mm"]) not in {(r["engine"], r["W_mm"]) for r in runs}]
    allruns = sorted(keep + runs, key=lambda r: (r["engine"], r["W_mm"]))
    for eng in sorted({r["engine"] for r in allruns}):                  # error of each window vs the full 100 mm board, same engine
        full = [r for r in allruns if r["engine"] == eng and r["W_mm"] == 100.0]
        for r in allruns:
            if r["engine"] == eng and full:
                r["L_err_vs_full_pct"] = 100 * (r["L"] / full[0]["L"] - 1)
                r["R_err_vs_full_pct"] = 100 * (r["R"] / full[0]["R"] - 1)
    path.write_text(json.dumps(dict(
        machine="AMD Ryzen 7 9800X3D 8-core/16-thread, 15 GiB RAM, WSL2", freq_Hz=FREQ,
        geometry="1 mm x 35 um U-trace 20 x 10 mm, two 0.3 mm vias, solid plane 0.2 mm below, square window W centred on the loop",
        runs=allruns), indent=1, default=str))


if __name__ == "__main__":
    main()
