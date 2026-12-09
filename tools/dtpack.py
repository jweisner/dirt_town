#!/usr/bin/env python3
"""Unpack / repack Dirt Town data.pack archives.

Format (all little-endian; every byte of the file is XORed with a 32-byte key
indexed by absolute file offset, offset % 32):
  header (32 bytes):
    0  4   magic            (decodes to 57 9b 3d da; raw on disk "DIGP")
    4  u32 version          (1)
    8  u64 index_offset
    16 u64 index_size
    24 8   raw zeros on disk (not XORed)
  file data, each entry starts 32-byte aligned; padding between entries is raw
  zeros on disk (not XORed); no padding after the last entry
  index at index_offset (immediately after the last entry):
    u32 count
    count x { u16 name_len; name (utf-8, '/' separators); u8 flags;
              u64 offset; u64 raw_size; u64 stored_size }
    flags: 0 = stored, 1 = raw deflate (no zlib header)
"""
import argparse, os, struct, sys, zlib

KEY = bytes.fromhex("13d27a8adf022f76cac10a0a53bec444b6d5165d27bff9685ee55d3fecd6f75a")
ALIGN = 32
STORED_EXT = {"png", "jpg", "wav"}  # matches what the shipped pack stores raw

def xor(buf, start):
    # XOR buf as if it sat at absolute file offset `start`
    k = KEY[start % 32:] + KEY[:start % 32]
    reps = (len(buf) // 32) + 1
    ks = (k * reps)[:len(buf)]
    return bytes(a ^ b for a, b in zip(buf, ks)) if len(buf) < 4096 else \
        (int.from_bytes(buf, "little") ^ int.from_bytes(ks, "little")).to_bytes(len(buf), "little")

def read_index(path):
    with open(path, "rb") as f:
        data = f.read()
    h = xor(data[:32], 0)
    version, = struct.unpack_from("<I", h, 4)
    ioff, isz = struct.unpack_from("<QQ", h, 8)
    idx = xor(data[ioff:ioff + isz], ioff)
    count, = struct.unpack_from("<I", idx, 0)
    p, ents = 4, []
    for _ in range(count):
        nl, = struct.unpack_from("<H", idx, p); p += 2
        name = idx[p:p + nl].decode(); p += nl
        flags = idx[p]; p += 1
        off, raw, stored = struct.unpack_from("<QQQ", idx, p); p += 24
        ents.append((name, flags, off, raw, stored))
    return data, h[:4], version, ents

def unpack(args):
    data, magic, version, ents = read_index(args.pack)
    out = os.path.realpath(args.out)
    for name, flags, off, raw, stored in ents:
        dest = os.path.realpath(os.path.join(out, name))
        if not dest.startswith(out + os.sep):
            sys.exit(f"refusing path outside output dir: {name}")
        blob = stored_blob(data, off, stored)
        if flags == 1:
            blob = zlib.decompressobj(-15).decompress(blob)
        elif flags != 0:
            sys.exit(f"unknown flags {flags} on {name}")
        if len(blob) != raw:
            sys.exit(f"size mismatch on {name}: {len(blob)} != {raw}")
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(blob)
    with open(os.path.join(out, ".dtpack-order"), "w") as f:
        f.write("\n".join(e[0] for e in ents) + "\n")
    print(f"unpacked {len(ents)} files (version {version}) to {out}")

def encode(name, raw):
    """Return (flags, stored_blob) for a file, matching the shipped pack's choices."""
    if name.rsplit(".", 1)[-1].lower() in STORED_EXT:
        return 0, raw
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    return 1, c.compress(raw) + c.flush()

def write_pack(out, items):
    """Stream a pack to `out`. items yields (name, flags, raw_size, stored_blob)."""
    ents, pos = [], ALIGN
    with open(out, "wb") as f:
        f.write(b"\0" * ALIGN)  # header placeholder, written last
        for name, flags, raw_size, blob in items:
            # padding goes BEFORE each entry but the first, and is raw zeros on
            # disk (not XORed); the index follows the last entry unpadded
            pad = (-pos) % ALIGN
            f.write(b"\0" * pad)
            pos += pad
            f.write(xor(blob, pos))
            ents.append((name, flags, pos, raw_size, len(blob)))
            pos += len(blob)
        idx = bytearray(struct.pack("<I", len(ents)))
        for name, flags, off, raw, stored in ents:
            nb = name.encode()
            idx += struct.pack("<H", len(nb)) + nb + bytes([flags]) + struct.pack("<QQQ", off, raw, stored)
        f.write(xor(bytes(idx), pos))
        header = bytes.fromhex("579b3dda") + struct.pack("<IQQ", 1, pos, len(idx))
        f.seek(0)
        f.write(xor(header, 0) + b"\0" * 8)  # last 8 header bytes are raw zeros
    return len(ents), pos + len(idx)

def stored_blob(data, off, stored):
    """Decrypted stored bytes of an entry (still compressed if flags == 1)."""
    return xor(data[off:off + stored], off)

def pack(args):
    src = args.src
    order_file = os.path.join(src, ".dtpack-order")
    names = []
    if os.path.exists(order_file):
        names = [l for l in open(order_file).read().splitlines() if l]
    found = []
    for root, _, files in os.walk(src):
        for fn in files:
            rel = os.path.relpath(os.path.join(root, fn), src).replace(os.sep, "/")
            if rel != ".dtpack-order":
                found.append(rel)
    seen = set(names)
    names = [n for n in names if os.path.exists(os.path.join(src, n))] + \
            sorted(n for n in found if n not in seen)
    def items():
        for name in names:
            raw = open(os.path.join(src, name), "rb").read()
            flags, blob = encode(name, raw)
            yield name, flags, len(raw), blob
    n, size = write_pack(args.out, items())
    print(f"packed {n} files into {args.out} ({size} bytes)")

def ls(args):
    _, _, version, ents = read_index(args.pack)
    for name, flags, off, raw, stored in ents:
        print(f"{'Z' if flags else '-'} {raw:>10} {stored:>10} {off:#010x} {name}")

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(required=True)
    a = sp.add_parser("list"); a.add_argument("pack"); a.set_defaults(fn=ls)
    a = sp.add_parser("unpack"); a.add_argument("pack"); a.add_argument("out"); a.set_defaults(fn=unpack)
    a = sp.add_parser("pack"); a.add_argument("src"); a.add_argument("out"); a.set_defaults(fn=pack)
    args = ap.parse_args(); args.fn(args)

if __name__ == "__main__":
    main()
