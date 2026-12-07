"""Icons of the extra radio stations for the port (radioicon.c: audio/iconNN.bin, "CTWI", u16 width, u16 height,
then width * height pixels R, G, B, A, row 0 on top).

The badges of the known stations are our own drawings, made once by tools/audio/make_station_icons.py and kept in
builder/data/icons/ - the builder copies them unchanged.  A station without one gets default_icon(): the same grey
plate with the file number that the port itself draws for a slot without a file (radioicon.c default_icon), so
the result does not depend on the port's version.  Standard library only."""
import struct
from pathlib import Path

W, H = 32, 24
DIGITS = [(7, 5, 5, 5, 7), (2, 6, 2, 2, 7), (6, 1, 2, 4, 7), (6, 1, 2, 1, 6), (5, 5, 7, 1, 1),
          (7, 4, 6, 1, 6), (3, 4, 7, 5, 7), (7, 1, 2, 2, 2), (7, 5, 7, 5, 7), (7, 5, 7, 1, 6)]


def default_icon(slot):
    """a grey 32x24 plate with the two-digit file number in white"""
    px = bytearray(W * H * 4)
    for y in range(H):
        for x in range(W):
            ex, ey = min(x, W - 1 - x), min(y, H - 1 - y)
            rim = ex == 0 or ey == 0 or ex + ey == 2
            px[4 * (y * W + x):4 * (y * W + x) + 4] = bytes(
                ((40, 42, 50) if rim else (84, 88, 104)) + ((0,) if ex + ey < 2 else (255,)))
    for d in range(2):
        g = DIGITS[slot % 10 if d else slot // 10 % 10]
        for gy in range(5):
            for gx in range(3):
                if g[gy] & (4 >> gx):
                    for sy in range(3):
                        for sx in range(3):
                            o = 4 * ((4 + gy * 3 + sy) * W + 5 + d * 12 + gx * 3 + sx)
                            px[o:o + 3] = b"\xff\xff\xff"
    return b"CTWI" + struct.pack("<2H", W, H) + bytes(px)


def valid(data):
    if len(data) < 8 or data[:4] != b"CTWI":
        return False
    w, h = struct.unpack_from("<2H", data, 4)
    return 0 < w <= 64 and 0 < h <= 64 and len(data) == 8 + 4 * w * h


def icon_for(slot, folder):
    """(bytes, 'ours' | 'default'): the kept badge of that station, else the number plate"""
    p = Path(folder) / f"icon{slot:02d}.bin"
    if p.is_file():
        data = p.read_bytes()
        if valid(data):
            return data, "ours"
    return default_icon(slot), "default"
