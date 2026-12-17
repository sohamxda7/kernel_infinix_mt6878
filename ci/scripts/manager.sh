#!/usr/bin/env bash
# Build the KernelSU-Next manager APK (unsigned) from the same commit as the kernel,
# so kernel and manager always speak the same UAPI version. Signing is a separate job.
# usage: manager.sh WORKDIR OUT_APK    env: KSU_SHA KSU_BASE KSU_VERSION ANDROID_HOME [SPOOF=1]
# SPOOF=1 builds the spoofed manager with upstream's manager/spoof script: a random package name
# for every build, so apps cannot find the manager by its package name. The kernel finds the
# manager by its signing certificate, so both managers work with the same kernel.
# Needs: JDK 21, Android SDK, Rust (rustup). No secrets.
set -euo pipefail
work=$1 out=$2
here=$(cd "$(dirname "$0")" && pwd)
pins=$here/../pins.json
pin() { python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); [d:=d[k] for k in sys.argv[2:]]; print(d)' "$pins" "$@"; }
[[ $KSU_SHA =~ ^[0-9a-f]{40}$ && $KSU_BASE =~ ^[0-9a-f]{40}$ && $KSU_VERSION =~ ^3[0-9]{4}$ ]] || { echo "bad inputs" >&2; exit 1; }

ndk_ver=$(pin manager_build ndk)
bt_ver=$(pin manager_build build_tools)
platform=$(pin manager_build platform)

echo "::group::Android SDK"
yes | "$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager" --licenses > /dev/null || true
"$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager" --install "ndk;$ndk_ver" "build-tools;$bt_ver" "platforms;$platform" > /dev/null
ndk=$ANDROID_HOME/ndk/$ndk_ver
export ANDROID_NDK_ROOT=$ndk ANDROID_NDK_HOME=$ndk
echo "::endgroup::"

echo "::group::source $KSU_SHA"
src=$work/ksun
git init -q "$src"
git -C "$src" fetch -q --tags "$(pin kernelsu_next url)" "+$KSU_SHA:refs/heads/dev-susfs"
git -C "$src" checkout -q dev-susfs
# The manager's version is 30000 + commits of merge-base(HEAD, origin/dev): point origin/dev
# at the upstream base detect.py found, so the APK gets exactly the kernel's version.
git -C "$src" update-ref refs/remotes/origin/dev "$KSU_BASE"
[[ $(git -C "$src" merge-base HEAD refs/remotes/origin/dev) == "$KSU_BASE" ]]
[[ $((30000 + $(git -C "$src" rev-list --count "$KSU_BASE"))) == "$KSU_VERSION" ]] || { echo "version mismatch" >&2; exit 1; }
echo "::endgroup::"

# Spoof first: the script rewrites every file under manager/, so it must run before the
# ksud binary is copied in (a binary rewritten by sed no longer runs).
if [[ ${SPOOF:-0} == 1 ]]; then
  echo "::group::spoof the package name (upstream manager/spoof)"
  (cd "$src/manager" && bash ./spoof)
  if grep -rqF com.rifsxd.ksunext "$src/manager/app/src"; then echo "spoof left the original package name" >&2; exit 1; fi
  echo "::endgroup::"
fi

echo "::group::ksud (aarch64)"
llvm=$ndk/toolchains/llvm/prebuilt/linux-x86_64
sysroot=$llvm/sysroot
rustup toolchain install stable --profile minimal > /dev/null
rustup target add aarch64-linux-android > /dev/null
"$llvm/bin/clang" --target=aarch64-linux-gnu -c -nostdlib -o "$src/userspace/ksud/.lkm_image_bootstrap.o" "$src/userspace/ksud/src/lkm_image_bootstrap.S"
export CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER=$llvm/bin/aarch64-linux-android26-clang
export CC_aarch64_linux_android=$llvm/bin/aarch64-linux-android26-clang
export CXX_aarch64_linux_android=$llvm/bin/aarch64-linux-android26-clang++
export AR_aarch64_linux_android=$llvm/bin/llvm-ar
export BINDGEN_EXTRA_CLANG_ARGS_aarch64_linux_android="--sysroot=$sysroot -I$sysroot/usr/include/aarch64-linux-android -I$sysroot/usr/include"
(cd "$src/userspace/ksud" && cargo build --locked --release --target aarch64-linux-android)
rustc -V
mkdir -p "$src/manager/app/src/main/jniLibs/arm64-v8a"
cp "$src/userspace/ksud/target/aarch64-linux-android/release/ksud" "$src/manager/app/src/main/jniLibs/arm64-v8a/libksud.so"
echo "::endgroup::"

echo "::group::manager (unsigned release)"
(cd "$src/manager" && ./gradlew --no-daemon -q clean assembleRelease)
shopt -s nullglob
apks=("$src"/manager/app/build/outputs/apk/release/*.apk)
[[ ${#apks[@]} -eq 1 ]] || { echo "expected one APK, got ${#apks[@]}" >&2; exit 1; }
# Gradle strips libksud.so, so it is not byte-identical to the built ksud. Check instead that the
# spoof never rewrote it: ksud keeps upstream's default manager package name inside.
unzip -p "${apks[0]}" lib/arm64-v8a/libksud.so > "$work/libksud.check"
grep -qaF com.rifsxd.ksunext "$work/libksud.check" || { echo "libksud.so in the APK was modified" >&2; exit 1; }
cp "${apks[0]}" "$out"
ls -l "$out"
echo "::endgroup::"
