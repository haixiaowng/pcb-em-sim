# Trial: voxel PEEC with PyPEEC 5.8.0

**Candidate family:** (d) PEEC, Python. **Solver:** PyPEEC 5.8.0 (MPL-2.0, Thomas Guillod), FFT-accelerated
voxel PEEC, SciPy FFT + SuperLU (defaults from the shipped `tolerance.yaml`, copied here unchanged, MPL-2.0).

## Install (about 3 min: 12 s pip + reading the example formats)
`~/opt/envs/pcbem/bin/python -m pip install pypeec==5.8.0` (requires Python >= 3.10; pulls vtk, pyvista, rasterio,
shapely). Examples: `pypeec examples DIR`.

## Rerun
`~/opt/envs/pcbem/bin/python run_pypeec.py 1 2 3 4 6` -> `results_pypeec.json` (k = voxels per wire side).

## Model
Same B4 loop as FastHenry/DOLFINx: equal-GMD square wire (0.4355 mm) on a k x k voxel cross-section, current-source
and grounded terminals in the bottom side separated by a one-voxel gap, 1 kHz (DC current distribution),
L = Im(V/I)/omega.

## What broke
1. No `tolerance.yaml` ships inside the installed package; it must be taken from the extracted examples.
2. Voxel staircase: L converges only ~O(1/k) (-2.4 % at k=1 -> -0.55 % at k=6); the one-voxel terminal gap adds a
   small bias. Thin 35 um copper over a 100 mm board would need a very anisotropic or very large voxel grid.
3. Requires Python >= 3.10 (the brief says 3.9+).

## Reuse after the re-plan
`geometry()`/`problem()` show how to drive PyPEEC fully from Python dicts (no files); its Gerber mesher is a ready
path for DC/MQS of a flagged net.
