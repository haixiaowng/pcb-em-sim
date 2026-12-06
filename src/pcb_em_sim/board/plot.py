"""Static board preview (matplotlib): one panel per copper layer with the outline, copper per net,
pads, vias, holes and footprint references, in the KiCad frame (mm, y down)."""
from __future__ import annotations

from pathlib import Path

import numpy as np
from shapely.geometry import MultiPolygon, Polygon

from .model import Board


def _patches(geom, **kw):
    from matplotlib.patches import PathPatch
    from matplotlib.path import Path as MPath

    polys = list(geom.geoms) if isinstance(geom, MultiPolygon) else ([geom] if isinstance(geom, Polygon) else
                                                                      [g for g in getattr(geom, "geoms", []) if isinstance(g, Polygon)])
    verts, codes = [], []
    for p in polys:
        for ring in [p.exterior, *p.interiors]:
            c = np.asarray(ring.coords) * 1e3
            if len(c) < 3:
                continue
            verts.append(c)
            codes.append(np.r_[MPath.MOVETO, np.full(len(c) - 2, MPath.LINETO), MPath.CLOSEPOLY])
    if not verts:
        return None
    return PathPatch(MPath(np.vstack(verts), np.concatenate(codes)), **kw)


def plot_board(board: Board, out: str | Path, layers: list[str] | None = None, dpi: int = 110,
               highlight_nets: list[str] | None = None) -> Path:
    """Write a PNG with one panel per copper layer. Nets are coloured by a stable hash (tab20)."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    names = layers or board.copper_layer_names
    x0, y0, x1, y1 = (v * 1e3 for v in board.bbox())
    w, h = max(x1 - x0, 1e-3), max(y1 - y0, 1e-3)
    ncol = min(len(names), 4 if h > 1.6 * w else (2 if len(names) > 1 else 1))  # tall boards: one row
    nrow = int(np.ceil(len(names) / ncol))
    panel = 6.0
    aspect = min(1.6, max(0.3, w / h))
    fig, axes = plt.subplots(nrow, ncol, figsize=(panel * ncol * aspect + 0.6 * ncol, panel * nrow + 0.6),
                             squeeze=False)
    cmap = plt.get_cmap("tab20")
    outline = board.outline_polygon()
    hl = set(highlight_nets or [])
    if board.has_nets:
        layer_nets = board.net_geometry
    else:  # no netlist: colour by synthetic (connectivity) nets
        from .islands import island_nets
        layer_nets = island_nets(board).layer_nets
    for ax, name in zip(axes.flat, names):
        ax.set_facecolor("#1d2125")
        if not outline.is_empty:
            p = _patches(outline, facecolor="#2b3a2f", edgecolor="#d8d8d8", lw=0.8, zorder=0)
            if p is not None:
                ax.add_patch(p)
        for net, g in sorted(layer_nets(name).items()):
            if g.is_empty:
                continue
            col = "#b87333" if not net else cmap((sum(map(ord, net)) * 7) % 20)
            alpha = 0.95 if (not hl or net in hl) else 0.25
            p = _patches(g, facecolor=col, edgecolor="none", alpha=alpha, zorder=1)
            if p is not None:
                ax.add_patch(p)
        if board.holes:
            hx = [hh.at[0] * 1e3 for hh in board.holes]
            hy = [hh.at[1] * 1e3 for hh in board.holes]
            hs = [(hh.diameter * 1e3) for hh in board.holes]
            ax.scatter(hx, hy, s=np.square(hs) * 4, c="#111111", zorder=3, linewidths=0)
        side = "top" if name == names[0] else ("bottom" if name == board.copper_layer_names[-1] else None)
        if side:
            for f in board.footprints:
                if f.side == side and f.ref:
                    ax.text(f.at[0] * 1e3, f.at[1] * 1e3, f.ref, fontsize=4, color="white", ha="center",
                            va="center", zorder=4, alpha=0.8)
        area = board.copper_area(name)
        ax.set_title(f"{name}: copper {area * 1e6:.0f} mm²", fontsize=9)
        ax.set_xlim(x0 - 1, x1 + 1)
        ax.set_ylim(y1 + 1, y0 - 1)  # y down
        ax.set_aspect("equal")
        ax.tick_params(labelsize=7)
        ax.set_xlabel("x (mm)", fontsize=8)
        ax.set_ylabel("y (mm)", fontsize=8)
    for ax in list(axes.flat)[len(names):]:
        ax.axis("off")
    if board.has_nets:
        nets_txt = f"{len(board.nets)} nets"
    else:
        from .islands import island_nets
        nets_txt = f"no netlist: {len(island_nets(board).members)} synthetic nets from copper connectivity"
    fig.suptitle(f"{board.name} ({board.source.format}) - {len(names)} copper layers, {nets_txt}", fontsize=10)
    fig.tight_layout()
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=dpi)
    plt.close(fig)
    return out
