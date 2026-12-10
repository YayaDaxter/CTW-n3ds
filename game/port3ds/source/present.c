/* present.c - every finished picture is shown at a planned VBlank, from five framebuffer sets per screen.
 *
 * Why (console test21): the game makes a new 3D frame every second display refresh (30 a second), and a picture
 * takes 20-35 ms to make.  citro3d shows a picture at the first VBlank after the GPU finished it, so a 3D frame
 * appeared 2 refreshes after its VBlank one time and 3 the next: on screen frames stayed 1, 2 or 3 refreshes -
 * the uneven motion the user saw while walking and driving (the game itself ran at full speed, 59.8).
 * Now every picture carries the VBlank its 3D frame belongs to ('trig', render.c frame_vblank), and it is shown at
 * trig + delay, where the delay is chosen from the recent pictures so that nearly all of them are finished in time.
 * Pictures then keep the game's rhythm exactly; one refresh of latency is the price.
 * citro3d keeps doing the drawing and the display transfer; the linker wraps (Makefile: --wrap) two libctru calls:
 *  - gfxGetFramebuffer: citro3d asks where to put the picture (at C3D_FrameEnd) -> one of our sets;
 *  - gfxScreenSwapBuffers: citro3d says the picture is finished (GSP thread) -> it waits here for its VBlank.
 * Five sets: one on screen, the one before it (scanned out until the next VBlank), up to two finished and
 * waiting (a slow picture followed by a fast one: both must keep their VBlanks), one being drawn.
 * The swap and VBlank callbacks both run on the GSP event thread, so they never race each other; the render thread
 * takes the lock for its short look at the sets. */
#include <3ds.h>
#include <stdio.h>
#include <string.h>
#include "port.h"
#include "present.h"

#define NSETS 5
#define NQ 2                                    /* finished pictures waiting for their VBlank */
#define TOP_BYTES (240 * 400 * 3)
#define BOT_BYTES (240 * 320 * 3)

typedef struct Set {
    u8 *top_l, *top_r, *bot;
    u32 vram;                                   /* 0x200 when in VRAM (the display needs to know: mode bit 9) */
} Set;

typedef struct Pic {
    int set;
    u32 due, screens;
    u8 stereo;
} Pic;

static Set sets[NSETS];
static volatile int pr_on;
/* test33 boot screen (splash.c): while set (and pacing is off), citro3d's libctru swaps are dropped - the probes'
 * and self-tests' pictures go into the back buffer, the front buffer keeps the splash */
volatile int present_splash_hold;
volatile u32 present_splash_skipped;
static volatile u32 vbl_n;                       /* VBlanks counted here (GSP thread) */
static LightLock lock;

/* the picture being drawn (render thread writes it under the lock, the GSP thread reads it) */
static volatile int draw_i = -1;
static volatile u32 draw_trig, draw_due, draw_screens;
/* GSP thread only: what citro3d has handed over of the picture being drawn */
static u32 fin_screens;
static u8 fin_stereo;
/* finished pictures in the order of their due VBlank, the one on screen, the one before it */
static Pic q[NQ];
static volatile int nq;
static volatile int shown_i = -1, prev_i = -1;
static volatile u8 shown_stereo;
static volatile u32 prev_free;
static u8 swap_id[2];

/* statistics (since the last present_stats) */
static u32 st_shown, st_late, st_dropped, st_hold[5], st_waits, st_stray;
static u32 last_show_vbl, last_show_valid;
static volatile u32 delay = 2;                   /* VBlanks from 'trig' to the VBlank at which the picture is handed over */
static u32 st_changes;                          /* changes of the delay (each one is an uneven refresh) */

/* gives back what a framebuffer set holds (linear memory, or VRAM when the set was made there) */
static void set_free(Set *t)
{
    if (t->top_l) { if (t->vram) vramFree(t->top_l); else linearFree(t->top_l); }
    if (t->top_r) { if (t->vram) vramFree(t->top_r); else linearFree(t->top_r); }
    if (t->bot) { if (t->vram) vramFree(t->bot); else linearFree(t->bot); }
    t->top_l = t->top_r = t->bot = NULL;
    t->vram = 0;
}

int present_init(void)
{
    if (port_switch_off("nopresent.txt")) {
        port_trace("picture pacing: off (nopresent.txt)\n");
        return 0;
    }
    /* without the VBlank callback (rt_3ds.c on_vblank) nothing would ever be shown */
    u32 v0 = vbl_n;
    for (int i = 0; i < 60 && vbl_n == v0; i++)
        svcSleepThread(1000000);
    if (vbl_n == v0) {
        port_trace("picture pacing: off (no VBlank callback)\n");
        return 0;
    }
    /* linear memory first (as libctru's own framebuffers), VRAM if that is short (the emulator build) */
    u32 nv = 0;
    for (int i = 0; i < NSETS; i++) {
        Set *t = &sets[i];
        t->top_l = linearMemAlign(TOP_BYTES, 0x100);
        t->top_r = linearMemAlign(TOP_BYTES, 0x100);
        t->bot = linearMemAlign(BOT_BYTES, 0x100);
        if (!t->top_l || !t->top_r || !t->bot) {
            if (t->top_l) linearFree(t->top_l);
            if (t->top_r) linearFree(t->top_r);
            if (t->bot) linearFree(t->bot);
            t->top_l = vramAlloc(TOP_BYTES);
            t->top_r = vramAlloc(TOP_BYTES);
            t->bot = vramAlloc(BOT_BYTES);
            t->vram = 0x200;
            nv++;
        }
        if (!t->top_l || !t->top_r || !t->bot) {
            port_trace("picture pacing: no memory for framebuffer set %d (linear free %lu KB, VRAM free %lu KB), off\n", i,
                       linearSpaceFree() >> 10, vramSpaceFree() >> 10);
            for (int k = 0; k <= i; k++)                 /* the sets already taken (and this one's parts) go back */
                set_free(&sets[k]);
            return 0;
        }
        if (!t->vram) {
            memset(t->top_l, 0, TOP_BYTES);
            memset(t->top_r, 0, TOP_BYTES);
            memset(t->bot, 0, BOT_BYTES);
            GSPGPU_FlushDataCache(t->top_l, TOP_BYTES);
            GSPGPU_FlushDataCache(t->top_r, TOP_BYTES);
            GSPGPU_FlushDataCache(t->bot, BOT_BYTES);
        }
    }
    if (nv)
        port_trace("picture pacing: %lu of %d framebuffer sets in VRAM\n", nv, NSETS);
    LightLock_Init(&lock);
    port_barrier();
    pr_on = 1;
    port_trace("picture pacing: on (%d framebuffer sets, shown at a planned VBlank)\n", NSETS);
    return 1;
}

void present_stop(void)
{
    pr_on = 0;
    port_barrier();
}

u32 present_vblanks(void)
{
    return vbl_n;
}

static void show(const Pic *p)
{
    const Set *s = &sets[p->set];
    if (p->screens & 1) {
        u32 mode = GSP_BGR8_OES | (gfxIs3D() ? 0x20u : 0x40u) | 0x100u | s->vram;
        swap_id[0] ^= 1;
        gspPresentBuffer(GSP_SCREEN_TOP, swap_id[0], s->top_l, p->stereo ? s->top_r : s->top_l, 240 * 3, mode);
    }
    if (p->screens & 2) {
        swap_id[1] ^= 1;
        gspPresentBuffer(GSP_SCREEN_BOTTOM, swap_id[1], s->bot, s->bot, 240 * 3, GSP_BGR8_OES | 0x100u | s->vram);
    }
}

/* GSP thread, at every top-screen VBlank (called from rt_3ds.c before the game is woken): the newest finished
 * picture that is due goes to the display; older due ones are dropped (they missed their VBlank) */
/* test36 (console test35: HOME and back froze the picture): while the app is away (HOME menu, sleep) nothing is
 * handed to the display; on return the queued pictures are stale and are dropped */
static volatile int pr_hold;
void present_suspend(void)
{
    pr_hold = 1;
    port_barrier();
}

void present_resume(void)
{
    LightLock_Lock(&lock);
    nq = 0;
    prev_i = -1;
    last_show_valid = 0;
    LightLock_Unlock(&lock);
    port_barrier();
    pr_hold = 0;
}

void present_vblank(void)
{
    u32 n = ++vbl_n;
    if (!pr_on || pr_hold)
        return;
    LightLock_Lock(&lock);
    int k = -1;
    for (int i = 0; i < nq; i++)
        if ((s32)(n - q[i].due) >= 0)
            k = i;
    if (k >= 0) {
        Pic p = q[k];
        st_dropped += (u32)k;
        for (int i = k + 1; i < nq; i++)
            q[i - k - 1] = q[i];
        nq -= k + 1;
        show(&p);
        if ((s32)(n - p.due) > 0)
            st_late++;
        if (last_show_valid) {
            u32 held = n - last_show_vbl;
            st_hold[held < 4 ? held : 4]++;
        }
        last_show_vbl = n;
        last_show_valid = 1;
        st_shown++;
        prev_i = shown_i;
        prev_free = n + 2;                      /* it is scanned out until the next VBlank; one more for safety */
        shown_i = p.set;
        shown_stereo = p.stereo;
    }
    LightLock_Unlock(&lock);
}

/* render thread, before C3D_FrameEnd: pick the buffer set for this picture.  'trig' = the VBlank the picture
 * belongs to, screens 1 top, 2 bottom.  0 = pacing is off (citro3d's own buffers are used). */
int present_begin(u32 trig, u32 screens)
{
    if (!pr_on)
        return 0;
    /* the previous picture's "finished" comes from the GSP thread right after the GPU is done; C3D_FrameBegin has
     * waited for the GPU, so it is due any moment.  Never given up early: a stray "finished" would show a set that
     * is being drawn.  After a second something is badly wrong: pacing off. */
    for (int i = 0; draw_i >= 0; i++) {
        if (i == 10000) {
            port_trace("picture pacing: a picture never finished, off\n");
            present_stop();
            return 0;
        }
        svcSleepThread(100000);
    }
    for (int tries = 0;; tries++) {
        LightLock_Lock(&lock);
        int busy[NSETS] = {0};
        if (shown_i >= 0) busy[shown_i] = 1;
        if (prev_i >= 0 && (s32)(vbl_n - prev_free) < 0) busy[prev_i] = 1;
        for (int i = 0; i < nq; i++)
            busy[q[i].set] = 1;
        int pick = -1;
        for (int i = 0; i < NSETS; i++)
            if (!busy[i]) { pick = i; break; }
        if (pick >= 0) {
            /* never due before a picture already waiting: the display order is the order of the 3D frames */
            u32 due = trig + delay;
            if (nq && (s32)(due - q[nq - 1].due) < 0)
                due = q[nq - 1].due;
            draw_trig = trig;
            draw_due = due;
            draw_screens = screens;
            port_barrier();
            draw_i = pick;
            LightLock_Unlock(&lock);
            return 1;
        }
        LightLock_Unlock(&lock);
        if (tries == 0)
            st_waits++;
        if (tries >= 400) {                     /* nothing frees up in 40 ms: show citro3d's own buffers */
            port_trace("picture pacing: no free framebuffer for 40 ms, off\n");
            present_stop();
            return 0;
        }
        svcSleepThread(100000);
    }
}

/* ---- the delay ----------------------------------------------------------------------------------------------------
 * A picture that finishes 'lat' VBlanks after its own needs a delay of lat + 1 to be shown on time.  One slow
 * picture is ignored: the delay that a stretch of pictures needs is its second-largest lat + 1.
 *  - Up at once, to what the last 32 pictures (a second) need: from then on pictures would be late, each late one
 *    is two uneven refreshes (one frame held longer, the next shorter), the step up is a single one.
 *  - Down towards what the last 'quiet' pictures need, as soon as that is less: one VBlank at a time (the picture
 *    before is then on screen for one refresh less; a larger step would drop a picture, see present_vblank), and
 *    the next step not before 32 pictures later: two steps on pictures in a row would show two frames of the game
 *    for one refresh each, a jump forward of 33 ms that is seen, where two single short frames a second apart
 *    are not.  quiet = 64 pictures, 2 seconds: after a heavy scene the delay is one lower 2 seconds after the
 *    last pair of slow pictures, two lower after 3.
 *    Until test26 the way down was one VBlank per 300 pictures in a row that would have allowed it, and the count
 *    started again whenever two slow pictures fell into one second.  Console test26: the delay went to 4 (67 ms)
 *    in the first busy seconds of driving and stayed for the 3 minutes of the run; standing still afterwards
 *    ("held 2:30, late 0" for 20 seconds, pictures of 14 ms that need a delay of 2 or 3) it took 32 seconds to
 *    get to 3 and 10 more to 2 - a display lag of one or two refreshes for nothing.
 *  - Changes must stay rare: when the delay has to go up again within 300 pictures of a step down, that step was
 *    a mistake, and the quiet time needed for the next one doubles (up to 512 pictures); a step down that holds
 *    for 300 pictures brings it back to 64.  With bursts of slow pictures every few seconds the delay therefore
 *    settles at the high value after two or three tries instead of going up and down with every burst.
 *    A step down is judged once, by the first rise after it: one busy stretch often raises the delay twice (to 3
 *    on the first pair of slow pictures, to 4 on the next), and counting that as two mistakes would make the next
 *    way down take 256 pictures instead of 128 - or, with the second rise just past the 300, forget the mistake.
 * How many of the last N pictures needed a delay of at least L + 1 is not counted from a history: for every level
 * L (lat >= L, 1-3; lat is capped at 3 like the delay at 4) the numbers of the last two pictures that reached it
 * are kept - "at least two of the last N reached L" is "the second-last one is less than N pictures back". */
#define LEVELS 4
#define QUIET_MIN 64
#define QUIET_MAX 512
#define REGRET 300
#define DOWN_GAP 32
static u32 lat_n;                               /* pictures so far */
static u32 lv_last[LEVELS][2];                  /* per level: picture numbers (1-based, 0 = none) of the last two that reached it */
static u32 quiet = QUIET_MIN, last_down;        /* last_down: picture number of the last step down (0 = none) */
static int judged;                              /* the last step down has been counted as a mistake or as holding */

/* the delay the last 'n' pictures need */
static u32 need(u32 n)
{
    for (u32 l = LEVELS - 1; l >= 1; l--)
        if (lv_last[l][1] && lat_n - lv_last[l][1] < n)
            return l + 1;
    return 1;
}

static void learn(u32 lat)
{
    if (lat > LEVELS - 1)
        lat = LEVELS - 1;
    lat_n++;
    for (u32 l = 1; l <= lat; l++) {
        lv_last[l][1] = lv_last[l][0];
        lv_last[l][0] = lat_n;
    }
    u32 up = need(32);
    if (up > delay) {
        if (last_down && !judged) {
            if (lat_n - last_down >= REGRET)
                quiet = QUIET_MIN;
            else if (quiet < QUIET_MAX)
                quiet *= 2;
            judged = 1;
        }
        delay = up;
        st_changes++;
        return;
    }
    if (lat_n < quiet)
        return;                                 /* (not before that many pictures have been seen at all) */
    if (last_down && lat_n - last_down < DOWN_GAP)
        return;
    if (need(quiet) < delay) {
        delay--;
        last_down = lat_n;
        judged = 0;
        st_changes++;
    }
}

/* ---- the two libctru calls citro3d makes ---------------------------------------------------------------------- */
u8 *__real_gfxGetFramebuffer(gfxScreen_t screen, gfx3dSide_t side, u16 *width, u16 *height);
void __real_gfxScreenSwapBuffers(gfxScreen_t scr, bool hasStereo);

u8 *__wrap_gfxGetFramebuffer(gfxScreen_t screen, gfx3dSide_t side, u16 *width, u16 *height)
{
    int i = draw_i;
    if (!pr_on || i < 0)
        return __real_gfxGetFramebuffer(screen, side, width, height);
    if (width) *width = 240;
    if (screen == GFX_TOP) {
        if (height) *height = 400;
        return side == GFX_RIGHT ? sets[i].top_r : sets[i].top_l;
    }
    if (height) *height = 320;
    return sets[i].bot;
}

/* GSP thread: citro3d's display transfer for a screen is done.  Both screens of a picture arrive one after the
 * other in the same callback (top first); the picture is complete when every screen drawn has arrived. */
void __wrap_gfxScreenSwapBuffers(gfxScreen_t scr, bool hasStereo)
{
    if (!pr_on) {
        if (present_splash_hold) {
            present_splash_skipped++;
            return;
        }
        __real_gfxScreenSwapBuffers(scr, hasStereo);
        return;
    }
    LightLock_Lock(&lock);
    int i = draw_i;
    if (i < 0) {                                /* not one of ours (cannot happen while pacing is on) */
        st_stray++;
        LightLock_Unlock(&lock);
        return;
    }
    if (scr == GFX_TOP) {
        fin_screens |= 1;
        fin_stereo = hasStereo;
    } else {
        fin_screens |= 2;
    }
    if ((fin_screens & draw_screens) != draw_screens) {   /* the other screen's swap follows in this callback */
        LightLock_Unlock(&lock);
        return;
    }
    if (nq == NQ) {                             /* both slots taken: the oldest gives way */
        q[0] = q[1];
        nq--;
        st_dropped++;
    }
    q[nq].set = i;
    q[nq].due = draw_due;
    q[nq].screens = fin_screens;
    q[nq].stereo = fin_stereo;
    nq++;
    u32 trig = draw_trig;
    fin_screens = 0;
    draw_i = -1;
    LightLock_Unlock(&lock);
    s32 lat = (s32)(vbl_n - trig);              /* negative: finished before its own VBlank came */
    learn(lat > 0 ? (u32)lat : 0);
}

/* the picture last handed over (for the emulator build's screenshots) */
const u8 *present_last(gfxScreen_t screen, gfx3dSide_t side)
{
    if (!pr_on)
        return __real_gfxGetFramebuffer(screen, side, NULL, NULL);
    LightLock_Lock(&lock);
    int i = nq ? q[nq - 1].set : shown_i;
    int stereo = nq ? q[nq - 1].stereo : shown_stereo;
    LightLock_Unlock(&lock);
    if (i < 0)
        return __real_gfxGetFramebuffer(screen, side, NULL, NULL);
    if (screen == GFX_TOP)
        return side == GFX_RIGHT && stereo ? sets[i].top_r : sets[i].top_l;
    return sets[i].bot;
}

void present_stats(char *out, u32 size)
{
    if (!pr_on) {
        snprintf(out, size, "pacing off");
        return;
    }
    snprintf(out, size, "shown %lu (held 1:%lu 2:%lu 3:%lu 4+:%lu) late %lu dropped %lu waits %lu stray %lu delay %lu "
             "changes %lu quiet %lu",
             st_shown, st_hold[1], st_hold[2], st_hold[3], st_hold[4], st_late, st_dropped, st_waits, st_stray, delay,
             st_changes, quiet);
    st_shown = st_late = st_dropped = st_waits = st_stray = st_changes = 0;
    memset(st_hold, 0, sizeof st_hold);
}
