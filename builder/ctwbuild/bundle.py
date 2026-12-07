"""`ctw.py bundle OUT [--platform mac|win|linux] [--public] [--tools DIR]`: the release folder - everything the
standalone builder needs, in one folder that works when moved elsewhere (no devkitARM, no project tree):

    OUT/<launcher>               mac: "CTW Builder.command", win: "CTW Builder.bat", linux: ctw-builder.sh - double
                                 click / run: the window (app/server.py)
    OUT/ctw.py, ctwbuild/, app/  the builder (ours)
    OUT/profiles/default.json    stations, PSP music map (ours)
    OUT/data/                    prep_recipe.json, ctw.rsf, icons/ (ours); ctw-port.elf (ours: the port's program,
                                 no game data); romhot_seed.bin (ours: the heat map every build carries);
                                 seed_save_100.sav (PRIVATE: a game save, for the "starter save" option);
                                 rom_delta.bin (PRIVATE: game-derived, docs/RELEASE_CHECKLIST.md);
                                 bundle.json (tag, date, platform, public, hashes)
    OUT/bin/                     makerom, bannertool, ffmpeg, dspenc (with .exe for win) - third-party except
                                 dspenc (docs/BUILDER.md)
    OUT/ПРОЧТИ.txt               how to start it, what is inside
    OUT/BUILDER_RU.md            the developer's working note docs/BUILDER_RU.md - private folders only
    OUT/BUILDER_GUIDE.md         the public guide (docs/BUILDER_GUIDE.md, in the project: public/docs/) - --public only

--platform (default: the system bundle runs on) chooses the launcher and the tools' file names.  The tools come
from --tools DIR (a folder holding the four programs built for that platform); without --tools the project's own
(tools/ctr, tools/ffmpeg, tools/audio) are taken, which fit the system the project is on only - so a folder for
another platform needs --tools, or it is made without tools and says so (the user puts them into bin/).
For win a python/python.exe the user adds to the folder (the "embeddable" Python) is used by the launcher first.

Without --public the folder is for the user's own computer.  It is NOT a public release: it holds rom_delta.bin,
maybe the starter save, and a GPL ffmpeg build without its source offer (docs/BUILDER.md, "The release folder").

--public: a folder that may be given away.  It NEVER gets rom_delta.bin, seed_save_100.sav, the radio mod's audio
or anything else from mods/ (PRIVATE_NAMES; make() checks the finished folder for them and for their file types
and fails rather than leave one in), nor the working note BUILDER_RU.md (it names the developer's own files and
test rounds, and describes the Mac app).  Its tool programs come from --tools ONLY: the project's own tools/ are
never taken (they were made on the developer's computer for the developer: locally compiled programs with its
paths inside, and a GPL ffmpeg build that may not be passed on without its source offer) - without --tools bin/
stays empty and the folder says so.  An ffmpeg from --tools whose own configuration line says --enable-gpl or
--enable-nonfree is left out as well (FFMPEG_NOT_FREE): only an LGPL build goes into a folder to give away.
Its bundle.json lists no private file, and every file in it is searched for
the build computer's own folder paths (LEAKS: a home or volume path): each hit is reported as a WARNING line for
whoever publishes it - the port's ELF and a locally compiled tool can carry such paths in their debug info."""
import datetime
import hashlib
import json
import shutil
import sys
from pathlib import Path

from . import exe

B = Path(__file__).resolve().parents[1]
ROOT = B.parent

OURS = ["ctw.py", "profiles/default.json", "data/prep_recipe.json", "data/ctw.rsf"]
PLATFORMS = {                                              # --platform -> (launcher in builder/, os.name there)
    "mac": ("CTW Builder.command", "posix"),
    "win": ("CTW Builder.bat", "nt"),
    "linux": ("ctw-builder.sh", "posix"),
}
# never in a --public folder, whatever put them there: game-derived data, a game save, third-party mod audio
PRIVATE_NAMES = ("rom_delta.bin", "seed_save_100.sav", "stations", "mods")
PRIVATE_SUFFIXES = (".sav", ".at3", ".nds", ".iso", ".cso", ".cia", ".3dsx", ".ctwa")
# the build computer's own paths (home and volume folders); spelled in two halves so that this file is no hit
LEAKS = tuple(a + b for a, b in ((b"/Us", b"ers/"), (b"/Vol", b"umes/"), (b"\\Us", b"ers\\")))
# an ffmpeg binary carries its configure line; these two flags make the build GPL / unredistributable
FFMPEG_NOT_FREE = (b"--enable-gpl", b"--enable-nonfree")
# optional data build.py looks for (build.resources): name in data/ -> (what it is for, private)
SEEDS = {
    "romhot_seed.bin": ("every build carries it as romfs:/romhot.bin", False),
    "seed_save_100.sav": ("the 'starter save' option (PRIVATE: a game save)", True),
}
TOOLS = {                                                  # name in bin/ -> (source, required); the file
    "makerom": ("tools/ctr/" + exe("makerom"), True),      # names as this system has them (.exe on Windows)
    "bannertool": ("tools/ctr/" + exe("bannertool"), True),
    "ffmpeg": ("tools/ffmpeg/" + exe("ffmpeg"), False),
    "dspenc": ("tools/audio/" + exe("dspenc"), False),
}

README_RU = """CTW Builder - сборщик порта GTA Chinatown Wars для New 3DS
Метка сборщика: {tag}, собран {made}.

КАК ЗАПУСТИТЬ
Дважды щёлкните «CTW Builder.command». Откроется окно Терминала (его не закрывайте) и страница сборщика
в браузере. Если macOS не даёт открыть файл: правый щелчок по нему -> «Открыть» -> «Открыть».
Подробная инструкция - в файле BUILDER_RU.md.

ЧТО НУЖНО ОТ ВАС
- файл игры .nds: GTA Chinatown Wars для Nintendo DS, Европа (YGXP), ревизия 0 - обязательно;
- образ PSP-версии .iso - по желанию (музыка лучшего качества и 6 станций PSP);
- папка радио-мода - по желанию (станции GTA IV);
- dspfirm.cdc с вашей консоли - по желанию (звуковая прошивка).
Игры, образа и мода в этой папке нет и быть не должно: сборщик берёт их только из ваших файлов.

ЧТО В ПАПКЕ
Наше: ctw.py, ctwbuild/, app/, profiles/, data/prep_recipe.json, data/ctw.rsf, data/icons/, data/ctw-port.elf,
bin/dspenc.
Не наше (чужие программы, лежат как есть):
- bin/makerom - Project_CTR (3DSGuy), лицензия MIT;
- bin/bannertool - Steveice10 (и его продолжатели), лицензия MIT;
- bin/ffmpeg - FFmpeg, статическая сборка под лицензией GPL (x86_64, на Mac с Apple Silicon работает через
  Rosetta). Эту сборку нельзя раздавать дальше без исходного кода FFmpeg и текста GPL.
Особый файл: data/rom_delta.bin - сделан из данных игры (2 КБ), нужен, чтобы принимать «обычный» дамп.
Ещё два файла сборщика: data/romhot_seed.bin (карта прогрева, вкладывается в каждую сборку: первый запуск быстрее)
и data/seed_save_100.sav (тестовое сохранение для галочки «Начать с тестового сохранения»; есть не в каждой копии).

НЕ ВЫКЛАДЫВАТЬ В ИНТЕРНЕТ: эта папка - только для вашего Mac. В ней rom_delta.bin и чужой ffmpeg, а всё, что
сборщик делает (.cia, памятка .txt, work), сделано из вашей копии игры.
"""


def _sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


class BundleError(Exception):
    pass


def copy_seeds(data, msg, where):
    """copy the optional seed files (SEEDS) from builder/data into the folder data (the release folder's or the Mac
    app's engine/data), say so in msg; returns the private ones copied, as paths under where"""
    private = []
    for name, (what, secret) in SEEDS.items():
        p = B / "data" / name
        if p.is_file():
            shutil.copyfile(p, data / name)
            msg.append(f"{where}/{name}: copied - {what}")
            if secret:
                private.append(f"{where}/{name}")
        else:
            msg.append(f"{where}/{name}: not here - without it: {what}")
    return private


README_OTHER_RU = """CTW Builder - сборщик порта GTA Chinatown Wars для New 3DS
Метка сборщика: {tag}, собран {made}.

КАК ЗАПУСТИТЬ
{start}
Откроется окно с текстом (его не закрывайте) и страница сборщика в браузере.

ЧТО НУЖНО ОТ ВАС
- файл игры .nds: GTA Chinatown Wars для Nintendo DS, Европа (YGXP), ревизия 0 - обязательно;
- образ PSP-версии .iso - по желанию (музыка лучшего качества и 6 станций PSP);
- папка радио-мода - по желанию (станции GTA IV);
- dspfirm.cdc с вашей консоли - по желанию (звуковая прошивка).
Игры, образа и мода в этой папке нет и быть не должно: сборщик берёт их только из ваших файлов.

ЧТО В ПАПКЕ
Наше: ctw.py, ctwbuild/, app/, profiles/, data/ (рецепт, описание сборки, значки станций, программа порта
ctw-port.elf, карта прогрева romhot_seed.bin), bin/dspenc.
Не наше (чужие программы, лежат как есть): bin/makerom (Project_CTR, лицензия MIT), bin/bannertool (Steveice10 и
продолжатели, лицензия MIT), bin/ffmpeg (FFmpeg; {ffmpeg}).
{tools}
Проверить, что всё на месте и работает: {check}

Всё, что сборщик делает (.cia, памятка .txt), сделано из вашей копии игры: никому это не передавайте.
{private}"""
START_RU = {
    "mac": "Дважды щёлкните «CTW Builder.command». Если macOS не даёт открыть файл: правый щелчок -> «Открыть».",
    "win": "Дважды щёлкните «CTW Builder.bat». Нужен Python 3.9 или новее (Microsoft Store или python.org); "
           "можно положить в эту папку «переносной» Python в папку python - тогда ставить ничего не нужно.",
    "linux": "В терминале, в этой папке: sh ctw-builder.sh    Нужен python3 версии 3.9 или новее; для окон выбора "
             "файлов - zenity или kdialog (без них путь вставляется в поле на странице).",
}
CHECK_RU = {"mac": "python3 -I ctw.py selfcheck", "win": "py -3 -I -X utf8 ctw.py selfcheck",
            "linux": "python3 -I ctw.py selfcheck"}


def host_platform(name=None):
    """--platform's name for a sys.platform (default: this system)"""
    name = sys.platform if name is None else name
    return "mac" if name == "darwin" else "win" if name in ("win32", "cygwin") else "linux"


def private_left(out):
    """the files and folders of the folder out a public one must not hold (PRIVATE_NAMES / PRIVATE_SUFFIXES),
    as sorted relative paths"""
    out = Path(out)
    return sorted(p.relative_to(out).as_posix() for p in out.rglob("*")
                  if p.name in PRIVATE_NAMES or (p.is_file() and p.suffix.lower() in PRIVATE_SUFFIXES))


def leaks(out):
    """{relative path: [the marker found, ..]} for every file of out that holds one of LEAKS (a path of the
    computer the folder was made on)"""
    out, found = Path(out), {}
    for p in sorted(out.rglob("*")):
        if not p.is_file():
            continue
        hit, tail = set(), b""
        with open(p, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                hit.update(m for m in LEAKS if m in tail + block)
                tail = block[-16:]
        if hit:
            found[p.relative_to(out).as_posix()] = sorted(m.decode("ascii") for m in hit)
    return found


def make(out, tag=None, platform=None, public=False, tools_dir=None):
    """write the folder; returns lines to print.  platform: mac / win / linux (default: this system); public: a
    folder without anything private (the module's text); tools_dir: where that platform's tool programs are"""
    platform = platform or host_platform()
    if platform not in PLATFORMS:
        raise BundleError(f"--platform {platform}: want one of {', '.join(PLATFORMS)}")
    launcher, os_name = PLATFORMS[platform]
    native = platform == host_platform()
    out = Path(out).expanduser().resolve()
    if out == B or B in out.parents or out in B.parents:
        raise BundleError(f"{out}: choose a folder outside builder/ (and not one that contains it)")
    if out.exists() and any(out.iterdir()) and not (out / "data" / "bundle.json").is_file():
        raise BundleError(f"{out} exists and is not an earlier release folder: give an empty or new folder")
    if (B / "data" / "bundle.json").is_file():
        raise BundleError("this is already a release folder: run bundle from the project")
    if tools_dir and not Path(tools_dir).is_dir():
        raise BundleError(f"--tools {tools_dir}: no such folder")

    def tool_source(name):                                  # the program for the folder's platform, or None
        if tools_dir:
            p = Path(tools_dir).expanduser().resolve() / exe(name, os_name)
            return p if p.is_file() else None
        p = ROOT / TOOLS[name][0]
        return p if native and not public and p.is_file() else None

    def not_free(p):                                        # the FFMPEG_NOT_FREE flags an ffmpeg binary names
        found, tail = set(), b""
        with open(p, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                found.update(m for m in FFMPEG_NOT_FREE if m in tail + block)
                tail = block[-32:]
        return sorted(m.decode("ascii") for m in found)

    elf = ROOT / "game" / "port3ds" / "ctw-port.elf"
    for p in [elf, B / launcher] + [B / f for f in OURS]:
        if not p.is_file():
            raise BundleError(f"{p} is missing")
    if native and not public:                               # the user's own folder: it must work as it is
        for name, (src, need) in TOOLS.items():
            if need and not tool_source(name):
                raise BundleError(f"{Path(tools_dir) / exe(name, os_name) if tools_dir else ROOT / src} is missing")
    if out.exists():
        shutil.rmtree(out)
    (out / "data").mkdir(parents=True)
    (out / "bin").mkdir()
    msg = []

    for f in OURS + [launcher]:
        (out / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(B / f, out / f)
    for d in ("ctwbuild", "app"):
        shutil.copytree(B / d, out / d, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
    shutil.copytree(B / "data" / "icons", out / "data" / "icons", ignore=shutil.ignore_patterns(".DS_Store"))
    if os_name == "posix":
        (out / launcher).chmod(0o755)
    shutil.copy2(elf, out / "data" / "ctw-port.elf")
    delta = B / "data" / "rom_delta.bin"
    private = []
    if public:
        msg.append("public folder: data/rom_delta.bin, data/seed_save_100.sav and the radio mod are left out - it "
                   "takes decrypted dumps only and has no 'starter save' option")
        hot = B / "data" / "romhot_seed.bin"                # ours to give (block heat only, no game bytes)
        if hot.is_file():
            shutil.copyfile(hot, out / "data" / hot.name)
            msg.append(f"data/{hot.name}: copied - {SEEDS[hot.name][0]}")
        else:
            msg.append(f"data/{hot.name}: not here - without it: {SEEDS[hot.name][0]}")
    else:
        if delta.is_file():
            shutil.copy2(delta, out / "data" / "rom_delta.bin")
            msg.append("data/rom_delta.bin: copied (PRIVATE, game-derived: the folder must not be published)")
        else:
            msg.append("data/rom_delta.bin: not here - the folder will take decrypted dumps only")
        private = ["data/rom_delta.bin"] + copy_seeds(out / "data", msg, "data")
    tools, absent = {}, []
    for name, (src, need) in TOOLS.items():
        p, dst = tool_source(name), out / "bin" / exe(name, os_name)
        flags = not_free(p) if p and public and name == "ffmpeg" else []
        if flags:
            absent.append(dst.name)
            msg.append(f"bin/{dst.name}: {p} was built with {', '.join(flags)} - not an LGPL build, left out of the "
                       f"public folder (the folder builds without music only until the user adds an ffmpeg)")
        elif p:
            shutil.copy2(p, dst)
            if os_name == "posix":
                dst.chmod(0o755)
            tools[name] = {"bytes": p.stat().st_size, "sha256": _sha256(p)}
        else:
            absent.append(dst.name)
            where = f"{Path(tools_dir) / dst.name} is missing" if tools_dir else (
                f"no --tools folder with the {platform} programs given" if not native else
                "a public folder takes its programs from --tools only, and none was given" if public else
                f"{ROOT / src} is missing")
            msg.append(f"bin/{dst.name}: {where} - "
                       + ("the folder cannot build until it is put into bin/" if need else
                          "the folder builds without music only"))
    if public:                                              # the public guide; never the working note BUILDER_RU.md
        guide = next((p for p in (ROOT / "docs" / "BUILDER_GUIDE.md", ROOT / "public" / "docs" / "BUILDER_GUIDE.md")
                      if p.is_file()), None)
        if guide:
            shutil.copy2(guide, out / "BUILDER_GUIDE.md")
    else:
        ru = ROOT / "docs" / "BUILDER_RU.md"
        if ru.is_file():
            shutil.copy2(ru, out / "BUILDER_RU.md")

    made = datetime.datetime.now()
    tag = tag or made.strftime("%Y%m%d")
    info = {"format": "ctw-builder-bundle", "tag": tag, "made": made.strftime("%Y-%m-%d %H:%M"),
            "platform": platform, "public": bool(public),
            "elf_sha256": _sha256(out / "data" / "ctw-port.elf"),
            "recipe_sha256": _sha256(out / "data" / "prep_recipe.json"), "tools": tools,
            "private": private, "third_party": sorted(n for n in tools if n != "dspenc")}
    (out / "data" / "bundle.json").write_bytes((json.dumps(info, indent=2) + "\n").encode("utf-8"))
    if platform == "mac" and not public:
        readme = README_RU.format(tag=tag, made=info["made"])
    else:
        readme = README_OTHER_RU.format(
            tag=tag, made=info["made"], start=START_RU[platform], check=CHECK_RU[platform],
            ffmpeg="сборка под лицензией LGPL: сборку GPL в папку для раздачи сборщик не кладёт" if public else
            "у сборок FFmpeg своя лицензия - LGPL или GPL; сборку GPL нельзя раздавать без её исходного кода",
            tools=("В папке bin сейчас нет: " + ", ".join(absent) + ". Положите туда эти программы для вашей "
                   "системы - без makerom и bannertool сборка не работает, без ffmpeg и dspenc нет музыки PSP и мода.\n"
                   if absent else ""),
            private="" if public else
            "\nНЕ ВЫКЛАДЫВАТЬ В ИНТЕРНЕТ: в этой папке есть data/rom_delta.bin (сделан из данных игры) и, возможно, "
            "тестовое сохранение.\n")
    (out / "ПРОЧТИ.txt").write_bytes(readme.replace("\n", "\r\n" if platform == "win" else "\n").encode("utf-8"))
    if public:
        left = private_left(out)
        if left:                                            # cannot happen by the code above: a last line of defence
            shutil.rmtree(out)
            raise BundleError(f"a private file got into the public folder ({', '.join(left)}): nothing was written")
        for rel, marks in leaks(out).items():
            msg.append(f"WARNING: {rel} holds a path of this computer ({', '.join(marks)}...): do not publish the "
                       f"folder with this file as it is (an ELF or a tool: strip its debug info)")
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    msg.insert(0, f"release folder -> {out} ({size >> 20} MB, tag {tag}, {platform}"
                  f"{', PUBLIC' if public else ', private'}); start: '{launcher}' or python3 -I ctw.py build ...")
    return msg
