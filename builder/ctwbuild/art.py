"""The HOME menu art of the .cia, made at build time from the user's ROM (standard library only):

    icon   48x48: the game's briefcase picture (splash.decode, 256x192) scaled to fit, on transparent corners
    banner 256x128: the same picture scaled to 170x128 on a dark background (bannertool makebanner -i)
    tune   a short silent WAV (bannertool needs a sound; ours is silence, nothing of the game's)

The pictures come from the game's data: private like splash.bin, never published (docs/RELEASE_CHECKLIST.md).
Only the code that makes them is ours."""
import struct
import wave
import zlib

from . import splash

BG = (16, 16, 20, 255)                 # the banner's background (dark, like the boot screen's border)


def briefcase_rgba(rom):
    """(width, height, RGBA bytes) of the briefcase picture"""
    width, height, pal, pix = splash.decode(rom)
    colours = []
    for c in struct.unpack("<256H", pal):
        r, g, b = c & 31, c >> 5 & 31, c >> 10 & 31
        colours.append(bytes((r << 3 | r >> 2, g << 3 | g >> 2, b << 3 | b >> 2, 255)))
    return width, height, b"".join(colours[i] for i in pix)


def scale(src, sw, sh, dw, dh):
    """area-average scaling (box filter) of RGBA bytes; good for shrinking a picture several times"""
    out = bytearray(dw * dh * 4)
    for y in range(dh):
        y0, y1 = y * sh / dh, (y + 1) * sh / dh
        for x in range(dw):
            x0, x1 = x * sw / dw, (x + 1) * sw / dw
            acc = [0.0, 0.0, 0.0, 0.0]
            area = 0.0
            for sy in range(int(y0), min(sh, int(y1 + 0.999999))):
                wy = min(y1, sy + 1) - max(y0, sy)
                for sx in range(int(x0), min(sw, int(x1 + 0.999999))):
                    w = wy * (min(x1, sx + 1) - max(x0, sx))
                    o = 4 * (sy * sw + sx)
                    for k in range(4):
                        acc[k] += w * src[o + k]
                    area += w
            o = 4 * (y * dw + x)
            out[o:o + 4] = bytes(min(255, int(a / area + 0.5)) for a in acc)
    return bytes(out)


def place(dst_w, dst_h, fill, src, sw, sh):
    """src centred on a dst_w x dst_h canvas of colour fill (RGBA tuple)"""
    out = bytearray(bytes(fill) * (dst_w * dst_h))
    ox, oy = (dst_w - sw) // 2, (dst_h - sh) // 2
    for y in range(sh):
        o = 4 * ((oy + y) * dst_w + ox)
        out[o:o + 4 * sw] = src[4 * y * sw:4 * (y + 1) * sw]
    return bytes(out)


def fit(src, sw, sh, dw, dh, fill):
    """src scaled to fit dw x dh (aspect kept) and centred on fill"""
    k = min(dw / sw, dh / sh)
    w, h = max(1, round(sw * k)), max(1, round(sh * k))
    return place(dw, dh, fill, scale(src, sw, sh, w, h), w, h)


def png(width, height, rgba):
    """an 8-bit RGBA PNG"""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    raw = b"".join(b"\0" + rgba[4 * width * y:4 * width * (y + 1)] for y in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def write_silence(path, seconds=0.5, rate=32730):
    """mono 16-bit silence (the banner's tune)"""
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\0\0" * int(seconds * rate))


def make(rom):
    """{'icon.png': bytes (48x48), 'banner.png': bytes (256x128)}"""
    w, h, rgba = briefcase_rgba(rom)
    return {"icon.png": png(48, 48, fit(rgba, w, h, 48, 48, (0, 0, 0, 0))),
            "banner.png": png(256, 128, fit(rgba, w, h, 256, 128, BG))}
