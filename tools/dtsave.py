#!/usr/bin/env python3
"""Read ground density (compaction) from a Dirt Town save.

A .save file holds a DIGSAVEG header and a DIGOVRLY overlay: the ground
blocks that differ from the site as built. Each block is 32 x 32 cells,
zlib-compressed, with a 32-byte record per cell (layout worked out from
saves, 2026-12-09; fields not listed are unknown):

  offset  4  f32   unknown, set on cells pressed under a machine
  offset  8  u16   density, 0..65535 = 0..100% compacted
  offset 12  u8    bottom layer: low 5 bits = material index into the
                   save's material table; bits 0x20/0x40/0x80 = flags (0x80
                   is set on cells a machine has packed; others unknown)
  offset 13  u8 x3 up to three more layers above it, material index each
  offset 16  f32   height of the bottom layer's top (m)
  offset 20  f32 x3 thickness (m) of layers 2..4; a layer exists when its
                   thickness is > 0. The top layer is the cell's surface
                   material. Which layer the density belongs to is unknown;
                   it reads as the surface's in-game.

Per block in the overlay: x u32, z u32, 3 unknown bytes, compressed length
u32, raw length u32 (32768), the zlib data, then 12 unknown bytes (zeros).

Cells not in any saved block are as the site defines them.

usage: dtsave.py SAVE [--map] [--material NAME]
  SAVE may be a path or a save name like "player-compactor".
"""
import argparse, collections, os, struct, sys, zlib

SAVES = os.path.expanduser(
    "~/.local/share/Steam/steamapps/compatdata/5275590/pfx/dosdevices/c:/users/"
    "steamuser/AppData/Roaming/Dirt Town")
BLOCK = 32
REC = 32


def find_save(name):
    if os.path.isfile(name):
        return name
    for root, _, files in os.walk(SAVES):
        if os.path.basename(root) == "saves" and name.removesuffix(".save") + ".save" in files:
            return os.path.join(root, name.removesuffix(".save") + ".save")
    sys.exit(f"no save called {name} under {SAVES}")


def read_overlay(path):
    d = open(path, "rb").read()
    o = d.find(b"DIGOVRLY")
    if o < 0:
        sys.exit("no DIGOVRLY overlay in this save")
    grid, = struct.unpack_from("<I", d, o + 12)
    cell, = struct.unpack_from("<f", d, o + 16)
    # material table: u32 count, then u8-length-prefixed names
    t = d.find(b"\x04sand", o)
    count, = struct.unpack_from("<I", d, t - 4)
    p, mats = t, []
    for _ in range(count):
        n = d[p]; mats.append(d[p + 1:p + 1 + n].decode()); p += 1 + n
    nblocks, = struct.unpack_from("<I", d, p); p += 4
    blocks = {}
    for _ in range(nblocks):
        bx, bz = struct.unpack_from("<II", d, p); p += 8
        p += 3  # unknown: flag byte + 2 bytes
        clen, rawlen = struct.unpack_from("<II", d, p); p += 8
        raw = zlib.decompress(d[p:p + clen]); p += clen
        p += 12  # unknown trailer, all zeros so far
        if len(raw) != rawlen or rawlen != BLOCK * BLOCK * REC:
            sys.exit(f"block ({bx},{bz}): unexpected size {len(raw)}/{rawlen}")
        blocks[(bx, bz)] = raw
    return grid, cell, mats, blocks


def cells(raw):
    for i in range(BLOCK * BLOCK):
        r = raw[i * REC:(i + 1) * REC]
        dens = struct.unpack_from("<H", r, 8)[0] / 65535
        flags = r[12] & 0xe0
        layers = [r[12] & 0x1f]
        thick = struct.unpack_from("<3f", r, 20)
        for k in range(3):
            if thick[k] > 0:
                layers.append(r[13 + k] & 0x1f)
        h = struct.unpack_from("<f", r, 16)[0] + sum(t for t in thick if t > 0)
        # mat: surface material index with the bottom layer's flag bits
        yield i % BLOCK, i // BLOCK, dens, layers[-1] | flags, h


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("save")
    ap.add_argument("--map", action="store_true", help="draw a density map of each saved block")
    ap.add_argument("--material", help="only count cells of this material (e.g. dirt)")
    a = ap.parse_args()
    path = find_save(a.save)
    grid, cell, mats, blocks = read_overlay(path)
    print(f"{path}\nsite {grid} x {grid} cells of {cell} m; {len(blocks)} changed block(s) of "
          f"{BLOCK * cell:g} m")
    hist = collections.Counter()
    for (bx, bz), raw in sorted(blocks.items()):
        x0, z0 = bx * BLOCK * cell, bz * BLOCK * cell
        rows = [[" "] * BLOCK for _ in range(BLOCK)]
        for x, z, dens, mat, h in cells(raw):
            mi = mat & 0x1f
            name = mats[mi] if mi < len(mats) else f"#{mi}"
            if a.material and name != a.material:
                continue
            pct = round(dens * 100)
            hist[pct] += 1
            c = "#" if pct >= 100 else "." if pct <= 0 else str(min(pct // 10, 9))
            rows[z][x] = {"#": "H", ".": ","}.get(c, c) if mat & 0xe0 else c
        if a.map:
            print(f"\nblock ({bx},{bz}): x {x0:g}..{x0 + BLOCK * cell:g} m, z {z0:g}..{z0 + BLOCK * cell:g} m")
            print("  '#' 100%  '.' 0%  1-9 = 10-90%  (H , = flagged: packed by a machine)")
            for z, row in enumerate(rows):
                print(f"  {z0 + z * cell:6.2f} {''.join(row)}")
    print("\ncompaction of changed cells:")
    for pct in sorted(hist):
        print(f"  {pct:3d}%  {hist[pct]:6d} cells")


if __name__ == "__main__":
    main()
