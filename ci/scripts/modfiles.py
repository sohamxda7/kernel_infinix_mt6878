#!/usr/bin/env python3
"""Read stock module files (server only: the module files are not in this repository)."""
import hashlib
import os
import re
import struct

SIG_MARKER = b"~Module signature appended~\n"


def walk(dirs):
    """(path, bytes) of every .ko below the given directories."""
    for d in dirs:
        for base, subdirs, files in os.walk(d):
            subdirs.sort()
            for f in sorted(files):
                if f.endswith(".ko"):
                    path = os.path.join(base, f)
                    with open(path, "rb") as h:
                        yield path, h.read()


def by_hash(dirs):
    return {hashlib.sha256(data).hexdigest(): data for _p, data in walk(dirs)}


def split_signature(data):
    """(content, PKCS#7 DER) of a signed module."""
    if not data.endswith(SIG_MARKER):
        raise ValueError("not signed")
    body = data[:-len(SIG_MARKER)]
    length = struct.unpack(">I", body[-4:])[0]
    body = body[:-12]  # struct module_signature
    if not 0 < length < len(body):
        raise ValueError("bad signature length")
    return body[:-length], body[-length:]


def undefined_symbols(data):
    return _symbols(data)[1]


def _sections(data):
    shoff = struct.unpack_from("<Q", data, 0x28)[0]
    size, count = struct.unpack_from("<HH", data, 0x3a)
    return [struct.unpack_from("<IIQQQQIIQQ", data, shoff + i * size) for i in range(count)]


def _symbols(data):
    sections = _sections(data)
    table = next(s for s in sections if s[1] == 2)  # SHT_SYMTAB
    strtab = sections[table[6]]
    syms = [struct.unpack_from("<IBBHQQ", data, o) for o in range(table[4], table[4] + table[5], 24)]
    und = set()
    for s in syms:
        if s[0] and s[3] == 0:
            start = strtab[4] + s[0]
            und.add(data[start:data.index(b"\0", start)].decode("latin1"))
    return syms, und


def referenced_strings(data):
    """Identifier-like string literals that the code or data of a module points at."""
    sections = _sections(data)
    syms = _symbols(data)[0]
    out = set()
    for s in sections:
        if s[1] != 4:  # SHT_RELA
            continue
        for o in range(s[4], s[4] + s[5], 24):
            _off, info, addend = struct.unpack_from("<QQq", data, o)
            sym = syms[info >> 32]
            if not 0 < sym[3] < len(sections):
                continue
            target = sections[sym[3]]
            if not target[2] & 0x20:  # SHF_STRINGS
                continue
            pos = target[4] + sym[4] + addend
            if target[4] <= pos < target[4] + target[5]:
                text = data[pos:data.index(b"\0", pos)].decode("latin1")
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{2,}", text):
                    out.add(text)
    return out
