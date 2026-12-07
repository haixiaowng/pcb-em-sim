"""The JSON-serialisable benchmark/region model (``pcbem.reference_model/1``, interfaces.md section 6).

One :class:`ReferenceModel` per benchmark holds everything a solver needs - geometry primitives, materials,
excitations, probes and requested outputs - in SI units. The tool's own solvers are set up from the same
``parameters`` the geometry is generated from, and ``export-reference`` (J6) renders the same object into MPh,
COMSOL Java and PyAEDT scripts, so the tool and COMSOL/Maxwell solve the same numbers.

Geometry primitive vocabulary (all SI, ``role`` is ``domain`` | ``conductor`` | ``dielectric`` | ``hole``):

=====================  ==========================================================================================
``rectangle``          ``x, y`` (lower-left), ``width``, ``height``; optional ``corner_radius`` (= height/2:
                       fully rounded "stadium" edges)
``circle``             ``x, y`` (centre), ``radius``
``half_disk``          ``x, y`` (centre), ``radius``: the half x >= x_c (symmetric half problems)
``segment``            ``x0, y0, x1, y1``: zero-thickness conductor (2D)
``polygon``            ``points`` [[x, y], ...] (+ ``z``, ``thickness`` for sheets in 3D / 2.5D)
``via``                ``x, y``, ``drill`` (hole diameter), ``z0, z1``: plated barrel / hole in a sheet
=====================  ==========================================================================================

Each primitive has a ``name`` and a ``material`` (or ``role: hole``). Excitations: ``voltage`` (target, value),
``ground`` (target), ``current`` (target, value; positive = into the conductor), ``symmetry`` (x = value, kind
``odd``|``even``) and ``open_boundary`` (target domain, value 0). Probes: ``global`` (quantity), ``point``
(name, x, y, z, quantity), ``grid`` (quantity, x0, x1, y0, y1, z, nx, ny, exclude_within_m),
``boundary_max`` (target, quantity).
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SCHEMA = "pcbem.reference_model/1"

COPPER = {"name": "copper", "sigma": 1 / 1.72e-8, "er": 1.0, "mur": 1.0}
AIR = {"name": "air", "sigma": 0.0, "er": 1.0, "mur": 1.0}


def fr4(er: float = 4.4, tan_d: float = 0.0) -> dict:
    """FR-4 material entry (loss tangent 0 for the quasi-static benchmarks)."""
    return {"name": "FR4", "sigma": 0.0, "er": er, "mur": 1.0, "loss_tangent": tan_d}


@dataclass
class ReferenceModel:
    """A benchmark or board-region model (see the module docstring for the vocabulary)."""

    id: str
    description: str
    dimension: str                     # 2d | 2d_axisymmetric | 3d | 2.5d
    physics: str                       # electrostatics | dc_conduction | magnetoquasistatic | magnetostatics
    frequency_hz: float | None = None
    geometry: list[dict] = field(default_factory=list)
    materials: list[dict] = field(default_factory=list)
    excitations: list[dict] = field(default_factory=list)
    probes: list[dict] = field(default_factory=list)
    outputs: list[dict] = field(default_factory=list)
    parameters: dict[str, Any] = field(default_factory=dict)   # the named benchmark parameters (SI)
    notes: list[str] = field(default_factory=list)
    reference: dict[str, Any] = field(default_factory=dict)    # what the tool compares against

    def to_json(self) -> dict:
        d = asdict(self)
        d = {"schema": SCHEMA, "units": "SI", **d}
        return d

    def write(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.to_json(), indent=1))
        return p

    @classmethod
    def from_json(cls, d: dict) -> "ReferenceModel":
        keys = {k for k in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in keys})

    def material(self, name: str) -> dict:
        return next(m for m in self.materials if m["name"] == name)

    def primitive(self, name: str) -> dict:
        return next(g for g in self.geometry if g.get("name") == name)
