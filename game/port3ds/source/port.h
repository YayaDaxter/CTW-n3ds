/* port.h - state of the 3DS port shared by main.c and rt_3ds.c */
#ifndef PORT_H
#define PORT_H

#include <3ds.h>
#include <setjmp.h>
#include <stdio.h>

#define PORT_DIR "sdmc:/3ds/ctw"
#define PORT_SAVE_SIZE 0x80000

typedef struct PortState {
    Handle self;                 /* duplicated process handle (memory SVCs need a real handle) */
    FILE *rom, *log;
    u8 *save;
    u64 tick0, stat_tick, idle_ticks, render_ticks;
    u32 keys_held;
    u32 frames, last_swaps, gx_words, rom_reads, save_writes, vram_remaps, code_flushes, data_reads;
    u64 rom_bytes;
    jmp_buf exit_jmp;            /* back to main() from anywhere (exit combo, fatal error, CPU exception) */
    const char *stop_reason;
    char fatal_text[160];
    volatile u32 stage;          /* where the main thread is (PORT_STAGE_*), for the trace and the watchdog */
    volatile u32 sub;            /* what the game thread is inside right now (SUB_*), for the watchdog */
    volatile u32 rstage;         /* where the renderer is (the same list; it may be on its own thread) */
    volatile int thread_fault;   /* a helper thread took a CPU exception: fatal_text says where */
    volatile int in_render;      /* 1 while citro3d calls are in progress */
    volatile int paused;         /* the port menu is open, the game waits (test30): no hang, the watchdog keeps off HID */
    volatile int wd_off;         /* the stop screen reads the buttons itself from now on: the watchdog leaves (test30b) */
} PortState;

/* stages of one frame (port.stage) */
enum { ST_GAME = 0, ST_INPUT, ST_C2D_A, ST_C2D_B, ST_FRAME_BEGIN, ST_3D_COPY, ST_PLANES, ST_DRAW_TOP, ST_DRAW_TOP_R,
       ST_DRAW_BOTTOM, ST_FRAME_END, ST_IDLE, ST_INIT };

/* port.sub: system calls and waits of the game thread that could block */
enum { SUB_NONE = 0, SUB_DCACHE, SUB_ICACHE, SUB_GXWAIT, SUB_GXWAKE, SUB_ROM, SUB_RWAKE, SUB_SAVE };

extern PortState port;

/* Runtime settings (test30): changed by the ZL+ZR menu (menu.c), kept in PORT_DIR/settings.txt, read where they are
 * used on every picture / frame.  The switch files (nowide.txt, nostereo29.txt, noxradio.txt ...) still win. */
typedef struct PortSettings {
    volatile float st_max;           /* stereo: strength at the top of the 3D slider (test28 full = 1) */
    volatile float st_pop;           /* stereo: pop-out limit, per eye in half screen widths (0.032 = 6 px) */
    volatile int wide;               /* wide top screen */
    volatile int cstick_cam;         /* rotate the camera with the C-stick */
    volatile int xradio;             /* the extra radio stations (a30..) in the cycle */
    volatile int walk360;            /* test32: on foot the circle pad walks in any direction (0 = the DS's 8) */
    volatile int driveby;            /* test33: in a car A shoots out of the right window, ZR+A the left (0 = the DS's L) */
    volatile float cam_speed;        /* test35: C-stick camera (and free aim) speed, 0.1 .. 2.0; 1 = test34 */
    volatile int freeaim;            /* test35: ZR = free aim (crosshair) */
    volatile float aim_speed;        /* test38: the crosshair's speed, 0.1 .. 2.0 (1 = test38) */
    volatile int texsmooth;          /* test46: bilinear filtering of the 3D world's textures (0 = the DS's sharp texels) */
    volatile int hdcars;             /* PSP cars: the PSP car models of hdcars.bin in place of the DS ones (hdcars.c) */
    volatile int filter2d;           /* tx1: 2D text / HUD filter: 0 pixel (the DS's), 1 soft (bilinear), 2 sharp (2x nearest, then bilinear) */
    volatile int nearfade;           /* tx2 (temporary): the pop-out of objects near the camera: 0 fade (as before), 1 soft, 2 hold */
    volatile int convmode;           /* tx2 (temporary): the screen plane from the near 12 % point (0) or the 6..18 % band (1) */
    volatile int poplimit;           /* tx2 (temporary): 1 = the pop-out is capped at 11 px per eye whatever the strength */
} PortSettings;
extern PortSettings port_set;

/* Release 0.4.1: the stereo experiments of the tx test builds ("Near objects" = nearfade, "Pop-out limit" = poplimit,
 * "Screen plane" = convmode: menu items, settings.txt keys, nearfade.txt / poplimit.txt / convmode.txt) are off in a
 * release.  0: no menu rows, keys and switch files ignored, values fixed at 0 (fade / off / point = the stable builds).
 * 1: all as in tx3. */
#define PORT_ST_EXPERIMENTS 0

/* default of the "2D filter" (port_set.filter2d, 2 = sharp).  Emulator build: 0, the sharp mode's render targets take
 * VRAM that the emulator build's pacing needs (top screen breaks there, an emulator-only artefact); filter2d.txt still
 * sets it there. */
#ifdef CTW_EMU
#define PORT_DEF_FILTER2D 0
#else
#define PORT_DEF_FILTER2D 2
#endif
/* (the C-stick camera default, 3 = "locked&sync", is the literal in rt_3ds.c port_set: test_profile reads it there) */

/* Before one core publishes data that a thread on another core reads at once: drain this core's write buffer.
 * On the ARM11 MPCore a store that hits the level-1 cache is visible to the other cores immediately, a store
 * that misses it waits in the write buffer - so an index (hot, a hit) could be seen before the data it
 * announces (a 4 MB ring, mostly misses).  That is what broke the geometry ring on the console (test12: the
 * game waited for ever; test13: the geometry thread parsed stale words until it crashed); an emulator runs the
 * cores one after the other and never shows it.  (CP15 c7,c10,4 = data synchronization barrier, allowed in
 * user mode.) */
static inline void port_barrier(void)
{
    __asm__ volatile("mcr p15, 0, %0, c7, c10, 4" :: "r"(0) : "memory");
}

void port_watchdog_details(void);            /* trace lines that tell where a silent stop is */

void port_log(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
void port_stop(const char *why) __attribute__((noreturn));
/* one line appended to port_log_dir/trace.txt and closed at once, so it survives a freeze or a power-off */
void port_trace(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
#define PORT_TAIL_LINES 14
#define PORT_TAIL_WIDTH 120
extern char port_trace_tail[PORT_TAIL_LINES][PORT_TAIL_WIDTH];
extern u32 port_trace_count;
void port_flush(void *addr, u32 size);        /* GSPGPU_FlushDataCache that never passes size 0 */
void port_start_watchdog(void);
/* test45 (the user: a new player must get no logs and no bug marks): a CIA made as "clean" carries romfs:/clean.txt;
 * then nothing is written to log.txt / trace.txt, the menu has no TEST page.  sdmc:/3ds/ctw/testlog.txt turns the
 * logs and the page back on for such a build (support). */
extern int port_quiet;
int port_switch_off(const char *name);
/* test39, the full CIA: read-only data (ctw.nds, audio/) is taken from the SD card when it is there, else from the
 * CIA's romfs; port_data_dir(rel) = "sdmc:/3ds/ctw" or "romfs:" for the file PORT_DIR/rel */
const char *port_data_dir(const char *rel);
void port_audio_pick(void);                     /* sets port_audio_dir: the SD folder if it has any aNN.ctwa, else romfs */
extern char port_audio_dir[24];                 /* where audio/ is: PORT_DIR "/audio" or "romfs:/audio" */

/* ---- product mode (2026-12-05, the user: the builder's result is a self-contained product) ---------------------
 * The builder writes romfs:/product.txt into every CIA it makes; its presence = PRODUCT mode, absent = DEV mode
 * (our .3dsx and rebuild_all's dev CIAs: everything as before, sdmc:/3ds/ctw for data, switches, save, settings,
 * logs).  In PRODUCT mode nothing in sdmc:/3ds/ctw is ever read or written:
 *  - game data only from romfs (port_data_dir, port_audio_pick);
 *  - no switch files (port_switch_off is always 0: built-in defaults), no test files (port_dev_open is NULL);
 *  - save, its backups, settings.txt and the ROM heat map in the title's own save-data archive ("save:", storage.c);
 *  - logs, trace and bug marks in sdmc:/3ds/ctw_logs, and only in a test build (no romfs:/clean.txt);
 *  - the ZL+ZR menu has a SAVE page: export to / import from sdmc:/3ds/ctw_save/ctw.sav.
 * The emulator build (CTW_EMU) still reads its rig files (keys.txt, taps.txt, emu*.txt, fakehome.txt) and writes
 * its rig dumps (shots, audio.raw) in sdmc:/3ds/ctw: that build is never given to a player. */
#define PORT_LOGS_PRODUCT "sdmc:/3ds/ctw_logs"
#define PORT_XFER_DIR "sdmc:/3ds/ctw_save"
extern int port_product;
extern char port_log_dir[24];                   /* log.txt, trace.txt, bug marks: PORT_DIR or sdmc:/3ds/ctw_logs */
extern char port_save_dir[24];                  /* ctw.sav, backups, settings.txt, romhot.bin: PORT_DIR or "save:" */
FILE *port_dev_open(const char *name, const char *mode);   /* PORT_DIR/name in DEV mode; NULL in PRODUCT mode */

/* storage.c */
void port_mode_init(int romfs_ok);              /* main.c, first: product.txt, clean.txt, the folders */
int port_storage_init(void);                    /* product: mount (format on first launch) "save:"; 0 = failed */
extern int port_save_sd_first;                  /* ... and this is the first start that way (show the screen) */
extern int port_save_on_sd;                     /* product: the save archive failed, the save is in PORT_SD_FALLBACK */
extern char port_storage_why[200];              /* product: the result codes of the archive's open / format / mount */
#define PORT_SD_FALLBACK "sdmc:/3ds/ctw_data"
extern int port_storage_ok;                     /* 1 = the save can be kept (DEV: always) */
void port_save_load(void);                      /* main.c: ctw.sav into port.save + the backup rotation */
int port_store_lock(int wait_ms);               /* the archive lock (product; DEV: a no-op); wait_ms < 0: wait */
void port_store_unlock(int commit);             /* commit = the archive's changes made permanent (product) */
int port_save_write_range(u32 lo, u32 hi);      /* port.save [lo, hi) to ctw.sav (full file when new) */
extern volatile int port_save_frozen;           /* 1 after a save import: the running game's saves are dropped */
const char *port_save_import(void);             /* NULL = done (the game must stop now), else why not */
const char *port_save_export(char *msg, int n); /* NULL = done (msg says where), else why not */
void port_log_async_start(void);               /* log and trace through a writer thread (rt_3ds.c) */
void port_log_async_stop(void);
void port_vblank_setup(void);                 /* frame pacing by the display's VBlank (rt_3ds.c) */
u32 port_gx_mark(void);                        /* how far the game has written the geometry ring */
int port_gx_done(u32 mark);                    /* 1 = the geometry thread has processed everything up to mark */
int port_gx_swap_pos(u32 sw, u32 *pos);        /* ring position of 3D frame sw's SWAP_BUFFERS; 0 = not known */
void port_gx_thread_start(void);              /* geometry engine on core 3 when there is one (rt_3ds.c) */
void port_gx_thread_stop(void);
void port_icache_setup(void);                 /* choose how the instruction cache is invalidated (rt_3ds.c) */
void *port_big_alloc(u32 size);              /* malloc for multi-megabyte buffers that are never freed */

#endif
