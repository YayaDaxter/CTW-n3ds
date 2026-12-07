/* rt.c - runtime core: virtual interrupts, OS/SDK replacements (HLE), the hardware register model and DMA. */
#include "rt.h"

/* ---- runtime state --------------------------------------------------------------------------------------- */
#define MAX_PENDING 8

typedef struct PendingCall {
    u32 fn;
    u32 a[4];
} PendingCall;

static struct {
    u32 vI;                       /* virtual CPSR I bit: 0x80 = interrupts masked */
    u32 ime, ie, ifl;             /* interrupt master enable / enable / flags */
    u32 dispstat;
    u32 frame;
    u64 next_vblank;
    u32 keys, extkeys;
    int in_irq;
    GuestCtx irq_ctx;             /* the context an interrupt handler interrupted */
    PendingCall pend[MAX_PENDING];
    int npend;
    u32 vramcnt[9];
    u32 backup_type;
    u32 divsh[0x40];              /* divider / square root register shadow (0x280..0x2BF) */
    u32 switches, irqs;
    int vbl_wake, vbl_in_handler; /* the picture of this VBlank waits for the game's VBlank handler */
    u64 vbl_wake_t;
} S;

/* Overlay code range (set by the loader): ROM reads into it need the instruction cache flushed, other reads are
 * data and need nothing.  Default: everything is code (the test harness). */
u32 rt_code_lo = 0, rt_code_hi = 0xFFFFFFFFu;

GuestCtx rt_jump;

#define HLE_IRQ_RETURN_ADDR (RT_TRAMP_BASE + 0x80)    /* the stub the SDK interrupt handler returns to */
#define THREAD_SWITCH_ADDR  0x01FFF8C0u
#define IRQ_TABLE           0x027E0024u               /* OS interrupt handler table (DTCM) */
#define OSI_IRQQ            0x027E0A14u
#define OSI_THREADINFO      0x021F94E4u
#define SND_MGR             0x021F9860u
#define SND_CALL_ALARM      0x021378DDu               /* SNDi_CallAlarmHandler (Thumb) */

static inline u32 rd32(u32 a) { return *(volatile u32 *)a; }
static inline u16 rd16(u32 a) { return *(volatile u16 *)a; }
static inline void wr32(u32 a, u32 v) { *(volatile u32 *)a = v; }
static inline void wr16(u32 a, u32 v) { *(volatile u16 *)a = (u16)v; }

/* ---- async save (backup) completions (test48) ---------------------------------------------------------------------
 * Console test44/47: the game's autosave never ended (the save icon spun for ever), only the first 500 bytes of the
 * slot reached the card, the checksum at offset 4 stayed stale -> "Save data corrupt or invalid" and a wipe at the
 * next start.  On a DS an async CARD backup request finishes milliseconds later and its callback runs in the card
 * thread after the requester has returned.  cSaveGameMgr::SaveCurrent / ::Process store job state 1 ("chunk write in
 * flight") only AFTER cCard::Write returns (0x020FAC66, 0x020FA634; no SDK call in between).  h_card_stream queued
 * the callback and irq_try ran it at the same HLE return, inside CARDi_RequestStreamCommand: AsyncJobCallback
 * (0x020FA54C) saw state 0/2, which it ignores, then state 1 was stored and nothing ever changed it again
 * (reproduced in Azahar: callback in the same SDK call, state 0).  Now a completion waits in its own queue and is
 * delivered only at a later SDK call (seq) of the requesting thread (thread) in a later frame (frame, DS-like
 * latency); after 30 frames any thread may take it (logged), so a requester that makes no more SDK calls cannot
 * hold it for ever.  The game never has more than one async request in flight, so the queue behaves as the single
 * slot that was verified in Azahar (25 operations, checksum ok); a second one is logged, never overwritten. */
extern u32 rt_dbg_pos;                 /* SDK calls so far; hle_enter counts a call before its handler runs */
#define SAVE_MGR      0x021F034Cu      /* cSaveGameMgr: +4 async job state (0 idle, 1 write, 2 next write, 3 next
                                        * read, 4 read, 5 checksum write in flight) */
#define CARD_DONE_MAX 4
static struct { u32 fn, arg, frame, thread, seq; } card_done[CARD_DONE_MAX];
static int card_ndone;
static u32 sv_lines;                   /* per-call save log lines so far (capped at 400) */
static u32 sv_warn;                    /* other save warnings so far (capped) */

/* ---- guest contexts ---------------------------------------------------------------------------------------- */
static void capture(GuestCtx *x, const HleCall *c, u32 ret)
{
    for (int i = 0; i < 12; i++)
        x->r[i] = c->r[i];
    x->r[0] = ret;
    x->r[12] = 0;
    x->sp = c->sp;
    x->lr = c->lr;
    x->pc = c->lr;                       /* resume where the HLE'd function returns to */
    x->flags = 0;
    x->vI = S.vI;
}

/* OSContext: +0 cpsr, +4..+0x34 r0..r12, +0x38 sp, +0x3C lr, +0x40 pc+4 */
static void ctx_store(u32 base, const GuestCtx *x, u32 resume)
{
    u32 *p = (u32 *)base;
    p[0] = (x->flags & 0xF0000000u) | 0x1F | x->vI;
    for (int i = 0; i < 13; i++)
        p[1 + i] = x->r[i];
    p[14] = x->sp;
    p[15] = x->lr;
    p[16] = resume + 4;
}

static void ctx_load(u32 base, GuestCtx *x)
{
    const u32 *p = (const u32 *)base;
    x->flags = p[0] & 0xF0000000u;
    x->vI = p[0] & 0x80;
    for (int i = 0; i < 13; i++)
        x->r[i] = p[1 + i];
    x->sp = p[14];
    x->lr = p[15];
    x->pc = p[16] - 4;
}

/* ---- interrupt delivery --------------------------------------------------------------------------------- */
static void inject(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3)
{
    GuestCtx *j = &rt_jump;
    for (int i = 0; i < 13; i++)
        j->r[i] = 0;
    j->r[0] = a0;
    j->r[1] = a1;
    j->r[2] = a2;
    j->r[3] = a3;
    j->sp = IRQ_STACK_TOP;
    j->lr = HLE_IRQ_RETURN_ADDR;
    j->pc = fn;
    j->flags = 0;
    j->vI = 0x80;
    S.vI = 0x80;                          /* IRQs are masked while a handler runs */
    S.in_irq = 1;
}

static void queue_call(u32 fn, u32 a0, u32 a1)
{
    if (S.npend < MAX_PENDING) {
        PendingCall *p = &S.pend[S.npend++];
        p->fn = fn;
        p->a[0] = a0;
        p->a[1] = a1;
        p->a[2] = p->a[3] = 0;
    } else {
        /* test48: was silent.  The sound alarms only queue while there is room; this can still hit the thread
         * switch callback (OS_SetSwitchThreadCallback) - and until test48 a save completion, which froze the save */
        static u32 told;
        if (told++ < 20)
            pal_log("rt: pending call DROPPED, queue full (function, argument)", fn, a0);
    }
}

/* Called at every HLE return: deliver a pending interrupt or callback.  Returns 1 when rt_jump was filled. */
static int irq_try(HleCall *c, u32 ret)
{
    /* sound alarms (the clock of the game's streams): on a DS the second processor sends a FIFO word and the
     * FIFO interrupt handler calls SNDi_CallAlarmHandler; here the call is queued directly */
    u32 alarm;
    while (S.npend < MAX_PENDING && pal_snd_alarm(&alarm))
        queue_call(SND_CALL_ALARM, alarm, 0);
    if (S.in_irq || S.vI)
        return 0;
    if ((S.ime & 1) && (S.ie & S.ifl)) {
        u32 handler = rd32(IRQ_HANDLER_PTR);
        if (handler) {
            capture(&S.irq_ctx, c, ret);
            inject(handler, 0, 0, 0, 0);
            S.irqs++;
            return 1;
        }
    }
    /* test48: an async save completion (see card_done): after the request's own SDK call, in a later frame, in the
     * requesting thread (or any thread 30 frames on) */
    if (card_ndone && rt_dbg_pos != card_done[0].seq && S.frame != card_done[0].frame) {
        u32 th = rd32(OSI_THREADINFO + 4), waited = S.frame - card_done[0].frame;
        if (th == card_done[0].thread || waited > 30) {
            u32 fn = card_done[0].fn, arg = card_done[0].arg, job = rd32(SAVE_MGR + 4);
            if (th != card_done[0].thread && sv_warn++ < 40)
                pal_log("save: completion delivered on another thread after 30 frames (requesting thread, now)",
                        card_done[0].thread, th);
            if (job != 1 && job != 4 && job != 5) {
                if (sv_warn++ < 40)            /* AsyncJobCallback 0x020FA54C does nothing in states 0, 2, 3 */
                    pal_log("save: completion arrives in job state the game IGNORES (frame, job)", S.frame, job);
            } else if (sv_lines < 400) {
                sv_lines++;
                pal_log("save: done (frame, job | frames waited << 8)", S.frame, job | waited << 8);
            }
            for (int i = 1; i < card_ndone; i++)
                card_done[i - 1] = card_done[i];
            card_ndone--;
            capture(&S.irq_ctx, c, ret);
            inject(fn, arg, 0, 0, 0);
            return 1;
        }
    }
    if (S.npend) {
        PendingCall p = S.pend[0];
        for (int i = 1; i < S.npend; i++)
            S.pend[i - 1] = S.pend[i];
        S.npend--;
        capture(&S.irq_ctx, c, ret);
        inject(p.fn, p.a[0], p.a[1], p.a[2], p.a[3]);
        return 1;
    }
    return 0;
}

/* ---- time and frames ---------------------------------------------------------------------------------------- */
u32 rt_dbg_vcount[4];                         /* VCOUNT reads: in a handler inside/outside lines 192..212, elsewhere in/out */
static u64 vblank_time;                       /* pal_ticks() when the last VBlank was handed to the game */

/* Registers with side effects must only be written by interpreted code (the register model).  A native function
 * that the function lists missed writes plain memory instead: nothing happens (no division, no DMA, no GX
 * command).  This check finds such writes after the fact: once per frame the memory behind those registers is
 * compared with what the model knows. */
static void io_audit(void)
{
    static u32 reported;
    if (reported >= 24)
        return;
    for (u32 o = 0x280; o < 0x2C0; o += 4) {
        if ((o >= 0x2A0 && o < 0x2B0) || o == 0x2B4)
            continue;                                         /* results: written by the model itself */
        if (IO(o) != S.divsh[(o - 0x280) >> 2]) {
            pal_log("IO audit: divider/sqrt register written by native code", o, IO(o));
            S.divsh[(o - 0x280) >> 2] = IO(o);
            reported++;
        }
    }
    for (u32 o = 0x400; o < 0x600; o += 4)
        if (IO(o)) {
            pal_log("IO audit: GX register written by native code", o, IO(o));
            IO(o) = 0;
            reported++;
        }
    for (u32 n = 0; n < 4; n++)
        if (IO(0x0B8 + 12 * n) & 0x80000000u) {
            pal_log("IO audit: DMA started by native code", n, IO(0x0B8 + 12 * n));
            IO(0x0B8 + 12 * n) &= 0x7FFFFFFFu;
            reported++;
        }
    if (IO(0x208) || IO(0x210) || IO(0x214)) {
        pal_log("IO audit: interrupt register written by native code", IO(0x208), IO(0x210));
        IO(0x208) = IO(0x210) = IO(0x214) = 0;
        reported++;
    }
}

/* X, Y and the lid are wired to the DS's second processor, which copies them into a word of shared memory once a
 * frame; the SDK's PAD_Read() ORs that word into KEYINPUT (0 = pressed).  Nothing filled it, so the game saw X and
 * Y held down for ever and never got a fresh press (console test14: "X does nothing, cannot get into the car"). */
#define XY_BUF 0x027FFFA8u
static void xy_publish(void)
{
    wr16(XY_BUF, ((S.extkeys & 3) << 10) | 0x2000 | ((S.extkeys & 0x80) << 8));
}

/* test48: the game's async save job, once per frame: when it starts, when it ends, and once if it runs 10 s (the
 * stuck autosave of console test44/47 showed nothing in the log).  cSaveGameMgr 0x021F034C +4 = job state. */
static u32 job_prev, job_start, job_told;
static int job_stuck;
static void save_job_watch(void)
{
    u32 j = rd32(SAVE_MGR + 4);
    if (j && !job_prev) {
        job_start = S.frame;
        job_stuck = 0;
        if (job_told++ < 200)
            pal_log("save: job started (frame, state)", S.frame, j);
    } else if (!j && job_prev) {
        if (job_told++ < 200)
            pal_log("save: job finished (start frame, frames)", job_start, S.frame - job_start);
    }
    if (j && !job_stuck && S.frame - job_start >= 600) {
        job_stuck = 1;
        pal_log("save: job STUCK for 10 s (job state, start frame)", j, job_start);
    }
    job_prev = j;
}

void rt_vblank_event(void)
{
    io_audit();
    save_job_watch();
    S.frame++;
    wr32(VBLANK_COUNTER, S.frame);
    S.keys = pal_keys();
    S.extkeys = pal_extkeys();
    xy_publish();
    pal_present();
    vblank_time = pal_ticks();
    if (S.dispstat & 8)
        S.ifl |= 1;
    /* The picture shows the 3D frame the game finished before this VBlank, with the textures the game's VBlank
     * handler (cRenderer::VBlankHandler -> VBlankProcess) uploads now - on a DS the 3D engine draws after that
     * upload.  Until test20 the renderer was woken here, before the handler ran, and decoded textures that had
     * not arrived yet: new textures were black for one picture (console test20, "the asphalt turns black for a
     * couple of frames" where a new district streams in).  Now the renderer is woken when the handler returns
     * (h_thread_switch), or when the game goes idle, or after 4 ms at the latest. */
    if ((S.dispstat & 8) && (S.ie & 1) && (S.ime & 1)) {
        S.vbl_wake = 1;
        S.vbl_wake_t = pal_ticks();
    } else {
        S.vbl_wake = 0;
        pal_vblank_done();
    }
}

static void vbl_wake_now(void)
{
    if (S.vbl_wake) {
        S.vbl_wake = 0;
        pal_vblank_done();
    }
}

/* pal_present() can take longer than a frame (a slow picture on the 3DS).  The next VBlank is then already due
 * when it returns, and without a floor the game would get a few instructions between two VBlanks and stand still
 * (console test7: 40 "frames" per second, no progress).  So after every VBlank the game is given at least half a
 * frame of time before the next one is forced on it; a game that finishes its frame earlier and waits for the
 * VBlank is not delayed by this. */
static u64 vblank_floor;

static void poll_time(void)
{
    u64 t = pal_ticks();
    if (S.vbl_wake && t - S.vbl_wake_t > ARM9_CYCLES_PER_FRAME / 4)
        vbl_wake_now();
    if (t < S.next_vblank || t < vblank_floor)
        return;
    if (t >= S.next_vblank + 4ull * ARM9_CYCLES_PER_FRAME)
        S.next_vblank = t;                /* we were stopped for a long time: do not replay the frames */
    S.next_vblank += ARM9_CYCLES_PER_FRAME;
    rt_vblank_event();
    vblank_floor = pal_ticks() + ARM9_CYCLES_PER_FRAME / 2;
}

static void idle_until_vblank(void)
{
    vbl_wake_now();                       /* the game is idle: whatever its handler uploads is done */
    pal_idle(S.next_vblank);
    S.next_vblank = pal_ticks() + ARM9_CYCLES_PER_FRAME;
    rt_vblank_event();
    vblank_floor = pal_ticks() + ARM9_CYCLES_PER_FRAME / 2;
}

/* ---- DMA ----------------------------------------------------------------------------------------------------- */
static void dma_run(u32 n, u32 src, u32 dst, u32 ctrl)
{
    if (!(ctrl & 0x80000000u))
        return;
    u32 count = ctrl & 0x1FFFFF;
    if (count == 0)
        count = 0x200000;
    u32 unit = (ctrl & (1u << 26)) ? 4 : 2;
    u32 dmode = (ctrl >> 21) & 3, smode = (ctrl >> 23) & 3, timing = (ctrl >> 27) & 7;
    if (ctrl & (1u << 30))
        S.ifl |= 1u << (8 + n);           /* DMA-complete interrupt: delivered at the next safe point */
    if (timing == 7 && dst >= 0x04000400 && dst < 0x04000440) {
        pal_gx_fifo_block((const u32 *)src, count);
        return;
    }
    if (timing != 0)
        return;                           /* VBlank/HBlank/card timed transfers are not used */
    if (dst >= 0x04000400 && dst < 0x04000600 && unit == 4) {
        /* immediate DMA into the geometry engine (display lists): the IO window is not real hardware here */
        if (dmode == 2 && dst < 0x04000440 && smode == 0) {
            pal_gx_fifo_block((const u32 *)src, count);
            return;
        }
        int sstep = smode == 1 ? -4 : (smode == 2 ? 0 : 4);
        int dstep = dmode == 1 ? -4 : (dmode == 2 ? 0 : 4);
        u32 s = src, d = dst;
        for (u32 i = 0; i < count; i++) {
            u32 w = *(const u32 *)s;
            if (d < 0x04000440)
                pal_gx_fifo(w);
            else
                pal_gx_port(d - 0x04000000, w);
            s += (u32)sstep;
            d += (u32)dstep;
        }
        return;
    }
    if (smode == 0 && dmode == 0) {
        if (unit == 4) {
            u32 *d = (u32 *)dst;
            const u32 *s = (const u32 *)src;
            for (u32 i = 0; i < count; i++)
                d[i] = s[i];
        } else {
            u16 *d = (u16 *)dst;
            const u16 *s = (const u16 *)src;
            for (u32 i = 0; i < count; i++)
                d[i] = s[i];
        }
    } else if (smode == 2 && dmode == 0) {
        if (unit == 4) {
            u32 v = *(const u32 *)src;
            u32 *d = (u32 *)dst;
            for (u32 i = 0; i < count; i++)
                d[i] = v;
        } else {
            u16 v = *(const u16 *)src;
            u16 *d = (u16 *)dst;
            for (u32 i = 0; i < count; i++)
                d[i] = v;
        }
    } else {
        int sstep = smode == 1 ? -(int)unit : (smode == 2 ? 0 : (int)unit);
        int dstep = dmode == 1 ? -(int)unit : (dmode == 2 ? 0 : (int)unit);
        u32 s = src, d = dst;
        for (u32 i = 0; i < count; i++) {
            if (unit == 4)
                *(u32 *)d = *(const u32 *)s;
            else
                *(u16 *)d = *(const u16 *)s;
            s += sstep;
            d += dstep;
        }
    }
}

/* ---- hardware divider / square root ---------------------------------------------------------------------------- */
static u32 isqrt64(u64 x)
{
    u64 r = 0, bit = 1ull << 62;
    while (bit > x)
        bit >>= 2;
    while (bit) {
        if (x >= r + bit) {
            x -= r + bit;
            r = (r >> 1) + bit;
        } else {
            r >>= 1;
        }
        bit >>= 2;
    }
    return (u32)r;
}

static u64 sh64(u32 off)
{
    return (u64)S.divsh[(off - 0x280) >> 2] | ((u64)S.divsh[((off - 0x280) >> 2) + 1] << 32);
}

static void div_sqrt_update(u32 off)
{
    if (off < 0x2A0) {
        u32 mode = S.divsh[0] & 3;
        s64 num = (s64)sh64(0x290), den = (s64)sh64(0x298);
        if (mode == 0)
            num = (s32)(u32)num;
        if (mode < 2)
            den = (s32)(u32)den;              /* 32-bit divisor in the first two modes */
        s64 q, r;
        if (den == 0) {
            q = num >= 0 ? -1 : 1;
            r = num;
            if (mode == 0)
                q = (u32)q;
        } else if (den == -1) {
            q = -num;
            r = 0;
        } else {
            q = num / den;
            r = num - q * den;
        }
        *(volatile u64 *)(IO_BASE + 0x2A0) = (u64)q;
        *(volatile u64 *)(IO_BASE + 0x2A8) = (u64)r;
    }
    if (off >= 0x2B0 && off < 0x2C0) {
        u64 p = sh64(0x2B8);
        if (!(S.divsh[(0x2B0 - 0x280) >> 2] & 1))
            p &= 0xFFFFFFFFull;
        *(volatile u32 *)(IO_BASE + 0x2B4) = isqrt64(p);
    }
}

/* ---- the register model (armi calls these for every access in the 0x04xxxxxx window) ------------------------------- */
/* The frame boundary (rt_vblank_event) is the start of VBlank, i.e. scan line 192 of 263.  Code running in the
 * VBlank handler must see lines 192.. (cRenderer::VBlankProcess only uploads textures while VCOUNT is 192..212). */
static u32 vcount_now(void)
{
    /* Scan line 192 (start of VBlank) is the moment the VBlank was handed to the game, i.e. AFTER pal_present
     * returned.  Counting from the scheduled time made a slow picture (more than a frame on the 3DS) look like the
     * VBlank period was long over when the game's VBlank handler ran: cRenderer::VBlankProcess then never uploaded
     * a texture (it only does so on lines 192..212) and the game waited for the upload forever (console test8). */
    u64 t = pal_ticks();
    u64 into = t >= vblank_time ? t - vblank_time : 0;
    /* Inside an interrupt handler the line stays 192.  cRenderer::VBlankProcess uploads a queued texture only
     * if its size fits the lines left until 212 (2600 bytes per line: the speed of a DS DMA).  Here the copy
     * itself costs no scan lines, but real time passes before the handler gets to the check; an upload near
     * the 52 000 byte limit could then wait forever at the head of the queue. */
    if (S.in_irq)
        into = 0;
    u32 v = (u32)((192 + into * 263ull / ARM9_CYCLES_PER_FRAME) % 263);
    if (S.in_irq)
        rt_dbg_vcount[v >= 192 && v <= 212 ? 0 : 1]++;
    else
        rt_dbg_vcount[v >= 192 && v <= 212 ? 2 : 3]++;
    return v;
}

static u32 dispstat_now(u32 v)
{
    u32 st = S.dispstat & ~7u;
    if (v >= 192 && v < 262)
        st |= 1;                                      /* in VBlank */
    if (v == (((S.dispstat >> 8) & 0xFF) | ((S.dispstat & 0x80) << 1)))
        st |= 4;                                      /* VCOUNT match */
    return st;
}

static u32 io_word(u32 off)                       /* register value as the CPU sees it, 32-bit aligned view */
{
    switch (off) {
    case 0x004: { u32 v = vcount_now(); return dispstat_now(v) | (v << 16); }
    case 0x130: return (S.keys & 0x3FF) | ((IO(0x130) >> 16) << 16);
    case 0x134: return (IO(0x134) & 0xFFFF) | (S.extkeys << 16);
    case 0x184: return 0x0101 | (IO(0x184) & 0xFFFF0000u);     /* IPC FIFO: both queues empty */
    case 0x208: return S.ime;
    case 0x210: return S.ie;
    case 0x214: return S.ifl;
    case 0x600: return 0x06000000;
    default: return IO(off);
    }
}

u32 armi_io_read(u32 addr, int size)
{
    u32 off = addr - IO_BASE;
    if (off >= 0x100000)
        return 0;                                 /* IPC / cartridge receive FIFOs */
    u32 v = io_word(off & ~3u);
    unsigned sh = (off & 3u) * 8;
    if (size == 4)
        return v;
    return size == 2 ? (v >> sh) & 0xFFFF : (v >> sh) & 0xFF;
}

static void vramcnt_check(void)
{
    u32 cur[9];
    for (int i = 0; i < 7; i++)
        cur[i] = *(volatile u8 *)(IO_BASE + 0x240 + i);
    cur[7] = *(volatile u8 *)(IO_BASE + 0x248);
    cur[8] = *(volatile u8 *)(IO_BASE + 0x249);
    int changed = 0;
    for (int i = 0; i < 9; i++)
        if (cur[i] != S.vramcnt[i]) {
            S.vramcnt[i] = cur[i];
            changed = 1;
        }
    if (changed)
        pal_vram_remap();
}

void armi_io_write(u32 addr, u32 value, int size)
{
    u32 off = addr - IO_BASE;
    if (off >= 0x100000)
        return;
    /* special registers see the merged 32-bit value */
    u32 base = off & ~3u;
    unsigned sh = (off & 3u) * 8;
    u32 old = io_word(base);
    u32 merged = old;
    if (size == 4)
        merged = value;
    else if (size == 2)
        merged = (old & ~(0xFFFFu << sh)) | ((value & 0xFFFF) << sh);
    else
        merged = (old & ~(0xFFu << sh)) | ((value & 0xFF) << sh);

    if (off >= 0x400 && off < 0x440) {
        pal_gx_fifo(value);
        return;
    }
    if (off >= 0x440 && off < 0x600) {
        pal_gx_port(off, value);
        return;
    }
    switch (base) {
    case 0x004:                                   /* DISPSTAT low half; VCOUNT is read-only */
        S.dispstat = (S.dispstat & 7) | (merged & 0xFFF8);
        IO(0x004) = merged & 0xFFFF;
        return;
    case 0x188:                                   /* IPC FIFO send: the sound driver's command lists */
        pal_ipc_send(merged);
        return;
    case 0x208:
        S.ime = merged & 1;
        return;
    case 0x210:
        S.ie = merged;
        return;
    case 0x214:                                   /* IF: writing a 1 acknowledges the interrupt */
        S.ifl &= ~(size == 4 ? value : (size == 2 ? (value & 0xFFFF) << sh : (value & 0xFF) << sh));
        return;
    default:
        break;
    }
    /* plain storage first (the compositor and later reads see it) */
    if (size == 4)
        *(volatile u32 *)addr = value;
    else if (size == 2)
        *(volatile u16 *)addr = (u16)value;
    else
        *(volatile u8 *)addr = (u8)value;

    if (off >= 0x280 && off < 0x2C0) {
        S.divsh[(base - 0x280) >> 2] = IO(base);
        div_sqrt_update(base);
    } else if (off >= 0x0B0 && off < 0x0E0) {
        u32 n = (off - 0x0B0) / 12;
        u32 cb = 0x0B0 + 12 * n;
        if (base == cb + 8) {                     /* DMAxCNT written: run the transfer */
            u32 ctrl = IO(cb + 8);
            if (ctrl & 0x80000000u) {
                dma_run(n, IO(cb), IO(cb + 4), ctrl);
                IO(cb + 8) = ctrl & 0x7FFFFFFFu;  /* transfers complete at once */
            }
        }
    } else if (off >= 0x240 && off < 0x24A) {
        vramcnt_check();
    }
}

u32 armi_swi(u32 number, u32 *regs)
{
    (void)number;
    (void)regs;
    return 1;
}

/* ---- HLE handlers --------------------------------------------------------------------------------------------- */
static u32 h_os_disable_ints(HleCall *c)
{
    (void)c;
    u32 old = S.vI;
    S.vI = 0x80;
    return old;
}

static u32 h_os_enable_ints(HleCall *c)
{
    (void)c;
    u32 old = S.vI;
    S.vI = 0;
    return old;
}

static u32 h_os_restore_ints(HleCall *c)
{
    u32 old = S.vI;
    S.vI = c->r[0] & 0x80;
    return old;
}

static u32 h_os_halt(HleCall *c)
{
    (void)c;
    idle_until_vblank();
    return 0;
}

static u32 h_os_save_ctx(HleCall *c)
{
    GuestCtx x;
    capture(&x, c, 1);                    /* the saved copy returns 1 when resumed */
    ctx_store(c->r[0], &x, c->lr);
    return 0;
}

static u32 h_os_load_ctx(HleCall *c)
{
    ctx_load(c->r[0], &rt_jump);
    S.vI = rt_jump.vI;
    c->jump = 1;
    return 0;
}

/* The SDK interrupt handler: pick the highest pending interrupt, clear it, run its handler, then rethink threads. */
static u32 h_os_irq_handler(HleCall *c)
{
    u32 flags = S.ie & S.ifl;
    if (!(S.ime & 1) || !flags) {
        rt_jump = S.irq_ctx;                           /* nothing to do: return to the interrupted code */
        S.in_irq = 0;
        S.vI = rt_jump.vI;
        c->jump = 1;
        return 0;
    }
    int bit = 31 - __builtin_clz(flags);
    S.ifl &= ~(1u << bit);
    if (bit == 0)
        S.vbl_in_handler = 1;
    u32 handler = rd32(IRQ_TABLE + 4 * bit);
    GuestCtx *j = &rt_jump;
    for (int i = 0; i < 13; i++)
        j->r[i] = c->r[i];
    j->sp = c->sp - 4;
    *(u32 *)j->sp = c->lr;                              /* the handler epilogue pops it again */
    j->lr = THREAD_SWITCH_ADDR;
    j->pc = handler;
    j->flags = 0;
    j->vI = 0x80;
    c->jump = 1;
    return 0;
}

static void thread_wake_irq_waiters(void)
{
    u32 q = rd32(OSI_IRQQ);
    if (!q)
        return;
    while (q) {
        wr32(q + 0x64, 1);
        wr32(q + 0x78, 0);
        wr32(q + 0x7C, 0);
        u32 nxt = rd32(q + 0x80);
        wr32(q + 0x80, 0);
        q = nxt;
    }
    wr32(OSI_IRQQ, 0);
    wr32(OSI_IRQQ + 4, 0);
    wr16(OSI_THREADINFO, 1);                           /* reschedule flag */
}

/* OS_IrqHandler_ThreadSwitch: the interrupt epilogue; wakes OS_WaitIrq waiters and switches threads. */
static u32 h_thread_switch(HleCall *c)
{
    if (S.vbl_in_handler) {               /* the VBlank handler is done: its uploads are in VRAM */
        S.vbl_in_handler = 0;
        vbl_wake_now();
    }
    thread_wake_irq_waiters();
    c->sp += 4;                                        /* the 'pop {pc}' of OS_IrqHandler */
    if (rd16(OSI_THREADINFO) != 0) {
        wr16(OSI_THREADINFO, 0);
        u32 t = rd32(OSI_THREADINFO + 8);
        while (t && rd16(t + 0x64) != 1)
            t = rd32(t + 0x68);
        u32 cur = rd32(OSI_THREADINFO + 4);
        if (t && t != cur) {
            u32 cb = rd32(OSI_THREADINFO + 0xC);
            if (cb)
                queue_call(cb, cur, t);                /* OS_SetSwitchThreadCallback */
            wr32(OSI_THREADINFO + 4, t);
            ctx_store(cur, &S.irq_ctx, S.irq_ctx.pc);
            ctx_load(t, &S.irq_ctx);
            S.switches++;
        }
    }
    rt_jump = S.irq_ctx;                               /* return from the interrupt */
    S.in_irq = 0;
    S.vI = rt_jump.vI;
    c->jump = 1;
    return 0;
}

static u32 h_irq_return(HleCall *c)
{
    rt_jump = S.irq_ctx;
    S.in_irq = 0;
    S.vI = rt_jump.vI;
    c->jump = 1;
    return 0;
}

static u32 h_dma_set(HleCall *c)
{
    dma_run(c->r[0], c->r[1], c->r[2], c->r[3]);
    return 0;
}

/* A ROM read needs the instruction cache flushed only when it brings code: overlays and ITCM.  Until test20 every
 * read of 1 KB or more flushed the data cache range and invalidated the whole instruction cache (two system calls
 * on the game thread, and the game's hot code refetched afterwards), streaming data included. */
static int is_code(u32 dst, u32 len)
{
    if (len < 0x400)
        return 0;
    u32 end = dst + len;
    if (dst < 0x02000000u && end > 0x01FF8000u)
        return 1;                         /* ITCM */
    return dst < rt_code_hi && end > rt_code_lo;
}

/* ---- overlay functions that must be interpreted ----------------------------------------------------------------
 * A few overlay functions write DS hardware registers inline (mkimg.py OVL_FUNCS: the marker over the hidden
 * player, the radio app's bars, the turf screens).  Run natively, their GX port writes went to plain memory: the
 * marker was never drawn and gxc was left in projection mode with a wrong projection - the scene after it was
 * garbage, and on the console the GPU stopped (test25, under a bridge).  The overlay area is shared by several
 * overlays, so mkimg cannot patch them into the image: it lists them inactive (end = start) with their original
 * first 12 bytes, a checksum of the rest and the entry patch, in a table at RT_OVL_TAB.  After every ROM read that
 * touches one of them, the bytes in memory decide: the function's own code -> patch the entry, shadow the original
 * bytes for the interpreter, mark the entry; anything else (another overlay) -> take it out again. */
#define RT_OVL_TAB (RT_TRAMP_BASE + 0x3000u)
typedef struct OvlFunc {
    u32 idx, ovl, size, crc;          /* index in the interpreted-function table, overlay id, bytes, FNV of bytes 12.. */
    u8 orig[12], patch[12];
} OvlFunc;
static OvlFunc *ovl_f;
static u32 ovl_n;
u32 rt_ovl_stat[2];                   /* entries patched / taken out (statistics) */

static u32 ovl_fnv(const u8 *p, u32 n)
{
    u32 h = 2166136261u;
    for (u32 i = 0; i < n; i++)
        h = (h ^ p[i]) * 16777619u;
    return h;
}

static int same12(const u8 *a, const u8 *b)
{
    for (int i = 0; i < 12; i++)
        if (a[i] != b[i])
            return 0;
    return 1;
}

static void ovl_set(OvlFunc *o, int on)
{
    ArmiFunc *f = &armi_cfg.funcs[o->idx];
    u32 a = f->start, off = a - ARMI_RAM_BASE;
    u32 g0 = off >> 4, g1 = (off + 11) >> 4;
    u8 bit = (u8)(1u << ((off >> 1) & 7));
    if (on) {
        for (u32 g = g0; g <= g1; g++) {
            const u8 *src = (const u8 *)(ARMI_RAM_BASE + (g << 4));
            for (u32 i = 0; i < 16; i++)
                armi_cfg.shadow_mem[(g << 4) + i] = src[i];
            armi_cfg.shadow_flags[g] = 1;
        }
        for (u32 i = 0; i < 12; i++)                      /* the original head, even where the patch already is */
            armi_cfg.shadow_mem[off + i] = o->orig[i];
        for (u32 i = 0; i < 12; i++)
            ((volatile u8 *)a)[i] = o->patch[i];
        f->end = a + o->size;
        armi_cfg.entry_bits[off >> 4] |= bit;
        pal_code_written(a, 12);
        if (rt_ovl_stat[0] + rt_ovl_stat[1] < 40)
            pal_log("overlay function interpreted from now on (overlay, address)", o->ovl, a);
        rt_ovl_stat[0]++;
    } else {
        for (u32 g = g0; g <= g1; g++)
            armi_cfg.shadow_flags[g] = 0;
        armi_cfg.entry_bits[off >> 4] &= (u8)~bit;
        f->end = a;
        if (rt_ovl_stat[0] + rt_ovl_stat[1] < 40)
            pal_log("overlay function replaced by another overlay (overlay, address)", o->ovl, a);
        rt_ovl_stat[1]++;
    }
}

static void ovl_refresh(u32 dst, u32 len)
{
    for (u32 i = 0; i < ovl_n; i++) {
        OvlFunc *o = &ovl_f[i];
        ArmiFunc *f = &armi_cfg.funcs[o->idx];
        u32 a = f->start;
        if (dst >= a + o->size || dst + len <= a)
            continue;
        const u8 *p = (const u8 *)a;
        int head_orig = same12(p, o->orig), head_patch = same12(p, o->patch);
        int ok = (head_orig || head_patch) && ovl_fnv(p + 12, o->size - 12) == o->crc;
        int active = f->end != f->start;
        if (ok && (!active || head_orig))
            ovl_set(o, 1);                                /* loaded (again): the read restored the original head */
        else if (!ok && active)
            ovl_set(o, 0);                                /* another overlay is there now */
    }
}

static u32 h_fs_read_rom(HleCall *c)
{
    u32 dst = c->r[1], src = c->r[2], len = c->r[3];
    pal_rom_read(src, (void *)dst, len);
    if (is_code(dst, len))
        pal_code_written(dst, len);
    ovl_refresh(dst, len);
    return 0;
}

static u32 h_card_read_rom(HleCall *c)
{
    u32 src = c->r[1], dst = c->r[2], len = c->r[3];
    pal_rom_read(src, (void *)dst, len);
    if (is_code(dst, len))
        pal_code_written(dst, len);
    ovl_refresh(dst, len);
    return 0;
}

static u32 h_tp_userinfo(HleCall *c)
{
    s16 *p = (s16 *)c->r[0];
    p[0] = 0;
    p[1] = 0;
    p[2] = 0x1000;
    p[3] = 0x1000;
    return 1;
}

static u32 h_tp_raw(HleCall *c)
{
    u32 x = 0, y = 0;
    int down = pal_touch(&x, &y);
    u16 *p = (u16 *)c->r[0];
    p[0] = (u16)x;
    p[1] = (u16)y;
    ((u8 *)p)[4] = down ? 1 : 0;
    ((u8 *)p)[5] = 0;
    p[3] = 0;
    return 0;
}

static u32 h_tp_cal(HleCall *c)
{
    u16 *disp = (u16 *)c->r[0];
    const u16 *raw = (const u16 *)c->r[1];
    u16 x = raw[0], y = raw[1];
    u8 touch = ((const u8 *)raw)[4], validity = ((const u8 *)raw)[5];
    disp[0] = x;
    disp[1] = y;
    disp[2] = touch;
    disp[3] = validity;
    return 0;
}

static u32 h_rtc_date(HleCall *c)
{
    u32 *d = (u32 *)c->r[0];
    for (int i = 0; i < 4; i++)
        d[i] = pal_rtc(i);
    return 0;
}

static u32 h_rtc_time(HleCall *c)
{
    u32 *t = (u32 *)c->r[0];
    for (int i = 0; i < 3; i++)
        t[i] = pal_rtc(4 + i);
    return 0;
}

static u32 h_rtc_datetime(HleCall *c)
{
    u32 *d = (u32 *)c->r[0], *t = (u32 *)c->r[1];
    for (int i = 0; i < 4; i++)
        d[i] = pal_rtc(i);
    for (int i = 0; i < 3; i++)
        t[i] = pal_rtc(4 + i);
    return 0;
}

static u32 bk_size(u32 t) { return 1u << ((t >> 8) & 0xFF); }

static u32 h_card_ident(HleCall *c)
{
    S.backup_type = c->r[0];
    return 1;
}

static u32 h_card_type(HleCall *c)
{
    (void)c;
    return S.backup_type;
}

static u32 h_card_total(HleCall *c)
{
    (void)c;
    return bk_size(S.backup_type);
}

static u32 h_card_sector(HleCall *c)
{
    (void)c;
    return (S.backup_type & 0xFF) == 2 ? 0x10000 : 0x100;
}

/* test47 (console test44: the save icon spun for minutes, then "Save data corrupt"): every save access of the game
 * goes to the log as bursts (frame, number of calls, bytes, range, request types, async / callback) and any request
 * type other than read (6) / write (7) / program (8) at once - those are answered "done" without doing anything. */
static struct { u32 first, last, n, bytes, lo, hi, types, async, cb, logged; } bk;
static void bk_flush(void)
{
    if (!bk.n)
        return;
    if (bk.logged++ < 600) {
        pal_log("save: burst (first frame, last frame)", bk.first, bk.last);
        pal_log("save:  calls, bytes", bk.n, bk.bytes);
        pal_log("save:  offsets from, to", bk.lo, bk.hi);
        pal_log("save:  request types (bit mask), async calls << 16 | with callback", bk.types,
                bk.async << 16 | (bk.cb & 0xFFFF));
    }
    bk.n = bk.bytes = bk.types = bk.async = bk.cb = 0;
}
static void bk_note(u32 type, u32 off, u32 len, u32 async, u32 cb)
{
    if (bk.n && S.frame - bk.last > 30)
        bk_flush();
    if (!bk.n) {
        bk.first = S.frame;
        bk.lo = off;
        bk.hi = off + len;
    }
    bk.n++;
    bk.last = S.frame;
    bk.bytes += len;
    if (off < bk.lo) bk.lo = off;
    if (off + len > bk.hi) bk.hi = off + len;
    bk.types |= type < 32 ? 1u << type : 0x80000000u;
    bk.async += async != 0;
    bk.cb += cb != 0;
    if (type != 6 && type != 7 && type != 8 && bk.logged++ < 600)
        pal_log("save: OTHER request (type, offset)", type, off);
}

static u32 h_card_stream(HleCall *c)
{
    u32 a0 = c->r[0], a1 = c->r[1], len = c->r[2], cb = c->r[3];
    const u32 *sp = (const u32 *)c->sp;
    u32 arg = sp[0], is_async = sp[1], req_type = sp[2];
    u32 off = req_type == 6 ? a0 : a1;
    bk_note(req_type, off, len, is_async, cb);
    /* test48: every write and every async request on its own (the bursts above hide the order) */
    if ((req_type != 6 || is_async) && sv_lines < 400) {
        sv_lines += 2;
        pal_log("save: call (frame, type | async << 8 | callback << 9 | job << 16)", S.frame,
                req_type | (is_async ? 0x100 : 0) | (cb ? 0x200 : 0) | rd32(SAVE_MGR + 4) << 16);
        pal_log("save:  offset, length", off, len);
    }
    /* a DS would block a sync request in CARD_LockBackup until the async one is done (CONST here): data stays in
     * program order, but the async job's read-back sum could miss a sync write (review of test48) */
    if (!is_async && card_ndone && sv_warn++ < 40)
        pal_log("save: sync card request while an async one is pending (type, offset)", req_type, off);
    if (req_type == 6)                                  /* read: (backup offset, RAM dst) */
        pal_save_read(a0, (void *)a1, len);
    else if (req_type == 7 || req_type == 8)            /* write/program: (RAM src, backup offset) */
        pal_save_write(a1, (const void *)a0, len);
    if (is_async && cb) {                               /* test48: delivered later by irq_try (see card_done) */
        if (card_ndone && sv_warn++ < 40)
            pal_log("save: async card request while another one is pending (pending, new callback)",
                    card_done[0].fn, cb);
        if (card_ndone < CARD_DONE_MAX) {
            card_done[card_ndone].fn = cb;
            card_done[card_ndone].arg = arg;
            card_done[card_ndone].frame = S.frame;
            card_done[card_ndone].thread = rd32(OSI_THREADINFO + 4);
            card_done[card_ndone].seq = rt_dbg_pos;
            card_ndone++;
        } else {
            pal_log("save: async completion queue full, callback LOST (callback, argument)", cb, arg);
        }
    }
    return 1;
}

/* test48, main.c when the game has stopped (HOME / Exit game / a fatal stop): the save burst still open (in test47
 * the manual save was in it and never reached the log) and a save job that was still running */
void rt_save_log_flush(void)
{
    bk_flush();
    u32 j = rd32(SAVE_MGR + 4);
    if (j)
        pal_log("save: program stopped while the game's save job was running (job state, start frame)", j, job_start);
    if (card_ndone)
        pal_log("save: program stopped with async completions pending (count, oldest request frame)", (u32)card_ndone,
                card_done[0].frame);
}

static u32 h_snd_finished(HleCall *c)
{
    (void)c;
    return rd32(SND_MGR + 4) + rd32(SND_MGR + 0x1C);   /* processed + still in flight: pretend the ARM7 is done */
}

/* OS_GetTick: the SDK counts timer 0 with the 1/64 prescaler of the 33.514 MHz bus clock (TM0CNT_H = 0x00C1 in
 * the real game, checked in melonDS), i.e. one tick = 128 ARM9 cycles = 523 656 ticks per second.  Until console
 * test9 this returned cycles / 2: the game's clock ran 64 times too fast, so everything it times with it (the
 * camera paths and credits of the intro, script waits) was over at once - the ambush cars never arrived and the
 * camera left the car behind.
 * The clock is derived from the DS frames that were delivered, not from real time: when the port is slower than
 * a DS, the game's clock slows down with its frames (as on a DS emulator), so the two can never disagree. */
/* Inside a frame the clock runs at 1/RT_SUBFRAME_SLOWDOWN of real time (and jumps to the exact value at the next
 * frame).  The game gives its loaders time budgets measured with this clock (cRenderWorld::ProcessLoading: 785
 * ticks = 1.5 ms per frame, cResourceManager::Process likewise).  On the DS a budget buys a certain amount of
 * work; here most code is much faster but everything that touches hardware is interpreted and slower than on
 * the DS, so in 1.5 ms of real time a sector load got through one step: after a camera cut the map of the new
 * district arrived up to 19 seconds late (emulator rig after console test10).  The 3DS has the CPU time to
 * spare, so a budget is allowed to last longer in real time. */
#define RT_SUBFRAME_SLOWDOWN 6
static u64 game_cycles(void)
{
    u64 into = (pal_ticks() - vblank_time) / RT_SUBFRAME_SLOWDOWN;
    if (into >= ARM9_CYCLES_PER_FRAME)
        into = ARM9_CYCLES_PER_FRAME - 1;
    return (u64)S.frame * ARM9_CYCLES_PER_FRAME + into;
}

static u32 h_get_tick(HleCall *c)
{
    u64 t = game_cycles() / 128;
    c->r[1] = (u32)(t >> 32);
    return (u32)t;
}

static u32 h_get_tick_lo(HleCall *c)
{
    (void)c;
    return (u32)(game_cycles() / 128);
}

/* IC_InvalidateRange / IC_InvalidateAll.  The game has self-modifying code: every frame cBaseCam::Set() rewrites
 * the register fields of six instructions in CanSeeBox (ITCM) so that the box corner nearest to each frustum
 * plane is tested, and calls IC_InvalidateRange for them - BEFORE the writes (on the DS the ITCM is not cached,
 * the call is a formality).  As a constant-return patch this left the old instructions in the ARM11's
 * instruction cache: with some cameras every piece of the map failed the visibility test and only cars and
 * props were drawn (console test10 / emulator rig).
 * The range is looked at at the next SDK or interpreter entry, i.e. after the writes that follow the call, and
 * the cache is invalidated only if the bytes really changed since last time (the signs of the plane normals
 * change rarely; invalidating means the whole cache on all cores, see pal_code_written in rt_3ds.c).  Large
 * ranges are the SDK's own calls around ROM reads; the read handlers flush after the data has arrived. */
#define CODE_WATCH_MAX 256
static u32 code_pending_addr, code_pending_len;
static u32 code_watch_addr, code_watch_len;
static u8 code_watch_copy[CODE_WATCH_MAX];

static void code_pending_check(void)
{
    u32 a = code_pending_addr, n = code_pending_len;
    code_pending_len = 0;
    const u8 *p = (const u8 *)a;
    int changed = a != code_watch_addr || n != code_watch_len;
    for (u32 i = 0; i < n && !changed; i++)
        changed = p[i] != code_watch_copy[i];
    if (!changed)
        return;
    code_watch_addr = a;
    code_watch_len = n;
    for (u32 i = 0; i < n; i++)
        code_watch_copy[i] = p[i];
    pal_code_written(a, n);
}

static u32 h_ic_invalidate_range(HleCall *c)
{
    u32 addr = c->r[0], len = c->r[1];
    if (len && len <= CODE_WATCH_MAX && addr >= ARMI_RAM_BASE && addr + len <= ARMI_RAM_BASE + ARMI_RAM_SIZE) {
        code_pending_addr = addr;
        code_pending_len = len;
    }
    return 0;
}

static u32 h_ic_invalidate_all(HleCall *c)
{
    (void)c;
    pal_code_written(ARMI_RAM_BASE, ARMI_RAM_SIZE);
    return 0;
}

static u32 h_wait_by_loop(HleCall *c)
{
    (void)c;
    return 0;
}

/* ---- extra radio stations ---------------------------------------------------------------------------------------
 * cAudioManager::RadioForward() / RadioBackward() (Thumb, 0x020120A0 / 0x020120C4; the only callers are the "+" and
 * "-" radio buttons of the in-car HUD, overlay 152) are
 *     push {r4, lr}; mov r4, r0; r0 = this + 0x29D8 (the cWavStream); bl cWavStream::StationForward / StationBack
 *     this[0x2C67] = (s8)this[0x29F8]      (the new station index, picked up by the car next frame); pop {r4, pc}
 * The entry patch replaces exactly the first line (12 bytes).  The handler asks the platform whether the press
 * only moves among its extra stations (the port plays them in place of station index 4, see music.c):
 *   no  -> the first line is done here (the two words on the guest stack, r4, r0) and the game continues in
 *          StationForward / StationBack with the return address behind the patch: what happens is exactly what
 *          the unpatched function does;
 *   yes -> the game's index does not change; only the "retuning" timer is set as StationForward sets it
 *          (cWavStream +0x64 = now + 3000 ms: DoRadio plays the static noise until then).
 * Nothing else in game memory is written. */
#define AUDIO_MGR        0x021818E4u
#define MGR_WAVSTREAM    0x29D8u          /* cWavStream inside cAudioManager */
#define WAV_RADIO_ON     0x1Eu            /* u8: the radio is enabled */
#define WAV_STATION      0x20u            /* s8: station index 0..5 */
#define WAV_RETUNE_END   0x64u            /* u64, ms */
#define WAV_IN_VEHICLE   0x80u            /* u32: the player is in a vehicle (set every frame by cSoundEvents) */
#define PLAYER_INDEX     0x027E06F4u
#define PLAYER_TABLE     0x027E06F8u
#define PLAYER_VEHICLE   0x19Cu           /* -> weak reference -> cVehicle */
#define VEH_STATION      0x417u           /* u8: the car's station index, 6 = no radio */

/* an object of the game: in the main RAM or in the DTCM (on foot the player's vehicle reference is the game's
 * static "null" reference at 0x027E0080), with room for the fields read here */
static int game_ptr(u32 a)
{
    return !(a & 3) && ((a >= 0x02000000u && a < 0x02400000u - 0x800u) || (a >= 0x027E0000u && a < 0x027E4000u - 0x800u));
}

/* the car the player sits in, the way the HUD finds it (CarHasGotARadio of Gui::cInCarShortcuts); 0 = none */
static u32 player_vehicle(void)
{
    u32 i = rd32(PLAYER_INDEX);
    if (i >= 8)
        return 0;
    u32 pl = rd32(PLAYER_TABLE + 4 * i);
    if (!game_ptr(pl))
        return 0;
    u32 ref = rd32(pl + PLAYER_VEHICLE);
    if (!game_ptr(ref))
        return 0;
    u32 veh = rd32(ref);
    return game_ptr(veh) ? veh : 0;
}

static u32 radio_step(HleCall *c, int dir)
{
    u32 mgr = c->r[0], wav = mgr + MGR_WAVSTREAM;
    if (mgr == AUDIO_MGR) {
        /* the platform is asked only under the conditions under which the game's function changes the station
         * at all (in a vehicle, radio enabled) and when the car has a radio; otherwise it is only told (car 0) */
        u32 veh = player_vehicle();
        u32 index = (u32)(int)*(volatile s8 *)(wav + WAV_STATION);
        if (!rd32(wav + WAV_IN_VEHICLE) || !*(volatile u8 *)(wav + WAV_RADIO_ON) || index > 5 ||
            (veh && *(volatile u8 *)(veh + VEH_STATION) >= 6) || !veh) {
            pal_log("radio button without a car radio in use (in-vehicle flag, vehicle)", rd32(wav + WAV_IN_VEHICLE), veh);
            veh = 0;
        }
        if (pal_radio_step(dir, index, veh) && veh) {
            u64 ms = ((game_cycles() / 128) << 6) / 0x82EAu + 3000;       /* as the game computes "now" in ms */
            wr32(wav + WAV_RETUNE_END, (u32)ms);
            wr32(wav + WAV_RETUNE_END + 4, (u32)(ms >> 32));
            return mgr;
        }
    }
    GuestCtx *j = &rt_jump;
    for (int i = 0; i < 12; i++)
        j->r[i] = c->r[i];                    /* before the stack words below: c->r[] lies right under c->sp */
    j->r[12] = 0;
    u32 r4 = c->r[4], lr = c->lr;
    j->sp = c->sp - 8;                        /* push {r4, lr} */
    ((u32 *)j->sp)[0] = r4;
    ((u32 *)j->sp)[1] = lr;
    j->r[4] = mgr;
    j->r[0] = wav;
    j->lr = (dir > 0 ? 0x020120ACu : 0x020120D0u) | 1;      /* behind the patched 12 bytes */
    j->pc = (dir > 0 ? 0x020161C4u : 0x02016278u) | 1;      /* cWavStream::StationForward / StationBack */
    j->flags = 0;
    j->vI = S.vI;
    c->jump = 1;
    return 0;
}

static u32 h_radio_forward(HleCall *c) { return radio_step(c, 1); }
static u32 h_radio_backward(HleCall *c) { return radio_step(c, -1); }

/* ---- camera turned with the C-stick (test30) -----------------------------------------------------------------
 * The game's follow cameras (cFollowPedCam::Update, cFollowCarCam2::Update, cFollowBoatCam::Update) steer their
 * yaw (+0xE4) towards "behind the player" every frame, so an offset kept in the camera's own state would be
 * fought back within a second.  The turn is therefore only applied to what is SHOWN:
 *  - cCamera::Set() (Thumb, 0x020C3264, 12 bytes: push {r3, lr}; r0 = [r0]; blx vtable[0x34]; pop {r3, pc}; called
 *    from cGame::Render) is replaced: if the platform asks for a turn and the active camera is the current
 *    player's follow camera, its axis rows (+0x90: right, up, forward; 1.0 = 0x1000) and position (+0xB4,
 *    20.12) are saved and turned by theta about the vertical (Z) axis through the followed entity
 *    ([[cam+0x11C]]+0x30); then the game continues in the camera's own Set (cBaseCam::Set 0x020C2A20, vtable
 *    +0x34) as if called from cCamera::Set.  cBaseCam::Set builds the view matrix (+0x60), the visibility
 *    planes (+0xC8 and the CanSeeBox code it rewrites) from exactly these two fields, so the picture and the
 *    game's visibility tests of this frame (CanSee reads +0x90 / +0xB4 directly) agree with each other.
 *  - cPlayer::UpdateCamera (Thumb, 0x0203570C: push {r4, lr}; r4 = r0; r0 = r4 + [0x02035720]
 *    (0xDE8, the cCamera); bl cCamera::Update; ...) is the only way into cCamera::Update (cGame::Process,
 *    ProcessTimeFreeze, cPlayer::Act, FastForwardUpdate): the saved fields are put back first, so the camera
 *    logic, the player controls and the radar never see the turn.  The first 12 bytes are replaced; the
 *    handler does them (as radio_step does) and continues at the "bl cCamera::Update".
 * The saved fields are restored only if the camera still holds exactly what was written here: a script that
 * placed the camera in between (CameraImpl::Place, cutscene start) keeps its values.
 * Nothing else is written; with the turn off (the default, port_set.cstick_cam) both handlers only do what the
 * replaced instructions do. */
#define UPDCAM_CONT      0x02035714u       /* cPlayer::UpdateCamera: the "bl cCamera::Update" */
#define UPDCAM_LIT       0x02035720u       /* its literal: offset of the cCamera in cPlayer (0xDE8) */
#define PLAYER_CUTSCENE  0xECBu            /* u8 in cPlayer: CameraImpl::IsCutsceneRunning */
#define CAM_AXES         0x90u             /* 3 rows x 3 s32 */
#define CAM_POS          0xB4u             /* 3 s32 */
#define CAM_TARGET       0x11Cu            /* -> reference -> the followed entity, position at +0x30 */
static const u32 cam_follow_vt[3] = { 0x02162C28u, 0x02162980u, 0x02162BE4u };  /* ped, car (2), boat */
static struct {
    u32 cam;                               /* 0 = nothing saved */
    u32 ccam;                              /* the cCamera that held cam when it was turned */
    s32 orig[12], put[12];                 /* +0x90..+0xBF: the game's values, ours */
    u32 n_set, n_restore, n_kept;
} camt;

static int cam_restore(u32 cam)
{
    if (!camt.cam || camt.cam != cam)
        return 0;
    if (!game_ptr(camt.ccam) || rd32(camt.ccam) != cam) {   /* switched away (and maybe deleted): not ours to write */
        camt.cam = 0;
        return 0;
    }
    volatile s32 *f = (volatile s32 *)(cam + CAM_AXES);
    int same = 1;
    for (int i = 0; i < 12; i++)
        same &= f[i] == camt.put[i];
    if (same) {
        for (int i = 0; i < 12; i++)
            f[i] = camt.orig[i];
        camt.n_restore++;
    } else if (camt.n_kept++ < 8) {
        pal_log("camera turn: the game moved the camera in between, its values kept (camera, sets)", cam, camt.n_set);
    }
    camt.cam = 0;
    return same;
}

static s32 rot_fx(s64 a, s64 b, s32 c16, s32 s16, int second)
{
    s64 v = second ? a * s16 + b * c16 : a * c16 - b * s16;
    return (s32)((v + 0x8000) >> 16);
}

static void cam_turn(u32 ccam)
{
    u32 cam = rd32(ccam);
    if (camt.cam)                                         /* Set twice without an update in between (pause) */
        cam_restore(camt.cam);
    s32 c16, s16;
    if (!game_ptr(cam) || !pal_cam_turn(&c16, &s16))
        return;
    u32 vt = rd32(cam), i = rd32(PLAYER_INDEX);
    if (vt != cam_follow_vt[0] && vt != cam_follow_vt[1] && vt != cam_follow_vt[2])
        return;
    if (vt == cam_follow_vt[0] && pal_cam_mode() > 0)
        return;                                           /* on foot the game's own yaw is turned (test32, cam_drive) */
    if (i >= 8)
        return;
    u32 pl = rd32(PLAYER_TABLE + 4 * i);
    if (!game_ptr(pl) || ccam != pl + rd32(UPDCAM_LIT) || *(volatile u8 *)(pl + PLAYER_CUTSCENE))
        return;                                           /* not the current player's camera / a cutscene runs */
    u32 ref = rd32(cam + CAM_TARGET);
    if (!game_ptr(ref) || !game_ptr(rd32(ref)))
        return;
    volatile s32 *t = (volatile s32 *)(rd32(ref) + 0x30);
    volatile s32 *f = (volatile s32 *)(cam + CAM_AXES);
    s32 tx = t[0], ty = t[1];
    for (int k = 0; k < 12; k++)
        camt.orig[k] = f[k];
    /* "stick right" turns the view to the right.  With the view direction d on the ground, (Z x d) . right is
     * negative by construction, so the sine always changes sign here.  (Until the test30 review it was worked out
     * from target - camera, which is 0 when the game puts the camera straight above the player: the turn then went
     * the other way.) */
    s16 = -s16;
    for (int r = 0; r < 3; r++) {
        s32 x = camt.orig[3 * r], y = camt.orig[3 * r + 1];
        camt.put[3 * r] = rot_fx(x, y, c16, s16, 0);
        camt.put[3 * r + 1] = rot_fx(x, y, c16, s16, 1);
        camt.put[3 * r + 2] = camt.orig[3 * r + 2];
    }
    s64 px = (s64)camt.orig[9] - tx, py = (s64)camt.orig[10] - ty;
    camt.put[9] = tx + rot_fx(px, py, c16, s16, 0);
    camt.put[10] = ty + rot_fx(px, py, c16, s16, 1);
    camt.put[11] = camt.orig[11];
    for (int k = 0; k < 12; k++)
        f[k] = camt.put[k];
    camt.cam = cam;
    camt.ccam = ccam;
    if (camt.n_set++ % 1200 == 0) {                      /* the fields, for checking the layout in the log */
        pal_log("camera turn: picture n, DS frame", camt.n_set, S.frame);
        pal_log("camera turn:  camera vtable, followed entity", vt, rd32(ref));
        pal_log("camera turn:  right x, y (game)", (u32)camt.orig[0], (u32)camt.orig[1]);
        pal_log("camera turn:  up z, forward z (game)", (u32)camt.orig[5], (u32)camt.orig[8]);
        pal_log("camera turn:  position x, y (game)", (u32)camt.orig[9], (u32)camt.orig[10]);
        pal_log("camera turn:  position x, y (shown)", (u32)camt.put[9], (u32)camt.put[10]);
        pal_log("camera turn:  target x, y", (u32)tx, (u32)ty);
        pal_log("camera turn:  restored so far, kept", camt.n_restore, camt.n_kept);
    }
}

static u32 h_cam_set(HleCall *c)
{
    u32 ccam = c->r[0];
    cam_turn(ccam);
    GuestCtx *j = &rt_jump;                               /* tail call of the camera's Set (same sp, same lr) */
    for (int i = 0; i < 12; i++)
        j->r[i] = c->r[i];
    j->r[12] = 0;
    u32 cam = rd32(ccam);
    j->r[0] = cam;
    j->sp = c->sp;
    j->lr = c->lr;
    j->pc = rd32(rd32(cam) + 0x34);
    j->flags = 0;
    j->vI = S.vI;
    c->jump = 1;
    return 0;
}

/* ---- on foot the C-stick turns the game's own camera (test32) -----------------------------------------------------
 * Console test31, "lock": after a turn the view crept left and right and seemed to circle round a point, and the
 * turned view looked through houses.  Both came from turning only the picture: cFollowPedCam steers its yaw (+0xE4)
 * towards the way the player faces (ProcessFacingWander -> TryToFaceAngle), walking added the view's turn on top
 * of that yaw, so "up" walked a little to the side of the yaw, the yaw followed, the walk with it: a circle.  And
 * the game's guard against walls (the sphere test of cFollowPedCam::Update from the old to the new position, the
 * look at the target from the default place) only knows the camera it placed, not the turned picture.
 * So on foot the yaw itself is turned now (cam_drive, run by h_upd_camera before cCamera::Update):
 *  - while the platform's turn (pal_cam_yaw16) is not 0 the ped camera's yaw is held at base + turn, base = the
 *    yaw when the turn began, and TryToFaceAngle (h_face_angle) leaves it there; the game places the camera from
 *    that yaw (eased, as always) and keeps it out of walls itself;
 *  - L (the yoke's "camera behind the player", +0x60), the camera's own swing (+0x120), a cutscene, another camera,
 *    or the game writing the yaw itself end it at once and drop the platform's turn (pal_cam_reset): the game's own
 *    move is what is seen, as without the C-stick;
 *  - "peek": the turn eases back to 0 when the stick is let go, then the game goes on from base;
 *  - "lock": the turn stays; walking (h_walk_heading) takes the yaw of the moment a direction is pressed and keeps
 *    it while that direction is held (the user's rule, console test30b), a new press takes the yaw as it is then;
 *    with peek the walking keeps base, as if the view had not turned.
 *  - "lock+sync" (test33): walking goes by the yaw as it is (the game's own rule), and once the stick is let go
 *    and the turn has come to rest (pal_cam_release) the drive ends without a reset: the game's camera keeps that
 *    yaw and follows the player from there (TryToFaceAngle: standing it stays, walking it comes round behind him).
 *  - aiming (test33, yoke +0x59 set by HandleStrafe): the drive ends and the game swings to the target as on the
 *    DS; the C-stick picks targets meanwhile (h_aim_join).
 * In a car or a boat the picture turns as in test31 (cam_turn); nocamdrive.txt brings that back on foot too. */
#define CAM_YAW          0xE4u             /* s16 */
#define CAM_SWING        0x120u            /* u8: swinging behind the player (L, SetCameraBehindTarget) */
#define YOKE_CAM_BEHIND  0x60u             /* u8 in sVirtYoke: L, the camera behind the player */
#define YOKE_AIM         0x59u             /* u8 in sVirtYoke: cPlayerOnFoot's targeting state (HandleStrafe), 0 = not aiming */
static struct {
    u32 cam;                               /* 0 = the game's yaw is its own */
    s16 base, yaw;
    int mode;                              /* 1 peek, 2 lock, 3 lock+sync */
    u32 n_on, n_off;
} drv;
static u32 cam_vt_last;

static void drive_off(const char *why, int reset)       /* why: "camera drive: ..." (logged with frame, yaw) */
{
    if (drv.cam && drv.n_off++ < 64)
        pal_log(why, S.frame, (u32)(u16)drv.yaw);
    drv.cam = 0;
    if (reset)
        pal_cam_reset(why);
}

static void cam_drive(u32 pl, u32 yoke)
{
    int mode = pal_cam_mode();
    u32 cam = game_ptr(pl) ? rd32(pl + rd32(UPDCAM_LIT)) : 0;
    u32 vt = game_ptr(cam) ? rd32(cam) : 0;
    if (vt != cam_vt_last) {                              /* another camera: no turn carries over */
        if (cam_vt_last && pal_cam_yaw16())
            pal_cam_reset("another camera");
        cam_vt_last = vt;
    }
    if (drv.cam && drv.cam != cam) {
        drive_off("camera drive: another ped camera", 1);
    }
    u32 i = rd32(PLAYER_INDEX);
    /* the yoke is a local of the caller (cGame::Process: sp + 0x14), on the DS stack at the top of the DTCM, which
     * game_ptr leaves out: any word of the DS memory will do (01FF8000..02800000, the port maps all of it) */
    int yoke_ok = !(yoke & 3) && yoke >= 0x01FF8000u && yoke < 0x02800000u - 0x100u;
    if (mode <= 0 || vt != cam_follow_vt[0] || i >= 8 || rd32(PLAYER_TABLE + 4 * i) != pl ||
        *(volatile u8 *)(pl + PLAYER_CUTSCENE) || !yoke_ok) {
        static u32 why_was, n_why;
        u32 why = (mode <= 0) | (vt != cam_follow_vt[0]) << 1 | (i >= 8 || rd32(PLAYER_TABLE + 4 * i) != pl) << 2 |
                  !yoke_ok << 3;
        if (mode > 0 && why != why_was && n_why++ < 32)
            pal_log("camera drive: not now (frame, why: 2 camera 4 player 8 yoke; yoke)", S.frame, why | yoke << 4);
        why_was = why;
        if (drv.cam)
            drive_off(mode <= 0 ? "camera drive: C-stick camera off" : "camera drive: not the player's ped camera",
                      mode > 0);
        return;
    }
    if (*(volatile u8 *)(yoke + YOKE_AIM)) {          /* test33: aiming - the game swings the camera to the target */
        if (drv.cam)
            drive_off("camera drive: aiming", 1);
        else if (pal_cam_yaw16())
            pal_cam_reset("aiming");
        return;
    }
    s16 cur = (s16)rd16(cam + CAM_YAW);
    if (drv.cam && cur != drv.yaw) {
        drive_off("camera drive: the game turned the camera itself", 1);
        return;
    }
    if (*(volatile u8 *)(yoke + YOKE_CAM_BEHIND) || *(volatile u8 *)(cam + CAM_SWING)) {
        if (drv.cam)
            drive_off("camera drive: L, behind the player", 1);
        else if (pal_cam_yaw16())
            pal_cam_reset("L, behind the player");
        return;
    }
    s32 t = pal_cam_yaw16();
    if (t == 0) {
        if (drv.cam)
            drive_off("camera drive: turned back", 0);
        return;
    }
    if (!drv.cam) {
        drv.cam = cam;
        drv.base = cur;
        if (drv.n_on++ < 64)
            pal_log("camera drive: on (frame, base yaw)", S.frame, (u32)(u16)cur);
    }
    drv.mode = mode;
    drv.yaw = (s16)(drv.base + t);
    wr16(cam + CAM_YAW, (u16)drv.yaw);
    if (mode == 3 && pal_cam_release())               /* lock+sync: let go - the game's camera goes on from here */
        drive_off("camera drive: let go (lock+sync)", 0);
}

/* cFollowPedCam::TryToFaceAngle (Thumb, 0x020C6CB0; only caller
 * ProcessFacingWander): steers the yaw.  While cam_drive holds the yaw of this camera it stays as it is; else the
 * first 12 bytes (push {r4-r7, lr}; sub sp, #0x2c; r5 = r0; r0 = [0x020C6ED0]; r7 = r2; r6 = r1) are done here
 * and the game goes on at 0x020C6CBC. */
static u32 h_face_angle(HleCall *c)
{
    if (drv.cam && c->r[0] == drv.cam) {
        wr16(drv.cam + CAM_YAW, (u16)drv.yaw);
        return 0;
    }
    GuestCtx *j = &rt_jump;
    for (int i = 0; i < 12; i++)
        j->r[i] = c->r[i];                    /* before the stack words below: c->r[] lies right under c->sp */
    j->r[12] = 0;
    u32 r0 = c->r[0], r1 = c->r[1], r2 = c->r[2], r4 = c->r[4], r5 = c->r[5], r6 = c->r[6], r7 = c->r[7], lr = c->lr;
    u32 sp = c->sp - 20;                      /* push {r4, r5, r6, r7, lr} */
    ((u32 *)sp)[0] = r4;
    ((u32 *)sp)[1] = r5;
    ((u32 *)sp)[2] = r6;
    ((u32 *)sp)[3] = r7;
    ((u32 *)sp)[4] = lr;
    j->sp = sp - 0x2C;
    j->r[5] = r0;
    j->r[0] = rd32(0x020C6ED0u);
    j->r[7] = r2;
    j->r[6] = r1;
    j->lr = lr;
    j->pc = 0x020C6CBCu | 1;
    j->flags = 0;                             /* 0x020C6CBC adds / 0x020C6CBE cmp set them again */
    j->vI = S.vI;
    c->jump = 1;
    return 0;
}

/* ---- walking: which yaw "up" means (test31, cam_drive since test32) ------------------------------------------
 * cPlayerOnFoot::HandleStrafe (Thumb, 0x0207583C) takes the pad's angle (cControlWrapper::GetWalkAngle) and adds
 * the camera's yaw (+0xE4), stores it in the yoke (+0x1C, "wants to move" +0x99); cPed::UpdateSpeed turns the
 * ped towards it.  Hooked: 0x02075E64..0x02075E6F (lsls r0,#16; ldr r2,[r6,r1] (r1 = 0xDE8: the cCamera in
 * cPlayer, word 0 = the cBaseCam); movs r1,#0xE4; ldrsh r1,[r2,r1]; asrs r0,#16; adds r0,r0,r1), continued at
 * 0x02075E70 with r0, r1, r2 as they would be.  Without cam_drive the game's yaw is used as always.  A "new press"
 * is a pass after a few frames without one (no direction held: the game branches away before it).  Not covered:
 * the second store at 0x02075EB6 (the player standing on a moving entity). */
static s16 walk_base;                      /* lock: the yaw latched for the held direction */
static int walk_latched;
static u32 walk_seen;                      /* DS frame of the last pass, +1 */
static u32 h_walk_heading(HleCall *c)
{
    u32 cam = rd32(c->r[6] + c->r[1]);
    s32 yaw = (s16)rd16(cam + CAM_YAW), base = yaw;
    int press = !walk_seen || S.frame - (walk_seen - 1) > 3;
    walk_seen = S.frame + 1;
    if (drv.cam && drv.cam == cam && drv.mode == 2) {
        if (press)
            walk_base = drv.yaw;                    /* a new press: the view as it is now */
        else if (!walk_latched)
            walk_base = drv.base;                   /* held since before the turn: the yaw it was walking by */
        walk_latched = 1;
        base = walk_base;
    } else {
        walk_latched = 0;
        if (drv.cam && drv.cam == cam && drv.mode == 1)
            base = drv.base;                        /* peek: walking as if the view had not turned */
        /* lock+sync (3): the yaw as it is now, the game's own rule */
    }
    s32 a = (s16)c->r[0] + base;
    GuestCtx *j = &rt_jump;
    for (int i = 0; i < 12; i++)
        j->r[i] = c->r[i];
    j->r[12] = 0;
    j->r[0] = (u32)a;
    j->r[1] = (u32)yaw;
    j->r[2] = cam;
    j->sp = c->sp;
    j->lr = c->lr;
    j->pc = 0x02075E70u | 1;
    j->flags = 0;                          /* 0x02075E70 lsls sets them again */
    j->vI = S.vI;
    c->jump = 1;
    return 0;
}

/* ---- walking in any direction (test32) -------------------------------------------------------------------------
 * cControlWrapper::GetWalkAngle() const (Thumb, 0x020C8CD8, 16 bytes) = cPad::PadAngle(false) of the pad at
 * [this+0x54]+4: its D-pad nibble ((halfword +4 >> 4) & 15) indexes a table of 16 words at [0x02003728]
 * (-1 = no direction, else the 16-bit angle: 0 up, 0x4000 right, clockwise).  Replaced: the same, and for the one
 * caller that walks (HandleStrafe, return 0x020758F8) the circle pad's own angle when the platform has one
 * (pal_walk_analog16: port_set.walk360, pushed beyond the dead zone, the D-pad itself not pressed).  The sniper
 * and getting into a car keep the 8 ways. */
static u32 walk_analog_n;
static u32 h_walk_angle(HleCall *c)
{
    u32 pad = rd32(c->r[0] + 0x54) + 4;
    u32 idx = (rd16(pad + 4) >> 4) & 15u;
    u32 a = rd32(rd32(0x02003728u) + 4 * idx);
    s32 a16;
    if ((c->lr & ~1u) == 0x020758F8u && pal_walk_analog16(&a16)) {
        if (walk_analog_n++ % 3600 == 0)
            pal_log("walk 360: circle pad angle, D-pad angle", (u32)a16, a);
        a = (u32)a16;
    }
    return a;
}

/* cCamera::SwitchToCam (Thumb, 0x020C3320) hands the camera's state
 * to the next one (cBaseCam::TweenFrom copies the position) and deletes it.  It is called between cGame::Render
 * and the next cPlayer::UpdateCamera (getting into or out of a car, cover, time freeze, the sniper, scripts): the
 * turned values were copied into the new camera and the restore then wrote into the deleted one (review of
 * test30).  So the turn is taken back first.  The first 12 bytes (push {r4, r5, r6, lr}; r5 = r0; r4 = r2;
 * cmp r1, #0; beq 0x020C3348; r0 = [0x020C3378]) are done here. */
static u32 h_switch_cam(HleCall *c)
{
    u32 ccam = c->r[0];
    if (camt.cam && game_ptr(ccam) && rd32(ccam) == camt.cam)
        cam_restore(camt.cam);
    if (drv.cam && game_ptr(ccam) && rd32(ccam) == drv.cam)
        drive_off("camera drive: SwitchToCam", 1);   /* the camera is handed over and deleted */
    GuestCtx *j = &rt_jump;
    for (int i = 0; i < 12; i++)
        j->r[i] = c->r[i];                    /* before the stack words below: c->r[] lies right under c->sp */
    j->r[12] = 0;
    u32 r4 = c->r[4], r5 = c->r[5], r6 = c->r[6], lr = c->lr, r0 = c->r[0], r1 = c->r[1], r2 = c->r[2];
    j->sp = c->sp - 16;                       /* push {r4, r5, r6, lr} */
    ((u32 *)j->sp)[0] = r4;
    ((u32 *)j->sp)[1] = r5;
    ((u32 *)j->sp)[2] = r6;
    ((u32 *)j->sp)[3] = lr;
    j->r[5] = r0;
    j->r[4] = r2;
    j->lr = lr;
    if (r1 == 0) {
        j->pc = 0x020C3348u | 1;
    } else {
        j->r[0] = rd32(0x020C3378u);
        j->pc = 0x020C332Cu | 1;
    }
    j->flags = 0;                             /* the next flag users (0x020C332E / 0x020C334A) set them first */
    j->vI = S.vI;
    c->jump = 1;
    return 0;
}

static u32 h_upd_camera(HleCall *c)
{
    u32 pl = c->r[0];
    if (camt.cam)
        cam_restore(camt.cam);
    {
        u32 yk = c->r[1];
        if (!(yk & 3) && yk >= 0x01FF8000u && yk < 0x02800000u - 0x100u && *(volatile u8 *)(yk + YOKE_AIM))
            pal_aim_state(1);                         /* (a "not aiming" is the absence of this for a few frames:
                                                       * cGame::Process also calls with a fresh yoke) */
    }
    pal_car_seen(player_vehicle() != 0);          /* test38/39: the A/R swap while in a vehicle, off on foot */
    cam_drive(pl, c->r[1]);
#ifdef CTW_EMU
    /* emulator rig: where the followed entity is, to compare the player's way with and without the turn */
    static u32 n_upd;
    if (n_upd++ % 300 == 0 && game_ptr(pl) && game_ptr(rd32(pl + rd32(UPDCAM_LIT)))) {
        u32 cam = rd32(pl + rd32(UPDCAM_LIT)), ref = rd32(cam + CAM_TARGET);
        if (game_ptr(ref) && game_ptr(rd32(ref)))
            pal_log("camera: DS frame, camera vtable", S.frame, rd32(cam));
        if (game_ptr(ref) && game_ptr(rd32(ref)))
            pal_log("camera:  followed entity x, y", rd32(rd32(ref) + 0x30), rd32(rd32(ref) + 0x34));
        pal_log("camera:  yaw, driven", (u32)(u16)rd16(cam + CAM_YAW), drv.cam == cam);
        pal_log("camera:  position x, y", rd32(cam + CAM_POS), rd32(cam + CAM_POS + 4));
    }
#endif
    GuestCtx *j = &rt_jump;
    for (int i = 0; i < 12; i++)
        j->r[i] = c->r[i];                    /* before the stack words below: c->r[] lies right under c->sp */
    j->r[12] = 0;
    u32 r4 = c->r[4], lr = c->lr;
    j->sp = c->sp - 8;                        /* push {r4, lr} */
    ((u32 *)j->sp)[0] = r4;
    ((u32 *)j->sp)[1] = lr;
    j->r[4] = pl;
    j->r[0] = pl + rd32(UPDCAM_LIT);
    j->lr = (UPDCAM_CONT + 4) | 1;            /* behind the bl, as if it had run */
    j->pc = 0x020C31F0u | 1;                  /* cCamera::Update */
    j->flags = 0;
    j->vI = S.vI;
    c->jump = 1;
    return 0;
}

/* ---- extra stations in the cars themselves (test33) -------------------------------------------------------------
 * ProcessEntityTypePlayerVehicle of cSoundEvents (Thumb, 0x020138C0; every update while the player sits in a vehicle)
 * copies the car's station byte (+0x417; 6 = no radio) to the stream (WAV +0x20) - after taking over the pause
 * menu's radio page pick (byte 0x0218454B, -1 = none).  Hooked at 0x020138DC (ldr r7, =0x417; ldrb r2, [r5, r7];
 * cmp r2, #6; bhs 0x02013904; ldr r6, =0x02184544; movs r3, #7): the platform may write the byte first
 * (music_vehicle_radio: an extra station for this car = the host index 4, or back to its own), then the game goes
 * on at 0x020138E8 (or 0x02013904 for "no radio") with the registers as they would be.  Same thread as the game. */
#define VEH_MODEL        0x416u            /* u8: eVehicleId */
#define RADIO_PENDING    0x0218454Bu       /* s8: the pause menu's radio page pick */
static u32 h_pveh_station(HleCall *c)
{
    u32 veh = c->r[5];
    u8 b = 6;
    if (game_ptr(veh)) {
        b = *(volatile u8 *)(veh + VEH_STATION);
        if (b < 6 && veh == player_vehicle()) {
            int w = pal_vehicle_radio(veh, *(volatile u8 *)(veh + VEH_MODEL), b, *(volatile s8 *)RADIO_PENDING);
            if (w >= 0 && w < 6) {
                b = (u8)w;
                *(volatile u8 *)(veh + VEH_STATION) = b;
            }
        }
    }
    GuestCtx *j = &rt_jump;
    for (int k = 0; k < 12; k++)
        j->r[k] = c->r[k];
    j->r[12] = 0;
    j->r[7] = VEH_STATION;
    j->r[2] = b;
    if (b >= 6) {
        j->pc = 0x02013904u | 1;              /* movs r3, #5 there; the flags are not read before they are set */
    } else {
        j->r[6] = 0x02184544u;
        j->r[3] = 7;
        j->pc = 0x020138E8u | 1;              /* ldrsb; ... cmp r4, r2 sets them */
    }
    j->sp = c->sp;
    j->lr = c->lr;
    j->flags = 0;
    j->vI = S.vI;
    c->jump = 1;
    return 0;
}

/* ---- free aim on ZR (test35, the user's design) ----------------------------------------------------------------
 * ZR once: a crosshair ~10 m from the player (in a car ~14 m from the car) that the C-stick turns round him, R fires
 * at it without auto-aim; ZR twice: the C-stick turns the camera (as lock+sync) and the crosshair stays ahead, up
 * the screen; ZR again: off.  The world angle fa.w (16-bit, 0 = +y, clockwise) is kept here: while the stick is
 * pushed it turns towards stick angle + the camera yaw of the moment the push began (latched, so the camera that
 * follows the aim does not make it spin), at the port's speed (camera speed setting).
 *  - on foot (h_aim_join stamps the update when HandleStrafe runs with control and a gun; h_fa_aim at
 *    cPlayer::HandleAiming's entry): the game's explicit aim angle (yoke +0x9A / +0x1E, as the rocket launcher
 *    uses), no target search (yoke +0x7E), fire held = yoke +0x49, the aiming pose (ped +0x1F0 bit 30);
 *  - in a car (h_driveby picks the window from the angle, the game's manual drive-by; h_fixed_cannon sets the
 *    aim angle, or turns the Rhino's / police boat's turret);
 *  - the crosshair (h_xhair, once per game picture in cGame::Render): the game's own line test from the chest to
 *    the point, the bullets' mask (stops at walls, not at peds or cars), projected with the camera's matrices and
 *    handed to render.c (pal_xhair). */
#define FA_DIST_FOOT     (15 << 12)       /* test37: 1.5 x test35's 10 m (the user) */
#define FA_DIST_CAR      (21 << 12)       /* test37: 1.5 x 14 m */
#define CCOLL            0x027E0718u       /* the CCollision object */
#define GETLINE          0x0203D2B0u       /* CCollision::GetLineCollision(line segment, u32 mask), Thumb */
#define XH_MASK          0x40001F00u       /* as the bullets (HelperMakeTraceAndFlash): statics, nearest hit only */
static struct {
    int have, pushing, foot, car;
    s16 w, latch, tgt;               /* tgt: the target angle, relative to the hull in a vehicle (test37/38) */
    s32 vx, vy, r;                   /* the crosshair point on its way (test38), 1/4096 of the distance */
    u32 stamp;                             /* the yoke of this update, from h_aim_join to h_fa_aim */
    u32 seen;                              /* S.frame + 1 of the last update that aimed (foot or car) */
    u32 n;
} fa;

static int fa_mode_now(void)               /* 0, 1, 2 (pal_fa_mode bit 8: emulator test, any weapon) */
{
    return pal_fa_mode() & 3;
}

static s16 hdg16(s32 x, s32 y)             /* atan2(x, y) as the game's angle (0 = +y, 0x4000 = +x); ~0.3 degrees */
{
    float fx = (float)x, fy = (float)y, ax = fx < 0 ? -fx : fx, ay = fy < 0 ? -fy : fy;
    if (ax == 0.f && ay == 0.f)
        return 0;
    float t = ax < ay ? ax / ay : ay / ax;
    float a = t * (0.9724f - 0.1919f * t * t);
    if (ax > ay)
        a = 1.5707963f - a;
    if (fy < 0)
        a = 3.14159265f - a;
    if (fx < 0)
        a = -a;
    return (s16)(s32)(a * (32768.f / 3.14159265f));
}

/* the crosshair angle for this update: base = where it starts when free aim comes on (the facing; in a vehicle the
 * hull's heading).  test37: the stick points the crosshair, held relative to the hull in a vehicle.  test38 (the
 * user: it still visibly swings round the whole circle before it reaches the sector): the crosshair is a point that
 * moves on the straight line towards its target point (fa.vx/vy, relative to ref; fa.r = its distance share), so
 * a flick to the other side crosses over, never round; the stick pushed far (FA_FLICK) sets the target at once
 * and it stays there; a light push turns the target slowly (fine aim).  Speeds: the menu's "Aim speed". */
static s32 sin12(u32 a);
#define FA_FLICK 2900                      /* stick share (of 4096) from which its direction is taken as it is */
static void fa_steer(u32 cam, s16 base, int car)
{
    s16 yaw = game_ptr(cam) ? (s16)rd16(cam + 0xE4) : base;
    s16 ref = car ? base : 0;
    float sp = pal_aim_speed();
    if (!fa.have || fa.car != car) {
        fa.tgt = (s16)((fa.have ? fa.w : base) - ref);
        fa.vx = sin12((u16)fa.tgt);
        fa.vy = sin12((u16)fa.tgt + 0x4000u);
        fa.have = 1;
        fa.car = car;
        fa.pushing = 0;
    }
    if (fa_mode_now() == 2 && !car) {
        fa.tgt = yaw;                                     /* ZR twice: ahead, along the camera */
        fa.vx = sin12((u16)yaw);
        fa.vy = sin12((u16)yaw + 0x4000u);
        fa.w = yaw;
        fa.r = 0x1000;
        return;
    }
    s32 a16, mag;
    if (pal_fa_stick(&a16, &mag)) {
        if (!fa.pushing) {
            fa.latch = yaw;
            fa.pushing = 1;
        }
        s16 want = (s16)(a16 + (car ? yaw : fa.latch) - ref);
        if (mag >= FA_FLICK) {
            fa.tgt = want;                                /* pushed far: that direction, at once */
        } else {                                          /* a light push: the target turns slowly (fine aim) */
            s32 d = (s16)(want - fa.tgt), st = (s32)(0x1C0 * sp * (float)mag / FA_FLICK) + 0x20;
            d = d > st ? st : d < -st ? -st : d;
            fa.tgt = (s16)(fa.tgt + d);
        }
    } else {
        fa.pushing = 0;
    }
    float k = 0.4f * sp;                                  /* the share of the straight way per update */
    k = k < 0.05f ? 0.05f : k > 1.f ? 1.f : k;
    s32 tx = sin12((u16)fa.tgt), ty = sin12((u16)fa.tgt + 0x4000u);
    fa.vx += (s32)((float)(tx - fa.vx) * k);
    fa.vy += (s32)((float)(ty - fa.vy) * k);
    float r = __builtin_sqrtf((float)fa.vx * (float)fa.vx + (float)fa.vy * (float)fa.vy);
    fa.r = r > 4096.f ? 0x1000 : r < 1024.f ? 0x400 : (s32)r;    /* (crossing over: nearer for a moment) */
    if (r > 16.f)
        fa.w = (s16)(ref + hdg16(fa.vx, fa.vy));
}

static int fa_weapon_ok(u32 pl)            /* a gun (types 5..0x11, tazer 0x13): not melee, sniper, thrown */
{
    u32 wm = pl + 0xD8, w = rd32(wm + 0x14 + 4 * *(volatile u8 *)wm);
    if (!game_ptr(w) || !game_ptr(rd32(w)))
        return 0;
    u32 fn = rd32(rd32(w) + 0x1C) & ~1u;                  /* Type(): movs r0, #N; bx lr */
    if (!game_ptr(fn))
        return 0;
    u16 ins = rd16(fn);
    u32 t = ins & 0xFF;
    return (ins >> 8) == 0x20 && ((t >= 5 && t <= 0x11) || t == 0x13);
}

/* ---- the bug mark (test37, the menu's TEST page) ------------------------------------------------------------------
 * The user marks the moment something looks wrong; the log gets what we need to find the place again: the mission
 * overlays in RAM (each ARM9 overlay of the ROM whose code at its load address equals the ROM's: 3 x 16 bytes),
 * the player's position, vehicle, free-aim and frame.  Called from the menu (the game is paused). */
void rt_bug_mark(int n)
{
    u32 hdr[0x60 / 4];
    pal_rom_read(0, hdr, sizeof hdr);
    u32 fat = hdr[0x48 / 4], ot = hdr[0x50 / 4], on = hdr[0x54 / 4] / 32;
    pal_log("BUG MARK: number, frame", (u32)n, S.frame);
    bk_flush();                                       /* test47: the save accesses so far */
    u32 found = 0;
    for (u32 k = 0; k < on && k < 400; k++) {
        u32 e[8], f[2], rom[12];
        pal_rom_read(ot + 32 * k, e, sizeof e);
        if (e[7] & 1u << 24 || e[1] < 0x02000000u || e[1] + e[2] > 0x02400000u || e[2] < 0x400)
            continue;                                     /* compressed, or not in main RAM, or tiny */
        pal_rom_read(fat + 8 * e[6], f, sizeof f);
        if (f[1] - f[0] < 0x400)
            continue;
        u32 offs[3] = {0x40, e[2] / 2 & ~3u, (e[2] - 0x40) & ~3u};
        int same = 0;
        for (int q = 0; q < 3; q++) {
            pal_rom_read(f[0] + offs[q], rom + 4 * q, 16);
            int ok = 1;
            for (int w = 0; w < 4; w++)
                ok &= rd32(e[1] + offs[q] + 4 * w) == rom[4 * q + w];
            same += ok;
        }
        if (same >= 2) {
            pal_log("BUG MARK: overlay in RAM (id, address)", e[0], e[1]);
            found++;
        }
    }
    u32 i = rd32(PLAYER_INDEX), pl = i < 8 ? rd32(PLAYER_TABLE + 4 * i) : 0;
    if (game_ptr(pl)) {
        pal_log("BUG MARK: player x, y (1/4096 m)", rd32(pl + 0x30), rd32(pl + 0x34));
        u32 veh = player_vehicle();
        pal_log("BUG MARK: player z, vehicle", rd32(pl + 0x38), veh);
        if (veh)
            pal_log("BUG MARK: vehicle vtable, model", rd32(veh), *(volatile u8 *)(veh + 0x416));
    }
    pal_log("BUG MARK: free aim mode, angle", (u32)fa_mode_now(), (u32)(u16)fa.w);
    pal_log("BUG MARK: done (overlays found)", found, (u32)n);
}

/* ---- aiming: the C-stick picks the target by direction (test33, 360 degrees since test34) ----------------------
 * The DS: R locks on (cPlayerOnFoot::HandleStrafe keeps the targeting state in its task, +0x10: 1 = locked, 2 = the
 * target lost a moment ago); L / L+D-pad cycle among the targets inside the current fire cone only.  The user after
 * test33: push the C-stick in any direction (relative to the screen) = the nearest target that way; push again the
 * same way = the next one further off.  Done with the game's own search, so its rules (friends, range, weapon,
 * peds in cars, the player's own car) stay:
 *  - h_aim_join (HandleStrafe join 0x02075E3A, where it copies its state into the yoke) takes the request and arms
 *    it for this update: world direction W = stick angle + camera yaw (as walking), latched while stepping;
 *  - h_aim_pick (HandleAiming 0x02034D3A, after the cone's Update, before the game's own cycle code) calls
 *    ChoseNextTarget of cPlayerSensorCone with the cone's direction turned to W (cone threshold cos 45 for the call);
 *  - h_cnt_sel (ChoseNextTarget's per-candidate choice 0x0203B50C) picks, within +-35 degrees of W, the candidate
 *    nearest the line, beyond the current target when stepping (else the nearest: wrap round);
 *  - h_cnt_end (0x0203B54A, its Set of the cone's target) restores the cone and points its direction at the pick,
 *    so FireDirection follows it and the next update's checks keep it.
 * h_cone_dir (HandleAiming 0x02034C90): while the C-stick camera has the view turned away from the player's
 * facing, the cone that finds targets for R / A looks along the camera, not the player's back (the user: a target
 * seen behind the player could not be locked). */
#define TASK_TSTATE      0x10u             /* cPlayerOnFoot: targeting state */
#define PL_CONE          0xE40u            /* cPlayerSensorCone in cPlayer; the locked target = [[cone + 8]] */
#define CNT_FN           0x0203B324u       /* ChoseNextTarget(cone info, bool, yoke) of cPlayerSensorCone */
static struct {
    int armed, active;
    u32 yoke, pl, ci, best, any, n;
    s32 wx, wy, dir0[3], apex0[3];
    s64 min2, best_s, any_s;
    u16 dp0;
    s16 w, last_w;
} pick;

/* sin and cos of a 16-bit angle in 1.12 (Bhaskara, ~0.2 %; no libm here) */
static s32 sin12(u32 a)
{
    s64 t = a & 0x7FFF, p = t * (32768 - t);
    s32 v = (s32)((p << 16) / ((5LL << 30) - 4 * p));
    return a & 0x8000 ? -v : v;
}
#define cos12(a) sin12((u32)(a) + 0x4000u)

static int in_window(s64 dx, s64 dy, s64 *al_o, s64 *ac_o)   /* within +-35 degrees of pick.w */
{
    s64 al = (dx * pick.wx + dy * pick.wy) >> 12, ac = (dx * pick.wy - dy * pick.wx) >> 12;
    *al_o = al;
    *ac_o = ac;
    return al > 0 && (ac < 0 ? -ac : ac) * 1000 <= al * 700;
}

static u32 h_aim_join(HleCall *c)
{
    u32 task = c->r[4], yoke = rd32(c->r[5]), pl = c->r[6], st = rd32(task + TASK_TSTATE), i = rd32(PLAYER_INDEX);
    int ok = !(yoke & 3) && yoke >= 0x01FF8000u && yoke < 0x02800000u - 0x100u;
    pick.armed = 0;                                       /* a request is for this update only */
    fa.stamp = 0;
    if (ok && i < 8 && rd32(PLAYER_TABLE + 4 * i) == pl && fa_mode_now() > 0 && !rd32(task + 0xC) && ((pal_fa_mode() & 0x100) || fa_weapon_ok(pl))) {
        fa.stamp = yoke;                                  /* free aim (test35): no lock-on while it is on */
        if (st != 0) {
            st = 0;
            wr32(task + TASK_TSTATE, 0);
        }
    } else if (ok && i < 8 && rd32(PLAYER_TABLE + 4 * i) == pl && (st == 1 || st == 2)) {
        s32 a16;
        int step;
        u32 cam = rd32(pl + rd32(UPDCAM_LIT));
        if (pal_aim_take(&a16, &step) && game_ptr(cam) && rd32(cam) == cam_follow_vt[0]) {
            s16 w = step ? pick.last_w : (s16)(a16 + (s16)rd16(cam + CAM_YAW));
            pick.w = w;
            pick.wx = sin12((u16)w);
            pick.wy = cos12((u16)w);
            pick.min2 = -1;
            u32 wp = rd32(pl + PL_CONE + 8), tgt = game_ptr(wp) ? rd32(wp) : 0;
            if (step && game_ptr(tgt)) {                  /* further than the current one, that way */
                s64 dx = (s32)rd32(tgt + 0x30) - (s32)rd32(pl + 0x30), dy = (s32)rd32(tgt + 0x34) - (s32)rd32(pl + 0x34);
                s64 al, ac;
                if (in_window(dx, dy, &al, &ac))
                    pick.min2 = dx * dx + dy * dy + (2048LL * 2048);
            }
            pick.yoke = yoke;
            pick.pl = pl;
            pick.armed = 1;
            if (st == 2) {                                /* as the game's own L combos do (0x02075D9C) */
                st = 1;
                wr32(task + TASK_TSTATE, 1);
            }
        }
    }
    if (ok)
        *(volatile u8 *)(yoke + YOKE_AIM) = (u8)st;      /* the replaced strb */
    else
        *(volatile u8 *)(rd32(c->r[5]) + YOKE_AIM) = (u8)st;   /* (as the game does, unchecked) */
    GuestCtx *j = &rt_jump;
    for (int k = 0; k < 12; k++)
        j->r[k] = c->r[k];
    j->r[12] = 0;
    j->r[0] = c->sp + 0x40;                               /* add r0, sp, #0x40 */
    j->r[1] = st;
    j->sp = c->sp;
    j->lr = c->lr;
    j->pc = 0x02075E44u | 1;
    j->flags = 0;                                         /* 0x02075E44 ldrb; cmp sets them */
    j->vI = S.vI;
    c->jump = 1;
    return 0;
}

/* HandleAiming 0x02034D3A (adds r0,r4,#0; adds r0,#0x5d; ldrb r0,[r0]; cmp r0,#0; beq 0x02034D54; r4 = yoke, r5 =
 * the player, sp+0x40 = the sConeInfo): our ChoseNextTarget call when armed, else the game's own test */
static u32 h_aim_pick(HleCall *c)
{
    GuestCtx *j = &rt_jump;
    for (int k = 0; k < 12; k++)
        j->r[k] = c->r[k];
    j->r[12] = 0;
    j->sp = c->sp;
    j->lr = c->lr;
    if (pick.armed && pick.yoke == c->r[4] && pick.pl == c->r[5]) {
        pick.armed = 0;
        u32 ci = c->sp + 0x40, dirp = rd32(ci + 8), posp = rd32(ci + 4), cone = pick.pl + PL_CONE;
        s32 ex = (s32)rd32(ci + 0x10);
        s32 w[3] = {pick.wx, pick.wy, 0};
        for (int k = 0; k < 3; k++) {
            pick.dir0[k] = (s32)rd32(dirp + 4 * k);
            pick.apex0[k] = (s32)rd32(ci + 0x14 + 4 * k);
            wr32(dirp + 4 * k, (u32)w[k]);
            wr32(ci + 0x14 + 4 * k, (u32)((s32)rd32(posp + 4 * k) - (s32)(((s64)w[k] * ex) >> 12)));
        }
        pick.dp0 = rd16(cone + 4);
        wr16(cone + 4, 0xB50);                            /* cos 45: Validate lets the window through, h_cnt_sel decides */
        *(volatile u8 *)(c->r[4] + 0x5C) = 0;             /* no ChoseNextTarget(false) after ours */
        pick.ci = ci;
        pick.active = 1;
        pick.best = pick.any = 0;
        j->r[0] = cone;
        j->r[1] = ci;
        j->r[2] = 1;
        j->r[3] = c->r[4];
        j->lr = 0x02034D6Eu | 1;                          /* where the game's own ChoseNextTarget(true) returns */
        j->pc = CNT_FN | 1;
    } else {
        j->r[0] = *(volatile u8 *)(c->r[4] + 0x5D);      /* (as the replaced code leaves r0: the byte) */
        j->pc = (j->r[0] ? 0x02034D44u : 0x02034D54u) | 1;
    }
    j->flags = 0;                                         /* 0x02034D44 movs / 0x02034D54 adds set them */
    j->vI = S.vI;
    c->jump = 1;
    return 0;
}

/* ChoseNextTarget 0x0203B50C (ldr r0,[sp,#0x18]; cmp; beq; ldr r1,[sp,#0x44]; cmp; bge): the choice for candidate
 * r5 (sp+0x44 its angle to FireDirection, sp+0x48 its position - the player's); the game's own rule when we are
 * not the caller.  On at 0x0203B53A (the next candidate). */
static u32 h_cnt_sel(HleCall *c)
{
    u32 sp = c->sp, e = c->r[5];
    if (!pick.active) {
        s32 a = (s32)rd32(sp + 0x44);
        if (rd32(sp + 0x18) && a < 0 && (s32)rd32(sp + 0x20) < a) {
            wr32(sp + 0x20, (u32)a);
            wr32(sp + 0x28, e);
        } else if (rd32(sp + 0x10) && a > 0 && a < (s32)rd32(sp + 0x1C)) {
            wr32(sp + 0x1C, (u32)a);
            wr32(sp + 0x28, e);
        }
    } else {
        s64 dx = (s32)rd32(sp + 0x48), dy = (s32)rd32(sp + 0x4C), al, ac;
        if (in_window(dx, dy, &al, &ac)) {
            s64 d2 = dx * dx + dy * dy, sc = d2 + ac * ac;     /* near, and near the line */
            if (!pick.any || sc < pick.any_s) {
                pick.any = e;
                pick.any_s = sc;
            }
            if (d2 > pick.min2 && (!pick.best || sc < pick.best_s)) {
                pick.best = e;
                pick.best_s = sc;
            }
        }
    }
    GuestCtx *j = &rt_jump;
    for (int k = 0; k < 12; k++)
        j->r[k] = c->r[k];
    j->r[12] = 0;
    j->sp = c->sp;
    j->lr = c->lr;
    j->pc = 0x0203B53Au | 1;
    j->flags = 0;
    j->vI = S.vI;
    c->jump = 1;
    return 0;
}

/* ChoseNextTarget 0x0203B54A (ldr r0,[sp,#0x28]; cmp; beq 0x0203B560; adds r6,#8; ldr r1,[sp,#0x28]): the pick
 * goes into the cone's weak pointer by the game's own Set at 0x0203B554 */
static u32 h_cnt_end(HleCall *c)
{
    u32 best = rd32(c->sp + 0x28);
    if (pick.active) {
        pick.active = 0;
        best = pick.best ? pick.best : pick.any;          /* nothing further that way: the nearest again */
        u32 ci = pick.ci, dirp = rd32(ci + 8), posp = rd32(ci + 4);
        for (int k = 0; k < 3; k++)
            wr32(ci + 0x14 + 4 * k, (u32)pick.apex0[k]);
        wr16(pick.pl + PL_CONE + 4, pick.dp0);
        if (best) {                                       /* the cone (and so FireDirection) points at the pick */
            s64 v[3], l2 = 0;
            for (int k = 0; k < 3; k++) {
                v[k] = (s32)rd32(best + 0x30 + 4 * k) - (s32)rd32(posp + 4 * k);
                l2 += v[k] * v[k];
            }
            u32 l = isqrt64((u64)l2);
            for (int k = 0; k < 3; k++)
                wr32(dirp + 4 * k, l ? (u32)(s32)((v[k] << 12) / (s64)l) : (u32)(k == 0 ? pick.wx : k == 1 ? pick.wy : 0));
        } else {
            for (int k = 0; k < 3; k++)
                wr32(dirp + 4 * k, (u32)pick.dir0[k]);
        }
        pick.last_w = pick.w;
        if (pick.n++ < 300)
            pal_log("aim: direction (frame, angle << 16 | found)", S.frame,
                    (u32)(u16)pick.w << 16 | (best ? (pick.best ? 2u : 1u) : 0u));
    }
    GuestCtx *j = &rt_jump;
    for (int k = 0; k < 12; k++)
        j->r[k] = c->r[k];
    j->r[12] = 0;
    j->sp = c->sp;
    j->lr = c->lr;
    if (!best) {
        j->pc = 0x0203B560u | 1;
    } else {
        j->r[0] = best;
        j->r[6] = c->r[6] + 8;
        j->r[1] = best;
        j->pc = 0x0203B554u | 1;
    }
    j->flags = 0;
    j->vI = S.vI;
    c->jump = 1;
    return 0;
}

/* HandleAiming 0x02034C90 (movs r1,#0x22; ldrsh r1,[r5,r1]; adds r0,r5,#0; adds r0,#0x22; str r1,[sp,#0x70];
 * movs r1,#2 - and the rest of the copy of the heading ped+0x22 into sp+0x70..0x78, the cone's direction when not
 * aiming): the camera's direction instead while the C-stick camera has the view turned away from the facing */
static u32 cone_n;
static u32 h_cone_dir(HleCall *c)
{
    u32 pl = c->r[5], sp = c->sp, i = rd32(PLAYER_INDEX);
    s32 h[3] = {(s16)rd16(pl + 0x22), (s16)rd16(pl + 0x24), (s16)rd16(pl + 0x26)};
    s32 d[3] = {h[0], h[1], h[2]};
    if (pal_cam_mode() > 0 && i < 8 && rd32(PLAYER_TABLE + 4 * i) == pl && !*(volatile u8 *)(pl + PLAYER_CUTSCENE)) {
        u32 cam = rd32(pl + rd32(UPDCAM_LIT));
        if (game_ptr(cam) && rd32(cam) == cam_follow_vt[0]) {
            u16 yaw = rd16(cam + CAM_YAW);
            s32 cx = sin12(yaw), cy = cos12(yaw);
            if (drv.cam == cam || ((h[0] * cx + h[1] * cy) >> 12) < 0xDDB) {
                d[0] = cx;
                d[1] = cy;
                d[2] = 0;
                if (cone_n++ % 600 == 0)
                    pal_log("aim: targets searched along the camera (frame, yaw)", S.frame, yaw);
            }
        }
    }
    wr32(sp + 0x70, (u32)d[0]);
    wr32(sp + 0x74, (u32)d[1]);
    wr32(sp + 0x78, (u32)d[2]);
    GuestCtx *j = &rt_jump;
    for (int k = 0; k < 12; k++)
        j->r[k] = c->r[k];
    j->r[12] = 0;
    j->r[0] = (u32)d[2];
    j->r[1] = 4;
    j->sp = c->sp;
    j->lr = c->lr;
    j->pc = 0x02034CA6u | 1;
    j->flags = 0;
    j->vI = S.vI;
    c->jump = 1;
    return 0;
}

/* ---- in a car: drive-by to a side, ZL = the next station (test33, the user's wish) ------------------------------
 * cPlayerInVehicle::HandleDriveBy (Thumb, 0x02076E34, the task's vtable +0x4C, every
 * in-car update): the window is the task's byte +0x10 (eDriveByDir: 0 left, 1 forward - bikes, vehicle +0x3D0 bit
 * 3 -, 2 right), copied to cPlayer +0xE50, which the bullet code (HelperMakeTraceAndFlash) takes; the DS moves it
 * round with L while shooting (and shows the arrow).  With pal_driveby_dir >= 0 the side is set here every update
 * and the game goes on past its L cycle (0x02076EF8: L still sets the yoke's re-target flag +0x5F, as without
 * this).  Not in the game's "auto drive-by" missions (cPlayer +0xEC4 bit 11), nor where drive-by is off (+0x3D0
 * bit 2: DisableDriveBy).  First 12 bytes done here: push {r4-r7, lr}; sub sp, #0xC; r4 = [r1]; r6 = r0; r5 = r2;
 * cmp r4, #0 (and its beq).
 * ZL (pal_radio_tap): the HUD's own "+" (RadPlus_OnClick of Gui::cInCarShortcuts, overlay 152, when that overlay and
 * the HUD are there: its checks, RadioForward, the HUD's station icon), else RadioForward itself. */
#define DB_DIR           0x10u             /* u8 in cPlayerInVehicle */
#define VEH_DBFLAGS      0x3D0u            /* bit 2 drive-by allowed, bit 3 forward allowed (bikes) */
#define PL_DB_DIR        0xE50u            /* u32 in cPlayer: the window the bullets leave from */
#define PL_FLAGS2        0xEC4u            /* u16, bit 11 = auto drive-by (missions) */
#define DB_AFTER_BEQ     0x02076E42u
#define DB_NO_PED        0x02076E4Eu
#define DB_AFTER_CYCLE   0x02076EF8u
#define RADPLUS          0x02237B24u
#define HUD_APP          0x021E1A40u
static const u8 radplus_head[16] = {0x10, 0xB5, 0x09, 0x48, 0x44, 0x68, 0x00, 0x2C,
                                    0x0C, 0xD0, 0x00, 0xF0, 0x8B, 0xF8, 0x00, 0x28};
#define PL_CONE_COS      0xE44u            /* s16: cPlayerSensorCone (cPlayer +0xE40) +4, cos of the search half-angle */
#define TW_CONE_MAN      0x0215F7D4u       /* s16 tweak 0x0800 (0.5): what cPlayerInVehicle::Process writes in manual */
#define SAVE_FLAGS       0x021F114Cu       /* code save +0xC: bit 18 = the PDA's "auto drive-by" */
static u32 db_n, db_last = 9;
static int db_manual;
static u32 h_driveby(HleCall *c)
{
    u32 r4 = c->r[4], r5 = c->r[5], r6 = c->r[6], r7 = c->r[7], lr = c->lr;
    u32 task = c->r[0], in = c->r[1], out = c->r[2];
    u32 ped = rd32(in), i = rd32(PLAYER_INDEX);
    int me = i < 8 && ped && ped == rd32(PLAYER_TABLE + 4 * i);
    u32 veh = me ? player_vehicle() : 0;
    GuestCtx *j = &rt_jump;
    for (int k = 0; k < 12; k++)
        j->r[k] = c->r[k];                    /* before the stack words below: c->r[] lies right under c->sp */
    j->r[12] = 0;
    u32 sp = c->sp - 20;                      /* push {r4, r5, r6, r7, lr} */
    ((u32 *)sp)[0] = r4;
    ((u32 *)sp)[1] = r5;
    ((u32 *)sp)[2] = r6;
    ((u32 *)sp)[3] = r7;
    ((u32 *)sp)[4] = lr;
    j->sp = sp - 12;                          /* sub sp, #0xC */
    j->r[4] = ped;
    j->r[5] = out;
    j->r[6] = task;
    j->pc = (ped ? DB_AFTER_BEQ : DB_NO_PED) | 1;
    if (veh && veh == rd32(rd32(ped + PLAYER_VEHICLE))) {
        pal_car_seen(1);
        u32 fl = rd32(veh + VEH_DBFLAGS);
        int d;
        if (fa_mode_now() > 0 && fa.have) {               /* free aim (test35): the window the crosshair is on */
            s16 hull = hdg16((s16)rd16(veh + 0x22), (s16)rd16(veh + 0x24));
            s32 rel = (s16)(fa.w - hull), ar = rel < 0 ? -rel : rel;
            int bike = (fl >> 3) & 1;
            d = ar < (bike ? 0x2AAA : 0x1555) ? 1 : rel > 0 ? 2 : 0;   /* 0 left, 1 forward, 2 right */
        } else {
            d = pal_driveby_dir((fl >> 3) & 1);
        }
        /* test34: free roam runs the game's AUTO drive-by (the PDA's "auto drive-by", on by default: bit 11 of
         * cPlayer +0xEC4; cPlayer ctor, save word 0x021F114C bit 18): targets 30-150 degrees off the nose on BOTH
         * sides (console test33: our side never took).  With the port's setting the game's own manual mode is used
         * instead - it aims only within +-45 degrees of the chosen window (search +-60) and else shoots straight
         * out of it.  RAM only: the save and the PDA option stay; the bit is restored when the setting is off. */
        if (d >= 0 && (fl & 4)) {
            u32 f2 = rd16(ped + PL_FLAGS2);
            if (f2 & 0x800) {
                wr16(ped + PL_FLAGS2, (u16)(f2 & ~0x800u));
                wr16(ped + PL_CONE_COS, rd16(TW_CONE_MAN));   /* Process already wrote the auto cone this frame */
                if (!db_manual && db_n++ < 200)
                    pal_log("driveby: the game's auto drive-by off, manual windows (flags, frame)", f2, S.frame);
                db_manual = 1;
            }
        } else if (d < 0 && db_manual) {
            if (rd32(SAVE_FLAGS) & (1u << 18))             /* the PDA option as the save has it */
                wr16(ped + PL_FLAGS2, (u16)(rd16(ped + PL_FLAGS2) | 0x800));
            db_manual = 0;
        }
        if (d >= 0 && (fl & 4) && !(rd16(ped + PL_FLAGS2) & 0x800)) {
            if ((u32)d != db_last && db_n++ < 200)
                pal_log("driveby: window (0 left 1 forward 2 right), vehicle flags", (u32)d, fl);
            db_last = (u32)d;
            *(volatile u8 *)(task + DB_DIR) = (u8)d;
            wr32(ped + PL_DB_DIR, (u32)d);
            j->r[7] = veh;                    /* = [[ped+0x19C]], as 0x02076E50..56 load it */
            ((u32 *)j->sp)[0] = 0;            /* [sp] = "auto drive-by" (0x02076E76: 0 here), as the game keeps it */
            j->pc = DB_AFTER_CYCLE | 1;
        }
    }
    if (me && veh && pal_radio_tap()) {
        u32 hud = rd32(HUD_APP), sc = game_ptr(hud) ? rd32(hud + 0x238) : 0;
        int via_hud = game_ptr(hud) && rd32(hud) == 0x0223A5C4u && game_ptr(sc) && rd32(sc) == 0x0223A398u;
        for (int k = 0; via_hud && k < 16; k++)
            via_hud = *(volatile u8 *)(RADPLUS + k) == radplus_head[k];   /* overlay 152 is there (not swapped) */
        j->lr = j->pc;                        /* on return: where HandleDriveBy goes on (r4-r7 live, r0-r3 not) */
        if (via_hud) {
            j->pc = RADPLUS | 1;
        } else {
            j->r[0] = AUDIO_MGR;
            j->pc = 0x020120A0u | 1;          /* cAudioManager::RadioForward (h_radio_forward) */
        }
        pal_log("driveby: ZL, next station (via the HUD's +, vehicle)", via_hud, veh);
    }
    j->flags = 0;                             /* 0x02076E42 adds / 0x02076E4E movs / 0x02076EF8 adds set them */
    j->vI = S.vI;
    c->jump = 1;
    return 0;
}

/* cPlayer::HandleAiming (Thumb, 0x02034C04): push {r3-r7, lr}; sub sp, #0x88;
 * movs r3, #0; str r2, [sp, #0xc]; str r3, [r2]; ldr r3, [sp, #0xc] - done here; on at 0x02034C10.  Free aim on
 * foot (stamped by h_aim_join this update): the aim angle, no target search, fire, the aiming pose. */
static u32 h_fa_aim(HleCall *c)
{
    u32 pl = c->r[0], yoke = c->r[1], out = c->r[2];
    u32 r3 = c->r[3], r4 = c->r[4], r5 = c->r[5], r6 = c->r[6], r7 = c->r[7], lr = c->lr;
    if (fa.stamp && fa.stamp == yoke && pl == rd32(PLAYER_TABLE + 4 * (rd32(PLAYER_INDEX) & 7))) {
        fa.stamp = 0;
        fa_steer(rd32(pl + rd32(UPDCAM_LIT)), hdg16((s16)rd16(pl + 0x22), (s16)rd16(pl + 0x24)), 0);
        volatile u8 *y = (volatile u8 *)yoke;
        wr16(yoke + 0x1E, (u16)fa.w);                     /* the explicit aim angle, horizontal */
        y[0x9A] = 1;
        y[0x7E] = 1;                                      /* no target search, no auto-aim */
        y[0x49] = (u8)(pal_fa_fire() != 0);               /* fire held (R, or A) */
        wr32(pl + 0x1F0, rd32(pl + 0x1F0) | 1u << 30);   /* the aiming pose: drawn facing the aim, strafing */
        fa.foot = 1;
        fa.seen = S.frame + 1;
        pal_fa_seen(1);
        if (fa.n++ % 600 == 0)
            pal_log("free aim: on foot (frame, angle << 16 | fire)", S.frame, (u32)(u16)fa.w << 16 | y[0x49]);
    }
    GuestCtx *j = &rt_jump;
    for (int k = 0; k < 12; k++)
        j->r[k] = c->r[k];                    /* before the stack words below: c->r[] lies right under c->sp */
    j->r[12] = 0;
    u32 sp = c->sp - 24;                      /* push {r3, r4, r5, r6, r7, lr} */
    ((u32 *)sp)[0] = r3;
    ((u32 *)sp)[1] = r4;
    ((u32 *)sp)[2] = r5;
    ((u32 *)sp)[3] = r6;
    ((u32 *)sp)[4] = r7;
    ((u32 *)sp)[5] = lr;
    sp -= 0x88;                               /* sub sp, #0x88 */
    ((u32 *)sp)[3] = out;                     /* str r2, [sp, #0xc] */
    wr32(out, 0);                             /* str r3 (0), [r2] */
    j->sp = sp;
    j->r[3] = out;                            /* ldr r3, [sp, #0xc] */
    j->lr = lr;
    j->pc = 0x02034C10u | 1;
    j->flags = 0;                             /* the cmp at 0x02034C1A sets them */
    j->vI = S.vI;
    c->jump = 1;
    return 0;
}

/* HandleFixedCannon of cPlayerInVehicle (Thumb, 0x02077058, right after HandleDriveBy):
 * push {r3, r4, r5, lr}; r4 = [r1]; r5 = r2; cmp r4, #0; beq 0x0207706E; r0 = r4 - done here.  Free aim in a
 * vehicle: the Rhino's turret (+0x5C2, relative to the hull) / the police boat's (+0x504, mirrored) turn to the
 * crosshair; other vehicles in the game's manual drive-by get the aim angle and no target snapping. */
#define TANK_VT          0x0216A72Cu
#define PBOAT_VT         0x0216969Cu
static u32 h_fixed_cannon(HleCall *c)
{
    u32 r3 = c->r[3], r4 = c->r[4], r5 = c->r[5], lr = c->lr, out = c->r[2];
    u32 ped = rd32(c->r[1]), i = rd32(PLAYER_INDEX);
    int me = i < 8 && ped && ped == rd32(PLAYER_TABLE + 4 * i);
    u32 veh = me ? player_vehicle() : 0;
    if (veh && fa_mode_now() > 0) {
        u32 vt = rd32(veh), yk = rd32(out);
        s16 hull = hdg16((s16)rd16(veh + 0x22), (s16)rd16(veh + 0x24));
        fa_steer(rd32(ped + rd32(UPDCAM_LIT)), hull, 1);
        fa.foot = 0;
        fa.seen = S.frame + 1;
        pal_fa_seen(2);
        if (vt == TANK_VT) {
            s16 cur = (s16)rd16(veh + 0x5C2);
            s32 d = (s16)(fa.w - hull - cur);
            d = d > 0x400 ? 0x400 : d < -0x400 ? -0x400 : d;
            wr16(veh + 0x5C2, (u16)(cur + d));
            wr16(veh + 0x5C0, 0);                             /* no re-centring */
        } else if (vt == PBOAT_VT && !(game_ptr(rd32(veh + 0x500)) && rd32(rd32(veh + 0x500)))) {
            s16 cur = (s16)rd16(veh + 0x504);
            s32 d = (s16)(hull - fa.w - cur);
            d = d > 0x38E ? 0x38E : d < -0x38E ? -0x38E : d;
            wr16(veh + 0x504, (u16)(cur + d));
        } else if ((rd32(veh + 0x3D0) & 4) && !(rd16(ped + PL_FLAGS2) & 0x800) && !(yk & 3) &&
                   yk >= 0x01FF8000u && yk < 0x02800000u - 0x100u) {
            wr16(yk + 0x1E, (u16)fa.w);
            *(volatile u8 *)(yk + 0x9A) = 1;
            *(volatile u8 *)(yk + 0x7E) = 1;
        }
        if (fa.n++ % 600 == 0)
            pal_log("free aim: vehicle (vtable, angle << 16 | frame low)", vt, (u32)(u16)fa.w << 16 | (S.frame & 0xFFFF));
    }
    GuestCtx *j = &rt_jump;
    for (int k = 0; k < 12; k++)
        j->r[k] = c->r[k];
    j->r[12] = 0;
    u32 sp = c->sp - 16;                      /* push {r3, r4, r5, lr} */
    ((u32 *)sp)[0] = r3;
    ((u32 *)sp)[1] = r4;
    ((u32 *)sp)[2] = r5;
    ((u32 *)sp)[3] = lr;
    j->sp = sp;
    j->lr = lr;
    j->r[4] = ped;
    j->r[5] = out;
    if (ped) {
        j->r[0] = ped;
        j->pc = 0x02077064u | 1;
    } else {
        j->pc = 0x0207706Eu | 1;
    }
    j->flags = 0;                             /* 0x02077064.. / 0x0207706E set them before use */
    j->vI = S.vI;
    c->jump = 1;
    return 0;
}

/* cGame::Render 0x0201EF06 (ldr r0, =CCollision; bl CCollision::Render (bx lr); ldr r0, =0x027E06F4; ldr r0, [r0]),
 * after cWorld::Render and the camera's Set: the crosshair point (the game's line test) and its projection */
/* a world point (1/4096 m) to clip space: [P 1] x view (4x3, +0x60) x projection (4x4, +0x20); 0 = behind */
static int xh_project(u32 cam, const s32 *p, float *cx, float *cy, float *cw)
{
    s64 e[4];
    for (int k = 0; k < 3; k++) {
        s64 v = 0;
        for (int r = 0; r < 3; r++)
            v += (s64)p[r] * (s32)rd32(cam + 0x60 + 12 * r + 4 * k);
        e[k] = (v >> 12) + (s32)rd32(cam + 0x84 + 4 * k);
    }
    e[3] = 0x1000;
    s64 cl[4];
    for (int k = 0; k < 4; k++) {
        s64 v = 0;
        for (int r = 0; r < 4; r++)
            v += e[r] * (s32)rd32(cam + 0x20 + 16 * r + 4 * k);
        cl[k] = v >> 12;
    }
    *cx = (float)cl[0] / 4096.f;
    *cy = (float)cl[1] / 4096.f;
    *cw = (float)cl[3] / 4096.f;
    return *cw > 0.05f;
}

typedef u32 (*GetLineFn)(u32 coll, const s32 *seg, u32 mask);
static u32 h_xhair(HleCall *c)
{
    int on = 0;
    float cx = 0, cy = 0, cw = 0;
    u32 i = rd32(PLAYER_INDEX), pl = i < 8 ? rd32(PLAYER_TABLE + 4 * i) : 0;
    if (fa_mode_now() == 0)
        fa.have = 0;
    {   /* test43/44: the sniper scope = the player's active camera is cSniperCam (vtable 0x021628B4, its ctor
         * 0x020C791C); told at every game picture (here: cGame::Render, after the camera's Set) */
        u32 scam = game_ptr(pl) ? rd32(pl + rd32(UPDCAM_LIT)) : 0;
        pal_scope(game_ptr(scam) && rd32(scam) == 0x021628B4u);
    }
    if (fa.have && fa.seen && S.frame + 1 - fa.seen < 8 && game_ptr(pl) && !*(volatile u8 *)(pl + PLAYER_CUTSCENE)) {
        u32 veh = fa.foot ? 0 : player_vehicle(), org = veh ? veh + 0x30 : pl + 0x30;
        s32 dist = (s32)(((s64)(veh ? FA_DIST_CAR : FA_DIST_FOOT) * (fa.r ? fa.r : 0x1000)) >> 12), dx = sin12((u16)fa.w), dy = cos12((u16)fa.w);
        s32 seg[6], p[3];
        seg[0] = (s32)rd32(org);
        seg[1] = (s32)rd32(org + 4);
        seg[2] = (s32)rd32(org + 8) + 0x1000;                 /* chest height, 1 m */
        seg[3] = seg[0] + (s32)(((s64)dx * dist) >> 12);
        seg[4] = seg[1] + (s32)(((s64)dy * dist) >> 12);
        seg[5] = seg[2];
        p[0] = seg[3];
        p[1] = seg[4];
        p[2] = seg[5];
        if (((GetLineFn)(GETLINE | 1u))(CCOLL, seg, XH_MASK) && rd32(CCOLL + 8)) {
            u32 r = rd32(CCOLL);                              /* the nearest hit: record +4/+8/+0xC */
            p[0] = (s32)rd32(r + 4) - (dx >> 2);              /* a quarter metre back from the wall */
            p[1] = (s32)rd32(r + 8) - (dy >> 2);
            p[2] = (s32)rd32(r + 0xC);
        }
        u32 cam = rd32(pl + rd32(UPDCAM_LIT));
        if (game_ptr(cam)) {
            on = xh_project(cam, p, &cx, &cy, &cw);
            /* test37: 15 m towards the camera can be below the picture: then pulled in along the line from the
             * chest until it is on the screen (it still shows the direction the shots go) */
            if (on && (cy < -0.88f * cw || cy > 0.88f * cw || cx < -0.95f * cw || cx > 0.95f * cw)) {
                s32 q[3];
                int lo = 0x260, hi = 0x1000;                  /* share of the way from the chest, 1/4096 */
                for (int it = 0; it < 7; it++) {
                    int mid = (lo + hi) / 2;
                    for (int k = 0; k < 3; k++)
                        q[k] = seg[k] + (s32)(((s64)(p[k] - seg[k]) * mid) >> 12);
                    float x, y, w;
                    if (xh_project(cam, q, &x, &y, &w) && y >= -0.88f * w && y <= 0.88f * w && x >= -0.95f * w &&
                        x <= 0.95f * w)
                        lo = mid;
                    else
                        hi = mid;
                }
                for (int k = 0; k < 3; k++)
                    q[k] = seg[k] + (s32)(((s64)(p[k] - seg[k]) * lo) >> 12);
                on = xh_project(cam, q, &cx, &cy, &cw);
            }
        }
    }
    pal_xhair(on, cx, cy, cw);
    GuestCtx *j = &rt_jump;
    for (int k = 0; k < 12; k++)
        j->r[k] = c->r[k];
    j->r[12] = 0;
    j->r[0] = i;
    j->sp = c->sp;
    j->lr = c->lr;
    j->pc = 0x0201EF10u | 1;
    j->flags = 0;
    j->vI = S.vI;
    c->jump = 1;
    return 0;
}

#define X(fn, ...) fn,
static const HleFn hle_table[] = {
#include "rt_hle.def"
};
#undef X

/* debugging aid: the last HLE calls (which SDK functions the game is calling when it seems to stand still) */
#define X(fn, ...) #fn,
static const char *const hle_names[] = {
#include "rt_hle.def"
};
#undef X
u32 rt_dbg_ring[64][2];                      /* {HLE id, return address}, rt_dbg_pos = number of calls so far */
u32 rt_dbg_pos;
const char *rt_dbg_name(u32 id)
{
    return id < sizeof hle_names / sizeof hle_names[0] ? hle_names[id] : "?";
}

u8 hle_stack[0x10000] __attribute__((aligned(8)));
static u8 armi_pool_mem[ARMI_BLOCKS * ARMI_BLOCK_SIZE] __attribute__((aligned(8)));   /* interpreter host stacks */   /* C stack of hle_enter (switched to in rt_asm.S) */
static int hle_busy;

/* Debug aid: where was a divider / square root register written behind the model's back?  Checked at every SDK
 * call and at every entry into an interpreted function; reports the two check points the write lies between. */
u32 rt_dbg_armi_calls;                       /* entries into interpreted functions (statistics) */
u64 rt_dbg_armi_ticks;                       /* time spent in interpreted functions, in pal_ticks() units */

/* outermost interpreter activations only (a guest thread switch inside one makes this slightly off) */
static int armi_depth;
static u64 armi_t0;
void armi_time_hook(int enter)
{
    if (enter) {
        if (armi_depth++ == 0)
            armi_t0 = pal_ticks();
    } else if (armi_depth > 0 && --armi_depth == 0) {
        rt_dbg_armi_ticks += pal_ticks() - armi_t0;
    }
}

/* rt_dbg_armi_ticks plus the open part of an activation that has not ended yet.  An activation is added only when
 * it ends, and one can stay open across a VBlank wait (an interpreted function that calls native code that calls
 * the SDK's wait): the port's stall lines (rt_3ds.c) take the difference of two of these, so only the time between
 * them counts (test28: with rt_dbg_armi_ticks alone 23 of 116 emulator stall lines had "armi" longer than the
 * whole stretch, 14 of them with no ROM read).  Same thread as the interpreter (the game thread). */
u64 rt_dbg_armi_now(void)
{
    return rt_dbg_armi_ticks + (armi_depth > 0 ? pal_ticks() - armi_t0 : 0);
}

void armi_entry_hook(u32 what, u32 lr)
{
    static u32 nrep, prev_what, prev_lr;
    if (code_pending_len)                     /* code the game patched after its IC_InvalidateRange call */
        code_pending_check();
    if (what < 0xFFFF0000u)
        rt_dbg_armi_calls++;
    if (nrep < 40 && (IO(0x290) != S.divsh[4] || IO(0x294) != S.divsh[5] || IO(0x298) != S.divsh[6] ||
                      IO(0x2B8) != S.divsh[14] || IO(0x2BC) != S.divsh[15])) {
        nrep++;
        pal_log("native divider write after point", prev_what, prev_lr);
        pal_log("                 and before point", what, lr);
        for (u32 o = 0x280; o < 0x2C0; o += 4)
            if (!((o >= 0x2A0 && o < 0x2B0) || o == 0x2B4))
                S.divsh[(o - 0x280) >> 2] = IO(o);
    }
    prev_what = what;
    prev_lr = lr;
}

u64 hle_enter(u32 *frame, const HleDesc *d, u32 sp)
{
    if (hle_busy)
        armi_fatal("HLE entered while another HLE call is active", frame[12], d->id);
    hle_busy = 1;
    HleCall c;
    c.r = frame;
    c.lr = frame[12];
    c.sp = sp;
    c.jump = 0;
    armi_entry_hook(0xFFFF0000u | d->id, c.lr);
    rt_dbg_ring[rt_dbg_pos & 63][0] = d->id;
    rt_dbg_ring[rt_dbg_pos++ & 63][1] = c.lr;
    u32 ret = hle_table[d->id](&c);
    if (!c.jump) {
        poll_time();
        c.jump = irq_try(&c, ret);
    }
    hle_busy = 0;
    return ((u64)c.jump << 32) | ret;
}

/* ---- startup -------------------------------------------------------------------------------------------------- */
extern void armi_common_entry(void);
extern void hle_common_entry(void);
extern void rt_enter_guest(const GuestCtx *ctx);

void rt_boot(const RtLoadInfo *li)
{
    /* the stubs in the guest address space jump to the runtime entry points: fill those words in */
    const u32 *fx = (const u32 *)li->fixups;
    for (u32 i = 0; i < li->nfixups; i++) {
        u32 addr = fx[2 * i], kind = fx[2 * i + 1];
        *(u32 *)addr = kind == 0 ? (u32)armi_common_entry : (u32)hle_common_entry;
    }
    armi_cfg.funcs = (ArmiFunc *)li->funcs;
    armi_cfg.nfuncs = li->nfuncs;
    armi_cfg.shadow_mem = (u8 *)li->shadow_mem;
    armi_cfg.shadow_flags = (u8 *)li->shadow_flags;
    armi_cfg.entry_bits = (u8 *)li->entry_bits;
    armi_index();
    {   /* overlay functions (mkimg.py OVL_FUNCS); a snapshot may already hold a loaded overlay */
        const u32 *ot = (const u32 *)RT_OVL_TAB;
        ovl_n = ot[0] <= 64 ? ot[0] : 0;
        ovl_f = (OvlFunc *)(ot + 1);
        for (u32 i = 0; i < ovl_n; i++)
            if (ovl_f[i].idx >= armi_cfg.nfuncs || ovl_f[i].size < 12)
                ovl_n = 0;
        ovl_refresh(ARMI_RAM_BASE, ARMI_RAM_SIZE);
    }
    armi_pool_init(armi_pool_mem, sizeof armi_pool_mem);
    pal_code_written(RT_TRAMP_BASE, RT_TRAMP_SIZE);
    S.next_vblank = pal_ticks() + ARM9_CYCLES_PER_FRAME;
    S.keys = 0x3FF;
    S.extkeys = 0x7F;
    xy_publish();
    if (li->resume) {
        S.ime = IO(0x208) & 1;
        S.ie = IO(0x210);
        S.ifl = li->ifl;
        S.dispstat = IO16(0x004) & 0xFFF8;
        S.frame = rd32(VBLANK_COUNTER);
        S.backup_type = li->backup_type;
        for (int i = 0; i < 7; i++)
            S.vramcnt[i] = *(volatile u8 *)(IO_BASE + 0x240 + i);
        S.vramcnt[7] = *(volatile u8 *)(IO_BASE + 0x248);
        S.vramcnt[8] = *(volatile u8 *)(IO_BASE + 0x249);
        rt_jump = li->start;
        S.vI = li->start.vI;
        if (li->has_irq_ctx) {
            S.irq_ctx = li->irq_ctx;
            S.in_irq = 1;
        }
        rt_enter_guest(&rt_jump);
    }
    GuestCtx x;
    for (int i = 0; i < 13; i++)
        x.r[i] = 0;
    x.sp = li->entry_sp;
    x.lr = 0;
    x.pc = li->entry_pc;
    x.flags = 0;
    x.vI = 0;
    rt_jump = x;
    rt_enter_guest(&rt_jump);
}
