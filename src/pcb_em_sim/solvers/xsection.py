"""High-level tier-1 cross-section analyses for board trace classes and clearance gaps.

The analysis job calls these with the dimensions of a trace class or a flagged gap; each solves the 2D FEM of
:mod:`.fem2d` on ``len(scales)`` mesh levels and returns ``{quantity: {"value", "unit", "provenance"}}`` with
the Richardson estimate (3 levels) or the mesh-refinement indicator (2 levels) in ``provenance.convergence``
and the tier-0 closed form in ``provenance.cross_checks``.

Conventions (y up, metres): the reference plane (if any) is at y = 0, the substrate of thickness ``h`` and
relative permittivity ``er`` fills 0 < y < h, traces sit on the substrate at y = h. A conformal solder mask
(``mask=(thickness, er)``) covers the substrate surface and the traces. Clearance gaps use fully rounded copper
edges (``edge_radius`` = t/2 by default, report Tolerances clarification 1) with the laminate surface at half
the copper height (a well-posed junction; see benchmark V7b).
"""
from __future__ import annotations

import time
from typing import Sequence

from ..constants import RHO_CU
from ..provenance import fem_versions, provenance
from ..tier0 import closed_forms as T0
from . import fem2d as F
from .convergence import richardson

SOLVER = "pcb-em-sim fem2d (scikit-fem P2 Lagrange + gmsh)"
DEFAULT_SCALES = (2.0, 1.0)


def _val(v: float, unit: str, prov: dict) -> dict:
    return {"value": float(v), "unit": unit, "provenance": prov}


def _mask_regions(mask, x0: float, x1: float, y_surf: float, conductors: Sequence[F.Conductor]) -> list[F.Region]:
    if not mask:
        return []
    tm, erm = mask
    regs = [F.Region("mask", "rect", (x0, y_surf, x1, y_surf + tm), erm)]
    for k, c in enumerate(conductors):
        x, y, w, t = c.x, c.y, c.w, c.t
        regs.append(F.Region(f"mask{k}", "rect", (x - tm, y, x + w + tm, y + t + tm), erm))
    return regs


def _solve_levels(fn, scales):
    res, t0 = [], time.perf_counter()
    for s in scales:
        res.append(fn(s))
    return res, time.perf_counter() - t0


def _prov(method: str, fin: dict, conv: dict, bc: str, rt: float, entities, **extra) -> dict:
    return provenance(1, method, solver=SOLVER, solver_version=fem_versions(), mesh=fin["mesh"], dofs=fin["dofs"],
                      frequency_hz=extra.pop("frequency_hz", 0.0), boundary_conditions=bc, convergence=conv,
                      entities=entities or [], runtime_s=rt, **extra)


# ---------------------------------------------------------------------------------------------
# impedance
# ---------------------------------------------------------------------------------------------
def microstrip(w: float, h: float, t: float, er: float, *, mask: tuple[float, float] | None = None,
               box: float = 0.2, scales: Sequence[float] = DEFAULT_SCALES, entities: list | None = None) -> dict:
    """Z0 and eps_eff of a microstrip (optionally under a conformal solder mask). Returns {"Z0", "eeff"}."""
    W = box
    cond = F.Conductor("strip", "rect" if t > 0 else "strip", -w / 2, h, w, t)
    regs = [F.Region("substrate", "rect", (-W, 0, W, h), er)] + _mask_regions(mask, -W, W, h, [cond])
    xs = F.CrossSection(("box", -W, 0.0, W, W), [cond], regs)
    base = F.with_corner_balls(F.MeshSpec(w / 150, W / 20, w / 20, W / 2), xs)
    res, rt = _solve_levels(lambda s: F.capacitance_matrix(xs, base.scaled(s)), scales)
    lps = [F.line_parameters(r["C"], r["C0"]) for r in res]
    hj = T0.hammerstad_jensen(w, h, t, er)
    out = {}
    for q, unit in (("Z0", "ohm"), ("eeff", "1")):
        vals = [lp[q] for lp in lps]
        conv = richardson(vals, scales, [r["dofs"] for r in res])
        out[q] = _val(vals[-1], unit, _prov(
            "2D cross-section electrostatics (microstrip" + (", solder mask" if mask else "") + ")", res[-1], conv,
            "strip 1 V; reference plane and open box (200 mm) 0 V", rt, entities,
            cross_checks=[{"method": "Hammerstad-Jensen (tier 0, no mask)", "value": hj[q].value}],
            geometry={"w_m": w, "h_m": h, "t_m": t, "er": er, "mask": list(mask) if mask else None}))
    return out


def stripline(w: float, b: float, t: float, er: float, *, offset: float | None = None,
              scales: Sequence[float] = DEFAULT_SCALES, entities: list | None = None) -> dict:
    """Z0 of a (possibly offset) stripline between planes at y = 0 and y = b; the trace's lower face is at
    ``offset`` (default centred). Returns {"Z0"}."""
    y0 = (b - t) / 2 if offset is None else offset
    W = max(15 * b, 10 * w)
    cond = F.Conductor("strip", "rect" if t > 0 else "strip", -w / 2, y0, w, t)
    xs = F.CrossSection(("box", -W, 0.0, W, b), [cond], [F.Region("dielectric", "rect", (-W, 0, W, b), er)])
    base = F.with_corner_balls(F.MeshSpec(w / 200, b / 8, w / 20, 2 * w), xs)
    res, rt = _solve_levels(lambda s: F.capacitance_matrix(xs, base.scaled(s)), scales)
    vals = [F.line_parameters(r["C"], r["C0"])["Z0"] for r in res]
    conv = richardson(vals, scales, [r["dofs"] for r in res])
    cc = [{"method": "Cohn 1954 (t = 0, centred)", "value": T0.cohn_stripline_raw(w, b, er)}]
    return {"Z0": _val(vals[-1], "ohm", _prov("2D cross-section electrostatics (stripline)", res[-1], conv,
                                              "strip 1 V; both planes and side walls 0 V", rt, entities,
                                              cross_checks=cc, geometry={"w_m": w, "b_m": b, "t_m": t, "er": er,
                                                                         "offset_m": y0}))}


def coupled_microstrip(w: float, s: float, h: float, t: float, er: float, *, mask: tuple[float, float] | None = None,
                       box: float = 0.2, scales: Sequence[float] = DEFAULT_SCALES, entities: list | None = None) -> dict:
    """Symmetric coupled microstrips: Z0_even, Z0_odd, C11, C12, L11, L12, NEXT, FEXT (per-metre matrices)."""
    W = box
    kind = "rect" if t > 0 else "strip"
    c1 = F.Conductor("line1", kind, -s / 2 - w, h, w, t)
    c2 = F.Conductor("line2", kind, s / 2, h, w, t)
    regs = [F.Region("substrate", "rect", (-W, 0, W, h), er)] + _mask_regions(mask, -W, W, h, [c1, c2])
    xs = F.CrossSection(("box", -W, 0.0, W, W), [c1, c2], regs)
    base = F.with_corner_balls(F.MeshSpec(min(s, w) / 20, W / 20, min(s, w) / 4, W / 2), xs)
    res, rt = _solve_levels(lambda sc: F.capacitance_matrix(xs, base.scaled(sc)), scales)
    lps = [F.line_parameters(r["C"], r["C0"]) for r in res]
    try:
        kj = T0.kirschning_jansen_coupled_raw(w, s, h, er)
    except (ValueError, ZeroDivisionError):
        kj = {}
    units = {"Z0_even": "ohm", "Z0_odd": "ohm", "C11": "F/m", "C12": "F/m", "L11": "H/m", "L12": "H/m",
             "NEXT": "1", "FEXT": "1"}
    out = {}
    for q, u in units.items():
        vals = [float(lp[q]) for lp in lps]
        conv = richardson(vals, scales, [r["dofs"] for r in res])
        cc = [{"method": "Kirschning-Jansen (tier 0)", "value": kj[q]}] if q in kj else []
        out[q] = _val(vals[-1], u, _prov("2D multi-conductor electrostatics, Maxwell C and L = mu0 eps0 inv(C0)",
                                         res[-1], conv, "one line 1 V, other 0 V per excitation; plane and box 0 V",
                                         rt, entities, cross_checks=cc,
                                         geometry={"w_m": w, "s_m": s, "h_m": h, "t_m": t, "er": er}))
    return out


# ---------------------------------------------------------------------------------------------
# clearance
# ---------------------------------------------------------------------------------------------
def clearance_gap(voltage: float, gap: float, *, t: float = 35e-6, w1: float = 1e-3, w2: float | None = None,
                  h: float | None = 1.6e-3, er: float = 4.4, edge_radius: float | None = None,
                  mask: tuple[float, float] | None = None, plane_depth: float | None = None,
                  scales: Sequence[float] = (1.0, 0.5), entities: list | None = None, field: bool = False) -> dict:
    """Peak |E| in a clearance gap between two coplanar copper features at +-V/2 (full domain).

    ``field``: also return ``"field"`` = |E| and potential of the finest level sampled on a regular grid around
    the gap (see :func:`sample_xs_field`), with the conductor and dielectric geometry, for field maps.

    ``w1``/``w2``: widths of the two features (pads/traces are long compared to the gap, so 2D applies);
    ``h``: laminate thickness below (None: no laminate); ``plane_depth``: grounded plane this far below the
    copper (None: none); ``edge_radius``: copper edge rounding (default t/2). Returns {"E_peak"} with
    ``provenance.location_local_m`` (x across the gap from its centre, y up from the copper bottom),
    ``h_peak_m`` and the tier-0 V/gap screen in ``cross_checks``."""
    w2 = w1 if w2 is None else w2
    r = t / 2 if edge_radius is None else edge_radius
    Rb = max(60e-3, 20 * (w1 + w2 + gap))
    conds = [F.Conductor("pos", "rect", gap / 2, 0.0, w1, t, r=r), F.Conductor("neg", "rect", -gap / 2 - w2, 0.0, w2, t, r=r)]
    regs = []
    if h:
        regs.append(F.Region("laminate", "rect", (-Rb, -h, Rb, t / 2 if r >= t / 2 * 0.999 else 0.0), er))
    if mask:
        tm, erm = mask
        ys = t / 2 if (h and r >= t / 2 * 0.999) else 0.0
        regs.append(F.Region("mask", "rect", (-Rb, ys, Rb, ys + tm), erm))
        for k, c in enumerate(conds):
            regs.append(F.Region(f"mask{k}", "rect", (c.x - tm, ys, c.x + c.w + tm, c.t + tm), erm))
    # a grounded plane below is the bottom side of an open box (0 V like the rest of the box)
    outer = ("box", -Rb, -plane_depth, Rb, Rb) if plane_depth else ("disk", Rb)
    xs = F.CrossSection(outer, conds, regs)
    rr = max(r, t / 8)
    # size grading at most ~1 (size <= distance): wider layouts mean a larger box and a longer grading distance
    base = F.MeshSpec(rr / 4, Rb / 15, rr, max(3e-3, Rb / 15),
                      balls=[(x, t / 2, 1.3 * rr, rr / 30) for x in (gap / 2 + rr, -gap / 2 - rr)]
                      # outer edges too: with a plane below (or a mask) the peak can move there
                      + [(x, t / 2, 1.3 * rr, rr / 15) for x in (gap / 2 + w1 - rr, -gap / 2 - w2 + rr)])
    volts = {"pos": voltage / 2, "neg": -voltage / 2}
    res, rt = _solve_levels(lambda s: F.peak_surface_field(xs, base.scaled(s), volts), scales)
    vals = [x["E_peak"] for x in res]
    conv = richardson(vals, scales, [x["dofs"] for x in res])
    fin = res[-1]
    scr = T0.clearance_screen(voltage, gap, copper_t=t, plane_distance=plane_depth)
    prov = _prov("2D electrostatics, peak |E| by consistent flux recovery on rounded copper edges", fin, conv,
                 "copper at +-V/2; grounded plane below (if any) and open circle 0 V", rt, entities,
                 cross_checks=[{"method": "naive V/gap (tier 0, screen only)", "value": scr.value},
                               {"method": "tier-0 conservative flag bound (rounded-edge cylinder model x 1.25)",
                                "value": scr.provenance["E_bound_v_per_m"]}],
                 h_peak_m=fin["h_cell"], location_local_m=fin["location"], peak_conductor=fin["conductor"],
                 geometry={"V": voltage, "gap_m": gap, "t_m": t, "w1_m": w1, "w2_m": w2, "h_m": h, "er": er,
                           "edge_radius_m": r, "mask": list(mask) if mask else None, "plane_depth_m": plane_depth})
    out = {"E_peak": _val(vals[-1], "V/m", prov)}
    if field:
        xh = gap / 2 + min(max(gap, 0.25e-3), max(w1, w2))
        y0 = -min(h, 0.8 * xh) if h else -0.8 * xh
        win = (-xh, y0, xh, t + 0.8 * xh)
        f = sample_xs_field(fin, win)
        f["conductors"] = [{"name": c.name, "x_m": c.x, "y_m": c.y, "w_m": c.w, "t_m": c.t, "r_m": r,
                            "voltage_v": volts[c.name]} for c in conds]
        f["regions"] = [{"name": g.name, "rect_m": list(g.params), "er": g.er} for g in regs]
        f["plane_y_m"] = -plane_depth if plane_depth else None
        f["peak_location_m"] = list(fin["location"])
        out["field"] = f
    return out


def sample_xs_field(fin: dict, window: tuple[float, float, float, float], nx: int = 161) -> dict:
    """|E| and potential of a :func:`fem2d.peak_surface_field` solution on a regular grid over ``window`` (x0, y0,
    x1, y1 in the cross-section frame, m; dx = dy). |E| is the element mean of the P2 gradient (the edge peak is
    the flux-recovered ``E_peak``, not this map's maximum); the potential is linear in the vertex values.
    Points outside the mesh (inside copper) are ``None``. Values are row-major, y outer from y0 up."""
    import matplotlib.tri as mtri
    import numpy as np
    m = fin["fm"].mesh
    basis = fin["fields"]["basis"]
    u = fin["fields"]["potential"]["solution"]
    g = basis.interpolate(u).grad                      # (2, n_elements, n_quadrature_points)
    E_el = np.sqrt((g.mean(axis=2) ** 2).sum(axis=0))
    tri = mtri.Triangulation(m.p[0], m.p[1], m.t[:3].T)
    x0, y0, x1, y1 = window
    d = (x1 - x0) / (nx - 1)
    ny = max(2, int(round((y1 - y0) / d)) + 1)
    X, Y = np.meshgrid(x0 + d * np.arange(nx), y0 + d * np.arange(ny))
    el = tri.get_trifinder()(X.ravel(), Y.ravel())
    E = np.where(el >= 0, E_el[np.maximum(el, 0)], np.nan)
    V = np.ma.filled(mtri.LinearTriInterpolator(tri, u[: m.p.shape[1]])(X.ravel(), Y.ravel()).astype(float),
                     np.nan)
    V = np.where(el >= 0, V, np.nan)

    def rows(a):
        return [[None if not np.isfinite(v) else float(f"{v:.5g}") for v in r] for r in a.reshape(ny, nx)]
    return {"x0": float(x0), "y0": float(y0), "dx": float(d), "dy": float(d), "nx": int(nx), "ny": int(ny),
            "E": rows(E), "V": rows(V), "E_max_grid": float(np.nanmax(E)) if np.isfinite(E).any() else None}


# ---------------------------------------------------------------------------------------------
# AC resistance
# ---------------------------------------------------------------------------------------------
def trace_ac_resistance(w: float, t: float, f: float, *, h: float | None = None, plane_width: float | None = None,
                        plane_t: float = 35e-6, rho: float = RHO_CU, er: float = 4.4,
                        scales: Sequence[float] = (2.0, 1.0), entities: list | None = None) -> dict:
    """Rac/Rdc of a trace class at frequency ``f``: over a return plane ``h`` below (go-return, proximity
    effect) or isolated (``h`` None, coaxial return far away). Returns {"Rac_Rdc", "R_ac" (ohm/m)} for the trace
    and the loop values in provenance."""
    dl = T0.skin_depth(f, rho)
    sig = 1 / rho
    conds = [F.Conductor("trace", "rect", -w / 2, h or 0.0, w, t, sigma=sig)]
    regs, cur = [], {"trace": 1.0}
    if h:
        Wp = plane_width or max(20 * w, 10e-3)
        Rb = 2 * Wp
        conds.append(F.Conductor("plane", "rect", -Wp / 2, -plane_t, Wp, plane_t, sigma=sig))
        regs.append(F.Region("dielectric", "rect", (-Wp / 2, 0.0, Wp / 2, h), er))
        cur["plane"] = -1.0
        base = F.MeshSpec(dl / 4, Rb / 15, dl, max(4e-3, 4 * w), lc_inside=min(plane_t, t) / 2.5)
    else:
        Rb = max(20 * w, 10e-3)
        base = F.MeshSpec(dl / 4, Rb / 15, dl, max(2e-3, 2 * w), lc_inside=t / 2.5)
    xs = F.CrossSection(("disk", Rb), conds, regs)
    res, rt = _solve_levels(lambda s: F.ac_resistance(xs, base.scaled(s), f, cur), scales)
    vals = [x["per_conductor"]["trace"]["Rac_Rdc"] for x in res]
    conv = richardson(vals, scales, [x["dofs"] for x in res])
    fin = res[-1]
    prov = _prov("2D eddy-current A_z (frequency domain), imposed currents" + (", return plane" if h else ""),
                 fin, conv, "A_z = 0 on the outer circle; +1 A trace" + (", -1 A plane" if h else ""), rt, entities,
                 frequency_hz=f, skin_depth_m=dl,
                 cross_checks=[T0.trace_rac_cross_check(w, t, f, rho, return_plane=bool(h))],
                 loop={"R_ac_ohm_per_m": fin["R_loop"], "R_dc_ohm_per_m": fin["Rdc_loop"],
                       "Rac_Rdc": fin["Rac_Rdc_loop"], "L_H_per_m": fin["L_loop_per_m"]},
                 geometry={"w_m": w, "t_m": t, "h_m": h, "f_hz": f, "plane_width_m": plane_width})
    return {"Rac_Rdc": _val(vals[-1], "1", prov),
            "R_ac": _val(fin["per_conductor"]["trace"]["R_ac"], "ohm/m", prov)}


__all__ = ["microstrip", "stripline", "coupled_microstrip", "clearance_gap", "trace_ac_resistance"]
