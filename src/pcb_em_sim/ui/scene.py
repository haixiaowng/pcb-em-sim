"""Pre-tessellated board scene for the UI's WebGL renderer.

The render geometry (``geometry.json``, docs/design/interfaces.md section 3) holds polygons with holes per
(layer, net). Browsers would have to triangulate them on every load; instead the server triangulates them once
with GEOS (``shapely.constrained_delaunay_triangles``) and sends one binary blob:

``[u32 little-endian header length][header JSON, padded to 4 bytes][float32 vertex data]``

Vertices are (x, y) pairs in **mm relative to the board bbox origin** (``header.origin_mm``), so float32 keeps
sub-micrometre precision on a 100 mm board. The header lists, per copper layer, the vertex range of its
triangles and the sub-range of every net (triangles are grouped by net, so a highlighted net is one extra
``drawArrays`` call per layer), plus the drill holes (triangles), the board outline (line segments), the
component courtyards (line segments) and compact pad / via / footprint lists for labels and hover.
No physics happens here: this is display geometry only.
"""
from __future__ import annotations

import json
import math
import struct
import warnings
from typing import Any

import numpy as np
import shapely
from shapely.geometry import Polygon

HOLE_SEGMENTS = 20


def _rings_flat(entry: dict, q: float) -> list[list[np.ndarray]]:
    xy = np.asarray(entry["xy"], dtype=float).reshape(-1, 2) * q
    rings, polys = entry["rings"], entry["polys"]
    out = []
    for j in range(len(polys) - 1):
        out.append([xy[rings[k]:rings[k + 1]] for k in range(polys[j], polys[j + 1])])
    return out


def _rings_nested(entry: dict) -> list[list[np.ndarray]]:
    out = []
    for p in entry.get("polygons") or []:
        out.append([np.asarray(p["exterior"], float)] + [np.asarray(h, float) for h in p.get("holes") or []])
    return out


def _triangulate(rings: list[np.ndarray]) -> np.ndarray:
    """Triangles of one polygon with holes as an (n, 3, 2) array (metres)."""
    if len(rings[0]) < 3:
        return np.zeros((0, 3, 2))
    poly = Polygon(rings[0], [r for r in rings[1:] if len(r) >= 3])
    if not poly.is_valid:
        poly = shapely.make_valid(poly)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        tri = shapely.constrained_delaunay_triangles(poly)
    parts = shapely.get_parts(tri)
    if len(parts) == 0:
        return np.zeros((0, 3, 2))
    coords = shapely.get_coordinates(shapely.get_exterior_ring(parts))
    # each triangle ring has 4 points (closed): keep the first three
    return coords.reshape(-1, 4, 2)[:, :3, :]


def _circle_tris(x: float, y: float, r: float, n: int = HOLE_SEGMENTS) -> np.ndarray:
    a = np.linspace(0, 2 * math.pi, n + 1)
    px, py = x + r * np.cos(a), y + r * np.sin(a)
    tris = np.empty((n, 3, 2))
    tris[:, 0] = (x, y)
    tris[:, 1, 0], tris[:, 1, 1] = px[:-1], py[:-1]
    tris[:, 2, 0], tris[:, 2, 1] = px[1:], py[1:]
    return tris


def _ring_segments(ring: np.ndarray, closed: bool = True) -> np.ndarray:
    r = np.asarray(ring, float)
    if len(r) < 2:
        return np.zeros((0, 2, 2))
    b = np.roll(r, -1, axis=0) if closed else r[1:]
    a = r if closed else r[:-1]
    return np.stack([a, b], axis=1)


def build_scene(geo: dict) -> bytes:
    """Triangulate ``geo`` (a ``pcbem.geometry/1`` document) into the binary scene described above."""
    x0, y0, x1, y1 = geo["bbox_m"]
    q = geo.get("quantum_m") or 1e-7
    flat = geo.get("encoding") == "flat"
    chunks: list[np.ndarray] = []
    n_vert = 0

    def push(tris_m: np.ndarray) -> tuple[int, int]:
        nonlocal n_vert
        if tris_m.size == 0:
            return n_vert, 0
        v = tris_m.reshape(-1, 2).copy()
        v[:, 0] = (v[:, 0] - x0) * 1e3
        v[:, 1] = (v[:, 1] - y0) * 1e3
        chunks.append(v.astype(np.float32).ravel())
        start = n_vert
        n_vert += len(v)
        return start, len(v)

    nets = list(geo.get("nets") or [])
    net_index = {n: i for i, n in enumerate(nets)}
    layers_out = []
    for L in geo["layers"]:
        start = n_vert
        net_ranges = []
        for e in L["nets"]:
            polys = _rings_flat(e, q) if flat else _rings_nested(e)
            tris = [t for t in (_triangulate(p) for p in polys) if len(t)]
            if not tris:
                continue
            s, c = push(np.concatenate(tris))
            name = e.get("net", "")
            if name not in net_index:
                net_index[name] = len(nets)
                nets.append(name)
            net_ranges.append([net_index[name], s, c])
        layers_out.append({"name": L["name"], "aliases": L.get("aliases") or [], "index": L.get("index"),
                           "side": L.get("side"), "start": start, "count": n_vert - start, "nets": net_ranges,
                           "copper_area_m2": L.get("copper_area_m2")})

    # drill holes (vias, plated / non-plated holes); slots drawn as two circles + a joining rectangle
    hole_tris = []
    for v in geo.get("vias") or []:
        hole_tris.append(_circle_tris(v["x"], v["y"], v["drill"] / 2, 12))
    for h in geo.get("holes") or []:
        r = h["d"] / 2
        hole_tris.append(_circle_tris(h["x"], h["y"], r))
        if h.get("end"):
            ex, ey = h["end"]
            hole_tris.append(_circle_tris(ex, ey, r))
            dx, dy = ex - h["x"], ey - h["y"]
            ln = math.hypot(dx, dy) or 1.0
            nx, ny = -dy / ln * r, dx / ln * r
            a, b = (h["x"] + nx, h["y"] + ny), (h["x"] - nx, h["y"] - ny)
            c, d = (ex - nx, ey - ny), (ex + nx, ey + ny)
            hole_tris.append(np.array([[a, b, c], [a, c, d]], float))
    hs, hc = push(np.concatenate(hole_tris)) if hole_tris else (n_vert, 0)

    # outline (line segments)
    seg = []
    for p in (geo.get("outline") or {}).get("polygons") or []:
        seg.append(_ring_segments(p["exterior"]))
        for hh in p.get("holes") or []:
            seg.append(_ring_segments(hh))
    if not seg:
        for s in (geo.get("outline") or {}).get("segments") or []:
            seg.append(_ring_segments(s, closed=False))
    os_, oc = push(np.concatenate(seg)) if seg else (n_vert, 0)

    # courtyards per side (line segments)
    court = {"top": [], "bottom": []}
    for f in geo.get("footprints") or []:
        side = "bottom" if f.get("side") == "bottom" else "top"
        for ring in f.get("courtyard") or []:
            if len(ring) >= 2:
                court[side].append(_ring_segments(ring))
    court_ranges = {}
    for side, segs in court.items():
        s, c = push(np.concatenate(segs)) if segs else (n_vert, 0)
        court_ranges[side] = [s, c]

    def mm(v: float, o: float) -> float:
        return round((v - o) * 1e3, 4)

    pads = [[p.get("footprint"), p.get("number"), net_index.get(p.get("net") or "", -1), mm(p["x"], x0), mm(p["y"], y0),
             round((p.get("size") or [0, 0])[0] * 1e3, 3), round((p.get("size") or [0, 0])[1] * 1e3, 3),
             [i for i, L in enumerate(geo["layers"]) if L["name"] in (p.get("layers") or [])]]
            for p in geo.get("pads") or []]
    vias = [[mm(v["x"], x0), mm(v["y"], y0), round(v["d"] * 1e3, 3), round(v["drill"] * 1e3, 3),
             net_index.get(v.get("net") or "", -1)] for v in geo.get("vias") or []]
    fps = []
    for f in geo.get("footprints") or []:
        bb = f.get("bbox")
        fps.append({"ref": f.get("ref"), "value": f.get("value"), "x": mm(f["x"], x0), "y": mm(f["y"], y0),
                    "side": f.get("side"), "rot": f.get("rotation_deg") or 0,
                    "bbox": [mm(bb[0], x0), mm(bb[1], y0), mm(bb[2], x0), mm(bb[3], y0)] if bb else None})
    header = {"schema": "pcbem.ui_scene/1", "board": geo.get("board"), "origin_mm": [x0 * 1e3, y0 * 1e3],
              "size_mm": [(x1 - x0) * 1e3, (y1 - y0) * 1e3], "nets": nets, "layers": layers_out,
              "holes": [hs, hc], "outline": [os_, oc], "courtyard": court_ranges, "pads": pads, "vias": vias,
              "footprints": fps, "n_vertices": n_vert, "has_nets": geo.get("has_nets", True),
              "nets_synthetic": geo.get("nets_synthetic", False), "lod": geo.get("lod")}
    hj = json.dumps(header, separators=(",", ":")).encode()
    hj += b" " * ((4 - len(hj) % 4) % 4)
    data = np.concatenate(chunks).astype(np.float32).tobytes() if chunks else b""
    return struct.pack("<I", len(hj)) + hj + data


def scene_summary(blob: bytes) -> dict[str, Any]:
    """Decode the header of a scene blob (tests, debugging)."""
    n = struct.unpack("<I", blob[:4])[0]
    return json.loads(blob[4:4 + n])
