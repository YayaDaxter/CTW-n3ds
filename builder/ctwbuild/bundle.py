"""`ctw.py bundle OUT [--platform mac|win|linux] [--public] [--tools DIR] [--launcher FILE]`: the release folder -
everything the standalone builder needs, in one folder that works when moved elsewhere (no devkitARM, no project
tree).  For win and linux it looks like a program: the top level holds the launcher, README.txt and one folder,
files/, with the builder in it (ENGINE below); for mac (the developer's fallback - the Mac product is the app,
macapp.py) everything is at the top level as before, with ПРОЧТИ.txt:

    OUT/<launcher>               win: "CTW Builder.exe" (--launcher FILE: the program compiled from
                                 builder/launcher/, it starts files/python/pythonw.exe; without --launcher
                                 "CTW Builder.bat" is put here instead and the folder says so), linux:
                                 ctw-builder.sh, mac: "CTW Builder.command" - double click / run: the window
                                 (app/server.py)
    OUT/README.txt               win, linux: how to start it, what is needed, what is inside - English, then
                                 Russian (mac: OUT/ПРОЧТИ.txt, Russian)
    ENGINE = OUT/files/ for win and linux, OUT/ for mac:
    ENGINE/ctw.py, ctwbuild/, app/  the builder (ours)
    ENGINE/CTW Builder.bat       win with --launcher: the fallback launcher (a console, any installed Python)
    ENGINE/profiles/default.json stations, PSP music map (ours)
    ENGINE/data/                 prep_recipe.json, ctw.rsf, icons/ (ours); ctw-port.elf (ours: the port's program,
                                 no game data); romhot_seed.bin (ours: the heat map every build carries);
                                 seed_save_100.sav (PRIVATE: a game save, for the "starter save" option);
                                 rom_delta.bin (PRIVATE: game-derived, docs/RELEASE_CHECKLIST.md);
                                 bundle.json (tag, date, platform, public, hashes)
    ENGINE/bin/                  makerom, bannertool, ffmpeg, dspenc (with .exe for win) - third-party except
                                 dspenc (docs/BUILDER.md)
    ENGINE/BUILDER_RU.md         the developer's working note docs/BUILDER_RU.md - private folders only
    ENGINE/BUILDER_GUIDE.md      the public guide (docs/BUILDER_GUIDE.md, in the project: public/docs/) - --public only

--platform (default: the system bundle runs on) chooses the launcher and the tools' file names.  The tools come
from --tools DIR (a folder holding the four programs built for that platform); without --tools the project's own
(tools/ctr, tools/ffmpeg, tools/audio) are taken, which fit the system the project is on only - so a folder for
another platform needs --tools, or it is made without tools and says so (the user puts them into bin/).
For win the launchers use the folder's own Python, files/python/ (the "embeddable" Python: pythonw.exe for the
.exe, python.exe first for the .bat); bundle does not put it there - the release build (CI) or the user does.

Without --public the folder is for the user's own computer.  It is NOT a public release: it holds rom_delta.bin,
maybe the starter save, and a GPL ffmpeg build without its source offer (docs/BUILDER.md, "The release folder").

--public: a folder that may be given away.  It NEVER gets rom_delta.bin, seed_save_100.sav, the radio mod's audio
or anything else from mods/ (PRIVATE_NAMES; make() checks the finished folder for them and for their file types
and fails rather than leave one in) - with ONE exception, --stations-pack DIR_OR_TAR: the embedded stations pack
(stationpack.py: the seven base mod stations a36..a42, whole by its own index.json) goes to ENGINE/stations,
bundle.json then says "stations_pack": true and the slots, and the check accepts exactly that folder with exactly
the listed files.  That music is third-party: the option is for packages given out while the repository is
private; leave it out and the folder has no mod audio (win and linux only: the Mac product is the app).
The other exception is --rom-delta FILE: the ROM delta (rom_delta.bin, 2 KB of XOR bytes made from the game's data,
rom.py read_delta checks it) goes to ENGINE/data/rom_delta.bin, bundle.json says "rom_delta": true, and the check
accepts exactly that one file at exactly that place - so the package takes an encrypted dump too.  It is game-derived:
the option is for packages given out while the repository is private (win and linux only, like --stations-pack).
A public folder never gets the working note BUILDER_RU.md (it names the developer's own files and test rounds,
and describes the Mac app).  Its tool programs come from --tools ONLY: the project's own tools/ are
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
import textwrap
from pathlib import Path

from . import exe, rom, stationpack

B = Path(__file__).resolve().parents[1]
ROOT = B.parent

OURS = ["ctw.py", "profiles/default.json", "data/prep_recipe.json", "data/ctw.rsf"]
PLATFORMS = {                                              # --platform -> (launcher in builder/, os.name there)
    "mac": ("CTW Builder.command", "posix"),
    "win": ("CTW Builder.bat", "nt"),                      # the fallback; the launcher is WIN_EXE (--launcher)
    "linux": ("ctw-builder.sh", "posix"),
}
WIN_EXE = "CTW Builder.exe"                                # compiled from builder/launcher/ (not by bundle)
ENGINE_DIR = "files"                                       # win, linux: the builder's folder under the top level
# never in a --public folder, whatever put them there: game-derived data, a game save, third-party mod audio
PRIVATE_NAMES = ("rom_delta.bin", "seed_save_100.sav", "stations", "mods")
PRIVATE_SUFFIXES = (".sav", ".at3", ".nds", ".iso", ".cso", ".cia", ".3dsx", ".ctwa")
# the build computer's own paths (home and volume folders); spelled in two halves so that this file is no hit
LEAKS = tuple(a + b for a, b in ((b"/Us", b"ers/"), (b"/Vol", b"umes/"), (b"\\Us", b"ers\\")))
# an ffmpeg binary carries its configure line; these flags make the build GPL / unredistributable / LGPL v3
FFMPEG_NOT_FREE = (b"--enable-gpl", b"--enable-nonfree", b"--enable-version3")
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

ЧТО НУЖНО
- файл игры .nds: GTA Chinatown Wars для Nintendo DS, Европа (YGXP), ревизия 0 - обязательно;
- образ PSP-версии .iso - по желанию (музыка лучшего качества и 6 станций PSP);
- папка радио-мода - по желанию (станции GTA IV);
- dspfirm.cdc с вашей консоли - по желанию (звуковая прошивка).
Игры, образа и мода в этой папке нет и быть не должно: сборщик берёт их только из ваших файлов.

ЧТО В ПАПКЕ
Части сборщика: ctw.py, ctwbuild/, app/, profiles/, data/ (рецепт, описание сборки, значки станций, программа
порта ctw-port.elf, карта прогрева romhot_seed.bin), bin/dspenc.
Сторонние программы (как есть): bin/makerom (Project_CTR, лицензия MIT), bin/bannertool (Steveice10 и
продолжатели, лицензия MIT), bin/ffmpeg (FFmpeg; {ffmpeg}).
{tools}
Проверить, что всё на месте и работает: {check}

Всё, что сборщик делает (.cia, памятка .txt), сделано из вашей копии игры: никому это не передавайте.
{private}"""
START_RU = {
    "mac": "Дважды щёлкните «CTW Builder.command». Если macOS не даёт открыть файл: правый щелчок -> «Открыть».",
}
CHECK_RU = {"mac": "python3 -I ctw.py selfcheck"}

# win and linux: README.txt, English first, then Russian (package_readme fills both halves and wraps the lines:
# here a line is a paragraph)
README_PKG_EN = """CTW Builder - builds the port of GTA Chinatown Wars for New 3DS from your own copy of the game
Builder tag: {tag}, made {made}.
(Русский текст - ниже, под чертой.)

HOW TO START
{start}

WHAT IS NEEDED
- the game file .nds: GTA Chinatown Wars for Nintendo DS, Europe (YGXP), revision 0 - required;
- an image of the PSP version, .iso - optional (music of better quality and the 6 PSP stations);
- a radio mod folder - optional ({mod_need});
- dspfirm.cdc from your console - optional (sound firmware).
{dump}
{not_inside} Everything is done on this computer, nothing is sent to the internet.

WHAT IS INSIDE
{launcher} starts the builder. The builder itself is in the folder files: Python scripts (ctw.py, ctwbuild, \
app), profiles, data (recipe, build description, station badges, the port's program ctw-port.elf) and programs \
in files{sep}bin: dspenc (part of the builder) and third-party ones, as they are: makerom (Project_CTR, MIT \
licence), bannertool (Steveice10 and successors, MIT licence), ffmpeg (FFmpeg; {ffmpeg}).
{music}{tools}{guide}To check that everything is in place and works: {check}

Everything the builder makes (.cia, the .txt note) is made from your copy of the game: do not pass it on.
{private}"""
README_PKG_RU = """CTW Builder - сборщик порта GTA Chinatown Wars для New 3DS из вашей копии игры
Метка сборщика: {tag}, собран {made}.

КАК ЗАПУСТИТЬ
{start}

ЧТО НУЖНО
- файл игры .nds: GTA Chinatown Wars для Nintendo DS, Европа (YGXP), ревизия 0 - обязательно;
- образ PSP-версии .iso - по желанию (музыка лучшего качества и 6 станций PSP);
- папка радио-мода - по желанию ({mod_need});
- dspfirm.cdc с вашей консоли - по желанию (звуковая прошивка).
{dump}
{not_inside} Всё делается на этом компьютере, в интернет ничего не отправляется.

ЧТО ВНУТРИ
{launcher} запускает сборщик. Сам сборщик лежит в папке files: скрипты Python (ctw.py, ctwbuild, app), profiles, \
data (рецепт, описание сборки, значки станций, программа порта ctw-port.elf) и программы в files{sep}bin: dspenc \
(часть сборщика) и сторонние, как есть: makerom (Project_CTR, лицензия MIT), bannertool (Steveice10 и \
продолжатели, лицензия MIT), ffmpeg (FFmpeg; {ffmpeg}).
{music}{tools}{guide}Проверить, что всё на месте и работает: {check}

Всё, что сборщик делает (.cia, памятка .txt), сделано из вашей копии игры: никому это не передавайте.
{private}"""
WINDOW_EN = ("The window is shown by {browsers}; without them the builder opens as a tab of the default browser. "
             "The window's texts are Russian or English: the RU | EN switch is at its top right. "
             "To finish, close the builder's window.")
WINDOW_RU = ("Окно показывает {browsers}; без них сборщик откроется вкладкой в браузере по умолчанию. "
             "Надписи в окне - на русском или английском: переключатель RU | EN справа вверху. "
             "Чтобы закончить, закройте окно сборщика.")
PKG_START = {                                              # launcher kind -> (English, Russian); a line = a paragraph
    "win": (
        "Unpack the whole archive, then double-click CTW Builder (the file CTW Builder.exe). The builder opens in a "
        "window of its own. " + WINDOW_EN.format(browsers="Microsoft Edge or Google Chrome") + "\n"
        "Windows may say \"Windows protected your PC\" (SmartScreen), because the program is not signed: press "
        "\"More info\", then \"Run anyway\". If an antivirus blocks CTW Builder.exe, start files\\CTW Builder.bat "
        "instead: it starts the same builder, with a console window.\n"
        "Nothing has to be installed when the package has its own Python (the folder files\\python). Without that "
        "folder: install Python 3.9 or newer (Microsoft Store or python.org) and start files\\CTW Builder.bat.",
        "Распакуйте весь архив и дважды щёлкните CTW Builder (файл CTW Builder.exe). Сборщик откроется в своём "
        "окне. " + WINDOW_RU.format(browsers="Microsoft Edge или Google Chrome") + "\n"
        "Windows может показать «Система Windows защитила ваш компьютер» (SmartScreen), потому что программа не "
        "подписана: нажмите «Подробнее», затем «Выполнить в любом случае». Если CTW Builder.exe блокирует "
        "антивирус, запустите files\\CTW Builder.bat: он запускает тот же сборщик, с окном консоли.\n"
        "Ставить ничего не нужно, если в пакете есть свой Python (папка files\\python). Без этой папки: установите "
        "Python 3.9 или новее (Microsoft Store или python.org) и запустите files\\CTW Builder.bat."),
    "win-bat": (
        "Unpack the whole archive, then double-click CTW Builder.bat (this package was made without "
        "CTW Builder.exe). A console window and the builder's window open. "
        + WINDOW_EN.format(browsers="Microsoft Edge or Google Chrome") + "\n"
        "Needs Python 3.9 or newer (Microsoft Store or python.org), or the \"embeddable\" Python in the folder "
        "files\\python.",
        "Распакуйте весь архив и дважды щёлкните CTW Builder.bat (этот пакет собран без CTW Builder.exe). "
        "Откроются окно консоли и окно сборщика. "
        + WINDOW_RU.format(browsers="Microsoft Edge или Google Chrome") + "\n"
        "Нужен Python 3.9 или новее (Microsoft Store или python.org) либо «переносной» Python в папке "
        "files\\python."),
    "linux": (
        "Unpack the archive. In the file manager: right click ctw-builder.sh - \"Run as a program\" (the name "
        "differs between file managers; a plain double click often opens the file as text).\n"
        "Or in a terminal, in this folder:    sh ctw-builder.sh\n"
        "The builder opens in a window of its own. "
        + WINDOW_EN.format(browsers="Chrome, Chromium, Edge or Brave") + "\n"
        "Needs python3, version 3.9 or newer; for the file dialogs zenity or kdialog (without them a path is pasted "
        "into the field in the window).",
        "Распакуйте архив. В файловом менеджере: правый щелчок по ctw-builder.sh - «Запустить как программу» "
        "(название зависит от файлового менеджера; простой двойной щелчок часто открывает файл как текст).\n"
        "Или в терминале, в этой папке:    sh ctw-builder.sh\n"
        "Сборщик откроется в своём окне. " + WINDOW_RU.format(browsers="Chrome, Chromium, Edge или Brave") + "\n"
        "Нужен python3 версии 3.9 или новее; для окон выбора файлов - zenity или kdialog (без них путь "
        "вставляется в поле в окне)."),
}
PKG_CHECK = {
    "win": ("in a console, in the folder files:\n    python\\python.exe -I -X utf8 ctw.py selfcheck\n"
            "(with an installed Python: py -3 in place of python\\python.exe)",
            "в консоли, в папке files:\n    python\\python.exe -I -X utf8 ctw.py selfcheck\n"
            "(с установленным Python: py -3 вместо python\\python.exe)"),
    "linux": ("python3 -I files/ctw.py selfcheck", "python3 -I files/ctw.py selfcheck"),
}
# the README's lines about the radio mod: (without the stations pack, with it), each (English, Russian)
PKG_MOD = {
    "mod_need": (("GTA IV / EFLC stations", "станции GTA IV / EFLC"),
                 ("four more GTA IV / EFLC stations; seven are already inside",
                  "ещё четыре станции GTA IV / EFLC; семь уже есть внутри")),
    "not_inside": (("The game, the image and the mod are not in this package and must not be: the builder takes "
                    "them from your files only.",
                    "Игры, образа и мода в этом пакете нет и быть не должно: сборщик берёт их только из ваших файлов."),
                   ("The game and the image are not in this package and must not be: the builder takes them from "
                    "your files only.",
                    "Игры и образа в этом пакете нет и быть не должно: сборщик берёт их только из ваших файлов.")),
    "music": (("The radio mod is a fan-made mod for the PSP version of the game. The mod's page: "
               + stationpack.audio.MOD_PAGE + "\n",
               "Радио-мод - фанатский мод для PSP-версии игры. Страница мода: " + stationpack.audio.MOD_PAGE + "\n"),
              ("Third-party music: files{sep}stations holds seven radio stations of a fan-made radio mod (GTA IV / "
               "EFLC stations), as they are in the mod. The mod's page: " + stationpack.audio.MOD_PAGE + "\n",
               "Сторонняя музыка: в папке files{sep}stations лежат семь радиостанций фанатского радио-мода (станции "
               "GTA IV / EFLC), без изменений. Страница мода: " + stationpack.audio.MOD_PAGE + "\n")),
}
# the README's line about the forms of the dump the package takes: (without the ROM delta, with it), (English, Russian)
PKG_DUMP = (("The game file must be a decrypted dump (.nds, or a .zip with it): a \"regular\" (encrypted) dump is not "
             "taken by this package.",
             "Файл игры должен быть расшифрованным дампом (.nds или .zip с ним): «обычный» (зашифрованный) дамп этот "
             "пакет не принимает."),
            ("The game file may be a \"regular\" (encrypted) or a decrypted dump (.nds, or a .zip with it).",
             "Файл игры может быть «обычным» (зашифрованным) или расшифрованным дампом (.nds или .zip с ним)."))
README_WIDTH = 100


def engine_dir(out, platform):
    """where the builder itself (ctw.py, app/, data/ ...) is in the release folder out of that platform"""
    return Path(out) if platform == "mac" else Path(out) / ENGINE_DIR


def readme_name(platform):
    return "ПРОЧТИ.txt" if platform == "mac" else "README.txt"


def package_readme(platform, kind, launcher, tag, made, public, absent, guide, pack=False, delta=False):
    """README.txt of a win / linux folder: English, a rule, Russian; lines of README_WIDTH at most.  kind:
    PKG_START's key; absent: the programs files/bin lacks; guide: the guide's file name in files/ or None; pack:
    the stations pack is in files/stations; delta: files/data/rom_delta.bin is in a public package"""
    sep = "\\" if platform == "win" else "/"
    halves = []
    for i, text in enumerate((README_PKG_EN, README_PKG_RU)):
        en = i == 0
        if not absent:
            tools = ""
        elif en:
            tools = (f"files{sep}bin lacks now: {', '.join(absent)}. Put these programs for your system there: "
                     "without makerom and bannertool nothing can be built, without ffmpeg and dspenc there is no "
                     "PSP or mod music.\n")
        else:
            tools = (f"В папке files{sep}bin сейчас нет: {', '.join(absent)}. Положите туда эти программы для "
                     "вашей системы: без makerom и bannertool сборка не работает, без ffmpeg и dspenc нет музыки "
                     "PSP и мода.\n")
        if public:
            ffmpeg = ("an LGPL build: a GPL build is not put into a package to give away" if en else
                      "сборка под лицензией LGPL: сборку GPL в пакет для раздачи сборщик не кладёт")
            private = ""
        else:
            ffmpeg = ("FFmpeg builds have their own licence, LGPL or GPL; a GPL build may not be passed on without "
                      "its source code" if en else
                      "у сборок FFmpeg своя лицензия - LGPL или GPL; сборку GPL нельзя раздавать без её исходного кода")
            private = ("\nDO NOT PUBLISH: this folder holds files/data/rom_delta.bin (made from game data) and maybe a "
                       "test save.\n" if en else
                       "\nНЕ ВЫКЛАДЫВАТЬ В ИНТЕРНЕТ: в этой папке есть files/data/rom_delta.bin (сделан из данных "
                       "игры) и, возможно, тестовое сохранение.\n")
        halves.append(text.format(
            tag=tag, made=made, start=PKG_START[kind][i], check=PKG_CHECK[platform][i], launcher=launcher, sep=sep,
            ffmpeg=ffmpeg, tools=tools, private=private, dump=PKG_DUMP[bool(delta)][i],
            **{k: v[bool(pack)][i].format(sep=sep) for k, v in PKG_MOD.items()},
            guide=("" if not guide else f"The full guide: files{sep}{guide}\n" if en else
                   f"Подробное руководство (на английском): files{sep}{guide}\n")))
    text = (halves[0] + "\n" + "-" * README_WIDTH + "\n\n" + halves[1]).replace("CTW Builder", "CTW\xa0Builder")
    return "\n".join("\n".join(textwrap.wrap(line, README_WIDTH, break_long_words=False, break_on_hyphens=False))
                     if len(line) > README_WIDTH else line
                     for line in text.split("\n")).replace("\xa0", " ")       # a file's name stays on one line


def host_platform(name=None):
    """--platform's name for a sys.platform (default: this system)"""
    name = sys.platform if name is None else name
    return "mac" if name == "darwin" else "win" if name in ("win32", "cygwin") else "linux"


def private_left(out, pack=None, delta=None):
    """the files and folders of the folder out a public one must not hold (PRIVATE_NAMES / PRIVATE_SUFFIXES),
    as sorted relative paths.  pack: the relative path of the embedded stations pack (stationpack.py) when one was
    given - that folder and the files its index.json lists are then accepted there, and nowhere else.  delta: the
    relative path of the ROM delta (--rom-delta) - that one file is accepted at that place, and nowhere else"""
    out = Path(out)
    ok = {delta} if delta and (out / delta).is_file() and not (out / delta).is_symlink() else set()
    if pack and not (out / pack).is_symlink():
        ok |= {pack} | {f"{pack}/{n}" for n in stationpack.listed(out / pack)}
    return sorted(rel for p in out.rglob("*") for rel in [p.relative_to(out).as_posix()]
                  if rel not in ok and (p.name in PRIVATE_NAMES or p.is_symlink() and rel.startswith(f"{pack}/")
                                        or (p.is_file() and p.suffix.lower() in PRIVATE_SUFFIXES)))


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


def not_free(p):
    """the FFMPEG_NOT_FREE flags an ffmpeg binary names in its configure line, sorted"""
    found, tail = set(), b""
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            found.update(m for m in FFMPEG_NOT_FREE if m in tail + block)
            tail = block[-32:]
    return sorted(m.decode("ascii") for m in found)


def make(out, tag=None, platform=None, public=False, tools_dir=None, launcher_exe=None, stations_pack=None,
         rom_delta=None):
    """write the folder; returns lines to print.  platform: mac / win / linux (default: this system); public: a
    folder without anything private (the module's text); tools_dir: where that platform's tool programs are;
    launcher_exe (win only): the compiled "CTW Builder.exe" - without it the .bat is the top level's launcher;
    stations_pack (public only): the embedded stations pack, a folder or a tar (stationpack.py) -> ENGINE/stations;
    rom_delta (public only): a rom_delta.bin file (rom.read_delta checks it) -> ENGINE/data/rom_delta.bin"""
    platform = platform or host_platform()
    if platform not in PLATFORMS:
        raise BundleError(f"--platform {platform}: want one of {', '.join(PLATFORMS)}")
    launcher, os_name = PLATFORMS[platform]
    native = platform == host_platform()
    out = Path(out).expanduser().resolve()
    if out == B or B in out.parents or out in B.parents:
        raise BundleError(f"{out}: choose a folder outside builder/ (and not one that contains it)")
    if out.exists() and any(out.iterdir()) and not any(
            (d / "data" / "bundle.json").is_file() for d in (out, out / ENGINE_DIR)):     # either layout
        raise BundleError(f"{out} exists and is not an earlier release folder: give an empty or new folder")
    if (B / "data" / "bundle.json").is_file():
        raise BundleError("this is already a release folder: run bundle from the project")
    if tools_dir and not Path(tools_dir).is_dir():
        raise BundleError(f"--tools {tools_dir}: no such folder")
    if launcher_exe and platform != "win":
        raise BundleError(f"--launcher is the Windows program {WIN_EXE}: it goes with --platform win only")
    if launcher_exe and not Path(launcher_exe).is_file():
        raise BundleError(f"--launcher {launcher_exe}: no such file")
    if stations_pack and not public:
        raise BundleError("--stations-pack is for --public only: a private folder takes the user's own mod folder")
    if rom_delta and not public:
        raise BundleError("--rom-delta is for --public only: a private folder takes data/rom_delta.bin of the project")
    eng = engine_dir(out, platform)                         # the builder's own folder
    index = []
    if rom_delta:                                           # checked before anything is removed or written
        if platform == "mac":
            raise BundleError("--rom-delta goes with --platform win or linux: the Mac package is the app "
                              "(ctw.py app --public --rom-delta)")
        if not Path(rom_delta).expanduser().is_file():
            raise BundleError(f"--rom-delta {rom_delta}: no such file")
        try:
            rom.read_delta(Path(rom_delta).expanduser())
        except rom.RomError as e:
            raise BundleError(f"--rom-delta {rom_delta}: {e}")
    if stations_pack:                                       # checked before anything is removed or written
        src = Path(stations_pack).expanduser().resolve()
        if platform == "mac":
            raise BundleError("--stations-pack goes with --platform win or linux: the Mac package is the app "
                              "(ctw.py app --public --stations-pack)")
        if not src.exists():
            raise BundleError(f"--stations-pack {stations_pack}: no such folder or file")
        if out == src or out in src.parents:
            raise BundleError(f"--stations-pack {stations_pack}: it is inside the output folder, which is replaced")

    def tool_source(name):                                  # the program for the folder's platform, or None
        if tools_dir:
            p = Path(tools_dir).expanduser().resolve() / exe(name, os_name)
            return p if p.is_file() else None
        p = ROOT / TOOLS[name][0]
        return p if native and not public and p.is_file() else None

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
    (eng / "data").mkdir(parents=True)
    (eng / "bin").mkdir()
    msg = []
    if stations_pack:
        try:
            index = stationpack.embed(stations_pack, eng / stationpack.DIR, eng / ".pack")
        except stationpack.PackError as e:
            shutil.rmtree(out)
            raise BundleError(f"--stations-pack: {e}")
        shutil.rmtree(eng / ".pack", ignore_errors=True)
        msg.append(f"{stationpack.DIR}/: the stations pack -> " + ", ".join(f"a{i['slot']} {i['name']}" for i in index)
                   + f" ({sum(i['bytes'] for i in index) >> 20} MB of .at3; THIRD-PARTY music: only for packages "
                     f"given out while the repository is private)")

    for f in OURS:
        (eng / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(B / f, eng / f)
    for d in ("ctwbuild", "app"):
        shutil.copytree(B / d, eng / d, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
    shutil.copytree(B / "data" / "icons", eng / "data" / "icons", ignore=shutil.ignore_patterns(".DS_Store"))
    kind = platform                                         # which "how to start" text (PKG_START)
    if launcher_exe:                                        # the program on top, the .bat as its fallback inside
        shutil.copy2(launcher_exe, out / WIN_EXE)
        shutil.copy2(B / launcher, eng / launcher)
        launcher = WIN_EXE
    else:
        shutil.copy2(B / launcher, out / launcher)
        if platform == "win":
            kind = "win-bat"
            msg.append(f"{WIN_EXE}: no --launcher FILE given (the program compiled from builder/launcher/) - "
                       f"'{launcher}' is the folder's launcher instead: a console window, and it needs an installed "
                       f"Python or files/python/python.exe")
    if os_name == "posix":
        (out / launcher).chmod(0o755)
    shutil.copy2(elf, eng / "data" / "ctw-port.elf")
    delta = B / "data" / "rom_delta.bin"
    private = []
    if public:
        if rom_delta:
            shutil.copyfile(Path(rom_delta).expanduser(), eng / "data" / "rom_delta.bin")
            msg.append("data/rom_delta.bin: the ROM delta of --rom-delta (game-derived, 2 KB: only for packages "
                       "given out while the repository is private) - the folder takes encrypted dumps too")
        msg.append("public folder: data/seed_save_100.sav is left out, so is data/rom_delta.bin unless --rom-delta "
                   "gives it - "
                   + ("it takes encrypted and decrypted dumps" if rom_delta else "it takes decrypted dumps only")
                   + " and has no 'starter save' option; mod audio: "
                   + ("the stations pack only (--stations-pack)" if index else "none"))
        hot = B / "data" / "romhot_seed.bin"                # ours to give (block heat only, no game bytes)
        if hot.is_file():
            shutil.copyfile(hot, eng / "data" / hot.name)
            msg.append(f"data/{hot.name}: copied - {SEEDS[hot.name][0]}")
        else:
            msg.append(f"data/{hot.name}: not here - without it: {SEEDS[hot.name][0]}")
    else:
        if delta.is_file():
            shutil.copy2(delta, eng / "data" / "rom_delta.bin")
            msg.append("data/rom_delta.bin: copied (PRIVATE, game-derived: the folder must not be published)")
        else:
            msg.append("data/rom_delta.bin: not here - the folder will take decrypted dumps only (encrypted ones need "
                       "the ROM delta)")
        private = ["data/rom_delta.bin"] + copy_seeds(eng / "data", msg, "data")
    tools, absent = {}, []
    for name, (src, need) in TOOLS.items():
        p, dst = tool_source(name), eng / "bin" / exe(name, os_name)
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
            shutil.copy2(guide, eng / "BUILDER_GUIDE.md")
    else:
        guide = None
        ru = ROOT / "docs" / "BUILDER_RU.md"
        if ru.is_file():
            shutil.copy2(ru, eng / "BUILDER_RU.md")

    made = datetime.datetime.now()
    tag = tag or made.strftime("%Y%m%d")
    info = {"format": "ctw-builder-bundle", "tag": tag, "made": made.strftime("%Y-%m-%d %H:%M"),
            "platform": platform, "public": bool(public),
            "elf_sha256": _sha256(eng / "data" / "ctw-port.elf"),
            "recipe_sha256": _sha256(eng / "data" / "prep_recipe.json"), "tools": tools,
            "stations": [i["slot"] for i in index], "stations_pack": bool(index), "rom_delta": (eng / "data" / "rom_delta.bin").is_file(),
            "private": private, "third_party": sorted(n for n in tools if n != "dspenc") + (["stations"] if index else [])}
    (eng / "data" / "bundle.json").write_bytes((json.dumps(info, indent=2) + "\n").encode("utf-8"))
    if platform != "mac":
        readme = package_readme(platform, kind, launcher, tag, info["made"], public, absent,
                                "BUILDER_GUIDE.md" if guide else None, pack=bool(index), delta=info["rom_delta"])
    elif not public:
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
    # win: CR LF, and a byte order mark so that every Notepad reads the Russian half as UTF-8
    (out / readme_name(platform)).write_bytes(readme.replace("\n", "\r\n").encode("utf-8-sig") if platform == "win"
                                              else readme.encode("utf-8"))
    if public:
        left = private_left(out, pack=(eng / stationpack.DIR).relative_to(out).as_posix() if index else None,
                            delta=(eng / "data" / "rom_delta.bin").relative_to(out).as_posix() if rom_delta else None)
        if left:                                            # cannot happen by the code above: a last line of defence
            shutil.rmtree(out)
            raise BundleError(f"a private file got into the public folder ({', '.join(left)}): nothing was written")
        for rel, marks in leaks(out).items():
            msg.append(f"WARNING: {rel} holds a path of this computer ({', '.join(marks)}...): do not publish the "
                       f"folder with this file as it is (an ELF or a tool: strip its debug info)")
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    msg.insert(0, f"release folder -> {out} ({size >> 20} MB, tag {tag}, {platform}"
                  f"{', PUBLIC' if public else ', private'}); start: '{launcher}' or python3 -I "
                  f"{eng.relative_to(out) / 'ctw.py'} build ...")
    return msg
