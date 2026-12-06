"""IPC-2581 (rev B/C) importer with lxml.

Read: ``CadHeader`` units, ``Spec`` + ``Stackup`` (thickness, εr, loss tangent per layer), ``Layer``
functions (CONDUCTOR / PLANE / SIGNAL / MIXED copper, DRILL / ROUT spans), dictionaries
(``DictionaryStandard`` / ``DictionaryUser`` / ``DictionaryLineDesc``), the step ``Profile``,
``Package`` outlines, ``Component`` placements, ``BomItem`` values, every ``LayerFeature``/``Set``
(net, pads with ``PinRef``, lines, arcs, polylines, contours with cut-outs) and drill ``Hole`` /
``SlotCavity`` records (vias = holes with ``platingStatus="VIA"``).

IPC-2581 is y-up with counter-clockwise angles; the model is KiCad's y-down frame, so
``y_model = -y_ipc`` and rotations keep their value (counter-clockwise on screen in both).
"""
from __future__ import annotations

import math
from pathlib import Path

import shapely
import shapely.affinity
from shapely.geometry import Polygon, box

from ..errors import BoardParseError, InputFileError
from . import geometry as G
from .model import (SOURCE_FILE, Board, CopperLayer, CopperShape, Footprint, Hole, Net, OutlineSegment, Pad,
                    SourceInfo, StackupLayer, Via)

COPPER_FUNCS = {"CONDUCTOR", "PLANE", "SIGNAL", "MIXED", "CONDFILM", "CONDFOIL"}
_FLIP = [1.0, 0.0, 0.0, -1.0, 0.0, 0.0]
_UNITS = {"MILLIMETER": 1e-3, "MICRON": 1e-6, "INCH": 25.4e-3, "MILS": 25.4e-6}


def _ln(el) -> str:
    t = el.tag
    return t.rsplit("}", 1)[-1] if isinstance(t, str) else ""


def _f(el, name: str, default: float = 0.0) -> float:
    v = el.get(name)
    if v is None:
        return default
    try:
        return float(v)
    except ValueError:
        raise BoardParseError(_Ctx.path, f"attribute {name}={v!r} of <{_ln(el)}> is not a number",
                              line=el.sourceline) from None


def _children(el, name: str | None = None):
    for c in el:
        if not isinstance(c.tag, str):
            continue
        if name is None or _ln(c) == name:
            yield c


def _child(el, name: str):
    return next(_children(el, name), None)


class _Ctx:
    path = ""

    def __init__(self, scale: float):
        self.s = scale
        self.line_desc: dict[str, float] = {}
        self.std: dict = {}
        self.user: dict = {}
        self.unknown: set[str] = set()
        self.geom_cache: dict[str, object] = {}

    # ---- primitives (local frame, metres, y-up) ---------------------------------------------
    def line_width(self, el) -> float:
        ld = _child(el, "LineDesc")
        if ld is not None:
            return _f(ld, "lineWidth") * self.s
        ref = _child(el, "LineDescRef")
        if ref is not None:
            return self.line_desc.get(ref.get("id", ""), 0.0)
        return 0.0

    def poly_points(self, el) -> list[tuple[float, float]]:
        """Points of a <Polygon>/<Polyline> (PolyBegin, PolyStepSegment, PolyStepCurve)."""
        pts: list[tuple[float, float]] = []
        s = self.s
        for c in _children(el):
            n = _ln(c)
            if n in ("PolyBegin", "PolyStepSegment"):
                pts.append((_f(c, "x") * s, _f(c, "y") * s))
            elif n == "PolyStepCurve" and pts:
                end = (_f(c, "x") * s, _f(c, "y") * s)
                cen = (_f(c, "centerX") * s, _f(c, "centerY") * s)
                cw = c.get("clockwise", "false").lower() == "true"
                pts.extend(_arc(pts[-1], end, cen, cw)[1:])
        return pts

    def primitive(self, el):
        """Shapely geometry for one primitive element (None if it draws nothing)."""
        n = _ln(el)
        s = self.s
        if n == "Circle":
            return G.circle_polygon((0.0, 0.0), _f(el, "diameter") * s / 2)
        if n == "RectCenter":
            w, h = _f(el, "width") * s, _f(el, "height") * s
            return box(-w / 2, -h / 2, w / 2, h / 2)
        if n == "RectRound":
            return G.rounded_rect(_f(el, "width") * s, _f(el, "height") * s, _f(el, "radius") * s)
        if n == "RectCham":
            w, h = _f(el, "width") * s, _f(el, "height") * s
            return G.chamfered_rect(w, h, _f(el, "chamfer") * s / max(min(w, h), 1e-12),
                                    {"top_left", "top_right", "bottom_left", "bottom_right"})
        if n == "Oval":
            return G.oval(_f(el, "width") * s, _f(el, "height") * s)
        if n == "Ellipse":
            return shapely.affinity.scale(G.circle_polygon((0, 0), 0.5), _f(el, "width") * s, _f(el, "height") * s,
                                          origin=(0, 0))
        if n == "Diamond":
            w, h = _f(el, "width") * s, _f(el, "height") * s
            return Polygon([(-w / 2, 0), (0, h / 2), (w / 2, 0), (0, -h / 2)])
        if n == "Donut":
            od, id_ = _f(el, "outerDiameter") * s, _f(el, "innerDiameter") * s
            if el.get("shape", "ROUND").upper() == "SQUARE":
                return box(-od / 2, -od / 2, od / 2, od / 2).difference(box(-id_ / 2, -id_ / 2, id_ / 2, id_ / 2))
            return G.circle_polygon((0, 0), od / 2).difference(G.circle_polygon((0, 0), id_ / 2))
        if n == "Line":
            return G.stroke([(_f(el, "startX") * s, _f(el, "startY") * s), (_f(el, "endX") * s, _f(el, "endY") * s)],
                            self.line_width(el))
        if n == "Arc":
            p0 = (_f(el, "startX") * s, _f(el, "startY") * s)
            p1 = (_f(el, "endX") * s, _f(el, "endY") * s)
            c = (_f(el, "centerX") * s, _f(el, "centerY") * s)
            return G.stroke(_arc(p0, p1, c, el.get("clockwise", "false").lower() == "true"), self.line_width(el))
        if n == "Polyline":
            pts = self.poly_points(el)
            return G.stroke(pts, self.line_width(el)) if len(pts) >= 2 else None
        if n in ("Contour", "Polygon", "Outline"):
            poly = _child(el, "Polygon") if n != "Polygon" else el
            if poly is None:
                return None
            g = G.polygon_from_ring(self.poly_points(poly))
            cuts = [G.polygon_from_ring(self.poly_points(c)) for c in _children(el, "Cutout")]
            if cuts:
                g = g.difference(shapely.union_all(cuts))
            if n == "Outline":  # outlines are drawn with a line
                w = self.line_width(el)
                return G.stroke(self.poly_points(poly) + self.poly_points(poly)[:1], w) if w else None
            return g
        if n == "UserSpecial":
            parts = [self.primitive(c) for c in _children(el)]
            parts = [p for p in parts if p is not None and not p.is_empty]
            return shapely.union_all(parts) if parts else None
        if n == "StandardPrimitiveRef":
            return self.std_ref(el.get("id", ""))
        if n == "UserPrimitiveRef":
            return self.user_ref(el.get("id", ""))
        if n in ("Location", "Xform", "LineDesc", "LineDescRef", "PinRef", "FillDesc", "FillDescRef", "Cutout"):
            return None
        self.unknown.add(n)
        return None

    def std_ref(self, i: str):
        k = "s:" + i
        if k not in self.geom_cache:
            el = self.std.get(i)
            self.geom_cache[k] = self.content(el) if el is not None else None
        return self.geom_cache[k]

    def user_ref(self, i: str):
        k = "u:" + i
        if k not in self.geom_cache:
            el = self.user.get(i)
            self.geom_cache[k] = self.content(el) if el is not None else None
        return self.geom_cache[k]

    def content(self, el):
        """Union of all primitives directly inside ``el`` (dictionary entries, Features, Pad)."""
        parts = [self.primitive(c) for c in _children(el)]
        parts = [p for p in parts if p is not None and not p.is_empty]
        if not parts:
            return None
        return parts[0] if len(parts) == 1 else shapely.union_all(parts)

    def placed(self, el):
        """Content of a Features/Pad element moved by its Location and Xform."""
        g = self.content(el)
        if g is None:
            return None
        return _xform(g, el, self.s)


def _xform(g, el, s: float):
    xf = _child(el, "Xform")
    if xf is not None:
        sc = _f(xf, "scale", 1.0)
        if sc != 1.0:
            g = shapely.affinity.scale(g, sc, sc, origin=(0, 0))
        if xf.get("mirror", "false").lower() == "true":
            g = shapely.affinity.scale(g, -1, 1, origin=(0, 0))
        rot = _f(xf, "rotation", 0.0)
        if rot:
            g = shapely.affinity.rotate(g, rot, origin=(0, 0))
        ox, oy = _f(xf, "xOffset", 0.0) * s, _f(xf, "yOffset", 0.0) * s
        if ox or oy:
            g = shapely.affinity.translate(g, ox, oy)
    loc = _child(el, "Location")
    if loc is not None:
        g = shapely.affinity.translate(g, _f(loc, "x") * s, _f(loc, "y") * s)
    return g


def _arc(p0, p1, c, cw: bool):
    r = math.dist(c, p0)
    a0 = math.atan2(p0[1] - c[1], p0[0] - c[0])
    a1 = math.atan2(p1[1] - c[1], p1[0] - c[0])
    sweep = -((a0 - a1) % (2 * math.pi)) if cw else (a1 - a0) % (2 * math.pi)
    if abs(sweep) < 1e-12:
        sweep = -2 * math.pi if cw else 2 * math.pi
    pts = G.arc_points(c, r, a0, sweep)
    pts[0], pts[-1] = tuple(p0), tuple(p1)
    return pts


def _flip(g):
    return shapely.affinity.affine_transform(g, _FLIP)


def read_ipc2581(path: str | Path) -> Board:
    """Import an IPC-2581 XML file (``.xml`` / ``.cvg``)."""
    from lxml import etree

    path = Path(path)
    _Ctx.path = str(path)
    try:
        parser = etree.XMLParser(huge_tree=True, resolve_entities=False, no_network=True)
        tree = etree.parse(str(path), parser)
    except etree.XMLSyntaxError as e:
        line, col = (e.position if getattr(e, "position", None) else (None, None))
        raise BoardParseError(path, f"invalid XML: {e.msg}", line=line, column=col) from None
    root = tree.getroot()
    if _ln(root) != "IPC-2581":
        raise InputFileError(path, f"not an IPC-2581 file (root element <{_ln(root)}>)")
    ecad = next((e for e in root.iter() if _ln(e) == "Ecad"), None)
    if ecad is None:
        raise InputFileError(path, "IPC-2581 file has no <Ecad> section (no board geometry)")
    hdr = next((e for e in ecad.iter() if _ln(e) == "CadHeader"), None)
    scale = _UNITS.get((hdr.get("units") if hdr is not None else "MILLIMETER") or "MILLIMETER", 1e-3)
    ctx = _Ctx(scale)
    content = next((e for e in root if _ln(e) == "Content"), None)
    if content is not None:
        for e in content.iter():
            n = _ln(e)
            if n == "EntryLineDesc":
                ld = _child(e, "LineDesc")
                if ld is not None:
                    ctx.line_desc[e.get("id", "")] = _f(ld, "lineWidth") * scale
            elif n == "EntryStandard":
                ctx.std[e.get("id", "")] = e
            elif n == "EntryUser":
                ctx.user[e.get("id", "")] = e

    rev = root.get("revision", "")
    gen = ""
    logistic = next((e for e in root.iter() if _ln(e) == "SoftwarePackage"), None)
    if logistic is not None:
        gen = f"{logistic.get('name', '')} {logistic.get('revision', '')}".strip()
    step = next((e for e in ecad.iter() if _ln(e) == "Step"), None)
    board = Board(SourceInfo(str(path), "ipc2581", f"rev {rev}", gen, [str(path)]),
                  name=(step.get("name") if step is not None else None) or path.stem)

    # ---- layers ------------------------------------------------------------------------------
    cad = next((e for e in ecad if _ln(e) == "CadData"), ecad)
    layer_els = [e for e in _children(cad, "Layer")]
    func = {e.get("name", ""): (e.get("layerFunction", "").upper(), e) for e in layer_els}
    stack_order = []
    stackup_el = next((e for e in cad.iter() if _ln(e) == "Stackup"), None)
    if stackup_el is not None:
        sl = sorted((e for e in stackup_el.iter() if _ln(e) == "StackupLayer"), key=lambda e: _f(e, "sequence", 0))
        stack_order = [e.get("layerOrGroupRef", "") for e in sl]
    names_in_order = stack_order or [e.get("name", "") for e in layer_els]
    copper = [n for n in names_in_order if func.get(n, ("",))[0] in COPPER_FUNCS]
    if not copper:
        raise InputFileError(path, "IPC-2581 file defines no copper (CONDUCTOR/PLANE/SIGNAL/MIXED) layers")
    for i, n in enumerate(copper):
        board.copper_layers.append(CopperLayer(n, i, kind=func[n][0].lower()))

    # ---- stackup -----------------------------------------------------------------------------
    specs = {e.get("name", ""): e for e in ecad.iter() if _ln(e) == "Spec"}
    if stackup_el is not None:
        st: list[StackupLayer] = []
        for e in sorted((e for e in stackup_el.iter() if _ln(e) == "StackupLayer"), key=lambda e: _f(e, "sequence", 0)):
            ref = e.get("layerOrGroupRef", "")
            fn = func.get(ref, ("",))[0]
            th = _f(e, "thickness", 0.0) * scale or None
            spec = _find_spec(specs, e, ref)
            er = _spec_value(spec, "Dielectric", "DIELECTRIC_CONSTANT")
            tand = _spec_value(spec, "Dielectric", "LOSS_TANGENT")
            mat = _spec_material(spec)
            if fn in COPPER_FUNCS:
                L = StackupLayer(ref, "copper", thickness_m=th, source=SOURCE_FILE)
                L.sources = {"thickness_m": SOURCE_FILE} if th else {}
                st.append(L)
            elif fn.startswith("DIEL"):
                L = StackupLayer(ref, "dielectric", thickness_m=th, er=er, loss_tangent=tand, material=mat,
                                 source=SOURCE_FILE, subtype=fn.lower())
                L.sources = {k: SOURCE_FILE for k, v in (("thickness_m", th), ("er", er), ("loss_tangent", tand)) if v}
                st.append(L)
            elif fn == "SOLDERMASK" and th:
                st.append(StackupLayer(ref, "mask", thickness_m=th, er=er, material=mat, source=SOURCE_FILE))
        from .stackup import apply_file_stackup
        overall = _f(stackup_el, "overallThickness", 0.0) * scale or None
        apply_file_stackup(board, st, overall, "IPC-2581 Stackup")
        board.meta["stackup_origin"] = "IPC-2581 <Stackup>"
    else:
        board.meta["stackup_reason"] = "IPC-2581 file without a <Stackup> section"

    # ---- features ------------------------------------------------------------------------------
    cu_set = set(copper)
    drill_layers = {n for n, (f, _) in func.items() if f in ("DRILL", "ROUT")}
    pads_by_ref: dict[str, list[Pad]] = {}
    via_pad: dict[str, float] = {}
    for lf in (e for e in step.iter() if _ln(e) == "LayerFeature") if step is not None else []:
        lname = lf.get("layerRef", "")
        if lname in cu_set:
            for st_ in _children(lf, "Set"):
                net = st_.get("net", "") or ""
                if net.upper() in ("NO_NET", "$NONE$"):
                    net = ""
                dark = st_.get("polarity", "POSITIVE").upper() != "NEGATIVE"
                for c in _children(st_):
                    n = _ln(c)
                    if n not in ("Features", "Pad"):
                        continue
                    g = ctx.placed(c)
                    if g is None or g.is_empty:
                        continue
                    g = _flip(g)
                    board.shapes.append(CopperShape(lname, net, geom=g, dark=dark, origin="ipc2581"))
                    if n == "Pad":
                        for pr in _children(c, "PinRef"):
                            ref = pr.get("componentRef", "")
                            pin = pr.get("pin", "")
                            pl = None
                            for p in pads_by_ref.get(ref, []):
                                if p.number == pin and math.dist(p.at, g.centroid.coords[0]) < 1e-6:
                                    pl = p
                            if pl is None:
                                ring = list(g.exterior.coords)[:-1] if g.geom_type == "Polygon" else []
                                pl = Pad(ref, pin, "smd", "feature", tuple(g.centroid.coords[0]), (0.0, 0.0), 0.0,
                                         [], net, outline=[(float(a), float(b)) for a, b in ring], copper_in_shapes=True)
                                pads_by_ref.setdefault(ref, []).append(pl)
                            if lname not in pl.layers:
                                pl.layers.append(lname)
                    if net and net not in board.nets:
                        board.nets[net] = Net(len(board.nets) + 1, net)
        elif lname in drill_layers:
            span = _child(func[lname][1], "Span")
            fl, tl = (span.get("fromLayer"), span.get("toLayer")) if span is not None else (copper[0], copper[-1])
            i0 = copper.index(fl) if fl in copper else 0
            i1 = copper.index(tl) if tl in copper else len(copper) - 1
            span_layers = copper[min(i0, i1): max(i0, i1) + 1]
            for st_ in _children(lf, "Set"):
                net = st_.get("net", "") or ""
                if net.upper() in ("NO_NET", "$NONE$"):
                    net = ""
                for h in _children(st_, "Hole"):
                    at = (_f(h, "x") * scale, -_f(h, "y") * scale)
                    d = _f(h, "diameter") * scale
                    ps = h.get("platingStatus", "PLATED").upper()
                    board.holes.append(Hole(at, d, ps != "NONPLATED"))
                    if ps == "VIA":
                        board.vias.append(Via(at, d, d, list(span_layers), net,
                                              "through" if len(span_layers) == len(copper) else "blind"))
                        board.vias[-1].padstack = st_.get("geometry", "")  # type: ignore[attr-defined]
                for sc in _children(st_, "SlotCavity"):
                    g = ctx.placed(sc)
                    if g is None:
                        oc = _child(sc, "Outline")
                        poly = _child(oc, "Polygon") if oc is not None else None
                        g = G.polygon_from_ring(ctx.poly_points(poly)) if poly is not None else None
                        if g is not None:
                            g = _xform(g, sc, scale)
                    if g is None or g.is_empty:
                        continue
                    g = _flip(g)
                    mrr = g.minimum_rotated_rectangle
                    c = list(mrr.exterior.coords)
                    e1, e2 = math.dist(c[0], c[1]), math.dist(c[1], c[2])
                    w = min(e1, e2)
                    mid = lambda a, b: ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)  # noqa: E731
                    a_, b_ = (mid(c[1], c[2]), mid(c[3], c[0])) if e1 >= e2 else (mid(c[0], c[1]), mid(c[2], c[3]))
                    # shorten to the centres of the round ends
                    L_ = math.dist(a_, b_)
                    if L_ > w:
                        t = (w / 2) / L_
                        a_, b_ = ((a_[0] + (b_[0] - a_[0]) * t, a_[1] + (b_[1] - a_[1]) * t),
                                  (b_[0] + (a_[0] - b_[0]) * t, b_[1] + (a_[1] - b_[1]) * t))
                    board.holes.append(Hole(a_, w, sc.get("platingStatus", "PLATED").upper() != "NONPLATED", end=b_))

    # via pad diameters from the padstack definitions
    for ps in (e for e in cad.iter() if _ln(e) == "PadStackDef"):
        size = 0.0
        for pd in _children(ps, "PadstackPadDef"):
            g = ctx.content(pd)
            if g is not None and not g.is_empty:
                x0, y0, x1, y1 = g.bounds
                size = max(size, x1 - x0)
        via_pad[ps.get("name", "")] = size
    for v in board.vias:
        d = via_pad.get(getattr(v, "padstack", ""), 0.0)
        if d > 0:
            v.diameter = d

    # ---- components ------------------------------------------------------------------------------
    values: dict[str, str] = {}
    for bi in (e for e in root.iter() if _ln(e) == "BomItem"):
        val = ""
        for t in bi.iter():
            if _ln(t) == "Textual" and (t.get("textualCharacteristicName", "").lower() == "value"):
                val = t.get("textualCharacteristicValue", "")
        for rd in _children(bi, "RefDes"):
            values[rd.get("name", "")] = val
    packages = {e.get("name", ""): e for e in (step.iter() if step is not None else []) if _ln(e) == "Package"}
    for comp in (e for e in (step.iter() if step is not None else []) if _ln(e) == "Component"):
        ref = comp.get("refDes", "")
        loc = _child(comp, "Location")
        at = (_f(loc, "x") * scale, -_f(loc, "y") * scale) if loc is not None else (0.0, 0.0)
        xf = _child(comp, "Xform")
        rot = _f(xf, "rotation", 0.0) if xf is not None else 0.0
        lay = comp.get("layerRef", "")
        side = "bottom" if lay == copper[-1] or lay.upper().startswith("B") else "top"
        fp = Footprint(ref, values.get(ref, comp.get("part", "")), at, rot % 360.0, side, comp.get("packageRef", ""))
        fp.pads = pads_by_ref.get(ref, [])
        pk = packages.get(comp.get("packageRef", ""))
        if pk is not None:
            ol = _child(pk, "Outline")
            poly = _child(ol, "Polygon") if ol is not None else None
            if poly is not None:
                pts = ctx.poly_points(poly)
                if len(pts) >= 3:
                    g = _flip(_xform(Polygon(pts), comp, scale))
                    fp.courtyard.append([(float(a), float(b)) for a, b in g.exterior.coords])
        pts = [q for c in fp.courtyard for q in c] or [q for p in fp.pads for q in (p.outline or [p.at])]
        if pts:
            xs, ys = [q[0] for q in pts], [q[1] for q in pts]
            fp.bbox = (min(xs), min(ys), max(xs), max(ys))
        board.footprints.append(fp)

    # ---- outline ----------------------------------------------------------------------------------
    prof = next((e for e in (step.iter() if step is not None else []) if _ln(e) == "Profile"), None)
    if prof is not None:
        for poly in (e for e in prof.iter() if _ln(e) == "Polygon"):
            pts = [(x, -y) for x, y in ctx.poly_points(poly)]
            if len(pts) >= 2:
                board.outline.append(OutlineSegment(pts + pts[:1] if pts[0] != pts[-1] else pts, 0.0))
    else:
        board.warn("IPC-2581 step has no <Profile>: the board size is taken from the copper")
    if ctx.unknown:
        board.warn(f"IPC-2581 primitives not supported (skipped): {', '.join(sorted(ctx.unknown))}")
    board.has_nets = bool(board.nets)
    return board


def _find_spec(specs: dict, stl, ref: str):
    sr = _child(stl, "SpecRef")
    cands = []
    if sr is not None:
        i = sr.get("id", "")
        cands += [i, i.removeprefix("SPEC_"), i.removeprefix("SPEC_") + "_1"]
    cands += [ref, ref + "_1"]
    for c in cands:
        if c in specs:
            return specs[c]
    return None


def _spec_value(spec, tag: str, typ: str) -> float | None:
    if spec is None:
        return None
    for d in _children(spec, tag):
        if d.get("type", "").upper() == typ:
            p = _child(d, "Property")
            if p is not None and p.get("value") is not None:
                try:
                    return float(p.get("value"))
                except ValueError:
                    return None
    return None


def _spec_material(spec) -> str | None:
    if spec is None:
        return None
    g = _child(spec, "General")
    if g is not None:
        p = _child(g, "Property")
        if p is not None and p.get("text"):
            return p.get("text")
    return None
