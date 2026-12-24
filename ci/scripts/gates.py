#!/usr/bin/env python3
"""Release gates. Every gate must pass or nothing is released.

usage: gates.py --src SRC --dist DIST --pkg PKG --ak3 AK3 --upstream UP --bakasu DIR
                --susfs DIR --mainline DIR --qemu-log FILE [--mode ci|server]
                [--modules-dir DIR ...] [--lz4 FILE] [--only G1,G4,...] [--report OUT.json]

SRC   repo workspace (common/, build/kernel/)
DIST  Kleaf dist dir plus kernel.config, the .config the kernel was really built from
PKG   package dir made by package.py and notes.py (release/ and NOTES.md)
UP    the clean Google kernel of the same base, built the same way (build.sh writes it):
      kernel.config, vmlinux.symvers, btf.tsv, image-size
BAKASU, SUSFS, MAINLINE  git repositories with the upstream commits our commits name

N3 (stock module signatures) needs the stock module files, which are not in this
repository: --mode server runs it, --mode ci reports it as SKIP.
"""
import argparse
import glob
import gzip
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
CHECKS = os.path.join(ROOT, "ci", "checks")
KLEAF_PATCH = os.path.join(ROOT, "ci", "kleaf.patch")
sys.path.insert(0, HERE)
import btf  # noqa: E402
import hooks  # noqa: E402
import modfiles  # noqa: E402
import package  # noqa: E402
import update  # noqa: E402

PINS = json.load(open(os.path.join(ROOT, "ci", "pins.json")))
RESULTS = []
SERVER_ONLY = ("N3",)
LZ4_LEGACY_MAGIC = bytes.fromhex("02214c18")
# Boot partition is 64 MiB; header page, GKI signature block and AVB data need room too.
BOOT_KERNEL_MAX = 64 * 1024 * 1024 - 4096 - 16384 - 1024 * 1024
ZIP_MAX = 50 * 1024 * 1024
GATES = {}


def gate(gid, name):
    def wrap(fn):
        def run(*a):
            try:
                ok, detail = fn(*a)
            except Exception as e:  # a crash or a missing input is a failure
                ok, detail = False, f"error: {e!r}"
            RESULTS.append(dict(id=gid, name=name, ok=bool(ok), detail=detail))
            print(f"{gid} {'PASS' if ok else 'FAIL'} {name}: {detail}")
            return bool(ok)
        GATES[gid] = run
        return run
    return wrap


def read(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def kv_file(path):
    out = {}
    for line in read(path).splitlines():
        m = re.match(r"^([A-Z_0-9]+)=(.*)$", line.strip())
        if m:
            out[m.group(1)] = m.group(2).strip().strip('"')
    return out


def load_config(path):
    cfg = {}
    for line in read(path).splitlines():
        m = re.match(r"^(CONFIG_\w+)=(.*)$", line)
        if m:
            cfg[m.group(1)] = m.group(2)
            continue
        m = re.match(r"^# (CONFIG_\w+) is not set$", line)
        if m:
            cfg[m.group(1)] = "n"
    return cfg


def real_config(dist):
    """The .config the kernel was really built from."""
    cfg = load_config(os.path.join(dist, "kernel.config"))
    if not cfg:
        raise ValueError("kernel.config is empty")
    return cfg


def load_symvers(path, full=False):
    tab = {}
    for line in read(path).splitlines():
        p = line.split("\t")
        if len(p) >= 4:
            ns = p[4] if len(p) > 4 else ""
            tab[p[1]] = (int(p[0], 16), p[3], ns) if full else int(p[0], 16)
    return tab


def load_tsv(path):
    return [line.split("\t") for line in read(path).splitlines() if line and not line.startswith("#")]


def symbol_list(path):
    return {s for s in (line.strip() for line in read(path).splitlines()) if s and s[0] not in "#["}


def system_map(dist):
    """[(address, name)] of System.map, names as written (with any .llvm. suffix)."""
    out = []
    for line in read(os.path.join(dist, "System.map")).splitlines():
        p = line.split()
        if len(p) == 3:
            out.append((int(p[0], 16), p[2]))
    if not out:
        raise ValueError("System.map is empty")
    return out


def plain(name):
    """A symbol name without the suffix ThinLTO adds to a promoted static (kallsyms strips it too)."""
    return re.sub(r"\.llvm\.[0-9a-f]+$", "", name)


def git(repo, *args, env=None, data=None):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, check=True, input=data,
                          env=dict(os.environ, **(env or {}))).stdout


def gtext(repo, *args, env=None):
    return git(repo, *args, env=env).decode()


@gate("G1", "source pin: our pinned branch, straight on the pinned android14-6.1-lts commit")
def g_source(src):
    common = os.path.join(src, "common")
    base, sub = PINS["base"]["sha"], PINS["base"]["sublevel"]
    mk = read(os.path.join(common, "Makefile"))
    ver = [re.search(rf"^{k} = (\d+)$", mk, re.M).group(1) for k in ("VERSION", "PATCHLEVEL", "SUBLEVEL")]
    if ver != ["6", "1", str(sub)]:
        return False, f"Makefile is {'.'.join(ver)}, pin says 6.1.{sub}"
    kmi = kv_file(os.path.join(common, "build.config.common")).get("KMI_GENERATION")
    branch = kv_file(os.path.join(common, "build.config.constants")).get("BRANCH")
    if kmi != PINS["kmi_generation"] or branch != PINS["android_branch"]:
        return False, f"KMI_GENERATION {kmi}, BRANCH {branch}"
    if subprocess.run(["git", "-C", common, "merge-base", "--is-ancestor", base, "HEAD"],
                      capture_output=True).returncode:
        return False, f"base {base} is not an ancestor of HEAD"
    log = [line.split() for line in gtext(common, "rev-list", "--topo-order", "--reverse", "--parents",
                                          f"{base}..HEAD").splitlines()]
    linear = bool(log) and all(len(c) == 2 for c in log) and all(
        c[1] == (log[i - 1][0] if i else base) for i, c in enumerate(log))
    dirty = gtext(common, "status", "--porcelain").split("\n")[:-1]
    pinned = bool(log) and log[-1][0] == PINS["source"]["sha"]
    return linear and pinned and not dirty, (
        f"6.1.{sub}, KMI {kmi}, {branch}, base {base[:12]}, {len(log)} commits, HEAD is the pinned commit: {pinned}, "
        f"linear on the base: {linear}, uncommitted {dirty[:3]}")


@gate("G2", "toolchain pin")
def g_toolchain(src):
    got = kv_file(os.path.join(src, "common/build.config.constants")).get("CLANG_VERSION")
    return got == PINS["clang_version"], f"CLANG_VERSION {got} (pinned {PINS['clang_version']})"


def vermagic(data):
    m = re.search(rb"\0vermagic=([^\0]*)\0", data)
    return m.group(1).decode().strip() if m else ""


@gate("G3", "real version string from the built commit, clean tree, matching module vermagic")
def g_version(src, dist):
    image = read_bytes(os.path.join(dist, "Image"))
    banners = {b.decode() for b in re.findall(rb"Linux version \d[^\0\n]*", image)}
    head = gtext(os.path.join(src, "common"), "rev-parse", "HEAD").strip()
    pat = (rf"Linux version (6\.1\.{PINS['base']['sublevel']}-android14-{PINS['kmi_generation']}-g([0-9a-f]{{12}})"
           rf"(?:-ab\d+)?-{PINS['kernel_name']}) \(build-user@build-host\) \(Android \({PINS['clang_build_id']}, [^)]*based on "
           rf"{PINS['clang_version']}\) .*\) #\d+ SMP PREEMPT .*")
    m = re.fullmatch(pat, next(iter(banners))) if len(banners) == 1 else None
    if not m:
        return False, f"banners {sorted(banners)} do not match the expected form"
    release, commit = m.group(1), m.group(2)
    flags = {r[4] for r in load_tsv(os.path.join(CHECKS, "x6870", "modules.tsv"))}
    want = {f"{release} {f}" for f in flags}
    magic = {vermagic(read_bytes(ko)) for ko in glob.glob(os.path.join(dist, "*.ko"))}
    checks = {"commit is HEAD": head.startswith(commit), "module vermagic": len(want) == 1 and magic == want}
    return all(checks.values()), (f"{release}; " + ", ".join(f"{k}: {v}" for k, v in checks.items())
                                  + ("" if all(checks.values()) else f"; HEAD {head[:12]}, vermagic {sorted(magic)[:3]}"))


@gate("G4", "every stock export is unchanged and every stock module of both phones resolves")
def g_modules(dist):
    kernel = load_symvers(os.path.join(dist, "vmlinux.symvers"))
    kfull = load_symvers(os.path.join(dist, "vmlinux.symvers"), full=True)
    stock = load_symvers(os.path.join(CHECKS, "common", "stock_vmlinux.symvers"), full=True)
    changed = sorted(s for s, v in stock.items() if kfull.get(s) != v)
    details = [f"{len(stock)} stock exports, {len(changed)} missing or changed {changed[:10]}"]
    ok = bool(stock) and not changed
    for phone in PINS["phones"]:
        provides = {}
        for _mod, sym, crc, _signed in load_tsv(os.path.join(CHECKS, phone, "provides.tsv")):
            provides.setdefault(sym, set()).add(int(crc, 16))
        bad, refs = [], 0
        for mod, sym, crc in load_tsv(os.path.join(CHECKS, phone, "requires.tsv")):
            refs += 1
            c = int(crc, 16)
            if sym in kernel:
                if kernel[sym] != c:
                    bad.append(f"{mod}:{sym} CRC {c:#x} != kernel {kernel[sym]:#x}")
                elif sym in stock and kfull[sym][1:] != stock[sym][1:]:
                    bad.append(f"{mod}:{sym} export type/namespace {kfull[sym][1:]} != stock {stock[sym][1:]}")
            elif c not in provides.get(sym, set()):
                bad.append(f"{mod}:{sym} not provided")
        mods = len(load_tsv(os.path.join(CHECKS, phone, "modules.tsv")))
        details.append(f"{phone}: {mods} modules, {refs} refs, {len(bad)} bad")
        if bad:
            ok = False
            details.append("; ".join(bad[:10]))
    return ok, " | ".join(details)


@gate("G5", "GKI protected symbols (unsigned modules)")
def g_protected(src, dist):
    protected = symbol_list(os.path.join(src, "common/android/abi_gki_protected_exports_aarch64"))
    kmi = symbol_list(os.path.join(dist, "abi_symbollist"))
    kernel = load_symvers(os.path.join(dist, "vmlinux.symvers"))
    allow = set(PINS["protected_export_allow"])
    details, ok = [], bool(protected) and bool(kmi)
    for phone in PINS["phones"]:
        signed_providers, violations = {}, []
        for mod, sym, _crc, signed in load_tsv(os.path.join(CHECKS, phone, "provides.tsv")):
            if signed == "1":
                signed_providers.setdefault(sym, set()).add(mod)
            elif sym in protected and mod not in allow:
                violations.append(f"{mod} exports protected {sym}")
        unsigned = {r[0] + "/" + r[1] for r in load_tsv(os.path.join(CHECKS, phone, "modules.tsv")) if r[3] == "0"}
        for mod, sym, _crc in load_tsv(os.path.join(CHECKS, phone, "requires.tsv")):
            if mod in unsigned and sym not in kernel and sym in signed_providers and sym not in kmi:
                violations.append(f"{mod} uses {sym} from a signed module but it is not in the KMI list")
        details.append(f"{phone}: {len(violations)} violations")
        if violations:
            ok = False
            details.append("; ".join(sorted(set(violations))[:10]))
    return ok, " | ".join(details) + f" (protected list {len(protected)}, KMI list {len(kmi)})"


@gate("G6", "tracepoint and vendor-hook prototypes used by stock modules unchanged")
def g_hooks(src):
    stock = {r[0]: (r[1], r[2]) for r in load_tsv(os.path.join(CHECKS, "common", "tracepoints_stock.tsv"))}
    new = hooks.declared(os.path.join(src, "common"))
    bad = [h for h, v in stock.items() if new.get(h) != v]
    return not bad and len(stock) > 100, f"{len(stock)} tracepoints/hooks, {len(bad)} changed or missing {bad[:5]}"


def carve_certs(image):
    certs, i = set(), 0
    while True:
        i = image.find(b"\x30\x82", i)
        if i < 0:
            return certs
        n = int.from_bytes(image[i + 2:i + 4], "big")
        if image[i + 4:i + 6] == b"\x30\x82" and 300 < n < 4000:
            der = image[i:i + 4 + n]
            r = subprocess.run(["openssl", "x509", "-inform", "DER", "-noout"], input=der, capture_output=True)
            if r.returncode == 0:
                certs.add(der)
        i += 1


LOADER_SKIPS_PADDING = "if (*p == 0) {"


def walk_cert_list(buf, skip_padding):
    """Mirror crypto/asymmetric_keys/x509_loader.c: (certs the kernel adds, True if all were read)."""
    p, out = 0, []
    while p < len(buf):
        if skip_padding and buf[p] == 0:
            p += 1
            continue
        if len(buf) - p < 4 or buf[p] != 0x30 or buf[p + 1] != 0x82:
            return out, False
        n = ((buf[p + 2] << 8) | buf[p + 3]) + 4
        if n > len(buf) - p:
            return out, False
        out.append(bytes(buf[p:p + n]))
        p += n
    return out, True


def find_cert_list(image, stock_der):
    """system_certificate_list as the kernel sees it: (start, end), checked against the stored size."""
    s = image.find(stock_der)
    if s < 0 or image.find(stock_der, s + 1) >= 0:
        raise ValueError("stock cert not found exactly once in Image")
    end = s + len(stock_der)
    q = (end + 7) & ~7
    size = int.from_bytes(image[q:q + 8], "little")
    start = end - size
    if not (0 <= start < s) or image[start:start + 2] != b"\x30\x82" or start % 8:
        raise ValueError(f"list size {size} after the stock cert does not point at a cert list")
    return start, end


def loaded_certs(src, image):
    """(certs the kernel will load from the Image, whole list read)."""
    want = PINS["stock_cert_der_sha256"]
    loader = read(os.path.join(src, "common", "crypto", "asymmetric_keys", "x509_loader.c"))
    stock_der = next((d for d in carve_certs(image) if sha256(d) == want), None)
    if stock_der is None:
        raise ValueError("stock cert not in Image")
    start, end = find_cert_list(image, stock_der)
    return walk_cert_list(image[start:end], LOADER_SKIPS_PADDING in loader)


@gate("G7", "stock module-signing cert loaded by the kernel (system_dlkm loads)")
def g_cert(src, dist):
    cfg = real_config(dist)
    want = PINS["stock_cert_der_sha256"]
    loaded, complete = loaded_certs(src, read_bytes(os.path.join(dist, "Image")))
    names = [sha256(c) for c in loaded]
    checks = {
        "list read to the end": complete,
        "build cert loaded": len(names) >= 1 and names[0] != want,
        "stock cert loaded": want in names,
        "MODULE_SIG=y": cfg.get("CONFIG_MODULE_SIG") == "y",
        "MODULE_SIG_PROTECT=y": cfg.get("CONFIG_MODULE_SIG_PROTECT") == "y",
        "SYSTEM_TRUSTED_KEYS set": bool(cfg.get("CONFIG_SYSTEM_TRUSTED_KEYS", "").strip('"')),
    }
    return all(checks.values()), f"{len(loaded)} certs loaded; " + ", ".join(f"{k}: {v}" for k, v in checks.items())


@gate("G8", "config is clean upstream plus exactly the approved lines")
def g_config(dist, up):
    upstream, new = load_config(os.path.join(up, "kernel.config")), real_config(dist)
    if len(upstream) < 1000 or "CONFIG_KSU" in upstream:
        raise ValueError("the upstream config is not a clean upstream .config")
    delta, required = PINS["config_delta"], PINS["config_required"]
    diff = {k: new.get(k, "n") for k in set(upstream) | set(new) if upstream.get(k, "n") != new.get(k, "n")}
    unexpected = sorted(f"{k}={v}" for k, v in diff.items() if delta.get(k) != v)
    absent = sorted(f"{k}={v}" for k, v in delta.items() if diff.get(k) != v)
    bad = [f"{k}={new.get(k, 'n')} (want {v})" for k, v in required.items() if new.get(k, "n") != v]
    return not (unexpected or absent or bad), (
        f"{len(diff)} lines differ from upstream, {len(delta)} approved; unapproved {unexpected[:12]}; "
        f"approved but not there {absent[:12]}; wrong required keys {bad[:8]}")


def find_lz4(src, explicit=None):
    for tool in (explicit, shutil.which("lz4"),
                 src and os.path.join(src, "prebuilts/kernel-build-tools/linux-x86/bin/lz4")):
        if tool and os.path.isfile(tool) and os.access(tool, os.X_OK):
            return tool
    raise ValueError("no lz4 tool: not given with --lz4, not in PATH, not in SRC/prebuilts")


@gate("G9", "Image.lz4 decompresses to the gated Image and fits the boot partition")
def g_lz4(src, dist, lz4=None):
    path = os.path.join(dist, "Image.lz4")
    r = subprocess.run([find_lz4(src, lz4), "-dc", path], capture_output=True, check=True)
    packed = read_bytes(path)
    same = r.stdout == read_bytes(os.path.join(dist, "Image"))
    fits = len(packed) <= BOOT_KERNEL_MAX
    return same and packed[:4] == LZ4_LEGACY_MAGIC and fits, (
        f"identical: {same}, legacy magic: {packed[:4].hex()}, {len(packed)} bytes fit: {fits}")


# Settings of anykernel.sh that decide what is written where. Each must be set once, to this.
AK3_SETTINGS = {"do.devicecheck": "1", "BLOCK": "boot", "IS_SLOT_DEVICE": "1", "SLOT_SELECT": "active",
                "PATCH_VBMETA_FLAG": "0"}
AK3_OTHER_WRITES = (r"\b(dd|flash_generic|flash_dtbo|write_boot|dump_boot|reset_ak|blockdev|flash_erase|nandwrite|"
                    r"fastboot|avbctl|lptools_static|snapshotupdater_static|resetprop|setprop|magiskboot)\b|>\s*/dev/(?!null)")


def script_problems(script):
    """What is wrong in an anykernel.sh, independent of the template it came from."""
    code = "\n".join(l for l in script.splitlines() if not l.lstrip().startswith("#"))
    bad = []
    for key, want in AK3_SETTINGS.items():
        got = re.findall(rf"(?<![\w.]){re.escape(key)}=([^;\s]*)", code)
        if got != [want]:
            bad.append(f"{key} is {got}, want {want}")
    checked = " ".join(PINS["stock_firmware"]["vendor_dlkm_incremental"])
    guard = re.search(r'^checked="' + re.escape(checked) + r'";\ncase " \$checked " in\n'
                      r'\s*\*" \$fw "\*\) ui_print [^\n]*;;\n\s*\*\) abort [^\n]*;;\nesac;$', code, re.M)
    flashes = [m.start() for m in re.finditer(r"\bflash_boot\b", code)]
    if not guard:
        bad.append("firmware check with abort not found")
    if len(flashes) != 1 or (guard and flashes[0] < guard.end()):
        bad.append(f"{len(flashes)} flash_boot, want one after the firmware check")
    flash = flashes[0] if flashes else 0
    saved = re.search(r'^cmp -s "\$BOOTIMG" "\$backup" \|\| \{[^}\n]*\babort [^}\n]*\};$', code, re.M)
    if not saved or saved.end() > flash:
        bad.append("the old boot image is not saved and compared before the flash")
    read_back = re.search(r'^if ! written "\$AKHOME/boot-new\.img" 0 \|\| ! written "\$AKHOME/Image\.lz4" 4096; then$', code, re.M)
    if not read_back or read_back.start() < flash:
        bad.append("the flashed image is not read back and compared")
    if re.findall(r'[^|;\n]*>\s*"?\$\{?BLOCK\b[^;\n]*', code) != [' cat "$BOOTIMG" > "$BLOCK"']:
        bad.append("a write to the boot partition that is not the old image going back")
    other = re.search(AK3_OTHER_WRITES, code)
    if other:
        bad.append(f"another write command: {other.group(0)}")
    return bad


@gate("G10", "AnyKernel3 zip contents, and its script is the reviewed one")
def g_ak3(dist, pkg, ak3):
    zips = glob.glob(os.path.join(pkg, "release", "*AnyKernel3*.zip"))
    if len(zips) != 1:
        return False, f"expected one AnyKernel3 zip, found {len(zips)}"
    z = zipfile.ZipFile(zips[0])
    names = set(z.namelist())
    allowed = re.compile(r"^(anykernel\.sh|Image\.lz4|LICENSE|version|META-INF/.*|tools/.*)$")
    extra = sorted(n for n in names if not n.endswith("/") and not allowed.match(n))
    script = z.read("anykernel.sh").decode()
    devices = all(f"={d}\n" in script for p in PINS["phones"].values() for d in p["device_names"])
    same_kernel = z.read("Image.lz4") == read_bytes(os.path.join(dist, "Image.lz4"))
    size_ok = os.path.getsize(zips[0]) < ZIP_MAX
    fits = z.getinfo("Image.lz4").file_size <= BOOT_KERNEL_MAX
    required = {"anykernel.sh", "Image.lz4", "META-INF/com/google/android/update-binary",
                "META-INF/com/google/android/updater-script", "tools/ak3-core.sh", "tools/magiskboot", "tools/busybox"}
    missing = sorted(required - names)
    release = re.fullmatch(PINS["kernel_name"] + "-(" + package.RELEASE_TAG + r")-BakaSU-.*-AnyKernel3\.zip", os.path.basename(zips[0]))
    rendered = bool(release) and script == package.render_script(release.group(1)) and not re.search(r"@[A-Z_]+@", script)
    problems = script_problems(script)
    # script_problems() is a pattern check and cannot see every edit, so the template itself is pinned too.
    pinned = sha256(read_bytes(os.path.join(package.ROOT, "ci", "anykernel", "anykernel.sh")))
    if pinned != PINS["anykernel_template_sha256"]:
        problems.append("anykernel.sh template is not the reviewed one (pins.json anykernel_template_sha256)")
    tools_same = all(z.read(n) == read_bytes(os.path.join(ak3, n))
                     for n in names if n.startswith(("tools/", "META-INF/")) and not n.endswith("/"))
    ok = not extra and not missing and devices and same_kernel and size_ok and fits and rendered and not problems and tools_same
    return ok, (f"extra {extra}, missing {missing}, device names {devices}, kernel identical {same_kernel}, "
                f"under 50 MB {size_ok}, kernel fits boot {fits}, script = template {rendered}, "
                f"script problems {problems}, tools = pinned AnyKernel3 {tools_same}")


def image_config(image):
    """The config embedded in the Image (CONFIG_IKCONFIG): what /proc/config.gz shows."""
    start = image.index(b"IKCFG_ST") + 8
    return gzip.decompress(image[start:image.index(b"IKCFG_ED", start)])


@gate("G11", "/proc/config.gz is the config the kernel was built from")
def g_ikconfig(dist):
    embedded = image_config(read_bytes(os.path.join(dist, "Image")))
    built = read_bytes(os.path.join(dist, "kernel.config"))
    return bool(built) and embedded == built, f"identical: {embedded == built}"


PRIVATE = r"/home/|/Users/|[\w.+-]+@[\w-]+(\.[\w-]+)*\.(com|net|org|in|io)\b|\b\d{15}\b|PARTUUID=[0-9a-fA-F]"


def release_texts(path):
    """(name, text) of every text in one release file: the file, the text members of a zip, a .gz unpacked."""
    name = os.path.basename(path)
    if path.endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            members = [(f"{name}!{m}", z.read(m)) for m in z.namelist() if not m.endswith("/")]
    elif path.endswith(".gz") and not path.endswith(".tar.gz"):
        members = [(name, gzip.decompress(read_bytes(path)))]
    elif path.endswith((".txt", ".json", ".md", ".html", ".xml", ".config", ".map", ".sh")) or name == "SHA256SUMS":
        members = [(name, read_bytes(path))]
    else:
        members = []
    # binaries (the kernel, AnyKernel3's tools) hold NUL bytes; they are not release text
    return [(n, data.decode("utf-8", "replace")) for n, data in members if b"\0" not in data]


@gate("G12", "no private data in release text (zip members and .gz included) or in the Image")
def g_privacy(pkg, dist=None):
    words = []
    host = socket.gethostname().split(".")[0]
    if len(host) >= 4 and host != "localhost":
        words.append(re.escape(host))
    pat = re.compile("|".join([PRIVATE] + [rf"\b{w}\b" for w in words]), re.I)
    bad, seen = [], 0
    for f in sorted(glob.glob(os.path.join(pkg, "*")) + glob.glob(os.path.join(pkg, "release", "*"))):
        for name, text in release_texts(f) if os.path.isfile(f) else []:
            seen += 1
            bad += [f"{name}:{n}" for n, line in enumerate(text.splitlines(), 1) if pat.search(line)]
    if dist:
        image = read_bytes(os.path.join(dist, "Image"))
        if b"/home/" in image:
            bad.append("Image holds a home path")
        if words and re.search(rb"\b(" + words[0].encode() + rb")\b", image, re.I):
            bad.append("Image holds the build host name")
    return bool(seen) and not bad, f"{seen} texts, {len(bad)} hits {bad[:5]}"


PICKED = re.compile(r"^\(cherry picked from commit ([0-9a-f]{40})\)$", re.M)
PREFIX = re.compile(r"^(?:UPSTREAM|BACKPORT|FROMGIT|FROMLIST): ")


def changed_files(repo, a, b):
    return gtext(repo, "diff-tree", "-r", "--no-renames", "--name-only", a, b).split()


def susfs_problems(common, susfs, sha):
    """The SUSFS import must equal its parent plus the pinned SUSFS files and patch, applied again here."""
    with tempfile.TemporaryDirectory() as tmp:
        again = os.path.join(tmp, "again")
        git(tmp, "init", "-q", again)
        # borrow the objects: git clone would copy everything, because a CI checkout is shallow
        for name, target in (("objects", "objects/info/alternates"), ("shallow", "shallow")):
            path = os.path.join(common, gtext(common, "rev-parse", "--git-path", name).strip())
            if name == "objects":
                path = os.path.abspath(path)
                with open(os.path.join(again, ".git", target), "w") as f:
                    f.write(path + "\n")
            elif os.path.exists(path):
                shutil.copy(path, os.path.join(again, ".git", target))
        git(again, "checkout", "-q", "--detach", gtext(common, "rev-parse", f"{sha}~1").strip())
        fuzz = update.apply_susfs(again, susfs, PINS["susfs"]["sha"])
        tree = gtext(again, "write-tree").strip()
    out = [] if tree == gtext(common, "rev-parse", f"{sha}^{{tree}}").strip() else ["SUSFS import is not the pinned SUSFS"]
    return out + ([f"{fuzz} fuzzy hunks"] if fuzz > PINS["susfs"]["fuzzy_hunks"] else [])


@gate("G13", "every commit is accounted for: BakaSU and SUSFS as published, cherry-picks with their real author, "
             "and our own reviewed ones")
def g_history(src, bakasu, susfs, mainline):
    common, kernel = os.path.join(src, "common"), os.path.join(src, "build", "kernel")
    own, me = PINS["own_commits"], "%s <%s>" % update.maintainer(common, "HEAD")
    seen, count, problems = set(), dict(bakasu=0, susfs=0, picked=0, own=0), []
    for sha in gtext(common, "rev-list", "--reverse", f"{PINS['base']['sha']}..HEAD").split():
        subject, author, message = gtext(common, "show", "-s", "--format=%s%x00%an <%ae>%x00%B", sha).split("\0")
        tag = f"{sha[:12]} ({subject})"
        picked = PICKED.findall(message)
        ksu, sus = update.trailer(message, "BakaSU-Commit"), update.trailer(message, "SUSFS-Commit")
        if ksu:
            count["bakasu"] += 1
            here = gtext(common, "ls-tree", "-r", f"{sha}:KernelSU").splitlines()
            if ksu != PINS["bakasu"]["sha"] or here != update.bakasu_files(bakasu, ksu):
                problems.append(f"{tag}: not the pinned BakaSU files")
            if [f for f in changed_files(common, f"{sha}~1", sha) if not f.startswith("KernelSU/")]:
                problems.append(f"{tag}: touches files outside KernelSU/")
            later = [f for f in changed_files(common, sha, "HEAD") if f.startswith("KernelSU/")]
            if later != [update.KBUILD]:
                problems.append(f"BakaSU files changed later: {later}")
        elif sus:
            count["susfs"] += 1
            if sus != PINS["susfs"]["sha"] or author != gtext(susfs, "show", "-s", "--format=%an <%ae>", sus).strip():
                problems.append(f"{tag}: not the pinned SUSFS commit or not its author")
            problems += [f"{tag}: {p}" for p in susfs_problems(common, susfs, sha)]
        elif picked:
            count["picked"] += 1
            # log, not show: this repository holds commits and file lists, not the files
            real = gtext(mainline, "log", "-1", "--format=%s%x00%an <%ae>", picked[-1]).rstrip("\n").split("\0")
            if [PREFIX.sub("", subject), author] != real:
                problems.append(f"{tag} by {author}: upstream says {real}")
            extra = set(changed_files(common, f"{sha}~1", sha)) - set(changed_files(mainline, f"{picked[-1]}~1", picked[-1]))
            extra -= set(PINS["backport_extra_files"].get(subject, []))
            if extra:
                problems.append(f"{tag}: changes files the upstream commit does not: {sorted(extra)[:3]}")
        elif subject in own:
            count["own"] += 1
            seen.add(subject)
            files, by = changed_files(common, f"{sha}~1", sha), own[subject].get("author", me)
            if author != by or files != sorted(own[subject]["files"]):
                problems.append(f"{tag}: author or files are not the reviewed ones: {author}, {files}")
        else:
            problems.append(f"{tag}: unknown commit")
    problems += [f"missing: {s}" for s in sorted(set(own) - seen)]
    if count["bakasu"] != 1 or count["susfs"] != 1:
        problems.append(f"imports: {count}")
    # build/kernel: HEAD minus our patch is the commit below it.
    with tempfile.TemporaryDirectory() as tmp:
        env = {"GIT_INDEX_FILE": os.path.join(tmp, "index")}
        git(kernel, "read-tree", "HEAD", env=env)
        git(kernel, "apply", "--cached", "--reverse", KLEAF_PATCH, env=env)
        left = gtext(kernel, "diff", "--cached", "--no-renames", "--name-only", "HEAD~1", env=env).split()
    dirty = [l for repo in (common, kernel) for l in gtext(repo, "status", "--porcelain").splitlines()]
    return not (problems or left or dirty), (
        f"{count}; problems {problems[:6]}; build/kernel left over {left[:3]}; uncommitted {dirty[:3]}")


@gate("G15", "our changes are in the built kernel, removed ones are not")
def g_built(dist):
    symbols = {plain(n) for _a, n in system_map(dist)}
    want = PINS["image_markers"]
    missing = [s for s in want["symbols"] if s not in symbols]
    present = [s for s in want["absent_symbols"] if s in symbols]
    size = os.path.getsize(os.path.join(dist, "Image"))
    return size > 0 and not missing and not present, (
        f"{len(want['symbols'])} expected symbols, missing {missing}; "
        f"{len(want['absent_symbols'])} unwanted, present {present}")


@gate("G16", "exports equal the clean Google kernel of the same base; Image size is sane")
def g_exports(dist, up):
    google = load_symvers(os.path.join(up, "vmlinux.symvers"), full=True)
    ours = load_symvers(os.path.join(dist, "vmlinux.symvers"), full=True)
    diff = sorted(s for s in set(google) | set(ours) if google.get(s) != ours.get(s))
    unreviewed = [s for s in diff if s not in PINS["export_allow"]]
    a, b = int(read(os.path.join(up, "image-size"))), os.path.getsize(os.path.join(dist, "Image"))
    change = 100 * (b - a) / a
    return len(google) > 1000 and not unreviewed and abs(change) <= PINS["size_tolerance_percent"], (
        f"Google exports {len(google)}, ours {len(ours)}, different {len(diff)}, unreviewed {unreviewed[:10]}; "
        f"Image {a} -> {b} bytes ({change:+.2f} %)")


def module_rows(phone):
    return load_tsv(os.path.join(CHECKS, phone, "modules.tsv"))


@gate("N1", "no stock module exports a name the kernel also exports")
def n_exports(dist):
    kernel = load_symvers(os.path.join(dist, "vmlinux.symvers"))
    dup, total = [], 0
    for phone in PINS["phones"]:
        for mod, sym, _crc, _signed in load_tsv(os.path.join(CHECKS, phone, "provides.tsv")):
            total += 1
            if sym in kernel:
                dup.append(f"{phone}:{mod}:{sym}")
    return bool(kernel) and total > 0 and not dup, f"{total} module exports, {len(dup)} also in the kernel {dup[:8]}"


@gate("N2", "no stock module has the name of a built-in module")
def n_names(dist):
    builtin = {os.path.basename(l.strip()).removesuffix(".ko").replace("-", "_")
               for l in read(os.path.join(dist, "modules.builtin")).splitlines() if l.strip()}
    clash, total = [], 0
    for phone in PINS["phones"]:
        for row in module_rows(phone):
            total += 1
            if row[1].removesuffix(".ko").replace("-", "_") in builtin:
                clash.append(f"{phone}:{row[1]}")
    return bool(builtin) and total > 0 and not clash, f"{total} modules, {len(builtin)} built in, clashes {clash[:8]}"


@gate("N3", "every signed stock module verifies against a certificate the Image loads (server only)")
def n_signatures(src, dist, dirs):
    if not dirs:
        raise ValueError("--modules-dir is required")
    certs, _complete = loaded_certs(src, read_bytes(os.path.join(dist, "Image")))
    files = modfiles.by_hash(dirs)
    details, ok = [], bool(certs)
    with tempfile.TemporaryDirectory() as tmp:
        pem = os.path.join(tmp, "certs.pem")
        with open(pem, "wb") as f:
            for der in certs:  # an entry that is not a certificate cannot verify anything
                f.write(subprocess.run(["openssl", "x509", "-inform", "DER"], input=der, capture_output=True).stdout)
        for phone in PINS["phones"]:
            signed = [r for r in module_rows(phone) if r[3] == "1"]
            missing, bad = [], []
            for row in signed:
                data = files.get(row[2])
                if data is None:
                    missing.append(row[1])
                    continue
                content, sig = modfiles.split_signature(data)
                for name, blob in (("content", content), ("sig", sig)):
                    with open(os.path.join(tmp, name), "wb") as f:
                        f.write(blob)
                r = subprocess.run(["openssl", "cms", "-verify", "-binary", "-inform", "DER",
                                    "-in", os.path.join(tmp, "sig"), "-content", os.path.join(tmp, "content"),
                                    "-nointern", "-certfile", pem, "-noverify", "-out", os.devnull],
                                   capture_output=True)
                if r.returncode:
                    bad.append(row[1])
            ok = ok and bool(signed) and not missing and not bad
            details.append(f"{phone}: {len(signed)} signed, not found {missing[:3]}, failed {bad[:3]}")
    return ok, " | ".join(details)


@gate("N4", "ThinLTO kept every name that is looked up at run time")
def n_lookups(dist):
    want = {l.strip() for l in read(os.path.join(CHECKS, "common", "lookup_names.txt")).splitlines()
            if l.strip() and not l.startswith("#")}
    want |= {"write_op", "security_hook_heads", "kallsyms_on_each_match_symbol"}
    names = [n for _a, n in system_map(dist)]
    have = {plain(n) for n in names}
    missing = sorted(want - have)
    numbered = sorted(n for n in names if re.match(r"write_op\.\d+", n))
    return not missing and not numbered and len(want) > 3, (
        f"{len(want)} names, missing {missing[:8]}; numbered write_op {numbered}")


@gate("N5", "struct layouts equal the clean Google kernel of the same base")
def n_layout(dist, up):
    old = btf.load_table(os.path.join(up, "btf.tsv"))
    new = btf.of_vmlinux(os.path.join(dist, "vmlinux"))
    # a reviewed change is allowed only to the exact layout that was reviewed
    allow = {k for k, v in PINS["layout_allow"].items() if new.get(k) == v}
    changed = sorted(k for k in set(old) & set(new) if old[k] != new[k] and k not in allow)
    gone = sorted(set(old) - set(new))
    with open(os.path.join(dist, "btf-diff.txt"), "w") as f:
        f.writelines(f"changed\t{k}\t{old[k]}\t{new[k]}\n" for k in sorted(set(old) & set(new)) if old[k] != new[k])
        f.writelines(f"gone\t{k}\n" for k in gone)
        f.writelines(f"new\t{k}\n" for k in sorted(set(new) - set(old)))
    return len(old) > 0 and not changed and not gone, (
        f"{len(old)} Google types, {len(changed)} changed {changed[:8]}, {len(gone)} gone {gone[:8]}, "
        f"{len(set(new) - set(old))} new, reviewed {sorted(allow)}")


def calls_to(image, symbols, target):
    """Addresses of the b/bl instructions in kernel text and init text that reach `target`."""
    base, out = symbols["_text"], []
    for start, end in (("_stext", "_etext"), ("_sinittext", "_einittext")):
        for off in range(symbols[start] - base, min(symbols[end] - base, len(image) - 3), 4):
            word = struct.unpack_from("<I", image, off)[0]
            if word & 0x7c000000 == 0x14000000:
                imm = word & 0x3ffffff
                if imm & 0x2000000:
                    imm -= 0x4000000
                if base + off + 4 * imm == symbols[target]:
                    out.append(base + off)
    return out


@gate("N6", "no new built-in blkcg policy (the kernel has few slots and vendor modules need them)")
def n_blkcg(dist):
    symbols = {}
    for address, name in system_map(dist):
        symbols.setdefault(name, address)
    calls = calls_to(read_bytes(os.path.join(dist, "Image")), symbols, "blkcg_policy_register")
    want = PINS["blkcg_policy_register_calls"]
    return len(calls) == want, f"{len(calls)} calls of blkcg_policy_register, expected {want}"


@gate("N7", "every SUSFS option on, logging off, zygote-crash fix present")
def n_susfs(src, dist):
    kconfig = read(os.path.join(src, "common/KernelSU/kernel/Kconfig"))
    options = {"CONFIG_" + n for n in re.findall(r"^config (KSU_SUSFS\w*)", kconfig, re.M)}
    cfg = real_config(dist)
    off = {"CONFIG_KSU_SUSFS_ENABLE_LOG"}
    wrong = sorted(k for k in options - off if cfg.get(k) != "y")
    wrong += sorted(k for k in off if cfg.get(k, "n") != "n")
    wrong += [k for k in ("CONFIG_KSU", "CONFIG_KSU_MULTI_MANAGER_SUPPORT") if cfg.get(k) != "y"]
    source = read(os.path.join(src, "common/fs/susfs.c"))
    body = re.search(r"^bool susfs_is_sus_type_rcu\(.*?^}", source, re.M | re.S)
    fix = bool(body) and "entry->type_value == type_value" in body.group(0)
    return len(options) >= 10 and not wrong and fix, (
        f"{len(options)} SUSFS options in Kconfig, wrong {wrong}; sus_type compared by value: {fix}")


@gate("N8", "emulator boot: signed modules load, BBR default, bic refused, clean log (not a phone boot)")
def n_qemu(dist, log):
    if not log:
        raise ValueError("--qemu-log is required")
    text = read(log)
    values = {}
    for line in text.splitlines():
        m = re.search(r"\b(T_\w+) ?(.*)$", line.strip())
        if m:
            values[m.group(1)] = m.group(2).strip()
    loaded = re.fullmatch(r"loaded (\d+) of (\d+)", values.get("T_MODULES", ""))
    checks = {
        "log is for this Image": values.get("T_IMAGE_SHA") == sha256(read_bytes(os.path.join(dist, "Image"))),
        # init ending after T_END panics on machines where poweroff does nothing; only earlier panics count
        "finished": "T_END" in values and "Kernel panic" not in text.split("T_END", 1)[0],
        "modules": bool(loaded) and loaded.group(1) == loaded.group(2) and int(loaded.group(1)) > 50,
        "unsigned": values.get("T_UNSIGNED_COUNT") == "0",
        "dmesg clean": values.get("T_DMESG_BAD") == "0",
        "root driver": values.get("T_KSU", "").startswith("ok"),
        "default is bbr": values.get("T_TCP_DEFAULT") == "bbr",
        "available": sorted(values.get("T_TCP_AVAIL", "").split()) == ["bbr", "cubic", "reno"],
        "bic refused": re.fullmatch(r"rc=[1-9]\d* now=bbr", values.get("T_TCP_BIC", "")) is not None,
        "cubic selectable": values.get("T_TCP_CUBIC") == "rc=0 now=cubic",
        "lazy RCU": values.get("T_RCU_LAZY") == "Y",
        "suspend freezer": values.get("T_FREEZER") == "20 of 20",
        "ThinLTO": "CONFIG_LTO_CLANG_THIN=y" in values.get("T_CFG", ""),
    }
    return all(checks.values()), (f"{values.get('T_MODULES')}; " + ", ".join(f"{k}: {v}" for k, v in checks.items()))


def main():
    ap = argparse.ArgumentParser(description="release gates")
    for k in ("src", "dist", "pkg", "ak3", "upstream", "bakasu", "susfs", "mainline", "qemu-log", "lz4", "report",
              "only"):
        ap.add_argument("--" + k)
    ap.add_argument("--modules-dir", action="append", default=[])
    ap.add_argument("--mode", choices=["ci", "server"], default="server")
    a = ap.parse_args()
    if not a.dist:
        ap.error("--dist is required")

    def need(value, flag):
        if not value:
            raise SystemExit(f"{flag} is required for the selected gates")
        return value

    calls = {
        "G1": lambda: g_source(need(a.src, "--src")),
        "G2": lambda: g_toolchain(need(a.src, "--src")),
        "G3": lambda: g_version(need(a.src, "--src"), a.dist),
        "G4": lambda: g_modules(a.dist),
        "G5": lambda: g_protected(need(a.src, "--src"), a.dist),
        "G6": lambda: g_hooks(need(a.src, "--src")),
        "G7": lambda: g_cert(need(a.src, "--src"), a.dist),
        "G8": lambda: g_config(a.dist, need(a.upstream, "--upstream")),
        "G9": lambda: g_lz4(a.src, a.dist, a.lz4),
        "G10": lambda: g_ak3(a.dist, need(a.pkg, "--pkg"), need(a.ak3, "--ak3")),
        "G11": lambda: g_ikconfig(a.dist),
        "G12": lambda: g_privacy(need(a.pkg, "--pkg"), a.dist),
        "G13": lambda: g_history(need(a.src, "--src"), need(a.bakasu, "--bakasu"), need(a.susfs, "--susfs"),
                                 need(a.mainline, "--mainline")),
        "G15": lambda: g_built(a.dist),
        "G16": lambda: g_exports(a.dist, need(a.upstream, "--upstream")),
        "N1": lambda: n_exports(a.dist),
        "N2": lambda: n_names(a.dist),
        "N3": lambda: n_signatures(need(a.src, "--src"), a.dist, a.modules_dir),
        "N4": lambda: n_lookups(a.dist),
        "N5": lambda: n_layout(a.dist, need(a.upstream, "--upstream")),
        "N6": lambda: n_blkcg(a.dist),
        "N7": lambda: n_susfs(need(a.src, "--src"), a.dist),
        "N8": lambda: n_qemu(a.dist, a.qemu_log),
    }
    only = a.only.split(",") if a.only else list(calls)
    unknown = sorted(set(only) - set(calls))
    if unknown:
        raise SystemExit(f"unknown gates {unknown}")
    skipped = []
    for gid in calls:
        if gid not in only:
            continue
        if a.mode == "ci" and gid in SERVER_ONLY:
            skipped.append(gid)
            print(f"{gid} SKIP server only")
            continue
        calls[gid]()
    failed = [r["id"] for r in RESULTS if not r["ok"]]
    if a.report:
        with open(a.report, "w") as f:
            json.dump(dict(mode=a.mode, only=a.only, skipped=skipped, results=RESULTS), f, indent=1)
    if failed:
        print(f"FAILED: {failed}")
    else:
        scope = "ALL GATES PASSED" if not (skipped or a.only) else f"{len(RESULTS)} SELECTED GATES PASSED"
        print(scope + (f" (skipped, server only: {skipped})" if skipped else ""))
    sys.exit(1 if failed or not RESULTS else 0)


if __name__ == "__main__":
    main()
