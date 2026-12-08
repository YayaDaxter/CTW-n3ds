"""The builder on Windows and Linux as well as macOS: what differs between the systems is in pure functions that
take the system as an argument, so every branch is tested here on whatever system the tests run on (nothing is
patched in sys or os).

    exe() and the tools' names, UTF-8 / LF text files, the tools run inside their work folder (cia.py's relative
    names), the machine names, the default result folder, the window's settings folder / file pickers / "show
    the file" per system (app/server.py), the builder as a program (its own window, ending when the window is
    closed, one copy, the log file), the launchers, `ctw.py bundle --platform --public` (nothing private in it,
    the win / linux layout: launcher + README.txt + files/), `ctw.py selfcheck`.

    python3 -I builder/tests/test_portable.py

Needs no ROM.  The tests that start makerom / bannertool / dspenc skip without them (and without the port's ELF);
everything is written into temporary folders."""
import contextlib
import hashlib
import io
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
import urllib.request
import zlib
from pathlib import Path, PureWindowsPath

ROOT = Path(__file__).resolve().parents[2]
B = ROOT / "builder"
sys.path.insert(0, str(B))
sys.path.insert(0, str(B / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))                # test_builder's helpers, also under -I
import ctwbuild                                                         # noqa: E402
from ctwbuild import api, audio, banner, build, bundle, cia, exe, selfcheck   # noqa: E402
import server                                                           # noqa: E402

RES = build.resources()
HAVE_CTR = all(Path(RES[t]).is_file() for t in ("makerom", "bannertool"))
ELF = ROOT / "game" / "port3ds" / "ctw-port.elf"


class Exe(unittest.TestCase):
    def test_names(self):
        self.assertEqual(exe("makerom", "nt"), "makerom.exe")
        self.assertEqual(exe("makerom", "posix"), "makerom")
        self.assertEqual(exe("ffmpeg.exe", "nt"), "ffmpeg.exe")           # never twice
        self.assertEqual(exe("FFMPEG.EXE", "nt"), "FFMPEG.EXE")
        self.assertEqual(exe("dspenc"), "dspenc.exe" if os.name == "nt" else "dspenc")

    def test_resources_use_it(self):
        for t in ("makerom", "bannertool", "ffmpeg", "dspenc"):
            self.assertEqual(Path(RES[t]).name, exe(t))
        self.assertEqual(Path(RES["makerom"]).parent, Path(RES["ctr"]))
        for src, _need in bundle.TOOLS.values():
            self.assertEqual(Path(src).name, exe(Path(src).stem))

    def test_no_window(self):
        kw = ctwbuild.no_window()
        self.assertEqual(kw, {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {})


class Text(unittest.TestCase):
    """files the game or a tool parses: UTF-8 bytes with LF, whatever the system's encoding and line ends"""

    def test_bytes(self):
        self.assertEqual(ctwbuild.text_bytes("36 MASSIVE B\n37 Радио\n"),
                         b"36 MASSIVE B\n37 \xd0\xa0\xd0\xb0\xd0\xb4\xd0\xb8\xd0\xbe\n")
        self.assertEqual(ctwbuild.text_bytes("a\r\nb\n"), b"a\nb\n")

    def test_written_as_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "stations.txt"
            jobs = [audio.Job(37, "x", 22050, True, station="K109 Ё"), audio.Job(36, "y", 22050, True, station="B")]
            ctwbuild.write_text_lf(p, audio.stations_txt(jobs))
            self.assertEqual(p.read_bytes(), "36 B\n37 K109 Ё\n".encode("utf-8"))
            self.assertNotIn(b"\r", p.read_bytes())

    def test_sources_name_the_encoding(self):
        """no read_text / write_text / text open() in the builder without encoding=: the default is the system's"""
        import re
        bad = []
        for f in [B / "ctw.py", B / "app" / "server.py"] + sorted((B / "ctwbuild").glob("*.py")):
            src = f.read_text(encoding="utf-8")
            for m in re.finditer(r"\.(read_text|write_text)\(|(?<![\w.])open\(", src):
                depth, i = 1, m.end()
                while depth and i < len(src):                 # the call's own argument list
                    depth += {"(": 1, ")": -1}.get(src[i], 0)
                    i += 1
                args = src[m.end():i]
                binary = m.group(1) is None and re.search(r"[\"'][rwa]\+?b[\"']", args)
                if "encoding=" not in args and not binary:
                    bad.append(f"{f.name}:{src.count(chr(10), 0, m.start()) + 1}")
        self.assertEqual(bad, [])

    def test_build_writes_them_so(self):
        src = (B / "ctwbuild" / "build.py").read_text(encoding="utf-8")
        for name in ('"stations.txt"', "PRODUCT_TXT", '"clean.txt"'):
            line = next(ln for ln in src.splitlines() if name in ln and ("write" in ln))
            self.assertIn("write_text_lf(", line, name)


class RelativeNames(unittest.TestCase):
    """makerom / bannertool get names relative to their work folder (a folder name outside the Windows code page)"""

    def test_rel(self):
        with tempfile.TemporaryDirectory() as d:
            work, romfs = Path(d).resolve() / "out папка" / "work" / "cia", Path(d).resolve() / "out папка" / "work" / "romfs"
            work.mkdir(parents=True)
            romfs.mkdir()
            self.assertEqual(cia._rel(romfs, work), "../romfs")
            self.assertTrue(cia._rel(romfs, work).isascii())

    def test_sources(self):
        src = (B / "ctwbuild" / "cia.py").read_text(encoding="utf-8")
        self.assertIn("f\"-DAPP_ROMFS={_rel(romfs, work)}\"", src)
        self.assertIn("cwd=work", src)
        self.assertNotIn("text=True", src)
        for f in ("banner.py", "audio.py", "cia.py"):
            s = (B / "ctwbuild" / f).read_text(encoding="utf-8")
            self.assertIn("no_window()", s, f)
            self.assertIn('errors="replace"', s, f)

    @unittest.skipUnless(HAVE_CTR, "needs makerom and bannertool")
    def test_bannertool_in_an_awkward_folder(self):
        with tempfile.TemporaryDirectory() as d:
            work = Path(d) / "папка с пробелом"
            work.mkdir()
            data = banner.template(RES["bannertool"], work)          # raises unless the template's SHA-256 is right
            self.assertEqual(hashlib.sha256(data[:banner.TEMPLATE_HEAD]).hexdigest(), banner.TEMPLATE_SHA256)

    @unittest.skipUnless(HAVE_CTR and ELF.is_file(), "needs makerom, bannertool and the port's ELF")
    def test_pack_in_an_awkward_folder(self):
        """cia.pack with the ELF, the RSF and the romfs all reached through a folder with a space and Cyrillic"""
        with tempfile.TemporaryDirectory() as d:
            report = []
            work = Path(d) / selfcheck.WORK_NAME
            work.mkdir()
            self.assertTrue(selfcheck.check_smdh(RES, work, lambda s, t: report.append((s, t))))
            selfcheck.check_cia(dict(RES, elf=ELF), work, lambda s, t: report.append((s, t)))
            self.assertEqual([s for s, _ in report], ["ok", "ok"], report)
            self.assertEqual(sorted(p.name for p in work.iterdir() if p.suffix in (".elf", ".rsf")), [])   # links gone


class Machine(unittest.TestCase):
    def test_names(self):
        for given, want in (("arm64", "arm64"), ("aarch64", "arm64"), ("ARM64", "arm64"), ("AMD64", "x86_64"),
                            ("x86_64", "x86_64"), ("riscv64", "riscv64")):
            self.assertEqual(api.machine(given), want)
        self.assertTrue(api.machine())

    def test_mach_o_only_on_mac(self):
        src = (B / "ctwbuild" / "api.py").read_text(encoding="utf-8")
        self.assertIn('mac = sys.platform == "darwin"', src)
        self.assertIn("macho_archs(res[\"ffmpeg\"]) if mac else []", src)

    def test_default_out(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            self.assertEqual(Path(build.default_out(home)), home / "CTW-port")              # no Desktop
            (home / "Desktop").mkdir()
            self.assertEqual(Path(build.default_out(home)), home / "Desktop" / "CTW-port")


def which_none(_name):
    return None


def which_only(*have):
    return lambda name: f"/usr/bin/{name}" if name in have else None


class Window(unittest.TestCase):
    """app/server.py per system"""

    def test_settings_path(self):
        home = Path("/home/u")
        self.assertEqual(server.settings_path("darwin", {}, home),
                         home / "Library" / "Application Support" / "CTW Builder" / "settings.json")
        self.assertEqual(server.settings_path("linux", {}, home), home / ".config" / "ctw-builder" / "settings.json")
        self.assertEqual(server.settings_path("linux", {"XDG_CONFIG_HOME": "/x/cfg"}, home),
                         Path("/x/cfg") / "ctw-builder" / "settings.json")
        w = server.settings_path("win32", {"APPDATA": "C:\\Users\\u\\AppData\\Roaming"}, home)
        self.assertEqual((w.parent.name, w.name), ("CTW Builder", "settings.json"))
        self.assertIn("Roaming", str(w))
        w = server.settings_path("win32", {}, home)                       # no APPDATA: still under the home
        self.assertEqual(w, home / "AppData" / "Roaming" / "CTW Builder" / "settings.json")
        self.assertEqual(server.SETTINGS, server.settings_path())

    def test_pick_mac(self):
        cmd = server.pick_command("nds", "darwin", which_none)
        self.assertEqual(cmd[:3], ["/usr/bin/osascript", "-e", "tell me to activate"])
        self.assertTrue(cmd[-1].startswith("POSIX path of (choose file with prompt "))
        self.assertTrue(server.pick_command("out", "darwin", which_none)[-1].startswith(
            "POSIX path of (choose folder with prompt "))

    def test_pick_windows(self):
        self.assertIsNone(server.pick_command("nds", "win32", which_none))
        cmd = server.pick_command("nds", "win32", which_only("powershell"))
        self.assertEqual(cmd[:4], ["/usr/bin/powershell", "-NoProfile", "-STA", "-Command"])
        script = cmd[-1]
        self.assertIn("System.Windows.Forms.OpenFileDialog", script)
        self.assertIn("*.nds;*.zip", script)
        self.assertIn("UTF8Encoding", script)                             # the path comes back as UTF-8
        self.assertNotIn('"', script)                                     # one argument, no quoting trouble
        self.assertNotIn("\n", script)
        for kind in ("mod", "out"):
            s = server.pick_command(kind, "win32", which_only("powershell"))[-1]
            self.assertIn("System.Windows.Forms.FolderBrowserDialog", s)
            self.assertIn("SelectedPath", s)
            self.assertNotIn('"', s)
        self.assertEqual(server._ps_quote("it's"), "'it''s'")
        self.assertEqual(server.pick_command("iso", "win32", which_only("pwsh"))[0], "/usr/bin/pwsh")

    def test_pick_linux(self):
        z = server.pick_command("iso", "linux", which_only("zenity", "kdialog"))       # zenity first
        self.assertEqual(z[:2], ["/usr/bin/zenity", "--file-selection"])
        self.assertIn("--file-filter=*.iso *.ISO *.cso *.CSO", z)
        self.assertNotIn("--directory", z)
        self.assertIn("--directory", server.pick_command("mod", "linux", which_only("zenity")))
        k = server.pick_command("dsp", "linux", which_only("kdialog"))
        self.assertEqual(k[0], "/usr/bin/kdialog")
        self.assertIn("--getopenfilename", k)
        self.assertIn("--getexistingdirectory", server.pick_command("out", "linux", which_only("kdialog")))
        self.assertIsNone(server.pick_command("nds", "linux", which_none))             # the page's field then
        self.assertFalse(server.has_picker("linux", which_none))
        self.assertTrue(server.has_picker("linux", which_only("kdialog")))
        self.assertIsNone(server.pick_command("nonsense", "linux", which_only("zenity")))

    def test_reveal(self):
        self.assertEqual(server.reveal_command("/a/b c/x.cia", "darwin"), ["/usr/bin/open", "-R", "/a/b c/x.cia"])
        w = server.reveal_command("C:\\a b\\x.cia", "win32")
        self.assertEqual(w, ["explorer", "/select,", "C:\\a b\\x.cia"])
        self.assertEqual(subprocess.list2cmdline(w), 'explorer /select, "C:\\a b\\x.cia"')
        self.assertEqual(server.reveal_command("/a/b c/x.cia", "linux", which_only("xdg-open")),
                         ["/usr/bin/xdg-open", str(Path("/a/b c"))])
        self.assertIsNone(server.reveal_command("/a/x.cia", "linux", which_none))

    def test_clean_path(self):
        self.assertEqual(server.clean_path("/a/b/\n", folder=True), "/a/b")
        self.assertEqual(server.clean_path("/a/b.nds\n"), "/a/b.nds")
        self.assertEqual(server.clean_path('"C:\\Игры\\ctw.nds"\r\n'), "C:\\Игры\\ctw.nds")
        self.assertEqual(server.clean_path("C:\\out\\", folder=True), "C:\\out")
        self.assertEqual(server.clean_path("D:\\", folder=True), "D:\\")                # a drive stays a drive
        self.assertEqual(server.clean_path("/", folder=True), "/")
        self.assertEqual(server.clean_path(None), "")

    def test_no_picker_answer(self):
        """without a picker the page gets "manual" and a Russian text: it then shows its paste hint"""
        real = server.pick_command
        server.pick_command = lambda kind, platform=None, which=None, lang="ru": None
        try:
            r, en = server.pick("nds"), server.pick("nds", "en")
        finally:
            server.pick_command = real
        self.assertEqual((r["path"], r["manual"]), (None, True))
        self.assertIn("Вставьте", r["error"])
        self.assertIn("Paste the full path", en["error"])
        self.assertEqual(server.pick("nonsense"), {"path": None})

    def test_page(self):
        page = (B / "app" / "page.html").read_text(encoding="utf-8")
        for need in ('id="paste-note"', "function manualPaths", "r.manual", "r.pickers === false", "reveal_win32",
                     'id="nds"', 'id="out"'):
            self.assertIn(need, page)
        for f in ("nds", "iso", "mod", "dsp", "out"):                    # each a text field a path can be pasted into
            self.assertIn(f'<input type="text" id="{f}"', page)
        self.assertNotIn("CTW Builder.command", page)                    # the launcher's name comes from init
        self.assertIn('id="rom-hint"', page)                             # which dumps are taken: from describe
        self.assertIn("r.encrypted_ok === false", page)
        self.assertNotIn("Подойдёт и «обычный»", page[:page.index("<script")])

    def test_mod_stations_in_the_window(self):
        """init names the embedded stations and the mod's page; the link opens through the builder in a window
        without tabs (that one address only)"""
        from test_builder import fake_pack
        r = server.api("init", {})
        self.assertEqual((r["embedded_stations"], r["mod_page"], r["app_window"]), ([], audio.MOD_PAGE, False))
        real, opened = build.resources, []
        real_open = server.webbrowser.open
        with tempfile.TemporaryDirectory() as d:
            fake_pack(Path(d) / "stations")
            build.resources = lambda: dict(real(), stations=Path(d) / "stations")
            server.webbrowser.open = lambda url: opened.append(url) or True
            try:
                self.assertEqual(server.api("init", {})["embedded_stations"], [36, 37, 38, 39, 40, 41, 42])
                got = server.api("describe", {})
                self.assertEqual([s["slot"] for s in got["stations"] if s["available"] and s["embedded"]],
                                 [36, 37, 38, 39, 40, 41, 42])
                self.assertEqual(server.api("open_mod_page", {"url": "https://example.org/"}), {"ok": True})
            finally:
                build.resources, server.webbrowser.open = real, real_open
        self.assertEqual(opened, [audio.MOD_PAGE])                        # never an address the page names
        page = (B / "app" / "page.html").read_text(encoding="utf-8")
        for need in ('id="mod-hint"', 'id="mod-note"', 'id="mod-more"', "function modTexts", "if (!appWindow) return;",
                     "нужна папка мода", "очень длинные (по умолчанию выключены)"):
            self.assertIn(need, page)
        self.assertNotIn("В сборщик мод не входит", page)                 # said by modTexts, only when it is true

    def test_no_tkinter_no_mac_only_calls(self):
        src = (B / "app" / "server.py").read_text(encoding="utf-8")
        self.assertNotIn("import tkinter", src)
        self.assertIn("webbrowser.open(url)", src)
        self.assertEqual(src.count('"/usr/bin/open"'), 1)                # reveal_command's macOS branch only


PAGE_JS = r"""
// page.html's script against canned answers of the server's api (argv: page.html, answers.json); prints the ticks
const fs = require("fs");
const html = fs.readFileSync(process.argv[2], "utf8"), canned = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
const els = {}, sent = [];
const el = id => els[id] || (els[id] = {id, value: "", textContent: "", style: {}, checked: false, dataset: {},
  placeholder: "", set innerHTML(v) { this._html = v; }, get innerHTML() { return this._html || ""; },
  querySelectorAll: () => [], replaceChildren() {}, scrollIntoView() {}, focus() {}});
global.document = {getElementById: el, querySelectorAll: () => [], addEventListener() {}, hidden: false,
                   documentElement: {}, createElement: () => el("x")};
global.addEventListener = () => {};
Object.defineProperty(global, "navigator", {value: {language: canned.browser, sendBeacon() {}}, configurable: true});
global.alert = m => { throw new Error("alert " + m); };
global.setInterval = () => 1;
global.window = {open() {}};
global.fetch = async (p, o) => {
  const name = p.split("/").pop(), body = JSON.parse(o.body);
  sent.push([name, body]);
  return {json: async () => canned[name] || {ok: true}};
};
let s = html.slice(html.indexOf("<script>") + 8, html.lastIndexOf("</script>"));
s = s.replace(/\r?\ninit\(\);\r?\n/, "\nglobalThis.__run = async () => { await init(); " +
              "const ticks = {}; for (const k of known) ticks[k.slot] = !!(k.available && chosen[k.slot]); " +
              "$('nds').value = '/a.nds'; await start(); return {ticks, lang}; };\n");
eval(s);
__run().then(r => console.log(JSON.stringify({ticks: r.ticks, lang: r.lang, start: sent.filter(x => x[0] === "start")[0][1],
                                              first: sent[0]})))
  .catch(e => { console.log("ERROR " + (e.stack || e)); process.exit(1); });
"""


class Page(unittest.TestCase):
    """page.html's own script, run in node when there is one (no browser): the first language and the kept ticks"""

    def run_page(self, settings, browser="en-US", system="ru"):
        """the page started with this settings.json content in a copy that carries the stations pack"""
        from test_builder import fake_pack
        import shutil
        node = shutil.which("node")
        if not node:
            self.skipTest("no node on this computer")
        real, real_settings, real_lang = build.resources, server.SETTINGS, server.system_lang
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            fake_pack(d / "stations")
            build.resources = lambda: dict(real(), stations=d / "stations")
            server.SETTINGS = d / "cfg" / "settings.json"
            server.system_lang = lambda: system
            try:
                if settings is not None:
                    server.save_settings(settings)
                canned = {"init": server.api("init", {}), "describe": server.api("describe", {}), "browser": browser,
                          "start": {"ok": True}, "status": {"running": False, "log": [], "next": 0}}
            finally:
                build.resources, server.SETTINGS, server.system_lang = real, real_settings, real_lang
            (d / "page.js").write_text(PAGE_JS, encoding="utf-8")
            (d / "canned.json").write_text(json.dumps(canned), encoding="utf-8")
            r = subprocess.run([node, str(d / "page.js"), str(B / "app" / "page.html"), str(d / "canned.json")],
                               capture_output=True, encoding="utf-8", errors="replace", timeout=60,
                               stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        got = json.loads(r.stdout.strip().splitlines()[-1])
        return got, sorted(int(k) for k, v in got["ticks"].items() if v)

    def test_kept_ticks(self):
        base = [36, 37, 38, 39, 40, 41, 42]
        got, on = self.run_page(None)                                     # a first start: the pack's stations ticked
        self.assertEqual(on, base)
        self.assertEqual((got["start"]["stations"], got["start"]["stations_offered"]), (base, base))
        # a ROM-only build was made before, with a copy that had no pack (older settings: no stations_offered;
        # newer: an empty one): the stations that were not offered then are ticked, as on a first start
        self.assertEqual(self.run_page({"stations": []})[1], base)
        self.assertEqual(self.run_page({"stations": [], "stations_offered": []})[1], base)
        # offered then and unticked: stays unticked; offered and ticked: stays; not offered then: the default
        self.assertEqual(self.run_page({"stations": [36], "stations_offered": [36, 37]})[1], [36, 38, 39, 40, 41, 42])
        self.assertEqual(self.run_page({"stations": [], "stations_offered": base})[1], [])

    def test_first_language(self):
        """nothing kept: the system's language, not the browser's; a kept choice wins over both"""
        self.assertEqual(self.run_page(None, browser="en-US", system="ru")[0]["lang"], "ru")
        self.assertEqual(self.run_page(None, browser="ru-RU", system="en")[0]["lang"], "en")
        self.assertEqual(self.run_page({"lang": "en"}, browser="ru-RU", system="ru")[0]["lang"], "en")
        got = self.run_page(None, browser="en-US", system="ru")[0]
        self.assertEqual((got["first"][0], got["start"]["lang"]), ("init", "ru"))


class Sources(unittest.TestCase):
    def test_no_warning_when_compiled(self):
        """every .py of the builder and tools compiles with warnings as errors (an invalid escape such as a
        backslash path in a non-raw string is a SyntaxWarning in 3.12 and will be an error later)"""
        import warnings
        files = sorted([p for p in B.rglob("*.py") if "__pycache__" not in p.parts]
                       + list((ROOT / "tools").glob("*.py")))
        self.assertGreater(len(files), 30)
        for p in files:
            with self.subTest(file=str(p.relative_to(ROOT))), warnings.catch_warnings():
                warnings.simplefilter("error")
                compile(p.read_bytes(), str(p), "exec")


class Program(unittest.TestCase):
    """app/server.py as a program: a window of its own, the end when it is closed, one copy, the log"""

    def setUp(self):
        self.saved = {k: getattr(server.S, k) for k in ("quit", "closed_at", "running", "watched", "last_seen",
                                                        "cancel")}

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(server.S, k, v)

    def test_app_window_windows(self):
        pf, pf86, local = "C:\\Program Files", "C:\\Program Files (x86)", "C:\\Users\\u\\AppData\\Local"
        env = {"ProgramFiles": pf, "ProgramFiles(x86)": pf86, "LocalAppData": local}
        edge = pf86 + "\\Microsoft\\Edge\\Application\\msedge.exe"
        chrome = pf + "\\Google\\Chrome\\Application\\chrome.exe"
        chrome_user = local + "\\Google\\Chrome\\Application\\chrome.exe"
        url, prof = "http://127.0.0.1:5/tok/", "C:\\Users\\u\\AppData\\Roaming\\CTW Builder\\window"

        def cmd(have, e=env):
            return server.app_window_command(url, prof, "win32", which_none, e, lambda p: p in have)

        self.assertEqual(cmd({edge, chrome}), [edge, "--app=" + url, "--user-data-dir=" + prof, "--no-first-run",
                                               "--no-default-browser-check", "--window-size=1000,900"])
        self.assertEqual(cmd({chrome, chrome_user})[0], chrome)           # Edge first, then Chrome, system-wide first
        self.assertEqual(cmd({chrome_user})[0], chrome_user)
        self.assertIsNone(cmd(set()))                                     # no such browser: the default browser's tab
        self.assertIsNone(cmd({edge}, {}))                                # no folder names in the environment
        self.assertEqual(cmd({edge}, {"PROGRAMFILES(X86)": pf86 + "\\"})[0], edge)   # Windows' spelling of the names
        line = subprocess.list2cmdline(cmd({edge}))                       # what CreateProcess gets
        self.assertIn('"--user-data-dir=' + prof + '"', line)

    def test_app_window_linux_and_mac(self):
        url = "http://127.0.0.1:5/tok/"
        c = server.app_window_command(url, "/home/u/.config/ctw-builder/window", "linux",
                                      which_only("chromium", "microsoft-edge"), {}, lambda p: False)
        self.assertEqual(c[:3], ["/usr/bin/chromium", "--app=" + url,
                                 "--user-data-dir=/home/u/.config/ctw-builder/window"])
        c = server.app_window_command(url, "/p", "linux", which_only("brave-browser", "google-chrome"), {})
        self.assertEqual(c[0], "/usr/bin/google-chrome")                  # the list's order
        self.assertIsNone(server.app_window_command(url, "/p", "linux", which_only("firefox"), {}))
        self.assertIsNone(server.app_window_command(url, "/p", "darwin", which_only("google-chrome"), {}))

    def test_start_app_window(self):
        py = [sys.executable, "-I", "-c"]
        self.assertEqual(server.start_app_window(None), (None, False))
        self.assertEqual(server.start_app_window([str(Path(tempfile.gettempdir()) / "no-such-browser-here")]),
                         (None, False))
        self.assertEqual(server.start_app_window(py + ["raise SystemExit(3)"], wait=20), (None, False))
        self.assertEqual(server.start_app_window(py + ["pass"], wait=20), (None, True))    # handed to a running one
        p, opened = server.start_app_window(py + ["import time; time.sleep(30)"], wait=0.3)
        try:
            self.assertTrue(opened)
            self.assertIsNone(p.poll())                                   # still there: this is the window
            server.S.watched = True
            t = threading.Thread(target=server.watch_window, args=(p,), daemon=True)
            t.start()
            p.terminate()                                                 # "the window is closed"
            t.join(20)
            self.assertFalse(t.is_alive())
            self.assertFalse(server.S.watched)
            self.assertIsNotNone(server.S.closed_at)
            self.assertEqual(server.should_quit(server.S.closed_at + server.BYE_QUIT + 1, server.S), "closed")
        finally:
            if p.poll() is None:
                p.kill()
            p.wait()
        # a process that ended without the page ever being fetched was no window: a tab instead, no "closed"
        tabs, said = [], io.StringIO()
        done = subprocess.Popen(py + ["pass"])
        real_lang, server.console_lang = server.console_lang, lambda: "ru"
        try:
            for seen, want in ((False, ["http://x/"]), (True, ["http://x/"])):
                server.S.closed_at, server.S.watched, server.S.page_seen = None, True, seen
                with contextlib.redirect_stdout(said):                    # (console_lang: pinned to "ru" here)
                    server.watch_window(done, "http://x/", open_tab=lambda u: tabs.append(u) or True)
                self.assertEqual((tabs, server.S.watched, server.S.closed_at is None), (want, False, not seen))
        finally:
            done.wait()
            server.console_lang = real_lang
            server.S.closed_at, server.S.page_seen = None, False
        self.assertIn("вкладка", said.getvalue())
        src = (B / "app" / "server.py").read_text(encoding="utf-8")
        self.assertIn("target=watch_window, args=(proc, url)", src)

    def test_came_back(self):
        """the wait for a stopped build over: "closed" stands only if nobody asked meanwhile"""
        class St:
            quit, closed_at = False, 1010.0

        st = St()
        self.assertFalse(server.came_back("closed", st))
        st.closed_at = None                                               # a second start opened a window again
        self.assertTrue(server.came_back("closed", st))
        self.assertFalse(server.came_back("quit", st))
        st.quit = True
        self.assertFalse(server.came_back("closed", st))
        src = (B / "app" / "server.py").read_text(encoding="utf-8")
        loop = src[src.index("if not stop_build(STOP_WAIT):"):src.index('if why != "quit":')]
        self.assertIn("if not came_back(why, S):", loop)

    def test_should_quit(self):
        class St:
            quit, closed_at, running, watched, last_seen = False, None, False, False, 1000.0

        q, st = server.should_quit, St()
        self.assertEqual((server.IDLE_QUIT, server.BYE_QUIT), (90, 5))
        self.assertIsNone(q(1000.0 + server.IDLE_QUIT, st))
        self.assertEqual(q(1001.0 + server.IDLE_QUIT, st), "idle")        # the page is silent for too long
        st.running = True
        self.assertIsNone(q(99999.0, st))                                 # ... but never during a build
        st.running, st.watched = False, True
        self.assertIsNone(q(99999.0, st))                                 # ... nor while the window's process is watched
        st.watched, st.closed_at = False, 1010.0                          # "bye" / the window's process ended
        self.assertIsNone(q(1010.0 + server.BYE_QUIT, st))
        self.assertEqual(q(1010.5 + server.BYE_QUIT, st), "closed")
        st.running = True
        self.assertEqual(q(1010.5 + server.BYE_QUIT, st), "closed")       # also during a build (it is stopped then)
        st.closed_at = None                                               # a request came after "bye": a reload
        self.assertIsNone(q(1010.5 + server.BYE_QUIT, st))
        st.quit = True
        self.assertEqual(q(0.0, st), "quit")

    def test_bye(self):
        server.S.closed_at = None
        self.assertEqual(server.api("bye", {}), {"ok": True})
        self.assertIsNotNone(server.S.closed_at)
        httpd, url = server.serve()
        try:
            def post(name):
                req = urllib.request.Request(url + "api/" + name, data=b"{}")
                with server.LOCAL.open(req, timeout=30) as r:
                    return json.loads(r.read().decode("utf-8"))
            server.S.closed_at = None
            self.assertEqual(post("bye"), {"ok": True})                   # what the page's sendBeacon does
            self.assertIsNotNone(server.S.closed_at)
            post("status")                                                # the page asks again (a reload): not closed
            self.assertIsNone(server.S.closed_at)
            post("bye")
            server.S.page_seen = False
            with server.LOCAL.open(url, timeout=30) as r:                 # the page is fetched again
                r.read()
            self.assertIsNone(server.S.closed_at)
            self.assertTrue(server.S.page_seen)
        finally:
            httpd.shutdown()
            httpd.server_close()
        page = (B / "app" / "page.html").read_text(encoding="utf-8")
        self.assertIn('addEventListener("pagehide", () => navigator.sendBeacon(API + "bye", "{}"))', page)
        self.assertNotIn("не закрывайте", page.lower())

    def test_stop_build(self):
        """closing the window during a build stops it like the "stop" button and waits for its end"""
        self.assertTrue(server.stop_build())                              # nothing runs
        server.S.cancel, server.S.running = False, True

        def fake_build():                                                 # build.run: ends at its next step
            while not server.S.cancel:
                time.sleep(0.05)
            server.S.running = False
        threading.Thread(target=fake_build, daemon=True).start()
        self.assertTrue(server.stop_build(wait=20))
        self.assertTrue(server.S.cancel)
        self.assertFalse(server.S.running)
        server.S.running = True                                           # one that does not end in time
        self.assertFalse(server.stop_build(wait=0.3))

    def test_running_file(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "sub" / "running.json"
            self.assertIsNone(server.read_running(f))
            self.assertTrue(server.write_running(4321, f))
            info = server.read_running(f)
            self.assertEqual(info, {"port": 4321, "token": server.TOKEN, "pid": os.getpid()})
            self.assertEqual(server.running_url(info), f"http://127.0.0.1:4321/{server.TOKEN}/")
            if os.name == "posix":
                self.assertEqual(f.stat().st_mode & 0o777, 0o600)         # the token is the key to the page
            self.assertIsNone(server.find_running(f))                     # our own note is not "another copy"
            server.remove_running(f, pid=os.getpid() + 1)                 # not ours: stays
            self.assertTrue(f.is_file())
            server.remove_running(f)
            self.assertFalse(f.exists())
            for bad in ("", "[]", '{"port": "80", "token": "abcdefgh"}', '{"port": 80, "token": "a/b?c#defgh"}',
                        '{"port": 70000, "token": "abcdefgh"}', '{"port": true, "token": "abcdefgh"}'):
                f.write_text(bad, encoding="utf-8")
                self.assertIsNone(server.read_running(f), bad)
            httpd, url = server.serve()                                   # a "running copy" that answers
            port = httpd.server_address[1]
            try:
                f.write_text(json.dumps({"port": port, "token": server.TOKEN, "pid": os.getpid() + 1}),
                             encoding="utf-8")
                self.assertEqual(server.find_running(f), url)
                f.write_text(json.dumps({"port": port, "token": "x" * 22, "pid": 1}), encoding="utf-8")
                self.assertIsNone(server.find_running(f))                 # the wrong key: 403
            finally:
                httpd.shutdown()
                httpd.server_close()
            f.write_text(json.dumps({"port": port, "token": server.TOKEN, "pid": 1}), encoding="utf-8")
            self.assertIsNone(server.find_running(f, timeout=2))          # a stale note: nobody answers there

    def test_no_console(self):
        class Tty:
            def isatty(self):
                return True

        class Pipe:
            def isatty(self):
                return False

        self.assertFalse(server.no_console(True, Tty()))
        self.assertTrue(server.no_console(True, Pipe()))                  # started from a file manager
        with open(os.devnull, "w") as null:                               # Windows: NUL says isatty, has no size
            self.assertFalse(server.is_terminal(null))
            self.assertTrue(server.no_console(True, null))

            class Nul(Tty):                                               # that case on every system
                def fileno(self):
                    return null.fileno()
            self.assertTrue(server.no_console(True, Nul()))
        self.assertIn("ProxyHandler({})", (B / "app" / "server.py").read_text(encoding="utf-8"))
        self.assertNotIn("urllib.request.urlopen", (B / "app" / "server.py").read_text(encoding="utf-8"))
        self.assertFalse(server.no_console(False, Pipe()))                # a plain start keeps printing
        self.assertEqual(server.RUNNING, server.SETTINGS.parent / "running.json")
        self.assertEqual(server.LOG_FILE, server.SETTINGS.parent / "builder.log")
        self.assertEqual(server.WINDOW_PROFILE, server.SETTINGS.parent / "window")
        src = (B / "app" / "server.py").read_text(encoding="utf-8")
        self.assertIn('NO_OPEN_ENV = "CTW_BUILDER_NO_OPEN"', src)
        self.assertNotIn("Не закрывайте это окно", src)                   # there is no console to keep open

    def test_real_run(self):
        """the program for real, without a window (CTW_BUILDER_NO_OPEN): it notes itself in running.json, answers,
        a second start finds it and ends, "quit" ends it and the note is gone; the messages are in builder.log"""
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ, HOME=d, USERPROFILE=d, APPDATA=d, XDG_CONFIG_HOME=d, CTW_BUILDER_NO_OPEN="1")
            folder = server.settings_path(env=env, home=d).parent
            folder.mkdir(parents=True)                                    # the kept language: what is printed is
            (folder / "settings.json").write_text('{"lang": "ru"}', encoding="utf-8")   # Russian on any system
            cmd = [sys.executable, "-I", "-X", "utf8", str(B / "app" / "server.py"), "--window"]
            quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
            p = subprocess.Popen(cmd, **quiet)
            try:
                end = time.time() + 30
                while not (folder / "running.json").is_file() and time.time() < end and p.poll() is None:
                    time.sleep(0.1)
                info = server.read_running(folder / "running.json")
                self.assertIsNotNone(info)
                self.assertEqual(info["pid"], p.pid)
                url = server.running_url(info)

                def post(name):
                    req = urllib.request.Request(url + "api/" + name, data=b"{}")
                    with server.LOCAL.open(req, timeout=30) as r:
                        return json.loads(r.read().decode("utf-8"))
                self.assertIs(post("status")["running"], False)
                second = subprocess.run(cmd, timeout=60, **quiet)         # one copy: it ends at once
                self.assertEqual(second.returncode, 0)
                self.assertEqual(server.read_running(folder / "running.json"), info)
                self.assertIsNone(p.poll())
                self.assertEqual(post("quit"), {"ok": True})
                self.assertEqual(p.wait(timeout=30), 0)
                self.assertFalse((folder / "running.json").exists())
                log = (folder / "builder.log").read_text(encoding="utf-8").splitlines()
                self.assertEqual(len(log), 4, log)                        # started, the address, the second start, ended
                self.assertTrue(log[0].startswith("CTW Builder "))
                self.assertIn(url, log[1])
                self.assertIn("уже запущен", log[2])                      # whole lines: both starts append
                self.assertEqual(log[3], "CTW Builder завершил работу.")
            finally:
                if p.poll() is None:
                    p.kill()
                p.wait()


def ico_entries(raw):
    """[(size, bytes)] of an .ico file"""
    zero, kind, n = struct.unpack_from("<HHH", raw, 0)
    assert (zero, kind) == (0, 1)
    out = []
    for i in range(n):
        w, _h, _c, _r, _planes, _bits, size, at = struct.unpack_from("<BBBBHHII", raw, 6 + 16 * i)
        out.append((w or 256, raw[at:at + size]))
    return out


class Launchers(unittest.TestCase):
    def test_bat(self):
        raw = (B / "CTW Builder.bat").read_bytes()
        self.assertTrue(raw.isascii())                                   # cmd.exe reads it in the console code page
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))           # CR LF throughout
        text = raw.decode("ascii")
        for need in ('if exist "python\\python.exe" set "PY=python\\python.exe"', 'set "PY=py -3"', 'set "PY=python"',
                     "%PY% -I -X utf8 app\\server.py --window %*", 'pushd "%~dp0"', "(3, 9)",
                     'if exist "files\\app\\server.py" cd files'):       # at the top of a package without the .exe
            self.assertIn(need, text)
        self.assertLess(text.index("python\\python.exe"), text.index("py -3"))     # the bundled one first
        self.assertLess(text.index('cd files'), text.index('if exist "app\\server.py" goto found'))

    def test_exe_source(self):
        """ "CTW Builder.exe" is compiled by the release build; here: what its source starts, and its resources"""
        L = B / "launcher"
        src = (L / "ctw_builder_win.c").read_text(encoding="utf-8")
        for need in ("wWinMain", 'L"files"', 'L"\\\\python\\\\pythonw.exe"', 'L"\\\\app\\\\server.py"',
                     'L"\\" -I -X utf8 \\""', 'L"\\" --window"', "CreateProcessW(g_python, g_cmd, NULL, NULL, FALSE, 0, "
                     "NULL, g_files,", "MessageBoxW", "Unpack the whole archive first", "Сначала распакуйте весь архив",
                     "files\\\\CTW Builder.bat"):
            self.assertIn(need, src)
        for crt in ("#include <stdio.h>", "#include <stdlib.h>", "#include <string.h>", " printf(", "malloc"):
            self.assertNotIn(crt, src)
        rc = (L / "ctw_builder_win.rc").read_bytes()
        self.assertTrue(rc.isascii())
        for need in (b'1 ICON "ctw_builder.ico"', b'1 24 "ctw_builder.manifest"', b"VERSIONINFO",
                     b'VALUE "OriginalFilename", "CTW Builder.exe"'):
            self.assertIn(need, rc)
        self.assertIn('level="asInvoker"', (L / "ctw_builder.manifest").read_text(encoding="utf-8"))
        allow = (B / "release_allowlist.txt").read_text(encoding="utf-8")
        for f in ("builder/launcher/ctw_builder_win.c", "builder/launcher/ctw_builder_win.rc",
                  "builder/launcher/ctw_builder.manifest", "builder/launcher/make_icon.py",
                  "!builder/launcher/ctw_builder.ico"):
            self.assertRegex(allow, "(?m)^" + re.escape(f) + r"(\s|$)")
            self.assertTrue((ROOT / f.lstrip("!")).is_file(), f)

    def test_icon(self):
        """the checked-in icon is what make_icon.py draws (our own drawing), in the sizes Windows asks for"""
        sys.path.insert(0, str(B / "launcher"))
        keep, sys.dont_write_bytecode = sys.dont_write_bytecode, True     # no __pycache__ next to the sources
        try:
            import make_icon
        finally:
            sys.path.pop(0)
            sys.dont_write_bytecode = keep
        have = ico_entries((B / "launcher" / "ctw_builder.ico").read_bytes())
        self.assertEqual([s for s, _ in have], [16, 24, 32, 48, 64, 256])
        for size, data in have:
            if size < make_icon.PNG_FROM:                                 # a bitmap: header, BGRA rows, the mask
                self.assertEqual(struct.unpack_from("<IiiHH", data), (40, size, 2 * size, 1, 32))
                self.assertEqual(len(data), 40 + size * size * 4 + (size + 31) // 32 * 4 * size)
            else:
                self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
                self.assertEqual(struct.unpack_from(">II", data, 16), (size, size))
        for size in (16, 48):                                             # drawn again: the same pixels
            self.assertEqual(make_icon.entry(size), dict(have)[size], size)
        png = dict(have)[256]                                             # the PNG's pixels (not its packing)
        at, idat = 8, b""
        while at < len(png):
            n, kind = struct.unpack_from(">I4s", png, at)
            if kind == b"IDAT":
                idat += png[at + 8:at + 8 + n]
            at += 12 + n
        rows = make_icon.draw(256)
        self.assertEqual(zlib.decompress(idat), b"".join(b"\0" + bytes(v for p in row for v in p) for row in rows))
        self.assertEqual(rows[0][0][3], 0)                                # a transparent corner
        self.assertEqual(rows[128][128][3], 255)

    def test_sh(self):
        p = B / "ctw-builder.sh"
        text = p.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("#!/bin/sh\n"))
        self.assertNotIn("\r", text)
        self.assertIn("sys.version_info >= (3, 9)", text)
        self.assertIn('exec "$PY" -I -X utf8 app/server.py --window "$@"', text)
        self.assertIn("if [ -f files/app/server.py ]; then\n    cd files || exit 1\nfi\n", text)     # the package
        self.assertNotIn("read _", text)                                 # needs no terminal
        for bashism in ("[[", "function ", "source ", "$(("):
            self.assertNotIn(bashism, text)
        if os.name == "posix":
            self.assertTrue(os.access(p, os.X_OK))
            self.assertEqual(subprocess.run(["/bin/sh", "-n", str(p)]).returncode, 0)


def tree(out):
    return sorted(p.relative_to(out).as_posix() for p in Path(out).rglob("*") if p.is_file())


@unittest.skipUnless(ELF.is_file(), "needs the port's ELF (game/port3ds/ctw-port.elf)")
class Bundle(unittest.TestCase):
    def fake_tools(self, d, os_name):
        t = Path(d) / "tools"
        t.mkdir()
        for name in bundle.TOOLS:
            (t / exe(name, os_name)).write_bytes(b"stand-in " + name.encode())
        return t

    def top(self, out):
        return sorted(p.name + ("/" if p.is_dir() else "") for p in Path(out).iterdir())

    def check_readme(self, text, launcher):
        """README.txt of a win / linux folder: English first, then Russian, short lines, impersonal"""
        en, ru = text.index("HOW TO START"), text.index("КАК ЗАПУСТИТЬ")
        self.assertLess(en, ru)
        self.assertNotRegex(text[:text.index("-" * 40)].replace("(Русский текст - ниже, под чертой.)", ""),
                            "[А-Яа-яЁё]")                                 # the English half is English
        for half in (text[:ru], text[ru:]):
            self.assertIn(launcher, half)
            self.assertIn(".nds", half)
            self.assertIn("selfcheck", half)
        self.assertLessEqual(max(len(line) for line in text.splitlines()), 100)
        self.assertNotRegex(text, r"(?i)\b(we|our|ours|us|мы|нам|нас|наш\w*)\b")
        self.assertNotIn("rom_delta", text)                               # (a public folder's)

    def test_public_windows(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "pub"
            fake_exe = Path(d) / "built.exe"
            fake_exe.write_bytes(b"MZ stand-in for the compiled launcher")
            msg = bundle.make(out, tag="t", platform="win", public=True, tools_dir=self.fake_tools(d, "nt"),
                              launcher_exe=fake_exe)
            self.assertEqual(self.top(out), ["CTW Builder.exe", "README.txt", "files/"])    # a program, not a pile
            self.assertEqual((out / "CTW Builder.exe").read_bytes(), fake_exe.read_bytes())
            self.assertEqual(bundle.engine_dir(out, "win"), out / "files")
            files = tree(out / "files")
            for need in ("CTW Builder.bat", "ctw.py", "app/server.py", "app/page.html", "ctwbuild/build.py",
                         "ctwbuild/selfcheck.py", "profiles/default.json", "data/prep_recipe.json", "data/ctw.rsf",
                         "data/ctw-port.elf", "data/bundle.json", "bin/makerom.exe", "bin/bannertool.exe",
                         "bin/ffmpeg.exe", "bin/dspenc.exe"):
                self.assertIn(need, files)
            self.assertEqual("BUILDER_GUIDE.md" in files, (ROOT / "public" / "docs" / "BUILDER_GUIDE.md").is_file()
                             or (ROOT / "docs" / "BUILDER_GUIDE.md").is_file())
            self.assertNotIn("CTW Builder.command", files)
            self.assertNotIn("ctw-builder.sh", files)
            self.assertNotIn("BUILDER_RU.md", files)                      # the developer's working note: never public
            files = tree(out)
            self.assertFalse([f for f in files if "ПРОЧТИ" in f])
            self.assertEqual(bundle.private_left(out), [])
            for f in files:                                               # nothing private, by name or kind
                self.assertNotIn(Path(f).name, ("rom_delta.bin", "seed_save_100.sav"), f)
                self.assertNotIn(Path(f).suffix.lower(), (".sav", ".at3", ".nds", ".iso", ".cso", ".cia"), f)
                self.assertNotIn("stations/", f)
                self.assertNotIn("mods/", f)
                self.assertNotIn("__pycache__", f)
            info = json.loads((out / "files" / "data" / "bundle.json").read_text(encoding="utf-8"))
            self.assertEqual((info["platform"], info["public"], info["private"]), ("win", True, []))
            self.assertEqual(sorted(info["tools"]), sorted(bundle.TOOLS))
            self.assertEqual((out / "files" / "CTW Builder.bat").read_bytes(), (B / "CTW Builder.bat").read_bytes())
            raw = (out / "README.txt").read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))              # Notepad reads the Russian half as UTF-8
            self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))
            readme = raw.decode("utf-8-sig").replace("\r\n", "\n")
            self.check_readme(readme, "CTW Builder.exe")
            for need in ("SmartScreen", "Run anyway", "files\\CTW Builder.bat", "files\\python", "антивирус",
                         "Microsoft Edge", "files\\BUILDER_GUIDE.md" if "BUILDER_GUIDE.md" in tree(out / "files")
                         else "files"):
                self.assertIn(need, readme)
            self.assertNotIn("сейчас нет", readme)                        # every program is there
            self.assertIn("public folder", " ".join(msg))
            self.assertIn("PUBLIC", msg[0])
            self.assertIn("'CTW Builder.exe'", msg[0])
            self.assertFalse(any("--launcher" in m for m in msg))
            hot = B / "data" / "romhot_seed.bin"
            self.assertEqual((out / "files" / "data" / "romhot_seed.bin").is_file(), hot.is_file())      # ours to give
            bundle.make(out, tag="t2", platform="win", public=True, launcher_exe=fake_exe)      # over an earlier one
            self.assertEqual(self.top(out), ["CTW Builder.exe", "README.txt", "files/"])

    def test_windows_without_the_exe(self):
        """no --launcher: the .bat is the top level's launcher, and both the lines and the README say so"""
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "pub"
            msg = bundle.make(out, tag="t", platform="win", public=True, tools_dir=self.fake_tools(d, "nt"))
            self.assertEqual(self.top(out), ["CTW Builder.bat", "README.txt", "files/"])
            self.assertNotIn("CTW Builder.bat", tree(out / "files"))
            self.assertTrue(any(m.startswith("CTW Builder.exe: no --launcher FILE given") for m in msg), msg)
            readme = (out / "README.txt").read_bytes().decode("utf-8-sig").replace("\r\n", "\n")
            self.check_readme(readme, "CTW Builder.bat")
            self.assertIn("made without CTW Builder.exe", " ".join(readme.split()))
            self.assertNotIn("SmartScreen", readme)
            with self.assertRaises(bundle.BundleError):                   # no such file
                bundle.make(Path(d) / "p", platform="win", public=True, launcher_exe=Path(d) / "nothing.exe")
            with self.assertRaises(bundle.BundleError):                   # the .exe is Windows' only
                bundle.make(Path(d) / "p", platform="linux", public=True, launcher_exe=self.fake_tools(
                    Path(d) / "pub", "nt") / "makerom.exe")

    def test_public_linux(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "pub"
            bundle.make(out, tag="t", platform="linux", public=True, tools_dir=self.fake_tools(d, "posix"))
            self.assertEqual(self.top(out), ["README.txt", "ctw-builder.sh", "files/"])
            files = tree(out / "files")
            for need in ("ctw.py", "app/server.py", "app/page.html", "ctwbuild/build.py", "data/bundle.json",
                         "data/ctw-port.elf", "bin/makerom", "bin/dspenc"):
                self.assertIn(need, files)
            self.assertFalse([f for f in files if f.endswith((".bat", ".exe", ".command"))])
            self.assertEqual((out / "ctw-builder.sh").read_bytes(), (B / "ctw-builder.sh").read_bytes())
            raw = (out / "README.txt").read_bytes()
            self.assertNotIn(b"\r", raw)
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            readme = raw.decode("utf-8")
            self.check_readme(readme, "ctw-builder.sh")
            for need in ('"Run as a program"', "«Запустить как программу»", "sh ctw-builder.sh", "python3",
                         "zenity", "python3 -I files/ctw.py selfcheck"):
                self.assertIn(need, readme)
            self.assertNotIn("SmartScreen", readme)
            if os.name == "posix":                                        # the launcher finds the builder in files/
                r = subprocess.run(["/bin/sh", str(out / "ctw-builder.sh"), "--selftest"], capture_output=True,
                                   encoding="utf-8", errors="replace", timeout=120, stdin=subprocess.DEVNULL)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("selftest ok", r.stdout)

    def test_public_with_the_stations_pack(self):
        """--stations-pack: files/stations in a win / linux folder to give away, named in bundle.json and in the
        README; the window of that copy offers the seven stations as embedded; anything else is still refused"""
        from test_builder import fake_pack
        from ctwbuild import stationpack
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            index = fake_pack(d / "pack" / "stations")
            tools = self.fake_tools(d, "posix")
            for platform, src in (("linux", d / "pack"), ("win", d / "pack" / "stations")):
                out = d / platform
                msg = bundle.make(out, tag="t", platform=platform, public=True, tools_dir=tools, stations_pack=src)
                self.assertEqual(sorted(p.name for p in (out / "files" / "stations").iterdir()),
                                 sorted(["index.json"] + [i["file"] for i in index]))
                self.assertEqual(stationpack.check(out / "files" / "stations"), index)
                info = json.loads((out / "files" / "data" / "bundle.json").read_text(encoding="utf-8"))
                self.assertEqual((info["public"], info["private"], info["stations_pack"], info["stations"]),
                                 (True, [], True, [36, 37, 38, 39, 40, 41, 42]))
                self.assertIn("stations", info["third_party"])
                self.assertEqual(bundle.private_left(out, pack="files/stations"), [])
                self.assertEqual(len(bundle.private_left(out)), 8)        # the folder and its seven .at3 files
                self.assertFalse((out / "files" / ".pack").exists())
                self.assertTrue(any("THIRD-PARTY" in m for m in msg))
                readme = (out / "README.txt").read_bytes().decode("utf-8-sig").replace("\r\n", "\n")
                self.check_readme(readme, "ctw-builder.sh" if platform == "linux" else "CTW Builder.bat")
                for need in ("Third-party music", "Сторонняя музыка", "seven are already inside", "libertycity.net"):
                    self.assertIn(need, readme)
                self.assertNotIn("the image and the mod are not in this package", readme)
                self.assertNotIn("образа и мода в этом пакете нет", readme)
            if os.name == "posix":                                        # the copy's own window: its engine finds them
                r = subprocess.run(["/bin/sh", str(d / "linux" / "ctw-builder.sh"), "--selftest"], capture_output=True,
                                   encoding="utf-8", errors="replace", timeout=120, stdin=subprocess.DEVNULL)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("embedded [36, 37, 38, 39, 40, 41, 42]", r.stdout)
            # a tar is taken as well; a pack with one more station, a private folder and a mac folder are refused
            sha, _ = stationpack.write_tar(d / "p.tar", [
                ({"slot": i["slot"], "name": i["name"], "genre": i["genre"]}, d / "pack" / "stations" / i["file"],
                 {"size": i["bytes"], "sha1": i["sha1"]}) for i in index])
            self.assertEqual(len(sha), 64)
            bundle.make(d / "tar", tag="t", platform="linux", public=True, tools_dir=tools, stations_pack=d / "p.tar")
            self.assertEqual(stationpack.check(d / "tar" / "files" / "stations"), index)
            (d / "pack" / "stations" / "ANVIL.at3").write_bytes(b"x")
            with self.assertRaisesRegex(bundle.BundleError, "holds more than the pack"):
                bundle.make(d / "bad", tag="t", platform="linux", public=True, tools_dir=tools,
                            stations_pack=d / "pack")
            self.assertFalse((d / "bad").exists())
            (d / "pack" / "stations" / "ANVIL.at3").unlink()
            with self.assertRaisesRegex(bundle.BundleError, "for --public only"):
                bundle.make(d / "priv", tag="t", platform="linux", tools_dir=tools, stations_pack=d / "pack")
            with self.assertRaisesRegex(bundle.BundleError, "win or linux"):
                bundle.make(d / "mac", tag="t", platform="mac", public=True, tools_dir=tools, stations_pack=d / "pack")
            with self.assertRaisesRegex(bundle.BundleError, "no such folder or file"):
                bundle.make(d / "none", tag="t", platform="linux", public=True, tools_dir=tools,
                            stations_pack=d / "missing.tar")
            # without the option: no stations folder, bundle.json says so, the README has the old lines
            bundle.make(d / "plain", tag="t", platform="linux", public=True, tools_dir=tools)
            info = json.loads((d / "plain" / "files" / "data" / "bundle.json").read_text(encoding="utf-8"))
            self.assertEqual((info["stations_pack"], info["stations"]), (False, []))
            self.assertFalse((d / "plain" / "files" / "stations").exists())
            readme = (d / "plain" / "README.txt").read_text(encoding="utf-8")
            self.assertIn("the image and the mod are not in this package", readme)
            self.assertNotIn("Third-party music", readme)

    @staticmethod
    def fake_delta(path, fill=0x5A):
        """a rom_delta.bin that rom.read_delta accepts (right header, a stand-in XOR body: no game bytes)"""
        import struct
        from ctwbuild import rom
        Path(path).write_bytes(rom.DELTA_MAGIC + struct.pack("<2I", rom.SECURE_OFF, rom.SECURE_LEN)
                               + bytes.fromhex(rom.EXPECT["sha1"]) + bytes([fill]) * rom.SECURE_LEN)
        return Path(path)

    def test_public_with_the_rom_delta(self):
        """--rom-delta: files/data/rom_delta.bin in a win / linux folder to give away, bundle.json says so, the
        leak check accepts that one file in that one place; without the option the file is not there and a stray
        one is still flagged; a wrong file, a private folder and a mac folder are refused"""
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            delta = self.fake_delta(d / "rom_delta.bin")
            tools = self.fake_tools(d, "posix")
            for platform in ("linux", "win"):
                out = d / platform
                msg = bundle.make(out, tag="t", platform=platform, public=True, tools_dir=tools, rom_delta=delta)
                self.assertEqual((out / "files" / "data" / "rom_delta.bin").read_bytes(), delta.read_bytes())
                info = json.loads((out / "files" / "data" / "bundle.json").read_text(encoding="utf-8"))
                self.assertEqual((info["public"], info["private"], info["rom_delta"]), (True, [], True))
                self.assertEqual(bundle.private_left(out, delta="files/data/rom_delta.bin"), [])
                self.assertEqual(bundle.private_left(out), ["files/data/rom_delta.bin"])     # not named: refused
                (out / "rom_delta.bin").write_bytes(b"x")                 # the right name in the wrong place
                self.assertEqual(bundle.private_left(out, delta="files/data/rom_delta.bin"), ["rom_delta.bin"])
                self.assertTrue(any("takes encrypted dumps too" in m for m in msg))
                readme = (out / "README.txt").read_bytes().decode("utf-8-sig").replace("\r\n", "\n")
                self.check_readme(readme, "ctw-builder.sh" if platform == "linux" else "CTW Builder.bat")
                self.assertIn("may be a \"regular\" (encrypted) or a decrypted dump", readme)
                self.assertIn("может быть «обычным» (зашифрованным)", readme)
                self.assertNotIn("is not taken by this package", readme)
            self.assertTrue(bundle.PRIVATE_NAMES and "rom_delta.bin" in bundle.PRIVATE_NAMES)
            # without the option: no file, bundle.json says false, the README says decrypted only
            bundle.make(d / "plain", tag="t", platform="linux", public=True, tools_dir=tools)
            self.assertFalse((d / "plain" / "files" / "data" / "rom_delta.bin").exists())
            info = json.loads((d / "plain" / "files" / "data" / "bundle.json").read_text(encoding="utf-8"))
            self.assertIs(info["rom_delta"], False)
            readme = (d / "plain" / "README.txt").read_text(encoding="utf-8")
            self.assertIn("must be a decrypted dump", readme)
            self.assertIn("должен быть расшифрованным дампом", readme)
            (d / "plain" / "files" / "data" / "rom_delta.bin").write_bytes(b"x")     # a stray one: flagged
            self.assertEqual(bundle.private_left(d / "plain"), ["files/data/rom_delta.bin"])
            # refused: a wrong file (nothing written), no such file, a private folder, a mac folder
            (d / "wrong.bin").write_bytes(b"not a delta")
            with self.assertRaisesRegex(bundle.BundleError, "not this builder's ROM delta"):
                bundle.make(d / "bad", tag="t", platform="linux", public=True, tools_dir=tools,
                            rom_delta=d / "wrong.bin")
            self.assertFalse((d / "bad").exists())
            with self.assertRaisesRegex(bundle.BundleError, "no such file"):
                bundle.make(d / "none", tag="t", platform="linux", public=True, tools_dir=tools,
                            rom_delta=d / "missing.bin")
            with self.assertRaisesRegex(bundle.BundleError, "--rom-delta is for --public only"):
                bundle.make(d / "priv", tag="t", platform="linux", tools_dir=tools, rom_delta=delta)
            with self.assertRaisesRegex(bundle.BundleError, "win or linux"):
                bundle.make(d / "mac", tag="t", platform="mac", public=True, tools_dir=tools, rom_delta=delta)

    def test_mac_stays(self):
        """the mac folder (the developer's fallback) is as before: everything at the top level, ПРОЧТИ.txt"""
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "pub"
            bundle.make(out, tag="t", platform="mac", public=True, tools_dir=self.fake_tools(d, "posix"))
            files = tree(out)
            for need in ("CTW Builder.command", "ctw.py", "app/server.py", "data/bundle.json", "bin/makerom",
                         "ПРОЧТИ.txt"):
                self.assertIn(need, files)
            self.assertFalse((out / "files").exists())
            self.assertNotIn("README.txt", files)
            self.assertIn("CTW Builder.command", (out / "ПРОЧТИ.txt").read_text(encoding="utf-8"))
            self.assertEqual((bundle.engine_dir(out, "mac"), bundle.readme_name("mac"), bundle.readme_name("win")),
                             (out, "ПРОЧТИ.txt", "README.txt"))

    def test_leaks_are_reported(self):
        """a file holding a path of the build computer is named in a WARNING line (public only)"""
        with tempfile.TemporaryDirectory() as d:
            t = self.fake_tools(d, "posix")
            (t / "dspenc").write_bytes(b"\0\0" + bundle.LEAKS[0] + b"someone/src/dspenc.c\0")
            out = Path(d) / "pub"
            msg = bundle.make(out, tag="t", platform="linux", public=True, tools_dir=t)
            self.assertIn("files/bin/dspenc", bundle.leaks(out))
            self.assertTrue(any(m.startswith("WARNING: files/bin/dspenc ") for m in msg), msg)
            self.assertIn("ctw-builder.sh", tree(out))
            if os.name == "posix":
                self.assertTrue(os.access(out / "ctw-builder.sh", os.X_OK))
            # our own sources never trip it
            self.assertEqual([f for f in bundle.leaks(out) if f.endswith((".py", ".html", ".sh", ".json", ".rsf"))],
                             [])

    def test_public_takes_tools_from_tools_only(self):
        """a public folder for this system without --tools gets none of the project's own programs (tools/: a GPL
        ffmpeg, locally compiled tools), and a GPL / nonfree ffmpeg given with --tools is left out"""
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "pub"
            msg = bundle.make(out, tag="t", public=True)
            eng = bundle.engine_dir(out, bundle.host_platform())
            self.assertEqual(list((eng / "bin").iterdir()), [])
            self.assertTrue(any("from --tools only" in m for m in msg), msg)
            self.assertFalse([f for f in tree(out) if f.endswith("BUILDER_RU.md")])
            self.assertEqual(json.loads((eng / "data" / "bundle.json").read_text(encoding="utf-8"))["tools"], {})
            t = self.fake_tools(d, "posix")
            (t / "ffmpeg").write_bytes(b"\0configuration: --enable-static --enable-gpl --enable-libx264\0")
            out = Path(d) / "pub2"
            msg = bundle.make(out, tag="t", platform="linux", public=True, tools_dir=t)
            self.assertEqual(sorted(p.name for p in (out / "files" / "bin").iterdir()),
                             ["bannertool", "dspenc", "makerom"])
            self.assertTrue(any("--enable-gpl" in m and "left out" in m for m in msg), msg)
            readme = (out / "README.txt").read_bytes().decode("utf-8")
            self.assertIn("ffmpeg", readme.split("сейчас нет:")[1])
            self.assertIn("ffmpeg", readme.split("lacks now:")[1].split("\n")[0])
            out = Path(d) / "mine"                                         # a private folder takes it as before
            bundle.make(out, tag="t", platform="linux", tools_dir=t)
            self.assertTrue((out / "files" / "bin" / "ffmpeg").is_file())
            readme = (out / "README.txt").read_bytes().decode("utf-8")     # ... and says that it is private
            self.assertIn("DO NOT PUBLISH", readme)
            self.assertIn("НЕ ВЫКЛАДЫВАТЬ", readme)

    def test_private_left(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "data").mkdir()
            (d / "stations").mkdir()
            for f in ("data/rom_delta.bin", "data/seed_save_100.sav", "stations/RADIO1.at3", "data/ok.json", "x.SAV"):
                (d / f).write_bytes(b"x")
            self.assertEqual(bundle.private_left(d), ["data/rom_delta.bin", "data/seed_save_100.sav", "stations",
                                                      "stations/RADIO1.at3", "x.SAV"])

    def test_other_platform_without_tools(self):
        """a folder for another system without --tools: made, without programs, and it says so"""
        other = "win" if bundle.host_platform() != "win" else "linux"
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "o"
            msg = bundle.make(out, tag="t", platform=other, public=True)
            self.assertEqual(list((out / "files" / "bin").iterdir()), [])
            self.assertTrue(any("no --tools folder" in m for m in msg))
            readme = (out / "README.txt").read_bytes().decode("utf-8-sig")
            self.assertRegex(readme, r"В папке files.bin сейчас нет: makerom")
            self.assertRegex(readme, r"files.bin lacks now: makerom")
            with self.assertRaises(bundle.BundleError):
                bundle.make(Path(d) / "p", platform="amiga")

    def test_private_keeps_what_it_had(self):
        """without --public the folder is as before: rom_delta.bin and the save go in when the project has them"""
        if not all((ROOT / src).is_file() for src, need in bundle.TOOLS.values() if need):
            self.skipTest("the project's own makerom / bannertool are not here")
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "mine"
            bundle.make(out, tag="t")
            launcher = bundle.PLATFORMS[bundle.host_platform()][0]
            self.assertTrue((out / launcher).is_file())
            eng = bundle.engine_dir(out, bundle.host_platform())
            files = tree(eng)
            for name in ("rom_delta.bin", "seed_save_100.sav", "romhot_seed.bin"):
                self.assertEqual(f"data/{name}" in files, (B / "data" / name).is_file(), name)
            info = json.loads((eng / "data" / "bundle.json").read_text(encoding="utf-8"))
            self.assertFalse(info["public"])
            self.assertIn("data/rom_delta.bin", info["private"])

    def test_host_platform(self):
        self.assertEqual([bundle.host_platform(p) for p in ("darwin", "win32", "linux", "freebsd14")],
                         ["mac", "win", "linux", "linux"])
        self.assertEqual({k: v[1] for k, v in bundle.PLATFORMS.items()}, {"mac": "posix", "win": "nt",
                                                                           "linux": "posix"})
        self.assertEqual(str(PureWindowsPath("bin") / exe("makerom", "nt")), "bin\\makerom.exe")


class SelfCheck(unittest.TestCase):
    def test_signal_is_pinned(self):
        pcm = selfcheck.synthetic_pcm()
        self.assertEqual(len(pcm), selfcheck.PCM_FRAMES * selfcheck.PCM_CH * 2)
        self.assertEqual(hashlib.sha256(pcm).hexdigest(), selfcheck.PCM_SHA256)

    def test_decoder_list(self):
        text = (" A....D atrac3               ATRAC3 (Adaptive TRansform Acoustic Coding 3)\n"
                " A....D atrac3plus           ATRAC3+ (Adaptive TRansform Acoustic Coding 3+) (codec atrac3p)\n"
                " A....D atrac3plusal         ATRAC3+ AL (...) (codec atrac3pal)\n")
        self.assertEqual(selfcheck.atrac_decoders(text), {"atrac3p": True, "atrac3pal": True, "atrac3": True})
        self.assertEqual(selfcheck.atrac_decoders(" A....D mp3   MP3 (MPEG audio layer 3)\n"),
                         {"atrac3p": False, "atrac3pal": False, "atrac3": False})
        self.assertEqual(selfcheck.atrac_decoders(" A....D atrac3p   ATRAC3+\n")["atrac3p"], True)

    def test_missing_tools_fail_cleanly(self):
        """no tools at all: a report with FAILED lines and exit code 1, no exception"""
        real = build.resources
        with tempfile.TemporaryDirectory() as d:
            none = {k: Path(d) / exe(k) for k in ("makerom", "bannertool", "ffmpeg", "dspenc")}
            build.resources = lambda: dict(real(), ctr=Path(d), **none)
            try:
                report = selfcheck.run(log=lambda s: None)
            finally:
                build.resources = real
        status = [s for s, _ in report]
        self.assertEqual(status.count("FAILED"), 3)                      # makerom, bannertool, dspenc
        self.assertIn("note", status)                                    # ffmpeg is optional
        self.assertIn("skipped", status)

    @unittest.skipUnless(HAVE_CTR and Path(RES["dspenc"]).is_file(), "needs makerom, bannertool and dspenc")
    def test_command(self):
        r = subprocess.run([sys.executable, "-I", "-B", str(B / "ctw.py"), "selfcheck"], capture_output=True,
                           encoding="utf-8", errors="replace", timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("dspenc: ", r.stdout)
        self.assertIn(" - ok", r.stdout.strip().splitlines()[-1])


if __name__ == "__main__":
    unittest.main()
