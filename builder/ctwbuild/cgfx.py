"""CGFX (the 3DS graphics container of HOME-menu banners), CBMD/BNR and LZ11: a full structural reader and a writer
that keeps a known-good file's structure.  Standard library only.

Why "keep the structure": the HOME menu has no documented loader for banner models.  The one CGFX known to work
for every homebrew banner is bannertool's built-in template (a flat 26 x 13 plane, one material, one 256 x 128
RGBA4 texture).  banner.py takes that file (bannertool 1.2.0 writes it; SHA-256 checked), and changes only
  - the mesh: the vertex buffer (same format: position xyz f32 + texcoord uv f32, stride 20), the index buffer and
    the shape's bounding box,
  - the texture: size and pixels (same RGBA4 format).
Every other byte - model 'COMMON', its billboarded bone 'banner', material 'mt_banner', texture 'COMMON1', the
animation bindings - stays exactly as in the template.  The model data lives in the IMAG block, so the DATA block
keeps its size and every offset; only IMAG is laid out again.

The reader decodes every byte of the DATA block (parse() fails on anything it does not understand: an unknown
object type, a byte no field covers that is not zero padding, a pointer outside the file, a DICT whose search
tree is not the one build_dict_tree() makes).  encode(parse(x)) == x for the template, byte for byte.

File layout (little endian, offsets "rel" are relative to the field that holds them):
    'CGFX' u16 BOM 0xFEFF, u16 header size 0x14, u32 revision 0x05000000, u32 file size, u32 blocks (2)
    'DATA' u32 size, 15 x (u32 count, rel DICT): models, textures, LUTs, materials, shaders, cameras, lights, fogs,
           environments, skeletal anims, material anims, visibility anims, camera anims, light anims, emitters
    ... objects, DICTs, then the string table (NUL-terminated names), zero padding
    'IMAG' u32 size, raw data: index buffers, vertex buffers, texture pixels (128-byte aligned)
DICT: 'DICT', u32 size, u32 count, (count + 1) x {u32 reference bit, u16 left, u16 right, rel name, rel data}
(a Patricia tree; node 0 is the root).  Object layouts are the field lists in Reader below.

Sources: 3dbrew (CBMD, CGFX), SPICA's CtrGfx reader (field meanings), bannertool's template (the bytes).
"""
import struct

U32 = struct.Struct("<I")
F32 = struct.Struct("<f")


class CgfxError(Exception):
    pass


# --------------------------------------------------------------------------------------------------------- LZ11
def lz11_decompress(data, at=0):
    """(bytes, end offset) of the LZ11 stream at data[at:] (type 0x11, as bannertool/CBMD use)"""
    if data[at] != 0x11:
        raise CgfxError(f"LZ11: type byte 0x{data[at]:02x}")
    size = int.from_bytes(data[at + 1:at + 4], "little")
    p = at + 4
    if size == 0:
        size = U32.unpack_from(data, p)[0]
        p += 4
    out = bytearray()
    while len(out) < size:
        flags = data[p]
        p += 1
        for bit in range(7, -1, -1):
            if len(out) >= size:
                break
            if not flags >> bit & 1:
                out.append(data[p])
                p += 1
                continue
            b0 = data[p]
            ind = b0 >> 4
            if ind == 0:
                n = (((b0 & 15) << 4) | data[p + 1] >> 4) + 0x11
                disp = ((data[p + 1] & 15) << 8 | data[p + 2]) + 1
                p += 3
            elif ind == 1:
                n = (((b0 & 15) << 12) | data[p + 1] << 4 | data[p + 2] >> 4) + 0x111
                disp = ((data[p + 2] & 15) << 8 | data[p + 3]) + 1
                p += 4
            else:
                n = ind + 1
                disp = ((b0 & 15) << 8 | data[p + 1]) + 1
                p += 2
            if disp > len(out):
                raise CgfxError("LZ11: reference before the start")
            for _ in range(n):
                out.append(out[-disp])
    if len(out) != size:
        raise CgfxError("LZ11: overrun")
    return bytes(out), p


# --------------------------------------------------------------------------------------------------------- CBMD
CBMD_NAMES = ("common", "eur_en", "eur_fr", "eur_de", "eur_it", "eur_es", "eur_nl", "eur_pt", "eur_ru", "jpn_ja",
              "usa_en", "usa_fr", "usa_es", "usa_pt")


def parse_bnr(data):
    """{'cgfx': {name: decompressed CGFX}, 'cwav': bytes or None} of a .bnr / CBMD (as bannertool writes it:
    'CBMD', u32 0, 14 x u32 CGFX offset, 0x44 padding, u32 CWAV offset; each CGFX LZ11-compressed)"""
    if data[:4] != b"CBMD" or len(data) < 0x88:
        raise CgfxError("not a CBMD/BNR file")
    offs = struct.unpack_from("<14I", data, 8)
    cwav_off = U32.unpack_from(data, 0x84)[0]
    out = {}
    for name, o in zip(CBMD_NAMES, offs):
        if o:
            out[name], _ = lz11_decompress(data, o)
    if "common" not in out:
        raise CgfxError("CBMD without the common CGFX")
    return {"cgfx": out, "cwav": bytes(data[cwav_off:]) if cwav_off else None}


def parse_cwav(data):
    """the few facts of a CWAV the banner check needs: encoding, channels, rate, frames"""
    if data[:4] != b"CWAV":
        raise CgfxError("not a CWAV")
    size = U32.unpack_from(data, 0xC)[0]
    info_off = U32.unpack_from(data, 0x18)[0]
    if data[info_off:info_off + 4] != b"INFO":
        raise CgfxError("CWAV: no INFO block")
    enc, loop = data[info_off + 8], data[info_off + 9]
    rate, loop_start, loop_end = struct.unpack_from("<3I", data, info_off + 0xC)
    channels = U32.unpack_from(data, info_off + 0x1C)[0]
    return {"size": size, "file_size": len(data), "encoding": ("PCM8", "PCM16", "DSP-ADPCM", "IMA-ADPCM")[enc]
            if enc < 4 else enc, "loop": bool(loop), "rate": rate, "frames": loop_end, "channels": channels}


# ------------------------------------------------------------------------------------------------- DICT trees
def _bit(name, bit):
    """bit 'bit' of a name, counted from the first character's bit 0 upwards (8 per character); 0 past the end"""
    pos = bit >> 3
    return (name[pos] >> (bit & 7)) & 1 if pos < len(name) else 0


def build_dict_tree(names):
    """[(refbit, left, right)] for the root and every name in order, as NintendoWare's DICT holds them: a
    Patricia tree over the bits of the names (the root's refbit is 0xFFFFFFFF, its left child the top node).
    Checked by parse() against every DICT it reads."""
    keys = [n.encode("ascii") for n in names]
    maxlen = max((len(k) for k in keys), default=0)
    nodes = [[0xFFFFFFFF, 0, 0, b""]]                      # refbit, left, right, key

    def walk(key, limit):
        """(index reached, its parent): down from the root while the refbits fall and stay above limit"""
        parent, cur = 0, nodes[0][1]
        while nodes[parent][0] > nodes[cur][0] > limit:
            parent = cur
            cur = nodes[cur][2] if _bit(key, nodes[cur][0]) else nodes[cur][1]
        return cur, parent

    for k in keys:
        near, _ = walk(k, -1)
        bit = maxlen * 8 - 1
        while _bit(nodes[near][3], bit) == _bit(k, bit):
            bit -= 1
            if bit < 0:
                raise CgfxError(f"DICT: duplicate name {k!r}")
        cur, parent = walk(k, bit)
        new = len(nodes)
        nodes.append([bit, cur, new, k] if _bit(k, bit) else [bit, new, cur, k])
        if _bit(k, nodes[parent][0]):
            nodes[parent][2] = new
        else:
            nodes[parent][1] = new
    return [(n[0], n[1], n[2]) for n in nodes]


# ------------------------------------------------------------------------------------------------------ reader
# fields: kind -> size; values are kept as the raw 32-bit word (floats as their bits) so encode() is exact
#   'u' u32, 'f' f32 (bits), 's' rel pointer to a string, 'p' rel pointer to an object/array/DICT (or 0),
#   'b' rel pointer back to a parent (not followed), 'r' rel pointer into IMAG (a raw buffer), 'm' magic,
#   'h' u16, 'x' raw bytes (header magic etc.)
ANIM_ELEMENT = {                       # type word -> slots after it ('s' string, 'u' word)
    0x40000000: "ssuuuuuuusu",         # bone (skeletal animation)
    0x10000000: "suuuuuuuuu",          # model (visibility)
    0x01000000: "ssuuuuuuuuu",         # mesh (visibility)
    0x08000000: "sssuuuuuusu",         # material colour
    0x02000000: "sssuuuuuusuu",        # texture sampler
    0x20000000: "sssuuuuuusuu",        # texture mapper
    0x04000000: "sssuuuuuusu",         # blend operation
    0x80000000: "sssuuuuuusuu",        # texture coordinator
}
DATA_DICTS = ("models", "textures", "luts", "materials", "shaders", "cameras", "lights", "fogs", "environments",
              "skeletal_anims", "material_anims", "visibility_anims", "camera_anims", "light_anims", "emitters")


class Cgfx:
    """a parsed CGFX: every field of the DATA block, the string table, the IMAG raw buffers"""

    def __init__(self, data):
        self.src = bytes(data)
        self.fields = {}          # offset -> (kind, size, value, note)
        self.objects = []         # (offset, kind, name)
        self.raws = []            # dicts: field (offset of the 'r' pointer), count_field, kind, data
        self.dicts = []           # (offset, [names])
        self.notes = {}           # semantic name -> field offset
        self._visited = set()
        self._str_targets = set()
        self._parse()

    # -- low level
    def _w(self, off):
        if not 0 <= off <= len(self.src) - 4:
            raise CgfxError(f"read outside the file at 0x{off:x}")
        return U32.unpack_from(self.src, off)[0]

    def _field(self, off, kind, note=None, size=4):
        if off in self.fields:
            if self.fields[off][0] != kind:
                raise CgfxError(f"0x{off:x} read as {self.fields[off][0]} and as {kind}")
            return self.fields[off][2]
        if kind == "x":
            v = bytes(self.src[off:off + size])
        elif size == 4:
            v = self._w(off)
        elif size == 2:
            v = struct.unpack_from("<H", self.src, off)[0]
        else:
            v = self.src[off:off + size]
        self.fields[off] = [kind, size, v, note]
        if note:
            self.notes[note] = off
        return v

    def _target(self, off, kind, note=None):
        """read a relative pointer; the absolute target or None"""
        v = self._field(off, kind, note)
        if v == 0:
            return None
        t = (off + v) & 0xFFFFFFFF if kind != "b" else off + struct.unpack("<i", U32.pack(v))[0]
        if not 0 <= t < len(self.src):
            raise CgfxError(f"pointer at 0x{off:x} leaves the file (0x{t:x})")
        return t

    def _str(self, off, note=None):
        t = self._target(off, "s", note)
        if t is None:
            return None
        if not self.str_lo <= t < self.str_hi or (t > self.str_lo and self.src[t - 1] != 0):
            raise CgfxError(f"string pointer at 0x{off:x} not at a string of the table")
        self._str_targets.add(t)
        return self.src[t:self.src.index(b"\0", t)].decode("ascii")

    def _words(self, off, spec, note=None):
        vals = []
        for i, k in enumerate(spec):
            o = off + 4 * i
            vals.append(self._str(o) if k == "s" else self._field(o, k))
        return vals

    def _once(self, off, kind):
        if (off, kind) in self._visited:
            return False
        self._visited.add((off, kind))
        return True

    def _header(self, off, typ, magic, kind):
        """type word, magic, revision, name, metadata (must be empty) -> name"""
        t = self._field(off, "u")
        if t != typ:
            raise CgfxError(f"{kind} at 0x{off:x}: type 0x{t:08x}, expected 0x{typ:08x}")
        if self._field(off + 4, "x", size=4) != magic:
            raise CgfxError(f"{kind} at 0x{off:x}: magic {self.src[off + 4:off + 8]!r}")
        self._field(off + 8, "u")
        name = self._str(off + 12)
        if self._field(off + 16, "u") or self._field(off + 20, "p"):
            raise CgfxError(f"{kind} at 0x{off:x}: metadata (not supported)")
        self.objects.append((off, kind, name))
        return name

    def _ptr_array(self, off, count, reader):
        for i in range(count):
            t = self._target(off + 4 * i, "p")
            if t is None:
                raise CgfxError(f"null entry in the pointer array at 0x{off:x}")
            reader(t)

    def _u32_array(self, off, count):
        return [self._field(off + 4 * i, "u") for i in range(count)]

    def _dict(self, off, reader):
        if not self._once(off, "DICT"):
            return
        self._field(off, "x", size=4)
        if self.src[off:off + 4] != b"DICT":
            raise CgfxError(f"no DICT at 0x{off:x}")
        size = self._field(off + 4, "u")
        count = self._field(off + 8, "u")
        if size != 12 + 16 * (count + 1):
            raise CgfxError(f"DICT at 0x{off:x}: size {size} for {count} entries")
        tree, names = [], []
        for i in range(count + 1):
            e = off + 12 + 16 * i
            rb = self._field(e, "u")
            left = self._field(e + 4, "h", size=2)
            right = self._field(e + 6, "h", size=2)
            tree.append((rb, left, right))
            if i == 0:
                if self._field(e + 8, "u") or self._field(e + 12, "u"):
                    raise CgfxError(f"DICT at 0x{off:x}: root node with a name/data")
                continue
            names.append(self._str(e + 8))
            t = self._target(e + 12, "p")
            if t is None:
                raise CgfxError(f"DICT at 0x{off:x}: entry without data")
            reader(t)
        if tree != build_dict_tree(names):
            raise CgfxError(f"DICT at 0x{off:x}: search tree differs from build_dict_tree({names})")
        self.dicts.append((off, names))

    def _raw(self, count_off, ptr_off, kind, note):
        n = self._field(count_off, "u")
        t = self._target(ptr_off, "r")
        if t is None or n == 0:
            raise CgfxError(f"empty raw buffer at 0x{ptr_off:x}")
        if not (self.imag_lo <= t and t + n <= self.imag_hi):        # review: was 'not a and b'
            raise CgfxError(f"raw buffer at 0x{ptr_off:x} outside IMAG")
        self.raws.append({"field": ptr_off, "count_field": count_off, "kind": kind, "at": t,
                          "data": self.src[t:t + n]})
        self.notes[note] = ptr_off

    # -- objects
    def _parse(self):
        s = self.src
        if s[:4] != b"CGFX" or s[4:6] != b"\xff\xfe":
            raise CgfxError("not a little-endian CGFX")
        hsize, = struct.unpack_from("<H", s, 6)
        rev, fsize, nblocks = struct.unpack_from("<3I", s, 8)
        if hsize != 0x14 or fsize != len(s) or nblocks != 2 or s[0x14:0x18] != b"DATA":
            raise CgfxError("CGFX header: size/blocks not as a banner (DATA + IMAG)")
        dsize = U32.unpack_from(s, 0x18)[0]
        self.imag_off = 0x14 + dsize
        if s[self.imag_off:self.imag_off + 4] != b"IMAG":
            raise CgfxError("no IMAG block after DATA")
        isize = U32.unpack_from(s, self.imag_off + 4)[0]
        if self.imag_off + isize != len(s):
            raise CgfxError("IMAG does not end the file")
        self.imag_lo, self.imag_hi = self.imag_off + 8, len(s)
        self.header = {"revision": rev}
        self._field(0, "x", size=4)
        self._field(4, "h", size=2)
        self._field(6, "h", size=2)
        for o in (8, 12, 16):
            self._field(o, "u")
        self._field(0x14, "x", size=4)
        self._field(0x18, "u")
        self._field(self.imag_off, "x", size=4)
        self._field(self.imag_off + 4, "u")
        # the string table: from the lowest string pointer to the last NUL before the IMAG padding
        self.str_lo = self._find_strings()
        end = self.imag_off
        while end > self.str_lo and s[end - 1] == 0:
            end -= 1
        self.str_hi = end + 1
        readers = {"models": self._cmdl, "textures": self._txob}
        for i, name in enumerate(DATA_DICTS):
            o = 0x1C + 8 * i
            n = self._field(o, "u")
            t = self._target(o + 4, "p")
            if n == 0 and t is None:
                continue
            if name not in readers:
                raise CgfxError(f"DATA has {n} {name} (not supported for a banner)")
            self._dict(t, readers[name])
        if min(self._str_targets) != self.str_lo:
            raise CgfxError("the string table does not start at the model's name")
        self._check_coverage()

    def _find_strings(self):
        """the string table starts at the first byte after the last object; found as the lowest target of a
        string-looking pointer: names are only read through _str, so take the 'COMMON' model name's DICT"""
        md = U32.unpack_from(self.src, 0x20)[0]
        dict_off = 0x20 + md
        name_ptr = dict_off + 12 + 16 + 8
        return name_ptr + U32.unpack_from(self.src, name_ptr)[0]

    def _cmdl(self, off):
        if not self._once(off, "CMDL"):
            return
        typ = self._w(off)
        if typ not in (0x40000092, 0x40000012):
            raise CgfxError(f"model type 0x{typ:08x}")
        self._header(off, typ, b"CMDL", "CMDL")
        self._words(off + 0x18, "uu")                                   # node flags, branch visible
        if self._field(off + 0x20, "u") or self._field(off + 0x24, "p"):
            raise CgfxError("model with child nodes (not supported)")
        n = self._field(off + 0x28, "u")
        t = self._target(off + 0x2C, "p")
        if n:
            self._dict(t, self._anim_group)
        self._words(off + 0x30, "f" * 33)                               # scale, rotation, translation, 2 x 3x4
        n = self._field(off + 0xB4, "u")
        self._ptr_array(self._target(off + 0xB8, "p"), n, self._mesh)
        n = self._field(off + 0xBC, "u")
        self._dict(self._target(off + 0xC0, "p"), self._mtob)
        n = self._field(off + 0xC4, "u")
        self._ptr_array(self._target(off + 0xC8, "p"), n, self._shape)
        if self._field(off + 0xCC, "u") or self._field(off + 0xD0, "p"):
            raise CgfxError("mesh node visibilities (not supported)")
        self._words(off + 0xD4, "uuu")                                  # flags, face culling, layer id
        if typ == 0x40000092:
            self._skeleton(self._target(off + 0xE0, "p"))

    def _anim_group(self, off):
        if not self._once(off, "AGRP"):
            return
        if self._field(off, "u") != 0x80000000:
            raise CgfxError(f"animation group type at 0x{off:x}")
        self._field(off + 4, "u")
        name = self._str(off + 8)
        self.objects.append((off, "AnimGroup", name))
        self._field(off + 12, "u")                                      # member type
        self._field(off + 16, "u")
        self._dict(self._target(off + 20, "p"), self._anim_element)
        n = self._field(off + 24, "u")
        t = self._target(off + 28, "p")
        self._field(off + 32, "u")                                      # evaluation timing
        if n:
            self._u32_array(t, n)

    def _anim_element(self, off):
        if not self._once(off, "AELM"):
            return
        typ = self._field(off, "u")
        if typ not in ANIM_ELEMENT:
            raise CgfxError(f"animation group element type 0x{typ:08x} at 0x{off:x}")
        vals = self._words(off + 4, ANIM_ELEMENT[typ])
        self.objects.append((off, f"AnimElement{typ:08x}", vals[0]))

    def _mesh(self, off):
        if not self._once(off, "MESH"):
            return
        self._header(off, 0x01000000, b"SOBJ", "Mesh")
        self._words(off + 0x18, "uu")                                   # shape index, material index
        self._target(off + 0x20, "b")                                   # parent model
        self._words(off + 0x24, "u" * 19)
        self._str(off + 0x70)
        self._words(off + 0x74, "uuu")

    def _mtob(self, off):
        if not self._once(off, "MTOB"):
            return
        self._header(off, 0x08000000, b"MTOB", "MTOB")
        self._field(off + 0x18, "u", "mtob.flags")
        self._field(off + 0x1C, "u", "mtob.texcoord_config")
        self._field(off + 0x20, "u", "mtob.translucency_kind")
        self._words(off + 0x24, "f" * 44)                               # 11 colours RGBA float
        self._words(off + 0xD4, "u" * 11)                               # the same as RGBA8
        self._words(off + 0x100, "u")                                   # colour command cache
        self._field(off + 0x104, "u", "mtob.polygon_offset")
        self._field(off + 0x108, "u", "mtob.face_culling")
        self._field(off + 0x10C, "f")
        self._field(off + 0x110, "u", "mtob.cmd_cull_value")             # PICA reg 0x040 value / header
        self._field(off + 0x114, "u", "mtob.cmd_cull_header")
        self._field(off + 0x118, "u", "mtob.depth_flags")                # bit 0 test, bit 1 write
        self._field(off + 0x11C, "u", "mtob.cmd_depth_value")            # PICA reg 0x107
        self._field(off + 0x120, "u", "mtob.cmd_depth_header")
        self._words(off + 0x124, "uu")
        self._field(off + 0x12C, "u", "mtob.blend_mode")
        self._words(off + 0x130, "ffff")                                 # blend colour
        self._words(off + 0x140, "u" * 6)                                # blend commands (reg 0x100..0x103)
        self._words(off + 0x158, "u" * 4)                                # stencil commands
        self._field(off + 0x168, "u", "mtob.used_texcoords")
        for i in range(3):                                               # texture coordinators
            b = off + 0x16C + 0x58 * i                                   # source, mapping, camera, transform
            self._words(b, "uuuu" + "fffff" + "u" + "f" * 12)            # type, scale/rotate/translate, flags, 3x4
        for i in range(4):
            t = self._target(off + 0x274 + 4 * i, "p")
            if t is not None:
                self._texmapper(t)
        self._shader_ref(self._target(off + 0x284, "p"))
        self._fragment_shader(self._target(off + 0x288, "p"))
        self._field(off + 0x28C, "u")
        if self._field(off + 0x290, "u") or self._field(off + 0x294, "p"):
            raise CgfxError("material shader parameters (not supported)")
        self._words(off + 0x298, "uu")                                   # light set, fog
        self._words(off + 0x2A0, "u" * 14)                               # hashes, unique id

    def _texmapper(self, off):
        if not self._once(off, "TMAP"):
            return
        if self._field(off, "u") != 0x80000000:
            raise CgfxError(f"texture mapper type at 0x{off:x}")
        self.objects.append((off, "TextureMapper", None))
        self._field(off + 4, "u")
        self._txob_ref(self._target(off + 8, "p"))
        self._sampler(self._target(off + 12, "p"))
        self._words(off + 16, "u" * 15)                                  # 14 command words + their byte count

    def _txob_ref(self, off):
        if not self._once(off, "TREF"):
            return
        self._header(off, 0x20000004, b"TXOB", "TextureReference")
        self.texture_path = self._str(off + 0x18, "tref.path")
        self._field(off + 0x1C, "u")

    def _sampler(self, off):
        if not self._once(off, "SMPL"):
            return
        if self._field(off, "u") != 0x80000000:
            raise CgfxError(f"sampler type at 0x{off:x}")
        self.objects.append((off, "Sampler", None))
        self._target(off + 4, "b")
        self._field(off + 8, "u", "sampler.min_filter")
        self._words(off + 12, "fffff")                                   # border colour, LOD bias

    def _shader_ref(self, off):
        if not self._once(off, "SREF"):
            return
        self._header(off, 0x80000001, b"SHDR", "ShaderReference")
        self.shader_path = self._str(off + 0x18)
        self._field(off + 0x1C, "u")

    def _fragment_shader(self, off):
        if not self._once(off, "FSHD"):
            return
        self.objects.append((off, "FragmentShader", None))
        self._words(off, "ffff" + "u" * 6)
        t = self._target(off + 0x28, "p")
        if t is not None and self._once(t, "LUTS"):
            if any(self._u32_array(t, 6)):
                raise CgfxError("fragment lighting LUTs (not supported)")
        self._words(off + 0x2C, "u" * 50)                                # 6 TexEnv stages x 7, alpha test etc.

    def _shape(self, off):
        if not self._once(off, "SHAP"):
            return
        self._header(off, 0x10000001, b"SOBJ", "Shape")
        self._field(off + 0x18, "u")
        bb = self._target(off + 0x1C, "p")
        self._words(off + 0x20, "fff")                                   # position offset
        nsub = self._field(off + 0x2C, "u")
        subs = self._target(off + 0x30, "p")
        self._field(off + 0x34, "u")                                     # base address
        nvb = self._field(off + 0x38, "u")
        vbs = self._target(off + 0x3C, "p")
        if self._field(off + 0x40, "p"):
            raise CgfxError("blend shapes (not supported)")
        if nsub != 1 or nvb != 1:
            raise CgfxError(f"shape with {nsub} sub-meshes and {nvb} vertex buffers (the banner writer needs 1+1)")
        # oriented bounding box
        if self._field(bb, "u") != 0x80000000:
            raise CgfxError("shape bounding box type")
        self._words(bb + 4, "f" * 15)
        self.notes["shape.bbox"] = bb
        self._ptr_array(subs, nsub, self._submesh)
        self._ptr_array(vbs, nvb, self._vertex_buffer)

    def _submesh(self, off):
        nb = self._field(off, "u")
        self.submesh_bones = self._u32_array(self._target(off + 4, "p"), nb)
        self._field(off + 8, "u", "submesh.skinning")
        nf = self._field(off + 12, "u")
        self._ptr_array(self._target(off + 16, "p"), nf, self._face)

    def _face(self, off):
        nd = self._field(off, "u")
        if nd != 1:
            raise CgfxError(f"{nd} face descriptors (the banner writer needs 1)")
        self._ptr_array(self._target(off + 4, "p"), nd, self._face_descriptor)
        nb = self._field(off + 8, "u")
        self._u32_array(self._target(off + 12, "p"), nb)

    def _face_descriptor(self, off):
        self._field(off, "u", "face.format")                             # GL_UNSIGNED_BYTE / _SHORT
        self._field(off + 4, "u", "face.flags")                          # u8 primitive mode, u8 visible
        self._raw(off + 8, off + 12, "index", "face.indices")
        self._words(off + 16, "u" * 7)

    def _vertex_buffer(self, off):
        if self._field(off, "u") != 0x40000002:
            raise CgfxError("vertex buffer is not interleaved")
        self.objects.append((off, "VertexBuffer", None))
        self._words(off + 4, "uuuu")                                     # usage, type, buffer obj, location
        self._raw(off + 20, off + 24, "vertex", "vb.data")
        self._words(off + 28, "uu")
        self._field(off + 36, "u", "vb.stride")
        n = self._field(off + 40, "u")
        arr = self._target(off + 44, "p")
        self.attributes = []
        for i in range(n):
            a = self._target(arr + 4 * i, "p")
            if self._field(a, "u") != 0x40000001:
                raise CgfxError("vertex attribute type")
            name, _, _, _, cnt, ptr, _, _, fmt, elems = self._words(a + 4, "u" * 10)
            if cnt or ptr:
                raise CgfxError("vertex attribute with its own data")
            scale = F32.unpack(U32.pack(self._field(a + 44, "f")))[0]
            ofs = self._field(a + 48, "u")
            self.attributes.append({"usage": name, "format": fmt, "elements": elems, "scale": scale, "offset": ofs})

    def _skeleton(self, off):
        if not self._once(off, "SKEL"):
            return
        self._header(off, 0x02000000, b"SOBJ", "Skeleton")
        n = self._field(off + 0x18, "u")
        self._dict(self._target(off + 0x1C, "p"), self._bone)
        self._bone(self._target(off + 0x20, "p"))
        self._words(off + 0x24, "uu")                                    # scaling rule, flags

    def _bone(self, off):
        if not self._once(off, "BONE"):
            return
        name = self._str(off)
        self.objects.append((off, "Bone", name))
        self._words(off + 4, "uuu")                                      # flags, index, parent index
        for o in range(off + 16, off + 32, 4):
            if self._field(o, "p"):
                raise CgfxError("bone hierarchy (the banner has one bone)")
        self._words(off + 32, "f" * 45)                                  # SRT, local, world, inverse world
        self._field(off + 0xD4, "u", "bone.billboard")
        if self._field(off + 0xD8, "u") or self._field(off + 0xDC, "p"):
            raise CgfxError("bone metadata")

    def _txob(self, off):
        if not self._once(off, "TXOB"):
            return
        self.texture_name = self._header(off, 0x20000011, b"TXOB", "ImageTexture")
        self._field(off + 0x18, "u", "txob.height")
        self._field(off + 0x1C, "u", "txob.width")
        self._field(off + 0x20, "u", "txob.gl_format")
        self._field(off + 0x24, "u", "txob.gl_type")
        self._field(off + 0x28, "u", "txob.mipmaps")
        self._words(off + 0x2C, "uu")
        self._field(off + 0x34, "u", "txob.pica_format")
        img = self._target(off + 0x38, "p")
        self._field(img, "u", "image.height")
        self._field(img + 4, "u", "image.width")
        self._raw(img + 8, img + 12, "texture", "image.data")
        self._field(img + 16, "u")
        self._field(img + 20, "u", "image.bpp")
        self._words(img + 24, "uu")

    def _check_coverage(self):
        covered = bytearray(len(self.src))
        for off, (kind, size, v, note) in self.fields.items():
            for i in range(off, off + size):
                if covered[i]:
                    raise CgfxError(f"field overlap at 0x{i:x}")
                covered[i] = 1
        for i in range(self.str_lo, self.str_hi):
            covered[i] = 1
        for r in self.raws:
            for i in range(r["at"], r["at"] + len(r["data"])):
                covered[i] = 1
        for i, c in enumerate(covered):
            if not c and self.src[i]:
                raise CgfxError(f"byte 0x{i:x} = 0x{self.src[i]:02x} not covered by any field")
        self.uncovered = covered.count(0)

    # ----------------------------------------------------------------------------------------- access / edit
    def get(self, note):
        return self.fields[self.notes[note]][2]

    def get_f(self, off):
        return F32.unpack(U32.pack(self.fields[off][2]))[0]

    def set(self, note, value):
        self.fields[self.notes[note]][2] = value & 0xFFFFFFFF

    def set_f(self, off, value):
        if self.fields[off][0] != "f":
            raise CgfxError(f"0x{off:x} is not a float field")
        self.fields[off][2] = U32.unpack(F32.pack(value))[0]

    def raw(self, kind):
        hits = [r for r in self.raws if r["kind"] == kind]
        if len(hits) != 1:
            raise CgfxError(f"{len(hits)} {kind} buffers")
        return hits[0]

    def summary(self):
        """the facts a banner check prints"""
        vb, ib, tx = self.raw("vertex"), self.raw("index"), self.raw("texture")
        stride = self.get("vb.stride")
        fmt = self.get("face.format")
        isz = {0x1401: 1, 0x1403: 2}[fmt]
        idx = [int.from_bytes(ib["data"][i:i + isz], "little") for i in range(0, len(ib["data"]), isz)]
        nverts = len(vb["data"]) // stride
        return {"objects": [(k, n) for _, k, n in self.objects], "vertices": nverts, "triangles": len(idx) // 3,
                "max_index": max(idx), "index_size": isz, "stride": stride,
                "texture": (self.get("txob.width"), self.get("txob.height"), self.get("txob.pica_format")),
                "texture_bytes": len(tx["data"]), "file_size": len(self.src), "dicts": [n for _, n in self.dicts],
                "uncovered_zero_bytes": self.uncovered}


# ------------------------------------------------------------------------------------------------------ writer
def _align(n, a):
    return (n + a - 1) // a * a


def encode(doc):
    """the CGFX bytes of a (possibly edited) Cgfx: the DATA block from its fields (same offsets), the string
    table as read, IMAG laid out again (index and vertex buffers after the 128-aligned start, 8-aligned; textures
    128-aligned; the order of the original file)"""
    data_end = doc.imag_off
    order = sorted(doc.raws, key=lambda r: r["at"])
    pos = data_end + 8
    if pos % 128:
        raise CgfxError("IMAG data does not start 128-aligned")
    placed = []
    for r in order:
        pos = _align(pos, 128 if r["kind"] == "texture" else 8)
        placed.append((r, pos))
        pos += len(r["data"])
    total = pos
    out = bytearray(total)
    out[doc.str_lo:doc.str_hi] = doc.src[doc.str_lo:doc.str_hi]
    for off, (kind, size, v, note) in doc.fields.items():
        if size == 4 and kind != "x":
            U32.pack_into(out, off, v)
        elif size == 2:
            struct.pack_into("<H", out, off, v)
        else:
            out[off:off + size] = v
    for r, at in placed:
        out[at:at + len(r["data"])] = r["data"]
        U32.pack_into(out, r["field"], at - r["field"])
        U32.pack_into(out, r["count_field"], len(r["data"]))
    U32.pack_into(out, 12, total)                                       # file size
    U32.pack_into(out, data_end + 4, total - data_end)                  # IMAG size
    return bytes(out)


# ---------------------------------------------------------------------------------------- RGBA4 tiled texture
def morton_index(x, y, width):
    """position of texel (x, y) (y from the top, as bannertool fills its banner texture) in PICA 8x8 tiles"""
    return (((y >> 3) * (width >> 3) + (x >> 3)) << 6) + ((x & 1) | ((y & 1) << 1) | ((x & 2) << 1) |
                                                          ((y & 2) << 2) | ((x & 4) << 2) | ((y & 4) << 3))


def rgba4_tiles(pixels, width, height, dither=True):
    """RGBA4444 texture bytes from rows of (r, g, b, a) 0..255 (row 0 = image top), bannertool's layout
    (its template texture is the same format; texcoord v = 1 - y / height).  dither: 4x4 ordered dither before
    the cut to 4 bits (the DS art has 5 bits per channel)."""
    bayer = (0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5)
    out = bytearray(2 * width * height)
    for y in range(height):
        row = pixels[y]
        for x in range(width):
            r, g, b, a = row[x]
            if dither:
                d = (bayer[(y & 3) * 4 + (x & 3)] + 0.5) / 16.0
                r, g, b = (min(15, int(c / 17.0 + d)) for c in (r, g, b))
            else:
                r, g, b = ((c + 8) // 17 for c in (r, g, b))
            v = r << 12 | g << 8 | b << 4 | (a + 8) // 17
            struct.pack_into("<H", out, 2 * morton_index(x, y, width), v)
    return bytes(out)


def rgba4_untile(data, width, height):
    """rows of (r, g, b, a) back from rgba4_tiles' bytes (checks, previews)"""
    rows = []
    for y in range(height):
        row = []
        for x in range(width):
            v = struct.unpack_from("<H", data, 2 * morton_index(x, y, width))[0]
            row.append(((v >> 12) * 17, (v >> 8 & 15) * 17, (v >> 4 & 15) * 17, (v & 15) * 17))
        rows.append(row)
    return rows


if __name__ == "__main__":
    import json
    import sys
    raw = open(sys.argv[1], "rb").read()
    if raw[:4] == b"CBMD":
        b = parse_bnr(raw)
        raw = b["cgfx"]["common"]
        if b["cwav"]:
            print("cwav", parse_cwav(b["cwav"]))
    c = Cgfx(raw)
    print(json.dumps(c.summary(), indent=1))
    print("round trip:", "identical" if encode(c) == raw else "DIFFERS")
