/* radiox.h - the extra radio stations: the pure logic (no 3DS, no game memory), shared by music.c and the host
 * test (engine/tools/radiox_test.c).
 *
 * The DS game has 5 stations.  Its station index (cWavStream +0x20, also kept per car) runs 0..5: 0..4 are the
 * stations (ambience 0, 2, 11, 12, 13), 5 is "radio off".  Nothing in the game can hold a sixth station (a car's
 * station byte >= 6 means "this car has no radio", the stream tables have 30 entries, the statistics 5), so the
 * extra stations do not exist for the game at all: they sit between station 5 (index 4) and "off" in the cycle,
 * and while one of them is selected the game goes on believing that station 5 is playing.  The port remembers
 * which extra station it is (x: 0 = none, 1..n) and music.c plays that file instead of station 5's.
 *
 *   forward:  0 1 2 3 4 E1 .. En off 0 ...        backward: the same list the other way round                */
#ifndef RADIOX_H
#define RADIOX_H

#define RADIOX_FIRST 30                 /* the files a30.ctwa .. a49.ctwa */
#define RADIOX_MAX 20
#define RADIOX_HOST_INDEX 4             /* the game's station index while an extra station plays */
#define RADIOX_HOST_AMB 13              /* ... and its ambience (station table 0x02158A38: {0, 2, 11, 12, 13, -1}) */
#define RADIOX_OFF_INDEX 5

/* One press of "next station" (dir > 0) or "previous station" (dir < 0).  g = the game's station index of the
 * car, *x = the extra station selected in it (0 = none), n = the number of extra stations.
 * Returns 1 when the press only moves among the extra stations (the game's own function must NOT run: its index
 * stays at 4), 0 when the game's function has to run as usual (it changes its index); *x is what is selected
 * after the press either way. */
static inline int radiox_step(int dir, int g, int *x, int n)
{
    if (n < 0)
        n = 0;
    if (*x < 0 || *x > n || g != RADIOX_HOST_INDEX)
        *x = 0;                                   /* an extra station only exists on top of index 4 */
    if (dir > 0) {
        if (g == RADIOX_HOST_INDEX && *x < n) {
            ++*x;                                 /* 4 -> E1, Ek -> Ek+1 */
            return 1;
        }
        *x = 0;                                   /* En -> off (the game steps 4 -> 5), everything else as ever */
        return 0;
    }
    if (g == RADIOX_HOST_INDEX && *x > 0) {
        --*x;                                     /* Ek -> Ek-1, E1 -> 4 */
        return 1;
    }
    *x = (g == RADIOX_OFF_INDEX) ? n : 0;         /* off -> En (the game steps 5 -> 4), everything else as ever */
    return 0;
}

/* Which extra station is selected is remembered for one car (the one it was last selected in). */
typedef struct RadioX {
    int sel;                 /* 0 = none, 1..n */
    unsigned long veh;       /* the car (any value that identifies it; the game's cVehicle address) */
} RadioX;

/* a press in car 'veh' whose station index is g; returns what radiox_step returns */
static inline int radiox_press(RadioX *s, int dir, int g, unsigned long veh, int n)
{
    int x = veh == s->veh ? s->sel : 0;           /* another car: nothing is selected there */
    int handled = radiox_step(dir, g, &x, n);
    if (x || veh == s->veh) {                     /* a press in another car that selects none: the first car keeps its own */
        s->sel = x;
        s->veh = veh;
    }
    return handled;
}

/* the extra station of the car the player sits in now (0 = none, or not that car) */
static inline int radiox_in_car(const RadioX *s, unsigned long veh)
{
    return veh && veh == s->veh ? s->sel : 0;
}

/* The clock of an extra station: where in the file (ms) it is at wall time now_ms.  t0_ms = the wall time the
 * clocks were started, off_ms = the station's own start offset, dur_ms = the length of the file.  Depends on
 * the wall time only, so a station goes on "playing" while another one is heard. */
static inline unsigned long radiox_pos_ms(unsigned long long now_ms, unsigned long long t0_ms, unsigned long off_ms,
                                          unsigned long dur_ms)
{
    if (!dur_ms)
        return 0;
    unsigned long long e = now_ms >= t0_ms ? now_ms - t0_ms : 0;
    return (unsigned long)((e + off_ms) % dur_ms);
}

/* the block of a .ctwa file (1024 DSP-ADPCM frames = 14336 samples) that holds position pos_ms */
static inline unsigned long radiox_block(unsigned long pos_ms, unsigned long rate, unsigned long nblocks)
{
    unsigned long long b = (unsigned long long)pos_ms * rate / 1000 / (1024 * 14);
    return nblocks ? (unsigned long)(b % nblocks) : 0;
}

/* start offsets that differ from station to station and from run to run (seed: anything that changes) */
static inline unsigned long radiox_rand(unsigned long *seed)
{
    *seed = *seed * 1664525ul + 1013904223ul;
    return (*seed >> 8) & 0xFFFFFFul;
}

#endif
