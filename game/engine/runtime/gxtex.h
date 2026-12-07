#ifndef GXTEX_H
#define GXTEX_H

#include <stdint.h>
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;

/* the DS texture memory as the geometry engine sees it: four 128 KB slots (VRAM banks A-D) and the palette in
 * eight 16 KB slots (banks E-G); NULL for slots without a bank */
typedef struct GxMem {
    const u8 *tex[4];
    const u8 *pal[8];
} GxMem;

/* out: w*h*4 bytes RGBA (row 0 on top); w, h come from the TEXIMAGE_PARAM */
void gx_decode_texture(const GxMem *m, u32 param, u32 pltt_base, u8 *out);
void gx_swizzle_pica(const u8 *rgba, u32 w, u32 h, u8 *out);

/* test28: the texture straight in the PICA200 layout (8x8 tiles, rows from the bottom, Morton order): formats
 * 2, 3, 4, 5, 7 as RGBA5551 (2 bytes per texel, lossless for them), 1 and 6 (A3I5, A5I3) and 0 as RGBA8 (bytes
 * A,B,G,R).  Returns the bytes per texel (= gx_pica_bytes(format)); every texel of out is written. */
static inline int gx_pica_bytes(u32 fmt) { return (fmt == 1 || fmt == 6 || fmt == 0) ? 4 : 2; }
int gx_decode_pica(const GxMem *m, u32 param, u32 pltt_base, void *out);

#endif
