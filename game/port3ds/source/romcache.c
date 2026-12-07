/* romcache.c - the game's ROM reads through a block cache in memory, with a loader thread that reads ahead and
 * brings back what the player used in earlier sessions.
 *
 * On a DS the game reads its streaming data (city sectors, textures, sounds) from the cartridge by DMA while the
 * rest of the game goes on.  Here a ROM read is a read from the SD card on the game thread, and every DS thread
 * waits for it.  So:
 *  - the ROM is kept in blocks of 8 KB in a cache (as big as memory allows, set-associative, 8 ways; what is
 *    thrown out: leftovers of the read-ahead and of the sound streams first, then the least recently used);
 *  - a miss reads the missing blocks of the request in ONE card request (up to 8 blocks) on the game thread;
 *  - the loader thread reads ahead, 16 KB per card request at most: 4 blocks after a miss; a stream that keeps
 *    going forward is topped up on hits too (3-4 blocks ahead of it, 7-8 once it has gone 8 blocks; several
 *    streams at once: the city's resources here, the radio there);
 *  - a block the loader is filling is waited for, not read twice;
 *  - a heat map on the card (romhot.bin: one byte per block) remembers which blocks the game used in earlier
 *    sessions; at start the loader thread reads the hottest of them into the cache in the background, so the
 *    places the player drives through need no card read on the game thread at all.
 * test20 used 32 KB blocks: a miss cost 9-25 ms on the game thread (the card's cost grows with the size), and a
 * game read queued behind a 32 KB read-ahead.  test21 first tried reading only the requested bytes on a miss and
 * leaving the blocks to the loader: in the rig the sequential small reads then nearly all missed (5 hits, 72
 * misses in a window) - dropped.
 * test26 (the city at speed): 1148 blocks missed in 190 s, each an 8 ms stop of the game thread, up to 30 in one
 * second; read-ahead only after a miss, one block per card request: 1650 blocks loaded, 602 of them used; a
 * steady stream (the radio) had to miss every fifth block.  Hence the streams, the requests of two blocks and
 * the heat map.
 * Where the data are (the ROM's file tables): the city - 22626 resources, typically 1 KB - is the archive
 * /game.pak (38 MB); models, textures and the rest are files inside the archive /ROM.WAD (78 MB), among them
 * ONE file of 42 MB with all the sound streams (find_streams_file).
 * Checked in a native rig (every read compared with the ROM file, a race detector, a model of the card and of a
 * drive of 160 s through the city, laid out in the ROM like the real data): the drive missed 596 blocks with
 * the old cache (5.7 s of the game thread), 405 in a first session with this one (4.1 s), 29 in the next
 * sessions with the heat map of the first (0.3 s).  The model is a guess at the game's reads; the console
 * shows the truth in the statistics ("touched" must grow while driving, "preload P of Q used U").
 * Without memory for the cache every read goes to the card as before.
 *
 * Who touches what.  romcache_read runs on the game thread only (pal_rom_read; it has static buffers).  The
 * loader thread fills slots.  Everything the two share - the slots, the read-ahead queue, the session bitmap and
 * the loader's counters - is read and written under "lock" only; the card is never read while holding it.  A
 * slot in state 1 (loading) belongs to the thread that claimed it until that thread publishes it under the lock:
 * nobody else reclaims it or reads its memory.  Data is copied out of a ready slot under the lock, so a slot can
 * not be reclaimed in the middle of a copy (8 KB take a few microseconds; the loader holds the lock only for
 * table work). */
#include <3ds.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "port.h"
#include "romcache.h"

#define BS 0x2000u                                /* block size */
/* Ways per set.  4 until test26; 8 because the preload fills the cache on purpose: with 4 ways and the cache 85%
 * full, about 14% of the blocks find their set full while other sets have room (blocks fall into sets like
 * balls into bins), with 8 ways about 8%; at the 10 MB a session touches (24 MB cache) it is 2% against 0.3%.
 * In the rig's driving model a second session missed 108 blocks with 4 ways, 29 with 8.  A lookup compares 8
 * block numbers instead of 4. */
#ifndef WAYS
#define WAYS 8
#endif
/* The read-ahead (see stream_note).  The loader's card requests are 2 blocks at most: the card serves one
 * request at a time, so a miss of the game that comes meanwhile waits for the rest of it, and the cost of a
 * request grows with its size (console: about 8 ms for 8 KB, 9-25 ms for 32 KB).  The first version read 4
 * blocks per request and kept 8 blocks ahead of every stream that had advanced 2: fewer missed blocks, but
 * longer single stops, which is what the player feels - in the rig's driving model reads over 25 ms went from 2
 * to 10 and the longest from 28 to 35 ms against the old cache (review).  With the values below, in a first
 * session: 0 reads over 25 ms with the old cache, 0-1 with this one; the longest 24 ms and 24-28 ms; 596 and
 * 405 blocks missed. */
#define AHEAD_MISS 4                              /* blocks fetched ahead after a miss (as before test27) */
#define AHEAD_SEQ 8                               /* blocks kept ahead of a long stream */
#define SEQ_RUN 2                                 /* blocks a stream must have advanced to count as going forward */
#define SEQ_LONG 8                                /* ... and to count as a long one (the sound streams, big files) */
#define RUN_MAX 2                                 /* blocks the loader reads in one card request (16 KB) */
#define PRE_RUN 2                                 /* the same for the preload */
#define LOAD_MAX (RUN_MAX > PRE_RUN ? RUN_MAX : PRE_RUN)
#define RUN_SPEC 2                                /* the same for the guess after a miss (16 KB) */
#define MAXRUN 8                                  /* missing blocks the game thread reads in one request */
#define QN 64                                     /* read-ahead queue */
#define NSTREAM 32                                /* streams followed at once (every small file is one for a while) */

/* the heat map (see hot_save) */
#define HOT_NAME "romhot.bin"                     /* in port_save_dir (product: the save archive) */
#define HOT_MAGIC 0x48575443u                     /* "CTWH" */
#define HOT_VERSION 1u
#define HOT_HDR 20u                               /* magic, version, ROM size, block size, game code */
#define HEAT_UP 48u                               /* a block used in this session */
#define HEAT_DOWN 8u                              /* a block not used in this session */
#define HOT_PERIOD 120u                           /* seconds between saves; also the age at which heat decays */
#define HOT_MIN_NEW 8u                            /* blocks new to the session that make a periodic save worth it */
#define HOT_QUIET 2u                              /* seconds without a card read of the game before a periodic save */
#define PRE_PERCENT 85u                           /* of the cache the preload may fill */
#define PRE_PAUSE 2000000LL                       /* ns between two preload requests */

typedef struct Slot {
    u32 blk;                                      /* block number (valid while state != 0) */
    u32 used;                                     /* LRU stamp: when it was claimed or last read by the game */
    u8 state;                                     /* 0 empty, 1 loading, 2 ready */
    u8 from;                                      /* statistics: 1 read-ahead, 2 preload, 0 once the game used it */
    u16 born;                                     /* second of the session it was claimed or last read (cheap slots) */
} Slot;

typedef struct Stream {                           /* game thread only */
    u32 last;                                     /* the last block the stream read */
    u32 upto;                                     /* read-ahead has been asked for up to here (exclusive) */
    u32 run;                                      /* blocks it has advanced since it was first seen */
    u32 stamp;                                    /* 0 = unused; else when it was last seen */
} Stream;

static u8 *mem;
static Slot *slots;
static u32 nsets, nslots, clock_;
static FILE *rom_game, *rom_ahead;                /* unbuffered: the game thread's block reads, the loader's */
static u32 rom_size, nblk;                        /* nblk: blocks of the ROM, the last one may be short */
static LightLock lock;
/* The game thread holds "lock" and is copying from a slot into the game's buffer - the one thing done under the
 * lock that can fault (a bad pointer of the game).  The port's exception handler then jumps back into main()
 * and main() calls romcache_exit() on this same thread, still holding the lock: romcache_exit gives it back
 * (see there).  Game thread only; volatile because the fault is a jump the compiler does not see. */
static volatile int game_copying;
static LightEvent ahead_go;
static Thread ahead_thread;
static int ahead_on, ahead_quit;
static u32 q_blk[QN], q_w, q_r;                   /* lock held */
static u8 q_cap[QN];                              /* longest card request that may start with this entry */
static Stream streams[NSTREAM];
static u32 stream_clock;
static u32 st_hits, st_misses, st_ahead, st_waits, st_direct, st_used, st_runs, st_pre_used;

/* heat map and preload */
static int hot_on;                                /* the session's blocks are recorded and saved */
static int hot_file_sized;                        /* the file on the card has the right length: overwrite in place */
static u8 *heat0;                                 /* heat as loaded at start: never changes during the session */
static u8 *hot_img;                               /* the file image being written (hot_lock) */
static u32 *touched, *hot_snap, *plan;            /* bitmaps: used this session (lock held); its copy; to preload */
static u32 touch_n, touch_new;                    /* bits set in "touched"; of them since the last save */
static u32 game_card;                             /* times the game went to the card or waited for it (lock held) */
static u32 skip_lo, skip_hi;                      /* whole blocks of the sound streams file (find_streams_file) */
static u32 hot_n, pre_plan, pre_done, pre_next, pre_skip;
static int pre_on;                                /* loader thread: the preload has blocks left */
static u32 rom_code;                              /* the ROM's game code (header + 0x0C) */
static u64 t_init;
static LightLock hot_lock;                        /* one save at a time (the loader's, the one at exit) */
static u32 st_saves, st_save_ms;
/* The loader thread is inside a card request (read-ahead, preload, heat map write) / how many it has started:
 * for the stall lines of rt_3ds.c (test28: which card user was busy while the game stood still). */
static volatile int loader_card;
static volatile u32 loader_card_n;

extern volatile int port_game_reading;            /* rt_3ds.c: the game thread is inside a ROM read */

/* flags one thread sets while another reads them: plain loads and stores, named so for the race checker */
static inline int flag_get(const volatile int *f) { return __atomic_load_n(f, __ATOMIC_RELAXED); }
static inline void flag_set(volatile int *f, int v) { __atomic_store_n(f, v, __ATOMIC_RELAXED); }

static inline void cache_lock(void) { LightLock_Lock(&lock); }

static inline void loader_card_begin(void)
{
    __atomic_fetch_add(&loader_card_n, 1u, __ATOMIC_RELAXED);
    flag_set(&loader_card, 1);
}
/* what was written under the lock has left this core before another core can take the lock (port.h) */
static inline void cache_unlock(void)
{
    port_barrier();
    LightLock_Unlock(&lock);
}

static inline u32 set_of(u32 blk) { return (blk * 2654435761u >> 8) % nsets; }

/* lock held: the slot of a block (loading or ready), or NULL */
static Slot *find(u32 blk)
{
    Slot *s = &slots[set_of(blk) * WAYS];
    for (int i = 0; i < WAYS; i++)
        if (s[i].state && s[i].blk == blk)
            return &s[i];
    return NULL;
}

/* lock held: a slot to load 'blk' into, marked loading; never one that is being loaded.  The choice: an empty
 * one; else the oldest "cheap" one that has not been touched for STALE_S seconds; else the least recently used.
 * Cheap is what will hardly be read again: a block the read-ahead fetched and the game never asked for, and a
 * block of the sound streams file.  Without this rule the leftovers of the read-ahead (more than half of what it
 * fetches) and the radio (2 blocks a second, enough to go through a whole 24 MB cache in 25 minutes) push out
 * the city's blocks, first of all the preloaded ones the game has not come to yet: in the rig's driving model a
 * second session missed 42 blocks without this rule, 29 with it (and the model's session is only 3 minutes).
 * STALE_S is long enough for a slow stream to reach what was fetched ahead of it (8 blocks at 1 block a second). */
static inline int cheap(const Slot *s) { return s->from == 1 || (s->blk >= skip_lo && s->blk < skip_hi); }
/* Review of test27 (model of revisited city places with a full 24 MB cache): counted in clock ticks the test above
 * waits 16-40 s of driving before a leftover may go, and meanwhile plain LRU throws out blocks the game used.
 * Measured in seconds instead: 10 s.  (Fewer ticks were no good: a sound stream's blocks read 8 s ahead went stale
 * before the stream reached them.)  The clock above stays the LRU order. */
#define STALE_S 10
static inline u16 now_s(void) { return (u16)((svcGetSystemTick() - t_init) / SYSCLOCK_ARM11); }

static Slot *claim(u32 blk)
{
    Slot *s = &slots[set_of(blk) * WAYS], *v = NULL, *junk = NULL;
    u16 ns = now_s();
    for (int i = 0; i < WAYS; i++) {
        if (s[i].state == 1)
            continue;
        if (!s[i].state) {
            v = &s[i];
            junk = NULL;
            break;
        }
        if (!v || s[i].used < v->used)
            v = &s[i];
        if (cheap(&s[i]) && (u16)(ns - s[i].born) >= STALE_S && (!junk || s[i].used < junk->used))
            junk = &s[i];
    }
    if (junk)
        v = junk;
    if (!v)
        return NULL;
    v->blk = blk;
    v->state = 1;
    v->from = 0;
    v->born = ns;
    v->used = ++clock_;
    return v;
}

/* lock held: the same, but only an empty slot - the preload never throws anything out */
static Slot *claim_empty(u32 blk)
{
    Slot *s = &slots[set_of(blk) * WAYS];
    for (int i = 0; i < WAYS; i++)
        if (!s[i].state) {
            s[i].blk = blk;
            s[i].state = 1;
            s[i].from = 0;
            s[i].used = ++clock_;
            return &s[i];
        }
    return NULL;
}

/* lock held: the game read this block in this session */
static inline void touch(u32 blk)
{
    if (!hot_on || (blk >= skip_lo && blk < skip_hi))
        return;
    u32 bit = 1u << (blk & 31);
    if (!(touched[blk >> 5] & bit)) {
        touched[blk >> 5] |= bit;
        touch_n++;
        touch_new++;
    }
}

/* lock held: ask the loader for a block; 1 = queued now */
static int enqueue(u32 blk, u32 cap)
{
    if (blk >= nblk || find(blk))
        return 0;
    for (u32 i = q_r; i != q_w; i++)                        /* already queued */
        if (q_blk[i % QN] == blk) {
            if (q_cap[i % QN] < cap)
                q_cap[i % QN] = (u8)cap;
            return 0;
        }
    if (q_w - q_r >= QN)
        return 0;
    q_blk[q_w % QN] = blk;
    q_cap[q_w % QN] = (u8)cap;
    q_w++;
    return 1;
}

/* ---- the loader thread ---------------------------------------------------------------------------------------- */

/* Read n blocks from 'blk' on in one card request into slots this thread has claimed, and publish them.
 * kind 1 = read-ahead, 2 = preload.
 * A preloaded block keeps the LRU stamp of the moment it was claimed - the start of the session: whatever the
 * game reads later is younger, so preloaded blocks the game does not come to make room before anything the
 * game has used since.  (Stamp 0, "older than everything", was tried first: in sets where hot blocks crowd, the
 * preloaded ones were then thrown out before the leftovers of the start-up - 45 missed blocks in a second
 * session of the rig's driving model against 29 with the claim stamp.) */
static void load_run(u32 blk, Slot **run, u32 n, int kind)
{
    static u8 buf[LOAD_MAX * BS];                           /* the slots are not next to each other in memory */
    u32 off = blk * BS, want = n * BS, len = want;
    if (len > rom_size - off)
        len = rom_size - off;                               /* the ROM's last block may be short: zeros after it */
    loader_card_begin();
    int ok = fseek(rom_ahead, (long)off, SEEK_SET) == 0 && fread(buf, 1, len, rom_ahead) == len;
    flag_set(&loader_card, 0);
    if (ok) {
        if (len < want)
            memset(buf + len, 0, want - len);
        for (u32 i = 0; i < n; i++)
            memcpy(mem + (u32)(run[i] - slots) * BS, buf + i * BS, BS);
    }
    cache_lock();
    for (u32 i = 0; i < n; i++) {
        run[i]->state = ok ? 2 : 0;
        run[i]->from = (u8)kind;
    }
    if (ok && kind == 1) {
        st_ahead += n;
        st_runs++;
    }
    if (ok && kind == 2)
        pre_done += n;
    cache_unlock();
}

/* One read-ahead request: the first queued block and the queued blocks that follow it without a gap, as far as
 * the first entry's cap allows (RUN_MAX at most).  One request of 16 KB costs the card less than two of 8 KB.
 * 1 = the queue was not empty. */
static int ahead_step(void)
{
    Slot *run[RUN_MAX];
    u32 n = 0, blk = 0, cap = RUN_MAX;
    int any = 0;
    cache_lock();
    while (q_r != q_w && n < cap) {
        u32 b = q_blk[q_r % QN];
        if (n && b != blk + n)
            break;                                          /* a gap: that is the next request */
        if (!n)
            cap = q_cap[q_r % QN] < RUN_MAX ? q_cap[q_r % QN] : RUN_MAX;
        q_r++;
        any = 1;
        Slot *s = find(b) ? NULL : claim(b);                /* the game may have read it meanwhile */
        if (!s) {
            if (n)
                break;
            continue;
        }
        if (!n)
            blk = b;
        run[n++] = s;
    }
    cache_unlock();
    if (n)
        load_run(blk, run, n, 1);
    return any;
}

/* One preload request: the next planned blocks in file order that are not in the cache and find an empty way,
 * up to PRE_RUN without a gap. */
static void preload_step(void)
{
    Slot *run[PRE_RUN];
    u32 n = 0, blk = 0, looked = 0;
    while (pre_next < nblk && !(plan[pre_next >> 5] >> (pre_next & 31) & 1))
        pre_next++;                                         /* (plan and pre_next are this thread's alone) */
    cache_lock();
    /* (at most 64 blocks looked at per call: the lock is never held for long) */
    while (pre_next < nblk && n < PRE_RUN && looked++ < 64 && (plan[pre_next >> 5] >> (pre_next & 31) & 1)) {
        u32 b = pre_next++;
        Slot *s = find(b) ? NULL : claim_empty(b);
        if (!s) {
            pre_skip++;                                     /* the game brought it in, or its set is full */
            if (n)
                break;
            continue;
        }
        if (!n)
            blk = b;
        run[n++] = s;
    }
    cache_unlock();
    if (n)
        load_run(blk, run, n, 2);
    if (pre_next >= nblk) {
        pre_on = 0;
        cache_lock();
        u32 done = pre_done, skipped = pre_skip;
        cache_unlock();
        port_trace("ROM cache: preload finished %lu s after the start, %lu of %lu blocks (%lu were there or had no "
                   "room)\n", (unsigned long)((svcGetSystemTick() - t_init) / SYSCLOCK_ARM11), (unsigned long)done,
                   (unsigned long)pre_plan, (unsigned long)skipped);
    }
}

static void hot_save(int at_exit);

static void ahead_main(void *arg)
{
    (void)arg;
    u64 saved = svcGetSystemTick(), quiet_from = 0;
    u32 quiet_card = 0;
    int watching = 0;                                       /* a save is due, waiting for a quiet moment */
    while (!flag_get(&ahead_quit)) {
        if (!pre_on)                                        /* idle: woken by the game, or to look at the clock */
            LightEvent_WaitTimeout(&ahead_go, 1000000000LL);
        /* what the game asked for always goes first */
        while (!flag_get(&ahead_quit) && ahead_step())
            ;
        if (flag_get(&ahead_quit))
            break;
        if (pre_on) {
            /* The card serves one request at a time.  A preload request is started only while the game thread
             * is not inside a read (it would wait for ours), and after each one comes a pause, so a preload
             * never takes the card for long.  Nothing is claimed before the check: the game never waits for a
             * slot whose request has not started. */
            if (flag_get(&port_game_reading))
                svcSleepThread(1000000);
            else {
                preload_step();
                svcSleepThread(PRE_PAUSE);
            }
        }
        /* The heat map is written every HOT_PERIOD if the session has new blocks.  The card serves one request
         * at a time and a write is slow (console test26: log writes took 38-690 ms, mostly about 400 ms, and ROM
         * reads that came meanwhile waited up to 105 ms): a game read that misses during the write stops the
         * game for that long.  New blocks mean the game IS missing, so the write waits for a quiet moment: no
         * miss and no wait of the game for HOT_QUIET seconds, and the game not inside a read right now (test26:
         * at a standstill and in menus nearly every second is quiet; in the 100 s of fast driving through new
         * streets there was no such gap).  If no such moment comes for another HOT_PERIOD it is written anyway:
         * a session that ends in a hang or by switching the console off must not lose everything.  That is one
         * write in 4 minutes of driving without a pause, next to the log writer's one every 5 s. */
        u64 now = svcGetSystemTick();
        if (hot_on && now - saved >= (u64)HOT_PERIOD * SYSCLOCK_ARM11) {
            cache_lock();
            u32 fresh = touch_new, card = game_card;
            cache_unlock();
            if (fresh < HOT_MIN_NEW) {                      /* nothing worth a write: look again in a period */
                saved = now;
                watching = 0;
            } else {
                if (!watching || card != quiet_card) {      /* the game was at the card since the last look */
                    watching = 1;
                    quiet_card = card;
                    quiet_from = now;
                }
                if ((now - quiet_from >= (u64)HOT_QUIET * SYSCLOCK_ARM11 ||
                     now - saved >= 2 * (u64)HOT_PERIOD * SYSCLOCK_ARM11) && !flag_get(&port_game_reading)) {
                    hot_save(0);
                    saved = svcGetSystemTick();
                    watching = 0;
                }
            }
        }
    }
}

/* ---- the heat map --------------------------------------------------------------------------------------------- */

static inline void put32(u8 *p, u32 v) { memcpy(p, &v, 4); }
static inline u32 get32(const u8 *p)
{
    u32 v;
    memcpy(&v, p, 4);
    return v;
}

/* The ROM's files (NitroFS: name table at header+0x40, allocation table at +0x48; the root directory's entries
 * are names with a length byte, files numbered from the root's first file id): the extent of the root file
 * 'name' (given in lower case).  0 = not found or the tables are not as expected. */
static int root_file(FILE *rom, const u8 *fnt, u32 fnt_size, u32 fat_off, u32 fat_size, const char *name, u32 *start,
                     u32 *end)
{
    u32 p = get32(fnt), id = fnt[4] | (u32)fnt[5] << 8, want = (u32)strlen(name);
    while (p < fnt_size && fnt[p]) {
        u32 len = fnt[p] & 0x7F, dir = fnt[p] & 0x80;
        p++;
        if (p + len + (dir ? 2 : 0) > fnt_size)
            break;
        if (dir) {
            p += len + 2;
            continue;
        }
        int same = len == want;
        for (u32 i = 0; same && i < len; i++)
            same = (fnt[p + i] | 0x20) == (u8)name[i];
        if (same) {
            u8 e[8];
            if (id * 8 + 8 > fat_size || fseek(rom, (long)(fat_off + id * 8), SEEK_SET) != 0 ||
                fread(e, 1, 8, rom) != 8)
                return 0;
            *start = get32(e);
            *end = get32(e + 4);
            return *start < *end && *end <= rom_size;
        }
        p += len;
        id++;
    }
    return 0;
}

/* the name hash of the game's archive directory (/ROM.TOC), of a name in capitals */
static u32 toc_hash(const char *name)
{
    u32 v = 0;
    for (; *name; name++) {
        v = (v + (u8)*name) * 1025u;
        v ^= v >> 6;
    }
    v *= 9u;
    v ^= v >> 11;
    return v * 32769u & 0xFFFFFFu;
}

/* The sound streams (the radio stations and the ambience: 30 streams of ADPCM, 8 KB a second each) are ONE
 * file of 42 MB, strippedwav.bin, inside the archive /ROM.WAD.  The game reads a stream front to back, which
 * read-ahead covers, and it does not come back to the same place (where a station is playing differs from one
 * session to the next).  As hot blocks they would only take the room of city data - one stream alone marks a
 * block a second, in 40 minutes as much as the whole preload - so that file is neither recorded nor preloaded.
 * (The first version of this left out /game.pak instead, taking it for the streams: that is the archive of the
 * city's 22626 small resources - the very data the heat map is for.  Everything else in the ROM counts.)
 * Its place: the root files ROM.TOC and ROM.WAD from the ROM's file tables; ROM.TOC is a u32 table size, then
 * entries of 8 bytes (3 bytes name hash, 3 bytes start / 256 inside ROM.WAD, u16 index into the size table),
 * a u32 count and the size table.  Everything is bounds-checked; anything unexpected: no range, every block
 * counts (then the streams are recorded too - wasteful, not wrong; the trace line at init shows the range). */
static void find_streams_file(FILE *rom)
{
    u8 h[16], *fnt = NULL, *toc = NULL;
    skip_lo = skip_hi = 0;
    if (fseek(rom, 0x40, SEEK_SET) != 0 || fread(h, 1, 16, rom) != 16)
        return;
    u32 fnt_off = get32(h), fnt_size = get32(h + 4), fat_off = get32(h + 8), fat_size = get32(h + 12);
    if (fnt_size < 8 || fnt_size > 0x40000 || fnt_off >= rom_size || fnt_size > rom_size - fnt_off ||
        fat_off >= rom_size || fat_size > rom_size - fat_off)
        return;
    fnt = malloc(fnt_size);
    u32 toc_lo = 0, toc_hi = 0, wad_lo = 0, wad_hi = 0;
    if (fnt && fseek(rom, (long)fnt_off, SEEK_SET) == 0 && fread(fnt, 1, fnt_size, rom) == fnt_size &&
        root_file(rom, fnt, fnt_size, fat_off, fat_size, "rom.toc", &toc_lo, &toc_hi) &&
        root_file(rom, fnt, fnt_size, fat_off, fat_size, "rom.wad", &wad_lo, &wad_hi) &&
        toc_hi - toc_lo >= 16 && toc_hi - toc_lo <= 0x100000) {
        u32 toc_len = toc_hi - toc_lo, wad_len = wad_hi - wad_lo;
        toc = malloc(toc_len);
        if (toc && fseek(rom, (long)toc_lo, SEEK_SET) == 0 && fread(toc, 1, toc_len, rom) == toc_len) {
            u32 tsize = get32(toc);
            u32 count = tsize % 8 == 0 && tsize <= toc_len - 8 ? get32(toc + 4 + tsize) : 0;
            if (count > (toc_len - 8 - tsize) / 4)
                count = 0;                                  /* (tsize is in range whenever count is not 0) */
            u32 key = toc_hash("STRIPPEDWAV.BIN");
            for (u32 at = 4; count && at < 4 + tsize; at += 8) {
                const u8 *e = toc + at;
                if ((e[0] | (u32)e[1] << 8 | (u32)e[2] << 16) != key)
                    continue;
                u32 start = (e[3] | (u32)e[4] << 8 | (u32)e[5] << 16) * 256u, si = e[6] | (u32)e[7] << 8;
                u32 size = si < count ? get32(toc + 8 + tsize + 4 * si) : 0;
                if (size && start < wad_len && size <= wad_len - start) {
                    skip_lo = (wad_lo + start + BS - 1) / BS;       /* only blocks that hold nothing else */
                    skip_hi = (wad_lo + start + size) / BS;
                    if (skip_hi < skip_lo)
                        skip_hi = skip_lo;
                }
                break;
            }
        }
    }
    free(toc);
    free(fnt);
}

/* Load romhot.bin: "loaded", or why not.  The file is used only if its length and every header field are the
 * expected ones; the heat bytes themselves need no check, any value is a valid heat (a map torn by a power-off
 * during the in-place rewrite is a mix of two good maps). */
static char hot_path[40];

/* One heat map file, the player's own or the build's seed: 1 = taken (its heat bytes are in heat0).  *sized (if
 * asked for) says the file has the right length, whatever its header says. */
static int hot_read(FILE *f, int *sized)
{
    if (sized)
        *sized = 0;
    if (fseek(f, 0, SEEK_END) != 0 || (u32)ftell(f) != HOT_HDR + nblk || fseek(f, 0, SEEK_SET) != 0)
        return 0;
    if (sized)
        *sized = 1;
    if (fread(hot_img, 1, HOT_HDR + nblk, f) != HOT_HDR + nblk || get32(hot_img) != HOT_MAGIC ||
        get32(hot_img + 4) != HOT_VERSION || get32(hot_img + 8) != rom_size || get32(hot_img + 12) != BS ||
        get32(hot_img + 16) != rom_code)
        return 0;
    memcpy(heat0, hot_img + HOT_HDR, nblk);
    return 1;
}

static const char *hot_load(void)
{
    snprintf(hot_path, sizeof hot_path, "%s/" HOT_NAME, port_save_dir);
    port_store_lock(-1);
    FILE *f = fopen(hot_path, "rb");
    if (!f) {
        port_store_unlock(0);
        /* The builder's product may carry a heat map recorded beforehand (romfs:/romhot.bin), so that the very
         * first start already preloads the city.  It is only where the heat starts: hot_path stays in the save
         * folder and hot_file_sized stays 0, so the first save creates the player's own file, and from then on
         * that one is loaded and the seed is never looked at again.  Same checks as for the player's file; a
         * seed that fails them (made for another ROM, say) or no seed at all is "none yet", as before. */
        const char *res = "none yet";
        FILE *seed = port_product ? fopen("romfs:/" HOT_NAME, "rb") : NULL;
        if (seed) {
            if (hot_read(seed, NULL))
                res = "seed from romfs";
            fclose(seed);
        }
        return res;
    }
    const char *res = hot_read(f, &hot_file_sized) ? "loaded" : "ignored (bad file)";
    fclose(f);
    port_store_unlock(0);
    return res;
}

/* Which blocks to preload: every hot one if they fit into the budget, else the hottest (whole heat levels from
 * the top, and of the level that does not fit whole, the blocks first in the file). */
static void hot_plan(void)
{
    u32 hist[256] = {0}, budget = nslots * PRE_PERCENT / 100;
    hot_n = pre_plan = 0;
    for (u32 b = 0; b < nblk; b++) {
        if (b >= skip_lo && b < skip_hi)
            heat0[b] = 0;                                   /* (a map from before the range was known) */
        hist[heat0[b]]++;
        hot_n += heat0[b] != 0;
    }
    u32 thr = 256, take = 0;                                /* levels >= thr are taken whole */
    while (thr > 1 && take + hist[thr - 1] <= budget)
        take += hist[--thr];
    u32 part = thr > 1 ? budget - take : 0;
    for (u32 b = 0; b < nblk; b++) {
        u32 h = heat0[b];
        if (h >= thr || (thr > 1 && h == thr - 1 && part)) {
            if (h < thr)
                part--;
            plan[b >> 5] |= 1u << (b & 31);
            pre_plan++;
        }
    }
}

/* Write the heat map.  New heat = the heat loaded at start, raised for every block the game has read in this
 * session (saturating at 255), lowered a little for the others - so the map follows where the player really
 * goes, and what was needed once long ago fades out.  It is always computed from the heat at start, so saving
 * several times in a session does not count the session several times.  The lowering starts only when the
 * session is HOT_PERIOD old: starting the game and leaving at once must not wear the map down.
 * The file is small and written with one request; when it already has the right length it is overwritten in
 * place (no cluster is freed or allocated).  Periodic saves happen only when the session has reached blocks it
 * had not read before, and in a quiet moment (ahead_main).
 * At exit the locks are only tried, never waited for.  The exit also runs after faults: one of the game thread
 * inside romcache_read (the known place, the copy to the game's buffer, is handled in romcache_exit; anywhere
 * else under the lock would mean the cache's own tables are broken), and a loader thread that died of a fault
 * keeps whatever it held.  Waiting for a lock nobody will ever give back would hang the exit before the stop
 * screen is shown (LightLock is not recursive and has no owner check); then the session's marks since the last
 * periodic save are lost instead. */
static int lock_try(LightLock *l)
{
    for (int i = 0; i < 20; i++) {                          /* (nobody else is left to hold it: 20 ms is plenty) */
        if (LightLock_TryLock(l) == 0)
            return 1;
        svcSleepThread(1000000);
    }
    return 0;
}

static void hot_save(int at_exit)
{
    if (!hot_on)
        return;
    if (!at_exit) {
        LightLock_Lock(&hot_lock);
        cache_lock();
    } else {
        if (!lock_try(&hot_lock)) {
            port_trace("ROM heat map: not saved at exit (a save was in progress)\n");
            return;
        }
        if (!lock_try(&lock)) {
            LightLock_Unlock(&hot_lock);
            port_trace("ROM heat map: not saved at exit (the cache lock is held)\n");
            return;
        }
    }
    u32 fresh = touch_new;
    int go = at_exit ? fresh > 0 : fresh >= HOT_MIN_NEW;
    if (go) {
        memcpy(hot_snap, touched, ((nblk + 31) / 32) * 4);
        touch_new = 0;
    }
    cache_unlock();
    if (go) {
        u64 t0 = svcGetSystemTick();
        int decay = t0 - t_init >= (u64)HOT_PERIOD * SYSCLOCK_ARM11;
        u8 *h = hot_img + HOT_HDR;
        for (u32 b = 0; b < nblk; b++) {
            u32 v = heat0[b];
            if (hot_snap[b >> 5] >> (b & 31) & 1)
                v = v + HEAT_UP > 255 ? 255 : v + HEAT_UP;
            else if (decay)
                v = v > HEAT_DOWN ? v - HEAT_DOWN : 0;
            h[b] = (u8)v;
        }
        put32(hot_img, HOT_MAGIC);
        put32(hot_img + 4, HOT_VERSION);
        put32(hot_img + 8, rom_size);
        put32(hot_img + 12, BS);
        put32(hot_img + 16, rom_code);
        loader_card_begin();
        /* product: the save archive's lock (open, write, close, commit; never waited for at exit) */
        int locked = port_storage_ok && port_store_lock(at_exit ? 50 : -1);
        FILE *f = locked && hot_file_sized ? fopen(hot_path, "r+b") : NULL;
        if (!f && locked)
            f = fopen(hot_path, "wb");
        int ok = 0;
        if (f) {
            setvbuf(f, NULL, _IONBF, 0);                    /* one write request, not a buffer at a time */
            ok = fwrite(hot_img, 1, HOT_HDR + nblk, f) == HOT_HDR + nblk;
            if (fclose(f) != 0)
                ok = 0;
        }
        if (locked)
            port_store_unlock(1);
        flag_set(&loader_card, 0);
        hot_file_sized = ok;                                /* after a failure the file may be anything: recreate */
        u32 ms = (u32)((svcGetSystemTick() - t0) * 1000 / SYSCLOCK_ARM11);
        if (!at_exit) {                                     /* (at exit nobody reads the counters any more) */
            cache_lock();
            if (ok) {
                st_saves++;
                if (ms > st_save_ms)
                    st_save_ms = ms;
            } else
                touch_new += fresh;                         /* try again next time */
            cache_unlock();
        }
    }
    LightLock_Unlock(&hot_lock);
}

/* Set up the heat map and the preload plan; the text says what was found. */
static const char *hot_init(FILE *rom)
{
    if (port_switch_off("nohot.txt"))
        return "off (nohot.txt)";
    if (!port_storage_ok)
        return "off (no save storage)";
    u32 words = (nblk + 31) / 32;
    heat0 = calloc(nblk ? nblk : 1, 1);
    hot_img = malloc(HOT_HDR + nblk);
    touched = calloc(words ? words : 1, 4);
    hot_snap = calloc(words ? words : 1, 4);
    plan = calloc(words ? words : 1, 4);
    if (!nblk || !heat0 || !hot_img || !touched || !hot_snap || !plan)
        return "off (no memory)";                           /* (a few KB that stay allocated) */
    u8 code[4] = {0};
    if (fseek(rom, 0x0C, SEEK_SET) == 0 && fread(code, 1, 4, rom) == 4)
        rom_code = get32(code);
    find_streams_file(rom);
    const char *res = hot_load();
    hot_plan();
    LightLock_Init(&hot_lock);
    hot_on = 1;
    return res;
}

/* ---- start and stop ------------------------------------------------------------------------------------------- */

int romcache_init(FILE *rom, const char *path)
{
    if (port_switch_off("nocache.txt")) {
        port_trace("ROM cache: off (nocache.txt)\n");
        return 0;
    }
    fseek(rom, 0, SEEK_END);
    rom_size = (u32)ftell(rom);
    fseek(rom, 0, SEEK_SET);
    nblk = (rom_size + BS - 1) / BS;
    /* As much as memory allows, keeping 8 MB for everything the game allocates later.  Steps of 2 MB at the
     * top: with 32/24/16 the console got 24 MB although more than 30 MB were free. */
    static const u32 mb[] = {32, 30, 28, 26, 24, 20, 16, 12, 8, 4};
#ifdef CTW_EMU
    mem = port_big_alloc(8u << 20);                         /* emulator build: the heaps are small, use the hole */
    if (mem)
        nslots = (8u << 20) / BS;
#endif
    for (unsigned i = 0; i < sizeof mb / sizeof mb[0] && !mem; i++) {
        u32 bytes = mb[i] << 20;
        u8 *p = malloc(bytes);
        if (!p)
            continue;
        void *spare = malloc(8u << 20);                     /* the geometry ring (4 MB) and the thread stacks come later */
        if (!spare) {
            free(p);
            continue;
        }
        free(spare);
        mem = p;
        nslots = bytes / BS;
    }
    if (!mem) {
        port_trace("ROM cache: no memory, reading from the card directly\n");
        return 0;
    }
    nsets = nslots / WAYS;
    nslots = nsets * WAYS;
    slots = nsets ? calloc(nslots, sizeof(Slot)) : NULL;
    rom_game = slots ? fopen(path, "rb") : NULL;
    if (!rom_game) {
        free(slots);
        slots = NULL;
        mem = NULL;                                         /* (the block memory stays allocated: never freed) */
        return 0;
    }
    setvbuf(rom_game, NULL, _IONBF, 0);
    LightLock_Init(&lock);
    LightEvent_Init(&ahead_go, RESET_ONESHOT);
    t_init = svcGetSystemTick();
    const char *hot = hot_init(rom);
    fseek(rom, 0, SEEK_SET);
    rom_ahead = port_switch_off("noahead.txt") ? NULL : fopen(path, "rb");
    if (rom_ahead) {
        setvbuf(rom_ahead, NULL, _IONBF, 0);
        pre_on = pre_plan != 0;                             /* (before the thread exists: it owns pre_on) */
        /* on the game's core, above it: it mostly waits for the card, and when a piece is done it must issue
         * the next at once (on core 1 it queued behind the 2D helper's 11 ms jobs) */
        s32 prio = 0x30;
        svcGetThreadPriority(&prio, CUR_THREAD_HANDLE);
        s32 p = prio > 0x19 ? prio - 1 : prio;
        ahead_thread = threadCreate(ahead_main, NULL, 0x4000, p, 0, false);
        if (!ahead_thread)
            ahead_thread = threadCreate(ahead_main, NULL, 0x4000, p, -2, false);
        ahead_on = ahead_thread != NULL;
    }
    if (!ahead_on)
        pre_plan = 0;                                       /* nobody to preload (the map is still kept) */
    port_trace("ROM cache: %lu KB in %lu blocks of 8 KB, read-ahead %s\n", (unsigned long)((nslots * BS) >> 10),
               (unsigned long)nslots, ahead_on ? "on" : "off");
    port_trace("ROM heat map: %s, %lu hot blocks, preload %lu (room for %lu), %d ways, streams file %08lX..%08lX "
               "left out\n", hot, (unsigned long)hot_n, (unsigned long)pre_plan,
               (unsigned long)(nslots * PRE_PERCENT / 100), WAYS, (unsigned long)(skip_lo * BS),
               (unsigned long)(skip_hi * BS));
    return 1;
}

void romcache_exit(void)
{
    /* After a fault of the game thread inside a cached read (main.c: the exception handler jumps back into
     * main(), which comes here) this thread still holds the cache lock: the copy to the game's bad address was
     * the faulting instruction.  The tables were complete before the copy began, so the lock is simply given
     * back - else the loader thread could hang on it instead of stopping (2 s of waiting before the stop screen)
     * and the session's part of the heat map would be lost, and that in the very sessions that are started
     * again at once. */
    if (game_copying) {
        game_copying = 0;
        cache_unlock();
    }
    int stopped = 1;
    if (ahead_on) {
        flag_set(&ahead_quit, 1);
        LightEvent_Signal(&ahead_go);
        stopped = threadJoin(ahead_thread, 2000000000ULL) == 0;
        ahead_on = 0;
    }
    /* what the session added since the last save - unless the loader did not stop in time (it hangs in a card
     * request, perhaps in its own save: the exit must not wait for the same card).  hot_save(1) waits for no
     * lock either (see lock_try). */
    if (mem && stopped)
        hot_save(1);
    /* the files only when the loader has stopped: newlib's fclose takes the FILE's lock, which a loader stuck in a
     * card request holds - the exit would wait for the card after all (review of test27).  The program ends anyway. */
    if (stopped && rom_ahead) {
        fclose(rom_ahead);
        rom_ahead = NULL;
    }
    if (stopped && rom_game) {
        fclose(rom_game);
        rom_game = NULL;
    }
}

/* ---- the game's reads ----------------------------------------------------------------------------------------- */

/* The game read blocks first..last ("missed": some of them came from the card).  Which blocks should the
 * loader fetch now?  Returns how many, from *from on, *cap = blocks per card request.
 *
 * A read belongs to a stream when it starts in the block the stream read last, in the next one, or anywhere in
 * what was already fetched ahead for it (the game skipped a little).  Several streams are followed at once; a
 * read that fits none starts a new one in place of the one not seen for longest - where a stream that is going
 * forward counts as 16 times younger than it is: the radio reads once in a while, and between two of its reads
 * the city loader reads dozens of small resources, each of which is a "stream" for a moment (with 8 entries and
 * plain LRU the sound streams lose their entry now and then: 8 more missed blocks in the 160 s of the rig's
 * driving model).
 *  - After a miss the next 4 blocks are fetched, as before test27 - a guess, in two requests of 2 blocks.
 *  - A stream that has advanced SEQ_RUN blocks is going forward: from then on it is topped up on hits too, 2
 *    blocks whenever fewer than 3 are left ahead of it.  Before test27 read-ahead followed misses only, so a
 *    steady stream (the radio) missed every fifth block.  A read of 3 blocks in a row gets there too and costs
 *    one more request of 16 KB; without this step a file of 6 blocks would miss a second time at its end.
 *  - A stream that has advanced SEQ_LONG blocks is a real one (a sound stream, a big file): 7-8 blocks stay
 *    fetched ahead of it, still 2 per request - at the 8 KB a second of a sound stream one request of 16 KB
 *    every 2 s. */
static u32 stream_note(u32 first, u32 last, int missed, u32 *from, u32 *cap)
{
    Stream *st = NULL, *old = NULL;
    u32 old_age = 0;
    for (int i = 0; i < NSTREAM; i++) {
        Stream *t = &streams[i];
        u32 age = ~0u;                                      /* an unused entry is taken first */
        if (t->stamp) {
            if (first >= t->last && (first <= t->last + 1 || first < t->upto)) {
                st = t;
                break;
            }
            age = stream_clock - t->stamp;                  /* in reads of the game */
            if (t->run >= SEQ_RUN)
                age >>= 4;
        }
        if (!old || age > old_age) {
            old = t;
            old_age = age;
        }
    }
    if (st) {
        if (last > st->last) {
            st->run += last - st->last;
            st->last = last;
        }
    } else {
        st = old;
        st->last = last;
        st->run = last - first;                             /* a read over several blocks is a stream already */
        st->upto = last + 1;
    }
    st->stamp = ++stream_clock;
    /* a miss inside a stream: what was asked for did not come in time (queue full, thrown out again, or the
     * game was faster) - ask again from here; blocks still queued or already loaded are not queued twice */
    if (missed || st->upto <= st->last)
        st->upto = st->last + 1;
    u32 want = 0, step = RUN_SPEC;
    if (st->run >= SEQ_LONG) {
        want = AHEAD_SEQ;
        step = RUN_MAX;
    } else if (st->run >= SEQ_RUN || missed)
        want = AHEAD_MISS;
    u32 have = st->upto - (st->last + 1), n = 0;
    while (have + n + step <= want)
        n += step;
    *from = st->upto;
    *cap = step;
    st->upto += n;
    return n;
}

/* the game's read: 1 = done, 0 = not done (no cache, a read error, or not wholly inside the ROM: the caller
 * reads directly and reports) */
int romcache_read(u32 src, void *dst, u32 len)
{
    if (!mem)
        return 0;
    if (src >= rom_size || len > rom_size - src)
        return 0;
    if (!len)
        return 1;
    static u8 run_buf[MAXRUN * BS];
    u8 *out = dst;
    u32 end = src + len, first = src / BS, last = (end - 1) / BS;
    int missed = 0, waiting = 0;
    u64 wait_t0 = 0;
    while (src < end) {
        u32 blk = src / BS, off = src % BS, n = BS - off;
        if (n > end - src)
            n = end - src;
        cache_lock();
        Slot *s = find(blk);
        if (s && s->state == 2) {
            s->used = ++clock_;
            if (cheap(s))
                s->born = now_s();
            if (!waiting)
                st_hits++;
            if (s->from == 1)
                st_used++;
            if (s->from == 2)
                st_pre_used++;
            s->from = 0;
            touch(blk);
            game_copying = 1;                               /* (the tables are done: only the copy is left) */
            memcpy(out, mem + (u32)(s - slots) * BS + off, n);
            game_copying = 0;
            cache_unlock();
            src += n;
            out += n;
            waiting = 0;
            continue;
        }
        if (s) {                                            /* the loader is filling it: wait, look again */
            if (!waiting)
                game_card++;
            cache_unlock();
            if (!waiting) {
                waiting = 1;
                st_waits++;
                wait_t0 = svcGetSystemTick();
            } else if (svcGetSystemTick() - wait_t0 >= SYSCLOCK_ARM11)
                return 0;
            svcSleepThread(100000);
            continue;
        }
        /* a miss (also when the loader gave the block up): claim the run of missing blocks this request needs
         * (up to MAXRUN), read them in one request */
        Slot *run[MAXRUN];
        u32 nrun = 0;
        for (u32 b2 = blk; b2 <= last && nrun < MAXRUN; b2++) {
            if (b2 != blk && find(b2))
                break;
            Slot *c = claim(b2);
            if (!c)
                break;
            touch(b2);
            run[nrun++] = c;
        }
        if (!nrun)
            touch(blk);
        game_card++;
        cache_unlock();
        missed = 1;
        waiting = 0;
        if (!nrun) {                                        /* every way of the set is being loaded: past the cache */
            if (fseek(rom_game, (long)src, SEEK_SET) != 0 || fread(out, 1, n, rom_game) != n)
                return 0;
            st_misses++;
            st_direct += n;
            src += n;
            out += n;
            continue;
        }
        u32 roff = blk * BS, want = nrun * BS, rlen = want;
        if (rlen > rom_size - roff)
            rlen = rom_size - roff;                         /* the ROM's last block may be short: zeros after it */
        int ok = fseek(rom_game, (long)roff, SEEK_SET) == 0 && fread(run_buf, 1, rlen, rom_game) == rlen;
        if (ok) {
            if (rlen < want)
                memset(run_buf + rlen, 0, want - rlen);
            for (u32 i = 0; i < nrun; i++)
                memcpy(mem + (u32)(run[i] - slots) * BS, run_buf + i * BS, BS);
        }
        cache_lock();
        for (u32 i = 0; i < nrun; i++)
            run[i]->state = ok ? 2 : 0;
        cache_unlock();
        if (!ok)
            return 0;
        st_misses += nrun;
        st_direct += rlen;
        u32 got = roff + want - src;                        /* bytes of this request the run covers */
        if (got > end - src)
            got = end - src;
        memcpy(out, run_buf + (src - roff), got);
        src += got;
        out += got;
    }
    if (ahead_on) {
        u32 from, cap, n = stream_note(first, last, missed, &from, &cap);
        if (n) {
            u32 queued = 0;
            cache_lock();
            for (u32 i = 0; i < n; i++)
                queued += (u32)enqueue(from + i, cap);
            cache_unlock();
            if (queued)
                LightEvent_Signal(&ahead_go);
        }
    }
    return 1;
}

/* Times the game thread went to the card or waited for the loader's card request (misses, waits).  Game thread
 * only (the counter is written there): rt_3ds.c tells by it whether a ROM read reached the card. */
u32 romcache_card_count(void)
{
    return game_card;
}

/* 1 = the loader thread is inside a card request now; *n = card requests it has started so far (any thread) */
int romcache_loader_card(u32 *n)
{
    *n = __atomic_load_n(&loader_card_n, __ATOMIC_RELAXED);
    return flag_get(&loader_card);
}

/* Called from the game thread.  "loaded/used": blocks the read-ahead fetched / of them read by the game for the
 * first time; "ahead runs": card requests of the read-ahead; "preload P of Q used U": blocks preloaded so far,
 * planned, and preloaded blocks the game read for the first time; "hot": blocks in the heat map at start;
 * "touched": blocks the game has read in this session; "saves": heat map writes, the longest in ms. */
void romcache_stats(char *out, u32 size)
{
    if (!mem) {
        snprintf(out, size, "cache off");
        return;
    }
    cache_lock();
    snprintf(out, size, "cache hits %lu misses %lu (read %lu KB) loaded %lu used %lu waits %lu; ahead runs %lu, "
             "preload %lu of %lu used %lu, hot %lu touched %lu saves %lu (max %lu ms)",
             (unsigned long)st_hits, (unsigned long)st_misses, (unsigned long)(st_direct >> 10),
             (unsigned long)st_ahead, (unsigned long)st_used, (unsigned long)st_waits, (unsigned long)st_runs,
             (unsigned long)pre_done, (unsigned long)pre_plan, (unsigned long)st_pre_used, (unsigned long)hot_n,
             (unsigned long)touch_n, (unsigned long)st_saves, (unsigned long)st_save_ms);
    st_hits = st_misses = st_ahead = st_waits = st_direct = st_used = st_runs = st_pre_used = 0;
    cache_unlock();
}
