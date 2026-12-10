# Builder guide

The builder turns **your own** game dump into one installable `.cia`. It runs entirely on your computer and never
contacts the network. It comes ready-made for Windows and Linux (an archive each) and for macOS (an app in a
`.dmg`), and already contains everything it needs, including the port's program: no devkitARM, no downloads,
no command line.
Everything the builder writes contains the game and is private.

- [What goes in, what comes out](#what-goes-in-what-comes-out)
- [Getting and starting the builder](#getting-and-starting-the-builder)
- [Using the window](#using-the-window)
- [How far the packages are tested](#how-far-the-packages-are-tested)
- [What is inside a package](#what-is-inside-a-package)
- [The ROM: accepted forms and refusals](#the-rom-accepted-forms-and-refusals)
- [Commands (optional)](#commands-optional)
- [Music and radio stations](#music-and-radio-stations)
- [Options in detail](#options-in-detail)
- [Output names, disk space, clean-up](#output-names-disk-space-clean-up)
- [What the steps do](#what-the-steps-do)
- [The macOS app](#the-macos-app)
- [Troubleshooting](#troubleshooting)

## What goes in, what comes out

| Input | Required | Purpose |
|---|---|---|
| Your own DS game dump: Europe (`YGXP`) or USA (`YGXE`), revision 0, as `.nds` or inside a `.zip`; the regular encrypted form or a decrypted one | yes | The game. Nothing has to be decrypted first. |
| PSP disc image `.iso` / `.cso` (USA, `ULUS10490`) | no | PSP-quality music and ambience for the game's own streams, plus six PSP-only radio stations (added, see [Music and radio stations](#music-and-radio-stations)). |
| A folder of extra-station `.at3` files (a radio mod) | no | Further radio stations (see below). Optional; never part of this repository or of a package. |
| `dspfirm.cdc` | no | Your console's DSP firmware, packed into the `.cia` for consoles whose SD card lacks it. |

Output: one self-contained `CTW-port-....cia` and a short text note with the same name (the note is always in
both languages in one file: English first, then Russian). The `.cia` carries the
port's program, the prepared game code, your ROM, the converted music, the seed heat map, a HOME Menu icon and
banner made from the game's own title art, and small marker files that tell the port it is an installed
product (and whether it is a clean player build).

## Getting and starting the builder

The files are attached to the repository's **Releases** page; take the latest release. A release has three
builder files (what has been tried is under [How far the packages are tested](#how-far-the-packages-are-tested)):

| System | File | How to start it | What it needs |
|---|---|---|---|
| Windows 10 / 11, 64-bit | `CTW-Builder-<version>-win.zip` | Unpack the whole archive, then double-click `CTW Builder.exe`. | Nothing to install: the package carries its own Python. |
| Linux, x86_64, glibc 2.35 or newer (for example Ubuntu 22.04 and later) | `CTW-Builder-<version>-linux.tar.gz` | Unpack, then run `sh ctw-builder.sh` in that folder (or in the file manager: right click on `ctw-builder.sh`, "Run as a program"; a plain double click often opens the file as text). | The system's `python3`, version 3.9 or newer (present on common distributions). File dialogs use `zenity` or `kdialog` when one is installed; otherwise paste the path into the field. |
| macOS 12 or newer, Apple Silicon only | `CTW-Builder-<version>-mac.dmg` | Open the `.dmg`, drag `CTW Builder` onto the `Applications` folder shown beside it, then open it from Applications. | Nothing to install: the app carries its own Python. |

### Windows

- `CTW Builder.exe` opens the builder in a window of its own; there is no console window. The window is an app
  window of Microsoft Edge or Google Chrome. When neither is installed, the builder opens as a tab of the
  default browser.
- `CTW Builder.exe` is not signed. Windows SmartScreen may show "Windows protected your PC" (unknown
  publisher): press **More info**, then **Run anyway**.
- If an antivirus blocks `CTW Builder.exe`, start `files\CTW Builder.bat`: it starts the same builder, with a
  console window. Closing that console window ends the builder at once, without the clean-up of a running
  build.
- Started a second time, the launcher brings up the window of the builder that is already running.

### Linux

- `ctw-builder.sh` opens the builder in a window of its own when Chrome, Chromium, Edge or Brave is installed;
  otherwise as a tab of the default browser.
- There is no bundled Python on Linux: `python3` 3.9 or newer has to be installed.

### macOS

- `CTW Builder.app` is an application with its own window: no web browser, no Terminal, nothing to install.
  Apple Silicon only; there is no build for Intel Macs. More in [The macOS app](#the-macos-app).
- The app is not notarised by Apple, so macOS blocks the first start of the downloaded app. Once:
  1. Double-click `CTW Builder` in Applications. macOS says it could not verify the app; press **Done**.
  2. Open **System Settings -> Privacy & Security**, scroll down to **Security** and press **Open Anyway** next
     to the line about CTW Builder; confirm with **Open Anyway** and the password or Touch ID.
  3. That is the way on macOS 15 and later. On macOS 12 to 14: right click the app, **Open**, then **Open**.
- This prompt cannot be removed without a paid Apple developer signature, which the project does not have.
- macOS may ask whether CTW Builder may read the folder your files are in (Downloads, Documents, an external
  disk): allow it. The question can come back after an update of the app.

## Using the window

1. choose your DS game dump (`.nds`, or a `.zip` with one `.nds`; Europe or USA, encrypted or decrypted);
2. optional: choose the PSP `.iso` / `.cso`, a radio mod folder, your `dspfirm.cdc`, and tick which extra
   stations to build;
3. choose the kind of build (a normal one or a test version) and the output folder;
4. press the build button.

The result is one `.cia` plus a short text note, which always holds both languages (English first, then
Russian). The window's texts and the builder's messages are Russian or English: the window starts in the system's language (Russian on a Russian system, English on any
other), and the RU | EN switch at its top right changes it; the choice is remembered. The "starter save"
checkbox is shown only when you have put your own save file into the builder's data folder (see
[Options in detail](#options-in-detail)).

Where the radio mod folder is asked for: in the Windows and Linux window in its own section "3. Radio mod
folder" ("3. Папка радио-мода"); in the macOS app inside the section "3. Radio stations" ("3. Радиостанции"),
under the heading "Stations of the GTA IV radio mod" ("Станции радио-мода GTA IV"). Both windows show a link
to the mod's page there. What the PSP image and the mod folder give is explained under
[Music and radio stations](#music-and-radio-stations).

Ending the builder: close its window. On Windows and Linux the builder then ends a few seconds later, and a
build that is running is stopped (its temporary files are removed). To stop a build and keep the window, use
the stop button.

## How far the packages are tested

- The packages are made by the repository's GitHub Actions workflow. The port's program inside them is compiled
  there too, not on the developer's machine.
- The form described in this guide - `CTW Builder.exe` and the folder `files` on Windows and Linux, the app
  in a `.dmg` on macOS - is new. The release run for the tag `v0.2.0` (2026-12-09) was the first fully green run
  of this form on GitHub's servers (the port's program, the tools, the Windows and Linux packages, the macOS app and
  `.dmg`, the tests on Windows, Ubuntu latest and Ubuntu 22.04, the release; see [CI.md](CI.md)). By a person: a
  `.cia` made by the Windows package of v0.2.2 (PSP music and two extra stations) was installed on a New
  Nintendo 3DS XL and runs correctly. Nobody has yet started a downloaded Linux package by hand.
- What the workflow checks by itself on Windows, Ubuntu 22.04 and Ubuntu latest: the builder's unit tests, the
  self-test of the window's local server, a self-check that runs every bundled tool, and a launcher test (the
  launcher is started without a window, the builder has to answer, a second start has to find the running
  builder, and the builder has to end when told).
- What it is written to check on macOS (arm64): the app is built and signed, its self-test has to run on the Python inside
  the app, the builder's self-check runs every bundled tool, and the signature and the self-test are checked
  once more from the mounted `.dmg`.
- Not covered by any automatic check: the window itself (the Edge / Chrome app window, the macOS window), a
  double click, the SmartScreen, antivirus and macOS first-start prompts, closing the window during a real
  build, and a complete build with a real ROM.
- A complete build with a real ROM, installed and run on a console, has been done with the developer's own macOS
  build of the app and with the Windows package of v0.2.2; no `.cia` made by a Linux package has been tried on a console.
  Builds of both versions (Europe and USA) made by the developer's own builder with the secure-area replacement
  described in [The ROM](#the-rom-accepted-forms-and-refusals) were installed and played on a New Nintendo 3DS XL
  (2026-12-10, a new game, more than five minutes each). A v0.4.1 build was installed and played on a New
  Nintendo 3DS XL (2026-12-10).

## What is inside a package

Windows and Linux: the package folder holds the launcher, `README.txt` (English and Russian) and the folder
`files` with everything else.

| Part | Where in the package folder | Notes |
|---|---|---|
| The launcher | `CTW Builder.exe` (Windows), `ctw-builder.sh` (Linux) | Starts the window. The Windows program is this project's own; its source is in `builder/launcher/`. |
| The fallback launcher (Windows) | `files\CTW Builder.bat` | The same builder with a console window. |
| The builder | `files/ctw.py`, `files/ctwbuild/`, `files/app/` | Python, standard library only. `ctw.py` is the command line, `app/` the window. |
| Python (Windows package only) | `files/python/` | Linux uses the system's `python3`. |
| The port's program `ctw-port.elf` | `files/data/` | This project's program without game data, compiled by CI. |
| `makerom`, `bannertool` | `files/bin/` | Third-party; see [THIRD_PARTY.md](../THIRD_PARTY.md). |
| `ffmpeg` | `files/bin/` | An LGPL build; only used for music (it decodes the `.at3` files). |
| `dspenc` | `files/bin/` | This project's encoder; only used for music. |
| The recipe, the title description, station badges, the seed heat map, the audio profile | `files/data/`, `files/profiles/` | `prep_recipe.json`, `ctw.rsf`, `icons/`, `romhot_seed.bin`, `profiles/default.json`. No game data. |
| Licence texts of the tools and of Python | `files/licenses/` | |
| This guide | `files/BUILDER_GUIDE.md` | |

The macOS app holds the same parts inside `CTW Builder.app`; see [The macOS app](#the-macos-app).

The builder keeps its settings outside the package: `%APPDATA%\CTW Builder\` on Windows, `~/.config/ctw-builder/`
(or `$XDG_CONFIG_HOME/ctw-builder/`) on Linux. With `CTW Builder.exe` there is no console, so the builder's own
messages go to the file `builder.log` in that folder - attach it when reporting that the window did not open.
The file can contain folder paths of your computer (with your user name) and the address of the builder's
local page: look through it and replace the paths before posting it.

A package holds no ROM, no save and no music of the game, and no file derived from the game. The package carries both prep recipes
(`prep_recipe.json` for Europe, `prep_recipe_us.json` for USA): the project's own files, with references to the
game image instead of its bytes. In a checkout of the repository the same
builder lives in `builder/` and looks for the port's program and the tools in the places
[BUILDING.md](../BUILDING.md) names. If a required file is missing the builder says which one and where it
expected it.

## The ROM: accepted forms and refusals

The port supports two images, both revision 0 and 134,217,728 bytes, and every package takes both:

- **Europe**, game code `YGXP`: decrypted secure area (SHA-1 `17f1d2cea0646efddf93ef3fbe470122347ab0b1`) or the usual
  encrypted form (SHA-1 beginning `7e57079e`);
- **USA**, game code `YGXE`: the usual encrypted form (SHA-1 beginning `e8bf0e3f`) or a decrypted one.

Accepted as input:

- either image as a `.nds` file;
- a `.zip` that contains exactly one `.nds`;
- a trimmed dump (cut after the used area; the builder pads it with `0xFF` again before hashing);
- a dump whose unused header tail still carries cartridge test data (the builder clears the tail);
- a dump with an encrypted or a decrypted secure area - nothing has to be decrypted.

About the secure area: the first 2 KB of the game's ARM9 code are stored encrypted on the cartridge and in most
dumps. The port does not use them, except for two tiny system-call wrappers that the builder writes itself; it
replaces those 2 KB with its own bytes whatever the dump holds there, and then compares the SHA-1 of the whole
image with the expected one. So no key, no decryption and no helper file derived from the game are needed (see
[HOW_IT_WORKS.md](HOW_IT_WORKS.md)). The window of a package says which dumps it takes (all of the above). With a
real file only two combinations have been tried: the decrypted European dump and the encrypted USA dump; the
encrypted European and the decrypted USA form are covered by unit tests with stand-in bytes. If a dump of the right
cartridge is refused, please open an issue with the SHA-1 the builder printed - never with the file.

Refused, each with its own message: a file that is not a DS ROM; another game; this game from another region
(Japan) or another revision; a dump whose header checksum is wrong; a cut-off dump; a file longer than the
original; and the right version whose content differs from the original cartridge (translated, patched,
trained or damaged).

Why only these images: the port does not contain the game; it runs the game's own code, and every place
where the port hooks into that code or patches it is a fixed address found in these images. Other regions and
revisions (for example the Japanese release) have never been examined; their code sits at different addresses, so
the builder refuses them rather than produce a build that would crash. Supporting another image is possible in
principle, but its address tables and patches would have to be made anew - that has not been done.

## Commands (optional)

The command line is the advanced route; the window does the same work. The `-I` keeps Python from importing
anything from the current folder. Where `ctw.py` is:

- **Windows and Linux packages:** in the folder `files`; the commands below are run from that folder. On
  Windows use the package's own Python, `python\python.exe -I -X utf8`, in place of `python3 -I`.
- **macOS app:** the same engine is inside the app. Use the app's own Python and add `-B`, so that Python
  writes nothing into the signed app:
  `"/Applications/CTW Builder.app/Contents/Resources/python/bin/python3" -I -B "/Applications/CTW Builder.app/Contents/Resources/engine/ctw.py" ...`
  in place of `python3 -I ctw.py ...`. The release workflow is written to run the builder's self-check this way (the
  release run of 2026-12-09 did this on GitHub's server); no person has tried the commands like this by hand.
- **A checkout of the repository:** the file is `builder/ctw.py`.

Check a ROM (and optionally write it in the form the port uses):

```
python3 -I ctw.py rom path/to/game.nds
python3 -I ctw.py rom path/to/game.nds path/to/normalised.nds
```

List the extra stations the builder knows and which of them your sources provide:

```
python3 -I ctw.py stations --iso path/to/psp.iso --mod path/to/station-folder
```

Build:

```
python3 -I ctw.py build --nds FILE --out FOLDER
        [--iso FILE] [--mod FOLDER] [--stations 30,31,...] [--dsp FILE]
        [--test] [--starter-save] [--tag TAG] [--keep-work] [--jobs N] [--lang ru|en]
```

Exit code 0 means success; 1 means a check failed and the message says which.

## Music and radio stations

No music of the game is in the builder or in any package: it comes from your own files. Music is added in
three levels:

1. **ROM only.** No music files in the build; the DS game's own streams play through the port's sound driver.
   Five stations. `.cia` about 131 MB.
2. **Plus the PSP image.** Two separate things happen:
   - The sound of the game's own five stations, the city ambience, the jingles and the character themes is
     taken from the PSP recordings (better quality; about 158 MB). This is always done when a PSP image is
     given; it is not a choice. A few of the game's streams have no PSP counterpart and stay DS.
   - The six stations that exist only in the PSP version are offered as extra stations `a30`-`a35` (slots
     30-35, about 33 MB each). Each ticked one is **added** after the game's five in the station list; they
     never replace the game's stations. Unticked ones are simply not built.
3. **Plus a radio mod folder** (`--mod FOLDER`): further extra stations converted from `.at3` files you supply,
   in slots 36-46; in the station list they follow the PSP stations. The builder does **not** take arbitrary
   files: it looks in the folder (or in a folder `Audio` inside it) for the file names in the table below and
   gives each one the station name, badge and slot the profile (`builder/profiles/default.json`) fixes for it,
   whatever the file contains. Other `.at3` files in the folder are ignored. The names follow one particular
   third-party radio mod for the PSP version, which carries radio stations of GTA IV. That mod and its music
   are **not part of this repository**. The mod folder is optional and comes from you: point the builder at your
   own folder of the mod ([the mod's page](https://libertycity.net/files/gta-chinatown-wars/226884-radiostations-from-gta-4-eflc.html)).
   A PSP image is not required for these.

   | Slot | File name | Station name shown | Built |
   |---|---|---|---|
   | 36 | `RADIO1.at3` | MASSIVE B | by default |
   | 37 | `RADIO2.at3` | EBM | by default |
   | 38 | `RADIO3.at3` | VLADIVOSTOK FM | by default |
   | 39 | `RADIO4.at3` | IF99 | by default |
   | 40 | `RADIO5.at3` | THE JOURNEY | by default |
   | 41 | `DFA.at3` | THE CLASSICS | by default |
   | 42 | `TOTH.at3` | JNR | by default |
   | 43 | `ANVIL.at3` | RADIO BROKER | only when named in `--stations` |
   | 44 | `CHINESE.at3` | VICE CITY FM | only when named in `--stations` |
   | 45 | `KHALIL.at3` | K109 THE STUDIO | only when named in `--stations` |
   | 46 | `TORTOISE.at3` | LIBERTY ROCK RADIO | only when named in `--stations` |

   The last four are very long (2.4 to 5.4 hours each) and are therefore off unless chosen. Both windows show a
   link to the mod's page next to these stations.

   Upper and lower case in the file names do not matter. `ctw.py stations --mod FOLDER` shows which of them
   were found. The files are decoded with `ffmpeg` and stored at 22,050 Hz mono.

Rules:

- **Slots are fixed.** A station always has the same number, name, badge and car assignment, whichever subset
  you choose. At most 20 extra stations (slots 30-49) can exist.
- Without `--stations`, every tested station whose source you gave is included. `--stations ""` builds none.
- A station without its own badge gets a grey number plate.
- The PSP image is read directly (ISO 9660 and CSO version 1), without mounting. It is accepted when it is a
  PSP game image and every audio file the builder needs has the size it has on the USA disc; so a translated
  image with unchanged audio passes, while another game or an image with replaced audio is refused. A real
  `.cso` was never tried, only a synthetic one in the tests.
- Conversion: `ffmpeg` decodes each file, `dspenc` encodes it to the 3DS's native DSP-ADPCM in blocks that can
  be started independently.

## Options in detail

The window offers the same choices as fields and checkboxes; the names below are the command-line ones.

| Option | Meaning |
|---|---|
| `--nds FILE` | Your game dump. |
| `--out FOLDER` | Where the result goes. Created if needed. |
| `--iso FILE` | PSP disc image (`.iso` or `.cso`). |
| `--mod FOLDER` | Folder with the extra-station `.at3` files named in the table above (or its parent, when they are in a folder `Audio`). |
| `--stations LIST` | Comma-separated slot numbers of the extra stations wanted. |
| `--dsp FILE` | Your `dspfirm.cdc`. Must be a real DSP firmware (the builder checks its signature bytes; an all-zero placeholder is refused). |
| `--test` | A test build: logs in `sdmc:/3ds/ctw_logs/`, the TEST page with "Mark a bug", "test build" in the long title. Without it the build is a clean player build that writes no logs. |
| `--starter-save` | Puts `data/seed_save_100.sav` from the builder's folder (`files/data/` in the Windows and Linux packages, `builder/data/` in a checkout; the macOS app is signed and is not meant to be changed) into the `.cia`; the game installs it at the first start only when the title has no save yet. The file is not in this repository or in the packages; supply your own valid save there. The builder checks size, game id, checksum and that a slot is used, and stops if the file is missing or wrong. |
| `--tag TAG` | Label in the file name and the test title. Letters, digits, `.`, `-`, `_`. |
| `--keep-work` | Keep the `work/` folder (romfs, converted music) instead of deleting it. |
| `--jobs N` | Parallel music conversions. |
| `--lang ru` / `--lang en` | Language of the builder's messages. Without it: Russian. The note beside the `.cia` holds both languages whatever this says. |

## Output names, disk space, clean-up

- Name: `CTW-port-TAG[-psp][-stN][-save][-test].cia` - `-psp` with a PSP image, `-stN` with N extra stations,
  `-save` with a starter save, `-test` for a test build.
- **A build never overwrites or deletes an earlier result.** A taken name gets ` (2)`, ` (3)`, ...
- Sizes: game only about 131 MB; PSP image and 13 stations about 704 MB, and about 1.5 GB of free space is
  needed while building. The builder computes the need beforehand and stops if the disk is too small. A build
  that would exceed 4 GB is refused (the file has to fit a FAT32 SD card).
- After a build - successful, failed or cancelled - the output folder holds only results: the `work/` folder
  is removed (unless `--keep-work`), and after a failure also the half-made `.cia`.
- Time on the development Mac: about 6 s for the game only, about 64 s with the PSP image and 13 stations.

## What the steps do

1. **ROM**: load, normalise to the supported form if possible, verify.
2. **Recipe**: apply `prep_recipe.json` to the ROM's code, producing the prepared image (`ctw_prep.bin`). The
   result's SHA-256 must equal the one recorded in the recipe.
3. **Art**: extract the game's title picture from your ROM for the icon and the HOME Menu banner (a small 3D
   model made by this project, textured with that picture; a flat banner if that fails).
4. **Music** (if sources were given): extract, decode, encode, add badges and the station list.
5. **romfs**: prepared image, ROM, music, seed heat map, marker files, optional firmware and starter save.
6. **`.cia`**: `bannertool` makes the icon data, `makerom` packs the title with `builder/data/ctw.rsf`.
7. **Check**: the finished `.cia` is opened again and verified against the program it was built from - memory
   layout, New 3DS memory mode and CPU speed, system-call list, services, save-data size, title id, content
   hashes. A `.cia` that fails this check is not delivered.

The title id of every build is `000400000C7A3300`, so a new build installs over the previous one.

## The macOS app

The macOS file of a release is a `.dmg` with `CTW Builder.app` and a link to the Applications folder. The app
is a native window (Apple Silicon, macOS 12 or newer) around the same Python engine as the other packages: file
pickers, station checkboxes, a disk-space estimate, progress, a stop button. How to start it for the first time
is under [Getting and starting the builder](#macos).

| Part | Where in `CTW Builder.app/Contents` | Notes |
|---|---|---|
| The window | `MacOS/` | This project's program; its source is in `builder/macapp/`. |
| The builder | `Resources/engine/` | The same `ctw.py`, `ctwbuild/`, `profiles/`, `data/` as in the other packages. |
| Python | `Resources/python/` | A relocatable CPython; the app does not use the system's `python3`. |
| `makerom`, `bannertool`, `ffmpeg`, `dspenc` | `Helpers/` | As in the other packages; `ffmpeg` is the LGPL build. |
| Licence texts of the tools and of Python | `Resources/licenses/` | |

- The app holds no ROM, no save, no music of the game and no file derived from the game. The radio mod folder
  (optional) is asked for in the section "3. Radio stations" ("3. Радиостанции").
- Like the other release packages it takes the Europe and the USA dump, each in its encrypted or decrypted form.
- The app is signed ad hoc (without an Apple developer identity) and is not notarised; that is why macOS asks
  at the first start.
- The window's texts are Russian or English, with the RU | EN switch at the top right. macOS's own menu items
  and dialogs follow the system's language, not the switch.

For developers: `python3 -I builder/ctw.py app OUTFOLDER --public --tools DIR --python DIR [--licenses DIR]
[--dmg]` builds this app on macOS (it needs the Swift compiler from Apple's command-line tools). `--tools` is a
folder with arm64 builds of the four helper programs, `--python` an unpacked relocatable CPython. The command
refuses a GPL `ffmpeg`, tools that load non-system libraries, and any private file; the release workflow calls
it in its `app-mac` job (see [CI.md](CI.md)). Without `--public` the command builds a private variant from
fixed places on the developer's machine; that variant is not distributed.

## Troubleshooting

| Message / symptom | Meaning |
|---|---|
| Wrong region or revision | Only Europe `YGXP` revision 0 and USA `YGXE` revision 0 are supported; see [The ROM](#the-rom-accepted-forms-and-refusals) for the reason. |
| "content differs from the original cartridge" | The dump is patched, translated or damaged. Use a clean dump. |
| The window does not open, or closes at once | Windows / Linux: unpack the whole archive first and start the launcher from the unpacked folder. Linux: `python3` 3.9 or newer must be installed. Windows: try `files\CTW Builder.bat`, which shows the builder's messages in a console; with `CTW Builder.exe` they are in `builder.log` (see [What is inside a package](#what-is-inside-a-package)); the file can contain folder paths with your user name - replace them before posting it. |
| Windows: "Windows protected your PC" | SmartScreen, because `CTW Builder.exe` is not signed: **More info**, then **Run anyway**. |
| macOS: the app "could not be verified" / will not open | Expected at the first start of the downloaded app: see [macOS](#macos) (System Settings -> Privacy & Security -> **Open Anyway**). |
| The builder opened as a browser tab, not as a window | No Edge or Chrome (Linux: Chrome, Chromium, Edge or Brave) was found or it could not be started. The tab works the same way. |
| A tool is missing | The package is incomplete: unpack the whole archive again (macOS: copy the app from the `.dmg` again). In a checkout of the repository, put `makerom` / `bannertool` / `ffmpeg` / `dspenc` where [BUILDING.md](../BUILDING.md) says. |
| PSP image refused | Not the supported disc, or its audio files were replaced. |
| Not enough space | Choose another output folder; with all music about 1.5 GB are needed temporarily. |
| The finished `.cia` "did not pass the check" | Please report it with the builder's full output. |
