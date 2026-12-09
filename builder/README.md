# builder/ — the port's builder

Goal: a user with their own GTA Chinatown Wars DS ROM (and, optionally, the PSP ISO)
gets the final build on their own computer, and nothing published contains the game. The normal dev build goes
through the builder's path too, so every console test build also checks that the builder reproduces it.

| File | What |
|---|---|
| `ctw.py` | command line: `ctw.py rom ROM [OUT]` (identify, verify; OUT: write the ROM in the form the port uses), `ctw.py apply RECIPE ROM OUT [--same FILE]`, `ctw.py splash ROM OUT [--ppm FILE]`, `ctw.py banner ROM OUT --bannertool EXE [--silent] [--keep DIR] [--optional]` |
| `ctwbuild/nds.py` | NDS header, FAT, ARM9 overlays, the post-crt0 ARM9 image (port of `ds9image.py`) |
| `ctwbuild/boom.py` | the game's code checksum (cBoom) in plain Python (port of `game/engine/tools/boom.py`) |
| `ctwbuild/rom.py` | load `.nds` / `.zip` / trimmed dump; normalise an encrypted dump (SHA-1 `7e57079e…`) to the supported one; verify YGXP rev 0, header CRC16, SHA-1 |
| `data/rom_delta.bin` | **private**: plain XOR encrypted secure area (2 KB) of the supported dump, made by `ctw.py rom-delta`; lets `rom.py` take encrypted dumps without any DS key. Public packages carry it only when built with `--rom-delta FILE` (`bundle` / `app`, with `--public`; CI: the variable `ROM_DELTA_SHA256`, only while the repository is private): they then take both forms of the dump, `bundle.json` says `"rom_delta": true`; without it they take decrypted dumps only |
| `data/romhot_seed.bin` | the seed heat map (block heat only, no game bytes): `build.py` puts it into every build as `romfs:/romhot.bin` |
| `data/seed_save_100.sav` | **private** (git-ignored): a 100 % save for the builder's optional "starter save" (`ctw.py build --starter-save`, `romfs:/ctw.sav`) |
| `ctwbuild/recipe.py` | `prep_recipe.json` + ROM → `ctw_prep.bin`, byte for byte what `mkimg.py` writes |
| `ctwbuild/wad.py` | the game's archive `ROM.TOC` + `ROM.WAD` (files found by name hash) |
| `ctwbuild/splash.py` | ROM → `splash.bin`: the briefcase picture for the boot screen (private, never published) |
| `ctwbuild/art.py` | ROM → the `.cia`'s icon 48x48 and 2D banner 256x128 (the briefcase picture; private), silent WAV |
| `ctwbuild/cia.py` | `ctw.py cia`: bannertool makesmdh / makebanner (or a given `.bnr`), makerom → `.cia` (private) |
| `ctwbuild/exheader.py` | `ctw.py exheader`: the CIA's exheader checked against the ELF (memory, 124 MB, 804 MHz, SVCs, services) |
| `data/ctw.rsf` | makerom ROM spec of the `.cia` (the project's own, no game data) |
| `ctwbuild/cgfx.py` | CGFX (banner model container) reader + structure-keeping writer, CBMD/BNR and CWAV readers, LZ11 decoder, RGBA4 tiling |
| `ctwbuild/banner.py` | ROM → `banner.bnr`: the HOME-menu banner, a 3D briefcase with the game's title picture (private) |
| `ctwbuild/iso.py` | PSP disc image reader without mounting: ISO9660 and CSO v1, `PARAM.SFO` |
| `ctwbuild/audio.py` | PSP `.AT3` / radio mod -> `aNN.ctwa` with fixed station slots, a cache, `stations.txt` (same ffmpeg + dspenc commands as `tools/audio/psp_audio.py`) |
| `ctwbuild/icons.py` | station icons: the kept badges of `data/icons/`, else a grey number plate |
| `ctwbuild/build.py` | `ctw.py build`: the whole builder in one call; messages in Russian or English (`lang`) |
| `ctwbuild/i18n.py` | the two languages of every text for the user: `tr(text, lang)`, the Russian -> English table, station genres in Russian, the system's language. Every request (`ctw.py api`, the page's server, `ctw.py build --lang en`) may carry `lang`: `ru` (default) or `en` |
| `ctwbuild/bundle.py` | `ctw.py bundle OUT`: the standalone release folder (the project's own files + third-party tools; private). `--public`: a folder to give away - tools from `--tools` only, no GPL ffmpeg, nothing game-derived (the one exception: `--rom-delta FILE`, win / linux), no working notes. win / linux layout: the launcher (`CTW Builder.exe` given with `--launcher FILE`, or `ctw-builder.sh`) + a bilingual `README.txt` + `files/` with everything else; mac: flat, as before |
| `ctwbuild/api.py` | `ctw.py api`: the Mac app's engine - one JSON request on stdin (env / describe / build), JSON Lines out, cancel (stdin line, SIGTERM, lifeline) |
| `ctwbuild/macapp.py` | `ctw.py app OUT`: `CTW Builder.app` (Swift window, engine, Helpers; ad-hoc signed, its `--selftest` run; `--dmg`: `CTW-Builder-TAG-mac.dmg`). Private variant: the mod's stations sha1-checked against the private `profiles/mod.local.json` - without that file `--stations none` only. `--public --tools DIR --python DIR [--licenses DIR]`: the macOS release package - a relocatable CPython in `Contents/Resources/python`, no `rom_delta.bin`, no starter save, no GPL ffmpeg, tools that load system libraries only, no mod audio except the stations pack given with `--stations-pack`, no `rom_delta.bin` except the ROM delta given with `--rom-delta` (the app then takes encrypted dumps too) |
| `ctwbuild/stationpack.py` | the embedded stations pack: seven base mod stations (slots 36-42, third-party `.at3` files) + `index.json`. `ctw.py stations-pack OUT.tar` makes it (needs the private `profiles/mod.local.json`), `stations-pack --check` verifies one, `bundle --public` / `app --public` take it with `--stations-pack DIR_OR_TAR` (`files/stations`, `Contents/Resources/stations`; `bundle.json` `stations_pack`). Never in the repository or the export; only for packages given out while the repository is private (`docs/CI.md`) |
| `macapp/*.swift`, `macapp/Info.plist` | the Mac app's window (SwiftUI, arm64, macOS 12+; Russian / English with a RU | EN switch, every text in `Strings.swift`): `App.swift` (launcher, `--selftest [--require-bundled-python]`, `--headless`, `--snapshot`), `Engine.swift` (python lookup: the bundled one first, `EngineJob`), `Model.swift`, `ContentView.swift`, `Icon.swift` (the project's own icon drawing) |
| `app/server.py`, `app/page.html` | the Windows / Linux window (Russian / English: the page's `TEXT` table, RU | EN switch, the choice kept in `settings.json`): a local page served to an Edge / Chrome app window (`--window`; a browser tab when neither is found), one instance (`running.json`), ends after the window is closed, log in `builder.log` when there is no console |
| `launcher/` | `CTW Builder.exe`, the Windows launcher (C, Win32 only; the release workflow compiles it with mingw): starts `files\python\pythonw.exe ... files\app\server.py --window`; its icon (`make_icon.py`), version block, manifest |
| `CTW Builder.bat`, `ctw-builder.sh`, `CTW Builder.command` | script launchers of the same window: the Windows fallback (with a console), the Linux launcher, the Mac dev fallback |
| `data/icons/iconNN.bin` | the project's own badges of the extra stations 30..46 |
| `tests/test_builder.py` | disc image reader on a synthetic ISO / CSO, disc identity, fixed slots, icons, refusals, disk-space estimate, cleanup, cancel, `ctw.py api`, app station check, the public app's checks, a ROM-only build leaves only the result |
| `tests/test_portable.py` | the window's server (app window command, quit rules, single instance, a real run without a window), the launchers, the release folder layouts |
| `freeze.py` | **dev only**: ROM + `ctw_prep.bin` → `data/prep_recipe.json` (the project's bytes + references) |
| `data/prep_recipe.json` | the recipe (public half: addresses, the project's bytes, references; no game bytes, no names) |
| `manifest.json` | every build step in order: inputs, tool, arguments, outputs, how it is verified |
| `profiles/default.json` | the approved defaults: PSP music map, extra stations 30–46, rates, runtime defaults |
| `tests/test_no_rom_content.py` | no 32-byte window of the recipe's literals occurs in the ROM's code |
| `tests/test_profile.py` | the profile says what `psp_audio.py` and `rt_3ds.c` do |
| `tests/test_rom.py` | `.nds` / `.zip` / trimmed / encrypted dumps accepted (same image from a trimmed one), other dumps refused; `CTW_ROM_ENC=file` also tests a real encrypted dump |

Everything here is **Python standard library only** (no numpy, no capstone), so it runs on a plain Python 3.9+
on Mac, Windows and Linux. `mkimg.py` (dev side, makes the image the recipe is frozen from) still needs `.venv`.

## Use

From the project folder:

```sh
game/port3ds/build.sh                       # the normal build: manifest group "build" (~3-12 s)
python3 -I tools/rebuild_all.py             # group "full": clean rebuild + profile test, BUILDINFO-dev.json
python3 -I tools/rebuild_all.py --tag test30   # name the BUILDINFO after the console test build
python3 -I tools/rebuild_all.py --list      # the steps of a group
python3 -I tools/rebuild_all.py --group cia --tag test34   # + build-out/CTW-port-test34.cia (and -emu-), exheader checked
python3 -I builder/ctw.py rom game/rom/ctw.nds
python3 -I builder/ctw.py apply builder/data/prep_recipe.json game/rom/ctw.nds OUT/ctw_prep.bin
python3 -I tools/rebuild_all.py --group audio --set WAD=<mount>/PSP_GAME/USRDIR/WAD --set OUT=<folder>
```

Every build writes `build-out/BUILDINFO-<tag>.json` (git commit + dirty flag, tool versions, SHA-256 of all inputs
and outputs, per-step result) and `game/port3ds/source/gitinfo.h`, so the first line of every `log.txt` names
its build, e.g. `GTA CTW 3DS port - test build 6ec25d3-dirty, built 2026-11-25 18:25`.

## The recipe, in short

`ctw_prep.bin` is ~1.5 MB, almost all of it the game's own ARM9 code. `freeze.py` compares it with the pristine
image built from the ROM: equal runs become references (`int n` = n bytes of the game image at this address,
`{"ovl","off","n"}` = overlay bytes, a shadow granule number), the rest stays as the project's literal bytes (entry patches,
constant returns, stubs, the interpreter tables, the adjusted cBoom word, the header). Numbers at the time of writing: 4 segments,
340 patches, 280 shadow granules, 26 222 literal bytes, recipe 47 KB. `recipe.apply` rebuilds the file, checks
the cBoom word against the patched sum, the SHA-256 recorded in the recipe, and (in `build.sh`) compares it byte
for byte with `mkimg.py`'s output.

See `BUILDING.md` and `docs/HOW_IT_WORKS.md` in the repository root for the pipeline and the architecture.
