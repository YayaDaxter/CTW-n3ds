# Features

What the port adds to, or changes about, the DS game - and for each item where it has been seen working.

Legend: **console** = seen on a real New Nintendo 3DS XL; **emulator** = only in the development emulator build;
**computer** = only on the development computer.

## Picture

| Feature | Details | Seen on |
|---|---|---|
| Native 3D rendering | The game's 3D commands are executed by a new geometry engine and drawn by the PICA200 GPU at the top screen's resolution, 24-bit colour. Textures are the DS originals, shown with sharp texels as on a DS. | console |
| Stereoscopic 3D | Two views from the same 3D frame; depth from the game's own clip-space coordinates. Follows the 3D slider. | console |
| 3D strength | Port menu: depth at the top of the slider, 1.00 to 2.00 (default 1.50). The middle of the slider is always the "comfortable" base strength. | console |
| Pop-out | Port menu: how far near objects may come out of the screen (low / mid / high; default mid). | console |
| 2D filter | Port menu, SCREEN page: pixel / soft / sharp (default sharp since v0.4.1; applies only when no saved settings exist). The 2D layers (256x192) are shown at 1.25x; nearest-neighbour (pixel) gives uneven letter strokes, soft is bilinear, sharp draws each shown layer at 2x (nearest) into a 512x512 render target and scales it down bilinearly: even strokes without the blur. Sharp needs about 3 MiB of VRAM (soft about 1 MiB), allocated only when used; if allocation fails the port falls back to pixel. No effect on the stereo 3D. | console (2026-12-10, developer test builds: all three modes tried, sharp judged the most comfortable; log: targets allocated, frame pacing unchanged, no late or dropped frames over 2.5 minutes); the sharp default: read in the code, emulator log shows the default pixel there; not run on a console with these defaults |
| Comfort logic | Scene behind the screen plane; near "intruders" (wires, poles at the camera) held at the screen surface; smooth depth changes; exact parallax for decals on walls. See [HOW_IT_WORKS](HOW_IT_WORKS.md#stereoscopic-3d). | console (the decal fix was measured in the emulator) |
| Wide screen | 3D over the full 400x240 top screen at the same scale; 2D layers centred. The game's visibility tests are widened so objects exist in the side areas. Falls back to the 4:3 box when a 2D picture covers the edges. Known: a thin black vertical line sometimes flashes near the original picture's left edge (seen while driving when a pop-up text such as "Near miss" appears). | console |
| DS fog | The DS's per-pixel fog table reproduced on the GPU. | console (not compared side by side with the original) |
| Rain | Sub-pixel rain streaks drawn as lines, in a light water colour. | console (the lines); the lighter colour: emulator |
| 2D layers | Both DS 2D engines composited in software; the top screen's layers split below / above the 3D. | console |
| Even frame pacing | Game locked to the display's refresh; every 3D frame shown for the same number of refreshes. | console |
| Free-aim crosshair | Drawn in the 3D scene with correct stereo depth; stops at walls. | console |
| HOME Menu icon and 3D banner | Built on your computer from your ROM's title art; a rotating 3D model in the HOME Menu. | console |

## Controls

| Feature | Details | Seen on |
|---|---|---|
| DS controls | Buttons one to one; bottom screen = DS touch screen. | console |
| Circle Pad | Acts as the D-Pad everywhere. | console |
| 360-degree walking | On foot the Circle Pad's real angle replaces the game's eight directions. Port menu: "Walking". | console |
| C-Stick camera | Modes off / peek / locked!sync / locked&sync (default locked&sync since v0.4.1 when no saved settings exist; before: off), own speed setting. On foot the game's own camera code places the camera (walls respected); in vehicles the view itself is turned. | console |
| Target picking | While locked on, the C-Stick selects the target in the pushed direction. | console |
| Free aim | ZR toggles a crosshair; R fires at it. Works on foot and in vehicles, including vehicle-mounted weapons. | console (on foot and in a car); vehicle-mounted weapons: not confirmed |
| Car shooting sides | L = left window, R = right window, A = handbrake. Port menu: "Car shooting". | console |
| ZL = next station | Tap ZL in a vehicle. | console |
| Port menu | ZL+ZR (or L+R+START+SELECT); pauses the game; buttons or touch. | console |

## Sound

| Feature | Details | Seen on |
|---|---|---|
| DS sound | A new driver for the game's sound commands: samples, streams, sequences, 16 mixed channels. | console (the sequence player is the least tested part) |
| PSP recordings | With a PSP image: the five stations, ambience, jingles and character themes in PSP quality. | console |
| PSP-only stations | Six additional stations from the PSP image. | console |
| Further extra stations | Stations of a fan-made GTA IV / EFLC radio mod: optional, from a mod folder supplied by the user. | console (built from the mod folder) |
| Stations in cars | A car may already be tuned to an extra station, by car type or gang. | console |
| Extra radio switch | Port menu: take the extra stations out of the cycle. | console |
| Station badges | The project's own simple badges; a grey number plate for a station without one. | badges: console; number plate: emulator |

## System

| Feature | Details | Seen on |
|---|---|---|
| Installable title | One `.cia`, starts from the HOME Menu. | console |
| Save in the title's save data | With commit after every write. | console |
| Save backups | Two generations, rotated at start, protected against bad saves. | emulator (the rotation rules); saving itself: console |
| Export / Import save | Port menu, `sdmc:/3ds/ctw_save/ctw.sav`. | console (a save exported from one installed build was imported into another and loaded; a save from a real DS cartridge, an emulator or a flashcard is not tried) |
| SD fallback for saves | `sdmc:/3ds/ctw_data/` when the save data cannot be used. | emulator (forced) |
| Starter save option | Builder option; installed only when no save exists. | console (a 100 % save was tried and loads, 2026-12-09) |
| ROM block cache and read-ahead | 8 KB blocks, up to 32 MB, loader thread. | console |
| Heat map | Learns used blocks, preloads them at start. | console |
| Seed heat map in the build | First session starts warm. | emulator |
| ROM identity check at start | Refuses a ROM that does not belong to the prepared code. | console |
| Crash and hang reporting | Exception handler with a readable stop screen; watchdog; trace file that survives a freeze (test builds). | console |
| Test builds | Logs in `sdmc:/3ds/ctw_logs/`, "Mark a bug" with pictures. | console (logs and marks); the `ctw_logs` location of installed builds: emulator |
| Clean builds | No logs, no TEST page. | console |

## The builder

| Feature | Details | Seen on |
|---|---|---|
| ROM verification and normalisation | `.nds`, `.zip`, trimmed; refusals with reasons. | computer |
| Recipe application | Byte-identical to the development build's image, checked on every development build. | computer |
| PSP image reader | ISO 9660 and CSO v1 without mounting. | computer (CSO: synthetic test only) |
| Music conversion with fixed station slots | `ffmpeg` + `dspenc`. | computer; the resulting files: console |
| `.cia` packing and self-check | `makerom`, then the result is verified against the program. | computer; the resulting title: console |
| No overwrite, automatic clean-up, disk-space estimate | | computer |
| Ready-made packages | On the Releases page: a `.zip` for Windows, a `.tar.gz` for Linux, a `.dmg` with the app `CTW Builder` for macOS (Apple Silicon only). Each holds the builder, the port's program and all helper tools. Nothing else to install on Windows and macOS (Python is inside); Linux uses the system's `python3`. No ROM, no save, no game music and no file derived from the game inside. The radio mod's stations are optional and come from a mod folder supplied by the user. | the build workflow makes and checks them on Windows, Ubuntu 22.04, Ubuntu latest and macOS (arm64); its release run for the tag v0.2.0 (first green run of this form) was fully green on 2026-12-09 (see [CI.md](CI.md)); a `.cia` made by the Windows package of v0.2.2 was installed and runs on a console; nobody has yet started a downloaded Linux package by hand |
| The builder's window | macOS: a native application window. Windows: `CTW Builder.exe`, no console; Linux: `ctw-builder.sh`. On both the window is an app window of Edge or Chrome (Linux: also Chromium or Brave), or a tab of the default browser when none is installed. Texts in Russian or English, with a RU | EN switch. | macOS window: computer (the developer's own build). Windows app window: opened by a person with the v0.2.2 package (it showed a generic icon there; the project icon is set after v0.2.2); Linux app window: not opened by a person or by CI yet. The RU | EN switch: automatic tests only, not seen in an open window |
| Builds made on macOS | The developer's own macOS build of the app. | the resulting titles: console |
| Both versions, regular or decrypted dump | Europe (`YGXP`) and USA (`YGXE`) are taken by every package, each in its encrypted or decrypted form: the first 2 KB of the game's code are replaced by the builder's own bytes (two tiny system-call wrappers, the rest zero), so nothing is decrypted and no file derived from the game is needed (see [HOW_IT_WORKS](HOW_IT_WORKS.md)). Port saves move between the USA and the European build in both directions. | console (2026-12-10: builds of both versions made by the developer's own builder were installed and played on a New Nintendo 3DS XL, a new game, more than five minutes each; 2026-12-09: saves imported both ways); real dumps tried: decrypted Europe, encrypted USA - the other two forms: unit tests only; a v0.4.1 build was installed and played on a New Nintendo 3DS XL (2026-12-10) |
| Builds made by the Windows / Linux package | Covered by the automatic checks only (unit tests, self-test of the window's server, self-check of every bundled tool, launcher start and end without a window). | Windows: the package of v0.2.2 was run by a person, and a `.cia` made by it (PSP music, two extra stations) was installed on a New Nintendo 3DS XL and runs; Linux: not run by a person, no `.cia` from it on a console |
| Command line | `ctw.py`, the same engine; optional. | computer |

## Not included

- No 60-frames-per-second 3D: the game makes 30 3D frames per second, as on the DS.
- No PSP graphics, PSP missions or PSP content other than audio.
- No microphone (its functions return a fixed value and the game never receives any sound; where the game asks
  for it, its own alternative control has to be used - not every such place has been checked), no wireless
  features.
- A few rarely used DS 2D features (sprite window, bitmap sprites, mosaic, the largest bitmap background mode) and
  the DS 3D engine's edge marking are not implemented; no place in the game where that is visible is known. For
  edge marking: the game turns it on (read in the game's code: the display control value has the edge-marking bit
  set, the renderer initialisation writes the edge colour table); the port does not draw it; the edge colours and
  the outlined polygons have not been determined; no toon-table use was found in the main ARM9 code.
- Old 3DS / 2DS consoles: not tested and not expected to be playable (the reasons are in
  [HOW_IT_WORKS](HOW_IT_WORKS.md#why-it-is-built-for-the-new-3ds)). New Nintendo 3DS (not XL) and New Nintendo
  2DS XL: expected to work, not tested.
- Other regions or revisions of the game: unsupported; the builder refuses them.
- Texture smoothing and PSP car models: unfinished experiments in the source, switched off, not built into
  `.cia` files.
