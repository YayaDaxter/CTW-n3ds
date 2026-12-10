"""The builder's two languages: "ru" (the texts as written in the code) and "en" (the table EN below).

    tr(text, lang, **fmt)   the Russian text (a str.format template, named fields only) in lang, filled in
    T(text, **fmt)          the same, not yet rendered: a Msg; build.BuildError carries one, so a problem found
                            deep in the builder is said in the language of whoever asked (e.text(lang))
    genre(text, lang)       a station's genre (the profile's English note) in lang
    lang(x)                 "ru" or "en" from a request's "lang" (absent / unknown: "ru", what the CLI and old
                            requests get)
    system_lang()           the language a window starts in: "ru" on a Russian system, else "en"

Every request to the engine may carry "lang" (ctw.py api, app/server.py's HTTP api, `ctw.py build --lang en`).
A Russian text that has no entry in EN stays Russian; tests/test_i18n.py finds such texts in the source, so the
table is complete.  File names and the tools' own (English) details are never translated.  Standard library only."""
import os
import subprocess
import sys

LANGS = ("ru", "en")


def lang(x):
    return x if x in LANGS else "ru"


class Msg:
    """a text not yet rendered: the Russian template and its fields (a field may be a Msg or a list of them)"""

    def __init__(self, text, **fmt):
        self.text, self.fmt = text, fmt

    def tr(self, to="ru"):
        return tr(self.text, to, **self.fmt)

    def __str__(self):
        return self.tr("ru")


T = Msg


def _field(v, to):
    if isinstance(v, Msg):
        return v.tr(to)
    if isinstance(v, (list, tuple)):
        return "; ".join(_field(x, to) for x in v)
    return v


def tr(text, to="ru", **fmt):
    """text (a Russian template, a Msg, or an error carrying one as .msg) in the language `to`"""
    text = getattr(text, "msg", text)
    if isinstance(text, Msg):
        return tr(text.text, to, **dict(text.fmt, **fmt))
    text = str(text)
    if lang(to) == "en":
        text = EN.get(text, text)
    return text.format(**{k: _field(v, to) for k, v in fmt.items()}) if fmt else text


def genre(text, to="ru"):
    return GENRE_RU.get(text, text) if lang(to) == "ru" else text


def system_lang(platform=None, env=None, run=None):
    """"ru" when the system's language is Russian, else "en".  Windows: the user's UI language; macOS: the first
    of AppleLanguages (a program started from Finder has no LANG); else LC_ALL / LC_MESSAGES / LANG / LANGUAGE.
    platform, env, run(cmd) -> text: the tests give their own"""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    if platform == "win32" and run is None:
        try:
            import ctypes
            return "ru" if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x19 else "en"
        except Exception:
            return "en"
    if platform == "darwin":
        try:
            out = (run or _defaults)(["/usr/bin/defaults", "read", "-g", "AppleLanguages"])
            first = next((w.strip(' ",') for w in out.splitlines() if w.strip(' ",()')), "")
            if first:
                return "ru" if first.lower().startswith("ru") else "en"
        except Exception:
            pass
    for key in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        v = env.get(key)
        if v and v not in ("C", "POSIX"):
            return "ru" if v.lower().startswith("ru") else "en"
    return "en"


def _defaults(cmd):
    return subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=10,
                          stdin=subprocess.DEVNULL).stdout


# the profile's genre notes (builder/profiles/default.json extra_stations) in Russian
GENRE_RU = {
    "metal": "метал",
    "Chinese classical": "китайская классика",
    "electronic": "электроника",
    "Arabic hip-hop": "арабский хип-хоп",
    "post-rock": "пост-рок",
    "dancehall (GTA IV)": "дэнсхолл (GTA IV)",
    "electro/EBM (Electro-Choc, EFLC)": "электро / EBM (Electro-Choc, EFLC)",
    "Russian (GTA IV)": "русская музыка (GTA IV)",
    "funk (GTA IV)": "фанк (GTA IV)",
    "ambient (GTA IV)": "эмбиент (GTA IV)",
    "classic hip-hop (GTA IV)": "классический хип-хоп (GTA IV)",
    "jazz (GTA IV)": "джаз (GTA IV)",
    "indie / alternative rock (GTA IV)": "инди / альтернативный рок (GTA IV)",
    "80s pop (EFLC)": "поп 80-х (EFLC)",
    "disco (EFLC)": "диско (EFLC)",
    "classic rock (GTA IV)": "классический рок (GTA IV)",
}

EN = {
    # ---------------------------------------------------------------- build.py: the game file
    "Файл игры (.nds) не найден. Выберите файл своей копии GTA Chinatown Wars для Nintendo DS.":
        "Game file (.nds) not found. Choose the file of your own copy of GTA Chinatown Wars for Nintendo DS.",
    "Не удалось открыть архив с игрой: в .zip должен лежать ровно один файл .nds. ({e})":
        "Could not open the game archive: the .zip must hold exactly one .nds file. ({e})",
    "Не удалось прочитать файл игры: {e}": "Could not read the game file: {e}",
    "Не удалось открыть архив с игрой: {e}": "Could not open the game archive: {e}",
    "Это не файл игры Nintendo DS (слишком маленький). Нужен файл .nds.":
        "This is not a Nintendo DS game file (too small). A .nds file is needed.",
    "Это не файл игры Nintendo DS (или файл повреждён в самом начале). Нужен файл .nds с "
    "GTA Chinatown Wars (Европа, YGXP).":
        "This is not a Nintendo DS game file (or its very beginning is damaged). A .nds file of "
        "GTA Chinatown Wars (Europe, YGXP) is needed.",
    "американская (USA)": "USA",
    "японская": "Japan",
    "европейская": "Europe",
    "другого региона": "another region",
    "Это GTA Chinatown Wars, но версия {region}, код {code}. Сборщик работает только с "
    "европейской (код YGXP) и американской (код YGXE) версиями, ревизия 0. Нужен дамп "
    "картриджа одной из них.":
        "This is GTA Chinatown Wars, but a different version ({region}, code {code}). The builder works only with "
        "the European (code YGXP) and USA (code YGXE) versions, revision 0. A dump of one of those cartridges "
        "is needed.",
    "Это не файл игры Nintendo DS. Нужен файл .nds с GTA Chinatown Wars (Европа, YGXP).":
        "This is not a Nintendo DS game file. A .nds file of GTA Chinatown Wars (Europe, YGXP) is needed.",
    "Это другая игра (код {code}). Нужна GTA Chinatown Wars для Nintendo DS, европейская "
    "(код YGXP) или американская (код YGXE) версия, ревизия 0.":
        "This is a different game (code {code}). GTA Chinatown Wars for Nintendo DS is needed, the European "
        "(code YGXP) or USA (code YGXE) version, revision 0.",
    "Это GTA Chinatown Wars (США), но ревизия {rev}. Сборщик работает только с "
    "ревизией 0 (Rev. 0).":
        "This is GTA Chinatown Wars (USA), but revision {rev}. The builder works only with revision 0 (Rev. 0).",
    "Файл игры - нужная версия (YGXE, ревизия 0), но его содержимое отличается от "
    "оригинального картриджа: файл изменён, пропатчен (перевод, чит, трейнер) или "
    "повреждён. Нужен чистый дамп. Подробности: {e}":
        "The game file is the right version (YGXE, revision 0), but its contents differ from the original "
        "cartridge: the file is modified, patched (translation, cheat, trainer) or damaged. A clean dump is needed. "
        "Details: {e}",
    "рецепт ({name})": "the recipe ({name})",
    "карта прогрева сделана для европейской версии, в этой версии игры она не нужна (игра начнёт свою)":
        "the heat map was made for the European version and is not used with this one (the game starts its own)",
    "Подходит: GTA Chinatown Wars, США (YGXE), ревизия 0.":
        "OK: GTA Chinatown Wars, USA (YGXE), revision 0.",
    "  Игра подходит: GTA Chinatown Wars, США (YGXE), ревизия 0.":
        "  The game is right: GTA Chinatown Wars, USA (YGXE), revision 0.",
    "Это GTA Chinatown Wars (Европа), но ревизия {rev}. Сборщик работает только с "
    "ревизией 0 (Rev. 0).":
        "This is GTA Chinatown Wars (Europe), but revision {rev}. The builder works only with revision 0 (Rev. 0).",
    "Файл игры - нужная версия (YGXP, ревизия 0), но его содержимое отличается от оригинального "
    "картриджа: файл изменён, пропатчен (перевод, чит, трейнер) или повреждён. Нужен чистый дамп. "
    "Подробности: {e}":
        "The game file is the right version (YGXP, revision 0), but its contents differ from the original "
        "cartridge: the file is modified, patched (translation, cheat, trainer) or damaged. A clean dump is needed. "
        "Details: {e}",
    # ---------------------------------------------------------------- build.py: the PSP image, dspfirm, seeds
    "Файл PSP-версии (.iso) не найден.": "PSP version file (.iso) not found.",
    "Этот файл не похож на образ диска PSP (.iso или .cso). Нужен образ GTA Chinatown Wars для "
    "PSP. Подробности: {e}":
        "This file does not look like a PSP disc image (.iso or .cso). An image of GTA Chinatown Wars for PSP is "
        "needed. Details: {e}",
    "Образ диска PSP повреждён или обрезан. Подробности: {e}":
        "The PSP disc image is damaged or cut short. Details: {e}",
    "Это образ диска, но не игры для PSP (в нём нет PSP_GAME/PARAM.SFO). Нужен образ "
    "GTA Chinatown Wars для PSP.":
        "This is a disc image, but not of a PSP game (it has no PSP_GAME/PARAM.SFO). An image of "
        "GTA Chinatown Wars for PSP is needed.",
    "Это образ другой игры для PSP (код диска {code}). Нужен образ GTA Chinatown Wars "
    "для PSP (американская версия ULUS10490 или русский перевод на её основе).":
        "This is an image of a different PSP game (disc code {code}). An image of GTA Chinatown Wars for PSP is "
        "needed (the American version ULUS10490 or the Russian translation based on it).",
    "Это GTA Chinatown Wars для PSP, но музыка в образе не такая, как на оригинальном диске "
    "(код {code}). Возможно, в образ уже вшит радио-мод или это другая версия игры. Нужен "
    "обычный образ (американская версия ULUS10490 или русский перевод на её основе), а мод "
    "укажите отдельной папкой.":
        "This is GTA Chinatown Wars for PSP, but the music in the image is not the original disc's (code {code}). "
        "The radio mod may already be built into the image, or it is another version of the game. A plain image "
        "is needed (the American version ULUS10490 or the Russian translation based on it); give the mod as a "
        "separate folder.",
    "Файл dspfirm.cdc не найден.": "File dspfirm.cdc not found.",
    "Выбранный файл - не звуковая прошивка dspfirm.cdc (или это пустая заглушка). Настоящий файл "
    "делает сама консоль: в меню Luma (L + вниз + Select) -> Miscellaneous options -> "
    "Dump DSP firmware; он появится на SD-карте в папке 3ds. Можно собрать и без него.":
        "The chosen file is not the sound firmware dspfirm.cdc (or it is an empty placeholder). The console itself "
        "makes the real file: Luma menu (L + Down + Select) -> Miscellaneous options -> Dump DSP firmware; it "
        "appears on the SD card in the 3ds folder. A build without it is possible too.",
    "в этой копии сборщика нет файла data/{name}": "this copy of the builder has no file data/{name}",
    "файл data/{name} не читается: {e}": "the file data/{name} cannot be read: {e}",
    "файл data/{name} не подходит: {why}": "the file data/{name} does not fit: {why}",
    "В этой копии сборщика нет тестового сохранения (data/seed_save_100.sav). Снимите галочку "
    "«Начать с тестового сохранения» (--starter-save) или возьмите полную копию сборщика.":
        "This copy of the builder has no test save (data/seed_save_100.sav). Untick \"Start from the test save\" "
        "(--starter-save) or get a full copy of the builder.",
    "Не удалось прочитать тестовое сохранение: {e}": "Could not read the test save: {e}",
    "Тестовое сохранение в сборщике (data/seed_save_100.sav) повреждено: игра его не примет. "
    "Снимите галочку «Начать с тестового сохранения» (--starter-save). Подробности: {why}":
        "The test save in the builder (data/seed_save_100.sav) is damaged: the game will not take it. "
        "Untick \"Start from the test save\" (--starter-save). Details: {why}",
    # ---------------------------------------------------------------- build.py: describe
    "Подходит: GTA Chinatown Wars, Европа (YGXP), ревизия 0.":
        "OK: GTA Chinatown Wars, Europe (YGXP), revision 0.",
    "Подходит: GTA Chinatown Wars для PSP ({disc}).": "OK: GTA Chinatown Wars for PSP ({disc}).",
    "Найдено файлов .at3: {n}.": ".at3 files found: {n}.",
    "В этой папке нет файлов .at3. Выберите папку мода, в которой лежат "
    "RADIO1.at3, DFA.at3 и другие (обычно это папка Audio).":
        "This folder has no .at3 files. Choose the mod's folder that holds RADIO1.at3, DFA.at3 and the others "
        "(usually the Audio folder).",
    "Подходит.": "OK.",
    # ---------------------------------------------------------------- build.py: the build
    "{n} МБ": "{n} MB",
    "нет такой станции: номер {x}": "no such station: number {x}",
    "в образе PSP нет файла {x}": "the PSP image has no file {x}",
    "в папке мода нет файла {x}": "the mod folder has no file {x}",
    "станция {x} берётся из образа PSP, а он не указан": "station {x} comes from the PSP image, which is not given",
    "станция {x} берётся из мода, а папка мода не указана":
        "station {x} comes from the mod, and the mod folder is not given",
    "Сборка остановлена.": "Build stopped.",
    "Нет файла {path} (--emu-elf).": "No file {path} (--emu-elf).",
    "готовая программа порта (ctw-port.elf)": "the port's program (ctw-port.elf)",
    "рецепт (prep_recipe.json)": "the recipe (prep_recipe.json)",
    "описание сборки (ctw.rsf)": "the build description (ctw.rsf)",
    "профиль (default.json)": "the profile (default.json)",
    "В сборщике не хватает файла: {what}, ожидался здесь: {path}. "
    "Возьмите полную копию сборщика.":
        "The builder lacks a file: {what}, expected here: {path}. Get a full copy of the builder.",
    "В сборщике не хватает программы {tool} (ожидалась в {path}).":
        "The builder lacks the program {tool} (expected in {path}).",
    "Метка сборки (tag) может состоять только из латинских букв, цифр, точки, - и _.":
        "The build tag may consist only of Latin letters, digits, the dot, - and _.",
    "Не указана папка, куда положить результат.": "The folder for the result is not given.",
    "Не удалось создать папку для результата: {e}": "Could not create the folder for the result: {e}",
    "Временные файлы удалены: в папке {out} остался только результат.":
        "Temporary files removed: the folder {out} holds the result only.",
    "Заготовки оставлены в {work} (--keep-work).": "Work files are kept in {work} (--keep-work).",
    "Готово": "Done",
    "  Не удалось убрать за собой: {e}": "  Could not clean up: {e}",
    "Шаг 1 из 5. Проверяю файл игры...": "Step 1 of 5. Checking the game file...",
    "  Игра подходит: GTA Chinatown Wars, Европа (YGXP), ревизия 0.":
        "  The game is right: GTA Chinatown Wars, Europe (YGXP), revision 0.",
    "  Образ PSP подходит ({disc}).": "  The PSP image is right ({disc}).",
    "В папке мода нет файлов .at3. Выберите папку, в которой лежат RADIO1.at3, DFA.at3 "
    "и другие (обычно это папка Audio внутри мода).":
        "The mod folder has no .at3 files. Choose the folder that holds RADIO1.at3, DFA.at3 and the others "
        "(usually the Audio folder inside the mod).",
    "  Станции мода: встроенные в программу.": "  Mod stations: the ones built into the program.",
    "Не могу добавить выбранные станции: {notes}.": "Cannot add the chosen stations: {notes}.",
    "  Внимание: {note} - пропущено.": "  Warning: {note} - skipped.",
    "В этой копии сборщика старая программа порта: она не найдёт станции мода внутри .cia, "
    "если нет музыки из образа PSP. Укажите образ PSP или возьмите новую копию сборщика.":
        "This copy of the builder has an old port program: it will not find the mod stations inside the .cia "
        "without the music from the PSP image. Give the PSP image or get a new copy of the builder.",
    "Для музыки сборщику нужна программа {what} (ожидалась здесь: {path}). "
    "Без неё можно собрать только вариант без PSP-музыки и мода.":
        "For music the builder needs the program {what} (expected here: {path}). "
        "Without it only a build without the PSP music and the mod is possible.",
    "На диске с папкой результата мало места: свободно {free}, на время "
    "сборки нужно около {peak}. Освободите место или выберите другую "
    "папку.":
        "Not enough space on the disk of the result folder: {free} free, the build needs about {peak} while it "
        "runs. Free some space or choose another folder.",
    "  Место на диске: на время сборки около {peak}, после неё останется около "
    "{final}; свободно {free}.":
        "  Disk space: about {peak} while the build runs, about {final} stays after it; {free} free.",
    "Шаг 2 из 5. Готовлю код игры для порта (из вашего файла игры)...":
        "Step 2 of 5. Preparing the game code for the port (from your game file)...",
    "Не удалось подготовить код игры: {e}": "Could not prepare the game code: {e}",
    "Заставка из файла игры получилась не такой, как ожидалось (внутренняя ошибка сборщика).":
        "The splash picture made from the game file is not the expected one (internal builder error).",
    "Шаг 3 из 5. Делаю значок и баннер для меню HOME...": "Step 3 of 5. Making the icon and banner for the HOME menu...",
    "  Объёмный баннер не получился ({e}); будет простой плоский.":
        "  The 3D banner could not be made ({e}); a plain flat one is used.",
    "Шаг 4 из 5. Перевожу музыку в формат консоли: {files} файлов, из них дополнительных "
    "станций {stations}. Это самый долгий шаг (от нескольких минут; длинные станции мода - дольше)...":
        "Step 4 of 5. Converting the music to the console's format (files: {files}, extra stations among them: "
        "{stations}). This is the longest step (several minutes or more; long mod stations take longer)...",
    ": уже готово (сделано раньше)": ": ready (made earlier)",
    "Музыка: {p} %": "Music: {p}%",
    "Не удалось перевести музыку: {e}. Проверьте, что образ PSP и файлы мода целые.":
        "Could not convert the music: {e}. Check that the PSP image and the mod files are intact.",
    "Не удалось перевести музыку: {e}. Проверьте, что образ PSP и файлы мода целые; на Mac с "
    "процессором Apple для ffmpeg нужна Rosetta.":
        "Could not convert the music: {e}. Check that the PSP image and the mod files are intact; on a Mac with "
        "Apple silicon ffmpeg needs Rosetta.",
    "Шаг 4 из 5. Музыки PSP и мода нет - в игре будет родной звук версии DS (5 станций).":
        "Step 4 of 5. No PSP music and no mod - the game gets the DS version's own sound (5 stations).",
    "Шаг 5 из 5. Собираю данные и файл .cia...": "Step 5 of 5. Putting the data and the .cia file together...",
    "  Внимание: у станции a{slot} {name} нет своего значка - в игре будет серая "
    "плашка с номером {slot}.":
        "  Warning: station a{slot} {name} has no icon of its own - the game shows a grey plate with the "
        "number {slot}.",
    "Вид: чистая сборка для игрока - без логов и отметок ошибок.":
        "Kind: a clean build for a player - no logs, no bug marks.",
    "Вид: тестовая сборка - игра пишет логи и отметки ошибок в папку 3ds/ctw_logs на SD-карте, в меню ZL+ZR "
    "есть страница TEST.":
        "Kind: a test build - the game writes logs and bug marks to the folder 3ds/ctw_logs on the SD card, the "
        "ZL+ZR menu has a TEST page.",
    "  Карта прогрева вложена: первый запуск игры будет быстрее.":
        "  Preload map included: the first start of the game is faster.",
    "  Карта прогрева не вложена ({why}) - на сборку это не влияет, первый запуск будет чуть медленнее.":
        "  Preload map not included ({why}) - the build is not affected, the first start is a little slower.",
    "Тестовое сохранение вложено (всё открыто, 100 %): игра начнётся с него, если в ней ещё нет своего "
    "сохранения.":
        "Test save included (everything unlocked, 100 %): the game starts from it when it has no save of its "
        "own yet.",
    "Сборка получается больше 4 ГБ ({size}) - такой файл не поместится на SD-карту "
    "консоли. Уберите часть станций.":
        "The build is larger than 4 GB ({size}) - such a file does not fit on the console's SD card. "
        "Remove some stations.",
    "Упаковка .cia (makerom)...": "Packing the .cia (makerom)...",
    "Не удалось упаковать .cia: {e}": "Could not pack the .cia: {e}",
    "Проверяю готовый .cia...": "Checking the finished .cia...",
    "Готовый .cia не прошёл проверку (его нельзя ставить на консоль): {bad}":
        "The finished .cia failed the check (it must not be installed on a console): {bad}",
    "Готово: {path} ({size}).": "Done: {path} ({size}).",
    "Важно:": "Important:",
    "Звуковая прошивка не вложена: для звука на SD-карте должен быть файл 3ds/dspfirm.cdc "
    "(меню Luma -> Miscellaneous options -> Dump DSP firmware).":
        "Sound firmware not included: for sound the SD card must have the file 3ds/dspfirm.cdc "
        "(Luma menu -> Miscellaneous options -> Dump DSP firmware).",
    "Как установить - в файле {name}.txt рядом с .cia.": "How to install: see the file {name}.txt next to the .cia.",
    # ---------------------------------------------------------------- build.py: the notes after a build
    "Игра самостоятельная: всё нужное уже внутри .cia. Папку 3ds/ctw на SD-карте эта сборка не использует.":
        "The game is self-contained: everything it needs is inside the .cia. This build does not use the folder "
        "3ds/ctw on the SD card.",
    "Сохранение и настройки хранятся внутри установленной игры. Если удалить игру, сохранение удалится вместе с "
    "ней. Перед удалением или переустановкой сохраните его: меню ZL+ZR -> Export save to SD (файл "
    "3ds/ctw_save/ctw.sav на SD-карте).":
        "The save and the settings are kept inside the installed game. Deleting the game deletes the save with "
        "it. Before deleting or reinstalling, export it: ZL+ZR menu -> Export save to SD (the file "
        "3ds/ctw_save/ctw.sav on the SD card).",
    "Перенести старое сохранение: положите его на SD-карту как 3ds/ctw_save/ctw.sav, в игре откройте меню ZL+ZR "
    "-> Import save from SD и перезапустите игру.":
        "To bring an old save over: put it on the SD card as 3ds/ctw_save/ctw.sav, in the game open the ZL+ZR "
        "menu -> Import save from SD and restart the game.",
    "Это тестовая сборка: логи и отметки ошибок игра пишет на SD-карту в папку 3ds/ctw_logs.":
        "This is a test build: the game writes logs and bug marks to the folder 3ds/ctw_logs on the SD card.",
    # ---------------------------------------------------------------- build.py: the memo next to the .cia
    "{name} - порт GTA Chinatown Wars для New 3DS, собран {made} (метка {tag}).":
        "{name} - a port of GTA Chinatown Wars for New 3DS, built {made} (tag {tag}).",
    "Файл сделан из вашей копии игры: никому его не передавайте и не выкладывайте.":
        "The file is made from your copy of the game: do not give it to anyone and do not upload it.",
    "РУССКИЙ ТЕКСТ НИЖЕ (английский - выше, содержание то же)":
        "THE SAME TEXT IN RUSSIAN IS BELOW (the English text is above)",
    "КАК УСТАНОВИТЬ": "HOW TO INSTALL",
    "1. Скопируйте {name} на SD-карту консоли (в любую папку, например cias).":
        "1. Copy {name} to the console's SD card (any folder, for example cias).",
    "2. На консоли откройте FBI -> SD -> найдите файл -> Install and delete CIA.":
        "2. On the console open FBI -> SD -> find the file -> Install and delete CIA.",
    "3. Игра появится в меню HOME. Всё нужное уже внутри: ничего больше на карту класть не надо.":
        "3. The game appears in the HOME menu. Everything it needs is inside: nothing else goes on the card.",
    "СОХРАНЕНИЕ": "THE SAVE",
    "Сохранение и настройки игра хранит внутри себя (как обычные игры 3DS), а не в папке на SD-карте.":
        "The game keeps its save and settings inside itself (as ordinary 3DS games do), not in a folder on the "
        "SD card.",
    "ВНИМАНИЕ: если удалить игру, сохранение удалится вместе с ней. Новую версию игры ставьте поверх старой,":
        "WARNING: deleting the game deletes the save with it. Install a new version of the game over the old one,",
    "не удаляя её. Но перед удалением или переустановкой лучше сохранить его на карту:":
        "without deleting it. Before deleting or reinstalling it is still better to export the save to the card:",
    "  меню ZL+ZR -> Export save to SD. Файл появится на SD-карте: 3ds/ctw_save/ctw.sav.":
        "  ZL+ZR menu -> Export save to SD. The file appears on the SD card: 3ds/ctw_save/ctw.sav.",
    "КАК ПЕРЕНЕСТИ СТАРОЕ СОХРАНЕНИЕ": "HOW TO BRING AN OLD SAVE OVER",
    "1. На компьютере скопируйте файл сохранения на SD-карту так, чтобы получилось 3ds/ctw_save/ctw.sav.":
        "1. On the computer copy the save file to the SD card so that it becomes 3ds/ctw_save/ctw.sav.",
    "   (Сохранение прошлых тестовых сборок лежит на карте в 3ds/ctw/ctw.sav.)":
        "   (The save of earlier test builds is on the card in 3ds/ctw/ctw.sav.)",
    "2. Запустите игру, откройте меню ZL+ZR -> Import save from SD.":
        "2. Start the game, open the ZL+ZR menu -> Import save from SD.",
    "3. Перезапустите игру. Сохранение из файла заменит то, что было внутри игры.":
        "3. Restart the game. The save from the file replaces the one inside the game.",
    "ТЕСТОВОЕ СОХРАНЕНИЕ: в эту сборку вложено готовое сохранение (всё открыто, 100 %). Игра начнётся "
    "с него, только если в ней ещё нет своего сохранения; своё сохранение не заменяется.":
        "TEST SAVE: this build includes a ready save (everything unlocked, 100 %). The game starts from it only "
        "when it has no save of its own yet; an existing save is never replaced.",
    "ТЕСТОВАЯ СБОРКА": "TEST BUILD",
    "Игра пишет логи (log.txt, trace.txt) и отметки ошибок (страница TEST в меню ZL+ZR) на SD-карту":
        "The game writes logs (log.txt, trace.txt) and bug marks (the TEST page of the ZL+ZR menu) to the SD card,",
    "в папку 3ds/ctw_logs. Эту папку можно присылать вместе с описанием ошибки.":
        "into the folder 3ds/ctw_logs. That folder can be sent along with a bug description.",
    "ЗВУК: звуковая прошивка в сборку не вложена. На SD-карте должен быть файл 3ds/dspfirm.cdc.":
        "SOUND: the sound firmware is not included in the build. The SD card must have the file 3ds/dspfirm.cdc.",
    "Если его нет: меню Luma (L + вниз + Select) -> Miscellaneous options -> Dump DSP firmware.":
        "If it is missing: Luma menu (L + Down + Select) -> Miscellaneous options -> Dump DSP firmware.",
    "КАК УДАЛИТЬ": "HOW TO REMOVE",
    "Сначала сохраните сохранение на карту (см. выше), иначе оно пропадёт.":
        "First export the save to the card (see above), or it is lost.",
    "Системные настройки -> Управление данными -> Nintendo 3DS -> Программы -> {title} -> Удалить.":
        "System Settings -> Data Management -> Nintendo 3DS -> Software -> {title} -> Delete.",
    "Или в FBI: Titles -> {title} -> Delete title.": "Or in FBI: Titles -> {title} -> Delete title.",
    "ДОПОЛНИТЕЛЬНЫЕ РАДИОСТАНЦИИ В ЭТОЙ СБОРКЕ (после пяти станций игры)":
        "EXTRA RADIO STATIONS IN THIS BUILD (after the game's five)",
    # ---------------------------------------------------------------- api.py, app/server.py
    "Внутренняя ошибка сборщика: {kind}: {e}": "Internal builder error: {kind}: {e}",
    "ОШИБКА: {e}": "ERROR: {e}",
    "Сборка уже идёт.": "A build is already running.",
    "Файл игры GTA Chinatown Wars для Nintendo DS (.nds)": "The GTA Chinatown Wars game file for Nintendo DS (.nds)",
    "Образ PSP-версии GTA Chinatown Wars (.iso или .cso)": "The PSP version image of GTA Chinatown Wars (.iso or .cso)",
    "Файл dspfirm.cdc с SD-карты вашей консоли (папка 3ds)": "The file dspfirm.cdc from your console's SD card (3ds folder)",
    "Папка радио-мода (в ней лежат файлы .at3)": "The radio mod folder (it holds the .at3 files)",
    "Папка, куда положить готовый .cia": "The folder for the finished .cia",
    "Все файлы (*.*)": "All files (*.*)",
    "На этом компьютере нет программы для окна выбора файлов (zenity или kdialog). Вставьте полный путь "
    "в поле и нажмите Enter.":
        "This computer has no program for a file dialog (zenity or kdialog). Paste the full path into the field "
        "and press Enter.",
    "Не удалось открыть окно выбора ({e}). Вставьте путь в поле вручную.":
        "Could not open the file dialog ({e}). Paste the path into the field by hand.",
    "Окно выбора не открылось ({e}). Вставьте полный путь в поле вручную.":
        "The file dialog did not open ({e}). Paste the full path into the field by hand.",
    "Показать .cia в Finder": "Show the .cia in Finder",
    "Показать .cia в Проводнике": "Show the .cia in Explorer",
    "Открыть папку с .cia": "Open the folder with the .cia",
    "Окно сборщика само не открылось: скопируйте адрес выше в адресную строку браузера.":
        "The builder's window did not open by itself: copy the address above into a browser's address bar.",
    "Окно сборщика не показало страницу: открывается вкладка браузера.":
        "The builder's window did not show the page: a browser tab is opened.",
    "CTW Builder уже запущен: открываю его окно.": "CTW Builder is already running: opening its window.",
    "CTW Builder запущен. Чтобы закончить работу, закройте окно сборщика.":
        "CTW Builder is running. To finish, close the builder's window.",
    "Страница сборщика:": "The builder's page:",
    "Окно закрыто во время сборки: сборка останавливается.": "The window was closed during a build: the build is stopping.",
    "Сборка не остановилась за отведённое время.": "The build did not stop in the time given.",
    "Окно сборщика открыто снова: сборщик продолжает работу.": "The builder's window is open again: the builder goes on.",
    "Окно сборщика закрыто.": "The builder's window is closed.",
    "Страница сборщика давно не отвечает.": "The builder's page has not answered for a long time.",
    "CTW Builder завершил работу.": "CTW Builder has finished.",
}
