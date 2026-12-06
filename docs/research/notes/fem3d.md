# Open-source 3D FEM for PCB EM simulation: research notes

Scope: Elmer FEM, AWS Palace, FEniCSx/DOLFINx, GetDP/ONELAB, MFEM, NGSolve, OpenParEM, plus gmsh/netgen meshing and PCB-specific flows.
Compiled 2026-12-06. Repo metadata (stars, licence, release dates) comes from the GitHub/GitLab/PyPI/conda-forge APIs on that date [8][19][22].
"UNVERIFIED" means I could not confirm the claim in a primary source. "Estimate" means my own arithmetic.

## Cross-cutting finding: thin copper (35 um on a 100 mm board)

- A fully tetrahedral mesh of the copper volume does not fit the 10-minute laptop budget. (Estimate: isotropic h = 35 um over 100x100 mm is about 2,860 x 2,860 edges per layer, roughly 1.6e7 surface triangles per layer before any volume elements.)
- Commercial tools avoid it too. COMSOL's ECAD guide: "The imported geometry often consists of objects with very high aspect ratios ... which are hard to mesh with a tetrahedral mesh generator". It recommends meshing "in a by-layer fashion", and "All metal layers can often be meshed using swept meshing, but dielectric layers usually cannot be meshed that way" [26].
- Open-source workarounds found:
  - **Palace:** `Conductivity` surface boundaries, with an optional `Thickness` (finite-thickness surface impedance) [2].
  - **Elmer:** `Thin Sheet Thickness` / `Thin Sheet Electric Conductivity` and `Layer Electric Conductivity` boundary conditions in WhitneyAVHarmonicSolver, and `Layer Thickness` / `Layer Relative Permittivity` in StatElecSolve [12][13][11].
  - **GetDP:** thin-shell and surface-impedance a-v formulations, published by the GetDP authors' group [20].
  - **Meshing:** gmsh extrusion/prism layers for copper, as in FieldForge's "Palace/Gmsh emitter (prism extrusion, SIBC tags, lumped ports)" [28].
- Laptop-scale DOF estimate (my arithmetic, UNVERIFIED rule of thumb):
  - Copper as surfaces/sheets plus about 0.2 mm in-plane resolution: roughly 5e5 triangles per copper layer.
  - The whole board plus air box: roughly 5-10 M tetrahedra, i.e. about 6-12 M lowest-order Nédélec DOFs. That is at or above the edge of 15 GB RAM with AMG/AMS iterative solvers.
  - So the 10-minute target likely needs local (net/region) 3D FEM, or 2.5D/shell DC models, not a whole-board 3D solve.

---

## 1. AWS Palace

- **How it works:**
  - C++ on top of MFEM.
  - Driven problem: "\nabla\times\mu_r^{-1}\nabla\times E + i\omega\sigma E - \omega^2\varepsilon_r E = 0" [2].
  - Electrostatics: "\nabla\cdot(\varepsilon_r\nabla V_i) = 0" per terminal, then capacitance from energies.
  - Magnetostatics: "\nabla\times(\mu_r^{-1}\nabla\times A_i) = 0", with unit surface-current sources giving an inductance matrix [2].
  - Elements: "arbitrary high-order finite element spaces". Solvers: "matrix-free p-multigrid utilizing high-order operator partial assembly", "parallel sparse direct solvers, and algebraic multigrid (AMG) preconditioners". GPU support for NVIDIA and AMD [1]. Nédélec / Raviart-Thomas spaces are named for its error estimators [2].
  - Thin metal: "Impedance boundaries are modeled using a Robin boundary condition with γ = iω/Z_s". Conductor surfaces use Z_s = (1+i)/(δσ). A finite-thickness variant with ν = h/δ "gives the correct DC limit when h ≪ δ" [2].
- **Physics covered:**

  | Physics | Status |
  |---|---|
  | Electrostatics (capacitance matrix) | Yes |
  | Magnetostatics (inductance matrix) | Yes |
  | Full-wave: eigenmode, driven, transient, 2D port modes, far field | Yes [1] |
  | DC current flow / IR drop | No solver found |
  | Eddy-current MQS | Only via full-wave frequency domain with σ; no dedicated low-frequency A-V solver found |

- **Accuracy evidence:**
  - SQDMetal (gmsh + Palace) vs COMSOL and Ansys, superconducting chips [4]:
    - Eigenfrequency: "The percentage differences between Palace (AMR, O2) and the commercial solvers were 0.020% (COMSOL) and 0.110% (Ansys)".
    - Capacitance vs COMSOL and Ansys Q3D: "19.463 fF for Palace, 19.509 fF (0.236%) for COMSOL, and 19.410 fF (0.272%) for Ansys". Summary: "the differences between Palace and the commercial solvers remain below 0.3%".
  - PCB-style coplanar waveguide [5]: a maintainer found S11 of about -30 dB (Palace) vs -32 dB (COMSOL) and "S21 agrees very well". The initial mismatch was a setup error: "Declaring the traces as `PEC` is important."
- **Speed evidence:**
  - All published numbers are cluster-scale. SQDMetal used "3 nodes each with 35 CPUs (105 CPUs total)".
  - Scaling test: "a triple hanging resonator design with 24.5 million DoF", "a single worker execution time of approximately 88900 s". Capacitance study: Palace reached about 71.4 M DoF [4].
  - No laptop-scale PCB timing found (UNVERIFIED for our use case).
- **PCB input support:**
  - No native ECAD import. Input is a gmsh/MFEM mesh plus a JSON config.
  - Open issue #1135 (2026-11-04) asks how to simulate an Allegro multilayer PCB. No maintainer reply yet [7].
  - Third-party KiCad→gmsh→Palace flows exist but are early-stage. FieldForge says its Palace path is "solve queued for the lab server" [28].
- **Maturity & maintenance:**
  - 628 stars. Fast cadence: v0.18.0 2026-09-10, v0.19.0 2026-11-03, v0.20.0 2026-11-23 [8].
  - Risk, behaviour change between releases: PR #1168 says the 0.19.0 thin-sheet default "changed results without any message". Example: a 2 µm Al strip loss went from 1.42 to 0.86 dB/cm. `"Crack": true` changes |S21| by 0.13 dB "also with a "Thickness" of 2 um" [6].
  - Active macOS CI work, e.g. an OpenMP regression fix in PR #1338 (UNVERIFIED beyond PR titles) [8].
- **Licence:** Apache-2.0 [8].
- **Platforms:**
  - Linux x86_64 and aarch64, macOS (Accelerate/OpenBLAS); Windows only via WSL.
  - Install: `spack install palace` (recommended), Docker/Apptainer, or CMake build (C++20, MPI). No pip/conda/brew [3].
- **Effort/risk:**
  - Best-validated open full-wave and electrostatic/magnetostatic FEM in this set.
  - Missing DC IR drop and low-frequency eddy-current physics.
  - The Spack build is heavy; pin versions because of the sheet-model changes.

## 2. Elmer FEM

- **How it works:**
  - Fortran multiphysics suite from CSC (Finland).
  - EM chapters in the Models Manual [11]: Electrostatics (StatElecSolver, with capacitance matrix); Static Current Conduction (StatCurrentSolver; "There is a vectorized and multithreaded version"); Computation of Magnetic Fields in 3D (MagnetoDynamics: WhitneyAVSolver, WhitneyAVHarmonicSolver — "a version of the Maxwell equations in the A-V form"); Circuits and Dynamics; Vectorial Helmholtz for EM waves; Reduced Dimensional Electrostatics.
  - Edge (Whitney) elements, as the solver names say. Linear solvers include Hypre and Umfpack [10].
  - Thin layers (verified in source):
    - WhitneyAVHarmonicSolver reads `'Layer Electric Conductivity'` (surface impedance; `LocalMatrixSkinBC`) and `'Thin Sheet Thickness'` / `'Thin Sheet Electric Conductivity'` (`LocalMatrixThinSheet`) [12].
    - StatElecSolve reads `'Layer Thickness'` and `'Layer Relative Permittivity'` [13].
- **Physics covered:** All four.

  | Physics | Elmer solver |
  |---|---|
  | Electrostatics | StatElecSolver |
  | DC current / IR drop | StatCurrentSolver |
  | MQS with eddy currents (time-harmonic A-V, circuits) | WhitneyAVHarmonicSolver |
  | Full-wave | VectorHelmholtz [11] |

- **Accuracy evidence:**
  - No published Elmer-vs-COMSOL/Maxwell percentage for PCB-like problems found (UNVERIFIED).
  - Elmer forum thread: a 2D axisymmetric pump agreed with COMSOL; the 3D model diverged at 50 Hz until a setup fix. Seen only in search snippets; the page returned 403 to me [14].
  - The Elmer FEM-Dakota paper validates against an analytic current-carrying wire, but I could not extract its numbers (arXiv:2008.06992; UNVERIFIED).
- **Speed evidence:**
  - A VTT/ResearchGate paper (search snippet only) says Elmer parallelises assembly as well as the solver, while "GetDP utilises parallel computation only in linear solvers" [14b].
  - No laptop-scale PCB timings found (UNVERIFIED).
- **PCB input support:**
  - No native KiCad reader. Community flows go KiCad → STEP → FreeCAD/Salome/gmsh mesh → ElmerSolver. Examples: a Udemy course on IR drop with Salome+Elmer, forum threads using StatCurrentSolver with "a 5 V pad and a 1 A sink" (search snippets only).
  - FreeCAD FEM has an integrated Elmer solver workbench, from GSoC 2017 (search snippet).
  - KiCad got an NLnet grant (2026-10-16) for multiphysics/"PDN, emi" simulation. The proposal says it "will integrate with existing open source meshing and simulation systems"; the solver is not named [27].
- **Maturity & maintenance:**
  - 1,810 stars; pushed daily. Releases: 9.0 (2023-05-03), then 26.1 (2026-01-23), 26.2 (2026-04-28), 26.2.1 (2026-04-29) [8].
  - macOS pain points: issue #199 "Elmer macOS" (open since 2020-03-12), #197 "missing OpenMP on macOS", #678 "Black screen with ElmerGUI on macOS" [15].
- **Licence:** Mixed.
  - "The code under LGPL license include the ElmerSolver main library ... The parts of Elmer project still under the more restrictive GPL license include ElmerGUI, ElmerGrid, and most of the existing physical modules" [10].
  - The repo ships GPL-2.txt and LGPL-2.1.txt, so SPDX is effectively GPL-2.0 (modules) + LGPL-2.1 (library). GitHub reports NOASSERTION [8][9].
- **Platforms:**
  - "Pre-compiled builds: WSL distro, Windows Installers, VirtualBox VM", an Ubuntu Launchpad PPA, and Docker.
  - macOS is source-build only. No pip, conda-forge or Homebrew package found [9][22].
- **Effort/risk:**
  - The only candidate covering all four physics, with thin-sheet/impedance BCs already in code.
  - The keyword-file (.sif) interface is not Python-native; drive it from Python by generating .sif files.
  - Validation for PCB use must be done in-house.

## 3. FEniCSx / DOLFINx

- **How it works:**
  - A general weak-form PDE framework (UFL → JIT kernels) with Basix elements, including Nédélec. Its Nédélec DOFs are integral moments.
  - No packaged EM physics: you write the formulations yourself.
  - PETSc solvers (incl. Hypre AMS via petsc4py; UNVERIFIED in the docs fetched).
- **Physics covered:** Anything you code. The official EM demos are waveguide modal analysis, wire scattering (BC and PML), and axisymmetric sphere scattering; they "require DOLFINx built with complex PETSc scalars" [17]. No official magnetostatic/eddy-current demo [17].
- **Accuracy evidence:** None PCB-specific found (UNVERIFIED).
- **Speed evidence:** None PCB-specific found.
- **PCB input support:** None. Has a gmsh demo ("Mesh generation with Gmsh") [17].
- **Maturity & maintenance:** 1,269 stars; v0.11.0 2026-06-09; v0.10.0.post5 2025-12-17 [8]. The API still changes between 0.x versions (UNVERIFIED as a specific risk).
- **Licence:** LGPL-3.0 [8].
- **Platforms:** conda-forge on linux-64/aarch64, osx-64/arm64 and win-64, v0.11.0 [22]. Also the Ubuntu PPA, Docker, Spack and "pip (beta)", but "pip does not include PETSc yet", and conda has no PETSc on Windows [16].
- **Effort/risk:** Most Pythonic and flexible. Highest effort: every formulation, port, thin-sheet BC and post-processing step must be written and validated by us.

## 4. GetDP / ONELAB (with gmsh)

- **How it works:**
  - "GetDP is an open source finite element solver that uses conforming finite elements" (nodal, edge, face, volume) to discretise de Rham complexes in 1D, 2D and 3D, in steady-state, transient and time-harmonic regimes [18].
  - Problems are written in GetDP's own .pro language (formulations are user-specified).
  - Its authors' group (Liège) publishes thin-shell and surface-impedance a-v formulations, e.g. Desmoort, Dular, Geuzaine et al. 2017 on SIBC + circuits for wireless power (search snippet) [20].
- **Physics covered:**
  - Electrostatics, magnetostatics and magnetodynamics (A-v / h-φ, with cohomology), plus waves/antennas, all via example models [18].
  - DC conduction is a trivial scalar formulation (UNVERIFIED as a shipped example).
- **Accuracy evidence:** No PCB-specific validation found. A Feel++ page reproduces GetDP's inductor benchmark with differing values across meshes (search snippet only; UNVERIFIED).
- **Speed evidence:** Parallel only in linear solvers per the VTT paper (snippet) [14b].
- **PCB input support:** None native. gmsh (same authors) imports STEP via OpenCASCADE.
- **Maturity & maintenance:**
  - Stable "version 3.5.0, 13 May 2022" [18]. getdp_4_0_0_rc1 (2025-12-03) and rc2 (2026-11-16) tags on GitLab [19].
  - 16 GitLab stars. The project is small but long-lived.
- **Licence:** GPL-2.0-or-later ("version 2 or later") [18].
- **Platforms:** Binaries for Windows, Linux and macOS x86; the dev snapshot adds macOS ARM. "Parallel versions (using MPI) should be compiled from source" [18]. Not on conda-forge or PyPI [22].
- **Effort/risk:** Strongest low-frequency formulation pedigree, especially thin shells and SIBC. Steep DSL learning curve; slow stable-release cadence.

## 5. MFEM (and PyMFEM)

- **How it works:**
  - C++ FE library (LLNL) with H1, H(curl) and H(div) spaces, high order, AMR and GPU support. Palace is built on it.
  - EM miniapps [21]: Volta (electrostatics), Tesla (magnetostatics), Maxwell (transient full-wave), Joule (transient magnetics + Joule heating).
  - Joule: "Poisson's equation for the scalar electric potential is solved using the AMG preconditioner", "the electric diffusion equation is solved using the AMS preconditioner" [21].
- **Physics covered:** Electrostatics (Volta); magnetostatics (Tesla); eddy-current diffusion (Joule, transient); full-wave (Maxwell). DC conduction is easy to assemble (UNVERIFIED as a miniapp).
- **Accuracy evidence:** None PCB-specific found. Indirectly validated through Palace [4].
- **Speed evidence:** No benchmark numbers on the EM page [21].
- **PCB input support:** None; reads gmsh meshes.
- **Maturity & maintenance:** 2,315 stars; v4.10 2026-09-01, v4.9 2025-12-11 (about 2 releases/yr) [8].
- **Licence:** BSD-3-Clause [8].
- **Platforms:** PyPI `mfem` 4.10.0.3 (2026-12-03) with wheels for manylinux x86_64 and macOS 14 arm64 [22]. conda-forge `mfem` 4.8 on Linux and macOS [22].
- **Effort/risk:** Library-level effort similar to FEniCSx, but in C++. Use it via Palace unless custom formulations are needed.

## 6. NGSolve / Netgen

- **How it works:**
  - C++ with a Python front end, high-order H1/HCurl/HDiv spaces, and BDDC preconditioning.
  - The official TEAM 7 eddy-current tutorial uses `HCurl(mesh, order=5, complex=True, dirichlet="outer", gradientdomains="plate")` with `Preconditioner(a, type="bddc", inverse="sparsecholesky")` [23].
  - Netgen provides the OCC-based geometry and mesher.
- **Physics covered:** All via user formulations. TEAM 7 (MQS eddy currents) is published with plots of Bz and Jy against benchmark reference data, but no % error is given [23].
- **Accuracy evidence:** Qualitative TEAM 7 comparison only [23]. A forum thread reports trouble with surface impedance BCs plus CG (search snippet; UNVERIFIED).
- **Speed evidence:** None found.
- **PCB input support:** None; can import STEP via OCC (UNVERIFIED for PCB STEP sizes).
- **Maturity & maintenance:** ngsolve 596 stars, v6.2.2607 (2026-10-01). netgen 407 stars, v6.2.2604 (2026-04-30) [8]. PyPI ngsolve/netgen-mesher 6.2.2608, uploaded 2026-10-01 [22].
- **Licence:** LGPL-2.1-only (PyPI) [22]; GitHub reports LGPL-2.1 [8].
- **Platforms:** `pip install ngsolve`, with wheels for manylinux_2_28 x86_64, macOS universal2 and win_amd64 [22]. Best install story of the group.
- **Effort/risk:** Most Python-friendly route to custom A-V/thin-sheet formulations, and easy to install. The physics must be written and validated in-house, and the community is small.

## 7. OpenParEM2D/3D

- **How it works:** "frequency-domain full-wave 3D electromagnetic simulator for S-parameters and fields". FEM "of arbitrarily high order, adaptive mesh refinement, and parallel processing using ... MPI". Boundary conditions: "impedance with surface roughness, 1st-order radiation, PEC, PMC" [24].
- **Physics covered:** Full-wave and 2D transmission-line ports only. No statics, DC or eddy currents [24].
- **Accuracy evidence:** Theory/accuracy documents are linked from openparem.org, but I could not read their numbers (UNVERIFIED) [24].
- **PCB input support:** Microstrip, coupled microstrip and stripline examples (2D); OpenParEMg GUI front-end [24].
- **Maturity & maintenance:** v2.2.1, 2026-11-03 [24]. 38 stars; single main developer (UNVERIFIED).
- **Licence:** GPL-3.0-or-later [24].
- **Platforms:** MPI; Linux implied (UNVERIFIED).
- **Effort/risk:** Niche. Relevant only for the nice-to-have full-wave/S-parameter path.

## 8. Meshing: gmsh and netgen

- **gmsh:**
  - Version 4.15.2 (2026-03-24); licence GPLv2+.
  - PyPI wheels for manylinux x86_64, macOS x86_64 and arm64, win_amd64. conda-forge on all major platforms [22][19].
  - HXT Delaunay kernel: "a generation rate of over 55 million tetrahedra per second" (3 billion tets in about 53 s) on large multicore CPUs [25].
  - Meshing speed is not the bottleneck; element count is.
  - OCC STEP import plus `Extrude{... Layers; Recombine}` gives prism layers for thin copper (standard gmsh feature; not separately verified here).
- **netgen:** LGPL-2.1, pip wheels [22]; OCC geometry and boundary-layer support (UNVERIFIED for PCB).

## Effort/risk summary

| Solver | ES | DC/IR | MQS eddy | Full-wave | Thin-Cu support | pip/conda | Licence |
|---|---|---|---|---|---|---|---|
| Elmer | yes | yes | yes (A-V harmonic) | yes | thin-sheet + layer BCs in code | no (PPA/Docker) | GPL-2.0 + LGPL-2.1 |
| Palace | yes | no | no dedicated | yes (validated <0.3%) | conductivity/thickness BC | no (Spack) | Apache-2.0 |
| GetDP | DIY .pro | DIY | yes (strong) | yes | thin-shell literature | no (binaries) | GPL-2.0+ |
| NGSolve | DIY | DIY | DIY (TEAM 7) | DIY | DIY | pip | LGPL-2.1 |
| FEniCSx | DIY | DIY | DIY | demos | DIY | conda | LGPL-3.0 |
| MFEM | miniapp | DIY | Joule (transient) | miniapp | DIY | pip (Linux, mac arm64) | BSD-3 |

## Sources

- [1] Palace documentation (stable) — https://awslabs.github.io/palace/stable/ — docs — feature list, solvers, problem types, examples.
- [2] Palace reference: problem formulations — https://awslabs.github.io/palace/stable/reference/ — docs — equations, impedance/thin-layer BCs, Nédélec/RT spaces.
- [3] Palace installation — https://awslabs.github.io/palace/stable/install/ — docs — Spack/containers/CMake; platforms.
- [4] SQDMetal: Open-Source Highly Parallel EM Simulations for Superconducting Circuits (arXiv:2511.01220v2) — https://arxiv.org/html/2511.01220v2 — paper/validation — Palace vs COMSOL/Ansys HFSS/Q3D within 0.3%; DoF and core counts.
- [5] Palace issue #482: CPW results vs other tools — https://github.com/awslabs/palace/issues/482 — issue/validation — PCB CPW S-params vs COMSOL; PEC-trace setup pitfall.
- [6] Palace PR #1168: warn on interior Conductivity boundary as thin sheet — https://github.com/awslabs/palace/pull/1168 — issue — silent thin-sheet behaviour change in 0.19.0.
- [7] Palace issue #1135: time-domain monitors from imported PCB layout — https://github.com/awslabs/palace/issues/1135 — issue — no native PCB import path.
- [8] GitHub REST API repo/release metadata (e.g. https://api.github.com/repos/awslabs/palace , .../ElmerCSC/elmerfem , .../FEniCS/dolfinx , .../mfem/mfem , .../NGSolve/ngsolve , .../NGSolve/netgen) — repo — stars, SPDX licence, release dates (fetched 2026-12-06).
- [9] ElmerCSC/elmerfem repository README — https://github.com/ElmerCSC/elmerfem — repo — install routes and licence badges.
- [10] Elmer licensing policy — https://raw.githubusercontent.com/ElmerCSC/elmerfem/devel/license_texts/ElmerLicensePolicy.md — repo — GPL vs LGPL split; Hypre/Umfpack.
- [11] Elmer Models Manual — https://www.nic.funet.fi/pub/sci/physics/elmer/doc/ElmerModelsManual.pdf — docs — EM solver chapters, A-V formulation, layer BCs.
- [12] WhitneyAVHarmonicSolver.F90 — https://raw.githubusercontent.com/ElmerCSC/elmerfem/devel/fem/src/modules/MagnetoDynamics/WhitneyAVHarmonicSolver.F90 — repo — thin-sheet and skin (layer conductivity) BCs.
- [13] StatElecSolve.F90 — https://raw.githubusercontent.com/ElmerCSC/elmerfem/devel/fem/src/modules/StatElecSolve.F90 — repo — Layer Thickness / Layer Relative Permittivity BCs.
- [14] Elmer forum: Elmer vs COMSOL 3D EM pump discrepancy — https://www.elmerfem.org/forum/viewtopic.php?p=28169 — issue — 3D Elmer/COMSOL mismatch then agreement after fix (search snippet only; 403 on fetch).
- [14b] Electromagnetic transient FE 3D modelling of electrical machines using open-source tools — https://www.researchgate.net/publication/309773046_Electromagnetic_transient_finite_element_3D_modelling_of_electrical_machines_using_open-source_tools — paper — Elmer vs GetDP parallelism (search snippet only).
- [15] Elmer issue #199 "Elmer macOS" — https://github.com/ElmerCSC/elmerfem/issues/199 — issue — long-open macOS build problems (also #197, #678).
- [16] DOLFINx README — https://raw.githubusercontent.com/FEniCS/dolfinx/main/README.md — repo — install routes, pip lacks PETSc.
- [17] DOLFINx demos index — https://docs.fenicsproject.org/dolfinx/main/python/demos.html — docs — only waveguide/scattering EM demos.
- [18] GetDP home page — https://getdp.info/ — docs — element types, GPL-2+, v3.5.0 (2022), platforms.
- [19] ONELAB GitLab API tags (getdp, gmsh) — https://gitlab.onelab.info/api/v4/projects/getdp%2Fgetdp/repository/tags — repo — GetDP 4.0.0 rc tags; gmsh 4.15.2.
- [20] Desmoort et al. 2017, surface impedance BC in a-v magnetodynamic FEM — https://orbi.uliege.be/bitstream/2268/259086/1/2017_desmoort_surface.pdf — paper — SIBC + circuits to avoid meshing conductors (search snippet only).
- [21] MFEM electromagnetics miniapps — https://mfem.org/electromagnetics/ — docs — Volta/Tesla/Maxwell/Joule; AMG/AMS/ADS.
- [22] PyPI JSON / conda-forge API (e.g. https://pypi.org/pypi/ngsolve/json , https://api.anaconda.org/package/conda-forge/fenics-dolfinx) — repo — versions, wheels, licences.
- [23] NGSolve TEAM Problem 7 — https://ngsolve.github.io/TEAM-problems/TEAM-7/team7.html — validation — HCurl order-5 eddy-current solve vs TEAM 7 reference curves.
- [24] OpenParEM repo/site — https://github.com/OpenParEM/OpenParEM , https://openparem.org — repo/docs — scope, GPL-3.0+, v2.2.1.
- [25] Marot, Pellerin, Remacle, "One machine, one minute, three billion tetrahedra" — https://arxiv.org/abs/1805.08831 — paper — gmsh HXT meshing speed.
- [26] COMSOL ECAD Import guide: Preparing PCB Geometries — https://doc.comsol.com/6.4/doc/com.comsol.help.ecad/ecad_ug_function.5.05.html — docs — high-aspect-ratio PCB meshing needs layer-wise swept meshes.
- [27] KiCad forum: KiCad FEM Funding — https://forum.kicad.info/t/kicad-fem-funding/72058 — issue — NLnet-funded KiCad multiphysics, solver unnamed.
- [28] FieldForge — https://github.com/0xSufi/fieldforge — repo — KiCad→gmsh prism/SIBC→Palace emitter, Palace solve not yet run.
