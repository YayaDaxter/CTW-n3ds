"""Build the post-crt0 memory image of the CTW (YGXP rev 0) ARM9 binary.

Output ds9.bin layout (little endian):
    u32 magic 'DS9I', u32 segment_count
    segment_count x { u32 address, u32 size, u32 file_offset }
    payload bytes
Segments are what the DS C runtime would have left in memory: main binary,
ITCM autoload block, DTCM autoload block. BSS ranges are implicitly zero.
"""
import struct
import sys
from pathlib import Path


def build_segments(rom: bytes):
    off, entry, load, size = struct.unpack_from("<4I", rom, 0x20)
    assert load == 0x02000000, hex(load)
    main = rom[off:off + size]
    lst, lend, start, bss0, bss1 = struct.unpack_from("<5I", main, 0xB68)
    segs = [(0x02000000, main[: start - 0x02000000])]
    pos = start - 0x02000000
    p = lst - 0x02000000
    while p < lend - 0x02000000:
        addr, n, bss = struct.unpack_from("<3I", main, p)
        segs.append((addr, main[pos:pos + n]))
        pos += n
        p += 12
    return segs, entry, (bss0, bss1)


def write_image(rom: bytes, out: Path):
    segs, entry, bss = build_segments(rom)
    head = struct.pack("<4sI", b"DS9I", len(segs))
    table = b""
    payload = b""
    base = len(head) + 12 * len(segs)
    for addr, data in segs:
        table += struct.pack("<3I", addr, len(data), base + len(payload))
        payload += data
    out.write_bytes(head + table + payload)
    return segs, entry, bss


if __name__ == "__main__":
    rom = Path(sys.argv[1]).read_bytes()
    segs, entry, bss = write_image(rom, Path(sys.argv[2]))
    for a, d in segs:
        print(f"segment {a:#010x} size {len(d):#x}")
    print(f"entry {entry:#x}  static bss {bss[0]:#x}-{bss[1]:#x}")
