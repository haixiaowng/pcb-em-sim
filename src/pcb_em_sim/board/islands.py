"""Synthetic nets for boards without a netlist (Gerbers without X2 ``.N`` attributes).

Every connected copper island of every layer gets a stable id ``island:L<layer number>:<k>`` (layers counted
1..n from the top, islands numbered by the lower-left corner of their bounding box, then area). Islands are
joined across layers where a via (on its pad layers) or a plated hole (on every copper layer) lands on
them; each connected group becomes one synthetic net ``~net<k>`` (numbered by its first island in
top-layer reading order). This is what a netlist-less board can offer the UI's net highlight and the DC
solver: copper that is galvanically connected through the board shares one name.

Limits: connections made only by component bodies (resistors, 0 Ω links, jumpers) are invisible, as on
the bare board; a via or plated hole joins the islands that touch a circle 10 µm larger than its drill.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import shapely
from shapely.geometry import MultiPolygon, Point
from shapely.strtree import STRtree

from .model import Board

SYNTH_PREFIX = "~net"


@dataclass
class IslandNets:
    #: layer name -> list of (island id, polygon), in id order
    islands: dict[str, list[tuple[str, object]]] = field(default_factory=dict)
    #: island id -> synthetic net name
    net_of: dict[str, str] = field(default_factory=dict)
    #: synthetic net name -> island ids
    members: dict[str, list[str]] = field(default_factory=dict)
    #: via index -> synthetic net name ("" if it touches no copper)
    via_net: dict[int, str] = field(default_factory=dict)

    def layer_nets(self, layer: str) -> dict[str, object]:
        """``{synthetic net: (Multi)Polygon}`` on ``layer``."""
        out: dict[str, list] = {}
        for iid, g in self.islands.get(layer, []):
            out.setdefault(self.net_of[iid], []).append(g)
        return {n: (gs[0] if len(gs) == 1 else shapely.union_all(gs)) for n, gs in out.items()}


def _polys(g) -> list:
    if g is None or g.is_empty:
        return []
    if isinstance(g, MultiPolygon):
        return list(g.geoms)
    if g.geom_type == "Polygon":
        return [g]
    return [p for p in getattr(g, "geoms", []) if p.geom_type == "Polygon"]


def island_nets(board: Board) -> IslandNets:
    """Compute (and cache on the board) the island ids and synthetic nets."""
    key = "island_nets"
    if key in board._cache:
        return board._cache[key]
    res = IslandNets()
    trees: dict[str, tuple[STRtree, list[str]]] = {}
    parent: dict[str, str] = {}

    def find(a: str) -> str:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb, key=_order)] = min(ra, rb, key=_order)

    order: dict[str, tuple] = {}

    def _order(iid: str) -> tuple:
        return order[iid]

    for li, L in enumerate(board.copper_layers):
        polys = _polys(board.layer_geometry(L.name))
        polys.sort(key=lambda p: (round(p.bounds[1], 7), round(p.bounds[0], 7), -p.area))
        items = []
        for k, p in enumerate(polys, 1):
            iid = f"island:L{li + 1}:{k}"
            parent[iid] = iid
            order[iid] = (li, k)
            items.append((iid, p))
        res.islands[L.name] = items
        if items:
            trees[L.name] = (STRtree([p for _, p in items]), [i for i, _ in items])

    def hits(layer: str, pt: Point) -> list[str]:
        t = trees.get(layer)
        if t is None:
            return []
        tree, ids = t
        return [ids[i] for i in tree.query(pt, predicate="intersects")]

    names = board.copper_layer_names
    via_islands: dict[int, list[str]] = {}
    for vi, v in enumerate(board.vias):
        pt = _probe(v.at, v.drill)
        layers = list(v.pad_layers) if v.pad_layers is not None else _span(names, v.layers or names)
        found = [i for ln in layers for i in hits(ln, pt)]
        via_islands[vi] = found
        for a, b in zip(found, found[1:]):
            union(a, b)
    for h in board.holes:
        if not h.plated:
            continue
        pt = _probe(h.at, h.diameter)
        found = [i for ln in names for i in hits(ln, pt)]
        for a, b in zip(found, found[1:]):
            union(a, b)
    for p in board.pads:
        if p.drill and p.kind == "thru_hole":
            pt = _probe(p.at, min(p.drill))
            found = [i for ln in names for i in hits(ln, pt)]
            for a, b in zip(found, found[1:]):
                union(a, b)

    roots = sorted({find(i) for i in parent}, key=_order)
    root_name = {r: f"{SYNTH_PREFIX}{k}" for k, r in enumerate(roots, 1)}
    for iid in sorted(parent, key=_order):
        n = root_name[find(iid)]
        res.net_of[iid] = n
        res.members.setdefault(n, []).append(iid)
    for vi, found in via_islands.items():
        res.via_net[vi] = res.net_of[found[0]] if found else ""
    board._cache[key] = res
    return res


def _probe(at, drill: float | None):
    """Circle slightly larger than the drill: copper geometry has the hole cut out, so the barrel's
    connection to a layer is the annular ring around it."""
    return Point(at).buffer((drill or 0.0) / 2 + 10e-6, 16)


def _span(names: list[str], layers: list[str]) -> list[str]:
    """Copper layers a via connects: its listed layers, or every layer between its two end layers."""
    idx = [names.index(n) for n in layers if n in names]
    if len(idx) == 2 and abs(idx[0] - idx[1]) > 1:
        lo, hi = sorted(idx)
        return names[lo:hi + 1]
    return [names[i] for i in idx] if idx else names
