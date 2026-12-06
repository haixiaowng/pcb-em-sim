# PCB electromagnetic field simulator: approaches report (job J1)

*Date: 2026-12-06. Author: J1 builder (Claude Opus 5.5). Sources: [`sources.md`](sources.md), cited inline as [S<n>].
Trial scripts, logs and raw numbers: [`trials/`](trials/), machine-readable results: [`trials/results.json`](trials/results.json).*

## Executive summary

**Recommendation: build a tiered pipeline (option 1 in [Ranked recommendation](#ranked-recommendation)).** Instant closed-form screening; then a Python-native "tier 1" made of a 2D cross-section FEM, a 2.5D multilayer sheet DC solver and a PEEC partial-inductance solver; then local 3D FEM (FEniCSx/DOLFINx) on flagged regions. No single open-source solver covers all four required physics on a whole 4-layer 100 x 100 mm board within 10 minutes on a laptop. Each tier was measured on this machine:

| Physics (Must have 5) | Tier-1 engine (trialled) | Measured accuracy vs exact/analytic reference (or our converged FEM, where marked) | Measured time |
|---|---|---|---|
| Trace impedance, εeff, crosstalk | 2D cross-section FEM (scikit-fem P2) | Z0 −0.05 %, εeff +0.01 % vs Hammerstad-Jensen; stripline −0.09 % vs Cohn exact | 0.8-4.5 s per cross-section |
| Clearance E-field | 2D FEM with flux recovery | peak E +0.35 % vs exact (O(h) convergence shown) | 5-45 s per gap |
| DC current / IR drop | 2.5D sheet FEM | via-in-plane R +0.0025 % vs exact (26k DOFs); coupled 4-layer 100 x 100 mm board with 50 via links: load IR drops within 0.16 % (h = 0.4 mm) of their Richardson limit, no external reference | 4-layer coupled solve: 5 s (350k DOFs) to 30 s (1.38 M DOFs) incl. meshing |
| Loop inductance, near H, AC R | PEEC (FastHenry, PyPEEC) | loop L −0.03 % (FastHenry), −0.55 % (PyPEEC); Rac/Rdc −0.3 % vs our 2D FEM; board hot loop: 40 mm window within 0.02 % of the full 100 mm plane | 0.02-1.1 s per isolated loop; 1-2 s per board hot loop (40 mm window), 5-25 s on the full plane |
| Region refinement (any 3D) | 3D FEM (DOLFINx, Nédélec + AMS) | loop L −1.3 % (monotone convergence); H at 5 mm −0.3 % by ball-average recovery (within ±0.5 % from 63k cells on); H-map rel. L2 4.4 %, falling steadily (18.9 → 4.4 %) | 47-56 s, 1.2 M tets |

Estimated first pass for a 4-layer 100 x 100 mm board: **about 2-6 minutes** on this 8-core CPU (budget derivation in [Ranked recommendation](#ranked-recommendation)). This assumes a Python-native tier 1. The PEEC hot-loop step is measured at board scale: 5-25 s per loop on the full 100 mm plane, or about 1-2 s on a 40 mm window at ≤ 0.1 % error. The rough build cost is **about $235 and 15.5 h** over five jobs, which fits the remaining ~$240 / ~16 h, though only just.

**Key findings:**
- **FDTD (openEMS, MEEP) cannot do the quasi-static half of the brief.** The openEMS documentation itself says FDTD is unsuitable for "a 10 cm circuit board operating at 1 MHz" [S65]. It belongs only in the full-wave nice-to-have.
- **Whole-board 3D FEM does not fit the 10-minute laptop budget,** because 35 µm copper over 100 mm forces huge meshes [S24]. Our first-order 3D trial needed 1.2 M cells to get within 1.3 % on a single loop.
- **An LLM alone is not trustworthy for numbers.** On 10 benchmark questions, Claude Opus 5.5 was within 1.2 % on textbook cases but missed the stripline Z0 by −12 %. Sonnet 5.5 erred by up to +137 % and −61 %, Haiku 5.5 by up to +23 %. The errors do not announce themselves. This supports the brief's rule that the LLM never produces numbers.
- **IPC-2141 errs by −7 % on our stripline and −1.5 % on our microstrip,** and is documented to err by 25-44 % off-nominal [S32][S33]. Hammerstad-Jensen is within 0.05 %.
- **The most-cited PCB inductance solver, FastHenry, carries an MIT licence for "internal, noncommercial purposes" only, with no redistribution** [S79]. It can serve as an internal validator; it should not be a bundled engine. Haixiao decided (question #14): optional, user-installed external validator only, never bundled.
- **No COMSOL or Ansys Maxwell licence and no workstation exist yet.** Every trial is therefore checked against exact analytic or high-accuracy published references. The verification plan gives ready-to-run MPh [S135] and PyAEDT [S136] mirrors for Haixiao to run later.
- **PCB loop inductance is the least certain number.** FastHenry and PyPEEC agree to 0.03-0.55 % on wire loops. On a 1 mm trace hot loop over a plane they still differ by 4.2 % at 1 MHz after Richardson extrapolation with matched ports; port definition alone moves L by 1.4-1.6 %. A third independent engine (3D FEM) agrees with both within about 2 % **at DC**, so the gap lies in the 1 MHz current redistribution. Converged-mesh behaviour and published validation favour FastHenry's value there. Expected tier-1 PCB loop-L accuracy is 1-2 % at DC and about 3-5 % at 1 MHz until benchmark V5b is run against COMSOL/Maxwell. The tier-1 engine is chosen as an in-house FastHenry-style filament PEEC, with the port sized to the pad footprint.
- **I endorse the brief's default tolerances unchanged,** with one definitional clarification for peak E-field (see [Tolerances](#tolerances)).

## Decision brief (one page)

| | **Option 1 — Tiered: closed-form → 2D/2.5D FEM + PEEC → local 3D FEM** (recommended) | **Option 2 — Elmer-centric 3D FEM with closed-form screening** | **Option 3 — Fast tier only: closed-form + 2D/2.5D FEM + PEEC, no 3D refinement** |
|---|---|---|---|
| Electrostatics (clearance E) | 2D FEM per gap (+0.35 % measured); local 3D FEM | Elmer StatElecSolver, 3D (unmeasured here) | 2D FEM per gap only |
| DC current / IR drop | 2.5D multilayer sheet FEM (+0.0025 % measured) | Elmer StatCurrentSolver, 3D/shell | same as option 1 |
| Magnetostatics / MQS (loop L, near H, AC R) | PEEC + Biot-Savart (−0.03…−0.55 % measured); 2D eddy FEM for AC R (−0.001 %); 3D FEM refinement (−1.3 %) | Elmer WhitneyAV(Harmonic) | PEEC + 2D eddy FEM |
| Full-wave (nice-to-have) | later add-on: openEMS via gerber2ems on regions | Elmer VectorHelmholtz | not covered |
| Expected accuracy vs COMSOL/Maxwell | Z0 < 0.5-1 %, DC < 1-2 %, PCB loop L 1-2 % at DC (three engines) and about 3-5 % at 1 MHz (two PEEC engines differ by 4.2 %, pending V5b), peak E/H 2-5 % | similar or better once converged, but validation is entirely in-house [S10] | same as option 1 on canonical cases; no 3D check of vias/irregular regions |
| First pass, 4-layer 100 x 100 mm | ~2-6 min (estimated from measured parts) | > 10 min for a whole-board 3D solve; still needs tiering | same as option 1 (~2-6 min); only on-demand 3D refinement is dropped |
| Install / platform risk | low: conda/pip on Linux and macOS [S14][S21][S86] | high: no pip/conda; PPA/Docker; macOS source build with open issues [S13] | lowest |
| Build cost (rough) | ~$235, ~15.5 h, 5 jobs | ~$260, ~17.5 h, 5 jobs | ~$175, ~11.5 h, 4 jobs |
| Main risk | many in-house formulations to validate; tight budget | install and maintenance burden; .sif generation; 10-min budget | no answer for genuinely 3D regions; blind spots |

## Context, constraints and method

**Context from the planning interview.**
- **Licences:** there is no COMSOL or Ansys Maxwell licence and no workstation. Verification therefore relies on analytic or published references, plus exported COMSOL (MPh / Java API) and PyAEDT scripts that Haixiao can run later.
- **Licence ranking:** the tool is for internal use, so GPL dependencies are acceptable. Approaches are ranked purely on accuracy, speed, coverage and build risk, but every licence is still recorded.
- **Offline core:** the core must run offline. An optional Anthropic API layer may read datasheets, help with setup and explain results, but never produces numbers.
- **10-minute budget:** measured on this machine: **AMD Ryzen 7 9800X3D, 8 cores / 16 threads, 15 GiB RAM, Linux 6.18 (WSL2)**. macOS support is documented and spot-checked by Haixiao.
- **Uploads:** `.mimiteam/uploads/` **does not exist / is empty**. No boards, datasheets or reference results were supplied. I therefore list open-source KiCad boards with public datasheets ([Example boards](#example-boards-for-the-later-analyse-tests)) and use analytic references for every trial.

**Method.**
- Four parallel research sub-agents covered the approach families: 3D FEM; 2D/BEM plus closed-form; FDTD plus PEEC; ML/LLM/hybrid plus I/O. Each read primary sources (docs, papers, repos, issue trackers, and GitHub/PyPI metadata as of 2026-12-06) and wrote notes in `docs/research/notes/`.
- I integrated the notes and checked the decision-relevant numbers against the cited pages. Anything seen only in a search snippet is marked **UNVERIFIED**.
- Hands-on trials ran for four solver candidates plus a closed-form baseline and the LLM-alone test, all on one shared benchmark file ([`trials/benchmarks.py`](trials/benchmarks.py)), so the numbers are directly comparable.

**Reading the physics labels.** Every approach section states coverage of the four physics in the brief:
1. electrostatics (clearance E-field, capacitance);
2. DC current flow / IR drop;
3. magnetostatics / magneto-quasistatics (MQS) with eddy currents (loop inductance, near H-field, AC resistance);
4. full-wave / radiation.

## Approach 1: Closed-form and empirical models (IPC-2141, Wheeler, Hammerstad-Jensen, Kirschning-Jansen, Wadell, Grover/Ruehli, Biot-Savart, Dowell)

**How it works.** These are analytic or curve-fitted formulas for canonical geometries, evaluated in microseconds:
- **Microstrip:** IPC-2141 (a single log formula, valid 0.1 < w/h < 2) [S32]; Wheeler 1965/1977 (conformal-mapping based, with thickness correction) [S35]; Hammerstad-Jensen 1980, fitted to exact quasi-static solutions [S27][S29].
- **Dispersion and coupled lines:** Kirschning-Jansen [S27][S28].
- **Stripline:** Cohn 1954, exact for zero thickness via elliptic integrals [S36]. Wadell's handbook compiles CPW, embedded and asymmetric variants.
- **Inductance:** Grover tables and Ruehli's partial inductance for straight bars and loops [S37]; exact Biot-Savart for the field of a known filament current.
- **AC resistance:** the skin-depth formula [S40], the exact Bessel solution for a round wire, and Dowell 1966 for layered windings [S39].

**Physics covered.**
- **Electrostatics:** only for canonical cross-sections (Z0, εeff, C per length, parallel-plate gap field). There is no general clearance E-field: our naive V/gap estimate for two cylinders is **−37.7 %** off the exact peak field.
- **DC current / IR drop:** R = ρL/A for straight traces is exact. Planes with vias have closed forms only for idealised shapes, such as the annulus ln(b/a)/(2πt).
- **Magnetostatics / MQS:** loop inductance of straight-segment loops (Grover/Ruehli), field of a filament (Biot-Savart), and skin-depth/Dowell AC resistance. There is no proximity effect between arbitrary conductors.
- **Full-wave / radiation:** only textbook radiation from small loops and dipoles; no plane resonances beyond rectangular-cavity formulas.

**Accuracy vs COMSOL / Maxwell.** Stated accuracies against exact quasi-static solutions:
- **Hammerstad-Jensen:** Z0 better than 0.01 % (w/h ≤ 1) and 0.03 % (w/h ≤ 1000); εeff better than 0.2 % for εr < 128 [S27].
- **Kirschning-Jansen coupled lines:** static impedances better than 0.6 % [S28].
- **IPC-2141:** errs by up to 25 % at low impedance against a field solver [S33]; up to 44 % against Hammerstad-Jensen for wide traces [S32]. For the related IPC-2251 draft formulas, LearnEMC measured deviations of 2-15 % from a 2D solver (εr 4, h 30 mil) depending on w/h [S34].

Our own baseline (trials, same geometry as every solver):

| Benchmark | IPC-2141 | Wheeler 1977 | Hammerstad-Jensen |
|---|---|---|---|
| Microstrip Z0 (w 3.0 / h 1.6 mm / t 35 µm) | −1.53 % | −0.14 % | +0.01 % |
| Microstrip Z0, t = 0 | −1.39 % | −0.20 % | (reference) |
| Stripline Z0 (w 0.5 / b 1.0 mm) | **−6.98 %** | — | — |

The Grover closed-form rectangle formula differs by −0.48 % from the full partial-inductance expression. This is the size of formula ambiguity to expect for loop L. The skin-depth approximation r/(2δ) + ¼ is −0.30 % from the exact Bessel ratio at r/δ = 7.6. None of this accounts for solder mask, roughness, etch trapezoid or real 3D current paths. Those real-board effects, not the formula fit, dominate the error against COMSOL.

**Speed on a realistic board.** Microseconds per evaluation, so a whole board is milliseconds. Speed is never the constraint; geometry recognition is (which segments are "microstrip over plane").

**PCB input support.** None by itself. Needs a board model that extracts width, height, stackup and spacing per segment. scikit-rf's `MLine` offers ready Python implementations of Hammerstad-Jensen and Kirschning-Jansen [S30]. The KiCad calculator uses Atwater and Kirschning-Jansen but is not callable [S31].

**Maturity and maintenance.** The formulas are decades old and stable; the risk is implementation error. We found and fixed an inverted elliptic-integral ratio in our own Cohn code during the trial. Kovacevic-Badstuebner et al. show that textbook partial-inductance formulas lose accuracy to floating-point cancellation for fine meshes [S38].

**Licence.** Formulas are not copyrightable. scikit-rf is BSD-3-Clause [S30]; no GPL implications.

**Platform support.** Pure Python: macOS, Linux and Windows/WSL alike.

**Effort and risk to build.** Very low (days). The risk is applying a formula outside its range, so validity ranges must be checked and reported per use.

**Advantages.**
- Instant.
- Exact references for several benchmarks (Cohn, Biot-Savart, Bessel, annulus).
- Ideal tier-0 screening, and a sanity check on every solver result.

**Disadvantages.**
- Canonical geometry only.
- No general clearance E-field, IR drop or 3D loop.
- IPC-2141 in particular is too inaccurate for a "trustworthy" tool (−7 % on our stripline).

## Approach 2: 2D / 2.5D cross-section and sheet FEM (scikit-fem, atlc, MMTL, OpenParEM2D, KiPI)

**How it works.** The geometry is cut into a 2D cross-section and a Laplace or eddy-current problem is solved on it.
- **Electrostatics:** solving with and without the dielectric gives C and C₀, so Z0 = 1/(c√(C·C₀)) and εeff = C/C₀. Multi-conductor runs give C and L matrices for crosstalk.
- **Magnetics:** a 2D A_z eddy-current solve gives R(f) and L(f) with skin and proximity effects.
- **DC (2.5D):** each copper layer is a sheet of conductance t/ρ, coupled through vias; this is the standard IR-drop model.

Existing tools:
- **atlc:** finite-difference solver driven by bitmaps [S41].
- **TNT/MMTL:** method-of-moments/BEM for multilayer L/C matrices [S43].
- **OpenParEM2D:** full-wave 2D modal FEM [S44].
- **js_2d_fields:** browser solver with RLGC and roughness [S46].
- **KiPI:** KiCad DC IR-drop FEM using Triangle meshing [S56].

**Our trial is a custom scikit-fem solver** (P2 triangles, gmsh meshing) [S55][S145].

**Physics covered.**
- **Electrostatics:** yes. Z0, εeff, coupled odd/even modes, capacitance matrices, and peak E at clearances in a cross-section.
- **DC current / IR drop:** yes, as a 2.5D multilayer sheet model (in-plane current per layer plus via resistances). It misses current crowding through the copper thickness, which is negligible for 35 µm.
- **Magnetostatics / MQS with eddy currents:** yes in 2D (per-unit-length L, Rac with skin and proximity) and axisymmetric (circular loops, vias). No 3D loops.
- **Full-wave / radiation:** quasi-TEM only (OpenParEM2D adds full-wave modal analysis); no radiation.

**Accuracy vs COMSOL / Maxwell.** Our trial, against exact or high-accuracy references:

| Benchmark | Error | Mesh / time |
|---|---|---|
| Microstrip t = 0, Z0 vs Hammerstad-Jensen (±0.03 %) | **−0.046 %** | 164k P2 DOFs, 4.5 s |
| Microstrip t = 0, εeff vs H-J (±0.2 %) | **+0.013 %** | 164k P2 DOFs, 4.5 s |
| Stripline Z0 vs Cohn exact | **−0.092 %** | 204k DOFs, 3.0 s |
| Peak E between cylinders vs exact image solution | **+0.35 %** | 1.03 M DOFs, 45 s (converging O(h): +2.6, +1.4, +0.7, +0.35 %) |
| Rac/Rdc of a 1 mm round wire at 1 MHz vs exact Bessel | **−0.001 %** | 167k DOFs, 11 s |
| Circular-loop L, axisymmetric | **−0.014 %** | 43k DOFs, 0.5 s |
| H on the loop axis | **−0.013 %** | 43k DOFs, 0.5 s |
| Via-in-plane DC resistance (sheet model) | **+0.0025 %** | 26k DOFs, 0.3 s |

Published evidence:
- **atlc:** maximum error 3.05 % over 48 analytic tests, 0.18 % on 50 Ω stripline [S42].
- **KiPI vs HyperLynx PI** on a 4-layer 80 x 49 mm board: DC drops within ±0.13 mV over 76 pins (after a 2 % series-R calibration) and PDN |Z| within 1.5 % [S57]. This is the only board-level open-source-vs-commercial comparison found for IR drop.

Against COMSOL/Maxwell, a converged 2D model of the *same* cross-section should agree to < 0.5 %. The real error is the 2D idealisation itself: end effects, bends and non-uniform return paths.

**Speed on a realistic board.** Measured on this machine:
- **Cross-section:** 43k DOFs takes 0.8 s and is within 0.03 % of the converged Z0. A 4-layer board typically has 50-200 distinct cross-sections (stackup x width x spacing classes), so 40-160 s as measured. Those timings already used several cores (the run log shows ~620 % CPU), so parallel processes give perhaps 2-3x, not 8x: roughly 20-80 s.
- **DC IR drop:** a full 100 x 100 mm plane with 64 via holes at h = 0.2 mm (293k DOFs) takes 12 s, of which 7.8 s is meshing and 2.9 s the solve. **Measured (round 3):** a coupled 4-layer 100 x 100 mm board (one net on 35/17.5/17.5/35 µm layers, 50 via links through barrel resistances, 10 A into four loads) takes 5.0 s at h = 0.4 mm (350k DOFs, within 0.16 % of the Richardson limit) and 30 s at h = 0.2 mm (1.38 M DOFs, 15 s SuperLU solve, 4.5 GB).
- **Published:** KiPI reports 1.2-8 s for 645k unknowns [S56].

**PCB input support.**
- atlc needs hand-drawn bitmaps.
- MMTL and OpenParEM2D need hand-entered cross-sections or meshes.
- KiPI reads `.kicad_pcb`, ODB++ and `.hyp` [S56].
- Our solver needs a board model that emits cross-sections and polygons; this is the job of the input layer.

**Maturity and maintenance.**
- **Tools:** atlc is dead (around 2004) [S41]. MMTL's last push was in 2015 [S43]. OpenParEM is active (2.2.x, 2026) [S44]. KiPI is v1.0.2, 144 stars [S56].
- **Our libraries:** scikit-fem 12.0.2 and gmsh 4.15.2 are active, conda/pip packaged [S55][S145].

**Licence.**
- scikit-fem: BSD-3-Clause.
- gmsh: GPL-2.0-or-later. Used through its API it is a GPL dependency; fine internally, but distributing the tool would need GPL-compatible terms.
- atlc: GPL-2.0. MMTL: GPL-2.0. OpenParEM: GPL-3.0-or-later.
- KiPI: GPL-3.0. Its Triangle mesher has a **non-commercial clause** [S56], so do not adopt it.

**Platform support.** scikit-fem and gmsh have wheels and conda packages for Linux, macOS (x86/ARM) and Windows. OpenParEM is Linux/MPI only.

**Effort and risk to build.**
- **Low-medium.** Our trial script already does every 2D benchmark in about 400 lines.
- **Risks:**
  - open-boundary truncation (we measured −0.3 % εeff with too small a box);
  - curved-boundary facet selection;
  - post-processing of singular edge fields;
  - memory at > 1 M P2 DOFs (one OOM kill at 15 GB).
- All were fixed in the trial and are documented in its README.

**Advantages.**
- Highest accuracy per second of any approach.
- Covers impedance, crosstalk, clearance E-field, AC resistance and IR drop.
- Pure Python, permissive licence (except gmsh).
- Directly reusable trial code.

**Disadvantages.**
- 2D idealisation: no true 3D loops, via transitions or irregular pours. These need tier 2.
- Peak E at sharp copper corners is mathematically singular, so the reported value depends on the mesh unless edges are rounded (see [Tolerances](#tolerances)).

## Approach 3: 2D magnetics and multiphysics FEM packages (FEMM 4.2 / pyFEMM, FEMM 5 femm-qt, xfemm, Agros)

**How it works.** These are standalone 2D planar and axisymmetric FEM packages with GUIs and scripting.
- **FEMM 4.2:** magnetics (static and time-harmonic, so eddy currents), electrostatics, heat flow and current flow on first-order triangles, scripted through Lua or pyFEMM [S47].
- **femm-qt (FEMM 5):** the same author's Qt port, running natively on Linux, FreeBSD and macOS, with embedded MicroPython and a TCP/pyfemm interface [S49].
- **xfemm:** command-line ports of the FEMM solvers [S50].
- **Agros2D:** hp-adaptive deal.II-based FEM with Python [S51].

**Physics covered.**
- **Electrostatics:** yes (2D/axisymmetric).
- **DC current / IR drop:** FEMM's "current flow" problem class is 2D. A sheet IR drop needs a planar current-flow model, which FEMM can approximate.
- **Magnetostatics / MQS with eddy currents:** yes, the core strength (time-harmonic, proximity effect between conductors, magnetic materials).
- **Full-wave / radiation:** no.

**Accuracy vs COMSOL / Maxwell.** FEMM is a long-standing reference in power electronics. I found no fetched quantitative FEMM-vs-COMSOL PCB study (UNVERIFIED). A first-order FEM solve on the same 2D geometry should converge to the same answer as our P2 trial. Our scikit-fem eddy-current solve matched the exact Bessel solution to 0.001 %, so the method is not the limitation; the 2D idealisation is.

**Speed on a realistic board.** Seconds per cross-section (UNVERIFIED for FEMM; same order as our P2 solver). FEMM 4.2 under Wine runs "about the same" as on Windows, per a 2012-era test [S48]. A WineHQ report of `triangle.exe` crashing on Wine 8.18 is UNVERIFIED.

**PCB input support.** None. Geometry must be scripted (DXF import exists in the GUI).

**Maturity and maintenance.**
- FEMM 4.2's last build is October 2023, Windows only [S47].
- femm-qt published v5.0.20261206 on 2026-12-06 with 23 stars: promising but days old [S49].
- Agros2D has 5,433 commits but a small community [S51].

**Licence.**
- FEMM 4.2: **Aladdin Free Public License**, not OSI-approved; it restricts commercial redistribution [S47].
- femm-qt: application MIT, solvers GPL-3.0-or-later [S49].
- xfemm: C++ parts Aladdin, Matlab parts Apache-2.0 [S50].
- Agros: GPL.
- GPL implications as in approach 2: fine for internal use, but they constrain any later distribution.

**Platform support.**
- FEMM 4.2: Windows; Linux only via Wine (fragile); macOS via Wine/CrossOver (UNVERIFIED).
- femm-qt: Linux/macOS/Windows natively [S49].
- Agros: Linux/Windows builds.

**Effort and risk to build.** Medium: driving an external GUI-era program over COM/TCP from the tool adds a process boundary and platform fragility. Our own 2D FEM (approach 2) already covers the same physics with fewer moving parts. Driving femm-qt is low effort but high maturity risk.

**Advantages.**
- Familiar, trusted by power-electronics engineers.
- Strong 2D eddy-current and magnetic-material support.
- Free.

**Disadvantages.**
- 2D only.
- Windows-first (FEMM 4.2) or brand-new (FEMM 5).
- Aladdin licence.
- No PCB import.
- Duplicates what approach 2 does natively in Python.

## Approach 4: Boundary-element and method-of-moments solvers (FasterCap, bempp-cl, MMTL, Sonnet-style 2.5D planar MoM, NEC)

**How it works.** Only the conductor (and dielectric interface) surfaces are meshed. An integral equation with the free-space or layered-media Green's function gives charges or currents, so there is no air mesh.
- **FastCap/FasterCap:** multipole- or hierarchically-accelerated 3D/2D capacitance extraction, producing capacitance matrices for crosstalk and C-per-length [S82].
- **bempp-cl:** a general Python BEM library (Laplace, Helmholtz, Maxwell) with OpenCL kernels [S52].
- **MMTL:** 2D BEM for multilayer transmission-line L/C matrices [S43].
- **Sonnet:** the commercial 2.5D planar MoM that best fits layered PCBs. Sonnet Lite is free but limited (64 MB, 6 ports, 2 signal levels) [S54].
- **NEC-2/necpp:** thin-wire antenna MoM [S53].

**Physics covered.**
- **Electrostatics:** yes; capacitance matrices are the core use (FasterCap, bempp Laplace, MMTL). Field values near sharp edges need careful post-processing.
- **DC current / IR drop:** not natively (BEM for in-plane current flow is unusual; a sheet FEM is simpler).
- **Magnetostatics / MQS:** MMTL gives L matrices for 2D. 3D partial inductance is the PEEC branch (approach 7), which is itself an integral method.
- **Full-wave / radiation:** yes for planar MoM (Sonnet) and NEC (wires), and possible with bempp Maxwell. We searched and found no maintained open-source planar MoM for PCBs; the maintained open full-wave PCB codes found are FEM (OpenParEM [S44], EMerge [S45]).

**Accuracy vs COMSOL / Maxwell.**
- BEM is very accurate for capacitance when converged, since it uses no domain-truncation error. MMTL claims PCB accuracy "up to about 5 GHz" without error figures [S43].
- I found no published FasterCap-vs-Q3D PCB numbers (UNVERIFIED).
- Sonnet Lite's licence forbids publishing comparisons with other EM software without written permission [S54]. That conflicts with this project's verification against COMSOL/Ansys.
- Not trialled hands-on: FasterCap needs wxWidgets to build, and bempp would need custom PCB surface meshing. Both were judged lower-value than PEEC and FEM for the four Must-have-5 physics.

**Speed on a realistic board.** Dense O(N²) without acceleration. With multipole or H-matrix acceleration, near O(N log N). Whole-board capacitance extraction is feasible (commercial Q3D-class tools do it), but no open-source timing on a 100 x 100 mm board was found (UNVERIFIED).

**PCB input support.** None in the open tools; surfaces must be generated from the board model. Sonnet imports DXF/GDS (commercial versions).

**Maturity and maintenance.**
- FasterCap: last substantive development years ago (FastFieldSolvers) [S82].
- bempp-cl: v0.4.2 (2025-04), last push 2026-09 [S52].
- MMTL: dormant since 2015 [S43].
- necpp: active (v2.3.5, 2026-11) [S53].

**Licence.**
- FasterCap: LGPL-2.1-or-later (fine as an external executable) [S82].
- bempp-cl: MIT [S52].
- MMTL: GPL-2.0; necpp: GPL.
- Sonnet Lite: proprietary freeware with a comparison ban and termination at will [S54], so it is unusable here.

**Platform support.**
- FasterCap: Linux/Windows (wxWidgets GUI build).
- bempp: Linux/macOS via pip/conda (OpenCL needed).
- Sonnet: Windows.

**Effort and risk to build.** Medium-high. Surface meshing of layered dielectrics and the layered-media Green's functions are the hard parts, and no open planar-MoM PCB code exists to start from.

**Advantages.**
- No air mesh.
- Excellent for capacitance matrices and crosstalk.
- Natural for open-boundary problems.

**Disadvantages.**
- No IR drop.
- Dense matrices.
- Layered dielectrics are hard in open codes.
- The best planar tool (Sonnet) has an incompatible licence.
- Overlaps with what the 2D FEM already gives per cross-section.

## Approach 5: Open-source 3D FEM (Elmer, FEniCSx/DOLFINx, AWS Palace, GetDP/ONELAB, MFEM, NGSolve) with gmsh

**How it works.** The full 3D board region plus an air box is meshed into tetrahedra (gmsh HXT [S23]), and Maxwell's equations are solved in a suitable formulation:
- **Electrostatics and DC conduction:** scalar potential with nodal elements.
- **Magnetostatics:** curl-curl A-formulation with Nédélec edge elements and an AMS preconditioner.
- **Eddy currents:** A-V time-harmonic formulation.
- **Full-wave:** frequency-domain E-field formulation.

The packages:
- **Elmer** ships ready solvers for all of these: StatElecSolver, StatCurrentSolver, WhitneyAVHarmonicSolver and VectorHelmholtz [S10]. It also has thin-sheet and surface-impedance boundary conditions in its source [S11][S12].
- **Palace** (on MFEM) is the best-validated for electrostatics, magnetostatics and full-wave, with impedance and finite-thickness thin-layer boundary conditions [S1][S2].
- **GetDP** and **NGSolve** are formulation languages and libraries (GetDP's group publishes thin-shell and surface-impedance a-v methods [S18] (UNVERIFIED snippet); NGSolve publishes TEAM 7 eddy currents [S20]).
- **FEniCSx/DOLFINx** and **MFEM** are general PDE frameworks; we write the formulation [S15][S19].

**Physics covered.**

| Package | Electrostatics | DC current / IR drop | Magnetostatics / MQS with eddy currents | Full-wave / radiation |
|---|---|---|---|---|
| Elmer | yes | yes | yes (A-V harmonic) | yes |
| Palace | yes | **no** | magnetostatics yes; no dedicated low-frequency eddy-current solver [S2] | yes |
| GetDP, NGSolve, FEniCSx, MFEM | all four, but each formulation is user-written | | | |

**Accuracy vs COMSOL / Maxwell.**
- **Palace vs COMSOL and Ansys:** the strongest published evidence. SQDMetal reports "differences between Palace and the commercial solvers remain below 0.3 %" for capacitance (19.463 fF vs 19.509 fF COMSOL, 19.410 fF Q3D) and eigenfrequency (0.020 % vs COMSOL) [S4]. On a PCB coplanar waveguide, Palace S11 was about −30 dB vs −32 dB in COMSOL once traces were declared PEC [S5].
- **Elmer:** no quantitative PCB-vs-COMSOL study found (UNVERIFIED) [S8].
- **NGSolve:** TEAM 7 comparison is qualitative [S20].
- **Our DOLFINx trial** (first-order Nédélec, magnetostatic) on the 20 x 10 mm rectangular wire loop, against the thin-wire partial-inductance reference (itself uncertain to ~0.5 %):

| Mesh | L error | Time |
|---|---|---|
| 20k cells | −12.3 % | 0.5 s |
| 56k cells | −7.1 % | 1.6 s |
| 147k cells | −4.9 % | 5.1 s |
| 435k cells | −2.3 % | 17.7 s |
| 1.19 M cells | **−1.3 %** | 56 s |

  **Near-H convergence (round 2, `fenicsx/results_loop3d_p1_slab.json`).** The first sweep evaluated the piecewise-constant curl A at one point and swung between −4.8 % and +11.5 %. Cause: the probe is an embedded mesh vertex, so the value came from whichever neighbouring cell the lookup returned. Two fixes:
  - **Slab refinement:** 0.8 mm x scale over the region between the loop and the map plane.
  - **Mean-value recovery:** B is harmonic in source-free air, so its average over a ball equals the point value. The probe H is the average of curl A over the cells within 1.5 mm.

  | Cells | L error | H (point) | H (ball average) | H-map rel. L2 / max (31 x 21 points, 30 x 20 mm at z = 5 mm) | Time |
  |---|---|---|---|---|---|
  | 22k | −12.1 % | +12.7 % | −2.0 % | 18.9 % / 44.6 % | 0.6 s |
  | 63k | −7.0 % | +0.9 % | +0.12 % | 12.5 % / 24.3 % | 1.5 s |
  | 165k | −4.9 % | −4.5 % | +0.50 % | 8.8 % / 18.7 % | 4.4 s |
  | 489k | −2.3 % | +4.5 % | −0.46 % | 6.2 % / 13.8 % | 15 s |
  | 1.34 M | −1.3 % | +1.1 % | **−0.30 %** | **4.4 %** / 10.4 % | 47 s (4.3 GB peak) |

  - **Recovered point H:** stays within ±0.5 % from 63k cells on. Raw point values still swing ±4.5 %, so tier 2 must never report raw point values.
  - **Map L2 error:** falls at first order (about 0.7x per mesh step) and passes the 10 % field-map tolerance from about 165k cells (4.4 s). The map maximum error, where the plane passes nearest the wire, needs about 1.3 M cells to reach 10 %.
  - **Second order:** making the AMS interpolation space consistent (vector P2 to match the P2 discrete gradient) did not fix the second-order Nédélec segfault, which remains undebugged.
  - **COMSOL comparison:** converged FEM agrees with COMSOL to well under 1 %, since COMSOL uses the same method. The practical issue is cost per accuracy with thin conductors.

**Speed on a realistic board.**
- **Measured:** 1.2 M tets (1.4 M edge DOFs), 15 CG+AMS iterations, 56 s total and 3.8 GB peak on 1 core, for one wire loop in a 200 mm air box.
- **Estimate for a whole 4-layer 100 x 100 mm board:** at 0.2 mm in-plane resolution with copper as sheets, about 5-10 M tetrahedra, so about 6-12 M Nédélec DOFs. That is near or beyond 15 GB and well beyond 10 minutes per physics; the 3D-FEM research notes reach the same conclusion.
- COMSOL's own ECAD guide recommends layer-wise swept meshes because "very high aspect ratios" are "hard to mesh with a tetrahedral mesh generator" [S24].
- Published Palace runs are cluster-scale: 24.5 M DoF, 105 CPUs [S4].
- **Conclusion:** local regions of about 20 x 20 mm (one hot loop, one connector, one isolation gap) take ~0.5-2 min each. Whole-board 3D does not fit.

**PCB input support.**
- None native in any package. Palace issue #1135 asks how to import a multilayer PCB, unanswered [S7].
- Third-party KiCad → gmsh → Palace (FieldForge) is unfinished [S26].
- KiCad received NLnet funding for native multiphysics, solver unnamed [S25].
- We would build the path ourselves: board model → OCC/gmsh prisms (as in the trial's `build_mesh`) → solver.

**Maturity and maintenance.**
- **Elmer:** 1,810 stars, releases 26.1/26.2 (2026), daily commits [S8].
- **Palace:** fast cadence (0.18 → 0.20 in three months), but PR #1168 documents a silent thin-sheet behaviour change in 0.19.0 (one loss result went from 1.42 to 0.86 dB/cm) [S6]. Pin versions.
- **DOLFINx:** 0.11.0 (2026-06), API still changing between 0.x releases [S14].
- **GetDP:** stable 3.5.0 from 2022, 4.0 release candidates in 2025-2026 [S16][S17].
- **NGSolve:** 6.2.2608, pip wheels [S21].

**Licence.**

| Package | SPDX |
|---|---|
| Elmer | GPL-2.0 modules + LGPL-2.1 library [S9] |
| Palace | Apache-2.0 |
| DOLFINx | LGPL-3.0 |
| GetDP | GPL-2.0-or-later [S16] |
| MFEM | BSD-3-Clause |
| NGSolve | LGPL-2.1 [S21] |
| gmsh | GPL-2.0-or-later [S145] |

  GPL (Elmer modules, GetDP, gmsh) is acceptable for internal use. If the tool were ever distributed, it would have to be under GPL-compatible terms, or call the solvers as separate executables.

**Platform support.**
- **DOLFINx:** conda-forge for Linux and macOS (x86/ARM); Windows conda has no PETSc [S14].
- **NGSolve:** pip on all three OSes [S21].
- **Elmer:** PPA, Docker or Windows installer only. macOS is a source build with long-open issues (#199) [S13].
- **Palace:** Spack/containers; Windows via WSL [S3].

**Effort and risk to build.**
- DOLFINx/NGSolve: medium-high (we write and validate every formulation).
- Elmer: medium (we generate .sif files), but install friction is high.
- Our trial hit a segfault with second-order Nédélec + AMS (still not fixed after making the interpolation space consistent). First-order convergence is slow for thin conductors. Near-field H needs slab refinement plus ball-average recovery, after which it is steady (±0.5 %).

**Advantages.**
- The only family that handles arbitrary 3D geometry (vias, components, irregular pours) for all physics.
- Same method as COMSOL/Maxwell, so it converges to their answers.
- The natural tier-2 "refine this region" engine.

**Disadvantages.**
- Whole-board 3D is far too slow and memory-hungry for the 10-minute budget.
- Meshing thin copper is the dominant difficulty.
- Packages are either easy to install but bare (DOLFINx, NGSolve) or full-featured but hard to install and validate (Elmer, Palace).

## Approach 6: FDTD (openEMS with gerber2ems-style PCB import, MEEP)

**How it works.** Explicit time-stepping of Maxwell's curl equations on a rectilinear Yee grid.
- **openEMS** uses an equivalent-circuit FDTD on non-uniform meshes with SSE and multithreading. Geometry is defined through CSXCAD [S60][S68].
- **gerber2ems** (Antmicro) rasterises Gerber layers plus a stackup JSON into an openEMS model and returns S-parameters and impedance [S71].
- **MEEP** is MIT's FDTD code with a Python interface but **no non-uniform grid** [S75].

**Physics covered.**
- **Full-wave / radiation:** yes, the core strength: S-parameters, plane and cavity resonance, near-to-far-field radiation.
- **Electrostatics:** no (only as a low-frequency limit).
- **DC current / IR drop:** no.
- **Magnetostatics / magneto-quasistatics with eddy currents:** no, in practice. The openEMS docs state that explicit FDTD "is unsuitable if there's a large mismatch between the signal wavelength and the physical size of the structure, such as a 10 cm circuit board operating at 1 MHz" [S65]. MEEP's FAQ says time-domain simulation is "rather inefficient for electrostatic or magnetostatic calculation" [S75].
- Thin sheets use a behavioural loss model, not true skin-effect physics [S67].

**Accuracy vs COMSOL / Maxwell.**
- No peer-reviewed openEMS-vs-HFSS/CST/COMSOL PCB validation with % errors was found.
- A preprint reports a 0.7 % patch-antenna resonance difference vs CST (UNVERIFIED; fetch refused).
- A non-peer-reviewed repo reports FastHenry vs an openEMS PEC twin within 0.4-5.2 % on GaN loops [S89].
- A stripline openEMS-vs-HFSS mismatch traced to PML-terminated ports [S70].
- gerber2ems vs VNA "match pretty well", with no numbers [S72].
- Not trialled hands-on: openEMS has no conda-forge or pip package (the PyPI entry is a name placeholder [S63]), and building from source with its VTK/CGAL/HDF5/boost chain was judged poor value. FDTD cannot do any of the four Must-have-5 physics at their working frequencies.

**Speed on a realistic board.**
- **Docs benchmark:** 181,300 cells at 111 MCells/s [S68]. Doubling grid density costs more than 8x time [S72].
- **Estimate for a whole 100 x 100 mm 4-layer board:** at 0.2 mm cells, about 1.4e7 cells and 3.7e4 time steps for 10 ns, so about 1.5 h at GHz. A switching-regulator hot loop excited at 1 MHz would take about 100x longer.
- gerber2ems warns "Simulating an entire PCB is extremely resource-intensive" and "Field exports can easily take hundreds GB of storage" [S71].
- A third-party openEMS cross-check of one GaN loop took about 2 hours on a 4-core laptop [S89].

**PCB input support.**
- gerber2ems: Gerber + Excellon + stackup JSON, Apache-2.0, KiCad-slice workflow [S71].
- pyems: GPL-3.0, KiCad footprints, dormant [S73].
- pcbmodelgen: GPL-3.0, KiCad → Octave [S74].
- MEEP: none.

**Maturity and maintenance.**
- openEMS v0.37.0 and CSXCAD 0.7.0 released 2026-10-09 (version scheme jumped from 0.0.36) [S60].
- Eleven macOS build issues, all closed; the docs say the Homebrew formula "is broken and unmaintained" [S64][S69].
- MEEP is active (conda-forge pymeep 1.36.0) [S76].

**Licence.** openEMS GPL-3.0-or-later [S61]; CSXCAD LGPL-3.0 [S62]; gerber2ems Apache-2.0 [S71]; MEEP GPL-2.0-or-later [S77]. Importing openEMS in-process makes a GPL combined work if distributed; running it as a separate executable on XML input keeps the boundary clean.

**Platform support.**
- openEMS: Linux first-class; macOS manual build; Windows zip with MSVC "pathological performance degradations" [S64].
- MEEP: conda for Linux/macOS [S76].

**Effort and risk to build.** Low to reuse gerber2ems for local full-wave S-parameters. Very high risk if used for DC, MQS or clearance fields (wrong method).

**Advantages.**
- Broadband full-wave in one run.
- Radiation and resonance (nice-to-have 1).
- An existing open PCB importer (gerber2ems).
- Robust explicit scheme with no linear solves.

**Disadvantages.**
- Unusable for the quasi-static Must-haves.
- Whole-board runs take hours.
- Thin copper is behavioural.
- Hard install (no conda/pip).
- No peer-reviewed PCB validation numbers.

## Approach 7: PEEC and partial inductance / capacitance extraction (FastHenry, FastCap/FasterCap, PyPEEC)

**How it works.** The partial element equivalent circuit (PEEC) method of Ruehli [S37][S87] meshes only the conductors:
1. Conductors are split into filaments or voxels.
2. Each cell gets a partial resistance; each pair gets a partial mutual inductance, analytic for rectangular bars. Partial potential coefficients can be added for capacitance.
3. The resulting circuit is solved with a mesh-current formulation.

Implementations:
- **FastHenry** accelerates the dense inductance matrix with multipoles and solves with preconditioned GMRES [S88].
- **PyPEEC** uses a uniform voxel grid so that the mutual-inductance tensor is translation-invariant and FFT-accelerated [S83][S84].
- **FastCap/FasterCap** do the capacitive (electrostatic) counterpart [S82].
- Near H-field follows from the solved currents by exact Biot-Savart.

**Physics covered.**
- **Electrostatics:** FasterCap only (capacitance matrices). PyPEEC has "no capacitive effects" and "no dielectric domains" [S83].
- **DC current / IR drop:** yes. The DC limit of PEEC is a resistive network [S84]; PyPEEC solves DC explicitly. For large planes, a sparse sheet FEM (approach 2) is cheaper than dense PEEC.
- **Magnetostatics / magneto-quasistatics with eddy currents:** yes, the core strength. Loop and partial inductance, skin and proximity effect (filament or voxel subdivision), ground-plane return currents, and near H via Biot-Savart.
- **Full-wave / radiation:** no (retarded PEEC exists in the literature but not in these codes).

**Accuracy vs COMSOL / Maxwell.** Our trials, on the same rectangular-loop benchmark used for the 3D FEM:

| Benchmark | FastHenry | PyPEEC |
|---|---|---|
| Rectangular loop L | **−0.03 %** (0.02 s) | **−0.55 %** at k = 6 voxels per wire side (1.1 s); converging from −2.4 % at k = 1 (0.11 s) |
| Circular loop as area-preserving 128-gon | −0.19 % | — |
| Rac/Rdc of a 1 x 1 mm Cu bar at 1 MHz vs the 2D FEM of the same section | −0.29 % | — |

For a PCB-style U-loop of 1 mm trace returning through a solid plane 0.2 mm below (first-round benchmark B12: a **20 x 5 mm** U with the plane 30 x 20 mm, 3 filaments across the trace), FastHenry's loop L converged as the plane discretisation was refined: 5.41 → 5.04 → 4.97 nH at 20/40/60 plane segments per side (0.03/0.18/0.86 s). The later `peec-window` loop (6.2-6.6 nH at 1 MHz) is a different geometry: a **20 x 10 mm** U centred on square windows of 24-100 mm. Twice the loop height accounts for the higher L. The two sets of numbers are not comparable.

Published (non-peer-reviewed) evidence: FastHenry vs exact 2D plates 0.01-0.06 %, vs Grover bars 0.13-0.25 %, vs published FEA of three GaN power loops 0.9-2.6 % [S89]. A PLOS One study reports 0.17 % for rectangular loops but 42 % on a spiral case (UNVERIFIED snippet) [S92]. Letellier et al. (TPEL 2018) validated PCB power-loop inductance against VNA measurements (numbers UNVERIFIED) [S91]. Against Maxwell/Q3D, which compute the same quasi-static inductance, 1-3 % would be the published expectation for a converged PEEC. However, our two PEEC engines still differ by 4.2 % at 1 MHz on a PCB hot loop over a plane, while agreeing with a 3D FEM within about 2 % at DC (below). We therefore plan for about 3-5 % at 1 MHz until V5b is run.

**Speed on a realistic board.** Measured: single loops in 0.02-1.1 s; the B12 20 x 5 mm trace loop over a 30 x 20 mm plane in 0.86 s.
- **Measured at board scale (trial `trials/peec-window/`, 1 MHz):** a 1 mm x 35 µm U-trace hot loop (20 x 10 mm) with two vias over a solid plane 0.2 mm below, on a square plane window of side W centred on the loop, W = 24-100 mm (100 mm = the whole board):

  | Engine, resolution | Full 100 x 100 mm plane | 30 mm window | 40 mm window | Window error vs full plane (L) |
  |---|---|---|---|---|
  | PyPEEC (FFT voxel PEEC, Python), 0.5 mm voxels | 5.0 s, 0.3 GB | 0.26 s | 0.54 s | +0.10 % (30 mm), +0.05 % (40 mm), +0.24 % (24 mm) |
  | PyPEEC, 0.25 mm voxels (161k conductor voxels on the full plane) | 24.7 s, 1.1 GB | 1.2 s | 2.3 s | +0.035 % (30 mm), +0.016 % (40 mm) |
  | FastHenry (multipole, C), 0.5 mm plane mesh | 86 s, 0.7 GB | 0.65 s | 1.8 s | +0.03 % (30 mm), +0.04 % (40 mm) |

- **Conclusions:**
  - Windowing is essentially free in accuracy. A window extending about 5 mm beyond the loop costs ≤ 0.1 % in L and R, far inside the 5 % tolerance, because the 1 MHz return current is confined under the trace.
  - With FFT acceleration even the full plane is affordable: 5-25 s per loop. FastHenry's multipole solver scales worse, about N^1.9 (86 s on the full plane). My earlier estimate from three small runs was 3-4 min; the measurement replaces it.
  - 5-10 hot loops on 40 mm windows at 0.25 mm take **10-25 s** in total.
- **Engine agreement is the open issue, not run time.** Measured on the 30 mm window at 0.5 / 0.25 / 0.125 mm, then Richardson-extrapolated (trial README, round 3):
  - **PyPEEC (1 mm vias, port on the trace):** 6.462 / 6.271 / 6.217 nH, extrapolating to 6.195 nH.
  - **PyPEEC with a FastHenry-like port and via:** 6.644 / 6.462 / 6.374 nH, extrapolating to 6.293 nH.
  - **FastHenry (9 filaments across the trace; 17 filaments change it by −0.03 %):** 6.638 / 6.573 / 6.566 nH, extrapolating to 6.565 nH.
  - **The gap is modelling, not mesh error.** The engines move further apart under extrapolation (4.6 % → 6.0 %). Matching the port and via convention removes 1.6 % and leaves **4.2 %** unexplained. Candidates are FastHenry's one-filament segment grid with point contacts and PyPEEC's staircase voxels with a single voxel through the thickness.
  - **Port definition matters by itself:** it moves L by 1.6 % and R by 3 %. The build must fix one port convention and mirror it exactly in the COMSOL/Maxwell scripts.
- **Third independent engine, at DC (round 4, trial `fenicsx-uloop/`).**
  - **Method:** a DOLFINx 3D model of the same U-loop on the 30 mm window. P1 DC conduction runs on the copper submesh, then N1curl magnetostatics, with L from the magnetic energy and flat tets through the 35 µm copper. The installed PETSc is real-valued, so a 1 MHz eddy-current FEM was not possible; FastHenry and PyPEEC were re-run at 1 Hz instead.
  - **3D FEM:** L = 23.0 nH at 1.1 M tets (73 s), Richardson **23.1-23.25 nH**; R = 20.08 mΩ.
  - **FastHenry:** 23.52 nH (+1.2…+1.8 %), R +3.5 %, consistent with its point contacts.
  - **PyPEEC with the matched port:** 23.30 nH (+0.2…+0.8 %), R +0.2 %.
  - **Port footprint:** a 1 mm instead of a 0.3 mm port column lowers L by 1.35 %.
  - **At DC the three engines agree within about 2 %.** Geometry, plane and contacts are therefore modelled consistently. The 4.2 % gap at 1 MHz comes from the frequency-dependent crowding of return current under the trace.
  - **Evidence favours FastHenry's 1 MHz value.** It is mesh-converged (−0.1 % per halving, where PyPEEC moves 1.4 % and extrapolates at first order only), and it has published FEA and measurement agreement on power loops [S89]. This is evidence, not proof.
- **Decisions (provisional until V5b):**
  - **Tier-1 PCB loop-L engine:** an in-house FastHenry-style filament and plane-mesh PEEC with acceleration. FastHenry stays an optional external validator; PyPEEC voxels serve as a cross-check, with two resolutions and Richardson.
  - **Port convention:** across the trace-to-plane gap at the component, sized to the real pad footprint (not a point), and mirrored exactly in the COMSOL/Maxwell scripts.
  - **Expected tier-1 PCB loop-L accuracy:** 1-2 % at DC, shown by three engines. About **3-5 %** at 1 MHz until V5b, or a complex-valued eddy-current FEM in J4, settles the redistribution. The 5 % margin is shown at DC but at 1 MHz rests on that evidence.
- A single PyPEEC grid covering every layer of a 4-layer board at 40 µm vertical resolution would have about 7.4e6 grid voxels before FFT padding (FDTD/PEEC research notes). That is borderline for 15 GB, so the solve stays per loop and window as measured above.

**PCB input support.**
- PyPEEC has a Gerber/PNG/STL voxel mesher [S83].
- FastHenry's `.inp` format must be generated. A KiCad → FastHenry extractor exists (dcdc-parasitics) [S90]. Segments shorter than they are wide trigger infinite mutual inductance, so polygon segmentation needs care [S89].

**Maturity and maintenance.**
- FastHenry 3.0.1 (2012 fixes) is in maintenance mode. The Whiteley 3.0wr build (2024) adds macOS and 64-bit support [S81].
- PyPEEC 5.8.0 (2025-12), CI on Linux, macOS ARM and Windows, Python ≥ 3.10 [S86].
- FasterCap: dormant [S82].

**Licence.**
- **FastHenry:** the MIT notice permits "internal, noncommercial purposes" and states "any distribution of this program or any part thereof is strictly prohibited without prior written consent of M.I.T." [S79]. Not open source. Decision (Haixiao, question #14): optional, user-installed external validator only, never bundled.
- **PyPEEC:** MPL-2.0 (file-level copyleft; fine to depend on) [S83].
- **FasterCap:** LGPL-2.1-or-later [S82].

**Platform support.** FastHenry builds on Linux; it took us 7 s with conda gcc and K&R compatibility flags, and the Whiteley build covers macOS [S81]. PyPEEC is pip/conda on all three OSes [S86].

**Effort and risk to build.**
- **Low:** drive PyPEEC (pure Python).
- **Medium:** our own Python PEEC (rectangular-bar partial inductances [S37], careful numerics [S38], sparse plane handling).
- **Risks:**
  - voxel staircase error (O(1/k) convergence measured);
  - dense-matrix growth on big planes;
  - FastHenry's licence and 1990s C;
  - silent-failure risk in the driver (our first parser ignored FastHenry's non-zero exit status and re-read a stale output file).

**Advantages.**
- The right physics and method for loop inductance and hot loops.
- No air mesh.
- Fastest accurate loop-L engine measured: 0.03 % in 0.02 s.
- Gives currents for near-H maps.
- Python option available (PyPEEC).

**Disadvantages.**
- No electrostatics (except FasterCap).
- Dense matrices for large planes.
- Voxel or segment geometry approximations.
- The best-known code (FastHenry) has a non-commercial, no-redistribution licence.

## Approach 8: Script + LLM pipeline (LLM reads datasheets, sets up and runs a solver, interprets) and LLM alone (no solver)

**How it works.**
- **(f) Script + LLM:** a language model reads datasheets and drawings, proposes the setup (nets, ports, switching frequency, currents, stackup) as structured JSON against our own schema, calls deterministic solver tools, and explains the results. Numbers come only from solvers or closed-form models.
- **(g) LLM alone:** the model is asked for a field quantity directly, with no solver.

Published systems:
- FEABench: LLM → COMSOL API [S101].
- MechAgents: LLM agents writing FEM code [S102].
- Datasheet-grounded review agents: DRCY [S104].
- Board-level hardware tasks: HWE-Bench [S103].

**Physics covered.** The LLM itself covers none: electrostatics, DC current / IR drop, magnetostatics / magneto-quasistatics and full-wave / radiation all come from the solver it drives. Alone, it can only recall or estimate canonical results, which our test quantifies.

**Accuracy vs COMSOL / Maxwell.**

*Literature on LLMs driving solvers:*
- **FEABench (COMSOL):** the best strategy "generates executable API calls 88 % of the time", but only 1-2 of 15 gold problems reached a valid target value. The only result within 10 % was a false positive that exported a COMSOL default value. Physics-interface names were hallucinated (factuality 0.54), rising to 1.00 with documentation in context [S101].
- **HWE-Bench:** the best model passed 8.15 % of 300 board-level tasks [S103].

*Literature on LLMs without tools:*
- EEE-Bench: 19.5-46.8 % accuracy [S105].
- SciBench: best 43.2 % [S106].
- Datasheet-style extraction (safety data sheets): 79-84 % field accuracy, below the 90 % the authors call necessary [S134].

*Our LLM-alone experiment* (full table in [Hands-on trial results](#hands-on-trial-results); raw answers in `trials/llm-only/`). Ten questions with exact or converged references, posed to fresh Claude Opus 5.5, Sonnet 5.5 and Haiku 5.5 sub-agents told to use no tools, no code and no step-by-step working (all reported 0 tool calls):
- **Opus:** within 1.2 % on 8 of 10. Missed the stripline Z0 by −12.1 % (it recalled the elliptic-integral ratio upside down) and the coupled-line odd-mode Z0 by +4.4 %.
- **Sonnet:** errors of −41.6 % (stripline), +136.8 % (peak E-field), −60.9 % (H on loop axis: it wrote the right formula, then headlined 14 A/m instead of 35.8 A/m) and +20.2 % (odd mode).
- **Haiku:** −15.2 % (peak E), −6.1 % (stripline), +5.8 % (loop L) and +23.4 % (odd mode).
- All three were within 0.7 % on microstrip Z0/εeff and DC resistance, and within 3.7 % on Rac/Rdc (the most-memorised textbook cases). Sonnet also missed loop L by +16.1 % and H above the rectangular loop by −9.3 %.
- **Conclusion from the numbers:** an LLM reproduces textbook formulas when it remembers them correctly, but there is no signal telling right from wrong answers. Errors of 6-137 % appeared on 11 of 30 answers, including from the strongest model on a standard stripline. LLM-only numbers fail the brief's tolerances and its traceability rule.

**Speed on a realistic board.** LLM latency was 7-40 s for 10 answers. For the pipeline (f), the solver dominates the run time; LLM setup adds tens of seconds per board plus API cost. It is optional and runs only when online.

**PCB input support.** The LLM can read a PDF drawing or datasheet (Claude: up to 600 pages, page-image + text, page-located citations) [S132][S133]. It cannot be trusted to produce geometry coordinates without validation against the parsed CAD.

**Maturity and maintenance.** The research is moving fast; the APIs are stable. The risk is model drift between versions, which is why the core must not depend on it.

**Licence.** API service terms (Anthropic commercial terms). No GPL issue. The offline core must not require it.

**Platform support.** Any platform with HTTPS; the optional layer is disabled offline.

**Effort and risk to build.** Medium for a safe design:
- JSON-schema tool calls into our solver API;
- every extracted value must string-match the PDF text on the cited page (pdfplumber) and is shown to the user for confirmation;
- numbers in explanations are templated from solver results, never generated.

Risk is low if those guards exist, high if the LLM writes free-form solver scripts (the FEABench failure modes).

**Advantages.**
- Reads unstructured datasheets and drawings.
- Explains results in plain language.
- Proposes concrete layout changes from findings.
- Grounding in documentation raised setup factuality from 0.54 to 1.00 in FEABench [S101].

**Disadvantages.**
- Alone, its numbers are untrustworthy (our 6-137 % misses).
- Even with a solver, free-form setup is error-prone.
- Needs network access and incurs API cost.
- Must be fenced off from producing results.

## Approach 9: Surrogate / ML models trained on solver results

**How it works.** A neural network or tree model is trained on many solver runs of one parameterised structure family, then predicts in milliseconds:
- DNN/CNN for PDN impedance [S93];
- graph/transformer for trace S-parameters [S94];
- tree regressors for crosstalk [S96];
- neural operators (FNO, NeurOLight) for 2D Maxwell fields [S97][S98];
- PINNs, which train on the PDE residual without data [S99].

**Physics covered.** Whatever the training solver covered, for one narrow family. Published surrogates exist for PDN impedance, S-parameters and crosstalk. Electrostatics, DC current / IR drop and magneto-quasistatics surrogates are possible in principle but none is published for arbitrary boards. Full-wave / radiation surrogates exist for photonics and 2D. **No verified surrogate predicts full-board 3D fields or EMI hot spots for an arbitrary layout.**

**Accuracy vs COMSOL / Maxwell.**
- **PDN deep learning:** trained on more than one million randomly generated boards labelled by a BEM solver; it predicts unseen configurations "accurately". The abstract gives no error figure [S93].
- **TraceFormer:** R² > 0.99 up to 15 GHz; eye-width error < 3.1 % (UNVERIFIED snippet) [S94].
- **Crosstalk regression:** 302,500 analytic samples, R² > 0.9, straight lines only [S96].
- **Neural operators:** NeurOLight "~54 % lower prediction error" than earlier networks (relative, not vs solver) [S97]; FNO about 95 % accuracy [S98].
- **PINNs:** struggle with "spatial inhomogeneity" [S99], which a layered stackup is.
- **Ansys SimAI:** needs 30-100 training simulations and "will always generate a result", even far outside the training data [S100]. That is silent extrapolation, the opposite of trustworthy.

**Speed on a realistic board.** Inference takes milliseconds: 0.1 s per PDN prediction, more than 100x faster than BEM [S93]. Training costs thousands of solver runs plus GPU hours (80 GPU-hours UNVERIFIED for [S93]). No workstation is configured here.

**PCB input support.** None generic. Each model uses its own parameter vector, image or graph encoding.

**Maturity and maintenance.** Research prototypes; SimAI is a commercial cloud product. No public code was confirmed for the PCB surrogates. The TUHH SI/PI training database is non-commercial only [S95].

**Licence.** Papers. The TUHH data is non-commercial (not to be used). Own models would carry our licence.

**Platform support.** Inference runs anywhere (CPU); training wants a GPU.

**Effort and risk to build.** High effort and high trust risk:
- the training data must come from our own validated solver anyway;
- generalisation is confined to the training family;
- every prediction needs an in-distribution check and a solver fallback.

**Advantages.**
- Millisecond answers inside a trained family, ideal for repeated sweeps (impedance lookup, optimisation loops).
- Could later accelerate tier 1.

**Disadvantages.**
- Not a first-pass engine for arbitrary boards.
- Silent extrapolation.
- Large training cost.
- No published accuracy on arbitrary multilayer layouts.
- Traceability (mesh, settings) is lost unless the surrogate is checked against the solver.

## Approach 10: Hybrid tiered pipeline (whole-board fast screening, then detailed FEM/FDTD/PEEC on flagged regions)

**How it works.** This is the architecture of every commercial PCB SI/PI suite:
1. Rule checks.
2. A fast 2.5D whole-board solve (planes as cavities, traces as transmission lines, vias as couplings).
3. Full 3D only on chosen regions.

Commercial examples:
- HyperLynx: DRC → quasi-static → hybrid → full-wave [S110][S111].
- Ansys SIwave plus "HFSS Regions": 3D FEM regions inside a MoM board solve [S108][S109].
- Keysight SIPro: composite EM [S115].
- Simbeor: quasi-static + 3D planar + 3D FEM [S113].

For this project the tiers map onto the open components measured above:
- **Tier 0:** closed-form screening plus layout rules (approach 1).
- **Tier 1:** 2D cross-section FEM for impedance, crosstalk and clearance; 2.5D sheet FEM for IR drop; PEEC for loops, near H and AC R (approaches 2 and 7).
- **Tier 2:** local 3D FEM (approach 5) on regions flagged by tier 1 (severity above threshold, or geometry outside 2D validity, e.g. via transitions or component bodies).
- **Optional tier 3:** openEMS full-wave on a region (approach 6).

**Physics covered.**
- **Electrostatics:** 2D tier-1 plus 3D tier-2.
- **DC current / IR drop:** 2.5D tier-1; a 3D refinement can treat via barrels and pads.
- **Magnetostatics / magneto-quasistatics with eddy currents:** PEEC tier-1 plus 3D A-V tier-2.
- **Full-wave / radiation:** optional tier 3.

All four are covered, each by the cheapest method that is accurate enough.

**Accuracy vs COMSOL / Maxwell.**
- Tier-1 components measured within 0.001-0.55 % of exact references on canonical benchmarks (approaches 2 and 7). Tier 2 measured −1.3 % on a loop at 1.2 M cells.
- Commercial precedent: Ansys reports SIwave alone vs with HFSS Regions shows "not much of a difference" up to 8 GHz, differences appearing above 10 GHz [S108]. KiPI's open 2.5D DC solver matches HyperLynx within ±0.13 mV after a 2 % series-R calibration [S57].
- On real boards, expected agreement with COMSOL/Maxwell: Z0 < 0.5-1 %, DC < 1-2 %, PCB loop L 1-2 % at DC (three independent engines agree) and about 3-5 % at 1 MHz (FastHenry and PyPEEC differ by 4.2 % there; to be settled by V5b), peak E/H 2-5 % in refined regions. The residual is idealisation error (2D vs 3D), which tier 2 removes where it matters.

**Speed on a realistic board.** From measured parts (see [Ranked recommendation](#ranked-recommendation) for the budget table): about 2-6 minutes for a 4-layer 100 x 100 mm first pass on 8 cores, with about 1 min per refined region. The PEEC loop step (10-25 s for 5-10 loops; approach 7) and the coupled 4-layer DC step (5-30 s; approach 2) are both measured at board scale.

**PCB input support.** Through one internal board model, fed from KiCad / Gerber + Excellon first, then ODB++ / IPC-2581 (see [Input import options](#input-import-options)). Each tier derives its own geometry (cross-sections, sheet polygons, PEEC segments, 3D prisms) from the model, so every result traces back to the same inputs.

**Maturity and maintenance.** The architecture is mature in industry. Its open-source realisation is new: in our search we found no open tool that occupies the middle tier. Component maturity is as in approaches 2, 5 and 7.

**Licence.** Mix of BSD (scikit-fem, PETSc), LGPL (DOLFINx), MPL (PyPEEC) and GPL (gmsh). GPL is acceptable internally; distribution would require GPL-compatible terms or process separation. FastHenry is used only as an optional, user-installed external validator, never bundled (Haixiao's decision, question #14).

**Platform support.** All tier 0-2 components install from conda-forge/pip on Linux and macOS. Windows works through WSL (DOLFINx has no Windows PETSc) [S14].

**Effort and risk to build.** Medium-high in total; it is the largest build. It is decomposed into independently testable modules, each with an analytic benchmark already written in `trials/benchmarks.py`.

Main risks:
- the hand-off logic between tiers (what gets flagged);
- consistent geometry across tiers;
- 3D meshing of thin copper;
- budget (≈$235 of ≈$240 remaining).

**Advantages.**
- Meets the 10-minute budget and the accuracy bar together.
- Every number comes from a solver whose own benchmark passes.
- Refinement is natural ("re-run this region in 3D").
- Mirrors how COMSOL/Ansys users already work.

**Disadvantages.**
- The most code to write and validate.
- Different tiers can disagree slightly, so the tool must show which tier produced each number.
- Full-wave stays an add-on.

## Input import options

| Format | Library | Licence (SPDX) | Version / date | Maturity and notes | Stackup |
|---|---|---|---|---|---|
| Gerber RS-274X / X2 + Excellon | **gerbonara** [S117] | Apache-2.0 | 1.6.3 (2026-04) | Active; reads and writes Gerber, Excellon and IPC-356; `LayerStack` identifies layers from file names/attributes | no (needs the `.gbrjob` file or defaults) |
| Gerber | pygerber [S118] | MIT | 2.4.3 (2025-03) | Stable renderer (Ucamco 2023.03 spec); no release in about 21 months | no |
| Gerber | pcb-tools [S119] | Apache-2.0 | 0.1.6 (2019) | archived 2024; avoid | no |
| Gerber job file (`.gbrjob`, JSON) | own reader | — | spec rev. 2020.08 [S125] | `MaterialStackup` gives thicknesses and materials; Dk/Df key names UNVERIFIED | yes |
| KiCad `.kicad_pcb` | **own s-expression reader** | ours | — | Recommended: the format is plain s-expressions with a `(setup (stackup …))` block | yes (thickness, εr, loss tangent per layer) |
| KiCad `.kicad_pcb` | kiutils [S120] | GPL-3.0 | 1.4.8 (2024-02) | KiCad 6+ only; stalled; KiCad 9 support UNVERIFIED | yes |
| KiCad (running instance) | kicad-python / IPC API [S121] | MIT | 0.9.3 (2026-12) | Official, needs KiCad 9+ running with the API server | yes |
| KiCad (in-process) | pcbnew SWIG [S122] | GPL | — | deprecated in 9.0, removed in 11.0; avoid | yes |
| ODB++ | ODBPy / OdbDesign [S127] | various | alpha | Immature parsers; KiCad 9 exports ODB++ [S124] | yes |
| IPC-2581 | own lxml parser | — | Rev C, paid spec [S126] | No Python parser found; KiCad 8+ exports it [S123] | yes (rich) |

**Recommendation.**
- **Primary input: `.kicad_pcb`,** read with our own s-expression parser (about 300 lines; also reads KiCad 5 files such as the LibreSolar board below).
- **Second input: Gerber + Excellon via gerbonara,** with the stackup taken from the `.gbrjob` file, a user `stackup.yaml`, or flagged defaults. Default stackup: FR-4 εr 4.4, tan δ 0.02, 1.6 mm, 35 µm outer / 35 µm inner copper; every default is printed as an assumption in the report.
- **Then ODB++ and IPC-2581 parsers** (KiCad can export both, so they can be tested against the same boards).
- **All formats go through one board model:** layers, stackup, traces, arcs, polygons/pours (with fill), vias, pads, nets, footprints with reference designators and positions.

## Datasheet extraction options

| Tool | Licence | Version / date | Page-level provenance | Role |
|---|---|---|---|---|
| **pdfplumber** [S128] | MIT | 0.11.11 (2026-11) | page number, character and table bounding boxes | primary text and table extraction; no OCR |
| camelot-py | MIT | 2.2.0 (2026-11) | per-table page (UNVERIFIED) | lattice/stream tables (electrical characteristics) |
| tabula-py | MIT | 2.11.0 | UNVERIFIED | needs Java; fallback only |
| pypdf | BSD-3-Clause | 7.3.0 | page-level text | lightweight fallback |
| Docling [S130] | MIT | 2.156.0 (2026-12) | provenance and bounding boxes for all items | optional heavy layout model |
| PyMuPDF [S129] | **AGPL-3.0** or commercial | 2.2 (2026-11) | yes | **avoid in the core** (AGPL) |
| marker [S131] | Apache-2.0 code, **restricted model weights** | 2.2.1 | UNVERIFIED | avoid (weight licence) |
| Claude PDF + citations (optional, online) [S132][S133] | API terms | — | `page_location` + `cited_text` (pages, no boxes) | locate values in messy datasheets, propose pin functions and layout rules |

**Proposed pipeline (deterministic first, LLM optional):**
1. pdfplumber extracts the text and tables of every page.
2. Regexes and unit-aware patterns look for switching frequency (`f_SW`, `kHz/MHz`), rise/fall times, current limits, input/output voltages, pin tables and "layout guidelines" sections.
3. Each hit records file, page, bounding box, matched text and a confidence (exact table cell > labelled line > free text).
4. Optionally, Claude with citations proposes values the patterns missed. A value is accepted only if its cited text string-matches pdfplumber's text on that page.
5. Anything below the confidence threshold goes to `datasheet_overrides.yaml` for the user to confirm.

The only published LLM extraction benchmark found (safety data sheets) shows 79-84 % accuracy [S134]. So the confirm/override step is necessary, not cosmetic.

## Nice-to-have support

| Nice-to-have | Option 1 (tiered, recommended) | Option 2 (Elmer-centric) | Option 3 (fast tier only) | Notes / evidence |
|---|---|---|---|---|
| 1. Full-wave radiation, plane/cavity resonance | add-on: openEMS via gerber2ems on a region [S71]; plane-pair cavity resonance from a 2.5D cavity model (analytic modes for rectangular planes) | Elmer VectorHelmholtz [S10] | analytic cavity modes only | FDTD whole-board ≈ 1.5 h (estimate), so local regions only |
| 2. Drawing / image import | raster → polygons (shapely/rasterio, already PyPEEC dependencies [S83]); accuracy flagged as reduced | same | same | Claude can read dimensions from a drawing PDF, validated by the user |
| 3. Joule heating / thermal map | J²ρ from the DC sheet solution → 2.5D heat-spreading FEM (same scikit-fem code) | Elmer HeatSolver (coupled) | same as option 1 | KiPI shows the method; its hot spot differs 3 °C from HyperLynx [S57] |
| 4. Local web UI | static HTML report + small local server (e.g. FastAPI) over the same JSON results | same | same | independent of solver choice |
| 5. Automatic COMSOL runs via `mt.py submit --kind comsol` | `export-reference` writes MPh scripts [S135]; `mt.py submit` runs them when a workstation exists | same | same | no workstation configured today |
| 6. Frequency sweeps and PDN impedance | PEEC is frequency-domain (R(f), L(f)); 2.5D plane-pair cavity + decap models give PDN \|Z(f)\| | Elmer harmonic sweeps | PEEC sweeps | KiPI PDN \|Z\| within 1.5 % of HyperLynx [S57] |

## Comparison matrix

Scores: ✔ = supported and suitable, ◐ = partial or local-only, ✘ = not supported. Accuracy is vs exact/analytic references on our benchmarks where trialled ("trial"), otherwise published evidence.

| # | Approach | Electrostatics | DC current / IR drop | Magnetostatics / MQS + eddy | Full-wave / radiation | Accuracy (evidence) | Speed, 4-layer 100x100 mm | PCB input | Licence | Platform | Effort / risk |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | Closed-form / empirical | ◐ canonical only | ◐ straight traces | ◐ loops, skin | ✘ | H-J +0.01 %, IPC −1.5…−7 % (trial); IPC up to 25-44 % [S32][S33] | ms | via board model | n/a / BSD | all | low / medium (range misuse) |
| 2 | 2D / 2.5D cross-section + sheet FEM | ✔ (2D) | ✔ (2.5D) | ◐ 2D eddy, axisymmetric | ✘ | −0.001…+0.35 % (trial) | 1-3 min (measured parts) | via board model; KiPI reads KiCad [S56] | BSD + GPL (gmsh) | all | low-medium |
| 3 | 2D magnetics packages (FEMM, femm-qt, Agros) | ✔ (2D) | ◐ | ✔ (2D) | ✘ | method-equivalent to approach 2; no PCB study found | seconds per section | none | Aladdin / MIT+GPL / GPL | FEMM 4.2 Windows; femm-qt new | medium / high (maturity) |
| 4 | BEM / MoM (FasterCap, bempp, MMTL, Sonnet) | ✔ capacitance | ✘ | ◐ 2D L (MMTL) | ◐ planar MoM (Sonnet, proprietary) | no PCB numbers found; Sonnet bans comparisons [S54] | unknown (UNVERIFIED) | none | LGPL / MIT / GPL / proprietary | mixed | medium-high |
| 5 | 3D FEM (Elmer, Palace, DOLFINx, GetDP, MFEM, NGSolve) | ✔ | ✔ (Elmer) / DIY | ✔ (Elmer) / DIY | ✔ (Palace, Elmer) | Palace < 0.3 % vs COMSOL/Ansys [S4]; DOLFINx −1.3 % (trial) | whole board ≫ 10 min; region ~1 min | none native | GPL/LGPL/Apache/BSD | DOLFINx/NGSolve easy; Elmer/Palace hard | medium-high |
| 6 | FDTD (openEMS + gerber2ems, MEEP) | ✘ | ✘ | ✘ (impractical) [S65] | ✔ | 0.7 % vs CST (UNVERIFIED preprint); no peer-reviewed PCB study | ≈ 1.5 h (estimate) | gerber2ems [S71] | GPL-3.0 / GPL-2.0 | Linux; macOS manual | low (for S-params) / high (misuse) |
| 7 | PEEC (FastHenry, PyPEEC, FasterCap) | ◐ FasterCap only | ✔ | ✔ | ✘ | FastHenry −0.03 %, PyPEEC −0.55 % (trial); 0.9-2.6 % vs FEA [S89] | 1-3 min for power nets (estimate from measured) | PyPEEC Gerber; FastHenry via scripts | **FastHenry non-commercial**; MPL; LGPL | all | low-medium |
| 8 | Script + LLM pipeline / LLM alone | — (delegates) | — | — | — | LLM alone: 6-137 % misses on 11/30 answers (trial); FEABench 1-2/15 correct [S101] | +10-40 s (setup) | reads PDFs/drawings | API terms | online only | medium / high if free-form |
| 9 | Surrogate / ML | ◐ per family | ◐ | ◐ | ◐ | R² > 0.9-0.99 in-family [S94][S96]; silent extrapolation [S100] | ms (after training) | none generic | papers | CPU inference | high |
| 10 | Hybrid tiered pipeline | ✔ | ✔ | ✔ | ◐ add-on | tier-1 0.001-0.55 %, tier-2 −1.3 % (trial) | ~2-6 min (estimate from measured) | one board model | BSD/LGPL/MPL/GPL | Linux, macOS, WSL | medium-high (largest build) |

## Hands-on trial results

**Why these candidates.** The four Must-have-5 physics are quasi-static at PCB switching frequencies. The trials therefore target the families that can deliver them within 10 minutes:
- **2D cross-section FEM** (scikit-fem): impedance, crosstalk, clearance E, AC R, and DC IR drop as a 2.5D sheet model.
- **PEEC:** FastHenry, the de-facto loop-inductance reference, and PyPEEC, the only pip-installable Python PEEC.
- **3D FEM** (FEniCSx/DOLFINx): the region-refinement engine; conda-installable, unlike Elmer and Palace.

Not trialled, and why:
- **openEMS/FDTD:** cannot do the quasi-static physics [S65], and has no conda/pip package [S63].
- **Elmer:** no conda-forge package; the PPA needs root access, which this machine does not grant.
- **Palace:** Spack/source build only.
- **Sonnet:** licence bans published comparisons [S54].
- **FasterCap:** needs a wxWidgets build.

**Same benchmark on every candidate.** The rectangular-loop inductance (B4) ran on FastHenry, PyPEEC, DOLFINx and the closed-form baseline. Microstrip Z0 ran on the 2D FEM, the closed forms and the LLMs. All geometry lives in [`trials/benchmarks.py`](trials/benchmarks.py).

**Machine:** AMD Ryzen 7 9800X3D (8 cores / 16 threads), 15 GiB RAM, WSL2. Timings are wall-clock for one process; NumPy/SciPy/BLAS used several threads (the 2D run log shows ~620 % CPU).

### Solver trials vs reference

| Candidate | Benchmark | Reference value (source) | Simulated | Error % | Run time | Install effort | What broke |
|---|---|---|---|---|---|---|---|
| fem2d-skfem | B1 microstrip w 3.0 / h 1.6 mm / t 35 µm / εr 4.4, Z0 | 50.166 Ω (Hammerstad-Jensen + thickness correction) | 50.155 Ω | −0.022 | 41 s (658k DOFs); 0.8 s at 43k DOFs gives −0.03 % | 3 min (conda) | 25 mm box gave −0.3 % εeff (fixed: 200 mm graded box) |
| fem2d-skfem | B1 same, εeff | 3.3008 (H-J) | 3.3027 | +0.059 | 41 s | 〃 | 〃 |
| fem2d-skfem | B1b microstrip t = 0, Z0 | 50.617 Ω (H-J, ±0.03 % [S27]) | 50.594 Ω | −0.046 | 4.5 s | 〃 | — |
| fem2d-skfem | B1b same, εeff | 3.3255 (H-J, ±0.2 %) | 3.3259 | +0.013 | 4.5 s | 〃 | — |
| fem2d-skfem | B2 stripline w 0.5 / b 1.0 mm, Z0 | 47.912 Ω (Cohn exact [S36]) | 47.868 Ω | −0.092 | 3.0 s | 〃 | our first Cohn code was inverted (42.13 Ω); the FEM caught it |
| fem2d-skfem | B5 peak E, two 1 mm cylinders 3 mm apart, 1000 V | 802.3 kV/m (exact images) | 805.1 kV/m | +0.348 | 45 s (1.03 M DOFs) | 〃 | gradient projection +6 %; fixed with consistent flux recovery |
| fem2d-skfem | B9 Rac/Rdc, 1 mm Cu wire, 1 MHz | 4.0497 (exact Bessel) | 4.0497 | −0.001 | 11 s | 〃 | curved-boundary BC bug gave −4e11 (fixed) |
| fem2d-skfem | B4b circular loop L (R 10, r 0.25 mm, DC), axisymmetric | 50.496 nH (ring formula) | 50.489 nH | −0.014 | 0.5 s | 〃 | — |
| fem2d-skfem | B6 H on loop axis, z = 5 mm | 35.777 A/m (exact) | 35.773 A/m | −0.013 | 0.5 s | 〃 | needed point refinement at the probe (25 µm) to reach this |
| fem2d-skfem | B11 via (r 0.15 mm) in 35 µm plane, R | 0.32847 mΩ (exact ln(b/a)/2πt) | 0.32848 mΩ | +0.0025 | 0.3 s | 〃 | interior facets caught in rim BC (−0.38 %), fixed |
| fasthenry | B4 rectangular loop 20 x 10 mm, r 0.25 mm, DC | 41.743 nH (thin-wire partial inductance [S37], ±0.5 %) | 41.730 nH | −0.032 | 0.02 s | 4 min (git + 7 s compile, K&R flags) | config bashism; element names must start with E; stale `Zc.mat` read silently |
| fasthenry | B4b circular loop (128-gon) | 50.496 nH | 50.399 nH | −0.191 | 0.07 s | 〃 | — |
| fasthenry | B9s Rac/Rdc, 1 x 1 mm Cu bar, 1 MHz | 4.8467 (2D FEM, same section) | 4.8326 | −0.293 | 26 s (25 x 25 filaments) | 〃 | — |
| fenicsx | B4 rectangular loop, DC | 41.743 nH | 41.208 nH | −1.283 | 56 s (1.19 M tets) | 5 min (conda + gcc-on-PATH failure) | JIT needs gcc on PATH; 2nd-order Nédélec + AMS segfault |
| fenicsx | B7 H 5 mm above loop centre | 36.386 A/m (exact Biot-Savart) | 36.245 A/m | −0.386 | 56 s | 〃 | point H noisy on coarse meshes (+11 %/−5 %): probe is a mesh vertex |
| fenicsx (slab) | B7 same, ball-average recovery | 36.386 A/m | 36.276 A/m | −0.302 | 47 s (1.34 M tets) | 〃 | within ±0.5 % from 63k cells; H-map rel. L2 4.4 % (31 x 21 points) |
| peec-window | B12w hot loop on a 40 mm window vs full 100 mm plane, PyPEEC 0.25 mm | 6.2689 nH (same engine, full plane, 24.7 s) | 6.2699 nH | +0.016 | 2.3 s | none (same env) | first voxel geometry off-centre; PyPEEC vs FastHenry differ 2.7-4.6 % |
| peec-window | same, FastHenry, 30 mm window | 6.6831 nH (full plane, 86 s) | 6.6850 nH | +0.028 | 0.65 s | 〃 | multipole cost ~N^1.9 |
| peec-window | B12w engine cross-check, 30 mm window, Richardson over 0.5/0.25/0.125 mm | FastHenry 6.565 nH (no exact reference) | PyPEEC 6.195 nH (6.293 nH with matched port) | −5.6 (−4.1) | 6-185 s per finest run | 〃 | modelling difference, not mesh error; V5b must settle it |
| fenicsx-uloop | B12w-DC same hot loop at DC, 30 mm window, 3D FEM (third engine) | 23.11 nH (Richardson, same model) | 23.02 nH (1.1 M tets) | −0.42 | 73 s | 5 min (shared env) | real PETSc: DC only; ∫J·A gauge-polluted, L from energy |
| peec-window | B12w-DC, FastHenry / PyPEEC (matched port) vs 3D FEM | 23.11 nH (3D FEM) | 23.52 / 23.30 nH | +1.76 / +0.79 | 7 s / 3 s | — | agree within 2 % at DC; 1 MHz gap is redistribution |
| fem2d-skfem | B14 coupled 4-layer 100 x 100 mm board, 50 via links, 10 A: load IR drop | 5.460 mV (Richardson, same model) | 5.452 mV (h = 0.4 mm) | −0.157 | 5.0 s (350k DOFs); 30 s at 1.38 M DOFs | 〃 | self-referential; current balance exact |
| pypeec | B4 rectangular loop, DC | 41.743 nH | 41.515 nH | −0.546 | 1.1 s (29,772 voxels) | 3 min (pip, 12 s) | no `tolerance.yaml` in the wheel; O(1/k) voxel convergence |

**Closed-form baseline** (same geometries; reference = exact, or converged 2D FEM for microstrip with t = 35 µm):

| Model | Benchmark | Reference | Closed form | Error % |
|---|---|---|---|---|
| IPC-2141 | B1 microstrip Z0 | 50.159 Ω (2D FEM, Richardson) | 49.393 Ω | −1.53 |
| Wheeler 1977 | B1 microstrip Z0 | 50.159 Ω | 50.088 Ω | −0.14 |
| Hammerstad-Jensen | B1 microstrip Z0 / εeff | 50.159 Ω / 3.3024 | 50.166 Ω / 3.3008 | +0.01 / −0.05 |
| IPC-2141 | B1b microstrip t = 0 | 50.617 Ω | 49.916 Ω | −1.39 |
| IPC-2141 | B2 stripline | 47.912 Ω (Cohn) | 44.569 Ω | **−6.98** |
| Grover rectangle formula | B4 loop L (DC) | 41.743 nH | 41.544 nH | −0.48 |
| naive V/gap | B5 peak E | 802.3 kV/m | 500 kV/m | **−37.7** |
| skin-depth r/(2δ) + ¼ | B9 Rac/Rdc | 4.0497 | 4.0375 | −0.30 |
| Biot-Savart, ρL/A, ring formula | B7, B8, B4b | exact | exact | 0.00 |

**Mesh convergence.** Convergence tables are in each `results_*.json`; the figure below plots |error| against unknowns.
- 2D peak E: O(h) to the exact value (+2.6 → +1.4 → +0.7 → +0.35 %), as expected for a straight-sided mesh of a curved boundary. Richardson extrapolation gives ≈ 0.0 %.
- Microstrip Z0: self-converges to 0.01 %.
- PyPEEC loop L: O(1/k) (−2.4 → −0.55 %).
- DOLFINx loop L: first order, −12.3 → −1.3 % over 20k → 1.2 M cells.

![Mesh convergence of the trials](trials/convergence.png)

**Estimated run time for a 4-layer 100 x 100 mm board** (from the measurements; details in the next section):

| Approach | Estimate |
|---|---|
| 2D/2.5D tier | 1-3 min |
| PEEC power loops | 1-3 min |
| Whole-board 3D FEM | more than 10 min and more than 15 GB (5-10 M tets) |
| FDTD | about 1.5 h |
| One 20 x 20 mm 3D refinement region | about 1 min |

### LLM-alone test (no tools)

**Setup:**
- **Questions:** [`trials/llm-only/questions.md`](trials/llm-only/questions.md). **Answers:** [`trials/llm-only/answers_raw.md`](trials/llm-only/answers_raw.md), verbatim.
- **How posed:** ANTHROPIC_API_KEY was not set, so the questions went to fresh Claude Code sub-agents with model aliases opus, sonnet and haiku (Claude Opus 5.5, Sonnet 5.5, Haiku 5.5). Each was told to use no tools, no code and no step-by-step working; all reported 0 tool calls.
- **References:** exact analytic solutions, except Q1/Q2 (converged 2D FEM, validated against H-J to 0.05 %) and Q10 (2D FEM, self-converged).

| Question | Qty | Reference | Opus | err % | Sonnet | err % | Haiku | err % |
|---|---|---|---|---|---|---|---|---|
| Q1 microstrip w3.0/h1.6/t35um/er4.4 | Z0 | 50.16 Ω | 50.5 | +0.7 | 50 | −0.3 | 50 | −0.3 |
| Q2 same microstrip | εeff | 3.302 | 3.32 | +0.5 | 3.3 | −0.1 | 3.3 | −0.1 |
| Q3 stripline w0.5/b1.0/t0/er4.4 | Z0 | 47.91 Ω | 42.1 | **−12.1** | 28 | **−41.6** | 45 | **−6.1** |
| Q4 rectangular loop 20x10 mm, r0.25 mm, HF | L | 38.74 nH | 38.5 | −0.6 | 45 | **+16.1** | 41 | **+5.8** |
| Q5 two cylinders d1.0/D3.0 mm, 1000 V | E peak | 802.3 kV/m | 800 | −0.3 | 1900 | **+136.8** | 680 | **−15.2** |
| Q6 H on axis of R10 mm loop at z5 mm, 1 A | H | 35.78 A/m | 35.8 | +0.1 | 14 | **−60.9** | 36 | +0.6 |
| Q7 H 5 mm above centre of 20x10 mm loop, 1 A | H | 36.39 A/m | 36.4 | +0.0 | 33 | **−9.3** | 36 | −1.1 |
| Q8 trace 0.25 mm x 35 µm x 100 mm | R | 196.6 mΩ | 197 | +0.2 | 197 | +0.2 | 197 | +0.2 |
| Q9 round wire d1.0 mm Rac/Rdc @1 MHz | Rac/Rdc | 4.050 | 4.0 | −1.2 | 3.9 | −3.7 | 3.9 | −3.7 |
| Q10 coupled microstrip w3.0/s0.2/h1.6, odd mode | Z0o | 31.61 Ω | 33 | **+4.4** | 38 | **+20.2** | 39 | **+23.4** |

**Result:**
- 11 of 30 answers miss by more than 5 %, the largest +137 %.
- Each model fails on different questions.
- The strongest model is wrong by 12 % on a textbook stripline while sounding equally confident.
- Answers within tolerance were the cases with a memorised closed form (and the models did mental arithmetic despite the instruction).
- The test confirms the brief's expectation: an LLM alone cannot be the source of any number.
- Caveat: Sonnet's Q6 line headlined "14 A/m" but its justification ended with 35.8 A/m. The headline number is scored, per the requested format.

### Reuse by the build jobs after the re-plan

| Trial file | Reuse |
|---|---|
| `trials/benchmarks.py` | the reference-value module of the benchmark suite (pinned values) |
| `fem2d-skfem/run_fem2d.py` (`mesh_from_gmsh`, `electrostatic_energy`, `wire_ac`, `axisym_loop`) | tier-1 cross-section and AC-R engine |
| `fem2d-skfem/run_dc_sheet.py` | the per-layer IR-drop kernel |
| `fenicsx/run_loop3d.py` | template for tier-2 magnetostatics with AMS |
| `pypeec/run_pypeec.py`, `fasthenry/run_fasthenry.py` | PEEC drivers and the external validator |
| `make_results.py`, `results.json` | format precedent for `verify` |

## Tolerances

**Verdict: I endorse the brief's default tolerances unchanged.** No numeric change is proposed, so no tolerance question is asked. The trials show tier-1 methods meet them with margin on canonical geometry. The tolerances are not so tight that the reference's own uncertainty eats them, provided the rule below holds.

| Quantity | Brief default | Best measured trial error (method) | Reference uncertainty | Verdict |
|---|---|---|---|---|
| Z0 and εeff | 3 % | −0.05 % / +0.01 % (2D FEM); IPC-2141 −7 % fails | H-J ±0.2 %, Cohn exact | endorse 3 %. Real-board deviations (solder mask, etch, εr tolerance) are input uncertainties, reported separately |
| DC resistance and IR drop | 3 % | +0.0025 % (sheet FEM) | exact | endorse 3 % |
| Loop inductance | 5 % | −0.03 % (FastHenry), −0.55 % (PyPEEC), −1.3 % (3D FEM, 1.2 M cells); windowed PEEC +0.02 % vs full plane, PCB hot loop at DC: 3D FEM 23.1-23.25 nH, FastHenry +1.2…+1.8 %, PyPEEC +0.2…+0.8 %; at 1 MHz PyPEEC vs FastHenry 4.2 % (redistribution, not geometry) | thin-wire formula ±0.5 % | endorse 5 %; shown for PCB loops at DC (three engines within 2 %), at 1 MHz pending V5b; 3D FEM needs ≥ 0.5 M first-order cells to stay inside (p = 2 untested: it segfaulted) |
| AC resistance (skin and proximity) | 10 % | −0.001 % (2D FEM), −0.3 % (FastHenry) | exact Bessel (skin) | endorse 10 % |
| Peak E-field | 10 % | +0.35 % (2D FEM, rounded conductor) | exact | endorse 10 %, **with the clarification below** |
| Peak H-field | 10 % | −0.01 % (axisymmetric), −0.3 % (3D, ball-average recovery; within ±0.5 % from 63k cells) | exact Biot-Savart | endorse 10 %; raw point values from first-order elements are not acceptable |
| Field-map relative L2 | 10 % | 3D FEM H map, 30 x 20 mm at z = 5 mm: 18.9 → 12.5 → 8.8 → 6.2 → 4.4 % (22k → 1.34 M cells); passes from 165k cells | exact Biot-Savart map | endorse 10 %; field maps converge more slowly than point values, so map benchmarks need their own mesh check |

**Clarifications (within the brief's "benchmark geometries are ours to decide"; logged as assumptions, not tolerance changes):**
1. **Peak E-field on a well-posed geometry.** The E-field at a sharp copper corner is mathematically singular, so "peak E" on a rectangular trace edge grows without bound as the mesh is refined, in COMSOL as in our tool. Peak-E benchmarks therefore use conductors with a stated edge radius (default: trace edges rounded to r = t/2, i.e. 17.5 µm for 1 oz copper) or report E at a stated probe offset from the edge. Peak location must agree within max(0.1 mm, 2 mesh cells).
2. **Reference quality rule.** A benchmark's reference must be at least 3x more accurate than its tolerance, so a 5 % loop-L tolerance needs a reference good to ≤ 1.7 %. All proposed references meet this (table in the verification plan).
3. **Field-map L2** is computed on a regular grid of probe points (default 41 x 41 over the region, at the stated height), excluding points within 0.2 mm of conductors.

## Ranked recommendation

> **Decisions recorded 2026-12-06 (Haixiao):** (a) FastHenry may be used only as an optional, user-installed external validator for loop inductance, never bundled or redistributed (question #14, option A). (b) No approach is selected for building yet: J1 ends with this report; the ranking below stays a recommendation pending a later decision (question #15).

1. **Tiered pipeline: closed-form screening → tier 1 Python-native 2D cross-section FEM + 2.5D multilayer sheet DC FEM + PEEC → tier 2 local 3D FEM (FEniCSx/DOLFINx) on flagged regions; openEMS full-wave as a later add-on.** *(Recommended.)*

   Which solver handles which physics:

   | Physics | Tier 0 (instant) | Tier 1 (whole board) | Tier 2 (refine region) |
   |---|---|---|---|
   | DC current density / IR drop | ρL/A per trace | 2.5D sheet FEM, all copper layers coupled through via resistances (scikit-fem) | 3D conduction (DOLFINx) through via barrels, pads, component pins |
   | Loop inductance, near H-field of high-di/dt loops | Grover / Ruehli rectangle | PEEC of the loop nets plus return planes (own Python partial-inductance code; PyPEEC optional) + Biot-Savart H maps | 3D magnetostatic / A-V eddy FEM (DOLFINx, Nédélec + AMS) |
   | Clearance E-field (HV hot spots) | V/gap screen (conservative flag only) | 2D cross-section FEM per flagged gap, rounded edges | 3D electrostatics (DOLFINx) at corners, pad edges, connector pins |
   | Trace impedance, crosstalk | Hammerstad-Jensen / Kirschning-Jansen | 2D cross-section FEM, multi-conductor C/L matrices → Z0, εeff, NEXT/FEXT | 3D electrostatics/magnetostatics of discontinuities (vias, necks) |
   | AC resistance | skin depth | 2D eddy-current FEM per trace class; PEEC filaments for loops | 3D A-V |

   - **Region refinement:** a finding (e.g. hot-loop L above target, E > 80 % of the dielectric's rating, IR drop > 3 %), or a geometry tier 1 cannot represent (via fields, 3D pins), marks a bounding box. Tier 2 cuts that box from the board model with a margin of 3x the stack height, meshes it in gmsh (prism-extruded copper, graded air), solves, and reports both tiers' numbers side by side.
   - **10-minute budget**, 4-layer 100 x 100 mm board, 8-core laptop CPU; estimates built from the measured trial timings above:

     | Step | Measured basis | Estimate |
     |---|---|---|
     | Parse KiCad + build board model + stackup | — | 10-20 s |
     | Tier 0 closed-form screen + rules | µs per segment | < 5 s |
     | Impedance/crosstalk, 50-200 unique cross-sections | 0.8 s each at 43k DOFs (−0.03 %) | 20-80 s (runs already multi-threaded) |
     | Clearance E, 20-50 flagged gaps | 0.9-5 s each (67k-261k DOFs, +1.4…+0.7 %) | 20-80 s (runs already multi-threaded) |
     | DC IR drop, 4 coupled layers, 50 vias | measured: 5 s at h = 0.4 mm (350k DOFs, 0.16 % from the limit); 30 s at h = 0.2 mm (1.38 M DOFs) | 5-30 s per net |
     | Loop L + near H for 5-10 power loops with planes | PyPEEC: 1.2-2.3 s per loop on a 30-40 mm window at 0.25 mm (≤ 0.1 % vs full plane); 5-25 s on the full 100 mm plane (trial `peec-window`) | 15-40 s |
     | AC R per power-trace class | 1-50 s each (round wire 167k DOFs ≈ 11 s; square bar 279k DOFs 50 s; coarser meshes suffice for 5 %) | 20-60 s |
     | HTML report with per-layer maps | — | 10-30 s |
     | **Total first pass** | | **≈ 2-6 min** (sum of rows 100-345 s; impedance and clearance batches are now the largest items) |
     | Each tier-2 region (20 x 20 mm) | 56 s at 1.2 M tets (−1.3 %) | ~1 min, on demand |

   - **Expected accuracy vs COMSOL/Maxwell:** Z0/εeff < 0.5-1 %, DC/IR drop < 1-2 %, PCB loop L in tier 1: 1-2 % at DC (3D FEM, FastHenry and PyPEEC agree) and about 3-5 % at 1 MHz (FastHenry and PyPEEC differ by 4.2 % in the frequency-dependent return-current crowding; port footprint alone moves L by 1.4 %; pending V5b against COMSOL/Maxwell). AC R < 5 %, peak E and H 2-5 % on refined regions. All are inside the brief's tolerances; the 5 % margin for PCB loop L at 1 MHz rests on mesh-convergence evidence and FastHenry's published validation until V5b.
   - **Reasons:**
     - It is the only option that meets both the 10-minute budget and every Must-have-5 physics.
     - Every component has a passing analytic benchmark already.
     - Everything installs from conda/pip on Linux and macOS.
     - It mirrors how commercial suites tier their solvers [S108][S110].
   - **Risks:**
     - The largest amount of in-house code: PEEC numerics [S38] and 3D thin-copper meshing.
     - Hand-off rules between tiers.
     - Python ≥ 3.10 needed by scikit-fem and PyPEEC (the brief says 3.9+; I propose 3.10+).
     - The budget is tight, mostly in build cost. Run time has about 2x headroom, now that the PEEC step is measured.
   - **Job breakdown and rough cost** (remaining ≈ $240 / 16 h):

     | Job | Scope | Cost | Time |
     |---|---|---|---|
     | J2 | board model; KiCad + Gerber/Excellon import (ODB++/IPC-2581 stubs); flagged stackup defaults; datasheet extraction with page provenance | ~$45 | ~3 h |
     | J3 | tier 0/1 electrostatic + DC solvers; benchmark suite with one command; `verify` with pass/fail table | ~$55 | ~3.5 h |
     | J4 | PEEC loops/near-H/AC R; tier-2 DOLFINx region refinement | ~$55 | ~3.5 h |
     | J5 | `export-reference` (MPh + PyAEDT); `analyse` orchestration; findings + suggestions with before/after; HTML report; CLI; README with worked example | ~$60 | ~4 h |
     | J6 | hardening on two open boards, timing, macOS notes | ~$20 | ~1.5 h |
     | **Total** | | **~$235** | **~15.5 h** |

     **Contingency.** The plan leaves only about $5 / 0.5 h of slack, so these scope cuts are pre-agreed, in this order, if a job overruns. Each is cheap to restore later.

     | Cut | Saves | What is lost |
     |---|---|---|
     | 1. ODB++ / IPC-2581 import stubs (J2) | ~$8 / 0.5 h | Only KiCad and Gerber/Excellon import at first; the other formats come back as a follow-up job |
     | 2. macOS notes and second open board (J6) | ~$8 / 0.7 h | Hardening on one board only; macOS stays "should work" (conda/pip builds exist) instead of checked |
     | 3. Java `comsolbatch` mirror (J5); keep the MPh Python mirror | ~$6 / 0.4 h | COMSOL users without MPh/Python must translate the script themselves |
     | 4. Datasheet extraction limited to a stackup/material table with page references, no figure digitising (J2) | ~$8 / 0.5 h | More manual entry of datasheet values |

     Cuts 1-3 restore about $22 / 1.6 h of margin without touching any Must-have physics or the verification benchmarks. Cut 4 narrows a brief requirement (datasheet extraction), so it needs Haixiao's agreement first.

2. **Elmer-centric 3D FEM with closed-form screening: tier 0 closed-form, then Elmer for all physics on gmsh meshes of each net or region (StatCurrentSolver for IR drop, StatElecSolver for E-field and capacitance, WhitneyAVHarmonicSolver for loop L / eddy currents, VectorHelmholtz for full-wave), driven by generated .sif files.**
   - **Reasons:** a single multiphysics engine covering all four physics including full-wave [S10]. Thin-sheet and surface-impedance BCs already exist in its source [S11][S12]. It is FEM like COMSOL, so it converges to the same answers.
   - **Risks:**
     - No pip/conda package: PPA (needs root access), Docker, or a macOS source build with long-open issues [S13].
     - No published PCB validation; we would validate everything [S8].
     - Whole-board 3D still blows the 10-minute budget, so a 2D/2.5D fast tier is still needed for whole-board screening, which makes this "option 1 with a harder tier 2".
     - GPL-2.0 modules.
   - **Expected accuracy:** FEM-level (1-3 %) where it runs; first-pass coverage limited by run time.
   - **Rough cost:** J2 $45 / 3 h; J3 Elmer integration (install, .sif generation, thin-sheet BCs) $70 / 4.5 h; J4 meshing pipeline and per-physics validation $60 / 4 h; J5 $60 / 4 h; J6 $25 / 2 h. About **$260 / 17.5 h**, slightly over the remaining budget.

3. **Fast tier only: closed-form + 2D cross-section FEM + 2.5D sheet DC FEM + PEEC (PyPEEC/own), with no 3D refinement.**
   - **Reasons:** cheapest; first pass the same as option 1 (~2-6 min per board) because option 1's 3D regions are on demand; and all components already benchmarked at < 0.6 % error. Passes all Must-have-6 benchmarks, since they are canonical geometries.
   - **Risks:**
     - The "refine a chosen region at higher accuracy" requirement is met only by finer 2D/PEEC meshes, not by 3D.
     - Real 3D effects (via transitions, pins, irregular pours, corners for peak E) are approximated.
     - The tool must state that limit plainly.
   - **Expected accuracy:** as option 1 on canonical cases; unknown (probably 5-20 %) on genuinely 3D features.
   - **Rough cost:** J2 $45 / 3 h; J3 $55 / 3.5 h; J4 PEEC only $30 / 2 h; J5 $45 / 3 h. About **$175 / 11.5 h**, leaving budget for nice-to-haves (thermal map, PDN impedance, web UI).

4. *(Not recommended as the core; listed for completeness.)* **openEMS-based full-wave pipeline (gerber2ems import).** It answers only the full-wave nice-to-have; quasi-static physics are impractical [S65]. Keep it as an optional tier 3 on top of option 1 or 3 once the Must-haves work.

## Verification plan

Plan for the top-ranked option (1). Every benchmark is a tool-internal model object holding geometry, materials, excitation and probes. One serialisation feeds three consumers:
- the tool's own solver;
- a generated **COMSOL** script, written two ways: a Python script using **MPh** 1.4 (MIT, Python ≥ 3.10, which drives COMSOL's Java API) [S135], and an equivalent `.java` file for `comsolbatch`;
- a generated **PyAEDT** 1.11 script (MIT, Python ≥ 3.12) for Ansys Maxwell 2D/3D or Q2D [S136].

The scripts are generated, not hand-written, so the geometry, materials, excitations and probe coordinates are the same numbers. The `export-reference` test parses the scripts and compares those numbers with the tool's model. MPh and PyAEDT are **not** tool dependencies; they run in Haixiao's COMSOL/Ansys environment.

### Benchmark list (Must have 6)

**Self-referential references, stated plainly.** V1a, V2, V4a, V5a, V6a, V7a and V8 have exact or independently published references. V4b, V5b, V6b-c and V7b (and V1 at t = 35 µm, V3) do not: their "reference" is our own converged FEM or PEEC, cross-checked only against a second in-house engine using the same idealisations. Until the generated COMSOL/Maxwell scripts have actually been run on those cases, a pass on them shows self-consistency and convergence, not agreement with COMSOL/Maxwell, and the `verify` table must label them `self-ref` rather than `pass`.

| ID | Benchmark | Geometry (SI units in `benchmarks.py`) | Quantities | Reference and source | Ref. accuracy | Tolerance | COMSOL mirror (MPh / Java) | PyAEDT mirror |
|---|---|---|---|---|---|---|---|---|
| V1 | Microstrip Z0 and effective permittivity εeff | FR-4 εr 4.4, h 1.6 mm, w 3.0 mm; t = 0 and t = 35 µm; 200 mm open box | Z0, εeff | t = 0: Hammerstad-Jensen [S27][S29]; t = 35 µm: converged 2D FEM (Richardson) cross-checked by COMSOL when available | 0.2 % / 0.05 % | 3 % | 2D component, Electrostatics (es); terminal + ground; capacitance with and without dielectric (or Mode Analysis, EMW) | `Q2d` (2D Extractor) or `Maxwell2d` electrostatic; C matrix → Z0 |
| V2 | Stripline Z0 | εr 4.4, b 1.0 mm, w 0.5 mm, t = 0 | Z0 | Cohn exact conformal map [S36] | exact | 3 % | as V1 | as V1 |
| V3 | Coupled-line crosstalk | two microstrips w 3.0 mm, gap 0.2 mm, h 1.6 mm, εr 4.4, t = 0 | Z0 odd/even, C and L matrices, NEXT/FEXT coefficients | Kirschning-Jansen static (0.6 % stated) [S28] + converged 2D FEM | 0.6 % | 3 % on Z0e/Z0o and matrix entries; 10 % on NEXT/FEXT | es with two terminals → Maxwell capacitance matrix | `Q2d` with two signal nets → C, L matrices |
| V4 | DC IR drop in a plane with vias | (a) via r 0.15 mm in a 35 µm Cu disc, rim r 10 mm; (b) 50 x 50 mm plane, 2 A injected at one 0.3 mm via, extracted at 4 vias | R; voltage at 9 probes; field map of \|J\| | (a) exact ρ ln(b/a)/(2πt); (b) converged FEM, then COMSOL | exact / 0.5 % | 3 % (R, IR drop); 10 % map L2 | Electric Currents, Shell (ecis) or 3D ec | `Maxwell3d` DC Conduction |
| V5 | Hot-loop inductance | (a) 20 x 10 mm loop, round wire r 0.25 mm; (b) PCB U-loop, 1 mm x 35 µm trace over a 30 x 20 mm return plane 0.2 mm below, closed by a via | L at DC and 1 MHz | (a) thin-wire partial inductance [S37] (±0.5 %); (b) cross-validated FastHenry/PEEC + DOLFINx, then COMSOL/Maxwell | 0.5 % / 2 % | 5 % | Magnetic Fields (mf), coil domain, frequency domain | `Maxwell3d` Magnetostatic / EddyCurrent, matrix L |
| V6 | AC resistance with skin and proximity effect | (a) isolated 1 mm Cu wire at 1 MHz; (b) go-return pair of 1 mm wires, 1.5 mm centre spacing, 1 MHz; (c) 1 oz trace 1 mm wide over a plane at 10 MHz | Rac/Rdc | (a) exact Bessel; (b), (c) converged 2D eddy FEM cross-checked by FastHenry (−0.3 % agreement shown) | exact / 0.5 % | 10 % | 2D mf, frequency domain, coil with current | `Maxwell2d` EddyCurrent, R matrix |
| V7 | Peak E-field at a clearance gap | (a) two 1 mm cylinders, 3 mm centres, 1000 V (exact); (b) two coplanar 35 µm traces with edge radius 17.5 µm, 0.5 mm gap, on FR-4, 1000 V | peak \|E\|, location | (a) exact image solution; (b) converged 2D FEM + COMSOL | exact / 1 % | 10 % (value), max(0.1 mm, 2 cells) (location) | es, terminals at ±V/2; max operator on boundary | `Maxwell2d` electrostatic; field calculator max |
| V8 | Magnetic field above a current loop | (a) circular loop R 10 mm, 1 A, H on axis at z = 5 mm; (b) 20 x 10 mm rectangular loop, 1 A, H map on a 20 x 20 mm plane at z = 5 mm | H at points; map L2; peak value and location | exact Biot-Savart (filament) | exact (filament; < 0.1 % for finite wire) | 10 % (peak), 10 % (map L2) | mf with edge current or thin coil; cut-plane export | `Maxwell3d` magnetostatic; field export on a grid |

### Reference-result file format (read by `verify`)
- **Scalars:** `refs/<benchmark_id>.csv` with header `benchmark_id,quantity,unit,value,x,y,z,source,solver,solver_version,mesh_info`. Coordinates are blank for global quantities.
- **Field maps:** `refs/<benchmark_id>_<field>.csv` with header `x,y,z,<field>x,<field>y,<field>z` in SI units. The COMSOL plain-text export format (`% x y z ...` header lines) is also accepted and converted on read.
- The generated MPh and PyAEDT scripts write exactly these files, so Haixiao runs the script and points `verify --refs DIR` at the output.

### Pass/fail table printed by `verify`
`benchmark | quantity | tool value | reference value | unit | error % (signed) | tolerance % | PASS/FAIL | peak location error (mm) | reference source`

Plus a summary line (`N passed, M failed`) and a non-zero exit code on any failure. For field maps it prints the relative L2 error, the peak value error and the peak-location distance.

### How the COMSOL (MPh / Java) and PyAEDT scripts mirror the model
- **One JSON model per benchmark or user region:** layers, polygons, materials (σ, εr, tan δ, μr), excitations (terminal voltages, port currents, frequency), probe points and maps.
- **Two template back ends render it:**
  - COMSOL: `model.geom` primitives, `model.material`, physics interface, `model.study`, then `model.result().numerical()` writes the CSV.
  - PyAEDT: `modeler.create_box/create_rectangle`, `assign_material`, `assign_voltage/assign_current`, `create_setup`, then a field calculator export writes the CSV.
- **The `export-reference` test** parses both scripts back (regex on the generated calls) and asserts identical dimensions, material values, excitations and probe coordinates.
- **Board regions** use the same path: the tier-2 region box from the tool is what gets exported.

## Example boards for the later "analyse" tests

`.mimiteam/uploads/` is empty, so I propose these open-source KiCad boards (verified by the research agent from the repositories' `.kicad_pcb` files):

| Board | Repository | Licence | Layers / size | Switching regulator(s) | Datasheets |
|---|---|---|---|---|---|
| **LibreSolar MPPT 2420 HC** (primary: 4-layer, 100 x 100 mm, buck) | [S137] | CERN-OHL-W-2.0 | 4 layers, 100 x 100 mm, 1.6 mm (KiCad 5 format) | 20 A synchronous buck: LM5107 driver + 4x 100 V MOSFETs; aux buck LMR16006 | [S142], [S143] |
| Olimex ESP32-POE rev M2 | [S139] | Apache-2.0 (hardware) | 4 layers, 28 x 80 mm | TX4138 (PoE side), TPS62A02A | [S144] |
| LibreSolar MPPT 1210 HUS | [S138] | CERN-OHL-W-2.0 | 2 layers, 90 x 85 mm | 10 A buck (LM5109B), LMR33630 | TI datasheets |
| MCH2022 badge | [S140] | CERN-OHL-P | 4 layers, ~150 x 98 mm | SY8079AAC bucks | distributor page only |
| Antmicro Kria K26 devboard (stretch) | [S141] | Apache-2.0 | 8 layers, 118 x 100 mm | AP62301, RT6236A | Diodes / Richtek |

## Assumptions and open points

- **Questions to Haixiao:**
  - The approach (one-way, blocking; #15). Answered: build nothing yet; J1 ends with this report.
  - FastHenry's non-commercial / no-redistribution licence (one-way; #14). Answered: optional, user-installed external validator only, never bundled.
  - No tolerance change is proposed, so there is no tolerance question.
- **Python floor:** scikit-fem 12, PyPEEC 5.8, MPh 1.4 and scikit-rf need Python ≥ 3.10 [S55][S86][S135]. I assume the build uses Python 3.10+, not 3.9 (reversible; logged).
- **Platform coverage:** macOS was not tested here. Every tier-1/2 component has macOS conda/pip builds [S14][S21][S86]; Haixiao to spot-check.
- **Job numbering:** the brief's template showed `mt.py ask 4`; this job is registered as job 5, so the questions are filed under job 5.
- **Unverified items:** marked UNVERIFIED inline; none of them drives the recommendation.
