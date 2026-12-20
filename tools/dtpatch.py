#!/usr/bin/env python3
"""Dirt Town patch files (.dtpatch): a mod as edits to the player's own files.

A patch never contains the game's files, only the changes, so it can be
shared without redistributing data.pack or its contents. The Windows
installer (installer/DirtTownModInstaller) applies the same format; keep the
two engines in step.

Format (UTF-8 text, one instruction per line, '#' lines are comments):

  dtpatch 1
  name: smoothbrains
  version: 1.0.0
  game: 27290801                          (Steam build id of the game the patch
                                           was made for; set by `dtmod.py release`,
                                           the installer asks before using it on
                                           another build)
  description: one line shown by the installer
  feature: one feature of the mod         (repeatable; the release notes list them)
  change: what changed since the last release, in plain English
                                          (repeatable; `dtmod.py release` requires
                                           them and refuses last release's lines)

Other 'key: value' lines before the first 'file' are kept and ignored, so new
header keys do not break older readers of this format.

  file materials/materials.toml
  set [soil] pack_rate = 2.0
  expect [soil] pack_rate = 0.5           (optional, before its set: the
                                           shipped value; a mismatch warns)
  set [[material]] (name = "dirt") compact_pressure = 27500
  append                                  (lines added at the end of file)
  | [hooklift]
  | price = 1.0
  end
  node side_conveyor rotation = [x, y, z, w] was [x, y, z, w]
                                          (.mesh files only: a part's rest pose;
                                           'rotation' is a quaternion, 'position'
                                           [x, y, z] in metres, both relative to
                                           the parent part; 'was' is optional. The
                                           sibling .coarse is re-stamped to match)
  node side_conveyor stretch = [nx, ny, nz, at, by]
                                          (the part's own vertices farther than 'at'
                                           along the unit direction n, in the part's
                                           frame, move 'by' metres along it)
  node side_belt_* scale = [x, y, z]      (the part's own vertices, about its origin;
                                           a trailing * takes every part so named)
  replace textures/foo.png                (whole file from <name>-files/<path>
                                           beside the patch; for a mod's own
                                           assets, never the game's)

Tables: [name] is the line '[name]' at column 0; [] is the file's top level
(before the first table); [[name]] (key = value) is the array-table block of
that name containing the line 'key = value'. A table runs to the next line
starting with '['. 'set' replaces the line 'key = ...' in the table (all its
lines, when the shipped value is an array over several lines), or adds
it after the table's last non-blank line; a missing [name] table is added at
the end of the file.
"""
import math, re, struct, sys

HEADER = re.compile(r"^\[\[?[^\[\]\s]+\]\]?\s*(#.*)?$")
TABLE_SPEC = re.compile(r"^(\[\[[^\]]+\]\]|\[[^\]]*\])\s*(?:\(([^)]*)\))?\s*")
KEYLINE = re.compile(r"^(\s*)([A-Za-z0-9_\-]+)\s*=\s*(.*?)\s*$")
NODE_SPEC = re.compile(r"^(\S+)\s+(rotation|position|stretch|scale)\s*=\s*(\[[^\]]*\])(?:\s+was\s+(\[[^\]]*\]))?$")


class PatchError(Exception):
    pass


def norm(kv):
    m = KEYLINE.match(kv)
    return f"{m.group(2)} = {m.group(3)}" if m else kv.strip()


LIST_KEYS = ("feature", "change")   # header keys that may repeat, kept in order


def parse(text):
    """Return (meta, {path: [op, ...]}) with ops as dicts."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "dtpatch 1":
        raise PatchError("not a dtpatch 1 file")
    meta, files, cur, i, expects = {}, {}, None, 1, {}
    while i < len(lines):
        raw = lines[i]; line = raw.strip(); i += 1
        if not line or line.startswith("#"):
            continue
        if cur is None and re.match(r"^[a-z][a-z_]*:", line):
            k, v = line.split(":", 1)
            if k in LIST_KEYS:
                meta.setdefault(k, []).append(v.strip())
            else:
                meta[k] = v.strip()
            continue
        word, _, rest = line.partition(" ")
        if word == "file":
            cur = rest.strip(); files.setdefault(cur, []); continue
        if cur is None:
            raise PatchError(f"line {i}: '{word}' before any 'file'")
        if word in ("set", "expect"):
            m = TABLE_SPEC.match(rest)
            if not m:
                raise PatchError(f"line {i}: bad table in '{line}'")
            kv = rest[m.end():]
            km = KEYLINE.match(kv)
            if not km:
                raise PatchError(f"line {i}: expected 'key = value' in '{line}'")
            op = {"op": word, "table": m.group(1), "where": norm(m.group(2)) if m.group(2) else None,
                  "key": km.group(2), "value": km.group(3)}
            if word == "expect":
                expects[(cur, op["table"], op["where"], op["key"])] = op["value"]
            else:
                op["expect"] = expects.pop((cur, op["table"], op["where"], op["key"]), None)
                files[cur].append(op)
        elif word == "append":
            body = []
            while i < len(lines) and lines[i].strip() != "end":
                l = lines[i]; i += 1
                if not l.lstrip().startswith("|"):
                    raise PatchError(f"line {i}: append lines start with '|'")
                l = l.lstrip()[1:]
                body.append(l[1:] if l.startswith(" ") else l)
            if i >= len(lines):
                raise PatchError("append without 'end'")
            i += 1
            files[cur].append({"op": "append", "lines": body})
        elif word == "node":
            m = NODE_SPEC.match(rest.strip())
            if not m or not cur.endswith(".mesh"):
                raise PatchError(f"line {i}: bad node edit '{line}'")
            files[cur].append({"op": "node", "node": m.group(1), "key": m.group(2),
                               "value": m.group(3), "expect": m.group(4)})
        elif word == "replace":
            files[cur].append({"op": "replace"})
        else:
            raise PatchError(f"line {i}: unknown instruction '{word}'")
    return meta, files


def blocks(lines):
    """(header or None, start, end) for each table; start/end index body lines."""
    out, head, start = [], None, 0
    for n, l in enumerate(lines):
        if HEADER.match(l):
            out.append((head, start, n)); head, start = l.split("#")[0].strip(), n + 1
    out.append((head, start, len(lines)))
    return out


def find_block(lines, table, where):
    for head, s, e in blocks(lines):
        if table == "[]":
            if head is None:
                return s, e
            continue
        if head != table:
            continue
        if where is None or any(norm(l) == where for l in lines[s:e]):
            return s, e
    return None


def value_end(lines, start, end):
    """Index of the last line of the value starting on line `start` (arrays may span lines)."""
    depth = 0
    for n in range(start, end):
        depth += sum(lines[n].count(c) for c in "[{") - sum(lines[n].count(c) for c in "]}")
        if depth <= 0:
            return n
    return None


def squash(value):
    """A value without whitespace or trailing commas, to compare one- and multi-line arrays."""
    return re.sub(r",(?=[\]}])", "", re.sub(r"\s+", "", value))


def floats(text, count):
    try:
        out = [float(x) for x in text.strip()[1:-1].split(",")]
    except ValueError:
        out = []
    if len(out) != count or not all(math.isfinite(x) for x in out):
        raise PatchError(f"expected {count} numbers in '{text}'")
    return out


def apply_mesh_ops(data, ops, warn=print):
    """Apply 'node' ops to a packed mesh (header 24 bytes, then 64 per part: name 32,
    parent i32, position 3 f32, rotation 4 f32)."""
    out = bytearray(data)
    if len(out) < 24 or out[:4] != b"DIGM" or struct.unpack_from("<I", out, 4)[0] != 2:
        raise PatchError("not a version 2 mesh")
    count = struct.unpack_from("<I", out, 8)[0]
    prims, nverts, nidx = struct.unpack_from("<3I", out, 12)
    verts = 24 + 64 * count + 20 * prims          # then 28 bytes a vertex, then u32 indices
    if verts + 28 * nverts + 4 * nidx != len(out):
        raise PatchError("the mesh is not laid out as expected")

    def own_vertices(part):
        found = set()
        for p in range(24 + 64 * count, verts, 20):
            node, _, first, n, base = struct.unpack_from("<5I", out, p)
            if 24 + 64 * node == part:
                found.update(base + i for i in struct.unpack_from(f"<{n}I", out, verts + 28 * nverts + 4 * first))
        return [verts + 28 * v for v in found]

    at = {bytes(out[o:o + 32]).split(b"\0")[0].decode("latin1"): o
          for o in range(24, 24 + 64 * count, 64)}
    for op in ops:
        if op["op"] != "node":
            raise PatchError(f"'{op['op']}' does not apply to a mesh")
        name = op["node"]
        hit = [o for k, o in at.items() if (k.startswith(name[:-1]) if name.endswith("*") else k == name)]
        if not hit:
            raise PatchError(f"the mesh has no part {name}")
        if op["key"] in ("stretch", "scale"):
            v = floats(op["value"], 5 if op["key"] == "stretch" else 3)
            moved = 0
            for part in hit:
                for o in own_vertices(part):
                    p = struct.unpack_from("<3f", out, o)
                    if op["key"] == "scale":
                        p = [a * b for a, b in zip(p, v)]
                    elif p[0] * v[0] + p[1] * v[1] + p[2] * v[2] > v[3]:
                        p = [a + b * v[4] for a, b in zip(p, v)]
                    else:
                        continue
                    struct.pack_into("<3f", out, o, *p); moved += 1
            if not moved:
                raise PatchError(f"{name} {op['key']} moves nothing")
            continue
        if name.endswith("*"):
            raise PatchError(f"{op['key']} takes one part, not {name}")
        n, off = (4, 48) if op["key"] == "rotation" else (3, 36)
        off += at[op["node"]]
        new = floats(op["value"], n)
        if op.get("expect"):
            old, want = struct.unpack_from(f"<{n}f", out, off), floats(op["expect"], n)
            same = lambda b: all(abs(x - y) < 1e-4 for x, y in zip(old, b))
            if not same(want) and not same(new):
                warn(f"  note: {op['node']} {op['key']} is now {[round(x, 5) for x in old]} in the game "
                     f"(mod expected {op['expect']}); setting it to {op['value']} anyway")
        struct.pack_into(f"<{n}f", out, off, *new)
    return bytes(out)


def fnv1a64(data):
    h = 0xcbf29ce484222325
    for b in data:
        h = ((h ^ b) * 0x100000001b3) & 0xffffffffffffffff
    return h


def restamp_coarse(coarse, old_mesh, new_mesh):
    """The .coarse made for old_mesh, stamped for new_mesh; None if it was not made for it.
    Right because node edits keep every vertex's number, which is all a .coarse refers to."""
    if coarse[:4] != b"DIGC" or struct.unpack_from("<Q", coarse, 8)[0] != fnv1a64(old_mesh):
        return None
    return coarse[:8] + struct.pack("<Q", fnv1a64(new_mesh)) + coarse[16:]


def apply_ops(text, ops, warn=print):
    """Apply one file's ops to its text; returns the new text."""
    lines = text.split("\n")
    trailing = lines and lines[-1] == ""
    if trailing:
        lines.pop()
    for op in ops:
        if op["op"] == "append":
            lines.extend(op["lines"])
            continue
        if op["op"] == "replace":
            raise PatchError("replace is handled by the caller")
        if op["op"] == "node":
            raise PatchError("node edits only apply to .mesh files")
        blk = find_block(lines, op["table"], op["where"])
        newline = f'{op["key"]} = {op["value"]}'
        if blk is None:
            if op["table"].startswith("[[") or op["table"] == "[]":
                raise PatchError(f"no table {op['table']} {op['where'] or ''}")
            lines.extend([op["table"], newline]); continue
        s, e = blk
        hit = None
        for n in range(s, e):
            m = KEYLINE.match(lines[n])
            if m and m.group(2) == op["key"]:
                hit = n; break
        if hit is None:
            last = e
            while last > s and not lines[last - 1].strip():
                last -= 1
            lines.insert(last, newline)
            continue
        m = KEYLINE.match(lines[hit])
        last = value_end(lines, hit, e)
        if last is None:
            raise PatchError(f"{op['key']} in {op['table']} has a value that never closes; cannot set")
        old = " ".join([m.group(3)] + [l.strip() for l in lines[hit + 1:last + 1]])
        if op.get("expect") is not None and squash(old) not in (squash(op["expect"]), squash(op["value"])):
            warn(f"  note: {op['table']} {op['key']} is now {old} in the game (mod expected "
                 f"{op['expect']}); setting it to {op['value']} anyway")
        lines[hit:last + 1] = [m.group(1) + newline]
    return "\n".join(lines) + ("\n" if trailing else "")


def diff_to_ops(base, mod, path):
    """Express mod text as ops on base text; raise PatchError if it can't."""
    import difflib
    a, b = base.split("\n"), mod.split("\n")
    sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    ops = []

    def table_at(lines, n):
        head = None
        for k in range(n, -1, -1):
            if k < len(lines) and HEADER.match(lines[k]):
                head = lines[k].split("#")[0].strip(); hk = k; break
        if head is None:
            return "[]", None
        where = None
        if head.startswith("[["):
            for l in lines[hk + 1:]:
                if HEADER.match(l):
                    break
                m = KEYLINE.match(l)
                if m and m.group(2) == "name":
                    where = norm(l); break
            if where is None:
                raise PatchError(f"{path}: {head} block without a name key")
        return head, where

    trailing_blank = len(a) and a[-1] == ""
    end_a = len(a) - (1 if trailing_blank else 0)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if tag == "insert" and i1 >= end_a:
            body = [l for l in b[j1:j2]]
            if trailing_blank and body and body[-1] == "":
                body = body[:-1]
            ops.append({"op": "append", "lines": body}); continue
        if tag == "replace" and i2 - i1 == j2 - j1:
            for ka, kb in zip(range(i1, i2), range(j1, j2)):
                ma, mb = KEYLINE.match(a[ka]), KEYLINE.match(b[kb])
                if not (ma and mb and ma.group(2) == mb.group(2)):
                    raise PatchError(f"{path} line {ka + 1}: change is not a 'key = value' edit")
                table, where = table_at(a, ka)
                ops.append({"op": "set", "table": table, "where": where, "key": ma.group(2),
                            "value": mb.group(3), "expect": ma.group(3)})
            continue
        if tag == "insert":
            for kb in range(j1, j2):
                mb = KEYLINE.match(b[kb])
                if not mb:
                    raise PatchError(f"{path}: inserted line {kb + 1} is not 'key = value'")
                table, where = table_at(b, kb)
                ops.append({"op": "set", "table": table, "where": where, "key": mb.group(2),
                            "value": mb.group(3), "expect": None})
            continue
        raise PatchError(f"{path}: lines {i1 + 1}-{i2} changed in a way a patch cannot express "
                         f"(deleted or restructured)")
    return ops


def write(meta, files):
    out = ["dtpatch 1", f"name: {meta['name']}"]
    if meta.get("version"):
        out.append(f"version: {meta['version']}")
    if meta.get("game"):
        out.append(f"game: {meta['game']}")
    if meta.get("description"):
        out.append(f"description: {meta['description']}")
    for k in LIST_KEYS:
        out += [f"{k}: {v}" for v in meta.get(k, [])]
    for path, ops in files.items():
        out += ["", f"file {path}"]
        for op in ops:
            if op["op"] == "set":
                t = op["table"] + (f" ({op['where']})" if op["where"] else "")
                if op.get("expect") is not None:
                    out.append(f"expect {t} {op['key']} = {op['expect']}")
                out.append(f"set {t} {op['key']} = {op['value']}")
            elif op["op"] == "append":
                out.append("append")
                out += [f"| {l}" if l else "|" for l in op["lines"]]
                out.append("end")
            elif op["op"] == "node":
                was = f" was {op['expect']}" if op.get("expect") else ""
                out.append(f"node {op['node']} {op['key']} = {op['value']}{was}")
            elif op["op"] == "replace":
                out.append(f"replace {path}")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    # dtpatch.py PATCH BASE_DIR OUT_DIR: apply a patch to unpacked files (for testing)
    import os
    patch, base, out = sys.argv[1:4]
    meta, files = parse(open(patch, encoding="utf-8").read())
    for path, ops in files.items():
        dst = os.path.join(out, path); os.makedirs(os.path.dirname(dst), exist_ok=True)
        if path.endswith(".mesh"):
            old = open(os.path.join(base, path), "rb").read()
            new = apply_mesh_ops(old, ops)
            open(dst, "wb").write(new)
            far = path[:-5] + ".coarse"
            if os.path.exists(os.path.join(base, far)):
                stamped = restamp_coarse(open(os.path.join(base, far), "rb").read(), old, new)
                if stamped:
                    open(os.path.join(out, far), "wb").write(stamped)
            continue
        text = open(os.path.join(base, path), encoding="utf-8").read()
        open(dst, "w", encoding="utf-8", newline="").write(apply_ops(text, ops))
    print(f"applied {meta['name']}: {len(files)} file(s)")
