"""The HOME-menu banner: a 3D briefcase with the game's title, made at build time from the user's ROM.

What the user sees on the HOME menu's top screen (3D slider up: real depth): the closed briefcase of the game's
opening (the top screen at start, ROM.WAD 'tc_12': brown leather lid with "grand theft auto CHINATOWN WARS",
brass latches, a leather handle), as a solid box tilted towards the viewer, its handle folded down in front.

    art      tc_12_screen.bin / tc_12_tiles.bin (8bpp DS text background, 256 x 192) + briefcasebackground.pal
             -> 256 x 256 texture atlas: the lid (the picture's upper 150 rows), the front side (the strip with the
             latches, the handle painted out), small leather/brass patches for the other faces (colours taken
             from the picture; shading baked in: the banner material is unlit)
    geometry ours: the case box, two brass fittings, two handle arms, the grip (6 boxes, 144 vertices,
             216 indices), tilted 30 degrees back and turned 11 degrees, fitted by projection into the area the
             flat banner plane covers (26 x 13 units at z = 0, centre y = -1), all of it in front of that plane
    CGFX     bannertool 1.2.0's own banner CGFX (the template every homebrew banner uses: model COMMON, bone
             'banner' (Y-axis billboard), material mt_banner, texture COMMON1, RGBA4) with our mesh and texture
             (cgfx.py: full reader, writer that keeps the template's structure); SHA-256 of the template checked
    BNR      bannertool makebanner -ci banner.cgfx -a jingle.wav (CBMD, LZ11; the wav -> CWAV PCM16)
    jingle   ours: two latch clicks (synthesised, 0.5 s), or --silent

Camera assumption for fitting and previews: the HOME menu's banner camera as pycgfx documents it (banner-camera.gltf:
perspective, vertical FOV 30 degrees, aspect 5:3, at (0, 1, 44.786) looking down -z, near 26.5).  Not verified
here: the real HOME menu cannot run in the emulator without the console's system files.

The art comes from the user's ROM: the banner, its CGFX, its PNG previews and the CIA are private (never
published; docs/RELEASE_CHECKLIST.md)."""
import hashlib
import math
import os
import struct
import subprocess
import tempfile
import wave
import zlib
from pathlib import Path

from . import cgfx, no_window, splash

ART = ("tc_12_screen.bin", "tc_12_tiles.bin", "briefcasebackground.pal")
# SHA-256 of palette + indices of the decoded tc_12 picture (the supported dump)
ART_SHA256 = "aae46580c045acdfcb5cb4e36c6dc2614af6b0dabccd5f3feda46a047162057c"
# SHA-256 of the first 0x1580 bytes (everything but the texture pixels) of the CGFX bannertool 1.2.0 writes for
# 'makebanner -i <png>' (source/3ds/data.h BANNER_CGFX_HEADER)
TEMPLATE_SHA256 = "9db98cc31f8fe7451be66bbb88f50b011e517c284113185295e3b414d1911d0e"
TEMPLATE_HEAD = 0x1580

TEX = 256                         # atlas size (RGBA4, 128 KB)
CAMERA = (0.0, 1.0, 44.786)       # pycgfx banner-camera.gltf
FOV_Y = math.radians(30.0)
PLANE = (-13.0, 13.0, -7.5, 5.5)  # the template's banner plane: x0, x1, y0, y1 at z = 0
FIT = (-12.4, 12.4, -7.2, 5.2)    # where our model's projection must stay (a little inside the plane)

# atlas rectangles (x0, y0, x1, y1) in texels, y from the top; 3-texel gutters (linear filter, repeat wrap)
R_LID = (3, 3, 253, 153)          # tc_12 rows 0..149, columns 3..252
R_STRIP = (3, 159, 253, 184)      # tc_12 rows 150..174 (lid lip, seam, body side with the latches)
R_SIDE = (3, 190, 63, 222)        # leather, side faces
R_BACK = (69, 190, 129, 222)      # leather, dark (back, bottom)
R_HTOP = (135, 190, 165, 222)     # handle leather, lit
R_HSIDE = (171, 190, 201, 222)    # handle leather, side
R_HDARK = (207, 190, 237, 222)    # handle leather, underside
R_BRASS = (3, 228, 33, 252)       # brass, lit
R_BRASS2 = (39, 228, 69, 252)     # brass, side


class BannerError(Exception):
    pass


# ------------------------------------------------------------------------------------------------------- art
def art_rgb(rom):
    """rows of (r, g, b) of the 256 x 192 closed-briefcase picture (the game's top screen at start)"""
    w, h, pal, pix = splash.decode_bg(rom, *ART)
    sha = hashlib.sha256(pal + pix).hexdigest()
    if ART_SHA256 and sha != ART_SHA256:
        raise BannerError(f"tc_12 picture SHA-256 {sha}, expected {ART_SHA256}")
    cols = []
    for i in range(256):
        c = pal[2 * i] | pal[2 * i + 1] << 8
        r, g, b = c & 31, c >> 5 & 31, c >> 10 & 31
        cols.append((r << 3 | r >> 2, g << 3 | g >> 2, b << 3 | b >> 2))
    return [[cols[pix[y * w + x]] for x in range(w)] for y in range(h)], sha


def _mul(c, k):
    return tuple(max(0, min(255, int(round(v * k)))) for v in c)


def _mean(rows, x0, y0, x1, y1):
    n, acc = 0, [0, 0, 0]
    for y in range(y0, y1):
        for x in range(x0, x1):
            for i in range(3):
                acc[i] += rows[y][x][i]
            n += 1
    return tuple(a / n for a in acc)


def atlas(art):
    """256 x 256 rows of (r, g, b, a): lid, front strip and the patches (module docstring)"""
    img = [[(0, 0, 0, 255)] * TEX for _ in range(TEX)]

    def put(rect, src_fn):
        x0, y0, x1, y1 = rect
        for y in range(y0 - 3, y1 + 3):                   # 3-texel border: edge texels repeated (filtering)
            yy = min(max(y, y0), y1 - 1)
            for x in range(x0 - 3, x1 + 3):
                xx = min(max(x, x0), x1 - 1)
                if 0 <= x < TEX and 0 <= y < TEX:
                    c = src_fn(xx - x0, yy - y0, x1 - x0, y1 - y0)
                    img[y][x] = (c[0], c[1], c[2], 255)

    # the lid: picture rows 0..149; its far edge is off the DS screen, so draw one (dark line + highlight)
    def lid(u, v, w, h):
        c = art[v][3 + u]
        if v == 0:
            return _mul(c, 0.45)
        if v == 1:
            return _mul(c, 0.7)
        if v == 2:
            return _mul(c, 1.18)
        return c

    put(R_LID, lid)

    # the front strip: picture rows 150..174; the handle (fittings, arms, shadow: columns 93..169) painted out
    # with the band between the left latch and the left fitting (every column of 63..92 is the same)
    def strip(u, v, w, h):
        x = 3 + u
        if 93 <= x < 170:
            x = 70
        return art[150 + v][x]

    put(R_STRIP, strip)

    hand = _mean(art, 112, 179, 146, 184)
    brass = _mean(art, 97, 160, 108, 163)

    def grain(u, v, k):
        # leather from the plain part of the lid (left of the logo), shaded
        return _mul(art[20 + v * 2 % 120][6 + u % 50], k)

    put(R_SIDE, lambda u, v, w, h: grain(u, v, 0.78 * (0.55 if v < 2 or v >= h - 2 else 1.0)))
    put(R_BACK, lambda u, v, w, h: grain(u, v, 0.5))

    def gradient(base, k0, k1):
        return lambda u, v, w, h: _mul(base, k0 + (k1 - k0) * math.sin(math.pi * (v + 0.5) / h))

    put(R_HTOP, gradient(hand, 0.85, 1.3))
    put(R_HSIDE, gradient(hand, 0.55, 0.8))
    put(R_HDARK, gradient(hand, 0.3, 0.4))
    put(R_BRASS, gradient(brass, 0.85, 1.12))
    put(R_BRASS2, gradient(brass, 0.55, 0.7))
    return img


# -------------------------------------------------------------------------------------------------- geometry
def _box(x0, x1, y0, y1, z0, z1, tex):
    """quads of a box: (name, [4 corners], rect); corners BL, BR, TR, TL as the face's picture is seen from
    outside (so the quad is counter-clockwise, front-facing, for the template's back-face culling)"""
    faces = {
        "top": [(x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)],
        "front": [(x0, y0, z0), (x1, y0, z0), (x1, y0, z1), (x0, y0, z1)],
        "right": [(x1, y0, z0), (x1, y1, z0), (x1, y1, z1), (x1, y0, z1)],
        "left": [(x0, y1, z0), (x0, y0, z0), (x0, y0, z1), (x0, y1, z1)],
        "back": [(x1, y1, z0), (x0, y1, z0), (x0, y1, z1), (x1, y1, z1)],
        "bottom": [(x0, y1, z0), (x1, y1, z0), (x1, y0, z0), (x0, y0, z0)],
    }
    centre = ((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2)
    out = []
    for name, q in faces.items():
        a, b, d = q[0], q[1], q[3]
        e1 = [b[i] - a[i] for i in range(3)]
        e2 = [d[i] - a[i] for i in range(3)]
        n = (e1[1] * e2[2] - e1[2] * e2[1], e1[2] * e2[0] - e1[0] * e2[2], e1[0] * e2[1] - e1[1] * e2[0])
        fc = [sum(p[i] for p in q) / 4 - centre[i] for i in range(3)]
        if sum(n[i] * fc[i] for i in range(3)) <= 0:
            raise BannerError(f"box face {name} winds inwards")
        out.append((name, q, tex[name]))
    return out


# model units: one texel of the DS picture = S (before fitting); the lid is 250 x 150 texels
S = 0.075
W, H, T = 250 * S, 150 * S, 46 * S
TILT, YAW = math.radians(30.0), math.radians(-11.0)
Z_MIN = 0.05


def model_quads():
    """(part name, quads) in drawing order: back to front as the HOME camera sees the case (the template
    material tests depth but does not write it, so the order decides what covers what)"""
    x0, x1, y0, y1 = -W / 2, W / 2, -H / 2, H / 2
    body = _box(x0, x1, y0, y1, -T, 0.0, {"top": R_LID, "front": R_STRIP, "right": R_SIDE, "left": R_SIDE,
                                          "back": R_BACK, "bottom": R_BACK})
    hz0, hz1 = -0.62 * T, -0.62 * T + 0.42                   # the handle lies folded down, below the lid's level
    brass = {"top": R_BRASS, "front": R_BRASS, "right": R_BRASS2, "left": R_BRASS2, "back": R_BRASS2,
             "bottom": R_BRASS2}
    leather = {"top": R_HTOP, "front": R_HSIDE, "right": R_HSIDE, "left": R_HSIDE, "back": R_HSIDE,
               "bottom": R_HDARK}
    fx = 24.5 * S                                            # fittings / arms centred 24.5 texels off the middle
    fit_w, fit_d = 18 * S, 0.30
    arm_w, arm_len = 9 * S, 1.3
    grip_d = 0.7
    parts = [("body", body)]
    for sx in (-1, 1):
        cx = sx * fx
        parts.append(("fitting", _box(cx - fit_w / 2, cx + fit_w / 2, y0 - fit_d, y0, hz0 - 0.08, hz1 + 0.08,
                                      brass)))
    for sx in (-1, 1):
        cx = sx * fx
        parts.append(("arm", _box(cx - arm_w / 2, cx + arm_w / 2, y0 - fit_d - arm_len, y0 - fit_d, hz0, hz1,
                                  leather)))
    gx = fx + arm_w / 2
    parts.append(("grip", _box(-gx, gx, y0 - fit_d - arm_len - grip_d, y0 - fit_d - arm_len, hz0, hz1, leather)))
    return parts


def _rot(p):
    x, y, z = p
    c, s = math.cos(-TILT), math.sin(-TILT)                  # about x: the lid's normal tilts up towards the sky
    y, z = c * y - s * z, s * y + c * z
    c, s = math.cos(YAW), math.sin(YAW)                      # about y: turned, the right side shows
    x, z = c * x + s * z, -s * x + c * z
    return x, y, z


def project(p, eye=0.0):
    """world point -> its image on the banner plane z = 0 (x, y), seen from the camera moved by 'eye' in x (the
    stereo cameras: parallel, the plane z = 0 at zero parallax), and the distance to the eye"""
    ex, ey, ez = CAMERA[0] + eye, CAMERA[1], CAMERA[2]
    d = ez - p[2]
    k = ez / d
    return ex + (p[0] - ex) * k, ey + (p[1] - ey) * k, d


def build_mesh():
    """(triangles [(p0, uv0), (p1, uv1), (p2, uv2)] in drawing order, vertices, indices, bbox (centre, size),
    fit info) - the model fitted into FIT by projection from the camera"""
    parts = model_quads()
    pts = [_rot(p) for _, quads in parts for _, q, _ in quads for p in q]
    zmin = min(p[2] for p in pts)
    scale, tx, ty, tz = 1.0, 0.0, 0.0, 0.0
    for _ in range(60):
        # every point in front of the template's plane (z >= Z_MIN): whatever depth test passes for the flat
        # banner passes for the case too; the case floats in front of the screen
        tz = Z_MIN - scale * zmin
        proj = [project((scale * x + tx, scale * y + ty, scale * z + tz)) for x, y, z in pts]
        xs, ys = [p[0] for p in proj], [p[1] for p in proj]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        k = min((FIT[1] - FIT[0]) / w, (FIT[3] - FIT[2]) / h)
        scale *= 1 + 0.5 * (k - 1)
        tx -= 0.5 * ((max(xs) + min(xs)) / 2 - (FIT[0] + FIT[1]) / 2)
        ty -= 0.5 * ((max(ys) + min(ys)) / 2 - (FIT[2] + FIT[3]) / 2)
    verts, idx, tris = [], [], []
    for part, quads in parts:
        for name, q, rect in quads:
            x0, y0, x1, y1 = rect
            uvs = [(x0 / TEX, 1 - y1 / TEX), (x1 / TEX, 1 - y1 / TEX), (x1 / TEX, 1 - y0 / TEX),
                   (x0 / TEX, 1 - y0 / TEX)]
            base = len(verts)
            wp = []
            for p, uv in zip(q, uvs):
                r = _rot(p)
                v = (scale * r[0] + tx, scale * r[1] + ty, scale * r[2] + tz)
                verts.append((v, uv))
                wp.append((v, uv))
            idx += [base, base + 1, base + 2, base, base + 2, base + 3]
            tris += [(wp[0], wp[1], wp[2]), (wp[0], wp[2], wp[3])]
    lo = [min(v[0][i] for v in verts) for i in range(3)]
    hi = [max(v[0][i] for v in verts) for i in range(3)]
    proj = [project(v[0]) for v in verts]
    info = {"scale": scale, "translate": (tx, ty, tz), "z_range": (lo[2], hi[2]),
            "projected": (min(p[0] for p in proj), max(p[0] for p in proj), min(p[1] for p in proj),
                          max(p[1] for p in proj))}
    bbox = ([(lo[i] + hi[i]) / 2 for i in range(3)], [hi[i] - lo[i] for i in range(3)])
    return tris, verts, idx, bbox, info


# ------------------------------------------------------------------------------------------------ rendering
def render(tris, tex_rows, width, height, window, eye=0.0, background=None):
    """software preview of what the GPU draws: perspective-correct texturing (bilinear, repeat), the template's
    back-face culling, drawing order = triangle order (no depth writes), alpha blend over 'background' (rows of
    (r, g, b, a); None = transparent).  window = (x0, x1, y0, y1) of the plane z = 0 mapped to the image."""
    wx0, wx1, wy0, wy1 = window
    sx, sy = width / (wx1 - wx0), height / (wy1 - wy0)
    img = [list(r) for r in background] if background else [[(0, 0, 0, 0)] * width for _ in range(height)]
    tw, th = len(tex_rows[0]), len(tex_rows)

    def sample(u, v):
        x = u * tw - 0.5
        y = (1 - v) * th - 0.5
        xi, yi = math.floor(x), math.floor(y)
        fx, fy = x - xi, y - yi
        acc = [0.0] * 4
        for dy, wy in ((0, 1 - fy), (1, fy)):
            row = tex_rows[(yi + dy) % th]
            for dx, wxx in ((0, 1 - fx), (1, fx)):
                c = row[(xi + dx) % tw]
                w = wy * wxx
                for i in range(4):
                    acc[i] += c[i] * w
        return acc

    for tri in tris:
        sp = []
        for p, uv in tri:
            x, y, d = project(p, eye)
            sp.append(((x - wx0) * sx, (wy1 - y) * sy, 1.0 / d, uv[0] / d, uv[1] / d))
        (ax, ay, *_), (bx, by, *_), (cx, cy, *_) = sp
        area = (bx - ax) * (cy - ay) - (cx - ax) * (by - ay)
        if area >= 0:                                    # image y points down: counter-clockwise -> negative
            continue
        minx, maxx = max(0, int(min(ax, bx, cx))), min(width - 1, int(max(ax, bx, cx)) + 1)
        miny, maxy = max(0, int(min(ay, by, cy))), min(height - 1, int(max(ay, by, cy)) + 1)
        for py in range(miny, maxy + 1):
            fy = py + 0.5
            for px in range(minx, maxx + 1):
                fx = px + 0.5
                w0 = ((bx - fx) * (cy - fy) - (cx - fx) * (by - fy)) / area
                w1 = ((cx - fx) * (ay - fy) - (ax - fx) * (cy - fy)) / area
                w2 = 1 - w0 - w1
                if w0 < 0 or w1 < 0 or w2 < 0:
                    continue
                iw = w0 * sp[0][2] + w1 * sp[1][2] + w2 * sp[2][2]
                u = (w0 * sp[0][3] + w1 * sp[1][3] + w2 * sp[2][3]) / iw
                v = (w0 * sp[0][4] + w1 * sp[1][4] + w2 * sp[2][4]) / iw
                r, g, b, a = sample(u, v)
                a /= 255.0
                d = img[py][px]
                img[py][px] = (int(r * a + d[0] * (1 - a) + 0.5), int(g * a + d[1] * (1 - a) + 0.5),
                               int(b * a + d[2] * (1 - a) + 0.5), int(255 * a + d[3] * (1 - a) + 0.5))
    return img


def png(rows, path=None):
    """PNG bytes (RGBA 8 bit) of rows of (r, g, b, a); written to path if given"""
    h, w = len(rows), len(rows[0])
    raw = b"".join(b"\0" + bytes(c for px in r for c in px) for r in rows)

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))

    data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))
    if path:
        Path(path).write_bytes(data)
    return data


def fallback_rows(tris, tex_rows):
    """the 2D banner (256 x 128) of the same composition: the model seen from the HOME camera, the window of the
    template's plane (what a flat bannertool banner would fill), transparent around the case"""
    return render(tris, tex_rows, 256, 128, PLANE)


TOP_W, TOP_H = 400, 240
HALF_H = CAMERA[2] * math.tan(FOV_Y / 2)                 # 12.0 units: half the top screen at z = 0
TOP_WINDOW = (CAMERA[0] - HALF_H * TOP_W / TOP_H, CAMERA[0] + HALF_H * TOP_W / TOP_H,
              CAMERA[1] - HALF_H, CAMERA[1] + HALF_H)


def top_screen(tris, tex_rows, eye):
    """the whole HOME top screen (400 x 240) for one eye, a neutral grey background with the template plane's
    outline (dotted) for scale"""
    bg = []
    for y in range(TOP_H):
        g = int(200 - 40 * y / TOP_H)
        bg.append([(g, g, g + 8, 255)] * TOP_W)
    x0, x1, y0, y1 = TOP_WINDOW
    sx, sy = TOP_W / (x1 - x0), TOP_H / (y1 - y0)
    px0, px1 = int((PLANE[0] - x0) * sx), int((PLANE[1] - x0) * sx)
    py0, py1 = int((y1 - PLANE[3]) * sy), int((y1 - PLANE[2]) * sy)
    for x in range(px0, px1 + 1, 4):
        bg[py0][x] = bg[py1][x] = (120, 120, 140, 255)
    for y in range(py0, py1 + 1, 4):
        bg[y][px0] = bg[y][px1] = (120, 120, 140, 255)
    return render(tris, tex_rows, TOP_W, TOP_H, TOP_WINDOW, eye, bg)


PREVIEW_EYE = 0.6        # assumed half eye distance (units) for the stereo previews; the HOME menu's is unknown


def previews(tris, tex_rows, folder):
    """PNGs of what the GPU would draw (the texture as decoded from the CGFX's RGBA4 bytes): banner_2d.png (the
    flat 256 x 128 fallback), home_left.png / home_right.png (the top screen for each eye), home_pair_RL.png
    (right | left, for cross-eyed viewing), home_anaglyph.png (red-cyan)"""
    k = Path(folder)
    png(fallback_rows(tris, tex_rows), k / "banner_2d.png")
    left = top_screen(tris, tex_rows, -PREVIEW_EYE)
    right = top_screen(tris, tex_rows, PREVIEW_EYE)
    png(left, k / "home_left.png")
    png(right, k / "home_right.png")
    png([r + [(0, 0, 0, 255)] * 8 + l for l, r in zip(left, right)], k / "home_pair_RL.png")
    png([[(a[0], b[1], b[2], 255) for a, b in zip(lr, rr)] for lr, rr in zip(left, right)],
        k / "home_anaglyph.png")


# ------------------------------------------------------------------------------------------------ the jingle
RATE = 32728


def jingle(silent=False):
    """mono 16-bit PCM samples: two brass latch clicks (snap + ring + thump), ours; or 0.25 s of silence"""
    n = int(RATE * (0.25 if silent else 0.5))
    out = [0.0] * n
    if not silent:
        seed = 12345
        for t0, pitch, amp in ((0.04, 1.0, 1.0), (0.21, 1.08, 0.9)):
            i0 = int(t0 * RATE)
            prev = 0.0
            for i in range(int(0.12 * RATE)):
                t = i / RATE
                seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
                noise = seed / 0x3FFFFFFF - 1.0
                hp, prev = noise - prev, noise                   # bright snap
                s = 0.55 * hp * math.exp(-t / 0.0015)
                s += 0.22 * math.exp(-t / 0.012) * sum(
                    a * math.sin(2 * math.pi * f * pitch * t) for f, a in ((2950, 1.0), (4720, 0.6), (7130, 0.35)))
                s += 0.30 * math.exp(-t / 0.022) * math.sin(2 * math.pi * 170 * pitch * t)
                if i0 + i < n:
                    out[i0 + i] += amp * s
        peak = max(abs(v) for v in out)
        out = [v / peak * 0.5 for v in out]                  # -6 dBFS
    return [int(max(-32767, min(32767, round(v * 32767)))) for v in out]


def wav_bytes(samples):
    import io
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buf.getvalue()


# ------------------------------------------------------------------------------------------------ CGFX + BNR
def template(bannertool, work):
    """the CGFX bannertool writes for a flat banner (its built-in template), checked by SHA-256"""
    blank = Path(work) / "blank.png"
    png([[(0, 0, 0, 0)] * 256 for _ in range(128)], blank)
    wav = Path(work) / "blank.wav"
    wav.write_bytes(wav_bytes([0] * 1024))
    out = Path(work) / "template.bnr"
    run_bannertool(bannertool, ["makebanner", "-i", blank.name, "-a", wav.name, "-o", out.name], cwd=work)
    data = cgfx.parse_bnr(out.read_bytes())["cgfx"]["common"]
    sha = hashlib.sha256(data[:TEMPLATE_HEAD]).hexdigest()
    if sha != TEMPLATE_SHA256:
        raise BannerError(f"bannertool's banner template has SHA-256 {sha}, expected {TEMPLATE_SHA256} "
                          f"(a different bannertool version)")
    return data


def run_bannertool(bannertool, args, cwd=None):
    """cwd: the folder the file names in args are relative to.  template() and build() give names only and run
    the tool inside their work folder: on Windows bannertool takes its arguments in the system's 8-bit code page,
    and the temporary folder is under the user's own (possibly Cyrillic) name"""
    try:
        p = subprocess.run([str(Path(bannertool).resolve())] + [str(a) for a in args], stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
                           cwd=str(cwd) if cwd else None, **no_window())
    except OSError as e:
        raise BannerError(f"bannertool did not start: {e}")
    if p.returncode != 0 or "ERROR" in p.stdout:
        raise BannerError(f"bannertool {args[0]} failed: {p.stdout.strip()}")


def make_cgfx(tmpl, verts, idx, bbox, tex_bytes):
    """the template with our vertex/index buffers, bounding box and texture (cgfx.encode); parsed back and
    checked"""
    doc = cgfx.Cgfx(tmpl)
    if cgfx.encode(doc) != tmpl:
        raise BannerError("the CGFX reader does not round-trip bannertool's template")
    attrs = [(a["usage"], a["format"], a["elements"], a["offset"]) for a in doc.attributes]
    if attrs != [(0, 0x1406, 3, 0), (4, 0x1406, 2, 12)] or doc.get("vb.stride") != 20:
        raise BannerError(f"template vertex format {attrs}")
    if len(verts) > 256:
        raise BannerError("more than 256 vertices: the template's 8-bit index buffer cannot hold them")
    doc.raw("vertex")["data"] = b"".join(struct.pack("<5f", *p, *uv) for p, uv in verts)
    doc.raw("index")["data"] = bytes(idx)
    bb = doc.notes["shape.bbox"]
    centre, size = bbox
    for i in range(3):
        doc.set_f(bb + 4 + 4 * i, centre[i])
        doc.set_f(bb + 52 + 4 * i, size[i])
    # test35 (console test34e: the case stood still while other banners turn): the template's bone is a Y-axis
    # billboard (mode 5), which cancels any turn about the vertical axis every frame - off, so the case can turn
    if doc.get("bone.billboard") != 5:
        raise BannerError("template bone is not the Y-axis billboard")
    doc.set("bone.billboard", 0)
    for k in ("txob.width", "image.width"):
        doc.set(k, TEX)
    for k in ("txob.height", "image.height"):
        doc.set(k, TEX)
    if doc.get("txob.pica_format") != 4 or doc.get("image.bpp") != 16:
        raise BannerError("template texture is not RGBA4")
    doc.raw("texture")["data"] = tex_bytes
    out = cgfx.encode(doc)
    back = cgfx.Cgfx(out)                                  # the writer's output must parse like the template
    sm = back.summary()
    if sm["objects"] != cgfx.Cgfx(tmpl).summary()["objects"]:
        raise BannerError("the new CGFX's objects differ from the template's")
    if (sm["vertices"], sm["triangles"], sm["max_index"]) != (len(verts), len(idx) // 3, max(idx)):
        raise BannerError(f"the new CGFX's mesh reads back as {sm}")
    if sm["texture"] != (TEX, TEX, 4) or sm["texture_bytes"] != TEX * TEX * 2:
        raise BannerError("the new CGFX's texture reads back wrong")
    if len(out) > 512 * 1024:
        raise BannerError(f"CGFX {len(out)} bytes: the HOME menu takes at most 512 KB")
    return out, sm


def build(rom, bannertool, out_bnr, silent=False, keep=None):
    """write the .bnr; returns a dict of what was made and checked.  keep: a folder for the CGFX, the WAV, the
    atlas PNGs and the previews (previews(); all private as well)"""
    art, art_sha = art_rgb(rom)
    tex_rows = atlas(art)
    tex_bytes = cgfx.rgba4_tiles(tex_rows, TEX, TEX, dither=False)
    tris, verts, idx, bbox, info = build_mesh()
    with tempfile.TemporaryDirectory() as work:
        tmpl = template(bannertool, work)
        data, sm = make_cgfx(tmpl, verts, idx, bbox, tex_bytes)
        cg = Path(work) / "banner.cgfx"
        cg.write_bytes(data)
        wav = Path(work) / "jingle.wav"
        wav.write_bytes(wav_bytes(jingle(silent)))
        Path(out_bnr).parent.mkdir(parents=True, exist_ok=True)
        tmp_out = Path(work) / "banner.bnr"
        run_bannertool(bannertool, ["makebanner", "-ci", cg.name, "-a", wav.name, "-o", tmp_out.name], cwd=work)
        bnr = tmp_out.read_bytes()
        parsed = cgfx.parse_bnr(bnr)
        if parsed["cgfx"]["common"] != data or len(parsed["cgfx"]) != 1:
            raise BannerError("the .bnr does not hold our CGFX")
        cw = cgfx.parse_cwav(parsed["cwav"])
        if keep:
            k = Path(keep)
            k.mkdir(parents=True, exist_ok=True)
            (k / "banner.cgfx").write_bytes(data)
            (k / "jingle.wav").write_bytes(wav.read_bytes())
            png(tex_rows, k / "banner_atlas.png")
            png(cgfx.rgba4_untile(tex_bytes, TEX, TEX), k / "banner_atlas_rgba4.png")
            previews(tris, cgfx.rgba4_untile(tex_bytes, TEX, TEX), k)
        part = Path(str(out_bnr) + ".part")                 # same folder: the replace is atomic
        part.write_bytes(bnr)
        os.replace(part, out_bnr)
    return {"bnr": str(out_bnr), "bnr_bytes": len(bnr), "cgfx_bytes": len(data), "cwav": cw, "mesh": sm,
            "fit": info, "art_sha256": art_sha, "bnr_sha256": hashlib.sha256(bnr).hexdigest()}
