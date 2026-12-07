"""List the functions that call a given address (bl/blx/b) in the main ds9 image.
usage: callers.py ROM ADDR_OR_NAME_SUBSTRING"""
import csv
import sys
from pathlib import Path

from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM, CS_MODE_THUMB

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from ds9image import build_segments

rom = Path(sys.argv[1]).read_bytes()
segs, _, _ = build_segments(rom)
funcs = []
for r in csv.DictReader(open(HERE.parents[1] / "ctw-native-pica" / "symbols.csv")):
    if r["bank"] == "main" and not r["symbol"].startswith(".") and int(r["bytes"]) > 0:
        funcs.append((int(r["address"], 16), int(r["bytes"]), r["symbol"].split("\t")[0]))
q = sys.argv[2]
if q.lower().startswith("0x"):
    targets = {int(q, 16)}
else:
    targets = {a for a, _, n in funcs if q in n}
print("targets:", [hex(t) for t in sorted(targets)][:10])


def read(addr, n):
    for base, d in segs:
        if base <= addr < base + len(d):
            return d[addr - base: addr - base + n]
    return b""


arm = Cs(CS_ARCH_ARM, CS_MODE_ARM)
thb = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
for addr, size, name in funcs:
    data = read(addr, size)
    ia = list(arm.disasm(data, addr)) if addr % 4 == 0 else []
    it = list(thb.disasm(data, addr))
    ins = ia if sum(i.size for i in ia) > sum(i.size for i in it) else it
    for i in ins:
        if i.mnemonic.startswith(("bl", "b")) and i.op_str.startswith("#"):
            try:
                t = int(i.op_str[1:], 0)
            except ValueError:
                continue
            if t in targets or (t & ~1) in targets:
                print(f"  {i.address:#x} in {name}: {i.mnemonic} {i.op_str}")
