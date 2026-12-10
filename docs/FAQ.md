# FAQ

## General

**Is this an emulator?**
No. The game's original machine code runs directly on the 3DS's CPU; nothing emulates a DS processor. See
[HOW_IT_WORKS](HOW_IT_WORKS.md).

**Is it a decompilation or a source port?**
No. No game source code - original or decompiled - is used or included.

**Is it a static recompilation?**
No. The game's instructions are not translated; they are executed as they are.

**Where do I get the game?**
From your own cartridge. This project does not provide ROMs, disc images, firmware files or pre-built `.cia`
files, and will not tell you where to download them. Issues asking for them are closed.

**Can I share the `.cia` I built?**
No. It contains the game's code and data (and, if you used them, the PSP audio and your DSP firmware).

**Does the repository contain any game data?**
No. The "recipe" that prepares the game's code contains only this project's own bytes and positions; an
automated test checks that no 32-byte run of it occurs in the game's code. The HOME Menu icon and banner are
made on your computer from your ROM.

**Was AI used?**
Yes, the project was developed with the assistance of AI coding tools.

## Compatibility

**Which consoles?**
It was developed for and tested on a New Nintendo 3DS XL only. No other console has been tried. A New Nintendo
3DS (not XL) and a New Nintendo 2DS XL are the same hardware class and are expected to work, but were not
tested.

**Does it run on an old 3DS / 2DS?**
Not tested, and not expected to be playable. The port is built around the New 3DS hardware: it spreads the game,
the renderer, the geometry and the sound over the New 3DS's CPU cores at its 804 MHz clock with the L2 cache,
and asks for the New 3DS's 124 MB application memory. An old 3DS has a 268 MHz CPU, one core available to
applications (plus a limited share of a second) and 64 MB. The code does fall back to a single thread and a
smaller ROM cache when cores or memory are missing, so it may start - but nobody has tried it. ZL and ZR, the
buttons that open the port menu, do not exist on an old 3DS (L + R + START + SELECT opens it too), and the
C-Stick camera is missing there as well. Reports are welcome.

**Which firmware?**
Luma3DS custom firmware is required. The minimum version has not been determined.

**Which ROM?**
Two images, both revision 0 and 134,217,728 bytes: Europe, game code `YGXP`, and USA, game code `YGXE`. Each is
taken in its usual encrypted form (the first 2 KB of the game's code, the "secure area", encrypted: SHA-1 beginning
`7e57079e` for Europe, `e8bf0e3f` for USA) and in a decrypted form (Europe: SHA-1
`17f1d2cea0646efddf93ef3fbe470122347ab0b1`); nothing has to be decrypted. The packages contain no game data and no
file derived from the game. The builder checks the file and refuses any other region or revision.

**Do I have to decrypt my dump? Why is that not needed?**
No. The first 2 KB of the game's ARM9 code (the "secure area"; encrypted on a regular dump) are not used by the
port, except for two tiny system-call wrappers (a few bytes each). The builder writes those two wrappers itself
over that area and ignores whatever stands there in the dump, so the encrypted and the decrypted form give the
same result and no file derived from the game is needed. A scan of the game's code and overlays found no other
reference into that area, and the builds of both versions that were played on a console rest on it (see below);
code of that area that the scan could not see would be a gap, but none has shown up. Of the four combinations of
version and form only the decrypted European dump and the encrypted USA dump have been tried with a real file.

**My dump has a different SHA-1.**
Most likely it has an encrypted secure area (the common form; SHA-1 beginning `7e57079e` for Europe, `e8bf0e3f`
for USA), is trimmed, or carries data in the unused header tail. The builder handles all three itself. A dump that
is changed elsewhere (a translation, a cheat, a damaged file) is refused. See
[BUILDER_GUIDE](BUILDER_GUIDE.md#the-rom-accepted-forms-and-refusals).

**Why only those images? Will other regions or revisions be supported?**
The port does not contain the game; it runs the game's own code, and every place where the port hooks into that
code or patches it is a fixed address found in these images. Other regions and revisions (for example the Japanese
release) have never been examined; their code sits at different addresses, so the builder refuses them rather
than produce a build that would crash. Supporting another image is possible in principle, but its address
tables and patches would have to be made anew. That has not been done.

**How sure is the support of both versions?**
It rests on the assumption described above (the port runs no other code from the first 2 KB of the game's code) and
on the scan behind it. Builds of both versions made by the developer's own builder were installed and played on a
New Nintendo 3DS XL on 2026-12-10 (a new game, more than five minutes each); earlier a USA build was played there
too (2026-12-09), and port saves exported from it import into the European build and the other way round (both
tried on the console). A v0.4.1 build was installed and played on a New Nintendo 3DS XL (2026-12-10).

**Does it run in Citra / Azahar or other emulators?**
Not as a way to play. A separate emulator build exists for development; the console build deliberately relies on
things emulators do not provide. Emulator problems are not accepted as bug reports.

**Does the PSP version work as the game input?**
No. Only the DS game runs. The PSP disc image is an optional *audio* source.

## Performance and picture

**Is it 60 fps?**
The game's logic runs at the display's rate (about 59.8 Hz). The game draws a new 3D frame every second refresh
- 30 per second - exactly as on a DS, and the port keeps that. On the test console, sessions averaged 59.7-59.8
logic frames per second.

**Why does it look better than on a DS if the textures are the same?**
The 3D is rasterized at the 3DS's resolution with 24-bit colour instead of 256x192 with the DS's colour depth,
and the top screen can show a wider view.

**It stutters while driving through a new part of the city.**
The game streams the city from the ROM file on the SD card. The port caches and pre-loads what you used before;
areas you have never been to are read on demand. It gets better as the heat map learns. A slow SD card makes it
worse.

**The 3D is too strong / too weak.**
Use the 3D slider first; then "3D strength" and "Pop-out" on the port menu's SCREEN page.

**A thin black vertical line flashes in wide screen.**
Known. With wide screen on, a thin black line (about one or a few pixels wide) sometimes appears for a moment
near the place where the left edge of the original (non-wide) picture would be; it was seen on a console while
driving, when a pop-up text such as "Near miss" appears. "Wide screen: off" (port menu, page SCREEN) returns
the DS's 4:3 view; whether the line can appear then has not been checked.

**Black bars come back in some screens.**
By design: when a 2D picture covers the edges of the 4:3 area or the game uses a smaller 3D viewport, the wide
view is switched off for that picture.

## Sound

**No sound at all.**
`sdmc:/3ds/dspfirm.cdc` is missing. Dump it with Luma3DS's Rosalina menu (L + D-Pad Down + SELECT,
"Miscellaneous options", "Dump DSP firmware") or give your own dump to the builder (the `dspfirm.cdc` field of
its window), which packs it into the `.cia`.

**What does the PSP image add?**
The same radio stations, ambience, jingles and themes as stereo recordings of higher quality, and six stations
the DS version does not have.

**Are the extra radio stations included?**
No audio of the game is included: the six PSP stations come from your PSP image. Further stations are those
of a fan-made radio mod for the PSP version (stations of GTA IV and EFLC;
[the mod's page](https://libertycity.net/files/gta-chinatown-wars/226884-radiostations-from-gta-4-eflc.html)), built
from its `.at3` files. The mod is not in this repository; the stations are optional and come from a mod folder
you supply.

**How do I switch the extra stations off?**
Port menu, page CAR, "Extra radio: off".

## Saves

**Where is my save?**
Inside the title's own save data, like a normal 3DS game. Not in a folder on the SD card.

**How do I back it up or move it?**
Port menu, page SAVE, "Export save to SD" writes `sdmc:/3ds/ctw_save/ctw.sav`. "Import save from SD" reads the
same file, then the game stops and must be started again. (Both were used on a console: a save exported from one installed build
was imported into another and loaded.) Every row of the port menu is described in the
[README](../README.md#the-port-menu-zlzr).

**I deleted the game and my save is gone.**
Deleting a title deletes its save data. Export first next time. Installing a new build *over* the old one keeps
the save.

**Can I use a save from a DS emulator or a flashcard?**
The file is the game's own DS save image (512 KB) and Import checks its size, game id and checksum. Whether a
particular emulator's or flashcard's save file has exactly that layout has not been tested.

**What is the "starter save" option in the builder?**
A way to put a ready-made save into your own build for testing. (A build with such a save, 100 %, was installed on
a console and the save loads.) The save file is not part of this repository or
of the packages; the option appears only when you put your own save file into the builder's data folder
([BUILDER_GUIDE](BUILDER_GUIDE.md#options-in-detail)).

**The game showed a screen with result codes at start.**
The title's save data could not be opened or formatted, and the port is keeping the save in
`sdmc:/3ds/ctw_data/` instead. Please report the codes (also in `why.txt` there).

## Installing

**FBI or custom-install?**
Either. FBI is simpler; custom-install is much faster for the large builds but needs two private files from
your console. See [INSTALL](INSTALL.md).

**What is the title id?**
`000400000C7A3300`.

**The game is not listed in System Settings' Data Management.**
Seen with a custom-install installation on the test console. Delete it with FBI ("Titles").

## Builder

**Where do I get the builder?**
From the latest release on the repository's Releases page: a `.zip` for Windows (unpack it, start
`CTW Builder.exe`), a `.tar.gz` for Linux (unpack it, run `sh ctw-builder.sh`) and a `.dmg` with the app
`CTW Builder` for macOS (Apple Silicon only). Choose your files, press build. See
[BUILDER_GUIDE](BUILDER_GUIDE.md#getting-and-starting-the-builder).

**macOS says the app cannot be verified. Windows says it protected the PC.**
Both are expected at the first start: the macOS app is not notarised by Apple and the Windows program is not
signed. macOS 15 and later: double-click the app, press Done, then System Settings -> Privacy & Security ->
"Open Anyway" (macOS 12 to 14: right click the app, Open). Windows: "More info", then "Run anyway". The macOS
prompt cannot be removed without a paid Apple developer signature, which the project does not have. Details:
[BUILDER_GUIDE](BUILDER_GUIDE.md#getting-and-starting-the-builder).

**Do I need Python, devkitPro or other tools to build my `.cia`?**
No. Every package contains the port's program, `makerom`, `bannertool`, `ffmpeg` and `dspenc`. The Windows
package and the macOS app carry their own Python; the Linux package uses the system's `python3` (3.9 or newer).
devkitARM is only needed to build the port's program from source ([BUILDING.md](../BUILDING.md)), which is for
developers.

**Does the builder upload anything?**
No. It never contacts the network. On macOS the builder is an application with its own window. On Windows and
Linux its window is shown by Edge or Chrome (Linux: Chrome, Chromium, Edge or Brave) as an app window, or as a
tab of the default browser when none of them is installed; in both cases the page is served by the builder on
your own computer.

**Where is the radio music? Why does the builder ask for a mod folder?**
No music of the game is in the builder: it comes from your own DS dump and PSP image. The stations of the
fan-made GTA IV / EFLC radio mod are optional and come from a mod folder you supply. The window shows a link to
the mod's page.

**What does the PSP image change?**
With a PSP image the sound of the game's own five stations, the ambience, the jingles and the character themes
is always taken from the PSP recordings (better quality). The six PSP-only stations (`a30`-`a35`) are added
after the game's five when they are ticked; they never replace them. Mod stations follow. See
[BUILDER_GUIDE](BUILDER_GUIDE.md#music-and-radio-stations).

**Is an "encrypted" dump refused?**
No: since v0.4.0 both the encrypted and the decrypted form of the Europe and USA dumps are taken by every package
(v0.2.x took only a decrypted European dump); see [BUILDER_GUIDE](BUILDER_GUIDE.md#the-rom-accepted-forms-and-refusals).

**Which systems does the builder run on? How well is that tested?**
Windows 10 / 11 (64-bit), Linux (x86_64, glibc 2.35 or newer, for example Ubuntu 22.04 and later) and macOS 12
or newer (Apple Silicon only). The packages are made by the repository's GitHub Actions workflow, which is
written to check them by itself; the release run for the tag `v0.2.0` (the first fully green run of this form) was fully green on 2026-12-09
(see [CI.md](CI.md)). What it checks - on Windows, Ubuntu 22.04 and Ubuntu latest: the builder's unit tests, the self-test of the
window's local server, a self-check that runs every bundled tool, and a test that starts the launcher without
a window and ends the builder again. On macOS (arm64): the app is built and signed, its self-test runs on the
Python inside the app, and both are checked again from the mounted `.dmg`. The package form with
`CTW Builder.exe`, the folder `files` and the macOS `.dmg` is new. By a person: a `.cia` made by the Windows package of v0.2.2 (PSP music and two extra stations) was installed
on a New Nintendo 3DS XL and runs correctly. A v0.4.1 build was installed and played on the same console
(2026-12-10). Nobody has started a downloaded Linux package by hand yet, and the Linux window itself, the
first-start prompts of Windows and macOS and a complete build with a real ROM are not covered by any automatic
check.

**Is there a command line?**
Yes, as the advanced route: `ctw.py` (in the folder `files` of the Windows and Linux packages). See
[BUILDER_GUIDE](BUILDER_GUIDE.md#commands-optional).

**Which languages does the builder speak?**
Russian and English: the window's texts and the builder's messages; the note beside the `.cia` always holds both
(English first, then Russian). The window
starts in the system's language (Russian on a Russian system, English on any other) and has a RU | EN switch at
its top right; on the command line `--lang en` gives English (Russian without it). The switch is new: it is
covered by automatic tests only and has not been seen in an open window yet. The `README.txt` in the Windows
and Linux packages is in both languages; this documentation is English, with a short Russian README.

## Problems

**The game froze / crashed. What should I send?**
Build a test version (the checkbox in the builder's window, or `--test`), reproduce the problem, use "Mark a
bug" if you can still open the menu, then attach `log.txt` and `trace.txt` from `sdmc:/3ds/ctw_logs/` to a
crash report. Copy them before starting the game twice more. Never attach a ROM, a `.cia`, a save from someone else, `boot9.bin` or `movable.sed`.

**A mission cannot be completed.**
Please report it with the mission's name and a test build's logs. Only a small part of the story has been
played on the port so far.

**The microphone does nothing.**
It is not implemented: the game's microphone functions are replaced by ones that return a fixed value and record
nothing, so the game never receives any sound from it. Where the game asks for the microphone, its own
alternative control (an on-screen element or a button) has to be used; not every such place has been checked.
