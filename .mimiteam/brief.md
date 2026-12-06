# Build pcb-em-sim: tiered field simulator (option 1) with a local web UI

Project: pcb-em-sim. Route: plan. Ambition: best. Budget: $320 (brief) / $500 (job record; Haixiao chose $500 / 24 h, question #172). Time: 24 h. Tier: 2. Interview: yes.

## Goal
1. Build the PCB electromagnetic field simulator that the research job (J1) recommended as option 1, and give it a local web UI. This brief is my answer to the J1 approach question: build option 1. The tool takes a PCB (KiCad or Gerber + Excellon) and the datasheets of its parts. It runs a first-pass field analysis: closed-form screening, then the Python-native tier 1 (2D cross-section FEM, 2.5D multilayer sheet DC FEM and PEEC), then local 3D FEM (FEniCSx/DOLFINx) on flagged regions. It reports where the problems are and what to change. I use it as a fast first-pass check before COMSOL or Ansys Maxwell, so every number must be traceable and verifiable against those tools. I work with it mainly through a web UI: upload a board, load earlier runs, see the board and its field maps, and inspect the results and findings. The CLI and the UI drive the same engine.

## Must have
2. Start from the research, not from scratch. Read `docs/research/approaches_report.md` first: Executive summary, Decision brief, Approach 2, Approach 7, Approach 10, Input import options, Datasheet extraction options, Hands-on trial results (incl. "Reuse by the build jobs after the re-plan"), Tolerances, Ranked recommendation (option 1), Verification plan and Example boards. Then read `docs/research/trials/README.md` and `docs/research/trials/benchmarks.py`. Build exactly the architecture of option 1, including its table of which solver handles which physics in tier 0, tier 1 and tier 2. Reuse the trial code the report lists by moving and cleaning it into the package. Do not import from `docs/research/`; that folder stays as the research record.

   **This is a new project on a fresh machine, so the research arrives only as the attached `pcb-em-sim.zip`** (in `.mimiteam/uploads/<time>/`). The planner first copies these into the repository root:
   - `docs/`, `tests/` and `.gitignore` from the zip;
   - the zip's `.mimiteam/brief.md` and `.mimiteam/plan.json`, saved as `docs/research/j1_brief.md` and `docs/research/j1_plan.json`, so they don't overwrite this project's own brief and plan.

   The planner skips the zip's `.git` folder and any `__pycache__` folders. It commits with a message naming the source commit (40ecd86, "J1 round 4"), and only then plans.
3. Input import into one internal board model (SI units): layers, stackup (thicknesses, copper weights, εr, loss tangent), traces, arcs, planes and pours with fill, vias, pads, nets, and footprints with reference designators and positions.
   - KiCad `.kicad_pcb` (KiCad 5 to 9) with our own s-expression parser, including the `(setup (stackup …))` block.
   - Gerber RS-274X/X2 + Excellon via gerbonara. Take the stackup from the `.gbrjob` file, a user `stackup.yaml`, or the report's defaults (FR-4 εr 4.4, tan δ 0.02, 1.6 mm, 35 µm outer and inner copper).
   - Then ODB++ and IPC-2581 (contingency cut 1 in the report applies).
   - Every default and every value not read from the input is flagged and listed in the report and in the UI.
4. Datasheet extraction, following the report's pipeline: pdfplumber text and tables; unit-aware patterns for switching frequency, rise/fall times, currents, voltages, pin functions and layout-guideline sections.
   - Every value records file, page, bounding box, matched text and a confidence.
   - Values below the confidence threshold go to `datasheet_overrides.yaml` for me to confirm or override.
   - An optional Anthropic API layer (only when `ANTHROPIC_API_KEY` is set) may propose missed values with citations. A value is accepted only if its cited text matches pdfplumber's text on that page.
   - Do not use PyMuPDF (AGPL) or marker (restricted weights) in the core.
5. Field simulation, option 1 as specified in the report:
   - **DC current density and IR drop:** 2.5D sheet FEM with all copper layers coupled through via barrel resistances.
   - **Loop inductance and near H-field of high-di/dt loops:** an in-house FastHenry-style filament PEEC, with ports sized to the pad footprint and a 30 to 40 mm window around each loop, plus Biot-Savart H maps. PyPEEC is an optional cross-check. FastHenry is only an optional, user-installed external validator, never bundled (my decision on question #14).
   - **Clearance E-field:** tier-0 V/gap screen, then 2D cross-section FEM per flagged gap with rounded edges (r = t/2).
   - **Trace impedance and crosstalk:** Hammerstad-Jensen and Kirschning-Jansen screen, then 2D cross-section FEM with multi-conductor C/L matrices giving Z0, εeff and NEXT/FEXT.
   - **AC resistance:** 2D eddy-current FEM per trace class.
   - **Tier 2 region refinement with DOLFINx:** triggered by a finding or by geometry tier 1 cannot represent, or chosen by me. Cut the box with a margin of 3x the stack height, mesh it in gmsh and solve. Report both tiers' numbers side by side.
   - Every result carries its provenance: tier, method, solver and version, mesh size or DOFs, frequency, boundary conditions, convergence indicator, and the board entities it came from.
   - A first pass on a 4-layer 100 x 100 mm board finishes in 10 minutes or less on this machine (the report estimates 2 to 6 min). `--refine` runs tier 2 on a chosen region.
6. Verification built into the tool, exactly as in the report's Verification plan:
   - **Benchmark suite V1 to V8**, run with one command, with the geometries, references and tolerances in that table. Cases whose reference is our own converged solver (V1 at t = 35 µm, V3, V4b, V5b, V6b, V6c, V7b) are labelled `self-ref`, not `pass`, until COMSOL/Maxwell results exist for them. Apply the report's three clarifications: peak E on rounded edges, the 3x reference-quality rule, and map L2 on a 41 x 41 grid excluding points within 0.2 mm of conductors.
   - **`export-reference`** writes, from one JSON model per benchmark or user region, an MPh Python script, a COMSOL `.java` file for `comsolbatch` (contingency cut 3 applies) and a PyAEDT script. All of them write reference CSVs in the report's documented format.
   - **`verify --refs DIR`** prints the report's pass/fail table and a summary line, and exits non-zero on any failure. It also accepts the COMSOL plain-text export format.
7. Findings and suggestions:
   - A ranked list of findings. Each names the location, nets, severity, the simulated number with its provenance, and the threshold that triggered it.
   - Concrete layout changes (shrink this loop, add stitching vias here, move this trace, widen this clearance, add a decoupling capacitor at this pin). Where cheap, re-simulate the change and show before/after numbers.
   - All thresholds live in one config file and are shown in the report.
   - A self-contained static HTML report holds per-layer field maps (board outline, colour scale, units), the findings, the suggestions, an assumptions/defaults/uncertain-datasheet-values section and the verification status.
8. Local web UI (a must have, not subject to contingency cuts; plan it from the start so the run-folder and results format serve both CLI and UI):
   - **Launch.** `pcb-em-sim ui [--port N] [--runs DIR]` serves on 127.0.0.1 only and opens the browser. It works fully offline: all JavaScript and CSS are vendored, with no CDN. It runs in Chrome and Safari on macOS.
   - **Upload.** Drag and drop a `.kicad_pcb`, a zip of Gerber + Excellon (with an optional `.gbrjob`), an optional `stackup.yaml` and the datasheet PDFs. Validate file types and sizes and extract zips safely (no path traversal). Show an import summary: layers, stackup with flagged defaults highlighted, net and component counts, warnings.
   - **Configure and run.** Edit stackup values. Review the extracted datasheet values in a table with file/page links and confidence, and confirm or override them (this writes `datasheet_overrides.yaml`). Choose the analyses and edit the thresholds. Start `analyse` in a background process, show live per-step progress with elapsed time and the log, and allow cancelling.
   - **Load.** List earlier runs (board, date, settings, status, run time) and open any of them, including run folders the CLI wrote.
   - **Board view.** Pan and zoom (wheel and drag); per-layer visibility and opacity; net search and highlight; component references; cursor coordinates in mm; board outline.
   - **Field maps.** Overlay per layer and quantity (|J|, IR drop, |H| at a given height, |E|) with a colour bar showing units and range, linear or log scale, and a hover readout of value, units and coordinates. 2D cross-section results show the cross-section geometry with its field.
   - **Results.** Findings ranked and filterable by severity, physics and net. Clicking a finding zooms to its location, highlights its nets, and shows the number with its provenance, the suggestion and the before/after numbers. Tables: impedance per net class, IR drop per load, loop inductance per hot loop, peak E per clearance.
   - **Refine.** Draw a rectangle on the board, or press "refine" on a finding. This runs tier 2 on that region and shows both tiers side by side.
   - **Verification.** Run the benchmark suite and show the pass/fail table with its `self-ref` labels. Upload COMSOL/Maxwell reference CSVs and get the `verify` table. Download the `export-reference` scripts for a benchmark or for a selected region.
   - **Downloads.** The static HTML report and the run folder as a zip.
   - **The UI never computes physics.** It calls the same engine as the CLI, and every number it shows is the number in the run's results file.
9. CLI and README:
   - Commands: `pcb-em-sim analyse BOARD --datasheets DIR [--refine REGION] [--out DIR]`, `benchmarks`, `verify`, `export-reference` and `ui`.
   - The README gives exact copy-paste install commands for Linux/WSL2 and for macOS (Apple Silicon), how to run each command and the UI, and a worked example on LibreSolar MPPT 2420 HC with UI screenshots.
   - It lists every dependency with its version and licence (GPL implications stated) and the tool's accuracy limits per tier.

## Nice to have (most valuable first; built once the must-haves work, as budget and time allow)
10. Joule heating / thermal map from the DC solution (2.5D heat spreading with the same scikit-fem code), shown in the report and the UI.
11. Frequency sweeps and PDN impedance |Z(f)| (plane-pair cavity plus decoupling capacitors), plotted in the UI.
12. ODB++ and IPC-2581 import, if contingency cut 1 was taken.
13. Compare two runs in the UI (before/after a design change): findings diff and field-map difference.
14. Import of a PCB drawing (PDF or image) when no CAD file exists, with the reduced accuracy stated.
15. Full-wave tier 3 on a region (openEMS via gerber2ems), and plane/cavity resonances (analytic modes first).
16. A 3D view of a refined tier-2 region (mesh and field) in the UI.
17. Automatic COMSOL reference runs via `mt.py submit --kind comsol`, only if a workstation gets configured (none today).

## Out of scope (do not build, even with budget left)
18. Editing or auto-routing the PCB, or writing changes back into the CAD files.
19. Replacing COMSOL / Ansys for final sign-off or EMC certification.
20. Chassis, cable or system-level EMC models beyond the board.
21. Numbers produced by an LLM without a solver or closed-form calculation behind them.
22. Serving the UI to other machines, user accounts or authentication (local, single user, 127.0.0.1 only).
23. Bundling or redistributing FastHenry; native Windows support (WSL is enough).

## Quality bar (what "good" looks and feels like; the reviewer judges against this)
24. Every number in the CLI output, the HTML report and the UI comes from a solver or a closed-form model. One click (UI) or one lookup (results file) shows its tier, method, solver version, mesh, frequency, boundary conditions and input entities.
25. Assumptions, defaults and uncertain datasheet values are visible in the report and the UI, never hidden. The tool states plainly where its accuracy is limited (for example PCB loop L at 1 MHz is about 3 to 5 % until V5b is run against COMSOL/Maxwell).
26. Results agree with the references within the tolerances below; `self-ref` cases are never presented as validated.
27. Suggestions are specific (where, what, how much it helps), ranked by impact, and tied to this board; no generic advice.
28. Field maps are readable: per-layer, board outline, perceptually uniform colour map, colour bar with units.
29. The UI feels like an engineering tool, not a demo. A 4-layer 100 x 100 mm board opens in a few seconds. Pan and zoom are smooth. Clicking a finding takes me straight to it. Errors (unsupported file, parse failure) say what went wrong and where. Nothing breaks when a run is cancelled or a file is bad.
30. Builders and the reviewer look at the UI screenshots and judge them as a demanding user would.

## Done when (checks that prove it works; the planner turns them into the locked tests)
31. Note for the planner: the gate runs `python3 tests/functional/test_<KEY>.py` with the system `python3` and a 600 s timeout. Tests therefore call the tool through the project environment's interpreter (see Constraints) and use smoke settings. Number the new jobs from J2; the existing `tests/functional/test_J1.py` stays as it is.
32. `pcb-em-sim benchmarks` runs V1 to V8 with one command. Every non-`self-ref` case passes its tolerance: Z0 and εeff 3 %; DC resistance and IR drop 3 %; loop inductance 5 %; AC resistance 10 %; peak E and peak H 10 %; field-map relative L2 10 %. `self-ref` cases are labelled as such.
33. `export-reference` writes an MPh script, a `.java` file (unless cut 3 was taken) and a PyAEDT script per benchmark. The test parses them and finds the same geometry, materials, excitations and probe coordinates as the tool's model.
34. `verify` fed synthetic reference data prints PASS rows and exits 0 for data that should pass, and prints FAIL rows and exits non-zero for data that should fail, in both the CSV and the COMSOL plain-text formats.
35. Import of LibreSolar MPPT 2420 HC (KiCad 5 format) and a second open board yields the layer count, board size and net count stated in the files, with flagged defaults listed. Where the board's repository ships Gerbers (or `kicad-cli` is available), Gerber import gives a copper area per layer within 1 % of the KiCad import.
36. Datasheet extraction on the example boards' regulator datasheets returns the key parameters with file and page. These are checked against expected values that the planner records by hand with page numbers.
37. `analyse` on both boards (one with a switching regulator) writes the run folder and the HTML report with per-layer field maps, ranked findings with provenance, and suggestions with before/after numbers for at least one finding. The test uses smoke settings. The full-setting run on the primary board takes 600 s or less on this machine. The builder measures it once and commits a timing record (CPU, wall time, settings), which the test checks.
38. `analyse --refine` on the primary board's hot loop finishes and reports the tier-1 and tier-2 values side by side with their difference.
39. A headless Playwright test of the UI:
    - starts `pcb-em-sim ui` on a free port;
    - uploads the primary board and its datasheets and runs `analyse` with smoke settings;
    - checks layer toggles, a field map with a colour bar and units, the findings list, that clicking a finding centres the view on its coordinates, and that the provenance panel shows method, solver and mesh;
    - loads an existing run, shows the verification table and downloads the report;
    - sees no browser console errors and saves screenshots to `docs/screenshots/`.
40. The README install commands were run on a fresh environment on this machine (log committed), and the environment file pins every dependency.

## Constraints
41. **Stack, files, libraries or versions to use or avoid:**
    - Python 3.10+ (3.12 is what J1 tested). Open-source dependencies only.
    - GPL is acceptable (internal use), but record every licence. Avoid AGPL and non-commercial or restricted-weight dependencies in the core (PyMuPDF, marker, the Triangle mesher via KiPI). FastHenry is external and optional only.
    - Pin every version in a conda-forge environment file. DOLFINx is not on pip; if the tier-0/1 core plus the UI can also install with pip, keep that path.
    - This is a fresh machine with no solver environment yet. The first build job creates it in user space with micromamba, following `docs/research/trials/README.md` (`~/opt/bin/micromamba`, env `~/opt/envs/pcbem`), from the pinned environment file. Don't assume root access. Check the OS and architecture first, and use the matching micromamba download.
    - Locked tests find the tool's interpreter from `PCBEM_PYTHON`, defaulting to `~/opt/envs/pcbem/bin/python`. The planner's tests must fail with a clear message, not crash, while that environment doesn't exist yet.
    - The core runs offline; the Anthropic API layer is optional and never produces numbers.
42. **Data, design space or sampling that must not change:** `docs/research/**` (the research record), the benchmark reference values once committed, any reference results I supply, and `.mimiteam/uploads/**`.
43. **Workstation runs allowed:** none (no workstation is configured): 0 gpu, 0 comsol, 0 cpu hours.
44. **Platforms:** the 10-minute budget is measured on the machine mimiteam runs on now, which is not the one J1 used. Record its CPU, cores, RAM and OS in the timing record. J1's timings come from an AMD Ryzen 7 9800X3D (8 cores, 15 GiB, Linux/WSL2). If this machine is clearly slower, say how much and whether the 10-minute budget still holds. The tool supports Linux and macOS, with Windows through WSL. Whichever of Linux and macOS this machine isn't is documented in the README and spot-checked by me.

## Decisions
45. **Decide yourselves (log as assumptions):**
    - package layout and the job split (the report's J2 to J6 plus a UI job is a starting point);
    - the run-folder and results format;
    - the UI stack. My preference: a Python backend (for example FastAPI or Starlette) and a frontend with no Node build step, with vendored libraries and canvas, SVG or WebGL for the board and maps;
    - mesh and solver settings, finding thresholds and colour maps;
    - the second example board;
    - whether to take contingency cuts 1 to 3 from the report if a job overruns.
46. **Ask me about (always a question, never a default):**
    - any change to the verification tolerances;
    - dropping or narrowing any Must have, including the report's contingency cut 4 (datasheet extraction) and any part of the UI;
    - any dependency whose licence restricts commercial use or distribution;
    - spending beyond the contract;
    - changing pinned files.

## Context
47. **Repository state.** This is a new mimiteam project on a new machine. The research job ran in an earlier project on another machine. Its complete repository (branch `mt/pcb-em-sim`, last commit 40ecd86 "J1 round 4") is the attached `pcb-em-sim.zip`; Must have 1 says how to bring it in. J1's job and its test `tests/functional/test_J1.py` come along only as a record, and `test_J1.py` is not part of this project's gate.
48. **Earlier decisions that still hold** (planning interview, 2026-12-06, and J1 questions):
    - no COMSOL/Maxwell licence and no workstation: export scripts only, validate against analytic and published references (Q1 = D);
    - internal use, GPL acceptable (Q2 = A);
    - offline core plus an optional Anthropic API layer (Q3 = A);
    - the 10-minute budget is measured on the machine the tool is built on (Q5, now this new machine);
    - FastHenry is an optional, user-installed validator, never bundled (#14 = A);
    - the approach is option 1 (this brief answers #15).
49. **Tolerances.** J1 endorsed the default tolerances unchanged, with the three clarifications in the report's Tolerances section.
50. **Example boards** (report section "Example boards for the later analyse tests"): LibreSolar MPPT 2420 HC is the primary (4-layer, 100 x 100 mm, 20 A synchronous buck with LM5107, plus an LMR16006 aux buck). For the second board pick from Olimex ESP32-POE, LibreSolar MPPT 1210 HUS and the MCH2022 badge. Commit each board with its source URL, commit hash and licence, and download the datasheets from the manufacturers' pages, recording the URLs. If I upload my own boards, datasheets or reference results under `.mimiteam/uploads/`, use them as well.
51. **Build cost.** The report estimates ~$235 / 15.5 h for option 1 (J2 to J6) with almost no slack. The budget here adds room for the UI and review rounds. Keep the report's contingency order if money runs short; the UI is not on that list.
52. **Attached.** `pcb-em-sim.zip`: the full repository with the research report, sources, trial scripts, logs and `results.json`.
