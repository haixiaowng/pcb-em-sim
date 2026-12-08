"""Self-contained static HTML report of an ``analyse`` run (``RUN/report.html``).

One file, no external resources: inline CSS and a few lines of inline JS, field maps as data-URI PNGs
(matplotlib, Agg backend). Values in ``results.json`` are SI; :func:`fmt_value` formats them with SI prefixes
or the conventional engineering unit (A/mm², kV/mm, mm).

Public API: :func:`write_report` (used by the orchestrator) and :func:`render_from_run` (regenerate the report
of an existing run folder).
"""
from __future__ import annotations

import base64
import html
import io
import json
import math
import os
from pathlib import Path
from typing import Any, Iterable

__all__ = ["write_report", "render_from_run", "fmt_value", "fmt_num"]

e = html.escape

# ---------------------------------------------------------------------------------------------------------
# number / unit formatting
# ---------------------------------------------------------------------------------------------------------

_PREFIX = {-15: "f", -12: "p", -9: "n", -6: "µ", -3: "m", 0: "", 3: "k", 6: "M", 9: "G", 12: "T"}
_SI_UNITS = {"H": "H", "V": "V", "A": "A", "Hz": "Hz", "s": "s", "F": "F", "W": "W", "S": "S", "J": "J",
             "ohm": "Ω", "Ohm": "Ω", "Ω": "Ω", "ohm/m": "Ω/m", "Ω/m": "Ω/m", "H/m": "H/m", "F/m": "F/m",
             "V/V": "V/V"}
_PLAIN = {"", "1", "-", "none", "None"}


def fmt_num(v: float, sig: int = 3) -> str:
    """``v`` with ``sig`` significant digits, fixed-point (no exponent between 1e-3 and 10^sig)."""
    v = float(v)
    if v == 0:
        return "0"
    if not math.isfinite(v):
        return "∞" if v > 0 else ("-∞" if v < 0 else "nan")
    a = abs(v)
    if a >= 10 ** sig:
        return f"{v:.0f}"
    if a < 1e-3:
        return f"{v:.{sig - 1}e}"
    d = max(0, sig - 1 - math.floor(math.log10(a)))
    s = f"{v:.{d}f}"
    # rounding may push the value to the next decade (9.996 -> 10.00): drop one decimal
    if d > 0 and len(s.lstrip("-").replace(".", "").lstrip("0")) > sig:
        s = f"{v:.{d - 1}f}"
    return s


def _si(v: float, base: str, sig: int = 3) -> str:
    if v == 0:
        return f"0 {base}"
    exp = int(math.floor(math.log10(abs(v)) / 3) * 3)
    exp = max(-15, min(12, exp))
    m = v / 10 ** exp
    if abs(float(fmt_num(m, sig))) >= 1000 and exp < 12:
        exp += 3
        m = v / 10 ** exp
    return f"{fmt_num(m, sig)} {_PREFIX[exp]}{base}"


def fmt_value(value: Any, unit: str | None = "", sig: int = 3) -> str:
    """Format an SI ``value`` in ``unit`` for display.

    >>> fmt_value(1.2123e6, "V/m"), fmt_value(4.25e7, "A/m^2"), fmt_value(2.666e-9, "H"), fmt_value(89.6, "ohm")
    ('1.21 kV/mm', '42.5 A/mm²', '2.67 nH', '89.6 Ω')
    """
    if value is None:
        return "–"
    if isinstance(value, bool):
        return "yes" if value else "no"
    u = (unit or "").strip()
    if isinstance(value, (list, tuple)):
        return ", ".join(fmt_value(v, u, sig) for v in value) if value else "–"
    if isinstance(value, dict):
        return _compact(value)
    if isinstance(value, str):
        return value + (f" {u}" if u and u not in _PLAIN else "")
    try:
        v = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(v):
        return fmt_num(v)
    if u in ("A/m^2", "A/m2", "A/m²"):
        return f"{fmt_num(v * 1e-6, sig)} A/mm²"
    if u in ("V/m",):
        return f"{fmt_num(v * 1e-6, sig)} kV/mm"
    if u == "m":
        if v != 0 and abs(v) < 1e-4:
            return f"{fmt_num(v * 1e6, sig)} µm"
        return f"{fmt_num(v * 1e3, sig)} mm"
    if u in ("m^2", "m2", "m²"):
        return f"{fmt_num(v * 1e6, sig)} mm²"
    if u == "%":
        return f"{fmt_num(v, sig)} %"
    if u in _PLAIN:
        return fmt_num(v, sig)
    if u in _SI_UNITS:
        return _si(v, _SI_UNITS[u], sig)
    if u in ("K", "degC", "°C"):
        return f"{fmt_num(v, sig)} {'°C' if u != 'K' else 'K'}"
    return f"{fmt_num(v, sig)} {u}"


def _round(x: Any, sig: int = 4) -> Any:
    if isinstance(x, float):
        if x == 0 or not math.isfinite(x):
            return x
        return float(f"{x:.{sig}g}")
    if isinstance(x, dict):
        return {k: _round(v, sig) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_round(v, sig) for v in x]
    return x


def _compact(x: Any, limit: int = 4000) -> str:
    s = json.dumps(_round(x), ensure_ascii=False, separators=(", ", ": "), default=str)
    return s if len(s) <= limit else s[:limit] + " …"


def _mm(v: Any) -> str:
    return "–" if v is None else fmt_num(float(v) * 1e3, 4 if abs(float(v)) >= 0.01 else 3)


def _loc(loc: dict | None) -> str:
    if not loc or loc.get("x_m") is None:
        return "–"
    s = f"({float(loc['x_m']) * 1e3:.2f}, {float(loc['y_m']) * 1e3:.2f}) mm"
    if loc.get("layer"):
        s += f" · {loc['layer']}"
    return s


def _bbox_mm(bb: Iterable | None) -> str:
    if not bb:
        return "–"
    return ", ".join(f"{float(v) * 1e3:.2f}" for v in bb) + " mm"


def _nets(nets: Any, n: int = 4) -> str:
    """Escaped, truncated net list with the full list as a tooltip."""
    if not nets:
        return "–"
    if isinstance(nets, str):
        return e(nets)
    nets = [str(x) for x in nets]
    short = ", ".join(nets[:n]) + (f" … (+{len(nets) - n})" if len(nets) > n else "")
    return f'<span title="{e(", ".join(nets))}">{e(short)}</span>'


# ---------------------------------------------------------------------------------------------------------
# report context
# ---------------------------------------------------------------------------------------------------------

class _Ctx:
    def __init__(self, doc: dict):
        self.doc = doc
        self.results = {r.get("id"): r for r in doc.get("results") or [] if r.get("id") is not None}
        self.anchor = {rid: f"res-{i}" for i, rid in enumerate(self.results)}

    def link(self, rid: str | None) -> str:
        if rid is None or rid not in self.anchor:
            return ""
        return (f' <a class="pv" href="#{self.anchor[rid]}" title="provenance of {e(str(rid))}">&#9432;</a>')

    def vcell(self, value: Any, unit: str | None, rid: str | None = None, extra: str = "", sig: int = 3) -> str:
        return f'<td class="num">{e(fmt_value(value, unit, sig))}{extra}{self.link(rid)}</td>'


def _table(headers: list[str], rows: list[list[str]], *, num: Iterable[int] = (), cls: str = "",
           row_cls: list[str] | None = None) -> str:
    num = set(num)
    th = "".join(f'<th class="num">{h}</th>' if i in num else f"<th>{h}</th>" for i, h in enumerate(headers))
    body = []
    for k, r in enumerate(rows):
        rc = f' class="{row_cls[k]}"' if row_cls and row_cls[k] else ""
        body.append(f"<tr{rc}>" + "".join(r) + "</tr>")
    return (f'<div class="tw"><table class="{cls}"><thead><tr>{th}</tr></thead><tbody>' + "".join(body)
            + "</tbody></table></div>")


def _td(text: Any, cls: str = "") -> str:
    c = f' class="{cls}"' if cls else ""
    return f"<td{c}>{e('–' if text is None or text == '' else str(text))}</td>"


def _tdh(markup: str, cls: str = "") -> str:
    c = f' class="{cls}"' if cls else ""
    return f"<td{c}>{markup}</td>"


_PROV_MAIN = ("tier", "method", "solver", "solver_version", "mesh", "dofs", "frequency_hz", "boundary_conditions")


def _prov_html(prov: dict | None, *, rid: str | None = None) -> str:
    if not prov:
        return '<p class="muted">no provenance recorded</p>'
    rows = []
    if rid is not None:
        rows.append(f"<tr><th>result id</th><td><code>{e(str(rid))}</code></td></tr>")
    for k in _PROV_MAIN:
        if k in prov and prov[k] is not None:
            v = prov[k]
            if k == "frequency_hz":
                txt = "DC" if v == 0 else fmt_value(v, "Hz")
            elif k == "dofs":
                txt = f"{int(v):,}" if isinstance(v, (int, float)) else str(v)
            else:
                txt = v if isinstance(v, str) else _compact(v)
            rows.append(f"<tr><th>{e(k)}</th><td>{e(str(txt))}</td></tr>")
    conv = prov.get("convergence")
    if conv is not None:
        rows.append(f"<tr><th>convergence</th><td>{_conv_html(conv)}</td></tr>")
    ents = prov.get("entities")
    if ents:
        shown = ents[:12]
        more = f" … (+{len(ents) - 12} more)" if len(ents) > 12 else ""
        rows.append(f'<tr><th>entities</th><td><code class="cj">{e(_compact(shown))}{e(more)}</code></td></tr>')
    other = {k: v for k, v in prov.items() if k not in _PROV_MAIN and k not in ("convergence", "entities")
             and v is not None}
    if other:
        rows.append(f'<tr><th>other</th><td><code class="cj">{e(_compact(other, 3000))}</code></td></tr>')
    return '<table class="prov">' + "".join(rows) + "</table>"


def _conv_html(conv: Any) -> str:
    if not isinstance(conv, dict):
        return f'<code class="cj">{e(_compact(conv))}</code>'
    parts = []
    if conv.get("method"):
        parts.append(e(str(conv["method"])))
    lv = conv.get("levels")
    if isinstance(lv, list) and lv:
        steps = []
        for L in lv:
            if isinstance(L, dict):
                val = L.get("value")
                vs = fmt_num(val, 5) if isinstance(val, (int, float)) else str(val)
                steps.append(f"{vs}" + (f" ({L['dofs']} dofs)" if L.get("dofs") is not None else ""))
        if steps:
            parts.append("levels: " + e(" → ".join(steps)))
    for k in ("extrapolated", "error_estimate_pct", "observed_order", "last_change_pct"):
        if conv.get(k) is not None:
            v = conv[k]
            parts.append(f"{e(k)} = {e(fmt_num(v, 4) if isinstance(v, (int, float)) else str(v))}")
    rest = {k: v for k, v in conv.items() if k not in ("method", "levels", "extrapolated", "error_estimate_pct",
                                                        "observed_order", "last_change_pct") and v is not None}
    if rest:
        parts.append(f'<code class="cj">{e(_compact(rest, 1500))}</code>')
    return "<br>".join(parts) if parts else e(_compact(conv))


def _prov_details(ctx: _Ctx, rid: str | None, label: str = "Provenance") -> str:
    if rid is None:
        return ""
    r = ctx.results.get(rid)
    if r is None:
        return f'<p class="muted">{e(label)}: result <code>{e(str(rid))}</code> not in results</p>'
    return (f"<details><summary>{e(label)}: tier {e(str(r.get('tier', '–')))} · "
            f"<code>{e(str(rid))}</code></summary>{_prov_html(r.get('provenance'), rid=rid)}</details>")


# ---------------------------------------------------------------------------------------------------------
# board overlays
# ---------------------------------------------------------------------------------------------------------

class _Overlay:
    """Per-layer line sets (lists of Nx2 arrays in mm) for the map figures."""

    def __init__(self, run_path: Path, board, doc: dict):
        self.board = board
        self.run_path = Path(run_path)
        self._geo: dict | None = None
        self._geo_loaded = False
        self._layer: dict[str, dict] = {}
        self.outline = self._outline()
        self.extent = self._extent(doc)  # (x0, y0, x1, y1) mm or None

    # -- geometry.json fallback --
    def geo(self) -> dict | None:
        if not self._geo_loaded:
            self._geo_loaded = True
            try:
                self._geo = json.loads((self.run_path / "geometry.json").read_text())
            except Exception:
                self._geo = None
        return self._geo

    @staticmethod
    def _rings_of(g) -> list:
        import numpy as np
        out = []
        if g is None or g.is_empty:
            return out
        geoms = getattr(g, "geoms", [g])
        for p in geoms:
            if p.geom_type == "Polygon":
                out.append(np.asarray(p.exterior.coords) * 1e3)
                out.extend(np.asarray(r.coords) * 1e3 for r in p.interiors)
            elif p.geom_type in ("LineString", "LinearRing"):
                out.append(np.asarray(p.coords) * 1e3)
            elif hasattr(p, "geoms"):
                out.extend(_Overlay._rings_of(p))
        return out

    def _geo_polys(self, entry: dict) -> list:
        import numpy as np
        q = (self.geo() or {}).get("quantum_m", 1e-6)
        out = []
        if "polygons" in entry:
            for p in entry["polygons"]:
                out.append(np.asarray(p["exterior"], float) * 1e3)
                out.extend(np.asarray(h, float) * 1e3 for h in p.get("holes") or [])
        elif "xy" in entry:
            xy = np.asarray(entry["xy"], float) * q * 1e3
            rings = entry.get("rings") or [0, len(xy) // 2]
            for k in range(len(rings) - 1):
                r = xy[2 * rings[k]:2 * rings[k + 1]].reshape(-1, 2)
                if len(r) > 1:
                    out.append(np.vstack([r, r[:1]]))
        return out

    def _outline(self) -> list:
        if self.board is not None:
            try:
                return self._rings_of(self.board.outline_polygon())
            except Exception:
                pass
        g = self.geo()
        if g and isinstance(g.get("outline"), dict):
            try:
                out = []
                for p in g["outline"].get("polygons") or []:
                    out.extend(self._geo_polys({"polygons": [p]}))
                return out
            except Exception:
                return []
        return []

    def _extent(self, doc: dict):
        bb = None
        if self.board is not None:
            try:
                bb = tuple(self.board.bbox())
            except Exception:
                bb = None
        if not bb or bb[2] <= bb[0]:
            bb = (doc.get("board") or {}).get("bbox_m") or (self.geo() or {}).get("bbox_m")
        if not bb or float(bb[2]) <= float(bb[0]):
            return None
        return tuple(float(v) * 1e3 for v in bb)

    def layer(self, name: str) -> dict:
        if name in self._layer:
            return self._layer[name]
        copper, pads = [], []
        if self.board is not None:
            try:
                for _net, g in self.board.net_geometry(name).items():
                    copper.extend(self._rings_of(g.simplify(5e-5)))
            except Exception:
                copper = []
            try:
                import numpy as np
                from ..solvers.sheet_dc import _board_layer_names
                for fp in self.board.footprints:
                    for p in fp.pads:
                        if not p.outline or name not in _board_layer_names(self.board, p.layers):
                            continue
                        a = np.asarray(p.outline, float) * 1e3
                        pads.append(np.vstack([a, a[:1]]))
            except Exception:
                pads = []
        else:
            g = self.geo()
            if g:
                try:
                    import numpy as np
                    for L in g.get("layers") or []:
                        if L.get("name") == name or name in (L.get("aliases") or []):
                            for n in L.get("nets") or []:
                                copper.extend(self._geo_polys(n))
                    for p in g.get("pads") or []:
                        ls = p.get("layers") or []
                        if p.get("outline") and (name in ls or any("*" in s for s in ls)):
                            a = np.asarray(p["outline"], float) * 1e3
                            pads.append(np.vstack([a, a[:1]]))
                except Exception:
                    pass
        self._layer[name] = {"copper": copper, "pads": pads}
        return self._layer[name]


# ---------------------------------------------------------------------------------------------------------
# field-map figures
# ---------------------------------------------------------------------------------------------------------

_QTY = {  # quantity -> (label, SI unit scale to display, display unit, colour map)
    "J": ("|J|", 1e-6, "A/mm²", "viridis"),
    "V_drop": ("IR drop", 1e3, "mV", "cividis"),
    "H": ("|H|", 1.0, "A/m", "viridis"),
    "E": ("|E|", 1e-6, "kV/mm", "viridis"),
    "T": ("temperature rise", 1.0, "K", "viridis"),
}
_SEV_COL = {"high": "#b42318", "medium": "#b26a00", "low": "#5b6b7c", "info": "#8a9199"}


def _map_display(m: dict) -> tuple[str, float, str, str]:
    q = m.get("quantity")
    if q in _QTY:
        lab, s, u, cm = _QTY[q]
        if q == "J" and m.get("unit") not in (None, "A/m^2", "A/m2"):
            s, u = 1.0, m.get("unit")
        return lab, s, u, cm
    return str(q), 1.0, str(m.get("unit") or ""), "viridis"


def _render_map(m: dict, ov: _Overlay, markers: list[tuple[float, float, int, str]], *,
                window: bool) -> tuple[bytes, bytes | None]:
    """PNG bytes (linear, log10 or None) of one map with the board overlay and numbered finding markers."""
    import matplotlib
    matplotlib.use("Agg", force=False)
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.collections import LineCollection
    from matplotlib.colors import LogNorm, Normalize

    lab, scale, unit, cmap_name = _map_display(m)
    nx, ny = int(m["nx"]), int(m["ny"])
    vals = np.array([[np.nan if v is None else float(v) for v in row] for row in m["values"]], float)
    vals = vals.reshape(ny, nx) * scale
    x0, y0 = float(m["x0"]) * 1e3, float(m["y0"]) * 1e3
    dx, dy = float(m["dx"]) * 1e3, float(m["dy"]) * 1e3
    mext = (x0 - dx / 2, x0 + (nx - 0.5) * dx, y0 - dy / 2, y0 + (ny - 0.5) * dy)
    signed = bool(m.get("signed"))

    if window or ov.extent is None:
        lim = mext
    else:
        bx0, by0, bx1, by1 = ov.extent
        pad = 0.02 * max(bx1 - bx0, by1 - by0)
        lim = (min(bx0, mext[0]) - pad, max(bx1, mext[1]) + pad, min(by0, mext[2]) - pad, max(by1, mext[3]) + pad)
    w, h = lim[1] - lim[0], lim[3] - lim[2]
    ar = h / max(w, 1e-9)
    if ar > 1.25:  # tall board: keep the height, narrow the figure
        fig_h = 8.0
        fig_w = max(3.6, 7.0 / ar + 1.7)
    else:
        fig_w = 6.2
        fig_h = max(3.4, 4.6 * ar + 0.9)
    fig, ax = plt.subplots(figsize=(fig_w, fig_h), dpi=110)

    finite = vals[np.isfinite(vals)]
    vmax = float(finite.max()) if finite.size else 1.0
    vmin = float(finite.min()) if finite.size else 0.0
    cmap = plt.get_cmap("RdBu_r" if signed else cmap_name).with_extremes(bad=(1, 1, 1, 0))
    if signed:
        a = max(abs(vmin), abs(vmax)) or 1.0
        norm = Normalize(-a, a)
    else:
        norm = Normalize(min(0.0, vmin), vmax if vmax > min(0.0, vmin) else min(0.0, vmin) + 1.0)
    im = ax.imshow(vals, origin="upper", extent=(mext[0], mext[1], mext[3], mext[2]), cmap=cmap, norm=norm,
                   interpolation="nearest", zorder=1)

    lay = ov.layer(m.get("layer")) if m.get("layer") else {"copper": [], "pads": []}
    if lay["copper"]:
        ax.add_collection(LineCollection(lay["copper"], colors="#7d7d7d", linewidths=0.3, alpha=0.75, zorder=2))
    if lay["pads"]:
        ax.add_collection(LineCollection(lay["pads"], colors="#3a3a3a", linewidths=0.35, alpha=0.8, zorder=3))
    if ov.outline:
        ax.add_collection(LineCollection(ov.outline, colors="black", linewidths=1.0, zorder=4))
    for (x, y, rank, sev) in markers:
        if lim[0] <= x <= lim[1] and lim[2] <= y <= lim[3]:
            ax.text(x, y, str(rank), ha="center", va="center", fontsize=7.5, fontweight="bold", color="black",
                    zorder=10, bbox=dict(boxstyle="circle,pad=0.25", fc="white", ec=_SEV_COL.get(sev, "black"),
                                         lw=1.4, alpha=0.92))
    ax.set_xlim(lim[0], lim[1])
    ax.set_ylim(lim[3], lim[2])  # y down, as in KiCad
    ax.set_aspect("equal")
    ax.set_xlabel("x (mm)", fontsize=8)
    ax.set_ylabel("y (mm)", fontsize=8)
    ax.tick_params(labelsize=7)
    title = f"{m.get('layer', '')} · {lab}"
    if m.get("quantity") == "H" and m.get("height_m") is not None:
        title += f" at {float(m['height_m']) * 1e3:g} mm above"
    ax.set_title(title, fontsize=9)
    cb = fig.colorbar(im, ax=ax, fraction=0.046, pad=0.03, shrink=0.9)
    cb.set_label(f"{lab} ({unit})", fontsize=8)
    cb.ax.tick_params(labelsize=7)
    fig.tight_layout()

    def png() -> bytes:
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=110, bbox_inches="tight", pad_inches=0.05)
        return buf.getvalue()

    lin = png()
    logp = None
    pos = finite[finite > 0]
    if not signed and pos.size and vmax > 0:
        lo = max(float(pos.min()), vmax * 1e-4)
        if lo < vmax:
            im.set_data(np.where(np.isfinite(vals), np.maximum(vals, lo), np.nan))
            im.set_norm(LogNorm(lo, vmax))
            cb.update_normal(im)
            cb.set_label(f"{lab} ({unit}, log scale)", fontsize=8)
            logp = png()
    plt.close(fig)
    return lin, logp


def _render_xs(m: dict) -> bytes:
    """PNG of a cross-section |E| map (frame x across the gap, y up, mm): field, equipotentials, copper, laminate
    and plane outlines, the flux-recovered peak marked."""
    import matplotlib
    matplotlib.use("Agg", force=False)
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.patches import FancyBboxPatch

    lab, scale, unit, cmap_name = _map_display(m)
    nx, ny = int(m["nx"]), int(m["ny"])
    vals = np.array([[np.nan if v is None else float(v) for v in row] for row in m["values"]], float) * scale
    x0, y0, d = float(m["x0"]) * 1e3, float(m["y0"]) * 1e3, float(m["dx"]) * 1e3
    ext = (x0 - d / 2, x0 + (nx - 0.5) * d, y0 - d / 2, y0 + (ny - 0.5) * d)
    ar = (ext[3] - ext[2]) / max(ext[1] - ext[0], 1e-9)
    fig, ax = plt.subplots(figsize=(6.2, max(2.6, 5.0 * ar + 0.9)), dpi=110)
    cmap = plt.get_cmap(cmap_name).with_extremes(bad=(1, 1, 1, 0))
    fin = vals[np.isfinite(vals)]
    peak = m.get("E_peak_v_per_m")
    vmax = max(float(fin.max()) if fin.size else 1.0, 1e-30)
    im = ax.imshow(vals, origin="lower", extent=ext, cmap=cmap, vmin=0.0, vmax=vmax, interpolation="bilinear",
                   zorder=1)
    pot = m.get("potential_v")
    if pot:
        P = np.array([[np.nan if v is None else float(v) for v in row] for row in pot], float)
        X = x0 + d * np.arange(nx)
        Y = y0 + d * np.arange(ny)
        if np.isfinite(P).sum() > 10:
            cs = ax.contour(X, Y, np.ma.masked_invalid(P), levels=11, colors="white", linewidths=0.45, alpha=0.7,
                            zorder=2)
            cs.set_label("equipotentials")
    for rg in m.get("regions") or []:
        rx0, ry0, rx1, ry1 = [float(v) * 1e3 for v in rg["rect_m"]]
        if rg["name"] == "laminate":
            ax.axhline(ry1, color="#d0d0d0", lw=0.6, ls="--", zorder=3)
            ax.text(ext[0] + 0.02 * (ext[1] - ext[0]), max(ry0, ext[2]) + 0.05 * (ext[3] - ext[2]),
                    f"laminate εr {rg['er']:g}", color="white", fontsize=7, zorder=6)
    if m.get("plane_y_m") is not None:
        ax.axhline(float(m["plane_y_m"]) * 1e3, color="black", lw=2.0, zorder=4)
    for c in m.get("conductors") or []:
        cx, cy, cw, ct = (float(c[k]) * 1e3 for k in ("x_m", "y_m", "w_m", "t_m"))
        rr = min(float(c.get("r_m") or 0.0) * 1e3, ct / 2)
        ax.add_patch(FancyBboxPatch((cx + rr, cy + rr), max(cw - 2 * rr, 1e-6), max(ct - 2 * rr, 1e-6),
                                    boxstyle=f"round,pad={rr}", fc="#b87333", ec="#5a3a1a", lw=0.6, zorder=5))
        lx = min(max(cx + cw / 2, ext[0] + 0.08 * (ext[1] - ext[0])), ext[1] - 0.08 * (ext[1] - ext[0]))
        ax.text(lx, cy + ct + 0.03 * (ext[3] - ext[2]), f"{float(c['voltage_v']):+g} V", ha="center", fontsize=7,
                color="white", zorder=6, bbox=dict(boxstyle="round,pad=0.15", fc="#5a3a1a", ec="none", alpha=0.8))
    pk = m.get("peak_location_m")
    if pk:
        ax.plot(float(pk[0]) * 1e3, float(pk[1]) * 1e3, marker="o", ms=7, mfc="none", mec="red", mew=1.4,
                zorder=7)
        if peak:
            ax.annotate(f"peak {float(peak) * scale:.3g} {unit}", (float(pk[0]) * 1e3, float(pk[1]) * 1e3),
                        xytext=(8, 10), textcoords="offset points", fontsize=7, color="red", zorder=7)
    ax.set_xlim(ext[0], ext[1])
    ax.set_ylim(ext[2], ext[3])
    ax.set_aspect("equal")
    ax.set_xlabel("across the gap (mm)", fontsize=8)
    ax.set_ylabel("height above the copper bottom (mm)", fontsize=8)
    ax.tick_params(labelsize=7)
    nets = m.get("nets") or []
    ax.set_title(f"{m.get('layer', '')} · {lab} cross-section · {' | '.join(str(n) for n in nets)}", fontsize=8.5)
    cb = fig.colorbar(im, ax=ax, fraction=0.046, pad=0.03, shrink=0.9)
    cb.set_label(f"{lab} ({unit})", fontsize=8)
    cb.ax.tick_params(labelsize=7)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=110, bbox_inches="tight", pad_inches=0.05)
    plt.close(fig)
    return buf.getvalue()


def _xs_figure(ctx: "_Ctx", run_path: Path, fm: dict) -> str:
    try:
        data = json.loads((Path(run_path) / fm["file"]).read_text())
        m = dict(fm, **data)
        png = _render_xs(m)
    except Exception as ex:  # a broken map must not kill the report
        return (f'<figure class="map"><figcaption><b>{e(str(fm.get("id")))}</b>: could not be rendered '
                f'({e(type(ex).__name__)}: {e(str(ex))[:200]})</figcaption></figure>')
    lab, scale, unit, _ = _map_display(m)
    cap = [f"<b>{e(str(m.get('id')))}</b> · {e(lab)} ({e(unit)})"]
    if m.get("description"):
        cap.append(e(str(m["description"])))
    bl = m.get("board_location_m")
    extra = []
    if bl:
        extra.append(f"board location ({bl[0] * 1e3:.2f}, {bl[1] * 1e3:.2f}) mm")
    if (m.get("applies_to") or 1) > 1:
        extra.append(f"same geometry for {m['applies_to']} gaps")
    rid = m.get("result_id")
    if rid and rid in ctx.anchor:
        extra.append(f'result <a href="#{ctx.anchor[rid]}">{e(str(rid))}</a>')
    extra.append("white lines: equipotentials; red circle: flux-recovered peak")
    cap.append(" · ".join(extra))
    prov = fm.get("provenance") or {}
    if prov:
        cap.append(f'<details><summary>Provenance</summary>'
                   f'{_prov_html({k: v for k, v in prov.items() if k != "result_ids"})}</details>')
    return (f'<figure class="map" id="map-{e(str(m.get("id")))}">{_img(png, "lin", str(m.get("id")))}'
            f'<figcaption>{"<br>".join(cap)}</figcaption></figure>')


def _img(b: bytes, cls: str, alt: str) -> str:
    return (f'<img class="{cls}" alt="{e(alt)}" src="data:image/png;base64,'
            f'{base64.b64encode(b).decode("ascii")}">')


# ---------------------------------------------------------------------------------------------------------
# sections
# ---------------------------------------------------------------------------------------------------------

def _sev_badge(sev: str) -> str:
    s = str(sev or "info")
    return f'<span class="badge sev-{e(s)}">{e(s)}</span>'


def _header(doc: dict, manifest: dict) -> str:
    b = manifest.get("board") or {}
    st = manifest.get("settings") or doc.get("settings") or {}
    mach = manifest.get("machine") or {}
    mtxt = ", ".join(f"{k} {v}" for k, v in mach.items() if v is not None) if isinstance(mach, dict) else str(mach)
    status = str(manifest.get("status") or "–")
    wall = manifest.get("wall_time_s")
    items = [
        ("Board", b.get("name") or (doc.get("board") or {}).get("name")),
        ("Run id", manifest.get("run_id") or doc.get("run_id")),
        ("Date", manifest.get("created") or doc.get("created")),
        ("Profile", st.get("profile")),
        ("Analyses", ", ".join(st.get("analyses") or [])),
        ("Wall time", f"{float(wall):.1f} s" if isinstance(wall, (int, float)) else wall),
        ("Tool version", manifest.get("tool_version") or doc.get("tool_version")),
        ("Machine", mtxt),
        ("Board file", b.get("path") or (doc.get("board") or {}).get("path")),
        ("Thresholds", st.get("thresholds")),
        ("Stackup / overrides", f"{st.get('stackup') or 'none'} / {st.get('overrides') or 'none'}"),
    ]
    dl = "".join(f"<div><dt>{e(k)}</dt><dd>{e(str(v)) if v not in (None, '') else '–'}</dd></div>"
                 for k, v in items)
    dl += f'<div><dt>Status</dt><dd><span class="badge st-{e(status)}">{e(status)}</span></dd></div>'
    if manifest.get("error"):
        dl += f'<div class="wide"><dt>Error</dt><dd>{e(str(manifest["error"]))}</dd></div>'
    f = doc.get("findings") or []
    counts = {s: sum(1 for x in f if x.get("severity") == s) for s in ("high", "medium", "low", "info")}
    tiles = "".join(f'<div class="tile"><span class="badge sev-{s}">{s}</span><b>{n}</b></div>'
                    for s, n in counts.items())
    steps = manifest.get("steps") or []
    srows = [[_td(s.get("name")), _tdh(f'<span class="badge st-{e(str(s.get("status")))}">'
                                       f'{e(str(s.get("status")))}</span>'),
              _td(f"{float(s['elapsed_s']):.2f}" if isinstance(s.get("elapsed_s"), (int, float)) else None, "num"),
              _td(s.get("message"))] for s in steps]
    stab = _table(["Step", "Status", "Elapsed (s)", "Message"], srows, num=[2]) if srows else \
        '<p class="muted">no steps recorded</p>'
    return (f'<section id="summary"><h2>Run summary</h2><dl class="kv">{dl}</dl>'
            f'<h3>Findings by severity</h3><div class="tiles">{tiles}</div>'
            f"<h3>Steps</h3>{stab}</section>")


def _errbar(sv: dict) -> str:
    """Inline SVG error bar: the low...high ratio range against the threshold (1.0) on a 0-2.5 x scale."""
    lo, hi = sv.get("ratio_low"), sv.get("ratio_high")
    if not isinstance(lo, (int, float)) or not isinstance(hi, (int, float)):
        return ""
    W, top = 180.0, 2.5

    def X(r):
        return 4 + (W - 8) * min(max(r, 0.0), top) / top
    mid = (sv.get("value_low") and sv.get("assumed") and sv.get("low")) and \
        (lo * sv["assumed"] / sv["low"] if sv["low"] else None)
    pts = [f'<line x1="{X(0.8):.1f}" y1="2" x2="{X(0.8):.1f}" y2="14" stroke="#c9a227" stroke-dasharray="2,2"/>',
           f'<line x1="{X(1.0):.1f}" y1="1" x2="{X(1.0):.1f}" y2="15" stroke="#b42318" stroke-width="1.5"/>',
           f'<line x1="{X(2.0):.1f}" y1="2" x2="{X(2.0):.1f}" y2="14" stroke="#7a1010" stroke-dasharray="2,2"/>',
           f'<line x1="4" y1="8" x2="{W - 4:.0f}" y2="8" stroke="#d0d7de"/>',
           f'<rect x="{X(lo):.1f}" y="5" width="{max(X(hi) - X(lo), 1.5):.1f}" height="6" fill="#3b6ea8" '
           f'opacity=".75"/>']
    if isinstance(mid, (int, float)):
        pts.append(f'<circle cx="{X(mid):.1f}" cy="8" r="3" fill="#1f2328"/>')
    return (f' <svg class="ebar" width="{W:.0f}" height="16" viewBox="0 0 {W:.0f} 16" role="img" '
            f'aria-label="ratio to threshold {lo:.2f} to {hi:.2f}">' + "".join(pts) + "</svg>")


def _findings(ctx: _Ctx) -> str:
    f = sorted(ctx.doc.get("findings") or [], key=lambda x: (x.get("rank") is None, x.get("rank") or 0))
    if not f:
        return '<section id="findings"><h2>Findings</h2><p>No findings: every checked value is within its ' \
               'threshold.</p></section>'
    hdr = "<tr><th class=\"num\">#</th><th>Severity</th><th>Physics</th><th>Finding</th><th class=\"num\">Value" \
          "</th><th>Threshold</th><th>Location</th><th>Nets</th></tr>"
    body = []
    for x in f:
        th = x.get("threshold") or {}
        thtxt = f"{th.get('name', '–')} = {fmt_value(th.get('value'), th.get('unit'))}" if th else "–"
        if x.get("threshold_metric") is not None and th.get("unit"):
            thtxt += f" (here {fmt_value(x['threshold_metric'], th.get('unit'))})"
        rank = x.get("rank", "")
        body.append(
            f'<tr class="frow" id="finding-{e(str(rank))}"><td class="num">{e(str(rank))}</td>'
            f"<td>{_sev_badge(x.get('severity'))}</td><td>{e(str(x.get('physics', '')))}</td>"
            f"<td class=\"ftitle\">{e(str(x.get('title', '')))}</td>"
            f'<td class="num nowrap">{e(fmt_value(x.get("value"), x.get("unit")))}{ctx.link(x.get("result_id"))}</td>'
            f"<td>{e(thtxt)}</td><td class=\"nowrap\">{e(_loc(x.get('location')))}</td>"
            f"<td>{_nets(x.get('nets'))}</td></tr>")
        sug = x.get("suggestion") or {}
        parts = []
        if sug.get("text"):
            parts.append(f'<p class="sug"><b>Suggestion</b> ({e(str(sug.get("action", "")))}): '
                         f'{e(str(sug["text"]))}</p>')
        bef, aft = sug.get("before") or {}, sug.get("after")
        if aft:
            imp = sug.get("improvement_pct")
            cls = "better" if isinstance(imp, (int, float)) and imp > 0 else "worse"
            imptxt = (f'<span class="{cls}">improvement {fmt_num(imp, 3)} %</span>'
                      if isinstance(imp, (int, float)) else "")
            line = (f'<p class="ba"><b>Re-simulated:</b> {e(fmt_value(bef.get("value"), bef.get("unit")))}'
                    f'{ctx.link(bef.get("result_id"))} → {e(fmt_value(aft.get("value"), aft.get("unit")))}'
                    f'{ctx.link(aft.get("result_id"))} {imptxt}')
            also = sug.get("also") or {}
            if "ir_drop_before" in also and "ir_drop_after" in also:
                a0, a1 = also["ir_drop_before"], also["ir_drop_after"]
                line += (f'; IR drop {e(fmt_value(a0.get("value"), a0.get("unit")))}{ctx.link(a0.get("result_id"))}'
                         f' → {e(fmt_value(a1.get("value"), a1.get("unit")))}{ctx.link(a1.get("result_id"))}')
            parts.append(line + "</p>")
        elif sug and sug.get("action") not in ("none",):
            parts.append('<p class="muted">No re-simulated after value for this suggestion.</p>')
        for sv in x.get("sensitivity") or []:
            parts.append(
                f'<p class="sens"><b>Sensitivity</b> to the assumed {e(str(sv.get("input")))} '
                f'({e(fmt_value(sv.get("assumed"), sv.get("unit")))}; {e(str(sv.get("basis", "")))}): '
                f'{e(fmt_value(sv.get("low"), sv.get("unit")))} … {e(fmt_value(sv.get("high"), sv.get("unit")))} '
                f'gives <b>{e(fmt_value(sv.get("value_low"), x.get("unit")))} … '
                f'{e(fmt_value(sv.get("value_high"), x.get("unit")))}</b> '
                f'({fmt_num(100 * (sv.get("ratio_low") or 0), 3)} … {fmt_num(100 * (sv.get("ratio_high") or 0), 3)} % '
                f'of the threshold: {e(str(sv.get("severity_low")))} … {e(str(sv.get("severity_high")))})'
                f'{_errbar(sv)}</p>')
        if x.get("refine_region_mm") and x.get("physics") == "loops" and x.get("loop_kind") == "gate_drive":
            parts.append('<p class="muted">Tier 2 is not offered for this loop: its 0.25-0.3 mm gate traces are '
                         'below the tier-2 grid; the tier-1 value above uses a 0.25 mm cut-cell PEEC grid.</p>')
        elif x.get("refine_region_mm") and x.get("physics") == "loops":
            parts.append(f'<p class="muted">Tier-2 check: <code>--refine finding:{e(str(x.get("id")))}</code> or '
                         f'<code>--refine {e(str(x["refine_region_mm"]))}</code></p>')
        parts.append(_prov_details(ctx, x.get("result_id"), "Provenance"))
        if aft and aft.get("result_id"):
            parts.append(_prov_details(ctx, aft.get("result_id"), "Provenance of the after value"))
        body.append(f'<tr class="fdet"><td></td><td colspan="7">{"".join(parts)}</td></tr>')
    return (f'<section id="findings"><h2>Findings (ranked by impact)</h2>'
            f'<div class="tw"><table class="findings"><thead>{hdr}</thead><tbody>{"".join(body)}</tbody>'
            f"</table></div></section>")


def _maps(ctx: _Ctx, run_path: Path, ov: _Overlay, layers: list[str]) -> str:
    allm = ctx.doc.get("field_maps") or []
    fms = [m for m in allm if m.get("frame") != "cross_section"]
    xsm = [m for m in allm if m.get("frame") == "cross_section"]
    findings = ctx.doc.get("findings") or []
    out = ['<section id="maps"><h2>Field maps per layer</h2>',
           '<p class="muted">Board frame as in KiCad (x right, y down), mm. Black: board outline; grey: copper '
           'outlines of the layer; dark grey: pads; numbered circles: finding ranks (circle colour = severity). '
           'Blank = no copper or not computed.</p>',
           '<label class="toggle"><input type="checkbox" id="log-all"> log scale for all maps</label>']
    if layers:
        out.append('<p class="lnav">' + " · ".join(f'<a href="#layer-{i}">{e(L)}</a>'
                                                   for i, L in enumerate(layers)) + "</p>")
    known = set(layers)
    groups = [(L, [m for m in fms if m.get("layer") == L]) for L in layers]
    rest = [m for m in fms if m.get("layer") not in known]
    if rest:
        groups.append(("other layers", rest))
    for i, (L, ms) in enumerate(groups):
        out.append(f'<h3 id="layer-{i}">Layer {e(str(L))}</h3>')
        if not ms:
            out.append('<p class="muted">No field maps on this layer.</p>')
            continue
        out.append('<div class="maps">')
        for m in ms:
            out.append(_map_figure(ctx, run_path, ov, m, findings))
        out.append("</div>")
    if xsm:
        out.append('<h3 id="xs-maps">Clearance cross-sections (2D |E|)</h3><p class="muted">Each 2D clearance '
                   'solve: the two copper edges at ±V/2 across the gap (copper), the laminate below (dashed: its '
                   'top), a plane if one is near (black line). The colour is the element-mean |E|; the red circle '
                   'and its value are the flux-recovered edge peak used in the findings.</p><div class="maps">')
        for m in xsm:
            out.append(_xs_figure(ctx, run_path, m))
        out.append("</div>")
    out.append("</section>")
    return "".join(out)


def _map_figure(ctx: _Ctx, run_path: Path, ov: _Overlay, fm: dict, findings: list) -> str:
    try:
        data = json.loads((Path(run_path) / fm["file"]).read_text())
    except Exception as ex:
        return (f'<figure class="map"><figcaption><b>{e(str(fm.get("id")))}</b>: map file '
                f'{e(str(fm.get("file")))} could not be read ({e(type(ex).__name__)})</figcaption></figure>')
    m = dict(fm, **{k: v for k, v in data.items()})
    m.setdefault("layer", fm.get("layer"))
    lab, scale, unit, _cm = _map_display(m)
    window = m.get("quantity") == "H" or bool(m.get("loop"))
    markers = [(float(f["location"]["x_m"]) * 1e3, float(f["location"]["y_m"]) * 1e3, f.get("rank", 0),
                f.get("severity", "info")) for f in findings
               if (f.get("location") or {}).get("layer") == m.get("layer") and
               (f.get("location") or {}).get("x_m") is not None]
    try:
        lin, logp = _render_map(m, ov, markers, window=window)
    except Exception as ex:  # a broken map must not kill the report
        return (f'<figure class="map"><figcaption><b>{e(str(fm.get("id")))}</b>: could not be rendered '
                f'({e(type(ex).__name__)}: {e(str(ex))[:200]})</figcaption></figure>')
    mn, mx = m.get("min"), m.get("max")
    rng = (f"range {fmt_num(float(mn) * scale)} – {fmt_num(float(mx) * scale)} {unit}"
           if isinstance(mn, (int, float)) and isinstance(mx, (int, float)) else "")
    cap = [f"<b>{e(str(m.get('id')))}</b> · {e(lab)} ({e(unit)}) · {e(rng)}"]
    if m.get("description"):
        cap.append(e(str(m["description"])))
    if m.get("quantity") == "H" and m.get("height_m") is not None:
        cap.append(f"evaluated {e(fmt_value(m['height_m'], 'm'))} above the copper, "
                   f"window {e(fmt_num(m['nx'] * m['dx'] * 1e3))} × {e(fmt_num(m['ny'] * m['dy'] * 1e3))} mm")
    cap.append(f"grid {m['nx']} × {m['ny']}, step {e(fmt_value(m.get('dx'), 'm'))}"
               + (" · signed (diverging colour map)" if m.get("signed") else ""))
    prov = fm.get("provenance") or {}
    if prov:
        rids = prov.get("result_ids") or []
        links = " ".join(f'<a href="#{ctx.anchor[r]}">{e(str(r))}</a>' for r in rids if r in ctx.anchor)
        cap.append(f'<details><summary>Provenance</summary>{_prov_html({k: v for k, v in prov.items() if k != "result_ids"})}'
                   + (f"<p>results: {links}</p>" if links else "") + "</details>")
    imgs = _img(lin, "lin", f"{m.get('id')} linear")
    tog = ""
    cls = "map"
    if logp is not None:
        imgs += _img(logp, "logimg", f"{m.get('id')} log scale")
        tog = '<label class="toggle"><input type="checkbox" class="logt"> log scale</label>'
        cls += " haslog"
    return (f'<figure class="{cls}" id="map-{e(str(m.get("id")))}">{tog}{imgs}'
            f'<figcaption>{"<br>".join(cap)}</figcaption></figure>')


def _tables(ctx: _Ctx) -> str:
    t = ctx.doc.get("tables") or {}
    out = ['<section id="tables"><h2>Result tables</h2>',
           '<p class="muted">&#9432; links to the provenance of each value (section "All results with '
           'provenance").</p>']

    imp = t.get("impedance") or []
    out.append('<h3 id="t-impedance">Impedance per net class</h3>')
    if imp:
        rows = []
        for r in imp:
            crit = r.get("critical_nets") or []
            rows.append([
                _td(r.get("class")), _td(r.get("layer")), _td(r.get("kind")),
                _td(_mm(r.get("width_m")), "num"), _td(_mm(r.get("h_m")), "num"),
                _td(fmt_value(r.get("er"), "1"), "num"),
                ctx.vcell(r.get("Z0_tier0"), "ohm", r.get("result_id_tier0")),
                ctx.vcell(r.get("Z0"), "ohm", r.get("result_id")),
                ctx.vcell(r.get("eeff"), "1", r.get("result_id_eeff")),
                _tdh(f"{len(crit)}: {_nets(crit, 3)}" if crit else "–"),
                _td(fmt_value(r.get("t_rise_s"), "s"), "num"),
                _td(_mm(r.get("length_m")), "num"),
                _td(fmt_num(r["plane_coverage"] * 100) if isinstance(r.get("plane_coverage"), (int, float))
                    else None, "num")])
        out.append(_table(["Class", "Layer", "Kind", "Width (mm)", "h (mm)", "εr", "Z0 tier 0", "Z0 tier 1",
                           "εeff", "Critical nets", "t_rise", "Length (mm)", "Plane coverage (%)"], rows,
                          num=[3, 4, 5, 6, 7, 8, 10, 11, 12]))
    else:
        out.append('<p class="muted">Not run or no trace classes.</p>')
    dp = t.get("differential_pairs") or []
    if dp:
        out.append('<h3 id="t-pairs">Differential pairs (recognised interfaces)</h3>')
        rows = [[_td(r.get("pair")), _td(r.get("interface")), _td(r.get("layer")),
                 _td(fmt_num(r.get("width_mm"), 3), "num"), _td(fmt_num(r.get("spacing_mm"), 3), "num"),
                 _td(fmt_num(r.get("h_mm"), 3), "num"), _td(fmt_value(r.get("target_ohm"), "ohm"), "num"),
                 ctx.vcell(r.get("Zdiff_tier0_ohm"), "ohm", r.get("result_id_tier0")),
                 ctx.vcell(r.get("Zdiff_tier1_ohm"), "ohm", r.get("result_id")),
                 _td(fmt_num(r.get("coupled_length_mm"), 3), "num"),
                 _td(fmt_num(r.get("critical_length_mm"), 3), "num")] for r in dp]
        out.append(_table(["Pair", "Interface", "Layer", "Width (mm)", "Gap (mm)", "h (mm)", "Target",
                           "Zdiff tier 0", "Zdiff tier 1", "Coupled (mm)", "Critical (mm)"], rows,
                          num=[3, 4, 5, 6, 7, 8, 9, 10]))

    ir = t.get("ir_drop") or []
    out.append('<h3 id="t-ir">IR drop per load path</h3>')
    if ir:
        rows = [[_td(r.get("net")), _td(r.get("source")), _td(r.get("sink")),
                 _td(fmt_value(r.get("current_a"), "A"), "num"),
                 ctx.vcell(r.get("ir_drop_v"), "V", r.get("result_id")),
                 _td(fmt_value(r.get("ir_drop_pct"), "%"), "num"),
                 ctx.vcell(r.get("J_max_a_per_m2"), "A/m^2", r.get("J_result_id")),
                 _td(r.get("J_max_layer")), _td(r.get("reason"), "small")] for r in ir]
        heads = ["Net", "Source", "Sink", "Current", "Drop", "% of rail", "J max", "J max layer", "Path"]
        if any(r.get("ir_drop_hot_v") is not None for r in ir):
            for row_, r in zip(rows, ir):
                row_.insert(5, ctx.vcell(r.get("ir_drop_hot_v"), "V", r.get("result_id_hot"),
                                         e(f" (R x {r['R_ratio_hot']:.3f})") if r.get("R_ratio_hot") else ""))
            heads.insert(5, "Drop at operating T")
        out.append(_table(heads, rows, num=[3, 4, 5, 6, 7] if len(heads) > 9 else [3, 4, 5, 6]))
    else:
        out.append('<p class="muted">Not run or no IR-drop paths.</p>')

    lp = t.get("loop_inductance") or []
    out.append('<h3 id="t-loops">Hot-loop inductance</h3>')
    if lp:
        rows = []
        for r in lp:
            hh = r.get("H_height_m")
            ov = r.get("V_overshoot_v")
            pct = (f" ({fmt_num(100 * ov / r['rail_v'])} %)" if isinstance(ov, (int, float)) and
                   r.get("rail_v") else "")
            rows.append([_td(r.get("loop")), _td(r.get("description"), "small"),
                         ctx.vcell(r.get("L_dc_h"), "H", r.get("result_id_dc")),
                         ctx.vcell(r.get("L_1MHz_h"), "H", r.get("result_id")),
                         ctx.vcell(r.get("R_dc_ohm"), "ohm", r.get("result_id_R")),
                         ctx.vcell(r.get("H_peak_a_per_m"), "A/m", r.get("result_id_H"),
                                   e(f" @ {fmt_value(hh, 'm')}") if hh is not None else ""),
                         ctx.vcell(ov, "V", r.get("result_id_overshoot"), e(pct)),
                         _td(fmt_value(r.get("current_a"), "A"), "num"),
                         _td(fmt_value(r.get("t_rise_s"), "s"), "num"),
                         _td(fmt_value(r.get("error_estimate_pct"), "%"), "num"),
                         (ctx.vcell(r.get("L_1MHz_after_h"), "H", r.get("result_id_after"),
                                    e(f" ({r.get('after_change')})")) if r.get("L_1MHz_after_h") is not None
                          else _td(r.get("reason") if r.get("status") == "not analysed" else "–", "small"))])
        out.append(_table(["Loop", "Description", "L DC", "L 1 MHz", "R DC", "|H| peak", "Overshoot",
                           "Current", "t_rise", "Error est.", "L 1 MHz after change / note"], rows,
                          num=[2, 3, 4, 5, 6, 7, 8, 9]))
    else:
        out.append('<p class="muted">Not run or no hot loops recognised.</p>')

    cl = t.get("clearance") or []
    out.append('<h3 id="t-clearance">Peak field per clearance gap</h3>')
    if cl:
        rows, rc = [], []
        for r in cl:
            v = fmt_value(r.get("voltage_v"), "V") + (" (assumed)" if r.get("neighbour_voltage_assumed") else "")
            flag = r.get("flag")
            ep = (ctx.vcell(r.get("E_peak"), "V/m", r.get("result_id")) if r.get("E_peak") is not None
                  else '<td class="num muted">tier 0 only</td>')
            rows.append([_tdh(_nets(r.get("nets"))), _td(r.get("layer")), _td(_mm(r.get("gap_m")), "num"),
                         _td(v, "num"), ctx.vcell(r.get("v_over_gap"), "V/m", r.get("screen_result_id")),
                         _td(fmt_value(r.get("E_bound"), "V/m"), "num"),
                         _tdh('<span class="badge sev-medium">flagged</span>' if flag else "no"), ep])
            rc.append("hl" if flag else "")
        out.append(_table(["Nets", "Layer", "Gap (mm)", "V", "V/gap", "Tier-0 bound", "Tier-0 flag",
                           "E peak tier 1"], rows, num=[2, 3, 4, 5, 7], row_cls=rc))
    else:
        out.append('<p class="muted">Not run or no high-voltage gaps.</p>')

    ac = t.get("ac_resistance") or []
    out.append('<h3 id="t-acr">AC resistance</h3>')
    if ac:
        rows = [[_td(r.get("class")), _td(r.get("layer")), _td(_mm(r.get("width_m")), "num"),
                 _td(fmt_num(r["frequency_hz"] / 1e3) if isinstance(r.get("frequency_hz"), (int, float)) else None,
                     "num"), _td(r.get("harmonic"), "num"),
                 ctx.vcell(r.get("Rac_Rdc"), "1", r.get("result_id"), sig=4),
                 _td(fmt_value(r.get("R_ac_ohm_per_m"), "ohm/m"), "num"),
                 _td(fmt_value(r.get("return_plane"))), _tdh(_nets(r.get("nets"), 3))] for r in ac]
        out.append(_table(["Class", "Layer", "Width (mm)", "f (kHz)", "Harmonic", "Rac/Rdc", "R ac",
                           "Return plane", "Nets"], rows, num=[2, 3, 4, 5, 6]))
    else:
        out.append('<p class="muted">Not run or no power trace classes.</p>')

    for name, rows_in in t.items():  # any other table (crosstalk, ...): generic rendering
        if name in ("impedance", "ir_drop", "loop_inductance", "clearance", "ac_resistance",
                    "differential_pairs", "thermal", "pdn_impedance") or not rows_in:
            continue
        keys: list[str] = []
        for r in rows_in:
            for k in r:
                if k not in keys and not k.startswith("result_id"):
                    keys.append(k)
        rows = []
        for r in rows_in:
            cells = []
            for k in keys:
                v = r.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    cells.append(f'<td class="num">{e(fmt_num(v))}</td>')
                else:
                    cells.append(_td(fmt_value(v) if v is not None else None))
            rid = r.get("result_id")
            cells.append(_tdh(ctx.link(rid) if rid else ""))
            rows.append(cells)
        out.append(f'<h3 id="t-{e(name)}">{e(name.replace("_", " ").capitalize())}</h3>')
        out.append(_table([e(k) for k in keys] + [""], rows))
    out.append("</section>")
    return "".join(out)


def _thermal(ctx: _Ctx) -> str:
    rows_in = (ctx.doc.get("tables") or {}).get("thermal") or []
    if not rows_in:
        return ""
    amb = next((a.get("value") for a in ctx.doc.get("assumptions") or [] if a.get("field") == "thermal_ambient_c"), None)
    out = ['<section id="thermal"><h2>Thermal: Joule heating (temperature rise)</h2>',
           '<p class="muted">Copper Joule heat of the DC solutions (sheet FEM J²ρ per element plus barrel I²R) '
           'spread by the 2.5D board model: per copper layer in-plane copper + laminate conduction, FR-4 '
           'through-plane and via-barrel conductances, convection and radiation on both faces, copper resistivity '
           'coupled to the temperature. Maps: section "Field maps per layer" (quantity temperature rise, K).'
           + (f' Ambient {e(fmt_num(amb))} °C.' if amb is not None else "") + '</p>']
    rows = [[_td(r.get("layer")), ctx.vcell(r.get("T_rise_max_k"), "K", r.get("result_id")),
             _td(fmt_num(r.get("T_max_c")), "num"), _td(r.get("net")),
             _td(f"({_mm(r['location_m'][0])}, {_mm(r['location_m'][1])})" if r.get("location_m") else None),
             _td(fmt_value(r.get("P_joule_w"), "W"), "num"), _td(fmt_value(r.get("P_fixed_w") or None, "W"), "num"),
             _td(fmt_num(100 * r["copper_fill_mean"]) if r.get("copper_fill_mean") is not None else None, "num"),
             _td(fmt_value(r.get("copper_t_m"), "m"), "num")] for r in rows_in]
    out.append(_table(["Layer", "Max rise", "Max T (°C)", "Net at hot spot", "Hot spot (mm)", "Joule heat",
                       "Part losses", "Copper fill (%)", "Copper t"], rows, num=[1, 2, 5, 6, 7, 8]))
    out.append("</section>")
    return "".join(out)


def _pdn(ctx: _Ctx) -> str:
    rows_in = (ctx.doc.get("tables") or {}).get("pdn_impedance")
    if rows_in is None:
        return ""
    from .pdn_plot import pdn_svg
    out = ['<section id="pdn"><h2>PDN impedance |Z(f)|</h2>',
           '<p class="muted">Plane-pair cavity FEM per power rail with a plane over an adjacent ground plane: '
           'decoupling capacitors (value from the footprint, ESR/ESL by package + via-pair mounting inductance), '
           'the regulator as R-L, port at the load pin\'s plane via. Target impedance = V × ripple / transient '
           'current, checked up to the band limit. Cavity modes: FEM eigenmodes of the real plane shape and the '
           'analytic rectangular approximation of its bounding box.</p>']
    if not rows_in:
        out.append('<p class="muted">No power rail forms a plane pair with an adjacent ground plane.</p></section>')
        return "".join(out)
    for r in rows_in:
        net = str(r.get("net"))
        port = r.get("port") or {}
        out.append(f'<h3 id="pdn-{e(slug_html(net))}">{e(net)}: plane on {e(str(r.get("plane_layer")))} over '
                   f'{e(", ".join(r.get("reference_layers") or []))}</h3>')
        dl = [("port", f"{port.get('ref')}.{port.get('pad')} via at ({_mm(port.get('x'))}, {_mm(port.get('y'))}) mm"
                       f" ({port.get('choice', '')})"),
              ("plane", f"{fmt_num((r.get('area_m2') or 0) * 1e6)} mm², C {fmt_value(r.get('C_plane_f'), 'F')}; "
                        + "; ".join(f"{x['layer']}: d {_mm(x['d_m'])} mm, εr {fmt_num(x['er'])}, tan δ "
                                    f"{fmt_num(x['tan_d'])}" for x in r.get("dielectric") or [])),
              ("target", f"{fmt_value(r.get('target_ohm'), 'ohm')} = {r.get('target_basis', '')}"),
              ("band limit", f"{fmt_value(r.get('band_max_hz'), 'Hz')}: {r.get('band_basis', '')}"),
              ("max |Z| in band", f"{fmt_value(r.get('z_max_ohm'), 'ohm')} at {fmt_value(r.get('f_at_max_hz'), 'Hz')}"
                                  + (f" → after: {fmt_value(r['after_change']['z_max_ohm'], 'ohm')} "
                                     f"({r['after_change']['text']})" if r.get("after_change") else "")),
              ("cavity modes (FEM)", ", ".join(fmt_value(v, "Hz") for v in (r.get("cavity_modes_fem_hz") or [])[:6])
                                     or "–"),
              ("rectangular approx.", ", ".join(f"f{m['m']}{m['n']} {fmt_value(m['f_hz'], 'Hz')}"
                                                for m in (r.get("cavity_modes_rect") or [])[:4]))]
        out.append('<dl class="kv">' + "".join(f'<div class="wide"><dt>{e(k)}</dt><dd>{e(str(v))}'
                                               + (ctx.link(r.get("result_id")) if k == "max |Z| in band" else "")
                                               + '</dd></div>' for k, v in dl) + "</dl>")
        out.append(f'<figure class="pdn">{pdn_svg(r)}<figcaption>|Z(f)| of {e(net)} at {e(str(port.get("ref")))}.'
                   f'{e(str(port.get("pad")))}, {len(r.get("frequency_hz") or [])} log-spaced points '
                   f'{fmt_value((r.get("frequency_hz") or [0])[0], "Hz")} – '
                   f'{fmt_value((r.get("frequency_hz") or [0])[-1], "Hz")}</figcaption></figure>')
        caps = r.get("decaps") or []
        if caps:
            rows = [[_td(c["ref"]), _td(c["value"]), _td(c["package"]), _td(fmt_value(c["esr_ohm"], "ohm"), "num"),
                     _td(fmt_value(c["esl_body_h"], "H"), "num"), _td(fmt_value(c["L_mount_h"], "H"), "num"),
                     _td(fmt_value(c["srf_hz"], "Hz"), "num"),
                     _td(f"{fmt_num(math.dist(c['pad_xy'], (port.get('x'), port.get('y'))) * 1e3)}", "num"),
                     _td(c["source"], "small")] for c in caps]
            out.append(_table(["Capacitor", "Value", "Package", "ESR", "ESL body", "Mounting L", "Series res.",
                               "To port (mm)", "Model"], rows, num=[3, 4, 5, 6, 7],
                              row_cls=["unc" if "default" in c["source"] else "" for c in caps]))
        if r.get("decaps_not_modelled"):
            out.append('<p class="small">Not modelled: ' + e("; ".join(f"{c['ref']} ({c['value']}): {c['reason']}"
                                                                     for c in r["decaps_not_modelled"])) + "</p>")
        v = r.get("vrm")
        out.append('<p class="small">' + (e(f"VRM {v['stage']} at {v['at']}: R {fmt_value(v['R_ohm'], 'ohm')}, "
                                            f"L {fmt_value(v['L_h'], 'H')} ({v['basis']})") if v else
                                          "No regulator on the board drives this rail (source not modelled).")
                   + "</p>")
        out.append(_prov_details(ctx, r.get("result_id")))
    out.append("</section>")
    return "".join(out)


def slug_html(s: str) -> str:
    import re as _re
    return _re.sub(r"[^A-Za-z0-9_-]+", "_", s)


def _refinements(ctx: _Ctx) -> str:
    refs = ctx.doc.get("refinements") or []
    nr = ctx.doc.get("refinements_not_run") or []
    out = ['<section id="refinements"><h2>Tier-2 refinements</h2>']
    if not refs:
        out.append("<p>No tier-2 refinement was requested (or none could run). Run one with "
                   "<code>pcb-em-sim analyse BOARD --refine x0,y0,x1,y1</code> (region in mm, board frame) or "
                   "<code>--refine finding:&lt;id&gt;</code> (the region of a loop finding); tier 2 needs DOLFINx "
                   "(conda environment).</p>")
    else:
        rows = []
        for r in refs:
            t1, t2 = r.get("tier1") or {}, r.get("tier2") or {}
            prov = (f"<details><summary>tier 1</summary>{_prov_html(t1.get('provenance'), rid=t1.get('result_id'))}"
                    f"</details><details><summary>tier 2</summary>"
                    f"{_prov_html(t2.get('provenance'), rid=t2.get('result_id'))}</details>")
            dp = r.get("difference_pct")
            rows.append([_td(r.get("loop")), _td(r.get("quantity", "loop_L")),
                         ctx.vcell(t1.get("value"), t1.get("unit"), t1.get("result_id")),
                         ctx.vcell(t2.get("value"), t2.get("unit"), t2.get("result_id")),
                         _td(f"{dp:+.2f} %" if isinstance(dp, (int, float)) else None, "num"),
                         _td(_bbox_mm((r.get("region") or {}).get("bbox_m")), "nowrap"),
                         _td(r.get("spec")), _tdh(prov)])
            for a in r.get("also") or []:
                a1, a2 = a.get("tier1") or {}, a.get("tier2") or {}
                adp = a.get("difference_pct")
                rows.append([_td(f"↳ {r.get('loop', '')}"), _td(a.get("quantity")),
                             ctx.vcell(a1.get("value"), a1.get("unit"), a1.get("result_id")),
                             ctx.vcell(a2.get("value"), a2.get("unit"), a2.get("result_id")),
                             _td(f"{adp:+.2f} %" if isinstance(adp, (int, float)) else None, "num"),
                             _td(""), _td(""),
                             _tdh(_prov_details(ctx, a2.get("result_id"), "tier 2") if a2.get("result_id") else "")])
        out.append(_table(["Loop", "Quantity", "Tier-1 value", "Tier-2 value", "Difference", "Region",
                           "Spec", "Provenance"], rows, num=[2, 3, 4]))
        out.append('<p class="muted">Difference = 100 (tier 2 − tier 1) / tier 1.</p>')
    if nr:
        out.append("<h3>Refinements not run</h3>")
        out.append(_table(["Spec", "Status", "Message"],
                          [[_td(r.get("spec")), _td(r.get("status")), _td(r.get("message"))] for r in nr]))
    out.append("</section>")
    return "".join(out)


def _recognition(ctx: _Ctx) -> str:
    rec = ctx.doc.get("recognition") or {}
    out = ['<section id="recognition"><h2>Switching stages and power nets</h2>']
    st = rec.get("stages") or []
    if st:
        def ws(v, u, src):
            return _tdh(f'{e(fmt_value(v, u))}<div class="src">{e(str(src or ""))}</div>', "num")
        rows = [[_td(s.get("id")), _td(s.get("kind")), _td(s.get("controller")), _td(s.get("part")),
                 _td(s.get("rail_net")), _td(s.get("sw_net")), _td(s.get("out_net")),
                 ws(s.get("current_a"), "A", s.get("current_source")),
                 ws(s.get("f_sw_hz"), "Hz", s.get("f_sw_source")),
                 ws(s.get("t_rise_s"), "s", s.get("t_rise_source"))] for s in st]
        out.append("<h3>Switching stages</h3>")
        out.append(_table(["Stage", "Kind", "Controller", "Part", "Rail", "Switch node", "Output",
                           "Current (source)", "f_sw (source)", "t_rise (source)"], rows, num=[7, 8, 9]))
    else:
        out.append('<p class="muted">No switching stages recognised.</p>')
    pn = rec.get("power_nets") or []
    if pn:
        rows = [[_td(n.get("net")), _td(n.get("kind")),
                 _tdh(f'{e(fmt_value(n.get("voltage_v"), "V"))}<div class="src">{e(str(n.get("voltage_reason") or ""))}'
                      f"</div>", "num"),
                 _td(fmt_value(n.get("current_a"), "A"), "num"),
                 _td(fmt_value(n.get("area_m2"), "m^2"), "num"),
                 _td("; ".join(n.get("reasons") or []), "small")] for n in pn]
        out.append("<h3>Power nets</h3>")
        out.append(_table(["Net", "Kind", "Voltage (reason)", "Current", "Copper area", "Recognised because"],
                          rows, num=[2, 3, 4]))
    out.append("</section>")
    return "".join(out)


def _status_badge(r: dict) -> str:
    s = str(r.get("status") or "–")
    if s == "SELF-REF":
        if r.get("self_ref_ok") is False:
            return '<span class="badge st-selfref-bad">SELF-REF (not converged)</span>'
        return '<span class="badge st-selfref">SELF-REF (converged, not validated)</span>'
    return f'<span class="badge st-{e(s.lower())}">{e(s)}</span>'


def _verification(ctx: _Ctx) -> str:
    v = ctx.doc.get("verification") or {}
    rows_in = v.get("rows") or []
    out = ['<section id="verification"><h2>Verification status</h2>']
    if not v:
        out.append('<p class="muted">No verification record available (run <code>pcb-em-sim benchmarks</code>).'
                   "</p></section>")
        return "".join(out)
    summ = v.get("summary") or {}
    n_pass = summ.get("passed", sum(r.get("status") == "PASS" for r in rows_in))
    n_fail = summ.get("failed", sum(r.get("status") == "FAIL" for r in rows_in))
    n_self = summ.get("self_ref", sum(r.get("status") == "SELF-REF" for r in rows_in))
    n_conv = summ.get("self_ref_converged", sum(r.get("status") == "SELF-REF" and r.get("self_ref_ok") is not False
                                                for r in rows_in))
    out.append(f'<div class="tiles"><div class="tile"><span class="badge st-pass">PASS</span><b>{n_pass}</b></div>'
               f'<div class="tile"><span class="badge st-fail">FAIL</span><b>{n_fail}</b></div>'
               f'<div class="tile"><span class="badge st-selfref">SELF-REF</span><b>{n_self}</b>'
               f'<span class="muted"> ({n_conv} converged, not validated)</span></div>'
               + (f'<div class="tile"><span class="badge">not run</span><b>{summ["not_run"]}</b></div>'
                  if summ.get("not_run") else "") + "</div>")
    mach = v.get("machine")
    meta = [("Source", v.get("source")), ("Created", v.get("created")), ("Profile", v.get("profile")),
            ("Machine", ", ".join(f"{k} {x}" for k, x in mach.items()) if isinstance(mach, dict) else mach)]
    out.append('<dl class="kv">' + "".join(f"<div><dt>{e(k)}</dt><dd>{e(str(x)) if x else '–'}</dd></div>"
                                          for k, x in meta) + "</dl>")
    if v.get("note"):
        out.append(f'<p class="note">{e(str(v["note"]))}</p>')
    rows, rc = [], []
    for r in rows_in:
        u = r.get("unit")
        ep = r.get("error_pct")
        rows.append([_td(r.get("benchmark")), _td(r.get("quantity")),
                     _td(fmt_value(r.get("tool_value"), u, 5), "num"),
                     _td(fmt_value(r.get("reference_value"), u, 5), "num"),
                     _td(f"{ep:+.3f} %" if isinstance(ep, (int, float)) else None, "num"),
                     _td(fmt_value(r.get("tolerance_pct"), "%"), "num"), _tdh(_status_badge(r)),
                     _td(r.get("reference_source"), "small")])
        s = r.get("status")
        rc.append("selfref" if s == "SELF-REF" else ("fail" if s == "FAIL" else ""))
    if rows:
        out.append(_table(["Benchmark", "Quantity", "Tool", "Reference", "Error", "Tolerance", "Status",
                           "Reference source"], rows, num=[2, 3, 4, 5], row_cls=rc, cls="verif"))
    out.append("</section>")
    return "".join(out)


_CATS = ("stackup", "datasheet", "geometry", "solver")


def _assumptions(ctx: _Ctx) -> str:
    a = ctx.doc.get("assumptions") or []
    out = ['<section id="assumptions"><h2>Assumptions, defaults and uncertain datasheet values</h2>']
    if not a:
        out.append('<p class="muted">No assumptions recorded.</p></section>')
        return "".join(out)
    n_unc = sum(1 for x in a if x.get("uncertain"))
    out.append(f'<p>{len(a)} assumptions, <span class="unc-tag">{n_unc} uncertain</span> (highlighted).</p>')
    cats = list(_CATS) + sorted({str(x.get("category")) for x in a} - set(_CATS))
    body = []
    for c in cats:
        rows = [x for x in a if str(x.get("category")) == c]
        if not rows:
            continue
        body.append(f'<tr class="grp"><th colspan="3">{e(c)} ({len(rows)})</th></tr>')
        for x in rows:
            unc = bool(x.get("uncertain"))
            tag = ' <span class="unc-tag">uncertain</span>' if unc else ""
            rcls = ' class="unc"' if unc else ""
            body.append(f'<tr{rcls}><td><code>{e(str(x.get("field")))}</code>{tag}</td>'
                        f'<td class="num">{e(fmt_value(x.get("value"), x.get("unit")))}</td>'
                        f'<td>{e(str(x.get("reason") or ""))}</td></tr>')
    out.append('<div class="tw"><table class="assum"><thead><tr><th>Field</th><th class="num">Value</th>'
               f'<th>Reason</th></tr></thead><tbody>{"".join(body)}</tbody></table></div></section>')
    return "".join(out)


def _thresholds(ctx: _Ctx) -> str:
    th = ctx.doc.get("thresholds") or {}
    rows = [[_tdh(f"<code>{e(str(k))}</code>"), _td(fmt_value(v.get("value"), v.get("unit")), "num"),
             _td(v.get("unit")), _td(v.get("description")), _td(v.get("source"))]
            for k, v in th.items() if isinstance(v, dict)]
    src = (ctx.doc.get("settings") or {}).get("thresholds")
    return ('<section id="thresholds"><h2>Thresholds</h2>'
            + (f'<p class="muted">From {e(str(src))}.</p>' if src else "")
            + (_table(["Name", "Value", "Unit (SI)", "Description", "Source"], rows, num=[1]) if rows else
               '<p class="muted">No thresholds recorded.</p>') + "</section>")


def _accuracy(ctx: _Ctx) -> str:
    al = ctx.doc.get("accuracy_limits") or []
    rows = [[_td(x.get("tier"), "num"), _td(x.get("physics")), _td(x.get("limit"))]
            for x in sorted(al, key=lambda x: (str(x.get("tier")), str(x.get("physics"))))]
    return ('<section id="accuracy"><h2>Accuracy limits per tier</h2>'
            + (_table(["Tier", "Physics", "Limit"], rows, num=[0]) if rows else
               '<p class="muted">Not recorded.</p>') + "</section>")


def _all_results(ctx: _Ctx) -> str:
    rows = []
    for rid, r in ctx.results.items():
        p = r.get("provenance") or {}
        rows.append(
            f'<tr id="{ctx.anchor[rid]}"><td><code>{e(str(rid))}</code></td><td>{e(str(r.get("quantity", "")))}</td>'
            f'<td class="num">{e(fmt_value(r.get("value"), r.get("unit")))}</td>'
            f'<td class="num">{e(str(r.get("tier", "–")))}</td><td>{_nets(r.get("nets"), 3)}</td>'
            f'<td class="nowrap">{e(_loc(r.get("location")))}</td>'
            f'<td><details><summary>{e(str(p.get("method") or "provenance"))[:90]}</summary>'
            f"{_prov_html(p, rid=rid)}</details></td></tr>")
    return ('<section id="results"><h2>All results with provenance</h2>'
            f'<p class="muted">{len(rows)} results.</p><div class="tw"><table class="allres"><thead><tr>'
            '<th>Id</th><th>Quantity</th><th class="num">Value</th><th class="num">Tier</th><th>Nets</th>'
            f'<th>Location</th><th>Provenance</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
            "</section>")


# ---------------------------------------------------------------------------------------------------------
# page
# ---------------------------------------------------------------------------------------------------------

_CSS = """
:root{--fg:#1d2329;--mu:#66707a;--bd:#d9dee3;--zebra:#f6f8fa;--acc:#1f5f99;--hl:#fff6df}
*{box-sizing:border-box}
body{margin:0;font:13px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
 color:var(--fg);background:#fff}
nav{position:sticky;top:0;z-index:10;background:#22303c;color:#fff;padding:6px 16px;display:flex;flex-wrap:wrap;
 gap:4px 14px;align-items:center;font-size:12.5px}
nav b{margin-right:10px}nav a{color:#dbe7f3;text-decoration:none}nav a:hover{color:#fff;text-decoration:underline}
main{max-width:1400px;margin:0 auto;padding:8px 20px 40px}
h1{font-size:20px;margin:14px 0 2px}h2{font-size:17px;margin:26px 0 8px;padding-top:6px;border-top:2px solid #22303c}
h3{font-size:14px;margin:16px 0 6px}
section{scroll-margin-top:40px}h3{scroll-margin-top:40px}tr{scroll-margin-top:44px}
.muted{color:var(--mu)}.small{font-size:11.5px;color:#46505a}.nowrap{white-space:nowrap}
code{font:11.5px/1.35 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
code.cj{white-space:pre-wrap;word-break:break-word;color:#36414b}
.tw{overflow-x:auto;margin:4px 0 10px}
table{border-collapse:collapse;width:100%;font-size:12.5px}
th,td{padding:3px 7px;border-bottom:1px solid var(--bd);vertical-align:top;text-align:left}
thead th{background:#eef1f4;position:sticky;top:0;font-weight:600;white-space:nowrap}
tbody tr:nth-child(even){background:var(--zebra)}
.num{text-align:right;font-variant-numeric:tabular-nums}
td.num{white-space:nowrap}
.badge{display:inline-block;padding:0 6px;border-radius:3px;font-size:11px;font-weight:600;line-height:17px;
 color:#fff;background:#8a9199;white-space:nowrap}
.sev-high{background:#b42318}.sev-medium{background:#b26a00}.sev-low{background:#5b6b7c}.sev-info{background:#8a9199}
.st-done,.st-pass,.st-ok{background:#2e7d32}.st-fail,.st-failed,.st-error{background:#b42318}
.st-running,.st-queued{background:#1f5f99}.st-cancelled,.st-skipped{background:#8a9199}
.st-selfref{background:#fff;color:#5a3e8c;border:1.5px dashed #5a3e8c;line-height:14px}
.st-selfref-bad{background:#fff;color:#b42318;border:1.5px dashed #b42318;line-height:14px}
tr.selfref td{background:#f7f4fb}tr.fail td{background:#fdecea}tr.hl td{background:var(--hl)}
dl.kv{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:4px 18px;margin:6px 0}
dl.kv div{display:flex;gap:8px}dl.kv .wide{grid-column:1/-1}dt{color:var(--mu);min-width:92px}dd{margin:0;word-break:break-word}
.tiles{display:flex;gap:10px;flex-wrap:wrap;margin:4px 0 8px}
.tile{border:1px solid var(--bd);border-radius:4px;padding:4px 10px;display:flex;gap:8px;align-items:center}
.tile b{font-size:16px}
table.findings tr.frow td{border-bottom:none;background:#fff}
table.findings tr.fdet td{background:#fafbfc;border-bottom:1px solid #c5ccd3;padding-bottom:8px}
table.findings tbody tr:nth-child(even){background:none}
.ftitle{font-weight:600}.sug{margin:2px 0}.ba{margin:2px 0}.better{color:#2e7d32;font-weight:600}
.worse{color:#b42318;font-weight:600}
details{margin:2px 0}summary{cursor:pointer;color:var(--acc);font-size:12px}
table.prov{width:auto;max-width:100%;margin:4px 0 6px;font-size:11.5px;background:#fff;border:1px solid var(--bd)}
table.prov th{background:#f1f3f5;white-space:nowrap;color:#46505a;font-weight:500;width:1%}
table.prov tr{background:#fff!important}
a.pv{text-decoration:none;color:var(--acc);font-size:11px}
.maps{display:grid;grid-template-columns:repeat(auto-fill,minmax(560px,1fr));gap:14px}
figure.map{margin:0;border:1px solid var(--bd);border-radius:4px;padding:6px;position:relative;
 break-inside:avoid;page-break-inside:avoid}
figure.map img{max-width:100%;height:auto;display:block;margin:0 auto}
figure.map .logimg{display:none}figure.map.log .logimg{display:block}figure.map.log .lin{display:none}
figcaption{font-size:11.5px;color:#36414b;margin-top:4px}
.toggle{font-size:12px;color:#36414b;user-select:none;cursor:pointer}
figure.map .toggle{position:absolute;right:8px;top:6px;background:rgba(255,255,255,.85);padding:0 4px}
.lnav{margin:4px 0}.src{font-size:10.5px;color:var(--mu);white-space:normal;max-width:260px;margin-left:auto}
.note{border-left:3px solid #5a3e8c;padding:4px 10px;background:#f7f4fb}
tr.grp th{background:#e3e8ed;text-transform:capitalize}tr.unc td{background:var(--hl)!important}
.unc-tag{background:#f3d27a;color:#4a3800;border-radius:3px;padding:0 5px;font-size:11px;font-weight:600}
figure.pdn{margin:6px 0 10px}figure.pdn svg{max-width:100%;height:auto}
footer{margin-top:30px;color:var(--mu);font-size:11.5px}
.sens{font-size:12px;color:#36414b}.ebar{vertical-align:middle;margin-left:6px}
@page{size:A4;margin:12mm 10mm}
@media print{
 *{-webkit-print-color-adjust:exact;print-color-adjust:exact}
 nav,.toggle,a.pv,.lnav{display:none!important}
 a{color:inherit;text-decoration:none}
 details>summary{list-style:none}
 section{break-before:auto}
 section#findings,section#maps,section#tables{break-before:page}
 figure.map{width:48%;display:inline-block;vertical-align:top}
 pre.log{max-height:none;overflow:visible;white-space:pre-wrap}
 main{max-width:none;padding:0}
 body{font-size:10.5px}
 h2{break-after:avoid;page-break-after:avoid}
 figure,table.prov,tr{break-inside:avoid;page-break-inside:avoid}
 thead th{position:static}
 .tw{overflow:visible}
 .maps{grid-template-columns:1fr 1fr}
}
"""

_JS = """
(function(){
  function setLog(fig,on){if(!fig)return;fig.classList.toggle('log',on);var c=fig.querySelector('input.logt');if(c)c.checked=on;}
  window.addEventListener('beforeprint',function(){var d=document.querySelectorAll('details');
    for(var i=0;i<d.length;i++){if(!d[i].open){d[i].open=true;d[i].setAttribute('data-po','1');}}});
  window.addEventListener('afterprint',function(){var d=document.querySelectorAll('details[data-po]');
    for(var i=0;i<d.length;i++){d[i].open=false;d[i].removeAttribute('data-po');}});
  function init(){
    var boxes=document.querySelectorAll('input.logt');
    for(var i=0;i<boxes.length;i++){boxes[i].addEventListener('change',function(ev){
      var f=ev.target;while(f&&f.tagName!=='FIGURE')f=f.parentNode;setLog(f,ev.target.checked);});}
    var all=document.getElementById('log-all');
    if(all)all.addEventListener('change',function(){var fs=document.querySelectorAll('figure.haslog');
      for(var i=0;i<fs.length;i++)setLog(fs[i],all.checked);});
    function openHash(){var h=decodeURIComponent(location.hash.slice(1));if(!h)return;var el=document.getElementById(h);
      if(!el)return;var d=el.tagName==='DETAILS'?el:el.querySelector('details');if(d)d.open=true;}
    window.addEventListener('hashchange',openHash);openHash();
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',init);else init();
})();
"""


def _page(doc: dict, manifest: dict, sections: list[str]) -> str:
    name = (manifest.get("board") or {}).get("name") or (doc.get("board") or {}).get("name") or "board"
    run_id = manifest.get("run_id") or doc.get("run_id") or ""
    tb = doc.get("tables") or {}
    nav_items = [("summary", "Summary"), ("findings", "Findings"), ("maps", "Maps"), ("tables", "Tables")]
    if tb.get("thermal"):
        nav_items.append(("thermal", "Thermal"))
    if tb.get("pdn_impedance") is not None:
        nav_items.append(("pdn", "PDN"))
    nav_items += [
                 ("refinements", "Tier 2"), ("recognition", "Stages"), ("verification", "Verification"),
                 ("assumptions", "Assumptions"), ("thresholds", "Thresholds"), ("accuracy", "Accuracy"),
                 ("results", "All results")]
    nav = (f"<nav><b>pcb-em-sim · {e(str(name))}</b>"
           + "".join(f'<a href="#{i}">{e(t)}</a>' for i, t in nav_items) + "</nav>")
    ver = manifest.get("tool_version") or doc.get("tool_version") or ""
    return ("<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<title>{e(str(name))} · pcb-em-sim report {e(str(run_id))}</title><style>{_CSS}</style></head>"
            f"<body>{nav}<main><h1>{e(str(name))} — EM analysis report</h1>"
            f'<p class="muted">run {e(str(run_id))} · pcb-em-sim {e(str(ver))} · schema {e(str(doc.get("schema", "")))}'
            "</p>" + "".join(sections)
            + f"<footer>Generated by pcb-em-sim {e(str(ver))}. Self-contained file: no external resources."
              f"</footer></main><script>{_JS}</script></body></html>\n")


def write_report(run_path, doc, manifest, board) -> Path:
    """Write ``run_path/report.html`` (atomically) from the results document, the manifest and the board.

    ``board`` may be None: overlays then come from ``run_path/geometry.json`` when present, else are skipped.
    """
    run_path = Path(run_path)
    doc = doc or {}
    manifest = manifest or {}
    ctx = _Ctx(doc)
    layers = list((doc.get("board") or {}).get("layers") or [])
    if board is not None:
        try:
            for L in board.copper_layer_names:
                if L not in layers:
                    layers.append(L)
        except Exception:
            pass
    ov = _Overlay(run_path, board, doc)
    sections = [_header(doc, manifest), _findings(ctx), _maps(ctx, run_path, ov, layers), _tables(ctx),
                _thermal(ctx), _pdn(ctx),
                _refinements(ctx), _recognition(ctx), _verification(ctx), _assumptions(ctx), _thresholds(ctx),
                _accuracy(ctx), _all_results(ctx)]
    text = _page(doc, manifest, sections)
    out = run_path / "report.html"
    tmp = run_path / f".report.html.{os.getpid()}.tmp"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, out)
    return out


def render_from_run(run_path) -> Path:
    """Regenerate ``report.html`` of an existing run folder (results.json + manifest.json + the board file)."""
    run_path = Path(run_path)
    doc = json.loads((run_path / "results.json").read_text())
    try:
        manifest = json.loads((run_path / "manifest.json").read_text())
    except Exception:
        manifest = {}
    board = None
    bpath = (manifest.get("board") or {}).get("path") or (doc.get("board") or {}).get("path")
    if bpath:
        try:
            from ..board import load_board
            board = load_board(bpath)
        except Exception:
            board = None
    return write_report(run_path, doc, manifest, board)
