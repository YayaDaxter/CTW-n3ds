/* video.h - DS display hardware as the 3DS port sees it (VRAM banks, 2D engines, 3D output) */
#ifndef VIDEO_H
#define VIDEO_H

#include <stdint.h>
#include "gxtex.h"

#define DS_W 256
#define DS_H 192

/* ---- VRAM banks ---------------------------------------------------------------------------------------------
 * Milestone 2 keeps every DS VRAM window as fixed RAM (main.c).  Textures, texture palettes and extended palettes
 * are uploaded through the LCDC window, so their data is found at the LCDC address of the bank that VRAMCNT
 * currently assigns to a slot. */
/* the small hardware state as it was at the last frame boundary (see compose2d.c) */
typedef struct HwSnap {
    u8 io_a[0x70], io_b[0x70];                  /* 0x04000000.., 0x04001000.. */
    u8 vramcnt[16];                             /* 0x04000240.. */
    u16 powcnt;                                 /* 0x04000304 */
    u32 clear_color;                            /* 0x04000350 */
    u16 pal[0x400], oam[0x400];
} HwSnap;
extern HwSnap hw_snap;
void hw_snapshot(void);                         /* game thread, before a frame is rendered */

void vram_track(void);                          /* note the bank assignment (call at every VRAMCNT write) */
void vram_tex_mem(GxMem *m);                     /* texture / texture-palette slots -> LCDC pointers */
u32 vram_tex_loading(void);                      /* slots whose bank is in LCDC mode now: bits 0-3 tex, 4-11 pal */
const u16 *vram_ext_bg(int eng, int slot);       /* 8 KB extended BG palette slot (0-3), or NULL */
const u16 *vram_ext_obj(int eng);                /* 8 KB extended OBJ palette, or NULL */

/* ---- 2D engines ---------------------------------------------------------------------------------------------
 * Output: 256x192 RGBA8 (bytes R,G,B,A, row 0 on top).  For engine A with 3D enabled the layers below the 3D layer
 * (and the backdrop) go to 'under', the layers above it to 'over' (alpha 0 where nothing is drawn); without 3D
 * everything goes to 'under' and *has3d = 0.  Master brightness is returned separately (mode 1 up, 2 down;
 * factor 0..16) so it can be applied to the 3D as well. */
typedef struct Screen2D {
    int has3d;
    int bright_mode, bright;
    int display_off;
    /* BLDCNT brightness effect on the 3D layer: 2 = towards white, 3 = towards black, factor 1..16.  It is drawn
     * as a quad over the 3D and everything below it (the layers below are then not faded by c2d_render). */
    int fade3d, fade3d_y;
    int over_used;               /* something was drawn on the 'over' plane (else it is fully transparent) */
} Screen2D;

void c2d_render(int eng, u8 *under, u8 *over, Screen2D *info);
/* after c2d_render, on its thread: the 8x8 tiles of a plane (0 under, 1 over) that may differ from the previous
 * picture, 24 words (rows), bit = tile column; c2d_forget(): the planes were written by someone else */
const u32 *c2d_changed(int eng, int plane);
void c2d_forget(void);
/* test30 (radioicon.c): OAM entries of an engine not to draw in its next c2d_render (4 words, bit n = entry n;
 * NULL = none); tiles of a plane (24 words) that were drawn on after c2d_render by someone else */
void c2d_hide_obj(int eng, const u32 *mask);
void c2d_drew(int eng, int plane, const u32 *tiles);

#endif
