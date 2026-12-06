"""Stackup sources: the file's own stackup, a Gerber job file (``.gbrjob``), a user ``stackup.yaml``,
and the report's defaults (FR-4 εr 4.4, tan δ 0.02, 1.6 mm, 35 µm copper), which are always flagged.

Priority: user ``stackup.yaml`` > values in the board file / ``.gbrjob`` > defaults.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..errors import InputFileError
from .model import (SOURCE_DEFAULT, SOURCE_FILE, SOURCE_USER, Board, StackupLayer)

DEFAULT_ER = 4.4
DEFAULT_TAN_D = 0.02
DEFAULT_THICKNESS_M = 1.6e-3
DEFAULT_COPPER_M = 35e-6
DEFAULT_MATERIAL = "FR4"
OZ_M = 34.79e-6  # 1 oz/ft² copper thickness

_REASON_NO_STACKUP = "the input has no stackup data"


def copper_weight_oz(thickness_m: float | None) -> float | None:
    if not thickness_m:
        return None
    return round(thickness_m / OZ_M * 4) / 4  # nearest quarter ounce


def complete_stackup(board: Board, reason: str = _REASON_NO_STACKUP) -> None:
    """Make sure the board has a full copper/dielectric stackup; fill every missing value with the
    report's default and record it as an assumption (field, value, unit, reason)."""
    n = len(board.copper_layers)
    if n == 0:
        return
    by_name = {L.name: L for L in board.stackup}
    have_copper = [L for L in board.stackup if L.type == "copper"]
    if len(have_copper) != n:
        # (re)build a default interleaved stackup with the board's copper names
        layers: list[StackupLayer] = []
        for i, cl in enumerate(board.copper_layers):
            old = by_name.get(cl.name)
            layers.append(old if old is not None and old.type == "copper" else StackupLayer(cl.name, "copper"))
            if i < n - 1:
                layers.append(StackupLayer(f"dielectric {i + 1}", "dielectric"))
        masks = [L for L in board.stackup if L.type == "mask"]
        board.stackup = ([m for m in masks if m.name.upper().startswith("F")][:1] + layers +
                         [m for m in masks if m.name.upper().startswith("B")][:1])

    # board thickness
    if board.thickness_m is None:
        board.thickness_m = DEFAULT_THICKNESS_M
        board.thickness_source = SOURCE_DEFAULT
        board.assume("board_thickness", DEFAULT_THICKNESS_M, "m", f"{reason}; report default 1.6 mm")

    # copper thickness
    copper = [L for L in board.stackup if L.type == "copper"]
    for cl, sl in zip(board.copper_layers, copper):
        sl.name = cl.name
        if sl.thickness_m is None:
            sl.thickness_m = DEFAULT_COPPER_M
            sl.source = SOURCE_DEFAULT
            sl.sources["thickness_m"] = SOURCE_DEFAULT
            board.assume(f"copper_thickness[{cl.name}]", DEFAULT_COPPER_M, "m",
                         f"{reason}; report default 35 µm (1 oz) copper")
        if sl.copper_weight_oz is None:
            sl.copper_weight_oz = copper_weight_oz(sl.thickness_m)
        cl.thickness_m = sl.thickness_m
        cl.source = sl.sources.get("thickness_m", sl.source)

    # dielectric thickness: split what the board thickness leaves after copper (and mask)
    diel = [L for L in board.stackup if L.type == "dielectric"]
    missing = [L for L in diel if L.thickness_m is None]
    if missing:
        known = sum(L.thickness_m or 0.0 for L in board.stackup if L.type in ("copper", "dielectric"))
        rest = (board.thickness_m or DEFAULT_THICKNESS_M) - known
        each = max(rest / len(missing), 50e-6)
        for L in missing:
            L.thickness_m = each
            L.sources["thickness_m"] = SOURCE_DEFAULT
            board.assume(f"dielectric_thickness[{L.name}]", each, "m",
                         f"{reason}; board thickness minus copper split equally over {len(missing)} dielectric layer(s)")
    for L in diel:
        if L.er is None:
            L.er = DEFAULT_ER
            L.sources["er"] = SOURCE_DEFAULT
            board.assume(f"er[{L.name}]", DEFAULT_ER, "", f"{reason}; report default FR-4 relative permittivity εr 4.4")
        if L.loss_tangent is None:
            L.loss_tangent = DEFAULT_TAN_D
            L.sources["loss_tangent"] = SOURCE_DEFAULT
            board.assume(f"loss_tangent[{L.name}]", DEFAULT_TAN_D, "",
                         f"{reason}; report default FR-4 loss tangent tan δ 0.02")
        if not L.material:
            L.material = DEFAULT_MATERIAL
            L.sources["material"] = SOURCE_DEFAULT
        # overall source of the layer: the weakest of its value sources
        vals = [L.sources.get(k, L.source) for k in ("thickness_m", "er", "loss_tangent")]
        L.source = SOURCE_DEFAULT if SOURCE_DEFAULT in vals else (SOURCE_USER if SOURCE_USER in vals else SOURCE_FILE)
    for L in copper:
        vals = [L.sources.get("thickness_m", L.source)]
        L.source = vals[0]

    # consistency: sum of layers vs board thickness
    total = sum(L.thickness_m or 0.0 for L in board.stackup if L.type in ("copper", "dielectric", "mask"))
    if board.thickness_m and abs(total - board.thickness_m) > 0.1 * board.thickness_m:
        board.warn(f"stackup layers add up to {total * 1e3:.3f} mm but the board thickness is "
                   f"{board.thickness_m * 1e3:.3f} mm; the layer values are used for the field solvers")


# ---------------------------------------------------------------------------------------------
# CAD-tool default stackups
# ---------------------------------------------------------------------------------------------
KICAD_DEFAULT_ER = 4.5
KICAD_DEFAULT_TAN_D = 0.02
KICAD_DEFAULT_COPPER_M = 35e-6
KICAD_DEFAULT_MASK_M = 10e-6
_TOL_M = 1e-6


def is_kicad_generated(board: Board) -> bool:
    gen = f"{board.source.format} {board.source.generator}".lower()
    return "kicad" in gen or "pcbnew" in gen


def flag_cad_default_stackup(board: Board) -> bool:
    """Flag a stackup that was read from the file but is exactly KiCad's built-in default.

    KiCad writes its default stackup (εr 4.5, tan δ 0.02, 35 µm copper, the board thickness minus
    copper and 10 µm masks split equally over the dielectrics) into every export (.kicad_pcb
    stackup block, IPC-2581, .gbrjob) even when the designer never edited it. Those values stay
    tagged ``file`` but each one is listed as a low-confidence assumption (category ``cad_default``)
    and a warning is added, so the user knows to confirm them with a ``stackup.yaml``.
    Returns True when the stackup was flagged.
    """
    if not is_kicad_generated(board):
        return False
    diel = [L for L in board.stackup if L.type == "dielectric"]
    copper = [L for L in board.stackup if L.type == "copper"]
    if not diel or not copper:
        return False
    file_vals = []  # (field, value, unit) read from the file
    for L in diel:
        th_src = L.sources.get("thickness_m", L.source)
        if th_src != SOURCE_FILE or L.thickness_m is None:
            return False  # no file thicknesses: nothing to judge (or the user / defaults already rule)
        file_vals.append((f"dielectric_thickness[{L.name}]", L.thickness_m, "m"))
        if L.sources.get("er") == SOURCE_FILE:
            if L.er is None or abs(L.er - KICAD_DEFAULT_ER) > 1e-9:
                return False
            file_vals.append((f"er[{L.name}]", L.er, ""))
        if L.sources.get("loss_tangent") == SOURCE_FILE:
            if L.loss_tangent is None or abs(L.loss_tangent - KICAD_DEFAULT_TAN_D) > 1e-9:
                return False
            file_vals.append((f"loss_tangent[{L.name}]", L.loss_tangent, ""))
    if any(L.sources.get(k) == SOURCE_USER for L in diel + copper for k in ("thickness_m", "er", "loss_tangent")):
        return False  # the user has (partly) specified the stackup: trust the mix
    if any(L.thickness_m is None or abs(L.thickness_m - KICAD_DEFAULT_COPPER_M) > _TOL_M for L in copper):
        return False
    th = [L.thickness_m for L in diel]
    if max(th) - min(th) > _TOL_M:
        return False
    total = board.thickness_m
    if total:
        masks = sum(L.thickness_m or KICAD_DEFAULT_MASK_M for L in board.stackup if L.type == "mask") or 2 * KICAD_DEFAULT_MASK_M
        split = (total - sum(L.thickness_m for L in copper) - masks) / len(diel)
        if abs(split - th[0]) > _TOL_M:
            return False
    what = ", ".join([*(["εr 4.5"] if any(f.startswith("er[") for f, _, _ in file_vals) else []),
                      *(["tan δ 0.02"] if any(f.startswith("loss_tangent[") for f, _, _ in file_vals) else []),
                      "35 µm copper", "dielectrics split equally"])
    reason = (f"read from the file, but the file's stackup equals KiCad's built-in default ({what}); it is "
              "probably the CAD tool's default, not designer data - confirm with a stackup.yaml")
    for f, v, u in file_vals:
        board.assume(f, v, u, reason, category="cad_default")
    board.warn(f"stackup values in the file are KiCad's built-in default ({what}), not necessarily the designer's: "
               "they are used as read but listed as low-confidence assumptions; give the fabricator's stackup "
               "with --stackup stackup.yaml")
    board.meta["stackup_confidence"] = "cad_default"
    return True


# ---------------------------------------------------------------------------------------------
# .gbrjob (Gerber job file, JSON)
# ---------------------------------------------------------------------------------------------
def _num(d: dict, *keys: str) -> float | None:
    for k in keys:
        v = d.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
        if isinstance(v, str):
            try:
                return float(v)
            except ValueError:
                pass
    return None


def read_gbrjob(path: str | Path) -> dict[str, Any]:
    """Parse a Gerber job file. Returns ``{"thickness_m", "layers": [StackupLayer...], "n_copper"}``."""
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
    except json.JSONDecodeError as e:
        from ..errors import BoardParseError
        raise BoardParseError(p, f"invalid JSON in Gerber job file: {e.msg}", line=e.lineno, column=e.colno) from None
    gen = data.get("GeneralSpecs", {}) or {}
    thickness = _num(gen, "BoardThickness")
    layers: list[StackupLayer] = []
    for item in data.get("MaterialStackup", []) or []:
        t = str(item.get("Type", "")).lower()
        th = _num(item, "Thickness")
        th = th * 1e-3 if th is not None else None
        name = str(item.get("Name", "")) or t
        if t == "copper":
            L = StackupLayer(name, "copper", thickness_m=th, source=SOURCE_FILE)
            L.sources = {"thickness_m": SOURCE_FILE if th is not None else SOURCE_DEFAULT}
            if th is None:
                L.thickness_m = None
            layers.append(L)
        elif t == "dielectric":
            er = _num(item, "DielectricConstant", "Er", "Permittivity")
            tand = _num(item, "LossTangent", "DissipationFactor", "Df")
            L = StackupLayer(name, "dielectric", thickness_m=th, er=er, loss_tangent=tand,
                             material=item.get("Material") or None, source=SOURCE_FILE,
                             subtype=str(item.get("Name", "")) or None)
            L.sources = {k: SOURCE_FILE for k, v in (("thickness_m", th), ("er", er), ("loss_tangent", tand)) if v is not None}
            layers.append(L)
        elif t in ("soldermask", "solder_mask", "mask"):
            er = _num(item, "DielectricConstant")
            layers.append(StackupLayer(name, "mask", thickness_m=th, er=er, material=item.get("Material"),
                                       source=SOURCE_FILE))
    n_cu = _num(gen, "LayerNumber")
    project = ((gen.get("ProjectId") or {}).get("Name")) if isinstance(gen.get("ProjectId"), dict) else None
    return {"thickness_m": thickness * 1e-3 if thickness else None, "layers": layers, "project": project,
            "n_copper": int(n_cu) if n_cu else None, "files": data.get("FilesAttributes", [])}


def apply_file_stackup(board: Board, layers: list[StackupLayer], thickness_m: float | None, origin: str) -> None:
    """Install a stackup read from the input (KiCad block, gbrjob, ODB++/IPC-2581); copper entries are
    matched to the board's copper layers in top-to-bottom order."""
    copper = [L for L in layers if L.type == "copper"]
    if copper and len(copper) != len(board.copper_layers):
        board.warn(f"{origin}: stackup lists {len(copper)} copper layers but the board has "
                   f"{len(board.copper_layers)}; the stackup is ignored")
        return
    for L in layers:
        if L.thickness_m is None:
            L.sources.setdefault("thickness_m", SOURCE_DEFAULT)
    for cl, sl in zip(board.copper_layers, copper):
        sl.name = cl.name
    board.stackup = layers
    if thickness_m:
        board.thickness_m = thickness_m
        board.thickness_source = SOURCE_FILE


# ---------------------------------------------------------------------------------------------
# user stackup.yaml
# ---------------------------------------------------------------------------------------------
_TYPES = {"copper": "copper", "dielectric": "dielectric", "core": "dielectric", "prepreg": "dielectric",
          "mask": "mask", "soldermask": "mask", "solder_mask": "mask"}


def _yaml_float(path: Path, i: int, key: str, v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        raise InputFileError(path, f"layers[{i}].{key}: {v!r} is not a number",
                             "use SI units, e.g. thickness_m: 35e-6") from None


def read_stackup_yaml(path: str | Path) -> dict[str, Any]:
    """Read a user ``stackup.yaml`` (docs/design/interfaces.md section 3)."""
    import yaml

    p = Path(path)
    if not p.exists():
        raise InputFileError(p, "stackup file not found")
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        from ..errors import BoardParseError
        raise BoardParseError(p, f"invalid YAML: {getattr(e, 'problem', e)}",
                              line=mark.line + 1 if mark else None, column=mark.column + 1 if mark else None) from None
    if not isinstance(data, dict) or not isinstance(data.get("layers"), list):
        raise InputFileError(p, "expected a mapping with a 'layers:' list (top to bottom)",
                             "see docs/design/interfaces.md section 3")
    layers: list[StackupLayer] = []
    for i, item in enumerate(data["layers"]):
        if not isinstance(item, dict):
            raise InputFileError(p, f"layers[{i}] is not a mapping")
        t = _TYPES.get(str(item.get("type", "")).lower())
        if t is None:
            raise InputFileError(p, f"layers[{i}].type {item.get('type')!r} is not copper, dielectric or mask")
        L = StackupLayer(str(item.get("name", f"{t}{i}")), t,
                         thickness_m=_yaml_float(p, i, "thickness_m", item.get("thickness_m")),
                         er=_yaml_float(p, i, "er", item.get("er")),
                         loss_tangent=_yaml_float(p, i, "loss_tangent", item.get("loss_tangent")),
                         material=item.get("material"), source=SOURCE_USER)
        L.sources = {k: SOURCE_USER for k in ("thickness_m", "er", "loss_tangent")
                     if getattr(L, k) is not None}
        if t == "copper" and item.get("copper_weight_oz") is not None and L.thickness_m is None:
            L.copper_weight_oz = _yaml_float(p, i, "copper_weight_oz", item.get("copper_weight_oz"))
            L.thickness_m = L.copper_weight_oz * OZ_M
            L.sources["thickness_m"] = SOURCE_USER
        layers.append(L)
    th = data.get("board_thickness_m")
    return {"thickness_m": _yaml_float(p, -1, "board_thickness_m", th) if th is not None else None, "layers": layers}


def apply_user_stackup(board: Board, path: str | Path) -> None:
    """Override the board's stackup with a user ``stackup.yaml``; every value it gives gets
    ``source: user``, values it omits keep their file/default source."""
    spec = read_stackup_yaml(path)
    user = spec["layers"]
    ucu = [L for L in user if L.type == "copper"]
    if len(ucu) != len(board.copper_layers):
        raise InputFileError(path, f"lists {len(ucu)} copper layers but the board has {len(board.copper_layers)} "
                             f"({', '.join(board.copper_layer_names)})", "give one copper entry per copper layer, top to bottom")
    old = board.stackup
    old_cu = [L for L in old if L.type == "copper"]
    old_di = [L for L in old if L.type == "dielectric"]
    udi = [L for L in user if L.type == "dielectric"]
    # merge per position: user value wins, else keep the old value (and its source)
    for cl, u, o in zip(board.copper_layers, ucu, old_cu + [None] * len(ucu)):
        if u.name != cl.name:
            board.warn(f"stackup.yaml copper layer '{u.name}' mapped to board layer '{cl.name}' by position")
        u.name = cl.name
        if u.thickness_m is None and o is not None:
            u.thickness_m = o.thickness_m
            u.sources["thickness_m"] = o.sources.get("thickness_m", o.source)
        u.copper_weight_oz = copper_weight_oz(u.thickness_m)
    for i, u in enumerate(udi):
        o = old_di[i] if i < len(old_di) else None
        if o is not None:
            for k in ("thickness_m", "er", "loss_tangent", "material"):
                if getattr(u, k) is None and getattr(o, k) is not None:
                    setattr(u, k, getattr(o, k))
                    u.sources[k] = o.sources.get(k, o.source)
    # drop assumptions that the user file now answers
    answered = set()
    for u in ucu:
        if "thickness_m" in u.sources and u.sources["thickness_m"] == SOURCE_USER:
            answered.add(f"copper_thickness[{u.name}]")
    for o, u in zip(old_di, udi):
        for k, f in (("thickness_m", "dielectric_thickness"), ("er", "er"), ("loss_tangent", "loss_tangent")):
            if u.sources.get(k) == SOURCE_USER:
                answered.add(f"{f}[{o.name}]")
    board.stackup = user
    if spec["thickness_m"]:
        board.thickness_m = spec["thickness_m"]
        board.thickness_source = SOURCE_USER
        answered.add("board_thickness")
    board.assumptions = [a for a in board.assumptions if a.field not in answered]
    board.meta["stackup_file"] = str(path)
