"""Provenance records: every number the tool shows carries one (docs/design/interfaces.md sections 5 and 8).

A provenance is a plain JSON-serialisable dict with at least ``tier``, ``method``, ``solver``,
``solver_version``, ``mesh``, ``dofs``, ``frequency_hz``, ``boundary_conditions``, ``convergence`` and
``entities``. :func:`provenance` builds one; :class:`Value` couples a number with its provenance.
"""
from __future__ import annotations

import functools
import importlib.metadata as md
from dataclasses import dataclass, field
from typing import Any

from . import __version__


@functools.lru_cache(maxsize=None)
def solver_versions(*names: str) -> str:
    """``"scikit-fem 12.0.2 + gmsh 4.15.2 + scipy 1.18.1"`` for the given distribution names."""
    out = []
    for n in names:
        v = None
        for dist in (n, {"gmsh": "gmsh", "skfem": "scikit-fem"}.get(n, n)):
            try:
                v = md.version(dist)
                break
            except md.PackageNotFoundError:
                continue
        if v is None and n == "gmsh":
            try:
                import gmsh
                v = gmsh.__version__
            except Exception:  # noqa: BLE001
                v = "?"
        out.append(f"{n} {v or '?'}")
    return " + ".join(out)


def fem_versions() -> str:
    """Versions of the tier-1 FEM stack."""
    return solver_versions("scikit-fem", "gmsh", "scipy", "numpy")


def provenance(tier: int, method: str, *, solver: str | None = None, solver_version: str | None = None,
               mesh: str | None = None, dofs: int | None = None, frequency_hz: float | None = None,
               boundary_conditions: str | list | dict | None = None, convergence: dict | None = None,
               entities: list | None = None, **extra: Any) -> dict:
    """Build a provenance dict. Tier 0 defaults the solver to the tool's own closed forms."""
    if solver is None:
        solver = "pcb-em-sim closed forms" if tier == 0 else "pcb-em-sim"
    if solver_version is None:
        solver_version = __version__ if tier == 0 else f"pcb-em-sim {__version__}; {fem_versions()}"
    p = {"tier": tier, "method": method, "solver": solver, "solver_version": solver_version,
         "mesh": mesh, "dofs": dofs, "frequency_hz": frequency_hz,
         "boundary_conditions": boundary_conditions if boundary_conditions is not None else "n/a (closed form)",
         "convergence": convergence, "entities": entities or []}
    p.update(extra)
    return p


@dataclass
class Value:
    """A number with unit and provenance (the return type of the tier-0 closed forms)."""

    value: float
    unit: str
    provenance: dict = field(default_factory=dict)

    @property
    def in_range(self) -> bool:
        """False if the model was used outside its stated validity range."""
        return bool(self.provenance.get("validity", {}).get("in_range", True))

    def to_dict(self) -> dict:
        return {"value": self.value, "unit": self.unit, "provenance": self.provenance}

    def __float__(self) -> float:
        return float(self.value)
