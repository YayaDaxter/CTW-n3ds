"""Load, normalise and verify the user's ROM.  The port supports two dumps (DUMPS): GTA Chinatown Wars EU, game code
YGXP, revision 0 (128 MB, 0xFF after the used area; the decrypted dump's SHA-1 is 17f1d2ce..., the encrypted one's
7e57079e...), and (EXPERIMENT, 2026-12-09) USA, game code YGXE, revision 0 (the encrypted dump's SHA-1 is e8bf0e3f...).
Accepted forms: .nds, a .zip holding one .nds, a trimmed dump (cut after the used area; padded with 0xFF again
before hashing), and a dump with an ENCRYPTED or a DECRYPTED secure area (most dumps come in the encrypted form).

The "normalised ROM" (SA experiment, 2026-12-10) is the dump with
  0x0200..0x3FFF  the header tail cleared (the encrypted dump carries 40 bytes at 0x378 and 128 bytes at 0xF80 there:
                  cartridge test / signature data, never read by the game or the port), and
  0x4000..0x47FF  the first 2 KB of the ARM9 binary (the KEY1 part of the secure area) REPLACED by constructed bytes:
                  all zero except two Thumb SWI wrapper stubs, `svc 3; bx lr` (WaitByLoop; bytes 03 DF 70 47) and
                  `svc 0xB; bx lr` (CpuSet; bytes 0B DF 70 47), at the addresses the dump's code calls them: EU
                  0x0200030E / 0x02000652, US 0x020001D4 / 0x020007A0 (offsets 0x30E / 0x652, 0x1D4 / 0x7A0 in the
                  region).  Why this is enough: a scan of every Thumb / ARM BL, BLX and branch target, every
                  literal word and every constant-building instruction of the ARM9 image and of all 192 overlays
                  (docs/PLAN.md, the SA entry) found no reference into 0x02000000..0x020007FF except the twelve Thumb
                  BLs to those two wrappers (11 to WaitByLoop, 1 to CpuSet); the other hits are register / MPU /
                  table constants.  The ARM9 entry is 0x02000800 and cBoom sums from there on.  ASSUMPTION, not
                  verifiable offline: the port never runs other secure-area code (it starts after crt0).
Whatever stands at 0x4000..0x47FF of the input (the real encrypted bytes, the real decrypted ones, anything) is
overwritten, so no file derived from the game is needed to take either form: normalise() clears the tail, writes the
constructed region and keeps the result only if its full-size SHA-1 is the supported dump's (a modified dump is
returned untouched, verify() then says why it is refused).  load() normalises, so every command of the builder takes
every form."""
import hashlib
import struct
import zipfile
from pathlib import Path

from . import nds

EXPECT = {
    "game_code": "YGXP",
    "revision": 0,
    "sha1": "cf584ecb742c908abb0bd8ab9e653e909f65df9f",  # the NORMALISED dump (see the docstring)
    "size": 134217728,
}
EXPECT_US = {
    "game_code": "YGXE",
    "revision": 0,
    "sha1": "44d317b0b1389f7debef00fc6e84cbe148bf348f",  # the NORMALISED dump (see the docstring)
    "size": 134217728,
}
# the supported dumps by game code
DUMPS = {
    "YGXP": dict(EXPECT, name="Europe", recipe="prep_recipe.json", hot_seed=True),
    "YGXE": dict(EXPECT_US, name="USA", recipe="prep_recipe_us.json", hot_seed=False),
}


class RomError(Exception):
    pass


SECURE_OFF, SECURE_LEN = 0x4000, 0x800                # the KEY1-encrypted part of the secure area
SECURE_PLAIN = bytes.fromhex("ffdeffe7ffdeffe7")       # what a decrypted secure area starts with
TAIL_OFF, TAIL_END = 0x200, 0x4000                     # header tail: all zero in the supported dump
HEAD = SECURE_OFF + SECURE_LEN                         # the forms are equal from here on
# the constructed secure-area region: the SWI wrapper stubs (offset in the region -> bytes), per game code.
#   03DF 7047 = Thumb halfwords 0xDF03 (svc 3: WaitByLoop), 0x4770 (bx lr)    0BDF 7047 = svc 0xB (CpuSet), bx lr
# The callers are Thumb BLs (not BLX): the stubs are Thumb, halfword-aligned (0x30E and 0x1D4 are 2 mod 4), and
# `bx lr` returns to the Thumb caller.
STUB_WAIT = bytes.fromhex("03df7047")
STUB_CPUSET = bytes.fromhex("0bdf7047")
SECURE_STUBS = {"YGXP": {0x30E: STUB_WAIT, 0x652: STUB_CPUSET},
                "YGXE": {0x1D4: STUB_WAIT, 0x7A0: STUB_CPUSET}}


def dump_for(code):
    """the DUMPS entry of a game code ('YGXP' / 'YGXE'), or None"""
    return DUMPS.get(code)


def code_of(rom):
    """the header's game code as text ('' when the bytes are too short or not ASCII)"""
    try:
        return bytes(rom[0x0C:0x10]).decode("ascii") if len(rom) >= 0x10 else ""
    except UnicodeDecodeError:
        return ""


def secure_area(code):
    """the constructed 2 KB at 0x4000: zero but the two SWI wrapper stubs of the dump `code`"""
    out = bytearray(SECURE_LEN)
    for off, stub in SECURE_STUBS[code].items():
        out[off:off + len(stub)] = stub
    return bytes(out)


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


def secure_crc_ok(rom):
    """the header's secure-area CRC16 (0x6C) is the one of the ENCRYPTED secure area 0x4000..0x7FFF: true for an
    untouched encrypted dump, false for a decrypted one"""
    return len(rom) >= 0x8000 and nds.crc16(rom[0x4000:0x8000]) == struct.unpack_from("<H", rom, 0x6C)[0]


def form(rom):
    """'decrypted', 'encrypted' (secure area matches the header checksum) or 'unknown'"""
    if rom[SECURE_OFF:SECURE_OFF + 8] == SECURE_PLAIN:
        return "decrypted"
    return "encrypted" if secure_crc_ok(rom) else "unknown"


def normalise(rom, expect=None):
    """(rom, steps): the supported (normalised) dump when `rom` is another form of it, with the list of what was
    changed; otherwise (rom, []) with rom untouched.  The header tail is cleared and the region 0x4000..0x47FF is
    replaced by secure_area(); nothing else is trusted: a changed ROM is returned only when its full-size SHA-1 is
    the supported dump's, and an unchanged one is returned as it came (verify() checks that)."""
    e = dict(dump_for(code_of(rom)) or EXPECT)
    e.update(expect or {})
    if len(rom) < HEAD or len(rom) > e["size"]:
        return rom, []
    head = bytearray(rom[:HEAD])
    steps = []
    if head.count(0, TAIL_OFF, TAIL_END) != TAIL_END - TAIL_OFF:
        head[TAIL_OFF:TAIL_END] = bytes(TAIL_END - TAIL_OFF)
        steps.append("header tail 0x200..0x3FFF cleared")
    secure = secure_area(e["game_code"])
    if bytes(head[SECURE_OFF:HEAD]) != secure:
        head[SECURE_OFF:HEAD] = secure
        steps.append("secure area 0x4000..0x47FF replaced by the constructed one (two SWI stubs, rest zero)")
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
    if len(rom) < nds.HEADER_SIZE:
        raise RomError("this is not an NDS ROM (shorter than its header)")
    h = nds.Header(rom)
    e = dict(dump_for(h.game_code) or EXPECT)               # the supported dump of this game code
    e.update(expect or {})
    if h.game_code != e["game_code"]:
        raise RomError(f"wrong game or region: game code {h.game_code!r}, the port needs {e['game_code']} "
                       f"(GTA Chinatown Wars, Europe) or YGXE (USA)")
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
        raise RomError(f"the ROM is not the supported dump (SHA-1 {sha1}, expected {e['sha1']}): a modified, "
                       f"patched or bad dump")
    return {"game_code": h.game_code, "revision": h.revision, "header_crc16": f"{h.header_crc:04x}",
            "size": len(rom), "trimmed": trimmed, "sha1_full_size": sha1}
