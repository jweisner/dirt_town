#!/usr/bin/env python3
"""Build and install Dirt Town mods.

Layout (relative to the workspace, the parent of tools/):
  data.pack          the shipped pack (the base everything is built from)
  extracted/         the base pack unpacked, for reference; never edited
  mods/<name>/...    a mod: replacement or new files at their pack paths,
                     e.g. mods/magenta-sky/look.toml. Folders starting with
                     "_" or "." are disabled. Enabled mods apply in name order;
                     two enabled mods may not touch the same file.
  build/data.pack    the last built pack, build/manifest.json describes it

Commands:
  status             what is installed, which mods are enabled
  new MOD PATH...    start a mod by copying base files into mods/MOD/
  diff [MOD]         show each mod's changes against the base files
  build              build build/data.pack from the base pack + enabled mods
  install            build, then copy it into the game folder
  restore            put the shipped pack back in the game folder
  rebase             after a Steam update: adopt the new pack as the base
  export MOD         package a mod for other players: a .dtpatch (only the
                     changed settings, no game files) plus the Windows
                     installer, zipped into dist/MOD.zip

The game folder defaults to the Steam library path; override with
DIRTTOWN_GAME_DIR.
"""
import argparse, difflib, hashlib, json, os, shutil, sys, tempfile, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dtpack  # noqa: E402
import dtpatch  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = os.path.join(ROOT, "data.pack")
EXTRACTED = os.path.join(ROOT, "extracted")
MODS = os.path.join(ROOT, "mods")
BUILD = os.path.join(ROOT, "build")
BUILT = os.path.join(BUILD, "data.pack")
MANIFEST = os.path.join(BUILD, "manifest.json")
GAME = os.environ.get("DIRTTOWN_GAME_DIR",
                      os.path.expanduser("~/.local/share/Steam/steamapps/common/Dirt Town"))
INSTALLED = os.path.join(GAME, "data.pack")
BACKUP = os.path.join(GAME, "data.pack.orig")
MODINFO = os.path.join(GAME, "data.pack.modinfo")
INSTALLER = os.path.join(ROOT, "installer", "DirtTownModInstaller")
DIST = os.path.join(ROOT, "dist")


def write_modinfo(orig_sha, installed_sha, mods):
    """Shared record with the Windows installer: what data.pack.orig and data.pack are."""
    with open(MODINFO, "w") as f:
        f.write("# Written by the Dirt Town mod tools. data.pack.orig is the game's own data.pack.\n"
                f"orig_sha256 = {orig_sha}\ninstalled_sha256 = {installed_sha}\nmods = {mods}\n"
                f"by = dtmod.py\nwhen = {time.strftime('%Y-%m-%d %H:%M:%S')}\n")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_manifest():
    try:
        with open(MANIFEST) as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def enabled_mods():
    if not os.path.isdir(MODS):
        return []
    return sorted(d for d in os.listdir(MODS)
                  if os.path.isdir(os.path.join(MODS, d)) and d[0] not in "_.")


def mod_files(mod):
    """Pack-relative paths of every file in a mod."""
    top = os.path.join(MODS, mod)
    out = []
    for root, dirs, files in os.walk(top):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for fn in files:
            if fn.startswith(".") or fn.endswith("~"):
                continue
            out.append(os.path.relpath(os.path.join(root, fn), top).replace(os.sep, "/"))
    return sorted(out)


def overlay(mods):
    """Map pack path -> source file for the enabled mods; die on conflicts."""
    owner, src = {}, {}
    for mod in mods:
        for rel in mod_files(mod):
            if rel in owner:
                sys.exit(f"conflict: {rel} is in both mods/{owner[rel]} and mods/{mod}")
            owner[rel] = mod
            src[rel] = os.path.join(MODS, mod, rel)
    return owner, src


def game_running():
    """True if a process is running dirttown.exe.

    Checks only each process's program (argv[0]), not its whole command
    line: a shell whose command merely mentions dirttown.exe must not count.
    """
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                argv0 = f.read().split(b"\0", 1)[0].decode(errors="replace")
        except OSError:
            continue
        if argv0.replace("\\", "/").rsplit("/", 1)[-1].lower() == "dirttown.exe":
            return True
    return False


def classify(h, base_h, manifest):
    if h == base_h:
        return "shipped pack (no mods)"
    if manifest and h == manifest["sha256"]:
        mods = ", ".join(manifest["mods"]) or "no mods"
        return f"modded build from {manifest['built']} ({mods})"
    return "UNKNOWN (probably a Steam update; run `dtmod.py rebase`)"


def require_base():
    for p in (BASE, EXTRACTED):
        if not os.path.exists(p):
            sys.exit(f"missing {p}")


def check_game_dir(allow_unknown=False):
    """Refuse to touch the game folder unless the installed pack is one we know."""
    if not os.path.isfile(INSTALLED):
        sys.exit(f"no data.pack in {GAME} (set DIRTTOWN_GAME_DIR?)")
    if game_running():
        sys.exit("Dirt Town is running; close it first")
    base_h = sha256(BASE)
    h = sha256(INSTALLED)
    manifest = load_manifest()
    known = h == base_h or (manifest and h == manifest["sha256"])
    if not known and not allow_unknown:
        sys.exit("the installed data.pack is neither the base pack nor our last build.\n"
                 "If Steam updated the game, run `dtmod.py rebase` first.")
    if not os.path.exists(BACKUP):
        if h != base_h:
            sys.exit(f"no {BACKUP} and the installed pack is modded; not guessing")
        shutil.copy2(INSTALLED, BACKUP)
        print(f"backed up shipped pack to {BACKUP}")
    elif sha256(BACKUP) != base_h:
        sys.exit(f"{BACKUP} does not match the base pack; check it by hand")
    return base_h


def copy_into_game(src):
    tmp = INSTALLED + ".tmp"
    shutil.copyfile(src, tmp)
    os.chmod(tmp, 0o755)
    os.replace(tmp, INSTALLED)


# ---------------------------------------------------------------- commands

def cmd_status(args):
    require_base()
    base_h = sha256(BASE)
    manifest = load_manifest()
    print(f"game folder: {GAME}")
    if os.path.isfile(INSTALLED):
        print(f"installed:   {classify(sha256(INSTALLED), base_h, manifest)}")
    else:
        print("installed:   no data.pack found")
    print(f"backup:      {'ok' if os.path.exists(BACKUP) and sha256(BACKUP) == base_h else 'MISSING or different'}")
    print(f"game:        {'running' if game_running() else 'not running'}")
    mods = enabled_mods()
    disabled = sorted(d for d in os.listdir(MODS) if d[0] in "_" ) if os.path.isdir(MODS) else []
    print(f"enabled:     {', '.join(mods) or '(none)'}")
    if disabled:
        print(f"disabled:    {', '.join(disabled)}")
    base_names = set(open(os.path.join(EXTRACTED, ".dtpack-order")).read().split())
    for mod in mods:
        for rel in mod_files(mod):
            tag = "replace" if rel in base_names else "NEW"
            print(f"  {mod}: {tag} {rel}")
    if manifest:
        stale = manifest["mods"] != mods or any(
            os.path.getmtime(os.path.join(MODS, m, r)) > manifest["time"]
            for m in mods for r in mod_files(m))
        print(f"last build:  {manifest['built']}{' (out of date)' if stale else ''}")


def cmd_new(args):
    require_base()
    top = os.path.join(MODS, args.mod)
    for rel in args.paths:
        rel = rel.strip("/")
        src = os.path.join(EXTRACTED, rel)
        if not os.path.isfile(src):
            sys.exit(f"not in the base pack: {rel}")
        dst = os.path.join(top, rel)
        if os.path.exists(dst):
            print(f"exists, left alone: {dst}")
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        print(f"copied {rel} -> {os.path.relpath(dst, ROOT)}")


def cmd_diff(args):
    require_base()
    mods = [args.mod] if args.mod else enabled_mods()
    for mod in mods:
        for rel in mod_files(mod):
            a = os.path.join(EXTRACTED, rel)
            b = os.path.join(MODS, mod, rel)
            if not os.path.exists(a):
                print(f"=== {mod}: NEW {rel}")
                continue
            try:
                la = open(a, encoding="utf-8").read().splitlines(keepends=True)
                lb = open(b, encoding="utf-8").read().splitlines(keepends=True)
            except UnicodeDecodeError:
                same = sha256(a) == sha256(b)
                print(f"=== {mod}: binary {rel} ({'unchanged' if same else 'changed'})")
                continue
            sys.stdout.writelines(difflib.unified_diff(
                la, lb, f"base/{rel}", f"{mod}/{rel}"))


def build():
    require_base()
    mods = enabled_mods()
    owner, src = overlay(mods)
    data, _, version, ents = dtpack.read_index(BASE)
    base_names = {e[0] for e in ents}

    def items():
        for name, flags, off, raw, stored in ents:
            if name in src:
                content = open(src[name], "rb").read()
                f, blob = dtpack.encode(name, content)
                yield name, f, len(content), blob
            else:
                # untouched file: reuse the shipped compressed bytes as-is
                yield name, flags, raw, dtpack.stored_blob(data, off, stored)
        for name in sorted(n for n in src if n not in base_names):
            content = open(src[name], "rb").read()
            f, blob = dtpack.encode(name, content)
            yield name, f, len(content), blob

    os.makedirs(BUILD, exist_ok=True)
    tmp = BUILT + ".tmp"
    n, size = dtpack.write_pack(tmp, items())
    os.replace(tmp, BUILT)
    manifest = {
        "built": time.strftime("%Y-%m-%d %H:%M:%S"),
        "time": time.time(),
        "base_sha256": sha256(BASE),
        "sha256": sha256(BUILT),
        "mods": mods,
        "files": {rel: owner[rel] for rel in sorted(owner)},
    }
    with open(MANIFEST, "w") as f:
        json.dump(manifest, f, indent=2)
    print(f"built {BUILT}: {n} files, {len(owner)} from mods ({', '.join(mods) or 'none'})")
    return manifest


def verify(manifest):
    """Unpack the build and check every file against its expected source."""
    _, src = overlay(manifest["mods"])
    data, _, _, ents = dtpack.read_index(BUILT)
    import zlib
    for name, flags, off, raw, stored in ents:
        blob = dtpack.stored_blob(data, off, stored)
        if flags == 1:
            blob = zlib.decompressobj(-15).decompress(blob)
        expect = open(src.get(name) or os.path.join(EXTRACTED, name), "rb").read()
        if blob != expect or len(blob) != raw:
            sys.exit(f"verify FAILED on {name}")
    print(f"verified {len(ents)} files")


def cmd_build(args):
    m = build()
    verify(m)


def cmd_install(args):
    check_game_dir()
    m = build()
    verify(m)
    copy_into_game(BUILT)
    if sha256(INSTALLED) != m["sha256"]:
        sys.exit("installed pack does not match the build; restore with `dtmod.py restore`")
    write_modinfo(m["base_sha256"], m["sha256"], ", ".join(m["mods"]))
    print(f"installed into {GAME}")


def cmd_restore(args):
    base_h = check_game_dir()
    copy_into_game(BASE)
    if sha256(INSTALLED) != base_h:
        sys.exit("restore did not verify; copy data.pack.orig back by hand")
    write_modinfo(base_h, base_h, "")
    print("restored the shipped pack")


def cmd_rebase(args):
    require_base()
    if game_running():
        sys.exit("Dirt Town is running; close it first")
    base_h = sha256(BASE)
    h = sha256(INSTALLED)
    manifest = load_manifest()
    if h == base_h:
        sys.exit("installed pack is already the base; nothing to do")
    if manifest and h == manifest["sha256"]:
        sys.exit("installed pack is our own modded build, not a game update.\n"
                 "To pick up a Steam update, let Steam replace it (Verify integrity), then rerun.")
    # unpack the new pack beside the old extraction, then compare what mods touch
    new_dir = tempfile.mkdtemp(prefix="extracted.new.", dir=ROOT)
    dtpack.unpack(argparse.Namespace(pack=INSTALLED, out=new_dir))
    touched = {}
    if os.path.isdir(MODS):
        for mod in sorted(os.listdir(MODS)):
            if os.path.isdir(os.path.join(MODS, mod)):
                for rel in mod_files(mod):
                    touched.setdefault(rel, []).append(mod)
    changed = []
    for rel, mods in sorted(touched.items()):
        old, new = os.path.join(EXTRACTED, rel), os.path.join(new_dir, rel)
        if os.path.exists(old) != os.path.exists(new) or (
                os.path.exists(old) and sha256(old) != sha256(new)):
            changed.append((rel, mods))
    stamp = time.strftime("%Y%m%d-%H%M%S")
    old_root = os.path.join(ROOT, f"base-{stamp}")
    os.makedirs(old_root)
    os.replace(BASE, os.path.join(old_root, "data.pack"))
    os.replace(EXTRACTED, os.path.join(old_root, "extracted"))
    shutil.copy2(INSTALLED, BASE)
    os.replace(new_dir, EXTRACTED)
    shutil.copy2(INSTALLED, BACKUP)
    print(f"new base adopted; previous base kept in {os.path.relpath(old_root, ROOT)}/")
    if changed:
        print("the update changed files your mods replace; merge these by hand:")
        for rel, mods in changed:
            print(f"  {rel}  ({', '.join(mods)})")
            print(f"    diff -u {os.path.relpath(old_root, ROOT)}/extracted/{rel} extracted/{rel}")
    else:
        print("no file that a mod replaces was changed by the update")


def cmd_export(args):
    require_base()
    mod = args.mod
    top = os.path.join(MODS, mod)
    if not os.path.isdir(top):
        sys.exit(f"no mod folder {top}")
    files, copies, notes = {}, [], []
    for rel in mod_files(mod):
        src, base = os.path.join(top, rel), os.path.join(EXTRACTED, rel)
        if rel.endswith(".toml") and os.path.exists(base):
            a = open(base, encoding="utf-8").read()
            b = open(src, encoding="utf-8").read()
            try:
                ops = dtpatch.diff_to_ops(a, b, rel)
            except dtpatch.PatchError as e:
                sys.exit(f"cannot express {rel} as a patch: {e}")
            if dtpatch.apply_ops(a, ops, warn=lambda m: None) != b:
                sys.exit(f"{rel}: the patch does not reproduce the mod exactly; not exporting")
            if ops:
                files[rel] = ops
        else:
            files[rel] = [{"op": "replace"}]
            copies.append(rel)
            if os.path.exists(base):
                notes.append(f"{rel} replaces a game file whole: the download will include it")
    if not files:
        sys.exit(f"mods/{mod} changes nothing")
    text = dtpatch.write({"name": mod, "description": args.description}, files)
    # round trip: parse what we wrote and check it rebuilds every file
    _, parsed = dtpatch.parse(text)
    for rel, ops in parsed.items():
        if ops and ops[0]["op"] != "replace":
            a = open(os.path.join(EXTRACTED, rel), encoding="utf-8").read()
            if dtpatch.apply_ops(a, ops, warn=lambda m: None) != open(os.path.join(top, rel), encoding="utf-8").read():
                sys.exit(f"{rel}: written patch does not round-trip; not exporting")
    out = os.path.join(args.out or DIST, mod)
    if os.path.isdir(out):
        shutil.rmtree(out)
    os.makedirs(out)
    with open(os.path.join(out, f"{mod}.dtpatch"), "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    for rel in copies:
        dst = os.path.join(out, f"{mod}-files", rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(top, rel), dst)
    exe = build_installer()
    shutil.copy2(exe, os.path.join(out, "DirtTownModInstaller.exe"))
    with open(os.path.join(out, "README.txt"), "w", encoding="utf-8", newline="\r\n") as f:
        f.write(INSTALL_README.format(mod=mod, desc=args.description or ""))
    zpath = shutil.make_archive(os.path.join(args.out or DIST, mod), "zip", out)
    print(text)
    for n in notes:
        print(f"note: {n}")
    print(f"packaged {zpath}")


INSTALL_README = """{mod}: a Dirt Town mod
{desc}

Install
  1. Close Dirt Town.
  2. Unzip this folder anywhere.
  3. Double-click DirtTownModInstaller.exe and choose 1.
     It finds Dirt Town through Steam, keeps a copy of the original
     data.pack as data.pack.orig, and changes only the settings this mod
     lists in {mod}.dtpatch.

Windows may warn that the program is from an unknown publisher: choose
"More info", then "Run anyway".

Remove
  Run DirtTownModInstaller.exe again and choose 2. Or, in Steam:
  Dirt Town > Properties > Installed Files > Verify integrity of game files.

After a Dirt Town update
  Steam replaces data.pack, which removes the mod. Run the installer again.
"""


def build_installer():
    import subprocess
    exe = os.path.join(INSTALLER, "bin", "Release", "net48", "DirtTownModInstaller.exe")
    r = subprocess.run(["dotnet", "build", "-c", "Release", "-nologo", "-v", "q"], cwd=INSTALLER,
                       capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(exe):
        sys.exit("building the installer failed:\n" + r.stdout[-2000:] + r.stderr[-2000:])
    return exe


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(required=True, metavar="command")
    sp.add_parser("status", help="show what is installed").set_defaults(fn=cmd_status)
    a = sp.add_parser("new", help="copy base files into a mod")
    a.add_argument("mod"); a.add_argument("paths", nargs="+"); a.set_defaults(fn=cmd_new)
    a = sp.add_parser("diff", help="show mod changes against base")
    a.add_argument("mod", nargs="?"); a.set_defaults(fn=cmd_diff)
    sp.add_parser("build", help="build build/data.pack").set_defaults(fn=cmd_build)
    sp.add_parser("install", help="build and install into the game").set_defaults(fn=cmd_install)
    sp.add_parser("restore", help="reinstall the shipped pack").set_defaults(fn=cmd_restore)
    sp.add_parser("rebase", help="adopt a Steam-updated pack as the base").set_defaults(fn=cmd_rebase)
    a = sp.add_parser("export", help="package a mod as a .dtpatch + Windows installer")
    a.add_argument("mod"); a.add_argument("-d", "--description", default="")
    a.add_argument("-o", "--out", help="output folder (default dist/)"); a.set_defaults(fn=cmd_export)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
