"""pcb-em-sim: a tiered PCB electromagnetic field simulator (closed forms, 2D/2.5D FEM and PEEC,
local 3D FEM with DOLFINx) with a local web UI.

The package is organised as described in docs/design/interfaces.md section 1:
``board`` (unified board model and importers), ``datasheets``, ``tier0``, ``solvers``,
``verification``, ``analysis``, ``report``, ``ui`` and ``cli``.
"""
__version__ = "0.2.0"

__all__ = ["__version__"]
