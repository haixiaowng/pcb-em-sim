"""The analysis steps of ``analyse``: tier 0 everywhere, tier 1 where it matters, re-simulated suggestions.

Each step reads the :class:`~pcb_em_sim.analysis.recognize.Recognition`, adds results (with provenance) to the
:class:`~pcb_em_sim.analysis.results.Results` registry, rows to ``ctx.tables``, map files to ``maps/`` and
*finding candidates* to ``ctx.candidates`` (``{"physics", "title", "nets", "location", "result_id",
"threshold", "value", "unit", "ratio", "suggestion"}``). The findings module turns the candidates into the ranked
findings. Independent 2D cross-section solves run in worker processes (``ctx.pool``) while the main process
runs the sheet-DC and PEEC solves.
"""
from __future__ import annotations

import math
import re
import time
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .. import __version__
from ..provenance import provenance
from .recognize import LoopSpec, Recognition
from .results import MapGrid, Results, loc, slug, write_map

PROFILES = {
    "smoke": {"dc_h": 0.6e-3, "map_step": 0.5e-3, "dc_paths": 3, "loops": "commutation", "loop_profile": "smoke",
              "clearance_fem": 3, "impedance_fem": 2, "acr_classes": 1, "harmonics": (1,), "xs_scales": (2.0, 1.0),
              "tier2_profile": "smoke", "auto_refine": False, "resim_dc": 2},
    "full": {"dc_h": 0.4e-3, "map_step": 0.3e-3, "dc_paths": 12, "loops": "all", "loop_profile": "full",
             "clearance_fem": 10, "impedance_fem": 8, "acr_classes": 3, "harmonics": (1, 3, 5),
             "xs_scales": (2.0, 1.0, 0.5), "tier2_profile": "smoke", "auto_refine": True, "resim_dc": 5},
}
EXCLUDE_NEAR_TERMINAL_M = 0.5e-3


@dataclass
class Context:
    board: Any
    rec: Recognition
    profile: str
    thresholds: dict
    defaults: dict
    results: Results
    run: Any                      # RunFolder
    pool: Any = None              # ProcessPoolExecutor or None
    tables: dict = field(default_factory=lambda: {"impedance": [], "ir_drop": [], "loop_inductance": [],
                                                   "clearance": [], "ac_resistance": [], "crosstalk": []})
    field_maps: list = field(default_factory=list)
    candidates: list = field(default_factory=list)
    assumptions: list = field(default_factory=list)
    loop_out: dict = field(default_factory=dict)       # loop name -> analyse_loop output (tier 1)
    pending: list = field(default_factory=list)        # (Future, callback) of pool jobs
    grid: MapGrid | None = None
    n_submitted: int = 0
    board_src: tuple | None = None                     # (board path, stackup) for worker processes
    loop_futures: dict = field(default_factory=dict)   # loop name -> Future of loop_job
    heat: dict = field(default_factory=dict)           # net -> layer -> Joule heat per map cell (W), thermal step
    heat_power: dict = field(default_factory=dict)     # net -> {P_sheets_w, P_barrels_w, P_terminals_w}
    thermal_cache: dict = field(default_factory=dict)  # layer -> {"fill": copper fill fraction per map cell}
    overrides: dict = field(default_factory=dict)      # parsed --overrides YAML (component_power_w, decaps, ...)
    heat_enabled: bool = False                         # collect Joule heat in step_dc (thermal analysis requested)

    @property
    def P(self) -> dict:
        return PROFILES[self.profile]

    def th(self, name: str) -> dict:
        t = self.thresholds[name]
        return {"name": name, "value": t["value"], "unit": t["unit"]}

    def submit(self, fn: Callable, kwargs: dict, callback: Callable[[dict], None]) -> None:
        """Run ``fn(**kwargs)`` in a worker (or inline without a pool); ``callback(result)`` runs in the main
        process when :meth:`collect` is called."""
        self.n_submitted += 1
        if self.pool is None:
            callback(fn(**kwargs))
        else:
            self.pending.append((self.pool.submit(fn, **kwargs), callback))

    def collect(self) -> None:
        while self.pending:
            fut, cb = self.pending.pop(0)
            cb(fut.result())


def layer_z(board) -> dict:
    """Copper layer -> (mid-plane depth, thickness)."""
    from ..solvers.sheet_dc import _copper_z
    return _copper_z(board)


def _fmt_mm(v: float) -> str:
    return f"{v * 1e3:.2f}"


def _xy(p) -> str:
    return f"({p[0] * 1e3:.2f}, {p[1] * 1e3:.2f}) mm"


# =============================================================================================
# DC: 2.5D sheet FEM, IR drop and current density
# =============================================================================================
def _dc_solve(board, net, src, sink, current, h, extra_vias=(), extra_copper=None):
    from ..solvers import sheet_dc as S
    model, assumptions = S.model_from_board(board, net, h=h)
    if extra_copper:
        for L in model.layers:
            if L.name in extra_copper:
                # same preparation as model_from_board (simplify at h / 20) plus the mesher's clean-up: the
                # union of a widened track / fill with the pour leaves near-coincident vertices and slivers
                # on which gmsh's 2D front can stall
                g = L.geometry.union(extra_copper[L.name]).simplify(h / 20, preserve_topology=True)
                L.geometry = S.clean_geometry(g, h)
        have = {L.name for L in model.layers}
        zt = layer_z(board)
        for name, g in extra_copper.items():      # copper on a layer the net did not use (a parallel path)
            if name not in have and name in zt:
                z, t = zt[name]
                model.layers.append(S.SheetLayer(name, S.clean_geometry(g.simplify(h / 20, preserve_topology=True),
                                                                        h), t, z))
        model.layers.sort(key=lambda L: L.z)
    for v in extra_vias:
        model.vias.append(v)
    model.terminals = [S.pad_terminal(board, model, *src, voltage=0.0),
                       S.pad_terminal(board, model, *sink, current=-current)]
    res = S.solve_sheet_dc(model)
    return model, res, assumptions


def _exclusion(model, dist):
    from shapely.geometry import Point
    from shapely.ops import unary_union
    shapes = []
    for t in model.terminals:
        if t.shape is not None:
            shapes.append(t.shape.buffer(dist))
    for v in model.vias:
        shapes.append(Point(v.x, v.y).buffer(v.drill / 2 + dist, quad_segs=4))
    return unary_union(shapes) if shapes else None


def _dc_sample(ctx: Context, model, res, net: str) -> dict:
    """Per layer: sampled |J| and V on the map grid (subset inside the net's copper bbox), J max outside the
    terminal/barrel exclusion zone with its location."""
    import shapely
    excl = _exclusion(model, EXCLUDE_NEAR_TERMINAL_M)
    out = {}
    for L in model.layers:
        b = L.geometry.bounds
        idx = ctx.grid.subset((b[0] - 1e-9, b[1] - 1e-9, b[2] + 1e-9, b[3] + 1e-9))
        if idx.size == 0:
            continue
        pts = ctx.grid.pts[idx]
        s = res.sample(L.name, pts)
        J = s["J"]
        ok = np.isfinite(J)
        if excl is not None:
            ok &= ~shapely.contains_xy(excl, pts[:, 0], pts[:, 1])
        if ok.any():
            k = int(np.nanargmax(np.where(ok, J, -1)))
            jmax, jloc = float(J[k]), pts[k].tolist()
        else:
            jmax, jloc = 0.0, None
        out[L.name] = {"idx": idx, "J": J, "V": s["V"], "J_max": jmax, "J_loc": jloc, "ok": ok}
    return out


def step_dc(ctx: Context) -> None:
    board, rec, P = ctx.board, ctx.rec, ctx.P
    paths = rec.ir_paths[: P["dc_paths"]]
    if not paths:
        ctx.run.log("dc: no source -> load path recognised (no power stage with a known current)")
        return
    names = board.copper_layer_names
    Jmap = {L: ctx.grid.empty() for L in names}
    Vmap = {L: ctx.grid.empty() for L in names}
    netmap = {L: np.full(ctx.grid.nx * ctx.grid.ny, -1, int) for L in names}
    resim_left = P["resim_dc"]
    zt = layer_z(board)
    for k, path in enumerate(paths):
        t0 = time.perf_counter()
        try:
            model, res, assumptions = _dc_solve(board, path.net, path.source, path.sink, path.current_a, P["dc_h"])
        except Exception as e:  # noqa: BLE001 - one net failing must not stop the others
            ctx.run.log(f"dc {path.net}: solve failed: {type(e).__name__}: {e}")
            continue
        for a in assumptions:
            if not any(x["field"] == a["field"] for x in ctx.assumptions):
                ctx.assumptions.append(a)
        src_name, sink_name = f"{path.source[0]}.{path.source[1]}", f"{path.sink[0]}.{path.sink[1]}"
        drop = res.ir_drop(src_name)[sink_name]
        if ctx.heat_enabled and path.net not in ctx.heat:
            from .thermal_pdn import deposit_joule
            try:
                ctx.heat_power[path.net] = deposit_joule(ctx, model, res, path.net)
            except Exception as e:  # noqa: BLE001 - the thermal step reports the missing net
                ctx.run.log(f"dc {path.net}: Joule heat for the thermal map failed: {type(e).__name__}: {e}")
        samp = _dc_sample(ctx, model, res, path.net)
        rt = time.perf_counter() - t0
        ents = [{"net": path.net, "source_pad": src_name, "sink_pad": sink_name, "current_a": path.current_a,
                 "stage": path.stage}]
        prov = res.provenance(entities=ents, runtime_s=rt, convergence={
            "method": "single mesh (tier-1 sheet DC); V3/V4 benchmarks: P1 at h = 0.4 mm within 0.2 % of the "
                      "converged IR drop", "h_m": P["dc_h"]},
            excluded_near_terminals_m=EXCLUDE_NEAR_TERMINAL_M, reason=path.reason)
        sp = board.pad(*path.sink)
        bb = [min(board.pad(*path.source).at[0], sp.at[0]), min(board.pad(*path.source).at[1], sp.at[1]),
              max(board.pad(*path.source).at[0], sp.at[0]), max(board.pad(*path.source).at[1], sp.at[1])]
        lay_sink = model.terminals[1].layer
        rid = ctx.results.add(f"ir_drop:{path.net}", "ir_drop", drop, "V", prov, nets=[path.net],
                              location=loc(sp.at[0], sp.at[1], lay_sink, bb), source_pad=src_name,
                              sink_pad=sink_name, current_a=path.current_a)
        jl = max(samp.items(), key=lambda kv: kv[1]["J_max"]) if samp else None
        jid = None
        if jl and jl[1]["J_loc"]:
            jid = ctx.results.add(f"J_max:{path.net}", "J_max", jl[1]["J_max"], "A/m^2", dict(prov, method=prov[
                "method"] + f"; max |J| on the map grid ({ctx.grid.step * 1e3:g} mm) outside "
                f"{EXCLUDE_NEAR_TERMINAL_M * 1e3:g} mm of terminals and barrels"), nets=[path.net],
                location=loc(*jl[1]["J_loc"], jl[0]), per_layer={L: v["J_max"] for L, v in samp.items()})
        for L, v in samp.items():
            fin = np.isfinite(v["J"])
            sel = v["idx"][fin]
            Jmap[L][sel] = np.fmax(np.nan_to_num(Jmap[L][sel], nan=0.0), v["J"][fin])
            Vmap[L][sel] = -v["V"][fin]           # drop below the source pad (held at 0 V)
            netmap[L][sel] = k
        pct = 100 * drop / path.rail_v if path.rail_v else None
        row = {"net": path.net, "source": src_name, "sink": sink_name, "current_a": path.current_a,
               "ir_drop_v": drop, "rail_v": path.rail_v, "ir_drop_pct": pct, "R_path_ohm": drop / path.current_a,
               "J_max_a_per_m2": jl[1]["J_max"] if jl else None, "J_max_layer": jl[0] if jl else None,
               "J_max_location_m": jl[1]["J_loc"] if jl else None, "result_id": rid, "J_result_id": jid,
               "stage": path.stage, "reason": path.reason, "dofs": res.dofs, "runtime_s": rt}
        ctx.tables["ir_drop"].append(row)
        ctx.run.log(f"dc {path.net}: {src_name} -> {sink_name} {path.current_a:g} A: IR drop {drop * 1e3:.2f} mV"
                    + (f" ({pct:.3f} % of {path.rail_v:g} V)" if pct is not None else "")
                    + (f", J max {jl[1]['J_max'] / 1e6:.1f} A/mm^2 on {jl[0]}" if jl else "") + f" [{rt:.1f} s]")
        # ---- finding candidates ---------------------------------------------------------------
        if pct is not None:
            th = ctx.th("ir_drop_pct_of_rail")
            ctx.candidates.append({"physics": "dc", "nets": [path.net], "result_id": rid, "value": drop, "unit": "V",
                                   "ratio": pct / th["value"], "threshold": th, "metric": pct,
                                   "title": f"IR drop {drop * 1e3:.1f} mV ({pct:.2f} % of {path.rail_v:g} V) on "
                                            f"{path.net} from {src_name} to {sink_name} at {path.current_a:g} A",
                                   "location": loc(sp.at[0], sp.at[1], lay_sink, bb)})
        if jl and jl[1]["J_loc"]:
            outer = jl[0] in (names[0], names[-1])
            th = ctx.th("current_density_max_outer" if outer else "current_density_max_inner")
            cand = {"physics": "dc", "nets": [path.net], "result_id": jid, "value": jl[1]["J_max"],
                    "unit": "A/m^2", "ratio": jl[1]["J_max"] / th["value"], "threshold": th,
                    "title": f"Current density {jl[1]['J_max'] / 1e6:.0f} A/mm^2 on {path.net} (layer {jl[0]}) at "
                             f"{_xy(jl[1]['J_loc'])}, {path.current_a:g} A",
                    "location": loc(*jl[1]["J_loc"], jl[0], [jl[1]["J_loc"][0] - 2e-3, jl[1]["J_loc"][1] - 2e-3,
                                                            jl[1]["J_loc"][0] + 2e-3, jl[1]["J_loc"][1] + 2e-3])}
            cand["suggestion"] = {"text": f"Widen the {path.net} copper at {_xy(jl[1]['J_loc'])} on {jl[0]} or add "
                                          f"a parallel path on another layer: {jl[1]['J_max'] / 1e6:.0f} A/mm^2 at "
                                          f"{path.current_a:g} A against {th['value'] / 1e6:.0f} A/mm^2.",
                                  "action": "widen_copper", "before": {"value": jl[1]["J_max"], "unit": "A/m^2",
                                                                       "result_id": jid},
                                  "after": None, "improvement_pct": None}
            # a re-solve costs about the solve time: skip it for slow nets (whole-board ground planes)
            big = rt > (6.0 if ctx.profile == "smoke" else 20.0)
            if cand["ratio"] > 1 and resim_left > 0 and not big:
                resim_left -= 1
                try:
                    sug = _dc_suggestion(ctx, path, model, jl, drop, rid, jid, zt)
                    pp_rejected = None
                    if not sug.get("after") or (sug.get("improvement_pct") or 0) <= 0:
                        # the local fix does not help (or has no room): a parallel path on the adjacent layer
                        pp = None
                        try:
                            pp = _dc_parallel_path(ctx, path, model, jl, drop, rid, jid)
                        except Exception as e:  # noqa: BLE001
                            ctx.run.log(f"dc {path.net}: parallel-path re-simulation failed: {type(e).__name__}: {e}")
                        pp_rejected = pp if pp is not None and (pp.get("improvement_pct") or 0) <= 0 else None
                        if pp is not None and (pp.get("improvement_pct") or 0) > 0:
                            if sug.get("after"):
                                a = sug["after"]["value"]
                                pp["text"] += (f" (Re-simulated alternative: {sug['action'].replace('_', ' ')} at the "
                                               f"neck gives {jl[1]['J_max'] / 1e6:.0f} -> {a / 1e6:.0f} A/mm^2, not "
                                               "recommended.)")
                                pp["rejected_alternative"] = sug
                            sug = pp
                    if sug.get("after") and (sug.get("improvement_pct") or 0) <= 0:
                        a = sug["after"]["value"]
                        cand["suggestion"]["text"] += (
                            f" Re-simulated alternative: {sug['action'].replace('_', ' ')} here gives |J| "
                            f"{jl[1]['J_max'] / 1e6:.0f} -> {a / 1e6:.0f} A/mm^2 "
                            f"({-(sug.get('improvement_pct') or 0):+.0f} %, result {sug['after']['result_id']}), "
                            "so it is not recommended; "
                            "the neck needs more copper cross-section on this layer.")
                        cand["suggestion"]["rejected_alternative"] = sug
                        if pp_rejected is not None:
                            m_ = pp_rejected["modification"]["parallel_path"]
                            cand["suggestion"]["text"] += (
                                f" A parallel path was re-simulated too ({m_['area_m2'] * 1e6:.1f} mm^2 of "
                                f"{path.net} copper on {m_['layer']} over the neck, {len(m_['vias'])} stitching vias "
                                f"{m_['span_m'] * 1e3:.1f} mm apart): |J| {jl[1]['J_max'] / 1e6:.0f} -> "
                                f"{pp_rejected['after']['value'] / 1e6:.0f} A/mm^2, so the crowding is where the current "
                                f"enters {jl[0]} at the neck itself; widen the neck on {jl[0]} (more copper "
                                "cross-section there) or move the connection so the current does not pass it.")
                            cand["suggestion"]["rejected_alternatives"] = [sug, pp_rejected]
                        resim_left += 1
                    else:
                        cand["suggestion"] = sug
                except Exception as e:  # noqa: BLE001
                    import traceback
                    tbs = traceback.extract_tb(e.__traceback__)
                    tb = next((f for f in reversed(tbs) if "pcb_em_sim" in f.filename), tbs[-1])
                    ctx.run.log(f"dc {path.net}: re-simulation of the suggestion failed: {type(e).__name__}: {e} "
                                f"({tb.filename.rsplit('/', 1)[-1]}:{tb.lineno} {tb.name})")
            ctx.candidates.append(cand)
    # ---- maps -----------------------------------------------------------------------------------
    g = ctx.grid
    for L in names:
        for q, arr, unit, desc in (("J", Jmap[L], "A/m^2", "|J| of the DC solutions (max over the solved nets)"),
                                   ("V_drop", Vmap[L], "V", "IR drop below each net's source pad")):
            if not np.isfinite(arr).any():
                arr = np.where(np.isfinite(arr), arr, np.nan)
            mid = f"dc_{q}_{slug(L)}"
            mm = write_map(ctx.run.path / "maps" / f"{mid}.json", mid=mid, quantity=q, unit=unit, layer=L,
                           x0=g.x0, y0=g.y0, dx=g.step, dy=g.step, nx=g.nx, ny=g.ny, values=arr, description=desc,
                           extra={"nets": [p.net for p in paths]})
            ctx.field_maps.append({"id": mid, "layer": L, "quantity": q, "unit": unit, "file": f"maps/{mid}.json",
                                   "min": mm["min"], "max": mm["max"], "height_m": None, "description": desc,
                                   "nets": [p.net for p in paths], "provenance": {
                                       "tier": 1, "method": "2.5D multilayer DC sheet FEM, sampled on a "
                                       f"{g.step * 1e3:g} mm grid", "solver": "pcb-em-sim sheet_dc",
                                       "solver_version": __version__,
                                       "result_ids": [r["result_id"] for r in ctx.tables["ir_drop"]]}})


def _dc_parallel_path(ctx: Context, path, model, jl, drop0, rid, jid) -> dict | None:
    """A parallel path for a current-density neck: the net's copper around the hot spot (within 4 mm) copied onto
    the adjacent layer where that layer is free (other nets keep the net-class clearance), stitched to the original
    layer with 2 vias at each end of the strip (along its long axis), and the net re-solved. None if the adjacent
    layers have no room (less than 1 mm^2 of strip or no via spots at both ends)."""
    from shapely.geometry import Point
    from shapely.ops import unary_union

    from ..solvers.sheet_dc import DEFAULT_PLATING_M, ViaLink
    board = ctx.board
    names = board.copper_layer_names
    layer, (x, y), jmax = jl[0], jl[1]["J_loc"], jl[1]["J_max"]
    i = names.index(layer)
    own = board.net_geometry(layer).get(path.net)
    if own is None:
        return None
    clr = max([nc.get("clearance_m") or 0.0 for nc in board.net_classes.values()] + [0.2e-3])
    drill = 0.3e-3
    for nc in board.net_classes.values():
        if path.net in nc.get("nets", []) and nc.get("via_drill_m"):
            drill = nc["via_drill_m"]
    disc = Point(x, y).buffer(4e-3)
    src = own.intersection(disc)
    outline = board.outline_polygon().buffer(-0.3e-3)
    holes = unary_union([Point(*hh.at).buffer(hh.diameter / 2 + clr) for hh in getattr(board, "holes", [])
                         if math.dist(hh.at, (x, y)) < 6e-3]) if getattr(board, "holes", None) else None
    best = None
    why = []
    # the adjacent layers first, then the others (the stitching vias pass the layers between with antipads)
    for j in sorted((k for k in range(len(names)) if k != i), key=lambda k: (abs(k - i), k)):
        A = names[j]
        geoA = board.net_geometry(A)
        others = unary_union([g for n, g in geoA.items() if n != path.net and g is not None and not g.is_empty])
        strip = src.difference(others.buffer(clr)) if not others.is_empty else src
        strip = strip.intersection(outline)
        if holes is not None and not holes.is_empty:
            strip = strip.difference(holes)
        strip = strip.buffer(-0.1e-3, quad_segs=4).buffer(0.1e-3, quad_segs=4)    # no slivers
        parts = [q for q in getattr(strip, "geoms", [strip]) if not q.is_empty]
        if not parts:
            continue
        hot = Point(x, y)
        part = min(parts, key=lambda q: q.distance(hot))
        if part.distance(hot) > 0.5e-3 or part.area < 1e-6:
            why.append(f"{A}: no free copper at the neck")
            continue
        # vias: 2 at each end of the strip's long axis, inside both the strip and the original copper
        inner = part.intersection(own).buffer(-(drill / 2 + 0.15e-3))
        if inner.is_empty:
            why.append(f"{A}: no via room")
            continue
        pts = np.array(part.exterior.coords) if hasattr(part, "exterior") else np.array(part.convex_hull.exterior.coords)
        c = pts.mean(axis=0)
        u = np.linalg.svd(pts - c, full_matrices=False)[2][0]
        cand = []
        b = inner.bounds
        for xx in np.arange(b[0], b[2], 0.25e-3):
            for yy in np.arange(b[1], b[3], 0.25e-3):
                if inner.contains(Point(xx, yy)):
                    cand.append((float((np.array([xx, yy]) - c) @ u), xx, yy))
        existing = [(v.x, v.y) for v in model.vias]
        cand = [q for q in cand if all(math.dist(q[1:], e) > 0.7e-3 for e in existing)]
        if len(cand) < 4:
            why.append(f"{A}: {len(cand)} via spots")
            continue
        cand.sort()
        vias = []
        for end in (cand, cand[::-1]):
            for q in end:
                if all(math.dist(q[1:], v) >= 0.8e-3 for v in vias) and len([v for v in vias]) < (2 if end is cand
                                                                                                  else 4):
                    vias.append(q[1:])
        if len(vias) < 4:
            why.append(f"{A}: {len(vias)} spaced vias")
            continue
        span = abs(cand[-1][0] - cand[0][0])
        if span < 1.5e-3:
            why.append(f"{A}: span {span * 1e3:.1f} mm")
            continue
        own_A = geoA.get(path.net)
        added = part.difference(own_A).area if own_A is not None else part.area
        sc = (-abs(j - i), part.area)
        if best is None or sc > best[0]:
            best = (sc, A, part, vias, span, added)
    if best is None:
        ctx.run.log(f"dc {path.net}: no parallel path ({'; '.join(why) or 'no other layer'})")
        return None
    _, A, part, vias, span, added = best
    extra_vias = [ViaLink(vx, vy, drill, [layer, A], DEFAULT_PLATING_M, name=f"pp_via{k}")
                  for k, (vx, vy) in enumerate(vias)]
    t0 = time.perf_counter()
    model2, res2, _ = _dc_solve(board, path.net, path.source, path.sink, path.current_a, ctx.P["dc_h"],
                                extra_vias=extra_vias, extra_copper={A: part})
    src_name, sink_name = f"{path.source[0]}.{path.source[1]}", f"{path.sink[0]}.{path.sink[1]}"
    drop2 = res2.ir_drop(src_name)[sink_name]
    samp2 = _dc_sample(ctx, model2, res2, path.net)
    near = []
    if layer in samp2:
        pts2 = ctx.grid.pts[samp2[layer]["idx"]]
        dd = np.hypot(pts2[:, 0] - x, pts2[:, 1] - y)
        near = list(np.flatnonzero((dd < 1.0e-3) & samp2[layer]["ok"]))
    j_after = float(np.nanmax(samp2[layer]["J"][near])) if near else samp2.get(layer, {}).get("J_max", jmax)
    jl2 = max(samp2.items(), key=lambda kv: kv[1]["J_max"])
    rt = time.perf_counter() - t0
    desc = {"parallel_path": {"layer": A, "from_layer": layer, "area_m2": part.area, "added_m2": added, "span_m": span,
                              "vias": [{"x": vx, "y": vy, "drill_m": drill, "layers": [layer, A]} for vx, vy in vias],
                              "polygon_bounds_m": list(part.bounds)}}
    prov = res2.provenance(entities=[{"net": path.net, "modification": desc, "of_result": jid}], runtime_s=rt,
                           convergence={"method": "single mesh (as the before value)", "h_m": ctx.P["dc_h"]},
                           modified_geometry=desc)
    aid = ctx.results.add(f"J_max:{path.net}:after_parallel_path", "J_max", j_after, "A/m^2",
                          dict(prov, method=prov["method"] + "; re-simulated with a parallel copper path on " + A
                               + "; max |J| within 1 mm of the original hot spot"), nets=[path.net],
                          location=loc(x, y, layer), overall_max_after=jl2[1]["J_max"],
                          overall_max_layer_after=jl2[0], scenario="after")
    did = ctx.results.add(f"ir_drop:{path.net}:after_parallel_path", "ir_drop", drop2, "V", prov, nets=[path.net],
                          location=loc(*board.pad(*path.sink).at, model2.terminals[1].layer), scenario="after")
    imp = 100 * (jmax - j_after) / jmax
    b = part.bounds
    text = (f"Add a parallel {path.net} path on {A} over the {jmax / 1e6:.0f} A/mm^2 neck at {_xy((x, y))} on "
            f"{layer}: {part.area * 1e6:.1f} mm^2 of {path.net} copper on {A} ({added * 1e6:.1f} mm^2 of it new) over ({b[0] * 1e3:.1f}..{b[2] * 1e3:.1f}, "
            f"{b[1] * 1e3:.1f}..{b[3] * 1e3:.1f}) mm where {A} is free ({clr * 1e3:.2f} mm clearance to the other "
            f"nets), stitched with {len(vias)} vias ({drill * 1e3:.2f} mm drill) at both ends "
            f"{span * 1e3:.1f} mm apart: " + ", ".join(_xy(v) for v in vias) + ". Re-simulated: |J| within 1 mm "
            f"of the hot spot {jmax / 1e6:.0f} -> {j_after / 1e6:.0f} A/mm^2 "
            + (f"({imp:.0f} % lower)" if imp > 0 else f"({-imp:.0f} % higher)")
            + f", IR drop {drop0 * 1e3:.2f} -> {drop2 * 1e3:.2f} mV.")
    ctx.run.log(f"dc {path.net}: parallel path on {A}: J {jmax / 1e6:.0f} -> {j_after / 1e6:.0f} A/mm^2 [{rt:.1f} s]")
    return {"text": text, "action": "parallel_path", "before": {"value": jmax, "unit": "A/m^2", "result_id": jid},
            "after": {"value": j_after, "unit": "A/m^2", "result_id": aid}, "improvement_pct": imp,
            "also": {"ir_drop_before": {"value": drop0, "unit": "V", "result_id": rid},
                     "ir_drop_after": {"value": drop2, "unit": "V", "result_id": did}},
            "modification": desc}


def _dc_suggestion(ctx: Context, path, model, jl, drop0, rid, jid, zt) -> dict:
    """Widen the track at the current-density hot spot (or add stitching vias when the hot spot is in a pour or a
    via field) and re-solve the net."""
    from shapely.geometry import LineString, Point

    from ..solvers.sheet_dc import DEFAULT_PLATING_M, ViaLink
    board = ctx.board
    layer, (x, y), jmax = jl[0], jl[1]["J_loc"], jl[1]["J_max"]
    outer = layer in (board.copper_layer_names[0], board.copper_layer_names[-1])
    jlim = ctx.th("current_density_max_outer" if outer else "current_density_max_inner")["value"]
    best = None
    for t in board.tracks_of_net(path.net):
        try:
            if board.layer(t.layer).name != layer or hasattr(t, "mid"):
                continue
        except KeyError:
            continue
        d = LineString([t.start, t.end]).distance(Point(x, y))
        if d <= t.width / 2 + 0.3e-3 and (best is None or d < best[0]):
            best = (d, t)
    extra_copper, extra_vias = None, []
    if best is not None:
        t = best[1]
        w2 = min(max(t.width * jmax / jlim * 1.2, t.width + 0.2e-3), max(3 * t.width, t.width + 1.0e-3))
        w2 = math.ceil(w2 * 1e4) / 1e4
        seg = LineString([t.start, t.end]).buffer(w2 / 2)
        others = [g for n, g in board.net_geometry(layer).items() if n and n != path.net and g is not None]
        conflict = [n for n, g in board.net_geometry(layer).items() if n and n != path.net and g is not None
                    and g.distance(seg) < 0.2e-3]
        del others
        extra_copper = {layer: seg}
        action = "widen_track"
        text = (f"Widen the {path.net} track on {layer} from {_xy(t.start)} to {_xy(t.end)} from "
                f"{t.width * 1e3:.2f} mm to {w2 * 1e3:.2f} mm (the {jmax / 1e6:.0f} A/mm^2 hot spot is on it)"
                + (f"; check the clearance to {', '.join(conflict[:3])} (closer than 0.2 mm after widening)"
                   if conflict else "") + ".")
        desc = {"track": {"layer": layer, "start": list(t.start), "end": list(t.end), "width_m": t.width},
                "new_width_m": w2}
    fill = None
    if best is None:
        # pour neck: fill the free board area within 1.5 mm of the hot spot (other nets keep the class clearance)
        from shapely.ops import unary_union
        clr = max([nc.get("clearance_m") or 0.0 for nc in board.net_classes.values()] + [0.2e-3])
        geo = board.net_geometry(layer)
        others = unary_union([g for n, g in geo.items() if n != path.net and g is not None and not g.is_empty])
        disc = Point(x, y).buffer(1.5e-3)
        free = disc.difference(others.buffer(clr)).intersection(board.outline_polygon().buffer(-0.3e-3))
        own = geo.get(path.net)
        if own is not None:
            free = free.difference(own)
            # keep only the parts touching the net's copper (a fill must connect)
            parts = getattr(free, "geoms", [free])
            free = unary_union([q for q in parts if q.distance(own) < 1e-6])
        # morphological opening (50 um): drops slivers and knife-edge contacts with pads and holes, on which
        # gmsh's 2D front fails or stalls (MPPT /DC/DC/SHUNT_DCDC_P on Bottom)
        free = free.buffer(-0.05e-3, quad_segs=4).buffer(0.05e-3, quad_segs=4) if not free.is_empty else free
        if not free.is_empty and free.area > 0.3e-6:
            fill = free
    if best is None and fill is not None:
        extra_copper = {layer: fill}
        action = "fill_copper"
        text = (f"Widen the {path.net} copper around the {jmax / 1e6:.0f} A/mm^2 neck at {_xy((x, y))} on {layer}: "
                f"fill the free area within 1.5 mm ({fill.area * 1e6:.1f} mm^2 of extra copper, the other nets keep "
                f"{clr * 1e3:.2f} mm clearance) - e.g. move the zone outline / remove the thermal-relief spokes there.")
        desc = {"fill": {"layer": layer, "area_m2": fill.area, "centre": [x, y], "radius_m": 1.5e-3}}
    elif best is None:
        drill = 0.3e-3
        for nc in board.net_classes.values():
            if path.net in nc.get("nets", []) and nc.get("via_drill_m"):
                drill = nc["via_drill_m"]
        geoms = {L.name: L.geometry for L in model.layers}
        shrunk = {n: g.buffer(-drill) for n, g in geoms.items()}
        existing = [(v.x, v.y) for v in model.vias]
        added = []
        for r in (0.8e-3, 1.2e-3, 1.6e-3, 2.0e-3, 2.5e-3):
            for k in range(12):
                a = 2 * math.pi * k / 12 + (r * 1e3) * 0.3
                p = Point(x + r * math.cos(a), y + r * math.sin(a))
                if any(math.dist((p.x, p.y), e) < 0.7e-3 for e in existing + [(q[0], q[1]) for q in added]):
                    continue
                ls = [n for n, g in shrunk.items() if g.covers(p)]
                if len(ls) >= 2 and layer in ls:
                    extra_vias.append(ViaLink(p.x, p.y, drill, ls, DEFAULT_PLATING_M, name=f"added_via{len(added)}"))
                    added.append((p.x, p.y, ls))
                if len(added) >= 4:
                    break
            if len(added) >= 4:
                break
        if not added:
            return {"text": f"Reduce the current density at {_xy((x, y))} on {layer}: the copper there is a "
                            f"{jmax / 1e6:.0f} A/mm^2 neck of {path.net}; widen it or add a parallel path on "
                            "another layer (not re-simulated: no room for stitching vias on two layers).",
                    "action": "widen_copper", "before": {"value": jmax, "unit": "A/m^2", "result_id": jid},
                    "after": None, "improvement_pct": None}
        action = "add_vias"
        text = (f"Add {len(added)} stitching vias ({drill * 1e3:.2f} mm drill) on {path.net} around {_xy((x, y))} "
                f"between {', '.join(sorted(set(sum((a[2] for a in added), []))))}, next to the "
                f"{jmax / 1e6:.0f} A/mm^2 hot spot on {layer}.")
        desc = {"vias": [{"x": a[0], "y": a[1], "drill_m": drill, "layers": a[2]} for a in added]}
    t0 = time.perf_counter()
    model2, res2, _ = _dc_solve(board, path.net, path.source, path.sink, path.current_a, ctx.P["dc_h"],
                                extra_vias=extra_vias, extra_copper=extra_copper)
    src_name, sink_name = f"{path.source[0]}.{path.source[1]}", f"{path.sink[0]}.{path.sink[1]}"
    drop2 = res2.ir_drop(src_name)[sink_name]
    samp2 = _dc_sample(ctx, model2, res2, path.net)
    j2 = samp2.get(layer, {}).get("J_max", 0.0)
    jl2 = max(samp2.items(), key=lambda kv: kv[1]["J_max"])
    rt = time.perf_counter() - t0
    ents = [{"net": path.net, "modification": desc, "of_result": jid}]
    prov = res2.provenance(entities=ents, runtime_s=rt, convergence={"method": "single mesh (as the before value)",
                                                                     "h_m": ctx.P["dc_h"]},
                           modified_geometry=desc)
    # the after value: J max at the same place (the hot spot) and the new overall max
    near = []
    if layer in samp2:
        pts2 = ctx.grid.pts[samp2[layer]["idx"]]
        dd = np.hypot(pts2[:, 0] - x, pts2[:, 1] - y)
        near = list(np.flatnonzero((dd < 1.0e-3) & samp2[layer]["ok"]))
    jloc_after = float(np.nanmax(samp2[layer]["J"][near])) if near else j2
    aid = ctx.results.add(f"J_max:{path.net}:after_{action}", "J_max", jloc_after, "A/m^2",
                          dict(prov, method=prov["method"] + "; re-simulated with the suggested change; max |J| within "
                               "1 mm of the original hot spot"), nets=[path.net],
                          location=loc(x, y, layer), overall_max_after=jl2[1]["J_max"],
                          overall_max_layer_after=jl2[0], scenario="after")
    did = ctx.results.add(f"ir_drop:{path.net}:after_{action}", "ir_drop", drop2, "V", prov, nets=[path.net],
                          location=loc(*board.pad(*path.sink).at, model2.terminals[1].layer), scenario="after")
    imp = 100 * (jmax - jloc_after) / jmax
    verdict = f"({imp:.0f} % lower)" if imp > 0 else f"({-imp:.0f} % higher)"
    return {"text": text + f" Re-simulated: |J| within 1 mm of the hot spot {jmax / 1e6:.0f} -> "
                           f"{jloc_after / 1e6:.0f} A/mm^2 {verdict}, IR drop {drop0 * 1e3:.2f} -> "
                           f"{drop2 * 1e3:.2f} mV.",
            "action": action, "before": {"value": jmax, "unit": "A/m^2", "result_id": jid},
            "after": {"value": jloc_after, "unit": "A/m^2", "result_id": aid},
            "improvement_pct": imp, "also": {"ir_drop_before": {"value": drop0, "unit": "V", "result_id": rid},
                                             "ir_drop_after": {"value": drop2, "unit": "V", "result_id": did}},
            "modification": desc}


# =============================================================================================
# loops: tier-1 PEEC per hot loop, Biot-Savart |H| map
# =============================================================================================
def selected_loops(ctx: Context) -> list[LoopSpec]:
    mode = ctx.P["loops"]
    return [lp for lp in ctx.rec.loops if mode == "all" or lp.kind == "commutation"]


#: gate-drive loops: explicit fine PEEC grids (coarse, fine) in a tight window; their 0.25 mm traces open in
#: the default 0.2-1 mm grid (measured on the MPPT LM5107 high-side loop: open at 0.35 mm cells, 18.95 nH at
#: 0.25 mm in both a 30 mm and the tight window)
GATE_GRIDS_M = ((0.1e-3, 0.3e-3), (0.08e-3, 0.25e-3))


def gate_window(board, lp: LoopSpec, margin: float = 1.5e-3) -> tuple[float, float, float, float]:
    """Tight PEEC window of a gate-drive loop: its pads plus each pad's small copper island (traces and the vias
    that take it to a plane; islands larger than 20 mm, i.e. pours and planes, are not followed) plus margin."""
    from shapely.geometry import Point
    from ..solvers.sheet_dc import _board_layer_names
    xs, ys = [], []
    for ref, *pads in [lp.port] + list(lp.shorts):
        for n in pads:
            p = board.pad(ref, n)
            xs.append(p.at[0])
            ys.append(p.at[1])
            for lay in _board_layer_names(board, p.layers):
                g = board.net_geometry(lay).get(p.net)
                if g is None or g.is_empty:
                    continue
                for part in getattr(g, "geoms", [g]):
                    if part.distance(Point(p.at)) < 0.05e-3:
                        b = part.bounds
                        if max(b[2] - b[0], b[3] - b[1]) < 20e-3:
                            xs += [b[0], b[2]]
                            ys += [b[1], b[3]]
    return (min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin)


def run_loop(ctx: Context, lp: LoopSpec) -> dict:
    from ..solvers.peec_board import GridSpec, HotLoop, analyse_loop
    if lp.kind == "gate_drive":
        from ..solvers import peec_board as PB
        loop = HotLoop(lp.name, tuple(lp.port), [tuple(s) for s in lp.shorts], window=gate_window(ctx.board, lp))
        old = PB.CUT_CELLS
        PB.CUT_CELLS = True          # partial cells keep diagonal 0.25-0.3 mm traces connected
        try:
            out = analyse_loop(ctx.board, loop, [0.0, 1e6], profile=ctx.P["loop_profile"], map_height=1e-3,
                               map_n=41, maps_dir=ctx.run.path / "maps",
                               grids=[GridSpec(a, b) for a, b in GATE_GRIDS_M], max_filaments=16000)
        finally:
            PB.CUT_CELLS = old
        out["provenance"]["gate_loop_grid"] = (
            "gate-drive loop: tight window (pads + their trace islands + 1.5 mm), explicit cell grids "
            + ", ".join(f"{a * 1e3:g}-{b * 1e3:g} mm" for a, b in GATE_GRIDS_M) + ", cut cells (a cell 25 % "
            "copper carries a node). Cut cells read 3-6 % lower L than centre sampling (MPPT high-side gate loop: "
            "17.8 vs 18.9 nH); the default 0.2-1 mm grid and the tier-2 0.4 mm hex grid open these traces.")
        out["assumptions"].append({"field": f"loop[{lp.name}].grid", "value": "0.25 mm cut-cell grid", "unit": "",
                                   "category": "solver", "reason": out["provenance"]["gate_loop_grid"]})
        ctx.loop_out[lp.name] = out
        return out
    loop = HotLoop(lp.name, tuple(lp.port), [tuple(s) for s in lp.shorts])
    out = analyse_loop(ctx.board, loop, [0.0, 1e6], profile=ctx.P["loop_profile"], map_height=1e-3, map_n=41,
                       maps_dir=ctx.run.path / "maps")
    ctx.loop_out[lp.name] = out
    return out


_WORKER_BOARDS: dict = {}


def _worker_board(board_path: str, stackup):
    from ..board import load_board
    key = (str(board_path), str(stackup) if stackup else None)
    if key not in _WORKER_BOARDS:
        _WORKER_BOARDS[key] = load_board(board_path, stackup=stackup)
    return _WORKER_BOARDS[key]


def loop_job(board_path: str, stackup, profile: str, run_path: str, lp: LoopSpec) -> dict:
    """Worker-process tier-1 PEEC of one hot loop (the board is loaded once per worker). Returns the
    :func:`run_loop` output without the PEEC model/result objects (``n_filaments`` instead)."""
    from types import SimpleNamespace
    wctx = SimpleNamespace(board=_worker_board(board_path, stackup), P=PROFILES[profile],
                           run=SimpleNamespace(path=Path(run_path)), loop_out={})
    out = run_loop(wctx, lp)
    out["n_filaments"] = out["model"].n_filaments
    out.pop("model", None)
    out.pop("result", None)
    return out


def start_loops(ctx: Context) -> None:
    """Submit the commutation-loop PEEC solves to the worker pool (before the 2D jobs, so they start at once and
    run alongside the DC step). Gate-drive loops (16k filaments, about 4 GB dense) stay in the main process."""
    if ctx.pool is None or ctx.board_src is None:
        return
    for lp in selected_loops(ctx):
        if lp.kind == "commutation":
            ctx.loop_futures[lp.name] = ctx.pool.submit(loop_job, str(ctx.board_src[0]), ctx.board_src[1],
                                                        ctx.profile, str(ctx.run.path), lp)


def step_loops(ctx: Context) -> None:
    board = ctx.board
    top = board.copper_layer_names[0]
    for lp in selected_loops(ctx):
        t0 = time.perf_counter()
        try:
            fut = ctx.loop_futures.pop(lp.name, None)
            if fut is not None:
                out = fut.result()
                ctx.loop_out[lp.name] = out
            else:
                out = run_loop(ctx, lp)
        except Exception as e:  # noqa: BLE001
            ctx.run.log(f"loop {lp.name}: PEEC failed: {type(e).__name__}: {e}")
            why = str(e)
            if "open" in why:
                why += (" - the tier-1 cell grid (0.2-1 mm cells) does not resolve the loop's narrow traces; "
                        "refine the region (tier 2) or export it for COMSOL/Maxwell")
            ctx.tables["loop_inductance"].append({
                "loop": lp.name, "kind": lp.kind, "stage": lp.stage, "description": lp.description,
                "port": list(lp.port), "shorts": [list(s) for s in lp.shorts], "nets": lp.nets, "status": "not analysed",
                "reason": why, "location": loc((lp.bbox_m[0] + lp.bbox_m[2]) / 2, (lp.bbox_m[1] + lp.bbox_m[3]) / 2,
                                               top, lp.bbox_m), "result_id": None})
            ctx.assumptions.append({"field": f"loop[{lp.name}]", "value": "not analysed", "unit": "",
                                    "reason": why, "category": "solver"})
            continue
        rt = out["provenance"].get("runtime_s") if fut is not None else time.perf_counter() - t0
        for a in out["assumptions"]:
            if not any(x["field"] == a["field"] for x in ctx.assumptions):
                ctx.assumptions.append(dict(a, category=a.get("category", "solver")))
        prov = out["provenance"]
        cx, cy = (lp.bbox_m[0] + lp.bbox_m[2]) / 2, (lp.bbox_m[1] + lp.bbox_m[3]) / 2
        L0, L1 = out["L_h"]
        R0 = out["R_ohm"][0]
        location = loc(cx, cy, top, lp.bbox_m)
        common = {"loop": {"name": lp.name, "kind": lp.kind, "port": list(lp.port),
                           "shorts": [list(s) for s in lp.shorts]}}
        id_dc = ctx.results.add(f"loop_L:{lp.name}:dc", "loop_L", L0, "H", dict(prov, frequency_hz=0.0),
                                nets=lp.nets, location=location, frequency_hz=0.0, **common)
        id_hf = ctx.results.add(f"loop_L:{lp.name}:1MHz", "loop_L", L1, "H", dict(prov, frequency_hz=1e6),
                                nets=lp.nets, location=location, frequency_hz=1e6, **common)
        id_r = ctx.results.add(f"loop_R:{lp.name}:dc", "loop_R", R0, "ohm", dict(prov, frequency_hz=0.0),
                               nets=lp.nets, location=location, **common)
        mp = out.get("map")
        h_id = None
        Hpk = None
        if mp and mp.get("file"):
            Hpk = mp["max"] * lp.current_a
            px, py = mp["peak_location_m"][:2]
            h_id = ctx.results.add(f"H_peak:{lp.name}", "H_peak", Hpk, "A/m", dict(
                prov, frequency_hz=mp["frequency_hz"], method="Biot-Savart field of the tier-1 PEEC filament "
                "currents (peak phasor) at %g mm above the top copper, scaled to the stage current %g A" % (
                    mp["height_m"] * 1e3, lp.current_a)), nets=lp.nets, location=loc(px, py, top, lp.bbox_m),
                height_m=mp["height_m"], per_ampere=mp["max"], current_a=lp.current_a)
            _h_map(ctx, lp, mp, top)
        ov_id = None
        ov = None
        if lp.t_rise_s and lp.rail_v:
            ov = L1 * lp.current_a / lp.t_rise_s
            ov_id = ctx.results.add(f"V_overshoot:{lp.name}", "V_overshoot", ov, "V", provenance(
                0, "closed form L di/dt with L = the tier-1 loop L at 1 MHz and di/dt = I / t_rise",
                boundary_conditions="n/a (closed form)", entities=[{"loop": lp.name, "L_result": id_hf,
                                                                  "current_a": lp.current_a,
                                                                  "t_rise_s": lp.t_rise_s}]),
                nets=lp.nets, location=location)
        conv = prov.get("convergence") or {}
        row = {"loop": lp.name, "kind": lp.kind, "stage": lp.stage, "description": lp.description, "status": "ok",
               "port": list(lp.port), "shorts": [list(s) for s in lp.shorts], "nets": lp.nets,
               "L_dc_h": L0, "L_1MHz_h": L1, "R_dc_ohm": R0, "H_peak_a_per_m": Hpk, "H_height_m": 1e-3,
               "current_a": lp.current_a, "t_rise_s": lp.t_rise_s, "V_overshoot_v": ov, "rail_v": lp.rail_v,
               "location": location, "result_id": id_hf, "result_id_dc": id_dc, "result_id_R": id_r,
               "result_id_H": h_id, "result_id_overshoot": ov_id, "error_estimate_pct": conv.get(
                   "error_estimate_pct"), "filaments": out["n_filaments"] if "n_filaments" in out else out["model"].n_filaments,
               "runtime_s": rt}
        ctx.tables["loop_inductance"].append(row)
        ctx.run.log(f"loop {lp.name}: L {L0 * 1e9:.2f} nH (DC) / {L1 * 1e9:.2f} nH (1 MHz), R {R0 * 1e3:.2f} mOhm"
                    + (f", |H| peak {Hpk:.0f} A/m at {lp.current_a:g} A" if Hpk else "") + f" [{rt:.1f} s]")
        th = ctx.th("loop_L_max" if lp.kind == "commutation" else "gate_loop_L_max")
        sug = _loop_suggestion(ctx, lp, L1, id_hf)
        lc = {"physics": "loops", "nets": lp.nets, "result_id": id_hf, "value": L1, "unit": "H",
              "ratio": L1 / th["value"], "threshold": th, "location": location,
              "title": f"{'Commutation' if lp.kind == 'commutation' else 'Gate-drive'} loop "
                       f"{lp.description}: {L1 * 1e9:.2f} nH at 1 MHz ({L0 * 1e9:.2f} nH DC)",
              "suggestion": sug, "loop": lp.name, "loop_L": True, "loop_kind": lp.kind}
        ctx.candidates.append(lc)
        if ov is not None:
            th = ctx.th("overshoot_pct_of_rail")
            pct = 100 * ov / lp.rail_v
            osug = dict(sug, text=(f"The overshoot is L di/dt = {L1 * 1e9:.2f} nH x {lp.current_a:g} A / "
                                   f"{lp.t_rise_s * 1e9:.0f} ns, so it falls in proportion to the loop inductance "
                                   f"(about {L1 * 1e9 * th['value'] / pct:.2f} nH meets {th['value']:g} % of "
                                   f"{lp.rail_v:g} V). " + sug["text"]),
                        before={"value": ov, "unit": "V", "result_id": ov_id})
            oc = {"physics": "loops", "nets": lp.nets, "result_id": ov_id, "value": ov,
                  "unit": "V", "ratio": pct / th["value"], "threshold": th, "metric": pct,
                  "location": location, "loop": lp.name, "suggestion": osug, "loop_kind": lp.kind,
                  "overshoot": {"L_h": L1, "current_a": lp.current_a, "t_rise_s": lp.t_rise_s, "rail_v": lp.rail_v},
                  "title": f"Switch-node overshoot estimate {ov:.1f} V ({pct:.1f} % of "
                           f"{lp.rail_v:g} V) for loop {lp.name} (L di/dt, {lp.current_a:g} A in "
                           f"{lp.t_rise_s * 1e9:.0f} ns)"}
            lc["_peer"] = oc
            ctx.candidates.append(oc)


def _h_map(ctx: Context, lp: LoopSpec, mp: dict, layer: str) -> None:
    import csv
    rows = list(csv.reader(open(mp["file"])))
    hdr = rows[0]
    data = np.array([[float(v) for v in r] for r in rows[1:]])
    nx, ny = mp["n"]
    cols = {h: i for i, h in enumerate(hdr)}
    mag2 = sum(data[:, cols[c]] ** 2 for c in ("Hx", "Hy", "Hz"))
    if "Hx_im" in cols:
        mag2 = mag2 + sum(data[:, cols[c]] ** 2 for c in ("Hx_im", "Hy_im", "Hz_im"))
    mag = np.sqrt(mag2) * lp.current_a
    xs, ys = np.unique(data[:, 0]), np.unique(data[:, 1])
    mid = f"H_{slug(lp.name)}"
    mm = write_map(ctx.run.path / "maps" / f"{mid}.json", mid=mid, quantity="H", unit="A/m", layer=layer,
                   x0=float(xs[0]), y0=float(ys[0]), dx=float(xs[1] - xs[0]), dy=float(ys[1] - ys[0]), nx=nx, ny=ny,
                   values=mag, height_m=mp["height_m"], description=f"|H| (peak phasor at {mp['frequency_hz']:g} Hz) "
                   f"{mp['height_m'] * 1e3:g} mm above the top copper, loop {lp.name} at {lp.current_a:g} A",
                   extra={"loop": lp.name, "csv": str(mp["file"]).split("/maps/")[-1]})
    ctx.field_maps.append({"id": mid, "layer": layer, "quantity": "H", "unit": "A/m", "file": f"maps/{mid}.json",
                           "min": mm["min"], "max": mm["max"], "height_m": mp["height_m"], "loop": lp.name,
                           "csv": "maps/" + str(mp["file"]).split("/maps/")[-1],
                           "description": f"|H| {mp['height_m'] * 1e3:g} mm above {layer} (loop {lp.name})",
                           "provenance": {"tier": 1, "method": "Biot-Savart of the PEEC filament currents",
                                          "solver": "pcb-em-sim PEEC + biot_savart", "solver_version": __version__,
                                          "frequency_hz": mp["frequency_hz"]}})


def _ref_prefix_any(ref: str) -> str:
    from .recognize import _ref_prefix
    return _ref_prefix(ref)


def _is_layer(board, name) -> bool:
    try:
        board.layer(name)
        return True
    except KeyError:
        return False


def _loop_suggestion(ctx: Context, lp: LoopSpec, L1: float, rid: str) -> dict:
    """Name the capacitor and the switch pads of the loop and how far apart they are; the improvement comes
    from re-running the PEEC with the capacitor moved (see :func:`resim_loop_move`)."""
    board = ctx.board
    ref, a, b = lp.port
    pa, pb = board.pad(ref, a), board.pad(ref, b)
    s0 = board.pad(*lp.shorts[0][:2])
    sl = board.pad(lp.shorts[-1][0], lp.shorts[-1][2])
    d1 = math.dist(pa.at, s0.at)
    d2 = math.dist(pb.at, sl.at)
    if lp.kind == "commutation":
        text = (f"Shrink the commutation loop: {ref} pad {a} is {d1 * 1e3:.1f} mm from {s0.footprint}.{s0.number} "
                f"and pad {b} {d2 * 1e3:.1f} mm from {sl.footprint}.{sl.number}; place {ref} (or an extra 100 nF "
                f"0603/0805 in parallel) directly across the switch pads and return its ground through "
                f"{'4 vias' if lp.kind == 'commutation' else 'vias'} into the adjacent plane.")
    else:
        fet = lp.shorts[-1][0]
        drive = [n for n in lp.nets[:2] if n in ctx.rec.nets]
        from shapely.geometry import LineString, box as _box
        W = _box(*gate_window(board, lp))
        ln = sum(LineString([t.start, t.end]).intersection(W).length for n in drive for t in board.tracks_of_net(n)
                 if hasattr(t, "end") and not hasattr(t, "mid"))
        ret = lp.nets[2] if len(lp.nets) > 2 else "the source net"
        gpad = board.pad(fet, lp.shorts[-1][1])
        dg = math.dist(pa.at, gpad.at)
        text = (f"Shorten the gate-drive loop of {fet} ({L1 * 1e9:.1f} nH at 1 MHz): the drive path "
                f"{lp.port[0]}.{lp.port[1]} -> {' -> '.join(s_[0] for s_ in lp.shorts)} runs on {ln * 1e3:.0f} mm of "
                f"track ({', '.join(drive)}) for a {dg * 1e3:.1f} mm straight distance, and its return to "
                f"{lp.port[0]}.{lp.port[2]} is on {ret}. Route the return as a trace directly alongside the drive "
                f"trace (or under it on the adjacent layer) from the {fet} source pin to the driver, and move the "
                f"gate resistor next to the {fet} gate pin; the loop L scales with the enclosed area.")
    return {"text": text, "action": "shrink_loop", "before": {"value": L1, "unit": "H", "result_id": rid},
            "after": None, "improvement_pct": None, "distances_m": [d1, d2]}


def resim_loop_move(ctx: Context, lp: LoopSpec, cand: dict) -> bool:
    """Re-run the PEEC with the loop's capacitor moved towards the switches (pads translated, the copper under
    the old pads kept as the pour); updates the candidate's suggestion with the after value."""
    import copy

    from shapely.geometry import Polygon

    from ..solvers.peec_board import HotLoop, analyse_loop
    from ..solvers.sheet_dc import _board_layer_names
    board = ctx.board
    ref, a, b = lp.port
    fp = board.footprint(ref)
    pa, pb = board.pad(ref, a), board.pad(ref, b)
    s0 = board.pad(*lp.shorts[0][:2])
    sl = board.pad(lp.shorts[-1][0], lp.shorts[-1][2])
    cap_c = ((pa.at[0] + pb.at[0]) / 2, (pa.at[1] + pb.at[1]) / 2)
    tgt = ((s0.at[0] + sl.at[0]) / 2, (s0.at[1] + sl.at[1]) / 2)
    d = math.dist(cap_c, tgt)
    if d < 1.5e-3:
        note = (f" ({ref} already sits {d * 1e3:.1f} mm from the switch pads, so moving it gains little: the "
                f"remaining inductance is in the return path; add ground vias right at the {ref} and switch "
                f"ground pads into the plane.)")
        cand["suggestion"]["text"] += note
        if cand.get("_peer"):
            cand["_peer"]["suggestion"]["text"] += note
        return False
    layer = board.copper_layer_names[-1] if fp.side == "bottom" else board.copper_layer_names[0]
    geo = board.net_geometry(layer)
    clr = 0.2e-3
    for nc in board.net_classes.values():
        clr = max(clr, nc.get("clearance_m") or 0.0)
    # obstacles: pads of other footprints and tracks of other nets on that layer. Small passives (2-pad R/C/L/FB)
    # and tracks that are not on the loop's nets can be relocated (e.g. a feedback divider between the input
    # capacitor and the IC); IC pads and copper of the loop's nets other than the moved pad's own net block.
    from shapely.geometry import LineString
    from shapely.strtree import STRtree
    loop_nets = set(lp.nets) | {pa.net, pb.net}
    other_loop_nets = {n for l_ in ctx.rec.loops for n in l_.nets} - loop_nets   # e.g. a gate resistor's nets
    obst = []                                    # (polygon, net, owner, relocatable)
    for f in board.footprints:
        if f.ref == ref:
            continue
        nets_f = {q.net for q in f.pads if q.net}
        small = (_ref_prefix_any(f.ref) in ("R", "C", "L", "FB") and len([q for q in f.pads if q.net]) <= 2
                 and not (nets_f & (loop_nets | other_loop_nets)))
        for p in f.pads:
            if len(p.outline) >= 3 and layer in _board_layer_names(board, p.layers):
                obst.append((Polygon(p.outline), p.net, f.ref, small))
    for t in board.tracks:
        if t.net not in (pa.net, pb.net) and _is_layer(board, t.layer) and board.layer(t.layer).name == layer:
            obst.append((LineString([t.start, t.end]).buffer(t.width / 2), t.net, f"track {t.net}",
                         t.net not in loop_nets and t.net not in other_loop_nets))
    tree = STRtree([o[0] for o in obst]) if obst else None
    best = None
    for frac in (0.7, 0.6, 0.5, 0.4, 0.3, 0.2):
        dx, dy = (tgt[0] - cap_c[0]) * frac, (tgt[1] - cap_c[1]) * frac
        polys = []
        for p in (pa, pb):
            if len(p.outline) < 3:
                break
            polys.append((p.net, Polygon([(x + dx, y + dy) for x, y in p.outline])))
        if len(polys) != 2:
            break
        if math.hypot(dx, dy) < 1.0e-3:
            break
        blocked, moved = False, set()
        for net, q in polys:
            qb = q.buffer(clr)
            for i in (tree.query(qb, predicate="intersects") if tree is not None else []):
                og, onet, owner, reloc = obst[int(i)]
                if onet == net:
                    continue                     # same net: the pads merge
                if reloc:
                    moved.add(owner)
                else:
                    blocked = True
        if blocked:
            continue
        best = (frac, dx, dy, polys, sorted(moved))
        break
    if best is None:
        note = (" (Not re-simulated: moving the capacitor towards the switches would overlap IC pads or loop "
                "copper; an extra small capacitor directly across the switch pads is the alternative.)")
        cand["suggestion"]["text"] += note
        if cand.get("_peer"):
            cand["_peer"]["suggestion"]["text"] += note
        return False
    frac, dx, dy, polys, relocated = best
    reloc_txt = ""
    if relocated:
        parts_ = [o for o in relocated if not o.startswith("track ")]
        tr_ = sorted({o[len("track "):] for o in relocated if o.startswith("track ")})
        reloc_txt = (" after moving " + ", ".join(parts_ + [f"the {n} tracks" for n in tr_][:3])
                     + " out of the way (small parts and tracks not on any hot loop's nets)")
    b2 = copy.copy(board)
    b2._cache = dict(board._cache)
    geo2 = dict(geo)
    for net, q in polys:             # re-pour: the moved pad joins its net, other nets keep the clearance
        geo2[net] = geo2[net].union(q) if geo2.get(net) is not None else q
        for m, g in list(geo2.items()):
            if m != net and g is not None and g.intersects(q.buffer(clr)):
                geo2[m] = g.difference(q.buffer(clr))
    b2._cache[f"nets:{layer}"] = geo2
    b2._cache.pop(f"layer:{layer}", None)
    loop = HotLoop(lp.name + "_moved", tuple(lp.port), [tuple(s) for s in lp.shorts])
    t0 = time.perf_counter()
    out = analyse_loop(b2, loop, [0.0, 1e6], profile=ctx.P["loop_profile"], map_height=None)
    L1b = out["L_h"][1]
    shift = math.hypot(dx, dy)
    prov = dict(out["provenance"], frequency_hz=1e6, modified_geometry={
        "moved_component": ref, "dx_m": dx, "dy_m": dy, "relocated": relocated, "note": "pads translated; re-pour approximation: the moved "
        "pads join their nets' copper, other nets' copper is cleared around them by the net-class clearance, the "
        "copper under the old pads stays"})
    before = cand["value"]
    aid = ctx.results.add(f"loop_L:{lp.name}:after_move_{ref}", "loop_L", L1b, "H", prov, nets=lp.nets,
                          location=cand["location"], frequency_hz=1e6, scenario="after",
                          runtime_s=time.perf_counter() - t0)
    imp = 100 * (before - L1b) / before
    s = cand["suggestion"]
    integrated = s0.footprint == sl.footprint
    sw = s0.footprint if integrated else f"{s0.footprint}/{sl.footprint}"
    where = (f"{ref} moved {shift * 1e3:.1f} mm towards {sw} (to {_xy((cap_c[0] + dx, cap_c[1] + dy))}, onto the same "
             f"{pa.net} / {pb.net} copper){reloc_txt}")
    if integrated:
        dominant = (f"what remains is {sw}'s internal switch path and the ground return from {ref}.{b} to "
                    f"{sl.footprint}.{sl.number}: add a 100 nF 0402 directly across the {sw} VIN/GND pins (the "
                    f"shortest loop) and ground vias at both GND pads")
    else:
        dominant = (f"what remains is set by the switch packages and their spacing ({s0.footprint} to "
                    f"{sl.footprint}) and the return path under them, not by the capacitor position")
    small = imp < 3
    move_gain = (f"Re-simulated (tier-1 PEEC, {where}): {before * 1e9:.2f} -> {L1b * 1e9:.2f} nH at 1 MHz "
                 + (f"({imp:.0f} % lower)." if not small else f"({imp:.1f} % lower): only {shift * 1e3:.1f} mm of the "
                    f"move is free of other pads, and {dominant}."))
    s["text"] = ((f"Move {where}. " if not small else "") + s["text"] + " " + move_gain)
    s["after"] = {"value": L1b, "unit": "H", "result_id": aid}
    s["improvement_pct"] = imp
    s["action"] = "move_component"
    s["modification"] = {"component": ref, "dx_m": dx, "dy_m": dy}
    for row in ctx.tables.get("loop_inductance", []):
        if row.get("loop") == lp.name:
            row.update(L_1MHz_after_h=L1b, result_id_after=aid, after_change=f"{ref} moved {shift * 1e3:.1f} mm")
    oc = cand.get("_peer")
    if oc is not None:                    # the overshoot of the same loop follows L
        o = oc["overshoot"]
        ov2 = L1b * o["current_a"] / o["t_rise_s"]
        oid = ctx.results.add(f"V_overshoot:{lp.name}:after_move_{ref}", "V_overshoot", ov2, "V", provenance(
            0, "closed form L di/dt with L = the re-simulated tier-1 loop L at 1 MHz", boundary_conditions="n/a",
            entities=[{"loop": lp.name, "L_result": aid, "current_a": o["current_a"], "t_rise_s": o["t_rise_s"]}]),
            nets=lp.nets, location=cand["location"], scenario="after")
        os_ = oc["suggestion"]
        os_["text"] = ((f"Move {where}. " if not small else "") + os_["text"]
                       + f" Re-simulated (tier-1 PEEC, {ref} moved {shift * 1e3:.1f} mm): L {before * 1e9:.2f} -> "
                         f"{L1b * 1e9:.2f} nH, overshoot {oc['value']:.2f} -> {ov2:.2f} V ({100 * ov2 / o['rail_v']:.1f} "
                         f"% of {o['rail_v']:g} V)"
                       + (f"; the move alone does not get there: {dominant}." if small else "."))
        os_.update(after={"value": ov2, "unit": "V", "result_id": oid}, action="move_component",
                   improvement_pct=100 * (oc["value"] - ov2) / oc["value"], modification=s["modification"])
    return True


#: capacitor land patterns for the extra-capacitor re-simulation, smallest (lowest ESL) first (IPC nominal pad
#: width x height and pad pitch); 1206 is the usual 100 nF / 100 V body
CAP_LANDS = (("0603", 0.9e-3, 0.95e-3, 1.6e-3), ("0805", 1.0e-3, 1.45e-3, 1.9e-3),
             ("1206", 1.15e-3, 1.8e-3, 3.0e-3))


def resim_loop_extra_cap(ctx: Context, lp: LoopSpec, cand: dict) -> bool:
    """Re-run the PEEC with an extra 100 nF capacitor (0603, else 0805 or 1206) across the switches: at the closest approach of the input
    rail and ground copper on the switch layer near the switch pads (free of other parts' pads), the new pads
    re-poured into their nets. The new capacitor is the port: the result is the loop L through it, an upper
    bound for the combined loop (the original capacitor in parallel only lowers it)."""
    import copy

    from shapely.geometry import Point, Polygon
    from shapely.ops import nearest_points
    from shapely.strtree import STRtree

    from ..board.model import Footprint, Pad
    from ..solvers.peec_board import HotLoop, analyse_loop
    from ..solvers.sheet_dc import _board_layer_names
    board = ctx.board
    ref, a, b = lp.port
    pa, pb = board.pad(ref, a), board.pad(ref, b)
    s0 = board.pad(*lp.shorts[0][:2])
    sl = board.pad(lp.shorts[-1][0], lp.shorts[-1][2])
    fsw = board.footprint(s0.footprint)
    names = board.copper_layer_names
    s = cand["suggestion"]
    tht = s0.kind == "thru_hole" and sl.kind == "thru_hole"
    side_layer = names[-1] if fsw.side == "bottom" else names[0]
    layers = [side_layer] + ([L for L in (names[0], names[-1]) if L != side_layer] if tht else [])
    tgt = ((s0.at[0] + sl.at[0]) / 2, (s0.at[1] + sl.at[1]) / 2)
    R = max(3e-3, 0.6 * math.dist(s0.at, sl.at) + 2e-3)
    zone = Point(tgt).buffer(R)
    clr = 0.2e-3
    for nc in board.net_classes.values():
        clr = max(clr, nc.get("clearance_m") or 0.0)
    best = None                                  # (land rank, loop distance, ...)
    for layer in layers:
        geo = board.net_geometry(layer)
        V, G = geo.get(pa.net), geo.get(pb.net)
        if V is None or G is None or V.is_empty or G.is_empty:
            continue
        Vz, Gz = V.intersection(zone), G.intersection(zone)
        if Vz.is_empty or Gz.is_empty:
            continue
        pads_l = [Polygon(p.outline) for f in board.footprints for p in f.pads
                  if len(p.outline) >= 3 and layer in _board_layer_names(board, p.layers)]
        tree = STRtree(pads_l) if pads_l else None
        bnd = Vz.boundary
        n = max(8, int(bnd.length / 0.25e-3))
        samples = []
        for k in range(n):
            pv = bnd.interpolate(k / n, normalized=True)
            pg = nearest_points(pv, Gz)[1]
            samples.append((pv, pg, pv.distance(pg)))
        for rank, (land, pw, ph, pitch) in enumerate(CAP_LANDS):
            if best is not None and best[0] < rank:
                break                            # a smaller body already fits
            for pv, pg, gap in samples:
                if not (1e-6 < gap <= pitch - 0.3e-3):
                    continue
                ux, uy = (pg.x - pv.x) / gap, (pg.y - pv.y) / gap
                mx, my = (pv.x + pg.x) / 2, (pv.y + pg.y) / 2
                cv, cg = (mx - ux * pitch / 2, my - uy * pitch / 2), (mx + ux * pitch / 2, my + uy * pitch / 2)
                if not (V.contains(Point(cv)) and G.contains(Point(cg))):
                    continue

                def rect(c, ux=ux, uy=uy, pw=pw, ph=ph):
                    hx, hy = pw / 2, ph / 2      # pad width along the gap direction
                    return Polygon([(c[0] + ux * sx * hx - uy * sy * hy, c[1] + uy * sx * hx + ux * sy * hy)
                                    for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))])
                qv, qg = rect(cv), rect(cg)
                if tree is not None and any(len(tree.query(q.buffer(0.1e-3), predicate="intersects"))
                                            for q in (qv, qg)):
                    continue                     # lands on another part's pad (the switches' own pads included)
                key = (rank, math.dist((mx, my), tgt))
                if best is None or key < best[:2]:
                    best = (rank, key[1], layer, land, pw, ph, (mx, my), cv, cg, qv, qg,
                            math.degrees(math.atan2(uy, ux)), geo)
    if best is None:
        s["text"] += (" (An extra capacitor across the switches was not re-simulated: on "
                      f"{' / '.join(layers)} no spot where the {pa.net} and {pb.net} copper come within a "
                      f"{CAP_LANDS[-1][0]} pad pitch of each other within {R * 1e3:.0f} mm of the switches is free of "
                      "other pads.)")
        ctx.run.log(f"loop {lp.name}: extra capacitor: no free spot on {', '.join(layers)}")
        return False
    _, _, layer, land, pw, ph, (mx, my), cv, cg, qv, qg, ang, geo = best
    side = "bottom" if layer == names[-1] and layer != names[0] else "top"
    new = "C_extra"
    fp = Footprint(new, f"100nF {land} (proposed)", (mx, my), ang, side, pads=[
        Pad(new, "1", "smd", "rect", cv, (pw, ph), ang, [layer], net=pa.net, outline=list(qv.exterior.coords)[:-1]),
        Pad(new, "2", "smd", "rect", cg, (pw, ph), ang, [layer], net=pb.net, outline=list(qg.exterior.coords)[:-1])])
    b2 = copy.copy(board)
    b2.footprints = list(board.footprints) + [fp]
    b2._cache = dict(board._cache)
    geo2 = dict(geo)
    for net, q in ((pa.net, qv), (pb.net, qg)):      # re-pour around the new pads
        geo2[net] = geo2[net].union(q)
        for m_, g_ in list(geo2.items()):
            if m_ != net and g_ is not None and g_.intersects(q.buffer(clr)):
                geo2[m_] = g_.difference(q.buffer(clr))
    b2._cache[f"nets:{layer}"] = geo2
    b2._cache.pop(f"layer:{layer}", None)
    t0 = time.perf_counter()
    out = analyse_loop(b2, HotLoop(lp.name + "_extra_cap", (new, "1", "2"), [tuple(s_) for s_ in lp.shorts]),
                       [0.0, 1e6], profile=ctx.P["loop_profile"], map_height=None)
    L1c = out["L_h"][1]
    before = cand["value"]
    prov = dict(out["provenance"], frequency_hz=1e6, modified_geometry={
        "added_component": new, "value": f"100 nF {land}", "at_m": [mx, my], "rotation_deg": ang, "layer": layer,
        "nets": [pa.net, pb.net], "note": f"new {land} pads re-poured into their nets (other nets cleared by the "
        "net-class clearance); the new capacitor is the PEEC port (loop L through it: an upper bound for the "
        f"combined loop with {ref} in parallel)"})
    aid = ctx.results.add(f"loop_L:{lp.name}:after_extra_cap", "loop_L", L1c, "H", prov, nets=lp.nets,
                          location=cand["location"], frequency_hz=1e6, scenario="after",
                          runtime_s=time.perf_counter() - t0)
    imp = 100 * (before - L1c) / before
    prev = s.get("after")
    sw = s0.footprint if s0.footprint == sl.footprint else f"{s0.footprint}/{sl.footprint}"
    txt = (f" Re-simulated (tier-1 PEEC): an extra 100 nF {land} across {sw} at {_xy((mx, my))} on {layer}, bridging "
           f"the {pa.net} and {pb.net} copper where they meet next to the switches, gives {L1c * 1e9:.2f} nH at "
           f"1 MHz for the loop through it ({abs(imp):.0f} % {'lower' if imp >= 0 else 'higher'} than {before * 1e9:.2f} nH; an upper bound, {ref} in "
           "parallel lowers it further).")
    s["text"] += txt
    s["extra_cap"] = {"value": L1c, "unit": "H", "result_id": aid, "at_m": [mx, my], "layer": layer}
    better = L1c < (prev["value"] if prev else before)
    if better:
        s.update(after={"value": L1c, "unit": "H", "result_id": aid}, improvement_pct=imp, action="add_capacitor",
                 modification={"add": f"100 nF {land}", "at_m": [mx, my], "layer": layer, "nets": [pa.net, pb.net]})
        for row in ctx.tables.get("loop_inductance", []):
            if row.get("loop") == lp.name:
                row.update(L_1MHz_after_h=L1c, result_id_after=aid,
                           after_change=f"extra 100 nF {land} at {_xy((mx, my))}")
    oc = cand.get("_peer")
    if oc is not None:
        o = oc["overshoot"]
        ov2 = L1c * o["current_a"] / o["t_rise_s"]
        oid = ctx.results.add(f"V_overshoot:{lp.name}:after_extra_cap", "V_overshoot", ov2, "V", provenance(
            0, "closed form L di/dt with L = the re-simulated tier-1 loop L (extra capacitor) at 1 MHz",
            boundary_conditions="n/a", entities=[{"loop": lp.name, "L_result": aid, "current_a": o["current_a"],
                                                  "t_rise_s": o["t_rise_s"]}]),
            nets=lp.nets, location=cand["location"], scenario="after")
        os_ = oc["suggestion"]
        os_["text"] += (f" With an extra 100 nF {land} across {sw} (re-simulated): L {L1c * 1e9:.2f} nH, overshoot "
                        f"{oc['value']:.2f} -> {ov2:.2f} V ({100 * ov2 / o['rail_v']:.1f} % of {o['rail_v']:g} V).")
        if better or not os_.get("after"):
            os_.update(after={"value": ov2, "unit": "V", "result_id": oid}, action="add_capacitor",
                       improvement_pct=100 * (oc["value"] - ov2) / oc["value"])
    ctx.run.log(f"loop {lp.name}: extra 100 nF {land} on {layer} at {_xy((mx, my))}: {before * 1e9:.2f} -> {L1c * 1e9:.2f} nH")
    return True


# =============================================================================================
# 2D cross-section jobs (worker processes)
# =============================================================================================
def xs_job(kind: str, **kw) -> dict:
    """Worker entry point: one 2D cross-section solve (picklable arguments, plain-dict result)."""
    from ..solvers import xsection as X
    t0 = time.perf_counter()
    if kind == "clearance":
        r = X.clearance_gap(**kw)
    elif kind == "microstrip":
        r = X.microstrip(**kw)
    elif kind == "stripline":
        r = X.stripline(**kw)
    elif kind == "acr":
        r = X.trace_ac_resistance(**kw)
    elif kind == "coupled":
        r = X.coupled_microstrip(**kw)
    else:
        raise ValueError(kind)
    r["_runtime_s"] = time.perf_counter() - t0
    return r


# =============================================================================================
# clearance
# =============================================================================================
def _er_near(board, layer):
    from .recognize import _neighbours
    up, dn, t = _neighbours(board, layer)
    return up, dn, t


def step_clearance(ctx: Context) -> None:
    from ..tier0 import closed_forms as T0
    board, rec, P = ctx.board, ctx.rec, ctx.P
    gaps = rec.gaps
    if not gaps:
        ctx.run.log("clearance: no high-voltage net pair within the search distance")
        return
    names = board.copper_layer_names
    classes: dict[tuple, dict] = {}
    for g in gaps[:60]:
        up, dn, t = _er_near(board, g.layer)
        outer = g.outer
        lam = dn if g.layer == names[0] else up if g.layer == names[-1] else dn
        h = lam[0] if lam else 1.6e-3
        er = lam[1] if lam else 4.4
        plane = h if (lam and lam[2]) else None
        e_lim = ctx.th("E_peak_max_outer" if outer else "E_peak_max_inner")["value"]
        scr = T0.clearance_screen(g.voltage, g.gap_m, e_lim, copper_t=t, plane_distance=plane)
        sid = ctx.results.add(f"E_screen:{g.net_a}|{g.net_b}:{g.layer}", "E_gap_screen", scr.value, "V/m",
                              dict(scr.provenance, entities=[{"nets": [g.net_a, g.net_b], "layer": g.layer,
                                                             "gap_m": g.gap_m, "voltage_v": g.voltage}]),
                              tier=0, nets=[g.net_a, g.net_b], location=loc(*g.mid, g.layer), gap_m=g.gap_m,
                              voltage_v=g.voltage, flag=scr.provenance.get("flag"))
        key = (round(g.voltage, 1), round(g.gap_m * 1e5) / 1e5, outer, round(h * 1e6), round(er, 2))
        c = classes.setdefault(key, {"gaps": [], "V": g.voltage, "gap": round(g.gap_m * 1e5) / 1e5, "t": t,
                                     "h": h, "er": er, "plane": plane, "outer": outer,
                                     "mask": None if outer else ((up[0], up[1]) if up else None), "flag": False,
                                     "screen_ids": []})
        c["gaps"].append(g)
        c["screen_ids"].append(sid)
        c["flag"] |= bool(scr.provenance.get("flag"))
        ctx.tables["clearance"].append({"nets": [g.net_a, g.net_b], "layer": g.layer, "gap_m": g.gap_m,
                                        "voltage_v": g.voltage, "neighbour_voltage_assumed": g.v_b_assumed,
                                        "v_over_gap": scr.value, "E_bound": scr.provenance.get("E_bound_v_per_m"),
                                        "flag": scr.provenance.get("flag"), "location": loc(*g.mid, g.layer),
                                        "points_m": [list(g.point_a), list(g.point_b)],
                                        "screen_result_id": sid, "E_peak": None, "result_id": None,
                                        "class": str(key)})
    ranked = sorted(classes.values(), key=lambda c: (not c["flag"], -c["V"] / c["gap"]))
    fem = ranked[: P["clearance_fem"]]
    for c in fem:
        kw = dict(voltage=c["V"], gap=c["gap"], t=c["t"], w1=1e-3, h=c["h"], er=c["er"], plane_depth=c["plane"],
                  mask=c["mask"], scales=P["xs_scales"][-2:], field=True, entities=[{"nets": [g.net_a, g.net_b],
                                                                         "layer": g.layer, "gap_m": g.gap_m,
                                                                         "at_m": list(g.mid)} for g in c["gaps"]])
        ctx.submit(xs_job, dict(kind="clearance", **kw), lambda r, c=c, kw=kw: _clearance_done(ctx, c, kw, r))
    ctx.run.log(f"clearance: {len(gaps)} gaps of high-voltage nets, {len(classes)} geometry classes, "
                f"{sum(c['flag'] for c in classes.values())} flagged by the tier-0 bound, {len(fem)} to the 2D FEM")


def _clearance_done(ctx: Context, c: dict, kw: dict, r: dict) -> None:
    v = r["E_peak"]
    g0 = c["gaps"][0]
    th = ctx.th("E_peak_max_outer" if c["outer"] else "E_peak_max_inner")
    rid = ctx.results.add(f"E_peak:{g0.net_a}|{g0.net_b}:{g0.layer}", "E_peak", v["value"], "V/m", v["provenance"],
                          nets=[g0.net_a, g0.net_b], location=loc(*g0.mid, g0.layer, _gap_bbox(g0)),
                          gap_m=c["gap"], voltage_v=c["V"], applies_to=len(c["gaps"]))
    for row in ctx.tables["clearance"]:
        if row["class"] == str((round(c["V"], 1), c["gap"], c["outer"], round(c["h"] * 1e6), round(c["er"], 2))):
            row["E_peak"] = v["value"]
            row["result_id"] = rid
    if r.get("field"):
        try:
            _xs_e_map(ctx, c, g0, r["field"], rid, v)
        except Exception as e:  # noqa: BLE001 - the map is an extra, the result stands
            ctx.run.log(f"clearance {g0.net_a}|{g0.net_b}: cross-section map failed: {type(e).__name__}: {e}")
    ratio = v["value"] / th["value"]
    cand = {"physics": "clearance", "nets": [g0.net_a, g0.net_b], "result_id": rid, "value": v["value"],
            "unit": "V/m", "ratio": ratio, "threshold": th, "voltage_v": c["V"], "v_b_assumed": g0.v_b_assumed, "location": loc(*g0.mid, g0.layer, _gap_bbox(g0)),
            "title": f"Peak field {v['value'] / 1e6:.2f} kV/mm in the {c['gap'] * 1e3:.2f} mm gap between {g0.net_a} "
                     f"and {g0.net_b} on {g0.layer} at {_xy(g0.mid)} ({c['V']:g} V"
                     + (", neighbour voltage assumed" if g0.v_b_assumed else "")
                     + (", worst case over the switching cycle" if "switching" in (g0.v_reason or "") else "")
                     + (f", {g0.v_reason}" if "floats" in (g0.v_reason or "") else "") + ")"
                     + (f" and {len(c['gaps']) - 1} more gaps of the same geometry" if len(c["gaps"]) > 1 else "")}
    ctx.candidates.append(cand)
    if ratio > 1:
        # widen the gap until E <= 0.9 x threshold (E falls slower than 1/gap at rounded edges): re-simulate
        g2 = c["gap"] * (ratio / 0.9) ** 1.25
        g2 = math.ceil(g2 * 2e4) / 2e4
        kw2 = dict(kw, gap=g2, field=False,
                   entities=kw["entities"] + [{"modification": f"gap {c['gap']} -> {g2} m"}])
        cand["suggestion"] = {"text": "", "action": "widen_gap", "before": {"value": v["value"], "unit": "V/m",
                                                                            "result_id": rid},
                              "after": None, "improvement_pct": None, "new_gap_m": g2}

        def done(r2, cand=cand, g2=g2):
            v2 = r2["E_peak"]
            aid = ctx.results.add(f"E_peak:{g0.net_a}|{g0.net_b}:{g0.layer}:after_gap_{g2 * 1e3:.2f}mm", "E_peak",
                                  v2["value"], "V/m", v2["provenance"], nets=[g0.net_a, g0.net_b],
                                  location=loc(*g0.mid, g0.layer), gap_m=g2, voltage_v=c["V"], scenario="after")
            imp = 100 * (v["value"] - v2["value"]) / v["value"]
            pull = "pull back the " + (g0.net_b if g0.net_b and "GND" in g0.net_b.upper() else g0.net_b) + " copper"
            cand["suggestion"].update(
                text=f"Increase the gap between {g0.net_a} and {g0.net_b} on {g0.layer} at {_xy(g0.mid)} from "
                     f"{c['gap'] * 1e3:.2f} to {g2 * 1e3:.2f} mm ({pull}; zone clearance or keep-out around the "
                     f"{g0.net_a} copper). Re-simulated (2D FEM): peak |E| {v['value'] / 1e6:.2f} -> "
                     f"{v2['value'] / 1e6:.2f} kV/mm ({imp:.0f} % lower), threshold {th['value'] / 1e6:.2f} kV/mm.",
                after={"value": v2["value"], "unit": "V/m", "result_id": aid}, improvement_pct=imp)
        ctx.submit(xs_job, dict(kind="clearance", **kw2), done)


def _xs_e_map(ctx: Context, c: dict, g0, f: dict, rid: str, v: dict) -> None:
    """Cross-section |E| map of one 2D clearance solve (frame: x across the gap from its centre, y up from the
    copper bottom, m), with the potential, the conductor and dielectric geometry for drawing."""
    mid = f"E_xs_{slug(g0.net_a)}__{slug(g0.net_b)}_{slug(g0.layer)}"
    vals = np.array([[np.nan if a is None else a for a in row] for row in f["E"]], float)
    desc = (f"|E| across the {c['gap'] * 1e3:.2f} mm gap {g0.net_a} | {g0.net_b} on {g0.layer} at {_xy(g0.mid)}, "
            f"{c['V']:g} V (2D electrostatics; cell = element mean, the edge peak "
            f"{v['value'] / 1e6:.2f} kV/mm is the flux-recovered value)")
    extra = {"frame": "cross_section", "potential_v": f["V"], "conductors": f["conductors"],
             "regions": f["regions"], "plane_y_m": f["plane_y_m"], "peak_location_m": f["peak_location_m"],
             "E_peak_v_per_m": v["value"], "result_id": rid, "nets": [g0.net_a, g0.net_b], "gap_m": c["gap"],
             "voltage_v": c["V"], "board_location_m": list(g0.mid), "applies_to": len(c["gaps"]),
             "axes": {"x": "across the gap from its centre (m)", "y": "up from the copper bottom (m)"}}
    mm = write_map(ctx.run.path / "maps" / f"{mid}.json", mid=mid, quantity="E", unit="V/m", layer=g0.layer,
                   x0=f["x0"], y0=f["y0"], dx=f["dx"], dy=f["dy"], nx=f["nx"], ny=f["ny"], values=vals,
                   description=desc, extra=extra)
    prov = v["provenance"]
    ctx.field_maps.append({"id": mid, "layer": g0.layer, "quantity": "E", "unit": "V/m", "file": f"maps/{mid}.json",
                           "min": mm["min"], "max": mm["max"], "height_m": None, "frame": "cross_section",
                           "nets": [g0.net_a, g0.net_b], "description": desc, "result_id": rid,
                           "provenance": {"tier": 1, "method": prov.get("method"), "solver": prov.get("solver"),
                                          "solver_version": prov.get("solver_version"), "mesh": prov.get("mesh"),
                                          "dofs": prov.get("dofs"), "result_ids": [rid]}})


def clearance_maps(ctx: Context) -> None:
    """Per-layer board |E| map of the clearance gaps: each gap's peak |E| (the 2D FEM value of its geometry class
    where solved, else the tier-0 V/gap screen) drawn as a band along the gap segment; elsewhere not computed.
    Called once the 2D results are collected."""
    rows = ctx.tables.get("clearance") or []
    g = ctx.grid
    if not rows or g is None:
        return
    band = max(g.step, 1.0e-3)
    for L in sorted({r["layer"] for r in rows}):
        arr = g.empty()
        gaps, rids = [], []
        for r in rows:
            if r["layer"] != L or not r.get("points_m"):
                continue
            val = r["E_peak"] if r.get("E_peak") is not None else r["v_over_gap"]
            tier = 1 if r.get("E_peak") is not None else 0
            (ax, ay), (bx, by) = r["points_m"]
            idx = g.subset([min(ax, bx) - band, min(ay, by) - band, max(ax, bx) + band, max(ay, by) + band])
            if idx.size:
                p = g.pts[idx]
                d = np.array([bx - ax, by - ay])
                ll = float(d @ d)
                s = np.clip(((p - [ax, ay]) @ d) / ll, 0.0, 1.0) if ll > 0 else np.zeros(len(p))
                near = np.hypot(*(p - (np.array([ax, ay]) + s[:, None] * d)).T) <= band
                sel = idx[near]
                arr[sel] = np.fmax(arr[sel], val)
            gaps.append({"nets": r["nets"], "points_m": r["points_m"], "gap_m": r["gap_m"],
                         "voltage_v": r["voltage_v"], "E_v_per_m": val, "tier": tier,
                         "result_id": r.get("result_id") or r.get("screen_result_id")})
            rids.append(r.get("result_id") or r.get("screen_result_id"))
        if not gaps:
            continue
        mid = f"clearance_E_{slug(L)}"
        n1 = sum(x["tier"] == 1 for x in gaps)
        desc = (f"peak |E| of {len(gaps)} high-voltage gaps on {L} ({n1} from the 2D FEM of their geometry class, "
                f"{len(gaps) - n1} tier-0 V/gap screen), drawn {band * 1e3:.2g} mm either side of each gap")
        mm = write_map(ctx.run.path / "maps" / f"{mid}.json", mid=mid, quantity="E", unit="V/m", layer=L,
                       x0=g.x0, y0=g.y0, dx=g.step, dy=g.step, nx=g.nx, ny=g.ny, values=arr, description=desc,
                       extra={"gaps": gaps})
        ctx.field_maps.append({"id": mid, "layer": L, "quantity": "E", "unit": "V/m", "file": f"maps/{mid}.json",
                               "min": mm["min"], "max": mm["max"], "height_m": None, "description": desc,
                               "nets": sorted({n for x in gaps for n in x["nets"] if n}), "provenance": {
                                   "tier": 1 if n1 else 0, "method": "per gap: 2D electrostatic peak |E| of its "
                                   "geometry class (flux recovery on rounded copper edges) or the tier-0 V/gap "
                                   "screen; drawn along the gap segment", "solver": "pcb-em-sim xsection + tier0",
                                   "solver_version": __version__, "result_ids": [x for x in rids if x]}})


def _gap_bbox(g) -> list[float]:
    xs = [g.point_a[0], g.point_b[0]]
    ys = [g.point_a[1], g.point_b[1]]
    return [min(xs) - 1e-3, min(ys) - 1e-3, max(xs) + 1e-3, max(ys) + 1e-3]


# =============================================================================================
# impedance (tier 0 for every class, tier 1 FEM for the classes carrying fast nets)
# =============================================================================================
def _z0_tier0(tc) -> tuple[float, float | None, dict]:
    from ..tier0 import closed_forms as T0
    if tc.kind == "microstrip":
        hj = T0.hammerstad_jensen(tc.width_m, tc.h_m, tc.thickness_m, tc.er)
        return hj["Z0"].value, hj["eeff"].value, hj["Z0"].provenance
    v = T0.cohn_stripline(tc.width_m, tc.h_m, tc.er, tc.thickness_m)
    return v.value, tc.er, v.provenance


def _width_for_z0(tc, target: float) -> float:
    """Width giving ``target`` ohms (tier-0 closed form inverted by bisection)."""
    import copy
    lo, hi = 0.02e-3, 20e-3
    t2 = copy.copy(tc)
    for _ in range(60):
        mid = math.sqrt(lo * hi)
        t2.width_m = mid
        z, _, _ = _z0_tier0(t2)
        if z > target:
            lo = mid
        else:
            hi = mid
    return math.sqrt(lo * hi)


def step_impedance(ctx: Context) -> None:
    rec, P = ctx.rec, ctx.P
    tcs = [tc for tc in rec.trace_classes if tc.fast_nets]
    if not tcs:
        ctx.run.log("impedance: no trace class carries a fast-edge net")
        return
    target = ctx.th("z0_target_ohm")["value"]
    dev_th = ctx.th("impedance_deviation_pct")
    for tc in tcs:
        z0, ee, p0 = _z0_tier0(tc)
        ents = [{"trace_class": tc.id, "layer": tc.layer, "width_m": tc.width_m, "nets": tc.nets[:20],
                 "length_m": tc.length_m}]
        rid0 = ctx.results.add(f"Z0:{tc.id}:tier0", "Z0", z0, "ohm", dict(p0, entities=ents), tier=0,
                               nets=tc.fast_nets[:20], location=loc(*tc.example, tc.layer))
        ctx.tables["impedance"].append({"class": tc.id, "layer": tc.layer, "kind": tc.kind, "width_m": tc.width_m,
                                        "h_m": tc.h_m, "t_m": tc.thickness_m, "er": tc.er, "Z0_tier0": z0,
                                        "eeff_tier0": ee, "Z0": None, "eeff": None, "result_id_tier0": rid0,
                                        "result_id": None, "nets": tc.nets, "fast_nets": tc.fast_nets,
                                        "critical_nets": tc.critical_nets, "t_rise_s": tc.t_rise_s,
                                        "length_m": tc.length_m, "plane_coverage": tc.plane_coverage,
                                        "location": loc(*tc.example, tc.layer)})
    order = sorted(tcs, key=lambda tc: (-len(tc.critical_nets), -sum(1 for _ in tc.fast_nets), -tc.length_m))
    for tc in order[: P["impedance_fem"]]:
        if tc.kind == "microstrip":
            kw = dict(kind="microstrip", w=tc.width_m, h=tc.h_m, t=tc.thickness_m, er=tc.er,
                      scales=P["xs_scales"], entities=[{"trace_class": tc.id, "layer": tc.layer}])
        else:
            kw = dict(kind="stripline", w=tc.width_m, b=tc.h_m, t=tc.thickness_m, er=tc.er, offset=tc.offset_m,
                      scales=P["xs_scales"], entities=[{"trace_class": tc.id, "layer": tc.layer}])
        ctx.submit(xs_job, kw, lambda r, tc=tc, kw=kw: _z0_done(ctx, tc, kw, r, target, dev_th))
    _step_pairs(ctx, dev_th)


def _pair_geometry(board, a: str, b: str, layer: str) -> dict | None:
    """Coupled section of the pair on ``layer``: length-weighted track width of ``a``, edge-to-edge spacing
    (median over the a-segments that run within 4 widths of b) and the coupled length."""
    from shapely.geometry import LineString, Point
    gb = board.net_geometry(layer).get(b)
    if gb is None or gb.is_empty:
        return None
    segs = []
    for t in board.tracks_of_net(a):
        if not hasattr(t, "end") or hasattr(t, "mid"):
            continue
        try:
            if board.layer(t.layer).name != layer:
                continue
        except KeyError:
            continue
        ln = math.dist(t.start, t.end)
        if ln < 0.3e-3:
            continue
        line = LineString([t.start, t.end])
        # spacing at three points along the segment (ends excluded: pads and fan-out)
        ds = [Point(line.interpolate(f, normalized=True).coords[0]).distance(gb) - t.width / 2
              for f in (0.25, 0.5, 0.75)]
        s = float(np.median(ds))
        if 0 < s < 4 * t.width:
            segs.append((ln, t.width, s))
    if not segs:
        return None
    L = sum(x[0] for x in segs)
    ws = sorted(segs, key=lambda x: x[1])
    acc, w = 0.0, ws[0][1]
    for ln, wi, _ in ws:
        acc += ln
        if acc >= L / 2:
            w = wi
            break
    ss = sorted(segs, key=lambda x: x[2])
    acc, sp = 0.0, ss[0][2]
    for ln, _, si in ss:
        acc += ln
        if acc >= L / 2:
            sp = si
            break
    return {"w": w, "s": round(sp * 1e5) / 1e5, "length": L, "n_segments": len(segs)}


def _step_pairs(ctx: Context, dev_th: dict) -> None:
    """Differential pairs of recognised interfaces (USB, Ethernet MDI, CAN): Zdiff = 2 Z0_odd of the coupled
    microstrip (tier 0 Kirschning-Jansen, tier 1 2D FEM) against the interface target; electrically short
    pairs (coupled length below the critical length at the interface edge time) are reported as info."""
    from ..tier0 import closed_forms as T0
    from .recognize import _neighbours, diff_pairs
    board, P = ctx.board, ctx.P
    layers = board.copper_layer_names
    pairs = diff_pairs(ctx.rec.nets)
    if not pairs:
        return
    rows = ctx.tables.setdefault("differential_pairs", [])
    n_fem = 0
    for a, b, itf in pairs:
        for lay in (layers[0], layers[-1]):
            g = _pair_geometry(board, a, b, lay)
            if g is None or g["length"] < 2e-3:
                continue
            up, dn, t = _neighbours(board, lay)
            d = dn if lay == layers[0] else up
            if d is None:
                continue
            h, er, _ = d
            name = f"{a}|{b}"
            ents = [{"pair": [a, b], "layer": lay, "w_m": g["w"], "s_m": g["s"], "coupled_length_m": g["length"]}]
            try:
                kj = T0.kirschning_jansen_coupled(g["w"], g["s"], h, er, t)
                z0d, eo = 2 * kj["Z0_odd"].value, kj["eeff_odd"].value
                p0 = dict(kj["Z0_odd"].provenance, entities=ents, note="Zdiff = 2 Z0_odd")
            except (ValueError, ZeroDivisionError, KeyError):
                continue
            pt = _pair_point(board, a, lay)
            location = loc(pt[0], pt[1], lay)
            rid0 = ctx.results.add(f"Zdiff:{name}:{lay}:tier0", "Zdiff", z0d, "ohm", p0, tier=0, nets=[a, b],
                                   location=location, interface=itf["interface"])
            lcrit = float(ctx.defaults.get("critical_length_fraction", 1 / 6)) * itf["t_rise_s"] * 299792458.0 / \
                math.sqrt(eo)
            row = {"pair": name, "interface": itf["interface"], "layer": lay, "width_mm": g["w"] * 1e3,
                   "spacing_mm": g["s"] * 1e3, "h_mm": h * 1e3, "er": er, "coupled_length_mm": g["length"] * 1e3,
                   "critical_length_mm": lcrit * 1e3, "target_ohm": itf["target_ohm"], "Zdiff_tier0_ohm": z0d,
                   "Zdiff_tier1_ohm": None, "result_id_tier0": rid0, "result_id": None}
            rows.append(row)
            if n_fem >= max(2, P["impedance_fem"]):
                continue
            n_fem += 1
            kw = dict(kind="coupled", w=g["w"], s=g["s"], h=h, t=t, er=er, scales=P["xs_scales"][-2:],
                      entities=ents)
            ctx.submit(xs_job, kw, lambda r, a=a, b=b, lay=lay, g=g, itf=itf, row=row, lcrit=lcrit, kw=kw,
                       location=location, h=h, er=er, t=t:
                       _pair_done(ctx, a, b, lay, g, itf, row, lcrit, kw, r, location, dev_th, h, er, t))


def _pair_point(board, net, layer):
    for t in board.tracks_of_net(net):
        if hasattr(t, "end") and not hasattr(t, "mid"):
            try:
                if board.layer(t.layer).name == layer:
                    return ((t.start[0] + t.end[0]) / 2, (t.start[1] + t.end[1]) / 2)
            except KeyError:
                continue
    p = board.pads_of_net(net)
    return p[0].at if p else (0.0, 0.0)


def _spacing_for_zdiff(w, h, er, t, target):
    """Edge spacing giving ``target`` differential ohms at width ``w`` (Kirschning-Jansen, bisection); None
    when the target is out of reach with spacings 0.05-5 mm."""
    from ..tier0 import closed_forms as T0
    lo, hi = 0.05e-3, 5e-3

    def zd(s):
        return 2 * T0.kirschning_jansen_coupled_raw(w, s, h, er)["Z0_odd"]
    try:
        if not (zd(lo) <= target <= zd(hi)):
            return None
        for _ in range(50):
            mid = math.sqrt(lo * hi)
            if zd(mid) < target:
                lo = mid
            else:
                hi = mid
    except (ValueError, ZeroDivisionError):
        return None
    return math.sqrt(lo * hi)


def _pair_done(ctx, a, b, lay, g, itf, row, lcrit, kw, r, location, dev_th, h, er, t):
    zo = r["Z0_odd"]
    zd = 2 * zo["value"]
    name = f"{a}|{b}"
    rid = ctx.results.add(f"Zdiff:{name}:{lay}", "Zdiff", zd, "ohm", dict(zo["provenance"], note="Zdiff = 2 Z0_odd"),
                          nets=[a, b], location=location, interface=itf["interface"])
    row.update(Zdiff_tier1_ohm=zd, result_id=rid)
    target = itf["target_ohm"]
    dev = 100 * (zd - target) / target
    ratio = abs(dev) / dev_th["value"]
    short = g["length"] < lcrit
    th_ = dict(dev_th, target_ohm=target)
    title = (f"{itf['interface']} pair {a} / {b} on {lay}: Zdiff {zd:.0f} ohm, {dev:+.0f} % from {target:g} ohm "
             f"(w {g['w'] * 1e3:.2f} mm, gap {g['s'] * 1e3:.2f} mm, coupled {g['length'] * 1e3:.0f} mm)")
    cand = {"physics": "impedance", "nets": [a, b], "result_id": rid, "value": zd, "unit": "ohm", "ratio": ratio,
            "threshold": th_, "metric": dev, "location": location, "pair": [a, b]}
    if short:
        cand["severity_cap"] = "info"
        cand["title"] = title + " - electrically short"
        cand["suggestion"] = {
            "text": f"No change needed on the board: the coupled run ({g['length'] * 1e3:.0f} mm) is below the "
                    f"critical length {lcrit * 1e3:.0f} mm at the {itf['interface']} edge time "
                    f"({itf['t_rise_s'] * 1e9:.0f} ns), so the {target:g} ohm target matters for the cable / "
                    "connector, not for this trace. Keep the pair together and symmetric.",
            "action": "none", "before": {"value": zd, "unit": "ohm", "result_id": rid}, "after": None,
            "improvement_pct": None}
        ctx.candidates.append(cand)
        return
    cand["title"] = title
    ctx.candidates.append(cand)
    if abs(dev) <= dev_th["value"]:
        return
    s2 = _spacing_for_zdiff(g["w"], h, er, t, target)
    if s2 is None:
        cand["suggestion"] = {"text": f"Re-design the pair geometry for {target:g} ohm differential: at "
                                      f"{g['w'] * 1e3:.2f} mm width no spacing between 0.05 and 5 mm reaches it; "
                                      "change the width (and spacing) with the stackup's impedance calculator.",
                              "action": "review", "before": {"value": zd, "unit": "ohm", "result_id": rid},
                              "after": None, "improvement_pct": None}
        return
    s2 = max(round(s2 * 2e4) / 2e4, 0.1e-3)
    cand["suggestion"] = {"text": "", "action": "change_spacing", "before": {"value": zd, "unit": "ohm",
                                                                             "result_id": rid},
                          "after": None, "improvement_pct": None, "new_spacing_m": s2}

    def done(r2):
        z2 = 2 * r2["Z0_odd"]["value"]
        aid = ctx.results.add(f"Zdiff:{name}:{lay}:after_s{s2 * 1e6:.0f}um", "Zdiff", z2, "ohm",
                              r2["Z0_odd"]["provenance"], nets=[a, b], location=location, scenario="after")
        d2 = 100 * (z2 - target) / target
        cand["suggestion"].update(
            text=f"Route {a} / {b} on {lay} with a {s2 * 1e3:.2f} mm gap instead of {g['s'] * 1e3:.2f} mm (width "
                 f"{g['w'] * 1e3:.2f} mm kept) for the {target:g} ohm {itf['interface']} target. Re-simulated "
                 f"(2D FEM coupled microstrip): Zdiff {zd:.0f} -> {z2:.0f} ohm ({d2:+.1f} % from {target:g} ohm).",
            after={"value": z2, "unit": "ohm", "result_id": aid},
            improvement_pct=100 * (abs(dev) - abs(d2)) / abs(dev))
    ctx.submit(xs_job, dict(kw, s=s2, entities=kw["entities"] + [{"modification": f"spacing -> {s2} m"}]), done)


def _z0_done(ctx: Context, tc, kw, r, target, dev_th) -> None:
    v = r["Z0"]
    rid = ctx.results.add(f"Z0:{tc.id}", "Z0", v["value"], "ohm", v["provenance"], nets=tc.fast_nets[:20],
                          location=loc(*tc.example, tc.layer), trace_class=tc.id)
    eid = None
    if "eeff" in r:
        eid = ctx.results.add(f"eeff:{tc.id}", "eeff", r["eeff"]["value"], "1", r["eeff"]["provenance"],
                              nets=tc.fast_nets[:20], location=loc(*tc.example, tc.layer), trace_class=tc.id)
    for row in ctx.tables["impedance"]:
        if row["class"] == tc.id:
            row.update(Z0=v["value"], eeff=r.get("eeff", {}).get("value"), result_id=rid, result_id_eeff=eid)
    from .recognize import interface_of
    crit = [n for n in tc.critical_nets if n not in tc.diff_pair_nets]
    itfs = {n: interface_of(n) for n in crit}
    crit = [n for n in crit if not (itfs[n] and itfs[n]["kind"] == "diff")]      # judged as pairs
    if not crit:
        return
    single = [n for n in crit if itfs[n]]
    loc_ = loc(*tc.example, tc.layer)
    if single:
        # nets of a controlled-impedance interface: judged against that interface's target
        itf = itfs[single[0]]
        nets_ = single
        target = itf["target_ohm"]
        label = f"{itf['interface']} nets"
        cap = None
    else:
        nets_ = crit
        label = "fast nets"
        assumed = all(n in tc.assumed_edge_nets for n in nets_)
        # plain logic / GPIO nets: no impedance requirement is known; with only a default edge time this is a
        # note (info), not a layout change
        cap = ("info" if assumed else None)
    dev = 100 * (v["value"] - target) / target
    ratio = abs(dev) / dev_th["value"]
    th_ = dict(dev_th, target_ohm=target)
    if cap == "info":
        ln = max(nets_, key=lambda n: ctx.rec.nets[n].track_length_m)
        L = ctx.rec.nets[ln].track_length_m
        ee = r.get("eeff", {}).get("value") or ((tc.er + 1) / 2 if tc.outer else tc.er)
        td = L * math.sqrt(ee) / 299792458.0
        tr = tc.t_rise_s or 2e-9
        kinds = sorted({_net_kind_label(n) for n in nets_})
        cand = {"physics": "impedance", "nets": nets_[:6], "result_id": rid, "value": v["value"], "unit": "ohm",
                "ratio": ratio, "threshold": th_, "metric": dev, "location": loc_, "assumed_edges": True,
                "severity_cap": "info",
                "title": f"Trace class {tc.width_m * 1e3:.3g} mm on {tc.layer} ({tc.kind}): Z0 {v['value']:.1f} ohm "
                         f"on {len(nets_)} {'/'.join(kinds)} nets ({', '.join(nets_[:3])}"
                         f"{'...' if len(nets_) > 3 else ''}) - no controlled-impedance interface, edge time assumed",
                "suggestion": {
                    "text": f"No change needed for {'/'.join(kinds)} signalling: these nets belong to no "
                            f"controlled-impedance interface, and their {tr * 1e9:.0f} ns edge is the default "
                            f"logic_edge_time_s, not a datasheet value. The longest ({ln}, {L * 1e3:.0f} mm) has a "
                            f"one-way delay of {td * 1e9:.2f} ns; only if its driver really switches in under "
                            f"{6 * td * 1e9:.1f} ns does Z0 {v['value']:.0f} ohm matter, and then a 22-33 ohm series "
                            "resistor at the driver is the fix (no re-routing).",
                    "action": "none", "before": {"value": v["value"], "unit": "ohm", "result_id": rid},
                    "after": None, "improvement_pct": None}}
        ctx.candidates.append(cand)
        return
    assumed = all(n in tc.assumed_edge_nets for n in nets_)
    cand = {"physics": "impedance", "nets": nets_[:6], "result_id": rid, "value": v["value"],
            "unit": "ohm", "ratio": min(ratio, 1.99) if assumed else ratio, "threshold": th_, "metric": dev,
            "location": loc_, "assumed_edges": assumed,
            "title": f"Trace class {tc.width_m * 1e3:.3g} mm on {tc.layer} ({tc.kind}): Z0 {v['value']:.1f} ohm, "
                     f"{dev:+.0f} % from the {target:g} ohm target of {len(nets_)} electrically long {label} ("
                     + ", ".join(nets_[:3]) + ("..." if len(nets_) > 3 else "") + ")"}
    ctx.candidates.append(cand)
    if abs(dev) > dev_th["value"]:
        w2 = _width_for_z0(tc, target)
        w2 = round(w2 * 2e4) / 2e4 or 0.05e-3
        kw2 = dict(kw, w=w2, entities=kw["entities"] + [{"modification": f"width {tc.width_m} -> {w2} m"}])
        cand["suggestion"] = {"text": "", "action": "change_width", "before": {"value": v["value"], "unit": "ohm",
                                                                                 "result_id": rid},
                              "after": None, "improvement_pct": None, "new_width_m": w2}

        def done(r2, cand=cand, w2=w2):
            z2 = r2["Z0"]["value"]
            aid = ctx.results.add(f"Z0:{tc.id}:after_w{w2 * 1e6:.0f}um", "Z0", z2, "ohm", r2["Z0"]["provenance"],
                                  nets=nets_[:6], location=loc_, scenario="after")
            d2 = 100 * (z2 - target) / target
            cand["suggestion"].update(
                text=f"Route {', '.join(nets_[:4])}{'...' if len(nets_) > 4 else ''} on {tc.layer} at {w2 * 1e3:.2f} "
                     f"mm instead of {tc.width_m * 1e3:.2f} mm for the {target:g} ohm {label.replace(' nets', '')} "
                     f"target (where the routing allows; otherwise keep these nets short and series-terminate "
                     f"at the driver, 22-33 ohm). Re-simulated (2D FEM): Z0 {v['value']:.1f} -> {z2:.1f} ohm "
                     f"({d2:+.1f} % from {target:g} ohm).",
                after={"value": z2, "unit": "ohm", "result_id": aid},
                improvement_pct=100 * (abs(dev) - abs(d2)) / abs(dev))
        ctx.submit(xs_job, kw2, done)


NET_KIND_RES = [(re.compile(p, re.I), k) for p, k in (
    (r"SPI|SCK|MOSI|MISO|_CS\b|SSEL", "SPI"), (r"UART|USART|TXD|RXD|U\dTX|U\dRX", "UART"),
    (r"I2C|SCL|SDA", "I2C"), (r"CAN_(TX|RX|STB)", "CAN logic"), (r"SWD|SWCLK|SWDIO|JTAG", "debug"),
    (r"RESET|_EN\b|ESP_EN", "reset/enable"), (r"OSC|XTAL|CLK", "clock"), (r"TIM|PWM", "PWM"),
    (r"ADC|DAC|COMP", "analog"), (r"GPI|GPIO", "GPIO"))]


def _net_kind_label(net: str) -> str:
    base = net.rsplit("/", 1)[-1]
    for rx, k in NET_KIND_RES:
        if rx.search(base):
            return k
    return "logic"


# =============================================================================================
# AC resistance per power trace class at the switching harmonics
# =============================================================================================
def step_acr(ctx: Context) -> None:
    rec, P = ctx.rec, ctx.P
    stages = rec.stages
    f_main = next((st.f_sw_hz for st in stages if st.f_sw_hz), None)
    def hc_len(tc):       # track length of the class on nets that carry a stage current or are a switch node
        return sum(ln for n, ln in tc.net_lengths.items() if rec.nets[n].current_a or rec.nets[n].kind == "switch")
    tcs = [tc for tc in rec.trace_classes if hc_len(tc) > 2e-3]
    if not tcs or not f_main:
        ctx.run.log("acr: no power trace class or no switching frequency")
        return
    tcs.sort(key=lambda tc: -hc_len(tc) * tc.width_m)
    th = ctx.th("Rac_Rdc_max")
    for tc in tcs[: P["acr_classes"]]:
        fsw = f_main
        st_net = None
        for st in stages:
            if any(n in (st.rail_net, st.sw_net, st.out_net) for n in tc.power_nets) and st.f_sw_hz:
                fsw, st_net = st.f_sw_hz, st.id
                break
        for k in P["harmonics"]:
            f = k * fsw
            hcn = [n for n in tc.net_lengths if rec.nets[n].current_a or rec.nets[n].kind == "switch"]
            kw = dict(kind="acr", w=tc.width_m, t=tc.thickness_m, f=f, h=tc.h_m if tc.kind == "microstrip" else
                      None, er=tc.er, scales=P["xs_scales"][-2:],
                      entities=[{"trace_class": tc.id, "layer": tc.layer, "nets": hcn[:10],
                                 "harmonic": k, "stage": st_net}])

            def done(r, tc=tc, f=f, k=k, fsw=fsw):
                v = r["Rac_Rdc"]
                rid = ctx.results.add(f"Rac_Rdc:{tc.id}:{k}f", "Rac_Rdc", v["value"], "1", v["provenance"],
                                      nets=tc.power_nets[:10], location=loc(*tc.example, tc.layer),
                                      frequency_hz=f, trace_class=tc.id)
                ctx.tables["ac_resistance"].append({"class": tc.id, "layer": tc.layer, "width_m": tc.width_m,
                                                    "t_m": tc.thickness_m, "frequency_hz": f, "harmonic": k,
                                                    "f_sw_hz": fsw, "Rac_Rdc": v["value"],
                                                    "R_ac_ohm_per_m": r.get("R_ac", {}).get("value"),
                                                    "nets": tc.power_nets, "result_id": rid,
                                                    "return_plane": tc.kind == "microstrip"})
                ctx.candidates.append({
                    "physics": "acr", "nets": tc.power_nets[:6], "result_id": rid, "value": v["value"], "unit": "1",
                    "ratio": v["value"] / th["value"], "threshold": th, "location": loc(*tc.example, tc.layer),
                    "title": f"AC resistance of the {tc.width_m * 1e3:.3g} mm power traces on {tc.layer} at "
                             f"{f / 1e3:g} kHz (harmonic {k} of {fsw / 1e3:g} kHz): Rac/Rdc = {v['value']:.3f}"})
            ctx.submit(xs_job, kw, done)


def _step_thermal(ctx: Context) -> None:
    from .thermal_pdn import step_thermal
    step_thermal(ctx)


def _step_pdn(ctx: Context) -> None:
    from .thermal_pdn import step_pdn
    step_pdn(ctx)


STEPS = {"thermal": _step_thermal, "pdn": _step_pdn, "dc": step_dc, "loops": step_loops, "clearance": step_clearance, "impedance": step_impedance,
         "acr": step_acr}
