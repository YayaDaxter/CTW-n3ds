# Chinatown Wars for New Nintendo 3DS (CTW 3DS port)

The Nintendo DS version of Grand Theft Auto: Chinatown Wars running natively on a New Nintendo 3DS: the game's
original code on the 3DS's own CPU, the 3D drawn by the 3DS's GPU in stereoscopic 3D and wide screen.

**This repository contains no game data: no ROM, no game code, no art, no music, no keys and no firmware. To play
you need your own legally dumped copy of the game. A builder program on your computer turns that dump into an
installable `.cia`; nothing built from the game may be shared.**

<!-- SCREENSHOTS: intentionally none. Pictures of the running game are not part of this repository. -->

Русская версия (короткая): [README_RU.md](README_RU.md)

---

## Contents

- [What is this?](#what-is-this)
- [Features](#features)
- [Requirements](#requirements)
- [Quick start](#quick-start)
- [Controls](#controls)
- [The port menu (ZL+ZR)](#the-port-menu-zlzr)
- [Saves](#saves)
- [The ROM heat map (romhot.bin)](#the-rom-heat-map-romhotbin)
- [Sound and dspfirm.cdc](#sound-and-dspfirmcdc)
- [Test builds and logs](#test-builds-and-logs)
- [FAQ highlights](#faq-highlights)
- [Known issues and what was never tested](#known-issues-and-what-was-never-tested)
- [Building from source](#building-from-source)
- [Credits](#credits)
- [Legal](#legal)

More detail lives in [docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md), [docs/FEATURES.md](docs/FEATURES.md),
[docs/INSTALL.md](docs/INSTALL.md), [docs/BUILDER_GUIDE.md](docs/BUILDER_GUIDE.md) and [docs/FAQ.md](docs/FAQ.md).

---

## What is this?

It is easiest to say first what it is **not**:

- **Not a source port.** No decompiled or leaked source code of the game is used or included. The project has no
  C source of the game at all.
- **Not a static recompilation.** No instruction of the game is translated ahead of time into C or into another
  instruction set.
- **Not an emulator.** There is no emulated CPU running the game, no dynamic recompiler, no emulated DS hardware
  timing.

What it is: the game's **original ARMv5TE machine code for the DS's ARM9 processor runs directly on the 3DS's
ARM11 processor**, in user mode, loaded at the same memory addresses it has on a DS. The 3DS's CPU understands
those instructions natively, so the game logic runs at full hardware speed.

Everything *around* that code is new native code written for this project:

- the DS operating layer (the NitroSDK primitives the game calls: interrupts, threads, timers, file and card
  access) is replaced function by function;
- the DS's second processor (ARM7: sound, touch screen, clock, buttons X/Y) does not exist here; its jobs are done
  by new code;
- all DS hardware is replaced: the 3D geometry engine feeds the 3DS's PICA200 GPU (through citro3d), both 2D
  engines are a software compositor, the sound mixer and the music streams are a new driver, the cartridge ROM and
  the save chip are files, timers and interrupts are virtual, the touch screen and the real-time clock come from
  the 3DS.

The game's code is prepared once, on your computer, by the builder: it takes the code out of **your** ROM and
applies a public "recipe" of small patches (redirections into the new native code). The recipe contains only this
project's own bytes and positions - no bytes of the game. A small interpreter runs the few game functions that
talk to DS hardware registers directly. The whole design is explained in
[docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md), including what was tried before and did not work.

Why bother, when a 3DS can already start DS cartridges? The 3DS's built-in DS mode runs the game exactly as a DS
would: 256x192 pictures stretched or boxed, no access to the 3DS GPU, no 3D slider, no extra buttons. Here the 3D
world is drawn by the GPU at the top screen's own resolution, once per eye.

**Frame rate, stated plainly:** the game's logic runs at the display's refresh rate (about 59.8 Hz) and, exactly
like the original on a DS, the game produces a new 3D frame every second refresh - 30 3D frames per second. The
port does not turn that into 60.

This project was developed with the assistance of AI coding tools.

---

## Features

Everything in this list has run on a real New Nintendo 3DS XL unless the section
[Known issues and what was never tested](#known-issues-and-what-was-never-tested) says otherwise. The full list
with details is in [docs/FEATURES.md](docs/FEATURES.md).

**Picture**

- Stereoscopic 3D on the top screen, driven by the 3D slider. The depth of every point comes from the game's own
  3D coordinates, so the effect is real geometry, not a layered 2D trick.
- Comfort logic: the scene lies behind the screen plane, the amount that may come out of the screen is limited,
  wires and poles right at the camera stay near the screen surface, and the depth follows the scene smoothly
  instead of jumping. Strength and pop-out are adjustable in the port menu.
- Wide screen: the 3D world fills the whole 400-pixel top screen at the same scale (nothing is stretched; you see
  more of the city left and right). The HUD and other 2D layers stay in the centred 320-pixel area.
- The 3D is rasterized by the GPU at the 3DS's resolution with 24-bit colour, instead of the DS's 256x192 picture
  being scaled up.
- DS fog and the game's rain are drawn; rain streaks are drawn as visible light lines.

**Controls**

- Circle Pad walking in any direction (the DS game has 8 directions).
- C-Stick camera with three behaviours, and its own speed setting.
- Free aim with a crosshair on ZR; the C-Stick picks lock-on targets by direction.
- Optional "shoot out of the left / right window" on L / R while driving.
- ZL switches to the next radio station.

**Sound**

- A new sound driver for the DS game's sounds, sequences and streams.
- Optional: the music and ambience recordings of the PSP version (stereo, higher quality) in place of the DS
  streams, plus the PSP version's six additional radio stations - built from your own PSP disc image.
- Optional: further extra stations of a fan-made radio mod (stations of GTA IV and EFLC), from `.at3` files.
  The files come from a mod folder you supply. The builder takes them by fixed file names and gives them fixed
  station names (the list is in the builder guide).

**System**

- Installs as a normal title (`.cia`) with its own HOME Menu icon and 3D banner (made on your computer from your
  ROM).
- Saves in the title's own save data, automatic backups, export to / import from the SD card.
- A ROM block cache with read-ahead and a learning "heat map" so that driving through the city does not wait for
  the SD card.
- A port menu on ZL+ZR (the game pauses while it is open).
- Optional test builds that write logs and "bug marks" for reporting problems.

---

## Requirements

| What | Needed | Notes |
|---|---|---|
| Console | **New Nintendo 3DS XL** | Developed for and tested on a New Nintendo 3DS XL only. New Nintendo 3DS and New Nintendo 2DS XL: same hardware class, expected to work, not tested. Old 3DS / 2DS: not tested and not expected to be playable. See [Which console](#which-console). |
| Custom firmware | **Luma3DS** | Needed to install an unsigned `.cia`, and the port uses services Luma3DS provides (see [HOW_IT_WORKS](docs/HOW_IT_WORKS.md#what-it-needs-from-luma3ds)). |
| Game | **Your own dump of the DS game: Europe (game code `YGXP`) or USA (`YGXE`), revision 0**, a regular (encrypted) or a decrypted dump - any of them works | 134,217,728 bytes. The builder refuses any other image. See [Which ROM, and why only these](#which-rom-and-why-only-these) and step 1 below. |
| Optional: PSP disc image | Your own dump of the PSP version, USA, `ULUS10490` (`.iso` or `.cso`) | Only for the PSP music and the six PSP-only stations. |
| Optional: `dspfirm.cdc` | The DSP firmware dumped from your own console | Needed for sound if it is not already on your SD card. See [Sound](#sound-and-dspfirmcdc). |
| Computer | Windows 10 / 11 (64-bit), Linux (x86_64) or macOS (Apple Silicon) | The builder is packaged for each of them (macOS: an app in a `.dmg`); see step 2 for what exists so far. |
| SD card space | about 140 MB (game only) up to about 740 MB (PSP music and 13 extra stations) | The `.cia` holds everything. |

### Which console

The port was developed for and tested on a **New Nintendo 3DS XL** only. No other console has been tried.

- **New Nintendo 3DS (not XL) and New Nintendo 2DS XL:** the same hardware class. Expected to work, not tested.
- **Old 3DS / 2DS:** not tested, and not expected to be playable. The port is built around the New 3DS hardware:
  it spreads the game, the renderer, the geometry and the sound over the New 3DS's CPU cores at its 804 MHz
  clock with the L2 cache, and it asks for the New 3DS's 124 MB application memory. An old 3DS has a 268 MHz
  CPU, one core available to applications (plus a limited share of a second) and 64 MB. The code does fall back
  to a single thread and a smaller ROM cache when cores or memory are missing, so it may start - but nobody has
  tried it. ZL and ZR, the buttons that open the port menu, do not exist on an old 3DS (the other combination,
  L + R + START + SELECT, does), and the C-Stick camera is missing there too. Reports are welcome.

### Which ROM, and why only these

Supported are two images, both revision 0: Europe, game code `YGXP`, and USA, game code `YGXE`. Every package takes
both, each in its regular (encrypted) form as most dumping tools write it, and in a decrypted form; nothing has to
be decrypted first. The packages contain no game data and no file derived from the game (see
[docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md)). (v0.2.x took only a decrypted European dump.)

The port does not contain the game. It runs the game's own code, and every place where the port hooks into that
code or patches it is a fixed address found in these images. Other regions and revisions (for example the Japanese
release) have never been examined; their code sits at different addresses. So the builder checks the image and
refuses anything else, rather than produce a build that would crash. The first 2 KB of the game's code (the
"secure area") are not used by the port, except for two tiny system-call wrappers that the builder writes itself,
so the encrypted form needs no decryption; that rests on a scan of the game's code and on play tests of both
versions, see [docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md). Supporting another image is possible in principle, but its address tables and patches
would have to be made anew - that has not been done.

---

## Quick start

### 1. Verify your ROM

The builder accepts two game images, both revision 0, 134,217,728 bytes: **Europe, `YGXP`**, and **USA, `YGXE`**.
Known SHA-1 values of dumps as they are usually written:

| Dump | SHA-1 |
|---|---|
| Europe, decrypted secure area | `17f1d2cea0646efddf93ef3fbe470122347ab0b1` |
| Europe, regular (encrypted) | begins with `7e57079e` |
| USA, regular (encrypted) | begins with `e8bf0e3f` |

Compute the SHA-1 of your file:

| System | Command |
|---|---|
| Windows (Command Prompt / PowerShell) | `certutil -hashfile "game.nds" SHA1` |
| macOS | `shasum -a 1 game.nds` |
| Linux | `sha1sum game.nds` |

Things to know before you worry about a mismatch:

- **Encrypted and decrypted dumps are the same cartridge.** Most dumping tools write the first 2 KB of the game's
  code (the "secure area") in the cartridge's encrypted form, which gives a different SHA-1 from a decrypted dump
  of the same game. Both forms are accepted, and nothing has to be decrypted: the port does not use those 2 KB
  except for two tiny system-call wrappers, which the builder writes itself over that area. The builder compares
  the SHA-1 of the whole image after this replacement, so a hash of the file does not have to match one in the table
  above; the builder's own check is the one that counts. Of the four combinations only two have been tried: the
  decrypted European dump and the encrypted USA dump. The other two (encrypted Europe, decrypted USA) are covered
  by unit tests with stand-in bytes only, not by a real dump.
- The builder is more forgiving than a plain hash comparison: it also accepts a `.zip` with exactly one `.nds`
  inside, a trimmed dump (cut after the used area), and a dump that still carries cartridge test data in the unused
  header tail (it clears that area itself). It always verifies the result against the SHA-1 it expects for the
  image.
- The builder's own check is the authoritative one. It verifies the file before it builds anything and names
  the reason when it refuses one (other game, other region, other revision, modified or damaged dump). The same
  check can be run alone, see [Command line (optional)](#command-line-optional).

### 2. Get the builder

Download the file for your computer from the latest release on this repository's **Releases** page. A release
has three builder files (see "How far the packages are tested" below for what has been tried):

| System | File | How to start it | What it needs |
|---|---|---|---|
| **Windows 10 / 11**, 64-bit | `CTW-Builder-<version>-win.zip` | Unpack the whole archive, then double-click `CTW Builder.exe`. | Nothing to install: the package carries its own Python. |
| **Linux**, x86_64, glibc 2.35 or newer (for example Ubuntu 22.04 and later) | `CTW-Builder-<version>-linux.tar.gz` | Unpack, then run `sh ctw-builder.sh` in that folder (or in the file manager: right click on `ctw-builder.sh`, "Run as a program"). | The system's `python3`, version 3.9 or newer (present on common distributions). File dialogs use `zenity` or `kdialog` when one is installed; otherwise paste the path into the field. |
| **macOS 12 or newer**, Apple Silicon only | `CTW-Builder-<version>-mac.dmg` | Open the `.dmg`, drag `CTW Builder` onto the `Applications` folder shown beside it, then open it from Applications. | Nothing to install: the app carries its own Python. |

What the three look like:

- **macOS:** `CTW Builder.app` is an application with a window of its own - no web browser, no Terminal. There
  is no build for Intel Macs.
- **Windows:** `CTW Builder.exe` opens the builder in a window of its own, without a console window. That window
  is an app window of Microsoft Edge or Google Chrome; when neither is installed, the builder opens as a tab of
  the default browser instead.
- **Linux:** the same, with Chrome, Chromium, Edge or Brave; without them the builder opens as a tab of the
  default browser.
- On Windows and Linux, closing the window ends the builder a few seconds later; closing it during a build
  stops that build. A `README.txt` in English and Russian is in the package folder; everything else is in the
  folder `files`.

**The first start, macOS.** The app is not notarised by Apple, so macOS blocks the first start of the
downloaded app. This is expected, and it is needed once:

1. Double-click `CTW Builder` in Applications. macOS says it could not verify the app; press **Done**.
2. Open **System Settings -> Privacy & Security**, scroll down to **Security**, and press **Open Anyway** next
   to the line about CTW Builder. Confirm with **Open Anyway** and the password or Touch ID.
3. This is the way on macOS 15 and later. On macOS 12 to 14: right click the app, **Open**, then **Open**.

This prompt cannot be removed without a paid Apple developer signature, which the project does not have.
macOS may also ask whether CTW Builder may read the folder your files are in (Downloads, Documents, an
external disk): allow it.

**The first start, Windows.** `CTW Builder.exe` is not signed, so Windows SmartScreen may show "Windows
protected your PC" (unknown publisher): press **More info**, then **Run anyway**. If an antivirus blocks
`CTW Builder.exe`, start `files\CTW Builder.bat` instead: it starts the same builder, with a console window.

**What is inside.** Every package contains everything needed to make a working `.cia` out of the box: the
port's program, `makerom`, `bannertool`, an LGPL build of `ffmpeg` (for the music) and the project's encoder
`dspenc`. No devkitARM, no downloads, no command line. The builder never contacts the network.

**Music.** No package contains the game's music or any other game data: the DS and PSP music comes from your
own files only. The stations of a fan-made radio mod (third-party music: stations of GTA IV and EFLC) are
optional and come from your own folder of the mod: point the builder at it
([the mod's page](https://libertycity.net/files/gta-chinatown-wars/226884-radiostations-from-gta-4-eflc.html)); the
window shows the same link.

**How far the packages are tested.** The packages are made by this repository's GitHub Actions workflow, which
also compiles the port's program inside them. The form described here - `CTW Builder.exe` and the folder
`files` on Windows and Linux, the app in a `.dmg` on macOS - is new. The release run for the tag `v0.2.0` (2026-12-09) was the first fully green run of
this form on GitHub's servers (the port's program, the tools, the Windows and Linux packages, the macOS app and
`.dmg`, the tests on Windows, Ubuntu latest and Ubuntu 22.04, the release; the macOS jobs run on `macos-15`), see
[docs/CI.md](docs/CI.md). **By a person:** on a New Nintendo 3DS XL, a `.cia` made by the Windows package of
v0.2.2 (`CTW Builder.exe`, with the PSP music and two extra stations) was installed and runs correctly. The Linux
package has not been started by a person; only the automatic checks cover it. Builds of both versions (Europe and
USA) made by the developer's own builder with the secure-area replacement described above were installed and played
on a New Nintendo 3DS XL (2026-12-10; a new game, more than five minutes each). A v0.4.1 build was installed and
played on a New Nintendo 3DS XL (2026-12-10). What the workflow checks by itself:

- Windows, Ubuntu 22.04 and Ubuntu latest: the builder's unit tests, the self-test of the window's local
  server, a self-check that runs every bundled tool, and a launcher test - the launcher is started without a
  window, the builder has to answer, a second start has to find the running builder, and the builder has to end
  when told.
- macOS (arm64): the app is built and signed, its self-test has to run on the Python inside the app, the
  builder's self-check runs every bundled tool, and the signature and the self-test are checked once more from
  the mounted `.dmg`.

Not covered by any automatic check: the window itself (the Edge / Chrome app window, the macOS window), a
double click, the SmartScreen, antivirus and macOS first-start prompts described above, and a complete build
with a real ROM. A complete build with a real ROM, installed and run on a console, has been done with the
developer's own macOS build of the app and with the Windows package of v0.2.2; not with a Linux package.

### 3. Build the `.cia`

1. Start the builder as described above. It opens in a window of its own.
2. Choose your DS game dump (`.nds`, or a `.zip` with one `.nds`).
3. Optional: choose the PSP `.iso` / `.cso`, a radio mod folder and your `dspfirm.cdc`, and tick the extra
   stations wanted.
4. Choose the output folder.
5. Press the build button.

What the optional music sources give:

- **PSP image:** the sound of the game's own five stations, the city ambience, the jingles and the character
  themes is then always taken from the PSP recordings (better quality). The six stations that exist only in the
  PSP version (`a30`-`a35`) are **added** after the game's five when they are ticked; they never replace them.
- **Radio mod:** the mod's stations follow after those. They are optional; they can be ticked once the mod
  folder is given.

The window's texts and the builder's messages are Russian or English (the note beside the `.cia` always has both). The window starts in the system's
language (Russian on a Russian system, English on any other); the RU | EN switch at its top right changes it,
and the choice is remembered.

The result is one file, for example `CTW-port-NAME-psp-st6.cia`, plus a short text note beside it (one file in both languages: English first, then Russian). A build never
overwrites an earlier result: a taken name gets ` (2)`, ` (3)` and so on. All options are explained in
[BUILDER_GUIDE](docs/BUILDER_GUIDE.md).

On an Apple Silicon Mac a game-only build took about 6 seconds, a build with the PSP image and 13 stations about
one minute (measured on the development machine).

### 4. Install

Two ways, both described in [docs/INSTALL.md](docs/INSTALL.md):

- **FBI** (on the console): copy the `.cia` to the SD card, open FBI, choose the file, "Install and delete CIA".
- **custom-install** (on the computer): writes the title straight onto the SD card, which is much faster for the
  big builds; a small finalize program is then run once on the console. It needs two files from your own console
  (`boot9.bin`, `movable.sed`) - never share them.

Installing a newer build over an older one keeps your save. **Deleting the title deletes the save** - export it
first (port menu, page SAVE).

### 5. Play

Start "GTA: Chinatown Wars (3DS edition)" from the HOME Menu. ZL+ZR opens the port menu. Push the 3D slider up.

### Command line (optional)

Nobody needs this to play; it is the advanced route. The window and the command line are the same builder.
In the Windows and Linux packages `ctw.py` is in the folder `files`; run it from there. On Windows use the
package's own Python, `python\python.exe -I -X utf8`, in place of `python3 -I`. The macOS app carries the same
`ctw.py` inside itself; how to call it is in [BUILDER_GUIDE](docs/BUILDER_GUIDE.md#commands-optional). In a
checkout of this repository the file is `builder/ctw.py`.

Check a ROM:

```
python3 -I ctw.py rom path/to/game.nds
```

prints `ROM ok: YGXP rev 0 ...` (or `YGXE`) with the SHA-1 of the whole image in the form the port uses (after the
replacement of the secure area described above: Europe `cf584ecb...`, USA `44d317b0...`, not the hash of the file
itself) and which form the input had, or the reason for refusing the file.

Build, game only:

```
python3 -I ctw.py build --nds path/to/game.nds --out path/to/output-folder
```

With the PSP music and the PSP stations:

```
python3 -I ctw.py build --nds path/to/game.nds --iso path/to/psp.iso --out path/to/output-folder
```

Useful options: `--test` (a test build that writes logs, see below), `--dsp path/to/dspfirm.cdc` (put your DSP
firmware into the `.cia`), `--stations 30,31,36` (choose extra stations), `--tag NAME` (a label in the file
name). The full list is in [BUILDER_GUIDE](docs/BUILDER_GUIDE.md#commands-optional).

Building the port's program and the packages themselves from source is a separate, developer-only matter:
[BUILDING.md](BUILDING.md).

---

## Controls

The DS buttons map one to one: A, B, X, Y, L, R, START, SELECT and the D-Pad do what they do on a DS, and the
bottom screen is the DS touch screen. The port adds:

| Input | What it does |
|---|---|
| Circle Pad | Moves like the D-Pad; on foot it walks in any direction ("Walking: 360"), not only the DS's eight. |
| C-Stick | Turns the camera (locked&sync by default when no saved settings exist; four values in the port menu, including off). While locked on a target: picks another target in the pushed direction. |
| ZR (tap) | Free aim: a crosshair appears; R fires at it (on foot A fires too). Tap ZR twice quickly: crosshair and camera turn together. Tap again: off. |
| ZL (tap) | Next radio station. |
| ZL + ZR (pressed together) | Opens / closes the port menu. L + R + START + SELECT does the same. |
| L / R while driving | Only with "Car shooting: L/R sides": shoot out of the left / right window; A then does what R normally does in a car. Off by default (the game's own automatic drive-by on A). |
| 3D slider | Stereo depth, from off to the "3D strength" set in the port menu. |
| HOME | Meant to suspend the game to the HOME Menu, as in any title. **Not confirmed on a console:** in the only console test, returning from the HOME Menu left the picture frozen; the fix made after that was checked in the emulator only. Save before pressing HOME. |

Not available: the DS microphone, wireless features, closing the lid as a game input. **Microphone:** it is not
implemented. The game's microphone functions are replaced by ones that return a fixed value and record nothing,
so the game never receives any sound from it - to the game the room is always silent. Where the game asks for the
microphone, its own alternative control (an on-screen element or a button) has to be used; not every such place
in the game has been checked.

---

## The port menu (ZL+ZR)

Press ZL and ZR together (or L + R + START + SELECT). The game and its sound pause; the top screen keeps showing
the paused picture, so the picture settings show their effect at once. The menu's own texts are English only.

**How to use it.** **L / R** change the page (the tabs at the top can be touched too), **D-Pad up / down** move
between rows, **D-Pad left / right** change the value of the marked row (left = previous, right = next), **A**
does the same as right (see the notes per row), **B** closes the menu, ZL+ZR again also closes it. Touching a row
marks it and does what A does. The last two lines of the screen explain the marked row (in English).

**When a change takes effect, and what is stored.** Every value takes effect at once: the picture settings are
read for every picture, the control settings when the game runs again. The values are written to the file
`settings.txt` in the title's own save data (with the SD fallback, in `sdmc:/3ds/ctw_data/`) when the menu closes
with something changed since it was opened, also when "Exit game" is chosen; they are read again at the next
start. Nothing is stored for the rows of the SAVE and TEST pages and for "Exit game". A value in that file that is
not valid is ignored and the default is used. Defaults apply only when no saved settings exist on the console; saved
settings win. Since v0.4.1 the defaults are "2D filter: sharp" and "C-stick camera: locked&sync" (before: pixel
filter, camera off). The default values were checked in the emulator build's log and by reading the code; the port
code with these defaults has not run on a console (the console tests ran with the old defaults).

Rows that ask "A = yes" (Exit game, Export, Import) need A a second time; B or any D-Pad direction cancels.

A `*` next to a value, and `*file` in the corner, only appear in developer builds, where a switch file on the SD
card overrides that setting.

### Page SCREEN

| Row | Values (default in bold) | What it does |
|---|---|---|
| 3D strength | 1.00, 1.25, **1.50**, 1.75, 2.00 | How strong the stereo depth is with the 3D slider at the top; the slider scales it from off up to this value. Left / right step through the values and stop at the ends; **A** steps up and, after 2.00, goes back to 1.00. |
| Pop-out | low, **mid**, high | How far things in front of the screen plane (roofs, lamp posts) may come out of the screen. Steps and **A** as above (after "high" A goes back to "low"). |
| 2D filter | pixel, soft, **sharp** | How the DS 2D layers (256x192: text, HUD, menus) are scaled by 1.25 on the top screen. **pixel**: nearest-neighbour (the behaviour before v0.4.1); letters get uneven stroke widths. **soft**: bilinear. **sharp**: each shown 2D layer is first drawn at 2x with nearest sampling into a 512x512 render target in VRAM, then scaled down with bilinear filtering; strokes are even, without the blur of soft. **sharp** uses about 3 MiB of VRAM (soft about 1 MiB), allocated only when used; if a target cannot be allocated, the port falls back to pixel. Does not change the stereo 3D. Left / right step through the values; **A** steps up and, after "sharp", goes back to "pixel". Verified on a New Nintendo 3DS XL (2026-12-10, developer test builds): all three modes were tried, sharp was judged the most comfortable; the console log shows the targets allocated and unchanged frame pacing (no late or dropped frames over 2.5 minutes). The default (sharp) was checked by reading the code; in the emulator build the default stays pixel. |
| Wide screen | **on**, off | **on**: the 3D world fills the whole 400-pixel top screen at the same scale (more of the city to the left and right); the HUD and other 2D layers stay centred. **off**: the DS's 4:3 box. Even with "on" the 4:3 box comes back for a picture whose 2D layer covers the edges (menus, full-screen pictures). Read at the start of every picture. |

### Page CONTROLS

| Row | Values (default in bold) | What it does |
|---|---|---|
| C-stick camera | off, peek, locked!sync, **locked&sync** | Left / right and A go round the four values. **off**: the C-Stick does not turn the camera. **peek**: the view turns by as much as the stick is pushed and, when the stick is let go, eases back behind the player. **locked!sync** ("locked, no sync"): the stick turns the view at a speed set by how far it is pushed, and the view stays turned when the stick is let go; a walking direction that is pressed keeps the camera angle of the moment it was pressed until it is released; L (the game's "camera behind the player") brings the view back. **locked&sync** ("locked, with sync"): the view turns the same way, but walking always goes by the view as it is now, and once the stick is let go the game's own camera takes over from where the view was turned (standing it stays; walking it comes round behind the player). While aiming, the C-Stick picks targets instead. On foot the game's own camera code places the camera; in a car or boat the picture itself is turned. |
| Camera speed | 0.1 ... 2.0, step 0.1, default **1.0** | How fast the camera turns with the C-Stick (also how fast the crosshair turns in the free-aim mode where the camera turns with it). |
| Walking | **360**, 8 ways | **360**: on foot the Circle Pad's exact direction is used. **8 ways**: the eight directions of the DS's D-Pad. Menus, driving and everything else see the Circle Pad as a D-Pad in both cases. |
| Free aim (ZR) | **on**, off | **on**: ZR (tap) shows a crosshair that the C-Stick moves; R fires at it, and on foot the game's own lock-on and auto-aim are not used meanwhile. A second tap within about a third of a second makes the C-Stick turn the camera (as locked&sync) with the crosshair ahead; the next tap switches it off. In a vehicle there is one mode only; R fires and A does what R does there (the handbrake). **off**: ZR does nothing. |
| Aim speed | 0.1 ... 2.0, step 0.1, default **1.0** | How fast the crosshair goes to where the stick points. |

### Page CAR

| Row | Values (default in bold) | What it does |
|---|---|---|
| Car shooting | **game**, L/R sides | **game**: the DS game's own behaviour (hold A: automatic drive-by at targets on both sides). **L/R sides**: in a car L shoots out of the left window and R out of the right one (auto-aim only within that window, otherwise straight out of it); A then does what R does in a car. On a bike L is left, R is right, L + R forward. |
| Extra radio | **on**, off; "none" when the build has no extra stations | **on**: the extra stations (PSP-only and radio-mod stations) are in the ZL / radio-button cycle after the game's own five, and some cars start tuned to one. **off**: only the game's own five stations; a car that was on an extra station goes back to its own. |

### Page SAVE (builds made by the builder only)

| Row | What it does |
|---|---|
| Export save to SD | Asks "A = yes", then copies the save in use to `sdmc:/3ds/ctw_save/ctw.sav` (an earlier file there is kept as `ctw_old.sav`). The result is shown in the two lines under the rows. |
| Import save from SD | Asks "A = yes", then replaces the game's save with `sdmc:/3ds/ctw_save/ctw.sav`. The file is checked first (size, that it is a Chinatown Wars save, checksum, a game saved in it); on failure the reason is shown and nothing changes. The replaced save is moved into the backups by the same rules as at a start (not when it was empty or damaged). On success the game stops: start it again to play the imported save. |

### Page TEST (test builds only)

| Row | What it does |
|---|---|
| Mark a bug | Writes a numbered mark into the log (loaded mission code, player position, vehicle, aim state) and saves pictures of the moment (`bugN_*` in `sdmc:/3ds/ctw_logs/`), then closes the menu by itself (after the pictures are written, at most about two seconds). Tell the number when reporting the problem. |

### On every page

| Row | What it does |
|---|---|
| Exit game | Asks "A = yes"; then leaves the game (a test build also saves its log). The menu's settings are stored first. |

---

## Saves

- The save is the DS game's own save image (512 KB), kept as `ctw.sav` **inside the title's save data**, like a
  normal 3DS game - not in a folder on the SD card. The port menu's settings and the ROM heat map live there too.
  The title reserves 4 MB of save data.
- **Backups.** At every start the save as it was loaded is copied to `ctw_backup.sav`, and the previous backup to
  `ctw_backup_old.sav`. The rotation is skipped for an empty save, a save without any game saved in it, or one
  with a bad checksum, so a damaged save cannot push the last good backup out.
- **Export / Import** are explicit actions on the port menu's SAVE page and use `sdmc:/3ds/ctw_save/ctw.sav`.
  Import refuses a file of the wrong size, of another game, or with a bad checksum. To move a save between
  consoles: export, copy the file on a computer, import. Export writes the save currently in use, not a backup.
- **The backups cannot be restored from the port menu.** `ctw_backup.sav` and `ctw_backup_old.sav` stay inside
  the title's save data; the port has no menu item that brings one back or copies it to the SD card. Reaching
  them needs a separate save-data manager homebrew, which the project has not tried. If you want a copy you can
  restore yourself, use Export regularly and keep the exported files on a computer.
- **Deleting the title deletes the save data.** Export first. Installing a new build over the old one keeps it.
- **Optional starter save.** The builder has an option (a checkbox in its window, `--starter-save` on the
  command line) that puts a ready-made save into the `.cia`; the game installs it at the first start only if the
  title has no save at all, never over your own. The save file itself is not part of this repository or of the
  packages, so the option is only offered when you place your own valid save into the builder's data folder as
  `seed_save_100.sav` (`files/data/` in the Windows and Linux packages, `builder/data/` in a checkout of the
  repository; the macOS app is signed and is not meant to be changed). The builder checks its size, game id,
  checksum and that a slot is in use.
- **SD fallback.** If the title's save data cannot be opened or formatted on a console, the port keeps the save,
  backups, settings and heat map in `sdmc:/3ds/ctw_data/` instead, shows the result codes once on the start
  screen and writes them to `why.txt` in that folder. If you ever see that screen, please report the codes.

---

## The ROM heat map (romhot.bin)

**What it is.** On a DS the game streams the city (map sectors, models, textures, sounds) from the cartridge
while you play. Here those reads come from the SD card, and a read the game has to wait for is a visible hitch -
on the console a single 8 KB read costs about 8 ms. So the port keeps the ROM in a block cache in memory (8 KB
blocks, as large as free memory allows, up to 32 MB) with a loader thread that reads ahead.

The **heat map** is a tiny file - a 20-byte header and one byte per 8 KB block of the ROM, 16,404 bytes in all -
that remembers *which blocks the game actually used*. At start, the loader thread reads the hottest blocks into
the cache in the background, before the game asks for them. It holds only these counters, no game data.

**Why the first session stutters less.** Every `.cia` the builder makes carries a seed heat map
(`builder/data/romhot_seed.bin`) recorded during play on a real console. Without it, the very first session
would start with a cold cache and learn from nothing.

**How it keeps learning.** Each session raises the heat of the blocks it used and slowly lowers the heat of
blocks it did not, so the map follows where *you* play and forgets what was needed once long ago. It is written
at exit and about every two minutes during play, in a quiet moment so the write itself does not cause a hitch.
The sound streams are left out on purpose.

**Where it lives.** Your own `romhot.bin` is in the title's save data (or in `sdmc:/3ds/ctw_data/` with the SD
fallback). Once it exists, the seed is not used again. Deleting the title's save data resets it to the seed.

Measured effect: see [HOW_IT_WORKS](docs/HOW_IT_WORKS.md#rom-block-cache-read-ahead-and-heat-map).

---

## Sound and dspfirm.cdc

The 3DS's sound processor needs its firmware as a file, `dspfirm.cdc`. It is Nintendo's and is **not** part of
this repository or of the port.

- Most consoles set up for homebrew already have `sdmc:/3ds/dspfirm.cdc`. Then there is nothing to do.
- If not: open Luma3DS's Rosalina menu (L + D-Pad Down + SELECT), "Miscellaneous options", "Dump DSP firmware".
- Alternatively give your own dump to the builder (the `dspfirm.cdc` field of its window, or `--dsp FILE` on
  the command line); it is then packed into your `.cia`. The builder refuses a file that is not a real DSP
  firmware. A file on the SD card takes precedence over the packed one.
- Without the firmware the game runs normally but silently.

---

## Test builds and logs

A normal build writes no logs and no files outside its save data. A **test build** (the "test version"
checkbox, or `--test` on the command line) additionally:

- writes `log.txt` and `trace.txt` into `sdmc:/3ds/ctw_logs/` (the previous run's files are kept as
  `log_prev.txt` and `trace_prev.txt`, so two runs are available);
- shows the TEST page with **Mark a bug** in the port menu; each mark adds `bugN_top_left.ppm`,
  `bugN_top_right.ppm` and `bugN_over.bin` to the same folder;
- shows "test build" and its tag in the title's long name.

Logging runs on its own thread and does not slow the game (measured on the console: 59.7 frames per second
average with logging on, about 350 KB of log per 11 minutes). When you report a bug, copy the files **before**
starting the game two more times, and attach them with the mark number. The issue templates list what else to
include.

---

## FAQ highlights

- **Is 60 fps possible?** The game logic already runs at the display rate; the 3D is 30 frames per second by the
  game's own design, as on the DS.
- **Old 3DS / 2DS?** Not tested, and not expected to be playable. See [Which console](#which-console).
- **USA or Japanese ROM? Another revision?** Europe `YGXP` revision 0 and USA `YGXE` revision 0 are supported, in
  the regular (encrypted) and in a decrypted form; the builder refuses the rest. The port's hooks and
  patches are fixed addresses found in these images, and no other image has been examined.
  See [Which ROM, and why only these](#which-rom-and-why-only-these).
- **Do I need Python, devkitARM or a compiler?** No. Download the builder for your system
  ([step 2](#2-get-the-builder)). The Windows package and the macOS app carry their own Python; Linux uses the
  `python3` that is already on the system.
- **Does it work in an emulator?** A special emulator build exists for development; the console build does not
  run to gameplay in Azahar. Emulators are not a supported way to play.
- **Can I share my `.cia`?** No. It contains the game.
- **Where are PSP graphics / PSP missions?** Not part of the port. Only the PSP version's audio is used.

The full list is in [docs/FAQ.md](docs/FAQ.md).

---

## Known issues and what was never tested

Honest status at the time of writing.

**Tested on a real New Nintendo 3DS XL:** booting, the intro, free roaming on foot and by car, the first story
missions, eight missions chosen because they use unusual mechanics (sniper scope, helicopter, boats, bomb
defusal and other touch-screen mini-games), stereo 3D, wide screen, the port menu and its settings, C-Stick
camera, 360-degree walking, free aim, L/R car shooting, ZL station switching, sound, PSP music and extra
stations, installing and starting the `.cia` from the HOME Menu, saving into the title's save data, "Export save to SD" and "Import save from SD" of the port menu (a save exported from one installed build was imported into another and loaded), installing
with custom-install. Added on 2026-12-09: a USA build made by the developer's own macOS builder was installed and played on the console
(on 2026-12-10 both versions again, built from the regular USA dump and the decrypted European dump with the secure-area replacement of v0.4.0 - see [docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md); a v0.4.1 build was installed and played on the same day); port saves exported from the USA build import into the European build and the other way round (both tried); the optional starter save (100 %) was
tried and loads; the title shows as "GTA: Chinatown Wars (3DS edition)" in FBI's Titles list. Play sessions of 20
to 43 minutes ran at an average of 59.7-59.8 game frames per second without a stop.

**Never tested on a real console (emulator or development computer only):**

- the seed heat map inside the `.cia`, and the title text in the HOME Menu (the name in FBI's list was seen; the
  HOME Menu text was not specifically looked at);
- the SD fallback folder (the save folder used when the title's own save data cannot be used);
- importing a save dumped from a real DS cartridge, a DS emulator or a flashcard;
- a `.cia` made by a downloaded Linux package (the Windows package of v0.2.2 has been tried, see above);
- sleep mode (closing the lid) during play, and returning from the HOME Menu into the running game after the
  last fix in that area (checked in the emulator only);
- the game from start to credits: nobody has played the whole story on the port yet;
- any console other than one New Nintendo 3DS XL (New Nintendo 3DS, New Nintendo 2DS XL, old 3DS / 2DS), and
  any Luma3DS version other than the one on it.

**Known gaps and issues:**

- Not implemented: the microphone (the game always gets silence, see [Controls](#controls)); DS wireless
  features; a few rarely used DS 2D features of the picture compositor: the *sprite window* (sprites that are not
  drawn but cut out the places where layers show), *bitmap sprites* (sprites whose picture is a bitmap instead of
  tiles), *mosaic* (the blocky "pixelation" effect) and the largest bitmap background mode (a 512x1024
  background). These are skipped by the compositor; no place in the game where their absence is visible is known so far,
  and whether the game uses them anywhere has not been checked.
- The DS 3D engine's *edge marking* (coloured outlines along polygon edges) is not drawn by the port. The game does
  turn it on (established by reading the game's code: the display control value it writes has the edge-marking bit
  set, and its renderer initialisation writes the edge colour table). The edge colours and which polygons are outlined
  have not been determined; no toon-table use was found in the main ARM9 code. Not compared on a console.
- The sound driver's sequence player (the DS's synthesized music format) is the least tested part of the sound.
- With wide screen on, a thin black vertical line (about one or a few pixels wide) sometimes appears for a
  moment near the place where the left edge of the original (non-wide) picture would be. Seen on the console
  while driving, when a pop-up text such as "Near miss" appears. In a few screens the bars come back by design
  (menus, full-screen pictures).
- With the C-Stick camera turned, walls can come between camera and player in vehicles (on foot the game's own
  camera logic handles walls).
- A title installed with custom-install was not listed in System Settings' Data Management on the test console;
  it can be removed with FBI (Titles).
- The RU | EN switch of the builder's window is new: it is covered by automatic tests only and has not been
  seen in an open window yet (neither the macOS window nor the Windows / Linux one; the Windows window was opened by a person, but this switch was not looked at specifically).
- Texture smoothing and PSP car models exist in the source as unfinished experiments; they are switched off and
  not part of builds.

---

## Building from source

Only for developers - to play, the builder package from [step 2](#2-get-the-builder) is all you need. See
[BUILDING.md](BUILDING.md): the toolchain (devkitARM, libctru, citro3d), how the port's program is built,
what the development pipeline checks on every build, and which parts cannot be reproduced without the ROM.

---

## Credits

See [CREDITS.md](CREDITS.md) and [THIRD_PARTY.md](THIRD_PARTY.md).

---

## Legal

- Grand Theft Auto and Chinatown Wars are trademarks of Take-Two Interactive Software, Inc. / Rockstar Games.
  Nintendo DS and Nintendo 3DS are trademarks of Nintendo. PSP is a trademark of Sony Interactive Entertainment.
  All other trademarks belong to their owners.
- This project is **not affiliated with, endorsed by or sponsored by** Take-Two Interactive, Rockstar Games,
  Nintendo, Sony or anyone else named here.
- This repository contains **no game data, no ROM, no game code, no art or audio from any game, no encryption
  keys and no console firmware**. The builder works only with a dump you supply, on your own computer, and its
  output contains the game: keep it private.
- Use your own legally obtained copy. Piracy is not condoned, and requests for ROMs, disc images, firmware files
  or pre-built `.cia` files will be closed.
- The project's own code is released under the MIT licence ([LICENSE](LICENSE)). Third-party tools and libraries
  keep their own licences ([THIRD_PARTY.md](THIRD_PARTY.md)).
