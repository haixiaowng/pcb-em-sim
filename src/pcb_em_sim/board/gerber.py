"""Gerber RS-274X/X2 + Excellon importer (via gerbonara).

* Layers are identified by gerbonara's ``LayerStack`` from X2 file attributes (``%TF.FileFunction``)
  or file names; copper layers are named like KiCad's (``F.Cu``, ``In1.Cu``, ..., ``B.Cu``).
* Flashes, draws, arcs and regions are rendered to Shapely and combined in file order with their
  polarity (dark adds, clear removes).
* X2 object attributes, when present, give nets (``.N``) and component pins (``.P``); copper islands
  (e.g. pours, whose region attributes gerbonara does not keep) inherit the net of the netted features
  they contain. Without X2 attributes the board has no nets and the DC solver works on connectivity
  islands.
* Excellon PTH/NPTH holes (and slots) are read from the drill files; the outline from the profile
  (Edge.Cuts) layer.
* The stackup comes from a ``.gbrjob`` file (MaterialStackup) if present; otherwise the report's
  defaults are used and flagged.

Coordinates: Gerber is y-up; the model is KiCad's y-down frame, so ``y_model = -y_gerber`` (metres).
The origin is the Gerber file's origin (KiCad's aux origin if it was used for plotting).
"""
from __future__ import annotations

import math
import warnings
from collections import Counter, defaultdict
from pathlib import Path

import shapely
from shapely.geometry import MultiPolygon, Polygon
from shapely.strtree import STRtree

from ..errors import InputFileError
from . import geometry as G
from .model import (SOURCE_FILE, Board, CopperLayer, CopperShape, Footprint, Hole, Net, OutlineSegment, Pad,
                    SourceInfo)
from .stackup import apply_file_stackup, read_gbrjob

MM = 1e-3
_FLIP = [1.0, 0.0, 0.0, -1.0, 0.0, 0.0]


def _flip(g):
    return shapely.affinity.affine_transform(g, _FLIP)


def _prim_geom(p):
    """Shapely geometry (metres, Gerber y-up frame) of one gerbonara graphic primitive in mm."""
    import gerbonara.graphic_primitives as gp

    if isinstance(p, gp.Circle):
        return G.circle_polygon((p.x * MM, p.y * MM), p.r * MM)
    if isinstance(p, gp.Line):
        return G.stroke([(p.x1 * MM, p.y1 * MM), (p.x2 * MM, p.y2 * MM)], p.width * MM)
    if isinstance(p, gp.Arc):
        c = (p.cx * MM, p.cy * MM)
        s = (p.x1 * MM, p.y1 * MM)
        e = (p.x2 * MM, p.y2 * MM)
        r = math.dist(c, s)
        a0 = math.atan2(s[1] - c[1], s[0] - c[0])
        a1 = math.atan2(e[1] - c[1], e[0] - c[0])
        if p.clockwise:
            sweep = -((a0 - a1) % (2 * math.pi))
        else:
            sweep = (a1 - a0) % (2 * math.pi)
        if abs(sweep) < 1e-12:
            sweep = -2 * math.pi if p.clockwise else 2 * math.pi
        pts = G.arc_points(c, r, a0, sweep)
        return G.stroke(pts, p.width * MM)
    if isinstance(p, gp.Rectangle):
        return _arcpoly(p.to_arc_poly())
    if isinstance(p, gp.ArcPoly):
        return _arcpoly(p)
    return None


def _arcpoly(ap):
    a = ap.approximate_arcs(max_error=1e-3) if ap.arc_centers else ap
    pts = [(x * MM, y * MM) for x, y in a.outline]
    return G.polygon_from_ring(pts) if len(pts) >= 3 else None


def _layer_name(i: int, n: int) -> str:
    return "F.Cu" if i == 0 else ("B.Cu" if i == n - 1 else f"In{i}.Cu")


def read_gerber(folder: str | Path) -> Board:
    """Import a folder of Gerber + Excellon files (optionally with a ``.gbrjob``)."""
    from gerbonara import LayerStack
    from gerbonara.utils import MM as GMM

    folder = Path(folder)
    with warnings.catch_warnings(record=True) as wlist:
        warnings.simplefilter("always")
        try:
            stack = LayerStack.open_dir(folder)
        except Exception as e:  # noqa: BLE001 - gerbonara raises many types
            names = sorted(p.name for p in folder.rglob("*") if p.is_file())
            what = ("no Gerber layer could be identified" if "mapping" in str(e)
                    else f"cannot read the Gerber/Excellon files ({e})")
            raise InputFileError(folder, f"{what}; files found: {', '.join(names[:12]) or 'none'}",
                                 "give RS-274X Gerbers with X2 FileFunction attributes or KiCad/Altium/Eagle file "
                                 "names (e.g. board-F_Cu.gbr, .gtl/.gbl/.g1) plus the Excellon drill files") from None
    cu = list(stack.copper_layers)
    if not cu:
        raise InputFileError(folder, "no copper layers recognised among the Gerber files",
                             "name them like KiCad (-F_Cu.gbr, -In1_Cu.gbr, -B_Cu.gbr) or use X2 FileFunction attributes")
    files = sorted(str(p) for p in folder.rglob("*") if p.is_file())
    gen = stack.generator or ""
    board = Board(SourceInfo(str(folder), "gerber", "RS-274X/X2", str(gen), files), name=_board_name(cu, folder))
    n = len(cu)
    for i, ((side, _), gf) in enumerate(cu):
        nm = _layer_name(i, n)
        board.copper_layers.append(CopperLayer(nm, i, kind="signal", aliases=(str(side),)))
    board.meta["gerber_files"] = {_layer_name(i, n): Path(str(gf.original_path or "")).name for i, (_, gf) in enumerate(cu)}

    # ---- copper features -------------------------------------------------------------------
    netted = 0
    pin_pads: dict[str, list[tuple[str, str, str, object]]] = defaultdict(list)  # ref -> (pin, net, layer, geom)
    via_pads: dict[tuple[float, float], list[tuple[str, float, str]]] = defaultdict(list)  # X2 ViaPad flashes
    for i, ((side, _), gf) in enumerate(cu):
        lname = board.copper_layers[i].name
        feats: list[tuple[bool, object, str]] = []
        for obj in gf.objects:
            attrs = obj.attrs if isinstance(getattr(obj, "attrs", None), dict) else {}
            net = ""
            if ".N" in attrs and attrs[".N"]:
                net = str(attrs[".N"][0])
                if net in ("N/C", ""):
                    net = ""
            for p in obj.to_primitives(GMM):
                g = _prim_geom(p)
                if g is None or g.is_empty:
                    continue
                feats.append((bool(p.polarity_dark), g, net))
            if net:
                netted += 1
            if type(obj).__name__ == "Flash" and _aper_function(obj) == "ViaPad":
                ap_w = _flash_size(obj)
                via_pads[(round(obj.x * _unit_mm(obj) * MM, 7), round(-obj.y * _unit_mm(obj) * MM, 7))].append((lname, ap_w, net))
            if ".P" in attrs and attrs[".P"] and type(obj).__name__ == "Flash":
                ref, pin = str(attrs[".P"][0]), str(attrs[".P"][1]) if len(attrs[".P"]) > 1 else ""
                pin_pads[ref].append((pin, net, lname, obj))
        _install_layer(board, lname, feats)

    board.has_nets = netted > 0
    if board.has_nets:
        for s in board.shapes:
            if s.net and s.net not in board.nets:
                board.nets[s.net] = Net(len(board.nets) + 1, s.net)
        board.warn("nets read from Gerber X2 object attributes (.N); copper pours inherit the net of the pads and "
                   "tracks they contain")
    else:
        board.warn("Gerber files carry no netlist (no X2 .N attributes): nets are unknown; the DC solver uses "
                   "connectivity islands of the copper instead")

    # ---- components from X2 .P pin attributes ------------------------------------------------
    for ref, pins in sorted(pin_pads.items()):
        pads: list[Pad] = []
        for pin, net, lname, obj in pins:
            u = _unit_mm(obj)
            at = (round(obj.x * u * MM, 9), round(-obj.y * u * MM, 9))
            same = next((p for p in pads if p.number == pin and math.dist(p.at, at) < 1e-6), None)
            if same is not None:  # the same pin on another layer (through-hole)
                if lname not in same.layers:
                    same.layers.append(lname)
                    same.kind = "thru_hole"
                continue
            parts = [_prim_geom(pr) for pr in obj.to_primitives(GMM)]
            parts = [q for q in parts if q is not None and not q.is_empty]
            outline: list = []
            if parts:
                g = _flip(shapely.union_all(parts))
                if g.geom_type == "MultiPolygon":
                    g = max(g.geoms, key=lambda q: q.area)
                if g.geom_type == "Polygon":
                    outline = [(float(a), float(b)) for a, b in g.exterior.coords[:-1]]
            pads.append(Pad(ref, pin, "smd", "flash", at, (_flash_size(obj), _flash_size(obj)), 0.0, [lname], net,
                            outline=outline, copper_in_shapes=True))
        xs = [p.at[0] for p in pads]
        ys = [p.at[1] for p in pads]
        side = "bottom" if all(pl[2] == board.copper_layers[-1].name for pl in pins) else "top"
        fp = Footprint(ref, "", ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2), 0.0, side)
        fp.bbox = (min(xs), min(ys), max(xs), max(ys))
        fp.pads = pads  # copper_in_shapes: their copper is already in the layer features
        board.footprints.append(fp)
    if pin_pads:
        board.warn(f"{len(pin_pads)} components located from Gerber X2 pin attributes (.P): position = centre of "
                   "their pads, rotation and value unknown")

    # ---- drills ------------------------------------------------------------------------------
    drills = []
    if stack.drill_pth is not None:
        drills.append((stack.drill_pth, True))
    if stack.drill_npth is not None:
        drills.append((stack.drill_npth, False))
    if getattr(stack, "drill_mixed", None) is not None:
        drills.append((stack.drill_mixed, None))
    for df in getattr(stack, "_drill_layers", []) or []:  # drill files gerbonara could not classify
        if all(df is not d for d, _ in drills):
            drills.append((df, None))
    for df, plated in drills:
        npth_d = _nonplated_diameters(df) if plated is None else set()
        name = Path(str(df.original_path or "")).name.upper()
        for obj in df.objects:
            tool = getattr(obj, "aperture", None)
            if plated is not None:
                pl = plated
            elif getattr(tool, "plated", None) is not None:
                pl = bool(tool.plated)
            elif "NPTH" in name or "NON" in name and "PLATED" in name:
                pl = False
            else:
                dia = round(float(getattr(tool, "diameter", 0.0) or 0.0), 4)
                pl = dia not in npth_d
            for p in obj.to_primitives(GMM):
                import gerbonara.graphic_primitives as gp
                if isinstance(p, gp.Circle):
                    board.holes.append(Hole((p.x * MM, -p.y * MM), 2 * p.r * MM, pl))
                elif isinstance(p, gp.Line):
                    board.holes.append(Hole((p.x1 * MM, -p.y1 * MM), p.width * MM, pl, end=(p.x2 * MM, -p.y2 * MM)))
    if not drills:
        board.warn("no Excellon drill file found: holes and vias are unknown")
    # vias: plated holes not inside a component pad are reported as vias (through, all layers)
    _derive_vias(board, via_pads)

    # ---- outline -----------------------------------------------------------------------------
    if stack.outline is not None:
        for obj in stack.outline.objects:
            for p in obj.to_primitives(GMM):
                import gerbonara.graphic_primitives as gp
                if isinstance(p, gp.Line):
                    board.outline.append(OutlineSegment([(p.x1 * MM, -p.y1 * MM), (p.x2 * MM, -p.y2 * MM)], p.width * MM))
                elif isinstance(p, gp.Arc):
                    g = _arc_centerline(p)
                    board.outline.append(OutlineSegment(g, p.width * MM))
                elif isinstance(p, gp.ArcPoly):
                    a = p.approximate_arcs(max_error=1e-3) if p.arc_centers else p
                    pts = [(x * MM, -y * MM) for x, y in a.outline]
                    board.outline.append(OutlineSegment(pts + pts[:1], 0.0))
    else:
        board.warn("no board outline (profile / Edge.Cuts) layer found; the board size is taken from the copper")

    # ---- stackup: .gbrjob ----------------------------------------------------------------------
    jobs = sorted(folder.rglob("*.gbrjob"))
    if jobs:
        job = read_gbrjob(jobs[0])
        names = [L.name for L in job["layers"] if L.type == "copper"]
        if len(names) == len(board.copper_layers) and len(set(names)) == len(names):
            for cl, nm in zip(board.copper_layers, names):  # the designer's layer names (e.g. Top, GND)
                if nm and nm != cl.name:
                    cl.aliases = tuple(sorted(set(cl.aliases) | {cl.name}))
                    cl.name = nm
            for s_ in board.shapes:
                s_.layer = {a: c.name for c in board.copper_layers for a in c.aliases}.get(s_.layer, s_.layer)
            for v in board.vias:
                v.layers = list(board.copper_layer_names)
        if job.get("project"):
            board.name = job["project"]
        if job["layers"]:
            apply_file_stackup(board, job["layers"], job["thickness_m"], f"{jobs[0].name}")
            board.meta["stackup_origin"] = f"gbrjob {jobs[0].name}"
        elif job["thickness_m"]:
            board.thickness_m = job["thickness_m"]
            board.thickness_source = SOURCE_FILE
        board.source.files.append(str(jobs[0]))
        board.meta["stackup_reason"] = f"{jobs[0].name} has no complete MaterialStackup"
    else:
        board.meta["stackup_reason"] = "Gerber input without a .gbrjob file (no stackup data)"
    other = [str(w.message) for w in wlist if "header statement found after end of header" not in str(w.message)]
    for m in other[:5]:
        board.warn(f"gerber reader: {m}")
    return board


def _board_name(cu, folder: Path) -> str:
    """Common prefix of the copper file names (KiCad: <board>-F_Cu.gbr), else the folder name."""
    import os
    stems = [Path(str(gf.original_path or "")).stem for _, gf in cu]
    pre = os.path.commonprefix(stems).rstrip("-_. ")
    return pre if len(pre) >= 3 else folder.name


def _arc_centerline(p):
    c = (p.cx * MM, p.cy * MM)
    s = (p.x1 * MM, p.y1 * MM)
    e = (p.x2 * MM, p.y2 * MM)
    r = math.dist(c, s)
    a0 = math.atan2(s[1] - c[1], s[0] - c[0])
    a1 = math.atan2(e[1] - c[1], e[0] - c[0])
    sweep = -((a0 - a1) % (2 * math.pi)) if p.clockwise else (a1 - a0) % (2 * math.pi)
    if abs(sweep) < 1e-12:
        sweep = 2 * math.pi
    return [(x, -y) for x, y in G.arc_points(c, r, a0, sweep)]


def _install_layer(board: Board, lname: str, feats: list[tuple[bool, object, str]]) -> None:
    """Resolve polarity and nets for one layer and store the result as island shapes."""
    if not feats:
        return
    has_clear = any(not d for d, _, _ in feats)
    if has_clear:
        g = G._apply_ordered(Polygon(), [(d, gg) for d, gg, _ in feats])
    else:
        g = shapely.union_all([gg for _, gg, _ in feats])
    g = _flip(G._polygonal(g))
    islands = list(g.geoms) if isinstance(g, MultiPolygon) else ([g] if not g.is_empty else [])
    netted = [(net, _flip(gg)) for d, gg, net in feats if d and net]
    net_of = [""] * len(islands)
    if netted and islands:
        tree = STRtree(islands)
        votes: list[Counter] = [Counter() for _ in islands]
        for net, gg in netted:
            pt = gg.representative_point()
            for k in tree.query(pt, predicate="intersects"):
                votes[int(k)][net] += 1
        conflicts = 0
        for k, v in enumerate(votes):
            if v:
                net_of[k] = v.most_common(1)[0][0]
                if len(v) > 1:
                    conflicts += 1
        if conflicts:
            board.warn(f"{lname}: {conflicts} copper island(s) touch features of more than one net "
                       "(short or attribute error); the majority net is used")
    for isl, net in zip(islands, net_of):
        board.shapes.append(CopperShape(lname, net, geom=isl, origin="gerber"))


def _nonplated_diameters(df) -> set[float]:
    """Tool diameters (file units) that the Excellon X2 comments mark as non-plated and no plated tool uses."""
    import re
    try:
        text = Path(str(df.original_path)).read_text(errors="replace")
    except OSError:
        return set()
    plated, npth = set(), set()
    state = None
    for line in text.splitlines():
        m = re.search(r"TA\.AperFunction,(NonPlated|Plated)", line)
        if m:
            state = m.group(1)
            continue
        m = re.match(r"T\d+C([\d.]+)", line.strip())
        if m and state:
            (npth if state == "NonPlated" else plated).add(round(float(m.group(1)), 4))
            state = None
    return npth - plated


def _aper_function(obj) -> str:
    ap = getattr(obj, "aperture", None)
    for k, v in (getattr(ap, "attrs", None) or ()):
        if k == ".AperFunction" and v:
            return str(v[0])
    return ""


def _unit_mm(obj) -> float:
    return 25.4 if "inch" in str(getattr(obj, "unit", "mm")).lower() else 1.0


def _flash_size(obj) -> float:
    ap = obj.aperture
    for a in ("diameter", "w"):
        v = getattr(ap, a, None)
        if v:
            return float(v) * (25.4 if "inch" in str(getattr(ap, "unit", "mm")).lower() else 1.0) * MM
    return 0.0


def _derive_vias(board: Board, via_pads: dict | None = None) -> None:
    """Vias: plated holes under X2 ``ViaPad`` flashes (exact span, pad size and net); without X2 data,
    plated round holes <= 0.6 mm that are not component pins (through vias)."""
    from .model import Via
    names = board.copper_layer_names
    if via_pads:
        tree = STRtree([shapely.Point(h.at) for h in board.holes]) if board.holes else None
        for (x, y), entries in via_pads.items():
            layers = [L for L in names if any(e[0] == L for e in entries)]
            span = names[names.index(layers[0]): names.index(layers[-1]) + 1]
            drill = 0.0
            if tree is not None:
                hits = tree.query(shapely.Point(x, y).buffer(5e-6), predicate="intersects")
                if len(hits):
                    drill = board.holes[int(hits[0])].diameter
            net = next((e[2] for e in entries if e[2]), "")
            board.vias.append(Via((x, y), max(e[1] for e in entries), drill, span, net,
                                  "through" if len(span) == len(names) else "blind"))
        board.meta["via_source"] = "Gerber X2 ViaPad flashes"
        return
    board.meta["via_source"] = "plated holes <= 0.6 mm that are not pins (heuristic)"
    pin_pts = [p.at for f in board.footprints for p in f.pads]
    tree = STRtree([shapely.Point(p) for p in pin_pts]) if pin_pts else None
    for h in board.holes:
        if not h.plated or h.end is not None:
            continue
        if tree is not None and len(tree.query(shapely.Point(h.at).buffer(max(h.diameter / 2, 1e-5)), predicate="intersects")):
            continue
        if h.diameter > 0.6e-3:  # larger plated holes are component pins without X2 data
            continue
        board.vias.append(Via(h.at, h.diameter, h.diameter, list(names), "", "through"))
    if board.vias:
        board.warn(f"{len(board.vias)} vias inferred from plated holes <= 0.6 mm that are not component pins "
                   "(Gerber has no via objects); via pad diameters are taken from the copper")
