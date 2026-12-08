"""`ctw.py app OUT [--public --tools DIR --python DIR [--licenses DIR]] [--dmg]`: the Mac application - a real
window instead of Terminal + browser (the user's request, 2026-12-03).  Writes

    OUT/CTW Builder.app
        Contents/MacOS/CTW Builder        the SwiftUI window (builder/macapp/*.swift), arm64, macOS 12+
        Contents/Helpers/                 makerom, bannertool, dspenc, ffmpeg (ad-hoc signed copies)
        Contents/Resources/engine/        ctw.py, ctwbuild/, profiles/, data/ (recipe, rsf, icons, our ELF,
                                          rom_delta.bin, romhot_seed.bin, seed_save_100.sav when they are in
                                          builder/data, bundle.json) - the window runs `python3 -I -B -u
                                          engine/ctw.py api` (ctwbuild/api.py)
        Contents/Resources/stations/      the radio mod's .at3 files of the chosen stations, unchanged, + index.json
        Contents/Resources/AppIcon.icns   our own drawing (Icon.swift; nothing from the ROM)
        Contents/Resources/python/        --public: a relocatable CPython (bin/python3), pruned, every Mach-O signed
        Contents/Resources/licenses/      --public: the --licenses folder + the Python tree's own licence
    OUT/ПРОЧТИ.txt, OUT/BUILDER_RU.md   how to start it, what is inside, privacy - private builds only
    OUT/CTW-Builder-TAG.zip             with --zip (ditto, keeps the signature)
    OUT/CTW-Builder-TAG-mac.dmg         with --dmg: UDZO, the volume holds the app and a link to the Applications
                                        folder, nothing else

Why these choices (docs/BUILDER.md, "The Mac app"):
- arm64 only: makerom, bannertool and dspenc are arm64-only, so an x86_64 slice would not help an Intel Mac.
- The mod's .at3 files go in as they are (option A of the 2026-12-03 study): ATRAC3plus at 33 kb/s is as small as
  HE-AAC / Opus at that quality, and .ctwa (DSP-ADPCM) would be 3 times bigger and barely compresses.  Each copy's
  SHA-1 and size must equal the entry in profiles/mod.local.json (MOD_ID: private, kept on the developer's computer,
  never exported) - so the app carries exactly the recorded copy of the mod.  Without that file only
  `--stations none` works: an app without embedded stations (the user of the app gives a mod folder in its window).
- Python: the engine is the same standard-library package; the window looks for a python3 >= 3.9 (Apple's from the
  Command Line Tools first) and offers `xcode-select --install` when there is none (Engine.swift).
- -B: python must not write __pycache__ into the signed bundle (codesign --verify would fail after the first run).
- Ad-hoc signature (codesign -s -): no "damaged" message; a quarantined copy still needs "Open Anyway".

Without --public the app is PRIVATE like the release folder: rom_delta.bin (game-derived), a GPL ffmpeg without its
source offer, and the third-party mod audio.  Never publish that app or its zip.

--public: an app that may be given away (the CI makes it; public/.github/workflows/build.yml).
- No rom_delta.bin (except --rom-delta FILE, below), no seed_save_100.sav; romhot_seed.bin stays.  --mod and
  --stations other than none are refused: the only mod audio a public app may carry is the embedded stations pack, --stations-pack DIR_OR_TAR
  (stationpack.py: the seven base stations a36..a42, whole by its own index.json, -> Contents/Resources/stations
  like the private app's; bundle.json "stations_pack": true).  Third-party music: for packages given out while the
  repository is private only - leave the option out and the app has no music of the mod.
  OUT gets the app (and the .dmg / .zip asked for) only: no text files next to it.
- --rom-delta FILE: the ROM delta (rom_delta.bin, 2 KB made from the game's data; rom.read_delta checks it before
  anything is written) goes to Contents/Resources/engine/data/rom_delta.bin, bundle.json says "rom_delta": true,
  the leak check accepts exactly that file at exactly that place, and the app takes an encrypted dump too (the
  window's own selftest then expects encrypted_ok).  Game-derived: for packages given out while the repository is
  private only.
- The four tools come from --tools DIR only, never from the project: each must be an arm64 Mach-O that loads
  system libraries only; an ffmpeg whose configure line has a bundle.FFMPEG_NOT_FREE flag is refused.
- --python DIR: a relocatable CPython tree (bin/python3 inside; e.g. a python-build-standalone "install_only"
  archive unpacked) is copied to Contents/Resources/python with its symlinks, without what the engine never
  imports (PY_PRUNE and python_ignore) and without any .pyc.
- Signing, innermost first: every Mach-O of the Python tree (found by its magic number: lib-dynload/*.so, the
  .dylib files, then the real bin/python3.X) right after the copy, so that bundle.json's python.sha256 is the
  hash of the file that ships; later the helpers, then the app (which seals Resources).  A Mach-O among the
  resources is sealed as a plain file hash, so it must be signed before the app, never after.
- Checks before signing: bundle.private_left (any hit stops; the pack's own folder is the one exception when
  --stations-pack was given), bundle.leaks (a home / volume path anywhere outside
  the Python tree stops; inside that tree only this computer's own folders stop - the tree may name its builder's).
- After signing (private builds too): codesign --verify --strict --deep, the app's own --selftest (public: with
  --require-bundled-python, and its output must name Contents/Resources/python/bin/python3), no __pycache__ made
  by that run, codesign --verify again."""
import datetime
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import api, audio, bundle, rom, stationpack

B = Path(__file__).resolve().parents[1]                    # builder/
ROOT = B.parent
SRC = B / "macapp"
APP = "CTW Builder.app"
EXE = "CTW Builder"
TARGET = "arm64-apple-macos12.0"
MOD_ID = B / "profiles" / "mod.local.json"                 # {"dir": folder in the project, "files": [{file, size, sha1}]}
ENGINE_FILES = ["ctw.py", "profiles/default.json", "data/prep_recipe.json", "data/ctw.rsf"]
SKIP = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")
PY_REL = "Contents/Resources/python"
ELF_REL = "Contents/Resources/engine/data/ctw-port.elf"   # its debug info names where devkitPro built its libraries
# left out of the bundled Python: {folder relative to the tree ("3" stands for lib/python3.X): name patterns}
PY_PRUNE = {
    ".": ("include", "share"),
    "lib": ("pkgconfig", "tcl*", "tk*", "itcl*", "thread*", "tdbc*", "libtcl*", "libtk*"),
    "3": ("test", "idlelib", "tkinter", "turtledemo", "ensurepip"),
    "3/site-packages": ("pip", "pip-*", "pip_*"),
    "3/config-*": ("libpython*.a",),
    "3/lib-dynload": ("_tkinter*",),
}
SYSTEM_LIBS = ("/usr/lib/", "/System/Library/")            # what a helper may load: it is one file in Helpers
COPYRIGHT_PRIVATE = "Только для личного использования. Не выкладывать и не передавать."
COPYRIGHT_PUBLIC = "Сборщик порта GTA Chinatown Wars для New 3DS. Готовый файл .cia - только для личного использования."
# the same two lines in English: Info.plist's own value (development region en); the Russian ones go to ru.lproj
COPYRIGHT_PRIVATE_EN = "For personal use only. Not to be uploaded or given away."
COPYRIGHT_PUBLIC_EN = ("A builder of the GTA Chinatown Wars port for the New 3DS. The finished .cia file is for "
                       "personal use only.")

README_RU = """CTW Builder - программа для Mac, которая собирает порт GTA Chinatown Wars для New 3DS
Версия сборщика: {tag}, собрана {made}.

КАК ЗАПУСТИТЬ
Дважды щёлкните «CTW Builder». Откроется окно программы. Терминал и браузер не нужны.
Программу можно перенести в папку «Программы» или оставить здесь.

Если macOS пишет, что не может проверить программу или открыть её:
  Системные настройки -> Конфиденциальность и безопасность -> внизу «Всё равно открыть» (Open Anyway) -> ввести
  пароль. Это нужно один раз. Так бывает, если программа пришла через браузер, AirDrop или мессенджер.
Если macOS спрашивает, можно ли программе открыть папку «Загрузки», «Документы», «Рабочий стол» или флешку -
нажмите «Разрешить»: программа читает оттуда ваши файлы игры и кладёт туда результат.
Если программа просит «инструменты командной строки» (Command Line Tools) - нажмите «Установить» и дождитесь
конца установки (это программа Apple, около 1-2 ГБ), потом запустите CTW Builder снова.
Если для музыки просит Rosetta - нажмите кнопку в окне программы (это тоже программа Apple).
Подробная инструкция - в файле BUILDER_RU.md.

ЧТО НУЖНО ОТ ВАС
- файл игры .nds: GTA Chinatown Wars для Nintendo DS, Европа (YGXP), ревизия 0 - обязательно;
- образ PSP-версии .iso - по желанию (музыка лучшего качества и 6 станций PSP);
- dspfirm.cdc с вашей консоли - по желанию (звуковая прошивка).
{stations}
Игры и образа PSP в программе нет и быть не должно: она берёт их только из ваших файлов.

СКОЛЬКО МЕСТА
Программа сама считает, сколько места нужно на время сборки и сколько займёт результат, и показывает это перед
сборкой. После сборки она удаляет все временные файлы: в папке результата остаётся только .cia и памятка .txt.
Прежние сборки в этой папке не перезаписываются: новая получает другое имя (например «... (2).cia»).

ЧТО ПОЛУЧАЕТСЯ
Один файл .cia - готовая игра, всё внутри. Сохранение игра хранит внутри себя: если удалить игру, оно
удалится. Перед удалением сохраните его на карту: в игре меню ZL+ZR -> Export save to SD (3ds/ctw_save/ctw.sav).

ЧТО ВНУТРИ
Наше: окно программы, сборщик (Contents/Resources/engine), значок, dspenc.
Не наше (чужие программы и файлы, лежат как есть):
- makerom - Project_CTR (3DSGuy), лицензия MIT;
- bannertool - Steveice10, лицензия MIT;
- ffmpeg - FFmpeg, сборка под лицензией GPL (x86_64, на Mac с Apple Silicon работает через Rosetta);
- музыка станций - файлы радио-мода (Contents/Resources/stations), без изменений.
Особый файл: rom_delta.bin - сделан из данных игры (2 КБ), нужен, чтобы принимать «обычный» дамп.
Ещё два файла сборщика: romhot_seed.bin (карта прогрева, вкладывается в каждую сборку: первый запуск быстрее) и
seed_save_100.sav (тестовое сохранение для галочки «Начать с тестового сохранения»; есть не в каждой копии).

НЕ ВЫКЛАДЫВАТЬ В ИНТЕРНЕТ И НЕ ПЕРЕДАВАТЬ: эта программа - только для вашего Mac. В ней чужая музыка мода,
rom_delta.bin и чужой ffmpeg, а всё, что она делает (.cia, памятка .txt), сделано из вашей копии игры.
"""


class AppError(Exception):
    pass


def _run(cmd, what, cwd=None, timeout=None, out_only=False):
    """run cmd, AppError on a failure; returns its stdout and stderr together (out_only: stdout alone - for a
    line that is parsed)"""
    try:
        r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, cwd=cwd, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise AppError(f"{what}: no end after {timeout} s")
    except OSError as e:
        raise AppError(f"{what}: cannot start {cmd[0]}: {e}")
    if r.returncode:
        raise AppError(f"{what} failed ({r.returncode}): {(r.stderr or r.stdout).strip()[-2000:]}")
    return (r.stdout if out_only else r.stdout + r.stderr).strip()


def _sha1(p):
    h = hashlib.sha1()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def mod_identity():
    """the private record of the radio mod (MOD_ID), or None where it is not kept (a public checkout)"""
    return json.loads(MOD_ID.read_text(encoding="utf-8")) if MOD_ID.is_file() else None


def station_files(which, mod=None):
    """[(catalog entry, source Path, MOD_ID file entry)] of the mod stations to embed; every file is checked
    against MOD_ID's files (size + SHA-1), so the app carries the recorded copy of the mod only"""
    if which == "none":
        return []
    prof = audio.load_profile(B / "profiles" / "default.json")
    m = mod_identity()
    if not m:
        raise AppError(f"--stations {which}: {MOD_ID.name} is not here (the record of the mod files an app may "
                       f"embed; it is kept on the developer's computer only) - use --stations none")
    folder = Path(mod) if mod else ROOT / m["dir"]
    have = audio.mod_files(folder)
    want = {f["file"].rsplit(".", 1)[0].upper(): f for f in m["files"]}
    out = []
    for s in audio.catalog(prof):
        if s["source"] != "mod" or (which == "default" and not s["default"]):
            continue
        key = s["file"].upper()
        if key not in have:
            raise AppError(f"{folder}: the mod file {s['file']}.at3 of station a{s['slot']} {s['name']} is missing "
                           f"(--mod DIR, or --stations none)")
        p, ref = have[key], want.get(key)
        if not ref:
            raise AppError(f"{s['file']}.at3 is not in {MOD_ID.name}: nothing to check it against")
        if p.stat().st_size != ref["size"] or _sha1(p) != ref["sha1"]:
            raise AppError(f"{p}: size / SHA-1 differ from {MOD_ID.name} ({ref['size']} bytes, "
                           f"{ref['sha1']}): not the recorded copy of the mod")
        out.append((s, p, ref))
    return out


def macho_kind(path):
    """what a file is for codesign: "code" (a Mach-O executable, dylib or bundle; any universal file), "object"
    (another Mach-O: a .o), "" (not a Mach-O)"""
    try:
        with open(path, "rb") as f:
            head = f.read(16)
    except OSError:
        return ""
    if head[:4] == b"\xca\xfe\xba\xbe":
        return "code" if 0 < int.from_bytes(head[4:8], "big") <= 8 else ""     # 0xCAFEBABE is a Java class too
    if len(head) == 16 and head[:4] in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe"):
        return "code" if int.from_bytes(head[12:16], "little") in (2, 6, 8) else "object"
    return ""


def foreign_libs(path):
    """the libraries a Mach-O loads that are not the system's (otool -L); [] where there is no otool"""
    if not Path("/usr/bin/otool").is_file():
        return []
    text = _run(["/usr/bin/otool", "-L", path], f"otool -L {Path(path).name}")
    libs = [ln.strip().split(" (")[0] for ln in text.splitlines() if ln.startswith("\t")]
    return sorted({x for x in libs if not x.startswith(SYSTEM_LIBS)})


def public_tools(tools_dir):
    """{name: Path} of the four programs of a public app, from --tools DIR only; AppError names every problem"""
    if not tools_dir:
        raise AppError("--public needs --tools DIR: a folder with makerom, bannertool, dspenc and ffmpeg built for "
                       "arm64 macOS (a public app never takes the project's own tools)")
    d = Path(tools_dir).expanduser().resolve()
    if not d.is_dir():
        raise AppError(f"--tools {tools_dir}: no such folder")
    got, bad = {}, []
    for name in bundle.TOOLS:
        p = d / name
        if not p.is_file():
            bad.append(f"{p} is missing")
            continue
        archs = api.macho_archs(p)
        if not archs:
            bad.append(f"{p} is not a Mach-O program (a script or a program of another system)")
            continue
        if "arm64" not in archs:
            bad.append(f"{p} is built for {', '.join(archs)}: an arm64 program is needed")
            continue
        flags = bundle.not_free(p) if name == "ffmpeg" else []
        if flags:
            bad.append(f"{p} was configured with {', '.join(flags)}: only a plain LGPL v2.1 ffmpeg goes into a "
                       f"public app")
            continue
        try:
            libs = foreign_libs(p)
        except AppError as e:
            bad.append(str(e))
            continue
        if libs:
            bad.append(f"{p} loads {', '.join(libs)}: a helper must need the system's libraries only")
            continue
        got[name] = p
    if bad:
        raise AppError("--tools: " + "; ".join(bad))
    return got


def python_ignore(src):
    """shutil.copytree's ignore for the Python tree src: PY_PRUNE, every __pycache__ / .pyc, bin/ keeps python* only"""
    src = os.path.abspath(str(src))

    def ignore(folder, names):
        rel = os.path.relpath(os.path.abspath(folder), src).replace(os.sep, "/")
        parts = rel.split("/")
        if len(parts) >= 2 and parts[0] == "lib" and fnmatch.fnmatch(parts[1], "python3*"):
            rel = "/".join(["3"] + parts[2:])
        pats = [p for key, ps in PY_PRUNE.items() if fnmatch.fnmatch(rel, key) for p in ps]
        drop = {n for n in names if n in ("__pycache__", ".DS_Store") or n.endswith((".pyc", ".pyo"))
                or any(fnmatch.fnmatch(n, p) for p in pats)}
        if rel == "bin":                                    # pip, idle, 2to3, pydoc, python3-config: not ours to run
            drop |= {n for n in names if not re.fullmatch(r"python(3(\.\d+)?)?", n)}
        return drop
    return ignore


def python_source(src):
    """--python DIR as a resolved Path, checked without running it: bin/python3 and the standard library
    (lib/python3.X/os.py) inside, an arm64 Mach-O"""
    if not src:
        raise AppError("--public needs --python DIR: an unpacked relocatable CPython for arm64 macOS (the folder "
                       "that holds bin/python3), e.g. python-build-standalone's install_only archive")
    src = Path(src).expanduser().resolve()
    if not (src / "bin" / "python3").exists():
        raise AppError(f"--python {src}: no bin/python3 in it (give the folder that holds bin/ and lib/)")
    real = (src / "bin" / "python3").resolve()
    if src not in real.parents:
        raise AppError(f"--python {src}: bin/python3 points outside the folder ({real}): not a relocatable tree "
                       f"(a venv or a system Python cannot be bundled)")
    archs = api.macho_archs(real)
    if "arm64" not in archs:
        raise AppError(f"--python: {real} is " + (f"built for {', '.join(archs)}" if archs else "not a Mach-O program")
                       + ": an arm64 CPython is needed")
    if not any(src.glob("lib/python3*/os.py")):
        raise AppError(f"--python {src}: no lib/python3.X/os.py in it: not a whole CPython tree (the standard "
                       f"library must be next to bin/)")
    return src


def copy_python(src, dst):
    """copy the relocatable CPython tree src to dst (symlinks kept, pruned), run it from there; returns
    {"version", "sha256" (of the real bin/python3.X as it ships: its Mach-O files are signed here, before the
    hash), "bytes", "files", "signed"} or AppError"""
    src = python_source(src)
    try:
        shutil.copytree(src, dst, symlinks=True, ignore=python_ignore(src))
    except (shutil.Error, OSError) as e:
        raise AppError(f"--python {src}: cannot copy the tree: {str(e)[:600]}")
    base = dst.resolve()
    for p in sorted(dst.rglob("*")):
        if p.is_symlink():
            to = os.readlink(p)
            if os.path.isabs(to) or not p.exists() or base not in p.resolve().parents:
                raise AppError(f"--python: the link {p.relative_to(dst)} -> {to} is absolute, broken after pruning "
                               f"or leaves the tree: not a relocatable tree")
    exe = dst / "bin" / "python3"
    code = "import sys, json; print(json.dumps([sys.version.split()[0], list(sys.version_info[:2]), sys.prefix]))"
    try:
        version, vi, prefix = json.loads(_run([exe, "-I", "-B", "-c", code], "the bundled python", cwd=dst,
                                              timeout=120, out_only=True).splitlines()[-1])
    except (ValueError, IndexError) as e:
        raise AppError(f"the bundled python gave no version line: {e}")
    if tuple(vi) < (3, 9):
        raise AppError(f"--python: Python {version} is too old: 3.9 or newer is needed")
    if Path(prefix).resolve() != base:
        raise AppError(f"--python: started from its copy, bin/python3 says its home is {prefix}, not the copy "
                       f"({base}): not a relocatable tree")
    signed = sign_python(dst)                               # before the hash: bundle.json names the file that ships
    files = [p for p in dst.rglob("*") if p.is_file() and not p.is_symlink()]
    return {"version": version, "sha256": bundle._sha256(exe.resolve()), "bytes": sum(p.stat().st_size for p in files),
            "files": len(files), "signed": signed}


def python_machos(py):
    """the Mach-O code files of the Python tree in signing order: .so, .dylib, then the rest (the real
    bin/python3.X); found by magic number, links skipped"""
    found = []
    for folder, _dirs, names in os.walk(py):
        for n in names:
            p = Path(folder) / n
            if not p.is_symlink() and macho_kind(p) == "code":
                found.append(p)
    return sorted(found, key=lambda p: (0 if p.suffix == ".so" else 1 if p.suffix == ".dylib" else 2, str(p)))


def own_paths():
    """this computer's own folders as LEAKS-like markers: the home folder and the project's volume"""
    marks = {str(Path.home()).rstrip("/") + "/"}
    parts = ROOT.resolve().parts
    if len(parts) > 2 and (os.sep + parts[1] + os.sep).encode() in bundle.LEAKS:
        marks.add(os.sep.join(("", parts[1], parts[2], "")))
    return tuple(m.encode("utf-8") for m in sorted(marks) if len(m) > 3)


def _holds(path, marks):
    tail, keep = b"", max(len(m) for m in marks)
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            if any(m in tail + block for m in marks):
                return True
            tail = block[-keep:]
    return False


def public_leaks(app):
    """(hits that stop a public app, hits inside the Python tree that only name its builder), both sorted relative
    paths.  Outside Contents/Resources/python any bundle.LEAKS marker stops; inside it, and in the port's ELF
    (ELF_REL), only own_paths()"""
    stop, other, own = [], [], own_paths()
    for rel, marks in bundle.leaks(app).items():
        if (Path(app) / rel).is_symlink():                  # its target is in the list too
            continue
        if not rel.startswith(PY_REL + "/") and rel != ELF_REL:
            stop.append(f"{rel} ({', '.join(marks)})")
        elif own and _holds(Path(app) / rel, own):
            stop.append(f"{rel} (a folder of this computer)")
        else:
            other.append(rel)
    return stop, other


def sign_python(py):
    """ad-hoc signature of every Mach-O code file of the Python tree (python_machos' order); returns how many"""
    _run(["/usr/bin/xattr", "-cr", py], "xattr -cr (python)")
    inner = python_machos(py)
    for f in inner:
        _run(["/usr/bin/codesign", "--force", "--sign", "-", f], f"codesign {f.relative_to(py)}")
    return len(inner)


def sign(app):
    """ad-hoc signature of the helpers, then the app (the module's text); the Python tree's files were signed by
    copy_python (sign_python) and are not touched again: bundle.json holds the hash of the signed bin/python3.X"""
    c = Path(app) / "Contents"
    _run(["/usr/bin/xattr", "-cr", app], "xattr -cr")
    for h in sorted((c / "Helpers").iterdir()):
        _run(["/usr/bin/codesign", "--force", "--sign", "-", h], f"codesign {h.name}")
    _run(["/usr/bin/codesign", "--force", "--sign", "-", app], "codesign")
    _run(["/usr/bin/codesign", "--verify", "--strict", "--deep", app], "codesign --verify")


def selftest(app, public):
    """run the finished app's --selftest (no window), then prove the run left the bundle as signed; returns its
    last line"""
    cmd = [Path(app) / "Contents" / "MacOS" / EXE, "--selftest"] + (["--require-bundled-python"] if public else [])
    text = _run(cmd, "the app's --selftest", timeout=600)
    if "selftest ok" not in text:
        raise AppError(f"the app's --selftest did not say 'selftest ok': {text[-2000:]}")
    if public and f"/{PY_REL}/bin/python3)" not in text:
        raise AppError(f"the app's --selftest did not use the bundled python ({PY_REL}/bin/python3): {text[-2000:]}")
    cache = sorted(str(p.relative_to(app)) for p in Path(app).rglob("__pycache__"))
    if cache:
        raise AppError(f"the --selftest run wrote into the signed bundle ({', '.join(cache[:5])}): a python was "
                       f"started without -B")
    _run(["/usr/bin/codesign", "--verify", "--strict", "--deep", app], "codesign --verify after --selftest")
    return text.splitlines()[-1]


def make_dmg(app, dmg, stage):
    """a UDZO image whose volume holds only the app and "Applications" -> the Applications folder; hdiutil now and
    then fails with "Resource busy": one more try"""
    root = Path(stage) / "dmg"
    root.mkdir()
    _run(["/usr/bin/ditto", app, root / APP], "ditto (dmg folder)")
    _run(["/usr/bin/codesign", "--verify", "--strict", "--deep", root / APP], "codesign --verify (dmg folder)")
    os.symlink("/Applications", root / "Applications")
    cmd = ["/usr/bin/hdiutil", "create", "-volname", "CTW Builder", "-srcfolder", root, "-fs", "HFS+",
           "-format", "UDZO", "-ov", dmg]
    try:
        _run(cmd, "hdiutil create", timeout=1800)
    except AppError as first:
        time.sleep(5)
        try:
            _run(cmd, "hdiutil create (second try)", timeout=1800)
        except AppError as second:
            raise AppError(f"{second}; the first try: {first}")
    _run(["/usr/bin/hdiutil", "verify", dmg], "hdiutil verify", timeout=1800)
    shutil.rmtree(root)


def make(out, tag=None, stations=None, mod=None, zip_it=False, public=False, tools_dir=None, python_dir=None,
         licenses_dir=None, dmg=False, stations_pack=None, rom_delta=None):
    """write OUT/CTW Builder.app (+ the zip / dmg; a private build also ПРОЧТИ.txt, BUILDER_RU.md); returns lines to
    print.  public: the module's text; stations_pack (public only): the embedded stations pack, a folder or a tar
    (stationpack.py); rom_delta (public only): a rom_delta.bin file -> engine/data/rom_delta.bin"""
    if public:
        if mod:
            raise AppError("--public: --mod is refused - a public app never carries the radio mod's audio")
        if stations not in (None, "", "none"):
            raise AppError(f"--public: --stations {stations} is refused - a public app takes its stations from "
                           f"--stations-pack only (leave --stations out, or --stations none)")
        stations = "none"
        if stations_pack and not Path(stations_pack).expanduser().exists():
            raise AppError(f"--stations-pack {stations_pack}: no such folder or file")
        if rom_delta:                                       # checked before anything is written
            if not Path(rom_delta).expanduser().is_file():
                raise AppError(f"--rom-delta {rom_delta}: no such file")
            try:
                rom.read_delta(Path(rom_delta).expanduser())
            except rom.RomError as e:
                raise AppError(f"--rom-delta {rom_delta}: {e}")
    else:
        for value, name in ((tools_dir, "--tools"), (python_dir, "--python"), (licenses_dir, "--licenses"),
                            (stations_pack, "--stations-pack"), (rom_delta, "--rom-delta")):
            if value:
                raise AppError(f"{name} is for --public only: a private app takes the project's own tools, the "
                               f"Mac's python3 and the mod's files (--stations)")
        stations = stations or "default"
    if licenses_dir and not Path(licenses_dir).expanduser().is_dir():
        raise AppError(f"--licenses {licenses_dir}: no such folder")
    out = Path(out).expanduser().resolve()
    if out == B or B in out.parents or out in B.parents:
        raise AppError(f"{out}: choose a folder outside builder/ (and not one that contains it)")
    marker = out / APP / "Contents" / "Resources" / "engine" / "data" / "bundle.json"
    if out.exists() and any(p.name != ".DS_Store" for p in out.iterdir()) and not marker.is_file():
        raise AppError(f"{out} exists and is not an earlier app folder: give an empty or new folder")
    if public and marker.is_file():                         # never next to a private build's .dmg / .zip
        try:
            was_public = json.loads(marker.read_text(encoding="utf-8")).get("public") is True
        except (OSError, ValueError, AttributeError):
            was_public = False
        if not was_public:
            raise AppError(f"{out} holds a private app (or one that does not say what it is): a public app needs "
                           f"an empty or new folder")
    if public and out.exists():                             # OUT of a public build: the app, its dmg / zip, no more
        extra = sorted(p.name for p in out.iterdir() if p.name not in (APP, ".DS_Store")
                       and not fnmatch.fnmatch(p.name, "CTW-Builder-*.dmg")
                       and not fnmatch.fnmatch(p.name, "CTW-Builder-*.zip"))
        if extra:
            raise AppError(f"{out} holds other files ({', '.join(extra[:5])}): a public app needs an empty or new "
                           f"folder")
    # what was given first (a wrong --tools / --python is said before anything is compiled)
    sources = public_tools(tools_dir) if public else {n: ROOT / s for n, (s, _need) in bundle.TOOLS.items()}
    if public:
        python_source(python_dir)
    for t in ("/usr/bin/swiftc", "/usr/bin/iconutil", "/usr/bin/codesign", "/usr/bin/plutil", "/usr/bin/ditto",
              "/usr/bin/xattr") + (("/usr/bin/hdiutil",) if dmg else ()):
        if not Path(t).is_file():
            raise AppError(f"{t} is missing: macOS with the Command Line Tools is needed (xcode-select --install)")
    elf = ROOT / "game" / "port3ds" / "ctw-port.elf"
    swift = sorted(SRC.glob("*.swift"))
    for p in [elf, SRC / "Info.plist"] + [B / f for f in ENGINE_FILES] + [
            sources[n] for n, (_s, need) in bundle.TOOLS.items() if need]:
        if not p.is_file():
            raise AppError(f"{p} is missing")
    if not swift:
        raise AppError(f"{SRC}: no .swift files")
    embed = station_files(stations, mod)
    made = datetime.datetime.now()
    tag = tag or made.strftime("%Y%m%d")
    msg = []

    out.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".app-", dir=out))
    try:
        app = stage / APP
        c = app / "Contents"
        for d in ("MacOS", "Helpers", "Resources/engine/data", "Resources/en.lproj", "Resources/ru.lproj"):
            (c / d).mkdir(parents=True)

        # 1. the window: Swift 5 language mode (Swift 6's strict concurrency stays off), whole-module -O
        exe = c / "MacOS" / EXE
        warn = _run(["/usr/bin/swiftc", "-O", "-parse-as-library", "-swift-version", "5", "-target", TARGET,
                     *swift, "-o", exe], "swiftc")
        if "warning:" in warn:
            msg.append("swiftc warnings:\n" + warn)

        # 2. Info.plist (version = the tag) and the two localisation folders: the system's own menus and dialogs
        #    come in Russian on a Russian system, in English on any other (the window's texts: Strings.swift)
        plist = (SRC / "Info.plist").read_text(encoding="utf-8")
        plist = plist.replace("@TAG@", tag).replace("@BUILD@", made.strftime("%Y%m%d.%H%M"))
        plist = plist.replace("@PUBLIC@", "true" if public else "false")
        plist = plist.replace("@COPYRIGHT@", COPYRIGHT_PUBLIC_EN if public else COPYRIGHT_PRIVATE_EN)
        (c / "Info.plist").write_text(plist, encoding="utf-8")
        _run(["/usr/bin/plutil", "-lint", c / "Info.plist"], "plutil -lint")
        for lp, line in (("en", COPYRIGHT_PUBLIC_EN if public else COPYRIGHT_PRIVATE_EN),
                         ("ru", COPYRIGHT_PUBLIC if public else COPYRIGHT_PRIVATE)):
            (c / "Resources" / f"{lp}.lproj" / "InfoPlist.strings").write_text(
                '"CFBundleDisplayName" = "CTW Builder";\n"CFBundleName" = "CTW Builder";\n'
                f'"NSHumanReadableCopyright" = "{line}";\n', encoding="utf-8")

        # 3. the icon: our own drawing, rendered by the window binary itself (Icon.swift), every size of the set
        iconset = stage / "AppIcon.iconset"
        _run([exe, "--render-iconset", iconset], "icon drawing")
        _run(["/usr/bin/iconutil", "-c", "icns", iconset, "-o", c / "Resources" / "AppIcon.icns"], "iconutil")
        shutil.rmtree(iconset)

        # 4. the engine (what the release folder carries, without the dev page app/)
        eng = c / "Resources" / "engine"
        for f in ENGINE_FILES:
            (eng / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(B / f, eng / f)
        # a public engine goes without this module: its texts describe the private app
        shutil.copytree(B / "ctwbuild", eng / "ctwbuild", ignore=shutil.ignore_patterns(
            "__pycache__", "*.pyc", ".DS_Store", *(("macapp.py",) if public else ())))
        shutil.copytree(B / "data" / "icons", eng / "data" / "icons", ignore=SKIP)
        shutil.copyfile(elf, eng / "data" / "ctw-port.elf")
        delta = B / "data" / "rom_delta.bin"
        if public:
            if rom_delta:
                shutil.copyfile(Path(rom_delta).expanduser(), eng / "data" / "rom_delta.bin")
                msg.append("engine/data/rom_delta.bin: the ROM delta of --rom-delta (game-derived, 2 KB: only for "
                           "packages given out while the repository is private) - the app takes encrypted dumps too")
            msg.append("public app: seed_save_100.sav is left out, so is rom_delta.bin unless --rom-delta gives it - "
                       + ("it takes encrypted and decrypted dumps" if rom_delta else "it takes decrypted dumps only")
                       + " and has no 'starter save' option; mod audio: "
                       + ("the stations pack only (--stations-pack)" if stations_pack else "none"))
            hot = B / "data" / "romhot_seed.bin"            # ours to give (block heat only, no game bytes)
            what = bundle.SEEDS[hot.name][0]
            if hot.is_file():
                shutil.copyfile(hot, eng / "data" / hot.name)
                msg.append(f"engine/data/{hot.name}: copied - {what}")
            else:
                msg.append(f"engine/data/{hot.name}: not here - without it: {what}")
            private = []
        else:
            if delta.is_file():
                shutil.copyfile(delta, eng / "data" / "rom_delta.bin")
                msg.append("engine/data/rom_delta.bin: copied (PRIVATE, game-derived: the app must not be published)")
            else:
                msg.append("engine/data/rom_delta.bin: not here - the app will take decrypted dumps only (encrypted "
                           "ones need the ROM delta)")
            # the heat map every build carries and the 100 % save of the "starter save" checkbox (build.resources)
            private = (["engine/data/rom_delta.bin"] + bundle.copy_seeds(eng / "data", msg, "engine/data")
                       + ["stations/"])

        # 5. the radio mod's stations, unchanged (checked against MOD_ID in station_files)
        index = []
        if embed:
            sd = c / "Resources" / "stations"
            sd.mkdir()
            for s, p, ref in embed:
                shutil.copyfile(p, sd / p.name)
                if _sha1(sd / p.name) != ref["sha1"]:
                    raise AppError(f"{sd / p.name}: the copy differs from its source")
                index.append(stationpack.entry(s, p, ref["size"], ref["sha1"]))
            (sd / stationpack.INDEX).write_text(stationpack.index_text(index), encoding="utf-8")
        elif stations_pack:                                 # public: the pack as it is, checked before and after
            try:
                index = stationpack.embed(stations_pack, c / "Resources" / stationpack.DIR, stage / "pack")
            except stationpack.PackError as e:
                raise AppError(f"--stations-pack: {e}")
            shutil.rmtree(stage / "pack", ignore_errors=True)
        msg.append(f"stations: {'the stations pack' if stations_pack else stations} -> "
                   + (", ".join(f"a{i['slot']} {i['name']}" for i in index) or "none")
                   + f" ({sum(i['bytes'] for i in index) >> 20} MB of .at3)")

        # 6. the tools: Contents/Helpers (the place codesign expects nested code outside MacOS/)
        tools = {}
        for name in bundle.TOOLS:
            p = sources[name]
            if p.is_file():
                shutil.copyfile(p, c / "Helpers" / name)
                (c / "Helpers" / name).chmod(0o755)
                tools[name] = {"bytes": p.stat().st_size, "sha256": bundle._sha256(p)}
            elif index or name not in ("ffmpeg", "dspenc"):
                raise AppError(f"{p} is missing")
            else:
                msg.append(f"Helpers/{name}: {p} is missing - the app builds without music only")
        info = {"format": "ctw-builder-app", "tag": tag, "made": made.strftime("%Y-%m-%d %H:%M"),
                "public": bool(public),
                "elf_sha256": bundle._sha256(eng / "data" / "ctw-port.elf"),
                "recipe_sha256": bundle._sha256(eng / "data" / "prep_recipe.json"), "tools": tools,
                "stations": [i["slot"] for i in index], "stations_pack": bool(public and index),
                "rom_delta": (eng / "data" / "rom_delta.bin").is_file(),
                "private": private,
                "third_party": sorted(n for n in tools if n != "dspenc") + (["stations"] if index else [])}

        # 7. public: the bundled Python and the licence texts
        if public:
            res = c / "Resources"
            info["python"] = copy_python(python_dir, res / "python")
            info["third_party"] = sorted(info["third_party"] + ["python"])
            msg.append(f"python: {info['python']['version']} from --python -> {PY_REL} "
                       f"({info['python']['files']} files, {info['python']['bytes'] >> 20} MB after pruning)")
            if licenses_dir:
                shutil.copytree(Path(licenses_dir).expanduser(), res / "licenses", symlinks=False,
                                ignore=shutil.ignore_patterns(".DS_Store"))
            else:
                msg.append("WARNING: no --licenses DIR given: the app carries the tools without their licence texts "
                           "(an LGPL ffmpeg must come with its licence and source pointer)")
            own = sorted(p for p in (res / "python").glob("lib/python3*/LICENSE*") if p.is_file())
            if own:
                (res / "licenses").mkdir(exist_ok=True)
                shutil.copyfile(own[0], res / "licenses" / "python-LICENSE.txt")
            else:
                msg.append("WARNING: the Python tree has no lib/python3.X/LICENSE.txt: put the PSF licence into "
                           "--licenses DIR")
            lic = res / "licenses"
            info["licenses"] = sorted(p.relative_to(lic).as_posix() for p in lic.rglob("*") if p.is_file()) \
                if lic.is_dir() else []
        (eng / "data" / "bundle.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")

        # 8. public: nothing private, no path of this computer (before signing: nothing is sealed yet)
        if public:
            left = bundle.private_left(app, pack=f"Contents/Resources/{stationpack.DIR}" if index else None,
                                     delta="Contents/Resources/engine/data/rom_delta.bin" if rom_delta else None)
            if left:
                raise AppError(f"a private file got into the public app ({', '.join(left)}): nothing was written")
            stop, other = public_leaks(app)
            if stop:
                raise AppError("the public app would carry a path of the computer it was made on: "
                               + "; ".join(stop[:12]) + (f" and {len(stop) - 12} more" if len(stop) > 12 else "")
                               + " - nothing was written (an ELF or a tool built here: take the CI's, or strip it)")
            if other:
                msg.append(f"paths: {len(other)} file(s) (the Python tree, the port's ELF) name a home or volume "
                           f"folder of their own builder, none of this computer (e.g. {other[0]})")

        # 9. ad-hoc signature (the helpers, then the bundle: seals the engine and the stations; the Python tree's
        # code was signed in step 7), then the app's own self-test and the signature once more
        sign(app)
        if public:
            real = (c / "Resources" / "python" / "bin" / "python3").resolve()
            if bundle._sha256(real) != info["python"]["sha256"]:
                raise AppError("the bundled python changed after bundle.json was written: nothing was written")
            msg.append(f"python: {info['python']['signed']} Mach-O files signed before the bundle")
        msg.append("selftest: " + selftest(app, public))

        packed = []
        if dmg:
            packed.append((stage / "app.dmg", out / f"CTW-Builder-{tag}-mac.dmg"))
            make_dmg(app, packed[-1][0], stage)
        final = out / APP
        if final.exists():
            shutil.rmtree(final)
        os.replace(app, final)
        for tmp, dst in packed:
            os.replace(tmp, dst)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        if not any(out.iterdir()):                          # a failed first build leaves no empty folder
            out.rmdir()

    if not public:
        names = (f"Станции радио-мода ({', '.join(i['name'] for i in index)}) уже встроены в программу." if index else
                 "Станций радио-мода в этой копии программы нет: их можно взять из своей папки мода (раздел "
                 "«Радиостанции»).")
        (out / "ПРОЧТИ.txt").write_text(README_RU.format(tag=tag, made=info["made"], stations=names),
                                        encoding="utf-8")
        ru = ROOT / "docs" / "BUILDER_RU.md"
        if ru.is_file():
            shutil.copyfile(ru, out / "BUILDER_RU.md")
    size = sum(f.stat().st_size for f in (out / APP).rglob("*") if f.is_file())
    msg.insert(0, f"app -> {out / APP} ({size >> 20} MB, tag {tag}{', PUBLIC' if public else ''}); signed ad-hoc, "
                  f"codesign --verify --strict ok, --selftest ok")
    note = "no private file inside" if public else "private, do not publish"
    if zip_it:
        z = out / f"CTW-Builder-{tag}.zip"
        if z.exists():
            z.unlink()
        _run(["/usr/bin/ditto", "-c", "-k", "--keepParent", out / APP, z], "ditto")
        msg.append(f"zip -> {z} ({z.stat().st_size >> 20} MB; {note})")
    for _tmp, d in packed:
        msg.append(f"dmg -> {d} ({d.stat().st_size >> 20} MB, UDZO: the app + a link to the Applications folder; "
                   f"{note})")
    return msg
