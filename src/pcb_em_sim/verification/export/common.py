"""Shared pieces of the export back ends."""
from __future__ import annotations

import re

from ..model import ReferenceModel
from ..refs_io import SCALAR_HEADER_LINE

CSV_HEADER = SCALAR_HEADER_LINE

#: primitive keys that are lengths (m)
LENGTH_KEYS = {"x", "y", "z", "x0", "y0", "z0", "x1", "y1", "z1", "width", "height", "depth", "radius",
               "corner_radius", "thickness", "drill"}


def ident(s: str) -> str:
    """A Java/Python/COMSOL identifier from a name (``V1a_comsol``, ``return`` -> ``return_``)."""
    t = re.sub(r"\W", "_", str(s))
    if not t or t[0].isdigit():
        t = "m_" + t
    if t in {"return", "class", "for", "if", "in", "is", "def", "new", "int", "double", "import"}:
        t += "_"
    return t


def outputs_of(m: ReferenceModel) -> list[dict]:
    """Outputs with ``kind`` scalar|map and, for maps, the field letter (``V8b_H.csv`` -> ``H``)."""
    out = []
    for o in m.outputs:
        if o.get("file"):
            fld = o["file"].rsplit("_", 1)[-1].split(".")[0]
            out.append({**o, "kind": "map", "field": fld})
        else:
            out.append({**o, "kind": "scalar"})
    return out


def model_quantities(m: ReferenceModel) -> list[str]:
    return [o["quantity"] for o in m.outputs if not o.get("file")]
