# Brief: PCB electromagnetic field simulator with design suggestions

Project: pcb-em-sim · Route: plan · Ambition: best · Budget: $300 · Time: 20 h · Tier: 2 · Interview: yes

(Haixiao's wording, numbered for coverage. Sections kept in order.)

## Goal
1. A tool that takes an arbitrary PCB (CAD files or a drawing) plus the datasheets of its parts, quickly simulates the electromagnetic fields on and around the board, and explains what those fields mean for the design: where the problems are and what to change. I use it as a fast first-pass check before running a full COMSOL or Ansys Maxwell model, so its numbers must be trustworthy. Every result has to be checkable against a real COMSOL / Ansys Maxwell simulation of the same geometry. Before anything is built, the team researches the possible approaches in depth and writes a report comparing them. I choose the approach from that report.

## Must have
2. (Must have 1) Deep research before any building, as its own first job. Run a long, thorough research session (use a deep-research skill or `/deep-research` if your session has one; otherwise do the same yourself with WebSearch and WebFetch, and with parallel sub-agents if the Agent tool is available). Read primary sources: solver documentation, papers, benchmark studies, GitHub repositories and their issue trackers, and published validation against COMSOL / Ansys. Cover at least these approaches, and add any others you find:
   - open-source 3D FEM solvers (for example Elmer, FEniCSx/DOLFINx, Palace, GetDP/ONELAB, MFEM, NGSolve) with gmsh or similar meshing;
   - 2D / 2.5D methods: cross-section field solvers for per-unit-length RLGC, 2D magnetics (for example FEMM), boundary-element and method-of-moments solvers;
   - FDTD (for example openEMS with gerber2ems-style PCB import, MEEP);
   - PEEC and partial-inductance / capacitance extraction (for example FastHenry, FastCap / FasterCap);
   - closed-form and empirical models (IPC-2141, Wheeler, Hammerstad-Jensen and similar) for instant estimates;
   - a script combined with an LLM: the LLM reads the datasheets and drawings, sets up and runs a solver, and interprets the results. Also test whether an LLM alone can estimate any field quantity well enough (I expect not, but show it with numbers);
   - surrogate / ML models trained on solver results, for speed;
   - hybrid tiered pipelines (fast screening of the whole board, then detailed FEM on the flagged regions).
   For the 2 to 3 most promising candidates, run a quick hands-on trial: install the solver, simulate one benchmark from item 2 (for example a microstrip's impedance or a power loop's inductance), and record accuracy against the reference, run time, install effort and what broke.
3. (Must have 2) A comprehensive report written before building: `docs/research/approaches_report.md` (plus `docs/research/sources.md` with every source linked). For each approach it gives: how it works, which physics it covers (electrostatics, DC current flow / IR drop, magnetostatics and magneto-quasistatics with eddy currents, full-wave / radiation), expected accuracy against COMSOL / Maxwell with evidence, speed on a realistic board, PCB input support, maturity and maintenance, licence (and what a GPL dependency would mean for the tool), platform support (macOS, Linux, Windows/WSL), effort and risk to build, and its advantages and disadvantages. It ends with a comparison matrix, a ranked recommendation with reasons, the verification plan (item 6) for the recommended approach, and the hands-on trial results. When the report is committed, the job asks me which approach to build (one-way, blocking question listing the ranked options). No other job starts until I have answered.
4. (Must have 3) Input import: read PCB CAD (at least Gerber RS-274X + Excellon drill, and KiCad `.kicad_pcb`; then ODB++ and IPC-2581) into one internal board model: layers, stackup (thicknesses, copper weights, dielectric constants and loss tangents), traces, planes, pours, vias, pads, nets and component placements. Missing stackup data is taken from fab notes or datasheets, or from stated defaults that are clearly flagged in the output.
5. (Must have 4) Datasheet use: extract the parameters that drive the fields from the component datasheets (PDF): switching frequency, rise/fall times, currents, voltages, pin functions, recommended layout rules. Every extracted value records its source (file, page) and a confidence; uncertain values are listed for the user to confirm or override in a config file.
6. (Must have 5) Field simulation with the approach I approve, covering at minimum: DC current density and IR drop in traces and planes; loop inductance and magnetic near-field of high-di/dt loops (for example a switching regulator's hot loop); electric field strength between conductors (clearance / high-voltage hot spots); trace impedance and crosstalk between neighbouring nets. A first-pass analysis of a typical 4-layer, 100 x 100 mm board runs in about 10 minutes or less on a laptop CPU, with an option to refine a chosen region at higher accuracy.
7. (Must have 6) Verification against COMSOL / Ansys Maxwell, built into the tool:
   - a benchmark suite with analytic or published references: microstrip and stripline Z0 and effective permittivity; coupled-line crosstalk; DC IR drop in a plane with vias; hot-loop inductance; AC resistance with skin and proximity effect; peak E-field at a clearance gap; magnetic field above a current loop at a given height;
   - for every benchmark and for any user board region, export the same geometry, materials, excitation and probe points as a ready-to-run COMSOL model script (COMSOL Java API or the MPh Python package) and an Ansys Maxwell script (PyAEDT), so I can run the reference simulation myself;
   - a comparison command that reads the reference results (CSV or exported field data) and reports the error per quantity (scalar error, field-map relative L2 error, peak location and value) as a pass/fail table against the tolerances in "Done when".
8. (Must have 7) Suggestions: a report (HTML, with field maps per layer and a ranked list of findings) that names each problem (location, nets, severity, the simulated number behind it) and gives concrete layout changes: shrink this loop, add stitching vias here, move this trace, widen this clearance, add a decoupling capacitor at this pin. Where cheap, re-simulate the suggested change and show before/after numbers.
9. (Must have 8) A command-line interface (`analyse BOARD --datasheets DIR`, `verify`, `export-reference`) and a README with exact install and usage commands and a worked example on an open-source board.

## Nice to have (most valuable first; built once the must-haves work, as budget and time allow)
10. Full-wave analysis for radiated-emission hot spots and resonances of planes and cavities.
11. Import of a PCB drawing (PDF or image) when no CAD file is available, with the reduced accuracy clearly stated.
12. Joule heating / thermal map from the current-density results.
13. A local web UI to load a board, browse the layers and field maps, and click a finding to see where it is.
14. Running the COMSOL reference models automatically on a workstation through mimiteam (`mt.py submit --kind comsol`) when one is configured.
15. Frequency sweeps and PDN impedance versus frequency.

## Out of scope (do not build, even with budget left)
16. Editing or auto-routing the PCB, or writing changes back into the CAD files.
17. Replacing COMSOL / Ansys for final sign-off or EMC certification.
18. Chassis, cable or system-level EMC models beyond the board itself.
19. Numbers produced by an LLM without a solver or closed-form calculation behind them.

## Quality bar (what "good" looks and feels like; the reviewer judges against this)
20. Every number in the output comes from a solver or a closed-form model and can be traced to its inputs, its method and its settings (mesh size, frequency, boundary conditions). The LLM may read, set up, explain and suggest, but never invent a result.
21. Assumptions, defaults and uncertain datasheet values are visible in the report, not hidden.
22. The research report is detailed enough for me to decide without further reading: concrete numbers, sources and trial results, not generic pros and cons.
23. Suggestions are specific (where, what, how much it helps), ranked by impact, and free of generic advice that ignores the actual board.
24. Results agree with the COMSOL / Maxwell references within the tolerances below, and the tool says plainly where its accuracy is limited.
25. Field maps are readable: per-layer plots with the board outline, colour scale and units.

## Done when (checks that prove it works; the planner turns them into the locked tests)
26. `docs/research/approaches_report.md` exists and covers every approach in Must have 1 with the fields listed in Must have 2, a comparison matrix, a ranked recommendation and hands-on trial results for at least 2 candidates. `docs/research/sources.md` lists at least 40 sources with links.
27. The benchmark suite runs with one command and passes against its analytic / published references within these default tolerances: Z0 and effective permittivity within 3 %; DC resistance and IR drop within 3 %; loop inductance within 5 %; AC resistance within 10 %; peak E-field and peak H-field within 10 %; field-map relative L2 error within 10 %. The research report may propose different tolerances with reasons; changing them is a question to me.
28. `export-reference` writes a COMSOL script and a PyAEDT script for each benchmark that describe the same geometry, materials, excitation and probes as the tool's own model (checked by the test by parsing the scripts).
29. `verify` reads reference result files in the documented format and prints the pass/fail error table; the test feeds it synthetic reference data that should pass and data that should fail.
30. `analyse` on at least two open-source KiCad boards (one with a switching regulator) finishes in 10 minutes or less on a laptop CPU and writes the HTML report with field maps, findings and suggestions.
31. Datasheet extraction on the example boards' datasheets returns the key parameters with page references.

## Constraints
32. Stack, files, libraries or versions to use or avoid: Python 3.9+ for the tool. Open-source solvers and libraries only, unless I approve otherwise. Check each dependency's licence and list it in the README. Runs on macOS and Linux; Windows through WSL is enough. Pin versions in the dependency file.
33. Data, design space or sampling that must not change: benchmark reference values and any reference results I supply are pinned once committed.
34. Workstation runs allowed (gpu / comsol / cpu hours), or none: none unless a workstation is configured in mimiteam; then up to 6 comsol hours and 6 cpu hours for reference runs and heavy solves.

## Decisions
35. Decide yourselves (log as assumptions): file layout, libraries within the approved approach, mesh and solver settings, benchmark geometries, default stackup values, report layout, the order of the input formats after Gerber and KiCad.
36. Ask me about (always a question, never a default): which approach to build after the research report; whether I have COMSOL and / or Ansys Maxwell licences and a workstation for the reference runs; any change to the verification tolerances; any dependency with a licence that restricts commercial use or distribution.

## Context
37. I will attach example boards (CAD files), their datasheets, and any COMSOL / Maxwell results I already have, under `.mimiteam/uploads/`. Until then, use open-source KiCad example boards with public datasheets, and record where each one came from.
38. The tool is a fast first-pass check that must hold up when compared with COMSOL and Ansys Maxwell, so accuracy and traceability matter more than features.

## Planning-interview answers (2026-12-06)
- Q1 licences/workstation: D — no COMSOL/Maxwell licences or workstation yet; export scripts only, validate against analytic/published references.
- Q2 tool licence: A — internal use, GPL acceptable; rank purely on accuracy and speed.
- Q3 LLM at runtime: A — offline core plus optional Anthropic API layer.
- Q4 plan shape: B — plan the research job only now; full re-plan after the approach choice.
- Q5 target machine: A — measure the 10-minute budget on this WSL2 machine; macOS documented, Haixiao spot-checks.
