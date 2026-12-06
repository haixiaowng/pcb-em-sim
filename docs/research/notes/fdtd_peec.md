# FDTD and PEEC families for PCB EM simulation: research notes

Scope: openEMS (+CSXCAD, gerber2ems, pyems, pcbmodelgen), MEEP; FastHenry/FastHenry2/WRCad FastHenry, FastCap/FasterCap, PyPEEC, PEEC method.
Compiled 2026-12-06 from primary pages fetched that day. "UNVERIFIED" = seen only in a search-engine snippet or secondary page, not confirmed in the primary source. "Estimate" = my own arithmetic.

## Headline findings

1. **FDTD is the wrong tool for the quasi-static half of the brief.** The openEMS docs say explicit FDTD "is unsuitable if there's a large mismatch between the signal wavelength and the physical size of the structure, such as a 10 cm circuit board operating at 1 MHz" [7]. MEEP's FAQ says the same for electrostatics, magnetostatics and "lumped circuit models involving resistance, voltage, capacitance" [17]. Use FDTD only for the full-wave nice-to-have (S-parameters, resonance, radiation).
2. **FastHenry's original MIT licence is not open source.** The 1994 MIT notice in the FastFieldSolvers repo grants use "for internal, noncommercial purposes" and says "Any distribution of this program or any part thereof is strictly prohibited without prior written consent of M.I.T." [22]. Some downstream repos call it "MIT-style" [33]; that is wrong. Bundling FastHenry in a redistributable open-source tool is a legal risk; calling a user-installed binary is safer (legal review needed).
3. **PyPEEC (MPL-2.0, pure Python, pip/conda, Linux+macOS) is the most directly usable PEEC code.** It handles DC and AC quasi-magnetostatics including eddy currents, and imports Gerber. But it has "No capacitive effects", "No dielectric domains", and it uses a uniform voxel grid, which fights 35 um copper on a 100 mm board [27].
4. **I found no peer-reviewed openEMS-vs-HFSS/CST PCB validation with % errors.** The best evidence is a preprint (0.7 % resonance difference vs CST, UNVERIFIED) and cross-checks inside a third-party repo [33][37].

---

## 1. openEMS (+ CSXCAD)

- **How it works:**
  - Equivalent-circuit FDTD (EC-FDTD) on a rectilinear, non-uniform Yee mesh; explicit time-marching [Numerical method page, via 10].
  - Supports Cartesian and cylindrical coordinates [1].
  - Engine is "compressed SSE + multi-threading"; `--numThreads` option [10].
  - No GPU engine found in the docs.
  - Geometry, materials and mesh are defined through CSXCAD; Python bindings exist for both.
- **Physics covered:**

  | Physics | Status |
  |---|---|
  | Full-wave | Yes: S-parameters, NF2FF far-field, SAR, waveguide/microstrip/stripline/CPW/coax ports, lumped RLC [1] |
  | Electrostatics | No (only as a low-frequency limit) |
  | DC current / IR drop | No |
  | Magnetostatics / MQS | No |
  | Eddy currents / AC resistance | Only approximately, through finite-σ volumes or the conducting-sheet model, and only at frequencies high enough for FDTD to be affordable |

  - Time step: "to resolve the smallest mesh cell, one must use a small timestep regardless of frequency … Under 100 MHz … the required number of iterations becomes impractically large" [7]. The docs' suggested workaround is to extract circuit parameters "using a higher signal frequency" and reuse them at low frequency [7].
  - FAQ on slow runs: "or consider whether FDTD is the right method for the problem" [8].
- **Thin copper:**
  - PEC sheets: `AddMetal` on a zero-thickness box. Lossy option: `AddConductingSheet`.
  - The docs: "Modeling thin metal sheets is challenging in FDTD. To capture effects like surface current (skin effect) requires an impractically high resolution mesh." The sheet model is "a simplified, behavioral model to 'fit' the observed loss rather than the full physics", and "Surface roughness modeling is currently not supported" [9].
  - A zero-thickness finite-σ box "cannot be used"; a volumetric conductor must enclose at least one Yee cell [8].
- **Accuracy evidence:**
  - No peer-reviewed PCB benchmark found against HFSS/CST/COMSOL with % errors. The docs' publications list contains no such validation [docs.openems.de/publications.html].
  - Preprint (preprints.org 202610.1672; page returned 403, so UNVERIFIED): on a 5.9 GHz patch, VSWR minima were "5.89 and 5.85 GHz" for CST vs openEMS, "a difference of 0.7 %". A slotted variant shifted the passband lower in openEMS [37].
  - Third-party repo (not peer-reviewed): FastHenry vs an "openEMS full-wave FDTD, a PEC twin" of GaN power loops agreed to "0.4–5.2%". The openEMS cross-check took "about 2 hours" on a 4-core i5-1035G1 with 12 GB [33].
  - Pitfall: in a stripline openEMS-vs-HFSS mismatch (Discussion #299, March 2025), a reply blamed ports "terminated into a PML absorbing boundary, instead of using a discrete termination resistor". Another reply noted wide-band low-frequency FEM-vs-FDTD comparisons are "bound for some discrepancies" [12].
  - gerber2ems vs VNA on a DDR5 tester clock net: "match pretty well in both character and order of magnitude", with no numbers [14].
- **Speed evidence:**
  - Docs example log: "70x70x37 --> 181300 FDTD cells"; "Time for 14748 iterations with 181300.00 cells : 24.01 sec Speed: 111.35 MCells/s" (best with 5 threads) [10].
  - Antmicro: "making the grid twice as dense increases simulation time more than 8 times" [14].
  - Estimate for a whole 100x100 mm 4-layer board:
    - Mesh: 0.2 mm in-plane, about 600x600 cells including air margin, about 40 z-cells (min dz about 0.1 mm), giving about 1.4e7 cells.
    - CFL dt is about 2.7e-13 s. 10 ns of simulated time is about 3.7e4 steps.
    - At about 100 MC/s that is 1.4e7 x 3.7e4 / 1e8, about 5,300 s (about 1.5 h).
    - At 1 MHz excitation it would be about 100x longer.
  - So whole-board full-wave misses the 10-minute target. Per-net or per-region slices (as gerber2ems/si-wrapper do) are needed.
- **PCB input support:** No native Gerber/ODB++/KiCad import in openEMS itself. Third-party importers (sections 2-3).
- **Maturity & maintenance:**
  - Active.
  - Releases: v0.37.0 and CSXCAD 0.7.0 on 2026-10-09. "The version scheme changed with this release: the previous release was v0.0.36, this one is v0.37.0" [1].
  - 0.37.0 adds new Python port classes (StripLinePort, CPWPort, CoaxialPort…), lumped RLC, HDF5Dump, and Ctrl-C handling from Python [1].
  - Packaging:
    - Release assets are Windows-only MSVC zips with "Python wheels (cp313/cp314)" [6].
    - The docs warn the Windows build has "pathological performance degradations in certain situations due to MSVC-related behaviors" [5].
    - PyPI `openEMS` 0.0.0, uploaded 2026-12-03, is a placeholder: "Not on PyPI yet: this release only holds the name. Install openEMS from source." [4].
    - No conda-forge `openems` package found (anaconda.org API search).
    - Debian/Ubuntu ship `python3-openems`; the Debian bookworm package is 0.0.35 (UNVERIFIED, search snippet).
  - Open issues:
    - Eleven macOS issues, all now closed. Examples: #453 "Cannot build on macOS Sequoia (M1)"; #444 "I cannot install python modules on macOS Tahoe 26.2"; #442 missing Qt6 Core5Compat; #328/#332 tinyxml removed from Homebrew [11].
    - gerber2ems docs mirror: openEMS can crash at random, so steps are wrapped in retries (UNVERIFIED, third-party mirror williamyang98.github.io/gerber2ems/docs/bugs).
- **Licence:** openEMS is GPL-3.0-or-later. COPYING is the GPLv3 text [2], and the `openems.cpp` header says "either version 3 of the License, or (at your option) any later version". CSXCAD is LGPL-3.0 [3]. If our tool imports the openEMS Python module in-process and is distributed, it is likely a GPL-3 combined work. Running openEMS as a separate executable on XML input is the usual way to keep our code under a permissive licence (legal review needed).
- **Platforms:**
  - Linux: first-class (build script `update_openEMS.sh --python`).
  - macOS: manual build. "the formula is broken and unmaintained, manual installation is required!" TinyXML "has been removed from Homebrew"; the script downloads and patches it [5].
  - FreeBSD port; Windows zip.
- **Effort/risk:**
  - Medium build effort on macOS.
  - Low physics risk for GHz SI/S-parameters and resonance.
  - High risk if used for DC, IR drop, MQS or clearance E-field: wrong tool.
  - Use it only as the optional full-wave back end on local regions.

## 2. gerber2ems (Antmicro) and kicad-si-simulation-wrapper

- **How it works:** Python. Reads Gerber per copper layer, `stackup.json`, Excellon PTH drill, a `-pos.csv` port file and `simulation.json`. Builds an openEMS model and writes S-parameter/impedance CSVs, Smith chart plots and optional ParaView field animations [13].
- **Physics:** Same as openEMS; SI-oriented (S-params, Z vs f, differential pairs added in 2025 [14]).
- **Accuracy:** Qualitative VNA agreement only [14].
- **Speed / limits (README, verbatim):**
  - "Simulating an entire PCB is extremely resource-intensive"
  - "Field exports can easily take hundreds GB of storage"
  - "For now, capacitors are not simulated"
  - Ports must be at least 8x the mesh cell; large boards need a coarser pixel size because of "a limitation of libcairo" [13].
  - The 2025 adaptive grid (denser near geometry, 1/3-rule lines) gave "a significant reduction of simulation time, as well as better accuracy" [14].
- **PCB input:** Gerber + drill + stackup. The companion kicad-si-simulation-wrapper cuts KiCad 9 "slices" for simulation (antmicro.github.io/kicad-si-simulation-wrapper).
- **Maturity:** About 284 stars, 260 commits. "recommended to use the stable v0.37.0 version of OpenEMS" [13].
- **Licence:** Apache-2.0 [13]. It invokes GPL openEMS.
- **Effort/risk:** Low to reuse as a reference flow for the full-wave option. Its Gerber rasterisation approach is worth copying.

## 3. Other openEMS front-ends

- **pyems (matthuszagh):**
  - GPL-3.0, 107 stars, 211 commits.
  - "High-level python interface to OpenEMS with automatic mesh generation". Generates KiCad footprints; "Only a few PCB processes are supported at the moment" [15].
  - Docs incomplete ("I have not yet written a proper reference documentation").
  - Last commit date not shown; looks dormant (UNVERIFIED).
- **pcbmodelgen (jcyrax):**
  - GPL-3.0, 122 stars, 84 commits. "Convert KiCAD PCB files to models for import in openEMS"; outputs Octave function files.
  - Mesh generation "may fail"; Windows tested only under WSL [16].
- **Effort/risk:** Both are GPL and Octave- or mesh-centric. gerber2ems is the better-maintained reference.

## 4. MEEP (MIT)

- **How it works:** FDTD with Python interface, MPI parallelism, subpixel smoothing.
  - "Does Meep support grids with non-uniform discretization? No." [17].
  - No GPU support. OpenMP only "to speed up multi-frequency near-to-far field calculations" [17].
- **Physics:**
  - Full-wave only. Conductors: `perfect_electric_conductor` or conductivity σ_D / Drude terms [18].
  - FAQ: "a time-domain simulation is rather inefficient for electrostatic or magnetostatic calculation; this includes lumped circuit models involving resistance, voltage, capacitance, etc. In this regime, you are usually much better off directly solving e.g. Poisson's equation" [17].
- **PCB suitability:**
  - Poor. A uniform grid that resolves 35 um copper or 0.1 mm gaps over 100 mm needs on the order of 1e3 cells per axis in-plane.
  - Estimate: (100 mm / 0.05 mm)^2 x 40 is about 1.6e8 cells.
  - No circuit ports, lumped elements or Gerber import in the core (I found none in the docs).
- **Accuracy evidence:** No PCB/RF validation vs HFSS/CST found. A mailing-list user reported NaN fields with negative-ε metals (UNVERIFIED, mail-archive snippet).
- **Maturity:** Active. conda-forge `pymeep` 1.36.0, files updated 2026-12-05 [19].
- **Licence:** GPL-2.0-or-later ("version 2 of the License, or (at your option) any later version") [20][19].
- **Platforms:** conda-forge builds for linux-64, linux-aarch64, linux-ppc64le, osx-64, osx-arm64 [19].
- **Effort/risk:** Easy install, high mismatch. Not recommended for PCB.

---

## 5. PEEC method background

- Ruehli, "Equivalent Circuit Models for Three-Dimensional Multiconductor Systems", IEEE Trans. MTT 22(3):216-221, March 1974 [31]. This is the origin of partial element equivalent circuits:
  - Integral-equation discretisation into partial R, partial L (self and mutual) and partial potential coefficients;
  - Only conductors (and optionally dielectrics) are meshed, not air.
- PyPEEC's method page summarises the trade-off [28]:
  - Pros: "Only the active materials are discretized (no need to mesh the free space)"; "Straightforward connection of external circuit elements".
  - Cons: "The number of mutual inductances increases quadratically with the number of cells … The matrix … is not sparse".
  - So large planes need acceleration: multipole (FastHenry), FFT (PyPEEC), or hierarchical matrices.
- **For DC IR drop:** the static PEEC limit is a pure resistive network ("the resistance of each cell can be analytically calculated … the circuit is solved") [28]. That is exactly an IR-drop solver; a sparse 2.5D resistive-sheet solver gives the same result without any dense matrix (Estimate/engineering judgement).

## 6. FastHenry (MIT), FastHenry2 (FastFieldSolvers), FastHenry-WR (Whiteley Research)

- **How it works:**
  - MQS PEEC. Conductors are split into filaments to capture skin and proximity effects.
  - Mesh-current formulation solved with multipole-accelerated GMRES (Kamon, Tsuk, White, IEEE T-MTT 42(9):1750-1758, 1994 [32]; bibliographic details from search, abstract not fetched).
  - Outputs a frequency-dependent impedance matrix. MakeLcircuit produces a SPICE equivalent; FastHenry2 adds a reduced-order model "valid … up to a defined maximum frequency" [24].
- **Physics covered:**

  | Physics | Status |
  |---|---|
  | DC R | Yes |
  | AC R and L with skin/proximity | Yes |
  | Partial and loop inductance | Yes |
  | Ground planes | Yes (uniform planes, plus WR polygonal holes [25]) |
  | Capacitance / electrostatics | No (use FastCap/FasterCap) |
  | Full-wave | No |
  | Field maps (near-H) | Not directly (UNVERIFIED) |

- **Accuracy evidence:**
  - Third-party repo gan-loop-robust (not peer-reviewed; MIT code), FastHenry vs:
    - exact 2-D antiparallel plates: "0.012–0.061%";
    - Grover bar formula: "0.13–0.25%";
    - published FEA of three power loops (Letellier et al., IEEE TPEL 2018): "0.9–2.6%";
    - openEMS PEC twin: "0.4–5.2%";
    - EPC commercial simulation: optimal layout "−1.1%", vertical "+2.4%" [33].
  - The repo calibrates against EPC measured overshoot that it "transcribed or pixel-digitised", not its own lab measurements [33].
  - PLOS One 2014, "Numerical Inductance Calculations Based on First Principles": FastHenry's largest error vs exact was ".17%" for rectangular loops but "42%" for a spiral case (UNVERIFIED, search snippet; full text not fetched) [38].
  - I did not find a peer-reviewed paper reporting FastHenry vs Q3D vs measurement for a GaN/SiC PCB hot loop. Published GaN/SiC loop work mostly uses Ansys Q3D, e.g. Aberg et al. APEC 2018 on a 135 kW SiC PCB busbar (search snippet). Letellier et al. TPEL 2018 compares calculation with VNA measurement, but I could not read the PDF here (UNVERIFIED) [36].
  - Known failure mode: "mutual inductance = infinity" when segments are shorter than they are wide, at non-orthogonal joints (tscircuit/pcb-spice-pipeline issue #46; snippet) [35]. Gerber polygons need careful segmentation.
- **Speed evidence:** "about 5 minutes" for the FastHenry vs published-FEA tier on a 4-core laptop [33]. Original claim: "nearly order-n" [32]. No published timing for a full 100x100 mm 4-layer plane set found (UNVERIFIED).
- **PCB input support:** None native. The `.inp` text format holds nodes (N), segments (E) with w/h/nhinc/nwinc, uniform planes (G) and ports (.external).
  - Python drivers exist. fl4p/dcdc-parasitics: "KiCad → FastHenry extractor"; `lib/kicad_geom.py` writes a multiport `.inp`, `solve_reduce.py` runs FastHenry and parses `Zc.mat` [34]. Its validations are self-consistency only (e.g. "loop L ≈ 3.24 nH").
  - Driving pattern: write `.inp`, then `subprocess` `fasthenry`, then parse `Zc.mat`.
- **Maturity & versions:**
  - ediloren/FastHenry2 (90 stars, 3 commits visible). Three branches [21]:
    - `master`: MIT FastHenry 3.0.1 with 64-bit Linux fixes, README.mit "Updated May 28th 2012" [23];
    - `WinMSVS`: FastHenry2 Windows GUI;
    - `WRCad`: Whiteley superconductive extensions.
  - Whiteley: fasthenry-3.0wr-031424 (March 14, 2024), "Updated for macOS, general 64-bit support, AVX cpu extensions, and third-party linear algebra packages" [25].
  - Effectively in maintenance mode.
- **Licence:**
  - Original MIT notice: noncommercial internal use; distribution "strictly prohibited without prior written consent of M.I.T." [22]. No SPDX id; it is proprietary-style.
  - FastFieldSolvers' licence page did not render. Whiteley's page says only "Most of these are covered by the GNU Public License or the GNU Library Public License" [25].
  - Treat the licence as unresolved and do not vendor the code.
- **Platforms:**
  - Linux: builds via `config default` / `config x64` [23].
  - macOS: Whiteley 2024 release explicitly. dcdc-parasitics gives clang CFLAGS for the FFS fork [34].
  - Windows: FastHenry2 GUI.
- **Effort/risk:**
  - Low technical effort and a good accuracy record for loop inductance.
  - Licence risk; no capacitance; old C code; manual Gerber segmentation.
  - A strong candidate as an external reference/validator for hot-loop L and AC R.

## 7. FastCap / FasterCap

- **What:** Multipole-accelerated BEM capacitance extraction (FastCap2, MIT). FasterCap is FastFieldSolvers' newer "three- and two-dimensional capacitance extraction program" [26].
  - Gives capacitance matrices for crosstalk and Z0 (with L from FastHenry or 2D solvers).
  - Does not give clearance E-field maps directly (UNVERIFIED).
- **Licence:**
  - FasterCap: "released under LGPL 2.1 or any later LGPL version" (LGPL-2.1-or-later) [26].
  - Whiteley FastCap 2.0wr (Jan 2024 listing) is source for "Unix/Linux and Windows (Mingw)" [25].
  - The original MIT FastCap licence was not checked (likely the same MIT notice as FastHenry: UNVERIFIED).
- **Accuracy/speed:** No PCB validation fetched (UNVERIFIED).
- **Effort/risk:** FasterCap's LGPL makes it usable as an external executable. It is a candidate for the capacitance/crosstalk matrix, not for IR drop or MQS.

## 8. PyPEEC (Thomas Guillod; Dartmouth PMIC, formerly ETH)

- **How it works:**
  - "3D quasi-magnetostatic PEEC solver" with "FFT acceleration" on a "regular voxel structure (uniform grid)".
  - Exploits translational invariance of mutual-inductance coefficients (method of Torchio, IEEE TPEL 2022) [27][28].
  - Iterative solver; optional GPU (CuPy), FFTW, PyAMG, MKL/PARDISO [28].
- **Physics covered:**

  | Physics | Status |
  |---|---|
  | DC current flow (IR drop) | Yes ("Frequency domain solution (DC and AC)") |
  | AC with eddy currents, skin and proximity | Yes |
  | Magnetic materials | Yes |
  | Terminal impedance matrix | Yes |
  | Free-space H-field | Yes ("Computation of the free-space magnetic field") |
  | Electrostatics / capacitive effects | No ("No capacitive effects. No dielectric domains.") |
  | Full-wave | No |

  - Caveats: the near-field is "computed with lumped variables … only accurate far away from the voxel structure", and "surface charges are not considered" [28].
- **Accuracy evidence:**
  - The JoSS paper (Guillod & Sullivan, JOSS 10(113):6644, published 2025-09-02) exists [29], but its PDF text could not be extracted here, and the README/docs give no FEM-comparison numbers.
  - Validation vs FEM is UNVERIFIED. Check the paper and the Torchio 2022 TPEL paper.
- **Speed evidence:**
  - "Fast with moderate memory requirements", but: "Some geometries/problems are not suited for voxel structures (inefficient meshing). For such cases, PyPEEC can be very slow and consume a lot of memory." [27].
  - Estimate for a 100x100x1.6 mm board: dz must resolve 35 um copper, so about 46 z-voxels. dx = 0.25 mm gives 400x400. That is about 7.4e6 grid voxels, and the FFT grid is doubled per axis (about 5.9e7). This is borderline for 15 GB and 10 minutes. Practical use is per-net or per-region, or per-layer with coarse dz.
- **PCB input support:**
  - Mesher accepts "STL, PNG, and GERBER". There is an `examples_png/gerber` example ("PCB inductor defined with GERBER files … run_gerber.py") and `examples_shape/coplanar`, `hole` PCB-trace examples [28].
- **Maturity & maintenance:**
  - v5.8.0 on PyPI (uploaded 2025-12-01), conda-forge 5.8.0, about 1,811 commits, 61 stars [27][30].
  - CI tests Linux x86, Windows x86 and macOS ARM64 on CPython 3.10-3.13 [28]. Requires Python >=3.10 [30], so the brief's 3.9 floor is not met.
- **Licence:** MPL-2.0, "multi-licensed under … LGPLv2, LGPLv3, GPLv2, and GPLv3" [27]. File-level copyleft only, so it is fine to depend on. Optional FFTW is GPL and Qt is LGPL/GPL [28].
- **Platforms:** "Linux on x86/x64 … ARM64", "Apple macOS on x86/x64", "Apple macOS on ARM64", "MS Windows on x86/x64" [28].
- **Effort/risk:**
  - Lowest integration effort of any PEEC code (pip install, Python API, Gerber, DC+AC).
  - Risks: uniform voxels vs thin copper; no capacitance or E-field; Python >=3.10; unverified FEM validation.
  - Strong candidate for the DC/IR-drop and MQS (loop L, AC R) modules on local regions, and a model for an in-house FFT-PEEC.

---

## Effort/risk summary (my judgement)

| Tool | ES | DC/IR | MQS+eddy | Full-wave | PCB import | Licence | Fit |
|---|---|---|---|---|---|---|---|
| openEMS | no | no | no (impractical) | yes | via gerber2ems | GPL-3.0-or-later / LGPL-3.0 (CSXCAD) | optional full-wave back end, local regions |
| MEEP | no | no | no | yes (uniform grid) | none | GPL-2+ | poor |
| FastHenry | no | yes (R) | yes | no | via custom .inp | MIT noncommercial notice | external validator |
| FasterCap | yes (C matrix) | no | no | no | via custom input | LGPL-2.1+ | C-matrix/crosstalk helper |
| PyPEEC | no | yes | yes | no | Gerber (raster) | MPL-2.0 | best PEEC library; voxel cost |

## Sources

- [1] openEMS Changelog (0.37.0, 2026-10-09; CSXCAD 0.7.0) — https://docs.openems.de/en/stable/changelog/openEMS.html — docs — version/date, feature list, version-scheme change
- [2] openEMS COPYING — https://github.com/thliebig/openEMS/blob/master/COPYING — repo — GPLv3 text
- [3] CSXCAD COPYING — https://github.com/thliebig/CSXCAD/blob/master/COPYING — repo — LGPLv3 text
- [4] PyPI openEMS 0.0.0 placeholder — https://pypi.org/project/openEMS/ — docs — "Not on PyPI yet"
- [5] openEMS install requirements / ready-made packages — https://docs.openems.de/en/stable/install/requirements.html and https://docs.openems.de/en/stable/install/package.html — docs — macOS Homebrew broken, TinyXML, MSVC slowdown
- [6] openEMS-Project releases — https://github.com/thliebig/openEMS-Project/releases — repo — Windows-only assets, cp313/cp314 wheels
- [7] openEMS Mesh concept (CFL, low-frequency limitation) — https://docs.openems.de/en/stable/concepts/mesh.html — docs — FDTD unsuitable for 10 cm board at 1 MHz
- [8] openEMS FAQ — https://docs.openems.de/en/stable/faq.html — docs — small timestep, sheet/volume conductor rules, vias
- [9] openEMS Properties (Thin Conducting Sheet) — https://docs.openems.de/en/stable/concepts/properties.html — docs — behavioural loss model, no roughness
- [10] openEMS Simulation page — https://docs.openems.de/en/stable/concepts/simulation.html — docs/benchmark — 181,300 cells, 111 MCells/s, engines, threads
- [11] openEMS-Project issues filtered "macOS" — https://github.com/thliebig/openEMS-Project/issues?q=is%3Aissue+macOS — issue — #453, #444, #442, #396, #332, #328
- [12] openEMS Discussion #299 (stripline vs HFSS) — https://github.com/thliebig/openEMS-Project/discussions/299 — issue — FDTD vs FEM discrepancy, PML-port pitfall
- [13] antmicro/gerber2ems — https://github.com/antmicro/gerber2ems — repo — inputs/outputs, limits, Apache-2.0, openEMS v0.37.0
- [14] Antmicro blog, July 2025 SI flow improvements — https://antmicro.com/blog/2025/07/recent-improvements-to-antmicros-signal-integrity-simulation-flow — validation (qualitative) — VNA comparison, adaptive grid, 8x time for 2x density
- [15] matthuszagh/pyems — https://github.com/matthuszagh/pyems — repo — GPL-3.0, auto-mesh, KiCad footprints
- [16] jcyrax/pcbmodelgen — https://github.com/jcyrax/pcbmodelgen — repo — KiCad to openEMS Octave models, GPL-3.0
- [17] MEEP FAQ — https://meep.readthedocs.io/en/latest/FAQ/ — docs — no non-uniform grid, no GPU, statics inefficient
- [18] MEEP Materials — https://meep.readthedocs.io/en/latest/Materials/ — docs — conductivity/Drude models
- [19] conda-forge pymeep — https://anaconda.org/conda-forge/pymeep — docs — v1.36.0, GPL-2.0-or-later, linux/osx builds
- [20] MEEP COPYRIGHT/LICENSE — https://github.com/NanoComp/meep/blob/master/COPYRIGHT — repo — GPL v2 or later
- [21] ediloren/FastHenry2 README — https://github.com/ediloren/FastHenry2 — repo — branches master/WinMSVS/WRCad
- [22] FastHenry induct.h MIT copyright notice — https://github.com/ediloren/FastHenry2/blob/master/src/fasthenry/induct.h — repo — noncommercial, no-redistribution licence
- [23] FastHenry README.mit (3.0.1, 2012) — https://github.com/ediloren/FastHenry2/blob/master/README.mit — repo — Linux build steps
- [24] FastFieldSolvers FastHenry2 page — https://www.fastfieldsolvers.com/fasthenry2.htm — docs — features, ROM, "golden reference" claim
- [25] Whiteley Research free software — http://www.wrcad.com/freestuff.html — docs — FastHenry 3.0wr-031424 macOS/AVX, FastCap 2.0wr, GPL/LGPL statement
- [26] ediloren/FasterCap README — https://github.com/ediloren/FasterCap — repo — LGPL-2.1-or-later
- [27] otvam/pypeec README — https://github.com/otvam/pypeec — repo — scope, limitations, MPL-2.0, Gerber import
- [28] PyPEEC docs (method, examples, technical, warnings) — https://pypeec.otvam.ch/content/method.html (also examples.html, technical.html, warnings.html) — docs — PEEC/FFT method, platforms, Python versions, caveats
- [29] Guillod & Sullivan, PyPEEC, JOSS 10(113):6644, 2025 — https://doi.org/10.21105/joss.06644 — paper — citation (content not extracted)
- [30] PyPI pypeec — https://pypi.org/project/pypeec/ — docs — v5.8.0, 2025-12-01, Python >=3.10
- [31] Ruehli 1974, Equivalent circuit models for 3-D multiconductor systems (bibliographic record) — https://bibbase.org/network/publication/ruehli-equivalentcircuitmodelsforthreedimensionalmulticonductorsystems-1974 — paper — PEEC origin
- [32] FastHenry User Guide (Kamon, Smithhisler, White) / Kamon-Tsuk-White 1994 T-MTT — https://www.fastfieldsolvers.com/Download/FastHenry_User_Guide.pdf — paper/docs — multipole-accelerated MQS method (not fetched)
- [33] Raheeb223/gan-loop-robust — https://github.com/Raheeb223/gan-loop-robust — validation (non-peer-reviewed) — FastHenry vs analytic/FEA/openEMS/EPC numbers and run times
- [34] fl4p/dcdc-parasitics — https://github.com/fl4p/dcdc-parasitics — repo — KiCad to FastHenry .inp Python driver
- [35] tscircuit/pcb-spice-pipeline issue #46 — https://github.com/tscircuit/pcb-spice-pipeline/issues/46 — issue — FastHenry infinite mutual inductance on short segments (snippet only)
- [36] Letellier et al., Calculation of PCB Power-Loop Stray Inductance in GaN or High di/dt Applications, IEEE TPEL 2018 — https://www.researchgate.net/publication/324511689 — paper — VNA-validated loop L (content UNVERIFIED)
- [37] Preprint: Comparison of MoM, FEM and FDTD Solvers for 5.9 GHz patch antennas — https://www.preprints.org/manuscript/202610.1672 — validation (preprint) — openEMS vs CST 0.7 % (snippet only, 403 on fetch)
- [38] Numerical Inductance Calculations Based on First Principles, PLOS One 2014 — https://journals.plos.org/plosone/article?id=10.1371%2Fjournal.pone.0111643 — paper — FastHenry vs exact errors (snippet only)
