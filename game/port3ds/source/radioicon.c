/* radioicon.c - the icons of the extra radio stations on the in-car HUD (test30).
 *
 * The bottom screen's in-car shortcuts (Gui::cInCarShortcuts, overlay 152) show the current station as an icon
 * sprite: SetCurrentRadioStation (0x02237960) picks the sprite data of id this[0x388 + 4 * index] (index 0..5,
 * Init fills the ids 15 9 8 16 12 11) through Gui::cHudApp::GetHudSpriteData and sets it on the cSprite
 * this[0x378].  While an extra station plays the game's index stays 4 (radiox.h), so station 5's icon shows.
 * Here our own icon of that station (PORT_DIR/audio/iconNN.bin, tools/audio/make_station_icons.py) is drawn over
 * it on engine B's plane, after the compositor and before the plane's tiles are compared with the texture.
 *
 * Where the icon is: not guessed from the screen, read from the game's own objects (game thread, at the frame
 * boundary, right after hw_snapshot, so it belongs to the same OAM):
 *   cHudApp       = [0x021E1A40] (the literal SetCurrentRadioStation uses; vtable 0x0223A5C4 checked)
 *   shortcuts     = cHudApp[0x238] (cHudApp::Init stores the new cInCarShortcuts there; vtable 0x0223A398)
 *   icon cSprite  = shortcuts[0x378]: +0x08 the next (shadow) sprite, +0x0C shown, +0x10 & 3 affine mode,
 *                   +0x13 bit 2 = bottom screen, +0x18/+0x1A position, +0x1C/+0x1E offset, +0x28 MetaSprite,
 *                   +0x2C cSpriteData (Gfx2d::cSprite::RefreshSprite 0x0200BF7C; on the bottom screen the y
 *                   it passes to cSpriteManager::Add is y + offset - 256)
 *   sprite data   = [cHudApp[0x128] + 4] + 0x14 * id: the icon must be station index 4's (data pointer equal),
 *                   else the game shows something else there (radio off, a transition) and nothing is drawn
 *   MetaSprite    = word count (& 0x7FFFFFFF), then 8 bytes per piece: bits 0-10 x + 0x400, 12-15 size class
 *                   (table 0x02154D14, 8 bytes: width, height, -, -, shape / size bits of attr0 / attr1),
 *                   16-26 y + 0x400 (cSpriteManager::Add 0x02006C10, non-affine path)
 * Each piece that is on the screen is then looked for in engine B's OAM (same x, y, shape and size, the pieces of
 * one sprite in consecutive entries as Add writes them).  Only when all of them are found is the icon really on
 * the screen this picture: those entries are hidden (c2d_hide_obj) and our icon is drawn centred on the sprite's
 * point (x + offset, y + offset - 256 = 21,169 in the emulator: the centre of the 40x40 station button), clipped
 * to that button.  The game's station graphics are 9x8 .. 23x10 pixels (20x21 for "off"); ours are 32x24.
 * The shortcuts scale in and out with an affine matrix (cInCarShortcuts::Scale): during that the game's own icon
 * shows (affine: no match).
 * Switches: noicons.txt = never; emuicon.txt (emulator build) = a test: the loaded icons in turn, 2 s each, at the
 * HUD icon's place if it is on the screen, else centred on 21,169 (where it is in a car) - the scripted emulator
 * route has no car, so this proves the blit and the tile upload, not the OAM match. */
#include <3ds.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "port.h"
#include "video.h"
#include "music.h"
#include "radiox.h"
#include "radioicon.h"

#define HUD_APP_PTR     0x021E1A40u      /* cHudApp* */
#define HUD_VTABLE      0x0223A5C4u
#define HUD_SHORTCUTS   0x238u
#define HUD_SPRITESET   0x128u           /* -> +4: cSpriteData[], 0x14 bytes each */
#define SC_VTABLE       0x0223A398u
#define SC_ICON         0x378u           /* cSprite* */
#define SC_STATION_IDS  0x388u           /* u32 sprite id per station index 0..5 */
#define SPR_NEXT        0x08u
#define SPR_SHOWN       0x0Cu
#define SPR_MODE        0x10u
#define SPR_SCREEN      0x13u
#define SPR_X           0x18u
#define SPR_Y           0x1Au
#define SPR_OX          0x1Cu
#define SPR_OY          0x1Eu
#define SPR_META        0x28u
#define SPR_DATA        0x2Cu
#define META_SIZES      0x02154D14u      /* cSpriteManager's size classes */
#define MAXP 16                          /* pieces looked at (all sprites of the chain) */
#define MAXS 3                           /* sprites of the chain (the icon and its shadow) */
#define ICON_MAX 64                      /* largest icon file accepted, pixels */
#define BUTTON_HALF 20                   /* our icon is clipped to the 40x40 station button around the sprite's point */
#define TEST_X 21                        /* emuicon.txt without the HUD icon: centred where it would be in a car */
#define TEST_Y 169

typedef struct Icon {
    u16 w, h;
    u32 *px;                             /* RGBA words as the planes have them (bytes R, G, B, A), row 0 on top */
} Icon;
static Icon icons[RADIOX_MAX];           /* a30 .. a49 */
static int n_icons, ricon_on, emu_test;

/* the game thread's note for the next picture (written only while the render thread is idle, like hw_snap) */
typedef struct Note {
    int file;                            /* 30..49: draw that station's icon; 0 = nothing to do */
    int np;                              /* pieces on the screen */
    int ax, ay;                          /* the icon sprite's point on the bottom screen (its pieces are around it) */
    s16 x[MAXP], y[MAXP];
    u8 w[MAXP], h[MAXP], shape[MAXP], size[MAXP], spr[MAXP];   /* spr: which sprite of the chain */
    int why;                             /* why there are no pieces (W_*), for the trace */
} Note;
static Note note;
enum { W_OK = 0, W_NOHUD, W_NOSC, W_NOSPRITE, W_HIDDEN, W_TOP, W_AFFINE, W_OTHER, W_META, W_OFFSCREEN };
static const char *const why_text[] = {"ok", "no HUD app", "no in-car shortcuts", "no icon sprite", "icon hidden",
                                       "icon on the top screen", "icon scaled (affine)", "not station 5's icon",
                                       "bad sprite data", "icon off the screen"};

/* the job's state (engine B's thread) */
static u32 hide_mask[4];
static int have_rect, r_file;
static int ix, iy;                       /* where our icon's top left corner goes */
static int rx0, ry0, rx1, ry1;           /* ... and the box it is clipped to */
static int last_file, last_why = -1, last_rect = -1;
static u32 st_drawn, st_nomatch;         /* pictures with our icon / with an extra station but the icon not found */

static int game_ptr(u32 a)
{
    return !(a & 3) && a >= 0x02000000u && a < 0x02400000u - 0x400u;
}
static inline u32 rd32(u32 a) { return *(volatile u32 *)a; }
static inline s16 rd16s(u32 a) { return *(volatile s16 *)a; }
static inline u8 rd8(u32 a) { return *(volatile u8 *)a; }

/* The icon of an extra station that has no iconNN.bin (a station added later; tools/audio/make_station_icons.py
 * makes the real ones): a plain grey plate with the file number, so the HUD does not go on showing station 5's
 * icon while something else plays.  32x24 like the made ones. */
#define DEF_W 32
#define DEF_H 24
static u32 *default_icon(int file)
{
    static const u8 digit[10][5] = {{7, 5, 5, 5, 7}, {2, 6, 2, 2, 7}, {6, 1, 2, 4, 7}, {6, 1, 2, 1, 6}, {5, 5, 7, 1, 1},
                                    {7, 4, 6, 1, 6}, {3, 4, 7, 5, 7}, {7, 1, 2, 2, 2}, {7, 5, 7, 5, 7}, {7, 5, 7, 1, 6}};
    u8 *px = malloc(DEF_W * DEF_H * 4);
    if (!px)
        return 0;
    for (int y = 0; y < DEF_H; y++)
        for (int x = 0; x < DEF_W; x++) {
            u8 *q = px + 4 * (y * DEF_W + x);
            int ex = x < DEF_W - 1 - x ? x : DEF_W - 1 - x, ey = y < DEF_H - 1 - y ? y : DEF_H - 1 - y;
            int out = ex + ey < 2, rim = ex == 0 || ey == 0 || ex + ey == 2;
            q[0] = rim ? 40 : 84;
            q[1] = rim ? 42 : 88;
            q[2] = rim ? 50 : 104;
            q[3] = out ? 0 : 255;
        }
    for (int d = 0; d < 2; d++) {                /* two digits, each 3x5 cells of 3x3 pixels, white */
        const u8 *g = digit[d ? file % 10 : file / 10 % 10];
        for (int gy = 0; gy < 5; gy++)
            for (int gx = 0; gx < 3; gx++)
                if (g[gy] & (4 >> gx))
                    for (int sy = 0; sy < 3; sy++)
                        for (int sx = 0; sx < 3; sx++) {
                            u8 *q = px + 4 * ((4 + gy * 3 + sy) * DEF_W + 5 + d * 12 + gx * 3 + sx);
                            q[0] = q[1] = q[2] = 255;
                        }
    }
    return (u32 *)(void *)px;
}

void ricon_init(void)
{
    ricon_on = !port_switch_off("noicons.txt");
#ifdef CTW_EMU
    emu_test = port_switch_off("emuicon.txt");
#endif
    if (!ricon_on) {
        port_trace(" radio icons: off (noicons.txt)\n");
        return;
    }
    char loaded[RADIOX_MAX * 3 + 1];
    int at = 0;
    loaded[0] = 0;
    for (int i = 0; i < RADIOX_MAX; i++) {
        char name[64];
        snprintf(name, sizeof name, "%s/icon%02d.bin", port_audio_dir, RADIOX_FIRST + i);
        FILE *f = fopen(name, "rb");
        if (!f)
            continue;
        /* file: "CTWI", u16 width, u16 height (little endian), then width * height pixels, 4 bytes R G B A */
        u8 h[8];
        int ok = fread(h, 1, 8, f) == 8 && !memcmp(h, "CTWI", 4);
        u32 w = h[4] | (h[5] << 8), hh = h[6] | (h[7] << 8);
        ok = ok && w >= 1 && w <= ICON_MAX && hh >= 1 && hh <= ICON_MAX;
        u32 *px = ok ? malloc(w * hh * 4) : 0;
        ok = px && fread(px, 4, w * hh, f) == w * hh;
        fclose(f);
        if (!ok) {
            free(px);
            port_trace(" radio icons: %s is not an icon file (ignored)\n", name);
            continue;
        }
        icons[i].w = (u16)w;
        icons[i].h = (u16)hh;
        icons[i].px = px;
        n_icons++;
        if (at < (int)sizeof loaded - 4)
            at += snprintf(loaded + at, sizeof loaded - (u32)at, " %02d", RADIOX_FIRST + i);
    }
    int n_files = n_icons;
    for (int i = 0; i < RADIOX_MAX; i++)         /* every other slot: the plate with its number (test45) */
        if (!icons[i].px && (icons[i].px = default_icon(RADIOX_FIRST + i))) {
            icons[i].w = DEF_W;
            icons[i].h = DEF_H;
            n_icons++;
        }
    port_trace(" radio icons: %d loaded (%s), %d number plates for stations without a file%s\n", n_files,
               n_files ? loaded + 1 : "none", n_icons - n_files,
               emu_test ? "; emuicon.txt: test on the bottom screen" : "");
}

/* the pieces of one cSprite (and its chain) that cSpriteManager::Add puts on the bottom screen; W_* */
static int note_pieces(u32 spr0, u32 want_data)
{
    note.np = 0;
    u32 spr = spr0;
    for (int s = 0; s < MAXS && spr; s++, spr = rd32(spr + SPR_NEXT)) {
        if (!game_ptr(spr))
            return s ? W_OK : W_NOSPRITE;
        if (!rd8(spr + SPR_SHOWN))
            return s ? W_OK : W_HIDDEN;
        if (!(rd8(spr + SPR_SCREEN) & 2))
            return s ? W_OK : W_TOP;
        if (rd8(spr + SPR_MODE) & 3)
            return W_AFFINE;
        if (rd32(spr + SPR_DATA) != want_data)
            return W_OTHER;
        u32 ms = rd32(spr + SPR_META);
        if (!game_ptr(ms))
            return W_META;
        u32 n = rd32(ms) & 0x7FFFFFFFu;
        if (n == 0 || n > MAXP)
            return W_META;
        int ax = rd16s(spr + SPR_X) + rd16s(spr + SPR_OX), ay = rd16s(spr + SPR_Y) + rd16s(spr + SPR_OY) - 256;
        if (s == 0) {
            note.ax = ax;
            note.ay = ay;
        }
        for (u32 k = 0; k < n; k++) {
            u32 a = rd32(ms + 4 + 8 * k), cls = (a >> 12) & 15;
            if (cls >= 12)
                return W_META;
            u32 sz = META_SIZES + 8 * cls;
            int w = rd8(sz), h = rd8(sz + 1);
            u32 bits = rd32(sz + 4);
            int x = ax + (int)(a & 0x7FF) - 0x400, y = ay + (int)((a >> 16) & 0x7FF) - 0x400;
            if (x <= -w || x >= 256 || y <= -h || y >= 192)
                continue;                                     /* Add skips it: no OAM entry */
            if (note.np >= MAXP)
                return W_META;
            int i = note.np++;
            note.x[i] = (s16)x;
            note.y[i] = (s16)y;
            note.w[i] = (u8)w;
            note.h[i] = (u8)h;
            note.shape[i] = (u8)((bits >> 14) & 3);
            note.size[i] = (u8)((bits >> 30) & 3);
            note.spr[i] = (u8)s;
        }
    }
    return note.np ? W_OK : W_OFFSCREEN;
}

/* once per shortcuts object: what the station sprites are (sizes for make_station_icons.py; trace lines stay
 * under port_trace's 256 characters).  (A dump of the pieces' data words read as 4 bpp pixels gave noise in the
 * emulator: the HUD sprite data is not stored as plain tiles - packed, or another format - so it is not dumped.) */
static void note_probe(u32 hud, u32 sc)
{
    static u32 seen;
    if (sc == seen)
        return;
    seen = sc;
    u32 set = rd32(hud + HUD_SPRITESET);
    if (!game_ptr(set) || !game_ptr(rd32(set + 4)))
        return;
    u32 base = rd32(set + 4), icon = rd32(sc + SC_ICON);
    if (game_ptr(icon))
        port_trace("radio icon: shortcuts %08lX, icon sprite %08lX at %d,%d offset %d,%d shown %u screen %u mode %u palette byte %02X\n",
                   sc, icon, rd16s(icon + SPR_X), rd16s(icon + SPR_Y), rd16s(icon + SPR_OX), rd16s(icon + SPR_OY),
                   rd8(icon + SPR_SHOWN), rd8(icon + SPR_SCREEN), rd8(icon + SPR_MODE) & 3, rd8(icon + 0x12));
    for (int i = 0; i < 6; i++) {
        u32 id = rd32(sc + SC_STATION_IDS + 4 * i);
        if (id > 255)
            break;
        u32 d = base + 0x14 * id, ms = rd32(d);
        char line[200];
        int at = snprintf(line, sizeof line, "radio icon: station index %d: sprite id %lu, %ux%u, pieces", i, id,
                          *(volatile u16 *)(d + 0xA), *(volatile u16 *)(d + 0xC));
        u32 n = game_ptr(ms) ? rd32(ms) & 0x7FFFFFFFu : 0;
        for (u32 k = 0; k < n && k < 4 && at < (int)sizeof line - 40; k++) {
            u32 a = rd32(ms + 4 + 8 * k), cls = (a >> 12) & 15;
            at += snprintf(line + at, sizeof line - (u32)at, " [%d,%d %ux%u pal %lu%s]", (int)(a & 0x7FF) - 0x400,
                           (int)((a >> 16) & 0x7FF) - 0x400, cls < 12 ? rd8(META_SIZES + 8 * cls) : 0,
                           cls < 12 ? rd8(META_SIZES + 8 * cls + 1) : 0, a >> 28, (a & 0x08000000u) ? " 8bpp" : "");
        }
        port_trace("%s\n", line);
    }
}

void ricon_note(void)
{
    note.file = 0;
    note.np = 0;
    note.why = W_NOHUD;
    if (!ricon_on || !n_icons)
        return;
    int file = music_extra_selected();
    if (emu_test) {
        int k = (int)(port.frames / 120) % n_icons;          /* the loaded icons in turn */
        for (int i = 0; i < RADIOX_MAX; i++)
            if (icons[i].px && k-- == 0)
                file = RADIOX_FIRST + i;
    }
    if (!file || !icons[file - RADIOX_FIRST].px)
        return;                                              /* no extra station, or no icon for it */
    note.file = file;
    u32 hud = rd32(HUD_APP_PTR);
    if (!game_ptr(hud) || rd32(hud) != HUD_VTABLE)
        return;
    note.why = W_NOSC;
    u32 sc = rd32(hud + HUD_SHORTCUTS);
    if (!game_ptr(sc) || rd32(sc) != SC_VTABLE)
        return;
    note_probe(hud, sc);
    u32 set = rd32(hud + HUD_SPRITESET), id = rd32(sc + SC_STATION_IDS + 4 * RADIOX_HOST_INDEX);
    note.why = W_OTHER;
    if (!game_ptr(set) || !game_ptr(rd32(set + 4)) || id > 255)
        return;
    note.why = note_pieces(rd32(sc + SC_ICON), rd32(set + 4) + 0x14 * id);
    if (note.why != W_OK)
        note.np = 0;
}

/* engine B's job, before c2d_render(1): the note's pieces in the snapshot's OAM */
void ricon_before(void)
{
    memset(hide_mask, 0, sizeof hide_mask);
    have_rect = 0;
    r_file = note.file;
    if (!r_file) {
        c2d_hide_obj(1, 0);
        if (last_file != 0)
            port_trace("radio icon: off\n");
        last_file = 0;
        last_why = last_rect = -1;
        return;
    }
    const u16 *oam = hw_snap.oam + 0x200;
    int found = note.np > 0;
    int x0 = 256, y0 = 192, x1 = 0, y1 = 0;
    for (int i = 0; i < note.np && found; ) {
        /* one sprite's pieces: consecutive OAM entries; the first one is looked for anywhere */
        int j = i;
        while (j < note.np && note.spr[j] == note.spr[i])
            j++;
        int at = -1;
        for (int n = 0; n + (j - i) <= 128 && at < 0; n++) {
            int ok = 1;
            for (int k = 0; k < j - i && ok; k++) {
                const u16 *e = oam + 4 * (n + k);
                int p = i + k;
                ok = !(e[0] & 0x300) && (e[0] & 0xFF) == ((u32)note.y[p] & 0xFF) && (e[1] & 0x1FF) == ((u32)note.x[p] & 0x1FF) &&
                     (e[0] >> 14) == note.shape[p] && (e[1] >> 14) == note.size[p] &&
                     !(hide_mask[(n + k) >> 5] & (1u << ((n + k) & 31)));
            }
            if (ok)
                at = n;
        }
        if (at < 0) {
            found = 0;
            break;
        }
        for (int k = 0; k < j - i; k++) {
            int p = i + k;
            hide_mask[(at + k) >> 5] |= 1u << ((at + k) & 31);
            if (note.x[p] < x0) x0 = note.x[p];
            if (note.y[p] < y0) y0 = note.y[p];
            if (note.x[p] + note.w[p] > x1) x1 = note.x[p] + note.w[p];
            if (note.y[p] + note.h[p] > y1) y1 = note.y[p] + note.h[p];
        }
        i = j;
    }
    /* the engine must show sprites at all (DISPCNT bit 12) and be on */
    u32 dispcnt = *(const u32 *)hw_snap.io_b;
    if (found && (dispcnt & 0x1000) && (dispcnt & 0x10000)) {
        have_rect = 1;
        /* Our icon is centred on the sprite's point, not on its pieces: the game's station graphics (20x11,
         * 23x10, 11x23, 9x8, 11x23 and 20x21 for "off", emulator trace) sit in 32x16 / 16x32 / 32x32 pieces
         * placed around that point, which is the centre of the 40x40 station button (cInCarShortcuts ctor:
         * rect 1,150 - 41,190; the sprite's point 21,169).  It may be larger than station 5's pieces (16x32) but
         * is clipped to that button. */
        const Icon *ic = &icons[r_file - RADIOX_FIRST];
        ix = note.ax - ic->w / 2;
        iy = note.ay - ic->h / 2;
        rx0 = note.ax - BUTTON_HALF;
        ry0 = note.ay - BUTTON_HALF;
        rx1 = note.ax + BUTTON_HALF;
        ry1 = note.ay + BUTTON_HALF;
        if (x0 < rx0) rx0 = x0;                               /* (the hidden pieces are inside it anyway) */
        if (y0 < ry0) ry0 = y0;
        if (x1 > rx1) rx1 = x1;
        if (y1 > ry1) ry1 = y1;
        if (rx0 < 0) rx0 = 0;
        if (ry0 < 0) ry0 = 0;
        if (rx1 > 256) rx1 = 256;
        if (ry1 > 192) ry1 = 192;
        c2d_hide_obj(1, hide_mask);
    } else {
        memset(hide_mask, 0, sizeof hide_mask);
        c2d_hide_obj(1, 0);
        if (emu_test) {                                       /* the test position */
            const Icon *ic = &icons[r_file - RADIOX_FIRST];
            have_rect = 2;
            ix = TEST_X - ic->w / 2;
            iy = TEST_Y - ic->h / 2;
            rx0 = ix;
            ry0 = iy;
            rx1 = ix + ic->w;
            ry1 = iy + ic->h;
            if (rx0 < 0) rx0 = 0;                             /* the same bounds as the matched path (review) */
            if (ry0 < 0) ry0 = 0;
            if (rx1 > 256) rx1 = 256;
            if (ry1 > 192) ry1 = 192;
        }
    }
    if (!have_rect || have_rect == 2)
        st_nomatch++;
    int why = note.why == W_OK && !found ? 100 : note.why;
    if (r_file != last_file || why != last_why || have_rect != last_rect) {
        if (have_rect == 1)
            port_trace("radio icon: a%02d over the HUD icon at %d,%d (point %d,%d, box %d,%d-%d,%d; %d pieces hidden, OAM %08lX %08lX %08lX %08lX)\n",
                       r_file, ix, iy, note.ax, note.ay, rx0, ry0, rx1, ry1, note.np, hide_mask[0], hide_mask[1], hide_mask[2], hide_mask[3]);
        else
            port_trace("radio icon: a%02d selected, HUD icon not drawn over: %s%s\n", r_file,
                       why == 100 ? "its pieces are not in the OAM" : why_text[why],
                       have_rect == 2 ? " (emuicon.txt: at the test position)" : "");
        last_file = r_file;
        last_why = why;
        last_rect = have_rect;
    }
}

/* engine B's job, after c2d_render(1): our icon in the middle of the box, clipped to it */
void ricon_after(u32 *plane)
{
    if (!have_rect)
        return;
    const Icon *ic = &icons[r_file - RADIOX_FIRST];
    int ox = ix, oy = iy;
    /* BLDCNT brightness on sprites (bottom screen fading in / out): our pixels get it too */
    u32 bld = hw_snap.io_b[0x50] | (hw_snap.io_b[0x51] << 8), evy = hw_snap.io_b[0x54] & 31;
    if (evy > 16) evy = 16;
    int fade = ((bld >> 6) & 3) >= 2 && (bld & 0x10) && evy ? (int)((bld >> 6) & 3) : 0;
    u32 tiles[DS_H / 8];
    memset(tiles, 0, sizeof tiles);
    for (int yy = 0; yy < ic->h; yy++) {
        int y = oy + yy;
        if (y < ry0 || y >= ry1)
            continue;
        const u32 *src = ic->px + yy * ic->w;
        u32 *dst = plane + y * DS_W;
        int any = 0, cx0 = 256, cx1 = -1;
        for (int xx = 0; xx < ic->w; xx++) {
            int x = ox + xx;
            u32 s = src[xx], a = s >> 24;
            if (x < rx0 || x >= rx1 || !a)
                continue;
            u32 r = s & 0xFF, g = (s >> 8) & 0xFF, b = (s >> 16) & 0xFF;
            if (fade == 2) {
                r += ((255 - r) * evy) >> 4; g += ((255 - g) * evy) >> 4; b += ((255 - b) * evy) >> 4;
            } else if (fade == 3) {
                r -= (r * evy) >> 4; g -= (g * evy) >> 4; b -= (b * evy) >> 4;
            }
            u32 d = dst[x];
            if (a < 255) {
                u32 dr = d & 0xFF, dg = (d >> 8) & 0xFF, db = (d >> 16) & 0xFF, da = d >> 24;
                r = (r * a + dr * (255 - a) + 127) / 255;
                g = (g * a + dg * (255 - a) + 127) / 255;
                b = (b * a + db * (255 - a) + 127) / 255;
                a = a + (da * (255 - a) + 127) / 255;
            }
            dst[x] = r | (g << 8) | (b << 16) | (a << 24);
            any = 1;
            if (x < cx0) cx0 = x;
            if (x > cx1) cx1 = x;
        }
        if (any)
            for (int c = cx0 >> 3; c <= cx1 >> 3; c++)
                tiles[y >> 3] |= 1u << c;
    }
    c2d_drew(1, 0, tiles);                                    /* compared and uploaded now, filled again next time */
    st_drawn++;
}

void ricon_stats(char *out, u32 size)
{
    if (!out || !size)
        return;
    out[0] = 0;
    if (st_drawn || st_nomatch)
        snprintf(out, size, "radio icon %lu, not found %lu; ", st_drawn, st_nomatch);
    st_drawn = st_nomatch = 0;
}
