#!/usr/bin/env python3
"""Offline self-tests of the release tooling (no kernel build needed).

Every gate is run on good input and must PASS, then on deliberately broken input and
must FAIL. A gate that cannot fail is useless. Needs git, patch and openssl.
"""
import contextlib
import gzip
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import accept  # noqa: E402
import btf  # noqa: E402
import gates  # noqa: E402
import notes  # noqa: E402
import package  # noqa: E402
import update  # noqa: E402
import watch  # noqa: E402

FAILS = []
CHECKED = {}  # gate id -> [seen passing, seen failing]


def check(name, cond):
    print(("ok   " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


def gate(gid, want, name, *args):
    """Run one gate and require the given verdict."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        got = gates.GATES[gid](*args)
    CHECKED.setdefault(gid, [False, False])[0 if got else 1] |= got == want
    check(f"{gid} {'passes' if want else 'fails'}: {name}", got == want)
    if got != want:
        print("     " + out.getvalue().strip())


@contextlib.contextmanager
def swapped(**values):
    """Temporarily replace module globals of gates."""
    saved = {k: getattr(gates, k) for k in values}
    for k, v in values.items():
        setattr(gates, k, v)
    try:
        yield
    finally:
        for k, v in saved.items():
            setattr(gates, k, v)


def quiet(fn, *args):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*args)


def put(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data.encode() if isinstance(data, str) else data)


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@localhost",
                           "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
                          capture_output=True, text=True, check=True).stdout


def commit(repo, message="x"):
    git(repo, "add", "-A", "-f")
    git(repo, "commit", "-qm", message, "--allow-empty")
    return git(repo, "rev-parse", "HEAD").strip()


def cfg_text(cfg):
    return "".join(f"# {k} is not set\n" if v == "n" else f"{k}={v}\n" for k, v in cfg.items())


# --- G1 to G3 ---------------------------------------------------------------

def t_source(tmp):
    src = os.path.join(tmp, "g1")
    common = os.path.join(src, "common")
    put(os.path.join(common, "Makefile"), "VERSION = 6\nPATCHLEVEL = 1\nSUBLEVEL = 196\n")
    put(os.path.join(common, "build.config.common"), "KMI_GENERATION=11\n")
    put(os.path.join(common, "build.config.constants"), "BRANCH=android14-6.1\nCLANG_VERSION=r487747c\n")
    git(common, "init", "-q")
    base = commit(common, "upstream")
    put(os.path.join(common, "x"), "ours\n")
    ours = commit(common, "ours")
    pins = dict(gates.PINS, base=dict(gates.PINS["base"], sha=base, sublevel=196), source=dict(sha=ours))
    with swapped(PINS=dict(pins, source=dict(sha=base))):
        gate("G1", False, "HEAD is not the pinned commit", src)
    with swapped(PINS=pins):
        gate("G1", True, "linear commits on the pinned base", src)
        put(os.path.join(common, "x"), "dirty\n")
        gate("G1", False, "uncommitted change", src)
        git(common, "checkout", "-q", "--", "x")
        git(common, "checkout", "-q", "-b", "side", base)
        put(os.path.join(common, "y"), "side\n")
        commit(common, "side")
        git(common, "checkout", "-q", "-")
        git(common, "merge", "-q", "--no-ff", "-m", "merge", "side")
        with swapped(PINS=dict(pins, source=dict(sha=git(common, "rev-parse", "HEAD").strip()))):
            gate("G1", False, "a merge on top of the base", src)
        git(common, "reset", "-q", "--hard", "HEAD~1")
    with swapped(PINS=dict(pins, base=dict(pins["base"], sha="0" * 40))):
        gate("G1", False, "base is not in the history", src)
    with swapped(PINS=dict(pins, base=dict(pins["base"], sublevel=197))):
        gate("G1", False, "another sublevel", src)
    put(os.path.join(common, "build.config.common"), "KMI_GENERATION=12\n")
    with swapped(PINS=dict(pins, source=dict(sha=commit(common, "another KMI")))):
        gate("G1", False, "another KMI generation", src)
    git(common, "reset", "-q", "--hard", ours)

    gate("G2", True, "pinned clang", src)
    put(os.path.join(common, "build.config.constants"), "BRANCH=android14-6.1\nCLANG_VERSION=r999\n")
    gate("G2", False, "another clang", src)
    git(common, "checkout", "-q", "--", "build.config.constants")

    head = git(common, "rev-parse", "HEAD").strip()[:12]
    release = f"6.1.196-Predator-g{head}"
    banner = (f"Linux version {release} (build-user@build-host) (Android (10087095, +pgo, based on r487747c) "
              "clang version 17.0.2, LLD 17.0.2) #1 SMP PREEMPT Wed Dec 23 00:00:00 UTC 2026")
    dist = os.path.join(tmp, "g3dist")
    magic = f"{release} SMP preempt mod_unload modversions aarch64"
    level = gates.PINS["base"]["sublevel"]
    banner, magic = banner.replace("6.1.196", f"6.1.{level}"), magic.replace("6.1.196", f"6.1.{level}")
    release = release.replace("6.1.196", f"6.1.{level}")
    for text, vm, want, name in (
            (banner, magic, True, "real release of the built commit"),
            (banner.replace(release, release + "-dirty"), magic, False, "dirty tree"),
            (banner.replace(head, "0" * 12), magic, False, "built from another commit"),
            (banner.replace("-Predator", "-android14-11"), magic.replace("-Predator", "-android14-11"), False, "the kernel has no name"),
            (banner.replace(f"6.1.{level}", "6.1.157"), magic, False, "a version that is not the real one"),
            (banner.replace("build-user@build-host", "someone@machine"), magic, False, "build user and host shown"),
            (banner, magic.replace("preempt ", ""), False, "module vermagic differs")):
        put(os.path.join(dist, "Image"), b"\0" + text.encode() + b"\n\0")
        put(os.path.join(dist, "a.ko"), b"\x7fELF\0vermagic=" + vm.encode() + b"\0")
        gate("G3", want, name, src, dist)
    put(os.path.join(dist, "Image"), b"\0" + banner.encode() + b"\n\0")
    os.remove(os.path.join(dist, "a.ko"))
    gate("G3", False, "no module was built", src, dist)


# --- G4 to G6 ---------------------------------------------------------------

def t_modules(tmp):
    dist = os.path.join(tmp, "g4")
    stock = os.path.join(ROOT, "ci/checks/common/stock_vmlinux.symvers")
    path = os.path.join(dist, "vmlinux.symvers")
    lines = open(stock).read().splitlines()

    def variant(field, value):
        out = []
        for line in lines:
            f = line.split("\t")
            if f[1] == "kmalloc_caches":
                f[field] = value(f[field])
            out.append("\t".join(f))
        put(path, "\n".join(out) + "\n")

    put(path, "\n".join(lines) + "\n")
    gate("G4", True, "the stock exports", dist)
    variant(0, lambda v: "0x%08x" % (int(v, 16) ^ 1))
    gate("G4", False, "one flipped CRC", dist)
    variant(3, lambda v: "EXPORT_SYMBOL_GPL" if v == "EXPORT_SYMBOL" else "EXPORT_SYMBOL")
    gate("G4", False, "export type changed", dist)
    put(path, "\n".join(l for l in lines if "\tkmalloc_caches\t" not in l) + "\n")
    gate("G4", False, "one export removed", dist)


def t_references(tmp):
    """G4 on what the stock modules need, not on what the kernel exports."""
    dist, checks = os.path.join(tmp, "g4b"), os.path.join(tmp, "g4bchecks")
    exports = "0x00000001\tkfree\tvmlinux\tEXPORT_SYMBOL\t\n"
    stock = os.path.join(checks, "common/stock_vmlinux.symvers")
    put(os.path.join(dist, "vmlinux.symvers"), exports)
    put(stock, exports)
    with swapped(CHECKS=checks):
        for requires, want, name in ((["a.ko", "kfree", "0x1"], True, "a module that resolves"),
                                     (["a.ko", "kfree", "0x2"], False, "a module that wants another CRC"),
                                     (["a.ko", "nowhere", "0x1"], False, "a module symbol nobody provides")):
            fake_checks(checks, [], [requires], [["x", "a.ko", "h", "0", "f", "GPL"]])
            gate("G4", want, name, dist)
        fake_checks(checks, [], [], [])
        put(stock, "")
        gate("G4", False, "empty stock reference", dist)


def fake_checks(root, provides, requires, modules):
    for phone in gates.PINS["phones"]:
        for name, rows in (("provides", provides), ("requires", requires), ("modules", modules)):
            put(os.path.join(root, phone, name + ".tsv"), "#h\n" + "".join("\t".join(r) + "\n" for r in rows))


def t_protected(tmp):
    src, dist, checks = (os.path.join(tmp, "g5", n) for n in ("src", "dist", "checks"))
    put(os.path.join(src, "common/android/abi_gki_protected_exports_aarch64"), "secret_sym\n")
    put(os.path.join(dist, "abi_symbollist"), "[abi]\n  listed\n")
    put(os.path.join(dist, "vmlinux.symvers"), "0x1\tkfree\tvmlinux\tEXPORT_SYMBOL\t\n")
    modules = [["vendor_dlkm", "v.ko", "h", "0", "f", "GPL"]]
    signed = [["system_dlkm/s.ko", "helper", "0x1", "1"]]
    for provides, requires, want, name in (
            (signed, [["vendor_dlkm/v.ko", "kfree", "0x1"]], True, "no protected symbol involved"),
            ([["vendor_dlkm/v.ko", "secret_sym", "0x1", "0"]], [], False, "unsigned module exports a protected symbol"),
            (signed, [["vendor_dlkm/v.ko", "helper", "0x1"]], False, "unsigned module uses an unlisted signed export")):
        fake_checks(checks, provides, requires, modules)
        with swapped(CHECKS=checks):
            gate("G5", want, name, src, dist)
    fake_checks(checks, signed, [], modules)
    for path in (os.path.join(src, "common/android/abi_gki_protected_exports_aarch64"), os.path.join(dist, "abi_symbollist")):
        text = open(path).read()
        put(path, "")
        with swapped(CHECKS=checks):
            gate("G5", False, f"{os.path.basename(path)} is empty", src, dist)
        put(path, text)


def t_hooks(tmp):
    src, checks = os.path.join(tmp, "g6src"), os.path.join(tmp, "g6checks")
    put(os.path.join(checks, "common/tracepoints_stock.tsv"), "".join(f"t{i}\ttp\tint a\n" for i in range(101)))
    header = os.path.join(src, "common/include/trace/h.h")
    good = "".join(f"DECLARE_TRACE(t{i}, TP_PROTO(int a), TP_ARGS(a));\n" for i in range(101))
    with swapped(CHECKS=checks):
        put(header, good)
        gate("G6", True, "same prototypes", src)
        put(header, good.replace("t7, TP_PROTO(int a)", "t7, TP_PROTO(long a)"))
        gate("G6", False, "one prototype changed", src)
        put(header, good.replace("t9,", "other,"))
        gate("G6", False, "one hook gone", src)
        put(header, good)
        put(os.path.join(checks, "common/tracepoints_stock.tsv"), "t1\ttp\tint a\n")
        gate("G6", False, "a reference list that is too short", src)


# --- G7 and N3 --------------------------------------------------------------

def fake_image(build_len, cert):
    """Image with system_certificates.S layout: build cert, .balign 8, stock cert, size."""
    img = bytearray(b"\x11" * 4096)
    start = len(img)
    img += b"\x30\x82" + (build_len - 4).to_bytes(2, "big") + b"\x5a" * (build_len - 4)
    img += b"\0" * (-len(img) % 8)
    img += cert
    end = len(img)
    img += b"\0" * (-len(img) % 8)
    img += (end - start).to_bytes(8, "little")
    return bytes(img + b"\x11" * 64)


def fake_loader(src, patched):
    put(os.path.join(src, "common/crypto/asymmetric_keys/x509_loader.c"),
        "while (p < end) {\n" + ("\t\tif (*p == 0) {\n" if patched else "") + "}\n")


def t_cert(tmp):
    src, dist = os.path.join(tmp, "g7src"), os.path.join(tmp, "g7dist")
    os.makedirs(dist)
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=stock",
                    "-keyout", os.devnull, "-outform", "DER", "-out", os.path.join(dist, "stock.der")],
                   check=True, capture_output=True)
    stock = open(os.path.join(dist, "stock.der"), "rb").read()
    pins = dict(gates.PINS, stock_cert_der_sha256=gates.sha256(stock))
    good_cfg = {"CONFIG_MODULE_SIG": "y", "CONFIG_MODULE_SIG_PROTECT": "y", "CONFIG_SYSTEM_TRUSTED_KEYS": '"x.pem"'}
    put(os.path.join(dist, "kernel.config"), cfg_text(good_cfg))
    for build_len, patched, want, name in (
            (1357, False, False, "build cert padded, loader unpatched"),
            (1357, True, True, "build cert padded, loader skips padding"),
            (1360, False, True, "no padding, loader unpatched")):
        put(os.path.join(dist, "Image"), fake_image(build_len, stock))
        fake_loader(src, patched)
        with swapped(PINS=pins):
            gate("G7", want, name, src, dist)
    fake_loader(src, True)
    put(os.path.join(dist, "Image"), fake_image(1357, b"\x30\x82\x00\x10" + b"\0" * 16))
    with swapped(PINS=pins):
        gate("G7", False, "stock cert absent", src, dist)
    put(os.path.join(dist, "Image"), fake_image(1357, stock))
    for key, value in (("CONFIG_MODULE_SIG_PROTECT", "n"), ("CONFIG_MODULE_SIG", "n"), ("CONFIG_SYSTEM_TRUSTED_KEYS", '""')):
        put(os.path.join(dist, "kernel.config"), cfg_text(dict(good_cfg, **{key: value})))
        with swapped(PINS=pins):
            gate("G7", False, f"{key} is {value}", src, dist)


def t_signatures(tmp):
    d = os.path.join(tmp, "n3")
    src, dist, mods, checks = (os.path.join(d, n) for n in ("src", "dist", "mods", "checks"))
    os.makedirs(d)

    def ssl(*args):
        subprocess.run(["openssl", *args], cwd=d, check=True, capture_output=True)

    for name in ("good", "other"):
        ssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", f"/CN={name}",
            "-keyout", name + ".key", "-out", name + ".pem")
    ssl("x509", "-in", "good.pem", "-outform", "DER", "-out", "good.der")
    cert = open(os.path.join(d, "good.der"), "rb").read()

    def signed(content, key):
        put(os.path.join(d, "content"), content)
        ssl("cms", "-sign", "-binary", "-noattr", "-nocerts", "-md", "sha256", "-signer", key + ".pem",
            "-inkey", key + ".key", "-in", "content", "-outform", "DER", "-out", "sig")
        sig = open(os.path.join(d, "sig"), "rb").read()
        info = struct.pack(">BBBBB3xI", 0, 0, 2, 0, 0, len(sig))
        return content + sig + info + b"~Module signature appended~\n"

    put(os.path.join(dist, "Image"), fake_image(1360, cert))
    fake_loader(src, True)
    good = signed(b"module", "good")
    pins = dict(gates.PINS, stock_cert_der_sha256=gates.sha256(cert))
    for data, want, name in (
            (good, True, "signed by a cert in the Image"),
            (signed(b"module", "other"), False, "signed by another key"),
            (good.replace(b"module", b"modulE", 1), False, "module altered after signing"),
            (None, False, "module file not found")):
        shutil.rmtree(mods, ignore_errors=True)
        os.makedirs(mods)
        row = ["system_dlkm", "a.ko", gates.sha256(data or good), "1", "f", "GPL"]
        fake_checks(checks, [], [], [row])
        if data:
            put(os.path.join(mods, "a.ko"), data)
        with swapped(PINS=pins, CHECKS=checks):
            gate("N3", want, name, src, dist, [mods])
    gate("N3", False, "no module directory given", src, dist, [])


# --- G8, G9, G11 ------------------------------------------------------------

def t_config(tmp):
    dist, up = os.path.join(tmp, "g8"), os.path.join(tmp, "g8up")
    delta, required = gates.PINS["config_delta"], gates.PINS["config_required"]
    upstream = {f"CONFIG_FILLER_{i}": "y" for i in range(1000)}
    upstream.update({k: v for k, v in required.items() if k not in delta})
    # an option we turn off is on upstream, and the other way round
    upstream.update({k: "y" for k, v in delta.items() if v == "n"}, CONFIG_DEFAULT_TCP_CONG='"cubic"')
    put(os.path.join(up, "kernel.config"), cfg_text(upstream))
    built = dict(upstream, **delta)
    built.update(required)

    def run(changes, want, name):
        put(os.path.join(dist, "kernel.config"), cfg_text(dict(built, **changes)))
        gate("G8", want, name, dist, up)

    run({}, True, "upstream plus the approved lines")
    run({"CONFIG_NOT_APPROVED": "y"}, False, "an unapproved option")
    run({"CONFIG_TMPFS_XATTR": "n"}, False, "an approved line missing")
    run({"CONFIG_DEFAULT_TCP_CONG": '"cubic"'}, False, "cubic is the default")
    run({"CONFIG_LTO_CLANG_THIN": "n", "CONFIG_LTO_CLANG_FULL": "y"}, False, "full LTO")
    run({"CONFIG_CFI_CLANG": "n"}, False, "CFI off")
    run({"CONFIG_TCP_CONG_BIC": "y"}, False, "BIC built in")
    run({"CONFIG_MODVERSIONS": "n"}, False, "a module-critical key differs from stock")
    put(os.path.join(up, "kernel.config"), cfg_text(dict(upstream, CONFIG_KSU="y")))
    run({}, False, "the upstream config is not clean")
    gate("G8", False, "no upstream config", dist, tmp)
    put(os.path.join(up, "kernel.config"), cfg_text({k: v for k, v in upstream.items() if "FILLER" not in k}))
    put(os.path.join(dist, "kernel.config"), cfg_text({k: v for k, v in built.items() if "FILLER" not in k}))
    gate("G8", False, "an upstream config that is cut short", dist, up)
    put(os.path.join(up, "kernel.config"), cfg_text(dict(upstream, CONFIG_MODVERSIONS="n")))
    run({"CONFIG_MODVERSIONS": "n"}, False, "a module-critical key is wrong upstream too")

    ik = os.path.join(tmp, "g11")
    for embedded, want, name in ((cfg_text(built), True, "embedded config is the built one"),
                                 (cfg_text(upstream), False, "another config embedded")):
        put(os.path.join(ik, "Image"), b"xIKCFG_ST" + gzip.compress(embedded.encode()) + b"IKCFG_ED")
        put(os.path.join(ik, "kernel.config"), cfg_text(built))
        gate("G11", want, name, ik)
    put(os.path.join(ik, "Image"), b"xIKCFG_ST" + gzip.compress(b"") + b"IKCFG_ED")
    put(os.path.join(ik, "kernel.config"), "")
    gate("G11", False, "both configs empty", ik)


def t_lz4(tmp):
    d = os.path.join(tmp, "g9")
    tool = os.path.join(d, "lz4")
    put(tool, '#!/bin/sh\nexec tail -c +5 "$2"\n')  # "decompress": drop the magic
    os.chmod(tool, 0o755)
    put(os.path.join(d, "Image"), b"kernel")
    for data, want, name in ((gates.LZ4_LEGACY_MAGIC + b"kernel", True, "same kernel"),
                             (gates.LZ4_LEGACY_MAGIC + b"other", False, "another kernel"),
                             (b"\x04\x22\x4d\x18kernel", False, "not the legacy format")):
        put(os.path.join(d, "Image.lz4"), data)
        gate("G9", want, name, None, d, tool)
    put(os.path.join(d, "Image.lz4"), gates.LZ4_LEGACY_MAGIC + b"kernel")
    with swapped(BOOT_KERNEL_MAX=9):
        gate("G9", False, "one byte too large for the boot partition", None, d, tool)
    with contextlib.suppress(ValueError):
        found = gates.find_lz4(os.path.join(tmp, "nosrc"))
        check("lz4 is taken from PATH when SRC has none", found == shutil.which("lz4"))
    prebuilt = os.path.join(d, "src/prebuilts/kernel-build-tools/linux-x86/bin/lz4")
    put(prebuilt, "#!/bin/sh\n")
    os.chmod(prebuilt, 0o755)
    path, os.environ["PATH"] = os.environ["PATH"], d + "/empty"
    try:
        check("lz4 is found in SRC/prebuilts", gates.find_lz4(os.path.join(d, "src")) == prebuilt)
        try:
            gates.find_lz4(None)
            check("a missing lz4 is an error", False)
        except ValueError:
            check("a missing lz4 is an error", True)
    finally:
        os.environ["PATH"] = path


# --- G10, G12, notes --------------------------------------------------------

def t_package(tmp):
    dist, ak3, pkg = (os.path.join(tmp, "g10", n) for n in ("dist", "ak3", "pkg"))
    put(os.path.join(dist, "Image.lz4"), b"kernel")
    put(os.path.join(dist, "Image"), b"kernel")
    for f in ("META-INF/com/google/android/update-binary", "META-INF/com/google/android/updater-script",
              "tools/ak3-core.sh", "tools/magiskboot", "tools/busybox", "LICENSE"):
        put(os.path.join(ak3, f), f)
    os.chmod(os.path.join(ak3, "tools/busybox"), 0o755)
    for f in ("README.md", ".gitattributes", "ramdisk/x", "modules/x"):
        put(os.path.join(ak3, f), f)
    tag = f"6.1.{gates.PINS['base']['sublevel']}-20261223"
    quiet(package.package, dist, ak3, pkg, tag)
    zpath = os.path.join(pkg, "release", package.zip_name(tag))
    gate("G10", True, "the packaged zip", dist, pkg, ak3)
    original = open(zpath, "rb").read()
    with zipfile.ZipFile(zpath) as z:
        mode = {i.filename: i.external_attr >> 16 & 0o777 for i in z.infolist()}
    check("AnyKernel3's own files that are not needed stay out of the zip",
          not [n for n in mode if n.startswith(("README", ".git", "ramdisk", "modules"))])
    check("programs in the zip can run, data cannot",
          (mode["anykernel.sh"], mode["tools/busybox"], mode["LICENSE"]) == (0o755, 0o755, 0o644))
    with swapped(ZIP_MAX=len(original)):
        gate("G10", False, "a zip that is too large", dist, pkg, ak3)
    with swapped(BOOT_KERNEL_MAX=5):
        gate("G10", False, "a kernel too large for the boot partition", dist, pkg, ak3)
    phones = json.loads(json.dumps(gates.PINS["phones"]))
    next(iter(phones.values()))["device_names"].append("another_name")
    with swapped(PINS=dict(gates.PINS, phones=phones)):
        gate("G10", False, "a device name the script does not check", dist, pkg, ak3)
    for bad_tag in ("6.1.196", "6.1.196-20261223; id", "v1"):
        try:
            quiet(package.package, dist, ak3, pkg, bad_tag)
            check(f"package.py refuses the tag {bad_tag}", False)
        except SystemExit:
            check(f"package.py refuses the tag {bad_tag}", True)
    real_pins = package.PINS
    for name, bad_fw in (("a firmware name with a quote", dict(name='1"; id', vendor_dlkm_incremental=["1"])),
                         ("no firmware", dict(name="1", vendor_dlkm_incremental=[])),
                         ("a firmware number that is none", dict(name="1", vendor_dlkm_incremental=["1 *"]))):
        package.PINS = dict(real_pins, stock_firmware=bad_fw)
        try:
            package.render_script(tag)
            check(f"package.py refuses {name}", False)
        except SystemExit:
            check(f"package.py refuses {name}", True)
        finally:
            package.PINS = real_pins

    def tampered(member, data):
        put(zpath, original)
        with zipfile.ZipFile(zpath) as z:
            items = {n: z.read(n) for n in z.namelist()}
        items[member] = data
        if data is None:
            del items[member]
        with zipfile.ZipFile(zpath, "w") as z:
            for n, d in items.items():
                z.writestr(n, d)

    for member, data, name in (("extra.ko", b"x", "an extra file"), ("Image.lz4", b"other", "another kernel"),
                               ("tools/busybox", b"other", "another busybox"), ("tools/magiskboot", None, "a missing tool"),
                               ("anykernel.sh", b"@FIRMWARE@", "an unsubstituted script")):
        tampered(member, data)
        gate("G10", False, name, dist, pkg, ak3)
    script = package.render_script(tag)
    check("anykernel.sh of a release has no script problem", gates.script_problems(script) == [])
    tampered("anykernel.sh", script.encode() + b"ui_print hello;\n")
    gate("G10", False, "a script that is not the template, with nothing suspicious in it", dist, pkg, ak3)
    for old, new, name in (
            ("do.devicecheck=1", "do.devicecheck=0", "device check off"),
            ("BLOCK=boot;", "BLOCK=init_boot;", "another partition"),
            ("SLOT_SELECT=active;\n", "", "slot left to AnyKernel3"),
            ("PATCH_VBMETA_FLAG=0;", "PATCH_VBMETA_FLAG=1;", "vbmeta patched"),
            ('  *) abort "This kernel is checked', '  *) ui_print "This kernel is checked', "firmware abort removed"),
            ("(flash_boot) ||", "(flash_boot); flash_generic vendor_boot ||", "a second write"),
            ("(flash_boot) ||", "(flash_boot); cat x > /dev/block/by-name/x ||", "a raw block write"),
            ("(flash_boot) ||", "(flash_boot); cat x > $BLOCK ||", "another write to boot"),
            ('cat "$BOOTIMG" > "$BLOCK"', 'cat "$AKHOME/boot-new.img" > "$BLOCK"', "the wrong image going back"),
            ('"$backup"; abort "Your', '"$backup"; ui_print "Your', "a flash without a saved boot image"),
            ('if ! written "$AKHOME/boot-new.img" 0 ||', "if false ||", "no read back"),
            (' || ! written "$AKHOME/Image.lz4" 4096', "", "the kernel itself is not compared")):
        check(f"script check finds: {name}", old in script and gates.script_problems(script.replace(old, new, 1)) != [])
        tampered("anykernel.sh", script.replace(old, new, 1).encode())
        gate("G10", False, name, dist, pkg, ak3)
    put(zpath, original)

    # edits of the template itself: the zip still equals the template, so only the pin catches them
    template = open(os.path.join(ROOT, "ci/anykernel/anykernel.sh")).read()
    fake_root = os.path.join(tmp, "g10root")

    def without(start):
        line = next(l for l in template.splitlines(True) if l.startswith(start))
        return template.replace(line, "", 1)

    real_root = package.ROOT
    try:
        package.ROOT = fake_root
        for edited, name in (
                (without('  *) abort "Running kernel'), "running kernel abort removed"),
                (without('[ "$hdr" = "4" ]'), "header version abort removed"),
                (without('[ -s "$SPLITIMG/ramdisk.cpio" ]'), "ramdisk abort removed"),
                (template.replace("supported.versions=", "device.name7=other\nsupported.versions="), "another device"),
                (template.replace("(flash_boot) ||", "cp x $BLOCK; (flash_boot) ||"), "cp onto the block"),
                (template.replace("sync;", "sync; exit 0;", 1), "ends before the flash"),
                (template.replace('checked="@FIRMWARE@";', 'fw=301600037; checked="@FIRMWARE@";'), "fw overwritten")):
            put(os.path.join(fake_root, "ci/anykernel/anykernel.sh"), edited)
            shutil.rmtree(pkg)
            quiet(package.package, dist, ak3, pkg, tag)
            gate("G10", False, f"template edited: {name}", dist, pkg, ak3)
    finally:
        package.ROOT = real_root

    shutil.rmtree(pkg)
    quiet(package.package, dist, ak3, pkg, tag)
    check("anykernel.sh lists every device name",
          all(f"={d}\n" in script for p in gates.PINS["phones"].values() for d in p["device_names"]))
    root, package.ROOT = package.ROOT, os.path.join(tmp, "notes")
    try:
        put(os.path.join(package.ROOT, "CHANGELOG.md"), f"# C\n\n## {tag}\n\n- newest thing\n\n## 6.1.1-20200101\n\n- old thing\n")
        notes.write(pkg, tag, "https://example.invalid/r")
        md = open(os.path.join(pkg, "NOTES.md"), encoding="utf-8").read()
        check("notes hold this release's changelog entry only", "- newest thing" in md and "old thing" not in md)
        title = open(os.path.join(pkg, "TITLE"), encoding="utf-8").read()
        check("releases have a name and a number", title.startswith("Predator Kernel · Release 2 · Linux 6.1."))
        check("notes make no claim we cannot prove",
              not re.search(r"undetect|debloat|smoother|better battery|full LTO|fastest|like Pixel|tested on (a|both|the) phone", md, re.I))
        digest = gates.sha256(open(os.path.join(pkg, "release", package.zip_name(tag)), "rb").read())
        check("notes show the sha256 of the zip", digest in md)
        check("notes link the exact source commit", f"https://example.invalid/r/tree/{gates.PINS['source']['sha']}" in md)
        short = tag[:-2]
        for text, use, name in (("# C\n", tag, "without a changelog entry"),
                                (f"# C\n\n## {tag}\n\n## old\n\n- x\n", tag, "for an empty entry"),
                                ("# C\n\n## 6.1.1-20200101\n\n- x\n", "6.1.1-20200101", "for another Linux version"),
                                (f"# C\n\n## {short}\n\n- x\n", short, "for a malformed tag")):
            put(os.path.join(package.ROOT, "CHANGELOG.md"), text)
            put(os.path.join(pkg, "release", package.zip_name(use)), open(zpath, "rb").read())
            try:
                notes.write(pkg, use, "https://example.invalid/r")
                check(f"no notes {name}", False)
            except SystemExit:
                check(f"no notes {name}", True)
            if use != tag:
                os.remove(os.path.join(pkg, "release", package.zip_name(use)))
    finally:
        package.ROOT = root
    gate("G12", True, "clean release text and Image", pkg, dist)
    bad = os.path.join(tmp, "g12")
    home = "/" + "home/someone/x"
    for path, text, name in (("release/build-info.txt", home, "home path in build-info"),
                             ("release/kernel.config", f'CONFIG_X="{home}"\n', "home path in kernel.config"),
                             ("release/manifest.xml", home, "home path in .xml"),
                             ("NOTES.md", "someone@example.com", "address in the notes"),
                             ("NOTES.md", "imei 123456789012345", "a 15-digit number"),
                             ("release/build-info.txt", "root=PARTUUID=0a1b", "a partition id"),
                             ("release/build-info.txt", "/" + "Users/someone", "home path of a Mac")):
        shutil.rmtree(bad, ignore_errors=True)
        put(os.path.join(bad, path), text)
        gate("G12", False, name, bad)
    for name in ("a zip member", "a .gz file"):
        shutil.rmtree(bad, ignore_errors=True)
        os.makedirs(os.path.join(bad, "release"))
        if name == "a zip member":
            with zipfile.ZipFile(os.path.join(bad, "release", "a.zip"), "w") as z:
                z.writestr("version", home)
        else:
            put(os.path.join(bad, "release", "System.map.gz"), gzip.compress(home.encode()))
        gate("G12", False, f"home path in {name}", bad)
    shutil.rmtree(bad)
    gate("G12", False, "no release text at all", bad)
    put(os.path.join(dist, "Image"), b"x" + home.encode())
    gate("G12", False, "home path inside the Image", pkg, dist)
    real_host = gates.socket.gethostname
    gates.socket.gethostname = lambda: "buildbox7"
    try:
        put(os.path.join(dist, "Image"), b"x\0buildbox7\0")
        gate("G12", False, "build host name inside the Image", pkg, dist)
    finally:
        gates.socket.gethostname = real_host


def t_manifest(_tmp):
    text = open(os.path.join(ROOT, "ci/manifest.xml")).read()
    projects = re.findall(r"<project [^>]*>", text)
    check("every project in ci/manifest.xml is pinned to a commit",
          len(projects) > 10 and all(re.search(r' revision="[0-9a-f]{40}"', p) for p in projects))
    check("ci/manifest.xml holds common at the pinned base",
          any('path="common"' in p and f'revision="{gates.PINS["base"]["sha"]}"' in p for p in projects))


# --- G13 and the updater ----------------------------------------------------

KBUILD = """KSU_SRC := x

LOCAL_GIT_EXISTS := $(shell test -e $(KSU_SRC)/../.git && echo 1 || echo 0)

$(shell cd $(KSU_SRC); [ -f ../.git/shallow ] && $(GIT_BIN) fetch --unshallow)
KSU_LOCAL_VERSION := $(shell cd $(KSU_SRC); $(GIT_BIN) rev-list --count HEAD)
KSU_VERSION := $(shell expr 30000 + $(KSU_LOCAL_VERSION) + 700)

KSU_TAG_NAME    := $(shell cd $(KSU_SRC); $(GIT_BIN) describe --abbrev=0 --tags 2>/dev/null || echo "v4.1.0")
KSU_COMMIT_SHA  := $(shell cd $(KSU_SRC); $(GIT_BIN) rev-parse --short=8 HEAD 2>/dev/null || echo "unknown")
ifneq ($(shell cd $(KSU_SRC); $(GIT_BIN) diff-index --quiet HEAD; echo $$?),0)
KSU_COMMIT_SHA  := $(KSU_COMMIT_SHA)-dirty
endif
KSU_BRANCH_NAME := $(shell cd $(KSU_SRC); $(GIT_BIN) branch --show-current 2>/dev/null || echo "unknown")
"""


OWNER = ("-c", "user.name=owner", "-c", "user.email=owner@localhost")


class World:
    """Small copies of every repository the updater and gate G13 work with."""

    def __init__(self, d):
        self.d = d
        self.src = os.path.join(d, "src")
        self.common, self.kernel = os.path.join(self.src, "common"), os.path.join(self.src, "build/kernel")
        self.bakasu, self.susfs, self.mainline = (os.path.join(d, n) for n in ("bakasu", "susfs", "mainline"))
        for repo in (self.common, self.kernel, self.bakasu, self.susfs, self.mainline):
            os.makedirs(repo)
            git(repo, "init", "-q")
            git(repo, "config", "user.name", "upstream")
            git(repo, "config", "user.email", "up@localhost")
            git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")
        self.text = {n: [f"{n} {i}" for i in range(60)] for n in ("a.c", "b.c", "c.c")}
        self.base = self.write(self.common, "Linux 6.1.196", Makefile=self.makefile(196), **self.text)
        self.write(self.bakasu, "one", **{"kernel/core.c": ["core"], "kernel/Kbuild": KBUILD.split("\n"),
                                          "uapi/ksu.h": ["api"], "LICENSE": ["GPL"], "docs/art.svg": ["not ours to share"]})
        self.ksu = commit(self.bakasu, "two")
        self.sus = self.susfs_release("v1.0.0", "hook one")
        self.write(self.mainline, "before", **{"b.c": self.text["b.c"]})
        self.fix = self.author(self.mainline, "mm: fix a thing", **{"b.c": self.edited("b.c", 5, "fixed")})

    @staticmethod
    def makefile(level):
        return ["VERSION = 6", "PATCHLEVEL = 1", f"SUBLEVEL = {level}"]

    def edited(self, name, line, new):
        lines = list(self.text[name])
        lines[line] = new
        return lines

    @staticmethod
    def write(repo, message, **files):
        for path, lines in files.items():
            put(os.path.join(repo, path), "\n".join(lines) + "\n")
        return commit(repo, message)

    @staticmethod
    def author(repo, message, **files):
        for path, lines in files.items():
            put(os.path.join(repo, path), "\n".join(lines) + "\n")
        git(repo, "add", "-A", "-f")
        git(repo, "commit", "-qm", message, "--author", "Real Author <real@localhost>")
        return git(repo, "rev-parse", "HEAD").strip()

    def susfs_release(self, version, hook):
        work = os.path.join(self.d, "patchwork")
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        git(work, "init", "-q")
        self.write(work, "x", **self.text)
        put(os.path.join(work, "a.c"), "\n".join(self.edited("a.c", 30, hook)) + "\n")
        k = "kernel_patches/"
        return self.author(self.susfs, version, **{
            k + "50_add_susfs_in_gki-android14-6.1.patch": git(work, "diff").split("\n")[:-1],
            k + "fs/susfs.c": ["susfs " + version],
            k + "include/linux/susfs.h": [f'#define SUSFS_VERSION "{version}"']})

    def build(self):
        """The source branch, made with the updater's own import steps."""
        c = self.common
        git(c, "config", "user.name", "owner")
        git(c, "config", "user.email", "owner@localhost")
        put(os.path.join(c, "cert.pem"), "cert\n")
        git(c, "add", "cert.pem")
        git(c, *OWNER, "commit", "-qm", "cert: trust it")
        update.import_bakasu(c, self.bakasu, self.ksu, "v1.0.0")
        update.pin_kbuild(c, self.ksu, "v1.0.0", 30702)
        update.import_susfs(c, self.susfs, self.sus, 0)
        self.pick(self.fix, "BACKPORT: mm: fix a thing", "Real Author <real@localhost>")
        return git(c, "rev-parse", "HEAD").strip()

    def pick(self, upstream, subject, author):
        put(os.path.join(self.common, "b.c"), "\n".join(self.edited("b.c", 5, "fixed")) + "\n")
        git(self.common, *OWNER, "commit", "-qam", f"{subject}\n\nWhy.\n\n(cherry picked from commit {upstream})", "--author", author)

    def pins(self, head):
        p = gates.PINS
        return dict(p, base=dict(p["base"], sha=self.base, sublevel=196),
                    source=dict(branch="android14-6.1.196", sha=head, commits=5),
                    bakasu=dict(p["bakasu"], sha=self.ksu, tag="v1.0.0", version_code=30702),
                    susfs=dict(p["susfs"], sha=self.sus, version="v1.0.0", fuzzy_hunks=0),
                    own_commits={"cert: trust it": {"files": ["cert.pem"]},
                                 "KernelSU: Pin the BakaSU version in Kbuild": {"files": ["KernelSU/kernel/Kbuild"]}})


def t_history(tmp):
    w = World(os.path.join(tmp, "g13"))
    c, head = w.common, w.build()
    kleaf = os.path.join(w.d, "kleaf.patch")
    w.write(w.kernel, "kleaf", **{"x.bzl": ["a", "b", "c"]})
    put(os.path.join(w.kernel, "x.bzl"), "a\nours\nc\n")
    put(kleaf, git(w.kernel, "diff"))
    commit(w.kernel, "ours")
    args = (w.src, w.bakasu, w.susfs, w.mainline)
    kbuild = open(os.path.join(c, "KernelSU/kernel/Kbuild")).read()
    check("the pinned Kbuild asks git nothing", "GIT_BIN) " not in kbuild and "KSU_LOCAL_VERSION := 2\n" in kbuild
          and "KSU_TAG_NAME    := v1.0.0\n" in kbuild and "-dirty" not in kbuild)
    check("BakaSU import: kernel, uapi and licence, no artwork",
          git(c, "ls-tree", "-r", "--name-only", "HEAD:KernelSU").split() == ["LICENSE", "kernel/Kbuild", "kernel/core.c", "uapi/ksu.h"]
          and not git(c, "status", "--porcelain").strip())
    with swapped(PINS=w.pins(head), KLEAF_PATCH=kleaf):
        gate("G13", True, "imports as published, a credited cherry-pick, our own commit", *args)
        for path, message, name in (
                ("a.c", "sneaky", "a commit nobody listed"),
                ("other.c", "cert: trust it", "a known subject that touches another file"),
                ("KernelSU/kernel/core.c", "sneaky", "a changed BakaSU file")):
            put(os.path.join(c, path), "changed\n")
            commit(c, message)
            gate("G13", False, name, *args)
            git(c, "reset", "-q", "--hard", head)
        git(c, "reset", "-q", "--hard", "HEAD~1")
        for subject, author, name in (
                ("mm: fix a thing", "owner <owner@localhost>", "someone else's fix under our name"),
                ("mm: my own fix", "Real Author <real@localhost>", "a renamed cherry-pick")):
            w.pick(w.fix, subject, author)
            gate("G13", False, name, *args)
            git(c, "reset", "-q", "--hard", "HEAD~1")
        gate("G13", True, "without the cherry-pick", *args)
        w.pick(w.fix, "BACKPORT: mm: fix a thing", "Real Author <real@localhost>")
        put(os.path.join(c, "c.c"), "something else\n")
        git(c, *OWNER, "commit", "-qa", "--amend", "--no-edit")
        gate("G13", False, "a cherry-pick that changes a file upstream does not", *args)
        with swapped(PINS=dict(w.pins(head), backport_extra_files={"BACKPORT: mm: fix a thing": ["c.c"]})):
            gate("G13", True, "the same with that file reviewed", *args)
        git(c, "reset", "-q", "--hard", "HEAD~1")
        put(os.path.join(c, "a.c"), "\n".join(w.edited("a.c", 30, "tampered hook")) + "\n")
        git(c, *OWNER, "commit", "-qa", "--amend", "--no-edit")
        gate("G13", False, "a SUSFS import that is not the published patch", *args)
        git(c, "reset", "-q", "--hard", head + "~1")
        git(c, *OWNER, "commit", "-q", "--amend", "--no-edit", "--author", "owner <owner@localhost>")
        gate("G13", False, "SUSFS under our name", *args)
        git(c, "reset", "-q", "--hard", head + "~2")
        git(c, *OWNER, "cherry-pick", head)
        gate("G13", False, "no SUSFS import", *args)
        # the BakaSU import again, with one more file in it
        git(c, "reset", "-q", "--hard", head + "~3")
        put(os.path.join(c, "extra.c"), "x\n")
        git(c, "add", "-f", "extra.c")
        git(c, *OWNER, "commit", "-q", "--amend", "--no-edit")
        git(c, *OWNER, "cherry-pick", head + "~2", head + "~1", head)
        gate("G13", False, "a BakaSU import that brings a file outside KernelSU/", *args)
        git(c, "reset", "-q", "--hard", head)
        put(os.path.join(w.kernel, "y.bzl"), "more\n")
        git(w.kernel, "add", "-f", "y.bzl")
        kleaf_head = git(w.kernel, "rev-parse", "HEAD").strip()
        git(w.kernel, "commit", "-q", "--amend", "--no-edit")
        gate("G13", False, "build/kernel holds more than our patch", *args)
        git(w.kernel, "reset", "-q", "--hard", kleaf_head)
        put(os.path.join(c, "a.c"), "local\n")
        gate("G13", False, "uncommitted change", *args)
        git(c, "reset", "-q", "--hard", head)
    with swapped(PINS=dict(w.pins(head), susfs=dict(w.pins(head)["susfs"], fuzzy_hunks=-1)), KLEAF_PATCH=kleaf):
        gate("G13", False, "more fuzzy SUSFS hunks than reviewed", *args)
    own = w.pins(head)["own_commits"]
    put(os.path.join(c, "KernelSU/kernel/core.c"), "changed\n")
    git(c, *OWNER, "commit", "-qam", "KernelSU: Change the driver")
    with swapped(PINS=dict(w.pins(head), own_commits=dict(own, **{"KernelSU: Change the driver": {"files": ["KernelSU/kernel/core.c"]}})),
                 KLEAF_PATCH=kleaf):
        gate("G13", False, "BakaSU code changed by a commit on the list", *args)
    git(c, "reset", "-q", "--hard", head)
    own["cert: trust it"] = {"files": ["cert.pem"], "author": "Real Author <real@localhost>"}
    with swapped(PINS=dict(w.pins(head), own_commits=own), KLEAF_PATCH=kleaf):
        gate("G13", False, "a commit that should name another author", *args)
    with swapped(PINS=dict(w.pins(head), own_commits={}), KLEAF_PATCH=kleaf):
        gate("G13", False, "our commit is not on the reviewed list", *args)


def t_update(tmp):
    w = World(os.path.join(tmp, "update"))
    c, head = w.common, w.build()
    pins = w.pins(head)
    commits = git(c, "rev-list", "--reverse", f"{w.base}..{head}").split()

    def linux(level, **files):
        git(c, "checkout", "-q", "--detach", w.base)
        sha = w.write(c, f"Linux 6.1.{level}", Makefile=w.makefile(level), **files)
        return sha

    def subjects():
        return git(c, "log", "--reverse", "--format=%s", f"{sha}..HEAD").splitlines()

    same = dict(bakasu=w.ksu, bakasu_tag="v1.0.0", susfs=w.sus)
    sha = linux(197, **{"c.c": w.edited("c.c", 1, "new upstream line")})
    dropped = update.replay(c, commits, sha, same, w.bakasu, w.susfs, pins)
    check("new Linux: all five commits move over", len(subjects()) == 5 and dropped == [])
    check("new Linux: the original author stays",
          git(c, "show", "-s", "--format=%an <%ae>").strip() == "Real Author <real@localhost>")
    new = dict(pins, base=dict(pins["base"], sha=sha, sublevel=197))
    entry = update.changelog_entry("6.1.197-20270101", pins, new, dropped)
    check("new Linux: changelog entry", "6.1.196 → **6.1.197**" in entry and "SUSFS" not in entry)

    sha = linux(198, **{"b.c": w.edited("b.c", 5, "fixed")})
    dropped = update.replay(c, commits, sha, same, w.bakasu, w.susfs, pins)
    check("a fix that Linux has now is dropped", dropped == ["BACKPORT: mm: fix a thing"] and len(subjects()) == 4)

    sha = linux(199, **{"b.c": w.edited("b.c", 5, "changed another way")})
    try:
        update.replay(c, commits, sha, same, w.bakasu, w.susfs, pins)
        check("a conflict stops the update", False)
    except update.Stop as e:
        check("a conflict stops the update", "conflict in ['b.c']" in str(e))
    git(c, "reset", "-q", "--hard")

    sus2 = w.susfs_release("v1.1.0", "hook two")
    w.write(w.bakasu, "three", **{"kernel/core.c": ["core two"]})
    ksu2 = git(w.bakasu, "rev-parse", "HEAD").strip()
    sha = w.base
    dropped = update.replay(c, commits, sha, dict(bakasu=ksu2, bakasu_tag="v1.1.0", susfs=sus2), w.bakasu, w.susfs, pins)
    text = git(c, "show", "HEAD:a.c")
    check("new SUSFS and BakaSU: imported again, version pinned again",
          "hook two" in text and "hook one" not in text and dropped == [] and len(subjects()) == 5
          and git(c, "show", "HEAD:KernelSU/kernel/core.c") == "core two\n"
          and "KSU_LOCAL_VERSION := 3\n" in git(c, "show", "HEAD:KernelSU/kernel/Kbuild"))
    check("SUSFS import keeps the SUSFS author",
          "Real Author <real@localhost>" in git(c, "log", "--format=%an <%ae> %s", "--grep=SUSFS-Commit"))
    w.text["a.c"][27] = "context moved"
    sha = linux(200, **{"a.c": w.text["a.c"]})
    try:
        update.replay(c, commits, sha, dict(same, susfs=sus2), w.bakasu, w.susfs, pins)
        check("a SUSFS patch that needs guessing stops the update", False)
    except update.Stop as e:
        check("a SUSFS patch that needs guessing stops the update", "fuzzy" in str(e))
    git(c, "reset", "-q", "--hard")

    pinned = dict(sha=ksu2, tag="v1.1.0", version_code=update.version_code(w.bakasu, ksu2))
    for sha, want, name in ((ksu2, True, "the pinned BakaSU release is fine"), (w.ksu, False, "an older BakaSU release stops the update")):
        try:
            update.newer_bakasu(w.bakasu, sha, "v1.0.1", pinned)
            check(name, want)
        except update.Stop as e:
            check(name, not want and "not newer" in str(e))

    git(w.bakasu, "rm", "-rq", "uapi")
    commit(w.bakasu, "four")
    try:
        update.bakasu_files(w.bakasu, "HEAD")
        check("a BakaSU release without uapi/ stops the update", False)
    except update.Stop as e:
        check("a BakaSU release without uapi/ stops the update", "uapi" in str(e))

    check("a second release of a day gets a number",
          update.release_tag(197, "20270101", {"6.1.197-20270101", "6.1.197-20270101-2"}) == "6.1.197-20270101-3")
    log = update.add_entry("# C\n\nIntro.\n\n## old\n\n- x\n", "## new\n\n- y\n")
    check("the new changelog entry goes on top", log == "# C\n\nIntro.\n\n## new\n\n- y\n\n## old\n\n- x\n")


# --- G15, G16 ---------------------------------------------------------------

def t_markers(tmp):
    dist = os.path.join(tmp, "g15")
    want = gates.PINS["image_markers"]
    put(os.path.join(dist, "Image"), b"kernel")

    def smap(names):
        put(os.path.join(dist, "System.map"), "".join(f"ffffffc008000000 t {n}\n" for n in names))

    smap(want["symbols"])
    gate("G15", True, "expected symbols, nothing unwanted", dist)
    smap([s + ".llvm.123" for s in want["symbols"]])
    gate("G15", True, "statics renamed by ThinLTO still count", dist)
    smap(want["symbols"][1:])
    gate("G15", False, "one expected symbol missing", dist)
    smap(want["symbols"] + [want["absent_symbols"][0] + ".llvm.9"])
    gate("G15", False, "an unwanted symbol is back", dist)
    smap(want["symbols"])
    put(os.path.join(dist, "Image"), b"")
    gate("G15", False, "an empty Image", dist)


def t_exports(tmp):
    dist, up = os.path.join(tmp, "g16"), os.path.join(tmp, "g16up")
    google = [f"0x{i:08x}\tsym{i}\tvmlinux\tEXPORT_SYMBOL\t" for i in range(1001)]
    put(os.path.join(up, "vmlinux.symvers"), "\n".join(google) + "\n")
    put(os.path.join(up, "image-size"), "1000\n")
    for lines, size, want, name in (
            (google, 1050, True, "same exports, 5 % larger"),
            (google + ["0x1\tours\tvmlinux\tEXPORT_SYMBOL\t"], 1000, False, "a new export"),
            (google[1:], 1000, False, "an export gone"),
            ([google[0].replace("0x00000000", "0x00000009")] + google[1:], 1000, False, "a changed CRC"),
            (google, 1200, False, "Image 20 % larger"),
            (google, 800, False, "Image 20 % smaller")):
        put(os.path.join(dist, "vmlinux.symvers"), "\n".join(lines) + "\n")
        put(os.path.join(dist, "Image"), b"x" * size)
        gate("G16", want, name, dist, up)
    for path in (up, dist):
        put(os.path.join(path, "vmlinux.symvers"), "\n".join(google[:1000]) + "\n")
    put(os.path.join(dist, "Image"), b"x" * 1000)
    gate("G16", False, "an export list that is cut short", dist, up)


# --- N1, N2, N4 to N8 -------------------------------------------------------

def t_names(tmp):
    dist, checks = os.path.join(tmp, "n1"), os.path.join(tmp, "n1checks")
    put(os.path.join(dist, "vmlinux.symvers"), "0x1\tkfree\tvmlinux\tEXPORT_SYMBOL\t\n")
    put(os.path.join(dist, "modules.builtin"), "kernel/mm/zs-malloc.ko\n")
    row = ["vendor_dlkm", "v.ko", "h", "0", "f", "GPL"]
    with swapped(CHECKS=checks):
        fake_checks(checks, [["vendor_dlkm/v.ko", "mine", "0x1", "0"]], [], [row])
        gate("N1", True, "no export in common", dist)
        gate("N2", True, "no name in common", dist)
        fake_checks(checks, [["vendor_dlkm/v.ko", "kfree", "0x1", "0"]], [], [["x", "zs_malloc.ko"] + row[2:]])
        gate("N1", False, "a module exports a kernel symbol", dist)
        gate("N2", False, "a module has a built-in name", dist)
        fake_checks(checks, [], [], [])
        gate("N1", False, "empty export lists", dist)
        gate("N2", False, "empty module lists", dist)


def t_lookups(tmp):
    dist, checks = os.path.join(tmp, "n4"), os.path.join(tmp, "n4checks")
    put(os.path.join(checks, "common/lookup_names.txt"), "# c\nhandle_mm_fault\n")
    base = ["handle_mm_fault", "write_op", "security_hook_heads", "kallsyms_on_each_match_symbol"]
    with swapped(CHECKS=checks):
        for names, want, name in (
                (base, True, "every name present"),
                ([base[0] + ".llvm.12ab"] + base[1:], True, "a static renamed by ThinLTO (kallsyms strips it)"),
                (base[1:], False, "a looked-up name gone"),
                (base[:1] + base[2:] + ["write_op.7"], False, "write_op renamed with a number"),
                (base + ["write_op.7"], False, "a numbered write_op next to the plain one"),
                (base[1:] + ["handle_mm_fault.cold"], False, "only a suffixed form left")):
            put(os.path.join(dist, "System.map"), "".join(f"ffffffc008000000 t {n}\n" for n in names))
            gate("N4", want, name, dist)


def fake_btf(members, size=16, name="s"):
    """A raw .BTF section: one int and one struct with the given (name, bit offset) members."""
    strs = b"\0int\0" + name.encode() + b"\0"
    offs = {}
    for m, _o in members:
        offs[m] = len(strs)
        strs += m.encode() + b"\0"
    types = struct.pack("<IIII", 1, 1 << 24, 4, 32)
    types += struct.pack("<III", 5, 4 << 24 | len(members), size)
    for m, o in members:
        types += struct.pack("<III", offs[m], 1, o)
    head = struct.pack("<HBBIIIII", 0xEB9F, 1, 0, 24, 0, len(types), len(types), len(strs))
    return head + types + strs


def fake_vmlinux(section):
    names = b"\0.BTF\0.shstrtab\0"
    body = section + names
    shoff = 64 + len(body)
    head = bytearray(64)
    head[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<Q", head, 0x28, shoff)
    struct.pack_into("<HHH", head, 0x3a, 64, 3, 2)

    def sh(name, off, size):
        return struct.pack("<IIQQQQIIQQ", name, 1, 0, 0, off, size, 0, 0, 1, 0)

    return bytes(head) + body + sh(0, 0, 0) + sh(1, 64, len(section)) + sh(6, 64 + len(section), len(names))


def t_layout(tmp):
    d = os.path.join(tmp, "n5")
    table = os.path.join(d, "btf.tsv")
    good = [("a", 0), ("b", 32)]
    put(table, "".join(f"{k}\t{v}\n" for k, v in btf.layouts(fake_btf(good)).items()))
    moved, grown = fake_btf([("a", 0), ("b", 64)]), fake_btf(good, size=24)
    for section, allow, want, name in (
            (fake_btf(good), {}, True, "same layout"),
            (moved, {}, False, "a member moved"),
            (grown, {}, False, "a struct grew"),
            (fake_btf(good, name="t"), {}, False, "a struct gone"),
            (moved, btf.layouts(moved), True, "a reviewed change"),
            (grown, btf.layouts(moved), False, "another change of a reviewed struct")):
        put(os.path.join(d, "vmlinux"), fake_vmlinux(section))
        with swapped(PINS=dict(gates.PINS, layout_allow=allow)):
            gate("N5", want, name, d, d)
    put(table, "")
    gate("N5", False, "empty reference", d, d)


def t_blkcg(tmp):
    d = os.path.join(tmp, "n6")
    base = 0xffffffc008000000
    syms = {"_text": 0, "_stext": 0x100, "_etext": 0x200, "_sinittext": 0x200, "_einittext": 0x300,
            "blkcg_policy_register": 0x180}
    put(os.path.join(d, "System.map"), "".join(f"{base + v:016x} t {k}\n" for k, v in syms.items()))

    def image(sites):
        img = bytearray(0x400)
        for i, off in enumerate(sites):
            imm = ((0x180 - off) // 4) & 0x3ffffff
            struct.pack_into("<I", img, off, (0x94000000 if i % 2 else 0x14000000) | imm)
        put(os.path.join(d, "Image"), bytes(img))

    four = [0x100, 0x110, 0x210, 0x220]
    image(four)
    gate("N6", True, "the four built-in policies", d)
    image(four + [0x230])
    gate("N6", False, "a fifth policy", d)
    image(four[:3])
    gate("N6", False, "one fewer (the baseline changed)", d)


def t_susfs(tmp):
    src, dist = os.path.join(tmp, "n7src"), os.path.join(tmp, "n7dist")
    options = [f"KSU_SUSFS_{i}" for i in range(10)] + ["KSU_SUSFS_ENABLE_LOG"]
    put(os.path.join(src, "common/KernelSU/kernel/Kconfig"), "".join(f"config {o}\n\tbool\n" for o in options))
    fix = "bool susfs_is_sus_type_rcu(u32 type_value) {\n\tif (entry->type_value == type_value)\n\t\treturn true;\n}\n"
    source = os.path.join(src, "common/fs/susfs.c")
    cfg = {"CONFIG_" + o: "y" for o in options[:-1]}
    cfg.update(CONFIG_KSU="y", CONFIG_KSU_MULTI_MANAGER_SUPPORT="y", CONFIG_KSU_SUSFS_ENABLE_LOG="n")
    for changes, code, want, name in (
            ({}, fix, True, "all on, logging off, fix there"),
            ({"CONFIG_KSU_SUSFS_3": "n"}, fix, False, "one SUSFS option off"),
            ({"CONFIG_KSU_SUSFS_ENABLE_LOG": "y"}, fix, False, "logging on"),
            ({"CONFIG_KSU": "n"}, fix, False, "no root driver"),
            ({"CONFIG_KSU_MULTI_MANAGER_SUPPORT": "n"}, fix, False, "one manager only"),
            ({}, fix.replace("entry->type_value == type_value", "1"), False, "sus_type matched by bucket only")):
        put(os.path.join(dist, "kernel.config"), cfg_text(dict(cfg, **changes)))
        put(source, code)
        gate("N7", want, name, src, dist)
    put(source, fix)
    put(os.path.join(dist, "kernel.config"), cfg_text(cfg))
    put(os.path.join(src, "common/KernelSU/kernel/Kconfig"), "config KSU_SUSFS_0\n\tbool\n")
    gate("N7", False, "a Kconfig with almost no SUSFS option", src, dist)


def t_qemu(tmp):
    d = os.path.join(tmp, "n8")
    put(os.path.join(d, "Image"), b"image")
    good = (f"T_IMAGE_SHA {gates.sha256(b'image')}\nT_MODULES loaded 59 of 59\nT_UNSIGNED_COUNT 0\nT_KSU ok, 9 log lines\n"
            "T_TCP_DEFAULT bbr\nT_TCP_AVAIL reno bbr cubic\nT_TCP_BIC rc=1 now=bbr\nT_TCP_CUBIC rc=0 now=cubic\n"
            "T_CFG CONFIG_LTO_CLANG_THIN=y\nT_RCU_LAZY Y\nT_FREEZER 20 of 20\nT_DMESG_BAD 0\nT_END\n")
    log = os.path.join(d, "qemu.log")
    for old, new, name in (
            ("", "", "clean run"),
            ("T_TCP_DEFAULT bbr", "T_TCP_DEFAULT cubic", "cubic is the default after boot"),
            ("T_TCP_BIC rc=1 now=bbr", "T_TCP_BIC rc=0 now=bic", "writing bic works"),
            ("T_TCP_BIC rc=1 now=bbr", "T_TCP_BIC rc=1 now=reno", "bic write changed the setting"),
            ("reno bbr cubic", "reno bbr cubic bic", "bic is available"),
            ("loaded 59 of", "loaded 58 of", "one module did not load"),
            ("loaded 59 of 59", "loaded 0 of 0", "no module tried"),
            ("loaded 59 of 59", "loaded 50 of 50", "too few modules tried"),
            ("rc=0 now=cubic", "rc=1 now=bbr", "cubic cannot be chosen"),
            ("CONFIG_LTO_CLANG_THIN=y", "CONFIG_LTO_NONE=y", "no ThinLTO"),
            ("T_DMESG_BAD 0", "T_DMESG_BAD 2", "CFI or oops lines"),
            ("T_UNSIGNED_COUNT 0", "T_UNSIGNED_COUNT 1", "a module loaded as unsigned"),
            ("T_KSU ok, 9 log lines", "T_KSU silent", "root driver did not start"),
            ("T_RCU_LAZY Y", "T_RCU_LAZY N", "lazy RCU off"),
            ("20 of 20", "19 of 20", "a failed freeze"),
            ("T_END", "Kernel panic - not syncing", "panic before the end"),
            (gates.sha256(b"image"), "0" * 64, "log of another Image")):
        put(log, good.replace(old, new) if old else good)
        gate("N8", not old, name, d, log)
    put(log, good + "Kernel panic - not syncing: Attempted to kill init!\n")
    gate("N8", True, "panic only after the end marker", d, log)
    gate("N8", False, "no log", d, None)


# --- the rest ---------------------------------------------------------------

def t_update_run(tmp):
    """update.py as CI starts it, on small repositories."""
    w = World(os.path.join(tmp, "run"))
    c, head = w.common, w.build()
    root = os.path.join(w.d, "root")
    shutil.copytree(HERE, os.path.join(root, "ci/scripts"), ignore=shutil.ignore_patterns("__pycache__"))
    pins_path, log_path, xml_path = (os.path.join(root, p) for p in ("ci/pins.json", "CHANGELOG.md", "ci/manifest.xml"))
    fix = "BACKPORT: mm: fix a thing"
    pins = w.pins(head)
    pins["own_commits"][fix] = {"files": ["b.c"]}

    def run(base, date="20270101", **changed):
        put(pins_path, json.dumps(dict(pins, **changed.pop("pins", {}))))
        put(log_path, "# C\n\n## 6.1.196-20270101\n\n- first\n")
        put(xml_path, f'<project revision="{w.base}"/>')
        args = dict(kernel=c, bakasu=w.bakasu, susfs=w.susfs, base=base, susfs_sha=w.sus, bakasu_sha=w.ksu,
                    bakasu_tag="v1.0.0", date=date)
        args.update(changed)
        r = subprocess.run([sys.executable, "-I", "-B", os.path.join(root, "ci/scripts/update.py"),
                            *(x for k, v in args.items() for x in ("--" + k.replace("_", "-"), v))], capture_output=True, text=True)
        return r, json.load(open(pins_path)), open(log_path).read(), open(xml_path).read()

    def linux(level, **files):
        git(c, "checkout", "-q", "--detach", w.base)
        return w.write(c, f"Linux 6.1.{level}", Makefile=w.makefile(level), **files)

    base = linux(197, **{"b.c": w.edited("b.c", 5, "fixed")})
    r, new, log, xml = run(base)
    tip = git(c, "rev-parse", "--verify", "-q", "android14-6.1.197").strip() if r.returncode == 0 else ""
    check("update.py: new Linux with our fix in it", r.returncode == 0
          and new["source"] == dict(branch="android14-6.1.197", sha=tip, commits=4)
          and new["base"]["sha"] == base and new["base"]["sublevel"] == 197 and fix not in new["own_commits"])
    check("update.py: changelog and manifest follow", log.startswith("# C\n\n## 6.1.197-20270101\n")
          and "dropped: " + fix in log and "- first" in log and xml == f'<project revision="{base}"/>')
    r, new, log, _xml = run(w.base)
    check("update.py: the same Linux gets a dated branch and an unused tag", r.returncode == 0
          and new["source"]["branch"] == "android14-6.1.196-20270101-2" and "## 6.1.196-20270101-2\n" in log)

    bad = linux(198, **{"b.c": w.edited("b.c", 5, "changed another way")})
    for name, args, text in (
            ("a conflict", dict(base=bad), "conflict in"),
            ("a branch without commits of ours", dict(base=base, pins=dict(source=dict(pins["source"], sha=w.base))), "no commits of ours"),
            ("an older BakaSU", dict(base=base, bakasu_sha=git(w.bakasu, "rev-parse", w.ksu + "~1").strip()), "not newer"),
            ("a short commit id", dict(base=base[:12]), "bad arguments"),
            ("a date with a slash", dict(base=base, date="2027/1/1"), "bad arguments"),
            ("a tag with shell characters", dict(base=base, bakasu_tag="v1;id"), "bad arguments")):
        r, new, log, xml = run(**args)
        check(f"update.py stops at {name} and changes nothing", r.returncode == 1 and text in r.stderr
              and new["base"]["sha"] == w.base and log.count("## ") == 1 and w.base in xml)
        git(c, "reset", "-q", "--hard")

    # the import steps on a tree they do not fit
    git(c, "checkout", "-q", "--detach", w.base)
    w.write(c, "rewritten", **{"a.c": ["nothing"] * 60})
    stops("a SUSFS patch that does not apply", "does not apply", update.apply_susfs, c, w.susfs, w.sus)
    git(c, "reset", "-q", "--hard", w.base)
    git(c, "clean", "-qfdx")
    w.write(c, "Linux has it", **{"fs/susfs.c": ["theirs"]})
    stops("a SUSFS file that Linux has already", "exists in Linux", update.apply_susfs, c, w.susfs, w.sus)
    for name, old, new_text, text in (
            ("a BakaSU Kbuild without a line we pin", "KSU_BRANCH_NAME", "OTHER", "0 matches"),
            ("a BakaSU Kbuild that asks git in another place", "KSU_SRC := x", "X := $(shell $(GIT_BIN) rev-parse HEAD)", "a new way")):
        put(os.path.join(c, update.KBUILD), KBUILD.replace(old, new_text))
        stops(name, text, update.pin_kbuild, c, "0" * 40, "v1", 30701)


def stops(name, text, fn, *args):
    try:
        quiet(fn, *args)
        check(f"{name} stops the update", False)
    except update.Stop as e:
        check(f"{name} stops the update", text in str(e))


def t_watch(tmp):
    w = World(os.path.join(tmp, "watch"))
    same = w.sus
    docs = w.author(w.susfs, "docs", **{"README.md": ["x"]})
    code = w.author(w.susfs, "code only", **{"kernel_patches/fs/susfs.c": ["new"]})
    header = w.author(w.susfs, "header only", **{"kernel_patches/include/linux/susfs.h": ["new"]})
    patch = w.susfs_release("v1.2.0", "hook three")
    for a, b, want, name in ((same, docs, False, "documentation"), (docs, code, True, "fs/"), (code, header, True, "include/"),
                             (header, patch, True, "the kernel patch")):
        check(f"watcher: SUSFS change in {name} counts: {want}", watch.susfs_kernel_changed(w.susfs, a, b) is want)
    real = {n: getattr(watch, n) for n in ("ls_remote", "latest_release", "susfs_kernel_changed", "sublevel", "http")}
    real_run, real_argv, real_summary = watch.subprocess.run, sys.argv, os.environ.get("GITHUB_STEP_SUMMARY")
    releases = [{"tag_name": "v3", "draft": True}, {"tag_name": "v2", "prerelease": True}, {"tag_name": "nightly"}, {"tag_name": "v1"}]
    out = os.path.join(tmp, "watch.out")
    try:
        watch.subprocess.run = lambda cmd, **k: (subprocess.CompletedProcess(cmd, 128) if "diff" in cmd else real_run(cmd, **k))
        try:
            watch.susfs_kernel_changed(w.susfs, same, docs)
            check("watcher: a failed comparison is an error", False)
        except SystemExit:
            check("watcher: a failed comparison is an error", True)
        watch.subprocess.run = lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, f"{'1' * 40}\tt\n{'2' * 40}\tt^{{}}\n")
        check("watcher: an annotated tag gives its commit", watch.ls_remote("u", "t") == "2" * 40)
        watch.subprocess.run = real_run
        watch.http = lambda _req: json.dumps(releases).encode()
        check("watcher: drafts, pre-releases and other tags are no release", watch.latest_release("a/b") == "v1")
        watch.ls_remote = lambda url, ref: ("3" if "/tags/" in ref else "4" if "susfs" in url else "5") * 40
        watch.latest_release = lambda _repo: "v9.9.9"
        watch.susfs_kernel_changed = lambda *_a: True
        watch.sublevel = lambda *_a: gates.PINS["base"]["sublevel"] + 1
        sys.argv = ["watch.py", "--github-output", out]
        quiet(watch.main)
        got = dict(line.split("=", 1) for line in open(out).read().splitlines())
        check("watcher: tells the next jobs what to build", got["changed"] == "linux susfs bakasu" and got["bakasu_tag"] == "v9.9.9"
              and got["susfs"] == "4" * 40 and got["base"] == "5" * 40 and got["bakasu"] == "3" * 40)
        check("watcher: the key of new root code does not depend on Linux", got["key"] == f"root {'4' * 12} v9.9.9")
        check("watcher: new root code is marked for approval", got["root"] == "true")
        b, s, k = (gates.PINS[x] for x in ("base", "susfs", "bakasu"))
        summary = os.path.join(tmp, "watch.md")
        for only, want in (("linux", dict(changed="linux", root="false", base="5" * 40, susfs=s["sha"], bakasu=k["sha"],
                                          bakasu_tag=k["tag"])),
                           ("root", dict(changed="susfs bakasu", root="true", base=b["sha"], susfs="4" * 40, bakasu="3" * 40,
                                         bakasu_tag="v9.9.9"))):
            put(out, "")
            put(summary, "")
            os.environ["GITHUB_STEP_SUMMARY"] = summary
            sys.argv = ["watch.py", "--only", only, "--github-output", out]
            quiet(watch.main)
            got = dict(line.split("=", 1) for line in open(out).read().splitlines())
            key = got.pop("key")
            check(f"watcher: --only {only}: the key names what is built", key == (
                f"root {'4' * 12} v9.9.9" if only == "root" else f"{'5' * 12} {s['sha'][:12]} {k['tag']}"))
            check(f"watcher: --only {only} leaves the other upstreams at their pins", got == want)
            text = open(summary).read()
            check(f"watcher: --only {only}: links to what needs a review: {want['root']}",
                  [f"{k['sha']}...v9.9.9" in text, f"{s['sha']}...{'4' * 40}" in text] == [want["root"] == "true"] * 2)
    finally:
        watch.subprocess.run, sys.argv = real_run, real_argv
        for n, fn in real.items():
            setattr(watch, n, fn)
        os.environ.pop("GITHUB_STEP_SUMMARY", None)
        if real_summary is not None:
            os.environ["GITHUB_STEP_SUMMARY"] = real_summary
    try:
        watch.parse_sublevel("VERSION = 6\nPATCHLEVEL = 6\nSUBLEVEL = 7\n")
        check("watcher: another Linux series is an error", False)
    except SystemExit:
        check("watcher: another Linux series is an error", True)


def t_accept(tmp):
    """What the job with write access takes from the build job."""
    old = json.loads(json.dumps(gates.PINS))
    new = json.loads(json.dumps(old))
    new["source"].update(branch="android14-6.1.999", sha="a" * 40, commits=3)
    new["base"].update(sha="b" * 40, sublevel=999)
    new["bakasu"].update(tag="v9.0.0", sha="c" * 40, version_code=99999)
    new["susfs"].update(sha="d" * 40, version="v9.9.9")
    new["own_commits"].popitem()
    seen = ("b" * 40, "d" * 40, "c" * 40, "v9.0.0")
    xml = f'<project name="common" revision="{old["base"]["sha"]}"/><project name="x" revision="{"1" * 40}"/>'
    moved = xml.replace(old["base"]["sha"], "b" * 40)
    check("release job takes a normal update", accept.problems(old, new, xml, moved, seen) == [])
    check("release job takes unchanged pins", accept.problems(old, old, xml, xml, (
        old["base"]["sha"], old["susfs"]["sha"], old["bakasu"]["sha"], old["bakasu"]["tag"])) == [])

    def broken(change):
        pins = json.loads(json.dumps(new))
        change(pins)
        return accept.problems(old, pins, xml, moved, seen)
    for name, change in {
            "another AnyKernel3": lambda p: p["anykernel3"].update(commit="e" * 40),
            "another BakaSU address": lambda p: p["bakasu"].update(url="https://example.org/x"),
            "a new commit on the reviewed list": lambda p: p["own_commits"].update(sneaky={"files": ["a.c"]}),
            "a reviewed commit with other files": lambda p: next(iter(p["own_commits"].values())).update(files=["a.c"]),
            "a looser gate": lambda p: p.update(size_tolerance_percent=90),
            "a new key": lambda p: p.update(extra=1),
            "a missing key": lambda p: p.pop("susfs"),
            "a commit the watch job did not see": lambda p: p["susfs"].update(sha="f" * 40),
            "a branch name with shell characters": lambda p: p["source"].update(branch="android14-6.1.1$(id)"),
            "a commit count that is no number": lambda p: p["source"].update(commits="1; id")}.items():
        check(f"release job refuses {name}", broken(change) != [])
    check("release job refuses another project in the manifest",
          accept.problems(old, new, xml, moved.replace("1" * 40, "2" * 40), seen) != [])
    out = os.path.join(tmp, "accept")
    shutil.copytree(os.path.join(ROOT, "ci"), out, ignore=shutil.ignore_patterns("checks", "scripts", "__pycache__"))
    env = dict(os.environ, BASE=old["base"]["sha"], SUSFS=old["susfs"]["sha"], BAKASU=old["bakasu"]["sha"], BAKASU_TAG=old["bakasu"]["tag"])
    for pins, want in ((old, 0), (dict(old, size_tolerance_percent=90), 1)):
        put(os.path.join(out, "pins.json"), json.dumps(pins))
        r = subprocess.run([sys.executable, "-I", "-B", os.path.join(HERE, "accept.py"), out], env=env, capture_output=True)
        check(f"accept.py ends with {want}", r.returncode == want and (b"REFUSED" in r.stderr) == bool(want))


def t_retry(tmp):
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise OSError("no network")
        return "answer"
    with contextlib.redirect_stderr(io.StringIO()):
        check("watcher: a network error is tried again", watch.retry(flaky, pauses=(0, 0, 0)) == "answer" and len(calls) == 3)
        try:
            watch.retry(subprocess.run, ["false"], check=True, pauses=(0,))
            check("watcher: a lasting error is an error", False)
        except subprocess.CalledProcessError:
            check("watcher: a lasting error is an error", True)
    count = os.path.join(tmp, "count")
    for need, want in ((3, 0), (9, 1)):
        put(count, "")
        r = subprocess.run(["bash", "-euc", '. "$1"; retry bash -c \'echo x >> "$0"; [ $(wc -l < "$0") -ge "$1" ]\' "$2" "$3"',
                            "x", os.path.join(HERE, "retry.sh"), count, str(need)],
                           env=dict(os.environ, RETRY_PAUSES="0 0 0"), capture_output=True)
        check(f"retry.sh: works at try {need} of 4 -> {'passes' if want == 0 else 'fails'}", r.returncode == want)


def t_tooling(tmp):
    pins = gates.PINS
    for phone in pins["phones"]:
        req = gates.load_tsv(os.path.join(ROOT, f"ci/checks/{phone}/requires.tsv"))
        mods = gates.module_rows(phone)
        check(f"{phone} data: {len(mods)} modules, {len(req)} refs", len(mods) > 500 and len(req) > 30000)
    names = [l for l in open(os.path.join(ROOT, "ci/checks/common/lookup_names.txt")) if not l.startswith("#")]
    check(f"lookup name list: {len(names)} names", len(names) > 10)

    here = (pins["base"]["sublevel"], pins["base"]["sha"], False, pins["susfs"]["sha"], pins["bakasu"]["tag"])
    check("watcher: nothing to do at the pins",
          watch.decide(*here) == ([], pins["base"]["sha"], pins["susfs"]["sha"]))
    check("watcher: a push without a new Linux version waits",
          watch.decide(pins["base"]["sublevel"], "1" * 40, False, "2" * 40, pins["bakasu"]["tag"])
          == ([], pins["base"]["sha"], pins["susfs"]["sha"]))
    check("watcher: three upstreams moved",
          watch.decide(pins["base"]["sublevel"] + 1, "1" * 40, True, "2" * 40, "v9") == (["linux", "susfs", "bakasu"], "1" * 40, "2" * 40))
    b = pins["bakasu"]
    with contextlib.redirect_stderr(io.StringIO()) as err:
        check("watcher: a moved BakaSU tag keeps the commit we checked",
              watch.bakasu_commit(b["tag"], "3" * 40, b) == b["sha"] and "::warning::" in err.getvalue())
    check("watcher: a new BakaSU tag brings its commit", watch.bakasu_commit("v9", "3" * 40, b) == "3" * 40)
    check("watcher: reads the Linux version", watch.parse_sublevel("VERSION = 6\nPATCHLEVEL = 1\nSUBLEVEL = 7\n") == 7)
    script = package.render_script(f"6.1.{pins['base']['sublevel']}-20270101")
    check("the zip can be flashed from an earlier release of this kernel", f"|6.1.*-{pins['kernel_name']}-g*)" in script)
    check("the kernel name is set in the config", pins["config_delta"]["CONFIG_LOCALVERSION"] == f'"-{pins["kernel_name"]}"')
    changelog = open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8").read()
    newest = re.search(r"^## (\S+)$", changelog, re.M)
    check("the newest changelog entry is for the pinned Linux",
          bool(newest) and newest.group(1).startswith(f"6.1.{pins['base']['sublevel']}-"))
    check("the source branch is pinned", re.fullmatch(r"android14-6\.1\.\d+(-\d{8}(-\d+)?)?", pins["source"]["branch"])
          and re.fullmatch(r"[0-9a-f]{40}", pins["source"]["sha"]) and pins["source"]["commits"] > 0)
    for name in ("release.yml", "lint.yml"):
        workflow = open(os.path.join(ROOT, ".github/workflows", name)).read()
        uses = re.findall(r"uses: (\S+)", workflow)
        check(f"{name}: every action is GitHub's own, pinned by commit",
              bool(uses) and all(re.fullmatch(r"actions/[\w-]+@[0-9a-f]{40}", u) for u in uses))

    def run(*args):
        return subprocess.run([sys.executable, "-I", "-B", os.path.join(HERE, "gates.py"), "--dist", tmp, *args],
                              capture_output=True, text=True)
    for script in ("notes.py", "package.py", "gates.py", "lookup_names.py", "watch.py", "update.py"):
        r = subprocess.run([sys.executable, "-I", "-B", os.path.join(HERE, script), "--help"], capture_output=True)
        check(f"{script} starts in isolated mode", r.returncode == 0)
    r = run("--mode", "ci", "--only", "N3")
    check("gates.py: nothing run is not a pass", r.returncode != 0 and "SKIP" in r.stdout)
    r = run("--only", "N8")
    check("gates.py: a missing emulator log fails", r.returncode == 1 and "N8 FAIL" in r.stdout)
    empty, report = os.path.join(tmp, "empty"), os.path.join(tmp, "report.json")
    os.makedirs(empty)
    r = run("--mode", "ci", "--dist", empty, "--report", report,
            *(x for k in ("src", "pkg", "ak3", "upstream", "bakasu", "susfs", "mainline", "qemu-log") for x in ("--" + k, empty)))
    results = {x["id"]: x["ok"] for x in json.load(open(report))["results"]}
    check("gates.py: CI runs every gate but N3, and empty input fails them all",
          r.returncode == 1 and set(results) == set(gates.GATES) - {"N3"} and not any(results.values()))


def main():
    tmp = tempfile.mkdtemp()
    try:
        for test in (t_source, t_modules, t_references, t_protected, t_hooks, t_cert, t_signatures, t_config, t_lz4,
                     t_package, t_history, t_update, t_update_run, t_watch, t_accept, t_retry, t_manifest,
                     t_markers, t_exports, t_names, t_lookups, t_layout, t_blkcg, t_susfs, t_qemu, t_tooling):
            test(tmp)
    finally:
        shutil.rmtree(tmp)
    weak = sorted(g for g in gates.GATES if CHECKED.get(g) != [True, True])
    check(f"all {len(gates.GATES)} gates were seen to pass and to fail {weak}", not weak)
    print(f"{len(FAILS)} failures: {FAILS}" if FAILS else "ALL SELF-TESTS PASSED")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
