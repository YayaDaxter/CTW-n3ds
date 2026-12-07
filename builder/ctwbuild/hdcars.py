"""PSP car models for the port (phase "PSP cars", after docs/PSP_VISUALS.md): the PSP version's car bodies turned
into DS GX display lists, written as hdcars.bin.  The port (game/port3ds/source/hdcars.c) puts such a list in place
of the DS model's list when the game sends it by DMA, so the DS keeps everything else of the car: the bones and their
animation (doors, bonnet), the colour (PLTT_BASE of the instance list), alpha and lighting (POLYGON_ATTR), shadow,
lights, collision.  Standard library only; tools/hdcars/make_pack.py is the command line, build.py calls build()
when the user gives the PSP image.

Inputs: the DS game.pak (in the user's ROM) and the PSP GAME.PAK (PSP_GAME/USRDIR/WAD/GAME.PAK of the user's ISO).
The result is made from both games' data: PRIVATE like ctw_prep.bin (the user's SD card or the user's own full .cia;
never in a public build, docs/RELEASE_CHECKLIST.md).

What was verified (docs/PSP_VISUALS.md, corrections of 2026-12-03):
- DS vehicle table = game.pak 15496 (103 x 0x138; model u16 at +2, name at +8).  DS model ("HSMN"): 24-byte header
  (u16 list bytes at +4, u16 fix-ups at +8, u16 bones at +10, u32 extent at +12), the display list, bones 32 bytes
  (translation = ints 5..7, /4096 m), texture fix-ups 4 bytes (u16 texture, u16 offset).  The list holds only
  TEXIMAGE_PARAM, MTX_RESTORE, BEGIN/END, NORMAL, TEXCOORD, VTX; colour and attributes come from the instance list.
- PSP vehicle table = GAME.PAK 29 (zlib '10SA'); model: u16 nodes, u16 meshes, u16, u32 vertices; nodes 52 bytes
  (9 floats rotation, u32 parent, 3 floats translation in m); materials 8 bytes (u16 texture, u8 flags, 0xFF,
  u8 node); mesh records 16 bytes (u16 vertex count); vertices 12 bytes (u8 u, u8 v, s8 normal x3, pad, s16 x/y/z
  in DS axes and DS raw units: m * 2^24 / the DS model's extent).  Meshes are stitched triangle strips.  PSP node k = DS MTX_RESTORE k + 1 (node 0 = body).
- PSP texture 31 (64x64 CLUT4, every car; swizzled whatever its header says) has the DS vehicle palette layout
  (0 near-black, 1-6 paint ramp, 7-8 glass, 9 amber, 10 red, 11 white, 12-15 greys), so its indices are drawn with
  the DS car palette the instance already selects: per-car colours, night palettes, shrapnel stay right.  Texture 2
  (8x8) is a swatch whose index 0 means "body paint" (filled at run time on the PSP): mapped to a DS ramp index,
  per car the one its DS texture uses most (ds_paint: 5 for most, 1 for cognoscenti, 6 for cavcade), or one index
  for all (--paint; 5 was the first guess).  Materials with flags bit 0 are tinted by the body colour on the PSP:
  their texture 31 texels go through a tinted copy (tint_index; the roofs are such meshes).  One atlas per index
  used.

Class A (this phase): cars that use only textures 2 and 31, have DS bones + 1 nodes and the DS scale.  Each is
checked (list commands, bone ranges, s16 range, per-node position against the DS geometry, key unique among the
103 DS vehicles, the list parsed back); a car that fails is left out and the log says why.

hdcars.bin (little endian):
    'CTWHDC01', u32 models, u32 atlases, u32 paint (16 = per car), u32 0
    atlas x atlases: u16 width 128, u16 height 128, width*height/2 bytes I4 (DS nibble order, low nibble first)
    model x models (44 bytes + words):
        u8 key[20]      DS model bytes 4..23 (word 0 is overwritten by cModel::ChangeHeader 0x0200D3D8: not used)
        u16 ds_res      DS game.pak resource of the model
        u16 fix_tex     its first texture fix-up (u16 after the bones): tells the liveried variants apart
        u16 atlas       1-based atlas the list uses (the list's private command 0x2C carries it too)
        u16 flags       bit 0: the key is shared with another DS model - compare fix_tex as well
        char name[12]   the vehicle's name (for the log)
        u32 nwords
        u32 words[nwords]  packed GX commands: TEXIMAGE_PARAM (I4 128x128, texcoord mode 1 as the DS original),
                           0x2C atlas, then per mesh MTX_RESTORE node+1 and strips (TEXCOORD, NORMAL, VTX_16); at the
                           end MTX_RESTORE of the DS list's last bone (so what follows sees the same matrix)."""
import re
import struct
import zlib

MAGIC = b"CTWHDC01"
PAINT_DEFAULT = 5                     # ds_paint when a car has no 16-colour texture
PAINT_AUTO = 16                       # the header's paint field when each car has its own (ds_paint)
ATLAS_W, ATLAS_H = 128, 128
DS_VEH_TABLE, DS_VEH_PAL = 15496, 15698
PSP_VEH_TABLE = 29
PSP_TEX_DETAIL, PSP_TEX_PAINT = 31, 2
GAME_PAK = "PSP_GAME/USRDIR/WAD/GAME.PAK"
# TEXIMAGE_PARAM of the lists: texcoord mode 1 (as the DS car lists, 0x4DB30000), I4, 128 x 128, repeat s/t, colour 0
# opaque, address 0 (render.c reads the atlas instead of the VRAM when the state carries an atlas id)
TEX_PARAM = (1 << 30) | (3 << 26) | (4 << 23) | (4 << 20) | (3 << 16)
CMD_XTEX = 0x2C                       # the port's private command (gxc.c): the next textures come from atlas p[0]
NPAR = {0x00: 0, 0x10: 1, 0x11: 0, 0x12: 1, 0x13: 1, 0x14: 1, 0x15: 0, 0x16: 16, 0x17: 12, 0x18: 16, 0x19: 12,
        0x1A: 9, 0x1B: 3, 0x1C: 3, 0x20: 1, 0x21: 1, 0x22: 1, 0x23: 2, 0x24: 1, 0x25: 1, 0x26: 1, 0x27: 1, 0x28: 1,
        0x29: 1, 0x2A: 1, 0x2B: 1, CMD_XTEX: 1, 0x30: 1, 0x31: 1, 0x32: 1, 0x33: 1, 0x34: 32, 0x40: 1, 0x41: 0,
        0x50: 1, 0x60: 1, 0x70: 3, 0x71: 2, 0x72: 1}
DS_LIST_OK = {0x00, 0x14, 0x2A, 0x40, 0x41, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28}
NODE_TOL = 0.35                       # m: per-node centre of the PSP geometry vs the DS one (car space, see check)


class HdError(Exception):
    pass


# ---- the two archives --------------------------------------------------------------------------------------------
class DsPak:
    """the DS game.pak (512-byte units; offsets wrap at 'wrap')"""

    def __init__(self, data):
        self.d = data
        wrap, count, tail = struct.unpack_from("<3I", data)
        index = bytes(data[:512]) + bytes(data[tail * 512:])
        e = struct.unpack_from(f"<{count + 1}H", index, 12)
        self.off = [(v + (65536 if i >= wrap else 0)) * 512 for i, v in enumerate(e)]
        if self.off[-1] > len(data):
            raise HdError("game.pak: index past its end")

    def res(self, i):
        return bytes(self.d[self.off[i]:self.off[i + 1]])


class PspPak:
    """the PSP GAME.PAK, read piecewise through 'read(off, n)' (the file is ~190 MB: only the index and the few
    resources needed are read)"""

    def __init__(self, read, size):
        self.read = read
        h = read(0, 0x2C)
        if h[:4] != b"20KP":
            raise HdError("GAME.PAK: unknown format")
        wraps = [struct.unpack_from("<I", h, 4)[0]] + [w for w in struct.unpack_from("<14H", h, 8) if w != 0xFFFF]
        count, start = struct.unpack_from("<II", h, 0x24)
        e = struct.unpack_from(f"<{count + 1}H", read(0x2C, 2 * (count + 1)))
        self.off = [start + (v + 65536 * sum(i >= w for w in wraps)) * 2048 for i, v in enumerate(e)]
        if self.off[-1] != size:
            raise HdError("GAME.PAK: index does not match the file size")

    def res(self, i):
        r = self.read(self.off[i], self.off[i + 1] - self.off[i])
        if r[:4] == b"10SA":
            c, u = struct.unpack_from("<II", r, 4)
            r = zlib.decompress(r[12:12 + c])
            if len(r) != u:
                raise HdError(f"GAME.PAK resource {i}: bad size after unpacking")
        return r


def ds_pak_from_rom(rom):
    from . import wad
    return DsPak(wad.root_file(rom, "game.pak"))


def psp_pak_from_image(img):
    """img: ctwbuild.iso.Image"""
    e = img._walk(GAME_PAK)
    if e is None or e[2]:
        raise HdError(f"{GAME_PAK}: not in the PSP image")
    base = e[0] * 2048
    return PspPak(lambda off, n: img.dev.read(base + off, n), e[1])


def psp_pak_from_file(path):
    f = open(path, "rb")

    def read(off, n):
        f.seek(off)
        return f.read(n)
    f.seek(0, 2)
    return PspPak(read, f.tell())


# ---- models ------------------------------------------------------------------------------------------------------
def s16(v):
    return v - 65536 if v & 0x8000 else v


def sx(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v


def parse_list(words, npar=NPAR):
    """a packed GX list -> (commands [(id, params)], strip/list triangles [(restore, (x, y, z))x3], unknown ids)"""
    cmds, tris, bad = [], [], set()
    p, cur, mtx, prim, vs = 0, [0, 0, 0], None, None, []

    def close():
        if prim is None:
            return
        n = len(vs)
        if prim == 0:
            tris.extend((vs[i], vs[i + 1], vs[i + 2]) for i in range(0, n - 2, 3))
        elif prim == 1:
            for i in range(0, n - 3, 4):
                tris.extend(((vs[i], vs[i + 1], vs[i + 2]), (vs[i], vs[i + 2], vs[i + 3])))
        else:
            tris.extend((vs[i], vs[i + 1], vs[i + 2]) for i in range(n - 2))
    while p < len(words):
        h = words[p]
        p += 1
        while h:
            c = h & 0xFF
            h >>= 8
            if c not in npar:
                bad.add(c)
                continue
            k = npar[c]
            w = words[p:p + k]
            p += k
            cmds.append((c, w))
            if c == 0x40:
                close()
                prim, vs = w[0] & 3, []
            elif c == 0x41:
                close()
                prim, vs = None, []
            elif c == 0x14:
                mtx = w[0] & 31
            elif 0x23 <= c <= 0x28:
                if c == 0x23:
                    cur = [s16(w[0] & 0xFFFF), s16(w[0] >> 16), s16(w[1] & 0xFFFF)]
                elif c == 0x24:
                    cur = [sx(w[0], 10) << 6, sx(w[0] >> 10, 10) << 6, sx(w[0] >> 20, 10) << 6]
                elif c == 0x25:
                    cur = [s16(w[0] & 0xFFFF), s16(w[0] >> 16), cur[2]]
                elif c == 0x26:
                    cur = [s16(w[0] & 0xFFFF), cur[1], s16(w[0] >> 16)]
                elif c == 0x27:
                    cur = [cur[0], s16(w[0] & 0xFFFF), s16(w[0] >> 16)]
                else:
                    cur = [cur[0] + sx(w[0], 10), cur[1] + sx(w[0] >> 10, 10), cur[2] + sx(w[0] >> 20, 10)]
                vs.append((mtx, tuple(cur)))
    close()
    return cmds, tris, bad


class DsModel:
    def __init__(self, res, d):
        if len(d) < 24 or d[:4] != b"HSMN":
            raise HdError(f"DS model {res}: not a model")
        self.res, self.d = res, d
        self.length, self.flags, self.nt, self.bones, self.ext = struct.unpack_from("<4HI", d, 4)
        self.key = d[4:24]
        n = self.length // 4
        self.words = list(struct.unpack_from(f"<{n}I", d, 24))
        b0 = 24 + self.length
        self.bone_t = [struct.unpack_from("<8i", d, b0 + 32 * i)[5:] for i in range(self.bones)]
        f0 = b0 + 32 * self.bones
        self.fix = [struct.unpack_from("<HH", d, f0 + 4 * j) for j in range(self.nt)] if len(d) >= f0 + 4 * self.nt \
            else []
        self.fix_tex = self.fix[0][0] if self.fix else 0

    def placed(self):
        """{restore: [(x, y, z) in m, car space]} of the DS geometry (restore >= 2: relative to bone restore - 2)"""
        _, tris, _ = parse_list(self.words)
        out = {}
        for t in tris:
            if len({v for v in t}) < 3:
                continue
            for m, (x, y, z) in t:
                o = self.bone_t[m - 2] if m is not None and m >= 2 and m - 2 < self.bones else (0, 0, 0)
                out.setdefault(m, []).append(tuple(c * self.ext / 4096 / 4096 + o[i] / 4096
                                                   for i, c in enumerate((x, y, z))))
        return out


class PspModel:
    def __init__(self, res, r):
        self.res = res
        self.nodes, nm, _nm2, self.nv = struct.unpack_from("<3HI", r)
        base = 24 + 52 * self.nodes
        self.node_t = [struct.unpack_from("<3f", r, 24 + 52 * k + 40) for k in range(self.nodes)]
        mats = [struct.unpack_from("<HBBBBH", r, base + 8 * k) for k in range(nm)]
        mo = base + 8 * nm
        vo = mo + 16 * nm
        self.meshes = []
        v0 = 0
        for k in range(nm):
            cnt, = struct.unpack_from("<H", r, mo + 16 * k)
            vs = [struct.unpack_from("<BBbbbBhhh", r, vo + 12 * (v0 + i)) for i in range(cnt)]
            v0 += cnt
            # (u, v, nx, ny, nz, pad, x, y, z) -> keep (x, y, z, u, v, nx, ny, nz)
            self.meshes.append(dict(tex=mats[k][0], flags=mats[k][1], node=mats[k][3],
                                    vs=[(v[6], v[7], v[8], v[0], v[1], v[2], v[3], v[4]) for v in vs]))
        self.textures = {m["tex"] for m in self.meshes}


def psp_texture_indices(pak, t):
    """(w, h, [index per texel, row by row]) of a PSP CLUT4 texture, unswizzled (CTW's PSP textures are swizzled
    whatever their header byte says: 16-byte x 8-row blocks)"""
    r = pak.res(t)
    f, lw, lh = struct.unpack_from("<IBB", r)
    if f != 4:
        raise HdError(f"PSP texture {t}: not CLUT4 (format {f})")
    w, h = 1 << lw, 1 << lh
    pix = r[16:16 + w * h // 2]
    if w // 2 >= 16 and h >= 8:
        bw = w // 2
        lin = bytearray(len(pix))
        s = 0
        for by in range(h // 8):
            for bx in range(bw // 16):
                for yy in range(8):
                    o = (by * 8 + yy) * bw + bx * 16
                    lin[o:o + 16] = pix[s:s + 16]
                    s += 16
        pix = bytes(lin)
    return w, h, [(pix[p >> 1] >> (4 * (p & 1))) & 15 for p in range(w * h)]


def tint_index(c, paint):
    """texture 31 index c on a paint-tinted mesh (PSP material flags bit 0) -> DS palette index.  The PSP multiplies
    such texels by the body colour: its greys 11 / 15 / 14 (white, 0xE2, 0xA0) are the paint itself, 13 / 12 (0x73,
    0x4A) darker paint; the DS ramp 1-6 runs dark to light (game.pak 15698), so one / two steps down.  The rest
    (near-black, glass, lamps) is drawn as it is.  Cognoscenti's roof is such a mesh, all index 14: without this it
    came out light grey on a black car (test48)"""
    if c in (11, 14, 15):
        return paint
    if c in (12, 13):
        return max(1, paint - (14 - c))
    return c


def make_atlas(pak, paint):
    """128x128 I4 (list of indices): rows 0-63 = PSP texture 31 (columns 0-63) and its paint-tinted copy (columns
    64-127, tint_index); rows 64-127, columns 0-63 = texture 2 scaled x8 (each swatch texel an 8x8 block, so the
    port's bilinear filter stays inside it), its index 0 ("body paint") -> paint"""
    atlas = [0] * (ATLAS_W * ATLAS_H)
    w, h, ix = psp_texture_indices(pak, PSP_TEX_DETAIL)
    if (w, h) != (64, 64):
        raise HdError(f"PSP texture {PSP_TEX_DETAIL}: {w}x{h}, expected 64x64")
    for y in range(64):
        row = ix[y * 64:y * 64 + 64]
        atlas[y * ATLAS_W:y * ATLAS_W + 64] = row
        atlas[y * ATLAS_W + 64:y * ATLAS_W + 128] = [tint_index(c, paint) for c in row]
    w, h, ix = psp_texture_indices(pak, PSP_TEX_PAINT)
    if (w, h) != (8, 8):
        raise HdError(f"PSP texture {PSP_TEX_PAINT}: {w}x{h}, expected 8x8")
    for y in range(64):
        for x in range(64):
            c = ix[(y // 8) * 8 + x // 8]
            atlas[(64 + y) * ATLAS_W + x] = paint if c == 0 else c
    return atlas


def ds_paint(dsp, ds):
    """the DS texture's body paint: its most used index of the paint ramp 1-6 (game.pak texture = u32 TEXIMAGE_PARAM
    + texels).  Index 5 (the first guess) is the body of most cars (admiral 992 texels of 4096, dukes, buccaneer),
    but cognoscenti is painted with index 1 (1057 texels; 5 is its highlight: the black car came out light grey in
    the emulator, test48) and cavcade / ext with 6 - so each car gets the index its DS texture uses most"""
    if not ds.fix_tex:
        return PAINT_DEFAULT
    t = dsp.res(ds.fix_tex)
    tp = struct.unpack_from("<I", t)[0]
    if (tp >> 26) & 7 != 3:                              # not 16 colours: keep the default
        return PAINT_DEFAULT
    n = (8 << ((tp >> 20) & 7)) * (8 << ((tp >> 23) & 7)) // 2
    c = [0] * 16
    for b in t[4:4 + n]:
        c[b & 15] += 1
        c[b >> 4] += 1
    return max(range(1, 7), key=lambda i: c[i])


def atlas_bytes(atlas):
    return bytes(atlas[2 * i] | atlas[2 * i + 1] << 4 for i in range(len(atlas) // 2))


def uv(tex, u, v, tint=False):
    """TEXCOORD (1/16 texel of the 128x128 atlas) of a PSP u8 u/v; tint: the mesh is paint-tinted (flags bit 0)"""
    if tex == PSP_TEX_DETAIL:
        return u * 4 + (64 * 16 if tint else 0), v * 4
    if tex == PSP_TEX_PAINT:
        return u * 4, 64 * 16 + v * 4
    raise HdError(f"texture {tex} is not in the atlas")


def pack_cmds(cmds):
    words = []
    for i in range(0, len(cmds), 4):
        grp = cmds[i:i + 4]
        words.append(sum(c << (8 * j) for j, (c, _) in enumerate(grp)))
        for _, p in grp:
            words.extend(p)
    return words


def convert(ds, psp, atlas_id=1):
    """the PSP model as a DS list for the DS model's bones -> (words, info); raises HdError when it does not fit"""
    k_raw = 1                                  # PSP raw = DS raw (survey; both scaled by the model's extent)
    ds_per_m = 4096 * 4096 / ds.ext

    def node_off(n):
        if n == 0:
            return (0, 0, 0)
        t, b = psp.node_t[n], ds.bone_t[n - 1]
        return tuple(round((t[i] - b[i] / 4096) * ds_per_m) for i in range(3))

    def q(c):
        return max(-511, min(511, round(c / 127 * 511))) & 1023

    def deg(a, b, c):
        return a[:3] == b[:3] or b[:3] == c[:3] or a[:3] == c[:3]

    cmds = [(0x2A, [TEX_PARAM]), (CMD_XTEX, [atlas_id])]
    ntri = nstrip = nvert = 0
    placed = {}
    for mesh in psp.meshes:
        node, vs, tex = mesh["node"], mesh["vs"], mesh["tex"]
        tint = bool(mesh["flags"] & 1)                 # PSP: multiplied by the body colour (tint_index)
        if node > ds.bones:
            raise HdError(f"mesh on node {node}, the DS model has {ds.bones} bones")
        off = node_off(node)
        cmds.append((0x14, [node + 1]))
        # split the stitched strip at its degenerate triangles; an odd start repeats its first vertex (one
        # degenerate triangle) so the strip keeps its winding
        pieces, start, n = [], 0, len(vs)
        while start < n - 2:
            e = start
            while e < n - 2 and not deg(vs[e], vs[e + 1], vs[e + 2]):
                e += 1
            if e > start:
                pieces.append((start, e + 2))
            start = e + 1
        for a, b in pieces:
            seg = vs[a:b]
            if a % 2:
                seg = [seg[0]] + seg
            cmds.append((0x40, [2]))
            nstrip += 1
            for x, y, z, uu, vv, nx, ny, nz in seg:
                s, t = uv(tex, uu, vv, tint)
                cmds.append((0x22, [(s & 0xFFFF) | ((t & 0xFFFF) << 16)]))
                cmds.append((0x21, [q(nx) | q(ny) << 10 | q(nz) << 20]))
                X, Y, Z = (round(x * k_raw) + off[0], round(y * k_raw) + off[1], round(z * k_raw) + off[2])
                if not all(-32768 <= c < 32768 for c in (X, Y, Z)):
                    raise HdError(f"a vertex is outside the DS range ({X}, {Y}, {Z})")
                cmds.append((0x23, [(X & 0xFFFF) | ((Y & 0xFFFF) << 16), Z & 0xFFFF]))
                nvert += 1
                o = ds.bone_t[node - 1] if node >= 1 else (0, 0, 0)
                placed.setdefault(node + 1, []).append(tuple(c * ds.ext / 4096 / 4096 + o[i] / 4096
                                                             for i, c in enumerate((X, Y, Z))))
            cmds.append((0x41, []))
            ntri += len(seg) - 2
    last = [p[0] for c, p in parse_list(ds.words)[0] if c == 0x14]
    if last:
        cmds.append((0x14, [last[-1]]))
    words = pack_cmds(cmds)
    return words, dict(tris=ntri, strips=nstrip, verts=nvert, placed=placed)


# ---- the pack ----------------------------------------------------------------------------------------------------
def vehicles(dsp, pspp):
    """[(name, ds_res, psp_res)] of the vehicles both tables have, paired by name"""
    dt = dsp.res(DS_VEH_TABLE)
    n_ds = struct.unpack_from("<I", dt)[0] if len(dt) >= 4 else 0
    if not 50 <= n_ds <= 200 or 4 + 0x138 * n_ds > len(dt):
        n_ds = (len(dt) - 4) // 0x138
    ds = {}
    for n in range(n_ds):
        o = 4 + 0x138 * n
        nm = dt[o + 8:o + 40].split(b"\0")[0]
        if nm.startswith(b"./"):
            nm = nm[2:]
        nm = nm.split(b".")[0].decode("ascii", "replace").lower()
        ds.setdefault(nm, struct.unpack_from("<H", dt, o + 2)[0])
    pt = pspp.res(PSP_VEH_TABLE)
    out = []
    for m in re.finditer(rb"\./[A-Za-z0-9_]+\.vehicle", pt):
        nm = pt[m.start() + 2:m.end()].split(b".")[0].decode("ascii").lower()
        pm = struct.unpack_from("<H", pt, m.start() - 6)[0]
        if nm in ds:
            out.append((nm, ds[nm], pm))
    return out, ds


def classify(ds, psp):
    """'' = class A, else why not"""
    if psp.nodes != ds.bones + 1:
        return f"class C: PSP nodes {psp.nodes}, DS bones {ds.bones}"
    if not psp.textures <= {PSP_TEX_DETAIL, PSP_TEX_PAINT}:
        return "class B: own livery / extra texture " + ",".join(str(t) for t in sorted(psp.textures -
                                                                                      {PSP_TEX_DETAIL,
                                                                                       PSP_TEX_PAINT}))
    # lengths in m: PSP raw = DS raw (the model's extent gives the metres on both; flatbed, bulldozer have 4096),
    # PSP node translations are metres
    pv = [v[1] * ds.ext / 4096 / 4096 + (psp.node_t[m["node"]][1] if m["node"] else 0)
          for m in psp.meshes for v in m["vs"]]
    dv = [p[1] for pts in ds.placed().values() for p in pts]
    if not pv or not dv:
        return "no geometry"
    a, b = max(pv) - min(pv), max(dv) - min(dv)
    ratio = a / b if b else 0
    if not 0.85 < ratio < 1.25:
        return f"class D: length ratio PSP/DS {ratio:.2f}"
    return ""


def check(ds, words, info):
    """reasons this conversion must not be used ([] = fine)"""
    why = []
    cmds, tris, bad = parse_list(ds.words)
    if bad:
        why.append("DS list: unknown command ids " + ",".join(f"{c:02X}" for c in sorted(bad)))
    other = {c for c, _ in cmds} - DS_LIST_OK
    if other:
        why.append("DS list: commands the substitution would drop: " + ",".join(f"{c:02X}" for c in sorted(other)))
    if not ds.words or ds.words[0] & 0xFF != 0x2A:
        why.append("DS list does not start with TEXIMAGE_PARAM")
    restores = {p[0] for c, p in cmds if c == 0x14}
    if restores - set(range(1, ds.bones + 2)):
        why.append(f"DS list restores {sorted(restores)} beyond bones+1")
    # parsed back: every strip triangle is there
    c2, t2, bad2 = parse_list(words)
    if bad2 or len(t2) != info["tris"]:
        why.append(f"parsed back: {len(t2)} triangles, expected {info['tris']} (unknown {sorted(bad2)})")
    # per node: the centre of the converted geometry must lie inside the DS geometry of the same bone, widened by
    # NODE_TOL (car space, m).  A node mapped to the wrong bone lands metres away (coquette: the DS's bone 0 is a
    # rear lid, the PSP's node 1 the bonnet; infernus); the PSP cars are up to ~13 % bigger, so their parts sit a few
    # tens of cm off (buccaneer's bonnet 0.30 m lower).  The pivot then differs as much: exact while the part is at
    # rest (doors shut, bonnet intact), slightly off while it turns.
    dsp = ds.placed()
    worst = 0.0
    for m, pts in info["placed"].items():
        if m not in dsp or len(dsp[m]) < 3:
            continue
        dpts = dsp[m]
        for i in range(3):
            cp = (min(p[i] for p in pts) + max(p[i] for p in pts)) / 2
            lo, hi = min(p[i] for p in dpts), max(p[i] for p in dpts)
            worst = max(worst, lo - cp, cp - hi, 0.0)
    info["worst_centre"] = worst
    # the body (restore 1) must cover the same box: the PSP tanker's body reaches 2.2 m further back than the DS
    # cab (its chassis belongs to the DS trailer bone there), which an articulated trailer would show
    body, dbody = info["placed"].get(1), dsp.get(1)
    if body and dbody:
        for i, axis in enumerate("xyz"):
            lo, hi = min(p[i] for p in dbody), max(p[i] for p in dbody)
            tol = 0.2 * (hi - lo) + 0.1           # angel2, a bike: 0.56 m longer of 3.0 m
            d = max(abs(min(p[i] for p in body) - lo), abs(max(p[i] for p in body) - hi))
            if d > tol:
                why.append(f"the PSP body's {axis} extent is {d:.2f} m off the DS one (allowed {tol:.2f})")
    if worst > NODE_TOL:
        why.append(f"a bone's PSP geometry is centred {worst:.2f} m outside the DS one (other bone layout)")
    return why


def build(rom=None, img=None, paint=None, log=print, dsp=None, pspp=None):
    """hdcars.bin as bytes, or None when no car passes; log gets one line per vehicle.  rom: the normalised ROM
    bytes, img: ctwbuild.iso.Image of the PSP disc (or dsp / pspp given directly).  paint: None = per car (ds_paint;
    one atlas per paint index used), else that palette index for every car"""
    if paint is not None and not 0 <= paint <= 15:
        raise HdError("paint: a palette index 0..15")
    dsp = dsp or ds_pak_from_rom(rom)
    pspp = pspp or psp_pak_from_image(img)
    pairs, ds_by_name = vehicles(dsp, pspp)
    # every DS vehicle model's key, for the uniqueness test
    keys = {}
    for nm, res in ds_by_name.items():
        try:
            m = DsModel(res, dsp.res(res))
        except (HdError, struct.error):
            continue
        keys.setdefault(m.key, {})[res] = m.fix_tex
    atlases = {}                                          # paint index -> (1-based atlas id, atlas)
    models, seen = [], set()
    for nm, dres, pres in pairs:
        if dres in seen:
            continue
        seen.add(dres)
        try:
            ds = DsModel(dres, dsp.res(dres))
            psp = PspModel(pres, pspp.res(pres))
        except (HdError, struct.error) as e:
            log(f"  {nm:14s} skipped: {e}")
            continue
        why = classify(ds, psp)
        if why:
            log(f"  {nm:14s} skipped ({why})")
            continue
        pi = ds_paint(dsp, ds) if paint is None else paint
        aid = atlases[pi][0] if pi in atlases else len(atlases) + 1    # a new atlas only if the car passes
        try:
            words, info = convert(ds, psp, aid)
        except HdError as e:
            log(f"  {nm:14s} REJECTED: {e}")
            continue
        bad = check(ds, words, info)
        flags = 0
        others = {r: f for r, f in keys.get(ds.key, {}).items() if r != dres}
        if others:
            if ds.fix_tex in others.values():
                bad.append("its key and texture are shared with DS model(s) " + ",".join(map(str, others)))
            else:
                flags |= 1
        if bad:
            log(f"  {nm:14s} REJECTED: " + "; ".join(bad))
            continue
        log(f"  {nm:14s} ok: DS {dres} {len(ds.words)} words -> PSP {pres} {len(words)} words, {info['tris']} strip "
            f"triangles, {info['strips']} strips, centre outside DS bone {info['worst_centre']:.2f} m, paint {pi}"
            + (" (key shared: texture checked)" if flags else ""))
        if pi not in atlases:
            atlases[pi] = (aid, make_atlas(pspp, pi))
        models.append((ds, nm, words, flags, aid))
    if not models:
        return None
    out = bytearray(MAGIC + struct.pack("<4I", len(models), len(atlases), PAINT_AUTO if paint is None else paint, 0))
    for _, a in sorted(atlases.values()):
        out += struct.pack("<HH", ATLAS_W, ATLAS_H) + atlas_bytes(a)
    for ds, nm, words, flags, aid in models:
        out += ds.key + struct.pack("<4H", ds.res, ds.fix_tex, aid, flags)
        out += nm.encode("ascii")[:11].ljust(12, b"\0")
        out += struct.pack(f"<I{len(words)}I", len(words), *words)
    return bytes(out)


def read_pack(data):
    """(paint, [atlas bytes], [dict(key, ds_res, fix_tex, atlas, flags, name, words)]) - for the checks"""
    if data[:8] != MAGIC:
        raise HdError("not an hdcars.bin")
    n, na, paint, _ = struct.unpack_from("<4I", data, 8)
    p = 24
    atl = []
    for _ in range(na):
        w, h = struct.unpack_from("<HH", data, p)
        atl.append(data[p + 4:p + 4 + w * h // 2])
        p += 4 + w * h // 2
    models = []
    for _ in range(n):
        key = data[p:p + 20]
        res, fix, at, fl = struct.unpack_from("<4H", data, p + 20)
        name = data[p + 28:p + 40].split(b"\0")[0].decode()
        nw, = struct.unpack_from("<I", data, p + 40)
        words = list(struct.unpack_from(f"<{nw}I", data, p + 44))
        models.append(dict(key=key, ds_res=res, fix_tex=fix, atlas=at, flags=fl, name=name, words=words))
        p += 44 + 4 * nw
    if p != len(data):
        raise HdError("hdcars.bin: trailing bytes")
    return paint, atl, models


def for_build(rom, img, log):
    """build.py, when the user gave the PSP image: hdcars.bin as bytes, or None (no car fits, or the image has no
    usable GAME.PAK - the build goes on with the DS cars).  The per-car lines go to the build log in English."""
    lines = []
    try:
        data = build(rom, img, log=lines.append)
    except Exception as e:                              # an optional extra: never stops the build (an unknown disc's
        # GAME.PAK can raise IndexError / KeyError, a damaged .cso iso.IsoError - not only the errors listed before)
        log(f"  Машины PSP: не получилось ({e}) - в игре будут машины DS.")
        return None
    n = struct.unpack_from("<I", data, 8)[0] if data else 0
    # "моделей: N" - no Russian plural form to get wrong for 1-4
    log(f"  Машины PSP: моделей: {n} ({len(data) // 1024 if data else 0} КБ, hdcars.bin; в меню порта: SCREEN -> "
        f"PSP cars)." if data else "  Машины PSP: ни одна модель не подошла - в игре будут машины DS.")
    for line in lines:                                  # the used and the rejected ones (not the other classes)
        if " skipped" not in line:
            log("    " + line.strip())
    return data
