# Installing and removing

You need a New Nintendo 3DS family console with Luma3DS, and the `.cia` you built yourself with the builder
([BUILDER_GUIDE.md](BUILDER_GUIDE.md)). This project does not provide `.cia` files.

- [Before you start](#before-you-start)
- [Method A: FBI (on the console)](#method-a-fbi-on-the-console)
- [Method B: custom-install (from the computer)](#method-b-custom-install-from-the-computer)
- [First start](#first-start)
- [Updating to a newer build](#updating-to-a-newer-build)
- [Removing the game](#removing-the-game)
- [What is where on the SD card](#what-is-where-on-the-sd-card)

## Before you start

- **Sound firmware.** Check that `sdmc:/3ds/dspfirm.cdc` exists. If not: Rosalina menu (L + D-Pad Down +
  SELECT), "Miscellaneous options", "Dump DSP firmware". Or give your own dump to the builder with `--dsp`.
  Without it the game is silent.
- **Free space.** The installed title needs about as much room as the `.cia`: about 140 MB for the game alone,
  about 740 MB with the PSP music and 13 extra stations. Installing with FBI needs the `.cia` on the card as
  well, so twice that until the file is deleted.
- The `.cia` is larger than most homebrew; a FAT32 card handles files up to 4 GB, and the builder refuses to make
  anything larger.

## Method A: FBI (on the console)

1. Copy the `.cia` to the SD card (any folder).
2. On the console start FBI, open "SD", go to the file, choose **Install and delete CIA**.
3. The game appears in the HOME Menu as "GTA: Chinatown Wars (3DS edition)".

Simple, but slow for the large builds, because the console copies the whole file once more.

## Method B: custom-install (from the computer)

[custom-install](https://github.com/ihaveamac/custom-install) writes the title's files directly into the
`Nintendo 3DS` folder on the SD card while the card is in your computer. On the console only a short "finalize"
step remains. For a 700 MB build this is much faster than FBI. Follow that project's own instructions; in
outline:

1. **Once:** copy two files from *your own console* to the computer - `boot9.bin` and `movable.sed` (GodMode9
   can copy both to the SD card). They are specific to your console and private: never send them to anyone and
   never attach them to an issue.
2. Power the console off, put the SD card into the computer, run custom-install with the `.cia`, those two
   files and the card's location.
3. Copy `custom-install-finalize.3dsx` (it comes with custom-install) into `/3ds/` on the card if the tool has
   not done so.
4. Put the card back, start the Homebrew Launcher, run **custom-install-finalize**. The game then appears in the
   HOME Menu (reboot if it does not).

Notes from this project's own use of it (one console, a Mac):

- An existing save of the title is kept when installing over an older version (do not use the tool's option to
  overwrite saves).
- The tool writes a blank save file for a new title; the port formats it at the first start.
- On macOS, hidden `._*` files that the system leaves on FAT cards inside the `Nintendo 3DS` folder made a
  re-install fail; deleting those files fixed it.
- A title installed this way was not listed in System Settings' Data Management on the test console. It can be
  deleted with FBI ("Titles").

## First start

- The first start formats the title's save data. If that fails on your console, the port switches to a folder
  on the SD card (`sdmc:/3ds/ctw_data/`) and shows the result codes once; please report them
  ([README](../README.md#saves)).
- The loader begins filling the ROM cache from the seed heat map in the background.
- ZL+ZR opens the port menu.
- If the ROM inside the `.cia` does not match the prepared code (it cannot, when the builder made the file), the
  port stops with a plain message instead of starting.

## Updating to a newer build

Install the new `.cia` over the old one - every build has the same title id (`000400000C7A3300`). The save data
is kept. Exporting the save first (port menu, page SAVE) is cheap insurance.

## Removing the game

1. **Export your save first** if you want to keep it: port menu, SAVE, "Export save to SD". It ends up in
   `sdmc:/3ds/ctw_save/ctw.sav`. Deleting the title deletes its save data.
2. System Settings, Data Management, Nintendo 3DS, Software, select the game, Delete. Or FBI, "Titles", select
   it, "Delete title".
3. Optional: delete the folders `3ds/ctw_save`, `3ds/ctw_logs` and `3ds/ctw_data` from the SD card if they
   exist. They are not removed with the title.

## What is where on the SD card

| Place | What | Written by |
|---|---|---|
| The title's save data (inside `Nintendo 3DS/...`) | `ctw.sav`, `ctw_backup.sav`, `ctw_backup_old.sav`, `settings.txt`, `romhot.bin` | every build |
| `3ds/ctw_save/` | `ctw.sav` (and `ctw_old.sav`): exported / to be imported saves | only when you use Export / Import |
| `3ds/ctw_logs/` | `log.txt`, `trace.txt`, `log_prev.txt`, `trace_prev.txt`, `bugN_*` | test builds only |
| `3ds/ctw_data/` | save, backups, settings, heat map, `why.txt` | only if the title's save data could not be used |
| `3ds/dspfirm.cdc` | the DSP firmware (yours) | Luma3DS's dump function |
| `3ds/ctw/` | development folder (ROM, switch files, logs) | only developer builds (`.3dsx`); an installed build made by the builder never reads or writes it |
