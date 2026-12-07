"""Static scan of the OVERLAYS for functions that touch DS hardware registers with side effects.
The overlays are loaded by the game at run time, so mkimg.py's patches (made for the main image) do not cover
them.  usage: scan_ov.py ROM [--json OUT]"""
import csv
import json
import struct
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
rom = Path(sys.argv[1]).read_bytes()
fat, = struct.unpack_from("<I", rom, 0x48)
ovt, ovs = struct.unpack_from("<II", rom, 0x50)
OV = {}
for i in range(ovs // 32):
    oid, ram, size, bss, ss, se, fid, comp = struct.unpack_from("<8I", rom, ovt + i * 32)
    st, en = struct.unpack_from("<II", rom, fat + fid * 8)
    OV[oid] = (ram, st, en)

CATS = [(0x0B0, 0x0E0, "dma"), (0x240, 0x24A, "vramcnt"), (0x280, 0x2C0, "divsqrt"), (0x400, 0x600, "gx"),
        (0x208, 0x220, "irq"), (0x100, 0x110, "timer"), (0x180, 0x1A0, "ipc"), (0x1A0, 0x1C0, "card"),
        (0x004, 0x008, "dispstat/vcount"), (0x130, 0x138, "keys"), (0x600, 0x604, "gxstat"),
        (0x300, 0x308, "power/postflg")]
SIDE = {"gx", "gxstat", "dma", "divsqrt", "vramcnt", "dispstat/vcount", "keys", "irq", "timer", "ipc", "card",
        "power/postflg"}


def io_cat(off):
    for lo, hi, n in CATS:
        if lo <= off < hi:
            return n
    return "other"


def ror(v, r):
    return ((v >> r) | (v << (32 - r))) & 0xFFFFFFFF


def scan(addr, d):
    found = {}
    for o in range((4 - addr % 4) % 4, len(d) - 3, 4):                # literals
        w = struct.unpack_from("<I", d, o)[0]
        if 0x04000000 <= w < 0x04001100:
            found[io_cat(w - 0x04000000) if w != 0x04000000 else "base"] = 1
    for o in range(0, len(d) - 3, 2):                                 # Thumb movs rd,#4 ; lsls rd,rd,#24
        h1, h2 = struct.unpack_from("<HH", d, o)
        if (h1 & 0xF8FF) == 0x2004 and h2 == (0x0600 | (((h1 >> 8) & 7) << 3) | ((h1 >> 8) & 7)):
            found["base"] = 1
    if addr % 4 == 0:                                                 # ARM constant tracking
        base = {}
        for o in range(0, len(d) - 3, 4):
            w = struct.unpack_from("<I", d, o)[0]
            if w >> 28 == 0xF:
                continue
            op = (w >> 21) & 0xF
            if (w & 0x0E000000) == 0x02000000:
                imm = ror(w & 0xFF, 2 * ((w >> 8) & 0xF))
                rn, rd = (w >> 16) & 0xF, (w >> 12) & 0xF
                if op == 0xD:
                    base[rd] = imm
                elif op in (0x4, 0xC) and rn in base:
                    v = (base[rn] + imm) & 0xFFFFFFFF if op == 0x4 else base[rn] | imm
                    base[rd] = v
                    if 0x04000004 <= v < 0x04001100:
                        found[io_cat(v - 0x04000000)] = 1
                elif op not in (0x8, 0x9, 0xA, 0xB):
                    base.pop(rd, None)
            elif (w & 0x0C000000) == 0x04000000:
                rn, rd = (w >> 16) & 0xF, (w >> 12) & 0xF
                if rn in base and not (w & 0x02000000) and (w & 0x00800000) and 0x04000000 <= base[rn] < 0x04001100:
                    found[io_cat(base[rn] + (w & 0xFFF) - 0x04000000)] = 1
                if w & 0x00100000:
                    base.pop(rd, None)
            elif (w & 0x0E400090) == 0x00400090:
                rn, rd = (w >> 16) & 0xF, (w >> 12) & 0xF
                if rn in base and (w & 0x00800000) and 0x04000000 <= base[rn] < 0x04001100:
                    found[io_cat(base[rn] + (((w >> 4) & 0xF0) | (w & 0xF)) - 0x04000000)] = 1
                if w & 0x00100000:
                    base.pop(rd, None)
            elif (w & 0x0E000000) == 0x00000000:
                if op not in (0x8, 0x9, 0xA, 0xB):
                    base.pop((w >> 12) & 0xF, None)
            elif (w & 0x0F000000) == 0x0B000000:
                for r in (0, 1, 2, 3, 12):
                    base.pop(r, None)
    return found


res = defaultdict(list)
for r in csv.DictReader(open(HERE.parents[1] / "ctw-native-pica" / "symbols.csv")):
    if not r["bank"].startswith("overlay_") or r["symbol"].startswith("."):
        continue
    oid = int(r["bank"][8:])
    ram, st, en = OV[oid]
    a, size = int(r["address"], 16), int(r["bytes"])
    if size < 4 or not (ram <= a and a + size <= ram + (en - st)):
        continue
    f = scan(a, rom[st + a - ram: st + a - ram + size])
    if f:
        res[oid].append({"addr": a, "size": size, "cats": sorted(f), "name": r["symbol"].split("\t")[0]})

tot = side = 0
for oid in sorted(res):
    for e in res[oid]:
        tot += 1
        s = set(e["cats"]) & SIDE
        if s or "base" in e["cats"]:
            side += 1
            print(f"ov{oid:03d} {e['addr']:#010x} {e['size']:5d} {','.join(e['cats']):22s} {e['name'][:90]}")
print(f"{tot} overlay functions reference the IO window, {side} with possible side effects")
if "--json" in sys.argv:
    Path(sys.argv[sys.argv.index("--json") + 1]).write_text(json.dumps(res, indent=1))
