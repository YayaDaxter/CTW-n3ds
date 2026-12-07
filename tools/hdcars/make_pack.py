"""make_pack.py - hdcars.bin, the PSP car models for the port (builder/ctwbuild/hdcars.py does the work; the
builder calls the same code when the user gives the PSP image).  Standard library only.

    python3 -I tools/hdcars/make_pack.py ROM ISO OUT [--paint N] [--psp-pak GAME.PAK] [--check] [--ppm FILE]

  ROM        the user's DS ROM (game/rom/ctw.nds; any form builder/ctwbuild/rom.py accepts)
  ISO        the user's PSP image (.iso / .cso, USA); '-' with --psp-pak: an extracted GAME.PAK instead
  OUT        hdcars.bin (PRIVATE: made from both games' data - the user's SD card (sdmc:/3ds/ctw/hdcars.bin) or
             the user's own full .cia (romfs:/hdcars.bin), never a public build)
  --paint N  DS car palette index for the PSP body paint (texture 2, index 0) of every car; default: per car, the
             paint index its DS texture uses most (hdcars.ds_paint, docs/PSP_VISUALS.md section 5)
  --check    read OUT back and parse every list (triangle counts, the private 0x2C command, the atlas id)
  --ppm FILE the atlas drawn with the DS vehicle palette 0 (game.pak 15698), 4x, for a look

One line per vehicle: used, skipped (not class A: liveried, other bones, other scale) or REJECTED (class A but a
check failed: the reason).  Exit code 0 when the pack was written."""
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "builder"))
from ctwbuild import hdcars, iso, rom as romcheck   # noqa: E402


def main(argv):
    args, opt = [], {}
    it = iter(argv)
    for a in it:
        if a in ("--paint", "--psp-pak", "--ppm"):
            opt[a] = next(it, None)
        elif a == "--check":
            opt[a] = True
        else:
            args.append(a)
    if len(args) != 3:
        print(__doc__)
        return 2
    rom_path, iso_path, out = args
    paint = int(opt["--paint"]) if opt.get("--paint") else None
    rom = romcheck.load(rom_path)
    if isinstance(rom, tuple):
        rom = rom[0]
    dsp = hdcars.ds_pak_from_rom(rom)
    img = None
    if opt.get("--psp-pak"):
        pspp = hdcars.psp_pak_from_file(opt["--psp-pak"])
    else:
        img = iso.open_image(iso_path)
        pspp = hdcars.psp_pak_from_image(img)
    try:
        print("hdcars: paint index " + ("per car" if paint is None else str(paint)))
        data = hdcars.build(paint=paint, log=print, dsp=dsp, pspp=pspp)
        # (read while the image is open)
        ppm_atlas = hdcars.make_atlas(pspp, hdcars.PAINT_DEFAULT if paint is None else paint) \
            if opt.get("--ppm") else None
    finally:
        if img:
            img.close()
    if data is None:
        print("hdcars: no car passed - nothing written")
        return 1
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_bytes(data)
    n = struct.unpack_from("<I", data, 8)[0]
    print(f"hdcars: {n} models, {len(data)} bytes -> {out}")
    if opt.get("--check"):
        paint2, atl, models = hdcars.read_pack(data)
        ok = 1
        for m in models:
            cmds, tris, bad = hdcars.parse_list(m["words"])
            xt = [p[0] for c, p in cmds if c == hdcars.CMD_XTEX]
            good = not bad and xt == [m["atlas"]] and cmds[0] == (0x2A, [hdcars.TEX_PARAM])
            ok &= good
            print(f"  check {m['name']:12s} DS {m['ds_res']}: {len(m['words'])} words, {len(tris)} triangles, "
                  f"atlas {xt}{'' if good else '  BAD'}")
        print("hdcars: check " + ("ok" if ok else "FAILED"))
        if not ok:
            return 1
    if opt.get("--ppm"):
        pal = struct.unpack_from("<16H", dsp.res(hdcars.DS_VEH_PAL), 0)
        atlas = ppm_atlas
        s = 4
        with open(opt["--ppm"], "wb") as f:
            f.write(b"P6\n%d %d\n255\n" % (hdcars.ATLAS_W * s, hdcars.ATLAS_H * s))
            for y in range(hdcars.ATLAS_H * s):
                row = bytearray()
                for x in range(hdcars.ATLAS_W * s):
                    c = pal[atlas[(y // s) * hdcars.ATLAS_W + x // s]]
                    row += bytes(((c & 31) * 255 // 31, ((c >> 5) & 31) * 255 // 31, ((c >> 10) & 31) * 255 // 31))
                f.write(row)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
