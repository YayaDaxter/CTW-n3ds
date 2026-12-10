# How it works

This page explains the design of the port: what runs where, what was replaced, and what the numbers are. It is
written for readers who know roughly what a CPU, a GPU and an emulator are. File names refer to this repository.

Every measurement below is marked **[console]** (measured on a real New Nintendo 3DS XL) or **[dev]** (measured
only on the development computer or in an emulator). Emulated timing says nothing about a console, so the two
are never mixed.

- [The idea in one paragraph](#the-idea-in-one-paragraph)
- [Neither a source port, nor a recompilation, nor an emulator](#neither-a-source-port-nor-a-recompilation-nor-an-emulator)
- [What did not work](#what-did-not-work)
- [Why the original code can run on the 3DS CPU](#why-the-original-code-can-run-on-the-3ds-cpu)
- [Memory layout](#memory-layout)
- [The prepared image and the recipe](#the-prepared-image-and-the-recipe)
- [Replacing the DS operating layer (HLE)](#replacing-the-ds-operating-layer-hle)
- [The small interpreter](#the-small-interpreter)
- [Code that changes itself, overlays and the instruction cache](#code-that-changes-itself-overlays-and-the-instruction-cache)
- [Virtual interrupts and time](#virtual-interrupts-and-time)
- [Threads and cores](#threads-and-cores)
- [The geometry pipeline](#the-geometry-pipeline)
- [Stereoscopic 3D](#stereoscopic-3d)
- [Wide screen](#wide-screen)
- [The 2D compositor](#the-2d-compositor)
- [Showing pictures in the game's rhythm](#showing-pictures-in-the-games-rhythm)
- [Sound](#sound)
- [ROM block cache, read-ahead and heat map](#rom-block-cache-read-ahead-and-heat-map)
- [Saves](#saves)
- [What it needs from Luma3DS](#what-it-needs-from-luma3ds)
- [Why it is built for the New 3DS](#why-it-is-built-for-the-new-3ds)
- [Numbers](#numbers)
- [How it was developed and tested](#how-it-was-developed-and-tested)

---

## The idea in one paragraph

A DS game is a block of ARM machine code for the DS's main processor (ARM9, instruction set ARMv5TE) that talks
to DS hardware and to a second processor (ARM7). The 3DS's processor (ARM11, ARMv6K) executes ARMv5TE user-mode
instructions natively. So the port loads the game's original ARM9 code into the 3DS program's own address space
**at the addresses it has on a DS** and simply calls into it. Wherever that code would reach DS hardware, the DS
operating layer or the ARM7, it is redirected - by patches made when the image is prepared - into new native
code that does the equivalent job with 3DS hardware.

## Neither a source port, nor a recompilation, nor an emulator

| | Uses game source code | Translates instructions | Executes game instructions on |
|---|---|---|---|
| Source port | yes (original or decompiled) | compiled anew | host CPU |
| Static recompilation | no | every instruction, ahead of time | host CPU (translated) |
| Emulator | no | at run time (interpreter or JIT) | emulated CPU |
| **This port** | **no** | **no** (see the one exception below) | **host CPU, the original bytes** |

- **No source.** The repository contains no decompiled game code. The port's knowledge of the game is limited to
  where certain functions are and what they are for, which is what the patch list expresses.
- **No translation.** The game's instructions are the same bytes that are on the cartridge. Nothing converts
  them to C or to another instruction set.
- **No emulation of the machine.** There is no CPU loop, no cycle counting, no emulated ARM7. DS hardware is not
  simulated at register level for the benefit of unknowing code; instead the code paths that use it are
  redirected.
- **The one exception:** a small ARM / Thumb interpreter runs the roughly two hundred game functions (195 in the
  current image) that touch DS hardware registers *inline*, in the middle of other work, where a clean
  redirection at function level is not possible. Everything else - game logic, physics, AI, scripts, the game's
  own maths - runs natively.

## What did not work

The current design is the fourth attempt. The earlier ones are worth recording:

1. **A full DS emulator ported to the 3DS.** An existing DS emulator was cross-compiled for the 3DS. It ran the
   whole game, but without a dynamic recompiler it was far too slow to be playable, and it still drew a DS
   picture in software.
2. **Static recompilation.** Translating the game's ARM9 code ahead of time into C was started and abandoned
   unfinished: it produced gigabytes of intermediate output, and the game makes it hard - it loads code overlays
   over each other at the same addresses and rewrites some of its own instructions while running.
3. **The 3DS's built-in DS mode.** A 3DS can run DS software in a compatibility mode, but that mode is a
   closed-off DS: it cannot reach the PICA200 GPU, the 3D slider or the extra controls. A stereoscopic picture is
   impossible there.
4. **A native viewer built from game data.** An early program drew the static city from the ROM's models and
   textures in stereo and even let a car drive around. It proved the stereo maths on the console, but it was a
   viewer, not the game.

What remained was to run the real game code natively and replace everything beneath it.

## Why the original code can run on the 3DS CPU

- ARMv6K executes ARMv5TE ARM and Thumb user-mode instructions unchanged.
- The game's code is ordinary user-level code except where it enters the DS's privileged world (interrupt masking
  through the status register, system control coprocessor, exception vectors). Those places are inside the DS
  SDK's functions, which are replaced.
- One measured difference **[console]**: an unaligned word load is rotated on the DS's CPU and is a plain
  unaligned load on the 3DS's. Code relying on the rotation would behave differently; none has been found to
  matter so far.
- First proof **[console]**: before anything else was written, a probe program loaded two of the game's maths
  functions at their DS addresses on a real console and called them; the results were correct, and 300,000
  calls took 19 ms.

## Memory layout

- The port is a normal 3DS program whose linker script (`game/port3ds/ds.ld`) reserves, inside the program's own
  data area, the address range the DS uses for its code cache, main memory and fast data memory. At start the
  program makes that range readable, writable and executable (`svcControlProcessMemory`).
- The DS "hardware windows" - the I/O register block, palette memory, the video memory windows and the sprite
  table - are ordinary memory pages mapped at their DS addresses. Code that writes video memory or palettes with
  plain stores therefore just works; the renderer reads that memory the way the DS's display hardware would.
- Registers with side effects (the 3D command port, DMA, the divider, interrupt control and so on) are *not*
  trapped. Functions that use them are redirected or interpreted (next sections).
- An unused part of the DS address range holds the port's trampolines and tables. The 3DS program's own code,
  heaps and GPU memory lie elsewhere in the address space and never collide with DS addresses.
- The emulator-only build links one flat block that covers all windows, because the emulator cannot map pages
  there; a console does not have the memory for that, which is why there are two builds.

## The prepared image and the recipe

The game's code is not loaded from the ROM as it is. A build step makes a **prepared image** (`ctw_prep.bin`,
about 1.5 MB) from the ROM:

1. The ARM9 code and data as they are in memory after the game's own start-up code has run.
2. **HLE entry patches**: the first 8 to 12 bytes of each replaced function become a jump to a stub that enters
   the matching native handler (47 handlers at the time of writing; `game/engine/runtime/rt_hle.def`).
3. **Constant-return patches**: functions for hardware management a 3DS does not need (cache and memory
   protection control, power management, cartridge detection, wireless, microphone...) simply return a fixed
   value.
4. **Interpreter entry patches**: functions that touch hardware registers inline jump into the interpreter. The
   original bytes under these patches are kept in a side table ("shadow granules"), so the interpreter - and
   code that reads its own literal pools - still sees the original function.
5. **A few value changes** inside game code, each guarded by a check of the original bytes: the widened
   visibility test for wide screen (below).
6. Tables: which functions are interpreted, where the stubs are, and a list of **overlay functions** to patch
   later. Overlays are pieces of code the game loads from the ROM into a shared area at run time, so they cannot
   be patched in the image; the runtime patches the listed functions when a ROM read brings their bytes into
   memory, and removes the patch when another overlay overwrites them.
7. The game checks the integrity of its own code with a checksum. The image adjusts one word so that the sum
   still balances with the patches in place.
8. A header that identifies the ROM the image was made from. At start the port compares it with the ROM it is
   about to use (game code, revision, header checksum, CRC32 of the ARM9 code) and refuses a mismatch. That
   check took 299 ms **[console]**.

**The recipe.** The prepared image is almost entirely the game's code, so it can never be published. What is
published is `builder/data/prep_recipe.json`: the prepared image with every byte that came from the game
replaced by a *reference* ("n bytes of the game image at this position", "these bytes of overlay k"). Only the
project's own bytes remain as literals: jump patches, stubs, tables, the adjusted checksum word, the header. At
the time of writing that is 356 patch sites and 280 shadow granules in a 49 KB file.

The builder applies the recipe to **your** ROM and gets the prepared image back. Three checks guard this on the
development side: the recipe applied to the ROM must equal the directly built image byte for byte (every build);
a test searches the ROM's code for any 32-byte window of the recipe's literals and must find none; and the
recipe records the SHA-256 of the image it must produce.

**Why exactly one ROM image.** Every position in the recipe, every HLE entry and every patch is a fixed address
found in the European image (game code `YGXP`, revision 0); the USA image (`YGXE`, revision 0) is accepted too, with
its own recipe (`builder/data/prep_recipe_us.json`, made the same way and free of game bytes: no 32-byte window of its
literals occurs in either dump). Other regions and revisions (for example the Japanese release) have never
been examined; their code sits at different addresses, so the builder checks the image and refuses anything else
rather than produce a build that would crash. Supporting another image is possible in
principle, but its address tables and patches would have to be made anew - that has not been done.

**The secure area is replaced, not decrypted.** The first 2 KB of a game's ARM9 code are the "secure area". On a
regular dump they are encrypted with a key that the builder does not have (and must not ship); a decrypted dump holds
the plain code there. The port does not use that code: it starts after the game's startup code, at the ARM9 entry
point `0x02000800`, and the checksum of the code image that the port checks at start (CRC32 of the ARM9 image) counts
from there on. A scan of every call, branch and jump target, every literal word and every address-building
instruction in the ARM9 code and in all 192 overlays found a reference into the first 2 KB only in twelve short
calls (eleven to one wrapper, one to another). The two wrappers are each two instructions: a software-interrupt call
(`svc 3`, wait by loop; `svc 0xB`, copy / fill) and a return. The builder writes just these two wrappers at the
addresses where that version's code calls them, fills the rest of the 2 KB with zeros, and does this for every dump
it is given, whatever stood there (encrypted bytes, decrypted bytes, anything). Hence nothing has to be decrypted, no
decryption key or helper file derived from the game is needed, and the image that the recipe is applied to is the same
for every form of the same dump. The USA ARM9 code is the European code except for a dozen branch offsets and one
word, so the same holds there with the wrappers at other addresses.

This rests on an assumption that cannot be checked without running every path of the game: that the port never runs
any other code from that area. The scan covers what can be found in the code; builds of both versions made this way
were installed and played on a New Nintendo 3DS XL (2026-12-10, a new game, more than five minutes each, without a
crash).

## Replacing the DS operating layer (HLE)

"HLE" (high-level emulation) here means: instead of running an SDK function and simulating the hardware it pokes,
replace the whole function with native code that produces the same result. Replaced groups:

- **Interrupt control and threads**: disable / enable / restore interrupts, halt until interrupt, save and load
  thread contexts, the interrupt dispatcher and the thread switch. The game keeps using the SDK's own thread
  structures; only the lowest level is new.
- **DMA set-up**, including the "immediate" transfers with which the game sends whole display lists to the 3D
  hardware.
- **ROM reads** (file system and card), which go to the block cache.
- **The save chip** ("backup" card commands), which reads and writes a memory image of the save.
- **Touch screen**, **real-time clock**, **system tick**.
- **Sound**: the game's sound library hands command lists to the ARM7; here they are handed to the port's own
  driver.
- **Cache maintenance**: the instruction-cache invalidation calls are real (see below); data-cache calls are
  constant returns.
- **Game-level hooks** for the port's additions: the radio station buttons, camera set-up and update, walking
  direction, target selection, drive-by, vehicle radio and the crosshair. These are how the C-Stick camera,
  360-degree walking, free aim and the extra stations reach into the game without changing its code elsewhere.

Buttons X and Y and the lid state, which on a DS are read by the ARM7 and passed over in shared memory, are
written into that shared memory by the port once per frame.

## The small interpreter

`game/engine/runtime/armi.c` is a user-mode ARMv5TE interpreter (ARM and Thumb). It exists for one purpose: to
run functions whose bodies read or write hardware registers with side effects - the 3D command port and status,
DMA, the divider and square-root unit, video memory control, display status, key input, interrupt registers,
timers, the inter-processor port, card control, power control.

- Every load and store the interpreter performs is checked: an address in the I/O register block goes to the
  port's register model (`rt.c`), everything else is a plain memory access. Interpreted code works on the game's
  real stack and data, so it can freely call and be called by native code.
- The functions were found by scanning the code for accesses to hardware addresses (including a
  constant-tracking scan of overlays), and by a strict mode of the development simulator that reports any
  hardware access from code that is not on the list. The lists (`iosites*.json`) are keyed by the game's function
  signatures and are therefore not in the repository; the recipe carries their result by address.
- It is slow compared with native execution, but these functions are short and few. A long interpreted burst is
  visible in the logs as its own line; in one console session the longest was 68 ms of interpreter time inside
  an 88 ms stall **[console]**.

Why not trap the hardware accesses instead? A probe showed that a user-mode exception handler does work under
Luma3DS, can resume the faulting code, and costs about 1.7 microseconds per fault **[console]**. The design
still interprets whole functions, because the lists were already complete enough and a list is deterministic;
the exception handler is used for crash reporting.

## Code that changes itself, overlays and the instruction cache

Two things write code at run time: the game loads overlays from the ROM, and one hand-written routine of the
game (the box-visibility test used for culling) is patched by the game itself for every camera. After code
changes, the CPU's instruction cache must be invalidated, which is a kernel-mode operation. Getting this right
on real hardware took four tries **[console]**:

1. The kernel's "backdoor" call ran the cache operation on the user stack; after thousands of good calls an
   interrupt arrived in that window and the program crashed.
2. Luma3DS's "invalidate range" service performed the operation on every core, and a core running another
   process faulted.
3. Luma3DS's "invalidate entire cache" service hung the game thread while the port's other threads were busy.
4. Final: the game's code only ever runs on one core, so only that core's cache is invalidated, locally, through
   Luma3DS's custom backdoor call, which runs a function in kernel mode on the kernel's own stack. If that call
   is not present, the official backdoor is used with interrupts masked for the whole operation.

To avoid emptying the cache every frame because of the self-patching culling routine, the runtime keeps a copy
of the patched bytes and only invalidates when they really change.

## Virtual interrupts and time

- The game believes it can mask interrupts. The port keeps a **virtual interrupt flag**. Interrupts (the vertical
  blank, for example) are never asynchronous: they are delivered only at safe
  points - when the game calls a replaced SDK function - by calling the game's own registered handler on the
  interrupt stack, then running the SDK-compatible thread switch. This keeps the game's own scheduler and
  background loader working without real preemption.
- **Clock.** The 3DS system tick runs at exactly four times the DS ARM9 clock, so DS time is the 3DS tick shifted
  right by two.
- **Frame boundary.** The game's frame ends at the 3DS display's vertical blank. An earlier version paced the
  game by its own timer and ran at 57.5 frames per second against a display of 59.83 Hz, which repeated a game
  frame about twice a second - a stutter the original cannot have. Locked to the display, the game runs at 59.8
  **[console]**.
- **3D rate.** The game itself produces a new 3D frame on every second vertical blank during play: 30 3D frames
  per second, as on a DS. The port keeps that rhythm; it does not interpolate or double frames.

## Threads and cores

A New 3DS has four cores. An application normally gets core 0, a share of core 1, and - with the right title
flags - cores 2 and 3.

| Thread | Core | Job |
|---|---|---|
| Game | 0 | The original ARM9 code, HLE handlers, the interpreter. All DS "threads" of the game are multiplexed here by the game's own scheduler. |
| ROM loader | 0 (above the game; it mostly waits for the card) | Read-ahead and heat-map preload for the block cache. |
| Music | 0 (mostly asleep) | Reads PSP music files a block ahead. |
| Log / save writer | 1 | Puts log lines and save data on the SD card so the game thread never waits for a card write. |
| Render | 2 | 2D compositor, texture work, drawing through citro3d. |
| Geometry | 3 | Turns the game's 3D command stream into transformed triangles. |
| Audio | 3 | The sound driver's ticks and mixing. |
| Watchdog | any | Notices a hang and writes where each thread was. |

Lessons that only a real console taught **[console]**: memory written on one core is not instantly visible to
another when the write is still in the core's write buffer, so every hand-over between threads drains it first
(a barrier instruction that is allowed in user mode); the GPU hangs on a draw whose vertex shader leaves part of
an output register unwritten; the CPU must never write GPU video memory directly. An emulator showed none of
these.

## The geometry pipeline

The DS has a fixed-function 3D "geometry engine": the game sends packed commands (matrix operations, vertices,
colours, texture and polygon attributes), partly one by one and mostly as display lists copied by DMA.

1. The game thread only **stores** the commands in a ring buffer. The game never reads results back from the
   geometry engine, so the delay is invisible to it.
2. The geometry thread (`game/engine/runtime/gxc.c`) **executes** them: the matrix stacks, vertex transforms,
   lighting and the assembly into triangles in clip space. Its output
   for each 3D frame is a vertex array in GPU-readable memory plus a table of draw states.
3. The render thread **draws** that frame with citro3d: opaque polygons first, grouped by texture and state,
   then translucent ones. The GPU reads the vertices straight from the geometry frame; per picture only an index
   list is written.
4. **Textures** are decoded from the DS formats in the game's video memory (paletted, translucent, 4x4
   compressed, direct colour) into the PICA200's tiled layout, cached, and re-checked by hash when the game may
   have changed the memory.
5. **Depth.** The depth value is computed on the CPU and handed to the vertex shader as is; forming it in the
   shader's 24-bit floats lost most of the precision at street distance.
6. **Fog.** The DS takes fog density per pixel from a 32-entry table over depth. The port puts that table into a
   small texture and looks it up with a perspective-correct coordinate that is linear in depth.
7. **Thin things.** The DS draws a rain drop that is a fraction of a pixel wide as a continuous one-pixel
   streak; a modern rasterizer would draw faint dashes. Such slivers are converted to lines.

The C geometry engine was first written as a port of a slow Python reference and verified bit-exact against it.
It was then rewritten for speed for the console's CPU, with every recorded and generated command stream compared
byte for byte against the straightforward version. On the console it went from 23 ms per 3D frame in the city to
0.42 microseconds per command word, with 1 dropped 3D frame in 299 seconds **[console]**.

Typical load after culling in one console session: 2,306 triangles on average, 8,763 at most, of a budget of
12,288 per frame **[console]**.

## Stereoscopic 3D

The top screen is drawn twice, once per eye, from the same geometry frame. (With the slider at zero the right
eye is skipped.)

- **Depth from clip-space w.** After the game's own projection, every vertex has a `w` value proportional to its
  distance from the camera. The vertex shader shifts each vertex horizontally by `eye * (w - convergence)` before
  the perspective divide, which on screen is a shift of `eye * (1 - convergence / w)`: zero at the convergence
  depth (the screen plane), approaching a fixed maximum far away, and negative - in front of the screen - for
  anything nearer.
- **Where the screen plane is.** An early version put the screen plane at the average depth. Everything above
  street level then came out of the screen, the nearer the more, and wires right under the camera were shifted
  by a large part of the screen - unfusable, and reported as a headache **[console]**. Now the whole scene lies
  *behind* the screen, as in the 3DS's own top-down games: each frame the renderer builds an area-weighted
  histogram of depth, puts the screen plane where only the nearest 12 % of the picture is closer, and scales the
  far end to a fixed shift.
- **Limits.** The shift is clamped on both sides in the shader: a maximum behind the screen and a "pop-out"
  limit in front of it. At the middle of the slider the far end is 11 pixels per eye; at the top it is that
  times the "3D strength" setting (16 pixels per eye at the default 1.5). The pop-out limit is the "Pop-out"
  setting.
- **Intruders.** A single wire or pole right at the camera can cover a quarter of the picture. Triangles much
  nearer than the median depth are treated as intruders: they barely influence the histogram, and their allowed
  pop-out fades towards zero the closer they are, so they sit at the screen surface like a window frame.
- **Smoothness.** The screen plane and the range follow the scene in limited steps per 3D frame; only a real cut
  is followed faster, eased over a few frames. Before this, the depth visibly jumped when the camera passed a
  house **[console]**.
- **Exact shift across big triangles.** The shift rule has corners (the clamps). A GPU interpolates linearly
  across a triangle, so a large wall and a small decal lying on it got different shifts and visibly
  separated at full slider **[console]**. The rule was made piecewise linear in `w`, and the geometry thread cuts triangles
  along the lines of constant `w` where the corners are; every point then gets exactly the shift of its own
  depth. Cost in the emulator test scene: about 2.3 % more triangles **[dev]**.

2D layers (HUD, text) are drawn at screen depth, in both eyes identically.

## Wide screen

The DS picture is 4:3; the 3DS top screen is 5:3 (400x240).

- The game already sends the geometry of whole objects that reach past the edge of its picture - the DS hardware
  would clip them. So the 3D viewport is simply extended to the full width **at the same scale**. Nothing is
  stretched; the city continues left and right.
- The game also decides by itself which objects to draw at all, with visibility tests against its 4:3 view. On
  the first console test objects in the new side areas were invisible until they touched the old picture
  **[console]**. The image preparation therefore changes two values in the game's camera set-up: the horizontal
  field used for the entity visibility test is multiplied by 1.25, and the side planes of the box test used for
  the static world are widened to match. Only culling changes; the projection the game draws with is untouched.
- 2D layers stay in the centred 320-pixel area. Fades, the clear colour and master brightness cover the whole
  width. Where a 2D layer covers the box edges or the game uses a smaller 3D viewport (menus, some full-screen
  pictures), the side bars return for that picture. Full-width single-colour rows of the top 2D layer (cutscene
  bars, the sniper scope's black) are continued to the screen edges.
- Cost on the console: not measurable; pictures stayed below 19.6 ms at full game speed **[console]**.

## The 2D compositor

The DS has two 2D engines (one per screen) with tiled and bitmap backgrounds, rotation and scaling, sprites,
windows, blending and brightness effects. `game/port3ds/source/compose2d.c` renders them in software from the
game's video memory and registers.

- For the top screen the layers are split into a plane **below** the 3D layer and a plane **above** it, so the
  GPU can draw: under-plane, 3D (per eye), over-plane.
- The compositor works on a snapshot of the registers, palettes and sprite table taken at the frame boundary, so
  it can run on another core while the game prepares the next frame.
- It tracks which 8x8 tiles it drew; only changed tiles are uploaded to the GPU textures.
- The DS's 256x192 planes are scaled by 1.25 to 320x240 by the GPU. Touch coordinates are scaled back. The port menu's
  "2D filter" chooses the sampling: pixel (nearest), soft (bilinear) or sharp (each shown plane is drawn at 2x with
  nearest sampling into a 512x512 render target, then scaled down bilinearly; about 3 MiB of VRAM, allocated only when
  used, fallback to pixel if that fails). Tried on a console as developer test builds (2026-12-10); not seen in the
  emulator with sharp as the default (the emulator build's default is pixel).
- Supported: text backgrounds, affine and extended backgrounds (the radar map is a rotated tile map), sprites
  including affine ones, extended palettes, windows 0 and 1, alpha blending, brightness, master brightness. Not
  yet: the sprite window, bitmap sprites, mosaic, the largest bitmap mode (and the 3D engine's edge marking is not
  implemented either).

## Showing pictures in the game's rhythm

Composing and drawing one picture took 20 to 30 ms at first **[console]** - more than one display refresh - so
it happens on the render thread, and the game never waits for it. That alone gave uneven motion: a 3D frame
appeared two refreshes after its vertical blank one time and three the next.

`game/port3ds/source/present.c` fixes the rhythm: every picture carries the number of the vertical blank its 3D
frame belongs to and is shown at that blank plus a fixed delay, chosen from recent picture times so that nearly
all pictures are ready. Five framebuffer sets per screen allow finished pictures to wait for their turn. Motion
then has exactly the game's own cadence; the price is about one refresh of latency.

## Sound

**The driver.** On a DS the ARM7 runs Nintendo's sound driver; the game only sends it command lists. The port
has no ARM7, so `game/port3ds/source/sound.c` is that driver written anew: the command interpreter, the sequence
player (the DS's synthesized music format), the instrument layer (banks, wave archives, envelopes, LFO), sixteen
channels (8-bit and 16-bit PCM, ADPCM, square waves, noise) mixed in software, and the alarms the game uses to
clock its streams. Samples, banks and sequences are read from the game's memory as the game loaded them. The
mixed output goes to the 3DS's DSP.

Streams and direct sample playback were compared against a reference recording of the original during
development. The sequence player is the least exercised part.

**PSP music.** The DS game plays its radio stations, character themes, ambience and jingles as 16 kHz mono
streams decoded into a looping buffer on one sound channel. The PSP version has the same recordings in stereo at
a higher rate. The builder converts them from your PSP disc image into a 3DS-native format (DSP-ADPCM, 32 kHz,
in independently startable blocks). At run time, when the game starts a stream that has such a file, the DS
channel is muted and the file is played by the 3DS's DSP instead, with the game's volume and panning. Radio
stations start where the game's own station clock says, so tuning in mid-song behaves as in the original.

**Extra stations.** The game knows five stations. Additional station files are inserted into the station cycle
between the fifth station and "radio off". While one plays, the game believes its fifth station is playing.
Extra stations run on a clock of their own, so each "keeps playing" while you listen to another. A car you
get into may already be tuned to an extra station, chosen by the car's type or the gang it belongs to.

## ROM block cache, read-ahead and heat map

On a DS, the game streams data from the cartridge by DMA while it keeps running. Here a ROM read is an SD-card
read on the game thread, and everything waits for it. `game/port3ds/source/romcache.c`:

- keeps the ROM in 8 KB blocks in a set-associative cache (8 ways), as large as free memory allows (steps from
  32 MB down, keeping a reserve for the game);
- on a miss reads all missing blocks of the request in one card request;
- has a loader thread that reads ahead: a few blocks after a miss, and continuously ahead of anything that reads
  forward steadily (several streams at once - city data here, the radio there). Its requests are kept small,
  because the card serves one request at a time and a game read must not queue behind a long one;
- keeps a **heat map**: one byte per block, raised for blocks used in a session and slowly lowered for unused
  ones. At start the loader preloads the hottest blocks (up to 85 % of the cache) in the background, only while
  the game is not reading. The file with all sound streams is excluded.

Measured:

- A card request costs about 8 ms for 8 KB and 9 to 25 ms for 32 KB **[console]**, which is why blocks are 8 KB.
- Before the heat map and stream read-ahead: 1,148 blocks missed in 190 s of fast driving, up to 30 in one
  second, each an 8 ms stop **[console]**.
- With them, in a session that loaded a heat map from the previous run (2,132 hot blocks, 1,642 preloaded in
  12 s): 2.95 s of ROM read time in 299 s of play, against 5.0 s in 185 s before; no game stall over 100 ms
  **[console]**. (Different play sessions, so this is an indication, not a controlled comparison.)
- A model of a 160-second drive, laid out like the real data: 596 missed blocks with the old cache, 405 in a
  first session with the new one, 29 in later sessions with the heat map **[dev]**.

Every build carries a seed heat map recorded on a console (4,211 hot blocks), so a new installation starts
warm. The seed inside a build has only been exercised in the emulator **[dev]**.

Related: all SD *writes* (logs, saves, the heat map itself) were moved off the game thread. A single log write
took 10 to 50 ms and at worst hundreds of milliseconds **[console]**; writing log lines directly from the game
thread was the cause of an early regular stutter.

## Saves

The game writes its save through the DS SDK's card "backup" commands. The port serves them from a 512 KB memory
image; the writer thread stores changed ranges in `ctw.sav`. In an installed title the file lives in the
title's own save-data archive; every writer there works under one lock and commits the archive after each
write, so a power-off cannot leave it half-written.

One subtlety cost a corrupted save during testing **[console]**: the game's asynchronous save job expects the
"write finished" callback to arrive *after* its request call has returned, as on real hardware where it takes
milliseconds. Delivering it immediately made the game's save state machine wait for ever. Completions are now
delivered at a later point, in a later frame.

## What it needs from Luma3DS

- **Installing and starting an unsigned title.** The `.cia` is not signed or encrypted.
- **Exception reporting to user code.** The port installs a user-mode exception handler so that a crash becomes
  a readable stop screen and a log entry instead of a system error. Luma3DS delivers CPU exceptions to it.
- **The custom backdoor system call** for the local instruction-cache invalidation described above. The port
  detects whether it is available and otherwise falls back to the official backdoor call.
- **The DSP firmware dump** (Rosalina menu) if your SD card does not already have `dspfirm.cdc`.

The title's access descriptor asks only for official system calls; listing Luma3DS's own call numbers there made
the HOME Menu refuse to start the title **[console]**, and Luma3DS serves its custom calls without that
permission.

The exact minimum Luma3DS version has not been determined: development used one console, and its Luma3DS
version was not recorded.

## Why it is built for the New 3DS

The port was developed for and tested on a New Nintendo 3DS XL only. It is built around that hardware:

- **Memory.** The title uses the New 3DS's 124 MB application memory mode: the program image, which reaches up
  to the end of the DS memory range, is about 39 MB by itself; on top come up to 32 MB of ROM cache, the geometry
  frames and the GPU buffers.
- **CPU.** It runs with the 804 MHz clock and the L2 cache enabled.
- **Cores.** Rendering and geometry run on cores 2 and 3. On one core, composing a picture alone slowed the game
  to 40-50 % speed in early builds **[console]**.
- **Controls.** ZL, ZR and the C-Stick are part of the control scheme and of how the port menu opens.

**New Nintendo 3DS (not XL) and New Nintendo 2DS XL** are the same hardware class: expected to work, not
tested.

**Old 3DS / 2DS: not tested, and not expected to be playable.** An old 3DS has a 268 MHz CPU, one core
available to applications (plus a limited share of a second) and 64 MB of application memory. The code does
fall back to a single thread and a smaller ROM cache when cores or memory are missing, so it may start - but
nobody has tried it. ZL and ZR do not exist there (the port menu also opens with L + R + START + SELECT), and
neither does the C-Stick camera. Reports are welcome.

## Numbers

| What | Value | Where |
|---|---|---|
| Game speed during play | 59.7-59.8 game frames per second (display: 59.83 Hz) | **[console]**, several sessions |
| 3D frames produced by the game | every second refresh (30 per second) | by design of the game |
| Longest sessions without a stop | 36, 40 and 43 minutes | **[console]** |
| Picture time with wide screen | at most 19.6 ms in one test session | **[console]** |
| Geometry engine | 0.42 microseconds per command word | **[console]** |
| Triangles per 3D frame after culling | mean 2,306, max 8,763 (budget 12,288) | **[console]** |
| Start-up ROM check | 299 ms | **[console]** |
| SD read, 8 KB / 32 KB | about 8 ms / 9-25 ms | **[console]** |
| Logging cost | 59.7 frames per second average with logs on; about 350 KB per 11 minutes | **[console]** |
| Native call of a game maths function | 300,000 calls in 19 ms | **[console]** |
| User-mode exception round trip | about 1.7 microseconds | **[console]** |
| Driving model: missed blocks, old cache / first session / with heat map | 596 / 405 / 29 | **[dev]** |
| Stereo triangle cuts | +2.3 % triangles in the test scene | **[dev]** (emulator) |
| Builder, game only | about 6 s, `.cia` 137,360,320 bytes | **[dev]** (Apple Silicon Mac) |
| Builder, PSP image + 13 extra stations | about 64 s, `.cia` about 738 MB, about 1.5 GB needed while building | **[dev]** (Apple Silicon Mac) |

## How it was developed and tested

- **A PC simulator** ran the original game code under a CPU emulation library with the same runtime, long before
  anything ran on a console. It is slow but can check every hardware access.
- **A 3DS emulator as a test rig** (Azahar) runs a special build with scripted input. It is not proof: it
  forgave CPU writes to GPU memory, reads of address zero, incomplete shader outputs and cross-core ordering
  bugs that all failed on hardware.
- **A DS emulator as a reference** (melonDS) produced pictures, register traces and audio of the original for
  comparison. It is used on the development computer only; none of it is part of the port.
- **The console.** Every numbered test build was run on a real New Nintendo 3DS XL, with logs sent back. The
  watchdog, the trace file that survives a freeze and the "Mark a bug" feature exist because of that loop.

This project was developed with the assistance of AI coding tools.
