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
    name: str
    z: float                         # centre height of the copper (m)
    thickness: float
    geometry: BaseGeometry           # copper of the loop's nets on this layer (board frame, m)
    sigma: float = SIGMA_CU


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


def loop_model(layers: Sequence[SheetLayer], window: tuple[float, float, float, float], *,
               vias: Sequence[ViaSpec] = (), pads: Sequence[PadSpec] = (),
               port: tuple[str, str] | None = None, port_column: bool = False,
               shorts: Sequence[tuple[str, str]] = (), grid: GridSpec = GridSpec(),
               extra_keys: tuple[Sequence[float], Sequence[float]] = ((), ()),
               description: str = "") -> tuple[PeecModel, SheetModelInfo]:
    """Build the PEEC model of copper sheets in a window (see the module docstring).

    ``port`` = (plus pad, minus pad); ``port_column`` adds the port's vertical current column (pads on
    different layers). ``shorts`` are closed switches between pads (e.g. a FET's drain and source).
    """
    x0, y0, x1, y1 = window
    win = sbox(x0, y0, x1, y1)
    geoms = {L.name: L.geometry.intersection(win) for L in layers}
    kx, ky = _edge_keys(list(geoms.values()) + [p.geometry for p in pads], grid.h_min)
    for v in vias:
        r = v.drill / 2
        kx += [v.x - r, v.x + r]
        ky += [v.y - r, v.y + r]
    kx += list(extra_keys[0])
    ky += list(extra_keys[1])
    xl = graded_lines(kx, x0, x1, grid.h_min, grid.h_max, grid.growth)
    yl = graded_lines(ky, y0, y1, grid.h_min, grid.h_max, grid.growth)
    cx, cy = (xl[:-1] + xl[1:]) / 2, (yl[:-1] + yl[1:]) / 2
    dx, dy = np.diff(xl), np.diff(yl)
    CX, CY = np.meshgrid(cx, cy, indexing="ij")
    m = PeecModel(description or "PCB loop (sheet-grid PEEC)")
    info = SheetModelInfo(window, xl, yl)
    node_idx: dict[str, np.ndarray] = {}
    zs = {L.name: L.z for L in layers}
    pad_masks: dict[str, tuple[str, np.ndarray]] = {}
    for p in pads:
        pad_masks[p.name] = (p.layer, shapely.contains_xy(p.geometry, CX, CY))
    for gi, L in enumerate(layers):
        mask = shapely.contains_xy(geoms[L.name], CX, CY) if not geoms[L.name].is_empty else np.zeros(CX.shape, bool)
        for pname, (lay, pm) in pad_masks.items():
            if lay == L.name:
                mask |= pm                                 # pads are copper of their layer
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
        # x links
        both = mask[:-1, :] & mask[1:, :]
        for i, j in zip(*np.nonzero(both)):
            sig = L.sigma * (PAD_SIGMA_FACTOR if padm[i, j] and padm[i + 1, j] else 1.0)
            m.add_bar(idx[i, j], idx[i + 1, j], dy[j], L.thickness, wdir=(0, 1.0, 0), sigma=sig, nt=grid.nt,
                      group=gi)
        both = mask[:, :-1] & mask[:, 1:]
        for i, j in zip(*np.nonzero(both)):
            sig = L.sigma * (PAD_SIGMA_FACTOR if padm[i, j] and padm[i, j + 1] else 1.0)
            m.add_bar(idx[i, j], idx[i, j + 1], dx[i], L.thickness, wdir=(1.0, 0, 0), sigma=sig, nt=grid.nt,
                      group=gi)
        info.links += int((mask[:-1, :] & mask[1:, :]).sum() + (mask[:, :-1] & mask[:, 1:]).sum())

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
    for a, b in shorts:
        m.add_contact(pad_node[a], pad_node[b], kind="short", name=f"{a}-{b}")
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
