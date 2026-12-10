#!/usr/bin/env python3
"""Keep every Dirt Town build you have seen side by side, and diff them.

Snapshots live in versions/, a local git repository (gitignored here, never
pushed: it holds game files). Each snapshot is one commit, tagged
build-<buildid>, holding:

  data/                 data.pack unpacked (with .dtpack-order)
  exe/strings.txt       printable strings from dirttown.exe, sorted and unique
                        (English UI text, config keys, dev flags live there)
  exe/files.txt         sha256 and size of the exe and the loose files beside it
  THIRD-PARTY-LICENSES.md

Commands:
  add     snapshot the installed game (or --pack/--exe from elsewhere)
  list    the snapshots, oldest first
  diff    what changed between two snapshots (default: the last two)

Anything git can do also works, e.g.
  git -C versions diff build-27184849 build-27290801 -- data/machines/
  git -C versions log --oneline -- data/shop.toml
"""
import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dtpack  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.join(ROOT, "versions")
STEAMAPPS = os.path.expanduser("~/.local/share/Steam/steamapps")
GAME = os.environ.get("DIRTTOWN_GAME_DIR", os.path.join(STEAMAPPS, "common", "Dirt Town"))
MANIFEST = os.path.join(STEAMAPPS, "appmanifest_5275590.acf")
TEXT_EXT = {"toml", "md", "txt", "json", "csv", "hlsl", "glsl", "ini", "cfg", "xml"}


def die(msg):
    sys.exit(f"dtversions: {msg}")


def git(*args, capture=False, check=True):
    r = subprocess.run(["git", "-C", REPO, *args], check=False, text=True,
                       capture_output=capture)
    if check and r.returncode:
        die(f"git {' '.join(args)} failed" + (f":\n{r.stderr}" if capture else ""))
    return r.stdout if capture else r.returncode


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def steam_build():
    """(buildid, beta branch or 'public') from the Steam app manifest."""
    try:
        text = open(MANIFEST).read()
    except OSError:
        return None, None
    m = re.search(r'"buildid"\s+"(\d+)"', text)
    b = re.search(r'"BetaKey"\s+"([^"]+)"', text)
    return (m.group(1) if m else None), (b.group(1) if b else "public")


def ensure_repo():
    if os.path.isdir(os.path.join(REPO, ".git")):
        return
    os.makedirs(REPO, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", REPO], check=True)
    git("config", "user.name", "dtversions")
    git("config", "user.email", "dtversions@localhost")
    git("config", "core.quotepath", "false")
    with open(os.path.join(REPO, ".gitattributes"), "w") as f:
        f.write("* -text\n*.toml text diff\n*.md text diff\n*.txt text diff\n")
    git("add", ".gitattributes")
    git("commit", "-q", "-m", "snapshots of Dirt Town builds (local only, game files)")


def exe_strings(exe):
    out = subprocess.run(["strings", "-a", "-n", "6", exe], check=True,
                         capture_output=True, text=True, errors="replace").stdout
    wide = subprocess.run(["strings", "-a", "-n", "6", "-e", "l", exe], check=True,
                          capture_output=True, text=True, errors="replace").stdout
    return "\n".join(sorted(set(out.splitlines()) | set(wide.splitlines()))) + "\n"


def cmd_add(a):
    buildid, branch = steam_build()
    pack = a.pack or os.path.join(GAME, "data.pack")
    exe = None if a.no_exe else (a.exe or os.path.join(GAME, "dirttown.exe"))
    if a.pack and not a.build:
        die("--pack from elsewhere needs --build (the Steam build id it came from)")
    build = a.build or buildid
    branch = a.branch or (branch if not a.pack else "public")
    if not build:
        die("no build id; pass --build")
    tag = f"build-{build}"
    ensure_repo()
    if git("rev-parse", "-q", "--verify", f"refs/tags/{tag}", check=False, capture=True):
        die(f"{tag} already exists (git -C versions tag -d {tag} to redo it)")
    head = os.path.join(GAME, "data.pack.modinfo")
    if not a.pack and os.path.exists(head):
        info = open(head).read()
        h = sha256(pack)
        if f"installed_sha256 = {h}" in info:
            die("the installed data.pack is a modded build; restore the shipped pack first "
                "(tools/dtmod.py restore) or pass --pack")

    # Start from an empty tree so deleted files show as deleted.
    for name in os.listdir(REPO):
        if name not in (".git", ".gitattributes"):
            p = os.path.join(REPO, name)
            shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)

    dtpack.unpack(argparse.Namespace(pack=pack, out=os.path.join(REPO, "data")))
    files = [f"data.pack  {sha256(pack)}  {os.path.getsize(pack)}"]
    if exe:
        os.makedirs(os.path.join(REPO, "exe"))
        with open(os.path.join(REPO, "exe", "strings.txt"), "w") as f:
            f.write(exe_strings(exe))
        gdir = os.path.dirname(exe)
        for root, _, names in os.walk(gdir):
            for n in sorted(names):
                p = os.path.join(root, n)
                rel = os.path.relpath(p, gdir)
                if rel.startswith("data.pack") or rel.endswith(".cache"):
                    continue
                files.append(f"{rel}  {sha256(p)}  {os.path.getsize(p)}")
        lic = os.path.join(gdir, "THIRD-PARTY-LICENSES.md")
        if os.path.exists(lic):
            shutil.copy(lic, REPO)
        with open(os.path.join(REPO, "exe", "files.txt"), "w") as f:
            f.write("\n".join(sorted(files)) + "\n")

    git("add", "-A")
    msg = f"build {build} ({branch})" + ("" if exe else ", data.pack only")
    git("commit", "-q", "--allow-empty", "-m", msg)
    git("tag", tag)
    print(f"snapshot {tag}: {msg}")


def tags():
    out = git("tag", "--sort=creatordate", "-l", "build-*", capture=True)
    return out.split()


def cmd_list(a):
    if not os.path.isdir(os.path.join(REPO, ".git")):
        die("no snapshots yet; run: tools/dtversions.py add")
    for t in tags():
        print(f"{t:16s} " + git("log", "-1", "--format=%s", t, capture=True).strip())


def resolve(ref):
    return ref if ref.startswith("build-") or not ref.isdigit() else f"build-{ref}"


def cmd_diff(a):
    ts = tags()
    old = resolve(a.old) if a.old else (ts[-2] if len(ts) > 1 else die("need two snapshots"))
    new = resolve(a.new) if a.new else ts[-1]
    paths = ["--", *a.paths] if a.paths else []
    status = git("diff", "--name-status", "-M", old, new, *paths, capture=True).splitlines()
    nums = {}
    for line in git("diff", "--numstat", "-M", old, new, *paths, capture=True).splitlines():
        add, rem, name = line.split("\t", 2)
        nums[name.split(" => ")[-1].strip("{}")] = (add, rem)
    if not status:
        print(f"{old} -> {new}: no changes")
        return
    groups = {"A": [], "D": [], "M": [], "R": []}
    for line in status:
        parts = line.split("\t")
        k = parts[0][0]
        groups.setdefault(k, []).append(parts[1:])
    print(f"{old} -> {new}")
    titles = {"A": "added", "D": "removed", "M": "changed", "R": "renamed"}
    for k in ("M", "A", "D", "R"):
        if not groups.get(k):
            continue
        print(f"\n{titles[k]} ({len(groups[k])}):")
        for p in groups[k]:
            name = p[-1]
            add, rem = nums.get(name, ("-", "-"))
            what = "binary" if add == "-" else f"+{add} -{rem}"
            label = " -> ".join(p)
            print(f"  {label:60s} {what}")
    if a.patch:
        print(flush=True)
        textual = [p[-1] for k in ("M", "A", "R") for p in groups.get(k, [])
                   if nums.get(p[-1], ("-",))[0] != "-"
                   and (a.all or p[-1] != "exe/strings.txt")]
        if textual:
            subprocess.run(["git", "-C", REPO, "--no-pager", "diff", "-M", "--color=auto",
                            old, new, "--", *textual])
    else:
        print(f"\nfull text diffs: tools/dtversions.py diff {old} {new} -p [PATH...]")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("add", help="snapshot a build")
    p.add_argument("--pack", help="data.pack to snapshot (default: the installed one)")
    p.add_argument("--exe", help="dirttown.exe to snapshot (default: the installed one)")
    p.add_argument("--no-exe", action="store_true", help="pack only (old build, exe gone)")
    p.add_argument("--build", help="Steam build id (default: from the app manifest)")
    p.add_argument("--branch", help="Steam branch (default: from the app manifest)")
    p.set_defaults(fn=cmd_add)
    p = sub.add_parser("list", help="list snapshots")
    p.set_defaults(fn=cmd_list)
    p = sub.add_parser("diff", help="changes between two snapshots")
    p.add_argument("old", nargs="?", help="build id or tag (default: second newest)")
    p.add_argument("new", nargs="?", help="build id or tag (default: newest)")
    p.add_argument("paths", nargs="*", help="limit to these paths (e.g. data/machines)")
    p.add_argument("-p", "--patch", action="store_true", help="show text diffs too")
    p.add_argument("--all", action="store_true", help="with -p, include exe/strings.txt")
    p.set_defaults(fn=cmd_diff)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
