#!/usr/bin/env python3
"""Layout of every named struct and union in a kernel's BTF, for gate N5.

usage: btf.py VMLINUX > ci/checks/common/btf_baseline.tsv
One line per type: name, sizes, hash of (size, member names, bit offsets, bit widths).
Anonymous members are flattened. Python standard library only.
"""
import hashlib
import struct
import sys


def elf_section(data, name):
    """The bytes of one section of a 64-bit little-endian ELF file."""
    if data[:4] != b"\x7fELF":
        raise ValueError("not an ELF file")
    shoff = struct.unpack_from("<Q", data, 0x28)[0]
    size, count, strndx = struct.unpack_from("<HHH", data, 0x3a)
    heads = [struct.unpack_from("<IIQQQQIIQQ", data, shoff + i * size) for i in range(count)]
    names = heads[strndx][4]
    for h in heads:
        start = names + h[0]
        if data[start:data.index(b"\0", start)].decode() == name:
            return data[h[4]:h[4] + h[5]]
    raise ValueError(f"no {name} section")


def layouts(b):
    """{"struct x": "sizes hash"} of a raw .BTF section."""
    magic, _ver, _flags, hlen, toff, tlen, soff, slen = struct.unpack_from("<HBBIIIII", b, 0)
    if magic != 0xEB9F:
        raise ValueError("bad BTF magic")
    strs = b[hlen + soff:hlen + soff + slen]

    def name(o):
        return strs[o:strs.index(b"\0", o)].decode()

    types, p = [None], hlen + toff
    while p < hlen + toff + tlen:
        noff, info, st = struct.unpack_from("<III", b, p)
        p += 12
        kind, vlen, kflag = (info >> 24) & 0x1f, info & 0xffff, info >> 31
        members = []
        if kind in (4, 5):
            members = [struct.unpack_from("<III", b, p + 12 * i) for i in range(vlen)]
        # bytes that follow the common part, by BTF kind
        extra = {1: 4, 3: 12, 4: 12 * vlen, 5: 12 * vlen, 6: 8 * vlen, 13: 8 * vlen, 14: 4,
                 15: 12 * vlen, 17: 4, 19: 12 * vlen}.get(kind, 0)
        p += extra
        types.append((kind, noff, st, kflag, members))

    def flat(i, base, depth):
        out = []
        _k, _n, _st, kflag, members = types[i]
        for mname, mtype, off in members:
            bit = base + (off & 0xffffff if kflag else off)
            width = off >> 24 if kflag else 0
            t = mtype
            while types[t] and types[t][0] in (8, 9, 10, 11, 18):  # typedef, const, volatile, ...
                t = types[t][2]
            if not name(mname) and types[t] and types[t][0] in (4, 5) and depth < 8:
                out += flat(t, bit, depth + 1)
            else:
                out.append((name(mname), bit, width))
        return out

    seen = {}
    for i, t in enumerate(types):
        if t and t[0] in (4, 5) and name(t[1]):
            key = ("struct " if t[0] == 4 else "union ") + name(t[1])
            seen.setdefault(key, set()).add((t[2], tuple(flat(i, 0, 0))))
    return {k: "%s %s" % (",".join(str(s) for s in sorted({x[0] for x in v})),
                          hashlib.sha256(repr(sorted(v)).encode()).hexdigest()[:16])
            for k, v in seen.items()}


def of_vmlinux(path):
    with open(path, "rb") as f:
        return layouts(elf_section(f.read(), ".BTF"))


def load_table(path):
    with open(path) as f:
        return dict(line.rstrip("\n").split("\t") for line in f if line.strip() and not line.startswith("#"))


if __name__ == "__main__":
    for key, value in sorted(of_vmlinux(sys.argv[1]).items()):
        print(f"{key}\t{value}")
