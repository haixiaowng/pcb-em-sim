"""ODB++ importer (own parser): a directory or ``.tgz``/``.tar``/``.zip`` holding an ODB++ job.

Read: ``matrix/matrix`` (layer order and types), ``steps/<step>/layers/<layer>/features`` (pads,
lines, arcs, surfaces with polarity; standard and user symbols), ``steps/<step>/profile`` (outline),
drill layers (+ ``tools``), ``steps/<step>/eda/data`` (nets: ``NET`` / ``SNT`` / ``FID`` records,
vias), ``comp_+_top`` / ``comp_+_bot`` ``components`` (reference designators, values, pins), and the
optional stackup values in the board layers' ``attrlist`` files (thickness, dielectric constant, loss
tangent; several common attribute spellings). The layer order and the dielectric rows (core/prepreg)
always come from ``matrix/matrix``.

``matrix/stackup.xml`` (the optional ODB++ 8 stackup file) is not read: no exporter available to us
writes it (KiCad 9.0.9 writes neither it nor any stackup attributes - every ``attrlist`` is empty), so
its schema cannot be verified here. Without values a warning says so and the report defaults are used
and flagged as assumptions.

ODB++ is y-up with clockwise angles; the model is KiCad's y-down frame with counter-clockwise
angles, so ``y_model = -y_odb`` and ``rotation_model = -rotation_odb``.
"""
from __future__ import annotations

import math
import re
import shutil
import tempfile
from collections import defaultdict
from pathlib import Path

import shapely
import shapely.affinity
from shapely.geometry import Polygon, box

from ..errors import BoardParseError, InputFileError
from . import geometry as G
from .model import (SOURCE_FILE, Board, CopperLayer, CopperShape, Footprint, Hole, Net, OutlineSegment, Pad,
                    SourceInfo, StackupLayer, Via)

COPPER_TYPES = {"SIGNAL", "POWER_GROUND", "MIXED"}
_FLIP = [1.0, 0.0, 0.0, -1.0, 0.0, 0.0]
_NUM = r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?"


def _flip(g):
    return shapely.affinity.affine_transform(g, _FLIP)


# ---------------------------------------------------------------------------------------------
# small file readers
# ---------------------------------------------------------------------------------------------
def _read_text(p: Path) -> str:
    # ODB++ files may be compressed individually (.Z is rare; KiCad writes plain text)
    return p.read_text(encoding="utf-8", errors="replace")


def _parse_blocks(text: str) -> list[tuple[str, dict[str, str]]]:
    """``NAME { KEY=VALUE ... }`` blocks of ``matrix/matrix`` and ``tools``."""
    out = []
    for m in re.finditer(r"(\w+)\s*\{(.*?)\}", text, re.S):
        d = {}
        for line in m.group(2).splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                d[k.strip().upper()] = v.strip()
        out.append((m.group(1).upper(), d))
    return out


def _attrlist(p: Path) -> dict[str, str]:
    d = {}
    if p.exists():
        for line in _read_text(p).splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                d[k.strip().lower()] = v.strip()
    return d


# ---------------------------------------------------------------------------------------------
# symbols
# ---------------------------------------------------------------------------------------------
class _Symbols:
    """Standard ODB++ symbols (dimensions in µm for metric, mil for imperial files) and user symbols."""

    def __init__(self, root: Path):
        self.root = root
        self.cache: dict[tuple[str, float], object] = {}
        self.unknown: set[str] = set()

    def geom(self, name: str, dim_scale: float):
        key = (name, dim_scale)
        if key not in self.cache:
            self.cache[key] = self._make(name, dim_scale)
        return self.cache[key]

    def width(self, name: str, dim_scale: float) -> float:
        m = re.fullmatch(r"(?:r|s)(" + _NUM + ")", name)
        if m:
            return float(m.group(1)) * dim_scale
        g = self.geom(name, dim_scale)
        if g is None or g.is_empty:
            return 0.0
        x0, y0, x1, y1 = g.bounds
        return min(x1 - x0, y1 - y0)

    def _make(self, name: str, s: float):
        n = name.lower()
        f = lambda m, i: float(m.group(i)) * s  # noqa: E731
        if m := re.fullmatch(r"r(" + _NUM + ")", n):
            return G.circle_polygon((0.0, 0.0), f(m, 1) / 2)
        if m := re.fullmatch(r"s(" + _NUM + ")", n):
            a = f(m, 1)
            return box(-a / 2, -a / 2, a / 2, a / 2)
        if m := re.fullmatch(r"rect(" + _NUM + ")x(" + _NUM + r")(?:xr(" + _NUM + r")(\d*))?(?:xc(" + _NUM + r")(\d*))?", n):
            w, h = f(m, 1), f(m, 2)
            if m.group(3):
                return G.rounded_rect(w, h, f(m, 3))
            if m.group(5):
                corners = {"1": "top_right", "2": "top_left", "3": "bottom_left", "4": "bottom_right"}
                sel = {corners[c] for c in (m.group(6) or "1234") if c in corners}
                g = G.chamfered_rect(w, h, f(m, 5) / min(w, h), sel)
                return _flip(g)  # chamfer corner names are y-up in ODB++
            return box(-w / 2, -h / 2, w / 2, h / 2)
        if m := re.fullmatch(r"oval(" + _NUM + ")x(" + _NUM + ")", n):
            return G.oval(f(m, 1), f(m, 2))
        if m := re.fullmatch(r"di(" + _NUM + ")x(" + _NUM + ")", n):
            w, h = f(m, 1), f(m, 2)
            return Polygon([(-w / 2, 0), (0, h / 2), (w / 2, 0), (0, -h / 2)])
        if m := re.fullmatch(r"oct(" + _NUM + ")x(" + _NUM + ")x(" + _NUM + ")", n):
            w, h, c = f(m, 1), f(m, 2), f(m, 3)
            return Polygon([(-w / 2 + c, -h / 2), (w / 2 - c, -h / 2), (w / 2, -h / 2 + c), (w / 2, h / 2 - c),
                            (w / 2 - c, h / 2), (-w / 2 + c, h / 2), (-w / 2, h / 2 - c), (-w / 2, -h / 2 + c)])
        if m := re.fullmatch(r"donut_r(" + _NUM + ")x(" + _NUM + ")", n):
            return G.circle_polygon((0, 0), f(m, 1) / 2).difference(G.circle_polygon((0, 0), f(m, 2) / 2))
        if m := re.fullmatch(r"donut_s(" + _NUM + ")x(" + _NUM + ")", n):
            a, b = f(m, 1), f(m, 2)
            return box(-a / 2, -a / 2, a / 2, a / 2).difference(box(-b / 2, -b / 2, b / 2, b / 2))
        if m := re.fullmatch(r"donut_rc(" + _NUM + ")x(" + _NUM + ")x(" + _NUM + r")(?:xr(" + _NUM + r")\d*)?", n):
            w, h, lw = f(m, 1), f(m, 2), f(m, 3)
            r = f(m, 4) if m.group(4) else 0.0
            outer = G.rounded_rect(w, h, r)
            inner = G.rounded_rect(max(w - 2 * lw, 0), max(h - 2 * lw, 0), max(r - lw, 0))
            return outer.difference(inner)
        if m := re.fullmatch(r"el(" + _NUM + ")x(" + _NUM + ")", n):
            c = G.circle_polygon((0, 0), 0.5)
            return shapely.affinity.scale(c, f(m, 1), f(m, 2), origin=(0, 0))
        user = self.root / "symbols" / name / "features"
        if not user.exists():
            user = self.root / "symbols" / n / "features"
        if user.exists():
            feats = _read_features(user, self, layer_name=f"symbol {name}")
            parts = [g for (dark, g, _a, _k) in feats.items if dark and g is not None]
            return shapely.union_all(parts) if parts else None
        self.unknown.add(name)
        return None


# ---------------------------------------------------------------------------------------------
# features files
# ---------------------------------------------------------------------------------------------
class _Features:
    def __init__(self):
        self.items: list[tuple[bool, object, dict, str]] = []  # (dark, geom y-up m, attrs, kind) per feature index
        self.attr_names: dict[str, str] = {}
        self.attr_texts: dict[str, str] = {}


def _orient(toks: list[str], i: int) -> tuple[float, bool]:
    """ODB++ orient_def at toks[i] -> (clockwise angle deg, mirrored)."""
    if i >= len(toks):
        return 0.0, False
    try:
        od = int(float(toks[i]))
    except ValueError:
        return 0.0, False
    if od in (8, 9):
        ang = float(toks[i + 1]) if i + 1 < len(toks) else 0.0
        return ang, od == 9
    return (od % 4) * 90.0, od >= 4


def _attrs(tail: str, F: _Features) -> dict:
    d = {}
    for part in tail.split(","):
        part = part.strip()
        if not part:
            continue
        k, _, v = part.partition("=")
        name = F.attr_names.get(k.strip(), k.strip())
        d[name] = F.attr_texts.get(v.strip(), v.strip()) if v else True
    return d


def _read_features(path: Path, syms: _Symbols, layer_name: str = "") -> _Features:
    F = _Features()
    units_mm = True
    sym_names: dict[str, tuple[str, float | None]] = {}
    surface: list | None = None
    s_dark, s_attrs = True, {}
    contour: list | None = None
    contours: list[tuple[bool, list]] = []
    lines = _read_text(path).splitlines()

    def coord_scale():
        return 1e-3 if units_mm else 25.4e-3

    def dim_scale(sym_units):
        if sym_units == "M":
            return 1e-6
        if sym_units == "I":
            return 25.4e-6
        return 1e-6 if units_mm else 25.4e-6

    for ln, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            head, _, tail = line.partition(";")
            toks = head.split()
            t0 = toks[0]
            if t0.startswith("UNITS="):
                units_mm = t0.split("=", 1)[1].upper().startswith("MM")
                continue
            if t0 == "U":
                units_mm = toks[1].upper().startswith("MM")
                continue
            if t0.startswith("$"):
                sym_names[t0[1:]] = (toks[1], dim_scale(toks[2].upper()) if len(toks) > 2 else None)
                continue
            if t0.startswith("@"):
                F.attr_names[t0[1:]] = toks[1] if len(toks) > 1 else ""
                continue
            if t0.startswith("&"):
                F.attr_texts[t0[1:]] = line.split(None, 1)[1] if len(line.split(None, 1)) > 1 else ""
                continue
            if t0 == "F":
                continue
            cs = coord_scale()
            if surface is not None:
                if t0 == "OB":
                    contour = [(float(toks[1]) * cs, float(toks[2]) * cs)]
                    contours.append((toks[3].upper() == "I" if len(toks) > 3 else True, contour))
                elif t0 == "OS" and contour is not None:
                    contour.append((float(toks[1]) * cs, float(toks[2]) * cs))
                elif t0 == "OC" and contour is not None:
                    xe, ye, xc, yc = (float(v) * cs for v in toks[1:5])
                    cw = toks[5].upper() == "Y" if len(toks) > 5 else True
                    contour.extend(_arc(contour[-1], (xe, ye), (xc, yc), cw)[1:])
                elif t0 == "OE":
                    contour = None
                elif t0 == "SE":
                    g = _surface_geom(contours)
                    F.items.append((s_dark, g, s_attrs, "S"))
                    surface = None
                continue
            if t0 == "S":
                surface = []
                contours = []
                s_dark = toks[1].upper() != "N"
                s_attrs = _attrs(tail, F)
                continue
            if t0 == "P":
                k = 3
                if toks[3] == "-1":  # resized symbol: -1 sym resize
                    sym, _resize = toks[4], toks[5]
                    k = 5
                else:
                    sym = toks[3]
                x, y = float(toks[1]) * cs, float(toks[2]) * cs
                dark = toks[k + 1].upper() != "N"
                ang, mirror = _orient(toks, k + 3)
                name, ds = sym_names.get(sym, (sym, None))
                g = syms.geom(name, ds or dim_scale(None))
                if g is not None:
                    if mirror:
                        g = shapely.affinity.scale(g, -1, 1, origin=(0, 0))
                    if ang:
                        g = shapely.affinity.rotate(g, -ang, origin=(0, 0))  # clockwise
                    g = shapely.affinity.translate(g, x, y)
                F.items.append((dark, g, _attrs(tail, F), "P"))
                continue
            if t0 == "L":
                xs, ys, xe, ye = (float(v) * cs for v in toks[1:5])
                name, ds = sym_names.get(toks[5], (toks[5], None))
                w = syms.width(name, ds or dim_scale(None))
                dark = toks[6].upper() != "N"
                F.items.append((dark, G.stroke([(xs, ys), (xe, ye)], w), _attrs(tail, F), "L"))
                continue
            if t0 == "A":
                xs, ys, xe, ye, xc, yc = (float(v) * cs for v in toks[1:7])
                name, ds = sym_names.get(toks[7], (toks[7], None))
                w = syms.width(name, ds or dim_scale(None))
                dark = toks[8].upper() != "N"
                cw = toks[10].upper() == "Y" if len(toks) > 10 else True
                F.items.append((dark, G.stroke(_arc((xs, ys), (xe, ye), (xc, yc), cw), w), _attrs(tail, F), "A"))
                continue
            if t0 in ("T", "B"):  # text / barcode: kept for feature numbering, no copper geometry
                F.items.append((True, None, _attrs(tail, F), t0))
                continue
        except (ValueError, IndexError) as e:
            raise BoardParseError(path, f"malformed ODB++ feature record ({e}) in {layer_name or path.parent.name}",
                                  line=ln, token=line[:40]) from None
    return F


def _arc(p0, p1, c, cw: bool):
    r = math.dist(c, p0)
    a0 = math.atan2(p0[1] - c[1], p0[0] - c[0])
    a1 = math.atan2(p1[1] - c[1], p1[0] - c[0])
    sweep = -((a0 - a1) % (2 * math.pi)) if cw else (a1 - a0) % (2 * math.pi)
    if abs(sweep) < 1e-12:
        sweep = -2 * math.pi if cw else 2 * math.pi
    pts = G.arc_points(c, r, a0, sweep)
    pts[0], pts[-1] = tuple(p0), tuple(p1)
    return pts


def _surface_geom(contours):
    g = Polygon()
    islands = [G.polygon_from_ring(c) for isl, c in contours if isl and len(c) >= 3]
    holes = [G.polygon_from_ring(c) for isl, c in contours if not isl and len(c) >= 3]
    if islands:
        g = shapely.union_all(islands)
    if holes:
        g = g.difference(shapely.union_all(holes))
    return g


# ---------------------------------------------------------------------------------------------
# reader
# ---------------------------------------------------------------------------------------------
def _find_root(p: Path) -> Path:
    if (p / "matrix" / "matrix").exists():
        return p
    for c in sorted(p.rglob("matrix")):
        if (c / "matrix").is_file():
            return c.parent
    raise InputFileError(p, "no ODB++ matrix/matrix file found", "expected an ODB++ job folder or .tgz")


def _display_name(odb_name: str) -> str:
    m = re.fullmatch(r"(F|B)\.CU", odb_name, re.I)
    if m:
        return f"{m.group(1).upper()}.Cu"
    m = re.fullmatch(r"IN(\d+)\.CU", odb_name, re.I)
    if m:
        return f"In{m.group(1)}.Cu"
    return odb_name


def read_odbpp(path: str | Path) -> Board:
    """Import an ODB++ job (folder, .tgz/.tar or .zip)."""
    path = Path(path)
    tmp = None
    try:
        if path.is_file():
            from .safezip import extract_tar, extract_zip
            tmp = Path(tempfile.mkdtemp(prefix="pcbem_odb_"))
            (extract_zip if path.suffix.lower() == ".zip" else extract_tar)(path, tmp)
            root = _find_root(tmp)
        else:
            root = _find_root(path)
        board = _read(root, path)
    finally:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)
    return board


def _read(root: Path, orig: Path) -> Board:
    blocks = _parse_blocks(_read_text(root / "matrix" / "matrix"))
    steps = [d.get("NAME", "") for k, d in blocks if k == "STEP"]
    layers = sorted([d for k, d in blocks if k == "LAYER"], key=lambda d: int(float(d.get("ROW", "0") or 0)))
    step_dir = None
    for s in steps + [p.name for p in (root / "steps").iterdir() if p.is_dir()]:
        cand = root / "steps" / s.lower()
        if cand.exists():
            step_dir = cand
            break
    if step_dir is None:
        raise InputFileError(orig, "ODB++ job has no step folder under steps/")
    info = _attrlist(root / "misc" / "info")
    board = Board(SourceInfo(str(orig), "odbpp", f"{info.get('odb_version_major', '?')}.{info.get('odb_version_minor', '?')}",
                             info.get("save_app", info.get("odb_source", "")), [str(orig)]),
                  name=info.get("job_name", orig.stem.replace("_odb", "")))
    if board.name in ("job", ""):
        board.name = re.sub(r"(_odb\d*|\.tgz|\.tar\.gz)$", "", orig.name)
    syms = _Symbols(root)

    def ldir(name: str) -> Path:
        return step_dir / "layers" / name.lower()

    copper = [d for d in layers if d.get("TYPE", "").upper() in COPPER_TYPES and d.get("CONTEXT", "BOARD").upper() == "BOARD"]
    if not copper:
        raise InputFileError(orig, "ODB++ matrix lists no copper (SIGNAL/POWER_GROUND/MIXED) board layers")
    odb2name = {}
    for i, d in enumerate(copper):
        nm = _display_name(d["NAME"])
        odb2name[d["NAME"].lower()] = nm
        board.copper_layers.append(CopperLayer(nm, i, kind=d.get("TYPE", "").lower(), aliases=(d["NAME"],)))

    # ---- stackup (dielectric rows; values only if the exporter wrote them) --------------------
    st: list[StackupLayer] = []
    have_vals = False
    for d in layers:
        t = d.get("TYPE", "").upper()
        if d.get("CONTEXT", "BOARD").upper() != "BOARD":
            continue
        a = _attrlist(ldir(d["NAME"]) / "attrlist")
        th = _first_float(a, ("thickness", ".layer_thickness", ".copper_thickness", ".dielectric_thickness"))
        if t in COPPER_TYPES:
            L = StackupLayer(odb2name[d["NAME"].lower()], "copper", thickness_m=th * 1e-3 if th else None, source=SOURCE_FILE)
            if th:
                L.sources["thickness_m"] = SOURCE_FILE
                have_vals = True
            st.append(L)
        elif t == "DIELECTRIC":
            er = _first_float(a, (".dielectric_constant", "dielectric_constant", ".dk", "er"))
            tand = _first_float(a, (".loss_tangent", "loss_tangent", ".df"))
            L = StackupLayer(d["NAME"].lower(), "dielectric", thickness_m=th * 1e-3 if th else None, er=er,
                             loss_tangent=tand, subtype=d.get("DIELECTRIC_TYPE", "").lower() or None, source=SOURCE_FILE)
            L.sources = {k: SOURCE_FILE for k, v in (("thickness_m", th), ("er", er), ("loss_tangent", tand)) if v}
            have_vals = have_vals or bool(L.sources)
            st.append(L)
    if any(L.type == "dielectric" for L in st):
        from .stackup import apply_file_stackup
        apply_file_stackup(board, st, None, "ODB++ matrix")
    board.meta["stackup_reason"] = ("ODB++ job without stackup thickness/permittivity data" if not have_vals
                                    else "ODB++ stackup incomplete")
    if not have_vals:
        extra = " (matrix/stackup.xml is present but not read)" if (root / "matrix" / "stackup.xml").exists() else ""
        board.warn(f"ODB++ job carries no stackup values (layer attrlists have no thickness, permittivity or loss "
                   f"tangent){extra}: the layer order is used, values are report defaults; give the real stackup "
                   f"with --stackup stackup.yaml")

    # ---- copper features ---------------------------------------------------------------------
    feats: dict[str, _Features] = {}
    for d in copper:
        f = ldir(d["NAME"]) / "features"
        if f.exists():
            feats[d["NAME"].lower()] = _read_features(f, syms, d["NAME"])

    # ---- nets (eda/data) ----------------------------------------------------------------------
    net_of: dict[tuple[str, int], str] = {}
    net_names: list[str] = []
    via_blocks: list[list[tuple[str, int]]] = []
    pin_feats: dict[tuple[int, int, str], list[tuple[str, int]]] = defaultdict(list)  # (cmp, pin, side) -> fids
    eda = step_dir / "eda" / "data"
    if eda.exists():
        lyr: list[str] = []
        cur_net = ""
        cur_via: list | None = None
        cur_pin = None
        for raw in _read_text(eda).splitlines():
            t = raw.split(";")[0].split()
            if not t:
                continue
            if t[0] == "LYR":
                lyr = [x.lower() for x in t[1:]]
            elif t[0] == "NET":
                cur_net = t[1] if len(t) > 1 else ""
                if cur_net == "$NONE$":
                    cur_net = ""
                net_names.append(cur_net)
                cur_via, cur_pin = None, None
            elif t[0] == "SNT":
                cur_via, cur_pin = None, None
                if len(t) > 1 and t[1] == "VIA":
                    cur_via = []
                    via_blocks.append(cur_via)
                elif len(t) > 4 and t[1] == "TOP":
                    cur_pin = (int(t[3]), int(t[4]), t[2])
            elif t[0] == "FID" and len(t) >= 4:
                try:
                    ln = lyr[int(t[2])]
                    fi = int(t[3])
                except (ValueError, IndexError):
                    continue
                if cur_net:
                    net_of[(ln, fi)] = cur_net
                if cur_via is not None:
                    cur_via.append((ln, fi))
                if cur_pin is not None:
                    pin_feats[cur_pin].append((ln, fi))
    for n in net_names:
        if n and n not in board.nets:
            board.nets[n] = Net(len(board.nets) + 1, n)
    board.has_nets = bool(board.nets)

    for lname, F in feats.items():
        disp = odb2name[lname]
        for k, (dark, g, _a, _kind) in enumerate(F.items):
            if g is None or g.is_empty:
                continue
            board.shapes.append(CopperShape(disp, net_of.get((lname, k), ""), geom=_flip(g), dark=dark, origin="odbpp"))

    # ---- drills -------------------------------------------------------------------------------
    drill_feats: dict[str, _Features] = {}
    for d in layers:
        if d.get("TYPE", "").upper() != "DRILL":
            continue
        f = ldir(d["NAME"]) / "features"
        if not f.exists():
            continue
        F = _read_features(f, syms, d["NAME"])
        drill_feats[d["NAME"].lower()] = F
        tools = _parse_blocks(_read_text(ldir(d["NAME"]) / "tools")) if (ldir(d["NAME"]) / "tools").exists() else []
        types = {t.get("TYPE", "").upper() for k, t in tools if k == "TOOLS"}
        plated = not ("non" in d["NAME"].lower() or types == {"NON_PLATED"})
        for dark, g, _a, kind in F.items:
            if g is None or g.is_empty:
                continue
            g = _flip(g)
            x0, y0, x1, y1 = g.bounds
            w, h = x1 - x0, y1 - y0
            if kind == "P" and abs(w - h) < 1e-7:
                board.holes.append(Hole(((x0 + x1) / 2, (y0 + y1) / 2), w, plated))
            else:  # slot: oval pad or routed line
                d_ = min(w, h)
                if w >= h:
                    a, b = (x0 + d_ / 2, (y0 + y1) / 2), (x1 - d_ / 2, (y0 + y1) / 2)
                else:
                    a, b = ((x0 + x1) / 2, y0 + d_ / 2), ((x0 + x1) / 2, y1 - d_ / 2)
                board.holes.append(Hole(a, d_, plated, end=b))

    # ---- vias from eda/data ---------------------------------------------------------------------
    names = board.copper_layer_names
    for blk in via_blocks:
        cu_layers, pad_d, at, drill = [], 0.0, None, 0.0
        for ln, fi in blk:
            if ln in feats and fi < len(feats[ln].items):
                g = feats[ln].items[fi][1]
                if g is not None and not g.is_empty:
                    cu_layers.append(odb2name[ln])
                    x0, y0, x1, y1 = g.bounds
                    pad_d = max(pad_d, x1 - x0)
                    at = at or ((x0 + x1) / 2, -(y0 + y1) / 2)
            elif ln in drill_feats and fi < len(drill_feats[ln].items):
                g = drill_feats[ln].items[fi][1]
                if g is not None:
                    x0, y0, x1, y1 = g.bounds
                    drill = x1 - x0
                    at = ((x0 + x1) / 2, -(y0 + y1) / 2)
        if at is None:
            continue
        span = [n for n in names if n in cu_layers] or list(names)
        span = names[names.index(span[0]): names.index(span[-1]) + 1]
        net = next((net_of[k] for k in blk if k in net_of), "")
        board.vias.append(Via(at, pad_d or drill, drill or pad_d, span, net,
                              "through" if span[0] == names[0] and span[-1] == names[-1] else "blind"))

    # ---- components -----------------------------------------------------------------------------
    for side, lname in (("top", "comp_+_top"), ("bottom", "comp_+_bot")):
        f = ldir(lname) / "components"
        if f.exists():
            _read_components(f, board, side, pin_feats, feats, odb2name, net_names)

    # ---- outline (profile) ----------------------------------------------------------------------
    prof = step_dir / "profile"
    if prof.exists():
        P = _read_features(prof, syms, "profile")
        for dark, g, _a, _k in P.items:
            if g is None or g.is_empty:
                continue
            g = _flip(g)
            polys = list(g.geoms) if hasattr(g, "geoms") else [g]
            for p in polys:
                for ring in [p.exterior, *p.interiors]:
                    board.outline.append(OutlineSegment([(float(x), float(y)) for x, y in ring.coords], 0.0))
    else:
        board.warn("ODB++ step has no profile: the board size is taken from the copper")
    if syms.unknown:
        board.warn(f"ODB++ symbols not recognised (features skipped): {', '.join(sorted(syms.unknown)[:8])}")
    return board


def _first_float(d: dict, keys) -> float | None:
    for k in keys:
        if k in d:
            try:
                return float(re.findall(_NUM, d[k])[0])
            except (IndexError, ValueError):
                pass
    return None


def _read_components(path: Path, board: Board, side: str, pin_feats, feats, odb2name, net_names) -> None:
    cur: Footprint | None = None
    idx = -1
    side_c = "T" if side == "top" else "B"
    for raw in _read_text(path).splitlines():
        line = raw.strip()
        if line.startswith("CMP "):
            t = line.split(";")[0].split()
            # CMP <pkg_ref> <x> <y> <rot> <mirror> <comp_name> <part_name>
            try:
                idx = int(t[1]) if t[1].lstrip("-").isdigit() else idx + 1
                x, y, rot = float(t[2]) * 1e-3, float(t[3]) * 1e-3, float(t[4])
            except (ValueError, IndexError):
                raise BoardParseError(path, "malformed CMP record", token=line[:40]) from None
            ref = t[6] if len(t) > 6 else f"C{idx}"
            cur = Footprint(ref, t[7] if len(t) > 7 else "", (x, -y), (-rot) % 360.0, side, t[7] if len(t) > 7 else "")
            cur.meta_idx = idx  # type: ignore[attr-defined]
            board.footprints.append(cur)
        elif line.startswith("PRP ") and cur is not None:
            m = re.match(r"PRP\s+(\S+)\s+'(.*)'", line)
            if m and m.group(1).lower() == "value":
                cur.value = m.group(2)
        elif line.startswith("TOP ") and cur is not None:
            t = line.split(";")[0].split()
            # TOP <pin_num> <x> <y> <rot> <mirror> <net_num> <subnet_num> <toeprint_name>
            try:
                pin, px, py = int(t[1]), float(t[2]) * 1e-3, float(t[3]) * 1e-3
                net_i = int(t[6])
            except (ValueError, IndexError):
                continue
            name = t[8] if len(t) > 8 else str(pin)
            net = net_names[net_i] if 0 <= net_i < len(net_names) else ""
            fids = pin_feats.get((cur.meta_idx, pin, side_c), [])  # type: ignore[attr-defined]
            outline, lays = [], []
            for ln, fi in fids:
                if ln in feats and fi < len(feats[ln].items) and feats[ln].items[fi][1] is not None:
                    lays.append(odb2name[ln])
                    if not outline:
                        g = _flip(feats[ln].items[fi][1])
                        if g.geom_type == "Polygon":
                            outline = [(float(a), float(b)) for a, b in g.exterior.coords[:-1]]
            pad = Pad(cur.ref, name, "smd" if len(lays) <= 1 else "thru_hole", "feature", (px, -py), (0.0, 0.0),
                      (-float(t[4])) % 360.0 if len(t) > 4 else 0.0, sorted(set(lays), key=board.copper_layer_names.index),
                      net, outline=outline, copper_in_shapes=True)
            cur.pads.append(pad)
    for f in board.footprints:
        pts = [q for p in f.pads for q in (p.outline or [p.at])]
        if pts:
            xs, ys = [q[0] for q in pts], [q[1] for q in pts]
            f.bbox = (min(xs), min(ys), max(xs), max(ys))
