# CI: `.github/workflows/build.yml`

One workflow builds the port's program, the "CTW Builder" packages for Windows and Linux, and the macOS app in a
`.dmg` (macOS: always for a release tag, opt-in for a manual run).

**Run on GitHub.** The release run for the tag `v0.2.1` was fully green on GitHub's servers on 2026-12-09: the
ELF, the tools (Windows, Linux, macOS), the packages, the macOS app and `.dmg`, the tests on Windows, Ubuntu latest
and Ubuntu 22.04, and the release; see "State of the workflow" at the end.

**No ROM and no secrets. No game data, unless the two optional repository variables are set.** The workflow never
reads a ROM, and it uses no secret (the token is the read-only one GitHub gives every run). By default the packages
hold the project's code, the port's ELF (the project's program, no game bytes), four tool programs and, on Windows
and macOS, a Python; the user's own `.nds` meets them only on the user's computer. Two optional inputs change this,
each only when its repository variable is set (Settings -> Secrets and variables -> Actions -> Variables):

- `STATIONS_PACK_SHA256`: the jobs `package` and `app-mac` download `stations-pack.tar` (seven radio stations of a
  third-party fan mod, about 69 MB, **third-party music**) from this repository's own release `stations-pack` and
  put it into the packages;
- `ROM_DELTA_SHA256`: the same jobs download `rom_delta.bin` (2,084 bytes, **derived from the game**) from this
  repository's own release `rom-delta` and put it into the packages.

Both are allowed only while the repository is private. Without the variables nothing of the kind is downloaded or
put into a package, and the guards fail the job if such a file turns up. See "The stations pack" and "The ROM delta"
below.

## When it runs

| Trigger | What happens |
|---|---|
| Actions → build → *Run workflow* (`workflow_dispatch`) | everything except the release; packages stay as artifacts for 5 days |
| pushing a tag `v*` | the same, then a **draft** release with the packages attached (published by hand) |

A newer run on the same branch or tag cancels the older one. The token is read-only (`contents: read`); only the
`release` job gets `contents: write`.

Inputs of a manual run:

- `ffmpeg` (default on) — off: skip the ffmpeg build; the packages then build the game without PSP / mod music.
- `mac` (default off) — also build the macOS arm64 app and its `.dmg` (jobs `tools-mac` and `app-mac`). macOS
  runners are billed at 10x in a private repository. The app always carries ffmpeg: with `ffmpeg` off the macOS
  jobs stop at once with a message.
- `allow_unpinned` (default off) — a trial run: a download whose SHA-256 is still `TODO` only warns and prints the
  hash it got. A tag push never has this, so a release cannot be made from unverified downloads.

## Jobs

### `elf` — the port's program, without a ROM

`ubuntu-latest`, container `devkitpro/devkitarm`. Runs in `game/port3ds`:

```sh
make ROMFS=
```

Why this needs no ROM (worked out from `game/port3ds/Makefile` and `builder/manifest.json`):

- `ctw-port.elf` is made only from `game/port3ds/source/*` and `game/engine/runtime/*` (the project's own). The Makefile has no
  `data/` or `gfx/` folder; nothing from the game is linked in.
- The two shaders (`source/*.v.pica`) are the project's sources; `make` runs picasso itself and writes `build/*_shbin.h`.
- `source/gitinfo.h` is optional (`main.c` uses `__has_include`). The developer build writes it from git
  (`tools/rebuild_all.py`, step `gitinfo`); the job writes the same three defines from `GITHUB_SHA` and the UTC
  time, with "dirty" 0.
- The ROM-made files of a developer build (`romfs/ctw_prep.bin`, `romfs/splash.bin`) go only into the `.3dsx`.
  `ROMFS=` on the command line builds the `.3dsx` without a romfs, so the folder is not needed; the job fails if a
  `romfs` folder is ever committed.
- The developer steps that do need the ROM (`rom-check`, `mkimg`, `freeze`, `recipe-apply`, `splash`, `banner`,
  the ROM tests, `cia`) are not run. The step `symbols-check` is not run either: `symbols.csv` is decoded from the
  ROM and is not in the repository; the ELF does not use it.

Artifact `elf`: `ctw-port.elf`, plus `ctw-port.3dsx` and `build/*.shbin` for the two checks the `package` job
runs (`check3dsx.py`: relocation sub-types; `checkshader.py`: every shader output written) — the container has no
guaranteed Python.

Not built: the emulator variant (`ctw-port-emu.elf`); the builder packages do not carry it.

The container tag is `latest`: devkitARM / libctru versions are whatever devkitPro ships that day (the job prints
them). The developer build and CI can therefore differ in compiler version. Pin the image by digest
(`devkitpro/devkitarm@sha256:...`) once a known-good one is found.

### `tools` — makerom, bannertool, dspenc, ffmpeg for Linux and Windows

`ubuntu-22.04` (oldest hosted glibc, so the Linux binaries run on newer systems). Windows binaries are
cross-compiled with mingw-w64 and linked `-static`; the job fails if one of them asks for a libstdc++ / libgcc /
winpthread DLL.

| Tool | How | Check in the job |
|---|---|---|
| makerom 0.19.0 | Windows (and macOS): official release zip of 3DSGuy/Project_CTR, SHA-256 verified, not rebuilt. Linux: built in the `tools` job from the same tag's source, because the release's ubuntu binary needs glibc 2.38 | starts and prints its usage |
| bannertool 1.2.0 | source archive of the tag, SHA-256 verified; every `.c` / `.cpp` under `source/` compiled directly (`-O2`), Linux with `-static-libstdc++ -static-libgcc`, Windows `-static` | the Linux binary's banner template has the SHA-256 `builder/ctwbuild/banner.py` expects |
| dspenc (the project's own) | `tools/audio/dspenc.c`, `-O2 -ffp-contract=off` | reference output for the self-test |
| ffmpeg 9.1 | release tarball, SHA-256 verified, minimal LGPL configure (below), Linux static + Windows cross; cached | no `--enable-gpl/nonfree/version3`; decoder `atrac3p` and demuxer `wav` present |

ffmpeg is configured with `--disable-everything` and only what `builder/ctwbuild/audio.py` and
`tools/audio/psp_audio.py` run:

```
ffmpeg -hide_banner -loglevel fatal -i X.AT3 -af atrim=start_sample=D[:end_sample=E],asetpts=PTS-STARTPTS
       -ac N -ar RATE -f s16le -
```

that is: protocols `file`, `pipe`; demuxers `wav` (a PSP `.AT3` is ATRAC3plus in a RIFF/WAVE file), `oma`;
decoders `atrac3p`, `atrac3`, `pcm_s16le`; encoder and muxer `pcm_s16le`; filters `atrim`, `asetpts`, `aresample`,
`aformat`, `anull`. The exact list is `FFMPEG_FLAGS` at the top of the workflow. `psp_audio.py --extra-dir` with
other formats (mp3, ogg, ...) is a developer option and will not work with this build.

The cache key contains the ffmpeg version, the pinned hash and the hash of the workflow file: any edit of the
workflow rebuilds ffmpeg once.

`dspenc.exe` gets one extra start-up file written by the job (`win_binary_stdin.c`): Windows opens stdin in text
mode, where byte 0x1A ends the input and CR LF loses a byte, and `dspenc.c` reads PCM from stdin without setting
binary mode. Once `dspenc.c` does that itself the extra file can go.

The job also makes the self-test data (3 s of synthetic stereo sound as raw PCM and as WAV, and the SHA-256 of the
Linux dspenc's output for it) and uploads the ffmpeg source tarball as artifact `sources`.

The job also compiles **`CTW Builder.exe`**, the Windows launcher (the project's own program,
`builder/launcher/ctw_builder_win.c` with its icon, version block and manifest):

```sh
x86_64-w64-mingw32-windres -I builder/launcher builder/launcher/ctw_builder_win.rc -O coff -o ctw_builder_res.o
x86_64-w64-mingw32-gcc -O2 -Wall -Wextra -municode -mwindows -static -s -o "CTW Builder.exe" \
    builder/launcher/ctw_builder_win.c ctw_builder_res.o
```

and fails unless `objdump` shows the subsystem "Windows GUI" (no console window), a resource section, and no DLL
other than `KERNEL32.dll`, `USER32.dll` and the C runtime (`msvcrt.dll` or `api-ms-win-crt-*`). The program is not
signed.

Artifacts: `tools-linux`, `tools-win` (one tar each: `bin/` with the four programs, `licenses/` with the licence
texts, `ffmpeg-BUILD.txt` and `THIRD_PARTY.txt`; `tools-win` also holds `CTW Builder.exe`), `selftest`, `sources`.

### `tools-mac` — the same for macOS arm64 (a tag, or input `mac`)

`macos-15` (arm64). makerom: the official `macos_arm64` zip. bannertool and dspenc with clang, ffmpeg natively (own
cache). Checks: bannertool's template hash; dspenc's output equals the Linux build's. The job stops in its first
step when `PYSTANDALONE_URL` is still `TODO` or the `ffmpeg` input is off, because `app-mac` could not finish.
Artifact `tools-mac`: `bin/` and `licenses/` as above.

### `package` — the Windows and Linux packages

`ubuntu-latest`. Checks the `.3dsx` relocations and the shaders, then:

```sh
python3 -I builder/ctw.py bundle stage/win/CTW-Builder --platform win --public --tools tools-in/win/bin \
    --tag <version> --launcher "tools-in/win/CTW Builder.exe"
python3 -I builder/ctw.py bundle stage/linux/CTW-Builder --platform linux --public --tools tools-in/linux/bin \
    --tag <version>
```

`<version>` is the tag, or `dev-<short commit>` for a manual run. `bundle --public` takes the tool programs
from `--tools` only (never from the project's own `tools/` folders), leaves out an ffmpeg whose configuration
line names `--enable-gpl`, `--enable-nonfree` or `--enable-version3`, never adds game-derived files or the
developer's notes, and copies `docs/BUILDER_GUIDE.md` into the package.

The layout the job checks (the top level must hold exactly these three entries):

| | Windows | Linux |
|---|---|---|
| launcher | `CTW Builder.exe` | `ctw-builder.sh` |
| text | `README.txt` (English and Russian) | `README.txt` |
| the builder | `files/` | `files/` |

`files/` holds `ctw.py`, `ctwbuild/`, `app/`, `profiles/`, `data/`, `bin/` (the four tools), `BUILDER_GUIDE.md`
and, on Windows, `CTW Builder.bat` (the fallback launcher with a console). The job then adds:

- `files/licenses/`: the tools' licence files and `THIRD_PARTY.txt`;
- Windows only: the official embeddable CPython zip (SHA-256 verified) unpacked into `files/python/`. Both
  `python.exe` and `pythonw.exe` must be there (`CTW Builder.exe` starts `pythonw.exe`), and the zip's
  `LICENSE.txt` is copied to `files/licenses/python-LICENSE.txt`; without that file the job fails;
- a guard that fails the job if a package holds a file that could be game data or a build output (`*.nds`,
  `*.sav`, `*.iso`, `*.cia`, `*.3dsx`, `*.bnr`, `*.ctwa`, `*.at3`, `*.wad`, `rom_delta.bin`, `ctw_prep*`,
  `splash.bin`, `symbols.csv`), a folder named `stations` or `mods`, or a text file with a personal path (a home
  folder or a mounted volume). `bundle.json` must say `public: true`, an empty `private`, `stations_pack` true and the slots 36-42 in
  `stations` exactly when the variable `STATIONS_PACK_SHA256` is set (otherwise false and none) and `rom_delta` true
  exactly when the variable `ROM_DELTA_SHA256` is set (then `files/data/rom_delta.bin`
  is the one exempt file, see [The ROM delta](#the-rom-delta-optional-game-derived-data)). With the stations pack switched on (see [The stations pack](#the-stations-pack-optional-third-party-music))
  exactly one folder is exempt, `files/stations`, and it is checked on its own;
- Windows: `CTW-Builder-<version>-win.zip` (written with Python's `zipfile`); Linux:
  `CTW-Builder-<version>-linux.tar.gz` (keeps the executable bits).

Artifacts `package-win`, `package-linux`, 5 days. The macOS file comes from `app-mac`.

### `test` — the packages, unpacked, on Windows and Linux

Matrix `windows-latest`, `ubuntu-latest`, `ubuntu-22.04`. Windows uses the package's own
`files/python/python.exe`; every step runs in bash (Git Bash on Windows). Steps:

1. `python -I -X utf8 -m unittest discover -s builder/tests` from the checkout (tests that need the ROM skip);
2. `python -I -X utf8 <package>/files/app/server.py --selftest`;
3. `python -I -X utf8 <package>/files/ctw.py selfcheck`;
4. the launcher, without a window (`CTW_BUILDER_NO_OPEN=1`, settings folder redirected into the job's folder
   through `APPDATA` / `XDG_CONFIG_HOME`): Windows starts `CTW Builder.exe`, Linux `sh ctw-builder.sh`. The step
   waits up to 40 s for `running.json`, posts `status` to the address it names and expects `"running": false`;
   starts the launcher a second time and expects `running.json` unchanged and the "already running" line in
   `builder.log`; posts `quit` and expects `{"ok": true}`, `running.json` gone within 20 s, the closing line in
   `builder.log`, and the process gone (Windows: `tasklist` no longer lists the recorded pid; Linux: the shell's
   `wait` returns exit code 0). The step has a 5 minute limit: a launcher that shows a message box would wait
   for a click;
5. the tools on this OS: makerom starts; bannertool's template has the expected SHA-256; dspenc's output for the
   self-test PCM (which contains 0x1A and CR LF bytes) equals the Linux build's, byte for byte; ffmpeg lists
   `atrac3p`, the builder's own command line on the self-test WAV returns exactly the trimmed samples, and a
   resample to 22050 Hz gives the expected length.

### `app-mac` — `CTW Builder.app` and its `.dmg` (a tag, or input `mac`)

`macos-15` (arm64), after `elf` and `tools-mac`. The macOS product is a native app, not a folder: a SwiftUI
window (`builder/macapp/*.swift`), the builder's engine, the four tools in `Contents/Helpers` and a Python of its
own in `Contents/Resources/python`, so nothing has to be installed.

1. The pinned Python: one release asset of `astral-sh/python-build-standalone` (a relocatable CPython,
   `aarch64-apple-darwin`, `install_only_stripped`), fetched with the same SHA-256 check as every other download
   and unpacked to `py/python`. A line with its version and URL is added to `THIRD_PARTY.txt`.
2. The build:

   ```sh
   python3 -I builder/ctw.py app stage --public --tools tools-in/mac/bin --python py/python \
       --licenses tools-in/mac/licenses --tag <version> --dmg
   ```

   `app --public` (`builder/ctwbuild/macapp.py`) compiles the window with `swiftc`, takes the tools from `--tools`
   only (each must be an arm64 program that loads system libraries only; a GPL / nonfree / version3 ffmpeg is
   refused), copies the Python tree without the parts the builder does not use, puts the licence texts into
   `Contents/Resources/licenses` (with the Python's own licence as `python-LICENSE.txt`), leaves out
   `rom_delta.bin`, the starter save and all radio-mod audio, refuses to finish when a private file or a path of
   the build computer is inside, signs every program ad-hoc, verifies the signature, runs the app's `--selftest`
   and writes `stage/CTW-Builder-<version>-mac.dmg` (the app and a link to the Applications folder).
   One exception to the path rule: the port's ELF and the Python tree may name the folders their own libraries
   were built in (devkitPro's and the Python build's), never a folder of the build computer.
3. Checks on the finished app: `codesign --verify --strict --deep`; `--selftest --require-bundled-python`, whose
   output must name `Contents/Resources/python/bin/python3` (the runner has a `python3` of its own, which must
   not be the one that ran); `CTWBuilderPublic` is true in `Info.plist`; `THIRD_PARTY.txt`, `python-LICENSE.txt`,
   `ffmpeg-COPYING.LGPLv2.1` and `ffmpeg-BUILD.txt` are in the licences folder; `ctw.py selfcheck` of the app's
   engine on the app's Python; after that no `__pycache__` in the app and the signature still verifies.
4. The same guard as for the packages (private file names, a personal path in a text file, no `stations` or
   `mods` folder), and `bundle.json` must say `public: true` with empty `private`, `stations_pack` and `stations`
   matching the variable `STATIONS_PACK_SHA256` (false and none when it is not set) and `rom_delta` matching the
   variable `ROM_DELTA_SHA256` (see [The ROM delta](#the-rom-delta-optional-game-derived-data)). With the stations pack switched on, `Contents/Resources/stations` is the one exempt
   folder, `bundle.json` must name the slots 36-42 with `stations_pack: true`, and the self-test line must say
   `embedded stations [36, 37, 38, 39, 40, 41, 42] (stations pack)`.
5. Unit tests (`builder/tests`) and `app/server.py --selftest` from the checkout, on the unpacked Python tree
   (the same build the app carries, but outside the signed app).
6. The `.dmg` is mounted read-only (`hdiutil attach -nobrowse -readonly`): it must hold exactly `CTW Builder.app`
   and `Applications`; `codesign --verify` and `--selftest --require-bundled-python` are run from the mounted
   volume.

Artifact `package-mac`: `CTW-Builder-<version>-mac.dmg`, 5 days.

The app is signed ad-hoc: no Developer ID, no notarization. A downloaded copy is quarantined by macOS, and the
user has to allow the first start in System Settings (Privacy & Security, "Open Anyway").

### `release` — only for a tag

After `package`, `test` and `app-mac` passed: `gh release create <tag> --draft` with the Windows `.zip`, the Linux
`.tar.gz`, the macOS `.dmg` (the step fails if one of the three is missing) and the ffmpeg source
tarball (the LGPL asks for the source of the ffmpeg binary the packages pass on; the packages also carry the
licence text and `ffmpeg-BUILD.txt` with the configure line). If a release for the tag exists already, the files
are replaced. The draft is published by hand.

## The stations pack (optional, third-party music)

Off by default. When the repository variable `STATIONS_PACK_SHA256` is empty or missing, nothing below happens:
the packages carry no music, as described above.

What it is: seven radio stations (slots 36-42) of a fan-made radio mod for the PSP version of the game - music
of GTA IV and EFLC radio stations, `.at3` files, about 69 MB, unchanged. **This is third-party music.** It is not
in the repository, `tools/export_public.py` refuses it (`.at3` files, a `stations` folder, any file named
`stations-pack*`), and it may be inside packages **only while the repository is private**.

How the pack is made (on the developer's computer; needs the mod folder and the private file
`builder/profiles/mod.local.json`, neither of which is in the repository):

```sh
python3 -I builder/ctw.py stations-pack /some/folder/stations-pack.tar
```

It writes a plain tar with `stations/index.json` and the seven files, reads it back, and prints its SHA-256. The
same input gives the same bytes. `python3 -I builder/ctw.py stations-pack --check FILE_OR_FOLDER` checks that a
pack is whole and well-formed: every file against the size and SHA-1 in the pack's own `index.json`, an `.AT3`
header in each, `index.json` exactly as the builder writes it, the slots 36-42 and nothing else. It does not
compare the music with the mod: the content of a release's pack is pinned only by the SHA-256 in the variable
below.

Switching it on:

1. Create a release with the tag `stations-pack` in this repository and attach the file under the exact name
   `stations-pack.tar`. The release must be published, not a draft: the workflow's token has `contents: read`,
   which does not show drafts. Marking it as a pre-release keeps it from being shown as the latest release.
2. Repository settings -> Secrets and variables -> Actions -> Variables: set `STATIONS_PACK_SHA256` to the SHA-256
   the command printed (64 lower-case hex digits).

Then the jobs `package` and `app-mac` each run `gh release download stations-pack --pattern stations-pack.tar`
(with `GH_TOKEN: github.token`; the workflow's `contents: read` is enough for a release of the same repository),
compare the SHA-256 with the variable, run `stations-pack --check` on the tar and pass `--stations-pack` to
`ctw.py bundle` / `ctw.py app`. The builder checks the pack again, copies it to `files/stations` (Windows, Linux)
or `Contents/Resources/stations` (macOS), checks the copy, and writes `"stations_pack": true` and the slots into
`bundle.json`. A wrong hash, a missing asset or a pack with one file too many or too few fails the run. The
guards accept that one folder with exactly `index.json` and the seven listed files; an `.at3` file anywhere else
still fails the job. The `test` job expects the stations in the unpacked package exactly when the variable is
set. A release made with the pack says so in its notes.

Switching it off: delete the variable `STATIONS_PACK_SHA256` (or set it to an empty value). The next run builds
without music; nothing else has to change.

**Before the repository is opened to the public**, all of this has to go, not only the variable:

- delete the variable `STATIONS_PACK_SHA256`;
- delete the release `stations-pack` and its tag;
- delete every release (drafts included) whose packages were built with the pack, and the workflow artifacts
  of such runs (artifacts expire after 5 days; a run's artifacts can also be deleted by hand);
- build the packages again and check that `files/data/bundle.json` (in the app:
  `Contents/Resources/engine/data/bundle.json`) says `"stations_pack": false`.

The pack steps (`gh release download`, the hash check, the guards with the exempt folder) have run on GitHub in the
release runs for the tags `v0.2.0` and `v0.2.1`. The pack command itself (making the tar) runs on the developer's
computer only.

## The ROM delta (optional, game-derived data)

Off by default. When the repository variable `ROM_DELTA_SHA256` is empty or missing, nothing below happens: the
packages take decrypted dumps only.

What it is: `rom_delta.bin`, 2,084 bytes - the byte-wise difference between the encrypted and the decrypted
secure area of the one supported game image (`builder/ctwbuild/rom.py`, `read_delta`). It lets the builder convert
an encrypted dump. **It is derived from the game.** It is not in the repository (`.gitignore` and
`tools/export_public.py` refuse a file of that name and a folder `delta-in`), and it may be inside packages **only
while the repository is private**.

Switching it on:

1. Create a release with the tag `rom-delta` in this repository and attach the file under the exact name
   `rom_delta.bin`. The release must be published, not a draft (the workflow's token has `contents: read`, which
   does not show drafts).
2. Repository settings -> Secrets and variables -> Actions -> Variables: set `ROM_DELTA_SHA256` to the file's
   SHA-256 (64 lower-case hex digits; `shasum -a 256 rom_delta.bin`).

Then the jobs `package` and `app-mac` each run `gh release download rom-delta --pattern rom_delta.bin` (with
`GH_TOKEN: github.token`), compare the SHA-256 with the variable and pass `--rom-delta FILE` to `ctw.py bundle` /
`ctw.py app`. The builder checks the file again (`rom.read_delta`), copies it to `files/data/rom_delta.bin`
(Windows, Linux) or `Contents/Resources/engine/data/rom_delta.bin` (macOS) and writes `"rom_delta": true` into
`bundle.json`. A wrong hash, a missing asset or a file that is not the builder's delta fails the run. The guards
accept that one file at exactly that place, byte for byte the fetched one; a `rom_delta.bin` anywhere else, or in a
package made without the option, still fails the job. `bundle.json` must say `rom_delta` true or false to match
the variable (the `package`, `test` and `app-mac` jobs check it), and the app's self-test must report
`encrypted dumps taken` exactly when the variable is set. A release made with the delta says so in its notes.

Switching it off: delete the variable `ROM_DELTA_SHA256` and the release `rom-delta`. The next run builds packages
that take decrypted dumps only.

**Before the repository is opened to the public**, delete the variable, the release `rom-delta` and its tag, every
release (drafts included) whose packages carry the delta and the workflow artifacts of such runs, build the
packages again and check that `bundle.json` says `"rom_delta": false`.

## Filling the hashes (at every version change)

Every download is compared with a SHA-256 written at the top of the workflow. A value that starts with `TODO`
fails the run at that download. Such values are not known offline and must not be guessed.

**`PYSTANDALONE_URL` and `PYSTANDALONE_SHA256`** (the macOS app's Python) were confirmed by the release run of
2026-12-09: the download and the hash matched. When either is changed, the first run shows whether the URL exists
and the hash matches. While either starts with `TODO` the macOS jobs fail in their first step, and so does a release
tag. To fill or change them:

1. Open `https://github.com/astral-sh/python-build-standalone/releases` and pick a release.
2. Take the asset named `cpython-<3.x.y>+<release date>-aarch64-apple-darwin-install_only_stripped.tar.gz`
   (Python 3.9 or newer; 3.12 matches the Windows package). Put its full download URL into `PYSTANDALONE_URL`.
3. Download it, hash it (`shasum -a 256 FILE`) and compare with the release's `SHA256SUMS` file or the `sha256:`
   digest GitHub shows next to the asset. Put the value into `PYSTANDALONE_SHA256`.
4. The archive must unpack to a folder `python` with `bin/python3` inside; the job checks that.

The other values are filled:

| Variable | File |
|---|---|
| `MAKEROM_SRC_SHA256` | `https://github.com/3DSGuy/Project_CTR/archive/refs/tags/makerom-v0.19.0.tar.gz` |
| `MAKEROM_SHA256_WIN` | `makerom-v0.19.0-win_x86_64.zip` |
| `MAKEROM_SHA256_MAC` | `makerom-v0.19.0-macos_arm64.zip` |
| `BANNERTOOL_SHA256` | `https://github.com/diasurgical/bannertool/archive/refs/tags/1.2.0.tar.gz` |
| `FFMPEG_SHA256` | `https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz` |
| `PYEMBED_SHA256` | `https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip` |

To change one of them (a new version):

1. Check that the asset name is spelled as on the release page.
2. Download the file on your own computer and hash it: `shasum -a 256 FILE` (macOS / Linux) or
   `certutil -hashfile FILE SHA256` (Windows).
3. Compare with an independent source where one exists: python.org lists the hashes of every release file on the
   release's page; ffmpeg.org signs its tarballs (`.asc` next to the file, `gpg --verify`); GitHub shows a
   `sha256:` digest next to each release asset.
4. Optionally run the workflow once with `allow_unpinned` on and the hash set to `TODO`: the download prints
   "this download: <hash>" as a warning. Use that only to **compare** with step 2, never as the source of the
   value. `allow_unpinned` excuses a `TODO` hash only: a `TODO` URL always fails.
5. Put the value into the workflow and run it again without `allow_unpinned`.

Changing a version means changing its URL, file name and hash together. For bannertool also see
`TEMPLATE_SHA256` in `builder/ctwbuild/banner.py`: another bannertool version fails that check on purpose.

## Minutes (private repository, estimate — not measured)

GitHub bills every job rounded up to a minute; Windows counts 2x, macOS 10x.

| Job | First run | Later runs (ffmpeg cached) | Billed |
|---|---|---|---|
| `elf` | 2–3 min (container pull, 10 s of compiling) | same | 1x |
| `tools` | 10–15 min (two ffmpeg builds) | 3–4 min | 1x |
| `package` | 1–2 min | same | 1x |
| `test` Linux | 1–2 min | same | 1x |
| `test` Windows | 2–3 min | same | 2x |
| `release` (tags) | 1 min | same | 1x |
| **Total** | **about 20–30 billed minutes** | **about 12–16** | |
| `tools-mac` (opt-in) | 6–10 min | 2–3 min | 10x: 60–100 / 20–30 |
| `app-mac` (opt-in) | a guess: 5–10 min (Swift build, signing, tests, the `.dmg`); one green run on 2026-12-09 | same | 10x: 50–100 |

The only measured number: compiling the ELF takes about 6 s on the developer's Mac.

## What CI cannot verify

- **ATRAC3plus decoding.** There is no ATRAC3plus encoder in ffmpeg and no sample that is not game or mod audio,
  so the workflow only checks that the decoder is compiled in and that the rest of the command line (WAV demuxer,
  trim, resample, PCM output) works. Decode one real `.AT3` from your own PSP ISO with the packaged ffmpeg before
  publishing. Whether this build decodes bit-for-bit like the ffmpeg used during development (a GPL static build,
  other compiler, other CPU) is unknown; the music is checked by ear, not by hash.
- **A real console, or an emulator.** The ELF is compiled and its relocations and shaders are checked; it is never
  started. A `.cia` is never made here (that needs the ROM).
- **A whole builder run.** ROM check, recipe, splash, banner picture, `.cia`: all need the ROM. The ROM tests in
  `builder/tests` skip. Run them at home (`tools/rebuild_all.py`) before tagging.
- **makerom doing its job.** The test only starts it. The makerom binaries are upstream's, taken as they are.
- **Any window.** The launcher test runs with `CTW_BUILDER_NO_OPEN=1`: the builder's own window in Edge / Chrome /
  Chromium (or a browser tab) is never opened, so closing the window, the page's "bye" signal and the file dialogs
  are not exercised. The macOS app's window is never shown either: `--selftest` runs the engine without it.
- **A double click.** `CTW Builder.exe` is started from a shell, not from Explorer; SmartScreen's and an
  antivirus' reaction to the unsigned program is unknown. The fallback `files\CTW Builder.bat` is not run.
- **Gatekeeper.** The app in CI is not quarantined. What a downloaded, ad-hoc signed app does on the first start
  (the "Open Anyway" step, app translocation, loading the bundled Python's libraries) needs a real download on a
  real Mac.
- **Intel Macs.** The app and its tools are arm64 only.
- **Old systems.** Linux binaries are built against glibc 2.35 (dspenc and ffmpeg are fully static, bannertool is
  not); Windows binaries are 64-bit only.

## State of the workflow

An earlier version of the workflow has run on GitHub: packages for Windows, Linux and macOS (then a folder with a
`.command` launcher) were built and passed the test jobs. What those first runs needed: version defines for the
direct bannertool compile, and building the Linux makerom from source (the release's ubuntu binary needs glibc
2.38).

**Confirmed by the release run for the tag `v0.2.0` (2026-12-09, all jobs green; the first green run of the
present shape of the workflow):** compiling `CTW Builder.exe` with mingw-w64 and its `objdump` check, the packages'
layout (`files/`, `README.txt`) in the `package` and `test` jobs, the launcher test on Windows, and the whole
`app-mac` job (the python-build-standalone tree, the LGPL arm64 ffmpeg, signing, the self-test on the app's own
Python, the `.dmg`); the tests ran on `windows-latest`, `ubuntu-latest` and `ubuntu-22.04`. The stations pack steps
(`gh release download`, the hash check, the guards with the exempt folder) ran in that release with the pack
switched on.

**Confirmed by the release run for the tag `v0.2.1` (2026-12-09, all jobs green: `elf`, `tools`, `tools-mac`,
`package`, `app-mac`, `test` on the three runners, `release`):** the first run with the ROM delta steps (download
from the release `rom-delta`, the hash check, the guards with the one exempt file, `bundle.json` and the app's
self-test with `encrypted dumps taken`). Before that run one test failed (`public/.gitignore` lacked the line
`delta-in/`); it was fixed and the run was repeated. Both macOS jobs run on `macos-15`.

What the workflow cannot show is on a console: a `.cia` made by the macOS `.dmg` of release `v0.2.1` (PSP music and
two extra stations) was installed on a New Nintendo 3DS XL and ran correctly (checked by a person, not by CI). No
`.cia` made by the Windows or Linux package has been tried by a person or on a console.

Still open:

- `actions/*@v4`: move to the current major versions if GitHub warns about them (one line each);
- the ELF carries debug information (`-g`), including build paths of the toolchain's own libraries. Whether the
  public ELF should be stripped is open (it must first be shown that makerom and the exheader check accept a
  stripped ELF).
