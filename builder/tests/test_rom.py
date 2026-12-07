"""rom.py accepts the supported dump in its three forms and refuses the others with a clear message.  Everything
derived from the ROM stays in memory (no copy of the ROM is written anywhere); the .zip form is tested with a
synthetic file.  The encrypted form (rom.py normalise) is rebuilt in memory from the ROM and builder/data/
rom_delta.bin (XOR works both ways); a real encrypted dump is tested too when CTW_ROM_ENC names one.

    python3 -I builder/tests/test_rom.py [ROM]       (default game/rom/ctw.nds, env CTW_ROM)"""
import os
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "builder"))
from ctwbuild import nds, recipe as rcp, rom as romcheck   # noqa: E402

ARGS = [a for a in sys.argv[1:] if not a.startswith("-")]
ROM = Path(ARGS[0] if ARGS else os.environ.get("CTW_ROM") or ROOT / "game" / "rom" / "ctw.nds")
RECIPE = ROOT / "builder" / "data" / "prep_recipe.json"


def fix_crc(b):
    b = bytearray(b)
    struct.pack_into("<H", b, 0x15E, nds.crc16(bytes(b[:0x15E])))
    return b


class Synthetic(unittest.TestCase):
    def test_zip_with_one_nds(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.zip"
            with zipfile.ZipFile(p, "w") as z:
                z.writestr("readme.txt", "x")
                z.writestr("game.NDS", b"\0" * 0x200)
            self.assertEqual(romcheck.load(p), b"\0" * 0x200)
            with zipfile.ZipFile(p, "a") as z:
                z.writestr("other.nds", b"\0")
            with self.assertRaises(romcheck.RomError):
                romcheck.load(p)

    def test_not_a_rom(self):
        with self.assertRaisesRegex(romcheck.RomError, "not an NDS"):
            romcheck.verify(b"\0" * 100)

    def test_crc16(self):
        self.assertEqual(nds.crc16(b"123456789"), 0x4B37)        # CRC-16/MODBUS check value


@unittest.skipUnless(ROM.exists(), "needs the ROM")
class RealRom(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rom = romcheck.load(ROM)
        cls.h = nds.Header(cls.rom)

    def test_full(self):
        info = romcheck.verify(self.rom)
        self.assertFalse(info["trimmed"])

    def test_trimmed(self):
        info = romcheck.verify(self.rom[:self.h.used_size])
        self.assertTrue(info["trimmed"])

    def test_trimmed_recipe_same_image(self):
        """the builder gives the same ctw_prep.bin from a trimmed dump"""
        if not RECIPE.exists():
            self.skipTest("no recipe")
        r = rcp.load(RECIPE)
        self.assertEqual(rcp.apply(r, self.rom[:self.h.used_size]), rcp.apply(r, self.rom))

    def test_cut_short(self):
        with self.assertRaisesRegex(romcheck.RomError, "cut short"):
            romcheck.verify(self.rom[:self.h.used_size - 1])

    def test_damaged_header(self):
        b = bytearray(self.rom[:0x1000])
        b[0x100] ^= 1
        with self.assertRaisesRegex(romcheck.RomError, "header checksum"):
            romcheck.verify(bytes(b) + self.rom[0x1000:])

    def test_other_region(self):
        b = bytearray(self.rom[:0x200])
        b[12:16] = b"YGXE"
        with self.assertRaisesRegex(romcheck.RomError, "game code 'YGXE'"):
            romcheck.verify(bytes(fix_crc(b)) + self.rom[0x200:])

    def test_other_revision(self):
        b = bytearray(self.rom[:0x200])
        b[0x1E] = 1
        with self.assertRaisesRegex(romcheck.RomError, "revision"):
            romcheck.verify(bytes(fix_crc(b)) + self.rom[0x200:])

    def test_modified_data(self):
        b = bytearray(self.rom[0x8000:0x8001])
        b[0] ^= 0xFF
        with self.assertRaisesRegex(romcheck.RomError, "SHA-1"):
            romcheck.verify(self.rom[:0x8000] + bytes(b) + self.rom[0x8001:])


@unittest.skipUnless(ROM.exists() and romcheck.DELTA.is_file(), "needs the ROM and builder/data/rom_delta.bin")
class Encrypted(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rom = romcheck.load_raw(ROM)
        cls.used = nds.Header(cls.rom).used_size
        cls.delta = romcheck.read_delta()
        head = bytearray(cls.rom[:romcheck.HEAD])
        head[0x378:0x3A0] = bytes(range(1, 41))                  # stand-ins for the dump's header-tail data
        head[0xF80:0x1000] = bytes(range(128, 256))
        so = romcheck.SECURE_OFF
        head[so:] = bytes(a ^ b for a, b in zip(head[so:], cls.delta))
        cls.enc = bytes(head) + cls.rom[romcheck.HEAD:]

    def test_forms(self):
        self.assertEqual(romcheck.form(self.rom), "decrypted")
        self.assertEqual(romcheck.form(self.enc), "encrypted")   # the header's secure-area CRC16 fits again
        self.assertTrue(nds.header_crc_ok(self.enc))

    def test_decrypted_untouched(self):
        out, steps = romcheck.normalise(self.rom)
        self.assertIs(out, self.rom)
        self.assertEqual(steps, [])

    def test_encrypted_normalised(self):
        out, steps = romcheck.normalise(self.enc)
        self.assertEqual(len(steps), 2)
        self.assertEqual(out, self.rom)
        self.assertFalse(romcheck.verify(out)["trimmed"])

    def test_encrypted_refused_as_is(self):
        with self.assertRaisesRegex(romcheck.RomError, "SHA-1"):
            romcheck.verify(self.enc)

    def test_encrypted_trimmed(self):
        out, steps = romcheck.normalise(self.enc[:self.used])
        self.assertEqual(out, self.rom[:self.used])
        self.assertTrue(romcheck.verify(out)["trimmed"])
        self.assertEqual(romcheck.padded(out), self.rom)

    def test_header_tail_only(self):
        """a decrypted dump with a 0xFF-filled header tail"""
        b = self.rom[:0x200] + b"\xff" * 0x3E00 + self.rom[0x4000:]
        out, steps = romcheck.normalise(b)
        self.assertEqual(steps, ["header tail 0x200..0x3FFF cleared"])
        self.assertEqual(out, self.rom)

    def test_encrypted_modified_stays(self):
        """a changed dump is never 'repaired': it comes back untouched and verify refuses it"""
        b = self.enc[:0x8000] + bytes([self.enc[0x8000] ^ 0xFF]) + self.enc[0x8001:]
        out, steps = romcheck.normalise(b)
        self.assertIs(out, b)
        self.assertEqual(steps, [])
        with self.assertRaisesRegex(romcheck.RomError, "encrypted secure area"):
            romcheck.verify(out)

    def test_wrong_delta(self):
        out, steps = romcheck.normalise(self.enc, delta=bytes(romcheck.SECURE_LEN))
        self.assertIs(out, self.enc)

    def test_load_normalises(self):
        """load() of a file in the encrypted form gives the supported dump (trimmed here to keep the file small)"""
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "enc.nds"
            p.write_bytes(self.enc[:self.used])
            try:
                self.assertEqual(romcheck.load(p), self.rom[:self.used])
            finally:
                p.unlink()

    def test_bad_delta_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "rom_delta.bin"
            p.write_bytes(b"x" * 100)
            with self.assertRaisesRegex(romcheck.RomError, "delta"):
                romcheck.read_delta(p)
            self.assertIsNone(romcheck.read_delta(Path(d) / "none.bin"))

    @unittest.skipUnless(os.environ.get("CTW_ROM_ENC"), "set CTW_ROM_ENC to a real encrypted dump")
    def test_real_encrypted_dump(self):
        raw = romcheck.load_raw(os.environ["CTW_ROM_ENC"])
        self.assertEqual(romcheck.form(raw), "encrypted")
        out, steps = romcheck.normalise(raw)
        self.assertEqual(len(steps), 2)
        self.assertEqual(out, self.rom)
        self.assertEqual(romcheck.make_delta(raw, self.rom), romcheck.DELTA.read_bytes())


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0], "-v"])
