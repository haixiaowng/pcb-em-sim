# Trial: 3D FEM with FEniCSx / DOLFINx 0.11

**Candidate family:** (a) open-source 3D FEM. **Solver:** DOLFINx 0.11.0 (LGPL-3.0), PETSc 3.25.6 (BSD-2-Clause),
hypre 3.2.0 AMS preconditioner (Apache-2.0/MIT), gmsh 4.15.2 HXT mesher (GPL-2.0-or-later), mpich 5.0.1.

## Install (about 5 min incl. one failure)
Part of the shared conda env (../README.md): `micromamba create ... fenics-dolfinx=0.11 mpich petsc4py gmsh python-gmsh compilers`.
**Must** `export PATH=~/opt/envs/pcbem/bin:$PATH` - DOLFINx JIT-compiles UFL forms with cffi and fails with
`CompileError: No such file or directory: 'gcc'` otherwise.

## Rerun
```bash
export PATH=~/opt/envs/pcbem/bin:$PATH
python run_loop3d.py 2.0 1.4 1.0 0.7 0.5      # mesh-scale sweep, ~82 s total, peak RSS 3.8 GB -> results_loop3d_p1.json
```
Log of the committed run: `run_loop3d.log`.

Round 2 (near-H convergence and H map):
```bash
python run_loop3d.py --slab 2.0 1.4 1.0 0.7 0.5   # ~71 s total, peak RSS 4.3 GB -> results_loop3d_p1_slab.json, log run_loop3d_slab.log
```

## Model
Magnetostatic curl-curl A-formulation, first-order Nedelec (N1curl) edge elements, n x A = 0 on a 200 mm air cube,
CG + hypre AMS (discrete gradient + edge constant vectors, beta = 0). Source: the 20 x 10 mm loop of equal-GMD square
wire (0.4355 mm) built from four 45-degree mitred prisms with uniform J along each prism - exactly divergence-free, so
the singular system is consistent without a gauge. L = int(J.A) dV / I^2. H at 5 mm above the centre from curl A (DG0).

## What broke
1. JIT compilation needs gcc on PATH (above).
2. **Second-order Nedelec + AMS segfaults** in PETSc (`--p2` option, `setHYPRESetInterpolations`).
   - Round 2 made the interpolation space consistent with the P2 discrete gradient (vector P2 instead of P1). It
     still segfaults.
   - Not debugged further; first order only.
   - Possible next steps (untested): hypre's high-order AMS needs the P1 gradient plus a separate P2-to-P1 restriction, or use
     PETSc's BDDC/GAMG on an eddy-current form with a small mass term.
3. H at a point from a piecewise-constant curl is noisy (+11 % / -5 % swings). **Diagnosed and fixed in round 2.**
   - Cause: the probe is an embedded mesh vertex, so the value came from whichever neighbouring cell the lookup
     returned.
   - Fix, part 1 (`--slab`): refine the whole loop-to-probe region (0.8 mm x scale).
   - Fix, part 2: report H as the mean of curl A over a 1.5 mm ball, which is exact for a harmonic field.
   - Result: ball-average H is -2.0 / +0.12 / +0.50 / -0.46 / -0.30 % over 22k-1.34 M cells, within +-0.5 % from
     63k cells on. Raw point values still swing +-4.5 %.
   - H-map relative L2 error on 31 x 21 points (30 x 20 mm at z = 5 mm) vs exact Biot-Savart falls steadily:
     18.9 / 12.5 / 8.8 / 6.2 / 4.4 %. The maximum error is 10.4 % at 1.34 M cells.
4. Convergence of L is slow with first-order elements (-12 % -> -1.3 % from 20 k to 1.2 M cells): a thin-wire loop is a
   hard case for volume FEM; production use needs p = 2, local refinement and error estimation.

## Reuse after the re-plan
`build_mesh` (OCC prisms + fragment + size fields) and the AMS solver setup are the template for a tier-2 local 3D
magnetostatic / MQS solve on a flagged region.
