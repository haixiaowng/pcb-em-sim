# Trial: PEEC with FastHenry 3.0.1

**Candidate family:** (d) PEEC / partial inductance. **Solver:** FastHenry 3.0.1 (MIT 1994-2012, 64-bit fixes by
FastFieldSolvers), master branch of https://github.com/ediloren/FastHenry2 (commit 363e43e, 2015-09-08).
**Licence warning:** the MIT notice in `src/fasthenry/induct.h` grants use "for internal, noncommercial purposes" and
forbids redistribution without MIT's consent. Not OSI open source. Internal use only; do not vendor or redistribute.
**Decision (Haixiao, 2026-12-06):** optional, user-installed external validator only; never bundled.

## Install (about 4 min, of which 7 s compile)
```bash
mkdir -p ~/opt/src && cd ~/opt/src && git clone --depth 1 https://github.com/ediloren/FastHenry2.git && cd FastHenry2
export PATH=~/opt/envs/pcbem/bin:$PATH          # conda-forge gcc 15.3 (no system compiler on this machine)
sh config x64     # prints "test: x64: unexpected operator" (bashism under dash); harmless, or run with bash
make CC=gcc CFLAGS="-O2 -DFOUR -m64 -fcommon -std=gnu89 -Wno-implicit-function-declaration -Wno-implicit-int \
     -Wno-int-conversion -Wno-incompatible-pointer-types" all     # K&R C: modern gcc errors without these flags
```

## Rerun
`~/opt/envs/pcbem/bin/python run_fasthenry.py --fh ~/opt/src/FastHenry2/bin/fasthenry` -> `results_fasthenry.json`,
log `run_fasthenry.log`; `.inp` decks and `Zc.mat` outputs go to `out/` (gitignored).

## Benchmarks
- B4 rectangular loop 20 x 10 mm, round wire r 0.25 mm -> equal-GMD square 0.4355 mm, DC (1 Hz): segment/filament refinement.
- B4b circular loop R 10 mm as an area-preserving 32/64/128-gon.
- B9s Rac/Rdc of a 1 x 1 mm Cu bar at 1 MHz (reference: scikit-fem 2D eddy-current solve of the same section).
- B12 PCB hot loop: 1 mm x 35 um trace U-loop (20 x 10 mm) returning through a 30 x 20 mm, 35 um plane 0.2 mm below,
  joined by a via segment; plane discretisation 20/40/60 per side, 1 MHz. No exact reference (shows plane cost and convergence).

## What broke
1. `config` uses `==` in `test` -> fails under `/bin/sh` (dash); the default makefiles still worked.
2. K&R C needs `-std=gnu89 -fcommon` and warning downgrades with gcc 15.
3. Element names must start with `E` (a via named `V1` was rejected: "What is the following line?").
4. My first driver ignored the exit status (FastHenry does exit with status 1 on a bad deck) and silently re-read a
   stale `Zc.mat`, so three different plane meshes "gave" identical answers; now `Zc.mat` is deleted before each run
   and both the exit status and the output file are checked.
5. Ground-plane nodes use `+ name (x,y,z)` continuation lines; the syntax is only documented in the PDF manual.

## Reuse after the re-plan
`run_fh`/`polyloop`/`hot_loop` show the write-deck -> subprocess -> parse-Zc.mat pattern; usable as an *external
reference validator* for loop L (licence permitting), not as a bundled engine.
