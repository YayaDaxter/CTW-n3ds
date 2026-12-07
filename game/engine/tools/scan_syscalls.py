"""List calls into the (encrypted, unavailable) secure area 0x02000000..0x020007FF = BIOS call stubs.
usage: scan_syscalls.py ROM"""
import collections
import csv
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


funcs = []
for r in csv.DictReader(open(HERE.parents[1] / "ctw-native-pica" / "symbols.csv")):
    if r["bank"] == "main" and not r["symbol"].startswith(".") and int(r["bytes"]) > 0:
        funcs.append((int(r["address"], 16), int(r["bytes"]), r["symbol"].split("\t")[0]))

arm = Cs(CS_ARCH_ARM, CS_MODE_ARM)
thb = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
calls = collections.defaultdict(lambda: collections.defaultdict(list))
for addr, size, name in funcs:
    data = read(addr, size)
    if not data:
        continue
    ia = list(arm.disasm(data, addr)) if addr % 4 == 0 else []
    it = list(thb.disasm(data, addr))
    ins = ia if sum(i.size for i in ia) > sum(i.size for i in it) else it
    mode = "A" if ins is ia else "T"
    for i in ins:
        if i.mnemonic in ("bl", "blx", "b", "bx") and i.op_str.startswith("#"):
            try:
                t = int(i.op_str[1:], 0)
            except ValueError:
                continue
            if 0x02000000 <= t < 0x02000800:
                calls[t][name].append((mode, i.mnemonic))

print(f"{len(calls)} distinct targets in the secure area")
for t in sorted(calls):
    callers = sorted(calls[t].items(), key=lambda kv: kv[0])
    desc = "; ".join(f"{n}[{v[0][0]}:{v[0][1]}]" for n, v in callers[:5])
    print(f"{t:#010x}  {len(callers):3d} callers  e.g. {desc}")
