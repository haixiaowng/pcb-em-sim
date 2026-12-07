"""Build the magnetic verification page (job J5): V5/V8 benchmark table with PyPEEC/FastHenry cross-check columns,
the V8b H map against the exact Biot-Savart field, and the tier-1 PEEC hot loop of the primary board (current
distribution, |H| map, L(f) and R(f)).

    ~/opt/envs/pcbem/bin/python scripts/magnetic_overview.py [--bench docs/verification/j5_benchmarks_quick.json]

Without --bench (or if the file is missing) it runs ``pcb-em-sim benchmarks --quick --only V5,V8`` first.
Writes docs/verification/magnetic.html (figures in docs/verification/figures/).
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import subprocess
import sys
import time
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.collections import LineCollection  # noqa: E402
from matplotlib.colors import LogNorm  # noqa: E402

from pcb_em_sim import __version__  # noqa: E402
from pcb_em_sim.env import machine_info  # noqa: E402
from pcb_em_sim.solvers import biot_savart as bs  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verification_overview as VO  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "verification"
FIG = OUT / "figures"
MPPT = ROOT / "examples" / "boards" / "mppt-2420-hc" / "mppt-2420-hc.kicad_pcb"
FREQS = [0.0, 1e4, 3e4, 1e5, 3e5, 1e6, 3e6, 1e7]


def run_bench(path: Path) -> dict:
    maps = OUT / "maps"
    cmd = [sys.executable, "-m", "pcb_em_sim", "benchmarks", "--quick", "--only", "V5,V8", "--json", str(path),
           "--maps-dir", str(maps)]
    subprocess.run(cmd, check=True)
    return json.loads(path.read_text())


def fig_v8b(doc: dict) -> dict:
    """V8b |H| map at z = 5 mm and a cut through the centre against the exact field of the centre-line filament."""
    from pcb_em_sim.verification import cases_magnetic as CM
    csv = OUT / "maps" / "V8b_H.csv"
    data = np.genfromtxt(csv, delimiter=",", names=True)
    pts = np.c_[data["x"], data["y"], data["z"]]
    H = np.c_[data["Hx"], data["Hy"], data["Hz"]]
    n = int(round(np.sqrt(len(pts))))
    model = CM._v8b_model()
    corners = [(g["x0"], g["y0"], g["z0"]) for g in model.geometry if g.get("type") == "segment"]
    He = bs.polygon_field(corners, 1.0, pts)
    mag, mage = np.linalg.norm(H, axis=1), np.linalg.norm(He, axis=1)
    ok = np.isfinite(mag)
    l2 = float(np.linalg.norm((H - He)[ok]) / np.linalg.norm(He[ok]))
    X, Y = pts[:, 0].reshape(n, n) * 1e3, pts[:, 1].reshape(n, n) * 1e3
    fig, ax = plt.subplots(1, 2, figsize=(12.5, 4.8), gridspec_kw={"width_ratios": [1.1, 1]})
    im = ax[0].pcolormesh(X, Y, mag.reshape(n, n), shading="auto", cmap="viridis")
    c = np.array(corners + [corners[0]]) * 1e3
    ax[0].plot(c[:, 0], c[:, 1], "w--", lw=1, label="wire centre line")
    ax[0].set_aspect("equal")
    ax[0].set_xlabel("x (mm)")
    ax[0].set_ylabel("y (mm)")
    ax[0].legend(loc="upper right", fontsize=8)
    fig.colorbar(im, ax=ax[0], label="|H| (A/m) per 1 A")
    ax[0].set_title(f"V8b |H| at z = {pts[0, 2] * 1e3:g} mm, tier-1 PEEC ({n} x {n} points)", fontsize=10)
    j = n // 2
    row = slice(j * n, (j + 1) * n)
    ax[1].plot(pts[row, 0] * 1e3, mag[row], "C0-", lw=2, label="tool (PEEC currents + Biot-Savart)")
    ax[1].plot(pts[row, 0] * 1e3, mage[row], "k--", lw=1, label="exact filament (independent)")
    ax[1].set_xlabel("x (mm)")
    ax[1].set_ylabel("|H| (A/m)")
    ax[1].set_title(f"cut at y = {pts[j * n, 1] * 1e3:.1f} mm; whole-map relative L2 {100 * l2:.3f} %", fontsize=10)
    ax[1].legend(fontsize=8)
    ax[1].grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(FIG / "v8b_map.png", dpi=110)
    plt.close(fig)
    return {"l2_pct": 100 * l2, "n": n}


def board_loop() -> dict:
    from pcb_em_sim.board import load_board
    from pcb_em_sim.solvers.peec_board import HotLoop, analyse_loop
    b = load_board(MPPT)
    loop = HotLoop("buck", ("C4", "1", "2"), [("Q1", "2", "3"), ("Q2", "2", "3")])
    t0 = time.perf_counter()
    out = analyse_loop(b, loop, FREQS, profile="full", map_height=1e-3, map_n=61, maps_dir=OUT / "maps",
                       map_frequency=1e6)
    rt = time.perf_counter() - t0
    smoke = analyse_loop(b, loop, [0.0, 1e6], profile="smoke", map_height=None)
    m, res = out["model"], out["result"]
    a = m.arrays()
    window = out["provenance"]["window_m"]
    # current distribution per layer at DC and 1 MHz (|I| / width = sheet current density, A/m)
    zs = np.round((a["p0"][:, 2] + a["p1"][:, 2]) / 2, 7)
    flat = np.abs(a["p0"][:, 2] - a["p1"][:, 2]) < 1e-9
    levels = sorted(set(zs[flat & (a["t"] < 0.2e-3)]), reverse=True)
    k1 = FREQS.index(1e6)
    lays = list(b.copper_layer_names)
    names = dict(zip(levels, lays)) if len(lays) == len(levels) else {}     # levels are top to bottom
    fig, axs = plt.subplots(2, len(levels), figsize=(4.1 * len(levels), 7.4), squeeze=False)
    fig.subplots_adjust(left=0.04, right=0.9, top=0.9, bottom=0.05, wspace=0.18, hspace=0.22)
    for row, fi in enumerate((0, k1)):
        K = np.abs(res.currents[fi]) / np.maximum(a["w"], 1e-9)
        sel_all = flat & (K > 0)
        vmax = np.quantile(K[sel_all], 0.995)
        for col, z in enumerate(levels):
            ax = axs[row][col]
            sel = sel_all & (zs == z)
            segs = np.stack([a["p0"][sel, :2], a["p1"][sel, :2]], axis=1) * 1e3
            lc = LineCollection(segs, array=K[sel], cmap="inferno", norm=LogNorm(vmax / 1e3, vmax), linewidths=2.2)
            ax.add_collection(lc)
            ax.set_xlim(window[0] * 1e3, window[2] * 1e3)
            ax.set_ylim(window[3] * 1e3, window[1] * 1e3)      # KiCad frame, y down
            ax.set_aspect("equal")
            ax.set_facecolor("#20242a")
            nm = names.get(z) or f"z = {z * 1e3:+.3f} mm"
            ax.set_title(f"{nm}, {'DC' if FREQS[fi] == 0 else '1 MHz'}", fontsize=10)
            ax.tick_params(labelsize=8)
        cax = fig.add_axes([0.92, 0.53 - 0.45 * row, 0.012, 0.33])
        fig.colorbar(lc, cax=cax, label="|I| / w (A/m) per 1 A")
    fig.suptitle("MPPT buck hot loop (C4 port, Q1/Q2 drain-source closed): filament current per unit width, per "
                 "copper layer", fontsize=11)
    fig.savefig(FIG / "loop_currents.png", dpi=100)
    plt.close(fig)
    # |H| map
    data = np.genfromtxt(out["map"]["file"], delimiter=",", names=True)
    n = out["map"]["n"][0]
    Hc = np.c_[data["Hx"] + 1j * data["Hx_im"], data["Hy"] + 1j * data["Hy_im"], data["Hz"] + 1j * data["Hz_im"]] \
        if "Hx_im" in data.dtype.names else np.c_[data["Hx"], data["Hy"], data["Hz"]]
    mag = np.linalg.norm(np.abs(Hc), axis=1).reshape(n, n)
    X, Y = data["x"].reshape(n, n) * 1e3, data["y"].reshape(n, n) * 1e3
    fig, ax = plt.subplots(1, 2, figsize=(12.5, 4.9))
    im = ax[0].pcolormesh(X, Y, mag, shading="auto", cmap="magma", norm=LogNorm(mag.max() / 300, mag.max()))
    pk = out["map"]["peak_location_m"]
    ax[0].plot(pk[0] * 1e3, pk[1] * 1e3, "c+", ms=12, mew=2, label=f"peak {out['map']['max']:.0f} A/m")
    ax[0].set_ylim(Y.max(), Y.min())
    ax[0].set_aspect("equal")
    ax[0].legend(fontsize=8, loc="lower right")
    ax[0].set_xlabel("x (mm)")
    ax[0].set_ylabel("y (mm, KiCad frame)")
    fig.colorbar(im, ax=ax[0], label="|H| peak phasor (A/m) per 1 A")
    ax[0].set_title(f"|H| 1 mm above the top copper at {out['map']['frequency_hz'] / 1e6:g} MHz", fontsize=10)
    f = np.array(FREQS[1:])
    L = np.array(out["L_h"][1:]) * 1e9
    R = np.array(out["R_ohm"][1:]) * 1e3
    ax[1].semilogx(f, L, "C0o-", label="L (nH)")
    ax[1].axhline(out["L_h"][0] * 1e9, color="C0", ls=":", label=f"L at DC {out['L_h'][0] * 1e9:.2f} nH")
    ax[1].set_xlabel("frequency (Hz)")
    ax[1].set_ylabel("loop inductance (nH)", color="C0")
    ax2 = ax[1].twinx()
    ax2.semilogx(f, R, "C3s-", label="R (mΩ)")
    ax2.set_ylabel("loop resistance (mΩ)", color="C3")
    ax[1].grid(alpha=0.3, which="both")
    h1, l1 = ax[1].get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax[1].legend(h1 + h2, l1 + l2, fontsize=8, loc="center right")
    ax[1].set_title("tier-1 PEEC, full profile: L(f) and R(f)", fontsize=10)
    fig.tight_layout()
    fig.savefig(FIG / "loop_hmap.png", dpi=110)
    plt.close(fig)
    prov = out["provenance"]
    return {"freqs": FREQS, "L": out["L_h"], "R": out["R_ohm"], "runtime_s": rt, "prov": prov,
            "assumptions": out["assumptions"], "map": out["map"], "n_fil": m.n_filaments,
            "smoke": {"L": smoke["L_h"], "R": smoke["R_ohm"], "runtime_s": smoke["provenance"].get("runtime_s")}}


def _assumption_text(a) -> str:
    if isinstance(a, dict):
        v = a.get("value")
        return f"{a.get('field', '')} = {v} {a.get('unit', '')}".strip() + (f" ({a['note']})" if a.get("note") else "")
    return str(a)


def page(doc: dict, v8: dict, loop: dict) -> str:
    fig = lambda name, cap: (f'<figure><a href="figures/{name}"><img src="figures/{name}" alt="{html.escape(cap)}"></a>'  # noqa: E731
                             f"<figcaption>{cap}</figcaption></figure>")
    mi = machine_info()
    s = doc["summary"]
    rows = []
    for k, f in enumerate(loop["freqs"]):
        cl = loop["prov"].get("convergence_per_frequency") or []
        c = cl[k] if k < len(cl) and isinstance(cl[k], dict) else {}
        est = c.get("error_estimate_pct")
        rows.append(f"<tr><td>{'DC' if f == 0 else f'{f:g}'}</td><td>{loop['L'][k] * 1e9:.3f}</td>"
                    f"<td>{loop['R'][k] * 1e3:.3f}</td><td>{'' if est is None else f'{est:.2g}'}</td></tr>")
    xc_rows = []
    for r in doc["rows"]:
        for c in (r.get("provenance") or {}).get("cross_checks", []):
            if any(t in c.get("method", "") for t in ("PyPEEC", "FastHenry", "tier 0", "tier-0", "exact")):
                v = c.get("value")
                d = "" if (v is None or not r.get("tool_value")) else f"{100 * (r['tool_value'] / v - 1):+.2f}"
                xc_rows.append(f"<tr><td class=l>{r['benchmark']}</td><td class=l>{r['quantity']}</td>"
                               f"<td>{VO._fmt(r.get('tool_value'), r.get('unit'))}</td>"
                               f"<td class=r>{html.escape(c['method'])}</td>"
                               f"<td>{'-' if v is None else VO._fmt(v, r.get('unit'))}</td><td>{d}</td>"
                               f"<td>{'' if c.get('runtime_s') is None else '%.1f s' % c['runtime_s']}</td>"
                               f"<td class=r><i>{html.escape(c.get('note') or '')}</i></td></tr>")
    sm = loop["smoke"]
    out = [f"<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
           f"<title>pcb-em-sim magnetic verification (J5)</title><style>{VO.CSS}</style><body>",
           "<h1>pcb-em-sim: loop inductance, PEEC and H maps (J5)</h1>",
           f"<div class=meta>pcb-em-sim {__version__} &middot; {dt.date.today().isoformat()} &middot; "
           f"{html.escape(str(mi['cpu']))}, {mi['cores']} cores, {mi['ram_gb']} GB, {html.escape(mi['os'])}</div>",
           '<nav><a href="index.html">Tier 0/1 verification (J4)</a><a href="../index.html">Board import (J2)</a>'
           '<a href="j5_benchmarks_quick.json">J5 JSON</a><a href="maps/buck_H.csv">buck loop H map CSV</a>'
           '<a href="maps/V8b_H.csv">V8b H map CSV</a></nav>',
           "<div class=kpi>"
           f"<div>exact-reference rows<b class=ok>{s['passed']} PASS / {s['failed']} FAIL</b></div>"
           f"<div>self-referenced rows<b><span class=sr>SELF-REF</span> {s['self_ref_converged']}/{s['self_ref']} converged</b></div>"
           f"<div>V5 + V8 quick<b>{doc['wall_time_s']:.0f} s</b></div>"
           f"<div>V8b map vs exact (L2)<b>{v8['l2_pct']:.3f} %</b></div>"
           f"<div>buck loop L at DC / 1 MHz<b>{loop['L'][0] * 1e9:.2f} / {loop['L'][FREQS.index(1e6)] * 1e9:.2f} nH</b>"
           f"smoke {sm['runtime_s']:.1f} s, full {loop['runtime_s']:.1f} s</div></div>",
           "<p class=note><b>Accuracy.</b> Tier-1 PEEC (in-house, FastHenry-style filaments with exact Hoer-Love/Ruehli "
           "partial inductances and a mesh-current solve) reproduces the closed-form wire-loop inductance V5a to "
           "better than 0.01 % at DC and 0.2 % at 1 MHz. For PCB loops the stated accuracy is about 1-2 % at DC and "
           "about 3-5 % at 1 MHz <b>until V5b is run against COMSOL/Maxwell</b>: V5b is self-referenced (Richardson "
           "over the filament grid) and the board grid follows copper as a staircase. Tier 2 (DOLFINx N1curl "
           "magnetostatics) is validated on the V5a wire loop (row L_dc_tier2); board region refinement is "
           "experimental and not shown here as a design value.</p>",
           "<h2>Benchmarks V5 and V8, quick profile (<code>pcb-em-sim benchmarks --quick --only V5,V8</code>)</h2>",
           VO.bench_table(doc), "<h3>Run time per case</h3>", VO.case_runtimes(doc),
           "<h3>Cross-checks (extras, never the primary value)</h3>"
           "<p class=note>PyPEEC (voxel PEEC, MPL-2.0, optional install) and FastHenry (used only when a user-installed "
           "<code>fasthenry</code> is on PATH; never bundled) are reported next to the tool value. Difference = tool / "
           "cross-check - 1.</p>"
           "<div class=tw><table><tr><th>case</th><th>quantity</th><th>tool</th><th>cross-check method</th>"
           "<th>cross-check value</th><th>difference %</th><th>run time</th><th>note</th></tr>"
           + "".join(xc_rows) + "</table></div>",
           "<h2>V8b: H map against the exact field</h2>",
           fig("v8b_map.png", f"Left: |H| over the {v8['n']} x {v8['n']} map written by <code>benchmarks --maps-dir</code> "
               "(CSV <code>x,y,z,Hx,Hy,Hz</code>). Right: a cut through the centre; the dashed line is the exact Biot-Savart "
               "field of the wire's centre-line filament, computed independently of the PEEC currents."),
           "<h2>Primary board: buck hot loop (tier-1 PEEC)</h2>",
           "<p class=note>Solver demonstration on the MPPT 2420 HC board: port across C4 (pads 1-2), Q1 and Q2 "
           "drain-source closed (pads 2-3), every copper layer and net in the "
           f"{(loop['prov']['window_m'][2] - loop['prov']['window_m'][0]) * 1e3:.0f} x "
           f"{(loop['prov']['window_m'][3] - loop['prov']['window_m'][1]) * 1e3:.0f} mm window. "
           f"{loop['n_fil']:,} filaments (full profile), two grid levels for the convergence estimate.</p>",
           fig("loop_currents.png", "Filament current per unit width on each copper layer (log scale; 1 A at the "
               "port). At 1 MHz the return current concentrates under the forward path, which lowers the loop "
               "inductance relative to DC. KiCad frame (y down)."),
           fig("loop_hmap.png", "Left: |H| 1 mm above the top copper at 1 MHz (peak phasor per 1 A; CSV linked above, "
               "with <code>_im</code> columns for the imaginary parts). Right: L(f) and R(f) of the loop."),
           "<div class=tw><table><tr><th>frequency (Hz)</th><th>L (nH)</th><th>R (mΩ)</th>"
           "<th>two-level change %</th></tr>" + "".join(rows) + "</table></div>",
           f"<p class=note>Smoke profile (used by <code>analyse --profile smoke</code>): L = "
           f"{sm['L'][0] * 1e9:.2f} nH at DC, {sm['L'][1] * 1e9:.2f} nH at 1 MHz in {sm['runtime_s']:.1f} s. "
           "Assumptions: " + "; ".join(html.escape(_assumption_text(a)) for a in loop["assumptions"]) + ".</p>",
           "</body></html>"]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bench", type=Path, default=OUT / "j5_benchmarks_quick.json")
    ap.add_argument("--rerun", action="store_true", help="re-run the V5/V8 benchmarks even if the JSON exists")
    a = ap.parse_args()
    FIG.mkdir(parents=True, exist_ok=True)
    doc = run_bench(a.bench) if (a.rerun or not a.bench.exists()) else json.loads(a.bench.read_text())
    v8 = fig_v8b(doc)
    loop = board_loop()
    (OUT / "magnetic.html").write_text(page(doc, v8, loop))
    print("wrote", OUT / "magnetic.html")


if __name__ == "__main__":
    main()
