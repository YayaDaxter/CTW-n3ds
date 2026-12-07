"""The public recipe must not carry the game: no 32-byte window of its literal bytes (our patches, stubs, tables)
may occur in the ROM's ARM9/ARM7 binaries or ARM9 overlays.  Trivial windows are skipped: one or two distinct
byte values (zero fills, 0xFF padding) or at most 4 non-zero bytes (a zero fill with a few small counters: the
first test30 run matched our HLE descriptor table {0,0},{1,0},{2,0} after its zero gap with a zero area of
overlay 190 - no game content).

    python3 -I builder/tests/test_no_rom_content.py [ROM] [RECIPE]
defaults: game/rom/ctw.nds, builder/data/prep_recipe.json (env CTW_ROM / CTW_RECIPE too).  Needs the ROM, so it
runs only on a machine that has one (dev, or the user's own computer)."""
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "builder"))
from ctwbuild import nds, recipe as rcp, rom as romcheck   # noqa: E402

W = 32
ARGS = [a for a in sys.argv[1:] if not a.startswith("-")]
ROM = Path(ARGS[0] if len(ARGS) > 0 else os.environ.get("CTW_ROM") or ROOT / "game" / "rom" / "ctw.nds")
RECIPE = Path(ARGS[1] if len(ARGS) > 1 else os.environ.get("CTW_RECIPE") or ROOT / "builder" / "data" /
              "prep_recipe.json")
ALLOWED_PIECE_KEYS = ({"zero"}, {"ovl", "off", "n"})


def game_blobs(rom):
    h = nds.Header(rom)
    out = [("arm9", nds.arm9_binary(rom)), ("arm7", rom[h.arm7_off:h.arm7_off + h.arm7_size])]
    for oid, _, _, _, file_id, _ in nds.overlays9(rom):
        fs, fe = nds.fat_entry(rom, file_id)               # the overlay file as stored (none is compressed in YGXP)
        out.append((f"overlay {oid}", rom[fs:fe]))
    return out


def windows(runs):
    """{window: where} of the non-trivial 32-byte windows of the literal runs"""
    out = {}
    for where, b in runs:
        for i in range(len(b) - W + 1):
            w = b[i:i + W]
            if len(set(w)) > 2 and W - w.count(0) > 4:
                out.setdefault(w, f"{where} +{i:#x}")
    return out


def find_in(blobs, wins):
    hits = []
    for name, blob in blobs:
        for i in range(len(blob) - W + 1):
            w = blob[i:i + W]
            if w in wins:
                hits.append(f"{wins[w]} = {name} +{i:#x}")
    return hits


@unittest.skipUnless(ROM.exists() and RECIPE.exists(), "needs the ROM and the recipe")
class NoRomContent(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rom = romcheck.load(ROM)
        cls.recipe = rcp.load(RECIPE)
        cls.blobs = game_blobs(cls.rom)

    def test_scanner_finds_game_bytes(self):
        """the scan itself works: a window taken from the ARM9 binary is found"""
        arm9 = self.blobs[0][1]
        w = arm9[0x1000:0x1000 + W]
        self.assertGreater(len(set(w)), 2)
        self.assertTrue(find_in(self.blobs[:1], {w: "probe"}))

    def test_literals_not_in_rom(self):
        runs = rcp.literal_runs(self.recipe)
        wins = windows(runs)
        hits = find_in(self.blobs, wins)
        print(f"\n  {sum(len(b) for _, b in runs):,} literal bytes, {len(wins):,} non-trivial windows, "
              f"{sum(len(b) for _, b in self.blobs):,} game bytes scanned, {len(hits)} hits")
        self.assertEqual(hits[:20], [])

    def test_recipe_shape(self):
        """only the piece kinds recipe.py knows, no names: references by address / overlay id only"""
        text = RECIPE.read_text(encoding="utf-8")
        self.assertNotIn("::", text)
        r = json.loads(text)
        self.assertEqual(set(r), {"format", "version", "note", "rom", "output", "head", "fixups", "shadow",
                                  "segments", "patches"})
        for kind in ("segments", "patches"):
            for s in r[kind]:
                self.assertEqual(set(s), {"addr", "size", "data"})
                for p in s["data"]:
                    if isinstance(p, dict):
                        self.assertIn(set(p), ALLOWED_PIECE_KEYS)
                    else:
                        self.assertIsInstance(p, (int, str))


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0], "-v"])
