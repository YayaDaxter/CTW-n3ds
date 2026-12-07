"""The game's own file archive inside the cartridge: ROM.TOC (directory) + ROM.WAD (data), both files in the root
of the NDS file system.  Standard library only (same layout the dev-side survey tools read).

ROM.TOC (little endian):
    u32 table_size                    bytes of the entry table (a multiple of 8)
    table_size / 8 x entry            u24 name hash (ascending), u24 offset / 256 in ROM.WAD, u16 size index
    u32 count                         entries of the size table
    count x u32 size                  file sizes
A file is found by the hash of its name (name_hash below); names themselves are not stored."""
import struct
from bisect import bisect_left

from . import nds


class WadError(Exception):
    pass


def name_hash(name):
    """the game's 24-bit file name hash (case-insensitive)"""
    v = 0
    for c in name.upper().encode("ascii"):
        v = ((v + c) * 1025) & 0xFFFFFFFF
        v ^= v >> 6
    v = (v * 9) & 0xFFFFFFFF
    v ^= v >> 11
    return (v * 32769) & 0xFFFFFF


def root_file(rom, name):
    """bytes of a file in the root directory of the cartridge's file system (FNT + FAT)"""
    h = nds.Header(rom)
    fnt = rom[h.fnt_off:h.fnt_off + h.fnt_size]
    if len(fnt) < 8:
        raise WadError("the cartridge has no file name table")
    pos, first_id, _ = struct.unpack_from("<IHH", fnt, 0)
    fid = first_id
    want = name.encode("ascii")
    while pos < len(fnt) and fnt[pos]:
        tag = fnt[pos]
        n = tag & 0x7F
        entry = bytes(fnt[pos + 1:pos + 1 + n])
        pos += 1 + n
        if tag & 0x80:                       # a sub-directory: its id follows, it takes no file id here
            pos += 2
            continue
        if entry == want:
            start, end = nds.fat_entry(rom, fid)
            if not 0 <= start <= end <= len(rom):
                raise WadError(f"{name}: extent outside the ROM")
            return memoryview(rom)[start:end]        # no copy: ROM.WAD is most of the cartridge
        fid += 1
    raise WadError(f"{name} not found in the cartridge's root directory")


class Wad:
    def __init__(self, rom):
        toc = root_file(rom, "ROM.TOC")
        self.data = root_file(rom, "ROM.WAD")
        if len(toc) < 8:
            raise WadError("ROM.TOC too short")
        table, = struct.unpack_from("<I", toc, 0)
        if table % 8 or 8 + table > len(toc):
            raise WadError("ROM.TOC: bad entry table size")
        count, = struct.unpack_from("<I", toc, 4 + table)
        if 8 + table + 4 * count != len(toc):
            raise WadError("ROM.TOC: bad size table")
        sizes = struct.unpack_from(f"<{count}I", toc, 8 + table)
        self.keys, self.extents = [], []
        for at in range(4, 4 + table, 8):
            key = int.from_bytes(toc[at:at + 3], "little")
            start = int.from_bytes(toc[at + 3:at + 6], "little") * 256
            si, = struct.unpack_from("<H", toc, at + 6)
            if si >= count or (self.keys and key < self.keys[-1]):
                raise WadError("ROM.TOC: bad entry")
            if start + sizes[si] > len(self.data):
                raise WadError("ROM.TOC: entry outside ROM.WAD")
            self.keys.append(key)
            self.extents.append((start, start + sizes[si]))

    def __len__(self):
        return len(self.keys)

    def file(self, name):
        key = name_hash(name)
        i = bisect_left(self.keys, key)
        if i == len(self.keys) or self.keys[i] != key:
            raise WadError(f"{name} not in ROM.WAD")
        s, e = self.extents[i]
        return bytes(self.data[s:e])
