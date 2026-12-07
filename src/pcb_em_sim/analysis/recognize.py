"""Net and loop recognition: what on this board matters for which physics.

From the board model and the datasheet values (``pcbem.datasheet_values/1``) this module infers

- ground and power nets (name patterns, copper area, track width, connection to regulator / driver / FET pins),
- net voltages (explicit numbers in the name, name hints such as HV / BAT / PoE, datasheet input ranges,
  propagated through fuses, shunts, filter inductors and diodes),
- switching stages: discrete half bridges (two MOSFETs sharing a switch node with an inductor, gate driver
  from its datasheet pin map) and integrated buck regulators (datasheet VIN / SW / GND pins, or the board
  topology for a part without a datasheet),
- the hot loops of each stage (input capacitor - switches - ground return; gate-drive loops of the driver),
- source -> load paths with currents for the IR-drop analysis,
- high-voltage net pairs and their smallest gaps per layer for the clearance analysis,
- trace classes (layer, width) with their cross-section, edge times and electrical length.

Every inference is an assumption ``{"field", "value", "unit", "reason", "category"}``; datasheet values below
the confidence threshold are marked uncertain. Nothing here computes a field: the numbers come later from the
solvers.
"""
from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from typing import Any

C0 = 299_792_458.0

GROUND_RE = re.compile(r"(^|[/_\-.])(A|P|D|S|CAN_|SIG)?(GND|VSS|0V|GROUND|PGND|AGND|DGND)([/_\-.0-9]|$)", re.I)
POWER_NAME_RE = re.compile(r"(VCC|VDD|VIN|VOUT|VBUS|VBAT|BAT|PWR|POWER|HV|LOAD|SUPPLY|VSYS|VREF|VDDA|"
                           r"^[/]?\+|\d+V\d*|V\d+|POE|VPP|VLED)", re.I)
VOLT_RE = re.compile(r"(?<![A-Za-z0-9.])\+?(\d+)V(\d+)(?![0-9])|(?<![A-Za-z0-9.])\+?(\d+(?:\.\d+)?)V", re.I)
DIFF_RE = re.compile(r"(_[HLPN]$|[+-]$|_?D[PM]$|_DP|_DN|\bUSB_D|CAN_[HL]|TD[+-]|RD[+-]|_N$|_P$)", re.I)
# controlled-impedance interfaces recognised by net name: (pattern, interface, single|diff, target ohm, edge s,
# where the target / edge come from). Management / low-speed signals of the same blocks are excluded first.
NOT_INTERFACE_RE = re.compile(r"MDIO|MDC\b|MDC\(|_STB|CAN_(TX|RX)|CAN_PWR|CAN_GND|I2C|UART|U\dTXD|U\dRXD", re.I)
INTERFACES = [
    (re.compile(r"EMAC_(TXD\d|RXD\d|TX_EN|RX_CRS|CRS_DV|CLK)|RMII_(TXD|RXD|TX_EN|CRS|REF)|REF_CLK", re.I),
     "RMII", "single", 50.0, 2e-9, "RMII 50 MHz MAC-PHY bus: 50 ohm single-ended is the usual layout target; "
     "edge about 2 ns (typical RMII driver, not from a datasheet here)"),
    (re.compile(r"HS2_(CLK|CMD|DATA\d)|\bSD_(CLK|CMD|D\d)|SDIO", re.I),
     "SD / SDIO", "single", 50.0, 2e-9, "SD high-speed bus (up to 50 MHz): 50 ohm single-ended target; edge about "
     "2 ns (typical host driver)"),
    (re.compile(r"(^|/)(USB_?)?D[+-]$|USB_D[PMN]\b", re.I),
     "USB 2.0", "diff", 90.0, 4e-9, "USB 2.0: 90 ohm differential (USB 2.0 specification); full-speed edges 4-20 ns "
     "(spec minimum 4 ns used)"),
    (re.compile(r"(^|/)(TD|RD|TX|RX)[+-]$|MDI\d?[+-_]", re.I),
     "Ethernet MDI", "diff", 100.0, 3e-9, "10/100BASE-T MDI: 100 ohm differential (IEEE 802.3); 100BASE-TX edges "
     "3-5 ns (3 ns used)"),
    (re.compile(r"CAN_?[HL]$", re.I),
     "CAN bus", "diff", 120.0, 50e-9, "CAN bus: 120 ohm differential cable impedance (ISO 11898-2); transceiver "
     "edges are slew-limited, about 50 ns (typical)"),
]
PAIR_KEY_RE = re.compile(r"([+-]|_?[HLPNM])$", re.I)


def interface_of(net: str) -> dict | None:
    """The controlled-impedance interface a net belongs to (by name), or None."""
    base = net.rsplit("/", 1)[-1] if not net.endswith(("/D+", "/D-")) else net
    if NOT_INTERFACE_RE.search(net):
        return None
    for rx, name, kind, z, tr, why in INTERFACES:
        if rx.search(net) or rx.search(base):
            return {"interface": name, "kind": kind, "target_ohm": z, "t_rise_s": tr, "source": why}
    return None


def diff_pairs(nets) -> list[tuple[str, str, dict]]:
    """Differential pairs of recognised interfaces: two nets of the same interface whose names differ only in
    the polarity suffix (+/-, H/L, P/N)."""
    groups: dict[tuple, list[str]] = {}
    for n in nets:
        itf = interface_of(n)
        if itf and itf["kind"] == "diff":
            groups.setdefault((itf["interface"], PAIR_KEY_RE.sub("", n)), []).append(n)
    out = []
    for (name, _), ns in sorted(groups.items()):
        if len(ns) == 2:
            a, b = sorted(ns, key=lambda s: s[-1] in "-LlNnMm")
            out.append((a, b, interface_of(a)))
    return out


CONNECTOR_REF_RE = re.compile(r"^(J|P|X|CN|CON|BAT|PWR|USB|LAN|EXT|UEXT|TB)", re.I)
CONNECTOR_LIB_RE = re.compile(r"connector|terminal|mkds|barrel|usb|rj45|8p8c|jst|header|socket|molex|phoenix",
                              re.I)


def _ref_prefix(ref: str) -> str:
    m = re.match(r"[A-Za-z_\-]+", ref)
    return (m.group(0) if m else ref).upper()


def parse_ohms(value: str) -> float | None:
    """Resistance of a resistor value string: ``2m``, ``0R002``, ``10k``, ``4.7``, ``1R`` -> ohm (None if not a
    plain resistance)."""
    v = value.strip().replace("Ω", "").replace("ohm", "").replace("Ohm", "")
    m = re.match(r"^(\d+)([RrKkMm])(\d+)$", v)
    if m:
        mult = {"r": 1.0, "k": 1e3, "m": 1e-3}.get(m.group(2).lower(), 1.0)
        if m.group(2) == "M":
            mult = 1e6
        return float(f"{m.group(1)}.{m.group(3)}") * mult
    m = re.match(r"^(\d+(?:\.\d+)?)\s*([kKmMuµR]?)\b", v)
    if not m:
        return None
    mult = {"": 1.0, "R": 1.0, "k": 1e3, "K": 1e3, "M": 1e6, "m": 1e-3, "u": 1e-6, "µ": 1e-6}[m.group(2)]
    return float(m.group(1)) * mult


@dataclass
class NetInfo:
    name: str
    kind: str = "signal"                 # ground | power | switch | signal
    voltage_v: float | None = None
    voltage_reason: str = ""
    current_a: float | None = None
    current_reason: str = ""
    reasons: list[str] = field(default_factory=list)
    area_m2: float = 0.0
    max_track_w_m: float = 0.0
    track_length_m: float = 0.0
    layers: list[str] = field(default_factory=list)
    t_rise_s: float | None = None
    t_rise_source: str = ""
    ref_net: str | None = None           # floating net: its voltage is v_rel above ref_net (high-side drive)
    v_rel: float | None = None


@dataclass
class LoopSpec:
    name: str
    kind: str                            # commutation | gate_drive
    stage: str
    port: tuple[str, str, str]
    shorts: list[tuple[str, str, str]]
    description: str
    bbox_m: list[float]
    nets: list[str]
    current_a: float
    t_rise_s: float | None
    rail_v: float | None
    f_sw_hz: float | None


@dataclass
class Stage:
    id: str
    kind: str                            # half_bridge | integrated_buck
    controller: str | None               # ref of the driver / regulator IC
    part: str | None
    rail_net: str
    sw_net: str
    gnd_net: str
    out_net: str | None
    inductor: str | None
    switches: list[str]
    current_a: float
    current_source: str
    f_sw_hz: float | None
    f_sw_source: str
    t_rise_s: float | None
    t_rise_source: str
    loops: list[LoopSpec] = field(default_factory=list)
    drive_nets: dict = field(default_factory=dict)     # half bridge: {"high": [...], "low": [...], "VDD": net}


@dataclass
class IRPath:
    net: str
    source: tuple[str, str]
    sink: tuple[str, str]
    current_a: float
    rail_v: float | None
    stage: str | None
    reason: str
    role: str = "rail"


@dataclass
class GapSpec:
    net_a: str
    net_b: str
    layer: str
    outer: bool
    gap_m: float
    point_a: tuple[float, float]
    point_b: tuple[float, float]
    v_a: float
    v_b: float
    v_b_assumed: bool
    v_pair: float | None = None          # worst-case voltage across the gap (switch swing / floating drive)
    v_reason: str = ""

    @property
    def voltage(self) -> float:
        return self.v_pair if self.v_pair is not None else abs(self.v_a - self.v_b)

    @property
    def mid(self) -> tuple[float, float]:
        return ((self.point_a[0] + self.point_b[0]) / 2, (self.point_a[1] + self.point_b[1]) / 2)


@dataclass
class TraceClass:
    id: str
    layer: str
    outer: bool
    width_m: float
    thickness_m: float
    er: float
    h_m: float                           # microstrip: height above the plane; stripline: plane spacing b
    offset_m: float | None               # stripline: distance from the lower plane to the trace bottom
    kind: str                            # microstrip | stripline
    nets: list[str]
    length_m: float
    fast_nets: list[str]
    power_nets: list[str]
    t_rise_s: float | None
    plane_coverage: float | None
    example: tuple[float, float]         # a point on one of the class's tracks (finding location)
    critical_nets: list[str] = field(default_factory=list)
    net_lengths: dict = field(default_factory=dict)
    diff_pair_nets: list[str] = field(default_factory=list)
    assumed_edge_nets: list[str] = field(default_factory=list)


@dataclass
class Recognition:
    nets: dict[str, NetInfo]
    stages: list[Stage]
    loops: list[LoopSpec]
    ir_paths: list[IRPath]
    gaps: list[GapSpec]
    trace_classes: list[TraceClass]
    assumptions: list[dict]

    def to_dict(self) -> dict:
        return {"nets": {k: asdict(v) for k, v in self.nets.items() if v.kind != "signal" or v.t_rise_s},
                "stages": [asdict(s) for s in self.stages], "loops": [asdict(lp) for lp in self.loops],
                "ir_paths": [asdict(p) for p in self.ir_paths],
                "gaps": [dict(asdict(g), voltage=g.voltage) for g in self.gaps],
                "trace_classes": [asdict(t) for t in self.trace_classes]}


# ---------------------------------------------------------------------------------------------
# datasheet helpers
# ---------------------------------------------------------------------------------------------
class Datasheets:
    """Lookup of datasheet values per board reference (selected values, then explicit defaults)."""

    def __init__(self, doc: dict | None):
        self.doc = doc or {}
        self.threshold = float(self.doc.get("threshold") or 0.8)
        self.ref_part: dict[str, tuple[str, str]] = {}
        for m in ((self.doc.get("board") or {}).get("matched") or []):
            self.ref_part[m["ref"]] = (m.get("part"), m.get("file"))
        self.pins: dict[str, list[dict]] = {}
        for p in self.doc.get("board_pins") or []:
            self.pins.setdefault(p["ref"], []).append(p)
        self.no_ds = {p["ref"]: p for p in self.doc.get("parts_without_datasheet") or []}

    def part(self, ref: str) -> str | None:
        return (self.ref_part.get(ref) or (None, None))[0]

    def value(self, ref: str, parameter: str) -> tuple[float | None, dict]:
        """``(value, source)`` with source ``{kind: datasheet|default, file, page, confidence, status, text,
        uncertain}``."""
        part, file = self.ref_part.get(ref) or (None, None)
        if part is not None:
            for v in self.doc.get("values", []):
                if v.get("role") == "selected" and v.get("part") == part and v.get("parameter") == parameter:
                    unc = v.get("status") == "needs_review" or (v.get("confidence") or 0) < self.threshold
                    return float(v["value"]), {"kind": "datasheet", "file": v.get("file"), "page": v.get("page"),
                                               "confidence": v.get("confidence"), "status": v.get("status"),
                                               "text": v.get("text"), "uncertain": unc, "part": part}
        for d in self.doc.get("defaults", []):
            if d.get("parameter") == parameter and (d.get("ref") == ref or (part and d.get("part") == part)):
                return float(d["value"]), {"kind": "default", "file": d.get("file"), "reason": d.get("reason"),
                                           "uncertain": True, "part": d.get("part")}
        return None, {}

    def pin_names(self, ref: str) -> dict[str, dict]:
        """Datasheet pin name (upper case) -> board pin record of ``ref``."""
        return {p["name"].upper(): p for p in self.pins.get(ref, []) if p.get("name")}


def _src_text(src: dict) -> str:
    if not src:
        return "not stated"
    if src.get("kind") == "datasheet":
        u = " (uncertain: below the confidence threshold)" if src.get("uncertain") else ""
        return f"{src.get('file')} p.{src.get('page')}, confidence {src.get('confidence')}{u}"
    return f"default ({src.get('reason') or 'not in the datasheet'})"


# ---------------------------------------------------------------------------------------------
# recognition
# ---------------------------------------------------------------------------------------------
def _dist(a, b) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _two_pin(fp) -> list:
    pads = [p for p in fp.pads if p.net]
    nets = {p.net for p in pads}
    return pads if len(nets) == 2 else []


def is_connector(fp) -> bool:
    return bool(CONNECTOR_REF_RE.match(fp.ref)) or bool(CONNECTOR_LIB_RE.search(fp.lib_id or ""))


def is_power_connector_pad(fp, pad) -> bool:
    """Connector pads that can carry power current: drilled >= 1 mm or SMD pad area >= 4 mm^2."""
    if not is_connector(fp):
        return False
    if pad.drill and min(pad.drill) >= 0.95e-3:
        return True
    return pad.size[0] * pad.size[1] >= 4e-6


def is_ceramic(fp) -> bool:
    lib = (fp.lib_id or "").lower()
    return _ref_prefix(fp.ref) == "C" and not any(k in lib for k in ("cp_", "elec", "tantal", "radial", "polar"))


def recognize(board, ds_doc: dict | None, defaults: dict, *, profile: str = "smoke",
              net_voltage_overrides: dict | None = None) -> Recognition:
    """Infer the analysis targets of ``board`` (see the module docstring)."""
    ds = Datasheets(ds_doc)
    A: list[dict] = []

    def assume(field_: str, value: Any, unit: str, reason: str, category: str = "geometry", **extra) -> None:
        A.append({"field": field_, "value": value, "unit": unit, "reason": reason, "category": category, **extra})

    layers = board.copper_layer_names
    fps = {fp.ref: fp for fp in board.footprints}
    nets: dict[str, NetInfo] = {}
    geo = {L: board.net_geometry(L) for L in layers}
    for n in board.nets:
        ni = NetInfo(n)
        ni.area_m2 = sum(g.area for L in layers if (g := geo[L].get(n)) is not None)
        tr = board.tracks_of_net(n)
        ni.max_track_w_m = max((t.width for t in tr), default=0.0)
        ni.track_length_m = sum(_dist(t.start, t.end) if hasattr(t, "end") and not hasattr(t, "mid") else
                                sum(_dist(a, b) for a, b in zip(t.points, t.points[1:])) for t in tr)
        ni.layers = [L for L in layers if geo[L].get(n) is not None]
        nets[n] = ni

    # ---- ground ---------------------------------------------------------------------------------
    for ni in nets.values():
        if GROUND_RE.search(ni.name):
            ni.kind = "ground"
            ni.voltage_v = 0.0
            ni.voltage_reason = "ground net (name)"
            ni.reasons.append("name matches a ground pattern")
    gnd_main = max((ni for ni in nets.values() if ni.kind == "ground"), key=lambda x: x.area_m2, default=None)
    gnd = gnd_main.name if gnd_main else None

    pad_net = {(p.footprint, p.number): p.net for p in board.pads}

    # ---- switching stages -----------------------------------------------------------------------
    inductors = {r: fp for r, fp in fps.items() if _ref_prefix(r) == "L" and len(_two_pin(fp)) == 2}
    ind_nets = {}
    for r, fp in inductors.items():
        for p in fp.pads:
            if p.net:
                ind_nets.setdefault(p.net, []).append(r)
    fets = {r: fp for r, fp in fps.items() if _ref_prefix(r) in ("Q", "FET", "M", "T") and
            len({p.net for p in fp.pads if p.net}) == 3}
    stages: list[Stage] = []
    used_sw: set[str] = set()

    def caps_between(a: str, b: str) -> list:
        out = []
        for fp in fps.values():
            pp = _two_pin(fp)
            if _ref_prefix(fp.ref) == "C" and pp and {p.net for p in pp} == {a, b}:
                out.append(fp)
        return out

    def pad_of(fp, net):
        return next((p for p in fp.pads if p.net == net), None)

    i_stage = float(defaults.get("power_stage_current_a", 10.0))
    user_current = "power_stage_current_a" in defaults.get("_user_keys", ())
    # discrete half bridges
    for sw, lrefs in ind_nets.items():
        on_sw = [r for r, fp in fets.items() if any(p.net == sw for p in fp.pads)]
        if len(on_sw) < 2 or not gnd:
            continue
        hs = ls = None
        for r in on_sw:
            others = {p.net for p in fets[r].pads if p.net and p.net != sw}
            if gnd in others:
                ls = ls or r
            else:
                hs = hs or r
        if not (hs and ls):
            continue
        # rail pin of the high-side FET: the non-switch net with the larger copper area (the gate net is small)
        hs_nets = sorted({p.net for p in fets[hs].pads if p.net and p.net != sw}, key=lambda n: -nets[n].area_m2)
        rail, hs_gate = hs_nets[0], hs_nets[-1]
        ls_gate = next(p.net for p in fets[ls].pads if p.net and p.net not in (sw, gnd))
        hs_d, hs_s = pad_of(fets[hs], rail), pad_of(fets[hs], sw)
        ls_d, ls_s = pad_of(fets[ls], sw), pad_of(fets[ls], gnd)
        # driver: an IC with datasheet pins HO/HS/LO, else none
        drv = None
        for ref in ds.pins:
            names = ds.pin_names(ref)
            if "HO" in names and "LO" in names and names.get("HS", {}).get("net") == sw:
                drv = ref
        part = ds.part(drv) if drv else None
        fsw, fsrc = ds.value(drv, "f_sw") if drv else (None, {})
        tr, tsrc = ds.value(drv, "t_rise") if drv else (None, {})
        lref = lrefs[0]
        out_net = next((p.net for p in inductors[lref].pads if p.net and p.net != sw), None)
        sid = f"buck_{hs}_{ls}"
        i_st, i_src = i_stage, (f"default power_stage_current_a = {i_stage:g} A (no datasheet states the stage "
                                "current, no power fuse rating on the board)")
        fuse = None if user_current else _power_fuse(fps)
        if user_current:
            i_src = f"power_stage_current_a = {i_stage:g} A (user --thresholds file)"
        elif fuse:
            margin = float(defaults.get("fuse_derating", 1.25))
            i_st = fuse[0] / margin
            i_src = (f"board power fuse {fuse[1]} rated {fuse[0]:g} A / fuse_derating {margin:g} (a fuse is sized "
                     f"about {margin:g}x the rated continuous current) = {i_st:g} A")
        st = Stage(sid, "half_bridge", drv, part, rail, sw, gnd, out_net, lref, [hs, ls], i_st, i_src,
                   fsw, _src_text(fsrc), tr, _src_text(tsrc))
        if drv:
            nm = ds.pin_names(drv)
            hi = [n for n in {nm.get("HO", {}).get("net"), nm.get("HB", {}).get("net"), hs_gate} if n and n != sw]
            lo = [n for n in {nm.get("LO", {}).get("net"), ls_gate} if n and n != gnd]
            st.drive_nets = {"high": sorted(hi), "low": sorted(lo), "VDD": nm.get("VDD", {}).get("net")}
        assume(f"stage[{sid}]", f"half bridge {hs} (high side) / {ls} (low side), switch node {sw}, inductor "
               f"{lref}, driver {drv or 'unknown'}", "", f"{hs} and {ls} share net {sw}, which also connects "
               f"inductor {lref}; {ls} connects {gnd}; the {hs} pin with the larger copper ({rail}) is the "
               f"drain/rail, the small net ({hs_gate}) the gate" + (f"; {drv} ({part}) pins HO/HS/LO from its "
                                                                     "datasheet pin table" if drv else ""))
        assume(f"stage[{sid}].current", st.current_a, "A", st.current_source + "; override with "
               "power_stage_current_a in a --thresholds file (defaults:)", "geometry" if fuse else "datasheet",
               uncertain=not user_current)
        if fsw is not None:
            assume(f"stage[{sid}].f_sw", fsw, "Hz", f"{drv} ({part}): {_src_text(fsrc)}", "datasheet",
                   uncertain=bool(fsrc.get("uncertain")))
        if tr is not None:
            assume(f"stage[{sid}].t_rise", tr, "s", f"{drv} ({part}) output rise time: {_src_text(tsrc)}",
                   "datasheet", uncertain=bool(tsrc.get("uncertain")))
        # commutation loop: the ceramic capacitor between rail and ground closest to the two switches
        caps = [c for c in caps_between(rail, gnd)]
        cer = [c for c in caps if is_ceramic(c)] or caps
        if cer:
            def cost(c):
                return _dist(pad_of(c, rail).at, hs_d.at) + _dist(pad_of(c, gnd).at, ls_s.at)
            cap = min(cer, key=cost)
            port = (cap.ref, pad_of(cap, rail).number, pad_of(cap, gnd).number)
            shorts = [(hs, hs_d.number, hs_s.number), (ls, ls_d.number, ls_s.number)]
            pts = [pad_of(cap, rail).at, pad_of(cap, gnd).at, hs_d.at, hs_s.at, ls_d.at, ls_s.at]
            st.loops.append(LoopSpec(f"{sid}_commutation", "commutation", sid, port, shorts,
                                     f"input capacitor {cap.ref} ({cap.value}) -> {hs} -> {ls} -> {gnd} return",
                                     _bbox(pts), [rail, sw, gnd], st.current_a, tr, None, fsw))
            assume(f"loop[{sid}_commutation]", f"{cap.ref}:{port[1]}:{port[2]} + {hs}:{hs_d.number}:{hs_s.number}"
                   f" + {ls}:{ls_d.number}:{ls_s.number}", "",
                   f"{cap.ref} is the ceramic capacitor between {rail} and {gnd} closest to {hs} drain and {ls} "
                   f"source (of {len(caps)} capacitors on that rail); both switches modelled closed (shorts)")
        # gate-drive loops (full profile)
        if drv and profile == "full":
            names = ds.pin_names(drv)
            for side, fet, gate, src_net, opin, rpin in (("high", hs, hs_gate, sw, "HO", "HS"),
                                                         ("low", ls, ls_gate, gnd, "LO", "VSS")):
                if opin not in names or rpin not in names:
                    continue
                onet = names[opin]["net"]
                chain = []
                if onet != gate:
                    rs = [fp for fp in fps.values() if _ref_prefix(fp.ref) == "R" and (pp := _two_pin(fp))
                          and {p.net for p in pp} == {onet, gate}]
                    if not rs:
                        continue
                    r = rs[0]
                    chain.append((r.ref, pad_of(r, onet).number, pad_of(r, gate).number))
                gpad, spad = pad_of(fets[fet], gate), pad_of(fets[fet], src_net)
                chain.append((fet, gpad.number, spad.number))
                port = (drv, names[opin]["pin"], names[rpin]["pin"])
                pts = [board.pad(drv, port[1]).at, board.pad(drv, port[2]).at, gpad.at, spad.at]
                tr_ = tr
                ip, _ = ds.value(drv, "i_peak_source")
                st.loops.append(LoopSpec(f"{sid}_gate_{side}", "gate_drive", sid, port, chain,
                                         f"{drv} {opin} -> " + " -> ".join(c[0] for c in chain) + f" -> {rpin} return",
                                         _bbox(pts), [onet, gate, src_net], ip or 1.0, tr_, None, fsw))
        stages.append(st)
        used_sw.add(sw)
        nets[sw].kind = "switch"
        nets[sw].reasons.append(f"switch node of {sid}")

    # integrated buck regulators (datasheet pins VIN / SW / GND)
    for ref, pins in ds.pins.items():
        names = ds.pin_names(ref)
        if "SW" not in names or ref not in fps:
            continue
        swn = names["SW"].get("net")
        vin = next((names[k]["net"] for k in ("VIN", "PVIN", "VCC") if k in names), None)
        gp = next((names[k] for k in ("PGND", "GND", "VSS") if k in names), None)
        if not swn or not vin or not gp or swn in used_sw:
            continue
        stages.append(_integrated_stage(board, ds, fps, nets, ref, swn, vin, gp["net"], names["VIN"]["pin"]
                                        if "VIN" in names else None, gp["pin"], inductors, caps_between, pad_of,
                                        assume, "datasheet pin table"))
        used_sw.add(swn)
    # switching candidates without a datasheet: topology (pin on a net shared with an inductor)
    for ref, info in ds.no_ds.items():
        if not info.get("switching_candidate") or ref not in fps or not gnd:
            continue
        fp = fps[ref]
        swn = next((p.net for p in fp.pads if p.net in ind_nets and p.net not in used_sw and p.net != gnd), None)
        gpad = next((p for p in fp.pads if p.net == gnd), None)
        if not swn or gpad is None:
            continue
        cands = [p for p in fp.pads if p.net and p.net not in (swn, gnd) and caps_between(p.net, gnd)]
        if not cands:
            continue
        vpad = max(cands, key=lambda p: nets[p.net].area_m2 + 1e-3 * nets[p.net].max_track_w_m)
        stages.append(_integrated_stage(board, ds, fps, nets, ref, swn, vpad.net, gnd, vpad.number, gpad.number,
                                        inductors, caps_between, pad_of, assume,
                                        "board topology (no datasheet: VIN = the pin net with the most copper "
                                        "that has a capacitor to ground)"))
        used_sw.add(swn)

    # ---- power nets ------------------------------------------------------------------------------
    stage_nets = {}
    for st in stages:
        for n in (st.rail_net, st.sw_net, st.out_net):
            if n:
                stage_nets.setdefault(n, st)
    for ni in nets.values():
        if ni.kind != "signal":
            continue
        why = []
        if POWER_NAME_RE.search(ni.name) and not ni.name.startswith("Net-("):
            why.append("name matches a power-rail pattern")
        if ni.name in stage_nets:
            why.append(f"rail of switching stage {stage_nets[ni.name].id}")
        if ni.area_m2 > 100e-6:
            why.append(f"copper area {ni.area_m2 * 1e6:.0f} mm^2 (> 100 mm^2)")
        if ni.name in ind_nets:
            why.append("connects inductor " + ", ".join(ind_nets[ni.name]))
        if why and ni.max_track_w_m >= 0.5e-3:
            why.append(f"tracks up to {ni.max_track_w_m * 1e3:.2f} mm wide")
        if why:
            ni.kind = "power"
            ni.reasons += why

    # ---- voltages ---------------------------------------------------------------------------------
    _infer_voltages(board, ds, fps, nets, stages, defaults, assume, net_voltage_overrides or {})
    _drive_voltages(ds, nets, stages, defaults, assume, net_voltage_overrides or {})

    # ---- currents and IR-drop paths -------------------------------------------------------------
    paths = _ir_paths(board, ds, fps, nets, stages, gnd, assume, profile)

    # ---- edge times ---------------------------------------------------------------------------------
    t_logic = float(defaults.get("logic_edge_time_s", 2e-9))
    driven: dict[str, tuple[float, str]] = {}
    for st in stages:
        if st.t_rise_s:
            driven[st.sw_net] = (st.t_rise_s, f"{st.controller} switching edge ({st.t_rise_source})")
            if st.kind == "half_bridge" and st.controller:
                for pin in ("HO", "LO"):
                    n = ds.pin_names(st.controller).get(pin, {}).get("net")
                    if n:
                        driven[n] = (st.t_rise_s, f"{st.controller} {pin} output rise time ({st.t_rise_source})")
    n_logic = 0
    for ni in nets.values():
        itf = interface_of(ni.name)
        if ni.name in driven:
            ni.t_rise_s, ni.t_rise_source = driven[ni.name]
        elif itf and ni.kind == "signal":
            ni.t_rise_s, ni.t_rise_source = itf["t_rise_s"], f"interface {itf['interface']}: {itf['source']}"
        elif ni.kind == "signal" and any(_ref_prefix(p.footprint) in ("U", "IC") for p in board.pads_of_net(ni.name)):
            ni.t_rise_s, ni.t_rise_source = t_logic, "default logic_edge_time_s (driver without a datasheet edge time)"
            n_logic += 1
    if n_logic:
        assume("logic_edge_time", t_logic, "s", f"{n_logic} logic nets connect IC pins whose edge time no datasheet "
               "gives: default logic_edge_time_s", "datasheet", uncertain=True)

    by_itf: dict[str, list[str]] = {}
    for n in nets:
        itf = interface_of(n)
        if itf:
            by_itf.setdefault(itf["interface"], []).append(n)
    for name, ns in by_itf.items():
        itf = interface_of(ns[0])
        assume(f"interface[{name}]", itf["target_ohm"], "ohm" + (" differential" if itf["kind"] == "diff" else ""),
               f"{len(ns)} nets recognised by name ({', '.join(sorted(ns)[:4])}{'...' if len(ns) > 4 else ''}): "
               f"{itf['source']}", "geometry", uncertain=True)
    trace_classes = _trace_classes(board, nets, defaults, assume)
    gaps = _gaps(board, nets, defaults, assume, profile)
    loops = [lp for st in stages for lp in st.loops]
    for lp in loops:
        pn = pad_net.get((lp.port[0], lp.port[1]))
        lp.rail_v = nets[pn].voltage_v if pn in nets else None
        if lp.kind == "gate_drive":
            lp.rail_v = None
    if not stages:
        assume("switching_stages", 0, "", "no switching stage recognised (no MOSFET pair sharing an inductor net, no "
               "datasheet part with a SW pin): no hot loops analysed")
    return Recognition(nets, stages, loops, paths, gaps, trace_classes, A)


def _bbox(pts, pad: float = 0.25e-3) -> list[float]:
    """Pad-centre bbox grown by ``pad`` and rounded outwards to 10 um (so a region printed in mm with three
    decimals still contains every pad centre)."""
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    q = 1e-5
    return [math.floor((min(xs) - pad) / q) * q, math.floor((min(ys) - pad) / q) * q,
            math.ceil((max(xs) + pad) / q) * q, math.ceil((max(ys) + pad) / q) * q]


def _integrated_stage(board, ds, fps, nets, ref, swn, vin, gndn, vin_pin, gnd_pin, inductors, caps_between, pad_of,
                      assume, how) -> Stage:
    part = ds.part(ref) or fps[ref].value
    fsw, fsrc = ds.value(ref, "f_sw")
    tr, tsrc = ds.value(ref, "t_rise")
    io, isrc = ds.value(ref, "i_out_max")
    lref = next((r for r, fp in inductors.items() if any(p.net == swn for p in fp.pads)), None)
    out_net = next((p.net for p in inductors[lref].pads if p.net and p.net != swn), None) if lref else None
    sid = f"buck_{ref}"
    cur = io if io else 1.0
    st = Stage(sid, "integrated_buck", ref, part, vin, swn, gndn, out_net, lref, [ref], cur,
               f"{ref} ({part}) i_out_max: {_src_text(isrc)}" if io else "1 A (no output current found)",
               fsw, _src_text(fsrc), tr, _src_text(tsrc))
    assume(f"stage[{sid}]", f"integrated buck {ref} ({part}): VIN {vin}, SW {swn}, GND {gndn}, inductor "
           f"{lref or '-'}, output {out_net or '-'}", "", f"pins from {how}")
    assume(f"stage[{sid}].current", cur, "A", st.current_source, "datasheet", uncertain=bool(isrc.get("uncertain"))
           or not io)
    if fsw is not None:
        assume(f"stage[{sid}].f_sw", fsw, "Hz", f"{ref} ({part}): {_src_text(fsrc)}", "datasheet",
               uncertain=bool(fsrc.get("uncertain")))
    if tr is not None:
        assume(f"stage[{sid}].t_rise", tr, "s", f"{ref} ({part}) switch-node edge: {_src_text(tsrc)}", "datasheet",
               uncertain=bool(tsrc.get("uncertain")))
    caps = caps_between(vin, gndn)
    cer = [c for c in caps if is_ceramic(c)] or caps
    vp = board.pad(ref, vin_pin) if vin_pin else None
    gp = board.pad(ref, gnd_pin)
    if cer and vp is not None and gp is not None:
        cap = min(cer, key=lambda c: _dist(pad_of(c, vin).at, vp.at) + _dist(pad_of(c, gndn).at, gp.at))
        port = (cap.ref, pad_of(cap, vin).number, pad_of(cap, gndn).number)
        pts = [pad_of(cap, vin).at, pad_of(cap, gndn).at, vp.at, gp.at]
        st.loops.append(LoopSpec(f"{sid}_input", "commutation", sid, port, [(ref, vin_pin, gnd_pin)],
                                 f"input capacitor {cap.ref} ({cap.value}) -> {ref} VIN/GND (internal switches)",
                                 _bbox(pts), [vin, gndn], cur, tr, None, fsw))
        assume(f"loop[{sid}_input]", f"{cap.ref}:{port[1]}:{port[2]} + {ref}:{vin_pin}:{gnd_pin}", "",
               f"{cap.ref} is the capacitor between {vin} and {gndn} closest to the {ref} VIN and GND pins; the IC's "
               "internal switches are a short between those pins")
    nets[swn].kind = "switch"
    nets[swn].reasons.append(f"switch node of {sid}")
    return st


def _infer_voltages(board, ds, fps, nets, stages, defaults, assume, overrides) -> None:
    """Max working voltage per net: overrides > explicit name number > name hints > datasheet input range,
    propagated through fuses, shunts (<= 0.1 ohm), filter inductors / ferrites and diodes."""
    sw_nets = {st.sw_net for st in stages}
    parent = {n: n for n in nets}

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    links = []
    for fp in fps.values():
        pp = _two_pin(fp)
        if not pp:
            continue
        a, b = sorted({p.net for p in pp})
        if nets[a].kind == "ground" or nets[b].kind == "ground" or a in sw_nets or b in sw_nets:
            continue
        pre = _ref_prefix(fp.ref)
        why = None
        if pre in ("F", "XF", "FB", "FUSE"):
            why = "fuse / ferrite"
        elif pre == "L":
            why = "filter inductor"
        elif pre == "D" and "zener" not in (fp.lib_id or "").lower():
            why = "series diode (drop ignored)"
        elif pre == "R":
            r = parse_ohms(fp.value or "")
            if r is not None and r <= 0.1:
                why = f"shunt {fp.value}"
        if why:
            links.append((a, b, fp.ref, why))
            parent[find(a)] = find(b)
    known: dict[str, tuple[float, str]] = {}
    for n, ni in nets.items():
        if ni.kind == "ground":
            continue
        if n in overrides:
            known[n] = (float(overrides[n]), "user override (net_voltages in the overrides file)")
            continue
        base = n.rsplit("/", 1)[-1]
        m = VOLT_RE.search(base)
        if m and ni.kind in ("power", "switch", "signal") and not n.startswith("Net-("):
            v = float(f"{m.group(1)}.{m.group(2) or 0}") if m.group(1) else float(m.group(3))
            known[n] = (v, f"number in the net name ({base})")
        elif re.search(r"HV-|NEG|^V\w*-$|^-V|BAT-", base, re.I):
            known[n] = (0.0, "negative / return terminal (name)")
        elif "HV" in base.upper():
            known[n] = (float(defaults.get("high_voltage_net_v", 100.0)),
                        "net name contains HV: default high_voltage_net_v")
        elif "POE" in base.upper():
            known[n] = (float(defaults.get("poe_net_v", 57.0)), "net name contains PoE: default poe_net_v")
        elif "BAT" in base.upper():
            big = ni.area_m2 > 100e-6 or any(is_power_connector_pad(fps[p.footprint], p) for p in
                                              board.pads_of_net(n) if p.footprint in fps)
            if big:
                known[n] = (float(defaults.get("battery_net_v", 30.0)),
                            "net name contains BAT and the net is a power bus (power connector or > 100 mm^2 "
                            "copper): default battery_net_v")
            else:
                known[n] = (float(defaults.get("battery_cell_net_v", 4.2)),
                            "net name contains BAT on a small net (no power connector, < 100 mm^2 copper): single "
                            "Li-ion cell, default battery_cell_net_v")
    group_v: dict[str, tuple[float, str, str]] = {}
    for n, (v, why) in known.items():
        g = find(n)
        if g not in group_v or v > group_v[g][0]:
            group_v[g] = (v, why, n)
    # datasheet input ranges where nothing else is known (ratings, conservative)
    for ref in ds.pins:
        names = ds.pin_names(ref)
        for pin in ("VIN", "PVIN", "VCC", "VDD"):
            if pin in names and names[pin].get("net") in nets:
                n = names[pin]["net"]
                g = find(n)
                if g in group_v:
                    continue
                v, src = ds.value(ref, "v_in_max" if pin in ("VIN", "PVIN") else "v_supply_max")
                if v is not None:
                    group_v[g] = (v, f"{ref} {pin} maximum ({_src_text(src)}; a rating, conservative)", n)
    for st in stages:       # the switch node swings to the rail
        g = find(st.rail_net)
        if g in group_v:
            v, why, _ = group_v[g]
            group_v[find(st.sw_net)] = (v, f"switch node of {st.id}: swings between ground and {st.rail_net}",
                                        st.sw_net)
    for n, ni in nets.items():
        if ni.kind == "ground":
            continue
        g = find(n)
        if g in group_v:
            v, why, src = group_v[g]
            ni.voltage_v = v
            via = [lk for lk in links if find(lk[0]) == g]
            ni.voltage_reason = why if src == n else f"{why} of {src}, joined through " + ", ".join(
                f"{lk[2]} ({lk[3]})" for lk in via[:4])
    for n, ni in nets.items():
        if ni.kind in ("power", "switch") and ni.voltage_v is not None:
            assume(f"net_voltage[{n}]", ni.voltage_v, "V", ni.voltage_reason, "datasheet" if "p." in
                   ni.voltage_reason else "geometry", uncertain="default" in ni.voltage_reason)


FUSE_A_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*A\b", re.I)


def _power_fuse(fps) -> tuple[float, str] | None:
    """The largest fuse rating on the board (F*/XF* parts whose value is '<n>A') if >= 2 A: the power fuse that
    sizes the main stage (a fuse placed in a holder is often a pad-less part, so it is not matched by net)."""
    best = None
    for fp in fps.values():
        if _ref_prefix(fp.ref) not in ("F", "XF", "FUSE"):
            continue
        m = FUSE_A_RE.match(fp.value or "")
        if m and float(m.group(1)) >= 2 and (best is None or float(m.group(1)) > best[0]):
            best = (float(m.group(1)), f"{fp.ref} ({fp.value})")
    return best


def _drive_voltages(ds, nets, stages, defaults, assume, overrides) -> None:
    """Gate-drive nets of each half bridge: the high-side ones (HO, HB, high-side gate) float on the switch node,
    ``v_drive`` above it; the low-side ones (LO, low-side gate) sit at ``v_drive`` to ground. ``v_drive`` is the
    driver's supply maximum (datasheet), else the VDD net voltage, else default gate_drive_v."""
    for st in stages:
        if st.kind != "half_bridge" or not st.drive_nets:
            continue
        v, src = ds.value(st.controller, "v_supply_max")
        if v is not None:
            why = f"{st.controller} ({st.part}) supply maximum, {_src_text(src)}; HB-HS follows VDD"
            cat = "datasheet"
        elif st.drive_nets.get("VDD") in nets and nets[st.drive_nets["VDD"]].voltage_v:
            v = nets[st.drive_nets["VDD"]].voltage_v
            why, cat = f"driver supply net {st.drive_nets['VDD']}", "geometry"
        else:
            v = float(defaults.get("gate_drive_v", 14.0))
            why, cat = "default gate_drive_v", "geometry"
        v_sw = nets[st.sw_net].voltage_v or 0.0
        for n in st.drive_nets["high"]:
            if n in overrides or n not in nets:
                continue
            ni = nets[n]
            ni.ref_net, ni.v_rel = st.sw_net, v
            ni.voltage_v = v_sw + v
            ni.voltage_reason = (f"high-side gate drive of {st.id}: floats {v:g} V above {st.sw_net} ({why}); "
                                 f"{v_sw:g} + {v:g} V to ground at the top of the swing")
            assume(f"net_voltage[{n}]", v, "V", f"relative to {st.sw_net}: " + ni.voltage_reason, cat,
                   uncertain=cat != "datasheet")
        for n in st.drive_nets["low"]:
            if n in overrides or n not in nets:
                continue
            ni = nets[n]
            ni.voltage_v = v
            ni.voltage_reason = f"low-side gate drive of {st.id}: 0-{v:g} V to {st.gnd_net} ({why})"
            assume(f"net_voltage[{n}]", v, "V", ni.voltage_reason, cat, uncertain=cat != "datasheet")


def gap_voltage(nets, a: str, b: str) -> tuple[float | None, str]:
    """Worst-case voltage between nets ``a`` and ``b``: a switch node swings 0..V; a floating drive net is v_rel
    above its reference (exactly v_rel to the reference itself, the difference of the offsets to another net on
    the same reference); otherwise the largest difference of the two voltage ranges."""
    A, B = nets.get(a), nets.get(b)
    if A is None or B is None or A.voltage_v is None or B.voltage_v is None:
        return None, ""
    if B.ref_net == a:
        return B.v_rel, f"{b} floats {B.v_rel:g} V above {a}"
    if A.ref_net == b:
        return A.v_rel, f"{a} floats {A.v_rel:g} V above {b}"
    if A.ref_net and A.ref_net == B.ref_net:
        return abs(A.v_rel - B.v_rel), f"both float on {A.ref_net}"

    def rng(n):
        ni = nets[n]
        if ni.ref_net:
            lo, hi = rng(ni.ref_net)
            return lo + ni.v_rel, hi + ni.v_rel
        if ni.kind == "switch":
            return 0.0, ni.voltage_v
        return ni.voltage_v, ni.voltage_v
    la, ha = rng(a)
    lb, hb = rng(b)
    v = max(abs(ha - lb), abs(hb - la))
    swing = [n for n in (a, b) if nets[n].kind == "switch" or nets[n].ref_net]
    why = f"worst case over the switching cycle ({', '.join(swing)} swings)" if swing else ""
    return v, why


def series_links(fps, nets, sw_nets) -> list[tuple]:
    """Two-pin series elements that keep a net's voltage class: fuses, ferrites, filter inductors, shunts
    (<= 0.1 ohm) and diodes: ``[(net_a, net_b, ref, why, pad_a, pad_b)]``."""
    out = []
    for fp in fps.values():
        pp = _two_pin(fp)
        if not pp:
            continue
        a, b = sorted({p.net for p in pp})
        if a not in nets or b not in nets or nets[a].kind == "ground" or nets[b].kind == "ground" \
                or a in sw_nets or b in sw_nets:
            continue
        pre = _ref_prefix(fp.ref)
        why = None
        if pre in ("F", "XF", "FB", "FUSE"):
            why = "fuse / ferrite"
        elif pre == "L":
            why = "filter inductor"
        elif pre == "D" and "zener" not in (fp.lib_id or "").lower():
            why = "series diode (drop ignored)"
        elif pre == "R":
            r = parse_ohms(fp.value or "")
            if r is not None and r <= 0.1:
                why = f"shunt {fp.value}"
        if why:
            pa = next(p for p in pp if p.net == a)
            pb = next(p for p in pp if p.net == b)
            out.append((a, b, fp.ref, why, pa, pb))
    return out


def _ir_paths(board, ds, fps, nets, stages, gnd, assume, profile) -> list[IRPath]:
    """Source -> load paths per stage: input rail, the output chain (inductor -> shunts / fuses -> output
    connector) and the ground return, each with the stage current."""
    links = series_links(fps, nets, {st.sw_net for st in stages})
    hc_links = [lk for lk in links if lk[3].startswith(("fuse", "shunt"))]   # high-current series parts

    def pads(net):
        return [p for p in board.pads_of_net(net) if p.footprint in fps]

    def conns(net, exclude=()):
        """Power-connector pads of ``net`` (not on the ``exclude`` parts, e.g. the fuse holder the chain enters
        through); when several connectors qualify, only the heaviest ones (largest drill, i.e. the screw
        terminals rather than a pin header) are kept."""
        cs = [p for p in pads(net) if p.footprint not in exclude and is_power_connector_pad(fps[p.footprint], p)]
        if len(cs) > 1:
            size = {id(p): (min(p.drill) if p.drill else math.sqrt(p.size[0] * p.size[1])) for p in cs}
            big = max(size.values())
            cs = [p for p in cs if size[id(p)] >= big - 0.05e-3]
        return cs

    def far_load(net, src, exclude=()):
        c = [p for p in pads(net) if p.footprint != src.footprint and p.footprint not in exclude and
             _ref_prefix(p.footprint) in ("Q", "FET", "M", "T", "L", "F", "XF", "FB", "U", "IC", "R", "D")]
        return max(c, key=lambda p: _dist(p.at, src.at)) if c else None

    paths: list[IRPath] = []
    seen: set[str] = set()

    def add(net, src, sink, st, role, why):
        if net in seen or src is None or sink is None or (src.footprint, src.number) == (sink.footprint, sink.number):
            return
        seen.add(net)
        if role != "ground":
            rail_v = nets[net].voltage_v
        else:
            ov = nets[st.out_net].voltage_v if st.out_net in nets else None
            rail_v = ov if ov else nets[st.rail_net].voltage_v
        paths.append(IRPath(net, (src.footprint, src.number), (sink.footprint, sink.number), st.current_a,
                            rail_v, st.id, why, role))
        nets[net].current_a = st.current_a
        nets[net].current_reason = st.current_source
        assume(f"ir_path[{net}]", f"{src.footprint}.{src.number} -> {sink.footprint}.{sink.number}, "
               f"{st.current_a:g} A", "", why + f"; current: {st.current_source}")

    for st in stages:
        dev = [p for p in pads(st.rail_net) if p.footprint in st.switches]
        if dev:
            d = dev[0]
            cs = conns(st.rail_net)
            feed = [lk for lk in links if st.rail_net in lk[:2]]
            if cs:
                src = min(cs, key=lambda p: _dist(p.at, d.at))
                how = f"power-connector pad {src.footprint}.{src.number}"
            elif feed:
                lk = feed[0]
                src = lk[4] if lk[0] == st.rail_net else lk[5]
                how = f"{lk[2]} ({lk[3]}) pad {src.footprint}.{src.number}"
            else:
                src = None
                how = ""
            add(st.rail_net, src, d, st, "rail", f"input rail of {st.id}: from {how} to the switch pad "
                f"{d.footprint}.{d.number}")
        # output chain
        net = st.out_net
        entry = next((p for p in pads(net) if p.footprint == st.inductor), None) if net else None
        used = set()
        for _ in range(6):
            if not net or entry is None or net in seen:
                break
            nxt = [lk for lk in hc_links if net in lk[:2] and lk[2] not in used]
            if nxt:
                lk = nxt[0]
                used.add(lk[2])
                ex = lk[4] if lk[0] == net else lk[5]
                add(net, entry, ex, st, "output", f"output chain of {st.id}: {entry.footprint}.{entry.number} -> "
                    f"{lk[2]} ({lk[3]})")
                net, entry = (lk[1], lk[5]) if lk[0] == net else (lk[0], lk[4])
                continue
            cs = conns(net, exclude=(entry.footprint,))
            ex = max(cs, key=lambda p: _dist(p.at, entry.at)) if cs else far_load(net, entry)
            add(net, entry, ex, st, "output", f"output chain of {st.id}: {entry.footprint}.{entry.number} -> "
                + (f"power-connector pad {ex.footprint}.{ex.number}" if cs else
                   f"farthest load pad {ex.footprint}.{ex.number}" if ex else "-"))
            break
        # ground return
        gd = [p for p in pads(st.gnd_net) if p.footprint in st.switches]
        cs = conns(st.gnd_net)
        if gd and cs:
            sink = gd[-1]
            src = min(cs, key=lambda p: _dist(p.at, sink.at))
            add(st.gnd_net, src, sink, st, "ground", f"return current of {st.id}: from {sink.footprint}."
                f"{sink.number} to the nearest power-connector pad {src.footprint}.{src.number}")
    rank = {"rail": 0, "ground": 1, "output": 2}
    paths.sort(key=lambda p: (-(p.current_a or 0), rank.get(p.role, 3)))
    return paths


def _stack_geometry(board):
    """[(name, type, thickness, er)] top -> bottom plus copper layer positions."""
    rows = [(s.name, s.type, s.thickness_m or 0.0, s.er) for s in board.stackup if s.type in ("copper",
                                                                                            "dielectric")]
    return rows


def _neighbours(board, layer: str):
    """For a copper layer: (dielectric above thickness, er, layer above) and (below ...)."""
    rows = _stack_geometry(board)
    names = []
    for r in rows:
        if r[1] == "copper":
            try:
                names.append(board.layer(r[0]).name)
            except KeyError:
                names.append(r[0])
        else:
            names.append(r[0])
    i = names.index(layer)
    up = dn = None
    if i > 0 and rows[i - 1][1] == "dielectric":
        up = (rows[i - 1][2], rows[i - 1][3] or 4.4, names[i - 2] if i >= 2 else None)
    if i + 1 < len(rows) and rows[i + 1][1] == "dielectric":
        dn = (rows[i + 1][2], rows[i + 1][3] or 4.4, names[i + 2] if i + 2 < len(rows) else None)
    t = rows[i][2] or 35e-6
    return up, dn, t


def _trace_classes(board, nets, defaults, assume) -> list[TraceClass]:
    from shapely.geometry import Point
    from shapely.strtree import STRtree  # noqa: F401  (imported for availability check)
    layers = board.copper_layer_names
    unions = {}
    groups: dict[tuple[str, float], dict] = {}
    for t in list(board.tracks) + list(board.arcs):
        if not t.net or t.net not in nets:
            continue
        try:
            lay = board.layer(t.layer).name
        except KeyError:
            continue
        key = (lay, round(t.width * 1e5) / 1e5)
        g = groups.setdefault(key, {"nets": {}, "pts": []})
        if hasattr(t, "mid"):
            ln = sum(_dist(a, b) for a, b in zip(t.points, t.points[1:]))
            mid = t.mid
        else:
            ln = _dist(t.start, t.end)
            mid = ((t.start[0] + t.end[0]) / 2, (t.start[1] + t.end[1]) / 2)
        g["nets"][t.net] = g["nets"].get(t.net, 0.0) + ln
        if ln > 1e-3:
            g["pts"].append(mid)
    out = []
    for (lay, w), g in sorted(groups.items(), key=lambda kv: (-sum(kv[1]["nets"].values()))):
        up, dn, t = _neighbours(board, lay)
        outer = lay in (layers[0], layers[-1])
        ref_layer = None
        if outer:
            d = dn if lay == layers[0] else up
            if d is None:
                continue
            h, er, ref_layer = d
            kind, off = "microstrip", None
        else:
            if up is None or dn is None:
                continue
            h = up[0] + dn[0] + t
            er = (up[1] * up[0] + dn[1] * dn[0]) / (up[0] + dn[0])
            kind, off = "stripline", dn[0]
            ref_layer = up[2]
        cov = None
        if ref_layer and g["pts"]:
            if ref_layer not in unions:
                unions[ref_layer] = board.layer_geometry(ref_layer)
            U = unions[ref_layer]
            pts = g["pts"][:200]
            cov = sum(1 for p in pts if U.covers(Point(p))) / len(pts)
        fast = [n for n in g["nets"] if nets[n].t_rise_s]
        power = [n for n in g["nets"] if nets[n].kind in ("power", "switch", "ground")]
        trs = [nets[n].t_rise_s for n in fast]
        cid = f"{lay}_w{w * 1e6:.0f}um"
        tc = TraceClass(cid, lay, outer, w, t, er, h, off, kind, sorted(g["nets"]), sum(g["nets"].values()), fast,
                        power, min(trs) if trs else None, cov, g["pts"][0] if g["pts"] else (0.0, 0.0))
        tc.net_lengths = dict(g["nets"])
        frac = float(defaults.get("critical_length_fraction", 1 / 6))
        for n in fast:
            if DIFF_RE.search(n.rsplit("/", 1)[-1]):
                tc.diff_pair_nets.append(n)
                continue
            if nets[n].t_rise_source.startswith(("default", "interface")):   # typical values, not a datasheet
                tc.assumed_edge_nets.append(n)
            ee = (er + 1) / 2 if outer else er
            lcrit = frac * nets[n].t_rise_s * C0 / math.sqrt(ee)
            if nets[n].track_length_m > lcrit:
                tc.critical_nets.append(n)
        out.append(tc)
    if out:
        assume("trace_reference_planes", "adjacent copper layers", "",
               "each trace class is a microstrip over the next copper layer (outer) or a stripline between the two "
               "neighbouring layers (inner); the plane coverage under the class's tracks is reported per class")
        assume("solder_mask", "not modelled", "", "impedances are without solder mask (a 10-25 um mask lowers a "
               "microstrip Z0 by about 1-3 %)", "stackup")
    return out


def _gaps(board, nets, defaults, assume, profile) -> list[GapSpec]:
    """Smallest same-layer gap of every high-voltage net to each other net within ``clearance_search_m``."""
    from shapely.ops import nearest_points
    vmin = float(defaults.get("clearance_hv_min_v", 30.0))
    search = float(defaults.get("clearance_search_m", 1e-3))
    v_unknown = float(defaults.get("unknown_net_v_near_hv", 0.0))
    hv = [n for n, ni in nets.items() if ni.voltage_v is not None and ni.voltage_v >= vmin]
    out: list[GapSpec] = []
    layers = board.copper_layer_names
    n_unknown = 0
    for lay in layers:
        geo = board.net_geometry(lay)
        items = [(n, g) for n, g in geo.items() if n and g is not None and not g.is_empty]
        for a in hv:
            ga = geo.get(a)
            if ga is None or ga.is_empty:
                continue
            gb = ga.buffer(search, quad_segs=2)
            for b, g in items:
                if b == a or not g.intersects(gb):
                    continue
                vb = nets[b].voltage_v if b in nets else None
                assumed = vb is None
                if assumed:
                    vb = v_unknown
                    vp, vwhy = abs(nets[a].voltage_v - vb), ""
                else:
                    vp, vwhy = gap_voltage(nets, a, b)
                if vp < vmin * 0.5:
                    continue
                if b in hv and b < a:
                    continue        # pair seen from the other side
                d = ga.distance(g)
                if d <= 0 or d > search:
                    continue
                pa, pb = nearest_points(ga, g)
                n_unknown += assumed
                out.append(GapSpec(a, b, lay, lay in (layers[0], layers[-1]), d, (pa.x, pa.y), (pb.x, pb.y),
                                   nets[a].voltage_v, vb, assumed, vp, vwhy))
    out.sort(key=lambda g: -g.voltage / g.gap_m)
    if n_unknown:
        assume("clearance_neighbour_voltage", v_unknown, "V", f"{n_unknown} neighbours of high-voltage nets have no "
               "known voltage: worst case unknown_net_v_near_hv", "geometry", uncertain=True)
    if hv:
        assume("clearance_nets", ", ".join(hv), "", f"nets at >= {vmin:g} V (clearance_hv_min_v) get the clearance "
               f"analysis; gaps up to {search * 1e3:g} mm to every other net on the same layer")
    return out
