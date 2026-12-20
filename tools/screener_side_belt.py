#!/usr/bin/env python3
"""Patch lines that hold the screener's folding side conveyor higher when it is down.

The game's "down" is the conveyor's rest pose in the model: `fold_deg` only says how far it
folds UP from there, and the side belt takes material only when fully down. So the rest pose
itself is turned about the hinge: the mesh parts, the belt loop and its rollers, and the
collision boxes. `fold_deg` shrinks by the same angle, so the travel position stays put.

Usage: screener_side_belt.py DEGREES   (reads extracted/, prints `file` sections to paste
into a .dtpatch; leave [screen] fold lines out of any other section for screener.toml)
"""
import math, os, struct, sys, tomllib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
M = os.path.join(ROOT, "extracted", "machines")
deg = float(sys.argv[1]); a = math.radians(deg); C, S = math.cos(a), math.sin(a)
cfg = tomllib.load(open(os.path.join(M, "screener.toml"), "rb"))["screen"]
rig_text = open(os.path.join(M, "screener_rig.toml"), encoding="utf-8").read()
_, HY, HZ = cfg["fold_pivot"]


def turn(z, y):
    return HZ + (z - HZ) * C - (y - HY) * S, HY + (y - HY) * C + (z - HZ) * S


def arr(v, p=5):
    return "[" + ", ".join(f"{x + 0.0:.{p}f}" for x in v) + "]"


def tilt(q, d):                                   # q (about x only), nose raised by d radians
    h = math.atan2(q[0], q[3]) - d / 2
    return [math.sin(h), 0.0, 0.0, math.cos(h)]


mesh = open(os.path.join(M, "screener.mesh"), "rb").read()
parts = {}
for o in range(24, 24 + 64 * struct.unpack_from("<I", mesh, 8)[0], 64):
    parts[mesh[o:o + 32].split(b"\0")[0].decode()] = (struct.unpack_from("<3f", mesh, o + 36),
                                                      struct.unpack_from("<4f", mesh, o + 48))
ram, rod = parts["side_ram"], parts["side_ram_rod"]
hz, hy = turn(HZ + rod[0][2], HY + rod[0][1])     # the rod's eye on the conveyor, turned
aim = math.atan2(hy - ram[0][1], hz - ram[0][2])  # the ram points at it
local = aim - a                                   # seen from the turned conveyor
print("file machines/screener.mesh")
for name, q in (("side_conveyor", [-math.sin(a / 2), 0, 0, math.cos(a / 2)]),
                ("side_ram", [-math.sin(aim / 2), 0, 0, math.cos(aim / 2)]),
                ("side_ram_rod", [0, math.cos(local / 2), -math.sin(local / 2), 0])):
    print(f"node {name} rotation = {arr(q, 6)} was {arr(parts[name][1], 6)}")

print("\nfile machines/screener_rig.toml")
side = rig_text.split("[loop.side]\n", 1)[1].split("\n[[", 1)[0]
old = next(l for l in side.split("\n") if l.startswith("points = ")).split(" = ", 1)[1]
pts = tomllib.loads("p = " + old)["p"]
print("set [loop.side] points = [" + ", ".join(f"[{z:.5f}, {y:.5f}, 0]" for z, y in
                                              (turn(p[0], p[1]) for p in pts)) + "]")
for block in rig_text.split("[[side_support]]\n")[1:]:
    kv = dict(l.split(" = ", 1) for l in block.split("\n[[", 1)[0].strip().split("\n"))
    z, y = turn(float(kv["z"]), float(kv["y"]))
    if abs(z - float(kv["z"])) < 5e-6 and abs(y - float(kv["y"])) < 5e-6:
        continue                                  # the hinge roller itself
    where = f"[[side_support]] (z = {kv['z']})"   # y first: z is what finds the block
    print(f"expect {where} y = {kv['y']}\nset {where} y = {y:.5f}")
    print(f"set {where} z = {z:.5f}")

print("\nfile machines/screener.toml")
print(f"expect [screen] fold_deg = {cfg['fold_deg']}\nset [screen] fold_deg = {cfg['fold_deg'] - deg:g}")


def boxes(turned):
    out = []
    for b in cfg["fold_boxes"]:
        x, y, z = b["center"]; q = b["rot"]
        if turned:
            z, y = turn(z, y); q = tilt(q, a)
        f = (lambda v: arr(v, 5)) if turned else str
        out.append(f"{{ center = {f([x, y, z])}, half = {b['half']}, rot = {f(q)} }}")
    return "[" + ", ".join(out) + "]"


print(f"expect [screen] fold_boxes = {boxes(False)}\nset [screen] fold_boxes = {boxes(True)}")
