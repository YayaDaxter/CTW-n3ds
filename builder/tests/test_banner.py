"""The HOME-menu banner: the CGFX reader/writer (cgfx.py) and the briefcase banner (banner.py).

    python3 -I builder/tests/test_banner.py [ROM]     (default game/rom/ctw.nds, env CTW_ROM; bannertool from
                                                     tools/ctr/bannertool, env CTW_BANNERTOOL)

Without bannertool the template tests are skipped, without the ROM the banner tests; everything the tests write
goes to a temporary folder that is deleted (the banner is made from the ROM: private)."""
import math
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "builder"))
from ctwbuild import banner, cgfx, exe, rom as romcheck   # noqa: E402

ARGS = [a for a in sys.argv[1:] if not a.startswith("-")]
ROM = Path(ARGS[0] if ARGS else os.environ.get("CTW_ROM") or ROOT / "game" / "rom" / "ctw.nds")
TOOL = Path(os.environ.get("CTW_BANNERTOOL") or ROOT / "tools" / "ctr" / exe("bannertool"))


def lookup(tree, names, key):
    """search a DICT tree as the console does: down from the root's left child while the refbit falls"""
    k = key.encode()
    parent, cur = 0, tree[0][1]
    while tree[parent][0] > tree[cur][0]:
        parent = cur
        cur = tree[cur][2] if cgfx._bit(k, tree[cur][0]) else tree[cur][1]
    return cur if cur and names[cur - 1] == key else None


class Pure(unittest.TestCase):
    def test_dict_tree_finds_every_name(self):
        sets = [["COMMON"], ["a", "b"], ["SkeletalAnimation", "VisibilityAnimation", "MaterialAnimation"],
                [f"Materials[\"m{i}\"].X{j}" for i in range(4) for j in range(5)], ["x", "xx", "xxx", "y", "abc"]]
        for names in sets:
            tree = cgfx.build_dict_tree(names)
            self.assertEqual(len(tree), len(names) + 1)
            for i, n in enumerate(names):
                self.assertEqual(lookup(tree, names, n), i + 1, (names, n))
            self.assertIsNone(lookup(tree, names, "not-there"))

    def test_lz11(self):
        # literal 'ab', then a 0x11-long reference to distance 2 (ind 0), then a 3-long reference (ind 2)
        stream = bytes([0x11, 22, 0, 0, 0b00110000, ord("a"), ord("b"), 0x00, 0x00, 0x01, 0x20, 0x01])
        out, end = cgfx.lz11_decompress(stream)
        self.assertEqual(out, b"ab" * 11)
        self.assertEqual(end, len(stream))

    def test_rgba4_round_trip(self):
        rows = [[(x * 17 % 256 // 17 * 17, y * 17 % 256 // 17 * 17, (x ^ y) % 16 * 17, 255) for x in range(16)]
                for y in range(8)]
        data = cgfx.rgba4_tiles(rows, 16, 8, dither=False)
        self.assertEqual(cgfx.rgba4_untile(data, 16, 8), rows)
        self.assertEqual(cgfx.morton_index(1, 0, 8), 1)
        self.assertEqual(cgfx.morton_index(0, 1, 8), 2)
        self.assertEqual(cgfx.morton_index(8, 0, 16), 64)

    def test_model(self):
        tris, verts, idx, bbox, info = banner.build_mesh()
        self.assertLessEqual(len(verts), 256)
        self.assertEqual(len(idx), 3 * len(tris))
        self.assertGreaterEqual(info["z_range"][0], 0.0)              # in front of the template's plane
        x0, x1, y0, y1 = info["projected"]
        self.assertTrue(banner.FIT[0] - 1e-6 <= x0 < x1 <= banner.FIT[1] + 1e-6)
        self.assertTrue(banner.FIT[2] - 1e-6 <= y0 < y1 <= banner.FIT[3] + 1e-6)
        for p, uv in verts:
            self.assertTrue(0 <= uv[0] <= 1 and 0 <= uv[1] <= 1)
        centre, size = bbox
        for p, _ in verts:
            for i in range(3):
                self.assertLessEqual(abs(p[i] - centre[i]), size[i] / 2 + 1e-6)
        # a closed box seen from the camera shows its lid (counter-clockwise) and hides its bottom
        lid = tris[0]
        pts = [banner.project(p)[:2] for p, _ in lid]
        area = (pts[1][0] - pts[0][0]) * (pts[2][1] - pts[0][1]) - (pts[2][0] - pts[0][0]) * (pts[1][1] - pts[0][1])
        self.assertGreater(area, 0)

    def test_jingle(self):
        s = banner.jingle()
        self.assertEqual(len(s), int(banner.RATE * 0.5))
        self.assertLessEqual(max(abs(v) for v in s), 32767 // 2 + 1)
        self.assertTrue(all(v == 0 for v in banner.jingle(silent=True)))


@unittest.skipUnless(TOOL.is_file(), f"no bannertool at {TOOL}")
class Template(unittest.TestCase):
    def test_texture_layout_as_bannertool(self):
        """rgba4_tiles must lay a picture out as bannertool itself does (row 0 = image top), and the template's
        plane must map the image top to v = 1: that pair is what banner.py's uv formula v = 1 - y / height relies
        on (a flipped tiling would put the briefcase upside down on the console)"""
        import random
        rnd = random.Random(7)
        rows = [[tuple(rnd.randrange(16) * 17 for _ in range(3)) + (255,) for _ in range(256)] for _ in range(128)]
        with tempfile.TemporaryDirectory() as d:
            banner.png(rows, Path(d) / "p.png")
            (Path(d) / "s.wav").write_bytes(banner.wav_bytes([0] * 1024))
            banner.run_bannertool(TOOL, ["makebanner", "-i", str(Path(d) / "p.png"), "-a",
                                         str(Path(d) / "s.wav"), "-o", str(Path(d) / "p.bnr")])
            doc = cgfx.Cgfx(cgfx.parse_bnr((Path(d) / "p.bnr").read_bytes())["cgfx"]["common"])
        self.assertEqual(doc.raw("texture")["data"], cgfx.rgba4_tiles(rows, 256, 128, dither=False))
        vb = doc.raw("vertex")["data"]
        verts = [struct.unpack_from("<5f", vb, i) for i in range(0, len(vb), 20)]
        top, bottom = max(v[1] for v in verts), min(v[1] for v in verts)
        self.assertEqual({v[4] for v in verts if v[1] == top}, {1.0})
        self.assertEqual({v[4] for v in verts if v[1] == bottom}, {0.0})

    def test_raw_buffer_outside_imag_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            tmpl = banner.template(TOOL, d)
        doc = cgfx.Cgfx(tmpl)
        r = doc.raw("texture")
        bad = bytearray(tmpl)
        struct.pack_into("<I", bad, r["count_field"], len(r["data"]) + 0x100)   # runs past the end of IMAG
        with self.assertRaises(cgfx.CgfxError):
            cgfx.Cgfx(bytes(bad))

    def test_round_trip_and_rewrite(self):
        with tempfile.TemporaryDirectory() as d:
            tmpl = banner.template(TOOL, d)
        doc = cgfx.Cgfx(tmpl)
        self.assertEqual(cgfx.encode(doc), tmpl)                         # byte for byte
        sm = doc.summary()
        self.assertEqual((sm["vertices"], sm["triangles"], sm["texture"]), (4, 2, (256, 128, 4)))
        self.assertEqual(doc.get("bone.billboard"), 5)
        # a small mesh and a 256 x 256 texture through the writer, read back
        verts = [((x, y, z), (x / 4 + .5, y / 4 + .5)) for x, y, z in
                 ((-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0), (0, 0, 2))]
        idx = [0, 1, 2, 0, 2, 3, 0, 1, 4]
        tex = bytes(range(256)) * 512
        out, sm = banner.make_cgfx(tmpl, verts, idx, ([0, 0, 1], [2, 2, 2]), tex)
        back = cgfx.Cgfx(out)
        self.assertEqual(back.raw("texture")["data"], tex)
        self.assertEqual(back.raw("index")["data"], bytes(idx))
        self.assertEqual(struct.unpack_from("<5f", back.raw("vertex")["data"], 80), (0, 0, 2, .5, .5))
        self.assertEqual(back.raw("texture")["at"] % 128, 0)
        self.assertEqual(cgfx.encode(back), out)
        # the DATA block keeps its size and everything but the edited fields
        diff = [o for o in range(back.imag_off) if out[o] != tmpl[o]]
        allowed = set()
        for note in ("face.indices", "vb.data", "image.data", "txob.width", "txob.height", "image.width",
                     "image.height", "bone.billboard"):          # (test35: billboard off, the case may turn)
            allowed.update(range(back.notes[note], back.notes[note] + 4))
        for r in back.raws:
            allowed.update(range(r["count_field"], r["count_field"] + 4))
        bb = back.notes["shape.bbox"]
        allowed.update(range(bb + 4, bb + 16))
        allowed.update(range(bb + 52, bb + 64))
        allowed.update(range(12, 16))
        self.assertEqual([hex(o) for o in diff if o not in allowed], [])


@unittest.skipUnless(TOOL.is_file() and ROM.is_file(), "needs bannertool and the ROM")
class Banner(unittest.TestCase):
    def test_build(self):
        rom = romcheck.load(ROM)
        romcheck.verify(rom)
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "banner.bnr"
            r = banner.build(rom, TOOL, out)
            data = out.read_bytes()
        b = cgfx.parse_bnr(data)
        self.assertEqual(list(b["cgfx"]), ["common"])
        doc = cgfx.Cgfx(b["cgfx"]["common"])
        sm = doc.summary()
        self.assertEqual(sm["texture"], (256, 256, 4))
        self.assertEqual(sm["vertices"], r["mesh"]["vertices"])
        self.assertLess(sm["file_size"], 512 * 1024)
        cw = cgfx.parse_cwav(b["cwav"])
        self.assertEqual((cw["encoding"], cw["channels"]), ("PCM16", 1))
        self.assertLessEqual(cw["frames"] / cw["rate"], 3.0)
        self.assertTrue(math.isclose(cw["frames"] / cw["rate"], 0.5, abs_tol=0.01))


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
