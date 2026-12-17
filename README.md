# MT6878 GKI kernel for the Infinix Note 50s 5G+ and Note 50x 5G

| Phone | Model | Codename |
|---|---|---|
| Infinix Note 50s 5G+ | X6870 | x6870_h781 |
| Infinix Note 50x 5G | X6857B | x6857b_h782 |

Google's GKI kernel (android14-6.1, KMI 11) from the `android14-6.1-lts` branch, with
**KernelSU-Next** and **SUSFS** built in, compiled with **Clang ThinLTO**, plus a matching KernelSU-Next
manager in two builds: normal and **spoofed** (random package name). Stock config otherwise.
A new Linux 6.1 release, or a new KernelSU-Next or SUSFS version, is built, checked against every
stock module of both phones and released here and on the Telegram channel automatically.

## Update link (FKM, Kernel Flasher)

```
https://github.com/sohamxda7/kernel_infinix_mt6878/releases/latest/download/update.json
```

One link for both phones. It always points at the newest release.

## Install

Needs an unlocked bootloader and stock firmware **160SP03** (the zip checks it and refuses any other).

1. **Stock init_boot only.** If Magisk or KernelSU patched your `init_boot`, flash the stock
   `init_boot` of your firmware back first.
2. Back up your boot (Kernel Flasher: Backup).
3. Flash the AnyKernel3 zip from the [latest release](https://github.com/sohamxda7/kernel_infinix_mt6878/releases/latest)
   with Kernel Flasher or OrangeFox.
4. Install **one** KernelSU-Next manager APK from the same release: the normal one, or the
   **spoofed** one (random package name, so apps that look for root managers do not find it; a new
   name every release, so uninstall the old spoofed manager when you update). Use only this manager:
   uninstall Magisk, KernelSU, APatch and any other root manager. Reboot.

To go back, restore your boot backup. Root cannot be removed from the manager.
Never use `fastboot --disable-verity --disable-verification`: it is not needed and forces a data wipe.
No promise about Play Integrity or hiding root.

## What is in it

- Google `android14-6.1-lts` at the merge tag `android14-6.1.<N>_r00`, stock `gki_defconfig`.
- The stock firmware's module-signing certificate, so all stock modules load.
- [KernelSU-Next](https://github.com/pershoot/KernelSU-Next) (`dev-susfs`) and
  [SUSFS](https://gitlab.com/pershoot/susfs4ksu) (`gki-android14-6.1-lts-dev`); the exact commits are in each release.
- Clang ThinLTO. The kernel accepts only the manager signed by this repository.
- KernelSU-Next and SUSFS options follow their upstream defaults; any other config change from stock
  fails the build until it is reviewed.

## Checks

Nothing is released unless every check in `ci/scripts/gates.py` passes against the stock firmware of
both phones (`ci/checks/`): every stock module loads (symbols, CRCs, exports), GKI protected symbols,
vendor hooks and tracepoints, module-signing certificate, config, KernelSU-Next and SUSFS with only our
manager key, the zip and the manager's signature. If a patch does not apply or a check fails, nothing
is released and the channel is told.

## Licence

GPL-2.0 (`LICENSE`), like Linux. KernelSU-Next's kernel part is GPL-2.0, its manager GPL-3.0.
Each release ships the exact kernel source it was built from.
