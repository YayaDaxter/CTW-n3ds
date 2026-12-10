/* rt_3ds.c - the platform layer (pal_*) of the runtime on the New 3DS.
 *
 * First milestone (PLAN.md step 6): run the original game on the ARM11 without a picture.  Frames are paced by
 * real time, input comes from HID, the ROM is read from the SD card, saves go to a file, GX words are fed to the
 * geometry engine (gxc.c) and counted.  The bottom screen shows live statistics; everything is also logged to
 * sdmc:/3ds/ctw/log.txt. */
#include <3ds.h>
#include <setjmp.h>
#include <stdarg.h>
#include <dirent.h>
#include <strings.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <math.h>
#include "rt.h"
#include "gxc.h"
#include "port.h"
#include "render.h"
#include "sound.h"
#include "music.h"
#include "romcache.h"
#include "present.h"
#include "menu.h"
#include "hdcars.h"

/* ---- state shared with main.c ------------------------------------------------------------------------------- */
PortState port;
PortSettings port_set = {1.5f, 0.032f, 1, 3, 1, 1, 0, 1.f, 1, 1.f, 0, 0, PORT_DEF_FILTER2D, 0, 0, 0};    /* 0.4.1: C-stick camera locked&sync, 2D filter sharp (emulator build: pixel), 3D strength 1.5, pop-out mid */    /* 2026-12-05: smoothing and PSP cars off (backlog) */    /* test34: car sides off (the user: A = the game's auto drive-by) */    /* defaults; menu.c / settings.txt change them */

/* ---- log and trace without stopping the game ------------------------------------------------------------------
 * Until test19 every log line was written to the SD card at once (fflush) and every trace line opened, appended and
 * closed trace.txt - on the GAME thread.  An SD write takes 10-50 ms on the console: two log lines every second and
 * a trace line per frame during fades = the regular hitches the user saw (console test19: speed 56.6 with the game
 * idle 90 % and no ROM reads at all; test16 with one line a second 59.1, test18 with two 57.5).  The lines now go to
 * memory rings; a writer thread of low priority puts them on the card a few times a second.  Before it starts and
 * after it stops (start-up, the stop screen) writing is direct, as before. */
/* test28: the rings grow from 64 to 256 KB each once the game runs (frame 600, on the writer thread: by then the
 * ROM cache has taken its memory - it sizes itself by what is free at start-up, and 512 KB less could cost it a
 * 2 MB step), because the writer now writes every 30 s instead of every 5 s.  If the memory is not there they
 * stay at 64 KB (a ring half full forces a round, nothing is lost before it is full). */
#define WR_RING_SMALL 0x10000u
#define WR_RING_BIG 0x100000u                  /* test32: 1 MB (256 KB if that is not there): see wr_main */
#define WR_RING_MID 0x40000u
#define WR_CHUNK 0x2000u                        /* one card request of the writer at most (test28) */
typedef struct WRing { char *buf; u32 size, w, r; } WRing;     /* size: a power of two */
static char ring_log_mem[WR_RING_SMALL], ring_trace_mem[WR_RING_SMALL];
static WRing ring_log = {ring_log_mem, WR_RING_SMALL, 0, 0}, ring_trace = {ring_trace_mem, WR_RING_SMALL, 0, 0};
static LightLock wr_lock;
static LightEvent wr_go;
static Thread wr_thread;
static volatile int wr_on, wr_quit;
static FILE *trace_f;
static const char *port_trace_path(void)
{
    static char p[40];
    if (!p[0])
        snprintf(p, sizeof p, "%s/trace.txt", port_log_dir);
    return p;
}
static u32 wr_lost, wr_bytes, wr_max_ms10;
/* The writer thread is inside a card request (an fopen / fwrite / fflush of log, trace or save) and how many it
 * has started: the game thread notes whether one of its ROM reads started behind it (pal_rom_read), the stall
 * lines say whether one was going on (pal_idle). */
static volatile int wr_card;
static volatile u32 wr_card_n;
static u32 wr_rounds, wr_forced;               /* log rounds; of them forced (no quiet moment for 60 s, ring half full) */
static int wr_old;                             /* logoften.txt: the writer of test27 (every 5 s, at once, 4 KB pieces) */
static int wr_30s;                             /* log30s.txt: the rounds of test28..31 (every 30 s in a quiet moment) */
static int log_full;                           /* fulllog.txt: the statistics block every second (pal_present) */
static int stall_on;                           /* the stall lines of pal_idle (off: nostall.txt) */
/* Game ROM reads that reached the card (misses, waits for the loader, direct reads): counted by the game thread,
 * looked at by the writer to find a quiet moment. */
static volatile u32 game_card_reads;
extern volatile int port_game_reading;         /* (below) the game thread is inside a ROM read */
/* A round is due now, without waiting for a quiet moment (the watchdog's hang report: the game may hang inside a
 * ROM read, then there is never a quiet moment, and the report must be on the card before the user switches off). */
static volatile int wr_urgent;
static void port_stats_flush(const char *why); /* (statistics, below) the window still open, to log.txt */

static void ring_put(WRing *g, const char *t, u32 n)
{
    LightLock_Lock(&wr_lock);
    u32 size = g->size;
    if (size - (g->w - g->r) < n) {
        wr_lost += n;
    } else {
        for (u32 i = 0; i < n; i++)
            g->buf[(g->w + i) & (size - 1)] = t[i];
        g->w += n;
    }
    u32 fill = g->w - g->r;
    LightLock_Unlock(&wr_lock);
    if (fill > size / 2)
        LightEvent_Signal(&wr_go);
}

static u32 ring_take(WRing *g, char *out, u32 max)
{
    LightLock_Lock(&wr_lock);
    u32 n = g->w - g->r;
    if (n > max)
        n = max;
    for (u32 i = 0; i < n; i++)
        out[i] = g->buf[(g->r + i) & (g->size - 1)];
    g->r += n;
    LightLock_Unlock(&wr_lock);
    return n;
}

/* a ring more than half full: the next round is due at once */
static int ring_half_full(void)
{
    LightLock_Lock(&wr_lock);
    int half = ring_log.w - ring_log.r > ring_log.size / 2 || ring_trace.w - ring_trace.r > ring_trace.size / 2;
    LightLock_Unlock(&wr_lock);
    return half;
}

/* test32: a ring more than 3/4 full (the only round while the game runs, see wr_main) / anything in the rings */
static int ring_fill_over(u32 num, u32 den)
{
    LightLock_Lock(&wr_lock);
    int over = (ring_log.w - ring_log.r) * den > ring_log.size * num ||
               (ring_trace.w - ring_trace.r) * den > ring_trace.size * num;
    LightLock_Unlock(&wr_lock);
    return over;
}

/* writer thread: the bigger rings (see WR_RING_BIG); what is in the small ones moves over */
static void ring_grow(void)
{
    u32 size = WR_RING_BIG;
    char *a = malloc(size), *b = a ? malloc(size) : NULL;
    if (!b) {
        free(a);
        size = WR_RING_MID;
        a = malloc(size);
        b = a ? malloc(size) : NULL;
    }
    if (!b) {
        free(a);
        port_trace("log writer: no memory for bigger rings, they stay at 64 KB\n");
        return;
    }
    WRing *g[2] = {&ring_log, &ring_trace};
    char *nb[2] = {a, b};
    LightLock_Lock(&wr_lock);
    for (int k = 0; k < 2; k++) {
        u32 n = g[k]->w - g[k]->r;
        for (u32 i = 0; i < n; i++)
            nb[k][i] = g[k]->buf[(g[k]->r + i) & (g[k]->size - 1)];
        g[k]->buf = nb[k];                     /* (the static 64 KB rings stay unused) */
        g[k]->size = size;
        g[k]->r = 0;
        g[k]->w = n;
    }
    LightLock_Unlock(&wr_lock);
    port_trace("log writer: rings of %lu KB\n", (u32)(size >> 10));
}

static inline void card_in(void)
{
    wr_card_n++;
    wr_card = 1;
    port_barrier();
}

static inline void card_out(void)
{
    port_barrier();
    wr_card = 0;
}

/* The game thread is reading the ROM: wait for it, 100 ms at most (it may be a long one, or the flag a stale
 * view of the other core: then write anyway). */
static void wait_game_read(void)
{
    for (int i = 0; i < 100 && port_game_reading; i++)
        svcSleepThread(1000000);
}

/* One round: everything in the rings to the card.  careful (test28) = pieces of at most 8 KB, each its own
 * card request (written and flushed), and before each one the game is let finish a ROM read it is inside:
 * console test27 had rounds of 300-650 ms, and a game read that missed meanwhile waited for the whole round.
 * Not careful = the round of test27 (4 KB pieces, one flush per file at the end).  wait = 0: no waiting for the
 * game (start-up rounds wait once before, as in test27; the watchdog's round must not wait at all). */
static void wr_drain_mode(int careful, int wait)
{
    static char chunk[WR_CHUNK];
    u32 piece = careful ? WR_CHUNK : 4096u, n;
    int any = 0;
    u64 t0 = svcGetSystemTick();
    while ((n = ring_take(&ring_log, chunk, piece)) != 0) {
        if (wait && !wr_quit)
            wait_game_read();
        card_in();
        if (port.log) {
            fwrite(chunk, 1, n, port.log);
            if (careful)
                fflush(port.log);
        }
        card_out();
        wr_bytes += n;
        any |= 1;
    }
    while ((n = ring_take(&ring_trace, chunk, piece)) != 0) {
        if (wait && !wr_quit)
            wait_game_read();
        card_in();
        if (!trace_f)
            trace_f = fopen(port_trace_path(), "a");
        if (trace_f) {
            fwrite(chunk, 1, n, trace_f);
            if (careful)
                fflush(trace_f);
        }
        card_out();
        wr_bytes += n;
        any |= 2;
    }
    card_in();
    if ((any & 1) && port.log)
        fflush(port.log);
    if ((any & 2) && trace_f)
        fflush(trace_f);
    card_out();
    u32 ms10 = (u32)((svcGetSystemTick() - t0) * 10000ull / SYSCLOCK_ARM11);
    if (any && ms10 > wr_max_ms10)
        wr_max_ms10 = ms10;
}

static void wr_drain(void)
{
    wr_drain_mode(0, 0);
}

/* Saves: the game's copy in memory is the truth (port.save); the card is written by the writer thread. */
static u32 sv_lo = ~0u, sv_hi;                 /* dirty range of port.save */
static FILE *save_f;

static void save_flush(void)
{
    LightLock_Lock(&wr_lock);
    u32 lo = sv_lo, hi = sv_hi;
    sv_lo = ~0u;
    sv_hi = 0;
    LightLock_Unlock(&wr_lock);
    if (lo >= hi || port_save_frozen)
        return;
    if (port_product) {                                     /* the title's save archive: write, close, commit */
        card_in();
        port_save_write_range(lo, hi);
        card_out();
        return;
    }
    if (!save_f) {
        card_in();
        save_f = fopen(PORT_DIR "/ctw.sav", "r+b");
        if (!save_f)
            save_f = fopen(PORT_DIR "/ctw.sav", "w+b");
        card_out();
        if (!save_f)
            return;
        if (fseek(save_f, 0, SEEK_END) == 0 && ftell(save_f) < (long)PORT_SAVE_SIZE) {
            lo = 0;                                         /* new file: full size first */
            hi = PORT_SAVE_SIZE;
        }
    }
    card_in();
    fseek(save_f, (long)lo, SEEK_SET);
    fwrite(port.save + lo, 1, hi - lo, save_f);
    fflush(save_f);
    card_out();
}

/* The SD card serves one request at a time: a long log write delays a ROM read the game is waiting for (console
 * test20: log writes of 34-180 ms, single ROM reads up to 74 ms).  So the writer writes rarely and never starts
 * while the game thread is reading the ROM.
 * Until test27 a round came every 5 s (and with every save); console test27: rounds of 300-650 ms, and a game
 * stretch over 40 ms was about twice as likely in a second with a round.  Since test28:
 *  - saves are written at once, as before, but alone (the log does not come along);
 *  - the log every 30 s (every 0.5 s in the first 600 frames, as before: start-up problems need the lines), and
 *    only in a quiet moment: no game ROM read at the card for 1 s and the game not inside a read now - at a
 *    standstill, in menus and on most straight drives there is such a second (test26/27 logs);
 *  - forced after 60 s without one, when a ring is half full, and at the end;
 *  - at once, without any waiting for the game, after the watchdog's hang report (wr_urgent: a game hanging
 *    inside a ROM read never gives a quiet moment, and test27 had such a report on the card within 5 s);
 *  - in pieces of 8 KB with the check for a game read before each (wr_drain_mode).
 * logoften.txt brings back the test27 writer.
 * Console test31 (43 minutes): the rounds of 30 s took 400-1000 ms on the card, some 2.1-3.1 s, and three times a
 * game read (a car's model, getting into another car) started right behind one and waited 1.2-1.5 s: the world
 * stood still for a second while the radio played on.  A quiet second before a round cannot know that a read comes.
 * So since test32, once the game runs (after the first 600 frames), the log goes to the card only
 *  - while the port menu has the game paused (once a pause: nothing waits for the card then),
 *  - when a ring is more than 3/4 full (rings of 1 MB: about 80 minutes of the test31 log),
 *  - at the end (the stop screen: also after a CPU exception, main.c), and at once after the watchdog's report.
 * A crash that Luma catches loses what is in the rings; log30s.txt brings back the rounds of test28..31. */
volatile int port_game_reading;

static void wr_main(void *arg)
{
    (void)arg;
    u64 last = svcGetSystemTick(), quiet_from = last;
    u32 seen_reads = game_card_reads;
    int grown = 0, paused_done = 0;
    while (!wr_quit) {
        LightEvent_WaitTimeout(&wr_go, wr_old ? 400000000LL : 100000000LL);
        u64 now = svcGetSystemTick();
        u32 c = game_card_reads;
        if (c != seen_reads || port_game_reading) {         /* the game was at the card: not quiet */
            seen_reads = c;
            quiet_from = now;
        }
        int save_due = sv_lo < sv_hi;
        if (wr_old) {
            u64 every = port.frames < 600 ? SYSCLOCK_ARM11 / 2 : 5ull * SYSCLOCK_ARM11;   /* start-up: often */
            if (!save_due && now - last < every && !ring_half_full() && !wr_quit)
                continue;
            wait_game_read();
            save_flush();
            wr_drain_mode(0, 0);
            wr_rounds++;
            last = svcGetSystemTick();
            continue;
        }
        if (save_due) {                                     /* saves never wait for a quiet moment */
            wait_game_read();
            save_flush();
        }
        if (!grown && port.frames >= 600) {
            grown = 1;
            ring_grow();
        }
        int startup = port.frames < 600;
        if (!startup && !wr_30s && !wr_quit && !wr_urgent) {   /* test32: the menu's pause, a ring 3/4 full */
            int over = ring_fill_over(3, 4), pause = port.paused && !paused_done;
            if (!port.paused)
                paused_done = 0;
            if (!over && !pause)
                continue;
            if (pause)
                paused_done = 1;
            wr_forced += over && !port.paused;
            if (!port.paused)
                wait_game_read();
            wr_drain_mode(!port.paused, !port.paused);
            wr_rounds++;
            last = svcGetSystemTick();
            continue;
        }
        u64 every = startup ? SYSCLOCK_ARM11 / 2 : 30ull * SYSCLOCK_ARM11;
        int half = ring_half_full(), urgent = wr_urgent;
        if (urgent) {                                       /* the watchdog: now, and no waiting for the game */
            wr_urgent = 0;
            wr_drain_mode(1, 0);
            wr_rounds++;
            wr_forced++;
            last = svcGetSystemTick();
            continue;
        }
        if (now - last < every && !half && !wr_quit)
            continue;
        if (!startup && !wr_quit && !half) {
            int quiet = now - quiet_from >= SYSCLOCK_ARM11 && !port_game_reading;
            if (!quiet && now - last < 60ull * SYSCLOCK_ARM11)
                continue;                                   /* wait for a quiet moment, 60 s at most */
            wr_forced += !quiet;
        } else if (half && !startup) {
            wr_forced++;
        }
        if (startup)
            wait_game_read();
        wr_drain_mode(!startup, !startup);
        wr_rounds++;
        last = svcGetSystemTick();
    }
    save_flush();
    wr_drain();
}

/* Switches for tests on the console: an empty file of that name in sdmc:/3ds/ctw turns a new feature off. */
int port_switch_off(const char *name)
{
    if (port_product) {
#ifdef CTW_EMU
        /* the emulator rig's own triggers (emuautosave.txt, emurain.txt, fakehome.txt ...) and logoften.txt (the
         * rig waits for trace lines) still work in a product CIA made from the emulator build: it is never given
         * to a player */
        if (strncmp(name, "emu", 3) != 0 && strcmp(name, "fakehome.txt") != 0 && strcmp(name, "logoften.txt") != 0)
            return 0;
#else
        return 0;                                          /* a product: built-in defaults only */
#endif
    }
    char path[64];
    snprintf(path, sizeof path, PORT_DIR "/%s", name);
    FILE *f = fopen(path, "rb");
    if (f)
        fclose(f);
    return f != NULL;
}

FILE *port_dev_open(const char *name, const char *mode)
{
    if (port_product)
        return NULL;
    char path[64];
    snprintf(path, sizeof path, PORT_DIR "/%s", name);
    return fopen(path, mode);
}

const char *port_data_dir(const char *rel)
{
    char path[96];
    if (port_product)
        return "romfs:";                                   /* a product: its own data only */
    snprintf(path, sizeof path, PORT_DIR "/%s", rel);
    FILE *f = fopen(path, "rb");
    if (f) {
        fclose(f);
        return PORT_DIR;
    }
    snprintf(path, sizeof path, "romfs:/%s", rel);
    f = fopen(path, "rb");
    if (f) {
        fclose(f);
        return "romfs:";
    }
    return PORT_DIR;
}
int port_quiet;
char port_audio_dir[24] = PORT_DIR "/audio";

/* a folder holds music when it has any aNN.ctwa: a00 alone was the test up to test44, and a CIA built from the DS
 * ROM plus mod stations only (no PSP ISO, so no a00) was sent to the empty SD folder */
static int audio_dir_has_music(const char *dir)
{
    DIR *d = opendir(dir);
    if (!d)
        return 0;
    int found = 0;
    struct dirent *e;
    while (!found && (e = readdir(d))) {
        const char *n = e->d_name;
        size_t len = strlen(n);
        found = len == 8 && (n[0] == 'a' || n[0] == 'A') && n[1] >= '0' && n[1] <= '9' && n[2] >= '0' &&
                n[2] <= '9' && !strcasecmp(n + 3, ".ctwa");
    }
    closedir(d);
    return found;
}

/* the SD card's audio folder when it has music, else the CIA's own, else the SD card's (music.c reports it empty) */
void port_audio_pick(void)
{
    static const char *const dirs[2] = { PORT_DIR "/audio", "romfs:/audio" };
    if (port_product) {                                    /* a product: its own music or none */
        snprintf(port_audio_dir, sizeof port_audio_dir, "%s", dirs[1]);
        return;
    }
    for (int i = 0; i < 2; i++)
        if (audio_dir_has_music(dirs[i])) {
            snprintf(port_audio_dir, sizeof port_audio_dir, "%s", dirs[i]);
            return;
        }
    snprintf(port_audio_dir, sizeof port_audio_dir, "%s", dirs[0]);
}

void port_log_async_start(void)
{
    wr_old = port_switch_off("logoften.txt");
    wr_30s = port_switch_off("log30s.txt");
    log_full = port_switch_off("fulllog.txt");
    stall_on = !port_switch_off("nostall.txt");
    port_trace("log: %s writer, statistics %s, stall lines %s\n", wr_old ? "test27 (logoften.txt)" :
               wr_30s ? "quiet-moment (log30s.txt)" : "pause / 3/4 full (test32)",
               log_full ? "every second (fulllog.txt)" : "every 10 s", stall_on ? "on" : "off (nostall.txt)");
    if (port_switch_off("nowriter.txt")) {
        port_trace("log writer thread: off (nowriter.txt)\n");
        return;
    }
    LightLock_Init(&wr_lock);
    LightEvent_Init(&wr_go, RESET_ONESHOT);
    s32 prio = 0x30;
    svcGetThreadPriority(&prio, CUR_THREAD_HANDLE);
    prio = prio + 8 > 0x3F ? 0x3F : prio + 8;              /* below the game: it writes while the game waits */
    wr_thread = threadCreate(wr_main, NULL, 0x4000, prio, 1, false);
    if (!wr_thread)
        wr_thread = threadCreate(wr_main, NULL, 0x4000, prio, -2, false);
    port_barrier();
    wr_on = wr_thread != NULL;
    port_barrier();
    port_trace("log writer thread: %s\n", wr_on ? "started" : "not available, writing directly");
}

void port_log_async_stop(void)
{
    /* (main.c text_mode, game thread, on every stop): the statistics window still open goes along - the seconds
     * before a stop are the ones that matter (short log only; nothing to do with fulllog.txt) */
    port_stats_flush("stop");
    if (!wr_on)
        return;
    wr_quit = 1;
    LightEvent_Signal(&wr_go);
    threadJoin(wr_thread, 3000000000ULL);
    wr_on = 0;
    port_barrier();
    save_flush();
    wr_drain();                                            /* anything that came after the thread's last round */
    if (save_f) {
        fclose(save_f);
        save_f = NULL;
    }
    if (trace_f) {
        fclose(trace_f);
        trace_f = NULL;
    }
}

void port_log(const char *fmt, ...)
{
    if (!port.log)
        return;
    va_list ap;
    va_start(ap, fmt);
    if (wr_on) {
        char line[1024];
        int n = vsnprintf(line, sizeof line, fmt, ap);
        va_end(ap);
        if (n > (int)sizeof line - 1)
            n = (int)sizeof line - 1;
        if (n > 0)
            ring_put(&ring_log, line, (u32)n);
        return;
    }
    vfprintf(port.log, fmt, ap);
    va_end(ap);
    fflush(port.log);
}

/* The last lines are also kept in memory: when the program stops they are printed on the screen, so a photo is
 * enough even if the file did not reach the SD card (it does not after a Luma crash screen). */
char port_trace_tail[PORT_TAIL_LINES][PORT_TAIL_WIDTH];
u32 port_trace_count;

void port_trace(const char *fmt, ...)
{
    char line[256];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(line, sizeof line, fmt, ap);
    va_end(ap);
    snprintf(port_trace_tail[port_trace_count++ % PORT_TAIL_LINES], PORT_TAIL_WIDTH, "%.*s", PORT_TAIL_WIDTH - 1, line);
    if (port_quiet)                              /* a clean build: the tail for the stop screen only, no file */
        return;
    if (wr_on) {
        ring_put(&ring_trace, line, (u32)strlen(line));
        return;
    }
    FILE *f = fopen(port_trace_path(), "a");
    if (!f)
        return;
    fputs(line, f);
    fclose(f);
}

/* A zero-sized flush request must never reach the system: on the console it can hang the GSP service (and with
 * it the whole machine); emulators ignore it. */
void port_flush(void *addr, u32 size)
{
    if (addr && size)
        GSPGPU_FlushDataCache(addr, size);
}

/* The geometry engine's frames (gxc.c hooks).  Since test25 the GPU draws the triangles straight from the frame
 * (render.c: an index list per picture instead of copying ~600 KB of vertices on the render thread, which cost
 * most of the 12-22 ms of "3d" in the city, console test24), so the frames live in linear memory, and each one is
 * flushed from the data cache by the thread that wrote it (the geometry thread: a cache clean by address only
 * reaches the cache of the core that runs it).  Without linear memory the frame comes from the normal heap and the
 * renderer copies as before. */
GxFrame *gx_alloc_frame(void)
{
    GxFrame *f = linearMemAlign(sizeof(GxFrame), 0x80);
    port_trace("geometry frame of %lu KB in %s (linear free %lu KB)\n", (u32)(sizeof(GxFrame) >> 10),
               f ? "linear memory" : "the heap", linearSpaceFree() >> 10);
    return f;                                   /* NULL: gxc takes the heap (3 frames at least) */
}

void gx_frame_done(GxFrame *f)
{
    if (f->ntris && osConvertVirtToPhys(f->verts))
        port_flush(f->verts, (u32)f->ntris * 3u * (u32)sizeof(GxVert));
}

/* ---- watchdog -------------------------------------------------------------------------------------------------
 * A second thread that notices when the main thread stops producing frames: it records where it is stuck and
 * lets the user leave with ZL+ZR (or L+R+START+SELECT) even then. */
static const char *stage_name(u32 s)
{
    static const char *n[] = {"game code", "input", "2D engine A", "2D engine B", "GPU frame begin", "3D copy",
                              "2D planes upload", "draw top", "draw top right", "draw bottom", "GPU frame end",
                              "idle", "start-up"};
    return s < sizeof n / sizeof n[0] ? n[s] : "?";
}

static int exit_combo(u32 held)
{
    return (held & (KEY_ZL | KEY_ZR)) == (KEY_ZL | KEY_ZR) ||
           (held & (KEY_START | KEY_SELECT | KEY_L | KEY_R)) == (KEY_START | KEY_SELECT | KEY_L | KEY_R);
}

static volatile int apt_away;                    /* HOME menu / sleep: the game waits on purpose */
static void watchdog(void *arg)
{
    (void)arg;
    u32 last = 0, still = 0, reported = 0;
    for (;;) {
        svcSleepThread(250000000LL);
        if (port.wd_off)                        /* the stop screen (main.c wait_start): see there */
            return;
        /* the port menu (test30): the game waits on purpose and the menu loop reads the buttons itself; HID is not
         * scanned from two threads at once.  A real hang is never inside the menu, so ZL+ZR still leaves then. */
        if (port.paused || apt_away) {
            last = port.frames;
            still = 0;
            continue;
        }
        if (port.frames != last) {
            last = port.frames;
            still = 0;
            reported = 0;
            continue;
        }
        if (++still < 12)                       /* 3 seconds without a new frame */
            continue;
        if (!reported && !port.stop_reason) {   /* the stop screen is not a hang (review of test28) */
            reported = 1;
            port_trace("WATCHDOG: no new frame for 3 s; frame %lu, stuck in: %s (renderer: %s)\n", port.frames,
                       stage_name(port.stage), stage_name(port.rstage));
            port_watchdog_details();
            port_stats_flush("hang");           /* test28: the statistics of the seconds before it (window so far) */
            if (!wr_old) {                      /* test28: on the card now, not at the next 30-60 s round */
                wr_urgent = 1;
                port_barrier();
                if (wr_on)
                    LightEvent_Signal(&wr_go);
            }
        }
        hidScanInput();                         /* the main thread is not reading input now */
        if (exit_combo(hidKeysHeld())) {
            port_trace("WATCHDOG: exit combo while stuck in %s; leaving\n", stage_name(port.stage));
            /* the writer thread may be draining the same rings right now (the urgent round above): let it finish
             * and stop first, the two must never write at once (review of test28).  If it is stuck in the card,
             * nothing more can be written anyway. */
            int writer_free = 1;
            if (wr_on) {
                wr_quit = 1;
                port_barrier();
                LightEvent_Signal(&wr_go);
                writer_free = R_SUCCEEDED(threadJoin(wr_thread, 1500000000ULL));
                if (writer_free)
                    wr_on = 0;
            }
            if (writer_free) {
                save_flush();
                wr_drain();
            }
            if (port.log)
                fclose(port.log);
            svcExitProcess();
        }
    }
}

/* test35: the HOME menu (or the system's sleep) stops the game thread inside aptMainLoop on purpose; the watchdog
 * took that for a hang (console test34, the CIA: "no new frame for 3 s ... stuck in: input" while in HOME);
 * apt_away is declared above the watchdog */
static aptHookCookie apt_cookie;
/* test36 (console test35: HOME and back froze the picture for good): citro3d's own APT hook sets the VBlank0
 * callback to NULL on suspend and to citro3d's on restore - ours (on_vblank: the presenter and the game's frame
 * pacing) was gone, so no picture reached the display again.  On suspend: the presenter holds and the render
 * thread finishes its picture (no GPU work without the GPU right); back (port_after_apt, on the game thread
 * after aptMainLoop, so after citro3d's hook): our callback again, the presenter and the time-outs restarted. */
static volatile int apt_back;
static void apt_hook(APT_HookType hook, void *param)
{
    (void)param;
    if (hook == APTHOOK_ONSUSPEND || hook == APTHOOK_ONSLEEP) {
        apt_away = 1;
        port_barrier();
        present_suspend();
        if (!render_park(1000))
            port_trace("HOME: the render thread was not idle after 1 s\n");
        port_trace("HOME: away at frame %lu (%s)\n", port.frames, hook == APTHOOK_ONSLEEP ? "sleep" : "HOME menu");
    } else if (hook == APTHOOK_ONRESTORE || hook == APTHOOK_ONWAKEUP) {
        apt_back = 1;
    }
}

static Handle vbl_event;                       /* (defined with the frame pacing below) */
static u64 g_wake;
static void on_vblank(void *arg);
static void port_after_apt(void)               /* game thread, after every aptMainLoop() that returned true */
{
    if (!apt_back)
        return;
    apt_back = 0;
    if (vbl_event)
        gspSetEventCallback(GSPGPU_EVENT_VBlank0, on_vblank, NULL, false);
    present_resume();
    render_resume();
    g_wake = 0;
    port_barrier();
    apt_away = 0;
    port_trace("HOME: back at frame %lu, VBlank callback set again\n", port.frames);
}

void port_start_watchdog(void)
{
    aptHook(&apt_cookie, apt_hook, NULL);
    threadCreate(watchdog, NULL, 0x4000, 0x18, -2, true);
}

void port_stop(const char *why)
{
    port.stop_reason = why;
    longjmp(port.exit_jmp, 1);
}

/* ---- time ----------------------------------------------------------------------------------------------------- */
/* The ARM11 system tick runs at 268 111 856 Hz, exactly 4x the DS ARM9 clock (67 027 964 Hz). */
u64 pal_ticks(void)
{
    return (svcGetSystemTick() - port.tick0) >> 2;
}

/* The game's frame boundary is the display's own refresh.  Until test18 the game slept until a time computed
 * from its own clock; every sleep ended a little late and the next frame was counted from there, so the game ran
 * at 57.5-59.1 frames a second against a display of 59.83: about twice a second one refresh showed the same game
 * frame again - a regular stutter that the original on its own hardware cannot have (console test18, the user:
 * "the original is perfectly even, ours is not").  Now the wait ends when the top screen's VBlank arrives (a
 * kernel event signalled from the GSP event thread), with the old deadline as the time-out. */
static Handle vbl_event;
static u32 vbl_hits, vbl_timeouts;
static u64 g_wake, g_busy_max;                  /* end of the last idle wait; longest stretch of game work since */
static u32 g_late;                              /* stretches longer than one frame (16.7 ms) */

static void on_vblank(void *arg)
{
    (void)arg;
    present_vblank();                           /* a finished picture due at this VBlank goes to the display first */
    svcSignalEvent(vbl_event);
}

void port_vblank_setup(void)
{
    if (R_SUCCEEDED(svcCreateEvent(&vbl_event, RESET_ONESHOT)))
        gspSetEventCallback(GSPGPU_EVENT_VBlank0, on_vblank, NULL, false);
    else
        vbl_event = 0;
    port_trace("frame pacing: %s\n", vbl_event ? "locked to the display's VBlank" : "by timer (no event)");
}

/* ---- stall lines (test28) -------------------------------------------------------------------------------------
 * Console test27: game stretches (work between two waits for the VBlank) of 40-80 ms in 25-59 s of a run; the log
 * writer explains a part (a stretch over 40 ms was about twice as likely in a second with a writer round), the
 * rest had no explanation.  A stretch over 40 ms now gets one trace line with what happened inside it, from
 * counters taken when it began: ROM reads (time, count, how many reached the card, the longest), interpreted
 * functions (armi), code flushes, waits for room in the geometry ring (0.2 ms each), the port's own work on the
 * game thread (pal_present, the picture hand-off pal_vblank_done, render_late), SDK calls - and which other user
 * of the card was busy at its start, end or in between: the log writer (and whether one of the game's card reads
 * started behind it), the music thread, the ROM loader thread (read-ahead, preload, heat map write).  "rest" is
 * the stretch minus the measured parts: the game's own code (interpreted functions that read the ROM count twice,
 * then rest comes out too small; it is never below 0).  "armi" is the interpreted time inside the stretch only
 * (rt_dbg_armi_now: an activation open across the VBlank wait counts from the start of the stretch on).  At most one line a second; "+N" = stretches over 40 ms
 * that got no line since the last one.  nostall.txt: no lines (the count in the statistics stays). */
static u64 flush_ticks;                        /* time in instruction-cache flushes (pal_code_written) */
static u64 rom_ticks, rom_max;                 /* time in ROM reads since the last statistics, longest one */
static u64 rom_all, flush_all;                 /* the same, never reset (the stall lines take differences) */
static u32 behind_n, behind_all;               /* game reads at the card that started behind a writer card request */
static u64 behind_max;                         /* ... the longest of them (since the last statistics) */

typedef struct StallSnap {
    u64 rom, armi, flush, work;
    u32 reads, card, flushes, gqw, sdk, behind, wr_n, mus_n, ld_n;
    int wr, mus, ld;
} StallSnap;
static StallSnap st_snap;
static u64 work_all;                            /* port work on the game thread (see above), never reset */
static u64 rom_stretch_max;                     /* longest ROM read in the current stretch */
static u32 stall_n, stall_quiet;                /* stretches over 40 ms (statistics); of them without a line */
static u64 stall_last;
static u32 gq_waits_total(void);

static void stall_snap(StallSnap *s)
{
    s->rom = rom_all;
    s->armi = rt_dbg_armi_now();
    s->flush = flush_all;
    s->work = work_all;
    s->reads = port.rom_reads;
    s->card = game_card_reads;
    s->flushes = port.code_flushes;
    s->gqw = gq_waits_total();
    s->sdk = rt_dbg_pos;
    s->behind = behind_all;
    s->wr_n = wr_card_n;
    s->wr = wr_card;
    s->mus = music_card(&s->mus_n);
    s->ld = romcache_loader_card(&s->ld_n);
}

static void stall_line(u64 busy)
{
    u64 now = svcGetSystemTick();
    if (stall_last && now - stall_last < SYSCLOCK_ARM11) {
        stall_quiet++;
        return;
    }
    stall_last = now;
    StallSnap e;
    stall_snap(&e);
    const StallSnap *b = &st_snap;
#define MS10S(t) ((u32)((t) * 10000ull / SYSCLOCK_ARM11))
    u32 all = MS10S(busy), rom = MS10S(e.rom - b->rom), fl = MS10S(e.flush - b->flush), wk = MS10S(e.work - b->work);
    u32 rmx = MS10S(rom_stretch_max), armi = (u32)((e.armi - b->armi) * 10000ull / 67027964ull);
#undef MS10S
    u32 gw = e.gqw - b->gqw;
    s32 rest = (s32)all - (s32)rom - (s32)armi - (s32)fl - (s32)wk - (s32)(gw * 2);
    if (rest < 0)
        rest = 0;
    int wr = b->wr || e.wr || e.wr_n != b->wr_n, mus = b->mus || e.mus || e.mus_n != b->mus_n;
    int ld = b->ld || e.ld || e.ld_n != b->ld_n;
    port_trace("stall f%lu %lu.%lu ms: rom %lu.%lu ms %lu reads %lu card max %lu.%lu, armi %lu.%lu, flush %lu.%lu (%lu), "
               "gx wait %lu.%lu (%lu), port %lu.%lu, sdk %lu, rest %ld.%ld; card busy: writer %d (behind %lu) music %d loader %d; "
               "+%lu\n", port.frames, all / 10, all % 10, rom / 10, rom % 10, e.reads - b->reads, e.card - b->card,
               rmx / 10, rmx % 10, armi / 10, armi % 10, fl / 10, fl % 10, e.flushes - b->flushes, gw * 2 / 10,
               gw * 2 % 10, gw, wk / 10, wk % 10,
               e.sdk - b->sdk, rest / 10, rest % 10, wr, e.behind - b->behind, mus, ld, stall_quiet);
    stall_quiet = 0;
}

void pal_idle(u64 until)
{
    u64 tl = svcGetSystemTick();
    render_late();
    work_all += svcGetSystemTick() - tl;
    u64 now = pal_ticks();
    {
        u64 t = svcGetSystemTick();
        if (g_wake) {
            u64 busy = t - g_wake;
            if (busy > g_busy_max)
                g_busy_max = busy;
            if (busy > SYSCLOCK_ARM11 / 60)
                g_late++;
            if (busy > SYSCLOCK_ARM11 / 25) {           /* 40 ms */
                stall_n++;
                if (stall_on)
                    stall_line(busy);
            }
        }
    }
    if (until > now) {
        port.stage = ST_IDLE;
        u64 t0 = svcGetSystemTick();
        s64 ns = (s64)((until - now) * 1000000000ull / 67027964ull);
        if (vbl_event && ns > 1000000) {
            svcClearEvent(vbl_event);
            if (svcWaitSynchronization(vbl_event, ns + 1000000) == 0)
                vbl_hits++;
            else
                vbl_timeouts++;
        } else {
            svcSleepThread(ns);
        }
        port.idle_ticks += svcGetSystemTick() - t0;
    }
    g_wake = svcGetSystemTick();
    if (stall_on) {                                     /* the counters at the start of the next stretch */
        stall_snap(&st_snap);
        rom_stretch_max = 0;
    }
}

/* ---- input ---------------------------------------------------------------------------------------------------- */
/* DS KEYINPUT bit order (A B Select Start Right Left Up Down R L) is the same as the 3DS HID order. */
#ifdef CTW_EMU
/* Emulator build: buttons from a script, sdmc:/3ds/ctw/keys.txt: first line "TAPEND DENSE_FROM DENSE_TO" (DS frame
 * after which the scripted stylus rests; frame range in which every picture is saved), then "from:to:mask,from:to:mask,..." - DS keys held in that frame range (hex: A 1,
 * B 2, Select 4, Start 8, Right 10, Left 20, Up 40, Down 80, R 100, L 200, X 400, Y 800), the same format as
 * the oracle's ORACLE_KEYS, so one script drives the original and the port. */
/* test30: 1000 = ZL, 2000 = ZR (the port menu).  While the menu has the game paused the DS frame number stands
 * still; a range of 100000 * P + T is then the T-th VBlank of the P-th pause (P from 1), so a script can work the
 * menu without moving the game's own ranges. */
static u32 emu_pause_n, emu_pause_tick;
/* test30: an entry may carry a fourth field, the C-stick's x position (signed decimal, -156..156 as hidCstickRead
 * reports it): "from:to:mask:x", e.g. "9000:12000:0:80" = the stick half right (90 degrees, see cam_input_step). */
/* test32: a fifth field is the circle pad's direction in degrees (0 = up, clockwise, full deflection):
 * "from:to:mask:x:deg"; the D-pad bits of the mask still say that a direction is held. */
/* test33: the fourth field may be "x/y": the C-stick's x and y (y + = up), e.g. "9000:9010:0:0/120" = pushed up. */
static struct { u32 from, to, mask; s32 cx, cy; int has_cx; s32 deg; int has_deg; } emu_key[96];
static int emu_nkey = -1;
static u32 emu_tap_end = ~0u;
static void emu_keys_load(void)
{
    if (emu_nkey < 0) {
        emu_nkey = 0;
        FILE *kf = fopen(PORT_DIR "/keys.txt", "r");
        if (kf) {
            unsigned te = 0, a, b, m;
            extern u32 emu_dense_from, emu_dense_to;       /* render.c: range in which every picture is saved */
            unsigned df = 0, dt = 0;
            if (fscanf(kf, "%u %u %u", &te, &df, &dt) == 3) {
                if (te) emu_tap_end = te;
                if (dt) { emu_dense_from = df; emu_dense_to = dt; }
            }
            while (emu_nkey < 96 && fscanf(kf, " %u:%u:%x", &a, &b, &m) == 3) {
                emu_key[emu_nkey].from = a; emu_key[emu_nkey].to = b; emu_key[emu_nkey].mask = m;
                int cx = 0;
                emu_key[emu_nkey].has_cx = fscanf(kf, ":%d", &cx) == 1;
                emu_key[emu_nkey].cx = cx;
                int cy = 0;
                if (emu_key[emu_nkey].has_cx && fscanf(kf, "/%d", &cy) != 1)
                    cy = 0;
                emu_key[emu_nkey].cy = cy;
                int deg = 0;
                emu_key[emu_nkey].has_deg = emu_key[emu_nkey].has_cx && fscanf(kf, ":%d", &deg) == 1;
                emu_key[emu_nkey].deg = deg;
                emu_nkey++;
                fscanf(kf, " ,");
            }
            fclose(kf);
            port_trace("emu: %d scripted key ranges, stylus rests from frame %lu\n", emu_nkey, emu_tap_end);
        }
    }
}

static u32 emu_keys(void)
{
    emu_keys_load();
    u32 f = port.paused ? 100000u * emu_pause_n + emu_pause_tick : port.frames, held = 0;
    for (int i = 0; i < emu_nkey; i++)
        if (f >= emu_key[i].from && f < emu_key[i].to)
            held |= emu_key[i].mask;
    return (held & 0x3FF) | (held & 0x400 ? KEY_X : 0) | (held & 0x800 ? KEY_Y : 0) | (held & 0x1000 ? KEY_ZL : 0) |
           (held & 0x2000 ? KEY_ZR : 0);
}

/* 1 and the scripted C-stick x (and y) of this frame, if a key range with a fourth field covers it */
static int emu_cstick(int *x, int *y)
{
    emu_keys_load();
    u32 f = port.frames;
    for (int i = 0; i < emu_nkey; i++)
        if (emu_key[i].has_cx && f >= emu_key[i].from && f < emu_key[i].to) {
            *x = emu_key[i].cx;
            *y = emu_key[i].cy;
            return 1;
        }
    return 0;
}

/* 1 and the scripted circle pad direction (degrees) of this frame, if a key range with a fifth field covers it */
static int emu_cpad(int *deg)
{
    emu_keys_load();
    u32 f = port.frames;
    for (int i = 0; i < emu_nkey; i++)
        if (emu_key[i].has_deg && f >= emu_key[i].from && f < emu_key[i].to) {
            *deg = emu_key[i].deg;
            return 1;
        }
    return 0;
}
#endif

/* Keys that were still held when the port menu closed (B, A, ZL+ZR, the stylus) are kept from the game until they
 * are released: the press that closed the menu must not also act in the game. */
static u32 key_mask;
static int car_remap(void);                      /* (test34, below: in a car with "Car shooting: sides") */

/* ---- camera turned with the C-stick (test30, modes since test31; the game side is in rt.c, h_cam_set) ----------
 * port_set.cstick_cam: 0 off, 1 "peek", 2 "lock" ("locked!sync" in the menu since test33), 3 "lock+sync" (test33).
 * The C-stick is read through ir:rst, which libctru's hidInit already opens on a New 3DS (that is how ZL / ZR reach
 * hidKeysHeld); on an old 3DS hidCstickRead reports 0.
 *  - peek: the stick's x position is the angle (dead zone 20, 180 degrees at 140); let go, the view goes back
 *    behind the player.  Console test30b: "too abrupt" with 15 % of the way per frame -> 5 % (~1 s to 95 %).
 *  - lock (the user's wish, test30b): the stick turns the view at a speed set by how far it is pushed (up to
 *    CAM_LOCK_SPEED), the speed itself eased in and out; let go, the view stays turned.  L (the game's own "camera
 *    behind the player" button, passed on to the game as always) brings it back behind the player.
 *  - lock+sync (the user's wish after test32, "the usual GTA camera"): turned the same way, but walking always goes
 *    by the view as it is now, and once the stick is let go the game's own camera takes over from where it was
 *    turned to: standing it stays, walking it follows the player round behind him by itself.  On foot rt.c asks
 *    pal_cam_release when the turn has come to rest; in a car (the picture is turned there) the view eases back
 *    SYNC_BACK_FRAMES after the stick is let go.
 *  - off: whatever angle is left eases back to 0.
 * While the player aims (rt.c tells: pal_aim_state) the stick picks targets instead (aim_step) and turns nothing.
 * Nothing in the game changes while the angle is 0 (rt.c only asks).  Emulator build: emucam.txt forces peek,
 * emucamlock.txt lock, emucamsync.txt lock+sync. */
#define CAM_DEAD 20
#define WALK_SIGN 1.f                          /* the turn in the game's angle: emulator test31, view turned -99 deg (world x/y), walk -109 deg: same way */
#define CAM_FULL 140
#define CAM_PEEK_EASE 0.05f                    /* per frame towards the stick's angle */
#define CAM_LOCK_SPEED 2.6f                    /* radians per second at full deflection (~150 degrees/s) */
#define CAM_BACK_EASE 0.08f                    /* per frame back to 0 (L, off) */
#define SYNC_BACK_FRAMES 40                    /* lock+sync in a car: the stick let go this long, the view goes back */
#define SYNC_REST 0.0008f                      /* lock+sync: the turn's speed below which it has come to rest */
#define AIM_PUSH 60                            /* aiming: the C-stick pushed beyond this asks for another target */
#define AIM_FREE 30                            /* ... and has to come back inside this before the next one */
static float cam_angle;                        /* radians, + = view to the right */
static float cam_speed;                        /* lock: radians per frame now */
static int cam_back;                           /* lock: L was pressed, going back behind the player */
static float cam_a;                            /* the stick's deflection beyond the dead zone now, -1 .. 1 */
static u32 cam_idle;                           /* frames since the stick was last pushed */
static s32 cam_c16 = 0x10000, cam_s16;
static int cam_forced = -1, cam_last_x, cam_last_mode = -1;
static u32 cam_keys_was;
static int aim_on, aim_req, aim_armed, aim_off_sw = -1;
static u32 aim_seen, aim_n;

static const char *cam_mode_name(int m)
{
    return m == 3 ? "lock+sync" : m == 2 ? "lock" : m == 1 ? "peek" : "off";
}

int pal_fa_mode(void);
static int fa_active(int where);
static int fa_sx, fa_sy;                       /* free aim: the C-stick of this VBlank (cam_input_step) */
static int cam_mode_now(void)
{
    if ((pal_fa_mode() & 3) == 2 && !fa_active(2))
        return 3;                              /* free aim twice (test35): the camera as lock+sync */
    int mode = cam_forced > 0 ? cam_forced : port_set.cstick_cam;
    return mode < 0 || mode > 3 ? 0 : mode;
}

/* aiming (test33; 360 degrees since test34, the user's wish): the C-stick pushed in a direction (relative to the
 * screen, 0 = up, clockwise, as the walking angle) = the nearest target that way; pushed again the same way (within
 * AIM_SAME, soon after) or held = the next one further off, every AIM_REPEAT VBlanks; turned to another direction
 * while held = a new pick that way.  Taken by rt.c (pal_aim_take), which runs the game's own target search. */
#define AIM_REPEAT 30                          /* held the same way: the next target further off every 0.5 s */
#define AIM_SAME 0x1555                        /* 30 degrees: "the same way" */
static s32 aim_a16, aim_last_a16 = -1;
static int aim_step_req;
static u32 aim_last_frame;
static void aim_step(int x, int y, int aiming)
{
    if (aim_off_sw < 0)
        aim_off_sw = port_switch_off("noaimstick.txt");
    if (!aiming || aim_off_sw) {
        aim_req = 0;
        aim_armed = 0;                         /* a push held from before the aiming does not count */
        aim_last_a16 = -1;
        return;
    }
    int ax = x < 0 ? -x : x, ay = y < 0 ? -y : y, m = ax > ay ? ax : ay;
    if (m < AIM_FREE) {
        aim_armed = 1;
        return;
    }
    if (m <= AIM_PUSH)
        return;
    s32 a = (s32)lrintf(atan2f((float)x, (float)y) * (65536.f / 6.28318531f)) & 0xFFFF;
    s16 da = (s16)(a - aim_last_a16);
    int same = aim_last_a16 >= 0 && (da < 0 ? -da : da) < AIM_SAME, step;
    u32 since = port.frames - aim_last_frame;
    if (aim_armed)
        step = same && since < 90;             /* a new push the same way soon after: further */
    else if (same && since >= AIM_REPEAT)
        step = 1;                              /* held: further, step by step */
    else if (!same && since >= 8)
        step = 0;                              /* turned while held: that way */
    else
        return;
    aim_armed = 0;
    aim_req = 1;
    aim_a16 = a;
    aim_step_req = step;
    aim_last_a16 = a;
    aim_last_frame = port.frames;
    if (aim_n++ < 300)
        port_trace("aim: frame %lu C-stick %d,%d -> direction %ld deg%s\n", port.frames, x, y, (long)(a * 360 / 65536),
                   step ? ", the next one further off" : ", the nearest");
}

static void cam_input_step(void)
{
    if (cam_forced < 0) {
#ifdef CTW_EMU
        cam_forced = port_switch_off("emucamsync.txt") ? 3 : port_switch_off("emucamlock.txt") ? 2 :
                     port_switch_off("emucam.txt") ? 1 : 0;
#else
        cam_forced = 0;
#endif
        if (cam_forced)
            port_trace("cam: C-stick camera forced to %s (emulator switch)\n", cam_mode_name(cam_forced));
    }
    int mode = cam_mode_now(), x = 0, y = 0;
    {
        circlePosition cp = {0, 0};
        hidCstickRead(&cp);
        x = cp.dx;
        y = cp.dy;
#ifdef CTW_EMU
        int ex, ey;
        if (emu_cstick(&ex, &ey)) {
            x = ex;
            y = ey;
        }
#endif
    }
    fa_sx = x;                                  /* free aim (test35): the stick of this VBlank */
    fa_sy = y;
    int fam = pal_fa_mode() & 3;
    if (fam == 1 || (fam && fa_active(2)))
        x = 0;                                  /* free aim 1 / in a vehicle: the stick moves the crosshair */
    int aiming = aim_on && port.frames - aim_seen < 8;   /* rt.c tells once per game update (2-3 VBlanks) */
    if (fam)
        aiming = 0;                             /* (no target picking while free aim is on) */
    if (aim_on && !aiming) {
        aim_on = 0;
        if (aim_n < 200)
            port_trace("aim: frame %lu lock released\n", port.frames);
    }
    aim_step(x, y, aiming);
    if (!mode || aiming)
        x = 0;
    int ax = x < 0 ? -x : x;
    float a = 0;                                /* deflection beyond the dead zone, -1 .. 1 */
    if (ax > CAM_DEAD) {
        a = (float)(ax - CAM_DEAD) / (CAM_FULL - CAM_DEAD);
        a = (a > 1 ? 1 : a) * (x < 0 ? -1.f : 1.f);
    }
    cam_a = a;
    cam_idle = a != 0 ? 0 : cam_idle + 1;
    u32 keys = port.keys_held;
#ifdef CTW_EMU
    keys |= emu_keys();
#endif
    int l_down = (keys & KEY_L) && !(cam_keys_was & KEY_L) && !car_remap();   /* (L fires in a car with sides) */
    cam_keys_was = keys;
    float prev = cam_angle;
    if (mode == 1) {
        cam_speed = 0;
        cam_back = 0;
        float ease = CAM_PEEK_EASE * port_set.cam_speed;      /* test35: the menu's camera speed */
        cam_angle += (a * 3.14159265f - cam_angle) * (ease > 0.5f ? 0.5f : ease);
    } else if (mode >= 2) {
        if (l_down)
            cam_back = 1;
        if (mode == 3 && cam_idle == SYNC_BACK_FRAMES && cam_angle != 0)
            cam_back = 1;                       /* lock+sync: let go a while (in a car; on foot rt.c lets go first) */
        if (a != 0)
            cam_back = 0;                       /* the stick again: the player wants to turn, not to come back */
        cam_speed += (a * (CAM_LOCK_SPEED * port_set.cam_speed / 60.f) - cam_speed) * 0.15f;
        if (cam_back) {
            cam_speed = 0;
            cam_angle -= cam_angle * CAM_BACK_EASE;
        } else {
            cam_angle += cam_speed;
            if (cam_angle > 3.14159265f)        /* one turn is one turn: keep it in -pi .. pi */
                cam_angle -= 6.28318531f;
            else if (cam_angle < -3.14159265f)
                cam_angle += 6.28318531f;
        }
    } else {
        cam_speed = 0;
        cam_back = 0;
        cam_angle -= cam_angle * CAM_BACK_EASE;
    }
    if ((mode != 1 || a == 0) && fabsf(cam_angle) < 0.002f && fabsf(cam_speed) < 0.0005f) {
        cam_angle = 0;
        cam_back = 0;
    }
    if (cam_angle != prev) {
        cam_c16 = (s32)lrintf(cosf(cam_angle) * 65536.0f);
        cam_s16 = (s32)lrintf(sinf(cam_angle) * 65536.0f);
    }
    if (mode != cam_last_mode || (x != 0) != (cam_last_x != 0) || l_down || (cam_angle != 0 && port.frames % 600 == 0))
        port_trace("cam: frame %lu mode %s, stick x %d -> %d%s, angle %.1f deg\n", port.frames, cam_mode_name(mode),
                   cam_last_x, x, l_down ? ", L" : "", (double)(cam_angle * 57.29578f));
    cam_last_x = x;
    cam_last_mode = mode;
}

/* the view's turn now, radians (0 = the game's own camera) */
float pal_cam_angle(void)
{
    return cam_angle;
}

/* test32: the view's turn in the game's 16-bit angle (0x10000 = a full turn; + = clockwise seen from above, the
 * same way as "view to the right" - emulator test31, WALK_SIGN) for rt.c, which on foot now turns the game's own
 * camera yaw by it (h_upd_camera) instead of only the picture */
s32 pal_cam_yaw16(void)
{
    return cam_angle == 0 ? 0 : (s32)lrintf(cam_angle * (65536.f / 6.28318531f) * WALK_SIGN);
}

/* 0 off, 1 peek, 2 lock, 3 lock+sync; nocamdrive.txt (test32) = negative: on foot too only the picture turns, as in
 * test31 */
int pal_cam_mode(void)
{
    static int sw = -1;
    if (sw < 0) {
        sw = port_switch_off("nocamdrive.txt");
        if (sw)
            port_trace("cam: nocamdrive.txt - on foot the picture turns, the game's camera does not (test31)\n");
    }
    int mode = cam_mode_now();
    return sw && mode ? -mode : mode;
}

/* rt.c: the game took the camera over (L behind the player, another camera, a script moved it): the turn is gone
 * at once, nothing eases back (the game's own camera move is what is seen) */
void pal_cam_reset(const char *why)
{
    if (cam_angle != 0 || cam_speed != 0)
        port_trace("cam: frame %lu turn of %.1f deg dropped: %s\n", port.frames, (double)(cam_angle * 57.29578f), why);
    cam_angle = 0;
    cam_speed = 0;
    cam_back = 0;
    cam_c16 = 0x10000;
    cam_s16 = 0;
}

/* test33, lock+sync on foot: 1 = the stick is let go and the turn has come to rest - the turn is dropped here (the
 * game's camera keeps the yaw it was turned to and goes on from there itself) */
int pal_cam_release(void)
{
    if (cam_mode_now() != 3 || cam_a != 0 || fabsf(cam_speed) >= SYNC_REST || cam_angle == 0)
        return 0;
    static u32 n;
    if (n++ < 64)
        port_trace("cam: frame %lu lock+sync: let go at %.1f deg, the game's camera goes on from there\n", port.frames,
                   (double)(cam_angle * 57.29578f));
    cam_angle = 0;
    cam_speed = 0;
    cam_back = 0;
    cam_c16 = 0x10000;
    cam_s16 = 0;
    return 1;
}

/* test33, rt.c once per game update: whether the player is aiming (locked on) right now */
void pal_aim_state(int on)
{
    if (!on)
        return;                                 /* "not aiming" = not told for 8 VBlanks (cam_input_step) */
    if (!aim_on && aim_n < 200)
        port_trace("aim: frame %lu locked on\n", port.frames);
    aim_on = 1;
    aim_seen = port.frames;
}

/* ... and takes a target request: 1 and its direction (16-bit angle on the screen) and whether it steps further */
int pal_aim_take(s32 *a16, int *step)
{
    if (!aim_req)
        return 0;
    aim_req = 0;
    *a16 = aim_a16;
    *step = aim_step_req;
    return 1;
}

/* ---- walking in any direction (test32, the user's wish after test31) --------------------------------------------
 * The DS has only the D-pad: cPad::PadAngle turns its 4 bits into one of 8 angles.  With port_set.walk360 the
 * circle pad's own direction is handed to the game instead (rt.c h_walk_angle, only for cPlayerOnFoot::HandleStrafe)
 * when it is pushed beyond WALK_DEAD and the D-pad itself is not pressed; the game's 16-bit angle: 0 = up,
 * clockwise (0x4000 = right).  The circle pad still also sets the D-pad bits as before (pal_keys), so everything
 * else (menus, the sniper, getting into cars) sees the same as until test31. */
#define WALK_DEAD 40                           /* libctru sets the KEY_CPAD_* bits from about 41 */
int pal_walk_analog16(s32 *a16)
{
    if (!port_set.walk360)
        return 0;
    u32 keys = port.keys_held;
    int dx = 0, dy = 0, have = 0;
#ifdef CTW_EMU
    int deg;
    if (emu_cpad(&deg)) {
        dx = (int)lrintf(sinf(deg * 0.01745329f) * 150.f);
        dy = (int)lrintf(cosf(deg * 0.01745329f) * 150.f);
        have = 1;
    }
    keys |= emu_keys() & ~(KEY_DUP | KEY_DDOWN | KEY_DLEFT | KEY_DRIGHT);   /* scripted D-pad = the circle pad */
#endif
    if (keys & (KEY_DUP | KEY_DDOWN | KEY_DLEFT | KEY_DRIGHT))
        return 0;                                   /* the real D-pad: its 8 ways, as on the DS */
    if (!have) {
        circlePosition cp = {0, 0};
        hidCircleRead(&cp);
        dx = cp.dx;
        dy = cp.dy;
    }
    if (dx * dx + dy * dy <= WALK_DEAD * WALK_DEAD)
        return 0;
    float a = atan2f((float)dx, (float)dy);         /* 0 = up, + = clockwise */
    *a16 = (s32)lrintf(a * (65536.f / 6.28318531f)) & 0xFFFF;
    return 1;
}

int pal_cam_turn(s32 *cos16, s32 *sin16)
{
    if (cam_angle == 0)
        return 0;
    *cos16 = cam_c16;
    *sin16 = cam_s16;
    return 1;
}

/* ---- in a car: drive-by to a side, ZL = the next station (test33; buttons since test34) --------------------------
 * The DS: A held shoots (the game's auto drive-by: targets on both sides), R its own car action.  With
 * port_set.driveby (menu "Car shooting: sides", the user after test33): in a car L shoots out of the left window, R
 * out of the right one (the game's manual drive-by: auto-aim only within that window, else straight out of it), and
 * A does what R did; on a bike L left, R right, L+R forward.  pal_keys swaps the buttons while rt.c says the player
 * is in a car (pal_car_seen from h_driveby, every in-car update); rt.c asks pal_driveby_dir for the side. */
/* test39 (the user: A still fired now and then): the swap used to lapse 8 VBlanks after the last in-car update, so
 * a hitch of the game (streaming, an explosion) with A held for the brake handed the game its A = fire.  Now it
 * holds from the first in-car update until an update says the player is out (or 10 s without any update). */
static u32 car_seen;
static int car_in, car_pass_a;
static int car_side = 2;
/* test41 (console test40: a long A still fired every time): "out" only after OUT_FRAMES VBlanks of updates that
 * all say on foot, and every change is written to trace.txt */
#define OUT_FRAMES 30
static u32 car_out_since, car_flips;
void pal_car_seen(int in)
{
    if (in) {
        car_seen = port.frames | 1;
        car_out_since = 0;
        if (!car_in && car_flips++ < 400)
            port_trace("car: in at frame %lu\n", port.frames);
        car_in = 1;
        return;
    }
    if (!car_in)
        return;
    if (!car_out_since)
        car_out_since = port.frames | 1;
    if (port.frames - car_out_since >= OUT_FRAMES) {
        car_in = 0;
        if (car_flips++ < 400)
            port_trace("car: out at frame %lu\n", port.frames);
    }
}

static int car_remap(void)
{
    return (port_set.driveby || pal_fa_mode()) && car_in && car_seen && port.frames - car_seen < 600;
}

int pal_driveby_dir(int bike)
{
    if (!port_set.driveby)
        return -1;
    u32 h = port.keys_held;
#ifdef CTW_EMU
    h |= emu_keys();
#endif
    h &= ~key_mask;
    int l = !!(h & KEY_L), r = !!(h & KEY_R);
    if (bike && l && r)
        car_side = 1;
    else if (l)
        car_side = 0;                          /* eDriveByDir: 0 left, 1 forward, 2 right */
    else if (r)
        car_side = 2;
    if (!bike && car_side == 1)
        car_side = 2;
    return car_side;
}

/* ---- free aim on ZR (test35, the user's design; the game side is rt.c, h_fa_aim / h_fixed_cannon / h_xhair) -------
 * ZR tapped (not part of ZL+ZR): off -> 1 (crosshair round the player, the C-stick moves it, the camera is the
 * game's); a second tap within FA_DOUBLE VBlanks -> 2 (the C-stick turns the camera as lock+sync, the crosshair
 * ahead); a later tap -> off.  In a vehicle there is one mode (2 counts as 1; getting out goes on with 1).  While
 * it works (rt.c tells: pal_fa_seen) R fires at the crosshair and the game gets neither R nor A on foot (no lock,
 * no auto-aim); in a vehicle R fires and A does what R does (the handbrake).  Menu "Free aim (ZR)" switches it off.
 * Emulator: emufreeaim.txt = mode 1 from frame 18000, emufreeaim2.txt = mode 2. */
#define FA_DOUBLE 20
#define FA_TURN 0x0300                         /* crosshair turn per game update at camera speed 1 (~130 deg/s) */
static int fa_mode;
static u32 fa_tap, fa_seen_at, fa_where;
static void fa_toggle(void)
{
    if (!port_set.freeaim)
        return;
    if (fa_mode == 1 && port.frames - fa_tap < FA_DOUBLE)
        fa_mode = 2;
    else
        fa_mode = fa_mode ? 0 : 1;
    fa_tap = port.frames;
    port_trace("free aim: frame %lu ZR -> mode %d\n", port.frames, fa_mode);
}

int pal_fa_mode(void)
{
#ifdef CTW_EMU
    static int sw = -1;
    if (sw < 0)
        sw = port_switch_off("emufreeaim2.txt") ? 2 : port_switch_off("emufreeaim.txt") ? 1 : 0;
    static int any = -1;
    if (any < 0)
        any = port_switch_off("emufreeaimany.txt") ? 0x100 : 0;   /* the test scene's player has no gun */
    if (sw && port.frames >= 18000 && port_set.freeaim)
        return sw | any;
#endif
    return port_set.freeaim ? fa_mode : 0;
}

/* rt.c, every update in which free aim worked: 1 on foot, 2 in a vehicle */
void pal_fa_seen(int where)
{
    if (where == 2 && fa_mode == 2)
        fa_mode = 1;                           /* (a vehicle has one mode; out of it: mode 1) */
    fa_where = (u32)where;
    fa_seen_at = port.frames | 1;
}

static int fa_active(int where)                /* free aim worked in the last few VBlanks (where: 1 foot, 2 car) */
{
    return pal_fa_mode() && fa_seen_at && port.frames - fa_seen_at < 8 && (!where || fa_where == (u32)where);
}

int pal_fa_stick(s32 *a16, s32 *mag)
{
    float m = sqrtf((float)fa_sx * (float)fa_sx + (float)fa_sy * (float)fa_sy);
    if (m <= 30.f)
        return 0;
    *a16 = (s32)lrintf(atan2f((float)fa_sx, (float)fa_sy) * (65536.f / 6.28318531f)) & 0xFFFF;
    *mag = (s32)lrintf((m > 140.f ? 110.f : m - 30.f) * (4096.f / 110.f));    /* 0 at the dead zone, 4096 full */
    return 1;
}

float pal_aim_speed(void)
{
    return port_set.aim_speed;
}

int pal_fa_fire(void)
{
    u32 h = port.keys_held;
#ifdef CTW_EMU
    h |= emu_keys();
#endif
    return !!(h & (KEY_R | KEY_A));
}

void pal_xhair(int on, float x, float y, float w)
{
    render_xhair(on, x, y, w);
}

/* ZL tapped on its own (not part of ZL+ZR, see pal_present): the next station.  rt.c takes it in the car's update;
 * a tap not taken within 10 VBlanks (on foot, a menu of the game) is forgotten. */
static int radio_tap;
static u32 radio_tap_frame;
int pal_radio_tap(void)
{
    if (!radio_tap)
        return 0;
    radio_tap = 0;
    return port.frames - radio_tap_frame <= 10;
}

u32 pal_keys(void)
{
    u32 held = port.keys_held;
#ifdef CTW_EMU
    held |= emu_keys();
#endif
    held &= ~key_mask;
    if (fa_active(1)) {
        held &= ~(KEY_R | KEY_A);                        /* free aim on foot: rt.c fires; no lock, no auto-aim */
    } else if (car_remap()) {                            /* in a car: "Car shooting: sides", or free aim */
        car_pass_a = 0;
        int fa = (pal_fa_mode() & 3) != 0;
        u32 fire = held & (fa ? KEY_R : (KEY_L | KEY_R)), a = held & KEY_A;
        held &= ~((fa ? 0 : KEY_L) | KEY_R | KEY_A);
        if (fire)
            held |= KEY_A;                               /* L / R (free aim: R): the game's fire button */
        static u32 fire_was, fire_n;                     /* test43: every fire press in a car into trace.txt */
        if (fire && !fire_was && fire_n++ < 500)
            port_trace("car: fire (the game's A) from %s%s at frame %lu, A held %d\n", fire & KEY_L ? "L" : "",
                       fire & KEY_R ? "R" : "", port.frames, !!a);
        fire_was = fire;
        if (a)
            held |= KEY_R;                               /* A: what R does in a car (the handbrake) */
    }
    else if ((held & KEY_A) && car_seen && port.frames - car_seen < 600 && !car_pass_a) {
        car_pass_a = 1;                                  /* test41: A to the game as its A soon after a car */
        port_trace("car: A passed as the game's A at frame %lu (car_in %d, last in-car %lu VBlanks ago, sides %d, "
                   "free aim %d)\n", port.frames, car_in, port.frames - car_seen, port_set.driveby, pal_fa_mode());
    }
    u32 k = held & 0x3FF;
    if (held & KEY_CPAD_RIGHT) k |= KEY_DRIGHT;
    if (held & KEY_CPAD_LEFT)  k |= KEY_DLEFT;
    if (held & KEY_CPAD_UP)    k |= KEY_DUP;
    if (held & KEY_CPAD_DOWN)  k |= KEY_DDOWN;
    return ~k & 0x3FF;                                   /* 0 = pressed */
}

#ifdef CTW_EMU
/* Emulator build: scripted stylus taps, so the game can be driven unattended (the emulator window does not take
 * keys from the test harness).  "Yes" on the auto-save notice, then the middle of the screen every 50 frames. */
/* More taps from sdmc:/3ds/ctw/taps.txt, one "FRAME X Y" per line (DS frame, DS screen coordinates, held for 8
 * frames; they also work after the stylus "rests"): for tests that need a button of the touch screen, e.g. the
 * radio buttons of the in-car HUD (extra radio stations, music.c).  "FRAME X Y X2 Y2 N" is a stroke: the stylus
 * moves from X,Y to X2,Y2 in N frames (strokes that follow each other without a gap are one drag: the hot-wiring
 * screwdriver of a parked car must be slid to the lock and turned). */
static struct { u32 frame; u16 x, y, x2, y2, n; } emu_tap[64];
static int emu_ntap = -1;
static int emu_tap_file(u32 f, u32 *x, u32 *y)
{
    if (emu_ntap < 0) {
        emu_ntap = 0;
        FILE *tf = fopen(PORT_DIR "/taps.txt", "r");
        if (tf) {
            char line[80];
            while (emu_ntap < 64 && fgets(line, sizeof line, tf)) {
                unsigned a, b, c, d = 0, e = 0, n = 0;
                int k = sscanf(line, " %u %u %u %u %u %u", &a, &b, &c, &d, &e, &n);
                if (k < 3)
                    continue;
                if (k < 6 || !n) {
                    d = b;
                    e = c;
                    n = 8;
                }
                emu_tap[emu_ntap].frame = a;
                emu_tap[emu_ntap].x = (u16)(b > 255 ? 255 : b);
                emu_tap[emu_ntap].y = (u16)(c > 191 ? 191 : c);
                emu_tap[emu_ntap].x2 = (u16)(d > 255 ? 255 : d);
                emu_tap[emu_ntap].y2 = (u16)(e > 191 ? 191 : e);
                emu_tap[emu_ntap].n = (u16)n;
                emu_ntap++;
            }
            fclose(tf);
            port_trace("emu: %d scripted taps from taps.txt\n", emu_ntap);
        }
    }
    for (int i = 0; i < emu_ntap; i++)
        if (f >= emu_tap[i].frame && f < emu_tap[i].frame + emu_tap[i].n) {
            s32 t = (s32)(f - emu_tap[i].frame), n = emu_tap[i].n;
            *x = (u32)(emu_tap[i].x + ((s32)emu_tap[i].x2 - emu_tap[i].x) * t / n);
            *y = (u32)(emu_tap[i].y + ((s32)emu_tap[i].y2 - emu_tap[i].y) * t / n);
            return 1;
        }
    return 0;
}

static int emu_touch(u32 *x, u32 *y)
{
    u32 f = port.frames;
    if (emu_tap_file(f, x, y))
        return 1;
    if (f >= emu_tap_end)
        return 0;
    if (f >= 17970 && f < 18030) {                       /* free play: open the PDA (the button in the corner) */
        *x = 14; *y = 8;
        return f >= 18000 && f < 18008;
    }
    if (f < 1700 || f % 50 >= 8)
        return 0;
    if (f < 2300) { *x = 60; *y = 146; } else { *x = 128; *y = 96; }
    return 1;
}
#endif

u32 pal_extkeys(void)
{
    u32 held = port.keys_held, v = 0x7F;                 /* bit 7 = hinge closed: keep it 0 (open) */
#ifdef CTW_EMU
    held |= emu_keys();
#endif
    held &= ~key_mask;
    if (held & KEY_X) v &= ~1u;
    if (held & KEY_Y) v &= ~2u;
    if (held & KEY_TOUCH) v &= ~0x40u;
#ifdef CTW_EMU
    u32 ex, ey;
    if (emu_touch(&ex, &ey)) v &= ~0x40u;
#endif
    return v;
}

int pal_touch(u32 *x, u32 *y)
{
#ifdef CTW_EMU
    if (emu_touch(x, y))
        return 1;
#endif
    if (!(port.keys_held & KEY_TOUCH) || (key_mask & KEY_TOUCH))
        return 0;
    touchPosition t;
    hidTouchRead(&t);
    /* the 320x240 bottom screen shows the DS 256x192 screen scaled by 1.25 */
    u32 tx = (u32)t.px * 4 / 5, ty = (u32)t.py * 4 / 5;
    *x = tx > 255 ? 255 : tx;
    *y = ty > 191 ? 191 : ty;
    return 1;
}

/* ---- ROM and save --------------------------------------------------------------------------------------------- */
void pal_rom_read(u32 src, void *dst, u32 len)
{
    port.rom_reads++;
    port.rom_bytes += len;
    port.sub = SUB_ROM;
    port_game_reading = 1;
    int behind = wr_card;                       /* the writer is at the card: a card read of ours waits for it */
    u32 cc = romcache_card_count();
    int direct = 0;
    u64 t0 = svcGetSystemTick();
    if (!romcache_read(src, dst, len)) {
        direct = 1;
        if (fseek(port.rom, (long)src, SEEK_SET) != 0 || fread(dst, 1, len, port.rom) != len)
            port_log("ROM read failed at %08lX len %lu\n", src, len);
    }
#ifdef CTW_EMU
    else {                                                  /* emulator build: every cached read is checked */
        static u8 chk[0x40000];
        static u32 nchk, nbad;
        if (len <= sizeof chk && fseek(port.rom, (long)src, SEEK_SET) == 0 && fread(chk, 1, len, port.rom) == len) {
            nchk++;
            if (memcmp(chk, dst, len) != 0 && nbad++ < 20)
                port_trace("ROM cache MISMATCH at %08lX len %lu\n", src, len);
            if (nchk % 2000 == 0)
                port_trace("ROM cache check: %lu reads compared, %lu differ\n", nchk, nbad);
        }
    }
#endif
    u64 dt = svcGetSystemTick() - t0;
    port_game_reading = 0;
    rom_ticks += dt;
    rom_all += dt;
    if (dt > rom_max)
        rom_max = dt;
    if (dt > rom_stretch_max)
        rom_stretch_max = dt;
    if (direct || romcache_card_count() != cc) {             /* this read went to the card (or waited for it) */
        game_card_reads++;
        if (behind) {
            behind_n++;
            behind_all++;
            if (dt > behind_max)
                behind_max = dt;
        }
    }
    port.sub = SUB_NONE;
}

void pal_save_read(u32 off, void *dst, u32 len)
{
    if (off + len > PORT_SAVE_SIZE)
        return;
    memcpy(dst, port.save + off, len);
}

void pal_save_write(u32 off, const void *src, u32 len)
{
    if (off + len > PORT_SAVE_SIZE)
        return;
    if (wr_on) {                                            /* the writer thread puts it on the card */
        LightLock_Lock(&wr_lock);
        memcpy(port.save + off, src, len);
        if (off < sv_lo) sv_lo = off;
        if (off + len > sv_hi) sv_hi = off + len;
        LightLock_Unlock(&wr_lock);
        port.save_writes++;
        LightEvent_Signal(&wr_go);
        return;
    }
    memcpy(port.save + off, src, len);
    if (port_save_frozen || port_product) {                 /* (frozen: a save was imported, the game must stop) */
        if (!port_save_frozen)
            port_save_write_range(off, off + len);
        port.save_writes++;
        return;
    }
    FILE *f = fopen(PORT_DIR "/ctw.sav", "r+b");
    if (!f)
        f = fopen(PORT_DIR "/ctw.sav", "w+b");
    if (f) {
        if (fseek(f, 0, SEEK_END) == 0 && ftell(f) < (long)PORT_SAVE_SIZE) {   /* new file: full size first */
            fseek(f, 0, SEEK_SET);
            fwrite(port.save, 1, PORT_SAVE_SIZE, f);
        } else {
            fseek(f, (long)off, SEEK_SET);
            fwrite(port.save + off, 1, len, f);
        }
        fclose(f);
    }
    port.save_writes++;
}

/* ---- graphics ------------------------------------------------------------------------------------------------- */
void pal_vram_remap(void)
{
    port.vram_remaps++;               /* the VRAM windows are fixed RAM (see main.c); textures are re-checked */
    render_vram_changed();
}

/* ---- the geometry thread ---------------------------------------------------------------------------------------
 * Turning the game's 3D commands into triangles (gxc.c: matrices, vertex transforms, lighting) cost 14-18 ms per
 * DS frame in the city - on the game's thread, which then had no time left: the game ran below full speed and
 * its background loader, which only runs while the main thread waits, starved (the map of a new district
 * arrived seconds late, console test10).  On a New 3DS the commands are only stored in a ring here and a third
 * thread on core 3 feeds them to gxc.  The game never reads anything back from the geometry engine (GXSTAT is a
 * constant, the test commands are not used), so the delay is invisible.  Without core 3 gxc runs inline. */
#define GQ_SIZE (1u << 20)                       /* words; an entry = header (kind << 24 | count) + count words */
#define GQ_MASK (GQ_SIZE - 1)
#define GQ_SKIP_BACKLOG 200000u                  /* words waiting when a frame ends: more = drop the next frame,
                                                  * whatever it is (several frames of the heaviest scene; see
                                                  * gq_swap_end) */
#define GQ_MAX_BACKLOG 300000u                   /* the game waits rather than let the 3D fall further behind */
static u32 *gq;
static volatile u32 gq_w, gq_r;                  /* free running; written by the game / by the geometry thread */
typedef struct GxStamp { u32 sw, pos; } GxStamp;
static volatile GxStamp gx_stamp[8];            /* per 3D frame: where its SWAP_BUFFERS was in the ring */
static u32 stamp_last;
static volatile int gq_on, gq_sleeping, gq_quit;
static Thread gq_thread;
static LightEvent gq_event;
static u64 gx_ticks;                             /* time spent in the geometry engine */
static u32 gq_waits;                             /* times the game had to wait for room in the ring */
static u32 gq_dropped;                           /* 3D frames dropped because the geometry thread was behind */
/* Where the game's latest SWAP_BUFFERS port write (the end of a 3D frame's commands) ends in the ring: set on the
 * game thread just before that entry is published.  The geometry thread compares it with its own position
 * (gq_main): ahead of it = the game has finished another whole frame. */
static volatile u32 gq_swap_end;
#define GQ_IS_SWAP(off) ((((off) >> 2) & 0x7F) == 0x50)   /* the command a port offset means, as gx_port() reads it */
static volatile u32 gq_entries;                  /* ring entries processed (the watchdog checks that it moves) */
static u32 gx_block_words, gx_block_calls;       /* display lists sent by DMA (statistics) */

/* An entry's header: 0x5A in the top byte, kind (0 = FIFO words, 1 = port write: offset, word), word count. */
#define GQ_HDR(kind, n) (0x5A000000u | ((u32)(kind) << 20) | (u32)(n))
#define GQ_MAX_ENTRY 0x10000u
static u32 gq_bad;                               /* entries that did not check out (should stay 0) */

/* What the statistics line can not tell about this thread, counted for the whole run and written to trace.txt as
 * one line when the thread stops (port_gx_thread_stop): the time per command word apart for the frames that were
 * built and for the dropped ones (the "gx" figure of the statistics line is the mix of both), the built frame
 * that took longest, and how the words arrive - in display lists, as single words, as port writes.  All of it is
 * written by the geometry thread only; index 0 = built frames, 1 = dropped ones. */
static struct {
    u32 frames[2];
    u64 words[2], ticks[2];                      /* a port write counts as one word, as in port.gx_words */
    u64 worst_ticks;                             /* the built frame that took longest, and its words */
    u32 worst_words;
    u32 late;                                    /* built frames that took longer than two DS frames */
    u32 net_drops;                               /* frames dropped by the word limit alone (GQ_SKIP_BACKLOG) */
    u32 lists, singles, ports;                   /* ring entries: FIFO blocks, single FIFO words, port writes */
    u32 caught_up;                               /* times the thread ran out of work (and went to wait for more) */
} gqs;

static void gq_main(void *arg)
{
    (void)arg;
    u32 doubts = 0;
    u32 seen = 0;                                /* gx_frames_seen() at the last look */
    /* The time in the geometry engine ("gx ... ms" of the statistics) is taken per batch: from the moment the
     * ring is found not empty until it is empty again or a 3D frame ends.  Until test26 the clock was read twice
     * per ring entry - two system calls for every display list and every port write, a thousand and more per 3D
     * frame. */
    u64 t0 = 0;
    int timing = 0;
    u64 f_ticks = 0;                             /* the 3D frame being processed: time and words so far (gqs) */
    u32 f_words = 0;
    int dropping = 0;                            /* ... and whether it is being dropped */
    int worked = 0;                              /* entries processed since the ring was last empty */
    for (;;) {
        u32 r = gq_r, w = gq_w;
        if (r == w) {
            if (timing) {
                u64 d = svcGetSystemTick() - t0;
                gx_ticks += d;
                f_ticks += d;
                timing = 0;
            }
            if (worked) {                        /* ran out of work (also right after a frame end) */
                gqs.caught_up++;
                worked = 0;
            }
            if (gq_quit)
                break;
            gq_sleeping = 1;
            port_barrier();
            if (gq_r == gq_w && !gq_quit)
                LightEvent_WaitTimeout(&gq_event, 2000000LL);    /* a missed wake-up costs 2 ms at most */
            gq_sleeping = 0;
            continue;
        }
        if (!timing) {
            t0 = svcGetSystemTick();
            timing = 1;
        }
        u32 h = gq[r & GQ_MASK], n = h & 0xFFFFF, kind = (h >> 20) & 15;
        /* Never trust the ring blindly: the entry must look like one and lie inside what was published.  If it
         * does not, wait a moment (up to 100 ms) and look again; then give up on the backlog instead of feeding
         * the geometry engine stale words. */
        if ((h >> 24) != 0x5A || kind > 1 || n == 0 || n > GQ_MAX_ENTRY || (kind == 1 && n != 2) || w - r < n + 1) {
            u64 d = svcGetSystemTick() - t0;                     /* the wait below is not geometry time */
            gx_ticks += d;
            f_ticks += d;
            timing = 0;
            if (++doubts < 1000) {
                svcSleepThread(100000);
                continue;
            }
            doubts = 0;
            gq_bad++;
            port_trace("geometry ring: bad entry %08lX at %lu (written %lu); backlog dropped\n", h, r, w);
            gq_r = gq_w;
            port_barrier();
            continue;
        }
        doubts = 0;
        gq_entries++;
        worked = 1;
        r++;
        if (kind) {
            gx_port(gq[r & GQ_MASK], gq[(r + 1) & GQ_MASK]);
            gqs.ports++;
            f_words++;
        } else if (n == 1) {
            /* One word written straight to the GXFIFO register (pal_gx_fifo: the SDK's immediate commands, a
             * word per entry).  gx_fifo_words can do nothing for a block of one word but hand it to the
             * word-by-word decoder, after setting up for a display list; gx_fifo is that decoder (the same
             * result, 151 instead of 167 instructions per word in the engine).  Such entries are not joined
             * into blocks here: a frame that ended inside a joined block (SWAP_BUFFERS through the FIFO) would
             * get its skip decision some words late, and this thread can not know where the commands end.
             * Nor would it pay: in the recorded city frames 30 of 30400 words per 3D frame come this way (the
             * two matrix loads of the SDK; its other immediate commands use the ports, everything drawn is
             * display lists of 70-80 words - the "dl" count of the statistics line agrees with that). */
            gx_fifo(gq[r & GQ_MASK]);
            gqs.singles++;
            f_words++;
        } else {
            u32 at = r & GQ_MASK, first = GQ_SIZE - at;          /* the entry may wrap around the ring */
            if (first > n)
                first = n;
            gx_fifo_words(gq + at, first);
            if (n > first)
                gx_fifo_words(gq, n - first);
            gqs.lists++;
            f_words += n;
        }
        r += n;
        /* a SWAP_BUFFERS in this entry: note where in the ring it was, so the renderer can tell which VBlank the
         * 3D frame belongs to (render.c frame_vblank) */
        u32 sc = gx_swap_count();
        if (sc != stamp_last) {
            stamp_last = sc;
            gx_stamp[sc & 7].pos = r;
            port_barrier();
            gx_stamp[sc & 7].sw = sc;
        }
        gq_r = r;
        /* A frame just ended.  The next one is dropped (its commands only keep the state) when the thread is a
         * whole frame behind: the game has already written the next frame to its end, i.e. a SWAP_BUFFERS entry
         * lies in the part of the ring this thread has not read yet (or is being published this moment: the game
         * sets gq_swap_end first, so it may be up to one port entry, 3 words, past gq_w).  Until test26 the rule
         * was "more than 40000 words waiting" - but one frame of a busy street alone is 52-66 thousand words, so
         * with the thread less than a frame behind every second frame was dropped there (16-20 pictures a second
         * on the bridge).  The word limit stays as a safety net for a stream without SWAP_BUFFERS port writes.
         * Positions run freely (mod 2^32) and the two sides are on different cores: "ahead" is the distance
         * from r, and it only counts within the backlog, so a position from long ago can not look like one
         * ahead.  The game is never held up by the 3D. */
        u32 fs = gx_frames_seen();
        if (fs != seen) {
            u32 ended = fs - seen;                               /* 1 (more: SWAP_BUFFERS inside a display list) */
            seen = fs;
            u32 ahead = gq_swap_end - r;                         /* 0: the SWAP_BUFFERS just processed */
            u32 waiting = gq_w - r;
            int behind = ahead - 1 < waiting + 3;
            /* a small complete frame waiting is still kept (pre-test27 floor of 40000 words): the game writes a frame
             * in a burst of a few ms, so without the floor a thread a little slower than the game dropped every
             * second small frame (review of test27: 17 instead of 26 pictures a second in a two-thread model) */
            int skip = (behind && waiting > 40000u) || waiting > GQ_SKIP_BACKLOG;
            gx_set_skip(skip);
            gq_dropped += (u32)skip;
            u64 d = svcGetSystemTick() - t0;                     /* per frame, so the statistics see it in time */
            gx_ticks += d;
            timing = 0;
            /* the frame that just ended, for the summary in trace.txt */
            f_ticks += d;
            gqs.frames[dropping] += ended;
            gqs.words[dropping] += f_words;
            gqs.ticks[dropping] += f_ticks;
            if (!dropping) {
                if (f_ticks > gqs.worst_ticks) {
                    gqs.worst_ticks = f_ticks;
                    gqs.worst_words = f_words;
                }
                gqs.late += f_ticks > SYSCLOCK_ARM11 / 30;
            }
            gqs.net_drops += (u32)(skip && !behind);
            f_ticks = 0;
            f_words = 0;
            dropping = skip;
        }
    }
}

u32 port_gx_mark(void)
{
    return gq_w;
}

/* times the game waited for room in the ring, never reset (the statistics reset gq_waits: gq_waits_base) */
static u32 gq_waits_base;
static u32 gq_waits_total(void)
{
    return gq_waits_base + gq_waits;
}

/* where in the ring the SWAP_BUFFERS of 3D frame 'sw' was (the end of its entry); 0 = not known */
int port_gx_swap_pos(u32 sw, u32 *pos)
{
    volatile GxStamp *st = &gx_stamp[sw & 7];
    if (!gq_on || st->sw != sw)
        return 0;
    port_barrier();
    *pos = st->pos;
    port_barrier();
    return st->sw == sw;
}

int port_gx_done(u32 mark)
{
    return !gq_on || (s32)(gq_r - mark) >= 0;
}

void port_gx_thread_start(void)
{
    s32 prio = 0x30;
    svcGetThreadPriority(&prio, CUR_THREAD_HANDLE);
    gq = port_big_alloc(GQ_SIZE * 4);
    if (gq) {
        LightEvent_Init(&gq_event, RESET_ONESHOT);
        gq_thread = threadCreate(gq_main, NULL, 0x8000, prio, 3, false);
        gq_on = gq_thread != NULL;
    }
    port_trace("geometry thread on core 3: %s\n", gq_on ? "started" : "not available, running on the game thread");
}

void port_gx_thread_stop(void)
{
    if (!gq_on)
        return;
    gq_quit = 1;
    LightEvent_Signal(&gq_event);
    threadJoin(gq_thread, 2000000000ULL);
    gq_on = 0;
    /* the run's summary (gqs) in one line of at most 255 characters; nanoseconds per command word from ticks per
     * thousand words */
    u32 ns[2];
    for (int i = 0; i < 2; i++)
        ns[i] = gqs.words[i] ? (u32)(gqs.ticks[i] * 1000ull / gqs.words[i] * 1000000ull / SYSCLOCK_ARM11) : 0;
    u32 worst = (u32)(gqs.worst_ticks * 10000ull / SYSCLOCK_ARM11);
    port_trace("gx thread: built %lu frames, %luk words, %lu.%03lu us/word, longest %lu.%lu ms (%lu words), "
               "%lu over 33.3 ms; dropped %lu (%lu by word limit), %lu.%03lu us/word; lists %lu, single words %lu, "
               "port writes %lu, idle %lu\n",
               gqs.frames[0], (u32)(gqs.words[0] / 1000), ns[0] / 1000, ns[0] % 1000, worst / 10, worst % 10,
               gqs.worst_words, gqs.late, gqs.frames[1], gqs.net_drops, ns[1] / 1000, ns[1] % 1000, gqs.lists,
               gqs.singles, gqs.ports, gqs.caught_up);
}

/* room for an entry of 'need' words; the game waits if the geometry thread is far behind, but never silently:
 * a dead or stuck geometry thread ends the run with a message */
static inline u32 gq_reserve(u32 need)
{
    u32 spins = 0;
    while (gq_w - gq_r + need > GQ_MAX_BACKLOG) {
        port.sub = SUB_GXWAIT;
        gq_waits++;
        if (gq_sleeping)
            LightEvent_Signal(&gq_event);
        svcSleepThread(200000);
        port.sub = SUB_NONE;
        if (port.thread_fault)
            port_stop(port.fatal_text);
        if (++spins == 15000) {                            /* 3 seconds */
            port_trace("the geometry thread does not take commands any more\n");
            port_watchdog_details();
            port_stop("the geometry thread stopped responding\n(details in trace.txt)");
        }
    }
    return gq_w;
}

/* publish an entry: first the data must have left this core's write buffer, then the index moves */
static inline void gq_commit(u32 w)
{
    port_barrier();
    gq_w = w;
    port_barrier();
    if (gq_sleeping) {
        port.sub = SUB_GXWAKE;
        LightEvent_Signal(&gq_event);
        port.sub = SUB_NONE;
    }
}

void pal_gx_fifo(u32 word)
{
    port.gx_words++;
    if (!gq_on) {
        u64 t0 = svcGetSystemTick();
        gx_fifo(word);
        gx_ticks += svcGetSystemTick() - t0;
        return;
    }
    u32 w = gq_reserve(2);
    gq[w & GQ_MASK] = GQ_HDR(0, 1);
    gq[(w + 1) & GQ_MASK] = word;
    gq_commit(w + 2);
}

static void gx_block(const u32 *words, u32 count)
{
    gx_block_words += count;
    gx_block_calls++;
    port.gx_words += count;
    if (!gq_on) {
        u64 t0 = svcGetSystemTick();
        gx_fifo_words(words, count);
        gx_ticks += svcGetSystemTick() - t0;
        return;
    }
    while (count) {
        u32 n = count > GQ_MAX_ENTRY ? GQ_MAX_ENTRY : count;
        u32 w = gq_reserve(n + 1);
        gq[w & GQ_MASK] = GQ_HDR(0, n);
        u32 at = (w + 1) & GQ_MASK, first = GQ_SIZE - at;        /* the entry may wrap around the ring */
        if (first > n)
            first = n;
        memcpy(gq + at, words, first * 4);
        if (n > first)
            memcpy(gq, words + first, (n - first) * 4);
        gq_commit(w + 1 + n);
        words += n;
        count -= n;
    }
}

/* PSP cars (hdcars.c): a car model's display list is replaced here, on the game thread, before the ring copy; the
 * game's DMA IRQ flag is already raised (rt.c dma_run), so its chain goes on as on the DS */
void pal_gx_fifo_block(const u32 *words, u32 count)
{
    u32 tail[2], nt = 0;
    int r = hdcars_block(&words, &count, tail, &nt);
    if (r < 0)
        return;                                          /* a later chunk of a replaced list */
    gx_block(words, count);
    if (nt)
        gx_block(tail, nt);
}

void pal_gx_port(u32 off, u32 word)
{
    port.gx_words++;
    if (GQ_IS_SWAP(off))
        hdcars_swap();                /* PSP cars: the per-frame count starts again */
    if (!gq_on) {
        u64 t0 = svcGetSystemTick();
        gx_port(off, word);
        gx_ticks += svcGetSystemTick() - t0;
        return;
    }
    u32 w = gq_reserve(3);
    gq[w & GQ_MASK] = GQ_HDR(1, 2);
    gq[(w + 1) & GQ_MASK] = off;
    gq[(w + 2) & GQ_MASK] = word;
    if (GQ_IS_SWAP(off))
        gq_swap_end = w + 3;          /* before the entry is published: visible no later than the entry (gq_commit) */
    gq_commit(w + 3);
}

/* Everything that can tell where a silent stop is: what the game thread was inside (port.sub), whether it still
 * makes SDK calls / interprets instructions (two samples 300 ms apart), its last SDK calls, the geometry ring. */
void port_watchdog_details(void)
{
    static const char *subs[] = {"-", "data cache flush", "instruction cache flush", "waiting for the geometry thread",
                                 "waking the geometry thread", "ROM read", "waking the render thread", "save write"};
    u32 c0 = rt_dbg_pos, i0 = armi_steps, e0 = gq_entries, f0 = port.code_flushes;
    svcSleepThread(300000000LL);
    u32 sub = port.sub;
    port_trace(" game thread inside: %s; in 300 ms: SDK calls +%lu, interpreted instructions +%lu, ring entries +%lu, "
               "flushes +%lu (total %lu)\n", sub < sizeof subs / sizeof subs[0] ? subs[sub] : "?", rt_dbg_pos - c0,
               armi_steps - i0, gq_entries - e0, port.code_flushes - f0, port.code_flushes);
    port_trace(" geometry ring: written %lu read %lu (waiting %lu), thread %s, sleeping %d; rom reads %lu\n", gq_w, gq_r,
               gq_w - gq_r, gq_on ? "on" : "off", (int)gq_sleeping, port.rom_reads);
    char line[400];
    int n = 0;
    u32 from = rt_dbg_pos > 12 ? rt_dbg_pos - 12 : 0;
    for (u32 i = from; i < rt_dbg_pos && n < 360; i++)
        n += snprintf(line + n, sizeof line - (size_t)n, " %s@%08lX", rt_dbg_name(rt_dbg_ring[i & 63][0]) + 2,
                      rt_dbg_ring[i & 63][1]);
    port_trace(" last SDK calls:%s\n", line);
}

/* a frame boundary: input, system events, statistics */
void pal_ipc_send(u32 word) { snd_fifo(word); }

/* ---- the port menu (test30, menu.c) -----------------------------------------------------------------------------
 * ZL+ZR (or L+R+START+SELECT) no longer stops the game (console test29, the user: a menu on the bottom screen).
 * pal_present notes the press; the menu runs here, right after this VBlank's picture was handed over - by then
 * the game's VBlank handler has uploaded the textures of its new 3D frame, so the still picture the menu keeps
 * redrawing is complete (in pal_present itself a new district's textures would stay black for the whole pause,
 * the test20 problem).  The game thread waits in this loop; the game's clock (pal_ticks) is set back by the time
 * the pause took, so for the game no time has passed at all: no VBlanks to catch up (rt.c), no DS timers jumping,
 * and the stall lines / speed of the statistics do not count the pause either.  Sound: snd_pause (sound.c,
 * music.c).  The watchdog keeps quiet and off HID while port.paused.  Every VBlank a picture of the same DS state
 * is made (render.c: with no new 3D frame the render thread redraws the last one), with the menu over the bottom
 * screen; the settings take effect on that picture at once. */
static volatile int menu_due;
static int combo_was;
#define COMBO_FRAMES 12                          /* test33: ZL and ZR pressed this close together = the menu */

static u64 menu_pause(void)
{
    u64 t0 = svcGetSystemTick();
    u32 st = port.stage, pics = 0, vbl = 0;
    port.paused = 1;
    port_barrier();
    snd_pause(1);
#ifdef CTW_EMU
    emu_pause_n++;
    emu_pause_tick = 0;
#endif
    menu_open();
    hidScanInput();
    u32 prev = hidKeysHeld();                    /* the ZL+ZR that opened it is not a press in the menu */
    u32 raw_last = prev;                         /* the last scan without the emulator's scripted keys */
#ifdef CTW_EMU
    prev |= emu_keys();
#endif
    int r = MENU_STAY;
    const char *stop = NULL;
    while (r == MENU_STAY) {
        port.stage = ST_IDLE;
        if (vbl_event) {
            svcClearEvent(vbl_event);
            svcWaitSynchronization(vbl_event, 50000000LL);
        } else {
            svcSleepThread(16666667LL);
        }
        vbl++;
#ifdef CTW_EMU
        emu_pause_tick++;
#endif
        port.stage = ST_INPUT;
        if (!aptMainLoop()) {
            stop = "system asked the program to close";
            break;
        }
        port_after_apt();
        if (port.thread_fault) {
            stop = port.fatal_text;
            break;
        }
        hidScanInput();
        u32 held = hidKeysHeld();
        raw_last = held;
#ifdef CTW_EMU
        held |= emu_keys();
#endif
        u32 down = held & ~prev;
        prev = held;
        int touched = 0;
        u32 tx = 0, ty = 0;
        if (down & KEY_TOUCH) {
            touchPosition t;
            hidTouchRead(&t);
            tx = (u32)t.px * 4 / 5;                 /* bottom screen 320x240 -> the DS 256x192 of the menu */
            ty = (u32)t.py * 4 / 5;
            touched = 1;
        }
        r = menu_input(down, held, touched, tx, ty);
        if (r != MENU_STAY)
            break;
        port.stage = st;
        if (!render_frame()) {
            stop = render_failure();
            break;
        }
        pics++;
    }
    menu_close();                                /* settings.txt (if changed) while the game still waits */
    u64 d = svcGetSystemTick() - t0;
    u32 ms = (u32)(d * 1000ull / SYSCLOCK_ARM11);
    port_trace("menu: %s after %lu.%03lu s (%lu VBlanks, %lu pictures), frame %lu\n",
               r == MENU_EXIT ? "exit chosen" : stop ? "stopped" : "closed", ms / 1000, ms % 1000, vbl, pics, port.frames);
    port.paused = 0;
    port_barrier();
    if (r == MENU_EXIT)
        port_stop(menu_stop_reason());
    if (stop)
        port_stop(stop);
    /* The game reads the keys of the previous scan (rt_vblank_event: pal_keys before pal_present): that was the
     * scan from before the pause, so keys let go inside the menu (the START of L+R+START+SELECT, the stylus of a
     * touch minigame) reached the game for one frame after it closed (review of test30).  It gets the menu's last
     * scan instead, and what is still held from it is masked until released. */
    port.keys_held = raw_last;
    key_mask = prev;                             /* (pal_present lets them go as they are released) */
    combo_was = 1;
    snd_pause(0);
    d = svcGetSystemTick() - t0;
    port.tick0 += d;                             /* the game's clock: no time has passed */
    port.stat_tick += d;
    if (g_wake)
        g_wake += d;
    port.stage = st;
    return d;
}

/* the picture of this VBlank: woken by rt.c once the game's VBlank handler has uploaded its textures */
void pal_vblank_done(void)
{
    u64 t0 = svcGetSystemTick();
    u32 st = port.stage;
    if (!render_frame())
        port_stop(render_failure());
    if (menu_due) {
        menu_due = 0;
        t0 += menu_pause();                      /* (the pause is not the port's work in the statistics) */
    }
    port.stage = st;
    work_all += svcGetSystemTick() - t0;
}
int pal_snd_alarm(u32 *arg) { return snd_alarm_take(arg); }
int pal_radio_step(int dir, u32 index, u32 vehicle) { return music_radio_step(dir, index, vehicle); }
int pal_vehicle_radio(u32 veh, u32 model, u32 cur, int pending) { return music_vehicle_radio(veh, model, cur, pending); }

/* ---- statistics -----------------------------------------------------------------------------------------------
 * Every 60 DS frames the three lines of the block below are made, as before (the other modules' counters are
 * read and reset every second as they always were).  Until test27 every block went to log.txt; since test28 the
 * default is the short log: one block every 600 frames - the block of the second with the longest game stretch
 * ("game max") of those 10 - and what the 10 seconds had together at the end of its third line ("10 s, frames
 * A-B: ...") and of its second line ("10 s more: ..."):
 *   sums:  3D frames, dropped 3D frames, geometry waits, VBlank time-outs, late stretches, stretches over 40 ms,
 *          ROM reads / KB / ms, code flush ms, game reads behind the writer, pictures skipped, decodes, held 3 and
 *          4+, present late / dropped, sound "empty", music "late", cache misses / KB read / waits;
 *          (more) pictures, same 3D, late starts, geometry wait ms (the render thread waiting for the geometry
 *          engine), tex stale / refused / nomem, bad triangles, present waits / stray / changes, cache hits /
 *          loaded / used, ahead runs, preload used, music starts / blocks;
 *   max:   game max (and its frame), ROM read max, writer max, behind-writer max, armi and gx ms per frame,
 *          picture ms (and its frame), redo ms, display delay; (more) geometry wait ms of one second, sound peak;
 *   min:   (more) linear free;
 *   other: speed min and over the 10 s, idle over the 10 s; lost = the count so far (it never resets).
 * Not aggregated (only in the kept second): averages per picture or per frame (2d/3d/up/draw ms, armi/gx calls and
 * words), SDK and DMA counts, values of the moment (tris, depth, range, players, channels, hot/touched, amb).
 * The other modules' numbers are read back from their text by name (num_after); a name that is not found reads 0.
 * The first 600 frames (start-up, with the writer's 0.5 s rounds) get every block, as before.  A window still
 * open when the program stops (port_log_async_stop) or hangs (the watchdog) is written then ("so far").
 * fulllog.txt: every block, every second, as before.  Event lines (music starts, radio presses) come at once
 * (port_event; in log.txt in the short log only, always in trace.txt). */
void port_event(const char *fmt, ...)
{
    char line[256];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(line, sizeof line, fmt, ap);
    va_end(ap);
    port_trace("%s", line);
    if (!log_full)                              /* fulllog.txt: log.txt exactly as in test27 (trace.txt has them) */
        port_log("event f%lu: %s", port.frames, line);
}

/* the number after 'key' in 's' (x10 when it has one decimal: "12.3" -> 123; "12" -> 120 if tenths, else 12) */
static u32 num_after(const char *s, const char *key, int tenths)
{
    const char *p = strstr(s, key);
    if (!p)
        return 0;
    p += strlen(key);
    u32 v = 0;
    while (*p >= '0' && *p <= '9')
        v = v * 10 + (u32)(*p++ - '0');
    if (!tenths)
        return v;
    v *= 10;
    if (*p == '.' && p[1] >= '0' && p[1] <= '9')
        v += (u32)(p[1] - '0');
    return v;
}

#define SL 1024
static char blk[3][SL], worst[3][SL];          /* this second's block; the one kept for the short log */
static struct {
    u32 n, from, last, worst_gmax;              /* seconds in the window, its first and last frame, game max of 'worst' */
    u64 span, idle;
    u32 speed_min, swaps, drop, wait, timeouts, late, stalls, reads, kb, rom_ms10, flush_ms10, behind;
    u32 gmax, gmax_f, rom_max, wr_max, behind_max, armi_max, gx_max;
    u32 pic_max, pic_f, redo_max, skipped, decodes, held3, held4, plate, pdrop, delay_max;
    u32 empty, mlate, misses, miss_kb, cwaits;
    u32 pics, same3d, lstarts, gxw_ms10, gxw_max, stale, refused, nomem, badtris, pwaits, stray, changes;   /* (more) */
    u32 hits, loaded, used, runs, pre_used, lin_min, peak_max, mstarts, mblocks;
} ag;
static char ag_out[3][SL];                     /* the kept block with the 10 s text (stats_window) */

/* The kept block of the window and what the window had, to log.txt.  'why' = NULL at the end of a window, else
 * the window is still open ("so far": the program stops or hangs).  The watchdog calls this from its own thread
 * while the game thread is stuck: the kept lines are only read here, and never beyond SL ("%.*s"), so a block the
 * game thread was writing when it stopped cannot run past its buffer. */
static void stats_window(const char *why)
{
    u32 sp = ag.span ? (u32)((u64)ag.n * 600ull * SYSCLOCK_ARM11 / ag.span) : 0;
    u32 idle = ag.span ? (u32)(ag.idle * 100 / ag.span) : 0;
    for (int k = 0; k < 3; k++) {
        snprintf(ag_out[k], SL, "%.*s", SL - 1, worst[k]);
        u32 l = (u32)strlen(ag_out[k]);
        if (l && ag_out[k][l - 1] == '\n')
            ag_out[k][--l] = 0;
    }
    u32 l = (u32)strlen(ag_out[1]);
    snprintf(ag_out[1] + l, SL - l, "; 10 s more: pictures %lu same 3D %lu late starts %lu geometry wait %lu.%lums max "
             "%lu.%lu; tex stale %lu refused %lu nomem %lu; bad tris %lu; present waits %lu stray %lu changes %lu; "
             "cache hits %lu loaded %lu used %lu ahead runs %lu preload used %lu; linear free min %lu KB; sound peak "
             "max %lu; music starts %lu blocks %lu", ag.pics, ag.same3d, ag.lstarts, ag.gxw_ms10 / 10, ag.gxw_ms10 % 10,
             ag.gxw_max / 10, ag.gxw_max % 10, ag.stale, ag.refused, ag.nomem, ag.badtris, ag.pwaits, ag.stray,
             ag.changes, ag.hits, ag.loaded, ag.used, ag.runs, ag.pre_used, ag.lin_min == ~0u ? 0 : ag.lin_min,
             ag.peak_max, ag.mstarts, ag.mblocks);
    l = (u32)strlen(ag_out[2]);
    snprintf(ag_out[2] + l, SL - l, "; 10 s, frames %lu-%lu%s%s: speed min %lu.%lu avg %lu.%lu idle %lu%%, 3D +%lu drop %lu "
             "wait %lu timeouts %lu; game max %lu.%lu (frame %lu) late %lu stalls %lu; rom %lu reads %lu KB "
             "%lu.%lums max %lu.%lu; writer max %lu.%lu lost %lu behind %lu max %lu.%lu; flush %lu.%lums; "
             "armi max %lu.%lu gx max %lu.%lu ms; pictures max %lu.%lu ms (frame %lu) redo max %lu.%lu "
             "skipped %lu decodes %lu; held 3:%lu 4+:%lu late %lu dropped %lu delay max %lu; empty %lu "
             "music late %lu; misses %lu (read %lu KB) waits %lu",
             ag.from, ag.last, why ? " so far, " : "", why ? why : "", ag.speed_min / 10, ag.speed_min % 10, sp / 10,
             sp % 10, idle, ag.swaps,
             ag.drop, ag.wait, ag.timeouts, ag.gmax / 10, ag.gmax % 10, ag.gmax_f, ag.late, ag.stalls, ag.reads,
             ag.kb, ag.rom_ms10 / 10, ag.rom_ms10 % 10, ag.rom_max / 10, ag.rom_max % 10, ag.wr_max / 10,
             ag.wr_max % 10, wr_lost, ag.behind, ag.behind_max / 10, ag.behind_max % 10, ag.flush_ms10 / 10,
             ag.flush_ms10 % 10, ag.armi_max / 10, ag.armi_max % 10, ag.gx_max / 10, ag.gx_max % 10,
             ag.pic_max / 10, ag.pic_max % 10, ag.pic_f, ag.redo_max / 10, ag.redo_max % 10, ag.skipped,
             ag.decodes, ag.held3, ag.held4, ag.plate, ag.pdrop, ag.delay_max, ag.empty, ag.mlate, ag.misses,
             ag.miss_kb, ag.cwaits);
    for (int k = 0; k < 3; k++) {
        l = (u32)strlen(ag_out[k]);                 /* every line ends with a newline, cut or not */
        if (l > SL - 2)
            l = SL - 2;
        ag_out[k][l] = '\n';
        ag_out[k][l + 1] = 0;
        port_log("%s", ag_out[k]);
    }
}

/* A window still open: the program stops (port_log_async_stop, game thread) or the game hangs (the watchdog). */
static void port_stats_flush(const char *why)
{
    if (!log_full && ag.n) {
        stats_window(why);
        ag.n = 0;                               /* written once: a later flush must not repeat it (review of test28) */
    }
}
#define AGMAX(f, v) do { if ((v) > ag.f) ag.f = (v); } while (0)

static void stats_second(void)
{
    u64 now = svcGetSystemTick();
    u64 span = now - port.stat_tick;
    u32 busy = span ? (u32)(100 - port.idle_ticks * 100 / span) : 0;
    u32 fps10 = span ? (u32)(600ull * SYSCLOCK_ARM11 / span) : 0;
    u32 swaps = gx_swap_count();
    static char rs[640];
    if (!ag.n) {                                /* a new 10-second window */
        ag.from = port.frames - 59;
        ag.speed_min = ~0u;
        ag.lin_min = ~0u;
    }
    render_stats(rs, sizeof rs);
    /* "speed": DS frames per second of real time (59.8 = full speed); "3D +n": new 3D frames in these 60;
     * "sdk/armi": SDK calls and interpreted function calls in these 60 frames */
    static u32 last_hle, last_armi, last_reads;
    static u64 last_bytes;
    /* "dl": display lists sent by DMA in these 60 frames (calls/words) and the renderer's state and
     * suspend flag (cRenderer at 0x027E019C: +8, +0xCF) */
    /* per DS frame (ms): "armi" = interpreted functions on the game thread (calls, time, instructions in
     * thousands); "gx" = the geometry engine (thousand words, time on its own thread; "wait" = times the game
     * had to wait for it); "dl" = display lists sent by DMA */
    static u32 last_gxw, last_steps;
    static u64 last_armi_t;
    u32 armi_ms10 = (u32)((rt_dbg_armi_ticks - last_armi_t) * 10000ull / 67027964ull / 60);
    u32 gx_ms10 = (u32)(gx_ticks * 10000ull / SYSCLOCK_ARM11 / 60);
    char hds[80];                                   /* PSP cars: "hd X.Y/frame max M skipped S" (hdcars.c) */
    hdcars_stats(hds, sizeof hds);
    snprintf(blk[0], SL, "frame %lu speed %lu.%lu idle %lu%% 3D %lu (+%lu) rom %lu/%luKB flush %lu sdk %lu armi %lu %lu.%lums ins %luk "
             "gx %luk %lu.%lums wait %lu drop %lu bad %lu dl %lu %s; %s\n",
             port.frames, fps10 / 10, fps10 % 10, 100 - busy, swaps, swaps - port.last_swaps, port.rom_reads,
             (u32)(port.rom_bytes >> 10), port.code_flushes, rt_dbg_pos - last_hle,
             rt_dbg_armi_calls - last_armi, armi_ms10 / 10, armi_ms10 % 10, (armi_steps - last_steps) / 60000,
             (port.gx_words - last_gxw) / 60000, gx_ms10 / 10, gx_ms10 % 10, gq_waits, gq_dropped, gq_bad, gx_block_calls, hds, rs);
    u32 pic = 0;
    {   /* "pictures N skipped S, X.Y ms each" */
        const char *p = strstr(rs, "skipped ");
        u32 sk = 0, a = 0, d = 0;
        if (p && sscanf(p, "skipped %lu, %lu.%lu ms each", &sk, &a, &d) == 3)
            pic = a * 10 + d;
        ag.skipped += sk;
    }
    u32 redo = num_after(rs, "(redo ", 1);
    ag.decodes += num_after(rs, "decodes ", 0);
    ag.pics += num_after(rs, "pictures ", 0);
    {
        const char *b = strstr(rs, "lines ");           /* "lines N bad B": triangles the renderer refused */
        ag.badtris += b ? num_after(b, " bad ", 0) : 0;
        const char *lf = strstr(rs, "linear free ");
        u32 lin = num_after(rs, "linear free ", 0);
        if (lf && lin < ag.lin_min)
            ag.lin_min = lin;
    }
    char snd[400];
    snd_stats(snd, sizeof snd);
#define MS10T(t) ((u32)((t) * 10000ull / SYSCLOCK_ARM11))
    u32 rt = MS10T(rom_ticks), rmx = MS10T(rom_max), gmx = MS10T(g_busy_max), bmx = MS10T(behind_max);
    /* "game max": longest stretch of game work without a wait (ms), "late": stretches over one frame;
     * "rom": time in ROM reads in these 60 frames, longest read; "writer": longest SD write of the log thread;
     * (test28) "game reads behind writer": game ROM reads at the card that started while the writer was inside a
     * card request, the longest of them; writer rounds (forced: no quiet moment for 60 s or a ring half full) so
     * far; stretches over 40 ms in these 60 frames */
    u32 fl = MS10T(flush_ticks);
    snprintf(blk[1], SL, "  %s; vsync %lu timeouts %lu; game max %lu.%lu late %lu; rom %lu.%lums max %lu.%lu; writer max %lu.%lu "
             "lost %lu; code flush %lu.%lums; game reads behind writer %lu max %lu.%lu ms, writer rounds %lu forced %lu; "
             "stalls over 40 ms %lu\n", snd, vbl_hits, vbl_timeouts, gmx / 10, gmx % 10, g_late, rt / 10, rt % 10,
             rmx / 10, rmx % 10, wr_max_ms10 / 10, wr_max_ms10 % 10, wr_lost, fl / 10, fl % 10, behind_n, bmx / 10,
             bmx % 10, wr_rounds, wr_forced, stall_n);
#undef MS10T
    ag.empty += num_after(snd, "empty ", 0);
    {
        u32 pk = num_after(snd, "peak ", 0);
        AGMAX(peak_max, pk);
    }
    {
        const char *m = strstr(snd, "music ");
        ag.mlate += m ? num_after(m, "late ", 0) : 0;
        ag.mstarts += m ? num_after(m, "starts ", 0) : 0;
        ag.mblocks += m ? num_after(m, "blocks ", 0) : 0;
    }
    romcache_stats(rs, sizeof rs);
    ag.misses += num_after(rs, "misses ", 0);
    ag.miss_kb += num_after(rs, "(read ", 0);
    ag.cwaits += num_after(rs, "waits ", 0);
    ag.hits += num_after(rs, "hits ", 0);
    ag.loaded += num_after(rs, "loaded ", 0);
    ag.used += num_after(rs, " used ", 0);              /* the first: "loaded N used M" */
    ag.runs += num_after(rs, "ahead runs ", 0);
    {
        const char *pu = strstr(rs, "preload ");
        ag.pre_used += pu ? num_after(pu, " used ", 0) : 0;
    }
    char ps[300];
    render_pace_stats(ps, sizeof ps);
    {
        const char *h = strstr(ps, "held 1:");
        u32 h1, h2, h3, h4, lt, dr;
        if (h && sscanf(h, "held 1:%lu 2:%lu 3:%lu 4+:%lu) late %lu dropped %lu", &h1, &h2, &h3, &h4, &lt, &dr) == 6) {
            ag.held3 += h3;
            ag.held4 += h4;
            ag.plate += lt;
            ag.pdrop += dr;
        }
        u32 dl = num_after(ps, "delay ", 0);
        AGMAX(delay_max, dl);
        ag.stale += num_after(ps, "stale ", 0);
        ag.refused += num_after(ps, "refused ", 0);
        ag.nomem += num_after(ps, "nomem ", 0);
        ag.same3d += num_after(ps, "same 3D ", 0);
        ag.lstarts += num_after(ps, "late starts ", 0);
        u32 gw = num_after(ps, "geometry wait ", 1);
        ag.gxw_ms10 += gw;
        AGMAX(gxw_max, gw);
        ag.pwaits += num_after(ps, " waits ", 0);         /* present: "dropped N waits W stray S" */
        ag.stray += num_after(ps, "stray ", 0);
        ag.changes += num_after(ps, "changes ", 0);
    }
    snprintf(blk[2], SL, "  %s; %s\n", rs, ps);
    /* the 10-second window */
    ag.n++;
    ag.last = port.frames;
    ag.span += span;
    ag.idle += port.idle_ticks;
    if (fps10 < ag.speed_min)
        ag.speed_min = fps10;
    ag.swaps += swaps - port.last_swaps;
    ag.drop += gq_dropped;
    ag.wait += gq_waits;
    ag.timeouts += vbl_timeouts;
    ag.late += g_late;
    ag.stalls += stall_n;
    ag.reads += port.rom_reads - last_reads;
    ag.kb += (u32)((port.rom_bytes - last_bytes) >> 10);
    ag.rom_ms10 += rt;
    ag.flush_ms10 += fl;
    ag.behind += behind_n;
    if (gmx > ag.gmax || ag.n == 1) {
        ag.gmax = gmx;
        ag.gmax_f = port.frames;
    }
    AGMAX(rom_max, rmx);
    AGMAX(wr_max, wr_max_ms10);
    AGMAX(behind_max, bmx);
    AGMAX(armi_max, armi_ms10);
    AGMAX(gx_max, gx_ms10);
    if (pic > ag.pic_max || ag.n == 1) {
        ag.pic_max = pic;
        ag.pic_f = port.frames;
    }
    AGMAX(redo_max, redo);
    if (log_full || port.frames <= 600) {          /* every second (fulllog.txt; the first 600 frames always) */
        port_log("%s", blk[0]);
        port_log("%s", blk[1]);
        port_log("%s", blk[2]);
        memset(&ag, 0, sizeof ag);
    } else {
        if (ag.n == 1 || gmx >= ag.worst_gmax) {    /* the second with the longest game stretch (the latest of equals) */
            ag.worst_gmax = gmx;
            memcpy(worst, blk, sizeof worst);
        }
        if (port.frames % 600 == 0) {
            stats_window(NULL);
            memset(&ag, 0, sizeof ag);
        }
    }
    flush_ticks = 0;
    vbl_hits = vbl_timeouts = 0;
    rom_ticks = rom_max = 0;
    g_busy_max = 0;
    g_late = 0;
    wr_max_ms10 = 0;
    behind_n = 0;
    behind_max = 0;
    stall_n = 0;
    gq_waits_base += gq_waits;
    gq_waits = gq_dropped = 0;
    last_gxw = port.gx_words;
    last_steps = armi_steps;
    last_armi_t = rt_dbg_armi_ticks;
    last_reads = port.rom_reads;
    last_bytes = port.rom_bytes;
    gx_ticks = 0;
    gx_block_calls = gx_block_words = 0;
    last_hle = rt_dbg_pos;
    last_armi = rt_dbg_armi_calls;
    rt_dbg_vcount[0] = rt_dbg_vcount[1] = rt_dbg_vcount[2] = rt_dbg_vcount[3] = 0;
#ifdef CTW_EMU
    if (port.frames >= 8500 && port.frames <= 9800) {     /* what is the game doing while the map is missing? */
        char line[600];
        int n = 0;
        u32 from = rt_dbg_pos > 40 ? rt_dbg_pos - 40 : 0;
        for (u32 i = from; i < rt_dbg_pos && n < 560; i++)
            n += snprintf(line + n, sizeof line - (size_t)n, " %s@%08lX", rt_dbg_name(rt_dbg_ring[i & 63][0]) + 2,
                          rt_dbg_ring[i & 63][1]);
        port_log(" calls:%s\n", line);
        /* the map loader's state: cRenderWorld 0x021E4BD8 (loading list +0x12C), cResourceManager 0x021726E0
         * (requests +0xD8, current +0xD4, completed +0xE0), cRenderer 0x027E019C (upload queue +0xB4) */
        u32 rw = 0x021E4BD8u + 0x12C, rm = 0x021726E0u, nl = 0, nq = 0, nc = 0, nu = 0;
        char sec[200];
        int m = 0;
        sec[0] = 0;
        for (u32 q = *(u32 *)rw; q != rw && q >= 0x02000000u && q < 0x02400000u && nl < 40; q = *(u32 *)q, nl++)
            if (nl < 6)
                m += snprintf(sec + m, sizeof sec - (size_t)m, " [res %04X sub %u st %u at %u,%u]", *(u16 *)(q + 8),
                              *(u8 *)(q + 10), *(u8 *)(q + 11), *(u8 *)(q + 12), *(u8 *)(q + 13));
        for (u32 q = *(u32 *)(rm + 0xD8); q != rm + 0xD8 && q >= 0x02000000u && q < 0x02400000u && nq < 99; q = *(u32 *)q)
            nq++;
        for (u32 q = *(u32 *)(rm + 0xE0); q != rm + 0xE0 && q >= 0x02000000u && q < 0x02400000u && nc < 99; q = *(u32 *)q)
            nc++;
        for (u32 q = *(u32 *)(0x027E019Cu + 0xB4); q >= 0x02000000u && q < 0x02800000u && nu < 99; q = *(u32 *)q)
            nu++;
        port_log(" loader: flag %lu, sectors loading %lu%s; requests %lu current %08lX completed %lu; uploads %lu\n",
                 *(u32 *)0x021E3120u, nl, sec, nq, *(u32 *)(rm + 0xD4), nc, nu);
        {   /* the streaming centre, the 3x3 sector slots and the camera (as cRenderWorld::ProcessVisibility) */
            u32 w = 0x021E4BD8u, idx = *(u32 *)0x027E06F4u, base = idx < 8 ? *(u32 *)(0x027E06F8u + idx * 4) : 0;
            u32 cam = base >= 0x02000000u && base < 0x02800000u ? *(u32 *)(base + 0xDE8) : 0;
            char sl[160];
            int k = 0;
            for (int i = 0; i < 9; i++)
                k += snprintf(sl + k, sizeof sl - (size_t)k, " %u:%u,%u", *(u8 *)(w + 0x98 + i * 16 + 11),
                              *(u8 *)(w + 0x98 + i * 16 + 12), *(u8 *)(w + 0x98 + i * 16 + 13));
            port_log(" world: centre %ld,%ld slots%s; view %lu cam %08lX pos %08lX %08lX %08lX\n", *(s32 *)(w + 0x134),
                     *(s32 *)(w + 0x138), sl, idx, cam, cam ? *(u32 *)(cam + 0xB4) : 0, cam ? *(u32 *)(cam + 0xB8) : 0,
                     cam ? *(u32 *)(cam + 0xBC) : 0);
        }
    }
#endif
    static u32 stall_swaps = ~0u, still_n;
    if (swaps == stall_swaps && swaps > 2) {             /* no new 3D frame for a second: what is the game doing? */
        if (still_n++ % 5 == 0) {
            char line[400];
            int n = 0;
            u32 from = rt_dbg_pos > 14 ? rt_dbg_pos - 14 : 0;
            for (u32 i = from; i < rt_dbg_pos && n < 360; i++)
                n += snprintf(line + n, sizeof line - (size_t)n, " %s@%08lX", rt_dbg_name(rt_dbg_ring[i & 63][0]) + 2,
                              rt_dbg_ring[i & 63][1]);
            port_log(" no new 3D frame; %lu SDK calls so far, last:%s\n", rt_dbg_pos, line);
        }
    } else {
        still_n = 0;
    }
    stall_swaps = swaps;
    port.render_ticks = 0;
    port.last_swaps = swaps;
    port.stat_tick = now;
    port.idle_ticks = 0;
}
#undef AGMAX
#undef SL

#ifdef CTW_EMU
/* Emulator build, switch emurain.txt: weather forced from a DS frame on, so the rain (black streaks on the console
 * in test22, black because the port did not do the DS fog) can be looked at without waiting for it in the game.
 * The file may hold "WEATHER FRAME" (default: the weather with the most rain at the current hour, frame 9600: the
 * scripted route is on foot by then).  cTimeCycle (0x021EE314, disassembly of cTimeCycle::Process /
 * InitInterpolators / ForceWeather): +0x188C time of day in hours 20.12 (24.0 = 0x18000, +2 per Process), +0x1898
 * weather of this hour, +0x189C of the next, +0x18A8 forced weather (8 = none); per weather and hour one byte at
 * +0x11C8 fog start (DS fog table entries), +0x1288 fog density (entries the ramp to full takes), +0x1348 rain;
 * the interpolators (value << 15 in the top 20 bits) at +4 * index: 0x1A fog start +0x68, 0x1B density +0x6C,
 * 0x1C rain +0x70.  The weather is only read again at the change of the hour (InitInterpolators), so the clock is
 * set once to just before the next hour. */
#define TC_BASE 0x021EE314u
#define TC_U32(o) (*(volatile u32 *)(TC_BASE + (o)))
#define TC_U8(o) (*(volatile u8 *)(TC_BASE + (o)))
static void emu_weather(void)
{
    static int on = -1;
    static u32 wf = 99, from = 9600;
    if (on < 0) {
        FILE *f = fopen(PORT_DIR "/emurain.txt", "r");
        on = f != NULL;
        if (f) {
            unsigned a, b;
            int k = fscanf(f, "%u %u", &a, &b);
            if (k >= 1) wf = a;
            if (k >= 2) from = b;
            fclose(f);
            port_trace("emu: emurain.txt: weather %lu from frame %lu\n", wf, from);
        }
    }
    if (!on || port.frames < from)
        return;
    u32 t = TC_U32(0x188C), hour = t >> 12;
    if (hour > 23)
        return;                                             /* not set up (yet) */
    if (port.frames == from) {
        u32 best = 0, most = 0;
        for (u32 w = 0; w < 8; w++) {
            char line[200];
            int n = snprintf(line, sizeof line, "emu weather %lu (hour %lu): start/density/rain", w, hour);
            for (u32 h = 0; h < 24 && n < (int)sizeof line - 12; h += 3)
                n += snprintf(line + n, sizeof line - (u32)n, " %u/%u/%u", TC_U8(0x11C8 + w * 0x18 + h),
                              TC_U8(0x1288 + w * 0x18 + h), TC_U8(0x1348 + w * 0x18 + h));
            port_trace("%s\n", line);
            if (TC_U8(0x1348 + w * 0x18 + hour) > most) {
                most = TC_U8(0x1348 + w * 0x18 + hour);
                best = w;
            }
        }
        if (wf > 7)
            wf = best;
        port_trace("emu weather: was %lu next %lu forced %lu, now %lu; time %05lX\n", TC_U32(0x1898), TC_U32(0x189C),
                   TC_U32(0x18A8), wf, t);
        TC_U32(0x188C) = ((hour + 1) << 12) - 1;            /* the next Process changes the hour */
    }
    TC_U32(0x1898) = wf;
    TC_U32(0x189C) = wf;
    TC_U32(0x18A8) = wf;
    if ((port.frames - from) % 600 == 30)
        port_trace("emu weather f%lu: time %05lX weather %lu/%lu, fog start %lu.%03lu density %lu.%03lu rain %lu\n",
                   port.frames, TC_U32(0x188C), TC_U32(0x1898), TC_U32(0x189C), TC_U32(0x68) >> 27,
                   ((TC_U32(0x68) >> 15) & 0xFFF) * 1000 / 4096, TC_U32(0x6C) >> 27,
                   ((TC_U32(0x6C) >> 15) & 0xFFF) * 1000 / 4096, (u32)TC_U8(0x73) >> 3);
}
#endif

void pal_present(void)
{
    u64 t_in = svcGetSystemTick();
    port.frames++;
#ifdef CTW_EMU
    emu_weather();
    {   /* emuautosave.txt (test48): the game's autosave at DS frame 18600 - cPda's "autosave pending" byte
         * (Gui::cPda 0x021E1A3C +0xD36, read by cPda::Process 0x0205106A, which calls SaveGameImpl::QuickSave), so
         * the async save path (the console's spinning save icon, rt.c card_done) runs in the rig.  The rig's save
         * has autosave on (0x021F114C bit 26).  Keys: none after the start taps (a keys file "17950 0 0"). */
        static int as = -1;
        if (as < 0)
            as = port_switch_off("emuautosave.txt");
        if (as && port.frames == 18600) {
            *(volatile u8 *)(0x021E1A3Cu + 0xD36) = 1;
            port_trace("emu: autosave requested at frame %lu\n", port.frames);
        }
    }
#endif
    snd_frame();
    port.stage = ST_INPUT;
    if (!aptMainLoop())
        port_stop("system asked the program to close");
#ifdef CTW_EMU
    {   /* fakehome.txt (test36): at DS frame 6000 what the HOME menu does to us - our hook, citro3d's (render queue
         * done, VBlank callbacks off), 2 s away, citro3d's restore (its own VBlank callbacks), our restore */
        static int fh = -1;
        if (fh < 0)
            fh = port_switch_off("fakehome.txt");
        if (fh && port.frames == 6000) {
            extern void C3Di_RenderQueueWaitDone(void), C3Di_RenderQueueDisableVBlank(void), C3Di_RenderQueueEnableVBlank(void);
            apt_hook(APTHOOK_ONSUSPEND, NULL);
            C3Di_RenderQueueWaitDone();
            C3Di_RenderQueueDisableVBlank();
            svcSleepThread(2000000000LL);
            C3Di_RenderQueueEnableVBlank();
            apt_hook(APTHOOK_ONRESTORE, NULL);
        }
    }
#endif
    port_after_apt();
    hidScanInput();
    port.keys_held = hidKeysHeld();
    {
        u32 all = port.keys_held;
#ifdef CTW_EMU
        all |= emu_keys();
#endif
        key_mask &= all;                         /* keys held over from the menu: free again once released */
        /* test33: ZL alone = the next station and ZR+A = drive-by to the left, so ZL+ZR opens the menu only when
         * the two go down together (within COMBO_FRAMES of each other): ZL pressed while ZR is held for shooting
         * changes the station.  The watchdog's emergency exit still takes them held in any order. */
        static u32 zl_from, zr_from;
        static int zl_was, zr_was, zl_combo;
        u32 free = all & ~key_mask;
        int zl = !!(free & KEY_ZL), zr = !!(free & KEY_ZR);
        if (zl && !zl_was)
            zl_from = port.frames;
        if (zr && !zr_was)
            zr_from = port.frames;
        int both = zl && zr && (zl_from > zr_from ? zl_from - zr_from : zr_from - zl_from) <= COMBO_FRAMES;
        if (both)
            zl_combo = 1;
        static int zr_combo;
        if (both)
            zr_combo = 1;
        if (!zr && zr_was) {                     /* ZR let go: a tap = free aim (test35) */
            if (!zr_combo && port.frames - zr_from <= 40)
                fa_toggle();
            zr_combo = 0;
        }
        if (!zl && zl_was) {                     /* ZL let go: a tap if it was short and not part of ZL+ZR */
            if (!zl_combo && port.frames - zl_from <= 40) {
                radio_tap = 1;
                radio_tap_frame = port.frames;
                port_trace("radio: ZL tap at frame %lu\n", port.frames);
            }
            zl_combo = 0;
        }
        zl_was = zl;
        zr_was = zr;
        int combo = both || (all & (KEY_START | KEY_SELECT | KEY_L | KEY_R)) == (KEY_START | KEY_SELECT | KEY_L | KEY_R);
        if (combo && !combo_was) {               /* a new press: held on from the menu it does not count */
            if (!menu_enabled())
                port_stop("exit buttons pressed (ZL+ZR)");
            menu_due = 1;                        /* after this VBlank's picture (pal_vblank_done) */
            port_trace("menu: ZL+ZR at frame %lu\n", port.frames);
        }
        combo_was = combo;
    }
    cam_input_step();
    if (port.thread_fault)
        port_stop(port.fatal_text);
    port.stage = ST_GAME;
    if (port.frames <= 30 || port.frames % 600 == 0)
        port_trace("frame %lu done, 3D frames %lu, tris %d\n", port.frames, gx_swap_count(),
                   gx_frame() ? gx_frame()->ntris : 0);
    if (port.frames % 60 == 0)
        stats_second();
    work_all += svcGetSystemTick() - t_in;
}

/* ---- misc ----------------------------------------------------------------------------------------------------- */
void pal_log(const char *msg, u32 a, u32 b)
{
    port_log("rt: %s %08lX %08lX\n", msg, a, b);
}

/* ---- instruction cache -----------------------------------------------------------------------------------------
 * After the game loads or rewrites code the instruction cache of the game's core must be invalidated; that needs
 * kernel mode.  History on the console:
 *  - test2..test10: svcBackdoor(k_icache_invalidate): thousands of calls fine, then one crash - svcBackdoor runs
 *    the function ON THE USER STACK and an interrupt arrived in that window (test10, render thread on core 2).
 *  - test11: Luma svcInvalidateInstructionCacheRange (0x93): the kernel carries it out on every core by virtual
 *    address; a core in another process (`hid` on core 3) took a data abort.
 *  - test12: Luma svcInvalidateEntireInstructionCache (0x94) only: three runs, three hangs of the game thread at
 *    moments where code is flushed, with the other two threads busy.  Whatever the kernel does there across
 *    cores, it does not mix with our threads.
 * So: nothing that involves other cores.  The game's code only ever runs on the game thread's core, and the
 * same three coprocessor operations as in test2..test10 are done locally - through Luma's svcCustomBackdoor
 * (0x80), which runs a function in kernel mode ON THE KERNEL STACK (no interrupt hazard).  Its presence is
 * checked once with a function that returns a magic number; without it svcBackdoor is used with the interrupts
 * masked from the first instruction until the kernel returns to user mode.
 * The data cache is cleaned with the official svcFlushProcessDataCache as in every build since test2, and, as
 * in those builds, after every ROM read (no guessing which reads are code). */
#define K_PROBE_MAGIC 0x1CACE0DEu

__attribute__((naked)) static s32 k_probe(void)
{
    __asm__("ldr r0, =0x1CACE0DE\n bx lr\n .ltorg");
}

__attribute__((naked)) static s32 k_icache_invalidate(void)             /* kernel stack: interrupts may come back */
{
    __asm__("mrs r1, cpsr\n"
            "cpsid aif\n"
            "mov r0, #0\n"
            "mcr p15, 0, r0, c7, c5, 0\n"               /* invalidate the entire instruction cache (this core) */
            "mcr p15, 0, r0, c7, c5, 6\n"               /* flush the branch target cache */
            "mcr p15, 0, r0, c7, c10, 4\n"              /* data synchronization barrier */
            "mcr p15, 0, r0, c7, c5, 4\n"               /* flush prefetch buffer */
            "msr cpsr_c, r1\n"
            "mov r0, #0\n"
            "bx lr");
}

#ifndef CTW_EMU
__attribute__((naked)) static s32 k_icache_invalidate_masked(void)      /* user stack: stay masked until user mode */
{
    __asm__("cpsid aif\n"
            "mov r0, #0\n"
            "mcr p15, 0, r0, c7, c5, 0\n"
            "mcr p15, 0, r0, c7, c5, 6\n"
            "mcr p15, 0, r0, c7, c10, 4\n"
            "mcr p15, 0, r0, c7, c5, 4\n"
            "bx lr");
}
#endif

__attribute__((naked)) static Result svc_custom_backdoor(s32 (*func)(void))
{
    __asm__("svc 0x80\n bx lr");
}

#ifdef CTW_EMU
/* Azahar cannot run kernel-mode code; it implements Luma's 0x94 for its recompiler cache (one address space,
 * nothing can go wrong across cores there) */
__attribute__((naked)) static void svc_invalidate_icache(void)
{
    __asm__("svc 0x94\n bx lr");
}
#endif

static int icache_mode = -1;         /* 1: svcCustomBackdoor, 0: svcBackdoor with interrupts masked */

/* once, before the first code flush */
void port_icache_setup(void)
{
#ifdef CTW_EMU
    icache_mode = 1;
    (void)k_probe;
    (void)k_icache_invalidate;
    (void)svc_custom_backdoor;
#else
    Result r = svc_custom_backdoor(k_probe);
    icache_mode = (u32)r == K_PROBE_MAGIC;
    port_trace("instruction cache: %s (probe %08lX)\n",
               icache_mode ? "local, svcCustomBackdoor (kernel stack)" : "local, svcBackdoor with interrupts masked",
               (u32)r);
#endif
}

void pal_code_written(u32 addr, u32 len)
{
    u64 t0 = svcGetSystemTick();
    port.sub = SUB_DCACHE;
    svcFlushProcessDataCache(port.self, addr, len);
    port.sub = SUB_ICACHE;
#ifdef CTW_EMU
    svc_invalidate_icache();
#else
    if (icache_mode == 1)
        svc_custom_backdoor(k_icache_invalidate);
    else
        svcBackdoor(k_icache_invalidate_masked);
#endif
    port.sub = SUB_NONE;
    port.code_flushes++;
    u64 d = svcGetSystemTick() - t0;
    flush_ticks += d;
    flush_all += d;
}

u32 pal_rtc(u32 what)
{
    time_t t = time(NULL);
    struct tm *tm = gmtime(&t);           /* osGetTime-based libctru time() is already local time */
    switch (what) {
    case 0: return (u32)(tm->tm_year - 100);
    case 1: return (u32)(tm->tm_mon + 1);
    case 2: return (u32)tm->tm_mday;
    case 3: return (u32)tm->tm_wday;
    case 4: return (u32)tm->tm_hour;
    case 5: return (u32)tm->tm_min;
    default: return (u32)tm->tm_sec;
    }
}

void armi_fatal(const char *what, u32 pc, u32 opcode)
{
    port_log("armi fatal: %s at %08lX op %08lX\n", what, pc, opcode);
    snprintf(port.fatal_text, sizeof port.fatal_text, "interpreter: %s\nat %08lX op %08lX", what, pc, opcode);
    port_stop(port.fatal_text);
}
