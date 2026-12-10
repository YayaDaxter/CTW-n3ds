"""The builder's own pieces that need no ROM, no ISO and no tools: the disc image reader (a synthetic ISO9660 and
the same as CSO), the fixed station slots, the icons, the Russian refusals, the seed heat map and starter save checks, the titles, the disk-space estimate, the cleanup
after a failed build, cancelling a running conversion, the Mac app's engine protocol (`ctw.py api`).  One test
(RomOnlyBuild) needs the ROM (game/rom/ctw.nds or CTW_ROM), makerom, bannertool and the port's ELF; it is skipped
without them.  The other systems' branches (Windows, Linux) are in test_portable.py.

    python3 -I builder/tests/test_builder.py

Nothing private is written outside a temporary folder."""
import hashlib
import json
import os
import re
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
from ctwbuild import audio, build, bundle, cia, icons, iso, macapp, stationpack   # noqa: E402
from ctwbuild import rom as romcheck   # noqa: E402

SEC = 2048
PROFILE = audio.load_profile(ROOT / "builder" / "profiles" / "default.json")
# build.run refuses to start without our ELF and makerom / bannertool (a checkout without them, the CI): the
# tests of what a started build does skip then
BUILDER_COMPLETE = all(Path(build.resources()[k]).is_file() for k in ("elf", "makerom", "bannertool"))


def swift_rows():
    """the Mac window's text table (builder/macapp/Strings.swift): {key: (Russian, English)}; a row is
    Row("key", "ru" + "...", "en" + "...")"""
    text = (ROOT / "builder" / "macapp" / "Strings.swift").read_text(encoding="utf-8")
    text = text[text.index("static let rows: [Row] = ["):]
    rows = {}
    for m in re.finditer(r'\bRow\(', text):
        parts, cur, pos = [], "", m.end()
        while True:
            t = re.compile(r'\s*(?:"((?:[^"\\]|\\.)*)"|([+,)]))').match(text, pos)
            assert t, text[pos:pos + 60]
            pos = t.end()
            if t.group(2) is None:
                assert "\\" not in t.group(1), t.group(1)      # no escapes in the table: the text is read as it is
                cur += t.group(1)
            elif t.group(2) != "+":
                parts.append(cur)
                cur = ""
                if t.group(2) == ")":
                    break
        assert len(parts) == 3 and parts[0] not in rows, parts
        rows[parts[0]] = (parts[1], parts[2])
    return rows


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
        names = {s["slot"]: s["name"] for s in cat}
        self.assertEqual(names[38], "VLADIVOSTOK FM")
        self.assertEqual([names[n] for n in (43, 44, 45, 46)],          # named by the owner, 2026-12-08
                         ["RADIO BROKER", "VICE CITY FM", "K109 THE STUDIO", "LIBERTY ROCK RADIO"])
        self.assertEqual([s["file"] for s in cat if not s["default"]], ["ANVIL", "CHINESE", "KHALIL", "TORTOISE"])
        self.assertFalse([s for s in cat if "not identified" in s["genre"] or s["name"].startswith("MOD ")])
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
                             [(42, "JNR", 22050), (43, "RADIO BROKER", 22050)])
            self.assertEqual(notes, [])
            self.assertEqual(audio.stations_txt(jobs), "42 JNR\n43 RADIO BROKER\n")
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
        """every station of the catalog has its own badge file of the port's format (never skipped: the icons are
        part of every copy of the builder), and the folder holds no badge of a station the catalog lacks"""
        folder = ROOT / "builder" / "data" / "icons"
        cat = audio.catalog(PROFILE)
        for s in cat:
            p = folder / f"icon{s['slot']:02d}.bin"
            self.assertTrue(p.is_file(), f"a{s['slot']} {s['name']}: {p.name} is missing")
            raw = p.read_bytes()
            self.assertEqual(raw[:4], b"CTWI", p.name)
            self.assertEqual(struct.unpack_from("<2H", raw, 4), (icons.W, icons.H), p.name)
            self.assertEqual(len(raw), 8 + 4 * icons.W * icons.H, p.name)
            self.assertTrue(any(raw[8 + 3::4]), p.name)                   # something is drawn
            data, kind = icons.icon_for(s["slot"], folder)
            self.assertEqual((kind, data), ("ours", raw), s["slot"])
        self.assertEqual(len({(folder / f"icon{s['slot']:02d}.bin").read_bytes() for s in cat}), len(cat))
        self.assertEqual(sorted(p.name for p in folder.iterdir() if p.name != ".DS_Store"),
                         [f"icon{s['slot']:02d}.bin" for s in cat])
        self.assertEqual(icons.icon_for(49, folder)[1], "default")

    def test_badge_script_knows_every_station(self):
        """tools/audio/make_station_icons.py has a label for each catalog station (read as text: it needs Pillow)"""
        src = (ROOT / "tools" / "audio" / "make_station_icons.py").read_text(encoding="utf-8")
        table = src[src.index("STATIONS = {"):src.index("# plate colours for stations added")]
        for s in audio.catalog(PROFILE):
            self.assertRegex(table, rf"\n    {s['slot']}: \('[A-Z0-9 -]{{1,8}}', \(\d+, \d+, \d+\)\),", s["slot"])
        for label in ("'BROKER'", "'VICE FM'", "'K109'", "'LIB ROCK'"):
            self.assertIn(label, table)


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
            self.assertIn("romhot_seed.bin", str(note))                     # an i18n.Msg: said in the log's language
            self.assertIn("romhot_seed.bin", note.tr("en"))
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
            self.assertEqual(private, [f"data/{n}" for n, (_, secret) in bundle.SEEDS.items()
                                       if secret and (ROOT / "builder" / "data" / n).is_file()])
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
        self.assertFalse(e["public"])                             # no bundle.json in the project
        for gone in ("encrypted_ok", "us_ok", "us_data", "rom_delta"):      # the delta machinery is gone (v0.4.0)
            self.assertNotIn(gone, e)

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


def fake_pack(folder, slots=stationpack.SLOTS):
    """a stations pack of stand-in files (RIFF headers shaped like .AT3) in the new folder; returns its index"""
    import hashlib
    folder = Path(folder)
    folder.mkdir(parents=True)
    cat = {s["slot"]: s for s in audio.catalog(PROFILE)}
    index = []
    for n, slot in enumerate(slots):
        data = at3(22050 * (60 + n), rate=44100, ch=1, size=4096 + n)
        p = folder / (cat[slot]["file"] + ".at3")
        p.write_bytes(data)
        index.append(stationpack.entry(cat[slot], p, len(data), hashlib.sha1(data).hexdigest()))
    (folder / stationpack.INDEX).write_bytes(stationpack.index_text(index).encode("utf-8"))
    return index


class StationsPack(unittest.TestCase):
    """the embedded stations pack (ctwbuild/stationpack.py): what a pack must be, the tar, the engine's view"""

    def test_check(self):
        with tempfile.TemporaryDirectory() as d:
            pack = Path(d) / "stations"
            index = fake_pack(pack)
            self.assertEqual(stationpack.check(pack), index)
            self.assertEqual([i["slot"] for i in index], [36, 37, 38, 39, 40, 41, 42])
            self.assertEqual(sorted(stationpack.listed(pack)),
                             ["DFA.at3", "RADIO1.at3", "RADIO2.at3", "RADIO3.at3", "RADIO4.at3", "RADIO5.at3",
                              "TOTH.at3"])
            self.assertEqual(stationpack.source(d, Path(d) / "tmp"), pack)        # the folder that holds stations/
            self.assertEqual(stationpack.source(pack, Path(d) / "tmp"), pack)

    def test_refused(self):
        def broken(change, why):
            with tempfile.TemporaryDirectory() as d:
                pack = Path(d) / "stations"
                fake_pack(pack)
                change(pack)
                with self.assertRaisesRegex(stationpack.PackError, why):
                    stationpack.check(pack)

        broken(lambda p: (p / "ANVIL.at3").write_bytes(b"x"), "holds more than the pack")       # an unlisted station
        broken(lambda p: (p / "notes.txt").write_bytes(b"x"), "holds more than the pack")
        broken(lambda p: (p / "sub").mkdir(), "holds more than the pack")
        broken(lambda p: (p / "RADIO1.at3").write_bytes(b"y" * (p / "RADIO1.at3").stat().st_size), "SHA-1 differs")
        broken(lambda p: (p / "RADIO2.at3").write_bytes(b"short"), "index.json says")
        broken(lambda p: (p / "TOTH.at3").unlink(), "missing or not a plain file")
        broken(lambda p: (p / "index.json").unlink(), "not a stations pack")
        broken(lambda p: (p / "index.json").write_text("{}", encoding="utf-8"), "not a 'ctw-builder-stations' file")

        def link(p):
            (p / "DFA.at3").rename(p.parent / "DFA.at3")
            os.symlink(p.parent / "DFA.at3", p / "DFA.at3")
        if os.name == "posix":
            broken(link, "not a plain file")
        with tempfile.TemporaryDirectory() as d:                 # too few, and one of the four long stations
            fake_pack(Path(d) / "few", slots=(36, 37))
            with self.assertRaisesRegex(stationpack.PackError, "exactly"):
                stationpack.check(Path(d) / "few")
            fake_pack(Path(d) / "long", slots=(36, 37, 38, 39, 40, 41, 43))
            with self.assertRaisesRegex(stationpack.PackError, "exactly"):
                stationpack.check(Path(d) / "long")
            fake_pack(Path(d) / "more", slots=(36, 37, 38, 39, 40, 41, 42, 43))
            with self.assertRaisesRegex(stationpack.PackError, "exactly"):
                stationpack.check(Path(d) / "more")

            def renamed(index):                                  # a36 listed under another station's file name
                index[0]["file"] = "ANVIL.at3"
            pack = Path(d) / "renamed"
            index = fake_pack(pack)
            renamed(index)
            (pack / "RADIO1.at3").rename(pack / "ANVIL.at3")
            (pack / "index.json").write_bytes(stationpack.index_text(index).encode("utf-8"))
            with self.assertRaisesRegex(stationpack.PackError, "not that station's file"):
                stationpack.check(pack)

        # the index agrees with itself, but a file is no .AT3, or the index is not the builder's own text
        def relist(p, change):
            index = stationpack.read_index(p)
            change(index)
            (p / "index.json").write_bytes(stationpack.index_text(index).encode("utf-8"))

        def not_audio(p):
            data = b"\x01" * 25000
            (p / "RADIO1.at3").write_bytes(data)
            relist(p, lambda index: next(i for i in index if i["file"] == "RADIO1.at3").update(
                bytes=len(data), sha1=hashlib.sha1(data).hexdigest()))

        def no_length(p):
            data = at3(0, rate=44100, ch=1, size=4096)
            (p / "DFA.at3").write_bytes(data)
            relist(p, lambda index: next(i for i in index if i["file"] == "DFA.at3").update(
                bytes=len(data), sha1=hashlib.sha1(data).hexdigest()))

        def top_key(p):
            d = json.loads((p / "index.json").read_text(encoding="utf-8"))
            d["more"] = "x" * 100
            (p / "index.json").write_text(json.dumps(d, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        broken(not_audio, "not an .AT3")
        broken(no_length, "without a length")
        broken(top_key, "not the index the builder writes")
        broken(lambda p: relist(p, lambda index: index[2].update(extra=1)), "not the index the builder writes")
        broken(lambda p: relist(p, lambda index: index[1].update(genre="polka")), "not the index the builder writes")
        broken(lambda p: relist(p, lambda index: index[3].update(name="OTHER")), "not the index the builder writes")
        broken(lambda p: relist(p, lambda index: index[4].update(seconds=1.0)), "not the index the builder writes")
        broken(lambda p: relist(p, lambda index: index.reverse()), "not the index the builder writes")

    def test_tar(self):
        import tarfile
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            index = fake_pack(d / "src")
            cat = {s["slot"]: s for s in audio.catalog(PROFILE)}
            files = [(cat[i["slot"]], d / "src" / i["file"], {"size": i["bytes"], "sha1": i["sha1"]}) for i in index]
            sha, made = stationpack.write_tar(d / "a.tar", files)
            self.assertEqual(made, index)
            self.assertEqual(stationpack.write_tar(d / "b.tar", list(reversed(files)))[0], sha)   # the same bytes
            with tarfile.open(d / "a.tar") as t:
                self.assertEqual(t.getnames(), ["stations/index.json"] + sorted(f"stations/{i['file']}" for i in index))
            out = stationpack.unpack(d / "a.tar", d / "un")
            self.assertEqual(stationpack.check(out), index)
            self.assertEqual((out / "index.json").read_bytes(), (d / "src" / "index.json").read_bytes())
            self.assertEqual(stationpack.embed(d / "a.tar", d / "emb", d / "tmp"), index)
            self.assertEqual(sorted(p.name for p in (d / "emb").iterdir()),
                             sorted(["index.json"] + [i["file"] for i in index]))
            with self.assertRaisesRegex(stationpack.PackError, "got"):
                stationpack.write_tar(d / "c.tar", files[:3])

            def bad_tar(name, fill):
                with tarfile.open(d / name, "w") as t:
                    fill(t)
                with self.assertRaises(stationpack.PackError):
                    stationpack.unpack(d / name, d / (name + ".out"))

            def member(name, data=b"x", kind=None):
                m = tarfile.TarInfo(name)
                m.size = len(data)
                if kind:
                    m.type, m.linkname, m.size = kind, "/etc/hosts", 0
                return m, __import__("io").BytesIO(data)
            bad_tar("up.tar", lambda t: t.addfile(*member("stations/../evil.at3")))
            bad_tar("abs.tar", lambda t: t.addfile(*member("/tmp/evil.at3")))
            bad_tar("deep.tar", lambda t: t.addfile(*member("stations/sub/RADIO1.at3")))
            bad_tar("other.tar", lambda t: t.addfile(*member("mods/RADIO1.at3")))
            bad_tar("link.tar", lambda t: t.addfile(member("stations/RADIO1.at3", kind=tarfile.SYMTYPE)[0]))
            bad_tar("many.tar", lambda t: [t.addfile(*member(f"stations/f{n}.at3")) for n in range(9)])
            (d / "junk.tar").write_bytes(b"not a tar at all" * 100)
            with self.assertRaises(stationpack.PackError):
                stationpack.unpack(d / "junk.tar", d / "junk.out")
            with self.assertRaisesRegex(stationpack.PackError, "no such folder or file"):
                stationpack.source(d / "missing.tar", d / "t2")
            self.assertFalse((d / "evil.at3").exists())

    def test_private_left_accepts_the_pack_only(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            fake_pack(d / "files" / "stations")
            hits = bundle.private_left(d)
            self.assertIn("files/stations", hits)                         # without the pack being named: refused
            self.assertIn("files/stations/RADIO1.at3", hits)
            self.assertEqual(bundle.private_left(d, pack="files/stations"), [])
            (d / "files" / "stations" / "ANVIL.at3").write_bytes(b"x")    # not in index.json
            (d / "files" / "RADIO1.at3").write_bytes(b"x")                # the right name in the wrong place
            (d / "stations").mkdir()                                      # a second stations folder
            (d / "files" / "data").mkdir()
            (d / "files" / "data" / "rom_delta.bin").write_bytes(b"x")      # never accepted, not even by name
            self.assertEqual(bundle.private_left(d, pack="files/stations"),
                             ["files/RADIO1.at3", "files/data/rom_delta.bin", "files/stations/ANVIL.at3", "stations"])
            (d / "files" / "stations" / "index.json").unlink()            # no index: nothing in it is accepted
            self.assertIn("files/stations/RADIO1.at3", bundle.private_left(d, pack="files/stations"))

    def test_engine_reports_them(self):
        """describe / env with a stations folder in the copy: the seven are offered as embedded; the user's own
        mod folder adds the long ones and its files win where both have one"""
        real = build.resources
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            fake_pack(d / "stations")
            build.resources = lambda: dict(real(), stations=d / "stations",
                                           bundle={"public": True, "stations_pack": True})
            try:
                self.assertEqual(build.embedded_slots(), [36, 37, 38, 39, 40, 41, 42])
                desc = build.describe(build.Options(None, None))
                got = {s["slot"]: (s["available"], s["embedded"]) for s in desc["stations"] if s["source"] == "mod"}
                self.assertEqual(got, {**{n: (True, True) for n in range(36, 43)},
                                       **{n: (False, False) for n in range(43, 47)}})
                self.assertTrue(desc["embedded"])
                self.assertEqual(desc["embedded_stations"], [36, 37, 38, 39, 40, 41, 42])
                self.assertIsNone(desc["mod"])
                self.assertEqual(build.estimate(build.Options(None, None), desc)["stations"], list(range(36, 43)))
                (d / "mod").mkdir()
                for name in ("ANVIL", "RADIO1"):
                    (d / "mod" / f"{name}.at3").write_bytes(at3(22050 * 600, rate=44100, ch=1))
                opts = build.Options(None, None, mod=str(d / "mod"))
                files, emb = build.mod_sources(opts)
                self.assertEqual(files["RADIO1"], d / "mod" / "RADIO1.at3")          # the user's file wins
                self.assertEqual(files["RADIO2"], d / "stations" / "RADIO2.at3")
                self.assertEqual(sorted(emb), ["DFA", "RADIO2", "RADIO3", "RADIO4", "RADIO5", "TOTH"])
                desc = build.describe(opts)
                got = {s["slot"]: (s["available"], s["embedded"]) for s in desc["stations"] if s["source"] == "mod"}
                self.assertEqual(got[36], (True, False))
                self.assertEqual(got[37], (True, True))
                self.assertEqual(got[43], (True, False))
                self.assertEqual(got[44], (False, False))
                self.assertEqual(desc["mod"]["text"], "Найдено файлов .at3: 2.")
                jobs, notes = audio.plan(PROFILE, None, files, [36, 37, 43])
                self.assertEqual([(j.slot, j.path) for j in jobs],
                                 [(36, d / "mod" / "RADIO1.at3"), (37, d / "stations" / "RADIO2.at3"),
                                  (43, d / "mod" / "ANVIL.at3")])
                self.assertEqual(notes, [])
                self.assertEqual(audio.plan(PROFILE, None, {}, [36])[1], [("needs_mod", "MASSIVE B")])
            finally:
                build.resources = real
        self.assertEqual(build.embedded_slots(), [])                      # the project carries no stations folder

    def test_app_refuses_a_pack_without_public(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(macapp.AppError, "--stations-pack is for --public only"):
                macapp.make(Path(d) / "out", stations="none", stations_pack=d)
            with self.assertRaisesRegex(macapp.AppError, "--stations-pack .*no such folder or file"):
                macapp.make(Path(d) / "out", public=True, stations_pack=Path(d) / "missing.tar")
            with self.assertRaisesRegex(macapp.AppError, "--mod is refused"):
                macapp.make(Path(d) / "out", public=True, mod=d, stations_pack=d)
            self.assertFalse((Path(d) / "out").exists())

    def test_no_delta_machinery(self):
        """v0.4.0: no --rom-delta / --us-data, no delta flags: nothing game-derived is an input of the packages"""
        import inspect
        for fn in (macapp.make, bundle.make):
            self.assertNotIn("rom_delta", inspect.signature(fn).parameters)
            self.assertNotIn("us_data", inspect.signature(fn).parameters)
        self.assertNotIn("delta", inspect.signature(bundle.private_left).parameters)
        for name in ("read_delta", "make_delta", "delta_path", "have_delta"):
            self.assertFalse(hasattr(romcheck, name), name)
        for name in ("encrypted_ok", "us_ok", "us_refusal"):
            self.assertFalse(hasattr(build, name), name)
        eng = (ROOT / "builder" / "macapp" / "Engine.swift").read_text(encoding="utf-8")
        self.assertNotIn("rom_delta", eng)
        self.assertNotIn("us_data", eng)

    def test_real_pack(self):
        """the developer's own mod: the pack command's files are the private app's stations"""
        m = macapp.mod_identity()
        if not m or not (ROOT / m["dir"]).is_dir():
            self.skipTest("profiles/mod.local.json or the mod folder is not here")
        files = macapp.station_files("default")
        self.assertEqual([s["slot"] for s, _p, _r in files], list(stationpack.SLOTS))
        self.assertEqual(sorted(p.name for _s, p, _r in files),
                         ["DFA.at3", "RADIO1.at3", "RADIO2.at3", "RADIO3.at3", "RADIO4.at3", "RADIO5.at3", "TOTH.at3"])

    def test_never_published(self):
        """the export refuses .at3, a stations folder and the pack by name; the windows link to the mod's page"""
        sys.path.insert(0, str(ROOT / "tools"))
        try:
            import export_public
        finally:
            sys.path.pop(0)
        self.assertIn("at3", export_public.DENY_EXT)
        self.assertIn("stations", export_public.DENY_DIRS)
        self.assertIn("stations-pack*", export_public.DENY_NAMES)
        self.assertIn("rom_delta.bin", export_public.DENY_NAMES)         # the old ROM delta must never come back
        self.assertIn("rom_delta_us.bin", export_public.DENY_NAMES)
        self.assertNotIn("prep_recipe_us.json", export_public.DENY_NAMES)    # our own recipe file: published
        self.assertIn("delta-in", export_public.DENY_DIRS)
        self.assertIn("us-in", export_public.DENY_DIRS)
        gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
        for line in ("delta-in/", "us-in/", "rom_delta.bin", "rom_delta_us.bin"):
            self.assertRegex(gi, r"(?m)^" + re.escape(line) + "$")
        self.assertNotRegex(gi, r"(?m)^(builder/data/)?prep_recipe_us\.json$")
        allow = (ROOT / "builder" / "release_allowlist.txt").read_text(encoding="utf-8")
        self.assertNotRegex(allow, r"(?m)^!?[^#\n]*(\.at3|\.tar|stations/)")
        self.assertTrue(audio.MOD_PAGE.startswith("https://libertycity.net/files/gta-chinatown-wars/226884-"))
        eng = (ROOT / "builder" / "macapp" / "Engine.swift").read_text(encoding="utf-8")
        self.assertIn(f'static let modPage = "{audio.MOD_PAGE}"', eng)
        self.assertIn('flag(e["stations_pack"])', eng)                    # the public selftest takes the pack only
        view = (ROOT / "builder" / "macapp" / "ContentView.swift").read_text(encoding="utf-8")
        self.assertIn("NSWorkspace.shared.open", view)
        self.assertIn('Text(L.t("modlink.button"))', view)
        box = view[view.index("var stationsBox"):view.index("var modLink")]
        self.assertIn("modLink", box)
        self.assertIn('L.t("st.long")', view)
        rows = swift_rows()
        self.assertEqual(rows["modlink.button"][0], "страница мода")
        self.assertEqual(rows["st.long"][0], "очень длинная, обычно выключена")
        page = (ROOT / "builder" / "app" / "page.html").read_text(encoding="utf-8")
        self.assertIn(f'<a id="mod-link" href="{audio.MOD_PAGE}"', page)
        self.assertIn('target="_blank" rel="noopener noreferrer" data-t="mod_link"></a>', page)
        self.assertIn('mod_link: ["страница мода", "the mod\'s page"]', page)   # the page's texts: its TEXT table
        for need in ("r.embedded_stations", "встроена в программу", '"open_mod_page"'):
            self.assertIn(need, page)


def macho(cpu=0x0100000C, kind=2, extra=b""):
    """the first bytes of a thin 64-bit Mach-O: cpu (arm64; 0x01000007 = x86_64), file type (2 executable,
    6 dylib, 8 bundle, 1 object)"""
    return struct.pack("<IiiI", 0xFEEDFACF, cpu, 0, kind) + bytes(64) + extra


def fake_python(root, minor=12):
    """a folder shaped like an unpacked relocatable CPython (no program in it runs)"""
    lib = f"lib/python3.{minor}"
    files = {f"bin/python3.{minor}": macho(), "bin/pip3": b"#!/bin/sh\n", f"bin/python3.{minor}-config": b"#!/bin/sh\n",
             "bin/idle3": b"x", "include/Python.h": b"x", "share/man/man1/python3.1": b"x",
             "lib/pkgconfig/python3.pc": b"x", f"lib/libpython3.{minor}.dylib": macho(kind=6),
             "lib/tcl8.6/init.tcl": b"x", "lib/tk8.6/tk.tcl": b"x", "lib/libtcl8.6.dylib": macho(kind=6),
             f"{lib}/os.py": b"x", f"{lib}/LICENSE.txt": b"PSF", f"{lib}/json/__init__.py": b"x",
             f"{lib}/json/__pycache__/__init__.cpython-312.pyc": b"x", f"{lib}/__pycache__/os.cpython-312.pyc": b"x",
             f"{lib}/test/test_os.py": b"x", f"{lib}/idlelib/idle.py": b"x", f"{lib}/tkinter/__init__.py": b"x",
             f"{lib}/turtledemo/clock.py": b"x", f"{lib}/ensurepip/__init__.py": b"x",
             f"{lib}/site-packages/pip/__init__.py": b"x", f"{lib}/site-packages/pip-24.0.dist-info/METADATA": b"x",
             f"{lib}/site-packages/README.txt": b"x", f"{lib}/config-3.{minor}-darwin/libpython3.{minor}.a": b"!<arch>\n",
             f"{lib}/config-3.{minor}-darwin/Makefile": b"x", f"{lib}/config-3.{minor}-darwin/python.o": macho(kind=1),
             f"{lib}/lib-dynload/_tkinter.cpython-312-darwin.so": macho(kind=8),
             f"{lib}/lib-dynload/_struct.cpython-312-darwin.so": macho(kind=8)}
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    os.symlink(f"python3.{minor}", root / "bin" / "python3")
    return root


class PublicApp(unittest.TestCase):
    """`ctw.py app --public` (macapp.py): what is refused, what the Python copy keeps, the signing order, the path
    check.  The whole build needs macOS, arm64 tools and a real relocatable CPython: PublicAppBuild below"""

    def tools(self, d, **over):
        t = Path(d) / "tools"
        t.mkdir()
        for name in ("makerom", "bannertool", "dspenc", "ffmpeg"):
            data = over.get(name, macho())
            if data is not None:
                (t / name).write_bytes(data)
        return t

    def test_refuses_mod_and_stations(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "out"
            with self.assertRaisesRegex(macapp.AppError, "--mod is refused"):
                macapp.make(out, public=True, mod=d)
            for which in ("default", "all"):
                with self.assertRaisesRegex(macapp.AppError, f"--stations {which} is refused"):
                    macapp.make(out, public=True, stations=which)
            with self.assertRaisesRegex(macapp.AppError, "--public needs --tools"):
                macapp.make(out, public=True, stations="none")
            with self.assertRaisesRegex(macapp.AppError, "no such folder"):
                macapp.make(out, public=True, tools_dir=Path(d) / "missing")
            for name, arg in (("--tools", "tools_dir"), ("--python", "python_dir"), ("--licenses", "licenses_dir")):
                with self.assertRaisesRegex(macapp.AppError, f"{name} is for --public only"):
                    macapp.make(out, stations="none", **{arg: d})
            self.assertFalse(out.exists())

    def test_tools_refused(self):
        gpl = b"configuration: --enable-gpl --enable-version3 --disable-doc"
        cases = [({"ffmpeg": macho(cpu=0x01000007)}, "ffmpeg is built for x86_64: an arm64 program"),
                 ({"ffmpeg": macho(extra=gpl)}, "--enable-gpl, --enable-version3: only a plain LGPL"),
                 ({"ffmpeg": macho(extra=b"--enable-nonfree")}, "--enable-nonfree"),
                 ({"ffmpeg": macho(extra=b"--enable-version3")}, "--enable-version3"),
                 ({"ffmpeg": None}, "ffmpeg is missing"),
                 ({"dspenc": None}, "dspenc is missing"),
                 ({"makerom": b"#!/bin/sh\nexit 0\n"}, "makerom is not a Mach-O program"),
                 ({"bannertool": macho(cpu=0x01000007)}, "bannertool is built for x86_64")]
        for over, want in cases:
            with tempfile.TemporaryDirectory() as d:
                with self.assertRaises(macapp.AppError) as e:
                    macapp.public_tools(self.tools(d, **over))
                self.assertIn(want, str(e.exception))
        self.assertIn(b"--enable-version3", bundle.FFMPEG_NOT_FREE)
        ff = ROOT / "tools" / "ffmpeg" / "ffmpeg"                 # the project's own: an x86_64 GPL build
        if sys.platform == "darwin" and ff.is_file() and bundle.not_free(ff):
            with tempfile.TemporaryDirectory() as d:
                with self.assertRaisesRegex(macapp.AppError, "ffmpeg"):
                    macapp.public_tools(self.tools(d, ffmpeg=ff.read_bytes()))

    def test_tools_taken(self):
        """real arm64 programs pass (the project's own, dspenc standing in for an LGPL ffmpeg)"""
        own = {n: ROOT / s for n, (s, _need) in bundle.TOOLS.items() if n != "ffmpeg"}
        if sys.platform != "darwin" or not all(p.is_file() for p in own.values()):
            self.skipTest("needs macOS and the project's makerom, bannertool, dspenc")
        with tempfile.TemporaryDirectory() as d:
            t = self.tools(d, ffmpeg=own["dspenc"].read_bytes(), **{n: p.read_bytes() for n, p in own.items()})
            self.assertEqual(macapp.public_tools(t), {n: t.resolve() / n for n in bundle.TOOLS})

    def test_python_source_refused(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d).resolve()
            with self.assertRaisesRegex(macapp.AppError, "--public needs --python"):
                macapp.python_source(None)
            with self.assertRaisesRegex(macapp.AppError, "no bin/python3"):
                macapp.python_source(d)
            (d / "venv" / "bin").mkdir(parents=True)
            (d / "real").write_bytes(macho())
            os.symlink(d / "real", d / "venv" / "bin" / "python3")
            with self.assertRaisesRegex(macapp.AppError, "points outside the folder"):
                macapp.python_source(d / "venv")
            for data, want in ((b"#!/bin/sh\n", "not a Mach-O program"), (macho(cpu=0x01000007), "built for x86_64")):
                t = d / ("t" + want[:3])
                (t / "bin").mkdir(parents=True)
                (t / "bin" / "python3").write_bytes(data)
                with self.assertRaisesRegex(macapp.AppError, want):
                    macapp.python_source(t)
            (d / "nolib" / "bin").mkdir(parents=True)             # a program without its standard library
            (d / "nolib" / "bin" / "python3").write_bytes(macho())
            with self.assertRaisesRegex(macapp.AppError, "not a whole CPython tree"):
                macapp.python_source(d / "nolib")
            self.assertEqual(macapp.python_source(fake_python(d / "py")), d / "py")

    def test_python_copy_pruned(self):
        import shutil
        with tempfile.TemporaryDirectory() as d:
            src, dst = fake_python(Path(d) / "py"), Path(d) / "copy"
            shutil.copytree(src, dst, symlinks=True, ignore=macapp.python_ignore(src))
            self.assertEqual(sorted(p.relative_to(dst).as_posix() for p in dst.rglob("*") if not p.is_dir()),
                             ["bin/python3", "bin/python3.12", "lib/libpython3.12.dylib",
                              "lib/python3.12/LICENSE.txt", "lib/python3.12/config-3.12-darwin/Makefile",
                              "lib/python3.12/config-3.12-darwin/python.o", "lib/python3.12/json/__init__.py",
                              "lib/python3.12/lib-dynload/_struct.cpython-312-darwin.so", "lib/python3.12/os.py",
                              "lib/python3.12/site-packages/README.txt"])
            self.assertTrue((dst / "bin" / "python3").is_symlink())
            self.assertEqual(os.readlink(dst / "bin" / "python3"), "python3.12")
            self.assertEqual(sorted(p.name for p in dst.iterdir()), ["bin", "lib"])
            self.assertEqual(bundle.private_left(dst), [])

    def test_signing_order(self):
        """every Mach-O with code, by magic number: .so first, then .dylib, then the real program; no link, no .o"""
        with tempfile.TemporaryDirectory() as d:
            py = fake_python(Path(d) / "py")
            (py / "lib" / "odd-name").write_bytes(macho(kind=6))             # no extension: found all the same
            (py / "lib" / "Thing.class").write_bytes(b"\xca\xfe\xba\xbe\x00\x00\x00\x34" + bytes(8))
            got = [p.relative_to(py).as_posix() for p in macapp.python_machos(py)]
            self.assertEqual(got, ["lib/python3.12/lib-dynload/_struct.cpython-312-darwin.so",
                                   "lib/python3.12/lib-dynload/_tkinter.cpython-312-darwin.so",
                                   "lib/libpython3.12.dylib", "lib/libtcl8.6.dylib", "bin/python3.12", "lib/odd-name"])
            self.assertEqual([macapp.macho_kind(py / f) for f in ("bin/python3.12", "lib/python3.12/os.py",
                                                                   "lib/python3.12/config-3.12-darwin/python.o")],
                             ["code", "", "object"])
        src = (ROOT / "builder" / "ctwbuild" / "macapp.py").read_text(encoding="utf-8")
        body = src[src.index("def sign(app):"):src.index("def selftest(")]
        order = [body.index(x) for x in ('"xattr -cr"', '(c / "Helpers").iterdir()',
                                         '"-", app], "codesign")', '"--verify", "--strict", "--deep"')]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("python_machos", body)                   # the tree is signed once, before its hash is taken
        copy = src[src.index("def copy_python("):src.index("def python_machos(")]
        self.assertLess(copy.index("sign_python(dst)"), copy.index("bundle._sha256(exe.resolve())"))
        self.assertIn("out_only=True", copy)                      # the version line: stdout alone
        made = src[src.index("# 7. public"):src.index("# 9. ad-hoc")]
        self.assertLess(made.index("copy_python("), made.index('"bundle.json").write_text'))

    def test_paths_of_this_computer(self):
        """outside the Python tree any home / volume path stops a public app; inside it only this computer's own"""
        mark = bundle.LEAKS[0]                                    # the marker, not spelled here
        mine, real = mark + b"me/", macapp.own_paths              # "this computer": the same on every runner
        macapp.own_paths = lambda: (mine,)
        self.addCleanup(setattr, macapp, "own_paths", real)
        with tempfile.TemporaryDirectory() as d:
            app = Path(d) / "CTW Builder.app"
            py = app / macapp.PY_REL / "lib"
            for f in (py, app / "Contents" / "Helpers", app / "Contents" / "Resources" / "engine"):
                f.mkdir(parents=True)
            (app / "Contents" / "Resources" / "engine" / "ctw.py").write_bytes(b"print('clean')\n")
            (py / "_sysconfigdata.py").write_bytes(b"CC = '" + mark + b"builder/toolchain/bin/clang'\n")
            self.assertEqual(macapp.public_leaks(app), ([], [macapp.PY_REL + "/lib/_sysconfigdata.py"]))
            (py / "mine.py").write_bytes(b"x = '" + mine + b"work'\n")
            stop, other = macapp.public_leaks(app)
            self.assertEqual((len(stop), other), (1, [macapp.PY_REL + "/lib/_sysconfigdata.py"]))
            self.assertIn("mine.py", stop[0])
            (py / "mine.py").unlink()
            elf = app / macapp.ELF_REL                            # as the Python tree: its libraries' builder is fine
            elf.parent.mkdir()
            elf.write_bytes(b"\x7fELF" + mark + b"builder/projects/library")
            self.assertEqual(macapp.public_leaks(app), ([], [macapp.ELF_REL, macapp.PY_REL + "/lib/_sysconfigdata.py"]))
            elf.write_bytes(b"\x7fELF" + mine + b"work/game")
            self.assertIn(macapp.ELF_REL, macapp.public_leaks(app)[0][0])
            elf.unlink()
            (app / "Contents" / "Helpers" / "ffmpeg").write_bytes(b"--prefix=" + mark + b"builder/out")
            stop, _other = macapp.public_leaks(app)
            self.assertEqual(len(stop), 1)
            self.assertIn("Contents/Helpers/ffmpeg", stop[0])
        self.assertIn((str(Path.home()).rstrip("/") + "/").encode(), real())

    def test_swift_sources(self):
        """-B wherever the app starts a python; the public texts name nothing private"""
        eng = (ROOT / "builder" / "macapp" / "Engine.swift").read_text(encoding="utf-8")
        usable = eng[eng.index("static func pythonUsable"):eng.index("static func findPython")]
        self.assertIn('["-I", "-B", "-c"', usable)
        self.assertIn('["-I", "-B", "-u", Engine.script.path, "api"]', eng)
        self.assertIn("requireBundled", eng)
        app = (ROOT / "builder" / "macapp" / "App.swift").read_text(encoding="utf-8")
        self.assertIn('"--require-bundled-python"', app)
        code = app[app.index("static var publicCredits"):app.index("static var privateCredits")]
        keys = set(re.findall(r'"(about\.[a-z.]+)"', code))
        self.assertTrue(keys and all(k == "about.intro" or k == "about.stations" or k.startswith("about.pub.")
                                     for k in keys), keys)
        rows = swift_rows()
        for lang in (0, 1):                                       # the public About text, Russian and English
            about = " ".join(rows[k][lang] for k in sorted(keys | {"about.pub.copyright"}) if k != "about.stations")
            for word in ("makerom", "bannertool", "LGPL", "Python", "PSF", "MIT"):
                self.assertIn(word, about)
            for word in ("rom_delta", "радио-мод", "Программу и всё", "radio mod", "the app or anything"):
                self.assertNotIn(word, about)
            self.assertNotIn("GPL", about.replace("LGPL", ""))
        self.assertIn("third-party music", rows["about.priv.private"][1])
        self.assertNotIn("rom_delta", rows["about.priv.private"][0] + rows["about.priv.private"][1])
        plist = (ROOT / "builder" / "macapp" / "Info.plist").read_text(encoding="utf-8")
        self.assertIn("<@PUBLIC@/>", plist)
        self.assertIn("<string>@COPYRIGHT@</string>", plist)
        self.assertNotIn("Не выкладывать", plist)
        self.assertNotIn("Не выкладывать", macapp.COPYRIGHT_PUBLIC)
        self.assertIn("Не выкладывать", macapp.COPYRIGHT_PRIVATE)
        self.assertNotIn("given away", macapp.COPYRIGHT_PUBLIC_EN)
        self.assertIn("given away", macapp.COPYRIGHT_PRIVATE_EN)
        # the About panel's copyright line (the window's table) = the bundle's (Info.plist / InfoPlist.strings)
        self.assertEqual(rows["about.pub.copyright"], (macapp.COPYRIGHT_PUBLIC, macapp.COPYRIGHT_PUBLIC_EN))
        self.assertEqual(rows["about.priv.copyright"], (macapp.COPYRIGHT_PRIVATE, macapp.COPYRIGHT_PRIVATE_EN))
        view = (ROOT / "builder" / "macapp" / "ContentView.swift").read_text(encoding="utf-8")
        box = view[view.index("var stationsBox"):view.index("func stationGrid")]
        self.assertIn('FileRow(field: "mod"', box)                # the mod folder row, in the radio section
        self.assertIn("m.missingMusicTools", box)

    def test_encrypted_dump_is_taken(self):
        """every copy takes an encrypted dump (rom.py builds the secure-area region itself, no extra file is read):
        no 'decrypt it first' refusal is reachable, and the text shown names no conversion"""
        rom = ROOT / "game" / "rom" / "ctw.nds"
        from ctwbuild import rom as romcheck
        if not rom.is_file():
            self.skipTest("needs the ROM")
        raw = romcheck.load_raw(rom)
        head = bytearray(raw[:romcheck.HEAD])
        head[0x378:0x3A0] = bytes(range(1, 41))
        head[romcheck.SECURE_OFF:] = bytes((i * 131 + 7) & 255 for i in range(romcheck.SECURE_LEN))
        real = build.resources
        with tempfile.TemporaryDirectory() as d:
            enc = Path(d) / "enc.nds"
            enc.write_bytes(bytes(head) + raw[romcheck.HEAD:])
            try:
                for info in ({"public": True}, {"public": False}, {}):       # {}: a checkout, no bundle.json
                    build.resources = lambda: dict(real(), bundle=info)
                    got, _ = build.load_rom(enc)
                    self.assertEqual(got, romcheck.normalise(raw)[0])
            finally:
                build.resources = real
            r = build.describe(build.Options(str(enc), d))["rom"]
            self.assertTrue(r["ok"])
            self.assertNotIn("зашифр", r["text"])


@unittest.skipUnless(sys.platform == "darwin" and os.environ.get("CTW_APP_TOOLS") and os.environ.get("CTW_APP_PYTHON"),
                     "set CTW_APP_TOOLS (arm64 makerom, bannertool, dspenc, LGPL ffmpeg) and CTW_APP_PYTHON (a "
                     "relocatable CPython tree) on macOS: the whole public app")
class PublicAppBuild(unittest.TestCase):
    def test_public_app(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "out"
            msg = macapp.make(out, tag="unittest", public=True, tools_dir=os.environ["CTW_APP_TOOLS"],
                              python_dir=os.environ["CTW_APP_PYTHON"], licenses_dir=os.environ.get("CTW_APP_LICENSES"),
                              dmg=True, stations_pack=os.environ.get("CTW_APP_STATIONS_PACK") or None)
            self.assertEqual(sorted(p.name for p in out.iterdir()), ["CTW Builder.app", "CTW-Builder-unittest-mac.dmg"])
            app = out / "CTW Builder.app"
            res = app / "Contents" / "Resources"
            info = json.loads((res / "engine" / "data" / "bundle.json").read_text(encoding="utf-8"))
            pack = bool(os.environ.get("CTW_APP_STATIONS_PACK"))        # the stations pack: the one mod audio
            self.assertEqual((info["public"], info["private"], info["stations"], info["stations_pack"]),
                             (True, [], list(stationpack.SLOTS) if pack else [], pack))
            self.assertEqual(sorted(info["tools"]), ["bannertool", "dspenc", "ffmpeg", "makerom"])
            self.assertIn("python", info["third_party"])
            self.assertRegex(info["python"]["version"], r"^3\.\d+\.\d+")
            self.assertEqual(bundle.private_left(app, pack="Contents/Resources/stations" if pack else None), [])
            for name in ("rom_delta.bin", "seed_save_100.sav"):
                self.assertFalse((res / "engine" / "data" / name).exists())
            self.assertEqual((res / "stations").exists(), pack)
            if pack:
                stationpack.check(res / "stations")
            self.assertFalse((res / "engine" / "ctwbuild" / "macapp.py").exists())
            self.assertTrue((res / "python" / "bin" / "python3").is_symlink())
            self.assertEqual(list(app.rglob("__pycache__")), [])
            self.assertTrue(any(m.startswith("selftest: selftest ok") and macapp.PY_REL in m for m in msg), msg)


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
            memo = (out / "CTW-port-unittest (2).txt").read_text(encoding="utf-8")      # both languages, English first
            self.assertLess(memo.index("HOW TO INSTALL"), memo.index("КАК УСТАНОВИТЬ"))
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


class MacLanguage(unittest.TestCase):
    """the Mac window's two languages: every text is in the table (builder/macapp/Strings.swift), nowhere else"""

    SRC = ROOT / "builder" / "macapp"

    def test_table(self):
        rows = swift_rows()
        self.assertGreater(len(rows), 100)
        for key, (ru, en) in rows.items():
            with self.subTest(key=key):
                self.assertTrue(ru and en)
                self.assertNotRegex(en, "[\u0400-\u04ff]")
                self.assertEqual(sorted(set(re.findall(r"\{\d\}", ru))), sorted(set(re.findall(r"\{\d\}", en))))
                if not (key.startswith("unit.") or re.fullmatch(r"[ -~≈…]*", ru)):
                    self.assertRegex(ru, "[\u0400-\u04ff]")
        # genres are not the window's: the engine sends them in the request's language (one source, i18n.py)
        self.assertEqual([k for k in rows if k.startswith("genre.")], [])
        view = (self.SRC / "ContentView.swift").read_text(encoding="utf-8")
        self.assertIn("if !s.genre.isEmpty { parts.append(s.genre) }", view)
        self.assertNotIn("L.genre", view)

    def test_no_russian_outside_the_table(self):
        """no Cyrillic string literal in the other Swift files; every key they ask for is in the table; each
        request carries the language"""
        rows = swift_rows()
        used = set()
        files = sorted(self.SRC.glob("*.swift"))
        self.assertIn(self.SRC / "Strings.swift", files)
        for f in files:
            if f.name == "Strings.swift":
                continue
            text = f.read_text(encoding="utf-8")
            for n, line in enumerate(text.splitlines(), 1):
                code = line.split("//")[0] if "://" not in line else line
                for lit in re.findall(r'"((?:[^"\\]|\\.)*)"', code):
                    self.assertNotRegex(lit, "[\u0400-\u04ff]", f"{f.name}:{n}: Russian text outside Strings.swift")
            for m in re.finditer(r'\b(?:L\.t|say)\(', text):
                # every key literal of the call's first argument (a ?: choice has several)
                arg = text[m.end():]
                depth, end = 0, len(arg)
                for i, ch in enumerate(arg):
                    if ch in "([":
                        depth += 1
                    elif ch in ")]":
                        if depth == 0:
                            end = i
                            break
                        depth -= 1
                    elif ch == "," and depth == 0:
                        end = i
                        break
                for lit in re.finditer(r'"([^"]*)"', arg[:end]):
                    key = lit.group(1)
                    if arg[:lit.start()].endswith("== "):          # the "psp" of a comparison
                        continue
                    if "\\(" in key:                             # "panel.\(field)": checked below
                        continue
                    used.add(key)
                    self.assertTrue(key in rows, f"{f.name}: text {key} is not in Strings.swift")
        for key in ("panel.nds", "panel.iso", "panel.dsp", "panel.mod", "panel.out"):
            self.assertTrue(key in rows, key)
            used.add(key)
        self.assertEqual(sorted(set(rows) - used), [], "texts in Strings.swift that the window never asks for")
        model = (self.SRC / "Model.swift").read_text(encoding="utf-8")
        self.assertIn('["cmd": "env", "lang": L.lang]', model)
        self.assertIn('["cmd": cmd, "lang": L.lang,', model)
        self.assertIn("func languageChanged()", model)
        # a build's error and result notes come in both languages and follow the switch
        self.assertIn('errorTexts = ev["texts"] as? [String: String] ?? [:]', model)
        self.assertIn("if phase == .failed, let t = errorTexts[L.lang] { errorText = t }", model)
        self.assertIn('notesAll: d["notes_all"] as? [String: [String]] ?? [:]', model)
        view = (self.SRC / "ContentView.swift").read_text(encoding="utf-8")
        self.assertIn('@AppStorage("lang") private var lang = L.system', view)
        self.assertIn(".onChange(of: lang) { _ in m.languageChanged() }", view)
        self.assertIn('Text("RU").tag("ru")', view)
        self.assertIn('Text("EN").tag("en")', view)
        table = (self.SRC / "Strings.swift").read_text(encoding="utf-8")
        self.assertIn('UserDefaults.standard.string(forKey: "lang")', table)
        self.assertIn("Locale.preferredLanguages", table)

    def test_bundle_languages(self):
        plist = (self.SRC / "Info.plist").read_text(encoding="utf-8")
        self.assertRegex(plist, r"<key>CFBundleDevelopmentRegion</key>\s*<string>en</string>")
        self.assertRegex(plist, r"<key>CFBundleLocalizations</key>\s*<array>\s*<string>en</string>\s*"
                                r"<string>ru</string>\s*</array>")
        src = (ROOT / "builder" / "ctwbuild" / "macapp.py").read_text(encoding="utf-8")
        self.assertIn('"Resources/en.lproj", "Resources/ru.lproj"', src)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0], "-v"])
