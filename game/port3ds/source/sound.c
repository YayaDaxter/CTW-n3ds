/* sound.c - the DS sound driver for the port.
 *
 * On a DS the sound is made by the second processor (ARM7): the game (ARM9, NNS sound library) only sends it lists
 * of commands - "start this sequence with this bank", "play this buffer on channel 5", "tell me every 4096
 * samples" - through the inter-processor FIFO.  The port has no ARM7, so until test17 the commands went nowhere.
 * This file is that driver, written anew for the port: the command interpreter, the sequence player (SSEQ byte
 * code, 16 players, 32 tracks), the instrument layer (banks, wave archives, envelopes, LFO, sweep), the 16
 * hardware channels (PCM8, PCM16, IMA-ADPCM, square waves, noise) mixed in software, and the alarms the game's
 * streams (radio) are clocked with.  Sample data, banks and sequences are read straight from the game's memory.
 *
 * Time base: the driver's unit of work is one "tick" of 5.2 ms (as on the DS: an alarm of 2728 OS ticks).  The
 * audio thread asks for samples; every 170.5 samples one driver tick runs.  One OS tick (64 / 33.514 MHz) is
 * 1/16 of an output sample at 32728 Hz, which makes the alarms plain integer arithmetic.
 * Everything in here is guarded by one lock (game thread: commands; audio thread: ticks and mixing). */
#include <3ds.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "port.h"
#include "sound.h"
#include "music.h"

typedef int8_t s8;
typedef int16_t s16;
typedef int32_t s32;
typedef int64_t s64;

#define OUT_RATE 32728
#define TICK_FP 11173731u                    /* samples per driver tick, 16.16: 170.4976 */
#define RAM_LO 0x02000000u
#define RAM_HI 0x02400000u

static inline int ram_ok(u32 a, u32 n) { return a >= RAM_LO && a < RAM_HI && n <= RAM_HI - a; }
#define G8(a) (*(const u8 *)(a))
#define G16(a) (*(const u16 *)(a))
#define G32(a) (*(const u32 *)(a))

/* ---- tables ------------------------------------------------------------------------------------------------- */
static s16 db_square[128];                    /* 40 log10(i / 127), in 0.1 dB: velocity, volume, expression */
static u16 pitch_tab[768];                    /* 65536 * (2^(i/768) - 1) */
static u16 gain_tab[724];                     /* 0.1 dB steps -72.3 .. 0 -> linear gain, 32768 = 1 */
static const s8 sin_tab[33] = {0, 6, 12, 19, 25, 31, 37, 43, 49, 54, 60, 65, 71, 76, 81, 85, 90, 94, 98, 102, 106,
                               109, 112, 115, 117, 120, 122, 123, 125, 126, 126, 127, 127};
static const u8 attack_tab[19] = {0, 1, 5, 14, 26, 38, 51, 63, 73, 84, 92, 100, 109, 116, 123, 127, 132, 137, 143};

static void tables_init(void)
{
    db_square[0] = -32768;
    for (int i = 1; i < 128; i++) {
        int v = (int)lround(400.0 * log10((double)i / 127.0));
        db_square[i] = (s16)(v < -722 ? -722 : v);
    }
    for (int i = 0; i < 768; i++)
        pitch_tab[i] = (u16)lround(65536.0 * (pow(2.0, (double)i / 768.0) - 1.0));
    for (int i = 0; i < 724; i++)
        gain_tab[i] = (u16)lround(32768.0 * pow(10.0, (double)(i - 723) / 200.0));
    gain_tab[0] = 0;
}

static int sin_idx(int x)
{
    if (x < 0x20) return sin_tab[x];
    if (x < 0x40) return sin_tab[0x40 - x];
    if (x < 0x60) return -sin_tab[x - 0x40];
    return -sin_tab[0x20 - (x - 0x60)];
}

static u32 rnd_state = 0x12345678;
static u32 calc_random(void)
{
    rnd_state = rnd_state * 1664525u + 1013904223u;
    return rnd_state >> 16;
}

/* timer value for a wave's base timer and a pitch offset in 1/64 semitones */
static u32 calc_timer(u32 timer, int pitch)
{
    int octave = 0, p = -pitch;
    while (p < 0) { octave--; p += 768; }
    while (p >= 768) { octave++; p -= 768; }
    u64 r = ((u64)pitch_tab[p] + 0x10000) * timer;
    int shift = octave - 16;
    if (shift <= 0) {
        r >>= -shift > 63 ? 63 : -shift;
    } else if (shift < 32) {
        if (r & (~0ull << (32 - shift)))
            return 0xFFFF;
        r <<= shift;
    } else {
        return 0xFFFF;
    }
    if (r < 0x10) r = 0x10;
    if (r > 0xFFFF) r = 0xFFFF;
    return (u32)r;
}

/* ---- hardware channels (what the DS sound chip does) ----------------------------------------------------------- */
enum { F_PCM8 = 0, F_PCM16 = 1, F_ADPCM = 2, F_PSG = 3, F_NOISE = 4 };
typedef struct Hw {
    u8 on, fmt, repeat, duty;
    u32 addr;                                 /* sample data in the game's memory */
    u32 total, loop;                          /* length and loop point in samples */
    u32 timer;                                /* period: 16756991 / timer samples per second */
    u32 gain;                                 /* 32768 = full */
    u32 pan;                                  /* 0 left .. 128 right */
    /* running */
    u32 pos, frac, step;
    s32 cur;
    s32 ad_pcm, ad_idx, lp_pcm, lp_idx;       /* ADPCM decoder state, and as it was at the loop point */
    u32 lfsr;
    s32 gl, gr;                               /* gains per side, master volume included */
} Hw;
static Hw hw[16];
static u32 master_vol = 127;

static const s16 ima_step[89] = {7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66,
    73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658,
    724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428,
    4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385,
    24623, 27086, 29794, 32767};
static const s8 ima_index[8] = {-1, -1, -1, -1, 2, 4, 6, 8};

static void hw_gains(Hw *h)
{
    u32 g = h->gain * master_vol / 127;                 /* <= 32768 */
    h->gl = (s32)(g * (128 - h->pan) >> 7);
    h->gr = (s32)(g * h->pan >> 7);
    h->step = h->timer ? (u32)((((u64)16756991 << 16) / OUT_RATE) / h->timer) : 0;
}

static void hw_set_pan(Hw *h, u32 pan) { h->pan = pan >= 127 ? 128 : pan; }
static void hw_set_vol(Hw *h, u32 vol, u32 shift)
{
    static const u8 sh[4] = {0, 1, 2, 4};
    vol &= 0x7F;
    h->gain = ((vol == 127 ? 128u : vol) << 8) >> sh[shift & 3];
}

static void hw_stop(Hw *h) { h->on = 0; h->cur = 0; }

static u32 ch0_starts;                         /* channel 0 (the game's stream channel) started: music.c */
static int mute0;                              /* channel 0 is replaced by a PSP recording (music.c) */

static void hw_start(Hw *h)
{
    if (h == &hw[0])
        ch0_starts++;
    h->pos = 0;
    h->frac = 0;
    h->lfsr = 0x7FFF;
    h->cur = 0;
    if (h->fmt <= F_ADPCM) {
        u32 bytes = h->fmt == F_PCM8 ? h->total : h->fmt == F_PCM16 ? h->total * 2 : h->total / 2 + 4;
        if (!h->total || !ram_ok(h->addr, bytes) || (h->fmt != F_PCM8 && (h->addr & 1))) {
            h->on = 0;
            return;
        }
        if (h->fmt == F_ADPCM) {
            h->ad_pcm = (s16)G16(h->addr);
            h->ad_idx = G8(h->addr + 2) & 0x7F;
            if (h->ad_idx > 88) h->ad_idx = 88;
            h->lp_pcm = h->ad_pcm;
            h->lp_idx = h->ad_idx;
            h->cur = h->ad_pcm;
        } else {
            h->cur = h->fmt == F_PCM8 ? (s8)G8(h->addr) << 8 : (s16)G16(h->addr);
        }
    }
    hw_gains(h);
    h->on = 1;
}

static void hw_setup_pcm(int ch, u32 addr, u32 fmt, u32 loop, u32 loopstart, u32 looplen, u32 vol, u32 shift,
                         u32 timer, u32 pan)
{
    Hw *h = &hw[ch];
    h->on = 0;
    h->fmt = fmt == 0 ? F_PCM8 : fmt == 1 ? F_PCM16 : F_ADPCM;
    h->repeat = loop == 1;
    h->addr = addr;
    u32 words = loopstart + looplen;
    if (h->fmt == F_PCM8) { h->total = words * 4; h->loop = loopstart * 4; }
    else if (h->fmt == F_PCM16) { h->total = words * 2; h->loop = loopstart * 2; }
    else { h->total = words ? (words * 4 - 4) * 2 : 0; h->loop = loopstart ? (loopstart * 4 - 4) * 2 : 0; }
    if (h->loop >= h->total)
        h->repeat = 0;
    h->timer = timer & 0xFFFF;
    hw_set_vol(h, vol, shift);
    hw_set_pan(h, pan);
}

/* the channel moves on by 'adv' samples */
static void hw_advance(Hw *h, u32 adv)
{
    switch (h->fmt) {
    case F_PCM8:
    case F_PCM16:
        h->pos += adv;
        if (h->pos >= h->total) {
            if (!h->repeat) { hw_stop(h); return; }
            h->pos = h->loop + (h->pos - h->total) % (h->total - h->loop);
        }
        h->cur = h->fmt == F_PCM8 ? (s8)G8(h->addr + h->pos) << 8 : (s16)G16(h->addr + h->pos * 2);
        break;
    case F_ADPCM:
        while (adv--) {
            u32 nib = (G8(h->addr + 4 + (h->pos >> 1)) >> ((h->pos & 1) * 4)) & 15;
            s32 st = ima_step[h->ad_idx], diff = st >> 3;
            if (nib & 1) diff += st >> 2;
            if (nib & 2) diff += st >> 1;
            if (nib & 4) diff += st;
            if (nib & 8) { h->ad_pcm -= diff; if (h->ad_pcm < -32767) h->ad_pcm = -32767; }
            else { h->ad_pcm += diff; if (h->ad_pcm > 32767) h->ad_pcm = 32767; }
            h->ad_idx += ima_index[nib & 7];
            if (h->ad_idx < 0) h->ad_idx = 0;
            if (h->ad_idx > 88) h->ad_idx = 88;
            h->pos++;
            if (h->pos == h->loop) { h->lp_pcm = h->ad_pcm; h->lp_idx = h->ad_idx; }
            if (h->pos >= h->total) {
                if (!h->repeat) { hw_stop(h); return; }
                h->pos = h->loop;
                h->ad_pcm = h->lp_pcm;
                h->ad_idx = h->lp_idx;
            }
        }
        h->cur = h->ad_pcm;
        break;
    case F_PSG: {
        h->pos = (h->pos + adv) & 7;
        h->cur = h->pos > (u32)(6 - (h->duty & 7)) && h->duty != 7 ? 0x7FFF : -0x7FFF;
        break;
    }
    default:
        while (adv--) {
            if (h->lfsr & 1) { h->lfsr = (h->lfsr >> 1) ^ 0x6000; h->cur = -0x7FFF; }
            else { h->lfsr >>= 1; h->cur = 0x7FFF; }
        }
        break;
    }
}

static void hw_mix(s32 *acc, u32 n)
{
    for (int c = 0; c < 16; c++) {
        Hw *h = &hw[c];
        if (!h->on)
            continue;
        u32 frac = h->frac, step = h->step;
        s32 gl = h->gl, gr = h->gr;
        if (c == 0 && mute0)
            gl = gr = 0;                                    /* it still runs: the game watches its position */
        s32 *o = acc;
        for (u32 i = 0; i < n; i++, o += 2) {
            s32 s = h->cur;
            o[0] += (s * gl) >> 15;
            o[1] += (s * gr) >> 15;
            frac += step;
            if (frac >> 16) {
                hw_advance(h, frac >> 16);
                frac &= 0xFFFF;
                if (!h->on)
                    break;
            }
        }
        h->frac = frac;
    }
}

/* ---- the instrument layer ("ex channels") ------------------------------------------------------------------------ */
enum { ENV_ATTACK, ENV_DECAY, ENV_SUSTAIN, ENV_RELEASE };
enum { SYNC_START = 1, SYNC_STOP = 2, SYNC_TIMER = 4, SYNC_VOLUME = 8, SYNC_PAN = 16 };
enum { T_PCM, T_PSG, T_NOISE };
typedef struct Lfo { u8 target, speed, depth, range; u16 delay; u16 counter, delay_counter; } Lfo;
struct Track;
typedef struct Ex {
    u8 id, type, env_status, active, start, auto_sweep, sync;
    u8 pan_range, root_key, key, velocity, prio, duty;
    s8 init_pan, user_pan;
    s16 user_decay, user_decay2, user_pitch;
    s32 env_decay, sweep_pitch;
    u32 sweep_counter, sweep_length;
    u8 attack, sustain;
    u16 decay, release;
    Lfo lfo;
    u32 volume;                                /* gain as sent to the hardware channel (32768 = full) */
    u32 timer;
    u32 pan;
    /* wave */
    u8 w_fmt, w_loop;
    u16 w_timer, w_loopstart;
    u32 w_looplen, data;
    s32 length;
    struct Track *owner;                       /* the track that plays it (the SDK's callback) */
    struct Ex *next;
} Ex;
static Ex ex[16];
static u32 locked_mask, weak_locked_mask;

static void lfo_param_init(Lfo *l) { l->target = 0; l->depth = 0; l->range = 1; l->speed = 16; l->delay = 0; }

static void ex_set_attack(Ex *c, int a) { c->attack = a < 109 ? (u8)(255 - a) : attack_tab[127 - a]; }
static u16 decay_coeff(int v)
{
    if (v == 127) return 0xFFFF;
    if (v == 126) return 0x3C00;
    if (v < 50) return (u16)(v * 2 + 1);
    return (u16)(0x1E00 / (126 - v));
}

static void ex_setup(Ex *c, struct Track *owner, int prio)
{
    c->next = 0;
    c->owner = owner;
    c->length = 0;
    c->prio = (u8)prio;
    c->volume = 32768;
    c->start = 0;
    c->auto_sweep = 1;
    c->key = 60;
    c->root_key = 60;
    c->velocity = 127;
    c->init_pan = 0;
    c->user_decay = c->user_decay2 = c->user_pitch = 0;
    c->user_pan = 0;
    c->pan_range = 127;
    c->sweep_pitch = 0;
    c->sweep_length = c->sweep_counter = 0;
    ex_set_attack(c, 127);
    c->decay = decay_coeff(127);
    c->sustain = 127;
    c->release = decay_coeff(127);
    lfo_param_init(&c->lfo);
}

static void track_drop_channel(struct Track *t, Ex *c);

/* the channel is taken away from whoever plays on it */
static void ex_drop(Ex *c)
{
    if (c->owner)
        track_drop_channel(c->owner, c);
    c->owner = 0;
}

static Ex *ex_alloc(u32 mask, int prio, int strong, struct Track *owner)
{
    static const u8 order[16] = {4, 5, 6, 7, 2, 0, 3, 1, 8, 9, 10, 11, 14, 12, 15, 13};
    mask &= ~locked_mask;
    if (!strong)
        mask &= ~weak_locked_mask;
    Ex *best = 0;
    for (int i = 0; i < 16; i++) {
        Ex *c = &ex[order[i]];
        if (!(mask & (1u << order[i])))
            continue;
        if (!best) { best = c; continue; }
        if (c->prio > best->prio)
            continue;
        if (c->prio == best->prio && best->volume <= c->volume)
            continue;
        best = c;
    }
    if (!best || prio < best->prio)
        return 0;
    ex_drop(best);
    best->sync = SYNC_STOP;
    best->active = 0;
    ex_setup(best, owner, prio);
    return best;
}

static void ex_start(Ex *c, s32 length)
{
    c->env_decay = -92544;
    c->env_status = ENV_ATTACK;
    c->length = length;
    c->lfo.counter = 0;
    c->lfo.delay_counter = 0;
    c->start = 1;
    c->active = 1;
}

/* instrument 'program' of a bank for a key: type and the 10 parameter bytes; 0 = none */
static int read_inst(u32 bank, int program, int key, u8 *type, u8 *par)
{
    if (!ram_ok(bank, 0x3C) || program < 0 || (u32)program >= G32(bank + 0x38) || !ram_ok(bank + 0x3C, 4u * (u32)program + 4))
        return 0;
    u32 off = G32(bank + 0x3C + 4u * (u32)program);
    *type = (u8)off;
    u32 a = bank + (off >> 8);
    if (!ram_ok(a, 0x80))
        return 0;
    if (*type >= 1 && *type <= 5) {
        memcpy(par, (const void *)a, 10);
    } else if (*type == 16) {                                    /* drum set: one instrument per key */
        u32 lo = G8(a), hi = G8(a + 1);
        if ((u32)key < lo || (u32)key > hi || !ram_ok(a + 2 + 12 * ((u32)key - lo), 12))
            return 0;
        a += 2 + 12 * ((u32)key - lo);
        *type = G8(a);
        memcpy(par, (const void *)(a + 2), 10);
    } else if (*type == 17) {                                    /* key split: up to 8 key ranges */
        int idx = 0;
        while (key > G8(a + (u32)idx)) {
            if (++idx >= 8)
                return 0;
        }
        a += 8 + 12 * (u32)idx;
        *type = G8(a);
        memcpy(par, (const void *)(a + 2), 10);
    } else {
        return 0;
    }
    return 1;
}

static int note_on(Ex *c, int key, int velocity, s32 length, u32 bank, u8 type, const u8 *par)
{
    u32 wave0 = par[0] | par[1] << 8, wave1 = par[2] | par[3] << 8;
    int release = par[8];
    if (release == 0xFF) { release = 0; length = -1; }
    if (type == 1 || type == 4) {
        u32 w;
        if (type == 1) {
            if (wave1 >= 4)
                return 0;
            u32 arc = G32(bank + 0x18 + 8 * wave1);
            if (!ram_ok(arc, 0x3C) || wave0 >= G32(arc + 0x38) || !ram_ok(arc + 0x3C, 4 * wave0 + 4))
                return 0;
            w = G32(arc + 0x3C + 4 * wave0);
            if (w && w < RAM_LO)
                w += arc;
        } else {
            w = wave0 | wave1 << 16;
        }
        if (!ram_ok(w, 12))
            return 0;
        c->type = T_PCM;
        c->w_fmt = G8(w);
        c->w_loop = G8(w + 1);
        c->w_timer = G16(w + 4);
        c->w_loopstart = G16(w + 6);
        c->w_looplen = G32(w + 8);
        c->data = w + 12;
    } else if (type == 2) {
        if (c->id < 8 || c->id > 13)
            return 0;
        c->type = T_PSG;
        c->duty = (u8)wave0;
        c->w_timer = 8006;
    } else if (type == 3) {
        if (c->id < 14)
            return 0;
        c->type = T_NOISE;
        c->w_timer = 8006;
    } else {
        return 0;
    }
    ex_start(c, length);
    c->key = (u8)key;
    c->root_key = par[4];
    c->velocity = (u8)velocity;
    ex_set_attack(c, par[5]);
    c->decay = decay_coeff(par[6]);
    c->sustain = par[7];
    c->release = decay_coeff(release);
    c->init_pan = (s8)(par[9] - 0x40);
    return 1;
}

/* apply what ex_main() decided to the hardware channels */
static void ex_update(void)
{
    for (int i = 0; i < 16; i++) {
        Ex *c = &ex[i];
        Hw *h = &hw[i];
        if (!c->sync)
            continue;
        if (c->sync & SYNC_STOP)
            hw_stop(h);
        if (c->sync & SYNC_START) {
            if (c->type == T_PCM) {
                hw_setup_pcm(i, c->data, c->w_fmt, c->w_loop ? 1 : 2, c->w_loopstart, c->w_looplen, 0, 0, c->timer, c->pan);
            } else {
                h->on = 0;
                h->fmt = c->type == T_PSG ? F_PSG : F_NOISE;
                h->duty = c->duty;
                h->timer = c->timer;
                hw_set_pan(h, c->pan);
            }
            h->gain = c->volume;
            hw_start(h);
        } else {
            if (c->sync & SYNC_TIMER) h->timer = c->timer;
            if (c->sync & SYNC_VOLUME) h->gain = c->volume;
            if (c->sync & SYNC_PAN) hw_set_pan(h, c->pan);
            hw_gains(h);
        }
        c->sync = 0;
    }
}

static void ex_main(int step)
{
    for (int i = 0; i < 16; i++) {
        Ex *c = &ex[i];
        if (!c->active)
            continue;
        if (c->start) {
            c->sync |= SYNC_START;
            c->start = 0;
        } else if (!hw[i].on) {                                  /* a one-shot sample has ended */
            ex_drop(c);
            c->prio = 0;
            c->volume = 0;
            c->active = 0;
            continue;
        }
        int vol = db_square[c->velocity & 127];
        int pitch = ((int)c->key - (int)c->root_key) << 6;
        int pan = 0;
        if (step) {                                              /* envelope */
            switch (c->env_status) {
            case ENV_ATTACK:
                c->env_decay = -((-c->env_decay * c->attack) >> 8);
                if (c->env_decay == 0)
                    c->env_status = ENV_DECAY;
                break;
            case ENV_DECAY: {
                s32 sus = db_square[c->sustain & 127] << 7;
                c->env_decay -= c->decay;
                if (c->env_decay <= sus) { c->env_decay = sus; c->env_status = ENV_SUSTAIN; }
                break;
            }
            case ENV_RELEASE:
                c->env_decay -= c->release;
                break;
            }
        }
        vol += c->env_decay >> 7;
        if (c->sweep_pitch && c->sweep_counter < c->sweep_length) {
            pitch += (int)((s64)c->sweep_pitch * (s64)(c->sweep_length - c->sweep_counter) / (s64)c->sweep_length);
            if (step && c->auto_sweep)
                c->sweep_counter++;
        }
        vol += c->user_decay + c->user_decay2;
        pitch += c->user_pitch;
        s64 lfo = 0;
        if (c->lfo.depth && c->lfo.delay_counter >= c->lfo.delay) {
            lfo = (s64)sin_idx(c->lfo.counter >> 8) * c->lfo.range * c->lfo.depth;
            lfo = c->lfo.target == 1 ? lfo * 60 : lfo << 6;
            lfo >>= 14;
        }
        if (step) {
            if (c->lfo.delay_counter < c->lfo.delay) {
                c->lfo.delay_counter++;
            } else {
                u32 t = (c->lfo.counter + ((u32)c->lfo.speed << 6)) >> 8;
                while (t >= 0x80)
                    t -= 0x80;
                c->lfo.counter = (u16)(((c->lfo.counter + ((u32)c->lfo.speed << 6)) & 0xFF) | (t << 8));
            }
        }
        if (c->lfo.target == 1) { if (vol > -0x8000) vol += (int)lfo; }
        else if (c->lfo.target == 2) pan += (int)lfo;
        else pitch += (int)lfo;
        pan += c->init_pan;
        if (c->pan_range != 127)
            pan = (pan * c->pan_range + 64) >> 7;
        pan += c->user_pan;
        if (c->env_status == ENV_RELEASE && vol <= -723) {
            c->sync = SYNC_STOP;
            ex_drop(c);
            c->prio = 0;
            c->volume = 0;
            c->active = 0;
            continue;
        }
        u32 g = gain_tab[vol < -723 ? 0 : vol > 0 ? 723 : vol + 723];
        u32 tmr = calc_timer(c->w_timer, pitch);
        if (c->type == T_PSG)
            tmr &= 0xFFFC;
        pan += 0x40;
        if (pan < 0) pan = 0;
        if (pan > 127) pan = 127;
        if (g != c->volume) { c->volume = g; c->sync |= SYNC_VOLUME; }
        if (tmr != c->timer) { c->timer = tmr; c->sync |= SYNC_TIMER; }
        if ((u32)pan != c->pan) { c->pan = (u32)pan; c->sync |= SYNC_PAN; }
    }
}

/* ---- the sequence player ---------------------------------------------------------------------------------------- */
typedef struct Track {
    u8 active, note_wait, mute, tie, note_finish_wait, porta, cmp, mask_set;
    u8 pan_range, volume, expression, bend_range, prio, porta_key, porta_time;
    u8 attack, decay, sustain, release;
    s8 pitch_bend, pan, ext_pan, transpose;
    u16 program, channel_mask;
    s16 ext_fader, ext_pitch, sweep_pitch;
    Lfo mod;
    s32 wait;
    u32 base, cur;
    u32 stack[3];
    u8 loop_count[3], depth;
    Ex *channels;
} Track;
typedef struct Player {
    u8 active, prepared, paused, id, prio, volume;
    s16 ext_fader;
    u8 tracks[16];
    u16 tempo, tempo_ratio, tempo_counter;
    u32 bank;
} Player;
static Track tracks[32];
static Player players[16];
static u32 shared;                             /* the game's SNDSharedWork, 0 = not told yet */

static void track_drop_channel(Track *t, Ex *c)
{
    for (Ex **p = &t->channels; *p; p = &(*p)->next)
        if (*p == c) {
            *p = c->next;
            break;
        }
    c->next = 0;
}

static void track_init(Track *t)
{
    memset(t, 0, sizeof *t);
    t->note_wait = 1;
    t->cmp = 1;
    t->prio = 64;
    t->volume = t->expression = 127;
    t->attack = t->decay = t->sustain = t->release = 255;
    t->pan_range = 127;
    t->bend_range = 2;
    t->porta_key = 60;
    t->channel_mask = 0xFFFF;
    lfo_param_init(&t->mod);
}

static Track *player_track(Player *p, int n)
{
    if (n < 0 || n > 15 || p->tracks[n] == 0xFF)
        return 0;
    return &tracks[p->tracks[n]];
}

static void track_update_channels(Track *t, Player *p, int step)
{
    int vol = db_square[t->volume & 127] + db_square[t->expression & 127] + db_square[p->volume & 127];
    int pitch = (t->pitch_bend * ((int)t->bend_range << 6) >> 7) + t->ext_pitch;
    int pan = t->pan;
    if (t->pan_range != 127)
        pan = (pan * t->pan_range + 64) >> 7;
    pan += t->ext_pan;
    vol += t->ext_fader + p->ext_fader;
    if (vol < -0x8000) vol = -0x8000;
    if (pan < -128) pan = -128;
    if (pan > 127) pan = 127;
    for (Ex *c = t->channels; c; c = c->next) {
        c->user_decay2 = (s16)vol;
        if (c->env_status == ENV_RELEASE)
            continue;
        c->user_pitch = (s16)pitch;
        c->user_pan = (s8)pan;
        c->pan_range = t->pan_range;
        c->lfo.target = t->mod.target; c->lfo.speed = t->mod.speed; c->lfo.depth = t->mod.depth;
        c->lfo.range = t->mod.range; c->lfo.delay = t->mod.delay;
        if (c->length == 0 && step) {
            c->prio = 1;
            c->env_status = ENV_RELEASE;
        }
    }
}

static void track_release_channels(Track *t, Player *p, int release)
{
    track_update_channels(t, p, 0);
    for (Ex *c = t->channels; c; c = c->next)
        if (c->active) {
            if (release >= 0)
                c->release = decay_coeff(release & 0xFF);
            c->prio = 1;
            c->env_status = ENV_RELEASE;
        }
}

static void track_free_channels(Track *t)
{
    for (Ex *c = t->channels, *n; c; c = n) {
        n = c->next;
        c->owner = 0;
        c->next = 0;
    }
    t->channels = 0;
}

static void player_stop_track(Player *p, int n)
{
    Track *t = player_track(p, n);
    if (!t)
        return;
    track_release_channels(t, p, -1);
    track_free_channels(t);
    t->active = 0;
    p->tracks[n] = 0xFF;
}

static void player_stop(Player *p)
{
    for (int i = 0; i < 16; i++)
        player_stop_track(p, i);
    p->active = 0;
}

static int alloc_track(void)
{
    for (int i = 0; i < 32; i++)
        if (!tracks[i].active) {
            tracks[i].active = 1;
            return i;
        }
    return -1;
}

static s16 *player_var(Player *p, int n)
{
    if (!shared)
        return 0;
    if (n < 16)
        return (s16 *)(shared + 0x20 + 0x24u * p->id + 2u * (u32)n);
    if (n < 32)
        return (s16 *)(shared + 0x260 + 2u * (u32)(n - 16));
    return 0;
}

static void track_note_on(Track *t, Player *p, int key, int velocity, s32 length)
{
    Ex *c = 0;
    if (t->tie) {
        c = t->channels;
        if (c) { c->key = (u8)key; c->velocity = (u8)velocity; }
    }
    if (!c) {
        u8 type, par[10];
        if (!read_inst(p->bank, t->program, key, &type, par))
            return;
        u32 allowed = type == 1 || type == 4 ? 0xFFFF : type == 2 ? 0x3F00 : type == 3 ? 0xC000 : 0;
        allowed &= t->channel_mask;
        if (!allowed)
            return;
        c = ex_alloc(allowed, p->prio + t->prio, t->mask_set, t);
        if (!c)
            return;
        if (!note_on(c, key, velocity, t->tie ? -1 : length, p->bank, type, par)) {
            c->prio = 0;
            c->owner = 0;
            return;
        }
        c->next = t->channels;
        t->channels = c;
    }
    if (t->attack != 0xFF) ex_set_attack(c, t->attack);
    if (t->decay != 0xFF) c->decay = decay_coeff(t->decay);
    if (t->sustain != 0xFF) c->sustain = t->sustain;
    if (t->release != 0xFF) c->release = decay_coeff(t->release);
    c->sweep_pitch = t->sweep_pitch;
    if (t->porta)
        c->sweep_pitch += ((int)t->porta_key - key) << 6;
    if (t->porta_time == 0) {
        c->sweep_length = length > 0 ? (u32)length : 0;
        c->auto_sweep = 0;
    } else {
        u32 swp = (u32)t->porta_time * t->porta_time;
        swp *= (u32)(c->sweep_pitch < 0 ? -c->sweep_pitch : c->sweep_pitch);
        c->sweep_length = swp >> 11;
    }
    c->sweep_counter = 0;
}

/* sequence data is read byte by byte; anything outside the game's memory ends the track */
#define SEQ_OK(t, n) ram_ok((t)->cur, (n))
static u32 fetch8(Track *t) { u32 v = G8(t->cur); t->cur += 1; return v; }
static u32 fetch16(Track *t) { u32 v = G8(t->cur) | G8(t->cur + 1) << 8; t->cur += 2; return v; }
static u32 fetch24(Track *t) { u32 v = G8(t->cur) | G8(t->cur + 1) << 8 | G8(t->cur + 2) << 16; t->cur += 3; return v; }
static u32 fetch_var(Track *t)
{
    u32 v = 0, b;
    do {
        b = fetch8(t);
        v = v << 7 | (b & 0x7F);
    } while ((b & 0x80) && SEQ_OK(t, 1));
    return v;
}
enum { A_U8, A_U16, A_VLV, A_RANDOM, A_VAR };
static s32 parse_value(Track *t, Player *p, int kind)
{
    switch (kind) {
    case A_U8: return (s32)fetch8(t);
    case A_U16: return (s32)fetch16(t);
    case A_VLV: return (s32)fetch_var(t);
    case A_VAR: {
        s16 *v = player_var(p, (int)fetch8(t));
        return v ? *v : 0;
    }
    default: {
        s32 lo = (s16)fetch16(t), hi = (s16)fetch16(t);
        return (((hi - lo) + 1) * (s32)calc_random() >> 16) + lo;
    }
    }
}

/* one sequence tick of a track; -1 = the track has ended */
static int track_step(Track *t, Player *p, int play)
{
    for (Ex *c = t->channels; c; c = c->next) {
        if (c->length > 0)
            c->length--;
        if (!c->auto_sweep && c->sweep_counter < c->sweep_length)
            c->sweep_counter++;
    }
    if (t->note_finish_wait) {
        if (t->channels)
            return 0;
        t->note_finish_wait = 0;
    }
    if (t->wait > 0) {
        t->wait--;
        if (t->wait > 0)
            return 0;
    }
    int guard = 0;
    while (t->wait == 0 && !t->note_finish_wait) {
        if (!SEQ_OK(t, 8) || ++guard > 4096)
            return -1;
        u32 cmd = fetch8(t);
        int run = 1, special = 0, kind = A_VLV;
        if (cmd == 0xA2) { cmd = fetch8(t); run = t->cmp; }
        if (cmd == 0xA0) { cmd = fetch8(t); kind = A_RANDOM; special = 1; }
        if (cmd == 0xA1) { cmd = fetch8(t); kind = A_VAR; special = 1; }
        if (!(cmd & 0x80)) {
            int velocity = (int)fetch8(t);
            s32 length = parse_value(t, p, special ? kind : A_VLV);
            int key = (int)cmd + t->transpose;
            if (!run)
                continue;
            if (key < 0) key = 0;
            if (key > 127) key = 127;
            if (!t->mute && play)
                track_note_on(t, p, key, velocity, length > 0 ? length : -1);
            t->porta_key = (u8)key;
            if (t->note_wait) {
                t->wait = length;
                if (length == 0)
                    t->note_finish_wait = 1;
            }
            continue;
        }
        switch (cmd & 0xF0) {
        case 0x80: {
            s32 v = parse_value(t, p, special ? kind : A_VLV);
            if (!run)
                break;
            if (cmd == 0x80) t->wait = v;
            else if (cmd == 0x81 && v < 0x10000) t->program = (u16)v;
            break;
        }
        case 0x90:
            if (cmd == 0x93) {
                int n = (int)fetch8(t);
                u32 off = fetch24(t);
                if (!run)
                    break;
                Track *nt = player_track(p, n);
                if (nt && nt != t) {
                    track_release_channels(nt, p, -1);
                    track_free_channels(nt);
                    nt->base = t->base;
                    nt->cur = t->base + off;
                }
            } else if (cmd == 0x94) {
                u32 off = fetch24(t);
                if (run)
                    t->cur = t->base + off;
            } else if (cmd == 0x95) {
                u32 off = fetch24(t);
                if (run && t->depth < 3) {
                    t->stack[t->depth++] = t->cur;
                    t->cur = t->base + off;
                }
            }
            break;
        case 0xC0:
        case 0xD0: {
            int v = (int)(parse_value(t, p, special ? kind : A_U8) & 0xFF);
            if (!run)
                break;
            switch (cmd) {
            case 0xC0: t->pan = (s8)(v - 0x40); break;
            case 0xC1: t->volume = (u8)v; break;
            case 0xC2: p->volume = (u8)v; break;
            case 0xC3: t->transpose = (s8)v; break;
            case 0xC4: t->pitch_bend = (s8)v; break;
            case 0xC5: t->bend_range = (u8)v; break;
            case 0xC6: t->prio = (u8)v; break;
            case 0xC7: t->note_wait = v != 0; break;
            case 0xC8:
                t->tie = v != 0;
                track_release_channels(t, p, -1);
                track_free_channels(t);
                break;
            case 0xC9: t->porta_key = (u8)(v + t->transpose); t->porta = 1; break;
            case 0xCA: t->mod.depth = (u8)v; break;
            case 0xCB: t->mod.speed = (u8)v; break;
            case 0xCC: t->mod.target = (u8)v; break;
            case 0xCD: t->mod.range = (u8)v; break;
            case 0xCE: t->porta = v != 0; break;
            case 0xCF: t->porta_time = (u8)v; break;
            case 0xD0: t->attack = (u8)v; break;
            case 0xD1: t->decay = (u8)v; break;
            case 0xD2: t->sustain = (u8)v; break;
            case 0xD3: t->release = (u8)v; break;
            case 0xD4:
                if (t->depth < 3) {
                    t->stack[t->depth] = t->cur;
                    t->loop_count[t->depth] = (u8)v;
                    t->depth++;
                }
                break;
            case 0xD5: t->expression = (u8)v; break;
            default: break;
            }
            break;
        }
        case 0xE0: {
            s32 v = (s16)parse_value(t, p, special ? kind : A_U16);
            if (!run)
                break;
            if (cmd == 0xE0) t->mod.delay = (u16)v;
            else if (cmd == 0xE1) p->tempo = (u16)v;
            else if (cmd == 0xE3) t->sweep_pitch = (s16)v;
            break;
        }
        case 0xB0: {
            int n = (int)fetch8(t);
            s32 v = (s16)parse_value(t, p, special ? kind : A_U16);
            s16 *var = player_var(p, n);
            if (!run || !var)
                break;
            switch (cmd) {
            case 0xB0: *var = (s16)v; break;
            case 0xB1: *var = (s16)(*var + v); break;
            case 0xB2: *var = (s16)(*var - v); break;
            case 0xB3: *var = (s16)(*var * v); break;
            case 0xB4: if (v) *var = (s16)(*var / v); break;
            case 0xB5: *var = (s16)(v >= 0 ? *var << v : *var >> -v); break;
            case 0xB6: {
                int neg = v < 0;
                if (neg) v = -v;
                s32 r = ((s32)calc_random() * (v + 1)) >> 16;
                *var = (s16)(neg ? -r : r);
                break;
            }
            case 0xB8: t->cmp = *var == v; break;
            case 0xB9: t->cmp = *var >= v; break;
            case 0xBA: t->cmp = *var > v; break;
            case 0xBB: t->cmp = *var <= v; break;
            case 0xBC: t->cmp = *var < v; break;
            case 0xBD: t->cmp = *var != v; break;
            default: break;
            }
            break;
        }
        case 0xF0:
            if (!run)
                break;
            if (cmd == 0xFD) {
                if (t->depth)
                    t->cur = t->stack[--t->depth];
            } else if (cmd == 0xFC) {
                if (t->depth) {
                    u32 n = t->loop_count[t->depth - 1];
                    if (n && --n == 0) { t->depth--; break; }
                    t->loop_count[t->depth - 1] = (u8)n;
                    t->cur = t->stack[t->depth - 1];
                }
            } else if (cmd == 0xFF) {
                return -1;
            }
            break;
        default:
            break;
        }
    }
    return 0;
}

static void player_main(Player *p)
{
    int ticks = 0, i;
    while (p->tempo_counter >= 240) {
        p->tempo_counter -= 240;
        ticks++;
    }
    for (i = 0; i < ticks; i++) {
        int playing = 0;
        for (int n = 0; n < 16; n++) {
            Track *t = player_track(p, n);
            if (!t || !t->cur)
                continue;
            if (track_step(t, p, 1) == 0)
                playing = 1;
            else
                player_stop_track(p, n);
        }
        if (!playing) {
            player_stop(p);
            break;
        }
    }
    if (shared)
        *(u32 *)(shared + 0x40 + 0x24u * p->id) += (u32)i;
    p->tempo_counter = (u16)(p->tempo_counter + (((u32)p->tempo * p->tempo_ratio) >> 8));
}

static void seq_main(void)
{
    u32 status = 0;
    for (int i = 0; i < 16; i++) {
        Player *p = &players[i];
        if (!p->active)
            continue;
        if (p->prepared) {
            if (!p->paused)
                player_main(p);
            for (int n = 0; n < 16 && p->active; n++) {
                Track *t = player_track(p, n);
                if (t)
                    track_update_channels(t, p, 1);
            }
        }
        if (p->active)
            status |= 1u << i;
    }
    if (shared)
        *(u32 *)(shared + 4) = status;
}

static void prepare_seq(int n, u32 base, u32 offset, u32 bank)
{
    Player *p = &players[n];
    if (p->active)
        player_stop(p);
    p->paused = 0;
    p->bank = bank;
    p->tempo = 120;
    p->tempo_ratio = 0x100;
    p->tempo_counter = 240;
    p->volume = 127;
    p->ext_fader = 0;
    p->prio = 64;
    memset(p->tracks, 0xFF, sizeof p->tracks);
    if (shared) {
        *(u32 *)(shared + 0x40 + 0x24u * (u32)n) = 0;
        for (int i = 0; i < 16; i++)
            *(s16 *)(shared + 0x20 + 0x24u * (u32)n + 2u * (u32)i) = -1;
    }
    if (!ram_ok(base + offset, 4))
        return;
    int ti = alloc_track();
    if (ti < 0)
        return;
    Track *t = &tracks[ti];
    track_init(t);
    t->active = 1;
    t->base = base;
    t->cur = base + offset;
    p->tracks[0] = (u8)ti;
    if (G8(t->cur) == 0xFE) {                                      /* the tracks this sequence uses */
        t->cur++;
        u32 mask = fetch16(t) >> 1;
        for (int k = 1; mask; k++, mask >>= 1)
            if (mask & 1) {
                int a = alloc_track();
                if (a < 0)
                    break;
                track_init(&tracks[a]);
                tracks[a].active = 1;
                p->tracks[k] = (u8)a;
            }
    }
    p->active = 1;
    p->prepared = 0;
    if (shared)
        *(u32 *)(shared + 4) |= 1u << n;
}

/* ---- alarms ---------------------------------------------------------------------------------------------------- */
typedef struct Alarm { u8 on, id; u32 tick, period; s64 left; } Alarm;
static Alarm alarms[8];
static volatile u32 al_ring[32];
static volatile u32 al_w, al_r;

static void alarms_run(u32 samples)
{
    for (int i = 0; i < 8; i++) {
        Alarm *a = &alarms[i];
        if (!a->on)
            continue;
        a->left -= (s64)samples * 16;
        while (a->on && a->left <= 0) {
            if (al_w - al_r < 32) {
                al_ring[al_w & 31] = (u32)i | (u32)a->id << 8;
                port_barrier();
                al_w++;
                port_barrier();
            }
            if (a->period)
                a->left += a->period;
            else
                a->on = 0;
        }
    }
}

int snd_alarm_take(u32 *arg)
{
    if (al_r == al_w)
        return 0;
    *arg = al_ring[al_r & 31];
    al_r++;
    return 1;
}

/* ---- commands from the game ------------------------------------------------------------------------------------- */
static LightLock lock;
static u32 n_cmd, n_lists, n_seq, n_pcm, n_alarm, n_bad;

static void ex_kill(int i)
{
    Ex *c = &ex[i];
    ex_drop(c);
    hw_stop(&hw[i]);
    c->prio = 0;
    c->volume = 0;
    c->sync = 0;
    c->active = 0;
}

static void command(u32 id, const u32 *a)
{
    n_cmd++;
#ifdef CTW_EMU
    {   /* emulator build: every command that differs from the last one of its kind goes to sndcmd.txt */
        static FILE *cl;
        static u32 last[40][4];
        if (!cl)
            cl = fopen(PORT_DIR "/sndcmd.txt", "w");
        if (cl && id < 40 && memcmp(last[id], a, 16) != 0) {
            memcpy(last[id], a, 16);
            fprintf(cl, "%lu %lu %08lX %08lX %08lX %08lX\n", port.frames, id, a[0], a[1], a[2], a[3]);
        }
    }
#endif
    switch (id) {
    case 0:                                                        /* start a sequence */
    case 2:                                                        /* prepare one */
        if (a[0] < 16) {
            n_seq++;
            prepare_seq((int)a[0], a[1], a[2], a[3]);
            if (id == 0)
                players[a[0]].prepared = 1;
        }
        break;
    case 1:
        if (a[0] < 16 && players[a[0]].active) {
            player_stop(&players[a[0]]);
            if (shared)
                *(u32 *)(shared + 4) &= ~(1u << a[0]);
        }
        break;
    case 3:
        if (a[0] < 16)
            players[a[0]].prepared = 1;
        break;
    case 4:
        if (a[0] < 16)
            players[a[0]].paused = a[1] != 0;
        break;
    case 6: {                                                      /* a field of the player, by its offset */
        if (a[0] >= 16)
            break;
        Player *p = &players[a[0]];
        switch (a[1]) {
        case 4: p->prio = (u8)a[2]; break;
        case 5: p->volume = (u8)a[2]; break;
        case 6: p->ext_fader = (s16)a[2]; break;
        case 0x18: p->tempo = (u16)a[2]; break;
        case 0x1A: p->tempo_ratio = (u16)a[2]; break;
        default: n_bad++; break;
        }
        break;
    }
    case 7: {                                                      /* a field of some tracks */
        u32 pn = a[0] & 0xFFFFFF;
        if (pn >= 16)
            break;
        for (int n = 0; n < 16; n++) {
            Track *t = (a[1] >> n) & 1 ? player_track(&players[pn], n) : 0;
            if (!t)
                continue;
            switch (a[2]) {
            case 0x01: t->pan_range = (u8)a[3]; break;
            case 0x04: t->volume = (u8)a[3]; break;
            case 0x05: t->expression = (u8)a[3]; break;
            case 0x06: t->pitch_bend = (s8)a[3]; break;
            case 0x07: t->bend_range = (u8)a[3]; break;
            case 0x08: t->pan = (s8)a[3]; break;
            case 0x09: t->ext_pan = (s8)a[3]; break;
            case 0x0A: t->ext_fader = (s16)a[3]; break;
            case 0x0C: t->ext_pitch = (s16)a[3]; break;
            case 0x0E: t->attack = (u8)a[3]; break;
            case 0x0F: t->decay = (u8)a[3]; break;
            case 0x10: t->sustain = (u8)a[3]; break;
            case 0x11: t->release = (u8)a[3]; break;
            case 0x12: t->prio = (u8)a[3]; break;
            case 0x13: t->transpose = (s8)a[3]; break;
            case 0x14: t->porta_key = (u8)a[3]; break;
            case 0x15: t->porta_time = (u8)a[3]; break;
            case 0x16: t->sweep_pitch = (s16)a[3]; break;
            case 0x18: t->mod.target = (u8)a[3]; break;
            case 0x19: t->mod.speed = (u8)a[3]; break;
            case 0x1A: t->mod.depth = (u8)a[3]; break;
            case 0x1B: t->mod.range = (u8)a[3]; break;
            case 0x1C: t->mod.delay = (u16)a[3]; break;
            default: n_bad++; break;
            }
        }
        break;
    }
    case 8:                                                        /* mute tracks */
        if (a[0] < 16)
            for (int n = 0; n < 16; n++) {
                Track *t = (a[1] >> n) & 1 ? player_track(&players[a[0]], n) : 0;
                if (!t)
                    continue;
                if (a[2] == 0) {
                    t->mute = 0;
                } else {
                    t->mute = 1;
                    if (a[2] == 2)
                        track_release_channels(t, &players[a[0]], -1);
                    else if (a[2] == 3)
                        for (Ex *c = t->channels, *nx; c; c = nx) { nx = c->next; ex_kill(c->id); }
                    if (a[2] >= 2)
                        track_free_channels(t);
                }
            }
        break;
    case 9:                                                        /* channels a track may use */
        if (a[0] < 16)
            for (int n = 0; n < 16; n++) {
                Track *t = (a[1] >> n) & 1 ? player_track(&players[a[0]], n) : 0;
                if (t) { t->channel_mask = (u16)a[2]; t->mask_set = 1; }
            }
        break;
    case 10:
        if (shared && a[0] < 16 && a[1] < 16)
            *(s16 *)(shared + 0x20 + 0x24u * a[0] + 2u * a[1]) = (s16)a[2];
        break;
    case 11:
        if (shared && a[0] < 16)
            *(s16 *)(shared + 0x260 + 2u * a[0]) = (s16)a[1];
        break;
    case 12:                                                       /* start channels and alarms together */
        for (int i = 0; i < 16; i++)
            if ((a[0] >> i) & 1)
                hw_start(&hw[i]);
        for (int i = 0; i < 8; i++)
            if ((a[2] >> i) & 1) {
                Alarm *al = &alarms[i];
                al->left = al->tick;
                al->on = 1;
                n_alarm++;
            }
        break;
    case 13:
        for (int i = 0; i < 16; i++)
            if ((a[0] >> i) & 1)
                hw_stop(&hw[i]);
        for (int i = 0; i < 8; i++)
            if ((a[2] >> i) & 1)
                alarms[i].on = 0;
        break;
    case 14: {
        u32 ch = a[0] & 0xFFFF;
        if (ch < 16) {
            n_pcm++;
            hw_setup_pcm((int)ch, a[1], (a[3] >> 24) & 3, (a[3] >> 26) & 3, a[3] & 0xFFFF, a[2] & 0x3FFFFF,
                         (a[2] >> 24) & 0x7F, (a[2] >> 22) & 3, a[0] >> 16, (a[3] >> 16) & 0x7F);
        }
        break;
    }
    case 15:
    case 16:
        if (a[0] < 16) {
            Hw *h = &hw[a[0]];
            h->on = 0;
            h->fmt = id == 15 ? F_PSG : F_NOISE;
            h->duty = (u8)a[3];
            hw_set_vol(h, a[1] & 0x7F, (a[1] >> 8) & 3);
            h->timer = (a[2] >> 8) & 0xFFFF;
            hw_set_pan(h, a[2] & 0x7F);
        }
        break;
    case 18:
        if (a[0] < 8) {
            Alarm *al = &alarms[a[0]];
            al->on = 0;
            al->tick = a[1];
            al->period = a[2];
            al->id = (u8)a[3];
        }
        break;
    case 19:
        for (int i = 0; i < 16; i++)
            if ((a[0] >> i) & 1) { hw[i].timer = a[1] & 0xFFFF; hw_gains(&hw[i]); }
        break;
    case 20:
        for (int i = 0; i < 16; i++)
            if ((a[0] >> i) & 1) { hw_set_vol(&hw[i], a[1], a[2]); hw_gains(&hw[i]); }
        break;
    case 21:
        for (int i = 0; i < 16; i++)
            if ((a[0] >> i) & 1) { hw_set_pan(&hw[i], a[1] & 0x7F); hw_gains(&hw[i]); }
        break;
    case 23:
        master_vol = a[0] & 0x7F;
        for (int i = 0; i < 16; i++)
            hw_gains(&hw[i]);
        break;
    case 26:                                                       /* the game takes channels for itself */
        for (int i = 0; i < 16; i++)
            if (((a[0] >> i) & 1) && !((locked_mask >> i) & 1))
                ex_kill(i);
        if (a[1] & 1) weak_locked_mask |= a[0];
        else locked_mask |= a[0];
        break;
    case 27:
        if (a[1] & 1) weak_locked_mask &= ~a[0];
        else locked_mask &= ~a[0];
        break;
    case 28:
        for (int i = 0; i < 16; i++)
            if (((a[0] >> i) & 1) && !((locked_mask >> i) & 1))
                ex_kill(i);
        break;
    case 29:
        shared = ram_ok(a[0], 0x280) ? a[0] : 0;
        break;
    case 30:                                                       /* sequence data is about to be freed */
        for (int i = 0; i < 16; i++) {
            Player *p = &players[i];
            if (!p->active)
                continue;
            for (int n = 0; n < 16; n++) {
                Track *t = player_track(p, n);
                if (t && t->cur >= a[0] && t->cur <= a[1]) { player_stop(p); break; }
            }
        }
        break;
    case 31:                                                       /* ... a bank */
        for (int i = 0; i < 16; i++)
            if (players[i].active && players[i].bank >= a[0] && players[i].bank <= a[1])
                player_stop(&players[i]);
        break;
    case 32:                                                       /* ... wave data */
        for (int i = 0; i < 16; i++) {
            if (ex[i].active && ex[i].type == T_PCM && ex[i].data >= a[0] && ex[i].data <= a[1])
                ex_kill(i);
            else if (hw[i].on && hw[i].fmt <= F_ADPCM && hw[i].addr >= a[0] && hw[i].addr <= a[1] && !ex[i].active)
                hw_stop(&hw[i]);
        }
        break;
    case 5: case 17: case 22: case 24: case 25: case 33:           /* skip, capture, surround, output: nothing */
        break;
    default:
        n_bad++;
        break;
    }
}

static void shared_update(void);

/* a word written to the inter-processor FIFO: tag 7 = sound, data = a list of commands */
static int snd_ready;
void snd_fifo(u32 word)
{
    static u32 seen;
    if (seen < 12) {                                               /* the first words, for the trace */
        seen++;
        port_trace("sound: FIFO word %08lX (tag %lu, data %08lX)\n", word, word & 31, word >> 6);
    }
    if (!snd_ready || (word & 31) != 7)
        return;
    u32 c = word >> 6;
    if (!c)
        return;                                                    /* "process now": everything is immediate */
    LightLock_Lock(&lock);
    n_lists++;
    for (int guard = 0; c && ram_ok(c, 24) && guard < 1024; guard++) {
        command(G32(c + 4), (const u32 *)(c + 8));
        c = G32(c);
    }
    /* The DS driver wakes up for a command list, carries it out and publishes its state at once; the game
     * reads that state right after (is the stream's channel free again?).  Publishing it only at the next 5 ms
     * tick made a stream start depend on luck (rig: the ambience after the landing came 18 s late in one run). */
    shared_update();
    if (shared)
        (*(u32 *)shared)++;                                        /* finishCommandTag */
    port_barrier();
    LightLock_Unlock(&lock);
}

/* ---- time ------------------------------------------------------------------------------------------------------- */
static u32 tick_left;                         /* samples until the next driver tick, 16.16 */
static s32 mix_acc[1024 * 2];
static u32 peak;

/* what the game may read back at any time: which channels and which players are busy */
static void shared_update(void)
{
    if (!shared)
        return;
    u32 ch = 0, pl = 0;
    for (int i = 0; i < 16; i++) {
        if (hw[i].on)
            ch |= 1u << i;
        if (players[i].active)
            pl |= 1u << i;
    }
    *(u16 *)(shared + 8) = (u16)ch;
    *(u32 *)(shared + 4) = pl;
}

static void driver_tick(void)
{
    ex_update();
    seq_main();
    ex_main(1);
    shared_update();
    /* the stream ring: PCM8, looped, 0x18000 samples (cAudio::WavStore, cWavStream) */
    Hw *h = &hw[0];
    int stream = h->on && h->fmt == F_PCM8 && h->repeat && h->total >= 0x10000;
    mute0 = music_update(stream, ch0_starts, h->gl, h->gr);
}

/* 'n' samples of output (out = NULL: only let the time pass); n <= 1024 */
static Thread volatile lock_holder;            /* the thread inside snd_advance(), for the fault guard */
static void snd_advance(s16 *out, u32 n)
{
    LightLock_Lock(&lock);
    lock_holder = threadGetCurrent();
    if (out)
        memset(mix_acc, 0, n * 2 * sizeof(s32));
    u32 done = 0;
    while (done < n) {
        if (tick_left < 0x10000) {
            driver_tick();
            tick_left += TICK_FP;
        }
        u32 m = tick_left >> 16;
        if (m > n - done)
            m = n - done;
        if (out)
            hw_mix(mix_acc + done * 2, m);
        else
            for (int c = 0; c < 16; c++) {                         /* no output device: the channels still run */
                Hw *h = &hw[c];
                if (!h->on)
                    continue;
                u64 f = (u64)h->frac + (u64)h->step * m;
                if (f >> 16)
                    hw_advance(h, (u32)(f >> 16));
                h->frac = (u32)f & 0xFFFF;
            }
        alarms_run(m);
        tick_left -= m << 16;
        done += m;
    }
    port_barrier();
    lock_holder = NULL;
    LightLock_Unlock(&lock);
    if (out)
        for (u32 i = 0; i < n * 2; i++) {
            s32 v = mix_acc[i];
            u32 av = (u32)(v < 0 ? -v : v);
            if (av > peak)
                peak = av;
            out[i] = (s16)(v > 32767 ? 32767 : v < -32768 ? -32768 : v);
        }
}

/* ---- output through the 3DS's DSP ------------------------------------------------------------------------------- */
#define NBUF 4
#define BUF_SAMPLES 512
static ndspWaveBuf wbuf[NBUF];
static LightEvent a_event;
static Thread a_thread;
static volatile int a_on, a_quit;
static int have_dsp;
static u32 n_buffers, n_underrun;
#ifdef CTW_EMU
static FILE *a_dump;                          /* emulator build: the mixed sound as raw 16-bit stereo, for checks on the PC */
#endif

static void a_callback(void *arg)
{
    (void)arg;
    LightEvent_Signal(&a_event);
}

/* A fault in the driver (bad data from the game) must not take the game down: the sound stops, the lock is
 * given back and the reason goes to the trace. */
static u8 a_exc_stack[0x1000];
static volatile int snd_dead;
static void a_exception(ERRF_ExceptionInfo *e, CpuRegisters *r)
{
    snd_dead = 1;
    snd_ready = 0;
    a_on = 0;
    port_trace("sound: audio thread exception %d at pc %08lX, address %08lX, lr %08lX - sound is off\n", (int)e->type,
               r->pc, e->far, r->lr);
    if (shared) {                                                  /* nothing is playing any more */
        *(u32 *)(shared + 4) = 0;
        *(u16 *)(shared + 8) = 0;
    }
    if (lock_holder == threadGetCurrent()) {
        lock_holder = NULL;
        LightLock_Unlock(&lock);
    }
    svcExitThread();
}

static void a_main(void *arg)
{
    (void)arg;
    threadOnException(a_exception, a_exc_stack + sizeof a_exc_stack, WRITE_DATA_TO_HANDLER_STACK);
    while (!a_quit) {
        int queued = 0;
        for (int i = 0; i < NBUF; i++) {
            ndspWaveBuf *w = &wbuf[i];
            if (w->status == NDSP_WBUF_QUEUED || w->status == NDSP_WBUF_PLAYING) {
                queued++;
                continue;
            }
            /* in four pieces: the lock is free in between, a command from the game never waits long */
            for (u32 k = 0; k < BUF_SAMPLES; k += 128)
                snd_advance((s16 *)w->data_pcm16 + k * 2, 128);
            DSP_FlushDataCache(w->data_pcm16, BUF_SAMPLES * 4);
#ifdef CTW_EMU
            if (a_dump)
                fwrite(w->data_pcm16, 4, BUF_SAMPLES, a_dump);
#endif
            ndspChnWaveBufAdd(0, w);
            n_buffers++;
        }
        if (!queued)
            n_underrun++;
        LightEvent_Wait(&a_event);
    }
}

void snd_init(void)
{
    tables_init();
    LightLock_Init(&lock);
    for (int i = 0; i < 16; i++) {
        ex[i].id = (u8)i;
        players[i].id = (u8)i;
        memset(players[i].tracks, 0xFF, 16);
    }
    tick_left = TICK_FP;
    snd_ready = 1;
    {   /* test39, the full CIA: no sdmc:/3ds/dspfirm.cdc (another console) -> the copy in the CIA's romfs */
        FILE *df = fopen("sdmc:/3ds/dspfirm.cdc", "rb");
        if (df) {
            fclose(df);
        } else if ((df = fopen("romfs:/dspfirm.cdc", "rb")) != NULL) {
            static void *dsp_bin;
            fseek(df, 0, SEEK_END);
            long sz = ftell(df);
            fseek(df, 0, SEEK_SET);
            dsp_bin = sz > 0 && sz < 0x100000 ? malloc((size_t)sz) : NULL;
            if (dsp_bin && fread(dsp_bin, 1, (size_t)sz, df) == (size_t)sz) {
                ndspUseComponent(dsp_bin, (u32)sz, 0xFF, 0xFF);
                port_trace("sound: DSP firmware from romfs:/dspfirm.cdc (%ld bytes)\n", sz);
            }
            fclose(df);
        }
    }
    Result r = ndspInit();
    if (R_FAILED(r)) {
        /* no DSP firmware on the SD card (sdmc:/3ds/dspfirm.cdc): the driver still runs, silently, clocked by
         * the game's frames, so that the game sees its sounds end */
        port_trace("sound: no output, ndspInit %08lX (is sdmc:/3ds/dspfirm.cdc there? Luma: Rosalina menu -> "
                   "Miscellaneous options -> Dump DSP firmware)\n", (u32)r);
        return;
    }
    have_dsp = 1;
    ndspSetOutputMode(NDSP_OUTPUT_STEREO);
    ndspChnReset(0);
    ndspChnSetInterp(0, NDSP_INTERP_LINEAR);
    ndspChnSetRate(0, (float)OUT_RATE);
    ndspChnSetFormat(0, NDSP_FORMAT_STEREO_PCM16);
    float mix[12] = {1.f, 1.f};
    ndspChnSetMix(0, mix);
    s16 *mem = linearAlloc(NBUF * BUF_SAMPLES * 4);
    if (!mem) {
        port_trace("sound: no memory for the output buffers\n");
        have_dsp = 0;
        return;
    }
    memset(mem, 0, NBUF * BUF_SAMPLES * 4);
    for (int i = 0; i < NBUF; i++) {
        wbuf[i].data_pcm16 = mem + i * BUF_SAMPLES * 2;
        wbuf[i].nsamples = BUF_SAMPLES;
        wbuf[i].status = NDSP_WBUF_FREE;
    }
#ifdef CTW_EMU
    a_dump = fopen(PORT_DIR "/audio.raw", "wb");
#endif
    LightEvent_Init(&a_event, RESET_ONESHOT);
    ndspSetCallback(a_callback, NULL);
    /* above the game's priority: the mixing is a few percent of a core and must never wait for a game frame
     * (core 3, next to the geometry thread, which has time to spare; not core 1: the system may park a thread
     * there for milliseconds while it holds the driver's lock) */
    a_thread = threadCreate(a_main, NULL, 0x4000, 0x1A, 3, false);
    const char *core = "core 3";
    if (!a_thread) {
        a_thread = threadCreate(a_main, NULL, 0x4000, 0x1A, -2, false);
        core = "core 3 refused, the default core";   /* a CIA whose exheader stops at core 2 lands here */
    }
    a_on = a_thread != NULL;
    port_trace("sound: DSP ready, audio thread %s (%s)\n", a_on ? "started" : "NOT started", a_on ? core : "-");
    if (a_on && music_init())
        music_start_thread();
}

void snd_exit(void)
{
    snd_ready = 0;
    music_exit();
    if (a_on) {
        a_quit = 1;
        LightEvent_Signal(&a_event);
        threadJoin(a_thread, 2000000000ULL);
        a_on = 0;
    }
#ifdef CTW_EMU
    if (a_dump)
        fclose(a_dump);
#endif
    if (have_dsp) {
        ndspSetCallback(NULL, NULL);
        ndspChnWaveBufClear(0);
        ndspExit();
        have_dsp = 0;
    }
}

/* once per DS frame (game thread): without an audio thread the driver's clock is the game's frames */
void snd_frame(void)
{
    if (!snd_ready || a_on)
        return;
#ifdef CTW_EMU
    /* the emulator has no DSP firmware file: the sound is mixed per game frame and only written to the dump */
    static s16 tmp[547 * 2];
    if (!a_dump)
        a_dump = fopen(PORT_DIR "/audio.raw", "wb");
    snd_advance(tmp, 547);
    if (a_dump)
        fwrite(tmp, 4, 547, a_dump);
    return;
#endif
    snd_advance(NULL, 547);                                        /* 32728 / 59.83 */
}

/* The port menu (test30, menu.c): the game stops, and so must its sound - the driver's clock is the output
 * itself (the audio thread mixes a buffer when the DSP has played one), so with channel 0 paused the four queued
 * buffers stay queued, the thread finds nothing to refill and the driver (sequences, alarms) stands still too;
 * afterwards it goes on from the same sample.  Without an audio thread the driver is clocked by the game's frames
 * (snd_frame), which stop by themselves.  The recordings (channels 1, 2) are paused by music.c. */
void snd_pause(int on)
{
    if (have_dsp)
        ndspChnSetPaused(0, on != 0);
    music_pause(on);
    port_trace("sound: %s for the port menu (DSP %d, audio thread %d)\n", on ? "paused" : "going on", have_dsp, a_on);
}

void snd_stats(char *out, u32 size)
{
    u32 act = 0, pl = 0;
    for (int i = 0; i < 16; i++) {
        act += hw[i].on;
        pl += players[i].active;
    }
    snprintf(out, size, "sound %s: lists %lu cmds %lu seq %lu pcm %lu alarms %lu bad %lu; now %lu ch %lu players; bufs %lu "
             "empty %lu peak %lu", a_on ? "on" : "off", n_lists, n_cmd, n_seq, n_pcm, n_alarm, n_bad, act, pl, n_buffers,
             n_underrun, peak);
    n_lists = n_cmd = n_seq = n_pcm = n_alarm = n_buffers = n_underrun = 0;
    peak = 0;
    u32 l = (u32)strlen(out);
    if (l + 2 < size) {
        out[l] = ';'; out[l + 1] = ' ';
        music_stats(out + l + 2, size - l - 2);
    }
}
