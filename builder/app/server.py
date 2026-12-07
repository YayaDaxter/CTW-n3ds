"""CTW Builder - the browser window of the builder (started by 'CTW Builder.command' on macOS, 'CTW Builder.bat'
on Windows, ctw-builder.sh on Linux).  On a Mac it is the dev fallback since 2026-12-03 (the user's window there is
the Mac app, `ctw.py app`, builder/macapp/); on Windows and Linux it is the builder's window.

Why a page in the browser and not Tk: the Python most Macs have for `python3` (pyenv, Homebrew, python.org without
Tk) often has no tkinter (this project's Mac: "No module named '_tkinter'"), and Apple's /usr/bin/python3 carries
the deprecated Tk 8.5.  So the window is a local page: this script serves it on 127.0.0.1 (a random port, a
random token in the address; nothing leaves the computer, nothing is reachable from the network), opens it in
the default browser (the webbrowser module), and runs the build (ctwbuild/build.py) in a thread.  File and folder
pickers are the system's own dialogs, each a short-lived child process (pick_command): osascript 'choose file'
on macOS, a PowerShell System.Windows.Forms dialog on Windows, zenity or kdialog on Linux.  Where there is none
(a Linux without both) the page hides its "choose" buttons and the path is pasted into the field, which works
on every system anyway.  No tkinter anywhere, for the same reason.

Per system (all pure functions of a platform argument, so the tests cover the other systems' branches):
    settings_path    macOS ~/Library/Application Support/CTW Builder, Windows %APPDATA%/CTW Builder,
                     Linux $XDG_CONFIG_HOME/ctw-builder or ~/.config/ctw-builder  (settings.json)
    pick_command     the picker's command line, or None
    reveal_command   show the finished .cia: open -R / explorer /select, / xdg-open of its folder

    python3 -I app/server.py              start, open the browser
    python3 -I app/server.py --no-open    start, print the address only
    python3 -I app/server.py --selftest   start, fetch the page and the station list through HTTP, exit 0 / 1

Standard library only.  All texts for the user are Russian (page.html)."""
import json
import os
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
from ctwbuild import build, no_window   # noqa: E402

TOKEN = secrets.token_urlsafe(16)
IDLE_QUIT = 180                                   # seconds without the page asking -> the server stops
APP_NAME = "CTW Builder"

# what each picker asks: (folder?, the dialog's title, file patterns)
PICK = {
    "nds": (False, "Файл игры GTA Chinatown Wars для Nintendo DS (.nds)", ("*.nds", "*.zip")),
    "iso": (False, "Образ PSP-версии GTA Chinatown Wars (.iso или .cso)", ("*.iso", "*.cso")),
    "dsp": (False, "Файл dspfirm.cdc с SD-карты вашей консоли (папка 3ds)", ("*.cdc",)),
    "mod": (True, "Папка радио-мода (в ней лежат файлы .at3)", ()),
    "out": (True, "Папка, куда положить готовый .cia", ()),
}
NO_PICKER = ("На этом компьютере нет программы для окна выбора файлов (zenity или kdialog). Вставьте полный путь "
             "в поле и нажмите Enter.")
LAUNCHER = {"darwin": "CTW Builder.command", "win32": "CTW Builder.bat"}       # else ctw-builder.sh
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


def _ps_quote(text):
    return "'" + text.replace("'", "''") + "'"


def powershell_script(kind):
    """the PowerShell lines of a Windows picker: a System.Windows.Forms dialog over a topmost owner (else it opens
    behind the browser), the chosen path written as UTF-8 (the console code page would spoil Cyrillic names).
    No double quote in it: the whole script is one argument of powershell.exe"""
    folder, title, patterns = PICK[kind]
    head = ("Add-Type -AssemblyName System.Windows.Forms; "
            "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false; "
            "$o = New-Object System.Windows.Forms.Form; $o.TopMost = $true; ")
    if folder:
        return (head + "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
                f"$d.Description = {_ps_quote(title)}; $d.ShowNewFolderButton = $true; "
                "if ($d.ShowDialog($o) -eq [System.Windows.Forms.DialogResult]::OK) "
                "{ [Console]::Out.Write($d.SelectedPath) }")
    pat = ";".join(patterns)
    flt = f"{pat}|{pat}|Все файлы (*.*)|*.*"
    return (head + "$d = New-Object System.Windows.Forms.OpenFileDialog; "
            f"$d.Title = {_ps_quote(title)}; $d.Filter = {_ps_quote(flt)}; $d.CheckFileExists = $true; "
            "if ($d.ShowDialog($o) -eq [System.Windows.Forms.DialogResult]::OK) "
            "{ [Console]::Out.Write($d.FileName) }")


def pick_command(kind, platform=None, which=shutil.which):
    """the command line that shows the system's picker for kind and prints the chosen path, or None when this
    system has no picker we can start (the page then asks for the path in the field).  platform: sys.platform
    style; which(name) -> path or None (the tests give their own)"""
    if kind not in PICK:
        return None
    platform = platform or sys.platform
    folder, title, patterns = PICK[kind]
    if platform == "darwin":
        ask = f'choose {"folder" if folder else "file"} with prompt "{title}"'
        return ["/usr/bin/osascript", "-e", "tell me to activate", "-e", f"POSIX path of ({ask})"]
    if platform == "win32":
        ps = which("powershell") or which("pwsh")
        if not ps:
            return None
        return [ps, "-NoProfile", "-STA", "-Command", powershell_script(kind)]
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
        self.error = None
        self.cancel = False
        self.last_seen = time.time()
        self.quit = False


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


def options(d):
    # the page's fields only (no tag / keep_work / jobs from a page); shared with the Mac app's ctw.py api
    return build.options_from_dict({k: d.get(k) for k in ("nds", "out", "iso", "mod", "dsp", "stations",
                                                           "test", "starter_save")})


def pick(kind):
    if kind not in PICK:
        return {"path": None}
    cmd = pick_command(kind)
    if not cmd:                                   # "manual": the page puts the cursor into the field instead
        return {"path": None, "manual": True, "error": NO_PICKER}
    try:
        r = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=600,
                           stdin=subprocess.DEVNULL, **no_window())
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"path": None, "manual": True,
                "error": f"Не удалось открыть окно выбора ({e}). Вставьте путь в поле вручную."}
    path = clean_path(r.stdout, folder=PICK[kind][0])
    if not path and sys.platform == "win32" and (r.stderr or "").strip():
        # PowerShell could not show the dialog (blocked by a policy or an antivirus): that is not "cancelled"
        return {"path": None, "manual": True,
                "error": "Окно выбора не открылось (" + r.stderr.strip()[-200:] + "). Вставьте полный путь в поле вручную."}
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
            S.error = str(e)
            S.log.append("ОШИБКА: " + str(e))
    except Exception as e:                        # a bug of ours: show it, do not die silently
        with S.lock:
            S.error = f"Внутренняя ошибка сборщика: {type(e).__name__}: {e}"
            S.log.append("ОШИБКА: " + S.error)
    finally:
        with S.lock:
            S.running = False


def api(name, d):
    if name == "init":
        res = build.resources()
        return {"settings": load_settings(), "tag": build.default_tag(res),
                "has_music_tools": Path(res["ffmpeg"]).is_file() and Path(res["dspenc"]).is_file(),
                "default_out": build.default_out(), "os": sys.platform, "pickers": has_picker(),
                "launcher": LAUNCHER.get(sys.platform, "ctw-builder.sh"),
                "reveal_label": REVEAL_LABEL.get(sys.platform, "Открыть папку с .cia")}
    if name == "pick":
        return pick(d.get("kind"))
    if name == "describe":
        return build.describe(options(d))
    if name == "start":
        with S.lock:
            if S.running:
                return {"ok": False, "error": "Сборка уже идёт."}
            S.log, S.progress, S.phase, S.result, S.error, S.cancel = [], 0.0, "", None, None, False
            S.running = True
        save_settings({k: d.get(k) for k in ("nds", "iso", "mod", "dsp", "out", "stations", "test",
                                                   "starter_save")})
        threading.Thread(target=worker, args=(d,), daemon=True).start()
        return {"ok": True}
    if name == "status":
        with S.lock:
            since = int(d.get("since") or 0)
            return {"running": S.running, "progress": S.progress, "phase": S.phase, "log": S.log[since:],
                    "next": len(S.log), "result": S.result, "error": S.error}
    if name == "cancel":
        S.cancel = True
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
        if not self._ok_host() or self.path != f"/{TOKEN}/":
            return self._send(403, b"forbidden", "text/plain")
        S.last_seen = time.time()
        page = (HERE / "page.html").read_text(encoding="utf-8").replace("__TOKEN__", TOKEN)
        self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")

    def do_POST(self):
        prefix = f"/{TOKEN}/api/"
        if not self._ok_host() or not self.path.startswith(prefix):
            return self._send(403, b"forbidden", "text/plain")
        S.last_seen = time.time()
        try:
            n = int(self.headers.get("Content-Length") or 0)
            d = json.loads(self.rfile.read(n).decode("utf-8")) if 0 < n < (1 << 20) else {}
            out = api(self.path[len(prefix):], d if isinstance(d, dict) else {})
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


def selftest():
    httpd, url = serve()
    bad = []

    def post(name, d):
        req = urllib.request.Request(url + "api/" + name, data=json.dumps(d).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))

    try:
        with urllib.request.urlopen(url, timeout=10) as r:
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
        d = post("describe", {})
        if len(d.get("stations", [])) < 13:
            bad.append(f"describe: {len(d.get('stations', []))} stations")
        if "starter_save_available" not in d:
            bad.append("describe: no starter_save_available")
        d = post("describe", {"nds": str(HERE / "page.html")})
        if not d.get("rom") or d["rom"]["ok"]:
            bad.append("a wrong .nds was not refused")
        st = post("status", {"since": 0})
        if st.get("running") is not False:
            bad.append("status")
        try:
            urllib.request.urlopen(url.replace(TOKEN, "wrong"), timeout=10)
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
        print(f"selftest ok: page served ({len(page)} bytes), init / describe ({len(d['stations'])} stations) / "
              f"wrong .nds refused / status / token check; python {sys.version.split()[0]}")
    return 1 if bad else 0


def main(argv):
    if "--selftest" in argv:
        return selftest()
    for stream in (sys.stdout, sys.stderr):       # a console that cannot show Russian must not stop the builder
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    httpd, url = serve()
    print("CTW Builder запущен. Не закрывайте это окно, пока идёт сборка.")
    print("Страница сборщика:", url)
    if "--no-open" not in argv:
        try:
            opened = webbrowser.open(url)
        except Exception:                         # webbrowser.Error, or a broken BROWSER setting
            opened = False
        if not opened:
            print("Браузер сам не открылся: скопируйте адрес выше в адресную строку браузера.")
    try:
        while not S.quit:
            time.sleep(1)
            if not S.running and time.time() - S.last_seen > IDLE_QUIT:
                print("Страница закрыта - сборщик завершил работу.")
                break
    except KeyboardInterrupt:
        pass
    httpd.shutdown()
    print("Это окно можно закрыть.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
