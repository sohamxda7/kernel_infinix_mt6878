#!/usr/bin/env python3
"""Regenerate the list of kernel names that stock modules look up by name (gate N4).

usage: lookup_names.py --system-map REFERENCE_System.map MODULES_DIR... > ci/checks/common/lookup_names.txt
Server only (needs the stock module files). The reference System.map should come from a
kernel built without LTO, so that every name is still there under its plain form.
Takes the modules that import register_kprobe, register_kretprobe or sprint_symbol and
keeps the string literals they reference that are kernel symbols. Names that a module
assembles at run time cannot be found this way.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import modfiles  # noqa: E402

# Looked up by the root driver built into this kernel.
BUILTIN = ("write_op", "security_hook_heads", "kallsyms_on_each_match_symbol")
LOOKUP_APIS = {"register_kprobe", "register_kretprobe", "sprint_symbol"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--system-map", required=True)
    ap.add_argument("dirs", nargs="+")
    a = ap.parse_args()
    with open(a.system_map) as f:
        symbols = {line.split()[2] for line in f if len(line.split()) == 3}
    names, users = set(BUILTIN), set()
    for path, data in modfiles.walk(a.dirs):
        und = modfiles.undefined_symbols(data)
        if und & LOOKUP_APIS:
            users.add(path.rsplit("/", 1)[1])
            names |= (modfiles.referenced_strings(data) & symbols) - und
    print("# kernel names looked up by name at run time; gate N4. Modules read:")
    print("# " + " ".join(sorted(users)))
    for n in sorted(names):
        print(n)


if __name__ == "__main__":
    main()
