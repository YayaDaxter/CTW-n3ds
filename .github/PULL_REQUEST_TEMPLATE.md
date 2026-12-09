## What this changes

<!-- One or two sentences. -->

## Why

<!-- The problem it solves, or the issue number. -->

## How it was tested

Say plainly where each result comes from - a real console and an emulator are not the same thing.

- [ ] Real New Nintendo 3DS / New 3DS XL (model, Luma3DS version, build tag):
- [ ] Emulator build only (which emulator and version):
- [ ] Builder / host-side tests only (OS, Python version, which tests):
- [ ] Not tested (explain):

## Checklist

- [ ] No game data anywhere in this pull request: no ROM, no bytes of game code or data, no prepared image, no
      audio, no pictures or recordings of the game, no saves.
- [ ] No keys or firmware (`boot9.bin`, `movable.sed`, `dspfirm.cdc`), no `.cia` / `.3dsx` / `.elf` files.
- [ ] No personal data: no user names, e-mail addresses or absolute paths of a home folder in code, comments,
      logs or test data.
- [ ] If the recipe (`builder/data/prep_recipe.json`) changed: the no-ROM-content test passes with my own ROM.
- [ ] If a claim in the documentation changed: it says whether it was seen on a console or only in an emulator.
- [ ] The existing code and comment style is kept.
- [ ] I have the right to contribute this code and agree to release it under the project's MIT licence.
