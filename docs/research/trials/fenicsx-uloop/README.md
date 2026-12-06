# Trial: third independent engine for the board hot loop, 3D FEM (DOLFINx 0.11) at DC

**Candidate family:** (a) 3D FEM. **Purpose:** arbitrate the 4.2 % FastHenry vs PyPEEC gap on the PCB hot loop of
`../peec-window`, and choose the tier-1 PCB loop-L engine and port convention.

## Why DC, and what that can and cannot settle
- The installed PETSc is real-valued, so a 1 MHz complex eddy-current FEM is not available without a 2x2 real block
  formulation. That was not attempted in this round.
- All three engines were therefore compared **at DC** (FastHenry and PyPEEC at 1 Hz) on identical geometry. A PEEC
  modelling error in geometry, plane discretisation, contacts or staircasing shows up at DC as well.
- What DC cannot show is how the current *redistributes* at 1 MHz, where the return current crowds under the trace.

## Model (`run_uloop.py`)
- **Geometry:** same as `peec-window`, on the 30 x 30 mm window.
  - Trace: 1 mm x 35 µm, centre lines x = ±10 mm and y = ±5 mm.
  - Plane: 35 µm, 0.2 mm below (centre to centre).
  - Right via: 0.3 x 0.3 mm column.
  - Port: a column across the gap at the open end (FastHenry convention, no left via), 0.3 mm square by default;
    `--port 1.0` makes it the full 1 mm trace-end footprint, as in PyPEEC `--pp-fhport`.
- **Mesh:** gmsh OCC, fused copper, flat tetrahedra with one layer through the 35 µm copper, 120 mm air cube.
- **Step 1, DC conduction:** P1 Lagrange on the copper submesh (`create_submesh`), BoomerAMG-CG. V = 1 V on the trace
  face over the port and 0 V on the plane face under it, so R = 1/P. J = -σ grad V, normalised to 1 A. The port column
  carries a uniform 1 A that closes the loop.
- **Step 2, magnetostatics:** N1curl p = 1, CG + hypre AMS, with a tiny ε-mass gauge that absorbs the small discrete
  divergence of J at the port faces.
  - **L = 2W/I²** from the magnetic energy, which the gauge does not affect.
  - The reported `L_JA` (∫J·A) is polluted by the gauge's gradient part and is *not* an inductance.

## Rerun
```bash
export PATH=~/opt/envs/pcbem/bin:$PATH
python run_uloop.py 2.0 1.4 1.0 0.7 ; python run_uloop.py 0.5        # merged into results_uloop.json (log: run_uloop.log, scales 2-0.7)
python run_uloop.py --port 1.0 1.0 0.7                                # -> results_uloop_port1.json
cd ../peec-window && for p in 0.5 0.25 0.125; do python run_window.py --freq 1 --engines pp --pp-pitch $p --widths 30; \
  python run_window.py --freq 1 --engines pp --pp-fhport --pp-pitch $p --widths 30; done
python run_window.py --freq 1 --engines fh --fh-nw 9 --widths 30 ; python run_window.py --freq 1 --engines fh --fh-pitch 0.25 --fh-nw 9 --widths 30
#   -> ../peec-window/results_window_f1Hz.json
```

## Results (DC)
3D FEM mesh sweep, port 0.3 mm:

| Scale | Tets | N1curl DOFs | R (mΩ) | L (nH) | AMS-CG its | Time |
|---|---|---|---|---|---|---|
| 2.0 | 29k | 35k | 19.59 | 21.78 | 18 | 7 s |
| 1.4 | 70k | 83k | 19.79 | 22.30 | 18 | 14 s |
| 1.0 | 165k | 195k | 19.96 | 22.66 | 18 | 15 s |
| 0.7 | 435k | 511k | 20.04 | 22.90 | 19 | 30 s |
| 0.5 | 1.11 M | 1.30 M | 20.07 | 23.02 | 20 | 73 s (3.7 GB) |
| Richardson (last three) | | | **20.08** | **23.11** (23.25 if the earlier step ratio holds) | | |

Port 1.0 mm instead of 0.3 mm, at scales 1.0 / 0.7: L = 22.36 / 22.59 nH (−1.35 %), R = 19.67 / 19.74 mΩ.

All three engines at DC, 30 mm window:

| Engine, port convention | L (nH) | R (mΩ) | vs 3D FEM (L 23.1-23.25 nH, R 20.08 mΩ) |
|---|---|---|---|
| **3D FEM**, 0.3 mm port column | 23.1-23.25 (extrapolated) | 20.08 | — |
| **FastHenry**, point port across the gap; 0.5 / 0.25 mm plane mesh | 23.52 / 23.52 (converged) | 20.67 / 20.78 | L +1.2…+1.8 %, R +3.5 % |
| **PyPEEC**, 1 mm port across the gap (`--pp-fhport`); 0.5 / 0.25 / 0.125 mm | 23.60 / 23.44 / 23.30 (still falling) | 20.41 / 20.34 / 20.12 | L +0.2…+0.8 % at 0.125 mm (vs the 0.3 mm-port FEM; a 1 mm-port FEM is 1.35 % lower), R +0.2 % |
| **PyPEEC**, 1 mm vias, port on the trace; 0.5 / 0.25 / 0.125 mm | 22.52 / 22.65 / 22.73 | 19.43 / 19.43 / 19.45 | L −1.6…−2.2 % (different port convention) |

## Findings
1. **At DC all three independent engines agree within about 2 % on loop L,** inside the 5 % tolerance. The geometry,
   the plane and the contacts are modelled consistently.
   - FastHenry reads 1-2 % high on L and 3.5 % high on R.
   - That fits its point contacts at the via and port nodes, which add spreading resistance and inductance.
   - The 3D FEM also shows that a 0.3 mm port gives 1.35 % more L than a 1 mm port.
2. **The 4.2 % gap at 1 MHz is therefore a frequency-dependent effect,** not geometry: the return current crowding
   under the trace. Two pieces of evidence favour FastHenry's 1 MHz value (6.57 nH) over PyPEEC's (6.29 nH):
   - FastHenry is mesh-converged at 1 MHz (−0.1 % from 0.25 to 0.125 mm). PyPEEC still moves 1.4 % per halving and
     extrapolates at first order only.
   - FastHenry has published FEA and measurement validation on power loops (0.9-2.6 % [S89] in the report).

   This is evidence, not proof: the DC test cannot see the redistribution itself.
3. **Decisions for the build (provisional until V5b):**
   - **Tier-1 PCB loop-L engine:** a FastHenry-style filament and plane-mesh PEEC, written in-house with acceleration.
     FastHenry stays an optional external validator. PyPEEC voxels serve as a cross-check, with two resolutions per
     loop and Richardson extrapolation.
   - **Port convention:** the port spans the gap between trace end and plane at the component, sized to the real pad
     footprint and not a point. Footprint size alone moves L by about 1.4 %.
   - Mirror that exact port in the COMSOL/Maxwell scripts.
4. **Expected tier-1 PCB loop-L accuracy:**
   - DC: 1-2 %, shown by three engines.
   - 1 MHz: about 3-5 %. The remaining uncertainty is the 1 MHz redistribution, which V5b against COMSOL/Maxwell (or a
     complex-valued eddy-current FEM in J4) must settle.

## What broke
- Re-running a single scale overwrote `results_uloop.json`. The sweep was merged back by hand: runs 2.0-0.7 come
  from `run_uloop.log` and the 0.5 run from stdout.
- `L_JA` is meaningless with the ε gauge; it was kept in the JSON only to document why the energy form is used.
