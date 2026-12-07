"""Static scan, second pass: ARM functions that reach DS hardware registers WITHOUT a literal.
scan_io.py only finds 32-bit literals in the IO window (and the Thumb "movs #4; lsls #24" idiom).  ARM code can
build the base with one instruction, "mov rX, #0x4000000", and reach a register with an immediate offset
("str r1, [rX, #0x290]") or "add rY, rX, #0x280": no literal at all.  Such functions ran natively on the 3DS and
wrote plain memory instead of the divider / square root unit (console test9: the ambush cars of the intro never
arrived, the credits camera lost its car).
usage: scan_io_arm.py ROM [--write]   (--write merges the result into game/engine/iosites_static.json)"""
import csv
import json
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from ds9image import build_segments

rom = Path(sys.argv[1]).read_bytes()
segs, _, _ = build_segments(rom)


def read(addr, n):
    for base, d in segs:
        if base <= addr < base + len(d):
            return d[addr - base: addr - base + n]
    return b""


CATS = [(0x0B0, 0x0E0, "dma"), (0x240, 0x24A, "vramcnt"), (0x280, 0x2C0, "divsqrt"), (0x400, 0x600, "gx"),
        (0x208, 0x220, "irq"), (0x100, 0x110, "timer"), (0x180, 0x1A0, "ipc"), (0x1A0, 0x1C0, "card"),
        (0x004, 0x008, "dispstat/vcount"), (0x130, 0x138, "keys"), (0x600, 0x604, "gxstat"),
        (0x300, 0x308, "power/postflg")]


def io_cat(off):
    for lo, hi, n in CATS:
        if lo <= off < hi:
            return n
    return "other"


def ror(v, r):
    return ((v >> r) | (v << (32 - r))) & 0xFFFFFFFF


funcs = []
for r in csv.DictReader(open(HERE.parents[1] / "ctw-native-pica" / "symbols.csv")):
    if r["bank"] != "main" or r["symbol"].startswith("."):
        continue
    funcs.append((int(r["address"], 16), int(r["bytes"]), r["symbol"].split("\t")[0]))

out = {}
for addr, size, name in funcs:
    if size < 8 or addr & 3:
        continue
    d = read(addr, size & ~3)
    words = struct.unpack_from("<%dI" % (len(d) // 4), d)
    base = {}                                   # register -> known address inside the IO window
    found = {}
    for w in words:
        cond = w >> 28
        if cond == 0xF:
            continue
        op = (w >> 21) & 0xF
        if (w & 0x0E000000) == 0x02000000:      # data processing, immediate operand
            imm = ror(w & 0xFF, 2 * ((w >> 8) & 0xF))
            rn, rd = (w >> 16) & 0xF, (w >> 12) & 0xF
            if op == 0xD:                                            # mov rd, #imm
                base[rd] = imm
                continue
            if op in (0x4, 0xC) and rn in base:                      # add / orr rd, rn, #imm
                v = (base[rn] + imm) & 0xFFFFFFFF if op == 0x4 else base[rn] | imm
                base[rd] = v
                if 0x04000004 <= v < 0x04001100:
                    found[io_cat(v - 0x04000000)] = 1
                continue
            if op in (0x8, 0x9, 0xA, 0xB):                           # tst/teq/cmp/cmn: no destination
                continue
            base.pop(rd, None)
        elif (w & 0x0C000000) == 0x04000000:    # ldr / str / ldrb / strb
            rn, rd = (w >> 16) & 0xF, (w >> 12) & 0xF
            if rn in base and not (w & 0x02000000) and (w & 0x00800000) and 0x04000000 <= base[rn] < 0x04001100:
                found[io_cat(base[rn] + (w & 0xFFF) - 0x04000000)] = 1
            if (w & 0x00100000):
                base.pop(rd, None)
        elif (w & 0x0E400090) == 0x00400090:    # ldrh / strh / ldrsb / ldrsh, immediate offset
            rn, rd = (w >> 16) & 0xF, (w >> 12) & 0xF
            if rn in base and (w & 0x00800000) and 0x04000000 <= base[rn] < 0x04001100:
                found[io_cat(base[rn] + (((w >> 4) & 0xF0) | (w & 0xF)) - 0x04000000)] = 1
            if (w & 0x00100000):
                base.pop(rd, None)
        elif (w & 0x0E000000) == 0x00000000:    # data processing, register operand
            if ((w >> 21) & 0xF) not in (0x8, 0x9, 0xA, 0xB):
                base.pop((w >> 12) & 0xF, None)
        elif (w & 0x0E000000) == 0x0A000000 and (w & 0x01000000):   # bl: r0-r3, r12 are lost
            for r in (0, 1, 2, 3, 12):
                base.pop(r, None)
    if found:
        out[name] = {"addr": addr, "cats": sorted(found), "size": size}

stat_path = HERE.parent / "iosites_static.json"
stat = json.loads(stat_path.read_text())
new = 0
for name, e in sorted(out.items(), key=lambda kv: kv[1]["addr"]):
    old = set(stat.get(name, {}).get("cats", []))
    add = set(e["cats"]) - old
    if add:
        new += 1
        print(f"{e['addr']:#010x} {e['size']:5d} {','.join(sorted(add)):24s} {name[:110]}")
        # only the computing units are added: boot / interrupt code (_start, OS_IrqHandler, ...) has its own handling
        if "--write" in sys.argv and "divsqrt" in add:
            ent = stat.setdefault(name, {"addr": e["addr"], "cats": [], "size": e["size"]})
            ent["cats"] = sorted(old | set(e["cats"]))
print(f"{len(out)} ARM functions build the IO base without a literal; {new} are new for the static list")
if "--write" in sys.argv:
    stat_path.write_text(json.dumps(stat, indent=1, sort_keys=True))
    print("iosites_static.json updated")
