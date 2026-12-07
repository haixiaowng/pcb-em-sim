"""Board-region reference models: the tier-2 region box of a hot loop (J5 ``fem3d_region.board_region_geometry``,
the loop pads' bbox, or the user's ``--region``, grown by 3 x the board thickness) as a ``pcbem.reference_model/1``
JSON plus COMSOL (MPh / Java) and PyAEDT scripts.

Model content (``dimension: 3d``, ``physics: dc_conduction``, ``kind: board_region``):

* ``polygon`` conductors: the copper of every (layer, net) of the loop inside the box (``points`` exterior,
  ``holes``, ``z`` centre, ``thickness``), simplified to 1 um (collinear vertices dropped);
* ``via``: plated barrels (``x, y, drill, z0, z1, plating``) joining the layers they connect;
* ``prism`` bodies: the port component and closed switches as copper posts + bridge (as tier 1 / tier 2); the
  port's bridge is split at its middle (``port_bridge_a`` / ``port_bridge_b``) so the cut between them can carry
  the loop current (COMSOL gap feed / Maxwell current sheet);
* ``box`` air domain around the region.

Excitations: 1 A into the port's plus pad, its minus pad at 0 V (DC conduction without the port body: R_dc, IR
drop of the copper path, the tool's tier-2 convention), and 1 A around the closed loop through the port body
(magnetostatics: L_dc = 2 W / I^2). Probes: ``R_dc``, ``L_dc`` and the |H| map 1 mm above the top copper.
"""
from __future__ import annotations

import json
from pathlib import Path

from ...errors import PcbEmError
from ..model import COPPER, AIR, ReferenceModel
from .common import CSV_HEADER, ident
from .emit import Emit, num, q

SIMPLIFY_M = 1e-6


# ---------------------------------------------------------------------------------------------
# model from a board
# ---------------------------------------------------------------------------------------------
def _parse_region(region: str) -> tuple[float, float, float, float]:
    try:
        v = [float(t) * 1e-3 for t in region.split(",")]
    except ValueError:
        raise PcbEmError(f"--region {region!r}: expected x0,y0,x1,y1 in mm") from None
    if len(v) != 4 or v[2] <= v[0] or v[3] <= v[1]:
        raise PcbEmError(f"--region {region!r}: expected x0,y0,x1,y1 in mm with x1 > x0 and y1 > y0")
    return tuple(v)


def _pad(spec: str, what: str) -> tuple[str, str, str]:
    t = spec.split(":")
    if len(t) != 3 or not all(t):
        raise PcbEmError(f"{what} {spec!r}: expected REF:PAD_A:PAD_B, e.g. C4:1:2")
    return tuple(t)


def _loop_from_run(run: Path, bbox) -> tuple | None:
    """(port, shorts) of a hot loop recorded in the run's results.json whose pads lie in ``bbox``."""
    p = Path(run) / "results.json"
    if not p.exists():
        return None
    try:
        res = json.loads(p.read_text())
    except json.JSONDecodeError:
        return None
    rows = list((res.get("tables") or {}).get("loop_inductance") or []) + list(res.get("refinements") or [])
    for r in rows:
        lp = r.get("loop") if isinstance(r.get("loop"), dict) else r
        port = lp.get("port")
        if port and len(port) == 3:
            loc = (r.get("location") or {}).get("bbox_m") or (r.get("region") or {}).get("bbox_m")
            if loc is None or (loc[0] < bbox[2] and loc[2] > bbox[0] and loc[1] < bbox[3] and loc[3] > bbox[1]):
                return tuple(port), [tuple(s) for s in lp.get("shorts") or []]
    return None


def _board_path(run: Path) -> Path:
    man = Path(run) / "manifest.json"
    if not man.exists():
        raise PcbEmError(f"--run {run}: no manifest.json (not a run folder written by `pcb-em-sim analyse`)")
    m = json.loads(man.read_text())
    b = (m.get("board") or {}).get("path")
    if not b:
        raise PcbEmError(f"{man}: board.path missing")
    bp = Path(b)
    if not bp.is_absolute():
        bp = (Path(run) / bp) if (Path(run) / bp).exists() else bp
    if not bp.exists():
        cands = [c for c in Path(run).glob("input/*") if c.suffix in (".kicad_pcb", ".zip", ".xml")]
        if cands:
            return cands[0]
        raise PcbEmError(f"{man}: board file {b} not found")
    return bp


def _polys(g):
    from shapely.geometry import MultiPolygon, Polygon
    g = g.simplify(SIMPLIFY_M, preserve_topology=True)
    if isinstance(g, Polygon):
        return [g]
    if isinstance(g, MultiPolygon):
        return list(g.geoms)
    return [x for x in getattr(g, "geoms", []) if isinstance(x, Polygon)]


def _ring(r) -> list[list[float]]:
    pts = [[float(x), float(y)] for x, y in list(r.coords)[:-1]]
    return pts


def geometry_to_model(geom, *, mid: str, description: str, bbox, entities: dict) -> ReferenceModel:
    """A :class:`~pcb_em_sim.solvers.fem3d_region.RegionGeometry` as a reference model."""
    import shapely
    prims: list[dict] = []
    for (lay, net), g in sorted(geom.copper.items()):
        zc, t = geom.layers[lay]
        for k, pg in enumerate(_polys(g)):
            if pg.area < 1e-12:
                continue
            prims.append({"type": "polygon", "name": ident(f"cu_{lay}_{net}_{k}"), "points": _ring(pg.exterior),
                          "holes": [_ring(h) for h in pg.interiors], "z": float(zc), "thickness": float(t),
                          "material": "copper", "role": "conductor", "net": net, "layer": lay})
    for k, (x, y, drill, ls, net) in enumerate(geom.vias):
        zs = [geom.layers[l][0] for l in ls]
        prims.append({"type": "via", "name": f"via{k + 1}", "x": float(x), "y": float(y), "drill": float(drill),
                      "z0": float(min(zs)), "z1": float(max(zs)), "plating": float(geom.via_plating),
                      "material": "copper", "role": "conductor", "net": net})
    for body in [geom.port] + list(geom.shorts):
        role = "port" if body.kind == "port" else "conductor"
        for j, (pg, z0, z1) in enumerate(body.boxes):
            part = ["post_a", "post_b", "bridge"][j] if j < 3 else f"part{j}"
            if body.kind == "port" and part == "bridge":
                ca, cb = body.boxes[0][0].centroid, body.boxes[1][0].centroid
                mx, my = (ca.x + cb.x) / 2, (ca.y + cb.y) / 2
                w = max(min(pg.bounds[2] - pg.bounds[0], pg.bounds[3] - pg.bounds[1]), 0.2e-3)
                for side, (c, label) in enumerate(((ca, "a"), (cb, "b"))):
                    half = shapely.LineString([(c.x, c.y), (mx, my)]).buffer(w / 2, cap_style="flat").union(
                        shapely.Point(c.x, c.y).buffer(w / 2, quad_segs=4)).intersection(pg)
                    for hp in _polys(half):
                        prims.append({"type": "prism", "name": ident(f"{body.name}_bridge_{label}"),
                                      "points": _ring(hp.exterior), "z0": float(z0), "z1": float(z1),
                                      "material": "copper", "role": role, "body": body.name})
                prims.append({"type": "cut", "name": ident(f"{body.name}_gap"), "x0": float(mx), "y0": float(my),
                              "ux": float(cb.x - ca.x), "uy": float(cb.y - ca.y), "z0": float(z0), "z1": float(z1),
                              "width": float(w), "role": "port_cut", "body": body.name})
                continue
            for hp in _polys(pg):
                prims.append({"type": "prism", "name": ident(f"{body.name}_{part}"), "points": _ring(hp.exterior),
                              "z0": float(z0), "z1": float(z1), "material": "copper", "role": role,
                              "body": body.name})
    x0, y0, x1, y1 = geom.region
    zs = [z for z, _ in geom.layers.values()]
    side = max(x1 - x0, y1 - y0)
    air = {"type": "box", "name": "air", "x": x0 - side, "y": y0 - side, "z": min(zs) - side, "width": x1 - x0 + 2 * side,
           "height": y1 - y0 + 2 * side, "depth": max(zs) - min(zs) + 2 * side, "material": "air", "role": "domain"}
    prims.append(air)
    port = geom.port
    pa_c, pb_c = port.term_a[0].centroid, port.term_b[0].centroid
    ztop = max(z + t / 2 for z, t in geom.layers.values())
    ex = [{"type": "current", "target": f"{port.name}.{port.names[0]}", "value": 1.0, "x": pa_c.x, "y": pa_c.y,
           "z": float(port.term_a[1]), "note": "DC conduction: 1 A into the port's plus pad (port body excluded)"},
          {"type": "ground", "target": f"{port.name}.{port.names[1]}", "x": pb_c.x, "y": pb_c.y,
           "z": float(port.term_b[1]), "note": "DC conduction: port minus pad at 0 V"},
          {"type": "loop_current", "target": ident(f"{port.name}_gap"), "value": 1.0,
           "note": "magnetostatics: 1 A around the loop, closed through the port body"},
          {"type": "open_boundary", "target": "air", "value": 0.0}]
    probes = [{"type": "global", "quantity": "R_dc"}, {"type": "global", "quantity": "L_dc"},
              {"type": "grid", "name": "H_map", "quantity": "H", "x0": x0, "x1": x1, "y0": y0, "y1": y1,
               "z": ztop + 1e-3, "nx": 41, "ny": 41, "exclude_within_m": 2e-4}]
    sig = 1 / 1.72e-8 if abs(geom.sigma - 1 / 1.72e-8) < 1 else geom.sigma
    return ReferenceModel(
        mid, description, "3d", "dc_conduction", 0.0, geometry=prims,
        materials=[{**COPPER, "sigma": sig}, AIR], excitations=ex, probes=probes,
        outputs=[{"quantity": "R_dc", "unit": "ohm", "how": "V(plus pad) / 1 A, port body excluded"},
                 {"quantity": "L_dc", "unit": "H", "how": "2 W / I^2 of the closed loop (port body included)"},
                 {"quantity": "H_map", "unit": "A/m", "file": f"{mid}_H.csv", "format": "x,y,z,Hx,Hy,Hz"}],
        parameters={"region_m": list(geom.region), "bbox_m": list(bbox), "layers": {k: list(v) for k, v in
                                                                                    geom.layers.items()},
                    "nets": sorted({n for (_, n) in geom.copper}), "via_plating": geom.via_plating,
                    "simplify_m": SIMPLIFY_M, "entities": entities},
        notes=list(geom.notes) + [
            "the region box is the tool's tier-2 cut (bbox grown by 3 x the board thickness); copper outside is "
            "ignored, as in tier 2",
            f"copper polygons simplified to {SIMPLIFY_M * 1e6:g} um (collinear vertices dropped)",
            "compare R_dc / L_dc with the run's results.json refinement (tier 2) and loop table (tier 1)"],
        reference={"kind": "board_region"})


def region_model(*, run: Path | None, board: Path | None, region: str, port: str | None, shorts: list[str],
                 nets: str | None, name: str | None) -> ReferenceModel:
    """The reference model of a board region for ``export-reference --run/--board --region``."""
    from ...board import load_board
    from ...solvers.fem3d_region import board_region_geometry
    from ...solvers.peec_board import HotLoop
    bbox = _parse_region(region)
    bpath = Path(board) if board is not None else _board_path(Path(run))
    if not bpath.exists():
        raise PcbEmError(f"board file not found: {bpath}")
    b = load_board(bpath)
    if port:
        pt, sh = _pad(port, "--port"), [_pad(s, "--short") for s in shorts]
    else:
        found = _loop_from_run(Path(run), bbox) if run is not None else None
        if found is None:
            raise PcbEmError("no hot loop in the region: give the loop as --port REF:PAD+:PAD- [--short REF:A:B ...] "
                             "(e.g. --port C4:1:2 --short Q1:2:3 --short Q2:2:3)")
        pt, sh = found
    for ref, *pads in [pt] + list(sh):
        for n in pads:
            pad = b.pad(ref, n)
            if pad is None:
                raise PcbEmError(f"pad {ref}.{n} not found on the board {bpath.name}")
            x, y = pad.at
            if not (bbox[0] <= x <= bbox[2] and bbox[1] <= y <= bbox[3]):
                raise PcbEmError(f"pad {ref}.{n} at ({x * 1e3:.2f}, {y * 1e3:.2f}) mm is outside --region {region}; "
                                 "the region must contain the loop's port and switch pads")
    loop = HotLoop(name or "region", pt, list(sh), nets=[n.strip() for n in nets.split(",")] if nets else [])
    geom = board_region_geometry(b, loop, bbox=bbox)
    mid = ident(name or "region_{:g}_{:g}_{:g}_{:g}".format(*(round(v * 1e3, 3) for v in bbox)).replace(".", "p"))
    return geometry_to_model(geom, mid=mid, bbox=bbox,
                             description=f"{bpath.name}: tier-2 region of the loop {pt[0]} ({pt[1]}/{pt[2]})"
                                         + (f" with switches {', '.join(s[0] for s in sh)}" if sh else "")
                                         + f", box {region} mm + 3 x board thickness",
                             entities={"board": str(bpath), "port": list(pt), "shorts": [list(s) for s in sh],
                                       "run": str(run) if run else None})


# ---------------------------------------------------------------------------------------------
# COMSOL (MPh / Java)
# ---------------------------------------------------------------------------------------------
def render_region_comsol(m: ReferenceModel, lang: str) -> str:
    """ec (Terminal 1 A / Ground on the port pads, port body excluded) for R_dc, then mf with a single-conductor
    coil over all copper and a gap feed on the port bridge cut for L_dc; both stationary."""
    from .comsol import COMP, GEOM, MESH, PHYS, SEL, ComsolScript
    cs = ComsolScript.__new__(ComsolScript)
    cs.m, cs.lang = m, lang
    cs.e = e = Emit(lang, "        " if lang == "java" else "")
    cs.cls = ident(f"{m.id}_comsol")
    cs.sel, cs.dim3, cs.outputs, cs.eps = {}, True, [], 1e-7
    from .common import outputs_of
    cs.outputs = outputs_of(m)
    cu = m.material("copper")
    e.c("---- parameters -------------------------------------------------------------------------")
    e.st('model.param().set("mesh_scale", "1", "element-size factor; 0.5 for the mesh-convergence check")')
    e.st(f'model.param().set("copper_sigma", {q(num(cu["sigma"]) + "[S/m]")}, "copper conductivity")')
    e.st(f'model.param().set("copper_er", {q(num(cu["er"]))}, "copper er")')
    e.st(f'model.param().set("copper_mur", {q(num(cu["mur"]))}, "copper mur")')
    e.st('model.param().set("I_loop", "1.0[A]", "loop / terminal current")')
    e.c("port pads (terminal faces) and the gap-feed cut of the port bridge, from the model JSON")
    for x in m.excitations:
        for key in ("x", "y", "z"):
            if key in x:
                e.st(f'model.param().set({q(ident(x["target"] + "_" + key))}, {q(num(x[key]) + "[m]")})')
    for g in m.geometry:
        if g["type"] == "cut":
            for key in ("x0", "y0", "ux", "uy", "z0", "z1", "width"):
                e.st(f'model.param().set({q(ident(g["name"] + "_" + key))}, {q(num(g[key]) + "[m]")})')
    for pr in m.probes:
        if pr["type"] == "grid":
            e.st(f'model.param().set("map_exclude", {q(num(pr["exclude_within_m"]) + "[m]")}, '
                 f'"verify excludes map points this close to copper")')
    e.blank()
    e.c("---- geometry: copper polygons extruded from work planes, vias, port/switch bodies, air box ----")
    e.st(f'{COMP.replace(".component(\"comp1\")", ".component()")}.create("comp1", {e.b(True)})')
    e.st(f'{COMP}.geom().create("geom1", 3)')
    e.st(f'{GEOM}.lengthUnit("m")')
    port_tags, copper_tags = [], []
    for k, g in enumerate(m.geometry):
        t = g["type"]
        if t in ("polygon", "prism"):
            if t == "polygon":
                z0, h = f'{num(g["z"])}-{num(g["thickness"])}/2', num(g["thickness"])
            else:
                z0, h = num(g["z0"]), f'{num(g["z1"])}-({num(g["z0"])})'
            wp = f"wp{k + 1}"
            e.st(f'{GEOM}.create({q(wp)}, "WorkPlane")')
            e.st(f'{GEOM}.feature({q(wp)}).label({q(g["name"])})')
            e.st(f'{GEOM}.feature({q(wp)}).set("quickz", {q(z0)})')
            e.st(f'{GEOM}.feature({q(wp)}).set("unite", {e.b(True)})')
            W = f'{GEOM}.feature({q(wp)}).geom()'
            rings = [g["points"]] + list(g.get("holes") or [])
            for j, ring in enumerate(rings):
                e.st(f'{W}.create({q(f"pol{j + 1}")}, "Polygon")')
                e.st(f'{W}.feature({q(f"pol{j + 1}")}).set("source", "vectors")')
                e.st(f'{W}.feature({q(f"pol{j + 1}")}).set("x", {q(" ".join(num(p[0]) for p in ring))})')
                e.st(f'{W}.feature({q(f"pol{j + 1}")}).set("y", {q(" ".join(num(p[1]) for p in ring))})')
            if len(rings) > 1:
                e.st(f'{W}.create("dif1", "Difference")')
                e.st(f'{W}.feature("dif1").selection("input").set("pol1")')
                e.st(f'{W}.feature("dif1").selection("input2").set({e.S(*(f"pol{j + 1}" for j in range(1, len(rings))))})')
            ext = f"ext{k + 1}"
            e.st(f'{GEOM}.create({q(ext)}, "Extrude")')
            e.st(f'{GEOM}.feature({q(ext)}).set("workplane", {q(wp)})')
            e.st(f'{GEOM}.feature({q(ext)}).selection("input").set({q(wp)})')
            e.st(f'{GEOM}.feature({q(ext)}).set("distance", {e.S(h)})')
            (port_tags if g.get("role") == "port" else copper_tags).append((ext, g))
        elif t == "via":
            for tag, r in ((f"via{k + 1}_o", f'{num(g["drill"])}/2'),
                           (f"via{k + 1}_i", f'{num(g["drill"])}/2-{num(g["plating"])}')):
                e.st(f'{GEOM}.create({q(tag)}, "Cylinder")')
                e.st(f'{GEOM}.feature({q(tag)}).set("r", {q(r)})')
                e.st(f'{GEOM}.feature({q(tag)}).set("h", {q(num(g["z1"]) + "-(" + num(g["z0"]) + ")")})')
                e.st(f'{GEOM}.feature({q(tag)}).set("pos", {e.D(g["x"], g["y"], g["z0"])})')
            e.c(f'{g["name"]}: plated barrel, drill {g["drill"]:g} m, plating {g["plating"]:g} m, '
                f'x {g["x"]:g} y {g["y"]:g} z {g["z0"]:g}..{g["z1"]:g}')
            e.st(f'{GEOM}.create({q(g["name"])}, "Difference")')
            e.st(f'{GEOM}.feature({q(g["name"])}).selection("input").set({q(f"via{k + 1}_o")})')
            e.st(f'{GEOM}.feature({q(g["name"])}).selection("input2").set({q(f"via{k + 1}_i")})')
            copper_tags.append((g["name"], g))
        elif t == "box":
            e.st(f'{GEOM}.create("air", "Block")')
            e.st(f'{GEOM}.feature("air").set("size", {e.D(g["width"], g["height"], g["depth"])})')
            e.st(f'{GEOM}.feature("air").set("pos", {e.D(g["x"], g["y"], g["z"])})')
    e.st(f'{GEOM}.run()')
    e.blank()
    e.c("---- selections ------------------------------------------------------------------------")
    def box(tag, dim, bb, label):  # noqa: E306
        cs.box_sel(tag, dim, bb, label=label)
    d = 1e-7
    ports = [g for _, g in port_tags]
    for i, (tag, g) in enumerate(copper_tags + port_tags):
        if g["type"] == "via":
            r = g["drill"] / 2
            bb = (g["x"] - r - d, g["y"] - r - d, g["z0"] - d, g["x"] + r + d, g["y"] + r + d, g["z1"] + d)
        else:
            xs, ys = [p[0] for p in g["points"]], [p[1] for p in g["points"]]
            z0 = g["z"] - g["thickness"] / 2 if g["type"] == "polygon" else g["z0"]
            z1 = g["z"] + g["thickness"] / 2 if g["type"] == "polygon" else g["z1"]
            bb = (min(xs) - d, min(ys) - d, z0 - d, max(xs) + d, max(ys) + d, z1 + d)
        box(f"sel_cu{i + 1}", 3, bb, g["name"])
    n_cu = len(copper_tags)
    e.st(f'{SEL}.create("sel_copper", "Union")')
    e.st(f'{COMP}.selection("sel_copper").set("entitydim", 3)')
    e.st(f'{COMP}.selection("sel_copper").set("input", {e.S(*(f"sel_cu{i + 1}" for i in range(n_cu)))})')
    e.st(f'{SEL}.create("sel_loop", "Union")')
    e.st(f'{COMP}.selection("sel_loop").set("entitydim", 3)')
    e.st(f'{COMP}.selection("sel_loop").set("input", {e.S(*(f"sel_cu{i + 1}" for i in range(len(copper_tags) + len(port_tags))))})')
    exc = {x["type"]: x for x in m.excitations}
    for key, tag in (("current", "sel_term_plus"), ("ground", "sel_term_minus")):
        x = exc[key]
        post = next(g for g in ports if g["name"].endswith("post_" + ("a" if key == "current" else "b")))
        xs, ys = [p[0] for p in post["points"]], [p[1] for p in post["points"]]
        box(tag, 2, (min(xs) - d, min(ys) - d, x["z"] - d, max(xs) + d, max(ys) + d, x["z"] + d),
            f'{x["target"]}: pad face under the port body')
    cut = next(g for g in m.geometry if g["type"] == "cut")
    import math as _m
    L = _m.hypot(cut["ux"], cut["uy"]) or 1.0
    hw = cut["width"]
    nx, ny = -cut["uy"] / L, cut["ux"] / L
    box("sel_gap", 2, (cut["x0"] - abs(nx) * hw - 2e-6, cut["y0"] - abs(ny) * hw - 2e-6, cut["z0"] - d,
                       cut["x0"] + abs(nx) * hw + 2e-6, cut["y0"] + abs(ny) * hw + 2e-6, cut["z1"] + d),
        "gap-feed cut in the port bridge")
    e.blank()
    e.c("---- materials -----------------------------------------------------------------------")
    for tag, mat, sel in (("mat_air", m.material("air"), None), ("mat_copper", cu, "sel_loop")):
        M = f'{COMP}.material({q(tag)})'
        e.st(f'{COMP}.material().create({q(tag)}, "Common")')
        e.st(f'{M}.propertyGroup("def").set("relpermittivity", {e.S(num(mat["er"]))})')
        e.st(f'{M}.propertyGroup("def").set("electricconductivity", {e.S(num(mat["sigma"]) + "[S/m]")})')
        e.st(f'{M}.propertyGroup("def").set("relpermeability", {e.S(num(mat["mur"]))})')
        e.st(f'{M}.selection().all()' if sel is None else f'{M}.selection().named({q(sel)})')
    e.blank()
    e.c("---- physics: ec on the copper (port body excluded) for R_dc; mf coil around the loop for L_dc ----")
    e.st(f'{PHYS}.create("ec", "ConductiveMedia", "geom1")')
    e.st(f'{COMP}.physics("ec").selection().named("sel_copper")')
    e.st(f'{COMP}.physics("ec").create("term1", "Terminal", 2)')
    e.st(f'{COMP}.physics("ec").feature("term1").selection().named("sel_term_plus")')
    e.st(f'{COMP}.physics("ec").feature("term1").set("TerminalType", "Current")')
    e.st(f'{COMP}.physics("ec").feature("term1").set("I0", "I_loop")')
    e.st(f'{COMP}.physics("ec").create("gnd1", "Ground", 2)')
    e.st(f'{COMP}.physics("ec").feature("gnd1").selection().named("sel_term_minus")')
    e.st(f'{COMP}.cpl().create("ave_plus", "Average")')
    e.st(f'{COMP}.cpl("ave_plus").selection().geom("geom1", 2)')
    e.st(f'{COMP}.cpl("ave_plus").selection().named("sel_term_plus")')
    e.st(f'{PHYS}.create("mf", "InductionCurrents", "geom1")')
    e.st(f'{COMP}.physics("mf").create("coil1", "Coil", 3)')
    e.st(f'{COMP}.physics("mf").feature("coil1").selection().named("sel_loop")')
    e.st(f'{COMP}.physics("mf").feature("coil1").set("ConductorModel", "Single")')
    e.st(f'{COMP}.physics("mf").feature("coil1").set("coilExcitation", "Current")')
    e.st(f'{COMP}.physics("mf").feature("coil1").set("ICoil", "I_loop")')
    e.st(f'{COMP}.physics("mf").feature("coil1").create("gf1", "GapFeed", 2)')
    e.st(f'{COMP}.physics("mf").feature("coil1").feature("gf1").selection().named("sel_gap")')
    e.st(f'{COMP}.physics("mf").create("gfa1", "GaugeFixingA", 3)')
    e.st(f'{COMP}.physics("mf").feature("gfa1").selection().all()')
    e.st(f'{COMP}.cpl().create("intop_all", "Integration")')
    e.st(f'{COMP}.cpl("intop_all").selection().all()')
    e.blank()
    e.c("---- mesh and study ----------------------------------------------------------------------")
    e.st(f'{COMP}.mesh().create("mesh1")')
    e.st(f'{MESH}.create("fm1", "FreeTet")')
    e.st(f'{MESH}.feature("size").set("hauto", 3)')
    e.st(f'{MESH}.feature("fm1").create("size1", "Size")')
    e.st(f'{MESH}.feature("fm1").feature("size1").selection().geom("geom1", 3)')
    e.st(f'{MESH}.feature("fm1").feature("size1").selection().named("sel_loop")')
    e.st(f'{MESH}.feature("fm1").feature("size1").set("custom", "on")')
    e.st(f'{MESH}.feature("fm1").feature("size1").set("hmaxactive", {e.b(True)})')
    e.st(f'{MESH}.feature("fm1").feature("size1").set("hmax", "0.0005*mesh_scale")')
    e.st('model.study().create("std1")')
    e.st('model.study("std1").create("stat", "Stationary")')
    build = e.lines
    e.lines = []
    e.st('model.study("std1").run()')
    cs._evalg("Vplus", "gev_V", "ave_plus(V)", "V")
    cs._evalg("W", "gev_W", "intop_all(mf.Wm)", "J")
    e.st('add("R_dc", "ohm", Vplus/1.0)')
    e.st('add("L_dc", "H", 2*W/(1.0*1.0))')
    e.c("consistency check: COMSOL's coil inductance next to the energy-based value")
    e.st(('addCoilInductance' if cs.lang == "java" else 'add_coil_inductance') + '(model, "L_dc", "dset1", 2*W/(1.0*1.0))')
    cs._grid_export("dset1")
    cs._finish()
    solve = e.lines
    # assemble with the generic preamble / layout of ComsolScript
    cs.e.lines = []
    header = cs.header()
    if lang == "java":
        # the JVM limits a method to 64 kB of bytecode: the build is split into parts of 200 statements
        parts = [build[i:i + 200] for i in range(0, len(build), 200)]
        methods = "".join(f"    static void buildPart{k + 1}(Model model) {{\n" + "\n".join(ls) + "\n    }\n\n"
                          for k, ls in enumerate(parts))
        calls = "".join(f"        buildPart{k + 1}(model);\n" for k in range(len(parts)))
        return (header + "\n" + cs.preamble_java_top() + "\n" + f"public class {cs.cls} {{\n\n{cs.java_helpers()}\n"
                + methods +
                "    public static Model build(double meshScale) {\n"
                '        Model model = ModelUtil.create("Model");\n'
                + calls +
                '        model.param().set("mesh_scale", Double.toString(meshScale));\n'
                "        return model;\n    }\n\n"
                "    public static void solveAndWrite(Model model) throws IOException {\n"
                + "\n".join(solve) + "\n    }\n\n"
                "    public static void main(String[] args) throws IOException {\n"
                "        double meshScale = args.length > 0 ? Double.parseDouble(args[0]) : 1.0;\n"
                "        OUT.mkdirs();\n        Model model = build(meshScale);\n"
                '        model.component("comp1").mesh("mesh1").run();\n        solveAndWrite(model);\n'
                '        model.save(new File(OUT, BENCHMARK_ID + ".mph").getAbsolutePath());\n    }\n}\n')
    ind = lambda ls: "\n".join(("    " + l) if l else "" for l in ls)  # noqa: E731
    return (header + "\n" + cs.preamble_python() + "\n\n" + "def build(model, mesh_scale=1.0):\n"
            + ind(build) + "\n    model.param().set(\"mesh_scale\", repr(float(mesh_scale)))\n"
            '    model.component("comp1").mesh("mesh1").run()\n\n\n'
            "def solve_and_write(model):\n" + ind(solve) + '\n\n\nif __name__ == "__main__":\n    main()\n')


# ---------------------------------------------------------------------------------------------
# PyAEDT
# ---------------------------------------------------------------------------------------------
REGION_RUN = r'''

def build(app, with_port_body):
    """Copper polygons (swept sheets), via barrels (tubes), bodies and the air box."""
    cu = material(app, "copper")
    names = []
    for g in GEOMETRY:
        if g["type"] in ("polygon", "prism"):
            if g.get("role") == "port" and not with_port_body:
                continue
            z0 = g["z"] - g["thickness"] / 2 if g["type"] == "polygon" else g["z0"]
            h = g["thickness"] if g["type"] == "polygon" else g["z1"] - g["z0"]
            pts = [[p[0], p[1], z0] for p in g["points"]]
            sheet = app.modeler.create_polyline(points=pts + [pts[0]], cover_surface=True, close_surface=True,
                                                name=g["name"], material=cu)
            app.modeler.sweep_along_vector(sheet, [0.0, 0.0, h])
            for k, hole in enumerate(g.get("holes") or []):
                hp = [[p[0], p[1], z0] for p in hole]
                hs = app.modeler.create_polyline(points=hp + [hp[0]], cover_surface=True, close_surface=True,
                                                 name=g["name"] + "_h%d" % k)
                app.modeler.sweep_along_vector(hs, [0.0, 0.0, h])
                app.modeler.subtract(sheet.name, [hs.name], keep_originals=False)
            names.append(sheet.name)
        elif g["type"] == "via":
            o = app.modeler.create_cylinder(orientation="Z", origin=[g["x"], g["y"], g["z0"]], radius=g["drill"] / 2,
                                            height=g["z1"] - g["z0"], name=g["name"], material=cu)
            i = app.modeler.create_cylinder(orientation="Z", origin=[g["x"], g["y"], g["z0"]],
                                            radius=g["drill"] / 2 - g["plating"], height=g["z1"] - g["z0"],
                                            name=g["name"] + "_hole")
            app.modeler.subtract(o.name, [i.name], keep_originals=False)
            names.append(o.name)
    loop = app.modeler.unite(names)
    a = next(g for g in GEOMETRY if g.get("role") == "domain")
    air = app.modeler.create_box(origin=[a["x"], a["y"], a["z"]], sizes=[a["width"], a["height"], a["depth"]],
                                 name="air", material="vacuum")
    app.modeler.subtract(air.name, [loop], keep_originals=True)
    return loop


def run(version, non_graphical):
    from ansys.aedt.core import Maxwell3d
    from ansys.aedt.core.modules.boundary.maxwell_boundary import MatrixMagnetostatic, SourceMagnetostatic

    project = str(OUT / (BENCHMARK_ID + ".aedt"))
    exc = {x["type"]: x for x in EXCITATIONS}
    # 1) DC conduction: 1 A into the plus pad, minus pad at 0 V (port body excluded) -> R_dc
    app = Maxwell3d(project=project, design=BENCHMARK_ID + "_dc", solution_type="DC Conduction", version=version,
                    non_graphical=non_graphical, new_desktop=True)
    app.modeler.model_units = "meter"
    loop = build(app, with_port_body=False)
    plus = app.modeler.get_faceid_from_position([exc["current"]["x"], exc["current"]["y"], exc["current"]["z"]],
                                                assignment=loop)
    minus = app.modeler.get_faceid_from_position([exc["ground"]["x"], exc["ground"]["y"], exc["ground"]["z"]],
                                                 assignment=loop)
    app.assign_current([plus], amplitude=exc["current"]["value"], name="I_plus")
    app.assign_voltage([minus], amplitude=0.0, name="gnd_minus")
    setup_adaptive(app, passes=12, error=0.2)
    app.analyze_setup("Setup1")
    v = sample(app, "Voltage", [[exc["current"]["x"], exc["current"]["y"], exc["current"]["z"] - 1e-6]],
               tag="Vplus")[0][3]
    add("R_dc", "ohm", v / exc["current"]["value"])
    # 2) magnetostatic: 1 A around the closed loop (current sheet across the port bridge) -> L_dc, H map
    app = Maxwell3d(project=project, design=BENCHMARK_ID + "_L", solution_type="Magnetostatic", version=version,
                    non_graphical=non_graphical, new_desktop=False)
    app.modeler.model_units = "meter"
    loop = build(app, with_port_body=True)
    cut = next(g for g in GEOMETRY if g["type"] == "cut")
    L = math.hypot(cut["ux"], cut["uy"])
    nx, ny = -cut["uy"] / L, cut["ux"] / L
    w = cut["width"]
    p0 = [cut["x0"] - nx * w, cut["y0"] - ny * w, cut["z0"]]
    p1 = [cut["x0"] + nx * w, cut["y0"] + ny * w, cut["z0"]]
    pts = [p0, p1, [p1[0], p1[1], cut["z1"]], [p0[0], p0[1], cut["z1"]]]
    sheet = app.modeler.create_polyline(points=pts + [pts[0]], cover_surface=True, close_surface=True,
                                        name="current_sheet")
    src = app.assign_current([sheet.name], amplitude=exc["loop_current"]["value"], solid=True, name="I_loop")
    app.assign_matrix(MatrixMagnetostatic(signal_sources=[SourceMagnetostatic(name=src.name)], group_sources=[],
                                          matrix_name="Matrix1"))
    setup_adaptive(app, passes=12, error=0.2)
    app.analyze_setup("Setup1")
    add("L_dc", "H", matrix_value(app, "Matrix1.L(I_loop,I_loop)"))
    for g in PROBES:
        if g["type"] == "grid":
            grid_map(app, "H", g)
    write_csv(app, "Maxwell 3D DC conduction + magnetostatic, adaptive 0.2 % energy error")
    app.save_project()
    app.release_desktop(close_projects=False, close_desktop=True)
'''


def render_region_pyaedt(m: ReferenceModel) -> str:
    """PyAEDT script of a board region (DC conduction for R_dc, magnetostatic for L_dc and the H map)."""
    from .pyaedt_gen import HELPERS, _lit
    head = "\n".join([
        f'"""{m.id}: {m.description}',
        f"Generated by pcb-em-sim export-reference from {m.id}_model.json (schema pcbem.reference_model/1).",
        "Solver: Ansys Maxwell 3D (DC Conduction for R_dc; Magnetostatic for L_dc and the H map) via PyAEDT 1.11.",
        "",
        "How to run (Ansys Electronics Desktop 2024 R2 or newer, Maxwell licence):",
        "    pip install pyaedt==1.11.0",
        f"    python {m.id}_pyaedt.py [--version 2025.2] [--non-graphical]",
        f"It writes refs/{m.id}.csv (header {CSV_HEADER}) and refs/{m.id}_H.csv.",
        "Compare R_dc and L_dc with the run's results.json (refinements: tier 2; tables.loop_inductance: tier 1).",
        "",
        "What to check: the copper polygons sweep without self-intersection errors (AEDT reports them); the",
        "current sheet cuts the port bridge completely; L converged over the adaptive passes.",
        "Tool notes:",
        *[f"  - {n}" for n in m.notes],
        '"""'])
    body = f'''import argparse
import csv
import math
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = Path(os.environ.get("PCBEM_REFS_DIR") or HERE / "refs")   # run_all_* set it per solver
BENCHMARK_ID = {q(m.id)}
CSV_HEADER = "{CSV_HEADER}"
MU0 = 4e-7 * math.pi

# ---- the model (pcbem.reference_model/1), SI units --------------------------------------------------------
GEOMETRY = {_lit(m.geometry)}
MATERIALS = {_lit(m.materials)}
EXCITATIONS = {_lit(m.excitations)}
PROBES = {_lit(m.probes)}
MAT = {{mt["name"]: mt for mt in MATERIALS}}
'''
    main = '''

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--version", default=None, help="AEDT version, e.g. 2025.2 (default: latest installed)")
    ap.add_argument("--non-graphical", action="store_true", help="run AEDT without its GUI")
    args = ap.parse_args(argv)
    OUT.mkdir(parents=True, exist_ok=True)
    run(args.version, args.non_graphical)


if __name__ == "__main__":
    main()
'''
    return head + "\n" + body + HELPERS + REGION_RUN + main
