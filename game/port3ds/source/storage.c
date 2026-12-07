/* storage.c - where the port keeps its files: DEV mode (sdmc:/3ds/ctw, as until test48) or PRODUCT mode (the
 * builder's self-contained CIA, 2026-12-05): save, backups, settings and the ROM heat map in the title's own
 * save-data archive, mounted as "save:", like a real 3DS game; logs only in a test build, in sdmc:/3ds/ctw_logs.
 * See port.h ("product mode") for the whole list.
 *
 * The save-data archive keeps its changes in a journal until they are committed (archiveCommitSaveData): until
 * then a power-off brings the last committed state back.  Every writer here (the save, the settings, the heat
 * map, an import) works under one lock - open, write, close, commit - so no commit can catch another thread's
 * file half-written or still open.
 *
 * The save itself is the DS EEPROM image as before (ctw.sav, PORT_SAVE_SIZE bytes); ctw_backup.sav and
 * ctw_backup_old.sav are rotated at every start with the rules of test47/48 (not for an empty save, one without
 * any game saved, or one with a bad checksum).  Moving a save in and out is an explicit player action in the ZL+ZR
 * menu (page SAVE): sdmc:/3ds/ctw_save/ctw.sav. */
#include <3ds.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include "port.h"

int port_product;
char port_log_dir[24] = PORT_DIR;
char port_save_dir[24] = PORT_DIR;
int port_storage_ok = 1;
int port_save_on_sd, port_save_sd_first;
char port_storage_why[200];
volatile int port_save_frozen;
static char product_line[64];
static u64 port_save_free = ~0ull;                /* product: the archive's free bytes at the start (~0: unknown) */
static LightLock st_lock;
static u32 st_commits, st_commit_fail, st_write_fail;

#define GAME_ID 0xA731B56Fu                       /* cSaveGameMgr::GameIdValid 0x020FB46C (tools/save/ctwsave.py) */
#define EEPROM 0x2000u                            /* the part of the image the game uses; its checksum covers [8, 0x2000) */
#define NOT_FORMATTED 0xC8A04554u                 /* FS: the title's save data was never formatted (first launch) */
#define SAVE_ARCHIVE_SIZE (4u << 20)              /* = ctw.rsf SaveDataSize (builder exheader.SAVE_SIZE) */

void port_mode_init(int romfs_ok)
{
    LightLock_Init(&st_lock);
    FILE *pf = romfs_ok ? fopen("romfs:/product.txt", "rb") : NULL;
    if (pf) {
        port_product = 1;
        if (!fgets(product_line, sizeof product_line, pf))
            product_line[0] = 0;
        product_line[strcspn(product_line, "\r\n")] = 0;
        fclose(pf);
    }
    FILE *cf = romfs_ok ? fopen("romfs:/clean.txt", "rb") : NULL;
    if (cf) {
        fclose(cf);
        port_quiet = !port_switch_off("testlog.txt");      /* (always quiet in a product: no switch files) */
    }
    if (port_product) {
        snprintf(port_save_dir, sizeof port_save_dir, "save:");
        snprintf(port_log_dir, sizeof port_log_dir, PORT_LOGS_PRODUCT);
        if (!port_quiet) {                                 /* a test build: its logs; a clean one writes nothing */
            mkdir("sdmc:/3ds", 0777);
            mkdir(PORT_LOGS_PRODUCT, 0777);
        }
    } else {
        mkdir("sdmc:/3ds", 0777);
        mkdir(PORT_DIR, 0777);
    }
}

int port_storage_init(void)
{
    if (!port_product) {
        port_trace("storage: DEV mode, " PORT_DIR " (no romfs:/product.txt)\n");
        return port_storage_ok = 1;
    }
    FS_Path empty = fsMakePath(PATH_EMPTY, "");
    /* 2026-12-06 (console, test49 and test50 products): "save data not available" at every start, every start a
     * new game - the archive never came up, and a clean build has no log to say why.  So nothing is assumed any
     * more: ANY failure to open the archive (not only the one "not formatted" code) or an archive too small for
     * ctw.sav leads to a format; the format tries both readings of its size argument (libctru: the size in
     * 512-byte blocks; other homebrew passes 0x200) with and without duplicate data, and takes the first that
     * gives an archive ctw.sav fits in; every result code is kept (port_storage_why) for the start screen and the
     * trace.  If nothing works the save goes to the SD card (PORT_SD_FALLBACK): progress is never lost.
     * Each open is closed before the next call (never two handles at once). */
    static const struct { u32 blocks; bool dup; } tries[] = {
        { SAVE_ARCHIVE_SIZE / 0x200, true }, { SAVE_ARCHIVE_SIZE / 0x400, true }, { 0x200, true },
        { SAVE_ARCHIVE_SIZE / 0x200, false }, { 0x200, false }, { SAVE_ARCHIVE_SIZE / 0x800, true },
    };
    const u64 need = (u64)PORT_SAVE_SIZE + 0x10000;
    FS_Archive raw = 0;
    u64 fb = 0;
    int formatted = 0, good = 0, usable = 0;
    int force_fail = 0;
#ifdef CTW_EMU
    FILE *ef = fopen(PORT_DIR "/emunosave.txt", "rb");     /* the rig: act as if the archive never comes up */
    if (ef) {
        fclose(ef);
        force_fail = 1;
    }
#endif
    Result r = force_fail ? (Result)0xDEAD0001 : FSUSER_OpenArchive(&raw, ARCHIVE_SAVEDATA, empty), r0 = r, f = 0, g = -1;
    if (R_SUCCEEDED(r)) {
        g = FSUSER_GetFreeBytes(&fb, raw);
        Handle h = 0;
        u64 sz = 0;
        if (R_SUCCEEDED(FSUSER_OpenFile(&h, raw, fsMakePath(PATH_ASCII, "/ctw.sav"), FS_OPEN_READ, 0))) {
            FSFILE_GetSize(h, &sz);
            FSFILE_Close(h);
        }
        FSUSER_CloseArchive(raw);
        /* good: a save is in it, or there is room for one (a failed query counts as room: never format on doubt) */
        good = usable = sz >= PORT_SAVE_SIZE || R_FAILED(g) || fb >= need;
        if (!good)
            port_trace("storage: save archive too small (free %lu KB, ctw.sav %lu bytes): formatting it again\n",
                       (u32)(fb >> 10), (u32)sz);
    }
    char *w = port_storage_why;
    size_t wn = sizeof port_storage_why;
    int o = snprintf(w, wn, "open %08lX", (u32)r0);
    for (unsigned i = 0; !good && !force_fail && i < sizeof tries / sizeof *tries; i++) {
        f = FSUSER_FormatSaveData(ARCHIVE_SAVEDATA, empty, tries[i].blocks, 4, 16, 5, 17, tries[i].dup);
        formatted = 1;
        Result q = -1;
        fb = 0;
        g = -1;
        if (R_SUCCEEDED(f) && R_SUCCEEDED(q = FSUSER_OpenArchive(&raw, ARCHIVE_SAVEDATA, empty))) {
            g = FSUSER_GetFreeBytes(&fb, raw);
            FSUSER_CloseArchive(raw);
            usable = 1;                                    /* formatted and opens: usable even if small */
            good = R_SUCCEEDED(g) && fb >= need;
        }
        port_trace("storage: format try %u (size arg %lX, duplicate %d): format %08lX, open %08lX, free %lu KB\n",
                   i, tries[i].blocks, tries[i].dup, (u32)f, (u32)q, (u32)(fb >> 10));
        if (o > 0 && (size_t)o < wn)
            o += snprintf(w + o, wn - o, "%sf%u %08lX/%08lX %luK", i % 2 ? " " : "\n", i, (u32)f, (u32)q, (u32)(fb >> 10));
    }
    r = usable ? archiveMount(ARCHIVE_SAVEDATA, empty, "save") : r0;
    if (o > 0 && (size_t)o < wn)
        snprintf(w + o, wn - o, "\nmount %08lX", (u32)r);
    port_storage_ok = usable && R_SUCCEEDED(r);
    if (port_storage_ok) {
        if (R_SUCCEEDED(g))
            port_save_free = fb;
        port_trace("storage: save data free %lu KB%s\n", (u32)(fb >> 10), R_SUCCEEDED(g) ? "" : " (query FAILED)");
    }
    port_trace("storage: PRODUCT mode (%s); save archive %s%s (open %08lX, last format %08lX, mount %08lX)\n",
               product_line[0] ? product_line : "product.txt", port_storage_ok ? "mounted as save:" : "NOT available",
               formatted ? ", formatted at this start" : "", (u32)r0, (u32)f, (u32)r);
    if (!port_storage_ok) {
        /* the safety net: the save, backups and settings in a folder on the SD card instead */
        mkdir("sdmc:/3ds", 0777);
        mkdir(PORT_SD_FALLBACK, 0777);
        FILE *was = fopen(PORT_SD_FALLBACK "/why.txt", "rb");   /* there already: the player has seen the screen */
        if (was)
            fclose(was);
        port_save_sd_first = !was;
        FILE *t = fopen(PORT_SD_FALLBACK "/why.txt", "w");
        if (t) {
            fprintf(t, "The game's own save storage did not work on this console; the save is kept in this folder.\n%s\n",
                    port_storage_why);
            fclose(t);
            snprintf(port_save_dir, sizeof port_save_dir, PORT_SD_FALLBACK);
            port_save_on_sd = 1;
            port_storage_ok = 1;
            port_trace("storage: FALLBACK, the save is kept in " PORT_SD_FALLBACK "\n");
        }
    }
    port_trace("storage: logs %s\n", port_quiet ? "off (clean build)" : "in " PORT_LOGS_PRODUCT);
    return port_storage_ok && !port_save_on_sd;
}

int port_store_lock(int wait_ms)
{
    if (!port_product)
        return 1;
    if (wait_ms < 0) {
        LightLock_Lock(&st_lock);
        return 1;
    }
    for (int i = 0; i <= wait_ms; i++) {
        if (LightLock_TryLock(&st_lock) == 0)
            return 1;
        svcSleepThread(1000000);
    }
    return 0;
}

void port_store_unlock(int commit)
{
    if (!port_product)
        return;
    if (commit && port_storage_ok && !port_save_on_sd) {
        Result r = archiveCommitSaveData("save");
        st_commits++;
        if (R_FAILED(r) && st_commit_fail++ < 20)
            port_trace("storage: commit FAILED %08lX\n", (u32)r);
    }
    LightLock_Unlock(&st_lock);
}

static void path_of(char *out, size_t n, const char *name)
{
    snprintf(out, n, "%s/%s", port_save_dir, name);
}

/* the save image (its first EEPROM bytes): 0 empty (all 0xFF), else 1 + (game saved in a slot ? 2 : 0) +
 * (game id and checksum ok ? 4 : 0) */
static int image_state(const u8 *p, u32 got)
{
    int empty = 1;
    for (u32 i = 0; i < got && empty; i++)
        empty = p[i] == 0xFF;
    if (empty)
        return 0;
    int st = 1, slots = 0;
    for (int n = 0; n < 2 && got >= EEPROM; n++) {                  /* slot headers 0x1EC + n * 0xF00, 0x48 bytes */
        const u8 *h = p + 0x1EC + n * 0xF00;
        int zero = 1, ff = 1;
        for (int i = 0; i < 0x48; i++) {
            zero &= h[i] == 0x00;
            ff &= h[i] == 0xFF;
        }
        slots += !zero && !ff;
    }
    if (slots)
        st |= 2;
    if (got >= EEPROM) {
        u32 sum = 0, id, want;
        memcpy(&id, p, 4);
        memcpy(&want, p + 4, 4);
        for (u32 i = 8; i < EEPROM; i++)
            sum += p[i];
        if (id == GAME_ID && sum == want)
            st |= 4;
    }
    return st;
}

/* copy a file (or, src NULL, the memory image) to dst in pieces; pad = fill up to PORT_SAVE_SIZE with 0xFF */
static int copy_out(FILE *src, const u8 *mem, const char *dst, int pad)
{
    static u8 chunk[0x4000];
    FILE *d = fopen(dst, "wb");
    if (!d)
        return 0;
    int ok = 1;
    u32 done = 0;
    while (ok && done < PORT_SAVE_SIZE) {
        u32 n = PORT_SAVE_SIZE - done < sizeof chunk ? PORT_SAVE_SIZE - done : (u32)sizeof chunk;
        const u8 *from = chunk;
        if (mem)
            from = mem + done;
        else {
            size_t got = fread(chunk, 1, n, src);
            if (got < n) {
                if (!pad) {
                    ok = got == n;
                    break;
                }
                memset(chunk + got, 0xFF, n - got);
            }
        }
        ok = fwrite(from, 1, n, d) == n;
        done += n;
    }
    if (fclose(d) != 0)
        ok = 0;
    return ok;
}

/* ctw_backup.sav <- the image at this start, ctw_backup_old.sav <- the one before (test47/48 rules, checked by the
 * caller).  src = the current file (product: read from the archive) or mem = the loaded image (DEV, as before). */
static int backup_rotate(FILE *src, const u8 *mem)
{
    char b[64], o[64];
    path_of(b, sizeof b, "ctw_backup.sav");
    path_of(o, sizeof o, "ctw_backup_old.sav");
    remove(o);
    rename(b, o);
    int ok = copy_out(src, mem, b, 0);
    if (!ok)
        remove(b);                       /* a half-written backup is worse than none: the old one is still there */
    return ok;
}

/* a file's length in the save folder, 0 if none */
static u32 file_size(const char *name)
{
    char p[64];
    path_of(p, sizeof p, name);
    FILE *f = fopen(p, "rb");
    if (!f)
        return 0;
    long n = fseek(f, 0, SEEK_END) == 0 ? ftell(f) : 0;
    fclose(f);
    return n > 0 ? (u32)n : 0;
}

static void note(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void note(const char *fmt, ...)
{
    char line[200];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(line, sizeof line, fmt, ap);
    va_end(ap);
    port_log("%s", line);
    port_trace("%s", line);
}

/* The builder's product may carry a starter save (romfs:/ctw.sav, optional): it becomes the player's save at the
 * first start, and only then - the caller comes here only when the save folder has no ctw.sav at all, so a save
 * that exists (even one with no game in a slot) is never replaced.  The file must pass what an import must pass
 * (port_save_import): the size, not empty, the game id, the checksum; and a game saved in a slot, or it would be
 * no more than a new game.  The caller holds the lock; 1 = ctw.sav was written (commit), port.save holds it. */
static int starter_save(const char *path)
{
    if (!port_product)
        return 0;
    FILE *f = fopen("romfs:/ctw.sav", "rb");
    if (!f)
        return 0;
    const char *why = NULL;
    long size = fseek(f, 0, SEEK_END) == 0 ? ftell(f) : -1;
    if (size != (long)PORT_SAVE_SIZE && size != (long)EEPROM)
        why = "wrong file size";
    else if (fseek(f, 0, SEEK_SET) != 0 || fread(port.save, 1, (size_t)size, f) != (size_t)size)
        why = "file unreadable";
    fclose(f);
    if (!why) {
        int st = image_state(port.save, EEPROM);
        u32 id;
        memcpy(&id, port.save, 4);
        if (!st || id != GAME_ID)
            why = "not a Chinatown Wars save";
        else if (!(st & 4))
            why = "checksum bad";
        else if (!(st & 2))
            why = "no game saved in it";
    }
    if (why) {
        memset(port.save, 0xFF, PORT_SAVE_SIZE);            /* (whatever was read: back to a new game) */
        note("save: starter save refused (romfs:/ctw.sav, %ld bytes): %s\n", size, why);
        return 0;
    }
    /* (a short image: the rest of port.save is still 0xFF from the caller, the padding) */
    if (!copy_out(NULL, port.save, path, 0)) {
        /* a half-written file must not be found as "the save" at the next start; the game goes on as a new one */
        remove(path);
        memset(port.save, 0xFF, PORT_SAVE_SIZE);
        note("save: starter save NOT installed, writing %s FAILED (a new game)\n", path);
        return 1;                                           /* (commit the removal: nothing half-written stays) */
    }
    note("save: starter save from the build installed (romfs:/ctw.sav)\n");
    return 1;
}

void port_save_load(void)
{
    port.save = malloc(PORT_SAVE_SIZE);
    memset(port.save, 0xFF, PORT_SAVE_SIZE);
    if (!port_storage_ok)
        return;
    char path[64];
    path_of(path, sizeof path, "ctw.sav");
    port_store_lock(-1);
    FILE *sf = fopen(path, "rb");
    int commit = 0;
    if (sf) {
        size_t got = fread(port.save, 1, PORT_SAVE_SIZE, sf);
        fclose(sf);
        note("save file loaded (%s, %lu bytes)\n", path, (unsigned long)got);
        /* test47: the save as it was at this start goes to ctw_backup.sav, the one before to ctw_backup_old.sav;
         * test48: not an empty save, not one without any game saved (a game-side wipe), not one with a bad
         * checksum (half-written) - so none of those can push the last good backup out */
        int st = image_state(port.save, (u32)got);
        if (st && !(st & 2))
            note("save backup skipped: no game saved in %s, backups kept\n", path);
        else if (st && !(st & 4)) {
            u32 want;
            memcpy(&want, port.save + 4, 4);
            note("save backup skipped: %s game id or checksum bad (checksum %08lx), backups kept\n", path, (unsigned long)want);
        } else if (st && port_product && port_save_free != ~0ull &&
                   port_save_free + (u64)file_size("ctw_backup_old.sav") < (u64)PORT_SAVE_SIZE + 0x10000) {
            /* review: the rotation deletes ctw_backup_old.sav first; with no room for a new backup even then, the
             * write would fail and the last good backup would be gone - so the backups stay as they are */
            note("save backup skipped: save data too full (free %lu KB), backups kept\n", (u32)(port_save_free >> 10));
        } else if (st) {
            int ok = backup_rotate(NULL, port.save);
            commit = 1;
            note("save backup %s\n", ok ? "written (ctw_backup.sav)" : "NOT written");
        }
    } else {
        note("save: no %s yet (a new game)\n", path);
        commit = starter_save(path);
    }
    port_store_unlock(commit);
}

int port_save_write_range(u32 lo, u32 hi)
{
    if (!port_storage_ok || lo >= hi || hi > PORT_SAVE_SIZE)
        return 0;
    port_store_lock(-1);
    if (port_save_frozen) {              /* an import came first (it held the lock): the game's old state must not win */
        port_store_unlock(0);
        return 0;
    }
    char path[64];
    path_of(path, sizeof path, "ctw.sav");
    FILE *f = fopen(path, "r+b");
    int full = 0;
    if (!f) {
        f = fopen(path, "w+b");
        full = 1;
    } else if (fseek(f, 0, SEEK_END) != 0 || ftell(f) < (long)PORT_SAVE_SIZE) {
        full = 1;                                            /* new or short file: the full size first */
    }
    int ok = 0;
    if (f) {
        if (full) {
            lo = 0;
            hi = PORT_SAVE_SIZE;
        }
        ok = fseek(f, (long)lo, SEEK_SET) == 0 && fwrite(port.save + lo, 1, hi - lo, f) == hi - lo;
        if (fclose(f) != 0)
            ok = 0;
    }
    port_store_unlock(1);
    if (!ok && st_write_fail++ < 20)
        port_trace("storage: save write %05lX..%05lX FAILED (%s)\n", lo, hi, f ? "write" : "open");
    return ok;
}

/* ---- import / export (the menu's SAVE page; the game is paused) ------------------------------------------------ */
const char *port_save_import(void)
{
    if (!port_product || !port_storage_ok)
        return "Save storage not available";
    static u8 head[EEPROM];
    FILE *f = fopen(PORT_XFER_DIR "/ctw.sav", "rb");
    if (!f)
        return "No 3ds/ctw_save/ctw.sav";
    long size = fseek(f, 0, SEEK_END) == 0 ? ftell(f) : -1;
    if (size != (long)PORT_SAVE_SIZE && size != (long)EEPROM) {
        fclose(f);
        port_trace("save import: wrong size %ld\n", size);
        return "Wrong file size";
    }
    fseek(f, 0, SEEK_SET);
    if (fread(head, 1, EEPROM, f) != EEPROM) {
        fclose(f);
        return "File unreadable";
    }
    int st = image_state(head, EEPROM);
    u32 id;
    memcpy(&id, head, 4);
    if (!st || id != GAME_ID) {
        fclose(f);
        port_trace("save import: not a CTW save (game id %08lx)\n", id);
        return "Not a Chinatown Wars save";
    }
    if (!(st & 4)) {
        fclose(f);
        port_trace("save import: checksum bad\n");
        return "Save damaged (checksum)";
    }
    /* from here the running game's own saves must never reach the archive again (it stops after this) */
    port_save_frozen = 1;
    port_barrier();
    port_store_lock(-1);
    char path[64], back[40];
    path_of(path, sizeof path, "ctw.sav");
    path_of(back, sizeof back, "ctw_backup.sav");
    /* the save being replaced goes to the backups first, by the same rules as at a start */
    FILE *cur = fopen(path, "rb");
    int backed = 0;
    if (cur) {
        static u8 chead[EEPROM];
        int cst = fread(chead, 1, EEPROM, cur) == EEPROM ? image_state(chead, EEPROM) : 0;
        if ((cst & 6) == 6) {
            fseek(cur, 0, SEEK_SET);
            backed = backup_rotate(cur, NULL) ? 1 : -1;
        }
        fclose(cur);
    }
    fseek(f, 0, SEEK_SET);
    int ok = copy_out(f, NULL, path, 1);
    fclose(f);
    int restored = 0;
    if (!ok) {
        /* review: ctw.sav was truncated and is half-written now - never commit that and leave the game going with
         * its saves dropped.  The running game's image (port.save, the truth) goes back in full, then the game
         * goes on saving as before (the menu has it paused: nothing was written meanwhile) */
        restored = copy_out(NULL, port.save, path, 0);
        port_save_frozen = 0;
        port_barrier();
    }
    port_store_unlock(1);
    port_trace("save import: %s from " PORT_XFER_DIR "/ctw.sav (%ld bytes), previous save %s\n",
               ok ? "stored" : restored ? "FAILED to store (the game's own save written back)" :
                    "FAILED to store, and writing the game's save back FAILED too", size,
               backed > 0 ? "kept as ctw_backup.sav" : backed < 0 ? "backup FAILED" : "not backed up (none / empty)");
    if (!ok)
        return "Writing the save failed";
    return NULL;
}

const char *port_save_export(char *msg, int n)
{
    int st = image_state(port.save, EEPROM);
    if (!st || !(st & 2))
        return "No saved game yet";
    if (!(st & 4))
        return "Save is being written, retry";
    mkdir("sdmc:/3ds", 0777);
    mkdir(PORT_XFER_DIR, 0777);
    FILE *old = fopen(PORT_XFER_DIR "/ctw.sav", "rb");
    if (old) {                                              /* an earlier export is kept, one step back */
        fclose(old);
        remove(PORT_XFER_DIR "/ctw_old.sav");
        rename(PORT_XFER_DIR "/ctw.sav", PORT_XFER_DIR "/ctw_old.sav");
    }
    int ok = copy_out(NULL, port.save, PORT_XFER_DIR "/ctw.sav", 0);
    port_trace("save export: %s " PORT_XFER_DIR "/ctw.sav%s\n", ok ? "written" : "FAILED", old ? " (earlier one -> ctw_old.sav)" : "");
    if (!ok) {
        remove(PORT_XFER_DIR "/ctw.sav");
        return "Writing to the SD card failed";
    }
    snprintf(msg, (size_t)n, "Saved: 3ds/ctw_save/ctw.sav");
    return NULL;
}
