"""Findings: threshold checks on the finding candidates, severity, ranking by impact; tier-2 refinements."""
from __future__ import annotations

import math
import time

from .physics import Context, run_loop
from .results import loc, slug

# how much a violation of each physics matters for this kind of board review (safety first)
PHYSICS_WEIGHT = {"clearance": 1.6, "dc": 1.3, "loops": 1.2, "acr": 0.8, "impedance": 0.6, "thermal": 1.0,
                  "pdn": 0.7}
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}
NEAR_THRESHOLD = 0.8


def severity(ratio: float) -> str | None:
    if ratio >= 2.0:
        return "high"
    if ratio >= 1.0:
        return "medium"
    if ratio >= NEAR_THRESHOLD:
        return "low"
    return None


def build_findings(ctx: Context) -> list[dict]:
    """Ranked findings (1..n) from the candidates: value over threshold -> medium (>= 2x: high), within 80 % of
    it -> low. Impact = physics weight x ratio; ties broken by severity."""
    out = []
    for c in ctx.candidates:
        sev = severity(c["ratio"])
        if sev is None and c.get("min_severity") == "info" and (c.get("suggestion") or {}).get("after"):
            sev = "info"            # below the threshold, but a re-simulated improvement worth knowing
        if sev is None:
            continue
        if c.get("severity_cap") == "info":
            sev = "info"
        sug = c.get("suggestion")
        if sug is None:
            sug = {"text": _default_text(c, sev), "action": "review", "before": {"value": c["value"], "unit": c["unit"],
                                                                               "result_id": c["result_id"]},
                   "after": None, "improvement_pct": None}
        if sev == "low" and not sug.get("after") and sug.get("action") not in ("none",):
            sug["text"] = (f"Within {100 * c['ratio']:.0f} % of the threshold {c['threshold']['name']} "
                           f"(no change required; watch it if the design changes). ") + sug["text"]
        elif sev == "info" and c["ratio"] < NEAR_THRESHOLD and sug.get("after"):
            sug["text"] = (f"Below the threshold {c['threshold']['name']} ({100 * c['ratio']:.0f} % of it): "
                           "optional improvement. ") + sug["text"]
        f = {"id": f"{c['physics']}:{slug(c['result_id'])}", "severity": sev, "physics": c["physics"],
             "title": c["title"], "nets": list(c["nets"]), "location": c["location"], "value": c["value"],
             "unit": c["unit"], "threshold": dict(c["threshold"]), "result_id": c["result_id"],
             "ratio_to_threshold": c["ratio"], "impact": PHYSICS_WEIGHT.get(c["physics"], 1.0) * c["ratio"],
             "suggestion": sug}
        sens = _sensitivity(ctx, c)
        if sens:
            f["sensitivity"] = sens
        if "metric" in c:
            f["threshold_metric"] = c["metric"]
        if c.get("loop"):
            f["loop"] = c["loop"]
            if c.get("loop_kind"):
                f["loop_kind"] = c["loop_kind"]
        bb = (c["location"] or {}).get("bbox_m")
        if bb:
            f["refine_region_mm"] = ",".join(f"{v * 1e3:.3f}" for v in bb)
        f.update(_tier2_capability(ctx, f))
        out.append(f)
    out.sort(key=lambda f: (SEVERITY_ORDER[f["severity"]], -f["impact"]))
    for k, f in enumerate(out, 1):
        f["rank"] = k
    return out


def _current_range(i: float, reason: str) -> tuple[float, float, str]:
    """Plausible range of an assumed current from where it came from."""
    r = reason.lower()
    if "user" in r or "override" in r:
        return i, i, "user value"
    if "fuse" in r:
        # a fuse is 1.25-1.6x the continuous current; it never carries more than its rating
        return i * 1.25 / 1.6, i * 1.25, "fuse-derived: fuse / 1.6 ... fuse rating"
    if "i_out_max" in r or "datasheet" in r or ".pdf" in r:
        return 0.5 * i, i, "datasheet rating: 50-100 % load"
    return 0.5 * i, 1.5 * i, "default current: -50 % / +50 %"


def _sensitivity(ctx, c: dict) -> list[dict] | None:
    """Error bars of a finding from its assumed inputs: values scale linearly with the stage current (DC |J|,
    IR drop, overshoot) or with the gap voltage (peak E). Returns [{input, assumed, low, high, value_low,
    value_high, ratio_low, ratio_high, basis}] or None when no assumed input enters."""
    rec = getattr(ctx, "rec", None)
    if rec is None:
        return None
    out = []
    if c["physics"] == "dc" or (c["physics"] == "loops" and c.get("overshoot")):
        if c["physics"] == "dc":
            ni = rec.nets.get(c["nets"][0]) if c["nets"] else None
            i, why = (ni.current_a, ni.current_reason) if ni else (None, "")
        else:
            i = c["overshoot"]["current_a"]
            st = next((s for s in rec.stages if any(lp.name == c.get("loop") for lp in s.loops)), None)
            why = st.current_source if st else ""
        if i:
            lo, hi, basis = _current_range(i, why or "")
            if lo != hi:
                out.append({"input": "current", "assumed": i, "unit": "A", "low": lo, "high": hi, "basis": basis,
                            "source": why})
    elif c["physics"] == "clearance" and c.get("voltage_v"):
        v = c["voltage_v"]
        reasons = " ".join(rec.nets[n].voltage_reason for n in c["nets"] if n in rec.nets)
        if c.get("v_b_assumed") or "default" in reasons:
            out.append({"input": "gap voltage", "assumed": v, "unit": "V", "low": 0.8 * v, "high": v,
                        "basis": "voltage from a default / name class (a 100 V class bus normally runs at <= 80 % of "
                                 "it); the assumed value is the upper end", "source": reasons[:200]})
    for s_ in out:
        k_lo, k_hi = s_["low"] / s_["assumed"], s_["high"] / s_["assumed"]
        s_.update(value_low=c["value"] * k_lo, value_high=c["value"] * k_hi, ratio_low=c["ratio"] * k_lo,
                  ratio_high=c["ratio"] * k_hi, severity_low=severity(c["ratio"] * k_lo) or "none",
                  severity_high=severity(c["ratio"] * k_hi) or "none", scaling="linear")
    return out or None


def _default_text(c: dict, sev: str) -> str:
    th = c["threshold"]
    if c["physics"] == "acr":
        if c["ratio"] < 1:
            return (f"Rac/Rdc {c['value']:.2f} against the limit {th['value']:g}: the skin effect adds "
                    f"{100 * (c['value'] - 1):.0f} % to the DC resistance at this harmonic; acceptable. If the "
                    "trace heats, split the current over parallel traces on two layers rather than widening it.")
        return (f"Rac/Rdc {c['value']:.2f} exceeds the limit {th['value']:g}: split the current over parallel traces "
                "on two layers or use a wider, thinner path; the skin depth is below the copper half-thickness here.")
    if c["physics"] == "dc":
        return (f"Lower the drop on {', '.join(c['nets'])}: widen the narrowest section between source and load or "
                "add a parallel path on another layer.")
    return f"Value {c['value']:.4g} {c['unit']} against {th['name']} = {th['value']:g} {th['unit']}."


# ---------------------------------------------------------------------------------------------
# refinement (tier 2)
# ---------------------------------------------------------------------------------------------
def _tier2_capability(ctx: Context, f: dict) -> dict:
    """Whether ``--refine finding:<id>`` has something to solve: tier 2 drives a recognised hot loop (port + closed
    switches) whose pads all lie in the finding's region. Returns {tier2_refinable, tier2_loop | tier2_note}."""
    if f.get("loop_kind") == "gate_drive":
        return {"tier2_refinable": False,
                "tier2_note": "gate-drive loop: its traces are below the tier-2 hex grid (0.4 mm smoke cells), "
                              "which opens the loop; the tier-1 PEEC value stands"}
    try:
        bb = (f.get("location") or {}).get("bbox_m")
        if not bb:
            x, y = f["location"]["x_m"], f["location"]["y_m"]
            bb = [x - 5e-3, y - 5e-3, x + 5e-3, y + 5e-3]
        lps = loops_in(ctx, list(bb), None)      # the UI refines the finding's region (as --refine x0,y0,x1,y1)
    except Exception:  # noqa: BLE001 - a capability hint must never break the findings
        lps = []
    if lps:
        return {"tier2_refinable": True, "tier2_loop": pick_loop(lps).name}
    what = {"dc": "current density / IR drop", "clearance": "peak E in a gap"}.get(f.get("physics"), f.get("physics"))
    return {"tier2_refinable": False,
            "tier2_note": f"tier 2 solves a hot loop (port + closed switches) whose pads all lie in the region; this "
                          f"{what} finding's region holds none. Draw a larger region around a switching loop to refine "
                          f"its inductance, or export the region (export-reference) for a COMSOL/Maxwell check"}


def parse_region(spec: str, findings: list[dict]) -> tuple[list[float], dict | None]:
    """``x0,y0,x1,y1`` in mm or ``finding:<id>`` -> (bbox in m, finding or None)."""
    from ..errors import PcbEmError
    if spec.startswith("finding:"):
        fid = spec[len("finding:"):]
        f = next((f for f in findings if f["id"] == fid or str(f.get("rank")) == fid), None)
        if f is None:
            raise PcbEmError(f"--refine {spec}: no finding {fid!r} in this run (ids: "
                             + ", ".join(f["id"] for f in findings[:8]) + ")")
        bb = (f.get("location") or {}).get("bbox_m")
        if not bb:
            x, y = f["location"]["x_m"], f["location"]["y_m"]
            bb = [x - 5e-3, y - 5e-3, x + 5e-3, y + 5e-3]
        return list(bb), f
    try:
        v = [float(t) * 1e-3 for t in spec.split(",")]
    except ValueError:
        v = []
    if len(v) != 4 or v[2] <= v[0] or v[3] <= v[1]:
        raise PcbEmError(f"--refine {spec!r}: expected x0,y0,x1,y1 in mm (x1 > x0, y1 > y0) or finding:<id>")
    return v, None


def loops_in(ctx: Context, bb: list[float], finding: dict | None):
    if finding is not None and finding.get("loop"):
        return [lp for lp in ctx.rec.loops if lp.name == finding["loop"]]
    out = []
    tol = 1e-6
    for lp in ctx.rec.loops:
        pads = [ctx.board.pad(lp.port[0], n) for n in lp.port[1:]] + \
               [ctx.board.pad(s[0], n) for s in lp.shorts for n in s[1:]]
        if all(bb[0] - tol <= p.at[0] <= bb[2] + tol and bb[1] - tol <= p.at[1] <= bb[3] + tol for p in pads):
            out.append(lp)
    return out


def pick_loop(lps):
    """The loop a region refines: commutation first, then the smallest."""
    return max(lps, key=lambda l: (l.kind == "commutation", -(l.bbox_m[2] - l.bbox_m[0])))


def refine_region(ctx: Context, spec: str, findings: list[dict], *, auto: bool = False) -> dict:
    """Run the tier-2 DOLFINx solver on the hot loop(s) inside the region; returns the refinement record."""
    from ..solvers.fem3d_region import refine_loop
    from ..solvers.peec_board import HotLoop
    bb, finding = parse_region(spec, findings)
    lps = loops_in(ctx, bb, finding)
    rec = {"id": f"refine_{len(ctx.tables.setdefault('_refinements', [])) + 1}", "spec": spec, "auto": auto,
           "region": {"bbox_m": bb, "layers": ctx.board.copper_layer_names}, "quantity": "loop_L",
           "finding_id": finding["id"] if finding else None}
    if not lps:
        rec.update(status="no_hot_loop", message="no recognised hot loop has all its port and switch pads inside the "
                   "region; tier 2 needs a loop (port + closed switches) to drive", tier1=None, tier2=None,
                   difference_pct=None)
        ctx.run.log(f"refine {spec}: {rec['message']}")
        return rec
    lp = pick_loop(lps)
    if lp.name not in ctx.loop_out:
        ctx.run.log(f"refine: tier-1 PEEC of loop {lp.name} first")
        run_loop(ctx, lp)
        out1 = ctx.loop_out[lp.name]
        cx, cy = (lp.bbox_m[0] + lp.bbox_m[2]) / 2, (lp.bbox_m[1] + lp.bbox_m[3]) / 2
        ctx.results.add(f"loop_L:{lp.name}:dc", "loop_L", out1["L_h"][0], "H",
                        dict(out1["provenance"], frequency_hz=0.0), nets=lp.nets,
                        location=loc(cx, cy, ctx.board.copper_layer_names[0], lp.bbox_m), frequency_hz=0.0)
    out1 = ctx.loop_out[lp.name]
    t1_id = next((r["id"] for r in ctx.results.items if r["quantity"] == "loop_L" and r["id"].startswith(
        f"loop_L:{lp.name}:dc") and r.get("scenario") is None), None)
    t0 = time.perf_counter()
    loop = HotLoop(lp.name, tuple(lp.port), [tuple(s) for s in lp.shorts])
    region_bb = bb if not auto else None
    # tier 2 runs in the main process: DOLFINx/MPI in a pool worker hangs in MPI_Finalize when the worker exits
    out2 = refine_loop(ctx.board, loop, bbox=region_bb, profile=ctx.P["tier2_profile"],
                       maps_dir=ctx.run.path / "maps")
    rt = time.perf_counter() - t0
    L1_ = out1["L_h"][0]
    if not (math.isfinite(out2["L_dc"]) and 0 < out2["L_dc"] < 1e3 * L1_ and math.isfinite(out2["R_dc"])
            and 0 < out2["R_dc"] < 1.0):
        # the region's hex grid does not connect the loop (narrow traces): the solve is singular
        rec.update(status="not_resolvable", loop=lp.name, tier1=None, tier2=None, difference_pct=None,
                   message=f"tier 2 did not resolve loop {lp.name}: L {out2['L_dc']:.3g} H, R {out2['R_dc']:.3g} ohm "
                           "(the hex grid opens the loop's narrowest traces); the tier-1 value stands",
                   runtime_s=rt)
        ctx.run.log(f"refine {spec}: {rec['message']}")
        return rec
    prov = dict(out2["provenance"])
    prov.setdefault("runtime_s", rt)
    cx, cy = (lp.bbox_m[0] + lp.bbox_m[2]) / 2, (lp.bbox_m[1] + lp.bbox_m[3]) / 2
    location = loc(cx, cy, ctx.board.copper_layer_names[0], lp.bbox_m)
    t2_id = ctx.results.add(f"loop_L:{lp.name}:tier2", "loop_L", out2["L_dc"], "H", dict(prov, frequency_hz=0.0),
                            tier=2, nets=lp.nets, location=location, frequency_hz=0.0, region_m=out2.get("region_m"))
    r2_id = ctx.results.add(f"loop_R:{lp.name}:tier2", "loop_R", out2["R_dc"], "ohm", dict(prov, frequency_hz=0.0),
                            tier=2, nets=lp.nets, location=location)
    e_id = None
    if out2.get("E_peak_v_per_m"):
        el = out2.get("E_peak_location_m") or [cx, cy]
        e_id = ctx.results.add(f"E_peak:{lp.name}:tier2_per_volt", "E_peak", out2["E_peak_v_per_m"], "V/m",
                               dict(prov, method=prov.get("method", "") + "; electrostatics, 1 V on the port's plus "
                                    "net (screening value: staircase corners are sharp)"), tier=2, nets=lp.nets,
                               location=loc(el[0], el[1], ctx.board.copper_layer_names[0]), per_volt=True)
    L1 = out1["L_h"][0]
    L2 = out2["L_dc"]
    R1 = out1["R_ohm"][0]
    rec.update(status="ok", loop=lp.name, port=list(lp.port), shorts=[list(s) for s in lp.shorts],
               tier1={"value": L1, "unit": "H", "result_id": t1_id, "provenance": out1["provenance"]},
               tier2={"value": L2, "unit": "H", "result_id": t2_id, "provenance": ctx.results.get(t2_id)["provenance"]},
               difference_pct=100 * (L2 - L1) / L1, runtime_s=rt,
               also=[{"quantity": "loop_R", "tier1": {"value": R1, "unit": "ohm"},
                      "tier2": {"value": out2["R_dc"], "unit": "ohm", "result_id": r2_id},
                      "difference_pct": 100 * (out2["R_dc"] - R1) / R1 if R1 else None,
                      "R_dc_check": out2.get("R_dc_check")}]
               + ([{"quantity": "E_peak_per_volt", "tier2": {"value": out2["E_peak_v_per_m"], "unit": "V/m",
                                                            "result_id": e_id}}] if e_id else []),
               tier2_map=(out2.get("map") or {}).get("file"))
    ctx.run.log(f"refine {spec}: loop {lp.name}: L_dc tier 1 {L1 * 1e9:.3f} nH, tier 2 {L2 * 1e9:.3f} nH "
                f"({rec['difference_pct']:+.2f} %), R_dc {R1 * 1e3:.3f} / {out2['R_dc'] * 1e3:.3f} mOhm [{rt:.1f} s]")
    if math.isfinite(rec["difference_pct"]):
        ctx.tables.setdefault("_refinements", []).append(rec)
    return rec
