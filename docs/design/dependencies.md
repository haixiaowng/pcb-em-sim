# Dependencies and licences

Source of truth for the README dependency table (J9). Versions are the ones pinned in `environment.yml`
and resolved on macOS arm64 (Apple M3, 2026-12-06, job J2); licences were read from each package's
installed metadata (`importlib.metadata`, conda-meta `license` field) on the same day.

Use: pcb-em-sim is an internal tool (Haixiao's decision Q2 = A: GPL acceptable for internal use). No
dependency is AGPL, non-commercial or has restricted weights. PyMuPDF (AGPL), marker (restricted
weights) and the Triangle mesher (non-commercial, via KiPI) are deliberately **not** used.
FastHenry (non-commercial, no redistribution) is an optional validator the user installs; it is never
bundled or installed by the environment file.

## Core (tier 0 / tier 1, import, report)

| Package | Version | Licence (SPDX) | Role | Notes |
|---|---|---|---|---|
| python | 3.12.16 | PSF-2.0 | interpreter | |
| numpy | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | arrays | |
| scipy | 1.18.1 | BSD-3-Clause | sparse solvers, special functions | |
| matplotlib | 3.11.2 | PSF-based Matplotlib licence (BSD-compatible) | field-map and preview images | |
| pillow | 13.0.0 | MIT-CMU | image I/O | |
| scikit-fem | 12.0.2 | BSD-3-Clause | 2D cross-section FEM, 2.5D sheet DC FEM | |
| gmsh / python-gmsh | 4.15.2 | GPL-2.0-or-later | meshing (2D and tier-2 3D) | **GPL**: fine for internal use; redistributing a bundle that includes gmsh would have to comply with the GPL (source offer, GPL-compatible licence for the combined work). The tool calls gmsh through its Python API and does not modify it. |
| meshio | 5.3.5 | MIT | mesh conversion | |
| shapely | 2.2.0 | BSD-3-Clause | board geometry (uses GEOS 3.14.1, LGPL-2.1-only, dynamically linked) | |
| pyyaml | 6.0.3 | MIT | stackup.yaml, thresholds, overrides | |
| lxml | 6.2.0 | BSD-3-Clause (libxml2 2.15.4: MIT) | IPC-2581 import | |
| gerbonara | 1.6.3 | Apache-2.0 | Gerber RS-274X/X2 + Excellon import | pip; pulls click (BSD-3-Clause), quart (MIT) and rtree 1.4.1 (MIT) |
| pdfplumber | 0.11.10 | MIT | datasheet text, tables and boxes | |
| pdfminer.six | 20260107 | MIT | PDF parsing under pdfplumber | |
| pypdfium2 | 5.13.0 | BSD-3-Clause OR Apache-2.0 (PDFium: BSD-3-Clause) | page rendering for pdfplumber | |

## Tier 2 (local 3D FEM; conda only, not on pip)

| Package | Version | Licence (SPDX) | Role | Notes |
|---|---|---|---|---|
| fenics-dolfinx | 0.11.0 | LGPL-3.0-or-later | 3D FEM (Nédélec + AMS magnetostatics, DC conduction) | LGPL: used as a library, unmodified |
| fenics-basix | 0.11.0 | MIT | finite elements | |
| fenics-ffcx | 0.11.0 | LGPL-3.0-or-later | form compiler (JIT) | needs the env's C compiler on PATH; `pcb_em_sim.env.import_dolfinx()` prepends `sys.prefix/bin` |
| fenics-ufl | 2026.1.0 | LGPL-3.0-or-later | form language | |
| petsc / petsc4py | 3.25.6 | BSD-2-Clause | linear solvers | real build |
| hypre | 3.2.1 | Apache-2.0 OR MIT | AMS / BoomerAMG preconditioners | |
| mpich | 5.0.1 | MPICH licence (permissive, BSD-style) | MPI | |
| mpi4py | 4.1.2 | BSD-3-Clause | MPI bindings | |
| compilers | 2.0.0 | BSD-3-Clause (metapackage; clang/LLVM: Apache-2.0 WITH LLVM-exception) | JIT compilation | |
| make | 4.4.1 | GPL-3.0-or-later | build tool used by JIT tool chains | build tool only, never linked into the tool |
| cmake | 4.5.1 | BSD-3-Clause | build tool | |

## Local web UI (J8)

| Package | Version | Licence (SPDX) | Role |
|---|---|---|---|
| fastapi | 0.165.2 | MIT | HTTP API |
| starlette | 1.10.0 | BSD-3-Clause | ASGI toolkit, static files |
| uvicorn | 0.55.0 | BSD-3-Clause | ASGI server (127.0.0.1 only) |
| python-multipart | 0.0.34 | Apache-2.0 | uploads |
| jinja2 | 3.1.6 | BSD-3-Clause | HTML report and UI templates |

Vendored front-end libraries (if any) are listed by the UI job with their licences.

## Tests and optional extras

| Package | Version | Licence (SPDX) | Role | Notes |
|---|---|---|---|---|
| pytest | 9.2.0 | MIT | unit tests | |
| setuptools / pip | 84.2.1 / 26.3 | MIT | packaging | |
| playwright | 1.65.3 | Apache-2.0 | headless UI test (J8) | browsers are downloaded by `python -m playwright install chromium` (Chromium: BSD-3-Clause and others) |
| anthropic | 2.17.0 | Apache-2.0 | optional datasheet LLM layer (only with `ANTHROPIC_API_KEY`) | never produces numbers by itself |
| joblib | 1.6.0 | BSD-3-Clause | PyPEEC dependency | |
| pypeec | 5.8.0 | MPL-2.0 | optional PEEC cross-check | installed `--no-deps` from the pinned `scripts/requirements-crosscheck.txt` together with scilogger 1.2.5 (BSD-2-Clause), scisave 1.6.0 (BSD-2-Clause), jsonschema 4.26.0 (MIT), jsonschema-specifications 2025.9.1 (MIT), referencing 0.37.0 (MIT), rpds-py 2026.9.1 (MIT), attrs 26.1.0 (MIT) msgpack 1.2.4 (Apache-2.0) and joblib 1.6.0 (BSD-3-Clause): its viewer stack (PySide6 LGPL-3.0, VTK BSD-3-Clause, pyvista MIT, rasterio BSD-3-Clause; about 1 GB) is not needed for meshing and solving and is left out |

## External, never bundled

| Tool | Licence | Use |
|---|---|---|
| FastHenry 3.0.1 | non-commercial, no redistribution (MIT original + FastFieldSolvers terms) | optional user-installed validator for loop inductance (decision #14 = A) |
| KiCad 9.0.9 (`kicad-cli`) | GPL-3.0-or-later | used once by J2 (from the official dmg, not installed) to export the ODB++, IPC-2581, Gerber and KiCad-9 test fixtures in `tests/fixtures/`; not a runtime dependency |
| COMSOL Multiphysics / MPh, Ansys Maxwell / PyAEDT | commercial | targets of `export-reference` scripts; not installed |

## pip-only path (no DOLFINx)

`pip install -e .[core,ui]` installs tier 0/1, the importers and the UI from PyPI (lower bounds in
`pyproject.toml`). DOLFINx is not on pip, so `--refine` (tier 2) then stops with a clear
"tier 2 needs FEniCSx/DOLFINx ... create the conda environment" message
(`pcb_em_sim.errors.FeatureUnavailable`); `pcb-em-sim doctor` shows which tiers are available.

The extras carry upper bounds (next major release) so a future major version cannot break the install. For a
reproducible install use the generated constraints file, which pins every package of a fresh `[core,ui]` install
(55 pins, CPython 3.12 on macOS arm64):
```
python -m pip install -e ".[core,ui]" -c scripts/constraints-pip.txt
```
This path is checked verbatim by `scripts/check_pip_install.py`: a fresh venv over a non-conda interpreter
(python.org CPython 3.12.2), `pip install -e ".[core,ui]" -c scripts/constraints-pip.txt`, then `--version`, an import
of the 100 x 100 mm board, `doctor` reporting tier 2 unavailable, the installed versions compared with the constraints
and `import_dolfinx()` raising the conda advice. The last run is committed in `docs/design/pip_install_check.log`;
rerun it with `PCBEM_PIP_CHECK=1 PCBEM_PIP_PYTHON=/path/to/python3.12 python -m pytest tests/unit/test_pip_install.py`
(needs PyPI access). Regenerate the pins with `--write-constraints scripts/constraints-pip.txt` when the conda pins move.

## PyPEEC cross-check install (optional)

pypeec 5.8.0 declares its Qt/VTK viewer as hard dependencies, and a pip extra cannot say
`--no-deps`. The lean install, verbatim from the repository root in either environment:

```
python -m pip install --no-deps -r scripts/requirements-crosscheck.txt
```

`scripts/requirements-crosscheck.txt` pins pypeec and every runtime dependency that the conda
environment or the `core` extra does not already provide. The `crosscheck` extra in
`pyproject.toml` pins the same dependencies except pypeec itself
(`pip install -e ".[core,crosscheck]"` followed by `pip install --no-deps pypeec==5.8.0`).
Checked on 2026-12-06: `pypeec.run_mesher_data` and `pypeec.run_solver_data` (all of pypeec except the viewer) import without the
viewer stack; only `run_viewer_*` / `run_plotter_*` need it.
