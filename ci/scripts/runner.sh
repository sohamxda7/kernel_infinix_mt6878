#!/usr/bin/env bash
# Prepare a GitHub-hosted runner: free disk, add swap, pick the work disk.
# usage: runner.sh          env: SWAP_GB, MIN_WORK_GB
# Writes WORK=<dir> to $GITHUB_ENV.
set -euo pipefail

SWAP_GB=${SWAP_GB:-12}
MIN_WORK_GB=${MIN_WORK_GB:-30}
: "${GITHUB_ENV:?run this in a GitHub Actions job}"

free_gb() { df --output=avail -BG "$1" 2>/dev/null | tail -1 | tr -dc 0-9; }
roomiest() {
  local d f best="" bestfree=0
  for d in /mnt /; do
    f=$(free_gb "$d")
    if [ -n "$f" ] && [ "$f" -gt "$bestfree" ]; then best=$d; bestfree=$f; fi
  done
  echo "$best"
}

sudo rm -rf /usr/share/dotnet /usr/local/lib/android /opt/ghc /usr/local/.ghcup \
  /opt/hostedtoolcache/CodeQL
sudo docker image prune --all --force >/dev/null 2>&1 || true

swapdir=$(roomiest)
swapfile=${swapdir%/}/swap.kernel
[ "$(free_gb "$swapdir")" -ge $((SWAP_GB + MIN_WORK_GB)) ] || { echo "not enough disk for ${SWAP_GB} GB swap and the build" >&2; exit 1; }
sudo fallocate -l "${SWAP_GB}G" "$swapfile"
sudo chmod 600 "$swapfile"
sudo mkswap -q "$swapfile"
sudo swapon "$swapfile"

base=$(roomiest)
free=$(free_gb "$base")
[ "$free" -ge "$MIN_WORK_GB" ] || { echo "only ${free} GB free; need $MIN_WORK_GB" >&2; exit 1; }
work=${base%/}/work
[ "$base" = / ] && work=$HOME/work-kernel
sudo mkdir -p "$work"
sudo chown "$(id -u):$(id -g)" "$work"
echo "WORK=$work" >> "$GITHUB_ENV"
nproc
free -g
df -h / /mnt 2>/dev/null || true
echo "building in $work (${free} GB free, ${SWAP_GB} GB swap added)"
