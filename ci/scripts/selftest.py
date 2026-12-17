#!/usr/bin/env python3
"""Offline self-tests of the release tooling (no kernel build needed).

Each gate is run against known-good stock data and must PASS, then against
deliberately broken data and must FAIL. A gate that cannot fail is useless.
"""
import copy
import json
import os
import re
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import gates  # noqa: E402

FAILS = []


def check(name, cond):
    print(("ok   " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


def last():
    return gates.RESULTS[-1]["ok"]


def stock_cert_der():
    """The stock module cert, from the patch that builds it into the kernel."""
    import base64
    pem = open(os.path.join(ROOT, "ci/patches/common/0001-trust-stock-module-cert.patch")).read()
    body = pem.split("+-----BEGIN CERTIFICATE-----", 1)[1].split("+-----END CERTIFICATE-----", 1)[0]
    return base64.b64decode("".join(l[1:] for l in body.splitlines() if l.startswith("+")))


def fake_image(build_len, stock):
    """Image with system_certificates.S layout: build cert, .balign 8, stock cert, size."""
    import gzip
    cfg = b"CONFIG_MODULE_SIG=y\nCONFIG_MODULE_SIG_PROTECT=y\nCONFIG_SYSTEM_TRUSTED_KEYS=\"x.pem\"\n"
    img = bytearray(b"\x11" * 4096)
    start = len(img)
    img += b"\x30\x82" + (build_len - 4).to_bytes(2, "big") + b"\x5a" * (build_len - 4)
    img += b"\0" * (-len(img) % 8)
    img += stock
    end = len(img)
    img += b"\0" * (-len(img) % 8)
    img += (end - start).to_bytes(8, "little")
    img += b"\x11" * 64 + b"IKCFG_ST" + gzip.compress(cfg) + b"IKCFG_ED"
    return bytes(img)


def g7_selftest(tmp):
    stock = stock_cert_der()
    check("stock cert from patch matches pin",
          gates.hashlib.sha256(stock).hexdigest() == gates.PINS["stock_cert_der_sha256"])
    dist = os.path.join(tmp, "g7dist")
    loader_dir = os.path.join(tmp, "g7src", "common", "crypto", "asymmetric_keys")
    os.makedirs(dist)
    os.makedirs(loader_dir)
    src = os.path.join(tmp, "g7src")
    for build_len, patched, want, name in (
            (1357, False, False, "G7 fails: build cert padded, loader unpatched (v6.1.195 bug)"),
            (1357, True, True, "G7 passes: build cert padded, loader skips padding"),
            (1360, False, True, "G7 passes: no padding, loader unpatched"),
            (1360, True, True, "G7 passes: no padding, loader patched")):
        open(os.path.join(dist, "Image"), "wb").write(fake_image(build_len, stock))
        open(os.path.join(loader_dir, "x509_loader.c"), "w").write(
            "while (p < end) {\n" + ("\t\tif (*p == 0) {\n" if patched else "") + "}\n")
        gates.g_cert(src, dist)
        check(name, last() == want)
    # Stock cert missing from the list entirely: must fail.
    open(os.path.join(dist, "Image"), "wb").write(fake_image(1357, b"\x30\x82\x00\x10" + b"\0" * 16))
    gates.g_cert(src, dist)
    check("G7 fails: stock cert absent", not last())


def main():
    pins = gates.PINS
    tmp = tempfile.mkdtemp()

    # G4 module gate: stock vmlinux.symvers must pass for both phones.
    dist = os.path.join(tmp, "dist")
    os.makedirs(dist)
    stock = os.path.join(ROOT, "ci/checks/common/stock_vmlinux.symvers")
    shutil.copy(stock, os.path.join(dist, "vmlinux.symvers"))
    gates.g_modules(dist)
    check("G4 passes on stock symvers", last())
    # Flip the CRC of one widely used export: must fail.
    lines = open(stock).read().splitlines()
    out = []
    for line in lines:
        f = line.split("\t")
        if len(f) >= 4 and f[1] == "kmalloc_caches":
            f[0] = "0x%08x" % (int(f[0], 16) ^ 1)
        out.append("\t".join(f))
    open(os.path.join(dist, "vmlinux.symvers"), "w").write("\n".join(out) + "\n")
    gates.g_modules(dist)
    check("G4 fails on one flipped CRC", not last())
    # Same CRC but the export turned GPL-only / moved into a namespace: must fail.
    for idx, new in ((3, "EXPORT_SYMBOL_GPL"), (4, "SOME_NS")):
        out = []
        for line in lines:
            f = line.split("\t")
            if len(f) >= 4 and f[1] == "kmalloc_caches":
                while len(f) < 5:
                    f.append("")
                f[idx] = new if f[idx] != new else "EXPORT_SYMBOL"
            out.append("\t".join(f))
        open(os.path.join(dist, "vmlinux.symvers"), "w").write("\n".join(out) + "\n")
        gates.g_modules(dist)
        check(f"G4 fails when kmalloc_caches export {'type' if idx == 3 else 'namespace'} changes", not last())
    # Remove one export: must fail.
    open(os.path.join(dist, "vmlinux.symvers"), "w").write(
        "\n".join(l for l in lines if "\tkmalloc_caches\t" not in l) + "\n")
    gates.g_modules(dist)
    check("G4 fails on one removed export", not last())

    # detect: tag regex accepts only lts merge tags.
    rx = pins["tag_regex"]
    check("tag regex accepts android14-6.1.195_r00", re.fullmatch(rx, "android14-6.1.195_r00") is not None)
    for bad in ("android14-6.1.195_r01", "android14-6.1-2026-12_r1", "android15-6.6.1_r00", "android14-6.1.195_r00;x"):
        check(f"tag regex rejects {bad}", re.fullmatch(rx, bad) is None)

    # data integrity
    for phone in pins["phones"]:
        req = [l for l in open(os.path.join(ROOT, f"ci/checks/{phone}/requires.tsv")) if not l.startswith("#")]
        mods = [l for l in open(os.path.join(ROOT, f"ci/checks/{phone}/modules.tsv")) if not l.startswith("#")]
        check(f"{phone} data: {len(mods)} modules, {len(req)} refs", len(mods) > 500 and len(req) > 30000)
    tps = [l for l in open(os.path.join(ROOT, "ci/checks/common/tracepoints_stock.tsv")) if l.strip()]
    check(f"{len(tps)} tracepoints, none MISSING", len(tps) > 100 and not any("MISSING" in l for l in tps))

    # AnyKernel3 script: every device name of both phones, and the guards present.
    ak = open(os.path.join(ROOT, "ci/anykernel/anykernel.sh")).read()
    for p in pins["phones"].values():
        for d in p["device_names"]:
            check(f"anykernel.sh lists {d}", f"={d}\n" in ak)
    for needle in ("do.devicecheck=1", "IS_SLOT_DEVICE=1", "PATCH_VBMETA_FLAG=0", "split_boot;", "flash_boot;",
                   "android14-11", "02214c18", "HEADER_VER", "lz4_legacy"):
        check(f"anykernel.sh has {needle}", needle in ak)
    check("anykernel.sh never writes vbmeta/inactive slot", "SLOT_SELECT" not in ak and "vbmeta" not in ak.replace("PATCH_VBMETA_FLAG", ""))

    g7_selftest(tmp)
    ksu_selftest(tmp)
    notes_selftest(tmp)

    shutil.rmtree(tmp)
    print(f"{len(FAILS)} failures" if FAILS else "ALL SELF-TESTS PASSED")
    sys.exit(1 if FAILS else 0)


def ksu_selftest(tmp):
    """G12 on a fake Image: passes with our cert and versions, fails on the default manager list."""
    k = gates.PINS["kernelsu_next"]
    dist = os.path.join(tmp, "ksu")
    os.makedirs(dist, exist_ok=True)
    ours = f"{k['manager_cert_size']}:{k['manager_cert_sha256']}".encode()
    os.environ.update(KSU_TAG="v3.4.2", SUSFS_VERSION="v2.4.0")
    for name, body, want in (
        ("our cert only", b"x" + ours + b"\0v3.4.2\0v2.4.0\0", True),
        ("default list (official + pershoot)", b"0x3e6:79e590113c4c4c0c222978e413a5faa801666957b1212a328e46c00c69821bf7,"
         b"0x338:f26471a28031130362bce7eebffb9a0b8afc3095f163ce0c75a309f03b644a1f\0v3.4.2\0v2.4.0\0", False),
        ("ours plus official", ours + b",0x3e6:79e590113c4c4c0c222978e413a5faa801666957b1212a328e46c00c69821bf7\0v3.4.2\0v2.4.0\0", False),
        ("no SUSFS", ours + b"\0v3.4.2\0", False),
        ("ours plus an unknown third cert", ours + b",0x2a1:" + b"e" * 64 + b"\0v3.4.2\0v2.4.0\0", False),
        ("tag only as a suffix (v13.4.2)", ours + b"\0v13.4.2\0v2.4.0\0", False),
    ):
        open(os.path.join(dist, "Image"), "wb").write(body)
        gates.g_ksu(dist)
        check(f"G11 {'passes' if want else 'fails'}: {name}", last() == want)


def notes_selftest(tmp):
    """notes.py: escaping, order, update.json schema, with a hostile commit subject."""
    import hashlib
    import json
    import notes
    rel = os.path.join(tmp, "rel")
    os.makedirs(rel, exist_ok=True)
    zipname = "MT6878-GKI-6.1.196-AnyKernel3-Note50s-Note50x.zip"
    open(os.path.join(rel, zipname), "wb").write(b"zip")
    open(os.path.join(rel, "KernelSU-Next-Manager-v3.4.2-33766.apk"), "wb").write(b"apk")
    open(os.path.join(rel, "KernelSU-Next-Manager-v3.4.2-33766-spoofed.apk"), "wb").write(b"apk")
    open(os.path.join(rel, "build-info.txt"), "w").write(
        "release_tag=v6.1.196\nlinux=6.1.196\nkernel=6.1.196-android14-11-g0123456789ab\nupstream_tag=android14-6.1.196_r00\n"
        "ksu_tag=v3.4.2\nksu_version=33766\nksu_sha=" + "a" * 40 + "\nksu_url=https://github.com/pershoot/KernelSU-Next\n"
        "susfs_version=v2.4.0\nlto=thin\nsusfs_sha=" + "b" * 40 + "\nsusfs_url=https://gitlab.com/pershoot/susfs4ksu\nzip=" + zipname + "\n")
    evil = "ANDROID: <b>x</b> & \"y\" [z](javascript:alert(1))"
    notes.android_changes = lambda tag, n=10: [("c" * 40, evil)] + [(f"{i:040x}", f"ANDROID: change {i}") for i in range(9)]
    sys.argv = ["notes.py", "--rel", rel, "--repo", "sohamxda7/kernel_infinix_mt6878"]
    notes.main()
    tg = open(os.path.join(rel, "telegram.html")).read()
    md = open(os.path.join(rel, "NOTES.md")).read()
    txt = open(os.path.join(rel, "CHANGELOG.txt")).read()
    upd = json.load(open(os.path.join(rel, "update.json")))
    check("telegram escapes commit subjects", "<b>x</b>" not in tg and "&lt;b&gt;x&lt;/b&gt; &amp;" in tg)
    check("spoofed manager in all three", all("spoofed" in t and "33766-spoofed.apk" in t for t in (md, txt)) and "spoofed" in tg)
    check("ThinLTO named in all three", "ThinLTO" in tg and "ThinLTO" in md and "ThinLTO" in txt)
    check("markdown neutralises links in subjects", "](javascript:" not in md)
    order = [txt.index(x) for x in ("Linux: 6.1.196", "KernelSU-Next: v3.4.2", "SUSFS: v2.4.0", "Build: Clang ThinLTO", "Android changes", "More:", "Update link", "AnyKernel3 zip")]
    check("changelog order: versions, changes, more, update link, zip", order == sorted(order))
    k = upd["kernel"]
    check("update.json schema", set(k) == {"name", "version", "link", "changelog_url", "date", "sha1"} and k["version"] == "6.1.196"
          and k["link"].endswith("/v6.1.196/" + zipname) and k["sha1"] == hashlib.sha1(b"zip").hexdigest()
          and re.fullmatch(r"\d{4}-\d{2}-\d{2}", k["date"]) is not None)


if __name__ == "__main__":
    main()
