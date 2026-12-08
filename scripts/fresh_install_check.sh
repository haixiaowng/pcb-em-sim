#!/usr/bin/env bash
# Fresh-install check (job J9): run one of the README's install blocks VERBATIM into a new, isolated install
# root, from a clean clone of the committed HEAD, and keep the raw log.
#
#   scripts/fresh_install_check.sh [INSTALL_ROOT] [RAW_LOG] [BLOCK]
#
#   INSTALL_ROOT  default ~/opt/fresh: own micromamba binary, own (empty) package cache, env INSTALL_ROOT/envs/pcbem,
#                 so the working environment ~/opt/envs/pcbem is never touched. Must not exist yet.
#   RAW_LOG       default /tmp/pcbem_fresh_install_raw.log
#   BLOCK         macos (default) or linux: the README block between <!-- install:BLOCK:begin/end --> markers.
#
# The README block reads PCBEM_OPT, which is the only thing set from outside. Remove the root afterwards
# (rm -rf INSTALL_ROOT) if disk space matters. The committed, trimmed macOS log is
# docs/install/install_log_macos.txt (made by scripts/trim_install_log.py from the raw log).
# The Linux variant is what docker/linux-spotcheck/Dockerfile runs (untested by the builder).
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
ROOT="${1:-$HOME/opt/fresh}"
RAW="${2:-/tmp/pcbem_fresh_install_raw.log}"
BLOCK="${3:-macos}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/pcbem-fresh-XXXXXX")"

if [ -e "$ROOT" ]; then
  echo "refusing: $ROOT exists (a fresh install needs a new root)" >&2
  exit 2
fi

block="$WORK/install_$BLOCK.sh"
awk -v b="$BLOCK" '$0 ~ "<!-- install:" b ":begin -->" {on=1; next} $0 ~ "<!-- install:" b ":end -->" {on=0} on && !/^```/' \
  "$REPO/README.md" > "$block"
[ -s "$block" ] || { echo "no install:$BLOCK block in README.md" >&2; exit 2; }

if [ -d "$REPO/.git" ]; then
  git clone -q "$REPO" "$WORK/pcb-em-sim"
  commit="$(git -C "$WORK/pcb-em-sim" rev-parse HEAD)"
else                                    # e.g. a Docker build context without .git
  cp -R "$REPO" "$WORK/pcb-em-sim"
  commit="(no git metadata: copy of $REPO)"
fi

machine() {
  if [ "$(uname -s)" = Darwin ]; then
    echo "$(sysctl -n machdep.cpu.brand_string), $(sysctl -n hw.ncpu) cores, $(( $(sysctl -n hw.memsize) / 1073741824 )) GiB, $(sw_vers -productName) $(sw_vers -productVersion) ($(uname -sr))"
  else
    cpu="$(grep -m1 'model name' /proc/cpuinfo 2>/dev/null | cut -d: -f2 | sed 's/^ //')"
    mem="$(awk '/MemTotal/{printf "%.0f", $2/1048576}' /proc/meminfo 2>/dev/null)"
    os="$(. /etc/os-release 2>/dev/null && echo "$PRETTY_NAME")"
    wsl=""; grep -qi microsoft /proc/version 2>/dev/null && wsl=" (WSL)"
    echo "${cpu:-$(uname -m)}, $(nproc) cores, ${mem:-?} GiB, ${os:-Linux}$wsl ($(uname -sr))"
  fi
}

shacmd="sha256sum"; command -v sha256sum >/dev/null || shacmd="shasum -a 256"

{
  echo "### pcb-em-sim fresh-install check (README block: $BLOCK)"
  echo "### date: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "### repository commit: $commit"
  echo "### README block sha256: $($shacmd "$block" | cut -d' ' -f1)"
  echo "### machine: $(machine)"
  echo "### install root: PCBEM_OPT=$ROOT (new, own micromamba and package cache; ~/opt/envs/pcbem untouched)"
  echo "### note: pip's user download cache and Playwright's browser cache are per user and were not cleared"
  echo "### free disk before: $(df -h "$HOME" | awk 'NR==2{print $4}')"
  echo "### the README block, run verbatim with 'bash -euv -o pipefail' (each line is echoed before it runs):"
  echo "### ---------------------------------------------------------------------------"
} | tee "$RAW"

start=$(date +%s)
set +e
( cd "$WORK/pcb-em-sim" && PCBEM_OPT="$ROOT" bash -euv -o pipefail "$block" ) 2>&1 \
  | while IFS= read -r line; do printf '[%5ss] %s\n' "$(( $(date +%s) - start ))" "$line"; done | tee -a "$RAW"
status=${PIPESTATUS[0]}
set -e

{
  echo "### ---------------------------------------------------------------------------"
  echo "### exit status of the README block: $status"
  echo "### wall time: $(( $(date +%s) - start )) s"
  echo "### size of the fresh install root: $(du -sh "$ROOT" 2>/dev/null | cut -f1)"
  echo "### free disk after: $(df -h "$HOME" | awk 'NR==2{print $4}')"
} | tee -a "$RAW"
exit "$status"
