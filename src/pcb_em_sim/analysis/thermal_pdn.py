"""Nice-to-have analyses of ``analyse`` (J10): Joule-heating thermal map and PDN impedance |Z(f)|.

``thermal``: the Joule heat of every sheet-DC solution of the ``dc`` step (element power ``t / rho |grad V|^2``
plus the barrels' ``I^2 R``, binned onto the run's map grid by :func:`deposit_joule`) heats a 2.5D
heat-spreading model of the whole board (:mod:`pcb_em_sim.solvers.thermal`): per copper layer the in-plane
conductance from its copper fill fraction and laminate share, FR-4 through-plane and barrel conductances between
the layers, convection and radiation on both faces, the copper TCR coupled. Results ``T_rise`` (K) per layer, maps
``T_<layer>``, IR drop at the operating temperature, hot-spot findings with re-simulated changes.

``pdn``: for every power rail that forms a plane pair with an adjacent ground plane, the cavity FEM
(:mod:`pcb_em_sim.solvers.pdn`) with the rail's decoupling capacitors (value from the footprint value field,
ESR / ESL by package, mounting inductance of the via pair from a closed form), the VRM as R-L, and the port at the
load IC's supply pin: |Z(f)| over 10 kHz - 1 GHz, the target impedance from rail voltage, ripple and transient
current, plane resonances (FEM eigenmodes and the analytic rectangular approximation), findings for resonances
above target with a re-simulated "add / move capacitor" change.
"""
from __future__ import annotations

import math
import re
import time
from typing import Any

import numpy as np

from .. import __version__
from ..provenance import provenance
from .results import loc, slug, write_map

# =============================================================================================
# Joule heat from the DC solutions
# =============================================================================================


def deposit_joule(ctx, model, res, net: str) -> dict:
    """Bin the Joule heat of one sheet-DC solution onto the map grid: ``ctx.heat[net][layer]`` (W per cell,
    ny x nx). Element power = integral of ``t / rho |grad V|^2``; barrel power = ``I^2 / G`` per segment, split
    over the barrel's layers. Returns ``{"P_sheets_w", "P_barrels_w", "P_terminals_w"}`` (the last = sum of
    terminal I x V, the exact dissipated power, for the balance check)."""
    from skfem import Functional
    from skfem.helpers import dot, grad
    g = ctx.grid
    heat = ctx.heat.setdefault(net, {})
    p_sheets = 0.0
    for i, lm in enumerate(res.meshes):
        L = lm.layer
        cond = L.thickness / L.rho
        u = lm.basis.interpolate(res.potential[i])
        pe = Functional(lambda w: cond * dot(grad(w.uh), grad(w.uh))).elemental(lm.basis, uh=u)
        m = lm.fm.mesh
        cen = m.p[:, m.t].mean(axis=1)
        _bin(ctx, heat, L.name, cen[0], cen[1], pe)
        p_sheets += float(pe.sum())
    p_bar = 0.0
    zs = {L.name: L.z for L in model.layers}
    for v in model.vias:
        cur = res.via_current.get(v.name) or []
        if not cur:
            continue
        r = v.drill / 2
        area = math.pi * (r ** 2 - max(r - v.plating, 0.0) ** 2)
        conn = sorted([n for n in v.layers if n in zs], key=lambda n: zs[n])
        segs = list(zip(conn[:-1], conn[1:]))
        for (a, b), i_seg in zip(segs, cur):
            dz = abs(zs[b] - zs[a])
            if dz <= 0:
                continue
            p = i_seg ** 2 * v.rho * dz / area
            p_bar += p
            for n in (a, b):
                _bin(ctx, heat, n, np.array([v.x]), np.array([v.y]), np.array([p / 2]))
    p_term = sum(res.terminal_current[t.name] * res.terminal_voltage[t.name] for t in model.terminals)
    return {"P_sheets_w": p_sheets, "P_barrels_w": p_bar, "P_terminals_w": p_term}


def _bin(ctx, heat: dict, layer: str, x: np.ndarray, y: np.ndarray, p: np.ndarray) -> None:
    g = ctx.grid
    arr = heat.setdefault(layer, np.zeros((g.ny, g.nx)))
    i = np.clip(np.rint((x - g.x0) / g.step).astype(int), 0, g.nx - 1)
    j = np.clip(np.rint((y - g.y0) / g.step).astype(int), 0, g.ny - 1)
    np.add.at(arr, (j, i), p)


# =============================================================================================
# thermal
# =============================================================================================
THERMAL_PROFILE = {"smoke": {"h": 1.5e-3, "fill_sub": 2}, "full": {"h": 0.75e-3, "fill_sub": 3}}


def _stack(board) -> tuple[list[str], dict, list[float]]:
    """Copper layers top -> bottom, {layer: (z_mid, t)}, dielectric thickness between consecutive layers."""
    from ..solvers.sheet_dc import _copper_z
    names = list(board.copper_layer_names)
    zt = _copper_z(board)
    zs = [zt.get(n, (k * 0.5e-3, 35e-6)) for k, n in enumerate(names)]
    d = []
    for (z0, t0), (z1, t1) in zip(zs[:-1], zs[1:]):
        d.append(max(abs(z1 - z0) - (t0 + t1) / 2, 1e-5))
    return names, {n: v for n, v in zip(names, zs)}, d


def _dielectric_between(board, a: str, b: str) -> tuple[float, float, float]:
    """(thickness, er, tan d) of the dielectric stack between copper layers ``a`` and ``b`` (series er)."""
    inside, th, inv_er, tand_w = False, 0.0, 0.0, 0.0
    names = {a, b}
    for s in board.stackup:
        nm = s.name
        try:
            nm = board.layer(s.name).name if s.type == "copper" else s.name
        except KeyError:
            pass
        if s.type == "copper" and nm in names:
            if inside:
                break
            inside = True
            continue
        if inside and s.type != "copper":
            t = s.thickness_m or 0.0
            er = s.er or 4.4
            th += t
            inv_er += t / er
            tand_w += t * (s.loss_tangent if s.loss_tangent is not None else 0.02)
    if th <= 0:
        return 0.0, 4.4, 0.02
    return th, th / inv_er, tand_w / th


def _fill_fraction(geom, grid, sub: int) -> np.ndarray:
    """Copper fill fraction per map cell (ny x nx) by sub x sub point sampling."""
    import shapely
    shapely.prepare(geom)
    s = grid.step
    offs = (np.arange(sub) + 0.5) / sub - 0.5
    acc = np.zeros(grid.nx * grid.ny)
    for ox in offs:
        for oy in offs:
            acc += shapely.contains_xy(geom, grid.pts[:, 0] + ox * s, grid.pts[:, 1] + oy * s)
    return (acc / sub ** 2).reshape(grid.ny, grid.nx)


def _component_heat(ctx, board, names) -> tuple[dict, list[dict]]:
    """``overrides: component_power_w: {REF: W}`` -> fixed heat (W per cell) on the footprint side's outer
    layer, spread uniformly over the footprint's pads."""
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    spec = (ctx.overrides or {}).get("component_power_w") or {}
    out, rows = {}, []
    g = ctx.grid
    for ref, w in spec.items():
        fp = board.footprint(str(ref))
        if fp is None:
            ctx.run.log(f"thermal: component_power_w: no footprint {ref} on the board (ignored)")
            continue
        lay = names[-1] if fp.side == "bottom" else names[0]
        shapes = [Polygon(p.outline) for p in fp.pads if len(p.outline) >= 3]
        geom = unary_union(shapes) if shapes else None
        if geom is None or geom.is_empty:
            continue
        frac = _fill_fraction(geom, g, 3)
        tot = frac.sum()
        if tot <= 0:
            continue
        arr = out.setdefault(lay, np.zeros((g.ny, g.nx)))
        arr += float(w) * frac / tot
        rows.append({"ref": str(ref), "power_w": float(w), "layer": lay, "source": "user (overrides "
                     "component_power_w)"})
    return out, rows


def _hot_net(board, layer: str, x: float, y: float) -> str | None:
    from shapely.geometry import Point
    pt = Point(x, y)
    best, dist = None, 1e9
    for n, g in board.net_geometry(layer).items():
        if not n:
            continue
        d = g.distance(pt)
        if d < dist:
            best, dist = n, d
    return best if dist < 1e-3 else None


def build_thermal_model(ctx, *, copper_scale: float = 1.0, extra_links=(), h=None):
    """The board's 2.5D thermal model from ``ctx.heat`` (Joule heat of the DC step) and the defaults; returns
    ``(model, info)``. ``copper_scale`` multiplies every copper thickness (heat / scale, conductance x scale:
    the exact DC scaling of a uniformly thicker copper)."""
    from ..solvers import thermal as TH
    board, de, g = ctx.board, ctx.defaults, ctx.grid
    names, zt, d = _stack(board)
    P = THERMAL_PROFILE[ctx.profile]
    cell = g.step ** 2
    outline = board.outline_polygon()
    layers = []
    fixed, comp_rows = _component_heat(ctx, board, names)
    info = {"layers": [], "component_heat": comp_rows}
    for k, n in enumerate(names):
        t = zt[n][1] or 35e-6
        share = (d[k - 1] / 2 if k > 0 else 0.0) + (d[k] / 2 if k < len(d) else 0.0)
        if "fill" not in ctx.thermal_cache.setdefault(n, {}):
            ctx.thermal_cache[n]["fill"] = _fill_fraction(board.layer_geometry(n), g, P["fill_sub"])
        fill = ctx.thermal_cache[n]["fill"]
        kt = TH.K_CU * t * copper_scale * fill + float(de["thermal_k_fr4_xy"]) * share
        q = sum((ctx.heat[net].get(n, 0.0) for net in ctx.heat), np.zeros((g.ny, g.nx))) / cell / copper_scale
        qf = fixed.get(n)
        layers.append(TH.ThermalLayer(n, TH.grid_field(g.x0, g.y0, g.step, kt, fill=float(kt.min())),
                                      source=TH.grid_field(g.x0, g.y0, g.step, q),
                                      source_fixed=None if qf is None else TH.grid_field(g.x0, g.y0, g.step, qf / cell),
                                      z=zt[n][0]))
        info["layers"].append({"layer": n, "copper_t_m": t * copper_scale, "laminate_share_m": share,
                               "fill_mean": float(fill.mean()), "P_joule_w": float(q.sum() * cell),
                               "P_fixed_w": float(qf.sum()) if qf is not None else 0.0})
    couplings = [float(de["thermal_k_fr4_z"]) / dk for dk in d]
    links = list(_barrel_links(board, names, zt, de)) + list(extra_links)
    m = TH.ThermalModel(outline, layers, couplings, links, h_top=float(de["thermal_h_top_w_m2k"]),
                        h_bottom=float(de["thermal_h_bottom_w_m2k"]), emissivity_top=float(de["thermal_emissivity"]),
                        emissivity_bottom=float(de["thermal_emissivity"]),
                        t_ambient=273.15 + float(de["thermal_ambient_c"]), tcr=bool(de.get("thermal_copper_tcr", True)),
                        h=h or P["h"], description=f"{board.name}: {len(names)} sheets")
    info["n_links"] = len(links)
    info["couplings_w_m2k"] = couplings
    info["dielectric_m"] = d
    return m, info


def _barrel_links(board, names, zt, de):
    from ..solvers import thermal as TH
    from ..solvers.sheet_dc import DEFAULT_PLATING_M, _board_layer_names
    idx = {n: k for k, n in enumerate(names)}
    tp = DEFAULT_PLATING_M

    def links(x, y, drill, lays, name):
        ls = sorted({n for n in _board_layer_names(board, lays) if n in idx}, key=lambda n: idx[n])
        if len(ls) < 2 or not drill:
            return
        r = drill / 2
        area = math.pi * (r ** 2 - max(r - tp, 0.0) ** 2)
        for a, b in zip(ls[:-1], ls[1:]):
            dz = abs(zt[b][0] - zt[a][0])
            if dz > 0:
                yield TH.ThermalLink(x, y, a, b, TH.K_CU * area / dz, name)

    for i, v in enumerate(board.vias):
        yield from links(v.at[0], v.at[1], v.drill, v.layers, f"via{i}")
    for p in board.pads:
        if p.kind == "thru_hole" and p.drill and p.drill[0] > 0:
            yield from links(p.at[0] + p.drill_offset[0], p.at[1] + p.drill_offset[1], min(p.drill), p.layers,
                             f"{p.footprint}.{p.number}")


def step_thermal(ctx) -> None:
    """Joule-heating thermal map of the DC solutions (needs the ``dc`` step's ``ctx.heat``)."""
    from ..solvers import thermal as TH
    board, de, g = ctx.board, ctx.defaults, ctx.grid
    if not ctx.heat and not (ctx.overrides or {}).get("component_power_w"):
        ctx.run.log("thermal: no Joule heat (the dc step solved no net) and no component_power_w: nothing to heat")
        return
    t0 = time.perf_counter()
    model, info = build_thermal_model(ctx)
    res = TH.solve_thermal(model)
    rt = time.perf_counter() - t0
    names = [L.name for L in model.layers]
    p_dc = sum(v["P_terminals_w"] for v in ctx.heat_power.values())
    nets = sorted(ctx.heat)
    ents = [{"net": n, "P_joule_w": ctx.heat_power.get(n, {}).get("P_terminals_w")} for n in nets] + \
           [{"ref": r["ref"], "power_w": r["power_w"]} for r in info["component_heat"]]
    prov = res.provenance(entities=ents, runtime_s=rt, heat_sources=(
        f"Joule heat of the {len(nets)} DC-solved nets ({', '.join(nets)}): {p_dc:.3g} W from the sheet-DC FEM "
        f"(binned on the {g.step * 1e3:g} mm map grid)") + (
        f"; component dissipation {sum(r['power_w'] for r in info['component_heat']):.3g} W (user)"
        if info["component_heat"] else ""),
        material=f"k_cu {TH.K_CU:g}, FR-4 k_xy {de['thermal_k_fr4_xy']:g} / k_z {de['thermal_k_fr4_z']:g} W/mK",
        barrels=info["n_links"])
    for a in _thermal_assumptions(ctx, nets):
        if not any(x["field"] == a["field"] for x in ctx.assumptions):
            ctx.assumptions.append(a)
    # ---- maps + per-layer results ------------------------------------------------------------------
    import shapely
    inside = shapely.contains_xy(board.outline_polygon(), g.pts[:, 0], g.pts[:, 1])
    rows = []
    rid_by_layer = {}
    for k, n in enumerate(names):
        vals = np.full(g.nx * g.ny, np.nan)
        vals[inside] = res.sample(n, g.pts[inside])
        tmax, (x, y) = res.layer_max(n)
        hot = _hot_net(board, n, x, y)
        rid = ctx.results.add(f"T_rise:{n}", "T_rise", tmax, "K", dict(prov, layer=n), nets=[hot] if hot else [],
                              location=loc(x, y, n, [x - 3e-3, y - 3e-3, x + 3e-3, y + 3e-3]),
                              t_ambient_c=de["thermal_ambient_c"], T_abs_c=de["thermal_ambient_c"] + tmax)
        rid_by_layer[n] = rid
        mid = f"T_{slug(n)}"
        desc = (f"temperature rise above {de['thermal_ambient_c']:g} C ambient from the Joule heat of the DC "
                f"solutions ({p_dc:.2g} W)")
        mm = write_map(ctx.run.path / "maps" / f"{mid}.json", mid=mid, quantity="T", unit="K", layer=n, x0=g.x0,
                       y0=g.y0, dx=g.step, dy=g.step, nx=g.nx, ny=g.ny, values=vals, description=desc,
                       extra={"nets": nets, "t_ambient_c": de["thermal_ambient_c"]})
        ctx.field_maps.append({"id": mid, "layer": n, "quantity": "T", "unit": "K", "file": f"maps/{mid}.json",
                               "min": mm["min"], "max": mm["max"], "height_m": None, "description": desc,
                               "nets": nets, "provenance": dict(
                                   {k_: prov[k_] for k_ in ("tier", "method", "solver", "solver_version", "mesh",
                                                            "dofs", "boundary_conditions")},
                                   result_ids=[rid])})
        li = info["layers"][k]
        rows.append({"layer": n, "T_rise_max_k": tmax, "T_max_c": de["thermal_ambient_c"] + tmax,
                     "location_m": [x, y], "net": hot, "P_joule_w": li["P_joule_w"], "P_fixed_w": li["P_fixed_w"],
                     "copper_fill_mean": li["fill_mean"], "copper_t_m": li["copper_t_m"], "result_id": rid})
    ctx.tables["thermal"] = rows
    P_out = sum(res.heat_out_w.values())
    ctx.run.log(f"thermal: {len(names)} sheets, {res.dofs} dofs, {res.iterations} Picard iterations, heat in "
                f"{res.heat_in_w:.3g} W / out {P_out:.3g} W, max rise "
                f"{max(r['T_rise_max_k'] for r in rows):.1f} K [{rt:.1f} s]")
    # ---- IR drop at the operating temperature (first-order: Joule-weighted rho(T) / rho20) -------------
    _ir_drop_hot(ctx, res, names)
    # ---- hot-spot finding ---------------------------------------------------------------------------
    th = ctx.th("thermal_rise_max")
    top = max(rows, key=lambda r: r["T_rise_max_k"])
    cands = [top] + [r for r in rows if r is not top and r["T_rise_max_k"] >= 0.8 * th["value"]
                     and math.dist(r["location_m"], top["location_m"]) > 10e-3]
    for r in cands:
        ratio = r["T_rise_max_k"] / th["value"]
        x, y = r["location_m"]
        net = r["net"]
        title = (f"Hot spot +{r['T_rise_max_k']:.1f} K ({r['T_max_c']:.0f} C at {de['thermal_ambient_c']:g} C "
                 f"ambient) on {r['layer']}" + (f", net {net}" if net else "") + f" at ({x * 1e3:.2f}, "
                 f"{y * 1e3:.2f}) mm")
        cand = {"physics": "thermal", "nets": [net] if net else [], "result_id": r["result_id"],
                "value": r["T_rise_max_k"], "unit": "K", "ratio": ratio, "threshold": th, "title": title,
                "location": loc(x, y, r["layer"], [x - 4e-3, y - 4e-3, x + 4e-3, y + 4e-3])}
        if ratio >= 0.8 and r is top:
            try:
                cand["suggestion"] = _thermal_suggestion(ctx, res, r, prov)
            except Exception as e:  # noqa: BLE001
                ctx.run.log(f"thermal: re-simulation of the hot-spot change failed: {type(e).__name__}: {e}")
        ctx.candidates.append(cand)


def _thermal_assumptions(ctx, nets) -> list[dict]:
    de = ctx.defaults
    return [
        {"field": "thermal_h_top_w_m2k", "value": de["thermal_h_top_w_m2k"], "unit": "W/m^2K", "category": "solver",
         "reason": "natural convection of a horizontal board in still air, upper face (5-15 typical); no fan"},
        {"field": "thermal_h_bottom_w_m2k", "value": de["thermal_h_bottom_w_m2k"], "unit": "W/m^2K",
         "category": "solver", "reason": "natural convection, lower face of a horizontal board (about half the upper)"},
        {"field": "thermal_emissivity", "value": de["thermal_emissivity"], "unit": "1", "category": "solver",
         "reason": "solder-mask emissivity 0.9 on both faces (bare copper would be ~0.05)"},
        {"field": "thermal_ambient_c", "value": de["thermal_ambient_c"], "unit": "C", "category": "solver",
         "reason": "ambient air temperature (rises are relative to it; the enclosure is not modelled)"},
        {"field": "thermal_k_fr4", "value": [de["thermal_k_fr4_xy"], de["thermal_k_fr4_z"]], "unit": "W/mK",
         "category": "solver", "reason": "FR-4 anisotropic conductivity in-plane / through-plane (laminate "
                                         "datasheets 0.6-1.0 / 0.25-0.35)"},
        {"field": "thermal_heat_sources", "value": nets, "unit": "", "category": "solver",
         "reason": "only the copper Joule heat of the DC-solved nets is a source; MOSFET, inductor, shunt and IC "
                   "dissipation is not (give it with overrides component_power_w: {REF: W}); real hot spots at the "
                   "parts are hotter"},
    ]


def _ir_drop_hot(ctx, res, names) -> None:
    """IR drop at the operating temperature for each DC path: R(T)/R20 = sum(P_e (1 + alpha (T_e - 20 C))) /
    sum(P_e) over the net's Joule heat (first-order perturbation of the resistance, exact for small changes)."""
    from ..solvers import thermal as TH
    g = ctx.grid
    ta = ctx.defaults["thermal_ambient_c"]
    temps = {}
    for n in names:
        th = res.sample(n, g.pts).reshape(g.ny, g.nx)
        temps[n] = np.nan_to_num(th, nan=0.0)
    for row in ctx.tables.get("ir_drop", []):
        net = row["net"]
        hm = ctx.heat.get(net)
        if not hm:
            continue
        num = den = 0.0
        for n, arr in hm.items():
            if n not in temps:
                continue
            s = 1 + TH.ALPHA_CU * (ta + temps[n] - 20.0)
            num += float((arr * s).sum())
            den += float(arr.sum())
        if den <= 0:
            continue
        k = num / den
        base = ctx.results.get(row["result_id"])
        rid = ctx.results.add(f"ir_drop:{net}:hot", "ir_drop", row["ir_drop_v"] * k, "V", dict(
            base["provenance"], method=base["provenance"]["method"] + "; at the operating temperature: R(T) / R20 = "
            "Joule-weighted mean of 1 + alpha (T - 20 C) over the thermal map (first-order perturbation)",
            alpha_per_k=TH.ALPHA_CU, r_ratio=k), nets=[net], location=base.get("location"),
            scenario="operating_temperature")
        row["ir_drop_hot_v"] = row["ir_drop_v"] * k
        row["R_ratio_hot"] = k
        row["result_id_hot"] = rid


def _thermal_suggestion(ctx, res0, r, prov0) -> dict:
    """Re-simulated changes for the hot spot: (a) 2 oz copper on all layers (exact DC scaling: heat / 2,
    conductance x 2), (b) a 3 x 3 array of 0.3 mm thermal vias of the hot net to its copper on the other layers at
    the spot. The better one is the suggestion; the other is listed as an alternative."""
    from shapely.geometry import Point

    from ..solvers import thermal as TH
    from ..solvers.sheet_dc import DEFAULT_PLATING_M
    board = ctx.board
    layer, net = r["layer"], r["net"]
    x0, y0 = r["location_m"]
    before = r["T_rise_max_k"]
    opts = []
    # (a) heavier copper
    m_a, _ = build_thermal_model(ctx, copper_scale=2.0)
    ra = TH.solve_thermal(m_a)
    ta = max(ra.layer_max(n)[0] for n in [L.name for L in m_a.layers])
    rid_a = ctx.results.add(f"T_rise:{layer}:after_2oz", "T_rise", ta, "K", ra.provenance(
        entities=prov0.get("entities"), change="copper 70 um on every layer (Joule heat / 2, conductance x 2)"),
        nets=[net] if net else [], location=loc(x0, y0, layer), scenario="after")
    opts.append({"action": "heavier_copper", "after": ta, "rid": rid_a,
                 "text": f"Order 2 oz (70 um) copper: re-simulated hot spot +{before:.1f} K -> +{ta:.1f} K "
                         f"(the same currents dissipate half the heat and spread it twice as well)"})
    # (b) thermal vias of the hot net
    names = [L.name for L in m_a.layers]
    zt = {L.name: L.z for L in m_a.layers}
    if net:
        others = [n for n in names if n != layer and board.net_geometry(n).get(net) is not None]
        pts = [(x0 + i * 1e-3, y0 + j * 1e-3) for i in (-1, 0, 1) for j in (-1, 0, 1)]
        g0 = board.net_geometry(layer).get(net)
        drill = 0.3e-3
        area = math.pi * ((drill / 2) ** 2 - (drill / 2 - DEFAULT_PLATING_M) ** 2)
        links, placed = [], []
        for (x, y) in pts:
            p = Point(x, y)
            if g0 is None or g0.distance(p) > 0.05e-3:
                continue
            tgt = [n for n in others if board.net_geometry(n)[net].distance(p) <= 0.05e-3]
            if not tgt:
                continue
            ls = sorted({layer, *tgt}, key=lambda n: zt[n])
            # the barrel runs through the stack between the outermost connected layers
            k0, k1 = names.index(ls[0]), names.index(ls[-1])
            for a, b in zip(names[k0:k1], names[k0 + 1:k1 + 1]):
                links.append(TH.ThermalLink(x, y, a, b, TH.K_CU * area / abs(zt[b] - zt[a]), "thermal via"))
            placed.append({"x": x, "y": y, "drill_m": drill, "layers": ls})
        if placed:
            m_b, _ = build_thermal_model(ctx, extra_links=links)
            rb = TH.solve_thermal(m_b)
            tb = max(rb.layer_max(n)[0] for n in names)
            rid_b = ctx.results.add(f"T_rise:{layer}:after_thermal_vias", "T_rise", tb, "K", rb.provenance(
                entities=prov0.get("entities"), change=f"{len(placed)} thermal vias 0.3 mm of {net}"),
                nets=[net], location=loc(x0, y0, layer), scenario="after")
            lays = sorted({n for p in placed for n in p["layers"]} - {layer})
            opts.append({"action": "add_thermal_vias", "after": tb, "rid": rid_b, "vias": placed,
                         "text": f"Add {len(placed)} thermal vias (0.3 mm drill, 1 mm pitch) of {net} at "
                                 f"({x0 * 1e3:.2f}, {y0 * 1e3:.2f}) mm to its copper on {', '.join(lays)}: "
                                 f"re-simulated hot spot +{before:.1f} K -> +{tb:.1f} K"})
    best = min(opts, key=lambda o: o["after"])
    rest = [o for o in opts if o is not best]
    text = best["text"] + "."
    if rest:
        text += " Alternative (re-simulated): " + "; ".join(o["text"] for o in rest) + "."
    text += (" Only the copper Joule heat is modelled; add the parts' losses (overrides component_power_w) for "
             "the real junction-side temperatures.")
    sug = {"text": text, "action": best["action"],
           "before": {"value": before, "unit": "K", "result_id": r["result_id"]},
           "after": {"value": best["after"], "unit": "K", "result_id": best["rid"]},
           "improvement_pct": 100.0 * (before - best["after"]) / before if before else None}
    if best.get("vias"):
        sug["modification"] = {"thermal_vias": best["vias"]}
    if rest:
        sug["alternatives"] = [{"action": o["action"], "after": {"value": o["after"], "unit": "K",
                                                                 "result_id": o["rid"]}} for o in rest]
    return sug


# =============================================================================================
# PDN
# =============================================================================================
PDN_PROFILE = {"smoke": {"h": 3e-3, "n_freq": 121, "rails": 2, "modes": 6},
               "full": {"h": 1.5e-3, "n_freq": 201, "rails": 6, "modes": 8}}
_PKG = re.compile(r"(?<!\d)(01005|0201|0402|0603|0805|1206|1210|1812|2220|2225)(?!\d)")
# package -> (body ESL H, typical ESR ohm of an X5R/X7R MLCC near its series resonance); vendor curves
# (Murata SimSurfing / KEMET K-SIM class values), flagged as defaults
MLCC = {"0201": (0.25e-9, 0.030), "0402": (0.35e-9, 0.020), "0603": (0.50e-9, 0.015), "0805": (0.70e-9, 0.008),
        "1206": (0.95e-9, 0.006), "1210": (1.0e-9, 0.005), "1812": (1.2e-9, 0.004), "2220": (1.3e-9, 0.004),
        "2225": (1.3e-9, 0.004), "01005": (0.2e-9, 0.04)}
MLCC_MAX_C = {"0201": 1e-6, "0402": 2.2e-6, "0603": 10e-6, "0805": 22e-6, "1206": 47e-6, "1210": 100e-6}
MLCC_MAX_C_50V = {"0402": 100e-9, "0603": 1e-6, "0805": 4.7e-6, "1206": 10e-6, "1210": 22e-6}
MLCC_MAX_C_100V = {"0402": 10e-9, "0603": 100e-9, "0805": 1e-6, "1206": 2.2e-6, "1210": 4.7e-6, "1812": 10e-6}
E_SERIES = [1e-9, 2.2e-9, 4.7e-9, 10e-9, 22e-9, 47e-9, 100e-9, 220e-9, 470e-9, 1e-6, 2.2e-6, 4.7e-6, 10e-6, 22e-6]


def parse_capacitance(value: str) -> float | None:
    """'100nF', '4.7µF', '4u7', '10u', '0.22uF', '1n0', '22p' -> farads (None if not a capacitance)."""
    s = (value or "").strip().replace("µ", "u").replace("μ", "u").replace(" ", "")
    m = re.match(r"^(\d+(?:[.,]\d+)?)([pnumPNUM])(\d*)F?(?:[/_ ].*)?$", s)
    if m:
        whole, unit, frac = m.groups()
        v = float(whole.replace(",", ".") + ("." + frac if frac else ""))
    else:
        m = re.match(r"^(\d+(?:[.,]\d+)?)F$", s)
        if not m:
            return None
        return float(m.group(1).replace(",", "."))
    return v * {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3}[unit.lower()]


def cap_model(fp, value_f: float) -> dict:
    """Package class, body ESL and ESR of a capacitor footprint (defaults by package, flagged)."""
    lib = (fp.lib_id or "").split(":")[-1]
    m = _PKG.search(lib)
    if lib.upper().startswith("CP_") or "elec" in lib.lower() or "radial" in lib.lower():
        return {"package": lib.split("_")[0] + " radial/electrolytic", "esl_body_h": 8e-9, "esr_ohm": 0.05,
                "basis": "low-ESR aluminium electrolytic, radial: ESL ~8 nH incl. leads, ESR ~50 mOhm (datasheet "
                         "ESR at 100 kHz usually 20-150 mOhm)"}
    if lib.lower().startswith("c_rect") or "film" in lib.lower() or "MKS" in lib:
        return {"package": "film (rectangular, THT)", "esl_body_h": 6e-9, "esr_ohm": 0.01,
                "basis": "polyester/polypropylene film, THT: ESL ~6 nH, ESR ~10 mOhm"}
    pkg = m.group(1) if m else "0805"
    esl, esr = MLCC.get(pkg, MLCC["0805"])
    if value_f < 10e-9:
        esr *= 4            # small C0G/X7R values: higher ESR at their (high) resonance
    elif value_f < 100e-9:
        esr *= 2
    return {"package": f"MLCC {pkg}" + ("" if m else " (package not recognised: 0805 assumed)"), "esl_body_h": esl,
            "esr_ohm": esr, "basis": f"MLCC {pkg}: body ESL {esl * 1e9:.2g} nH, ESR {esr * 1e3:.2g} mOhm (vendor "
                                     "curves, X5R/X7R; no DC-bias derating)"}


def mounting_inductance(h: float, s: float, r: float) -> float:
    """Loop inductance of a via pair of height ``h``, spacing ``s``, radius ``r`` (two parallel wires over the
    height to the plane pair): ``mu0 h / pi ln(s / r)`` (closed form, s >> r)."""
    from ..solvers.pdn import MU0
    return MU0 * h / math.pi * math.log(max(s / r, 1.5))


def _nearest_via(board, net: str, xy, layer: str, max_d: float, shape=None):
    """Nearest via of ``net`` reaching ``layer`` within ``max_d`` of ``xy`` (inside ``shape`` when given)."""
    from shapely.geometry import Point
    best, dist = None, max_d
    for v in board.vias_of_net(net):
        lays = _layers(board, v.layers)
        if layer not in lays:
            continue
        d = math.dist(v.at, xy)
        if d <= dist and (shape is None or _outer(shape).contains(Point(v.at))):
            best, dist = v, d
    return best, dist


def _outer(g):
    """The polygon without its holes (a via or pin sits in its own drill / thermal-relief hole of the plane)."""
    from shapely.geometry import MultiPolygon, Polygon
    ps = [Polygon(p.exterior) for p in getattr(g, "geoms", [g])]
    return ps[0] if len(ps) == 1 else MultiPolygon(ps)


TRACE_L_PER_M = 0.5e-6       # H/m, pad-to-via trace over the planes (0.3-0.5 mm wide, 0.5 mm up): ~0.5 nH/mm


def _attach(board, net: str, pad, pp: dict, max_d: float = 8e-3) -> dict | None:
    """Where a pad meets the plane: its own barrel (through-hole pad on the plane layer) or the nearest rail via
    inside the plane within ``max_d``; the pad-to-via trace adds ``TRACE_L_PER_M`` x distance (flagged)."""
    from shapely.geometry import Point
    if pad.kind == "thru_hole" and pp["layer"] in _layers(board, pad.layers) and \
            _outer(pp["shape"]).contains(Point(pad.at)):
        return {"x": pad.at[0], "y": pad.at[1], "drill": min(pad.drill) if pad.drill else 0.8e-3, "dist": 0.0,
                "L_trace": 0.0, "via": "own barrel"}
    v, d = _nearest_via(board, net, pad.at, pp["layer"], max_d, pp["shape"])
    if v is None:
        return None
    return {"x": v.at[0], "y": v.at[1], "drill": v.drill, "dist": d,
            "L_trace": TRACE_L_PER_M * d if d > 0.5e-3 else 0.0, "via": f"via at ({v.at[0] * 1e3:.2f}, "
                                                                   f"{v.at[1] * 1e3:.2f}) mm"}


def _layers(board, lays):
    from ..solvers.sheet_dc import _board_layer_names
    return _board_layer_names(board, lays)


def find_plane_pairs(ctx) -> list[dict]:
    """Rails that form a plane pair: per power net with a voltage, its largest copper layer (>= pdn_min_plane_area)
    and the ground copper on the adjacent layers; the cavity is the overlap (largest connected piece)."""
    from shapely.ops import unary_union
    board, rec, de = ctx.board, ctx.rec, ctx.defaults
    names = list(board.copper_layer_names)
    gnds = [n for n, ni in rec.nets.items() if ni.kind == "ground"]
    out = []
    for net, ni in rec.nets.items():
        if ni.kind != "power" or not ni.voltage_v:
            continue
        areas = [(board.net_geometry(L).get(net).area if board.net_geometry(L).get(net) is not None else 0.0, L)
                 for L in names]
        a, L = max(areas)
        if a < float(de["pdn_min_plane_area_m2"]):
            continue
        k = names.index(L)
        rail = board.net_geometry(L)[net]
        regions = []
        for kk in (k - 1, k + 1):
            if not 0 <= kk < len(names):
                continue
            gg = [board.net_geometry(names[kk]).get(gn) for gn in gnds]
            gg = [x for x in gg if x is not None]
            if not gg:
                continue
            ov = rail.intersection(unary_union(gg))
            if ov.area > 0:
                d, er, td = _dielectric_between(board, L, names[kk])
                regions.append({"layer": names[kk], "geom": ov, "d": d, "er": er, "tan_d": td})
        if not regions:
            continue
        overlap = unary_union([r["geom"] for r in regions]).buffer(0)
        if overlap.area < float(de["pdn_min_plane_area_m2"]):
            continue
        # the cavity is the connected piece of rail copper with the largest ground overlap (copper of the rail that
        # is not over an adjacent ground plane returns through the next ground layer further away: fallback)
        pieces = list(getattr(rail, "geoms", [rail]))
        piece = max(pieces, key=lambda p: p.intersection(overlap).area)
        fallback = None
        if piece.difference(overlap).area > 0.02 * piece.area:
            far = [kk for kk in range(len(names)) if abs(kk - k) >= 2 and
                   any(board.net_geometry(names[kk]).get(gn) is not None for gn in gnds)]
            if far:
                kk = min(far, key=lambda x: abs(x - k))
                d, er, td = _dielectric_between(board, L, names[kk])
                fallback = {"layer": names[kk], "d": d, "er": er, "tan_d": td, "note": "rail copper outside the "
                            f"adjacent ground planes returns in {names[kk]} ({d * 1e3:.2f} mm away)"}
            else:
                r0 = max(regions, key=lambda r: r["geom"].area)
                fallback = {"layer": r0["layer"], "d": 3 * r0["d"], "er": r0["er"], "tan_d": r0["tan_d"],
                            "note": "no other ground layer: 3x the adjacent spacing assumed outside the overlap"}
        piece = _fill_small_holes(piece, math.pi * (1.0e-3) ** 2)
        out.append({"net": net, "layer": L, "shape": piece, "regions": regions, "area": piece.area,
                    "fallback": fallback, "overlap_area": float(piece.intersection(overlap).area),
                    "voltage_v": ni.voltage_v, "current_a": ni.current_a, "current_reason": ni.current_reason,
                    "voltage_reason": ni.voltage_reason})
    out.sort(key=lambda r: -r["area"])
    return out


def _cavity_regions(pp: dict):
    from ..solvers import pdn as PD
    rs = pp["regions"]
    out = []
    fb = pp.get("fallback")
    if fb:      # region 0 = elements in no other region
        out.append(PD.CavityRegion(None, [PD.Cavity(fb["d"], fb["er"], fb["tan_d"])], f"over {fb['layer']} (far)"))
    if len(rs) == 2:
        both = rs[0]["geom"].intersection(rs[1]["geom"])
        if both.area > 0:
            out.append(PD.CavityRegion(both, [PD.Cavity(r["d"], r["er"], r["tan_d"]) for r in rs],
                                       f"between {rs[0]['layer']} and {rs[1]['layer']}"))
    for r in sorted(rs, key=lambda r: -r["geom"].area):
        out.append(PD.CavityRegion(r["geom"], [PD.Cavity(r["d"], r["er"], r["tan_d"])], f"over {r['layer']}"))
    # elements outside every region (round-off at the edges) use the largest single cavity: region 0 must be valid
    return out


def _load_port(ctx, pp: dict) -> dict | None:
    """The load pin: the IC (U*/IC*) with the most pads on the rail that is not the rail's regulator; for a rail
    that feeds a switching stage, the high-side switch. The port sits at the rail via nearest to that pin."""
    board, rec = ctx.board, ctx.rec
    net = pp["net"]
    regs = {s.controller for s in rec.stages if s.out_net == net} | {s.part for s in rec.stages if s.out_net == net}
    cands = []
    for fp in board.footprints:
        if not re.match(r"^(U|IC)\d", fp.ref) or fp.ref in regs:
            continue
        pads = [p for p in fp.pads if p.net == net]
        if pads:
            cands.append((len(pads), fp, pads))
    pin_choice = "the IC with the most supply pins on the rail"
    if not cands:
        st = next((s for s in rec.stages if s.rail_net == net and s.switches), None)
        if st is None:
            return None
        fp = board.footprint(st.switches[0])
        pads = [p for p in fp.pads if p.net == net] if fp else []
        if not pads:
            return None
        cands = [(len(pads), fp, pads)]
        pin_choice = f"the high-side switch of {st.id}"
    cands.sort(key=lambda c: -c[0])
    _, fp, pads = cands[0]
    best = None
    for p in sorted(pads, key=lambda p: p.number):
        at = _attach(board, net, p, pp, 25e-3)
        if at is None:
            continue
        if best is None or at["dist"] < best["via_dist_m"]:
            best = {"ref": fp.ref, "pad": p.number, "pad_xy": p.at, "x": at["x"], "y": at["y"],
                    "via_dist_m": at["dist"], "drill": at["drill"], "L_trace_h": at["L_trace"], "via": at["via"],
                    "side": fp.side, "value": fp.value, "choice": pin_choice}
    return best


def _decaps(ctx, pp: dict, pair_h: float) -> tuple[list[dict], list[dict]]:
    """Decoupling capacitors of the rail: 2-pad C* footprints between the rail and a ground net, connected to the
    plane by a through-hole pad or a rail via within 3 mm of the pad."""
    board, rec = ctx.board, ctx.rec
    net = pp["net"]
    gnds = {n for n, ni in rec.nets.items() if ni.kind == "ground"}
    ovr = ((ctx.overrides or {}).get("decaps") or {})
    caps, skipped = [], []
    thick = board.thickness_m or 1.6e-3
    for fp in board.footprints:
        if not fp.ref.startswith("C"):
            continue
        nets = {p.net for p in fp.pads}
        if net not in nets or not (nets & gnds):
            continue
        c = parse_capacitance(fp.value)
        user = ovr.get(fp.ref) or {}
        if user.get("c_f"):
            c = float(user["c_f"])
        if not c:
            skipped.append({"ref": fp.ref, "value": fp.value, "reason": "value field is not a capacitance"})
            continue
        pr = next(p for p in fp.pads if p.net == net)
        pg = next(p for p in fp.pads if p.net in gnds)
        att = _attach(board, net, pr, pp, 25e-3)
        if att is None:
            skipped.append({"ref": fp.ref, "value": fp.value, "reason": "no rail via inside the plane pair within "
                            "25 mm of its pad: not connected to this plane"})
            continue
        at, drill, vd = (att["x"], att["y"]), att["drill"], att["dist"]
        cm = cap_model(fp, c)
        s = max(math.dist(pr.at, pg.at), 0.5e-3)
        depth = pair_h if fp.side != "bottom" else max(thick - pair_h, 0.2e-3)
        lm = mounting_inductance(depth, s, drill / 2) + att["L_trace"]
        esl = float(user.get("esl_h") or (cm["esl_body_h"] + lm))
        esr = float(user.get("esr_ohm") or cm["esr_ohm"])
        caps.append({"ref": fp.ref, "value": fp.value, "C_f": c, "package": cm["package"], "esr_ohm": esr,
                     "esl_body_h": cm["esl_body_h"], "L_mount_h": lm, "esl_total_h": esl,
                     "srf_hz": 1 / (2 * math.pi * math.sqrt(esl * c)), "x": at[0], "y": at[1], "drill_m": drill,
                     "pad_xy": pr.at, "via_dist_m": vd, "side": fp.side,
                     "source": "user/datasheet (overrides decaps)" if user else "default by package (flagged)",
                     "basis": cm["basis"] + f"; mounting L {lm * 1e9:.2f} nH = mu0 h/pi ln(s/r), h "
                              f"{depth * 1e3:.2f} mm, s {s * 1e3:.2f} mm, r {drill / 2 * 1e3:.2f} mm"
                              + (f", + 0.5 nH/mm x {vd * 1e3:.1f} mm pad-to-via trace" if att["L_trace"] else "")})
    return caps, skipped


def _vrm(ctx, pp: dict) -> dict | None:
    """VRM as R-L at the regulator's output (its inductor pad on the rail, or its output pin): R = load regulation
    (1 % of V) / I_out_max, L = R / (2 pi f_bw), f_bw = f_sw / 10."""
    board, rec, de = ctx.board, ctx.rec, ctx.defaults
    st = next((s for s in rec.stages if s.out_net == pp["net"]), None)
    if st is None:
        return None
    xy = None
    for ref in (st.inductor, st.controller, st.part):
        fp = board.footprint(ref) if ref else None
        if fp is None:
            continue
        p = next((p for p in fp.pads if p.net == pp["net"]), None)
        if p is None:
            continue
        att = _attach(board, pp["net"], p, pp, 60e-3)
        if att is None:
            continue
        xy, drill, l_tr = (att["x"], att["y"]), att["drill"], att["L_trace"]
        where = f"{ref}.{p.number}"
        break
    if xy is None:
        return None
    i = st.current_a or pp["current_a"] or 1.0
    reg = float(de["pdn_vrm_load_regulation_pct"]) / 100
    R = reg * pp["voltage_v"] / i
    fsw = st.f_sw_hz or 500e3
    fbw = fsw / 10
    return {"stage": st.id, "at": where, "x": xy[0], "y": xy[1], "drill_m": drill, "R_ohm": R,
            "L_h": R / (2 * math.pi * fbw) + l_tr, "L_trace_h": l_tr, "f_bw_hz": fbw, "f_sw_hz": fsw, "f_sw_source": st.f_sw_source,
            "current_a": i, "current_source": st.current_source,
            "basis": f"R = {reg * 100:g} % load regulation x {pp['voltage_v']:g} V / {i:g} A; L = R / (2 pi f_bw), "
                     f"loop bandwidth f_bw = f_sw / 10 = {fbw / 1e3:.0f} kHz (f_sw {fsw / 1e3:.0f} kHz: "
                     f"{st.f_sw_source or 'default'})"}


def _pdn_model(pp, port, caps, vrm, h, extra=()):
    from ..solvers import pdn as PD
    els = [PD.Lumped("port", port["x"], port["y"], "port", radius=port["drill"] / 2,
                     entities=[{"ref": port["ref"], "pad": port["pad"]}])]
    for c in list(caps) + list(extra):
        els.append(PD.Lumped(c["ref"], c["x"], c["y"], "decap", R=c["esr_ohm"], L=c["esl_total_h"], C=c["C_f"],
                             radius=c["drill_m"] / 2, entities=[{"ref": c["ref"]}]))
    if vrm:
        els.append(PD.Lumped("VRM", vrm["x"], vrm["y"], "vrm", R=vrm["R_ohm"], L=vrm["L_h"],
                             radius=vrm["drill_m"] / 2))
    shape = _fill_holes_at(pp["shape"], [(e.x, e.y) for e in els]).simplify(h / 10, preserve_topology=True)
    return PD.PlanePairModel(shape, _cavity_regions(pp), _merge_holes(els), h=h, h_fine=max(h / 6, 0.15e-3),
                             description=f"{pp['net']} plane on {pp['layer']}")


def _fill_small_holes(g, max_area: float):
    """Drop interior rings smaller than ``max_area`` (pi (1 mm)^2): the drill holes and thermal-relief rings of the
    rail's own vias (the lumped elements cut their own via holes) and the antipads of other nets' vias (a 1 mm hole
    changes the cavity C and L by far less than the capacitor-model accuracy)."""
    from shapely.geometry import MultiPolygon, Polygon
    polys = list(getattr(g, "geoms", [g]))
    out = [Polygon(p.exterior, [r for r in p.interiors if Polygon(r).area > max_area]) for p in polys
           if isinstance(p, Polygon)]
    return out[0] if len(out) == 1 else MultiPolygon(out)


def _fill_holes_at(g, pts):
    """Drop the plane's interior rings that contain an element's via (its drill / relief hole: the element cuts its
    own equipotential via hole)."""
    from shapely.geometry import MultiPolygon, Point, Polygon
    out = []
    for p in getattr(g, "geoms", [g]):
        keep = [r for r in p.interiors if not any(Polygon(r).buffer(0.05e-3).contains(Point(x, y)) for x, y in pts)]
        out.append(Polygon(p.exterior, keep))
    return out[0] if len(out) == 1 else MultiPolygon(out)


def _merge_holes(els):
    """Elements at the same via share one hole: give them the same circle (identical rims)."""
    seen = {}
    for e in els:
        key = (round(e.x, 6), round(e.y, 6))
        if key in seen:
            e.x, e.y, e.radius = seen[key]
        else:
            seen[key] = (e.x, e.y, e.radius)
    # holes that overlap but are not identical: keep the first, move the later ones onto it
    keys = list(seen.items())
    for e in els:
        for _, (x, y, r) in keys:
            if (e.x, e.y) != (x, y) and math.hypot(e.x - x, e.y - y) < e.radius + r + 0.05e-3:
                e.x, e.y, e.radius = x, y, r
                break
    return els


class _Solvers:
    """Plane-pair solvers keyed by their hole set (re-simulations reuse a mesh when the holes are the same)."""

    def __init__(self):
        self.cache = {}

    def get(self, model):
        from ..solvers import pdn as PD
        key = tuple(sorted({(round(e.x, 6), round(e.y, 6), round(e.radius, 7)) for e in model.elements}))
        names = tuple(sorted(e.name for e in model.elements))
        k = (key, names, model.h)
        if k not in self.cache:
            self.cache[k] = PD.PlanePairSolver(model)
        return self.cache[k]


def _peaks(f, z, zt, fmax):
    """Local maxima of |Z| in the band [f0, fmax] (and the band edges) above 0.8 x target, worst first."""
    out = []
    for k in range(1, len(f) - 1):
        if f[k] > fmax:
            break
        if z[k] >= z[k - 1] and z[k] >= z[k + 1] and z[k] >= 0.8 * zt:
            out.append({"f_hz": float(f[k]), "z_ohm": float(z[k]), "ratio": float(z[k] / zt), "k": k,
                        "kind": "resonance"})
    kb = int(np.searchsorted(f, fmax, side="right")) - 1
    if 0 < kb < len(f) - 1 and z[kb] >= 0.8 * zt and z[kb] > z[kb - 1] and not any(p["k"] == kb for p in out):
        out.append({"f_hz": float(f[kb]), "z_ohm": float(z[kb]), "ratio": float(z[kb] / zt), "k": kb,
                    "kind": "inductive rise at the band limit", "band_edge": True})
    if z[0] >= 0.8 * zt and z[0] >= z[1]:
        out.append({"f_hz": float(f[0]), "z_ohm": float(z[0]), "ratio": float(z[0] / zt), "k": 0,
                    "kind": "low-frequency (bulk capacitance / VRM)"})
    out.sort(key=lambda p: -p["ratio"])
    return out


def _band_limit(ctx, net: str) -> tuple[float, str]:
    """Upper frequency of the target-impedance check: pdn_band_max_hz; for a rail that feeds a switching stage
    the knee of its switching edges 0.35 / t_rise when lower (above it the commutation-loop analysis applies)."""
    fb = float(ctx.defaults["pdn_band_max_hz"])
    why = f"pdn_band_max_hz {fb / 1e6:g} MHz (IC package / on-die capacitance above)"
    for st in ctx.rec.stages:
        if st.rail_net == net and st.t_rise_s:
            fk = 0.35 / st.t_rise_s
            if fk < fb:
                fb = fk
                why = (f"knee of the {st.id} switching edges 0.35 / t_rise = 0.35 / {st.t_rise_s * 1e9:.3g} ns "
                       f"({st.t_rise_source or 'default'}); above it the commutation loop dominates (loops analysis)")
    return fb, why


def step_pdn(ctx) -> None:
    """PDN impedance |Z(f)| of every rail with a plane pair."""
    from ..solvers import pdn as PD
    board, de, P = ctx.board, ctx.defaults, PDN_PROFILE[ctx.profile]
    pps = find_plane_pairs(ctx)
    ctx.tables.setdefault("pdn_impedance", [])
    if not pps:
        ctx.run.log("pdn: no power rail forms a plane pair with an adjacent ground plane "
                    f"(>= {de['pdn_min_plane_area_m2'] * 1e6:g} mm^2): no cavity model")
        return
    freqs = PD.log_frequencies(float(de["pdn_f_min_hz"]), float(de["pdn_f_max_hz"]), P["n_freq"])
    names = board.copper_layer_names
    zt_ = {n: v for n, v in zip(names, _stack(board)[1].values())}
    ovr = ctx.overrides or {}
    solvers = _Solvers()
    for pp in pps[: P["rails"]]:
        t0 = time.perf_counter()
        net = pp["net"]
        fband, fband_why = _band_limit(ctx, net)
        port = _load_port(ctx, pp)
        if port is None:
            ctx.run.log(f"pdn {net}: no load IC pin reaches the plane through a via: skipped")
            continue
        # depth of the cavity mid-plane below the top surface (mounting inductance of top-side parts)
        zr = [zt_[pp["layer"]][0]] + [zt_[r["layer"]][0] for r in pp["regions"]]
        pair_h = float(np.mean(zr))
        caps, skipped = _decaps(ctx, pp, pair_h)
        vrm = _vrm(ctx, pp)
        try:
            model = _pdn_model(pp, port, caps, vrm, P["h"])
            sol = solvers.get(model)
            z = sol.impedance(freqs)
        except Exception as e:  # noqa: BLE001
            ctx.run.log(f"pdn {net}: cavity solve failed: {type(e).__name__}: {e}")
            continue
        za = np.abs(z)
        modes = []
        try:
            modes = sol.eigenmodes(P["modes"])
        except Exception as e:  # noqa: BLE001
            ctx.run.log(f"pdn {net}: eigenmodes failed: {type(e).__name__}: {e}")
        bx = pp["shape"].bounds
        er_eff = pp["regions"][0]["er"]
        rect = PD.rect_modes(bx[2] - bx[0], bx[3] - bx[1], er_eff, P["modes"])
        # target impedance
        i_load = (pp["current_a"] or (vrm or {}).get("current_a") or 1.0)
        frac = float(de["pdn_transient_fraction"])
        ripple = ctx.th("pdn_ripple_pct_of_rail")
        z_target = float((ovr.get("pdn_target_ohm") or {}).get(net) or
                         pp["voltage_v"] * ripple["value"] / 100 / (frac * i_load))
        target_basis = ("user (overrides pdn_target_ohm)" if (ovr.get("pdn_target_ohm") or {}).get(net) else
                        f"{pp['voltage_v']:g} V x {ripple['value']:g} % / ({frac:g} x {i_load:g} A transient; "
                        f"current: {pp['current_reason'] or 'default'})")
        rt = time.perf_counter() - t0
        decap_ents = [{"ref": c["ref"], "value": c["value"]} for c in caps]
        prov = sol.provenance(freqs, entities=[{"net": net, "plane_layer": pp["layer"],
                                                "port": f"{port['ref']}.{port['pad']}"}] + decap_ents,
                              runtime_s=rt, area_m2=pp["area"], C_plane_f=sol.capacitance())
        band = freqs <= fband
        kmax = int(np.argmax(np.where(band, za, -1)))
        peaks = _peaks(freqs, za, z_target, fband)
        # refine the worst peak frequency (golden section on the log axis, 12 solves)
        if peaks and 0 < peaks[0]["k"] < len(freqs) - 1 and not peaks[0].get("band_edge") \
                and peaks[0]["kind"] == "resonance":
            from ..verification.cases_thermal_pdn import _golden_peak
            k = peaks[0]["k"]
            fp, zp = _golden_peak(lambda f: float(abs(sol.impedance([f])[0])), freqs[k - 1], freqs[k + 1], 12)
            peaks[0].update(f_hz=fp, z_ohm=zp, ratio=zp / z_target, refined=True)
        zmax = max(float(za[kmax]), peaks[0]["z_ohm"] if peaks else 0.0)
        fmax_ = peaks[0]["f_hz"] if peaks and peaks[0]["z_ohm"] >= za[kmax] else float(freqs[kmax])
        rid = ctx.results.add(f"pdn_Z:{net}", "pdn_Z", zmax, "ohm", dict(prov, frequency_hz=fmax_), nets=[net],
                              location=loc(port["x"], port["y"], pp["layer"]), frequency_hz=fmax_,
                              target_ohm=z_target, band_max_hz=fband)
        mode_ids = []
        for i_, fm_ in enumerate(modes):
            mode_ids.append(ctx.results.add(f"f_res:{net}:{i_ + 1}", "f_res", fm_, "Hz", dict(
                prov, method="plane-pair cavity eigenmode (lossless generalised eigenproblem of the same FEM, open "
                             "edges, no capacitors)", frequency_hz=fm_), nets=[net]))
        ctx.results.add(f"f_res:{net}:rect", "f_res", rect[0]["f_hz"], "Hz", provenance(
            0, "analytic rectangular plane-pair resonance f_mn = c / (2 sqrt(er)) sqrt((m/a)^2 + (n/b)^2) of the "
               f"plane's bounding box {1e3 * (bx[2] - bx[0]):.1f} x {1e3 * (bx[3] - bx[1]):.1f} mm (approximation "
               "of the real shape)", entities=[{"net": net}], frequency_hz=rect[0]["f_hz"]), nets=[net])
        row = {"net": net, "plane_layer": pp["layer"], "reference_layers": [r["layer"] for r in pp["regions"]],
               "dielectric": [{"layer": r["layer"], "d_m": r["d"], "er": r["er"], "tan_d": r["tan_d"]}
                              for r in pp["regions"]],
               "area_m2": pp["area"], "C_plane_f": sol.capacitance(), "voltage_v": pp["voltage_v"],
               "port": {k_: port[k_] for k_ in ("ref", "pad", "x", "y", "via_dist_m", "choice")},
               "frequency_hz": [float(f) for f in freqs], "z_ohm": [float(v) for v in za],
               "phase_deg": [float(np.degrees(np.angle(v))) for v in z],
               "target_ohm": z_target, "target_basis": target_basis, "band_max_hz": fband, "band_basis": fband_why,
               "z_max_ohm": zmax, "f_at_max_hz": fmax_, "peaks": [{k_: v for k_, v in p.items() if k_ != "k"}
                                                                  for p in peaks[:5]],
               "cavity_modes_fem_hz": modes, "cavity_modes_rect": rect, "decaps": caps,
               "decaps_not_modelled": skipped, "vrm": vrm, "result_id": rid, "mode_result_ids": mode_ids,
               "provenance": prov}
        ctx.tables["pdn_impedance"].append(row)
        ctx.run.log(f"pdn {net}: plane on {pp['layer']} {pp['area'] * 1e6:.0f} mm^2, {len(caps)} decaps"
                    f"{' + VRM' if vrm else ''}, port {port['ref']}.{port['pad']}; max |Z| {zmax * 1e3:.1f} mOhm at "
                    f"{fmax_ / 1e6:.3g} MHz vs target {z_target * 1e3:.1f} mOhm; first mode "
                    f"{(modes[0] / 1e6 if modes else float('nan')):.0f} MHz [{rt:.1f} s, {sol.dofs} dofs]")
        _pdn_assumptions(ctx, net, caps, vrm, frac, pp)
        # ---- finding + re-simulated change ---------------------------------------------------
        if not peaks:
            continue
        pk = peaks[0]
        th = {"name": "pdn_ripple_pct_of_rail", "value": ripple["value"], "unit": "%"}
        title = (f"PDN impedance of {net} {pk['z_ohm'] * 1e3:.0f} mOhm at {pk['f_hz'] / 1e6:.3g} MHz at "
                 f"{port['ref']}.{port['pad']}, {pk['ratio']:.1f}x the target {z_target * 1e3:.0f} mOhm")
        cand = {"physics": "pdn", "nets": [net], "result_id": rid, "value": pk["z_ohm"], "unit": "ohm",
                "ratio": pk["ratio"], "threshold": th, "metric": pk["z_ohm"] / z_target * ripple["value"],
                "title": title, "location": loc(port["x"], port["y"], pp["layer"],
                                                [port["x"] - 4e-3, port["y"] - 4e-3, port["x"] + 4e-3,
                                                 port["y"] + 4e-3])}
        try:
            cand["suggestion"] = _pdn_suggestion(ctx, pp, port, caps, vrm, freqs, za, z_target, pk, fband, row,
                                                 solvers, rid, prov)
        except Exception as e:  # noqa: BLE001
            ctx.run.log(f"pdn {net}: re-simulation of the change failed: {type(e).__name__}: {e}")
        ctx.candidates.append(cand)


def _pdn_assumptions(ctx, net, caps, vrm, frac, pp) -> None:
    de = ctx.defaults
    adds = [{"field": f"pdn[{net}].decap_models", "value": len([c for c in caps if "default" in c["source"]]),
             "unit": "capacitors", "category": "solver",
             "reason": "ESR / body ESL by package (vendor curves), mounting inductance from the via-pair closed form; "
                       "MLCC DC-bias and temperature derating not applied (X5R at rated voltage can lose 30-60 % of "
                       "C); give datasheet values with overrides decaps: {REF: {c_f, esr_ohm, esl_h}}"},
            {"field": f"pdn[{net}].transient_current", "value": frac * (pp["current_a"] or 1.0), "unit": "A",
             "category": "solver", "reason": f"target impedance transient = {frac:g} x the rail current "
                                             f"({pp['current_reason'] or 'default 1 A'})"},
            {"field": "pdn_band_max_hz", "value": de["pdn_band_max_hz"], "unit": "Hz", "category": "solver",
             "reason": "the board PDN is judged up to this frequency; above it the IC package and on-die capacitance "
                       "dominate (not modelled)"}]
    if vrm:
        adds.append({"field": f"pdn[{net}].vrm", "value": [vrm["R_ohm"], vrm["L_h"]], "unit": "ohm, H",
                     "category": "solver", "reason": "VRM as R-L: " + vrm["basis"]})
    else:
        adds.append({"field": f"pdn[{net}].vrm", "value": None, "unit": "", "category": "solver",
                     "reason": "no regulator on the board drives this rail: the source (connector / upstream supply) is "
                               "not modelled, so the low-frequency |Z| is the bulk capacitors' alone"})
    for a in adds:
        if not any(x["field"] == a["field"] for x in ctx.assumptions):
            ctx.assumptions.append(a)


def _pdn_suggestion(ctx, pp, port, caps, vrm, freqs, za, z_target, pk, fband, row, solvers, rid, prov0) -> dict:
    """Re-simulated changes: (a) add a capacitor at the load pin's via whose series resonance (with its mounting
    inductance) matches the peak (best of the nearest E3 values), (b) move the existing capacitor farthest from
    the pin with the closest value onto the pin's via. The better one is the suggestion."""
    from collections import Counter
    from ..solvers import pdn as PD
    f0 = pk["f_hz"]
    band = freqs <= fband

    def metric(z):
        return float(np.max(np.abs(z)[band]))
    pkgs = Counter(c["package"] for c in caps if c["package"].startswith("MLCC"))
    pkg = (pkgs.most_common(1)[0][0].split()[1] if pkgs else "0603")
    esl_b, esr = MLCC.get(pkg, MLCC["0603"])
    s = {"0402": 0.9e-3, "0603": 1.6e-3, "0805": 2.0e-3, "1206": 3.0e-3}.get(pkg, 1.6e-3)
    lm = mounting_inductance(_pair_depth(ctx, pp, port), s, port["drill"] / 2)
    esl = esl_b + lm
    c_ideal = 1 / ((2 * math.pi * f0) ** 2 * esl)
    vr = pp["voltage_v"] or 0.0
    cmax = MLCC_MAX_C.get(pkg, 10e-6) if vr <= 16 else (MLCC_MAX_C_50V if vr <= 50 else MLCC_MAX_C_100V).get(pkg, 1e-6)
    rating = "" if vr <= 16 else f", X7R rated >= {('50' if vr <= 25 else '100' if vr <= 60 else '200')} V"
    series = [c for c in E_SERIES if c <= cmax]
    k = int(np.argmin([abs(math.log(c / c_ideal)) for c in series]))
    tried = []
    values = {series[max(0, k - 1)], series[k], series[min(len(series) - 1, k + 1)]}
    values |= {c for c in (100e-9, 1e-6, 10e-6) if c <= series[-1]}     # the usual local-decoupling values
    for c in sorted(values):
        cap = {"ref": f"C_new_{_fmt_c(c)}", "value": _fmt_c(c), "C_f": c, "esr_ohm": esr * (2 if c < 100e-9 else 1),
               "esl_total_h": esl, "x": port["x"], "y": port["y"], "drill_m": port["drill"], "package": f"MLCC {pkg}"}
        z = solvers.get(_pdn_model(pp, port, caps, vrm, PDN_PROFILE[ctx.profile]["h"], extra=[cap])).impedance(freqs)
        tried.append((metric(z), c, cap, np.abs(z)))
    tried.sort(key=lambda t: t[0])
    add = tried[0]
    opts = [{"action": "add_capacitor", "z_band_max": add[0], "z": add[3], "cap": add[2],
             "text": f"Add a {add[2]['value']} {pkg} capacitor{rating} (series resonance "
                     f"{1 / (2 * math.pi * math.sqrt(esl * add[1])) / 1e6:.3g} MHz with {esl * 1e9:.2f} nH incl. "
                     f"mounting) next to {port['ref']}.{port['pad']}, on the rail via at "
                     f"({port['x'] * 1e3:.2f}, {port['y'] * 1e3:.2f}) mm"}]
    # (b) move the farthest cap with the closest value
    if caps:
        protected = _local_decaps(ctx, pp, caps, port)
        far = sorted(caps, key=lambda c: (abs(math.log(c["C_f"] / c_ideal)),
                                          -math.hypot(c["x"] - port["x"], c["y"] - port["y"])))
        mv = next((c for c in far if math.hypot(c["x"] - port["x"], c["y"] - port["y"]) > 3e-3
                   and c["ref"] not in protected), None)
        if mv is not None:
            moved = dict(mv, x=port["x"], y=port["y"], drill_m=port["drill"],
                         esl_total_h=mv["esl_body_h"] + lm)
            rest = [c for c in caps if c is not mv] + [moved]
            z = solvers.get(_pdn_model(pp, port, rest, vrm, PDN_PROFILE[ctx.profile]["h"])).impedance(freqs)
            d0 = math.hypot(mv["x"] - port["x"], mv["y"] - port["y"])
            opts.append({"action": "move_capacitor", "z_band_max": metric(z), "z": np.abs(z), "cap": moved,
                         "text": f"Move {mv['ref']} ({mv['value']}, now {d0 * 1e3:.0f} mm away at "
                                 f"({mv['x'] * 1e3:.1f}, {mv['y'] * 1e3:.1f}) mm) next to {port['ref']}.{port['pad']}"})
    best = min(opts, key=lambda o: o["z_band_max"])
    before = float(np.max(za[band]))
    if best["z_band_max"] >= before * 0.98:
        tried_txt = "; ".join(f"{o['text']}: {o['z_band_max'] * 1e3:.0f} mOhm" for o in opts)
        tried_txt += "; values at the pin: " + ", ".join(f"{t[2]['value']} -> {t[0] * 1e3:.0f} mOhm"
                                                         for t in sorted(tried, key=lambda t: t[1]))
        return {"text": f"No capacitor change at {port['ref']}.{port['pad']} lowers the peak (re-simulated: "
                        f"{tried_txt}; now {before * 1e3:.0f} mOhm): the impedance is the connection inductance "
                        "(pad-to-via traces, via pairs) and anti-resonances between existing capacitors. Shorten the "
                        "capacitors' pad-to-via traces (via in pad or next to the pad) and give each capacitor its own "
                        "via pair to the planes.", "action": "reduce_mounting_inductance",
                "before": {"value": before, "unit": "ohm", "result_id": rid}, "after": None,
                "improvement_pct": None, "rejected_alternatives": [
                    {"action": o["action"], "z_band_max_ohm": o["z_band_max"]} for o in opts]}
    zb = best["z"]
    kb = int(np.argmax(np.where(band, zb, -1)))
    rid_after = ctx.results.add(f"pdn_Z:{pp['net']}:after", "pdn_Z", float(zb[kb]), "ohm",
                                dict(prov0, frequency_hz=float(freqs[kb]), change=best["text"]), nets=[pp["net"]],
                                location=loc(port["x"], port["y"], pp["layer"]), scenario="after",
                                frequency_hz=float(freqs[kb]))
    row["z_after_ohm"] = [float(v) for v in zb]
    row["after_change"] = {"action": best["action"], "text": best["text"],
                           "capacitor": {k_: best["cap"].get(k_) for k_ in ("ref", "value", "C_f", "esr_ohm",
                                                                             "esl_total_h", "x", "y", "package")},
                           "z_max_ohm": float(zb[kb]), "f_at_max_hz": float(freqs[kb]), "result_id": rid_after}
    alt = [o for o in opts if o is not best]
    text = (f"{best['text']}: re-simulated max |Z| up to {fband / 1e6:.0f} MHz {before * 1e3:.0f} -> "
            f"{float(zb[kb]) * 1e3:.0f} mOhm (target {z_target * 1e3:.0f} mOhm"
            + (", met" if zb[kb] <= z_target else f", still {zb[kb] / z_target:.1f}x") + ").")
    if alt:
        text += " Alternative (re-simulated): " + "; ".join(
            f"{o['text']}: {o['z_band_max'] * 1e3:.0f} mOhm" for o in alt) + "."
    if len(tried) > 1:
        text += " Values tried at the pin: " + ", ".join(f"{t[2]['value']} -> {t[0] * 1e3:.0f} mOhm" for t in
                                                         sorted(tried, key=lambda t: t[1])) + "."
    return {"text": text, "action": best["action"], "before": {"value": before, "unit": "ohm", "result_id": rid},
            "after": {"value": float(zb[kb]), "unit": "ohm", "result_id": rid_after},
            "improvement_pct": 100 * (before - float(zb[kb])) / before if before else None,
            "modification": {"capacitor": row["after_change"]["capacitor"],
                             "at_m": [port["x"], port["y"]], "nets": [pp["net"]]}}


def _local_decaps(ctx, pp, caps, port) -> set:
    """Capacitors that are the nearest decap of another IC's rail pin (moving them would strip that IC)."""
    out = set()
    for fp in ctx.board.footprints:
        if not re.match(r"^(U|IC)\d", fp.ref) or fp.ref == port["ref"]:
            continue
        for p in fp.pads:
            if p.net != pp["net"]:
                continue
            near = min(caps, key=lambda c: math.dist(c["pad_xy"], p.at), default=None)
            if near is not None and math.dist(near["pad_xy"], p.at) < 10e-3:
                out.add(near["ref"])
    return out


def _pair_depth(ctx, pp, port) -> float:
    names, zt, _ = _stack(ctx.board)
    zr = [zt[pp["layer"]][0]] + [zt[r["layer"]][0] for r in pp["regions"]]
    h = float(np.mean(zr))
    thick = ctx.board.thickness_m or 1.6e-3
    return h if port.get("side") != "bottom" else max(thick - h, 0.2e-3)


def _fmt_c(c: float) -> str:
    for u, s in ((1e-6, "uF"), (1e-9, "nF"), (1e-12, "pF")):
        if c >= u * 0.999:
            v = c / u
            return (f"{v:.0f}" if abs(v - round(v)) < 1e-6 else f"{v:.2g}") + s
    return f"{c:.2g}F"
