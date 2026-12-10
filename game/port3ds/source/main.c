/* main.c - loader of the 3DS port: owns the DS address range, loads the prepared image (romfs:/ctw_prep.bin, made
 * by tools/mkimg.py) and the ROM (sdmc:/3ds/ctw/ctw.nds), sets up the hardware windows and starts the original
 * ARM9 code through rt_boot().  rt_boot never returns; leaving the game is a longjmp back here (port_stop). */
#include <3ds.h>
#include <malloc.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include "rt.h"
#include "gxc.h"
#include "port.h"
#include "render.h"
#include "sound.h"
#include "romcache.h"
#include "present.h"
#include "splash.h"
#include <stdarg.h>
/* test30: the build's identity in the first log line, so every console log names the commit it came from.
 * gitinfo.h is written by tools/rebuild_all.py (build.sh); a plain "make" without it says "unknown". */
#if __has_include("gitinfo.h")
#include "gitinfo.h"
#else
#define CTW_GIT "unknown"
#define CTW_GIT_DIRTY 0
#define CTW_BUILD_DATE "?"
#endif
#define CTW_BUILD_ID CTW_GIT "%s, built " CTW_BUILD_DATE
#include "menu.h"
#include "hdcars.h"

extern char __dsram_start[], __dsram_end[];

#define DS_BASE 0x01FF8000u
#define FUCKUP_ADDR 0x0203483Cu          /* the game's tamper/fatal trap */

static void show(void) { gfxFlushBuffers(); gfxSwapBuffers(); gspWaitForVBlank(); }

/* test33: the boot screen (splash.c) holds both screens until the game starts.  While it is up there is no text
 * console: a message goes to log.txt and into a small ring; an early error (no ROM, no image, ROM check) first
 * hands the top screen to the console (to_console), which prints the ring, so the user reads what happened. */
static int con_up;                                  /* the text console owns the top screen */
#define SAY_RING 16
static char say_ring[SAY_RING][128];
static u32 say_n;

static void say(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void say(const char *fmt, ...)
{
    char line[512];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(line, sizeof line, fmt, ap);
    va_end(ap);
    port_log("%s", line);
    if (con_up) {
        printf("%s", line);
        show();
    } else {
        char *r = say_ring[say_n++ % SAY_RING];      /* (a longer line is cut: the full one is in log.txt) */
        size_t n = strlen(line);
        if (n > sizeof say_ring[0] - 1)
            n = sizeof say_ring[0] - 1;
        memcpy(r, line, n);
        r[n] = 0;
    }
}
#define SAY(...) say(__VA_ARGS__)

static void to_console(void)
{
    if (con_up)
        return;
    splash_drop();
    consoleInit(GFX_TOP, NULL);
    con_up = 1;
    for (u32 i = say_n > SAY_RING ? say_n - SAY_RING : 0; i < say_n; i++)
        printf("%s", say_ring[i % SAY_RING]);
    show();
}

static void wait_start(void)
{
    to_console();
    /* The watchdog thread scanned HID even here and after main returned: libctru's exit had unmapped HID's shared
     * memory by then, and its next hidScanInput was a data abort at 0x10000010 (console test30b, Luma's crash
     * screen after "Press START").  From here on the buttons are read only below; the watchdog ends. */
    port.wd_off = 1;
    __sync_synchronize();
    svcSleepThread(300000000LL);                      /* one watchdog round (250 ms) to see it */
    SAY("\nPress START to exit\n");
    while (aptMainLoop()) {
        hidScanInput();
        if (hidKeysDown() & KEY_START)
            break;
        gspWaitForVBlank();
    }
}

/* the storage warning: START goes on (the watchdog does not run yet) */
static void wait_start_go(void)
{
    SAY("\nPress START to play anyway\n");
    while (aptMainLoop()) {
        hidScanInput();
        if (hidKeysDown() & KEY_START)
            break;
        gspWaitForVBlank();
    }
}

/* ---- CPU exceptions: report and return to main ---------------------------------------------------------------- */
static u8 exc_stack[0x8000] __attribute__((aligned(8)));
static ERRF_ExceptionInfo exc_info;
static CpuRegisters exc_regs;

static u32 main_thread_id;

static void exc_handler(ERRF_ExceptionInfo *e, CpuRegisters *r)
{
    exc_info = *e;
    exc_regs = *r;
    static const char *kinds[] = {"prefetch abort", "data abort", "undefined instruction", "VFP"};
    const char *k = e->type < 4 ? kinds[e->type] : "exception";
    /* Luma3DS hands an exception of a thread without a handler of its own to the MAIN thread's handler - but
     * running on the thread that faulted (console test13: the geometry thread).  Jumping back into main()
     * from there would run the exit path on the wrong thread; such a thread only leaves a note and ends, the
     * game thread stops the run at its next frame (rt_3ds.c). */
    u32 tid = 0;
    svcGetThreadId(&tid, CUR_THREAD_HANDLE);
    if (tid != main_thread_id) {
        snprintf(port.fatal_text, sizeof port.fatal_text, "%s in a helper thread, pc %08lX\naddress %08lX lr %08lX sp %08lX",
                 k, r->pc, e->far, r->lr, r->sp);
        port.thread_fault = 1;
        svcExitThread();
    }
    if (r->pc == FUCKUP_ADDR)
        snprintf(port.fatal_text, sizeof port.fatal_text, "the game's own error trap (FuckUp)\ncalled from %08lX",
                 r->lr);
    else
        snprintf(port.fatal_text, sizeof port.fatal_text, "%s at pc %08lX\naddress %08lX lr %08lX sp %08lX", k,
                 r->pc, e->far, r->lr, r->sp);
    port.stop_reason = port.fatal_text;
    longjmp(port.exit_jmp, 2);
}

/* ---- hardware windows ----------------------------------------------------------------------------------------- */
/* Milestone 1: every DS window the game writes with plain stores is fixed RAM.  The VRAM bank model (VRAMCNT
 * moving banks between windows) comes with the renderer (PLAN.md step 6/7). */
static const struct { u32 addr, size; const char *name; } windows[] = {
    {0x04000000, 0x2000, "IO"},       {0x04100000, 0x1000, "IPC/card FIFO"}, {0x05000000, 0x1000, "palette"},
    {0x06000000, 0x80000, "BG A"},    {0x06200000, 0x20000, "BG B"},         {0x06400000, 0x40000, "OBJ A"},
    {0x06600000, 0x20000, "OBJ B"},   {0x06800000, 0xA4000, "LCDC"},         {0x07000000, 0x1000, "OAM"},
};

#ifdef CTW_EMU
/* 80 MB of DS address space leave ~13 MB for both heaps, so the big buffers live in the unused hole of that
 * space (0x02900000..0x03F00000 is plain memory in this build and no DS address). */
u32 __ctru_linear_heap_size = 0x900000;
void *port_big_alloc(u32 size)
{
    static u32 next = 0x02900000u;
    u32 a = next;
    size = (size + 0xFFFu) & ~0xFFFu;
    if (a + size > 0x03F00000u)
        return NULL;
    next += size;
    return (void *)a;
}
#else
void *port_big_alloc(u32 size) { return malloc(size); }
#endif

static int map_windows(void)
{
    /* The emulator-only build (ds_emu.ld) links the DS memory up to 0x07001000: every window is plain memory
     * already.  Azahar cannot map pages there, the console has no room for 80 MB of it. */
    if ((u32)__dsram_end >= 0x07001000u) {
        port_log("emulator build: hardware windows are plain memory\n");
        return 1;
    }
    for (unsigned i = 0; i < sizeof windows / sizeof windows[0]; i++) {
        void *src = memalign(0x1000, windows[i].size);
        if (!src) {
            SAY("no memory for %s\n", windows[i].name);
            return 0;
        }
        memset(src, 0, windows[i].size);               /* the source pages are not reachable after MAP */
        Result r = svcControlProcessMemory(port.self, windows[i].addr, (u32)src, windows[i].size, MEMOP_MAP,
                                           MEMPERM_READ | MEMPERM_WRITE);
        if (R_FAILED(r)) {
            SAY("map %s at %08lX failed: %08lX\n", windows[i].name, windows[i].addr, r);
            return 0;
        }
    }
    return 1;
}

/* ---- prepared image ------------------------------------------------------------------------------------------- */
typedef struct PrepHead {
    char magic[4];
    u32 version, entry_pc, entry_sp, nseg, npatch, nshadow, nfix, nfuncs, funcs_addr, tramp_base, tramp_size;
} PrepHead;
/* version 2 (test30, mkimg.py): the ROM the image was made from, right after the version 1 header */
typedef struct PrepRomId {
    u32 rom_code, rom_rev, arm9_off, arm9_size, arm9_crc32, header_crc16;
} PrepRomId;

static u32 prep_head_size(const PrepHead *h)
{
    return h->version == 1 ? sizeof(PrepHead) : h->version == 2 ? sizeof(PrepHead) + sizeof(PrepRomId) : 0;
}

/* ---- ROM check ------------------------------------------------------------------------------------------------ */
/* ctw_prep.bin holds the game's ARM9 code; overlays, data and the header come from the ROM on the SD card.  A
 * different dump there (another region, a revision, a patched ROM) would mix code and data of two builds and fail
 * somewhere deep in the game, so the start compares the cheap facts: game code YGXP (Europe) or YGXE (USA, experiment
 * 2026-12-09; the image's own rom_code says which one this build is for), revision 0, the header's own
 * CRC16 and, for a version 2 image, the ARM9 binary's CRC32 against the value mkimg.py stored (test30: ~1.5 MB
 * read once; the time is in the log).  noromcheck.txt skips it. */
static u32 crc32_update(u32 crc, const u8 *p, u32 n)
{
    static u32 tab[256];
    if (!tab[1])
        for (u32 i = 0; i < 256; i++) {
            u32 c = i;
            for (int k = 0; k < 8; k++)
                c = c & 1 ? 0xEDB88320u ^ (c >> 1) : c >> 1;
            tab[i] = c;
        }
    crc = ~crc;
    while (n--)
        crc = tab[(crc ^ *p++) & 0xFF] ^ (crc >> 8);
    return ~crc;
}

static u16 crc16_modbus(const u8 *p, u32 n)
{
    u16 crc = 0xFFFF;
    while (n--) {
        crc ^= *p++;
        for (int k = 0; k < 8; k++)
            crc = crc & 1 ? (crc >> 1) ^ 0xA001 : crc >> 1;
    }
    return crc;
}

/* 1 = the ROM fits this build; 0 = message shown */
static int rom_check(FILE *rom, const u8 *prep, u32 prep_size)
{
    static const char tail_dev[] = "\nThe port needs GTA Chinatown Wars (Europe\nYGXP or USA YGXE, revision 0) at\n  " PORT_DIR
                                   "/ctw.nds\n- the same dump this build was made from.\n";
    static const char tail_product[] = "\nThis build's game data is damaged.\nMake the build again with the CTW Builder\n"
                                       "and install the new .cia.\n";
    const char *tail = port_product ? tail_product : tail_dev;
    if (port_switch_off("noromcheck.txt")) {
        port_log("ROM check skipped (noromcheck.txt)\n");
        return 1;
    }
    u8 hd[0x200];
    if (fseek(rom, 0, SEEK_SET) != 0 || fread(hd, 1, sizeof hd, rom) != sizeof hd) {
        SAY("The ROM file is too short.%s", tail);
        return 0;
    }
    u32 f[4];
    memcpy(f, hd + 0x20, sizeof f);                        /* ARM9 offset, entry, load, size */
    u16 hcrc;
    memcpy(&hcrc, hd + 0x15E, 2);
    if ((memcmp(hd + 0x0C, "YGXP", 4) != 0 && memcmp(hd + 0x0C, "YGXE", 4) != 0) || hd[0x1E] != 0) {
        SAY("Wrong game, region or revision:\ngame code %.4s, revision %u.%s", (const char *)hd + 0x0C, hd[0x1E], tail);
        return 0;
    }
    if (crc16_modbus(hd, 0x15E) != hcrc) {
        SAY("The ROM header is damaged (CRC16).%s", tail);
        return 0;
    }
    const PrepHead *h = (const PrepHead *)prep;
    if (prep_size < sizeof(PrepHead) + sizeof(PrepRomId) || h->version < 2) {     /* load_prep judges the rest */
        port_log("ROM check: %.4s rev 0, header CRC16 %04X ok (image without ROM id)\n", (const char *)hd + 0x0C, hcrc);
        return 1;
    }
    PrepRomId id;
    memcpy(&id, prep + sizeof(PrepHead), sizeof id);
    if (memcmp(&id.rom_code, hd + 0x0C, 4) != 0) {             /* a YGXE ROM next to a YGXP image, or the reverse */
        SAY("This ROM is another region than the one\nthis build was made from (game code %.4s,\nexpected %.4s).%s",
            (const char *)hd + 0x0C, (const char *)&id.rom_code, tail);
        return 0;
    }
    if (id.header_crc16 != hcrc || id.arm9_off != f[0] || id.arm9_size != f[3]) {
        SAY("This ROM is another dump than the one\nthis build was made from (header %04X,\nexpected %04lX).%s", hcrc,
            id.header_crc16, tail);
        return 0;
    }
    u64 t0 = svcGetSystemTick();
    u8 *buf = malloc(0x10000);
    u32 crc = 0, left = f[3];
    int ok = buf && fseek(rom, (long)f[0], SEEK_SET) == 0;
    while (ok && left) {
        u32 n = left < 0x10000 ? left : 0x10000;
        ok = fread(buf, 1, n, rom) == n;
        crc = crc32_update(crc, buf, n);
        left -= n;
    }
    free(buf);
    u32 ms = (u32)((svcGetSystemTick() - t0) / (SYSCLOCK_ARM11 / 1000));
    if (!ok || crc != id.arm9_crc32) {
        SAY("This ROM's ARM9 code is not the one this\nbuild was made from (CRC32 %08lX,\nexpected %08lX).%s",
            ok ? crc : 0, id.arm9_crc32, tail);
        return 0;
    }
    port_log("ROM check: %.4s rev 0, header CRC16 %04X, ARM9 CRC32 %08lX ok (%lu ms)\n", (const char *)hd + 0x0C, hcrc,
             crc, ms);
    return 1;
}

static RtLoadInfo li;

static int load_prep(const u8 *p, u32 size)
{
    const PrepHead *h = (const PrepHead *)p;
    if (size < sizeof *h || memcmp(h->magic, "CTWP", 4) != 0 || !prep_head_size(h) || size < prep_head_size(h)) {
        SAY("ctw_prep.bin: bad header (version %lu)\n", size >= sizeof *h ? h->version : 0);
        return 0;
    }
    const u8 *q = p + prep_head_size(h);
    const u32 *seg = (const u32 *)q;                     /* {addr, size, offset} */
    q += 12 * h->nseg;
    const u32 *pat = (const u32 *)q;                     /* {addr, size, offset} */
    q += 12 * h->npatch;
    const u8 *sh = q;                                    /* {granule, 16 bytes} */
    q += 20 * h->nshadow;
    const u32 *fix = (const u32 *)q;                     /* {addr, kind} */
    u32 end = DS_BASE + (u32)(__dsram_end - __dsram_start);
    for (u32 i = 0; i < h->nseg; i++) {
        u32 a = seg[3 * i], n = seg[3 * i + 1], o = seg[3 * i + 2];
        if (a < DS_BASE || a + n > end || o + n > size) {
            SAY("segment %lu outside the reserved range\n", i);
            return 0;
        }
        memcpy((void *)a, p + o, n);
    }
    for (u32 i = 0; i < h->npatch; i++) {
        u32 a = pat[3 * i], n = pat[3 * i + 1], o = pat[3 * i + 2];
        memcpy((void *)a, p + o, n);
    }
    u8 *shadow_mem = port_big_alloc(ARMI_RAM_SIZE);
    u8 *shadow_flags = calloc(ARMI_RAM_SIZE / 16, 1);
    u8 *entry_bits = calloc(ARMI_RAM_SIZE / 16, 1);
    u32 *fixups = malloc(8 * (h->nfix ? h->nfix : 1));
    if (!shadow_mem || !shadow_flags || !entry_bits || !fixups) {
        SAY("no memory for the interpreter tables\n");
        return 0;
    }
    for (u32 i = 0; i < h->nshadow; i++) {
        u32 g;
        memcpy(&g, sh + 20 * i, 4);
        memcpy(shadow_mem + (g << 4), sh + 20 * i + 4, 16);
        shadow_flags[g] = 1;
    }
    memcpy(fixups, fix, 8 * h->nfix);
    li.entry_pc = h->entry_pc;
    li.entry_sp = h->entry_sp;
    li.funcs = h->funcs_addr;
    li.nfuncs = h->nfuncs;
    li.shadow_mem = (u32)shadow_mem;
    li.shadow_flags = (u32)shadow_flags;
    li.entry_bits = (u32)entry_bits;
    li.fixups = (u32)fixups;
    li.nfixups = h->nfix;
    li.resume = 0;
    SAY("image: %lu segments, %lu patches, %lu interpreted\n", h->nseg, h->npatch, h->nfuncs);
    return 1;
}

static u8 *read_file(FILE *f, u32 *size)
{
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    fseek(f, 0, SEEK_SET);
    u8 *b = n > 0 ? malloc((size_t)n) : NULL;
    if (b && fread(b, 1, (size_t)n, f) != (size_t)n) {
        free(b);
        b = NULL;
    }
    *size = (u32)n;
    return b;
}

/* give the screens back to the text console (after the GPU owned them) */
static void text_mode(void)
{
    snd_exit();
    romcache_exit();
    port_log_async_stop();
    port_gx_thread_stop();
    if (render_thread_stop() && !port.in_render && !render_gpu_stuck)
        render_fini();                 /* not while a GPU frame is pending: citro3d would wait for it forever */
    present_stop();                    /* libctru's own framebuffers again (the console writes into them) */
    splash_drop();                     /* (a stop during the self-tests: the swaps are the console's again) */
    gfxSet3D(false);
    static PrintConsole top_con, bot_con;
    consoleInit(GFX_BOTTOM, &bot_con);             /* the last trace lines: a photo is enough for a report */
    printf("--- last trace lines ---\n");
    u32 n = port_trace_count < PORT_TAIL_LINES ? port_trace_count : PORT_TAIL_LINES;
    for (u32 i = port_trace_count - n; i < port_trace_count; i++) {
        const char *l = port_trace_tail[i % PORT_TAIL_LINES];
        printf("%s%s", l, l[0] && l[strlen(l) - 1] == '\n' ? "" : "\n");
    }
    consoleInit(GFX_TOP, &top_con);
    con_up = 1;
}

static int bail(const char *msg)
{
    port_trace("STOP: %s\n", msg);
    text_mode();
    if (port_quiet)
        SAY("%s\n", msg);
    else
        SAY("%s\nDetails: %s/trace.txt\n", msg, port_log_dir);
    wait_start();
    if (port.log)
        fclose(port.log);
    gfxExit();
    return 0;
}

int main(void)
{
    u64 t_boot = svcGetSystemTick();
    gfxInitDefault();
    Result romfs_rc = romfsInit();                     /* first: the boot screen's picture is in romfs */
    osSetSpeedupEnable(true);
    port_mode_init(R_SUCCEEDED(romfs_rc));             /* 2026-12-05: romfs:/product.txt = the builder's product */
    /* test37: the previous run's log and trace are kept (log_prev.txt, trace_prev.txt): a bug found in a mission
     * is not lost when the game is started once more before the files are copied */
    static char lp[4][40];
    snprintf(lp[0], sizeof lp[0], "%s/log.txt", port_log_dir);
    snprintf(lp[1], sizeof lp[1], "%s/log_prev.txt", port_log_dir);
    snprintf(lp[2], sizeof lp[2], "%s/trace.txt", port_log_dir);
    snprintf(lp[3], sizeof lp[3], "%s/trace_prev.txt", port_log_dir);
    if (!port_quiet) {
        remove(lp[1]);
        rename(lp[0], lp[1]);
        remove(lp[3]);
        rename(lp[2], lp[3]);
        port.log = fopen(lp[0], "w");
    }
    /* the boot screen (splash.c): black until the game's first picture (the user after test33: start like a game, no
     * text, no test patterns); splash.txt = the briefcase picture; nosplash.txt = the text console as until test32 */
    int nosplash = port_switch_off("nosplash.txt"), picture = port_switch_off("splash.txt");
    u32 splash_ms = 0;
    if (!nosplash && (picture ? R_SUCCEEDED(romfs_rc) && splash_show(1) : splash_show(0)))
        splash_ms = (u32)((svcGetSystemTick() - t_boot) / (SYSCLOCK_ARM11 / 1000));
    else {
        consoleInit(GFX_TOP, NULL);
        con_up = 1;
    }
    SAY("GTA CTW 3DS port - test build " CTW_BUILD_ID "\n\n", CTW_GIT_DIRTY ? "-dirty" : "");

    static char rom_path[48];
    snprintf(rom_path, sizeof rom_path, "%s/ctw.nds", port_data_dir("ctw.nds"));   /* test39: or the CIA's own */
    port_audio_pick();                            /* test45: by any aNN.ctwa, not a00 alone */
    port.rom = fopen(rom_path, "rb");
    if (!port.rom) {
        if (port_product)
            SAY("This build has no game data inside.\nMake the build again with the CTW Builder\nand install the new .cia.\n");
        else
            SAY("Put the game ROM at\n  " PORT_DIR "/ctw.nds\n");
        wait_start();
        gfxExit();
        return 0;
    }
    static char rombuf[0x8000];
    setvbuf(port.rom, rombuf, _IOFBF, sizeof rombuf);

    u32 prep_size = 0;
    u8 *prep = NULL;
    if (R_SUCCEEDED(romfs_rc)) {
        FILE *f = fopen("romfs:/ctw_prep.bin", "rb");
        if (f) {
            prep = read_file(f, &prep_size);
            fclose(f);
        }
    }
    if (!prep) {
        SAY("romfs:/ctw_prep.bin missing\n");
        wait_start();
        gfxExit();
        return 0;
    }
    if (!rom_check(port.rom, prep, prep_size)) {
        wait_start();
        gfxExit();
        return 0;
    }
    if (!port_quiet)
        remove(lp[2]);
    port_trace("start: build " CTW_BUILD_ID "\n", CTW_GIT_DIRTY ? "-dirty" : "");
    /* 2026-12-05: the save (DEV: sdmc:/3ds/ctw/ctw.sav; PRODUCT: the title's save-data archive) and its backups */
    if (!port_storage_init()) {
        /* 2026-12-06: with the result codes (a clean build has no log), and the SD fallback: its screen only at
         * the first start that way (the codes stay in 3ds/ctw_data/why.txt), later starts go straight on */
        if (!port_save_on_sd) {
            to_console();
            SAY("\nThe game cannot keep saves on this\nconsole (save data not available).\n"
                "Progress will be lost when you quit.\n\nPlease report these codes:\n%s\n", port_storage_why);
            wait_start_go();
        } else if (port_save_sd_first) {
            to_console();
            SAY("\nThe game's own save storage did not\nwork. Saves are kept on the SD card\ninstead: 3ds/ctw_data\n\n"
                "Please report these codes:\n%s\n(also in 3ds/ctw_data/why.txt)\n", port_storage_why);
#ifndef CTW_EMU
            wait_start_go();
#endif
        }
    }
    port_save_load();
    port_trace("start: heap %lu KB, linear heap %lu KB (free %lu KB)\n", envGetHeapSize() >> 10,
               envGetLinearHeapSize() >> 10, linearSpaceFree() >> 10);
    if (splash_on)
        port_trace("splash: %s, shown at %lu ms\n", picture ? "the briefcase (splash.txt)" : "black screens until the game's first picture", splash_ms);
    else
        port_trace("splash: off (%s), text console\n", nosplash ? "nosplash.txt" :
                   R_FAILED(romfs_rc) ? "no romfs" : splash_why[0] ? splash_why : "?");
    menu_settings_load();                              /* port_set, before render_init and the sound read it */
    SAY(menu_enabled() ? "starting (ZL+ZR = menu)\n" : "starting (ZL+ZR = stop)\n");

    /* From here on the screens belong to the GPU: no console output until bail() or the end.  Every start-up step
     * is followed by a short GPU self-test, so a step that breaks the video output is named in trace.txt. */
    port.stage = ST_INIT;
    if (!render_init())
        return bail("graphics setup failed");
    port_trace("graphics ready, linear free %lu KB\n", linearSpaceFree() >> 10);
    if (splash_on && !splash_show(picture)) {                 /* render_init may have moved the framebuffers */
        port_trace("splash: dropped after graphics setup (%s)\n", splash_why);
        splash_drop();
    }
    if (!render_gpu_tests())
        return bail("the video chip rejects the drawing commands");
    if (!render_selftest("A plain", 4, 0))
        return bail("video self-test A failed");

    /* the DS address range: zero it, make it executable */
    u32 dssize = (u32)(__dsram_end - __dsram_start);
    memset((void *)DS_BASE, 0, dssize);
    Result r = svcDuplicateHandle(&port.self, CUR_PROCESS_HANDLE);
    if (R_SUCCEEDED(r))
        r = svcControlProcessMemory(port.self, DS_BASE, DS_BASE, dssize, MEMOP_PROT,
                                    MEMPERM_READ | MEMPERM_WRITE | MEMPERM_EXECUTE);
    port_log("DS memory %08lX..%08lX RWX: %08lX\n", (u32)DS_BASE, (u32)DS_BASE + dssize, r);
    if (R_FAILED(r))
        return bail("cannot make the DS memory executable");
    if (!render_selftest("B after DS memory RWX", 4, 0))
        return bail("video self-test B failed");
    if (!map_windows())
        return bail("cannot map the DS hardware windows");
    if (!render_selftest("C after hardware windows", 4, 1))
        return bail("video self-test C failed");

    /* the cartridge header copies the SDK (and the game's checksum code) read */
    u8 head[0x200];
    fseek(port.rom, 0, SEEK_SET);
    fread(head, 1, sizeof head, port.rom);
    memcpy((void *)0x027FFE00, head, 0x200);
    memcpy((void *)0x027FFC00, head, 0x20);
    if (!load_prep(prep, prep_size))
        return bail("bad ctw_prep.bin");
    free(prep);
    port_icache_setup();                                /* before the first code flush */
    pal_code_written(DS_BASE, dssize);
    if (!render_selftest("D after image load + code flush", 4, 1))
        return bail("video self-test D failed");
    for (int i = 0; i < 4; i++) {                       /* what the game does between frames, one thing at a time */
        pal_code_written(DS_BASE, 0x10000);
        if (!render_selftest("E code flush between frames", 1, 1))
            return bail("video self-test E failed");
    }
    static u8 romtmp[0x4000];
    for (int i = 0; i < 4; i++) {
        pal_rom_read(0x4000 + 0x4000 * (u32)i, romtmp, sizeof romtmp);
        if (!render_selftest("F ROM read between frames", 1, 1))
            return bail("video self-test F failed");
    }
    for (int i = 0; i < 4; i++) {
        if (!aptMainLoop())
            break;
        hidScanInput();
        if (!render_selftest("G input + system events between frames", 1, 1))
            return bail("video self-test G failed");
    }
    for (int i = 0; i < 4; i++) {
        u64 t0 = svcGetSystemTick();
        while (svcGetSystemTick() - t0 < SYSCLOCK_ARM11 / 50)   /* 20 ms of busy CPU, like game code */
            ;
        if (!render_selftest("H busy CPU between frames", 1, 1))
            return bail("video self-test H failed");
    }
    for (int i = 0; i < 4; i++) {
        svcSleepThread(15000000LL);
        if (!render_selftest("I sleep between frames", 1, 1))
            return bail("video self-test I failed");
    }

    gx_init();
    gx_set_port_mode(1);                       /* culling and the stereo data on the geometry thread */
    svcGetThreadId(&main_thread_id, CUR_THREAD_HANDLE);
    threadOnException(exc_handler, exc_stack + sizeof exc_stack, WRITE_DATA_TO_HANDLER_STACK);
    if (!render_selftest("J with exception handler", 4, 1))
        return bail("video self-test J failed");
    port_start_watchdog();
    port_vblank_setup();
    if (!render_selftest("K with watchdog thread", 4, 1))
        return bail("video self-test K failed");
    port_trace("all self-tests passed; starting the game (%lu ms since start)\n",
               (u32)((svcGetSystemTick() - t_boot) / (SYSCLOCK_ARM11 / 1000)));
    splash_release();                                  /* the swaps are present.c's from here on */
    present_init();
    render_thread_start();
    port_log_async_start();
    port_gx_thread_start();
    snd_init();
    port_trace("data: ROM %s, music %s\n", rom_path, port_audio_dir);
    /* PSP cars: after the DS memory is cleared (the emulator build keeps the pack in the hole of that range) and
     * before the ROM cache sizes itself by what is free */
    hdcars_init();
    romcache_init(port.rom, rom_path);
    {   /* where overlays are loaded: only ROM reads into that range bring code (rt.c is_code) */
        u32 hdr[2], lo = ~0u, hi = 0;
        if (fseek(port.rom, 0x50, SEEK_SET) == 0 && fread(hdr, 4, 2, port.rom) == 2 && hdr[1] && hdr[1] < 0x10000) {
            u32 *ov = malloc(hdr[1]);
            if (ov && fseek(port.rom, (long)hdr[0], SEEK_SET) == 0 && fread(ov, 1, hdr[1], port.rom) == hdr[1]) {
                for (u32 i = 0; i < hdr[1] / 32; i++) {
                    u32 a = ov[i * 8 + 1], end = a + ov[i * 8 + 2] + ov[i * 8 + 3];
                    if (a < 0x02000000u || end > 0x02400000u)
                        continue;
                    if (a < lo) lo = a;
                    if (end > hi) hi = end;
                }
            }
            free(ov);
        }
        if (lo < hi) {
            rt_code_lo = lo & ~31u;
            rt_code_hi = (hi + 31) & ~31u;
        }
        port_trace("overlay code range %08lX..%08lX (ROM reads elsewhere skip the I-cache flush)\n", rt_code_lo, rt_code_hi);
    }
    port.frames = 0;
    port.tick0 = port.stat_tick = svcGetSystemTick();
    hidScanInput();
    port.keys_held = hidKeysHeld();
    if (setjmp(port.exit_jmp) == 0)
        rt_boot(&li);                                   /* does not return */

    /* back from the game */
    threadOnException(NULL, NULL, NULL);
    rt_save_log_flush();                            /* test48: before text_mode stops the log writer */
    port_trace("stopped: %s\n", port.stop_reason ? port.stop_reason : "?");
    text_mode();
    SAY("Stopped after %lu frames, %lu 3D frames.\nReason: %s\n", port.frames, gx_swap_count(),
        port.stop_reason ? port.stop_reason : "?");
    if (exc_regs.pc) {
        port_log("registers:");
        for (int i = 0; i < 13; i++)
            port_log(" r%d=%08lX", i, exc_regs.r[i]);
        port_log(" sp=%08lX lr=%08lX pc=%08lX cpsr=%08lX far=%08lX fsr=%08lX\n", exc_regs.sp, exc_regs.lr,
                 exc_regs.pc, exc_regs.cpsr, exc_info.far, exc_info.fsr);
    }
    if (!port_quiet)
        SAY("Log: %s\n", lp[0]);
#ifdef CTW_EMU
    /* emulator build: the stop screen waits for START, which no script presses; this line is what the test
     * script (emurun.sh, STOPFRAME 99000) waits for, so a run that ends with the menu's "Exit game" ends at once */
    port_trace("emu: stop screen shown; frame 99000 done (marker for the test script)\n");
#endif
    wait_start();
    if (port.log)
        fclose(port.log);
    fclose(port.rom);
    if (port_product && port_storage_ok && !port_save_on_sd)
        archiveUnmount("save");                          /* (every write was committed when it was made) */
    romfsExit();
    gfxExit();
    return 0;
}
