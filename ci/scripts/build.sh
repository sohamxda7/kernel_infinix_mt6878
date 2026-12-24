#!/usr/bin/env bash
# Build twice with Kleaf, same toolchain, same flags: the clean Google kernel as the
# reference for the gates, then ours. usage: build.sh WORKDIR   (after fetch.sh)
# Leaves WORKDIR/dist (ours), WORKDIR/upstream (reference facts), WORKDIR/mainline
# (metadata of the upstream commits we cherry-picked), WORKDIR/system_dlkm (modules).
set -euo pipefail

work=$(cd "${1:?WORKDIR required}" && pwd)
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=ci/scripts/retry.sh
. "$here/retry.sh"
pin() { python3 -I -c 'import functools,json,sys; print(functools.reduce(lambda d,k: d[k], sys.argv[2].split("."), json.load(open(sys.argv[1]))))' "$here/../pins.json" "$1"; }
src=$work/src dist=$work/dist up=$work/upstream
base=$(pin base.sha) ours=$(pin source.sha) lto=$(pin lto)
cd "$src"

kleaf() { # DISTDIR
  tools/bazel run --config=stamp --lto="$lto" //common:kernel_aarch64_dist -- --destdir="$1"
  cp bazel-bin/common/kernel_aarch64_config/out_dir/.config "$1/kernel.config"
}

echo "::group::credits: upstream commits behind our cherry-picks"
git init -q --bare "$work/mainline"
# Android-only commits live in Google's tree, all others in Linus' tree
picked() {
  git -C common log --format='%x01%s%n%B' "$base..$ours" | awk -v android="$1" '
    /^\001/ { is = ($0 ~ /ANDROID: /) ? 1 : 0 }
    is == android && match($0, /^\(cherry picked from commit [0-9a-f]+\)$/) { print substr($0, 28, 40) }' | sort -u
}
mapfile -t linus < <(picked 0)
mapfile -t google < <(picked 1)
get=(git -C "$work/mainline" fetch -q --no-tags --depth=2 --filter=blob:none)  # with file lists, without files
[ ${#linus[@]} -eq 0 ] || retry "${get[@]}" https://kernel.googlesource.com/pub/scm/linux/kernel/git/torvalds/linux "${linus[@]}"
[ ${#google[@]} -eq 0 ] || retry "${get[@]}" "$(pin base.url)" "${google[@]}"
echo "${#linus[@]} commits from Linux, ${#google[@]} from Android"
echo "::endgroup::"

echo "::group::reference: clean Google kernel at ${base:0:12}, --lto=$lto"
git -C common checkout -q --detach "$base"
kleaf "$work/dist-google"
mkdir -p "$up"
cp "$work/dist-google/kernel.config" "$work/dist-google/vmlinux.symvers" "$up/"
stat -c %s "$work/dist-google/Image" >"$up/image-size"
python3 -I -B "$here/btf.py" "$work/dist-google/vmlinux" >"$up/btf.tsv"
rm -rf "$work/dist-google"
echo "::endgroup::"

echo "::group::our kernel at ${ours:0:12}, --lto=$lto"
git -C common checkout -q --detach "$ours"
git -C build/kernel apply --index "$here/../kleaf.patch"
stamp="$(git -C build/kernel log -1 --format=%ct) +0000"
GIT_AUTHOR_DATE=$stamp GIT_COMMITTER_DATE=$stamp git -C build/kernel -c user.name=build -c user.email=build@localhost \
  commit -q -m "kleaf: pass system_trusted_key through define_common_kernels"
kleaf "$dist"
mkdir -p "$work/system_dlkm"
tar -xzf "$dist/system_dlkm_staging_archive.tar.gz" -C "$work/system_dlkm"
echo "::endgroup::"
find "$dist" -maxdepth 1 -type f -printf "%s %f\n" | sort -k2
