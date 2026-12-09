# Credits

## The port

- **CTW 3DS port contributors** - the runtime, the renderer, the 2D compositor, the sound driver, the ROM
  cache, the builder and this documentation. Released under the MIT licence ([LICENSE](LICENSE)).
- Every numbered test build was played on a real New Nintendo 3DS XL by the project's first user, whose reports
  shaped most of the comfort features (stereo strength, camera modes, free aim, the port menu).
- The project was developed with the assistance of AI coding tools.

## The game

- *Grand Theft Auto: Chinatown Wars* is a game by Rockstar Games (Take-Two Interactive). All rights in the game
  belong to its owners. This project contains none of it and
  is not affiliated with or endorsed by them.

## Software this project builds on

Details, versions and licences are in [THIRD_PARTY.md](THIRD_PARTY.md).

- **devkitPro**: devkitARM, libctru, citro3d, picasso - the toolchain and libraries the 3DS program is built
  with.
- **Luma3DS** - the custom firmware the port runs under, including its exception reporting and custom system
  calls.
- **Project_CTR (makerom)** and **bannertool** - packing the `.cia`, the icon and the banner.
- **FFmpeg** - decoding the PSP version's audio in the builder.
- **custom-install** - fast installation onto the SD card.
- **FBI** - installation on the console.

## References used during development (not part of the port)

- **melonDS** - a DS emulator, used on the development computer as a reference for pictures, register traces
  and audio of the original game. No melonDS code is part of the port or the builder.
- **Azahar** - a 3DS emulator, used as a test rig for the emulator build.
- **Unicorn** and **Capstone** - CPU emulation and disassembly libraries used by the PC-side development tools.
- Public documentation of the DS and 3DS hardware and software written by the homebrew community over many
  years made this project possible.

## Thanks

To everyone who documented these machines, and to the authors of the tools above.
