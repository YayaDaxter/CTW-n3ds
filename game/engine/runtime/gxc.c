/* gxc.c - DS geometry engine command interpreter (port of tools/gx.py)
 *
 * Since console test26 (the geometry thread took 23 ms per 3D frame in the city and fell behind on the bridge)
 * this file is written for the ARM11 / VFP11 of the console: display lists are decoded in one loop, the port mode
 * tests of a triangle run on its vertices before anything is stored, float compares are answered from bit
 * patterns, and arithmetic whose result is known beforehand is left out.  All of it computes exactly what the
 * straightforward version computed: the frames were compared byte for byte with that version's (recorded and
 * generated command streams, fed word by word and in blocks cut anywhere, with dropped frames), with the object
 * file that ships, in the FPU mode of the console's threads and in two others.
 * The console's mode is round to nearest, flush to zero, default NaN: libctru writes FPSCR = 0x03000000 for the
 * main thread and for every thread it creates (initThreadVars, __system_initSyscalls - the only two FPSCR writes
 * in the program; an earlier note here said "round to zero", which was wrong).  The check also runs in round to
 * zero (0x03C00000) and in plain IEEE (0).
 * Two things that check relies on, to keep in mind when changing the float code:
 *  - every float operation happens at run time in the same order as before.  A product the compiler works out
 *    itself is rounded to nearest: the same as on the console, but not the same as in a thread that rounds
 *    another way - so no reasoning of the kind "the console rounds like this, the compiler may fold that" is
 *    needed or wanted here (see f31);
 *  - which of two NaNs an operation returns (their sign) is the compiler's choice of operand order, not ours; in
 *    the console's default-NaN mode every such result is the one default NaN.  Without default NaN (FPSCR 0) the
 *    sign bit of a NaN colour can differ from the straightforward version's - only that, and only in frames
 *    whose matrices or light vectors hold NaNs (a few frames in ten thousand of a test that puts NaNs there). */
#include "gxc.h"
#include <stdlib.h>

typedef uint8_t u8;
typedef int8_t s8;
typedef int16_t s16;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int32_t s32;

/* parameter count per command id (-1: unknown) */
static s8 PARAMS[0x80];
/* the same for the display-list loop: indexed by the whole command byte, 0 for everything unknown */
static u8 NPAR[0x100];

/* the frames live outside G (gx_init clears G); allocated once by the host hook */
static GxFrame *FR[GX_NFRAMES];
static int NFR;                    /* frames there are */
static int port_mode;
static int pica_z;                    /* gx_set_pica_depth */
uint32_t gx_last_swap_param;          /* SWAP_BUFFERS parameter (bit 1: w-buffer), for the port's diagnostics */
/* stereo cuts: what the renderer published (under frame_lock), and the knots of the frame being built, latched
 * when it began.  cut_n is 0 outside port mode and until something is published: emit() then writes every
 * triangle exactly as before. */
static struct { int have, n; float par[GX_ST_PAR], k[GX_ST_KNOTS]; } st_pub;
static int cut_n;                          /* knots of the frame being built */
static int32_t cut_key[GX_ST_KNOTS];       /* the same as wkey() */
static float cut_k[GX_ST_KNOTS];

__attribute__((weak)) GxFrame *gx_alloc_frame(void)
{
    return (GxFrame *)malloc(sizeof(GxFrame));
}

__attribute__((weak)) void gx_frame_done(GxFrame *f)
{
    (void)f;
}

void gx_set_pica_depth(int on)
{
    pica_z = on;
}

void gx_set_port_mode(int on)
{
    port_mode = on;
}

typedef float Mat[16];             /* row-major, row-vector convention: v' = v * M */

/* Bit pattern of a float and back (constants are folded by the compiler).  On the console's VFP11 every float
 * compare is three instructions that wait for the FPU (compare, copy the flags, branch); here the same decision
 * is taken from the bit pattern with integer compares.  Each such place says why the answer is the same, NaNs
 * and the two zeros included - the output must stay identical bit for bit. */
static inline u32 fbits(float f)
{
    union { float f; u32 u; } x;
    x.f = f;
    return x.u;
}

static inline float ffrom(u32 u)
{
    union { float f; u32 u; } x;
    x.u = u;
    return x.f;
}

/* One of the last 4 vertices of the primitive: the finished vertex, and what the port mode tests need of it,
 * worked out once per vertex instead of once per triangle that uses it. */
typedef struct RVert {
    union { GxVert v; u32 w[10]; } u;
    u32 fl;                        /* VF_* */
    u32 st_ok;                     /* iw, px, py are valid */
    float iw, px, py;              /* stereo depth: 1 / w and the position on the screen clamped to -1..1 */
    u32 pad;
} RVert;
#define VF_BAD 1                   /* a coordinate is not finite or beyond +-1e7 */
#define VF_WLOW 2                  /* w <= 1e-6: at or behind the eye (such triangles are never culled) */
#define VF_NOST 4                  /* w outside 1e-3..1e6: no stereo depth from this triangle */

/* G.ok: derived values that are up to date */
#define OK_CLIP 1                  /* clip, clip_flat (cleared by every matrix command) */
#define OK_VEC 2                   /* vec_sane (cleared by every matrix command) */
#define OK_TEX 4                   /* tex_q (cleared by every matrix command) */
#define OK_LIT 8                   /* l_* (cleared by the material / light commands) */
#define OK_STATE 16                /* last_state is the index of the current state (cleared when that changes) */
#define OK_COL 32                  /* colf */

/* What every command touches comes first, the big rarely used tables last: on the ARM11 a field within 4 KB of
 * the start costs one instruction to reach, and the hot fields share few cache lines. */
static struct {
    /* packed FIFO decoder */
    u8 cmds[4];
    int ncmds, cmd_pos;
    int ncur;

    int mode;
    u32 ok;                        /* OK_* */
    int skip;                      /* this frame is being dropped: commands keep the state, no triangles */
    int vtx_type;                  /* -1: outside BEGIN..END */
    int draw_type;                 /* vtx_type, or -1 while skip: what a vertex has to look at (set_draw) */
    int vcount;
    int build;                     /* index of the frame being built */
    int last_state;
    int clip_flat;                 /* the clip matrix has no perspective: w does not depend on the vertex */
    u32 poly_attr, tex_param, pltt_base;
    u32 xtex;                      /* PSP cars: the port's atlas the textures come from (0x2C), 0 = the DS VRAM */
    float vtx[3];
    float colf[3];                 /* the vertex colour 0..1: the DS colour 0..31 times 1/31 (valid while OK_COL) */
    float color[3];                /* 0..31, as COLOR / DIF_AMB set it; lighting writes colf directly */
    float alpha_f;                 /* polygon alpha 0..1 */
    float texcoord[2];
    float rawtex[2];          /* the last TEXCOORD (texels), the base of transform modes 2 and 3 */
    float inv_tw, inv_th;          /* 1 / texture size */
    float tex_q[2];                /* (tex[8] + tex[12]) / 16 and (tex[9] + tex[13]) / 16, valid while OK_TEX */
    /* derived values, kept so that a vertex costs one matrix product and no division */
    Mat clip;                      /* pos x proj, valid while OK_CLIP */
    RVert vl[4];                   /* last vertices of the strip/list */

    Mat proj, pos, vec, tex;
    float dif[3], amb[3], spe[3], emi[3];
    int shine_table;
    float light_dir[4][3];
    float light_col[4][3];
    /* lighting, prepared once per material / light change (OK_LIT) */
    float l_dif[4][3], l_amb[4][3], l_spe[4][3], l_half[4][3];
    int l_spec[4];                 /* 0: no specular term, 2: computed, 1: computed only if !vec_sane (see light) */
    int vec_sane;                  /* no element of the vector matrix's 3x3 part is beyond +-256 (OK_VEC) */
    u32 frames_seen;               /* SWAP_BUFFERS commands, dropped frames included */
    int viewport[4];

    u32 ready_at[GX_NFRAMES];      /* swap count when each frame was last published (the oldest free one is reused) */
    int ready;                     /* index of the last completed frame (-1 none) */
    int held;                      /* index of the frame handed out by gx_frame_hold() (-1 none) */
    int held_prev;                 /* the frame held before it: the GPU may still read it until the renderer calls
                                    * gx_frame_release_prev() (-1 none) */
    u32 swaps;
    int sp;

    u32 cur[32];
    Mat proj_stack;
    Mat pos_stack[32], vec_stack[32];
    /* direct port buffers */
    u32 port_buf[0x80][32];
    u8 port_n[0x80];
} G;

uint32_t gx_test_cmds[3];        /* BOX_TEST / POS_TEST / VEC_TEST commands seen (not implemented) */

static int sx(u32 v, int bits)
{
    v &= (1u << bits) - 1;
    return (v & (1u << (bits - 1))) ? (int)v - (1 << bits) : (int)v;
}

/* the same for the fields of the vertex commands: the low / high half of a word, a 10-bit field at 'shift'
 * (two shifts; >> of a negative int is an arithmetic shift with these compilers) */
#define SX16L(v) ((int)(s16)(v))
#define SX16H(v) ((int)(s16)((v) >> 16))
#define SX10(v, shift) ((int)((s32)((u32)(v) << (22 - (shift))) >> 22))

static void ident(Mat m)
{
    for (int i = 0; i < 16; i++)
        m[i] = (i % 5 == 0) ? 1.f : 0.f;
}

static void copym(Mat d, const Mat s)
{
    for (int i = 0; i < 16; i++)
        d[i] = s[i];
}

static void mul(Mat out, const Mat a, const Mat b)      /* out = a @ b */
{
    Mat t;
    for (int i = 0; i < 4; i++)
        for (int j = 0; j < 4; j++)
            t[i * 4 + j] = a[i * 4 + 0] * b[0 * 4 + j] + a[i * 4 + 1] * b[1 * 4 + j] +
                           a[i * 4 + 2] * b[2 * 4 + j] + a[i * 4 + 3] * b[3 * 4 + j];
    copym(out, t);
}

static void bgr555(u32 c, float out[3])
{
    out[0] = (float)(c & 31);
    out[1] = (float)((c >> 5) & 31);
    out[2] = (float)((c >> 10) & 31);
}

/* after every change of vtx_type or skip */
static inline void set_draw(void)
{
    G.draw_type = G.skip ? -1 : G.vtx_type;
}

void gx_init(void)
{
    static const struct { int c, n; } P[] = {
        {0x00, 0}, {0x10, 1}, {0x11, 0}, {0x12, 1}, {0x13, 1}, {0x14, 1}, {0x15, 0}, {0x16, 16}, {0x17, 12},
        {0x18, 16}, {0x19, 12}, {0x1A, 9}, {0x1B, 3}, {0x1C, 3}, {0x20, 1}, {0x21, 1}, {0x22, 1}, {0x23, 2},
        {0x24, 1}, {0x25, 1}, {0x26, 1}, {0x27, 1}, {0x28, 1}, {0x29, 1}, {0x2A, 1}, {0x2B, 1}, {0x30, 1},
        {0x31, 1}, {0x32, 1}, {0x33, 1}, {0x34, 32}, {0x40, 1}, {0x41, 0}, {0x50, 1}, {0x60, 1}, {0x70, 3},
        {0x71, 2}, {0x72, 1},
        {0x2C, 1}};   /* the port's private command (PSP cars, hdcars.c): not a DS command, see exec_inl */
    char *p = (char *)&G;
    for (unsigned i = 0; i < sizeof G; i++)
        p[i] = 0;
    for (int i = 0; i < 0x80; i++)
        PARAMS[i] = -1;
    for (int i = 0; i < 0x100; i++)
        NPAR[i] = 0;
    for (unsigned i = 0; i < sizeof P / sizeof P[0]; i++) {
        PARAMS[P[i].c] = (s8)P[i].n;
        NPAR[P[i].c] = (u8)P[i].n;
    }
    ident(G.proj); ident(G.pos); ident(G.vec); ident(G.tex); ident(G.proj_stack);
    for (int i = 0; i < 32; i++) {
        ident(G.pos_stack[i]);
        ident(G.vec_stack[i]);
    }
    G.color[0] = G.color[1] = G.color[2] = 31.f;
    G.inv_tw = G.inv_th = 1.f / 8.f;
    G.dif[0] = G.dif[1] = G.dif[2] = 31.f;
    G.vtx_type = -1;
    set_draw();
    G.viewport[2] = 255;
    G.viewport[3] = 191;
    G.ready = -1;
    G.held = -1;
    G.held_prev = -1;
    G.last_state = -1;
    cut_n = 0;                            /* the first frame is not cut (nothing latched for it) */
    /* the host may give fewer frames than GX_NFRAMES (out of memory): 3 are the minimum */
    for (int i = 0; i < GX_NFRAMES; i++) {
        if (!FR[i] && (i < 3 || NFR == i))
            FR[i] = gx_alloc_frame();
        if (!FR[i] && i < 3)
            FR[i] = (GxFrame *)malloc(sizeof(GxFrame));
        if (FR[i]) {
            FR[i]->ntris = FR[i]->nstates = FR[i]->st_n = FR[i]->nbad = 0;
            FR[i]->st_have = FR[i]->nknots = FR[i]->ncut = FR[i]->nadd = FR[i]->ncut_full = FR[i]->ncut_out = 0;
            if (NFR == i)
                NFR = i + 1;
        }
    }
}

/* ---- polygon output ------------------------------------------------------------------------------------- */
/* Every (POLYGON_ATTR, TEXIMAGE_PARAM, PLTT_BASE) of a frame is stored once: a hash table finds it again however
 * long ago it was used (a frame that alternates between many states used to run into GX_MAX_STATES). */
static u16 state_hash[4096];                 /* state index + 1, 0 = empty; cleared at SWAP_BUFFERS */

static int state_index(GxFrame *f)
{
    /* nothing of the state changed since the last triangle of this frame: the same index (what the search below
     * would return too, also when the table is full) */
    if (G.ok & OK_STATE)
        return G.last_state;
    G.ok |= OK_STATE;
    GxState *s = f->states;
    int n = f->nstates;
    /* PSP cars: the atlas id above PLTT_BASE's 13 bits (render.c xmem), so GxState needs no field of its own */
    u32 a = G.poly_attr, t = G.tex_param, p = G.pltt_base | (G.xtex << 16);
    if (G.last_state >= 0 && s[G.last_state].attr == a && s[G.last_state].tex == t && s[G.last_state].pltt == p)
        return G.last_state;
    u32 h = ((a * 2654435761u) ^ (t * 2246822519u) ^ (p * 3266489917u)) >> 20;
    for (;;) {
        int i = (int)state_hash[h] - 1;
        if (i < 0)
            break;
        if (s[i].attr == a && s[i].tex == t && s[i].pltt == p)
            return G.last_state = i;
        h = (h + 1) & 4095;
    }
    if (n >= GX_MAX_STATES)
        return G.last_state = n - 1;
    s[n].attr = a;
    s[n].tex = t;
    s[n].pltt = p;
    f->nstates = n + 1;
    state_hash[h] = (u16)(n + 1);
    return G.last_state = n;
}

/* The port mode tests below run on vertices that passed the "corrupt" test: every coordinate is finite and
 * smaller than 1e7 in magnitude.  So there are no NaNs, and no sum or product of them overflows (the largest is a
 * product of two differences of products, below 4e28): the float compares of the first version of this code can
 * be answered from bit patterns.  For such values  a <= b  is the signed integer compare of the patterns when b
 * is positive, and  x == 0  is "all bits but the sign are 0". */

/* the DS face culling (POLYGON_ATTR bit 6 = draw back faces, bit 7 = draw front faces; counter-clockwise on the
 * screen is the front).  Triangles that reach behind the eye (VF_WLOW, tested by the caller) are kept: the GPU
 * clips them.  1 = not drawn. */
static inline int culled(const RVert *a, const RVert *b, const RVert *c, u32 attr)
{
    float w0 = a->u.v.w, w1 = b->u.v.w, w2 = c->u.v.w;
    /* the sign of the screen-space area, multiplied through by w0 * w0 * w1 * w2 (positive): no divisions */
    float ax = b->u.v.x * w0 - a->u.v.x * w1, ay = b->u.v.y * w0 - a->u.v.y * w1;
    float bx = c->u.v.x * w0 - a->u.v.x * w2, by = c->u.v.y * w0 - a->u.v.y * w2;
    u32 area = fbits(ax * by - bx * ay);
    if ((area << 1) == 0)                                   /* area == 0 */
        return 1;
    return (s32)area > 0 ? !(attr & 0x80) : !(attr & 0x40);
}

/* a == b as floats, for finite values: the same bits, or both zero (+0 == -0) */
#define FEQ(p, q) ((p) == (q) || (((p) | (q)) << 1) == 0)
static inline int same_pos(const RVert *a, const RVert *b)
{
    return FEQ(a->u.w[0], b->u.w[0]) && FEQ(a->u.w[1], b->u.w[1]) && FEQ(a->u.w[2], b->u.w[2]) &&
           FEQ(a->u.w[3], b->u.w[3]);
}

/* v < -1 ? -1 : v > 1 ? 1 : v  (a NaN stays) */
static inline float clamp1(float v)
{
    u32 b = fbits(v);
    if ((b & 0x7FFFFFFFu) - 0x3F800001u <= 0x7F800000u - 0x3F800001u)       /* 1 < |v| <= infinity */
        b = (b & 0x80000000u) | 0x3F800000u;
    return ffrom(b);
}

/* stereo depth, the part that belongs to a vertex: 1 / w and where it is on the screen.  A vertex of a strip or a
 * quad is used by up to three triangles; the division (the slowest thing the VFP11 does) is done once. */
static __attribute__((noinline)) void stereo_vertex(RVert *r)
{
    float i = 1.f / r->u.v.w;
    r->iw = i;
    r->px = clamp1(r->u.v.x * i);
    r->py = clamp1(r->u.v.y * i);
    r->st_ok = 1;
}

/* ---- stereo cuts (gx_set_stereo_cut, port mode only): see gxc.h --------------------------------------------- */

/* the bit pattern of a float as an integer with the same order (finite values: -0 just below +0) */
static inline s32 wkey(u32 b)
{
    return (s32)(b ^ ((u32)((s32)b >> 31) >> 1));
}

/* the frame now being built takes what is published (caller holds frame_lock) */
static void stereo_latch(GxFrame *f)
{
    int n = port_mode && st_pub.have ? st_pub.n : 0;
    f->st_have = port_mode ? st_pub.have : 0;
    for (int i = 0; i < GX_ST_PAR; i++)
        f->st_par[i] = st_pub.par[i];
    f->nknots = n;
    for (int i = 0; i < n; i++) {
        f->knots[i] = cut_k[i] = st_pub.k[i];
        cut_key[i] = wkey(fbits(st_pub.k[i]));
    }
    f->ncut = f->nadd = f->ncut_full = f->ncut_out = 0;
    cut_n = n;
}

/* A triangle whose depths span a knot: written as the pieces between the knots (see gxc.h).  0: not cut, the
 * caller writes it whole.  The pieces of each slab between two knots are a convex polygon of the triangle's
 * corners in the slab and the points where its edges cross the slab's knots, in the triangle's own order; each is
 * written as a fan.  An edge's crossing points are computed from the edge alone, from its end with the smaller w
 * (on a tie no knot lies between the ends), so the triangle on the other side of the edge gets the same points,
 * bit for bit.  Clip space is linear in eye space and the GPU interpolates every attribute with the perspective:
 * the plain linear mix of all ten floats is exact for every piece. */
static __attribute__((noinline)) int stereo_cut(GxFrame *f, int nt, const RVert *a, const RVert *b, const RVert *c,
                                                s32 ka, s32 kb, s32 kc)
{
    int n = cut_n;
    s32 mn = ka < kb ? ka : kb, mx = ka < kb ? kb : ka;
    mn = kc < mn ? kc : mn;
    mx = kc > mx ? kc : mx;
    int j0 = 0;
    while (j0 < n && cut_key[j0] <= mn)
        j0++;
    if (j0 == n || cut_key[j0] >= mx)                       /* no knot strictly inside */
        return 0;
    /* surely outside the picture: all corners beyond the same edge of the view volume (left and right with room
     * for the wide screen and the stereo shift: |x| > 2 w).  Such a triangle needs no cut; the GPU drops it.
     * The x tests need w > 0 at every corner: the shift is not linear in w, and with a corner behind the eye
     * (review: x = -19.99, w = -10 next to x = 20.01, w = 10) the interpolated shift can pull a sliver near
     * w = 0+ back inside the screen edge; y has no shift, its test holds for any w. */
    const GxVert *va = &a->u.v, *vb = &b->u.v, *vc = &c->u.v;
    int wpos = va->w > 0.f && vb->w > 0.f && vc->w > 0.f;
    if ((va->y > va->w && vb->y > vb->w && vc->y > vc->w) || (va->y < -va->w && vb->y < -vb->w && vc->y < -vc->w) ||
        (wpos && va->x > 2.f * va->w && vb->x > 2.f * vb->w && vc->x > 2.f * vc->w) ||
        (wpos && va->x < -2.f * va->w && vb->x < -2.f * vb->w && vc->x < -2.f * vc->w)) {
        f->ncut_out++;
        return 0;
    }
    /* the polygon: corners and crossing points in the triangle's order, each with the slabs it belongs to (slab s
     * lies between knot s - 1 and knot s) */
    GxVert xv[3 * GX_ST_KNOTS];
    const GxVert *pv[3 + 3 * GX_ST_KNOTS];
    u8 slo[3 + 3 * GX_ST_KNOTS], shi[3 + 3 * GX_ST_KNOTS];
    int np = 0, nx = 0;
    const RVert *cr[3] = {a, b, c};
    s32 ck[3] = {ka, kb, kc};
    for (int e = 0; e < 3; e++) {
        s32 kp = ck[e], kq = ck[e == 2 ? 0 : e + 1];
        int lt = 0, le = 0;                                 /* knots below the corner / not above it */
        for (int j = 0; j < n; j++) {
            lt += cut_key[j] < kp;
            le += cut_key[j] <= kp;
        }
        pv[np] = &cr[e]->u.v;
        slo[np] = (u8)lt;
        shi[np] = (u8)le;
        np++;
        if (kp == kq)
            continue;
        const RVert *lo = kp < kq ? cr[e] : cr[e == 2 ? 0 : e + 1], *hi = kp < kq ? cr[e == 2 ? 0 : e + 1] : cr[e];
        s32 klo = kp < kq ? kp : kq, khi = kp < kq ? kq : kp;
        int first = nx;
        for (int j = 0; j < n; j++) {
            if (cut_key[j] <= klo || cut_key[j] >= khi)
                continue;
            const float *pl = &lo->u.v.x, *ph = &hi->u.v.x;
            float t = (cut_k[j] - pl[3]) / (ph[3] - pl[3]);
            float *o = &xv[nx].x;
            for (int i = 0; i < 10; i++)
                o[i] = pl[i] + t * (ph[i] - pl[i]);
            slo[np + nx - first] = (u8)j;                   /* (placed below, in the order of the edge) */
            shi[np + nx - first] = (u8)(j + 1);
            nx++;
        }
        int m = nx - first;
        if (kp < kq) {
            for (int i = 0; i < m; i++)
                pv[np + i] = &xv[first + i];
        } else {                                            /* the edge runs from the far end: knots downwards */
            for (int i = 0; i < m / 2; i++) {
                u8 t0 = slo[np + i], t1 = shi[np + i];
                slo[np + i] = slo[np + m - 1 - i]; shi[np + i] = shi[np + m - 1 - i];
                slo[np + m - 1 - i] = t0; shi[np + m - 1 - i] = t1;
            }
            for (int i = 0; i < m; i++)
                pv[np + i] = &xv[first + m - 1 - i];
        }
        np += m;
    }
    /* the pieces, slab by slab, in place of the parent; if the frame runs full on the way, the parent instead */
    int limit = GX_MAX_TRIS - 64, t = nt;
    if (t + 2 * (3 + 3 * GX_ST_KNOTS) > limit) {
        f->ncut_full++;
        return 0;
    }
    int si = state_index(f);
    int smin = 255, smax = 0;
    for (int i = 0; i < np; i++) {
        smin = slo[i] < smin ? slo[i] : smin;
        smax = shi[i] > smax ? shi[i] : smax;
    }
    for (int s = smin; s <= smax; s++) {
        const GxVert *q[3 + 3 * GX_ST_KNOTS];
        int nq = 0;
        for (int i = 0; i < np; i++)
            if (slo[i] <= s && s <= shi[i])
                q[nq++] = pv[i];
        for (int i = 1; i + 1 < nq; i++) {
            GxVert *v = &f->verts[t * 3];
            v[0] = *q[0];
            v[1] = *q[i];
            v[2] = *q[i + 1];
            f->flat_of[t] = 0;
            f->state_of[t] = (u16)si;
            t++;
        }
    }
    f->ntris = t;
    f->ncut++;
    f->nadd += t - nt - 1;
    return 1;
}

static void emit(RVert *a, RVert *b, RVert *c)
{
    GxFrame *f = FR[G.build];
    int nt = f->ntris;
    if (nt >= GX_MAX_TRIS)
        return;
    u8 cls = (u8)(G.clip_flat ? GX_FLAT : 0);
    if (port_mode) {
        u32 fl = a->fl | b->fl | c->fl;
        /* corrupt geometry (non-finite or far beyond the DS's 20.12 fixed-point range) never goes to the GPU:
         * a wrong matrix state produced w around 1e10 and worse before the console GPU froze (test25) */
        if (fl & VF_BAD) {
            f->nbad++;
            return;
        }
        u32 attr = G.poly_attr;
        if (((attr >> 16) & 31) == 0) {                     /* alpha 0 = wireframe: the DS draws the edges */
            if (!(fl & VF_WLOW) && culled(a, b, c, attr))
                return;
            cls |= GX_LINE;
        } else {
            int e01 = same_pos(a, b), e12 = same_pos(b, c);
            if (e01 || e12 || same_pos(c, a)) {             /* two identical corners: a line (bullet tracers) */
                if (e01 && e12)
                    return;                                 /* a point */
                cls |= GX_LINE;
            } else if (!(fl & VF_WLOW) && culled(a, b, c, attr)) {
                return;
            } else if (!(cls & GX_FLAT) && !(fl & VF_NOST)) {
                /* stereo depth of the scene: mean 1 / w and the area on the screen */
                if (!a->st_ok)
                    stereo_vertex(a);
                if (!b->st_ok)
                    stereo_vertex(b);
                if (!c->st_ok)
                    stereo_vertex(c);
                float x0 = a->px, y0 = a->py;
                float ar = (b->px - x0) * (c->py - y0) - (c->px - x0) * (b->py - y0);
                u32 ab = fbits(ar) & 0x7FFFFFFFu;           /* |ar|: finite, the corners are within -1..1 */
                if (ab >= fbits(1e-6f)) {
                    int k = f->st_n;
                    f->st_u[k] = (a->iw + b->iw + c->iw) * (1.f / 3.f);
                    f->st_a[k] = ffrom(ab);
                    f->st_n = k + 1;
                }
            }
        }
    }
    /* Only now, and only if the triangle is drawn, is it written to the frame, and the frame is never read back:
     * its memory is not in this core's cache (1.4 MB per frame, four frames), a store there leaves through the
     * write buffer but a load would fetch each line from memory first.  The first version stored every triangle
     * and ran the tests above on the stored copy. */
    if (cut_n && !cls) {                                    /* stereo cuts (port mode): see stereo_cut */
        s32 ka = wkey(a->u.w[3]), kb = wkey(b->u.w[3]), kc = wkey(c->u.w[3]);
        s32 mn = ka < kb ? ka : kb, mx = ka < kb ? kb : ka;
        mn = kc < mn ? kc : mn;
        mx = kc > mx ? kc : mx;
        if (mx > cut_key[0] && mn < cut_key[cut_n - 1] && stereo_cut(f, nt, a, b, c, ka, kb, kc))
            return;
    }
    GxVert *v = &f->verts[nt * 3];
    v[0] = a->u.v;
    v[1] = b->u.v;
    v[2] = c->u.v;
    int si = state_index(f);
    f->flat_of[nt] = cls;
    f->state_of[nt] = (u16)si;
    f->ntris = nt + 1;
}

/* Port mode (test34): a translucent quad thinner than one DS pixel - the rain (cParticleEmitterRain::Render
 * 0x020D7DBC: untextured quads 0.017 x 3 world units, alpha 15).  The DS draws at least one pixel per scan line,
 * so each drop is a continuous 1-px dark streak; the PICA's pixel-centre rule left faint dashes or nothing (the
 * user, console test33: "far fewer drops than the original").  Such a quad is drawn as one line along its middle
 * instead: two identical corners -> GX_LINE -> render.c's line quad, one DS pixel wide, with colour, alpha, fog. */
static inline float px2(const RVert *p, const RVert *q)          /* squared distance on the DS screen, pixels */
{
    float dx = (p->u.v.x / p->u.v.w - q->u.v.x / q->u.v.w) * 128.f;
    float dy = (p->u.v.y / p->u.v.w - q->u.v.y / q->u.v.w) * 96.f;
    return dx * dx + dy * dy;
}

static void mid_vert(RVert *o, const RVert *p, const RVert *q)   /* the edge's midpoint (clip space is linear) */
{
    for (int i = 0; i < 10; i++)
        ((float *)o->u.w)[i] = 0.5f * (((const float *)p->u.w)[i] + ((const float *)q->u.w)[i]);
    o->fl = p->fl | q->fl;
    o->st_ok = 0;
}

#define RAIN_R 0.72f                       /* the rain's colour (test35): light, slightly blue water */
#define RAIN_G 0.80f
#define RAIN_B 0.90f
#define RAIN_A 0.60f
static void emit(RVert *a, RVert *b, RVert *c);
static __attribute__((noinline)) int quad_sliver(RVert *a, RVert *b, RVert *c, RVert *d)
{
    u32 al = (G.poly_attr >> 16) & 31;
    if (al == 0 || al == 31 || G.clip_flat || ((a->fl | b->fl | c->fl | d->fl) & (VF_BAD | VF_WLOW)))
        return 0;                                    /* only translucent, all corners in front of the eye */
    float ab = px2(a, b), dc = px2(d, c), ad = px2(a, d), bc = px2(b, c);
    float s1 = ab > dc ? ab : dc, s2 = ad > bc ? ad : bc;
    RVert m1, m2;
    if (s1 <= s2) {                                  /* a-b and d-c are the short sides */
        if (s1 >= 1.f)
            return 0;
        mid_vert(&m1, a, b);
        mid_vert(&m2, d, c);
    } else {
        if (s2 >= 1.f)
            return 0;
        mid_vert(&m1, a, d);
        mid_vert(&m2, b, c);
    }
    /* the rain itself (POLYGON_ATTR 0x030F80C0: alpha 15, id 3, fog; untextured, colour 0x0421 - almost black,
     * which the DS's fog lightens only in the distance): light water colour instead (the user after test34) */
    if ((G.poly_attr & 0x3F1F00FFu) == 0x030F00C0u && !((G.tex_param >> 26) & 7) &&
        m1.u.v.r < 0.1f && m1.u.v.g < 0.1f && m1.u.v.b < 0.1f) {
        for (RVert *m = &m1; m; m = m == &m1 ? &m2 : NULL) {
            m->u.v.r = RAIN_R;
            m->u.v.g = RAIN_G;
            m->u.v.b = RAIN_B;
            m->u.v.a = RAIN_A;
        }
    }
    emit(&m1, &m1, &m2);                             /* e01 -> GX_LINE: one line m1 -> m2 */
    return 1;
}

/* before the first vertex after a matrix or colour command */
static __attribute__((noinline)) void vertex_prepare(void)
{
    if (!(G.ok & OK_CLIP)) {
        if (pica_z) {
            /* z of the vertices as the PICA needs it, (z - w) / 2, from a projection whose z column is already
             * the difference: see gx_set_pica_depth */
            Mat pz;
            copym(pz, G.proj);
            for (int k = 0; k < 4; k++)
                pz[k * 4 + 2] = (G.proj[k * 4 + 2] - G.proj[k * 4 + 3]) * 0.5f;
            mul(G.clip, G.pos, pz);
        } else {
            mul(G.clip, G.pos, G.proj);
        }
        G.clip_flat = G.clip[3] == 0.f && G.clip[7] == 0.f && G.clip[11] == 0.f;
    }
    if (!(G.ok & OK_COL)) {
        const float k31 = 1.f / 31.f;
        G.colf[0] = G.color[0] * k31; G.colf[1] = G.color[1] * k31; G.colf[2] = G.color[2] * k31;
    }
    G.ok |= OK_CLIP | OK_COL;
}

static inline __attribute__((always_inline)) void set_vertex(float x, float y, float z)
{
    G.vtx[0] = x; G.vtx[1] = y; G.vtx[2] = z;
    if ((G.tex_param >> 30) == 3) {
        /* texture coordinates from the vertex (DS transform mode 3, used for effects drawn from the position):
         * S = TEXCOORD + (vertex x texture matrix) / 16, the product counting 1/16 texel.  Not done until test23:
         * such polygons all sampled one texel (black rain streaks and hit particles on the console). */
        G.texcoord[0] = G.rawtex[0] + (x * G.tex[0] + y * G.tex[4] + z * G.tex[8]) / 16.f;
        G.texcoord[1] = G.rawtex[1] + (x * G.tex[1] + y * G.tex[5] + z * G.tex[9]) / 16.f;
    }
    int type = G.draw_type;
    if (type < 0)                             /* outside BEGIN..END, or the frame is being dropped */
        return;
    /* The vertex pipeline is the hot spot of the whole port (it was 14-18 ms per DS frame in the city): the
     * position and projection matrices are multiplied once per matrix change, not per vertex, the colour is
     * scaled when it changes, and nothing is divided here. */
    if ((G.ok & (OK_CLIP | OK_COL)) != (OK_CLIP | OK_COL))
        vertex_prepare();
    const float *m = G.clip;
    /* the last 4 vertices live in a ring: V(3) is this one, V(0) the oldest */
    int n = G.vcount;
    int slot = n & 3;
    RVert *r = &G.vl[slot];
    float vx = x * m[0] + y * m[4] + z * m[8] + m[12];
    float vy = x * m[1] + y * m[5] + z * m[9] + m[13];
    float vz = x * m[2] + y * m[6] + z * m[10] + m[14];
    float vw = x * m[3] + y * m[7] + z * m[11] + m[15];
    r->u.v.x = vx; r->u.v.y = vy; r->u.v.z = vz; r->u.v.w = vw;
    r->u.v.r = G.colf[0]; r->u.v.g = G.colf[1]; r->u.v.b = G.colf[2];
    r->u.v.a = G.alpha_f;
    r->u.v.s = G.texcoord[0] * G.inv_tw;
    r->u.v.t = G.texcoord[1] * G.inv_th;
    /* What the port mode needs to know of the vertex (emit), from the bit patterns:
     * VF_BAD   !(c > -1e7 && c < 1e7) for a coordinate c: |c| >= 1e7 or a NaN - for positive patterns the integer
     *          order is the float order, and infinities and NaNs lie above every number;
     * VF_WLOW  w <= 1e-6 (w is finite when VF_BAD is not set, and only then are the other flags looked at):
     *          negative patterns are negative integers;
     * VF_NOST  !(w >= 1e-3 && w <= 1e6): the pattern is outside the range of the two (negative w: far above). */
    u32 bx = fbits(vx) & 0x7FFFFFFFu, by = fbits(vy) & 0x7FFFFFFFu, bz = fbits(vz) & 0x7FFFFFFFu, bw = fbits(vw);
    u32 fl = 0;
    if (bx >= fbits(1e7f) || by >= fbits(1e7f) || bz >= fbits(1e7f) || (bw & 0x7FFFFFFFu) >= fbits(1e7f))
        fl = VF_BAD;
    if ((s32)bw <= (s32)fbits(1e-6f))
        fl |= VF_WLOW;
    if (bw - fbits(1e-3f) > fbits(1e6f) - fbits(1e-3f))
        fl |= VF_NOST;
    r->fl = fl;
    r->st_ok = 0;
#define V(k) (&G.vl[(slot + 1 + (k)) & 3])
    G.vcount = ++n;
    switch (type) {
    case 0:
        if (n % 3 == 0)
            emit(V(1), V(2), V(3));
        break;
    case 1:
        if (n % 4 == 0) {
            if (port_mode && quad_sliver(V(0), V(1), V(2), V(3)))
                break;
            emit(V(0), V(1), V(2));
            emit(V(0), V(2), V(3));
        }
        break;
    case 2:
        if (n >= 3) {
            if (n % 2 == 1) emit(V(1), V(2), V(3));
            else            emit(V(2), V(1), V(3));
        }
        break;
    default:
        if (n >= 4 && n % 2 == 0) {
            emit(V(0), V(1), V(3));
            emit(V(0), V(3), V(2));
        }
        break;
    }
#undef V
}

/* ---- lighting ------------------------------------------------------------------------------------------- */
static void light_prepare(void)
{
    const float k31 = 1.f / 31.f;
    for (int i = 0; i < 4; i++) {
        const float *ld = G.light_dir[i];
        for (int k = 0; k < 3; k++) {
            float lc = G.light_col[i][k] * k31;
            G.l_dif[i][k] = G.dif[k] * lc;
            G.l_amb[i][k] = G.amb[k] * lc;
            G.l_spe[i][k] = G.spe[k] * lc;
        }
        float h[3] = {ld[0], ld[1], ld[2] - 1.f};
        float hn = h[0] * h[0] + h[1] * h[1] + h[2] * h[2];
        G.l_spec[i] = hn > 0.f && !G.shine_table ? 2 : 0;
        if (G.l_spec[i]) {
            hn = 1.f / __builtin_sqrtf(hn);
            for (int k = 0; k < 3; k++)
                G.l_half[i][k] = h[k] * hn;
            /* A specular colour of exactly +0 (the game's materials have no specular colour) and a half vector
             * with ordinary components: the specular term adds +0 * (finite) = +0 to sums that are never -0, i.e.
             * nothing - as long as the normal is ordinary too (vec_sane, see light).  Then it is not computed. */
            if ((fbits(G.l_spe[i][0]) | fbits(G.l_spe[i][1]) | fbits(G.l_spe[i][2])) == 0 &&
                (fbits(G.l_half[i][0]) & 0x7FFFFFFFu) <= fbits(1.5f) &&
                (fbits(G.l_half[i][1]) & 0x7FFFFFFFu) <= fbits(1.5f) &&
                (fbits(G.l_half[i][2]) & 0x7FFFFFFFu) <= fbits(1.5f))
                G.l_spec[i] = 1;
        }
    }
    G.ok |= OK_LIT;
}

/* the 3x3 part of the vector matrix has only ordinary elements (|m| <= 256, so not infinite and not a NaN):
 * every transformed normal then has components of at most 3 * 256 (the raw normal's are below 1) */
static void vec_check(void)
{
    int sane = 1;
    for (int i = 0; i < 3; i++)
        for (int j = 0; j < 3; j++)
            if ((fbits(G.vec[i * 4 + j]) & 0x7FFFFFFFu) > fbits(256.f))
                sane = 0;
    G.vec_sane = sane;
    G.ok |= OK_VEC;
}

/* 31, but not known to the compiler: the clamped colour is multiplied by 1/31 afterwards, and that product is to
 * be computed at run time, as it was when the clamped colour was stored and scaled per vertex.  A compiler that
 * sees 31 * (1/31) works it out itself, rounded to nearest.  On the console that is the same number (its threads
 * round to nearest, see the top of the file); in a thread that rounds to zero it is not - the equivalence check
 * found that when it ran in that mode.  The volatile costs one load for a colour that is clamped and keeps the
 * engine identical to the straightforward version whatever the rounding mode. */
static volatile float f31 = 31.f;

/* r < 0 ? 0 : (r > 31 ? 31 : r), from the bit pattern (one integer compare for a colour that is in range) */
static inline float clamp31(float r)
{
    u32 b = fbits(r);
    if (b <= fbits(31.f))                       /* +0 .. 31 */
        return r;
    if (b <= 0x7F800000u)                       /* above 31, up to +infinity */
        return f31;
    if (b - 0x80000001u <= 0xFF800000u - 0x80000001u)   /* negative, down to -infinity */
        return 0.f;
    return r;                                   /* -0 or a NaN: neither compare of the expression above holds */
}

/* The colour of a lit vertex from its normal n (already in the raw 1/512 units): lights of POLYGON_ATTR bits 0-3.
 * Every sum and product is the one the first version of this code computed, in the same order; what is left out
 * is arithmetic whose result is known beforehand:
 *  - the colours are products of numbers 0..31, so l_dif, l_amb, l_spe are finite and not negative, and the running
 *    sums r0..r2 start at the emission (>= +0) and only grow: they are +0, positive, +infinity or a NaN, never -0;
 *  - a light that does not reach the face (diff < 0, clamped to 0) or grazes it (diff = +-0) adds
 *    l_dif * (+-0) + l_amb, which is l_amb bit for bit (+-0 + l_amb = l_amb for l_amb >= +0 in round to nearest,
 *    the console's mode, and in round to zero; only rounding toward minus infinity would make -0 of -0 + +0);
 *  - with l_spec = 1 and an ordinary vector matrix the specular term is +0 * sp^8 with |sp| <= 3 * 1.5 * 768,
 *    sp^8 < 3e28 finite: +0, and r + (+0) = r for the values r can have. */
static void light(float n0, float n1, float n2)
{
    if (!(G.ok & OK_LIT))
        light_prepare();
    if (!(G.ok & OK_VEC))
        vec_check();
    const float *vm = G.vec;
    float n[3] = {n0 * vm[0] + n1 * vm[4] + n2 * vm[8], n0 * vm[1] + n1 * vm[5] + n2 * vm[9],
                  n0 * vm[2] + n1 * vm[6] + n2 * vm[10]};
    float r0 = G.emi[0], r1 = G.emi[1], r2 = G.emi[2];
    u32 on = G.poly_attr;
    int full_spec = G.vec_sane ? 2 : 1;        /* the l_spec value from which the specular term is computed */
    for (int i = 0; i < 4; i++) {
        if (!((on >> i) & 1))
            continue;
        const float *ld = G.light_dir[i];
        float diff = -(ld[0] * n[0] + ld[1] * n[1] + ld[2] * n[2]);
        u32 db = fbits(diff);
        if ((s32)db <= 0 && db <= 0xFF800000u) {            /* diff < 0 or diff = +-0 (and not a NaN) */
            r0 += G.l_amb[i][0];
            r1 += G.l_amb[i][1];
            r2 += G.l_amb[i][2];
        } else {
            r0 += G.l_dif[i][0] * diff + G.l_amb[i][0];
            r1 += G.l_dif[i][1] * diff + G.l_amb[i][1];
            r2 += G.l_dif[i][2] * diff + G.l_amb[i][2];
        }
        if (G.l_spec[i] >= full_spec) {
            const float *h = G.l_half[i];
            float sp = -(h[0] * n[0] + h[1] * n[1] + h[2] * n[2]);
            if (sp > 0.f) {
                sp *= sp; sp *= sp; sp *= sp;         /* ^8 */
                r0 += G.l_spe[i][0] * sp;
                r1 += G.l_spe[i][1] * sp;
                r2 += G.l_spe[i][2] * sp;
            }
        }
    }
    const float k31 = 1.f / 31.f;
    G.colf[0] = clamp31(r0) * k31;
    G.colf[1] = clamp31(r1) * k31;
    G.colf[2] = clamp31(r2) * k31;
    G.ok |= OK_COL;
}

static void vec3_times_vecmat(const float n[3], float out[3])
{
    for (int j = 0; j < 3; j++)
        out[j] = n[0] * G.vec[0 * 4 + j] + n[1] * G.vec[1 * 4 + j] + n[2] * G.vec[2 * 4 + j];
}

/* ---- matrix commands ------------------------------------------------------------------------------------ */
static void mat_from(const u32 *p, int kind, Mat m)
{
    ident(m);
    float v[16];
    int n = kind;
    for (int i = 0; i < n; i++)
        v[i] = (float)(s32)p[i] / 4096.f;
    if (kind == 16) {
        for (int i = 0; i < 16; i++)
            m[i] = v[i];
    } else if (kind == 12) {
        for (int r = 0; r < 4; r++)
            for (int c = 0; c < 3; c++)
                m[r * 4 + c] = v[r * 3 + c];
    } else {
        for (int r = 0; r < 3; r++)
            for (int c = 0; c < 3; c++)
                m[r * 4 + c] = v[r * 3 + c];
    }
}

static void set_cur(const Mat m)
{
    switch (G.mode) {
    case 0: copym(G.proj, m); break;
    case 1: copym(G.pos, m); break;
    case 2: copym(G.pos, m); copym(G.vec, m); break;
    default: copym(G.tex, m); break;
    }
}

static void mul_cur(const Mat m)
{
    switch (G.mode) {
    case 0: mul(G.proj, m, G.proj); break;
    case 1: mul(G.pos, m, G.pos); break;
    case 2: mul(G.pos, m, G.pos); mul(G.vec, m, G.vec); break;
    default: mul(G.tex, m, G.tex); break;
    }
}

/* a few instructions long; the two sides are on different cores (or there is only one thread) */
static volatile char frame_lk;
static void frame_lock(void)
{
    while (__atomic_test_and_set(&frame_lk, __ATOMIC_ACQUIRE))
        ;
}
static void frame_unlock(void)
{
    __atomic_clear(&frame_lk, __ATOMIC_RELEASE);
}

void gx_set_stereo_cut(const float *par, const float *knots, int n)
{
    if (n < 0 || !par)
        n = 0;
    if (n > GX_ST_KNOTS)
        n = GX_ST_KNOTS;
    int ok = 1;
    for (int i = 0; i < n; i++)                /* finite and increasing, or no cuts at all */
        if (!(knots[i] > -1e7f && knots[i] < 1e7f) || (i && !(knots[i] > knots[i - 1])))
            ok = 0;
    frame_lock();
    st_pub.have = par != 0;
    for (int i = 0; i < GX_ST_PAR; i++)
        st_pub.par[i] = par ? par[i] : 0.f;
    st_pub.n = ok ? n : 0;
    for (int i = 0; i < st_pub.n; i++)
        st_pub.k[i] = knots[i];
    frame_unlock();
}

static void swap_buffers(void)
{
    G.frames_seen++;
    if (G.skip) {                           /* a dropped frame: nothing is published */
        /* the skip flag changes between ring entries, so part of this frame may have been collected: start the
         * build frame afresh, or those triangles would show up in the next frame */
        FR[G.build]->ntris = FR[G.build]->nstates = FR[G.build]->st_n = FR[G.build]->nbad = 0;
        frame_lock();
        stereo_latch(FR[G.build]);
        frame_unlock();
        for (unsigned i = 0; i < sizeof state_hash / sizeof state_hash[0]; i++)
            state_hash[i] = 0;
        G.last_state = -1;
        G.ok &= ~(u32)OK_STATE;
        G.vcount = 0;
        G.vtx_type = -1;
        set_draw();
        G.sp = 0;
        return;
    }
    GxFrame *f = FR[G.build];
    for (int i = 0; i < 4; i++)
        f->viewport[i] = G.viewport[i];
    gx_frame_done(f);
    /* the renderer may run on another core: it keeps the frame it took (held) until it takes the next one.
     * The frame's data must have left this core's write buffer before the index says "ready" (see port.h). */
#if defined(__arm__)
    __asm__ volatile("mcr p15, 0, %0, c7, c10, 4" :: "r"(0) : "memory");
#endif
    frame_lock();
    G.ready = G.build;
    G.ready_at[G.ready] = ++G.swaps;
    /* the next frame goes into a free frame: not the one ready, not the one held, and not the one held before it
     * while the GPU may still be drawing from it (the port draws straight from the frame; test25 picked the frame
     * published longest ago, which after a skipped frame could be exactly that one).  With only 3 frames
     * (memory short) there is no fourth: then the previously held one is taken (emulator). */
    int pick = -1;
    for (int i = 0; i < NFR; i++)
        if (i != G.ready && i != G.held && i != G.held_prev && (pick < 0 || G.ready_at[i] < G.ready_at[pick]))
            pick = i;
    if (pick < 0)
        pick = G.held_prev;
    G.build = pick;
    stereo_latch(FR[G.build]);
    frame_unlock();
    FR[G.build]->ntris = 0;
    FR[G.build]->nstates = 0;
    FR[G.build]->st_n = 0;
    FR[G.build]->nbad = 0;
    for (unsigned i = 0; i < sizeof state_hash / sizeof state_hash[0]; i++)
        state_hash[i] = 0;
    G.vcount = 0;
    G.vtx_type = -1;
    set_draw();
    G.sp = 0;
    G.last_state = -1;
    G.ok &= ~(u32)OK_STATE;
}

/* One command.  Inlined into the display-list loop (gx_fifo_words), where nearly all commands come from; the
 * other paths share one copy (exec). */
static inline __attribute__((always_inline)) void exec_inl(u32 c, const u32 *p)
{
    Mat m;
    float x, y, z;
    switch (c) {
    /* a matrix command: the clip matrix and what else is derived from the matrices is stale (all of 0x10..0x1C) */
#define MATRIX_CMD G.ok &= ~(u32)(OK_CLIP | OK_VEC | OK_TEX)
    case 0x10: MATRIX_CMD; G.mode = p[0] & 3; break;
    case 0x11:
        MATRIX_CMD;
        if (G.mode == 0) copym(G.proj_stack, G.proj);
        else if (G.mode < 3) {
            copym(G.pos_stack[G.sp & 31], G.pos);
            copym(G.vec_stack[G.sp & 31], G.vec);
            G.sp = (G.sp + 1) & 63;
        }
        break;
    case 0x12: {
        MATRIX_CMD;
        int n = sx(p[0], 6);
        if (G.mode == 0) copym(G.proj, G.proj_stack);
        else if (G.mode < 3) {
            G.sp = (G.sp - n) & 63;
            copym(G.pos, G.pos_stack[G.sp & 31]);
            copym(G.vec, G.vec_stack[G.sp & 31]);
        }
        break;
    }
    case 0x13:
        MATRIX_CMD;
        if (G.mode == 0) copym(G.proj_stack, G.proj);
        else if (G.mode < 3) {
            copym(G.pos_stack[p[0] & 31], G.pos);
            copym(G.vec_stack[p[0] & 31], G.vec);
        }
        break;
    case 0x14:
        MATRIX_CMD;
        if (G.mode == 0) copym(G.proj, G.proj_stack);
        else if (G.mode < 3) {
            copym(G.pos, G.pos_stack[p[0] & 31]);
            copym(G.vec, G.vec_stack[p[0] & 31]);
        }
        break;
    case 0x15: MATRIX_CMD; ident(m); set_cur(m); break;
    case 0x16: MATRIX_CMD; mat_from(p, 16, m); set_cur(m); break;
    case 0x17: MATRIX_CMD; mat_from(p, 12, m); set_cur(m); break;
    case 0x18: MATRIX_CMD; mat_from(p, 16, m); mul_cur(m); break;
    case 0x19: MATRIX_CMD; mat_from(p, 12, m); mul_cur(m); break;
    case 0x1A: MATRIX_CMD; mat_from(p, 9, m); mul_cur(m); break;
    case 0x1B:                                              /* MTX_SCALE: never touches the vector matrix */
        MATRIX_CMD;
        ident(m);
        m[0] = (float)(s32)p[0] / 4096.f;
        m[5] = (float)(s32)p[1] / 4096.f;
        m[10] = (float)(s32)p[2] / 4096.f;
        if (G.mode == 0) mul(G.proj, m, G.proj);
        else if (G.mode < 3) mul(G.pos, m, G.pos);
        else mul(G.tex, m, G.tex);
        break;
    case 0x1C:
        MATRIX_CMD;
        ident(m);
        m[12] = (float)(s32)p[0] / 4096.f;
        m[13] = (float)(s32)p[1] / 4096.f;
        m[14] = (float)(s32)p[2] / 4096.f;
        mul_cur(m);
        break;
#undef MATRIX_CMD
    case 0x20: bgr555(p[0], G.color); G.ok &= ~(u32)OK_COL; break;
    case 0x21: {
        if (G.skip)
            break;
        float n0 = SX10(p[0], 0) / 512.f, n1 = SX10(p[0], 10) / 512.f, n2 = SX10(p[0], 20) / 512.f;
        if ((G.tex_param >> 30) == 2) {                 /* mode 2: from the (untransformed) normal, as mode 3 */
            G.texcoord[0] = G.rawtex[0] + (n0 * G.tex[0] + n1 * G.tex[4] + n2 * G.tex[8]) / 16.f;
            G.texcoord[1] = G.rawtex[1] + (n0 * G.tex[1] + n1 * G.tex[5] + n2 * G.tex[9]) / 16.f;
        }
        if (G.poly_attr & 0xF)
            light(n0, n1, n2);
        break;
    }
    case 0x22: {
        float s = SX16L(p[0]) / 16.f, t = SX16H(p[0]) / 16.f;
        G.rawtex[0] = s; G.rawtex[1] = t;
        if ((G.tex_param >> 30) == 1) {
            /* DS: S' = S*m0 + T*m4 + (m8 + m12) / 16 in texels (the translation row counts 1/16 texel).
             * Without the 1/16 the scrolling water of the harbour moved 16 times too fast (console test10).
             * The last term only changes with the texture matrix: kept in tex_q. */
            if (!(G.ok & OK_TEX)) {
                G.tex_q[0] = (G.tex[8] + G.tex[12]) / 16.f;
                G.tex_q[1] = (G.tex[9] + G.tex[13]) / 16.f;
                G.ok |= OK_TEX;
            }
            float ns = s * G.tex[0] + t * G.tex[4] + G.tex_q[0];
            float nt = s * G.tex[1] + t * G.tex[5] + G.tex_q[1];
            s = ns; t = nt;
        }
        G.texcoord[0] = s; G.texcoord[1] = t;
        break;
    }
    case 0x23: x = SX16L(p[0]) / 4096.f; y = SX16H(p[0]) / 4096.f; z = SX16L(p[1]) / 4096.f; goto vertex;
    case 0x24: x = SX10(p[0], 0) / 64.f; y = SX10(p[0], 10) / 64.f; z = SX10(p[0], 20) / 64.f; goto vertex;
    case 0x25: x = SX16L(p[0]) / 4096.f; y = SX16H(p[0]) / 4096.f; z = G.vtx[2]; goto vertex;
    case 0x26: x = SX16L(p[0]) / 4096.f; y = G.vtx[1]; z = SX16H(p[0]) / 4096.f; goto vertex;
    case 0x27: x = G.vtx[0]; y = SX16L(p[0]) / 4096.f; z = SX16H(p[0]) / 4096.f; goto vertex;
    case 0x28:
        x = G.vtx[0] + SX10(p[0], 0) / 4096.f;
        y = G.vtx[1] + SX10(p[0], 10) / 4096.f;
        z = G.vtx[2] + SX10(p[0], 20) / 4096.f;
    vertex:
        set_vertex(x, y, z);
        break;
    case 0x29:
        G.poly_attr = p[0];
        G.alpha_f = (float)((p[0] >> 16) & 31) * (1.f / 31.f);
        G.ok &= ~(u32)OK_STATE;
        break;
    case 0x2A:
        G.tex_param = p[0];
        G.inv_tw = 1.f / (float)(8 << ((p[0] >> 20) & 7));
        G.inv_th = 1.f / (float)(8 << ((p[0] >> 23) & 7));
        G.xtex = 0;                                         /* every DS list's texture comes from the VRAM again */
        G.ok &= ~(u32)OK_STATE;
        break;
    /* PSP cars (hdcars.c): command id 0x2C does not exist on the DS (the hardware ignores it); the port's replacement
     * lists use it right after their TEXIMAGE_PARAM to say "the texture is atlas p[0] of hdcars.bin, not VRAM".
     * The game's own lists never carry it, and the next 0x2A ends it. */
    case 0x2C: G.xtex = p[0] & 0xFF; G.ok &= ~(u32)OK_STATE; break;
    case 0x2B: G.pltt_base = p[0] & 0x1FFF; G.ok &= ~(u32)OK_STATE; break;
    case 0x30:
        G.ok &= ~(u32)OK_LIT;                               /* material / light changed */
        bgr555(p[0], G.dif);
        bgr555(p[0] >> 16, G.amb);
        if (p[0] & 0x8000) {
            for (int k = 0; k < 3; k++)
                G.color[k] = G.dif[k];
            G.ok &= ~(u32)OK_COL;
        }
        break;
    case 0x31:
        G.ok &= ~(u32)OK_LIT;
        bgr555(p[0], G.spe);
        bgr555(p[0] >> 16, G.emi);
        G.shine_table = (p[0] >> 15) & 1;
        break;
    case 0x32: {
        G.ok &= ~(u32)OK_LIT;
        int i = p[0] >> 30;
        float n[3] = {sx(p[0], 10) / 512.f, sx(p[0] >> 10, 10) / 512.f, sx(p[0] >> 20, 10) / 512.f};
        vec3_times_vecmat(n, G.light_dir[i]);
        break;
    }
    case 0x33: G.ok &= ~(u32)OK_LIT; bgr555(p[0], G.light_col[p[0] >> 30]); break;
    case 0x40: G.vtx_type = p[0] & 3; G.vcount = 0; set_draw(); break;
    case 0x41: G.vtx_type = -1; G.vcount = 0; set_draw(); break;
    case 0x50: gx_last_swap_param = p[0]; swap_buffers(); break;
    case 0x70: case 0x71: case 0x72: gx_test_cmds[c - 0x70]++; break;
    case 0x60:
        G.viewport[0] = p[0] & 255;
        G.viewport[1] = (p[0] >> 8) & 255;
        G.viewport[2] = (p[0] >> 16) & 255;
        G.viewport[3] = (p[0] >> 24) & 255;
        break;
    default: break;
    }
}

static __attribute__((noinline)) void exec(int c, const u32 *p)
{
    exec_inl((u32)c, p);
}

/* ---- command stream decoding ---------------------------------------------------------------------------- */
static void advance(void)
{
    while (G.cmd_pos < G.ncmds) {
        int c = G.cmds[G.cmd_pos];
        /* command ids above 0x7F do not exist (PARAMS has 0x80 entries): ignored like other unknown ones.  A
         * stream of stale words once got here on the console and the lookup past the table wrecked the decoder. */
        int n = c > 0x7F || PARAMS[c] < 0 ? 0 : PARAMS[c];
        if (n == 0) {
            G.cmd_pos++;
            exec(c, 0);
            continue;
        }
        G.ncur = 0;
        return;
    }
}

static void param_word(u32 w)
{
    int c = G.cmds[G.cmd_pos] & 0x7F;
    if (G.ncur < 32)                      /* never past cur[]: whatever arrives, the decoder's own state survives */
        G.cur[G.ncur] = w;
    G.ncur++;
    if (G.ncur >= PARAMS[c]) {
        G.cmd_pos++;
        G.ncur = 0;
        exec(c, G.cur);
        advance();
    }
}

/* A block of FIFO words (a display list sent by DMA, or what the port's ring holds of one).  The words of a
 * display list are: a word of up to 4 command ids, then the parameters of those commands in order.  Feeding them
 * to gx_fifo one by one cost about 45 instructions per word in the decoder alone; here a command whose
 * parameters are all inside the block is executed straight from the block.  The block may begin or end anywhere,
 * also inside a command's parameters (the ring cuts where it likes): the rest of a command that began in an
 * earlier call goes through the word-by-word decoder, and a command that does not end in this block is handed
 * over to it - in the state gx_fifo would have left. */
void gx_fifo_words(const u32 *w, u32 n)
{
    const u32 *end = w + n;
    /* commands that began in an earlier call (param_word goes on to the next id of the same word) */
    while (G.cmd_pos < G.ncmds) {
        if (w == end)
            return;
        param_word(*w++);
    }
    /* from here on the word-by-word decoder is idle, and stays so unless the block ends inside a command */
    while (w != end) {
        u32 h = *w++;
        /* the ids from the low byte up; once the rest is 0 the remaining ones are the trailing NOPs */
        while (h) {
            u32 c = h & 0xFF;
            u32 np = NPAR[c];                 /* 0 for ids that do not exist: executed, and ignored there */
            if ((u32)(end - w) < np) {
                /* gx_fifo's state at this point, with the ids already done left out (nothing looks back at
                 * them): the open ids, the first one's parameters so far */
                G.ncmds = 0;
                for (; h; h >>= 8)
                    G.cmds[G.ncmds++] = (u8)h;
                while (G.ncmds < 4)
                    G.cmds[G.ncmds] = 0, G.ncmds++;
                while (G.cmds[G.ncmds - 1] == 0)
                    G.ncmds--;
                G.cmd_pos = 0;
                G.ncur = 0;
                while (w != end)
                    G.cur[G.ncur++] = *w++;
                return;
            }
            h >>= 8;
            exec_inl(c, w);
            w += np;
        }
    }
}

void gx_set_skip(int on)
{
    G.skip = on;
    set_draw();
}

uint32_t gx_frames_seen(void)
{
    return G.frames_seen;
}

void gx_fifo(u32 w)
{
    if (G.cmd_pos < G.ncmds) {            /* a command is waiting for parameters */
        param_word(w);
        return;
    }
    G.ncmds = 4;
    G.cmd_pos = 0;
    for (int i = 0; i < 4; i++)
        G.cmds[i] = (u8)(w >> (8 * i));
    while (G.ncmds > 0 && G.cmds[G.ncmds - 1] == 0)    /* trailing zero commands are NOPs */
        G.ncmds--;
    advance();
}

void gx_port(u32 off, u32 w)
{
    int c = (off >> 2) & 0x7F;
    if (PARAMS[c] < 0)
        return;
    int n = PARAMS[c];
    if (n == 0) {
        exec(c, 0);
        return;
    }
    G.port_buf[c][G.port_n[c]++] = w;
    if (G.port_n[c] >= n) {
        G.port_n[c] = 0;
        exec(c, G.port_buf[c]);
    }
}

uint32_t gx_swap_count(void)
{
    return G.swaps;
}

const GxFrame *gx_frame_hold(uint32_t *swap)
{
    frame_lock();
    if (G.ready != G.held) {
        if (G.held >= 0)
            G.held_prev = G.held;
        G.held = G.ready;
    }
    *swap = G.swaps;
    frame_unlock();
    return G.held < 0 ? 0 : FR[G.held];
}

void gx_frame_release_prev(void)
{
    frame_lock();
    G.held_prev = -1;
    frame_unlock();
}

const GxFrame *gx_frame(void)
{
    return G.ready < 0 ? 0 : FR[G.ready];
}
