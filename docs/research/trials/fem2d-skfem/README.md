# Trial: 2D / axisymmetric FEM with scikit-fem + gmsh

**Candidate family:** (b) 2D cross-section solver (and the 2D/axisymmetric magnetics a FEMM user would run).
**Solver:** scikit-fem 12.0.2 (BSD-3-Clause, pure Python assembly) with P2 Lagrange triangles, gmsh 4.15.2 meshing
(GPL-2.0-or-later, used through its Python API), SciPy 1.18.1 SuperLU direct solves.

## Install (about 3 min including the micromamba bootstrap; see ../README.md)
`micromamba create ... scikit-fem gmsh python-gmsh scipy` - no compilation needed. pip would also work
(`pip install scikit-fem gmsh`).

## Rerun
```bash
~/opt/envs/pcbem/bin/python run_fem2d.py          # full run, ~5 min, peak RSS ~3.4 GB
~/opt/envs/pcbem/bin/python run_fem2d.py --quick  # skips the finest convergence level
```
Writes `results_fem2d.json` and prints the table (log of the committed run: `run_fem2d.log`).

## What it computes
| ID | Benchmark | Method |
|---|---|---|
| B1 | microstrip w 3.0 / h 1.6 mm / t 35 um, er 4.4: Z0, eps_eff + 4-level convergence + box-size check | electrostatics with and without dielectric, C from field energy |
| B1b | same, t = 0, vs Hammerstad-Jensen (stated 0.2 %) | same |
| B2 | stripline w 0.5 / b 1.0 mm, t = 0, vs Cohn exact | same |
| B10 | edge-coupled microstrip, odd/even mode | half domain, Dirichlet/Neumann symmetry plane |
| B5 | peak surface E of two 1 mm cylinders 3 mm apart at 1000 V, vs exact image solution, 4-level convergence | consistent boundary-flux recovery |
| B9 | Rac/Rdc of 1 mm round Cu wire at 1 MHz vs exact Bessel solution | complex A_z eddy-current formulation with imposed E0 |
| B9s | Rac/Rdc of 1 x 1 mm square bar at 1 MHz (cross-check for FastHenry) | same |
| B4b/B6 | DC inductance of a circular loop (R 10 mm, r 0.25 mm) and H on its axis at 5 mm | axisymmetric psi = r A_phi formulation |

## DC IR drop (2.5D sheet conduction): `run_dc_sheet.py`
- B11 via (r 0.15 mm) in a 35 um plane with a 10 mm rim, vs the exact R = rho ln(b/a)/(2 pi t): +0.017 / +0.008 / +0.0025 %
  on 1.9k / 6.8k / 26k P2 DOFs (0.02-0.3 s).
- B13 timing: full 100 x 100 mm plane with 64 via holes, P1, h = 0.4 mm: 74k DOFs, 2.1 s (0.34 s solve);
  h = 0.2 mm: 293k DOFs, 12.0 s (7.8 s gmsh meshing, 2.9 s SuperLU solve). Pad-to-sink R changes 1.0 % between the two.
- Broke: a facet-selection tolerance first caught interior facets next to the rim (Dirichlet strip, -0.38 %);
  fixed with `boundaries_only=True`. Log: `run_dc_sheet.log`.
- **B14 coupled 4-layer board** (`python run_dc_sheet.py --board4 0.8 0.4 0.2` -> `results_dc_board4.json`, log
  `run_dc_board4.log`).
  - Board: 100 x 100 mm, one net on all four layers (35 / 17.5 / 17.5 / 35 um Cu, dielectric gaps 0.2 / 1.2 / 0.2 mm).
  - Via links: 50 plated vias (0.3 mm drill, 25 um plating). Each hole rim is one equipotential node per layer, and
    consecutive layer nodes are joined by the barrel resistance.
  - Excitation: VRM pad (4 x 4 mm) on L1 at 0 V; four 3 x 3 mm load pads on L4 sinking 2.5 A each (10 A total).
  - Solve: all four layers share one P1 mesh; one coupled sparse system, SuperLU.

  | h | DOFs (4 layers) | Load drops (mV) | Mesh / assemble / solve / total | Peak RSS |
  |---|---|---|---|---|
  | 0.8 mm | 90k | 5.434 / 5.023 / 5.027 / 4.733 | 0.4 / 0.3 / 0.35 / 1.1 s | — |
  | 0.4 mm | 350k | 5.452 / 5.040 / 5.044 / 4.749 | 1.8 / 1.2 / 2.0 / 5.0 s | — |
  | 0.2 mm | 1.38 M | 5.458 / 5.046 / 5.049 / 4.755 | 9.7 / 5.2 / 15.3 / 30.2 s | 4.5 GB (whole sweep) |

  - Richardson (observed order 1.6) puts load 1 at 5.460 mV. The h = 0.4 mm result is within 0.16 % of that and
    h = 0.2 mm within 0.05 %.
  - The current balance at the VRM is exact (10.000 A).
  - **This replaces the estimated 60-120 s DC step in the 10-minute budget with a measured 5 s (h = 0.4 mm) to 30 s
    (h = 0.2 mm).**
  - Not modelled: antipads/clearances in other nets' layers, thermal reliefs, via-in-pad. Those change the geometry,
    not the cost.

## What broke (and was fixed) - honest log
1. **Stripline reference typo**: the first version of `cohn_stripline` had K(k')/K(k) inverted (42.13 ohm instead
   of 47.91 ohm). Found because the FEM disagreed by 13 %; verified against the wide-strip asymptote (47.73 ohm).
2. **Open-boundary truncation**: a 25 mm Dirichlet box biased eps_eff by -0.3 %; fixed with a 200 mm graded box
   (a 400 mm box changes Z0 by 0.02 %).
3. **Curved outer boundaries**: facet selection with a 1e-6 relative tolerance missed polygonal chords, leaving the
   outer boundary Neumann; the Rac solve became singular (Rac/Rdc = -4e11). Fixed with 2e-3 tolerance + assert.
4. **Peak E post-processing**: L2-projected gradients overshot (+6 %); one-sided differences hit polygon chords;
   a lumped P2 flux recovery was meaningless; steep mesh grading gave +7 % capacitance error. Consistent
   (mass-matrix) boundary flux recovery + gentle grading gives monotone O(h) convergence (+2.6 % -> +0.35 %).
5. **Memory**: running every benchmark at the finest level was killed by the OOM killer (exit 137, >15 GB); only the
   convergence studies now go to the finest level.
6. JSON dump of numpy int32 failed once (fixed with `default=float`).

## Reuse after the re-plan
`mesh_from_gmsh`, `electrostatic_energy`, `wire_ac` and `axisym_loop` are directly reusable as the tier-1
cross-section RLGC / clearance-E / AC-resistance engine (replace the hand-built geometry with stackup-driven geometry).
