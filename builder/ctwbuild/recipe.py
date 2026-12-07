"""prep_recipe.json + the user's ROM -> ctw_prep.bin (the prepared guest image romfs:/ctw_prep.bin, made in the dev
tree by game/engine/tools/mkimg.py).  apply() must give mkimg's output byte for byte; build.sh checks that on
every build (tools/rebuild_all.py step 'recipe-equal').

ctw_prep.bin (little endian, mkimg.py):
    head      'CTWP', version, entry_pc, entry_sp, nseg, npatch, nshadow, nfix, nfuncs, funcs_addr, tramp_base,
              tramp_size  [version 2: + rom_code, rom_rev, arm9_off, arm9_size, arm9_crc32, header_crc16]
    nseg   x {addr, size, offset}     segments (the game's ARM9 image with the adjusted cBoom word; our tramp area)
    npatch x {addr, size, offset}     our entry patches, applied over the segments
    nshadow x {granule, 16 bytes}     the game's original bytes under the interpreter entry patches
    nfix   x {addr, kind}             stub words the runtime fills with its entry points
    payload                           segment data, then patch data, in table order

The recipe (JSON, keyed by guest address only, no symbol names):
    head, fixups   hex: our bytes
    segments[], patches[]   {"addr": "0x...", "size": n, "data": [piece, ...]}, a piece is
        int n                         n bytes of the pristine game image at the current address (a reference)
        "hex"                         our bytes (literal)
        {"zero": n}                   n zero bytes of ours (literal, compressed)
        {"ovl": id, "off": o, "n": n} n bytes of ARM9 overlay 'id' from offset o (a reference)
    shadow   [granule | [granule, [piece, ...]], ...]   16 bytes at 0x01FF8000 + 16 * granule: the pristine image (a
                                      reference), or pieces when one of our HLE patches shares the granule
Nothing of the game is in the recipe; its literals are checked by builder/tests/test_no_rom_content.py."""
import hashlib
import json
import struct

from . import boom, nds, rom as romcheck

MAGIC = b"CTWP"
HEAD_V1 = struct.Struct("<4s11I")
HEAD_V2_EXTRA = struct.Struct("<6I")
FORMAT = "ctw-prep-recipe"
FORMAT_VERSION = 1


class RecipeError(Exception):
    pass


def head_size(version):
    if version == 1:
        return HEAD_V1.size
    if version == 2:
        return HEAD_V1.size + HEAD_V2_EXTRA.size
    raise RecipeError(f"ctw_prep.bin version {version} unknown")


def parse_head(b):
    if b[:4] != MAGIC:
        raise RecipeError("not a ctw_prep.bin (magic)")
    f = HEAD_V1.unpack_from(b)
    h = dict(zip(("magic", "version", "entry_pc", "entry_sp", "nseg", "npatch", "nshadow", "nfix", "nfuncs",
                  "funcs_addr", "tramp_base", "tramp_size"), f))
    if h["version"] >= 2:
        h.update(zip(("rom_code", "rom_rev", "arm9_off", "arm9_size", "arm9_crc32", "header_crc16"),
                     HEAD_V2_EXTRA.unpack_from(b, HEAD_V1.size)))
    h["size"] = head_size(h["version"])
    return h


def parse_prep(b):
    """the tables and blobs of a ctw_prep.bin; raises when its layout is not the one mkimg writes"""
    h = parse_head(b)
    q = h["size"]
    segs, patches, shadow, fix = [], [], [], []
    for _ in range(h["nseg"]):
        segs.append(struct.unpack_from("<3I", b, q))
        q += 12
    for _ in range(h["npatch"]):
        patches.append(struct.unpack_from("<3I", b, q))
        q += 12
    for _ in range(h["nshadow"]):
        g = struct.unpack_from("<I", b, q)[0]
        shadow.append((g, b[q + 4:q + 20]))
        q += 20
    fix_bytes = b[q:q + 8 * h["nfix"]]
    q += 8 * h["nfix"]
    pos = q
    for a, n, o in segs + patches:                       # mkimg: payload = segment data, then patch data
        if o != pos:
            raise RecipeError(f"payload of {a:#x} at {o:#x}, expected {pos:#x}: not mkimg's layout")
        pos += n
    if pos != len(b):
        raise RecipeError(f"ctw_prep.bin has {len(b) - pos} bytes after the payload")
    gs = [g for g, _ in shadow]
    if gs != sorted(gs):
        raise RecipeError("shadow granules not sorted")
    return {"head": h, "head_bytes": b[:h["size"]],
            "segments": [(a, b[o:o + n]) for a, n, o in segs],
            "patches": [(a, b[o:o + n]) for a, n, o in patches],
            "shadow": shadow, "fix_bytes": fix_bytes}


def layout(head_bytes, segments, patches, shadow, fix_bytes):
    """mkimg.py's file layout: head, tables, payload"""
    h = parse_head(head_bytes)
    if (h["nseg"], h["npatch"], h["nshadow"], h["nfix"]) != (len(segments), len(patches), len(shadow),
                                                               len(fix_bytes) // 8):
        raise RecipeError("recipe tables do not match the counts in its header")
    hsize = len(head_bytes) + 12 * len(segments) + 12 * len(patches) + 20 * len(shadow) + len(fix_bytes)
    seg_tab = bytearray()
    patch_tab = bytearray()
    payload = bytearray()
    for a, d in segments:
        seg_tab += struct.pack("<3I", a, len(d), hsize + len(payload))
        payload += d
    for a, d in patches:
        patch_tab += struct.pack("<3I", a, len(d), hsize + len(payload))
        payload += d
    sh_tab = b"".join(struct.pack("<I", g) + d for g, d in sorted(shadow))
    return bytes(head_bytes) + bytes(seg_tab) + bytes(patch_tab) + sh_tab + bytes(fix_bytes) + bytes(payload)


def _expand(pieces, addr, size, img, ovl):
    out = bytearray()
    for p in pieces:
        a = addr + len(out)
        if isinstance(p, int):
            out += img.read(a, p)
        elif isinstance(p, str):
            out += bytes.fromhex(p)
        elif "zero" in p:
            out += bytes(p["zero"])
        elif "ovl" in p:
            data = ovl(p["ovl"])
            if p["off"] + p["n"] > len(data):
                raise RecipeError(f"overlay {p['ovl']} reference outside the overlay")
            out += data[p["off"]:p["off"] + p["n"]]
        else:
            raise RecipeError(f"unknown recipe piece {p!r}")
    if len(out) != size:
        raise RecipeError(f"block {addr:#x}: {len(out)} bytes from the recipe, expected {size}")
    return bytes(out)


def check_boom(rom, img, segments, patches):
    """the cBoom reference word in the output must balance the sum of the patched image (see boom.py)"""
    rng = boom.summed_range(rom, img.rd32)
    if rng is None:
        raise RecipeError("cBoom checksum code not recognised in this ROM")
    ram = bytearray(img.ram)
    for a, d in patches:
        ram[a - img.BASE:a - img.BASE + len(d)] = d
    s0 = boom.word_sum(img.ram, img.BASE, *rng)
    s1 = boom.word_sum(ram, img.BASE, *rng)
    want = boom.adjusted_reference(img.rd32(boom.BOOM_EXPECT), s0, s1)
    for a, d in segments:
        if a <= boom.BOOM_EXPECT < a + len(d):
            got = struct.unpack_from("<I", d, boom.BOOM_EXPECT - a)[0]
            if got != want:
                raise RecipeError(f"cBoom reference {got:#010x}, the patches need {want:#010x}")
            return want
    raise RecipeError("no segment holds the cBoom reference word")


def apply(recipe, rom, verify_rom=True):
    """the ctw_prep.bin bytes"""
    if recipe.get("format") != FORMAT or recipe.get("version") != FORMAT_VERSION:
        raise RecipeError("not a prep recipe of this builder version")
    if verify_rom:
        romcheck.verify(rom, recipe.get("rom"))
    img = nds.Image(rom)
    cache = {}

    def ovl(i):
        if i not in cache:
            cache[i] = nds.overlay_bytes(rom, i)[1]
        return cache[i]

    segments = [(int(s["addr"], 16), _expand(s["data"], int(s["addr"], 16), s["size"], img, ovl))
                for s in recipe["segments"]]
    patches = [(int(s["addr"], 16), _expand(s["data"], int(s["addr"], 16), s["size"], img, ovl))
               for s in recipe["patches"]]
    shadow = [(g, img.read(img.BASE + 16 * g, 16)) if isinstance(g, int) else
              (g[0], _expand(g[1], img.BASE + 16 * g[0], 16, img, ovl)) for g in recipe["shadow"]]
    out = layout(bytes.fromhex(recipe["head"]), segments, patches, shadow, bytes.fromhex(recipe["fixups"]))
    check_boom(rom, img, segments, patches)
    want = recipe.get("output", {})
    if want.get("size") is not None and len(out) != want["size"]:
        raise RecipeError(f"output {len(out)} bytes, the recipe says {want['size']}")
    if want.get("sha256") and hashlib.sha256(out).hexdigest() != want["sha256"]:
        raise RecipeError("the output does not have the SHA-256 the recipe was made with")
    return out


def load(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def literal_runs(recipe):
    """[(where, bytes)] of every literal of the recipe (what test_no_rom_content checks); hex and zero pieces next
    to each other are one run, so a window across a compressed zero run is checked too"""
    out = [("head", bytes.fromhex(recipe["head"])), ("fixups", bytes.fromhex(recipe["fixups"]))]
    shadow = [{"addr": f"{0x01FF8000 + 16 * g[0]:#010x}", "data": g[1]} for g in recipe["shadow"]
              if not isinstance(g, int)]
    for kind, blocks in (("segments", recipe["segments"]), ("patches", recipe["patches"]), ("shadow", shadow)):
        for s in blocks:
            run = bytearray()
            addr = int(s["addr"], 16)
            pos = 0
            start = 0
            for p in s["data"] + [0]:
                if isinstance(p, str) or (isinstance(p, dict) and "zero" in p):
                    if not run:
                        start = pos
                    run += bytes.fromhex(p) if isinstance(p, str) else bytes(p["zero"])
                    pos += len(bytes.fromhex(p)) if isinstance(p, str) else p["zero"]
                    continue
                if run:
                    out.append((f"{kind} {addr + start:#010x}", bytes(run)))
                    run = bytearray()
                pos += p if isinstance(p, int) else p.get("n", 0)
    return out
