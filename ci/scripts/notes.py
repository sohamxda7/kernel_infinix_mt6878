#!/usr/bin/env python3
"""Write NOTES.md, the release page, and TITLE: what is new, what is inside, how to flash.

usage: notes.py --pkg PKG --release-tag T --repo-url URL
PKG/release/ already holds the AnyKernel3 zip (package.py). "What's new" is the entry of
this release in CHANGELOG.md; the rest is the same on every release. The text states only
what the build and the gates show. Phone results are added by hand after a real test.
"""
import argparse
import hashlib
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import package  # noqa: E402

PINS = package.PINS


def entry(tag):
    """The lines of one release in CHANGELOG.md."""
    with open(os.path.join(package.ROOT, "CHANGELOG.md"), encoding="utf-8") as f:
        text = f.read()
    m = re.search(rf"^## {re.escape(tag)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not m or not m.group(1).strip():
        raise SystemExit(f"no CHANGELOG.md entry for {tag}")
    return m.group(1).strip()


def title(tag):
    """Releases are numbered by their place in CHANGELOG.md, oldest = 1."""
    with open(os.path.join(package.ROOT, "CHANGELOG.md"), encoding="utf-8") as f:
        tags = re.findall(r"^## (\S+)$", f.read(), re.M)
    return (f"{PINS['kernel_name']} Kernel · Release {len(tags) - tags.index(tag)} · Linux 6.1.{PINS['base']['sublevel']} · "
            f"BakaSU {PINS['bakasu']['tag']} · SUSFS {PINS['susfs']['version']}")


def release_notes(tag, digest, repo):
    base, baka, susfs, fw = PINS["base"], PINS["bakasu"], PINS["susfs"], PINS["stock_firmware"]
    branch = PINS["source"]["branch"]
    return f"""\
**{PINS['kernel_name']} Kernel: Google's GKI, tuned and rooted. One zip for the Infinix Note 50s 5G+ and Note 50X 5G+.**

### What's new

{entry(tag)}

### Inside

| | |
|---|---|
| Linux | **6.1.{base['sublevel']}** LTS, Google `{base['branch']}` |
| Build | Clang {PINS['clang_version']}, **ThinLTO**, Google's **AutoFDO** profile |
| Root | **BakaSU {baka['tag']}** built in, multi-manager support on |
| Hiding | **SUSFS {susfs['version']}** built in, all hiding features included |
| Network | **BBR** by default, CUBIC and Reno one command away |
| Battery | lazy RCU on all cores, waits that do not disturb suspend, shorter alarm wake-ups |
| Memory and storage | newest MGLRU work, faster cleanup of closed apps, realtime requests first on UFS |
| Security | CFI, shadow call stack and module signature checks stay on |

### Flash

For the Note 50s 5G+ (X6870) and the Note 50X 5G+ (X6857 global, X6857B India). Unlocked bootloader and stock firmware
**{fw['name']}** needed; the zip checks the model and the firmware.

1. Flash the zip in a kernel flasher app or custom recovery. Your current `boot` is saved to
   `/sdcard/{PINS['kernel_name']}` first; keep a copy on a computer.
2. Reboot and install the [BakaSU {baka['tag']} manager](https://github.com/{baka['repo']}/releases/tag/{baka['tag']}).

> Passed every automatic check: the stock modules of both phones, an emulator boot and a clean kernel log.

Source: [`{branch}`]({repo}/tree/{PINS['source']['sha']}) · [all changes]({repo}/blob/main/CHANGELOG.md)
`sha256 {digest}`
"""


def write(pkg, release_tag, repo):
    if not re.fullmatch(package.RELEASE_TAG, release_tag):
        raise SystemExit("bad release tag")
    if release_tag.split("-")[0] != f"6.1.{PINS['base']['sublevel']}":
        raise SystemExit("release tag and pinned base disagree")
    with open(os.path.join(pkg, "release", package.zip_name(release_tag)), "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    with open(os.path.join(pkg, "NOTES.md"), "w", encoding="utf-8") as f:
        f.write(release_notes(release_tag, digest, repo.rstrip("/")))
    with open(os.path.join(pkg, "TITLE"), "w", encoding="utf-8") as f:
        f.write(title(release_tag) + "\n")


def main():
    ap = argparse.ArgumentParser()
    for k in ("pkg", "release-tag", "repo-url"):
        ap.add_argument("--" + k, required=True)
    a = ap.parse_args()
    write(a.pkg, a.release_tag, a.repo_url)


if __name__ == "__main__":
    main()
