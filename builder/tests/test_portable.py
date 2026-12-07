"""The builder on Windows and Linux as well as macOS: what differs between the systems is in pure functions that
take the system as an argument, so every branch is tested here on whatever system the tests run on (nothing is
patched in sys or os).

    exe() and the tools' names, UTF-8 / LF text files, the tools run inside their work folder (cia.py's relative
    names), the machine names, the default result folder, the window's settings folder / file pickers / "show
    the file" per system (app/server.py), the launchers, `ctw.py bundle --platform --public` (nothing private in
    it), `ctw.py selfcheck`.

    python3 -I builder/tests/test_portable.py

Needs no ROM.  The tests that start makerom / bannertool / dspenc skip without them (and without the port's ELF);
everything is written into temporary folders."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path, PureWindowsPath

ROOT = Path(__file__).resolve().parents[2]
B = ROOT / "builder"
sys.path.insert(0, str(B))
sys.path.insert(0, str(B / "app"))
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
        server.pick_command = lambda kind, platform=None, which=None: None
        try:
            r = server.pick("nds")
        finally:
            server.pick_command = real
        self.assertEqual((r["path"], r["manual"]), (None, True))
        self.assertIn("Вставьте", r["error"])
        self.assertEqual(server.pick("nonsense"), {"path": None})

    def test_page(self):
        page = (B / "app" / "page.html").read_text(encoding="utf-8")
        for need in ('id="paste-note"', "function manualPaths", "r.manual", "r.pickers === false", "r.reveal_label",
                     'id="nds"', 'id="out"'):
            self.assertIn(need, page)
        for f in ("nds", "iso", "mod", "dsp", "out"):                    # each a text field a path can be pasted into
            self.assertIn(f'<input type="text" id="{f}"', page)
        self.assertNotIn("CTW Builder.command", page)                    # the launcher's name comes from init

    def test_no_tkinter_no_mac_only_calls(self):
        src = (B / "app" / "server.py").read_text(encoding="utf-8")
        self.assertNotIn("import tkinter", src)
        self.assertIn("webbrowser.open(url)", src)
        self.assertEqual(src.count('"/usr/bin/open"'), 1)                # reveal_command's macOS branch only


class Launchers(unittest.TestCase):
    def test_bat(self):
        raw = (B / "CTW Builder.bat").read_bytes()
        self.assertTrue(raw.isascii())                                   # cmd.exe reads it in the console code page
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))           # CR LF throughout
        text = raw.decode("ascii")
        for need in ('if exist "python\\python.exe" set "PY=python\\python.exe"', 'set "PY=py -3"', 'set "PY=python"',
                     "%PY% -I -X utf8 app\\server.py %*", 'pushd "%~dp0"', "(3, 9)"):
            self.assertIn(need, text)
        self.assertLess(text.index("python\\python.exe"), text.index("py -3"))     # the bundled one first

    def test_sh(self):
        p = B / "ctw-builder.sh"
        text = p.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("#!/bin/sh\n"))
        self.assertNotIn("\r", text)
        self.assertIn("sys.version_info >= (3, 9)", text)
        self.assertIn('exec "$PY" -I -X utf8 app/server.py "$@"', text)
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

    def test_public_windows(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "pub"
            msg = bundle.make(out, tag="t", platform="win", public=True, tools_dir=self.fake_tools(d, "nt"))
            files = tree(out)
            for need in ("CTW Builder.bat", "ctw.py", "app/server.py", "app/page.html", "ctwbuild/build.py",
                         "ctwbuild/selfcheck.py", "profiles/default.json", "data/prep_recipe.json", "data/ctw.rsf",
                         "data/ctw-port.elf", "data/bundle.json", "bin/makerom.exe", "bin/bannertool.exe",
                         "bin/ffmpeg.exe", "bin/dspenc.exe"):
                self.assertIn(need, files)
            self.assertNotIn("CTW Builder.command", files)
            self.assertNotIn("ctw-builder.sh", files)
            self.assertNotIn("BUILDER_RU.md", files)                      # the developer's working note: never public
            self.assertEqual(bundle.private_left(out), [])
            for f in files:                                               # nothing private, by name or kind
                self.assertNotIn(Path(f).name, ("rom_delta.bin", "seed_save_100.sav"), f)
                self.assertNotIn(Path(f).suffix.lower(), (".sav", ".at3", ".nds", ".iso", ".cso", ".cia"), f)
                self.assertNotIn("stations/", f)
                self.assertNotIn("mods/", f)
                self.assertNotIn("__pycache__", f)
            info = json.loads((out / "data" / "bundle.json").read_text(encoding="utf-8"))
            self.assertEqual((info["platform"], info["public"], info["private"]), ("win", True, []))
            self.assertEqual(sorted(info["tools"]), sorted(bundle.TOOLS))
            self.assertEqual((out / "CTW Builder.bat").read_bytes(), (B / "CTW Builder.bat").read_bytes())
            readme = (out / "ПРОЧТИ.txt").read_bytes().decode("utf-8")
            self.assertIn("CTW Builder.bat", readme)
            self.assertNotIn("rom_delta", readme)
            self.assertIn("public folder", " ".join(msg))
            self.assertIn("PUBLIC", msg[0])
            hot = B / "data" / "romhot_seed.bin"
            self.assertEqual((out / "data" / "romhot_seed.bin").is_file(), hot.is_file())      # ours to give

    def test_leaks_are_reported(self):
        """a file holding a path of the build computer is named in a WARNING line (public only)"""
        with tempfile.TemporaryDirectory() as d:
            t = self.fake_tools(d, "posix")
            (t / "dspenc").write_bytes(b"\0\0" + bundle.LEAKS[0] + b"someone/src/dspenc.c\0")
            out = Path(d) / "pub"
            msg = bundle.make(out, tag="t", platform="linux", public=True, tools_dir=t)
            self.assertIn("bin/dspenc", bundle.leaks(out))
            self.assertTrue(any(m.startswith("WARNING: bin/dspenc ") for m in msg), msg)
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
            self.assertEqual(list((out / "bin").iterdir()), [])
            self.assertTrue(any("from --tools only" in m for m in msg), msg)
            self.assertNotIn("BUILDER_RU.md", tree(out))
            self.assertEqual(json.loads((out / "data" / "bundle.json").read_text(encoding="utf-8"))["tools"], {})
            t = self.fake_tools(d, "posix")
            (t / "ffmpeg").write_bytes(b"\0configuration: --enable-static --enable-gpl --enable-libx264\0")
            out = Path(d) / "pub2"
            msg = bundle.make(out, tag="t", platform="linux", public=True, tools_dir=t)
            self.assertEqual(sorted(p.name for p in (out / "bin").iterdir()), ["bannertool", "dspenc", "makerom"])
            self.assertTrue(any("--enable-gpl" in m and "left out" in m for m in msg), msg)
            self.assertIn("ffmpeg", (out / "ПРОЧТИ.txt").read_bytes().decode("utf-8").split("сейчас нет:")[1])
            out = Path(d) / "mine"                                         # a private folder takes it as before
            bundle.make(out, tag="t", platform="linux", tools_dir=t)
            self.assertTrue((out / "bin" / "ffmpeg").is_file())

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
            self.assertEqual(list((out / "bin").iterdir()), [])
            self.assertTrue(any("no --tools folder" in m for m in msg))
            self.assertIn("В папке bin сейчас нет", (out / "ПРОЧТИ.txt").read_bytes().decode("utf-8"))
            with self.assertRaises(bundle.BundleError):
                bundle.make(Path(d) / "p", platform="amiga")

    def test_private_keeps_what_it_had(self):
        """without --public the folder is as before: rom_delta.bin and the save go in when the project has them"""
        if not all((ROOT / src).is_file() for src, need in bundle.TOOLS.values() if need):
            self.skipTest("the project's own makerom / bannertool are not here")
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "mine"
            bundle.make(out, tag="t")
            files = tree(out)
            launcher = bundle.PLATFORMS[bundle.host_platform()][0]
            self.assertIn(launcher, files)
            for name in ("rom_delta.bin", "seed_save_100.sav", "romhot_seed.bin"):
                self.assertEqual(f"data/{name}" in files, (B / "data" / name).is_file(), name)
            info = json.loads((out / "data" / "bundle.json").read_text(encoding="utf-8"))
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
