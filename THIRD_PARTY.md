# Third-party software

This project's own code is MIT licensed ([LICENSE](LICENSE)). It relies on the software below. **None of these
programs or libraries is stored in this repository.** A licence is stated here only where the project's own
notes recorded it; for everything else the entry says "see upstream" - check the upstream project before
redistributing anything.

## Linked into the 3DS program

| Software | Used for | Version used | Licence |
|---|---|---|---|
| devkitARM (devkitPro) | Compiler toolchain, C library, start-up code | r68 | see upstream |
| libctru | 3DS system library | 2.7.1 | see upstream |
| citro3d | GPU library | 1.7.1 | see upstream |
| picasso | Shader assembler (build time) | 2.7.2 | see upstream |

`game/port3ds/ds.ld` and `ds_emu.ld` are linker scripts that carry a Mozilla Public License 2.0 header (they
are based on the toolchain's stock 3DS linker script); that file-level licence applies to them.

## Run by the builder (separate programs)

| Software | Used for | Version used | Licence |
|---|---|---|---|
| makerom (Project_CTR) | Packs the `.cia` | 0.19.0 | MIT |
| bannertool | Icon (SMDH) and banner container | 1.2.0 | MIT according to its repository - re-check before redistributing |
| FFmpeg | Decodes the PSP version's ATRAC3plus audio | 9.1 during development | Depends on the build. The build used in development was configured as GPL and is not redistributed by this project. The release packages carry a minimal LGPL build made by the CI workflow with only the needed decoders; its source archive is attached to each release. |
| Python (CPython) | Runs the builder | 3.9 or newer. Linux: the system's `python3`. The Windows package carries python.org's embeddable build; the macOS app carries a relocatable build from the python-build-standalone project. The exact versions are the ones pinned in the build workflow. | PSF licence; the bundled builds also carry the licences of the libraries they include. The licence text is in the package: `files/licenses/python-LICENSE.txt` (Windows), `Contents/Resources/licenses/python-LICENSE.txt` (macOS app). |
| Microsoft Edge, Google Chrome, Chromium, Brave | Show the builder's window on Windows and Linux when one of them is installed | whatever is installed | Not shipped; used as installed on the user's computer. |

The builder also extracts makerom's built-in launch-logo asset at build time in one optional development step;
nothing from it is stored in the repository.

## Used on the console or for installation

| Software | Used for | Licence |
|---|---|---|
| Luma3DS | Custom firmware the port runs under | see upstream |
| FBI | Installing the `.cia` on the console | see upstream |
| custom-install (with custom-install-finalize and save3ds) | Installing the title from a computer | MIT (custom-install); bundled components: see upstream |
| GodMode9 | Copying the two console-specific files custom-install needs | see upstream |

## Development references (not part of the port, not linked, not shipped)

| Software | Role | Licence |
|---|---|---|
| melonDS | DS emulator used as a reference for the original's pictures, register values and audio | GPL-3.0. A small development-only reference tool links it; that tool is not part of the port and would only ever be published under melonDS's licence. |
| Azahar | 3DS emulator used as a test rig | see upstream |
| Unicorn | CPU emulation library for the PC simulator | see upstream |
| Capstone | Disassembler library for the scanners and the image builder | see upstream |
| numpy, Pillow | Used by development-side Python tools | see upstream |

## Not third-party software, and not in the repository

- The game (ROM), the PSP disc image and any audio converted from them.
- The radio mod: not in this repository. A package may include seven of its stations, unchanged (third-party
  music, only while the repository is private; see
  [docs/BUILDER_GUIDE.md](docs/BUILDER_GUIDE.md#music-and-radio-stations) and [docs/CI.md](docs/CI.md)).
- `dspfirm.cdc` (Nintendo's DSP firmware; your own dump).
- `boot9.bin`, `movable.sed` (console-specific keys used by custom-install).
- The game-derived helper `rom_delta.bin` (not in this repository; a package may include it, 2 KB, only while the repository is private; see [docs/CI.md](docs/CI.md)) and the game's symbol map.

## Trademarks

Grand Theft Auto and Chinatown Wars are trademarks of Take-Two Interactive Software, Inc. / Rockstar Games.
Nintendo DS and Nintendo 3DS are trademarks of Nintendo. PSP is a trademark of Sony Interactive Entertainment.
This project is not affiliated with or endorsed by any of them.
