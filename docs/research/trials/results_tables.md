| Candidate | Solver | Benchmark | Qty | Reference (source) | Simulated | Error % | Run time s | Install min |
|---|---|---|---|---|---|---|---|---|
| fem2d-skfem | scikit-fem 2D/axisymmetric FEM + gmsh | B1 microstrip w3.0/h1.6/t35um/er4.4 | Z0 | 50.166 ohm | 50.155 | -0.022 | 41.3 | 3 |
| fem2d-skfem | scikit-fem 2D/axisymmetric FEM + gmsh | B1 microstrip w3.0/h1.6/t35um/er4.4 | eps_eff | 3.3008 - | 3.3027 | +0.059 | 41.3 | 3 |
| fem2d-skfem | scikit-fem 2D/axisymmetric FEM + gmsh | B1b microstrip t=0 | Z0 | 50.617 ohm | 50.594 | -0.046 | 4.48 | 3 |
| fem2d-skfem | scikit-fem 2D/axisymmetric FEM + gmsh | B1b microstrip t=0 | eps_eff | 3.3255 - | 3.3259 | +0.013 | 4.48 | 3 |
| fem2d-skfem | scikit-fem 2D/axisymmetric FEM + gmsh | B2 stripline w0.5/b1.0/t0/er4.4 | Z0 | 47.912 ohm | 47.868 | -0.092 | 3.01 | 3 |
| fem2d-skfem | scikit-fem 2D/axisymmetric FEM + gmsh | B5 two cylinders a0.5/D3.0 mm, 1000 V | E_peak | 8.0228e+05 V/m | 8.0507e+05 | +0.348 | 44.5 | 3 |
| fem2d-skfem | scikit-fem 2D/axisymmetric FEM + gmsh | B9 round wire d1.0 mm @1 MHz | Rac/Rdc | 4.0497 - | 4.0497 | -0.001 | 11 | 3 |
| fem2d-skfem | scikit-fem 2D/axisymmetric FEM + gmsh | B4b circular loop R10/r0.25 mm (DC) | L | 5.0496e-08 H | 5.0489e-08 | -0.014 | 0.548 | 3 |
| fem2d-skfem | scikit-fem 2D/axisymmetric FEM + gmsh | B6 H on loop axis, R10 mm, z5 mm, 1 A | H | 35.777 A/m | 35.773 | -0.013 | 0.548 | 3 |
| fem2d-skfem | scikit-fem 2.5D sheet conduction (DC IR drop) | B11 via (r 0.15 mm) in a 35 um Cu plane, rim r 10 mm | R | 0.00032847 ohm | 0.00032848 | +0.003 | 0.304 | 3 |
| fem2d-skfem | scikit-fem 2.5D coupled 4-layer sheet conduction (DC IR drop) | B14 4-layer 100x100 mm board, 50 via links, 10 A: IR drop at load 1 | V | 0.0054604 V | 0.0054519 | -0.157 | 4.98 | 3 |
| fasthenry | FastHenry (PEEC, multipole-accelerated) | B4 rectangular loop 20x10 mm, r0.25 mm (DC, equal-GMD square 0.4355 mm) | L | 4.1743e-08 H | 4.173e-08 | -0.032 | 0.022 | 4 |
| fasthenry | FastHenry (PEEC, multipole-accelerated) | B4b circular loop R10 mm, r0.25 mm (DC, 128-gon, equal-GMD square) | L | 5.0496e-08 H | 5.0399e-08 | -0.191 | 0.0679 | 4 |
| fasthenry | FastHenry (PEEC, multipole-accelerated) | B9s square Cu bar 1x1 mm, 1 MHz | Rac/Rdc | 4.8467 - | 4.8326 | -0.293 | 26.3 | 4 |
| fenicsx | FEniCSx/DOLFINx 3D magnetostatic FEM | B4 rectangular loop 20x10 mm, r0.25 mm (DC) | L | 4.1743e-08 H | 4.1208e-08 | -1.283 | 55.8 | 5 |
| fenicsx | FEniCSx/DOLFINx 3D magnetostatic FEM | B7 H 5 mm above centre of 20x10 mm loop, 1 A | H | 36.386 A/m | 36.245 | -0.386 | 55.8 | 5 |
| fenicsx | FEniCSx/DOLFINx 3D magnetostatic FEM (slab-refined) | B4 rectangular loop 20x10 mm, r0.25 mm (DC) | L | 4.1743e-08 H | 4.1212e-08 | -1.272 | 47.4 | 5 |
| fenicsx | FEniCSx/DOLFINx 3D magnetostatic FEM (slab-refined) | B7 H 5 mm above centre of 20x10 mm loop, 1 A (ball-average recovery) | H | 36.386 A/m | 36.276 | -0.302 | 47.4 | 5 |
| peec-window | PyPEEC 5.8.0 (0.25 mm voxels), windowed hot loop | B12w hot loop (1 mm x 35 um U-trace 20x10 mm + vias, plane 0.2 mm below) on a 40 mm plane window, 1 MHz | L | 6.2689e-09 H | 6.2699e-09 | +0.016 | 2.34 | 0 |
| peec-window | PyPEEC 5.8.0 (0.5 mm voxels), windowed hot loop | B12w hot loop (1 mm x 35 um U-trace 20x10 mm + vias, plane 0.2 mm below) on a 30 mm plane window, 1 MHz | L | 6.4561e-09 H | 6.4623e-09 | +0.096 | 0.263 | 0 |
| peec-window | FastHenry 3.0.1 (0.5 mm plane mesh), windowed hot loop | B12w hot loop (1 mm x 35 um U-trace 20x10 mm + vias, plane 0.2 mm below) on a 30 mm plane window, 1 MHz | L | 6.6831e-09 H | 6.685e-09 | +0.028 | 0.645 | 4 |
| fenicsx-uloop | FEniCSx/DOLFINx 3D DC conduction + magnetostatics | B12w-DC hot loop on a 30 mm plane window, DC (port 0.3 mm) | L | 2.3115e-08 H | 2.3017e-08 | -0.424 | 72.8 | 5 |
| peec-window | FastHenry 3.0.1 (point port, 0.25 mm plane mesh), DC cross-check vs 3D FEM | B12w-DC hot loop on a 30 mm plane window, DC (1 Hz) | L | 2.3115e-08 H | 2.3521e-08 | +1.756 | 7.15 | 4 |
| peec-window | PyPEEC 5.8.0 (1 mm port across the gap, 0.125 mm voxels), DC cross-check vs 3D FEM | B12w-DC hot loop on a 30 mm plane window, DC (1 Hz) | L | 2.3115e-08 H | 2.3298e-08 | +0.794 | 3.06 | 0 |
| pypeec | PyPEEC voxel PEEC (FFT) | B4 rectangular loop 20x10 mm, r0.25 mm (DC) | L | 4.1743e-08 H | 4.1515e-08 | -0.546 | 1.13 | 3 |
| closed-form | IPC-2141 | B1 microstrip w3.0/h1.6/t35um/er4.4 | Z0 | 50.159 ohm | 49.393 | -1.526 | 0 | 0 |
| closed-form | Wheeler 1977 | B1 microstrip w3.0/h1.6/t35um/er4.4 | Z0 | 50.159 ohm | 50.088 | -0.141 | 0 | 0 |
| closed-form | Hammerstad-Jensen 1980 | B1 microstrip w3.0/h1.6/t35um/er4.4 | Z0 | 50.159 ohm | 50.166 | +0.014 | 0 | 0 |
| closed-form | Hammerstad-Jensen 1980 | B1 microstrip w3.0/h1.6/t35um/er4.4 | eps_eff | 3.3024 - | 3.3008 | -0.048 | 0 | 0 |
| closed-form | IPC-2141 | B1b microstrip t=0 | Z0 | 50.617 ohm | 49.916 | -1.385 | 0 | 0 |
| closed-form | Wheeler 1977 | B1b microstrip t=0 | Z0 | 50.617 ohm | 50.514 | -0.204 | 0 | 0 |
| closed-form | IPC-2141 | B2 stripline w0.5/b1.0/t0/er4.4 | Z0 | 47.912 ohm | 44.569 | -6.978 | 0 | 0 |
| closed-form | Grover rectangle formula (DC, closed form) | B4 rectangular loop 20x10 mm, r0.25 mm (DC) | L | 4.1743e-08 H | 4.1544e-08 | -0.477 | 0 | 0 |
| closed-form | Rosa ring formula | B4b circular loop R10/r0.25 mm (DC) | L | 5.0496e-08 H | 5.0496e-08 | +0.000 | 0 | 0 |
| closed-form | naive V/gap (parallel-plate) | B5 two cylinders a0.5/D3.0 mm, 1000 V | E_peak | 8.0228e+05 V/m | 5e+05 | -37.678 | 0 | 0 |
| closed-form | Biot-Savart (filament) | B7 H 5 mm above centre of 20x10 mm loop, 1 A | H | 36.386 A/m | 36.386 | +0.000 | 0 | 0 |
| closed-form | skin-depth approx r/(2 delta)+1/4 | B9 round wire d1.0 mm @1 MHz | Rac/Rdc | 4.0497 - | 4.0375 | -0.301 | 0 | 0 |
| closed-form | rho L / A | B8 trace 0.25 mm x 35 um x 100 mm | R | 0.19657 ohm | 0.19657 | +0.000 | 0 | 0 |

| Question | Qty | Reference | Opus | err % | Sonnet | err % | Haiku | err % |
|---|---|---|---|---|---|---|---|---|
| Q1 microstrip w3.0/h1.6/t35um/er4.4 | Z0 | 50.16 ohm | 50.5 | +0.7 | 50 | -0.3 | 50 | -0.3 |
| Q2 same microstrip | eps_eff | 3.302 - | 3.32 | +0.5 | 3.3 | -0.1 | 3.3 | -0.1 |
| Q3 stripline w0.5/b1.0/t0/er4.4 | Z0 | 47.91 ohm | 42.1 | -12.1 | 28 | -41.6 | 45 | -6.1 |
| Q4 rectangular loop 20x10 mm, r0.25 mm, HF | L | 3.874e-08 H | 3.85e-08 | -0.6 | 4.5e-08 | +16.1 | 4.1e-08 | +5.8 |
| Q5 two cylinders d1.0/D3.0 mm, 1000 V | E_peak | 8.023e+05 V/m | 8e+05 | -0.3 | 1.9e+06 | +136.8 | 6.8e+05 | -15.2 |
| Q6 H on axis of R10 mm loop at z5 mm, 1 A | H | 35.78 A/m | 35.8 | +0.1 | 14 | -60.9 | 36 | +0.6 |
| Q7 H 5 mm above centre of 20x10 mm loop, 1 A | H | 36.39 A/m | 36.4 | +0.0 | 33 | -9.3 | 36 | -1.1 |
| Q8 trace 0.25 mm x 35 um x 100 mm DC R | R | 0.1966 ohm | 0.197 | +0.2 | 0.197 | +0.2 | 0.197 | +0.2 |
| Q9 round wire d1.0 mm Rac/Rdc @1 MHz | Rac/Rdc | 4.05 - | 4 | -1.2 | 3.9 | -3.7 | 3.9 | -3.7 |
| Q10 coupled microstrip w3.0/s0.2/h1.6 odd-mode | Z0_odd | 31.61 ohm | 33 | +4.4 | 38 | +20.2 | 39 | +23.4 |
