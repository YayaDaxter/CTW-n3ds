"""Load, normalise and verify the user's ROM.  The port supports exactly one dump: GTA Chinatown Wars EU, game code
YGXP, revision 0, SHA-1 17f1d2ce... (128 MB, 0xFF after the used area).  Accepted forms: .nds, a .zip holding one
.nds, a trimmed dump (cut after the used area; padded with 0xFF again before hashing), and the same dump with an
ENCRYPTED secure area (the form most dumps come in, SHA-1 7e57079e...).

The two forms differ only below 0x4800:
  0x0200..0x3FFF  header tail: all zero in our form; the encrypted dump carries 40 bytes at 0x378 and 128 bytes at
                  0xF80 there (cartridge test/signature data, never read by the game or the port)
  0x4000..0x47FF  the first 2 KB of the ARM9 binary (secure area): KEY1-encrypted in the encrypted dump, plain
                  (starting FF DE FF E7 FF DE FF E7) in ours.  The port needs the plain form: these bytes are part of
                  the ARM9 image (ctw_prep.bin) and of the ARM9 CRC32 the console checks at start.
We have no DS BIOS key table (and must not ship one), so the secure area is not decrypted: builder/data/
rom_delta.bin holds plain XOR encrypted for those 2 KB, an ordinary patch that is useless without the user's own
ROM.  normalise() clears the header tail, applies the delta, and keeps the result only if its SHA-1 is the
supported dump's; anything else is returned untouched (verify() then says why it is refused).  load() normalises,
so every command of the builder takes either form."""
import hashlib
import struct
import zipfile
from pathlib import Path

from . import nds

EXPECT = {
    "game_code": "YGXP",
    "revision": 0,
    "sha1": "17f1d2cea0646efddf93ef3fbe470122347ab0b1",
    "size": 134217728,
}


class RomError(Exception):
    pass


SECURE_OFF, SECURE_LEN = 0x4000, 0x800                # the KEY1-encrypted part of the secure area
SECURE_PLAIN = bytes.fromhex("ffdeffe7ffdeffe7")       # what a decrypted secure area starts with
TAIL_OFF, TAIL_END = 0x200, 0x4000                     # header tail: all zero in the supported dump
HEAD = SECURE_OFF + SECURE_LEN                         # the forms are equal from here on
DELTA = Path(__file__).resolve().parents[1] / "data" / "rom_delta.bin"
DELTA_MAGIC = b"CTWROMD1"                              # + u32 offset, u32 length, SHA-1 of the result, XOR bytes


def load_raw(path):
    """the bytes of a .nds file or of the one .nds inside a .zip, as they are"""
    path = Path(path)
    data = path.read_bytes()
    if data[:4] == b"PK\x03\x04":
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".nds") and not n.endswith("/")]
            if len(names) != 1:
                raise RomError(f"{path.name}: the .zip must hold exactly one .nds file (found {len(names)})")
            data = z.read(names[0])
    return data


def load(path):
    """the ROM of a .nds / .zip, in the supported (decrypted) form when the file is a known other form of it"""
    return normalise(load_raw(path))[0]


def read_delta(path=None):
    """the XOR bytes of rom_delta.bin, or None when the file is absent; RomError when it is not ours"""
    path = Path(path or DELTA)
    if not path.is_file():
        return None
    d = path.read_bytes()
    if (len(d) != 36 + SECURE_LEN or d[:8] != DELTA_MAGIC
            or struct.unpack_from("<2I", d, 8) != (SECURE_OFF, SECURE_LEN) or d[16:36].hex() != EXPECT["sha1"]):
        raise RomError(f"{path.name} is not this builder's ROM delta")
    return d[36:]


def make_delta(encrypted, plain):
    """dev only: rom_delta.bin from the two forms of the supported dump (both checked)"""
    if full_size_sha1(plain, EXPECT["size"]) != EXPECT["sha1"]:
        raise RomError("the second file is not the supported (decrypted) dump")
    if encrypted[HEAD:] != plain[HEAD:] or encrypted[:TAIL_OFF] != plain[:TAIL_OFF]:
        raise RomError("the two files differ outside the header tail and the secure area")
    if not secure_crc_ok(encrypted):
        raise RomError("the first file's secure area does not match its header checksum: not an encrypted dump")
    x = bytes(a ^ b for a, b in zip(encrypted[SECURE_OFF:HEAD], plain[SECURE_OFF:HEAD]))
    return DELTA_MAGIC + struct.pack("<2I", SECURE_OFF, SECURE_LEN) + bytes.fromhex(EXPECT["sha1"]) + x


def secure_crc_ok(rom):
    """the header's secure-area CRC16 (0x6C) is the one of the ENCRYPTED secure area 0x4000..0x7FFF: true for an
    untouched encrypted dump, false for a decrypted one"""
    return len(rom) >= 0x8000 and nds.crc16(rom[0x4000:0x8000]) == struct.unpack_from("<H", rom, 0x6C)[0]


def form(rom):
    """'decrypted', 'encrypted' (secure area matches the header checksum) or 'unknown'"""
    if rom[SECURE_OFF:SECURE_OFF + 8] == SECURE_PLAIN:
        return "decrypted"
    return "encrypted" if secure_crc_ok(rom) else "unknown"


def normalise(rom, delta=None, expect=None):
    """(rom, steps): the supported dump when `rom` is another known form of it, with the list of what was changed;
    otherwise (rom, []) with rom untouched.  Nothing is trusted: a changed ROM is returned only when its full-size
    SHA-1 is the supported dump's."""
    e = dict(EXPECT)
    e.update(expect or {})
    if len(rom) < HEAD or len(rom) > e["size"]:
        return rom, []
    head = bytearray(rom[:HEAD])
    steps = []
    if head.count(0, TAIL_OFF, TAIL_END) != TAIL_END - TAIL_OFF:
        head[TAIL_OFF:TAIL_END] = bytes(TAIL_END - TAIL_OFF)
        steps.append("header tail 0x200..0x3FFF cleared")
    if bytes(head[SECURE_OFF:SECURE_OFF + 8]) != SECURE_PLAIN:
        if delta is None:
            delta = read_delta()
        if delta is not None:
            plain = bytes(a ^ b for a, b in zip(head[SECURE_OFF:HEAD], delta))
            if plain[:8] == SECURE_PLAIN:
                head[SECURE_OFF:HEAD] = plain
                steps.append("secure area 0x4000..0x47FF decrypted (rom_delta.bin)")
    if not steps:
        return rom, []
    out = bytes(head) + rom[HEAD:]
    if full_size_sha1(out, e["size"]) != e["sha1"]:
        return rom, []
    return out, steps


def padded(rom, size=None):
    """the ROM as a full-size dump (0xFF after a trimmed one)"""
    size = size or EXPECT["size"]
    return rom + b"\xff" * (size - len(rom)) if len(rom) < size else rom


def full_size_sha1(rom, size):
    """SHA-1 of the ROM as a full-size dump: a trimmed dump is padded with 0xFF (what an untrimmed dump holds
    after the used area), without building the 128 MB in memory"""
    h = hashlib.sha1(rom)
    pad = size - len(rom)
    if pad > 0:
        block = b"\xff" * 0x100000
        while pad > 0:
            n = min(pad, len(block))
            h.update(block[:n])
            pad -= n
    return h.hexdigest()


def verify(rom, expect=None):
    """raises RomError with a message for the user, returns a dict of what was checked"""
    e = dict(EXPECT)
    e.update(expect or {})
    if len(rom) < nds.HEADER_SIZE:
        raise RomError("this is not an NDS ROM (shorter than its header)")
    h = nds.Header(rom)
    if h.game_code != e["game_code"]:
        raise RomError(f"wrong game or region: game code {h.game_code!r}, the port needs {e['game_code']} "
                       f"(GTA Chinatown Wars, Europe)")
    if h.revision != e["revision"]:
        raise RomError(f"wrong revision: {h.revision}, the port needs revision {e['revision']}")
    if not nds.header_crc_ok(rom):
        raise RomError("the ROM header checksum is wrong: a damaged or modified dump")
    if len(rom) < h.used_size:
        raise RomError(f"the ROM is cut short: {len(rom):,} bytes, the game uses {h.used_size:,}")
    size = e["size"]
    trimmed = len(rom) < size
    if trimmed and rom.count(b"\xff", h.used_size) != len(rom) - h.used_size:
        raise RomError("the dump is trimmed but its tail is not padding")
    if len(rom) > size:
        raise RomError(f"the ROM is longer than the original ({len(rom):,} > {size:,} bytes): a modified dump")
    sha1 = full_size_sha1(rom, size)
    if sha1 != e["sha1"]:
        if form(rom) == "encrypted":
            raise RomError("this dump has an encrypted secure area and could not be converted: "
                           + ("builder/data/rom_delta.bin is missing" if not DELTA.is_file() else
                              f"it is not the supported dump (SHA-1 {sha1})"))
        raise RomError(f"the ROM is not the supported dump (SHA-1 {sha1}, expected {e['sha1']}): a modified, "
                       f"patched or bad dump")
    return {"game_code": h.game_code, "revision": h.revision, "header_crc16": f"{h.header_crc:04x}",
            "size": len(rom), "trimmed": trimmed, "sha1_full_size": sha1}
