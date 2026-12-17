# shellcheck shell=sh disable=SC1091,SC2034,SC2154,SC2289
# (sourced by AnyKernel3's update-binary; its variables come from ak3-core.sh)
### AnyKernel3 script for the Infinix Note 50s 5G+ (X6870) and Note 50x 5G (X6857B)
## Kernel only: replaces the kernel in boot of the running slot. Nothing else is touched.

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
supported.versions=
supported.patchlevels=
supported.vendorpatchlevels=
'; } # end properties

# boot shell variables
BLOCK=boot;
IS_SLOT_DEVICE=1;
RAMDISK_COMPRESSION=auto;
PATCH_VBMETA_FLAG=0;
NO_MAGISK_CHECK=1;

# import functions/variables and setup patching - see for reference (DO NOT REMOVE)
. tools/ak3-core.sh;

# Extra checks before anything is written.
# 1. The running kernel must be a 6.1 GKI with KMI generation 11 (stock is 6.1.157-android14-11).
running=$(uname -r);
case "$running" in
  6.1.*-android14-11-*) ui_print "Running kernel: $running";;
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
[ -n "$fw" ] || abort "Could not read the firmware version. Flash from Android with Kernel Flasher. Aborting...";
checked="@FIRMWARE@";
case " $checked " in
  *" $fw "*) ui_print "Stock firmware @FIRMWARE_NAME@ (vendor_dlkm $fw): OK";;
  *) abort "This kernel is checked only for stock firmware @FIRMWARE_NAME@ (vendor_dlkm $checked); yours is $fw. Aborting...";;
esac;

ui_print "Flashing the kernel to boot$SLOT";
flash_boot; # repack with the new kernel only and flash
## end boot install

ui_print " ";
ui_print "Built in: @KSU@";
ui_print "init_boot must be stock: no Magisk or KernelSU patch.";
ui_print "Root: use only a KernelSU-Next manager APK (normal or";
ui_print "spoofed) from the same release. Uninstall every other";
ui_print "root manager, then reboot.";
