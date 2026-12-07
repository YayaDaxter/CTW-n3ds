/* hdcars.c - PSP car models in place of the DS ones (phase "PSP cars", docs/PSP_VISUALS.md).
 *
 * The PSP version's cars are the same cars with 3-5 times the triangles; their texture detail (PSP texture 31) uses
 * the DS vehicle palette layout.  tools/hdcars/make_pack.py (builder/ctwbuild/hdcars.py) turns them into DS display
 * lists for the DS models' bones and writes hdcars.bin from the user's ROM and PSP ISO - private, on the user's SD
 * card or in the user's own full .cia, never in a public build.
 *
 * How a DS car is drawn (verified by disassembly): cVehicleModelInstance's AddToRenderList 0x02099FA8 appends three
 * lists to the render DMA chain (cDmaChain::Append 0x0200C5A4): the instance's own list (bone matrices, then
 * PLTT_BASE = the car's colour and POLYGON_ATTR = alpha / lights, cModelInstance::pExtraParams 0x0200D0B8), the
 * MODEL's list (inst+0x1C = model data + 0x18: TEXIMAGE_PARAM, MTX_RESTORE, BEGIN/END, NORMAL, TEXCOORD, VTX only)
 * and the shadow.  cRenderer::DispatchDisplayList 0x01FFA13C sends each list by DMA1 into the GXFIFO in chunks of
 * at most 118 words; they reach rt.c dma_run -> pal_gx_fifo_block -> hdcars_block here, on the game thread.
 * A chunk that starts a model's list is recognised by the 20 bytes of the model header before it (bytes 4..23;
 * word 0, the 'HSMN' magic, is overwritten by cModel::ChangeHeader 0x0200D3D8) and replaced by the PSP list; the
 * later chunks of that list are dropped.  The match is by content at every DMA, never by a stored pointer, and the
 * game's memory is never written.  The PSP list keeps the instance's matrices, colour and attributes (it carries
 * no 0x29 / 0x2B) and takes its texels from the atlas (private command 0x2C, gxc.c; render.c xmem).
 * Cost (docs/PSP_VISUALS.md): ~3.4k more words (~1.6 ms on the geometry thread) and ~340 more triangles per car, so
 * at most hd_cap cars of a 3D frame are replaced (8; sdmc:/3ds/ctw/hdcap.txt holds another number), the rest stay
 * DS ("skipped" in the statistics).  Menu SCREEN "PSP cars" (settings key hdcars, on by default when the pack is
 * there); nohdcars.txt keeps it off. */
#include <3ds.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "port.h"
#include "hdcars.h"

#define HD_MAX_MODELS 64
#define HD_MAX_ATLAS 8                 /* one per paint index used (hdcars.py ds_paint: 1-6) */
#define HD_ATLAS_BYTES (128 * 128 / 2)  /* texture 31, its paint-tinted copy, the swatch (hdcars.py) */
#define HD_HASH 128

typedef struct HdModel {
    const u32 *key;                 /* 5 words = DS model bytes 4..23 */
    u16 ds_res, fix_tex, atlas, flags;
    char name[13];
    u32 nwords;
    const u32 *words;
    u32 drawn;                      /* replaced lists so far */
} HdModel;

static int hd_state;                /* -1 nohdcars.txt, 0 none, else the models */
static HdModel hd[HD_MAX_MODELS];
static const u8 *hd_atl[HD_MAX_ATLAS];
static int hd_natl;
static u8 hd_slot[HD_HASH];         /* model index + 1, 0 = empty */
static u32 hd_cap = 8;
/* the rest of the list being replaced: the next chunk's address and the list's end (0 = none) */
static u32 cont_next, cont_end;
static u32 fr_n;                    /* lists replaced in this 3D frame */
static u32 st_frames, st_sum, st_max, st_over, st_cut;   /* per second (hdcars_stats) */
static u32 st_secs;

static inline u32 hslot(u32 k0, u32 k2)
{
    return ((k0 * 2654435761u) ^ (k2 * 2246822519u)) >> 25;          /* 7 bits = HD_HASH */
}

int hdcars_models(void)
{
    return hd_state;
}

const u8 *hdcars_atlas(u32 id)
{
    return id >= 1 && (int)id <= hd_natl ? hd_atl[id - 1] : NULL;
}

/* the pack (hdcars.py read_pack is the reference): every count and length is checked before it is used */
static int parse(const u8 *d, u32 size, const char **why)
{
    u32 n, na;
    if (size < 24 || memcmp(d, "CTWHDC01", 8)) {
        *why = "not an hdcars.bin";
        return 0;
    }
    memcpy(&n, d + 8, 4);
    memcpy(&na, d + 12, 4);
    if (!n || n > HD_MAX_MODELS || !na || na > HD_MAX_ATLAS) {
        *why = "bad counts";
        return 0;
    }
    u32 p = 24;
    for (u32 i = 0; i < na; i++) {
        u16 wh[2];
        if (p + 4 + HD_ATLAS_BYTES > size) {
            *why = "cut short (atlas)";
            return 0;
        }
        memcpy(wh, d + p, 4);
        if (wh[0] != 128 || wh[1] != 128) {
            *why = "atlas not 128x128";
            return 0;
        }
        hd_atl[i] = d + p + 4;
        p += 4 + HD_ATLAS_BYTES;
    }
    for (u32 i = 0; i < n; i++) {
        HdModel *m = &hd[i];
        u32 nw;
        if (p + 44 > size) {
            *why = "cut short (model)";
            return 0;
        }
        m->key = (const u32 *)(d + p);
        memcpy(&m->ds_res, d + p + 20, 8);                           /* ds_res, fix_tex, atlas, flags */
        memcpy(m->name, d + p + 28, 12);
        m->name[12] = 0;
        memcpy(&nw, d + p + 40, 4);
        if (!nw || nw > 0x10000 || p + 44 + 4 * nw > size) {
            *why = "bad list length";
            return 0;
        }
        m->nwords = nw;
        m->words = (const u32 *)(d + p + 44);
        /* the list must begin with TEXIMAGE_PARAM and the atlas command (0x2A, 0x2C in its first header) */
        if ((m->words[0] & 0xFFFF) != 0x2C2A || !m->atlas || m->atlas > na) {
            *why = "a list does not start as expected";
            return 0;
        }
        p += 44 + 4 * nw;
        u32 s = hslot(m->key[0], m->key[2]);
        while (hd_slot[s])
            s = (s + 1) & (HD_HASH - 1);
        hd_slot[s] = (u8)(i + 1);
    }
    if (p != size) {
        *why = "trailing bytes";
        return 0;
    }
    hd_natl = (int)na;
    return (int)n;
}

void hdcars_init(void)
{
    if (port_switch_off("nohdcars.txt")) {
        hd_state = -1;
        port_trace("hdcars: off (nohdcars.txt)\n");
        return;
    }
    if (!port_set.hdcars) {          /* 2026-12-05: backlog; DEV hdcars.txt only (menu.c), the pack is not even read */
        port_trace("hdcars: off (backlog; hdcars.txt turns them on in DEV mode)\n");
        return;
    }
    const char *dir = port_data_dir("hdcars.bin");
    char path[64];
    snprintf(path, sizeof path, "%s/hdcars.bin", dir);
    FILE *f = fopen(path, "rb");
    if (!f) {
        port_trace("hdcars: no hdcars.bin (sdmc:/3ds/ctw or romfs): DS cars\n");
        return;
    }
    fseek(f, 0, SEEK_END);
    long size = ftell(f);
    fseek(f, 0, SEEK_SET);
    /* console: linear memory, the normal heap is nearly all DS memory (test44: a 772 KB malloc failed).  Emulator
     * build: the hole in the DS address range (port_big_alloc), never freed - its 9 MB linear heap is taken by the
     * geometry frames (the first try took 268 KB of it before them: the third frame went to the heap, the heap ran
     * out and newlib crashed in fseek at frame ~160) */
#ifdef CTW_EMU
    u8 *d = size > 24 && size < (4 << 20) ? port_big_alloc((u32)size) : NULL;
#else
    u8 *d = size > 24 && size < (4 << 20) ? linearAlloc((u32)size) : NULL;
#endif
    int ok = d && fread(d, 1, (size_t)size, f) == (size_t)size;
    fclose(f);
    const char *why = d ? "read failed" : "no memory";
    int n = ok ? parse(d, (u32)size, &why) : 0;
    if (!n) {
        port_trace("hdcars: %s NOT used: %s (%ld bytes)\n", path, why, size);
        memset(hd_slot, 0, sizeof hd_slot);
#ifndef CTW_EMU
        if (d)
            linearFree(d);
#endif
        return;
    }
    hd_state = n;
    FILE *c = port_dev_open("hdcap.txt", "r");
    if (c) {
        unsigned v;
        if (fscanf(c, "%u", &v) == 1 && v <= 64)
            hd_cap = v;
        fclose(c);
    }
    u32 paint;
    memcpy(&paint, d + 16, 4);
    char names[200];
    int k = 0;
    for (int i = 0; i < n && k < (int)sizeof names - 14; i++)
        k += snprintf(names + k, sizeof names - (size_t)k, " %s", hd[i].name);
    char pt[16];
    if (paint < 16)
        snprintf(pt, sizeof pt, "%lu", paint);
    else
        snprintf(pt, sizeof pt, "per car");                 /* 16: each car its own (hdcars.py PAINT_AUTO) */
    port_trace("hdcars: %d PSP car models, %ld KB, %d atlases, from %s (paint index %s), at most %lu per 3D frame, "
               "menu %s, linear free %lu KB\n", n, size >> 10, hd_natl, path, pt, hd_cap,
               port_set.hdcars ? "on" : "off", (u32)(linearSpaceFree() >> 10));
    port_trace("hdcars: models:%s\n", names);                /* (a trace line holds ~250 characters) */
}

/* the model whose list starts right after the header at h (DS address), or NULL */
static HdModel *find(const u32 *h)
{
    u32 s = hslot(h[1], h[3]);
    for (int i = 0; i < HD_HASH; i++, s = (s + 1) & (HD_HASH - 1)) {
        int k = hd_slot[s];
        if (!k)
            return NULL;
        HdModel *m = &hd[k - 1];
        const u32 *key = m->key;
        if (key[0] != h[1] || key[1] != h[2] || key[2] != h[3] || key[3] != h[4] || key[4] != h[5])
            continue;
        if (m->flags & 1) {
            /* the key is shared with another DS model (liveried variants): its first texture fix-up, the u16 after
             * the bones (list bytes at +4, bones at +10) tells them apart */
            u32 fx = (u32)h + 24 + (h[1] & 0xFFFF) + 32 * (h[2] >> 16);
            if (fx + 2 > 0x02400000u || *(const u16 *)fx != m->fix_tex)
                continue;
        }
        return m;
    }
    return NULL;
}

int hdcars_block(const u32 **words, u32 *count, u32 *tail, u32 *ntail)
{
    u32 a = (u32)*words, n = *count;
    *ntail = 0;
    /* the rest of a replaced list: dropped whatever the switch says now (a chunk fed alone would start in the
     * middle of a command) */
    if (cont_next) {
        if (a == cont_next) {
            cont_next = a + 4 * n < cont_end ? a + 4 * n : 0;
            return -1;
        }
        cont_next = 0;                    /* something else came between: the list was cut short (counted) */
        st_cut++;
    }
    if (hd_state <= 0 || !port_set.hdcars || a < 0x02000018u || a >= 0x02400000u || (a & 3))
        return 0;
    const u32 *h = (const u32 *)(a - 24);
    HdModel *m = find(h);
    if (!m)
        return 0;
    if (fr_n >= hd_cap) {
        st_over++;
        return 0;
    }
    fr_n++;
    if (!m->drawn++)
        port_trace("hdcars: first PSP %s (DS model %u) at frame %lu\n", m->name, m->ds_res, port.frames);
    u32 len = h[1] & 0xFFFF;              /* the DS list's bytes */
    if (4 * n < len) {
        cont_next = a + 4 * n;
        cont_end = a + len;
    }
    /* after it the geometry engine must be where the DS list leaves it: the DS list's TEXIMAGE_PARAM (fixed up at
     * load time to its VRAM address; this also ends the atlas, gxc.c 0x2A); the PSP list ends with the DS list's
     * last MTX_RESTORE (hdcars.py) */
    const u32 *dl = (const u32 *)a;
    if ((dl[0] & 0xFF) == 0x2A) {
        tail[0] = 0x2A;
        tail[1] = dl[1];
    } else {
        tail[0] = 0x2C;
        tail[1] = 0;
    }
    *ntail = 2;
    *words = m->words;
    *count = m->nwords;
    return 1;
}

void hdcars_swap(void)
{
    st_frames++;
    st_sum += fr_n;
    if (fr_n > st_max)
        st_max = fr_n;
    fr_n = 0;
}

void hdcars_stats(char *out, u32 size)
{
    if (hd_state <= 0) {
        snprintf(out, size, "hd %s", hd_state < 0 ? "off*" : "none");
        return;
    }
    u32 avg10 = st_frames ? st_sum * 10 / st_frames : 0;
    snprintf(out, size, "hd %lu.%lu/frame max %lu skipped %lu%s", avg10 / 10, avg10 % 10, st_max, st_over,
             port_set.hdcars ? "" : " (menu off)");
    if (st_cut) {
        u32 l = (u32)strlen(out);
        snprintf(out + l, size - l, " cut %lu", st_cut);
    }
    st_frames = st_sum = st_max = st_over = st_cut = 0;
    if (++st_secs % 60 == 0) {            /* once a minute: how often each model was replaced so far */
        char line[400];
        int k = 0;
        for (int i = 0; i < hd_state && k < (int)sizeof line - 24; i++)
            if (hd[i].drawn)
                k += snprintf(line + k, sizeof line - (size_t)k, " %s %lu", hd[i].name, hd[i].drawn);
        if (k)
            port_trace("hdcars: replaced so far:%s\n", line);
    }
}
