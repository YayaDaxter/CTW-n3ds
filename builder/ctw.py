"""ctw.py - command line of the builder (pure standard library; what the future Tk window will call).

    ctw.py rom ROM [OUT]                   identify and verify the ROM (EU YGXP rev 0, header CRC16, SHA-1; .nds,
                                           .zip, trimmed; decrypted or encrypted secure area: rom.py normalise);
                                           OUT: write it in the form the port uses (full size, SHA-1 17f1d2ce...)
    ctw.py rom-delta ENCRYPTED PLAIN OUT   dev only: builder/data/rom_delta.bin from the two forms of the dump
    ctw.py apply RECIPE ROM OUT [--same FILE]
                                           ROM + prep_recipe.json -> ctw_prep.bin; --same: fail unless OUT == FILE
                                           byte for byte (build.sh: the builder path gives mkimg.py's file)
    ctw.py splash ROM OUT [--ppm FILE]     verify the ROM, write the boot screen's splash.bin (the game's briefcase
                                           picture, SHA-256 checked; private); --ppm: also a PPM of it
    ctw.py cia ROM ELF OUT --id ID [--romfs DIR] [--rsf FILE] [--banner FILE] [--logo FILE] [--tag TAG] [--emu]
                                           the .cia (ctwbuild/cia.py): icon + 2D banner from the briefcase picture,
                                           or the given .bnr if that file exists; the given launch logo (makerom
                                           -logo; else the RSF's); makerom -target t (private)
    ctw.py exheader CIA [--elf ELF] [--end ADDR] [--id ID] [--svc N,N] [--logo FILE]
                                           check the CIA's exheader (ctwbuild/exheader.py): segments == the ELF,
                                           data+bss end, 124 MB, 804 MHz + L2, core 2, SVCs, services, SD access,
                                           save data size 2 MB (ctw.rsf);
                                           --logo: the ExeFS 'logo' is that file byte for byte
    ctw.py logo OUT --makerom EXE [--frames N] [--png DIR]
                                           the black launch logo (ctwbuild/logo.py): makerom's homebrew logo
                                           (SHA-256 checked) with black ETC1 textures and N-frame animations
                                           (default 2, 0 = as makerom's); checked against the original (private:
                                           built from makerom's asset); --png: the textures as PNG
    ctw.py banner ROM OUT --bannertool EXE [--silent] [--keep DIR] [--optional]
                                           verify the ROM, write the HOME-menu banner (3D briefcase, banner.py; the
                                           .bnr is private); --keep: also the CGFX, WAV, PNG previews; --optional:
                                           without bannertool remove OUT and succeed (the CIA then has no banner)
    ctw.py build --nds F [--iso F] [--mod DIR] [--stations 30,31,..] [--dsp F] [--test] [--starter-save]
                 --out DIR [--tag TAG] [--keep-work] [--jobs N] [--emu-elf ELF]
                                           the whole builder (ctwbuild/build.py; the window builder/app/ runs the
                                           same): the user's .nds (any accepted form), optionally the PSP .iso /
                                           .cso (music, PSP stations a30..a35) and the radio mod folder (stations
                                           a36..a46 by fixed slot; --stations: the extra stations wanted, default
                                           every tested one whose source is given) -> one self-contained
                                           OUT/CTW-port-TAG[-psp][-stN][-save][-test].cia + its .txt
                                           (romfs:/product.txt; an existing name gets " (2)"...: never overwrites).
                                           --starter-save (for checking only): our 100 % save
                                           (builder/data/seed_save_100.sav, private) goes in as romfs:/ctw.sav; the
                                           game starts from it when the title has no save yet.  --kind is gone
                                           (--kind full is accepted, small refused).  --emu-elf (dev only, not in
                                           the app): pack that ELF (game/port3ds/ctw-port-emu.elf) with the emulator
                                           title id 0xC7A34, data end 0x07001000, name ...-emu.cia, for Azahar.
                                           Messages are Russian (for the user).  Needs no devkitARM.
    ctw.py stations [--iso F] [--mod DIR]  the extra stations the builder knows, and which of them the given
                                           sources offer (slot, name, source, size)
    ctw.py bundle OUT [--tag TAG] [--platform mac|win|linux] [--public] [--tools DIR]
                                           the release folder (ctwbuild/bundle.py): the builder, its window, our
                                           ELF, recipe, rsf, icons, the tools and the launcher of that platform
                                           (default: this system; tools of another platform from --tools DIR) in
                                           one folder that works when moved elsewhere (private: holds
                                           rom_delta.bin; third-party tools inside, see docs/BUILDER.md).
                                           --public: a folder to give away - never rom_delta.bin, the starter
                                           save, mod audio or the working note BUILDER_RU.md; tools from --tools
                                           only (never the project's own), a GPL ffmpeg is left out; this
                                           computer's paths inside it are reported
    ctw.py selfcheck                       the builder's tools tried without a ROM (ctwbuild/selfcheck.py): makerom,
                                           bannertool, dspenc found (ffmpeg optional: is it there, does it decode
                                           ATRAC3+), an SMDH made, a tiny CIA made from our ELF and its exheader
                                           checked, dspenc's output for a fixed signal against a pinned SHA-256
    ctw.py api                             the Mac app's engine (ctwbuild/api.py): one JSON request on stdin
                                           ({"cmd": "env" | "describe" | "build", ...}), JSON Lines on stdout
    ctw.py app OUT [--tag TAG] [--stations default|all|none] [--mod DIR] [--zip]
                                           the Mac app (ctwbuild/macapp.py): OUT/CTW Builder.app (SwiftUI window,
                                           builder/macapp/*.swift; the engine, our ELF, the tools, the radio mod's
                                           .at3 files of the chosen stations, sha1-checked against the private
                                           profiles/mod.local.json - without that file only --stations none)
                                           + ПРОЧТИ.txt, BUILDER_RU.md; --zip: also OUT/CTW-Builder-TAG.zip.
                                           Needs macOS with the Command Line Tools, game/port3ds/ctw-port.elf and
                                           tools/ctr/makerom + bannertool.  Private like the release folder
                                           (rom_delta.bin, GPL ffmpeg, the third-party mod audio)
Exit code 0 = ok, 1 = a check failed (the message says which)."""
import hashlib
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ctwbuild import banner, cgfx, cia, exheader, logo, recipe as rcp, rom as romcheck, splash, wad   # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def opts(argv, names):
    """({name: value}, positionals) of '--name value' options; a name mapped to None is a flag (value True)"""
    got, pos, i = {}, [], 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--") and a[2:] in names:
            if names[a[2:]] is None:
                got[a[2:]] = True
                i += 1
                continue
            if i + 1 >= len(argv):
                raise SystemExit(f"{a} needs a value")
            got[a[2:]] = argv[i + 1]
            i += 2
            continue
        pos.append(a)
        i += 1
    return got, pos


def main(argv):
    if len(argv) in (2, 3) and argv[0] == "rom":
        raw = romcheck.load_raw(argv[1])
        was = romcheck.form(raw) if len(raw) >= 0x8000 else "unknown"
        rom, steps = romcheck.normalise(raw)
        info = romcheck.verify(rom)
        print(f"ROM ok: {info['game_code']} rev {info['revision']}, header CRC16 {info['header_crc16']}, "
              f"{info['size']:,} bytes{' (trimmed)' if info['trimmed'] else ''}, SHA-1 {info['sha1_full_size']}")
        print(f"  input form: {was}" + ("; converted in memory: " + "; ".join(steps) if steps else
                                        " (already the form the port uses)"))
        if len(argv) == 3:
            out = Path(argv[2])
            if out.exists() and out.resolve() == Path(argv[1]).resolve():
                print("FAILED: OUT is the input file; give another name")
                return 1
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(romcheck.padded(rom))
            sha = hashlib.sha1(out.read_bytes()).hexdigest()
            if sha != romcheck.EXPECT["sha1"]:
                print(f"FAILED: {out} was written with SHA-1 {sha}")
                return 1
            print(f"  written {out} ({out.stat().st_size:,} bytes, SHA-1 ok): the ROM the port uses (private)")
        return 0
    if len(argv) == 4 and argv[0] == "rom-delta":
        d = romcheck.make_delta(romcheck.load_raw(argv[1]), romcheck.load_raw(argv[2]))
        Path(argv[3]).write_bytes(d)
        print(f"ROM delta -> {argv[3]} ({len(d)} bytes; private: derived from the ROM)")
        return 0
    if len(argv) >= 4 and argv[0] == "apply":
        recipe = rcp.load(argv[1])
        out = rcp.apply(recipe, romcheck.load(argv[2]))
        Path(argv[3]).parent.mkdir(parents=True, exist_ok=True)
        Path(argv[3]).write_bytes(out)
        msg = f"recipe applied -> {argv[3]} ({len(out):,} bytes, SHA-256 ok)"
        if "--same" in argv:
            ref = Path(argv[argv.index("--same") + 1])
            if ref.read_bytes() != out:
                print(f"FAILED: {argv[3]} differs from {ref}: the builder would not give this build's image")
                return 1
            msg += f", byte-identical to {ref}"
        print(msg)
        return 0
    if len(argv) >= 3 and argv[0] == "splash" and not argv[2].startswith("--") and (
            "--ppm" not in argv or argv.index("--ppm") + 1 < len(argv)):
        rom = romcheck.load(argv[1])
        romcheck.verify(rom)
        out = splash.build(rom)
        sha = hashlib.sha256(out).hexdigest()
        if sha != splash.SHA256:
            print(f"FAILED: splash.bin SHA-256 {sha}, expected {splash.SHA256}")
            return 1
        Path(argv[2]).parent.mkdir(parents=True, exist_ok=True)
        Path(argv[2]).write_bytes(out)
        msg = f"splash -> {argv[2]} ({len(out):,} bytes, SHA-256 ok)"
        if "--ppm" in argv:
            ppm = Path(argv[argv.index("--ppm") + 1])
            ppm.write_bytes(splash.ppm(out))
            msg += f", picture {ppm}"
        print(msg)
        return 0
    if argv and argv[0] == "cia":
        o, pos = opts(argv[1:], {"id": "", "romfs": "", "rsf": "", "banner": "", "logo": "", "tag": "",
                                     "emu": None})
        if len(pos) == 3 and "id" in o:
            rom = romcheck.load(pos[0])
            romcheck.verify(rom)
            for line in cia.build(rom, pos[1], pos[2], int(o["id"], 0),
                                  o.get("romfs", ROOT / "game/port3ds/romfs"),
                                  o.get("rsf", ROOT / "builder/data/ctw.rsf"), ROOT / "tools/ctr",
                                  banner=o.get("banner") or None, logo=o.get("logo") or None,
                                  tag=o.get("tag", "dev"), emu=o.get("emu", False)):
                print(line)
            return 0
    if argv and argv[0] == "exheader":
        o, pos = opts(argv[1:], {"elf": "", "end": "", "id": "", "svc": "", "logo": ""})
        if len(pos) == 1:
            info = exheader.parse(Path(pos[0]).read_bytes())
            print(exheader.describe(info))
            uid = int(o["id"], 0) if "id" in o else None
            bad = exheader.check(info, elf=o.get("elf"), end=int(o["end"], 0) if "end" in o else None,
                                 program_id=None if uid is None else 0x0004000000000000 | uid << 8,
                                 extra_svcs=[int(x, 0) for x in o["svc"].split(",")] if o.get("svc") else ())
            if "logo" in o:
                why = logo.exefs_logo_check(Path(pos[0]).read_bytes(), Path(o["logo"]).read_bytes())
                bad += [f"launch logo: {why}"] if why else []
            for b in bad:
                print(f"FAILED: {b}")
            if not bad:
                print("exheader ok" + (f" (segments equal {o['elf']})" if "elf" in o else "")
                      + (f" (ExeFS logo equals {o['logo']})" if "logo" in o else ""))
            return 1 if bad else 0
    if argv and argv[0] == "logo":
        o, pos = opts(argv[1:], {"makerom": "", "frames": "", "png": ""})
        if len(pos) == 1 and "makerom" in o:
            return logo_cmd(Path(pos[0]), o["makerom"], int(o.get("frames", logo.FRAMES)), o.get("png"))
    if len(argv) >= 3 and argv[0] == "banner" and not argv[2].startswith("--"):
        return banner_cmd(argv)
    if argv and argv[0] == "build":
        o, pos = opts(argv[1:], {"nds": "", "iso": "", "mod": "", "stations": "", "dsp": "", "kind": "", "out": "",
                                 "tag": "", "jobs": "", "keep-work": None, "test": None, "emu-elf": "",
                                 "starter-save": None})
        if not pos and "nds" in o and "out" in o:
            return build_cmd(o)
    if argv and argv[0] == "stations":
        o, pos = opts(argv[1:], {"iso": "", "mod": ""})
        if not pos:
            return stations_cmd(o)
    if argv == ["api"]:
        from ctwbuild import api
        return api.main()
    if argv and argv[0] == "app":
        o, pos = opts(argv[1:], {"tag": "", "stations": "", "mod": "", "zip": None})
        if len(pos) == 1 and o.get("stations", "default") in ("default", "all", "none"):
            from ctwbuild import macapp
            try:
                for line in macapp.make(pos[0], tag=o.get("tag"), stations=o.get("stations", "default"),
                                        mod=o.get("mod"), zip_it=o.get("zip", False)):
                    print(line)
            except macapp.AppError as e:
                print(f"FAILED: {e}")
                return 1
            return 0
    if argv and argv[0] == "bundle":
        o, pos = opts(argv[1:], {"tag": "", "platform": "", "tools": "", "public": None})
        if len(pos) == 1:
            from ctwbuild import bundle
            try:
                for line in bundle.make(pos[0], tag=o.get("tag"), platform=o.get("platform"),
                                        public=o.get("public", False), tools_dir=o.get("tools")):
                    print(line)
            except bundle.BundleError as e:
                print(f"FAILED: {e}")
                return 1
            return 0
    if argv == ["selfcheck"]:
        from ctwbuild import selfcheck
        return selfcheck.main()
    print(__doc__)
    return 1


def build_cmd(o):
    from ctwbuild import build
    try:
        stations = [int(s) for s in o["stations"].split(",") if s.strip()] if "stations" in o else None
    except ValueError:
        print("FAILED: --stations takes numbers, e.g. 30,31,36")
        return 1
    if o.get("kind", "full") != "full":
        print("FAILED: --kind small was removed (2026-12-05): the builder always makes one self-contained .cia; "
              "leave --kind out")
        return 1
    last = [-1]

    def progress(frac, text):
        if int(frac * 20) != last[0]:
            last[0] = int(frac * 20)
            print(f"[{frac * 100:3.0f} %]", flush=True)

    try:
        build.run(build.Options(o["nds"], o["out"], iso=o.get("iso"), mod=o.get("mod"), stations=stations,
                                dsp=o.get("dsp"), tag=o.get("tag"), emu_elf=o.get("emu-elf"),
                                keep_work=o.get("keep-work", False), jobs=int(o["jobs"]) if "jobs" in o else None,
                                test=o.get("test", False), starter_save=o.get("starter-save", False)),
                  log=lambda s: print(s, flush=True), progress=progress)
    except build.BuildError as e:
        print(f"FAILED: {e}")
        return 1
    return 0


def stations_cmd(o):
    from ctwbuild import build
    d = build.describe(build.Options(None, None, iso=o.get("iso"), mod=o.get("mod")))
    for key in ("iso", "mod"):
        if d[key]:
            print(f"{key}: {d[key]['text']}")
    if d["base_bytes"]:
        print(f"PSP music for the game's own streams: {d['base_bytes'] >> 20} MB")
    for s in d["stations"]:
        have = f"{s['bytes'] >> 20:4d} MB {s['seconds'] / 60:5.0f} min" if s["available"] else "  (source not given)   "
        print(f"a{s['slot']}  {s['name']:<16} {s['source']:<4} {s['file']:<9} {have}  "
              f"{'' if s['default'] else 'optional, off by default'}")
    return 0 if all(not d[k] or d[k]["ok"] for k in ("iso", "mod")) else 1


def logo_cmd(out, makerom, frames, png_dir):
    original = logo.from_makerom(makerom)
    blob, r = logo.make(original, frames)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(blob)
    again = logo.check(original, out.read_bytes(), frames)     # the file as written
    print(f"logo -> {out} ({len(blob):#x} bytes: LZ11 {r['lz_bytes']} + zero padding; DARC {r['darc_bytes']} bytes, "
          f"{r['unchanged_bytes']} of them as makerom's homebrew logo (SHA-256 ok))")
    for path, img in again["textures"].items():
        print(f"  {path}: {len(img[0])}x{len(img)} ETC1, all black")
    print("  animation frames: " + ", ".join(f"{Path(p).stem} {n}" for p, n in again["frames"].items()))
    if png_dir:
        Path(png_dir).mkdir(parents=True, exist_ok=True)
        for path, img in again["textures"].items():
            logo.png(img, Path(png_dir) / (Path(path).stem + ".png"))
        print(f"  texture PNGs in {png_dir}")
    return 0


def banner_cmd(argv):
    def opt(name):
        if name in argv:
            i = argv.index(name)
            if i + 1 >= len(argv):
                raise SystemExit(f"FAILED: {name} needs a value")
            return argv[i + 1]
        return None

    out = Path(argv[2])
    tool = opt("--bannertool")
    if not tool or not Path(tool).is_file():
        if "--optional" in argv:
            if out.exists():
                out.unlink()
            print(f"banner skipped: no bannertool ({tool}); {out} removed, the CIA gets no banner")
            return 0
        print(f"FAILED: bannertool not found ({tool})")
        return 1
    rom = romcheck.load(argv[1])
    romcheck.verify(rom)
    keep = opt("--keep")
    r = banner.build(rom, tool, out, silent="--silent" in argv, keep=keep)
    m, f, c = r["mesh"], r["fit"], r["cwav"]
    print(f"banner -> {out} ({r['bnr_bytes']:,} bytes; CGFX {r['cgfx_bytes']:,} bytes: model COMMON, "
          f"{m['vertices']} vertices, {m['triangles']} triangles, texture {m['texture'][0]}x{m['texture'][1]} RGBA4; "
          f"sound {c['frames'] / c['rate']:.2f} s {c['encoding']}; art SHA-256 ok)")
    p = f["projected"]
    print(f"  model in front of the banner plane: z {f['z_range'][0]:.2f}..{f['z_range'][1]:.2f}, seen from the "
          f"HOME camera x {p[0]:.2f}..{p[1]:.2f}, y {p[2]:.2f}..{p[3]:.2f} (plane 26 x 13 at y -7.5..5.5)")
    if keep:
        print(f"  CGFX, WAV, atlas and preview PNGs in {keep} (private)")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] != ["api"]:                            # (api: ASCII JSON Lines, its own stream handling)
        for _stream in (sys.stdout, sys.stderr):           # a Windows console in a code page without Cyrillic
            try:                                           # must not stop a build with UnicodeEncodeError
                _stream.reconfigure(errors="replace")
            except (AttributeError, ValueError):
                pass
    try:
        sys.exit(main(sys.argv[1:]))
    except (romcheck.RomError, rcp.RecipeError, splash.SplashError, wad.WadError, cia.CiaError,
            exheader.ExheaderError, banner.BannerError, logo.LogoError, cgfx.CgfxError, OSError, ValueError, struct.error) as e:
        print(f"FAILED: {e}")
        sys.exit(1)
