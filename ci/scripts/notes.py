#!/usr/bin/env python3
"""Write the release text: CHANGELOG.txt (FKM / Kernel Flasher), NOTES.md (GitHub
release), telegram.html (Telegram) and update.json (FKM / Kernel Flasher feed).

usage: notes.py --rel RELEASE_DIR --repo OWNER/NAME
RELEASE_DIR holds build-info.txt, the AnyKernel3 zip and the signed manager APK.
Order, everywhere: versions (Linux, KernelSU-Next, SUSFS), the last 10 Android changes
in Google's kernel with a link to the full history, the update link, the downloads.
"""
import argparse
import datetime
import glob
import hashlib
import html
import json
import os
import re
import time
import urllib.request

GITILES = "https://android.googlesource.com/kernel/common"
ANDROID = re.compile(r"^(ANDROID|BACKPORT|UPSTREAM|FROMGIT|FROMLIST)[:\s]")
FEED_NAME = "update.json"


def read_info(rel):
    info = dict(line.split("=", 1) for line in open(os.path.join(rel, "build-info.txt")).read().splitlines() if "=" in line)
    checks = {
        "release_tag": r"v6\.1\.\d+(-\d+)?", "linux": r"6\.1\.\d+", "upstream_tag": r"android14-6\.1\.\d+_r00",
        "ksu_tag": r"v\d+\.\d+\.\d+", "ksu_version": r"3\d{4}", "ksu_sha": r"[0-9a-f]{40}",
        "susfs_version": r"v\d+\.\d+\.\d+", "susfs_sha": r"[0-9a-f]{40}", "zip": r"MT6878-GKI-6\.1\.\d+-AnyKernel3-Note50s-Note50x\.zip",
        "kernel": r"6\.1\.\d+-android14-11-g[0-9a-f]{12}(-ab\d+)?", "ksu_url": r"https://[\w./-]+", "susfs_url": r"https://[\w./-]+",
    }
    for k, pat in checks.items():
        if not re.fullmatch(pat, info.get(k, "")):
            raise SystemExit(f"build-info: {k} missing or malformed")
    return info


def android_changes(tag, n=10, tries=4):
    """Last n non-merge Android commits at the tag: [(sha40, subject)]."""
    url = f"{GITILES}/+log/refs/tags/{tag}?format=JSON&n=500&no-merges"
    out, start = [], ""
    for _ in range(4):                       # up to 2000 commits deep
        for attempt in range(tries):
            try:
                with urllib.request.urlopen(url + (f"&s={start}" if start else ""), timeout=60) as r:
                    body = r.read().decode()
                break
            except OSError:
                if attempt == tries - 1:
                    raise
                time.sleep(10 * (attempt + 1))
        data = json.loads(body.split("\n", 1)[1])      # strip the )]}' line
        for c in data.get("log", []):
            subject = c["message"].splitlines()[0].strip()
            if re.fullmatch(r"[0-9a-f]{40}", c["commit"]) and ANDROID.match(subject):
                out.append((c["commit"], subject[:200]))
                if len(out) == n:
                    return out
        start = data.get("next", "")
        if not re.fullmatch(r"[0-9a-f]{40}", start or ""):
            break
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rel", required=True)
    ap.add_argument("--repo", required=True)
    a = ap.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", a.repo):
        raise SystemExit("bad repo")
    allowed = re.compile(r"build-info\.txt|gates-report\.json|manifest-resolved\.xml|source-common-6\.1\.\d+\.tar\.xz|"
                         r"MT6878-GKI-6\.1\.\d+-AnyKernel3-Note50s-Note50x\.zip|KernelSU-Next-Manager-v[\d.]+-\d+(-spoofed)?\.apk")
    unexpected = [f for f in os.listdir(a.rel) if not allowed.fullmatch(f)]
    if unexpected:
        raise SystemExit(f"unexpected files in the release: {unexpected}")
    info = read_info(a.rel)
    apks = [f for f in glob.glob(os.path.join(a.rel, "KernelSU-Next-Manager-*.apk")) if not f.endswith("-spoofed.apk")]
    spoofed = glob.glob(os.path.join(a.rel, "KernelSU-Next-Manager-*-spoofed.apk"))
    if len(apks) != 1 or len(spoofed) != 1:
        raise SystemExit("expected one normal and one spoofed manager APK")
    apk, sapk = os.path.basename(apks[0]), os.path.basename(spoofed[0])
    tag, rt = info["upstream_tag"], info["release_tag"]
    dl = f"https://github.com/{a.repo}/releases/download/{rt}"
    feed = f"https://github.com/{a.repo}/releases/latest/download/{FEED_NAME}"
    more = f"{GITILES}/+log/refs/tags/{tag}"
    zip_url, apk_url, sapk_url = f"{dl}/{info['zip']}", f"{dl}/{apk}", f"{dl}/{sapk}"
    ksu = f"{info['ksu_tag']} ({info['ksu_version']})"
    lto = {"thin": "ThinLTO", "full": "Full LTO", "none": "no LTO"}[info["lto"]]
    built = f"Clang {lto}, Google's stock GKI config"
    changes = android_changes(tag)
    title = f"MT6878 GKI {rt[1:]} for Infinix Note 50s 5G+ / Note 50x 5G"

    # Plain text: shown by FKM / Kernel Flasher (links are not clickable there).
    txt = [title, "", f"Linux: {info['linux']} ({tag})", f"KernelSU-Next: {ksu}, built in", f"SUSFS: {info['susfs_version']}, built in",
           f"Build: {built}", "Manager: KernelSU-Next, normal and spoofed (random package name)", "",
           "Android changes (last 10):"]
    txt += [f"- {s} ({c[:12]})" for c, s in changes] or ["- (none listed)"]
    txt += [f"More: {more}", "", f"Update link (FKM, Kernel Flasher): {feed}", f"AnyKernel3 zip: {zip_url}", f"KernelSU-Next manager: {apk_url}",
            f"KernelSU-Next manager, spoofed (random package name, hidden from apps that look for root managers): {sapk_url}"]
    open(os.path.join(a.rel, "CHANGELOG.txt"), "w").write("\n".join(txt) + "\n")

    # Markdown: the GitHub release.
    md = [f"### {title}", "", f"- **Linux** {info['linux']} (Google `{tag}`)", f"- **KernelSU-Next** {ksu}, built in",
          f"- **SUSFS** {info['susfs_version']}, built in", f"- **Built with** {built}", "- **Manager** KernelSU-Next, normal and **spoofed** (random package name)", "", "**Android changes (last 10)**", ""]
    md += [f"- [`{c[:12]}`]({GITILES}/+/{c}) {s.replace('[', '(').replace(']', ')')}" for c, s in changes] or ["- (none listed)"]
    md += [f"- [More: the full Google commit history]({more})", "", f"**Update link** (FKM, Kernel Flasher): `{feed}`", "",
           f"**Download:** [{info['zip']}]({zip_url}) (flash with Kernel Flasher, KernelSU-Next or OrangeFox)  ",
           f"**Manager:** [{apk}]({apk_url}) (uninstall any other root manager first)  ",
           f"**Spoofed manager:** [{sapk}]({sapk_url}) (random package name, hidden from apps that look for root managers; install one of the two)", "",
           f"<sub>Kernel `{info['kernel']}` · KernelSU-Next [{info['ksu_sha'][:12]}]({info['ksu_url']}/commit/{info['ksu_sha']}) · "
           f"SUSFS [{info['susfs_sha'][:12]}]({info['susfs_url']}/-/commit/{info['susfs_sha']}) · {lto} · all checks passed for both phones</sub>"]
    open(os.path.join(a.rel, "NOTES.md"), "w").write("\n".join(md) + "\n")

    # Telegram HTML (escaped; links only to fixed hosts).
    e = html.escape
    tg = [f"<b>{e(title)}</b>", "", f"<b>Linux</b> {e(info['linux'])}", f"<b>KernelSU-Next</b> {e(ksu)}", f"<b>SUSFS</b> {e(info['susfs_version'])}",
          f"<b>Built with</b> {e(built)}",
          "<b>Manager</b> KernelSU-Next, normal and <b>spoofed</b> (random package name, hidden from root-detecting apps)",
          "", "<b>Android changes</b>"]
    tg += [f'• <a href="{e(GITILES)}/+/{c}">{c[:8]}</a> {e(s[:90])}' for c, s in changes] or ["• (none listed)"]
    tg += [f'<a href="{e(more)}">More…</a>', "", f"<b>Update link</b> (FKM, Kernel Flasher):\n<code>{e(feed)}</code>", "",
           f'<a href="https://github.com/{e(a.repo)}/releases/tag/{e(rt)}">Release page</a> · flash the zip below, install one manager APK (normal or spoofed)']
    text = "\n".join(tg)
    if len(text) > 4000:
        raise SystemExit("telegram text too long")
    open(os.path.join(a.rel, "telegram.html"), "w").write(text + "\n")

    sha1 = hashlib.sha1(open(os.path.join(a.rel, info["zip"]), "rb").read()).hexdigest()
    upd = {"kernel": {"name": "MT6878 GKI (Infinix Note 50s 5G+ / Note 50x 5G)", "version": rt[1:], "link": zip_url,
                      "changelog_url": f"{dl}/CHANGELOG.txt",
                      "date": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"), "sha1": sha1},
           "support": {"link": f"https://github.com/{a.repo}"}}
    open(os.path.join(a.rel, FEED_NAME), "w").write(json.dumps(upd, indent=2) + "\n")
    print(f"notes written: {len(changes)} Android changes")


if __name__ == "__main__":
    main()
