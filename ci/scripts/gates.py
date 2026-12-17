#!/usr/bin/env python3
"""Release gates. Every gate must pass or nothing is released.

usage: gates.py --src SRC --dist DIST --pkg PKG --tag TAG --tag-sha SHA --report OUT.json

SRC  = repo workspace (common/, build/ ...)  DIST = Kleaf dist dir
PKG  = package dir: release/ (the assets)
Data in ci/checks (derived from the stock firmware of both phones) and ci/pins.json.
"""
import argparse
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
CHECKS = os.path.join(ROOT, "ci", "checks")
sys.path.insert(0, HERE)
import hooks  # noqa: E402

PINS = json.load(open(os.path.join(ROOT, "ci", "pins.json")))
RESULTS = []
LZ4_LEGACY_MAGIC = bytes.fromhex("02214c18")
# Boot partition is 64 MiB; header page, GKI signature block and AVB data need room too.
BOOT_KERNEL_MAX = 64 * 1024 * 1024 - 4096 - 16384 - 1024 * 1024


def gate(gid, name):
    def wrap(fn):
        def run(*a):
            try:
                ok, detail = fn(*a)
            except Exception as e:  # a crash in a gate is a failure
                ok, detail = False, f"error: {e!r}"
            RESULTS.append(dict(id=gid, name=name, ok=bool(ok), detail=detail))
            print(f"{gid} {'PASS' if ok else 'FAIL'} {name}: {detail}")
        return run
    return wrap


def read(path):
    return open(path, encoding="utf-8", errors="replace").read()


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def kv_file(path):
    out = {}
    for line in read(path).splitlines():
        m = re.match(r"^([A-Z_0-9]+)=(.*)$", line.strip())
        if m:
            out[m.group(1)] = m.group(2).strip().strip('"')
    return out


def image_config(dist):
    """The config embedded in the built Image (CONFIG_IKCONFIG), i.e. what ships."""
    import gzip
    data = open(os.path.join(dist, "Image"), "rb").read()
    start = data.index(b"IKCFG_ST") + 8
    end = data.index(b"IKCFG_ED", start)
    text = gzip.decompress(data[start:end]).decode()
    path = os.path.join(dist, "config-from-image.txt")
    open(path, "w").write(text)
    return path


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


def load_symvers(path, full=False):
    tab = {}
    for line in read(path).splitlines():
        p = line.split("\t")
        if len(p) >= 4:
            ns = p[4] if len(p) > 4 else ""
            tab[p[1]] = (int(p[0], 16), p[3], ns) if full else int(p[0], 16)
    return tab


def load_tsv(path):
    rows = []
    for line in read(path).splitlines():
        if line and not line.startswith("#"):
            rows.append(line.split("\t"))
    return rows


def symbol_list(path):
    syms = set()
    for line in read(path).splitlines():
        s = line.strip()
        if s and not s.startswith("#") and not s.startswith("["):
            syms.add(s)
    return syms


@gate("G1", "source pin")
def g_source(src, tag, tag_sha):
    m = re.fullmatch(PINS["tag_regex"], tag)
    if not m:
        return False, f"tag {tag!r} does not match {PINS['tag_regex']}"
    sub = int(m.group(1))
    mk = read(os.path.join(src, "common/Makefile"))
    ver = [re.search(rf"^{k} = (\d+)$", mk, re.M).group(1) for k in ("VERSION", "PATCHLEVEL", "SUBLEVEL")]
    if ver != ["6", "1", str(sub)]:
        return False, f"Makefile is {'.'.join(ver)}, tag says 6.1.{sub}"
    cc = kv_file(os.path.join(src, "common/build.config.common"))
    consts = kv_file(os.path.join(src, "common/build.config.constants"))
    if cc.get("KMI_GENERATION") != PINS["kmi_generation"]:
        return False, f"KMI_GENERATION {cc.get('KMI_GENERATION')} != {PINS['kmi_generation']}"
    if consts.get("BRANCH") != PINS["branch"]:
        return False, f"BRANCH {consts.get('BRANCH')} != {PINS['branch']}"
    parent = subprocess.run(["git", "-C", os.path.join(src, "common"), "rev-parse", "HEAD~1"],
                            capture_output=True, text=True, check=True).stdout.strip()
    if parent != tag_sha:
        return False, f"our patch commit sits on {parent}, not on the tag {tag_sha}"
    return True, f"6.1.{sub}, KMI {cc['KMI_GENERATION']}, {consts['BRANCH']}, base {tag_sha[:12]}"


@gate("G2", "toolchain pin")
def g_toolchain(src):
    consts = kv_file(os.path.join(src, "common/build.config.constants"))
    want = PINS["clang_version"]
    return consts.get("CLANG_VERSION") == want, f"CLANG_VERSION {consts.get('CLANG_VERSION')} (pinned {want})"


@gate("G3", "release string and vermagic")
def g_version(dist, tag):
    sub = re.fullmatch(PINS["tag_regex"], tag).group(1)
    image = open(os.path.join(dist, "Image"), "rb").read()
    m = re.search(rb"Linux version (\S+) ", image)
    if not m:
        return False, "no Linux version string in Image"
    rel = m.group(1).decode()
    if not re.fullmatch(rf"6\.1\.{sub}-android14-{PINS['kmi_generation']}-g[0-9a-f]{{12}}(-ab\d+)?", rel):
        return False, f"unexpected release string {rel}"
    stock_flags = {r[4] for r in load_tsv(os.path.join(CHECKS, "x6870", "modules.tsv"))}
    flags = set()
    sys.path.insert(0, HERE)
    from kocheck import parse_ko
    for ko in sorted(glob.glob(os.path.join(dist, "*.ko")))[:20]:
        flags.add(" ".join(parse_ko(ko)["vermagic"].split()[1:]))
    if not flags or flags != stock_flags:
        return False, f"vermagic flags {flags} != stock {stock_flags}"
    return True, f"{rel}; vermagic flags '{flags.pop()}'"


@gate("G4", "every stock module of both phones resolves (symbol, CRC, export type, namespace)")
def g_modules(dist):
    kernel = load_symvers(os.path.join(dist, "vmlinux.symvers"))
    kfull = load_symvers(os.path.join(dist, "vmlinux.symvers"), full=True)
    stock = load_symvers(os.path.join(CHECKS, "common", "stock_vmlinux.symvers"), full=True)
    details = []
    ok = True
    for phone in PINS["phones"]:
        provides = {}
        for mod, sym, crc, _signed in load_tsv(os.path.join(CHECKS, phone, "provides.tsv")):
            provides.setdefault(sym, set()).add(int(crc, 16))
        bad = []
        refs = 0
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
    details, ok = [], True
    for phone in PINS["phones"]:
        signed_providers = {}
        violations = []
        for mod, sym, crc, signed in load_tsv(os.path.join(CHECKS, phone, "provides.tsv")):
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
    certs = set()
    i = 0
    while True:
        i = image.find(b"\x30\x82", i)
        if i < 0:
            break
        n = int.from_bytes(image[i + 2:i + 4], "big")
        if image[i + 4:i + 6] == b"\x30\x82" and 300 < n < 4000:
            der = image[i:i + 4 + n]
            r = subprocess.run(["openssl", "x509", "-inform", "DER", "-noout"], input=der, capture_output=True)
            if r.returncode == 0:
                certs.add(der)
        i += 1
    return certs


LOADER_SKIPS_PADDING = "if (*p == 0) {"


def walk_cert_list(buf, skip_padding):
    """Mirror crypto/asymmetric_keys/x509_loader.c x509_load_certificate_list().

    Returns (certs the kernel adds, True if the whole list was read).
    Without the padding patch the kernel stops at the first byte that is not
    the start of a cert ("Problem parsing in-kernel X.509 certificate list").
    """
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
    """Locate system_certificate_list as the kernel sees it.

    Layout (certs/system_certificates.S): build cert, .balign 8, the
    CONFIG_SYSTEM_TRUSTED_KEYS certs, then (8-aligned) the 64-bit list size.
    Returns (start, end) of the list, checked against that stored size.
    """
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


@gate("G7", "stock module-signing cert loaded by the kernel (system_dlkm loads)")
def g_cert(src, dist):
    image = open(os.path.join(dist, "Image"), "rb").read()
    cfg = load_config(image_config(dist))
    want = PINS["stock_cert_der_sha256"]
    loader = read(os.path.join(src, "common", "crypto", "asymmetric_keys", "x509_loader.c"))
    skip = LOADER_SKIPS_PADDING in loader
    stock_der = None
    for der in carve_certs(image):
        if hashlib.sha256(der).hexdigest() == want:
            stock_der = der
    if stock_der is None:
        return False, "stock cert not in Image"
    start, end = find_cert_list(image, stock_der)
    loaded, complete = walk_cert_list(image[start:end], skip)
    names = [hashlib.sha256(c).hexdigest() for c in loaded]
    checks = {
        "list read to the end": complete,
        "build cert loaded": len(loaded) >= 1 and names[0] != want,
        "stock cert loaded": want in names,
        "MODULE_SIG=y": cfg.get("CONFIG_MODULE_SIG") == "y",
        "MODULE_SIG_PROTECT=y": cfg.get("CONFIG_MODULE_SIG_PROTECT") == "y",
        "SYSTEM_TRUSTED_KEYS set": bool(cfg.get("CONFIG_SYSTEM_TRUSTED_KEYS", "").strip('"')),
    }
    detail = (f"cert list {start:#x}..{end:#x} ({end - start} B), loader skips padding: {skip}, "
              f"{len(loaded)} certs loaded; " + ", ".join(f"{k}: {v}" for k, v in checks.items()))
    return all(checks.values()), detail


@gate("G8", "kernel config vs stock (ThinLTO, KernelSU-Next and SUSFS are the intended changes)")
def g_config(dist):
    stock = load_config(os.path.join(CHECKS, "common", "stock_config.txt"))
    new = load_config(image_config(dist))
    expect = PINS["config_expect"]
    must = [k for k in PINS["config_must_equal"] if k not in expect]
    bad = [f"{k}: stock {stock.get(k, 'n')} new {new.get(k, 'n')}" for k in must if stock.get(k, "n") != new.get(k, "n")]
    bad += [f"{k}: want {v} new {new.get(k, 'n')}" for k, v in expect.items() if new.get(k, "n") != v]
    ignore = set(PINS["config_ignore"])
    diff = sorted(k for k in set(stock) | set(new)
                  if k not in ignore and stock.get(k, "n") != new.get(k, "n"))
    json.dump({k: [stock.get(k, "n"), new.get(k, "n")] for k in diff},
              open(os.path.join(dist, "config-diff-vs-stock.json"), "w"), indent=1)
    # Any other difference from stock must be a known one (config_known_diff). KernelSU-Next and
    # SUSFS options (CONFIG_KSU*) follow upstream defaults: listed, never failing.
    known = PINS["config_known_diff"]
    unknown = [f"{k}: stock {stock.get(k, 'n')} new {new.get(k, 'n')}" for k in diff
               if not k.startswith("CONFIG_KSU") and k not in expect and known.get(k) != new.get(k, "n")]
    gone = [k for k in known if k not in expect and stock.get(k, "n") == new.get(k, "n")]
    ksu = [f"{k}={new.get(k, 'n')}" for k in diff if k.startswith("CONFIG_KSU")]
    return not bad and not unknown, (
        f"{len(must)} must-equal keys, {len(expect)} expected keys, {len(bad)} wrong {bad[:5]}; "
        f"{len(unknown)} new config changes (add to config_known_diff after review): {unknown[:20]}; "
        f"known changes now back to stock: {gone}; KernelSU-Next/SUSFS options: {' '.join(ksu)}")


@gate("G9", "Image.lz4 decompresses to the gated Image")
def g_lz4(src, dist):
    import shutil
    tool = shutil.which("lz4") or os.path.join(src, "prebuilts/kernel-build-tools/linux-x86/bin/lz4")
    r = subprocess.run([tool, "-dc", os.path.join(dist, "Image.lz4")], capture_output=True, check=True)
    same = hashlib.sha256(r.stdout).hexdigest() == sha256(os.path.join(dist, "Image"))
    head = open(os.path.join(dist, "Image.lz4"), "rb").read(4)
    return same and head == LZ4_LEGACY_MAGIC, f"identical: {same}, legacy magic: {head.hex()}"


@gate("G10", "AnyKernel3 zip contents")
def g_ak3(dist, pkg, ak3):
    zips = glob.glob(os.path.join(pkg, "release", "*AnyKernel3*.zip"))
    if len(zips) != 1:
        return False, f"expected one AnyKernel3 zip, found {len(zips)}"
    z = zipfile.ZipFile(zips[0])
    names = set(z.namelist())
    allowed = re.compile(r"^(anykernel\.sh|Image\.lz4|LICENSE|README\.md|version|META-INF/.*|tools/.*)$")
    extra = sorted(n for n in names if not n.endswith("/") and not allowed.match(n))
    script = z.read("anykernel.sh").decode()
    devices = all(f"={d}" in script for p in PINS["phones"].values() for d in p["device_names"])
    same_kernel = hashlib.sha256(z.read("Image.lz4")).hexdigest() == sha256(os.path.join(dist, "Image.lz4"))
    size_ok = os.path.getsize(zips[0]) < 50 * 1024 * 1024
    fits = z.getinfo("Image.lz4").file_size <= BOOT_KERNEL_MAX
    required = {"anykernel.sh", "Image.lz4", "META-INF/com/google/android/update-binary",
                "META-INF/com/google/android/updater-script", "tools/ak3-core.sh", "tools/magiskboot", "tools/busybox"}
    missing = sorted(required - names)
    substituted = not re.search(r"@[A-Z_]+@", script) and all(
        f" {v} " in f" {script} " or v in script for v in PINS["stock_firmware"]["vendor_dlkm_incremental"])
    tools_same = all(z.read(n) == open(os.path.join(ak3, n), "rb").read()
                     for n in names if n.startswith(("tools/", "META-INF/")) and not n.endswith("/"))
    ok = not extra and not missing and devices and same_kernel and size_ok and fits and substituted and tools_same
    return ok, (f"extra {extra}, missing {missing}, device names {devices}, kernel identical {same_kernel}, "
                f"under 50 MB {size_ok}, kernel fits boot {fits}, string substituted {substituted}, tools = pinned AnyKernel3 {tools_same}")


@gate("G11", "KernelSU-Next and SUSFS are in the kernel, trusting only our manager")
def g_ksu(dist):
    img = open(os.path.join(dist, "Image"), "rb").read()
    k = PINS["kernelsu_next"]
    ours = f"{k['manager_cert_size']}:{k['manager_cert_sha256']}".encode()
    found = set(re.findall(rb"0x[0-9a-f]{1,4}:[0-9a-f]{64}", img))
    tag = os.environ.get("KSU_TAG", "")
    susfs = os.environ.get("SUSFS_VERSION", "")
    checks = {
        "our manager cert trusted": ours in found,
        "no other manager cert": found <= {ours},
        f"KernelSU-Next {tag}": bool(re.fullmatch(r"v\d+\.\d+\.\d+", tag)) and b"\0" + tag.encode() + b"\0" in img,
        f"SUSFS {susfs}": bool(re.fullmatch(r"v\d+\.\d+\.\d+", susfs)) and b"\0" + susfs.encode() + b"\0" in img,
    }
    return all(checks.values()), ", ".join(f"{n}: {v}" for n, v in checks.items())


@gate("G12", "no private data in release text")
def g_privacy(rel):
    bad = []
    pat = re.compile(r"/home/|/Users/|@[\w.-]+\.(com|net|org)|\b\d{15}\b")
    for f in sorted(glob.glob(os.path.join(rel, "*"))):
        if not f.endswith((".txt", ".json", ".md", ".html", ".xml")):
            continue
        for n, line in enumerate(read(f).splitlines(), 1):
            if pat.search(line) and "noreply.github.com" not in line:
                bad.append(f"{os.path.basename(f)}:{n}")
    return not bad, f"{len(bad)} hits {bad[:5]}"


def main():
    if sys.argv[1:2] == ["--privacy-only"]:
        g_privacy(sys.argv[2])
        sys.exit(0 if RESULTS[-1]["ok"] else 1)
    if sys.argv[1:2] == ["--ksu-only"]:  # re-check a released kernel in a clean job: DIR holds Image
        g_ksu(sys.argv[2])
        sys.exit(0 if RESULTS[-1]["ok"] else 1)
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--dist", required=True)
    ap.add_argument("--pkg", required=True)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--tag-sha", required=True)
    ap.add_argument("--report", required=True)
    ap.add_argument("--ak3", required=True)
    a = ap.parse_args()
    g_source(a.src, a.tag, a.tag_sha)
    g_toolchain(a.src)
    g_version(a.dist, a.tag)
    g_modules(a.dist)
    g_protected(a.src, a.dist)
    g_hooks(a.src)
    g_cert(a.src, a.dist)
    g_config(a.dist)
    g_lz4(a.src, a.dist)
    g_ak3(a.dist, a.pkg, a.ak3)
    g_ksu(a.dist)
    g_privacy(os.path.join(a.pkg, "release"))
    json.dump(dict(tag=a.tag, results=RESULTS), open(a.report, "w"), indent=1)
    failed = [r["id"] for r in RESULTS if not r["ok"]]
    print("ALL GATES PASSED" if not failed else f"FAILED: {failed}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
