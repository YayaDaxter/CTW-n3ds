"""Disassemble code from the ds9 image by address.   dis.py ROM ADDR BYTES [arm|thumb]"""
import sys
from pathlib import Path

from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM, CS_MODE_THUMB

sys.path.insert(0, str(Path(__file__).parent))
from ds9image import build_segments

rom = Path(sys.argv[1]).read_bytes()
addr = int(sys.argv[2], 16)
n = int(sys.argv[3], 0)
mode = sys.argv[4] if len(sys.argv) > 4 else "arm"
segs, _, _ = build_segments(rom)
for base, data in segs:
    if base <= addr < base + len(data):
        cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB if mode == "thumb" else CS_MODE_ARM)
        for i in cs.disasm(data[addr - base:addr - base + n], addr):
            print(f"  {i.address:#x}: {i.mnemonic} {i.op_str}")
        break
else:
    print("address not in image")
