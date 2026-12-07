"""Tier 0: closed-form and empirical screening models (report Approach 1), evaluated in microseconds.

Cleaned from the J1 trial module ``docs/research/trials/benchmarks.py`` (same formulas, same numbers) and
extended with Kirschning-Jansen coupled microstrip, skin-depth AC resistance, the naive clearance screen and
vectorised Biot-Savart.

Every public model returns a :class:`~pcb_em_sim.provenance.Value` (or a dict of them) whose provenance holds
``tier: 0``, the method and its literature source, and ``validity``: the model's stated validity range, the
inputs checked against it, ``in_range`` and a list of ``violations``. Out-of-range use is never silent.

The ``*_raw`` helpers return bare floats (used by the solvers and the benchmark references).
"""
from __future__ import annotations

import math
from typing import Iterable, Sequence

import numpy as np
from scipy.special import ellipk, jv

from ..constants import ETA0, MU0, RHO_CU
from ..provenance import Value, provenance

__all__ = [
    "hammerstad_jensen", "kirschning_jansen_coupled", "cohn_stripline", "ipc2141_microstrip", "ipc2141_stripline",
    "wheeler_microstrip", "trace_rdc", "skin_depth", "trace_rac", "trace_rac_cross_check", "wire_rac_ratio", "clearance_screen",
    "rect_loop_inductance", "circular_loop_inductance", "biot_savart_polyline", "loop_axis_h", "annulus_resistance",
    "two_cylinder_peak_e", "validity",
]


# ---------------------------------------------------------------------------------------------
# validity bookkeeping
# ---------------------------------------------------------------------------------------------
def validity(ranges: dict[str, tuple[float | None, float | None]], inputs: dict[str, float],
             note: str = "") -> dict:
    """Check ``inputs`` against ``ranges`` ({name: (lo, hi)}, None = unbounded).

    Returns the provenance ``validity`` block: ``{"range", "inputs", "in_range", "violations", "note"}``.
    """
    viol = []
    for k, (lo, hi) in ranges.items():
        v = inputs.get(k)
        if v is None:
            continue
        if lo is not None and v < lo:
            viol.append(f"{k} = {v:.4g} below the validity range minimum {lo:g}")
        if hi is not None and v > hi:
            viol.append(f"{k} = {v:.4g} above the validity range maximum {hi:g}")
    return {"range": {k: list(r) for k, r in ranges.items()}, "inputs": {k: float(v) for k, v in inputs.items()},
            "in_range": not viol, "violations": viol, "note": note}


def _p(method: str, source: str, val: dict, **extra) -> dict:
    return provenance(0, method, source=source, validity=val, **extra)


# ---------------------------------------------------------------------------------------------
# microstrip: Hammerstad & Jensen 1980
# ---------------------------------------------------------------------------------------------
def _hj_z01(u: float) -> float:
    """Air-filled microstrip impedance Z01(u), u = w/h (H&J eq. 1)."""
    f = 6 + (2 * math.pi - 6) * math.exp(-(30.666 / u) ** 0.7528)
    return ETA0 / (2 * math.pi) * math.log(f / u + math.sqrt(1 + (2 / u) ** 2))


def _hj_a(u: float) -> float:
    return 1 + math.log((u**4 + (u / 52) ** 2) / (u**4 + 0.432)) / 49 + math.log(1 + (u / 18.1) ** 3) / 18.7


def _hj_b(er: float) -> float:
    return 0.564 * ((er - 0.9) / (er + 3)) ** 0.053


def _hj_eeff(u: float, er: float) -> float:
    return (er + 1) / 2 + (er - 1) / 2 * (1 + 10 / u) ** (-_hj_a(u) * _hj_b(er))


def hammerstad_jensen_raw(w: float, h: float, t: float, er: float) -> tuple[float, float]:
    """(Z0 [ohm], eps_eff) of a microstrip, Hammerstad & Jensen 1980 incl. their strip-thickness correction."""
    u = w / h
    if t > 0:
        tn = t / h
        du1 = tn / math.pi * math.log(1 + 4 * math.e / (tn / math.tanh(math.sqrt(6.517 * u)) ** 2))
        dur = 0.5 * (1 + 1 / math.cosh(math.sqrt(er - 1))) * du1
        u1, ur = u + du1, u + dur
        ee = _hj_eeff(ur, er) * (_hj_z01(u1) / _hj_z01(ur)) ** 2
        return _hj_z01(ur) / math.sqrt(_hj_eeff(ur, er)), ee
    ee = _hj_eeff(u, er)
    return _hj_z01(u) / math.sqrt(ee), ee


def hammerstad_jensen(w: float, h: float, t: float, er: float) -> dict[str, Value]:
    """Microstrip Z0 and eps_eff (quasi-static), Hammerstad & Jensen 1980 with thickness correction.

    Stated accuracy (t = 0): Z0 better than 0.01 % for w/h <= 1, 0.03 % for w/h <= 1000; eps_eff better than
    0.2 % for er < 128. The thickness correction adds an estimated < 0.5 %.
    """
    z0, ee = hammerstad_jensen_raw(w, h, t, er)
    val = validity({"w_over_h": (0.01, 100.0), "er": (1.0, 128.0), "t_over_h": (0.0, 0.2)},
                   {"w_over_h": w / h, "er": er, "t_over_h": t / h},
                   "stated: Z0 < 0.03 %, eps_eff < 0.2 % for t = 0; thickness correction est. < 0.5 %")
    src = "Hammerstad & Jensen, IEEE MTT-S Digest 1980, pp. 407-409"
    ents = [{"w_m": w, "h_m": h, "t_m": t, "er": er}]
    return {"Z0": Value(z0, "ohm", _p("Hammerstad-Jensen microstrip (closed form)", src, val, entities=ents)),
            "eeff": Value(ee, "1", _p("Hammerstad-Jensen microstrip (closed form)", src, val, entities=ents))}


def wheeler_microstrip(w: float, h: float, t: float, er: float) -> Value:
    """Wheeler 1977 microstrip Z0 incl. thickness (Wadell eq. 3.2.2.x); a second closed-form opinion."""
    weff = w + t * (1 + 1 / er) / (2 * math.pi) * math.log(
        4 * math.e / math.sqrt((t / h) ** 2 + (1 / math.pi / (w / t + 1.1)) ** 2)) if t > 0 else w
    k = (14 + 8 / er) / 11 * 4 * h / weff
    z = 42.4 / math.sqrt(er + 1) * math.log(1 + 4 * h / weff * (k + math.sqrt(k**2 + (1 + 1 / er) / 2 * math.pi**2)))
    val = validity({"w_over_h": (0.01, 100.0), "er": (1.0, 128.0)}, {"w_over_h": w / h, "er": er},
                   "about 1 % vs exact quasi-static solutions")
    return Value(z, "ohm", _p("Wheeler 1977 microstrip (closed form)", "Wheeler, IEEE MTT 1977; Wadell 1991", val))


def ipc2141_microstrip(w: float, h: float, t: float, er: float) -> Value:
    """IPC-2141 surface microstrip. **Comparison only**: errs by up to 25-44 % outside its narrow range and by
    1.5 % on the V1 geometry; never used for findings."""
    z = 87 / math.sqrt(er + 1.41) * math.log(5.98 * h / (0.8 * w + t))
    val = validity({"w_over_h": (0.1, 2.0), "er": (1.0, 15.0)}, {"w_over_h": w / h, "er": er},
                   "labelled comparison only; up to 25 % error vs field solvers (Approach 1)")
    return Value(z, "ohm", _p("IPC-2141 microstrip (empirical, comparison only)", "IPC-2141A (2004)", val,
                              comparison_only=True))


# ---------------------------------------------------------------------------------------------
# coupled microstrip: Kirschning & Jansen 1984 (static even/odd modes)
# ---------------------------------------------------------------------------------------------
def kirschning_jansen_coupled_raw(w: float, s: float, h: float, er: float) -> dict[str, float]:
    """Static even/odd-mode eps_eff and Z0 of symmetric coupled microstrips (t = 0), Kirschning & Jansen 1984
    (as implemented in Qucs / Wadell). Returns {"Z0_even", "Z0_odd", "eeff_even", "eeff_odd"}."""
    u, g = w / h, s / h
    z0_single, ee = hammerstad_jensen_raw(w, h, 0.0, er)
    # even mode eps_eff
    v = u * (20 + g * g) / (10 + g * g) + g * math.exp(-g)
    ee_e = (er + 1) / 2 + (er - 1) / 2 * (1 + 10 / v) ** (-_hj_a(v) * _hj_b(er))
    # odd mode eps_eff
    ao = 0.7287 * (ee - (er + 1) / 2) * (1 - math.exp(-0.179 * u))
    bo = 0.747 * er / (0.15 + er)
    co = bo - (bo - 0.207) * math.exp(-0.414 * u)
    do = 0.593 + 0.694 * math.exp(-0.562 * u)
    ee_o = ((er + 1) / 2 + ao - ee) * math.exp(-co * g**do) + ee
    # impedances
    q1 = 0.8695 * u**0.194
    q2 = 1 + 0.7519 * g + 0.189 * g**2.31
    q3 = 0.1975 + (16.6 + (8.4 / g) ** 6) ** -0.387 + math.log(g**10 / (1 + (g / 3.4) ** 10)) / 241
    q4 = 2 * q1 / q2 / (math.exp(-g) * u**q3 + (2 - math.exp(-g)) * u**-q3)
    q5 = 1.794 + 1.14 * math.log(1 + 0.638 / (g + 0.517 * g**2.43))
    q6 = 0.2305 + math.log(g**10 / (1 + (g / 5.8) ** 10)) / 281.3 + math.log(1 + 0.598 * g**1.154) / 5.1
    q7 = (10 + 190 * g * g) / (1 + 82.3 * g**3)
    q8 = math.exp(-6.5 - 0.95 * math.log(g) - (g / 0.15) ** 5)
    q9 = math.log(q7) * (q8 + 1 / 16.5)
    q10 = (q2 * q4 - q5 * math.exp(math.log(u) * q6 * u**-q9)) / q2
    se = math.sqrt(ee)
    z_e = z0_single * math.sqrt(ee / ee_e) / (1 - z0_single / ETA0 * se * q4)
    z_o = z0_single * math.sqrt(ee / ee_o) / (1 - z0_single / ETA0 * se * q10)
    return {"Z0_even": z_e, "Z0_odd": z_o, "eeff_even": ee_e, "eeff_odd": ee_o}


def kirschning_jansen_coupled(w: float, s: float, h: float, er: float, t: float = 0.0) -> dict[str, Value]:
    """Coupled microstrip even/odd Z0 and eps_eff (static), Kirschning & Jansen 1984; stated accuracy 0.6 %
    for 0.1 <= w/h <= 10, 0.1 <= s/h <= 10, 1 <= er <= 18. ``t`` > 0 is not modelled (flagged)."""
    r = kirschning_jansen_coupled_raw(w, s, h, er)
    val = validity({"w_over_h": (0.1, 10.0), "s_over_h": (0.1, 10.0), "er": (1.0, 18.0), "t_m": (0.0, 0.0)},
                   {"w_over_h": w / h, "s_over_h": s / h, "er": er, "t_m": t},
                   "stated static accuracy 0.6 %; strip thickness not modelled")
    src = "Kirschning & Jansen, IEEE MTT-32 (1984) 83-90"
    units = {"Z0_even": "ohm", "Z0_odd": "ohm", "eeff_even": "1", "eeff_odd": "1"}
    return {k: Value(v, units[k], _p("Kirschning-Jansen coupled microstrip (closed form)", src, val))
            for k, v in r.items()}


# ---------------------------------------------------------------------------------------------
# stripline
# ---------------------------------------------------------------------------------------------
def cohn_stripline_raw(w: float, b: float, er: float) -> float:
    """Exact symmetric stripline (t = 0), Cohn 1954: Z0 = 30 pi / sqrt(er) K(k) / K(k'), k = sech(pi w / 2b)."""
    k = 1 / math.cosh(math.pi * w / (2 * b))
    kp = math.tanh(math.pi * w / (2 * b))
    return 30 * math.pi / math.sqrt(er) * float(ellipk(k**2)) / float(ellipk(kp**2))  # scipy ellipk takes m = k^2


def cohn_stripline(w: float, b: float, er: float, t: float = 0.0) -> Value:
    """Symmetric stripline Z0, Cohn 1954 conformal map: exact for t = 0 (``t`` > 0 is flagged, not corrected)."""
    val = validity({"t_over_b": (0.0, 0.0), "er": (1.0, None)}, {"t_over_b": t / b, "er": er},
                   "exact for a zero-thickness strip centred between infinite planes")
    return Value(cohn_stripline_raw(w, b, er), "ohm",
                 _p("Cohn stripline (exact conformal map)", "Cohn, IRE Trans. MTT-2 (1954) 52-57", val))


def ipc2141_stripline(w: float, b: float, t: float, er: float) -> Value:
    """IPC-2141 symmetric stripline. **Comparison only** (-7 % on V2)."""
    z = 60 / math.sqrt(er) * math.log(1.9 * b / (0.8 * w + t))
    val = validity({"w_over_b_minus_t": (0.0, 0.35), "t_over_b": (0.0, 0.25)},
                   {"w_over_b_minus_t": w / (b - t), "t_over_b": t / b},
                   "labelled comparison only; -7 % on the V2 stripline")
    return Value(z, "ohm", _p("IPC-2141 stripline (empirical, comparison only)", "IPC-2141A (2004)", val,
                              comparison_only=True))


# ---------------------------------------------------------------------------------------------
# resistance
# ---------------------------------------------------------------------------------------------
def trace_rdc(w: float, t: float, length: float, rho: float = RHO_CU) -> Value:
    """DC resistance R = rho L / (w t) of a straight trace (exact for uniform current)."""
    val = validity({"length_over_w": (1.0, None)}, {"length_over_w": length / w},
                   "exact for a long straight trace; ends, bends and pads add spreading resistance")
    return Value(rho * length / (w * t), "ohm",
                 _p("rho L / A (closed form)", "Ohm's law, uniform current", val, entities=[
                     {"w_m": w, "t_m": t, "length_m": length, "rho_ohm_m": rho}]))


def skin_depth(f: float, rho: float = RHO_CU, mur: float = 1.0) -> float:
    """Skin depth delta = sqrt(rho / (pi f mu)) in m."""
    return math.sqrt(rho / (math.pi * f * MU0 * mur))


def trace_rac_cross_check(w: float, t: float, f: float, rho: float = RHO_CU, *, return_plane: bool = False) -> dict:
    """Cross-check entry for an AC-resistance result: the skin-depth shell value when it applies, otherwise
    ``value: None`` with ``applicable: False`` and the reason. Not applicable when t < 2 delta (the shell is
    clipped and the formula returns ~1 although a nearby return already crowds the current) or when a return
    plane is present (proximity crowding onto the facing side, which the shell model ignores; V6c: FEM 1.48 vs
    shell 1.00)."""
    v = trace_rac(w, t, f, rho)
    reasons = []
    if not v.provenance["validity"]["in_range"]:
        reasons.append(f"t/delta = {t / v.provenance['skin_depth_m']:.2f} < 2")
    if return_plane:
        reasons.append("return plane present: proximity crowding not in the skin-shell model")
    if reasons:
        return {"method": "skin-depth shell, no proximity (tier 0)", "value": None, "applicable": False,
                "note": "not applicable: " + "; ".join(reasons), "shell_value": v.value}
    return {"method": "skin-depth shell, no proximity (tier 0)", "value": v.value, "applicable": True}


def trace_rac(w: float, t: float, f: float, rho: float = RHO_CU) -> Value:
    """Rac/Rdc of an isolated rectangular trace from the skin depth: the current flows in a surface shell of
    depth delta (clipped to the half-dimensions). Skin effect only, no proximity effect (no return plane)."""
    d = skin_depth(f, rho)
    dw, dt = min(d, w / 2), min(d, t / 2)
    a_eff = w * t - (w - 2 * dw) * (t - 2 * dt)
    ratio = max(1.0, w * t / a_eff)
    val = validity({"t_over_delta": (2.0, None)}, {"t_over_delta": t / d},
                   "skin effect only; no proximity / return-plane crowding (use the 2D eddy FEM)")
    return Value(ratio, "1", _p("skin-depth shell (closed form)", "Wheeler incremental-inductance rule", val,
                                frequency_hz=f, skin_depth_m=d))


def wire_rac_ratio_raw(d: float, f: float, rho: float = RHO_CU) -> tuple[float, float]:
    """Exact Rac/Rdc of an isolated round wire (Bessel J0/J1) and the skin depth."""
    a = d / 2
    delta = math.sqrt(rho / (math.pi * f * MU0))
    k = (1 - 1j) / delta
    z = (k * a / 2) * jv(0, k * a) / jv(1, k * a)
    return float(z.real), delta


def wire_rac_ratio(d: float, f: float, rho: float = RHO_CU) -> Value:
    """Exact Rac/Rdc of an isolated straight round wire (Bessel solution)."""
    r, delta = wire_rac_ratio_raw(d, f, rho)
    return Value(r, "1", _p("Bessel J0/J1 round wire (exact)", "e.g. Ramo, Whinnery & Van Duzer, sec. 5.6",
                            validity({}, {}, "exact for an isolated straight round wire"), frequency_hz=f,
                            skin_depth_m=delta))


def annulus_resistance(a: float, b: float, t: float, rho: float = RHO_CU) -> Value:
    """Exact resistance of an annular sheet (via of radius a in a disc of radius b): rho ln(b/a) / (2 pi t)."""
    return Value(rho * math.log(b / a) / (2 * math.pi * t), "ohm",
                 _p("annular sheet rho ln(b/a)/(2 pi t) (exact)", "Laplace in polar coordinates",
                    validity({"b_over_a": (1.0, None)}, {"b_over_a": b / a}, "exact")))


# ---------------------------------------------------------------------------------------------
# clearance
# ---------------------------------------------------------------------------------------------
EDGE_BOUND_MARGIN = 1.25


def clearance_screen(voltage: float, gap: float, e_limit: float | None = None, enhancement: float = 3.0, *,
                     copper_t: float | None = None, plane_distance: float | None = None) -> Value:
    """Naive clearance screen E = V / gap with a conservative flag. **Screen only**: never report the value as a
    peak field; flagged gaps go to the tier-1 2D cross-section FEM (:func:`pcb_em_sim.solvers.xsection.clearance_gap`).

    V/gap underestimates the peak field at copper edges by 1.5-15x (thin copper, wide gaps are worst: 3.5x on
    V7b, 7x for 1 oz copper across 2 mm), so a fixed multiple of V/gap is *not* conservative. The flag compares
    ``e_limit`` with the bound ``max(enhancement * V/gap, 1.25 * E_edge)``, where E_edge is the exact peak field
    of two parallel cylinders of radius t/2 (the rounded copper edges) at the gap distance; with
    ``plane_distance`` (copper bottom to a reference plane) also 1.25x the edge-to-plane field at the full
    voltage (image cylinder). Checked against the 2D FEM for t = 18-70 um, gaps 0.1-3 mm, widths 0.25-5 mm,
    with and without a plane: the bound is 1.2-2.5x above the FEM peak. ``copper_t`` defaults to 35 um (flagged
    in the provenance as an assumption)."""
    e = abs(voltage) / gap
    t_assumed = copper_t is None
    t = 35e-6 if t_assumed else copper_t
    r = t / 2
    e_edge = two_cylinder_peak_e(r, gap + 2 * r, abs(voltage))
    e_plane = None
    if plane_distance is not None and plane_distance > 0:
        e_plane = two_cylinder_peak_e(r, 2 * (plane_distance + r), 2 * abs(voltage))
    bound = max(enhancement * e, EDGE_BOUND_MARGIN * e_edge, EDGE_BOUND_MARGIN * (e_plane or 0.0))
    flag = None if e_limit is None else bool(bound > e_limit)
    val = validity({}, {}, "average field only; the conservative bound E_bound (rounded-edge cylinder model) drives "
                           "the flag")
    return Value(e, "V/m", _p("naive V/gap screen (conservative flag only)", "uniform-field approximation; "
                              "two-cylinder edge bound for the flag", val,
                              screen_only=True, flag=flag, enhancement_factor=enhancement, e_limit_v_per_m=e_limit,
                              E_bound_v_per_m=bound, E_edge_two_cylinder_v_per_m=e_edge,
                              E_edge_to_plane_v_per_m=e_plane, bound_margin=EDGE_BOUND_MARGIN,
                              copper_t_m=t, copper_t_assumed=t_assumed, plane_distance_m=plane_distance))


def two_cylinder_peak_e(a: float, D: float, V: float) -> float:
    """Exact peak |E| on two parallel cylinders (radius a, centre distance D, voltage difference V)."""
    s = D / 2
    d = math.sqrt(s**2 - a**2)
    x = s - a
    return V / (2 * math.acosh(s / a)) * 2 * d / (d**2 - x**2)


# ---------------------------------------------------------------------------------------------
# inductance and magnetic field
# ---------------------------------------------------------------------------------------------
def _lp_wire(l: float, r: float) -> float:
    """Partial self-inductance of a straight round wire (surface current)."""
    return MU0 / (2 * math.pi) * (l * math.log((l + math.hypot(l, r)) / r) - math.hypot(l, r) + r)


def _m_par(l: float, d: float) -> float:
    """Mutual partial inductance of two parallel filaments of length l facing each other at distance d."""
    return MU0 / (2 * math.pi) * (l * math.asinh(l / d) - math.hypot(l, d) + d)


def rect_loop_inductance_raw(a: float, b: float, r: float, dc: bool = False) -> float:
    """Rectangular loop (a x b) of round wire radius r: Ruehli/Grover partial inductances (+ mu0/8pi internal
    inductance per metre at DC)."""
    L = 2 * _lp_wire(a, r) + 2 * _lp_wire(b, r) - 2 * _m_par(a, b) - 2 * _m_par(b, a)
    if dc:
        L += MU0 / (8 * math.pi) * 2 * (a + b)
    return L


def rect_loop_inductance(a: float, b: float, r: float | None = None, *, w: float | None = None,
                         t: float | None = None, dc: bool = False) -> Value:
    """Loop inductance of an a x b rectangle of round wire (radius ``r``) or of a flat trace (``w`` x ``t``,
    mapped to the geometric-mean-distance radius 0.2235 (w + t)). Thin-wire error O(r/side), < 1 % for
    r/side < 0.03."""
    if r is None:
        if w is None or t is None:
            raise ValueError("give r, or w and t")
        r = 0.2235 * (w + t)
    val = validity({"r_over_side": (0.0, 0.03)}, {"r_over_side": r / min(a, b)},
                   "thin-wire partial inductance; no return plane (a plane below lowers L strongly: use PEEC)")
    return Value(rect_loop_inductance_raw(a, b, r, dc), "H",
                 _p("Ruehli/Grover partial inductance (closed form)", "Ruehli, IBM J. Res. Dev. 1972; Grover 1946",
                    val, equivalent_radius_m=r, dc_internal_inductance=dc))


def circular_loop_inductance(R: float, r: float, dc: bool = False) -> Value:
    """Ring of round wire: mu0 R (ln(8R/r) - 2) at HF, - 7/4 at DC (error O((r/R)^2))."""
    v = MU0 * R * (math.log(8 * R / r) - (1.75 if dc else 2.0))
    return Value(v, "H", _p("Maxwell/Rosa ring formula (closed form)", "Grover 1946",
                            validity({"r_over_R": (0.0, 0.1)}, {"r_over_R": r / R}, "error O((r/R)^2)")))


def loop_axis_h(R: float, z: float, current: float) -> float:
    """Exact |H| on the axis of a circular filament loop."""
    return current * R**2 / (2 * (R**2 + z**2) ** 1.5)


def biot_savart_polyline(points: Sequence[Sequence[float]], current: float, obs: Iterable,
                         closed: bool = True) -> np.ndarray:
    """Exact Biot-Savart H (A/m) of straight filament segments through ``points`` (N x 3) carrying ``current``,
    at observation points ``obs`` (M x 3 or 3,). Returns an (M, 3) array (or (3,) for one point).
    Points on a filament (zero distance) get H = 0 for that segment."""
    P = np.asarray(points, float)
    O = np.atleast_2d(np.asarray(obs, float))
    H = np.zeros_like(O)
    n = len(P) if closed else len(P) - 1
    for i in range(n):
        p1, p2 = P[i], P[(i + 1) % len(P)]
        r1, r2 = O - p1, O - p2
        n1, n2 = np.linalg.norm(r1, axis=1), np.linalg.norm(r2, axis=1)
        cr = np.cross(r1, r2)
        den = n1 * n2 * (n1 * n2 + np.einsum("ij,ij->i", r1, r2))
        ok = den > 1e-300
        H[ok] += current / (4 * math.pi) * cr[ok] * ((n1 + n2)[ok] / den[ok])[:, None]
    return H[0] if np.asarray(obs).ndim == 1 else H
