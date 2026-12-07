"""Optional external cross-checks of the tier-1 PEEC: PyPEEC (if installed) and FastHenry (only if the user
installed the binary and it is on ``PATH``; never bundled - Haixiao's decision on question #14).

Their values are reported in ``provenance.cross_checks`` of the V5 rows (and as a column in the UI loop table),
never as the primary value. Driver code reused and cleaned from the J1 trials ``pypeec/run_pypeec.py``,
``peec-window/run_window.py`` and ``fasthenry/run_fasthenry.py``. PyPEEC's numerical options are its shipped
example ``tolerance.yaml`` (MPL-2.0, copied unchanged to ``pcb_em_sim/data/pypeec_tolerance.yaml``).
"""
from __future__ import annotations

import math
import re
import shutil
import subprocess
import tempfile
import time
from importlib import resources
from pathlib import Path

from ..constants import RHO_CU


def fasthenry_path() -> str | None:
    """The user-installed FastHenry binary on PATH, or None."""
    return shutil.which("fasthenry")


def _quiet_pypeec() -> None:
    """PyPEEC logs every solver step at DEBUG through scilogger; read a warnings-only config instead (must be set
    before pypeec is imported)."""
    import os
    if "SCILOGGER" not in os.environ:
        os.environ["SCILOGGER"] = str(resources.files("pcb_em_sim.data").joinpath("scilogger_quiet.ini"))


def pypeec_available() -> bool:
    _quiet_pypeec()
    try:
        import pypeec  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def _unavailable(name: str, why: str) -> dict:
    return {"method": name, "value": None, "applicable": False, "note": why}


# ---------------------------------------------------------------------------------------------
# FastHenry
# ---------------------------------------------------------------------------------------------
def run_fasthenry(deck: str, timeout: float = 300) -> list[tuple[float, float, float]]:
    """Run a FastHenry deck in a temporary folder; returns [(f, R, L)] from Zc.mat."""
    fh = fasthenry_path()
    if fh is None:
        raise RuntimeError("fasthenry not on PATH")
    with tempfile.TemporaryDirectory(prefix="pcbem_fh_") as d:
        (Path(d) / "deck.inp").write_text(deck)
        p = subprocess.run([fh, "deck.inp"], cwd=d, capture_output=True, text=True, timeout=timeout)
        zc = Path(d) / "Zc.mat"
        if p.returncode != 0 or not zc.exists():
            raise RuntimeError(f"FastHenry failed (exit {p.returncode}): {(p.stdout + p.stderr)[-400:]}")
        out = []
        for m in re.finditer(r"frequency\s*=\s*([0-9.eE+-]+).*?\n\s*([0-9.eE+-]+)\s*([+-][0-9.eE+-]+)j",
                             zc.read_text(), re.S):
            f, R, X = float(m.group(1)), float(m.group(2)), float(m.group(3))
            out.append((f, R, X / (2 * math.pi * f)))
        return out


def fasthenry_wire_loop_deck(a: float, b: float, r: float, f: float, n_inc: int = 5) -> str:
    s = math.exp(-0.25) * r / 0.44705                 # equal-GMD square side of the round wire
    pts = [(-a / 2, -b / 2), (a / 2, -b / 2), (a / 2, b / 2), (-a / 2, b / 2)]
    lines = ["* V5a wire loop (pcb-em-sim cross-check)", ".units m", f".default sigma={1 / RHO_CU:.6e}"]
    for i, (x, y) in enumerate(pts + pts[:1]):
        lines.append(f"N{i} x={x:.9e} y={y:.9e} z=0")
    for i in range(4):
        lines.append(f"E{i} N{i} N{i + 1} w={s:.6e} h={s:.6e} nwinc={n_inc} nhinc={n_inc}")
    lines += [".external N0 N4", f".freq fmin={f} fmax={f} ndec=1", ".end"]
    return "\n".join(lines) + "\n"


def fasthenry_v5b_deck(f: float, pitch: float = 0.5e-3, nw: int = 9) -> str:
    a, bh, w, t, d = 20e-3, 10e-3, 1e-3, 35e-6, 0.2e-3
    px, py = 30e-3, 20e-3
    s1, s2 = int(round(px / pitch)), int(round(py / pitch))
    lines = ["* V5b PCB U-loop (pcb-em-sim cross-check)", ".units m", f".default sigma={1 / RHO_CU:.6e}",
             f"g1 x1={-px / 2} y1={-py / 2} z1={-d} x2={px / 2} y2={-py / 2} z2={-d} x3={px / 2} y3={py / 2} z3={-d}",
             f"+ thick={t} seg1={s1} seg2={s2}",
             f"+ nin1 ({-a / 2:.6e},{-bh / 2:.6e},{-d})", f"+ nin2 ({a / 2:.6e},{-bh / 2:.6e},{-d})",
             f"N1 x={-a / 2} y={-bh / 2} z=0", f"N2 x={-a / 2} y={bh / 2} z=0", f"N3 x={a / 2} y={bh / 2} z=0",
             f"N4 x={a / 2} y={-bh / 2} z=0", f"N5 x={-a / 2} y={-bh / 2} z={-d}", f"N6 x={a / 2} y={-bh / 2} z={-d}",
             f"E1 N1 N2 w={w} h={t} nhinc=1 nwinc={nw}", f"E2 N2 N3 w={w} h={t} nhinc=1 nwinc={nw}",
             f"E3 N3 N4 w={w} h={t} nhinc=1 nwinc={nw}", "E4 N4 N6 w=0.3e-3 h=0.3e-3",
             ".equiv N5 nin1", ".equiv N6 nin2", ".external N1 N5", f".freq fmin={f} fmax={f} ndec=1", ".end"]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------------------------
# PyPEEC
# ---------------------------------------------------------------------------------------------
def _pypeec_tolerance() -> dict:
    import yaml
    return yaml.safe_load(resources.files("pcb_em_sim.data").joinpath("pypeec_tolerance.yaml").read_text())


def _pypeec_problem(freq: float, rho: float) -> dict:
    mat = {"copper": {"rho_re": rho, "rho_im": 0.0}}
    src = {"src": {"I_re": 1.0, "I_im": 0.0, "Y_re": 0.0, "Y_im": 0.0},
           "sink": {"V_re": 0.0, "V_im": 0.0, "Z_re": 0.0, "Z_im": 0.0}}
    return {"material_def": {"copper": {"domain_list": ["cu", "src", "sink"], "material_type": "electric",
                                        "orientation_type": "isotropic", "var_type": "lumped"}},
            "source_def": {"src": {"domain_list": ["src"], "source_type": "current", "var_type": "lumped"},
                           "sink": {"domain_list": ["sink"], "source_type": "voltage", "var_type": "lumped"}},
            "sweep_solver": {"sim": {"init": None, "param": {"freq": freq, "material_val": mat, "source_val": src}}}}


def _pypeec_run(n, d, domains: dict, freq: float, rho: float) -> tuple[float, float]:
    _quiet_pypeec()
    import pypeec
    geo = {"mesh_type": "voxel",
           "data_voxelize": {"param": {"n": list(n), "d": list(d), "c": [0.0, 0.0, 0.0]}, "domain_index": domains},
           "data_point": {"check_cloud": False, "filter_cloud": False, "pts_cloud": []},
           "data_resampling": {"use_reduce": False, "use_resample": False, "resampling_factor": [1, 1, 1]},
           "data_conflict": {"resolve_rules": False, "resolve_random": False, "conflict_rules": []},
           "data_integrity": {"check_integrity": True,
                              "domain_connected": {"c": {"domain_group": [["cu", "src", "sink"]], "connected": True}},
                              "domain_adjacent": {"t": {"domain_group": [["src"], ["sink"]], "connected": False}}}}
    vox = pypeec.run_mesher_data(geo)
    sol = pypeec.run_solver_data(vox, _pypeec_problem(freq, rho), _pypeec_tolerance())
    term = sol["data_sweep"]["sim"]["source_values"]["src"]
    Z = complex(term["V"]) / complex(term["I"])
    return Z.real, Z.imag / (2 * math.pi * freq)


def pypeec_wire_loop(a: float, b: float, r: float, k: int, freq: float) -> float:
    """PyPEEC voxel loop (equal-GMD square wire, k x k voxels), L at ``freq`` (1 kHz ~ DC distribution)."""
    s = math.exp(-0.25) * r / 0.44705
    d = s / k
    na, nb = int(round(a / d)), int(round(b / d))
    nx, ny, nz = na + k, nb + k, k
    cu, src, sink = [], [], []
    xc = nx // 2
    for iz in range(nz):
        for iy in range(ny):
            for ix in range(nx):
                if not (ix < k or ix >= nx - k or iy < k or iy >= ny - k):
                    continue
                idx = ix + iy * nx + iz * nx * ny
                if iy < k and ix == xc - 1:
                    src.append(idx)
                elif iy < k and ix == xc + 1:
                    sink.append(idx)
                elif iy < k and ix == xc:
                    continue
                else:
                    cu.append(idx)
    return _pypeec_run((nx, ny, nz), (d, d, d), {"cu": cu, "src": src, "sink": sink}, freq, RHO_CU)[1]


def pypeec_v5b(dx: float, freq: float) -> float:
    """PyPEEC voxel model of V5b with the FastHenry-like port (trial ``--pp-fhport``): 30 x 20 mm plane."""
    a, bh, w, t, D = 20e-3, 10e-3, 1e-3, 35e-6, 0.2e-3
    dz = 40e-6
    nx, ny = int(round(30e-3 / dx)), int(round(20e-3 / dx))
    nx += nx % 2
    ny += ny % 2
    nz = int(round(D / dz)) + 1
    ztr = nz - 1

    def idx(ix, iy, iz):
        return ix + iy * nx + iz * nx * ny

    def lo(x, n):
        return int(round((x + n * dx / 2) / dx))

    xl, xr = lo(-a / 2 - w / 2, nx), lo(a / 2 - w / 2, nx)
    yb, yt = lo(-bh / 2 - w / 2, ny), lo(bh / 2 - w / 2, ny)
    k = max(1, int(round(w / dx)))
    src = [idx(xl + i, yb + j, ztr) for i in range(k) for j in range(k)]
    sink = [idx(xl + i, yb + j, 0) for i in range(k) for j in range(k)]
    plane = sorted(set(idx(ix, iy, 0) for iy in range(ny) for ix in range(nx)) - set(sink))
    mv = max(1, int(round(0.3e-3 / dx)))
    o = (k - mv) // 2
    via = [idx(xr + o + i, yb + o + j, iz) for iz in range(1, ztr) for i in range(mv) for j in range(mv)]
    trace = set()
    for iy in range(yb + k, yt + k):
        trace.update(idx(xl + i, iy, ztr) for i in range(k))
    for ix in range(xl, xr + k):
        trace.update(idx(ix, yt + j, ztr) for j in range(k))
    for iy in range(yb, yt + k):
        trace.update(idx(xr + i, iy, ztr) for i in range(k))
    cu = sorted(set(plane) | set(via) | trace)
    return _pypeec_run((nx, ny, nz), (dx, dx, dz), {"cu": cu, "src": src, "sink": sink}, freq,
                       RHO_CU * dz / t)[1]


# ---------------------------------------------------------------------------------------------
# cross-check blocks for the benchmark rows
# ---------------------------------------------------------------------------------------------
def _timed(fn, *a):
    t0 = time.perf_counter()
    v = fn(*a)
    return v, time.perf_counter() - t0


def cross_checks_wire_loop(a: float, b: float, r: float, profile: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {"L_dc": [], "L_1MHz": []}
    if pypeec_available():
        import pypeec
        k = 3 if profile == "quick" else 4
        try:
            v, dt = _timed(pypeec_wire_loop, a, b, r, k, 1e3)
            out["L_dc"].append({"method": f"PyPEEC {pypeec.__version__} voxel PEEC, k = {k} voxels across the "
                                          "equal-GMD square wire, 1 kHz (DC distribution); optional cross-check",
                                "value": v, "runtime_s": dt})
        except Exception as e:  # noqa: BLE001
            out["L_dc"].append(_unavailable("PyPEEC", f"failed: {e}"))
    else:
        out["L_dc"].append(_unavailable("PyPEEC", "not installed (optional cross-check)"))
    if fasthenry_path():
        for q, f in (("L_dc", 1.0), ("L_1MHz", 1e6)):
            try:
                res, dt = _timed(run_fasthenry, fasthenry_wire_loop_deck(a, b, r, f))
                out[q].append({"method": "FastHenry (user-installed, external validator), equal-GMD square wire "
                                         "5 x 5 filaments", "value": res[0][2], "runtime_s": dt})
            except Exception as e:  # noqa: BLE001
                out[q].append(_unavailable("FastHenry", f"failed: {e}"))
    else:
        out["L_dc"].append(_unavailable("FastHenry", "not on PATH (optional, user-installed; never bundled)"))
    return out


def cross_checks_v5b(profile: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {"L_dc": [], "L_1MHz": []}
    if pypeec_available():
        import pypeec
        dx = 0.5e-3 if profile == "quick" else 0.25e-3
        for q, f in (("L_dc", 1.0), ("L_1MHz", 1e6)):
            try:
                v, dt = _timed(pypeec_v5b, dx, f)
                out[q].append({"method": f"PyPEEC {pypeec.__version__} voxel PEEC, {dx * 1e3:g} mm voxels, port "
                                         "across the gap (1 mm), 0.3 mm via column; optional cross-check "
                                         "(first-order staircase convergence, J1 trial)", "value": v,
                               "runtime_s": dt})
            except Exception as e:  # noqa: BLE001
                out[q].append(_unavailable("PyPEEC", f"failed: {e}"))
    else:
        out["L_dc"].append(_unavailable("PyPEEC", "not installed (optional cross-check)"))
    if fasthenry_path():
        for q, f in (("L_dc", 1.0), ("L_1MHz", 1e6)):
            try:
                res, dt = _timed(run_fasthenry, fasthenry_v5b_deck(f))
                out[q].append({"method": "FastHenry (user-installed, external validator), 0.5 mm plane mesh, "
                                         "9 filaments across the trace, point port", "value": res[0][2],
                               "runtime_s": dt})
            except Exception as e:  # noqa: BLE001
                out[q].append(_unavailable("FastHenry", f"failed: {e}"))
    else:
        out["L_dc"].append(_unavailable("FastHenry", "not on PATH (optional, user-installed; never bundled)"))
    return out
