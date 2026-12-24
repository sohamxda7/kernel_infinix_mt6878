#!/usr/bin/env python3
"""Check what the build job hands to the release job. usage: accept.py OUT_DIR

The build job runs upstream code; the release job can write to this repository. So the new
ci/pins.json and ci/manifest.xml may differ from ours only where an update has to change
them, and must name the upstream commits the watch job saw (environment: BASE, SUSFS,
BAKASU, BAKASU_TAG).
"""
import json
import os
import re
import sys

CI = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAY_CHANGE = {"source": ("branch", "sha", "commits"), "base": ("sha", "sublevel"),
              "bakasu": ("tag", "sha", "version_code"), "susfs": ("sha", "version")}
SHA = r"[0-9a-f]{40}"
FORM = {("source", "branch"): r"android14-6\.1\.\d+(-\d{8}(-\d+)?)?", ("source", "sha"): SHA, ("source", "commits"): r"\d+",
        ("base", "sha"): SHA, ("base", "sublevel"): r"\d+", ("bakasu", "sha"): SHA, ("bakasu", "version_code"): r"\d+",
        ("bakasu", "tag"): r"v[0-9][0-9A-Za-z._-]*", ("susfs", "sha"): SHA, ("susfs", "version"): r"v[0-9][0-9.]*"}


def problems(old, new, old_manifest, new_manifest, seen):
    """What is wrong with the new pins; seen = (base, susfs, bakasu, bakasu tag) of the watch job."""
    try:
        got = (new["base"]["sha"], new["susfs"]["sha"], new["bakasu"]["sha"], new["bakasu"]["tag"])
        bad = [f"{a}.{b} has a wrong form" for (a, b), form in FORM.items() if not re.fullmatch(form, str(new[a][b]))]
        expected = json.loads(json.dumps(old))
        for part, keys in MAY_CHANGE.items():
            for key in keys:
                expected[part][key] = new[part][key]
        # a fix that Linux has now is dropped from our commits; none may appear
        expected["own_commits"] = {k: v for k, v in old["own_commits"].items() if k in new["own_commits"]}
    except (KeyError, TypeError) as e:
        return [f"pins.json is incomplete: {e!r}"]
    if got != tuple(seen):
        bad.append(f"not the upstream commits the watch job saw: {got}")
    if expected != new:
        bad.append("pins.json changed outside the upstream fields")
    if old_manifest.replace(old["base"]["sha"], new["base"]["sha"]) != new_manifest:
        bad.append("manifest.xml changed outside the kernel commit")
    return bad


def main():
    out = sys.argv[1]

    def read(*path):
        with open(os.path.join(*path), encoding="utf-8") as f:
            return f.read()
    seen = [os.environ[k] for k in ("BASE", "SUSFS", "BAKASU", "BAKASU_TAG")]
    bad = problems(json.loads(read(CI, "pins.json")), json.loads(read(out, "pins.json")),
                   read(CI, "manifest.xml"), read(out, "manifest.xml"), seen)
    for b in bad:
        print(f"REFUSED: {b}", file=sys.stderr)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
