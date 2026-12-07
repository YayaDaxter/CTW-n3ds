"""Build the port's .cia (install with FBI, start from the HOME menu, uninstall in System Settings) - the
CIA carries our ELF and the romfs the caller made (build.py: everything, product.txt; tools/rebuild_all.py: dev CIAs).
ctw.rsf gives the title its own save archive (SaveDataSize); a dev build without romfs:/product.txt keeps sdmc:/3ds/ctw.

    1. icon.png 48x48 + banner.png 256x128 from the game's briefcase picture (art.py), silence.wav
    2. icon.smdh   bannertool makesmdh (titles(): the game's name; a test / emulator build says so in the long
                   title; New 3DS, 3D allowed), then set_titles() writes the title fields in full: this
                   bannertool cuts the short title at 32 and the long one at 64 UTF-16 units, half of what the
                   SMDH holds
    3. banner.bnr  a given .bnr (the 3D banner, e.g. build/banner.bnr) or bannertool makebanner (flat 2D placeholder)
    4. the .cia    makerom -f cia -target t (NoCrypto) with builder/data/ctw.rsf; -logo FILE: our black launch
                   logo (ctw.py logo, logo.py) instead of the RSF's 'Logo: Homebrew' splash

Both tools run inside the work folder and get file names relative to it (_run cwd): on Windows they take their
arguments in the system's 8-bit code page, so a path with a folder name outside it (Cyrillic on a western Windows)
would not reach them intact.  The ELF and the RSF are hard-linked (or copied) into the work folder for that, the
.cia is written there and then moved to its place; the romfs folder is named relative to the work folder
(_rel; an absolute path only when it is on another drive).

The tools are project-local (tools/ctr/makerom, tools/ctr/bannertool; docs/INSTALLED_TOOLS.md).  Every output is
private (the art and the romfs come from the user's ROM): build-out/ only, never published."""
import os
import shutil
import struct
import subprocess
from pathlib import Path

from . import art, exe, link_or_copy, no_window

SHORT_TITLE = "GTA: Chinatown Wars (3DS edition)"         # the name in the HOME menu, System Settings and FBI
PUBLISHER = "homebrew"
SHORT_MAX, LONG_MAX = 0x40, 0x80                           # SMDH title fields, in UTF-16 units
SMDH_TITLES, SMDH_LANGS, SMDH_TITLE_LEN = 8, 16, 0x200     # 16 x {short 0x80, long 0x100, publisher 0x80 bytes}


class CiaError(Exception):
    pass


def _run(cmd, cwd=None):
    """run a tool (cwd: the work folder its relative file names are in); its output as text.  The output is
    decoded as UTF-8 with replacement: a tool on Windows may print in another code page, and that must not stop
    the build"""
    try:
        r = subprocess.run([str(c) for c in cmd], capture_output=True, encoding="utf-8", errors="replace",
                           cwd=str(cwd) if cwd else None, **no_window())
    except OSError as e:
        raise CiaError(f"{Path(str(cmd[0])).name} did not start: {e}")
    out = (r.stdout + r.stderr).strip()
    if r.returncode != 0 or "error" in out.lower():
        raise CiaError(f"{Path(str(cmd[0])).name} failed (exit {r.returncode}): {out[-800:]}")
    return out


def _units(s):
    return len(s.encode("utf-16-le")) // 2


def titles(tag="dev", emu=False, clean=False):
    """(short, long) for the SMDH.  The long title names the build's kind so a tester sees which one is installed:
    "... - emulator build TAG", "... - test build TAG"; a clean product build (clean=True, build.py without
    --test) is just the game's name.  CiaError when a long tag does not fit the SMDH field."""
    assert _units(SHORT_TITLE) <= SHORT_MAX, "SHORT_TITLE does not fit the SMDH short title"
    if emu:
        long_title = f"{SHORT_TITLE} - emulator build {tag}"
    elif clean:
        long_title = SHORT_TITLE
    else:
        long_title = f"{SHORT_TITLE} - test build {tag}"
    if _units(long_title) > LONG_MAX:
        raise CiaError(f"the long title is {_units(long_title)} UTF-16 units, the SMDH takes {LONG_MAX}: "
                       f"use a shorter tag")
    return SHORT_TITLE, long_title


def _rel(path, start):
    """path as makerom gets it when it runs in the folder start: relative, with "/" (also on Windows, where
    makerom and the RSF's YAML take it), or absolute when there is no relative way (another drive)"""
    path = Path(path).resolve()
    try:
        return Path(os.path.relpath(path, start)).as_posix()
    except ValueError:
        return str(path)


def set_titles(smdh, short_title, long_title, publisher=PUBLISHER):
    """the SMDH bytes with the three title fields of every language written in full.  bannertool makesmdh cuts the
    short title at 32 and the long one at 64 UTF-16 units (measured 2026-12-07: "...(3DS edition" lost its ")"),
    half of the fields' size; the SMDH has no checksum of its own (makerom hashes the finished file)."""
    if smdh[:4] != b"SMDH" or len(smdh) < SMDH_TITLES + SMDH_LANGS * SMDH_TITLE_LEN:
        raise CiaError("bannertool wrote no SMDH")
    assert _units(short_title) <= SHORT_MAX and _units(long_title) <= LONG_MAX and _units(publisher) <= SHORT_MAX
    entry = struct.pack("<128s256s128s", *(s.encode("utf-16-le") for s in (short_title, long_title, publisher)))
    return smdh[:SMDH_TITLES] + entry * SMDH_LANGS + smdh[SMDH_TITLES + SMDH_LANGS * SMDH_TITLE_LEN:]


def build(rom, elf, out, unique_id, romfs, rsf, tools, banner=None, logo=None, tag="dev", emu=False, work=None,
          clean=False):
    """write the .cia; returns a list of lines to print.  clean: a product build for a player (no "test build"
    in the long title); the default keeps the dev callers (ctw.py cia, tools/rebuild_all.py) as they were."""
    out = Path(out).resolve()
    work = Path(work or out.with_suffix("")).resolve()
    work.mkdir(parents=True, exist_ok=True)
    makerom, bannertool = Path(tools).resolve() / exe("makerom"), Path(tools).resolve() / exe("bannertool")
    for t in (makerom, bannertool):
        if not t.exists():
            raise CiaError(f"{t} is missing (docs/INSTALLED_TOOLS.md: makerom and bannertool in tools/ctr/)")
    msg = []

    pics = art.make(rom)
    for name, data in pics.items():
        (work / name).write_bytes(data)
    art.write_silence(work / "silence.wav")

    # every file name the tools get from here on is relative to work (the module's text says why)
    short_title, long_title = titles(tag, emu, clean)
    smdh = work / "icon.smdh"
    _run([bannertool, "makesmdh", "-s", short_title, "-l", long_title, "-p", PUBLISHER, "-i", "icon.png",
          "-f", "visible,allow3d,recordusage,new3ds", "-o", smdh.name], cwd=work)
    smdh.write_bytes(set_titles(smdh.read_bytes(), short_title, long_title))
    msg.append(f"icon: the briefcase picture 48x48 -> {smdh}")

    given = Path(banner).resolve() if banner else None
    if given and given.is_file():
        head = given.read_bytes()[:4]
        if head != b"CBMD":
            raise CiaError(f"{given} is not a 3DS banner (starts with {head!r}, expected CBMD)")
        bnr = work / "banner.bnr"
        if given != bnr:
            link_or_copy(given, bnr)
        msg.append(f"banner: {given} (given)")
    else:
        bnr = work / "banner.bnr"
        _run([bannertool, "makebanner", "-i", "banner.png", "-a", "silence.wav", "-o", bnr.name], cwd=work)
        msg.append(f"banner: flat 2D placeholder (the briefcase 256x128, silent) -> {bnr}"
                   + (f"; no 3D banner at {banner}" if banner else ""))

    if logo:
        logo = Path(logo).resolve()
        if not logo.is_file() or logo.read_bytes()[:1] != b"\x11":
            raise CiaError(f"{logo} is not an LZ11 launch logo (ctw.py logo)")
        msg.append(f"logo: {logo} (black, ctwbuild/logo.py)")
    else:
        msg.append("logo: the RSF's (BasicInfo/Logo)")

    pack(makerom, work, out, elf, rsf, unique_id, romfs, smdh.name, bnr.name, logo=logo)
    msg.append(f"cia: {out} ({out.stat().st_size:,} bytes), title 00040000{unique_id << 8:08X}")
    return msg


def pack(makerom, work, out, elf, rsf, unique_id, romfs, smdh="icon.smdh", bnr="banner.bnr", logo=None):
    """the makerom step: work/<smdh> + work/<bnr> + the ELF + the RSF + the romfs folder -> the .cia at out
    (build() above; `ctw.py selfcheck` with a synthetic romfs).  makerom runs inside work with relative names:
    the ELF, the RSF and a launch logo are hard-linked (or copied) into it, the .cia is written there and moved"""
    work, out = Path(work).resolve(), Path(out).resolve()
    names = [(elf, "app.elf"), (rsf, "app.rsf")] + ([(logo, "logo.bin")] if logo else [])
    for src, name in names:
        if not Path(src).is_file():
            raise CiaError(f"{src} is missing")
        link_or_copy(Path(src).resolve(), work / name)
    made = work / "out.cia"
    if made.exists():
        made.unlink()
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    try:
        _run([Path(makerom).resolve(), "-f", "cia", "-o", made.name, "-elf", "app.elf", "-rsf", "app.rsf",
              "-icon", smdh, "-banner", bnr, "-target", "t", "-exefslogo", *(["-logo", "logo.bin"] if logo else []),
              f"-DAPP_UNIQUE_ID={unique_id:#x}", f"-DAPP_ROMFS={_rel(romfs, work)}"], cwd=work)
        if not made.exists():
            raise CiaError("makerom wrote no file")
        try:
            os.replace(made, out)                           # the same disk: a rename
        except OSError:
            shutil.move(str(made), str(out))                # work on another disk than the result: a copy
    finally:
        for p in [made] + [work / name for _src, name in names]:
            if p.exists():                                  # links / copies of ours; the tools' files stay
                p.unlink()
