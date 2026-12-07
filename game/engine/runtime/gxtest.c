/* gxtest.c - Unicorn check of gxc.c / gxtex.c against the Python reference (tools/gxcheck.py).
 * The host puts a GX log ((kind, value) pairs; kind 0xFFFF = GXFIFO word, otherwise a command port offset) in
 * memory and calls gxtest_main; after every SWAP_BUFFERS the frame goes to the host with swi 0xFE0001. */
#include "gxc.h"
#include "gxtex.h"

static void host_frame(const GxFrame *f)
{
    register const GxFrame *r0 __asm__("r0") = f;
    __asm__ volatile("swi 0xFE0001" : : "r"(r0) : "memory");
}

void gxtest_main(const u32 *log, u32 npairs)
{
    gx_init();
    u32 swaps = gx_swap_count();
    for (u32 i = 0; i < npairs; i++) {
        u32 k = log[2 * i], v = log[2 * i + 1];
        if (k == 0xFFFF)
            gx_fifo(v);
        else
            gx_port(k, v);
        if (gx_swap_count() != swaps) {
            swaps = gx_swap_count();
            host_frame(gx_frame());
        }
    }
    __asm__ volatile("swi 0xFE0000");
}

/* texture decode for the host: mem = GxMem, then the RGBA output */
void gxtest_tex(const GxMem *m, u32 param, u32 pltt, u8 *out)
{
    gx_decode_texture(m, param, pltt, out);
    __asm__ volatile("swi 0xFE0000");
}

/* soft-float build only: the console build uses the VFP square root */
float sqrtf(float x)
{
    if (!(x > 0.f))
        return 0.f;
    float r = x > 1.f ? x : 1.f;
    for (int i = 0; i < 40; i++)
        r = 0.5f * (r + x / r);
    return r;
}

void *memset(void *d, int c, unsigned n)
{
    u8 *p = d;
    while (n--)
        *p++ = (u8)c;
    return d;
}

void *memcpy(void *d, const void *s, unsigned n)
{
    u8 *p = d;
    const u8 *q = s;
    while (n--)
        *p++ = *q++;
    return d;
}
