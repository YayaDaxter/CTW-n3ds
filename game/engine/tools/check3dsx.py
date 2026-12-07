"""Check a .3dsx the way the loaders read it: every relocated word must have a valid sub-type nibble.

A word with top nibble != 0 in the absolute table (or > 1 in the relative table) makes Azahar refuse the file and
the console loader mis-relocate it.  GCC can produce such words when it folds an array access with a large
constant index into a biased pointer (see game/port3ds/source/compose2d.c, lcdc_bank).
usage: check3dsx.py FILE.3dsx [FILE.elf]   (exit 1 on problems; with the ELF the bad spots are named)"""
import struct
import subprocess
import sys

d = open(sys.argv[1], "rb").read()
magic, hs, rhs, ver, flags, cs, rs, ds, bss = struct.unpack_from("<4sHHIIIIII", d, 0)
if magic != b"3DSX":
    sys.exit("not a 3DSX file")
nt = rhs // 4
pos = hs
rel = []
for seg in range(3):
    rel.append(struct.unpack_from("<%dI" % nt, d, pos))
    pos += rhs
segs = []
for size in (cs, rs, ds - bss):
    segs.append(d[pos:pos + size])
    pos += size
bases = (0x00100000, 0x00100000 + ((cs + 0xFFF) & ~0xFFF),
         0x00100000 + ((cs + 0xFFF) & ~0xFFF) + ((rs + 0xFFF) & ~0xFFF))
bad = []
for seg in range(3):
    for t in range(nt):
        entries = [struct.unpack_from("<HH", d, pos + 4 * i) for i in range(rel[seg][t])]
        pos += 4 * rel[seg][t]
        if t >= 2:
            continue
        p = 0
        for skip, patch in entries:
            p += skip
            for _ in range(patch):
                if p * 4 + 4 <= len(segs[seg]):
                    w = struct.unpack_from("<I", segs[seg], p * 4)[0]
                    if (t == 0 and w >> 28) or (t == 1 and w >> 28 > 1):
                        bad.append((bases[seg] + p * 4, w, "abs" if t == 0 else "rel"))
                p += 1
for addr, w, kind in bad:
    where = ""
    if len(sys.argv) > 2:
        tool = "/opt/devkitpro/devkitARM/bin/arm-none-eabi-addr2line"
        where = subprocess.run([tool, "-f", "-e", sys.argv[2], hex(addr)], capture_output=True, text=True).stdout.split("\n")[0]
    print(f"BAD {kind} relocation at {addr:#x}: word {w:#010x} {where}")
print(f"{sys.argv[1]}: {len(bad)} bad relocations")
sys.exit(1 if bad else 0)
