"""Static |Z(f)| plot of a ``tables.pdn_impedance`` row as inline SVG (log-log, no external resources).

Lines: |Z| as built (solid), after the re-simulated change (dashed), the target impedance (red dashed up to the
band limit, faint beyond), the band limit (vertical), the plane's cavity eigenmodes (ticks along the top) and the
worst peak (circle). Every number drawn is a number of the row.
"""
from __future__ import annotations

import math
from html import escape as e

W, H = 720, 330
ML, MR, MT, MB = 64, 16, 44, 44
C_BEFORE, C_AFTER, C_TARGET, C_GRID, C_MODE = "#1f5f99", "#c2570c", "#b42318", "#e3e8ed", "#5a3e8c"


def _fmt_f(f: float) -> str:
    for s, u in ((1e9, "GHz"), (1e6, "MHz"), (1e3, "kHz")):
        if f >= s:
            v = f / s
            return f"{v:.3g} {u}"
    return f"{f:g} Hz"


def _fmt_z(z: float) -> str:
    if z >= 1:
        return f"{z:g} Ω"
    if z >= 1e-3:
        return f"{z * 1e3:g} mΩ"
    return f"{z * 1e6:g} µΩ"


def pdn_svg(row: dict, *, width: int = W, height: int = H) -> str:
    f = [float(x) for x in row.get("frequency_hz") or []]
    z = [float(x) for x in row.get("z_ohm") or []]
    if len(f) < 2 or len(f) != len(z):
        return '<p class="muted">no |Z(f)| data</p>'
    za = [float(x) for x in (row.get("z_after_ohm") or [])]
    zt = row.get("target_ohm")
    fb = row.get("band_max_hz")
    vals = [v for v in z + za + ([zt] if zt else []) if v and v > 0]
    y0 = 10 ** math.floor(math.log10(min(vals)))
    y1 = 10 ** math.ceil(math.log10(max(vals)))
    if y1 / y0 < 100:
        y0 /= 10
    x0, x1 = f[0], f[-1]
    pw, ph = width - ML - MR, height - MT - MB

    def X(v):
        return ML + pw * (math.log10(v) - math.log10(x0)) / (math.log10(x1) - math.log10(x0))

    def Y(v):
        v = max(v, y0)
        return MT + ph * (1 - (math.log10(v) - math.log10(y0)) / (math.log10(y1) - math.log10(y0)))

    out = [f'<svg class="pdnplot" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
           f'role="img" aria-label="|Z(f)| of {e(str(row.get("net")))}" xmlns="http://www.w3.org/2000/svg" '
           'font-family="-apple-system,Segoe UI,Roboto,Arial,sans-serif" font-size="11">']
    # grid + axes
    d = math.floor(math.log10(x0))
    while 10 ** d <= x1 * 1.0001:
        for m in range(1, 10):
            v = m * 10 ** d
            if x0 <= v <= x1:
                out.append(f'<line x1="{X(v):.1f}" x2="{X(v):.1f}" y1="{MT}" y2="{MT + ph}" stroke="{C_GRID}" '
                           f'stroke-width="{1 if m == 1 else 0.5}"/>')
                if m == 1:
                    out.append(f'<text x="{X(v):.1f}" y="{MT + ph + 15}" text-anchor="middle" fill="#46505a">'
                               f'{e(_fmt_f(v))}</text>')
        d += 1
    d = round(math.log10(y0))
    while 10 ** d <= y1 * 1.0001:
        v = 10 ** d
        out.append(f'<line x1="{ML}" x2="{ML + pw}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="{C_GRID}"/>')
        out.append(f'<text x="{ML - 6}" y="{Y(v) + 4:.1f}" text-anchor="end" fill="#46505a">{e(_fmt_z(v))}</text>')
        d += 1
    out.append(f'<rect x="{ML}" y="{MT}" width="{pw}" height="{ph}" fill="none" stroke="#9aa4ad"/>')
    out.append(f'<text x="{ML + pw / 2}" y="{height - 8}" text-anchor="middle" fill="#36414b">frequency</text>')
    out.append(f'<text transform="translate(14 {MT + ph / 2}) rotate(-90)" text-anchor="middle" fill="#36414b">'
               '|Z| at the load pin</text>')
    # band limit + target
    if fb and x0 < fb < x1:
        out.append(f'<line x1="{X(fb):.1f}" x2="{X(fb):.1f}" y1="{MT}" y2="{MT + ph}" stroke="#66707a" '
                   'stroke-dasharray="2 3"/>')
        out.append(f'<text x="{X(fb) + 4:.1f}" y="{MT + ph - 6}" fill="#66707a">band limit {e(_fmt_f(fb))}</text>')
    if zt:
        xe = X(min(fb, x1)) if fb else ML + pw
        out.append(f'<line x1="{ML}" x2="{xe:.1f}" y1="{Y(zt):.1f}" y2="{Y(zt):.1f}" stroke="{C_TARGET}" '
                   'stroke-width="1.5" stroke-dasharray="6 4"/>')
        if xe < ML + pw:
            out.append(f'<line x1="{xe:.1f}" x2="{ML + pw}" y1="{Y(zt):.1f}" y2="{Y(zt):.1f}" stroke="{C_TARGET}" '
                       'stroke-opacity="0.3" stroke-dasharray="6 4"/>')
        out.append(f'<text x="{ML + 6}" y="{Y(zt) - 5:.1f}" fill="{C_TARGET}">target {e(_fmt_z(zt))}</text>')
    # cavity modes
    for k, fm in enumerate((row.get("cavity_modes_fem_hz") or [])[:6]):
        if x0 <= fm <= x1:
            out.append(f'<line x1="{X(fm):.1f}" x2="{X(fm):.1f}" y1="{MT}" y2="{MT + 7}" stroke="{C_MODE}" '
                       'stroke-width="1.5"/>')
            if k == 0:
                anchor = "end" if X(fm) > ML + pw - 90 else "middle"
                out.append(f'<text x="{X(fm) + (4 if anchor == "end" else 0):.1f}" y="{MT - 5}" '
                           f'text-anchor="{anchor}" fill="{C_MODE}">first cavity mode {e(_fmt_f(fm))}</text>')

    def path(ys):
        pts = " ".join(f"{X(a):.1f},{Y(b):.1f}" for a, b in zip(f, ys) if b > 0)
        return pts

    if za and len(za) == len(f):
        out.append(f'<polyline points="{path(za)}" fill="none" stroke="{C_AFTER}" stroke-width="1.8" '
                   'stroke-dasharray="5 3"/>')
    out.append(f'<polyline points="{path(z)}" fill="none" stroke="{C_BEFORE}" stroke-width="2"/>')
    pk = (row.get("peaks") or [None])[0]
    if pk and x0 <= pk["f_hz"] <= x1:
        out.append(f'<circle cx="{X(pk["f_hz"]):.1f}" cy="{Y(pk["z_ohm"]):.1f}" r="4.5" fill="none" '
                   f'stroke="{C_TARGET}" stroke-width="1.5"/>')
    # legend: one row above the plot
    lx, ly = ML, 14
    items = [(C_BEFORE, "", "as built")]
    if za:
        items.append((C_AFTER, "5 3", "after: " + ((row.get("after_change") or {}).get("action") or "change")
                      .replace("_", " ")))
    if zt:
        items.append((C_TARGET, "6 4", "target impedance"))
    xx = lx
    for c, dash, lab in items:
        out.append(f'<line x1="{xx}" x2="{xx + 24}" y1="{ly}" y2="{ly}" stroke="{c}" stroke-width="2"'
                   + (f' stroke-dasharray="{dash}"' if dash else "") + "/>")
        out.append(f'<text x="{xx + 30}" y="{ly + 4}" fill="#36414b">{e(lab)}</text>')
        xx += 42 + 6.2 * len(lab)
    out.append("</svg>")
    return "".join(out)
