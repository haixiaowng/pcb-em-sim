# pcb-em-sim interface contract (planner, job 108)

This file fixes the interfaces that the locked functional tests (`tests/functional/test_J*.py`) and the
jobs rely on. Jobs may **add** commands, options, JSON fields and DOM elements. They must not rename or remove
anything listed here without a planner change. All JSON is UTF-8. All physical values are **SI** (m, Ω, H, V, A, Hz, s, K, V/m, A/m, A/m²).

## 1. Package and environment

- Package `pcb_em_sim` in `src/pcb_em_sim/` (src layout, `pyproject.toml`, console script `pcb-em-sim`, also `python -m pcb_em_sim`).
  `pcb_em_sim.__version__` exists. `pcb-em-sim --version` prints it.
- Suggested layout: `board/` (model, kicad, gerber, odbpp, ipc2581, stackup), `datasheets/`, `tier0/` (closed forms),
  `solvers/` (`fem2d`, `sheet_dc`, `peec`, `biot_savart`, `fem3d`), `verification/` (benchmark models, runner, export, verify),
  `analysis/` (orchestrator, findings, suggestions), `report/`, `ui/` (server + vendored static files), `config/thresholds.yaml`, `cli.py`.
- Environment: `environment.yml` (conda-forge, every package pinned `name=version`; pip section pinned `name==version`),
  created in user space with `~/opt/bin/micromamba` at `~/opt/envs/pcbem`. Tests use `PCBEM_PYTHON` (default `~/opt/envs/pcbem/bin/python`).
  DOLFINx JIT needs the env's compilers on `PATH`; the tool must arrange that itself (e.g. prepend `sys.prefix/bin` to `PATH` before importing dolfinx), so tests do not need to.
- `src/pcb_em_sim/data/reference_values.json` holds the pinned exact references (V1a, V2, V4a, V5a, V6a, V7a, V8a, V8b). It is pinned: read it, never edit it.
- The core never imports from `docs/research/` and never needs the network. The optional Anthropic layer is used only if `ANTHROPIC_API_KEY` is set.

## 2. Coordinates

Board coordinates are metres in the **KiCad frame** (x to the right, y downwards, KiCad's origin). Gerber, ODB++ and IPC-2581 importers map into the same orientation (y flipped from Gerber's y-up), so a point means the same thing for every format and in the UI. The UI shows the same frame in mm.

## 3. `pcb-em-sim import BOARD [--stackup stackup.yaml] [--json OUT] [--geometry OUT]`

BOARD is a `.kicad_pcb`, a Gerber/Excellon directory or `.zip` (optional `.gbrjob`), an ODB++ directory/`.tgz`, or an IPC-2581 `.xml`/`.cvg`.
Errors: non-zero exit and a message naming the file and, for parse errors, the line (and column or token).

Board summary JSON (`schema: "pcbem.board_summary/1"`):
```
{ "schema", "source": {"path", "format": "kicad|gerber|odbpp|ipc2581", "format_version"},
  "n_copper_layers": int,
  "copper_layers": [ {"name", "index", "thickness_m", "copper_area_m2", "source": "file|user|default"} ],   # ordered top -> bottom
  "board_bbox_m": [x0, y0, x1, y1], "board_size_m": [w, h], "thickness_m",
  "stackup": [ {"name", "type": "copper|dielectric|mask", "thickness_m", "er", "loss_tangent", "material", "source": "file|user|default"} ],
  "n_nets": int,            # named nets; the unnamed KiCad net 0 is NOT counted
  "nets": [names], "n_footprints": int,
  "footprints": [ {"ref", "value", "x_m", "y_m", "rotation_deg", "side": "top|bottom"} ],
  "n_vias": int, "n_tracks": int, "n_zones": int,
  "assumptions": [ {"field", "value", "unit", "reason"} ],   # every default / value not read from the input
  "warnings": [str] }
```
`copper_area_m2` = area of the union of all copper on the layer (tracks, arcs, pads, via annuli, filled zones / regions; for Gerber: dark minus clear polarity).
`--geometry` writes the render geometry the UI and report use (per-layer polygons, outline, pads, vias, footprints, nets); its format is the builder's choice, documented in this file by J2.

**J2 additions to the board summary** (all optional for readers): `name`, `tool_version`, `source.generator`,
`copper_layers[].kind` (KiCad layer type / ODB++ type), `copper_layers[].aliases` (other names of the layer, e.g. the
canonical `F.Cu` of a layer the designer named `Top`), `board_area_m2` (area of the outline polygon), `thickness_source`,
`stackup[].copper_weight_oz` (copper layers, derived from the thickness), `stackup[].subtype` (`core`, `prepreg`, ...),
`stackup[].sources` (per value: `{"thickness_m": "file", "er": "default", ...}`; `stackup[].source` is the weakest of them),
`has_nets` (false for Gerbers without X2 net attributes), `n_pads`, `n_arcs`, `n_holes {plated, non_plated}`,
`import_time_s`, `stackup_confidence` (`user`, `file`, `cad_default`, `partial` = file values plus report defaults,
`default` = no stackup values in the input), and `assumptions[].category` (`stackup` for report defaults, `cad_default`
for values read from the file that equal the CAD tool's built-in default). Copper areas exclude drilled holes for every format.
Option `--preview PNG` writes a matplotlib picture of every copper layer.

Import rules worth knowing (J2):
- Copper layer names: KiCad 5 uses the file's names (`Top`, `GND`, ...); KiCad 6-9 use the designer's user name when the
  layer table gives one (`(0 "F.Cu" signal "Top")` -> `Top`, alias `F.Cu`), else the canonical name; Gerbers use the
  `.gbrjob` copper names if present, else `F.Cu`, `In1.Cu`, ..., `B.Cu` by order; ODB++ and IPC-2581 use their layer names.
- Every copper layer, whatever the format, also answers to its canonical KiCad name by stack position (`F.Cu`,
  `In1.Cu`, ..., `B.Cu`) through `aliases` (summary and geometry), and `Board.layer()` falls back to a case-insensitive
  match, so `Top`, `TOP` and `F.Cu` address the same layer in a KiCad, Gerber, ODB++ or IPC-2581 import. Display names
  stay as written in the file (ODB++ upper-cases them: `TOP`, `GND`; the original case is not in the export).
- Gerber nets come from X2 object attributes (`.N`); copper islands (pours) inherit the majority net of the netted pads and
  tracks inside them; components come from `.P` pin attributes (position = centre of their pads, value unknown); vias from
  X2 `ViaPad` flashes over plated holes, else (no X2) from plated round holes <= 0.6 mm that are not pins (flagged in
  `warnings`). Gerber, ODB++ and IPC-2581 coordinates keep the file origin (KiCad's aux origin if one was used to plot).
- Stackup priority: user `stackup.yaml` > the input (KiCad `(setup (stackup))`, `.gbrjob` `MaterialStackup`, IPC-2581
  `<Stackup>`/`<Spec>`, ODB++ layer `attrlist`) > report defaults (FR-4 εr 4.4, tan δ 0.02, 1.6 mm, 35 µm copper; dielectric
  thickness = (board thickness - copper) split equally). Each default is an `assumptions` entry (`board_thickness`,
  `copper_thickness[<layer>]`, `dielectric_thickness[<layer>]`, `er[<layer>]`, `loss_tangent[<layer>]`).
- KiCad writes its built-in default stackup (εr 4.5, tan δ 0.02, 35 µm copper, board thickness minus copper and 10 µm
  masks split equally) into the board and every export, whether or not the designer set it. When a KiCad-generated
  input's stackup equals that default exactly, its values keep source `file` but each one is also listed as an
  assumption with category `cad_default` (same field names as above), a warning is added and `stackup_confidence` is
  `cad_default`. A `stackup.yaml` that sets the values removes those assumptions.
- ODB++: KiCad 9 writes no stackup values (empty `attrlist` files, no `matrix/stackup.xml`); the layer order and the
  core/prepreg rows come from `matrix/matrix`, the values are report defaults, and a warning says so.
  `matrix/stackup.xml` is not read.

### Render geometry (`--geometry`, run folder `geometry.json`, `schema: "pcbem.geometry/1"`)

Metres, KiCad frame (x right, y down), coordinates rounded to 0.1 µm, copper polygons simplified with a 0.5 µm tolerance
(default `--geometry-lod full`). A polygon is `{"exterior": [[x, y], ...], "holes": [[[x, y], ...], ...]}` (rings not
repeated at the end).
```
{ "schema": "pcbem.geometry/1", "tool_version", "units": "m", "frame", "board": name,
  "lod": "full|ui|overview", "simplify_m", "encoding": "nested|flat", "quantum_m" (flat only),
  "bbox_m": [x0, y0, x1, y1],
  "outline": {"polygons": [polygon],                      # board shape (cut-outs as holes)
              "segments": [[[x, y], ...], ...]},          # Edge.Cuts / profile centre lines as drawn
  "copper_layers": [names, top -> bottom],
  "layers": [ {"name", "aliases": [other names, e.g. "F.Cu"], "index", "side": "top|inner|bottom", "copper_area_m2",
               "nets": [ {"net": name ("" = no net), "area_m2", "polygons": [polygon]} ]} ],   # union per net per layer
  "pads": [ {"footprint": ref, "number", "net", "kind": "smd|thru_hole|np_thru_hole|connect|feature",
             "shape", "x", "y", "rotation_deg", "size": [w, h], "layers": [names], "drill": [dx, dy] | null,
             "outline": [[x, y], ...]} ],
  "vias": [ {"x", "y", "d", "drill", "net", "layers": [names], "kind": "through|blind|micro"} ],
  "holes": [ {"x", "y", "d", "plated": bool, "end": [x, y] | null} ],      # end = slot end point
  "footprints": [ {"ref", "value", "x", "y", "rotation_deg", "side", "lib_id",
                   "bbox": [x0, y0, x1, y1] | null, "courtyard": [[[x, y], ...], ...], "pads": [numbers]} ],
  "nets": [names], "has_nets": bool,
  "nets_synthetic": bool, "islands": {synthetic net: [island ids]} (only when nets_synthetic) }
```
**Boards without a netlist** (Gerbers without X2 `.N` attributes, `has_nets: false`): every copper island gets a stable
id `island:L<layer 1..n>:<k>` (islands numbered by bounding-box lower edge, then left edge) and islands joined through a
via (its pad layers) or a plated hole / through-hole pad (every layer) form one synthetic net `~net<k>`. Then
`nets_synthetic` is true, `nets` lists the synthetic names, each `layers[].nets[]` entry is one island
(`{"net": "~net7", "island": "island:L2:31", "area_m2", ...}`; several entries may share a net) and `vias[].net` is the
via's synthetic net. Connections made only through components (resistors, 0 Ω links) are not visible. On both example
boards the synthetic nets reproduce the X2 netlist exactly (no mixed, no split nets). The board summary then carries
`synthetic_nets: {"n_islands", "n_nets", "method"}`. `pcb_em_sim.board.islands.island_nets(board)` gives the same data
in Python (`layer_nets(layer)` -> `{net: geometry}`) for the J3 DC solver.
The per-net polygons of a layer tile that layer's copper (their union is the layer's copper); a UI highlights a net by
drawing its polygons on every layer, plus its pads and vias.

Size options (copper is about 90 % of the file; everything else is the same in every mode). Measured on the
100 x 100 mm 4-layer MPPT board:

| `--geometry-lod` | copper tolerance | flat quantum | nested | `--geometry-encoding flat` |
|---|---|---|---|---|
| `full` (default) | 0.5 µm | 0.1 µm | 6.0 MB | 4.6 MB |
| `ui` | 5 µm | 1 µm | 2.8 MB | 2.1 MB |
| `overview` | 25 µm | 5 µm | 1.9 MB | 1.5 MB |

`area_m2` and `copper_area_m2` are always the exact (unsimplified) values. With `encoding: "flat"` each net entry is
`{"net", "area_m2", "xy": [x0, y0, x1, y1, ...], "rings": [...], "polys": [...]}` instead of `"polygons"`: `xy` holds
integers in units of `quantum_m` (metres = value x `quantum_m`; fits an `Int32Array`), `rings[k]` is the point index
where ring k starts plus a final entry = number of points, and `polys[j]` is the ring index where polygon j starts (its
exterior; the following rings up to `polys[j + 1]` are its holes) plus a final entry = number of rings. Decoding sketch:
```
for j in range(len(polys) - 1):
    rings_j = [xy[2*rings[k]:2*rings[k+1]] for k in range(polys[j], polys[j+1])]   # first = exterior, rest = holes
```
The UI (J8) should request `lod=ui, encoding=flat` for the first view and `full` only when zooming into detail.

`pcb-em-sim doctor [--json]` (J2 addition) prints dependency versions, the machine and whether tier 2 (DOLFINx) is available.

`stackup.yaml` (user override, all keys optional except `layers`):
```yaml
board_thickness_m: 1.6e-3
layers:                      # top -> bottom, copper and dielectric interleaved
  - {name: F.Cu,  type: copper,     thickness_m: 35e-6}
  - {name: core1, type: dielectric, thickness_m: 0.48e-3, er: 4.2, loss_tangent: 0.015, material: FR4}
  ...
```
Values from this file get `source: "user"`.

## 4. `pcb-em-sim datasheets PDF_OR_DIR... [--board BOARD] [--overrides FILE] [--out DIR] [--json OUT]`

Writes `DIR/datasheet_values.json` (and `--json OUT` if given) and `DIR/datasheet_overrides.yaml`.
```
{ "schema": "pcbem.datasheet_values/1",
  "files": [ {"file", "sha256", "pages", "part"} ],
  "values": [ {"part", "parameter", "value", "unit", "file", "page", "bbox": [x0, top, x1, bottom],
               "text", "confidence": 0..1, "method": "table|labelled_line|free_text|llm_cited",
               "status": "accepted|needs_review|confirmed|overridden", "original_value"} ],
  "sections": [ {"file", "kind": "layout_guidelines|pin_functions|electrical_characteristics|...", "title", "page", "bbox"} ],
  "pins": [ {"part", "pin", "name", "function", "file", "page"} ] }
```
`file` is the PDF's basename; `page` is 1-based. Canonical parameter names: `f_sw`, `t_rise`, `t_fall`, `t_prop`,
`i_peak_source`, `i_peak_sink`, `i_out_max`, `i_limit`, `v_in_min`, `v_in_max`, `v_out`, `v_fb`, `v_supply_min`, `v_supply_max`.
When a part has variants (e.g. LMR16006X / Y) and `--board` is given, the value for the variant on the board is the accepted one.

`datasheet_overrides.yaml`, read back with `--overrides` (also by `analyse`):
```yaml
overrides:
  - {file: lmr16006.pdf, part: LMR16006X, parameter: f_sw, value: 700e3, unit: Hz, status: confirmed}      # or status: overridden
```
An overridden value keeps its original provenance (`file`, `page`, `text`) and records `original_value`.

**J3 additions** (fields added, nothing renamed; extra options `--threshold 0.8`, `--no-llm`, `--html FILE`, `-q`):

- Every candidate the patterns find is kept, with one *selected* value per (file, part, parameter).
  `values[].role`: `selected` | `supporting` (agrees with the selected value) | `conflicting` (an equally or less
  reliable source with another value) | `other_variant` (a variant that is not the selected part, e.g. LMR16006Y's
  2.1 MHz when the board has LMR16006X). Only `selected` values carry `accepted`/`needs_review`/`confirmed`/`overridden`;
  all others have **`status: "alternative"`**. Consumers (analyse, UI) use `role == "selected"`.
- `values[]` also has `variant` (part names written with the value, or null), `column` (`min|typ|nom|max|value`
  for table values), `section` (kind of the enclosing section), `value_bbox` (box of the number alone), `notes`
  (why the confidence was adjusted), and after overrides `override_note`, `override_source`. `method: "user"`
  marks a value that exists only in the overrides file (`page`/`bbox` null).
- `files[]` adds `generic_part`, `part_source` (`board|file name|title`), `family`, `variants`, `board_refs`
  [{ref, value}], `title`, `extraction_s`, `path`.
- `sections[]` adds `part`, `end_page`, `excerpt` (first ~800 characters of the section text); kinds:
  `layout_guidelines, layout_example, pin_functions, electrical_characteristics, switching_characteristics,
  timing_requirements, recommended_operating_conditions, absolute_maximum_ratings, esd_ratings, thermal_information,
  typical_characteristics, power_supply_recommendations, application_information, revision_history,
  device_comparison, mechanical, ordering`.
- `pins[]` adds `type` (I/O/G/P as printed), `numbers` ({package column: pin number}) and `bbox`.
- Top level adds `tool`, `created`, `threshold`, `board` ({path, matched: [{ref, value, file, part}]} or null),
  `assumptions` (category `datasheet`, same shape as results.json assumptions plus `ref`, `part`, `parameter`:
  board ICs without a datasheet - switching candidates get explicit defaults for f_sw, t_rise, t_fall, i_out_max -
  and selected values that need review), `parts_without_datasheet` [{ref, value, part, switching_candidate,
  evidence}], `overrides` ({file, applied: [log lines]}), `llm` ({enabled, model, files: [{file, model, proposals,
  accepted, dropped: [{parameter, value, unit, reason, cited_text}], error}], note}), `summary` and `defaults`
  [{file (null for a part without datasheet), part, ref, parameter, value, unit, kind:
  `no_datasheet|missing_in_datasheet`, part_class, reason}]: values the tool assumes because no datasheet states them
  (switch-node ICs without a datasheet; edge times of a matched regulator; the controller-set f_sw of a gate driver).
  Each default is also an assumption and is written to `datasheet_overrides.yaml` with `status: default`.
- `board_pins` (with `--board`): [{ref, part, file, page, pin, name, type, net, package_column, column_choice,
  check}] - every datasheet pin of a matched board part with the board net on that pad (package column chosen
  from the footprint); `check` flags a ground pin on a non-ground net or vice versa.
- `datasheet_overrides.yaml` entries may omit `file` for a part without a datasheet (`{part: TX4138, ref: U5,
  parameter: f_sw, value: 1.2e6, unit: Hz, status: overridden}`); `value` may be a string with a unit (`"700 kHz"`).
  An override for a parameter that was not extracted adds a value with `method: "user"` and replaces the default.
- Confidence: table 0.90, labelled line 0.80, free text 0.65, llm_cited 0.60; symbol-only label -0.05, unit from a
  neighbouring row -0.10, fallback column -0.05; +0.05 per further page with the same value (max +0.10); -0.15 when an
  equally reliable source gives a value more than 10 % away with at least 40 % of the support. `llm_cited` values are
  always `needs_review`.

## 5. `pcb-em-sim benchmarks [--quick] [--only V1,V5,...] [--json OUT] [--maps-dir DIR]`

Prints the pass/fail table and writes JSON (`schema: "pcbem.benchmarks/1"`):
```
{ "schema", "profile": "quick|full", "created", "tool_version", "machine": {"cpu", "cores", "ram_gb", "os"},
  "rows": [ {"benchmark", "quantity", "tool_value", "reference_value", "unit", "error_pct", "tolerance_pct",
             "status": "PASS|FAIL|SELF-REF", "self_ref_ok": bool|null, "reference_source",
             "tool_location_m": [..]|null, "peak_location_error_mm": float|null,
             "map_file": path|null,          # relative to the JSON file's folder, or absolute
             "provenance": {"tier", "method", "solver", "solver_version", "mesh", "dofs", "frequency_hz",
                            "boundary_conditions", "convergence"} } ] }
```
Exit code 0 when no row is FAIL. Rows (benchmark / quantity) that must exist:

| benchmark | quantities | status |
|---|---|---|
| V1a | Z0, eeff | PASS (Hammerstad-Jensen, t = 0) |
| V1b | Z0, eeff | SELF-REF (t = 35 µm) |
| V2 | Z0 | PASS (Cohn) |
| V3 | Z0_even, Z0_odd, C11, C12, L11, L12, NEXT, FEXT | SELF-REF |
| V4a | R_dc | PASS |
| V4b | V_probe1 … V_probe9, J_map_L2 | SELF-REF |
| V5a | L_dc, L_1MHz (tier-1 PEEC), L_dc_tier2 (DOLFINx) | PASS |
| V5b | L_dc, L_1MHz | SELF-REF |
| V6a | Rac_Rdc | PASS |
| V6b, V6c | Rac_Rdc | SELF-REF |
| V7a | E_peak (+ location) | PASS |
| V7b | E_peak | SELF-REF |
| V8a | H | PASS |
| V8b | H_center, H_peak, map_L2 (+ `map_file`) | PASS |

A SELF-REF row's `error_pct` is against the tool's own converged (Richardson) value and `self_ref_ok` says whether that is within tolerance; SELF-REF is never shown as PASS.
`--quick` must still meet every tolerance and run all V1-V8 in ≤ 6 min on this machine; the default (full) profile is what `docs/verification/benchmarks_full.json` records.

Field-map CSV (tool output and reference input), the report's documented format: header `x,y,z,<f>x,<f>y,<f>z`, SI, one row per grid point (e.g. `x,y,z,Hx,Hy,Hz`; V4b uses `Jx,Jy,Jz`).

**J4 additions** (fields added, nothing renamed; extra options `--workers N`, `--list`, `-q`):
- Top level: `wall_time_s`, `workers`, `cases` [{id, group, title, kind: `exact|self-ref`, runtime_s, error}],
  `summary` {passed, failed, self_ref, self_ref_converged}. A case whose solver raises gets FAIL rows with the error in
  `reference_source` and `provenance.error` (never a silent gap).
- Rows: `provenance.convergence` is the Richardson block `{method, levels: [{scale, value, dofs}], extrapolated,
  observed_order, error_estimate_pct, extrapolation_band_pct, last_change_pct, monotone}` (scale = element-size
  factor; `error_estimate_pct` = finest vs extrapolated, or, when the levels are not monotonically converging
  (`monotone: false`, including a stalled last step), the largest of the last two mesh-to-mesh changes;
  `extrapolation_band_pct` = spread of the extrapolations with order p and 2p; 3 levels, h ratio 2 in
  `--quick`, sqrt 2 or 2 in full). `provenance.cross_checks` lists the tier-0 closed forms for the same geometry
  (`{method, value, diff_pct_tool_vs_this}`, or `value: null, applicable: false, note` when the closed form does
  not apply, e.g. the skin-shell R_ac with t < 2 delta or a return plane; IPC-2141 only as a labelled comparison), plus `mesh_spec_finest`,
  `runtime_s`, `entities: [{"benchmark": id}]`. V7 rows carry `provenance.h_peak_m` (cell size at the peak) and exact
  rows with a pinned peak location `location_tolerance_mm` = max(0.1 mm, 2 h_peak); a location outside it is FAIL.
- SELF-REF rows: `reference_value` = the extrapolated value, `error_pct` = finest vs extrapolated (non-monotone
  levels: `error_pct` = `error_estimate_pct`, `convergence_note: "non-monotone"`), `self_ref_ok` = |error| and the
  mesh error estimate both within the quantity's tolerance. Rows carry `tolerance_source`: `brief` for the
  fixed tolerances, `tool` for the tool's own self-ref acceptance levels (C11/C12/C22/L11/L12/L22 3 %, NEXT/FEXT
  10 %; the brief sets none for these; marked `*` in the CLI table and † in the HTML); rows also carry
  `error_estimate_pct`. Sharp copper corners get graded refinement balls (`fem2d.with_corner_balls`). `V4b J_map_L2`: `tool_value` = relative L2 of the
  finest |J| map vs its pointwise Richardson extrapolation (fraction), `reference_value` 0, `error_pct` = 100 x L2,
  `map_file` = `V4b_J.csv` (all 41 x 41 points, `nan` inside via holes; z = 0 is the plane's mid-plane).
- The printed table shows `SELF-REF ok` / `SELF-REF NOT CONVERGED`, never PASS, and ends with
  `N passed, M failed; K SELF-REF rows (...)`. Exit code 1 if any row is FAIL.
- Coupling coefficients: `NEXT` = (L12/L11 - C12/C11)/4 (saturated backward), `FEXT` = -(L12/L11 + C12/C11)/2
  (multiply by flight time / rise time for the far-end amplitude); C is the Maxwell matrix per metre (C12 < 0),
  L = mu0 eps0 inv(C0).
- Registering a case (J5+): add a module to `pcb_em_sim.verification.registry.CASE_MODULES` that calls
  `register(Case(id, group, title, kind, quantities, model_fn, run_fn(profile, maps_dir) -> rows, weight))` and builds
  rows with `exact_row(...)` / `self_ref_row(...)`.

Tier-1 Python APIs (J4) used by `analyse`:
- `pcb_em_sim.tier0.closed_forms`: every model returns `Value(value, unit, provenance)` with `provenance.validity`
  `{range, inputs, in_range, violations, note}`; out-of-range use is flagged, never silent.
  `clearance_screen(V, gap, e_limit, enhancement=3, copper_t=None, plane_distance=None)`: value = naive V/gap
  (`screen_only: true`, never a peak field); `flag` = `E_bound_v_per_m > e_limit` with
  `E_bound = max(enhancement V/gap, 1.25 E_edge_two_cylinder, 1.25 E_edge_to_plane)` (rounded edges r = t/2;
  `copper_t_assumed: true` when t defaulted to 35 um). Bound checked at 1.36-3.1x the 2D FEM peak (J4 sweeps).
- `pcb_em_sim.solvers.xsection`: `microstrip(w, h, t, er, mask=(t_m, er_m))`, `stripline(w, b, t, er, offset)`,
  `coupled_microstrip(w, s, h, t, er, mask)`, `clearance_gap(V, gap, t, w1, w2, h, er, edge_radius=t/2, mask,
  plane_depth)`, `trace_ac_resistance(w, t, f, h=plane distance or None)`; each returns
  `{quantity: {"value", "unit", "provenance"}}` (clearance: `provenance.location_local_m` across the gap, `h_peak_m`,
  `peak_conductor`; `cross_checks` carry V/gap and the tier-0 flag bound).
- `pcb_em_sim.solvers.sheet_dc`: `model_from_board(board, net, h=0.4e-3)` -> (`SheetDCModel`, assumptions);
  `pad_terminal(board, model, ref, number, current=... | voltage=...)`; `solve_sheet_dc(model)` -> `SheetDCResult`
  with `terminal_voltage`, `terminal_current`, `ir_drop(reference)`, `via_current`, `sample(layer, points)` (V, Jx,
  Jy, |J|), `layer_stats()`, `balance_rel` (< 1e-9) and `provenance()`.

Tier-1 PEEC and tier-2 3D APIs (J5) used by `analyse --analyses loops` and `analyse --refine`:
- `pcb_em_sim.solvers.inductance`: exact partial inductances of rectangular bars (Hoer-Love / Ruehli 64-term
  formula, `mutual_parallel_bars`, `self_inductance_bar`), Grover parallel filaments, Neumann quadrature for skew
  filaments (`mutual_skew_filaments`), and `partial_inductance_matrix(p0, p1, width, thick, wdir)` (exact within
  2 x the largest cross-section dimension, 2-point Gauss sub-filaments up to 5 x, filaments beyond; perpendicular
  pairs are 0).
- `pcb_em_sim.solvers.peec`: `PeecModel` (`add_node`, `add_bar`, `add_wire` = equal-area square-filament bundle,
  `add_contact`, `set_port(n_plus, n_minus, column=...)`) and `solve(model, freqs)` -> `PeecResult` with `Z`, `L`
  (H; DC = I^T Lp I, AC = Im Z / omega), `R` (ohm), `currents[freq_index]` per filament (A, 1 A at the port),
  `field(points, freq_index)` (H in A/m, complex at AC) and `info` (`n_filaments`, `n_meshes`, `runtime_s`).
  Mesh-current formulation: planar faces per sheet group plus fundamental cycles, dense LU.
- `pcb_em_sim.solvers.peec_board`: `HotLoop(name, port=(ref, pad_plus, pad_minus), shorts=[(ref, pad_a, pad_b)],
  nets=None, window=None)`; `loop_from_board(board, loop, grid=GridSpec(...), max_filaments=4000,
  body_height=0.3e-3)` -> (`PeecModel`, `SheetModelInfo`, assumptions); `analyse_loop(board, loop, freqs=(0, 1e6),
  profile="smoke"|"full", map_height=1e-3, map_n=41, maps_dir=None)` -> `{"loop", "freqs_hz", "L_h", "R_ohm",
  "provenance", "assumptions", "map", "model", "result"}`. Window: the loop's pads and forward-path copper bbox plus
  5 mm, clamped to 30-40 mm per side. Each (layer, net) is its own sheet of cell-centre bars on a graded tensor grid
  (cells 0.2-1.0 mm, coarsened in 1.1x steps to the filament budget); pads are equipotential; vias and
  through-hole barrels are equal-GMD bars with the barrel resistance (25 um plating), and every cell of the drilled
  hole is copper of each sheet the barrel joins (the barrel meets the whole pad ring); the port component and closed
  switches are post + bridge paths 0.3 mm above the pad surface (`provenance.assumptions`). Profiles: smoke 7000 /
  full 12000 filaments (coarse level at 0.7 x the budget), always two grid levels; `provenance.convergence[freq]`
  = Richardson block over the two levels; `provenance.accuracy_note` states the tier-1 accuracy (1-2 % at DC,
  about 3-5 % at 1 MHz until V5b is checked against COMSOL/Maxwell). R_dc: when the loop is a series chain of nets
  (`loop_chain`), `dc_resistance_fem` solves each net with the J3 sheet-DC FEM on the true copper polygons of the
  window (1 A in at the entry pad, 0 V at the exit pad) and `R_ohm` = the PEEC grid's R(f) x R_dc(FEM) /
  R_dc(grid) (`R_ohm_grid`, `R_dc_fem` and `provenance.R_method` keep both); the cell grid follows diagonal and
  round copper as a staircase (a 45 degree strip conducts 6-37 % worse at 0.5 mm cells). `CUT_CELLS` (off) gives
  partial cells and face widths instead; it lowered the loop L by 3-4 %. MPPT buck loop (C4, Q1/Q2 2-3): 9-12 s
  (smoke) / 20-22 s (full) per loop on an 8-core laptop (brief: about 1-5 s, deviation logged); L = 6.23 / 2.91 nH
  (smoke) and 6.06 / 2.74 nH (full) at DC / 1 MHz; R_dc 1.50 mOhm (grid alone 1.71-1.79).
- H map CSV (`<loop>_H.csv`, `V8b_H.csv`): header `x,y,z,Hx,Hy,Hz` in m and A/m, rows y-outer / x-inner; at AC
  the values are the real parts and `Hx_im,Hy_im,Hz_im` columns are appended (peak phasors, 1 A port current).
- `pcb_em_sim.solvers.fem3d` (tier 2, DOLFINx; `FeatureUnavailable` when DOLFINx is missing):
  `magnetostatic(msh, J, dirichlet_facets, eps_gauge, rtol)` (N1curl + CG/hypre AMS, returns `two_W`, `dofs`,
  `iterations`), `ball_average_curl`, `wire_loop_inductance(a, b, r, scale)` (octant model, validated by V5a
  `L_dc_tier2`) and `refine_loop(...)`, a thin wrapper of `fem3d_region.refine_loop`.
- `pcb_em_sim.solvers.fem3d_region` (tier-2 board regions, used by `analyse --refine` and the V5b `L_dc_tier2`
  row): `refine_loop(board, loop, bbox=None, profile="smoke"|"full", body_height=None, voltages=None,
  map_height=1e-3, maps_dir=None)` -> `{"L_dc" (H), "R_dc" (ohm), "ir_drop_V_per_A", "terminals": [{"terminal":
  "REF.PAD", "V_per_A"}] (potential of every port/switch terminal for 1 A, port minus = 0), "J_per_layer":
  {layer: {"J_max_A_per_m2_per_A", "location_m", "J_mean_A_per_m2_per_A"}}, "E_peak_v_per_m",
  "E_peak_location_m", "E_voltages", "L_dc_field" (full profile only), "map": {"file" (`<loop>_tier2_H.csv`,
  DC, same columns as above), "min", "max", "peak_location_m", ...}, "region_m", "margin_m", "nets", "vias",
  "dofs", "cells", "runtime_s", "tier": 2, "solver", "method", "status": "ok", "provenance", "levels"}`.
  `provenance`: `tier` 2, `solver` (DOLFINx ...), `solver_version`, `mesh`, `dofs` (conduction), `dofs_magnetostatic`,
  `cells`, `convergence` (L_dc over two mesh levels, coarse = 1.6 x the cell sizes) and `convergence_per_quantity`
  (`L_dc`, `R_dc`, `E_peak_v_per_m`), `cross_checks` (N1curl field energy), `separation` (cells cleared so that
  different nets never touch), `boundary_conditions`, `solver_detail`, `notes`, `entities`.
  Method: the cut region (loop pads bbox + 3 x the board thickness) as a graded tensor grid split into Kuhn
  tetrahedra; DC conduction (P1, CG + BoomerAMG) with 1 V / 0 V on the port terminals gives R, the IR drop and the
  3D current density of 1 A; the port body carries the current back (own Laplace solve); `L_dc` = 2 W / I^2 with W
  the exact magnetic energy of that current (cell-wise J as rectangular bars, Hoer-Love/Ruehli integrals); the
  full profile adds the N1curl field solve on the coarse level as a cross-check (a lower bound); electrostatics
  (P1) for `voltages` = {net: V} (default: the port's plus net at 1 V, the other nets at 0 V) gives the peak |E|
  in dielectric/air, a screening value (staircase corners are sharp). Profiles: smoke h_min 0.4 mm (MPPT buck
  loop 23 x 23 mm: about 35 s), full 0.35 mm (about 50-120 s); two levels, coarse = 1.6 x the cell sizes.
  `R_dc_check` compares R_dc with the J3 sheet-DC FEM of the same copper cut (`peec_board.dc_resistance_fem`),
  status `agrees` within 3 % else `UNRESOLVED`. Measured: V5b 21.6 nH vs 22.2 nH tier 1 (-2.8 %); MPPT buck loop
  L_dc 6.37 (smoke) / 6.30 nH (full) vs 6.1-6.2 nH tier 1; R_dc 1.485 / 1.487 mOhm vs 1.528 mOhm sheet-DC FEM
  (-2.7 %) and 1.50 mOhm tier 1 (whose R_dc is the same FEM on its 30 mm window; its cell grid alone gives 1.79).
  `solve_region(RegionGeometry, profile, voltages=None, map_height, maps_dir)` and `u_loop_geometry(params)` /
  `board_region_geometry(board, loop)` are the building blocks.
- `pcb_em_sim.verification.peec_validators`: `cross_checks_wire_loop(a, b, r, profile)` and
  `cross_checks_v5b(profile)` -> `{quantity: [{"method", "value" | None, "runtime_s", "note"}]}`. PyPEEC
  (optional, MPL-2.0) and FastHenry (only if `fasthenry` is on PATH; never bundled) appear in
  `provenance.cross_checks` of V5a/V5b rows, never as the primary value.

## 6. `pcb-em-sim export-reference (--benchmark ID | --all | --run RUN_DIR --region x0,y0,x1,y1) --out DIR`

Per model writes `<id>_model.json`, `<id>_mph.py` (MPh), `<id>_comsol.java` (comsolbatch) and `<id>_pyaedt.py` (PyAEDT).
`<id>_model.json` (`schema: "pcbem.reference_model/1"`): `{"id", "description", "dimension": "2d|2d_axisymmetric|3d", "units": "SI", "physics", "frequency_hz", "geometry": [...], "materials": [...], "excitations": [...], "probes": [...], "outputs": [...]}`.
Every number under `geometry`, `materials`, `excitations` and `probes` appears as a numeric literal, in SI, in each of the three scripts (the test parses them).
The scripts write `refs/<id>.csv` with header `benchmark_id,quantity,unit,value,x,y,z,source,solver,solver_version,mesh_info` and maps as `refs/<id>_<field>.csv`, so `verify --refs` reads their output directly.

**Model vocabulary (J4, `pcb_em_sim.verification.model`)**: the model JSON also has `schema`, `parameters` (the named
benchmark parameters the geometry and the tool's solver are both built from), `notes` and `reference` ({kind}).
Geometry primitives (SI; each has `name`, `material` or `role: "hole"`, and `role` = `domain|conductor|dielectric|hole`):
`rectangle` {x, y (lower-left), width, height, corner_radius?}, `circle` {x, y, radius}, `segment` {x0, y0, x1, y1}
(zero-thickness conductor), plus for 2.5D sheets `z` and `thickness` on the conductor primitive. Materials
{name, sigma, er, mur, loss_tangent?}. Excitations: `voltage` {target, value}, `ground` {target}, `terminal`
{target, value} (one Maxwell-matrix terminal), `current` {target, value} (A, + into the conductor; a target `<primitive>_rim` means the outer edge of that primitive; for 2D eddy
problems the total current through the cross-section), `open_boundary` {target, value} (outer boundary value: V = 0
or A_z = 0). Probes: `global` {quantity}, `point` {name, x, y, z, quantity}, `grid` {name, quantity, x0, x1, y0, y1,
z, nx, ny, exclude_within_m}, `boundary_max` {target, quantity}. The tool may solve a symmetric half of a model
(noted in `notes`); the model always describes the full physical problem.

**J6 extensions.** Region export: `--run RUN_DIR --region x0,y0,x1,y1` (board from the run's `manifest.json`)
or `--board BOARD --region ...`, with `--port REF:PAD:PAD` (the switch / capacitor body that closes the loop),
`--short REF:PAD:PAD` (repeatable; conducting switches), `--nets N1,N2` (default: the loop's nets) and `--name ID`;
region coordinates in mm, board frame. Region models have `reference.kind = "board_region"`, primitives
`polygon` {points, holes, z, thickness, net, layer}, `via` {x, y, drill, z0, z1, plating}, `prism` {points, z0, z1},
`cut` {x0, y0, ux, uy, z0, z1, width} and role `port`; excitation `loop_current`; outputs `R_dc` (port body
excluded), `L_dc` (loop closed through the port body) and an `H` grid map. Scripts may also write raw solver
exports to `refs/raw/` (ignored by `verify`). The scripts write to `$PCBEM_REFS_DIR` when set (else `refs/` next to the script); a benchmark export also writes `run_all_comsol.sh` (MPh or comsolbatch) and `run_all_maxwell.py` (PyAEDT), which run every script into `refs_comsol/` / `refs_pyaedt/` and then call `verify` (txt, JSON, HTML). Magnetic scripts add `<L quantity>_LCoil` rows (the solver's coil inductance), which
`verify` reports as consistency notes, not PASS/FAIL rows. Python API: `pcb_em_sim.verification.export.export_model(model, out)`,
`export_cli(...)`; `pcb_em_sim.verification.full_record()` returns the packaged full-profile benchmark document
(`docs/verification/benchmarks_full.json`, maps under `full_maps/`) for the UI.

## 7. `pcb-em-sim verify --refs DIR [--results BENCHMARKS_JSON]`

Without `--results` it runs `benchmarks --quick` itself. Reads, per benchmark:
- `<id>.csv` (scalars, header above) or `<id>.txt` (COMSOL table export: `%` header lines; the last `%` line names the columns as `quantity (unit)`; then whitespace-separated value rows);
- `<id>_<field>.csv` (maps, header above) or `<id>_<field>.txt` (COMSOL data export: `%` header lines, last one like `% x  y  z  mf.Hx (A/m)  mf.Hy (A/m)  mf.Hz (A/m)`, then whitespace-separated rows).

Prints `benchmark | quantity | tool value | reference value | unit | error % (signed) | tolerance % | PASS/FAIL | peak location error (mm) | reference source`,
for maps the relative L2 error, peak value error and peak-location distance, then the summary line `N passed, M failed`. Exit code non-zero on any FAIL.
A SELF-REF case with an external reference becomes PASS/FAIL against that reference.

**J6 extensions.** Options `--html OUT` (styled table, rows linked to their reference file and line, map difference figures in `<OUT stem>_figures/`), `--json OUT` (writes `schema: "pcbem.verify/1"`: `{created, results, tool_version, benchmarks_profile,
rows: [{benchmark, quantity, tool_value, reference_value, unit, error_pct, tolerance_pct, status, tool_status,
peak_location_error_mm, location_tolerance_mm?, reference_source, reference_file, map?}], errors: ["file:line: message"],
unmatched, not_compared, ignored_files, notes, summary: {passed, failed, file_errors, self_ref_now_checked,
unmatched_references, tool_rows_without_reference, nothing_compared}, nothing_compared_reason}`), `--workers N` and `-q`. Without `--results` only the benchmarks named by the reference
files are run. Map rows: the L2 row keeps the tool's quantity name (`map_L2`, `J_map_L2`) and a
`<field>_map_peak` row compares max |F|; references are linearly interpolated onto the tool's grid (exact match
when the points coincide), points within `exclude_within_m` of conductors are dropped, and peak locations of
mirror-symmetric maps match the nearest tied peak. Units with SI prefixes are converted; a malformed file is
reported as `file:line: message` and counts as a failure (exit 1). When no reference value matches any tool row, `verify` prints the reason and exits 1. Formats in `docs/verification/README.md`.

## 8. `pcb-em-sim analyse BOARD [--datasheets DIR] [--stackup FILE] [--overrides FILE] [--thresholds FILE] [--analyses dc,loops,clearance,impedance,acr[,thermal,pdn]] [--profile smoke|full] [--refine REGION]... [--out DIR]`

REGION is `x0,y0,x1,y1` in mm (board frame), or `finding:<id>`. Default profile `full`. `--smoke` = `--profile smoke`.
Smoke budget on this machine: ≤ 90 s per example board; with `--analyses loops --refine …` ≤ 180 s (the J7 gate runs three such runs plus an export within 600 s).

Run folder (one folder per run; the CLI and the UI write the same thing). `run_id` is the run folder's name; the UI's runs folder holds one subfolder per run:
```
RUN/
  manifest.json      schema "pcbem.run/1": run_id, created, board {path, name, sha256, format}, datasheets [...],
                     settings {profile, analyses, thresholds, refine}, status "queued|running|done|failed|cancelled",
                     steps [{name, status, started, elapsed_s, message}], wall_time_s, machine {cpu, cores, ram_gb, os},
                     tool_version, error
  board.json         board summary (section 3)
  geometry.json      render geometry (section 3)
  results.json       see below
  datasheet_values.json, datasheet_overrides.yaml
  maps/              field-map data files referenced from results.json
  report.html        self-contained static report
  log.txt
```
`results.json` (`schema: "pcbem.results/1"`):
```
{ "run_id", "assumptions": [ {"field", "value", "unit", "reason", "category": "stackup|datasheet|geometry|solver"} ],
  "thresholds": { name: {"value", "unit", "description"} },
  "results": [ {"id", "quantity", "value", "unit", "tier": 0|1|2, "nets": [...],
                "location": {"x_m", "y_m", "layer", "bbox_m": [x0, y0, x1, y1]},
                "provenance": {"tier", "method", "solver", "solver_version", "mesh", "dofs", "frequency_hz",
                               "boundary_conditions", "convergence", "entities": [...]}} ],
  "findings": [ {"id", "rank", "severity": "high|medium|low|info", "physics": "dc|loops|clearance|impedance|acr|thermal|pdn",
                 "title", "nets", "location": {"x_m", "y_m", "layer", "bbox_m"}, "value", "unit",
                 "threshold": {"name", "value", "unit"}, "result_id",
                 "suggestion": {"text", "action", "before": {"value", "unit", "result_id"},
                                "after": {"value", "unit", "result_id"} | null, "improvement_pct"} } ],
  "field_maps": [ {"id", "layer", "quantity": "J|V_drop|H|E|T", "unit", "file", "min", "max", "height_m", "provenance"} ],
  "tables": {"impedance": [...], "ir_drop": [...], "loop_inductance": [...], "clearance": [...]},
  "refinements": [ {"id", "region": {"bbox_m", "layers"}, "quantity",
                    "tier1": {"value", "unit", "result_id"}, "tier2": {"value", "unit", "result_id", "provenance"},
                    "difference_pct"} ],      # difference_pct = 100 (tier2 - tier1) / tier1
  "verification": {"source", "created", "rows": [...]} }
```
Canonical result quantities: `ir_drop` (V), `J_max` (A/m²), `loop_L` (H), `H_peak` (A/m), `E_peak` (V/m), `Z0` (Ω), `eeff`, `NEXT`, `FEXT`, `Rac_Rdc`, (`T_rise` K, `pdn_Z` Ω for the nice-to-haves).
Every finding's `result_id` and every refinement's ids point into `results`. Findings are ranked 1..n by impact.

**J7 additions** (fields added, nothing renamed; `pcb_em_sim.analysis.orchestrator.analyse(...)` is the Python
entry point the UI calls; option `--workers N` = processes for the 2D cross-section solves, 0 = inline):
- Steps (manifest `steps[].name`, all listed up front with status `pending`, then `running` -> `done|failed|
  skipped|cancelled|not run`): `import`, `datasheets`, `recognize`, `clearance`, `impedance`, `acr` (these three
  only queue 2D FEM jobs to worker processes), `dc`, `loops` (main process, overlapping with the workers),
  `cross-sections` (collects the 2D results and their re-simulations), `re-simulate` (loop changes), `findings`,
  `refine` (with `--refine`, and in the full profile automatically for the top hot-loop finding), `report`.
  Manifest extras: `current_step`, `pid`, `finished`, `board.{n_copper_layers, size_m}`. SIGTERM/SIGINT ->
  `status: cancelled`, exit code 3; `results.json` and `report.html` are written (atomically) only at the end
  and removed from a reused folder at the start, so a cancelled/failed run never shows stale results. Errors:
  `status: failed`, `error` = the message (file, line for parse errors), exit code 1.
- Run folder extras: `recognition.json` (power/ground/switch nets with voltage + reason, stages, hot loops,
  IR-drop paths, high-voltage gaps, trace classes). `geometry.json` is written with `lod: ui, encoding: flat`.
- Map files `maps/<id>.json` (`schema: "pcbem.map/1"`): `{id, quantity, unit, layer, x0, y0, dx, dy, nx, ny,
  height_m, description, signed, min, max, values}`; `values` = ny rows of nx (y outer), `null` = no copper / not
  computed; point (i, j) is at (x0 + i dx, y0 + j dy), board frame. DC maps `dc_J_<layer>` (|J|, max over the
  solved nets) and `dc_V_drop_<layer>` (drop below each net's source pad) for every copper layer; `H_<loop>`
  (|H| peak phasor at 1 MHz, 1 mm above the top copper, scaled to the stage current; layer = top copper; the raw
  PEEC CSV per 1 A is `field_maps[].csv`). |E| maps (quantity `E`, unit V/m):
  - `clearance_E_<layer>` (board frame): per high-voltage gap its peak |E| (2D FEM of its geometry class where
    solved, else the tier-0 V/gap screen) drawn 1 mm either side of the gap segment; extra `gaps` [{nets,
    points_m, gap_m, voltage_v, E_v_per_m, tier, result_id}]. The clearance table rows add `points_m`.
  - `E_xs_<net_a>__<net_b>_<layer>` (**cross-section frame**, `field_maps[].frame: "cross_section"`): one per 2D
    clearance solve, x across the gap from its centre and y up from the copper bottom (m), dx = dy; cell value =
    element-mean |E| (the edge peak is `E_peak_v_per_m`, the flux-recovered value, at `peak_location_m`);
    extras `potential_v` (same grid, V), `conductors` [{name, x_m, y_m, w_m, t_m, r_m, voltage_v}] (rectangles
    with rounded edges), `regions` [{name, rect_m: [x0, y0, x1, y1], er}], `plane_y_m`, `result_id`, `nets`,
    `gap_m`, `voltage_v`, `board_location_m`, `applies_to` (gaps sharing the geometry), `axes`. A viewer must
    not draw these on the board.
- Suggestion actions add `add_capacitor` (`modification` {add, at_m, layer, nets}; `extra_cap` {value, result_id,
  at_m, layer} is kept even when the move stays the after value; result id `loop_L:<loop>:after_extra_cap`) and
  `parallel_path` (`modification.parallel_path` {layer, from_layer, area_m2, added_m2, span_m, vias [{x, y,
  drill_m, layers}], polygon_bounds_m}; result ids `J_max|ir_drop:<net>:after_parallel_path`). Re-simulated
  alternatives that do not help are listed in `suggestion.rejected_alternatives` (and `rejected_alternative`).
- `results[]` extras: optional `scenario: "after"` (re-simulated suggestion), `frequency_hz`, `loop` {name, kind,
  port, shorts}, `per_layer`, `source_pad`/`sink_pad`/`current_a`. Extra quantities: `loop_R` (ohm),
  `V_overshoot` (V, tier 0: L(1 MHz) I / t_rise), `E_gap_screen` (V/m, tier-0 V/gap screen, never a peak field).
  Result ids look like `loop_L:<loop>:dc`, `loop_L:<loop>:1MHz`, `loop_L:<loop>:tier2`, `ir_drop:<net>`,
  `J_max:<net>`, `E_peak:<netA>|<netB>:<layer>`, `Z0:<class>` (tier 1), `Z0:<class>:tier0`, `Rac_Rdc:<class>:<k>f`.
- `findings[]` extras: `ratio_to_threshold`, `impact` (physics weight x ratio; ranking key after severity),
  `threshold_metric` (e.g. the % value the threshold compares), `loop`, `refine_region_mm` (for `--refine`);
  finding ids are `<physics>:<result id>` (stable between runs of the same board, usable as `finding:<id>`).
  Severity: >= 2 x threshold high, >= 1 x medium, >= 0.8 x low; `info` for notes (logic nets with only a
  default edge time and no impedance requirement, electrically short differential pairs, below-threshold
  loop improvements with a re-simulated after value). `sensitivity[]` (optional): `{input: current|gap voltage,
  assumed, unit, low, high, basis, source, value_low, value_high, ratio_low, ratio_high, severity_low,
  severity_high, scaling: linear}` - the finding's value over the plausible range of an assumed input.
  `refinements_not_run[].status` adds `not_resolvable` (gate-drive loops; a tier-2 solve that does not connect
  the loop). Tables add `differential_pairs` ({pair, interface, layer, width_mm, spacing_mm, h_mm, er,
  coupled_length_mm, critical_length_mm, target_ohm, Zdiff_tier0_ohm, Zdiff_tier1_ohm, result ids}); loop rows add
  `L_1MHz_after_h`, `result_id_after`, `after_change`. Result quantity `Zdiff` (ohm, `Zdiff:<a>|<b>:<layer>`).
  Recognition: nets add `ref_net`/`v_rel` (floating gate-drive nets), gaps add `v_pair` (worst-case voltage
  across the gap) and `v_reason`, stages add `drive_nets`; defaults add `fuse_derating`, `gate_drive_v`. `suggestion.also` / `suggestion.modification`
  describe secondary before/after values and the geometry change.
- `tables`: `ir_drop` [{net, source, sink, current_a, ir_drop_v, rail_v, ir_drop_pct, R_path_ohm,
  J_max_a_per_m2, J_max_layer, result_id, J_result_id, ...}], `loop_inductance` [{loop, kind, description, port,
  shorts, nets, L_dc_h, L_1MHz_h, R_dc_ohm, H_peak_a_per_m, V_overshoot_v, location, result_id (1 MHz),
  result_id_dc, ...}] (export-reference `--run` reads `port`/`shorts`/`location.bbox_m`), `impedance` [{class,
  layer, kind, width_m, h_m, er, Z0_tier0, Z0, eeff, critical_nets, ...}], `clearance` [{nets, layer, gap_m,
  voltage_v, v_over_gap, E_bound, flag, E_peak, result_id, screen_result_id}], `ac_resistance` [{class,
  frequency_hz, harmonic, Rac_Rdc, result_id}].
- Top level extras: `refinements_not_run` (regions without a recognised hot loop, with the reason),
  `recognition` (stages, power nets), `defaults` (assumption defaults used), `accuracy_limits` per tier,
  `settings`, `board`.
- Thresholds and assumption defaults: `src/pcb_em_sim/config/thresholds.yaml` (`thresholds:` and `defaults:`);
  `--thresholds FILE` overrides entries by name (unknown names are an error). `--overrides` may also carry
  `net_voltages: {net: volts}` (working voltages for the clearance analysis).

Timing record `docs/timing/first_pass_mppt-2420-hc.json`: `{"board", "profile": "full", "wall_time_s", "steps": [...], "cpu", "cores", "ram_gb", "os", "date", "tool_version", "comparison_to_j1_machine"}`.

## 9. `pcb-em-sim ui [--port N] [--runs DIR] [--no-browser]`

Binds 127.0.0.1 only; prints `Serving on http://127.0.0.1:<port>` once ready. No request ever leaves 127.0.0.1 (all JS/CSS/fonts vendored).
The UI shows the latest benchmark results it can find (newest `benchmarks*.json` in the runs folder's `benchmarks/`, else the packaged copy of the last full run), with their date, and has a button to run the suite.

DOM hooks (`data-testid`) the Playwright tests use:

| testid | element and required attributes / behaviour |
|---|---|
| `tab-upload`, `tab-board`, `tab-results` | navigation tabs (if the layout has tabs; the test clicks them when a hook is not visible). `tab-results` is optional |
| `upload-input` | `<input type=file multiple>` accepting `.kicad_pcb`, `.zip`, `.gbrjob`, `.yaml/.yml`, `.pdf` (drag-and-drop zone feeds the same input) |
| `import-summary` | shown after upload; text includes copper layer count, net count, component count; flagged defaults highlighted |
| `error-message` | visible error text naming the file and what went wrong |
| `stackup-table`, `datasheet-table` | editable stackup; extracted values with file/page links and confidence |
| `profile-select` | `<select>` with options `smoke` and `full` |
| `start-run`, `cancel-run` | buttons |
| `run-status` | text contains the manifest status (`running`, `done`, `failed`, `cancelled`) |
| `step-progress` | per-step rows with elapsed time |
| `board-view` | the board canvas/SVG container; attributes `data-center-x-mm`, `data-center-y-mm` (view centre, board frame), `data-zoom`, `data-visible-layers` (comma-separated layer names) kept current |
| `layer-toggle` | one checkbox per copper layer, attribute `data-layer` = layer name |
| `field-select` | `<select>` of field maps; option `value` = `field_maps[].id` |
| `colorbar` | colour bar; attributes `data-unit`, `data-min`, `data-max` (the `field_maps` entry's SI min/max); its text shows the unit |
| `finding` | one per finding, attributes `data-finding-id`, `data-x-mm`, `data-y-mm`, `data-value` (= results.json value, SI, full precision) |
| `provenance` | panel; after clicking a finding its text contains the provenance `method`, `solver`, and `mesh`/`DOFs` |
| `runs-tab`, `run-row` (`data-run-id`) | list of earlier runs (CLI or UI); clicking a row opens it |
| `tab-verification`, `verification-table`, `run-benchmarks` | verification view; the table shows PASS and SELF-REF labels |
| `download-report`, `download-run-zip` | downloads `report.html` and the run folder as a zip |
| `refine-button` | on a selected finding: runs tier 2 on its region and shows tier-1 and tier-2 side by side |
| `compare-view` | (J11) side-by-side/diff view of two runs |

**J8 additions** (nothing renamed). Extra CLI option `--host` (loopback names only; anything else is an error).
Findings carry `tier2_refinable` (bool: a recognised hot loop has all its port and switch pads inside the finding's
region, so `--refine x0,y0,x1,y1` of that region has something to solve) with `tier2_loop` (the loop it would
refine) or `tier2_note` (why not); `POST /api/runs/<id>/refine` with a finding that is not refinable answers
`{"ok": false, "error": tier2_note}`. The server answers 403 to a `Host` other than 127.0.0.1 / localhost / ::1
and to non-GET requests with a foreign `Origin` (or `Origin: null`, or `Sec-Fetch-Site: cross-site`).
Extra DOM hooks: `step-progress` rows carry `data-step` and `data-status`; `colorbar` carries `data-scale`
(`linear|log`); the board-view `data-zoom` is CSS pixels per mm. HTTP API (JSON unless noted; user errors answer
200 with `{"ok": false, "error"}`): `GET /api/info`, `POST /api/upload` (multipart `files`, optional `?upload_id=` to
add datasheets), `GET /api/uploads/<id>`, `/scene` (binary), `/pdf/<name>`, `POST /api/uploads/<id>/stackup |
overrides | thresholds`, `GET /api/thresholds`, `GET|POST /api/runs`, `GET /api/runs/<id>/status | manifest |
results | board | datasheets | scene | map/<map id> | pdf/<name> | report.html | zip`, `POST /api/runs/<id>/cancel
| refine` (`{"finding_id"}` or `{"region_mm": [x0, y0, x1, y1]}` -> child run `<id>__refine<N>`),
`GET /api/verification`, `POST /api/benchmarks` (`{"profile": "quick|full"}`), `GET /api/benchmarks/status`,
`POST /api/benchmarks/cancel`, `POST /api/verify` (multipart reference files), `POST /api/export-reference`
(`{"benchmark"}` or `{"run_id", "region_mm"}` -> `{"url"}` of a zip). Scene blob (`pcb_em_sim.ui.scene`):
`[u32 header length][header JSON][float32 x, y in mm relative to header.origin_mm]`, triangles grouped per layer and
net (`layers[].nets = [[net index, first vertex, count]]`), then drill triangles, outline and courtyard line
segments. Uploads live in `RUNS/.ui/uploads/<id>/`, child-process logs in `RUNS/.ui/jobs/`; the runs list
ignores dot-folders and `benchmarks/`. A run whose manifest says `running` but whose process is gone is listed as
`stale`; cancelling it marks it `cancelled`.

## 10. Nice-to-have extensions (J10, J11)

- Benchmarks `T1` (2.5D heat spreading against an exact solution, e.g. a uniformly heated disc/strip with fixed-temperature edge) and
  `P1` (rectangular plane-pair cavity: first resonance against `f_mn = c / (2 sqrt(er)) sqrt((m/a)^2 + (n/b)^2)`, and low-frequency |Z| against `1/(2 pi f C)`) — rows with status PASS within 5 % (their own tolerance; the V1-V8 tolerances are unchanged).
- `analyse --analyses thermal,pdn`: results `T_rise` (K) with provenance, field maps with `quantity: "T"` per copper layer,
  `tables.pdn_impedance`: `[ {"net", "frequency_hz": [...], "z_ohm": [...], "decaps": [...], "provenance"} ]` (≥ 50 log-spaced points).
- `pcb-em-sim compare RUN_A RUN_B --out DIR` writes `DIR/compare.json` (`schema: "pcbem.compare/1"`:
  `{"run_a", "run_b", "findings_diff": {"added", "removed", "changed", "unchanged"}, "result_diffs": [{"quantity", "id_a", "id_b", "a", "b", "unit", "delta_pct", "location"}],
  "map_diffs": [{"layer", "quantity", "unit", "file", "min", "max"}]}`), `DIR/compare.html`, and the map difference files.
  The UI opens the same comparison at `/?compare=<run_id_a>,<run_id_b>` and from the runs list, in `data-testid="compare-view"`.

**J10 additions** (fields added, nothing renamed):
- `analyse --analyses` accepts `thermal` and `pdn` (not in the CLI default list; the UI ticks them by default). `thermal`
  implies `dc` (its heat source). Steps `thermal` and `pdn` run after `dc` / `loops`.
- Benchmarks `T1` (quantities `T_fin`, `T_fin_tcr`, `T_disc`, `T_two_top`, `T_two_bottom`, K) and `P1` (`f_10`, `f_01`,
  `f_11`, `f_10_sweep` Hz, `Z_low`, `Z_spread` ohm): status PASS|FAIL against closed forms computed in the case,
  `tolerance_pct` 5, `tolerance_source` "brief (J10 ...)". They are not in `reference_values.json` and are not
  exportable (`export-reference --all` skips them; `--benchmark T1` is an error that says why).
- Results: `T_rise:<layer>` (K, max rise of the sheet, `location` = hot spot, extras `t_ambient_c`, `T_abs_c`),
  `T_rise:<layer>:after_2oz` / `:after_thermal_vias` (`scenario: after`), `ir_drop:<net>:hot` (`scenario:
  operating_temperature`, provenance `r_ratio`), `pdn_Z:<net>` (ohm, max |Z| up to the band limit; extras
  `frequency_hz`, `target_ohm`, `band_max_hz`), `pdn_Z:<net>:after`, `f_res:<net>:<k>` (Hz, FEM cavity eigenmode,
  tier 1) and `f_res:<net>:rect` (tier 0, analytic rectangular approximation).
- Maps `T_<layer>` (quantity `T`, unit K = rise above ambient; extra `t_ambient_c`) for every copper layer.
- `tables.thermal`: `[{layer, T_rise_max_k, T_max_c, location_m, net, P_joule_w, P_fixed_w, copper_fill_mean,
  copper_t_m, result_id}]`; `tables.ir_drop` rows add `ir_drop_hot_v`, `R_ratio_hot`, `result_id_hot`.
- `tables.pdn_impedance` rows add: `plane_layer`, `reference_layers`, `dielectric` [{layer, d_m, er, tan_d}],
  `area_m2`, `C_plane_f`, `voltage_v`, `port` {ref, pad, x, y, via_dist_m, choice}, `phase_deg`, `target_ohm`,
  `target_basis`, `band_max_hz`, `band_basis`, `z_max_ohm`, `f_at_max_hz`, `peaks` [{f_hz, z_ohm, ratio, kind}],
  `cavity_modes_fem_hz`, `cavity_modes_rect` [{m, n, f_hz}], `decaps` [{ref, value, C_f, package, esr_ohm,
  esl_body_h, L_mount_h, esl_total_h, srf_hz, x, y, drill_m, pad_xy, via_dist_m, side, source, basis}],
  `decaps_not_modelled` [{ref, value, reason}], `vrm` {stage, at, x, y, R_ohm, L_h, f_bw_hz, f_sw_hz, basis} | null,
  `z_after_ohm` (same length as `frequency_hz`), `after_change` {action, text, capacitor, z_max_ohm, f_at_max_hz,
  result_id}, `result_id`, `mode_result_ids`.
- Findings: physics `thermal` (threshold `thermal_rise_max`, K; suggestion actions `heavier_copper`,
  `add_thermal_vias` with `modification.thermal_vias`, `alternatives`) and `pdn` (threshold
  `pdn_ripple_pct_of_rail`, `threshold_metric` = |Z| / Z_target x ripple %; actions `add_capacitor`,
  `move_capacitor`, `reduce_mounting_inductance` with `rejected_alternatives`).
- Thresholds `thermal_rise_max` (K), `pdn_ripple_pct_of_rail` (%); defaults `thermal_h_top_w_m2k`,
  `thermal_h_bottom_w_m2k`, `thermal_emissivity`, `thermal_ambient_c`, `thermal_k_fr4_xy`, `thermal_k_fr4_z`,
  `thermal_copper_tcr`, `pdn_min_plane_area_m2`, `pdn_f_min_hz`, `pdn_f_max_hz`, `pdn_band_max_hz`,
  `pdn_transient_fraction`, `pdn_vrm_load_regulation_pct`.
- `--overrides` YAML may add `component_power_w: {REF: W}` (fixed heat over the part's pads), `decaps: {REF: {c_f,
  esr_ohm, esl_h}}` (datasheet values) and `pdn_target_ohm: {net: ohm}`.
- report.html sections `#thermal` and `#pdn` (inline SVG |Z(f)| per rail). UI: Results tab cards "Temperature rise
  per layer" and one `data-testid="pdn-plot"` card per rail (`data-net`), the field select lists the `T` maps.

**J11 additions** (fields added, nothing renamed):
- `pcb-em-sim compare RUN_A RUN_B [--out DIR] [--no-html] [--quiet]` (default `--out`: `compare_<A>__<B>` next to run B;
  it has no `manifest.json`, so run lists ignore it). Exit 1 with a message when a folder has no `results.json` or
  `--out` is one of the run folders. Engine: `pcb_em_sim.analysis.compare.compare_runs(run_a, run_b, out, html=True)`.
- `compare.json` extras: `tool_version`, `created`, `run_a`/`run_b` {run_id, path, board, board_sha256, board_path,
  created, status, profile, analyses, stackup, overrides, thresholds, wall_time_s, tool_version, n_findings,
  n_results}, `same_board`, `input_diffs` [{category: board|settings|stackup|threshold|default, field, a, b, unit,
  layer, source_a, source_b}], `notes`, `summary` {findings: {added, removed, changed, unchanged: counts},
  n_findings_a, n_findings_b, n_result_diffs, n_map_diffs, results_only_a, results_only_b, headline [text]},
  `results_only_a`/`results_only_b` [{id, quantity, value, unit, nets, scenario, location}], `maps_not_compared`
  [{id, run, reason}], `method` {findings, results, maps, physics}.
- `findings_diff.<status>[]`: `{status, physics, quantity, nets, title, a, b, unit, delta_pct, better, ...}`; `a`/`b` =
  {id, rank, severity, title, value, unit, result_id, location, threshold, nets, ratio_to_threshold,
  suggestion_action, suggestion_text} or null (removed: `b` null + `b_result` {result_id, value, unit, location,
  delta_pct} | null; added: `a` null + `a_result`); matched pairs add `distance_m`, `changes` [value|severity|location|
  suggestion], `severity_change`, `match` {by: [id, nets, location, layer], score}; `note` explains removed/added.
  `better` = true when the change lowers a lower-is-better quantity (ir_drop, J_max, loop_L, H_peak, E_peak, T_rise,
  pdn_Z, ...), null for target quantities (Z0, eeff, ...).
- `result_diffs[]` extras: `label`, `delta` (b - a, SI), `better`, `lower_is_better`, `nets`, `scenario`, `location_b`,
  `moved_m`, `tier_a`, `tier_b`, `provenance_a`/`provenance_b` {tier, method, solver, dofs, mesh}, `matched_by`.
  Order: base results before scenario results, then quantity (ir_drop, J_max, loop_L, ...), then |delta_pct|.
- `map_diffs[]` extras: `id` (`diff_<map id>`), `map_id_a`, `map_id_b`, `label`, `range_abs` (99.5th percentile of
  |B - A|, the colour range), `rel_file` (`maps/rel_<map id>.json`, unit `%`), `rel_unit`, `rel_min`, `rel_max`,
  `rel_range_abs`, `rel_floor` (|A| below it -> null), `height_m`, `loop`, `description`, `resampled`, `a_min`, `a_max`,
  `b_min`, `b_max`, `a_peak`, `b_peak`, `peak_delta_pct`, `mean_delta`, `l2_rel` (||B - A|| / ||A|| on the common cells),
  `n_cells`, `n_only_a`, `n_only_b`, `max_increase`/`max_decrease` {value, x_m, y_m} | null, `provenance`. Map files are
  `pcbem.map/1` on run A's grid with `signed: true`, `kind: difference|relative_difference`, `source` {a, b: {run_id,
  map_id, file}}, `range_abs`, `provenance`. Cross-section maps are not differenced (their `E_peak` results are).
- UI: tab `tab-compare`; runs-table checkboxes `compare-pick` (`data-run-id`) and button `compare-runs`; inside
  `compare-view`: rows `compare-finding` (`data-status`), `compare-result` (`data-quantity`, `data-a`, `data-b`),
  colour bars `compare-colorbar` (`data-unit`, `data-min`, `data-max`), the per-layer table `compare-map-table` with one
  `compare-map-row` cell per map difference (`data-layer`, `data-quantity`; click selects it), and one `compare-hover-readout` box per panel (A, B, B − A with
  the relative %, and the x / y mm of the hovered point, shown in all three panels at once), the scale selects
  `compare-scale` (A / B: `lin` | `log`) and `compare-dscale` (B − A: `lin` | `symlog`, linear within ±1 % of the
  colour range; colour bars carry `data-scale`), and the card `compare-provenance` (A | B columns
  `.cmp-prov-col[data-side][data-result-id]` with the full results.json provenance of the clicked row). HTTP: `GET /api/compare?a=&b=[&refresh=1]` ->
  `{ok, compare, map_base, html_url}` (runs `pcb-em-sim compare --no-html` into `RUNS/.ui/compare/<a>__vs__<b>/`,
  reused while newer than both results.json files), `GET /api/compare/<a>/<b>/map/<diff_*|rel_*>`,
  `GET /api/compare/<a>/<b>/compare.html[?download=1]`.
