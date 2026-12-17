#!/usr/bin/env python3
"""Print the normalised prototype of every tracepoint and Android vendor hook
that the stock modules attach to.

usage: hooks.py KERNEL_SRC NAME_LIST > tracepoints.tsv
Output: name<TAB>kind<TAB>prototype ("MISSING" when the tree does not declare it).
A module that registers a probe on a tracepoint is called with that prototype,
so a changed prototype breaks the module at run time even when every symbol CRC
still matches.
"""
import os
import re
import sys

MACRO = re.compile(r"\b(DECLARE_RESTRICTED_HOOK|DECLARE_HOOK|DECLARE_TRACE\w*|TRACE_EVENT\w*|"
                   r"DEFINE_EVENT\w*|DECLARE_EVENT_CLASS)\s*\(")


def balanced(text, start):
    """Return (inside, end) for the parenthesised text that opens at text[start] == '('."""
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return text[start + 1:i], i + 1
    raise ValueError("unbalanced")


def split_args(text):
    args, depth, cur = [], 0, []
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            args.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    args.append("".join(cur).strip())
    return args


def normalise(text):
    return re.sub(r"\s+", " ", text).strip()


def proto_of(arg):
    m = re.match(r"TP_PROTO\s*\(", arg)
    if not m:
        return None
    inside, _ = balanced(arg, m.end() - 1)
    return normalise(inside)


def scan_file(path, out):
    try:
        text = open(path, encoding="latin1").read()
    except OSError:
        return
    if "TP_PROTO" not in text:
        return
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"\\\n", " ", text)
    # Wrapper macros such as "#define DEFINE_MMAP_LOCK_EVENT(name) DEFINE_EVENT(cls, name, TP_PROTO(...))".
    wrappers = {}
    for m in re.finditer(r"#define\s+(\w+)\s*\(\s*(\w+)\s*\)([^\n]*TP_PROTO[^\n]*)", text):
        tp = re.search(r"TP_PROTO\s*\(", m.group(3))
        if tp:
            try:
                wrappers[m.group(1)] = normalise(balanced(m.group(3), tp.end() - 1)[0])
            except ValueError:
                pass
    for w, proto in wrappers.items():
        for u in re.finditer(rf"^\s*{w}\s*\(\s*(\w+)\s*\)", text, re.M):
            out.setdefault(u.group(1), set()).add(("tp", proto))
    for m in MACRO.finditer(text):
        macro = m.group(1)
        if macro == "DECLARE_EVENT_CLASS":
            continue
        try:
            inside, _ = balanced(text, m.end() - 1)
        except ValueError:
            continue
        args = split_args(inside)
        if macro.startswith("DEFINE_EVENT") and len(args) >= 3:
            name, proto = args[1], proto_of(args[2])
        elif len(args) >= 2:
            name, proto = args[0], proto_of(args[1])
        else:
            continue
        if not proto or not re.fullmatch(r"\w+", name):
            continue
        kind = "rvh" if macro == "DECLARE_RESTRICTED_HOOK" else "vh" if macro == "DECLARE_HOOK" else "tp"
        out.setdefault(name, set()).add((kind, proto))


def declared(src):
    out = {}
    for top in ("include", "kernel", "drivers", "fs", "mm", "net", "block", "sound", "arch/arm64"):
        for base, _dirs, files in os.walk(os.path.join(src, top)):
            for f in files:
                if f.endswith(".h"):
                    scan_file(os.path.join(base, f), out)
    # A name declared more than once (per-config variants) keeps all prototypes, sorted and joined.
    return {k: (sorted(v)[0][0], " || ".join(sorted(p for _k, p in v))) for k, v in out.items()}


def main():
    src, names = sys.argv[1], sys.argv[2]
    decl = declared(src)
    for name in (l.strip() for l in open(names)):
        if name:
            kind, proto = decl.get(name, ("-", "MISSING"))
            print(f"{name}\t{kind}\t{proto}")


if __name__ == "__main__":
    main()
