# Ground compaction in Dirt Town

How the game packs ground, as worked out from the game's config files, the
`dirttown.exe` disassembly and measured test runs. The first findings are from
build 27184849 (2026-12-07 to 2026-12-09); config values below are from the
build current on 2026-12-16.

Each section says how sure it is:

- **Measured**: tested in game and read back from a save with `tools/dtsave.py`.
- **From the binary**: read from the disassembly or config, not tested in game.
- **Inferred**: a likely explanation that nobody has tested.

## What is stored

**Measured.** Ground is a grid of 0.25 m cells, saved in 32 x 32 cell blocks.
Each cell stores a density from 0 to 1, which is the "% compacted" figure the
game shows. A cell can have up to four material layers, and the density reads
as the surface layer's. A flag bit (0x80) marks cells a machine has packed.
The save format is documented in `tools/dtsave.py`.

```sh
tools/dtsave.py player-compactor --map           # density map of a save
tools/dtsave.py player-compactor --material dirt # only cells with a dirt surface
```

## How far ground can pack

**From the binary.** Each material has a packing cap:

| Key | Default | Meaning |
|---|---|---|
| `pack_max` | 0.8 | highest density without vibration |
| `pack_max_vibrated` | 1.0 | highest density with the compactor's vibration on |
| `pack_depth` | | how deep packing reaches (snow sets 100.0) |
| `compact_pressure` | 55000 | ground pressure needed to pack (snow 18000, duff and topsoil 40000) |

Without vibration, ground packs to at most 80%, whatever drives over it.
Turning on the compactor's vibration raises the cap to 100%. Some materials
override the defaults:

| Material | Override | Effect |
|---|---|---|
| clay, duff, topsoil | `pack_max_vibrated = 0.8` | vibration does not help; they stop at 80% |
| snow | `pack_max = 1.0`, `compact_pressure = 18000` | packs fully without vibration, under less pressure |

The defaults are not in `materials.toml`; they come from the code. The
material struct holds them at offsets 0x120 (`pack_depth`), 0x124
(`compact_pressure`), 0x128 (`pack_max`) and 0x12c (`pack_max_vibrated`).

## How fast ground packs

**Measured.** One global setting controls packing speed: `pack_rate` in the
`[soil]` table at the top of `materials/materials.toml` (0.5 as shipped).
Nothing else tested changes it:

| Setting | Change tried | Effect on packing speed |
|---|---|---|
| `[soil] pack_rate` | 0.5 to 2.0 | large (see below) |
| compactor `[vibration] pack_s`, `level_s` | up to 100x | none |
| compactor `[soil] compact_depth` | up to 100x | none |
| dirt `compact_pressure` | halved | none for the compactor |

No separate rate exists for vibrated packing. The packing maths most likely
runs in GPU shaders, where it can't be read.

One vibrated compactor pass over a flat strip at 0%, median density of the
rolled cells:

| | fast pass (~900 ticks) | slow pass (~2400 ticks) |
|---|---|---|
| dirt, `pack_rate` 0.5 (shipped) | 71% | 99.6% |
| dirt, `pack_rate` 2.0 | 92% | 99.6% |
| dirt, `pack_rate` 3.0 | 92% | |
| gravel, `pack_rate` 2.0 | 92.6% | 99.6% |

A second fast pass at 2.0 went from 92% to 97%. Packing slows sharply near
the top: 3.0 gave nothing over 2.0, and a slow pass reaches full compaction at
any rate. The smoothbrains mod sets `pack_rate = 2.0`.

Dirt and gravel both have `compact_pressure` 55000 and packed the same.

## Other soil settings

**From the binary; effects inferred from the names.** The rest of the
`[soil]` table, all global:

| Key | Shipped | Likely meaning |
|---|---|---|
| `wet_pack` | 0.3 | how much wet ground packs |
| `pack_firm_from` | 0.6 | density at which ground counts as firm (traction, ruts) |
| `berm_pack` | 0.5 | how much the ridge of dirt pushed aside by a wheel or drum gets packed |
| `berm_over`, `berm_heave`, `berm_heave_deg` | 0.67, 0.75, 30 | how displaced dirt piles up beside a wheel or drum |

Per material, density changes how the ground behaves:

| Key | Likely meaning |
|---|---|
| `swell` | how much bigger loose material is than packed (dirt 0.25, sand 0.15, snow 0.85); packing loose ground probably shrinks it by up to this much |
| `bearing`, `loose_bearing`, `bearing_top`, `bearing_top_packed`, `bearing_top_packed_at`, `bearing_power`, `bearing_gain`, `bearing_full_m` | how much load the ground carries; loose ground carries far less (`loose_bearing` is a fraction of `bearing`) |
| `shear_packed` | extra shear strength (traction) once packed |
| `packed_from` | density at which the material shows as packed (snow 0.20) |

## Machines

**From the binary.** Every machine has a `[soil]` table with
`compact_depth` (0.6 for most, 0.08 for the dirt bike and snowmobile) and
`rolling_resistance`. Any machine heavy enough to beat `compact_pressure` can
pack ground, but only to `pack_max` (80%). Only the compactor has a
`[vibration]` table, which is what lifts the cap.

The compactor's `[vibration]` values other than `pack_s` and `level_s`
(`drum_mm`, `frame_mm`, `rear_mm`, `rise_s`, `fall_s`, `key_deg`, `press_*`,
`thumb_*`) are shake amplitudes and cab animation. `pack_s` and `level_s` sit
in the same group and changing them had no effect on packing speed; they are
probably animation timings too.

## Levelling bumps

**Inferred; nothing measured yet.** No setting is named for how much the
compactor flattens a bump. The drum is a heavy rigid roller, so it probably
levels by:

1. sinking into soft high spots until the ground carries its weight
   (drum weight `[body] mass_front` against the material's `bearing` values);
2. packing loose ground, which shrinks it (`swell`, the packing cap);
3. pushing displaced dirt out to the sides (`[drum] berm`, the global
   `berm_*` settings), where it slumps to the material's `repose_deg` and
   `slide_deg`.

A wider or bigger drum (`[drum] width`, `radius`) bridges dips and only
touches high spots; a smaller one follows the ground more closely.

To measure it: add a bump of known height to a test site, roll one pass,
compare the cell heights before and after with `dtsave.py`, then change one
setting at a time (drum mass, drum radius, `swell`, `loose_bearing`).

## Test method

1. Start the test site fresh. A saved site keeps its old ground, and Steam
   Cloud restores deleted saves, so reset the site in game rather than
   deleting files.
2. Back up the site folder to `test-saves/site-backup/` before any test that
   resets or deletes saves.
3. Install the build under test with `tools/dtmod.py install`, play the pass,
   save.
4. Read the result with `tools/dtsave.py`, taking the median over the rolled
   cells.
