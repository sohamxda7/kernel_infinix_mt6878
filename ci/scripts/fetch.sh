#!/usr/bin/env bash
# Fetch everything a build needs, each at its pin in ci/pins.json.
# usage: fetch.sh WORKDIR SOURCE_URL
#   SOURCE_URL  git repository that holds our kernel source branch
# Leaves WORKDIR/src (workspace, common/ on our pinned commit), BakaSU, susfs4ksu, ak3.
set -euo pipefail

work=${1:?WORKDIR required}; source_url=${2:?SOURCE_URL required}
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=ci/scripts/retry.sh
. "$here/retry.sh"
pin() { python3 -I -c 'import functools,json,sys; print(functools.reduce(lambda d,k: d[k], sys.argv[2].split("."), json.load(open(sys.argv[1]))))' "$here/../pins.json" "$1"; }

mkdir -p "$work/src" "$work/logs"; work=$(cd "$work" && pwd)

echo "::group::Google workspace: every project at a pinned commit"
cd "$work/src"
retry repo init -q -u "$(pin manifest_url)" -b "$(pin manifest_branch)" --depth=1 --no-use-superproject </dev/null
cp "$here/../manifest.xml" .repo/manifests/pinned.xml
retry repo init -q -m pinned.xml </dev/null
retry repo sync -q -c -j"$(nproc)" --no-tags --no-clone-bundle --fail-fast
echo "::endgroup::"

echo "::group::our kernel source branch $(pin source.branch)"
sha=$(pin source.sha)
# one commit more than ours: the Google base commit below them
retry git -C common fetch -q --no-tags --depth=$(($(pin source.commits) + 1)) "$source_url" "$sha"
git -C common checkout -q --detach "$sha"
[ "$(git -C common rev-parse "HEAD~$(pin source.commits)")" = "$(pin base.sha)" ] || { echo "our branch is not on the pinned Google commit" >&2; exit 1; }
git -C common log --oneline "-$(pin source.commits)"
echo "::endgroup::"

echo "::group::BakaSU, SUSFS, AnyKernel3"
git init -q "$work/BakaSU"
retry git -C "$work/BakaSU" fetch -q --tags "$(pin bakasu.url)" "+refs/heads/*:refs/remotes/origin/*"
git init -q "$work/susfs4ksu"  # one commit: the full history is 780 MB
retry git -C "$work/susfs4ksu" fetch -q --no-tags --depth=1 "$(pin susfs.url)" "$(pin susfs.sha)"
git init -q "$work/ak3"  # one commit
retry git -C "$work/ak3" fetch -q --no-tags --depth=1 "$(pin anykernel3.url)" "$(pin anykernel3.commit)"
git -C "$work/ak3" checkout -q --detach "$(pin anykernel3.commit)"
for x in "BakaSU $(pin bakasu.sha)" "susfs4ksu $(pin susfs.sha)"; do
  git -C "$work/${x% *}" cat-file -e "${x#* }^{commit}"
done
echo "::endgroup::"
