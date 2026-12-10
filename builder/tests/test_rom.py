"""rom.py accepts the supported dump in its three forms and refuses the others with a clear message.  Everything
derived from the ROM stays in memory (no copy of the ROM is written anywhere); the .zip form is tested with a
synthetic file.  The encrypted form (rom.py normalise) is imitated in memory from the ROM with stand-in bytes in the
secure-area region (the region is replaced by constructed bytes: no extra file is read); a real
encrypted dump is tested too when CTW_ROM_ENC names one.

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
        b[12:16] = b"YGXJ"                       # Japan: not supported (YGXE, USA, is since 2026-12-09)
        with self.assertRaisesRegex(romcheck.RomError, "game code 'YGXJ'"):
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


class TwoDumps(unittest.TestCase):
    """the table of supported dumps (EU YGXP, US YGXE), with synthetic data only: no ROM byte is involved"""

    @staticmethod
    def synth(code, secure, tail=b"\x55"):
        """a 0x8000-byte 'ROM': header with the game code and a right CRC16, tail bytes, secure area, rest 0xFF"""
        b = bytearray(0x8000)
        b[12:16] = code
        b[0x80:0x84] = struct.pack("<I", 0x8000)             # used size
        b[0x200:0x3000] = tail * 0x2E00
        b[0x4000:0x4800] = secure
        b[0x4800:] = b"\xff" * (0x8000 - 0x4800)
        return bytes(fix_crc(b))

    def test_table(self):
        self.assertEqual(set(romcheck.DUMPS), {"YGXP", "YGXE"})
        for code, e in romcheck.DUMPS.items():
            self.assertEqual((e["game_code"], e["revision"], e["size"]), (code, 0, 134217728))
            self.assertEqual(len(e["sha1"]), 40)
        self.assertEqual({k: romcheck.DUMPS["YGXP"][k] for k in romcheck.EXPECT}, romcheck.EXPECT)   # EU unchanged
        self.assertNotEqual(romcheck.EXPECT["sha1"], romcheck.EXPECT_US["sha1"])
        self.assertIsNone(romcheck.dump_for("YGXJ"))
        self.assertEqual(romcheck.code_of(b"\0" * 12 + b"YGXE" + b"\0" * 8), "YGXE")
        self.assertEqual(romcheck.code_of(b"\0" * 5), "")
        for name in ("read_delta", "make_delta", "delta_path", "have_delta", "DELTA", "DELTA_MAGIC"):
            self.assertFalse(hasattr(romcheck, name), name)          # the delta files are gone (v0.4.0)

    def test_verify_names_the_dump_by_game_code(self):
        # the right code, wrong content: the message asks for THAT dump's SHA-1 and not the other one's
        us = self.synth(b"YGXE", bytes(0x800))
        with self.assertRaisesRegex(romcheck.RomError, "expected " + romcheck.EXPECT_US["sha1"]):
            romcheck.verify(us)
        eu = self.synth(b"YGXP", bytes(0x800))
        with self.assertRaisesRegex(romcheck.RomError, "expected " + romcheck.EXPECT["sha1"]):
            romcheck.verify(eu)
        with self.assertRaisesRegex(romcheck.RomError, r"YGXP .*or YGXE"):
            romcheck.verify(self.synth(b"YGXJ", bytes(0x800)))

    def test_secure_area(self):
        """the constructed region: zero but the two SWI stubs (svc 3; bx lr / svc 0xB; bx lr) at the dump's places"""
        for code, (wait, cpuset) in (("YGXP", (0x30E, 0x652)), ("YGXE", (0x1D4, 0x7A0))):
            sa = romcheck.secure_area(code)
            self.assertEqual(len(sa), 0x800)
            self.assertEqual(sa[wait:wait + 4], bytes.fromhex("03df7047"))       # svc 3; bx lr
            self.assertEqual(sa[cpuset:cpuset + 4], bytes.fromhex("0bdf7047"))   # svc 0xB; bx lr
            self.assertEqual(wait % 2, 0)                                        # Thumb: halfword aligned
            self.assertEqual(cpuset % 2, 0)
            self.assertEqual(sum(1 for x in sa if x), 8)                         # nothing else is set (2 x 4 bytes)
            self.assertEqual(sa.count(0), 0x800 - 8)

    def test_normalise_every_form_gives_one_result(self):
        """for each dump: the constructed form, a decrypted-looking one, an encrypted-looking one (stand-in bytes),
        and a trimmed one all normalise to the same bytes; what stood at 0x4000..0x47FF does not matter (expect
        swaps in a small size and SHA-1: the real ones are 128 MB)"""
        import hashlib
        for code in (b"YGXP", b"YGXE"):
            c = code.decode()
            norm = bytearray(self.synth(code, romcheck.secure_area(c), tail=b"\0"))
            e = {"sha1": hashlib.sha1(bytes(norm)).hexdigest(), "size": len(norm)}
            forms = {}
            for name, sec, tail in (("constructed", romcheck.secure_area(c), b"\0"),
                                    ("decrypted", (bytes.fromhex("ffdeffe7ffdeffe7") + bytes(range(1, 256)) * 8)[:0x800],
                                     b"\xff"),
                                    ("encrypted", bytes((i * 37 + 11) & 255 for i in range(0x800)), b"\x55"),
                                    ("zeros", bytes(0x800), b"\0")):
                f = bytearray(norm)
                f[0x4000:0x4800] = sec
                f[0x200:0x3000] = tail * 0x2E00
                forms[name] = bytes(f)
            for name, f in forms.items():
                out, steps = romcheck.normalise(f, expect=e)
                self.assertEqual(out, bytes(norm), (c, name))
                if name == "constructed":
                    self.assertEqual(steps, [])
                    self.assertIs(out, f)
                else:
                    self.assertTrue(steps and not any("delta" in t for t in steps), (c, name, steps))
            # a modified byte outside the region: never repaired, never guessed
            bad = bytearray(forms["encrypted"])
            bad[0x5000] ^= 1
            out, steps = romcheck.normalise(bytes(bad), expect=e)
            self.assertEqual((out, steps), (bytes(bad), []))
            # the other dump's stubs in the region are just more overwritten bytes: the header's game code decides
            other = "YGXE" if c == "YGXP" else "YGXP"
            wrong = bytearray(forms["encrypted"])
            wrong[0x4000:0x4800] = romcheck.secure_area(other)
            self.assertEqual(romcheck.normalise(bytes(wrong), expect=e)[0], bytes(norm))

    def test_build_picks_recipe_and_hot_seed(self):
        from ctwbuild import build
        res = {"recipe": Path("a.json"), "recipe_us": Path("b.json")}
        with self.assertRaises(build.BuildError):                    # neither file exists here
            build.recipe_for(res, b"\0" * 12 + b"YGXE")
        with tempfile.TemporaryDirectory() as d:
            res = {"recipe": Path(d) / "eu.json", "recipe_us": Path(d) / "us.json"}
            for p in res.values():
                p.write_text("{}")
            self.assertEqual(build.recipe_for(res, b"\0" * 12 + b"YGXE"), res["recipe_us"])
            self.assertEqual(build.recipe_for(res, b"\0" * 12 + b"YGXP"), res["recipe"])
        self.assertTrue(romcheck.DUMPS["YGXP"]["hot_seed"])
        self.assertFalse(romcheck.DUMPS["YGXE"]["hot_seed"])

    def test_load_rom_messages(self):
        from ctwbuild import build
        with tempfile.TemporaryDirectory() as d:
            for code, word in ((b"YGXJ", "японская"), (b"ABCD", "другая игра")):
                p = Path(d) / "x.nds"
                p.write_bytes(self.synth(code, bytes(0x800)))
                with self.assertRaises(build.BuildError) as cm:
                    build.load_rom(p)
                self.assertIn("YGXE", cm.exception.text("ru"))
                self.assertIn("YGXP", cm.exception.text("ru"))


@unittest.skipUnless(ROM.exists(), "needs the ROM")
class Encrypted(unittest.TestCase):
    """the real ROM with stand-in bytes where an encrypted dump has its own (header tail data, secure area)"""
    @classmethod
    def setUpClass(cls):
        cls.raw = romcheck.load_raw(ROM)
        cls.rom = romcheck.normalise(cls.raw)[0]               # the supported (normalised) dump
        cls.used = nds.Header(cls.rom).used_size
        head = bytearray(cls.raw[:romcheck.HEAD])
        head[0x378:0x3A0] = bytes(range(1, 41))                  # stand-ins for the dump's header-tail data
        head[0xF80:0x1000] = bytes(range(128, 256))
        head[romcheck.SECURE_OFF:] = bytes((i * 131 + 7) & 255 for i in range(romcheck.SECURE_LEN))
        cls.enc = bytes(head) + cls.raw[romcheck.HEAD:]
        head[romcheck.SECURE_OFF:] = bytes(romcheck.SECURE_LEN)
        cls.junk = bytes(head) + cls.raw[romcheck.HEAD:]       # anything at all in the region

    def test_secure_region_is_constructed(self):
        h = nds.Header(self.rom)
        sa = self.rom[romcheck.SECURE_OFF:romcheck.HEAD]
        self.assertEqual(sa, romcheck.secure_area(h.game_code))
        self.assertEqual(self.rom[0x200:0x4000], bytes(0x3E00))

    def test_forms(self):
        self.assertNotEqual(romcheck.form(self.enc), "decrypted")
        self.assertTrue(nds.header_crc_ok(self.enc))

    def test_every_form_gives_the_same_rom(self):
        for name, f in (("as dumped", self.raw), ("normalised", self.rom), ("encrypted-like", self.enc),
                        ("zeros in the region", self.junk)):
            out, steps = romcheck.normalise(f)
            self.assertEqual(out, self.rom, name)
            self.assertFalse(romcheck.verify(out)["trimmed"])
        self.assertIs(romcheck.normalise(self.rom)[0], self.rom)
        self.assertEqual(romcheck.normalise(self.rom)[1], [])
        self.assertEqual(len(romcheck.normalise(self.enc)[1]), 2)

    def test_encrypted_refused_as_is(self):
        with self.assertRaisesRegex(romcheck.RomError, "SHA-1"):
            romcheck.verify(self.enc)

    def test_encrypted_trimmed(self):
        out, steps = romcheck.normalise(self.enc[:self.used])
        self.assertEqual(out, self.rom[:self.used])
        self.assertTrue(romcheck.verify(out)["trimmed"])
        self.assertEqual(romcheck.padded(out), self.rom)

    def test_header_tail_only(self):
        """a dump with a 0xFF-filled header tail"""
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
        with self.assertRaisesRegex(romcheck.RomError, "not the supported dump"):
            romcheck.verify(out)

    def test_load_normalises(self):
        """load() of a file in another form gives the supported dump (trimmed here to keep the file small)"""
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "enc.nds"
            p.write_bytes(self.enc[:self.used])
            self.assertEqual(romcheck.load(p), self.rom[:self.used])

    @unittest.skipUnless(os.environ.get("CTW_ROM_ENC"), "set CTW_ROM_ENC to a real encrypted dump")
    def test_real_encrypted_dump(self):
        raw = romcheck.load_raw(os.environ["CTW_ROM_ENC"])
        out, steps = romcheck.normalise(raw)
        self.assertEqual(out, self.rom)
        self.assertEqual(len(steps), 2)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0], "-v"])
