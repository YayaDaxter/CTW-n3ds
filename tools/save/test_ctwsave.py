#!/usr/bin/env python3
"""Self-test for ctwsave.py:   python3 -I tools/save/test_ctwsave.py

No game-written slot exists locally (the local saves are blank), so the test builds one the way the game's own code
does, with raw offsets written here independently of the tool's helpers:
  - blank card image as the port has it (game id, zeros up to 8 KB, 0xFF up to 512 KB);
  - cSaveGameMgr's ClearCurrentSaveData 0x020FB0F0 defaults (random characters 0x80, last mission 0x344, health
    0x7F, empty weapon slots 0x1D);
  - CScriptMain::Setup (overlay 0) for a new game: the Ammu-Nation catalogue (cAmmuNationManager::Init), all gang
    turfs, then cActStructure::UpdateSaveInfo of the freshly built mission table (prerequisite edges);
  - mission 1 (0x344) passed as PassMission does it: status 3, 0x344 removed from 0x34D, the emails
    SendMissionEmails(0x344) sends, the first safehouse;
  - header (WriteHeaderPartOfSaveGameData: 0x19/0xD90/0x4BF/0x55B, build string, RTC date) and checksum.
The Ammu-Nation items are kept in Init call order (the game sorts them by an internal weapon rank; the tool always
searches by weapon, so the order does not matter).
"""
import contextlib
import importlib.util
import io
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True        # keep tools/save free of __pycache__
HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("ctwsave", HERE / "ctwsave.py")
cs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cs)

SS = 0x460
EDGES = [(0x34D, 0x344), (0x345, 0x34D), (0x34E, 0x345), (0x34F, 0x34E), (0x346, 0x34F), (0x347, 0x346),
         (0x348, 0x349), (0x348, 0x354), (0x348, 0x360), (0x349, 0x347), (0x34A, 0x34C), (0x34B, 0x348),
         (0x34C, 0x34B), (0x34C, 0x356), (0x34C, 0x36A), (0x350, 0x36B), (0x351, 0x370), (0x368, 0x355),
         (0x36A, 0x368), (0x369, 0x34A), (0x369, 0x345), (0x36B, 0x369), (0x36B, 0x34A), (0x36F, 0x364),
         (0x36D, 0x36F), (0x36C, 0x378), (0x36C, 0x373), (0x36C, 0x37C), (0x36E, 0x37A), (0x36E, 0x376)]
PLAYTIME = 54321


def put(fmt, d, off, *v): struct.pack_into(fmt, d, off, *v)
def get(fmt, d, off): return struct.unpack_from(fmt, d, off)[0]
def st2(d, i): return (get("<I", d, SS + (i >> 4) * 4) >> ((i & 15) * 2)) & 3


def set2(d, base, i, v):
    o, sh = base + (i >> 4) * 4, (i & 15) * 2
    put("<I", d, o, (get("<I", d, o) & ~(3 << sh)) | (v << sh))


def game_slot(year=26, hour=12, money=500):
    d = bytearray(0xD90)
    # header
    put("<4H", d, 0, 0x19, 0xD90, 0x4BF, 0x55B)
    d[8:8 + 25] = b" 534 (15:52:20 01/23/09)\0"
    put("<4I", d, 0x28, year, 11, 26, 4)
    put("<3I", d, 0x38, hour, 30, 0)
    put("<I", d, 0x44, 0x1234ABCD)             # social club stamp
    # code part (ClearCurrentSaveData + WriteCodePartOfSaveGameData)
    c = 0x48
    put("<I", d, c + 8, money)
    put("<I", d, c + 0xC, 1 << 26)             # autosave on (the start question)
    d[c + 0xAC] = 0x7F
    put("<3H", d, c + 0x14, 0x1A, 0x22, 0x1D)
    for i in range(11):
        d[c + 0xAE + i] = 0x1D
    d[c + 0xAE] = 0x05                          # one weapon with ammo
    put("<h", d, c + 0x1A, 34)
    # stats
    put("<I", d, 0x1CC + 4, PLAYTIME)
    put("<I", d, 0x1CC + 0xC4, 1 << 24)        # missions passed = 1
    # SaveStruct defaults
    for i in range(8):
        d[SS + 0x79F + i] = 0x80
    put("<H", d, SS + 0x704, 0x344)
    for i in range(9):                          # CScriptMain::Setup: UnlockGangTurf(0..8, true)
        d[SS + 0x8F8 + i] = 1
    for n, (w, cost, amount, on) in enumerate(cs.AMMU_CATALOGUE):
        put("<HBB", d, SS + 0x2EE + 4 * n, cost, (w << 2) | (1 if on else 0), amount)
    d[SS + 0x799] = len(cs.AMMU_CATALOGUE)
    # mission table (UpdateSaveInfo of InitaliseMissionStructure)
    for m, pre in EDGES:
        i = cs.MISSION_IDS.index(m)
        k = d[SS + 0x70A + i]
        put("<H", d, SS + 0x3EA + 6 * i + 2 * k, pre)
        d[SS + 0x70A + i] = k + 1
    # mission 1 passed
    set2(d, SS, 37, 3)
    i = cs.MISSION_IDS.index(0x34D)
    put("<H", d, SS + 0x3EA + 6 * i, 0)
    d[SS + 0x70A + i] = 0
    put("<I", d, SS + 0x34, 1)                  # first safehouse
    count = {m: 0 for m in cs.MISSION_IDS}
    for m, _ in EDGES:
        count[m] += 1
    count[0x34D] = 0
    mails, slots = [], []
    for typ, subj, body, unlock, prereq, _now in cs.EMAILS:
        if unlock == 0x344:
            mails.append((typ, subj, body, 0, 5))
        elif not unlock and prereq and prereq != 0x381 and count[prereq] == 0:   # only 0x381 asks Social Club
            mails.append((typ, subj, body, 0, 0x17))
            if len(slots) < 4:
                slots.append(subj)
    for n, e in enumerate(mails):
        put("<HHHBB", d, SS + 0x68 + 8 * n, *e)
    d[SS + 0x797] = len(mails)
    for n, s in enumerate(slots):
        put("<H", d, SS + 0x6D2 + 2 * n, s)
    return d


def card(slot0=None, slot1=None, size=0x80000):
    f = bytearray(b"\xff" * size)
    f[:0x2000] = bytes(0x2000)
    put("<I", f, 0, 0xA731B56F)
    for n, s in ((0, slot0), (1, slot1)):
        if s is not None:
            f[0x1EC + n * 0xF00:0x1EC + n * 0xF00 + 0xD90] = s
    put("<I", f, 4, sum(f[8:0x2000]) & 0xFFFFFFFF)
    return f


def slot_of(f, n): return bytes(f[0x1EC + n * 0xF00:0x1EC + n * 0xF00 + 0xD90])


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, data):
        p = self.dir / name
        p.write_bytes(bytes(data))
        return str(p)

    def run_tool(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cs.main(list(args))
        return rc, out.getvalue(), err.getvalue()

    def edit(self, cmd, data, *extra):
        src = self.write("in.sav", data)
        dst = str(self.dir / "out.sav")
        rc, out, err = self.run_tool(cmd, src, dst, *extra)
        self.assertEqual(rc, 0, err)
        self.assertEqual(Path(src).read_bytes(), bytes(data), "input must stay untouched")
        res = Path(dst).read_bytes()
        self.assertEqual(get("<I", res, 4), sum(res[8:0x2000]) & 0xFFFFFFFF, "checksum")
        self.assertEqual(len(res), len(data))
        allowed = [(4, 8), (0x1EC, 0x1EC + 0xD90), (0x10EC, 0x10EC + 0xD90)]
        for i in range(len(res)):
            if res[i] != data[i]:
                self.assertTrue(any(a <= i < b for a, b in allowed), "byte %#x changed outside slots" % i)
        return res, out


class Formula(unittest.TestCase):
    def test_percent(self):
        self.assertEqual(cs.percent_fixed(1465), 100 << 12)
        self.assertNotEqual(cs.percent_fixed(1464), 100 << 12)
        self.assertEqual(cs.percent_fixed(0), 0)
        # maximum of every term except lions = 1463 (so the lions term must be 2)
        self.assertEqual(600 + 3 * 21 + 100 + 2 * 30 + 4 * 85 + 10 * 8 + 80 + 10 * sum(cs.RAND_LEN), 1463)

    def test_synthetic_slot_is_valid(self):
        f = card(game_slot())
        s = cs.slots(f)
        self.assertEqual([x.n for x in s], [0])
        self.assertEqual(s[0].points(), 13)            # mission 1 + one safehouse
        self.assertTrue(s[0].passed(0x344) and not s[0].passed(0x34D))


class Info(Base):
    def test_info(self):
        p = self.write("a.sav", card(game_slot(), game_slot(year=25)))
        rc, out, err = self.run_tool("info", p, "-v")
        self.assertEqual(rc, 0, err)
        self.assertIn("слот 0", out)
        self.assertIn("слот 1", out)
        self.assertIn("13/1465", out)
        self.assertIn("пройдено 1/60: 0x344", out)
        self.assertIn("предметов в каталоге 20", out)
        self.assertIn("деньги $500", out)

    def test_blank_save_info_refuses(self):
        p = self.write("blank.sav", card())
        rc, out, err = self.run_tool("info", p)
        self.assertEqual(rc, 1)
        self.assertIn("сначала сохранитесь", err)


class Trading(Base):
    def test_trading(self):
        data = card(game_slot())
        res, out = self.edit("trading", data, "--money", "12345")
        d = slot_of(res, 0)
        idx = cs.MISSION_IDS.index
        for m in (0x344, 0x34D, 0x345, 0x34E, 0x34F, 0x346):
            self.assertEqual(st2(d, idx(m)), 3, hex(m))
            self.assertEqual(d[SS + 0x70A + idx(m)], 0)
        self.assertEqual(d[SS + 0x70A + idx(0x347)], 0, "0x347 must be open now")
        self.assertEqual(st2(d, idx(0x347)), 0)
        self.assertEqual(st2(d, idx(0x372)), 0, "no game-complete in trading")
        self.assertEqual(sum(1 for i in range(99) if st2(d, i) == 3), 6)
        self.assertEqual(d[SS + 0x7E0 + 0x12], 1)
        self.assertEqual(d[SS + 0x7E0 + 2], 1)
        self.assertEqual(d[SS + 0x8F8 + 8], 1)
        self.assertEqual(d[SS + 0x8AA], 1)
        self.assertEqual(d[SS + 0x901], 1)
        self.assertEqual(d[SS + 0x8AC], 0, "Ammu app comes only with 0x352")
        self.assertEqual(get("<I", d, 0x48 + 8), 12345)
        subjects = [get("<H", d, SS + 0x68 + 8 * i + 2) for i in range(d[SS + 0x797])]
        self.assertIn(0x538, subjects)                 # unlock email of 0x34F
        self.assertIn(0x4CB, subjects)                 # unlock email of 0x346
        self.assertNotIn(0x54D, subjects)              # Social Club mission email needs the unlock
        before = [get("<H", data, 0x1EC + SS + 0x68 + 8 * i + 2) for i in range(data[0x1EC + SS + 0x797])]
        self.assertEqual(sorted(set(subjects) - set(before)), [0x4C9, 0x4CA, 0x4CB, 0x538])
        self.assertEqual(len(subjects), len(set(subjects)), "no duplicate emails")
        for i in range(d[SS + 0x797]):                 # emails of missions now passed are read
            subj = get("<H", d, SS + 0x68 + 8 * i + 2)
            flags = d[SS + 0x68 + 8 * i + 7]
            if subj in (0x4C9, 0x4CA):
                self.assertEqual(flags & 1, 0)
        s = cs.Slot(0, d)
        s.sanity()
        self.assertEqual(s.points(), 6 * 10 + 3 + 2)    # 6 missions, safehouse, 2 dealers
        self.assertEqual(slot_of(res, 1), slot_of(data, 1))
        self.assertIn("0x346", out)
        self.assertIn("статус 0 -> 3", out)

    def test_trading_twice_is_noop(self):
        once, _ = self.edit("trading", card(game_slot()))
        os.remove(self.dir / "out.sav")
        twice, out = self.edit("trading", once)
        self.assertEqual(twice, once)
        self.assertIn("без изменений", out)


class Max(Base):
    def test_max_both_slots(self):
        data = card(game_slot(), game_slot(year=25, money=7))
        res, out = self.edit("max", data)
        for n in (0, 1):
            d = slot_of(res, n)
            s = cs.Slot(n, d)
            s.sanity()
            self.assertEqual(s.points(), 1465)
            self.assertEqual(cs.percent_fixed(s.points()), 100 << 12)
            self.assertEqual(get("<I", d, 0x1CC + 8), PLAYTIME, "Has100Percent")
            self.assertEqual(get("<I", d, 0x1CC + 0xC), PLAYTIME, "story completion time")
            self.assertEqual(get("<H", d, 0x1CC + 0x6C), 2, "lions")
            for i in range(37, 97):
                self.assertEqual(st2(d, i), 3)
                self.assertEqual(d[SS + 0x70A + i], 0)
                self.assertEqual(d[SS + 0x3EA + 6 * i:SS + 0x3EA + 6 * i + 6], bytes(6))
            orig = slot_of(data, n)
            for i in list(range(0, 37)) + [97, 98]:
                self.assertEqual(st2(d, i), st2(orig, i), "odd jobs / social club untouched")
            for i in range(d[SS + 0x799]):
                self.assertEqual(d[SS + 0x2EE + 4 * i + 2] & 3, 1, "every catalogue item on sale")
            self.assertEqual(d[SS + 0x8AC], 1)
            self.assertEqual(d[SS + 0x8AD], 0, "the game runs its own Ammu tutorial")
            a, b = d[0x48 + 0xBD], d[0x48 + 0xBE]
            self.assertTrue(0 < a < 20 and 0 < b < 20 and a != b)
            self.assertEqual(d[SS + 0x797], orig[SS + 0x797], "max sends no emails")
            self.assertEqual(d[:0x48], orig[:0x48], "header untouched")
        self.assertEqual(get("<I", slot_of(res, 1), 0x48 + 8), 7, "money untouched without --money")
        self.assertIn("процент: 0.88% -> 100.00%", out)

    def test_max_after_trading_and_twice(self):
        tr, _ = self.edit("trading", card(game_slot()))
        os.remove(self.dir / "out.sav")
        mx, _ = self.edit("max", tr)
        self.assertEqual(cs.Slot(0, slot_of(mx, 0)).points(), 1465)
        os.remove(self.dir / "out.sav")
        again, out = self.edit("max", mx)
        self.assertEqual(again, mx)
        self.assertIn("без изменений", out)

    def test_bare_8k_image(self):
        res, _ = self.edit("max", card(game_slot(), size=0x2000))
        self.assertEqual(len(res), 0x2000)


class Money(Base):
    def test_money_clamp(self):
        res, out = self.edit("money", card(game_slot()), "123456789")
        self.assertEqual(get("<I", slot_of(res, 0), 0x48 + 8), 99999999)
        self.assertIn("деньги: 500 -> 99999999", out)

    def test_negative_refused(self):
        src = self.write("in.sav", card(game_slot()))
        rc, _, err = self.run_tool("money", src, str(self.dir / "o.sav"), "--", "-5")
        self.assertEqual(rc, 1)
        self.assertFalse((self.dir / "o.sav").exists())


class Refusals(Base):
    def refuse(self, data, text, out_name="o.sav"):
        src = self.write("in.sav", data)
        out = self.dir / out_name
        rc, _, err = self.run_tool("max", src, str(out))
        self.assertEqual(rc, 1, err)
        self.assertIn(text, err)
        return out

    def test_bad_game_id(self):
        f = card(game_slot())
        put("<I", f, 0, 0x12345678)
        self.assertFalse(self.refuse(f, "game id").exists())

    def test_bad_checksum(self):
        f = card(game_slot())
        f[0x300] ^= 1
        self.assertFalse(self.refuse(f, "контрольная сумма").exists())

    def test_other_build(self):
        s = game_slot()
        s[8:8 + 4] = b" 999"
        self.assertFalse(self.refuse(card(s), "версия сборки").exists())

    def test_other_header(self):
        s = game_slot()
        put("<H", s, 4, 0x4C0)
        self.assertFalse(self.refuse(card(game_slot(), s), "заголовок").exists())

    def test_odd_size(self):
        self.refuse(card(game_slot(), size=0x10000), "размер")

    def test_insane_contents(self):
        s = game_slot()
        s[SS + 0x799] = 40
        self.refuse(card(s), "другая версия")

    def test_existing_output_kept(self):
        src = self.write("in.sav", card(game_slot()))
        out = self.write("o.sav", b"keep me")
        rc, _, err = self.run_tool("max", src, out)
        self.assertEqual(rc, 1)
        self.assertEqual(Path(out).read_bytes(), b"keep me")

    def test_failed_recheck_removes_output(self):
        src = self.write("in.sav", card(game_slot()))
        out = self.dir / "o.sav"
        real_load = cs.load

        def bad_load(path):
            f = real_load(path)
            if path == str(out):
                f[0x300] ^= 1          # pretend the written file came back different
            return f
        cs.load = bad_load
        try:
            rc, _, err = self.run_tool("max", src, str(out))
        finally:
            cs.load = real_load
        self.assertEqual(rc, 1)
        self.assertIn("удалён", err)
        self.assertFalse(out.exists())

    def test_same_file(self):
        src = self.write("in.sav", card(game_slot()))
        rc, _, err = self.run_tool("trading", src, src)
        self.assertEqual(rc, 1)
        self.assertIn("отличаться", err)


class CommandLine(Base):
    def test_cli_isolated(self):
        src = self.write("in.sav", card(game_slot()))
        dst = str(self.dir / "out.sav")
        tool = str(HERE / "ctwsave.py")
        r = subprocess.run([sys.executable, "-I", tool, "max", src, dst, "--money", "1000000"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = subprocess.run([sys.executable, "-I", tool, "info", dst], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("1465/1465 очков = 100.00%", r.stdout)
        self.assertIn("деньги $1000000", r.stdout)
        self.assertIn("пройдено 60/60", r.stdout)

    def test_help_does_not_crash(self):
        tool = str(HERE / "ctwsave.py")
        for args in ([], ["-h"], ["info", "-h"], ["trading", "-h"], ["max", "-h"], ["money", "-h"]):
            r = subprocess.run([sys.executable, "-I", tool] + args, capture_output=True, text=True)
            self.assertNotIn("Traceback", r.stderr, args)
            self.assertIn(r.returncode, (0, 2), args)
            self.assertIn("usage", r.stdout, args)


if __name__ == "__main__":
    unittest.main(verbosity=2)
