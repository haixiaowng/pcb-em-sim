"""Fake MPh for the export-reference unit tests: records the COMSOL Java API calls and returns dummy numbers.

NOT MPh. Every node is chainable; ``getReal()`` returns 1.0; a ``Data`` export writes a COMSOL-style text file on
the grid given by its ``gridx3/gridy3/gridz3`` (``range(a, step, b)``) settings, so the generated scripts run end
to end and write their refs/ files. The calls are appended to ``CALLS`` (and to $FAKE_MPH_LOG if set).
"""
from __future__ import annotations

import math
import os

CALLS: list[str] = []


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
