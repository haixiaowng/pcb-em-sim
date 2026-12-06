# Sources for the PCB EM simulator approaches report

Compiled 2026-12-06 by job J1. Each entry: title — link — kind — what it supports.
Repository metadata (stars, releases, licences) was read from the GitHub REST API, PyPI JSON and conda-forge on
2026-12-06. Entries marked *(snippet)* were seen only in a search-engine result or a page that refused automated
fetching; numbers taken from them are marked UNVERIFIED in the report. Kinds: docs, paper, benchmark, repo, issue, validation.

## 3D FEM and meshing
- [S1] AWS Palace documentation (stable) — https://awslabs.github.io/palace/stable/ — docs — feature list: eigenmode, driven, transient, electrostatic, magnetostatic; high-order FEM, GPU, AMG.
- [S2] Palace reference: problem formulations — https://awslabs.github.io/palace/stable/reference/ — docs — equations, impedance/thin-layer (finite-thickness) boundary conditions.
- [S3] Palace installation — https://awslabs.github.io/palace/stable/install/ — docs — Spack/containers/CMake only; Linux, macOS; Windows via WSL.
- [S4] SQDMetal: open-source highly parallel EM simulations for superconducting circuits (arXiv:2511.01220v2) — https://arxiv.org/html/2511.01220v2 — validation — Palace vs COMSOL / Ansys HFSS / Q3D within 0.3 %; 24.5 M DoF, 105 CPUs.
- [S5] Palace issue #482: CPW results vs other tools — https://github.com/awslabs/palace/issues/482 — issue/validation — PCB CPW S-parameters vs COMSOL; PEC-trace setup pitfall.
- [S6] Palace PR #1168: thin-sheet behaviour change in 0.19.0 — https://github.com/awslabs/palace/pull/1168 — issue — silent result change (1.42 → 0.86 dB/cm).
- [S7] Palace issue #1135: imported PCB layout — https://github.com/awslabs/palace/issues/1135 — issue — no native PCB import path.
- [S8] ElmerCSC/elmerfem repository — https://github.com/ElmerCSC/elmerfem — repo — releases 26.1/26.2(.1) 2026, install routes.
- [S9] Elmer licensing policy — https://raw.githubusercontent.com/ElmerCSC/elmerfem/devel/license_texts/ElmerLicensePolicy.md — repo — LGPL library vs GPL modules.
- [S10] Elmer Models Manual — https://www.nic.funet.fi/pub/sci/physics/elmer/doc/ElmerModelsManual.pdf — docs — StatElec, StatCurrent, WhitneyAV(Harmonic), VectorHelmholtz solvers.
- [S11] Elmer WhitneyAVHarmonicSolver.F90 — https://raw.githubusercontent.com/ElmerCSC/elmerfem/devel/fem/src/modules/MagnetoDynamics/WhitneyAVHarmonicSolver.F90 — repo — thin-sheet and layer-conductivity (surface impedance) BCs.
- [S12] Elmer StatElecSolve.F90 — https://raw.githubusercontent.com/ElmerCSC/elmerfem/devel/fem/src/modules/StatElecSolve.F90 — repo — Layer Thickness / Layer Relative Permittivity BCs.
- [S13] Elmer issue #199 "Elmer macOS" — https://github.com/ElmerCSC/elmerfem/issues/199 — issue — long-open macOS build problems (also #197, #678).
- [S14] DOLFINx README — https://raw.githubusercontent.com/FEniCS/dolfinx/main/README.md — repo — install routes; pip lacks PETSc.
- [S15] DOLFINx demos — https://docs.fenicsproject.org/dolfinx/main/python/demos.html — docs — only waveguide/scattering EM demos, no magnetostatics demo.
- [S16] GetDP home page — https://getdp.info/ — docs — conforming nodal/edge/face elements, GPL-2.0-or-later, v3.5.0 (2022).
- [S17] ONELAB GitLab tags (GetDP) — https://gitlab.onelab.info/api/v4/projects/getdp%2Fgetdp/repository/tags — repo — GetDP 4.0.0 release candidates 2025-2026.
- [S18] Desmoort et al. 2017, surface impedance BC in a-v magnetodynamics — https://orbi.uliege.be/bitstream/2268/259086/1/2017_desmoort_surface.pdf — paper — SIBC avoids meshing conductors *(snippet)*.
- [S19] MFEM electromagnetics miniapps — https://mfem.org/electromagnetics/ — docs — Volta, Tesla, Maxwell, Joule miniapps; AMG/AMS.
- [S20] NGSolve TEAM Problem 7 — https://ngsolve.github.io/TEAM-problems/TEAM-7/team7.html — validation — HCurl order-5 eddy-current solve vs TEAM 7 reference curves (qualitative).
- [S21] NGSolve on PyPI — https://pypi.org/pypi/ngsolve/json — repo — pip wheels for Linux/macOS/Windows, LGPL-2.1.
- [S22] OpenParEM repository — https://github.com/OpenParEM/OpenParEM — repo — full-wave 2D/3D FEM, GPL-3.0-or-later.
- [S23] Marot, Pellerin, Remacle: One machine, one minute, three billion tetrahedra — https://arxiv.org/abs/1805.08831 — paper — gmsh HXT meshing speed.
- [S24] COMSOL ECAD Import guide: preparing PCB geometries — https://doc.comsol.com/6.4/doc/com.comsol.help.ecad/ecad_ug_function.5.05.html — docs — high-aspect-ratio PCB layers need layer-wise swept meshing.
- [S25] KiCad forum: KiCad FEM funding (NLnet) — https://forum.kicad.info/t/kicad-fem-funding/72058 — issue — KiCad-native multiphysics planned, solver unnamed.
- [S26] FieldForge — https://github.com/0xSufi/fieldforge — repo — KiCad → gmsh prism/SIBC → Palace emitter, not yet solved.

## 2D / 2.5D tools and closed-form models
- [S27] Qucs technical documentation: microstrip — https://qucs.sourceforge.net/tech/node75.html — docs — Hammerstad-Jensen 0.01/0.03 % (Z0) and 0.2 % (eps_eff); Kirschning-Jansen 0.6 %.
- [S28] Qucs technical documentation: coupled microstrip — https://qucs.sourceforge.net/tech/node77.html — docs — Kirschning-Jansen coupled 0.6 % static; H-J coupled 0.8/0.3 %.
- [S29] Hammerstad & Jensen 1980, Accurate models for microstrip CAD (IEEE Xplore) — https://ieeexplore.ieee.org/document/1124303 — paper — formula source, DOI 10.1109/MWSYM.1980.1124303.
- [S30] scikit-rf MLine documentation — https://scikit-rf.readthedocs.io/en/latest/skrf/media/generated/skrf.media.mline.MLine.html — docs — closed-form microstrip models, 3-skin-depth warning.
- [S31] KiCad 9 PCB Calculator manual — https://docs.kicad.org/9.0/en/pcb_calculator/pcb_calculator.html — docs — Atwater / Kirschning-Jansen formulas, no field solver.
- [S32] F4INX: microstrip formulas comparison — https://f4inx.github.io/posts/microstrip-formulas-comparison.html — benchmark — IPC-2141 up to 44 % vs H-J; Wheeler within 0.6 %.
- [S33] Bogatin, Signal and Power Integrity – Simplified 3e, §7.17 — https://www.informit.com/articles/article.aspx?p=2916283&seqNum=17 — benchmark — IPC formula off by up to 25 % at low impedance vs field solver.
- [S34] LearnEMC / Clemson microstrip calculator — https://learnemc.com/ext/calculators/pcb-tl/microstrip.html — validation — IPC-2251 formula deviation vs 2D field solver table.
- [S35] Altium: clearing up trace impedance calculators — https://resources.altium.com/p/clearing-up-trace-impedance-calculators-and-formulas — docs — IPC vs Wheeler, ~1 GHz limit of lossless formulas.
- [S36] Cohn 1954, characteristic impedance of the shielded-strip line (record) — https://manuscript.isc.ac/Inventory/49/873922.htm — paper — exact zero-thickness stripline; 1.2 % approximations.
- [S37] Ruehli 1972, inductance calculations in a complex IC environment — https://doi.org/10.1147/rd.165.0470 — paper — partial inductance concept (PEEC basis).
- [S38] Kovacevic-Badstuebner et al. 2021, partial-inductance formula accuracy (ETH) — https://www.research-collection.ethz.ch/entities/publication/00342fb5-9ba4-4c68-8594-47f3e5e8826e — paper — closed-form numerical errors, <0.1 % strategy.
- [S39] Dowell 1966, eddy currents in transformer windings — https://www.doi.org/10.1049/PIEE.1966.0236 — paper — 1D AC-resistance model.
- [S40] Skin effect (Wikipedia) — https://en.wikipedia.org/wiki/Skin_effect — docs — skin depth formula, 65.2 µm in Cu at 1 MHz.
- [S41] atlc home page — https://atlc.sourceforge.net/ — docs — finite-difference bitmap Laplace solver, status.
- [S42] atlc accuracy page — https://sources.debian.org/data/main/a/atlc/4.6.1-6/docs/html-docs/accuracy.html — validation — 48 tests, max 3.05 %, stripline −0.18 %.
- [S43] TNT/MMTL user guide (BEM MMTL) — https://mmtl.sourceforge.net/user-guide/node8.html — docs — MoM/BEM quasi-TEM L/C matrices, ~5 GHz.
- [S44] OpenParEM home — https://openparem.org/ — docs — OpenParEM2D full-wave port solver, GPL-3.0-or-later.
- [S45] EMerge — https://github.com/FennisRobert/EMerge — repo — Python FEM Helmholtz with Gerber/ODB++ import, GPL-2.0.
- [S46] js_2d_fields and blog — https://github.com/Ttl/js_2d_fields — repo — browser 2D RLGC solver with roughness, GPL-3.0.
- [S47] FEMM download page — https://www.femm.info/wiki/Download — docs — FEMM 4.2 Windows builds, Aladdin licence.
- [S48] FEMM wiki: Linux support — https://sourceforge.net/p/femm/wiki/Linux%20Support — docs — FEMM 4.2 under Wine works at native speed (old test).
- [S49] femm-qt (FEMM 5) — https://github.com/dcm3c/femm-qt — repo — native Linux/macOS port, MIT app + GPL-3.0 solvers, released 2026-12-06.
- [S50] xfemm wiki — https://sourceforge.net/p/xfemm/wiki — docs — Linux command-line FEMM port.
- [S51] Agros2D — https://github.com/hpfem/agros2d — repo — hp-FEM electrostatics/current/magnetics, GPL.
- [S52] Bempp — https://bempp.com/ — docs — Python BEM (Laplace/Helmholtz/Maxwell), MIT.
- [S53] necpp — https://github.com/tmolteno/necpp — repo — NEC-2 thin-wire MoM, GPL.
- [S54] Sonnet Lite licence — https://sonnetsoftware.com/products/lite/license.html — docs — bans publishing comparisons; 64 MB, 6 ports.
- [S55] scikit-fem documentation and examples — https://scikit-fem.readthedocs.io/en/latest/listofexamples.html — docs — pure-Python FEM, Example 35 coax L′, C′, Z0.
- [S56] KiPI README — https://raw.githubusercontent.com/drewsum/KiPI/main/README.md — repo — KiCad DC IR drop FEM, 645k unknowns in 1.2-8 s, GPL-3.0.
- [S57] KiPI vs HyperLynx PI comparison — https://drewsum.github.io/KiPI/hyperlynx-comparison.html — validation — DC drop within ±0.13 mV, PDN |Z| within 1.5 %.
- [S58] KiCad forum: Z0 Suite test release — https://forum.kicad.info/t/z0-suite-0-99-3-a-test-release-of-an-impedance-and-signal-analysis-plugin-for-kicad-10/72139 — issue — unvalidated KiCad impedance/IR plugin.
- [S59] Saturn PCB Toolkit — https://saturnpcb.com/saturn-pcb-toolkit/ — docs — Windows freeware calculator, Wadell/IPC formulas.

## FDTD
- [S60] openEMS changelog (0.37.0, 2026-10-09) — https://docs.openems.de/en/stable/changelog/openEMS.html — docs — version, Python port classes.
- [S61] openEMS COPYING — https://github.com/thliebig/openEMS/blob/master/COPYING — repo — GPL-3.0.
- [S62] CSXCAD COPYING — https://github.com/thliebig/CSXCAD/blob/master/COPYING — repo — LGPL-3.0.
- [S63] PyPI openEMS placeholder — https://pypi.org/project/openEMS/ — docs — "Not on PyPI yet", source install.
- [S64] openEMS install requirements — https://docs.openems.de/en/stable/install/requirements.html — docs — Homebrew formula broken; manual macOS build.
- [S65] openEMS mesh concept — https://docs.openems.de/en/stable/concepts/mesh.html — docs — FDTD unsuitable for a 10 cm board at 1 MHz (CFL).
- [S66] openEMS FAQ — https://docs.openems.de/en/stable/faq.html — docs — timestep, sheet/volume conductor rules.
- [S67] openEMS properties (thin conducting sheet) — https://docs.openems.de/en/stable/concepts/properties.html — docs — behavioural sheet-loss model, no roughness.
- [S68] openEMS simulation page — https://docs.openems.de/en/stable/concepts/simulation.html — benchmark — 181,300 cells at 111 MCells/s.
- [S69] openEMS-Project macOS issues — https://github.com/thliebig/openEMS-Project/issues?q=is%3Aissue+macOS — issue — #453, #444, #442 build problems.
- [S70] openEMS discussion #299 (stripline vs HFSS) — https://github.com/thliebig/openEMS-Project/discussions/299 — issue — FDTD vs FEM discrepancy, PML-port pitfall.
- [S71] antmicro/gerber2ems — https://github.com/antmicro/gerber2ems — repo — Gerber→openEMS, Apache-2.0, "simulating an entire PCB is extremely resource-intensive".
- [S72] Antmicro blog, SI flow improvements (2025) — https://antmicro.com/blog/2025/07/recent-improvements-to-antmicros-signal-integrity-simulation-flow — validation — qualitative VNA agreement, 2x grid → >8x time.
- [S73] pyems — https://github.com/matthuszagh/pyems — repo — openEMS Python front end, GPL-3.0.
- [S74] pcbmodelgen — https://github.com/jcyrax/pcbmodelgen — repo — KiCad→openEMS Octave models, GPL-3.0.
- [S75] MEEP FAQ — https://meep.readthedocs.io/en/latest/FAQ/ — docs — no non-uniform grid; statics inefficient in FDTD.
- [S76] conda-forge pymeep — https://anaconda.org/conda-forge/pymeep — docs — v1.36.0 Linux/macOS builds.
- [S77] MEEP COPYRIGHT — https://github.com/NanoComp/meep/blob/master/COPYRIGHT — repo — GPL-2.0-or-later.

## PEEC
- [S78] ediloren/FastHenry2 — https://github.com/ediloren/FastHenry2 — repo — FastHenry 3.0.1 source branches (used in the trial).
- [S79] FastHenry induct.h MIT notice — https://github.com/ediloren/FastHenry2/blob/master/src/fasthenry/induct.h — repo — internal noncommercial use only, no redistribution.
- [S80] FastFieldSolvers FastHenry2 page — https://www.fastfieldsolvers.com/fasthenry2.htm — docs — features, reduced-order model.
- [S81] Whiteley Research free software — http://www.wrcad.com/freestuff.html — docs — FastHenry 3.0wr (2024) for macOS/Linux, FastCap 2.0wr.
- [S82] ediloren/FasterCap — https://github.com/ediloren/FasterCap — repo — 2D/3D capacitance extraction, LGPL-2.1-or-later.
- [S83] otvam/pypeec README — https://github.com/otvam/pypeec — repo — FFT voxel PEEC, DC+AC, no capacitance, MPL-2.0.
- [S84] PyPEEC documentation: method — https://pypeec.otvam.ch/content/method.html — docs — PEEC pros/cons, dense mutual inductance, FFT.
- [S85] Guillod & Sullivan, PyPEEC, JOSS 10(113):6644 (2025) — https://doi.org/10.21105/joss.06644 — paper — PyPEEC reference.
- [S86] PyPI pypeec — https://pypi.org/project/pypeec/ — docs — v5.8.0, Python ≥3.10.
- [S87] Ruehli 1974, equivalent circuit models for 3D multiconductor systems — https://bibbase.org/network/publication/ruehli-equivalentcircuitmodelsforthreedimensionalmulticonductorsystems-1974 — paper — PEEC origin.
- [S88] FastHenry user guide (Kamon, Smithhisler, White) — https://www.fastfieldsolvers.com/Download/FastHenry_User_Guide.pdf — docs — .inp format, multipole method.
- [S89] gan-loop-robust — https://github.com/Raheeb223/gan-loop-robust — validation — FastHenry vs analytic 0.01-0.25 %, vs FEA 0.9-2.6 %, vs openEMS 0.4-5.2 % (not peer reviewed).
- [S90] fl4p/dcdc-parasitics — https://github.com/fl4p/dcdc-parasitics — repo — KiCad → FastHenry extractor in Python.
- [S91] Letellier et al., PCB power-loop stray inductance in GaN applications, IEEE TPEL 2018 — https://www.researchgate.net/publication/324511689 — paper — VNA-validated loop L *(snippet)*.
- [S92] Numerical inductance calculations based on first principles, PLOS One 2014 — https://journals.plos.org/plosone/article?id=10.1371%2Fjournal.pone.0111643 — paper — FastHenry vs exact errors *(snippet)*.

## Surrogates, LLM pipelines, hybrid commercial tools
- [S93] Fast PDN impedance prediction using deep learning (arXiv:2106.10693) — https://arxiv.org/abs/2106.10693 — paper — 1 M-board BEM training set, 0.1 s, >100x faster than BEM.
- [S94] TraceFormer (DAC 2024) metadata — https://api.crossref.org/works/10.1145%2F3649329.3658484 — paper — transformer S-parameter surrogate *(numbers snippet)*.
- [S95] TUHH SI/PI database for ML — https://www.tet.tuhh.de/?p=6048 — benchmark — 25,594 SI + 135,685 PI samples, non-commercial.
- [S96] Regression algorithms for crosstalk (KSII TIIS 2024) — https://koreascience.kr/article/JAKO202421243270778.page?lang=en — paper — 302,500 samples, R² > 0.9, straight lines only.
- [S97] NeurOLight — https://arxiv.org/abs/2209.10098 — paper — neural operator for Maxwell, ~100x faster.
- [S98] Data-aware FNO for photonic time-domain simulation — https://arxiv.org/abs/2508.17238 — paper — 11x speed-up, ~95 % accuracy.
- [S99] PINNs for unsteady Maxwell equations — https://arxiv.org/abs/2504.12144 — paper — PINN limits with inhomogeneous media.
- [S100] Ansys SimAI — https://ansys.synopsys.com/products/simai — docs — 30-100 training runs; always returns a result (silent extrapolation).
- [S101] FEABench (arXiv:2504.06260) — https://arxiv.org/abs/2504.06260 — benchmark — LLM→COMSOL: 88 % executable, few correct values.
- [S102] MechAgents — https://arxiv.org/abs/2311.08166 — paper — LLM agents writing/running FEM code.
- [S103] HWE-Bench (arXiv:2603.18102) — https://arxiv.org/abs/2603.18102 — benchmark — board-level hardware tasks, best pass rate 8.15 %.
- [S104] DRCY: agentic hardware design reviews — https://arxiv.org/abs/2603.15672 — paper — datasheet-grounded LLM review.
- [S105] EEE-Bench — https://arxiv.org/abs/2411.01492v2 — benchmark — 2,860 EE problems, 19.5-46.8 % without tools.
- [S106] SciBench — https://arxiv.org/abs/2307.10635 — benchmark — best 43.22 % on college physics/chemistry/maths.
- [S107] AnalogXpert — https://export.arxiv.org/abs/2412.19824 — paper — 40 %/23 % vs 3 % circuit-design success.
- [S108] Ansys HFSS Regions in SIwave (Microwaves & RF) — https://www.mwrf.com/technologies/embedded/software/article/21849451/ansys-advanced-simulation-feature-combines-best-of-both-worlds — docs — hybrid 3D FEM + MoM, differences above 10 GHz.
- [S109] Ansys SIwave — https://ansys.synopsys.com/products/electronics/ansys-siwave — docs — impedance/crosstalk scanning, ODB++ import.
- [S110] Siemens HyperLynx advanced solvers — https://www.siemens.com/en-us/products/pcb/hyperlynx/advanced-solvers/ — docs — quasi-static / hybrid / full-wave tiers.
- [S111] Siemens HyperLynx DRC — https://www.siemens.com/en-us/products/pcb/hyperlynx/electrical-design-rule-check/ — docs — 90+ EMC/SI/PI rules.
- [S112] Altium Power Analyzer by Keysight — https://www.altium.com/documentation/altium-designer/analyzing-pcb/pi-analysis/power-analyzer-keysight — docs — DC-only PI.
- [S113] Simbeor (MathWorks connection page) — https://www.mathworks.com/products/connections/product_detail/simbeor.html — docs — quasi-static + 3D planar + 3D FEM solver set.
- [S114] kicad-happy — https://github.com/aklofas/kicad-happy — repo — 44 heuristic EMC rule checks for KiCad, MIT.
- [S115] Keysight SIPro/PIPro data sheet — https://www.keysight.com/us/en/assets/7018-05074/data-sheets/5992-1291.pdf — docs — composite EM, "fraction of full-wave time".
- [S116] LearnEMC: commercial EMC rule checkers — https://www.learnemc.com/commercial-emc-rule-checkers — docs — rule-checker landscape and limits.

## PCB input, datasheets, reference-model scripting, example boards
- [S117] gerbonara — https://gerbolyze.gitlab.io/gerbonara/ — docs — Gerber/Excellon/IPC-356 read-write, Apache-2.0, 1.6.3.
- [S118] pygerber on PyPI — https://pypi.org/pypi/pygerber/json — repo — MIT, 2.4.3 (2025).
- [S119] pcb-tools (archived) — https://github.com/curtacircuitos/pcb-tools — repo — archived 2024, no maintainer.
- [S120] kiutils on PyPI — https://pypi.org/pypi/kiutils/json — repo — KiCad 6+ parser, GPL-3.0, 1.4.8 (2024).
- [S121] kicad-python (kipy) on PyPI — https://pypi.org/pypi/kicad-python/json — repo — official KiCad IPC-API bindings, MIT, 0.9.3.
- [S122] KiCad pcbnew Python bindings (dev docs) — https://dev-docs.kicad.org/en/apis-and-binding/pcbnew/ — docs — SWIG deprecated in 9.0, removed in 11.0.
- [S123] KiCad 8.0.0 release — https://www.kicad.org/blog/2024/02/Version-8.0.0-Released/ — docs — IPC-2581 export.
- [S124] KiCad 9.0.0 release — https://www.kicad.org/blog/2025/02/Version-9.0.0-Released/ — docs — ODB++ export, IPC API.
- [S125] Ucamco Gerber downloads — https://www.ucamco.com/en/gerber/downloads — docs — Gerber X2 layer format and job-file (stackup) specs.
- [S126] IPC-2581C table of contents — https://www.ipc.org/TOC/IPC-2581C-toc.pdf — docs — spec is paid.
- [S127] ODBPy (ODB++ parser) — https://github.com/ulikoehler/ODBPy — repo — alpha-quality Python ODB++ parser.
- [S128] pdfplumber on PyPI — https://pypi.org/pypi/pdfplumber/json — repo — MIT, page numbers and bboxes.
- [S129] PyMuPDF on PyPI — https://pypi.org/pypi/PyMuPDF/json — repo — AGPL-3.0 or commercial.
- [S130] Docling document model — https://docling-project.github.io/docling/concepts/docling_document/ — docs — provenance and bounding boxes, MIT.
- [S131] marker — https://github.com/datalab-to/marker — repo — Apache-2.0 code, restricted model-weight licence.
- [S132] Claude PDF support — https://platform.claude.com/docs/en/build-with-claude/pdf-support — docs — 600-page limit, page images + text.
- [S133] Claude citations — https://platform.claude.com/docs/en/build-with-claude/citations — docs — page_location citations with cited_text.
- [S134] Benchmarking LLMs for safety-data-sheet extraction (arXiv:2606.11204) — https://arxiv.org/abs/2606.11204 — benchmark — 79-84 % field accuracy.
- [S135] MPh (Python scripting for COMSOL) documentation — https://mph.readthedocs.io/en/stable/ — docs — MPh 1.4.0, MIT, Python ≥3.10, drives COMSOL via its Java API.
- [S136] PyAEDT documentation — https://aedt.docs.pyansys.com/version/stable/ — docs — PyAEDT 1.11.0, MIT, Python ≥3.12, Maxwell/Q3D/HFSS scripting.
- [S137] LibreSolar MPPT 2420 HC — https://github.com/LibreSolar/mppt-2420-hc — repo — 4-layer 100 x 100 mm 20 A buck, CERN-OHL-W-2.0.
- [S138] LibreSolar MPPT 1210 HUS — https://github.com/LibreSolar/mppt-1210-hus — repo — 2-layer buck, CERN-OHL-W-2.0.
- [S139] Olimex ESP32-POE — https://github.com/OLIMEX/ESP32-POE — repo — 4-layer, TX4138 + TPS62A02A bucks, Apache-2.0 hardware.
- [S140] MCH2022 badge hardware — https://github.com/badgeteam/mch2022-badge-hardware — repo — 4-layer, SY8079 bucks, CERN-OHL-P.
- [S141] Antmicro Kria K26 devboard — https://github.com/antmicro/kria-k26-devboard — repo — 8-layer, AP62301/RT6236A, Apache-2.0.
- [S142] TI LM5107 datasheet — https://www.ti.com/lit/ds/symlink/lm5107.pdf — docs — half-bridge driver on board S137.
- [S143] TI LMR16006 datasheet — https://www.ti.com/lit/ds/symlink/lmr16006.pdf — docs — auxiliary buck on board S137.
- [S144] TI TPS62A02A datasheet — https://www.ti.com/lit/ds/symlink/tps62a02a.pdf — docs — 3.3 V buck on board S139.
- [S145] gmsh — https://gmsh.info/ — docs — mesher used in all FEM trials, GPL-2.0-or-later.
