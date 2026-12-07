"""The CIA's launch logo (ExeFS 'logo'): makerom's own homebrew logo with black textures, so the HOME menu shows a
black screen instead of the "homebrew" splash while the title starts - standard library only.

Why a logo at all: test34e (RSF 'Logo: None') - the HOME menu then refused to start the title ("SD card was
removed"); it reads the logo at launch.  'Logo: Homebrew' (test34f..35) shows the homebrew splash briefly.

The format (as makerom 0.19.0 embeds it; found in the binary by the SHA-256 below):
    0x2000 bytes = LZ11 stream (type 0x11, 7093 bytes) + zero padding
    DARC 'darc' (BOM FEFF, header 0x1C, version 0x01000000, file table at 0x1C: 12-byte entries
         (u32 name offset | dir flag << 24, u32 offset / parent, u32 size / next), UTF-16 names after the table)
      anim/NintendoLogo_{D,U}_00_SceneOut{A,B,C}.bclan   CLAN: pat1 (tag: s16 start frame +0x14, end +0x16),
                                                         pai1 (u16 frame size +0x08, u8 loop +0x0A)
                                                         A = intro 80 frames, B = loop 160 (while the title loads),
                                                         C = fade 15 frames
      timg/{mask,bubbles,logo,waves}.bclim               CLIM: texels, then a 0x28 footer ('CLIM' header 0x14 +
                                                         'imag': width, height, u32 format 10 = ETC1, data size)
      blyt/NintendoLogo_{D,U}_00.bclyt                   CLYT: bottom (D, 320x240) and top (U, 400x240) screens
How the layouts use the textures (CLYT materials): waves_00 (no TEV stage: texture x vertex colour, opaque, covers
the whole screen), logo_00 (TEV: colour = constant white, alpha = texture red, alpha blend), bubbles (TEV: colour and
alpha from the texture, alpha blend), mask_00 (a fade overlay, its pane alpha animated).  So with every ETC1 block
pure black (both base colours 0, table 0, every pixel on the negative modifier -> clamped to 0): the waves draw an
opaque black screen and every other pane draws black or nothing - both screens stay black during the animations.

What changes (make()): only the texel bytes of the four CLIMs, and with frames=N the frame size of the six CLANs'
pai1 and their pat1 end frame (start kept, length N).  Everything else - layouts, materials, keys, footers, the
DARC table - stays byte for byte; check() proves it on the decompressed DARC and decodes the textures (all black).
The result is ours but built from makerom's asset: written at build time to game/engine/build/ (gitignored)."""
import hashlib
import struct
import zlib
from pathlib import Path

from .cgfx import lz11_decompress

LOGO_SIZE = 0x2000                  # makerom's embedded logos and the ExeFS 'logo' file: 0x2000 bytes
HOMEBREW_SHA256 = "62a5a1f9091aefb46b52e31fbeca2fdba9a99fe2473237e21e35b8d2e5659dff"   # makerom 0.19.0, 'Homebrew'
FRAMES = 2                          # frame size of every CLAN in our logo (original: A 80, B 160 loop, C 15)
ETC1_BLACK = struct.pack("<Q", 0xFFFF0000)   # base colours 0, table 0 (+-2/8), every pixel index 'negative small'
ETC1_TABLE = ((2, 8), (5, 17), (9, 29), (13, 42), (18, 60), (24, 80), (33, 106), (47, 183))


class LogoError(Exception):
    pass


# ---------------------------------------------------------------------------------------------- makerom's logo
def from_makerom(makerom):
    """the 0x2000-byte homebrew logo embedded in the makerom binary (found by its 'darc' magic, SHA-256 checked)"""
    data = Path(makerom).read_bytes()
    i = data.find(b"darc")
    while i >= 0:
        s = i - 5                   # LZ11 header (4 bytes) + flag byte, then 'darc' as literals
        if s >= 0 and data[s] == 0x11:
            blob = data[s:s + LOGO_SIZE]
            if hashlib.sha256(blob).hexdigest() == HOMEBREW_SHA256:
                return blob
        i = data.find(b"darc", i + 1)
    raise LogoError(f"{makerom}: makerom's homebrew logo not found (SHA-256 {HOMEBREW_SHA256[:16]}...; "
                    "another makerom version than 0.19.0?)")


def decompress(blob):
    """(DARC bytes, LZ11 stream length); the rest of the blob must be zero padding"""
    darc, end = lz11_decompress(blob)
    if darc[:4] != b"darc" or any(blob[end:]):
        raise LogoError("the logo is not LZ11 + DARC + zero padding")
    return darc, end


# --------------------------------------------------------------------------------------------------------- LZ11
def lz11_compress(data):
    """LZ11 (type 0x11) stream of data: greedy longest match in a 4 KB window, 3..0x10110 bytes"""
    n = len(data)
    out = bytearray([0x11]) + n.to_bytes(3, "little") if n < 1 << 24 else bytearray(b"\x11\0\0\0") + struct.pack("<I", n)
    heads = {}                      # 3-byte key -> positions (most recent last)
    p = 0
    while p < n:
        flag_at = len(out)
        out.append(0)
        flags = 0
        for bit in range(7, -1, -1):
            if p >= n:
                break
            best, dist = 0, 0
            if p + 3 <= n:
                for q in reversed(heads.get(data[p:p + 3], ())):
                    d = p - q
                    if d > 0x1000:
                        break
                    m = 3
                    lim = min(n - p, 0x10110)
                    while m < lim and data[q + m] == data[p + m]:
                        m += 1
                    if m > best:
                        best, dist = m, d
                        if m == lim:
                            break
            if best >= 3:
                flags |= 1 << bit
                d = dist - 1
                if best <= 0x10:
                    out += bytes([(best - 1) << 4 | d >> 8, d & 0xFF])
                elif best <= 0x110:
                    m = best - 0x11
                    out += bytes([m >> 4, (m & 15) << 4 | d >> 8, d & 0xFF])
                else:
                    m = best - 0x111
                    out += bytes([0x10 | m >> 12, m >> 4 & 0xFF, (m & 15) << 4 | d >> 8, d & 0xFF])
                step = best
            else:
                out.append(data[p])
                step = 1
            for k in range(p, min(p + step, n - 2)):
                heads.setdefault(data[k:k + 3], []).append(k)
            p += step
        out[flag_at] = flags
    return bytes(out)


# --------------------------------------------------------------------------------------------------------- DARC
def darc_files(darc):
    """{path: (offset, size)} of the DARC's files"""
    magic, bom, hl, ver, size, toff, tlen, doff = struct.unpack_from("<4sHHIIIII", darc, 0)
    if magic != b"darc" or bom != 0xFEFF:
        raise LogoError("not a DARC")
    count = struct.unpack_from("<III", darc, toff)[2]
    names = toff + 12 * count

    def name(o):
        e = darc.index(b"\0\0", names + o)
        while (e - names - o) % 2:
            e = darc.index(b"\0\0", e + 1)
        return darc[names + o:e].decode("utf-16-le")

    files, ends = {}, []            # ends: (last entry index of the dir, dir name)
    for i in range(1, count):
        while ends and i >= ends[-1][0]:
            ends.pop()
        a, b, c = struct.unpack_from("<III", darc, toff + 12 * i)
        nm = name(a & 0xFFFFFF)
        if a >> 24:
            ends.append((c, nm))
        else:
            files["/".join([d for _, d in ends if d not in ("", ".")] + [nm])] = (b, c)
    return files


def _clim(darc, off, size):
    """(texel offset, texel size, width, height, format) of the CLIM at darc[off:off+size]"""
    foot = off + size - 0x28
    if darc[foot:foot + 4] != b"CLIM" or darc[foot + 0x14:foot + 0x18] != b"imag":
        raise LogoError("CLIM footer not found")
    w, h, fmt, dsize = struct.unpack_from("<HHII", darc, foot + 0x1C)
    if dsize != size - 0x28:
        raise LogoError("CLIM data size does not match its file")
    return off, dsize, w, h, fmt


def _sections(darc, off, magic):
    """{section magic: offset} of the CLAN/CLYT file at off"""
    if darc[off:off + 4] != magic:
        raise LogoError(f"not {magic!r}")
    hl, = struct.unpack_from("<H", darc, off + 6)
    n, = struct.unpack_from("<H", darc, off + 0x10)
    out, p = {}, off + hl
    for _ in range(n):
        m, s = struct.unpack_from("<4sI", darc, p)
        out[m] = p
        p += s
    return out


# ----------------------------------------------------------------------------------------------------- the edit
def edit(darc, frames=FRAMES):
    """(new DARC, [(offset, length, what)] of every changed range): CLIM texels black, CLAN frames shortened"""
    out = bytearray(darc)
    changed = []
    for path, (off, size) in sorted(darc_files(darc).items()):
        if path.endswith(".bclim"):
            t, n, w, h, fmt = _clim(darc, off, size)
            if fmt != 10:
                raise LogoError(f"{path}: format {fmt}, expected 10 (ETC1)")
            out[t:t + n] = ETC1_BLACK * (n // 8)
            changed.append((t, n, f"{path} texels ({w}x{h} ETC1)"))
        elif path.endswith(".bclan") and frames:
            sec = _sections(darc, off, b"CLAN")
            pai, pat = sec[b"pai1"], sec[b"pat1"]
            size0, = struct.unpack_from("<H", darc, pai + 8)
            start, end = struct.unpack_from("<hh", darc, pat + 0x14)
            new_end = end - (size0 - frames)        # keeps end - start vs frame size as authored (B: +1 loop)
            struct.pack_into("<H", out, pai + 8, frames)
            struct.pack_into("<hh", out, pat + 0x14, start, new_end)
            changed.append((pai + 8, 2, f"{path} frame size {size0} -> {frames}"))
            changed.append((pat + 0x16, 2, f"{path} tag end frame {end} -> {new_end} (start {start})"))
    return bytes(out), changed


def make(original, frames=FRAMES):
    """(our 0x2000-byte logo, report) from makerom's homebrew logo"""
    darc, _ = decompress(original)
    new, changed = edit(darc, frames)
    lz = lz11_compress(new)
    if len(lz) > LOGO_SIZE:
        raise LogoError(f"compressed logo {len(lz)} bytes > {LOGO_SIZE:#x}")
    blob = lz + bytes(LOGO_SIZE - len(lz))
    report = check(original, blob, frames)
    report["lz_bytes"] = len(lz)
    return blob, report


# ------------------------------------------------------------------------------------------------------- checks
def etc1_rgb(block):
    """16 (x, y, (r, g, b)) of one ETC1 block (u64, as the 3DS stores it)"""
    v, = struct.unpack("<Q", block)
    hi, lo = v >> 32, v & 0xFFFFFFFF
    flip = hi & 1
    if hi >> 1 & 1:
        def s3(c):
            return c - 8 if c & 4 else c
        b1 = [hi >> 27 & 31, hi >> 19 & 31, hi >> 11 & 31]
        b2 = [(b1[0] + s3(hi >> 24 & 7)) & 31, (b1[1] + s3(hi >> 16 & 7)) & 31, (b1[2] + s3(hi >> 8 & 7)) & 31]
        c1, c2 = ([c << 3 | c >> 2 for c in b] for b in (b1, b2))
    else:
        c1 = [(hi >> s & 15) * 17 for s in (28, 20, 12)]
        c2 = [(hi >> s & 15) * 17 for s in (24, 16, 8)]
    px = []
    for x in range(4):
        for y in range(4):
            i = x * 4 + y
            second = (y >= 2) if flip else (x >= 2)
            t = ETC1_TABLE[hi >> 2 & 7 if second else hi >> 5 & 7][lo >> i & 1]
            m = -t if lo >> (i + 16) & 1 else t
            px.append((x, y, tuple(max(0, min(255, c + m)) for c in (c2 if second else c1))))
    return px


def etc1_image(data, w, h):
    """rows of (r, g, b, 255) of a 3DS ETC1 texture (8x8 tiles of 2x2 blocks), cropped to w x h"""
    W, H = max(8, 1 << (w - 1).bit_length()), max(8, 1 << (h - 1).bit_length())
    rows = [[(0, 0, 0, 255)] * W for _ in range(H)]
    p = 0
    for ty in range(0, H, 8):
        for tx in range(0, W, 8):
            for by, bx in ((0, 0), (0, 4), (4, 0), (4, 4)):
                for x, y, c in etc1_rgb(data[p:p + 8]):
                    rows[ty + by + y][tx + bx + x] = c + (255,)
                p += 8
    return [r[:w] for r in rows[:h]]


def check(original, blob, frames=FRAMES):
    """report dict; raises LogoError unless blob is the original with exactly the allowed changes"""
    a, _ = decompress(original)
    if len(blob) != LOGO_SIZE:
        raise LogoError(f"logo is {len(blob)} bytes, expected {LOGO_SIZE:#x}")
    b, _ = decompress(blob)
    if len(a) != len(b):
        raise LogoError("decompressed size differs from the original")
    want, changed = edit(a, frames)
    allowed = bytearray(len(a))
    for off, n, _ in changed:
        allowed[off:off + n] = b"\1" * n
    stray = [i for i in range(len(a)) if a[i] != b[i] and not allowed[i]]
    if stray:
        raise LogoError(f"{len(stray)} bytes differ outside the texels / frame fields (first at {stray[0]:#x})")
    if b != want:
        raise LogoError("the changed fields are not the expected values")
    textures = {}
    for path, (off, size) in sorted(darc_files(b).items()):
        if path.endswith(".bclim"):
            t, n, w, h, _ = _clim(b, off, size)
            img = etc1_image(b[t:t + n], w, h)
            if any(px[:3] != (0, 0, 0) for r in img for px in r):
                raise LogoError(f"{path}: not all black")
            textures[path] = img
    anims = {}
    for path, (off, size) in sorted(darc_files(b).items()):
        if path.endswith(".bclan"):
            anims[path] = struct.unpack_from("<H", b, _sections(b, off, b"CLAN")[b"pai1"] + 8)[0]
    same = len(a) - sum(n for _, n, _ in changed)
    return {"darc_bytes": len(b), "unchanged_bytes": same, "changed": [w for _, _, w in changed],
            "textures": textures, "frames": anims}


def exefs_logo_check(cia_bytes, blob):
    """None if the CIA's ExeFS 'logo' is blob, else the reason"""
    from . import exheader
    got = exheader.exefs_files(exheader.ncch_of_cia(cia_bytes)).get("logo")
    if got is None:
        return "no 'logo' in the ExeFS"
    if got != blob:
        return f"ExeFS logo ({len(got)} bytes, SHA-256 {hashlib.sha256(got).hexdigest()[:16]}) is not ours"
    return None


def png(rows, path):
    """write rows of (r, g, b, a) as an RGBA PNG"""
    h, w = len(rows), len(rows[0])
    raw = b"".join(b"\0" + bytes(c for px in r for c in px) for r in rows)

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))

    Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
                           + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))
