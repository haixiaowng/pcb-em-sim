"""User-facing error types.

Every error the CLI reports to the user derives from :class:`PcbEmError`; the CLI prints its message
(without a traceback) and exits non-zero. Parse errors carry the file, line and column so the message
says exactly where the input is wrong.
"""
from __future__ import annotations

from pathlib import Path


class PcbEmError(Exception):
    """Base class of errors that are reported to the user as a plain message."""


class InputFileError(PcbEmError):
    """A problem with an input file (missing, unreadable, unsupported format, unsafe archive)."""

    def __init__(self, path: str | Path, message: str, hint: str | None = None):
        self.path = str(path)
        self.message = message
        self.hint = hint
        text = f"{self.path}: {message}"
        if hint:
            text += f" ({hint})"
        super().__init__(text)


class BoardParseError(InputFileError):
    """A syntax or content error at a known position of a board file."""

    def __init__(self, path: str | Path, message: str, line: int | None = None, column: int | None = None,
                 token: str | None = None, hint: str | None = None):
        self.line = line
        self.column = column
        self.token = token
        where = ""
        if line is not None:
            where = f"line {line}"
            if column is not None:
                where += f", column {column}"
        if token:
            tok = token if len(token) <= 40 else token[:37] + "..."
            where += f" (near '{tok}')" if where else f"near '{tok}'"
        msg = f"parse error at {where}: {message}" if where else f"parse error: {message}"
        super().__init__(path, msg, hint)


class FeatureUnavailable(PcbEmError):
    """An optional capability (e.g. tier-2 DOLFINx) is not installed in this environment."""
