/* compose2d.c - software renderer for the two DS 2D engines (C port of tools/compose.py, plus the split of engine A
 * into the planes below and above the 3D layer).  Supported: text BGs (4/8 bpp, extended palettes), sprites
 * (normal, flipped, affine / double size, 4/8 bpp, extended palettes), affine and extended BGs (rotated / scaled
 * tile maps and bitmaps: the radar), windows 0 and 1, alpha blending (BLDCNT mode 1 and translucent sprites),
 * brightness effects, backdrop, master brightness.
 * Not yet: the sprite window, bitmap sprites, mosaic, the large 512x1024 bitmap.
 * c2d_render also keeps track of the 8x8 tiles it draws on: the next picture only clears those, and the renderer
 * only looks at tiles that may have changed (see "what is known about a plane"). */
#include <string.h>
#include "video.h"

typedef int8_t s8;
typedef int16_t s16;
typedef int32_t s32;

/* The compositor works on a snapshot of the small hardware state (display registers, palettes, sprite table)
 * taken by the game thread at the frame boundary: it may run on another core while the game already prepares
 * the next frame.  The VRAM itself (tiles, maps) is read live, like the DS display reads it. */
HwSnap hw_snap;
#define IOP(o) ((o) < 0x1000u ? hw_snap.io_a + (o) : hw_snap.io_b + ((o) - 0x1000u))
#define IO16(o) (*(const u16 *)IOP(o))
#define IO32(o) (*(const u32 *)IOP(o))
#define PAL (hw_snap.pal)
#define OAM (hw_snap.oam)

void hw_snapshot(void)
{
    vram_track();
    memcpy(hw_snap.io_a, (const void *)0x04000000u, sizeof hw_snap.io_a);
    memcpy(hw_snap.io_b, (const void *)0x04001000u, sizeof hw_snap.io_b);
    memcpy(hw_snap.vramcnt, (const void *)0x04000240u, sizeof hw_snap.vramcnt);
    hw_snap.powcnt = *(volatile u16 *)0x04000304u;
    hw_snap.clear_color = *(volatile u32 *)0x04000350u;
    memcpy(hw_snap.pal, (const void *)0x05000000u, sizeof hw_snap.pal);
    memcpy(hw_snap.oam, (const void *)0x07000000u, sizeof hw_snap.oam);
}

/* LCDC address of a bank.  Deliberately not a table: indexed by a value read from IO, GCC folded a table into a
 * pointer with a huge negative bias (0xF0xxxxxx), which the 3DSX relocation format cannot express (the top
 * nibble is the relocation sub-type), so Azahar refused the file and the console loader would corrupt it. */
static inline u32 lcdc_bank(int b)
{
    if (b < 4) return 0x06800000u + 0x20000u * (u32)b;
    switch (b) {
    case 4: return 0x06880000u;
    case 5: return 0x06890000u;
    case 6: return 0x06894000u;
    case 7: return 0x06898000u;
    default: return 0x068A0000u;
    }
}
#define lcdc_addr_of(b) lcdc_bank(b)

static inline u32 vramcnt_live(int bank)              /* game thread only */
{
    return *(volatile u8 *)(0x04000240u + (bank < 7 ? bank : bank + 1));
}

static inline u32 vramcnt(int bank)                   /* as of the snapshot */
{
    return hw_snap.vramcnt[bank < 7 ? bank : bank + 1];
}

/* ---- VRAM bank lookups ---------------------------------------------------------------------------------------- */
/* Which bank backs which texture / texture-palette slot.  The game switches a bank to LCDC mode while it loads
 * textures into it and back to texture mode afterwards; a frame is often drawn in between (the loads are slow
 * here), so the assignment is remembered while the bank is in LCDC mode.  In the fixed-window model the data
 * stays at the bank's LCDC address either way.  Called (game thread) at every VRAMCNT write and at every frame
 * boundary (hw_snapshot). */
static const u8 *slot_tex[4], *slot_pal[8];
static s8 own_tex[4] = {-1, -1, -1, -1}, own_pal[8] = {-1, -1, -1, -1, -1, -1, -1, -1};

void vram_track(void)
{
    static const int fg_slot[4] = {0, 1, 4, 5};
    for (int b = 0; b < 7; b++) {
        u32 c = vramcnt_live(b);
        if (!(c & 0x80))
            continue;                                               /* disabled: keep what was known */
        u32 mst = c & 7, ofs = (c >> 3) & 3;
        if (mst == 0)
            continue;                                               /* LCDC: a texture load is in progress */
        if (b < 4) {
            for (int k = 0; k < 4; k++)
                if (own_tex[k] == b) { own_tex[k] = -1; slot_tex[k] = 0; }
            if (mst == 3) { own_tex[ofs] = (s8)b; slot_tex[ofs] = (const u8 *)lcdc_addr_of(b); }
        } else {
            for (int k = 0; k < 8; k++)
                if (own_pal[k] == b) { own_pal[k] = -1; slot_pal[k] = 0; }
            if (mst == 3 && b == 4) {
                for (int k = 0; k < 4; k++) { own_pal[k] = 4; slot_pal[k] = (const u8 *)(lcdc_addr_of(4) + 0x4000 * k); }
            } else if (mst == 3) {
                own_pal[fg_slot[ofs]] = (s8)b;
                slot_pal[fg_slot[ofs]] = (const u8 *)lcdc_addr_of(b);
            }
        }
    }
}

/* test28 (texture decode causes, render.c): the texture / texture-palette slots whose bank is in LCDC mode right
 * now, i.e. the game is loading into it (vram_track keeps the slot of such a bank); bits 0-3 texture slots, 4-11
 * palette slots.  Called on the render thread: it reads the live VRAMCNT, which can be a moment old on that core -
 * good enough for a statistic, nothing is decided by it. */
u32 vram_tex_loading(void)
{
    u32 mask = 0;
    for (int k = 0; k < 4; k++)
        if (own_tex[k] >= 0 && (vramcnt_live(own_tex[k]) & 0x87) == 0x80)
            mask |= 1u << k;
    for (int k = 0; k < 8; k++)
        if (own_pal[k] >= 0 && (vramcnt_live(own_pal[k]) & 0x87) == 0x80)
            mask |= 16u << k;
    return mask;
}

void vram_tex_mem(GxMem *m)
{
    memset(m, 0, sizeof *m);
    for (int k = 0; k < 4; k++)
        m->tex[k] = slot_tex[k];
    for (int k = 0; k < 8; k++)
        m->pal[k] = slot_pal[k];
}

const u16 *vram_ext_bg(int eng, int slot)
{
    if (eng == 0) {
        u32 e = vramcnt(4);
        if ((e & 0x80) && (e & 7) == 4)
            return (const u16 *)(lcdc_addr_of(4) + 0x2000 * slot);
        for (int b = 5; b <= 6; b++) {
            u32 c = vramcnt(b);
            if ((c & 0x80) && (c & 7) == 4 && (int)((c >> 3) & 1) == slot / 2)
                return (const u16 *)(lcdc_addr_of(b) + 0x2000 * (slot & 1));
        }
        return 0;
    }
    u32 h = vramcnt(7);
    if ((h & 0x80) && (h & 7) == 2)
        return (const u16 *)(lcdc_addr_of(7) + 0x2000 * slot);
    return 0;
}

const u16 *vram_ext_obj(int eng)
{
    if (eng == 0) {
        for (int b = 5; b <= 6; b++) {
            u32 c = vramcnt(b);
            if ((c & 0x80) && (c & 7) == 5)
                return (const u16 *)lcdc_addr_of(b);
        }
        return 0;
    }
    u32 i = vramcnt(8);
    if ((i & 0x80) && (i & 7) == 3)
        return (const u16 *)lcdc_addr_of(8);
    return 0;
}

/* ---- helpers ---------------------------------------------------------------------------------------------- */
static inline u32 rgba555(u32 c)                    /* -> bytes R,G,B,A in a little-endian word */
{
    u32 r = c & 31, g = (c >> 5) & 31, b = (c >> 10) & 31;
    r = (r << 3) | (r >> 2);
    g = (g << 3) | (g >> 2);
    b = (b << 3) | (b >> 2);
    return r | (g << 8) | (b << 16) | 0xFF000000u;
}

typedef struct Engine {
    int eng;
    u32 io, bg_base, bg_mask, obj_base, obj_mask;
    const u16 *pal_bg, *pal_obj;
    u32 dispcnt;
    u32 lut_bg[256], lut_obj[256];                   /* the two 256-colour palettes as RGBA words */
    u32 lut_bg_f[256], lut_obj_f[256];               /* the same with the BLDCNT brightness effect applied */
} Engine;

static inline u8 vram8(u32 base, u32 mask, u32 off) { return *(const u8 *)(base + (off & mask)); }
static inline u16 vram16(u32 base, u32 mask, u32 off) { return *(const u16 *)(base + (off & mask & ~1u)); }
static inline u32 vram32(u32 base, u32 mask, u32 off) { return *(const u32 *)(base + (off & mask & ~3u)); }
static inline u32 fade_px(u32 c, int up, u32 y);

/* Where a layer draws.  The plain case (no window, no blending) writes pixels straight to 'dst'; with 'slow' set
 * every pixel goes through put_px(), which knows the windows and what lies below (one tag per pixel: the layer
 * that owns it, for the DS rule "blend only when the pixel right below belongs to a second-target layer"). */
enum { TAG_OBJ = 4, TAG_BACKDROP = 5, TAG_EMPTY = 6 };   /* 0-3 = BG; EMPTY: nothing on the plane above the 3D yet */
typedef struct Out {
    u32 *dst;
    u32 *touch;              /* per row of 8x8 tiles: the tiles (bit = column) this picture's layers drew on */
    u8 *tag;                 /* NULL: nothing blends this frame */
    const u8 *win;           /* window control byte per pixel (WININ/WINOUT bits), NULL: no windows */
    u32 bit;                 /* this layer's bit in the window control byte */
    u32 id;                  /* this layer's tag */
    int blend;               /* the layer is a first target of BLDCNT alpha blending */
    int slow;
    u32 eva, evb, tgt2;
} Out;

static inline u32 blend_px(u32 top, u32 below, u32 eva, u32 evb)
{
    u32 r = ((top & 0xFF) * eva + (below & 0xFF) * evb) >> 4;
    u32 g = (((top >> 8) & 0xFF) * eva + ((below >> 8) & 0xFF) * evb) >> 4;
    u32 b = (((top >> 16) & 0xFF) * eva + ((below >> 16) & 0xFF) * evb) >> 4;
    if (r > 255) r = 255;
    if (g > 255) g = 255;
    if (b > 255) b = 255;
    return r | (g << 8) | (b << 16) | (below & 0xFF000000u);
}

/* top * eva/16 over the 3D layer, which is not known here: the renderer draws this plane over the 3D with
 * "colour * alpha + 3D * (1 - alpha)", so alpha = 1 - evb/16 and the colour is scaled up to make up for it. */
static inline u32 blend_over_3d(u32 top, u32 eva, u32 evb)
{
    u32 a16 = 16 - evb;
    if (!a16)
        a16 = 1;
    u32 r = (top & 0xFF) * eva / a16, g = ((top >> 8) & 0xFF) * eva / a16, b = ((top >> 16) & 0xFF) * eva / a16;
    if (r > 255) r = 255;
    if (g > 255) g = 255;
    if (b > 255) b = 255;
    return r | (g << 8) | (b << 16) | ((a16 * 255 / 16) << 24);
}

static inline void put_px(const Out *o, u32 i, u32 c, int semi)
{
    if (o->win && !(o->win[i] & o->bit))
        return;
    if (o->tag) {
        if ((semi || o->blend) && (!o->win || (o->win[i] & 0x20))) {
            u32 t = o->tag[i];
            if (t == TAG_EMPTY) {
                if (o->tgt2 & 1)
                    c = blend_over_3d(c, o->eva, o->evb);
            } else if (o->tgt2 & (1u << t)) {
                c = blend_px(c, o->dst[i], o->eva, o->evb);
            }
        }
        o->tag[i] = (u8)o->id;
    }
    o->dst[i] = c;
}

/* ---- runs of a tile row -------------------------------------------------------------------------------------
 * Text BG tiles and plain sprites are drawn one tile row (8 pixels) at a time: 'n' screen pixels from pixel 'p0'
 * of the row (counted from the left on the screen; a flipped row is read from its other end), to 'out' (pixel
 * index 'i' of the plane).  Pixels with palette index 0 are left alone. */
/* With windows but nothing that blends, a run is usually either all inside the layer's window or all outside
 * (the PDA pages scroll text under a header): 0 = draw nothing, 1 = draw it the plain way, 2 = pixel by pixel. */
static inline int run_mode(const Out *o, u32 i, u32 n)
{
    if (!o->slow)
        return 1;
    if (!o->win)
        return 2;
    u32 all = o->bit, any = 0;
    for (u32 k = 0; k < n; k++) {
        all &= o->win[i + k];
        any |= o->win[i + k];
    }
    if (!(any & o->bit))
        return 0;
    return all && !o->tag ? 1 : 2;
}

static inline void run4(const Out *o, u32 *out, u32 i, u32 w, u32 p0, u32 n, int flip, const u32 *pl, int semi)
{
    /* 4 bits per pixel: the row is one word, pixel 0 in the lowest nibble; the loop ends as soon as only
     * transparent pixels are left */
    int plain = run_mode(o, i, n);
    if (!plain)
        return;
    if (plain == 1 && n == 8) {                                      /* a whole row: 3 instructions a pixel */
#define PX4(k, sh) do { u32 v_ = (w >> (sh)) & 15; if (v_) out[k] = pl[v_]; } while (0)
        if (!flip) { PX4(0, 0); PX4(1, 4); PX4(2, 8); PX4(3, 12); PX4(4, 16); PX4(5, 20); PX4(6, 24); PX4(7, 28); }
        else       { PX4(0, 28); PX4(1, 24); PX4(2, 20); PX4(3, 16); PX4(4, 12); PX4(5, 8); PX4(6, 4); PX4(7, 0); }
#undef PX4
        return;
    }
    if (!flip) {
        w >>= p0 * 4;
        if (plain == 1) {
            for (; w && n; n--, out++, w >>= 4)
                if (w & 15)
                    *out = pl[w & 15];
        } else {
            for (; w && n; n--, i++, w >>= 4)
                if (w & 15)
                    put_px(o, i, pl[w & 15], semi);
        }
    } else {
        w <<= p0 * 4;
        if (plain == 1) {
            for (; w && n; n--, out++, w <<= 4)
                if (w >> 28)
                    *out = pl[w >> 28];
        } else {
            for (; w && n; n--, i++, w <<= 4)
                if (w >> 28)
                    put_px(o, i, pl[w >> 28], semi);
        }
    }
}

/* 8 bits per pixel: 'row' = the 8 bytes; 'ext' = the extended palette of this tile / sprite (NULL: lut) */
static inline void run8(const Out *o, u32 *out, u32 i, const u8 *row, u32 p0, u32 n, int flip, const u32 *lut,
                        const u16 *ext, int fade, u32 evy, int semi)
{
    int plain = run_mode(o, i, n);
    if (!plain)
        return;
    if (plain == 1 && !ext) {                                        /* the plain case: 4 instructions a pixel */
#define PX8(k, b) do { u32 idx_ = row[b]; if (idx_) out[k] = lut[idx_]; } while (0)
        if (n == 8) {
            if (!flip) { PX8(0, 0); PX8(1, 1); PX8(2, 2); PX8(3, 3); PX8(4, 4); PX8(5, 5); PX8(6, 6); PX8(7, 7); }
            else       { PX8(0, 7); PX8(1, 6); PX8(2, 5); PX8(3, 4); PX8(4, 3); PX8(5, 2); PX8(6, 1); PX8(7, 0); }
        } else if (!flip) {
            for (u32 k = 0; k < n; k++)
                PX8(k, p0 + k);
        } else {
            for (u32 k = 0; k < n; k++)
                PX8(k, 7 - p0 - k);
        }
#undef PX8
        return;
    }
    for (u32 k = 0; k < n; k++) {
        u32 idx = row[flip ? 7 - p0 - k : p0 + k];
        if (!idx)
            continue;
        u32 c;
        if (ext) {
            c = rgba555(ext[idx]);
            if (fade)
                c = fade_px(c, fade == 2, evy);
        } else {
            c = lut[idx];
        }
        if (plain == 1)
            out[k] = c;
        else
            put_px(o, i + k, c, semi);
    }
}

/* the tile columns x0 >> 3 .. x1 >> 3 as bits (x1 = the last pixel) */
static inline u32 tile_cols(u32 x0, u32 x1)
{
    return (~0u << (x0 >> 3)) & (~0u >> (31 - (x1 >> 3)));
}

/* Text BG i straight onto 'dst' (pixels with palette index 0 are left alone).  One map entry per tile and one or
 * two 32-bit reads per tile row; empty tile rows - most of a HUD layer - are skipped at once.  The first version
 * filled a whole-screen layer pixel by pixel and copied it: 3-4 ms per layer on the console.  Until test26 the
 * map entry and the tile address were worked out again for every pixel row (192 x 33 times per layer, 250 000
 * instructions for a layer with nothing on it); now once per tile, and the rows of a tile are drawn as runs. */
static void text_bg(const Engine *e, int i, const Out *o, int fade, u32 evy)
{
    u32 *dst = o->dst;
    u32 cnt = IO16(e->io + 8 + 2 * i);
    u32 size = cnt >> 14;
    u32 wpx = (size & 1) ? 512 : 256, hpx = (size & 2) ? 512 : 256;
    int bpp8 = (cnt & 0x80) != 0;
    u32 char_off = ((e->dispcnt >> 24) & 7) * 0x10000 * (e->eng == 0) + ((cnt >> 2) & 15) * 0x4000;
    u32 scr_off = ((e->dispcnt >> 27) & 7) * 0x10000 * (e->eng == 0) + ((cnt >> 8) & 31) * 0x800;
    const u16 *ext = 0;
    if (bpp8 && (e->dispcnt & (1u << 30))) {
        int slot = i;
        if (i < 2 && (cnt & 0x2000))
            slot += 2;
        ext = vram_ext_bg(e->eng, slot);
    }
    u32 hofs = IO16(e->io + 0x10 + 4 * i) & 0x1FF, vofs = IO16(e->io + 0x12 + 4 * i) & 0x1FF;
    const u32 *lut = fade ? e->lut_bg_f : e->lut_bg;
    const u8 *vb = (const u8 *)e->bg_base;
    u32 mask = e->bg_mask;
    /* Most of a HUD layer is one empty tile repeated: the tile last seen with all 8 rows empty is not read again
     * (4 bpp: 8 words; 8 bpp: 16 words per map entry otherwise). */
    u32 empty_tile = ~0u;
    for (u32 y0 = 0; y0 < DS_H;) {                               /* the screen rows of one row of tiles */
        u32 my0 = (y0 + vofs) & (hpx - 1);
        u32 rows = 8 - (my0 & 7);
        if (rows > DS_H - y0)
            rows = DS_H - y0;
        u32 map_row = scr_off + ((my0 >> 8) * (wpx >> 8)) * 0x800 + ((my0 & 255) >> 3) * 64;
        for (u32 x = 0; x < DS_W;) {                             /* one map entry per tile */
            u32 mx = (x + hofs) & (wpx - 1);
            u32 ent = vram16(e->bg_base, mask, map_row + (mx >> 8) * 0x800 + ((mx & 255) >> 3) * 2);
            u32 px0 = mx & 7, n = 8 - px0;
            if (n > DS_W - x)
                n = DS_W - x;
            u32 cols = (1u << (x >> 3)) | (1u << ((x + n - 1) >> 3));
            u32 tile = ent & 0x3FF;
            if (tile == empty_tile) {
                x += n;
                continue;
            }
            int hf = (ent & 0x400) != 0;
            /* a tile's rows are 4 or 8 bytes at a multiple of their size: the mask can be applied to the tile's
             * address, a row never wraps around the end of the VRAM window on its own */
            if (!bpp8) {
                const u32 *tp = (const u32 *)(vb + ((char_off + tile * 32) & mask));
                const u32 *pl = lut + ((ent >> 12) << 4);
                if (!(tp[0] | tp[1] | tp[2] | tp[3] | tp[4] | tp[5] | tp[6] | tp[7])) {
                    empty_tile = tile;
                    x += n;
                    continue;
                }
                for (u32 r = 0; r < rows; r++) {
                    u32 ty = (my0 + r) & 7;
                    u32 w = tp[(ent & 0x800) ? 7 - ty : ty];
                    if (!w)
                        continue;
                    u32 y = y0 + r;
                    o->touch[y >> 3] |= cols;
                    run4(o, dst + y * DS_W + x, y * DS_W + x, w, px0, n, hf, pl, 0);
                }
            } else {
                const u32 *tp = (const u32 *)(vb + ((char_off + tile * 64) & mask));
                const u16 *ex = ext ? ext + ((ent >> 12) << 8) : 0;
                if (!(tp[0] | tp[1] | tp[2] | tp[3] | tp[4] | tp[5] | tp[6] | tp[7] | tp[8] | tp[9] | tp[10] | tp[11] |
                      tp[12] | tp[13] | tp[14] | tp[15])) {
                    empty_tile = tile;
                    x += n;
                    continue;
                }
                for (u32 r = 0; r < rows; r++) {
                    u32 ty = (my0 + r) & 7;
                    const u32 *row = tp + ((ent & 0x800) ? 7 - ty : ty) * 2;
                    if (!(row[0] | row[1]))
                        continue;
                    u32 y = y0 + r;
                    o->touch[y >> 3] |= cols;
                    run8(o, dst + y * DS_W + x, y * DS_W + x, (const u8 *)row, px0, n, hf, lut, ex, fade, evy, 0);
                }
            }
            x += n;
        }
        y0 += rows;
    }
}

/* Affine and extended BGs: every screen pixel is looked up through the 2x2 matrix PA..PD and the reference point
 * (fixed point, 8 fraction bits).  kind 0: tile map with 8-bit entries (the radar: BG3 of engine B in mode 1),
 * 1: tile map with 16-bit entries (flips, extended palettes), 2: 256-colour bitmap, 3: direct-colour bitmap. */
static void affine_bg(const Engine *e, int i, int kind, const Out *o, int fade, u32 evy)
{
    u32 cnt = IO16(e->io + 8 + 2 * i);
    u32 ro = e->io + (i == 2 ? 0x20 : 0x30);
    s32 pa = (s16)IO16(ro), pb = (s16)IO16(ro + 2), pc = (s16)IO16(ro + 4), pd = (s16)IO16(ro + 6);
    s32 rx = (s32)(IO32(ro + 8) << 4) >> 4, ry = (s32)(IO32(ro + 12) << 4) >> 4;
    int wrap = (cnt & 0x2000) != 0;
    u32 size = cnt >> 14, wpx, hpx;
    if (kind < 2) {
        wpx = hpx = 128u << size;
    } else {
        wpx = size == 0 ? 128 : size == 1 ? 256 : 512;
        hpx = size == 0 ? 128 : size == 3 ? 512 : 256;
    }
    u32 base16 = e->eng == 0 && kind < 2;
    u32 char_off = ((e->dispcnt >> 24) & 7) * 0x10000 * base16 + ((cnt >> 2) & 15) * 0x4000;
    u32 scr_off = kind < 2 ? ((e->dispcnt >> 27) & 7) * 0x10000 * base16 + ((cnt >> 8) & 31) * 0x800
                           : ((cnt >> 8) & 31) * 0x4000;
    const u16 *ext = kind == 1 && (e->dispcnt & (1u << 30)) ? vram_ext_bg(e->eng, i) : 0;
    const u32 *lut = fade ? e->lut_bg_f : e->lut_bg;
    u32 tshift = size + 4;                                           /* tiles per row = 16 << size */
    int slow = o->slow;
    for (u32 r = 0; r < DS_H / 8; r++)                               /* such a layer may draw anywhere */
        o->touch[r] = ~0u;
    if (kind == 0 && !slow && wrap) {                                /* the radar, 49152 pixels a frame: tight loop */
        const u8 *vb = (const u8 *)e->bg_base;
        u32 mask = e->bg_mask, wm = wpx - 1;
        if (scr_off + (wpx >> 3) * (wpx >> 3) <= mask + 1 && char_off + 256 * 64 <= mask + 1) {
            /* map and tiles lie inside the VRAM window (always, in this game): no wrap-around to care about */
            const u8 *map = vb + scr_off, *chr = vb + char_off;
            for (u32 y = 0; y < DS_H; y++, rx += pb, ry += pd) {
                u32 fx = (u32)rx, fy = (u32)ry;
                u32 *out = o->dst + y * DS_W;
                for (u32 x = 0; x < DS_W; x++, fx += (u32)pa, fy += (u32)pc) {
                    u32 px = (fx >> 8) & wm, py = (fy >> 8) & wm;
                    u32 idx = chr[(map[((py >> 3) << tshift) + (px >> 3)] << 6) + ((py & 7) << 3) + (px & 7)];
                    if (idx)
                        out[x] = lut[idx];
                }
            }
            return;
        }
        for (u32 y = 0; y < DS_H; y++, rx += pb, ry += pd) {
            s32 fx = rx, fy = ry;
            u32 *out = o->dst + y * DS_W;
            for (u32 x = 0; x < DS_W; x++, fx += pa, fy += pc) {
                u32 px = (u32)(fx >> 8) & wm, py = (u32)(fy >> 8) & wm;
                u32 tile = vb[(scr_off + ((py >> 3) << tshift) + (px >> 3)) & mask];
                u32 idx = vb[(char_off + tile * 64 + (py & 7) * 8 + (px & 7)) & mask];
                if (idx)
                    out[x] = lut[idx];
            }
        }
        return;
    }
    for (u32 y = 0; y < DS_H; y++, rx += pb, ry += pd) {
        s32 fx = rx, fy = ry;
        u32 *out = o->dst + y * DS_W;
        for (u32 x = 0; x < DS_W; x++, fx += pa, fy += pc) {
            u32 px = (u32)(fx >> 8), py = (u32)(fy >> 8);
            if (px >= wpx || py >= hpx) {
                if (!wrap)
                    continue;
                px &= wpx - 1;
                py &= hpx - 1;
            }
            u32 c;
            if (kind == 0) {
                u32 tile = vram8(e->bg_base, e->bg_mask, scr_off + ((py >> 3) << tshift) + (px >> 3));
                u32 idx = vram8(e->bg_base, e->bg_mask, char_off + tile * 64 + (py & 7) * 8 + (px & 7));
                if (!idx)
                    continue;
                c = lut[idx];
            } else if (kind == 1) {
                u32 ent = vram16(e->bg_base, e->bg_mask, scr_off + (((py >> 3) << tshift) + (px >> 3)) * 2);
                u32 tx = (ent & 0x400) ? 7 - (px & 7) : (px & 7), ty = (ent & 0x800) ? 7 - (py & 7) : (py & 7);
                u32 idx = vram8(e->bg_base, e->bg_mask, char_off + (ent & 0x3FF) * 64 + ty * 8 + tx);
                if (!idx)
                    continue;
                if (ext) {
                    c = rgba555(ext[((ent >> 12) << 8) + idx]);
                    if (fade)
                        c = fade_px(c, fade == 2, evy);
                } else {
                    c = lut[idx];
                }
            } else if (kind == 2) {
                u32 idx = vram8(e->bg_base, e->bg_mask, scr_off + py * wpx + px);
                if (!idx)
                    continue;
                c = lut[idx];
            } else {
                u32 v = vram16(e->bg_base, e->bg_mask, scr_off + (py * wpx + px) * 2);
                if (!(v & 0x8000))
                    continue;
                c = rgba555(v);
                if (fade)
                    c = fade_px(c, fade == 2, evy);
            }
            if (!slow)
                out[x] = c;
            else
                put_px(o, y * DS_W + x, c, 0);
        }
    }
}

static const u8 obj_w[3][4] = {{8, 16, 32, 64}, {16, 32, 32, 64}, {8, 8, 16, 32}};
static const u8 obj_h[3][4] = {{8, 16, 32, 64}, {8, 8, 16, 32}, {16, 32, 32, 64}};

/* sprite texel (palette index) at (sx, sy) inside an object */
static inline u32 obj_texel(const Engine *e, u32 tile, int bpp8, int one_d, u32 bound, u32 w, u32 sx, u32 sy)
{
    u32 tx = sx >> 3, ty = sy >> 3, tb = bpp8 ? 64 : 32, addr;
    if (one_d)
        addr = (tile << (5 + bound)) + (ty * (w >> 3) + tx) * tb;
    else
        addr = tile * 32 + ty * 0x400 + tx * tb;
    u32 px = sx & 7, py = sy & 7;
    if (bpp8)
        return vram8(e->obj_base, e->obj_mask, addr + py * 8 + px);
    u32 b = vram8(e->obj_base, e->obj_mask, addr + py * 4 + (px >> 1));
    return (px & 1) ? b >> 4 : b & 15;
}

/* BLDCNT brightness increase (up) / decrease on one RGBA pixel, factor y = 1..16 */
static inline u32 fade_px(u32 c, int up, u32 y)
{
    u32 r = c & 0xFF, g = (c >> 8) & 0xFF, b = (c >> 16) & 0xFF;
    if (up) {
        r += ((255 - r) * y) >> 4; g += ((255 - g) * y) >> 4; b += ((255 - b) * y) >> 4;
    } else {
        r -= (r * y) >> 4; g -= (g * y) >> 4; b -= (b * y) >> 4;
    }
    return (c & 0xFF000000u) | r | (g << 8) | (b << 16);
}

/* Rotated / scaled sprites: along a screen row the source coordinate is f0 + p * k (8 fraction bits), k = 0, 1, ...
 * The k for which it lies inside the sprite (0 <= f0 + p * k <= limit) are one interval, worked out here once per
 * row instead of testing every pixel of the (double-size) box: *lo and *hi are narrowed to it; 0 = it is empty. */
static inline int affine_span(s32 f0, s32 p, s32 limit, int *lo, int *hi)
{
    if (p == 0)
        return f0 >= 0 && f0 <= limit;
    s32 kmin, kmax;                                                  /* all divisions: non-negative by positive */
    if (p > 0) {
        if (f0 > limit)
            return 0;
        kmin = f0 >= 0 ? 0 : (s32)((u32)(-f0 + p - 1) / (u32)p);
        kmax = (s32)((u32)(limit - f0) / (u32)p);
    } else {
        s32 q = -p;
        if (f0 < 0)
            return 0;
        kmin = f0 <= limit ? 0 : (s32)((u32)(f0 - limit + q - 1) / (u32)q);
        kmax = (s32)((u32)f0 / (u32)q);
    }
    if (kmin > *lo) *lo = kmin;
    if (kmax < *hi) *hi = kmax;
    return *lo <= *hi;
}

/* OAM entries not to draw, per engine (bit n = entry n): set by the thread that composes that engine, right before
 * c2d_render.  test30: the in-car HUD's station icon while an extra radio station plays - radioicon.c draws its
 * own icon there, and the game's (station 5's) must not show through the transparent corners of ours. */
static u32 obj_hide[2][4];

void c2d_hide_obj(int eng, const u32 *mask)
{
    for (int k = 0; k < 4; k++)
        obj_hide[eng][k] = mask ? mask[k] : 0;
}

/* draw all sprites of one priority (high OAM index first, so index 0 ends on top) onto 'dst'.  Plain sprites are
 * drawn in runs of 8 pixels like the tiles of a text BG (until test26: address arithmetic for every pixel, 20
 * instructions each - the PDA screen has 50 000 sprite pixels); rotated / scaled ones pixel by pixel. */
static void objects(const Engine *e, int prio, const Out *o, int fade, u32 evy)
{
    u32 *dst = o->dst;
    int slow = o->slow;
    const u16 *oam = OAM + (e->eng ? 0x200 : 0);
    int one_d = (e->dispcnt & 0x10) != 0;
    u32 bound = (e->dispcnt >> 20) & 3;
    const u16 *ext = (e->dispcnt & (1u << 31)) ? vram_ext_obj(e->eng) : 0;
    const u32 *lut = fade ? e->lut_obj_f : e->lut_obj;
    const u8 *vb = (const u8 *)e->obj_base;
    u32 mask = e->obj_mask;
    const u32 *hide = obj_hide[e->eng];
    for (int n = 127; n >= 0; n--) {
        u32 a0 = oam[n * 4], a1 = oam[n * 4 + 1], a2 = oam[n * 4 + 2];
        if ((int)((a2 >> 10) & 3) != prio)
            continue;
        if (hide[n >> 5] & (1u << (n & 31)))
            continue;                                              /* covered by the port (c2d_hide_obj) */
        int affine = (a0 & 0x100) != 0;
        if (!affine && (a0 & 0x200))
            continue;
        u32 mode = (a0 >> 10) & 3, shape = (a0 >> 14) & 3;
        if (mode >= 2 || shape == 3)
            continue;                                              /* OBJ window / bitmap: not yet */
        int semi = mode == 1;
        u32 w = obj_w[shape][(a1 >> 14) & 3], h = obj_h[shape][(a1 >> 14) & 3];
        int bpp8 = (a0 & 0x2000) != 0;
        u32 tile = a2 & 0x3FF, pbank = a2 >> 12;
        int x = a1 & 0x1FF, y = a0 & 0xFF;
        if (x >= 256) x -= 512;
        if (!affine) {
            /* A row of a sprite tile is 4 or 8 bytes at a multiple of its size, like a BG tile's: the mask is
             * applied to the row's address.  With the horizontal flip the tiles come in reverse order and each
             * row is read from its other end. */
            int hf = (a1 & 0x1000) != 0;
            u32 tb = bpp8 ? 64 : 32;
            const u32 *pl = lut + (bpp8 ? 0 : pbank * 16);
            const u16 *ex = bpp8 && ext ? ext + pbank * 256 : 0;
            for (u32 yy = 0; yy < h; yy++) {
                u32 dy = (u32)(y + (int)yy) & 0xFF;                  /* sprites wrap around vertically */
                if (dy >= DS_H)
                    continue;
                u32 sy = (a1 & 0x2000) ? h - 1 - yy : yy;
                u32 ty = sy >> 3;
                u32 rowbase = (one_d ? (tile << (5 + bound)) + ty * (w >> 3) * tb : tile * 32 + ty * 0x400) +
                              (sy & 7) * (bpp8 ? 8 : 4);
                for (u32 cx = 0; cx < w; cx += 8) {                  /* the 8 screen pixels from x + cx */
                    int dx = x + (int)cx;
                    if (dx <= -8 || dx >= DS_W)
                        continue;
                    u32 p0 = dx < 0 ? (u32)-dx : 0, p1 = dx + 8 > DS_W ? (u32)(DS_W - dx) : 8;
                    const u32 *row = (const u32 *)(vb + ((rowbase + ((hf ? w - 8 - cx : cx) >> 3) * tb) & mask));
                    u32 i0 = dy * DS_W + (u32)(dx + (int)p0);
                    if (!bpp8) {
                        if (!row[0])
                            continue;
                        o->touch[dy >> 3] |= tile_cols((u32)(dx + (int)p0), (u32)(dx + (int)p1 - 1));
                        run4(o, dst + i0, i0, row[0], p0, p1 - p0, hf, pl, semi);
                    } else {
                        if (!(row[0] | row[1]))
                            continue;
                        o->touch[dy >> 3] |= tile_cols((u32)(dx + (int)p0), (u32)(dx + (int)p1 - 1));
                        run8(o, dst + i0, i0, (const u8 *)row, p0, p1 - p0, hf, lut, ex, fade, evy, semi);
                    }
                }
            }
            continue;
        }
        int bw = w, bh = h;
        u32 g = (a1 >> 9) & 31;
        s32 pa = (s16)oam[g * 16 + 3], pb = (s16)oam[g * 16 + 7], pc = (s16)oam[g * 16 + 11], pd = (s16)oam[g * 16 + 15];
        if (a0 & 0x200) { bw = 2 * w; bh = 2 * h; }
        int xx0 = x < 0 ? -x : 0, xx1 = x + bw > DS_W ? DS_W - x : bw;   /* the columns that are on the screen */
        if (xx0 >= xx1)
            continue;
        u32 cols = tile_cols((u32)(x + xx0), (u32)(x + xx1 - 1));
        for (int yy = 0; yy < bh; yy++) {
            int dy = (y + yy) & 0xFF;                                /* sprites wrap around vertically */
            if (dy >= DS_H)
                continue;
            o->touch[dy >> 3] |= cols;
            int cy = yy - bh / 2;
            /* (v >> 8) + half = (v + half * 256) >> 8: the half sizes go into the start values; the source pixel
             * is inside the sprite when 0 <= value < size * 256 */
            s32 fx = pa * (xx0 - bw / 2) + pb * cy + (s32)(w / 2) * 256, fy = pc * (xx0 - bw / 2) + pd * cy + (s32)(h / 2) * 256;
            int k0 = 0, k1 = xx1 - xx0 - 1;
            if (!affine_span(fx, pa, (s32)w * 256 - 1, &k0, &k1) || !affine_span(fy, pc, (s32)h * 256 - 1, &k0, &k1))
                continue;
            fx += pa * k0;
            fy += pc * k0;
            for (int xx = xx0 + k0; xx <= xx0 + k1; xx++, fx += pa, fy += pc) {
                u32 sx = (u32)(fx >> 8), sy = (u32)(fy >> 8);
                u32 idx = obj_texel(e, tile, bpp8, one_d, bound, w, sx, sy);
                if (!idx)
                    continue;
                u32 px;
                if (bpp8 && ext) {
                    px = rgba555(ext[pbank * 256 + idx]);
                    if (fade)
                        px = fade_px(px, fade == 2, evy);
                } else {
                    px = lut[bpp8 ? idx : pbank * 16 + idx];
                }
                if (!slow)
                    dst[dy * DS_W + x + xx] = px;
                else
                    put_px(o, (u32)(dy * DS_W + x + xx), px, semi);
            }
        }
    }
}

/* ---- what is known about a plane ------------------------------------------------------------------------------
 * Console test26: engine A's two planes cost 4 ms a picture although the HUD is a few lines of text - nearly all of
 * it memory traffic: the plane below the 3D was filled with the backdrop colour (196 KB), the plane above it
 * cleared (196 KB), both were hashed (render.c) and often uploaded, 49152 pixels each, every picture.
 * Now c2d_render remembers, per plane, which 8x8 tiles the layers of the previous picture drew on (one bit per
 * tile, 24 rows of 32).  Everything else still holds what the picture before left there - the backdrop colour or
 * "transparent" - so only the tiles that were drawn on are filled again, and only those and the ones drawn on now
 * can differ from the previous picture: 'changed', which tells the renderer where to look (c2d_changed).
 * This relies on the planes being the same buffers from call to call and written by nobody else; whoever writes
 * to them (the test pattern in render.c) calls c2d_forget(). */
#define TROWS (DS_H / 8)
typedef struct Plane {
    const u32 *px;                           /* the buffer this is about; NULL: nothing is known */
    u32 fill;                                /* what the tiles not drawn on hold (under: the backdrop colour) */
    u32 drawn[TROWS];                        /* tiles the layers of the last picture drew on */
    u32 changed[TROWS];                      /* tiles that may differ from what they held before the last call */
} Plane;
static Plane planes[2][2];                   /* per engine: under, over */

const u32 *c2d_changed(int eng, int plane)   /* after c2d_render, on its thread: 24 words, bit = tile column */
{
    return planes[eng][plane].changed;
}

void c2d_forget(void)                        /* the planes were written by someone else */
{
    for (int e = 0; e < 2; e++)
        planes[e][0].px = planes[e][1].px = 0;
}

static void fill32(u32 *p, u32 c, u32 n)     /* n = a multiple of 8 */
{
    for (; n; n -= 8, p += 8) {
        p[0] = c; p[1] = c; p[2] = c; p[3] = c;
        p[4] = c; p[5] = c; p[6] = c; p[7] = c;
    }
}

/* Start a plane for a new picture: 'c' everywhere the layers will not draw.  What it changes is noted. */
static void plane_begin(Plane *pl, u32 *px, u32 c)
{
    if (pl->px != px || pl->fill != c) {                             /* nothing known, or another colour: all of it */
        fill32(px, c, DS_W * DS_H);
        pl->px = px;
        pl->fill = c;
        for (u32 r = 0; r < TROWS; r++)
            pl->changed[r] = ~0u;
        return;
    }
    for (u32 r = 0; r < TROWS; r++) {
        u32 m = pl->drawn[r];
        pl->changed[r] = m;
        u32 *row = px + r * 8 * DS_W;
        if (m == ~0u) {
            fill32(row, c, 8 * DS_W);
            continue;
        }
        while (m) {                                                  /* runs of tiles */
            u32 c0 = (u32)__builtin_ctz(m), run = (u32)__builtin_ctz(~(m >> c0));
            m &= ~(((1u << run) - 1) << c0);                         /* run < 32 here: m is not all ones */
            for (u32 y = 0; y < 8; y++)
                fill32(row + y * DS_W + c0 * 8, c, run * 8);
        }
    }
}

/* the layers are done: what they drew on has changed too, and has to be filled again next time */
static void plane_end(Plane *pl, const u32 *drawn)
{
    for (u32 r = 0; r < TROWS; r++) {
        pl->changed[r] |= drawn[r];
        pl->drawn[r] = drawn[r];
    }
}

/* after c2d_render, on its thread: someone else drew on these tiles of the plane (test30: radioicon.c).  They
 * count as drawn on by this picture: they are looked at now (changed) and filled again next time (drawn), so the
 * plane is right again by itself in the first picture without the overlay. */
void c2d_drew(int eng, int plane, const u32 *tiles)
{
    Plane *pl = &planes[eng][plane];
    for (u32 r = 0; r < TROWS; r++) {
        pl->drawn[r] |= tiles[r];
        pl->changed[r] |= tiles[r];
    }
}

/* the whole plane was written in some other way (display off, VRAM display) */
static void plane_whole(Plane *pl)
{
    pl->px = 0;
    for (u32 r = 0; r < TROWS; r++)
        pl->changed[r] = ~0u;
}

/* The two engines may be composed at the same time by two threads (render.c): everything is kept per engine. */
void c2d_render(int eng, u8 *under_b, u8 *over_b, Screen2D *info)
{
    static Engine engines[2];
    Engine *ep = &engines[eng];
    Plane *pu = &planes[eng][0], *po = &planes[eng][1];
    u32 drawn[2][TROWS];                                             /* tiles drawn on now: under, over */
    memset(drawn, 0, sizeof drawn);
#define e (*ep)
    e.eng = eng;
    e.io = eng ? 0x1000 : 0;
    e.bg_base = eng ? 0x06200000 : 0x06000000;
    e.bg_mask = eng ? 0x1FFFF : 0x7FFFF;
    e.obj_base = eng ? 0x06600000 : 0x06400000;
    e.obj_mask = eng ? 0x1FFFF : 0x3FFFF;
    e.pal_bg = PAL + (eng ? 0x200 : 0);
    e.pal_obj = PAL + (eng ? 0x300 : 0x100);
    e.dispcnt = IO32(e.io);
    u32 *under = (u32 *)under_b, *over = (u32 *)over_b;

    u32 mb = IO16(e.io + 0x6C);
    info->bright_mode = mb >> 14;
    info->bright = (mb & 31) > 16 ? 16 : mb & 31;
    info->has3d = 0;
    info->display_off = 0;
    info->fade3d = info->fade3d_y = 0;
    info->over_used = 0;
    plane_begin(po, over, 0);                                        /* transparent again where the last picture drew */
    plane_end(po, drawn[1]);                                         /* (for the pictures that end before the layers) */

    u32 mode = eng ? (e.dispcnt >> 16) & 1 : (e.dispcnt >> 16) & 3;
    if (mode == 0) {                                                 /* display off: white */
        plane_begin(pu, under, 0xFFFFFFFFu);
        plane_end(pu, drawn[0]);
        info->display_off = 1;
        return;
    }
    if (eng == 0 && mode == 2) {                                     /* VRAM display (LCDC bank) */
        const u16 *v = (const u16 *)lcdc_addr_of((e.dispcnt >> 18) & 3);
        for (u32 i = 0; i < DS_W * DS_H; i++)
            under[i] = rgba555(v[i]);
        plane_whole(pu);
        return;
    }
    int bgmode = e.dispcnt & 7;
    int has3d = eng == 0 && (e.dispcnt & 8) && (e.dispcnt & 0x100);
    int prio3d = has3d ? (IO16(e.io + 8) & 3) : -1;
    info->has3d = has3d;
    /* BLDCNT modes 2/3: brightness up / down on the first-target layers (bits 0-3 BG, 4 OBJ, 5 backdrop); the
     * windows' "effects" bit is ignored for it.  Mode 1 (alpha blending) is handled per pixel in put_px(). */
    u32 bld = IO16(e.io + 0x50), evy = IO16(e.io + 0x54) & 31;
    if (evy > 16) evy = 16;
    int fade = ((bld >> 6) & 3) >= 2 && evy ? (int)((bld >> 6) & 3) : 0;
    u32 ftgt = fade ? bld & 0x3F : 0;
    int quad3d = has3d && (ftgt & 1);                                /* the renderer fades the 3D and all below */
    if (quad3d) {
        info->fade3d = fade;
        info->fade3d_y = (int)evy;
    }
    for (int k = 0; k < 256; k++) {
        e.lut_bg[k] = rgba555(e.pal_bg[k]);
        e.lut_obj[k] = rgba555(e.pal_obj[k]);
    }
    if (fade)
        for (int k = 0; k < 256; k++) {
            e.lut_bg_f[k] = fade_px(e.lut_bg[k], fade == 2, evy);
            e.lut_obj_f[k] = fade_px(e.lut_obj[k], fade == 2, evy);
        }
    u32 back = rgba555(e.pal_bg[0]);
    if ((ftgt & 0x20) && !quad3d)
        back = fade_px(back, fade == 2, evy);
    plane_begin(pu, under, back);
    /* windows 0 and 1: one control byte per pixel (which layers are shown there).  The PDA pages scroll their
     * text under the header through a window; without it the text ran over the title bar (console test14). */
    static u8 win_bufs[2][DS_W * DS_H], tag_bufs[2][2][DS_W * DS_H];
    u8 *win_buf = win_bufs[eng], (*tag_buf)[DS_W * DS_H] = tag_bufs[eng];
    const u8 *win = 0;
    if (e.dispcnt & 0xE000) {
        u32 in = IO16(e.io + 0x48), outside = IO16(e.io + 0x4A) & 0x3F;
        memset(win_buf, (int)outside, DS_W * DS_H);
        for (int w = 1; w >= 0; w--) {                               /* window 0 wins over window 1 */
            if (!(e.dispcnt & (0x2000u << w)))
                continue;
            u32 h = IO16(e.io + 0x40 + 2 * w), v = IO16(e.io + 0x44 + 2 * w);
            u32 x1 = h >> 8, x2 = h & 0xFF, y1 = v >> 8, y2 = v & 0xFF;
            if (x2 < x1) x2 = DS_W;
            if (y2 < y1 || y2 > DS_H) y2 = DS_H;
            u32 ctl = (in >> (8 * w)) & 0x3F;
            for (u32 y = y1; y < y2; y++)
                if (x2 > x1)
                    memset(win_buf + y * DS_W + x1, (int)ctl, x2 - x1);
        }
        win = win_buf;
    }
    /* alpha blending: BLDCNT mode 1 with first-target layers, or any translucent sprite (those always blend) */
    u32 eva = IO16(e.io + 0x52) & 31, evb = (IO16(e.io + 0x52) >> 8) & 31;
    if (eva > 16) eva = 16;
    if (evb > 16) evb = 16;
    u32 tgt1 = ((bld >> 6) & 3) == 1 ? bld & 0x3F : 0, tgt2 = (bld >> 8) & 0x3F;
    int blending = tgt1 != 0;
    if (!blending && (e.dispcnt & 0x1000)) {
        const u16 *oam = OAM + (eng ? 0x200 : 0);
        for (int n = 0; n < 128 && !blending; n++) {
            u32 a0 = oam[n * 4];
            if (((a0 >> 10) & 3) == 1 && ((a0 & 0x100) || !(a0 & 0x200)))
                blending = 1;
        }
    }
    if (blending) {
        memset(tag_buf[0], TAG_BACKDROP, DS_W * DS_H);
        if (has3d)
            memset(tag_buf[1], TAG_EMPTY, DS_W * DS_H);
    }
    Out o;
    o.dst = under;
    o.touch = drawn[0];
    o.tag = blending ? tag_buf[0] : 0;
    o.win = win;
    o.eva = eva; o.evb = evb; o.tgt2 = tgt2;
    o.slow = win || blending;
    /* which kind each BG is in this mode: 0 text, 1 affine, 2 extended, -1 none */
    static const s8 bg_kind[8][4] = {{0, 0, 0, 0}, {0, 0, 0, 1}, {0, 0, 1, 1}, {0, 0, 0, 2}, {0, 0, 1, 2}, {0, 0, 2, 2},
                                     {-1, -1, -1, -1}, {-1, -1, -1, -1}};
    u32 *dst = under;
    /* painter: priority 3 down to 0; within a priority BG3..BG0, then sprites */
    for (int prio = 3; prio >= 0; prio--) {
        for (int i = 3; i >= 0; i--) {
            if (!(e.dispcnt & (0x100u << i)))
                continue;
            if ((int)(IO16(e.io + 8 + 2 * i) & 3) != prio)
                continue;
            if (i == 0 && has3d) {
                dst = over;                                          /* everything after this is above the 3D */
                o.dst = over;
                o.touch = drawn[1];
                if (blending)
                    o.tag = tag_buf[1];
                continue;
            }
            int kind = bg_kind[bgmode][i];
            if (kind < 0)
                continue;
            int lf = ((ftgt >> i) & 1) && !(quad3d && dst == under) ? fade : 0;
            o.bit = 1u << i;
            o.id = (u32)i;
            o.blend = (tgt1 >> i) & 1;
            if (kind == 0) {
                text_bg(&e, i, &o, lf, evy);
            } else if (kind == 1) {
                affine_bg(&e, i, 0, &o, lf, evy);
            } else {
                u32 cnt = IO16(e.io + 8 + 2 * i);
                affine_bg(&e, i, !(cnt & 0x80) ? 1 : (cnt & 4) ? 3 : 2, &o, lf, evy);
            }
            if (dst == over)
                info->over_used = 1;
        }
        if (e.dispcnt & 0x1000) {
            o.bit = 0x10;
            o.id = TAG_OBJ;
            o.blend = (tgt1 >> 4) & 1;
            objects(&e, prio, &o, (ftgt & 0x10) && !(quad3d && dst == under) ? fade : 0, evy);
            if (dst == over)
                info->over_used = 1;
        }
    }
    plane_end(pu, drawn[0]);
    plane_end(po, drawn[1]);
    (void)prio3d;
#undef e
}
