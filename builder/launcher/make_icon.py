"""make_icon.py [OUT.ico]: draws the icon of "CTW Builder.exe" (ctw_builder.ico, next to this file) - the same
picture as the Mac app's (builder/macapp/Icon.swift), drawn here from scratch with rectangles: a night city under
an orange glow and an open handheld with "CTW" on its top screen and a "make" arrow on the bottom one.  Our own
drawing, nothing from the ROM, no game art, no font.

The .ico holds 16, 24, 32, 48 and 64 pixel pictures as 32-bit bitmaps and the 256 pixel one as a PNG (what
Windows Vista and later expect).  The file is checked in; run this again only to change the drawing:

    python3 -I builder/launcher/make_icon.py

Standard library only.  Every picture is drawn SS times larger and averaged down (smooth edges)."""
import struct
import sys
import zlib
from pathlib import Path

SIZES = (16, 24, 32, 48, 64, 256)
PNG_FROM = 256          # this size and larger: stored as PNG
SS = 4                  # samples per pixel and axis
GROW = 1.14             # the Mac drawing leaves a margin for its shadow; here it fills the square


class Canvas:
    """n x n RGBA (0..1 floats, not premultiplied); coordinates 0..1, origin top left"""

    def __init__(self, n):
        self.n = n
        self.px = [[(0.0, 0.0, 0.0, 0.0)] * n for _ in range(n)]

    def span(self, row, a, b, color):
        """fill the samples of a row whose centres are in [a, b) (0..1); color: a tuple or f(x, y)"""
        n = self.n
        i0, i1 = max(0, int(a * n + 0.5)), min(n, int(b * n + 0.5))
        if i1 <= i0:
            return
        line = self.px[row]
        if callable(color):
            y = (row + 0.5) / n
            line[i0:i1] = [color((i + 0.5) / n, y) for i in range(i0, i1)]
        else:
            line[i0:i1] = [color] * (i1 - i0)

    def rows(self, y0, y1):
        n = self.n
        return range(max(0, int(y0 * n + 0.5)), min(n, int(y1 * n + 0.5)))

    def rrect(self, x0, y0, x1, y1, rad, color):
        """a rectangle with rounded corners (rad 0: a plain one)"""
        for row in self.rows(y0, y1):
            y = (row + 0.5) / self.n
            d = max(y0 + rad - y, y - (y1 - rad), 0.0)          # how far into a corner band
            cut = rad - (rad * rad - d * d) ** 0.5 if d > 0 else 0.0
            self.span(row, x0 + cut, x1 - cut, color)

    def poly(self, pts, color):
        """a convex polygon"""
        for row in self.rows(min(p[1] for p in pts), max(p[1] for p in pts)):
            y = (row + 0.5) / self.n
            xs = []
            for (ax, ay), (bx, by) in zip(pts, pts[1:] + pts[:1]):
                if (ay <= y < by) or (by <= y < ay):
                    xs.append(ax + (bx - ax) * (y - ay) / (by - ay))
            if len(xs) >= 2:
                self.span(row, min(xs), max(xs), color)

    def keep(self, x0, y0, x1, y1, rad):
        """clear everything outside a rounded rectangle"""
        n, clear = self.n, (0.0, 0.0, 0.0, 0.0)
        for row in range(n):
            y = (row + 0.5) / n
            if not y0 <= y < y1:
                self.px[row] = [clear] * n
                continue
            d = max(y0 + rad - y, y - (y1 - rad), 0.0)
            cut = rad - (rad * rad - d * d) ** 0.5 if d > 0 else 0.0
            i0, i1 = max(0, int((x0 + cut) * n + 0.5)), min(n, int((x1 - cut) * n + 0.5))
            line = self.px[row]
            line[:i0] = [clear] * i0
            line[i1:] = [clear] * (n - i1)

    def shrink(self, k):
        """average k x k samples into one pixel; rows of (r, g, b, a) bytes"""
        out = []
        for j in range(0, self.n, k):
            line = []
            for i in range(0, self.n, k):
                r = g = b = a = 0.0
                for row in self.px[j:j + k]:
                    for pr, pg, pb, pa in row[i:i + k]:
                        r += pr * pa
                        g += pg * pa
                        b += pb * pa
                        a += pa
                if a:
                    line.append((int(r / a * 255 + 0.5), int(g / a * 255 + 0.5), int(b / a * 255 + 0.5),
                                 int(a / (k * k) * 255 + 0.5)))
                else:
                    line.append((0, 0, 0, 0))
            out.append(line)
        return out


def mix(a, b, t):
    t = min(1.0, max(0.0, t))
    return tuple(p + (q - p) * t for p, q in zip(a, b))


def draw(size):
    """the picture, size x size: rows of (r, g, b, a) bytes.  The numbers are Icon.swift's (origin bottom left,
    0..1), turned over and grown around the centre by GROW"""
    c = Canvas(size * SS)

    def X(v):
        return 0.5 + (v - 0.5) * GROW

    def Y(v):                                     # Icon.swift's y goes up
        return 0.5 - (v - 0.5) * GROW

    def L(v):
        return v * GROW

    def box(x0, y0, x1, y1, color, rad=0.0):      # Icon.swift's rect(x0, y0, x1, y1)
        c.rrect(X(x0), Y(y1), X(x1), Y(y0), L(rad), color)

    t0, t1 = 100 / 1024, 924 / 1024               # the tile
    sky0, sky1 = (0.03, 0.04, 0.12), (0.20, 0.09, 0.30)
    gx, gy, gr = X(0.5), Y(0.36), L(0.42)

    def night(x, y):                              # the sky (darker below) under the orange glow
        r, g, b = mix(sky1, sky0, (y - Y(t1)) / (Y(t0) - Y(t1)))
        d = ((x - gx) ** 2 + (y - gy) ** 2) ** 0.5 / gr
        if d < 1:
            k = 0.75 * (1 - d)
            r, g, b = r + (1.0 - r) * k, g + (0.50 - 0.15 * d - g) * k, b + (0.15 + 0.05 * d - b) * k
        return (r, g, b, 1.0)

    box(t0, t0, t1, t1, night)
    towers = ((0.08, 0.17, 0.40), (0.16, 0.24, 0.52), (0.23, 0.30, 0.36), (0.70, 0.77, 0.46), (0.76, 0.84, 0.58),
              (0.83, 0.93, 0.38))
    for i, (x0, x1, top) in enumerate(towers):    # skyline: fixed buildings, windows lit by a fixed pattern
        box(x0, 0.09, x1, top, (0.05, 0.04, 0.11, 1.0))
        if size >= 64:
            y, k = top - 0.05, i
            while y > 0.12:
                x = x0 + 0.015
                while x + 0.018 < x1:
                    k = (k * 7 + 3) % 11
                    if k < 5:
                        box(x, y, x + 0.014, y + 0.02, (1.0, 0.75, 0.35, 1.0))
                    x += 0.026
                y -= 0.04
    c.keep(X(t0), Y(t1), X(t1), Y(t0), L(0.18))

    body = (0.88, 0.89, 0.92, 1.0)                # the handheld: lower half, hinge, upper half
    box(0.24, 0.17, 0.76, 0.47, body, 0.04)
    box(0.27, 0.50, 0.73, 0.83, body, 0.035)
    box(0.30, 0.465, 0.70, 0.505, (0.62, 0.63, 0.68, 1.0))

    s0, s1 = 0.54, 0.79                           # top screen: orange (top) to red, "CTW"
    box(0.31, s0, 0.69, s1, lambda x, y: mix((1.0, 0.62, 0.18), (0.90, 0.20, 0.18),
                                             (y - Y(s1)) / (Y(s0) - Y(s1))) + (1.0,), 0.012)
    white = (1.0, 1.0, 1.0, 1.0)
    lo, hi, w = 0.615, 0.725, 0.024               # the letters' foot and head lines, the stroke
    box(0.345, lo, 0.345 + w, hi, white)          # C
    box(0.345, hi - w, 0.425, hi, white)
    box(0.345, lo, 0.425, lo + w, white)
    box(0.445, hi - w, 0.535, hi, white)          # T
    box(0.490 - w / 2, lo, 0.490 + w / 2, hi, white)
    for xa, xb in ((0.553, 0.578), (0.603, 0.578), (0.603, 0.628), (0.653, 0.628)):    # W: four strokes
        top = hi if (xa, xb) not in ((0.603, 0.578), (0.603, 0.628)) else hi - 0.03
        c.poly([(X(xa - w / 2), Y(top)), (X(xa + w / 2), Y(top)), (X(xb + w / 2), Y(lo)), (X(xb - w / 2), Y(lo))],
               white)

    box(0.36, 0.22, 0.64, 0.43, (0.10, 0.12, 0.22, 1.0), 0.01)       # bottom screen with a down arrow
    green = (0.35, 0.85, 0.55, 1.0)
    box(0.48, 0.31, 0.52, 0.40, green)
    c.poly([(X(0.43), Y(0.32)), (X(0.57), Y(0.32)), (X(0.50), Y(0.25))], green)

    grey = (0.30, 0.31, 0.36, 1.0)                # d-pad and buttons
    box(0.275, 0.355, 0.335, 0.375, grey)
    box(0.295, 0.335, 0.315, 0.395, grey)
    for x, y in ((0.70, 0.365), (0.68, 0.385), (0.68, 0.345), (0.66, 0.365)):
        box(x - 0.011, y - 0.011, x + 0.011, y + 0.011, grey, 0.011)
    return c.shrink(SS)


def png(rows):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    n = len(rows)
    raw = b"".join(b"\0" + bytes(v for p in row for v in p) for row in rows)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def dib(rows):
    """an icon's bitmap: BITMAPINFOHEADER (height doubled: picture + mask), BGRA rows bottom up, an empty 1-bit
    mask (the alpha channel is what counts)"""
    n = len(rows)
    head = struct.pack("<IiiHHIIiiII", 40, n, 2 * n, 1, 32, 0, 0, 0, 0, 0, 0)
    pix = b"".join(bytes(v for r, g, b, a in row for v in (b, g, r, a)) for row in reversed(rows))
    return head + pix + bytes(((n + 31) // 32 * 4) * n)


def entry(size):
    rows = draw(size)
    return png(rows) if size >= PNG_FROM else dib(rows)


def ico(sizes=SIZES):
    data = [entry(s) for s in sizes]
    out = struct.pack("<HHH", 0, 1, len(sizes))
    at = 6 + 16 * len(sizes)
    for s, d in zip(sizes, data):
        out += struct.pack("<BBBBHHII", s & 255, s & 255, 0, 0, 1, 32, len(d), at)      # 256 is written as 0
        at += len(d)
    return out + b"".join(data)


if __name__ == "__main__":
    dst = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent / "ctw_builder.ico"
    dst.write_bytes(ico())
    print(f"{dst}: {dst.stat().st_size} bytes, sizes {', '.join(map(str, SIZES))}")
