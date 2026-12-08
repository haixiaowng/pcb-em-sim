# Verification: benchmarks, COMSOL / Maxwell reference scripts and `verify`

pcb-em-sim checks its solvers in three steps:

1. **`pcb-em-sim benchmarks`** solves the V1-V8 suite (report "Verification plan") and compares every case
   with an exact or published reference (PASS / FAIL), or, where none exists, with its own converged
   solution (**SELF-REF**, never shown as validated).
2. **`pcb-em-sim export-reference`** writes each benchmark (or a board region) as one JSON model and renders it
   into three scripts that solve the same model in COMSOL (MPh or `comsolbatch`) and Ansys Maxwell (PyAEDT).
3. **`pcb-em-sim verify --refs DIR`** reads what those scripts wrote (or hand-made COMSOL exports) and prints the
   pass/fail table against the tool. This is how the SELF-REF rows become real PASS/FAIL rows.

The committed full-profile run on this machine is [`benchmarks_full.json`](benchmarks_full.json) (printed table:
[`benchmarks_full.txt`](benchmarks_full.txt), maps in [`full_maps/`](full_maps/)). A copy ships in the package for the UI (`pcb_em_sim.verification.full_record()`).

## Nice-to-have benchmarks T1 and P1 (J10)

| case | quantity | reference (exact closed form) | tolerance |
|---|---|---|---|
| T1 | `T_fin` | heated 40 x 4 mm, 35 µm Cu strip, ends at ambient, h 10 + 10 W/m²K: q/H (1 - 1/cosh(mL/2)), m = √(H/kt) | 5 % |
| T1 | `T_fin_tcr` | the same fin with ρ(T) = ρ20 (1 + α(T - 20 °C)) at fixed current: a fin with H' = H - qα, q' = q(1 + α(T_amb - 20 °C)) | 5 % |
| T1 | `T_disc` | heated disc R 10 mm, rim at ambient, no convection: qR²/(4kt) | 5 % |
| T1 | `T_two_top`, `T_two_bottom` | two strips coupled by g = 200 W/m²K, top heated, bottom convecting: eigen-decomposition of the 2 x 2 fin ODE system | 5 % |
| P1 | `f_10`, `f_01`, `f_11` | 100 x 60 mm plane pair, d 0.487 mm, εr 4.4: c/(2√εr)·√((m/a)²+(n/b)²) (FEM eigenproblem) | 5 % |
| P1 | `f_10_sweep` | peak of the swept \|Z\| (tan δ 0.02, copper plates) near f_10, golden-section refined | 5 % |
| P1 | `Z_low` | \|Z(10 kHz)\| = 1/(2πfC\|1 - j tan δ\|) | 5 % |
| P1 | `Z_spread` | via r 0.3 mm in a disc cavity shorted at r 10 mm, 1 MHz: \|(jωμ0d + 2Z_surf) ln(b/a)/(2π)\| | 5 % |

Their tolerance is their own (5 %, the brief's J10 item); the V1-V8 tolerances are unchanged. All rows are within
0.4 % (quick and full profile). They solve with the same code the board analyses use (`solvers/thermal.py`,
`solvers/pdn.py`); there are no COMSOL/Maxwell exports for them because the references are exact.

## The workflow: run the scripts, then verify

The exported scripts for all 15 benchmarks are committed in [`reference_scripts/`](reference_scripts/)
(regenerate with `pcb-em-sim export-reference --all --out docs/verification/reference_scripts`), so a COMSOL or
Ansys machine needs only the scripts, not pcb-em-sim.

```bash
# 1. on this machine: the tool's own numbers (full profile, ~8 min on an Apple M3; --quick ~3 min)
pcb-em-sim benchmarks --json bench/benchmarks.json          # maps go to bench/maps/

# 2. the reference models and scripts (all 15 benchmarks, < 1 s)
pcb-em-sim export-reference --all --out refmodels/
#    or one benchmark:              --benchmark V5b
#    or a board region (tier-2 box of a hot loop, board frame in mm):
pcb-em-sim export-reference --board examples/boards/mppt-2420-hc/mppt-2420-hc.kicad_pcb \
    --region 118,77,132,91 --port C4:1:2 --short Q1:2:3 --short Q2:2:3 --name mppt_buck --out refmodels/
#    (or --run RUN_DIR --region ...: the board comes from the run's manifest.json and the loop from its
#     results.json loop table when one lies in the region)

# 3. on the COMSOL / Ansys machine, in refmodels/ (any one of the three per model):
python V5b_mph.py                        # MPh 1.4 + COMSOL >= 6.1      (pip install mph)
comsolcompile V5b_comsol.java && comsolbatch -inputfile V5b_comsol.class -batchlog V5b.log
python V5b_pyaedt.py --non-graphical     # PyAEDT 1.11 + AEDT >= 2024 R2 (pip install pyaedt==1.11.0)
#    each writes refmodels/refs/V5b.csv (+ refs/<id>_<field>.csv maps)

# 4. back here: compare
pcb-em-sim verify --refs refmodels/refs --results bench/benchmarks.json
#    without --results, verify runs `benchmarks --quick` for the benchmarks the reference files name
```

`verify` exits with status 1 on any FAIL or any malformed reference file, 0 otherwise.

Each script starts with a header that says how to run it, what it writes and **what to check before trusting
the numbers** (mesh convergence with `--mesh-scale 0.5` / a halved adaptive error, skin-depth resolution, the
open boundary, current balance). The scripts were generated against the MPh 1.4, COMSOL 6.2 Java and PyAEDT 1.11
APIs but have **not been run against COMSOL or Maxwell here** (no licence on this machine): the unit tests
type-check the Java files against a stub of the COMSOL API calls they use, run every Python script against fake
MPh / PyAEDT modules (the fake MPh enforces the COMSOL rules a script can break silently: a selection is
created before it is referenced, the all-domains background material comes first in the Materials list because a
lower material overrides the ones above it, materials go on domains, not edges), and check that every model number is in the scripts' code. If a COMSOL feature tag
differs in your version, build that feature once in the GUI, save the model as Java and compare the call.

### All benchmarks with one command

Every benchmark export also writes two runners into the folder (committed in
[`reference_scripts/`](reference_scripts/)):

```bash
cd docs/verification/reference_scripts
./run_all_comsol.sh                  # MPh: every <id>_mph.py -> refs_comsol/, then verify -> refs_comsol/verify.html
./run_all_comsol.sh java             # same with `comsol compile` + `comsol batch` (env COMSOL=/path/to/comsol)
./run_all_comsol.sh mph V5b V6c      # a subset
MESH_SCALE=0.5 ./run_all_comsol.sh   # the mesh check -> refs_comsol_mesh0.5/
python run_all_maxwell.py            # PyAEDT: every <id>_pyaedt.py (non-graphical) -> refs_pyaedt/, then verify
```

Each solve's output goes to `refs_comsol/` or `refs_pyaedt/` (the scripts honour `PCBEM_REFS_DIR`; without it they
write `refs/` next to themselves), its log to `logs/<id>.log`; a failed solve is reported and the others continue.
At the end the runner calls `pcb-em-sim verify` (or `python -m pcb_em_sim` when the command is not on PATH) against
`../benchmarks_full.json` (override with `RESULTS=...` / `--results`) and writes `verify.txt`, `verify.json` and
`verify.html`. Exit status 0 only if every solve ran and every compared row passed.

## Known gotchas when running in COMSOL

The scripts handle these; the console output and the `verify` notes show whether it worked.

* **Edge-current direction (V8a, V8b).** COMSOL runs an Edge Current along each edge's own orientation (from its
  lower- to its higher-numbered vertex), not the order the loop was drawn in, so one Edge Current over the whole
  loop can drive opposite sides the same way and cancel. The scripts give every side (V8b) and quadrant arc (V8a)
  its own Edge Current, solve once, integrate the tangent `(x-xc)*t1y-(y-yc)*t1x` over each edge and set each
  current's sign so that the loop runs counter-clockwise, then solve again. They print one line per edge
  (`Ie_side3: edge oriented clockwise -> current sign -`) and then `H check: Hz at (...) = ... A/m, Biot-Savart
  ... A/m (... %)`. A `WARNING` there (more than 1 % off the closed form computed at export) means: do not use
  this run; look at the edge lines, the air sphere and the mesh.
* **Coil current direction (V5, board regions).** The single-conductor Coil is driven by a Gap Feed on an
  interior cut; L is taken from the magnetic energy, `2 W / I^2`, which does not depend on the current's sign.
  If the gap-feed face does not cut the whole conductor, COMSOL reports an open coil or the current does not
  close; the coil inductance check below then disagrees.
* **`mf.LCoil_*` changes name between versions.** The coil inductance variable is `mf.LCoil_1` for the default
  coil name `1` (COMSOL 6.x) and `mf.LCoil_coil1` on versions that use the feature tag. The scripts try both and
  print which one worked (`L_dc: mf.LCoil_1 = ... H, energy-based ... H (ratio ..., expect 1 +- 0.01)`); if
  neither exists they say so and keep the energy-based value. In `verify` the pair appears as a note:
  `note: V5b L_dc: reference coil inductance ... H vs its energy-based ... H (+0.12 %; ...)`: above 1 % the
  reference is not converged or its coil current path is not closed.
* **`mu0_const`** is COMSOL's built-in constant; the scripts do not redefine it (a parameter of that name clashes).
* **Thin copper meshing (V5b, V6c).** Boundary layers are used only where the skin depth is below half the
  smallest conductor size; 35 um copper is swept (3 elements through its thickness) next to a free tetrahedral
  air mesh, which COMSOL joins with pyramids. If your version refuses, delete the `swe_cu` mesh node and rebuild:
  the free mesh then fills the copper too (more elements, same answer within the mesh check).
* **`comsol compile` / `comsol batch`** are the Linux / macOS forms; on Windows use `comsolcompile` and
  `comsolbatch` (set `COMSOL=...` for `run_all_comsol.sh` accordingly).

## Model JSON (`<id>_model.json`, `schema: "pcbem.reference_model/1"`)

The single source the tool's solver and all three scripts are built from (interfaces.md section 6). SI units
throughout. Top level: `id`, `description`, `dimension` (`2d` | `2.5d` | `3d`), `physics` (`electrostatics` |
`dc_conduction` | `magnetoquasistatic` | `magnetostatics`), `frequency_hz`, `geometry`, `materials`,
`excitations`, `probes`, `outputs`, `parameters`, `notes`, `reference` (`{kind: exact | self-ref |
board_region}`).

| geometry `type` | fields | used by |
|---|---|---|
| `rectangle` | `x, y` (lower-left), `width, height`, optional `corner_radius` (= height/2: fully rounded edges) | 2D |
| `circle` | `x, y, radius` (+ `z, thickness` for a 2.5D sheet) | 2D, 2.5D |
| `segment` | `x0, y0, x1, y1` (+ `z0, z1` in 3D): zero-thickness conductor / filament | 2D, 3D |
| `wire` | `x0..z1, radius`: straight round wire | 3D |
| `box`, `cylinder` | `x, y, z, width, height, depth` / `x, y, z, radius, height` | 3D |
| `circle_filament` | `x, y, z, radius` | 3D |
| `polygon` | `points [[x, y], ...]`, `holes`, `z` (centre), `thickness`, `net`, `layer`: board copper | regions |
| `via` | `x, y, drill, z0, z1, plating`: plated barrel | regions |
| `prism` | `points, z0, z1`: port / switch body (posts + bridge) | regions |
| `cut` | `x0, y0, ux, uy, z0, z1, width`: the port-bridge cut that carries the loop current | regions |

Every primitive has a `name`, a `material` (or `role: hole`) and a `role` (`domain`, `conductor`, `dielectric`,
`hole`, `port`). Materials: `{name, sigma, er, mur, loss_tangent?}`. Excitations: `voltage`, `ground`,
`terminal` (one Maxwell-matrix terminal), `current` (A, + into the conductor; `<primitive>_rim` = its outer
edge), `open_boundary` (outer-boundary value), and for regions `loop_current`. Probes: `global`, `point`
`{name, x, y, z, quantity}`, `grid` `{name, quantity, x0, x1, y0, y1, z, nx, ny, exclude_within_m}`,
`boundary_max` `{target, quantity}`.

How each physics is set up in the scripts:

| model | COMSOL (MPh / Java) | Maxwell (PyAEDT) |
|---|---|---|
| 2D electrostatics (V1, V2, V3, V7) | `es`; area conductors removed (equipotential holes), segments as interior boundaries; C = 2 W / V^2 with the dielectric and with er = 1; V3 from three energy solves; peak \|E\| and location with a Maximum operator | Maxwell 2D ElectrostaticXY; capacitance matrix (`assign_matrix(MatrixElectric)`), C0 by setting er = 1 and re-solving; peak \|E\| from a field export on a ring 0.1 % outside the edge |
| 2.5D DC conduction (V4) | 3D `ec` on the 35 um sheet, swept mesh; Terminal (current) / Ground on the via walls / rim; V at cut points; J by grid data export | Maxwell 3D DC Conduction; current / 0 V on the hole walls; V by field export at the probes; J on the grid |
| 2D eddy currents (V6) | 2D `mf`, single-conductor Coil per conductor; stationary + frequency domain; Rac/Rdc = 2 Q_ac / Q_dc | Maxwell 2D AC MagneticXY; solid current; ohmic loss / (I^2 R_dc) |
| 3D loop inductance (V5) | 3D `mf`, single-conductor Coil on all copper with a Gap Feed on an interior cut; L = 2 W / I^2 (DC), 4 <W> / \|I\|^2 (1 MHz) | Maxwell 3D Magnetostatic + AC Magnetic; current on a cross-section sheet; L matrix |
| filament H (V8) | 3D `mf` Edge Current in an air sphere; H at cut points, map by grid export (orientation checked from Hz at the centre) | Maxwell 3D Magnetostatic, 0.1 mm round wire (outside a round wire the field equals the filament's) |
| board region | `ec` Terminal 1 A / Ground on the port pads (port body excluded) for R_dc; `mf` coil around the loop with a gap feed in the port bridge for L_dc; \|H\| map 1 mm above the top copper | Maxwell 3D DC Conduction (R_dc) + Magnetostatic (L_dc, H map) |

## Reference files read by `verify`

Put them in one folder (the scripts' `refs/`); file names start with the benchmark id. Quantity names are the
tool's (`pcb-em-sim benchmarks --list`): `Z0`, `eeff`, `Z0_even`, `Z0_odd`, `C11`, `C12`, `L11`, `L12`, `NEXT`,
`FEXT`, `R_dc`, `V_probe1` ... `V_probe9`, `L_dc`, `L_1MHz`, `Rac_Rdc`, `E_peak`, `H`, `H_center`, `H_peak`.

### Scalars: `<id>.csv`

```
benchmark_id,quantity,unit,value,x,y,z,source,solver,solver_version,mesh_info
V2,Z0,ohm,47.91,,,,COMSOL via MPh,COMSOL Multiphysics,6.2.0.290,mesh1 48211 elements
V7a,E_peak,V/m,8.0228e5,0.001,0.0,0.0,COMSOL via MPh,COMSOL Multiphysics,6.2.0.290,mesh1 91102 elements
```

* the magnetic scripts also write `L_dc_LCoil` / `L_1MHz_LCoil`: COMSOL's own coil inductance (`mf.LCoil_1`)
  next to the energy-based L. `verify` prints the two side by side as a note (they agree within about 1 % on a
  converged mesh with a closed current path); it is not a PASS/FAIL row;
* skin-depth mesh: boundary layers only where the skin depth is below half the smallest conductor size (V5a, V6a,
  V6b); 35 um copper with a larger skin depth is swept with 3 elements through its thickness (V5b) or sized to
  min(t/3, delta/2) (V6c);
* `x, y, z` (m) are blank for global quantities; for a peak (E_peak, H_peak) they give its location, and
  `verify` checks it within max(0.1 mm, 2 mesh cells at the tool's peak).
* Units are converted to the tool's SI unit when they carry an SI prefix (`nH`, `pF/m`, `mOhm`, `V/mm`,
  `A/mm^2`, `Ω`); anything else is an error with file and line.

### Scalars, COMSOL table export: `<id>.txt`

A Results > Table export (Global Evaluation etc.) with headers: `%` lines, the **last** names the columns as
`name (unit)`, then whitespace-separated value rows. Name the columns after the tool's quantities (set the
expression's *description* to `Z0`, or evaluate an expression named so); a physics prefix is ignored
(`es.Z0` matches `Z0`). With several rows (a mesh-refinement sweep) the last row is used.

```
% Model:              V2.mph
% Version:            COMSOL 6.2.0.290
% Date:               Dec 6 2026, 12:00
% Table:              Global Evaluation 1
% Z0 (ohm)
47.91
```

### Field maps: `<id>_<field>.csv`

`x,y,z,<field>x,<field>y,<field>z` in m and SI field units (A/m for H, A/m^2 for J), one row per point; extra
columns (`Hx_im` ...) are ignored. The tool writes its own maps in the same format (`V8b_H.csv`, `V4b_J.csv`).

### Field maps, COMSOL data export: `<id>_<field>.txt`

A Results > Export > Data file: `%` header lines (`% Dimension`, `% Nodes`, `% Length unit: m|mm|um`, ...), the
last one naming the columns, e.g.

```
% x                       y                        z                        mf.Hx (A/m)    mf.Hy (A/m)    mf.Hz (A/m)
```

then whitespace-separated rows. Coordinates are scaled by the length unit; physics prefixes are stripped; a
single norm column (`mf.normH`) is compared by magnitude only; complex values (`1.2E-3+4.5E-4i`) use the real
part. Without a parsable header, the columns are taken as x, y[, z] (`% Dimension`) and the components.

### How maps are compared

The reference is interpolated onto the tool's grid (no interpolation when the points coincide; linear
interpolation in the map plane otherwise; tool points outside the reference's extent are dropped and counted).
Points within the model's `exclude_within_m` (0.2 mm) of conductors and via holes are excluded (report
Tolerances, clarification 3). Three numbers per map, each a row of the table:

* `map_L2` / `J_map_L2`: relative L2 of the vector field, `||F_tool - F_ref|| / ||F_ref||`, tolerance 10 %;
* `<field>_map_peak`: max |F| on the grid, tool vs reference, tolerance 10 %, plus the distance between the two
  peak locations (tolerance max(0.1 mm, 2 grid spacings); symmetric maps with tied peaks use the nearest tie).

## The table `verify` prints

See the worked example below for the real output on a reference folder. Columns: benchmark | quantity | tool value
| reference value | unit | error % (signed) | tol % | status | peak loc. err mm | reference source [file:line],
then one line per map, the notes and `N passed, M failed`.

* error % is signed, `100 (tool - reference) / reference`; tolerances are the brief's (Z0 / eeff 3 %, DC R and
  IR drop 3 %, loop L 5 %, AC R 10 %, peak E / H 10 %, map L2 10 %) and, for C/L matrix entries (3 %) and
  NEXT/FEXT (10 %), the tool's own acceptance levels;
* a row the tool labels SELF-REF becomes PASS/FAIL against the external reference (`(was SELF-REF)`);
* malformed files are listed as `error: file:line: what is wrong (what to do)` and count as failures;
  reference values that match no tool row are listed as notes; `--json OUT` writes the comparison
  (`schema: "pcbem.verify/1"`);
* `--html OUT` writes the same table as a page: status colours, each row linked to its reference file (with the
  line), the notes, and per map a figure of tool |F|, reference |F| on the tool grid and
  |F_tool - F_ref| / max |F_ref| (in `<OUT stem>_figures/`). Example: [`example_verify.html`](example_verify.html);
* if **no** reference value matches a tool row (an empty folder, wrong file names, the tool's quantity names not
  used) `verify` prints `error: no reference value matched any tool row ...` and exits with status 1, never
  `0 passed, 0 failed` with status 0.

Board-region references (`refs/<region id>.csv`) have no benchmark row: compare their `R_dc` / `L_dc` with the
run's `results.json` (`refinements`: tier 2, `tables.loop_inductance`: tier 1).

## Worked example: check your first real run against this

[`example_refs/`](example_refs/) is a **synthetic** reference folder in the formats a first COMSOL run produces
(written by `python scripts/make_verify_example.py`; the scalar values are plausible numbers, *not* COMSOL results,
and the V8b map is the exact Biot-Savart field of the filament):

| file | format | what it shows |
|---|---|---|
| `V2.txt` | COMSOL table export, `% Z0 (Ω)` | an exact-reference row; the unit `Ω` is read as ohm |
| `V5b.txt` | COMSOL table export, `% mesh_scale (1)   L_dc (nH)    L_1MHz (nH)`, two rows | a mesh-halving sweep: the **last** row is used, nH converted to H; two SELF-REF rows become PASS; the extra `mesh_scale` column is listed as a note |
| `V1b.csv` | the scripts' CSV | two SELF-REF rows become PASS |
| `V8b_H.txt` | COMSOL data export, `% Length unit: mm`, columns `mf.Hx (A/m)` ... on a 45 x 45 grid over +-12 mm | the map is interpolated onto the tool's 41 x 41 grid (+-10 mm, 0.5 mm) |

The full loop on the COMSOL machine is

```bash
pcb-em-sim export-reference --benchmark V5b --out refmodels/       # or use reference_scripts/ as committed
python refmodels/V5b_mph.py                                       # COMSOL: writes refmodels/refs/V5b.csv
python refmodels/V5b_mph.py --mesh-scale 0.5   # mesh check (header): rewrites refs/V5b.csv, keep the first
pcb-em-sim verify --refs refmodels/refs --results docs/verification/benchmarks_full.json
```

and on the example folder (the same run as a page: [`example_verify.html`](example_verify.html)):

```
$ pcb-em-sim verify --refs docs/verification/example_refs --results docs/verification/benchmarks_full.json
pcb-em-sim verify: tool results docs/verification/benchmarks_full.json (full profile) vs external references
benchmark | quantity                        | tool value  | reference value | unit | error %  | tol % | status              | peak loc. err mm | reference source
---------------------------------------------------------------------------------------------------------------------------------------------------------------------
V1b       | Z0                              | 50.1578     | 50.21           | ohm  | -0.104   | 3     | PASS (was SELF-REF) | -                | SYNTHETIC example (not a COMSOL result) (COMSOL Multiphysics 6.2.0.290) [V1b.csv:2]
V1b       | eeff                            | 3.30255     | 3.2991          | 1    | +0.104   | 3     | PASS (was SELF-REF) | -                | SYNTHETIC example (not a COMSOL result) (COMSOL Multiphysics 6.2.0.290) [V1b.csv:3]
V2        | Z0                              | 47.8787     | 47.951          | ohm  | -0.151   | 3     | PASS                | -                | COMSOL table export V2.txt (COMSOL 6.2.0.290) [V2.txt:7]
V5b       | L_dc                            | 2.21916e-08 | 2.22700e-08     | H    | -0.352   | 5     | PASS (was SELF-REF) | -                | COMSOL table export V5b.txt (COMSOL 6.2.0.290) [V5b.txt:8]
V5b       | L_1MHz                          | 6.50408e-09 | 6.53100e-09     | H    | -0.412   | 5     | PASS (was SELF-REF) | -                | COMSOL table export V5b.txt (COMSOL 6.2.0.290) [V5b.txt:8]
V8b       | map_L2 (H map rel. L2)          | 0.00253277  | -               | 1    | L2 0.253 | 10    | PASS                | -                | COMSOL data export V8b_H.txt (COMSOL 6.2.0.290) [V8b_H.txt]
V8b       | H_map_peak (max |H| on the map) | 36.6379     | 36.6261         | A/m  | +0.032   | 10    | PASS                | 0.000 (tol 1)    | COMSOL data export V8b_H.txt (COMSOL 6.2.0.290) [V8b_H.txt]
  V8b map: 1681 of 1681 grid points compared (points within 0.2 mm of conductors excluded; 0 outside the reference); linear interpolation of the reference (2025 points) onto the tool grid
  note: reference V5b mesh_scale (V5b.txt:8) not compared: no tool row
7 passed, 0 failed; 4 former SELF-REF row(s) now checked against an external reference; 3 tool row(s) of these benchmarks have no reference value
$ echo $?
0
```

What to look for in your own run: every row of your benchmarks appears (a missing row is listed as a note: check
the quantity name); `reference source` names your file and line; the map line says how many grid points were
compared and whether the reference was interpolated; `peak loc. err` is within its tolerance.

A FAIL and a malformed file (here `V2.txt` edited to 50.6 Ω and `L_dc` typed as `22.1O` in a CSV) look like this,
with exit status 1:

```
V2        | Z0       | 47.8787    | 50.6            | ohm  | -5.378  | 3     | FAIL   | -                | COMSOL table export V2.txt (COMSOL 6.2.0.290) [V2.txt:7]
Reference file errors (each counts as a failure):
  error: refs/V5b.csv:2: value '22.1O' is not a number
0 passed, 2 failed (1 malformed reference file(s))
```
