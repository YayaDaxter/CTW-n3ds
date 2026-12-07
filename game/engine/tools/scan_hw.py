"""Find every function in the main ARM9 image that uses SWI or CP15 (those must be patched on the 3DS).
usage: scan_hw.py ROM"""
import csv
import sys
from pathlib import Path

from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM, CS_MODE_THUMB

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from ds9image import build_segments

rom = Path(sys.argv[1]).read_bytes()
segs, _, _ = build_segments(rom)
mem = {}
for a, d in segs:
    mem[a] = d


def read(addr, n):
    for base, d in mem.items():
        if base <= addr < base + len(d):
            return d[addr - base: addr - base + n]
    return b""


funcs = []
for r in csv.DictReader(open(HERE.parents[1] / "ctw-native-pica" / "symbols.csv")):
    if r["bank"] != "main" or r["symbol"].startswith("."):
        continue
    funcs.append((int(r["address"], 16), int(r["bytes"]), r["symbol"].split("\t")[0]))

arm = Cs(CS_ARCH_ARM, CS_MODE_ARM)
thb = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
arm.detail = thb.detail = False


def sweep(cs, addr, data):
    n = 0
    out = []
    for i in cs.disasm(data, addr):
        n += i.size
        out.append(i)
    return n, out


hits = []
for addr, size, name in funcs:
    if size <= 0:
        continue
    data = read(addr, size)
    if not data:
        continue
    na, ia = sweep(arm, addr, data) if addr % 4 == 0 else (0, [])
    nt, it = sweep(thb, addr, data)
    # pick the mode that decodes more of the function
    mode, ins = ("A", ia) if na >= nt else ("T", it)
    for i in ins:
        m = i.mnemonic
        if m in ("svc", "swi") or (m in ("mrc", "mcr", "mrc2", "mcr2", "mrrc", "mcrr") and "p15" in i.op_str):
            hits.append((addr, mode, name, f"{i.address:#x} {m} {i.op_str}"))
            break

print(f"{len(hits)} functions with SWI/CP15")
for a, mode, name, txt in hits:
    print(f"{a:#010x} {mode} {name:<48} {txt}")
