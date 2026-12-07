"""Fake MPh for the export-reference unit tests: records the COMSOL Java API calls and returns dummy numbers.

NOT MPh. Every node is chainable; ``getReal()`` returns 1.0; a ``Data`` export writes a COMSOL-style text file on
the grid given by its ``gridx3/gridy3/gridz3`` (``range(a, step, b)``) settings, so the generated scripts run end
to end and write their refs/ files. The calls are appended to ``CALLS`` (and to $FAKE_MPH_LOG if set).

It enforces the COMSOL rules a script can break without a syntax error (raising ``FakeComsolError`` as COMSOL
would fail or silently mis-solve):

* a selection is referenced (``.named(tag)``, or as an ``input`` / ``add`` / ``subtract`` of another selection)
  only after ``component.selection().create(tag, ...)``;
* material precedence: a material lower in the Materials list overrides the ones above it on shared domains, so a
  material assigned to all domains (``selection().all()``) after another material has been given domains would
  override it (copper / FR-4 becoming air) -- refused;
* a material is assigned to a selection of domains (entity dimension = geometry dimension), not edges/boundaries.
"""
from __future__ import annotations

import math
import os

CALLS: list[str] = []
SELECTIONS: set[str] = set()
MATERIALS: list[list] = []          # [tag, "all" | selection tag | None] in creation order
SELDIM: dict[str, int] = {}         # selection tag -> entity dimension
GEOM = {"dim": None}


class FakeComsolError(RuntimeError):
    """What real COMSOL would reject (or silently mis-solve)."""


def _check(path: str, name: str, args: tuple) -> None:
    a = [str(x) for x in args]
    if name == "create" and path.endswith("component(comp1).selection()"):
        SELECTIONS.add(a[0])
        if len(a) > 1 and a[1] == "Adjacent" and GEOM["dim"]:
            SELDIM[a[0]] = GEOM["dim"] - 1                  # Adjacent outputs boundaries by default
    elif name == "create" and path == "model.component(comp1).geom()":
        GEOM["dim"] = int(a[1])
    elif name == "set" and path.startswith("model.component(comp1).selection(") and a[0] == "entitydim":
        SELDIM[path[len("model.component(comp1).selection("):-1]] = int(a[1])
    elif name == "named":
        if a[0] not in SELECTIONS:
            raise FakeComsolError(f"{path}.named({a[0]!r}): unknown selection {a[0]!r} (not created yet)")
        _material_sel(path, a[0])
    elif name == "all":
        _material_sel(path, "all")
    elif name == "set" and ".component(comp1).selection(" in path and a[0] in ("input", "add", "subtract"):
        items = args[1] if isinstance(args[1], (list, tuple)) else [args[1]]
        missing = [str(i) for i in items if str(i) not in SELECTIONS]
        if missing:
            raise FakeComsolError(f"{path}.set({a[0]!r}): unknown input selection(s) {missing}")
    elif name == "create" and path.endswith("component(comp1).material()"):
        MATERIALS.append([a[0], None])


def _material_sel(path: str, sel: str) -> None:
    pre = "model.component(comp1).material("
    if not (path.startswith(pre) and path.endswith(").selection()")):
        return
    tag = path[len(pre):-len(").selection()")]
    entry = next((m for m in MATERIALS if m[0] == tag), None)
    if entry is None:
        raise FakeComsolError(f"material {tag!r} configured before material().create")
    if sel != "all" and GEOM["dim"] and SELDIM.get(sel, GEOM["dim"]) != GEOM["dim"]:
        raise FakeComsolError(f"material {tag!r} assigned to {sel!r} of entity dimension {SELDIM[sel]}; materials "
                              f"need domains (dimension {GEOM['dim']})")
    if sel == "all":
        covered = [m[0] for m in MATERIALS[:MATERIALS.index(entry)] if m[1] not in (None, "all")]
        if covered:
            raise FakeComsolError(f"material {tag!r} on all domains is below {covered} in the Materials list and "
                                  f"overrides them (create the background material first)")
    entry[1] = sel


def _range(a, step, b):
    n = int(round((b - a) / step)) + 1
    return [a + k * step for k in range(n)]


def _values(expr: str) -> list[float]:
    return [float(v) for v in eval(expr.replace("range(", "_range("), {"_range": _range})] \
        if "range(" in expr else [float(expr)]


class Node:
    def __init__(self, path="model"):
        self.path = path
        self.props: dict = {}

    def __getattr__(self, name):
        def call(*args):
            CALLS.append(f"{self.path}.{name}{tuple(str(a) for a in args)}")
            _check(self.path, name, args)
            if name == "set" and len(args) >= 2:
                self.props[str(args[0])] = args[1]
            if name == "tags":
                return []
            if name == "getReal":
                return [[1.0]]
            if name == "getNumElem":
                return 1234
            if name == "getComsolVersion":
                return "6.2 (fake)"
            if name == "run" and "filename" in self.props:
                self._write_export()
            if name in ("create", "feature", "get", "export", "numerical", "dataset", "selection", "geom",
                        "component", "physics", "mesh", "material", "study", "cpl", "propertyGroup"):
                key = (self.path, name, str(args[0]) if args else "")
                node = _NODES.setdefault(key, Node(f"{self.path}.{name}({args[0] if args else ''})"))
                return node
            return self
        return call

    def _write_export(self):
        xs = _values(str(self.props.get("gridx3", self.props.get("gridx2", "0"))))
        ys = _values(str(self.props.get("gridy3", self.props.get("gridy2", "0"))))
        zs = _values(str(self.props.get("gridz3", "0")))
        exprs = list(self.props.get("expr", ["Fx", "Fy", "Fz"]))
        lines = ["% Model:              fake.mph", "% Version:            COMSOL 6.2 (fake)",
                 "% Dimension:          3", f"% Nodes:              {len(xs) * len(ys) * len(zs)}",
                 "% Length unit:        m",
                 "% x  y  z  " + "  ".join(f"{e} (1)" for e in exprs)]
        for z in zs:
            for y in ys:
                for x in xs:
                    r = math.hypot(x, y) + 1e-3
                    lines.append(f"{x!r} {y!r} {z!r} {1 / r!r} {2 / r!r} {3 / r!r}")
        with open(str(self.props["filename"]), "w") as f:
            f.write("\n".join(lines) + "\n")


_NODES: dict = {}


class Model:
    def __init__(self, name):
        self.java = Node("model")
        self.name = name

    def save(self, path=None, format=None):
        CALLS.append(f"save({path})")


class Client:
    def create(self, name=None):
        return Model(name)


def start(cores=None, version=None, port=0):
    log = os.environ.get("FAKE_MPH_LOG")
    if log:
        import atexit
        atexit.register(lambda: open(log, "w").write("\n".join(CALLS)))
    return Client()
