#!/usr/bin/env bash
# Sign the manager APK with the project key (APK v2 only, as KernelSU-Next requires),
# then check it is exactly what the kernel will accept.
# usage: sign_apk.sh UNSIGNED_APK OUT_APK
# env:   KSUN_KEYSTORE_B64 KSUN_KEYSTORE_PASSWORD KSU_VERSION ANDROID_HOME [SPOOFED=1]
set -euo pipefail
in=$1 out=$2
here=$(cd "$(dirname "$0")" && pwd)
pins=$here/../pins.json
pin() { python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); [d:=d[k] for k in sys.argv[2:]]; print(d)' "$pins" "$@"; }
: "${KSUN_KEYSTORE_B64:?missing}" "${KSUN_KEYSTORE_PASSWORD:?missing}"
[[ $KSU_VERSION =~ ^3[0-9]{4}$ ]]

bt=$(find "$ANDROID_HOME/build-tools" -mindepth 1 -maxdepth 1 -type d | sort -V | tail -1)
ks=$(mktemp)
trap 'rm -f "$ks" "$out.aligned"' EXIT
base64 -d <<< "$KSUN_KEYSTORE_B64" > "$ks"

"$bt/zipalign" -P 16 -f 4 "$in" "$out.aligned"
"$bt/apksigner" sign --ks "$ks" --ks-type PKCS12 --ks-pass env:KSUN_KEYSTORE_PASSWORD \
  --v1-signing-enabled false --v2-signing-enabled true --v3-signing-enabled false --v4-signing-enabled false \
  --out "$out" "$out.aligned"
rm -f "$out.idsig"

# Checks: signature valid, v2 only, the cert the kernel trusts, package and version.
"$bt/apksigner" verify --verbose "$out" | grep -E "^Verified using v[1-4]" 
want="$(pin kernelsu_next manager_cert_size):$(pin kernelsu_next manager_cert_sha256)"
got=$(python3 -I -B "$here/ksu_sig.py" "$out")
[[ $got == "$want" ]] || { echo "manager cert $got != kernel's $want" >&2; exit 1; }
badging=$("$bt/aapt2" dump badging "$out")
if [[ ${SPOOFED:-0} == 1 ]]; then
  pkg_re="[a-z]{6}\.[a-z]{6}\.[a-z]{6}"; name_re="[^']*"   # random package name
else
  pkg_re=$(pin kernelsu_next manager_package); pkg_re=${pkg_re//./\\.}; name_re="[^']*"
fi
grep -qE "^package: name='$pkg_re' versionCode='$KSU_VERSION' versionName='$name_re'" <<< "$badging" || {
  grep "^package:" <<< "$badging" >&2; echo "package, versionCode or versionName is wrong" >&2; exit 1; }
if [[ ${SPOOFED:-0} == 1 ]] && grep -q "^package: name='$(pin kernelsu_next manager_package)'" <<< "$badging"; then
  echo "spoofed manager kept the original package name" >&2; exit 1; fi
grep -q " lib/arm64-v8a/libksud.so$" <<< "$(unzip -l "$out")" || { echo "libksud.so missing" >&2; exit 1; }
echo "manager signed: $got, versionCode $KSU_VERSION"
