"""Static scan: which functions of the main ARM9 image touch DS hardware registers (IO window 0x04000000..).
A function qualifies when its body contains a 32-bit literal in the IO window or builds 0x04000000 with
"movs rX,#4; lsls rX,rX,#24".  Output is merged with iosites.json (dynamic survey) for the 3DS patch list.
usage: scan_io.py ROM [--write]   (--write stores the static list in game/engine/iosites_static.json)"""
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


funcs = []
for r in csv.DictReader(open(HERE.parents[1] / "ctw-native-pica" / "symbols.csv")):
    if r["bank"] != "main" or r["symbol"].startswith("."):
        continue
    funcs.append((int(r["address"], 16), int(r["bytes"]), r["symbol"].split("\t")[0]))


def io_cat(off):
    cats = [(0x0B0, 0x0E0, "dma"), (0x240, 0x24A, "vramcnt"), (0x280, 0x2C0, "divsqrt"), (0x400, 0x600, "gx"),
            (0x208, 0x220, "irq"), (0x100, 0x110, "timer"), (0x180, 0x1A0, "ipc"), (0x1A0, 0x1C0, "card"),
            (0x004, 0x008, "dispstat/vcount"), (0x130, 0x138, "keys"), (0x600, 0x604, "gxstat"),
            (0x300, 0x308, "power/postflg")]
    for lo, hi, n in cats:
        if lo <= off < hi:
            return n
    return None


out = {}
for addr, size, name in funcs:
    if size < 4:
        continue
    d = read(addr, size)
    found = {}
    # aligned literal words (ARM and Thumb literal pools are word aligned)
    for o in range(0, len(d) - 3, 2):
        w = struct.unpack_from("<I", d, o)[0]
        if (addr + o) % 4 == 0 and 0x04000000 <= w < 0x04001100:
            found[io_cat(w - 0x04000000) or "other"] = 1
        if (addr + o) % 4 == 0 and 0x04100000 <= w < 0x04100010:
            found["ipc-fifo-recv"] = 1
    # Thumb: movs rd,#4 ; lsls rd,rd,#24  -> 0x04000000
    for o in range(0, len(d) - 3, 2):
        h1, h2 = struct.unpack_from("<HH", d, o)
        if (h1 & 0xF8FF) == 0x2004:
            rd = (h1 >> 8) & 7
            if h2 == (0x0600 | (rd << 3) | rd):
                found["base4<<24"] = 1
    if found:
        out[name] = {"addr": addr, "size": size, "cats": sorted(found)}

dyn = json.loads((HERE.parent / "iosites.json").read_text()) if (HERE.parent / "iosites.json").exists() else {}
print(f"{len(out)} functions with IO literals in the main binary; {len(dyn)} seen dynamically")
missing = [n for n in out if n not in dyn]
print(f"static-only candidates ({len(missing)}):")
for n in sorted(missing, key=lambda k: out[k]["addr"]):
    e = out[n]
    print(f"  {e['addr']:#x} {e['size']:5d} {','.join(e['cats']):28s} {n[:90]}")
extra = [n for n in dyn if n not in out]
print(f"dynamic-only (not found statically): {extra}")
if "--write" in sys.argv:
    (HERE.parent / "iosites_static.json").write_text(json.dumps(out, indent=1, sort_keys=True))
