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
  replace textures/foo.png                (whole file from <name>-files/<path>
                                           beside the patch; for a mod's own
                                           assets, never the game's)

Tables: [name] is the line '[name]' at column 0; [] is the file's top level
(before the first table); [[name]] (key = value) is the array-table block of
that name containing the line 'key = value'. A table runs to the next line
starting with '['. 'set' replaces the line 'key = ...' in the table, or adds
it after the table's last non-blank line; a missing [name] table is added at
the end of the file.
"""
import re, sys

HEADER = re.compile(r"^\[\[?[^\[\]\s]+\]\]?\s*(#.*)?$")
TABLE_SPEC = re.compile(r"^(\[\[[^\]]+\]\]|\[[^\]]*\])\s*(?:\(([^)]*)\))?\s*")
KEYLINE = re.compile(r"^(\s*)([A-Za-z0-9_\-]+)\s*=\s*(.*?)\s*$")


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
        old = m.group(3)
        if old.count("[") != old.count("]") or old.count("{") != old.count("}"):
            raise PatchError(f"{op['key']} in {op['table']} has a multi-line value; cannot set")
        if op.get("expect") is not None and old != op["expect"] and old != op["value"]:
            warn(f"  note: {op['table']} {op['key']} is now {old} in the game (mod expected "
                 f"{op['expect']}); setting it to {op['value']} anyway")
        lines[hit] = m.group(1) + newline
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
            elif op["op"] == "replace":
                out.append(f"replace {path}")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    # dtpatch.py PATCH BASE_DIR OUT_DIR: apply a patch to unpacked files (for testing)
    import os
    patch, base, out = sys.argv[1:4]
    meta, files = parse(open(patch, encoding="utf-8").read())
    for path, ops in files.items():
        text = open(os.path.join(base, path), encoding="utf-8").read()
        dst = os.path.join(out, path); os.makedirs(os.path.dirname(dst), exist_ok=True)
        open(dst, "w", encoding="utf-8", newline="").write(apply_ops(text, ops))
    print(f"applied {meta['name']}: {len(files)} file(s)")
