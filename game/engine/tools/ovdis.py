"""Disassemble code of an overlay (Thumb or ARM), annotating call targets with symbol names.
usage: ovdis.py ROM OVERLAY_ID ADDR_HEX BYTES [arm|thumb]"""
import csv
import struct
import sys
from pathlib import Path

from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM, CS_MODE_THUMB

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from ds9image import build_segments

rom = Path(sys.argv[1]).read_bytes()
oid = int(sys.argv[2])
addr = int(sys.argv[3], 16)
n = int(sys.argv[4], 0)
mode = sys.argv[5] if len(sys.argv) > 5 else "thumb"

fat, = struct.unpack_from("<I", rom, 0x48)
ovt, = struct.unpack_from("<I", rom, 0x50)
_, ram, size, bss, ss, se, fid, comp = struct.unpack_from("<8I", rom, ovt + oid * 32)
st, en = struct.unpack_from("<II", rom, fat + fid * 8)
ov = rom[st:en]

names = {}
for r in csv.DictReader(open(HERE.parents[1] / "ctw-native-pica" / "symbols.csv")):
    if r["symbol"].startswith("."):
        continue
    if r["bank"] == "main" or r["bank"] == f"overlay_{oid:03d}":
        names[int(r["address"], 16) & ~1] = r["symbol"].split("\t")[0]

segs, _, _ = build_segments(rom)


def code_at(a, k):
    if ram <= a < ram + len(ov):
        return ov[a - ram:a - ram + k]
    for b, d in segs:
        if b <= a < b + len(d):
            return d[a - b:a - b + k]
    return b""


cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB if mode == "thumb" else CS_MODE_ARM)
for i in cs.disasm(code_at(addr, n), addr):
    note = ""
    if i.mnemonic in ("bl", "blx", "b") and i.op_str.startswith("#"):
        t = int(i.op_str[1:], 0) & ~1
        note = f"   ; {names.get(t, '')}"
    print(f"  {i.address:#x}: {i.mnemonic} {i.op_str}{note}")
