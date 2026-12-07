"""builder/profiles/default.json must say what the code does (test30: the profile is the one list of what the user
approved; this test catches a change in the code that the profile does not follow, or the other way round).

    python3 -I builder/tests/test_profile.py         (no ROM needed; the mod check runs where the private
                                                      builder/profiles/mod.local.json and the mod folder are:
                                                      env CTW_MOD or the folder that file names)"""
import hashlib
import json
import os
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROFILE = json.loads((ROOT / "builder" / "profiles" / "default.json").read_text(encoding="utf-8"))
sys.path.insert(0, str(ROOT / "tools" / "audio"))
try:
    import psp_audio   # noqa: E402
except ImportError:                                  # a tree without the dev tools (tools/audio/psp_audio.py)
    raise unittest.SkipTest("tools/audio/psp_audio.py is not here")

AUDIO = PROFILE["audio"]
X = AUDIO["extra_stations"]
LOCAL = ROOT / "builder" / "profiles" / "mod.local.json"     # private, never exported: the mod's folder and files
MOD_ID = json.loads(LOCAL.read_text(encoding="utf-8")) if LOCAL.is_file() else None
MOD = Path(os.environ.get("CTW_MOD") or ROOT / MOD_ID["dir"]) if MOD_ID else None


class Profile(unittest.TestCase):
    def test_psp_map(self):
        m = {int(k): v for k, v in AUDIO["psp_map"].items() if k != "note"}
        self.assertEqual(m, psp_audio.MAP)
        self.assertEqual(set(AUDIO["not_looped"]), psp_audio.NOT_LOOPED)
        self.assertEqual(AUDIO["rate"], psp_audio.RATE)

    def test_psp_stations(self):
        psp = {s["slot"]: s["file"] for s in X["stations"] if s["source"] == "psp"}
        self.assertEqual(psp, psp_audio.EXTRA)
        self.assertEqual((X["first"], X["last"]), (psp_audio.EXTRA_FIRST, psp_audio.EXTRA_LAST))

    def test_mod_stations(self):
        """--extra-order minus --extra-skip, from slot 36 on, gives the profile's mod stations"""
        picked = [f for f in X["mod_order"] if f not in X["mod_skip"]]
        slots = {psp_audio.EXTRA_DIR_FIRST + i: f for i, f in enumerate(picked)}
        mod = {s["slot"]: s["file"] for s in X["stations"] if s["source"] == "mod"}
        self.assertEqual(slots, mod)
        run = AUDIO["runs"]["audio_all"]
        self.assertEqual(run[run.index("--extra-order") + 1].split(","), X["mod_order"])
        self.assertEqual(run[run.index("--extra-skip") + 1].split(","), X["mod_skip"])
        self.assertEqual(int(run[run.index("--extra-rate") + 1]), AUDIO["extra_dir_rate"])

    def test_names(self):
        for s in X["stations"]:
            self.assertLessEqual(len(s["name"]), psp_audio.NAME_MAX, s["name"])
            self.assertTrue(re.fullmatch(r"[A-Z0-9 .\-]+", s["name"]), s["name"])
        self.assertEqual([s["slot"] for s in X["stations"]], list(range(30, 43)))

    def test_runtime_defaults(self):
        src = (ROOT / "game" / "port3ds" / "source" / "rt_3ds.c").read_text(encoding="utf-8")
        m = re.search(r"PortSettings port_set = \{([^}]*)\}", src)
        self.assertIsNotNone(m)
        v = [x.strip().rstrip("f") for x in m.group(1).split(",")]
        st = PROFILE["settings"]
        self.assertEqual([float(v[0]), float(v[1]), int(v[2]), int(v[3]), int(v[4])],
                         [st["st_max"], st["st_pop"], int(st["wide"]), int(st["cstick_cam"]), int(st["xradio"])])

    def test_no_mod_identity_in_the_profile(self):
        """the profile is published: it must not name the third-party mod's folder or its files' sizes / hashes"""
        self.assertNotIn("mod", AUDIO)
        self.assertIsNone(re.search(r"sha1|mods/|[0-9a-f]{40}", json.dumps(AUDIO)))
        self.assertNotIn("mods/", (ROOT / "builder" / "profiles" / "default.json").read_text(encoding="utf-8"))

    @unittest.skipUnless(MOD and MOD.is_dir(), "mod.local.json or the mod folder not here")
    def test_mod_files(self):
        for f in MOD_ID["files"]:
            p = MOD / f["file"]
            self.assertTrue(p.exists(), p)
            self.assertEqual(p.stat().st_size, f["size"], p)
            h = hashlib.sha1()
            with p.open("rb") as fh:
                for b in iter(lambda: fh.read(1 << 20), b""):
                    h.update(b)
            self.assertEqual(h.hexdigest(), f["sha1"], p)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0], "-v"])
