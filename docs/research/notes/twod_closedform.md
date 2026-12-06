# 2D / 2.5D field solvers and closed-form models for PCB EM analysis

Research notes, 2026-12-06. Scope: (A) cross-section / 2D / 2.5D / BEM-MoM / KiCad-native tools; (B) closed-form and empirical formulas. Numbers come with a source `[n]`. "UNVERIFIED" means the figure was not confirmed against a primary source. Repository dates and licences come from the GitHub REST API and PyPI JSON, queried 2026-12-06 [27].

**Key point up front.** No tool in this scope covers all the physics needed for a full 3D board. The 2D tools give per-unit-length RLGC for impedance and crosstalk, and 2D magnetics for cross-section eddy-current R(f)/L(f). Closed-form formulas are good enough for screening or as reference checks within their stated ranges. KiPI is the one open tool that does a board-level DC IR drop on real PCB files.

---

## PART A: 2D / 2.5D tools

### A1. atlc (Arbitrary Transmission Line Calculator)
- **How it works:** Finite-difference Laplace solver. The cross-section is drawn as a colour-coded bitmap: red = live conductor, green = ground, other colours = dielectrics [18][19].
- **Physics:** Electrostatics only, quasi-TEM. Gives Z0, plus even/odd/differential/common-mode impedances for couplers [18]. No conductor or dielectric loss, no R(f).
- **Accuracy:** The author's validation page reports: "Out of 48 tests, the higest error measured is 3.05%". For coax, "The largest error for the coaxial cables is only 0.244 %". Symmetric stripline at 50 Ω: "-0.181%, when using a grid 1134x201". Errors rise to +1.7% at 200 Ω and +4.4% at 400 Ω. Rule of thumb: "try to keep any critital dimension to at least 25 pixels" [19].
- **Speed:** Coax took 11 s to 1 min 28 s and stripline up to 12 h 20 min, on a "Sun Ultra 80 with 4 x 450 MHz" [19]. A modern CPU would be much faster, but the method scales badly with resolution.
- **PCB input:** None. You have to draw a bitmap by hand or generate one from a script.
- **Maturity:** Last real development was around 2004 [18]. It is still packaged in Debian (4.6.1) [19].
- **Licence:** GPL-2.0-only (SourceForge listing, seen in search). **Platforms:** UNIX/Linux/macOS [18].
- **Effort/risk:** Low effort, but it is a dead project. Most useful as an independent cross-check, not as an engine.

### A2. TNT / MMTL (Mayo Clinic SPPDG)
- **How it works:** "uses the Method of Moments (MOM) technique to quickly compute capacitance and inductance parameters" for multilayer, multiconductor cross-sections. Tcl/Tk GUI [20].
- **Physics:** "BEM MMTL is loss free, and makes use of the so-called 'Quasi-TEM' assumptions". It "does not use the dielectric loss tangent or the conductor conductivity". R0/Rs are estimated with formulas only for the W-element export [20]. Outputs are L and C matrices for N conductors, so crosstalk is supported.
- **Accuracy:** "For typical printed circuit board (PCB) geometries, BEM MMTL should be accurate up to about 5 GHz" [20]. I found no published error-vs-reference numbers (UNVERIFIED).
- **PCB input:** Hand-entered stackup and cross-section.
- **Maturity:** The GitHub forks (corecode/mmtl-tnt, fuesika/mmtl) were last pushed in Jan/Feb 2015 [27]. A WebAssembly fork of the BEM solver exists on notabug (seen in search).
- **Licence:** GPL-2.0 [27]. **Platforms:** Linux (needs old Tcl/Tk/Itcl).
- **Effort/risk:** Its multi-conductor BEM kernel is a reasonable reference. Build rot is a real risk.

### A3. OpenParEM2D (Brian Young)
- **How it works:** "full-wave, frequency-domain solution of Maxwell's equations" using FEM with high-order elements, adaptive refinement and MPI. Built on MFEM, PETSc and SLEPc [22][23].
- **Physics:** Full-wave 2D modal solver. Gives propagation constant, Z0, dielectric loss, conductor loss, surface-roughness loss, and higher-order modes [22]. It also serves as the port solver for OpenParEM3D.
- **Accuracy:** The repo ships a "detailed accuracy document" for each solver [23]. I did not read it, so numbers are UNVERIFIED. A search snippet mentions a regression suite of "21,586 individual tests across 27 cases" (UNVERIFIED).
- **PCB input:** "given a mesh and setup text files" [23]. No Gerber/KiCad import.
- **Maturity:** Active. Release 2.2.2 on 2026-12-03, 38 stars [27].
- **Licence:** GPL-3.0-or-later [22]. **Platforms:** Linux. macOS is UNVERIFIED.
- **Effort/risk:** Heavy MPI/PETSc dependency chain. It is a strong option for a full-wave 2D reference if lossy RLGC(f) is needed.

### A4. js_2d_fields (Henrik Forstén)
- **How it works:** Runs in the browser. Quasi-static finite-difference solver plus a full-wave eigenmode solver (gmsh), both compiled to WASM, with adaptive meshing [25].
- **Physics:** Z0, εeff, full RLGC, skin effect, Gradient-model roughness, dielectric loss. Exports .s2p/.s4p for single and differential microstrip, stripline and GCPW [25].
- **Accuracy:** Qualitative only. The README says "close agreement with small error in typical use cases". The blog (2026-01-27) says stripline roughness loss "matches very well" with measurement. It gives no percentages [25].
- **Maturity:** Last push 2026-12-05, no releases, 38 stars [27]. **Licence:** GPL-3.0 [27].
- **Effort/risk:** A good model of what a "2D RLGC + loss" module should output. Using it from Python would mean porting.

### A5. EMerge
- **How it works:** "a python based FEM EM library for the time harmonic helmholtz formulation". Uses gmsh meshing, direct solvers, and Rust kernels (SPARTA) [24].
- **Physics:** 3D full-wave frequency domain (RF, antennas, "signal propagation through PCBs"). It is not MoM and not quasi-static [24].
- **Accuracy:** I found no benchmarks in the README (UNVERIFIED).
- **PCB input:** Gerber and ODB++ through the optional `emcad` extra, DXF through `dxf` [24].
- **Maturity:** v3.0.0 GitHub release on 2026-11-04. PyPI has 3.0.10 (2026-11-19), which requires Python >=3.10,<3.14. 324 stars [24][27].
- **Licence:** GPL-2.0 [27]. **Platforms:** Linux x86-64/ARM64, macOS, Windows [24].
- **Effort/risk:** This is the closest open Python full-wave option with PCB import. Its accuracy is unproven.

### A6. scikit-rf
- **How it works:** S-parameter and network toolkit. The `MLine` media class uses closed-form models: quasi-static `hammerstadjensen` (default), `schneider`, `wheeler`; dispersion `kirschningjansen` (default), `kobayashi`, `yamashita`, and others. Dielectrics use a Djordjevic-Svensson wideband Debye model [5].
- **Physics:** Lines and networks only. The MLine page mentions no numerical field solver [5]. It warns: "When the thickness of the strip is smaller than 3 skin depth, the losses model gives over-optimistic results" [5].
- **Maturity/licence:** v2.3.0 on 2026-12-01, BSD-3-Clause, 976 stars, Python >=3.10 [27].
- **Role:** Post-processing (Touchstone, de-embedding, TDR) and a source of the closed-form models in Part B.

### A7. KiCad PCB Calculator (KiCad 9), Transcalc / Qucs
- **How it works:** Closed-form models only. The KiCad microstrip uses Atwater (1989). Coupled microstrip uses Atwater, Kirschning & Jansen (1984), Jansen (1978) and March (1981). The calculator is "heavily based" on Transcalc. Track width uses IPC-2221 [6].
- **Field solver:** None mentioned [6]. The only accuracy note is that the models are "frequency-dependent, so they disagree with simpler models at high enough frequencies" [6].
- The Qucs technical documentation [1][2] is the best open derivation and accuracy reference for these formulas (see Part B).
- **Licence:** KiCad is GPL-3.0-or-later (UNVERIFIED for the calculator module specifically).

### A8. KiCad-native SI/PI plugins
- **KiPI** [28]:
  - **Method:** Meshes copper with Triangle and solves DC conduction with FEM. Also has an AC PDN impedance mode and a coupled-noise mode.
  - **Input:** `.kicad_pcb` (KiCad 7–10), ODB++, HyperLynx `.hyp`.
  - **Speed:** On a 645k-unknown rail, one solve drops "from about 8 s to 1.2 s" with PARDISO.
  - **Validation vs HyperLynx PI** on a 4-layer 80×49 mm board [28]:
    - Copper-only rails "agree within ±0.07 mV".
    - The largest difference over 76 pins is ±0.13 mV after scaling series R by 1.020.
    - PDN |Z| agrees "within 1.5%" from 1 kHz to 170 kHz.
    - Hot-spot temperature: KiPI 31.7 °C vs HyperLynx 28.5 °C.
  - **Licence:** GPL-3.0. Triangle has a non-commercial licence clause [28].
  - **Platforms:** Windows/Linux/macOS, Python 3.10–3.13.
  - **Status:** v1.0.2 "stable", 144 stars [28].
- **kicad-zone-resistance ("Fill Resistance", B4L)** [29]:
  - Multi-layer finite-difference DC resistance and PDN maps, KiCad 10.0.1+.
  - Author's accuracy claim: "within 20% of measured values with a micro-ohm meter".
  - Licence: not stated.
- **Z0 Suite (KiCad 10, test release 0.99.3, Oct 2026)** [29]:
  - Covers impedance, crosstalk, TDR and IR drop.
  - The author says "the results are estimates; they have not been validated against measurements or against a commercial solver."
- **kicad-irdrop (firedanceio):** Open DC IR-drop tool, also sold as a hosted service. Seen in search only (UNVERIFIED).

### A9. Saturn PCB Toolkit (freeware)
- Closed-form calculators, v8.48. Windows-only in practice; the page refers to the Windows installer and registry [30].
- **Formulas:** Asymmetric stripline uses Wadell's formula (v5.4). There is an option to choose IPC or Wadell formulas (v8.00). Effective εr uses Hammerstad-Jensen. The stripline formula is limited to "0.1 < W/H < 2.0" [30].
- **Licence:** Proprietary freeware EULA. No source code, no Linux.

### A10. 2D magnetics / low-frequency FEM: FEMM 4.2, FEMM 5 (femm-qt), xfemm, Agros
- **FEMM 4.2:**
  - Covers "Magnetics, Electrostatics, Heat Flow, and Current Flow" [26]. Magnetics is static and time-harmonic (eddy currents), 2D planar or axisymmetric [31].
  - Latest stable build is 22 Oct 2023, Windows installers only.
  - "FEMM 4.2 is licensed under the terms of the Aladdin Free Public License" [26]. That is not OSI-approved; SPDX `Aladdin`.
  - **Linux under Wine:** "FEMM 4.2 works correctly with Wine" and "Performance of the program is about the same running on Linux with Wine compared to running natively on Windows." The tests were old: Wine 1.4.1 on Ubuntu 12.10 [32].
  - A WineHQ bug (55809) reports triangle.exe crashing on Wine 8.18 (seen in search, UNVERIFIED).
  - pyfemm on PyPI is 0.1.3 (2021) [27]. femm.info ships 0.1.4 [26].
- **FEMM 5 / femm-qt (new, important):**
  - A Qt port of FEMM 4.2 by FEMM's author: "Builds and runs on Windows, Linux, FreeBSD and macOS".
  - Same four problem classes. Embedded MicroPython. External control over TCP with a pyfemm binding [31].
  - **Licence:** application MIT, solvers GPL-3.0-or-later [31].
  - Release v5.0.20261206, published 2026-12-06. 23 stars, 33 commits [27]. Very young.
  - This removes the Wine dependency, but its maturity is unproven.
- **xfemm:** Linux command-line ports (fmesher/fsolver/fpproc) plus Matlab/Octave. The wiki doesn't mention Python. C++ parts are Aladdin, Matlab parts Apache-2.0 [33].
- **Agros (agros2d):**
  - hp-adaptive FEM built on deal.II, with Python scripting.
  - Fields: electrostatics, electric currents, magnetic (steady, harmonic, transient) [34].
  - GPL; 68 stars, 5,433 commits [34].
  - An arXiv benchmark (2009.04399) compares solvers and says hp-adaptivity "can significantly reduce the task's computational complexity" [35]. I did not extract numeric errors.
- **PCB relevance:** All of these are 2D cross-section tools. They answer "R_ac(f) and L(f) of this trace pair over a plane" or "E-field at this clearance". None can do a whole board. No PCB file input.

### A11. BEM / MoM codes
- **bempp-cl:** Python BEM for "electrostatic, acoustic and electromagnetic problems". PyOpenCL kernels on CPU/GPU, MIT licence [36]. Last release v0.4.2 on 2025-04-01, last push 2026-09-21 [27]. Usable for 3D conductor capacitance (Laplace single layer). Needs custom PCB meshing.
- **NEC2 / necpp:** GPL C++ rewrite of NEC-2 with Python bindings. v2.3.5 on 2026-11-23 [37]. Thin-wire antenna MoM: not suitable for planar copper or dielectric stackups.
- **Sonnet Lite (2.5D planar MoM, proprietary freeware):**
  - Limits: "64MB Analysis Memory Allowed", "Up to 6 Port Circuits", "2 Signal Conductor Levels + Gnd" [38].
  - Licence forbids using it to "publish comparisons to other electromagnetic software products without prior written permission". Also no reverse engineering, and Sonnet can terminate "at any time and for any reason" [38].
  - This **conflicts with the project's plan to publish validation** against COMSOL/Ansys. Windows only.
- I found no maintained open-source planar (2.5D) MoM code for PCBs. Neither EMerge nor openEMS is MoM. "PyMoM" turned up nothing credible (UNVERIFIED absence).

### A12. Python FEM for transmission lines: scikit-fem
- Pure-Python FEM assembly with an H(curl) example [39].
- "Example 35: Characteristic impedance and velocity factor" computes L' and C' for RG316 coax [39].
- scikit-fem 12.0.2 needs Python >=3.10 [27]. BSD-3 (UNVERIFIED from repo).
- A practical base for a custom quasi-static RLGC and MQS cross-section solver in pure Python.
- **Note:** Most current packages here (scikit-rf, scikit-fem, EMerge, KiPI) need Python >=3.10. A 3.9 floor is not realistic [27].

---

## PART B: Closed-form and empirical models

### B1. IPC-2141(A) / IPC-D-317 microstrip and stripline
- **Form:** Simple log formula. Validity "0.1 < w/h < 2.0 and 1 < εr < 15". It gives negative impedance above w/h ≈ 7.5 [7].
- **Error evidence:**
  - Bogatin, compared with a field solver for 10-mil FR4 microstrip: "Near and above 50 Ohms, the agreement is very good", but "for lower impedances, the IPC approximation can be off by as much as 25%" [8].
  - Bogatin on stripline: "for low impedances, the approximation can be off by more than 25%". His advice: "Approximations should not be used when accuracy counts" [8].
  - Against Hammerstad-Jensen as reference: IPC-2141 error up to **44%**, mostly for u > 2, and under 2.1% in the 50 Ω range [7]. This is a blog comparison against H-J, not against a field solver.
  - Clemson/LearnEMC (IPC-2251 draft formulas vs a 2D field solver, εr=4, h=30 mil): Z0 "within 2%" for 0.2<w/h<1.5, "within 5%" for 1.5–2.0, "within 10%" for 2.0–2.7, "within 15%" for 2.7–3.0 [9].
  - Altium says IPC microstrip formulas "produce less accurate results" than Wheeler's, and that lossless formulas show errors from about 1 GHz [10]. Altium also claims IPC wide-stripline gives "~1% error with experimental results" [11]; this is a weak source.
  - The "Wheeler ~10× more accurate (<0.7%)" figure attributed to Polar Instruments is UNVERIFIED (Altium page didn't contain it).
- **Use:** Only as a sanity bound near 50 Ω. Do not use for low-Z, wide traces or planes.

### B2. Wheeler (1965, 1977)
- **1965:** "Transmission-Line Properties of Parallel Strips Separated by a Dielectric Sheet", IEEE T-MTT 13(2). DOI 10.1109/TMTT.1965.1125962 (IEEE Xplore 1125962, seen in search).
- **1977:** "Transmission-Line Properties of a Strip on a Dielectric Sheet on a Plane", T-MTT vol. MTT-25, pp. 631–647. DOI 10.1109/TMTT.1977.1129179 (DOI UNVERIFIED; bibliographic details seen in search).
- **Accuracy:** Wikipedia says the impedance error is "less than 1%, and is always less than 2%" (UNVERIFIED in the primary source). Against H-J: Wheeler 1965 within 0.59%, with a step at w/h=3.3; Wheeler 1977 within 0.66% [7].
- **Validity:** Wide w/h range. Includes strip-thickness correction.

### B3. Hammerstad & Jensen 1980
- **Citation:** "Accurate Models for Microstrip Computer-Aided Design", IEEE MTT-S Int. Microwave Symp. Digest, pp. 407–409, 1980. DOI 10.1109/MWSYM.1980.1124303 [3].
- **Stated accuracy** (as reproduced by Qucs) [1]:
  - Impedance: "better than 0.01% for W/h ≤ 1 and 0.03% for W/h ≤ 1000". This is the zero-thickness quasi-static model, "based upon an equation for the impedance of microstrip in an homogeneous medium".
  - εeff: "better than 0.2% at least for ε_r < 128 and 0.01 ≤ W/h ≤ 100".
- These figures measure how well the fit matches the exact quasi-static solution. They do **not** include thickness, dispersion, roughness, solder mask or tolerances.
- **Coupled lines (H-J):** errors "less than 0.8% and less than 0.3%" for even and odd mode, with 0.1≤u≤10 and g≥0.01. No thickness or dispersion [2].

### B4. Kirschning–Jansen (single 1982/1983, coupled 1984)
- **Single-line εeff dispersion:** "accuracy better than 0.6% in the range 0.1 ≤ W/h ≤ 100, 1 ≤ ε_r ≤ 20 and 0 ≤ h/λ₀ ≤ 0.13" [1].
- **Z0 dispersion:** validity 0 ≤ h/λ₀ ≤ 0.1, 0.1≤W/h≤10, 1≤εr≤18. No accuracy figure given [1].
- **Coupled microstrip** (validity 0.1≤u≤10, 0.1≤g≤10, 1≤εr≤18) [2]:
  - "The accuracy of the static impedances is better than 0.6%."
  - εeff dispersion within 1.4% up to fn=25.
  - Odd/even Z0 dispersion "less than 2.5%" up to fn=20.
- These are the defaults in scikit-rf and Qucs [5][1]. They are directly usable for the crosstalk (even/odd mode) first pass on surface layers.

### B5. Cohn (1954) stripline
- **Citation:** "Characteristic Impedance of the Shielded-Strip Transmission Line", IRE T-MTT 2(2):52–57, DOI 10.1109/TMTT.1954.1124875 [12].
- **Accuracy:** "The formulas agree to within 1.2 per cent with an exact formula for a zero thickness strip". The abstract expects at least that accuracy for thickness up to a quarter of the plate spacing [12].
- The exact zero-thickness result is the elliptic-integral (conformal map) form, so it is a good analytic test case for any 2D solver.

### B6. Wadell, *Transmission Line Design Handbook* (Artech House, 1991)
- A standard compilation (CPW, embedded microstrip, asymmetric stripline). Saturn uses it for asymmetric stripline [30].
- The book's own accuracy statements were not checked (UNVERIFIED). Altium's "<1%" claim is a secondary source.

### B7. Grover (1946) and Ruehli partial inductance (1972)
- **Ruehli:** "Inductance Calculations in a Complex Integrated Circuit Environment", IBM J. Res. Dev. 16(5):470–481, 1972. DOI 10.1147/rd.165.0470, which resolves to IEEE Xplore 5391464 [13]. It introduces partial inductance and is the basis of PEEC.
- **Accuracy:** The closed-form formulas are exact in principle for rectangular bars at DC, with uniform current. But Kovacevic-Badstuebner et al. (IEEE T-EMC 63(1):82–92, 2021, DOI 10.1109/TEMC.2020.2986933) report that existing closed-form formulas are "affected by significant numerical errors" for meshes used to model skin and proximity effect. Their selection strategy gets mutual-inductance error "below 0.1%" [14].
- **Implementation implication:** Use the formulas with careful numerics (cancellation in floating point), or fall back to quadrature.
- **Grover:** Tabulated formulas, *Inductance Calculations* (1946). Precision claims of about 1 part in 10⁴ apply to his circular-coil tables, not to PCB traces (search summary of a NIST paper, UNVERIFIED).

### B8. Biot–Savart
- Exact for magnetostatic H from a given current distribution. Its accuracy depends entirely on knowing the current path, return path and current density (skin and proximity effects).
- Good for near-H-field maps from a DC/MQS current solution. Not a standalone predictor. No specific source needed; textbook physics.

### B9. Dowell (1966) AC resistance
- **Citation:** "Effects of eddy currents in transformer windings", Proc. IEE 113(8):1387–1394, DOI 10.1049/piee.1966.0236 (the DOI resolves to the IET digital library; volume and pages seen in search) [15].
- **Model:** 1D model for foil or layered windings. Round wire is handled through a porosity factor (secondary sources).
- **Error:** Secondary sources report "large errors" when its assumptions are violated, especially at high frequency. Numeric error bounds are UNVERIFIED.
- **Relevance:** Planar-magnetic and PCB-winding R_ac estimates. Not general trace R_ac.

### B10. Skin depth
- δ = √(2ρ/(ωμ)), valid well below the plasma and collision frequencies, "at least up to microwave frequencies" for metals [16].
- Copper: 8.42 mm at 60 Hz, 65.2 µm at 1 MHz, 0.652 µm at 10 GHz [16].
- 1-oz copper (35 µm) equals one skin depth at about 3.5 MHz. Below that, R_ac ≈ R_dc. Above it, 2D MQS (FEMM/Agros/custom) or surface-impedance models are needed. This matches scikit-rf's 3-skin-depth warning [5].

---

## Decision-relevant synthesis
1. **Impedance and crosstalk first pass:** Use H-J and K-J closed-form models (from scikit-rf or ported from the Qucs docs). They are quasi-statically accurate to about 0.2–0.6% within stated ranges [1][2]. Then cross-check with a small custom 2D FEM (scikit-fem) or BEM cross-section solver for embedded, asymmetric or solder-masked geometries. Avoid IPC-2141: errors of 25–44% off-nominal [7][8].
2. **2D reference solvers for validation:** atlc (about 0.1–0.25% on analytic cases [19]), OpenParEM2D (full-wave, lossy), and MMTL (multi-conductor L/C). All are GPL, so call them as external tools; don't link to them.
3. **Cross-section MQS (R_ac, L(f)):** FEMM 5/femm-qt now runs natively on Linux and macOS with MIT/GPL-3.0 licensing [31], but it is days old. FEMM 4.2 under Wine works [32] but is fragile and Aladdin-licensed. Agros is the GPL alternative.
4. **Board-level DC IR drop:** KiPI is the strongest open evidence. It matches HyperLynx to ±0.13 mV on a 4-layer board, with roughly 1–8 s solves for 645k unknowns [28]. GPL-3.0 plus Triangle's licence limits reuse.
5. **Avoid Sonnet Lite** for anything published: its licence bans comparisons [38].

---

## Sources
- [1] Qucs Technical Documentation: Microstrip (H-J, K-J accuracy) — https://qucs.sourceforge.net/tech/node75.html — docs — 0.01%/0.03%/0.2%/0.6% figures and ranges
- [2] Qucs Technical Documentation: Coupled microstrip — https://qucs.sourceforge.net/tech/node77.html — docs — K-J coupled 0.6%/1.4%/2.5%; H-J coupled 0.8%/0.3%
- [3] Hammerstad & Jensen 1980, IEEE Xplore record — https://ieeexplore.ieee.org/document/1124303 — paper (seen in search; DOI confirmed via Scilit https://scilit.com/publications/c92d98145514e75c8eaf822f5a7dce70) — citation, DOI
- [5] scikit-rf MLine documentation — https://scikit-rf.readthedocs.io/en/latest/skrf/media/generated/skrf.media.mline.MLine.html — docs — model options, 3-skin-depth warning, references
- [6] KiCad 9 PCB Calculator manual — https://docs.kicad.org/9.0/en/pcb_calculator/pcb_calculator.html — docs — formulas used (Atwater, K-J), no field solver
- [7] F4INX, "Microstrip formulas comparison" (2024) — https://f4inx.github.io/posts/microstrip-formulas-comparison.html — benchmark (vs H-J) — IPC-2141 up to 44% error; Wheeler 0.59/0.66%
- [8] Bogatin, *Signal and Power Integrity – Simplified* 3e, §7.17 — https://www.informit.com/articles/article.aspx?p=2916283&seqNum=17 — book/benchmark — IPC vs field solver, 25% error at low Z
- [9] LearnEMC/Clemson microstrip calculator (IPC-2251 formulas) — https://learnemc.com/ext/calculators/pcb-tl/microstrip.html — validation — deviation-vs-2D-solver table
- [10] Altium, "Clearing Up Trace Impedance Calculators and Formulas" — https://resources.altium.com/p/clearing-up-trace-impedance-calculators-and-formulas — app note — qualitative IPC vs Wheeler; ~1 GHz limit
- [11] Altium, "Symmetric Stripline Impedance Calculators and Formulas" — https://resources.altium.com/p/symmetric-stripline-impedance-calculators-and-formulas — app note — ~1% stripline claim (weak)
- [12] Cohn 1954 bibliographic record and abstract — https://manuscript.isc.ac/Inventory/49/873922.htm — paper — 1.2% vs exact zero-thickness
- [13] Ruehli 1972, DOI resolver — https://doi.org/10.1147/rd.165.0470 — paper — partial inductance (redirects to IEEE Xplore 5391464)
- [14] Kovacevic-Badstuebner et al. 2021, ETH Research Collection — https://www.research-collection.ethz.ch/entities/publication/00342fb5-9ba4-4c68-8594-47f3e5e8826e — paper — closed-form partial-inductance numerical errors; <0.1% strategy
- [15] Dowell 1966, DOI — https://www.doi.org/10.1049/PIEE.1966.0236 — paper — citation (full text paywalled)
- [16] Wikipedia, "Skin effect" — https://en.wikipedia.org/wiki/Skin_effect — reference — δ formula, copper values
- [17] Wikipedia, "Microstrip" — https://en.wikipedia.org/wiki/Microstrip — reference (seen in search only) — Wheeler <1%/<2% claim (UNVERIFIED)
- [18] atlc home page — https://atlc.sourceforge.net/ — docs — method, platforms, status
- [19] atlc accuracy page (Debian docs 4.6.1) — https://sources.debian.org/data/main/a/atlc/4.6.1-6/docs/html-docs/accuracy.html — validation — 48 tests, max 3.05%, runtimes
- [20] TNT/MMTL user guide, BEM MMTL — https://mmtl.sourceforge.net/user-guide/node8.html — docs — MoM, lossless quasi-TEM, ~5 GHz
- [21] mmtl-tnt GitHub fork — https://github.com/corecode/mmtl-tnt — repo — maintenance status
- [22] OpenParEM home — https://openparem.org/ — docs — capabilities, GPLv3+, v2.2.x
- [23] OpenParEM GitHub — https://github.com/OpenParEM/OpenParEM — repo — inputs, accuracy docs exist
- [24] EMerge GitHub — https://github.com/FennisRobert/EMerge — repo — FEM Helmholtz, Gerber/ODB++, platforms
- [25] js_2d_fields repo and blog — https://github.com/Ttl/js_2d_fields ; https://hforsten.com/online-2d-transmission-line-field-solver.html — repo/blog — methods, qualitative validation
- [26] FEMM download page — https://www.femm.info/wiki/Download — docs — 4.2 builds, Aladdin licence
- [27] GitHub REST API (api.github.com/repos/...) and PyPI JSON (pypi.org/pypi/<pkg>/json), queried 2026-12-06 — repo metadata — releases, dates, licences, Python requirements
- [28] KiPI README and HyperLynx comparison — https://raw.githubusercontent.com/drewsum/KiPI/main/README.md ; https://drewsum.github.io/KiPI/hyperlynx-comparison.html — repo/validation — DC drop ±0.13 mV, |Z| 1.5%, solve times
- [29] KiCad forum: Z0 Suite; Fill Resistance plugin — https://forum.kicad.info/t/z0-suite-0-99-3-a-test-release-of-an-impedance-and-signal-analysis-plugin-for-kicad-10/72139 ; https://forum.kicad.info/t/resistance-and-pdn-plugin/70648 — issue/forum — status, "within 20%" claim
- [30] Saturn PCB Toolkit page — https://saturnpcb.com/saturn-pcb-toolkit/ — docs — v8.48, formulas used
- [31] femm-qt (FEMM 5) GitHub — https://github.com/dcm3c/femm-qt — repo — native Linux/macOS, MIT/GPL-3.0, problem types
- [32] FEMM wiki "Linux Support" — https://sourceforge.net/p/femm/wiki/Linux%20Support — docs — Wine compatibility and speed
- [33] xfemm wiki — https://sourceforge.net/p/xfemm/wiki — docs — scope, licences
- [34] Agros2D GitHub — https://github.com/hpfem/agros2d — repo — fields, GPL
- [35] Kiss et al., "Performance Analysis of FEM Solvers on Practical Electromagnetic Problems" — https://arxiv.org/abs/2009.04399 — benchmark — hp-adaptivity claim
- [36] Bempp — https://bempp.com/ — docs — BEM scope, MIT
- [37] necpp GitHub — https://github.com/tmolteno/necpp — repo — NEC-2 port, GPL
- [38] Sonnet Lite licence and price/limits — https://sonnetsoftware.com/products/lite/license.html ; https://www.sonnetsoftware.com/products/sonnet-suites/suite-prices.html — docs — comparison ban, 64 MB/6 ports/2 levels
- [39] scikit-fem docs and example list — https://scikit-fem.readthedocs.io/en/latest/listofexamples.html — docs — Example 35 coax L', C', Z0
