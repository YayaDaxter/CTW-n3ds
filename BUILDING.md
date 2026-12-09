# Building from source

Most people do **not** need this page. To play, download the ready-made builder package for your system from
the Releases page ([docs/BUILDER_GUIDE.md](docs/BUILDER_GUIDE.md)): it already contains the port's program and
all helper tools and packs them together with your own ROM. This page is only for developers: for building that
program from source and for working on the project.

Be aware of one hard limit first: **the repository alone cannot produce anything playable, and parts of the
development pipeline cannot run without files derived from the ROM that are not (and will never be) in the
repository.** What exactly is listed under [What you cannot reproduce](#what-you-cannot-reproduce).

- [Layout](#layout)
- [Toolchain](#toolchain)
- [Building the port's program](#building-the-ports-program)
- [The development pipeline](#the-development-pipeline)
- [Building a `.cia`](#building-a-cia)
- [The helper tools](#the-helper-tools)
- [Tests](#tests)
- [Emulator build](#emulator-build)
- [What you cannot reproduce](#what-you-cannot-reproduce)
- [Rules for contributions](#rules-for-contributions)

## Layout

| Path | What |
|---|---|
| `game/port3ds/` | The 3DS program: loader, platform layer, renderer, 2D compositor, sound, music, ROM cache, storage, menu. `Makefile`, linker scripts `ds.ld` (console) and `ds_emu.ld` (emulator). |
| `game/engine/runtime/` | The runtime shared by the 3DS program and the PC test harness: HLE handlers and hardware model (`rt.c`), the interpreter (`armi.c`), the geometry engine (`gxc.c`), texture decoding (`gxtex.c`), the HLE table (`rt_hle.def`). |
| `game/engine/tools/` | Development tools: the image builder `mkimg.py`, scanners that find hardware accesses, checkers. |
| `builder/` | The builder: `ctw.py` (command line), `ctwbuild/` (package), `data/` (recipe, title description, badges, seed heat map), `profiles/`, `tests/`, `manifest.json` (every build step). |
| `tools/` | `rebuild_all.py` (runs the manifest), audio tools (`dspenc.c`, `psp_audio.py`), the save tool. |

## Toolchain

Used during development (other versions are untested):

| Tool | Version used |
|---|---|
| devkitARM (devkitPro) | r68 |
| libctru | 2.7.1 |
| citro3d | 1.7.1 |
| picasso (shader assembler) | 2.7.2 |
| Python | 3.9 and 3.11 for the builder; development-side tools additionally use `capstone` and `numpy` (and the PC simulator `unicorn`) |
| makerom | 0.19.0 |
| bannertool | 1.2.0 |

`DEVKITPRO` and `DEVKITARM` must be set as devkitPro's installer does. Development happened on macOS (Apple
Silicon). The port's program inside the release packages is not built on the developer's machine: the
repository's GitHub Actions workflow compiles it and makes the packages ([docs/CI.md](docs/CI.md)).

## Building the port's program

```
cd game/port3ds
make
```

produces `ctw-port.elf` (and a `.3dsx`). The ELF is what the builder packs; it contains no game data by itself.
Notes:

- The `Makefile` includes a `romfs` folder in the `.3dsx`. During development that folder holds the prepared
  game image, which makes such a `.3dsx` private. For a build without game data the folder can be empty - the
  builder supplies the real romfs when it makes the `.cia`.
- A plain `make` does not know the git revision; the first log line then says "unknown". `tools/rebuild_all.py`
  writes that information before building.
- `ds.ld` reserves the DS address range inside the program; do not replace it with the stock linker script.
- A plain `make` from a clean checkout of the public repository has not been verified by the project; the
  project's own builds always go through the pipeline below.

## The development pipeline

`game/port3ds/build.sh` runs `python3 -I tools/rebuild_all.py --group build`, which executes the steps of
`builder/manifest.json` in order and stops at the first failure:

1. verify the ROM;
2. verify the symbol map's checksum;
3. write the build's identity for the log header;
4. `mkimg.py`: make the prepared image from the ROM, the HLE table and the interpreted-function lists;
5. `builder/freeze.py`: split the image into the public recipe;
6. apply the recipe to the ROM and require a byte-identical image;
7. make the boot picture and banner from the ROM;
8. the no-ROM-content test on the recipe;
9. build the console program and the emulator program;
10. check the `.3dsx` relocations and the compiled shaders.

Other groups: `--group full` (the same from clean, plus more tests), `--group cia` (also the `.cia` files and
their verification), `--group user` (only what an end user's builder does: ROM check and recipe application),
`--group audio` (music sets from a mounted PSP disc). `--list` shows the steps of a group. Every run writes a
`BUILDINFO` file with tool versions and checksums of all inputs and outputs; keep it local, it describes
private files.

## Building a `.cia`

For yourself, from your own ROM, use the builder (in a checkout it is `builder/ctw.py`; a release package has
the same `ctw.py` in its folder, with the program and the tools already beside it):

```
python3 -I builder/ctw.py build --nds path/to/game.nds --out path/to/out --test --tag mybuild
```

It takes `game/port3ds/ctw-port.elf` when `builder/data/ctw-port.elf` does not exist. The result is checked
against the ELF (memory layout, New 3DS flags, services, save-data size) before it is delivered. Never publish
it.

## The helper tools

The release packages already contain all four. In a checkout you supply them yourself:

- **makerom** (Project_CTR) and **bannertool**: place the executables in `tools/ctr/` (or `builder/bin/`).
  The project used makerom's official release binary and built bannertool from source because no macOS binary
  was published.
- **dspenc**: `tools/audio/dspenc.c` is a single C file with no dependencies beyond the C library:
  `cc -O2 -o tools/audio/dspenc tools/audio/dspenc.c -lm`. Note on reproducibility: on Apple Silicon the
  compiler's default fused multiply-add changes the encoder's output in some files compared with a build using
  `-ffp-contract=off` (the quality is the same). Byte-identical audio across platforms would need that flag
  everywhere; this has not been standardised yet.
- **ffmpeg**: any build that decodes ATRAC3plus. Development used a third-party static build that is GPL
  licensed and is not redistributed by this project; the release packages carry an LGPL build instead.

## Tests

```
python3 -I builder/tests/test_builder.py          # synthetic disc images, station slots, refusals, clean-up
python3 -I builder/tests/test_profile.py          # the audio profile is consistent with the code
python3 -I builder/tests/test_rom.py ROM          # needs your ROM
python3 -I builder/tests/test_no_rom_content.py ROM builder/data/prep_recipe.json   # needs your ROM
python3 tools/save/test_ctwsave.py                # the save tool, synthetic saves
```

Tests that need the ROM or private files skip or fail without them. Last recorded result on the development
Mac: all of them together, `python3 -I -m unittest discover -s builder/tests`, ran 185 tests: OK, 24 skipped.

Host-side checks of the C code exist as small programs in `game/engine/tools/` (geometry engine against
recorded command streams, texture decoding, the car-radio rule).

## Emulator build

```
cd game/port3ds
make SPECS=ds_emu.specs TARGET=ctw-port-emu BUILD=build_emu EXTRA_CFLAGS=-DCTW_EMU
```

This variant links the whole DS address space as one block and reads scripted input, so the game can be driven
unattended in Azahar. Things to know:

- The **console** build does not reach gameplay in the emulator, and the emulator build is not for consoles.
- The emulator is forgiving where hardware is not. It accepted CPU writes to GPU video memory, reads of address
  zero, vertex shaders that leave outputs unwritten, and cross-core hand-overs without a barrier - all of which
  failed on the console. Review new code for these by hand.
- Emulated timing says nothing about console speed.

## What you cannot reproduce

| Missing | Why | Consequence |
|---|---|---|
| The ROM | It is the game. | Nothing runs without your own dump. |
| The symbol map used by `mkimg.py`, and the interpreted-function lists `game/engine/iosites*.json` | The map was decoded from a file inside the ROM, and the lists are keyed by its full function signatures, so both are game-derived. | The steps that rebuild the prepared image from scratch (`mkimg`, `freeze`) cannot run from the public repository alone. The public path is the other direction: `prep_recipe.json` + your ROM. Changing which functions are patched currently needs that map. |
| `builder/data/rom_delta.bin` | Game-derived (see the builder guide). | Encrypted dumps must be decrypted before use, unless a package was made with the delta (only while the repository is private, see [docs/CI.md](docs/CI.md)). |
| Reference pictures, traces, recorded command streams, logs | Made from the game. | Some checkers have nothing to compare against. |
| The PSP image, the radio mod, any converted audio | Not the project's. | Music steps need your own files. |
| Pre-built `.cia` / `.3dsx` with game data | They contain the game. | Build your own. |

Game function names from the symbol map appear in some source comments, in `rt_hle.def` and in `mkimg.py`; they
are names only, and none is 32 characters or longer: a function with a longer signature is given by its address
or by the start of its name.

## Rules for contributions

- Never commit or attach: ROMs, disc images, `.cia` / `.3dsx` / `.elf` files, the prepared image, audio,
  saves, console keys (`boot9.bin`, `movable.sed`), `dspfirm.cdc`, logs that contain personal paths.
- No bytes of game code or data in source, tests, issues or pull requests. Describe a location by address and
  size, and a patch by this project's own bytes.
- Say for every result whether it was seen on a real console or only in an emulator.
- Keep the existing code and comment style.
