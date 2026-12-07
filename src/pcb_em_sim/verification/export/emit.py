"""Small source emitter shared by the COMSOL back ends: the same COMSOL API calls rendered as Java (comsolbatch)
or as Python through MPh's ``model.java`` handle (JPype), so both files contain identical calls and numbers.

Literal helpers: :meth:`Emit.S` (String[]), :meth:`Emit.D` (double[]), :meth:`Emit.I` (int[]), :meth:`Emit.b`
(boolean); :meth:`Emit.st` writes a statement (``;`` in Java), :meth:`Emit.let` a double variable, :meth:`Emit.c`
a comment. Formula strings use only ``+ - * / ( )``, ``sqrt()`` and the constants ``PI``, ``MU0``, ``EPS0``,
``C_LIGHT`` which both preambles define, so they are valid in both languages unchanged.
"""
from __future__ import annotations

import math


def num(x: float | int) -> str:
    """Shortest exact SI literal (``repr``), integers without a decimal point."""
    if isinstance(x, bool):
        raise TypeError("bool is not a number")
    if isinstance(x, int):
        return str(x)
    x = float(x)
    if not math.isfinite(x):
        raise ValueError(f"non-finite number {x}")
    if x == int(x) and abs(x) < 1e15:
        return repr(x)                      # 1.0, 0.0 (keeps the double type in Java)
    return repr(x)


def q(s: str) -> str:
    """A double-quoted string literal valid in Java and Python."""
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


class Emit:
    def __init__(self, lang: str, indent: str = ""):
        assert lang in ("java", "python")
        self.lang = lang
        self.ind = indent
        self.lines: list[str] = []

    # literals -----------------------------------------------------------------------------
    def S(self, *items) -> str:
        body = ", ".join(q(i) for i in items)
        return f"new String[]{{{body}}}" if self.lang == "java" else f"S({body})"

    def D(self, *items) -> str:
        body = ", ".join(num(float(i)) for i in items)
        return f"new double[]{{{body}}}" if self.lang == "java" else f"D({body})"

    def I(self, *items) -> str:  # noqa: E743
        body = ", ".join(str(int(i)) for i in items)
        return f"new int[]{{{body}}}" if self.lang == "java" else f"I({body})"

    def b(self, v: bool) -> str:
        return ("true" if v else "false") if self.lang == "java" else ("True" if v else "False")

    # statements ---------------------------------------------------------------------------
    def st(self, code: str) -> None:
        self.lines.append(self.ind + code + (";" if self.lang == "java" else ""))

    def let(self, name: str, expr: str) -> None:
        self.lines.append(self.ind + (f"double {name} = {expr};" if self.lang == "java" else f"{name} = {expr}"))

    def c(self, text: str = "") -> None:
        for t in str(text).splitlines() or [""]:
            self.lines.append(self.ind + ("// " if self.lang == "java" else "# ") + t)

    def blank(self) -> None:
        self.lines.append("")

    def raw(self, java: str, python: str) -> None:
        for t in (java if self.lang == "java" else python).splitlines():
            self.lines.append(self.ind + t if t else "")

    def text(self) -> str:
        return "\n".join(self.lines)
