#!/usr/bin/env python3
"""Build, install, package and release Dirt Town mods.

Layout (relative to the workspace, the parent of tools/):
  data.pack          the shipped pack (the base everything is built from)
  extracted/         the base pack unpacked, for reference; never edited
  mods/<name>/<name>.dtpatch
                     a mod: edits to the shipped files (format in
                     tools/dtpatch.py). Only patches are committed, never game
                     files. Folders starting with "_" or "." are disabled;
                     enabled mods apply in name order, each on top of the last.
  mods/<name>/<name>-files/<path>
                     the mod's own assets, for `replace` lines
  mods/<name>/<path> working copies made by `new` (gitignored). Edit them,
                     then `convert` turns them into patch lines.
  build/data.pack    the last built pack, build/manifest.json describes it
  dist/              packaged mods (zip with patch + Windows installer)

Commands:
  status                 what is installed, which mods are enabled
  new MOD [PATH...]      create mods/MOD/MOD.dtpatch if needed; copy each PATH,
                         with the mod applied, into mods/MOD/ to edit
  convert MOD            turn edited working copies into patch lines (and
                         delete the copies)
  diff [MOD]             show what each mod changes in the shipped files
  build                  build build/data.pack from the base pack + mods
  install                build, then copy it into the game folder
  restore                put the shipped pack back in the game folder
  rebase                 after a Steam update: adopt the new pack as the base
  package MOD            zip the mod for players: dist/MOD-VERSION.zip
  release MOD VERSION    set the version, commit, tag MOD-vVERSION, push,
                         package, publish a GitHub release, check the download

The game folder defaults to the Steam library path; override with
DIRTTOWN_GAME_DIR.
"""
import argparse, difflib, hashlib, json, os, re, shutil, subprocess, sys, tempfile, time, zipfile, zlib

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
STEAM_MANIFEST = os.path.normpath(os.path.join(GAME, "..", "..", "appmanifest_5275590.acf"))
BASE_BUILD = os.path.join(ROOT, "data.pack.build")
INSTALLER = os.path.join(ROOT, "installer", "DirtTownModInstaller")
DIST = os.path.join(ROOT, "dist")
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def die(msg):
    sys.exit(msg)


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


def write_modinfo(orig_sha, installed_sha, mods):
    """Shared record with the Windows installer: what data.pack.orig and data.pack are."""
    with open(MODINFO, "w") as f:
        f.write("# Written by the Dirt Town mod tools. data.pack.orig is the game's own data.pack.\n"
                f"orig_sha256 = {orig_sha}\ninstalled_sha256 = {installed_sha}\nmods = {mods}\n"
                f"by = dtmod.py\nwhen = {time.strftime('%Y-%m-%d %H:%M:%S')}\n")


def read_modinfo():
    """The record write_modinfo (or the Windows installer) left, as a dict; {} if none."""
    try:
        with open(MODINFO) as f:
            return dict(l.split(" = ", 1) for l in f.read().splitlines()
                        if " = " in l and not l.startswith("#"))
    except FileNotFoundError:
        return {}


def installed_by_us(h, base_h):
    """True when the installed pack (hash h) is a build we installed on this base,
    even if a later `build` replaced the manifest."""
    info = read_modinfo()
    return info.get("installed_sha256") == h and info.get("orig_sha256") == base_h


def base_build():
    """Steam build id of the base pack. Recorded in data.pack.build (with the
    base's sha256) the first time the game folder shows that the installed
    game is the base build: Steam's pack, or a build we made from it."""
    base_h = sha256(BASE)
    try:
        bid, h = open(BASE_BUILD).read().split()
        if h == base_h:
            return bid
    except (FileNotFoundError, ValueError):
        pass
    inst_h = sha256(INSTALLED) if os.path.isfile(INSTALLED) else None
    manifest = load_manifest()
    if not (inst_h == base_h or (manifest and inst_h == manifest["sha256"])
            or installed_by_us(inst_h, base_h)):
        die("cannot tell which game build the base pack is: the installed pack is neither the\n"
            "base nor our build. If Steam updated the game, run `dtmod.py rebase` first.")
    try:
        m = re.search(r'"buildid"\s+"(\d+)"', open(STEAM_MANIFEST).read())
    except FileNotFoundError:
        m = None
    if not m:
        die(f"no buildid in {STEAM_MANIFEST}")
    with open(BASE_BUILD, "w") as f:
        f.write(f"{m.group(1)} {base_h}\n")
    return m.group(1)


def require_base():
    for p in (BASE, EXTRACTED):
        if not os.path.exists(p):
            die(f"missing {p}")


# ------------------------------------------------------------------- mods

def patch_path(mod):
    return os.path.join(MODS, mod, f"{mod}.dtpatch")


def files_dir(mod):
    return os.path.join(MODS, mod, f"{mod}-files")


def all_mods():
    if not os.path.isdir(MODS):
        return []
    return sorted(d for d in os.listdir(MODS) if os.path.isfile(patch_path(d)))


def enabled_mods():
    return [m for m in all_mods() if m[0] not in "_."]


def load_patch(mod):
    try:
        return dtpatch.parse(open(patch_path(mod), encoding="utf-8").read())
    except FileNotFoundError:
        die(f"no {os.path.relpath(patch_path(mod), ROOT)}")
    except dtpatch.PatchError as e:
        die(f"{mod}: {e}")


def save_patch(mod, meta, files):
    with open(patch_path(mod), "w", encoding="utf-8", newline="\n") as f:
        f.write(dtpatch.write(meta, files))


def working_copies(mod):
    """Game-path files in a mod folder other than its patch and -files/ (made by `new`)."""
    top, out = os.path.join(MODS, mod), []
    for root, dirs, files in os.walk(top):
        dirs[:] = [d for d in dirs if not d.startswith(".") and
                   os.path.join(root, d) != files_dir(mod)]
        for fn in files:
            rel = os.path.relpath(os.path.join(root, fn), top).replace(os.sep, "/")
            if rel != f"{mod}.dtpatch" and not fn.startswith(".") and not fn.endswith("~"):
                out.append(rel)
    return sorted(out)


def shipped(rel):
    p = os.path.join(EXTRACTED, rel)
    return open(p, "rb").read() if os.path.exists(p) else None


def apply_mod(mod, contents, warn=print):
    """Apply one mod's patch on top of `contents` (rel -> bytes; shipped if absent)."""
    _, files = load_patch(mod)
    for rel, ops in files.items():
        if any(op["op"] == "replace" for op in ops):
            src = os.path.join(files_dir(mod), rel)
            if not os.path.exists(src):
                die(f"{mod}: replace {rel} but {os.path.relpath(src, ROOT)} is missing")
            contents[rel] = open(src, "rb").read()
            continue
        cur = contents.get(rel, shipped(rel))
        if cur is None:
            die(f"{mod}: the game has no file {rel}")
        try:
            if rel.endswith(".mesh"):
                contents[rel] = dtpatch.apply_mesh_ops(cur, ops, warn=lambda m: warn(f"{mod}: {m.strip()}"))
                far = rel[:-5] + ".coarse"
                old_far = contents.get(far, shipped(far))
                if old_far is not None:
                    stamped = dtpatch.restamp_coarse(old_far, cur, contents[rel])
                    if stamped:
                        contents[far] = stamped
                    else:
                        warn(f"{mod}: {far} was not made for {rel}; left alone")
                continue
            new = dtpatch.apply_ops(cur.decode("utf-8"), ops, warn=lambda m: warn(f"{mod}: {m.strip()}"))
        except dtpatch.PatchError as e:
            die(f"{mod}: {rel}: {e}")
        contents[rel] = new.encode("utf-8")
    return files


def mod_contents(mods, warn=print):
    """Files changed by the given mods, applied in order: (contents, owners)."""
    contents, owners = {}, {}
    for mod in mods:
        if working_copies(mod):
            die(f"{mod} has working copies ({', '.join(working_copies(mod))}); "
                f"run `dtmod.py convert {mod}` first")
        for rel in apply_mod(mod, contents, warn):
            owners.setdefault(rel, []).append(mod)
    return contents, owners


# ------------------------------------------------------------------- game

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
    if installed_by_us(h, base_h):
        info = read_modinfo()
        return f"modded build from {info.get('when')} ({info.get('mods') or 'no mods'}), older than the last build"
    return "UNKNOWN (probably a Steam update; run `dtmod.py rebase`)"


def check_game_dir():
    """Refuse to touch the game folder unless the installed pack is one we know."""
    if not os.path.isfile(INSTALLED):
        die(f"no data.pack in {GAME} (set DIRTTOWN_GAME_DIR?)")
    if game_running():
        die("Dirt Town is running; close it first")
    base_h = sha256(BASE)
    h = sha256(INSTALLED)
    manifest = load_manifest()
    if not (h == base_h or (manifest and h == manifest["sha256"])
            or installed_by_us(h, base_h)):
        die("the installed data.pack is neither the base pack nor our last build.\n"
            "If Steam updated the game, run `dtmod.py rebase` first.")
    if not os.path.exists(BACKUP):
        if h != base_h:
            die(f"no {BACKUP} and the installed pack is modded; not guessing")
        shutil.copy2(INSTALLED, BACKUP)
        print(f"backed up shipped pack to {BACKUP}")
    elif sha256(BACKUP) != base_h:
        die(f"{BACKUP} does not match the base pack; check it by hand")
    return base_h


def copy_into_game(src):
    tmp = INSTALLED + ".tmp"
    shutil.copyfile(src, tmp)
    os.chmod(tmp, 0o755)
    os.replace(tmp, INSTALLED)


# --------------------------------------------------------------- commands

def cmd_status(args):
    require_base()
    base_h = sha256(BASE)
    manifest = load_manifest()
    print(f"game folder: {GAME}")
    try:
        bb = base_build()
    except SystemExit:
        bb = "unknown (run `dtmod.py rebase`?)"
    print(f"base build:  {bb}")
    print(f"installed:   {classify(sha256(INSTALLED), base_h, manifest)}" if os.path.isfile(INSTALLED)
          else "installed:   no data.pack found")
    print(f"backup:      {'ok' if os.path.exists(BACKUP) and sha256(BACKUP) == base_h else 'MISSING or different'}")
    print(f"game:        {'running' if game_running() else 'not running'}")
    mods = enabled_mods()
    disabled = [m for m in all_mods() if m not in mods]
    print(f"enabled:     {', '.join(mods) or '(none)'}")
    if disabled:
        print(f"disabled:    {', '.join(disabled)}")
    for mod in mods:
        meta, files = load_patch(mod)
        made_for = f", made for build {meta['game']}" if meta.get("game") else ""
        print(f"  {mod} {meta.get('version', '(no version)')}{made_for}")
        for rel, ops in files.items():
            kinds = sorted({op["op"] for op in ops})
            print(f"    {rel}: {len(ops)} edit(s) ({', '.join(kinds)})")
        for rel in working_copies(mod):
            print(f"    working copy, not converted yet: {rel}")
    if manifest:
        stale = manifest["mods"] != mods or any(
            os.path.getmtime(patch_path(m)) > manifest["time"] for m in mods)
        print(f"last build:  {manifest['built']}{' (out of date)' if stale else ''}")


def cmd_new(args):
    require_base()
    mod = args.mod
    if not re.match(r"^[A-Za-z0-9_\-]+$", mod):
        die("mod names use letters, digits, - and _")
    os.makedirs(os.path.join(MODS, mod), exist_ok=True)
    if not os.path.exists(patch_path(mod)):
        save_patch(mod, {"name": mod, "version": "0.1.0", "description": ""}, {})
        print(f"created {os.path.relpath(patch_path(mod), ROOT)}")
    contents = {}
    apply_mod(mod, contents, warn=lambda m: None)
    for rel in args.paths:
        rel = rel.strip("/")
        text = contents.get(rel, shipped(rel))
        if text is None:
            die(f"not in the base pack: {rel}")
        dst = os.path.join(MODS, mod, rel)
        if os.path.exists(dst):
            print(f"exists, left alone: {os.path.relpath(dst, ROOT)}")
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        open(dst, "wb").write(text)
        print(f"working copy {os.path.relpath(dst, ROOT)} (edit it, then `dtmod.py convert {mod}`)")


def cmd_convert(args):
    require_base()
    mod = args.mod
    meta, files = load_patch(mod)
    copies = working_copies(mod)
    if not copies:
        die(f"{mod} has no working copies to convert")
    for rel in copies:
        base = shipped(rel)
        src = os.path.join(MODS, mod, rel)
        if base is None or not rel.endswith(".toml"):
            die(f"{rel}: only edits to the game's .toml files convert to patch lines; put the mod's "
                f"own assets in {os.path.relpath(files_dir(mod), ROOT)}/ and add 'replace' lines")
        a, b = base.decode("utf-8"), open(src, encoding="utf-8").read()
        try:
            ops = dtpatch.diff_to_ops(a, b, rel)
        except dtpatch.PatchError as e:
            die(f"cannot express {rel} as a patch: {e}")
        if dtpatch.apply_ops(a, ops, warn=lambda m: None) != b:
            die(f"{rel}: the patch would not reproduce your edit exactly; nothing changed")
        if ops:
            files[rel] = ops
        else:
            files.pop(rel, None)
    save_patch(mod, meta, files)
    # check the written patch reproduces every working copy, then remove them
    _, parsed = load_patch(mod)
    for rel in copies:
        got = dtpatch.apply_ops(shipped(rel).decode("utf-8"), parsed.get(rel, []), warn=lambda m: None)
        if got != open(os.path.join(MODS, mod, rel), encoding="utf-8").read():
            die(f"{rel}: written patch does not round-trip; working copies kept")
    for rel in copies:
        os.remove(os.path.join(MODS, mod, rel))
    for root, dirs, files_ in os.walk(os.path.join(MODS, mod), topdown=False):
        if root != os.path.join(MODS, mod) and not os.listdir(root):
            os.rmdir(root)
    print(open(patch_path(mod), encoding="utf-8").read())
    print(f"converted {len(copies)} working cop{'y' if len(copies) == 1 else 'ies'} into "
          f"{os.path.relpath(patch_path(mod), ROOT)}")


def cmd_diff(args):
    require_base()
    for mod in ([args.mod] if args.mod else enabled_mods()):
        contents = {}
        apply_mod(mod, contents)
        for rel, new in contents.items():
            old = shipped(rel)
            if old is None:
                print(f"=== {mod}: NEW {rel}")
                continue
            try:
                la, lb = old.decode("utf-8").splitlines(True), new.decode("utf-8").splitlines(True)
            except UnicodeDecodeError:
                print(f"=== {mod}: binary {rel} ({'unchanged' if old == new else 'replaced'})")
                continue
            sys.stdout.writelines(difflib.unified_diff(la, lb, f"shipped/{rel}", f"{mod}/{rel}"))


def build():
    require_base()
    mods = enabled_mods()
    contents, owners = mod_contents(mods)
    data, _, version, ents = dtpack.read_index(BASE)
    base_names = {e[0] for e in ents}

    def items():
        for name, flags, off, raw, stored in ents:
            if name in contents:
                f, blob = dtpack.encode(name, contents[name])
                yield name, f, len(contents[name]), blob
            else:
                # untouched file: reuse the shipped compressed bytes as-is
                yield name, flags, raw, dtpack.stored_blob(data, off, stored)
        for name in sorted(n for n in contents if n not in base_names):
            f, blob = dtpack.encode(name, contents[name])
            yield name, f, len(contents[name]), blob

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
        "files": owners,
    }
    with open(MANIFEST, "w") as f:
        json.dump(manifest, f, indent=2)
    print(f"built {os.path.relpath(BUILT, ROOT)}: {n} files, {len(contents)} changed by mods "
          f"({', '.join(mods) or 'none'})")
    return manifest, contents


def verify(contents):
    """Unpack the build and check every file against what it should hold."""
    data, _, _, ents = dtpack.read_index(BUILT)
    for name, flags, off, raw, stored in ents:
        blob = dtpack.stored_blob(data, off, stored)
        if flags == 1:
            blob = zlib.decompressobj(-15).decompress(blob)
        if blob != contents.get(name, shipped(name)) or len(blob) != raw:
            die(f"verify FAILED on {name}")
    print(f"verified {len(ents)} files")


def cmd_build(args):
    _, contents = build()
    verify(contents)


def cmd_install(args):
    check_game_dir()
    m, contents = build()
    verify(contents)
    copy_into_game(BUILT)
    if sha256(INSTALLED) != m["sha256"]:
        die("installed pack does not match the build; restore with `dtmod.py restore`")
    write_modinfo(m["base_sha256"], m["sha256"], ", ".join(m["mods"]))
    print(f"installed into {GAME}")


def cmd_restore(args):
    base_h = check_game_dir()
    copy_into_game(BASE)
    if sha256(INSTALLED) != base_h:
        die("restore did not verify; copy data.pack.orig back by hand")
    write_modinfo(base_h, base_h, "")
    print("restored the shipped pack")


def cmd_rebase(args):
    require_base()
    if game_running():
        die("Dirt Town is running; close it first")
    base_h, h, manifest = sha256(BASE), sha256(INSTALLED), load_manifest()
    if h == base_h:
        die("installed pack is already the base; nothing to do")
    if manifest and h == manifest["sha256"]:
        die("installed pack is our own modded build, not a game update.\n"
            "To pick up a Steam update, let Steam replace it (Verify integrity), then rerun.")
    new_dir = tempfile.mkdtemp(prefix="extracted.new.", dir=ROOT)
    dtpack.unpack(argparse.Namespace(pack=INSTALLED, out=new_dir))
    stamp = time.strftime("%Y%m%d-%H%M%S")
    old_root = os.path.join(ROOT, f"base-{stamp}")
    os.makedirs(old_root)
    os.replace(BASE, os.path.join(old_root, "data.pack"))
    os.replace(EXTRACTED, os.path.join(old_root, "extracted"))
    shutil.copy2(INSTALLED, BASE)
    os.replace(new_dir, EXTRACTED)
    shutil.copy2(INSTALLED, BACKUP)
    print(f"new base adopted (game build {base_build()}); previous base kept in "
          f"{os.path.relpath(old_root, ROOT)}/")
    print("checking every mod against the updated files:")
    for mod in all_mods():
        notes = []
        try:
            apply_mod(mod, {}, warn=notes.append)
        except SystemExit as e:
            print(f"  {mod}: NO LONGER APPLIES: {e}")
            continue
        print(f"  {mod}: applies" + ("" if not notes else ", with notes:"))
        for n in notes:
            print(f"    {n}")


# ------------------------------------------------------- package / release

INSTALL_README = """{mod} {version}: a Dirt Town mod
{desc}
{features}
Install
  1. Close Dirt Town.
  2. Double-click DirtTownModInstaller.exe and choose 1. You can run it
     straight from the zip; it has the mod built in.
     It finds Dirt Town through Steam, keeps a copy of the original
     data.pack as data.pack.orig, and changes only the settings this mod
     lists in {mod}.dtpatch (plain text, for reading; the installer shows
     each change as it makes it).

Windows may warn that the program is from an unknown publisher: choose
"More info", then "Run anyway".

Remove
  Run DirtTownModInstaller.exe again and choose 2. Or, in Steam:
  Dirt Town > Properties > Installed Files > Verify integrity of game files.

Updates
  Each time you install, the installer downloads the newest release of the
  mod from GitHub if there is one. It also checks that your Dirt Town version
  is the one the mod was made for, and asks before installing if it is not.

After a Dirt Town update
  Steam replaces data.pack, which removes the mod. Run the installer again.
"""


def build_installer(bundle=None):
    """Build the installer; with `bundle` (a zip of NAME.dtpatch + NAME-files/) the mod is
    built into the exe, so it works on its own (e.g. run straight from the download zip)."""
    exe = os.path.join(INSTALLER, "bin", "Release", "net48", "DirtTownModInstaller.exe")
    cmd = ["dotnet", "build", "-c", "Release", "-nologo", "-v", "q", "--no-incremental",
           f"-p:ModBundle={os.path.abspath(bundle) if bundle else ''}"]
    r = subprocess.run(cmd, cwd=INSTALLER, capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(exe):
        die("building the installer failed:\n" + r.stdout[-2000:] + r.stderr[-2000:])
    return exe


def package(mod):
    """Write dist/MOD-VERSION.zip; returns (zip path, meta, files)."""
    require_base()
    meta, files = load_patch(mod)
    if not files:
        die(f"{mod} changes nothing")
    if working_copies(mod):
        die(f"{mod} has working copies; run `dtmod.py convert {mod}` first")
    notes = []
    apply_mod(mod, {}, warn=notes.append)
    if notes:
        die(f"{mod} no longer matches the shipped files cleanly:\n  " + "\n  ".join(notes))
    version = meta.get("version") or die(f"{mod} has no version: line")
    stage = os.path.join(DIST, f"{mod}-{version}")
    if os.path.isdir(stage):
        shutil.rmtree(stage)
    os.makedirs(stage)
    meta["game"] = base_build()
    with open(os.path.join(stage, f"{mod}.dtpatch"), "w", encoding="utf-8", newline="\n") as f:
        f.write(dtpatch.write(meta, files))
    for rel, ops in files.items():
        if any(op["op"] == "replace" for op in ops):
            dst = os.path.join(stage, f"{mod}-files", rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(os.path.join(files_dir(mod), rel), dst)
    # The patch stays in the zip: installers download release zips and read it from there
    # (1.1.0 needs it), and players can read it. The exe carries its own copy too.
    with tempfile.TemporaryDirectory() as td:
        bundle = os.path.join(td, "mod.zip")
        with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as z:
            for root, _, names in os.walk(stage):
                for n in sorted(names):
                    full = os.path.join(root, n)
                    z.write(full, os.path.relpath(full, stage).replace(os.sep, "/"))
        shutil.copy2(build_installer(bundle), os.path.join(stage, "DirtTownModInstaller.exe"))
    with open(os.path.join(stage, "README.txt"), "w", encoding="utf-8", newline="\r\n") as f:
        feats = "".join(f"\n  - {x}" for x in meta.get("feature", []))
        f.write(INSTALL_README.format(mod=mod, version=version, desc=meta.get("description", ""),
                                      features=f"\nFeatures{feats}\n" if feats else ""))
    zpath = shutil.make_archive(stage, "zip", stage)
    return zpath, meta, files


def cmd_package(args):
    zpath, _, _ = package(args.mod)
    print(f"packaged {os.path.relpath(zpath, ROOT)}")


def previous_release(mod, version):
    """(version, meta) of the newest released tag below VERSION, or (None, None)."""
    key = lambda v: tuple(int(x) for x in v.split("."))
    vers = [t[len(mod) + 2:] for t in git("tag", "--list", f"{mod}-v*").split()]
    vers = [v for v in vers if SEMVER.match(v) and key(v) < key(version)]
    if not vers:
        return None, None
    prev = max(vers, key=key)
    rel = os.path.relpath(patch_path(mod), ROOT).replace(os.sep, "/")
    try:
        meta, _ = dtpatch.parse(git("show", f"{mod}-v{prev}:{rel}") + "\n")
    except dtpatch.PatchError:
        meta = {}
    return prev, meta


def check_release_text(mod, meta, version):
    """Release notes need features and this release's own changelog."""
    if not meta.get("feature"):
        die(f"{mod} has no 'feature:' lines; list the mod's features in the patch header")
    if not meta.get("change"):
        die(f"{mod} has no 'change:' lines; describe what changed since the last release, "
            "in plain English, in the patch header")
    prev, pmeta = previous_release(mod, version)
    if prev and pmeta and pmeta.get("change") == meta["change"]:
        die(f"{mod}'s 'change:' lines are the ones released in {prev}; write this release's")
    return prev


def release_notes(mod, meta, files, prev=None):
    lines = [meta.get("description", ""), "", f"Made for Dirt Town build {meta['game']}.",
             "", "## Features", ""]
    lines += [f"- {f}" for f in meta.get("feature", [])]
    lines += ["", f"## Changes since {prev}" if prev else "## Changes", ""]
    lines += [f"- {c}" for c in meta.get("change", [])]
    lines += ["", "## Settings changed", ""]
    for rel, ops in files.items():
        for op in ops:
            if op["op"] == "set":
                where = f" ({op['where']})" if op["where"] else ""
                was = f"{op['expect']} → " if op.get("expect") is not None else ""
                lines.append(f"- `{rel}` `{op['table']}{where} {op['key']}`: {was}{op['value']}")
            elif op["op"] == "append":
                tables = [l.strip() for l in op["lines"] if dtpatch.HEADER.match(l)]
                lines.append(f"- `{rel}`: adds " + ", ".join(f"`{t}`" for t in tables))
            elif op["op"] == "node":
                was = f"{op['expect']} → " if op.get("expect") else ""
                lines.append(f"- `{rel}` part `{op['node']}` {op['key']}: {was}{op['value']}")
            elif op["op"] == "replace":
                lines.append(f"- `{rel}`: replaced with the mod's own file")
    lines += ["", "## Install (Windows)", "",
              f"Download `{mod}-{meta['version']}.zip`, close Dirt Town, open the zip and run "
              "`DirtTownModInstaller.exe` (no need to unzip it first), then choose 1. It keeps your original `data.pack` as "
              "`data.pack.orig`; run it again and choose 2 to remove the mod, or verify the game "
              "files in Steam.", "",
              "Windows may say the program is from an unknown publisher: choose **More info**, "
              "then **Run anyway**.", ""]
    return "\n".join(lines)


def git(*a, capture=True):
    r = subprocess.run(["git", *a], cwd=ROOT, capture_output=capture, text=True)
    if r.returncode != 0:
        die(f"git {' '.join(a)} failed:\n{(r.stderr or '').strip()}")
    return (r.stdout or "").strip()


def cmd_release(args):
    mod, version = args.mod, args.version.lstrip("v")
    if not SEMVER.match(version):
        die("VERSION must look like 1.2.3")
    if mod not in all_mods():
        die(f"no mod {mod}")
    tag = f"{mod}-v{version}"
    dry = args.dry_run
    # git preconditions
    if git("rev-parse", "--abbrev-ref", "HEAD") != "main":
        die("release from main")
    git("fetch", "--tags", "origin")
    if git("status", "--porcelain"):
        die("the working tree has uncommitted changes; commit or stash them first")
    if git("rev-list", "--count", "HEAD..origin/main") != "0":
        die("main is behind origin/main; pull first")
    if git("tag", "--list", tag) or git("ls-remote", "--tags", "origin", tag):
        die(f"tag {tag} already exists")
    # version line
    meta, files = load_patch(mod)
    old = meta.get("version"), meta.get("game")
    meta["version"] = version
    meta["game"] = base_build()
    prev = check_release_text(mod, meta, version)
    if dry:
        print(f"[dry run] would set {mod} version {old[0]} -> {version}, game build "
              f"{old[1]} -> {meta['game']}, commit, tag {tag}, push")
        saved = open(patch_path(mod), encoding="utf-8").read()
        save_patch(mod, meta, files)
        try:
            zpath, meta, files = package(mod)
        finally:
            open(patch_path(mod), "w", encoding="utf-8", newline="\n").write(saved)
        print(f"[dry run] packaged {os.path.relpath(zpath, ROOT)}")
        print("[dry run] release notes:\n" + release_notes(mod, meta, files, prev))
        return
    if old != (version, meta["game"]):
        save_patch(mod, meta, files)
        git("add", os.path.relpath(patch_path(mod), ROOT))
        git("commit", "-q", "-m", f"{mod} {version}")
    zpath, meta, files = package(mod)
    git("tag", "-a", tag, "-m", f"{mod} {version}")
    git("push", "-q", "origin", "main", tag, capture=False)
    notes = os.path.join(DIST, f"{tag}-notes.md")
    open(notes, "w", encoding="utf-8").write(release_notes(mod, meta, files, prev))
    r = subprocess.run(["gh", "release", "create", tag, zpath, "--title", f"{mod} {version}",
                        "--notes-file", notes, "--verify-tag"], cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        die(f"gh release create failed (tag {tag} is pushed):\n{r.stderr.strip()}")
    url = r.stdout.strip()
    # do not trust the listing: download the asset and compare it with what we built
    with tempfile.TemporaryDirectory() as td:
        r = subprocess.run(["gh", "release", "download", tag, "--dir", td, "--pattern",
                            os.path.basename(zpath)], cwd=ROOT, capture_output=True, text=True)
        got = os.path.join(td, os.path.basename(zpath))
        if r.returncode != 0 or not os.path.exists(got) or sha256(got) != sha256(zpath):
            die(f"released {url}, but downloading the asset back did not match:\n{r.stderr.strip()}")
    print(f"released {tag}: {url}\nasset {os.path.basename(zpath)} downloaded back and verified")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(required=True, metavar="command")
    sp.add_parser("status", help="show what is installed").set_defaults(fn=cmd_status)
    a = sp.add_parser("new", help="create a mod / make working copies to edit")
    a.add_argument("mod"); a.add_argument("paths", nargs="*"); a.set_defaults(fn=cmd_new)
    a = sp.add_parser("convert", help="turn working copies into patch lines")
    a.add_argument("mod"); a.set_defaults(fn=cmd_convert)
    a = sp.add_parser("diff", help="show what mods change")
    a.add_argument("mod", nargs="?"); a.set_defaults(fn=cmd_diff)
    sp.add_parser("build", help="build build/data.pack").set_defaults(fn=cmd_build)
    sp.add_parser("install", help="build and install into the game").set_defaults(fn=cmd_install)
    sp.add_parser("restore", help="reinstall the shipped pack").set_defaults(fn=cmd_restore)
    sp.add_parser("rebase", help="adopt a Steam-updated pack as the base").set_defaults(fn=cmd_rebase)
    a = sp.add_parser("package", help="zip a mod for players")
    a.add_argument("mod"); a.set_defaults(fn=cmd_package)
    a = sp.add_parser("release", help="version, tag, package and publish a mod on GitHub")
    a.add_argument("mod"); a.add_argument("version")
    a.add_argument("--dry-run", action="store_true", help="package and show notes; no git or GitHub")
    a.set_defaults(fn=cmd_release)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
