/* render.c - shows the DS screens on the 3DS with citro3d: per screen the 2D plane below the 3D layer, the DS 3D
 * frame (gxc.c, drawn twice with a horizontal shear for the stereo 3D slider), the 2D plane above it and master
 * brightness.  The DS 256x192 screens are scaled by 1.25 (320x240): full width on the bottom screen, a 4:3 box
 * on the 400x240 top screen. */
#include <3ds.h>
#include <citro3d.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "gxc.h"
#include "video.h"
#include "hdcars.h"
#include "render.h"
#include "port.h"
#include "present.h"
#include "menu.h"
#include "radioicon.h"
#include "port_shbin.h"
#include "proven_shbin.h"

#define TEX_CACHE 384
#define QUAD_VERTS 240                    /* 6 quads of a frame, 2 x 8 side bars (wide), the test patterns, the crosshair (4) */

typedef struct Vert {
    float x, y, z, w, r, g, b, a, s, t;
} Vert;

typedef struct TexEnt {
    u32 tp, pb, hash, epoch, used, checked;     /* checked: picture of the last look at the VRAM bytes */
    u32 h_tex, h_idx, h_pal;                    /* the parts of hash: texels, 4x4 block info, palette (tex_hash) */
    u16 ndec, dc[6];                            /* decodes in the current 10 s, per cause (TC_*): tex_top() */
    u8 queued;                                  /* in redo[] (textures_redo clears it): never queued twice */
    u8 bled;                                    /* test48: tex_bleed done (or not needed) for the texels held now */
    int valid;
    C3D_Tex tex;
} TexEnt;

static DVLB_s *shader;
static shaderProgram_s program;
static int u_params, u_view, u_stereo, u_fog, u_knee;
#ifndef EMU_DENSE_FROM                       /* emulator build: every picture of this DS frame range is saved */
#define EMU_DENSE_FROM 6560
#define EMU_DENSE_TO 6700
#endif
u32 emu_dense_from = EMU_DENSE_FROM, emu_dense_to = EMU_DENSE_TO;   /* keys.txt can move the range */
static C3D_RenderTarget *top_l, *top_r, *bottom;
static Vert *vbuf3d, *vquad;
static Vert *vbufs[2];                       /* only without linear geometry frames: the frame's vertices copied */
static int vb_i, overlap_ok;
/* Since test25 the triangles are drawn straight from the geometry frame (gxc.c keeps it in linear memory and
 * flushes it): per picture only an index list (2 bytes per corner) is written, the line quads go to lbuf.  Each of
 * these alternates between two buffers: the GPU may still read the other one. */
static const Vert *tri_base;                 /* the vertices the index list refers to */
static u16 *ibufs[2], *ibuf;
static Vert *lbufs[2], *lbuf;
#define IB_CAP (GX_MAX_TRIS * 3 + 8 * (2 * GX_MAX_STATES + GX_MAX_TRIS))
#define LB_VERTS (MAX_LINES * 6)
static u32 nquad;
static C3D_Tex white_tex;                   /* 8x8 white: colour-only quads and untextured polygons */
static C3D_Tex plane_tex[3];                 /* A under, A over, B (under) */
/* The port menu (test30, menu.c) has a texture of its own over the bottom screen: plane_tex[2] keeps its tile-change
 * tracking (upload_tiles compares the plane with what the texture holds) untouched by the menu. */
/* Made when the menu is first opened, not at start-up: the emulator build's 9 MB of linear memory are so tight
 * then that a 256 KB texture pushed the third geometry frame out of linear memory, and the emulator froze at frame
 * ~190 (test30, two runs).  RGBA4 (128 KB, 16 levels per channel are plenty for text on a panel) in VRAM first:
 * the emulator build's linear allocator reports ~8.8 MB free from frame ~200 on, more than can be free with the
 * geometry frames still in it (also in test29's runs, not on the console; cause not found yet), and a menu texture
 * made there in the game was overwritten at once (test30 emulator, frame 9600: the lower half of the menu was
 * noise); VRAM is a pool of its own, written
 * by the CPU directly (as libctru's VRAM framebuffers).  Linear memory only when VRAM is full. */
/* tx1: the "2D filter" setting (port menu, filter2d.txt).  0 pixel = the planes as they were (256x256 textures, GPU_NEAREST,
 * drawn at 1.25x: every 4th pixel column / row is doubled); 1 soft = the same textures with GPU_LINEAR; 2 sharp = "sharp
 * bilinear": a pre-pass draws the plane 2x with nearest into a 512x512 render-to-texture target (once a picture, not per
 * eye), the final quad then samples that with GPU_LINEAR.  The pre-pass also multiplies colour by alpha (the planes
 * hold straight alpha, transparent texels are 0,0,0,0), and the final quad blends with ONE / ONE_MINUS_SRC_ALPHA, so
 * the filter does not pull black into the edges of glyphs.  Soft does the same pre-pass at 1x for the plane above the
 * 3D (the only one with transparent texels); the planes under the 3D are opaque and are filtered as they are.
 * Targets are made the first time a mode needs them (VRAM, 1 MB each); in mode 0 nothing is allocated or drawn. */
static int f2d_file = -1;                    /* filter2d.txt: 0..2 forces the mode, -1 no file */
/* tx2 (temporary, for the console comparison): "Near objects" (port menu, nearfade.txt) = what the pop-out of things
 * nearer than half the screen plane's depth does: 0 fade (as before: the limit falls to nothing at ST_KNEE_X * half),
 * 1 soft (it falls only to ST_SOFT_FLOOR of the limit, between 0.5 and ST_SOFT_FROM of the screen plane's depth),
 * 2 hold (it stays at the limit: the shift is monotonic in depth).  "Pop-out limit" (poplimit.txt) = 1: the limit is
 * at most ST_POP_CAP_PX pixels per eye whatever the strength.  Both default to off = the code of tx1. */
#define ST_SOFT_FLOOR 0.6f
#define ST_SOFT_FROM 0.1f
#define ST_POP_CAP_PX 11.f
static int nf_file = -1, pl_file = -1, cm_file = -1;   /* + convmode.txt 0..1 */
/* tx2 "Screen plane" (convmode.txt): 0 point = the near reference is the depth below which ST_TAIL_NEAR (12 %) of the
 * area lies (as before); 1 blend = the mean over the area between the ST_BAND_LO and ST_BAND_HI near tails (6 %..18 %):
 * a near object that grows from 6 % to 18 % of the picture moves the screen plane from the background to itself
 * continuously, instead of at the 12 % point at once (measured: intro plane, the conv jumped 54 -> 36 in 5 3D frames). */
#define ST_BAND_LO 0.06f
#define ST_BAND_HI 0.18f
/* tx3 (offline study on the replica, tools/stereo/stsim2.py): 2 steady = the same mean over a wider band, 4 %..30 %
 * (intro plane: windows of 0.5 s with a pop-out change > 6 px 205 -> 116; conv moves 3-14 % on average elsewhere);
 * 3 anchor = the single near-tail point at 30 % instead of 12 % (the plane's swing nearly gone, but conv moves 26-44 %
 * and the plane then sits at the pop-out clamp most of the time: for comparison only) */
#define ST_BAND2_LO 0.04f
#define ST_BAND2_HI 0.30f
#define ST_TAIL_ANCHOR 0.30f       /* nearfade.txt 0..2 / poplimit.txt 0..1 force the setting, -1 no file */
static float st_eye_now;                     /* the strength (E) of the latest picture, for the pop-out cap */
static int f2d_now, f2d_last;                /* this picture's mode, the one before */
static C3D_Tex rtt_tex[3];
static C3D_RenderTarget *rtt_tg[3];
static int rtt_ok[3];                        /* 0 not made, 1 made, -1 no memory */
static int rtt_k[3];                         /* what the target holds: scale 1 or 2 (0: dirty, clear it first) */
static int f2d_k[3];                         /* this picture: 0 = the plane's own texture, 1 / 2 = via rtt_tex at that scale */
#define RT_FLIPV 0                           /* texture row order of a render target (checked in the emulator) */
static C3D_Tex menu_tex;
static int menu_tex_ok;                      /* 0 = not made yet, 1 = ok, -1 = no memory (the menu works blind) */
static const char *menu_tex_where = "";

static u32 menu_up_ver = ~0u;                /* the menu picture in menu_tex */
#ifdef CTW_EMU
static u32 menu_shot_wait, menu_shot_n;      /* emulator build: a shot of the screens a few pictures after a menu change */
#endif
static u8 *plane_rgba[3];                    /* 256x256 RGBA, rows 192.. stay transparent */
static Screen2D plane_info[2];
static TexEnt cache[TEX_CACHE];
static u8 *tex_scratch;                      /* decoded texture, RGBA (only notex16.txt: the old two-step decode) */
#define TEX_SCRATCH (1024 * 1024 * 4)
static u32 vram_epoch = 1, frame_no;
static u32 st_tex_stale, st_tex_refused, st_tex_nomem;   /* see get_texture */
static u32 st_tex_inflight;                  /* decodes the test27 rule would have done under the GPU (tex_busy; not
                                              * the victim path: what the guard refuses there shows as "refused") */
static u32 st_cause[6];                      /* decodes by cause (TC_*) */
static int tex16 = 1, tex_guard_on = 1, tex_causes = 1;   /* switches notex16 / notexguard / notexcause.txt */
static int redo_rehash = 1;                  /* switch noredohash.txt (textures_redo) */
static u32 st_redo_n, st_redo_newer;         /* queued decodes / of them, bytes changed again before the redo (10 s) */
static u32 st_rehash;                        /* bytes of VRAM hashed to see whether cached textures changed */
#ifdef CTW_EMU
static u32 st_upcheck, st_upbad;             /* 2D plane textures compared with a full upload: number, wrong ones */
#endif
static int stereo_on;
/* ---- wide top screen (test29) --------------------------------------------------------------------------------
 * The DS picture is 4:3; on the 400x240 top screen it was shown in a 320x240 box between two black bars.  The game
 * already sends the geometry of whole objects that reach past the edge of its picture (the DS clips it away; until
 * test28 a scissor did), so the 3D can fill the whole width at the same scale - nothing is stretched, the city just
 * goes on to the left and the right.  The 2D layers (HUD, text) stay in the centre box, the 3D's clear colour, its
 * fade and the master brightness cover the whole width.  Not when the 3D viewport is not the full DS width, and
 * not while a 2D picture covers the edges of the box (menus, pause, full-screen pictures over a running 3D): then
 * the bars come back for that picture.  nowide.txt = always the box.  Objects that the game culls itself (outside
 * its own 4:3 view) can still appear late at the new edges.
 * test30: on/off is the port menu's "Wide screen" (port_set.wide, taken at the start of every picture, so a change
 * shows on the paused picture at once); nowide.txt still keeps it off whatever the menu says. */
static int wide_sw = 1;                      /* 0: nowide.txt */
/* test46 (the user picked it after the PSP survey, docs/PSP_VISUALS.md (c)1): "Smooth textures" in the menu = the
 * world's textures sampled with bilinear filtering instead of the DS's nearest texel.  Flat triangles (the HUD's
 * polygons, 2D-like pictures drawn by the 3D engine) and lines stay sharp.  The texels the DS draws transparent
 * (alpha 0) get the colour of an opaque neighbour when decoded (tex_bleed), so filtering does not pull a dark
 * fringe from them into the edges of fences, trees and windows.  notexsmooth.txt keeps it off.
 * test48: the bleed only while smoothing is on and only for textures that can have transparent texels (console
 * test47: decodes cost twice test44's with the bleed at every decode); textures cached before smoothing is switched
 * on get it later (TexEnt.bled, BLEED_LAZY per picture).  Peds stay sharp (ped_sprite). */
static int smooth_sw = 1;                    /* 0: notexsmooth.txt */
static int smooth_on;                        /* this picture: smooth_sw && port_set.texsmooth */
static int h_sw;                             /* test48: helper.txt (and no nohelper.txt) - see render_thread_start */
#define BLEED_LAZY 16                        /* cached textures bled per picture after smoothing was switched on */
static int lazy_left;                        /* of BLEED_LAZY, this picture */
static u32 lazy_run;                         /* lazy bleeds since smoothing was last switched on (lazy_watch) */
static u64 t_bleed, t_flush;                 /* time in tex_bleed / in port_flush (render.c's), since render_stats */
static u32 st_bled, st_lazy, st_flush;       /* textures bled (of them lazily), port_flush calls, since render_stats */
/* test48: every data cache flush of render.c, timed.  Review of test47: with the 2D helper on core 1 (3dsx) every
 * render-thread phase that talks to GSP was slower than without it (CIA) - GSPGPU_FlushDataCache is such an IPC to
 * the system core.  The next console log shows the count and the time per picture ("flush" in the stats line). */
static void r_flush(void *addr, u32 size)
{
    u64 t0 = svcGetSystemTick();
    port_flush(addr, size);
    t_flush += svcGetSystemTick() - t0;
    st_flush++;
}
static int wide_on = 1;                      /* this picture: wide_sw && port_set.wide */
static int wide_now;                         /* this picture's top screen 3D fills the whole width */
static volatile int over_edges;              /* job 0: rows of the 'over' plane opaque at its left / right edge */
static u32 stat_wide, stat_narrow;           /* pictures with the 3D on top shown wide / in the box (log; since test30
                                                also with wide off, so the log shows "wide 0 box N" then) */
/* The cutscenes frame the 3D with a 2D picture on the 'over' plane (emulator, airport scene): black bars over the
 * whole width at the top and the bottom, and a black column 1 pixel wide at the left and the right edge.  The shops
 * (console test29, scratch cards) have bars with text in them ("$100" at the top, the hint at the bottom).  Wide,
 * every row that the plane covers over the whole width is continued to the screen's edges in the colour of its
 * outermost pixel, left and right separately (over_bars: runs of such rows with the same two colours), and the
 * edge columns (over_mask: up to 8 pixels of black at both edges in every other row) are taken out of the plane.
 * More than OVER_BARS runs: the picture stays in the box. */
#define OVER_BARS 8
static struct { int n; u8 y0[OVER_BARS], y1[OVER_BARS]; u32 cl[OVER_BARS], cr[OVER_BARS]; } over_bars;
static int over_mask_l, over_mask_r;
static volatile int bug_shot_n, bug_ready;   /* test42: render_bug_shot(n) from the menu; test44: copy ready */
static u8 *bug_buf;
static int bug_eyes, bug_lin;                /* bug_lin: bug_buf came from linearAlloc (else malloc) */
void render_bug_shot(int n)
{
    bug_shot_n = n;
}

/* the menu loop (game thread, the game paused, the watchdog quiet): the copies to the card, one write per file */
int render_bug_save(void)
{
    int n = bug_ready;
    if (!n || !bug_buf)
        return 0;
    char name[64];
    for (int eye = 0; eye < bug_eyes; eye++) {
        snprintf(name, sizeof name, "%s/bug%d_top_%s.ppm", port_log_dir, n, eye ? "right" : "left");
        FILE *wf = fopen(name, "wb");
        if (wf) {
            fprintf(wf, "P6\n400 240\n255\n");
            fwrite(bug_buf + eye * 400 * 240 * 3, 1, 400 * 240 * 3, wf);
            fclose(wf);
        }
    }
    snprintf(name, sizeof name, "%s/bug%d_over.bin", port_log_dir, n);
    FILE *of = fopen(name, "wb");
    if (of) {
        fwrite(bug_buf + 2 * 400 * 240 * 3, 1, 256 * 192 * 4, of);
        fclose(of);
    }
    port_trace("bug mark %d: files written\n", n);
    /* test48: given back (772 KB of linear memory held for good after the first mark).  Safe here: the render
     * thread touches bug_buf only for a new render_bug_shot while bug_ready is 0, and both come from this thread */
    if (bug_lin)
        linearFree(bug_buf);
    else
        free(bug_buf);
    bug_buf = NULL;
    port_barrier();
    bug_ready = 0;
    return n;
}

/* job 0, after c2d_render: over_edges, over_bars, over_mask (and the mask columns cleared when wide_on) */
static void over_scan(void)
{
    over_bars.n = 0;
    over_mask_l = over_mask_r = 0;
    if (!plane_info[0].has3d || !plane_info[0].over_used) {
        over_edges = 0;
        return;
    }
    u32 *o = (u32 *)plane_rgba[1];
    static u8 full[192], side[192];            /* side: bit 0 left, bit 1 right edge continued by a bar (test35) */
    int nfull = 0, bars_ok = 1;
    /* test35 (console test34, the sniper scope): rows that are not opaque over the whole width but start or end with
     * at least SIDE_RUN pixels of one opaque colour (the black round the scope) are continued on that side too;
     * the other side of such a bar quad is transparent (alpha 0) */
    enum { SIDE_RUN = 16 };
    for (int y = 0; y < 192; y++) {
        const u32 *row = o + y * 256;
        int x = 0;
        while (x < 256 && (row[x] >> 24)) x++;
        full[y] = x == 256;
        side[y] = 0;
        u32 cl = 0, cr = 0;
        if (full[y]) {
            nfull++;
            cl = row[0];
            cr = row[255];
            side[y] = 3;
        } else {
            int a = 0, b = 0;
            while (a < SIDE_RUN && (row[0] >> 24) && row[a] == row[0]) a++;
            while (b < SIDE_RUN && (row[255] >> 24) && row[255 - b] == row[255]) b++;
            if (a == SIDE_RUN) { cl = row[0]; side[y] |= 1; }
            if (b == SIDE_RUN) { cr = row[255]; side[y] |= 2; }
        }
        if (side[y]) {
            int k = over_bars.n - 1;
            if (y && side[y - 1] && k >= 0 && over_bars.cl[k] == cl && over_bars.cr[k] == cr && over_bars.y1[k] == y - 1) {
                over_bars.y1[k] = (u8)y;
            } else if (over_bars.n < OVER_BARS) {
                over_bars.y0[over_bars.n] = over_bars.y1[over_bars.n] = (u8)y;
                over_bars.cl[over_bars.n] = cl;
                over_bars.cr[over_bars.n++] = cr;
            } else {
                bars_ok = 0;
            }
        }
    }
    int ml = 8, mr = 8;
    if (nfull == 192)
        ml = mr = 0;
    for (int y = 0; y < 192 && (ml || mr); y++) {
        if (full[y])
            continue;
        const u32 *row = o + y * 256;
        int k = 0;
        while (k < ml && row[k] == 0xFF000000u) k++;
        ml = k;
        k = 0;
        while (k < mr && row[255 - k] == 0xFF000000u) k++;
        mr = k;
    }
    if (wide_on && (ml || mr)) {
        for (int y = 0; y < 192; y++) {
            if (full[y])
                continue;
            u32 *row = o + y * 256;
            if (!(side[y] & 1))                      /* (a side continued by a bar keeps its pixels) */
                for (int k = 0; k < ml; k++) row[k] = 0;
            if (!(side[y] & 2))
                for (int k = 0; k < mr; k++) row[255 - k] = 0;
        }
    }
    over_mask_l = ml;
    over_mask_r = mr;
    int nl = 0, nr = 0;
    for (int y = 0; y < 192; y++) {
        if (full[y])
            continue;
        nl += !(side[y] & 1) && (o[y * 256 + ml] >> 24) != 0;      /* (a side continued by a bar is covered) */
        nr += !(side[y] & 2) && (o[y * 256 + 255 - mr] >> 24) != 0;
    }
    over_edges = !bars_ok ? 192 : nl < nr ? nl : nr;
}

/* 3D frame prepared for drawing (copied from gx_frame() when a new SWAP_BUFFERS arrived) */
static u32 cur_swap = ~0u;
static volatile u32 r_trig, r_mark, r_late, r_late_trig;   /* picture timing (see "the render thread") */
static u32 pic_trig;                    /* the VBlank the picture being made belongs to */
static int pic_new;                     /* it has a new 3D frame */
static u32 frame_vblank(u32 sw, u32 fallback);
static int n3d;
static float mean_w = 1.f;
static float view3d[4] = {1.f, 1.f, 0.f, 0.f};   /* DS viewport of the 3D frame as scale x,y and offset x,y */
/* test43 (console test42, bug mark pictures): the sniper scope's black is the game's own 3D geometry (the 'over'
 * plane is empty) and reaches only to 2 pixels short of the wide screen's edges - more with the 3D slider up, as
 * each eye shifts it.  While cSniperCam is the active camera (pal_scope from rt.c's cCamera::Set) the wide top
 * screen's 3D is drawn SCOPE_ZOOM larger about the centre (x and y: the circle stays round, its top and bottom
 * lose a few rows), so the mask covers the edges. */
#define SCOPE_ZOOM 1.08f
/* test44 (console test43: the zoom went on and off - "the scope shakes", the gap back at times): the state is
 * what rt.c says at every game picture (h_xhair in cGame::Render and h_cam_set), not a time-out */
static volatile int scope_on;
void pal_scope(int on)
{
    scope_on = on;
}
static float vz = 1.f;                       /* this picture's zoom of the 3D (draw_screen) */
static int view_px[4] = {0, 0, 255, 191};        /* the same in DS pixels: x1, y1, x2, y2 (y from the bottom) */
static GxState *states;
static int nstates;
static C3D_Tex **state_tex;
/* The triangles are sorted into batches: one draw call per GPU set-up (texture, wrap, texture mode, depth
 * write), not per DS state - a DS frame has hundreds of states that differ in bits the GPU never sees. */
typedef struct Batch {
    u32 first, count;                        /* elem: first index in ibuf; else first vertex in lbuf; count triangles */
    u16 state;                               /* a state with this set-up (for bind_state) */
    u8 opaque, zwrite, elem, flat;           /* flat: no stereo shift (HUD drawn as 3D, see take_3d_frame) */
    u8 fog;                                  /* drawn with the DS fog (fog_frame) */
} Batch;
static Batch *batches;
static int nbatch, tris_in;                  /* tris_in: triangles of the DS frame before culling */
static u16 *ekey_of;                         /* per state and flat bit: index of its set-up */
static u32 *tri_slot;                        /* per triangle: its slot (0 opaque / 1 translucent), ~0 = not drawn */
/* time spent per stage since the last render_stats(), in system ticks */
static u64 t_c2d, t_wait, t_3d, t_up, t_draw;
static u64 t_tex, t_redo, t_planes;          /* parts: textures of the 3D frame (in 3d), rewrites and 2D planes (in up) */
static u32 st_decodes;                       /* textures decoded (new or changed) */
static u32 st_bad;                           /* triangles gxc dropped as corrupt (since the last statistics) */
static struct { u32 swap, tris, batches, states, bad; float mean_w; } drawn;   /* the last picture sent to the GPU */
static u64 t_job[2];                         /* composing engine A / B, on whichever thread did it */
static u32 stat_calls, stat_frames, stat_uploads, stat_helped, stat_rests;
static u32 r_skipped, r_drawn;               /* pictures skipped (renderer busy) / drawn since the last statistics */

static const u32 transfer = GX_TRANSFER_FLIP_VERT(0) | GX_TRANSFER_OUT_TILED(0) | GX_TRANSFER_RAW_COPY(0) |
    GX_TRANSFER_IN_FORMAT(GX_TRANSFER_FMT_RGBA8) | GX_TRANSFER_OUT_FORMAT(GX_TRANSFER_FMT_RGB8) |
    GX_TRANSFER_SCALING(GX_TRANSFER_SCALE_NO);

void render_vram_changed(void)
{
    vram_epoch++;
    vram_track();
}

/* ---- diagnostics ---------------------------------------------------------------------------------------------
 * GPU interrupts seen by this process (memory fill 0/1, display transfer, command list) and the state of the GX
 * command queue; written to the trace when a frame does not finish. */
/* citro3d keeps its GX command queue private; the linker wraps GX_BindQueue (Makefile: --wrap) so we see it */
static gxCmdQueue_s *gx_queue;
void __real_GX_BindQueue(gxCmdQueue_s *queue);
void __wrap_GX_BindQueue(gxCmdQueue_s *queue)
{
    gx_queue = queue;
    __real_GX_BindQueue(queue);
}

static volatile u32 gsp_events[4];
static void on_gsp_event(void *arg) { gsp_events[(u32)arg]++; }
int render_gpu_stuck;

void render_gpu_dump(const char *why)
{
    gxCmdQueue_s *q = gx_queue;
    port_trace("GPU: %s. events: fill0 %lu fill1 %lu transfer %lu cmdlist %lu\n", why, gsp_events[0],
               gsp_events[1], gsp_events[2], gsp_events[3]);
    if (!q) {
        port_trace("GPU: no command queue bound\n");
        return;
    }
    port_trace("GPU: queue entries %u, submitted %u, completed %u\n", q->numEntries, q->curEntry, q->lastEntry);
    port_trace("GPU: last picture sent: 3D frame %lu, %lu triangles, %lu batches, %lu states, depth %.3g\n",
               drawn.swap, drawn.tris, drawn.batches, drawn.states, (double)drawn.mean_w);
    static const char *names[] = {"dma", "command list", "memory fill", "display transfer", "texture copy", "flush"};
    for (u32 i = 0; i < q->numEntries && i < 12; i++) {
        const u32 *d = q->entries[i].data;
        u32 id = d[0] & 0xFF;
        port_trace("GPU:  [%lu] %s %08lX %08lX %08lX %08lX %08lX %08lX %08lX%s\n", i, id < 6 ? names[id] : "?",
                   d[1], d[2], d[3], d[4], d[5], d[6], d[7],
                   i < q->lastEntry ? " done" : (i < q->curEntry ? " <- waiting for this one" : ""));
    }
}

/* C3D_FrameBegin that gives up after 3 seconds instead of waiting forever */
static int frame_begin_timed(void)
{
    u64 t0 = svcGetSystemTick();
    while (!C3D_FrameBegin(C3D_FRAME_NONBLOCK)) {
        if (svcGetSystemTick() - t0 > 3ull * SYSCLOCK_ARM11)
            return 0;
        svcSleepThread(300000);
    }
    return 1;
}

/* ---- textures ------------------------------------------------------------------------------------------------ */
static u32 tex_bits(u32 fmt)
{
    static const u8 bits[8] = {0, 8, 2, 4, 8, 2, 8, 16};
    return bits[fmt & 7];
}

static u32 hash_bytes(const GxMem *m, u32 addr, u32 len, int pal)
{
    u32 h = 2166136261u;
    st_rehash += len;
    while (len) {
        const u8 *base;
        u32 slot_size, off;
        if (pal) { base = m->pal[(addr >> 14) & 7]; slot_size = 0x4000; off = addr & 0x3FFF; }
        else     { base = m->tex[(addr >> 17) & 3]; slot_size = 0x20000; off = addr & 0x1FFFF; }
        u32 n = slot_size - off;
        if (n > len) n = len;
        if (base) {
            const u32 *p = (const u32 *)(base + (off & ~3u));
            for (u32 i = 0; i < (n + 3) / 4; i++)
                h = (h ^ p[i] ^ (p[i] >> 16)) * 16777619u;   /* high half folded in: plain word FNV let a
                                                                 * change in the top bits only reach the top bits */
        } else {
            h = (h ^ 0xDEAD) * 16777619u;
        }
        addr += n;
        len -= n;
    }
    return h;
}

/* The hash of a texture in three parts (test28): the texels, the 4x4 block info halfwords (format 5 only) and
 * the palette colours.  The returned combined value is exactly the one of test27 (change detection unchanged);
 * the parts only tell what changed (decode causes) and are the key for replacement textures later.  pt = NULL:
 * the parts are not needed (notexcause.txt). */
typedef struct TexParts { u32 tex, idx, pal; } TexParts;

/* PSP cars (hdcars.c): a state whose PLTT_BASE carries an atlas id above its 13 bits (gxc.c, command 0x2C) reads its
 * texels from that atlas of hdcars.bin instead of the texture VRAM - as texture slot 0 at address 0 - and its colours
 * from the palette VRAM as usual (the car's own palette: the atlas indices follow the DS vehicle palette layout).
 * get_texture keeps the whole pb as its cache key, so every colour / atlas pair is its own entry. */
static const GxMem *xmem(const GxMem *m, u32 *tp, u32 *pb, GxMem *tmp)
{
    if (!(*pb >> 16))
        return m;
    *tmp = *m;
    tmp->tex[0] = hdcars_atlas(*pb >> 16);
    tmp->tex[1] = tmp->tex[2] = tmp->tex[3] = NULL;
    *tp &= ~0xFFFFu;
    *pb &= 0x1FFF;
    return tmp;
}

static u32 tex_hash(const GxMem *m, u32 tp, u32 pb, TexParts *pt)
{
    GxMem xm;
    m = xmem(m, &tp, &pb, &xm);
    u32 fmt = (tp >> 26) & 7, w = 8u << ((tp >> 20) & 7), h = 8u << ((tp >> 23) & 7);
    u32 addr = (tp & 0xFFFF) * 8;
    u32 hsh = hash_bytes(m, addr, w * h * tex_bits(fmt) / 8, 0);
    if (pt) { pt->tex = hsh; pt->idx = pt->pal = 0; }
    if (fmt == 5) {
        /* 4x4 compressed: every block has an info halfword in slot 1 that points to its own 4 colours anywhere in
         * the 64 KB palette memory (console test21: offsets up to 0xFFF8 past PLTT_BASE).  Until test21 only the
         * first 1 KB after PLTT_BASE was checked, so colours that arrived after the first decode were never seen
         * and the object stayed black (the flags at the flagpoles).  Now the info and exactly the 8 palette bytes
         * each block uses are hashed. */
        u32 info = 0x20000 + ((addr & 0x1FFFF) >> 1) + (addr >= 0x40000 ? 0x10000 : 0);
        const u8 *ib = m->tex[1];
        u32 pbase = (pb & 0x1FFF) * 16, nb = w * h / 16, hi = 2166136261u, hx = hi, hp = hi;
        st_rehash += nb * 10;
        if (!ib) {
            hi = (hi ^ 0xDEAD) * 16777619u;
            hx = hi;
        } else {
            const u16 *ip = (const u16 *)(ib + (info & 0x1FFFE));
            for (u32 b = 0; b < nb; b++) {
                u32 pi = ip[b], po = (pbase + (pi & 0x3FFF) * 4) & 0x1FFFC;
                const u8 *ps = m->pal[po >> 14];
                u32 c0 = ps ? *(const u32 *)(ps + (po & 0x3FFF)) : 0xDEAD;
                u32 po2 = (po + 4) & 0x1FFFC;
                const u8 *ps2 = m->pal[po2 >> 14];
                u32 c1 = ps2 ? *(const u32 *)(ps2 + (po2 & 0x3FFF)) : 0xDEAD;
                hi = (((hi ^ pi) * 16777619u ^ c0) * 16777619u ^ c1) * 16777619u;
                if (pt) {
                    hx = (hx ^ pi) * 16777619u;
                    hp = ((hp ^ c0) * 16777619u ^ c1) * 16777619u;
                }
            }
        }
        if (pt) { pt->idx = hx; pt->pal = hp; }
        return hsh ^ hi * 3;
    }
    if (fmt != 7) {
        u32 pbase = (fmt == 2) ? (pb & 0x1FFF) * 8 : (pb & 0x1FFF) * 16;
        u32 plen = fmt == 2 ? 8 : fmt == 3 ? 32 : fmt == 1 ? 64 : fmt == 6 ? 16 : 512;
        u32 ph = hash_bytes(m, pbase, plen, 1);
        if (pt) pt->pal = ph;
        hsh ^= ph * 7;
    }
    return hsh;
}

/* ---- why textures are decoded (test28) ---------------------------------------------------------------------------
 * test27 on the console: 60-150 decodes per second in the city, 11-17 ms of "redo" in heavy seconds, and no way
 * to tell from the log which textures and why.  Every decode gets one cause:
 *   new      a texture not in the cache, empty slot;   evict  ... replacing another texture (the cache is full);
 *   then for a cached texture whose bytes changed, the first that applies:
 *   loading  a bank of its slots is in LCDC mode right now: the game is still loading into it, the decode may see
 *            half the data (holding such decodes back is the test30 idea);
 *   repeat   this content (address, palette, hash) was decoded at this address before: textures that take turns in
 *            one place (a cache by content would save these);
 *   pal      only the palette changed (palette animation);  texel  the texels / 4x4 block info changed. */
enum { TC_NEW, TC_EVICT, TC_TEXEL, TC_PAL, TC_REPEAT, TC_LOADING };
static const char *const tc_name[6] = {"new", "evict", "texel", "pal", "repeat", "loading"};
static u32 seen[4096];                          /* contents decoded before: direct-mapped set of seen_key() */

static inline u32 seen_key(u32 key_tp, u32 pb, u32 hash)
{
    return ((key_tp * 2654435761u) ^ (pb * 2246822519u) ^ (hash * 3266489917u)) | 1;
}

/* the VRAM slots a texture reads: bits 0-3 texture slots, 4-11 palette slots (as vram_tex_loading) */
static u32 tex_slots(u32 tp, u32 pb)
{
    u32 fmt = (tp >> 26) & 7, w = 8u << ((tp >> 20) & 7), h = 8u << ((tp >> 23) & 7);
    u32 addr = (tp & 0xFFFF) * 8, len = w * h * tex_bits(fmt) / 8, mask = 0;
    for (u32 a = addr & ~0x1FFFFu, n = 0; a < addr + len && n < 4; a += 0x20000, n++)
        mask |= 1u << ((a >> 17) & 3);
    if (fmt == 5)
        mask |= 2;                                              /* the block info */
    if (fmt != 7) {
        u32 pbase = (fmt == 2) ? (pb & 0x1FFF) * 8 : (pb & 0x1FFF) * 16;
        u32 plen = fmt == 2 ? 8 : fmt == 3 ? 32 : fmt == 1 ? 64 : fmt == 6 ? 16 : fmt == 5 ? 0x10000 : 512;
        for (u32 a = pbase & ~0x3FFFu, n = 0; a < pbase + plen && n < 8; a += 0x4000, n++)
            mask |= 16u << ((a >> 14) & 7);
    }
    return mask;
}

static int changed_cause(const TexEnt *e, u32 tp, u32 pb, u32 hh, const TexParts *pt)
{
    if (vram_tex_loading() & tex_slots(tp, pb))
        return TC_LOADING;
    if (seen[seen_key(e->tp, pb, hh) >> 20] == seen_key(e->tp, pb, hh))
        return TC_REPEAT;
    if (pt->tex == e->h_tex && pt->idx == e->h_idx)
        return TC_PAL;
    return TC_TEXEL;
}

static void note_decode(TexEnt *e, int cause)
{
    if (!tex_causes)
        return;
    u32 k = seen_key(e->tp, e->pb, e->hash);
    seen[k >> 20] = k;
    st_cause[cause]++;
    if (e->ndec < 0xFFFF) { e->ndec++; e->dc[cause]++; }
}

/* every 10 s (render thread): the five textures decoded most often, to the trace */
static void tex_top(void)
{
    static u64 last;
    u64 t = svcGetSystemTick();
    if (!tex_causes || t - last < 10ull * SYSCLOCK_ARM11)
        return;
    last = t;
    int top[5] = {-1, -1, -1, -1, -1};
    for (int i = 0; i < TEX_CACHE; i++) {
        if (!cache[i].valid || !cache[i].ndec)
            continue;
        for (int k = 0; k < 5; k++)
            if (top[k] < 0 || cache[i].ndec > cache[top[k]].ndec) {
                for (int j = 4; j > k; j--) top[j] = top[j - 1];
                top[k] = i;
                break;
            }
    }
    /* two trace lines (places 1-3, 4-5): port_trace formats into 256 bytes, and five entries can pass that (up to
     * 53 characters each with 1024x1024 sizes and 5-digit counts; the emulator route already reached 244), which
     * would cut off the newline and glue the next trace line onto this one */
    for (int k0 = 0; k0 < 5 && top[k0] >= 0; k0 += 3) {
        char line[256];
        int n = snprintf(line, sizeof line, "tex top 10 s (picture %lu, %d-%d):", frame_no, k0 + 1, k0 + 3 < 5 ? k0 + 3 : 5);
        for (int k = k0; k < k0 + 3 && k < 5 && top[k] >= 0 && n > 0 && n < (int)sizeof line; k++) {
            const TexEnt *e = &cache[top[k]];
            int c = 0;
            for (int j = 1; j < 6; j++)
                if (e->dc[j] > e->dc[c]) c = j;
            n += snprintf(line + n, sizeof line - (u32)n, " %s%08lX/%04lX %lux%lu f%lu %u x (%s %u)", k > k0 ? "| " : "",
                          e->tp, e->pb, 8ul << ((e->tp >> 20) & 7), 8ul << ((e->tp >> 23) & 7), (e->tp >> 26) & 7, e->ndec,
                          tc_name[c], e->dc[c]);
        }
        port_trace("%s\n", line);
    }
    if (st_redo_n)
        port_trace("tex redo 10 s: %lu queued decodes, %lu of them found the bytes changed again (noredohash.txt: not looked)\n",
                   st_redo_n, st_redo_newer);
    st_redo_n = st_redo_newer = 0;
    for (int i = 0; i < TEX_CACHE; i++) {
        cache[i].ndec = 0;
        memset(cache[i].dc, 0, sizeof cache[i].dc);
    }
}

static GPU_TEXTURE_WRAP_PARAM wrap_mode(int repeat, int flip)
{
    if (!repeat) return GPU_CLAMP_TO_EDGE;
    return flip ? GPU_MIRRORED_REPEAT : GPU_REPEAT;
}

/* ---- textures the GPU may be drawing ---------------------------------------------------------------------------
 * The 3D frame is prepared while the GPU may still be drawing the previous picture (see render_do): C3D_FrameBegin
 * waits for the whole GX queue of the picture before (gxCmdQueueWait, then the queue is cleared), so exactly one
 * picture can be in flight while take_3d_frame runs - the one sent by the previous render_do.  It draws the
 * state_tex[] of the last REAL take, which may be older than that picture: a picture without a new 3D frame
 * (take_3d_frame returns early, no get_texture call) draws the textures of the previous take again.  test27 kept a
 * texture safe while e->used + 1 >= frame_no, i.e. used by the previous picture's take; after a picture that
 * repeated an older 3D frame that test failed for textures the GPU was drawing right then, and the immediate path
 * rewrote them, the victim path even deleted them (C3D_TexDelete; C3D_TexInit could hand the memory to a new
 * texture at once).  Since test28: in flight is everything used by the last real take or this one
 * (e->used >= tex_guard, tex_guard = the picture of the previous take).  Strictly more careful than before;
 * st_tex_inflight counts the decodes the old rule would have done under the GPU (with notexguard.txt: did). */
static u32 last_take_pic, tex_guard;

static int tex_busy(const TexEnt *e, int count)
{
    if (!overlap_ok)
        return 0;
    int old_rule = e->used + 1 >= frame_no, new_rule = e->used >= tex_guard;
    if (count && new_rule && !old_rule)                     /* count: a decode is asked for (not the victim path) */
        st_tex_inflight++;
    return tex_guard_on ? new_rule : old_rule;
}

/* decode into the entry's texture and flush it.  test28: gx_decode_pica writes the GPU layout directly (RGBA5551
 * for most formats, see gxtex.c); notex16.txt: the test27 path (decode to RGBA8 in tex_scratch, then swizzle). */
/* test46: transparent texels (alpha 0) take the colour of an opaque 4-neighbour (alpha stays 0), so bilinear
 * filtering does not blend the DS's "colour 0" (often black) into the edges of cut-out textures.  With nearest
 * sampling nothing changes: the alpha test drops those texels anyway.  The data is in the PICA's Morton-tiled
 * layout; neighbours are found through the same tiling (rows counted from either end: the relation is symmetric).
 * test48 (console test47: about +0.7 ms per decode): a linear scan first returns at once for a texture that is all
 * opaque or all transparent (most of them); then a bit mask of the opaque texels, row by row, grown by one texel
 * in all 8 directions, so a transparent texel far from any opaque one (most of a sprite) costs one bit test instead
 * of 8 lookups; then one pass in memory order over the transparent texels - (x, y) from the tile number and the
 * inverse of the Morton order inside the 8x8 tile (tb_ix / tb_iy).  The result does not depend on the order:
 * sources are opaque texels, bled ones keep alpha 0.  A texel with no opaque 4-neighbour takes a diagonal one
 * (outline corners kept colour 0, often black, and leaked it into the filtered corner samples).  Edges wrap, as the
 * texture coordinates may.  Textures over BLEED_MASK words of mask (e.g. 512x512) skip the mask.  Returns the
 * texels changed. */
static const u8 tb_mx[8] = {0, 1, 4, 5, 16, 17, 20, 21}, tb_my[8] = {0, 2, 8, 10, 32, 34, 40, 42};
static u8 tb_ix[64], tb_iy[64];              /* inverse of tb_mx / tb_my: Morton index in a tile -> x, y */
#define BLEED_MASK 4096
static u32 tb_mask[BLEED_MASK], tb_near[BLEED_MASK];   /* opaque texels / with an opaque one in the 3x3 around */
static inline u32 tb_off(u32 x, u32 y, u32 w)
{
    return (((y >> 3) * (w >> 3) + (x >> 3)) << 6) + tb_mx[x & 7] + tb_my[y & 7];
}
static inline u32 tb_alpha(const void *p, u32 i, int bytes)
{
    return bytes == 2 ? ((const u16 *)p)[i] & 1u : ((const u32 *)p)[i] & 0xFFu;   /* RGBA5551 bit 0 / RGBA8 A,B,G,R */
}
static u32 st_bleed;
static inline __attribute__((always_inline)) u32 tex_bleed_t(void *data, u32 w, u32 h, const int bytes)
{
    static const s8 dx[8] = {1, -1, 0, 0, 1, -1, 1, -1}, dy[8] = {0, 0, 1, -1, 1, 1, -1, -1};
    u32 n = w * h, done = 0;
    if (!tb_ix[63]) {
        for (u32 x = 0; x < 8; x++)
            for (u32 y = 0; y < 8; y++) {
                tb_ix[tb_mx[x] + tb_my[y]] = (u8)x;
                tb_iy[tb_mx[x] + tb_my[y]] = (u8)y;
            }
    }
    if (bytes == 2) {
        const u32 *q = data;
        u32 all = 0x00010001u, any = 0;
        for (u32 i = 0; i < n / 2; i++) {
            u32 v = q[i] & 0x00010001u;
            all &= v;
            any |= v;
        }
        if (all == 0x00010001u || !any)
            return 0;                                        /* nothing transparent, or nothing to take from */
    } else {
        const u32 *q = data;
        int opaque = 0, clear = 0;
        for (u32 i = 0; i < n && !(opaque && clear); i++) {
            if (q[i] & 0xFF)
                opaque = 1;
            else
                clear = 1;
        }
        if (!opaque || !clear)
            return 0;
    }
    u32 tws = 0;                                             /* log2 of the tiles per row */
    while ((8u << tws) < w)
        tws++;
    u32 wpr = w >= 32 ? w >> 5 : 1;                          /* mask words per row */
    int masked = wpr * h <= BLEED_MASK;
    if (masked) {
        memset(tb_mask, 0, wpr * h * 4);
        for (u32 i = 0; i < n; i++)
            if (tb_alpha(data, i, bytes)) {
                u32 t = i >> 6, m = i & 63;
                u32 x = ((t & ((1u << tws) - 1)) << 3) | tb_ix[m], y = ((t >> tws) << 3) | tb_iy[m];
                tb_mask[y * wpr + (x >> 5)] |= 1u << (x & 31);
            }
        u32 wm = w >= 32 ? ~0u : (1u << w) - 1;
        for (u32 y = 0; y < h; y++) {
            const u32 *a = &tb_mask[((y - 1) & (h - 1)) * wpr], *b = &tb_mask[y * wpr], *c = &tb_mask[((y + 1) & (h - 1)) * wpr];
            u32 *o = &tb_near[y * wpr];
            if (w < 32) {
                u32 r = a[0] | b[0] | c[0];
                o[0] = (r | (r << 1) | (r >> (w - 1)) | (r >> 1) | (r << (w - 1))) & wm;
            } else {
                for (u32 k = 0; k < wpr; k++) {
                    u32 kl = (k + wpr - 1) % wpr, kr = (k + 1) % wpr;
                    u32 r = a[k] | b[k] | c[k], rl = a[kl] | b[kl] | c[kl], rr = a[kr] | b[kr] | c[kr];
                    o[k] = r | (r << 1) | (rl >> 31) | (r >> 1) | (rr << 31);
                }
            }
        }
    }
    for (u32 i = 0; i < n; i++) {
        if (tb_alpha(data, i, bytes))
            continue;
        u32 t = i >> 6, m = i & 63;
        u32 x = ((t & ((1u << tws) - 1)) << 3) | tb_ix[m], y = ((t >> tws) << 3) | tb_iy[m];
        if (masked && !(tb_near[y * wpr + (x >> 5)] >> (x & 31) & 1))
            continue;                                        /* no opaque texel in the 3x3 around */
        for (int k = 0; k < 8; k++) {
            u32 j = tb_off((x + (u32)dx[k]) & (w - 1), (y + (u32)dy[k]) & (h - 1), w);
            if (tb_alpha(data, j, bytes)) {
                if (bytes == 2)
                    ((u16 *)data)[i] = (u16)(((const u16 *)data)[j] & ~1u);
                else
                    ((u32 *)data)[i] = ((const u32 *)data)[j] & ~0xFFu;
                done++;
                break;
            }
        }
    }
    return done;
}
static u32 tex_bleed(void *data, u32 w, u32 h, int bytes)     /* (one copy per texel size: no test per texel) */
{
    u32 done = bytes == 2 ? tex_bleed_t(data, w, h, 2) : tex_bleed_t(data, w, h, 4);
    st_bleed += done;
    return done;
}

/* test48: formats 1 (A3I5), 5 (4x4 compressed), 6 (A5I3), 7 (direct, alpha bit) can always have alpha-0 texels,
 * the palette formats 2/3/4 only with "colour 0 transparent" (TEXIMAGE_PARAM bit 29, gxtex.c) */
static int tex_may_clear(u32 tp)
{
    u32 fmt = (tp >> 26) & 7;
    return fmt == 1 || fmt == 5 || fmt == 6 || fmt == 7 || ((tp >> 29) & 1);
}

/* the bleed of an entry's texels (render thread), timed; the caller flushes */
static void tex_bleed_ent(TexEnt *e)
{
    u64 t0 = svcGetSystemTick();
    tex_bleed(e->tex.data, e->tex.width, e->tex.height, e->tex.fmt == GPU_RGBA5551 ? 2 : 4);
    t_bleed += svcGetSystemTick() - t0;
    st_bled++;
}

static void tex_decode(TexEnt *e, const GxMem *m, u32 tp, u32 pb)
{
    GxMem xm;
    m = xmem(m, &tp, &pb, &xm);
    if (tex16) {
        gx_decode_pica(m, tp, pb, e->tex.data);
    } else {
        gx_decode_texture(m, tp, pb, tex_scratch);
        gx_swizzle_pica(tex_scratch, 8u << ((tp >> 20) & 7), 8u << ((tp >> 23) & 7), (u8 *)e->tex.data);
    }
    /* test46 bled at every decode (smoothing on or off); test48 only when it can be seen */
    int may_clear = tex_may_clear(tp);
    if (smooth_on && may_clear)
        tex_bleed_ent(e);
    e->bled = smooth_on || !may_clear;
    r_flush(e->tex.data, e->tex.size);
}

/* rewrites of textures the picture in flight uses wait until the GPU is idle (after FrameBegin).  One entry per
 * cached texture at most (TexEnt.queued), so the queue cannot overflow.  Until test28 nothing enforced that: the
 * game thread bumps vram_epoch at every VRAMCNT write (render_vram_changed) while take_3d_frame runs, so a texture
 * that several states use was hashed again later in the same take and, if its bytes had changed again, queued a
 * second time (a review harness running this code overflowed redo[] that way) - and decoded twice.  The one queued
 * decode reads the VRAM after FrameBegin, i.e. the newest content anyway. */
#define MAX_REDO TEX_CACHE
static struct { TexEnt *e; u32 tp, pb; } redo[MAX_REDO];
static int n_redo;
static GxMem redo_mem;

/* The queued decode reads the VRAM as it is after FrameBegin, up to a whole picture after the lookup that hashed it
 * (the game thread keeps writing meanwhile).  Until test28 e->hash stayed the lookup's: if the bytes changed in
 * between, the texture showed the newer content under the older hash, and when the game later put the older content
 * back (textures that take turns in one place: "repeat", 2/3 of all decodes on the emulator route) the check found
 * the old hash again and kept the wrong picture until the next change.  A review harness running this code with
 * writes during the take found such textures after every redo.  Now the bytes are hashed again right before the
 * decode, so hash and picture belong together as on the immediate path.  noredohash.txt: the test27 way. */
static void textures_redo(void)
{
    for (int i = 0; i < n_redo; i++) {
        TexEnt *e = redo[i].e;
        st_decodes++;
        st_redo_n++;
        if (redo_rehash) {
            TexParts pt;
            u32 hh = tex_hash(&redo_mem, redo[i].tp, redo[i].pb, tex_causes ? &pt : 0);
            if (hh != e->hash) {
                st_redo_newer++;
                e->hash = hh;
                if (tex_causes) { e->h_tex = pt.tex; e->h_idx = pt.idx; e->h_pal = pt.pal; }
            }
        }
        tex_decode(e, &redo_mem, redo[i].tp, redo[i].pb);
        e->queued = 0;
    }
    n_redo = 0;
}

/* test48, render thread, once per picture: smoothing switched on -> the trace says how many cached textures wait for
 * their bleed, and how long the lazy bleed took (counted every 30 pictures, given up after 600).  The stats lines
 * show only the worst second of 10, which seldom is the one right after the menu. */
static void lazy_watch(void)
{
    static int was, pending;
    static u32 from;
    if (smooth_on != was) {
        was = smooth_on;
        pending = 0;
        if (smooth_on && frame_no > 1) {
            u32 left = 0;
            for (int i = 0; i < TEX_CACHE; i++)
                left += cache[i].valid && !cache[i].bled;
            port_trace("render: smoothing switched on at picture %lu: %lu cached textures to bleed (%d per picture)\n",
                       frame_no, left, BLEED_LAZY);
            pending = left > 0;
            from = frame_no;
            lazy_run = 0;
        }
    }
    if (pending && (frame_no - from) % 30 == 0) {
        u32 left = 0;
        for (int i = 0; i < TEX_CACHE; i++)
            left += cache[i].valid && !cache[i].bled;
        if (!left || frame_no - from >= 600) {
            port_trace("render: lazy bleed %lu textures in %lu pictures, %lu not bled (not drawn since)\n", lazy_run,
                       frame_no - from, left);
            pending = 0;
        }
    }
}

static C3D_Tex *get_texture(const GxMem *m, u32 tp, u32 pb)
{
    u32 fmt = (tp >> 26) & 7;
    if (!fmt || ((pb >> 16) && !hdcars_atlas(pb >> 16)))   /* (an atlas that is not there: untextured) */
        return 0;
    u32 key_tp = tp & 0x3FF0FFFF;                           /* address, size, format, colour-0 flag */
    TexEnt *e = 0, *victim = &cache[0];
    /* a DS frame has several hundred states and most of them repeat a texture: look in a small hash table
     * first, the walk through the whole cache (384 entries per state) is only for the misses */
    static u16 quick[1024];
    u32 qh = ((key_tp * 2654435761u) ^ (pb * 2246822519u)) >> 22;
    u32 qi = quick[qh];
    if (qi && cache[qi - 1].valid && cache[qi - 1].tp == key_tp && cache[qi - 1].pb == pb)
        e = &cache[qi - 1];
    else
        for (int i = 0; i < TEX_CACHE; i++) {
            TexEnt *c = &cache[i];
            if (c->valid && c->tp == key_tp && c->pb == pb) { e = c; break; }
            if (!c->valid) { victim = c; continue; }
            if (victim->valid && c->used < victim->used) victim = c;
        }
    u32 w = 8u << ((tp >> 20) & 7), h = 8u << ((tp >> 23) & 7);
    if (w * h * 4 > TEX_SCRATCH)
        return 0;
    TexParts pt;
    TexParts *ptp = tex_causes ? &pt : 0;
    if (e) {
        /* looked at again when VRAMCNT changed (a texture load) and, as a safety net, every 30 pictures: an update
         * that came without a VRAMCNT change is then picked up within half a second ("stale" in the log) */
        u32 ep = vram_epoch;
        int periodic = frame_no - e->checked >= 30;
        if (e->epoch != ep || periodic) {
            u32 hh = tex_hash(m, tp, pb, ptp);
            if (e->epoch == ep && hh != e->hash)
                st_tex_stale++;
            e->epoch = ep;
            e->checked = frame_no;
            if (hh != e->hash) {
                int cause = ptp ? changed_cause(e, tp, pb, hh, ptp) : TC_TEXEL;
                u32 old_hash = e->hash;
                e->hash = hh;
                if (e->queued) {
                    /* already in redo[] from an earlier state of this take: that decode comes after FrameBegin and
                     * sees this content (or newer), one decode is enough */
                } else if (tex_busy(e, 1)) {                    /* in use by the picture in flight: later */
                    if (n_redo >= MAX_REDO) {                   /* cannot happen (one entry per texture): no overrun */
                        e->hash = old_hash;                     /* not decoded: the next check tries again */
                        st_tex_refused++;
                        return 0;
                    }
                    redo[n_redo].e = e; redo[n_redo].tp = tp; redo[n_redo].pb = pb;
                    n_redo++;
                    e->queued = 1;
                    note_decode(e, cause);
                } else {
                    tex_decode(e, m, tp, pb);
                    st_decodes++;
                    note_decode(e, cause);
                }
            }
            if (ptp) { e->h_tex = pt.tex; e->h_idx = pt.idx; e->h_pal = pt.pal; }
        }
        /* test48: smoothing switched on - a texture decoded while it was off gets its bleed now, BLEED_LAZY per
         * picture (no hitch at the switch; until then its edges may show the DS's colour 0 for a few pictures).
         * One the picture in flight uses is decoded again after FrameBegin instead (redo[], as a changed one). */
        if (smooth_on && !e->bled && !e->queued && lazy_left > 0) {
            lazy_left--;
            st_lazy++;
            lazy_run++;
            if (!tex_busy(e, 0)) {
                tex_bleed_ent(e);
                r_flush(e->tex.data, e->tex.size);
                e->bled = 1;
            } else if (n_redo < MAX_REDO) {
                redo[n_redo].e = e; redo[n_redo].tp = tp; redo[n_redo].pb = pb;
                n_redo++;
                e->queued = 1;
            }
        }
    } else {
        e = victim;
        if (e->valid && (e->queued || tex_busy(e, 0))) {
            st_tex_refused++;
            return 0;                                           /* every slot is in use by the picture in flight */
        }
        int cause = e->valid ? TC_EVICT : TC_NEW;
        if (e->valid)
            C3D_TexDelete(&e->tex);
        e->valid = 0;
        /* test28: RGBA5551 for the formats gx_decode_pica writes in 16 bits (half the memory) */
        GPU_TEXCOLOR gf = tex16 && gx_pica_bytes(fmt) == 2 ? GPU_RGBA5551 : GPU_RGBA8;
        if (!C3D_TexInit(&e->tex, (u16)w, (u16)h, gf)) {
            st_tex_nomem++;
            return 0;
        }
        e->valid = 1;
        e->tp = key_tp;
        e->pb = pb;
        e->epoch = vram_epoch;
        e->checked = frame_no;
        e->hash = tex_hash(m, tp, pb, ptp);
        if (ptp) { e->h_tex = pt.tex; e->h_idx = pt.idx; e->h_pal = pt.pal; }
        e->ndec = 0;
        memset(e->dc, 0, sizeof e->dc);
        st_decodes++;
        tex_decode(e, m, tp, pb);
        note_decode(e, cause);
        C3D_TexSetFilter(&e->tex, GPU_NEAREST, GPU_NEAREST);
    }
    e->used = frame_no;
    quick[qh] = (u16)(e - cache + 1);
    return &e->tex;
}

/* ---- the 3D frame -------------------------------------------------------------------------------------------- */
/* line segments of the frame (wireframe polygons and polygons with two identical corners) */
#define MAX_LINES 768
static struct { const GxVert *a, *b; int state, wire, flat; } lines[MAX_LINES];
static u32 stat_flat;                         /* triangles without perspective in the last 3D frame */
static u32 stat_cut[4];                       /* the last 3D frame's stereo cuts: cut, added, left whole (outside, full) */
static int line_flat;                        /* the triangle whose edges are being added has no perspective */
static int nlines;
static u32 stat_lines;

static int same_pos(const GxVert *a, const GxVert *b)
{
    return a->x == b->x && a->y == b->y && a->z == b->z && a->w == b->w;
}

static void add_line(const GxVert *a, const GxVert *b, int state)
{
    if (nlines >= MAX_LINES || a->w <= 1e-6f || b->w <= 1e-6f)
        return;
    lines[nlines].a = a;
    lines[nlines].b = b;
    lines[nlines].state = state;
    lines[nlines].wire = ((states[state].attr >> 16) & 31) == 0;
    lines[nlines].flat = line_flat;
    nlines++;
}

/* ---- stereo depth ------------------------------------------------------------------------------------------------
 * The shift of a point between the two eyes is E * (1 - conv / w): none at depth conv (the screen plane), growing
 * towards E far away, negative - in front of the screen, unbounded - for anything closer than conv.
 * Until test15 conv was the average depth of the scene and E fixed: the street was on the screen plane and
 * everything above it (roofs, lamp posts, the wires across the street) came out of the screen, the closer to the
 * camera the further - at full slider by a large part of the screen, which nobody can fuse (console test15: "the
 * wires get into the camera, headache").
 * Now the scene lies BEHIND the screen, like in the 3DS's own top-down games: the screen plane is put at the near
 * end of what is visible (the depth that only ST_TAIL of the picture's area is closer than), the far end (ST_TAIL
 * of the area is further) gets the shift ST_FAR, and the shader clamps every shift to -ST_POP .. ST_DEEP.  The
 * values are shifts per eye at full slider in units of half the screen width (0.01 = 2 pixels).  Both reference
 * depths follow the scene smoothly (ST_FOLLOW per 3D frame) so that the depth does not pump. */
/* test16 on the console: "much better, nothing gets into the eyes any more, but less impressive - can it be
 * stronger?"  So: 11 pixels per eye at the far end instead of 7 (22 between the eyes at full slider, about one
 * degree on the XL's screen - the usual comfort limit), and the screen plane a little deeper into the scene (12 %
 * of the picture is in front of it instead of 8 %), with the pop-out still clamped (3 pixels per eye). */
#define ST_FAR 0.055f
#define ST_DEEP 0.07f
#define ST_POP 0.016f
#define ST_TAIL 0.08f
#define ST_TAIL_NEAR 0.12f
#define ST_MIN_RANGE 0.25f                   /* a nearly flat scene is not stretched to the full depth */
#define ST_FOLLOW 0.2f
#define ST_BINS 128
/* test28: the user saw the 3D depth jump on the console in the scripted drive from the airport, when the camera
 * ran into a house or a wire.  The emulator rig (stereo trace of the intro drive, DS frames 5790-8970, 1124 3D
 * frames) showed why: a wire or a pole right in front of the camera - ONE triangle at w 0.2-0.5 against a street at
 * w 15-40 - covers 15-28 % of the picture's area, so it became the near tail; the near reference jumped up to 270x
 * in one frame, the old rule took that as a cut and moved the screen plane at once, and back 3-10 frames later
 * (38 steps over 8 %, 22 over 50 %).  Now:
 *  - triangles more than ST_NEAR_CUT times nearer than the median depth (by area) are intruders: together they
 *    count for at most ST_NEAR_CAP of the area (in the drive they were 1-8 triangles; in half of all frames there
 *    are none).  What they still show in front of the screen plane is limited by the shader's pop-out clamp.
 *    The histogram's range is taken without them (see the rebuild below), so they move neither tail.
 *  - the screen plane and the range follow the scene in steps of at most ST_STEP_AWAY per 3D frame (ST_STEP_NEAR
 *    when the scene comes closer: the pop-out is reduced faster); only a real cut (more than 2x off for 2 3D
 *    frames in a row) is eased faster, over ST_CUT_FRAMES 3D frames (0.4 s at 30 3D frames per second) whatever
 *    its size, instead of snapping in one.
 * Checked on the Mac against the emulator's trace of the drive (one STEREO line per 3D frame, emulator build): no
 * step over 12 % (screen plane) or 8 % (range) outside a cut, the scene still followed.  nostereosmooth.txt = the
 * rule before test28. */
/* test28 on the console: no more jumps, "but the 3D used to look more impressive" - the user wants a clear
 * difference between 3D off and on that does not get in the way.  test29:
 *  - the slider: the test28 strength (above) is now the MIDDLE of the slider; from there to the top it grows to
 *    st_max (1.5 = 16 pixels per eye at the far end): everyone picks their own strength on the slider.
 *  - out of the screen: what is in front of the screen plane (roofs, lamp posts, trees - the nearest 12 % of the
 *    picture) may come out up to st_pop (0.032: 6 pixels per eye at test28 strength) instead of 3 pixels, which
 *    flattened all of it onto one plane.  The intruders (a wire or a pole right at the camera, the console test15
 *    headache) get less, not more: below ST_INTR_W of the screen plane's depth the allowed pop-out falls with the
 *    depth towards nothing (port.v.pica; since test33 a straight line from ST_KNEE_X of that depth, see the stereo
 *    cuts), so they lie near the screen surface like a window frame.
 *  stereo.txt "MAX POP" (e.g. "1.5 0.032") overrides both; nostereo29.txt = the test28 rule (slider linear up to
 *  the test28 strength, pop-out 3 pixels, no fade).
 * test30: both come from the port menu ("3D strength" 1.00..2.00 = st_max, "Pop-out" low/mid/high = st_pop
 * 0.016/0.032/0.045, port_set), read on every picture; what stereo.txt gives still wins (st_file). */
#define ST_POP29 0.032f
#define ST_MAX29 1.5f
#define ST_INTR_W 0.5f                       /* full pop-out down to half the screen plane's depth */
static int st29 = 1;                         /* 0: nostereo29.txt */
static float st_max = ST_MAX29, st_pop = ST_POP29;   /* only what stereo.txt gives (st_file) */
static int st_file;                          /* 1: stereo.txt gave the strength, 2: the pop-out too */

static float stereo_max(void)
{
    return st_file >= 1 ? st_max : port_set.st_max;
}

static float stereo_pop(void)
{
    return st_file >= 2 ? st_pop : port_set.st_pop;
}

static int nearfade_mode(void)
{
    int m = nf_file >= 0 ? nf_file : port_set.nearfade;
    return m < 0 || m > 2 ? 0 : m;
}

static const char *const cm_name[4] = {"point", "blend", "steady", "anchor"};
static int convmode_now(void)                   /* 0 point, 1 blend, 2 steady, 3 anchor */
{
    int m = cm_file >= 0 ? cm_file : port_set.convmode;
    return m < 0 || m > 3 ? 0 : m;
}

/* the pop-out limit in use: stereo_pop() or its cap (tx2 "Pop-out limit" on: at most ST_POP_CAP_PX per eye = E * pop * 200) */
static float pop_limited(float pop)
{
    int on = pl_file >= 0 ? pl_file : port_set.poplimit;
    if (on && st_eye_now > 0.001f) {
        float cap = ST_POP_CAP_PX / (200.f * st_eye_now);
        if (cap < pop)
            return cap;
    }
    return pop;
}

int render_forced(void)
{
    return (wide_sw ? 0 : 1) | (st_file >= 1 ? 2 : 0) | (st_file >= 2 ? 4 : 0) | (st29 ? 0 : 8) | (smooth_sw ? 0 : 16) |
           (h_sw ? 32 : 0) | (f2d_file >= 0 ? 64 : 0) | (nf_file >= 0 ? 128 : 0) | (pl_file >= 0 ? 256 : 0) | (cm_file >= 0 ? 512 : 0);                  /* test48: the 2D helper on by helper.txt (the menu's "*file") */
}
static u32 stat_eye;                         /* the strength of the last picture, % of test28's full slider */

/* the 3D slider (0..1) -> the strength (1 = test28 at the top of the slider) */
static float stereo_strength(float s)
{
    if (!st29)
        return s;
    return s <= 0.5f ? 2.f * s : 1.f + (s - 0.5f) * 2.f * (stereo_max() - 1.f);
}

#define ST_NEAR_CUT 3.f
#define ST_NEAR_CAP 0.06f
#define ST_STEP_AWAY 0.07696104f            /* ln 1.08 */
#define ST_STEP_NEAR 0.11332869f            /* ln 1.12 */
#define ST_CUT_LN 0.69314718f               /* ln 2: the screen plane this far off is a cut ... */
#define ST_CUT_CONFIRM 2                    /* ... when it lasts this many 3D frames in a row ... */
#define ST_CUT_FRAMES 12                    /* ... and is then eased over this many (0.4 s at 30 3D frames/s) */
static int st_smooth = 1;                    /* 0: nostereosmooth.txt (the rule before test28) */
static int fine_depth = 1;                   /* 0: nofinedepth.txt - z' formed in the shader (gx_set_pica_depth) */
/* zbias.txt (opt-in, holds N): opaque batch k is drawn N * k units of the 24-bit depth buffer further away, so a
 * tie between overlapping coplanar ground tiles of different batches (curb / sidewalk / asphalt borders) always
 * goes to the first drawn, like the DS's strict LESS, instead of to rounding noise that changes as the camera
 * moves.  Off by default: on the dumped drive frames (test28 scratch zbias.py) N = 1 took the simulated seam
 * flicker of the fine depth path from 1025 to 16 pixels in 9 frames, but it moves intersections of different
 * batches by up to (batches x N) units - 0.03 / 0.14 / 0.6 of w at w 20 / 40 / 80 with ~140 opaque batches
 * (218 steady pixels off in the same 9 frames, against 3 without) - and the real PICA's rasterizer noise is not
 * known: it is for the console to show whether the seams still crawl (test28 with and without zbias.txt). */
static float zbias_lsb;
static float st_near_u, st_far_u, st_range;           /* smoothed reference depths (as 1 / w); 1 - far / near */
static float st_raw_near, st_raw_far;                  /* this frame's own reference depths, before smoothing */
static int st_cut_left, st_cut_seen, st_cut_dir;       /* cut easing: frames left, frames seen in a row, direction */
static int st_rebins_last;                             /* this frame's histogram rebuilds (emulator trace) */

static inline float clamp1(float v) { return v < -1.f ? -1.f : v > 1.f ? 1.f : v; }

/* per drawn triangle 1 / w and its area on the screen: collected by gxc (port mode) */
static void stereo_fit(const GxFrame *f)
{
    const float *st_u = f->st_u, *st_a = f->st_a;
    int st_n = f->st_n;
    st_rebins_last = 0;
    if (!st_n) {
        st_near_u = st_far_u = 0;                    /* no scene: the next one starts afresh */
        st_range = 0;
        st_cut_left = st_cut_seen = st_cut_dir = 0;
        mean_w = 1.f;
        return;
    }
    float asum = 0, usum = 0;
    for (int i = 0; i < st_n; i++) {
        asum += st_a[i];
        usum += st_a[i] * st_u[i];
    }
    float top = 4.f * usum / asum, step = top / ST_BINS;   /* histogram of area over 1/w, 0 .. 4 x the average */
    if (!(asum > 0.f) || !(step > 0.f) || !(top < 1e30f)) {
        st_near_u = st_far_u = 0;                    /* nothing usable (corrupt geometry): no stereo depth */
        st_range = 0;
        st_cut_left = st_cut_seen = st_cut_dir = 0;
        mean_w = 1.f;
        return;
    }
    static float hist[ST_BINS];
    memset(hist, 0, sizeof hist);
    for (int i = 0; i < st_n; i++) {
        int b = (int)(st_u[i] / step);
        hist[b >= ST_BINS ? ST_BINS - 1 : b] += st_a[i];
    }
    float tail = asum * ST_TAIL_NEAR, acc = 0, near_u = top, far_u = 0;
    if (!st_smooth) {
        for (int b = ST_BINS - 1; b >= 0; b--) {
            acc += hist[b];
            if (acc >= tail) { near_u = (float)(b + 1) * step; break; }
        }
    } else {
        int med = ST_BINS - 1;                       /* the median depth (by area) */
        for (int b = 0; b < ST_BINS; b++) {
            acc += hist[b];
            if (acc >= asum * 0.5f) { med = b; break; }
        }
        /* An intruder also inflates the average that sets the histogram's range: one wire triangle at w 0.03 made
         * top 10-130x larger and squeezed the whole street into bins 0-2 (review of test28, r1 dump f8179: the
         * near tail came out 2.1x off the exact capped quantile, the far tail 0, so the range target 1.0).  When
         * the median lies that low, the histogram is built again over 0 .. 2 ST_NEAR_CUT x the median's upper
         * bound (everything beyond is an intruder anyway and goes into the last bin); a second time if the median
         * is still in the lowest bins.  A street without intruders has its median near the average: unchanged. */
        for (int pass = 0; pass < 2; pass++) {
            float t2 = 2.f * ST_NEAR_CUT * (float)(med + 1) * step;
            if (!(t2 < 0.75f * top) || !(t2 > 0.f))
                break;
            top = t2;
            step = top / ST_BINS;
            memset(hist, 0, sizeof hist);
            for (int i = 0; i < st_n; i++) {
                float q = st_u[i] / step;
                int b = q < (float)ST_BINS ? (int)q : ST_BINS - 1;
                hist[b] += st_a[i];
            }
            acc = 0;
            med = ST_BINS - 1;
            for (int b = 0; b < ST_BINS; b++) {
                acc += hist[b];
                if (acc >= asum * 0.5f) { med = b; break; }
            }
            st_rebins_last++;
        }
        near_u = top;
        int cut = (int)(ST_NEAR_CUT * ((float)med + 0.5f));
        if (cut > ST_BINS - 1)
            cut = ST_BINS - 1;
        float ain = 0, sc = 1.f;                     /* the intruders' area, and the factor that caps it */
        for (int b = cut + 1; b < ST_BINS; b++)
            ain += hist[b];
        if (ain > ST_NEAR_CAP * asum)
            sc = ST_NEAR_CAP * asum / ain;
        int cmode = convmode_now();
        tail = (asum - ain + ain * sc) * (cmode == 3 ? ST_TAIL_ANCHOR : ST_TAIL_NEAR);
        acc = 0;
        for (int b = ST_BINS - 1; b >= 0; b--) {
            acc += b > cut ? hist[b] * sc : hist[b];
            if (acc >= tail) { near_u = (float)(b + 1) * step; break; }
        }
        if (cmode == 1 || cmode == 2) {              /* tx2 blend: the mean of the quantile over the 6 %..18 % band (steady: 4 %..30 %) */
            float tot = tail / ST_TAIL_NEAR, a0 = 0, sum = 0, ws = 0;
            float lo_a = (cmode == 2 ? ST_BAND2_LO : ST_BAND_LO) * tot, hi_a = (cmode == 2 ? ST_BAND2_HI : ST_BAND_HI) * tot;
            for (int b = ST_BINS - 1; b >= 0 && a0 < hi_a; b--) {
                float a1 = a0 + (b > cut ? hist[b] * sc : hist[b]);
                float ov = (a1 < hi_a ? a1 : hi_a) - (a0 > lo_a ? a0 : lo_a);
                if (ov > 0.f) {
                    sum += ov * (float)(b + 1) * step;   /* (the same convention as above: the bin's near edge) */
                    ws += ov;
                }
                a0 = a1;
            }
            if (ws > 0.f)
                near_u = sum / ws;
        }
    }
    tail = asum * ST_TAIL;
    acc = 0;
    for (int b = 0; b < ST_BINS; b++) {
        acc += hist[b];
        if (acc >= tail) { far_u = (float)b * step; break; }
    }
    if (far_u > near_u)
        far_u = near_u;
    st_raw_near = near_u;
    st_raw_far = far_u;
    if (st_smooth && st_near_u > 0) {
        /* rate-limited following, in the logarithm: the same step is the same change of the depth impression */
        float g = logf(near_u / st_near_u);
        float d = g * ST_FOLLOW;
        d = d < -ST_STEP_AWAY ? -ST_STEP_AWAY : d > ST_STEP_NEAR ? ST_STEP_NEAR : d;
        /* A real cut (the screen plane more than 2x off for ST_CUT_CONFIRM 3D frames in a row) is eased over
         * ST_CUT_FRAMES 3D frames, however large: with the step limits alone a 10x cut took 24 3D frames, a 0.1x
         * one 32 (review of test28), the scene sitting at the shader's depth clamp all that time.  A single odd
         * frame still moves by at most one ordinary step. */
        int dir = g > ST_CUT_LN ? 1 : g < -ST_CUT_LN ? -1 : 0;
        st_cut_seen = dir && dir == st_cut_dir ? st_cut_seen + 1 : dir != 0;
        st_cut_dir = dir;
        if (st_cut_seen >= ST_CUT_CONFIRM && !st_cut_left)
            st_cut_left = ST_CUT_FRAMES;
        float dc = st_cut_left ? g / (float)st_cut_left : 0.f;   /* the rest of the gap over the frames left */
        if (fabsf(dc) > fabsf(d))
            d = dc;
        st_near_u *= expf(d);
        float rt = 1.f - far_u / near_u;             /* the range of this frame, followed as the span draw_3d uses */
        float sp = st_range > ST_MIN_RANGE ? st_range : ST_MIN_RANGE, tp = rt > ST_MIN_RANGE ? rt : ST_MIN_RANGE;
        g = logf(tp / sp);
        d = g * ST_FOLLOW;
        d = d < -ST_STEP_AWAY ? -ST_STEP_AWAY : d > ST_STEP_AWAY ? ST_STEP_AWAY : d;
        dc = st_cut_left ? g / (float)st_cut_left : 0.f;
        if (fabsf(dc) > fabsf(d))
            d = dc;
        if (st_cut_left)
            st_cut_left--;
        st_range = sp * expf(d);
        if (st_range > 1.f && st_range < 1.001f)
            st_range = 1.f;                      /* rounding at the end of an eased cut (review of test28) */
        if (!(st_near_u > 1e-6f) || !(st_near_u < 1e6f) || !(st_range >= 0) || !(st_range <= 1.f)) {
            st_near_u = st_far_u = 0;
            st_range = 0;
            st_cut_left = st_cut_seen = st_cut_dir = 0;
            mean_w = 1.f;
            return;
        }
        st_far_u = st_near_u * (1.f - st_range);
        mean_w = 1.f / st_near_u;
        return;
    }
    st_cut_left = st_cut_seen = st_cut_dir = 0;
    if (st_near_u <= 0 || near_u > 2.f * st_near_u || near_u < 0.5f * st_near_u) {
        st_near_u = near_u;                          /* first frame of a scene, or a cut: no smoothing */
        st_far_u = far_u;
    } else {
        st_near_u += (near_u - st_near_u) * ST_FOLLOW;
        st_far_u += (far_u - st_far_u) * ST_FOLLOW;
    }
    if (!(st_near_u > 1e-6f) || !(st_near_u < 1e6f)) {   /* the screen plane beyond any real DS depth */
        st_near_u = st_far_u = 0;
        st_range = 0;
        mean_w = 1.f;
        return;
    }
    mean_w = 1.f / st_near_u;
    st_range = 1.f - st_far_u / st_near_u;
    if (!(st_range >= 0))
        st_range = 0;
}

/* ---- stereo cuts (test33) ------------------------------------------------------------------------------------
 * Console report after test32: with the lock camera near a building wall the lit windows and their glows came off
 * the wall as the 3D slider went up.  The shift of a vertex is E * d(w) / w with d from port.v.pica: w - conv
 * between the pop-out limit (with its fade near the camera) and the depth limit.  The GPU interpolates the shift
 * linearly across a triangle, so a wall triangle from near the camera down to the street, across the knees of d,
 * got a bent shift, while a window decal (a separate polygon 0.3 % in front of the wall) or a glow quad
 * (cLight::Render, translucent) in front of it got its own exact one: up to 35 pixels per eye apart at the
 * console's settings (scratch research33 isocut2.py: a wall from w 4 to 30).  Now d is made of straight lines
 * (the test29 fade is a straight line too, see port.v.pica), and gxc cuts the triangles along the depths where
 * the lines meet (the knots), so every piece is drawn where d is straight - exact, for every surface.
 * The knots are published after stereo_fit with the parameters they belong to; gxc latches them when a frame
 * begins, and that frame is drawn with exactly those parameters (st_draw).  Frame N + 1 already began when frame
 * N is taken and fitted, so it is drawn with the fit of frame N - 1: usually 2 3D frames behind (emulator trace
 * cut2, review), against the fit of the frame itself until test32.
 * nostcut.txt: no cuts, every frame drawn with the latest fit (the test32 timing; the shader rule stays the new
 * one).  nostereo29.txt: the test28 rule (no fade; d is cut at 0 and at the two limits). */
#define ST_KNEE_X 0.5f                       /* the fade starts at ST_KNEE_X * ST_INTR_W * conv (no shift nearer) */
static int st_cut_sw = 1;                    /* 0: nostcut.txt */
static struct { float conv, lo, hi, span; int var; } st_draw = {1.f, -0.1f, 0.3f, 1.f, 0};   /* what this frame's 3D is drawn with */

/* the knee uniform of port.v.pica for these parameters: x = slope of the fade, y = where it starts, z = the floor
 * (lowest = max(lo * w, min(x * (w - y), z * w))); var = nearfade_mode(): 0 fade (z = 0, as before tx2), 1 soft,
 * 2 hold */
static void stereo_knee(float conv, float lo, int var, float out[3])
{
    out[2] = 0.f;
    if (!st29 || !(conv > 0.f)) {
        out[0] = lo * 1e6f;                 /* lowest = lo * w (test28 rule) */
        out[1] = 0.f;
        return;
    }
    float wf = ST_INTR_W * conv;
    if (var == 1 && lo < 0.f) {
        /* soft: the line through (wf, lo * wf) and (w1, f * lo * w1); nearer than w1 the limit is f * lo * w */
        float w1 = ST_SOFT_FROM * conv, f = ST_SOFT_FLOOR;
        out[0] = lo * (wf - f * w1) / (wf - w1);
        out[1] = w1 * (1.f - f * lo / out[0]);
        out[2] = f * lo;
        return;
    }
    if (var == 2 && lo < 0.f) {
        out[0] = 0.f;                       /* hold: the floor is the full limit, the line never bites */
        out[1] = 0.f;
        out[2] = lo;
        return;
    }
    float wx = ST_KNEE_X * wf;
    out[0] = lo * wf / (wf - wx);
    out[1] = wx;
}

/* d(w) as port.v.pica computes it (in double: only the knots are taken from it) */
static double stereo_d(double w, double conv, double lo, double hi, const float *kn)
{
    double wp = w > 0 ? w : 0, g = kn[0] * (wp - kn[1]), fl = kn[2] * wp;
    g = g < fl ? g : fl;
    g = lo * wp > g ? lo * wp : g;
    double d = w - conv > g ? w - conv : g;
    return d < hi * wp ? d : hi * wp;
}

/* the depths where d changes its slope, increasing: every intersection of two of its lines where d really bends
 * (second difference); at most GX_ST_KNOTS (d is the min of a max of lines: the two ends of the fade, the two
 * limits; the test28 rule bends at 0 instead of the fade) */
static int stereo_knots(float conv, float lo, float hi, int var, float out[GX_ST_KNOTS])
{
    float kn[3];
    stereo_knee(conv, lo, var, kn);
    double kx = kn[0], ky = kn[1], kf = kn[2], c = conv;
    double cand[9] = {0, ky, kx != lo ? kx * ky / (kx - lo) : -1, lo < 1 ? c / (1 - lo) : -1,
                      kx < 1 ? (c - kx * ky) / (1 - kx) : -1, c, hi < 1 ? c / (1 - hi) : -1,
                      /* tx2, the floor's own lines (kf = 0: none of them): where the fade meets it, where the depth line does */
                      kf != 0 && kf != lo && kx != kf ? kx * ky / (kx - kf) : -1, kf != 0 && kf != lo && kf < 1 ? c / (1 - kf) : -1};
    double k[9];
    int n = 0;
    for (int i = 0; i < 9; i++) {
        double w = cand[i];
        if (!(w >= 0) || !(w < 1e6))
            continue;
        double h = 1e-6 * (w > c ? w : c);     /* small: a kink nearby (the test28 rule's at 0) is not seen here */
        double bend = stereo_d(w, c, lo, hi, kn) - 0.5 * (stereo_d(w - h, c, lo, hi, kn) + stereo_d(w + h, c, lo, hi, kn));
        if (!(bend > 1e-9 * c || bend < -1e-9 * c))
            continue;
        int j = n++;
        while (j > 0 && k[j - 1] > w) {
            k[j] = k[j - 1];
            j--;
        }
        k[j] = w;
    }
    int m = 0;
    for (int i = 0; i < n && m < GX_ST_KNOTS; i++)
        if (!m || (float)k[i] > out[m - 1])
            out[m++] = (float)k[i];
    return m;
}

/* after stereo_fit: what the frames gxc builds from now on are cut for and drawn with */
static void stereo_publish(void)
{
    if (!st_cut_sw || !(mean_w > 0.f)) {
        gx_set_stereo_cut(0, 0, 0);
        return;
    }
    float span = st_range > ST_MIN_RANGE ? st_range : ST_MIN_RANGE;
    float pop = pop_limited(st29 ? stereo_pop() : ST_POP);
    int var = nearfade_mode();
    float par[GX_ST_PAR] = {mean_w, -pop * span / ST_FAR, ST_DEEP * span / ST_FAR, span, (float)var};
    float k[GX_ST_KNOTS];
    int n = stereo_on ? stereo_knots(par[0], par[1], par[2], var, k) : 0;   /* 3D off: nothing to cut for */
    gx_set_stereo_cut(par, k, n);
}

/* the parameters this frame is drawn with: the ones it was cut for, else the latest fit */
static void stereo_take(const GxFrame *f)
{
    if (f->st_have) {
        st_draw.conv = f->st_par[0];
        st_draw.lo = f->st_par[1];
        st_draw.hi = f->st_par[2];
        st_draw.span = f->st_par[3];
        st_draw.var = (int)(f->st_par[4] + 0.5f);
    } else {
        float span = st_range > ST_MIN_RANGE ? st_range : ST_MIN_RANGE;
        float pop = pop_limited(st29 ? stereo_pop() : ST_POP);
        st_draw.var = nearfade_mode();
        st_draw.conv = mean_w;
        st_draw.lo = -pop * span / ST_FAR;
        st_draw.hi = ST_DEEP * span / ST_FAR;
        st_draw.span = span;
    }
    stat_cut[0] = (u32)f->ncut;
    stat_cut[1] = (u32)f->nadd;
    stat_cut[2] = (u32)f->ncut_out;
    stat_cut[3] = (u32)f->ncut_full;
}

extern uint32_t gx_last_swap_param;                    /* gxc.c: the parameter of the last SWAP_BUFFERS */
#ifdef CTW_EMU
/* Emulator build only, DS frames EMU_ST_FROM .. EMU_ST_TO (the intro drive through the city): per 3D frame one
 * trace line with the stereo depths (raw and smoothed).  With emustereo.txt on the SD card also the per-triangle
 * stereo data, appended to stdump.bin, and every EMU_GX_EVERY frames the whole geometry frame in gxdump_NNNNN.bin
 * (40 MB in all) - replayed on the Mac (stereo rule, depth precision; test28 scratch tools stfit.py, zgap.py). */
#define EMU_ST_FROM 1500
#define EMU_ST_TO 9000
#define EMU_GX_EVERY 150
static void emu_stereo_dump(const GxFrame *f)
{
    static FILE *sd;
    static u32 last_full;
    static int dumps = -1;
    static u32 st_from = EMU_ST_FROM, st_to = EMU_ST_TO;    /* emustwin.txt "FROM TO" moves the window (tx3: gameplay) */
    static int win_read;
    if (!win_read) {
        win_read = 1;
        FILE *wf = fopen(PORT_DIR "/emustwin.txt", "r");
        unsigned a, b;
        if (wf) {
            if (fscanf(wf, "%u %u", &a, &b) == 2) { st_from = a; st_to = b; }
            fclose(wf);
        }
    }
    if (port.frames < st_from || port.frames >= st_to)
        return;
    if (dumps < 0)
        dumps = port_switch_off("emustereo.txt");
    port_trace("STEREO f%lu sw%lu n %d raw %.6g %.6g near %.6g far %.6g mean_w %.6g range %.5g rebin %d cut %d\n",
               port.frames, cur_swap, f->st_n, (double)st_raw_near, (double)st_raw_far, (double)st_near_u,
               (double)st_far_u, (double)mean_w, (double)st_range, st_rebins_last, st_cut_left);
    /* (a line of its own: port_trace cuts lines at 255 characters) */
    port_trace("STCUT f%lu sw%lu drawn %d conv %.8g lo %.8g hi %.8g span %.8g knots %d %.8g %.8g %.8g %.8g pieces %d/%d "
               "out %d full %d\n", port.frames, cur_swap, f->st_have,
               (double)st_draw.conv, (double)st_draw.lo, (double)st_draw.hi, (double)st_draw.span, f->nknots,
               (double)(f->nknots > 0 ? f->knots[0] : 0), (double)(f->nknots > 1 ? f->knots[1] : 0),
               (double)(f->nknots > 2 ? f->knots[2] : 0), (double)(f->nknots > 3 ? f->knots[3] : 0), f->ncut, f->nadd,
               f->ncut_out, f->ncut_full);
    if (nearfade_mode() || pop_limited(1.f) < 1.f || convmode_now())
        port_trace("STVAR f%lu sw%lu nearfade %d poplimit %d convmode %d E %.4g\n", port.frames, cur_swap, st_draw.var,
                   (pl_file >= 0 ? pl_file : port_set.poplimit), convmode_now(), (double)st_eye_now);
    if (!dumps)
        return;
    if (!sd)
        sd = fopen(PORT_DIR "/stdump.bin", "wb");
    if (sd) {
        u32 h[4] = {0x31445453u, port.frames, cur_swap, (u32)f->st_n};
        fwrite(h, 4, 4, sd);
        fwrite(f->st_u, 4, (u32)f->st_n, sd);
        fwrite(f->st_a, 4, (u32)f->st_n, sd);
        fflush(sd);
    }
    if (port.frames - last_full >= EMU_GX_EVERY) {
        last_full = port.frames;
        char name[64];
        snprintf(name, sizeof name, PORT_DIR "/gxdump_%05lu.bin", port.frames);
        FILE *df = fopen(name, "wb");
        if (df) {
            u32 h[8] = {0x31445847u, port.frames, cur_swap, (u32)f->ntris, (u32)f->nstates, gx_last_swap_param,
                        *(const volatile u16 *)0x04000060, *(const volatile u16 *)0x04000354};
            fwrite(h, 4, 8, df);
            fwrite(f->viewport, 4, 4, df);
            fwrite(f->verts, sizeof(GxVert), 3u * (u32)f->ntris, df);
            fwrite(f->state_of, 2, (u32)f->ntris, df);
            fwrite(f->flat_of, 1, (u32)f->ntris, df);
            fwrite(f->states, sizeof(GxState), (u32)f->nstates, df);
            fclose(df);
        }
    }
}
#endif

/* ---- DS fog ----------------------------------------------------------------------------------------------------
 * The rain was drawn as black streaks on the console (test22 video): cParticleEmitterRain's AddParticle gives every
 * drop the colour 0x0421 (nearly black) and Render draws it with alpha 15 and the fog bit (POLYGON_ATTR 0x030F80C0);
 * cFogControl::SetupForFrame (0x02098C50) writes the DS fog each frame: DISP3DCNT bit 7 (on, colour and alpha),
 * shift 6, FOG_OFFSET 0, FOG_COLOR from the time cycle (light grey, alpha 1), and FOG_TABLE from the weather's fog
 * start and density (0 up to the start entry, then a ramp to 127) - all zero in clear weather (test23 traces), so
 * only in the rain is the picture washed towards the fog colour and the drops faded into it.
 * DS fog (GBATEK; melonDS GPU3D_Soft CalculateFogDensity): after the frame, every pixel with the fog flag is mixed
 * towards FOG_COLOR by a density taken from its depth.  With the w-buffer (SWAP_BUFFERS bit 1, the game's 3D)
 * the depth is w in 1/4096 units; u = (depth - FOG_OFFSET * 0x200) << shift >> 19 counts table steps, and the
 * density is interpolated between R[u] and R[u + 1], R = {T0, T0 .. T31, T31}, 127 counting as full (128).
 * Here each fog polygon's own colour is mixed by the density at its own w (texture stage 1 with the table as a
 * texture, see port.v.pica): exact for opaque polygons; a translucent one is mixed at its own depth before it is
 * blended, where the DS mixes the blended pixel at the depth behind it (no depth write) - close for the drops,
 * which fall just above the street.  The alpha part of the DS fog only changes the 3D layer's alpha for the 2D
 * blending, which the port does not do (the frame's alpha is not used).  The rear plane (CLEAR_COLOR bit 15) gets
 * the density at CLEAR_DEPTH.  Fog batches are kept apart from the others (set-up bit 8), and in a frame without
 * fog (an all-zero table, the usual case) nothing changes at all: no split, no second stage, no texture unit.
 * Switch nofog.txt. */
static int fog_on = 1;                       /* 0: nofog.txt */
static int fog_now;                          /* the held 3D frame is drawn with fog */
static C3D_Tex fog_tex[2];                   /* per take, like ibufs: the GPU may still read the other one */
static C3D_Tex *fog_cur;
static float fog_a, fog_b;                   /* texcoord1.s = w * fog_a + fog_b */
static u32 fog_col;                          /* TexEnv constant, 0xAABBGGRR */
static float fog_rgb[3], fog_clear;          /* the fog colour 0..1; the density at CLEAR_DEPTH, 0..1 */
static u32 fog_frames, fog_batches;          /* 3D frames drawn with fog / fog batches in them (statistics) */
static u8 morton[64];                        /* (defined with the plane upload below) */

static void fog_frame(void)
{
    u32 cnt = *(const volatile u16 *)0x04000060u, col = *(const volatile u32 *)0x04000358u;
    u32 off = *(const volatile u16 *)0x0400035Cu & 0x7FFFu, shift = (cnt >> 8) & 15;
    u32 cdepth = *(const volatile u32 *)0x04000354u & 0x7FFFu;
    u8 t[32];
    u32 tmax = 0, nf = 0;
    for (int i = 0; i < 32; i++) {
        t[i] = *(const volatile u8 *)(0x04000360u + (u32)i) & 0x7F;
        if (t[i] > tmax) tmax = t[i];
    }
    for (int s = 0; s < nstates; s++)
        nf += (states[s].attr >> 15) & 1;
    int wbuf = (gx_last_swap_param & 2) != 0;
    fog_now = fog_on && (cnt & 0x80) && !(cnt & 0x40) && wbuf && tmax;
    {   /* trace: on every change (at most 40 lines, then one per 600 3D frames) */
        static u32 last[11], nlog;
        u32 now[11] = {(u32)fog_now, cnt, col, off, cdepth, (u32)wbuf, 0, 0, 0, 0, 0};
        memcpy(&now[6], t, 20);
        if (memcmp(now, last, sizeof now) != 0 && (nlog < 40 || cur_swap % 600 == 0)) {
            nlog++;
            memcpy(last, now, sizeof now);
            int first = -1;
            for (int i = 0; i < 32 && first < 0; i++)
                if (t[i]) first = i;
            port_trace(" fog f%lu swap %lu: %s (3DCNT %04lX%s, w-buffer %d), colour %08lX offset %04lX shift %lu clear depth %04lX, "
                       "table from entry %d max %lu: %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u .. %u; fog states %lu of %d\n",
                       port.frames, cur_swap, fog_now ? "ON" : "off", cnt, fog_on ? "" : ", nofog.txt", wbuf, col, off, shift,
                       cdepth, first, tmax, t[0], t[2], t[4], t[6], t[8], t[10], t[12], t[14], t[16], t[18], t[20], t[22],
                       t[24], t[26], t[28], t[30], t[31], nf, nstates);
        }
    }
    if (!fog_now)
        return;
    fog_frames++;
    /* texel k = what is kept of the colour at u = k (texel centres at whole steps: the GPU's linear filter then
     * interpolates exactly as the DS); clamped at both ends (u < 0: below FOG_OFFSET, T0) */
    fog_cur = &fog_tex[vb_i];
    u8 *d = (u8 *)fog_cur->data;
    for (u32 k = 0; k < 64; k++) {
        u32 r = k == 0 ? t[0] : t[(k < 32 ? k : 32) - 1];
        u32 dens = r >= 127 ? 128 : r;
        u8 keep = (u8)(((128 - dens) * 255 + 64) / 128);
        for (u32 y = 0; y < 8; y++)
            d[(k >> 3) * 64 + morton[y * 8 + (k & 7)]] = keep;
    }
    r_flush(d, 64 * 8);
    float sc = (float)(1u << shift) * (1.f / 524288.f);    /* table steps per depth unit */
    fog_a = 4096.f * sc * (1.f / 64.f);
    fog_b = (0.5f - (float)off * 512.f * sc) * (1.f / 64.f);
    u32 r5 = col & 31, g5 = (col >> 5) & 31, b5 = (col >> 10) & 31;
    fog_rgb[0] = (float)r5 / 31.f; fog_rgb[1] = (float)g5 / 31.f; fog_rgb[2] = (float)b5 / 31.f;
    fog_col = 0xFF000000u | ((b5 << 3 | b5 >> 2) << 16) | ((g5 << 3 | g5 >> 2) << 8) | (r5 << 3 | r5 >> 2);
    /* the rear plane: depth CLEAR_DEPTH * 0x200 + 0x1FF (melonDS ClearBuffers) */
    float u = ((float)(cdepth * 0x200u + 0x1FFu) - (float)off * 512.f) * sc;
    if (u < 0.f) u = 0.f;
    if (u > 32.f) u = 32.f;
    u32 i = (u32)u;
    float fr = u - (float)i;
    u32 ra = i == 0 ? t[0] : t[i - 1], rb = t[i < 31 ? i : 31];
    float dd = ((float)ra * (1.f - fr) + (float)rb * fr);
    fog_clear = dd >= 127.f ? 1.f : dd / 128.f;
}

/* texture stage 1: colour = colour * kept + fog colour * (1 - kept), alpha passed on */
static void fog_env(int on)
{
    C3D_TexEnv *e = C3D_GetTexEnv(1);
    C3D_TexEnvInit(e);
    if (on) {
        C3D_TexEnvSrc(e, C3D_RGB, GPU_PREVIOUS, GPU_CONSTANT, GPU_TEXTURE1);
        C3D_TexEnvOpRgb(e, GPU_TEVOP_RGB_SRC_COLOR, GPU_TEVOP_RGB_SRC_COLOR, GPU_TEVOP_RGB_SRC_COLOR);
        C3D_TexEnvFunc(e, C3D_RGB, GPU_INTERPOLATE);
        C3D_TexEnvColor(e, fog_col);
    }
}

/* test48 (the user after test46: with smoothing the peds get a thicker dark outline).  Peds are 32x32 pixel-art
 * sprites with the black outline in the art: cPedSprite::Render (0x020993B0) uses TEXIMAGE 0x6D200000 | vram
 * (32x32, 16 colours, colour 0 transparent; literal 0x020996C4), the body layers POLYGON_ATTR 0x030080C0 (id 3,
 * ITCM 0x01FF997C), the black shadow 0x3E0080C0 (0x020996E0).  Drawn at ~1.5-2 texels per screen pixel without
 * mipmaps, bilinear sampling about doubles the outline -> peds keep NEAREST.  Water (id 0x3E too) is 64x64 without
 * the colour-0 bit: not matched. */
static inline int ped_sprite(u32 tp, u32 attr)
{
    u32 id = (attr >> 24) & 63;
    return (tp & 0x3FF00000u) == 0x2D200000u && (id == 3 || id == 0x3E);
}

static void take_3d_frame(void)
{
    if (gx_swap_count() == cur_swap)
        return;
    u32 sw;
    const GxFrame *f = gx_frame_hold(&sw);                  /* ours until the next hold; the game builds another */
    if (!f)                                                 /* no SWAP_BUFFERS yet (first frames after start) */
        return;
    cur_swap = sw;
    tex_guard = last_take_pic;                              /* the picture in flight draws that take (tex_busy) */
    last_take_pic = frame_no;
    tex_top();
    pic_trig = frame_vblank(sw, r_trig);
    pic_new = 1;
    /* The cutscenes draw the 3D into a 256x128 viewport between two black bars; drawn over the whole screen
     * the picture was stretched and the bars cut its top and bottom off (console test9). */
    for (int i = 0; i < 4; i++)
        view_px[i] = f->viewport[i];
    if (view_px[2] < view_px[0] || view_px[3] < view_px[1] || view_px[3] > 191) {
        view_px[0] = view_px[1] = 0; view_px[2] = 255; view_px[3] = 191;
    }
    view3d[0] = (float)(view_px[2] - view_px[0] + 1) / 256.f;
    view3d[1] = (float)(view_px[3] - view_px[1] + 1) / 192.f;
    view3d[2] = (float)(view_px[0] + view_px[2] + 1) / 256.f - 1.f;
    view3d[3] = (float)(view_px[1] + view_px[3] + 1) / 192.f - 1.f;
    tris_in = f->ntris;
    nstates = f->nstates;
    st_bad += (u32)f->nbad;
    memcpy(states, f->states, sizeof(GxState) * (u32)nstates);
    fog_frame();
    GxMem m;
    vram_tex_mem(&m);
    redo_mem = m;
    {   /* texture memory report: a few of the first real 3D frames, then one every 600 swaps */
        static u32 nrep;
        if (tris_in > 300 && (nrep < 4 || sw % 300 == 0)) {
            nrep++;
            const volatile u8 *vc = (const volatile u8 *)0x04000240;
            u32 nz[4] = {0, 0, 0, 0}, pz[6] = {0, 0, 0, 0, 0, 0};
            for (int k = 0; k < 4; k++)
                if (m.tex[k])
                    for (u32 i = 0; i < 0x20000; i += 16)
                        nz[k] += m.tex[k][i] != 0;
            for (int k = 0; k < 6; k++)
                if (m.pal[k])
                    for (u32 i = 0; i < 0x4000; i += 16)
                        pz[k] += m.pal[k][i] != 0;
            port_trace(" swap %lu: VRAMCNT A-I %02X %02X %02X %02X %02X %02X %02X %02X %02X; tex slots %p %p %p %p nonzero/8192 "
                       "%lu %lu %lu %lu; pal slots nonzero/1024 %lu %lu %lu %lu %lu %lu\n", sw, vc[0], vc[1], vc[2], vc[3],
                       vc[4], vc[5], vc[6], vc[8], vc[9], m.tex[0], m.tex[1], m.tex[2], m.tex[3], nz[0], nz[1], nz[2],
                       nz[3], pz[0], pz[1], pz[2], pz[3], pz[4], pz[5]);
            u32 fm[8] = {0};
            for (int s2 = 0; s2 < nstates; s2++)
                fm[(states[s2].tex >> 26) & 7]++;
            port_trace("   states %d by texture format 0-7: %lu %lu %lu %lu %lu %lu %lu %lu; first: tex %08lX pltt %08lX attr %08lX\n",
                       nstates, fm[0], fm[1], fm[2], fm[3], fm[4], fm[5], fm[6], fm[7], states[0].tex, states[0].pltt,
                       states[0].attr);
            u32 ntm[4] = {0, 0, 0, 0};                  /* texture coordinate modes (0 raw, 1 matrix, 2 normal, 3 vertex) */
            for (int s2 = 0; s2 < nstates; s2++)
                ntm[states[s2].tex >> 30]++;
            port_trace("   texcoord modes %lu %lu %lu %lu; DISP3DCNT %04X\n", ntm[0], ntm[1], ntm[2], ntm[3],
                       *(const volatile u16 *)0x04000060);
            {   /* translucent and dark polygons (black rain, particles, a black house on the console, test22): their
                 * set-up and average vertex colour, at most 10 states */
                static u32 cnt[GX_MAX_STATES], dark[GX_MAX_STATES];
                static float sr[GX_MAX_STATES], sg[GX_MAX_STATES], sb[GX_MAX_STATES];
                for (int s2 = 0; s2 < nstates; s2++) { cnt[s2] = dark[s2] = 0; sr[s2] = sg[s2] = sb[s2] = 0; }
                for (int t = 0; t < tris_in; t++) {
                    u32 s2 = f->state_of[t];
                    const GxVert *tv = &f->verts[t * 3];
                    cnt[s2]++;
                    sr[s2] += tv[0].r; sg[s2] += tv[0].g; sb[s2] += tv[0].b;
                    if (tv[0].r + tv[0].g + tv[0].b < 0.1f) dark[s2]++;
                }
                int shown = 0;
                for (int s2 = 0; s2 < nstates && shown < 10; s2++) {
                    u32 a = states[s2].attr, al = (a >> 16) & 31, tp = states[s2].tex;
                    if (!cnt[s2] || (al == 31 && dark[s2] * 2 < cnt[s2]))
                        continue;
                    shown++;
                    port_trace("   s%d n%lu dark%lu attr %08lX tex %08lX pltt %04lX rgb %d %d %d\n", s2, cnt[s2], dark[s2], a, tp,
                               states[s2].pltt, (int)(sr[s2] * 31 / cnt[s2]), (int)(sg[s2] * 31 / cnt[s2]), (int)(sb[s2] * 31 / cnt[s2]));
                }
            }
            u32 nfog = 0, nmode[4] = {0, 0, 0, 0}, ntr = 0;
            for (int s2 = 0; s2 < nstates; s2++) {
                nfog += (states[s2].attr >> 15) & 1;
                nmode[(states[s2].attr >> 4) & 3]++;
                ntr += ((states[s2].attr >> 16) & 31) != 31;
            }
            const volatile u32 *g3 = (const volatile u32 *)0x04000300;
            port_trace("   viewport %d %d %d %d; fog states %lu, modes %lu %lu %lu %lu, alpha<31 %lu; ALPHAREF %02lX CLEARDEPTH %04lX "
                       "FOGCOL %08lX FOGOFS %04lX FOGTAB %08lX %08lX %08lX %08lX %08lX %08lX %08lX %08lX; tests %lu %lu %lu; swap %lX\n",
                       f->viewport[0], f->viewport[1], f->viewport[2], f->viewport[3], nfog, nmode[0], nmode[1],
                       nmode[2], nmode[3], ntr, g3[0x40 / 4] & 0xFF, g3[0x54 / 4] & 0xFFFF, g3[0x58 / 4],
                       g3[0x5C / 4] & 0xFFFF, g3[0x60 / 4], g3[0x64 / 4], g3[0x68 / 4], g3[0x6C / 4], g3[0x70 / 4],
                       g3[0x74 / 4], g3[0x78 / 4], g3[0x7C / 4], gx_test_cmds[0], gx_test_cmds[1], gx_test_cmds[2],
                       gx_last_swap_param);
        }
    }
    /* the GPU set-up of every state, twice: drawn with and without the stereo shift (flat triangles).  Set-ups
     * are found again through a small hash table (until test24 a linear search: states x set-ups compares). */
    u64 tt0 = svcGetSystemTick();
    static struct { C3D_Tex *tex; u32 bits; u16 state; u32 count, next; } ek[2 * GX_MAX_STATES];
    static u16 ek_hash[4096];                               /* set-up index + 1, 0 = empty */
    memset(ek_hash, 0, sizeof ek_hash);
    int nek = 0;
    for (int s = 0; s < nstates; s++) {
        u32 attr = states[s].attr, tp = states[s].tex;
        state_tex[s] = get_texture(&m, tp, states[s].pltt);
        /* translucent on the DS: polygon alpha below 31, or a texture with an alpha channel (A3I5 / A5I3) -
         * the cloud layers of the intro; such polygons are drawn after the opaque ones, in order, and write
         * depth only with POLYGON_ATTR bit 11 */
        u32 tfmt = (tp >> 26) & 7;
        int opaque = ((attr >> 16) & 31) == 31 && tfmt != 1 && tfmt != 6;
        u32 bits0 = (u32)opaque | (opaque || (attr & 0x800) ? 2u : 0u) | ((((attr >> 4) & 3) == 1) ? 4u : 0u) |
                    (state_tex[s] ? ((tp >> 16) & 15) << 4 : 0) | (fog_now && (attr & 0x8000) ? 0x100u : 0u) |
                    (ped_sprite(tp, attr) ? 0x200u : 0u);   /* test48: one filter for every state of a set-up */
        for (u32 fl = 0; fl < 2; fl++) {
            u32 bits = bits0 | fl << 3;
            u32 h = (((u32)state_tex[s] * 2654435761u) ^ (bits * 2246822519u)) >> 20;
            int k;
            for (;;) {
                k = (int)ek_hash[h] - 1;
                if (k < 0 || (ek[k].tex == state_tex[s] && ek[k].bits == bits))
                    break;
                h = (h + 1) & 4095;
            }
            if (k < 0) {
                k = nek++;
                ek[k].tex = state_tex[s];
                ek[k].bits = bits;
                ek[k].state = (u16)s;
                ek_hash[h] = (u16)(k + 1);
            }
            ekey_of[s * 2 + fl] = (u16)k;
        }
    }
    t_tex += svcGetSystemTick() - tt0;
    for (int k = 0; k < nek; k++)
        ek[k].count = 0;
    /* pass 1: gxc has already dropped what the DS culls (port mode); lines out, the opaque ones counted per set-up */
    const GxVert *src = f->verts;
    u32 ntrans = 0, nopaque = 0;
    nlines = 0;
    u32 nflat = 0;
    for (int t = 0; t < tris_in; t++) {
        u32 s = f->state_of[t], cls = f->flat_of[t];
        tri_slot[t] = ~0u;
        if (cls & GX_LINE) {
            const GxVert *tv = &src[t * 3];
            line_flat = cls & GX_FLAT;
            if (((states[s].attr >> 16) & 31) == 0) {           /* wireframe: the DS draws the edges */
                add_line(&tv[0], &tv[1], (int)s);
                add_line(&tv[1], &tv[2], (int)s);
                add_line(&tv[2], &tv[0], (int)s);
            } else {                                            /* two identical corners: one line */
                int e01 = same_pos(&tv[0], &tv[1]);
                add_line(e01 ? &tv[1] : &tv[0], e01 ? &tv[2] : &tv[1], (int)s);
            }
            continue;
        }
        if (cls & GX_FLAT)
            nflat++;
        u32 k = ekey_of[s * 2 + (cls & GX_FLAT)];
        if (ek[k].bits & 1) {
            ek[k].count++;
            nopaque++;
            tri_slot[t] = 0;
        } else {
            tri_slot[t] = 1;
            ntrans++;
        }
    }
    /* The stereo shift of a vertex is E * (w - mean_w), mean_w being the depth of the screen plane (stereo_fit).
     * Parts of the HUD are drawn as 3D polygons with a projection without perspective (w = 1 everywhere: the box
     * behind the hint text); against a city with w in the hundreds they were shifted far off the screen as soon
     * as the 3D slider was up (console test14).  Until test24 such polygons were scaled to w = mean_w; now they go
     * into batches of their own that are drawn without the shift - the same picture, no copy needed.  They do not
     * count for the depth of the scene. */
    stereo_fit(f);
    stereo_publish();                                       /* for the frames gxc builds next (stereo cuts) */
    stereo_take(f);                                         /* what this one is drawn with */
    stat_flat = nflat;
#ifdef CTW_EMU
    emu_stereo_dump(f);
#endif
#ifdef CTW_EMU
    /* emulator build, in the dense range: every state with translucent, line or dark polygons (black rain,
     * particles and buildings on the console, test22) - what the colours and textures look like */
    if (port.frames >= emu_dense_from && port.frames < emu_dense_to) {
        static u32 cnt[GX_MAX_STATES], dark[GX_MAX_STATES];
        static float sr[GX_MAX_STATES], sg[GX_MAX_STATES], sb[GX_MAX_STATES];
        for (int s2 = 0; s2 < nstates; s2++) { cnt[s2] = dark[s2] = 0; sr[s2] = sg[s2] = sb[s2] = 0; }
        for (int t = 0; t < tris_in; t++) {
            u32 s2 = f->state_of[t];
            const GxVert *tv = &src[t * 3];
            cnt[s2]++;
            sr[s2] += tv[0].r; sg[s2] += tv[0].g; sb[s2] += tv[0].b;
            if (tv[0].r + tv[0].g + tv[0].b < 0.1f) dark[s2]++;
        }
        port_trace("DIAG f%lu swap %lu: tris %d states %d lines %d\n", port.frames, cur_swap, tris_in, nstates, nlines);
        for (int s2 = 0; s2 < nstates; s2++) {
            u32 a = states[s2].attr, al = (a >> 16) & 31, tp = states[s2].tex;
            if (!cnt[s2] || (al == 31 && !dark[s2]))
                continue;
            port_trace("DIAG  s%d n%lu dark%lu attr %08lX (alpha %lu mode %lu lights %lX id %lu) tex %08lX (fmt %lu %lux%lu) pltt %04lX rgb %.2f %.2f %.2f\n",
                       s2, cnt[s2], dark[s2], a, al, (a >> 4) & 3, a & 15, (a >> 24) & 63, tp, (tp >> 26) & 7,
                       8ul << ((tp >> 20) & 7), 8ul << ((tp >> 23) & 7), states[s2].pltt, (double)(sr[s2] / cnt[s2]),
                       (double)(sg[s2] / cnt[s2]), (double)(sb[s2] / cnt[s2]));
        }
    }
#endif
    /* The vertices: straight from the frame when it is in linear memory, else copied once (one block) */
    if (osConvertVirtToPhys(src)) {
        tri_base = (const Vert *)src;
    } else {
        if (!vbufs[0]) {
            vbufs[0] = linearAlloc(sizeof(Vert) * 3 * GX_MAX_TRIS);
            vbufs[1] = linearAlloc(sizeof(Vert) * 3 * GX_MAX_TRIS);
            port_trace(" render: geometry frames not in linear memory, copying (%s)\n",
                       vbufs[0] && vbufs[1] ? "ok" : "NO MEMORY");
        }
        if (!vbufs[0] || !vbufs[1]) {
            n3d = 0;
            nbatch = 0;
            return;
        }
        vbuf3d = vbufs[vb_i];
        memcpy(vbuf3d, src, sizeof(Vert) * 3u * (u32)tris_in);
        r_flush(vbuf3d, sizeof(Vert) * 3u * (u32)tris_in);
        tri_base = vbuf3d;
    }
    ibuf = ibufs[vb_i];
    lbuf = lbufs[vb_i];
    /* opaque triangles grouped by set-up (their order does not matter), then the translucent ones in DS order.
     * Every batch starts on a 16-byte boundary of the index list. */
#define ALIGN8(x) (((x) + 7u) & ~7u)
    nbatch = 0;
    u32 pos = 0;
    for (int k = 0; k < nek; k++) {
        if ((ek[k].bits & 1) && ek[k].count) {
            pos = ALIGN8(pos);
            ek[k].next = pos;
            Batch *b = &batches[nbatch++];
            b->first = pos; b->count = ek[k].count; b->state = ek[k].state; b->opaque = 1; b->zwrite = 1;
            b->elem = 1; b->flat = (ek[k].bits & 8) != 0; b->fog = (ek[k].bits & 0x100) != 0;
            pos += ek[k].count * 3;
        }
    }
    u32 tpos = pos;
    int last_k = -1;
    for (int t = 0; t < tris_in; t++) {
        u32 sl = tri_slot[t];
        if (sl == ~0u)
            continue;
        int k = ekey_of[f->state_of[t] * 2 + (f->flat_of[t] & GX_FLAT)];
        u16 *o;
        if (sl == 0) {
            o = ibuf + ek[k].next;
            ek[k].next += 3;
        } else {
            if (k != last_k) {
                tpos = ALIGN8(tpos);
                Batch *b = &batches[nbatch++];
                b->first = tpos; b->count = 0; b->state = ek[k].state; b->opaque = 0;
                b->zwrite = (ek[k].bits & 2) != 0;
                b->elem = 1; b->flat = (ek[k].bits & 8) != 0; b->fog = (ek[k].bits & 0x100) != 0;
                last_k = k;
            }
            batches[nbatch - 1].count++;
            o = ibuf + tpos;
            tpos += 3;
        }
        u16 v0 = (u16)(t * 3);
        o[0] = v0; o[1] = (u16)(v0 + 1); o[2] = (u16)(v0 + 2);
    }
#undef ALIGN8
    r_flush(ibuf, 2u * tpos);
    n3d = (int)(nopaque + ntrans);
    /* lines: each one a quad one DS pixel wide, drawn last without depth writes */
    last_k = -1;
    u32 nl = 0;                                              /* vertices in lbuf */
    for (int i = 0; i < nlines && nl + 6 <= LB_VERTS; i++) {
        const GxVert *a = lines[i].a, *b = lines[i].b;
        float ax = a->x / a->w, ay = a->y / a->w, bx = b->x / b->w, by = b->y / b->w;
        float dx = (bx - ax) * 128.f, dy = (by - ay) * 96.f, len = sqrtf(dx * dx + dy * dy);
        if (len < 1e-4f)
            continue;
        float nx = -dy / len * 0.5f / 128.f, ny = dx / len * 0.5f / 96.f;     /* half a pixel to each side */
        Vert q[4];
        for (int k = 0; k < 4; k++) {
            const GxVert *v = k < 2 ? a : b;
            float sgn = (k & 1) ? -1.f : 1.f;
            float fs = lines[i].flat ? st_draw.conv / v->w : 1.f;
            q[k].x = (v->x + sgn * nx * v->w) * fs; q[k].y = (v->y + sgn * ny * v->w) * fs; q[k].z = v->z * fs;
            q[k].w = v->w * fs;
            q[k].r = v->r; q[k].g = v->g; q[k].b = v->b; q[k].a = lines[i].wire ? 1.f : v->a;
            q[k].s = v->s; q[k].t = v->t;
        }
        Vert *o = &lbuf[nl];
        o[0] = q[0]; o[1] = q[1]; o[2] = q[2];
        o[3] = q[2]; o[4] = q[1]; o[5] = q[3];
        int k = ekey_of[lines[i].state * 2];
        if (k != last_k) {
            Batch *bt = &batches[nbatch++];
            bt->first = nl; bt->count = 0; bt->state = (u16)lines[i].state; bt->opaque = 0; bt->zwrite = 0;
            bt->elem = 0; bt->flat = 0; bt->fog = (ek[k].bits & 0x100) != 0;
            last_k = k;
        }
        batches[nbatch - 1].count += 2;
        nl += 6;
        n3d += 2;
    }
    stat_lines = (u32)nlines;
    r_flush(lbuf, sizeof(Vert) * nl);
    if (overlap_ok)
        vb_i ^= 1;                                          /* the next picture writes the other buffers */
}

/* returns 1 when the texture is sampled with bilinear filtering */
static int bind_state(int s, int sharp)
{
    int lin = 0;
    C3D_TexEnv *env = C3D_GetTexEnv(0);
    C3D_TexEnvInit(env);
    C3D_Tex *t = state_tex[s];
    if (t) {
        u32 tp = states[s].tex;                              /* one texture can be used with several wrap modes */
        C3D_TexSetWrap(t, wrap_mode(tp & 0x10000, tp & 0x40000), wrap_mode(tp & 0x20000, tp & 0x80000));
        lin = smooth_on && !sharp && !ped_sprite(tp, states[s].attr);   /* test46; test48: peds sharp */
        GPU_TEXTURE_FILTER_PARAM f = lin ? GPU_LINEAR : GPU_NEAREST;
        C3D_TexSetFilter(t, f, f);
    } else {
        t = &white_tex;                                      /* untextured polygon: white texture x colour */
    }
    C3D_TexBind(0, t);
    if (((states[s].attr >> 4) & 3) == 1) {                  /* decal */
        C3D_TexEnvSrc(env, C3D_RGB, GPU_TEXTURE0, 0, 0);
        C3D_TexEnvFunc(env, C3D_RGB, GPU_REPLACE);
        C3D_TexEnvSrc(env, C3D_Alpha, GPU_TEXTURE0, GPU_PRIMARY_COLOR, 0);
        C3D_TexEnvFunc(env, C3D_Alpha, GPU_MODULATE);
    } else {
        C3D_TexEnvSrc(env, C3D_Both, GPU_TEXTURE0, GPU_PRIMARY_COLOR, 0);
        C3D_TexEnvFunc(env, C3D_Both, GPU_MODULATE);
    }
    return lin;
}

static void draw_3d(float sx, float eye)
{
    if (!n3d)
        return;
    /* eye = +-(3D slider).  The far reference depth gets a shift of ST_FAR, the near one none; see stereo_fit().
     * The parameters are the ones the frame was cut for (st_draw, see the stereo cuts) */
    float span = st_draw.span, conv = st_draw.conv;
    float kn[3];
    stereo_knee(conv, st_draw.lo, st_draw.var, kn);
    C3D_FVUnifSet(GPU_VERTEX_SHADER, u_params, sx, eye * ST_FAR / span, conv, 0.f);
    C3D_FVUnifSet(GPU_VERTEX_SHADER, u_stereo, st_draw.lo, st_draw.hi, fine_depth ? 1.f : 0.5f,
                  fine_depth ? 0.f : -0.5f);
    C3D_FVUnifSet(GPU_VERTEX_SHADER, u_knee, kn[0], kn[1], kn[2], 0.f);
    C3D_FVUnifSet(GPU_VERTEX_SHADER, u_view, view3d[0] * vz, view3d[1] * vz, view3d[2] * vz, view3d[3] * vz);
    C3D_BufInfo *bi = C3D_GetBufInfo();
    BufInfo_Init(bi);
    BufInfo_Add(bi, tri_base, sizeof(Vert), 3, 0x210);
    C3D_AlphaTest(true, GPU_GREATER, 0);
    int on_lines = 0, flat = 0, nopq = 0, fog = 0, aref = 0;
    if (fog_now) {
        C3D_FVUnifSet(GPU_VERTEX_SHADER, u_fog, fog_a, fog_b, 0.5f, 1.f);
        C3D_TexBind(1, fog_cur);
    }
    for (int i = 0; i < nbatch; i++) {                      /* opaque batches first, then translucent, then lines */
        const Batch *b = &batches[i];
        if (zbias_lsb > 0.f && (b->opaque || nopq)) {       /* zbias.txt: see zbias_lsb; translucent: none */
            C3D_DepthMap(true, -1.f, b->opaque ? -(float)nopq * zbias_lsb * (1.f / 16777215.f) : 0.f);
            nopq = b->opaque ? nopq + 1 : 0;
        }
        if (!b->elem && !on_lines) {
            bi = C3D_GetBufInfo();
            BufInfo_Init(bi);
            BufInfo_Add(bi, lbuf, sizeof(Vert), 3, 0x210);
            on_lines = 1;
        }
        if (b->flat != flat) {                              /* flat triangles: on the screen plane, no shift */
            flat = b->flat;
            C3D_FVUnifSet(GPU_VERTEX_SHADER, u_params, sx, flat ? 0.f : eye * ST_FAR / span, conv, 0.f);
        }
        int lin = bind_state(b->state, b->flat || !b->elem);
        /* test48: an opaque batch sampled bilinearly is cut at alpha 0.5 (its textures have 1-bit alpha): the
         * contour stays where nearest sampling puts it, and the half-texel ring of outline colour (alpha 0..0.5,
         * blended, but writing depth in draw order) is gone.  Translucent batches keep the DS's ALPHAREF 01 rule. */
        int want = b->opaque && lin ? 127 : 0;
        if (want != aref) {
            C3D_AlphaTest(true, GPU_GREATER, want);
            aref = want;
        }
        if (b->fog != fog) {
            fog = b->fog;
            fog_env(fog);
            fog_batches += (u32)fog;
        }
        C3D_DepthTest(true, GPU_GREATER, b->zwrite ? GPU_WRITE_ALL : GPU_WRITE_COLOR);
        if (b->elem)
            C3D_DrawElements(GPU_TRIANGLES, (int)b->count * 3, C3D_UNSIGNED_SHORT, ibuf + b->first);
        else
            C3D_DrawArrays(GPU_TRIANGLES, (int)b->first, (int)b->count * 3);
    }
    if (aref)
        C3D_AlphaTest(true, GPU_GREATER, 0);               /* the quads after the 3D assume 0 */
    if (fog)
        fog_env(0);                                         /* the quads after the 3D: one stage */
    if (fog_now)                                            /* never NULL: citro3d 1.7.1 reads the texture's */
        C3D_TexBind(1, &white_tex);                         /* type through it (console test30b: data abort at
                                                             * 0xC the first time the fog came on; Azahar reads
                                                             * page 0 and never crashed) */
    if (zbias_lsb > 0.f)
        C3D_DepthMap(true, -1.f, 0.f);                      /* the quads drawn after the 3D */
    stat_calls += (u32)nbatch;
}

/* ---- full-screen quads ----------------------------------------------------------------------------------------
 * Drawn with exactly the GPU state of the city viewer that is known to work on the console: depth test enabled
 * (GEQUAL, write all), one texture stage "texture x vertex colour".  The first version used a disabled depth test
 * and REPLACE stages and the real PICA200 never finished that command list (trace of test5).  Plain colour quads
 * use a white texture; layers are ordered by depth: z = 1 is the far plane (depth 0, like the cleared buffer),
 * z = QUAD_NEAR is in front of all 3D. */
#define QUAD_FAR 1.f
#define QUAD_NEAR (-0.998f)
#define QUAD_FADE (-0.997f)                  /* over all 3D, under the upper 2D plane */
#define QUAD_MENU (-0.999f)                  /* the port menu: over everything of the bottom screen */

static u32 add_quad(float r, float g, float b, float a, float v1, float z)
{
    static const float xy[6][2] = {{-1, 1}, {-1, -1}, {1, 1}, {1, 1}, {-1, -1}, {1, -1}};
    u32 first = nquad;
    for (int k = 0; k < 6; k++) {
        Vert *o = &vquad[nquad++];
        o->x = xy[k][0]; o->y = xy[k][1]; o->z = z; o->w = 1.f;
        o->r = r; o->g = g; o->b = b; o->a = a;
        o->s = (xy[k][0] + 1.f) * 0.5f;
        o->t = (1.f - xy[k][1]) * 0.5f * v1;                 /* t = 0 at the top, like the DS (see port.v.pica) */
    }
    return first;
}

/* a quad of one colour over DS rows y0..y1 (row 0 at the top), from x0 to x1 in units of the whole screen width
 * (-1 .. 1, drawn with sx = 1) */
static u32 add_rect(u32 c, float x0, float x1, int y0, int y1, float z)
{
    u32 first = add_quad((float)(c & 255) / 255.f, (float)((c >> 8) & 255) / 255.f, (float)((c >> 16) & 255) / 255.f,
                         (float)(c >> 24) / 255.f, 0.75f, z);
    float top = 1.f - 2.f * (float)y0 / 192.f, bot = 1.f - 2.f * (float)(y1 + 1) / 192.f;
    for (int k = 0; k < 6; k++) {
        Vert *o = &vquad[first + k];
        o->y = o->y > 0 ? top : bot;
        o->x = o->x > 0 ? x1 : x0;
    }
    return first;
}

/* tx1: a plane quad that samples the pre-pass target: the pre-pass draws the plane rotated (the shader's 90 degrees) at
 * scale k into the middle of the 512x512 target (x: 192 k rows of the picture, y: 256 k columns), so the texture
 * coordinates are the pre-pass's own mapping read back */
static u32 add_quad_r(float z, int k)
{
    u32 first = add_quad(1, 1, 1, 1, 0.75f, z);
    for (int v = 0; v < 6; v++) {
        Vert *o = &vquad[first + v];
        float qx = o->x, qy = o->y;
        float V0 = (1.f - 0.5f * (float)k * qx) * 0.5f;
        o->s = (0.375f * (float)k * qy + 1.f) * 0.5f;
        o->t = RT_FLIPV ? 1.f - V0 : V0;
    }
    return first;
}

static int quad_always;                      /* test40: the wide side bars win over any 3D depth */
static void draw_quad(u32 first, C3D_Tex *t, float sx)
{
    C3D_FVUnifSet(GPU_VERTEX_SHADER, u_params, sx, 0, 1.f, 0);
    C3D_FVUnifSet(GPU_VERTEX_SHADER, u_view, 1.f, 1.f, 0, 0);
    C3D_FVUnifSet(GPU_VERTEX_SHADER, u_stereo, -1.f, 1.f, 0.5f, -0.5f);   /* z' = (z - w) / 2 in the shader */
    C3D_FVUnifSet(GPU_VERTEX_SHADER, u_knee, 0.f, 0.f, 0.f, 0.f);          /* (no shift here: params.y = 0) */
    C3D_BufInfo *bi = C3D_GetBufInfo();
    BufInfo_Init(bi);
    BufInfo_Add(bi, vquad, sizeof(Vert), 3, 0x210);
    C3D_DepthTest(true, quad_always ? GPU_ALWAYS : GPU_GEQUAL, GPU_WRITE_ALL);
    C3D_AlphaTest(true, GPU_GREATER, 0);
    C3D_TexEnv *env = C3D_GetTexEnv(0);
    C3D_TexEnvInit(env);
    C3D_TexBind(0, t ? t : &white_tex);
    C3D_TexEnvSrc(env, C3D_Both, GPU_TEXTURE0, GPU_PRIMARY_COLOR, 0);
    C3D_TexEnvFunc(env, C3D_Both, GPU_MODULATE);
    C3D_DrawArrays(GPU_TRIANGLES, first, 6);
}

/* ---- the free-aim crosshair (test35) ------------------------------------------------------------------------
 * rt.c (h_xhair, once per game picture) gives the crosshair point P in the DS's clip space (the game's camera view x
 * projection: x, y, w as the 3D's own vertices have them); it is drawn right after the 3D with the 3D's own stereo
 * uniforms, so all its vertices (at P's w) get exactly the parallax of the wall or ground at P.  A plus sign, white
 * on a dark outline, about 11 DS pixels across; depth test "always" (enabled: the test5 hang), colour only. */
static volatile int xh_on;
static volatile float xh_clip[3];               /* x, y, w */
void render_xhair(int on, float x, float y, float w)
{
    xh_clip[0] = x;
    xh_clip[1] = y;
    xh_clip[2] = w;
    port_barrier();
    xh_on = on && w > 0.05f;
}

static u32 add_xhair(void)
{
    float cx = xh_clip[0], cy = xh_clip[1], w = xh_clip[2];
    if (!xh_on || w <= 0.05f)
        return ~0u;
    float px = w / 128.f, py = w / 96.f;              /* one DS pixel in clip units */
    float z = fine_depth ? -0.5f * w : 0.f;            /* inside the clip volume after the shader's z' */
    static const float arm[4][5] = {                  /* half width, half height (DS px), grey */
        {6.5f, 1.5f, 0.f}, {1.5f, 6.5f, 0.f}, {5.5f, 0.5f, 1.f}, {0.5f, 5.5f, 1.f}};
    u32 first = nquad;
    for (int k = 0; k < 4; k++) {
        u32 q = add_quad(arm[k][2], arm[k][2], arm[k][2], arm[k][2] ? 1.f : 0.85f, 0.75f, 0.f);
        for (int v = 0; v < 6; v++) {
            Vert *o = &vquad[q + v];
            o->x = cx + (o->x > 0 ? arm[k][0] : -arm[k][0]) * px;
            o->y = cy + (o->y > 0 ? arm[k][1] : -arm[k][1]) * py;
            o->z = z;
            o->w = w;
        }
    }
    return first;
}

static void draw_xhair(u32 first, float sx, float eye)
{
    float span = st_draw.span, conv = st_draw.conv, kn[3];
    stereo_knee(conv, st_draw.lo, st_draw.var, kn);
    C3D_FVUnifSet(GPU_VERTEX_SHADER, u_params, sx, eye * ST_FAR / span, conv, 0.f);
    C3D_FVUnifSet(GPU_VERTEX_SHADER, u_stereo, st_draw.lo, st_draw.hi, fine_depth ? 1.f : 0.5f, fine_depth ? 0.f : -0.5f);
    C3D_FVUnifSet(GPU_VERTEX_SHADER, u_knee, kn[0], kn[1], kn[2], 0.f);
    C3D_FVUnifSet(GPU_VERTEX_SHADER, u_view, view3d[0] * vz, view3d[1] * vz, view3d[2] * vz, view3d[3] * vz);
    C3D_BufInfo *bi = C3D_GetBufInfo();
    BufInfo_Init(bi);
    BufInfo_Add(bi, vquad, sizeof(Vert), 3, 0x210);
    C3D_DepthTest(true, GPU_ALWAYS, GPU_WRITE_COLOR);
    C3D_AlphaTest(true, GPU_GREATER, 0);
    C3D_TexEnv *env = C3D_GetTexEnv(0);
    C3D_TexEnvInit(env);
    C3D_TexBind(0, &white_tex);
    C3D_TexEnvSrc(env, C3D_Both, GPU_TEXTURE0, GPU_PRIMARY_COLOR, 0);
    C3D_TexEnvFunc(env, C3D_Both, GPU_MODULATE);
    C3D_DrawArrays(GPU_TRIANGLES, first, 24);
}

/* tx1: a plane quad: its own texture, or (2D filter soft / sharp) the pre-pass texture with premultiplied blending */
static void alpha_blend_std(void)
{
    C3D_AlphaBlend(GPU_BLEND_ADD, GPU_BLEND_ADD, GPU_SRC_ALPHA, GPU_ONE_MINUS_SRC_ALPHA, GPU_ONE, GPU_ONE_MINUS_SRC_ALPHA);
}

static void draw_plane(u32 first, u32 first_r, int i, float sx)
{
    if (!f2d_k[i] || first_r == ~0u) {
        draw_quad(first, &plane_tex[i], sx);
        return;
    }
    C3D_AlphaBlend(GPU_BLEND_ADD, GPU_BLEND_ADD, GPU_ONE, GPU_ONE_MINUS_SRC_ALPHA, GPU_ONE, GPU_ONE_MINUS_SRC_ALPHA);
    draw_quad(first_r, &rtt_tex[i], sx);
    alpha_blend_std();
}

/* quads of one frame */
typedef struct Quads {
    u32 under, over, clear, bright[2];
    u32 under_r, over_r;                     /* tx1: the same quads sampling the render-to-texture planes, ~0 = none */
    u32 fade;                                /* BLDCNT brightness effect on the 3D layer, ~0 = none */
    int skip3d;                              /* the fade is total: the 3D is not visible at all */
    u32 bars, nbars;                         /* wide: the side pieces of the bars (over_bars), 2 per run */
    u32 menu;                                /* the port menu over the bottom screen, ~0 = closed */
    u32 xhair;                               /* the free-aim crosshair (4 quads), ~0 = none */
} Quads;

/* one DS screen into one target (one eye) */
static void draw_screen(C3D_RenderTarget *tg, int eng, float sx, float eye, const Quads *q)
{
    C3D_RenderTargetClear(tg, C3D_CLEAR_ALL, 0x000000FF, 0);
    C3D_FrameDrawOn(tg);
    C3D_DepthMap(true, -1.f, 0.f);
    draw_plane(q->under, q->under_r, eng ? 2 : 0, sx);
    int wide = wide_now && tg != bottom;             /* the 3D (and what covers it) over the whole width */
    float wsx = wide ? 1.f : sx;
    if (eng == 0 && plane_info[0].has3d) {
        if (!q->skip3d) {
            if (q->clear != ~0u)
                draw_quad(q->clear, 0, wsx);
            /* The DS shows only its 4:3 picture; without a scissor the geometry outside it (which the DS clips
             * away) spills into the side bars of the wide top screen (console test8).  The framebuffer is
             * rotated: its second axis is the screen's horizontal one. */
            {   /* scissor = the DS viewport inside the 4:3 box (fb x = screen y from the bottom, fb y = screen
                 * x from the right) */
                float fb_w = tg == bottom ? 320.f : 400.f, box = fb_w * sx, x0 = (fb_w - box) * 0.5f;
                u32 l = (u32)((float)view_px[1] * 240.f / 192.f + 0.5f);
                u32 r = (u32)((float)(view_px[3] + 1) * 240.f / 192.f + 0.5f);
                u32 t = (u32)(x0 + (float)(255 - view_px[2]) * box / 256.f + 0.5f);
                u32 b = (u32)(x0 + (float)(256 - view_px[0]) * box / 256.f + 0.5f);
                if (wide) {                                  /* the full DS width (wide_now): to the screen's edges */
                    t = 0;
                    b = (u32)fb_w;
                }
                C3D_SetScissor(GPU_SCISSOR_NORMAL, l, t, r, b);
            }
            vz = wide && scope_on ? SCOPE_ZOOM : 1.f;
            draw_3d(sx, eye);
            if (q->xhair != ~0u && tg != bottom)
                draw_xhair(q->xhair, sx, eye);
            vz = 1.f;
            C3D_SetScissor(GPU_SCISSOR_DISABLE, 0, 0, 0, 0);
        }
        if (q->fade != ~0u)
            draw_quad(q->fade, 0, wsx);
        if (plane_info[0].over_used)
            draw_plane(q->over, q->over_r, 1, sx);
        if (wide) {
            quad_always = 1;                         /* test40: (console test38, every sniper scene: a thin column
                                                      * of the city at both screen edges) */
            for (u32 k = 0; k < q->nbars; k++)
                draw_quad(q->bars + 6 * k, 0, 1.f);
            quad_always = 0;
        }
    }
    if (q->bright[eng] != ~0u)
        draw_quad(q->bright[eng], 0, wide && eng == 0 ? wsx : sx);
    if (tg == bottom && q->menu != ~0u)
        draw_quad(q->menu, &menu_tex, sx);           /* last: nothing of the DS screen covers it */
}

/* ---- the 2D filter's pre-pass (tx1) -------------------------------------------------------------------------- */
static int rtt_get(int i)
{
    if (rtt_ok[i])
        return rtt_ok[i] > 0;
    rtt_ok[i] = -1;
    u32 v0 = vramSpaceFree();
    if (C3D_TexInitVRAM(&rtt_tex[i], 512, 512, GPU_RGBA8)) {
        rtt_tg[i] = C3D_RenderTargetCreateFromTex(&rtt_tex[i], GPU_TEXFACE_2D, 0, -1);   /* no depth buffer */
        if (rtt_tg[i]) {
            C3D_TexSetFilter(&rtt_tex[i], GPU_LINEAR, GPU_LINEAR);
            C3D_TexSetWrap(&rtt_tex[i], GPU_CLAMP_TO_EDGE, GPU_CLAMP_TO_EDGE);
            rtt_ok[i] = 1;
        } else
            C3D_TexDelete(&rtt_tex[i]);
    }
    port_trace(" render: 2D filter target %d (512x512 RGBA8, VRAM) %s; VRAM free %lu KB -> %lu KB\n", i,
               rtt_ok[i] > 0 ? "made" : "NOT available (the plane stays as pixel)", v0 >> 10, vramSpaceFree() >> 10);
    return rtt_ok[i] > 0;
}

/* plane i, nearest, premultiplied, at scale k into the middle of its target */
static void prepass(int i, u32 first, int k)
{
    if (rtt_k[i] != k) {
        C3D_RenderTargetClear(rtt_tg[i], C3D_CLEAR_COLOR, 0, 0);   /* (the border and the other scale's leftovers: transparent) */
        rtt_k[i] = k;
    }
    C3D_FrameDrawOn(rtt_tg[i]);
    C3D_DepthMap(true, -1.f, 0.f);
    C3D_FVUnifSet(GPU_VERTEX_SHADER, u_params, 0.5f * (float)k, 0, 1.f, 0);
    C3D_FVUnifSet(GPU_VERTEX_SHADER, u_view, 1.f, 0.375f * (float)k, 0, 0);
    C3D_FVUnifSet(GPU_VERTEX_SHADER, u_stereo, -1.f, 1.f, 0.5f, -0.5f);
    C3D_FVUnifSet(GPU_VERTEX_SHADER, u_knee, 0.f, 0.f, 0.f, 0.f);
    C3D_BufInfo *bi = C3D_GetBufInfo();
    BufInfo_Init(bi);
    BufInfo_Add(bi, vquad, sizeof(Vert), 3, 0x210);
    C3D_DepthTest(false, GPU_ALWAYS, GPU_WRITE_COLOR);
    C3D_AlphaTest(false, GPU_ALWAYS, 0);
    C3D_AlphaBlend(GPU_BLEND_ADD, GPU_BLEND_ADD, GPU_SRC_ALPHA, GPU_ZERO, GPU_ONE, GPU_ZERO);   /* rgb * a, a */
    C3D_TexEnv *env = C3D_GetTexEnv(0);
    C3D_TexEnvInit(env);
    C3D_TexBind(0, &plane_tex[i]);
    C3D_TexEnvSrc(env, C3D_Both, GPU_TEXTURE0, GPU_PRIMARY_COLOR, 0);
    C3D_TexEnvFunc(env, C3D_Both, GPU_MODULATE);
    C3D_DrawArrays(GPU_TRIANGLES, first, 6);
    C3D_DepthTest(true, GPU_GEQUAL, GPU_WRITE_ALL);          /* the state every picture starts with (gpu_setup) */
    C3D_AlphaTest(true, GPU_GREATER, 0);
    alpha_blend_std();
}

/* once a picture (not per eye), before the screens: the mode, the filters of the textures, the pre-pass of the planes shown */
static void filter2d_frame(Quads *q, int top_eng, int bot_eng)
{
    f2d_k[0] = f2d_k[1] = f2d_k[2] = 0;
    if (f2d_now != f2d_last) {
        f2d_last = f2d_now;
        for (int i = 0; i < 3; i++)                       /* soft: the planes under the 3D are sampled directly */
            C3D_TexSetFilter(&plane_tex[i], i != 1 && f2d_now == 1 ? GPU_LINEAR : GPU_NEAREST,
                             i != 1 && f2d_now == 1 ? GPU_LINEAR : GPU_NEAREST);
        port_trace(" render: 2D filter now %s at picture %lu\n", f2d_now == 2 ? "sharp" : f2d_now == 1 ? "soft" : "pixel", frame_no);
    }
    if (!f2d_now)
        return;
    /* all the targets this mode needs at once, the first time (VRAM is not taken in pieces while the game fills it) */
    for (int i = 0; i < 3; i++)
        if (rtt_ok[i] == 0 && (f2d_now == 2 || i == 1))
            rtt_get(i);
    int over = plane_info[0].has3d && plane_info[0].over_used;
    int shown[3] = {0, over, 0};
    shown[top_eng ? 2 : 0] = 1;
    if (render_bottom_gpu)
        shown[bot_eng ? 2 : 0] = 1;
    for (int i = 0; i < 3; i++) {
        if (!shown[i] || (f2d_now == 1 && i != 1) || !rtt_get(i))
            continue;
        int k = f2d_now == 2 ? 2 : 1;
        u32 first = i == 1 ? q->over : q->under;
        prepass(i, first, k);
        f2d_k[i] = k;
    }
}

/* 256x192 RGBA plane (row 0 on top) -> the 256x256 PICA texture (8x8 Morton tiles, rows from the bottom, bytes
 * A,B,G,R).  Only the 192 rows that are shown are written. */
static u8 morton[64];

static void upload_plane(const u8 *rgba, C3D_Tex *tex)
{
    const u32 *src = (const u32 *)rgba;
    u32 *dst = (u32 *)tex->data;
    for (u32 ty8 = 8; ty8 < 32; ty8++) {                    /* texture rows 64..255 = DS rows 191..0 */
        for (u32 tx8 = 0; tx8 < 32; tx8++) {
            u32 *d = dst + (ty8 * 32 + tx8) * 64;
            for (u32 j = 0; j < 8; j++) {
                const u32 *sp = src + (255 - (ty8 * 8 + j)) * 256 + tx8 * 8;
                const u8 *mt = morton + j * 8;
                for (u32 i = 0; i < 8; i++)
                    d[mt[i]] = __builtin_bswap32(sp[i]);
            }
        }
    }
    r_flush((u8 *)tex->data + 64 * 256 * 4, 192 * 256 * 4);
}

/* the menu picture (u32 A B G R, as the planes) -> menu_tex (RGBA4, the Morton tiles of upload_plane) */
static void upload_menu(const u32 *src)
{
    u16 *dst = (u16 *)menu_tex.data;
    for (u32 ty8 = 8; ty8 < 32; ty8++)                      /* texture rows 64..255 = DS rows 191..0 */
        for (u32 tx8 = 0; tx8 < 32; tx8++) {
            u16 *d = dst + (ty8 * 32 + tx8) * 64;
            for (u32 j = 0; j < 8; j++) {
                const u32 *sp = src + (255 - (ty8 * 8 + j)) * 256 + tx8 * 8;
                const u8 *mt = morton + j * 8;
                for (u32 i = 0; i < 8; i++) {
                    u32 c = sp[i];
                    d[mt[i]] = (u16)((c & 0xF0) << 8 | (c >> 4 & 0xF00) | (c >> 16 & 0xF0) | c >> 28);
                }
            }
        }
    r_flush((u8 *)menu_tex.data + 64 * 256 * 2, 192 * 256 * 2);
}

/* ---- only the tiles that changed ---------------------------------------------------------------------------------
 * Console test26: "planes 2.5-4 ms": one plane upload (49152 pixels read, byte-swapped, scattered into the texture,
 * 196 KB flushed) cost about 2.7 ms - memory traffic, not arithmetic - and nearly every picture had one, although
 * little of a plane changes from picture to picture (a clock digit, a blip; while driving the radar circle).
 * A PICA texture is made of 8x8 tiles, 256 bytes each, in raster order: a DS plane is 24 rows of 32 of them.
 * The compositor says which tiles it may have changed (c2d_changed: the ones it drew on in this picture or the one
 * before); the 2D job (plane_scan, right after composing, on the same core) compares just those with what the
 * texture holds and notes the ones that differ; the render thread uploads these (upload_tiles) and flushes the part
 * of the texture they span.
 * The comparison is with the texture itself, pixel for pixel, so it is exact and there is no second record of the
 * texture's content that could drift away from it.  (A first version kept a hash per tile instead, each step
 * h = (h ^ pixel) * odd.  A product never carries a difference downwards: two pixels that changed in bit 31 only
 * - the top bit of alpha, HUD pixels going from opaque to half transparent - cancelled, the tile was not sent, and
 * a tile that is missed stays wrong until it changes again.  Found in review, before any console test.)
 * The texture's memory is ordinary cached memory (linear heap) that only the render thread writes, and only while
 * no 2D job runs (upload_tiles / upload_plane, both after the jobs of a picture are done): a job may read it. */
#define TROWS (DS_H / 8)
static u32 tile_look[3][TROWS];              /* per row of tiles, bit = column: may differ from the texture */
static u32 tile_send[3][TROWS];              /* differs from the texture: upload */
static u8 tile_known[3];                     /* 0: plane and texture were written in some other way: look at all */
static u32 st_tiles_seen[3], st_tiles_sent;
static const u8 mrow[8] = {0, 2, 8, 10, 32, 34, 40, 42};    /* Morton offset of a tile's rows; columns: 0 1 4 5 16 17 20 21 */

/* a 2D job, after c2d_render: 'changed' from the compositor; look = 0: the plane is not shown now, only noted */
static void plane_scan(int i, const u32 *changed, int look)
{
    int known = tile_known[i];
    for (u32 r = 0; r < TROWS; r++)
        tile_look[i][r] |= known ? changed[r] : ~0u;
    tile_known[i] = 1;
    if (!look)
        return;
    const u32 *src = (const u32 *)plane_rgba[i];
    const u32 *tex = (const u32 *)plane_tex[i].data;
    u32 n = 0;
    for (u32 r = 0; r < TROWS; r++) {
        u32 m = tile_look[i][r], send = 0;
        if (!m)
            continue;
        tile_look[i][r] = 0;
        for (; m; m &= m - 1, n++) {
            u32 c = (u32)__builtin_ctz(m);
            /* the same walk as upload_tiles: DS rows 8r+7 .. 8r = the texture tile's rows 0 .. 7 */
            const u32 *d = tex + ((31 - r) * 32 + c) * 64;
            const u32 *sp = src + (r * 8 + 7) * DS_W + c * 8;
            for (u32 j = 0; j < 8; j++, sp -= DS_W) {
                const u32 *q = d + mrow[j];
                if ((q[0] ^ __builtin_bswap32(sp[0])) | (q[1] ^ __builtin_bswap32(sp[1])) |
                    (q[4] ^ __builtin_bswap32(sp[2])) | (q[5] ^ __builtin_bswap32(sp[3])) |
                    (q[16] ^ __builtin_bswap32(sp[4])) | (q[17] ^ __builtin_bswap32(sp[5])) |
                    (q[20] ^ __builtin_bswap32(sp[6])) | (q[21] ^ __builtin_bswap32(sp[7]))) {
                    send |= 1u << c;
                    break;
                }
            }
        }
        tile_send[i][r] |= send;
    }
    st_tiles_seen[i] += n;
}

/* render thread, GPU idle: the noted tiles of plane i into its texture */
static void upload_tiles(int i)
{
    const u32 *src = (const u32 *)plane_rgba[i];
    u32 *dst = (u32 *)plane_tex[i].data;
    u32 lo = ~0u, hi = 0, n = 0;
    for (u32 r = 0; r < TROWS; r++) {
        u32 m = tile_send[i][r];
        if (!m)
            continue;
        tile_send[i][r] = 0;
        u32 t0 = (31 - r) * 32;                             /* DS rows 8r .. 8r+7 = texture tile row 31 - r, bottom up */
        if (t0 + (u32)__builtin_ctz(m) < lo) lo = t0 + (u32)__builtin_ctz(m);
        if (t0 + 31 - (u32)__builtin_clz(m) > hi) hi = t0 + 31 - (u32)__builtin_clz(m);
        for (; m; m &= m - 1, n++) {
            u32 c = (u32)__builtin_ctz(m);
            u32 *d = dst + (t0 + c) * 64;
            const u32 *sp = src + (r * 8 + 7) * DS_W + c * 8;
            for (u32 j = 0; j < 8; j++, sp -= DS_W) {
                u32 *q = d + mrow[j];
                q[0] = __builtin_bswap32(sp[0]); q[1] = __builtin_bswap32(sp[1]);
                q[4] = __builtin_bswap32(sp[2]); q[5] = __builtin_bswap32(sp[3]);
                q[16] = __builtin_bswap32(sp[4]); q[17] = __builtin_bswap32(sp[5]);
                q[20] = __builtin_bswap32(sp[6]); q[21] = __builtin_bswap32(sp[7]);
            }
        }
    }
    if (!n)
        return;
    r_flush(dst + lo * 64, (hi - lo + 1) * 256);
    stat_uploads++;
    st_tiles_sent += n;
}

#ifdef CTW_EMU
/* emulator build: after its tiles were uploaded a texture must hold exactly what a full upload_plane would write */
static void upload_check(int i)
{
    const u32 *src = (const u32 *)plane_rgba[i], *dst = (const u32 *)plane_tex[i].data;
    u32 bad = 0;
    for (u32 ty8 = 8; ty8 < 32; ty8++)
        for (u32 tx8 = 0; tx8 < 32; tx8++)
            for (u32 j = 0; j < 8; j++)
                for (u32 k = 0; k < 8; k++)
                    bad += dst[(ty8 * 32 + tx8) * 64 + morton[j * 8 + k]] !=
                           __builtin_bswap32(src[(255 - (ty8 * 8 + j)) * 256 + tx8 * 8 + k]);
    st_upcheck++;
    if (bad) {
        st_upbad++;
        port_trace("MISMATCH 2D plane %d, picture %lu: %lu texture pixels differ from a full upload\n", i, frame_no, bad);
    }
}
#endif

/* a plane and its texture were written in some other way (test pattern, probes) */
static void plane_scribbled(int i)
{
    tile_known[i] = 0;
    c2d_forget();
}

/* ---- composing the two 2D engines --------------------------------------------------------------------------------
 * Console test16: the game ran at full speed but a picture took 31 ms (2D of both screens 11.6, 3D frame 10.8,
 * texture uploads 5.5, drawing 2) - more than the 33 ms between two frames of the game in a quarter of the cases,
 * so every now and then a frame stayed on the screen for three display refreshes instead of two: stutter.
 * Now the two engines are two jobs; a helper thread on core 1 (the "system" core, of which an application may
 * use up to 80 %) takes them while the render thread prepares the 3D frame, and the render thread takes whatever
 * is left when it is done.  A job is claimed with an atomic compare-and-swap, so each runs exactly once.
 * Each job also finds the tiles of its planes that changed (plane_scan): only those are uploaded. */
static u8 dummy_over[DS_W * DS_H * 4] __attribute__((aligned(4)));   /* (the compositor writes words) */
static volatile int r_crashed;                /* a video thread took an exception or hangs: r_crash_text */
static char r_crash_text[160];
static volatile int job_state[2];            /* 0 = to do, 1 = taken, 2 = done */
static Thread h_thread;
static LightEvent h_go;
static volatile int h_on, h_quit;

static void job_run(int j)
{
    u64 t0 = svcGetSystemTick();
    if (j == 0) {
        c2d_render(0, plane_rgba[0], plane_rgba[1], &plane_info[0]);
        over_scan();                             /* the edges of the box covered by a 2D picture (see wide_on) */
        plane_scan(0, c2d_changed(0, 0), 1);
        plane_scan(1, c2d_changed(0, 1), plane_info[0].has3d && plane_info[0].over_used);
    } else {
        ricon_before();                          /* test30: the HUD's station icon while an extra station plays */
        c2d_render(1, plane_rgba[2], dummy_over, &plane_info[1]);
        ricon_after((u32 *)plane_rgba[2]);       /* (its tiles count as changed: c2d_drew) */
        plane_scan(2, c2d_changed(1, 0), 1);
    }
    t_job[j] += svcGetSystemTick() - t0;
    port_barrier();                              /* the planes have left this core before "done" is seen */
    job_state[j] = 2;
    port_barrier();
}

static int job_try(int j)
{
    if (!__sync_bool_compare_and_swap(&job_state[j], 0, 1))
        return 0;
    job_run(j);
    return 1;
}

/* ---- setup and per frame -------------------------------------------------------------------------------------- */
int render_bottom_gpu = 1;       /* 0: the bottom screen is not drawn by the GPU (fallback chosen by the tests) */
static DVLB_s *shader2;
static shaderProgram_s program2;
static int u2_rowX, u2_rowY, u2_rowW, u2_proj, u2_water;
typedef struct PVert { float x, y, z, u, v; u8 r, g, b, a; } PVert;
static PVert *pquad;

static void use_port_pipeline(void)
{
    C3D_BindProgram(&program);
    C3D_AttrInfo *attr = C3D_GetAttrInfo();
    AttrInfo_Init(attr);
    AttrInfo_AddLoader(attr, 0, GPU_FLOAT, 4);
    AttrInfo_AddLoader(attr, 1, GPU_FLOAT, 4);
    AttrInfo_AddLoader(attr, 2, GPU_FLOAT, 2);
}

/* everything that lives inside citro3d (repeated after a GPU reset) */
static int gpu_setup(void)
{
    if (!C3D_Init(C3D_DEFAULT_CMDBUF_SIZE * 4))
        return 0;
    top_l = C3D_RenderTargetCreate(240, 400, GPU_RB_RGBA8, GPU_RB_DEPTH24);
    top_r = C3D_RenderTargetCreate(240, 400, GPU_RB_RGBA8, GPU_RB_DEPTH24);
    bottom = C3D_RenderTargetCreate(240, 320, GPU_RB_RGBA8, GPU_RB_DEPTH24);
    if (!top_l || !top_r || !bottom)
        return 0;
    C3D_RenderTargetSetOutput(top_l, GFX_TOP, GFX_LEFT, transfer);
    C3D_RenderTargetSetOutput(top_r, GFX_TOP, GFX_RIGHT, transfer);
    C3D_RenderTargetSetOutput(bottom, GFX_BOTTOM, GFX_LEFT, transfer);
    use_port_pipeline();
    C3D_TexEnv *env = C3D_GetTexEnv(0);
    C3D_TexEnvInit(env);
    C3D_TexEnvSrc(env, C3D_Both, GPU_TEXTURE0, GPU_PRIMARY_COLOR, 0);
    C3D_TexEnvFunc(env, C3D_Both, GPU_MODULATE);
    C3D_CullFace(GPU_CULL_NONE);
    C3D_DepthTest(true, GPU_GEQUAL, GPU_WRITE_ALL);
    C3D_AlphaTest(true, GPU_GREATER, 0);
    C3D_AlphaBlend(GPU_BLEND_ADD, GPU_BLEND_ADD, GPU_SRC_ALPHA, GPU_ONE_MINUS_SRC_ALPHA, GPU_ONE,
                   GPU_ONE_MINUS_SRC_ALPHA);
    return 1;
}

int render_init(void)
{
    /* the text console (used for the start-up messages) switched the top screen to RGB565 single-buffered;
     * the GPU output below writes RGB8 */
    gfxSetScreenFormat(GFX_TOP, GSP_BGR8_OES);
    gfxSetScreenFormat(GFX_BOTTOM, GSP_BGR8_OES);
    gfxSetDoubleBuffering(GFX_TOP, true);
    gfxSetDoubleBuffering(GFX_BOTTOM, true);
    shader = DVLB_ParseFile((u32 *)port_shbin, port_shbin_size);
    shader2 = DVLB_ParseFile((u32 *)proven_shbin, proven_shbin_size);
    if (!shader || !shader2)
        return 0;
    shaderProgramInit(&program);
    shaderProgramInit(&program2);
    if (R_FAILED(shaderProgramSetVsh(&program, &shader->DVLE[0])) ||
        R_FAILED(shaderProgramSetVsh(&program2, &shader2->DVLE[0])))
        return 0;
    u_params = shaderInstanceGetUniformLocation(program.vertexShader, "params");
    u_view = shaderInstanceGetUniformLocation(program.vertexShader, "view");
    u_stereo = shaderInstanceGetUniformLocation(program.vertexShader, "stereo");
    u_fog = shaderInstanceGetUniformLocation(program.vertexShader, "fog");
    u_knee = shaderInstanceGetUniformLocation(program.vertexShader, "knee");
    u2_rowX = shaderInstanceGetUniformLocation(program2.vertexShader, "rowX");
    u2_rowY = shaderInstanceGetUniformLocation(program2.vertexShader, "rowY");
    u2_rowW = shaderInstanceGetUniformLocation(program2.vertexShader, "rowW");
    u2_proj = shaderInstanceGetUniformLocation(program2.vertexShader, "projection");
    u2_water = shaderInstanceGetUniformLocation(program2.vertexShader, "waterUV");
    if (u_params < 0 || u_view < 0 || u_stereo < 0 || u_fog < 0 || u_knee < 0 || u2_rowX < 0 || u2_rowY < 0 || u2_rowW < 0 || u2_proj < 0 || u2_water < 0)
        return 0;
    if (!gpu_setup())
        return 0;
    /* (before the game's first 3D command: main() starts the geometry engine later) */
    st_smooth = !port_switch_off("nostereosmooth.txt");
    fine_depth = !port_switch_off("nofinedepth.txt");
    wide_sw = !port_switch_off("nowide.txt");
    wide_on = wide_sw && port_set.wide;
    smooth_sw = !port_switch_off("notexsmooth.txt");
    smooth_on = smooth_sw && port_set.texsmooth;
    port_trace(" render: smooth textures %s%s\n", smooth_on ? "on" : "off", smooth_sw ? "" : " (notexsmooth.txt)");
    st29 = !port_switch_off("nostereo29.txt");
    st_cut_sw = !port_switch_off("nostcut.txt");
    FILE *sf = port_dev_open("stereo.txt", "rb");
#ifdef CTW_EMU
    if (!sf && port_product)                              /* the emulator rig's CIA is a product build: this file still works (tx2) */
        sf = fopen(PORT_DIR "/stereo.txt", "rb");
#endif
    if (sf) {
        float m = 0, pp = 0;
        int k = fscanf(sf, "%f %f", &m, &pp);
        if (k >= 1 && m >= 0.25f && m <= 3.f) {
            st_max = m;
            st_file = 1;
        }
        if (st_file && k >= 2 && pp >= 0.f && pp <= 0.08f) {
            st_pop = pp;
            st_file = 2;
        }
        fclose(sf);
    }
    FILE *ff = port_dev_open("filter2d.txt", "rb");      /* tx1: 0 pixel, 1 soft, 2 sharp (DEV mode only) */
#ifdef CTW_EMU
    if (!ff && port_product)                              /* the emulator rig's CIA is a product build: this one file still works */
        ff = fopen(PORT_DIR "/filter2d.txt", "rb");
#endif
    if (ff) {
        int m = -1;
        if (fscanf(ff, "%d", &m) == 1 && m >= 0 && m <= 2)
            f2d_file = m;
        fclose(ff);
    }
#if PORT_ST_EXPERIMENTS
    for (int k = 0; k < 3; k++) {                         /* tx2: nearfade.txt 0..2, poplimit.txt 0..1, convmode.txt 0..1 (DEV mode; the emulator's CIA too) */
        const char *nm = k == 2 ? "convmode.txt" : k ? "poplimit.txt" : "nearfade.txt";
        FILE *nf = port_dev_open(nm, "rb");
#ifdef CTW_EMU
        if (!nf && port_product) {
            char pth[64];
            snprintf(pth, sizeof pth, PORT_DIR "/%s", nm);
            nf = fopen(pth, "rb");
        }
#endif
        if (nf) {
            int m = -1;
            if (fscanf(nf, "%d", &m) == 1 && m >= 0 && m <= (k == 2 ? 3 : k ? 1 : 2)) {
                if (k == 2) cm_file = m; else if (k) pl_file = m; else nf_file = m;
            }
            fclose(nf);
        }
    }
#endif
    port_trace(" render: near objects %s%s, pop-out limit %s%s\n", nearfade_mode() == 2 ? "hold" : nearfade_mode() == 1 ? "soft" : "fade",
               nf_file >= 0 ? " (nearfade.txt)" : "", (pl_file >= 0 ? pl_file : port_set.poplimit) ? "11 px" : "off", pl_file >= 0 ? " (poplimit.txt)" : "");
    port_trace(" render: screen plane %s%s\n", cm_name[convmode_now()], cm_file >= 0 ? " (convmode.txt)" : "");
    port_trace(" render: 2D filter %s%s\n", port_set.filter2d == 2 ? "sharp" : port_set.filter2d == 1 ? "soft" : "pixel",
               f2d_file >= 0 ? (f2d_file == 2 ? ", forced sharp by filter2d.txt" : f2d_file == 1 ? ", forced soft by filter2d.txt" :
                                ", forced pixel by filter2d.txt") : "");
    gx_set_pica_depth(fine_depth);
    FILE *zf = port_dev_open("zbias.txt", "rb");
    if (zf) {
        if (fscanf(zf, "%f", &zbias_lsb) != 1 || !(zbias_lsb > 0.f) || !(zbias_lsb <= 64.f))
            zbias_lsb = 0;
        fclose(zf);
    }
    port_trace(" render: citro3d, targets, shaders ok; stereo smoothing %s, fine depth %s, depth bias %.3g, wide top screen %s%s, stereo %s (top of the slider %.2f%s, pop-out %.3f%s), stereo cuts %s\n",
               st_smooth ? "on" : "off", fine_depth ? "on" : "off", (double)zbias_lsb, wide_on ? "on" : "off",
               wide_sw ? "" : " (nowide.txt)", st29 ? "test29" : "test28", (double)(st29 ? stereo_max() : 1.f),
               st_file >= 1 ? " stereo.txt" : "", (double)(st29 ? stereo_pop() : ST_POP), st_file >= 2 ? " stereo.txt" : "", st_cut_sw ? "on" : "off (nostcut.txt)");
    gspSetEventCallback(GSPGPU_EVENT_PSC0, on_gsp_event, (void *)0, false);
    gspSetEventCallback(GSPGPU_EVENT_PSC1, on_gsp_event, (void *)1, false);
    gspSetEventCallback(GSPGPU_EVENT_PPF, on_gsp_event, (void *)2, false);
    gspSetEventCallback(GSPGPU_EVENT_P3D, on_gsp_event, (void *)3, false);
    for (int i = 0; i < 2; i++) {
        ibufs[i] = linearMemAlign(2 * IB_CAP, 0x80);
        lbufs[i] = linearMemAlign(sizeof(Vert) * LB_VERTS, 0x80);
    }
    overlap_ok = 1;
    ibuf = ibufs[0];
    lbuf = lbufs[0];
    vquad = linearAlloc(sizeof(Vert) * QUAD_VERTS);
    pquad = linearAlloc(sizeof(PVert) * 6);
    batches = malloc(sizeof(Batch) * (GX_MAX_TRIS + 2 * GX_MAX_STATES + MAX_LINES));
    ekey_of = malloc(2 * 2 * GX_MAX_STATES);
    tri_slot = malloc(4 * GX_MAX_TRIS);
    states = malloc(sizeof(GxState) * GX_MAX_STATES);
    state_tex = malloc(sizeof(C3D_Tex *) * GX_MAX_STATES);
    /* test28 switches: notex16.txt = test27 texture decode (RGBA8 via a 4 MB scratch buffer), notexguard.txt =
     * test27 rule for textures in flight, notexcause.txt = no decode causes / top list */
    tex16 = !port_switch_off("notex16.txt");
    tex_guard_on = !port_switch_off("notexguard.txt");
    tex_causes = !port_switch_off("notexcause.txt");
    redo_rehash = !port_switch_off("noredohash.txt");
    fog_on = !port_switch_off("nofog.txt");
    ricon_init();                                /* test30: icons of the extra radio stations (radioicon.c) */
    port_trace(" render: textures %s, in-flight guard %s, decode causes %s, redo rehash %s\n", tex16 ? "RGBA5551 one pass" : "RGBA8 (notex16)",
               tex_guard_on ? "on" : "off (notexguard)", tex_causes ? "on" : "off (notexcause)", redo_rehash ? "on" : "off (noredohash)");
    tex_scratch = tex16 ? 0 : port_big_alloc(TEX_SCRATCH);   /* the one-pass decoder needs none: 4 MB saved */
    int ok = ibufs[0] && ibufs[1] && lbufs[0] && lbufs[1] && vquad && pquad && batches && ekey_of && tri_slot && states && state_tex && (tex16 || tex_scratch);
    port_trace(" render: buffers %s\n", ok ? "ok" : "FAILED");
    if (!ok)
        return 0;
    for (u32 j = 0; j < 8; j++)
        for (u32 i = 0; i < 8; i++)
            morton[j * 8 + i] = (u8)((i & 1) | ((j & 1) << 1) | ((i & 2) << 1) | ((j & 2) << 2) | ((i & 4) << 2) |
                                     ((j & 4) << 3));
    for (int i = 0; i < 3; i++) {
        if (!C3D_TexInit(&plane_tex[i], 256, 256, GPU_RGBA8))
            return 0;
        memset(plane_tex[i].data, 0, 256 * 256 * 4);
        r_flush(plane_tex[i].data, 256 * 256 * 4);
        C3D_TexSetFilter(&plane_tex[i], GPU_NEAREST, GPU_NEAREST);
        C3D_TexSetWrap(&plane_tex[i], GPU_CLAMP_TO_EDGE, GPU_CLAMP_TO_EDGE);
        plane_rgba[i] = calloc(256 * 256, 4);
        if (!plane_rgba[i])
            return 0;
    }
    for (int i = 0; i < 2; i++) {                             /* the DS fog table (fog_frame) */
        if (!C3D_TexInit(&fog_tex[i], 64, 8, GPU_L8))
            return 0;
        memset(fog_tex[i].data, 0xFF, 64 * 8);
        r_flush(fog_tex[i].data, 64 * 8);
        C3D_TexSetFilter(&fog_tex[i], GPU_LINEAR, GPU_LINEAR);
        C3D_TexSetWrap(&fog_tex[i], GPU_CLAMP_TO_EDGE, GPU_CLAMP_TO_EDGE);
    }
    port_trace(" render: DS fog %s\n", fog_on ? "on" : "off (nofog.txt)");
    if (!C3D_TexInit(&white_tex, 8, 8, GPU_RGBA8))
        return 0;
    memset(white_tex.data, 0xFF, 8 * 8 * 4);
    r_flush(white_tex.data, 8 * 8 * 4);
    C3D_TexSetFilter(&white_tex, GPU_NEAREST, GPU_NEAREST);
    C3D_TexSetWrap(&white_tex, GPU_REPEAT, GPU_REPEAT);
    return 1;
}

void render_fini(void)
{
    C3D_Fini();
}

/* ---- does the helper pay off? -------------------------------------------------------------------------------------
 * Core 1 is shared with the system, and when the render thread has to wait for the helper longer than the jobs the
 * helper took would have taken on the render thread itself, the helper is left out for a while (a rest).
 * Until test26 the wait was compared with half the cost of both jobs, which came to the same while the two screens
 * were of one size (A 4 ms, B 10 ms: a wait of 4.5 against 7), and a rest was 600 pictures.  With the cheaper
 * compositor A is a small fraction of B, and the helper takes B (h_main), sometimes both: half the sum (about 3 ms)
 * is well below what the helper saves (B alone about 5 ms), and a scene with little 3D to prepare, in which the
 * render thread waits for most of B, would have sent the helper away for 20 seconds although it still paid off -
 * and those 20 seconds reach into the next heavy scene, where it saves all of B.  So:
 *  - the cost of each job on the render thread is kept separately (measured whenever the job runs there), and the
 *    wait is compared with the jobs the helper really took; both averages run over the pictures in which it took
 *    one;
 *  - the wait has to exceed the saving by a quarter.  A rest is decided in the scene at hand: with no 3D to prepare
 *    the helper gains only the time of A (the wait is B - A against B), so a helper that is a few percent slower
 *    than this thread would tip the balance, at a loss of tenths of a millisecond per picture, while the rest that
 *    follows can cost B per picture;
 *  - a rest starts short and grows.  What a job costs here is only known from the times it ran here, that is from
 *    the last rest, and the cost of a screen changes with the scene (a menu, the PDA with the radar, a cutscene):
 *    when it has gone up, the wait looks too long although the helper is fine.  32 pictures (a second) are enough
 *    to measure both jobs again; if the helper really is too slow the next rest comes soon, and each rest that
 *    starts within 600 pictures of the last one is twice as long, up to the 600 of before.
 * Costs and wait in system ticks; mine_a / mine_b: the render thread did that job itself, in cost_a / cost_b;
 * helper: it was called for this picture.  Returns the number of pictures to rest, 0: none. */
#define REST_MIN 32
#define REST_MAX 600
static u32 helper_rule(int mine_a, int mine_b, u32 cost_a, u32 cost_b, int helper, u32 wait)
{
    static u32 own[2] = {SYSCLOCK_ARM11 / 1000 * 6, SYSCLOCK_ARM11 / 1000 * 6};   /* job A / B on the render thread (start: 6 ms) */
    static u32 wait_avg, save_avg;
    static u32 rest_len, since = REST_MAX;      /* the last rest; pictures with the helper since it ended */
    static int fresh = 1;                       /* the first picture with the helper (again) */
    if (mine_a)
        own[0] += ((s32)cost_a - (s32)own[0]) / 8;
    if (mine_b)
        own[1] += ((s32)cost_b - (s32)own[1]) / 8;
    if (!helper) {
        fresh = 1;
        return 0;
    }
    if (fresh) {                                /* the wait has to build up, against the job the helper takes first */
        fresh = 0;
        wait_avg = 0;
        save_avg = own[1];
    }
    since++;
    if (mine_a + mine_b == 2)
        return 0;
    u32 saved = (mine_a ? 0 : own[0]) + (mine_b ? 0 : own[1]);
    wait_avg += ((s32)wait - (s32)wait_avg) / 8;
    save_avg += ((s32)saved - (s32)save_avg) / 8;
    if (wait_avg <= save_avg + save_avg / 4)
        return 0;
    rest_len = since > REST_MAX ? REST_MIN : rest_len * 2 < REST_MAX ? rest_len * 2 : REST_MAX;
    since = 0;
    return rest_len;
}

/* One frame.  use_ds = 0: self-test before the DS memory exists (test pattern instead of the DS screens).
 * Returns 0 when the GPU did not finish the previous frame within 3 s (render_gpu_stuck is set). */
static int render_do(int use_ds)
{
    frame_no++;
    int trace = frame_no <= 3;                                /* step-by-step trace of the first frames */
    if (render_gpu_stuck)
        return 0;
    /* 2D planes: started here, finished after the 3D frame has been prepared (see "composing the two 2D engines") */
    u64 tk = svcGetSystemTick(), tn;
#define LAP(acc) (tn = svcGetSystemTick(), (acc) += tn - tk, tk = tn)
    stat_frames++;
    wide_on = wide_sw && port_set.wide;                       /* the menu may change it any time (before the jobs) */
    smooth_on = smooth_sw && port_set.texsmooth;
    lazy_left = BLEED_LAZY;                                   /* test48: see get_texture */
    lazy_watch();
    static u32 h_rest;                                       /* pictures to go without the helper (helper_rule) */
    int helper = h_on && !h_rest;
    if (h_rest)
        h_rest--;
    if (use_ds) {
        job_state[0] = job_state[1] = 0;
        port_barrier();
        if (helper)
            LightEvent_Signal(&h_go);
    } else {
        plane_scribbled(0);
        plane_scribbled(2);
        memset(plane_info, 0, sizeof plane_info);
        for (u32 y = 0; y < DS_H; y++)
            for (u32 x = 0; x < DS_W; x++) {
                u32 c = 0xFF000000u | ((x ^ y) & 16 ? 0x00404040u : 0x00202020u) | (frame_no & 1 ? 0x30 : 0);
                ((u32 *)plane_rgba[0])[y * DS_W + x] = c;
                ((u32 *)plane_rgba[2])[y * DS_W + x] = c;
            }
    }
    LAP(t_c2d);
    /* Everything the CPU has to do for this picture comes BEFORE the wait for the GPU: the GPU needs about 10 ms
     * for the previous picture, and until test18 the render thread sat out 7 ms of that doing nothing (log:
     * "wait 7.1").  The 3D frame goes into the vertex buffer the GPU is not reading, texture rewrites that could
     * touch the picture in flight are postponed (textures_redo). */
    port.rstage = ST_3D_COPY;
    if (use_ds)
        take_3d_frame();
    LAP(t_3d);
    if (use_ds) {                                             /* the 2D jobs the helper has not taken, then wait */
        port.rstage = ST_C2D_A;
        int mine_a = job_try(0);
        u64 tb = svcGetSystemTick();
        port.rstage = ST_C2D_B;
        int mine_b = job_try(1);
        stat_helped += 2u - (u32)(mine_a + mine_b);
        u64 t0 = svcGetSystemTick();
        while (job_state[0] != 2 || job_state[1] != 2) {
            if (r_crashed || svcGetSystemTick() - t0 > 3ull * SYSCLOCK_ARM11) {
                if (!r_crashed) {
                    snprintf(r_crash_text, sizeof r_crash_text, "2D helper thread stopped responding\n(details in trace.txt)");
                    r_crashed = 1;
                }
                return 0;
            }
            svcSleepThread(50000);
        }
        /* (tk: the end of the 3D part, just above) */
        u32 rest = helper_rule(mine_a, mine_b, (u32)(tb - tk), (u32)(t0 - tb), helper, (u32)(svcGetSystemTick() - t0));
        if (rest) {
            h_rest = rest;
            stat_rests++;
        }
    }
    if (use_ds) {                                             /* the display set-up, whenever it changes */
        static u32 last[10], nlog;
        const volatile u16 *io = (const volatile u16 *)0x04000000;
        u32 now[10] = {*(const volatile u32 *)0x04000000, io[0x08 / 2], io[0x60 / 2], io[0x50 / 2] | (u32)io[0x52 / 2] << 16,
                       io[0x54 / 2], io[0x48 / 2] | (u32)io[0x4A / 2] << 16, io[0x6C / 2], io[0x304 / 2],
                       *(const volatile u32 *)0x04000350, *(const volatile u32 *)0x04001000};
        if (frame_no % 600 == 0 && nlog > 54)
            nlog = 54;                                        /* later changes: a few per 600 pictures */
        if (memcmp(now, last, sizeof now) != 0 && nlog < 60) {
            nlog++;
            memcpy(last, now, sizeof now);
            port_trace(" f%lu display: DISPCNT %08lX BG0CNT %04lX 3DCNT %04lX BLD %08lX BLDY %04lX WIN %08lX MBRIGHT %04lX "
                       "POWCNT %04lX CLEAR %08lX DISPCNT_B %08lX swaps %lu tris %d\n", frame_no, now[0], now[1], now[2],
                       now[3], now[4], now[5], now[6], now[7], now[8], now[9], gx_swap_count(),
                       gx_frame() ? gx_frame()->ntris : 0);
        }
    }
    if (trace) port_trace(" f%lu 2D ok (A: 3d=%d off=%d, B: off=%d)\n", frame_no, plane_info[0].has3d,
                          plane_info[0].display_off, plane_info[1].display_off);

#ifdef CTW_EMU
    /* emulator build only: every 300 frames the three 2D planes and the sprite table go to the SD card, so the
     * 2D compositor can be checked on the PC without looking at the emulator window */
    if (use_ds && frame_no % 300 == 0) {
        char name[64];
        snprintf(name, sizeof name, PORT_DIR "/dump_%05lu.bin", frame_no);
        FILE *df = fopen(name, "wb");
        if (df) {
            for (int i = 0; i < 3; i++)
                fwrite(plane_rgba[i], 1, DS_W * DS_H * 4, df);
            fwrite((const void *)0x07000000, 1, 0x800, df);
            fwrite((const void *)0x04000000, 1, 0x70, df);
            fwrite((const void *)0x04001000, 1, 0x70, df);
            fclose(df);
        }
        tk = svcGetSystemTick();
    }
#endif
    LAP(t_c2d);
    float slider = osGet3DSliderState();
#ifdef CTW_EMU
    {   /* emulator build: emuslider.txt holds a 3D slider position (0..1) for stereo pictures in the rig */
        static float emu_slider = -2.f;
        if (emu_slider < -1.f) {
            emu_slider = -1.f;
            FILE *sf = fopen(PORT_DIR "/emuslider.txt", "rb");
            if (sf) {
                if (fscanf(sf, "%f", &emu_slider) != 1)
                    emu_slider = 1.f;               /* an empty file (the rig's SWITCHES make them empty): full */
                fclose(sf);
            }
            port_trace(" render: emulator 3D slider %s %.2f\n", emu_slider >= 0 ? "forced to" : "not forced", (double)emu_slider);
        }
        if (emu_slider >= 0)
            slider = emu_slider;
    }
#endif
    int want = slider > 0.f;
    if (want != stereo_on) {
        stereo_on = want;
        gfxSet3D(want);
    }
    /* No C3D_FRAME_SYNCDRAW: that flag adds a wait for the display's VBlank, and together with the runtime's own
     * 59.83 Hz pacing (pal_idle) it halves the frame rate (measured: 30 fps).  FrameBegin still waits until the
     * GPU has finished the previous frame, so buffers can be rewritten. */
    port.rstage = ST_FRAME_BEGIN;
    port.in_render = 1;
    if (!frame_begin_timed()) {
        render_gpu_stuck = 1;
        render_gpu_dump("the previous frame did not finish in 3 s");
        return 0;
    }
    gx_frame_release_prev();                    /* the GPU is done with everything drawn before: gxc may reuse it */
    if (trace) port_trace(" f%lu frame begin ok\n", frame_no);
    if (bug_shot_n && !bug_ready) {   /* test42/44: "Mark a bug" - copy the top screen (both eyes) and the
                                       * 'over' plane; the menu loop writes the files (render_bug_save): console test43,
                                       * the card writes took over 5 s here and render_frame gave the thread up */
        int n = bug_shot_n;
        bug_shot_n = 0;
        if (!bug_buf) {                          /* (the heap is nearly all the DS's memory: linear memory) */
            bug_buf = linearAlloc(2 * 400 * 240 * 3 + 256 * 192 * 4);
            bug_lin = bug_buf != NULL;
        }
        if (!bug_buf)
            bug_buf = malloc(2 * 400 * 240 * 3 + 256 * 192 * 4);
        if (!bug_buf)
            port_trace("bug mark %d: no memory for the pictures (linear free %lu KB)\n", n, linearSpaceFree() >> 10);
        if (bug_buf) {
            bug_eyes = stereo_on ? 2 : 1;
            for (int eye = 0; eye < bug_eyes; eye++) {
                const u8 *fb = present_last(GFX_TOP, eye ? GFX_RIGHT : GFX_LEFT);
                u8 *o = bug_buf + eye * 400 * 240 * 3;
                for (int y = 0; y < 240; y++)
                    for (int x = 0; x < 400; x++, o += 3) {
                        const u8 *px = fb + (x * 240 + 239 - y) * 3;
                        o[0] = px[2]; o[1] = px[1]; o[2] = px[0];
                    }
            }
            memcpy(bug_buf + 2 * 400 * 240 * 3, plane_rgba[1], 256 * 192 * 4);
            port_trace("bug mark %d: pictures taken; wide_now %d, over used %d, has3d %d, over_edges %d, bars %d, "
                       "mask %d %d, stereo %d, scope %d\n", n, wide_now, plane_info[0].over_used,
                       plane_info[0].has3d, over_edges, over_bars.n, over_mask_l, over_mask_r, stereo_on, scope_on);
            bug_ready = n;
        }
    }
#ifdef CTW_EMU
    /* emulator build only: every 30 frames the finished picture of both screens (as it left the GPU) goes to
     * the SD card as shot_NNNNN.ppm (320x480: the 4:3 box of the top screen, then the bottom screen), to be
     * compared with the melonDS reference (game/oracle) */
    /* while the port menu has the game paused the DS frame number stands still: then only a shot after every change
     * of the menu's picture, numbered 90000 + n (trace: which frame it was) */
    int mshot = 0;
    if (port.paused && menu_shot_wait && --menu_shot_wait == 0) {
        mshot = 90000 + (int)++menu_shot_n;
        port_trace("emu: menu shot %d at frame %lu (menu picture %lu)\n", mshot, port.frames, menu_up_ver);
    }
    if (use_ds && (mshot || (!port.paused && (frame_no % 30 == 0 ||
                                              (port.frames >= emu_dense_from && port.frames < emu_dense_to))))) {
        static u8 row[320 * 3];
        char name[64];
        snprintf(name, sizeof name, PORT_DIR "/shot_%05lu.ppm", mshot ? (u32)mshot : port.frames);   /* the DS frame number */
        FILE *df = fopen(name, "wb");
        if (df) {
            /* with the 3D slider up a third picture follows: the top screen for the right eye */
            fprintf(df, "P6\n320 %d\n255\n", stereo_on ? 720 : 480);
            for (int scr = 0; scr < (stereo_on ? 3 : 2); scr++) {
                const u8 *fb = present_last(scr == 1 ? GFX_BOTTOM : GFX_TOP, scr == 2 ? GFX_RIGHT : GFX_LEFT);
                int x0 = scr == 1 ? 0 : 40;
                for (int y = 0; y < 240; y++) {
                    for (int x = 0; x < 320; x++) {
                        const u8 *px = fb + ((x + x0) * 240 + 239 - y) * 3;
                        row[x * 3] = px[2]; row[x * 3 + 1] = px[1]; row[x * 3 + 2] = px[0];
                    }
                    fwrite(row, 1, sizeof row, df);
                }
            }
            fclose(df);
        }
        if (wide_now) {   /* the last picture was wide: also the whole top screen, left eye, shotw_NNNNN.ppm (400x240) */
            static u8 roww[400 * 3];
            snprintf(name, sizeof name, PORT_DIR "/shotw_%05lu.ppm", mshot ? (u32)mshot : port.frames);
            FILE *wf = fopen(name, "wb");
            if (wf) {
                const u8 *fb = present_last(GFX_TOP, GFX_LEFT);
                fprintf(wf, "P6\n400 240\n255\n");
                for (int y = 0; y < 240; y++) {
                    for (int x = 0; x < 400; x++) {
                        const u8 *px = fb + (x * 240 + 239 - y) * 3;
                        roww[x * 3] = px[2]; roww[x * 3 + 1] = px[1]; roww[x * 3 + 2] = px[0];
                    }
                    fwrite(roww, 1, sizeof roww, wf);
                }
                fclose(wf);
            }
        }
        tk = svcGetSystemTick();
    }
#endif
    LAP(t_wait);
    port.rstage = ST_PLANES;
    u64 tr0 = svcGetSystemTick();
    textures_redo();
    u64 tr1 = svcGetSystemTick();
    t_redo += tr1 - tr0;
    if (!use_ds) {                                              /* the test pattern changes every frame */
        upload_plane(plane_rgba[0], &plane_tex[0]);
        upload_plane(plane_rgba[2], &plane_tex[2]);
        stat_uploads += 2;
    } else {
        upload_tiles(0);
        /* the plane above the 3D exists only with 3D, and is drawn only when a layer is on it: until then its
         * texture keeps what it had (the tiles that changed meanwhile stay noted) */
        if (plane_info[0].has3d && plane_info[0].over_used)
            upload_tiles(1);
        upload_tiles(2);
    }
    static u32 menu_fail_ver;                                   /* no memory: tried again with the next menu picture */
    if (use_ds && menu_visible && (!menu_tex_ok || (menu_tex_ok < 0 && menu_version != menu_fail_ver))) {
        /* In linear memory, never VRAM: upload_menu writes it with the CPU, and on the console the CPU cannot
         * write VRAM (console test30: exception in upload_menu at 0x1F3E4500 the moment the menu opened; the
         * emulator maps VRAM for the CPU, so the rig never saw it).  (render thread, as all textures) */
        menu_tex_where = "linear memory";
        menu_tex_ok = C3D_TexInit(&menu_tex, 256, 256, GPU_RGBA4) ? 1 : -1;
        menu_fail_ver = menu_version;
        if (menu_tex_ok > 0) {
            C3D_TexSetFilter(&menu_tex, GPU_NEAREST, GPU_NEAREST);
            C3D_TexSetWrap(&menu_tex, GPU_CLAMP_TO_EDGE, GPU_CLAMP_TO_EDGE);
        }
        port_trace(" render: menu texture %s%s (VRAM free %lu KB, linear free %lu KB)\n", menu_tex_ok > 0 ? "made in " :
                   "NOT available: the menu works blind", menu_tex_ok > 0 ? menu_tex_where : "", vramSpaceFree() >> 10,
                   linearSpaceFree() >> 10);
    }
    int menu_on = use_ds && menu_tex_ok > 0 && menu_visible;
    if (menu_on) {                                              /* a new menu picture: the whole texture (rare) */
        u32 ver;
        const u32 *mp = menu_pixels_lock(&ver);
        if (ver != menu_up_ver) {
            upload_menu(mp);
            menu_up_ver = ver;
            stat_uploads++;
#ifdef CTW_EMU
            menu_shot_wait = 4;                                 /* shown after the picture or two in the display queue */
#endif
        }
        menu_pixels_unlock();
    }
    t_planes += svcGetSystemTick() - tr1;
#ifdef CTW_EMU
    if (use_ds) {                                               /* (kept out of the time statistics) */
        u64 tc0 = svcGetSystemTick();
        upload_check(0);
        if (plane_info[0].has3d && plane_info[0].over_used)
            upload_check(1);
        upload_check(2);
        tk += svcGetSystemTick() - tc0;
    }
#endif
    nquad = 0;
    Quads q;
    q.under = add_quad(1, 1, 1, 1, 0.75f, QUAD_FAR);
    q.over = add_quad(1, 1, 1, 1, 0.75f, QUAD_NEAR);
    q.under_r = q.over_r = ~0u;
    f2d_now = use_ds ? (f2d_file >= 0 ? f2d_file : port_set.filter2d) : 0;
    if (f2d_now < 0 || f2d_now > 2)
        f2d_now = 0;
    if (f2d_now) {                                   /* (the pre-pass quads: only when a filter is on) */
        q.under_r = add_quad_r(QUAD_FAR, 2);
        q.over_r = add_quad_r(QUAD_NEAR, f2d_now == 2 ? 2 : 1);
    }
    q.clear = ~0u;
    u32 cc = use_ds ? hw_snap.clear_color : 0;         /* CLEAR_COLOR: rgb555, alpha in bits 16-20 */
    if ((cc >> 16) & 31) {
        float a = (float)((cc >> 16) & 31) / 31.f;
        float c[3] = {(float)(cc & 31) / 31.f, (float)((cc >> 5) & 31) / 31.f, (float)((cc >> 10) & 31) / 31.f};
        if (fog_now && (cc & 0x8000))                          /* the rear plane's fog flag (fog_frame) */
            for (int k = 0; k < 3; k++)
                c[k] += (fog_rgb[k] - c[k]) * fog_clear;
        q.clear = add_quad(c[0], c[1], c[2], a, 0.75f, QUAD_FAR);
    }
    q.fade = ~0u;
    q.skip3d = 0;
    if (plane_info[0].has3d && plane_info[0].fade3d) {
        float c = plane_info[0].fade3d == 2 ? 1.f : 0.f;
        q.fade = add_quad(c, c, c, (float)plane_info[0].fade3d_y / 16.f, 0.75f, QUAD_FADE);
        q.skip3d = plane_info[0].fade3d_y >= 16;
    }
    q.menu = menu_on ? add_quad(1, 1, 1, 1, 0.75f, QUAD_MENU) : ~0u;
    q.xhair = use_ds && plane_info[0].has3d ? add_xhair() : ~0u;
    q.bars = nquad;
    q.nbars = 0;
    if (plane_info[0].has3d && plane_info[0].over_used)
        for (int k = 0; k < over_bars.n; k++, q.nbars += 2) {   /* the box is -0.8 .. 0.8 of the width */
            /* test40: a little past the screen's edges and a little into the box: no column left uncovered */
            add_rect(over_bars.cl[k], -1.05f, -0.797f, over_bars.y0[k], over_bars.y1[k], QUAD_NEAR);
            add_rect(over_bars.cr[k], 0.797f, 1.05f, over_bars.y0[k], over_bars.y1[k], QUAD_NEAR);
        }
    for (int e = 0; e < 2; e++) {
        const Screen2D *si = &plane_info[e];
        q.bright[e] = ~0u;
        if ((si->bright_mode == 1 || si->bright_mode == 2) && si->bright)
            q.bright[e] = si->bright_mode == 1 ? add_quad(1, 1, 1, (float)si->bright / 16.f, 0.75f, QUAD_NEAR)
                                               : add_quad(0, 0, 0, (float)si->bright / 16.f, 0.75f, QUAD_NEAR);
    }
    r_flush(vquad, sizeof(Vert) * nquad);
    if (trace) port_trace(" f%lu uploads ok (tris %d, states %d)\n", frame_no, n3d, nstates);

    LAP(t_up);
    int a_on_top = use_ds ? (hw_snap.powcnt & 0x8000) != 0 : 1;
    int top_eng = a_on_top ? 0 : 1, bot_eng = 1 - top_eng;
    float eye = stereo_strength(slider);                /* scaled to a shift in draw_3d() */
    st_eye_now = eye;
    stat_eye = (u32)(eye * 100.f + 0.5f);
    wide_now = wide_on && use_ds && top_eng == 0 && plane_info[0].has3d && view_px[0] == 0 && view_px[2] == 255
               && over_edges < 96;
    if (use_ds && top_eng == 0 && plane_info[0].has3d) {
        if (wide_now) stat_wide++; else stat_narrow++;
    }
#ifdef CTW_EMU
    {   /* emulator build: why a picture is (not) wide, on every change */
        static int last = -1;
        int why = !wide_on ? 1 : !use_ds ? 2 : top_eng ? 3 : !plane_info[0].has3d ? 4 : view_px[0] || view_px[2] != 255 ? 5
                  : over_edges >= 96 ? 6 : 0;
        if (why != last) {
            last = why;
            port_trace("WIDE f%lu %s (reason %d: viewport %d %d %d %d, over edges %d)\n", port.frames,
                       wide_now ? "wide" : "box", why, view_px[0], view_px[1], view_px[2], view_px[3], over_edges);
            const u32 *o = (const u32 *)plane_rgba[1];
            port_trace("WIDE bars %d (rows %d-%d, %d-%d), edge columns %d %d\n", over_bars.n, over_bars.y0[0],
                       over_bars.y1[0], over_bars.y0[1], over_bars.y1[1], over_mask_l, over_mask_r);
            port_trace("WIDE over plane, left edge / centre column, rows 5 40 96 150 186: %08lx %08lx %08lx %08lx %08lx / "
                       "%08lx %08lx %08lx %08lx %08lx\n", o[5 * 256], o[40 * 256], o[96 * 256], o[150 * 256], o[186 * 256],
                       o[5 * 256 + 128], o[40 * 256 + 128], o[96 * 256 + 128], o[150 * 256 + 128], o[186 * 256 + 128]);
        }
    }
#endif
    filter2d_frame(&q, top_eng, bot_eng);
    /* the 3D (engine A) is only shown in stereo when engine A is on the top screen */
    port.rstage = ST_DRAW_TOP;
    draw_screen(top_l, top_eng, 0.8f, -eye, &q);
    if (stereo_on) {
        port.rstage = ST_DRAW_TOP_R;
        draw_screen(top_r, top_eng, 0.8f, eye, &q);
    }
    if (render_bottom_gpu) {
        port.rstage = ST_DRAW_BOTTOM;
        draw_screen(bottom, bot_eng, 1.0f, 0.f, &q);
    }
    port.rstage = ST_FRAME_END;
    if (use_ds)
        present_begin(pic_new ? pic_trig : r_trig, render_bottom_gpu ? 3u : 1u);   /* where it goes, when shown */
    pic_new = 0;
    C3D_FrameEnd(0);
    port.in_render = 0;
    drawn.swap = cur_swap; drawn.tris = (u32)n3d; drawn.batches = (u32)nbatch; drawn.states = (u32)nstates;
    drawn.mean_w = mean_w;
    LAP(t_draw);
#undef LAP
    if (trace) port_trace(" f%lu frame end ok\n", frame_no);
    return 1;
}

/* averages since the last call, for the log: where the time of a frame goes */
void render_stats(char *out, u32 size)
{
    u32 n = stat_frames ? stat_frames : 1;
#define MS10(t) ((u32)((t) * 10000ull / SYSCLOCK_ARM11 / n))
    u32 a = MS10(t_c2d), b = MS10(t_wait), c = MS10(t_3d), d = MS10(t_up), e = MS10(t_draw);
    u32 tx = MS10(t_tex), rd = MS10(t_redo), pl = MS10(t_planes);
    u32 ja = MS10(t_job[0]), jb = MS10(t_job[1]);
#undef MS10
    /* test48: hundredths of a ms per picture (a bleed is ~0.03-0.2 ms) */
    u32 bl = (u32)(t_bleed * 100000ull / SYSCLOCK_ARM11 / n), fl = (u32)(t_flush * 100000ull / SYSCLOCK_ARM11 / n);
    u32 tot = a + b + c + d + e;
    snprintf(out, size, "pictures %lu skipped %lu, %lu.%lu ms each: 2d %lu.%lu (A %lu.%lu B %lu.%lu helped %lu rests %lu) wait %lu.%lu 3d %lu.%lu (tex %lu.%lu) up %lu.%lu (redo %lu.%lu planes %lu.%lu, %lu) draw %lu.%lu; decodes %lu (new %lu evict %lu texel %lu pal %lu repeat %lu loading %lu); "
             "tris %d/%d flat %lu lines %lu bad %lu cut %lu/%lu out %lu full %lu batches %d states %d; depth %lu range %lu%% eye %lu%%; wide %lu box %lu; linear free %lu KB; "
             "rehash %lu KB tiles %lu/%lu inflight %lu; fog frames %lu batches %lu; bleed %lu (lazy %lu) %lu.%02lu ms flush %lu %lu.%02lu ms", r_drawn, r_skipped, tot / 10, tot % 10, a / 10, a % 10, ja / 10, ja % 10, jb / 10, jb % 10, stat_helped, stat_rests, b / 10,
             b % 10, c / 10, c % 10, tx / 10, tx % 10, d / 10, d % 10, rd / 10, rd % 10, pl / 10, pl % 10, stat_uploads, e / 10, e % 10, st_decodes, st_cause[TC_NEW],
             st_cause[TC_EVICT], st_cause[TC_TEXEL], st_cause[TC_PAL], st_cause[TC_REPEAT], st_cause[TC_LOADING], n3d, tris_in, stat_flat, stat_lines, st_bad, stat_cut[0], stat_cut[1], stat_cut[2], stat_cut[3], nbatch, nstates,
             (u32)mean_w, (u32)(st_range * 100.f), stat_eye, stat_wide, stat_narrow, (u32)(linearSpaceFree() >> 10), st_rehash >> 10, st_tiles_sent,
             st_tiles_seen[0] + st_tiles_seen[1] + st_tiles_seen[2], st_tex_inflight, fog_frames, fog_batches,
             st_bled, st_lazy, bl / 100, bl % 100, st_flush, fl / 100, fl % 100);
    fog_frames = fog_batches = 0;
    t_bleed = t_flush = 0;
    st_bled = st_lazy = st_flush = 0;
#ifdef CTW_EMU
    port_trace("DIAG f%lu texture checks: %lu KB hashed, decodes %lu; 2D tiles compared %lu %lu %lu, uploaded %lu in %lu uploads; "
               "upload checks %lu wrong %lu\n", port.frames, st_rehash >> 10, st_decodes, st_tiles_seen[0], st_tiles_seen[1],
               st_tiles_seen[2], st_tiles_sent, stat_uploads, st_upcheck, st_upbad);
    st_upcheck = st_upbad = 0;
#endif
    char ib[64];
    ricon_stats(ib, sizeof ib);
    if (ib[0])
        port_trace("f%lu %s\n", port.frames, ib);
    st_rehash = st_tiles_sent = 0;
    stat_wide = stat_narrow = 0;
    st_tiles_seen[0] = st_tiles_seen[1] = st_tiles_seen[2] = 0;
    r_drawn = r_skipped = 0;
    t_c2d = t_wait = t_3d = t_up = t_draw = 0;
    t_tex = t_redo = t_planes = 0;
    st_decodes = 0;
    st_tex_inflight = 0;
    memset(st_cause, 0, sizeof st_cause);
    st_bad = 0;
    t_job[0] = t_job[1] = 0;
    stat_calls = stat_frames = stat_uploads = stat_helped = stat_rests = 0;
}

/* ---- the render thread ------------------------------------------------------------------------------------------
 * Composing and drawing a frame takes 20-30 ms on the console (test9), more than one DS frame (16.7 ms).  Done on
 * the game's thread it slowed the whole game down to 40-50 % speed.  On a New 3DS the picture is made by a second
 * thread on core 2: at every DS frame boundary the game thread takes a snapshot of the small hardware state and
 * wakes the render thread if it is idle; if it is still busy that picture is skipped and the game goes on at its
 * real speed.  Without a second core (old 3DS) everything stays on one thread as before. */
static Thread r_thread;
static LightEvent r_go;
static volatile int r_on, r_busy, r_quit;
static volatile u64 r_since;
static u8 r_exc_stack[0x1000];
/* Pictures in the game's rhythm (console test21): the game makes a new 3D frame every second VBlank.  A picture
 * started at a VBlank without a new 3D frame kept the render thread busy (20-35 ms) at the VBlank that brought
 * the next one, which was then shown a refresh late or not at all.  So:
 *  - at its VBlank the game thread notes the VBlank number (r_trig) and how far the geometry ring is written
 *    (r_mark); the render thread first lets the geometry thread finish those commands (up to 8 ms), then it
 *    knows whether this VBlank brought a new 3D frame;
 *  - while the 3D comes every second VBlank or slower ("paced"), a VBlank without a new 3D frame makes no picture;
 *  - when the render thread was still busy at a VBlank that brought a new 3D frame, the game thread starts that
 *    picture as soon as the render thread is free (render_late, at the end of the game's frame), for the VBlank it
 *    belongs to; present.c shows it at that VBlank + the delay. */
static int r_paced;
static u32 sw_last_trig, sw_gap16 = 16;
/* Which VBlank a 3D frame belongs to: the first VBlank by which the game had written its SWAP_BUFFERS into the
 * geometry ring - as on a DS, where a swap takes effect at the next VBlank.  The game thread notes the ring
 * position at every VBlank (vr_note), the geometry thread notes where each swap was (port_gx_swap_pos).  The picture
 * is then timed by its 3D frame, whichever VBlank happened to start it (a review of the first test22 code found
 * pictures started late or early labelled with the wrong VBlank: holds of 1 and 3 again). */
#define VR 16
static struct { u32 vbl, mark; } vr[VR];
static volatile u32 vr_n;

static void vr_note(u32 vbl)                    /* game thread, every VBlank */
{
    u32 i = vr_n;
    vr[i % VR].vbl = vbl;
    vr[i % VR].mark = port_gx_mark();
    port_barrier();
    vr_n = i + 1;
}

static u32 frame_vblank(u32 sw, u32 fallback)  /* render thread (and render_late on the game thread) */
{
    u32 pos;
    if (!port_gx_swap_pos(sw, &pos))
        return fallback;
    u32 n = vr_n;
    port_barrier();
    if (!n)
        return fallback;
    u32 first = n > VR - 2 ? n - (VR - 2) : 0;  /* two entries of margin: the game thread may be writing */
    for (u32 i = first; i < n; i++)
        if ((s32)(vr[i % VR].mark - pos) >= 0)
            return vr[i % VR].vbl;
    return vr[(n - 1) % VR].vbl + 1;            /* written after the last VBlank: it belongs to the next one */
}
static u32 st_same, st_late_starts;
static u64 t_gxwait;

/* render thread: 1 = make this picture */
static int r_decide(void)
{
    u64 t0 = svcGetSystemTick();
    while (!port_gx_done(r_mark) && svcGetSystemTick() - t0 < SYSCLOCK_ARM11 / 125)
        svcSleepThread(200000);
    t_gxwait += svcGetSystemTick() - t0;
    u32 trig = r_trig;
    if (gx_swap_count() != cur_swap) {
        u32 gap = trig - sw_last_trig;
        sw_last_trig = trig;
        if (gap > 8)
            gap = 8;
        sw_gap16 += ((s32)(gap * 16) - (s32)sw_gap16) / 4;
        r_paced = sw_gap16 >= 24;
        return 1;
    }
    if (trig - sw_last_trig > 4)                    /* the 3D has stopped (menus): every VBlank makes a picture */
        r_paced = 0;
    return !r_paced;
}

static void r_exception(ERRF_ExceptionInfo *e, CpuRegisters *r)
{
    snprintf(r_crash_text, sizeof r_crash_text, "video thread: exception %d at pc %08lX\naddress %08lX lr %08lX, stage %lu",
             (int)e->type, r->pc, e->far, r->lr, port.rstage);
    r_crashed = 1;
    svcExitThread();
}

static u8 h_exc_stack[0x1000];

static void h_exception(ERRF_ExceptionInfo *e, CpuRegisters *r)
{
    snprintf(r_crash_text, sizeof r_crash_text, "2D helper thread: exception %d at pc %08lX\naddress %08lX lr %08lX",
             (int)e->type, r->pc, e->far, r->lr);
    r_crashed = 1;
    svcExitThread();
}

static void h_main(void *arg)
{
    (void)arg;
    threadOnException(h_exception, h_exc_stack + sizeof h_exc_stack, WRITE_DATA_TO_HANDLER_STACK);
    for (;;) {
        LightEvent_Wait(&h_go);
        if (h_quit)
            break;
        job_try(1);                              /* the bottom screen first: the render thread starts with A */
        job_try(0);
    }
}

static void r_main(void *arg)
{
    (void)arg;
    threadOnException(r_exception, r_exc_stack + sizeof r_exc_stack, WRITE_DATA_TO_HANDLER_STACK);
    for (;;) {
        LightEvent_Wait(&r_go);
        if (r_quit)
            break;
        if (!r_decide()) {
            st_same++;
            r_busy = 0;
            port_barrier();
            continue;
        }
        render_do(1);
        r_drawn++;
        r_busy = 0;
        port_barrier();
    }
}

void render_thread_start(void)
{
    s32 prio = 0x30;
    svcGetThreadPriority(&prio, CUR_THREAD_HANDLE);
    LightEvent_Init(&r_go, RESET_ONESHOT);
    r_thread = threadCreate(r_main, NULL, 0x10000, prio, 2, false);
    r_on = r_thread != NULL;
    port_trace("render thread on core 2: %s\n", r_on ? "started" : "not available, drawing on the game thread");
    /* the 2D helper: core 1 belongs to the system, an application gets a share of it only after asking.
     * test48: off unless helper.txt is there (nohelper.txt wins over it).  Review of the test47 stutter: across all
     * console logs the runs with the helper (3dsx: "started") took 0.57-0.91 ms per texture decode, the runs without
     * it (CIA: the time limit call fails, "not available") 0.27-0.43 with the same code, and every render-thread
     * phase that talks to GSP (redo, planes, 3d, draw) was slower - GSP runs on core 1.  The helper saves ~3 ms of
     * 2D per picture and costs more.  The time limit call stays: the log writer runs on core 1 too. */
    LightEvent_Init(&h_go, RESET_ONESHOT);
    Result lim = APT_SetAppCpuTimeLimit(80);
    h_sw = port_switch_off("helper.txt") && !port_switch_off("nohelper.txt");
    h_thread = r_on && h_sw ? threadCreate(h_main, NULL, 0x8000, prio, 1, false) : NULL;
    port_barrier();
    h_on = h_thread != NULL;
    port_barrier();
    port_trace("2D helper thread on core 1: %s (time limit call %08lX)\n",
               h_on ? "started (helper.txt)" : h_sw ? "not available" : "off (test48 default; helper.txt turns it on)",
               (u32)lim);
}

/* test36, the APT hook (game thread, going to the HOME menu or to sleep): wait until the picture in progress is
 * done - no new one can start, only the game thread wakes the render thread - so no GPU command is sent while the
 * app does not hold the GPU.  1 = idle. */
int render_park(u32 ms)
{
    if (!r_on)
        return !port.in_render;
    for (u32 i = 0; i < ms && r_busy && !r_crashed; i++)
        svcSleepThread(1000000LL);
    return !r_busy;
}

/* ... back: the time away does not count for the "no picture for N seconds" checks */
void render_resume(void)
{
    r_since = svcGetSystemTick();
    sw_last_trig = present_vblanks();
}

/* 1 = the renderer is idle and its thread (if any) has ended: the GPU may be shut down */
int render_thread_stop(void)
{
    if (!r_on)
        return !port.in_render;
    for (int i = 0; i < 300 && r_busy && !r_crashed; i++)   /* let the frame in progress finish (3 s at most) */
        svcSleepThread(10000000LL);
    if (r_busy || r_crashed)
        return 0;
    r_quit = 1;
    LightEvent_Signal(&r_go);
    threadJoin(r_thread, 3000000000ULL);
    r_on = 0;
    if (h_on) {
        h_on = 0;
        h_quit = 1;
        LightEvent_Signal(&h_go);
        threadJoin(h_thread, 3000000000ULL);
    }
    return 1;
}

const char *render_failure(void)
{
    return r_crashed ? r_crash_text : "the video chip did not finish a frame\n(details in trace.txt)";
}

int render_frame(void)
{
    if (render_gpu_stuck || r_crashed)
        return 0;
    u32 trig = present_vblanks();
    vr_note(trig);
    if (!r_on) {
        r_trig = trig;
        hw_snapshot();
        ricon_note();
        r_drawn++;
        return render_do(1);
    }
    if (r_busy) {
        if (svcGetSystemTick() - r_since > 5ull * SYSCLOCK_ARM11) {
            snprintf(r_crash_text, sizeof r_crash_text, "video thread stopped responding\n(stage %lu, details in trace.txt)",
                     port.rstage);
            r_crashed = 1;
            return 0;
        }
        r_skipped++;
        r_late_trig = trig;                     /* the latest busy VBlank (see render_late) */
        port_barrier();
        r_late = 1;
        return 1;
    }
    r_late = 0;
    hw_snapshot();
    ricon_note();                                /* the HUD's station icon, as of this snapshot (radioicon.c) */
    r_trig = trig;
    r_mark = port_gx_mark();
    r_since = svcGetSystemTick();
    r_busy = 1;
    port_barrier();                              /* snapshot and flag are visible to core 2 before it wakes */
    port.sub = SUB_RWAKE;
    LightEvent_Signal(&r_go);
    port.sub = SUB_NONE;
    return 1;
}

/* game thread, at the end of its frame: a VBlank that found the render thread busy may have brought a new 3D frame;
 * if the render thread is free now, that picture is started (for its own VBlank) */
void render_late(void)
{
    if (!r_on || !r_late || r_busy || render_gpu_stuck || r_crashed)
        return;
    r_late = 0;
    /* only before the next VBlank: the 2D state is still the one of that VBlank (the 3D frame is timed by its own
     * VBlank anyway, see frame_vblank) */
    u32 sw = gx_swap_count();
    if (!r_paced || present_vblanks() != r_late_trig || sw == cur_swap)
        return;
    if (frame_vblank(sw, ~0u) != r_late_trig)   /* the newest 3D frame is not the busy VBlank's (it is the next one's,
                                                   which its own VBlank will start) */
        return;
    hw_snapshot();
    ricon_note();
    r_trig = r_late_trig;
    r_mark = port_gx_mark();
    r_since = svcGetSystemTick();
    r_busy = 1;
    st_late_starts++;
    port_barrier();
    port.sub = SUB_RWAKE;
    LightEvent_Signal(&r_go);
    port.sub = SUB_NONE;
}

void render_pace_stats(char *out, u32 size)
{
    u32 gw = (u32)(t_gxwait * 10000ull / SYSCLOCK_ARM11);
    int n = snprintf(out, size, "tex stale %lu refused %lu nomem %lu; same 3D %lu, late starts %lu, geometry wait %lu.%lums, "
                     "paced %d; ", st_tex_stale, st_tex_refused, st_tex_nomem, st_same, st_late_starts, gw / 10, gw % 10, r_paced);
    st_same = st_late_starts = 0;
    st_tex_stale = st_tex_refused = st_tex_nomem = 0;
    t_gxwait = 0;
    if (n > 0 && (u32)n < size)
        present_stats(out + n, size - (u32)n);
}

/* Draw a few frames and wait for the last one: 1 = the GPU completed them all. */
int render_selftest(const char *name, int frames, int use_ds)
{
    u32 e0[4] = {gsp_events[0], gsp_events[1], gsp_events[2], gsp_events[3]};
    for (int i = 0; i < frames; i++) {
        if (use_ds)
            hw_snapshot();
        if (!render_do(use_ds)) {
            port_trace("SELFTEST %s: FAILED at frame %d\n", name, i + 1);
            return 0;
        }
    }
    u64 t0 = svcGetSystemTick();
    while (gx_queue && !gxCmdQueueWait(gx_queue, 0)) {
        if (svcGetSystemTick() - t0 > 3ull * SYSCLOCK_ARM11) {
            render_gpu_stuck = 1;
            render_gpu_dump("self-test frame did not finish in 3 s");
            port_trace("SELFTEST %s: FAILED (last frame)\n", name);
            return 0;
        }
        svcSleepThread(300000);
    }
    port_trace("SELFTEST %s: ok (%d frames; events fill0 +%lu fill1 +%lu transfer +%lu cmdlist +%lu)\n", name, frames,
               gsp_events[0] - e0[0], gsp_events[1] - e0[1], gsp_events[2] - e0[2], gsp_events[3] - e0[3]);
    return 1;
}

/* ---- GPU probe at start-up ----------------------------------------------------------------------------------
 * Small frames from the simplest to the full path.  The real PICA200 hangs on some command lists that emulators
 * accept, so the first probe that does not finish names the feature it cannot take.  After a hang the GPU is
 * reset and the remaining probes still run. */
enum {
    P_BOTTOM = 1,        /* also clear / draw the bottom screen target */
    P_PROVEN = 2,        /* quad through the city viewer's shader and vertex format (worked on the console) */
    P_QUAD = 4,          /* quad through the port's shader and vertex format, proven state */
    P_DEPTH_OFF = 8,     /* ... with the depth test disabled */
    P_REPLACE = 16,      /* ... with a REPLACE texture stage */
    P_NOTEX = 32,        /* ... with a colour-only stage, no texture */
    P_UPLOAD = 64,       /* ... rewriting the texture every frame */
    P_STEREO = 128,      /* also the right-eye target */
};

static void probe_draw(int what, float sx)
{
    if (what & P_PROVEN) {
        static const float xy[6][2] = {{-1, 1}, {-1, -1}, {1, 1}, {1, 1}, {-1, -1}, {1, -1}};
        for (int k = 0; k < 6; k++) {
            PVert *v = &pquad[k];
            v->x = xy[k][0] * sx; v->y = xy[k][1]; v->z = 0;
            v->u = (xy[k][0] + 1.f) * 0.5f; v->v = (xy[k][1] + 1.f) * 0.5f;
            v->r = 255; v->g = 200; v->b = 120; v->a = 255;
        }
        r_flush(pquad, sizeof(PVert) * 6);
        C3D_BindProgram(&program2);
        C3D_AttrInfo *attr = C3D_GetAttrInfo();
        AttrInfo_Init(attr);
        AttrInfo_AddLoader(attr, 0, GPU_FLOAT, 3);
        AttrInfo_AddLoader(attr, 1, GPU_FLOAT, 2);
        AttrInfo_AddLoader(attr, 2, GPU_UNSIGNED_BYTE, 4);
        C3D_FVUnifSet(GPU_VERTEX_SHADER, u2_rowX, 1, 0, 0, 0);
        C3D_FVUnifSet(GPU_VERTEX_SHADER, u2_rowY, 0, 1, 0, 0);
        C3D_FVUnifSet(GPU_VERTEX_SHADER, u2_rowW, 0, 0, 0, 1);
        C3D_FVUnifSet(GPU_VERTEX_SHADER, u2_proj, 0, -0.5f, 1, 0);
        C3D_FVUnifSet(GPU_VERTEX_SHADER, u2_water, 0, 0, 0, 0);
        C3D_BufInfo *bi = C3D_GetBufInfo();
        BufInfo_Init(bi);
        BufInfo_Add(bi, pquad, sizeof(PVert), 3, 0x210);
        C3D_TexEnv *env = C3D_GetTexEnv(0);
        C3D_TexEnvInit(env);
        C3D_TexBind(0, &plane_tex[0]);
        C3D_TexEnvSrc(env, C3D_Both, GPU_TEXTURE0, GPU_PRIMARY_COLOR, 0);
        C3D_TexEnvFunc(env, C3D_Both, GPU_MODULATE);
        C3D_DepthTest(true, GPU_GEQUAL, GPU_WRITE_ALL);
        C3D_AlphaTest(true, GPU_GREATER, 0);
        C3D_DrawArrays(GPU_TRIANGLES, 0, 6);
        use_port_pipeline();
    }
    if (what & P_QUAD) {
        draw_quad(0, &plane_tex[0], sx);                    /* proven state */
        if (what & (P_DEPTH_OFF | P_REPLACE | P_NOTEX)) {
            C3D_TexEnv *env = C3D_GetTexEnv(0);
            if (what & P_DEPTH_OFF)
                C3D_DepthTest(false, GPU_ALWAYS, GPU_WRITE_COLOR);
            if (what & P_REPLACE) {
                C3D_TexEnvInit(env);
                C3D_TexEnvSrc(env, C3D_Both, GPU_TEXTURE0, 0, 0);
                C3D_TexEnvFunc(env, C3D_Both, GPU_REPLACE);
            }
            if (what & P_NOTEX) {
                C3D_TexEnvInit(env);
                C3D_TexEnvSrc(env, C3D_Both, GPU_PRIMARY_COLOR, 0, 0);
                C3D_TexEnvFunc(env, C3D_Both, GPU_REPLACE);
            }
            C3D_DrawArrays(GPU_TRIANGLES, 6, 6);
        }
    }
}

static int queue_wait_timed(void)
{
    u64 t0 = svcGetSystemTick();
    while (gx_queue && !gxCmdQueueWait(gx_queue, 0)) {
        if (svcGetSystemTick() - t0 > 3ull * SYSCLOCK_ARM11)
            return 0;
        svcSleepThread(300000);
    }
    return 1;
}

/* 1 = three frames of this kind were completed by the GPU */
static int probe(const char *name, int what)
{
    static u32 tick;
    for (int f = 0; f < 3; f++) {
        if (!frame_begin_timed())
            goto stuck;
        if (what & (P_QUAD | P_PROVEN)) {
            if ((what & P_UPLOAD) || f == 0) {
                for (u32 y = 0; y < DS_H; y++)
                    for (u32 x = 0; x < DS_W; x++)
                        ((u32 *)plane_rgba[0])[y * DS_W + x] =
                            0xFF000000u | (((x + tick) ^ y) & 16 ? 0x00606060u : 0x00303030u);
                tick += 4;
                plane_scribbled(0);
                upload_plane(plane_rgba[0], &plane_tex[0]);
            }
            nquad = 0;
            add_quad(1, 1, 1, 1, 0.75f, QUAD_FAR);
            add_quad(0.4f, 0.8f, 1, 0.5f, 0.75f, QUAD_NEAR);
            r_flush(vquad, sizeof(Vert) * nquad);
        }
        C3D_RenderTargetClear(top_l, C3D_CLEAR_ALL, 0x203040FF, 0);
        C3D_FrameDrawOn(top_l);
        C3D_DepthMap(true, -1.f, 0.f);
        probe_draw(what, 0.8f);
        if (what & P_STEREO) {
            C3D_RenderTargetClear(top_r, C3D_CLEAR_ALL, 0x203040FF, 0);
            C3D_FrameDrawOn(top_r);
            C3D_DepthMap(true, -1.f, 0.f);
            probe_draw(what, 0.8f);
        }
        if (what & P_BOTTOM) {
            C3D_RenderTargetClear(bottom, C3D_CLEAR_ALL, 0x403020FF, 0);
            C3D_FrameDrawOn(bottom);
            C3D_DepthMap(true, -1.f, 0.f);
            probe_draw(what, 1.0f);
        }
        C3D_FrameEnd(0);
    }
    if (!queue_wait_timed())
        goto stuck;
    port_trace("PROBE %-34s ok\n", name);
    return 1;
stuck:
    port_trace("PROBE %-34s FAILED: the GPU did not finish\n", name);
    render_gpu_dump(name);
    return 0;
}

/* Runs the probes in order; 1 = the GPU finished all of them.  The first one that hangs ends the run: there is
 * no way back inside this process (libctru panics when a running queue is cleared, citro3d waits for it forever),
 * the caller shows the result as text and exits. */
int render_gpu_tests(void)
{
    static const struct { const char *name; int what; } list[] = {
        {"1 clear, top", 0},
        {"2 clear, top + bottom", P_BOTTOM},
        {"3 viewer shader quad, top", P_PROVEN},
        {"4 port shader quad, top", P_QUAD},
        {"5 port quad + texture upload", P_QUAD | P_UPLOAD},
        {"6 port quad, top + bottom", P_QUAD | P_UPLOAD | P_BOTTOM},
        {"7 port quad, stereo pair", P_QUAD | P_UPLOAD | P_STEREO},
    };
    for (unsigned i = 0; i < sizeof list / sizeof list[0]; i++)
        if (!probe(list[i].name, list[i].what)) {
            render_gpu_stuck = 1;
            return 0;
        }
    port_trace("PROBES: all passed\n");
    return 1;
}
