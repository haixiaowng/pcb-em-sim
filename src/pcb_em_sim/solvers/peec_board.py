"""PEEC models of PCB copper: graded-grid sheet meshes of traces, pours and return planes, vias, pad ports.

Every copper layer inside the window becomes a grid of cells on one tensor grid shared by all layers. Grid lines
sit on every copper edge, pad edge and via (so Manhattan copper is represented exactly) and are graded from
``h_min`` at those lines to ``h_max`` between them. A cell whose centre is copper is a PEEC node; neighbouring
copper cells are linked by a bar ``centre -> centre`` with the cell's width and the copper thickness (split into
``nt`` filaments through the thickness). Vias are vertical bars (equal-GMD square of the barrel, barrel
resistance). Pads are equipotential regions (their internal links get ``PAD_SIGMA_FACTOR`` x the conductivity);
the port is a 1 V source between two pad nodes (report decision: port sized to the pad footprint) and closed
switches are zero-impedance shorts between pads.

:func:`loop_model` builds the :class:`~pcb_em_sim.solvers.peec.PeecModel`; :func:`loop_from_board` does it from a
:class:`~pcb_em_sim.board.model.Board` for a hot loop given by its nets, its port component and its closed
switches, inside a 30-40 mm window (report: windows >= 5 mm beyond the loop stay within 0.1 % of the full board).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Sequence

import numpy as np
import shapely
from shapely.geometry import box as sbox
from shapely.geometry.base import BaseGeometry

from ..constants import RHO_CU
from .peec import PAD_SIGMA_FACTOR, SIGMA_CU, PeecModel

#: default via barrel plating thickness (IPC-6012 class 2 minimum average 20 um; 25 um typical) - flagged
VIA_PLATING_M = 25e-6


@dataclass
class SheetLayer:
    """One copper sheet: the copper of one net on one layer (different nets on a layer are separate sheets, so
    cells of neighbouring nets are never linked across a clearance gap)."""
    name: str                        # unique sheet name, e.g. "Top|GND"
    z: float                         # centre height of the copper (m)
    thickness: float
    geometry: BaseGeometry           # copper of the sheet (board frame, m)
    sigma: float = SIGMA_CU
    layer: str = ""                  # board layer name (informational)
    net: str = ""


@dataclass
class ViaSpec:
    x: float
    y: float
    drill: float
    layers: list[str]                # layer names it connects (any order)
    plating: float = VIA_PLATING_M
    name: str = ""


@dataclass
class PadSpec:
    name: str
    layer: str
    geometry: BaseGeometry           # pad copper (equipotential)


@dataclass
class GridSpec:
    h_min: float = 0.1e-3            # cell size at copper/pad/via edges
    h_max: float = 1.0e-3            # largest cell size
    growth: float = 1.6
    nt: int = 1                      # filaments through the copper thickness


def graded_lines(keys: Sequence[float], lo: float, hi: float, h_min: float, h_max: float, growth: float) -> np.ndarray:
    """Grid line coordinates through every key, graded from h_min at keys to h_max between them."""
    k = np.unique(np.clip(np.asarray(list(keys) + [lo, hi], float), lo, hi))
    # merge keys closer than h_min / 2
    merged = [k[0]]
    for v in k[1:]:
        if v - merged[-1] >= 0.5 * h_min:
            merged.append(v)
        elif v == hi:
            merged[-1] = hi
    k = np.array(merged)
    out = [k[0]]
    for a, b in zip(k[:-1], k[1:]):
        g = b - a
        sizes_l: list[float] = []
        s, acc = h_min, 0.0
        while acc + s < g / 2:
            sizes_l.append(s)
            acc += s
            s = min(s * growth, h_max)
        rest = g - 2 * acc
        mid = max(1, int(math.ceil(rest / h_max - 1e-9))) if rest > 1e-15 else 0
        sizes = sizes_l + [rest / mid] * mid + sizes_l[::-1] if mid else sizes_l + sizes_l[::-1]
        sizes = np.array(sizes if sizes else [g])
        sizes *= g / sizes.sum()
        out.extend((a + np.cumsum(sizes))[:-1].tolist())
        out.append(b)
    return np.array(out)


def _edge_keys(geoms: Sequence[BaseGeometry], tol: float) -> tuple[list[float], list[float]]:
    xs, ys = [], []
    for g in geoms:
        if g is None or g.is_empty:
            continue
        gs = g.simplify(tol / 2, preserve_topology=True)
        c = shapely.get_coordinates(gs.boundary if hasattr(gs, "boundary") else gs)
        xs.extend(c[:, 0].tolist())
        ys.extend(c[:, 1].tolist())
    return xs, ys


#: cut-cell sheets (partial cells and face widths, see _cut_cells). Off by default: the partial cells' filaments sit
#: on the cell centre lines, partly outside the copper, which lowered the MPPT buck-loop L by 3-4 %; the loop R_dc
#: is instead taken from the conforming sheet-DC FEM (see dc_resistance_fem)
CUT_CELLS = False
#: sub-samples per cell side for the cut-cell copper fractions (area and face widths)
CUT_SAMPLES = 4
#: a cell whose centre is outside the copper still carries a node when this fraction of it is copper
CUT_MIN_AREA = 0.25


def _cut_cells(G: BaseGeometry, xl: np.ndarray, yl: np.ndarray, CX: np.ndarray, CY: np.ndarray):
    """Copper cells and face widths of a sheet on the tensor grid (cut cells by sub-sampling).

    A cell is copper when its centre is in the copper or at least ``CUT_MIN_AREA`` of it is; a link between two
    copper cells has the width (fraction of the face length) of the copper crossing their shared face. Staircased
    diagonal or curved copper then keeps its conduction: with centre sampling alone, a strip at 45 degrees
    conducts only through its 4-connected staircase (the tier-1 R_dc of the MPPT buck loop came out 10-20 % above
    the tier-2 3D FEM and the J3 sheet-DC FEM on the true polygons). Manhattan copper on grid lines is unchanged
    (fractions exactly 0 or 1). Returns (mask, fx, fy): fx[i, j] for the face between cells (i, j) and
    (i + 1, j), fy[i, j] for (i, j) and (i, j + 1), as fractions of the face length."""
    nx, ny = CX.shape
    if G is None or G.is_empty:
        z = np.zeros((nx, ny), bool)
        return z, np.zeros((nx - 1, ny)), np.zeros((nx, ny - 1))
    if not CUT_CELLS:                                  # centre sampling, full-width links
        return shapely.contains_xy(G, CX, CY), np.ones((nx - 1, ny)), np.ones((nx, ny - 1))
    n = CUT_SAMPLES
    u = (np.arange(n) + 0.5) / n
    dx, dy = np.diff(xl), np.diff(yl)
    sx = (xl[:-1, None] + dx[:, None] * u[None, :])          # (nx, n) sub-sample x per cell
    sy = (yl[:-1, None] + dy[:, None] * u[None, :])          # (ny, n)
    # area fraction: n x n sub-points per cell
    PX = np.broadcast_to(sx[:, None, :, None], (nx, ny, n, n))
    PY = np.broadcast_to(sy[None, :, None, :], (nx, ny, n, n))
    frac = shapely.contains_xy(G, PX.ravel(), PY.ravel()).reshape(nx, ny, n * n).mean(axis=2)
    mask = shapely.contains_xy(G, CX, CY) | (frac >= CUT_MIN_AREA)
    # x faces at x = xl[i + 1], n points along y in cell row j
    FX = np.broadcast_to(xl[1:-1, None, None], (nx - 1, ny, n))
    FY = np.broadcast_to(sy[None, :, :], (nx - 1, ny, n))
    fx = shapely.contains_xy(G, FX.ravel(), FY.ravel()).reshape(nx - 1, ny, n).mean(axis=2)
    GX = np.broadcast_to(sx[:, None, :], (nx, ny - 1, n))
    GY = np.broadcast_to(yl[None, 1:-1, None], (nx, ny - 1, n))
    fy = shapely.contains_xy(G, GX.ravel(), GY.ravel()).reshape(nx, ny - 1, n).mean(axis=2)
    return mask, fx, fy


@dataclass
class SheetModelInfo:
    window: tuple[float, float, float, float]
    xlines: np.ndarray
    ylines: np.ndarray
    cells: dict = field(default_factory=dict)          # layer -> number of copper cells
    links: int = 0
    vias: int = 0
    warnings: list[str] = field(default_factory=list)
    node_of_pad: dict = field(default_factory=dict)
    grid: GridSpec | None = None


def loop_model(layers: Sequence[SheetLayer], window: tuple[float, float, float, float], *,
               vias: Sequence[ViaSpec] = (), pads: Sequence[PadSpec] = (),
               port: tuple[str, str] | None = None, port_column: bool = False,
               shorts: Sequence[tuple[str, str]] = (), grid: GridSpec = GridSpec(),
               extra_keys: tuple[Sequence[float], Sequence[float]] = ((), ()),
               copper_edge_keys: bool = True, max_filaments: int | None = None,
               body_height: float | None = None, description: str = "") -> tuple[PeecModel, SheetModelInfo]:
    """Build the PEEC model of copper sheets in a window (see the module docstring).

    ``port`` = (plus pad, minus pad); ``port_column`` adds the port's vertical current column (pads on
    different layers). ``shorts`` are closed switches between pads (e.g. a FET's drain and source).
    ``copper_edge_keys``: put grid lines on every copper edge (exact Manhattan copper; benchmarks) or only on
    pads and vias (boards: copper outlines are then followed by the cells, staircase). ``max_filaments``: the grid
    is coarsened in 1.25x steps until the estimated filament count fits (the dense solve scales as N^2-N^3).
    ``body_height``: model the port component and the closed switches as current paths (posts on the pads up to
    this height above the copper surface, joined by a bridge) instead of ideal zero-length links; tier 2 meshes
    the same bodies, so both tiers solve the same loop.
    """
    x0, y0, x1, y1 = window
    win = sbox(x0, y0, x1, y1)
    geoms = {L.name: L.geometry.intersection(win) for L in layers}
    zs = {L.name: L.z for L in layers}

    def layout(g: GridSpec):
        if copper_edge_keys:
            kx, ky = _edge_keys(list(geoms.values()) + [p.geometry for p in pads], g.h_min)
        else:
            # boards: lines on the pads and on the outline of the forward-path copper (every net except the one
            # with the largest copper area in the window, normally the return plane), simplified to the cell size
            area: dict[str, float] = {}
            for L in layers:
                area[L.net] = area.get(L.net, 0.0) + geoms[L.name].area
            ret = max(area, key=area.get) if area else None
            fwd = [geoms[L.name].simplify(g.h_max, preserve_topology=False) for L in layers if L.net != ret]
            kx, ky = _edge_keys([p.geometry.envelope for p in pads] + fwd, g.h_min)
        for v in (vias if copper_edge_keys else ()):        # boards: a via joins the cell it falls in
            r = v.drill / 2
            kx += [v.x - r, v.x + r]
            ky += [v.y - r, v.y + r]
        kx += list(extra_keys[0])
        ky += list(extra_keys[1])
        xl = graded_lines(kx, x0, x1, g.h_min, g.h_max, g.growth)
        yl = graded_lines(ky, y0, y1, g.h_min, g.h_max, g.growth)
        cx, cy = (xl[:-1] + xl[1:]) / 2, (yl[:-1] + yl[1:]) / 2
        CX, CY = np.meshgrid(cx, cy, indexing="ij")
        pad_masks = {p.name: (p.layer, shapely.contains_xy(p.geometry, CX, CY)) for p in pads}
        masks, faces = {}, {}
        for L in layers:
            # conducting copper of the sheet: its polygons, its pads and the holes of the vias joining it (the
            # barrel meets the whole pad ring, as in tier 2, not one cell in a drilled-out hole)
            parts = [geoms[L.name]] + [p.geometry for p in pads if p.layer == L.name]
            parts += [shapely.Point(v.x, v.y).buffer(v.drill / 2 + v.plating, 16) for v in vias
                      if L.name in v.layers]
            G = shapely.union_all([q for q in parts if q is not None and not q.is_empty]) if len(parts) > 1 \
                else parts[0]
            mask, fx, fy = _cut_cells(G, xl, yl, CX, CY)
            for lay, pm in pad_masks.values():
                if lay == L.name:
                    mask |= pm
            masks[L.name], faces[L.name] = mask, (fx, fy)
        for v in vias:                                         # the via's own cell is copper of each sheet it joins
            i = int(np.clip(np.searchsorted(xl, v.x) - 1, 0, len(cx) - 1))
            j = int(np.clip(np.searchsorted(yl, v.y) - 1, 0, len(cy) - 1))
            for l in v.layers:
                if l in masks:
                    masks[l][i, j] = True
        nlinks = sum(int((mk[:-1, :] & mk[1:, :] & (faces[k][0] > 0)).sum()
                         + (mk[:, :-1] & mk[:, 1:] & (faces[k][1] > 0)).sum()) for k, mk in masks.items())
        return xl, yl, cx, cy, CX, CY, pad_masks, masks, faces, nlinks * g.nt + len(vias)

    for _ in range(40):
        xl, yl, cx, cy, CX, CY, pad_masks, masks, faces, nfil = layout(grid)
        if max_filaments is None or nfil <= max_filaments:
            break
        grid = GridSpec(grid.h_min * 1.1, grid.h_max * 1.1, grid.growth, grid.nt)
    dx, dy = np.diff(xl), np.diff(yl)
    m = PeecModel(description or "PCB loop (sheet-grid PEEC)")
    info = SheetModelInfo(window, xl, yl)
    node_idx: dict[str, np.ndarray] = {}
    for gi, L in enumerate(layers):
        mask = masks[L.name]
        idx = np.full(CX.shape, -1, int)
        m.groups[gi] = L.name
        for i, j in zip(*np.nonzero(mask)):
            idx[i, j] = m.add_node((cx[i], cy[j], L.z), group=gi)
        node_idx[L.name] = idx
        info.cells[L.name] = int(mask.sum())
        padm = np.zeros(CX.shape, bool)
        for pname, (lay, pm) in pad_masks.items():
            if lay == L.name:
                padm |= pm
        # x / y links: width = the copper length across the shared cell face (cut cells, see _cut_cells)
        fx, fy = faces[L.name]
        both = mask[:-1, :] & mask[1:, :] & (fx > 0)
        for i, j in zip(*np.nonzero(both)):
            sig = L.sigma * (PAD_SIGMA_FACTOR if padm[i, j] and padm[i + 1, j] else 1.0)
            m.add_bar(idx[i, j], idx[i + 1, j], fx[i, j] * dy[j], L.thickness, wdir=(0, 1.0, 0), sigma=sig,
                      nt=grid.nt, group=gi)
        nl = int(both.sum())
        both = mask[:, :-1] & mask[:, 1:] & (fy > 0)
        for i, j in zip(*np.nonzero(both)):
            sig = L.sigma * (PAD_SIGMA_FACTOR if padm[i, j] and padm[i, j + 1] else 1.0)
            m.add_bar(idx[i, j], idx[i, j + 1], fy[i, j] * dx[i], L.thickness, wdir=(1.0, 0, 0), sigma=sig,
                      nt=grid.nt, group=gi)
        info.links += nl + int(both.sum())
    info.grid = grid

    def cell_node(layer: str, x: float, y: float, within: float | None = None) -> int | None:
        idx = node_idx[layer]
        i = int(np.clip(np.searchsorted(xl, x) - 1, 0, len(cx) - 1))
        j = int(np.clip(np.searchsorted(yl, y) - 1, 0, len(cy) - 1))
        if idx[i, j] >= 0:
            return int(idx[i, j])
        ii, jj = np.nonzero(idx >= 0)
        if len(ii) == 0:
            return None
        d = np.hypot(cx[ii] - x, cy[jj] - y)
        k = int(np.argmin(d))
        if within is not None and d[k] > within:
            return None
        return int(idx[ii[k], jj[k]])

    for v in vias:
        lays = sorted([l for l in v.layers if l in node_idx], key=lambda l: zs[l])
        nodes = []
        for l in lays:
            n = cell_node(l, v.x, v.y, within=max(v.drill, 2 * grid.h_min))
            if n is None:
                info.warnings.append(f"via {v.name or (v.x, v.y)}: no copper of the loop's nets on {l} at the via")
            else:
                nodes.append((l, n))
        r_in = v.drill / 2
        area = math.pi * ((r_in + v.plating) ** 2 - r_in ** 2)
        side = (r_in + v.plating) / 0.44705                 # square with the GMD of a thin tube (= its radius)
        for (la, na), (lb, nb) in zip(nodes[:-1], nodes[1:]):
            ln = abs(zs[lb] - zs[la])
            if ln <= 0:
                continue
            sig_eff = (1.0 / RHO_CU) * area / (side * side)     # R = rho l / A_barrel
            m.add_bar(na, nb, side, side, wdir=(1.0, 0, 0), sigma=sig_eff, kind="via",
                      p0=(v.x, v.y, zs[la]), p1=(v.x, v.y, zs[lb]), name=v.name)
            info.vias += 1
    pad_node: dict[str, int] = {}
    for p in pads:
        c = p.geometry.representative_point() if not p.geometry.centroid.within(p.geometry) else p.geometry.centroid
        n = cell_node(p.layer, c.x, c.y)
        if n is None:
            raise ValueError(f"pad {p.name}: no copper cell on {p.layer}")
        pad_node[p.name] = n
    info.node_of_pad = pad_node
    zmid = 0.5 * (max(zs.values()) + min(zs.values())) if zs else 0.0
    padspec = {p.name: p for p in pads}
    sheet_t = {L.name: L.thickness for L in layers}

    def body(a: str, b: str) -> tuple[int, int, dict, dict]:
        """Component current path a -> b: two posts of the pad footprints up to ``body_height`` above the
        copper surface (below it for bottom-side parts) joined by a bridge bar; returns the post-top nodes."""
        out = []
        for nm in (a, b):
            ps = padspec[nm]
            z = zs[ps.layer]
            sgn = 1.0 if z >= zmid else -1.0
            surf = z + sgn * sheet_t[ps.layer] / 2
            c = ps.geometry.centroid
            bx0, by0, bx1, by1 = ps.geometry.bounds
            out.append((nm, c.x, c.y, surf, surf + sgn * body_height, bx1 - bx0, by1 - by0))
        (na, xa, ya, sa, ta, wa, ha), (nb, xb, yb, sb, tb, wb, hb) = out
        top_a = m.add_node((xa, ya, ta))
        top_b = m.add_node((xb, yb, tb))
        wbr = max(min(wa, ha, wb, hb), 1e-5)
        m.add_bar(top_a, top_b, wbr, wbr, sigma=SIGMA_CU * PAD_SIGMA_FACTOR, kind="body", name=f"{a}-{b} body")
        post_a = {"p0": (xa, ya, min(sa, ta)), "p1": (xa, ya, max(sa, ta)), "width": wa, "thickness": ha}
        post_b = {"p0": (xb, yb, min(sb, tb)), "p1": (xb, yb, max(sb, tb)), "width": wb, "thickness": hb}
        return top_a, top_b, post_a, post_b

    def post(node: int, top: int, spec: dict) -> None:
        p0 = np.array(spec["p0"])
        p1 = np.array(spec["p1"])
        lo_is_node = abs(m.nodes[node][2] - p0[2]) < abs(m.nodes[node][2] - p1[2])
        m.add_bar(node if lo_is_node else top, top if lo_is_node else node, spec["width"], spec["thickness"],
                  wdir=(1.0, 0, 0), sigma=SIGMA_CU * PAD_SIGMA_FACTOR, kind="body", p0=p0, p1=p1)

    for a, b in shorts:
        if body_height:
            ta, tb, pa_, pb_ = body(a, b)
            post(pad_node[a], ta, pa_)
            post(pad_node[b], tb, pb_)
        else:
            m.add_contact(pad_node[a], pad_node[b], kind="short", name=f"{a}-{b}")
    if port and body_height:
        pa, pb = port
        ta, tb, pa_, pb_ = body(pa, pb)
        post(pad_node[pa], ta, pa_)
        # the source sits in the minus pad's post (the port column), so the post's field is counted
        col = dict(pb_, wdir=(1.0, 0, 0))
        m.set_port(tb, pad_node[pb], column=col, name=f"{pa}/{pb}")
        port = None
    if port:
        pa, pb = port
        col = None
        if port_column:
            ga = next(p for p in pads if p.name == pa)
            gb = next(p for p in pads if p.name == pb)
            bx0, by0, bx1, by1 = ga.geometry.intersection(gb.geometry).bounds if ga.geometry.intersects(gb.geometry) \
                else ga.geometry.bounds
            za, zb = zs[ga.layer], zs[gb.layer]
            tz = next(L.thickness for L in layers if L.name == gb.layer), next(L.thickness for L in layers if L.name == ga.layer)
            lo, hi = (zb + tz[0] / 2, za - tz[1] / 2) if zb < za else (za + tz[1] / 2, zb - tz[0] / 2)
            xc, yc = (bx0 + bx1) / 2, (by0 + by1) / 2
            col = {"p0": (xc, yc, lo), "p1": (xc, yc, hi), "width": bx1 - bx0, "thickness": by1 - by0,
                   "wdir": (1.0, 0, 0)}
        m.set_port(pad_node[pa], pad_node[pb], column=col, name=f"{pa}/{pb}")
    m.meta.update(window_m=list(window), grid=dict(h_min=grid.h_min, h_max=grid.h_max, growth=grid.growth,
                                                  nt=grid.nt, nx=len(cx), ny=len(cy)),
                  cells=info.cells, vias=info.vias, warnings=info.warnings)
    return m, info


# ---------------------------------------------------------------------------------------------
# board API
# ---------------------------------------------------------------------------------------------
@dataclass
class HotLoop:
    """A high-di/dt loop on a board: the port component (its two pads; e.g. the input capacitor), the closed
    switches (pad pairs shorted, e.g. high-side and low-side FET drain-source) and the nets the loop runs on."""
    name: str
    port: tuple[str, str, str]                          # (ref, plus pad, minus pad)
    shorts: list[tuple[str, str, str]] = field(default_factory=list)   # (ref, pad a, pad b)
    nets: list[str] = field(default_factory=list)       # default: the nets of the port and short pads
    window: tuple[float, float, float, float] | None = None   # default: 30-40 mm square around the loop pads


def _side_layer(board, ref: str) -> str:
    fp = board.footprint(ref)
    names = board.copper_layer_names
    return names[-1] if fp is not None and fp.side == "bottom" else names[0]


def _pad_poly(p) -> BaseGeometry:
    from shapely.geometry import Point, Polygon
    return Polygon(p.outline) if len(p.outline) >= 3 else Point(*p.at).buffer(min(p.size) / 2)


def loop_window(board, loop: HotLoop, side_min: float = 30e-3, side_max: float = 40e-3,
                margin: float = 5e-3) -> tuple[float, float, float, float]:
    """Square window centred on the loop's pads: side = pad extent + 2 x margin, clamped to 30-40 mm (report:
    a window reaching >= 5 mm beyond the loop stays within 0.1 % of the full-board L)."""
    pts = []
    for ref, *pads in [loop.port] + list(loop.shorts):
        for n in pads:
            p = board.pad(ref, n)
            if p is None:
                raise ValueError(f"hot loop {loop.name}: pad {ref}.{n} not found on the board")
            pts.append(p.at)
    xs, ys = [q[0] for q in pts], [q[1] for q in pts]
    ext = max(max(xs) - min(xs), max(ys) - min(ys))
    side = min(max(ext + 2 * margin, side_min), max(side_max, ext + 2 * margin))
    cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
    return (cx - side / 2, cy - side / 2, cx + side / 2, cy + side / 2)


def loop_chain(board, loop: HotLoop) -> list[tuple[str, tuple[str, str], tuple[str, str]]] | None:
    """The loop as a series chain of nets: [(net, (ref, entry pad), (ref, exit pad)), ...] from the port's plus pad
    through the closed switches back to its minus pad; None when it is not a simple chain (parallel switches, a
    net with more than two loop pads)."""
    ref, pa, pb = loop.port
    net_of = lambda r, n: board.pad(r, n).net               # noqa: E731
    end_net = net_of(ref, pb)
    left = list(loop.shorts)
    chain, entry = [], (ref, pa)
    for _ in range(len(loop.shorts) + 1):
        net = net_of(*entry)
        cand = [(s, k) for s in left for k in (1, 2) if net_of(s[0], s[k]) == net]
        if net == end_net:
            if cand:
                return None
            chain.append((net, entry, (ref, pb)))
            return chain if not left else None
        if len(cand) != 1:
            return None
        (sr, a, b), k = cand[0]
        left.remove((sr, a, b))
        chain.append((net, entry, (sr, (a, b)[k - 1])))
        entry = (sr, (a, b)[2 - k])
    return None


def dc_resistance_fem(board, loop: HotLoop, *, window: tuple | None = None, h: float = 0.5e-3,
                      plating: float = VIA_PLATING_M) -> dict | None:
    """Loop R_dc with the conforming sheet-DC FEM (J3: P1 triangles on the true copper polygons, barrels from
    every via and through-hole pad, clipped to the PEEC window): the sum over the chain of nets (1 A in at the
    entry pad, 0 V at the exit pad; closed switches and the port component ideal). None when the loop is not a
    simple series chain. The cell grid of the PEEC follows non-Manhattan copper as a staircase (a 45 degree strip
    conducts 10-35 % worse at 0.25-0.5 mm cells), so this is the more accurate loop R_dc."""
    import time as _time

    from shapely.geometry import box as _box

    from . import sheet_dc as S
    chain = loop_chain(board, loop)
    if chain is None:
        return None
    t0 = _time.perf_counter()
    win = window or loop_window(board, loop)
    W = _box(*win)
    parts, dofs = [], 0
    for net, (ra, na), (rb, nb) in chain:
        m, _ = S.model_from_board(board, net, h=h, plating=plating)
        for L in m.layers:
            L.geometry = L.geometry.intersection(W)
        m.layers = [L for L in m.layers if not L.geometry.is_empty]
        names = {L.name for L in m.layers}
        vias = []
        for v in m.vias:
            v.layers = [l for l in v.layers if l in names]
            if len(v.layers) >= 2 and W.contains(_box(v.x - 1e-9, v.y - 1e-9, v.x + 1e-9, v.y + 1e-9)):
                vias.append(v)
        m.vias = vias
        m.terminals = [S.pad_terminal(board, m, ra, na, current=1.0), S.pad_terminal(board, m, rb, nb, voltage=0.0)]
        r = S.solve_sheet_dc(m)
        R = float(r.terminal_voltage[m.terminals[0].name])
        dofs += int(r.dofs)
        parts.append({"net": net, "from": f"{ra}.{na}", "to": f"{rb}.{nb}", "R_ohm": R, "dofs": int(r.dofs)})
    return {"R_dc": sum(p["R_ohm"] for p in parts), "per_net": parts, "dofs": dofs, "h_m": h,
            "runtime_s": _time.perf_counter() - t0, "window_m": list(win),
            "method": "J3 sheet-DC FEM (P1 triangles on the true copper polygons, barrels from vias and "
                      "through-hole pads), sum over the loop's chain of nets, closed switches and port ideal"}


#: height of the component current path above the copper (port component and closed switches), flagged default
BODY_HEIGHT_M = 0.3e-3


def loop_from_board(board, loop: HotLoop, *, grid: GridSpec = GridSpec(h_min=0.2e-3, h_max=1.0e-3),
                    max_filaments: int = 4000, plating: float = VIA_PLATING_M,
                    body_height: float | None = BODY_HEIGHT_M
                    ) -> tuple[PeecModel, SheetModelInfo, list[dict]]:
    """PEEC model of a hot loop on a board (see :class:`HotLoop`). The grid is coarsened by 1.3x steps until the
    model has at most ``max_filaments`` filaments (grid lines on the pads and vias; copper outlines followed by the cells). Returns (model, info, assumptions)."""
    from .sheet_dc import _board_layer_names, _copper_z
    win = loop.window or loop_window(board, loop)
    W = sbox(*win)
    nets = list(loop.nets)
    for ref, *pads in [loop.port] + list(loop.shorts):
        for n in pads:
            net = board.pad(ref, n).net
            if net and net not in nets:
                nets.append(net)
    zt = _copper_z(board)
    assumptions: list[dict] = [
        {"field": "via_plating_thickness", "value": plating, "unit": "m", "category": "solver",
         "reason": "barrel plating is not in the board files; 25 um assumed (PEEC via resistance)"},
        {"field": f"loop[{loop.name}].switches", "value": [f"{r}.{a}-{b}" for r, a, b in loop.shorts], "unit": "",
         "category": "solver", "reason": "closed switches modelled as perfectly conducting paths between their "
                                         "pads (posts + bridge, no package or die inductance beyond that path)"},
        {"field": f"loop[{loop.name}].port", "value": f"{loop.port[0]}.{loop.port[1]}/{loop.port[2]}", "unit": "",
         "category": "solver", "reason": "the port component is replaced by a lumped port between its "
                                         "equipotential pads, its current path modelled as posts + bridge"},
        {"field": "component_body_height", "value": body_height, "unit": "m", "category": "solver",
         "reason": "height of the component current path above the copper is not in the board files; "
                   "0.3 mm assumed (port component and closed switches; same in tier 1 and tier 2)"}]
    sheets: list[SheetLayer] = []
    for lay in board.copper_layer_names:
        z, t = zt.get(lay, (None, None))
        if not t:
            t = 35e-6
            assumptions.append({"field": f"copper_thickness[{lay}]", "value": t, "unit": "m", "category": "solver",
                                "reason": "no copper thickness in the stackup; 1 oz assumed"})
        if z is None:
            z = 0.0
        geo = board.net_geometry(lay)
        for net in nets:
            g = geo.get(net)
            if g is None or g.is_empty:
                continue
            g = g.intersection(W)
            if g.is_empty:
                continue
            sheets.append(SheetLayer(f"{lay}|{net}", -z, t, g, SIGMA_CU, lay, net))
    names = {s.name for s in sheets}
    vias: list[ViaSpec] = []
    for net in nets:
        for i, v in enumerate(board.vias_of_net(net)):
            if not W.contains(sbox(v.at[0] - 1e-9, v.at[1] - 1e-9, v.at[0] + 1e-9, v.at[1] + 1e-9)):
                continue
            ls = [f"{n}|{net}" for n in _board_layer_names(board, v.layers) if f"{n}|{net}" in names]
            if len(ls) >= 2:
                vias.append(ViaSpec(v.at[0], v.at[1], v.drill, ls, plating, name=f"via:{net}:{i}"))
        for p in board.pads_of_net(net):
            if p.kind == "thru_hole" and p.drill and p.drill[0] > 0 and W.contains(sbox(*p.at, *p.at).buffer(1e-9)):
                ls = [f"{n}|{net}" for n in _board_layer_names(board, p.layers) if f"{n}|{net}" in names]
                if len(ls) >= 2:
                    vias.append(ViaSpec(p.at[0], p.at[1], min(p.drill), ls, plating, name=f"{p.footprint}.{p.number}"))
    pads: list[PadSpec] = []
    for ref, *pnums in [loop.port] + list(loop.shorts):
        lay = _side_layer(board, ref)
        for n in pnums:
            p = board.pad(ref, n)
            sheet = f"{lay}|{p.net}"
            if sheet not in names:
                cand = [s for s in names if s.endswith(f"|{p.net}")]
                if not cand:
                    raise ValueError(f"hot loop {loop.name}: pad {ref}.{n} (net {p.net}) has no copper in the window")
                sheet = cand[0]
            pads.append(PadSpec(f"{ref}.{n}", sheet, _pad_poly(p).intersection(W)))
    m, info = loop_model(sheets, win, vias=vias, pads=pads,
                         port=(f"{loop.port[0]}.{loop.port[1]}", f"{loop.port[0]}.{loop.port[2]}"),
                         shorts=[(f"{r}.{a}", f"{r}.{b}") for r, a, b in loop.shorts], grid=grid,
                         copper_edge_keys=False, max_filaments=max_filaments, body_height=body_height,
                         description=f"hot loop {loop.name}")
    m.meta.update(loop=loop.name, nets=nets, sheets=[s.name for s in sheets],
                  entities=[{"kind": "net", "name": n} for n in nets]
                  + [{"kind": "pad", "ref": r, "number": a} for r, *ps in [loop.port] + list(loop.shorts) for a in ps])
    return m, info, assumptions


#: settings per analyse profile (filament budget of the finest level; coarse level = 0.45 x that budget)
#: filament budgets. Measured on the MPPT buck loop (fine references 6.12 nH DC / 2.80 nH at 1 MHz with 11k
#: filaments): 2.7k filaments were +5 % / +37 % off (the return current under the forward path is not resolved
#: with ~1 mm cells), 7k filaments +2 % / +3 %, 9.7k +2 % / +2 %.
LOOP_PROFILES = {"smoke": {"max_filaments": 7000, "levels": 2, "h_dc": 0.8e-3},
                 "full": {"max_filaments": 12000, "levels": 2, "h_dc": 0.4e-3}}
ACCURACY_NOTE = ("Tier-1 PCB loop-L accuracy: about 1-2 % at DC and about 3-5 % at 1 MHz until benchmark V5b is "
                 "run against COMSOL/Maxwell; on boards the cell grid follows the copper as a staircase, so the "
                 "Richardson error estimate below adds to that.")


def analyse_loop(board, loop: HotLoop, freqs: Sequence[float] = (0.0, 1e6), *, profile: str = "smoke",
                 map_height: float | None = 1e-3, map_n: int = 41, maps_dir=None,
                 max_filaments: int | None = None, map_frequency: float | None = None,
                 grids: Sequence[GridSpec] | None = None) -> dict:
    """Loop L(f), R(f), current distribution and |H| map of a board hot loop (tier-1 PEEC).

    Two grid levels (filament budgets 0.45 x and 1 x the profile's) give a Richardson/mesh-change estimate.
    Returns ``{"loop", "freqs_hz", "L_h", "R_ohm", "provenance", "assumptions", "map": {...} | None,
    "model": PeecModel, "result": PeecResult}`` with values of the finest level. The H map (1 A at the port,
    ``map_frequency`` (the closest listed frequency), default the first non-zero frequency, else DC) is written to ``maps_dir/<loop>_H.csv`` at ``map_height`` above the top
    copper surface.

    ``grids`` (coarse to fine) replaces the filament-budget levels with explicit cell grids, for loops whose
    narrow traces (gate drive, 0.25 mm) the default 0.2-1 mm grid does not resolve; a coarser level whose grid
    opens the loop is skipped (the finest level must close it).
    """
    import time as _time
    from pathlib import Path

    from .. import __version__
    from ..provenance import provenance, solver_versions
    from . import biot_savart as bs
    from . import peec as P
    from .convergence import richardson
    prof = LOOP_PROFILES.get(profile, LOOP_PROFILES["smoke"])
    nmax = max_filaments or prof["max_filaments"]
    t0 = _time.perf_counter()
    budgets = [int(nmax * 0.7), nmax] if prof["levels"] >= 2 else [nmax]
    sols, models, infos, assumptions = [], [], [], []
    levels = [(g, max_filaments or 16000) for g in grids] if grids else [(None, b) for b in budgets]
    for k, (g, b) in enumerate(levels):
        m, info, assumptions = loop_from_board(board, loop, max_filaments=b, **({"grid": g} if g else {}))
        try:
            sols.append(P.solve(m, freqs))
        except ValueError as e:
            if grids and "open" in str(e) and k < len(levels) - 1:
                continue
            raise
        models.append(m)
        infos.append(info)
    res, m, info = sols[-1], models[-1], infos[-1]
    # loop R_dc from the conforming sheet-DC FEM; R(f) of the grid scaled by R_dc(FEM) / R_dc(grid)
    R_grid = [float(v) for v in res.R]
    rdc = None
    try:
        rdc = dc_resistance_fem(board, loop, window=info.window, h=prof.get("h_dc", 0.5e-3))
    except Exception as e:  # noqa: BLE001 - the PEEC result stands without the calibration
        info.warnings.append(f"sheet-DC FEM R_dc not available: {type(e).__name__}: {e}")
    R_out, r_note = R_grid, "R(f) of the PEEC cell grid (loop is not a simple series chain of nets)"
    if rdc is not None and 0.0 in list(freqs):
        k0 = list(freqs).index(0.0)
        fac = rdc["R_dc"] / R_grid[k0]
        R_out = [v * fac for v in R_grid]
        rdc["grid_R_dc"] = R_grid[k0]
        rdc["factor"] = fac
        r_note = (f"R_dc from the sheet-DC FEM ({rdc['R_dc'] * 1e3:.4g} mOhm; the cell grid gives "
                  f"{R_grid[k0] * 1e3:.4g} mOhm), R(f) = R_grid(f) x {fac:.4f}")
        assumptions.append({"field": f"loop[{loop.name}].R_ac_scaling", "value": fac, "unit": "1",
                            "category": "solver",
                            "reason": "R(f) of the PEEC cell grid scaled by R_dc(sheet-DC FEM) / R_dc(grid): the "
                                      "staircase bias of the grid conduction is taken as frequency-independent"})
    rt = _time.perf_counter() - t0
    conv_by_f = []
    for k, f in enumerate(freqs):
        vals = [s.L[k] for s in sols]
        hs = [inf.grid.h_max for inf in infos]
        c = richardson(vals, hs, [s.info["n_meshes"] for s in sols])
        if len(vals) == 2:
            c["note"] = "two grid levels: error estimate = last change (no extrapolation)"
        conv_by_f.append(c)
    g = info.grid
    prov = provenance(
        1, "tier-1 sheet-grid filament PEEC (FastHenry-style: copper of the loop nets on every layer as cell grids, "
           "via barrels, pad-sized equipotential port, closed switches as shorts); L = Im(Z)/omega (DC: I^T Lp I)",
        solver="pcb-em-sim PEEC (filament partial inductances + dense mesh-current LU)",
        solver_version=f"pcb-em-sim {__version__}; " + solver_versions("numpy", "scipy", "shapely"),
        mesh=f"{m.n_filaments} filaments, {len(m.nodes)} nodes, grid {m.meta['grid']['nx']} x {m.meta['grid']['ny']} "
             f"cells, {g.h_min * 1e3:.3g} mm at the port/switch pads graded to {g.h_max * 1e3:.3g} mm, window "
             f"{(info.window[2] - info.window[0]) * 1e3:.1f} x {(info.window[3] - info.window[1]) * 1e3:.1f} mm",
        dofs=res.info["n_meshes"], frequency_hz=[float(f) for f in freqs],
        boundary_conditions="open space; copper outside the window ignored (report: < 0.1 % for >= 5 mm margin); "
                            "1 V lumped port between the port component's pads, 1 A normalised",
        convergence=conv_by_f[-1], convergence_per_frequency=conv_by_f, entities=m.meta.get("entities", []),
        window_m=list(info.window), runtime_s=rt, accuracy_note=ACCURACY_NOTE, warnings=info.warnings,
        sheets=m.meta.get("sheets"), vias=info.vias, R_method=r_note, R_dc_fem=rdc, R_ohm_grid=R_grid)
    out = {"loop": loop.name, "freqs_hz": [float(f) for f in freqs], "L_h": [float(v) for v in res.L],
           "R_ohm": R_out, "R_ohm_grid": R_grid, "R_dc_fem": rdc, "provenance": prov, "assumptions": assumptions,
           "map": None, "model": m, "result": res}
    if map_height is not None:
        zt = max(n[2] for n in m.nodes) + max(m.f_t) / 2
        z = zt + map_height
        x0, y0, x1, y1 = info.window
        pts = bs.grid((x0, x1), (y0, y1), z, (map_n, map_n))
        if map_frequency is not None:       # the listed frequency closest to the requested one
            fi = int(np.argmin([abs(f - map_frequency) for f in freqs]))
        else:
            fi = next((k for k, f in enumerate(freqs) if f > 0), 0)
        H = res.field(pts, fi)
        mag = np.linalg.norm(np.abs(H), axis=1) if np.iscomplexobj(H) else np.linalg.norm(H, axis=1)
        ipk = int(np.argmax(mag))
        mp = {"height_m": map_height, "z_m": z, "frequency_hz": float(freqs[fi]), "n": [map_n, map_n],
              "min": float(mag.min()), "max": float(mag.max()), "peak_location_m": pts[ipk].tolist(),
              "unit": "A/m", "per_ampere": True, "file": None}
        if maps_dir is not None:
            safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in loop.name)
            mp["file"] = str(bs.write_map_csv(Path(maps_dir) / f"{safe}_H.csv", pts, H))
        out["map"] = mp
    return out
