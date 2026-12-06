"""Hands-on trial: PEEC with FastHenry 3.0.1 (MIT code, FastFieldSolvers 64-bit fixes).

Benchmarks (geometry from ../benchmarks.py):
  B4  rectangular loop 20 x 10 mm of round wire r = 0.25 mm, DC inductance vs thin-wire partial-inductance formula
  B4b circular loop R = 10 mm, r = 0.25 mm (polygon, N sides), DC inductance vs ring formula
  B9s square copper bar 1 x 1 mm, Rac/Rdc at 1 MHz vs scikit-fem 2D eddy-current reference (same cross-section)
  B12 PCB hot loop (no closed form): 2-layer 20 x 10 mm trace loop over a solid return plane (shows plane modelling cost)

FastHenry segments have rectangular cross-sections; a round wire of radius r is represented by a square of equal
geometric mean distance (GMD): GMD_round = r e^-1/4, GMD_square = 0.44705 s  ->  s = 0.7788 r / 0.44705 (Rosa/Grover).

Run:  python run_fasthenry.py --fh /path/to/fasthenry   -> results_fasthenry.json
"""
import argparse
import json
import math
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import benchmarks as B  # noqa: E402

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
OUT.mkdir(exist_ok=True)
S_EQ = math.exp(-0.25) * B.RLOOP["r"] / 0.44705  # equal-GMD square side


def run_fh(fh, name, text):
    inp = OUT / f"{name}.inp"
    inp.write_text(text)
    (OUT / "Zc.mat").unlink(missing_ok=True)
    t0 = time.perf_counter()
    p = subprocess.run([fh, inp.name], cwd=OUT, capture_output=True, text=True)
    dt = time.perf_counter() - t0
    (OUT / f"{name}.log").write_text(p.stdout + p.stderr)
    if p.returncode != 0 or not (OUT / "Zc.mat").exists():
        raise RuntimeError(f"FastHenry failed on {name}: see out/{name}.log")
    zc = (OUT / "Zc.mat").read_text()
    (OUT / f"{name}_Zc.mat").write_text(zc)
    res = []
    for m in re.finditer(r"frequency\s*=\s*([0-9.eE+-]+).*?\n\s*([0-9.eE+-]+)\s*([+-][0-9.eE+-]+)j", zc, re.S):
        f, R, X = float(m.group(1)), float(m.group(2)), float(m.group(3))
        res.append((f, R, X / (2 * math.pi * f)))
    nfil = re.search(r"filaments?:?\s*(\d+)", p.stdout)
    return res, dt, p.stdout


def header(fmin, fmax=None):
    fmax = fmax or fmin
    return f".units m\n.default sigma={1 / B.RHO_CU:.6e}\n", f".freq fmin={fmin} fmax={fmax} ndec=1\n.end\n"


def polyloop(name, pts, s, n_inc, fmin=1.0):
    h, tail = header(fmin)
    lines = [f"* {name}", h]
    for i, (x, y) in enumerate(pts):
        lines.append(f"N{i} x={x:.9e} y={y:.9e} z=0")
    lines.append(f"N{len(pts)} x={pts[0][0]:.9e} y={pts[0][1]:.9e} z=0")
    for i in range(len(pts)):
        lines.append(f"E{i} N{i} N{i + 1} w={s:.6e} h={s:.6e} nwinc={n_inc} nhinc={n_inc}")
    # small port gap: the port is between first and last node (same position -> zero gap)
    lines.append(f".external N0 N{len(pts)}")
    return "\n".join(lines) + "\n" + tail


def rect_pts(a, b, nper=1):
    corners = [(-a / 2, -b / 2), (a / 2, -b / 2), (a / 2, b / 2), (-a / 2, b / 2)]
    pts = []
    for i in range(4):
        (x0, y0), (x1, y1) = corners[i], corners[(i + 1) % 4]
        for k in range(nper):
            pts.append((x0 + (x1 - x0) * k / nper, y0 + (y1 - y0) * k / nper))
    return pts


def circ_pts(R, N):
    # vertex radius chosen so the polygon has the same enclosed area as the circle (first-order correction)
    Rv = R * math.sqrt(2 * math.pi / (N * math.sin(2 * math.pi / N)))
    return [(Rv * math.cos(2 * math.pi * k / N), Rv * math.sin(2 * math.pi * k / N)) for k in range(N)]


def bar(name, side, length, n_inc, ratio, f):
    h, tail = header(f)
    return (f"* {name}\n{h}N1 x=0 y=0 z=0\nN2 x={length} y=0 z=0\n"
            f"E1 N1 N2 w={side} h={side} nwinc={n_inc} nhinc={n_inc} rw={ratio} rh={ratio}\n"
            f".external N1 N2\n{tail}")


def hot_loop(name, plane_seg, fmin=1e6):
    """Trace loop on top layer (35 um, 1 mm wide) closed through a uniform return plane 0.2 mm below (FastHenry G plane)."""
    a, b, w, t, d = 20e-3, 10e-3, 1e-3, 35e-6, 0.2e-3
    h, tail = header(fmin)
    s = [f"* {name}", h,
         f"g1 x1={-15e-3} y1={-10e-3} z1={-d} x2={15e-3} y2={-10e-3} z2={-d} x3={15e-3} y3={10e-3} z3={-d}",
         f"+ thick={t} seg1={plane_seg} seg2={plane_seg}",
         f"+ nin1 ({-a / 2:.6e},0,{-d})", f"+ nin2 ({a / 2:.6e},0,{-d})",
         f"N1 x={-a / 2} y=0 z=0", f"N2 x={-a / 2} y={b / 2} z=0", f"N3 x={a / 2} y={b / 2} z=0", f"N4 x={a / 2} y=0 z=0",
         f"N5 x={-a / 2} y=0 z={-d}", f"N6 x={a / 2} y=0 z={-d}",
         f"E1 N1 N2 w={w} h={t} nhinc=1 nwinc=3", f"E2 N2 N3 w={w} h={t} nhinc=1 nwinc=3", f"E3 N3 N4 w={w} h={t} nhinc=1 nwinc=3",
         "E4 N4 N6 w=0.3e-3 h=0.3e-3", ".equiv N5 nin1", ".equiv N6 nin2", ".external N1 N5"]
    return "\n".join(s) + "\n" + tail


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fh", default=str(Path.home() / "opt/src/FastHenry2/bin/fasthenry"))
    args = ap.parse_args()
    ref = B.references()
    rows, conv = [], []

    # B4 rectangular loop, refine the filament subdivision
    for n_inc, nper in ((1, 1), (3, 4), (5, 8)):
        res, dt, _ = run_fh(args.fh, f"rect_n{n_inc}_{nper}", polyloop("rect", rect_pts(B.RLOOP["a"], B.RLOOP["b"], nper), S_EQ, n_inc))
        L = res[0][2]
        conv.append(dict(benchmark="B4", nwinc=n_inc, seg_per_side=nper, L=L, runtime_s=dt))
        print(f"B4 n_inc={n_inc} seg/side={nper}: L={L * 1e9:.4f} nH ({dt:.2f}s)", flush=True)
    rows.append(dict(benchmark="B4 rectangular loop 20x10 mm, r0.25 mm (DC, equal-GMD square 0.4355 mm)", quantity="L",
                     unit="H", reference_value=ref["rect_loop_L_dc"][0], reference_source=ref["rect_loop_L_dc"][2],
                     simulated_value=conv[-1]["L"], runtime_s=conv[-1]["runtime_s"],
                     settings=f"1 Hz, sigma Cu, {conv[-1]['seg_per_side']} segs/side, nwinc=nhinc={conv[-1]['nwinc']}, multipole order 2, tol 1e-3"))

    # B4b circular loop, polygon convergence
    for N in (32, 64, 128):
        res, dt, _ = run_fh(args.fh, f"circ_N{N}", polyloop("circ", circ_pts(B.CLOOP["R"], N), S_EQ, 3))
        L = res[0][2]
        conv.append(dict(benchmark="B4b", sides=N, L=L, runtime_s=dt))
        print(f"B4b N={N}: L={L * 1e9:.4f} nH ({dt:.2f}s)", flush=True)
    rows.append(dict(benchmark="B4b circular loop R10 mm, r0.25 mm (DC, 128-gon, equal-GMD square)", quantity="L", unit="H",
                     reference_value=ref["circ_loop_L_dc"][0], reference_source=ref["circ_loop_L_dc"][2],
                     simulated_value=conv[-1]["L"], runtime_s=conv[-1]["runtime_s"],
                     settings="1 Hz, 128 segments, area-preserving polygon, nwinc=nhinc=3"))

    # B9s square bar Rac/Rdc at 1 MHz
    bar_rows = []
    for n_inc, ratio in ((7, 1.0), (15, 1.5), (25, 1.5)):
        res_dc, _, _ = run_fh(args.fh, f"bar_dc_{n_inc}", bar("bar", 1e-3, 0.1, 1, 1.0, 1.0))
        res, dt, _ = run_fh(args.fh, f"bar_ac_{n_inc}", bar("bar", 1e-3, 0.1, n_inc, ratio, 1e6))
        ratio_ac = res[0][1] / res_dc[0][1]
        bar_rows.append(dict(nwinc=n_inc, rw=ratio, RacRdc=ratio_ac, runtime_s=dt))
        print(f"B9s n={n_inc} rw={ratio}: Rac/Rdc={ratio_ac:.4f} ({dt:.2f}s)", flush=True)
    conv += [dict(benchmark="B9s", **r) for r in bar_rows]
    rows.append(dict(benchmark="B9s square Cu bar 1x1 mm, 1 MHz", quantity="Rac/Rdc", unit="-", reference_value=None,
                     reference_source="scikit-fem 2D eddy-current solve of the same cross-section (see fem2d-skfem)",
                     simulated_value=bar_rows[-1]["RacRdc"], runtime_s=bar_rows[-1]["runtime_s"],
                     settings=f"1 MHz, nwinc=nhinc={bar_rows[-1]['nwinc']}, rw=rh={bar_rows[-1]['rw']}, length 100 mm"))

    # B12 hot loop over plane (plane discretisation cost)
    for seg in (20, 40, 60):
        res, dt, _ = run_fh(args.fh, f"hotloop_{seg}", hot_loop("hot", seg))
        f, R, L = res[0]
        conv.append(dict(benchmark="B12", plane_seg=seg, L=L, R=R, runtime_s=dt))
        print(f"B12 plane seg={seg}: L={L * 1e9:.4f} nH R={R * 1e3:.3f} mohm ({dt:.2f}s)", flush=True)

    for r in rows:
        if r["reference_value"]:
            r["error_pct"] = 100 * (r["simulated_value"] - r["reference_value"]) / r["reference_value"]
    (HERE / "results_fasthenry.json").write_text(json.dumps(dict(solver="FastHenry 3.0.1 (28May12)", rows=rows, convergence=conv), indent=1))
    for r in rows:
        print(r["benchmark"], r["simulated_value"], r.get("error_pct"))


if __name__ == "__main__":
    main()
