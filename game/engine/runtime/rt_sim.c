/* rt_sim.c - platform services when the runtime runs inside the Unicorn test harness (tools/boot.py, CTW_RT=1):
 * every service is a host call (SWI 0xFE00xx) that boot.py answers. */
#include "rt.h"

#define HC(id) (0xFE0000 | (id))

#define HOST3(id, a, b, c, out0, out1)                                                                  \
    do {                                                                                                \
        register u32 r0 asm("r0") = (a);                                                                \
        register u32 r1 asm("r1") = (b);                                                                \
        register u32 r2 asm("r2") = (c);                                                                \
        asm volatile("swi %3" : "+r"(r0), "+r"(r1) : "r"(r2), "i"(HC(id)) : "memory", "r3", "ip", "lr", "cc"); \
        (out0) = r0;                                                                                    \
        (out1) = r1;                                                                                    \
    } while (0)

void *memcpy(void *d, const void *s, unsigned n)
{
    unsigned char *dd = d;
    const unsigned char *ss = s;
    while (n--)
        *dd++ = *ss++;
    return d;
}

void armi_fatal(const char *what, u32 pc, u32 opcode)
{
    register u32 r0 asm("r0") = (u32)what;
    register u32 r1 asm("r1") = pc;
    register u32 r2 asm("r2") = opcode;
    asm volatile(".inst 0xe7f000f0" :: "r"(r0), "r"(r1), "r"(r2));   /* udf: boot.py reports r0-r2 */
    for (;;) {}
}

#define DEF_CALL(NAME, ID)                                                                              \
    static u32 NAME(u32 a, u32 b, u32 c, u32 *hi)                                                       \
    {                                                                                                   \
        u32 o0, o1;                                                                                     \
        HOST3(ID, a, b, c, o0, o1);                                                                     \
        if (hi)                                                                                         \
            *hi = o1;                                                                                   \
        return o0;                                                                                      \
    }

DEF_CALL(hc_ticks, 1)
DEF_CALL(hc_idle, 2)
DEF_CALL(hc_present, 3)
DEF_CALL(hc_keys, 4)
DEF_CALL(hc_extkeys, 5)
DEF_CALL(hc_touch, 6)
DEF_CALL(hc_rom_read, 7)
DEF_CALL(hc_save_read, 8)
DEF_CALL(hc_save_write, 9)
DEF_CALL(hc_vram_remap, 10)
DEF_CALL(hc_gx_fifo, 11)
DEF_CALL(hc_gx_port, 12)
DEF_CALL(hc_log, 13)
DEF_CALL(hc_code_written, 14)
DEF_CALL(hc_rtc, 15)
DEF_CALL(hc_gx_block, 16)
DEF_CALL(hc_radio_step, 17)

u64 pal_ticks(void)
{
    u32 hi;
    u32 lo = hc_ticks(0, 0, 0, &hi);
    return ((u64)hi << 32) | lo;
}

void pal_idle(u64 until) { hc_idle((u32)until, (u32)(until >> 32), 0, 0); }
void pal_present(void) { hc_present(0, 0, 0, 0); }
u32 pal_keys(void) { return hc_keys(0, 0, 0, 0); }
u32 pal_extkeys(void) { return hc_extkeys(0, 0, 0, 0); }

int pal_touch(u32 *x, u32 *y)
{
    u32 v = hc_touch(0, 0, 0, 0);
    *x = (v >> 8) & 0xFF;
    *y = (v >> 16) & 0xFF;
    return v & 1;
}

void pal_rom_read(u32 src, void *dst, u32 len) { hc_rom_read(src, (u32)dst, len, 0); }
void pal_save_read(u32 off, void *dst, u32 len) { hc_save_read(off, (u32)dst, len, 0); }
void pal_save_write(u32 off, const void *src, u32 len) { hc_save_write(off, (u32)src, len, 0); }
void pal_vram_remap(void) { hc_vram_remap(0, 0, 0, 0); }
void pal_gx_fifo(u32 w) { hc_gx_fifo(w, 0, 0, 0); }
void pal_gx_fifo_block(const u32 *words, u32 count) { hc_gx_block((u32)words, count, 0, 0); }
void pal_gx_port(u32 off, u32 w) { hc_gx_port(off, w, 0, 0); }
void pal_log(const char *msg, u32 a, u32 b) { hc_log((u32)msg, a, b, 0); }
void pal_code_written(u32 addr, u32 len) { hc_code_written(addr, len, 0, 0); }
u32 pal_rtc(u32 what) { return hc_rtc(what, 0, 0, 0); }
void pal_ipc_send(u32 word) { (void)word; }
void pal_vblank_done(void) {}
int pal_snd_alarm(u32 *arg) { (void)arg; return 0; }
int pal_radio_step(int dir, u32 index, u32 vehicle) { return (int)hc_radio_step((u32)dir, index, vehicle, 0); }
int pal_cam_turn(s32 *cos16, s32 *sin16) { (void)cos16; (void)sin16; return 0; }   /* no C-stick in the harness */
float pal_cam_angle(void) { return 0; }
s32 pal_cam_yaw16(void) { return 0; }
int pal_cam_mode(void) { return 0; }
void pal_cam_reset(const char *why) { (void)why; }
int pal_walk_analog16(s32 *a16) { (void)a16; return 0; }
int pal_cam_release(void) { return 0; }
void pal_aim_state(int on) { (void)on; }
int pal_aim_take(s32 *a16, int *step) { (void)a16; (void)step; return 0; }
int pal_driveby_dir(int bike) { (void)bike; return -1; }
int pal_radio_tap(void) { return 0; }
void pal_car_seen(int in) { (void)in; }
void pal_scope(int on) { (void)on; }
int pal_fa_mode(void) { return 0; }
int pal_fa_stick(s32 *a16, s32 *mag) { (void)a16; (void)mag; return 0; }
int pal_fa_fire(void) { return 0; }
float pal_aim_speed(void) { return 1.f; }
void pal_fa_seen(int where) { (void)where; }
void pal_xhair(int on, float x, float y, float w) { (void)on; (void)x; (void)y; (void)w; }
int pal_vehicle_radio(u32 veh, u32 model, u32 cur, int pending) { (void)veh; (void)model; (void)cur; (void)pending; return -1; }

extern void rt_boot(const RtLoadInfo *li);

/* the harness puts an RtLoadInfo at a fixed address and starts execution here */
void rt_sim_main(void)
{
    rt_boot((const RtLoadInfo *)0x10F00000u);
    for (;;) {}
}
