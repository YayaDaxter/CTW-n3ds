"""The whole builder in one call (what `ctw.py build`, the Mac app (`ctw.py api`, ctwbuild/api.py) and the dev page in
builder/app/ run):

    user's .nds  (+ PSP .iso / .cso)  (+ radio mod folder)  (+ dspfirm.cdc)   ->   OUT/CTW-port-<tag>[...].cia

One self-contained product (the user's decision 2026-12-05; the old 'small' kind with data on the SD card is gone):
everything is inside the .cia's romfs - ctw_prep.bin, splash.bin, ctw.nds, audio/, dspfirm.cdc, romhot.bin (our
recorded heat map, data/romhot_seed.bin: the first start already preloads the city), with starter_save ctw.sav (the
100 % save data/seed_save_100.sav: the game installs it at the first start only, never over a save), plus
romfs:/product.txt (the contract with the game: PRODUCT mode - the game never looks at our dev folder sdmc:/3ds/ctw;
game data from romfs only; save and settings in the title's own save archive, ctw.rsf SaveDataSize) and, for a
build without --test, romfs:/clean.txt (no logs, no TEST page).  A test build logs into sdmc:/3ds/ctw_logs/.
PSP cars (hdcars.bin) are backlog: the builder never adds them (hdcars.py stays for dev use only).

Output names (output_name): CTW-port-TAG[-psp][-stN][-save][-test][-emu].cia; a name taken by an earlier .cia or .txt gets
" (2)", " (3)"...: a build never overwrites or deletes an earlier result.

Needs no devkitARM: our prebuilt ELF is packed as it is; ctw_prep.bin comes from the user's ROM + the recipe.
Tools: makerom, bannertool, and for music ffmpeg + dspenc (resources() finds them: the Mac app made by `ctw.py app`
carries them in Contents/Helpers, the release folder made by `ctw.py bundle` in bin/, the project under tools/;
on Windows their names end in .exe: ctwbuild.exe()).  `ctw.py selfcheck` tries them without a ROM.
A copy of the builder may carry radio mod .at3 files (the private Mac app: Contents/Resources/stations; a package
with the stations pack, stationpack.py: there too, or files/stations): they are the mod source for every station
the user's own mod folder does not give (mod_sources) - the user's file wins where both have one.

Messages for the user (BuildError, the log lines, the notes) are written here in Russian and said
in the request's language (Options.lang "ru" | "en", i18n.py: tr / T); everything is private output (made from the
user's ROM / ISO / mod): it stays in OUT.  After a build OUT holds the result only: work/ (romfs, the converted music in
work/audio_cache, makerom's files) is deleted unless keep_work (`ctw.py build --keep-work`) - also after an error
or "stop", which removes the .cia / .txt names this run reserved (never an earlier result).  The memo .txt is always
bilingual (install_memo: English, a rule, Russian), whatever Options.lang is.

Dev only (not in the app): emu_elf (`ctw.py build --emu-elf game/port3ds/ctw-port-emu.elf`) packs the emulator ELF
with the emulator title id 0xC7A34 and its data end 0x07001000 (as rebuild_all's cia-emu step), for Azahar."""
import datetime
import hashlib
import json
import os
import shutil
import struct
import sys
from pathlib import Path

from . import audio, banner, cia, exe, exheader, icons, iso, link_or_copy, nds, recipe, rom as romcheck, splash
from . import write_text_lf
from .i18n import T, Msg, genre as tr_genre, lang as tr_lang, tr

B = Path(__file__).resolve().parents[1]            # builder/ (or the release folder)
ROOT = B.parent
UNIQUE_ID = 0xC7A33                                # title 000400000C7A3300, as every console build so far
DATA_END = 0x02800000                              # the console ELF's data+bss end (DS RAM), exheader check
EMU_UNIQUE_ID = 0xC7A34                            # dev: the emulator build (rebuild_all cia-emu), --emu-elf
EMU_DATA_END = 0x07001000                          # ds_emu.ld
PRODUCT_TXT = "product.txt"                        # romfs:/product.txt = PRODUCT mode (the game's contract)
FAT32_MAX = 0xFFFFFFFF                             # a .cia goes onto a FAT32 SD card
OLD_AUDIO_PROBE = b"audio/a00.ctwa\0"              # in a port ELF up to test44: it finds a .cia's music by a00 alone
CIA_EXTRA = 4 << 20                                # a .cia beside the ROM and the music: ELF, ctw_prep.bin, splash,
                                                   # banner (about 2.0 MB); plus the romfs hash tree, 32 bytes
                                                   # per 4 KB block (space(): 1/128).  Measured: ROM only 137,360,320 B
                                                   # (estimate 139.4 MB), ISO + 13 stations 738,526,144 B (740 MB)
HOT_MAGIC, HOT_VERSION, HOT_BLOCK, HOT_HDR = 0x48575443, 1, 0x2000, 20   # romhot.bin ("CTWH"), as romcache.c reads it
SAVE_SIZE, SAVE_EEPROM, SAVE_GAME_ID = 0x80000, 0x2000, 0xA731B56F     # ctw.sav, as storage.c image_state reads it
SAVE_SLOT0, SAVE_STRIDE, SAVE_SLOT_HDR = 0x1EC, 0xF00, 0x48            # the two slot headers (tools/save/ctwsave.py)
TEMP_EXTRA = 96 << 20                              # PSP .AT3 extracted for conversion (4 at once, largest 18 MB),
                                                   # .part files, makerom's icon / banner files


class BuildError(Exception):
    """a problem the user can act on: a Russian template and its fields (i18n.Msg); str(e) is the Russian text,
    e.text(lang) the text in a request's language"""

    def __init__(self, text, **fmt):
        self.msg = text if isinstance(text, Msg) else Msg(text, **fmt)
        super().__init__(str(self.msg))

    def text(self, lang="ru"):
        return self.msg.tr(lang)


class Options:
    def __init__(self, nds, out, iso=None, mod=None, stations=None, dsp=None, kind=None, tag=None,
                 keep_work=False, jobs=None, test=False, emu_elf=None, starter_save=False, lang=None):
        # test: the tester's build - logs in sdmc:/3ds/ctw_logs (log.txt, trace.txt, bug marks) and the menu's TEST
        # page ("Mark a bug").  Default: a clean build for a player (romfs:/clean.txt; port.h port_quiet): no logs.
        # kind: ignored (the 'small' kind was removed 2026-12-05; old requests / settings may still send it).
        # emu_elf: dev only, the emulator ELF instead of ours (title id EMU_UNIQUE_ID), for a product build in Azahar.
        # starter_save: for checking only - romfs:/ctw.sav = our 100 % save (data/seed_save_100.sav); the game takes
        # it at the first start when the title has no save yet (storage.c starter_save), never over the player's own.
        # lang: "ru" (default) or "en" - the language of every text for the user (i18n.py).
        self.lang = tr_lang(lang)
        self.test = bool(test)
        self.starter_save = bool(starter_save)
        self.nds, self.out, self.iso, self.mod, self.dsp = nds, out, iso or None, mod or None, dsp or None
        self.stations = None if stations is None else sorted(set(int(s) for s in stations))
        self.tag, self.keep_work, self.jobs = tag, keep_work, jobs
        self.emu_elf = emu_elf or None


def options_from_dict(d):
    """Options from the JSON the windows send (the Mac app through `ctw.py api`, the dev page app/server.py):
    nds, out, iso, mod, dsp, stations ([slot, ..] or null = the defaults), test, starter_save, tag, keep_work, jobs,
    lang ("ru" | "en", absent = "ru").  An old
    "kind" key is ignored (one kind only since 2026-12-05); emu_elf is not taken from a window (CLI only)."""
    st = d.get("stations")
    return Options(d.get("nds") or None, d.get("out") or None, iso=d.get("iso") or None, mod=d.get("mod") or None,
                   dsp=d.get("dsp") or None, stations=None if st is None else [int(x) for x in st],
                   tag=d.get("tag") or None, keep_work=bool(d.get("keep_work")),
                   jobs=int(d["jobs"]) if d.get("jobs") else None, test=bool(d.get("test")),
                   starter_save=bool(d.get("starter_save")), lang=d.get("lang"))


def resources():
    """where our files and the tools are: the Mac app's or the release folder's own copies, else the project's"""
    def first(*paths):
        for p in paths:
            if p.exists():
                return p
        return paths[0]
    info = {}
    if (B / "data" / "bundle.json").is_file():
        info = json.loads((B / "data" / "bundle.json").read_text(encoding="utf-8"))
    # inside the Mac app (ctwbuild/macapp.py) B is "CTW Builder.app/Contents/Resources/engine": the tools are in
    # Contents/Helpers (codesign seals code there, not among resources), the mod's stations in Resources/stations
    app = B.parent.name == "Resources" and B.parent.parent.name == "Contents"
    bins = [B.parent.parent / "Helpers"] if app else []
    bins.append(B / "bin")
    ctr = next((d for d in bins if (d / exe("makerom")).exists()), ROOT / "tools" / "ctr")
    return {
        "bundle": info,
        "app": app,
        "elf": first(B / "data" / "ctw-port.elf", ROOT / "game" / "port3ds" / "ctw-port.elf"),
        "recipe": B / "data" / "prep_recipe.json",
        "recipe_us": B / "data" / "prep_recipe_us.json",   # EXPERIMENT (private): the USA dump, YGXE
        "rsf": B / "data" / "ctw.rsf",
        "icons": B / "data" / "icons",
        "hot_seed": B / "data" / "romhot_seed.bin",        # ours to give: block heat only, no game bytes
        "starter_save": B / "data" / "seed_save_100.sav",  # private (*.sav is git-ignored): may be absent
        "profile": B / "profiles" / "default.json",
        "ctr": ctr,
        "makerom": ctr / exe("makerom"),
        "bannertool": ctr / exe("bannertool"),
        "ffmpeg": first(*[d / exe("ffmpeg") for d in bins], ROOT / "tools" / "ffmpeg" / exe("ffmpeg")),
        "dspenc": first(*[d / exe("dspenc") for d in bins], ROOT / "tools" / "audio" / exe("dspenc")),
        "stations": B.parent / "stations" if app else B / "stations",
    }


def recipe_for(res, rom):
    """the prep recipe of the ROM's game code (the recipe checks the ROM against its own rom section again);
    BuildError when this copy has none for it"""
    key = "recipe_us" if bytes(rom[0x0C:0x10]) == b"YGXE" else "recipe"
    if not Path(res[key]).is_file():
        raise BuildError("В сборщике не хватает файла: {what}, ожидался здесь: {path}. Возьмите полную копию "
                         "сборщика.", what=T("рецепт ({name})", name=Path(res[key]).name), path=res[key])
    return res[key]


def default_out(home=None):
    """the result folder the windows offer first: Desktop/CTW-port, or CTW-port in the home folder when there is
    no Desktop (a Linux without one, a Windows with the Desktop moved away)"""
    home = Path(home) if home else Path.home()
    return str((home / "Desktop" if (home / "Desktop").is_dir() else home) / "CTW-port")


def embedded_stations(res=None):
    """the folder of radio mod .at3 files this copy of the builder carries (`ctw.py app --stations`, or the
    stations pack of a package: stationpack.py), or None (audio.mod_files reads it as it would the user's folder)"""
    d = Path((res or resources())["stations"])
    return d if d.is_dir() and audio.mod_files(d) else None


def embedded_slots(res=None, profile=None):
    """the slots of the mod stations this copy carries, sorted"""
    res = res or resources()
    emb = embedded_stations(res)
    if not emb:
        return []
    have = audio.mod_files(emb)
    return [s["slot"] for s in audio.catalog(profile or audio.load_profile(res["profile"]))
            if s["source"] == "mod" and s["file"].upper() in have]


def mod_sources(opts, res=None):
    """({NAME: Path} of the mod files to use, the NAMEs taken from the embedded stations): the user's mod folder
    first, the embedded stations for what that folder lacks (so a package with the seven base stations takes the
    four long ones from the user's folder)"""
    files = dict(audio.mod_files(opts.mod)) if opts.mod else {}
    emb = embedded_stations(res)
    own = {k: p for k, p in (audio.mod_files(emb) if emb else {}).items() if k not in files}
    files.update(own)
    return files, set(own)


def default_tag(res=None):
    res = res or resources()
    return res["bundle"].get("tag") or "dev"


# ---------------------------------------------------------------- inputs, with reasons for the user

def load_rom(path):
    """(rom in the form the port uses, [what was converted]) or BuildError"""
    if not path or not Path(path).is_file():
        raise BuildError("Файл игры (.nds) не найден. Выберите файл своей копии GTA Chinatown Wars для Nintendo DS.")
    try:
        raw = romcheck.load_raw(path)
    except romcheck.RomError as e:
        raise BuildError("Не удалось открыть архив с игрой: в .zip должен лежать ровно один файл .nds. ({e})", e=e)
    except OSError as e:
        raise BuildError("Не удалось прочитать файл игры: {e}", e=e)
    except Exception as e:                                  # a broken .zip
        raise BuildError("Не удалось открыть архив с игрой: {e}", e=e)
    if len(raw) < 0x8000:
        raise BuildError("Это не файл игры Nintendo DS (слишком маленький). Нужен файл .nds.")
    if not nds.header_crc_ok(raw):
        raise BuildError("Это не файл игры Nintendo DS (или файл повреждён в самом начале). Нужен файл .nds с "
                         "GTA Chinatown Wars (Европа, YGXP).")
    h = nds.Header(raw)
    code = h.game_code
    dump = romcheck.dump_for(code)
    if dump is None:
        if code[:3] == "YGX":
            region = {"E": T("американская (USA)"), "J": T("японская"), "P": T("европейская")}.get(
                code[3:], T("другого региона"))
            raise BuildError("Это GTA Chinatown Wars, но версия {region}, код {code}. Сборщик работает только с "
                             "европейской (код YGXP) и американской (код YGXE) версиями, ревизия 0. Нужен дамп "
                             "картриджа одной из них.", region=region, code=code)
        if not code.isalnum():
            raise BuildError("Это не файл игры Nintendo DS. Нужен файл .nds с GTA Chinatown Wars (Европа, YGXP).")
        raise BuildError("Это другая игра (код {code}). Нужна GTA Chinatown Wars для Nintendo DS, европейская "
                         "(код YGXP) или американская (код YGXE) версия, ревизия 0.", code=code)
    if h.revision != dump["revision"]:
        if code == "YGXE":
            raise BuildError("Это GTA Chinatown Wars (США), но ревизия {rev}. Сборщик работает только с "
                             "ревизией 0 (Rev. 0).", rev=h.revision)
        raise BuildError("Это GTA Chinatown Wars (Европа), но ревизия {rev}. Сборщик работает только с "
                         "ревизией 0 (Rev. 0).", rev=h.revision)
    try:
        rom, steps = romcheck.normalise(raw)
        romcheck.verify(rom)
    except romcheck.RomError as e:
        if code == "YGXE":
            raise BuildError("Файл игры - нужная версия (YGXE, ревизия 0), но его содержимое отличается от "
                             "оригинального картриджа: файл изменён, пропатчен (перевод, чит, трейнер) или "
                             "повреждён. Нужен чистый дамп. Подробности: {e}", e=e)
        raise BuildError("Файл игры - нужная версия (YGXP, ревизия 0), но его содержимое отличается от оригинального "
                         "картриджа: файл изменён, пропатчен (перевод, чит, трейнер) или повреждён. Нужен чистый дамп. "
                         "Подробности: {e}", e=e)
    return rom, steps


def check_iso(path, profile):
    """open the disc image; BuildError when it is not the PSP game"""
    if not Path(path).is_file():
        raise BuildError("Файл PSP-версии (.iso) не найден.")
    try:
        img = iso.open_image(path)
    except iso.IsoError as e:
        raise BuildError("Этот файл не похож на образ диска PSP (.iso или .cso). Нужен образ GTA Chinatown Wars для "
                         "PSP. Подробности: {e}", e=e)
    try:
        why = audio.iso_problem(img, profile)
    except iso.IsoError as e:
        img.close()
        raise BuildError("Образ диска PSP повреждён или обрезан. Подробности: {e}", e=e)
    if why:
        img.close()
        code, detail = why
        if code == "not_psp":
            raise BuildError("Это образ диска, но не игры для PSP (в нём нет PSP_GAME/PARAM.SFO). Нужен образ "
                             "GTA Chinatown Wars для PSP.")
        if code == "other_game":
            raise BuildError("Это образ другой игры для PSP (код диска {code}). Нужен образ GTA Chinatown Wars "
                             "для PSP (американская версия ULUS10490 или русский перевод на её основе).", code=detail)
        raise BuildError("Это GTA Chinatown Wars для PSP, но музыка в образе не такая, как на оригинальном диске "
                         "(код {code}). Возможно, в образ уже вшит радио-мод или это другая версия игры. Нужен "
                         "обычный образ (американская версия ULUS10490 или русский перевод на её основе), а мод "
                         "укажите отдельной папкой.", code=detail)
    return img


def check_dsp(path):
    p = Path(path)
    if not p.is_file():
        raise BuildError("Файл dspfirm.cdc не найден.")
    d = p.read_bytes()
    if len(d) < 0x300 or len(d) > 0x100000 or d[0x100:0x104] != b"DSP1":
        raise BuildError("Выбранный файл - не звуковая прошивка dspfirm.cdc (или это пустая заглушка). Настоящий файл "
                         "делает сама консоль: в меню Luma (L + вниз + Select) -> Miscellaneous options -> "
                         "Dump DSP firmware; он появится на SD-карте в папке 3ds. Можно собрать и без него.")
    return d


def hot_seed_problem(d):
    """why these bytes are not a heat map the game would take as romfs:/romhot.bin (romcache.c hot_read: the length
    and every header field must be the expected ones; any heat byte is valid), or None"""
    blocks = romcheck.EXPECT["size"] // HOT_BLOCK
    if len(d) != HOT_HDR + blocks:
        return f"{len(d)} bytes, expected {HOT_HDR + blocks}"
    magic, version, rom_size, block = struct.unpack_from("<4I", d, 0)
    if magic != HOT_MAGIC:
        return "no CTWH magic"
    if version != HOT_VERSION:
        return f"version {version}, expected {HOT_VERSION}"
    if rom_size != romcheck.EXPECT["size"] or block != HOT_BLOCK:
        return f"made for ROM size {rom_size:#x} / block {block:#x}"
    if d[16:20] != romcheck.EXPECT["game_code"].encode("ascii"):
        return f"made for game code {d[16:20]!r}"
    return None


def load_hot_seed(res=None):
    """(the seed heat map's bytes or None, a note (i18n.Msg) for the log when there is none): a missing or wrong
    seed is never an error - the game then starts its heat map from nothing, as before"""
    p = Path((res or resources())["hot_seed"])
    if not p.is_file():
        return None, T("в этой копии сборщика нет файла data/{name}", name=p.name)
    try:
        d = p.read_bytes()
    except OSError as e:
        return None, T("файл data/{name} не читается: {e}", name=p.name, e=e)
    why = hot_seed_problem(d)
    return (None, T("файл data/{name} не подходит: {why}", name=p.name, why=why)) if why else (d, None)


def save_problem(d):
    """why these bytes are not a save the game would install from romfs:/ctw.sav (storage.c starter_save +
    image_state: 0x80000 bytes, u32 game id at 0, u32 at 4 = the byte sum of [8, 0x2000), a used slot header), or
    None"""
    if len(d) != SAVE_SIZE:
        return f"{len(d)} bytes, expected {SAVE_SIZE}"
    game_id, want = struct.unpack_from("<2I", d, 0)
    if game_id != SAVE_GAME_ID:
        return f"game id {game_id:#010x}, expected {SAVE_GAME_ID:#010x}"
    got = sum(d[8:SAVE_EEPROM]) & 0xFFFFFFFF
    if got != want:
        return f"checksum {want:#x}, the bytes give {got:#x}"
    heads = [d[SAVE_SLOT0 + n * SAVE_STRIDE:SAVE_SLOT0 + n * SAVE_STRIDE + SAVE_SLOT_HDR] for n in range(2)]
    if not any(h.strip(b"\x00") and h.strip(b"\xff") for h in heads):
        return "no game saved in it"
    return None


def starter_save_available(res=None):
    """the 100 % save is in the builder's data folder and the game would take it (what the windows ask before they
    offer the checkbox)"""
    p = Path((res or resources())["starter_save"])
    try:
        return p.is_file() and save_problem(p.read_bytes()) is None
    except OSError:
        return False


def load_starter_save(res=None):
    """the starter save's bytes, or BuildError: the user asked for it, so a missing or wrong file stops the build"""
    p = Path((res or resources())["starter_save"])
    if not p.is_file():
        raise BuildError("В этой копии сборщика нет тестового сохранения (data/seed_save_100.sav). Снимите галочку "
                         "«Начать с тестового сохранения» (--starter-save) или возьмите полную копию сборщика.")
    try:
        d = p.read_bytes()
    except OSError as e:
        raise BuildError("Не удалось прочитать тестовое сохранение: {e}", e=e)
    why = save_problem(d)
    if why:
        raise BuildError("Тестовое сохранение в сборщике (data/seed_save_100.sav) повреждено: игра его не примет. "
                         "Снимите галочку «Начать с тестового сохранения» (--starter-save). Подробности: {why}",
                         why=why)
    return d


def describe(opts, profile=None):
    """what the given inputs offer, for the window: no file is written.  Each part: ok, text (in opts.lang; the
    stations' genres too)."""
    res = resources()
    lang = opts.lang
    profile = profile or audio.load_profile(res["profile"])
    mfiles, embedded = mod_sources(opts, res)
    out = {"rom": None, "iso": None, "mod": None, "dsp": None, "stations": [], "base_bytes": 0,
           "embedded": bool(embedded), "embedded_stations": embedded_slots(res, profile),
           "starter_save_available": starter_save_available(res)}
    if opts.nds:
        try:
            _rom, steps = load_rom(opts.nds)
            us = bytes(_rom[0x0C:0x10]) == b"YGXE"
            out["rom"] = {"ok": True, "text": tr(
                "Подходит: GTA Chinatown Wars, США (YGXE), ревизия 0." if us else
                "Подходит: GTA Chinatown Wars, Европа (YGXP), ревизия 0.", lang)}
        except BuildError as e:
            out["rom"] = {"ok": False, "text": e.text(lang)}
    img = None
    if opts.iso:
        try:
            img = check_iso(opts.iso, profile)
            out["iso"] = {"ok": True, "text": tr("Подходит: GTA Chinatown Wars для PSP ({disc}).", lang,
                                                 disc=img.disc_id())}
        except BuildError as e:
            out["iso"] = {"ok": False, "text": e.text(lang)}
    if opts.mod:
        given = len(audio.mod_files(opts.mod))
        out["mod"] = ({"ok": True, "text": tr("Найдено файлов .at3: {n}.", lang, n=given)} if given else
                      {"ok": False, "text": tr("В этой папке нет файлов .at3. Выберите папку мода, в которой лежат "
                                               "RADIO1.at3, DFA.at3 и другие (обычно это папка Audio).", lang)})
    if opts.dsp:
        try:
            check_dsp(opts.dsp)
            out["dsp"] = {"ok": True, "text": tr("Подходит.", lang)}
        except BuildError as e:
            out["dsp"] = {"ok": False, "text": e.text(lang)}
    try:
        files = img.listdir(audio.WAD_DIR) if img else {}
        a = profile["audio"]
        if img:
            m, _ = audio.base_map(profile)
            for name in m.values():
                head = img.read_file(f"{audio.WAD_DIR}/{name}.AT3", 4096)
                out["base_bytes"] += audio.estimate_bytes(head, a["rate"])[0]
        for s in audio.catalog(profile):
            item = dict(s, available=False, bytes=0, seconds=0, embedded=False, genre=tr_genre(s["genre"], lang))
            try:
                if s["source"] == "psp" and s["file"] + ".AT3" in files:
                    head = img.read_file(f"{audio.WAD_DIR}/{s['file']}.AT3", 4096)
                    item["bytes"], item["seconds"] = audio.estimate_bytes(head, a["rate"])
                    item["available"] = True
                elif s["source"] == "mod" and s["file"].upper() in mfiles:
                    with open(mfiles[s["file"].upper()], "rb") as f:
                        item["bytes"], item["seconds"] = audio.estimate_bytes(f.read(4096), a["extra_dir_rate"])
                    item["available"] = True
                    item["embedded"] = s["file"].upper() in embedded
            except (audio.AudioError, iso.IsoError, OSError):
                item["available"] = False
            out["stations"].append(item)
    finally:
        if img:
            img.close()
    return out


# ---------------------------------------------------------------- disk space

def _free_bytes(out):
    """free bytes on the disk OUT will be on (its nearest existing parent: OUT may not exist yet)"""
    p = Path(out or Path.home()).expanduser()
    while not p.exists() and p.parent != p:
        p = p.parent
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return 0


def space(audio_bytes, out):
    """the disk space a build needs while it runs (peak) and what stays after it (final), in bytes:
    work/audio_cache (audio) + work/romfs (ctw.nds; its audio/ are hard links to the cache, _link) + the .cia
    (ROM + audio) -> peak = 2 audio + 2 ROM + extras; after the cleanup the .cia alone stays.
    On a disk without hard links (FAT / exFAT stick) _link copies the music once more: TEMP_EXTRA does not cover
    that, such a build can still run out of space late (the OSError's message then reaches the user)."""
    rom = romcheck.EXPECT["size"]
    cia_bytes = (rom + audio_bytes) * 129 // 128 + CIA_EXTRA
    peak = audio_bytes + rom + cia_bytes + TEMP_EXTRA
    free = _free_bytes(out)
    return {"audio_bytes": audio_bytes, "rom_bytes": rom, "cia_bytes": cia_bytes,
            "peak_bytes": peak, "final_bytes": cia_bytes, "free_bytes": free, "ok": free >= peak,
            "fat32_ok": cia_bytes + (8 << 20) <= FAT32_MAX}


def estimate(opts, desc):
    """space() for what describe() found and the stations chosen (the window shows it before the build), and the
    file name the build would get now (output_name)"""
    chosen = [s for s in desc["stations"] if s["available"]
              and (s["default"] if opts.stations is None else s["slot"] in opts.stations)]
    e = space(desc["base_bytes"] + sum(s["bytes"] for s in chosen), opts.out)
    e["stations"] = [s["slot"] for s in chosen]
    try:
        tag = opts.tag or default_tag()
        e["name"] = output_name(opts.out, base_name(tag, bool(opts.iso), len(chosen), opts.test, bool(opts.emu_elf),
                                                    save=opts.starter_save)) + ".cia" if opts.out else None
    except OSError:
        e["name"] = None
    return e


def _jobs_bytes(jobs, img):
    """the .ctwa bytes the planned jobs give (audio.estimate_bytes of each source's header)"""
    n = 0
    for j in jobs:
        if j.iso_name:
            head = img.read_file(f"{audio.WAD_DIR}/{j.iso_name}", 4096)
        else:
            with open(j.path, "rb") as f:
                head = f.read(4096)
        n += audio.estimate_bytes(head, j.rate)[0]
    return n


# ---------------------------------------------------------------- the build

_link = link_or_copy          # dst = the same file as src without a second copy on disk when that is possible


def _mbT(n):
    return T("{n} МБ", n=f"{n / (1 << 20):.0f}")    # not rendered: an error's size follows the asker's language


def _mb(n, lang="ru"):
    return _mbT(n).tr(lang)


NOTE_RU = {                                        # audio.plan's notes (code, detail), as i18n templates
    "unknown_slot": "нет такой станции: номер {x}",
    "missing_iso": "в образе PSP нет файла {x}",
    "missing_mod": "в папке мода нет файла {x}",
    "needs_iso": "станция {x} берётся из образа PSP, а он не указан",
    "needs_mod": "станция {x} берётся из мода, а папка мода не указана",
}


def base_name(tag, psp, n_stations, test, emu=False, save=False):
    """CTW-port-TAG[-psp][-stN][-save][-test][-emu]: what is inside, so builds with other content get other names
    (-save: the starter save is in it)"""
    return (f"CTW-port-{tag}" + ("-psp" if psp else "") + (f"-st{n_stations}" if n_stations else "")
            + ("-save" if save else "") + ("-test" if test else "") + ("-emu" if emu else ""))


def output_name(out, base):
    """base, or "base (2)", "base (3)"... - the first name whose .cia and .txt are both free in OUT: a build never
    overwrites an earlier result (the user, 2026-12-05: two builds in a row replaced each other)"""
    out = Path(out).expanduser() if out else None
    n = 1
    while True:
        name = base if n == 1 else f"{base} ({n})"
        if out is None or not ((out / (name + ".cia")).exists() or (out / (name + ".txt")).exists()):
            return name
        n += 1


def _reserve(out, base, st):
    """take the output name for this run: create the empty .cia and .txt exclusively (O_EXCL), so a second build
    started meanwhile in the same folder picks another name; st remembers them (only these may be removed)"""
    n = 1
    while True:
        name = base if n == 1 else f"{base} ({n})"
        cia_p, txt_p = out / (name + ".cia"), out / (name + ".txt")
        if not cia_p.exists() and not txt_p.exists():
            try:
                fd = os.open(cia_p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            except FileExistsError:
                n += 1
                continue
            os.close(fd)
            st["mine"].append(cia_p)
            try:
                fd = os.open(txt_p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            except FileExistsError:
                cia_p.unlink()
                st["mine"].remove(cia_p)
                n += 1
                continue
            os.close(fd)
            st["mine"].append(txt_p)
            st["cia"], st["txt"], st["name"] = cia_p, txt_p, name
            return name
        n += 1


def run(opts, log=print, progress=None, cancelled=None):
    """build; returns {'cia', 'txt', 'name', 'bytes', 'stations', 'tag', 'notes', ...}.  log(text): lines in opts.lang;
    progress(0..1, text).  Whatever happens (done, error, "stop"), OUT is left with the result only: _cleanup() in
    the finally."""
    lang = opts.lang

    def step(frac, text, **fmt):
        if cancelled and cancelled():
            raise BuildError("Сборка остановлена.")
        text = tr(text, lang, **fmt)
        log(text)
        if progress:
            progress(frac, text)

    res = resources()
    if opts.emu_elf:                                         # dev: the emulator ELF (ctw.py build --emu-elf)
        if not Path(opts.emu_elf).is_file():
            raise BuildError("Нет файла {path} (--emu-elf).", path=opts.emu_elf)
        res = dict(res, elf=Path(opts.emu_elf).resolve())
    for key, what in (("elf", T("готовая программа порта (ctw-port.elf)")), ("recipe", T("рецепт (prep_recipe.json)")),
                      ("rsf", T("описание сборки (ctw.rsf)")), ("profile", T("профиль (default.json)"))):
        if not Path(res[key]).is_file():
            raise BuildError("В сборщике не хватает файла: {what}, ожидался здесь: {path}. "
                             "Возьмите полную копию сборщика.", what=what, path=res[key])
    for t in ("makerom", "bannertool"):
        if not Path(res[t]).is_file():
            raise BuildError("В сборщике не хватает программы {tool} (ожидалась в {path}).", tool=t, path=res["ctr"])
    profile = audio.load_profile(res["profile"])
    tag = opts.tag or default_tag(res)
    if not tag.replace("-", "").replace("_", "").replace(".", "").isalnum():
        raise BuildError("Метка сборки (tag) может состоять только из латинских букв, цифр, точки, - и _.")
    if not opts.out:
        raise BuildError("Не указана папка, куда положить результат.")
    out = Path(opts.out).expanduser().resolve()
    out_made = not out.exists()
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise BuildError("Не удалось создать папку для результата: {e}", e=e)
    st = {"out": out, "work": out / "work", "cia": None, "txt": None, "name": None, "mine": [],
          "out_made": out_made, "ok": False}
    try:
        result = _run(opts, res, profile, tag, st, log, progress, step, cancelled)
        st["ok"] = True
    finally:
        _cleanup(st, opts.keep_work, log, lang)
    log(tr("Временные файлы удалены: в папке {out} остался только результат.", lang, out=out)
        if not opts.keep_work else tr("Заготовки оставлены в {work} (--keep-work).", lang, work=st["work"]))
    if progress:
        progress(1.0, tr("Готово", lang))
    return result


def _cleanup(st, keep_work, log, lang="ru"):
    """the build's temporary files go, whatever the outcome (the user: only the result may stay; before
    2026-12-03 work/audio_cache stayed, 450-577 MB).  After an error or "stop" also what this run left half made:
    the .cia / .txt names this run reserved (st["mine"]: never a file that was there before), OUT itself when this
    run created it and nothing else is in it.  keep_work (dev, --keep-work): the temporary files stay for a look."""
    if not keep_work:
        _cleanup_work(st)
    if st["ok"]:
        return
    try:
        for p in st["mine"]:
            if p.exists():
                p.unlink()
        if st["out_made"] and not any(st["out"].iterdir()):
            st["out"].rmdir()
    except OSError as e:
        log(tr("  Не удалось убрать за собой: {e}", lang, e=e))


def _cleanup_work(st):
    # only what the build itself writes into work/: OUT is any folder the user picks (Desktop, Documents...), and
    # a "work" folder of the user's own there must not be deleted with it; work/ goes only once it is empty
    work = st["work"]
    for sub in ("romfs", "audio_cache", "cia"):
        shutil.rmtree(work / sub, ignore_errors=True)
    try:
        (work / "banner.bnr").unlink()
    except OSError:
        pass
    try:
        work.rmdir()
    except OSError:
        pass


def _run(opts, res, profile, tag, st, log, progress, step, cancelled):
    out, work, lang = st["out"], st["work"], opts.lang
    romfs = work / "romfs"

    def say(text, **fmt):
        log(tr(text, lang, **fmt))
    if romfs.exists():
        shutil.rmtree(romfs)
    (romfs).mkdir(parents=True)

    step(0.00, "Шаг 1 из 5. Проверяю файл игры...")
    rom, steps = load_rom(opts.nds)
    if rom[0x0C:0x10] == b"YGXE":
        say("  Игра подходит: GTA Chinatown Wars, США (YGXE), ревизия 0.")
    else:
        say("  Игра подходит: GTA Chinatown Wars, Европа (YGXP), ревизия 0.")
    dsp = check_dsp(opts.dsp) if opts.dsp else None
    save = load_starter_save(res) if opts.starter_save else None       # asked for and not there: stop before the work
    img = check_iso(opts.iso, profile) if opts.iso else None
    mod, embedded = mod_sources(opts, res)
    try:
        if img:
            say("  Образ PSP подходит ({disc}).", disc=img.disc_id())
        if opts.mod and not audio.mod_files(opts.mod):
            raise BuildError("В папке мода нет файлов .at3. Выберите папку, в которой лежат RADIO1.at3, DFA.at3 "
                             "и другие (обычно это папка Audio внутри мода).")
        if embedded:
            say("  Станции мода: встроенные в программу.")
        jobs, notes = audio.plan(profile, img, mod, opts.stations)
        hard = [n for n in notes if n[0] in ("unknown_slot", "needs_iso", "needs_mod", "missing_mod")
                and opts.stations is not None]
        if hard:
            raise BuildError("Не могу добавить выбранные станции: {notes}.",
                             notes=[T(NOTE_RU[c], x=d) for c, d in hard])
        for c, d in notes:
            say("  Внимание: {note} - пропущено.", note=T(NOTE_RU[c], x=d))
        if (any(j.station for j in jobs) and not any(j.slot == 0 for j in jobs)
                and OLD_AUDIO_PROBE in Path(res["elf"]).read_bytes()):
            # such a port looks for the .cia's audio folder by a00.ctwa, which only the PSP image gives
            raise BuildError("В этой копии сборщика старая программа порта: она не найдёт станции мода внутри .cia, "
                             "если нет музыки из образа PSP. Укажите образ PSP или возьмите новую копию сборщика.")
        if jobs:
            for key, what in (("ffmpeg", "ffmpeg"), ("dspenc", "dspenc")):
                if not Path(res[key]).is_file():
                    raise BuildError("Для музыки сборщику нужна программа {what} (ожидалась здесь: {path}). "
                                     "Без неё можно собрать только вариант без PSP-музыки и мода.",
                                     what=what, path=res[key])
        room = space(_jobs_bytes(jobs, img), out)      # the window showed the same (estimate)
        if not room["ok"]:
            raise BuildError("На диске с папкой результата мало места: свободно {free}, на время "
                             "сборки нужно около {peak}. Освободите место или выберите другую "
                             "папку.", free=_mbT(room["free_bytes"]), peak=_mbT(room["peak_bytes"]))
        say("  Место на диске: на время сборки около {peak}, после неё останется около "
            "{final}; свободно {free}.", peak=_mb(room["peak_bytes"], lang), final=_mb(room["final_bytes"], lang),
            free=_mb(room["free_bytes"], lang))

        step(0.03, "Шаг 2 из 5. Готовлю код игры для порта (из вашего файла игры)...")
        try:
            prep = recipe.apply(recipe.load(recipe_for(res, rom)), rom)
        except recipe.RecipeError as e:
            raise BuildError("Не удалось подготовить код игры: {e}", e=e)
        (romfs / "ctw_prep.bin").write_bytes(prep)
        sp = splash.build(rom)
        if hashlib.sha256(sp).hexdigest() != splash.SHA256:
            raise BuildError("Заставка из файла игры получилась не такой, как ожидалось (внутренняя ошибка сборщика).")
        (romfs / "splash.bin").write_bytes(sp)
        # PSP cars (hdcars.bin) are backlog since 2026-12-05: never added to a product build

        step(0.06, "Шаг 3 из 5. Делаю значок и баннер для меню HOME...")
        bnr = work / "banner.bnr"
        try:
            banner.build(rom, str(res["bannertool"]), bnr)
        except Exception as e:                              # the 3D banner is optional: cia.build makes a flat one
            say("  Объёмный баннер не получился ({e}); будет простой плоский.", e=e)
            if bnr.exists():
                bnr.unlink()

        made = {}
        if jobs:
            n_st = sum(1 for j in jobs if j.station)
            step(0.08, "Шаг 4 из 5. Перевожу музыку в формат консоли: {files} файлов, из них дополнительных "
                       "станций {stations}. Это самый долгий шаг (от нескольких минут; длинные станции мода - "
                       "дольше)...",
                 files=len(jobs), stations=n_st)

            def audio_log(line):                            # audio.run's own lines are English
                log("  " + line.replace(": ready (made earlier)", tr(": уже готово (сделано раньше)", lang)))

            def audio_progress(f):
                if progress:
                    progress(0.08 + 0.72 * f, tr("Музыка: {p} %", lang, p=f"{f * 100:.0f}"))
            try:
                made = audio.run(jobs, work / "audio_cache", res["ffmpeg"], res["dspenc"], img=img,
                                 workers=opts.jobs, log=audio_log, progress=audio_progress, cancelled=cancelled)
            except audio.AudioError as e:
                if cancelled and cancelled():
                    raise BuildError("Сборка остановлена.")
                raise BuildError("Не удалось перевести музыку: {e}. Проверьте, что образ PSP и файлы мода целые; на "
                                 "Mac с процессором Apple для ffmpeg нужна Rosetta." if sys.platform == "darwin" else
                                 "Не удалось перевести музыку: {e}. Проверьте, что образ PSP и файлы мода целые.", e=e)
        else:
            step(0.08, "Шаг 4 из 5. Музыки PSP и мода нет - в игре будет родной звук версии DS (5 станций).")
    finally:
        if img:
            img.close()

    # the data set: everything into the .cia's romfs
    data = romfs
    step(0.80, "Шаг 5 из 5. Собираю данные и файл .cia...")
    (data / "ctw.nds").write_bytes(romcheck.padded(rom))
    station_list = []
    if made:
        (data / "audio").mkdir(exist_ok=True)
        for j in jobs:
            _link(made[j.slot], data / "audio" / j.out_name)
            if j.station:
                icon, kind = icons.icon_for(j.slot, res["icons"])
                (data / "audio" / f"icon{j.slot:02d}.bin").write_bytes(icon)
                if kind != "ours":                          # never silently: the log and the result's "icon" say it
                    say("  Внимание: у станции a{slot} {name} нет своего значка - в игре будет серая "
                        "плашка с номером {slot}.", slot=j.slot, name=j.station)
                station_list.append({"slot": j.slot, "name": j.station, "icon": kind})
        txt = audio.stations_txt(jobs)
        if txt:
            write_text_lf(data / "audio" / "stations.txt", txt)      # music.c parses it: UTF-8, "\n" on every OS
    # the contract with the game (romfs:/product.txt = PRODUCT mode; romfs:/clean.txt = no logs, no TEST page)
    write_text_lf(romfs / PRODUCT_TXT, f"product build {tag}\n")
    if not opts.test:
        write_text_lf(romfs / "clean.txt", "clean build: no logs, no TEST page\n")
        say("Вид: чистая сборка для игрока - без логов и отметок ошибок.")
    else:
        say("Вид: тестовая сборка - игра пишет логи и отметки ошибок в папку 3ds/ctw_logs на SD-карте, в меню ZL+ZR "
            "есть страница TEST.")
    if dsp:
        (romfs / "dspfirm.cdc").write_bytes(dsp)
    # our recorded heat map, always when the builder has a good one: the very first start then preloads the city
    # (romcache.c reads romfs:/romhot.bin only until the player's own map exists).  None or a wrong one: no error.
    if not romcheck.dump_for(bytes(rom[0x0C:0x10]).decode("ascii", "replace"))["hot_seed"]:
        hot, hot_note = None, T("карта прогрева сделана для европейской версии, в этой версии игры она не нужна "
                                "(игра начнёт свою)")
    else:
        hot, hot_note = load_hot_seed(res)
    if hot:
        (romfs / "romhot.bin").write_bytes(hot)
        say("  Карта прогрева вложена: первый запуск игры будет быстрее.")
    else:
        say("  Карта прогрева не вложена ({why}) - на сборку это не влияет, первый запуск будет чуть медленнее.",
            why=hot_note)
    if save:
        (romfs / "ctw.sav").write_bytes(save)
        say("Тестовое сохранение вложено (всё открыто, 100 %): игра начнётся с него, если в ней ещё нет своего "
            "сохранения.")
    total = sum(f.stat().st_size for f in romfs.rglob("*") if f.is_file())
    if total + (8 << 20) > FAT32_MAX:
        raise BuildError("Сборка получается больше 4 ГБ ({size}) - такой файл не поместится на SD-карту "
                         "консоли. Уберите часть станций.", size=_mbT(total))

    uid, end = (EMU_UNIQUE_ID, EMU_DATA_END) if opts.emu_elf else (UNIQUE_ID, DATA_END)
    name = _reserve(out, base_name(tag, bool(opts.iso), len(station_list), opts.test, bool(opts.emu_elf),
                                   save=bool(save)), st)
    cia_path = st["cia"]
    if progress:
        progress(0.84, tr("Упаковка .cia (makerom)...", lang))
    try:
        lines = cia.build(rom, res["elf"], cia_path, uid, romfs, res["rsf"], res["ctr"],
                          banner=str(bnr) if bnr.exists() else None, tag=tag, emu=bool(opts.emu_elf),
                          clean=not opts.test, work=work / "cia")
    except cia.CiaError as e:
        raise BuildError("Не удалось упаковать .cia: {e}", e=e)
    if cancelled and cancelled():                           # "stop" while makerom ran (it is not killed): the
        raise BuildError("Сборка остановлена.")             # window promised no result, _cleanup removes the .cia
    if opts.keep_work:                                      # the tools' own (English) lines: for us, not the user
        for line in lines:
            log("  " + line)
    step(0.95, "Проверяю готовый .cia...")
    info = exheader.parse(cia_path.read_bytes())
    bad = exheader.check(info, elf=str(res["elf"]), end=end, program_id=0x0004000000000000 | uid << 8)
    if bad:
        raise BuildError("Готовый .cia не прошёл проверку (его нельзя ставить на консоль): {bad}", bad="; ".join(bad))

    size = cia_path.stat().st_size
    result = {"cia": str(cia_path), "name": cia_path.name, "bytes": size, "stations": station_list, "tag": tag,
              "test": opts.test, "emu": bool(opts.emu_elf), "dsp_inside": bool(dsp), "audio": bool(made),
              "starter_save": bool(save), "hot_seed": bool(hot), "lang": lang,
              "made": datetime.datetime.now().strftime("%Y-%m-%d %H:%M")}
    result["notes"] = result_notes(result, lang)
    st["txt"].write_text(install_memo(result), encoding="utf-8")
    result["txt"] = str(st["txt"])
    log("")
    say("Готово: {path} ({size}).", path=cia_path, size=_mb(size, lang))
    say("Важно:")
    for line in result["notes"]:
        log("  " + line)
    if not dsp:
        say("Звуковая прошивка не вложена: для звука на SD-карте должен быть файл 3ds/dspfirm.cdc "
            "(меню Luma -> Miscellaneous options -> Dump DSP firmware).")
    say("Как установить - в файле {name}.txt рядом с .cia.", name=name)
    return result


def result_notes(r, lang="ru"):
    """the short points the window shows after a build (and the .txt repeats), in lang"""
    t = ["Игра самостоятельная: всё нужное уже внутри .cia. Папку 3ds/ctw на SD-карте эта сборка не использует.",
         "Сохранение и настройки хранятся внутри установленной игры. Если удалить игру, сохранение удалится вместе с "
         "ней. Перед удалением или переустановкой сохраните его: меню ZL+ZR -> Export save to SD (файл "
         "3ds/ctw_save/ctw.sav на SD-карте).",
         "Перенести старое сохранение: положите его на SD-карту как 3ds/ctw_save/ctw.sav, в игре откройте меню ZL+ZR "
         "-> Import save from SD и перезапустите игру."]
    if r.get("test"):
        t.append("Это тестовая сборка: логи и отметки ошибок игра пишет на SD-карту в папку 3ds/ctw_logs.")
    return [tr(x, lang) for x in t]


MEMO_WIDTH = 78
MEMO_BELOW = "РУССКИЙ ТЕКСТ НИЖЕ (английский - выше, содержание то же)"
MEMO_RULE = "=" * MEMO_WIDTH + "\n" + tr(MEMO_BELOW, "en") + "\n" + tr(MEMO_BELOW, "ru") + "\n" + "=" * MEMO_WIDTH


def install_memo(r):
    """the .txt written next to the .cia: always both languages in one file, English first, then a clear rule, then
    Russian - whatever the request's language is (that one only sets the window's / log's texts)"""
    return install_note(r, "en") + "\n" + MEMO_RULE + "\n\n" + install_note(r, "ru")


def install_note(r, lang="ru"):
    """the short how-to in one language (install_memo puts both into the file next to the .cia)"""
    name = Path(r["cia"]).name
    t = [T("{name} - порт GTA Chinatown Wars для New 3DS, собран {made} (метка {tag}).", name=name, made=r["made"],
           tag=r["tag"]),
         "Файл сделан из вашей копии игры: никому его не передавайте и не выкладывайте.", "",
         "КАК УСТАНОВИТЬ",
         T("1. Скопируйте {name} на SD-карту консоли (в любую папку, например cias).", name=name),
         "2. На консоли откройте FBI -> SD -> найдите файл -> Install and delete CIA.",
         "3. Игра появится в меню HOME. Всё нужное уже внутри: ничего больше на карту класть не надо.",
         "",
         "СОХРАНЕНИЕ",
         "Сохранение и настройки игра хранит внутри себя (как обычные игры 3DS), а не в папке на SD-карте.",
         "ВНИМАНИЕ: если удалить игру, сохранение удалится вместе с ней. Новую версию игры ставьте поверх старой,",
         "не удаляя её. Но перед удалением или переустановкой лучше сохранить его на карту:",
         "  меню ZL+ZR -> Export save to SD. Файл появится на SD-карте: 3ds/ctw_save/ctw.sav.",
         "",
         "КАК ПЕРЕНЕСТИ СТАРОЕ СОХРАНЕНИЕ",
         "1. На компьютере скопируйте файл сохранения на SD-карту так, чтобы получилось 3ds/ctw_save/ctw.sav.",
         "   (Сохранение прошлых тестовых сборок лежит на карте в 3ds/ctw/ctw.sav.)",
         "2. Запустите игру, откройте меню ZL+ZR -> Import save from SD.",
         "3. Перезапустите игру. Сохранение из файла заменит то, что было внутри игры."]
    if r.get("starter_save"):
        t += ["", "ТЕСТОВОЕ СОХРАНЕНИЕ: в эту сборку вложено готовое сохранение (всё открыто, 100 %). Игра начнётся "
                  "с него, только если в ней ещё нет своего сохранения; своё сохранение не заменяется."]
    if r.get("test"):
        t += ["", "ТЕСТОВАЯ СБОРКА",
              "Игра пишет логи (log.txt, trace.txt) и отметки ошибок (страница TEST в меню ZL+ZR) на SD-карту",
              "в папку 3ds/ctw_logs. Эту папку можно присылать вместе с описанием ошибки."]
    if not r["dsp_inside"]:
        t += ["", "ЗВУК: звуковая прошивка в сборку не вложена. На SD-карте должен быть файл 3ds/dspfirm.cdc.",
              "Если его нет: меню Luma (L + вниз + Select) -> Miscellaneous options -> Dump DSP firmware."]
    t += ["", "КАК УДАЛИТЬ",
          "Сначала сохраните сохранение на карту (см. выше), иначе оно пропадёт.",
          T("Системные настройки -> Управление данными -> Nintendo 3DS -> Программы -> {title} -> Удалить.",
            title=cia.SHORT_TITLE),
          T("Или в FBI: Titles -> {title} -> Delete title.", title=cia.SHORT_TITLE)]
    if r["stations"]:
        t += ["", "ДОПОЛНИТЕЛЬНЫЕ РАДИОСТАНЦИИ В ЭТОЙ СБОРКЕ (после пяти станций игры)"]
        t += [f"  a{s['slot']}  {s['name']}" for s in r["stations"]]
    return "\n".join(tr(x, lang) for x in t) + "\n"
