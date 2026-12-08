# Linux spot check (untested here)

**Status: written on macOS, never built or run by the builder (job J9).** It exists so that the Linux / WSL2
install instructions in the main [README](../../README.md#linux-and-windows-11-via-wsl2-linux-64) can be
spot-checked with one command.

What it does: an Ubuntu 24.04 image with only `curl`, `bzip2`, `ca-certificates` and `git`, an unprivileged user,
and the repository copied in. Its command runs `scripts/fresh_install_check.sh ... linux`, which extracts the
README's Linux block and runs it verbatim (micromamba download, `micromamba create -f environment.yml`,
`pip install --no-deps -e .`, Playwright browsers, `pcb-em-sim --version`, `doctor`, `benchmarks --quick`) and writes
a raw log.

```bash
docker build -f docker/linux-spotcheck/Dockerfile -t pcbem-linux-spotcheck .
docker run --name pcbem-spot pcbem-linux-spotcheck
docker cp pcbem-spot:/home/pcbem/install_log_linux_raw.txt docs/install/install_log_linux.txt
docker rm pcbem-spot
```

Pass criteria: the log ends with `exit status of the README block: 0`, `uname -m` printed `x86_64`, `doctor` says
`Tier 2 (DOLFINx): available`, and the benchmark summary reads `N passed, 0 failed`.

What was checked on macOS instead: the conda part of `environment.yml` solves for linux-64 and linux-aarch64
(`micromamba create --dry-run --platform ...`, see the end of `docs/install/install_log_macos.txt`); that check
found and fixed `hypre=3.2.1`, which conda-forge does not build for linux-64. The pip part (gerbonara, rtree,
playwright, anthropic, joblib) was not resolved for Linux; all of them publish manylinux wheels or are pure
Python.

Known caveats: Playwright may warn about missing system libraries for WebKit in this minimal image (only the UI
tests need them; `sudo .../python -m playwright install-deps` fixes that on a real machine). On an Apple Silicon
Docker host, build with `--platform linux/amd64` (emulated, slow) to test the linux-64 block.
