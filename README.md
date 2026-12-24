# MT6878 GKI kernel for the Infinix Note 50s 5G+ and Note 50x 5G

**Built on Google's newest 6.1 kernel. Root built in. Every stock driver kept.**
One zip for both phones, rebuilt automatically when Linux, SUSFS or BakaSU moves.

**[Download](https://github.com/sohamxda7/kernel_infinix_mt6878/releases)** ·
**[Changelog](CHANGELOG.md)** ·
**[Kernel source](https://github.com/sohamxda7/kernel_infinix_mt6878/branches)**

## Features

- **Always fresh.** Based on Google's `android14-6.1-lts`: 39 stable Linux releases ahead of the stock 6.1.157, with
  important fixes picked before the next one is out.
- **Rooted at the core.** [BakaSU](https://github.com/Baka-SU/BakaSU) and
  [SUSFS](https://gitlab.com/simonpunk/susfs4ksu) are compiled in, all hiding features included.
  No LKM, no module to install.
- **Built to sleep.** RCU work is batched and moved off the busy path on all cores, and idle apps stay frozen through
  suspend and resume. Google measured
  [63 % less time to thaw all tasks](https://github.com/torvalds/linux/commit/d10e136e6614582bd2f0d70615f796ae062bb600)
  (20.6 to 7.6 ms) with the epoll, select and poll changes.
- **Quieter guard dog.** KFENCE no longer interrupts every core each time it takes a sample. Qualcomm measured
  [1 to 4 % less power](https://android.googlesource.com/kernel/common/+/511c84d766c081d4caebd10b7d1704caac3ce8c7) in
  some audio and video cases.
- **Sharper memory.** Recent upstream MGLRU work: folio prefetch from Xiaomi, dying apps give their memory back sooner
  (Google), one hard lockup less.
- **BBR by default.** CUBIC and Reno stay one command away.
- **ThinLTO** with the same Clang that built the stock kernel.
- **Hardened.** CFI, shadow call stack and module signature checks all stay on.

Both numbers are the upstream authors' own, from their test devices. Nothing is measured on these phones yet.

## Status

| | |
|---|---|
| Note 50s 5G+ (X6870), Note 50x 5G (X6857B) | one zip, stock firmware `160SP03` |
| Stock modules of both phones | symbols, CRCs, struct layouts and vendor hooks they use all match |
| Emulator boot | passes: root driver starts, BBR active, suspend freezer clean |
| **Phone boot** | **not reported yet. The first releases are pre-releases until it is** |

## What stays stock

Google's `gki_defconfig` plus a short list of lines, all in [`ci/pins.json`](ci/pins.json) under `config_delta`.
Only the kernel in `boot` is replaced. Vendor modules, device tree and ramdisk are not touched. No overclock, no
governor tweaks, no placebo.

## Hiding and spoofing

All SUSFS tools are there: paths, mounts, maps, kstat, open redirect, uname, cmdline. **No path, version or command
line is changed until you set it**; only the usual KernelSU unmounting for apps without root is on from the start.
Hardware attestation is not touched: apps that check it still see an unlocked phone.

## Flash

You need an **unlocked bootloader** and stock firmware `160SP03` (see the build number in Settings). The zip checks the
model and the firmware and stops if they do not match. It cannot check the bootloader.

1. Back up your `boot` partition.
2. Rooted with Magisk or a patched `init_boot`? Put the stock `init_boot` back first.
3. Flash the zip in a kernel flasher app or custom recovery.
4. Reboot, then install the matching [BakaSU manager](https://github.com/Baka-SU/BakaSU/releases).

A system update replaces the kernel. Flash again only when a release lists your new firmware.

Prefer CUBIC? As root: `sysctl -w net.ipv4.tcp_congestion_control=cubic`

## Branches

| Branch | Holds |
|---|---|
| `main` | this page, the changelog and the CI that builds and checks everything |
| `android14-6.1.x` | the kernel: Google's full history with our commits on top, one branch per Linux version |

Release tags point at the exact source commit. To build one yourself (Linux, 30 GB of free disk, the `repo` tool):

```
ci/scripts/fetch.sh ~/work https://github.com/sohamxda7/kernel_infinix_mt6878
ci/scripts/build.sh ~/work
```

## Credits

Every cherry-picked patch keeps its **original author, date and message**. BakaSU and SUSFS come in as one commit each
that names the exact upstream commit. Thank you to Google and the Linux kernel community, the [BakaSU](https://github.com/Baka-SU/BakaSU) team and the KernelSU family,
[simonpunk](https://gitlab.com/simonpunk/susfs4ksu) for SUSFS and
[osm0sis](https://github.com/osm0sis/AnyKernel3) for AnyKernel3.

Linux, this repository and the BakaSU kernel code: GPL-2.0. SUSFS: GPL-3.0 by its `LICENSE` file. AnyKernel3: see its
own licence. Unofficial: not made or endorsed by Google, Infinix, MediaTek or Qualcomm. No warranty, you flash at your
own risk.
