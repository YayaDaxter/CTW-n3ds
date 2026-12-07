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
The Mac app also carries the radio mod's .at3 files (Contents/Resources/stations): they are the mod source when the
user names no mod folder.

Messages for the user are Russian (BuildError, the log lines); everything is private output (made from the user's
ROM / ISO / mod): it stays in OUT.  After a build OUT holds the result only: work/ (romfs, the converted music in
work/audio_cache, makerom's files) is deleted unless keep_work (`ctw.py build --keep-work`) - also after an error
or "stop", which removes the .cia / .txt names this run reserved (never an earlier result).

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

B = Path(__file__).resolve().parents[1]            # builder/ (or the release folder)
ROOT = B.parent
UNIQUE_ID = 0xC7A33                                # title 000400000C7A3300, as every console build so far
DATA_END = 0x02800000                              # the console ELF's data+bss end (DS RAM), exheader check
EMU_UNIQUE_ID = 0xC7A34                            # dev: the emulator build (rebuild_all cia-emu), --emu-elf
EMU_DATA_END = 0x07001000                          # ds_emu.ld
PRODUCT_TXT = "product.txt"                        # romfs:/product.txt = PRODUCT mode (the game's contract)
FAT32_MAX = 0xFFFFFFFF                             # a .cia goes onto a FAT32 SD card
PSP_BASE_NOTE = "музыка и звуки игры в качестве PSP"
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
    """a problem the user can act on; the text is Russian"""


class Options:
    def __init__(self, nds, out, iso=None, mod=None, stations=None, dsp=None, kind=None, tag=None,
                 keep_work=False, jobs=None, test=False, emu_elf=None, starter_save=False):
        # test: the tester's build - logs in sdmc:/3ds/ctw_logs (log.txt, trace.txt, bug marks) and the menu's TEST
        # page ("Mark a bug").  Default: a clean build for a player (romfs:/clean.txt; port.h port_quiet): no logs.
        # kind: ignored (the 'small' kind was removed 2026-12-05; old requests / settings may still send it).
        # emu_elf: dev only, the emulator ELF instead of ours (title id EMU_UNIQUE_ID), for a product build in Azahar.
        # starter_save: for checking only - romfs:/ctw.sav = our 100 % save (data/seed_save_100.sav); the game takes
        # it at the first start when the title has no save yet (storage.c starter_save), never over the player's own.
        self.test = bool(test)
        self.starter_save = bool(starter_save)
        self.nds, self.out, self.iso, self.mod, self.dsp = nds, out, iso or None, mod or None, dsp or None
        self.stations = None if stations is None else sorted(set(int(s) for s in stations))
        self.tag, self.keep_work, self.jobs = tag, keep_work, jobs
        self.emu_elf = emu_elf or None


def options_from_dict(d):
    """Options from the JSON the windows send (the Mac app through `ctw.py api`, the dev page app/server.py):
    nds, out, iso, mod, dsp, stations ([slot, ..] or null = the defaults), test, starter_save, tag, keep_work, jobs.  An old
    "kind" key is ignored (one kind only since 2026-12-05); emu_elf is not taken from a window (CLI only)."""
    st = d.get("stations")
    return Options(d.get("nds") or None, d.get("out") or None, iso=d.get("iso") or None, mod=d.get("mod") or None,
                   dsp=d.get("dsp") or None, stations=None if st is None else [int(x) for x in st],
                   tag=d.get("tag") or None, keep_work=bool(d.get("keep_work")),
                   jobs=int(d["jobs"]) if d.get("jobs") else None, test=bool(d.get("test")),
                   starter_save=bool(d.get("starter_save")))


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


def default_out(home=None):
    """the result folder the windows offer first: Desktop/CTW-port, or CTW-port in the home folder when there is
    no Desktop (a Linux without one, a Windows with the Desktop moved away)"""
    home = Path(home) if home else Path.home()
    return str((home / "Desktop" if (home / "Desktop").is_dir() else home) / "CTW-port")


def embedded_stations(res=None):
    """the radio mod's .at3 files the Mac app carries (`ctw.py app --stations`), or None: the mod source when the
    user gives no mod folder (audio.mod_files reads the folder as it would the user's)"""
    d = Path((res or resources())["stations"])
    return d if d.is_dir() and audio.mod_files(d) else None


def mod_source(opts, res=None):
    """(the mod folder to use, True when it is the app's embedded one)"""
    if opts.mod:
        return opts.mod, False
    emb = embedded_stations(res)
    return (str(emb), True) if emb else (None, False)


def default_tag(res=None):
    res = res or resources()
    return res["bundle"].get("tag") or "dev"


# ---------------------------------------------------------------- inputs, with Russian reasons

def load_rom(path):
    """(rom in the form the port uses, [what was converted]) or BuildError"""
    if not path or not Path(path).is_file():
        raise BuildError("Файл игры (.nds) не найден. Выберите файл своей копии GTA Chinatown Wars для Nintendo DS.")
    try:
        raw = romcheck.load_raw(path)
    except romcheck.RomError as e:
        raise BuildError(f"Не удалось открыть архив с игрой: в .zip должен лежать ровно один файл .nds. ({e})")
    except OSError as e:
        raise BuildError(f"Не удалось прочитать файл игры: {e}")
    except Exception as e:                                  # a broken .zip
        raise BuildError(f"Не удалось открыть архив с игрой: {e}")
    if len(raw) < 0x8000:
        raise BuildError("Это не файл игры Nintendo DS (слишком маленький). Нужен файл .nds.")
    if not nds.header_crc_ok(raw):
        raise BuildError("Это не файл игры Nintendo DS (или файл повреждён в самом начале). Нужен файл .nds с "
                         "GTA Chinatown Wars (Европа, YGXP).")
    h = nds.Header(raw)
    code = h.game_code
    if code != romcheck.EXPECT["game_code"]:
        if code[:3] == "YGX":
            region = {"E": "американская (USA)", "J": "японская", "P": "европейская"}.get(code[3:], "другого региона")
            raise BuildError(f"Это GTA Chinatown Wars, но версия {region}, код {code}. Сборщик работает только с "
                             f"европейской версией (код YGXP, ревизия 0). Нужен дамп именно европейского картриджа.")
        if not code.isalnum():
            raise BuildError("Это не файл игры Nintendo DS. Нужен файл .nds с GTA Chinatown Wars (Европа, YGXP).")
        raise BuildError(f"Это другая игра (код {code}). Нужна GTA Chinatown Wars для Nintendo DS, европейская "
                         f"версия (код YGXP, ревизия 0).")
    if h.revision != romcheck.EXPECT["revision"]:
        raise BuildError(f"Это GTA Chinatown Wars (Европа), но ревизия {h.revision}. Сборщик работает только с "
                         f"ревизией 0 (Rev. 0).")
    was = romcheck.form(raw)
    try:
        rom, steps = romcheck.normalise(raw)
        romcheck.verify(rom)
    except romcheck.RomError as e:
        if was == "encrypted" and not romcheck.DELTA.is_file():
            raise BuildError("Это «обычный» (зашифрованный) дамп игры, а в этой копии сборщика нет файла для его "
                             "преобразования (data/rom_delta.bin). Возьмите полную копию сборщика или дайте уже "
                             "расшифрованный файл .nds.")
        raise BuildError("Файл игры - нужная версия (YGXP, ревизия 0), но его содержимое отличается от оригинального "
                         "картриджа: файл изменён, пропатчен (перевод, чит, трейнер) или повреждён. Нужен чистый дамп. "
                         f"Подробности: {e}")
    return rom, steps


def check_iso(path, profile):
    """open the disc image; BuildError when it is not the PSP game"""
    if not Path(path).is_file():
        raise BuildError("Файл PSP-версии (.iso) не найден.")
    try:
        img = iso.open_image(path)
    except iso.IsoError as e:
        raise BuildError("Этот файл не похож на образ диска PSP (.iso или .cso). Нужен образ GTA Chinatown Wars для "
                         f"PSP. Подробности: {e}")
    try:
        why = audio.iso_problem(img, profile)
    except iso.IsoError as e:
        img.close()
        raise BuildError(f"Образ диска PSP повреждён или обрезан. Подробности: {e}")
    if why:
        img.close()
        code, detail = why
        if code == "not_psp":
            raise BuildError("Это образ диска, но не игры для PSP (в нём нет PSP_GAME/PARAM.SFO). Нужен образ "
                             "GTA Chinatown Wars для PSP.")
        if code == "other_game":
            raise BuildError(f"Это образ другой игры для PSP (код диска {detail}). Нужен образ GTA Chinatown Wars "
                             f"для PSP (американская версия ULUS10490 или русский перевод на её основе).")
        raise BuildError("Это GTA Chinatown Wars для PSP, но музыка в образе не такая, как на оригинальном диске "
                         f"(код {detail}). Возможно, в образ уже вшит радио-мод или это другая версия игры. Нужен "
                         f"обычный образ (американская версия ULUS10490 или русский перевод на её основе), а мод "
                         f"укажите отдельной папкой.")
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
    """(the seed heat map's bytes or None, a Russian note for the log when there is none): a missing or wrong
    seed is never an error - the game then starts its heat map from nothing, as before"""
    p = Path((res or resources())["hot_seed"])
    if not p.is_file():
        return None, f"в этой копии сборщика нет файла data/{p.name}"
    try:
        d = p.read_bytes()
    except OSError as e:
        return None, f"файл data/{p.name} не читается: {e}"
    why = hot_seed_problem(d)
    return (None, f"файл data/{p.name} не подходит: {why}") if why else (d, None)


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
        raise BuildError(f"Не удалось прочитать тестовое сохранение: {e}")
    why = save_problem(d)
    if why:
        raise BuildError("Тестовое сохранение в сборщике (data/seed_save_100.sav) повреждено: игра его не примет. "
                         f"Снимите галочку «Начать с тестового сохранения» (--starter-save). Подробности: {why}")
    return d


def describe(opts, profile=None):
    """what the given inputs offer, for the window: no file is written.  Each part: ok, text (Russian)."""
    res = resources()
    profile = profile or audio.load_profile(res["profile"])
    mod, embedded = mod_source(opts, res)
    out = {"rom": None, "iso": None, "mod": None, "dsp": None, "stations": [], "base_bytes": 0,
           "embedded": embedded, "starter_save_available": starter_save_available(res)}
    if opts.nds:
        try:
            _rom, steps = load_rom(opts.nds)
            out["rom"] = {"ok": True, "text": "Подходит: GTA Chinatown Wars, Европа (YGXP), ревизия 0"
                          + (". Файл в «обычном» (зашифрованном) виде - сборщик сам приведёт его к нужному."
                             if steps else ".")}
        except BuildError as e:
            out["rom"] = {"ok": False, "text": str(e)}
    img = None
    if opts.iso:
        try:
            img = check_iso(opts.iso, profile)
            out["iso"] = {"ok": True, "text": f"Подходит: GTA Chinatown Wars для PSP ({img.disc_id()})."}
        except BuildError as e:
            out["iso"] = {"ok": False, "text": str(e)}
    mfiles = audio.mod_files(mod) if mod else {}
    if opts.mod:
        out["mod"] = ({"ok": True, "text": f"Найдено файлов .at3: {len(mfiles)}."} if mfiles else
                      {"ok": False, "text": "В этой папке нет файлов .at3. Выберите папку мода, в которой лежат "
                                            "RADIO1.at3, DFA.at3 и другие (обычно это папка Audio)."})
    if opts.dsp:
        try:
            check_dsp(opts.dsp)
            out["dsp"] = {"ok": True, "text": "Подходит."}
        except BuildError as e:
            out["dsp"] = {"ok": False, "text": str(e)}
    try:
        files = img.listdir(audio.WAD_DIR) if img else {}
        a = profile["audio"]
        if img:
            m, _ = audio.base_map(profile)
            for name in m.values():
                head = img.read_file(f"{audio.WAD_DIR}/{name}.AT3", 4096)
                out["base_bytes"] += audio.estimate_bytes(head, a["rate"])[0]
        for s in audio.catalog(profile):
            item = dict(s, available=False, bytes=0, seconds=0, embedded=False)
            try:
                if s["source"] == "psp" and s["file"] + ".AT3" in files:
                    head = img.read_file(f"{audio.WAD_DIR}/{s['file']}.AT3", 4096)
                    item["bytes"], item["seconds"] = audio.estimate_bytes(head, a["rate"])
                    item["available"] = True
                elif s["source"] == "mod" and s["file"].upper() in mfiles:
                    with open(mfiles[s["file"].upper()], "rb") as f:
                        item["bytes"], item["seconds"] = audio.estimate_bytes(f.read(4096), a["extra_dir_rate"])
                    item["available"] = True
                    item["embedded"] = embedded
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


def _mb(n):
    return f"{n / (1 << 20):.0f} МБ"


NOTE_RU = {
    "unknown_slot": "нет такой станции: номер {}",
    "missing_iso": "в образе PSP нет файла {}",
    "missing_mod": "в папке мода нет файла {}",
    "needs_iso": "станция {} берётся из образа PSP, а он не указан",
    "needs_mod": "станция {} берётся из мода, а папка мода не указана",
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
    """build; returns {'cia', 'txt', 'name', 'bytes', 'stations', 'tag', 'notes', ...}.  log(text): Russian lines; progress(0..1, text).
    Whatever happens (done, error, "stop"), OUT is left with the result only: _cleanup() in the finally."""
    def step(frac, text):
        if cancelled and cancelled():
            raise BuildError("Сборка остановлена.")
        log(text)
        if progress:
            progress(frac, text)

    res = resources()
    if opts.emu_elf:                                         # dev: the emulator ELF (ctw.py build --emu-elf)
        if not Path(opts.emu_elf).is_file():
            raise BuildError(f"Нет файла {opts.emu_elf} (--emu-elf).")
        res = dict(res, elf=Path(opts.emu_elf).resolve())
    for key, what in (("elf", "готовая программа порта (ctw-port.elf)"), ("recipe", "рецепт (prep_recipe.json)"),
                      ("rsf", "описание сборки (ctw.rsf)"), ("profile", "профиль (default.json)")):
        if not Path(res[key]).is_file():
            raise BuildError(f"В сборщике не хватает файла: {what}, ожидался здесь: {res[key]}. "
                             f"Возьмите полную копию сборщика.")
    for t in ("makerom", "bannertool"):
        if not Path(res[t]).is_file():
            raise BuildError(f"В сборщике не хватает программы {t} (ожидалась в {res['ctr']}).")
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
        raise BuildError(f"Не удалось создать папку для результата: {e}")
    st = {"out": out, "work": out / "work", "cia": None, "txt": None, "name": None, "mine": [],
          "out_made": out_made, "ok": False}
    try:
        result = _run(opts, res, profile, tag, st, log, progress, step, cancelled)
        st["ok"] = True
    finally:
        _cleanup(st, opts.keep_work, log)
    log(f"Временные файлы удалены: в папке {out} остался только результат."
        if not opts.keep_work else f"Заготовки оставлены в {st['work']} (--keep-work).")
    if progress:
        progress(1.0, "Готово")
    return result


def _cleanup(st, keep_work, log):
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
        log(f"  Не удалось убрать за собой: {e}")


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
    out, work = st["out"], st["work"]
    romfs = work / "romfs"
    if romfs.exists():
        shutil.rmtree(romfs)
    (romfs).mkdir(parents=True)

    step(0.00, "Шаг 1 из 5. Проверяю файл игры...")
    rom, steps = load_rom(opts.nds)
    log("  Игра подходит: GTA Chinatown Wars, Европа (YGXP), ревизия 0."
        + (" Файл был в зашифрованном виде - преобразован." if steps else ""))
    dsp = check_dsp(opts.dsp) if opts.dsp else None
    save = load_starter_save(res) if opts.starter_save else None       # asked for and not there: stop before the work
    img = check_iso(opts.iso, profile) if opts.iso else None
    mod, embedded = mod_source(opts, res)
    try:
        if img:
            log(f"  Образ PSP подходит ({img.disc_id()}).")
        if opts.mod and not audio.mod_files(opts.mod):
            raise BuildError("В папке мода нет файлов .at3. Выберите папку, в которой лежат RADIO1.at3, DFA.at3 "
                             "и другие (обычно это папка Audio внутри мода).")
        if embedded:
            log("  Станции мода: встроенные в программу.")
        jobs, notes = audio.plan(profile, img, mod, opts.stations)
        hard = [n for n in notes if n[0] in ("unknown_slot", "needs_iso", "needs_mod", "missing_mod")
                and opts.stations is not None]
        if hard:
            raise BuildError("Не могу добавить выбранные станции: "
                             + "; ".join(NOTE_RU[c].format(d) for c, d in hard) + ".")
        for c, d in notes:
            log("  Внимание: " + NOTE_RU[c].format(d) + " - пропущено.")
        if (any(j.station for j in jobs) and not any(j.slot == 0 for j in jobs)
                and OLD_AUDIO_PROBE in Path(res["elf"]).read_bytes()):
            # such a port looks for the .cia's audio folder by a00.ctwa, which only the PSP image gives
            raise BuildError("В этой копии сборщика старая программа порта: она не найдёт станции мода внутри .cia, "
                             "если нет музыки из образа PSP. Укажите образ PSP или возьмите новую копию сборщика.")
        if jobs:
            for key, what in (("ffmpeg", "ffmpeg"), ("dspenc", "dspenc")):
                if not Path(res[key]).is_file():
                    raise BuildError(f"Для музыки сборщику нужна программа {what} (ожидалась здесь: {res[key]}). "
                                     f"Без неё можно собрать только вариант без PSP-музыки и мода.")
        room = space(_jobs_bytes(jobs, img), out)      # the window showed the same (estimate)
        if not room["ok"]:
            raise BuildError(f"На диске с папкой результата мало места: свободно {_mb(room['free_bytes'])}, на время "
                             f"сборки нужно около {_mb(room['peak_bytes'])}. Освободите место или выберите другую "
                             f"папку.")
        log(f"  Место на диске: на время сборки около {_mb(room['peak_bytes'])}, после неё останется около "
            f"{_mb(room['final_bytes'])}; свободно {_mb(room['free_bytes'])}.")

        step(0.03, "Шаг 2 из 5. Готовлю код игры для порта (из вашего файла игры)...")
        try:
            prep = recipe.apply(recipe.load(res["recipe"]), rom)
        except recipe.RecipeError as e:
            raise BuildError(f"Не удалось подготовить код игры: {e}")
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
            log(f"  Объёмный баннер не получился ({e}); будет простой плоский.")
            if bnr.exists():
                bnr.unlink()

        made = {}
        if jobs:
            n_st = sum(1 for j in jobs if j.station)
            step(0.08, f"Шаг 4 из 5. Перевожу музыку в формат консоли: {len(jobs)} файлов, из них дополнительных "
                       f"станций {n_st}. Это самый долгий шаг (от нескольких минут; длинные станции мода - дольше)...")

            def audio_log(line):
                log("  " + line.replace(": ready (made earlier)", ": уже готово (сделано раньше)"))

            def audio_progress(f):
                if progress:
                    progress(0.08 + 0.72 * f, f"Музыка: {f * 100:.0f} %")
            try:
                made = audio.run(jobs, work / "audio_cache", res["ffmpeg"], res["dspenc"], img=img,
                                 workers=opts.jobs, log=audio_log, progress=audio_progress, cancelled=cancelled)
            except audio.AudioError as e:
                if cancelled and cancelled():
                    raise BuildError("Сборка остановлена.")
                raise BuildError(f"Не удалось перевести музыку: {e}. Проверьте, что образ PSP и файлы мода целые"
                                 + ("; на Mac с процессором Apple для ffmpeg нужна Rosetta."
                                    if sys.platform == "darwin" else "."))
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
                station_list.append({"slot": j.slot, "name": j.station, "icon": kind})
        txt = audio.stations_txt(jobs)
        if txt:
            write_text_lf(data / "audio" / "stations.txt", txt)      # music.c parses it: UTF-8, "\n" on every OS
    # the contract with the game (romfs:/product.txt = PRODUCT mode; romfs:/clean.txt = no logs, no TEST page)
    write_text_lf(romfs / PRODUCT_TXT, f"product build {tag}\n")
    if not opts.test:
        write_text_lf(romfs / "clean.txt", "clean build: no logs, no TEST page\n")
        log("Вид: чистая сборка для игрока - без логов и отметок ошибок.")
    else:
        log("Вид: тестовая сборка - игра пишет логи и отметки ошибок в папку 3ds/ctw_logs на SD-карте, в меню ZL+ZR "
            "есть страница TEST.")
    if dsp:
        (romfs / "dspfirm.cdc").write_bytes(dsp)
    # our recorded heat map, always when the builder has a good one: the very first start then preloads the city
    # (romcache.c reads romfs:/romhot.bin only until the player's own map exists).  None or a wrong one: no error.
    hot, hot_note = load_hot_seed(res)
    if hot:
        (romfs / "romhot.bin").write_bytes(hot)
        log("  Карта прогрева вложена: первый запуск игры будет быстрее.")
    else:
        log(f"  Карта прогрева не вложена ({hot_note}) - на сборку это не влияет, первый запуск будет чуть медленнее.")
    if save:
        (romfs / "ctw.sav").write_bytes(save)
        log("Тестовое сохранение вложено (всё открыто, 100 %): игра начнётся с него, если в ней ещё нет своего "
            "сохранения.")
    total = sum(f.stat().st_size for f in romfs.rglob("*") if f.is_file())
    if total + (8 << 20) > FAT32_MAX:
        raise BuildError(f"Сборка получается больше 4 ГБ ({_mb(total)}) - такой файл не поместится на SD-карту "
                         f"консоли. Уберите часть станций.")

    uid, end = (EMU_UNIQUE_ID, EMU_DATA_END) if opts.emu_elf else (UNIQUE_ID, DATA_END)
    name = _reserve(out, base_name(tag, bool(opts.iso), len(station_list), opts.test, bool(opts.emu_elf),
                                   save=bool(save)), st)
    cia_path = st["cia"]
    if progress:
        progress(0.84, "Упаковка .cia (makerom)...")
    try:
        lines = cia.build(rom, res["elf"], cia_path, uid, romfs, res["rsf"], res["ctr"],
                          banner=str(bnr) if bnr.exists() else None, tag=tag, emu=bool(opts.emu_elf),
                          clean=not opts.test, work=work / "cia")
    except cia.CiaError as e:
        raise BuildError(f"Не удалось упаковать .cia: {e}")
    if cancelled and cancelled():                           # "stop" while makerom ran (it is not killed): the
        raise BuildError("Сборка остановлена.")             # window promised no result, _cleanup removes the .cia
    if opts.keep_work:                                      # the tools' own (English) lines: for us, not the user
        for line in lines:
            log("  " + line)
    step(0.95, "Проверяю готовый .cia...")
    info = exheader.parse(cia_path.read_bytes())
    bad = exheader.check(info, elf=str(res["elf"]), end=end, program_id=0x0004000000000000 | uid << 8)
    if bad:
        raise BuildError("Готовый .cia не прошёл проверку (его нельзя ставить на консоль): " + "; ".join(bad))

    size = cia_path.stat().st_size
    result = {"cia": str(cia_path), "name": cia_path.name, "bytes": size, "stations": station_list, "tag": tag,
              "test": opts.test, "emu": bool(opts.emu_elf), "dsp_inside": bool(dsp), "audio": bool(made),
              "starter_save": bool(save), "hot_seed": bool(hot),
              "made": datetime.datetime.now().strftime("%Y-%m-%d %H:%M")}
    result["notes"] = result_notes(result)
    st["txt"].write_text(install_note(result), encoding="utf-8")
    result["txt"] = str(st["txt"])
    log("")
    log(f"Готово: {cia_path} ({_mb(size)}).")
    log("Важно:")
    for line in result["notes"]:
        log("  " + line)
    if not dsp:
        log("Звуковая прошивка не вложена: для звука на SD-карте должен быть файл 3ds/dspfirm.cdc "
            "(меню Luma -> Miscellaneous options -> Dump DSP firmware).")
    log(f"Как установить - в файле {name}.txt рядом с .cia.")
    return result


def result_notes(r):
    """the short Russian points the window shows after a build (and the .txt repeats)"""
    t = ["Игра самостоятельная: всё нужное уже внутри .cia. Папку 3ds/ctw на SD-карте эта сборка не использует.",
         "Сохранение и настройки хранятся внутри установленной игры. Если удалить игру, сохранение удалится вместе с "
         "ней. Перед удалением или переустановкой сохраните его: меню ZL+ZR -> Export save to SD (файл "
         "3ds/ctw_save/ctw.sav на SD-карте).",
         "Перенести старое сохранение: положите его на SD-карту как 3ds/ctw_save/ctw.sav, в игре откройте меню ZL+ZR "
         "-> Import save from SD и перезапустите игру."]
    if r.get("test"):
        t.append("Это тестовая сборка: логи и отметки ошибок игра пишет на SD-карту в папку 3ds/ctw_logs.")
    return t


def install_note(r):
    """the short Russian how-to written next to the .cia"""
    name = Path(r["cia"]).name
    t = [f"{name} - порт GTA Chinatown Wars для New 3DS, собран {r['made']} (метка {r['tag']}).",
         "Файл сделан из вашей копии игры: никому его не передавайте и не выкладывайте.", "",
         "КАК УСТАНОВИТЬ",
         f"1. Скопируйте {name} на SD-карту консоли (в любую папку, например cias).",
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
          f"Системные настройки -> Управление данными -> Nintendo 3DS -> Программы -> {cia.SHORT_TITLE} -> Удалить.",
          f"Или в FBI: Titles -> {cia.SHORT_TITLE} -> Delete title."]
    if r["stations"]:
        t += ["", "ДОПОЛНИТЕЛЬНЫЕ РАДИОСТАНЦИИ В ЭТОЙ СБОРКЕ (после пяти станций игры)"]
        t += [f"  a{s['slot']}  {s['name']}" for s in r["stations"]]
    return "\n".join(t) + "\n"
