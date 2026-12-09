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
