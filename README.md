# Dirt Town modding

Mods for [Dirt Town](https://store.steampowered.com/app/5275590/), and the tools to make them.
Not affiliated with the game's developers. This repository contains no game files: mods are
stored as patches (`.dtpatch`) that edit your own copy of the game.

## Installing a mod (Windows)

1. Download the mod's zip from [Releases](../../releases).
2. Close Dirt Town, open the zip and run `DirtTownModInstaller.exe` (no need to unzip it; the
   mod is built into the installer), then choose **1**. Windows may say the program is from an
   unknown publisher: choose **More info**, then **Run anyway**.

The installer finds Dirt Town through Steam, keeps your original `data.pack` as
`data.pack.orig`, and changes only what the mod's `.dtpatch` lists (it is in the zip as plain text, and the
installer shows each change as it makes it). Before installing, it downloads the mod's latest release from GitHub if
there is a newer one, and checks that your game version (Steam build) is the one the mod was
made for. If it isn't, it asks whether you are sure before going ahead. To remove the mod, run it again and choose **2**, or use Steam's *Verify integrity of
game files*. A game update removes mods too; run the installer again afterwards.

## Mods

| Mod | What it does |
|---|---|
| `smoothbrains` | Faster vibrated compaction on fast passes, a wheeled crusher with 5x yield at double speed, a track feeder that drives twice as fast and feeds 3.5x as much, and a screener that takes in twice as much and whose folding side belt is longer and higher, to reach into the track feeder's hopper |

---

## Making mods (Linux)

| Path | What |
|---|---|
| `data.pack` | your copy of the shipped pack; the base every build starts from (not in git) |
| `extracted/` | the base pack unpacked, for reference (not in git) |
| `mods/<name>/<name>.dtpatch` | a mod: edits to the shipped files |
| `mods/<name>/<name>-files/` | a mod's own assets, for `replace` lines |
| `build/`, `dist/` | build output and packaged mods (not in git) |
| `tools/dtpack.py` | low-level `list` / `unpack` / `pack`; pack format in its docstring |
| `tools/dtpatch.py` | the `.dtpatch` format (spec in its docstring) |
| `tools/dtmod.py` | the workflow below |
| `tools/screener_side_belt.py` | generates the patch lines that set the length and height of the screener's folding side belt |
| `tools/dtsave.py` | reads ground compaction from a save |
| `installer/` | the Windows installer (C#, .NET Framework 4.8) |

### Setting up

You need the game. Copy its pack and unpack it:

```bash
cp -p ~/.local/share/Steam/steamapps/common/Dirt\ Town/data.pack .
tools/dtpack.py unpack data.pack extracted
```

The game folder defaults to `~/.local/share/Steam/steamapps/common/Dirt Town`; set
`DIRTTOWN_GAME_DIR` to override. Packaging needs the .NET SDK (`dotnet`); releasing needs `gh`.

### Workflow

```bash
tools/dtmod.py new my-mod machines/compactor.toml   # creates mods/my-mod/my-mod.dtpatch and a
                                                    # working copy of the file, mod applied
$EDITOR mods/my-mod/machines/compactor.toml
tools/dtmod.py convert my-mod   # turns your edits into patch lines; deletes the working copy
tools/dtmod.py diff my-mod      # what the mod changes in the shipped files
tools/dtmod.py install          # build, verify, copy into the game folder
tools/dtmod.py status           # what is installed
tools/dtmod.py restore          # put the shipped pack back
```

- You can also edit the `.dtpatch` by hand: `set [crush] yield = 5.0`, or an `append` block for
  new tables, or `node` lines that turn, move, stretch or scale a part of a `.mesh`. See `tools/dtpatch.py`.
- `convert` only accepts edits a patch can express (changed values, added keys, tables added
  at the end). Working copies are gitignored, so game files never get committed.
- Enabled mods apply in name order, each on top of the last. Disable one by renaming its
  folder to start with `_`.
- Files no mod touches are copied byte-for-byte from the shipped pack, so a build with no mods
  is identical to the shipped `data.pack`.
- `install` and `restore` refuse while the game runs, or when the installed pack is neither the
  shipped one nor the last build. Both keep `data.pack.modinfo` in the game folder, the same
  record the Windows installer uses.

### Releasing

```bash
tools/dtmod.py release smoothbrains 1.1.0 --dry-run   # package + print the release notes only
tools/dtmod.py release smoothbrains 1.1.0
```

Before releasing, put the release text in the patch header: `feature:` lines (one per feature,
listed as bullets in the notes and README.txt) and `change:` lines saying in plain English what
changed since the previous release. `release` refuses without them, and refuses `change:` lines
identical to the previous release's.

`release` requires a clean `main` that is up to date with `origin`. It sets `version:` in the
patch, commits, tags `smoothbrains-v1.1.0`, pushes, builds `dist/smoothbrains-1.1.0.zip`
(patch, installer, README.txt), creates the GitHub release with notes generated from the patch,
then downloads the asset back and checks it matches. `tools/dtmod.py package MOD` builds the zip
without releasing.

### After a Steam update

Steam replaces `data.pack` with the new version (or run *Verify integrity of game files*). Then:

```bash
tools/dtmod.py rebase    # adopt the new pack as base, re-unpack extracted/, re-check every mod
tools/dtmod.py install   # re-apply your mods
```

`rebase` keeps the previous base in `base-<timestamp>/` and reports any mod that no longer
applies, or whose expected shipped values changed.

The base's Steam build id is kept in `data.pack.build`. `release` writes it into the patch as
`game: <build>`, and the Windows installer compares it with the player's build.

### Comparing game builds

`tools/dtversions.py` keeps every build you snapshot in `versions/`, a local git repository
(gitignored, never pushed: it holds game files). Each snapshot is a commit tagged
`build-<steam build id>` with the unpacked pack in `data/`, plus the exe's strings and file
hashes in `exe/`.

```bash
tools/dtversions.py add              # snapshot the installed game (build id from Steam)
tools/dtversions.py list
tools/dtversions.py diff             # summary of the last two snapshots
tools/dtversions.py diff 27184849 27290801 -p data/machines   # with text diffs
git -C versions log --oneline -- data/shop.toml               # plain git works too
```

Snapshot a new build before `dtmod.py rebase`/`install`, while the pack is still Steam's.

## Game mechanics notes

- [Ground compaction](docs/compaction.md): how packing, the packing cap and vibration work, with measured results
