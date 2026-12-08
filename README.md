# pcb-em-sim

**A fast, traceable first-pass electromagnetic field check of a PCB, before you open COMSOL or Ansys Maxwell.**

Give it a board (KiCad 5-9 `.kicad_pcb`, Gerber RS-274X/X2 + Excellon, ODB++ or IPC-2581) and the datasheets of
its parts. It finds the power nets, switching stages, hot loops, high-voltage gaps and fast trace classes, runs a
tiered field analysis on them (closed forms everywhere, Python-native 2D / 2.5D FEM and PEEC where it matters,
local 3D FEM with DOLFINx on flagged regions) and tells you, ranked by impact, **where the problems are and what to
change**: named nets, reference designators, coordinates and layers, the simulated number, the threshold that
triggered it, and a concrete layout change that was re-simulated where cheap (before → after).

Every number comes from a solver or a closed form and carries its provenance: tier, method, solver and version,
mesh / DOFs, frequency, boundary conditions, convergence indicator and the board entities it came from. Defaults,
inferred values and low-confidence datasheet values are listed with their reasons, never silently used. Every
benchmark and every board region can be exported as a COMSOL (MPh / `.java`) or Maxwell (PyAEDT) script whose
output `pcb-em-sim verify` reads back. It is a first-pass tool, **not** a replacement for COMSOL / Maxwell sign-off
or EMC certification.

The CLI and a local web UI (`pcb-em-sim ui`, 127.0.0.1 only, fully offline) drive the same engine and read the
same run folders.

![Board view with a finding selected: |J| map on the 3V3 layer, the finding's nets highlighted, provenance panel](docs/screenshots/ui_04_finding.png)

**Contents:**
[Architecture](#architecture-option-1-tiered) ·
[Install](#install) ·
[Quick start](#quick-start) ·
[Commands](#commands) ·
[Worked example: LibreSolar MPPT 2420 HC](#worked-example-libresolar-mppt-2420-hc) ·
[Accuracy limits per tier](#accuracy-limits-per-tier) ·
[Verification against COMSOL / Maxwell](#verification-against-comsol--maxwell) ·
[Dependencies and licences](#dependencies-and-licences) ·
[Platform notes](#platform-notes) ·
[Repository map](#repository-map) ·
[Development and tests](#development-and-tests)

## Architecture (option 1, tiered)

The tool implements option 1 of the research report (`docs/research/approaches_report.md`): a cheap screen on
everything, accurate 2D / 2.5D solvers on what the screen flags, and 3D FEM only on small regions. Which solver
handles which physics:

| Physics | Tier 0: closed forms (everywhere) | Tier 1: Python-native 2D / 2.5D FEM and PEEC (where it matters) | Tier 2: local 3D FEM, DOLFINx (flagged regions, `--refine`) |
|---|---|---|---|
| DC current density, IR drop | ρL/A per track segment | 2.5D multilayer sheet FEM (scikit-fem P1 + gmsh), all copper layers of a net coupled through via / through-hole barrel resistances, pads as equipotential terminals | 3D DC conduction in the region box: R, IR drop per terminal, 3D current |
| Loop inductance, near H-field of high-di/dt loops | Grover / Ruehli loop L, Biot-Savart of filaments | in-house FastHenry-style filament PEEC on the copper of the loop nets (every layer, via barrels), port sized to the pad footprint, 30-40 mm window; L(f), R(f); Biot-Savart \|H\| maps | L from the energy of the 3D DC current, N1curl (Nédélec + AMS) magnetostatic cross-check, \|H\| map; both tiers side by side |
| Clearance E-field | V/gap screen with a conservative rounded-edge bound (flag only) | 2D cross-section FEM per flagged gap class, rounded copper edges r = t/2, flux-recovered peak \|E\| | peak-\|E\| per volt screening in 3D |
| Trace impedance, crosstalk | Hammerstad-Jensen (thickness-corrected), Kirschning-Jansen coupled microstrip, Cohn stripline; IPC-2141 as a labelled comparison only | 2D cross-section FEM: Maxwell C and L matrices, Z0, ε_eff, even / odd Z0, Zdiff, NEXT / FEXT | — (full-wave is outside option 1) |
| AC resistance | skin-depth R | 2D eddy-current FEM (A_z) per power trace class at the switching harmonics | — |
| Datasheets | pdfplumber text + tables, unit-aware patterns, page / bbox / confidence per value; optional Claude layer that only proposes values whose cited text matches the PDF | | |

The research trial code (J1) was moved into the package and cleaned (`pcb_em_sim.tier0`, `pcb_em_sim.solvers.*`,
`pcb_em_sim.verification`); nothing imports from `docs/research/`.

## Install

The reference install is a conda-forge environment created **in user space** (no root, no Homebrew, no system
Python changes) with micromamba from the pinned [`environment.yml`](environment.yml), which pins every package
(conda part `name=version`, pip part `name==version`) and never uses Anaconda's commercial `defaults` channel
(`nodefaults`). It needs about 3 GB of disk (environment plus package cache; 318 packages, 489 MB download on
macOS) and took 4.3 minutes here including the quick benchmarks (longer on a slow network). Run the commands from the
repository checkout (the folder that contains `environment.yml`).

`PCBEM_OPT` is the install root (default `~/opt`): micromamba goes to `$PCBEM_OPT/bin`, the environment to
`$PCBEM_OPT/envs/pcbem`. The locked tests and the scripts expect `~/opt/envs/pcbem/bin/python` unless you set
`PCBEM_PYTHON`.

### macOS (Apple Silicon, osx-arm64)

Copy and paste as one block. This exact block was run verbatim from a clean clone into a new install root on this
machine (`scripts/fresh_install_check.sh`: Apple M3, macOS 26.6, 2026-12-08, exit 0 in 260 s, ending
`13 passed, 0 failed; 26 SELF-REF rows`); the log, with the two problems the earlier attempts found and fixed
(the `defaults` channel, `hypre` 3.2.1 missing on linux-64), is
[`docs/install/install_log_macos.txt`](docs/install/install_log_macos.txt).

<!-- install:macos:begin -->
```bash
# macOS on Apple Silicon (osx-arm64). User space only: no root, no Homebrew, nothing outside $PCBEM_OPT.
# Run from the repository checkout (the folder that contains environment.yml).
uname -m                                         # must print arm64
export PCBEM_OPT="${PCBEM_OPT:-$HOME/opt}"       # install root; the tests expect $HOME/opt/envs/pcbem
export MAMBA_ROOT_PREFIX="$PCBEM_OPT/mamba"      # micromamba package cache
mkdir -p "$PCBEM_OPT/bin"
curl -Ls https://micro.mamba.pm/api/micromamba/osx-arm64/latest | tar -xj -C "$PCBEM_OPT" bin/micromamba
export PATH="$PCBEM_OPT/bin:$PATH"
micromamba --version
micromamba create -y -p "$PCBEM_OPT/envs/pcbem" -f environment.yml
export PATH="$PCBEM_OPT/envs/pcbem/bin:$PATH"   # python, pip and pcb-em-sim of the new environment
python -m pip install --no-deps -e .
python -m playwright install chromium webkit     # browsers for the UI tests only
pcb-em-sim --version
pcb-em-sim doctor
pcb-em-sim benchmarks --quick                    # ends with "N passed, 0 failed; ..."
```
<!-- install:macos:end -->

Intel Macs (osx-64) are not tested; the same block with `osx-64` in the URL is expected to work if conda-forge
has every pinned version for osx-64.

### Linux and Windows 11 via WSL2 (linux-64)

> **Not run here.** This machine is macOS; the Linux / WSL2 block below is documented from the same
> `environment.yml` but has **not been executed on Linux**. Haixiao must spot-check it (on a Linux host, in WSL2,
> or with the Docker file in [`docker/linux-spotcheck/`](docker/linux-spotcheck/), also untested here). What was
> checked here: the conda part of `environment.yml` solves for linux-64 and linux-aarch64 with
> `micromamba create --dry-run --platform ...` (log at the end of `docs/install/install_log_macos.txt`).

Prerequisites: `curl`, `bzip2` (for `tar -j`) and `git`, present on standard Ubuntu / Debian images
(`sudo apt install curl bzip2 git` otherwise). On WSL2 keep the checkout in the Linux file system (`~/...`), not
under `/mnt/c` (10x slower I/O).

<!-- install:linux:begin -->
```bash
# Linux x86_64 or Windows 11 + WSL2 (Ubuntu 22.04 / 24.04): linux-64. User space only, nothing outside $PCBEM_OPT.
# Run from the repository checkout (the folder that contains environment.yml).
uname -m                                         # must print x86_64
export PCBEM_OPT="${PCBEM_OPT:-$HOME/opt}"       # install root; the tests expect $HOME/opt/envs/pcbem
export MAMBA_ROOT_PREFIX="$PCBEM_OPT/mamba"      # micromamba package cache
mkdir -p "$PCBEM_OPT/bin"
curl -Ls https://micro.mamba.pm/api/micromamba/linux-64/latest | tar -xj -C "$PCBEM_OPT" bin/micromamba
export PATH="$PCBEM_OPT/bin:$PATH"
micromamba --version
micromamba create -y -p "$PCBEM_OPT/envs/pcbem" -f environment.yml
export PATH="$PCBEM_OPT/envs/pcbem/bin:$PATH"   # python, pip and pcb-em-sim of the new environment
python -m pip install --no-deps -e .
python -m playwright install chromium webkit     # browsers for the UI tests only
pcb-em-sim --version
pcb-em-sim doctor
pcb-em-sim benchmarks --quick                    # ends with "N passed, 0 failed; ..."
```
<!-- install:linux:end -->

- **Browser libraries on Linux**: if Playwright's Chromium / WebKit miss system libraries, run
  `sudo "$PCBEM_OPT/envs/pcbem/bin/python" -m playwright install-deps chromium webkit` once (needs root; only for
  the UI tests, not for the tool).
- **WSL2 and the UI**: start it with `pcb-em-sim ui --no-browser --port 8765` and open `http://127.0.0.1:8765` in the
  Windows browser (WSL2 forwards localhost by default).
- **linux-aarch64** (ARM servers, Raspberry Pi 5, WSL on ARM): replace `linux-64` by `linux-aarch64` in the curl URL;
  `uname -m` prints `aarch64`. The pinned conda packages solve for linux-aarch64 (dry run above), but nothing was run
  there.

### Using the environment

The block puts the environment first on `PATH` for that shell only. In a new shell, call the tools by full path
(`~/opt/envs/pcbem/bin/pcb-em-sim`) or put the environment first on `PATH` again:

```bash
export PATH="$HOME/opt/envs/pcbem/bin:$PATH"     # then: pcb-em-sim --version
```

(`micromamba activate` also works after `eval "$(~/opt/bin/micromamba shell hook -s bash)"`.) The DOLFINx JIT
needs the environment's C compiler; the tool prepends `sys.prefix/bin` to `PATH` itself, so no activation is needed.

### pip-only path (tier 0 / tier 1 and the UI, no DOLFINx)

DOLFINx is not on PyPI. Without conda, everything except tier 2 installs with pip into any CPython 3.10-3.12:

```bash
python3.12 -m venv ~/opt/venvs/pcbem-pip
~/opt/venvs/pcbem-pip/bin/python -m pip install -e ".[core,ui]" -c scripts/constraints-pip.txt   # 55 pinned packages
~/opt/venvs/pcbem-pip/bin/pcb-em-sim doctor                                                     # "Tier 2 (DOLFINx): not available"
```

What it loses: **tier 2 only.** `analyse --refine` stops with "--refine needs tier 2 (DOLFINx), which is not
installed in this environment"; the tier-2 benchmark rows (V5a / V5b `L_dc_tier2`) are printed as `NOT RUN` (not a
failure); the automatic refinement of the full profile is listed in `refinements_not_run` with status
`tier2_unavailable` and the run completes; a *Refine* started from the UI shows the error of its child run inline. Import, datasheets, tier 0, tier 1, findings with re-simulated suggestions, the report, `verify`,
`export-reference` and the UI all work. This path is checked by `scripts/check_pip_install.py`
(log: [`docs/design/pip_install_check.log`](docs/design/pip_install_check.log)). Add `".[dev]"` for pytest and
Playwright.

### Browsers for the UI tests

The UI itself only needs a browser you already have (Chrome or Safari on macOS). The headless UI tests
(`tests/functional/test_J8.py`, `scripts/ui_tour.py`) use Playwright's own browsers, installed once per user into
`~/Library/Caches/ms-playwright` (macOS) or `~/.cache/ms-playwright` (Linux):

```bash
~/opt/envs/pcbem/bin/python -m playwright install chromium webkit
```

### Optional validators: PyPEEC and FastHenry (user-installed)

- **PyPEEC** 5.8.0 (MPL-2.0), an independent PEEC solver used as an extra cross-check column for the magnetic
  benchmarks (V5a, V5b). Its Qt / VTK viewer stack (about 1 GB) is not needed; install the lean, pinned set:
  `~/opt/envs/pcbem/bin/python -m pip install --no-deps -r scripts/requirements-crosscheck.txt`.
- **FastHenry** is **never bundled or installed** by this project: its licence (FastFieldSolvers distribution of the
  MIT original) does not allow redistribution with this tool, and Haixiao's decision #14 makes it an optional,
  user-installed validator only. If you build it yourself and put `fasthenry` on `PATH`, the magnetic benchmarks
  add its numbers as a cross-check column (`provenance.cross_checks`); without it they say "not installed".

Cross-checks are extra columns, never the primary value.

## Quick start

```bash
export PATH="$HOME/opt/envs/pcbem/bin:$PATH"
pcb-em-sim analyse examples/boards/mppt-2420-hc/mppt-2420-hc.kicad_pcb --datasheets examples/datasheets \
    --profile smoke --out runs/mppt_smoke          # about 20-60 s on an Apple M3
open runs/mppt_smoke/report.html                   # Linux: xdg-open; WSL: explorer.exe "$(wslpath -w runs/mppt_smoke/report.html)"
pcb-em-sim ui --runs runs                          # the same run in the web UI
```

## Commands

`pcb-em-sim --help` lists them; every command has `--help`. `python -m pcb_em_sim ...` is the same as
`pcb-em-sim ...`. Exit codes: 0 ok, 1 a benchmark / verify row failed or an error, 2 bad usage or a command not available, 3 cancelled
(`analyse`). Contract of every command, JSON schema and run-folder file: [`docs/design/interfaces.md`](docs/design/interfaces.md).

| Command | What it does |
|---|---|
| `import BOARD` | import a board into the unified SI model and print its summary (stackup with flagged defaults) |
| `datasheets PDF_OR_DIR...` | extract key parameters from datasheets with page / bbox provenance |
| `analyse BOARD` (`analyze`) | the tiered first pass; writes a run folder with `results.json` and `report.html` |
| `compare RUN_A RUN_B` | before / after a design change: findings diff, result deltas, per-layer field-map differences |
| `benchmarks` | run the verification suite V1-V8 |
| `verify --refs DIR` | compare benchmark results with COMSOL / Maxwell reference files |
| `export-reference` | write MPh / COMSOL Java / PyAEDT scripts for a benchmark or a board region |
| `ui` | start the local web UI on 127.0.0.1 |
| `doctor` | show dependency versions and which tiers can run here |

### `import` — board model

```bash
pcb-em-sim import examples/boards/mppt-2420-hc/mppt-2420-hc.kicad_pcb
pcb-em-sim import examples/boards/esp32-poe-m1/Gerbers --stackup my_stackup.yaml --json board.json --preview layers.png
pcb-em-sim import board.zip                  # Gerber + Excellon zip (stackup from the .gbrjob if present)
pcb-em-sim import board_odb.tgz              # ODB++ folder or .tgz; IPC-2581 .xml works the same way
```

Output for the primary board (abridged):

```
Board    mppt-2420-hc  (kicad 20171130, examples/boards/mppt-2420-hc/mppt-2420-hc.kicad_pcb)
Size     100.000 x 100.000 mm, thickness 1.600 mm [file]
Counts   4 copper layers, 99 nets, 172 footprints, 440 pads, 282 vias, 1263 tracks, 38 zones
Stackup (top -> bottom), confidence: default:
  layer            type         thickness     er   tan d  material   source
  Top              copper         35.0 um                            default *  copper 3309.1 mm2
  dielectric 1     dielectric    486.7 um    4.4    0.02  FR4        default *
  ...
Assumptions (13, * = default value not read from the input):
  - copper_thickness[Top] = 3.5e-05 m: the input has no stackup data; report default 35 µm (1 oz) copper
  - er[dielectric 1] = 4.4 : the input has no stackup data; report default FR-4 relative permittivity εr 4.4
  ...
Imported in 0.81 s
```

KiCad files are read by the package's own s-expression parser (KiCad 5 to 9, including `(setup (stackup ...))`);
Gerber / Excellon by gerbonara with the stackup from the `.gbrjob`, a `stackup.yaml` or the report's defaults
(FR-4 εr 4.4, tan δ 0.02, 1.6 mm, 35 µm copper). Every value not read from the input is an assumption with its
reason. The J2 cross-check page (KiCad vs Gerber copper area per layer within 1 %) is `docs/index.html`.

### `datasheets` — extraction with page-level provenance

```bash
pcb-em-sim datasheets examples/datasheets \
    --board examples/boards/mppt-2420-hc/mppt-2420-hc.kicad_pcb \
    --out run/ --html run/datasheet_review.html
pcb-em-sim datasheets lm5107.pdf --overrides run/datasheet_overrides.yaml --no-llm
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

### `analyse` — the first pass

```bash
B=examples/boards/mppt-2420-hc/mppt-2420-hc.kicad_pcb
pcb-em-sim analyse $B --datasheets examples/datasheets --profile smoke --out runs/mppt_smoke      # about a minute
pcb-em-sim analyse $B --datasheets examples/datasheets --out runs/mppt_full                      # full profile (default), ~7 min on an M3
pcb-em-sim analyse $B --datasheets examples/datasheets --analyses dc,loops --thresholds my_thresholds.yaml \
    --stackup my_stackup.yaml --overrides run/datasheet_overrides.yaml --out runs/mppt_dc_loops
pcb-em-sim analyse $B --datasheets examples/datasheets --analyses loops --profile smoke \
    --refine 121.34,76.88,128.65,88.65 --out runs/mppt_refine                                  # tier 2 on a region (mm)
pcb-em-sim analyse $B --datasheets examples/datasheets --analyses dc,thermal,pdn --profile smoke \
    --out runs/mppt_thermal_pdn                                                               # thermal map + PDN |Z(f)|, ~40 s
pcb-em-sim analyse $B --datasheets examples/datasheets --analyses loops --profile smoke \
    --refine finding:loops:loop_L:buck_Q1_Q2_commutation:1MHz --out runs/mppt_refine_f       # tier 2 on a finding
```

Profiles: `smoke` (coarse meshes, the commutation loops only, no automatic refinement; for tests and a quick look)
and `full` (the default: finer meshes, gate-drive loops, every loop re-simulated, automatic tier-2 refinement of the
top commutation-loop finding). `--analyses` picks from `dc,loops,clearance,impedance,acr`; `--workers 0` runs
everything in one process. Thresholds live in one file, `src/pcb_em_sim/config/thresholds.yaml`; `--thresholds FILE`
overrides any entry and the report lists the values used.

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
   process).
3. **Findings** against `config/thresholds.yaml`: IR drop % of rail, current density (outer / inner), commutation and
   gate loop L, overshoot L di/dt, peak E (outer / inner), impedance deviation against the interface target,
   Rac/Rdc. Severity high (>= 2x the threshold), medium (>= 1x), low (>= 0.8x), info (notes: logic nets with only a
   default edge time and no impedance requirement, electrically short pairs, below-threshold loop improvements).
   Ranked by severity and impact; each names nets, location, layer, value, threshold, the result id with full
   provenance and, where an assumed input enters, its **sensitivity** (stage current, gap voltage) as a value range.
   Suggestions are concrete and, where cheap, **re-simulated**: widen the hot-spot track, fill free copper or add
   stitching vias (sheet DC re-solve; a change that does not help is reported as a rejected alternative), widen a
   gap (2D FEM), change a trace width or pair gap (2D FEM), move the loop capacitor towards the switches (PEEC with
   the copper re-poured, small signal parts in the way named); when the move is blocked or gains < 3 %, an extra
   100 nF placed where the input rail and ground copper meet next to the switches, re-simulated as the PEEC port;
   when a DC neck's local fix does not help, a parallel path on the nearest layer with room (4 stitching vias at its
   ends) is re-simulated and adopted only if it helps.
4. **Refinement** (`--refine x0,y0,x1,y1` in mm or `finding:<id>`; automatic for the top commutation-loop finding
   in the full profile): DOLFINx tier 2 on the hot loop inside the region (box with a margin of 3x the stack height,
   meshed by gmsh), `refinements[]` with tier-1 / tier-2 values, `difference_pct` and both provenances. Gate-drive
   loops are not sent to tier 2 (its 0.4 mm hex grid opens 0.25 mm traces; listed in `refinements_not_run` with the
   reason), and a tier-2 solve that does not connect the loop is rejected instead of reported.
5. **Thermal and PDN** (on request: `--analyses ...,thermal,pdn`; the UI ticks them by default):
   - `thermal`: the copper Joule heat of every sheet-DC solution (J²ρ per FEM element plus the barrels' I²R) heats a
     2.5D model of the whole board with the same scikit-fem / gmsh code: one temperature sheet per copper layer
     (in-plane conductance from its copper fill and its share of the laminate, FR-4 anisotropic 0.8 / 0.3 W/mK),
     through-plane FR-4 and via-barrel conductances between the sheets, convection (h 10 / 5 W/m²K top / bottom)
     and radiation (ε 0.9) on both faces, copper TCR coupled (ρ(T) at fixed current, Picard). Outputs: `T_rise`
     per layer (K) with provenance, maps `T_<layer>` (quantity `T`), `tables.thermal`, the IR drop at the operating
     temperature (`ir_drop:<net>:hot`), and a hot-spot finding over `thermal_rise_max` (20 K) with re-simulated
     changes (2 oz copper; thermal vias of the hot net to its copper on the other layers). Only copper Joule heat is
     a source; add part losses with `component_power_w: {Q1: 1.5}` in the `--overrides` file.
   - `pdn`: every power rail whose plane overlaps a ground plane on an adjacent layer (≥ 200 mm²) is a plane-pair
     cavity (2.5D Helmholtz FEM, open edges; a plane between two ground planes is two cavities in parallel). The
     rail's decoupling capacitors (value from the footprint value field; ESR / body ESL by package, flagged;
     mounting inductance of the via pair μ0 h/π ln(s/r); pad-to-via traces 0.5 nH/mm), the regulator as R-L
     (1 % load regulation / I_out, bandwidth f_sw/10 from its datasheet) and the port at the load IC's supply pin
     via give |Z(f)| over 10 kHz - 1 GHz (121 log points smoke, 201 full). Target impedance = V × 3 % ripple /
     (0.5 × rail current), checked up to 100 MHz (a rail feeding a switching stage: up to its edge knee 0.35 /
     t_rise). Cavity resonances: FEM eigenmodes of the real plane shape and the analytic f_mn of its bounding box.
     A peak over the target is a finding with a re-simulated after curve: add a capacitor at the pin (value from
     the peak's series resonance, best of the tried values, voltage-rated package limits) or move the farthest
     capacitor there (never the local decap of another IC). `tables.pdn_impedance` holds the arrays. Overrides:
     `decaps: {C21: {c_f: 6.0e-6, esr_ohm: 0.004, esl_h: 0.6e-9}}` (datasheet values), `pdn_target_ohm: {+3V3: 0.1}`.
6. **report.html**: one self-contained file (no external resources) with per-layer |J| / IR-drop maps, |H| maps,
   per-layer |E| maps of the high-voltage gaps, a 2D |E| cross-section per clearance solve, findings, suggestions
   with before/after and sensitivity bars, tables (impedance, differential pairs, IR drop, loops, clearance, AC R,
   temperature rise per layer), the PDN |Z(f)| plots with target, band limit and cavity modes,
   assumptions, thresholds, verification status (SELF-REF rows labelled converged, not validated), accuracy limits
   and per-number provenance; A4 print stylesheet.

The run is cancellation-safe: `manifest.json` is updated at every step (status and elapsed time, for the UI to poll);
SIGTERM gives `status: cancelled` and exit code 3, failures `status: failed` with the error; `results.json` and
`report.html` appear only when a run completes.

Known limits: working voltages from name hints are defaults (override `net_voltages:` in the overrides file);
interface edge times are typical values, not datasheet values (findings on them are capped at medium); crosstalk
(NEXT) is computed in the 2D solver and the V3 benchmark but not reported on boards yet; the overshoot is the
L di/dt estimate, not a transient simulation.

### `benchmarks` — verification suite V1-V8

```bash
pcb-em-sim benchmarks --quick                                   # all cases, coarse levels, about 1.5 min on an M3
pcb-em-sim benchmarks --json runs/benchmarks/benchmarks.json    # full profile, ~8 min; the UI shows the newest file
pcb-em-sim benchmarks --quick --only V5,V8 --json out/j5.json   # magnetic cases only, about 20-25 s
pcb-em-sim benchmarks --list
```

Nice-to-have physics have their own benchmarks with an exact closed form and **their own 5 % tolerance** (the V1-V8
tolerances are unchanged): **T1** (2.5D heat spreading: uniformly heated 35 µm strip as a 1D fin with both ends at
ambient, the same fin with the copper TCR coupled, a heated disc with its rim at ambient, two strips coupled
through a dielectric, all within 0.04 %) and **P1** (100 × 60 mm plane pair, d 0.487 mm, εr 4.4: modes f10, f01,
f11 from the FEM eigenproblem within 0.015 % of c/(2√εr)·√((m/a)²+(n/b)²), the swept |Z| peak near f10 within
0.4 %, |Z(10 kHz)| vs 1/(2πfC) within 0.001 %, radial spreading impedance of a via in a shorted disc within
0.4 %). `pcb-em-sim benchmarks --quick --only T1,P1` takes about 10 s; they have no COMSOL export (the
references are exact).

Every case is solved on three mesh levels. Cases with an exact or published reference (V1a, V2, V4a, V5a, V6a,
V7a, V8a, V8b) print PASS / FAIL against `src/pcb_em_sim/data/reference_values.json` with the fixed tolerances
(Z0 / ε_eff 3 %, DC R / IR drop 3 %, loop L 5 %, AC R 10 %, peak E / H 10 %, map L2 10 %). All others are
**SELF-REF**: compared with the tool's own Richardson-extrapolated value and shown as "converged", **never as
validated or PASS**, until COMSOL / Maxwell reference files for them have been run through `verify`. The last line
is the summary, e.g. `13 passed, 0 failed; 26 SELF-REF rows (26 converged within tolerance; self-referenced, not
validated against COMSOL/Maxwell)`. Exit code 1 on any FAIL. Record of the full profile on this machine:
[`docs/verification/benchmarks_full.txt`](docs/verification/benchmarks_full.txt); overview pages
`docs/verification/index.html` (cross-sections, tier-0 vs FEM sweeps, |J| maps) and
`docs/verification/magnetic.html` (V5 / V8 with the PyPEEC / FastHenry columns).

### `export-reference` and `verify` — checking against COMSOL / Maxwell

```bash
pcb-em-sim export-reference --all --out refmodels/          # <id>_model.json + <id>_mph.py / _comsol.java / _pyaedt.py
pcb-em-sim export-reference --benchmark V5b --out refmodels/
pcb-em-sim export-reference --run runs/mppt_full --region 118,77,132,91 --port C4:1:2 --out refmodels/   # a board region
# on the COMSOL / Ansys machine: refmodels/run_all_comsol.sh [mph|java] or python refmodels/run_all_maxwell.py
pcb-em-sim verify --refs refmodels/refs --results runs/benchmarks/benchmarks.json --html verify.html   # exit 1 on any FAIL
pcb-em-sim verify --refs docs/verification/example_refs      # runs benchmarks --quick first when --results is omitted
```

The scripts are written the way a COMSOL / Ansys user would write them by hand (one section per geometry,
material, physics, mesh, study and probe step, SI units, comments) and write `refs/<id>.csv` (+ maps) in the
documented format. `verify` also reads COMSOL table (`.txt`) and data exports, converts prefixed units, interpolates
maps (relative L2 on a 41 x 41 grid excluding points within 0.2 mm of conductors, peak error and peak-location
distance), prints the PASS / FAIL table and `N passed, M failed`, and turns SELF-REF rows into PASS / FAIL.
Formats and the workflow: [`docs/verification/README.md`](docs/verification/README.md).

### `compare` — before / after a design change

```bash
pcb-em-sim compare runs/mppt_35um runs/mppt_70um --out runs/cmp_copper     # about 3 s; --no-html: JSON + maps only
open runs/cmp_copper/compare.html
```

Compares two finished run folders without solving anything: every number is a value from one of the two
`results.json` files or arithmetic on two of them.

- **Findings** are matched within the same physics and result quantity: an identical finding id (ids are stable
  between runs of the same board) first, else net overlap and location (within 15 mm, same layer preferred).
  Each pair is *changed* (value moved by ≥ 1 %, severity changed or moved > 0.5 mm) or *unchanged*; unmatched A
  findings are *resolved* (with run B's value of the same result, e.g. now below the threshold), unmatched B
  findings *new*.
- **Results** are matched by id, else by quantity + nets + scenario + loop: `result_diffs` rows `{quantity, id_a,
  id_b, a, b, unit, delta_pct, location, better}`, IR drop first; re-simulated suggestion scenarios are kept apart.
- **Field maps**: per copper layer and quantity, B is resampled onto A's grid (normalised bilinear; identity on the
  same grid) and written as `maps/diff_<map>.json` (signed B − A, SI unit) and `maps/rel_<map>.json`
  (100 (B − A) / |A| where |A| ≥ 1 % of its maximum), with peak change, relative L2 of the difference and the
  locations of the largest increase / decrease.
- **Inputs**: board file, settings, stackup (copper by name, dielectrics by position), thresholds and defaults that
  differ, so the cause of the deltas is on the same page.

Outputs: `compare.json` (`schema: "pcbem.compare/1"`, [`interfaces.md` section 10](docs/design/interfaces.md)), the
map files and a self-contained `compare.html` (A and B maps on one shared viridis / cividis scale next to the
diverging B − A and relative maps, with the board outline and pads). In the UI: tick two runs in **Runs** and press
*Compare selected*, use the **Compare** tab, or open `http://127.0.0.1:<port>/?compare=RUN_A,RUN_B`.

### `ui` — local web UI

```bash
pcb-em-sim ui --runs runs                    # prints "Serving on http://127.0.0.1:<port>" and opens the browser
pcb-em-sim ui --port 8765 --no-browser
```

The UI is served on **127.0.0.1 only** (other `--host` values and non-loopback clients are refused; requests whose
`Host` is not 127.0.0.1 / localhost (DNS rebinding) and state-changing requests from another site's `Origin` get
403) and works fully offline: FastAPI + uvicorn in the package, a frontend of plain ES modules with no build step and
no CDN (`src/pcb_em_sim/ui/static/`: `app.js`, `board.js` = a small WebGL renderer, `format.js`, `colormaps.js`
generated from matplotlib by `scripts/make_ui_colormaps.py`). It runs in Chrome and Safari on macOS (both checked by
the Playwright gate, `tests/functional/test_J8.py`). **The UI never computes physics**: it starts the same engine as
the CLI in child processes and shows the numbers of the run folders' JSON files.

- **Upload & run**: drop a `.kicad_pcb` or a Gerber + Excellon `.zip` (optional `.gbrjob`), an optional
  `stackup.yaml` and the datasheet PDFs. Types and sizes are checked in the browser and on the server (board 200 MB,
  zip 500 MB, PDF 100 MB with a `%PDF` header check); zips are validated before import (no `..`, absolute paths or
  links; member count, size and compression-ratio limits). Errors name the file and the problem
  (`notes.txt: unsupported file type '.txt' ...`, `bad.kicad_pcb: parse error at line 3 ...`). The import summary
  shows layer / net / component counts, size, the stackup confidence and every default; the stackup table
  highlights default values and writes the edited values to `stackup.yaml`; the datasheet table links each value to
  its PDF page, shows the confidence and writes confirmed / overridden values to the run's overrides file. Choose
  the analyses, edit thresholds, pick smoke / full and start: per-step progress with elapsed times and the log tail
  update every second; **Cancel** sends SIGTERM to the run (status `cancelled`).
- **Board**: WebGL view of `geometry.json` with drag-pan, wheel zoom to the cursor, per-layer visibility and
  opacity, drills, outline, courtyards and reference designators, net search with highlight (`/`), cursor
  coordinates in mm. Field maps (|J|, IR drop, |H| at its height, |E| of the gaps) overlay their layer with a colour
  bar (unit, min, max, linear / log, viridis / cividis / inferno / magma; signed maps use a diverging map) and a
  hover readout (value, unit, x / y mm); |J| and IR drop are clipped to their layer's copper. 2D cross-section
  results open in their own panel. Findings are ranked and filterable by severity, physics and net; a click flies to
  the location, highlights the nets, shows the related field map and the provenance panel, the suggestion with its
  re-simulated before / after, rejected alternatives and the sensitivity to assumed inputs.
- **Refine**: *Refine with tier 2* on a finding (enabled only when a recognised hot loop lies inside the finding's
  region), or draw a region (`r`, then drag) and press *Refine region*: the UI runs `analyse --analyses loops
  --profile smoke --refine REGION` as a child run and shows tier 1, tier 2 and their difference. *Export reference
  scripts* on a drawn region downloads the MPh / COMSOL Java / PyAEDT scripts of it.
- **Results**: impedance per net class, IR drop per load, loop inductance per hot loop, peak E per clearance,
  AC resistance, differential pairs, tier-1 vs tier-2 refinements, assumptions, thresholds and accuracy limits;
  a row click shows that result's provenance on the board.
- **Runs**: every run folder in `--runs` (UI- or CLI-written) with board, date, profile, analyses, status, run
  time and findings; click to open. Runs whose process died while `running` show as `stale`. Tick two finished
  runs and press *Compare selected* to compare them.
- **Compare** (`/?compare=RUN_A,RUN_B`): the server runs `pcb-em-sim compare` on demand (cached under
  `RUNS/.ui/compare/`) and shows its `compare.json`: three board views of run A, run B (shared colour scale) and
  B − A (diverging) or the relative difference, with synced pan / zoom and a hover readout in every panel
  (A, B, B − A and the relative %, with the point's x / y in mm, plus a cursor ring at the same point in the other
  two panels); linear / log colour scale for A and B and linear / symmetric-log for B − A; a per-layer table of the
  map differences (click a cell to show that layer); clicking a finding or a result delta opens the full provenance
  of both runs side by side (tier, method, solver and version, mesh, DOFs, frequency, boundary conditions,
  convergence, entities); the inputs that differ, the findings diff (click flies all three views to the finding and shows its
  map) and the result deltas (IR drop, current density, loop L, ...); links to `compare.html`.
- **Verification**: the newest `runs/benchmarks/benchmarks*.json`, else the packaged record of the last full run,
  with PASS / FAIL / SELF-REF labels; *Run benchmarks* (quick / full) in the background; drop COMSOL / Maxwell
  reference files to get the `verify` table; download the export-reference scripts of one or all benchmarks.
- **Downloads**: `report.html` and the whole run folder as a zip.
- **Keyboard**: `f` fit, `l` layer panel, `/` net search, `1`-`9` toggle a copper layer, `r` draw a region, `n` / `p`
  next / previous finding, `m` cycle field maps, `Esc` clear, `?` help; in Compare `f` fit and `d` signed /
  relative difference.

Measured on the Apple M3 (`docs/timing/ui_performance.json`, `scripts/ui_tour.py`): the 4-layer 100 x 100 mm board
opens in about 0.4 s and pans / zooms at 60 fps in WebKit (Safari engine, p95 frame 17 ms); headless Chromium caps
`requestAnimationFrame` at about 25 fps even on an empty page, so its number there is a browser limit.

### `doctor`

```bash
pcb-em-sim doctor          # versions of every dependency group and "Tier 2 (DOLFINx): available / not available"
pcb-em-sim doctor --json
```

## Worked example: LibreSolar MPPT 2420 HC

The primary example board is the [LibreSolar MPPT 2420 HC](https://github.com/LibreSolar/mppt-2420-hc) solar charge
controller: 4 layers, 100 x 100 mm, KiCad 5 format, a 20 A synchronous buck (two MOSFETs Q1 / Q2 driven by an
LM5107 half-bridge driver, input up to 100 V) plus an LMR16006 auxiliary buck. Board, licence and datasheet sources:
[`examples/SOURCES.md`](examples/SOURCES.md).

### 1. Commands

```bash
export PATH="$HOME/opt/envs/pcbem/bin:$PATH"
B=examples/boards/mppt-2420-hc/mppt-2420-hc.kicad_pcb
pcb-em-sim import $B                                                   # 4 layers, 99 nets, 172 footprints, 13 defaults
pcb-em-sim datasheets examples/datasheets --board $B --out runs/mppt_ds --html runs/mppt_ds/review.html
pcb-em-sim analyse $B --datasheets examples/datasheets --out runs/mppt_full                  # full profile: 420 s
pcb-em-sim analyse $B --datasheets examples/datasheets --analyses loops --profile smoke \
    --refine 121.34,76.88,128.65,88.65 --out runs/mppt_refine                                # tier 2 on the buck loop: 64 s
open runs/mppt_full/report.html
pcb-em-sim ui --runs runs
```

The import flags 13 defaults: the KiCad 5 file has no stackup, so copper thickness (35 µm), dielectric thickness
(1.6 mm board split over 3 layers), εr 4.4 and tan δ 0.02 are the report's FR-4 defaults, highlighted in the report
and the UI's stackup table (edit them there or pass `--stackup`). The datasheets give 19 selected values (LM5107
rise / fall times and driver supply range, LMR16006X 700 kHz switching frequency and current limits), none below
the review threshold. Recognition finds 2 switching stages, 4 hot loops (2 commutation, 2 gate-drive), 7 IR-drop
paths, 119 high-voltage gaps and 7 trace classes; the 20 A stage current comes from fuse F1 (25 A / 1.25) and is
an assumption with a sensitivity range.

### 2. What the findings say

Full profile, Apple M3, 420 s wall time (budget 600 s; record:
[`docs/timing/first_pass_mppt-2420-hc.json`](docs/timing/first_pass_mppt-2420-hc.json)): **18 findings (2 high,
9 medium, 4 low, 3 info), 9 with a re-simulated after value**. The committed report is
[`docs/analysis/mppt-2420-hc_full/report.html`](docs/analysis/mppt-2420-hc_full/report.html). The top of the list,
with the before → after numbers of the re-simulated change:

| # | Severity | Finding (simulated value vs threshold) | Suggested change | Before → after (re-simulated) |
|---|---|---|---|---|
| 1 | high | \|J\| 74 A/mm² on `/DC/DC/SHUNT_DCDC_P`, inner layer 3V3, at (130.90, 81.10) mm, 20 A (limit 25 A/mm² inner) | fill the free 3V3 area within 1.5 mm of the neck (1.0 mm² of copper, remove the thermal-relief spokes) | 74.2 → 64.8 A/mm² (−12.7 %); IR drop 19.6 → 19.5 mV |
| 2 | high | \|J\| 107 A/mm² on `/BAT+`, Top, at (144.40, 131.20) mm (limit 50 A/mm² outer) | parallel `/BAT+` path on 3V3 over (140.4..148.0, 127.2..135.2) mm, 45 mm², stitched with 4 vias (0.3 mm) at each end; filling copper at the neck was re-simulated and rejected (107 → 107) | 107 → 92.6 A/mm² (−13.6 %); IR drop 10.3 → 9.52 mV |
| 3 | medium | \|J\| 99 A/mm² on `VBUS`, Top, at (146.80, 113.80) mm | parallel `VBUS` path on 3V3, 41 mm², 4 + 4 vias | 99.5 → 91.4 A/mm² (−8.1 %); IR drop 26.8 → 26.3 mV |
| 4 | medium | \|J\| 93 A/mm² on `/DCDC_HV+`, Top, at (122.80, 88.60) mm | 4 stitching vias (0.3 mm) between Top and 3V3 next to the hot spot | 92.8 → 88.7 A/mm² (−4.4 %) |
| 5 | medium | gate-drive loop U1 HO → R1 → Q1 → HS return: 17.4 nH at 1 MHz (limit 10 nH) | route the return (`/DC/DC/SW_NODE`) alongside the 18 mm drive track from the Q1 source pin to U1.6, move R1 next to the Q1 gate | (geometry change named; not re-simulated) |
| 7 | medium | peak \|E\| 1.19 kV/mm in the 0.25 mm gap `Net-(D14-Pad2)` – `GND`, Bottom, at (120.47, 86.33) mm, 114 V worst case over the switching cycle (limit 1.00 kV/mm) | pull the GND copper back to a 0.40 mm gap | 1.19 → 0.94 kV/mm (−21 %), 2D FEM |
| 8 | medium | peak \|E\| 1.19 kV/mm in the 0.20 mm gap `/DCDC_HV+` – `GND`, Top, at (145.80, 89.10) mm, 100 V | widen to 0.30 mm | 1.19 → 0.95 kV/mm (−20 %) |
| 18 | info | commutation loop C3 (1 µF) → Q1 → Q2 → GND: 2.68 nH at 1 MHz (5.66 nH DC), below the 5 nH limit | optional: move C3 1.4 mm towards Q1 / Q2 (PEEC with the copper re-poured) | 2.68 → 2.17 nH (−18.9 %) |

How to read them: the DC findings come from the 2.5D sheet FEM with all four layers coupled through the via
barrels (45,659 DOFs, current balance 7e-13); their sensitivity to the assumed 20 A (15.6 … 25 A) keeps finding 1 at
"high" over the whole range. The clearance values are the 2D FEM peak on rounded copper edges, not the tier-0
V/gap value (0.46-0.50 kV/mm for the same gaps: the screen only flags). The info rows on the CAN nets (Z0 89.6 Ω,
no controlled-impedance interface, edge time is the 2 ns default) explicitly say that no change is needed.

### 3. Tier 2 next to tier 1

`--refine 121.34,76.88,128.65,88.65` cuts the buck commutation loop out with a margin of 3x the stack height and
solves it with DOLFINx: **loop L_dc 5.51 nH (tier 1, smoke PEEC) vs 6.02 nH (tier 2), +9.2 %** (UI tour run:
5.51 vs 6.00 nH, +8.8 %; `docs/analysis/mppt-2420-hc_refine/report.html`). In the full profile the same loop gives
6.06-6.23 nH (tier 1) vs 6.30-6.37 nH (tier 2), and the tier-2 R_dc agrees with the sheet-DC FEM within 3 %. The
spread between the tiers on this board is larger than on the V5b benchmark (2.8 %): both tiers approximate the
copper as a staircase in this tight region, which is exactly the kind of number to send to COMSOL / Maxwell with
`export-reference --run ... --region ...` before relying on it.

### 4. The same run in the UI

| | |
|---|---|
| ![Import summary with the stackup defaults highlighted](docs/screenshots/ui_01_import.png) | ![Finding 1 selected: |J| on 3V3, provenance panel](docs/screenshots/ui_04_finding.png) |
| Upload & run: the import summary flags the 13 stackup defaults | A finding clicked: the view flies to it, highlights `/DCDC_HV+`, shows provenance and the sensitivity |
| ![IR drop map on Top, log scale, tier-2 label on the buck loop](docs/screenshots/ui_tour_02_ir_drop_log.png) | ![|H| map 1 mm above the buck loop](docs/screenshots/ui_tour_01_H_map.png) |
| IR drop on Top (log colour bar in V), the tier-2 label 5.51 → 6.00 nH on the buck loop | \|H\| at 1 MHz, 1 mm above the commutation loop (Biot-Savart of the PEEC currents) |
| ![Results tables](docs/screenshots/ui_tour_05_results_tables.png) | ![2D cross-section of a clearance gap](docs/screenshots/ui_tour_03_cross_section.png) |
| Results: impedance per class (tier 0 vs tier 1), IR drop per load, loops, peak E per gap, refinements | A clearance gap's 2D \|E\| cross-section with the copper, laminate and plane |
| ![Tier-2 refinement](docs/screenshots/ui_tour_06_refinement.png) | ![Verification table with SELF-REF labels](docs/screenshots/ui_06_verification.png) |
| Tier-1 vs tier-2 refinement of the buck loop | Verification: PASS / FAIL and SELF-REF (converged, not validated) |

(Screenshots from the smoke-profile runs of the Playwright gate and `scripts/ui_tour.py`; numbers differ slightly
from the full profile above.)

### 5. Thermal map and PDN impedance (nice-to-haves)

`pcb-em-sim analyse $B --datasheets examples/datasheets --profile smoke --analyses dc,thermal,pdn` (about 40 s):
the Joule heat of the three 20 A DC paths (1.4 W of copper loss) raises the board by at most **+11.9 K** (on 3V3,
under `/DCDC_HV+` at (124.6, 85.7) mm; below the 20 K threshold, so no finding; MOSFET and inductor losses are not
included unless given as `component_power_w`). The `+3V3` plane on layer 3V3 (4943 mm² between the GND and Bottom
planes, 769 pF, first cavity mode 705 MHz) with 10 decoupling capacitors and the LMR16006 as R-L reaches 274 mΩ at
U2.36 at the 100 MHz band limit against a 330 mΩ target (low); re-simulated, a 100 nF 0603 at U2.36's via gives
208 mΩ. The `/DCDC_HV+` input plane at Q1.2 peaks at 346 mΩ at 7.5 MHz against 300 mΩ (medium): a 1 µF 0805
(rated for the 100 V bus) next to Q1.2 brings it to 83 mΩ.

| | |
|---|---|
| ![Temperature-rise map on layer 3V3](docs/screenshots/ui_j10_thermal_map.png) | ![PDN |Z(f)| of +3V3 with target and after curve](docs/screenshots/ui_j10_pdn.png) |
| Temperature rise on 3V3 (K) over the board, findings numbered | \|Z(f)\| at U2.36: as built, after the added capacitor, target to the band limit, cavity modes |

### 6. Before / after: 35 µm vs 70 µm copper (compare)

Two smoke DC runs, the second with a `stackup.yaml` that makes all four copper layers 70 µm (2 oz), then a compare:

```bash
B=examples/boards/mppt-2420-hc/mppt-2420-hc.kicad_pcb
cat > stackup_70um.yaml <<'YAML'
board_thickness_m: 1.6e-3
layers:
  - {name: Top, type: copper, thickness_m: 70e-6}
  - {name: d1, type: dielectric, thickness_m: 0.48e-3, er: 4.4, loss_tangent: 0.02}
  - {name: GND, type: copper, thickness_m: 70e-6}
  - {name: d2, type: dielectric, thickness_m: 0.48e-3, er: 4.4, loss_tangent: 0.02}
  - {name: 3V3, type: copper, thickness_m: 70e-6}
  - {name: d3, type: dielectric, thickness_m: 0.48e-3, er: 4.4, loss_tangent: 0.02}
  - {name: Bottom, type: copper, thickness_m: 70e-6}
YAML
pcb-em-sim analyse $B --profile smoke --analyses dc --out runs/mppt_35um                               # ~35 s
pcb-em-sim analyse $B --profile smoke --analyses dc --stackup stackup_70um.yaml --out runs/mppt_70um   # ~35 s
pcb-em-sim compare runs/mppt_35um runs/mppt_70um --out runs/cmp_copper
```

Result on the M3 (smoke profile): the 20 A current-density finding on `/DC/DC/SHUNT_DCDC_P` (57 A/mm² on Bottom) is
**resolved** (28.4 A/mm² in B, below the 50 A/mm² outer-layer threshold); `/DCDC_HV+` on 3V3 drops from high to
medium (85.0 → 44.3 A/mm², −47.9 %) and `GND` on Bottom from medium to low (84.1 → 43.3 A/mm²). The IR drops fall by
43-47 %: `/DCDC_HV+` 24.6 → 14.0 mV, `GND` 23.5 → 12.9 mV, `/DC/DC/SHUNT_DCDC_P` 19.5 → 10.4 mV, i.e. less than
the halving of a pure sheet resistance, most likely because the via-barrel resistances in the paths (plating
thickness unchanged) do not scale with the copper weight. The compare also lists the inputs that differ: the four
copper thicknesses and the dielectric thicknesses (0.487 mm from the board file vs 0.48 mm in the yaml). The IR-drop map difference on every layer has a relative L2 of 44-48 %.

![Compare view: IR drop on Top for 35 µm (A) and 70 µm (B) copper on one colour scale, B − A, findings diff and result deltas](docs/screenshots/ui_10_compare.png)

**A real geometry change.** The top finding of the 35 µm run (85.0 A/mm² on `/DCDC_HV+`, 3V3, at (120.5, 86.0)
mm) re-simulated four stitching vias next to the hot spot and rejected them (|J| 85 → 98 A/mm²).
`scripts/make_compare_examples.py` writes a copy of the board with exactly those four blind vias (Top–3V3, 0.3 mm
drill), analyses it and compares it with the original:

```bash
~/opt/envs/pcbem/bin/python scripts/make_compare_examples.py      # all three examples, ~7 min; runs in runs/compare_examples
~/opt/envs/pcbem/bin/python scripts/make_compare_examples.py --reuse   # only re-compare the finished runs
open docs/analysis/compare_vias/compare.html                         # committed records: docs/analysis/compare_{copper,vias,loop}/
```

The full run on the modified board gives **97.80 A/mm²** against the in-run re-simulated 97.81 A/mm² (+15.0 %
over 85.0), so the cheap re-simulation behind the suggestion agrees with a fresh analysis of the edited board to
0.01 %. The compare notes the different board files, matches the three findings by id (`/DCDC_HV+` stays high,
the other two change by −1.1 % and −0.01 %), counts the map cells whose copper changed (the drilled via holes: 1 cell only in
A, 2 only in B on each layer), and its per-layer table shows where the field moved: |J| on 3V3 peak +5.1 %
(relative L2 4.9 %, largest increase 14.4 A/mm² at (120.5, 88.5) mm, between the new vias and the neck), the IR
drop only −0.9 %.

![Compare view of the add-vias change: |J| on 3V3 before and after, the B − A map shows the current crowding between the new vias and the neck; per-layer map-difference table](docs/screenshots/ui_11_compare_vias.png)

**A magnetic before / after (hot loop).** The same compare works on the loop analysis: loop L and loop R (DC and
1 MHz), peak |H| and the |H| map 1 mm above Top are matched per loop. The third example moves the buck commutation
loop's return plane (C3 → Q1 → Q2 → GND) closer: the Top–GND dielectric goes from 0.487 mm (board file) to 0.200 mm,
GND–3V3 from 0.487 to 0.774 mm, so the board stays 1.6 mm. Both runs use a tight 2.5 nH loop-L target, which makes
the loop a finding in both runs, so the finding is matched as well:

```bash
cat > thresholds_loop.yaml <<'YAML'
thresholds:
  loop_L_max: {value: 2.5e-9, unit: H, description: tight commutation-loop target at 1 MHz}
YAML
cat > stackup_loop_plane.yaml <<'YAML'
board_thickness_m: 1.6e-3
layers:
  - {name: Top, type: copper, thickness_m: 35e-6}
  - {name: d1, type: dielectric, thickness_m: 0.200e-3, er: 4.4, loss_tangent: 0.02}
  - {name: GND, type: copper, thickness_m: 35e-6}
  - {name: d2, type: dielectric, thickness_m: 0.774e-3, er: 4.4, loss_tangent: 0.02}
  - {name: 3V3, type: copper, thickness_m: 35e-6}
  - {name: d3, type: dielectric, thickness_m: 0.487e-3, er: 4.4, loss_tangent: 0.02}
  - {name: Bottom, type: copper, thickness_m: 35e-6}
YAML
L="--profile smoke --analyses loops --thresholds thresholds_loop.yaml"
pcb-em-sim analyse $B $L --out runs/mppt_loop                                            # ~2 min (with re-simulations)
pcb-em-sim analyse $B $L --stackup stackup_loop_plane.yaml --out runs/mppt_loop_plane0p2 # ~2 min
pcb-em-sim compare runs/mppt_loop runs/mppt_loop_plane0p2 --out runs/cmp_loop
```

Results:
- Loop L at 1 MHz: **2.67 → 2.41 nH (−9.8 %)**. The commutation-loop finding is matched by id, nets, location and
  layer, and changes from medium to low.
- Loop L at DC: 5.51 → 5.39 nH (−2.3 %). The DC value is set by the loop's own copper path. The 1 MHz value
  depends on the eddy-current return in the plane, which is now closer.
- Loop R: −3.1 %.
- Peak |H|: 156 → 147 A/m (−5.7 %). The relative L2 of the |H| map difference is 16.7 %. The largest decrease,
  −35.4 A/m, is at (127.2, 89.5) mm, over the C3 → Q2 return.

This is a cross-check against an independent change: run A's own suggestion (an extra 100 nF 0603 across Q1/Q2,
re-simulated in the run) gives 2.42 nH, about the same improvement as the thinner prepreg. The provenance panel
(click the finding or a result delta) shows both runs' PEEC mesh, DOFs and Richardson convergence side by side:
2.6661 nH (error estimate 2.4 %) vs 2.4056 nH (2.3 %).

![Compare view of the hot-loop change: |H| 1 mm above Top for the 0.487 mm and 0.200 mm return plane on one scale, B − A, the loop finding (medium → low) and the loop L / loop R / peak |H| deltas](docs/screenshots/ui_13_compare_loop.png)

## Accuracy limits per tier

Numbers from the benchmark suite on this machine (`docs/verification/benchmarks_full.txt`, full profile: 13 PASS,
0 FAIL, 26 SELF-REF converged), the tier-0 vs FEM sweeps (`docs/verification/sweeps.json`) and the J1 trials
(three PEEC engines agreeing at DC). The same table is in every `report.html` and in the UI's Results tab.

| Tier | Physics | Accuracy (evidence) | Limits |
|---|---|---|---|
| 0 | microstrip Z0 (Hammerstad-Jensen) | within 0.1 % of the 2D FEM for w/h 0.1-10 (sweep); IPC-2141 is off by +2.5 … −172 % over the same range and is shown only as a labelled comparison | validity range checked per input and flagged; no solder mask, ideal plane |
| 0 | clearance V/gap | **screen only, never a peak field**: the naive V/gap value is 0.04-0.68x of the FEM peak, the rounded-edge bound 1.36-3.09x (always conservative) | drives the flag for the tier-1 solve |
| 0 | ρL/A, skin-depth R, Grover loop L | textbook closed forms within their validity range | straight conductors, no proximity, no return-path detail |
| 1 | impedance / crosstalk (2D FEM) | V1a Z0 −0.013 %, ε_eff +0.008 %; V2 stripline Z0 −0.07 % vs exact; V3 coupled pair SELF-REF | 2D cross-section: uniform line, no solder mask, ideal reference plane; NEXT / FEXT not reported on boards yet |
| 1 | clearance peak E (2D FEM) | V7a +0.37 % vs the published reference (peak location within 6 µm) | rounded edges r = t/2; real 3D corners and pad ends can be higher |
| 1 | DC IR drop, \|J\| (2.5D sheet FEM) | V4a R_dc +0.006 % vs exact; V4b maps SELF-REF; board solves current balance ≤ 1e-9 | barrel plating 25 µm assumed; pads and pins are equipotential terminals; in-plane conduction only |
| 1 | AC resistance (2D eddy current) | V6a Rac/Rdc −0.001 % vs exact; V6b / V6c SELF-REF | straight-trace approximation, proximity to neighbours not modelled |
| 1 | loop L, \|H\| (filament PEEC + Biot-Savart) | V5a wire loop L_dc −0.57 %, L(1 MHz) −0.47 % vs exact; V8a / V8b \|H\| within 0.01 %, map L2 0.013 %. **PCB loop L: about 1-2 % at DC and about 3-5 % at 1 MHz until V5b is run against COMSOL / Maxwell** (V5b is SELF-REF; the 1 MHz return-current redistribution in the plane is the uncertain part) | on boards the cell grid follows the copper as a staircase; the Richardson estimate in each result adds to the above |
| 1 | temperature rise (2.5D heat spreading, Joule heat of the DC FEM) | T1 fin / TCR fin / disc / coupled strips within 0.04 % of exact; board heat balance (sources vs convection + radiation) < 1e-4 | the board number is only as good as its inputs: convection h (±30 % between still air and a slight draught), copper Joule heat only (part losses via `component_power_w`), copper fill sampled on the map grid, adiabatic edges, no enclosure; first-order R(T) for the hot IR drop |
| 1 | PDN \|Z(f)\| (plane-pair cavity FEM + lumped capacitors / VRM) | P1 modes within 0.015 %, \|Z\| peak 0.4 %, low-f \|Z\| 0.001 %, spreading impedance 0.4 % vs exact | on a board dominated by the capacitor models (ESR / ESL defaults by package, no MLCC DC-bias derating) and the mounting-inductance closed form (±30 %); IC package / on-die capacitance not modelled; trace-only decaps get 0.5 nH/mm; trusted to ~100-300 MHz |
| 2 | loop L, R_dc, \|H\| in a region (DOLFINx 3D) | V5a L_dc_tier2 −1.08 % vs exact; V5b tier 2 within 2.0-2.8 % of tier 1 (SELF-REF); MPPT buck loop R_dc within 3 % of the sheet-DC FEM | staircase copper in the box; 3D peak \|E\| per volt is a screening value; two mesh levels only; gate-drive loops not resolvable (0.4 mm grid) |

**Self-referenced cases are not validated.** V1b (t = 35 µm), V3, V4b, V5b, V6b, V6c and V7b compare the tool with
its own Richardson-extrapolated solution: "SELF-REF converged" means the mesh is fine enough, not that the physics
model is right. They are labelled SELF-REF in the CLI, `results.json`, the report and the UI and become PASS / FAIL
only through `verify` with COMSOL / Maxwell reference files. No COMSOL / Maxwell run has been made for this
project yet (no licence, no workstation): every "validated" statement above is against an exact or published
reference only.

## Verification against COMSOL / Maxwell

The intended loop: `export-reference --all` (or `--run RUN --region ...` for a board region) → run the scripts on a
machine with COMSOL (`run_all_comsol.sh mph` or `java` for `comsolbatch`) or Maxwell (`run_all_maxwell.py`) →
`verify --refs refs/`. The highest-value cases to run first are **V5b** (PCB loop over a plane at 1 MHz: turns the
3-5 % loop-L statement into a measured number), V4b (multilayer IR-drop map) and V7b (clearance peak on a real
gap). Example with synthetic references and the resulting page: `docs/verification/example_refs/`,
`docs/verification/example_verify.html`.

## Dependencies and licences

Every package of [`environment.yml`](environment.yml) with its pinned version and licence (read from the installed
package metadata on 2026-12-06; details and the pip-only constraints: [`docs/design/dependencies.md`](docs/design/dependencies.md)).
No dependency is AGPL, non-commercial or has restricted weights: PyMuPDF (AGPL), marker (restricted weights) and the
Triangle mesher (non-commercial, via KiPI) are deliberately **not** used.

<!-- deps:begin -->
| Package | Version | Licence | Source | Role |
|---|---|---|---|---|
| python | 3.12.16 | PSF-2.0 | conda-forge | interpreter |
| numpy | 2.5.5 | BSD-3-Clause (and 0BSD, MIT, Zlib, CC0-1.0 parts) | conda-forge | arrays |
| scipy | 1.18.1 | BSD-3-Clause | conda-forge | sparse solvers, special functions |
| matplotlib | 3.11.2 | PSF-based Matplotlib licence (BSD-compatible) | conda-forge | report field maps, colour maps |
| pillow | 13.0.0 | MIT-CMU (HPND) | conda-forge | image I/O |
| scikit-fem | 12.0.2 | BSD-3-Clause | conda-forge | tier 1: 2D cross-section FEM, 2.5D sheet DC FEM |
| gmsh | 4.15.2 | **GPL-2.0-or-later** | conda-forge | meshing (2D and tier-2 3D) |
| python-gmsh | 4.15.2 | **GPL-2.0-or-later** | conda-forge | gmsh Python API |
| meshio | 5.3.5 | MIT | conda-forge | mesh conversion |
| fenics-dolfinx | 0.11.0 | **LGPL-3.0-or-later** | conda-forge | tier 2: 3D FEM |
| fenics-basix | 0.11.0 | MIT | conda-forge | finite elements |
| fenics-ffcx | 0.11.0 | **LGPL-3.0-or-later** | conda-forge | form compiler (JIT) |
| fenics-ufl | 2026.1.0 | **LGPL-3.0-or-later** | conda-forge | form language |
| petsc | 3.25.6 | BSD-2-Clause | conda-forge | linear solvers |
| petsc4py | 3.25.6 | BSD-2-Clause | conda-forge | PETSc bindings |
| hypre | 3.2.0 | Apache-2.0 OR MIT | conda-forge | AMS / BoomerAMG preconditioners |
| mpich | 5.0.1 | MPICH licence (permissive, BSD-style) | conda-forge | MPI |
| mpi4py | 4.1.2 | BSD-3-Clause | conda-forge | MPI bindings |
| compilers | 2.0.0 | BSD-3-Clause (metapackage; clang / LLVM Apache-2.0 WITH LLVM-exception) | conda-forge | C compiler for the DOLFINx JIT |
| make | 4.4.1 | **GPL-3.0-or-later** | conda-forge | build tool for the JIT tool chain (never linked) |
| cmake | 4.5.1 | BSD-3-Clause | conda-forge | build tool |
| shapely | 2.2.0 | BSD-3-Clause (GEOS: LGPL-2.1, dynamically linked) | conda-forge | board geometry |
| pyyaml | 6.0.3 | MIT | conda-forge | stackup, thresholds, overrides |
| lxml | 6.2.0 | BSD-3-Clause (libxml2: MIT) | conda-forge | IPC-2581 import |
| pdfplumber | 0.11.10 | MIT | conda-forge | datasheet text, tables, boxes |
| pdfminer.six | 20260107 | MIT | conda-forge | PDF parsing under pdfplumber |
| pypdfium2 | 5.13.0 | BSD-3-Clause OR Apache-2.0 (PDFium: BSD-3-Clause) | conda-forge | page rendering |
| fastapi | 0.165.2 | MIT | conda-forge | UI HTTP API |
| starlette | 1.10.0 | BSD-3-Clause | conda-forge | ASGI toolkit, static files |
| uvicorn | 0.55.0 | BSD-3-Clause | conda-forge | ASGI server (127.0.0.1 only) |
| python-multipart | 0.0.34 | Apache-2.0 | conda-forge | uploads |
| jinja2 | 3.1.6 | BSD-3-Clause | conda-forge | report and UI templates |
| pytest | 9.2.0 | MIT | conda-forge | unit tests |
| setuptools | 84.2.1 | MIT | conda-forge | packaging |
| pip | 26.3 | MIT | conda-forge | packaging |
| gerbonara | 1.6.3 | Apache-2.0 | pip | Gerber RS-274X/X2 + Excellon import |
| rtree | 1.4.1 | MIT | pip | spatial index (gerbonara) |
| playwright | 1.65.3 | Apache-2.0 | pip | headless UI tests (browsers downloaded separately) |
| anthropic | 2.17.0 | Apache-2.0 | pip | optional datasheet LLM layer (only with `ANTHROPIC_API_KEY`; never produces numbers) |
| joblib | 1.6.0 | BSD-3-Clause | pip | PyPEEC dependency |
<!-- deps:end -->

Not in the environment: PyPEEC 5.8.0 (MPL-2.0, optional, see above), FastHenry (non-commercial / no
redistribution, never bundled), KiCad `kicad-cli` (GPL-3.0, used once to export test fixtures, not a runtime
dependency), COMSOL / MPh and Ansys Maxwell / PyAEDT (commercial; only targets of the exported scripts). The UI
front end vendors no third-party JavaScript (own WebGL renderer, colour maps generated from matplotlib's data).

**GPL / LGPL implications.**

- **gmsh** (GPL-2.0-or-later) is imported in-process through its Python API. For **internal use** (Haixiao's
  decision Q2 = A) this is fine: the GPL places no conditions on running the software.
- **Distributing** pcb-em-sim together with gmsh (a bundled installer, a container image, a product) makes the
  combined work subject to the GPL: it would have to be offered under GPL-compatible terms with source code. The
  alternatives are **process separation** (run gmsh as a separate executable, exchanging `.msh` files, instead of
  importing it) or replacing it with a permissively licensed mesher. Shipping only this repository and letting the
  user install gmsh from conda-forge is the usual middle ground, but get legal advice before any distribution.
- **DOLFINx / FFCx / UFL** (LGPL-3.0-or-later) are used as unmodified libraries: fine internally, and also when
  distributing, as long as users can replace the LGPL libraries (dynamic linking / separate packages) and their
  licence and source are provided. Modifying them would have to be published under the LGPL.
- **make** (GPL-3.0) is only a build tool of the JIT tool chain and never linked; **GEOS** (LGPL-2.1, under
  shapely) is dynamically linked.
- The project's own licence is `LicenseRef-Proprietary` (`pyproject.toml`), internal use.

## Platform notes

- **macOS (Apple Silicon)** is the platform this was built and tested on: Apple M3 (4 performance + 4 efficiency
  cores), 16 GB RAM, macOS 26.6, arm64. All locked tests, the benchmarks, the timing record and the UI tests
  (Chromium and WebKit) ran here; the fresh install from the README is logged in
  `docs/install/install_log_macos.txt`.
- **Linux / WSL2** instructions are documented but **have not been run on Linux by the builder; Haixiao must
  spot-check them** (the README block, or `docker/linux-spotcheck/`, both untested here). J1's research trials ran on
  Linux / WSL2 (AMD Ryzen 7 9800X3D), with the same solver stack but older pins. Expect that machine to be faster
  on the multi-threaded FEM parts than the M3 (the M3 full first pass took 420 s; J1's estimate was 2-6 min).
- **Native Windows is unsupported** (DOLFINx, the JIT tool chain and the process-group handling of runs are POSIX);
  use WSL2.
- **Memory**: the full profile needs several GB (the dense PEEC of a gate-drive loop is about 4 GB); 8 GB is the minimum,
  16 GB comfortable.
- **Offline**: after the install nothing needs the network; the optional Anthropic layer is used only when
  `ANTHROPIC_API_KEY` is set.

## Repository map

| Path | Content |
|---|---|
| `src/pcb_em_sim/` | the package: `board/` (model, KiCad, Gerber, ODB++, IPC-2581, stackup), `datasheets/`, `tier0/`, `solvers/` (`xsection`, `fem2d`, `sheet_dc`, `peec`, `peec_board`, `fem3d`, `fem3d_region`), `verification/` (cases, runner, export, verify), `analysis/` (recognition, orchestrator, findings, suggestions, `compare`), `report/`, `ui/` (server + static files), `config/thresholds.yaml`, `cli.py` |
| `environment.yml`, `pyproject.toml` | pinned conda environment; package metadata and pip extras (`core`, `ui`, `dev`, `crosscheck`) |
| `examples/` | the two example boards (MPPT 2420 HC, Olimex ESP32-POE rev M1) and datasheets, with sources and licences |
| `docs/design/` | `interfaces.md` (CLI, JSON schemas, run folders, UI DOM hooks), `dependencies.md` |
| `docs/verification/`, `docs/analysis/`, `docs/timing/` | benchmark records, example reports, timing records |
| `docs/screenshots/` | UI screenshots (Playwright gate and tour) |
| `docs/install/` | fresh-install log |
| `docs/research/` | the J1 research record (report, trials); read-only |
| `scripts/` | record builders (`timing_first_pass.py`, `ui_tour.py`, `verification_overview.py`, ...), `fresh_install_check.sh`, pip-path check |
| `docker/linux-spotcheck/` | Dockerfile for the Linux spot check (untested here) |

## Development and tests

```bash
~/opt/envs/pcbem/bin/python -m pytest tests/unit -q          # unit tests of every module
python3 tests/functional/test_J8.py                         # a locked gate test (system python3; uses PCBEM_PYTHON)
scripts/fresh_install_check.sh ~/opt/fresh                  # re-run the README's macOS block into a new root
```

The functional tests in `tests/functional/` are locked (one per build job); they find the tool's interpreter from
`PCBEM_PYTHON` (default `~/opt/envs/pcbem/bin/python`) and fail with a clear message if that environment does not
exist.
