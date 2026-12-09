"""The two languages (ctwbuild/i18n.py): the table is complete (every Russian text in the builder's code that a
user can see has an English one, with the same fields), an "en" request brings no Russian text back (describe, env,
a build's error, the notes and the memo .txt, the page's server), "ru" stays what it was, and the page's own table
(app/page.html TEXT) has both languages for every key it uses.  Standard library only, no ROM needed."""
import ast
import io
import json
import re
import string
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
B = ROOT / "builder"
sys.path.insert(0, str(B))
sys.path.insert(0, str(B / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))                # test_builder's helpers, also under -I
from ctwbuild import audio, build, cia, i18n                              # noqa: E402
import server                                                           # noqa: E402
from test_builder import api, at3, fake_pack                            # noqa: E402

CYR = re.compile("[А-Яа-яЁё]")
PROFILE = audio.load_profile(B / "profiles" / "default.json")
# the code whose Russian texts reach a user through a request: all of them go through the table
TRANSLATED = ("ctwbuild/build.py", "ctwbuild/api.py", "ctwbuild/audio.py", "ctwbuild/rom.py", "ctwbuild/cia.py",
              "ctwbuild/iso.py", "ctwbuild/recipe.py", "ctwbuild/exheader.py", "ctwbuild/icons.py",
              "ctwbuild/stationpack.py", "ctw.py", "app/server.py")
# Russian on purpose, outside the two-language contract: i18n.py (the table itself); bundle.py and macapp.py (the
# README files, written in both languages or for the private copy; the Mac app's copyright line); hdcars.py (dev
# only, not in a build); selfcheck.py (a folder name with non-ASCII letters, a test of the tools)
RUSSIAN_KEPT = ("i18n.py", "bundle.py", "macapp.py", "hdcars.py", "selfcheck.py")


def fields(text):
    return sorted({f for _, f, _, _ in string.Formatter().parse(text) if f is not None})


def russian_literals(path):
    """every string constant with a Russian letter in a Python file, docstrings left out: (line, text)"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body \
                and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
            docs.add(id(node.body[0].value))
    return [(n.lineno, n.value) for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs and CYR.search(n.value)]


def russian_in(obj, allowed=()):
    """the strings with a Russian letter anywhere in a JSON-like value; allowed: texts (paths) cut out first"""
    found = []

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                walk(k)
                walk(v)
        elif isinstance(x, (list, tuple)):
            for v in x:
                walk(v)
        elif isinstance(x, str):
            text = x
            for a in sorted(allowed, key=len, reverse=True):
                text = text.replace(a, "")
            if CYR.search(text):
                found.append(x)
    walk(obj)
    return found


class Table(unittest.TestCase):
    def test_every_text_has_both_languages(self):
        for ru, en in i18n.EN.items():
            self.assertTrue(CYR.search(ru), ru)
            self.assertTrue(en.strip(), ru)
            self.assertFalse(CYR.search(en), en)
            self.assertEqual(fields(ru), fields(en), ru)                  # the same fields in both
            self.assertNotIn("", fields(ru), ru)                          # named fields only
            self.assertEqual(ru[:len(ru) - len(ru.lstrip())], en[:len(en) - len(en.lstrip())], ru)   # log indent
            fmt = {f: "X" for f in fields(ru)}
            self.assertFalse(CYR.search(i18n.tr(ru, "en", **fmt)), ru)
            self.assertEqual(i18n.tr(ru, "ru", **fmt), ru.format(**fmt))
            self.assertNotRegex(en, r"(?i)\b(we|our|ours|us)\b")          # impersonal, as the Russian
        self.assertNotRegex(" ".join(i18n.EN), r"(?i)\b(мы|нам|нас|наш\w*)\b")

    def test_no_untranslated_text_in_the_code(self):
        """a Russian string in the builder's code is a key of the table (so f-strings with Russian are out: their
        pieces are not keys); the note templates too"""
        for rel in TRANSLATED:
            for line, text in russian_literals(B / rel):
                self.assertIn(text, i18n.EN, f"{rel}:{line}: no English for {text[:60]!r}")
        for text in build.NOTE_RU.values():
            self.assertIn(text, i18n.EN)
        for kind in server.PICK.values():
            self.assertIn(kind[1], i18n.EN)
        known = set(TRANSLATED) | {"ctwbuild/" + n for n in RUSSIAN_KEPT}
        for p in sorted((B / "ctwbuild").glob("*.py")):                   # a new module with Russian: decide here
            if russian_literals(p):
                self.assertIn("ctwbuild/" + p.name, known, f"{p.name} has Russian texts: add it to TRANSLATED")

    def test_tr(self):
        self.assertEqual(i18n.tr("Подходит.", "en"), "OK.")
        self.assertEqual(i18n.tr("Подходит."), "Подходит.")
        self.assertEqual(i18n.tr("Подходит.", "de"), "Подходит.")         # unknown language: Russian
        self.assertEqual(i18n.tr("нет в таблице {x}", "en", x=1), "нет в таблице 1")
        self.assertEqual((i18n.lang(None), i18n.lang("en"), i18n.lang("EN"), i18n.lang(5)), ("ru", "en", "ru", "ru"))
        m = i18n.T("Не могу добавить выбранные станции: {notes}.",
                   notes=[i18n.T(build.NOTE_RU["needs_iso"], x=30), i18n.T(build.NOTE_RU["missing_mod"], x="DFA")])
        self.assertEqual(str(m), "Не могу добавить выбранные станции: станция 30 берётся из образа PSP, а он не "
                                 "указан; в папке мода нет файла DFA.")
        self.assertEqual(m.tr("en"), "Cannot add the chosen stations: station 30 comes from the PSP image, which is "
                                     "not given; the mod folder has no file DFA.")
        e = build.BuildError("Не удалось прочитать файл игры: {e}", e=OSError("boom"))
        self.assertEqual((str(e), e.text(), e.text("en"), i18n.tr(e, "en")),
                         ("Не удалось прочитать файл игры: boom",) * 2 + ("Could not read the game file: boom",) * 2)
        self.assertEqual((build._mb(5 << 20), build._mb(5 << 20, "en")), ("5 МБ", "5 MB"))

    def test_genres(self):
        for s in audio.catalog(PROFILE):
            if s["genre"]:
                self.assertIn(s["genre"], i18n.GENRE_RU)                  # every station's genre has a Russian text
                self.assertTrue(CYR.search(i18n.genre(s["genre"], "ru")), s)
            self.assertEqual(i18n.genre(s["genre"], "en"), s["genre"])
            self.assertFalse(CYR.search(s["genre"] + s["name"]), s)       # the profile itself: no Russian

    def test_system_lang(self):
        ru = lambda cmd: '(\n    "ru-RU",\n    "en-US"\n)\n'             # noqa: E731
        en = lambda cmd: '(\n    "en-GB",\n    "ru-RU"\n)\n'             # noqa: E731
        self.assertEqual(i18n.system_lang("darwin", {}, ru), "ru")
        self.assertEqual(i18n.system_lang("darwin", {"LANG": "ru_RU.UTF-8"}, en), "en")
        self.assertEqual(i18n.system_lang("darwin", {"LANG": "ru_RU.UTF-8"}, lambda cmd: ""), "ru")
        self.assertEqual(i18n.system_lang("linux", {"LANG": "ru_RU.UTF-8"}), "ru")
        self.assertEqual(i18n.system_lang("linux", {"LC_ALL": "de_DE.UTF-8", "LANG": "ru_RU.UTF-8"}), "en")
        self.assertEqual(i18n.system_lang("linux", {"LC_ALL": "C", "LANG": "ru_RU.UTF-8"}), "ru")
        self.assertEqual(i18n.system_lang("linux", {}), "en")
        self.assertIn(i18n.system_lang(), i18n.LANGS)


class Engine(unittest.TestCase):
    """build.describe / result_notes / install_note and `ctw.py api` in both languages"""

    def describe(self, lang, d):
        """describe() of inputs that are each wrong in its own way, with the stand-in stations pack embedded"""
        d = Path(d)
        (d / "мод").mkdir()                                              # a mod folder without .at3, a Russian path
        (d / "мод2").mkdir()
        (d / "мод2" / "RADIO1.at3").write_bytes(at3(22050 * 60, rate=44100, ch=1, size=4096))
        (d / "small.nds").write_bytes(b"x" * 100)
        (d / "bad.iso").write_bytes(b"x" * 100000)
        (d / "dspfirm.cdc").write_bytes(b"x" * 10)
        fake_pack(d / "stations")
        real = build.resources
        build.resources = lambda: dict(real(), stations=d / "stations")
        try:
            out = []
            for req in ({}, {"nds": str(d / "small.nds"), "iso": str(d / "bad.iso"), "mod": str(d / "мод"),
                             "dsp": str(d / "dspfirm.cdc"), "out": str(d / "результат")},
                        {"nds": str(d / "нет.nds"), "iso": str(d / "нет.iso"), "mod": str(d / "мод2"),
                         "dsp": str(d / "нет.cdc")},
                        {"nds": str(B / "ctw.py"), "iso": str(B / "ctw.py"), "dsp": str(B / "ctw.py")}):
                opts = build.options_from_dict(dict(req, lang=lang) if lang else req)
                got = build.describe(opts)
                got["estimate"] = build.estimate(opts, got)
                del got["estimate"]["free_bytes"], got["estimate"]["ok"]   # the disk's state, not a text
                out.append(got)
            return out
        finally:
            build.resources = real

    def test_describe_en_has_no_russian(self):
        with tempfile.TemporaryDirectory() as d:
            got = self.describe("en", d)
            self.assertEqual(russian_in(json.loads(json.dumps(got)), allowed=[str(Path(d))]), [])
            for g in got[1:]:
                self.assertEqual([g[k]["ok"] for k in ("rom", "iso", "dsp")], [False] * 3)
            self.assertEqual((got[1]["mod"]["ok"], got[2]["mod"]), (False, {"ok": True, "text": ".at3 files found: 1."}))
            st = {s["slot"]: s for s in got[0]["stations"]}
            self.assertEqual((st[30]["genre"], st[38]["genre"], st[38]["embedded"]), ("metal", "Russian (GTA IV)", True))

    def test_describe_ru_is_as_before(self):
        with tempfile.TemporaryDirectory() as d:
            got = self.describe(None, d)                                  # no "lang": Russian
            plain = json.dumps(got).replace(json.dumps(d)[1:-1], "D")
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(json.dumps(self.describe("ru", d)).replace(json.dumps(d)[1:-1], "D"), plain)
        for g in got[1:]:
            for k in ("rom", "iso", "dsp"):
                self.assertTrue(CYR.search(g[k]["text"]), g[k])
        self.assertEqual(got[2]["mod"]["text"], "Найдено файлов .at3: 1.")
        st = {s["slot"]: s for s in got[0]["stations"]}
        self.assertEqual((st[30]["genre"], st[38]["genre"]), ("метал", "русская музыка (GTA IV)"))
        self.assertEqual(build.Options("/a", "/o").lang, "ru")
        self.assertEqual(build.options_from_dict({"lang": "en"}).lang, "en")
        self.assertEqual(build.options_from_dict({"lang": "xx"}).lang, "ru")

    def test_notes_and_memo(self):
        r = {"cia": "/x/CTW-port-t-save-test.cia", "bytes": 1, "stations": [{"slot": 36, "name": "MASSIVE B"}],
             "tag": "t", "test": True, "dsp_inside": False, "audio": True, "made": "2026-12-08 00:00",
             "starter_save": True}
        ru, en = build.install_note(r), build.install_note(r, "en")
        self.assertEqual(build.install_note(r, "ru"), ru)
        self.assertEqual(russian_in([en, build.result_notes(r, "en")]), [])
        self.assertEqual(len(ru.splitlines()), len(en.splitlines()))      # line for line the same memo
        for same in ("CTW-port-t-save-test.cia", "3ds/ctw_save/ctw.sav", "Export save to SD", "Import save from SD",
                     "3ds/ctw_logs", "3ds/dspfirm.cdc", "a36  MASSIVE B", "Install and delete CIA", "100 %"):
            self.assertIn(same, ru)
            self.assertIn(same, en)
        for want in ("HOW TO INSTALL", "THE SAVE", "HOW TO REMOVE", "TEST BUILD", "TEST SAVE:",
                     f"Software -> {cia.SHORT_TITLE} -> Delete."):
            self.assertIn(want, en)
        self.assertEqual(len(build.result_notes(r, "en")), len(build.result_notes(r)))
        memo = build.install_memo(r)                                       # the file next to the .cia: both languages
        self.assertEqual(memo, build.install_note(r, "en") + "\n" + build.MEMO_RULE + "\n\n" + ru)
        head, rule, tail = memo.partition(build.MEMO_RULE)
        self.assertTrue(rule)
        self.assertEqual(head.strip() + "\n", en)                          # English first
        self.assertEqual(tail.strip() + "\n", ru)                          # then Russian
        self.assertEqual(russian_in([head]), [])
        self.assertIn("HOW TO INSTALL", head)
        self.assertIn("КАК УСТАНОВИТЬ", tail)

    def test_api(self):
        """`ctw.py api`: "lang" in the request, the answer's texts in it"""
        rc, lines = api({"cmd": "env", "lang": "en"})
        self.assertEqual((rc, russian_in(lines, allowed=[str(Path.home()), str(ROOT)])), (0, []))
        with tempfile.TemporaryDirectory() as d:
            ru = "Это не файл игры Nintendo DS"
            for lang, want in (("en", "This is not a Nintendo DS game file"), ("ru", ru), (None, ru)):
                req = {"cmd": "describe", "nds": str(B / "ctw.py"), "out": str(Path(d) / "папка")}
                rc, lines = api(dict(req, lang=lang) if lang else req)
                self.assertEqual(rc, 0)
                self.assertTrue(lines[-1]["data"]["rom"]["text"].startswith(want), lines[-1])
                if lang == "en":
                    self.assertEqual(russian_in(lines, allowed=[d]), [])
            for lang, want in (("en", "Game file (.nds) not found."), (None, "Файл игры (.nds) не найден.")):
                req = {"cmd": "build", "nds": str(Path(d) / "нет.nds"), "out": str(Path(d) / "o")}
                rc, lines = api(dict(req, lang=lang) if lang else req)
                self.assertEqual((rc, lines[-1]["t"]), (1, "error"))
                if build.resources()["makerom"].is_file() and build.resources()["elf"].is_file():
                    self.assertTrue(lines[-1]["text"].startswith(want), lines[-1])
                both = lines[-1].pop("texts")                     # both languages: the window may switch later
                self.assertEqual(both[lang or "ru"], lines[-1]["text"])
                self.assertEqual((bool(CYR.search(both["ru"])), russian_in(both["en"], allowed=[d, str(ROOT)])),
                                 (True, []))
                if lang == "en":
                    self.assertEqual(russian_in(lines, allowed=[d, str(ROOT)]), [])

    def test_cli(self):
        cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(B / "ctw.py")]
        r = subprocess.run(cmd + ["build", "--nds", "/no.nds", "--out", "/tmp/x", "--lang", "en"],
                           capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertIn("FAILED: ", r.stdout)
        self.assertFalse(CYR.search(r.stdout), r.stdout)
        r = subprocess.run(cmd + ["build", "--nds", "/no.nds", "--out", "/tmp/x", "--lang", "de"],
                           capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual((r.returncode, r.stdout.strip()), (1, "FAILED: --lang takes ru or en"))
        r = subprocess.run(cmd + ["stations", "--iso", "/no.iso", "--lang", "en"], capture_output=True,
                           encoding="utf-8", timeout=60)
        self.assertIn("iso: PSP version file (.iso) not found.", r.stdout)
        r = subprocess.run(cmd + ["stations", "--lang", "de"], capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual((r.returncode, r.stdout.strip()), (1, "FAILED: --lang takes ru or en"))


class Server(unittest.TestCase):
    """the page's server: "lang" in every call, the kept choice, the pickers' titles"""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.real = server.SETTINGS
        server.SETTINGS = Path(self.dir.name) / "cfg" / "settings.json"

    def tearDown(self):
        server.SETTINGS = self.real
        self.dir.cleanup()

    def test_calls(self):
        first = server.api("init", {})                                    # nothing kept: the page takes the system's
        self.assertEqual((first["lang"], first["system_lang"]), (None, i18n.system_lang()))
        self.assertEqual(server.api("set_lang", {"lang": "de"}), {"ok": False})
        self.assertEqual(server.api("set_lang", {"lang": "en"})["ok"], True)
        self.assertEqual((server.api("init", {})["lang"], server.console_lang()), ("en", "en"))
        self.assertEqual(russian_in(server.api("init", {"lang": "en"}), allowed=[str(Path.home()), self.dir.name]), [])
        self.assertEqual(russian_in(server.api("describe", {"nds": str(B / "ctw.py"), "iso": str(B / "ctw.py"),
                                                            "dsp": str(B / "ctw.py"), "lang": "en"})), [])
        self.assertTrue(CYR.search(server.api("describe", {"nds": str(B / "ctw.py")})["rom"]["text"]))
        # "start" keeps the page's fields and must not lose the language
        server.save_settings({"nds": "/a.nds", "lang": "en"})
        real = server.threading.Thread
        server.threading.Thread = lambda **k: type("T", (), {"start": lambda self: None})()
        try:
            self.assertEqual(server.api("start", {"nds": "/b.nds", "out": "/o", "lang": "ru"}), {"ok": True})
            self.assertEqual(server.api("start", {"nds": "/b.nds", "out": "/o", "lang": "en"}),
                             {"ok": False, "error": "A build is already running."})
        finally:
            server.threading.Thread = real
            server.S.running = False
        kept = server.load_settings()
        self.assertEqual((kept["nds"], kept["lang"], server.S.lang), ("/b.nds", "en", "ru"))

    def test_status_in_the_asking_language(self):
        """a finished build's notes and error are said again in the language of each status request"""
        r = {"cia": "/x/a.cia", "txt": "/x/a.txt", "bytes": 1, "stations": [], "tag": "t", "test": True,
             "dsp_inside": True, "notes": build.result_notes({"test": True}, "ru")}
        S = server.S
        old = (S.result, S.error)
        try:
            S.result, S.error = r, None
            en, ru = server.api("status", {"lang": "en"}), server.api("status", {})
            self.assertEqual((russian_in(en), ru["result"]["notes"]), ([], r["notes"]))
            self.assertEqual(len(en["result"]["notes"]), 4)
            S.result, S.error = None, build.BuildError("Сборка остановлена.")
            self.assertEqual((server.api("status", {"lang": "en"})["error"], server.api("status", {})["error"]),
                             ("Build stopped.", "Сборка остановлена."))
            # a size inside an error is not rendered when the error is made: it follows the asking language too
            S.error = build.BuildError("Сборка получается больше 4 ГБ ({size}) - такой файл не поместится на "
                                       "SD-карту консоли. Уберите часть станций.", size=build._mbT(5000 << 20))
            en, ru = server.api("status", {"lang": "en"})["error"], server.api("status", {})["error"]
            self.assertEqual((russian_in(en), "(5000 MB)" in en, "(5000 МБ)" in ru), ([], True, True))
            src = (B / "ctwbuild" / "build.py").read_text(encoding="utf-8")
            for call in re.findall(r"raise BuildError\((?:[^()]|\([^()]*\))*\)", src):
                self.assertNotIn("_mb(", call)                    # _mb is a finished text: log lines only
        finally:
            S.result, S.error = old

    def test_worker_error(self):
        S = server.S
        old = (S.log, S.error, S.lang, S.running)
        try:
            for lang, head in (("en", "ERROR: Game file (.nds) not found."), ("ru", "ОШИБКА: Файл игры (.nds) не найден.")):
                S.log, S.error, S.lang, S.cancel = [], None, lang, False
                with tempfile.TemporaryDirectory() as d:
                    server.worker({"nds": str(Path(d) / "no.nds"), "out": str(Path(d) / "o"), "lang": lang})
                if all(Path(build.resources()[k]).is_file() for k in ("elf", "makerom", "bannertool")):
                    self.assertTrue(S.log[-1].startswith(head), S.log)
                self.assertEqual(bool(CYR.search(S.log[-1])), lang == "ru")
                self.assertEqual(bool(CYR.search(server.api("status", {"lang": "en"})["error"])), False)
        finally:
            S.log, S.error, S.lang, S.running = old

    def test_pickers(self):
        which = lambda name: "/usr/bin/" + name                          # noqa: E731
        for platform in ("darwin", "win32", "linux"):
            for kind in server.PICK:
                en = server.pick_command(kind, platform, which, lang="en")
                self.assertEqual(russian_in(en), [], (platform, kind))
                self.assertEqual(server.pick_command(kind, platform, which, lang="ru"),
                                 server.pick_command(kind, platform, which))
                self.assertTrue(russian_in(server.pick_command(kind, platform, which)), (platform, kind))
        self.assertIn("All files (*.*)", server.powershell_script("nds", "en"))

    def test_selftest_both(self):
        import contextlib
        for lang, want in (("en", "en: 'This is not a Nintendo DS game file"), ("ru", "ru: 'Это не файл игры"),
                           (None, "no lang: ru: 'Это не файл игры")):
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                rc = server.selftest(lang)
            self.assertEqual(rc, 0, said.getvalue())
            self.assertIn(want, said.getvalue())


class Page(unittest.TestCase):
    """app/page.html: every text is in its TEXT table, in both languages"""

    def setUp(self):
        self.page = (B / "app" / "page.html").read_text(encoding="utf-8")
        a = self.page.index("const TEXT = {")
        self.block = self.page[a:self.page.index("\n};", a)]
        text = r'"((?:[^"\\]|\\.)*)"'
        self.table = {k: (ru, en) for k, ru, en in
                      re.findall(r"^\s*(\w+): \[" + text + r",\s*" + text + r"\],$", self.block, re.M)}

    def test_table(self):
        self.assertEqual(len(self.table), len(re.findall(r"^  \w+: \[", self.block, re.M)))   # each entry was read
        self.assertGreater(len(self.table), 60)
        for key, (ru, en) in self.table.items():
            self.assertTrue(CYR.search(ru) or key in ("mb",), key)
            self.assertTrue(en.strip() and not CYR.search(en), key)
            self.assertEqual(sorted(set(re.findall(r"\{(\w+)\}", ru))), sorted(set(re.findall(r"\{(\w+)\}", en))), key)
            self.assertNotRegex(ru + " " + en, r"(?i)\b(we|our|ours|us|мы|нам|нас|наш\w*)\b")

    def test_no_text_outside_the_table(self):
        rest = self.page.replace(self.block, "")
        self.assertFalse(CYR.search(rest), CYR.search(rest) and rest[CYR.search(rest).start() - 60:][:140])

    def test_keys(self):
        used = set(re.findall(r'data-(?:t|ph)="(\w+)"', self.page)) | set(re.findall(r'\bt\("(\w+)"', self.page))
        self.assertEqual(sorted(used - set(self.table)), [])              # a key asked for is in the table
        rest = self.page.replace(self.block, "")                          # (keys chosen by a condition: by name)
        self.assertEqual(sorted(k for k in self.table if f'"{k}"' not in rest), [])   # and no dead entry
        for need in ('id="lang-ru"', 'id="lang-en"', 'call("set_lang", {lang})', "Object.assign({lang}, data || {})",
                     "navigator.language", "const first = r.lang || r.system_lang;",
                     'if (first === "ru" || first === "en") lang = first;', "await describe();\n  poll();"):
            self.assertIn(need, self.page)


if __name__ == "__main__":
    unittest.main()
