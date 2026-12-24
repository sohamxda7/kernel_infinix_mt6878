#!/usr/bin/env python3
"""Move our commits to new upstreams: a new source branch, new pins, a changelog entry.

usage: update.py --kernel DIR --bakasu DIR --susfs DIR --base SHA --susfs-sha SHA
                 --bakasu-sha SHA --bakasu-tag TAG --date YYYYMMDD [--tags FILE]
KERNEL  git repository that holds the pinned source branch and the new base commit
BAKASU, SUSFS  full clones of the two projects
FILE    tags that exist already: a second release of a day gets a number

Each commit of the pinned source branch is replayed in order on the new base:
  BakaSU import   kernel/, uapi/ and LICENSE of the new release, byte for byte
  SUSFS import    the pinned upstream files and patch, authored by the SUSFS author
  anything else   git cherry-pick, original author kept; dropped when Linux has it now
A conflict stops the update. Nothing is guessed and nothing is pushed.
"""
import argparse
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PINS_PATH = os.path.join(ROOT, "ci", "pins.json")
CHANGELOG = os.path.join(ROOT, "CHANGELOG.md")
MANIFEST = os.path.join(ROOT, "ci", "manifest.xml")
SUSFS_FILES = {"kernel_patches/fs/": "fs/", "kernel_patches/include/linux/": "include/linux/"}
KBUILD = "KernelSU/kernel/Kbuild"
# What a kernel build needs. The manager app stays out: its artwork must not be redistributed.
BAKASU_PARTS = ("LICENSE", "kernel", "uapi")


class Stop(Exception):
    pass


def git(repo, *args, env=None, data=None, check=True):
    full = dict(os.environ, **(env or {}))
    r = subprocess.run(["git", "-C", repo, "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
                        "-c", "merge.renames=false", *args], capture_output=True, text=True, errors="surrogateescape",
                       env=full, input=data)
    if check and r.returncode:
        raise Stop(f"git {' '.join(args[:3])}: {r.stderr.strip()[-1500:]}")
    return r.stdout if check else r


def git_bytes(repo, *args):
    """Raw output, for file content: no decoding, no newline translation."""
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, check=True).stdout


def maintainer(repo, sha):
    """(name, email) of whoever committed the pinned branch: new commits are made in the same name."""
    name, email = git(repo, "show", "-s", "--format=%cn%n%ce", sha).splitlines()
    return name, email


def trailer(message, key):
    m = re.search(rf"^{key}: ([0-9a-f]{{40}})$", message, re.M)
    return m.group(1) if m else None


def commit(repo, message, author=None):
    """Commit the index. author: (name, email, date), or nobody else than the committer."""
    env = dict(zip(("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_AUTHOR_DATE"), author)) if author else {}
    git(repo, "commit", "-q", "--no-verify", "-F", "-", env=env, data=message)


def version_code(bakasu, sha):
    """The number BakaSU's Kbuild computes from its commit count."""
    return 30000 + int(git(bakasu, "rev-list", "--count", sha)) + 700


def newer_bakasu(bakasu, sha, tag, pinned):
    """Only ever go forward: a release for an older line, or a pulled one, is not an update."""
    if sha != pinned["sha"] and version_code(bakasu, sha) <= pinned["version_code"]:
        raise Stop(f"BakaSU {tag} is not newer than the pinned {pinned['tag']}")


def bakasu_files(bakasu, sha):
    """The imported part of a BakaSU release: one "mode type id<tab>path" per file."""
    files = git(bakasu, "ls-tree", "-r", sha, "--", *BAKASU_PARTS).splitlines()
    missing = [p for p in BAKASU_PARTS if not any(re.match(rf"{p}(/|$)", f.split("\t")[1]) for f in files)]
    if missing:
        raise Stop(f"BakaSU has no {missing} any more")
    return files


def import_bakasu(repo, bakasu, sha, tag):
    # bring over the files only, not BakaSU's history
    files = bakasu_files(bakasu, sha)
    names = "".join(f.split()[2] + "\n" for f in files).encode()
    pack = subprocess.run(["git", "-C", bakasu, "pack-objects", "-q", "--stdout"], input=names, capture_output=True, check=True)
    subprocess.run(["git", "-C", repo, "unpack-objects", "-q"], input=pack.stdout, capture_output=True, check=True)
    git(repo, "update-index", "--index-info", data="".join(f.replace("\t", "\tKernelSU/", 1) + "\n" for f in files))
    git(repo, "checkout-index", "-q", "-f", "-a")
    commit(repo, f"""KernelSU: Import BakaSU {tag}

The kernel/ and uapi/ folders and the licence of BakaSU, unmodified. The
manager app and its artwork are not part of a kernel and stay out.

BakaSU is developed by the BakaSU project and builds on ReSukiSU, SukiSU
Ultra and KernelSU; the authors are listed in its own history. kernel/ and
uapi/ are GPL-2.0.

Source: https://github.com/Baka-SU/BakaSU/tree/{tag}
BakaSU-Commit: {sha}
""")


def pin_kbuild(repo, sha, tag, code):
    """BakaSU asks git for its version; a copy inside the kernel tree has no such history."""
    path = os.path.join(repo, KBUILD)
    with open(path) as f:
        text = f.read()
    edits = (
        (r"^LOCAL_GIT_EXISTS := \$\(shell .*\)$", "LOCAL_GIT_EXISTS := 1"),
        (r"^\$\(shell cd \$\(KSU_SRC\); \[ -f \.\./\.git/shallow \].*\)\n", ""),
        (r"^KSU_LOCAL_VERSION := .*$", f"KSU_LOCAL_VERSION := {code - 30700}"),
        (r"^KSU_TAG_NAME( *):= .*$", rf"KSU_TAG_NAME\1:= {tag}"),
        (r"^KSU_COMMIT_SHA( *):= .*\nifneq \(\$\(shell .*diff-index.*\n.*-dirty\nendif$", rf"KSU_COMMIT_SHA\1:= {sha[:8]}"),
        (r"^KSU_BRANCH_NAME( *):= .*$", r"KSU_BRANCH_NAME\1:= main"),
    )
    for pattern, new in edits:
        text, n = re.subn(pattern, new, text, flags=re.M)
        if n != 1:
            raise Stop(f"BakaSU Kbuild changed: {n} matches for {pattern}")
    if "$(GIT_BIN) rev-" in text or "KSU_VERSION := $(shell expr 30000 + $(KSU_LOCAL_VERSION) + 700)" not in text:
        raise Stop("BakaSU Kbuild computes its version in a new way")
    with open(path, "w") as f:
        f.write(text)
    git(repo, "add", "-f", KBUILD)
    commit(repo, f"""KernelSU: Pin the BakaSU version in Kbuild

Kbuild reads the version from BakaSU's own git history and stops without
it. That history is not part of this tree, so state the values of
{tag}: version {code}, commit {sha[:8]}.
""")


def apply_susfs(repo, susfs, sha):
    """Copy the SUSFS files and apply its kernel patch. Returns the number of fuzzy hunks."""
    names = git(susfs, "ls-tree", "-r", "--name-only", sha, "kernel_patches/").split()
    patches = [n for n in names if re.fullmatch(r"kernel_patches/50_add_susfs_in_gki-android14-6\.1\.patch", n)]
    if len(patches) != 1:
        raise Stop("SUSFS kernel patch not found")
    for name in names:
        for prefix, target in SUSFS_FILES.items():
            if name.startswith(prefix):
                path = target + name.removeprefix(prefix)
                if git(repo, "ls-files", "--", path):
                    raise Stop(f"{path} exists in Linux already")
                os.makedirs(os.path.dirname(os.path.join(repo, path)), exist_ok=True)
                with open(os.path.join(repo, path), "wb") as f:
                    f.write(git_bytes(susfs, "show", f"{sha}:{name}"))
    r = subprocess.run(["patch", "-p1", "--forward", "--batch", "--no-backup-if-mismatch"], cwd=repo,
                       input=git_bytes(susfs, "show", f"{sha}:{patches[0]}"), capture_output=True)
    log = r.stdout.decode(errors="replace")
    if r.returncode or re.search(r"FAILED|[Rr]eversed|previously applied", log):
        raise Stop(f"the SUSFS patch does not apply:\n{log[-2000:]}")
    git(repo, "add", "-A", "-f")
    return log.count("with fuzz")


def susfs_version(susfs, sha):
    header = git(susfs, "show", f"{sha}:kernel_patches/include/linux/susfs.h")
    return re.search(r'^#define SUSFS_VERSION "(v[0-9.]+)"', header, re.M).group(1)


def import_susfs(repo, susfs, sha, allowed_fuzz):
    fuzz = apply_susfs(repo, susfs, sha)
    if fuzz > allowed_fuzz:
        raise Stop(f"the SUSFS patch needs {fuzz} fuzzy hunks, {allowed_fuzz} are reviewed")
    name, email, date = git(susfs, "show", "-s", "--format=%an%n%ae%n%aI", sha).splitlines()
    commit(repo, f"""fs: Add SUSFS {susfs_version(susfs, sha)} for android14-6.1

SUSFS by simonpunk: fs/susfs.c, its headers and
50_add_susfs_in_gki-android14-6.1.patch, taken unmodified from the
upstream branch gki-android14-6.1. SUSFS is published under GPL-3.0.

Source: https://gitlab.com/simonpunk/susfs4ksu
SUSFS-Commit: {sha}
""", (name, email, date))


def pick(repo, sha):
    """Cherry-pick one commit. False if the new base has the change already."""
    r = git(repo, "cherry-pick", "--allow-empty-message", sha, check=False)
    if r.returncode == 0:
        return True
    if not git(repo, "status", "--porcelain", "--untracked-files=no").strip():
        git(repo, "cherry-pick", "--skip")
        return False
    files = git(repo, "diff", "--name-only", "--diff-filter=U").split()
    subject = git(repo, "show", "-s", "--format=%s", sha).strip()
    git(repo, "cherry-pick", "--abort", check=False)
    raise Stop(f"conflict in {files}: {subject}")


def replay(repo, commits, base, new, bakasu, susfs, pins):
    """Build the new branch at HEAD of repo. Returns the subjects of dropped commits."""
    who = maintainer(repo, commits[-1])
    for role in ("AUTHOR", "COMMITTER"):
        os.environ.update({f"GIT_{role}_NAME": who[0], f"GIT_{role}_EMAIL": who[1]})
    git(repo, "checkout", "-q", "--detach", base)
    dropped, code = [], version_code(bakasu, new["bakasu"])
    for sha in commits:
        message = git(repo, "show", "-s", "--format=%B", sha)
        subject = message.splitlines()[0]
        if trailer(message, "BakaSU-Commit") not in (None, new["bakasu"]):
            import_bakasu(repo, bakasu, new["bakasu"], new["bakasu_tag"])
        elif subject == "KernelSU: Pin the BakaSU version in Kbuild" and new["bakasu"] != pins["bakasu"]["sha"]:
            pin_kbuild(repo, new["bakasu"], new["bakasu_tag"], code)
        elif trailer(message, "SUSFS-Commit") not in (None, new["susfs"]):
            import_susfs(repo, susfs, new["susfs"], pins["susfs"]["fuzzy_hunks"])
        elif not pick(repo, sha):
            dropped.append(subject)
    return dropped


def sublevel(repo, rev):
    return int(re.search(r"^SUBLEVEL = (\d+)$", git(repo, "show", f"{rev}:Makefile"), re.M).group(1))


def release_tag(level, date, taken):
    tag, n = f"6.1.{level}-{date}", 1
    while tag in taken:
        n += 1
        tag = f"6.1.{level}-{date}-{n}"
    return tag


def changelog_entry(tag, old, new, dropped):
    lines = [f"## {tag}", ""]
    if old["base"]["sha"] != new["base"]["sha"]:
        a, b = old["base"]["sublevel"], new["base"]["sublevel"]
        if a != b:
            lines.append(f"- Linux 6.1.{a} → **6.1.{b}** "
                         f"([changes](https://cdn.kernel.org/pub/linux/kernel/v6.x/ChangeLog-6.1.{b}))")
        else:
            lines.append(f"- Newer Google `{new['base']['branch']}` (`{new['base']['sha'][:12]}`), still Linux 6.1.{b}")
    if old["bakasu"]["sha"] != new["bakasu"]["sha"]:
        t = new["bakasu"]["tag"]
        lines.append(f"- BakaSU {old['bakasu']['tag']} → **{t}** ([notes](https://github.com/{new['bakasu']['repo']}/releases/tag/{t}))")
    if old["susfs"]["sha"] != new["susfs"]["sha"]:
        a, b, sha = old["susfs"]["version"], new["susfs"]["version"], new["susfs"]["sha"]
        link = f"[`{sha[:12]}`]({new['susfs']['url']}/-/commit/{sha})"
        lines.append(f"- SUSFS {a} → **{b}** ({link})" if a != b else f"- SUSFS {b} updated ({link})")
    lines += [f"- Now part of Linux itself, our copy dropped: {s}" for s in dropped]
    return "\n".join(lines) + "\n"


def add_entry(text, entry):
    """Put the entry above the newest one."""
    at = text.find("\n## ")
    return text.rstrip("\n") + "\n\n" + entry if at < 0 else text[:at + 1] + entry + "\n" + text[at + 1:]


def main():
    ap = argparse.ArgumentParser(description="move our commits to new upstreams")
    for k in ("kernel", "bakasu", "susfs", "base", "susfs-sha", "bakasu-sha", "bakasu-tag", "date"):
        ap.add_argument("--" + k, required=True)
    ap.add_argument("--tags")
    a = ap.parse_args()
    with open(PINS_PATH) as f:
        pins = json.load(f)
    old = json.loads(json.dumps(pins))
    if not all(re.fullmatch(r"[0-9a-f]{40}", s) for s in (a.base, a.susfs_sha, a.bakasu_sha)) \
            or not re.fullmatch(r"\d{8}", a.date) or not re.fullmatch(r"v[0-9][0-9A-Za-z._-]*", a.bakasu_tag):
        raise SystemExit("bad arguments")
    taken = set(open(a.tags).read().split()) if a.tags else set()
    with open(CHANGELOG) as f:
        taken |= set(re.findall(r"^## (\S+)$", f.read(), re.M))
    try:
        newer_bakasu(a.bakasu, a.bakasu_sha, a.bakasu_tag, pins["bakasu"])
        commits = git(a.kernel, "rev-list", "--reverse", "--topo-order",
                      f"{pins['base']['sha']}..{pins['source']['sha']}").split()
        if not commits:
            raise Stop("the pinned source branch has no commits of ours")
        new = dict(bakasu=a.bakasu_sha, bakasu_tag=a.bakasu_tag, susfs=a.susfs_sha)
        dropped = replay(a.kernel, commits, a.base, new, a.bakasu, a.susfs, pins)
        level = sublevel(a.kernel, a.base)
        head = git(a.kernel, "rev-parse", "HEAD").strip()
        tag = release_tag(level, a.date, taken)
        # one branch per Linux version; a later change on the same version gets its own dated branch
        branch = f"android14-6.1.{level}" if level != pins["base"]["sublevel"] else "android14-" + tag
        pins["source"] = dict(branch=branch, sha=head, commits=len(commits) - len(dropped))
        pins["base"].update(sha=a.base, sublevel=level)
        pins["bakasu"].update(tag=a.bakasu_tag, sha=a.bakasu_sha, version_code=version_code(a.bakasu, a.bakasu_sha))
        pins["susfs"].update(sha=a.susfs_sha, version=susfs_version(a.susfs, a.susfs_sha))
        for subject in dropped:
            pins["own_commits"].pop(subject, None)
        entry = changelog_entry(tag, old, pins, dropped)
    except Stop as e:
        print(f"UPDATE STOPPED: {e}", file=sys.stderr)
        sys.exit(1)
    with open(PINS_PATH, "w") as f:
        json.dump(pins, f, indent=1, ensure_ascii=False)
        f.write("\n")
    with open(MANIFEST) as f:
        manifest = f.read()
    with open(MANIFEST, "w") as f:
        f.write(manifest.replace(old["base"]["sha"], a.base))
    with open(CHANGELOG) as f:
        text = f.read()
    with open(CHANGELOG, "w") as f:
        f.write(add_entry(text, entry))
    git(a.kernel, "branch", "-f", branch, head)
    print(f"branch {branch} at {head}\n\n{entry}")


if __name__ == "__main__":
    main()
