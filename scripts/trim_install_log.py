#!/usr/bin/env python3
"""Trim the raw log of ``scripts/fresh_install_check.sh`` for committing (job J9).

Keeps every header line (``###``), every README command as it was echoed, versions, ``doctor`` output, the
benchmark table and summary; replaces long runs of package-manager progress (per-package download / link lines,
the 300-line package list, pip's "Collecting / Using cached" chatter, repeated linker warnings of the DOLFINx JIT)
by one ``[... N lines trimmed: <what>]`` marker each, so nothing is silently dropped.

    python3 scripts/trim_install_log.py RAW_LOG [--append FILE ...] > docs/install/install_log_macos.txt
"""
from __future__ import annotations

import argparse
import re
import sys

_TS = re.compile(r"^\[\s*\d+s\] ")

# (category label, pattern on the line content without the time stamp)
_TRIM = [
    ("micromamba package list (name, version, build, channel, size; the solver / tier-2 core is kept)",
     re.compile(r"^\s+\+ (?!(python|numpy|scipy|gmsh|scikit-fem|fenics-dolfinx|petsc|hypre|mpich|"
                r"clang|ld64)\s)\S+\s+\S+\s+\S+\s+\S+\s+\S+\s*$")),
    ("micromamba download / extract / link progress",
     re.compile(r"^(Linking |Downloading |Extracting |\s*(Fetch|Fetching|Using|Parsing|Resolving) .*(⧖|✔)|"
                r"⚠ Shard Index|\[\+\]|.*\s+\d+(\.\d+)?\s*[kM]?B\s+@\s+)")),
    ("micromamba: files already present in the environment (xorg headers, harmless)",
     re.compile(r"^(warning  libmamba \[.*\] The following files were already present|\s+- (include|lib|share)/)")),
    ("pip resolver chatter (Collecting / Using cached / Requirement already satisfied / progress)",
     re.compile(r"^(Collecting |\s+Using cached |Requirement already satisfied|\s+Downloading |\s*━|"
                r"\s+(Installing build dependencies|Checking if build backend|Getting requirements|"
                r"Preparing editable metadata|Building editable for|Stored in directory|Created wheel))")),
    ("DOLFINx JIT linker warning 'ld: warning: duplicate -rpath ... ignored' (harmless, macOS ld)",
     re.compile(r"^ld: warning: duplicate -rpath")),
]


def trim(lines: list[str]) -> list[str]:
    """Return ``lines`` with runs of trimmable lines replaced by one marker line per run."""
    out: list[str] = []
    run_cat: str | None = None
    run_n = 0
    run_ts = ""

    def flush() -> None:
        nonlocal run_cat, run_n
        if run_cat is not None:
            out.append(f"{run_ts}[... {run_n} line{'s' if run_n != 1 else ''} trimmed: {run_cat}]")
        run_cat, run_n = None, 0

    prev_blank = False
    for raw in lines:
        line = raw.rstrip("\n")
        m = _TS.match(line)
        ts, content = (m.group(0), line[m.end():]) if m else ("", line)
        cat = next((label for label, rx in _TRIM if rx.search(content)), None) if m else None
        if cat is not None:
            if cat != run_cat:
                flush()
                run_cat, run_ts = cat, ts
            run_n += 1
            continue
        if not content.strip():          # collapse blank lines (also inside a trimmed run)
            if run_cat is not None or prev_blank:
                continue
            prev_blank = True
        else:
            prev_blank = False
        flush()
        out.append(line)
    flush()
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("raw", help="raw log written by scripts/fresh_install_check.sh")
    ap.add_argument("--append", nargs="*", default=[], help="text files appended verbatim after the trimmed log")
    a = ap.parse_args(argv)
    with open(a.raw, encoding="utf-8", errors="replace") as f:
        sys.stdout.write("\n".join(trim(f.readlines())) + "\n")
    for p in a.append:
        with open(p, encoding="utf-8") as f:
            sys.stdout.write("\n" + f.read())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
