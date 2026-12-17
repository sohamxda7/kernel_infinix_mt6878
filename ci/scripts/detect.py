#!/usr/bin/env python3
"""Decide whether to build, and resolve every source the build will use.

usage: detect.py --repo OWNER/NAME [--force true|false] [--github-output FILE]

- Linux: the newest Google android14-6.1.N_r00 merge tag.
- KernelSU-Next: the current head of the pinned branch, its upstream base commit
  (merge-base with KernelSU-Next dev), version code (30000 + commits of the base),
  version tag and UAPI version.
- SUSFS: the current head of the pinned branch and its version.
Builds when the newest N is newer than our newest published release. With --force
it rebuilds the newest N. The release tag is v6.1.N, or v6.1.N-k when that tag is
already taken (GitHub never lets a tag of a deleted immutable release be reused).
Needs GH_TOKEN (read-only) to list this repository's releases and tags.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PINS = json.load(open(os.path.join(ROOT, "ci", "pins.json")))
SHA40 = re.compile(r"[0-9a-f]{40}")


def run(*cmd, cwd=None):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=True, timeout=900).stdout.strip()


def ls_remote_tags(url, pattern):
    refs = {}
    for line in run("git", "ls-remote", "--tags", url, pattern).splitlines():
        sha, ref = line.split("\t")
        name = ref[len("refs/tags/"):]
        if name.endswith("^{}"):
            refs[name[:-3]] = sha          # peeled commit of an annotated tag
        else:
            refs.setdefault(name, sha)
    return refs


def branch_head(url, branch):
    out = run("git", "ls-remote", "--heads", url, f"refs/heads/{branch}").split()
    if len(out) != 2 or not SHA40.fullmatch(out[0]):
        raise SystemExit(f"cannot resolve {url} {branch}")
    return out[0]


def kernelsu(tmp):
    k = PINS["kernelsu_next"]
    head = branch_head(k["url"], k["branch"])
    d = os.path.join(tmp, "ksun")
    run("git", "init", "-q", d)
    run("git", "-C", d, "fetch", "-q", "--filter=blob:none", "--tags", k["url"], f"+{head}:refs/heads/build")
    run("git", "-C", d, "fetch", "-q", "--filter=blob:none", k["upstream_url"],
        f"+refs/heads/{k['upstream_branch']}:refs/remotes/upstream/{k['upstream_branch']}")
    base = run("git", "-C", d, "merge-base", head, f"refs/remotes/upstream/{k['upstream_branch']}")
    count = int(run("git", "-C", d, "rev-list", "--count", base))
    tag = run("git", "-C", d, "describe", "--tags", "--abbrev=0", base)
    uapi = re.search(r"KERNEL_SU_UAPI_VERSION\s*=\s*(\d+)", run("git", "-C", d, "show", f"{head}:uapi/supercall.h"))
    if not (SHA40.fullmatch(base) and re.fullmatch(r"v\d+\.\d+\.\d+", tag) and uapi):
        raise SystemExit("KernelSU-Next: unexpected base, tag or UAPI")
    return dict(ksu_sha=head, ksu_base=base, ksu_version=str(30000 + count), ksu_tag=tag, ksu_uapi=uapi.group(1))


def susfs(tmp):
    s = PINS["susfs"]
    head = branch_head(s["url"], s["branch"])
    d = os.path.join(tmp, "susfs")
    run("git", "init", "-q", d)
    run("git", "-C", d, "fetch", "-q", "--depth=1", s["url"], f"refs/heads/{s['branch']}")
    got = run("git", "-C", d, "rev-parse", "FETCH_HEAD")
    if got != head:
        raise SystemExit("SUSFS branch moved during detect; retry")
    ver = re.search(r'#define SUSFS_VERSION "(v[0-9.]+)"', run("git", "-C", d, "show", f"{head}:kernel_patches/include/linux/susfs.h"))
    if not ver:
        raise SystemExit("SUSFS: version not found")
    return dict(susfs_sha=head, susfs_version=ver.group(1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--force", default="false")
    ap.add_argument("--github-output")
    a = ap.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", a.repo):
        raise SystemExit("bad repo name")

    upstream = {}
    for name, sha in ls_remote_tags(PINS["common_url"], "refs/tags/android14-6.1.*_r00*").items():
        m = re.fullmatch(PINS["tag_regex"], name)
        if m and SHA40.fullmatch(sha) and int(m.group(1)) >= PINS["min_sublevel"]:
            upstream[int(m.group(1))] = (name, sha)
    if not upstream:
        raise SystemExit("no upstream lts tags found")
    sub = max(upstream)
    tag, sha = upstream[sub]

    # Only published GitHub Releases count as released; every existing tag counts as taken.
    rels = run("gh", "api", "--paginate", f"repos/{a.repo}/releases", "--jq",
               ".[] | select(.draft == false) | .tag_name").split()
    taken = set(run("gh", "api", "--paginate", f"repos/{a.repo}/tags", "--jq", ".[].name").split())
    taken |= set(PINS["retired_tags"])  # tags of deleted immutable releases: gone, but never reusable
    released = [int(m.group(1)) for m in (re.fullmatch(r"v6\.1\.(\d+)(?:-\d+)?", r) for r in rels) if m]
    newest_ours = max(released, default=0)
    if newest_ours and sub > newest_ours + PINS["max_sublevel_jump"]:
        raise SystemExit(f"upstream jumped from 6.1.{newest_ours} to 6.1.{sub}; refusing (max jump {PINS['max_sublevel_jump']})")

    out = dict(tag=tag, tag_sha=sha, sublevel=str(sub))
    with tempfile.TemporaryDirectory() as tmp:
        out.update(kernelsu(tmp))
        out.update(susfs(tmp))

    # Build for a new Linux version, and also for a new KernelSU-Next or SUSFS version.
    last = {}
    if rels:
        last_tag = run("gh", "release", "view", "--repo", a.repo, "--json", "tagName", "--jq", ".tagName").strip()
        info = run("gh", "release", "download", last_tag, "--repo", a.repo, "-p", "build-info.txt", "-O", "-")
        last = dict(re.findall(r"^(\w+)=(.*)$", info, re.M))
    reasons = []
    if sub > newest_ours:
        reasons.append(f"Linux 6.1.{sub}")
    if last and out["ksu_tag"] != last.get("ksu_tag"):
        reasons.append(f"KernelSU-Next {out['ksu_tag']}")
    if last and out["susfs_version"] != last.get("susfs_version"):
        reasons.append(f"SUSFS {out['susfs_version']}")
    if a.force == "true":
        reasons.append("forced")
    if last.get("ksu_version", "").isdigit() and int(out["ksu_version"]) < int(last["ksu_version"]):
        raise SystemExit(f"KernelSU-Next version went back from {last['ksu_version']} to {out['ksu_version']} "
                         "(upstream rebased?): the manager could not update; not building")
    build = bool(reasons)
    release_tag = ""
    if build:
        k = 1
        while (f"v6.1.{sub}" if k == 1 else f"v6.1.{sub}-{k}") in taken:
            k += 1
        release_tag = f"v6.1.{sub}" if k == 1 else f"v6.1.{sub}-{k}"
    print("build:", ", ".join(reasons) or "nothing new", file=sys.stderr)
    out.update(build=str(build).lower(), release_tag=release_tag)
    for k, v in out.items():
        assert re.fullmatch(r"[A-Za-z0-9_.\-]*", v), (k, v)
    print(json.dumps(out, indent=1))
    if a.github_output:
        with open(a.github_output, "a") as f:
            for k, v in out.items():
                f.write(f"{k}={v}\n")


if __name__ == "__main__":
    main()
