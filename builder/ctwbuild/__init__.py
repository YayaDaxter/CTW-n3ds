"""ctwbuild - the public half of the port's build, pure Python standard library (no numpy, no capstone).

    nds.py     NDS cartridge layout: header, FAT, ARM9 overlays, the post-crt0 ARM9 memory image
    boom.py    the game's own code checksum (cBoom) in plain Python
    rom.py     load (.nds / .zip, trimmed dumps), normalise (encrypted secure area -> the supported dump) and verify the user's ROM (EU YGXP rev 0, header CRC16, SHA-1)
    recipe.py  prep_recipe.json + the user's ROM -> ctw_prep.bin, byte for byte what mkimg.py writes
    wad.py     the game's ROM.TOC / ROM.WAD archive (files by name hash)
    splash.py  the user's ROM -> splash.bin, the briefcase picture of the boot screen (private like ctw_prep.bin)
    cgfx.py    CGFX (HOME-menu banner models) reader/writer, CBMD/BNR, CWAV, LZ11, RGBA4 texture tiling
    banner.py  the user's ROM -> banner.bnr, the HOME-menu banner: a 3D briefcase with the title (private)
    iso.py     PSP disc image (.iso / .cso) reader without mounting
    audio.py   PSP .AT3 / radio mod -> aNN.ctwa (ffmpeg + dspenc), fixed station slots, cache, stations.txt
    icons.py   station icons (kept badges or a grey number plate)
    build.py   the whole builder in one call (ctw.py build, the window builder/app/)
    i18n.py    the builder's texts in "ru" and "en": tr(), the table, station genres, the system's language
    bundle.py  the standalone release folder (ctw.py bundle)
    api.py     ctw.py api: JSON Lines engine for the Mac app (env / describe / build, cancel)
    macapp.py  ctw.py app: the Mac app "CTW Builder.app" (SwiftUI window builder/macapp/, engine, tools, stations)

The recipe holds only our bytes (patch code, stubs, tables, the adjusted cBoom word) and references (image
addresses, overlay id + offset) for every byte that comes from the game.  See docs/BUILDER.md.

The builder runs on macOS, Windows and Linux.  What differs between them is kept in the few helpers below (every
module uses them): the name of a tool binary, how a tool is started, how a text file the game or a tool parses
is written.
"""
import os
import subprocess
from pathlib import Path


def exe(name, os_name=None):
    """the file name of a tool binary on this system: "makerom" -> "makerom.exe" on Windows (os_name: os.name
    of the system meant, for bundle.py and the tests; default this one)"""
    name = str(name)
    if (os_name or os.name) == "nt" and not name.lower().endswith(".exe"):
        return name + ".exe"
    return name


def no_window():
    """subprocess keyword arguments for starting a console tool (makerom, bannertool, ffmpeg, dspenc): on Windows
    no console window may flash up for each of them when the builder itself has none; nothing elsewhere"""
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def text_bytes(text):
    """the bytes of a text file the game or a tool parses: UTF-8, LF line ends on every system"""
    return text.replace("\r\n", "\n").encode("utf-8")


def write_text_lf(path, text):
    """write such a file as bytes: Path.write_text would use the system's encoding (cp1251 / cp1252 on Windows)
    and turn every LF into CR LF there, which the game's parsers do not expect"""
    Path(path).write_bytes(text_bytes(text))


def link_or_copy(src, dst):
    """dst = the same file as src, without a second copy on disk when the file system allows it"""
    dst = Path(dst)
    if dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError:
        import shutil
        shutil.copyfile(src, dst)

