/* gxtex.c - DS texture formats -> RGBA8, and the PICA200 texture layout; gx_decode_pica: both in one pass. */
#include "gxtex.h"

static inline u32 pal_at(const GxMem *m, u32 byte_off)
{
    byte_off &= 0x1FFFE;
    const u16 *p = (const u16 *)m->pal[byte_off >> 14];
    return p ? p[(byte_off & 0x3FFF) >> 1] : 0;
}

static inline u32 tex_byte(const GxMem *m, u32 addr)
{
    const u8 *s = m->tex[(addr >> 17) & 3];
    return s ? s[addr & 0x1FFFF] : 0;
}

static inline u32 tex_half(const GxMem *m, u32 addr)
{
    const u8 *s = m->tex[(addr >> 17) & 3];
    return s ? *(const u16 *)(s + (addr & 0x1FFFE)) : 0;
}

static inline void put555(u8 *o, u32 c, u32 a)
{
    u32 r = c & 31, g = (c >> 5) & 31, b = (c >> 10) & 31;
    o[0] = (u8)((r << 3) | (r >> 2));
    o[1] = (u8)((g << 3) | (g >> 2));
    o[2] = (u8)((b << 3) | (b >> 2));
    o[3] = (u8)a;
}

void gx_decode_texture(const GxMem *m, u32 param, u32 pltt_base, u8 *out)
{
    u32 fmt = (param >> 26) & 7;
    u32 w = 8u << ((param >> 20) & 7), h = 8u << ((param >> 23) & 7);
    u32 addr = (param & 0xFFFF) * 8;
    u32 n = w * h;
    for (u32 i = 0; i < n * 4; i++)
        out[i] = 0;
    if (fmt == 0)
        return;
    if (fmt == 7) {                                         /* direct colour */
        for (u32 i = 0; i < n; i++) {
            u32 d = tex_half(m, addr + i * 2);
            put555(out + i * 4, d, (d & 0x8000) ? 255 : 0);
        }
    } else if (fmt == 2 || fmt == 3 || fmt == 4) {          /* 2/4/8 bit palette */
        u32 bpp = fmt == 2 ? 2 : (fmt == 3 ? 4 : 8);
        u32 base = pltt_base * (fmt == 2 ? 8 : 16);
        int t0 = (param >> 29) & 1;
        for (u32 i = 0; i < n; i++) {
            u32 idx;
            if (bpp == 8)
                idx = tex_byte(m, addr + i);
            else if (bpp == 4)
                idx = (tex_byte(m, addr + (i >> 1)) >> ((i & 1) * 4)) & 15;
            else
                idx = (tex_byte(m, addr + (i >> 2)) >> ((i & 3) * 2)) & 3;
            put555(out + i * 4, pal_at(m, base + idx * 2), (t0 && idx == 0) ? 0 : 255);
        }
    } else if (fmt == 1 || fmt == 6) {                      /* A3I5 / A5I3 */
        for (u32 i = 0; i < n; i++) {
            u32 raw = tex_byte(m, addr + i), idx, alpha;
            if (fmt == 1) {
                idx = raw & 31;
                u32 a = raw >> 5;
                alpha = (a * 4 + a / 2) * 255 / 31;
            } else {
                idx = raw & 7;
                alpha = (raw >> 3) * 255 / 31;
            }
            put555(out + i * 4, pal_at(m, pltt_base * 16 + idx * 2), alpha);
        }
    } else if (fmt == 5) {                                  /* 4x4 compressed */
        u32 bw = w / 4, bh = h / 4;
        /* index data in slot 1: texels in slot 0 -> 0x20000 + addr/2, texels in slot 2 -> 0x30000 + (addr-0x40000)/2
         * (was +0x40000: slot 3, empty - a 4x4 texture in slot 2 decoded from zeros) */
        u32 info_addr = 0x20000 + ((addr & 0x1FFFF) >> 1) + (addr >= 0x40000 ? 0x10000 : 0);
        for (u32 by = 0; by < bh; by++) {
            for (u32 bx = 0; bx < bw; bx++) {
                u32 blk = by * bw + bx;
                u32 pi = tex_half(m, info_addr + blk * 2);
                u32 po = pltt_base * 16 + (pi & 0x3FFF) * 4;
                u32 mode = pi >> 14;
                u32 p0 = pal_at(m, po), p1 = pal_at(m, po + 2), p2 = pal_at(m, po + 4), p3 = pal_at(m, po + 6);
                u32 pc[4] = {p0, p1, p2, p3};
                int col[4][3];
                for (int k = 0; k < 4; k++) {
                    col[k][0] = pc[k] & 31;
                    col[k][1] = (pc[k] >> 5) & 31;
                    col[k][2] = (pc[k] >> 10) & 31;
                }
                int pal4[4][3];
                int has3 = 1;
                for (int k = 0; k < 3; k++) {
                    pal4[0][k] = col[0][k];
                    pal4[1][k] = col[1][k];
                }
                if (mode == 0) {
                    for (int k = 0; k < 3; k++)
                        pal4[2][k] = col[2][k];
                    has3 = 0;
                } else if (mode == 1) {
                    for (int k = 0; k < 3; k++)
                        pal4[2][k] = (col[0][k] + col[1][k]) / 2;
                    has3 = 0;
                } else if (mode == 2) {
                    for (int k = 0; k < 3; k++) {
                        pal4[2][k] = col[2][k];
                        pal4[3][k] = col[3][k];
                    }
                } else {
                    for (int k = 0; k < 3; k++) {
                        pal4[2][k] = (col[0][k] * 5 + col[1][k] * 3) / 8;
                        pal4[3][k] = (col[0][k] * 3 + col[1][k] * 5) / 8;
                    }
                }
                for (u32 ty = 0; ty < 4; ty++) {
                    u32 row = tex_byte(m, addr + blk * 4 + ty);
                    for (u32 tx = 0; tx < 4; tx++) {
                        u32 k = (row >> (2 * tx)) & 3;
                        u8 *px = out + ((by * 4 + ty) * w + bx * 4 + tx) * 4;
                        if (k == 3 && !has3) {
                            px[0] = px[1] = px[2] = px[3] = 0;
                        } else {
                            u32 r = (u32)pal4[k][0], g = (u32)pal4[k][1], b = (u32)pal4[k][2];
                            px[0] = (u8)((r << 3) | (r >> 2));
                            px[1] = (u8)((g << 3) | (g >> 2));
                            px[2] = (u8)((b << 3) | (b >> 2));
                            px[3] = 255;
                        }
                    }
                }
            }
        }
    }
}

/* RGBA8 (row 0 on top) -> PICA200 RGBA8: 8x8 Morton tiles, rows counted from the bottom, bytes A,B,G,R. */
void gx_swizzle_pica(const u8 *rgba, u32 w, u32 h, u8 *out)
{
    for (u32 y = 0; y < h; y++) {
        u32 ty = h - 1 - y;
        for (u32 x = 0; x < w; x++) {
            u32 m = (x & 1) | ((ty & 1) << 1) | ((x & 2) << 1) | ((ty & 2) << 2) | ((x & 4) << 2) | ((ty & 4) << 3);
            u32 idx = (ty >> 3) * w * 8 + (x >> 3) * 64 + m;
            const u8 *s = rgba + (y * w + x) * 4;
            u8 *d = out + idx * 4;
            d[0] = s[3];
            d[1] = s[2];
            d[2] = s[1];
            d[3] = s[0];
        }
    }
}

/* ---- gx_decode_pica: DS texture -> PICA200 texture in one pass (test28) ----------------------------------------
 * The path above decodes into a 4 MB scratch buffer (zero-filled first, RGBA8) and then reorders every texel into
 * the PICA's tiles: on the console the rewrites of animated textures ("redo") took 11-17 ms per heavy second in
 * test27.  This writes each texel once, straight to its place in the tile order.
 * Formats 2, 3, 4 (palette), 5 (4x4) and 7 (direct) carry 5-bit colour and 1-bit alpha (0 or 255 above), so
 * they go out as RGBA5551 - half the bytes, and lossless: the PICA widens a 5-bit channel to 8 bits as
 * (c << 3) | (c >> 2), exactly put555 above, and the 1-bit alpha to 0 / 255.  The 4x4 mixes (c0 + c1) / 2 and
 * (5 c0 + 3 c1) / 8 are computed in 5 bits above as well, and a transparent 4x4 texel is 0,0,0,0 = 5551 zero.
 * A3I5 (1) and A5I3 (6) have 3 / 5-bit alpha and stay RGBA8.  tools/gxtex_test.c checks both paths bit for bit.
 * Texel layout (both): 8x8 tiles, tile rows from the bottom of the picture, Morton order inside a tile. */
static const u8 mx8[8] = {0, 1, 4, 5, 16, 17, 20, 21};       /* Morton offset of column x & 7 */
static const u8 my8[8] = {0, 2, 8, 10, 32, 34, 40, 42};      /* ... of row (counted from the bottom) & 7 */
static const u32 zero_row[512];                              /* a row of a missing bank (w 1024 x 16 bits) */

static inline u32 c5551(u32 c, u32 a)                        /* DS BGR555 -> PICA RGBA5551 */
{
    return (c & 31) << 11 | ((c >> 5) & 31) << 6 | ((c >> 10) & 31) << 1 | a;
}

static inline u32 c8888(u32 c, u32 a)                        /* DS BGR555 -> PICA RGBA8 word (bytes A,B,G,R) */
{
    u32 r = c & 31, g = (c >> 5) & 31, b = (c >> 10) & 31;
    return a | ((b << 3) | (b >> 2)) << 8 | ((g << 3) | (g >> 2)) << 16 | ((r << 3) | (r >> 2)) << 24;
}

/* the source row of DS row y as one pointer, or NULL when it crosses from one bank into the next (then that tile
 * row is read texel by texel, like gx_decode_texture) */
static inline const u8 *src_row(const GxMem *m, u32 a, u32 len)
{
    u32 off = a & 0x1FFFF;
    if (off + len > 0x20000)
        return 0;
    const u8 *s = m->tex[(a >> 17) & 3];
    return s ? s + off : (const u8 *)zero_row;
}

/* texel x of a row of 'bpp' bits, read through the slot lookup (rows that cross a bank) */
static inline u32 slow_idx(const GxMem *m, u32 a, u32 x, u32 bpp)
{
    if (bpp == 8)
        return tex_byte(m, a + x);
    if (bpp == 4)
        return (tex_byte(m, a + (x >> 1)) >> ((x & 1) * 4)) & 15;
    if (bpp == 2)
        return (tex_byte(m, a + (x >> 2)) >> ((x & 3) * 2)) & 3;
    return tex_half(m, a + x * 2);
}

/* the 8 texels x = 8 xt .. 8 xt + 7 of a fast row, as indices into lut (or direct colours) - one macro per depth */
#define PUT8(d, v0, v1, v2, v3, v4, v5, v6, v7) \
    ((d)[0] = (v0), (d)[1] = (v1), (d)[4] = (v2), (d)[5] = (v3), (d)[16] = (v4), (d)[17] = (v5), (d)[20] = (v6), (d)[21] = (v7))

/* palette / A3I5 / A5I3 / direct colour: per tile row, per tile, per texel row */
#define TILE_LOOP(T, lut16, BPP)                                                                                     \
    for (u32 tr = 0; tr < h / 8; tr++) {                                                                             \
        const u8 *rp[8];                                                                                             \
        u32 ra[8], fast = 1;                                                                                         \
        for (u32 j = 0; j < 8; j++) {                                                                                \
            ra[j] = addr + (h - 1 - (tr * 8 + j)) * rowb;                                                            \
            rp[j] = src_row(m, ra[j], rowb);                                                                         \
            fast &= rp[j] != 0;                                                                                      \
        }                                                                                                            \
        T *tile = out + tr * w * 8;                                                                                  \
        if (fast) {                                                                                                  \
            for (u32 xt = 0; xt < w / 8; xt++, tile += 64)                                                           \
                for (u32 j = 0; j < 8; j++) {                                                                        \
                    T *d = tile + my8[j];                                                                            \
                    ROW8_##BPP(rp[j], xt, lut16, d);                                                                 \
                }                                                                                                    \
        } else {                                                                                                     \
            for (u32 xt = 0; xt < w / 8; xt++, tile += 64)                                                           \
                for (u32 j = 0; j < 8; j++)                                                                          \
                    for (u32 k = 0; k < 8; k++)                                                                      \
                        tile[my8[j] + mx8[k]] = SLOW_##BPP(slow_idx(m, ra[j], xt * 8 + k, BPP), lut16);              \
        }                                                                                                            \
    }

#define ROW8_2(s, xt, L, d) do { u32 v = ((const u16 *)(s))[xt];                                                    \
        PUT8(d, L[v & 3], L[(v >> 2) & 3], L[(v >> 4) & 3], L[(v >> 6) & 3], L[(v >> 8) & 3], L[(v >> 10) & 3],    \
             L[(v >> 12) & 3], L[v >> 14]); } while (0)
#define ROW8_4(s, xt, L, d) do { u32 v = ((const u32 *)(s))[xt];                                                    \
        PUT8(d, L[v & 15], L[(v >> 4) & 15], L[(v >> 8) & 15], L[(v >> 12) & 15], L[(v >> 16) & 15],                \
             L[(v >> 20) & 15], L[(v >> 24) & 15], L[v >> 28]); } while (0)
#define ROW8_8(s, xt, L, d) do { u32 v = ((const u32 *)(s))[xt * 2], u = ((const u32 *)(s))[xt * 2 + 1];           \
        PUT8(d, L[v & 255], L[(v >> 8) & 255], L[(v >> 16) & 255], L[v >> 24], L[u & 255], L[(u >> 8) & 255],       \
             L[(u >> 16) & 255], L[u >> 24]); } while (0)
#define D16(c) (((c) & 31) << 11 | (((c) >> 5) & 31) << 6 | (((c) >> 10) & 31) << 1 | (c) >> 15)
#define ROW8_16(s, xt, L, d) do { const u32 *q = (const u32 *)(s) + xt * 4;                                         \
        u32 v0 = q[0], v1 = q[1], v2 = q[2], v3 = q[3];                                                              \
        PUT8(d, D16(v0 & 0xFFFF), D16(v0 >> 16), D16(v1 & 0xFFFF), D16(v1 >> 16), D16(v2 & 0xFFFF), D16(v2 >> 16),  \
             D16(v3 & 0xFFFF), D16(v3 >> 16)); } while (0)
#define SLOW_2(i, L) L[i]
#define SLOW_4(i, L) L[i]
#define SLOW_8(i, L) L[i]
#define SLOW_16(i, L) D16(i)

static void dec_pal16(const GxMem *m, u32 param, u32 pltt_base, u16 *out, u32 w, u32 h, u32 addr, u32 fmt)
{
    u16 lut[256];
    u32 bpp = fmt == 2 ? 2 : (fmt == 3 ? 4 : 8);
    u32 base = pltt_base * (fmt == 2 ? 8 : 16);
    int t0 = (param >> 29) & 1;
    for (u32 i = 0; i < (1u << bpp); i++)
        lut[i] = (u16)c5551(pal_at(m, base + i * 2), (t0 && i == 0) ? 0 : 1);
    u32 rowb = w * bpp / 8;
    if (bpp == 2) {
        TILE_LOOP(u16, lut, 2)
    } else if (bpp == 4) {
        TILE_LOOP(u16, lut, 4)
    } else {
        TILE_LOOP(u16, lut, 8)
    }
}

static void dec_direct16(const GxMem *m, u16 *out, u32 w, u32 h, u32 addr)
{
    u32 rowb = w * 2;
    TILE_LOOP(u16, 0, 16)
}

static void dec_alpha32(const GxMem *m, u32 pltt_base, u32 *out, u32 w, u32 h, u32 addr, u32 fmt)
{
    /* the 256 texel bytes from 32 / 8 colours and 8 / 32 alpha levels (computed per byte, the table cost more than
     * an 8x8 texture: Unicorn, 176 instructions per texel) */
    u32 lut[256], col[32], alp[32];
    u32 ib = fmt == 1 ? 5 : 3, ncol = 1u << ib;
    for (u32 i = 0; i < ncol; i++)
        col[i] = c8888(pal_at(m, pltt_base * 16 + i * 2), 0);
    for (u32 a = 0; a < (256u >> ib); a++)
        alp[a] = fmt == 1 ? (a * 4 + a / 2) * 255 / 31 : a * 255 / 31;
    for (u32 raw = 0; raw < 256; raw++)
        lut[raw] = col[raw & (ncol - 1)] | alp[raw >> ib];
    u32 rowb = w;
    TILE_LOOP(u32, lut, 8)
}

static void dec_4x4(const GxMem *m, u32 pltt_base, u16 *out, u32 w, u32 h, u32 addr)
{
    static const u8 mx4[4] = {0, 1, 4, 5}, my4[4] = {10, 8, 2, 0};    /* my4[r]: DS row r of a block, from the top */
    u32 bw = w / 4, bh = h / 4;
    u32 info_addr = 0x20000 + ((addr & 0x1FFFF) >> 1) + (addr >= 0x40000 ? 0x10000 : 0);
    for (u32 by = 0; by < bh; by++) {
        u32 tyb = h - 4 - by * 4;                        /* the block's lowest row, counted from the bottom */
        u16 *brow = out + (tyb >> 3) * w * 8 + ((tyb & 4) << 3);
        for (u32 bx = 0; bx < bw; bx++) {
            u32 blk = by * bw + bx;
            u32 pi = tex_half(m, info_addr + blk * 2);
            u32 po = pltt_base * 16 + (pi & 0x3FFF) * 4;
            u32 mode = pi >> 14;
            u32 p0 = pal_at(m, po), p1 = pal_at(m, po + 2);
            u32 c[4];
            c[0] = c5551(p0, 1);
            c[1] = c5551(p1, 1);
            if (mode == 0 || mode == 2) {
                c[2] = c5551(pal_at(m, po + 4), 1);
                c[3] = mode == 2 ? c5551(pal_at(m, po + 6), 1) : 0;
            } else {
                u32 r0 = p0 & 31, g0 = (p0 >> 5) & 31, b0 = (p0 >> 10) & 31;
                u32 r1 = p1 & 31, g1 = (p1 >> 5) & 31, b1 = (p1 >> 10) & 31;
                if (mode == 1) {
                    c[2] = ((r0 + r1) / 2) << 11 | ((g0 + g1) / 2) << 6 | ((b0 + b1) / 2) << 1 | 1;
                    c[3] = 0;
                } else {
                    c[2] = ((r0 * 5 + r1 * 3) / 8) << 11 | ((g0 * 5 + g1 * 3) / 8) << 6 | ((b0 * 5 + b1 * 3) / 8) << 1 | 1;
                    c[3] = ((r0 * 3 + r1 * 5) / 8) << 11 | ((g0 * 3 + g1 * 5) / 8) << 6 | ((b0 * 3 + b1 * 5) / 8) << 1 | 1;
                }
            }
            /* the 4 row bytes of the block: one aligned word, always inside one bank (addr is 8-aligned) */
            u32 ta = addr + blk * 4;
            const u8 *s = m->tex[(ta >> 17) & 3];
            u32 rows = s ? *(const u32 *)(s + (ta & 0x1FFFC)) : 0;
            u16 *d = brow + (bx >> 1) * 64 + ((bx & 1) << 4);
            for (u32 r = 0; r < 4; r++, rows >>= 8) {
                u16 *dr = d + my4[r];
                dr[mx4[0]] = (u16)c[rows & 3];
                dr[mx4[1]] = (u16)c[(rows >> 2) & 3];
                dr[mx4[2]] = (u16)c[(rows >> 4) & 3];
                dr[mx4[3]] = (u16)c[(rows >> 6) & 3];
            }
        }
    }
}

int gx_decode_pica(const GxMem *m, u32 param, u32 pltt_base, void *out)
{
    u32 fmt = (param >> 26) & 7;
    u32 w = 8u << ((param >> 20) & 7), h = 8u << ((param >> 23) & 7);
    u32 addr = (param & 0xFFFF) * 8;
    if (fmt == 2 || fmt == 3 || fmt == 4)
        dec_pal16(m, param, pltt_base, out, w, h, addr, fmt);
    else if (fmt == 7)
        dec_direct16(m, out, w, h, addr);
    else if (fmt == 5)
        dec_4x4(m, pltt_base, out, w, h, addr);
    else if (fmt == 1 || fmt == 6)
        dec_alpha32(m, pltt_base, out, w, h, addr, fmt);
    else {                                                   /* no texture: transparent, as gx_decode_texture */
        u32 *o = out;
        for (u32 i = 0; i < w * h; i++)
            o[i] = 0;
    }
    return gx_pica_bytes(fmt);
}
