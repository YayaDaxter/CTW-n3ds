/* gxtex_test.c - host check of the one-pass texture decoder gx_decode_pica (runtime/gxtex.c, test28) against the
 * verified two-step path gx_decode_texture + gx_swizzle_pica (RGBA8).  The RGBA5551 output is widened back to
 * RGBA8 the way the PICA200 does it (5 bits: (c << 3) | (c >> 2), alpha bit: 0 / 255) and must be identical byte
 * for byte; RGBA8 output (A3I5, A5I3) must be identical as it is.  The new output buffer is filled with two
 * different patterns before two decodes, so a texel the new path forgets to write is found as well.
 *
 *   clang -O2 -Wall -o gxtex_test game/engine/tools/gxtex_test.c
 *   ./gxtex_test [rounds] [file.vram [params.txt]] ...
 *
 * Random VRAM: every format 0-7, every size 8..1024 x 8..1024, the colour-0 flag, random upper bits (repeat, flip,
 * texcoord mode), random and edge addresses (textures that cross a bank, wrap past slot 3, missing banks).
 * Real VRAM: a .vram file (16 bytes VRAMCNT, then banks A-I at their sizes; scratch/snapdump.py makes them from the
 * simulator snapshots); its slots are assigned like compose2d.c vram_track; params.txt: "TEXPARAM PLTT" lines (hex),
 * the texture set-ups the console traces showed; without it random set-ups on the real memory. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "../runtime/gxtex.c"

static u8 *old_lin, *old_tiled, *new_out, *new_wide;
static u32 rng = 12345;
static u32 rnd(void)
{
    rng ^= rng << 13;
    rng ^= rng >> 17;
    rng ^= rng << 5;
    return rng;
}

static long n_cases, n_bad, n_texels;
static double t_old, t_new;
static long per_fmt[8];

static double now(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec * 1e-9;
}

static int check(const GxMem *m, u32 tp, u32 pb, const char *what)
{
    u32 fmt = (tp >> 26) & 7, w = 8u << ((tp >> 20) & 7), h = 8u << ((tp >> 23) & 7), n = w * h;
    double t0 = now();
    gx_decode_texture(m, tp, pb, old_lin);
    gx_swizzle_pica(old_lin, w, h, old_tiled);
    double t1 = now();
    int bad = 0;
    for (int pass = 0; pass < 2; pass++) {
        memset(new_out, pass ? 0x5A : 0xA5, n * 4);
        double t2 = now();
        int bpp = gx_decode_pica(m, tp, pb, new_out);
        double t3 = now();
        if (pass == 0) { t_old += t1 - t0; t_new += t3 - t2; }
        if (bpp != gx_pica_bytes(fmt)) { bad = 1; break; }
        const u8 *cmp = new_out;
        if (bpp == 2) {
            const u16 *s = (const u16 *)new_out;
            for (u32 i = 0; i < n; i++) {
                u32 v = s[i], r = v >> 11, g = (v >> 6) & 31, b = (v >> 1) & 31;
                new_wide[i * 4 + 0] = (v & 1) ? 255 : 0;
                new_wide[i * 4 + 1] = (u8)((b << 3) | (b >> 2));
                new_wide[i * 4 + 2] = (u8)((g << 3) | (g >> 2));
                new_wide[i * 4 + 3] = (u8)((r << 3) | (r >> 2));
            }
            cmp = new_wide;
        }
        if (memcmp(cmp, old_tiled, n * 4) != 0) {
            u32 i = 0;
            while (cmp[i] == old_tiled[i]) i++;
            if (n_bad < 20)
                printf("MISMATCH %s: tex %08X pltt %04X fmt %u %ux%u pass %d: first texel %u old %02X%02X%02X%02X new %02X%02X%02X%02X\n",
                       what, tp, pb, fmt, w, h, pass, i / 4, old_tiled[i & ~3u], old_tiled[(i & ~3u) + 1],
                       old_tiled[(i & ~3u) + 2], old_tiled[(i & ~3u) + 3], cmp[i & ~3u], cmp[(i & ~3u) + 1],
                       cmp[(i & ~3u) + 2], cmp[(i & ~3u) + 3]);
            bad = 1;
            break;
        }
    }
    n_cases++;
    n_texels += n;
    per_fmt[fmt]++;
    n_bad += bad;
    return !bad;
}

static u8 *slots_tex[4], *slots_pal[8];

static void random_mem(GxMem *m, int holes)
{
    for (int k = 0; k < 4; k++) {
        for (u32 i = 0; i < 0x20000 / 4; i++)
            ((u32 *)slots_tex[k])[i] = rnd();
        m->tex[k] = (holes && (rnd() & 3) == 0) ? 0 : slots_tex[k];
    }
    for (int k = 0; k < 8; k++) {
        for (u32 i = 0; i < 0x4000 / 4; i++)
            ((u32 *)slots_pal[k])[i] = rnd();
        m->pal[k] = (holes && (rnd() & 3) == 0) ? 0 : slots_pal[k];
    }
}

static u32 rand_param(u32 fmt, u32 sw, u32 sh)
{
    static const u32 edge[] = {0, 1, 0x3FFF, 0x3FFE, 0x4000, 0x7FFF, 0x8000, 0xBFFF, 0xC000, 0xFFFF, 0xFFFE, 0xFF00};
    u32 a = (rnd() & 1) ? rnd() & 0xFFFF : edge[rnd() % (sizeof edge / sizeof edge[0])];
    return (rnd() & 0xC00F0000u) | (fmt << 26) | (sh << 23) | (sw << 20) | ((rnd() & 1) << 29) | a;
}

static u32 rand_pltt(void)
{
    u32 r = rnd();
    return (r & 3) == 0 ? (rnd() & 0xFFFF) : (rnd() & 0x1FFF);   /* also values past 13 bits: pal_at wraps them */
}

/* .vram file: VRAMCNT A-I (16 bytes, I at 9 as in hw_snap), then the banks.  Slots as in compose2d.c vram_track
 * (the simulator keeps the data at the LCDC address, so an LCDC bank keeps no slot here; the port remembers the
 * slot of the bank's last texture assignment - not known from one snapshot) */
static u8 *bank_data[9];
static int load_vram(const char *path, GxMem *m)
{
    static const u32 sizes[9] = {0x20000, 0x20000, 0x20000, 0x20000, 0x10000, 0x4000, 0x4000, 0x8000, 0x4000};
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    u8 vc[16];
    int ok = fread(vc, 1, 16, f) == 16;
    for (int b = 0; b < 9 && ok; b++) {
        free(bank_data[b]);
        bank_data[b] = malloc(sizes[b]);
        ok = fread(bank_data[b], 1, sizes[b], f) == sizes[b];
    }
    fclose(f);
    if (!ok) return 0;
    memset(m, 0, sizeof *m);
    static const int fg_slot[4] = {0, 1, 4, 5};
    for (int b = 0; b < 7; b++) {
        u32 c = vc[b];
        if (!(c & 0x80) || (c & 7) != 3)
            continue;
        u32 ofs = (c >> 3) & 3;
        if (b < 4)
            m->tex[ofs] = bank_data[b];
        else if (b == 4)
            for (int k = 0; k < 4; k++) m->pal[k] = bank_data[4] + 0x4000 * k;
        else
            m->pal[fg_slot[ofs]] = bank_data[b];
    }
    printf("%s: VRAMCNT %02X %02X %02X %02X %02X %02X %02X; tex slots %d%d%d%d pal slots %d%d%d%d%d%d%d%d\n", path,
           vc[0], vc[1], vc[2], vc[3], vc[4], vc[5], vc[6], !!m->tex[0], !!m->tex[1], !!m->tex[2], !!m->tex[3],
           !!m->pal[0], !!m->pal[1], !!m->pal[2], !!m->pal[3], !!m->pal[4], !!m->pal[5], !!m->pal[6], !!m->pal[7]);
    return 1;
}

int main(int argc, char **argv)
{
    int rounds = argc > 1 ? atoi(argv[1]) : 3;
    old_lin = malloc(1024 * 1024 * 4);
    old_tiled = malloc(1024 * 1024 * 4);
    new_out = malloc(1024 * 1024 * 4);
    new_wide = malloc(1024 * 1024 * 4);
    for (int k = 0; k < 4; k++) slots_tex[k] = malloc(0x20000);
    for (int k = 0; k < 8; k++) slots_pal[k] = malloc(0x4000);
    GxMem m;
    /* random VRAM: every format and size, several set-ups each; big textures fewer times */
    for (int r = 0; r < rounds; r++) {
        random_mem(&m, r & 1);
        for (u32 fmt = 0; fmt < 8; fmt++)
            for (u32 sw = 0; sw < 8; sw++)
                for (u32 sh = 0; sh < 8; sh++) {
                    int reps = sw + sh >= 12 ? 1 : sw + sh >= 9 ? 3 : 12;
                    for (int i = 0; i < reps; i++)
                        check(&m, rand_param(fmt, sw, sh), rand_pltt(), r & 1 ? "random, missing banks" : "random");
                }
    }
    printf("random VRAM: %ld cases (per format 0-7: %ld %ld %ld %ld %ld %ld %ld %ld), %ld bad\n", n_cases, per_fmt[0],
           per_fmt[1], per_fmt[2], per_fmt[3], per_fmt[4], per_fmt[5], per_fmt[6], per_fmt[7], n_bad);
    /* real VRAM */
    for (int a = 2; a < argc; a++) {
        if (!strstr(argv[a], ".vram"))
            continue;
        if (!load_vram(argv[a], &m)) { printf("%s: cannot read\n", argv[a]); n_bad++; continue; }
        long c0 = n_cases, b0 = n_bad;
        const char *pl = a + 1 < argc && strstr(argv[a + 1], ".txt") ? argv[a + 1] : 0;
        if (pl) {
            FILE *f = fopen(pl, "r");
            unsigned tp, pb;
            while (f && fscanf(f, "%x %x", &tp, &pb) == 2)
                check(&m, tp, pb, "real");
            if (f) fclose(f);
        }
        for (u32 fmt = 1; fmt < 8; fmt++)            /* every format on the real memory too */
            for (u32 sw = 0; sw < 6; sw++)
                for (u32 sh = 0; sh < 6; sh++)
                    for (int i = 0; i < 6; i++)
                        check(&m, rand_param(fmt, sw, sh), rand_pltt(), "real, random set-up");
        printf("  %ld cases, %ld bad\n", n_cases - c0, n_bad - b0);
    }
    printf("total %ld cases, %ld texels, %ld bad; host time old %.1f ms, new %.1f ms (%.2fx)\n", n_cases, n_texels,
           n_bad, t_old * 1e3, t_new * 1e3, t_old / (t_new > 0 ? t_new : 1));
    return n_bad != 0;
}
