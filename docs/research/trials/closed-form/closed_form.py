"""Closed-form / empirical baseline on the same benchmarks as the solver trials.

Each model is compared with the benchmark reference (exact analytic, or the converged 2D FEM where no exact
solution exists; see ../benchmarks.py and ../fem2d-skfem/results_fem2d.json).
Run:  python closed_form.py   -> results_closed_form.json  (runtime is microseconds; recorded as measured)
"""
import json
import math
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import benchmarks as B  # noqa: E402

HERE = Path(__file__).resolve().parent


def fem_ref():
    p = HERE.parent / "fem2d-skfem" / "results_fem2d.json"
    d = json.loads(p.read_text())
    return d["richardson_B1"]


def timed(fn, *a):
    t0 = time.perf_counter()
    for _ in range(1000):
        v = fn(*a)
    return v, (time.perf_counter() - t0) / 1000


def main():
    ref = B.references()
    fr = fem_ref()
    FEMSRC = ("converged 2D FEM (scikit-fem P2, Richardson-extrapolated over 4 meshes; same solver reproduces "
              "Hammerstad-Jensen t=0 to 0.05 % and Cohn to 0.1 %), see fem2d-skfem")
    m, m0, s = B.MSTRIP, B.MSTRIP_T0, B.SLINE
    rows = []

    def add(model, bench, qty, unit, refv, refsrc, fn, *args, idx=None, settings=""):
        v, dt = timed(fn, *args)
        if idx is not None:
            v = v[idx]
        rows.append(dict(model=model, benchmark=bench, quantity=qty, unit=unit, reference_value=refv,
                         reference_source=refsrc, simulated_value=v, runtime_s=dt, settings=settings,
                         error_pct=100 * (v - refv) / refv))

    b1 = "B1 microstrip w3.0/h1.6/t35um/er4.4"
    add("IPC-2141", b1, "Z0", "ohm", fr["Z0"], FEMSRC, B.ipc2141_microstrip, m["w"], m["h"], m["t"], m["er"])
    add("Wheeler 1977", b1, "Z0", "ohm", fr["Z0"], FEMSRC, B.wheeler_1977_microstrip, m["w"], m["h"], m["t"], m["er"])
    add("Hammerstad-Jensen 1980", b1, "Z0", "ohm", fr["Z0"], FEMSRC, B.hammerstad_jensen, m["w"], m["h"], m["t"], m["er"], idx=0)
    add("Hammerstad-Jensen 1980", b1, "eps_eff", "-", fr["eeff"], FEMSRC, B.hammerstad_jensen, m["w"], m["h"], m["t"], m["er"], idx=1)
    b1b = "B1b microstrip t=0"
    add("IPC-2141", b1b, "Z0", "ohm", ref["microstrip_t0_Z0"][0], ref["microstrip_t0_Z0"][2], B.ipc2141_microstrip, m0["w"], m0["h"], 0.0, m0["er"])
    add("Wheeler 1977", b1b, "Z0", "ohm", ref["microstrip_t0_Z0"][0], ref["microstrip_t0_Z0"][2], B.wheeler_1977_microstrip, m0["w"], m0["h"], 0.0, m0["er"])
    b2 = "B2 stripline w0.5/b1.0/t0/er4.4"
    add("IPC-2141", b2, "Z0", "ohm", ref["stripline_Z0"][0], ref["stripline_Z0"][2], B.ipc2141_stripline, s["w"], s["b"], 0.0, s["er"])
    # loop inductance: classic single-turn 'square loop' approximation L = 2 mu0 l/pi (ln(l/r) - 0.774) is for squares;
    # we use the widely quoted rectangle approximation (Grover-type, no corner terms) as a rough engineering formula:
    rl = B.RLOOP
    rough = lambda a, b, r: B.MU0 / math.pi * (a * math.log(2 * a / r) + b * math.log(2 * b / r)
                                               - (a + b) * (2 - 0.25) + 2 * math.hypot(a, b)
                                               - a * math.asinh(a / b) - b * math.asinh(b / a))  # noqa: E731
    add("Grover rectangle formula (DC, closed form)", "B4 rectangular loop 20x10 mm, r0.25 mm (DC)", "L", "H",
        ref["rect_loop_L_dc"][0], ref["rect_loop_L_dc"][2], rough, rl["a"], rl["b"], rl["r"])
    add("Rosa ring formula", "B4b circular loop R10/r0.25 mm (DC)", "L", "H", ref["circ_loop_L_dc"][0],
        ref["circ_loop_L_dc"][2], B.circ_loop_L, B.CLOOP["R"], B.CLOOP["r"], True)
    tw = B.TWOWIRE
    add("naive V/gap (parallel-plate)", "B5 two cylinders a0.5/D3.0 mm, 1000 V", "E_peak", "V/m", ref["two_wire_Emax"][0],
        ref["two_wire_Emax"][2], lambda a, D, V: V / (D - 2 * a), tw["a"], tw["D"], tw["V"])
    add("Biot-Savart (filament)", "B7 H 5 mm above centre of 20x10 mm loop, 1 A", "H", "A/m", ref["rect_center_H"][0],
        ref["rect_center_H"][2], B.rect_center_H, B.HRECT["a"], B.HRECT["b"], B.HRECT["z"], B.HRECT["I"])
    w = B.WIRE_AC
    approx = lambda d, f, rho: (d / 2) / (2 * math.sqrt(rho / (math.pi * f * B.MU0))) + 0.25  # noqa: E731
    add("skin-depth approx r/(2 delta)+1/4", "B9 round wire d1.0 mm @1 MHz", "Rac/Rdc", "-", ref["wire_RacRdc"][0],
        ref["wire_RacRdc"][2], approx, w["d"], w["f"], w["rho"])
    add("rho L / A", "B8 trace 0.25 mm x 35 um x 100 mm", "R", "ohm", ref["trace_Rdc"][0], ref["trace_Rdc"][2],
        B.trace_rdc, B.TRACE["w"], B.TRACE["t"], B.TRACE["L"], B.TRACE["rho"])
    (HERE / "results_closed_form.json").write_text(json.dumps(rows, indent=1))
    for r in rows:
        print(f"{r['model']:42s} {r['benchmark'][:40]:40s} {r['quantity']:8s} ref={r['reference_value']:.5g} "
              f"cf={r['simulated_value']:.5g} err={r['error_pct']:+.2f}%")


if __name__ == "__main__":
    main()
