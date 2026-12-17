#!/usr/bin/env bash
# Add KernelSU-Next and SUSFS to the kernel source (built in, not a module).
# usage: ksu.sh COMMON_DIR    env: KSU_SHA KSU_VERSION KSU_TAG SUSFS_SHA
#
# - KernelSU-Next is copied in as plain files (no .git) at common/KernelSU-Next and
#   hooked into drivers/ the same way its setup.sh does.
# - Kleaf builds without .git, so the version and tag are pinned in its Kbuild, and the
#   manager it accepts is set to our manager signing certificate only.
# - The SUSFS kernel patch must apply exactly: no offset, no fuzz. Anything else fails.
set -euo pipefail
common=$(cd "$1" && pwd)
here=$(cd "$(dirname "$0")" && pwd)
pins=$here/../pins.json
pin() { python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); [d:=d[k] for k in sys.argv[2:]]; print(d)' "$pins" "$@"; }

[[ $KSU_SHA =~ ^[0-9a-f]{40}$ && $SUSFS_SHA =~ ^[0-9a-f]{40}$ ]] || { echo "bad KSU/SUSFS sha" >&2; exit 1; }
[[ $KSU_VERSION =~ ^3[0-9]{4}$ && $KSU_TAG =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "bad KSU version/tag" >&2; exit 1; }
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

fetch() { # url sha dir
  git init -q "$3"
  git -C "$3" fetch -q --depth=1 "$1" "$2"
  [[ $(git -C "$3" rev-parse FETCH_HEAD) == "$2" ]] || { echo "$1 did not give $2" >&2; exit 1; }
  git -C "$3" checkout -q FETCH_HEAD
}
fetch "$(pin kernelsu_next url)" "$KSU_SHA" "$tmp/ksun"
fetch "$(pin susfs url)" "$SUSFS_SHA" "$tmp/susfs"

# KernelSU-Next: plain copy of what the kernel build needs, then the setup.sh hooks.
mkdir "$common/KernelSU-Next"
cp -a "$tmp/ksun/kernel" "$tmp/ksun/uapi" "$tmp/ksun/LICENSE" "$common/KernelSU-Next/"
ln -s ../KernelSU-Next/kernel "$common/drivers/kernelsu"
# shellcheck disable=SC2016  # a literal make variable
printf '\nobj-$(CONFIG_KSU) += kernelsu/\n' >> "$common/drivers/Makefile"
sed -i '/^endmenu/i source "drivers/kernelsu/Kconfig"' "$common/drivers/Kconfig"
[[ $(grep -c 'source "drivers/kernelsu/Kconfig"' "$common/drivers/Kconfig") == 1 ]] || { echo "Kconfig hook not added once" >&2; exit 1; }

kb=$common/KernelSU-Next/kernel/Kbuild
list="$(pin kernelsu_next manager_cert_size):$(pin kernelsu_next manager_cert_sha256)"
edit() { # regex replacement
  [[ $(grep -c "$1" "$kb") == 1 ]] || { echo "Kbuild: '$1' not found exactly once (upstream changed?)" >&2; exit 1; }
  sed -i "s|$1.*|$2|" "$kb"
  grep -qxF "$2" "$kb" || { echo "Kbuild: edit to '$2' failed" >&2; exit 1; }
}
edit '^KSU_VERSION_FALLBACK := ' "KSU_VERSION_FALLBACK := $KSU_VERSION"
edit '^KSU_VERSION_TAG_FALLBACK := ' "KSU_VERSION_TAG_FALLBACK := $KSU_TAG"
edit '^KSU_NEXT_MANAGER_LIST := ' "KSU_NEXT_MANAGER_LIST := $list"

# SUSFS: its kernel patch plus its new files.
for f in "$tmp/susfs/kernel_patches/fs/"*.c "$tmp/susfs/kernel_patches/include/linux/"*.h; do
  case $f in *.c) dst=$common/fs;; *) dst=$common/include/linux;; esac
  [[ ! -e $dst/$(basename "$f") ]] || { echo "SUSFS would overwrite $dst/$(basename "$f")" >&2; exit 1; }
  cp "$f" "$dst/"
done
patch=$tmp/susfs/$(pin susfs patch)
(cd "$common" && patch -p1 --dry-run --no-backup-if-mismatch -F 0 < "$patch") > "$tmp/dry.log" 2>&1 || { cat "$tmp/dry.log" >&2; echo "SUSFS patch does not apply" >&2; exit 1; }
if grep -E "offset|fuzz|FAILED|Reversed|ignored" "$tmp/dry.log" >&2; then echo "SUSFS patch does not apply cleanly (offset/fuzz)" >&2; exit 1; fi
(cd "$common" && patch -p1 --no-backup-if-mismatch -F 0 < "$patch") > /dev/null
[[ -z $(find "$common" \( -name '*.orig' -o -name '*.rej' \) -print -quit) ]] || { echo "patch left .orig/.rej files" >&2; exit 1; }

susfs_ver=$(sed -n 's/^#define SUSFS_VERSION "\(v[0-9.]*\)"/\1/p' "$common/include/linux/susfs.h")
echo "KernelSU-Next $KSU_TAG ($KSU_VERSION) $KSU_SHA, SUSFS $susfs_ver $SUSFS_SHA, manager $list"
