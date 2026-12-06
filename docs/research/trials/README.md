# Hands-on solver trials (job J1)

Machine: AMD Ryzen 7 9800X3D (8 cores / 16 threads), 15 GiB RAM, Linux 6.18 under WSL2, Python 3.12.16 (conda-forge).
All trials share one benchmark definition: [`benchmarks.py`](benchmarks.py) (geometry, exact/analytic references,
closed-form models). `python3 benchmarks.py` prints every reference value with its source.

| Folder | Candidate | What it runs |
|---|---|---|
| [`fem2d-skfem/`](fem2d-skfem/) | 2D / axisymmetric FEM (scikit-fem + gmsh) | microstrip, stripline, coupled lines, peak E, Rac/Rdc, circular loop L and axis H |
| [`fasthenry/`](fasthenry/) | PEEC, FastHenry 3.0.1 | rectangular and circular loop L, square-bar Rac/Rdc, trace loop over a return plane |
| [`fenicsx/`](fenicsx/) | 3D FEM, FEniCSx/DOLFINx 0.11 (Nedelec + AMS) | rectangular loop L and H 5 mm above it; round 2: slab refinement, ball-average H, H-map L2 |
| [`pypeec/`](pypeec/) | voxel PEEC, PyPEEC 5.8.0 | rectangular loop L |
| [`peec-window/`](peec-window/) | PyPEEC + FastHenry, board scale | hot loop over a 100 x 100 mm plane: windowing error and run time (round 2) |
| [`fenicsx-uloop/`](fenicsx-uloop/) | 3D FEM (DOLFINx) DC conduction + magnetostatics | third engine for the board hot loop: DC cross-check of FastHenry and PyPEEC (round 4) |
| [`closed-form/`](closed-form/) | IPC-2141, Wheeler, Hammerstad-Jensen, Grover, ... | baseline on the same benchmarks |
| [`llm-only/`](llm-only/) | Claude Opus/Sonnet/Haiku 5.5 with no tools | 10 benchmark questions |

`make_results.py` collects every trial into [`results.json`](results.json) (the file the gate test reads).

## One-time environment (all solver trials)

```bash
# micromamba in user space (no root access and no system pip on this machine; bzip2 missing, so extract with Python)
mkdir -p ~/opt && cd ~/opt
curl -Ls -o micromamba.tar.bz2 https://micro.mamba.pm/api/micromamba/linux-64/latest
python3 -c "import tarfile; tarfile.open('micromamba.tar.bz2','r:bz2').extract('bin/micromamba','.')"
export MAMBA_ROOT_PREFIX=~/opt/mamba
~/opt/bin/micromamba create -y -p ~/opt/envs/pcbem -c conda-forge python=3.12 numpy scipy matplotlib \
    fenics-dolfinx=0.11 mpich petsc4py gmsh python-gmsh scikit-fem compilers make cmake git   # 24 s
~/opt/envs/pcbem/bin/python -m pip install pypeec==5.8.0                                    # 12 s
export PATH=~/opt/envs/pcbem/bin:$PATH   # DOLFINx JIT-compiles forms and needs the conda gcc on PATH
```

Resolved versions: python 3.12.16, numpy 2.5.5, scipy 1.18.1, scikit-fem 12.0.2, gmsh 4.15.2, fenics-dolfinx 0.11.0,
petsc 3.25.6 (real), hypre 3.2.0, mpich 5.0.1, gcc 15.3.0, pypeec 5.8.0, FastHenry 3.0.1 (built from source).
Not available as packages on this machine: openEMS (no conda-forge/pip package; PyPI entry is a placeholder),
Elmer (no conda-forge package; PPA needs root), Palace (Spack/source build), GetDP (apt only, needs root).
Large outputs (meshes, FastHenry `out/`) are gitignored.
