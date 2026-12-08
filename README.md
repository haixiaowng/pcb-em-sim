# pcb-em-sim

Tiered PCB electromagnetic field simulator with a local web UI. Full documentation arrives with job J9.

## Install

<!-- install:macos:begin -->
```bash
# macOS on Apple Silicon (osx-arm64). User space only: no root, no Homebrew, nothing outside $PCBEM_OPT.
# Run from the repository checkout (the folder that contains environment.yml).
uname -m                                         # must print arm64
export PCBEM_OPT="${PCBEM_OPT:-$HOME/opt}"       # install root; the tests expect $HOME/opt/envs/pcbem
export MAMBA_ROOT_PREFIX="$PCBEM_OPT/mamba"      # micromamba package cache
mkdir -p "$PCBEM_OPT/bin"
curl -Ls https://micro.mamba.pm/api/micromamba/osx-arm64/latest | tar -xj -C "$PCBEM_OPT" bin/micromamba
"$PCBEM_OPT/bin/micromamba" --version
"$PCBEM_OPT/bin/micromamba" create -y -p "$PCBEM_OPT/envs/pcbem" -f environment.yml
"$PCBEM_OPT/envs/pcbem/bin/python" -m pip install --no-deps -e .
"$PCBEM_OPT/envs/pcbem/bin/python" -m playwright install chromium webkit   # browsers for the UI tests only
"$PCBEM_OPT/envs/pcbem/bin/pcb-em-sim" --version
"$PCBEM_OPT/envs/pcbem/bin/pcb-em-sim" doctor
"$PCBEM_OPT/envs/pcbem/bin/pcb-em-sim" benchmarks --quick                 # ends with "N passed, 0 failed; ..."
```
<!-- install:macos:end -->

## Datasheet extraction (`pcb-em-sim datasheets`)

```sh
~/opt/envs/pcbem/bin/python -m pcb_em_sim datasheets examples/datasheets \
    --board examples/boards/mppt-2420-hc/mppt-2420-hc.kicad_pcb \
    --out run/ --html run/datasheet_review.html
```

- pdfplumber reads the text, words (with boxes) and tables of every page; no PyMuPDF, marker or OCR.
- Table rows are read by column position (MIN/TYP/MAX/UNIT headers), text by unit-aware patterns
  (`4 V to 60 V`, `up to 600 mA`, `15-ns rise and fall times`, `1.4-A sink / 1.3-A source`).
- Canonical parameters: `f_sw t_rise t_fall t_prop i_peak_source i_peak_sink i_out_max i_limit v_in_min v_in_max
  v_out v_fb v_supply_min v_supply_max`, plus pin-function tables and sections (layout guidelines, pin functions,
  electrical/switching characteristics, recommended operating conditions) with pages.
- Every value records file, 1-based page, bbox in PDF points, matched text, method and confidence
  (table 0.90 > labelled line 0.80 > free text 0.65, raised when several pages agree, lowered by conflicts).
- With `--board`, each datasheet is matched to the footprint values: LMR16006X on the board makes 700 kHz the
  accepted f_sw while LMR16006Y's 2.1 MHz stays listed as another variant. Board ICs without a datasheet are listed
  as assumptions (switch-node ICs such as TX4138 get flagged default values).
- Values below `--threshold` (0.8) are written to `run/datasheet_overrides.yaml` with `status: needs_review`. Set
  `status: confirmed` or `status: overridden` with a new `value` and pass the file back with `--overrides FILE`
  (also accepted by `analyse`); overridden values keep their page/text provenance and `original_value`.
- `--html FILE` writes a self-contained review page: each value next to a crop of its PDF page with the match
  outlined (example: `docs/datasheets/datasheet_review.html`).
- Optional: with `ANTHROPIC_API_KEY` set, Claude (`claude-opus-5-5`, override with `PCBEM_LLM_MODEL`) reads the PDF
  with citations and proposes values the patterns missed. A proposal is kept only if its cited text matches
  pdfplumber's text of that page (whitespace-normalised) and contains the proposed number; it is then located on the
  page for a bbox and always needs review. `--no-llm` disables the layer. The LLM never supplies a number that is
  not printed in the PDF.
- Speed (Apple M3): the three example datasheets (87 pages) take 8.3 s cold; unchanged PDFs are reused from the
  extraction cache (`~/.cache/pcb-em-sim/datasheets`, keyed by PDF hash and extractor version; `--no-cache` to skip).
- Missing values are never silent: edge times a regulator datasheet does not state, the PWM frequency of a gate
  driver (set by the controller) and the key values of switch-node ICs without a datasheet are written to the
  overrides file with `status: default` and listed as assumptions; replace them with `status: overridden`.

## Board analysis (`pcb-em-sim analyse`)

```
pcb-em-sim analyse examples/boards/mppt-2420-hc/mppt-2420-hc.kicad_pcb --datasheets examples/datasheets \
    --profile smoke --out runs/mppt_smoke                     # about a minute
pcb-em-sim analyse BOARD --datasheets DIR --out runs/mppt    # full first pass (default profile)
pcb-em-sim analyse BOARD --datasheets DIR --analyses loops --refine 121.34,76.88,128.65,88.65   # tier 2 on a region
pcb-em-sim analyse BOARD --refine finding:loops:loop_L:buck_Q1_Q2_commutation:1MHz            # tier 2 on a finding
pcb-em-sim export-reference --run runs/mppt --region 121.34,76.88,128.65,88.65 --out refmodels  # same region for COMSOL
```

What it does (run folder layout and JSON fields: `docs/design/interfaces.md` section 8):

1. **Recognition** (`recognition.json`, every inference also an assumption with its reason): ground and power nets
   (names, copper area, connection to inductors / regulator pins), net voltages (numbers in the name, HV / BAT / PoE
   name hints, datasheet input ranges, propagated through fuses, shunts, filter inductors and diodes), switching stages
   (MOSFET half bridges sharing an inductor net with the gate driver from its datasheet pin table; integrated bucks from
   their VIN/SW/GND pins, or from the board topology without a datasheet), their hot loops (nearest ceramic input
   capacitor - switches - ground; gate-drive loops driver -> gate resistor -> gate -> source -> driver return in the
   full profile), source -> load paths with currents (input rail, output chain through shunts and fuses, ground
   return), high-voltage gaps per layer, trace classes (layer, width) with edge times and electrical length, and
   controlled-impedance interfaces by net name (RMII and SD 50 ohm, USB 90 ohm / Ethernet MDI 100 ohm / CAN 120 ohm
   differential pairs).
   - **Topology voltages**: the switch node swings 0..V_rail; the high-side drive nets (HO, HB, high-side gate) float
     `v_drive` above it (driver supply maximum from the datasheet, e.g. LM5107 14 V), the low-side ones sit at
     `v_drive`; a gap's voltage is the worst case over the switching cycle of the two nets' ranges (HO to SW is
     14 V, HO to ground 114 V, SW to the rail 100 V).
   - **Stage current**: user value, else the board's power fuse rating / `fuse_derating` (1.25; MPPT 2420 HC: F1 25 A
     -> 20 A), else `power_stage_current_a`; integrated regulators use their datasheet `i_out_max`.
2. **Tier 0 everywhere, tier 1 where it matters**: V/gap screen with the conservative edge bound on every
   high-voltage gap, 2D FEM per flagged gap class; Hammerstad-Jensen / Cohn on every trace class, 2D FEM on the
   classes with fast nets; Kirschning-Jansen + 2D FEM coupled microstrip (Zdiff = 2 Z0_odd) for the differential
   pairs; 2.5D sheet DC on the power nets (all layers, via barrels), PEEC + Biot-Savart |H| per hot loop (gate-drive
   loops on a 0.25 mm cut-cell grid in a tight window: their traces open in the default grid); 2D eddy-current AC R
   per power trace class at the switching harmonics. The commutation-loop PEEC solves and the 2D solves run in
   worker processes in parallel with the sheet DC (gate-drive loops, about 4 GB dense each, stay in the main
   process); `--workers 0` runs everything in one process.
3. **Findings** against `src/pcb_em_sim/config/thresholds.yaml` (`--thresholds FILE` overrides any entry): IR drop %
   of rail, current density (outer / inner), commutation and gate loop L, overshoot L di/dt, peak E (outer / inner),
   impedance deviation against the interface target, Rac/Rdc. Severity high (>= 2x the threshold), medium (>= 1x),
   low (>= 0.8x), info (notes: logic nets with only a default edge time and no impedance requirement, electrically
   short pairs, below-threshold loop improvements). Ranked by severity and impact; each names nets, location, layer,
   value, threshold, the result id with full provenance and, where an assumed input enters, its **sensitivity**
   (stage current, gap voltage) as a value range and error bar. Suggestions are concrete and, where cheap,
   **re-simulated**: widen the hot-spot track, fill free copper or add stitching vias (sheet DC re-solve; a change
   that does not help is reported as a rejected alternative), widen a gap (2D FEM), change a trace width or pair gap
   (2D FEM), move the loop capacitor towards the switches (PEEC with the copper re-poured, small signal parts in
   the way named; the overshoot finding follows); when the move is blocked or gains < 3 %, an extra 100 nF
   (0603, else 0805/1206) placed where the input rail and ground copper meet next to the switches, re-simulated
   as the PEEC port (an upper bound: the original capacitor in parallel lowers it further); when a DC neck's
   local fix (widen / fill / vias) does not help, a parallel path on the nearest layer with room (the net's copper
   over the neck, 4 stitching vias at its ends) is re-simulated and reported, adopted only if it helps. In the
   full profile the commutation loops are re-simulated even below their threshold.
4. **Refinement** (`--refine x0,y0,x1,y1` in mm or `finding:<id>`; automatic for the top commutation-loop finding
   in the full profile): DOLFINx tier 2 on the hot loop inside the region, `refinements[]` with tier-1 / tier-2
   values, `difference_pct` and both provenances. Gate-drive loops are not sent to tier 2 (its 0.4 mm hex grid
   opens 0.25 mm traces; listed in `refinements_not_run` with the reason), and a tier-2 solve that does not connect
   the loop is rejected instead of reported.
5. **report.html**: one self-contained file (no external resources) with per-layer |J| / IR-drop maps, |H| maps,
   per-layer |E| maps of the high-voltage gaps (2D FEM peak per gap, else the tier-0 V/gap screen), a 2D |E|
   cross-section per clearance solve (copper edges, laminate, plane, equipotentials, the flux-recovered peak),
   findings, suggestions with before/after and sensitivity bars, tables (impedance, differential pairs, IR drop,
   loops with the after-change L, clearance, AC R), assumptions, thresholds, verification status (SELF-REF rows
   labelled converged, not validated), accuracy limits and per-number provenance; A4 print stylesheet (provenance
   details expanded when printing).

The run is cancellation-safe: `manifest.json` is updated at every step (status and elapsed time, for the UI to poll);
SIGTERM gives `status: cancelled` and exit code 3, failures `status: failed` with the error; `results.json` and
`report.html` appear only when a run completes. Timing of the full first pass on this machine:
`docs/timing/first_pass_mppt-2420-hc.json` (written by `scripts/timing_first_pass.py`; 349 s on an Apple M3, budget
600 s). The smoke profile takes about 20 s on the MPPT board on an idle M3; on a shared, loaded machine expect 2-3x.

Known limits: working voltages from name hints are defaults (override `net_voltages:` in the overrides file);
interface edge times are typical values, not datasheet values (findings on them are capped at medium); crosstalk
(NEXT) is not computed on boards yet; the overshoot is the L di/dt estimate, not a transient simulation.

## Local web UI (`pcb-em-sim ui`)

```bash
~/opt/envs/pcbem/bin/pcb-em-sim ui --runs runs            # prints "Serving on http://127.0.0.1:<port>" and opens the browser
~/opt/envs/pcbem/bin/pcb-em-sim ui --port 8765 --no-browser
```

The UI is served on **127.0.0.1 only** (other `--host` values and non-loopback clients are refused; requests whose
`Host` is not 127.0.0.1 / localhost (DNS rebinding) and state-changing requests from another site's `Origin` get
403) and works fully
offline: FastAPI + uvicorn in the package, a frontend of plain ES modules with no build step and no CDN
(`src/pcb_em_sim/ui/static/`: `app.js`, `board.js` = a small WebGL renderer, `format.js`, `colormaps.js` generated
from matplotlib by `scripts/make_ui_colormaps.py`). It runs in Chrome and Safari on macOS (both checked by the
Playwright gate, `tests/functional/test_J8.py`). The UI never computes physics: it starts the same engine as the CLI
in child processes and shows the numbers of the run folders' JSON files.

- **Upload & run**: drop a `.kicad_pcb` or a Gerber + Excellon `.zip` (optional `.gbrjob`), an optional
  `stackup.yaml` and the datasheet PDFs. Types and sizes are checked in the browser and on the server (board 200 MB,
  zip 500 MB, PDF 100 MB with a `%PDF` header check); zips are validated before import (no `..`, absolute paths or
  links; member count, size and compression-ratio limits). Errors name the file and the problem
  (`notes.txt: unsupported file type '.txt' ...`, `bad.kicad_pcb: parse error at line 3 ...`). The import summary
  shows layer / net / component counts, size, the stackup confidence and every default; the stackup table
  highlights default and CAD-default values and writes the edited values (only those) to `stackup.yaml`; the
  datasheet table links each value to its PDF page (opens in the browser's viewer at `#page=N`), shows the
  confidence and writes confirmed / overridden values (with units, e.g. `650 kHz`) to the run's overrides file.
  Choose the analyses, edit thresholds (written as a `thresholds.yaml` with the changed entries), pick
  smoke / full and start: per-step progress with elapsed times and the log tail update every second; **Cancel**
  sends SIGTERM to the run (status `cancelled`), then terminates its process group.
- **Board**: WebGL view of `geometry.json` (pre-tessellated by the server: 83k triangles for the MPPT board in
  0.15 s) with drag-pan, wheel zoom to the cursor, per-layer visibility and opacity, drills, outline, courtyards and
  reference designators, net search with highlight (`/`), cursor coordinates in mm. Field maps (|J|, IR drop, |H|
  at its height, |E| of the gaps) overlay their layer with a colour bar (unit, min, max, linear / log, viridis /
  cividis / inferno / magma; signed maps use a diverging map) and a hover readout (value, unit, x / y mm). Maps
  are drawn with bilinear interpolation between the solver's cells (*smooth* off shows the raw cells); |J| and IR
  drop are clipped to their layer's copper. Overlapping finding markers are spread on a ring with leader lines. 2D
  cross-section results (|E| or potential with the copper, laminate and plane) open in their own panel.
  Findings are ranked and filterable by severity, physics and net; a click flies to the location, highlights the
  nets, shows the related field map and the provenance panel (tier, method, solver + version, mesh, DOFs,
  frequency, boundary conditions, convergence, entities), the suggestion with its re-simulated before / after,
  rejected alternatives and the sensitivity to assumed inputs.
- **Refine**: *Refine with tier 2* on a finding (enabled only when a recognised hot loop lies inside the finding's
  region, `findings[].tier2_refinable`; otherwise the panel says why), or draw a region (`r`, then drag) and press
  *Refine region*:
  the UI runs `analyse --analyses loops --profile smoke --refine REGION` as a child run `<run>__refine<N>` and shows
  tier 1, tier 2 and their difference (MPPT buck loop: 5.51 nH tier 1 vs 6.00 nH tier 2, +8.8 % in the smoke
  profile). A refinement that does not run (`no_hot_loop`, `not_resolvable`, a failed child run) shows its
  message inline. *Export reference scripts* on a drawn region downloads the MPh / COMSOL Java / PyAEDT scripts of it.
- **Results**: impedance per net class, IR drop per load, loop inductance per hot loop, peak E per clearance,
  AC resistance, differential pairs, tier-1 vs tier-2 refinements, assumptions, thresholds and accuracy limits;
  a row click shows that result's provenance on the board.
- **Runs**: every run folder in `--runs` (UI- or CLI-written) with board, date, profile, analyses, status, run
  time and findings; click to open. Runs whose process died while `running` show as `stale`.
- **Verification**: the newest `runs/benchmarks/benchmarks*.json`, else the packaged record of the last full run,
  with PASS / FAIL / SELF-REF (converged / NOT CONVERGED) labels, date and machine; *Run benchmarks* (quick / full)
  in the background with its log; drop COMSOL / Maxwell reference files (`<id>.csv`, `<id>_<field>.csv` or COMSOL
  `.txt` exports) to get the `verify` table; download the export-reference scripts of one or all benchmarks.
- **Downloads**: `report.html` and the whole run folder as a zip (header bar, for the open run).
- **Keyboard**: `f` fit, `l` layer panel, `/` net search, `1`-`9` toggle a copper layer, `r` draw a region, `n` / `p`
  next / previous finding, `m` cycle field maps, `Esc` clear, `?` help.

Run-folder layout and DOM hooks: `docs/design/interfaces.md` sections 8 and 9. Uploads are kept in
`RUNS/.ui/uploads/<id>/`. Measured on the Apple M3 (`docs/timing/ui_performance.json`, `scripts/ui_tour.py`):
the 4-layer 100 x 100 mm board opens in about 0.4 s and pans / zooms at 60 fps in WebKit (Safari engine, GPU, p95
frame 17 ms); headless Chromium caps `requestAnimationFrame` at about 25 fps even on an empty page, so its
numbers there are a browser limit, not the renderer's. Screenshots: `docs/screenshots/ui_*.png`.

| | |
|---|---|
| ![import](docs/screenshots/ui_01_import.png) | ![finding](docs/screenshots/ui_04_finding.png) |
| ![H map](docs/screenshots/ui_tour_01_H_map.png) | ![cross-section](docs/screenshots/ui_tour_03_cross_section.png) |
| ![results](docs/screenshots/ui_tour_06_refinement.png) | ![verification](docs/screenshots/ui_06_verification.png) |

## Field solvers and verification (`pcb-em-sim benchmarks`)

Three solver tiers below full 3D, each returning numbers with provenance (tier, method, solver version, mesh,
DOFs, boundary conditions, mesh-convergence block, validity range):

| tier | module | what |
|---|---|---|
| 0 | `pcb_em_sim.tier0` | Hammerstad-Jensen microstrip (thickness-corrected), Kirschning-Jansen coupled microstrip, Cohn stripline, IPC-2141 (labelled comparison only), ρL/A and skin-depth R, naive V/gap clearance screen (conservative flag only), Grover/Ruehli loop L, Biot-Savart for filaments. Out-of-range inputs are flagged in `validity`. |
| 1 | `pcb_em_sim.solvers.xsection` / `fem2d` | 2D cross-section FEM (scikit-fem P2 + gmsh): Maxwell C and L matrices, Z0, ε_eff, even/odd Z0, NEXT/FEXT; peak clearance |E| and its location with rounded copper edges (r = t/2) and consistent flux recovery; AC resistance by 2D eddy current (A_z formulation) for single traces, go-return pairs and trace over plane. Richardson indicator in `provenance.convergence`. |
| 1 | `pcb_em_sim.solvers.peec` / `peec_board` | In-house filament PEEC (FastHenry-style): exact Hoer-Love/Ruehli partial inductances, mesh-current solve, L(f) and R(f) from DC up, current distribution, H maps by Biot-Savart (`x,y,z,Hx,Hy,Hz` CSV). Board hot loops: `analyse_loop(board, HotLoop("buck", ("C4", "1", "2"), [("Q1", "2", "3"), ("Q2", "2", "3")]))`, 30-40 mm window, about 13 s (smoke) / 19 s (full) per loop. Accuracy: loop L about 1-2 % at DC and about 3-5 % at 1 MHz until V5b is run against COMSOL/Maxwell. |
| 2 | `pcb_em_sim.solvers.fem3d` / `fem3d_region` | DOLFINx 3D FEM. Wire loop (V5a): N1curl magnetostatics within 2 %. Board regions (`refine_loop`, `analyse --refine`): DC conduction for R, IR drop per terminal and the 3D current, L from the exact energy of that current, N1curl field cross-check, peak-|E| screening, H map, two mesh levels. V5b within 2.8 % of tier 1; MPPT buck loop L_dc 6.30-6.37 nH vs 6.06-6.23 nH tier 1, R_dc within 3 % of the J3 sheet-DC FEM (`R_dc_check`); smoke about 35 s, full 1-2 min. |
| 1 | `pcb_em_sim.solvers.sheet_dc` | 2.5D DC sheet FEM on board copper: all layers of a net coupled through via and through-hole barrels, current/voltage terminals on pads, potential and |J| per layer, IR drop per load, current balance ≤ 1e-9. `model_from_board(board, "GND")` + `pad_terminal(...)`. |

Optional cross-checks for the magnetic cases (V5a, V5b) are reported as extra columns in `provenance.cross_checks`,
never as the primary value: PyPEEC (`pip install pypeec`, MPL-2.0; its tolerance file is shipped in
`src/pcb_em_sim/data/pypeec_tolerance.yaml` under MPL-2.0) and FastHenry, used only if a user-installed
`fasthenry` is on PATH (it is never bundled).

```bash
pcb-em-sim benchmarks --quick --only V5,V8 --json out/j5.json                    # magnetic: about 20-25 s
pcb-em-sim benchmarks --quick --only V1,V2,V3,V4,V6,V7 --json out/bench.json   # maps go to out/maps/
pcb-em-sim benchmarks --list
```

Each case is one JSON-serialisable `ReferenceModel` (geometry, materials, excitations, probes, outputs; the same
object the export-reference scripts turn into COMSOL/PyAEDT models). Cases with an exact or published reference
(V1a, V2, V4a, V6a, V7a) print PASS/FAIL against `src/pcb_em_sim/data/reference_values.json` with the fixed
tolerances (Z0/ε_eff 3 %, DC R/IR 3 %, L 5 %, AC R 10 %, peak E/H 10 %, map L2 10 %). All others are printed as
**SELF-REF** (compared with the tool's own Richardson-extrapolated value; never PASS) until reference files from
COMSOL/Maxwell are verified.

Measured on an Apple M3 (8 cores, 4 worker processes): J4 subset quick profile 28-53 s (the upper value with
other applications using ~2.5 cores; 39 s after the corner grading), full profile 91-189 s depending on load (6 PASS, 0 FAIL, 23/23 SELF-REF converged). The 4-layer MPPT GND net at h = 0.4 mm (198k DOFs) solves in 8.5 s, current
balance 6e-13.

The overview page `docs/verification/index.html` shows both benchmark tables, cross-section field plots, tier-0
vs FEM sweeps and |J| maps. Rebuild it with:

```bash
pcb-em-sim benchmarks --quick --only V1,V2,V3,V4,V6,V7 --json docs/verification/j4_benchmarks_quick.json
pcb-em-sim benchmarks --only V1,V2,V3,V4,V6,V7 --json docs/verification/j4_benchmarks_full.json
python scripts/verification_overview.py
```
The board import cross-check (J2) is at `docs/index.html` and links to this page.

The magnetic page `docs/verification/magnetic.html` (J5) shows the V5/V8 table with the PyPEEC/FastHenry cross-check
columns, the V8b H map against the exact field and the buck hot loop of the primary board (current per layer at DC
and 1 MHz, |H| map 1 mm above the copper, L(f) and R(f)). Rebuild it with
`python scripts/magnetic_overview.py --rerun` (about 1 min).

### Checking against COMSOL / Maxwell (J6)

```bash
pcb-em-sim export-reference --all --out refmodels/       # <id>_model.json + <id>_mph.py / _comsol.java / _pyaedt.py
pcb-em-sim export-reference --run runs/mppt --region 118,77,132,91 --port C4:1:2 --out refmodels/   # a board region
# on the COMSOL / Ansys machine: refmodels/run_all_comsol.sh [mph|java] or python refmodels/run_all_maxwell.py
# runs every script, collects refs_comsol/ or refs_pyaedt/ and verifies (verify.txt / .json / .html)
pcb-em-sim verify --refs refmodels/refs --results bench/benchmarks.json --html verify.html   # exit 1 on any FAIL
```

`verify` also reads COMSOL table (`.txt`) and data exports, converts prefixed units, interpolates maps and turns
SELF-REF rows into PASS/FAIL. Formats and the workflow: [`docs/verification/README.md`](docs/verification/README.md).
The full benchmark profile on this machine (Apple M3, 489 s: 13 PASS, 0 FAIL, 26 SELF-REF converged) is committed
as `docs/verification/benchmarks_full.json` / `.txt`.
