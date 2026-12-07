"""Figures of tier-1 2D cross-section results: potential, |E| and eddy-current |J| with the conductor geometry.

Used by the verification overview page and (later) the report and UI cross-section viewer. Perceptually uniform
colour maps (cividis for potential, viridis for magnitudes, log option), colour bars in SI units, conductors drawn
in grey, dielectric outlines in white, the peak location marked.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Sequence

import numpy as np

from ..solvers.fem2d import Conductor, CrossSection

MM = 1e3


def _mpl():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import colors, tri
    return plt, colors, tri


def _suptitle(fig, title: str) -> None:
    """Figure title wrapped to the figure width (about 12 characters per inch at 11 pt)."""
    import textwrap
    fig.suptitle(textwrap.fill(title, max(40, int(fig.get_figwidth() * 12.5))), fontsize=11)


def _conductor_patch(c: Conductor, **kw):
    from matplotlib.patches import Circle, FancyBboxPatch, Polygon, Rectangle
    if c.shape == "circle":
        return Circle((c.x * MM, c.y * MM), c.r * MM, **kw)
    if c.shape == "strip":
        return Polygon([[c.x * MM, c.y * MM], [(c.x + c.w) * MM, c.y * MM]], closed=False, fill=False,
                       lw=2.5, ec=kw.get("fc", "0.45"))
    if c.r > 0:
        r = min(c.r, 0.5 * min(c.w, c.t))
        return FancyBboxPatch(((c.x + r) * MM, (c.y + r) * MM), (c.w - 2 * r) * MM, (c.t - 2 * r) * MM,
                              boxstyle=f"round,pad={r * MM}", **kw)
    return Rectangle((c.x * MM, c.y * MM), c.w * MM, c.t * MM, **kw)


def _draw_geometry(ax, xs: CrossSection, window):
    from matplotlib.patches import Rectangle
    for reg in xs.regions:
        if reg.shape == "rect":
            x0, y0, x1, y1 = reg.params
            ax.add_patch(Rectangle((x0 * MM, y0 * MM), (x1 - x0) * MM, (y1 - y0) * MM, fill=False, ec="white",
                                   lw=0.8, ls="--", alpha=0.8))
    for c in xs.conductors:
        ax.add_patch(_conductor_patch(c, fc="0.55", ec="0.15", lw=0.6, zorder=5))
    ax.set_xlim(window[0] * MM, window[2] * MM)
    ax.set_ylim(window[1] * MM, window[3] * MM)
    ax.set_aspect("equal")
    ax.set_xlabel("x (mm)")
    ax.set_ylabel("y (mm)")


def _element_grad(basis, u):
    g = basis.interpolate(u).grad          # (2, nel, nqp)
    return g.mean(axis=2)


def _vertex_values(basis, u):
    return u[basis.nodal_dofs[0]]


def electrostatic_figure(xs: CrossSection, result: dict, path: str | Path, *, window: Sequence[float],
                         excitation: str | None = None, title: str = "", log_e: bool = True,
                         peak: Sequence[float] | None = None, field_window: Sequence[float] | None = None) -> Path:
    """Two panels: potential (with equipotential lines) and |E| (V/m) of one excitation of a
    :func:`~pcb_em_sim.solvers.fem2d.capacitance_matrix` or
    :func:`~pcb_em_sim.solvers.fem2d.peak_surface_field` result. ``field_window`` zooms the |E| panel."""
    plt, colors, tri = _mpl()
    f = result["fields"]
    basis, m = f["basis"], result["fm"].mesh
    pots = f["potential"]
    key = excitation or next(iter(pots))
    u = pots[key]
    if xs.symmetry is not None:       # mirror the half problem for display
        sgn = -1.0 if xs.symmetry == "odd" else 1.0
        px = np.concatenate([m.p[0], -m.p[0]])
        py = np.concatenate([m.p[1], m.p[1]])
        t2 = np.hstack([m.t, m.t + m.p.shape[1]])
        uv = np.concatenate([_vertex_values(basis, u), sgn * _vertex_values(basis, u)])
        ge = _element_grad(basis, u)
        emag = np.concatenate([np.hypot(*ge)] * 2)
        xs_draw = CrossSection(xs.outer, xs.conductors + [Conductor(c.name + "'", c.shape, -c.x - c.w if c.shape != "circle"
                                                                    else -c.x, c.y, c.w, c.t, c.r) for c in xs.conductors],
                               xs.regions + [type(r)(r.name + "'", r.shape, (-r.params[2], r.params[1], -r.params[0],
                                                                             r.params[3]), r.er)
                                             for r in xs.regions if r.shape == "rect"])
    else:
        px, py, t2 = m.p[0], m.p[1], m.t
        uv = _vertex_values(basis, u)
        emag = np.hypot(*_element_grad(basis, u))
        xs_draw = xs
    T = tri.Triangulation(px * MM, py * MM, t2.T)
    fig, axs = plt.subplots(1, 2, figsize=(12.5, 4.4), constrained_layout=True)
    a0, a1 = axs
    tp = a0.tripcolor(T, uv, shading="gouraud", cmap="cividis")
    a0.tricontour(T, uv, levels=12, colors="white", linewidths=0.5, alpha=0.7)
    _draw_geometry(a0, xs_draw, window)
    cb = fig.colorbar(tp, ax=a0, shrink=0.9)
    cb.set_label("potential (V)")
    a0.set_title("potential" + (f" ({key} excited)" if excitation or len(pots) > 1 else ""))
    fw = field_window or window
    cx, cy = px[t2].mean(axis=0), py[t2].mean(axis=0)      # colour range from the elements in the zoom window
    inwin = (cx >= fw[0]) & (cx <= fw[2]) & (cy >= fw[1]) & (cy <= fw[3]) & (emag > 0)
    pos = emag[inwin] if inwin.sum() > 10 else emag[emag > 0]
    norm = colors.LogNorm(vmin=max(pos.min(), pos.max() * 10**-1.5), vmax=pos.max()) if log_e and len(pos) else None
    ep = a1.tripcolor(T, facecolors=np.maximum(emag, pos.min() if len(pos) else 1.0), cmap="viridis", norm=norm)
    _draw_geometry(a1, xs_draw, fw)
    cb = fig.colorbar(ep, ax=a1, shrink=0.9)
    cb.set_label("|E| (V/m)" + (", log scale" if log_e else ""))
    a1.set_title("|E| (element average)")
    if peak is not None:
        for ax in (a1,):
            ax.plot(peak[0] * MM, peak[1] * MM, marker="o", ms=9, mfc="none", mec="#ff3b30", mew=2, zorder=10)
            ax.annotate("peak |E|", (peak[0] * MM, peak[1] * MM), xytext=(8, 8), textcoords="offset points",
                        color="#ff3b30", fontsize=9, zorder=10)
    if title:
        _suptitle(fig, title)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return path


def eddy_figure(xs: CrossSection, result: dict, path: str | Path, *, window: Sequence[float], title: str = "",
                windows_extra: Sequence[Sequence[float]] = ()) -> Path:
    """|J| (A/m^2, log) in the conductors of an :func:`~pcb_em_sim.solvers.fem2d.ac_resistance` result, one
    panel per window."""
    plt, colors, tri = _mpl()
    f = result["fields"]
    basis, fm = f["basis"], result["fm"]
    m = fm.mesh
    A = f["A"]
    w = f["omega"]
    Aq = basis.interpolate(A.real).value + 1j * basis.interpolate(A.imag).value    # (nel, nqp)
    J = np.zeros(m.t.shape[1])
    for c in xs.conductors:
        el = fm.subdomains.get(f"cond:{c.name}")
        if el is None:
            continue
        Jq = c.sigma * (f["E0"][c.name] - 1j * w * Aq[el])
        J[el] = np.abs(Jq).mean(axis=1)
    inside = J > 0
    T = tri.Triangulation(m.p[0] * MM, m.p[1] * MM, m.t.T, mask=~inside)
    wins = [window, *windows_extra]
    fig, axs = plt.subplots(1, len(wins), figsize=(6.2 * len(wins), 3.6), constrained_layout=True, squeeze=False)
    norm = colors.LogNorm(vmin=J[inside].max() * 1e-3, vmax=J[inside].max())
    for ax, win in zip(axs[0], wins):
        tp = ax.tripcolor(T, facecolors=np.maximum(J, J[inside].max() * 1e-3), cmap="viridis", norm=norm)
        for c in xs.conductors:
            ax.add_patch(_conductor_patch(c, fill=False, ec="0.2", lw=0.6, zorder=5))
        ax.set_xlim(win[0] * MM, win[2] * MM)
        ax.set_ylim(win[1] * MM, win[3] * MM)
        ax.set_aspect("equal" if (win[3] - win[1]) / (win[2] - win[0]) > 0.02 else "auto")
        ax.set_xlabel("x (mm)")
        ax.set_ylabel("y (mm)")
        ax.set_facecolor("0.93")
    cb = fig.colorbar(tp, ax=axs[0].tolist(), shrink=0.9)
    cb.set_label("|J| (A/m², peak phasor for 1 A, log scale)")
    if title:
        _suptitle(fig, title)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return path


def sheet_map_figure(res, path: str | Path, *, layers: Sequence[str] | None = None, n: int = 260, title: str = "",
                     outline=None, markers: Sequence[tuple[float, float, str]] = (), log: bool = True,
                     y_down: bool = False) -> Path:
    """|J| maps (A/m^2) per layer of a :class:`~pcb_em_sim.solvers.sheet_dc.SheetDCResult` on an n x n grid,
    copper outline drawn, optional markers (x, y, label)."""
    plt, colors, _ = _mpl()
    from ..solvers.sheet_dc import grid_points
    names = list(layers or [lm.layer.name for lm in res.meshes])
    geoms = {lm.layer.name: lm.layer.geometry for lm in res.meshes}
    bb = np.array([geoms[nm].bounds for nm in names])
    box = (bb[:, 0].min(), bb[:, 1].min(), bb[:, 2].max(), bb[:, 3].max())
    asp = (box[3] - box[1]) / (box[2] - box[0])
    nx, ny = n, max(20, int(round(n * asp)))
    pts = grid_points(box, (nx, ny))
    maps = {nm: res.sample(nm, pts)["J"].reshape(ny, nx) for nm in names}
    vmax = max(np.nanmax(v) for v in maps.values())
    vmin = vmax * 1e-4
    norm = colors.LogNorm(vmin=vmin, vmax=vmax) if log else colors.Normalize(0, vmax)
    cols = 2 if len(names) == 4 else min(len(names), 3)
    rows = math.ceil(len(names) / cols)
    pw = 6.0 if cols > 1 else 7.0
    fig, axs = plt.subplots(rows, cols, figsize=(pw * cols + 1.4, pw * rows * max(asp, 0.4) + 0.9), squeeze=False,
                            constrained_layout=True)
    ext = [box[0] * MM, box[2] * MM, box[1] * MM, box[3] * MM]
    for ax, nm in zip(axs.flat, names):
        img = ax.imshow(np.clip(maps[nm], vmin, None), origin="lower", extent=ext, cmap="viridis", norm=norm,
                        interpolation="nearest")
        ax.set_facecolor("0.9")
        for poly in getattr(geoms[nm], "geoms", [geoms[nm]]):
            x, y = poly.exterior.xy
            ax.plot(np.array(x) * MM, np.array(y) * MM, color="0.25", lw=0.4)
        if outline is not None:
            for poly in getattr(outline, "geoms", [outline]):
                x, y = poly.exterior.xy
                ax.plot(np.array(x) * MM, np.array(y) * MM, color="k", lw=1.0)
        for x, y, lab in markers:
            ax.plot(x * MM, y * MM, "o", ms=5, mfc="none", mec="#ff3b30", mew=1.4)
            if lab:
                ax.annotate(lab, (x * MM, y * MM), xytext=(4, 4), textcoords="offset points", fontsize=7,
                            color="#ff3b30")
        ax.set_title(nm, fontsize=10)
        ax.set_xlabel("x (mm)")
        ax.set_ylabel("y (mm)")
        if y_down:
            ax.invert_yaxis()
    for ax in list(axs.flat)[len(names):]:
        ax.axis("off")
    cb = fig.colorbar(img, ax=axs.ravel().tolist(), shrink=0.85)
    cb.set_label("|J| (A/m²)" + (", log scale" if log else ""))
    if title:
        _suptitle(fig, title)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return path
