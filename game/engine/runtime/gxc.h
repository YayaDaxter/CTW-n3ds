/* gxc: Nintendo DS geometry engine (GX) command interpreter.
 * Input: gx_fifo(word) for GXFIFO writes / display-list words, gx_port(offset, word) for the direct command ports.
 * Output: at SWAP_BUFFERS the triangles of the frame (clip-space vertices, colors, texcoords in 0..1) are frozen and
 * can be fetched with gx_frame().  Independent of the platform (no libctru), floating point only. */
#ifndef GXC_H
#define GXC_H

#include <stdint.h>

/* The DS limit is 2048 polygons / 6144 vertices AFTER its own culling and clipping; here every triangle that is
 * sent is stored (the renderer culls), so the buffer must be larger: with 6144 the ground of a busy street was
 * cut off (seen in the emulator rig after console test9). */
#define GX_MAX_TRIS 12288
#define GX_MAX_STATES 1024

typedef struct GxVert {
    float x, y, z, w;     /* clip space (DS convention: -w <= z <= w; z' = (z - w) / 2 with gx_set_pica_depth) */
    float r, g, b, a;     /* 0..1 */
    float s, t;           /* texture coordinates, already divided by the texture size (1.0 = one repeat) */
} GxVert;

typedef struct GxState {
    uint32_t attr;        /* POLYGON_ATTR */
    uint32_t tex;         /* TEXIMAGE_PARAM */
    uint32_t pltt;        /* PLTT_BASE */
} GxState;

/* flat_of bits */
#define GX_FLAT 1         /* drawn with a projection without perspective (w constant): 2D drawn as 3D */
#define GX_LINE 2         /* port mode: drawn as lines (wireframe, or two identical corners) */

#define GX_NFRAMES 4      /* one being built, one completed, one held by the renderer, one the GPU may still read */
#define GX_ST_KNOTS 4     /* gx_set_stereo_cut */
#define GX_ST_PAR 4

typedef struct GxFrame {
    GxVert verts[GX_MAX_TRIS * 3];  /* first: the port's GPU reads this array directly (16-byte aligned) */
    int ntris;
    int nstates;
    int viewport[4];      /* x1, y1, x2, y2 (DS coordinates, y up) */
    uint32_t clear_color; /* not tracked by the command stream; filled by the host (CLEAR_COLOR register) */
    uint16_t state_of[GX_MAX_TRIS];
    uint8_t flat_of[GX_MAX_TRIS];   /* GX_FLAT | GX_LINE */
    GxState states[GX_MAX_STATES];
    /* port mode: per drawn (non-flat, non-line) triangle its mean 1/w and its area on the screen (stereo depth) */
    int st_n;
    int nbad;                       /* port mode: triangles dropped for non-finite / absurd coordinates */
    float st_u[GX_MAX_TRIS], st_a[GX_MAX_TRIS];
    /* port mode, gx_set_stereo_cut: what was published when this frame began (st_have 0: nothing - the renderer
     * then draws with its own latest values), and what the cut did */
    int st_have;
    float st_par[GX_ST_PAR];        /* the stereo parameters the renderer draws this frame with (its own meaning) */
    int nknots;
    float knots[GX_ST_KNOTS];       /* increasing */
    int ncut;                       /* triangles cut along the knots ... */
    int nadd;                       /* ... and the triangles that added */
    int ncut_full;                  /* triangles left whole: the frame was nearly full */
    int ncut_out;                   /* triangles left whole: surely outside the picture (no cut needed) */
} GxFrame;

/* Port mode (off by default, so the reference checks against tools/gx.py see every triangle): triangles the DS
 * would cull are not stored, wireframe and two-corner triangles are marked GX_LINE, and the stereo depth data is
 * collected - all on the thread that feeds the commands, while the vertices are still in its cache. */
void gx_set_port_mode(int on);

/* The port's GPU (PICA200) wants z' = (z - w) / 2 for its depth (it stores -z'/w, 24 bits) and computes in 24-bit
 * floats (16-bit mantissa).  The game's projection has near 0.1 and far 204.5 (test28 emulator dumps), so
 * z = 1.000977 w - 0.1997: z and w are nearly equal and the depth is in their tiny difference.  Formed in the vertex
 * shader from z and w each rounded to 24 bits, (z - w) lost most of it: replayed on dumped frames of the intro
 * drive, the stored depth was off by the equivalent of up to 0.024 / 0.092 / 0.38 units of w (rms 0.006 / 0.025 /
 * 0.089) at w 10-20 / 20-40 / 40-80 - enough to move the lines where two surfaces meet (wall bases, curb faces) and
 * to widen the noise between overlapping ground tiles; simulated flicker (the winner changing with the roundings)
 * over 9 drive frames: 444 pixels at such crossings and 1725 at coplanar tile seams.  The DS itself compares w
 * (w-buffer, SWAP_BUFFERS parameter 3; melonDS shows clean curbs).  With this on the frames carry z' itself,
 * formed in 32-bit floats from a projection whose z column is already the difference (no cost per vertex):
 * 0.0002 / 0.0004 / 0.0007 units of w after the GPU's 24-bit rounding, simulated flicker 5 pixels at crossings
 * and 881 at coplanar seams - those ties are decided by noise at any precision (see zbias.txt in render.c).  The
 * shader passes z' through.  GxVert.z then holds z' instead of the DS z (render.c only).  Off by default
 * (tools/gx.py reference checks compare z).  Only the depth changes: x, y, w and so the stereo shift (which never
 * touches z) stay as they were. */
void gx_set_pica_depth(int on);

/* Port mode, stereo cuts (test33; console report: with the lock camera near a wall the lit windows and glows came
 * off the wall as the 3D slider went up).  The port's vertex shader shifts every vertex by a function d(w) of its
 * depth that is affine only piecewise (port.v.pica: the pop-out and depth limits, the fade near the camera); the
 * GPU interpolates the shift linearly across a triangle, so a big wall triangle whose depths span a knot of d is
 * bent, while a window decal or a glow quad in front of it gets its own exact shift: they separated by up to 35
 * pixels per eye.  Cut along the lines of equal w through the knots, every piece lies where d is affine and the
 * wall gets exactly the shift of every point on it.
 * The renderer publishes the knots (increasing, at most GX_ST_KNOTS, n = 0: none) with the parameters it will
 * draw the frame with (par: GX_ST_PAR floats, kept for it in GxFrame.st_par); par = NULL: nothing (no cuts, st_have
 * 0).  A frame takes what was published when it began (at the SWAP_BUFFERS before it), so the cuts of a frame and
 * the shader parameters it is drawn with are the same.  Only non-flat, non-line triangles are cut; the pieces are
 * ordinary triangles in place of the parent (same state, same order).  An edge shared by two triangles is cut at
 * the same points, bit for bit (computed from the edge alone, from its nearer end), so no cracks open.  Callable
 * from any thread. */
void gx_set_stereo_cut(const float *par, const float *knots, int n);

/* Host hooks, weak defaults in gxc.c: the frames come from gx_alloc_frame() (malloc), gx_frame_done() is called on
 * the feeding thread when a frame is complete, before it is published (no-op).  gx_alloc_frame() may return NULL:
 * the first 3 frames then come from malloc, a 4th is left out. */
GxFrame *gx_alloc_frame(void);
void gx_frame_done(GxFrame *f);

void gx_init(void);
void gx_fifo(uint32_t word);
void gx_port(uint32_t off, uint32_t word);
void gx_fifo_words(const uint32_t *words, uint32_t count);

/* A renderer that is behind may drop a whole frame: with skip on, the commands still update the state (matrices,
 * material, ...) but no triangles are built and the SWAP_BUFFERS at its end publishes nothing.  Change it only
 * right after a SWAP_BUFFERS (gx_frames_seen() counts them, dropped frames included). */
void gx_set_skip(int on);
uint32_t gx_frames_seen(void);

/* frames: gx_swap_count() increases at every SWAP_BUFFERS; gx_frame() is the last completed frame */
extern uint32_t gx_test_cmds[3];   /* BOX_TEST / POS_TEST / VEC_TEST commands seen */
uint32_t gx_swap_count(void);
const GxFrame *gx_frame(void);
/* for a renderer on another thread: the last completed frame and its swap count; the frame stays untouched until
 * the next gx_frame_hold() call (gx_frame() is only safe on the thread that feeds the commands) */
const GxFrame *gx_frame_hold(uint32_t *swap);
/* the renderer's GPU has finished everything drawn from the frame held before the current one: it may be reused */
void gx_frame_release_prev(void);

#endif
