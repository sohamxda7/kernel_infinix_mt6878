#!/usr/bin/env python3
"""Make the AnyKernel3 zip and build-info.txt from a Kleaf dist dir.

usage: package.py --dist DIST --ak3 AK3_SRC --pkg PKG --release-tag vX --tag UPSTREAM_TAG
                  --tag-sha SHA --repo OWNER/NAME --run-url URL
env:   KSU_SHA KSU_VERSION KSU_TAG KSU_UAPI SUSFS_SHA SUSFS_VERSION (from detect.py)

PKG/release/   the kernel's release assets (the zip, build-info.txt, source, manifest)
The changelog, release notes and update.json are made later by notes.py, once the
manager APK is signed.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
PINS = json.load(open(os.path.join(ROOT, "ci", "pins.json")))
FIXED_TIME = (2020, 1, 1, 0, 0, 0)
ENV = {
    "KSU_SHA": r"[0-9a-f]{40}", "KSU_VERSION": r"3\d{4}", "KSU_TAG": r"v\d+\.\d+\.\d+", "KSU_UAPI": r"\d+",
    "SUSFS_SHA": r"[0-9a-f]{40}", "SUSFS_VERSION": r"v\d+\.\d+\.\d+",
}


def sha(path, algo="sha256"):
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def add(z, arcname, data, mode=0o644):
    info = zipfile.ZipInfo(arcname, FIXED_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = (0o100000 | mode) << 16
    z.writestr(info, data)


def main():
    ap = argparse.ArgumentParser()
    for k in ("dist", "ak3", "pkg", "release-tag", "tag", "tag-sha", "repo", "run-url"):
        ap.add_argument("--" + k, required=True)
    a = ap.parse_args()
    env = {}
    for k, pat in ENV.items():
        env[k] = os.environ.get(k, "")
        if not re.fullmatch(pat, env[k]):
            raise SystemExit(f"{k} missing or malformed")
    sub = re.fullmatch(PINS["tag_regex"], a.tag).group(1)
    ver = f"6.1.{sub}"
    rel = os.path.join(a.pkg, "release")
    os.makedirs(rel, exist_ok=True)
    image = open(os.path.join(a.dist, "Image"), "rb").read()
    release_string = re.search(rb"Linux version (\S+) ", image).group(1).decode()
    kernel_lz4 = open(os.path.join(a.dist, "Image.lz4"), "rb").read()
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    names = " / ".join(f"{p['name']} ({p['model']})" for p in PINS["phones"].values())

    # AnyKernel3 zip (one for both phones: same kernel, device check inside).
    ak3_name = f"MT6878-GKI-{ver}-AnyKernel3-Note50s-Note50x.zip"
    script = open(os.path.join(ROOT, "ci", "anykernel", "anykernel.sh")).read()
    script = script.replace("@KERNEL_STRING@", f"MT6878 GKI {release_string} for {names}")
    fw = PINS["stock_firmware"]
    if not (re.fullmatch(r"[0-9A-Za-z]+", fw["name"]) and fw["vendor_dlkm_incremental"]
            and all(re.fullmatch(r"\d+", v) for v in fw["vendor_dlkm_incremental"])):
        raise SystemExit("bad stock_firmware pin")
    script = script.replace("@FIRMWARE_NAME@", fw["name"]).replace("@FIRMWARE@", " ".join(fw["vendor_dlkm_incremental"]))
    script = script.replace("@KSU@", f"KernelSU-Next {env['KSU_TAG']} ({env['KSU_VERSION']}), SUSFS {env['SUSFS_VERSION']}")
    with zipfile.ZipFile(os.path.join(rel, ak3_name), "w") as z:
        for base, dirs, files in os.walk(a.ak3):
            dirs[:] = sorted(d for d in dirs if d not in (".git", "ramdisk", "patch", "modules"))
            for f in sorted(files):
                full = os.path.join(base, f)
                arc = os.path.relpath(full, a.ak3)
                if arc in ("anykernel.sh", "README.md") or arc.startswith(".git"):
                    continue
                add(z, arc, open(full, "rb").read(), 0o755 if os.access(full, os.X_OK) else 0o644)
        add(z, "anykernel.sh", script.encode(), 0o755)
        add(z, "Image.lz4", kernel_lz4)
        add(z, "version", (release_string + "\n").encode())

    info = (
        f"release_tag={a.release_tag}\nlinux={ver}\nkernel={release_string}\nupstream_tag={a.tag}\n"
        f"upstream_sha={a.tag_sha}\n"
        f"ksu_tag={env['KSU_TAG']}\nksu_version={env['KSU_VERSION']}\nksu_uapi={env['KSU_UAPI']}\n"
        f"ksu_sha={env['KSU_SHA']}\nksu_url={PINS['kernelsu_next']['url']}\n"
        f"susfs_version={env['SUSFS_VERSION']}\nsusfs_sha={env['SUSFS_SHA']}\nsusfs_url={PINS['susfs']['url']}\n"
        f"lto={PINS['lto']}\nzip={ak3_name}\nimage_lz4_sha256={hashlib.sha256(kernel_lz4).hexdigest()}\n"
        f"build_date={today}\nbuild_run={a.run_url}\n"
    )
    open(os.path.join(rel, "build-info.txt"), "w").write(info)
    print("packaged", ver, release_string)


if __name__ == "__main__":
    main()
