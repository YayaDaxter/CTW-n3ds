/* gxcheck_pack.c - Mac-side check of hdcars.bin: every list through the port's own geometry engine (gxc.c):
 * triangles in the atlas state (= the strip triangles make_pack.py reports), the colour kept from the instance
 * (PLTT_BASE 0x123 | the model's atlas id << 16), and the state after the tail the port appends (the DS list's TEXIMAGE_PARAM:
 * atlas off, texture as the DS).  Build and run from gta_ctw/:
 *   cc -O1 -w -I game/engine/runtime -o /tmp/gxcheck_pack tools/hdcars/gxcheck_pack.c && /tmp/gxcheck_pack hdcars.bin */
#include "gxc.c"
#include <stdio.h>
#include <string.h>
static void w1(u32 c, u32 p) { u32 b[2] = {c, p}; gx_fifo_words(b, 2); }
int main(int argc, char **argv)
{
    FILE *f = fopen(argv[1], "rb"); static unsigned char d[1 << 21]; size_t n = fread(d, 1, sizeof d, f); fclose(f);
    u32 nm = *(u32 *)(d + 8), na = *(u32 *)(d + 12), p = 24 + na * (4 + 8192); int bad = 0;
    gx_init();
    for (u32 i = 0; i < nm; i++) {
        char name[13]; memcpy(name, d + p + 28, 12); name[12] = 0;
        u32 nw = *(u32 *)(d + p + 40); const u32 *w = (const u32 *)(d + p + 44);
        u32 aid = *(unsigned short *)(d + p + 24);   /* the model's atlas (one per paint index) */
        /* matrices: projection identity, position = scale 1/16, stored into the stack slots the list restores */
        w1(0x10, 0); w1(0x15, 0); w1(0x10, 2); w1(0x15, 0);
        { u32 b[4] = {0x1B, 256, 256, 256}; gx_fifo_words(b, 4); }
        for (u32 k = 0; k < 31; k++) w1(0x13, k);
        w1(0x29, 0x001F00C0);                       /* both faces, alpha 31 */
        w1(0x2B, 0x123);                            /* the instance's colour */
        gx_fifo_words(w, nw);
        w1(0x2A, 0x4DB30000);                       /* the tail the port appends (the DS list's TEXIMAGE_PARAM) */
        { u32 b[5] = {0x2340, 0, 0, 0, 0}; gx_fifo_words(b, 5); }   /* BEGIN tris + one vertex: state after the tail */
        u32 t3[8] = {0x00002323, 0x00100000, 0, 0x00000010, 0, 0x41, 0, 0};
        gx_fifo_words(t3, 6);
        w1(0x50, 0);
        const GxFrame *fr = gx_frame();
        int atl = 0, other = 0, last_ok = 0;
        for (int t = 0; t < fr->ntris; t++) {
            const GxState *s = &fr->states[fr->state_of[t]];
            if (s->pltt == (0x123 | aid << 16) && s->tex == 0x4E430000u) atl++; else other++;
        }
        if (fr->ntris) { const GxState *s = &fr->states[fr->state_of[fr->ntris - 1]]; last_ok = s->pltt == 0x123 && s->tex == 0x4DB30000u; }
        printf("%-12s words %5lu: triangles %d (atlas %lu state %d, after the tail %d, state reset %s)\n", name, (unsigned long)nw,
               fr->ntris, (unsigned long)aid, atl, other, last_ok ? "ok" : "BAD");
        bad |= !last_ok || other != 1;
        p += 44 + 4 * nw;
    }
    printf("%s\n", bad ? "FAILED" : "all ok");
    return bad;
}
