"""The builder's own pieces that need no ROM, no ISO and no tools: the disc image reader (a synthetic ISO9660 and
the same as CSO), the fixed station slots, the icons, the Russian refusals, the seed heat map and starter save checks, the titles, the disk-space estimate, the cleanup
after a failed build, cancelling a running conversion, the Mac app's engine protocol (`ctw.py api`).  One test
(RomOnlyBuild) needs the ROM (game/rom/ctw.nds or CTW_ROM), makerom, bannertool and the port's ELF; it is skipped
without them.  The other systems' branches (Windows, Linux) are in test_portable.py.

    python3 -I builder/tests/test_builder.py

Nothing private is written outside a temporary folder."""
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "builder"))
from ctwbuild import audio, build, bundle, cia, icons, iso, macapp   # noqa: E402

SEC = 2048
PROFILE = audio.load_profile(ROOT / "builder" / "profiles" / "default.json")
# build.run refuses to start without our ELF and makerom / bannertool (a checkout without them, the CI): the
# tests of what a started build does skip then
BUILDER_COMPLETE = all(Path(build.resources()[k]).is_file() for k in ("elf", "makerom", "bannertool"))


def at3(samples, rate=44100, ch=2, delay=368, size=None):
    """a RIFF header shaped like an .AT3 (fmt, fact, data), padded to `size` bytes"""
    fmt = struct.pack("<HHIIHH", 0xFFFE, ch, rate, 16000, 372, 0) + bytes(34)
    fact = struct.pack("<II", samples, delay)
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"fact" + struct.pack("<I", 8) + fact + b"data"
    n = max((size or 256) - len(body) - 12, 0)
    body += struct.pack("<I", n) + bytes(n)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def sfo(disc_id):
    key, val = b"DISC_ID\0", disc_id.encode() + b"\0"
    val = val.ljust(16, b"\0")
    head = b"\0PSF" + struct.pack("<4I", 0x101, 20 + 16, 20 + 16 + len(key), 1)
    return head + struct.pack("<HHIII", 0, 0x0204, len(disc_id) + 1, 16, 0) + key + val


def make_iso(tree):
    """tree: {name: bytes | {..}} -> ISO9660 image bytes (one extent per file, version suffix ';1' on files)"""
    sectors = [b""] * 20                                    # 0..15 system, 16 PVD, 17 terminator, 18.. data

    def alloc(data):
        lba = len(sectors)
        for i in range(0, max(len(data), 1), SEC):
            sectors.append(data[i:i + SEC].ljust(SEC, b"\0"))
        return lba

    def record(name, lba, size, is_dir):
        r = bytearray(33 + len(name) + (1 - len(name) % 2))
        r[0] = len(r)
        struct.pack_into("<I", r, 2, lba)
        struct.pack_into(">I", r, 6, lba)
        struct.pack_into("<I", r, 10, size)
        struct.pack_into(">I", r, 14, size)
        r[25] = 2 if is_dir else 0
        r[32] = len(name)
        r[33:33 + len(name)] = name
        return bytes(r)

    def put_dir(d):
        entries = []
        for name, v in sorted(d.items()):
            if isinstance(v, dict):
                lba, size = put_dir(v)
                entries.append(record(name.encode(), lba, size, True))
            else:
                entries.append(record((name + ";1").encode(), alloc(v), len(v), False))
        body, sector = b"", record(b"\0", 0, SEC, True) + record(b"\1", 0, SEC, True)
        for e in entries:
            if len(sector) + len(e) > SEC:                  # records do not cross sectors
                body += sector.ljust(SEC, b"\0")
                sector = b""
            sector += e
        body += sector.ljust(SEC, b"\0")
        return alloc(body), len(body)

    root_lba, root_size = put_dir(tree)
    pvd = bytearray(SEC)
    pvd[0:6] = b"\x01CD001"
    pvd[6] = 1
    pvd[40:72] = b"TESTDISC".ljust(32)
    pvd[156:190] = record(b"\0", root_lba, root_size, True)
    sectors[16] = bytes(pvd)
    sectors[17] = b"\xffCD001\x01".ljust(SEC, b"\0")
    return b"".join(s.ljust(SEC, b"\0") for s in sectors)


def make_cso(image, block=SEC):
    n = (len(image) + block - 1) // block
    head = b"CISO" + struct.pack("<IQIBBH", 24, len(image), block, 1, 0, 0)
    off, index, body = 24 + 4 * (n + 1), [], b""
    for i in range(n):
        raw = image[i * block:(i + 1) * block]
        c = zlib.compressobj(6, zlib.DEFLATED, -15)
        z = c.compress(raw) + c.flush()
        if len(z) < len(raw) and i % 3:                     # every third block stays stored
            index.append(off + len(body))
            body += z
        else:
            index.append((off + len(body)) | 0x80000000)
            body += raw
    index.append(off + len(body))
    return head + struct.pack(f"<{n + 1}I", *index) + body


def psp_tree(disc="ULUS10490", sizes=None, drop=()):
    sizes = dict(sizes or PROFILE["audio"]["psp_iso"]["at3_sizes"])
    wad = {}
    for i, (name, size) in enumerate(sizes.items()):
        if name not in drop:                                # tiny stand-ins: only the directory sizes are real
            wad[name + ".AT3"] = at3(44100 * (i + 1), size=min(size, 300))
    return {"PSP_GAME": {"PARAM.SFO": sfo(disc), "USRDIR": {"WAD": wad}}}, sizes


class FakeImage:
    """an image whose WAD folder reports the profile's sizes (the real files would be 300 MB)"""

    def __init__(self, disc="ULUS10490", sizes=None, drop=()):
        want = dict(sizes or PROFILE["audio"]["psp_iso"]["at3_sizes"])
        self.files = {n + ".AT3": (100 + i, s) for i, (n, s) in enumerate(want.items()) if n not in drop}
        self.disc = disc

    def disc_id(self):
        return self.disc

    def listdir(self, _path):
        return dict(self.files)


class Iso(unittest.TestCase):
    def check(self, path):
        with iso.open_image(path) as img:
            self.assertEqual(img.disc_id(), "ULUS10490")
            files = img.listdir("PSP_GAME/USRDIR/WAD")
            self.assertIn("RADIO1.AT3", files)
            self.assertEqual(len(files), len(PROFILE["audio"]["psp_iso"]["at3_sizes"]))
            data = img.read_file("psp_game/usrdir/wad/radio1.at3")
            self.assertEqual(data[:4], b"RIFF")
            self.assertEqual(len(data), files["RADIO1.AT3"][1])
            out = Path(path).with_suffix(".out")
            img.extract("PSP_GAME/USRDIR/WAD/TOTH.AT3", out)
            self.assertEqual(out.read_bytes(), img.read_file("PSP_GAME/USRDIR/WAD/TOTH.AT3"))
            self.assertIsNone(img.size_of("PSP_GAME/USRDIR/WAD/NOPE.AT3"))
            self.assertEqual(img.listdir("NOPE"), {})

    def test_iso_and_cso(self):
        tree, _ = psp_tree()
        image = make_iso(tree)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.iso"
            p.write_bytes(image)
            self.check(p)
            c = Path(d) / "t.cso"
            c.write_bytes(make_cso(image))
            self.check(c)
            with iso.open_image(c) as img:
                self.assertEqual(img.kind, "cso")
                self.assertEqual(img.dev.read(0, len(image)), image)

    def test_not_an_image(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.iso"
            p.write_bytes(b"hello" * 20000)
            with self.assertRaises(iso.IsoError):
                iso.open_image(p)
            with self.assertRaises(build.BuildError):
                build.check_iso(p, PROFILE)


class IsoIdentity(unittest.TestCase):
    def test_right_disc(self):
        self.assertIsNone(audio.iso_problem(FakeImage(), PROFILE))
        self.assertIsNone(audio.iso_problem(FakeImage(disc="ULES01347"), PROFILE))   # same music, other id

    def test_other_game(self):
        self.assertEqual(audio.iso_problem(FakeImage(disc="ULUS00000", sizes={"MUSIC": 5}), PROFILE)[0],
                         "other_game")

    def test_no_sfo(self):
        self.assertEqual(audio.iso_problem(FakeImage(disc=""), PROFILE)[0], "not_psp")

    def test_modified(self):
        sizes = dict(PROFILE["audio"]["psp_iso"]["at3_sizes"])
        sizes["RADIO1"] += 4
        self.assertEqual(audio.iso_problem(FakeImage(sizes=sizes), PROFILE)[0], "modified")
        self.assertEqual(audio.iso_problem(FakeImage(drop=("TOTH",)), PROFILE)[0], "modified")


class Slots(unittest.TestCase):
    def mod(self, d, names):
        for n in names:
            (Path(d) / f"{n}.at3").write_bytes(at3(22050 * 60, rate=44100, ch=1))
        return d

    def test_catalog(self):
        cat = audio.catalog(PROFILE)
        self.assertEqual([s["slot"] for s in cat], list(range(30, 47)))
        self.assertEqual([s["slot"] for s in cat if not s["default"]], [43, 44, 45, 46])
        self.assertEqual({s["slot"]: s["name"] for s in cat}[38], "VLADIVOSTOK FM")
        for s in cat:
            self.assertLessEqual(len(s["name"]), audio.NAME_MAX)

    def test_fixed_slots(self):
        """a subset of the mod keeps every station's own number (psp_audio.py would renumber them)"""
        with tempfile.TemporaryDirectory() as d:
            self.mod(d, ["RADIO3", "TOTH", "ANVIL", "DFA"])
            jobs, notes = audio.plan(PROFILE, None, d, None)
            self.assertEqual([(j.slot, j.station) for j in jobs],
                             [(38, "VLADIVOSTOK FM"), (41, "THE CLASSICS"), (42, "JNR")])
            self.assertEqual({n[0] for n in notes}, {"missing_mod"})
            jobs, notes = audio.plan(PROFILE, None, d, [42, 43])
            self.assertEqual([(j.slot, j.station, j.rate) for j in jobs],
                             [(42, "JNR", 22050), (43, "MOD ANVIL", 22050)])
            self.assertEqual(notes, [])
            self.assertEqual(audio.stations_txt(jobs), "42 JNR\n43 MOD ANVIL\n")
            _jobs, notes = audio.plan(PROFILE, None, d, [30, 99])
            self.assertEqual(sorted(n[0] for n in notes), ["needs_iso", "unknown_slot"])

    def test_psp_plan(self):
        jobs, notes = audio.plan(PROFILE, FakeImage(), None, None)
        self.assertEqual(notes, [])
        self.assertEqual([j.slot for j in jobs],
                         [0, 1, 2, 3, 4, 5, 6, 7, 9, 10, 11, 12, 13, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28,
                          30, 31, 32, 33, 34, 35])
        self.assertEqual({j.slot for j in jobs if not j.looped}, {7, 9, 10})
        self.assertEqual([j.slot for j in jobs if j.station], [30, 31, 32, 33, 34, 35])
        jobs, _ = audio.plan(PROFILE, FakeImage(), None, [])          # no extra stations: the game's streams only
        self.assertEqual(max(j.slot for j in jobs), 28)

    def test_mod_folder_one_level_up(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "Audio").mkdir()
            self.mod(Path(d) / "Audio", ["RADIO1"])
            self.assertEqual(list(audio.mod_files(d)), ["RADIO1"])

    def test_estimate(self):
        size, seconds = audio.estimate_bytes(at3(44100 * 100, rate=44100, ch=2), 32000)
        self.assertAlmostEqual(seconds, 100.0)
        self.assertAlmostEqual(size, 32000 * 100 / 14 * 8 * 2, delta=64)


class Icons(unittest.TestCase):
    def test_default(self):
        d = icons.default_icon(43)
        self.assertTrue(icons.valid(d))
        self.assertEqual(len(d), 8 + 32 * 24 * 4)
        self.assertEqual(d[8 + 3], 0)                        # the corner is transparent
        self.assertNotEqual(icons.default_icon(44), d)

    def test_kept_icons(self):
        folder = ROOT / "builder" / "data" / "icons"
        if not folder.is_dir():
            self.skipTest("builder/data/icons not here")
        for s in audio.catalog(PROFILE):
            data, kind = icons.icon_for(s["slot"], folder)
            self.assertEqual(kind, "ours", s["slot"])
            self.assertTrue(icons.valid(data))
        self.assertEqual(icons.icon_for(49, folder)[1], "default")


class Refusals(unittest.TestCase):
    def test_rom(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.nds"
            p.write_bytes(bytes(0x9000))
            with self.assertRaises(build.BuildError) as e:
                build.load_rom(p)
            self.assertIn("Nintendo DS", str(e.exception))
            with self.assertRaises(build.BuildError):
                build.load_rom(Path(d) / "missing.nds")

    def test_dsp(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "dspfirm.cdc"
            p.write_bytes(bytes(49756))                      # the emulator's placeholder of zeros
            with self.assertRaises(build.BuildError):
                build.check_dsp(p)
            p.write_bytes(bytes(0x100) + b"DSP1" + bytes(49000))
            self.assertEqual(len(build.check_dsp(p)), 0x104 + 49000)


def hot_seed(magic=0x48575443, version=1, rom_size=0x08000000, block=0x2000, code=b"YGXP", heat=16384):
    return struct.pack("<4I", magic, version, rom_size, block) + code + bytes(range(256)) * (heat // 256)


def save_image(size=0x80000, game_id=0xA731B56F, slot=True, good_sum=True):
    d = bytearray(b"\xff" * size)
    d[8:0x2000] = bytes(0x2000 - 8)
    if slot:
        d[0x1EC:0x1EC + 0x48] = bytes(range(1, 0x49))       # a used slot header
    struct.pack_into("<2I", d, 0, game_id, (sum(d[8:0x2000]) + (0 if good_sum else 1)) & 0xFFFFFFFF)
    return bytes(d)


class Seeds(unittest.TestCase):
    """the heat map every build carries and the optional starter save: what the game itself would refuse is
    refused here (romcache.c hot_read, storage.c starter_save / image_state)"""

    def test_hot_seed(self):
        self.assertIsNone(build.hot_seed_problem(hot_seed()))
        for bad in (hot_seed(magic=0x48575442), hot_seed(version=2), hot_seed(rom_size=0x04000000),
                    hot_seed(block=0x1000), hot_seed(code=b"YGXE"), hot_seed()[:-1], hot_seed() + b"\0", b""):
            self.assertIsNotNone(build.hot_seed_problem(bad))

    def test_load_hot_seed(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "romhot_seed.bin"
            got, note = build.load_hot_seed({"hot_seed": p})               # missing: no error, a note
            self.assertIsNone(got)
            self.assertIn("romhot_seed.bin", note)
            p.write_bytes(b"CTWH" + bytes(100))                             # wrong: no error, a note
            got, note = build.load_hot_seed({"hot_seed": p})
            self.assertIsNone(got)
            self.assertTrue(note)
            p.write_bytes(hot_seed())
            self.assertEqual(build.load_hot_seed({"hot_seed": p}), (hot_seed(), None))

    def test_kept_hot_seed(self):
        p = ROOT / "builder" / "data" / "romhot_seed.bin"
        if not p.is_file():
            self.skipTest("builder/data/romhot_seed.bin not here")
        self.assertEqual(p.stat().st_size, 16404)
        self.assertIsNone(build.hot_seed_problem(p.read_bytes()))
        self.assertEqual(build.resources()["hot_seed"], p)

    def test_save(self):
        self.assertIsNone(build.save_problem(save_image()))
        for bad in (save_image(size=0x2000), save_image(game_id=0xA731B56E), save_image(good_sum=False),
                    save_image(slot=False), save_image() + b"\0", b""):
            self.assertIsNotNone(build.save_problem(bad))

    def test_load_starter_save(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "seed_save_100.sav"
            res = {"starter_save": p}
            self.assertFalse(build.starter_save_available(res))
            with self.assertRaises(build.BuildError) as e:                 # asked for and not there: Russian, clear
                build.load_starter_save(res)
            self.assertIn("seed_save_100.sav", str(e.exception))
            self.assertIn("тестового сохранения", str(e.exception))
            p.write_bytes(save_image(good_sum=False))
            self.assertFalse(build.starter_save_available(res))
            with self.assertRaises(build.BuildError):
                build.load_starter_save(res)
            p.write_bytes(save_image())
            self.assertTrue(build.starter_save_available(res))
            self.assertEqual(build.load_starter_save(res), save_image())

    def test_kept_save(self):
        p = ROOT / "builder" / "data" / "seed_save_100.sav"
        if not p.is_file():
            self.skipTest("builder/data/seed_save_100.sav not here (private)")
        self.assertIsNone(build.save_problem(p.read_bytes()))
        self.assertTrue(build.starter_save_available())

    def test_copy_seeds(self):
        """the release folder and the Mac app get both files when builder/data has them; the save is private"""
        with tempfile.TemporaryDirectory() as d:
            msg = []
            private = bundle.copy_seeds(Path(d), msg, "data")
            for name in bundle.SEEDS:
                here = (ROOT / "builder" / "data" / name).is_file()
                self.assertEqual((Path(d) / name).is_file(), here)
            self.assertEqual(private, ["data/seed_save_100.sav"]
                             if (ROOT / "builder" / "data" / "seed_save_100.sav").is_file() else [])
            self.assertEqual(len(msg), len(bundle.SEEDS))


class Titles(unittest.TestCase):
    """the name in the HOME menu (SMDH): the game's name; only a test / emulator build says what it is"""

    def test_titles(self):
        short = "GTA: Chinatown Wars (3DS edition)"
        self.assertEqual(cia.SHORT_TITLE, short)
        self.assertEqual(cia.PUBLISHER, "homebrew")
        self.assertEqual(cia.titles("t52", clean=True), (short, short))
        self.assertEqual(cia.titles("t52"), (short, short + " - test build t52"))        # dev callers: as before
        self.assertEqual(cia.titles("t52", emu=True), (short, short + " - emulator build t52"))
        self.assertEqual(cia.titles("t52", emu=True, clean=True)[1], short + " - emulator build t52")

    def test_limits(self):
        self.assertLessEqual(len(cia.SHORT_TITLE.encode("utf-16-le")) // 2, 0x40)
        fit = "x" * (0x80 - len(cia.SHORT_TITLE + " - test build "))
        self.assertEqual(len(cia.titles(fit)[1]), 0x80)
        with self.assertRaises(cia.CiaError):
            cia.titles(fit + "x")

    def test_set_titles(self):
        """bannertool cuts the titles at half the field: set_titles writes them in full, in all 16 languages"""
        smdh = b"SMDH" + bytes(4) + b"\x01" * (16 * 0x200) + b"rest"
        long_title = cia.SHORT_TITLE + " - test build " + "x" * 70
        got = cia.set_titles(smdh, cia.SHORT_TITLE, long_title)
        self.assertEqual((len(got), got[:8], got[-4:]), (len(smdh), smdh[:8], b"rest"))
        for lang in (0, 1, 15):
            o = 8 + 0x200 * lang
            self.assertEqual(got[o:o + 0x80].decode("utf-16-le").rstrip("\0"), cia.SHORT_TITLE)
            self.assertEqual(got[o + 0x80:o + 0x180].decode("utf-16-le").rstrip("\0"), long_title)
            self.assertEqual(got[o + 0x180:o + 0x200].decode("utf-16-le").rstrip("\0"), "homebrew")
        with self.assertRaises(cia.CiaError):
            cia.set_titles(b"nope", "a", "b")

    def test_note_names_the_game(self):
        r = {"cia": "/x/CTW-port-t.cia", "bytes": 1, "stations": [], "tag": "t", "test": False,
             "dsp_inside": True, "audio": False, "made": "2026-12-07 00:00"}
        t = build.install_note(r)
        self.assertIn(f"Программы -> {cia.SHORT_TITLE} -> Удалить", t)
        self.assertIn(f"Titles -> {cia.SHORT_TITLE} -> Delete title", t)
        self.assertNotIn("CTW port", t)
        self.assertIn("CTW-port-t.cia", t)                  # the file name pattern stays


class Notes(unittest.TestCase):
    """the how-to of a self-contained product: save inside the game, export / import, logs of a test build"""

    def note(self, test, dsp=False, stations=(), save=False):
        r = {"cia": "/x/CTW-port-t.cia", "bytes": 1, "stations": list(stations), "tag": "t", "test": test,
             "dsp_inside": dsp, "audio": True, "made": "2026-12-05 00:00", "starter_save": save}
        return build.install_note(r), build.result_notes(r)

    def test_product(self):
        t, n = self.note(False)
        for want in ("FBI", "3ds/ctw_save/ctw.sav", "Export save to SD", "Import save from SD", "удалится",
                     "3ds/dspfirm.cdc"):
            self.assertIn(want, t)
        self.assertNotIn("3ds/ctw_logs", t)
        self.assertNotIn("3ds/ctw/ctw.nds", t)             # no renaming of dev folders any more
        self.assertNotIn("3ds/ctw/audio", t)
        self.assertNotIn("sdcard", t)
        self.assertTrue(any("Export save to SD" in x for x in n))
        self.assertNotIn("ТЕСТОВОЕ СОХРАНЕНИЕ", t)

    def test_starter_save(self):
        t, _n = self.note(False, save=True)
        self.assertEqual(sum("ТЕСТОВОЕ СОХРАНЕНИЕ" in line for line in t.splitlines()), 1)
        self.assertIn("100 %", t)

    def test_test_build(self):
        t, n = self.note(True, dsp=True, stations=[{"slot": 36, "name": "MASSIVE B"}])
        self.assertIn("3ds/ctw_logs", t)
        self.assertTrue(any("3ds/ctw_logs" in x for x in n))
        self.assertNotIn("dspfirm", t)
        self.assertIn("a36  MASSIVE B", t)


class Options(unittest.TestCase):
    def test_from_dict(self):
        o = build.options_from_dict({"nds": "/a.nds", "out": "/o", "iso": "", "stations": ["36", 37], "kind": "small",
                                     "test": 1, "jobs": "2", "emu_elf": "/x.elf"})
        self.assertEqual((o.nds, o.out, o.iso, o.stations, o.test, o.jobs, o.keep_work, o.emu_elf),
                         ("/a.nds", "/o", None, [36, 37], True, 2, False, None))   # old "kind" ignored, no emu
        self.assertFalse(hasattr(o, "kind"))
        o = build.options_from_dict({})
        self.assertEqual((o.stations, o.test, o.starter_save), (None, False, False))
        self.assertFalse(build.Options("/a.nds", "/o").starter_save)
        self.assertTrue(build.Options("/a.nds", "/o", starter_save=1).starter_save)
        self.assertTrue(build.options_from_dict({"starter_save": True}).starter_save)
        self.assertFalse(build.options_from_dict({"starter_save": False, "test": True}).starter_save)

    def test_cli_starter_save(self):
        """--starter-save is an option of `ctw.py build` (the build then stops at the missing .nds, not at usage)"""
        if not BUILDER_COMPLETE:
            self.skipTest("the port's ELF or makerom / bannertool are not here: a build stops at that first")
        r = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(ROOT / "builder" / "ctw.py"), "build",
                            "--nds", "/no.nds", "--out", "/tmp/x", "--starter-save"], capture_output=True,
                           encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertIn("FAILED: Файл игры (.nds) не найден", r.stdout)

    def test_cli_kind(self):
        r = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(ROOT / "builder" / "ctw.py"), "build",
                            "--nds", "/no.nds", "--out", "/tmp/x", "--kind", "small"], capture_output=True,
                           encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertIn("--kind small was removed", r.stdout)


class Naming(unittest.TestCase):
    """distinct names, never an earlier result (the user 2026-12-05: two builds in a row replaced each other)"""

    def test_base(self):
        self.assertEqual(build.base_name("t", False, 0, False), "CTW-port-t")
        self.assertEqual(build.base_name("t", True, 7, False), "CTW-port-t-psp-st7")
        self.assertEqual(build.base_name("t", True, 13, True, emu=True), "CTW-port-t-psp-st13-test-emu")
        self.assertEqual(build.base_name("t", False, 0, False, save=True), "CTW-port-t-save")
        self.assertEqual(build.base_name("t", False, 0, True, save=True), "CTW-port-t-save-test")
        self.assertEqual(build.base_name("t", True, 13, True, emu=True, save=True),
                         "CTW-port-t-psp-st13-save-test-emu")

    def test_free_name(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            self.assertEqual(build.output_name(d, "CTW-port-t"), "CTW-port-t")
            (d / "CTW-port-t.cia").write_bytes(b"old")
            self.assertEqual(build.output_name(d, "CTW-port-t"), "CTW-port-t (2)")
            (d / "CTW-port-t (2).txt").write_text("a how-to alone also takes the name")
            self.assertEqual(build.output_name(d, "CTW-port-t"), "CTW-port-t (3)")
            st = {"mine": []}
            self.assertEqual(build._reserve(d, "CTW-port-t", st), "CTW-port-t (3)")
            self.assertEqual(st["mine"], [d / "CTW-port-t (3).cia", d / "CTW-port-t (3).txt"])
            self.assertEqual(build.output_name(d, "CTW-port-t"), "CTW-port-t (4)")
            self.assertEqual((d / "CTW-port-t.cia").read_bytes(), b"old")

    def test_estimate_name(self):
        with tempfile.TemporaryDirectory() as d:
            desc = {"stations": [{"slot": 36, "available": True, "default": True, "bytes": 1}], "base_bytes": 0}
            self.assertEqual(build.estimate(build.Options(None, d, tag="t"), desc)["name"], "CTW-port-t-st1.cia")
            (Path(d) / "CTW-port-t-st1.cia").write_bytes(b"")
            self.assertEqual(build.estimate(build.Options(None, d, tag="t"), desc)["name"], "CTW-port-t-st1 (2).cia")
            self.assertEqual(build.estimate(build.Options(None, d, tag="t", stations=[], test=True), desc)["name"],
                             "CTW-port-t-test.cia")
            self.assertEqual(build.estimate(build.Options(None, d, tag="t", stations=[], test=True,
                                                          starter_save=True), desc)["name"],
                             "CTW-port-t-save-test.cia")
            self.assertEqual(build.estimate(build.Options(None, d, tag="t", starter_save=True), desc)["name"],
                             "CTW-port-t-st1-save.cia")


class Space(unittest.TestCase):
    def desc(self):
        st = [{"slot": 30 + i, "available": True, "default": i < 3, "bytes": (i + 1) << 20} for i in range(5)]
        return {"stations": st, "base_bytes": 100 << 20}

    def test_grows_with_stations(self):
        d, last = self.desc(), -1
        for n in range(6):
            e = build.estimate(build.Options(None, "/tmp", stations=[30 + i for i in range(n)]), d)
            self.assertGreater(e["peak_bytes"], last)
            last = e["peak_bytes"]
        self.assertEqual(build.estimate(build.Options(None, "/tmp"), d)["stations"], [30, 31, 32])

    def test_size(self):
        rom = 134217728
        e = build.space(200 << 20, "/tmp")
        cia = (rom + (200 << 20)) * 129 // 128 + build.CIA_EXTRA
        self.assertEqual((e["final_bytes"], e["cia_bytes"]), (cia, cia))
        self.assertEqual(e["peak_bytes"], (200 << 20) + rom + cia + build.TEMP_EXTRA)
        self.assertNotIn("sd_bytes", e)
        # measured 2026-12-03: ISO + 13 stations, .ctwa estimate 595,390,416 B -> CTW-port-test47-full.cia 738,526,144
        self.assertTrue(0 < build.space(595390416, "/tmp")["cia_bytes"] - 738526144 < (4 << 20))
        self.assertFalse(build.space(5 << 30, "/tmp")["fat32_ok"])
        self.assertGreater(build.space(0, "/no/such/folder/yet")["free_bytes"], 0)   # nearest parent


class Cleanup(unittest.TestCase):
    def test_failed_build_leaves_nothing(self):
        if not BUILDER_COMPLETE:
            self.skipTest("the port's ELF or makerom / bannertool are not here: a build stops before its cleanup")
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d) / "x.nds"
            bad.write_bytes(bytes(0x9000))
            out = Path(d) / "new" / "out"                     # made by the run: removed again
            with self.assertRaises(build.BuildError):
                build.run(build.Options(bad, out), log=lambda s: None)
            self.assertFalse(out.exists())
            out = Path(d) / "old"                             # the user's folder: only our work/ goes
            (out / "work" / "audio_cache").mkdir(parents=True)
            (out / "work" / "audio_cache" / "a30.ctwa").write_bytes(b"x")
            (out / "mine.txt").write_text("keep")
            (out / "CTW-port-dev.cia").write_bytes(b"an earlier result")    # never removed by a failed run
            (out / "CTW-port-dev.txt").write_text("its how-to")
            with self.assertRaises(build.BuildError):
                build.run(build.Options(bad, out), log=lambda s: None)
            self.assertEqual(sorted(p.name for p in out.iterdir()), ["CTW-port-dev.cia", "CTW-port-dev.txt",
                                                                      "mine.txt"])
            (out / "work" / "notes").mkdir(parents=True)      # a "work" folder of the user's own: it stays
            (out / "work" / "notes" / "n.txt").write_text("keep")
            (out / "work" / "audio_cache").mkdir()
            with self.assertRaises(build.BuildError):
                build.run(build.Options(bad, out), log=lambda s: None)
            self.assertTrue((out / "work" / "notes" / "n.txt").is_file())
            self.assertFalse((out / "work" / "audio_cache").exists())


class Cancel(unittest.TestCase):
    """terminate_all() ends a running ffmpeg / dspenc pair at once (a long mod station takes about a minute)"""

    @unittest.skipIf(os.name == "nt", "the stand-in ffmpeg / dspenc are sh scripts")
    def test_terminate_running_conversion(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "ffmpeg").write_bytes(b"#!/bin/sh\nexec sleep 30\n")
            (d / "dspenc").write_bytes(b"#!/bin/sh\nexec cat > \"$4\"\n")   # $4: a name in its own folder
            for t in ("ffmpeg", "dspenc"):
                (d / t).chmod(0o755)
            src = d / "RADIO1.at3"
            src.write_bytes(at3(22050 * 60, ch=1))
            j = audio.Job(36, "MASSIVE B", 22050, True, station="MASSIVE B", path=src)
            stop = threading.Event()
            threading.Timer(0.5, lambda: (stop.set(), audio.terminate_all())).start()
            t0 = time.time()
            with self.assertRaises(audio.AudioError) as e:
                audio.run([j], d / "cache", d / "ffmpeg", d / "dspenc", log=lambda s: None, cancelled=stop.is_set)
            self.assertLess(time.time() - t0, 10)
            self.assertIn("cancelled", str(e.exception))
            self.assertEqual([p.name for p in (d / "cache").iterdir() if p.is_file()], [])   # no .part left
            self.assertEqual(audio._LIVE, set())


def api(req, timeout=60):
    r = subprocess.run([sys.executable, "-I", "-B", str(ROOT / "builder" / "ctw.py"), "api"],
                       input=(json.dumps(req) + "\n").encode(), capture_output=True, timeout=timeout)
    lines = [json.loads(x) for x in r.stdout.decode("ascii").splitlines()]
    return r.returncode, lines


class Api(unittest.TestCase):
    """the Mac app's engine protocol (ctwbuild/api.py): JSON Lines, ASCII only"""

    def test_env(self):
        rc, lines = api({"cmd": "env"})
        self.assertEqual(rc, 0)
        e = lines[-1]["data"]
        self.assertEqual(lines[-1]["t"], "result")
        res = build.resources()                                   # a checkout without the tools (CI): false
        self.assertEqual(e["tools"], {t: Path(res[t]).is_file() for t in ("makerom", "bannertool", "ffmpeg",
                                                                             "dspenc")})
        self.assertIn("rosetta_needed", e)
        if sys.platform != "darwin":                              # Mach-O and Rosetta: macOS only
            self.assertEqual((e["ffmpeg_arch"], e["rosetta_needed"], e["rosetta_ok"]), ([], False, True))
        self.assertIn(e["machine"], ("arm64", "x86_64"))
        self.assertEqual(e["default_out"], build.default_out())
        self.assertEqual(e["embedded_stations"], [])              # the project carries no stations folder

    def test_describe(self):
        rc, lines = api({"cmd": "describe"})
        self.assertEqual(rc, 0)
        d = lines[-1]["data"]
        self.assertEqual(len(d["stations"]), 17)
        self.assertIn("peak_bytes", d["estimate"])
        self.assertEqual(d["starter_save_available"], build.starter_save_available())
        if d["starter_save_available"]:
            with tempfile.TemporaryDirectory() as out:
                rc, lines = api({"cmd": "describe", "out": out, "starter_save": True, "stations": [], "tag": "t"})
                self.assertEqual(lines[-1]["data"]["estimate"]["name"], "CTW-port-t-save.cia")
        rc, lines = api({"cmd": "describe", "nds": str(ROOT / "builder" / "ctw.py"), "out": "/tmp/нет такой папки"})
        self.assertEqual(rc, 0)
        self.assertFalse(lines[-1]["data"]["rom"]["ok"])
        self.assertIn("Nintendo DS", lines[-1]["data"]["rom"]["text"])

    def test_build_error_and_bad_request(self):
        with tempfile.TemporaryDirectory() as d:
            rc, lines = api({"cmd": "build", "nds": str(Path(d) / "missing.nds"), "out": str(Path(d) / "o")})
            self.assertEqual(rc, 1)
            self.assertEqual(lines[-1]["t"], "error")
            self.assertFalse(lines[-1]["cancelled"])
            self.assertFalse((Path(d) / "o").exists())
        rc, lines = api({"cmd": "nope"})
        self.assertEqual((rc, lines[-1]["t"]), (2, "error"))


class AppStations(unittest.TestCase):
    def test_none(self):
        self.assertEqual(macapp.station_files("none"), [])

    def test_default_checked(self):
        m = macapp.mod_identity()
        if not m or not (ROOT / m["dir"]).is_dir():
            self.skipTest("profiles/mod.local.json or the mod folder is not here")
        got = macapp.station_files("default")
        self.assertEqual([s["slot"] for s, _p, _r in got], [36, 37, 38, 39, 40, 41, 42])
        with tempfile.TemporaryDirectory() as d:          # a changed file is refused
            for _s, p, _r in got:
                (Path(d) / p.name).write_bytes(b"not the mod")
            with self.assertRaises(macapp.AppError):
                macapp.station_files("default", mod=d)


ROM = Path(os.environ.get("CTW_ROM") or ROOT / "game" / "rom" / "ctw.nds")


@unittest.skipUnless(ROM.is_file() and BUILDER_COMPLETE, "needs the ROM, makerom, bannertool and the port's ELF")
class RomOnlyBuild(unittest.TestCase):
    """a whole build without music: OUT holds the .cia and its how-to only (no work/ left over)"""

    def test_two_builds_keep_both(self):
        """OUT holds the .cia and its how-to only (no work/ left over); a second build of the same content into the
        same folder gets " (2)" and the first result stays untouched; romfs has product.txt + clean.txt, no
        hdcars.bin; the exheader has the 4 MB save archive"""
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "out"
            r1 = build.run(build.Options(str(ROM), str(out), stations=[], tag="unittest", keep_work=True),
                           log=lambda s: None)
            romfs = out / "work" / "romfs"
            self.assertEqual((romfs / "product.txt").read_bytes(), b"product build unittest\n")   # LF everywhere
            self.assertEqual((romfs / "clean.txt").read_bytes(), b"clean build: no logs, no TEST page\n")
            self.assertTrue((romfs / "clean.txt").is_file())
            self.assertFalse((romfs / "hdcars.bin").exists())
            self.assertFalse((romfs / "ctw.sav").exists())                  # starter_save is off by default
            self.assertFalse(r1["starter_save"])
            seed = ROOT / "builder" / "data" / "romhot_seed.bin"
            self.assertEqual(r1["hot_seed"], seed.is_file())
            if seed.is_file():
                self.assertEqual((romfs / "romhot.bin").read_bytes(), seed.read_bytes())
            smdh = (out / "work" / "cia" / "icon.smdh").read_bytes()         # a clean build: both titles the name
            for off, units in ((8, 0x40), (0x88, 0x80)):
                self.assertEqual(smdh[off:off + 2 * units].decode("utf-16-le").rstrip("\0"), cia.SHORT_TITLE)
            import shutil
            shutil.rmtree(out / "work")
            first = (out / "CTW-port-unittest.cia").read_bytes()
            r2 = build.run(build.Options(str(ROM), str(out), stations=[], tag="unittest"), log=lambda s: None)
            self.assertEqual(sorted(p.name for p in out.iterdir()),
                             ["CTW-port-unittest (2).cia", "CTW-port-unittest (2).txt",
                              "CTW-port-unittest.cia", "CTW-port-unittest.txt"])
            self.assertEqual(Path(r1["cia"]).name, "CTW-port-unittest.cia")
            self.assertEqual((r2["name"], Path(r2["txt"]).name), ("CTW-port-unittest (2).cia",
                                                                  "CTW-port-unittest (2).txt"))
            self.assertEqual((out / "CTW-port-unittest.cia").read_bytes(), first)
            self.assertIn("CTW-port-unittest (2).cia", (out / "CTW-port-unittest (2).txt").read_text(encoding="utf-8"))
            from ctwbuild import exheader
            self.assertEqual(exheader.parse(first)["save_size"], 4 << 20)

    def test_starter_save_build(self):
        """--starter-save --test: romfs:/ctw.sav is the builder's save, the name has -save-test, the how-to says
        so, the long title says "test build"; without the file the build is refused and leaves nothing"""
        save = ROOT / "builder" / "data" / "seed_save_100.sav"
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "out"
            opts = build.Options(str(ROM), str(out), stations=[], tag="unittest", keep_work=True, test=True,
                                 starter_save=True)
            real = build.resources

            def no_save():
                return dict(real(), starter_save=Path(d) / "missing.sav")
            build.resources = no_save
            try:
                with self.assertRaises(build.BuildError) as e:
                    build.run(build.Options(str(ROM), str(out), stations=[], tag="unittest", starter_save=True),
                              log=lambda s: None)
            finally:
                build.resources = real
            self.assertIn("seed_save_100.sav", str(e.exception))
            self.assertFalse(out.exists())
            if not save.is_file():
                self.skipTest("builder/data/seed_save_100.sav not here (private)")
            r = build.run(opts, log=lambda s: None)
            self.assertEqual(r["name"], "CTW-port-unittest-save-test.cia")
            self.assertTrue(r["starter_save"])
            self.assertEqual((out / "work" / "romfs" / "ctw.sav").read_bytes(), save.read_bytes())
            self.assertIn("ТЕСТОВОЕ СОХРАНЕНИЕ", Path(r["txt"]).read_text(encoding="utf-8"))
            smdh = (out / "work" / "cia" / "icon.smdh").read_bytes()
            self.assertEqual(smdh[0x88:0x188].decode("utf-16-le").rstrip("\0"),
                             cia.SHORT_TITLE + " - test build unittest")


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0], "-v"])
