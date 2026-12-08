"""`ctw.py api`: the Mac app's way into the builder (builder/macapp/Engine.swift runs `python3 -I -B -u ctw.py api`).
One JSON request on the first line of stdin, JSON Lines on stdout, exit code 0 = ok, 1 = the request failed,
2 = a bad request.  Every line is an object with "t":

    {"cmd": "env"}         -> {"t": "result", "ok": true, "data": {python, python_path, tag, app, tools: {makerom,
                              bannertool, ffmpeg, dspenc: bool}, ffmpeg_arch, rosetta_needed, rosetta_ok,
                              embedded_stations: [slot..], default_out, os, machine, public, encrypted_ok,
                              stations_pack, rom_delta, mod_page}}
                              (ffmpeg_arch / rosetta_*: macOS only - elsewhere [], false, true; os: sys.platform;
                              machine: "arm64" or "x86_64" whatever the system calls it, machine();
                              public: bundle.json says this copy may be given away; encrypted_ok: rom_delta.bin
                              is here, so an encrypted dump is taken too - else decrypted dumps only;
                              stations_pack: bundle.json says the embedded stations are the stations pack of a
                              package, stationpack.py; rom_delta: bundle.json says rom_delta.bin was put into
                              this public package (--rom-delta); mod_page: the radio mod's web page)
    {"cmd": "describe", nds, iso, mod, dsp, stations, test, starter_save, out}
                           -> {"t": "result", "ok": true, "data": build.describe() + {"estimate": build.estimate()}}
                              (estimate.name: the .cia name a build would get now, never an existing one;
                              starter_save_available: the 100 % save is in the builder, the window may offer it)
    {"cmd": "build", ...the same fields, tag, keep_work, jobs, "lifeline": bool}
                           -> {"t": "log", "text"} / {"t": "progress", "frac", "text"} ... then
                              {"t": "result", "ok": true, "data": build.run()'s result (cia, name, txt, notes..)
                              + notes_all: {"ru": [..], "en": [..]}} or
                              {"t": "error", "text", "cancelled": bool, "internal": bool} (a build's own refusal
                              also has texts: {"ru", "en"}: the window re-picks after a language switch)

An old "kind" key (the 'small' kind was removed 2026-12-05) is ignored: one self-contained .cia always.

Every request may carry "lang": "ru" | "en" (absent = "ru"): the language of every text for the user that comes
back (describe's checks and station genres; a build's log / progress lines, error, result notes, and the memo
.txt next to the .cia).  i18n.py holds the table; to change the language of texts already shown, ask again.

Stop: a line "cancel" on stdin, or SIGTERM (NSTask.terminate): the build ends at its next step, running ffmpeg /
dspenc pairs are terminated at once (audio.terminate_all), build.run's cleanup removes the temporary files.
"lifeline": stdin reaching its end also means stop - the app keeps the pipe open, so a crashed or force-quit app
does not leave a build converting music for minutes.  Without it (a request piped in by hand) the end of stdin
means nothing.

The output is ASCII (json ensure_ascii): the app's python may start with no locale (Finder gives none), and the
paths and Russian texts then still arrive intact.  While a request runs, sys.stdout points at stderr, so a stray
print() of a library cannot break the stream; the app shows stderr in its log."""
import json
import os
import platform
import signal
import subprocess
import sys
import threading
import traceback
from pathlib import Path

from . import audio, build
from .i18n import LANGS, tr

CPU_X86_64, CPU_ARM64 = 0x01000007, 0x0100000C


class Stream:
    """JSON Lines onto the real stdout, one writer at a time (audio threads log too)"""

    def __init__(self, f):
        self.f, self.lock = f, threading.Lock()

    def emit(self, **obj):
        line = (json.dumps(obj, ensure_ascii=True) + "\n").encode("ascii")
        with self.lock:
            try:
                self.f.write(line)
                self.f.flush()
            except (BrokenPipeError, ValueError):   # the app is gone; the lifeline stops the build
                pass


class Lines:
    """lines of stdin read with os.read: the watcher thread must not hold the BufferedReader's lock - at
    interpreter exit a daemon thread blocked in sys.stdin.buffer aborts python ("could not acquire lock for
    <stdin> at interpreter shutdown", exit code 6 after a finished build, 2026-12-03)"""

    def __init__(self, fd=0):
        self.fd, self.buf = fd, b""

    def readline(self):
        while b"\n" not in self.buf:
            try:
                chunk = os.read(self.fd, 4096)
            except OSError:
                chunk = b""
            if not chunk:
                line, self.buf = self.buf, b""
                return line
            self.buf += chunk
        line, _, self.buf = self.buf.partition(b"\n")
        return line + b"\n"


def macho_archs(path):
    """the CPU types of a Mach-O file (thin or universal) as names, empty when it is not one"""
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
    except OSError:
        return []
    names = {CPU_X86_64: "x86_64", CPU_ARM64: "arm64"}
    if head[:4] in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe"):
        return [names.get(int.from_bytes(head[4:8], "little"), "other")]
    if head[:4] == b"\xca\xfe\xba\xbe":
        n = int.from_bytes(head[4:8], "big")
        return [names.get(int.from_bytes(head[8 + 20 * i:12 + 20 * i], "big"), "other") for i in range(min(n, 8))]
    return []


def machine(name=None):
    """the CPU as one of two names: "arm64" (macOS says arm64, Linux aarch64, Windows ARM64) or "x86_64"
    (x86_64, Windows AMD64); anything else as the system gives it, lower case"""
    m = (platform.machine() if name is None else name).lower()
    return {"aarch64": "arm64", "arm64": "arm64", "amd64": "x86_64", "x86_64": "x86_64", "x64": "x86_64"}.get(m, m)


def rosetta_ok():
    """Rosetta is installed: an x86_64 program starts (no dialog: arch just fails without it)"""
    try:
        return subprocess.run(["/usr/bin/arch", "-x86_64", "/usr/bin/true"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def env():
    res = build.resources()
    tools = {k: Path(res[k]) for k in ("makerom", "bannertool", "ffmpeg", "dspenc")}   # with .exe on Windows
    mac = sys.platform == "darwin"                 # Mach-O and Rosetta are macOS matters only
    arch = macho_archs(res["ffmpeg"]) if mac else []
    # the bundled ffmpeg is the x86_64 evermeet build (docs/BUILDER.md): on Apple silicon it needs Rosetta
    needed = mac and machine() == "arm64" and bool(arch) and "arm64" not in arch
    slots = build.embedded_slots(res)
    return {"python": sys.version.split()[0], "python_path": sys.executable, "tag": build.default_tag(res),
            "app": res["app"], "tools": {k: p.is_file() for k, p in tools.items()}, "ffmpeg_arch": arch,
            "rosetta_needed": needed, "rosetta_ok": (not needed) or rosetta_ok(), "embedded_stations": slots,
            "default_out": build.default_out(), "os": sys.platform, "machine": machine(),
            "public": bool(res["bundle"].get("public")), "encrypted_ok": build.encrypted_ok(),
            "stations_pack": bool(res["bundle"].get("stations_pack")),
            "rom_delta": bool(res["bundle"].get("rom_delta")), "mod_page": audio.MOD_PAGE}


def describe(req):
    opts = build.options_from_dict(req)
    d = build.describe(opts)
    d["estimate"] = build.estimate(opts, d)
    return d


def run_build(req, out, stdin):
    cancel = threading.Event()

    def stop(*_a):
        cancel.set()
        audio.terminate_all()

    signal.signal(signal.SIGTERM, stop)

    def watch():
        while True:
            line = stdin.readline()
            if not line:
                break
            if line.strip() == b"cancel":
                stop()
        if req.get("lifeline"):
            stop()
    threading.Thread(target=watch, daemon=True).start()

    try:
        result = build.run(build.options_from_dict(req), log=lambda s: out.emit(t="log", text=s),
                           progress=lambda f, s: out.emit(t="progress", frac=round(f, 4), text=s),
                           cancelled=cancel.is_set)
    except build.BuildError as e:
        out.emit(t="error", text=e.text(req.get("lang")), texts={l: e.text(l) for l in LANGS},
                 cancelled=cancel.is_set(), internal=False)      # texts: the window may switch language later
        return 1
    out.emit(t="result", ok=True, data=dict(result, notes_all={l: build.result_notes(result, l) for l in LANGS}))
    return 0


def main():
    """the `ctw.py api` command; returns the exit code"""
    out = Stream(os.fdopen(os.dup(sys.stdout.fileno()), "wb"))
    sys.stdout = sys.stderr
    stdin = Lines()
    try:
        req = json.loads(stdin.readline().decode("utf-8") or "null")
    except (ValueError, UnicodeDecodeError) as e:
        out.emit(t="error", text=f"bad request: {e}", cancelled=False, internal=True)
        return 2
    if not isinstance(req, dict) or req.get("cmd") not in ("env", "describe", "build"):
        out.emit(t="error", text="bad request: want {\"cmd\": \"env\" | \"describe\" | \"build\", ...}",
                 cancelled=False, internal=True)
        return 2
    try:
        if req["cmd"] == "env":
            out.emit(t="result", ok=True, data=env())
            return 0
        if req["cmd"] == "describe":
            out.emit(t="result", ok=True, data=describe(req))
            return 0
        return run_build(req, out, stdin)
    except Exception as e:                          # a bug of ours: say so in the window, details on stderr
        traceback.print_exc(file=sys.stderr)
        out.emit(t="error", text=tr("Внутренняя ошибка сборщика: {kind}: {e}", req.get("lang"),
                                    kind=type(e).__name__, e=e), cancelled=False, internal=True)
        return 1
