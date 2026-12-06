"""The unified board model (SI units, KiCad frame: x right, y down, metres).

Every importer (KiCad, Gerber/Excellon, ODB++, IPC-2581) fills one :class:`Board`. Copper geometry is
kept as primitives (tracks, arcs, pads, vias, zone fills, graphic copper, Gerber regions) and turned
into Shapely geometry on demand by :mod:`pcb_em_sim.board.geometry`, with per-layer and per-net unions
cached on the board.

Values that were not read from the input (defaults, inferences) are recorded in
:attr:`Board.assumptions` with field, value, unit and reason; every stackup value carries a ``source``
of ``file``, ``user`` or ``default``.
"""
from __future__ import annotations

import re

from dataclasses import dataclass, field
from typing import Any

from shapely.geometry import Polygon as _Polygon

_EMPTY_GEOM = _Polygon()

Point = tuple[float, float]

SOURCE_FILE = "file"
SOURCE_USER = "user"
SOURCE_DEFAULT = "default"


@dataclass
class Assumption:
    """A value the tool used without reading it from the input."""

    field: str
    value: Any
    unit: str
    reason: str
    category: str = "stackup"

    def to_dict(self) -> dict:
        return {"field": self.field, "value": self.value, "unit": self.unit, "reason": self.reason,
                "category": self.category}


@dataclass
class StackupLayer:
    """One physical layer of the stackup, top to bottom.

    ``type`` is ``copper``, ``dielectric`` or ``mask``. ``source`` is the provenance of the layer's
    numbers (``file``, ``user`` or ``default``); ``sources`` optionally refines it per value.
    """

    name: str
    type: str
    thickness_m: float | None = None
    er: float | None = None
    loss_tangent: float | None = None
    material: str | None = None
    source: str = SOURCE_DEFAULT
    sources: dict[str, str] = field(default_factory=dict)
    copper_weight_oz: float | None = None
    subtype: str | None = None  # core / prepreg / ...

    def to_dict(self) -> dict:
        d = {"name": self.name, "type": self.type, "thickness_m": self.thickness_m, "er": self.er,
             "loss_tangent": self.loss_tangent, "material": self.material, "source": self.source}
        if self.type == "copper":
            d["copper_weight_oz"] = self.copper_weight_oz
        if self.subtype:
            d["subtype"] = self.subtype
        if self.sources:
            d["sources"] = dict(self.sources)
        return d


@dataclass
class CopperLayer:
    """A copper layer, ordered top (index 0) to bottom."""

    name: str
    index: int
    kicad_id: int | None = None
    kind: str = "signal"  # signal / power / mixed / jumper (KiCad layer type)
    thickness_m: float | None = None
    source: str = SOURCE_DEFAULT
    aliases: tuple[str, ...] = ()


@dataclass
class Net:
    code: int
    name: str


@dataclass
class Track:
    """A straight copper segment (round-ended line of the given width)."""

    start: Point
    end: Point
    width: float
    layer: str
    net: str = ""


@dataclass
class ArcTrack:
    """A circular-arc copper segment. ``points`` is the polyline approximation of the centre line."""

    start: Point
    mid: Point
    end: Point
    width: float
    layer: str
    net: str = ""
    points: list[Point] = field(default_factory=list)


@dataclass
class Via:
    """A plated via. ``layers`` lists every copper layer it spans (inclusive)."""

    at: Point
    diameter: float
    drill: float
    layers: list[str]
    net: str = ""
    kind: str = "through"  # through / blind / micro
    pad_layers: list[str] | None = None  # layers with a copper annulus (None = every spanned layer)


@dataclass
class Pad:
    """A footprint pad. ``polygon`` is its exact outline (global frame) as a list of rings."""

    footprint: str
    number: str
    kind: str  # smd / thru_hole / np_thru_hole / connect
    shape: str  # circle / rect / oval / roundrect / trapezoid / custom / chamfered_rect / polygon
    at: Point
    size: tuple[float, float]
    rotation_deg: float
    layers: list[str]
    net: str = ""
    drill: tuple[float, float] | None = None  # (dx, dy); dx == dy for round holes
    drill_offset: Point = (0.0, 0.0)
    outline: list[Point] = field(default_factory=list)  # global outline (polygon approximation)
    copper_in_shapes: bool = False  # True when the pad's copper is already part of board.shapes (Gerber/ODB++/IPC)


@dataclass
class Zone:
    """A copper pour. ``fills`` holds the filled polygons per layer (what is really copper)."""

    net: str
    layers: list[str]
    outline: list[Point] = field(default_factory=list)
    fills: dict[str, list[list[Point]]] = field(default_factory=dict)
    fill_stroke_width: float = 0.0  # KiCad <= 5 strokes fills with min_thickness
    priority: int = 0
    keepout: bool = False
    name: str = ""


@dataclass
class CopperShape:
    """Copper that is neither track, pad, via nor zone: graphic copper (lines, polygons, circles on copper
    layers) and Gerber/ODB++ features. ``polygon`` is a closed ring (filled), ``path`` an open polyline
    stroked with ``width``. ``dark`` False means clear (negative) polarity."""

    layer: str
    net: str = ""
    polygon: list[Point] | None = None
    holes: list[list[Point]] = field(default_factory=list)
    path: list[Point] | None = None
    width: float = 0.0
    dark: bool = True
    origin: str = "graphic"
    geom: Any = None  # prebuilt Shapely geometry (Gerber/ODB++ features); wins over polygon/path


@dataclass
class Hole:
    """A drilled hole (plated or not). Slots have ``end`` set."""

    at: Point
    diameter: float
    plated: bool
    end: Point | None = None


@dataclass
class Footprint:
    ref: str
    value: str
    at: Point
    rotation_deg: float
    side: str  # top / bottom
    lib_id: str = ""
    pads: list[Pad] = field(default_factory=list)
    courtyard: list[list[Point]] = field(default_factory=list)  # polylines / rings
    bbox: tuple[float, float, float, float] | None = None

    def to_summary(self) -> dict:
        return {"ref": self.ref, "value": self.value, "x_m": self.at[0], "y_m": self.at[1],
                "rotation_deg": self.rotation_deg, "side": self.side}


@dataclass
class OutlineSegment:
    """A piece of the board edge (Edge.Cuts / profile), as a polyline."""

    points: list[Point]
    width: float = 0.0


@dataclass
class SourceInfo:
    path: str
    format: str  # kicad / gerber / odbpp / ipc2581
    format_version: str = ""
    generator: str = ""
    files: list[str] = field(default_factory=list)


@dataclass
class Board:
    """The unified board model every analysis reads."""

    source: SourceInfo
    name: str = ""
    copper_layers: list[CopperLayer] = field(default_factory=list)
    stackup: list[StackupLayer] = field(default_factory=list)
    thickness_m: float | None = None
    thickness_source: str = SOURCE_DEFAULT
    nets: dict[str, Net] = field(default_factory=dict)  # named nets only (KiCad net 0 excluded)
    tracks: list[Track] = field(default_factory=list)
    arcs: list[ArcTrack] = field(default_factory=list)
    vias: list[Via] = field(default_factory=list)
    footprints: list[Footprint] = field(default_factory=list)
    zones: list[Zone] = field(default_factory=list)
    shapes: list[CopperShape] = field(default_factory=list)
    holes: list[Hole] = field(default_factory=list)
    outline: list[OutlineSegment] = field(default_factory=list)
    assumptions: list[Assumption] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    has_nets: bool = True
    # net classes: {name: {"clearance_m", "track_width_m", "via_diameter_m", "via_drill_m", "nets": [...], "source"}}
    net_classes: dict[str, dict[str, Any]] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)
    _cache: dict[str, Any] = field(default_factory=dict, repr=False)

    # ---- convenience -------------------------------------------------------------------------
    @property
    def copper_layer_names(self) -> list[str]:
        return [L.name for L in self.copper_layers]

    def layer(self, name: str) -> CopperLayer:
        """Copper layer by name or alias (exact first, then case-insensitive: ODB++ upper-cases names)."""
        for L in self.copper_layers:
            if L.name == name or name in L.aliases:
                return L
        low = name.lower()
        hits = [L for L in self.copper_layers if low in {L.name.lower(), *(a.lower() for a in L.aliases)}]
        if len(hits) == 1:
            return hits[0]
        raise KeyError(name)

    def add_canonical_layer_aliases(self) -> None:
        """Give every copper layer its canonical KiCad name (``F.Cu``, ``In1.Cu`` ... ``B.Cu`` by stack
        position) as an alias, so findings and the UI can address layers the same way whatever the input
        format. Layers that already carry a canonical name (KiCad files) are left alone."""
        for L in self.copper_layers:
            L.aliases = tuple(a for a in L.aliases if a != L.name)
        n = len(self.copper_layers)
        canon_re = re.compile(r"(F|B|In\d+)\.Cu", re.I)
        if any(canon_re.fullmatch(a) for L in self.copper_layers for a in (L.name, *L.aliases)) and \
                all(any(canon_re.fullmatch(a) for a in (L.name, *L.aliases)) for L in self.copper_layers):
            return
        for i, L in enumerate(self.copper_layers):
            canon = "F.Cu" if i == 0 else ("B.Cu" if i == n - 1 else f"In{i}.Cu")
            if any(canon_re.fullmatch(a) for a in (L.name, *L.aliases)):
                continue
            L.aliases = tuple(sorted({*L.aliases, canon}))

    @property
    def pads(self) -> list[Pad]:
        return [p for f in self.footprints for p in f.pads]

    # ---- queries used by the analyses ------------------------------------------------------------
    def footprint(self, ref: str) -> Footprint | None:
        """Footprint by reference designator (None if absent)."""
        for f in self.footprints:
            if f.ref == ref:
                return f
        return None

    def pad(self, ref: str, number: str) -> Pad | None:
        f = self.footprint(ref)
        if f is None:
            return None
        return next((p for p in f.pads if p.number == number), None)

    def pads_of_net(self, net: str) -> list[Pad]:
        return [p for f in self.footprints for p in f.pads if p.net == net]

    def vias_of_net(self, net: str) -> list[Via]:
        return [v for v in self.vias if v.net == net]

    def tracks_of_net(self, net: str) -> list[Track | ArcTrack]:
        return [t for t in self.tracks if t.net == net] + [a for a in self.arcs if a.net == net]

    def net_class(self, net: str) -> str | None:
        """Name of the net class ``net`` belongs to (``Default`` if classes exist but none lists it)."""
        for name, c in self.net_classes.items():
            if net in c.get("nets", ()):
                return name
        return "Default" if "Default" in self.net_classes else None

    def net_layers(self, net: str) -> list[str]:
        """Copper layers that carry copper of ``net``."""
        return [L for L in self.copper_layer_names if not self.net_geometry(L).get(net, _EMPTY_GEOM).is_empty]

    def assume(self, field_: str, value: Any, unit: str, reason: str, category: str = "stackup") -> None:
        """Record a value that was not read from the input (de-duplicated by field)."""
        for a in self.assumptions:
            if a.field == field_:
                return
        self.assumptions.append(Assumption(field_, value, unit, reason, category))

    def warn(self, msg: str) -> None:
        if msg not in self.warnings:
            self.warnings.append(msg)

    def invalidate(self) -> None:
        """Drop cached geometry (call after editing primitives)."""
        self._cache.clear()

    # ---- geometry (delegated, cached) ----------------------------------------------------------
    def layer_geometry(self, layer: str):
        """Shapely (Multi)Polygon of all copper on ``layer`` (cached)."""
        from .geometry import layer_union
        key = f"layer:{layer}"
        if key not in self._cache:
            self._cache[key] = layer_union(self, layer)
        return self._cache[key]

    def net_geometry(self, layer: str) -> dict:
        """``{net: (Multi)Polygon}`` for ``layer``; the key ``""`` holds copper without a net (cached)."""
        from .geometry import net_unions
        key = f"nets:{layer}"
        if key not in self._cache:
            self._cache[key] = net_unions(self, layer)
        return self._cache[key]

    def copper_area(self, layer: str) -> float:
        """Area in m² of the union of all copper on ``layer`` (cached)."""
        key = f"area:{layer}"
        if key not in self._cache:
            self._cache[key] = float(self.layer_geometry(layer).area)
        return self._cache[key]

    def outline_polygon(self):
        """Board outline as a Shapely Polygon (largest closed contour, inner cut-outs as holes)."""
        from .geometry import outline_polygon
        if "outline" not in self._cache:
            self._cache["outline"] = outline_polygon(self)
        return self._cache["outline"]

    def bbox(self) -> tuple[float, float, float, float]:
        """Board bounding box from the outline (centre line of the edge cuts); falls back to the copper."""
        from .geometry import board_bbox
        if "bbox" not in self._cache:
            self._cache["bbox"] = board_bbox(self)
        return self._cache["bbox"]
