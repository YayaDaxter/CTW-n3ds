"""NDS cartridge layout (only what the port needs).  Port of game/engine/tools/ds9image.py build_segments and of
mkimg.py overlay_bytes, standard library only, so the builder runs on a plain Python on Mac and Windows."""
import struct

HEADER_SIZE = 0x200


class Header:
    """the fields of the cartridge header the builder reads"""

    def __init__(self, rom):
        if len(rom) < HEADER_SIZE:
            raise ValueError("file too short for an NDS header")
        h = rom[:HEADER_SIZE]
        self.title = h[0:12].rstrip(b"\0").decode("latin-1")
        self.game_code = h[12:16].decode("latin-1")
        self.maker = h[16:18].decode("latin-1")
        self.capacity = h[0x14]                          # chip size = 128 KB << capacity
        self.revision = h[0x1E]
        self.arm9_off, self.arm9_entry, self.arm9_load, self.arm9_size = struct.unpack_from("<4I", h, 0x20)
        self.arm7_off, self.arm7_entry, self.arm7_load, self.arm7_size = struct.unpack_from("<4I", h, 0x30)
        (self.fnt_off, self.fnt_size, self.fat_off, self.fat_size,
         self.ovt9_off, self.ovt9_size, self.ovt7_off, self.ovt7_size) = struct.unpack_from("<8I", h, 0x40)
        self.used_size = struct.unpack_from("<I", h, 0x80)[0]
        self.header_crc = struct.unpack_from("<H", h, 0x15E)[0]

    @property
    def chip_size(self):
        return 0x20000 << self.capacity


def crc16(data, crc=0xFFFF):
    """CRC-16/MODBUS, the NDS header checksum (over 0x000..0x15D, stored at 0x15E)"""
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def header_crc_ok(rom):
    return crc16(rom[:0x15E]) == struct.unpack_from("<H", rom, 0x15E)[0]


def fat_entry(rom, file_id):
    h = Header(rom)
    if 8 * (file_id + 1) > h.fat_size:
        raise ValueError(f"file id {file_id} outside the FAT")
    return struct.unpack_from("<2I", rom, h.fat_off + 8 * file_id)


def overlays9(rom):
    """[(ovl_id, ram_address, ram_size, bss_size, file_id, flags)] of the ARM9 overlay table"""
    h = Header(rom)
    out = []
    for i in range(h.ovt9_size // 32):
        e = struct.unpack_from("<8I", rom, h.ovt9_off + 32 * i)
        out.append((e[0], e[1], e[2], e[3], e[6], e[7]))
    return out


def overlay_bytes(rom, ovl_id):
    """(ram address, bytes) of an uncompressed ARM9 overlay (mkimg.py overlay_bytes)"""
    for oid, addr, _, _, file_id, flags in overlays9(rom):
        if oid == ovl_id:
            if flags & 0x01000000:
                raise ValueError(f"overlay {ovl_id} is compressed")
            fs, fe = fat_entry(rom, file_id)
            return addr, rom[fs:fe]
    raise ValueError(f"overlay {ovl_id} not found")


def arm9_binary(rom):
    h = Header(rom)
    return rom[h.arm9_off:h.arm9_off + h.arm9_size]


def build_segments(rom):
    """what the DS C runtime leaves in memory: main binary, ITCM and DTCM autoload blocks (ds9image.py).
    Returns ([(address, bytes)], entry, (bss_start, bss_end))."""
    off, entry, load, size = struct.unpack_from("<4I", rom, 0x20)
    if load != 0x02000000:
        raise ValueError(f"ARM9 load address {load:#x}, expected 0x02000000")
    main = rom[off:off + size]
    lst, lend, start, bss0, bss1 = struct.unpack_from("<5I", main, 0xB68)
    segs = [(0x02000000, main[: start - 0x02000000])]
    pos = start - 0x02000000
    p = lst - 0x02000000
    while p < lend - 0x02000000:
        addr, n, _bss = struct.unpack_from("<3I", main, p)
        segs.append((addr, main[pos:pos + n]))
        pos += n
        p += 12
    return segs, entry, (bss0, bss1)


class Image:
    """the pristine guest memory 0x01FF8000..0x02800000 built from the segments (mkimg.py 'pristine')"""
    BASE = 0x01FF8000
    SIZE = 0x808000

    def __init__(self, rom):
        self.segs, self.entry, self.bss = build_segments(rom)
        ram = bytearray(self.SIZE)
        for a, d in self.segs:
            ram[a - self.BASE:a - self.BASE + len(d)] = d
        self.ram = bytes(ram)

    def read(self, addr, n):
        if not (self.BASE <= addr and addr + n <= self.BASE + self.SIZE):
            raise ValueError(f"image read {addr:#x}+{n} outside the guest RAM")
        return self.ram[addr - self.BASE:addr - self.BASE + n]

    def rd32(self, addr):
        return struct.unpack_from("<I", self.ram, addr - self.BASE)[0]
