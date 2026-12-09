# Emulator runs (Azahar)

`emurun.sh NAME STOPFRAME [KEYS] [TAPS] [SHOTS_FROM]` runs `game/port3ds/ctw-port-emu.3dsx` and collects log.txt,
trace.txt, the bug-mark pictures and (from SHOTS_FROM on) the shot_*.ppm into `logs/emu/NAME/`.

- `keys_freeaim_mark.txt`: swim up, C-stick right, then down (free aim; use `SWITCHES="emufreeaim.txt
  emufreeaimany.txt"`), then ZL+ZR, three times R (page TEST), A ("Mark a bug"), B.  Stop frame 19800.
- Keys format: see `emu_keys_load` in game/port3ds/source/rt_3ds.c.
