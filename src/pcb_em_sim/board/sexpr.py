"""A small, fast s-expression reader for KiCad board files (KiCad 5 to 9).

The parser returns nested :class:`SList` objects (Python lists that remember the byte offset of their
opening parenthesis) whose atoms are ``str``. Quoted strings are returned without quotes and with
KiCad's backslash escapes resolved; unquoted atoms (numbers, keywords, KiCad 5 unquoted names) are
returned verbatim. Conversion to numbers is done by the caller (see :class:`Cursor`), so errors can name
the line and column of the offending list.
"""
from __future__ import annotations

import bisect
import re
from pathlib import Path
from typing import Iterator

from ..errors import BoardParseError

_TOKEN = re.compile(r'\s*(?:(\()|(\))|"((?:[^"\\]|\\.)*)"|([^\s()"]+)|(\S))', re.S)
_ESC = re.compile(r"\\(.)", re.S)
_ESC_MAP = {"n": "\n", "t": "\t", "r": "\r"}


class SList(list):
    """A list node that remembers where it starts in the source text."""

    __slots__ = ("pos",)

    def __init__(self, pos: int):
        super().__init__()
        self.pos = pos

    @property
    def head(self) -> str:
        return self[0] if self and isinstance(self[0], str) else ""

    def find(self, name: str) -> "SList | None":
        """First child list whose head is ``name``."""
        for c in self:
            if isinstance(c, SList) and c and c[0] == name:
                return c
        return None

    def find_all(self, name: str) -> Iterator["SList"]:
        for c in self:
            if isinstance(c, SList) and c and c[0] == name:
                yield c

    def children(self) -> Iterator["SList"]:
        for c in self:
            if isinstance(c, SList):
                yield c

    def atoms(self) -> list[str]:
        """The string atoms after the head (positional arguments)."""
        return [c for c in self[1:] if isinstance(c, str)]

    def value(self, name: str, default=None):
        """First atom of child ``name``: ``(name VALUE)`` -> VALUE."""
        c = self.find(name)
        if c is None or len(c) < 2 or not isinstance(c[1], str):
            return default
        return c[1]

    def has_atom(self, atom: str) -> bool:
        return any(isinstance(c, str) and c == atom for c in self[1:])


def _unescape(s: str) -> str:
    if "\\" not in s:
        return s
    return _ESC.sub(lambda m: _ESC_MAP.get(m.group(1), m.group(1)), s)


class Source:
    """Maps byte offsets of a text to 1-based line/column numbers for error messages."""

    def __init__(self, path: str | Path, text: str):
        self.path = str(path)
        self.text = text
        self._nl = [m.start() for m in re.finditer("\n", text)]

    def line_col(self, pos: int) -> tuple[int, int]:
        i = bisect.bisect_left(self._nl, pos)
        line_start = self._nl[i - 1] + 1 if i > 0 else 0
        return i + 1, pos - line_start + 1

    def error(self, pos: int, message: str, token: str | None = None, hint: str | None = None) -> BoardParseError:
        line, col = self.line_col(pos)
        return BoardParseError(self.path, message, line=line, column=col, token=token, hint=hint)

    def node_error(self, node: SList, message: str, hint: str | None = None) -> BoardParseError:
        snippet = self.text[node.pos: node.pos + 40].split("\n", 1)[0]
        return self.error(node.pos, message, token=snippet, hint=hint)


def parse(text: str, source: Source) -> SList:
    """Parse ``text`` (one top-level list) into an :class:`SList` tree.

    Raises :class:`BoardParseError` naming the line and column for unbalanced parentheses, stray
    characters, unterminated strings and trailing garbage.
    """
    stack: list[SList] = []
    root: SList | None = None
    pos = 0
    n = len(text)
    match = _TOKEN.match
    while pos < n:
        m = match(text, pos)
        if m is None:  # only trailing whitespace remains
            break
        pos = m.end()
        lp, rp, qs, atom, bad = m.groups()
        if lp:
            node = SList(m.start(1))
            if stack:
                stack[-1].append(node)
            elif root is not None:
                raise source.error(m.start(1), "unexpected data after the end of the board (the file has more than one top-level list)", token="(")
            else:
                root = node
            stack.append(node)
        elif rp:
            if not stack:
                raise source.error(m.start(2), "unbalanced ')': no list is open here", token=")")
            stack.pop()
        elif qs is not None:
            if not stack:
                raise source.error(m.start(3) - 1, "text outside of any list", token=qs)
            stack[-1].append(_unescape(qs))
        elif atom is not None:
            if not stack:
                raise source.error(m.start(4), "text outside of any list", token=atom)
            stack[-1].append(atom)
        else:  # a lone double quote: unterminated string
            if bad == '"':
                raise source.error(m.start(5), "unterminated quoted string (missing closing '\"')", token=text[m.start(5): m.start(5) + 30])
            raise source.error(m.start(5), f"unexpected character {bad!r}", token=bad)
    if stack:
        opened = stack[-1]
        line, col = source.line_col(opened.pos)
        head = opened.head or "?"
        eline, ecol = source.line_col(n)
        raise BoardParseError(source.path,
                              f"unexpected end of file at line {eline}: the list '({head} ...' opened at line {line}, "
                              f"column {col} is never closed (file truncated or a ')' is missing)",
                              line=line, column=col, token=f"({head}")
    if root is None:
        raise BoardParseError(source.path, "the file is empty or contains no s-expression", line=1, column=1)
    return root


def load(path: str | Path) -> tuple[SList, Source]:
    """Read and parse a KiCad s-expression file. Returns the tree and its :class:`Source`."""
    p = Path(path)
    try:
        raw = p.read_bytes()
    except OSError as e:
        from ..errors import InputFileError
        raise InputFileError(p, f"cannot read the file: {e.strerror or e}") from None
    text = raw.decode("utf-8", errors="replace")
    src = Source(p, text)
    return parse(text, src), src
