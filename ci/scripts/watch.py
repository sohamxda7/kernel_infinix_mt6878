#!/usr/bin/env python3
"""Find upstream changes since the pins in ci/pins.json. It changes and builds nothing.

A new release is due when Google's android14-6.1-lts has a new Linux version, when SUSFS
changes its kernel code, or when BakaSU has a new stable release. Anything else upstream
(a small push on the same Linux version, SUSFS userspace) waits for the next of these.
usage: watch.py [--only linux|root|all] [--github-output FILE]
--only linux leaves BakaSU and SUSFS at their pins, --only root leaves Linux at its pin.
"""
import argparse
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PINS = json.load(open(os.path.join(ROOT, "ci", "pins.json")))
SHA40 = re.compile(r"[0-9a-f]{40}")


def retry(fn, *args, pauses=(20, 60, 180), **kwargs):
    """Call fn; a network command gets three more tries."""
    for pause in pauses:
        try:
            return fn(*args, **kwargs)
        except (OSError, subprocess.SubprocessError) as e:  # URLError is an OSError
            print(f"next try in {pause}s: {e}", file=sys.stderr)
            time.sleep(pause)
    return fn(*args, **kwargs)


def http(req):
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def ls_remote(url, ref):
    out = retry(subprocess.run, ["git", "ls-remote", url, ref, ref + "^{}"], capture_output=True, text=True,
                check=True, timeout=300).stdout.split()
    # an annotated tag has two lines; the last one (^{}) is the commit
    if not out or not SHA40.fullmatch(out[-2]):
        raise SystemExit(f"{ref} not found at {url}")
    return out[-2]


def latest_release(repo):
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases?per_page=20",
                                 headers={"User-Agent": "kernel-upstream-watcher"})
    token = os.environ.get("GH_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    for release in json.loads(retry(http, req)):
        tag = release.get("tag_name", "")
        if not release.get("draft") and not release.get("prerelease") and re.fullmatch(r"v[0-9][0-9A-Za-z._-]*", tag):
            return tag
    raise SystemExit(f"no stable release found for {repo}")


def sublevel(url, sha):
    """SUBLEVEL of the Linux tree at one commit, read from its Makefile."""
    req = urllib.request.Request(f"{url}/+/{sha}/Makefile?format=TEXT", headers={"User-Agent": "kernel-upstream-watcher"})
    return parse_sublevel(base64.b64decode(retry(http, req)).decode())


def parse_sublevel(makefile):
    ver = [int(re.search(rf"^{k} = (\d+)$", makefile, re.M).group(1)) for k in ("VERSION", "PATCHLEVEL", "SUBLEVEL")]
    if ver[:2] != [6, 1]:
        raise SystemExit(f"not Linux 6.1: {ver}")
    return ver[2]


SUSFS_KERNEL = ("kernel_patches/50_add_susfs_in_gki-android14-6.1.patch", "kernel_patches/fs", "kernel_patches/include")


def susfs_kernel_changed(url, pin, head):
    # just the two commits: works after a rewritten branch too, and the history is 780 MB
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "-q", "--bare", tmp], check=True, timeout=60)
        retry(subprocess.run, ["git", "-C", tmp, "fetch", "-q", "--no-tags", "--depth=1", url, pin, head], check=True, timeout=600)
        r = subprocess.run(["git", "-C", tmp, "diff", "--no-renames", "--quiet", pin, head, "--", *SUSFS_KERNEL])
    if r.returncode not in (0, 1):
        raise SystemExit("cannot compare the SUSFS commits")
    return r.returncode == 1


def bakasu_commit(tag, sha, pinned):
    """A published tag has to stay where it is. If it moves, keep the commit we checked."""
    if tag == pinned["tag"] and sha != pinned["sha"]:
        print(f"::warning::BakaSU tag {tag} moved to {sha}, keeping the pinned {pinned['sha']}", file=sys.stderr)
        return pinned["sha"]
    return sha


def decide(level, head, susfs_changed, susfs_head, bakasu_tag):
    """(names of the upstreams that call for a release, base commit, SUSFS commit) to build."""
    moved = []
    base, susfs = PINS["base"]["sha"], PINS["susfs"]["sha"]
    if level > PINS["base"]["sublevel"]:
        moved.append("linux")
        base = head
    if susfs_changed:
        moved.append("susfs")
        susfs = susfs_head
    if bakasu_tag != PINS["bakasu"]["tag"]:
        moved.append("bakasu")
    return moved, base, susfs


def review(moved, susfs, tag):
    """What a person has to read before new root code goes out, as links."""
    b, s = PINS["bakasu"], PINS["susfs"]
    links = {"bakasu": f"BakaSU {b['tag']} → {tag}: https://github.com/{b['repo']}/compare/{b['sha']}...{tag}",
             "susfs": f"SUSFS: {s['url']}/-/compare/{s['sha']}...{susfs}"}
    return [f"- To review: {text}" for name, text in links.items() if name in moved]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=("linux", "root", "all"), default="all")
    ap.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT"))
    a = ap.parse_args()
    b, s, k = PINS["base"], PINS["susfs"], PINS["bakasu"]
    head, level = b["sha"], b["sublevel"]
    susfs_head, changed = s["sha"], False
    tag, bakasu = k["tag"], k["sha"]
    if a.only != "root":
        head = ls_remote(b["url"], f"refs/heads/{b['branch']}")
        level = b["sublevel"] if head == b["sha"] else sublevel(b["url"], head)
    if a.only != "linux":
        susfs_head = ls_remote(s["url"], f"refs/heads/{s['branch']}")
        changed = susfs_head != s["sha"] and susfs_kernel_changed(s["url"], s["sha"], susfs_head)
        tag = latest_release(k["repo"])
        bakasu = bakasu_commit(tag, ls_remote(k["url"], f"refs/tags/{tag}"), k)
    moved, base, susfs = decide(level, head, changed, susfs_head, tag)
    links = review(moved, susfs, tag)
    # names what a failed or rejected run stopped on; rejected root code stays rejected on a newer Linux
    key = f"root {susfs[:12]} {tag}" if links else f"{base[:12]} {susfs[:12]} {tag}"
    out = dict(changed=" ".join(moved), root="true" if links else "false", base=base, susfs=susfs, bakasu=bakasu,
               bakasu_tag=tag, key=key)
    if links and os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("\n".join(links) + "\n\n")
    if a.github_output:
        with open(a.github_output, "a") as f:
            f.writelines(f"{k}={v}\n" for k, v in out.items())
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
