# Trial: windowed PEEC hot-loop extraction on a 100 x 100 mm board (PyPEEC 5.8.0 + FastHenry 3.0.1)

**Candidate family:** (d) PEEC. **Why:** the 10-minute budget of the recommended tiered pipeline depends on extracting the
inductance of 5-10 power hot loops that return through a board-sized plane. The first round only *estimated* this step.
This trial measures it.

## Geometry
- A 1 mm wide, 35 µm thick top-layer trace forms a U, 20 mm across and 10 mm high, with centre lines at x = ±10 mm and
  y = ±5 mm.
- Its two ends drop through vias to a solid 35 µm Cu plane 0.2 mm below (centre-to-centre spacing).
- The plane is a square window of side W centred on the loop, with W = 24, 30, 40, 60 and 100 mm. W = 100 mm is the
  whole board and serves as the reference for the window error.
- Frequency 1 MHz.

## Engines
| Engine | Discretisation | Notes |
|---|---|---|
| **PyPEEC 5.8.0** (MPL-2.0, Python, FFT-accelerated voxel PEEC) | voxels 0.5 or 0.25 mm in-plane x 40 µm vertical | Copper is one voxel thick, with ρ scaled by 40/35 so the sheet resistance equals 35 µm Cu. Trace is 2 or 4 voxels wide. Terminal pair sits on the trace next to the left via, separated by a one-voxel gap. |
| **FastHenry 3.0.1** (multipole PEEC, C) | uniform plane mesh at 0.5 mm (0.25 mm for one run); 3 or 9 filaments across the trace | Port spans the gap between the trace end and the plane, so there is no left-via conductor. Licence: optional external validator only (Haixiao's decision, question #14). |

## Rerun
```bash
export PATH=~/opt/envs/pcbem/bin:$PATH
python run_window.py --engines fh --widths 24,30,40,60,100            # FastHenry, ~100 s (86 s of it the full plane)
python run_window.py --engines fh --fh-nw 9 --widths 30               # trace-filament refinement
python run_window.py --engines fh --fh-pitch 0.25 --fh-nw 9 --widths 30
python run_window.py --engines pp --widths 24,30,40,60,100            # PyPEEC 0.5 mm, ~8 s
python run_window.py --engines pp --pp-pitch 0.25 --widths 24,30,40,60,100   # PyPEEC 0.25 mm, ~37 s, 1.1 GB peak
# round 3 (Richardson + port study, 30 mm window): log run_window_rich.log
python run_window.py --engines pp --pp-pitch 0.125 --widths 30
python run_window.py --engines fh --fh-pitch 0.25 --fh-nw 17 --widths 30
python run_window.py --engines fh --fh-pitch 0.125 --fh-nw 9 --widths 30        # 185 s
for p in 0.5 0.25 0.125; do python run_window.py --engines pp --pp-fhport --pp-pitch $p --widths 30; done
```
- Output goes to `results_window.json`. Runs merge by (engine, W), and each window's error is computed against W = 100 mm
  for the same engine.
- JSON lines of the committed PyPEEC runs: `run_window_pp.log`. FastHenry W = 40/60/100 lines: `run_window_big.log`.
- FastHenry decks and logs go to `out/` (gitignored).

## Results (Ryzen 7 9800X3D, WSL2)
| Engine | W (mm) | L (nH) | R (mΩ) | Run time (s) | Peak RSS (MB) | L error vs full plane |
|---|---|---|---|---|---|---|
| PyPEEC 0.5 mm | 24 / 30 / 40 / 60 / 100 | 6.471 / 6.462 / 6.459 / 6.457 / 6.456 | 28.2 | 0.33 / 0.26 / 0.54 / 1.3 / 5.0 | 92 … 310 | +0.24 / +0.10 / +0.05 / +0.01 / 0 % |
| PyPEEC 0.25 mm | 24 / 30 / 40 / 60 / 100 | 6.275 / 6.271 / 6.270 / 6.269 / 6.269 | 28.4 | 0.82 / 1.2 / 2.3 / 7.8 / 24.7 | 130 … 1132 | +0.10 / +0.04 / +0.02 / +0.003 / 0 % |
| FastHenry 0.5 mm, 3 fil. | 24 / 30 / 40 / 60 / 100 | 6.688 / 6.685 / 6.686 / 6.690 / 6.683 | 29.9 | 0.31 / 0.65 / 1.8 / 8.6 / 86 | 45 … 714 | +0.07 / +0.03 / +0.04 / +0.10 / 0 % |
| FastHenry 0.5 mm, 9 fil. | 30 | 6.638 | 30.3 | 0.71 | 67 | — |
| FastHenry 0.25 mm, 9 fil. | 30 | 6.573 | 30.3 | 8.8 | 241 | — |

## Findings
1. **Windowing costs nearly nothing.** A window reaching about 5 mm beyond the loop (W ≥ 30 mm) stays within 0.1 % of the
   full-board L and R in every series. At 1 MHz the return current is confined under the trace.
2. **The full plane is affordable with FFT acceleration.** PyPEEC solves the whole 100 x 100 mm plane in 5 s at 0.5 mm and
   25 s at 0.25 mm (161k conductor voxels). FastHenry's multipole solver scales about N^1.9 and needs 86 s.
3. **Budget:** 5-10 hot loops on 40 mm windows at 0.25 mm take 10-25 s. This replaces the earlier estimate of 30-120 s.
4. **Open issue: the two engines disagree by 2.7 % (0.5 mm) to 4.6 % (0.25 mm).** Round 3 below shows this is a modelling difference of about 4-6 %, not mesh error.
   - Both fall by 1-3 % per halving of the cell size.
   - Modelling differences explain part of it: FastHenry uses one filament through the thickness and its port replaces
     the left via; PyPEEC uses staircase vias.
   - The gap is inside the 5 % loop-L tolerance but not by a comfortable margin. Tier 1 should run two resolutions per
     loop and report a Richardson estimate. COMSOL/Maxwell (benchmark V5b) is the arbiter.

## Round 3: which engine is right? Richardson extrapolation and port modelling (30 mm window)
| Series | L at 0.5 / 0.25 / 0.125 mm (nH) | Observed order p | Richardson L (nH) | R at 0.125 mm (mΩ) | Finest run |
|---|---|---|---|---|---|
| PyPEEC, 1 mm vias, port on the trace | 6.462 / 6.271 / 6.217 | 1.8 | **6.195** | 28.6 | 6.1 s, 0.44 GB |
| PyPEEC, FastHenry-like port (no left via, port across the gap) + 0.3 mm right via (`--pp-fhport`) | 6.644 / 6.462 / 6.374 | 1.1 | **6.293** | 29.4 | 6.7 s, 0.43 GB |
| FastHenry, 9 filaments across the trace (17 filaments at 0.25 mm: −0.03 %) | 6.638 / 6.573 / 6.566 | 3.2 | **6.565** | 30.3 | 185 s, 1.0 GB |

- **The gap is a modelling difference, not mesh error.** The engines move further apart under extrapolation, from 4.6 %
  at 0.25 mm to 6.0 % in the extrapolated values. FastHenry is converged in its filament count and almost converged in
  plane pitch. PyPEEC converges only at first to second order.
- **Port and via modelling alone moves L by 1.6 %** (Richardson 6.195 → 6.293 nH) and R by 3 %. The loop inductance
  depends on where the port is defined: across the vertical gap (FastHenry), or at a gap in the trace next to a real via.
  The build must fix one port convention and mirror it exactly in the COMSOL/Maxwell scripts.
- **With matched ports, 4.2 % remains** (6.293 vs 6.565 nH). Candidate causes, none tested:
  - FastHenry represents the plane as a grid of one-filament segments with point contacts at the via nodes.
  - PyPEEC uses staircase voxels and one voxel through the thickness, and its p ≈ 1 convergence makes the extrapolated
    value uncertain by about 1 %.
- **Consequence for the plan:**
  - Tier-1 PEEC loop L on real PCB loops should be quoted as about **3-6 %** until benchmark V5b is run against
    COMSOL/Maxwell.
  - The 5 % tolerance margin is *not* demonstrated for PCB loops (it is for wire loops: −0.03 % / −0.55 %).
  - A third, independent engine is a J4 task, e.g. a 3D A-V eddy-current FEM of the same U-loop over a 30 mm plane.
    It was not run here because the thin-plane 3D mesh needs prism layers.

## Round 4: DC cross-check against a third engine
- Runs `--freq 1` write `results_window_f1Hz.json`.
- At DC, FastHenry gives 23.52 nH (converged) and PyPEEC with the matched port gives 23.30 nH at 0.125 mm.
- The independent 3D FEM in `../fenicsx-uloop/` gives 23.1-23.25 nH. All three agree within about 2 %, so the 4.2 % gap
  at 1 MHz comes from the frequency-dependent return-current redistribution, not from geometry, contacts or plane
  meshing.
- See `../fenicsx-uloop/README.md` for the resulting engine and port-convention decision.

## What broke
- The first PyPEEC geometry was 0.25-0.75 mm off-centre and the loop came out 19.25 mm wide: integer voxel indices had
  been taken from the grid centre instead of the trace edges. Fixing this moved L by 1.5 %.
- A W = 20 mm window cannot hold the 20 mm loop's vias in the voxel grid, and the indices wrapped into the next row
  (PyPEEC: "indices should be unique"). The smallest window is now 24 mm.
