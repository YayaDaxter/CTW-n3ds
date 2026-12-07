/* rt.h - the native runtime that surrounds the unmodified DS ARM9 game code.
 *
 * The game runs natively (user mode).  Functions of the DS SDK that need privileged CPU features or hardware
 * the 3DS does not have are replaced by C handlers (HLE); functions that touch side-effect hardware registers
 * run in the armi interpreter.  Everything the runtime needs from the platform (3DS or the Unicorn test
 * harness) is declared in the "platform" section. */
#ifndef RT_H
#define RT_H

#include "armi.h"

/* ---- guest address space ------------------------------------------------------------------------------------ */
#define RT_TRAMP_BASE   0x02400000u      /* stubs, descriptors: right behind the 4 MB main RAM */
#define RT_TRAMP_SIZE   0x00100000u
#define RT_SLOTS        (RT_TRAMP_BASE)  /* runtime entry points that stubs jump through (filled at start) */
#define IO_BASE         0x04000000u
#define IO(off)         (*(volatile u32 *)(IO_BASE + (off)))
#define IO16(off)       (*(volatile u16 *)(IO_BASE + (off)))
#define IRQ_STACK_TOP   0x027E3FC0u
#define IRQ_HANDLER_PTR 0x027E3FFCu      /* DTCM word the SDK keeps its IRQ handler in */
#define VBLANK_COUNTER  0x027FFC3Cu
#define ARM9_CYCLES_PER_FRAME 1120380u   /* 67.03 MHz / 59.83 Hz */
#define TICKS_PER_FRAME 560190u          /* the SDK tick runs at 33.51 MHz */

/* ---- saved guest context --------------------------------------------------------------------------------------- */
typedef struct GuestCtx {
    u32 r[13];
    u32 sp, lr, pc;       /* pc bit 0 = Thumb */
    u32 flags;            /* NZCV in bits 31..28 (informational) */
    u32 vI;               /* virtual CPSR I bit: 0x80 = interrupts masked */
} GuestCtx;

/* ---- HLE ------------------------------------------------------------------------------------------------------ */
typedef struct HleCall {
    u32 *r;               /* r0..r11 of the guest at the call (r[0] is overwritten by the return value) */
    u32 lr;               /* return address (bit 0 = Thumb) */
    u32 sp;               /* guest sp at the call (stack arguments start here) */
    int jump;             /* set by the handler when it fills rt_jump instead of returning */
} HleCall;

typedef u32 (*HleFn)(HleCall *c);

typedef struct HleDesc {  /* in guest memory: written by the image builder */
    u32 id;
    u32 name_hash;
} HleDesc;

extern GuestCtx rt_jump;  /* where to continue when HleCall.jump is set */

/* ---- runtime API ---------------------------------------------------------------------------------------------- */
typedef struct RtLoadInfo {           /* what the loader (3DS or test harness) hands over after the image is in place */
    u32 entry_pc, entry_sp;
    u32 funcs, nfuncs;                /* ArmiFunc table (in guest memory) */
    u32 shadow_mem, shadow_flags, entry_bits;   /* host buffers for the interpreter */
    u32 fixups, nfixups;              /* (guest address, kind) pairs: stub words that need runtime entry points */
    /* continuing a saved machine (test harness only) */
    u32 resume;                       /* 1: start from 'start' and the interrupt state below instead of the entry point */
    GuestCtx start;
    u32 has_irq_ctx;
    GuestCtx irq_ctx;
    u32 ifl, backup_type;
} RtLoadInfo;

void rt_boot(const RtLoadInfo *li);   /* starts the game; does not return */
void rt_bug_mark(int n);              /* the menu's "Mark a bug" (test37): where we are, into the log */
void rt_vblank_event(void);           /* a frame boundary: counters, VBlank interrupt, presentation */
void rt_save_log_flush(void);         /* test48: the game has stopped - the open save burst / save job into the log */

/* ---- platform ------------------------------------------------------------------------------------------------- */
u64 pal_ticks(void);                  /* monotonic time in ARM9 cycles (67.03 MHz) */
void pal_idle(u64 until);             /* the guest has nothing to run: wait until the frame boundary at time 'until' */
void pal_present(void);               /* a frame boundary: show the picture the hardware state describes */
u32 pal_keys(void);                   /* DS KEYINPUT bits, 0 = pressed (10 bits) */
u32 pal_extkeys(void);                /* EXTKEYIN bits (X, Y, pen, hinge), 0 = pressed */
int pal_touch(u32 *x, u32 *y);        /* 1 and the position (0..255, 0..191) while the screen is touched */
void pal_rom_read(u32 src, void *dst, u32 len);
void pal_save_read(u32 off, void *dst, u32 len);
void pal_save_write(u32 off, const void *src, u32 len);
void pal_vram_remap(void);            /* VRAMCNT changed */
void pal_gx_fifo(u32 word);
void pal_gx_fifo_block(const u32 *words, u32 count);
void pal_gx_port(u32 off, u32 word);
void pal_log(const char *msg, u32 a, u32 b);
void pal_code_written(u32 addr, u32 len);   /* instruction cache must see new code */
u32 pal_rtc(u32 what);                /* 0..: date/time fields */
void pal_vblank_done(void);           /* the game's VBlank handler has run (its texture uploads are done) */
extern u32 rt_code_lo, rt_code_hi;   /* where overlay code is loaded (reads elsewhere need no I-cache flush) */
void pal_ipc_send(u32 word);          /* a word for the second processor (IPC FIFO): the sound commands */
int pal_snd_alarm(u32 *arg);          /* 1 and the argument while a sound alarm is due */
/* The player pressed "next station" (dir > 0) / "previous station" (dir < 0) in a car whose station index is
 * 'index' (0..4 stations, 5 off); 'vehicle' identifies the car (0: no car with a radio, or the game will ignore
 * the press - the answer must be 0).  1 = the platform moved among its extra radio stations and the game's own
 * station function must not run; 0 = run the game's function as usual. */
int pal_radio_step(int dir, u32 index, u32 vehicle);
/* The camera turn the player asks for (C-stick, test30): 1 and its cosine / sine (1.0 = 0x10000; the sine is
 * positive for "turn the view to the right") while the picture is to be turned, 0 = no turn (off, stick at rest). */
int pal_cam_turn(s32 *cos16, s32 *sin16);
float pal_cam_angle(void);                 /* the view turn in radians */
s32 pal_cam_yaw16(void);                   /* test32: the view turn in the game's 16-bit angle */
int pal_cam_mode(void);                    /* 0 off, 1 peek, 2 lock, 3 lock+sync; negative = only the picture turns (test31 way) */
void pal_cam_reset(const char *why);       /* the game took the camera over: the turn is dropped */
int pal_walk_analog16(s32 *a16);           /* test32: 1 and the circle pad's walking angle (360-degree walking) */
int pal_cam_release(void);                 /* test33 lock+sync: 1 = the stick let go, the turn dropped (the game goes on) */
void pal_aim_state(int on);                /* test33: the player is aiming (locked on) in this update */
int pal_aim_take(s32 *a16, int *step);     /* test34: a target request: 1 and the C-stick angle (0 up, clockwise), step = the same way again */
int pal_driveby_dir(int bike);             /* test33: the drive-by window to use (0 left, 1 forward, 2 right), -1 = the DS way */
int pal_radio_tap(void);
void pal_car_seen(int in);
void pal_scope(int on);                   /* test43: the sniper camera is the active one (cCamera::Set) */
int pal_fa_mode(void);                     /* test35 free aim: 0 off, 1 crosshair round the player, 2 with the camera */
int pal_fa_stick(s32 *a16, s32 *mag);      /* 1 while the C-stick is pushed: its screen angle and how far (0..4096) */
float pal_aim_speed(void);                 /* the menu's aim speed (1 = test38), test38 */
int pal_fa_fire(void);                     /* the fire button of free aim is held */
void pal_fa_seen(int where);               /* 1 on foot, 2 in a vehicle: free aim worked this update */
void pal_xhair(int on, float x, float y, float w);   /* the crosshair in the DS clip space, for render.c */                   /* test34: the player is in a car this update (h_driveby) */                   /* test33: 1 = ZL was tapped: the next station */
int pal_vehicle_radio(u32 veh, u32 model, u32 cur, int pending);   /* test33: the station byte for the player's car, -1 = leave */

/* debugging: ring of the last 64 HLE calls {id, return address}; rt_dbg_pos counts all calls */
extern u32 rt_dbg_ring[64][2];
extern u32 rt_dbg_pos;
const char *rt_dbg_name(u32 id);
extern u64 rt_dbg_armi_ticks;       /* time in interpreted functions (pal_ticks units) */
u64 rt_dbg_armi_now(void);          /* the same with the open part of a running activation (test28) */
extern u32 armi_steps;              /* interpreted instructions so far */
extern u32 rt_dbg_armi_calls;       /* entries into interpreted functions so far */
extern u32 rt_dbg_vcount[4];        /* VCOUNT reads: in an interrupt handler on lines 192..212 / other lines, outside handlers ditto */

#endif
