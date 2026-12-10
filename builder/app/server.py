"""CTW Builder - the window of the builder on Windows and Linux (started by "CTW Builder.exe" - builder/launcher/ -
or its fallback 'CTW Builder.bat' on Windows, by ctw-builder.sh on Linux; by 'CTW Builder.command' on macOS, where
it is the dev fallback since 2026-12-03: the user's window there is the Mac app, `ctw.py app`, builder/macapp/).

Why a page in the browser and not Tk: the Python most Macs have for `python3` (pyenv, Homebrew, python.org without
Tk) often has no tkinter (this project's Mac: "No module named '_tkinter'"), and Apple's /usr/bin/python3 carries
the deprecated Tk 8.5.  So the window is a local page: this script serves it on 127.0.0.1 (a random port, a
random token in the address; nothing leaves the computer, nothing is reachable from the network), opens it
(--window: as a window of its own, see below; else a tab of the default browser, the webbrowser module), and
runs the build (ctwbuild/build.py) in a thread.  File and folder
pickers are the system's own dialogs, each a short-lived child process (pick_command): osascript 'choose file'
on macOS, a PowerShell System.Windows.Forms dialog on Windows, zenity or kdialog on Linux.  Where there is none
(a Linux without both) the page hides its "choose" buttons and the path is pasted into the field, which works
on every system anyway.  No tkinter anywhere, for the same reason.

Per system (all pure functions of a platform argument, so the tests cover the other systems' branches):
    settings_path    macOS ~/Library/Application Support/CTW Builder, Windows %APPDATA%/CTW Builder,
                     Linux $XDG_CONFIG_HOME/ctw-builder or ~/.config/ctw-builder  (settings.json)
    pick_command     the picker's command line, or None
    reveal_command   show the finished .cia: open -R / explorer /select, / xdg-open of its folder
    app_window_command   the page as a window without tabs and address bar: Edge / Chrome / Chromium --app=URL

A program, not "a page and a console" (--window, what the launchers pass):
    the window   app_window_command() with a browser profile of its own (<settings folder>/window): the browser
                 process started then lives as long as the window, and a thread waits for it.  No such browser,
                 or it ends at once with an error: a tab of the default browser instead.
    closing it   the page says "bye" when it goes away (pagehide), the window's process ends: BYE_QUIT seconds
                 later, if the page has not asked again (a reload does), the server stops (should_quit).  A build
                 still running is stopped like with the page's "stop" button (stop_build: its ffmpeg / dspenc are
                 terminated, build.run's own cleanup removes the temporary files), then the server stops.
                 A page that vanished without a word (browser crash): IDLE_QUIT seconds without a request.
    one copy     <settings folder>/running.json names the running server (port, token, pid); a second start
                 finds it, opens its window again and ends.
    no console   (pythonw, or --window without a terminal) what would be printed goes to
                 <settings folder>/builder.log, written anew at each start.
    CTW_BUILDER_NO_OPEN=1 (or --no-open): no window is opened at all - for automatic checks.

    python3 -I app/server.py              start, open a browser tab
    python3 -I app/server.py --window     start as a program (above)
    python3 -I app/server.py --no-open    start, print the address only
    python3 -I app/server.py --selftest   start, fetch the page and the station list through HTTP, exit 0 / 1
    python3 -I app/server.py --selftest --lang en      the same, asking the builder in English

Two languages, "ru" and "en" (ctwbuild/i18n.py holds the table of the builder's texts, page.html its own): every
api call of the page carries "lang", and what comes back is in it - describe's checks and genres, a picker's
title, the build's log, its error and result notes (status renders those two again in the asking language).  The
page starts in the language kept in settings.json ("lang", written by the api call set_lang when the RU | EN
switch is used), else the system's (init's system_lang); what this script prints (the console, builder.log) is in
the same one (i18n.system_lang).  The page also keeps which stations were offered at a build's start
(settings.json stations_offered): the kept ticks apply to those only, a station that appears later (the stations
pack, a mod folder) gets its default.  Standard library only."""
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from ctwbuild import audio, build, no_window   # noqa: E402
from ctwbuild.i18n import LANGS, lang as tr_lang, system_lang, tr   # noqa: E402

TOKEN = secrets.token_urlsafe(16)
# seconds without the page asking -> the server stops.  Not lower: a hidden tab's 1 s poll is slowed down by the
# browser to as little as once a minute
IDLE_QUIT = 90
BYE_QUIT = 5                                      # seconds after the page's "bye" (the window's end) with no request
WINDOW_FAIL = 2                                   # an app window process that ends this soon did not become the window
STOP_WAIT = 900                                   # seconds a stopped build gets to end and clean up (makerom runs on)
NO_OPEN_ENV = "CTW_BUILDER_NO_OPEN"
APP_NAME = "CTW Builder"
# every request to the builder's own server: never through the system's proxy (http_proxy, the Windows registry
# proxy - its "<local>" does not cover 127.0.0.1), which would fail and would be given the page's token
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# what each picker asks: (folder?, the dialog's title - said through tr, file patterns)
PICK = {
    "nds": (False, "Файл игры GTA Chinatown Wars для Nintendo DS (.nds)", ("*.nds", "*.zip")),
    "iso": (False, "Образ PSP-версии GTA Chinatown Wars (.iso или .cso)", ("*.iso", "*.cso")),
    "dsp": (False, "Файл dspfirm.cdc с SD-карты вашей консоли (папка 3ds)", ("*.cdc",)),
    "mod": (True, "Папка радио-мода (в ней лежат файлы .at3)", ()),
    "out": (True, "Папка, куда положить готовый .cia", ()),
}
NO_PICKER = ("На этом компьютере нет программы для окна выбора файлов (zenity или kdialog). Вставьте полный путь "
             "в поле и нажмите Enter.")
LAUNCHER = {"darwin": "CTW Builder.command", "win32": "CTW Builder"}           # else ctw-builder.sh
# the browsers that can show a page as a window of its own (--app=URL), in the order tried
WIN_BROWSERS = (("Microsoft\\Edge\\Application\\msedge.exe", ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData")),
                ("Google\\Chrome\\Application\\chrome.exe", ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData")))
LINUX_BROWSERS = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge",
                  "brave-browser")
REVEAL_LABEL = {"darwin": "Показать .cia в Finder", "win32": "Показать .cia в Проводнике"}


def settings_path(platform=None, env=None, home=None):
    """where settings.json is kept on the given system (sys.platform style; default this one)"""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    home = Path(home) if home else Path.home()
    if platform == "darwin":
        return home / "Library" / "Application Support" / APP_NAME / "settings.json"
    if platform == "win32":
        base = env.get("APPDATA")
        return (Path(base) if base else home / "AppData" / "Roaming") / APP_NAME / "settings.json"
    base = env.get("XDG_CONFIG_HOME")
    return (Path(base) if base else home / ".config") / "ctw-builder" / "settings.json"


SETTINGS = settings_path()
RUNNING = SETTINGS.parent / "running.json"          # the running server, for a second start
LOG_FILE = SETTINGS.parent / "builder.log"          # what a console would show, when there is none
WINDOW_PROFILE = SETTINGS.parent / "window"         # the app window's own browser profile


def app_window_command(url, profile_dir, platform=None, which=shutil.which, env=None, exists=os.path.isfile):
    """the command line that shows url as a window of its own (no tabs, no address bar) in a Chromium-family
    browser, or None when this system has none we know (the default browser's tab then).  The profile folder of
    its own is what makes the started process live exactly as long as the window: without it the command hands
    the address to a browser already running and ends at once.  macOS: None (the window there is the Mac app).
    platform: sys.platform style; which(name), exists(path) and env: the tests give their own"""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    browser = None
    if platform == "win32":
        folders = {k.upper(): v for k, v in env.items()}          # Windows' names are case-insensitive
        for tail, bases in WIN_BROWSERS:
            for base in bases:
                p = folders.get(base.upper())
                if p and exists(p.rstrip("\\") + "\\" + tail):
                    browser = browser or p.rstrip("\\") + "\\" + tail
    elif platform != "darwin":
        browser = next((p for p in map(which, LINUX_BROWSERS) if p), None)
    if not browser:
        return None
    return [browser, "--app=" + url, "--user-data-dir=" + str(profile_dir), "--no-first-run",
            "--no-default-browser-check", "--window-size=1000,900"]


def start_app_window(cmd, wait=WINDOW_FAIL):
    """start the app window's command line; returns (process, opened).  A process still alive after wait seconds
    is the window: (it, True).  One that ended with 0 handed the address to a window process already running
    with that profile (a second start): (None, True), nothing to wait for.  No command, a start error or an
    error code: (None, False) - the caller opens a browser tab"""
    if not cmd:
        return None, False
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return None, False
    try:
        return None, p.wait(timeout=wait) == 0
    except subprocess.TimeoutExpired:
        return p, True


def should_quit(now, st):
    """why the server stops now ("quit", "closed", "idle"), or None.  st: quit, closed_at, running, watched,
    last_seen (State).  "closed": the page said bye or the window's process ended BYE_QUIT seconds ago and
    nothing asked since (any request clears closed_at) - also during a build, which is then stopped.  "idle": no
    request for IDLE_QUIT seconds; not during a build, and not while the window's process is watched (it is the
    exact signal; a hidden or sleeping window must not end the builder)"""
    if st.quit:
        return "quit"
    if st.closed_at is not None and now - st.closed_at > BYE_QUIT:
        return "closed"
    if not st.running and not st.watched and now - st.last_seen > IDLE_QUIT:
        return "idle"
    return None


def came_back(why, st):
    """after the wait for a stopped build: the "closed" decision is void when a request came since (any request
    clears closed_at) - the server goes on waiting instead of ending under a window opened meanwhile"""
    return why == "closed" and st.closed_at is None and not st.quit


def write_running(port, path=None, token=None):
    """note this server for a second start (single instance); False when the file cannot be written"""
    path = Path(path or RUNNING)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"port": port, "token": token or TOKEN, "pid": os.getpid()}), encoding="utf-8")
        if os.name == "posix":
            path.chmod(0o600)                     # the token is the key to the page
        return True
    except OSError:
        return False


def read_running(path=None):
    """{"port", "token", "pid"} of the noted server, or None (no file, or not what write_running writes)"""
    try:
        d = json.loads(Path(path or RUNNING).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict):
        return None
    port, token = d.get("port"), d.get("token")
    if type(port) is not int or not 0 < port < 65536 or not isinstance(token, str) \
            or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", token):
        return None
    return {"port": port, "token": token, "pid": d.get("pid")}


def running_url(info):
    return f"http://127.0.0.1:{info['port']}/{info['token']}/"


def remove_running(path=None, pid=None):
    """forget the note - only our own (a later start may have written its own over it)"""
    d = read_running(path)
    if d and d.get("pid") == (pid or os.getpid()):
        try:
            Path(path or RUNNING).unlink()
        except OSError:
            pass


def find_running(path=None, timeout=3):
    """the page address of a builder that is already running (it answers "status" there), or None"""
    d = read_running(path)
    if not d or d.get("pid") == os.getpid():
        return None
    url = running_url(d)
    try:
        req = urllib.request.Request(url + "api/status", data=b"{}", headers={"Content-Type": "application/json"})
        with LOCAL.open(req, timeout=timeout) as r:
            st = json.loads(r.read().decode("utf-8"))
    except Exception:                             # nothing there any more, or something else on that port
        return None
    return url if isinstance(st, dict) and "running" in st else None


def _ps_quote(text):
    return "'" + text.replace("'", "''") + "'"


def powershell_script(kind, lang="ru"):
    """the PowerShell lines of a Windows picker: a System.Windows.Forms dialog over a topmost owner (else it opens
    behind the browser), the chosen path written as UTF-8 (the console code page would spoil Cyrillic names).
    No double quote in it: the whole script is one argument of powershell.exe"""
    folder, title, patterns = PICK[kind]
    title = tr(title, lang)
    head = ("Add-Type -AssemblyName System.Windows.Forms; "
            "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false; "
            "$o = New-Object System.Windows.Forms.Form; $o.TopMost = $true; ")
    if folder:
        return (head + "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
                f"$d.Description = {_ps_quote(title)}; $d.ShowNewFolderButton = $true; "
                "if ($d.ShowDialog($o) -eq [System.Windows.Forms.DialogResult]::OK) "
                "{ [Console]::Out.Write($d.SelectedPath) }")
    pat = ";".join(patterns)
    flt = f"{pat}|{pat}|{tr('Все файлы (*.*)', lang)}|*.*"
    return (head + "$d = New-Object System.Windows.Forms.OpenFileDialog; "
            f"$d.Title = {_ps_quote(title)}; $d.Filter = {_ps_quote(flt)}; $d.CheckFileExists = $true; "
            "if ($d.ShowDialog($o) -eq [System.Windows.Forms.DialogResult]::OK) "
            "{ [Console]::Out.Write($d.FileName) }")


def pick_command(kind, platform=None, which=shutil.which, lang="ru"):
    """the command line that shows the system's picker for kind and prints the chosen path, or None when this
    system has no picker we can start (the page then asks for the path in the field).  platform: sys.platform
    style; which(name) -> path or None (the tests give their own); lang: the language of the dialog's title"""
    if kind not in PICK:
        return None
    platform = platform or sys.platform
    folder, title, patterns = PICK[kind]
    title = tr(title, lang)
    if platform == "darwin":
        ask = f'choose {"folder" if folder else "file"} with prompt "{title}"'
        return ["/usr/bin/osascript", "-e", "tell me to activate", "-e", f"POSIX path of ({ask})"]
    if platform == "win32":
        ps = which("powershell") or which("pwsh")
        if not ps:
            return None
        return [ps, "-NoProfile", "-STA", "-Command", powershell_script(kind, lang)]
    zenity, kdialog = which("zenity"), which("kdialog")
    if zenity:
        cmd = [zenity, "--file-selection", f"--title={title}"]
        if folder:
            return cmd + ["--directory"]
        both = " ".join(p for pat in patterns for p in (pat, pat.upper()))   # GTK patterns are case-sensitive
        return cmd + [f"--file-filter={both}", "--file-filter=*"]
    if kdialog:
        start = str(Path.home())
        if folder:
            return [kdialog, "--title", title, "--getexistingdirectory", start]
        return [kdialog, "--title", title, "--getopenfilename", start,
                " ".join(p for pat in patterns for p in (pat, pat.upper())) + " *"]
    return None


def has_picker(platform=None, which=shutil.which):
    return pick_command("nds", platform, which) is not None


def reveal_command(path, platform=None, which=shutil.which):
    """the command line that shows the file in the system's file manager, or None"""
    platform = platform or sys.platform
    if platform == "darwin":
        return ["/usr/bin/open", "-R", str(path)]
    if platform == "win32":
        return ["explorer", "/select,", str(path)]         # list2cmdline gives: explorer /select, "C:\a b\x.cia"
    opener = which("xdg-open")
    return [opener, str(Path(path).parent)] if opener else None


def clean_path(text, folder=False):
    """a picker's output or a pasted path as the builder takes it: no line end, no quotes around it (Windows'
    "Copy as path" adds them), a folder without a trailing separator (never a drive's or the root's own)"""
    p = (text or "").strip().strip('"').strip()
    if folder and len(p) > 1 and p[-1] in "/\\" and not p.endswith(":\\") and p[-2:] != ":/":
        p = p[:-1]
    return p


class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.log = []
        self.progress = 0.0
        self.phase = ""
        self.running = False
        self.result = None
        self.error = None                         # a BuildError (said in the asking language), or a text
        self.lang = "ru"                          # the language of the build's log lines (S.log)
        self.cancel = False
        self.last_seen = time.time()
        self.quit = False
        self.closed_at = None                     # when the page said "bye" / the window's process ended
        self.watched = False                      # the app window's process is being waited for
        self.page_seen = False                    # the page was fetched at least once
        self.app_window = False                   # started with --window: links open through open_mod_page


S = State()


def load_settings():
    try:
        return json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(d):
    try:
        SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def console_lang():
    """the language of what this script prints: the one the page's switch kept, else the system's"""
    kept = load_settings().get("lang")
    return kept if kept in LANGS else system_lang()


def say(text, *more, **fmt):
    print(tr(text, console_lang(), **fmt), *more, flush=True)


def options(d):
    # the page's fields only (no tag / keep_work / jobs from a page); shared with the Mac app's ctw.py api
    return build.options_from_dict({k: d.get(k) for k in ("nds", "out", "iso", "mod", "dsp", "stations",
                                                           "test", "starter_save", "lang")})


def pick(kind, lang="ru"):
    if kind not in PICK:
        return {"path": None}
    cmd = pick_command(kind, lang=lang)
    if not cmd:                                   # "manual": the page puts the cursor into the field instead
        return {"path": None, "manual": True, "error": tr(NO_PICKER, lang)}
    try:
        r = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=600,
                           stdin=subprocess.DEVNULL, **no_window())
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"path": None, "manual": True,
                "error": tr("Не удалось открыть окно выбора ({e}). Вставьте путь в поле вручную.", lang, e=e)}
    path = clean_path(r.stdout, folder=PICK[kind][0])
    if not path and sys.platform == "win32" and (r.stderr or "").strip():
        # PowerShell could not show the dialog (blocked by a policy or an antivirus): that is not "cancelled"
        return {"path": None, "manual": True,
                "error": tr("Окно выбора не открылось ({e}). Вставьте полный путь в поле вручную.", lang,
                            e=r.stderr.strip()[-200:])}
    if r.returncode != 0 or not path:
        return {"path": None}                     # cancelled
    return {"path": path}


def worker(d):
    def log(text):
        with S.lock:
            S.log.append(text)

    def progress(frac, text):
        with S.lock:
            S.progress, S.phase = frac, text

    try:
        result = build.run(options(d), log=log, progress=progress, cancelled=lambda: S.cancel)
        with S.lock:
            S.result = result
    except build.BuildError as e:
        with S.lock:
            S.error = e
            S.log.append(tr("ОШИБКА: {e}", S.lang, e=e.msg))
    except Exception as e:                        # a bug of ours: show it, do not die silently
        with S.lock:
            S.error = build.BuildError("Внутренняя ошибка сборщика: {kind}: {e}", kind=type(e).__name__, e=e)
            S.log.append(tr("ОШИБКА: {e}", S.lang, e=S.error.msg))
    finally:
        with S.lock:
            S.running = False


def stop_build(wait=0):
    """the "stop" button, and closing the window during a build: build.run ends at its next step (and removes its
    temporary files), the running ffmpeg / dspenc pairs are terminated at once.  wait: seconds to wait for that;
    returns True when no build runs any more"""
    S.cancel = True
    audio.terminate_all()
    end = time.time() + wait
    while S.running and time.time() < end:
        time.sleep(0.2)
    return not S.running


def api(name, d):
    lang = tr_lang(d.get("lang"))
    if name == "init":
        res = build.resources()
        kept = load_settings()
        # lang: the kept language or null; the page starts in it, else in system_lang (as the console does)
        return {"settings": kept, "lang": kept.get("lang") if kept.get("lang") in LANGS else None,
                "system_lang": system_lang(),
                "tag": build.default_tag(res),
                "has_music_tools": Path(res["ffmpeg"]).is_file() and Path(res["dspenc"]).is_file(),
                "default_out": build.default_out(), "os": sys.platform, "pickers": has_picker(),
                "launcher": LAUNCHER.get(sys.platform, "ctw-builder.sh"),
                "reveal_label": tr(REVEAL_LABEL.get(sys.platform, "Открыть папку с .cia"), lang),
                # the mod stations this copy carries (the stations pack: files/stations), the mod's web page
                "embedded_stations": build.embedded_slots(res), "mod_page": audio.MOD_PAGE,
                "app_window": S.app_window}
    if name == "open_mod_page":                   # the app window has no tabs: the link goes to the default browser
        try:                                      # (this one address only, never one the page names)
            return {"ok": bool(webbrowser.open(audio.MOD_PAGE))}
        except Exception:
            return {"ok": False}
    if name == "set_lang":                        # the RU | EN switch: kept for the next start
        if d.get("lang") not in LANGS:
            return {"ok": False}
        save_settings(dict(load_settings(), lang=lang))
        return {"ok": True, "lang": lang, "reveal_label": tr(REVEAL_LABEL.get(sys.platform, "Открыть папку с .cia"),
                                                             lang)}
    if name == "pick":
        return pick(d.get("kind"), lang)
    if name == "describe":
        return build.describe(options(d))
    if name == "start":
        with S.lock:
            if S.running:
                return {"ok": False, "error": tr("Сборка уже идёт.", lang)}
            S.log, S.progress, S.phase, S.result, S.error, S.cancel = [], 0.0, "", None, None, False
            S.running, S.lang = True, lang
        kept = load_settings().get("lang")
        save_settings(dict({k: d.get(k) for k in ("nds", "iso", "mod", "dsp", "out", "stations", "stations_offered",
                                                        "test", "starter_save")},
                           **({"lang": kept} if kept in LANGS else {})))
        threading.Thread(target=worker, args=(d,), daemon=True).start()
        return {"ok": True}
    if name == "status":
        with S.lock:
            since = int(d.get("since") or 0)
            # the result's notes and the error are said in the asking language (the log stays as it was written)
            result = S.result and dict(S.result, notes=build.result_notes(S.result, lang))
            return {"running": S.running, "progress": S.progress, "phase": S.phase, "log": S.log[since:],
                    "next": len(S.log), "result": result, "error": S.error and tr(S.error, lang)}
    if name == "cancel":
        stop_build()
        return {"ok": True}
    if name == "bye":                             # the page is going away (pagehide); a reload asks again at once
        S.closed_at = time.time()
        return {"ok": True}
    if name == "reveal":
        p = d.get("path")
        with S.lock:
            allowed = S.result and p in (S.result.get("cia"), S.result.get("txt"))
        cmd = reveal_command(p) if allowed and Path(p).exists() else None
        if cmd:
            try:                                  # explorer returns 1 even when it worked: the code says nothing
                subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=60)
            except (OSError, subprocess.TimeoutExpired):
                cmd = None
        return {"ok": bool(allowed and cmd)}
    if name == "quit":
        if not S.running:
            S.quit = True
        return {"ok": not S.running}
    return None


ICON_NAME = "ctw_builder.ico"


def icon_path():
    """the project's own icon: next to this script in a package (bundle copies it there), else builder/launcher/
    in the development tree; None when there is none (the server then answers 404)"""
    for p in (HERE / ICON_NAME, HERE.parent / "launcher" / ICON_NAME):
        if p.is_file():
            return p
    return None


class Handler(BaseHTTPRequestHandler):
    server_version = "CTWBuilder"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _ok_host(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def do_GET(self):
        if self._ok_host() and self.path == "/favicon.ico":       # the window's / taskbar's icon: no token, no secret
            ico = icon_path()
            if not ico:
                return self._send(404, b"not found", "text/plain")
            return self._send(200, ico.read_bytes(), "image/x-icon")
        if not self._ok_host() or self.path != f"/{TOKEN}/":
            return self._send(403, b"forbidden", "text/plain")
        S.last_seen, S.closed_at, S.page_seen = time.time(), None, True
        page = (HERE / "page.html").read_text(encoding="utf-8").replace("__TOKEN__", TOKEN)
        self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")

    def do_POST(self):
        prefix = f"/{TOKEN}/api/"
        if not self._ok_host() or not self.path.startswith(prefix):
            return self._send(403, b"forbidden", "text/plain")
        S.last_seen = time.time()
        name = self.path[len(prefix):]
        if name != "bye":                         # somebody is still there
            S.closed_at = None
        try:
            n = int(self.headers.get("Content-Length") or 0)
            d = json.loads(self.rfile.read(n).decode("utf-8")) if 0 < n < (1 << 20) else {}
            out = api(name, d if isinstance(d, dict) else {})
        except Exception as e:
            return self._send(500, json.dumps({"error": f"{type(e).__name__}: {e}"}).encode("utf-8"))
        if out is None:
            return self._send(404, b"{}")
        self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"))


def serve():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}/{TOKEN}/"


def selftest(lang=None):
    """lang: "ru" / "en" - every request carries it and the answers' texts are checked for that language (no
    Cyrillic letter in an "en" answer, some in a "ru" one); None: requests without "lang", as an old page's"""
    httpd, url = serve()
    bad = []

    def post(name, d):
        d = dict(d, lang=lang) if lang else d
        req = urllib.request.Request(url + "api/" + name, data=json.dumps(d).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        with LOCAL.open(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))

    try:
        with LOCAL.open(url, timeout=10) as r:
            page = r.read().decode("utf-8")
        for need in ('id="nds"', 'id="iso"', 'id="mod"', 'id="dsp"', 'id="stations"', 'id="go"', 'id="log"',
                     'id="starter_save"', "CTW Builder"):
            if need not in page:
                bad.append(f"page lacks {need}")
        if "__TOKEN__" in page:
            bad.append("token not filled in")
        init = post("init", {})
        if "default_out" not in init or "pickers" not in init or not init.get("launcher"):
            bad.append("init")
        emb = init.get("embedded_stations")
        if not isinstance(emb, list) or not str(init.get("mod_page", "")).startswith("https://"):
            bad.append("init: embedded_stations / mod_page")
        if 'rel="icon"' not in page or "/favicon.ico" not in page:
            bad.append("page lacks the icon link")
        if icon_path():
            with LOCAL.open(url.rsplit("/", 2)[0] + "/favicon.ico", timeout=10) as r:
                if r.status != 200 or r.headers.get("Content-Type") != "image/x-icon" or r.read(4) != b"\0\0\1\0":
                    bad.append("favicon.ico")
        if 'id="mod-link"' not in page:
            bad.append("page lacks the mod link")
        for need in ('id="lang-ru"', 'id="lang-en"', '"set_lang"', "const TEXT = {"):
            if need not in page:
                bad.append(f"page lacks {need} (the language switch)")
        cyr = re.compile("[\u0400-\u04ff]")          # a Cyrillic letter
        said = [init.get("reveal_label", "")]
        d = post("describe", {})
        if len(d.get("stations", [])) < 13:
            bad.append(f"describe: {len(d.get('stations', []))} stations")
        if "starter_save_available" not in d:
            bad.append("describe: no starter_save_available")
        offered = sorted(s["slot"] for s in d.get("stations", []) if s.get("available") and s.get("embedded"))
        if isinstance(emb, list) and offered != sorted(emb):
            bad.append(f"embedded stations {emb}, but describe offers {offered}")
        info = build.resources()["bundle"]        # a package: what its bundle.json says must be what is inside
        n_all, pack = len(d.get("stations", [])), info.get("stations_pack")
        if pack and emb != [36, 37, 38, 39, 40, 41, 42]:
            bad.append(f"bundle.json says stations_pack, embedded stations are {emb}")
        if not pack and emb and info.get("public"):
            bad.append(f"a public copy with embedded stations {emb} and no stations_pack in bundle.json")
        d = post("describe", {"nds": str(HERE / "page.html")})
        if not d.get("rom") or d["rom"]["ok"]:
            bad.append("a wrong .nds was not refused")
        d_rom = d["rom"]["text"]
        said += [d_rom] + [s.get("genre", "") for s in d.get("stations", [])]
        for text in said:                         # (an "en" answer names no path here, so no letter is excused)
            if lang == "en" and cyr.search(text):
                bad.append(f"an \"en\" answer has Russian text: {text[:60]!r}")
        if lang != "en" and not cyr.search(d_rom):
            bad.append(f"a \"ru\" answer is not Russian: {d_rom[:60]!r}")
        st = post("status", {"since": 0})
        if st.get("running") is not False:
            bad.append("status")
        if post("bye", {}) != {"ok": True} or S.closed_at is None:
            bad.append("bye")
        post("status", {"since": 0})
        if S.closed_at is not None:
            bad.append("a request after bye did not clear it")
        try:
            LOCAL.open(url.replace(TOKEN, "wrong"), timeout=10)
            bad.append("no token check")
        except urllib.error.HTTPError as e:
            if e.code != 403:
                bad.append(f"token check gave {e.code}")
    except Exception as e:
        bad.append(f"{type(e).__name__}: {e}")
    httpd.shutdown()
    for b in bad:
        print("FAILED:", b)
    if not bad:
        print(f"selftest ok: page served ({len(page)} bytes), init / describe ({n_all} stations, embedded "
              f"{emb or 'none'}) / wrong .nds refused ({lang or 'no lang: ru'}: {d_rom[:40]!r}...) / status / bye / "
              f"token check; python {sys.version.split()[0]}")
    return 1 if bad else 0


def is_terminal(stream):
    """a real console.  isatty() alone is true for Windows' NUL (a character device); a console also has a size"""
    if not stream.isatty():
        return False
    try:
        fd = stream.fileno()
    except (AttributeError, OSError, ValueError):   # no descriptor to ask: isatty's word stands
        return True
    try:
        os.get_terminal_size(fd)
        return True
    except (OSError, ValueError):
        return False


def no_console(window, stream=None):
    """nowhere to print: pythonw (no stdout at all), or a program start (--window) without a terminal"""
    stream = sys.stdout if stream is None else stream
    if stream is None:
        return True
    try:
        return bool(window) and not is_terminal(stream)
    except (AttributeError, ValueError):
        return True


def log_to_file(path=None, mode="w"):
    """send what would be printed (and a crash's traceback) to builder.log, written anew (mode "a": added to it -
    a second start must not wipe the running one's lines); False when impossible.  The file is always opened for
    appending (emptied first for "w"): two starts write to it at once, and each line must land at its end"""
    path = Path(path or LOG_FILE)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if mode != "a":
            open(path, "wb").close()
        f = open(path, "a", encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        return False
    sys.stdout = sys.stderr = f
    return True


def show(url, window):
    """open the builder's window: the app window when asked for and possible, else a tab of the default browser.
    Returns the app window's process to wait for, or None"""
    if window:
        proc, opened = start_app_window(app_window_command(url, WINDOW_PROFILE))
        if opened:
            return proc
    try:
        opened = webbrowser.open(url)
    except Exception:                             # webbrowser.Error, or a broken BROWSER setting
        opened = False
    if not opened:
        say("Окно сборщика само не открылось: скопируйте адрес выше в адресную строку браузера.")
    return None


def watch_window(proc, url=None, open_tab=None):
    """wait for the app window's process; its end counts like the page's "bye" (a page that still asks after it
    clears that: the process was not the window after all, and the idle rule takes over).  A process that ended
    without the page ever being fetched was no window at all (a browser that lived past WINDOW_FAIL and showed
    nothing): the default browser's tab is opened instead and the idle rule applies.  open_tab: the tests' own"""
    proc.wait()
    S.watched = False
    if url and not S.page_seen:
        say("Окно сборщика не показало страницу: открывается вкладка браузера.")
        S.last_seen = time.time()
        try:
            opened = (open_tab or webbrowser.open)(url)
        except Exception:
            opened = False
        if not opened:
            say("Окно сборщика само не открылось: скопируйте адрес выше в адресную строку браузера.")
        return
    S.closed_at = time.time()


def main(argv):
    if "--selftest" in argv:
        want = argv[argv.index("--lang") + 1] if "--lang" in argv[:-1] else None
        return selftest(want if want in LANGS else None)
    window = "--window" in argv
    no_open = "--no-open" in argv or os.environ.get(NO_OPEN_ENV) == "1"
    other = find_running()
    if no_console(window):
        log_to_file(mode="a" if other else "w")
    for stream in (sys.stdout, sys.stderr):       # a console that cannot show Russian must not stop the builder
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    if other:                                     # single instance: show the running one's window again
        say("CTW Builder уже запущен: открываю его окно.")
        if not no_open:
            show(other, window)
        return 0
    httpd, url = serve()
    write_running(httpd.server_address[1])
    proc = None
    try:
        say("CTW Builder запущен. Чтобы закончить работу, закройте окно сборщика.")
        say("Страница сборщика:", url)
        if not no_open:
            S.app_window = window
            proc = show(url, window)
            if proc:
                S.watched = True
                threading.Thread(target=watch_window, args=(proc, url), daemon=True).start()
        S.last_seen = tick = time.time()
        while True:
            why = None
            try:
                while not why:
                    time.sleep(0.5)
                    now = time.time()
                    if now - tick > 10:           # the computer slept: that is not the page being silent
                        S.last_seen = now
                    tick = now
                    why = should_quit(now, S)
            except KeyboardInterrupt:
                why = "quit"
            if not S.running:
                break
            # closed during a build: stop it, let it remove its temporary files
            say("Окно закрыто во время сборки: сборка останавливается.")
            try:
                if not stop_build(STOP_WAIT):
                    say("Сборка не остановилась за отведённое время.")
            except KeyboardInterrupt:
                why = "quit"
            if not came_back(why, S):
                break
            # a window was opened again during that wait (a second start): it must not be left with a dead page
            say("Окно сборщика открыто снова: сборщик продолжает работу.")
            S.last_seen = tick = time.time()
        if why != "quit":
            say("Окно сборщика закрыто." if why == "closed" else "Страница сборщика давно не отвечает.")
    finally:
        remove_running()
        httpd.shutdown()
        if proc and proc.poll() is None:          # the builder ended first: its window would show a dead page
            try:
                proc.terminate()
            except OSError:
                pass
    say("CTW Builder завершил работу.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
