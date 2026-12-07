/* c2dtest.c - Unicorn check of the 3DS port's 2D compositor (port3ds/source/compose2d.c) against tools/compose.py
 * (tools/c2dcheck.py).  The host places a machine snapshot at the DS addresses and calls c2dtest_main. */
#include "video.h"

void *memset(void *d, int c, unsigned n)
{
    unsigned char *p = d;
    while (n--)
        *p++ = (unsigned char)c;
    return d;
}

/* out: under (256*192*4), over (256*192*4), then the Screen2D struct */
void c2dtest_main(int eng, u8 *under, u8 *over, Screen2D *info)
{
    c2d_render(eng, under, over, info);
    __asm__ volatile("swi 0xFE0000");
}

void c2dtest_texmem(GxMem *m)
{
    vram_tex_mem(m);
    __asm__ volatile("swi 0xFE0000");
}
