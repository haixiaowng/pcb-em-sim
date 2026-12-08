# Linux spot check of the README's linux-64 install block (job J9).
#
# UNTESTED BY THE BUILDER: it was written on macOS without Docker and has never been built or run.
# Haixiao: please run it once (or run the README's Linux block by hand on a Linux / WSL2 machine) and commit
# the log as docs/install/install_log_linux.txt.
#
# From the repository root:
#   docker build -f docker/linux-spotcheck/Dockerfile -t pcbem-linux-spotcheck .
#   docker run --name pcbem-spot pcbem-linux-spotcheck            # ~5-15 min: install + benchmarks --quick
#   docker cp pcbem-spot:/home/pcbem/install_log_linux_raw.txt docs/install/install_log_linux.txt
#   docker rm pcbem-spot
#
# The container runs scripts/fresh_install_check.sh with BLOCK=linux: the README block between
# <!-- install:linux:begin --> and <!-- install:linux:end -->, verbatim, as an unprivileged user, into
# /home/pcbem/opt. It needs network access (micromamba, conda-forge, PyPI, Playwright browsers) and about 4 GB
# of disk inside the container. On an arm64 host (e.g. Apple Silicon Docker) the image is linux-aarch64: the
# block's `uname -m` then prints aarch64 and its linux-64 micromamba will not run; build with
# `--platform linux/amd64` to test the x86_64 path under emulation (slow) or edit the URL to linux-aarch64.
FROM ubuntu:24.04

RUN apt-get update \
 && apt-get install -y --no-install-recommends curl bzip2 ca-certificates git \
 && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash pcbem
USER pcbem
WORKDIR /home/pcbem/pcb-em-sim
COPY --chown=pcbem:pcbem . .

CMD ["bash", "scripts/fresh_install_check.sh", "/home/pcbem/opt", "/home/pcbem/install_log_linux_raw.txt", "linux"]
