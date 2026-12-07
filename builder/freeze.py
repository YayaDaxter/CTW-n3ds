"""freeze.py ROM CTW_PREP_BIN RECIPE_JSON  (dev only: needs the ROM and mkimg.py's output)

Splits ctw_prep.bin into what is ours and what is the game's: writes builder/data/prep_recipe.json with our bytes
as literals (patch code, stubs, tables, the adjusted cBoom word) and every byte that comes from the game as a
reference (pristine image address, overlay id + offset, shadow granule).  Then applies the recipe to the ROM
(ctwbuild/recipe.py, what the builder does on the user's computer) and fails unless the result is ctw_prep.bin
byte for byte.  Pure standard library, like ctwbuild.

Test30: the builder's public half must never carry game bytes; this split is what makes the recipe publishable,
and the equivalence check on every build (build.sh) keeps the builder path identical to the dev build."""
import hashlib
import json
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from ctwbuild import nds, recipe as rcp, rom as romcheck   # noqa: E402

OVL_TAB_OFF = 0x3000            # mkimg.py OVL_TAB - TRAMP_BASE: u32 count, count x {idx, ovl, size, fnv, code[12], patch[12]}
ZERO_MIN = 8                    # zero runs of our literals at least this long are written as {"zero": n}


def literal(b):
    """our bytes -> pieces (long zero runs compressed)"""
    out = []
    i = 0
    while i < len(b):
        if b[i] == 0:
            j = i
            while j < len(b) and b[j] == 0:
                j += 1
            if j - i >= ZERO_MIN:
                out.append({"zero": j - i})
                i = j
                continue
        j = i
        while j < len(b):
            if b[j] == 0:
                k = j
                while k < len(b) and b[k] == 0 and k - j < ZERO_MIN:
                    k += 1
                if k - j >= ZERO_MIN:
                    break
                j = k
                continue
            j += 1
        out.append(b[i:j].hex())
        i = j
    return out


def against(data, ref):
    """pieces of 'data' compared with the game's bytes 'ref' at the same address: equal runs are references"""
    out = []
    i = 0
    n = len(data)
    while i < n:
        j = i
        if data[i] == ref[i]:
            while j < n and data[j] == ref[j]:
                j += 1
            out.append(j - i)
        else:
            while j < n and data[j] != ref[j]:
                j += 1
            out += literal(data[i:j])
        i = j
    return out


def tramp_pieces(seg_addr, data, head, rom):
    """the tramp area is ours, except the first 12 bytes of every overlay function in the overlay table (the
    runtime compares them with what a ROM read brings): those become overlay references"""
    spans = []                                          # (offset in data, n, piece)
    o = OVL_TAB_OFF
    if o + 4 <= len(data):
        count = struct.unpack_from("<I", data, o)[0]
        for k in range(count):
            e = o + 4 + 40 * k
            idx, ovl_id = struct.unpack_from("<2I", data, e)
            fa = head["funcs_addr"] + 16 * idx - seg_addr
            start = struct.unpack_from("<I", data, fa)[0] & ~1
            base, ob = nds.overlay_bytes(rom, ovl_id)
            off = start - base
            if ob[off:off + 12] != data[e + 16:e + 28]:
                raise SystemExit(f"freeze: overlay table entry {k}: code bytes are not overlay {ovl_id}+{off:#x}")
            spans.append((e + 16, 12, {"ovl": ovl_id, "off": off, "n": 12}))
    out = []
    pos = 0
    for s, n, p in sorted(spans, key=lambda x: x[0]):
        out += literal(data[pos:s])
        out.append(p)
        pos = s + n
    out += literal(data[pos:])
    return out


def dump(recipe):
    """one segment / patch per line: reviewable diffs when a patch changes"""
    lines = ["{"]
    keys = list(recipe)
    for i, k in enumerate(keys):
        comma = "," if i < len(keys) - 1 else ""
        v = recipe[k]
        if k in ("segments", "patches") and v:
            lines.append(f'  "{k}": [')
            for j, e in enumerate(v):
                lines.append("    " + json.dumps(e, separators=(",", ":")) + ("," if j < len(v) - 1 else ""))
            lines.append("  ]" + comma)
        else:
            lines.append(f"  {json.dumps(k)}: {json.dumps(v)}{comma}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def main():
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    rom = romcheck.load(sys.argv[1])
    info = romcheck.verify(rom)
    prep = Path(sys.argv[2]).read_bytes()
    out_path = Path(sys.argv[3])
    p = rcp.parse_prep(prep)
    head = p["head"]
    img = nds.Image(rom)
    segments = []
    for a, d in p["segments"]:
        pieces = tramp_pieces(a, d, head, rom) if a == head["tramp_base"] else against(d, img.read(a, len(d)))
        segments.append({"addr": f"{a:#010x}", "size": len(d), "data": pieces})
    patches = [{"addr": f"{a:#010x}", "size": len(d), "data": against(d, img.read(a, len(d)))}
               for a, d in p["patches"]]
    # a granule is read after the HLE / constant patches went in (mkimg.py), so one that also holds such a patch
    # carries some of our bytes: [granule, pieces]; the rest is just the granule number
    shadow = []
    for g, d in p["shadow"]:
        ref = img.read(img.BASE + 16 * g, 16)
        shadow.append(g if ref == d else [g, against(d, ref)])
    recipe = {
        "format": rcp.FORMAT,
        "version": rcp.FORMAT_VERSION,
        "note": "ctw_prep.bin = this recipe applied to the user's ROM (builder/ctwbuild/recipe.py); our bytes only",
        "rom": {"game_code": info["game_code"], "revision": info["revision"], "sha1": info["sha1_full_size"],
                "size": romcheck.EXPECT["size"]},
        "output": {"size": len(prep), "sha256": hashlib.sha256(prep).hexdigest(), "prep_version": head["version"]},
        "head": p["head_bytes"].hex(),
        "fixups": p["fix_bytes"].hex(),
        "shadow": shadow,
        "segments": segments,
        "patches": patches,
    }
    text = dump(recipe)
    again = rcp.apply(json.loads(text), rom)
    if again != prep:
        n = sum(1 for x, y in zip(again, prep) if x != y) + abs(len(again) - len(prep))
        raise SystemExit(f"freeze: the recipe does not reproduce {sys.argv[2]} ({n} bytes differ)")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    old = out_path.read_text(encoding="utf-8") if out_path.exists() else None
    if old != text:
        out_path.write_text(text, encoding="utf-8")
    lit = sum(len(b) for _, b in rcp.literal_runs(recipe))
    print(f"freeze: {len(segments)} segments, {len(patches)} patches, {len(recipe['shadow'])} shadow granules, "
          f"{lit:,} literal bytes -> {out_path} ({len(text):,} bytes{', unchanged' if old == text else ''}); "
          f"apply == {Path(sys.argv[2]).name}")


if __name__ == "__main__":
    main()
