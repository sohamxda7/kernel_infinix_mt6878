#!/usr/bin/env python3
"""Print the APK v2 signer certificate as the kernel sees it: "0x<size>:<sha256>".

KernelSU-Next accepts a manager only if the first certificate of the first v2 signer
matches a pair in its list, the certificate is at most 1024 bytes, and the APK signing
block holds no block but v2 and padding (v3/v3.1 => rejected). This checks the same.
usage: ksu_sig.py APK
"""
import hashlib
import struct
import sys

V2, PADDING = 0x7109871A, 0x42726577


def lp(b, o):
    n = struct.unpack("<I", b[o:o + 4])[0]
    return o + 4, o + 4 + n


def signer_cert(apk):
    d = open(apk, "rb").read()
    eocd = d.rfind(b"PK\x05\x06")
    if eocd < 0:
        raise SystemExit("not a zip")
    cd = struct.unpack("<I", d[eocd + 16:eocd + 20])[0]
    if d[cd - 16:cd] != b"APK Sig Block 42":
        raise SystemExit("no APK signing block")
    size = struct.unpack("<Q", d[cd - 24:cd - 16])[0]
    pairs = d[cd - size:cd - 24]
    p, ids, cert = 0, [], None
    while p < len(pairs):
        n = struct.unpack("<Q", pairs[p:p + 8])[0]
        pid = struct.unpack("<I", pairs[p + 8:p + 12])[0]
        ids.append(pid)
        if pid == V2:
            v = pairs[p + 12:p + 8 + n]
            s, _ = lp(v, 0)          # signers
            s, _ = lp(v, s)          # first signer
            sd, _ = lp(v, s)         # signed data
            _, dge = lp(v, sd)       # digests
            c, _ = lp(v, dge)        # certificates
            cs, ce = lp(v, c)        # first certificate
            cert = v[cs:ce]
        p += 8 + n
    if ids.count(V2) != 1 or set(ids) - {V2, PADDING}:
        raise SystemExit(f"kernel would reject: signing block ids {[hex(i) for i in ids]}")
    if not cert or len(cert) > 1024:
        raise SystemExit("certificate missing or over 1024 bytes")
    return cert


if __name__ == "__main__":
    c = signer_cert(sys.argv[1])
    print(f"0x{len(c):x}:{hashlib.sha256(c).hexdigest()}")
