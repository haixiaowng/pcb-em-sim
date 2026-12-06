"""Serialisation of a :class:`Board`: the board summary (``pcbem.board_summary/1``) and the render
geometry (``pcbem.geometry/1``) that the UI and the HTML report draw. Both formats are documented in
docs/design/interfaces.md section 3."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from shapely.geometry import MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry

from .. import __version__
from .model import Board

SUMMARY_SCHEMA = "pcbem.board_summary/1"
GEOMETRY_SCHEMA = "pcbem.geometry/1"
_ND = 7  # decimals in metres (0.1 µm)


def board_summary(board: Board) -> dict[str, Any]:
    """The board summary of interfaces.md section 3 (SI units)."""
    x0, y0, x1, y1 = board.bbox()
    cl = []
    for L in board.copper_layers:
        g = board.layer_geometry(L.name)
        n_isl = len(g.geoms) if hasattr(g, "geoms") else (0 if g.is_empty else 1)
        cl.append({"name": L.name, "index": L.index, "thickness_m": L.thickness_m,
                   "copper_area_m2": board.copper_area(L.name), "source": L.source, "kind": L.kind,
                   "aliases": list(L.aliases), "n_islands": n_isl})
    outline = board.outline_polygon()
    return {
        "schema": SUMMARY_SCHEMA,
        "tool_version": __version__,
        "source": {"path": board.source.path, "format": board.source.format,
                   "format_version": board.source.format_version, "generator": board.source.generator},
        "name": board.name,
        "n_copper_layers": len(board.copper_layers),
        "copper_layers": cl,
        "board_bbox_m": [x0, y0, x1, y1],
        "board_size_m": [x1 - x0, y1 - y0],
        "board_area_m2": float(outline.area) if not outline.is_empty else (x1 - x0) * (y1 - y0),
        "thickness_m": board.thickness_m,
        "thickness_source": board.thickness_source,
        "stackup": [L.to_dict() for L in board.stackup],
        "stackup_confidence": _stackup_confidence(board),
        "has_nets": board.has_nets,
        "n_nets": len(board.nets),
        **({"synthetic_nets": _synthetic_summary(board)} if not board.has_nets else {}),
        "nets": sorted(board.nets),
        "net_classes": [{"name": k, **{kk: vv for kk, vv in v.items() if kk != "nets"}, "n_nets": len(v.get("nets", ())),
                         "nets": list(v.get("nets", ()))} for k, v in board.net_classes.items()],
        "n_footprints": len(board.footprints),
        "footprints": [f.to_summary() for f in board.footprints],
        "n_pads": sum(len(f.pads) for f in board.footprints),
        "n_vias": len(board.vias),
        "n_tracks": len(board.tracks) + len(board.arcs),
        "n_arcs": len(board.arcs),
        "n_zones": len(board.zones),
        "n_holes": {"plated": sum(1 for h in board.holes if h.plated),
                    "non_plated": sum(1 for h in board.holes if not h.plated)},
        "assumptions": [a.to_dict() for a in board.assumptions],
        "warnings": list(board.warnings),
    }


def _synthetic_summary(board: Board) -> dict[str, Any]:
    from .islands import island_nets
    r = island_nets(board)
    return {"n_islands": sum(len(v) for v in r.islands.values()), "n_nets": len(r.members),
            "method": "copper islands joined through vias and plated holes (no netlist in the input)"}


def _stackup_confidence(board: Board) -> str:
    """``user`` (stackup.yaml involved), ``cad_default`` (file values equal to the CAD tool's built-in
    default), ``file``, ``partial`` (file plus report defaults) or ``default`` (no stackup values in the input)."""
    if board.meta.get("stackup_confidence"):
        return board.meta["stackup_confidence"]
    srcs = {v for L in board.stackup if L.type in ("copper", "dielectric")
            for k, v in L.sources.items() if k in ("thickness_m", "er", "loss_tangent")}
    if "user" in srcs:
        return "user"
    if "file" in srcs:
        return "partial" if "default" in srcs else "file"
    return "default"


def _r(v: float) -> float:
    return round(float(v), _ND)


def _ring(coords) -> list[list[float]]:
    pts = list(coords)
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts = pts[:-1]
    return [[_r(x), _r(y)] for x, y in pts]


def polygons_json(g: BaseGeometry, simplify_m: float = 0.0) -> list[dict]:
    """``[{"exterior": [[x, y], ...], "holes": [[[x, y], ...], ...]}, ...]`` for a (Multi)Polygon."""
    if g is None or g.is_empty:
        return []
    if simplify_m > 0:
        g = g.simplify(simplify_m, preserve_topology=True)
    polys = list(g.geoms) if isinstance(g, MultiPolygon) else ([g] if isinstance(g, Polygon) else
                                                                [p for p in getattr(g, "geoms", []) if isinstance(p, Polygon)])
    return [{"exterior": _ring(p.exterior.coords), "holes": [_ring(h.coords) for h in p.interiors]}
            for p in polys if not p.is_empty]


#: level of detail -> (copper simplification tolerance in m, flat-encoding quantum in m)
LOD = {"full": (0.5e-6, 1e-7), "ui": (5e-6, 1e-6), "overview": (25e-6, 5e-6)}
ENCODINGS = ("nested", "flat")


def polygons_flat(g: BaseGeometry, quantum_m: float, simplify_m: float = 0.0) -> dict | None:
    """Compact encoding of a (Multi)Polygon: ``{"xy": [x0, y0, x1, y1, ...], "rings": [...], "polys": [...]}``.

    ``xy`` holds integers in units of ``quantum_m`` (no closing point repeated); ``rings[k]`` is the index
    of the first point of ring k in ``xy`` (point index, i.e. ``xy[2 * rings[k]]``), with one extra entry
    = total point count; ``polys[j]`` is the index of polygon j's first ring (its exterior; the following
    rings up to ``polys[j + 1]`` are its holes), again with one extra entry = ring count. A browser can
    load ``xy`` straight into an ``Int32Array``.
    """
    if g is None or g.is_empty:
        return None
    if simplify_m > 0:
        g = g.simplify(simplify_m, preserve_topology=True)
    polys = list(g.geoms) if isinstance(g, MultiPolygon) else ([g] if isinstance(g, Polygon) else
                                                                [p for p in getattr(g, "geoms", []) if isinstance(p, Polygon)])
    xy: list[int] = []
    rings: list[int] = []
    starts: list[int] = []
    inv = 1.0 / quantum_m
    for p in polys:
        if p.is_empty:
            continue
        starts.append(len(rings))
        for ring in (p.exterior, *p.interiors):
            pts = list(ring.coords)
            if len(pts) > 1 and pts[0] == pts[-1]:
                pts = pts[:-1]
            rings.append(len(xy) // 2)
            for x, y in pts:
                xy.append(int(round(x * inv)))
                xy.append(int(round(y * inv)))
    if not starts:
        return None
    rings.append(len(xy) // 2)
    starts.append(len(rings) - 1)
    return {"xy": xy, "rings": rings, "polys": starts}


def board_geometry(board: Board, simplify_m: float | None = None, lod: str = "full",
                   encoding: str = "nested") -> dict[str, Any]:
    """Render geometry (``pcbem.geometry/1``): per-layer copper polygons per net, pads, vias, holes,
    outline, footprints with reference, value, bbox and courtyard. Coordinates in metres, KiCad frame.

    ``lod`` (``full`` | ``ui`` | ``overview``) sets the copper simplification tolerance (0.5 / 5 / 25 µm)
    unless ``simplify_m`` is given; ``encoding="flat"`` writes each net's copper with
    :func:`polygons_flat` (integers in ``quantum_m``) instead of nested ``[x, y]`` lists. Everything except
    the copper polygons is identical in both encodings.
    """
    if lod not in LOD:
        raise ValueError(f"lod must be one of {', '.join(LOD)}")
    if encoding not in ENCODINGS:
        raise ValueError(f"encoding must be one of {', '.join(ENCODINGS)}")
    tol, quantum = LOD[lod]
    if simplify_m is None:
        simplify_m = tol
    synth = None
    if not board.has_nets:
        from .islands import island_nets
        synth = island_nets(board)
    layers = []
    for L in board.copper_layers:
        nets = []
        if synth is not None:
            # no netlist: one entry per copper island, named by its synthetic (connectivity) net
            for iid, g in synth.islands.get(L.name, []):
                if encoding == "flat":
                    flat = polygons_flat(g, quantum, simplify_m)
                    if flat:
                        nets.append({"net": synth.net_of[iid], "island": iid, "area_m2": float(g.area), **flat})
                else:
                    polys = polygons_json(g, simplify_m)
                    if polys:
                        nets.append({"net": synth.net_of[iid], "island": iid, "area_m2": float(g.area),
                                     "polygons": polys})
            layers.append({"name": L.name, "aliases": list(L.aliases), "index": L.index, "side": "top" if L.index == 0
                           else ("bottom" if L.index == len(board.copper_layers) - 1 else "inner"),
                           "copper_area_m2": board.copper_area(L.name), "nets": nets})
            continue
        for net, g in sorted(board.net_geometry(L.name).items()):
            if encoding == "flat":
                flat = polygons_flat(g, quantum, simplify_m)
                if flat:
                    nets.append({"net": net, "area_m2": float(g.area), **flat})
                continue
            polys = polygons_json(g, simplify_m)
            if polys:
                nets.append({"net": net, "area_m2": float(g.area), "polygons": polys})
        layers.append({"name": L.name, "aliases": list(L.aliases), "index": L.index, "side": "top" if L.index == 0 else
                       ("bottom" if L.index == len(board.copper_layers) - 1 else "inner"),
                       "copper_area_m2": board.copper_area(L.name), "nets": nets})
    outline = board.outline_polygon()
    return {
        "schema": GEOMETRY_SCHEMA,
        "tool_version": __version__,
        "units": "m",
        "frame": "KiCad board frame: x to the right, y downwards, metres",
        "lod": lod,
        "simplify_m": simplify_m,
        "encoding": encoding,
        **({"quantum_m": quantum} if encoding == "flat" else {}),
        "board": board.name,
        "bbox_m": list(board.bbox()),
        "outline": {"polygons": polygons_json(outline),
                    "segments": [[[_r(x), _r(y)] for x, y in s.points] for s in board.outline]},
        "copper_layers": [L.name for L in board.copper_layers],
        "layers": layers,
        "pads": [{"footprint": p.footprint, "number": p.number, "net": p.net, "kind": p.kind, "shape": p.shape,
                  "x": _r(p.at[0]), "y": _r(p.at[1]), "rotation_deg": p.rotation_deg,
                  "size": [_r(p.size[0]), _r(p.size[1])], "layers": p.layers,
                  "drill": [_r(p.drill[0]), _r(p.drill[1])] if p.drill else None,
                  "outline": _ring(p.outline)} for p in board.pads],
        "vias": [{"x": _r(v.at[0]), "y": _r(v.at[1]), "d": _r(v.diameter), "drill": _r(v.drill),
                  "net": v.net if synth is None else synth.via_net.get(i, ""),
                  "layers": v.layers, "pad_layers": v.pad_layers if v.pad_layers is not None else v.layers,
                  "kind": v.kind} for i, v in enumerate(board.vias)],
        "holes": [{"x": _r(h.at[0]), "y": _r(h.at[1]), "d": _r(h.diameter), "plated": h.plated,
                   "end": [_r(h.end[0]), _r(h.end[1])] if h.end else None} for h in board.holes],
        "footprints": [{"ref": f.ref, "value": f.value, "x": _r(f.at[0]), "y": _r(f.at[1]),
                        "rotation_deg": f.rotation_deg, "side": f.side, "lib_id": f.lib_id,
                        "bbox": [_r(v) for v in f.bbox] if f.bbox else None,
                        "courtyard": [_ring(c) if c[0] == c[-1] else [[_r(x), _r(y)] for x, y in c]
                                      for c in f.courtyard],
                        "pads": [p.number for p in f.pads]} for f in board.footprints],
        "nets": sorted(board.nets) if synth is None else list(synth.members),
        "nets_synthetic": synth is not None,
        **({"islands": synth.members} if synth is not None else {}),
        "net_classes": {k: {kk: vv for kk, vv in v.items() if kk != "nets"} | {"nets": list(v.get("nets", ()))}
                        for k, v in board.net_classes.items()},
        "has_nets": board.has_nets,
    }


def write_json(obj: Any, path: str | Path) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, separators=(",", ":") if "layers" in obj and "pads" in obj else None,
                            indent=None if "pads" in obj else 1, ensure_ascii=False))
