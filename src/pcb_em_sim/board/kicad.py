"""KiCad ``.kicad_pcb`` importer (KiCad 5 to 9) with our own s-expression parser.

Handles both generations of the format:

* KiCad 5 (``version 20171130``): ``module``, ``fp_text reference``, unquoted names, custom copper
  layer names (``Top``, ``GND``, ``3V3``, ``Bottom``), centre/angle arcs, zone fills stroked with
  ``min_thickness``, no stackup block.
* KiCad 6 to 9: ``footprint``, ``property "Reference"``, quoted strings, ``(setup (stackup ...))``,
  three-point ``gr_arc``/``fp_arc``, ``arc`` tracks, ``filled_polygon (layer ...)``, KiCad 9's new
  layer numbering (F.Cu 0, B.Cu 2, In1.Cu 4, ...).

All coordinates are converted from mm to metres; the frame stays KiCad's (x right, y down).
"""
from __future__ import annotations

import math
from pathlib import Path

from ..errors import BoardParseError
from . import geometry as G
from .model import (SOURCE_DEFAULT, SOURCE_FILE, ArcTrack, Board, CopperLayer, CopperShape, Footprint, Hole,
                    Net, OutlineSegment, Pad, SourceInfo, StackupLayer, Track, Via, Zone)
from .sexpr import SList, Source, load
from .stackup import apply_file_stackup, copper_weight_oz

MM = 1e-3
COPPER_TYPES = {"signal", "power", "mixed", "jumper"}
EDGE = "Edge.Cuts"


class _Ctx:
    """Parsing context: source (for error positions), layer maps and the board being filled."""

    def __init__(self, src: Source, board: Board, version: int):
        self.src = src
        self.board = board
        self.version = version
        self.alias: dict[str, str] = {}  # any copper layer name (custom, canonical) -> board layer name
        self.nets_by_code: dict[str, str] = {}
        self.copper_text = 0
        self.unsupported: dict[str, int] = {}
        self.unused_layer_items: list = []  # (pad or via, keep_end_layers) with remove_unused_layers set

    # -- numbers ---------------------------------------------------------------------------------
    def num(self, node: SList, i: int = 1) -> float:
        try:
            return float(node[i])
        except (IndexError, ValueError, TypeError):
            got = node[i] if i < len(node) else "nothing"
            raise self.src.node_error(node, f"expected a number as argument {i} of '({node.head} ...)', got {got!r}") from None

    def xy(self, node: SList | None, what: str = "point") -> tuple[float, float]:
        if node is None:
            raise BoardParseError(self.src.path, f"missing {what}")
        return self.num(node, 1) * MM, self.num(node, 2) * MM

    def opt_xy(self, parent: SList, name: str) -> tuple[float, float] | None:
        n = parent.find(name)
        return None if n is None else self.xy(n, name)

    def req_xy(self, parent: SList, name: str) -> tuple[float, float]:
        n = parent.find(name)
        if n is None:
            raise self.src.node_error(parent, f"'({parent.head} ...)' has no '({name} x y)'")
        return self.xy(n, name)

    def width(self, node: SList) -> float:
        w = node.find("width")
        if w is None:
            st = node.find("stroke")
            w = st.find("width") if st is not None else None
        return self.num(w) * MM if w is not None else 0.0

    def net_of(self, node: SList) -> str:
        n = node.find("net")
        if n is None or len(n) < 2:
            return ""
        code = n[1]
        if len(n) >= 3 and isinstance(n[2], str):
            return n[2] if code != "0" else ""
        if code in self.nets_by_code:
            return self.nets_by_code[code]
        # KiCad 10 style: the net is referenced by name
        return "" if code in ("0", "") else code

    def copper(self, name: str) -> str | None:
        return self.alias.get(name)

    def layers_of(self, names: list[str]) -> list[str]:
        """Expand KiCad layer names / wildcards to copper layer names (top -> bottom order)."""
        out: list[str] = []
        all_cu = self.board.copper_layer_names
        for n in names:
            if n in ("*.Cu", "*In.Cu"):
                out += all_cu if n == "*.Cu" else all_cu[1:-1]
            elif n == "F&B.Cu":
                out += [all_cu[0], all_cu[-1]] if all_cu else []
            else:
                c = self.copper(n)
                if c:
                    out.append(c)
        return [L for L in all_cu if L in set(out)]

    def pts(self, node: SList | None, xform=None) -> list[tuple[float, float]]:
        """Read ``(pts (xy ..) (arc (start)(mid)(end)) ...)``."""
        out: list[tuple[float, float]] = []
        if node is None:
            return out
        for c in node.children():
            if c.head == "xy":
                p = self.xy(c)
                out.append(xform(p) if xform else p)
            elif c.head == "arc":
                a = G.arc_three_points(self.req_xy(c, "start"), self.req_xy(c, "mid"), self.req_xy(c, "end"))
                out.extend(xform(p) if xform else p for p in a)
        return out


# ---------------------------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------------------------
def read_kicad(path: str | Path) -> Board:
    """Import a ``.kicad_pcb`` file into a :class:`Board` (stackup not yet completed with defaults)."""
    path = Path(path)
    root, src = load(path)
    if root.head != "kicad_pcb":
        raise src.node_error(root, f"not a KiCad board: the file starts with '({root.head}' instead of '(kicad_pcb'",
                             hint="expected a .kicad_pcb file saved by KiCad 5 to 9")
    vnode = root.find("version")
    try:
        version = int(vnode[1]) if vnode is not None else 0
    except (ValueError, IndexError):
        raise src.node_error(vnode, "the '(version N)' entry is not an integer") from None
    host = root.find("host") or root.find("generator")
    gen = " ".join(a for a in (host.atoms() if host is not None else []))
    gv = root.find("generator_version")
    if gv is not None and len(gv) > 1:
        gen = f"{gen} {gv[1]}".strip()
    board = Board(SourceInfo(str(path), "kicad", str(version), gen, [str(path)]), name=path.stem)
    ctx = _Ctx(src, board, version)

    _read_layers(ctx, root)
    _read_general(ctx, root)
    for n in root.find_all("net"):
        if len(n) >= 3:
            code, name = str(n[1]), str(n[2])
            ctx.nets_by_code[code] = name if code != "0" else ""
            if code != "0" and name:
                board.nets[name] = Net(int(float(code)) if code.lstrip("-").isdigit() else len(board.nets) + 1, name)
    if not ctx.nets_by_code:  # KiCad 10: nets only referenced by name
        pass
    _read_stackup(ctx, root)
    _read_net_classes(ctx, root, path)

    for node in root.children():
        h = node.head
        if h == "segment":
            _segment(ctx, node)
        elif h == "arc":
            _arc_track(ctx, node)
        elif h == "via":
            _via(ctx, node)
        elif h in ("module", "footprint"):
            _footprint(ctx, node)
        elif h == "zone":
            _zone(ctx, node)
        elif h in ("gr_line", "gr_arc", "gr_circle", "gr_rect", "gr_poly", "gr_curve"):
            _graphic(ctx, node, None)
        elif h in ("gr_text", "gr_text_box"):
            if ctx.copper(node.value("layer", "")):
                ctx.copper_text += 1
        elif h == "group" or h == "generated":
            continue

    # nets that are used but not declared (KiCad 10 style)
    for name in {t.net for t in board.tracks} | {v.net for v in board.vias}:
        if name and name not in board.nets:
            board.nets[name] = Net(len(board.nets) + 1, name)

    if ctx.copper_text:
        board.warn(f"{ctx.copper_text} text item(s) on copper layers are not converted to copper geometry "
                   "(their area is usually negligible)")
    if ctx.unused_layer_items:
        _drop_unused_layers(ctx)
    if not board.outline:
        board.warn("no Edge.Cuts outline found; the board size is taken from the copper extent")
    return board


# ---------------------------------------------------------------------------------------------
# header: layers, general, stackup
# ---------------------------------------------------------------------------------------------
def _read_layers(ctx: _Ctx, root: SList) -> None:
    node = root.find("layers")
    if node is None:
        raise ctx.src.node_error(root, "the board has no '(layers ...)' table")
    entries = []
    for c in node.children():
        if len(c) < 3:
            raise ctx.src.node_error(c, "malformed layer entry, expected '(id name type [user_name])'")
        try:
            lid = int(c[0])
        except ValueError:
            raise ctx.src.node_error(c, f"layer id {c[0]!r} is not an integer") from None
        entries.append((lid, str(c[1]), str(c[2]), str(c[3]) if len(c) > 3 and isinstance(c[3], str) else ""))
    copper = [e for e in entries if e[2] in COPPER_TYPES]
    if not copper:
        raise ctx.src.node_error(node, "the layer table has no copper layers")
    ids = {e[0] for e in copper}
    # KiCad 9 renumbered layers: F.Cu 0, B.Cu 2, In1.Cu 4, In2.Cu 6, ...
    new_scheme = ctx.version >= 20240901 or (31 not in ids and any(i > 2 and i % 2 == 0 for i in ids))
    if new_scheme:
        def order(e):
            i = e[0]
            return (0, 0) if i == 0 else ((2, 0) if i == 2 else (1, i))

        def canonical(i):
            return "F.Cu" if i == 0 else ("B.Cu" if i == 2 else f"In{(i - 2) // 2}.Cu")
    else:
        def order(e):
            i = e[0]
            return (0, 0) if i == 0 else ((2, 0) if i == 31 else (1, i))

        def canonical(i):
            return "F.Cu" if i == 0 else ("B.Cu" if i == 31 else f"In{i}.Cu")
    copper.sort(key=order)
    for k, (lid, name, kind, user) in enumerate(copper):
        # KiCad 6+ stores the canonical name (F.Cu) and the user's name ("Top") separately; items
        # reference the canonical one. The model shows the user's name, like KiCad 5 files do.
        canon = canonical(lid)
        display = user or name
        aliases = tuple(sorted(a for a in {canon, user, name} if a and a != display))
        ctx.board.copper_layers.append(CopperLayer(display, k, kicad_id=lid, kind=kind, aliases=aliases))
        ctx.alias[name] = display
        ctx.alias[display] = display
        ctx.alias.setdefault(canon, display)
    ctx.board.meta["kicad_layers"] = [{"id": e[0], "name": e[1], "type": e[2], "user_name": e[3]} for e in entries]
    ctx.board.meta["front_layer_names"] = {copper[0][1], copper[0][3], "F.Cu"} - {""}
    ctx.board.meta["back_layer_names"] = {copper[-1][1], copper[-1][3], "B.Cu"} - {""}


def _read_general(ctx: _Ctx, root: SList) -> None:
    g = root.find("general")
    if g is not None and g.find("thickness") is not None:
        ctx.board.thickness_m = ctx.num(g.find("thickness")) * MM
        ctx.board.thickness_source = SOURCE_FILE


def _read_stackup(ctx: _Ctx, root: SList) -> None:
    setup = root.find("setup")
    st = setup.find("stackup") if setup is not None else None
    if st is None:
        return
    layers: list[StackupLayer] = []
    for c in st.find_all("layer"):
        name = str(c[1]) if len(c) > 1 else ""
        t = (c.value("type", "") or "").lower()
        ths = [ctx.num(x) * MM for x in c.find_all("thickness")]
        th = sum(ths) if ths else None
        if ctx.copper(name) or t == "copper":
            L = StackupLayer(ctx.copper(name) or name, "copper", thickness_m=th, source=SOURCE_FILE)
            L.sources = {"thickness_m": SOURCE_FILE} if th is not None else {}
            L.copper_weight_oz = copper_weight_oz(th)
            layers.append(L)
        elif t in ("core", "prepreg", "dielectric") or name.lower().startswith("dielectric"):
            er_n = c.find("epsilon_r")
            tan_n = c.find("loss_tangent")
            er = ctx.num(er_n) if er_n is not None else None
            tand = ctx.num(tan_n) if tan_n is not None else None
            L = StackupLayer(name, "dielectric", thickness_m=th, er=er, loss_tangent=tand,
                             material=c.value("material"), source=SOURCE_FILE, subtype=t or None)
            L.sources = {k: SOURCE_FILE for k, v in (("thickness_m", th), ("er", er), ("loss_tangent", tand))
                         if v is not None}
            layers.append(L)
        elif "mask" in t:
            er_n = c.find("epsilon_r")
            L = StackupLayer(name, "mask", thickness_m=th, er=ctx.num(er_n) if er_n is not None else None,
                             material=c.value("material"), source=SOURCE_FILE, subtype=t)
            L.sources = {"thickness_m": SOURCE_FILE} if th is not None else {}
            layers.append(L)
    if layers:
        apply_file_stackup(ctx.board, layers, None, "KiCad stackup block")
        ctx.board.meta["stackup_origin"] = "kicad (setup (stackup ...))"


# ---------------------------------------------------------------------------------------------
# board items
# ---------------------------------------------------------------------------------------------
def _segment(ctx: _Ctx, n: SList) -> None:
    layer = ctx.copper(n.value("layer", ""))
    if not layer:
        return
    w = n.find("width")
    if w is None:
        raise ctx.src.node_error(n, "track segment without '(width w)'")
    ctx.board.tracks.append(Track(ctx.req_xy(n, "start"), ctx.req_xy(n, "end"), ctx.num(w) * MM, layer, ctx.net_of(n)))


def _arc_track(ctx: _Ctx, n: SList) -> None:
    layer = ctx.copper(n.value("layer", ""))
    if not layer:
        return
    s, m, e = ctx.req_xy(n, "start"), ctx.req_xy(n, "mid"), ctx.req_xy(n, "end")
    w = n.find("width")
    if w is None:
        raise ctx.src.node_error(n, "arc track without '(width w)'")
    ctx.board.arcs.append(ArcTrack(s, m, e, ctx.num(w) * MM, layer, ctx.net_of(n), G.arc_three_points(s, m, e)))


def _via(ctx: _Ctx, n: SList) -> None:
    at = ctx.req_xy(n, "at")
    size = n.find("size")
    drill = n.find("drill")
    if size is None or drill is None:
        raise ctx.src.node_error(n, "via without '(size d)' or '(drill d)'")
    names = n.find("layers")
    span_names = names.atoms() if names is not None else []
    cu = ctx.layers_of(span_names)
    all_cu = ctx.board.copper_layer_names
    if len(cu) >= 2:
        i0, i1 = all_cu.index(cu[0]), all_cu.index(cu[-1])
        cu = all_cu[i0:i1 + 1]
    elif not cu:
        cu = list(all_cu)
    kind = "blind" if n.has_atom("blind") else ("micro" if n.has_atom("micro") else "through")
    if kind == "through" and (cu[0] != all_cu[0] or cu[-1] != all_cu[-1]):
        kind = "blind"
    d = ctx.num(drill) * MM
    v = Via(at, ctx.num(size) * MM, d, cu, ctx.net_of(n), kind)
    if _flag(n, "remove_unused_layers"):
        ctx.unused_layer_items.append((v, _flag(n, "keep_end_layers", default=True)))
    ctx.board.vias.append(v)
    ctx.board.holes.append(Hole(at, d, True))


def _side_of(ctx: _Ctx, layer: str) -> str:
    return "bottom" if layer in ctx.board.meta["back_layer_names"] or layer.startswith("B.") else "top"


def _footprint(ctx: _Ctx, n: SList) -> None:
    lib = str(n[1]) if len(n) > 1 and isinstance(n[1], str) else ""
    at_n = n.find("at")
    if at_n is None:
        raise ctx.src.node_error(n, f"footprint {lib!r} has no '(at x y [angle])'")
    pos = ctx.xy(at_n, "at")
    rot = ctx.num(at_n, 3) if len(at_n) > 3 else 0.0
    layer = n.value("layer", "F.Cu")
    side = _side_of(ctx, layer)
    ref, value = "", ""
    for t in n.find_all("fp_text"):
        if len(t) > 2 and t[1] == "reference":
            ref = str(t[2])
        elif len(t) > 2 and t[1] == "value":
            value = str(t[2])
    for p in n.find_all("property"):
        if len(p) > 2 and p[1] == "Reference" and not ref:
            ref = str(p[2])
        elif len(p) > 2 and p[1] == "Value" and not value:
            value = str(p[2])

    def g(p):  # local -> global
        x, y = G.rotate_kicad(p[0], p[1], rot)
        return pos[0] + x, pos[1] + y

    fp = Footprint(ref, value, pos, rot, side, lib)
    for c in n.children():
        h = c.head
        if h == "pad":
            pad = _pad(ctx, c, fp, g, rot)
            if pad is not None:
                fp.pads.append(pad)
        elif h in ("fp_line", "fp_arc", "fp_circle", "fp_rect", "fp_poly", "fp_curve"):
            lay = c.value("layer", "")
            if lay in ("F.CrtYd", "B.CrtYd"):
                pl = _graphic_points(ctx, c, g)
                if pl:
                    fp.courtyard.append(pl)
            else:
                _graphic(ctx, c, g)
        elif h == "fp_text" and ctx.copper(c.value("layer", "")):
            ctx.copper_text += 1
    # bbox: courtyard, else pads
    pts = [q for pl in fp.courtyard for q in pl] or [q for p in fp.pads for q in p.outline]
    if pts:
        xs, ys = [q[0] for q in pts], [q[1] for q in pts]
        fp.bbox = (min(xs), min(ys), max(xs), max(ys))
    ctx.board.footprints.append(fp)


def _pad(ctx: _Ctx, n: SList, fp: Footprint, g, fp_rot: float) -> Pad | None:
    if len(n) < 4:
        raise ctx.src.node_error(n, "malformed pad, expected '(pad NUMBER TYPE SHAPE ...)'")
    number, kind, shape = str(n[1]), str(n[2]), str(n[3])
    at_n = n.find("at")
    if at_n is None:
        raise ctx.src.node_error(n, f"pad {number!r} of {fp.ref or fp.lib_id} has no '(at x y)'")
    local = (ctx.num(at_n, 1) * MM, ctx.num(at_n, 2) * MM)
    prot = ctx.num(at_n, 3) if len(at_n) > 3 else 0.0  # absolute orientation (KiCad stores pad + footprint)
    at = g(local)
    sz = n.find("size")
    size = (ctx.num(sz, 1) * MM, ctx.num(sz, 2) * MM) if sz is not None else (0.0, 0.0)
    drill = None
    offset = (0.0, 0.0)
    d = n.find("drill")
    if d is not None:
        nums = []
        for a in d[1:]:
            if isinstance(a, str) and a != "oval":
                try:
                    nums.append(float(a) * MM)
                except ValueError:
                    raise ctx.src.node_error(d, f"pad drill value {a!r} is not a number") from None
        if nums:
            drill = (nums[0], nums[1] if len(nums) > 1 else nums[0])
        off = d.find("offset")
        if off is not None:
            offset = ctx.xy(off, "offset")
    lay = n.find("layers")
    layers = ctx.layers_of(lay.atoms() if lay is not None else [])
    pad = Pad(fp.ref, number, kind, shape, at, size, prot, layers, ctx.net_of(n), drill, offset)
    if kind == "thru_hole" and _flag(n, "remove_unused_layers"):
        ctx.unused_layer_items.append((pad, _flag(n, "keep_end_layers", default=True)))

    # holes
    if drill and drill[0] > 0:
        if abs(drill[0] - drill[1]) < 1e-12:
            ctx.board.holes.append(Hole(at, drill[0], kind != "np_thru_hole"))
        else:
            # oval slot along its long axis, rotated with the pad
            w, h = drill
            dl = (abs(w - h)) / 2
            a = (-dl, 0.0) if w > h else (0.0, -dl)
            b = (dl, 0.0) if w > h else (0.0, dl)
            pa = G.rotate_kicad(*a, prot)
            pb = G.rotate_kicad(*b, prot)
            ctx.board.holes.append(Hole((at[0] + pa[0], at[1] + pa[1]), min(w, h), kind != "np_thru_hole",
                                        end=(at[0] + pb[0], at[1] + pb[1])))
    if kind == "np_thru_hole" and drill and size[0] <= drill[0] + 1e-9 and size[1] <= drill[1] + 1e-9:
        pad.layers = []  # a bare hole: no copper
        return pad
    if not layers:
        return pad

    # shape in the pad's local frame
    w, h = size
    if shape == "circle":
        geom = G.circle_polygon((0.0, 0.0), w / 2)
    elif shape == "rect":
        geom = G.rounded_rect(w, h, 0.0)
    elif shape == "oval":
        geom = G.oval(w, h)
    elif shape == "roundrect":
        r = float(n.value("roundrect_rratio", "0.25")) * min(w, h)
        geom = G.rounded_rect(w, h, r)
        if n.find("chamfer_ratio") is not None:
            corners = set(n.find("chamfer").atoms()) if n.find("chamfer") is not None else set()
            geom = G.chamfered_rect(w, h, float(n.value("chamfer_ratio")), corners, r)
    elif shape == "chamfered_rect" or n.find("chamfer_ratio") is not None:
        corners = set(n.find("chamfer").atoms()) if n.find("chamfer") is not None else set()
        r = float(n.value("roundrect_rratio", "0")) * min(w, h)
        geom = G.chamfered_rect(w, h, float(n.value("chamfer_ratio", "0")), corners, r)
    elif shape == "trapezoid":
        dlt = n.find("rect_delta")
        dx, dy = (ctx.num(dlt, 1) * MM, ctx.num(dlt, 2) * MM) if dlt is not None else (0.0, 0.0)
        geom = G.trapezoid(w, h, dx, dy)
    elif shape == "custom":
        opts = n.find("options")
        anchor = opts.value("anchor", "circle") if opts is not None else "circle"
        geoms = [G.circle_polygon((0.0, 0.0), w / 2) if anchor == "circle" else G.rounded_rect(w, h, 0.0)]
        prim = n.find("primitives")
        if prim is not None:
            for c in prim.children():
                pg = _primitive_geom(ctx, c)
                if pg is not None and not pg.is_empty:
                    geoms.append(pg)
        import shapely
        geom = shapely.union_all(geoms)
    else:
        ctx.board.warn(f"pad shape {shape!r} not recognised (pad {fp.ref}.{number}); treated as a rectangle")
        geom = G.rounded_rect(w, h, 0.0)
    if offset != (0.0, 0.0):
        import shapely.affinity
        geom = shapely.affinity.translate(geom, offset[0], offset[1])
    geom = G.place(geom, at, prot)
    if geom.geom_type == "MultiPolygon":
        geom = max(geom.geoms, key=lambda q: q.area)
    if not geom.is_empty:
        pad.outline = [(float(x), float(y)) for x, y in geom.exterior.coords[:-1]]
    return pad


def _primitive_geom(ctx: _Ctx, c: SList):
    """Custom pad primitive (local pad frame)."""
    w = ctx.width(c)
    h = c.head
    filled = _filled(c, default=(h == "gr_poly"))
    if h == "gr_poly":
        pts = ctx.pts(c.find("pts"))
        if len(pts) < 3:
            return None
        poly = G.polygon_from_ring(pts)
        return poly.union(G.stroke(pts + [pts[0]], w)) if w > 0 else poly
    if h == "gr_line":
        return G.stroke([ctx.req_xy(c, "start"), ctx.req_xy(c, "end")], w)
    if h == "gr_circle":
        cen, end = ctx.req_xy(c, "center"), ctx.req_xy(c, "end")
        r = math.dist(cen, end)
        if filled or w == 0:
            return G.circle_polygon(cen, r + w / 2)
        return G.circle_polygon(cen, r + w / 2).difference(G.circle_polygon(cen, max(r - w / 2, 0)))
    if h == "gr_rect":
        (x0, y0), (x1, y1) = ctx.req_xy(c, "start"), ctx.req_xy(c, "end")
        ring = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        poly = G.polygon_from_ring(ring)
        return poly.union(G.stroke(ring + [ring[0]], w)) if w > 0 else poly
    if h == "gr_arc":
        pts = _arc_pts(ctx, c, None)
        return G.stroke(pts, w) if pts else None
    return None


def _filled(c: SList, default: bool) -> bool:
    f = c.find("fill")
    if f is None:
        return default
    v = f[1] if len(f) > 1 and isinstance(f[1], str) else ""
    return v in ("solid", "yes", "true")


def _arc_pts(ctx: _Ctx, c: SList, xform):
    """Arc polyline for gr_arc / fp_arc in both formats (centre+angle or start/mid/end)."""
    if c.find("mid") is not None:
        pts = G.arc_three_points(ctx.req_xy(c, "start"), ctx.req_xy(c, "mid"), ctx.req_xy(c, "end"))
    else:  # KiCad 5: (start CENTER) (end START_POINT) (angle DEG)
        ang = c.find("angle")
        if ang is None:
            raise ctx.src.node_error(c, "arc has neither '(mid x y)' nor '(angle a)'")
        pts = G.arc_from_center(ctx.req_xy(c, "start"), ctx.req_xy(c, "end"), ctx.num(ang))
    return [xform(p) for p in pts] if xform else pts


def _bezier(p0, p1, p2, p3, n=24):
    out = []
    for i in range(n + 1):
        t = i / n
        a, b, c_, d = (1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3
        out.append((a * p0[0] + b * p1[0] + c_ * p2[0] + d * p3[0], a * p0[1] + b * p1[1] + c_ * p2[1] + d * p3[1]))
    return out


def _graphic_points(ctx: _Ctx, c: SList, xform) -> list[tuple[float, float]]:
    """Centre-line polyline of a graphic item (closed items repeat their first point)."""
    h = c.head.split("_", 1)[1] if "_" in c.head else c.head
    X = xform or (lambda p: p)
    if h == "line":
        return [X(ctx.req_xy(c, "start")), X(ctx.req_xy(c, "end"))]
    if h == "arc":
        return _arc_pts(ctx, c, xform)
    if h == "circle":
        cen, end = ctx.req_xy(c, "center"), ctx.req_xy(c, "end")
        r = math.dist(cen, end)
        pts = G.arc_points(cen, r, 0.0, 2 * math.pi)
        return [X(p) for p in pts]
    if h == "rect":
        (x0, y0), (x1, y1) = ctx.req_xy(c, "start"), ctx.req_xy(c, "end")
        return [X(p) for p in [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]]
    if h == "poly":
        pts = ctx.pts(c.find("pts"), xform)
        return pts + pts[:1] if pts else []
    if h == "curve":
        pp = ctx.pts(c.find("pts"))
        if len(pp) == 4:
            return [X(p) for p in _bezier(*pp)]
        return [X(p) for p in pp]
    return []


def _graphic(ctx: _Ctx, c: SList, xform) -> None:
    """gr_* / fp_* item: board outline (Edge.Cuts) or graphic copper."""
    layer = c.value("layer", "")
    if layer == EDGE:
        pts = _graphic_points(ctx, c, xform)
        if len(pts) >= 2:
            ctx.board.outline.append(OutlineSegment(pts, ctx.width(c)))
        return
    cu = ctx.copper(layer)
    if not cu:
        return
    w = ctx.width(c)
    kind = c.head.split("_", 1)[1]
    net = ctx.net_of(c)
    if kind in ("poly", "rect", "circle"):
        filled = _filled(c, default=(kind == "poly"))
        pts = _graphic_points(ctx, c, xform)
        if filled and len(pts) >= 4:
            ctx.board.shapes.append(CopperShape(cu, net, polygon=pts[:-1], width=w))
            return
        if pts:
            ctx.board.shapes.append(CopperShape(cu, net, path=pts, width=w))
        return
    pts = _graphic_points(ctx, c, xform)
    if pts:
        ctx.board.shapes.append(CopperShape(cu, net, path=pts, width=w))


def _zone(ctx: _Ctx, n: SList) -> None:
    net = ""
    nn = n.find("net_name")
    if nn is not None and len(nn) > 1:
        net = str(nn[1])
    else:
        net = ctx.net_of(n)
    lay = n.find("layers")
    names = lay.atoms() if lay is not None else ([n.value("layer")] if n.value("layer") else [])
    layers = ctx.layers_of(names)
    keepout = n.find("keepout") is not None
    mt = n.find("min_thickness")
    min_t = ctx.num(mt) * MM if mt is not None else 0.0
    fat = n.find("filled_areas_thickness")
    if fat is not None and len(fat) > 1:
        stroked = fat[1] in ("yes", "true")
    else:
        stroked = ctx.version < 20200000  # KiCad <= 5 strokes fills with the min_thickness pen
    z = Zone(net, layers, keepout=keepout, fill_stroke_width=min_t if stroked else 0.0,
             name=n.value("name", "") or "")
    pr = n.find("priority")
    if pr is not None:
        z.priority = int(ctx.num(pr))
    poly = n.find("polygon")
    if poly is not None:
        z.outline = ctx.pts(poly.find("pts"))
    for fpoly in n.find_all("filled_polygon"):
        fl = fpoly.value("layer")
        L = ctx.copper(fl) if fl else (layers[0] if layers else None)
        if not L:
            continue
        ring = ctx.pts(fpoly.find("pts"))
        if len(ring) >= 3:
            z.fills.setdefault(L, []).append(ring)
    ctx.board.zones.append(z)


def _flag(n: SList, name: str, default: bool = False) -> bool:
    """KiCad boolean flag: ``(name)``, ``(name yes|no)`` or a bare atom ``name``."""
    c = n.find(name)
    if c is not None:
        return not (len(c) > 1 and str(c[1]).lower() in ("no", "false"))
    if n.has_atom(name):
        return True
    return default


def _drop_unused_layers(ctx: _Ctx) -> None:
    """Pads/vias with ``remove_unused_layers`` have no annulus on layers where nothing of their net
    connects (KiCad 6+). A layer is kept if a track/arc end of the same net lies within the pad, or a
    zone fill of the same net covers it; the outer layers stay when ``keep_end_layers`` is set."""
    import shapely
    from shapely.strtree import STRtree

    board = ctx.board
    names = board.copper_layer_names
    ends: dict[tuple[str, str], list] = {}
    for t in board.tracks:
        ends.setdefault((t.layer, t.net), []).extend([t.start, t.end])
    for a in board.arcs:
        ends.setdefault((a.layer, a.net), []).extend([a.start, a.end])
    fills: dict[tuple[str, str], list] = {}
    for z in board.zones:
        if z.keepout:
            continue
        for L, rings in z.fills.items():
            fills.setdefault((L, z.net), []).extend(G.polygon_from_ring(r) for r in rings)
    trees: dict = {}

    def tree(kind, key, items):
        k = (kind, key)
        if k not in trees:
            geoms = [shapely.Point(p) for p in items] if kind == "pt" else items
            trees[k] = (STRtree(geoms), geoms) if geoms else None
        return trees[k]

    removed = 0
    for item, keep_ends in ctx.unused_layer_items:
        at = item.at
        r = (item.diameter / 2) if isinstance(item, Via) else max(item.size) / 2
        probe = shapely.Point(at).buffer(max(r, 1e-6))
        keep = []
        for L in item.layers:
            if keep_ends and L in (names[0], names[-1]):
                keep.append(L)
                continue
            ok = False
            if item.net:
                t = tree("pt", (L, item.net), ends.get((L, item.net), []))
                if t is not None and len(t[0].query(probe, predicate="intersects")):
                    ok = True
                if not ok:
                    f = tree("poly", (L, item.net), fills.get((L, item.net), []))
                    if f is not None and len(f[0].query(shapely.Point(at), predicate="intersects")):
                        ok = True
            if ok:
                keep.append(L)
        removed += len(item.layers) - len(keep)
        if isinstance(item, Via):
            item.pad_layers = keep
        else:
            item.layers = keep
    if removed:
        board.meta["unused_layers_removed"] = removed


def _read_net_classes(ctx: _Ctx, root: SList, path: Path) -> None:
    """Net classes: KiCad 5 ``(net_class ...)`` blocks in the board, KiCad 6+ ``net_settings`` in the
    sibling ``.kicad_pro`` (classes, explicit assignments and wildcard patterns)."""
    import fnmatch
    import json

    classes: dict[str, dict] = {}
    for nc in root.find_all("net_class"):
        if len(nc) < 2:
            continue
        name = str(nc[1])

        def v(key):
            c = nc.find(key)
            return ctx.num(c) * MM if c is not None else None
        classes[name] = {"clearance_m": v("clearance"), "track_width_m": v("trace_width"),
                         "via_diameter_m": v("via_dia"), "via_drill_m": v("via_drill"),
                         "nets": [str(a[1]) for a in nc.find_all("add_net") if len(a) > 1], "source": "kicad_pcb"}
    pro = path.with_suffix(".kicad_pro")
    if not classes and pro.exists():
        try:
            ns = json.loads(pro.read_text(encoding="utf-8")).get("net_settings", {}) or {}
        except (OSError, json.JSONDecodeError):
            ns = {}
            ctx.board.warn(f"{pro.name}: unreadable project file, net classes not loaded")
        for c in ns.get("classes", []) or []:
            def mm(key):
                x = c.get(key)
                return float(x) * MM if isinstance(x, (int, float)) else None
            classes[c.get("name", "?")] = {"clearance_m": mm("clearance"), "track_width_m": mm("track_width"),
                                           "via_diameter_m": mm("via_diameter"), "via_drill_m": mm("via_drill"),
                                           "nets": list(c.get("nets", []) or []), "source": pro.name}
        assigned = ns.get("netclass_assignments") or {}
        pats = ns.get("netclass_patterns") or []
        for net in ctx.board.nets:
            cls = assigned.get(net)
            if isinstance(cls, list):
                cls = cls[0] if cls else None
            if not cls:
                for pt in pats:
                    if fnmatch.fnmatchcase(net, pt.get("pattern", "")):
                        cls = pt.get("netclass")
                        break
            if cls and cls in classes and net not in classes[cls]["nets"]:
                classes[cls]["nets"].append(net)
    if classes:
        listed = {n for c in classes.values() for n in c["nets"]}
        if "Default" in classes:
            classes["Default"]["nets"] += [n for n in ctx.board.nets if n not in listed]
        ctx.board.net_classes = classes
