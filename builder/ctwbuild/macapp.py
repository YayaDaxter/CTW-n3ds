"""`ctw.py app OUT`: the Mac application - a real window instead of Terminal + browser (the user's request,
2026-12-03).  Writes

    OUT/CTW Builder.app
        Contents/MacOS/CTW Builder        the SwiftUI window (builder/macapp/*.swift), arm64, macOS 12+
        Contents/Helpers/                 makerom, bannertool, dspenc, ffmpeg (ad-hoc signed copies)
        Contents/Resources/engine/        ctw.py, ctwbuild/, profiles/, data/ (recipe, rsf, icons, our ELF,
                                          rom_delta.bin, romhot_seed.bin, seed_save_100.sav when they are in
                                          builder/data, bundle.json) - the window runs `python3 -I -B -u
                                          engine/ctw.py api` (ctwbuild/api.py)
        Contents/Resources/stations/      the radio mod's .at3 files of the chosen stations, unchanged, + index.json
        Contents/Resources/AppIcon.icns   our own drawing (Icon.swift; nothing from the ROM)
    OUT/ПРОЧТИ.txt, OUT/BUILDER_RU.md   how to start it, what is inside, privacy
    OUT/CTW-Builder-TAG.zip             with --zip (ditto, keeps the signature)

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

PRIVATE like the release folder: rom_delta.bin (game-derived), a GPL ffmpeg without its source offer, and the
third-party mod audio.  Never publish the app or the zip."""
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import audio, bundle

B = Path(__file__).resolve().parents[1]                    # builder/
ROOT = B.parent
SRC = B / "macapp"
APP = "CTW Builder.app"
EXE = "CTW Builder"
TARGET = "arm64-apple-macos12.0"
MOD_ID = B / "profiles" / "mod.local.json"                 # {"dir": folder in the project, "files": [{file, size, sha1}]}
ENGINE_FILES = ["ctw.py", "profiles/default.json", "data/prep_recipe.json", "data/ctw.rsf"]
SKIP = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")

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


def _run(cmd, what, cwd=None):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, cwd=cwd)
    if r.returncode:
        raise AppError(f"{what} failed ({r.returncode}): {(r.stderr or r.stdout).strip()[-2000:]}")
    return (r.stdout + r.stderr).strip()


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


def make(out, tag=None, stations="default", mod=None, zip_it=False):
    """write OUT/CTW Builder.app (+ ПРОЧТИ.txt, BUILDER_RU.md, the zip); returns lines to print"""
    out = Path(out).expanduser().resolve()
    if out == B or B in out.parents or out in B.parents:
        raise AppError(f"{out}: choose a folder outside builder/ (and not one that contains it)")
    marker = out / APP / "Contents" / "Resources" / "engine" / "data" / "bundle.json"
    if out.exists() and any(p.name != ".DS_Store" for p in out.iterdir()) and not marker.is_file():
        raise AppError(f"{out} exists and is not an earlier app folder: give an empty or new folder")
    for t in ("/usr/bin/swiftc", "/usr/bin/iconutil", "/usr/bin/codesign", "/usr/bin/plutil", "/usr/bin/ditto"):
        if not Path(t).is_file():
            raise AppError(f"{t} is missing: the Command Line Tools are needed (xcode-select --install)")
    elf = ROOT / "game" / "port3ds" / "ctw-port.elf"
    swift = sorted(SRC.glob("*.swift"))
    for p in [elf, SRC / "Info.plist"] + [B / f for f in ENGINE_FILES] + [
            ROOT / s for s, need in bundle.TOOLS.values() if need]:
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
        for d in ("MacOS", "Helpers", "Resources/engine/data", "Resources/ru.lproj"):
            (c / d).mkdir(parents=True)

        # 1. the window: Swift 5 language mode (Swift 6's strict concurrency stays off), whole-module -O
        exe = c / "MacOS" / EXE
        warn = _run(["/usr/bin/swiftc", "-O", "-parse-as-library", "-swift-version", "5", "-target", TARGET,
                     *swift, "-o", exe], "swiftc")
        if "warning:" in warn:
            msg.append("swiftc warnings:\n" + warn)

        # 2. Info.plist (version = the tag) and the Russian localisation folder (system menus in Russian)
        plist = (SRC / "Info.plist").read_text(encoding="utf-8")
        plist = plist.replace("@TAG@", tag).replace("@BUILD@", made.strftime("%Y%m%d.%H%M"))
        (c / "Info.plist").write_text(plist, encoding="utf-8")
        _run(["/usr/bin/plutil", "-lint", c / "Info.plist"], "plutil -lint")
        (c / "Resources" / "ru.lproj" / "InfoPlist.strings").write_text(
            '"CFBundleDisplayName" = "CTW Builder";\n"CFBundleName" = "CTW Builder";\n', encoding="utf-8")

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
        shutil.copytree(B / "ctwbuild", eng / "ctwbuild", ignore=SKIP)
        shutil.copytree(B / "data" / "icons", eng / "data" / "icons", ignore=SKIP)
        shutil.copyfile(elf, eng / "data" / "ctw-port.elf")
        delta = B / "data" / "rom_delta.bin"
        if delta.is_file():
            shutil.copyfile(delta, eng / "data" / "rom_delta.bin")
            msg.append("engine/data/rom_delta.bin: copied (PRIVATE, game-derived: the app must not be published)")
        else:
            msg.append("engine/data/rom_delta.bin: not here - the app will take decrypted dumps only")
        # the heat map every build carries and the 100 % save of the "starter save" checkbox (build.resources)
        private = ["engine/data/rom_delta.bin"] + bundle.copy_seeds(eng / "data", msg, "engine/data") + ["stations/"]

        # 5. the radio mod's stations, unchanged (checked against MOD_ID in station_files)
        index = []
        if embed:
            sd = c / "Resources" / "stations"
            sd.mkdir()
            for s, p, ref in embed:
                shutil.copyfile(p, sd / p.name)
                if _sha1(sd / p.name) != ref["sha1"]:
                    raise AppError(f"{sd / p.name}: the copy differs from its source")
                with open(p, "rb") as f:
                    _b, secs = audio.estimate_bytes(f.read(4096), 22050)
                index.append({"slot": s["slot"], "name": s["name"], "genre": s["genre"], "file": p.name,
                              "bytes": ref["size"], "sha1": ref["sha1"], "seconds": round(secs, 1)})
            (sd / "index.json").write_text(json.dumps({"format": "ctw-builder-stations", "stations": index},
                                                      indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        msg.append(f"stations: {stations} -> " + (", ".join(f"a{i['slot']} {i['name']}" for i in index) or "none")
                   + f" ({sum(i['bytes'] for i in index) >> 20} MB of .at3)")

        # 6. the tools: Contents/Helpers (the place codesign expects nested code outside MacOS/)
        tools = {}
        for name, (src, need) in bundle.TOOLS.items():
            p = ROOT / src
            if p.is_file():
                shutil.copyfile(p, c / "Helpers" / name)
                (c / "Helpers" / name).chmod(0o755)
                tools[name] = {"bytes": p.stat().st_size, "sha256": bundle._sha256(p)}
            elif embed or name not in ("ffmpeg", "dspenc"):
                raise AppError(f"{p} is missing")
            else:
                msg.append(f"Helpers/{name}: {p} is missing - the app builds without music only")
        info = {"format": "ctw-builder-app", "tag": tag, "made": made.strftime("%Y-%m-%d %H:%M"),
                "elf_sha256": bundle._sha256(eng / "data" / "ctw-port.elf"),
                "recipe_sha256": bundle._sha256(eng / "data" / "prep_recipe.json"), "tools": tools,
                "stations": [i["slot"] for i in index], "private": private,
                "third_party": sorted(n for n in tools if n != "dspenc") + (["stations"] if index else [])}
        (eng / "data" / "bundle.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")

        # 7. ad-hoc signature: the helpers one by one, then the bundle (seals the engine and the stations)
        _run(["/usr/bin/xattr", "-cr", app], "xattr -cr")
        for h in sorted((c / "Helpers").iterdir()):
            _run(["/usr/bin/codesign", "--force", "--sign", "-", h], f"codesign {h.name}")
        _run(["/usr/bin/codesign", "--force", "--sign", "-", app], "codesign")
        _run(["/usr/bin/codesign", "--verify", "--strict", "--deep", app], "codesign --verify")

        final = out / APP
        if final.exists():
            shutil.rmtree(final)
        os.replace(app, final)
    finally:
        shutil.rmtree(stage, ignore_errors=True)

    names = (f"Станции радио-мода ({', '.join(i['name'] for i in index)}) уже встроены в программу." if index else
             "Станций радио-мода в этой копии программы нет: их можно взять из своей папки мода (раздел «Дополнительно»).")
    (out / "ПРОЧТИ.txt").write_text(README_RU.format(tag=tag, made=info["made"], stations=names), encoding="utf-8")
    ru = ROOT / "docs" / "BUILDER_RU.md"
    if ru.is_file():
        shutil.copyfile(ru, out / "BUILDER_RU.md")
    size = sum(f.stat().st_size for f in (out / APP).rglob("*") if f.is_file())
    msg.insert(0, f"app -> {out / APP} ({size >> 20} MB, tag {tag}); signed ad-hoc, codesign --verify --strict ok")
    if zip_it:
        z = out / f"CTW-Builder-{tag}.zip"
        if z.exists():
            z.unlink()
        _run(["/usr/bin/ditto", "-c", "-k", "--keepParent", out / APP, z], "ditto")
        msg.append(f"zip -> {z} ({z.stat().st_size >> 20} MB; private, do not publish)")
    return msg
