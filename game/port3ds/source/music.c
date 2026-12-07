/* music.c - the PSP version's recordings in place of the DS game's music streams.
 *
 * The DS game plays its radio stations, character themes, city ambience and jingles as streams ("ambience" 0..29,
 * cWavStream): IMA-ADPCM 16 kHz mono from the ROM, decoded by the ARM9 into a 0x18000-byte PCM8 ring that loops on
 * sound channel 0.  The PSP version has the same streams as ATRAC3plus 44.1 kHz stereo (same mixes: the radio
 * correlates with the DS stream at a 64 ms offset).  tools/audio/psp_audio.py converts them on the Mac into
 * sdmc:/3ds/ctw/audio/aNN.ctwa (DSP-ADPCM, 32 kHz, blocks of 14336 samples per channel that can be started on their
 * own).  Here, while channel 0 plays that ring and a file for the game's current ambience exists, the DS channel is
 * muted (sound.c) and the file is played by the 3DS DSP on NDSP channels 1 (left / mono) and 2 (right), with channel
 * 0's volume and pan.  The radio starts where the game's virtual station clock says (wavtime[amb], ms, the same
 * clock the DS uses to pick its position), everything else from the start.
 * A thread of its own (core 0, above the game; it mostly sleeps) reads the file a block ahead.
 *
 * Extra radio stations: every file a30.ctwa .. a49.ctwa that exists is one more station of the car radio, between
 * the game's fifth station and "radio off" (radiox.h has the cycle and why the game must not know about them).
 * While one is selected the game streams its fifth station (ambience 13) and believes that it plays; this file
 * plays the extra file instead, from a clock of its own (wall time, so every extra station goes on "playing"
 * while another is heard).  Which extra station is selected is remembered here, for one car (the last one it was
 * selected in): music_radio_step(), called from the hook on the game's station buttons (rt.c radio_step).
 * test30: the files are still all found at start-up, but the port menu's "Extra radio" (port_set.xradio) decides
 * on the way: off = the station buttons step through the game's own five only, and an extra station that is
 * playing gives way to the game's fifth (which the game believed was playing all along); on = they are back in
 * the cycle.  noxradio.txt (no extra stations loaded at all) still wins. */
#include <3ds.h>
#include <stdio.h>
#include <string.h>
#include "port.h"
#include "music.h"
#include "radiox.h"
#include "carradio.h"

#define NAMB 30                                 /* the game's streams */
#define NFILE (RADIOX_FIRST + RADIOX_MAX)       /* ... and the extra radio stations a30..a49 */
#define NQ 4                                    /* blocks queued in the DSP */
#define WAVTIME 0x02171E5Cu                     /* u32 wavtime[30], ms (cWavStream) */
#define CUR_AMB (0x021714A0u + 0x50)            /* the ambience being streamed */

typedef struct Hdr {
    u32 magic, version, rate, channels, samples, block_frames, nblocks, loop;
    s16 coefs[16];
} Hdr;

static u8 have[NFILE];
static volatile int m_on, m_quit;
static Thread m_thread;
static LightEvent m_go;
/* The port menu pauses the game (test30): the recording on channels 1 and 2 is held with it.  The music thread
 * does one round of work under m_lock and none while m_paused, so a start it was in the middle of (start_play
 * un-pauses the channels at its end) cannot undo the pause. */
static LightLock m_lock;
static volatile int m_paused;
static int xs_switched_off;                     /* noxradio.txt */

/* requests from the sound thread */
static volatile int req_amb = -1;               /* -1 = nothing */
static volatile u32 req_seq, req_pos_ms;
static volatile s32 req_gl, req_gr;
/* what is playing (music thread) */
static volatile int cur_amb = -1;
static u32 cur_seq;
static FILE *cur_f;
static Hdr cur_h;
static u32 next_block, block_bytes;
static u8 *bufmem;
static ndspWaveBuf wb[2][NQ];
static int wb_n;                                 /* buffers handed out so far (round robin) */
static u32 st_starts, st_blocks, st_late;
/* This thread is inside a card request (open / seek / read of a .ctwa file) / how many it has started: for the
 * stall lines of rt_3ds.c (test28: the card serves one request at a time, a music read can hold up the game's). */
static volatile int m_card;
static volatile u32 m_card_n;

static inline void card_begin(void)
{
    __atomic_fetch_add(&m_card_n, 1u, __ATOMIC_RELAXED);
    __atomic_store_n(&m_card, 1, __ATOMIC_RELAXED);
}

static inline void card_end(void)
{
    __atomic_store_n(&m_card, 0, __ATOMIC_RELAXED);
}

int music_card(u32 *n)
{
    *n = __atomic_load_n(&m_card_n, __ATOMIC_RELAXED);
    return __atomic_load_n(&m_card, __ATOMIC_RELAXED);
}

/* ---- extra radio stations ---------------------------------------------------------------------------------- */
#define AUDIO_MGR 0x021818E4u
#define WAV (AUDIO_MGR + 0x29D8u)               /* the game's cWavStream */
#define WAV_RADIO_ON (WAV + 0x1E)               /* u8: the radio is enabled */
#define WAV_STATION (WAV + 0x20)                /* s8: station index of the car, 0..4, 5 = off */
#define WAV_PAUSE_AMB (WAV + 0x22)              /* s16: stream chosen by the pause menu's radio page, -1 = none */
#define WAV_FORCED (WAV + 0x7D)                 /* u8: a mission forces a stream (ForceRadio) */
#define WAV_IN_VEHICLE (WAV + 0x80)             /* u32: the player is in a vehicle */
#define WAV_TRACK_ON (WAV + 0x84)               /* u8: the vehicle's music is allowed (DisableAmbientTrack) */
#define AMB_OVERRIDE 0x02158801u                /* s8: a stream that overrides everything, -1 = none */
#define PLAYER_INDEX 0x027E06F4u
#define PLAYER_TABLE 0x027E06F8u
static int xs_n;                                /* number of extra stations */
static u8 xs_id[RADIOX_MAX];                    /* their files (30..49), in order */
static u32 xs_dur[RADIOX_MAX], xs_off[RADIOX_MAX];   /* length and start offset of the station clock, ms */
static char xs_name[RADIOX_MAX][24];            /* for the trace (audio/stations.txt), may be empty */
static u64 xs_t0;                               /* osGetTime() when the clocks were started */
#define XS_HOLD_MS 250                          /* how long a one-tick "no extra station" is ignored */
#define XS_GAP_MS 900                           /* silence after a press among the extra stations ("retuning") */
static volatile u32 xs_press_ms;                /* (u32)osGetTime() of the last such press */
static LightLock xs_lock;                       /* for xs: game thread (buttons) / sound thread */
static RadioX xs;                               /* the extra station selected (0 = none, 1..xs_n) and in which car */
#define VEH_STATION 0x417u                      /* u8 in cVehicle: the car's station index, 6 = no radio */

int music_init(void)
{
    if (port_switch_off("nomusic.txt")) {
        port_trace("music: off (nomusic.txt)\n");
        return 0;
    }
    u32 n = 0;
    int extras = !port_switch_off("noxradio.txt");
    xs_switched_off = !extras;
    u32 seed = (u32)svcGetSystemTick() ^ (u32)osGetTime();
    LightLock_Init(&xs_lock);
    xs_t0 = osGetTime();
    xs_press_ms = (u32)xs_t0 - 0x40000000u;      /* long ago */
    for (int a = 0; a < NFILE; a++) {
        char name[64];
        snprintf(name, sizeof name, "%s/a%02d.ctwa", port_audio_dir, a);
        FILE *f = fopen(name, "rb");
        Hdr h;
        if (f && fread(&h, sizeof h, 1, f) == 1 && h.magic == 0x41575443u && h.version == 1 && h.channels >= 1 &&
            h.channels <= 2 && h.block_frames == 1024 && h.nblocks && h.rate) {
            if (a < NAMB) {
                have[a] = 1;
                n++;
            } else if (extras && xs_n < RADIOX_MAX) {
                u64 dur = (u64)h.samples * 1000 / h.rate;
                have[a] = 1;
                xs_id[xs_n] = (u8)a;
                xs_dur[xs_n] = dur > 0xFFFFFFFFu ? 0xFFFFFFFFu : (u32)dur;
                xs_off[xs_n] = xs_dur[xs_n] ? radiox_rand(&seed) % xs_dur[xs_n] : 0;
                xs_n++;
            }
        }
        if (f)
            fclose(f);
    }
    if (xs_n) {                                  /* optional names, one "NN name" per line */
        char sname[48];
        snprintf(sname, sizeof sname, "%s/stations.txt", port_audio_dir);
        FILE *f = fopen(sname, "r");
        char line[80];
        while (f && fgets(line, sizeof line, f)) {
            int id = 0, at = 0;
            while (line[at] >= '0' && line[at] <= '9' && at < 3)
                id = id * 10 + (line[at++] - '0');
            if (!at)
                continue;
            while (line[at] == ' ' || line[at] == '\t')
                at++;
            for (int i = 0; i < xs_n; i++)
                if (xs_id[i] == id) {
                    snprintf(xs_name[i], sizeof xs_name[i], "%s", line + at);
                    xs_name[i][strcspn(xs_name[i], "\r\n")] = 0;
                }
        }
        if (f)
            fclose(f);
    }
    n += (u32)xs_n;
    if (!n) {
        port_trace("music: no files in %s (the DS streams play)\n", port_audio_dir);
        return 0;
    }
    bufmem = linearAlloc(NQ * (16 + 2 * 1024 * 8));
    if (!bufmem) {
        port_trace("music: no memory\n");
        return 0;
    }
    LightEvent_Init(&m_go, RESET_ONESHOT);
    LightLock_Init(&m_lock);
    m_on = 1;
    return (int)n;
}

static void stop_play(void)
{
    if (cur_amb < 0)
        return;
    ndspChnWaveBufClear(1);
    ndspChnWaveBufClear(2);
    if (cur_f)
        fclose(cur_f);
    cur_f = NULL;
    cur_amb = -1;
}

/* the next block of the file into buffer slot k and queue it on the channel(s); 0 = the end (not looped) */
static int queue_block(int k, int first)
{
    if (next_block >= cur_h.nblocks) {
        if (!cur_h.loop)
            return 0;
        next_block = 0;
    }
    u8 *b = bufmem + k * (16 + 2 * 1024 * 8);
    card_begin();
    int ok = fseek(cur_f, (long)(64 + next_block * block_bytes), SEEK_SET) == 0 && fread(b, 1, block_bytes, cur_f) == block_bytes;
    card_end();
    if (!ok)
        return 0;
    u32 spb = 1024 * 14, left = cur_h.samples - next_block * spb;
    u32 ns = left < spb ? left : spb;
    DSP_FlushDataCache(b, block_bytes);
    static ndspAdpcmData ad[2][NQ];
    for (u32 c = 0; c < cur_h.channels; c++) {
        ndspWaveBuf *w = &wb[c][k];
        memset(w, 0, sizeof *w);
        w->data_adpcm = b + 16 + c * 1024 * 8;
        w->nsamples = ns;
        if (first) {
            const s16 *hist = (const s16 *)(b + 4 * c);
            ad[c][k].index = b[16 + c * 1024 * 8];
            ad[c][k].history0 = hist[0];
            ad[c][k].history1 = hist[1];
            w->adpcm_data = &ad[c][k];
        }
        ndspChnWaveBufAdd(1 + (int)c, w);
    }
    next_block++;
    st_blocks++;
    return 1;
}

static void start_play(int amb, u32 pos_ms)
{
    stop_play();
    char name[64];
    snprintf(name, sizeof name, "%s/a%02d.ctwa", port_audio_dir, amb);
    card_begin();
    cur_f = fopen(name, "rb");
    int ok = cur_f && fread(&cur_h, sizeof cur_h, 1, cur_f) == 1;
    card_end();
    if (!ok) {
        if (cur_f)
            fclose(cur_f);
        cur_f = NULL;
        have[amb] = 0;
        return;
    }
    setvbuf(cur_f, NULL, _IONBF, 0);
    block_bytes = 16 + cur_h.channels * 1024 * 8;
    u64 dur_ms = (u64)cur_h.samples * 1000 / cur_h.rate;
    u64 pos = dur_ms ? (pos_ms % dur_ms) : 0;
    next_block = (u32)(pos * cur_h.rate / 1000 / (1024 * 14));
    for (u32 c = 0; c < cur_h.channels; c++) {
        int ch = 1 + (int)c;
        ndspChnReset(ch);
        ndspChnSetInterp(ch, NDSP_INTERP_LINEAR);
        ndspChnSetRate(ch, (float)cur_h.rate);
        ndspChnSetFormat(ch, NDSP_FORMAT_MONO_ADPCM);
        ndspChnSetAdpcmCoefs(ch, (u16 *)cur_h.coefs);
        ndspChnSetPaused(ch, true);
    }
    cur_amb = amb;
    u32 first_block = next_block;                /* the log line: queue_block wraps next_block on a looped file */
    wb_n = 0;
    for (int k = 0; k < NQ; k++)
        if (queue_block(k, k == 0))
            wb_n++;
    for (u32 c = 0; c < cur_h.channels; c++)
        ndspChnSetPaused(1 + (int)c, false);
    st_starts++;
    port_event("music: %s %d from %lu.%03lu s (block %lu of %lu)\n", amb >= NAMB ? "extra station file" : "ambience",
               amb, (u32)(pos / 1000), (u32)(pos % 1000), first_block, cur_h.nblocks);
}

static void set_volume(void)
{
    float l = (float)req_gl / 32768.f, r = (float)req_gr / 32768.f;
    float mix[12] = {0};
    if (cur_h.channels == 1) {
        mix[0] = l;
        mix[1] = r;
        ndspChnSetMix(1, mix);
    } else {
        mix[0] = l;
        ndspChnSetMix(1, mix);
        mix[0] = 0;
        mix[1] = r;
        ndspChnSetMix(2, mix);
    }
}

/* one round of the music thread (under m_lock, never while the port menu has paused the sound) */
static void m_round(void)
{
    int amb = req_amb;
    u32 seq = req_seq;
    if (amb < 0 || amb >= NFILE || !have[amb]) {
        stop_play();
        return;
    }
    if (amb != cur_amb || seq != cur_seq) {
        cur_seq = seq;
        start_play(amb, req_pos_ms);
        if (cur_amb < 0)
            return;
    }
    set_volume();
    /* refill: a buffer the DSP has finished gets the next block */
    for (int k = 0; k < NQ; k++) {
        ndspWaveBuf *w = &wb[0][k];
        if (w->status == NDSP_WBUF_DONE) {
            if (cur_h.channels == 2 && wb[1][k].status != NDSP_WBUF_DONE)
                continue;                                         /* the right channel is still on it */
            if (!queue_block(k, 0)) {
                int busy = 0;
                for (int j = 0; j < NQ; j++)
                    busy += wb[0][j].status == NDSP_WBUF_QUEUED || wb[0][j].status == NDSP_WBUF_PLAYING;
                if (!busy)
                    stop_play();                                  /* a jingle has ended */
                break;
            }
        }
    }
    int queued = 0;
    for (int k = 0; k < NQ; k++)
        queued += wb[0][k].status == NDSP_WBUF_QUEUED || wb[0][k].status == NDSP_WBUF_PLAYING;
    if (cur_amb >= 0 && queued == 0 && cur_h.loop)
        st_late++;
}

static void m_main(void *arg)
{
    (void)arg;
    while (!m_quit) {
        LightEvent_WaitTimeout(&m_go, 20000000LL);
        LightLock_Lock(&m_lock);
        if (!m_paused)
            m_round();
        LightLock_Unlock(&m_lock);
    }
    stop_play();
}

void music_pause(int on)
{
    if (!m_on)
        return;
    LightLock_Lock(&m_lock);                     /* the music thread is between two rounds */
    m_paused = on;
    ndspChnSetPaused(1, on != 0);                /* (a channel without buffers just keeps the flag) */
    ndspChnSetPaused(2, on != 0);
    LightLock_Unlock(&m_lock);
    if (!on)
        LightEvent_Signal(&m_go);
}

int music_extras(void)
{
    return xs_switched_off ? -1 : m_on ? xs_n : 0;
}

int music_start_thread(void)
{
    if (!m_on)
        return 0;
    s32 prio = 0x30;
    svcGetThreadPriority(&prio, CUR_THREAD_HANDLE);
    m_thread = threadCreate(m_main, NULL, 0x4000, prio > 0x19 ? prio - 1 : prio, 0, false);
    if (!m_thread)
        m_thread = threadCreate(m_main, NULL, 0x4000, prio > 0x19 ? prio - 1 : prio, -2, false);
    if (!m_thread) {
        m_on = 0;
        port_trace("music: thread not started\n");
        return 0;
    }
    u32 n = 0;
    for (int a = 0; a < NAMB; a++)
        n += have[a];
    port_trace("music: %lu PSP recordings in %s\n", n, port_audio_dir);
    for (int i = 0; i < xs_n; i++)
        port_trace("music: extra radio station %d of %d: a%02d.ctwa %s, %lu s, clock starts at %lu s\n", i + 1, xs_n,
                   xs_id[i], xs_name[i], xs_dur[i] / 1000, xs_off[i] / 1000);
    return 1;
}

void music_exit(void)
{
    if (!m_on || !m_thread)
        return;
    m_quit = 1;
    LightEvent_Signal(&m_go);
    threadJoin(m_thread, 2000000000ULL);
    m_on = 0;
}

/* ---- extra radio stations: which one, if any ------------------------------------------------------------------ */
/* an object of the game: in the main RAM or in the DTCM (on foot the player's vehicle reference is the game's
 * static "null" reference at 0x027E0080), with room for the fields read here */
static int game_ptr(u32 a)
{
    return !(a & 3) && ((a >= 0x02000000u && a < 0x02400000u - 0x800u) || (a >= 0x027E0000u && a < 0x027E4000u - 0x800u));
}

/* the car the player sits in, as the game's HUD finds it (CarHasGotARadio of Gui::cInCarShortcuts: player table
 * 0x027E06F8[current player 0x027E06F4] -> +0x19C weak reference -> cVehicle); 0 = none.  Called on the sound
 * thread while the game runs: every pointer is checked to lie in the game's memory before it is followed (the
 * same function is in rt.c for the game thread). */
static u32 player_vehicle(void)
{
    u32 i = *(volatile u32 *)PLAYER_INDEX;
    if (i >= 8)
        return 0;
    u32 pl = *(volatile u32 *)(PLAYER_TABLE + 4 * i);
    if (!game_ptr(pl))
        return 0;
    u32 ref = *(volatile u32 *)(pl + 0x19C);
    if (!game_ptr(ref))
        return 0;
    u32 veh = *(volatile u32 *)ref;
    return game_ptr(veh) ? veh : 0;
}

/* The game's "next / previous station" button was pressed (game thread, rt.c radio_step -> pal_radio_step).
 * 1 = the press stays among the extra stations: the game's own function must not run. */
int music_radio_step(int dir, u32 index, u32 vehicle)
{
    int n = port_set.xradio ? xs_n : 0;          /* the menu's "Extra radio off": the cycle of the game's own five */
    if (!vehicle || !m_on || !n) {
        port_event("radio: %s, game station index %lu, car %08lX: the game's own function (%s)\n",
                   dir > 0 ? "next" : "previous", index, vehicle,
                   !vehicle ? "no car radio in use" : xs_n && m_on ? "extra stations off in the menu" : "no extra stations");
        if (!n && vehicle && m_on) {
            LightLock_Lock(&xs_lock);
            xs.sel = 0;
            LightLock_Unlock(&xs_lock);
        }
        return 0;
    }
    LightLock_Lock(&xs_lock);
    int was = radiox_in_car(&xs, vehicle);
    int handled = radiox_press(&xs, dir, (int)index, vehicle, n);
    int x = radiox_in_car(&xs, vehicle);
    if (handled)
        xs_press_ms = (u32)osGetTime();          /* the game does not restart its stream: a short pause of our own
                                                    (set under the lock: the sound thread sees both or neither) */
    LightLock_Unlock(&xs_lock);
    if (x)
        port_event("radio: %s, game station index %lu, car %08lX -> extra station %d of %d (a%02d.ctwa %s)%s\n",
                   dir > 0 ? "next" : "previous", index, vehicle, x, xs_n, xs_id[x - 1], xs_name[x - 1],
                   handled ? "" : "; the game's own function steps its index to 4");
    else
        port_event("radio: %s, game station index %lu, car %08lX, extra station %d -> none: %s\n",
                   dir > 0 ? "next" : "previous", index, vehicle, was,
                   handled ? "the game's station 4 plays" : "the game's own function steps its index");
    return handled;
}

/* Any thread (test30, the station icon of the in-car HUD, radioicon.c): the file number (30..49) of the extra
 * station selected in the car the player sits in now, 0 = none.  Only while that car's own station index is the
 * host index 4: the game then shows station 5's icon, which radioicon.c covers with the extra station's.  (The
 * sound thread's extra_station() is stricter - a mission's forced stream, the pause menu's radio page - but those
 * do not change the HUD icon, which follows the car's index.) */
int music_extra_selected(void)
{
    if (!m_on || !xs_n || !port_set.xradio)       /* the menu's "Extra radio off": station 5 plays (review) */
        return 0;
    u32 veh = player_vehicle();
    if (!veh || *(volatile u8 *)(veh + VEH_STATION) != RADIOX_HOST_INDEX)
        return 0;
    LightLock_Lock(&xs_lock);
    int x = radiox_in_car(&xs, veh);
    LightLock_Unlock(&xs_lock);
    int id = x > 0 && x <= xs_n ? xs_id[x - 1] : 0;
    return id > 0 && id < NFILE && have[id] ? id : 0;    /* a file that failed to play: the game's own icon */
}

/* ---- extra stations in the cars themselves (test33, the user's wish) -------------------------------------------
 * The game gives every car its own station when it is made (cVehicle ctor: the model's byte +0x8D of its
 * cVehicleInfo record, 0..5, 6 = no radio) - the gangs' cars have theirs (the yellow Jamaicans' Manana plays the
 * reggae station).  With the extra stations on, a car the player gets into now plays one of them instead with a
 * chance that depends on its kind: the gangs' cars their genre (cars of the Jamaicans dancehall, the Russians'
 * Vladivostok FM, the Triads' Chinese classics, the bikers metal ...), other cars by type.  It is decided once per
 * car (the table below, by the cVehicle's address and model) and kept: leaving and coming back plays the same, a
 * station picked in the car stays.  rt.c (h_pveh_station, every update in a car, where the game copies the car's
 * station byte to the stream) asks music_vehicle_radio and writes what it returns into the car's byte: 4 = the host
 * index on which an extra station plays (radiox.h).  The menu's "Extra radio off" sets cars that play one back to
 * their own station; on again, the same extra station comes back (if the station was not changed meanwhile).
 * xs (sel, veh) stays the state of the car the player sits in now; the table keeps the others. */
typedef struct { u32 veh, seen; u8 model, own, roll, sel, state, roll_was; } CarRadio;
enum { CR_NEW, CR_DONE, CR_RESTORED };
#define NCAR 64
static CarRadio cars[NCAR];
static int car_cur = -1;
static unsigned long car_seed;
static u32 car_n;

/* the genre groups and the roll itself: carradio.h (pure, host test engine/tools/carradio_test.c) */
static u8 car_dice(u32 model)
{
    u8 ids[RADIOX_MAX];
    if (!xs_n)
        return 0;
    if (!car_seed)
        car_seed = (unsigned long)osGetTime() ^ 0x5EED1234ul;
    for (int i = 0; i < xs_n; i++)
        ids[i] = have[xs_id[i]] ? xs_id[i] : 0;  /* a file that failed to play is out */
    return (u8)carradio_pick(model, ids, xs_n, &car_seed);
}

/* game thread, every update while the player sits in a car with a radio (cur = its station byte 0..5, pending = the
 * pause menu's radio page pick or -1): the byte to write into the car, -1 = leave it */
int music_vehicle_radio(u32 veh, u32 model, u32 cur, int pending)
{
    if (!m_on || !xs_n || cur > 5)
        return -1;
    int ret = -1, e = -1, oldest = 0;
    LightLock_Lock(&xs_lock);
    for (int i = 0; i < NCAR; i++) {
        if (cars[i].veh == veh) {
            e = i;
            break;
        }
        if (cars[i].seen < cars[oldest].seen)
            oldest = i;
    }
    int fresh = e < 0 || cars[e].model != (u8)model;   /* (the same address with another model: a new car) */
    if (fresh) {
        if (e < 0)
            e = car_cur != oldest ? oldest : (oldest + 1) % NCAR;
        cars[e] = (CarRadio){veh, 0, (u8)model, (u8)cur, port_set.xradio ? car_dice(model) : 0, 0, CR_NEW, 0};
        if (car_cur == e)
            car_cur = -1;                        /* (its xs state belongs to the old car) */
    }
    if (car_cur != e || xs.veh != veh) {         /* another car than last time: xs follows it */
        if (car_cur >= 0 && car_cur < NCAR && cars[car_cur].veh == xs.veh)
            cars[car_cur].sel = (u8)xs.sel;
        car_cur = e;
        xs.veh = veh;
        xs.sel = cars[e].sel;
    }
    CarRadio *c = &cars[e];
    c->seen = ++car_n;
    c->sel = (u8)xs.sel;                         /* presses and "forgotten" act on xs */
    if (pending != -1) {                         /* the player picked a station on the pause menu: that one */
        if (c->state == CR_NEW)
            c->state = CR_DONE;
    } else if (port_set.xradio) {
        if (c->state == CR_NEW) {
            c->state = CR_DONE;
            if (c->roll && cur == c->own) {
                c->sel = c->roll;
                xs.sel = c->roll;
                ret = RADIOX_HOST_INDEX;
            }
        } else if (c->state == CR_RESTORED) {
            c->state = CR_DONE;
            if (c->roll_was && cur == c->own) {
                c->sel = c->roll_was;
                xs.sel = c->roll_was;
                ret = RADIOX_HOST_INDEX;
            }
        }
    } else if (c->state == CR_DONE && c->sel && cur == RADIOX_HOST_INDEX) {
        c->roll_was = c->sel;                    /* the extra stations are off: back to the car's own station */
        c->sel = 0;
        xs.sel = 0;
        c->state = CR_RESTORED;
        ret = c->own;
    } else if (c->state == CR_NEW) {
        c->state = CR_DONE;                      /* got in while they were off: nothing to undo later */
    }
    int sel = c->sel;
    LightLock_Unlock(&xs_lock);
    static u32 nlog;
    if ((fresh || ret >= 0) && nlog++ < 300) {
        if (ret == RADIOX_HOST_INDEX)
            port_event("radio: car %08lX model %lu (own station %lu): extra station a%02d %s\n", veh, model, cur,
                       xs_id[sel - 1], xs_name[sel - 1]);
        else if (ret >= 0)
            port_event("radio: car %08lX model %lu: extra stations off, back to its own station %d\n", veh, model, ret);
        else
            port_event("radio: car %08lX model %lu: its own station %lu%s\n", veh, model, cur,
                       pending != -1 ? " (picked on the pause menu)" : "");
    }
    return ret;
}

/* sound thread: the extra station (1..xs_n) that is to be heard in place of the game's stream 'a', 0 = none.
 * Only when the game plays ambience 13 because the station index of the car the player sits in says so (*host =
 * 1 then, with or without an extra station) - not a stream forced by a mission, the pause menu's radio page or
 * a cutscene. */
static int extra_station(u32 a, int *host)
{
    *host = 0;
    if (!xs_n)
        return 0;
    if (!port_set.xradio)                        /* switched off in the menu: the game's own station plays.  The
                                                    selection is kept (test33): the car goes back to its own
                                                    station on the game thread (music_vehicle_radio) */
        return 0;
    static u64 moved_since;                      /* since when the car's own station index is not 4 */
    u32 veh = player_vehicle();
    int forgotten = 0;
    LightLock_Lock(&xs_lock);
    int x = radiox_in_car(&xs, veh);
    if (x && *(volatile u8 *)(veh + VEH_STATION) != RADIOX_HOST_INDEX) {
        /* the car's station was changed elsewhere (the pause menu's radio page): the extra station is forgotten.
         * Not at once: after "previous" from "off" the car's byte follows a frame later. */
        u64 now = osGetTime();
        if (!moved_since)
            moved_since = now;
        else if (now - moved_since > 1500) {
            forgotten = x;
            xs.sel = 0;
        }
        x = 0;
    } else
        moved_since = 0;
    LightLock_Unlock(&xs_lock);
    if (forgotten)
        port_event("radio: the car's station index is %u now, extra station %d forgotten\n",
                   *(volatile u8 *)(veh + VEH_STATION), forgotten);
    if (!veh || a != RADIOX_HOST_AMB || *(volatile s8 *)WAV_STATION != RADIOX_HOST_INDEX)
        return 0;
    if (*(volatile u8 *)WAV_FORCED || *(volatile s16 *)WAV_PAUSE_AMB != -1 || *(volatile s8 *)AMB_OVERRIDE != -1)
        return 0;
    if (!*(volatile u32 *)WAV_IN_VEHICLE || !*(volatile u8 *)WAV_TRACK_ON || !*(volatile u8 *)WAV_RADIO_ON)
        return 0;
    *host = 1;
    return x;
}

/* sound thread, every driver tick: channel 0 plays the stream ring (stream_on, a new start counts up 'starts');
 * gains as the DS channel has them.  1 = channel 0 must be silent (the recording plays instead). */
int music_update(int stream_on, u32 starts, s32 gl, s32 gr)
{
    if (!m_on)
        return 0;
    static u32 last_starts;
    /* where a radio stream of the game was when the game last started it, and when that was: the position to
     * come back to when an extra station is left while the game's stream simply went on (wavtime[] only moves
     * when the game stops or starts a stream) */
    static u32 base_amb = NAMB, base_pos;
    static u64 base_time;
    int amb = -1, x = 0, host = 0, gap = 0;      /* amb = the file to play: 0..29 the game's stream, 30.. extra */
    u32 a = NAMB;
    if (stream_on) {
        a = *(volatile u32 *)CUR_AMB;
        if (a < NAMB) {
            x = extra_station(a, &host);
            if (x && !have[xs_id[x - 1]])
                x = 0;                           /* the file could not be opened: the game's station plays */
            /* Debounce (review of test28): one of the game flags extra_station() reads can flicker for a single
             * sound tick (no restart of the game's stream); that tick played station 5 for a moment and the
             * next one restarted the extra file from its clock - an audible re-cut.  An extra station that is
             * still selected (xs.sel) on the host stream keeps playing for up to XS_HOLD_MS of "no". */
            static int hold_x;
            static u64 hold_ms;
            u64 now = osGetTime();
            if (x) {
                hold_x = x;
                hold_ms = now;
            } else if (hold_x && xs.sel == hold_x && a == RADIOX_HOST_AMB && now - hold_ms < XS_HOLD_MS) {
                x = hold_x;
                host = 1;
            } else {
                hold_x = 0;
            }
            if (host && (u32)osGetTime() - xs_press_ms < XS_GAP_MS)
                gap = 1;                         /* just "retuned" among the extra stations: nothing for a moment */
            else if (x)
                amb = xs_id[x - 1];
            else if (have[a])
                amb = (int)a;
        }
    }
    req_gl = gl;
    req_gr = gr;
    if (amb != req_amb || starts != last_starts) {
        int restarted = starts != last_starts;   /* the game started the stream channel (again) */
        last_starts = starts;
        static u32 nlog;
        if (stream_on && nlog < 40) {
            nlog++;
            port_trace("music: stream on channel 0, ambience word %08lX, wavtime %lu\n", *(volatile u32 *)CUR_AMB,
                       amb >= 0 ? *(volatile u32 *)(WAVTIME + 4u * a) : 0);
        }
        int radio = a == 0 || a == 2 || a == 11 || a == 12 || a == 13;
        if (radio && (restarted || a != base_amb)) {
            base_amb = a;
            base_pos = *(volatile u32 *)(WAVTIME + 4u * a);
            base_time = osGetTime();
        }
        /* an extra station already playing goes on by itself when the game merely restarts its (muted) stream:
         * restarting the file from its clock re-cut the sound every few seconds (emulator, test28: the game
         * restarted ambience 13 twice in 3 s while extra station 3 played) */
        if (amb >= 0 && !(x && amb == req_amb && restarted)) {
            if (x)
                req_pos_ms = radiox_pos_ms(osGetTime(), xs_t0, xs_off[x - 1], xs_dur[x - 1]);
            else if (radio && !restarted && a == base_amb && xs_n)
                req_pos_ms = base_pos + (u32)(osGetTime() - base_time);   /* back from an extra station */
            else
                req_pos_ms = radio ? *(volatile u32 *)(WAVTIME + 4u * a) : 0;
            req_seq++;
        }
        req_amb = amb;
        LightEvent_Signal(&m_go);
    }
    return amb >= 0 || gap;
}

void music_stats(char *out, u32 size)
{
    snprintf(out, size, "music %s: amb %d starts %lu blocks %lu late %lu", m_on ? "on" : "off", cur_amb, st_starts,
             st_blocks, st_late);
    st_starts = st_blocks = st_late = 0;
}
