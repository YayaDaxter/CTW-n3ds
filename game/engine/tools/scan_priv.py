"""List ARM-mode functions that use privileged/mode-dependent instructions (3DS user mode cannot run them).
usage: scan_priv.py ROM"""
import csv
import re
import sys
from pathlib import Path

from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM, CS_MODE_THUMB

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


arm = Cs(CS_ARCH_ARM, CS_MODE_ARM)
thb = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
pat = re.compile(r"^(msr|mrs|mcr|mrc|cdp|ldc|stc|swi|svc|cps\w*|rfe\w*|srs\w*)")
hits = []
for r in csv.DictReader(open(HERE.parents[1] / "ctw-native-pica" / "symbols.csv")):
    if r["bank"] != "main" or r["symbol"].startswith(".") or int(r["bytes"]) <= 0:
        continue
    addr, size, name = int(r["address"], 16), int(r["bytes"]), r["symbol"].split("\t")[0]
    if addr % 4 or addr < 0x01FF8000:
        continue
    data = read(addr, size)
    ia = list(arm.disasm(data, addr))
    it = list(thb.disasm(data, addr))
    if sum(i.size for i in ia) <= sum(i.size for i in it):
        continue                       # looks like Thumb
    found = []
    for i in ia:
        m = i.mnemonic
        base = re.sub(r"(eq|ne|cs|hs|cc|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le|al)$", "", m)
        txt = f"{m} {i.op_str}"
        if pat.match(base) or (re.match(r"^(ldm|stm)", base) and "^" in i.op_str) or \
           re.match(r"^(subs|movs)", m) and "pc" in i.op_str.split(",")[0]:
            found.append(f"{i.address:#x} {txt}")
    if found:
        hits.append((addr, name, found))

print(f"{len(hits)} ARM functions with privileged instructions")
for a, n, f in hits:
    print(f"{a:#010x} {n}")
    for x in f[:6]:
        print("     ", x)
