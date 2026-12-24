#!/usr/bin/env bash
# Boot the built Image in the QEMU arm64 "virt" machine with a small busybox system:
# load signed modules, check root driver, network and RCU defaults, freeze and thaw all
# tasks, then read the kernel log. The log is the input of gate N8. Not a phone boot.
# usage: qemu.sh IMAGE MODULES_DIR OUT_LOG
# env: BUSYBOX (static arm64 busybox), QEMU, QEMU_ARGS (extra options), QEMU_CPU
set -euo pipefail

image=${1:?IMAGE}; mods=${2:?MODULES_DIR}; out=${3:?OUT_LOG}
: "${BUSYBOX:?set BUSYBOX}"
QEMU=${QEMU:-qemu-system-aarch64}
tmp=$(mktemp -d "${out}.XXXXXX"); trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp"/root/{bin,proc,sys,mods,tmp,dev}
cp "$BUSYBOX" "$tmp/root/bin/busybox"
chmod 755 "$tmp/root/bin/busybox"
find "$mods" -name '*.ko' -exec cp {} "$tmp/root/mods/" \;

cat >"$tmp/root/init" <<'EOS'
#!/bin/busybox sh
b=/bin/busybox
$b mount -t proc proc /proc
$b mount -t sysfs sys /sys
$b mount -t tmpfs tmpfs /tmp
for n in 'null c 1 3' 'urandom c 1 9'; do set -- $n; [ -e /dev/$1 ] || $b mknod /dev/$1 $2 $3 $4; done
$b echo 1 > /proc/sys/kernel/printk
$b echo "T_VERSION $($b uname -r)"
pass=0
while :; do
  prog=0
  for m in /mods/*.ko; do
    [ -e /tmp/$($b basename $m).done ] && continue
    if $b insmod $m 2>/dev/null; then : > /tmp/$($b basename $m).done; prog=1; pass=$((pass+1)); fi
  done
  [ $prog = 0 ] && break
done
$b echo "T_MODULES loaded $pass of $($b ls /mods | $b wc -l)"
tainted=0; for t in /sys/module/*/taint; do v=$($b cat $t); case "$v" in *E*) tainted=$((tainted+1));; esac; done
$b echo "T_UNSIGNED_COUNT $tainted"
ksu=$($b dmesg | $b grep -c 'KernelSU: ')
[ "$ksu" -gt 0 ] && $b echo "T_KSU ok, $ksu log lines" || $b echo "T_KSU silent"
tcp=/proc/sys/net/ipv4/tcp_congestion_control
$b echo "T_TCP_DEFAULT $($b cat $tcp)"
$b echo "T_TCP_AVAIL $($b cat /proc/sys/net/ipv4/tcp_available_congestion_control)"
rc=0; $b sh -c "echo bic > $tcp" 2>/dev/null || rc=$?
$b echo "T_TCP_BIC rc=$rc now=$($b cat $tcp)"
rc=0; $b sh -c "echo cubic > $tcp" 2>/dev/null || rc=$?
$b echo "T_TCP_CUBIC rc=$rc now=$($b cat $tcp)"
$b echo "T_CFG $($b zcat /proc/config.gz | $b grep -E '^CONFIG_(LTO_CLANG_THIN|CFI_CLANG|DEFAULT_TCP_CONG)=' | $b tr '\n' ' ')"
$b echo "T_RCU_LAZY $($b cat /sys/module/rcutree/parameters/enable_rcu_lazy)"
for i in 1 2 3 4 5 6 7 8; do $b sleep 100000 & done
$b echo 0 > /sys/module/suspend/parameters/pm_test_delay
$b echo freezer > /sys/power/pm_test
ok=0; i=0
while [ $i -lt 20 ]; do $b echo freeze > /sys/power/state && ok=$((ok+1)); i=$((i+1)); done
$b echo "T_FREEZER $ok of $i"
# case matters: "PM: suspend debug:" is not "BUG:"
bad='CFI failure|Oops|BUG:|Unable to handle|WARNING: CPU|disagrees about|rotected symbol|exports protected|Problem parsing|module verification failed|detected stall|soft lockup|blocked for more than'
$b echo "T_DMESG_BAD $($b dmesg | $b grep -E "$bad" | $b wc -l)"
$b dmesg | $b grep -E "$bad" | $b head -20
$b echo T_END
# if this does nothing, init ends and the kernel panics: the machine then exits (panic=-1, -no-reboot)
$b poweroff -f
EOS
chmod 755 "$tmp/root/init"
(cd "$tmp/root" && find . | cpio -o -H newc -R 0:0 2>/dev/null | gzip -1) >"$tmp/initramfs.cpio.gz"

echo "T_IMAGE_SHA $(sha256sum "$image" | cut -d' ' -f1)" >"$out"
rc=0
# shellcheck disable=SC2086
timeout -s KILL 900 "$QEMU" ${QEMU_ARGS:-} -M virt -cpu "${QEMU_CPU:-cortex-a57}" -smp 4 -m 2048 -nic none -nographic -no-reboot \
  -kernel "$image" -initrd "$tmp/initramfs.cpio.gz" \
  -append "console=ttyAMA0 earlycon=pl011,0x9000000 loglevel=4 panic=-1" >>"$out" 2>&1 || rc=$?
grep -a 'T_' "$out" || true
echo "qemu exit $rc"
grep -aq '^T_END' "$out" || { echo "the emulator did not finish:"; tail -20 "$out"; exit 1; }
