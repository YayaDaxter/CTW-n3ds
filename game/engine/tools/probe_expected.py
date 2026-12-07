"""Run two original ARM9 routines in Unicorn to produce expected values for probe-map."""
import struct
import sys
from pathlib import Path

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_MODE_THUMB
from unicorn.arm_const import *

sys.path.insert(0, str(Path(__file__).parent))
from ds9image import build_segments

rom = Path(sys.argv[1]).read_bytes()
segs, entry, bss = build_segments(rom)
ANGLES = [0, 0x0800, 0x1000, 0x2000, 0x3000, 0x4000, 0x6000, 0x8000, 0xC000, 0xE000, 12345, 54321]


def machine():
    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mu.mem_map(0x01FF8000, 0x408000)
    mu.mem_map(0x027E0000, 0x4000)
    mu.mem_map(0x07000000, 0x10000)
    for a, d in segs:
        mu.mem_write(a, d)
    return mu


def call(mu, addr, thumb, *args):
    for i, a in enumerate(args):
        mu.reg_write(UC_ARM_REG_R0 + i, a)
    mu.reg_write(UC_ARM_REG_SP, 0x07008000)
    mu.reg_write(UC_ARM_REG_LR, 0x07000001 if thumb else 0x07000000)
    # Unicorn picks the instruction set from bit 0 of the start address.
    mu.emu_start(addr | (1 if thumb else 0), 0x07000000, count=100000)
    return mu.reg_read(UC_ARM_REG_R0)


mu = machine()
print("// fastsin(int) at 0x01ff8114 (ARM)")
vals = [call(mu, 0x01FF8114, False, a) & 0xFFFFFFFF for a in ANGLES]
print("static const struct { int angle; unsigned expect; } fastsinCases[] = {")
for a, v in zip(ANGLES, vals):
    print(f"    {{{a:#x}, {v:#x}u}},")
print("};")

# CMatrix43::MakeIdentity() at 0x01ff8160 (Thumb) writes the 3x3 diagonal + zeroes.
buf = 0x023F0000
mu.mem_write(buf, bytes([0xAA]) * 0x28)
call(mu, 0x01FF8160, True, buf)
out = bytes(mu.mem_read(buf, 0x28))
words = struct.unpack("<10I", out)
print("// MakeIdentity result words")
print("static const unsigned identityExpect[10] = {" + ", ".join(f"{w:#x}u" for w in words) + "};")
