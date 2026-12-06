"""Shapely geometry for the board model: primitive shapes, per-layer and per-net copper unions, outline.

Conventions: metres, KiCad frame (y down). Rotations follow KiCad: a positive angle turns
counter-clockwise *on screen*, i.e. ``x' = x cos a + y sin a``, ``y' = -x sin a + y cos a`` in the
y-down frame.

Discretisation: arcs and circles are approximated by polylines whose chord error is at most
:data:`ARC_TOL_M` (0.25 µm): the area error of a 0.25 mm radius pad is below 0.1 %.
"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING, Iterable

import numpy as np
import shapely
import shapely.affinity
from shapely.geometry import LineString, MultiPolygon, Point as SPoint, Polygon, box
from shapely.geometry.base import BaseGeometry

if TYPE_CHECKING:
    from .model import Board

Point = tuple[float, float]

ARC_TOL_M = 0.25e-6
_EMPTY = Polygon()


# ---------------------------------------------------------------------------------------------
# elementary helpers
# ---------------------------------------------------------------------------------------------
def rotate_kicad(x: float, y: float, deg: float) -> Point:
    """Rotate a point about the origin by ``deg`` in KiCad's sense (y-down frame)."""
    if not deg:
        return x, y
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return x * c + y * s, -x * s + y * c


def n_arc_segments(radius: float, sweep_rad: float, tol: float = ARC_TOL_M) -> int:
    """Number of chords so that the sagitta stays below ``tol`` (at least 2 per quarter-ish)."""
    radius = abs(radius)
    if radius <= tol:
        return 1
    dtheta = 2.0 * math.acos(max(-1.0, 1.0 - tol / radius))
    n = int(math.ceil(abs(sweep_rad) / max(dtheta, 1e-6)))
    return max(2, min(n, 720))


def quad_segs_for(radius: float, tol: float = ARC_TOL_M) -> int:
    """Shapely ``quad_segs`` (segments per quarter circle) for a chord error below ``tol``."""
    return max(4, min(64, int(math.ceil(n_arc_segments(radius, math.pi / 2, tol)))))


def arc_points(center: Point, radius: float, a0: float, sweep: float, tol: float = ARC_TOL_M) -> list[Point]:
    """Polyline along a circle from angle ``a0`` (radians, standard atan2 in file coordinates) over ``sweep``."""
    n = n_arc_segments(radius, sweep, tol)
    t = a0 + np.linspace(0.0, sweep, n + 1)
    return list(zip((center[0] + radius * np.cos(t)).tolist(), (center[1] + radius * np.sin(t)).tolist()))


def arc_from_center(center: Point, start: Point, angle_deg: float) -> list[Point]:
    """KiCad 5 style arc: centre, start point and signed angle (standard rotation in file coordinates)."""
    r = math.dist(center, start)
    a0 = math.atan2(start[1] - center[1], start[0] - center[0])
    return arc_points(center, r, a0, math.radians(angle_deg))


def circle_through(p1: Point, p2: Point, p3: Point) -> tuple[Point, float] | None:
    """Centre and radius of the circle through three points (None if collinear)."""
    ax, ay = p1
    bx, by = p2
    cx, cy = p3
    d = 2.0 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-24:
        return None
    a2, b2, c2 = ax * ax + ay * ay, bx * bx + by * by, cx * cx + cy * cy
    ux = (a2 * (by - cy) + b2 * (cy - ay) + c2 * (ay - by)) / d
    uy = (a2 * (cx - bx) + b2 * (ax - cx) + c2 * (bx - ax)) / d
    return (ux, uy), math.dist((ux, uy), p1)


def arc_three_points(start: Point, mid: Point, end: Point) -> list[Point]:
    """Polyline of the circular arc from ``start`` through ``mid`` to ``end`` (KiCad 6+ arcs)."""
    c = circle_through(start, mid, end)
    if c is None:
        return [start, end]
    (cx, cy), r = c
    a0 = math.atan2(start[1] - cy, start[0] - cx)
    am = math.atan2(mid[1] - cy, mid[0] - cx)
    a1 = math.atan2(end[1] - cy, end[0] - cx)

    def ccw(a, b):  # positive angular distance from a to b
        return (b - a) % (2 * math.pi)

    if ccw(a0, am) <= ccw(a0, a1):
        sweep = ccw(a0, a1)
    else:
        sweep = -ccw(a1, a0)
    if abs(sweep) < 1e-12:  # start == end: full circle
        sweep = 2 * math.pi
    pts = arc_points((cx, cy), r, a0, sweep)
    pts[0], pts[-1] = start, end
    return pts


def circle_polygon(center: Point, r: float) -> Polygon:
    if r <= 0:
        return _EMPTY
    return SPoint(center).buffer(r, quad_segs=quad_segs_for(r))


def stroke(points: list[Point], width: float) -> BaseGeometry:
    """A polyline stroked with round caps and joins (KiCad tracks, Gerber draws with round apertures)."""
    if width <= 0:
        return _EMPTY
    if len(points) == 1 or (len(points) == 2 and points[0] == points[1]):
        return circle_polygon(points[0], width / 2)
    return LineString(points).buffer(width / 2, quad_segs=quad_segs_for(width / 2), cap_style="round",
                                      join_style="round")


def polygon_from_ring(ring: list[Point], holes: Iterable[list[Point]] = ()) -> BaseGeometry:
    """A valid polygon from a (possibly self-touching / fractured) ring, e.g. KiCad zone fills."""
    if len(ring) < 3:
        return _EMPTY
    hl = [h for h in holes if len(h) >= 3]
    p = Polygon(ring, hl)
    if not p.is_valid:
        p = shapely.make_valid(p)
        p = _polygonal(p)
    return p


def _polygonal(g: BaseGeometry) -> BaseGeometry:
    """Keep only the polygonal parts of a geometry collection."""
    if g.is_empty:
        return _EMPTY
    if g.geom_type in ("Polygon", "MultiPolygon"):
        return g
    if hasattr(g, "geoms"):
        parts = [p for p in g.geoms if p.geom_type in ("Polygon", "MultiPolygon") and not p.is_empty]
        return shapely.union_all(parts) if parts else _EMPTY
    return _EMPTY


# ---------------------------------------------------------------------------------------------
# pad shapes (local frame, centred at the pad origin, before rotation)
# ---------------------------------------------------------------------------------------------
def rounded_rect(w: float, h: float, r: float) -> BaseGeometry:
    r = max(0.0, min(r, w / 2, h / 2))
    if r <= 1e-12:
        return box(-w / 2, -h / 2, w / 2, h / 2)
    inner = box(-w / 2 + r, -h / 2 + r, w / 2 - r, h / 2 - r) if (w > 2 * r and h > 2 * r) else None
    if inner is None:  # degenerate to an oval/circle
        return oval(w, h)
    return inner.buffer(r, quad_segs=quad_segs_for(r), join_style="round")


def oval(w: float, h: float) -> BaseGeometry:
    if abs(w - h) < 1e-12:
        return circle_polygon((0.0, 0.0), w / 2)
    if w > h:
        d = (w - h) / 2
        return stroke([(-d, 0.0), (d, 0.0)], h)
    d = (h - w) / 2
    return stroke([(0.0, -d), (0.0, d)], w)


def trapezoid(w: float, h: float, dx: float, dy: float) -> BaseGeometry:
    """KiCad trapezoid pad (``rect_delta dx dy``), corner formula of KiCad's TransformTrapezoidToPolygon."""
    hx, hy, ddx, ddy = w / 2, h / 2, dx / 2, dy / 2
    pts = [(-hx - ddy, hy + ddx), (hx + ddy, hy - ddx), (hx - ddy, -hy + ddx), (-hx + ddy, -hy - ddx)]
    return polygon_from_ring(pts)


def chamfered_rect(w: float, h: float, ratio: float, corners: set[str], r: float = 0.0) -> BaseGeometry:
    """Rectangle (optionally rounded) with 45° chamfers on the named corners."""
    base = rounded_rect(w, h, r)
    c = ratio * min(w, h)
    if c <= 0 or not corners:
        return base
    cut = []
    hx, hy = w / 2, h / 2
    # y down: "top" is negative y
    spec = {"top_left": (-hx, -hy, 1, 1), "top_right": (hx, -hy, -1, 1),
            "bottom_left": (-hx, hy, 1, -1), "bottom_right": (hx, hy, -1, -1)}
    for k in corners:
        if k in spec:
            x, y, sx, sy = spec[k]
            cut.append(Polygon([(x, y), (x + sx * c, y), (x, y + sy * c)]))
    return base.difference(shapely.union_all(cut)) if cut else base


def place(g: BaseGeometry, at: Point, rot_deg: float) -> BaseGeometry:
    """Rotate a local-frame geometry by ``rot_deg`` (KiCad sense) and move it to ``at``."""
    if rot_deg:
        a = math.radians(rot_deg)
        c, s = math.cos(a), math.sin(a)
        # x' = x c + y s ; y' = -x s + y c ; then translate
        g = shapely.affinity.affine_transform(g, [c, s, -s, c, at[0], at[1]])
    else:
        g = shapely.affinity.translate(g, at[0], at[1])
    return g


# ---------------------------------------------------------------------------------------------
# board-level unions
# ---------------------------------------------------------------------------------------------
def _layer_items(board: "Board", layer: str) -> tuple[dict[str, list[BaseGeometry]], list[tuple[bool, BaseGeometry]]]:
    """Copper primitives on ``layer``: ``{net: [geoms]}`` for ordinary copper and an ordered list of
    (dark, geom) for polarity-sensitive shapes (Gerber/ODB++ features)."""
    by_net: dict[str, list[BaseGeometry]] = {}
    ordered: list[tuple[bool, BaseGeometry]] = []

    def add(net: str, g: BaseGeometry) -> None:
        if g is not None and not g.is_empty:
            by_net.setdefault(net or "", []).append(g)

    for t in board.tracks:
        if t.layer == layer:
            add(t.net, stroke([t.start, t.end], t.width))
    for a in board.arcs:
        if a.layer == layer:
            add(a.net, stroke(a.points or [a.start, a.mid, a.end], a.width))
    for v in board.vias:
        if layer in (v.pad_layers if v.pad_layers is not None else v.layers):
            add(v.net, circle_polygon(v.at, v.diameter / 2))
    for fp in board.footprints:
        for p in fp.pads:
            if layer in p.layers and p.outline and not p.copper_in_shapes:
                add(p.net, polygon_from_ring(p.outline))
    for z in board.zones:
        if z.keepout:
            continue
        for ring in z.fills.get(layer, []):
            g = polygon_from_ring(ring)
            if z.fill_stroke_width > 0:
                g = g.buffer(z.fill_stroke_width / 2, quad_segs=quad_segs_for(z.fill_stroke_width / 2))
            add(z.net, g)
    shapes = [s for s in board.shapes if s.layer == layer]
    has_clear = any(not s.dark for s in shapes)
    for s in shapes:
        g = shape_geometry(s)
        if g is None or g.is_empty:
            continue
        if has_clear:  # polarity matters: apply in file order, nets are lost on this layer
            ordered.append((s.dark, g))
        else:
            add(s.net, g)
    return by_net, ordered


def shape_geometry(s) -> BaseGeometry | None:
    """Shapely geometry of a :class:`~pcb_em_sim.board.model.CopperShape`."""
    if s.geom is not None:
        return s.geom
    if s.polygon is not None:
        g = polygon_from_ring(s.polygon, s.holes)
        if s.width > 0:
            g = g.union(stroke(list(s.polygon) + [s.polygon[0]], s.width))
        return g
    if s.path is not None:
        return stroke(s.path, s.width)
    return None


def _apply_ordered(base: BaseGeometry, ordered: list[tuple[bool, BaseGeometry]]) -> BaseGeometry:
    """Apply dark/clear features in order, batching runs of equal polarity."""
    g = base
    i = 0
    while i < len(ordered):
        dark = ordered[i][0]
        j = i
        batch = []
        while j < len(ordered) and ordered[j][0] == dark:
            batch.append(ordered[j][1])
            j += 1
        u = shapely.union_all(batch)
        g = shapely.union(g, u) if dark else shapely.difference(g, u)
        i = j
    return g


def _drill_cut(board: "Board") -> BaseGeometry:
    """Union of all drilled holes (copper is removed where the board is drilled)."""
    if "drills" in board._cache:
        return board._cache["drills"]
    geoms = []
    for h in board.holes:
        if h.end is not None and h.end != h.at:
            geoms.append(stroke([h.at, h.end], h.diameter))
        else:
            geoms.append(circle_polygon(h.at, h.diameter / 2))
    g = shapely.union_all(geoms) if geoms else _EMPTY
    board._cache["drills"] = g
    return g


def net_unions(board: "Board", layer: str) -> dict[str, BaseGeometry]:
    """Copper on ``layer`` unioned per net (drilled holes removed). Net ``""`` = copper without a net
    (graphic copper, or all copper of formats without netlist)."""
    by_net, ordered = _layer_items(board, layer)
    drills = _drill_cut(board)
    out: dict[str, BaseGeometry] = {}
    for net, geoms in by_net.items():
        g = shapely.union_all(geoms)
        if ordered and net == "":
            g = _apply_ordered(g, ordered)
        if not drills.is_empty:
            g = g.difference(drills)
        out[net] = _polygonal(g)
    if ordered and "" not in by_net:
        g = _apply_ordered(_EMPTY, ordered)
        if not drills.is_empty:
            g = g.difference(drills)
        out[""] = _polygonal(g)
    return out


def layer_union(board: "Board", layer: str) -> BaseGeometry:
    """Union of all copper on ``layer`` (drilled holes removed)."""
    parts = [g for g in board.net_geometry(layer).values() if not g.is_empty]
    if not parts:
        return _EMPTY
    return _polygonal(shapely.union_all(parts))


def connectivity_islands(board: "Board", layer: str) -> list[BaseGeometry]:
    """Connected copper islands of one layer (for boards without a netlist, e.g. Gerber)."""
    g = board.layer_geometry(layer)
    if g.is_empty:
        return []
    return list(g.geoms) if isinstance(g, MultiPolygon) else [g]


def outline_polygon(board: "Board") -> BaseGeometry:
    """Board shape from the outline segments: the largest closed contour minus inner cut-outs.

    Falls back to the outline's bounding box (with a warning) when the contour does not close.
    """
    if not board.outline:
        return _EMPTY
    lines = [LineString(s.points) for s in board.outline if len(s.points) >= 2]
    if not lines:
        return _EMPTY
    # snap endpoints that are within 5 µm so slightly open contours still polygonize
    merged = shapely.union_all([shapely.set_precision(L, 1e-6) for L in lines])
    polys = list(shapely.polygonize(list(merged.geoms) if hasattr(merged, "geoms") else [merged]).geoms)
    if not polys:
        board.warn("board outline does not form a closed contour; using its bounding box as the board shape")
        x0, y0, x1, y1 = shapely.union_all(lines).bounds
        return box(x0, y0, x1, y1)
    polys.sort(key=lambda p: p.area, reverse=True)
    outer = Polygon(polys[0].exterior)
    holes = [p for p in polys[1:] if outer.contains(p.representative_point()) and p.area > 0]
    # polygonize returns faces; a face inside another face is a cut-out only at even depth
    result = outer
    for h in holes:
        depth = sum(1 for q in polys if q is not h and Polygon(q.exterior).contains(h.representative_point()))
        if depth % 2 == 1:
            result = result.difference(Polygon(h.exterior))
    return result


def board_bbox(board: "Board") -> tuple[float, float, float, float]:
    """Bounding box of the outline centre line; falls back to all copper."""
    pts = [p for s in board.outline for p in s.points]
    if pts:
        a = np.asarray(pts)
        return (float(a[:, 0].min()), float(a[:, 1].min()), float(a[:, 0].max()), float(a[:, 1].max()))
    geoms = [board.layer_geometry(L.name) for L in board.copper_layers]
    geoms = [g for g in geoms if not g.is_empty]
    if not geoms:
        return (0.0, 0.0, 0.0, 0.0)
    return tuple(float(v) for v in shapely.union_all(geoms).bounds)  # type: ignore[return-value]
