# Predator Kernel · Infinix Note 50s 5G+ and Note 50X 5G+

**Google's newest 6.1 kernel. Tuned for battery and speed. Root built in.**
One zip for both phones, rebuilt automatically when Linux, SUSFS or BakaSU moves.

**[Download](https://github.com/sohamxda7/kernel_infinix_mt6878/releases)** ·
**[Changelog](CHANGELOG.md)** ·
**[Kernel source](https://github.com/sohamxda7/kernel_infinix_mt6878/branches)**

## Features

- **Always fresh.** Google's `android14-6.1-lts`, 39 Linux releases ahead of the stock 6.1.157, with the next fixes
  already in.
- **Rooted at the core.** [BakaSU](https://github.com/Baka-SU/BakaSU) and
  [SUSFS](https://gitlab.com/simonpunk/susfs4ksu) are compiled in with every hiding feature. No LKM, no module.
- **Battery.** Background kernel work is batched on all cores, idle apps stay frozen through suspend, short alarms no
  longer hold the phone awake for two seconds. Google measured
  [63 % less time to thaw all tasks](https://github.com/torvalds/linux/commit/d10e136e6614582bd2f0d70615f796ae062bb600),
  Qualcomm [1 to 4 % less power](https://android.googlesource.com/kernel/common/+/511c84d766c081d4caebd10b7d1704caac3ce8c7)
  in some audio and video cases.
- **Speed.** Built with Google's AutoFDO profile, so the compiler knows which code phones really run. Google measured
  [4.2 % faster cold app starts and 3.3 % faster boot](https://android.googlesource.com/kernel/common/+/refs/heads/android15-6.6/android/gki/aarch64/afdo/README.md)
  with it on a Pixel 8 with Linux 6.6. In our emulator benchmark, opening files needs 7 % fewer kernel instructions,
  waking threads 8 %, binder calls 4 %.
- **Responsive.** The GPU and other sleeping parts wake up without waiting in line. Google measured
  [66 to 70 % shorter waits](https://lore.kernel.org/linux-pm/20261102040348.4154728-1-chungkai@google.com/) for the UI
  on two Android phones.
- **Memory.** The latest MGLRU work, faster cleanup of closed apps, and apps give memory back without blocking
  themselves.
- **Storage.** Realtime requests go first on UFS, reads look ahead correctly again, file opens take fewer locks.
- **Network.** BBR by default, fewer ACKs on fast downloads, the newest TCP fixes.
- **Safe.** CFI, shadow call stack and module signature checks all stay on.

## What works

Every release has to pass all of this before it goes out:

| | |
|---|---|
| Stock modules of both phones | symbols, CRCs, struct layouts and vendor hooks all match |
| Emulator boot | root driver starts, BBR active, suspend and resume clean |
| Your zip | built on GitHub from this source, with a signed build record |

The kernel boots and runs on a real phone.

Phones: Note 50s 5G+ (X6870) and Note 50X 5G+ (X6857 global, X6857B India) on stock firmware `160SP03`.

## What stays stock

Google's `gki_defconfig` plus a [short list of lines](ci/pins.json) (`config_delta`). Only the kernel in `boot` is
replaced: vendor modules, device tree and ramdisk are not touched. No overclock, no placebo. `uname -r` shows
`6.1.x-Predator-g…`: the real Linux version, the name and the commit it was built from.

## Hiding and spoofing

All SUSFS tools are there: paths, mounts, maps, kstat, open redirect, uname, cmdline. **Nothing is spoofed until you set
it.** Hardware attestation is not touched: apps that check it still see an unlocked phone.

## Flash

You need an **unlocked bootloader** and stock firmware `160SP03`. The zip checks the model and the firmware, saves your
current `boot` to `/sdcard/Predator` (keep a copy on a computer), and reads back what it wrote.

1. Rooted with Magisk or a patched `init_boot`? Put the stock `init_boot` back first.
2. Flash the zip in a kernel flasher app or custom recovery.
3. Reboot and install the [BakaSU manager](https://github.com/Baka-SU/BakaSU/releases).

A system update replaces the kernel. Flash again when a release lists your new firmware.

## Branches

| Branch | Holds |
|---|---|
| `main` | this page, the changelog and the CI that builds and checks everything |
| `android14-6.1.x` | the kernel: Google's full history with our commits on top, one branch per Linux version |

Build it yourself (Linux, 30 GB of free disk, the `repo` tool):

```
ci/scripts/fetch.sh ~/work https://github.com/sohamxda7/kernel_infinix_mt6878
ci/scripts/build.sh ~/work
```

## Credits

Every patch keeps its **original author, date and message**. Thank you to Google and the Linux kernel community, the
[BakaSU](https://github.com/Baka-SU/BakaSU) team and the KernelSU family,
[simonpunk](https://gitlab.com/simonpunk/susfs4ksu) for SUSFS, [osm0sis](https://github.com/osm0sis/AnyKernel3) for
AnyKernel3 and [WildKernels](https://github.com/WildKernels/kernel_patches) for the patch collection.

Linux, this repository and the BakaSU kernel code: GPL-2.0. SUSFS: GPL-3.0 by its `LICENSE` file. AnyKernel3: see its
own licence. Unofficial: not made or endorsed by Google, Infinix, MediaTek or Qualcomm. No warranty, you flash at your
own risk.
