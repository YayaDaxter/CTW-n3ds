"""The boot splash: the game's own briefcase picture (the bottom screen of its opening, 'openbottom_briefcase'),
taken from the user's ROM at build time and written as romfs:/splash.bin for main.c (splash_show).

The picture is a DS text background in ROM.WAD (wad.py):
    openbottom_briefcase_screen.bin   u16 width, u16 height (in 8x8 tiles; bit 15 of the height marks 4bpp - clear
                                      here: 8bpp), then width*height u16 entries (tile 0-9, h-flip 10, v-flip 11)
    openbottom_briefcase_tiles.bin    8bpp tiles, 64 bytes each
    briefcasebackground.pal           256 x u16 BGR555

splash.bin (little endian, ~49 KB):
    'CTWS', u32 version 1, u16 width 256, u16 height 192, u32 CRC32 of the rest
    256 x u16 palette (BGR555, as the DS stores it)
    width*height u8 palette indices, row by row from the top

It is made from the game's data: private like ctw_prep.bin, never published (docs/RELEASE_CHECKLIST.md)."""
import struct
import zlib

from . import wad

MAGIC = b"CTWS"
VERSION = 1
HEAD = struct.Struct("<4sIHHI")
SCREEN, TILES, PALETTE = "openbottom_briefcase_screen.bin", "openbottom_briefcase_tiles.bin", "briefcasebackground.pal"
# SHA-256 of splash.bin from the supported dump (rom.py EXPECT): the builder refuses anything else
SHA256 = "eab9f9ceb894c90e6862de9f915a2d384551c10c6718f8693922e920aba6c9dd"


class SplashError(Exception):
    pass


def decode(rom):
    """(width, height, palette bytes (512), index bytes (width*height)) of the briefcase picture"""
    return decode_bg(rom, SCREEN, TILES, PALETTE)


def decode_bg(rom, screen, tiles_name, palette):
    """(width, height, palette bytes (512), index bytes) of an 8bpp DS text background in ROM.WAD (the opening's
    pictures: openbottom_briefcase here, tc_12 for the HOME banner in banner.py)"""
    w = wad.Wad(rom)
    scr, tiles, pal = w.file(screen), w.file(tiles_name), w.file(palette)
    if len(scr) < 4 or len(pal) != 512 or len(tiles) % 64:
        raise SplashError(f"unexpected sizes of {screen} / {tiles_name} / {palette}")
    tw, th = struct.unpack_from("<HH", scr, 0)
    if th & 0x8000:
        raise SplashError(f"{screen} is 4bpp (expected 8bpp)")
    if len(scr) != 4 + 2 * tw * th:
        raise SplashError(f"{screen} has the wrong size")
    width, height = 8 * tw, 8 * th
    ntiles = len(tiles) // 64
    pix = bytearray(width * height)
    for ty in range(th):
        for tx in range(tw):
            e, = struct.unpack_from("<H", scr, 4 + 2 * (ty * tw + tx))
            t = e & 0x3FF
            if t >= ntiles:
                raise SplashError(f"{screen} names tile {t}, only {ntiles} tiles")
            hf, vf = e & 0x400, e & 0x800
            for y in range(8):
                sy = 7 - y if vf else y
                row = tiles[64 * t + 8 * sy:64 * t + 8 * sy + 8]
                if hf:
                    row = row[::-1]
                o = (8 * ty + y) * width + 8 * tx
                pix[o:o + 8] = row
    return width, height, bytes(pal), bytes(pix)


def build(rom):
    """splash.bin bytes"""
    width, height, pal, pix = decode(rom)
    body = pal + pix
    return HEAD.pack(MAGIC, VERSION, width, height, zlib.crc32(body)) + body


def ppm(data):
    """splash.bin -> a PPM (dev check of the decode; a .ppm is private as well)"""
    magic, ver, width, height, crc = HEAD.unpack_from(data, 0)
    body = data[HEAD.size:]
    if magic != MAGIC or ver != VERSION or zlib.crc32(body) != crc:
        raise SplashError("not a splash.bin")
    pal = struct.unpack_from("<256H", body, 0)
    rgb = bytearray()
    for i in body[512:512 + width * height]:
        c = pal[i]
        r, g, b = c & 31, c >> 5 & 31, c >> 10 & 31       # 5 -> 8 bits as splash.c expands them
        rgb += bytes((r << 3 | r >> 2, g << 3 | g >> 2, b << 3 | b >> 2))
    return b"P6\n%d %d\n255\n" % (width, height) + bytes(rgb)
