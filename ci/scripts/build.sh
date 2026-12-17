#!/usr/bin/env bash
# Sync Google's android14-6.1-lts kernel at an exact merge tag, apply our
# patches, add KernelSU-Next and SUSFS, and build the GKI kernel with Kleaf.
# usage: build.sh WORKDIR UPSTREAM_TAG UPSTREAM_SHA
# env:   KSU_SHA KSU_VERSION KSU_TAG SUSFS_SHA (from detect.py)
# Leaves: WORKDIR/src (workspace), WORKDIR/dist (Kleaf dist), WORKDIR/pkg/release
#         (resolved manifest + source tarball).
set -euo pipefail

work=$1 tag=$2 tag_sha=$3
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
pins=$root/ci/pins.json
pin() { python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$pins" "$1"; }

[[ $tag =~ ^android14-6\.1\.[0-9]+_r00$ ]] || { echo "bad tag $tag" >&2; exit 1; }
[[ $tag_sha =~ ^[0-9a-f]{40}$ ]] || { echo "bad sha $tag_sha" >&2; exit 1; }

src=$work/src dist=$work/dist rel=$work/pkg/release
mkdir -p "$src" "$dist" "$rel"
cd "$src"

echo "::group::repo sync $(pin manifest_branch)"
repo init -q -u "$(pin manifest_url)" -b "$(pin manifest_branch)" --depth=1 --no-use-superproject </dev/null
repo sync -q -c -j"$(nproc)" --no-tags --no-clone-bundle --fail-fast
echo "::endgroup::"

echo "::group::check out $tag"
git -C common fetch -q --depth=1 "$(pin common_url)" "refs/tags/$tag:refs/tags/$tag"
got=$(git -C common rev-parse "refs/tags/$tag^{commit}")
[[ $got == "$tag_sha" ]] || { echo "tag $tag is $got, expected $tag_sha" >&2; exit 1; }
git -C common checkout -q --detach "$tag_sha"
repo manifest -r -o "$rel/manifest-resolved.xml"
echo "::endgroup::"

echo "::group::apply patches"
# Our commits carry the build time: Kleaf takes the kernel build date ("#1 SMP PREEMPT <date>")
# from the newest commit in common, so this shows when the release was built, not Google's tag date.
date=$(date -u +%Y-%m-%dT%H:%M:%SZ)
export GIT_AUTHOR_NAME=sohamxda7 GIT_AUTHOR_EMAIL=sohamxda7@users.noreply.github.com
export GIT_COMMITTER_NAME=$GIT_AUTHOR_NAME GIT_COMMITTER_EMAIL=$GIT_AUTHOR_EMAIL
export GIT_AUTHOR_DATE=$date GIT_COMMITTER_DATE=$date
for p in "$root"/ci/patches/build-kernel/*.patch; do git -C build/kernel apply --index "$p"; done
git -C build/kernel commit -q -m "kleaf: pass system_trusted_key through define_common_kernels"
for p in "$root"/ci/patches/common/*.patch; do git -C common apply --index "$p"; done
echo "::endgroup::"

echo "::group::KernelSU-Next and SUSFS"
bash "$here/ksu.sh" "$src/common"
git -C common add -A
git -C common commit -q -m "ANDROID: GKI: MT6878: stock module cert, KernelSU-Next $KSU_TAG ($KSU_VERSION), SUSFS"
[[ -z $(git -C common status --porcelain) ]] || { echo "tree not clean after commit" >&2; exit 1; }
echo "::endgroup::"

echo "::group::source tarball"
ver=${tag#android14-}; ver=${ver%_r00}
git -C common archive --format=tar --prefix="common-$ver/" HEAD | xz -T0 -6 > "$rel/source-common-$ver.tar.xz"
echo "::endgroup::"

echo "::group::kleaf build"
tools/bazel run --config=stamp --lto="$(pin lto)" //common:kernel_aarch64_dist -- --destdir="$dist" 2>&1 | tee "$work/kleaf.log"
grep -qF "KernelSU-Next version fallback: $KSU_VERSION" "$work/kleaf.log" || { echo "KernelSU-Next version not $KSU_VERSION in the build" >&2; exit 1; }
echo "::endgroup::"
find "$dist" -maxdepth 1 -type f -printf "%s %f\n" | sort -k2 | head -80
