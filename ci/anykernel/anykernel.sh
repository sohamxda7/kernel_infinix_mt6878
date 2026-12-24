# shellcheck shell=sh disable=SC1091,SC2034,SC2154,SC2289
# (sourced by AnyKernel3's update-binary; its variables come from ak3-core.sh)
### AnyKernel3 script for the Infinix Note 50s 5G+ (X6870) and Note 50X 5G+ (X6857, X6857B)
## Kernel only: replaces the kernel in boot of the running slot, after saving the old boot image
## to /sdcard/Predator. Nothing else is touched.

### AnyKernel setup
# global properties
properties() { '
kernel.string=@KERNEL_STRING@
do.devicecheck=1
do.modules=0
do.systemless=0
do.cleanup=1
do.cleanuponabort=1
device.name1=Infinix-X6870
device.name2=X6870
device.name3=x6870_h781
device.name4=Infinix-X6857B
device.name5=X6857B
device.name6=x6857b_h782
device.name7=Infinix-X6857
device.name8=X6857
supported.versions=
supported.patchlevels=
supported.vendorpatchlevels=
'; } # end properties

# boot shell variables
BLOCK=boot;
IS_SLOT_DEVICE=1;
SLOT_SELECT=active;
RAMDISK_COMPRESSION=auto;
PATCH_VBMETA_FLAG=0;
NO_MAGISK_CHECK=1;

# import functions/variables and setup patching - see for reference (DO NOT REMOVE)
. tools/ak3-core.sh;

# Extra checks before anything is written.
# 1. The running kernel must be a 6.1 GKI with KMI generation 11, or an earlier release of this one.
running=$(uname -r);
case "$running" in
  6.1.*-android14-11-*|6.1.*-Predator-g*) ui_print "Running kernel: $running";;
  *) abort "Running kernel $running is not android14-6.1 KMI 11. Aborting...";;
esac;

# 2. The new kernel must be lz4 legacy (magic 02 21 4c 18).
[ -f "$AKHOME/Image.lz4" ] || abort "Image.lz4 missing from the zip. Aborting...";
magic=$(head -c 4 "$AKHOME/Image.lz4" | od -An -tx1 | tr -d ' \n');
[ "$magic" = "02214c18" ] || abort "Image.lz4 is not lz4 legacy. Aborting...";

# boot install
split_boot; # boot has no ramdisk on these phones (init_boot holds it)

# 3. The current boot must be header v4, lz4 legacy kernel, no ramdisk.
info="$SPLITIMG/infotmp";
[ -f "$info" ] || abort "Could not read the boot header. Aborting...";
hdr=$(sed -n 's/^HEADER_VER *\[\([0-9]*\)\].*/\1/p' "$info");
kfmt=$(sed -n 's/^KERNEL_FMT *\[\(.*\)\].*/\1/p' "$info");
[ "$hdr" = "4" ] || abort "boot$SLOT is header v$hdr, expected v4. Aborting...";
[ "$kfmt" = "lz4_legacy" ] || abort "boot$SLOT kernel is $kfmt, expected lz4_legacy. Aborting...";
[ -s "$SPLITIMG/ramdisk.cpio" ] && abort "boot$SLOT has a ramdisk; expected none. Aborting...";

# 4. Stock firmware: every stock module was checked against this firmware's vendor_dlkm build.
fw=$(getprop ro.vendor_dlkm.build.version.incremental 2>/dev/null);
if [ -z "$fw" ]; then
  mnt=/tmp/ak3-vendor_dlkm;
  mkdir -p $mnt;
  for b in /dev/block/mapper/vendor_dlkm$SLOT /dev/block/by-name/vendor_dlkm$SLOT; do
    [ -e "$b" ] && mount -o ro "$b" $mnt 2>/dev/null && break;
  done;
  [ -f $mnt/etc/build.prop ] && fw=$(file_getprop $mnt/etc/build.prop ro.vendor_dlkm.build.version.incremental);
  umount $mnt 2>/dev/null;
fi;
[ -n "$fw" ] || abort "Could not read the firmware version. Aborting...";
checked="@FIRMWARE@";
case " $checked " in
  *" $fw "*) ui_print "Stock firmware @FIRMWARE_NAME@ (vendor_dlkm $fw): OK";;
  *) abort "This kernel is checked only for stock firmware @FIRMWARE_NAME@ (vendor_dlkm $checked); yours is $fw. Aborting...";;
esac;

# 5. Save the boot image that is there now. No saved copy, no flash.
# /data/media/0 is /sdcard, by the path that works in an app's root shell and in recovery alike.
# In a recovery that cannot decrypt the storage, the folder Android is not there under its name.
store=/data/media/0;
[ -d "$store/Android" ] || abort "The internal storage is not readable here, so your boot image cannot be saved. Flash from the running system instead. Aborting...";
old=$(strings "$SPLITIMG/kernel" | sed -n 's/^Linux version \([0-9A-Za-z._+-]*\) .*/\1/p' | head -n1);
name="boot$SLOT-${old:-unknown}-$(sha256sum "$BOOTIMG" | cut -c1-8).img";
backup="$store/Predator/$name";
mkdir -p "$store/Predator";
cmp -s "$BOOTIMG" "$backup" || cp -f "$BOOTIMG" "$backup";
sync;
echo 3 > /proc/sys/vm/drop_caches; # compare with what is stored, not with what is cached
cmp -s "$BOOTIMG" "$backup" || { rm -f "$backup"; abort "Your boot image could not be saved (64 MB needed). Aborting..."; };
chown 1023:1023 "$store/Predator" "$backup"; # media_rw, so that file managers can show it
chmod 775 "$store/Predator";
chmod 664 "$backup";
ui_print "Saved your current boot: /sdcard/Predator/$name" "Keep a copy of it on a computer.";

# 6. Flash, read it back and compare. If it is not what was written, the old image goes back.
# written <file> <offset>: does the partition hold this file at this offset?
written() {
  [ -s "$1" ] || return 1;
  sync;
  echo 3 > /proc/sys/vm/drop_caches;
  tail -c "+$(($2 + 1))" "$BLOCK" | head -c "$(wc -c < "$1")" | cmp -s - "$1";
}
ui_print "Flashing the kernel to boot$SLOT";
# repack with the new kernel only and flash; in a subshell, so that a failure gets here too
(flash_boot) || rm -f "$AKHOME/boot-new.img";
# the kernel of a header v4 image starts at 4096: a cut-off image does not pass as a good one
if ! written "$AKHOME/boot-new.img" 0 || ! written "$AKHOME/Image.lz4" 4096; then
  written "$BOOTIMG" 0 || cat "$BOOTIMG" > "$BLOCK";
  written "$BOOTIMG" 0 && abort "The new kernel could not be written. Your old boot is in place. Aborting...";
  abort "boot$SLOT is damaged. Do not reboot: flash /sdcard/Predator/$name to boot$SLOT first. Aborting...";
fi;
ui_print "Read back and compared: OK";
## end boot install

ui_print " ";
ui_print "Root: BakaSU (KernelSU) and SUSFS, built in.";
ui_print "Open the BakaSU manager app to grant root.";
