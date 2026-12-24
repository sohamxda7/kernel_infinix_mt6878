#!/usr/bin/env python3
"""Make the AnyKernel3 zip (one for both phones) from a Kleaf dist dir.

usage: package.py --dist DIST --ak3 AK3_SRC --pkg PKG --release-tag 6.1.N-YYYYMMDD[-M]
Writes PKG/release/<zip>. The release text comes from notes.py.
"""
import argparse
import json
import os
import re
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
PINS = json.load(open(os.path.join(ROOT, "ci", "pins.json")))
FIXED_TIME = (2020, 1, 1, 0, 0, 0)
RELEASE_TAG = r"6\.1\.\d+-\d{8}(?:-\d+)?"


def zip_name(release_tag):
    return (f"MT6878-GKI-{release_tag}-AnyKernel3-BakaSU-{PINS['bakasu']['tag']}-"
            f"SUSFS-{PINS['susfs']['version']}-Note50s-Note50x.zip")


def render_script(release_tag):
    """anykernel.sh of one release: the template with its placeholders filled in."""
    linux = release_tag.split("-")[0]
    names = " / ".join(f"{p['name']} ({p['model']})" for p in PINS["phones"].values())
    fw = PINS["stock_firmware"]
    if not (re.fullmatch(r"[0-9A-Za-z]+", fw["name"]) and fw["vendor_dlkm_incremental"]
            and all(re.fullmatch(r"\d+", v) for v in fw["vendor_dlkm_incremental"])):
        raise SystemExit("bad stock_firmware pin")
    with open(os.path.join(ROOT, "ci", "anykernel", "anykernel.sh")) as f:
        script = f.read()
    title = f"MT6878 GKI, Linux {linux} ({release_tag}) for {names}"
    script = script.replace("@KERNEL_STRING@", title)
    return script.replace("@FIRMWARE_NAME@", fw["name"]).replace("@FIRMWARE@", " ".join(fw["vendor_dlkm_incremental"]))


def add(z, arcname, data, mode=0o644):
    info = zipfile.ZipInfo(arcname, FIXED_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = (0o100000 | mode) << 16
    z.writestr(info, data)


def package(dist, ak3, pkg, release_tag):
    if not re.fullmatch(RELEASE_TAG, release_tag):
        raise SystemExit("bad release tag")
    linux = release_tag.split("-")[0]
    rel = os.path.join(pkg, "release")
    os.makedirs(rel, exist_ok=True)
    with open(os.path.join(dist, "Image.lz4"), "rb") as f:
        kernel_lz4 = f.read()
    script = render_script(release_tag)
    with zipfile.ZipFile(os.path.join(rel, zip_name(release_tag)), "w") as z:
        for base, dirs, files in os.walk(ak3):
            dirs[:] = sorted(d for d in dirs if d not in (".git", "ramdisk", "patch", "modules"))
            for name in sorted(files):
                full = os.path.join(base, name)
                arc = os.path.relpath(full, ak3)
                if arc in ("anykernel.sh", "README.md") or arc.startswith(".git"):
                    continue
                with open(full, "rb") as f:
                    add(z, arc, f.read(), 0o755 if os.access(full, os.X_OK) else 0o644)
        add(z, "anykernel.sh", script.encode(), 0o755)
        add(z, "Image.lz4", kernel_lz4)
        add(z, "version", f"Linux {linux}, release {release_tag}\n".encode())
    print("packaged", zip_name(release_tag))


def main():
    ap = argparse.ArgumentParser()
    for k in ("dist", "ak3", "pkg", "release-tag"):
        ap.add_argument("--" + k, required=True)
    a = ap.parse_args()
    package(a.dist, a.ak3, a.pkg, a.release_tag)


if __name__ == "__main__":
    main()
