# Dirt Town modding

Tools for unpacking, modifying and repacking Dirt Town's `data.pack`.

| Path | What |
|---|---|
| `data.pack` | copy of the shipped pack; the base every build starts from |
| `extracted/` | the base pack unpacked, for reference; don't edit it |
| `mods/<name>/` | a mod: replacement or new files at their pack paths |
| `build/` | the last built pack and its `manifest.json` |
| `tools/dtpack.py` | low-level `list` / `unpack` / `pack`; format notes in its docstring |
| `tools/dtmod.py` | the mod workflow below |
| `tools/dtpatch.py` | the `.dtpatch` format for sharing mods |
| `tools/dtsave.py` | reads ground compaction from a save |
| `installer/` | the Windows mod installer for players |

## Setting up a fresh clone

Only the tools, this README and `mods/` are in git. The game data is not, so
copy it from the Steam install and unpack it:

```bash
cp -p ~/.local/share/Steam/steamapps/common/Dirt\ Town/data.pack .
tools/dtpack.py unpack data.pack extracted
```

## Workflow

```bash
tools/dtmod.py new my-mod look.toml machines/foo.toml   # copy base files into mods/my-mod/
$EDITOR mods/my-mod/look.toml
tools/dtmod.py diff            # what the enabled mods change
tools/dtmod.py install         # build, verify, copy into the game folder
tools/dtmod.py status          # what is installed
tools/dtmod.py restore         # put the shipped pack back
```

- A mod replaces whole files. Enabled mods apply in name order; two enabled
  mods touching the same file is an error.
- Disable a mod by renaming its folder to start with `_`
  (e.g. `mods/smoothbrains` -> `mods/_smoothbrains`).
- Files a mod doesn't touch are copied byte-for-byte from the shipped pack, so a
  build with no mods is identical to the shipped `data.pack`.
- `install` and `restore` refuse to run while the game is running, or when the
  installed pack is neither the shipped one nor our last build.

## Sharing a mod with other players

```bash
tools/dtmod.py export smoothbrains -d "One line describing the mod"
```

This writes `dist/smoothbrains.zip`, which holds no game files:

- `smoothbrains.dtpatch`: only the settings the mod changes (`set [crush] yield = 5.0`)
  and any table it adds (`append`), worked out by diffing the mod against `extracted/`.
  Export refuses a change a patch cannot express, and checks the patch rebuilds the
  mod's files exactly.
- `DirtTownModInstaller.exe`: a .NET Framework 4.8 console program (ships with Windows
  10 and 11). It finds Dirt Town through Steam, keeps the player's own `data.pack` as
  `data.pack.orig`, applies every `.dtpatch` beside it, verifies the result, and can
  restore the original. Source in `installer/`; `export` builds it with `dotnet`.
- `README.txt`: install and removal steps for players.

The format is documented in `tools/dtpatch.py`. Both `dtmod.py install` and the installer
keep `data.pack.modinfo` in the game folder (hashes of the original and installed packs),
so each knows what the other did.

## After a Steam update

Steam replaces `data.pack` with the new version (or run "Verify integrity of
game files"). Then:

```bash
tools/dtmod.py rebase    # adopt the new pack as base, re-unpack extracted/
tools/dtmod.py install   # re-apply your mods
```

`rebase` keeps the previous base in `base-<timestamp>/` and lists any file a mod
replaces that the update also changed, with the `diff` command to merge it.

The game folder defaults to
`~/.local/share/Steam/steamapps/common/Dirt Town`; set `DIRTTOWN_GAME_DIR` to
override.
