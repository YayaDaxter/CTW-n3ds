/* menu.c - the port's own menu (test30).
 *
 * Until test29 ZL+ZR stopped the game at once.  The user (console test29) asked for a menu instead: the strength of
 * the 3D, the wide top screen, the C-stick camera and leaving the game (as before, with where the log is).  ZL+ZR
 * (or L+R+START+SELECT) now opens this menu on the bottom screen; the game is paused meanwhile (rt_3ds.c
 * menu_pause: the game thread waits in a loop of its own, the sound channels are paused, the pictures go on with
 * the same DS state, so the settings show their effect on the still picture of the top screen at once).
 *
 * The menu is drawn by the CPU into a 256x192 RGBA picture (the DS plane format) with libctru's 8x8 console font,
 * twice as high (8x16, 10x20 pixels on the bottom screen) for the items, only when something changed; render.c
 * uploads it into a texture of its own and draws it over the bottom screen as the last quad.
 * Only ASCII: the 8x8 font has no Cyrillic, so the labels are short English words.
 *
 * The settings live in port_set (rt_3ds.c), are read where they are used on every picture / frame, and are kept in
 * PORT_DIR/settings.txt ("key value" lines), read at start-up before render_init and written when the menu closes
 * with something changed.  The switch files of the tests (nowide.txt, stereo.txt, nostereo29.txt, noxradio.txt, filter2d.txt = 0 / 1 / 2; with PORT_ST_EXPERIMENTS 1 also nearfade.txt = 0 / 1 / 2, poplimit.txt = 0 / 1, convmode.txt = 0 / 1)
 * still win; an item that one of them fixes is marked with '*'.  nomenu.txt = ZL+ZR stops at once, as until
 * test29. */
#include <3ds.h>
#include <stdio.h>
#include <string.h>
#include "rt.h"
#include "port.h"
#include "menu.h"
#include "music.h"
#include "render.h"
#include "hdcars.h"

#define MW 256
#define MH 192

volatile int menu_visible;
volatile u32 menu_version;
static u32 pix[MW * MH];
static LightLock pix_lock;
static int lock_ready, menu_on = 1;

/* ---- the items -------------------------------------------------------------------------------------------- */
static const float st_max_opt[] = {1.f, 1.25f, 1.5f, 1.75f, 2.f};
static const float st_pop_opt[] = {0.016f, 0.032f, 0.045f};
static const char *const st_pop_name[] = {"low", "mid", "high"};
/* test35 (the user after test34: too many items for one screen): pages - SCREEN, CONTROLS, SOUND - switched with
 * L / R or by touching the tabs; "Back to game" and "Exit game" are on every page; a hint line explains the item. */
/* 2026-12-05 (the user): "Smooth textures" and "PSP cars" went to the backlog - no menu rows any more, off by
 * default; in DEV mode texsmooth.txt / hdcars.txt still turn them on.  A product build (romfs:/product.txt) has a
 * SAVE page instead: the save to / from sdmc:/3ds/ctw_save/ctw.sav. */
enum { IT_STRENGTH, IT_POP, IT_NEARFADE, IT_POPLIMIT, IT_CONVMODE, IT_WIDE, IT_FILTER2D, IT_TEXSMOOTH, IT_HDCARS, IT_CSTICK, IT_CAMSPEED, IT_WALK, IT_DRIVEBY, IT_FREEAIM, IT_AIMSPEED, IT_XRADIO, IT_MARK, IT_BACK,
       IT_EXIT, IT_EXPORT, IT_IMPORT, IT_N };
static const char *const it_label[IT_N] = {"3D strength", "Pop-out", "Near objects", "Pop-out limit", "Screen plane", "Wide screen", "2D filter", "Smooth textures", "PSP cars", "C-stick camera", "Camera speed",
                                           "Walking", "Car shooting", "Free aim (ZR)", "Aim speed", "Extra radio", "Mark a bug", "Back to game",
                                           "Exit game", "Export save to SD", "Import save from SD"};
static const char *const it_hint[IT_N][2] = {
    {"3D depth at the top of the", "3D slider"},
    {"How far things may come out", "of the screen"},
    {"fade: as before; soft/hold: near", "things keep their pop-out (test)"},
    {"on: pop-out at most 11 px per", "eye at any strength (test)"},
    {"point: as before; blend/steady:", "smoother; anchor: far (test)"},
    {"Use the full 400 px top screen", ""},
    {"Text / HUD: pixel = the DS's;", "soft = blurry; sharp = crisp"},
    {"Soften the city's and cars'", "texture pixels (experimental)"},
    {"PSP version's car models", "(hdcars.bin, experimental)"},
    {"peek: back when let go; locked!", "sync: stays; locked&sync: GTA"},
    {"C-stick turn speed (1.0 = as", "in test34)"},
    {"Circle pad: any direction or", "8 ways as on the DS"},
    {"game: auto drive-by on A.  L/R", "sides: L left, R right, A = R"},
    {"ZR: crosshair, R fires at it;", "ZR twice: with the camera"},
    {"Crosshair speed; push the stick", "far: it goes there at once"},
    {"New stations after the game's", "five; sometimes in cars"},
    {"A: note this moment in log.txt", "(then tell us the number)"},
    {"Close the menu", ""},
    {"Save the log and leave", ""},
    {"Copy the save to the SD card:", "3ds/ctw_save/ctw.sav"},
    {"Replace the save with SD card's", "3ds/ctw_save/ctw.sav"}};
static const char *const f2d_name[3] = {"pixel", "soft", "sharp"};
static const char *const nf_name[3] = {"fade", "soft", "hold"};   /* tx2 (temporary) */
static const char *const cm_name[4] = {"point", "blend", "steady", "anchor"};   /* tx2 / tx3 (temporary) */
static const char *const cam_name[4] = {"off", "peek", "locked!sync", "locked&sync"};   /* 2, 3: the user's names */
#define NPAGE 5
enum { PG_SCREEN, PG_CONTROLS, PG_CAR, PG_SAVE, PG_TEST };
static const char *const page_name[NPAGE] = {"SCREEN", "CONTROLS", "CAR", "SAVE", "TEST"};
static const int page_items[NPAGE][9] = {
#if PORT_ST_EXPERIMENTS
    {IT_STRENGTH, IT_POP, IT_NEARFADE, IT_POPLIMIT, IT_CONVMODE, IT_WIDE, IT_FILTER2D, IT_EXIT, -1},
#else
    {IT_STRENGTH, IT_POP, IT_WIDE, IT_FILTER2D, IT_EXIT, -1},
#endif       /* (B closes the menu: no "Back" row) */
    {IT_CSTICK, IT_CAMSPEED, IT_WALK, IT_FREEAIM, IT_AIMSPEED, IT_EXIT, -1},
    {IT_DRIVEBY, IT_XRADIO, IT_EXIT, -1},         /* test38: car shooting here (CONTROLS got "Aim speed") */
    {IT_EXPORT, IT_IMPORT, IT_EXIT, -1},          /* product builds only */
    {IT_MARK, IT_EXIT, -1}};
/* the pages shown: SAVE only in a product, TEST not in a clean build (test45) */
static int pg_list[NPAGE], npages;
#define NPAGES npages
#define ROW_Y0 44
#define ROW_H 17

static int page, row, confirm, marks, mark_close;   /* page: index into pg_list; confirm: the item asking "A = yes" + 1 */
static char status[2][32];                          /* the result of an export / import, shown in the hint lines */
static const char *stop_why;
#define PG (pg_list[page])
#define sel (page_items[PG][row])

static void pages_setup(void)
{
    npages = 0;
    for (int p = 0; p < NPAGE; p++)
        if ((p != PG_SAVE || port_product) && (p != PG_TEST || !port_quiet))
            pg_list[npages++] = p;
}

const char *menu_stop_reason(void)
{
    return stop_why ? stop_why : "exit chosen in the port menu (ZL+ZR)";
}

static int page_n(int p)
{
    int n = 0;
    while (n < 9 && page_items[pg_list[p]][n] >= 0)
        n++;
    return n;
}

/* tx2: the SCREEN page has seven rows (two temporary items): a tighter pitch so that EXIT stays above the hint */
static int row_h(void)
{
    return page_n(page) > 6 ? 12 : ROW_H;
}

static int row_sy(void)                           /* tx2: the crowded SCREEN page uses the font at normal height */
{
    return page_n(page) > 6 ? 1 : 2;
}

static int row_y(int r)
{
    int it = page_items[PG][r];
    return ROW_Y0 + r * row_h() + (it == IT_BACK || it == IT_EXIT ? (row_h() < ROW_H ? 4 : 6) : 0);   /* a little apart from the rest */
}
static PortSettings at_open;

static int nearest(const float *opt, int n, float v)
{
    int best = 0;
    for (int i = 1; i < n; i++) {
        float d = opt[i] - v, db = opt[best] - v;
        if ((d < 0 ? -d : d) < (db < 0 ? -db : db))
            best = i;
    }
    return best;
}

/* ---- settings.txt ----------------------------------------------------------------------------------------- */
void menu_settings_load(void)
{
    menu_on = !port_switch_off("nomenu.txt");
    pages_setup();
    /* backlog (2026-12-05): off whatever settings.txt says; DEV switch files only (never in a product) */
    port_set.texsmooth = port_switch_off("texsmooth.txt");
    port_set.hdcars = port_switch_off("hdcars.txt");
    char path[40];
    snprintf(path, sizeof path, "%s/settings.txt", port_save_dir);
    FILE *f = port_storage_ok && port_store_lock(-1) ? fopen(path, "r") : NULL;
    int n = 0;
    if (f) {
        char line[96], key[32];
        float v;
        while (fgets(line, sizeof line, f)) {
            if (line[0] == '#' || sscanf(line, "%31s %f", key, &v) != 2)
                continue;
            n++;
            if (!strcmp(key, "st_max") && v >= 0.5f && v <= 3.f)
                port_set.st_max = st_max_opt[nearest(st_max_opt, 5, v)];
            else if (!strcmp(key, "st_pop") && v >= 0.f && v <= 0.08f)
                port_set.st_pop = st_pop_opt[nearest(st_pop_opt, 3, v)];
            else if (!strcmp(key, "wide"))
                port_set.wide = v != 0.f;
            else if (!strcmp(key, "filter2d") && v >= 0.f && v <= 2.f)
                port_set.filter2d = (int)(v + 0.5f);
#if PORT_ST_EXPERIMENTS
            else if (!strcmp(key, "nearfade") && v >= 0.f && v <= 2.f)
                port_set.nearfade = (int)(v + 0.5f);
            else if (!strcmp(key, "convmode") && v >= 0.f && v <= 3.f)
                port_set.convmode = (int)(v + 0.5f);
            else if (!strcmp(key, "poplimit") && v >= 0.f && v <= 1.f)
                port_set.poplimit = (int)(v + 0.5f);
#endif
            else if (!strcmp(key, "texsmooth") || !strcmp(key, "hdcars"))
                n--;                               /* (test46 / test48 keys: ignored, see above) */
            else if (!strcmp(key, "cstick_cam"))
                port_set.cstick_cam = v >= 3.f ? 3 : v >= 2.f ? 2 : v >= 1.f ? 1 : 0;   /* 0 off, 1 peek, 2 lock, 3 lock+sync */
            else if (!strcmp(key, "xradio"))
                port_set.xradio = v != 0.f;
            else if (!strcmp(key, "walk360"))
                port_set.walk360 = v != 0.f;
            else if (!strcmp(key, "cam_speed") && v >= 0.05f && v <= 2.05f)
                port_set.cam_speed = (float)(int)(v * 10.f + 0.5f) / 10.f;
            else if (!strcmp(key, "aim_speed") && v >= 0.05f && v <= 2.05f)
                port_set.aim_speed = (float)(int)(v * 10.f + 0.5f) / 10.f;
            else if (!strcmp(key, "freeaim"))
                port_set.freeaim = v != 0.f;
            else if (!strcmp(key, "carside"))      /* (test34: was "driveby" in test33, on; now off by default) */
                port_set.driveby = v != 0.f;
            else
                n--;
        }
        fclose(f);
    }
    if (port_storage_ok)
        port_store_unlock(0);
    port_trace("settings: %s (%d values): 3D strength %.2f, pop-out %.3f, wide %d, C-stick camera %d, extra radio %d, "
               "walking %s, car shooting %s, camera speed %.1f, 2D filter %s, near objects %s, pop-out limit %s, screen plane %s; menu on ZL+ZR %s\n", f ? path : "defaults (no settings.txt)", n,
               (double)port_set.st_max, (double)port_set.st_pop, port_set.wide, port_set.cstick_cam, port_set.xradio,
               port_set.walk360 ? "360" : "8 ways", port_set.driveby ? "L left / R right, A = R" : "the game's (auto drive-by on A)", (double)port_set.cam_speed,
               f2d_name[port_set.filter2d % 3], nf_name[port_set.nearfade % 3], port_set.poplimit ? "on" : "off", cm_name[port_set.convmode & 3], menu_on ? "on" : "off (nomenu.txt: ZL+ZR stops the game)");
    port_trace("settings: smooth textures %s, PSP cars %s (backlog: off unless texsmooth.txt / hdcars.txt in DEV mode)\n",
               port_set.texsmooth ? "ON (texsmooth.txt)" : "off", port_set.hdcars ? "ON (hdcars.txt)" : "off");
}

static int settings_save(void)
{
    if (!port_storage_ok)
        return 0;
    char path[40];
    snprintf(path, sizeof path, "%s/settings.txt", port_save_dir);
    port_store_lock(-1);
    FILE *f = fopen(path, "w");
    int ok = 0;
    if (f) {
        fprintf(f, "# GTA CTW 3DS port settings, written by the ZL+ZR menu\n"
                   "st_max %.2f\nst_pop %.3f\nwide %d\ncstick_cam %d\nxradio %d\nwalk360 %d\ncarside %d\ncam_speed %.1f\nfreeaim %d\naim_speed %.1f\nfilter2d %d\n"
#if PORT_ST_EXPERIMENTS
                   "nearfade %d\npoplimit %d\nconvmode %d\n"
#endif
                   ,
                (double)port_set.st_max, (double)port_set.st_pop, port_set.wide, port_set.cstick_cam, port_set.xradio,
                port_set.walk360, port_set.driveby, (double)port_set.cam_speed, port_set.freeaim, (double)port_set.aim_speed, port_set.filter2d
#if PORT_ST_EXPERIMENTS
                , port_set.nearfade, port_set.poplimit, port_set.convmode
#endif
                );
        ok = fclose(f) == 0;
    }
    port_store_unlock(1);
    return ok;
}

int menu_enabled(void)
{
    return menu_on;
}

/* ---- drawing ---------------------------------------------------------------------------------------------- */
#define C_PANEL 0xD8140C08u            /* A B G R: dark blue-black, the game shows through a little */
#define C_BAR 0xF0704018u              /* the selected row */
#define C_FRAME 0xFF906030u
#define C_TITLE 0xFF40D8FFu
#define C_TEXT 0xFFFFFFFFu
#define C_VALUE 0xFFFFE080u
#define C_DIM 0xFFA8A8A8u
#define C_WARN 0xFF4060FFu

static void fill(int x0, int y0, int w, int h, u32 c)
{
    for (int y = y0 < 0 ? 0 : y0; y < y0 + h && y < MH; y++)
        for (int x = x0 < 0 ? 0 : x0; x < x0 + w && x < MW; x++)
            pix[y * MW + x] = c;
}

/* one character of the console font, each font pixel sx x sy */
static void put_char(int x, int y, int sx, int sy, char ch, u32 c)
{
    const ConsoleFont *f = &consoleGetDefault()->font;
    int i = (int)(u8)ch - (int)f->asciiOffset;
    if (!f->gfx || i < 0 || i >= (int)f->numChars)
        return;
    const u8 *g = f->gfx + 8 * i;
    for (int r = 0; r < 8; r++)
        for (int k = 0; k < 8; k++)
            if (g[r] & (0x80 >> k))
                fill(x + k * sx, y + r * sy, sx, sy, c);
}

static int put_text(int x, int y, int sx, int sy, const char *s, u32 c)
{
    for (; *s; s++, x += 8 * sx)
        put_char(x, y, sx, sy, *s, c);
    return x;
}

static int text_w(const char *s, int sx)
{
    return (int)strlen(s) * 8 * sx;
}

static void value_text(int it, char *out, size_t n)
{
    int forced = render_forced();
    int xr = music_extras();
    switch (it) {
    case IT_STRENGTH:
        if (forced & 8)
            snprintf(out, n, "test28*");
        else
            snprintf(out, n, "%.2f%s", (double)port_set.st_max, forced & 2 ? "*" : "");
        break;
    case IT_POP:
        if (forced & 8)
            snprintf(out, n, "test28*");
        else
            snprintf(out, n, "%s%s", st_pop_name[nearest(st_pop_opt, 3, port_set.st_pop)], forced & 4 ? "*" : "");
        break;
    case IT_WIDE:
        snprintf(out, n, "%s%s", port_set.wide ? "on" : "off", forced & 1 ? "*" : "");
        break;
    case IT_FILTER2D:
        snprintf(out, n, "%s%s", f2d_name[port_set.filter2d % 3], forced & 64 ? "*" : "");
        break;
    case IT_NEARFADE:
        snprintf(out, n, "%s%s", nf_name[port_set.nearfade % 3], forced & 128 ? "*" : "");
        break;
    case IT_CONVMODE:
        snprintf(out, n, "%s%s", cm_name[port_set.convmode & 3], forced & 512 ? "*" : "");
        break;
    case IT_POPLIMIT:
        snprintf(out, n, "%s%s", port_set.poplimit ? "on" : "off", forced & 256 ? "*" : "");
        break;
    case IT_TEXSMOOTH:
        snprintf(out, n, "%s%s", port_set.texsmooth ? "on" : "off", forced & 16 ? "*" : "");
        break;
    case IT_HDCARS: {       /* "off*": nohdcars.txt; "none": no hdcars.bin on the card or in the .cia */
        int hm = hdcars_models();
        snprintf(out, n, "%s", hm < 0 ? "off*" : hm == 0 ? "none" : port_set.hdcars ? "on" : "off");
        break;
    }
    case IT_CSTICK:
        snprintf(out, n, "%s", cam_name[port_set.cstick_cam & 3]);
        break;
    case IT_DRIVEBY:
        snprintf(out, n, "%s", port_set.driveby ? "L/R sides" : "game");
        break;
    case IT_CAMSPEED:
        snprintf(out, n, "%.1f", (double)port_set.cam_speed);
        break;
    case IT_AIMSPEED:
        snprintf(out, n, "%.1f", (double)port_set.aim_speed);
        break;
    case IT_FREEAIM:
        snprintf(out, n, "%s", port_set.freeaim ? "on" : "off");
        break;
    case IT_WALK:
        snprintf(out, n, "%s", port_set.walk360 ? "360" : "8 ways");
        break;
    case IT_XRADIO:
        if (xr < 0)
            snprintf(out, n, "off*");
        else if (xr == 0)
            snprintf(out, n, "none");
        else
            snprintf(out, n, "%s", port_set.xradio ? "on" : "off");
        break;
    default:
        out[0] = 0;
    }
}

/* test49 (integration): tab p's left edge and width.  Each tab is its name's width plus an equal share of the rest:
 * with five pages (test product: SCREEN CONTROLS CAR SAVE TEST) equal 60-pixel tabs cut "CONTROLS" (64 pixels). */
static void tab_span(int p, int *x0, int *w)
{
    int sum = 0;
    for (int q = 0; q < NPAGES; q++)
        sum += text_w(page_name[pg_list[q]], 1);
    int gap = (MW - 16 - sum) / NPAGES, x = 8;
    for (int q = 0; q < p; q++)
        x += text_w(page_name[pg_list[q]], 1) + gap;
    *x0 = x;
    *w = text_w(page_name[pg_list[p]], 1) + gap;
}

static void redraw(void)
{
    LightLock_Lock(&pix_lock);
    fill(0, 0, MW, MH, C_PANEL);
    fill(0, 0, MW, 1, C_FRAME);
    fill(0, MH - 1, MW, 1, C_FRAME);
    fill(0, 0, 1, MH, C_FRAME);
    fill(MW - 1, 0, 1, MH, C_FRAME);
    const char *title = "PORT MENU";
    put_text((MW - text_w(title, 2)) / 2, 4, 2, 2, title, C_TITLE);
    for (int p = 0, x, w; p < NPAGES; p++) {                     /* the tabs */
        tab_span(p, &x, &w);
        if (p == page)
            fill(x, 22, w - 2, 16, C_BAR);
        const char *pn = page_name[pg_list[p]];
        put_text(x + (w - 2 - text_w(pn, 1)) / 2, 26, 1, 1, pn, p == page ? C_TITLE : C_DIM);
    }
    fill(8, 39, MW - 16, 1, C_FRAME);
    int n = page_n(page);
    for (int r = 0; r < n; r++) {
        int it = page_items[PG][r], y = row_y(r);
        if (r == row)
            fill(4, y - 1, MW - 8, row_h() - 2, C_BAR);
        char mk[24];
        int asking = confirm == it + 1;
        const char *label = asking ? (it == IT_EXIT ? "Exit? A = yes" : it == IT_EXPORT ? "Export? A = yes" : "Import? A = yes")
                                   : it_label[it];
        if (it == IT_MARK && marks) {
            snprintf(mk, sizeof mk, "Marked: #%d", marks);
            label = mk;
        }
        put_text(10, y + (row_sy() == 1 ? 1 : 0), 1, row_sy(), label, asking ? C_WARN : C_TEXT);
        char v[16];
        value_text(it, v, sizeof v);
        if (v[0]) {
            char b[24];
            snprintf(b, sizeof b, r == row ? "<%s>" : " %s ", v);
            put_text(MW - 10 - text_w(b, 1), y + (row_sy() == 1 ? 1 : 0), 1, row_sy(), b, C_VALUE);
        }
    }
    int fy = MH - 34;
    fill(8, fy - 4, MW - 16, 1, C_FRAME);
    if (confirm == IT_EXIT + 1) {
        put_text(10, fy, 1, 1, port_quiet ? "A: leave the game" : "A: leave the game, log saved", C_WARN);   /* (30 characters fit in one line) */
        put_text(10, fy + 10, 1, 1, "B: cancel", C_DIM);
    } else if (confirm == IT_EXPORT + 1) {
        put_text(10, fy, 1, 1, "A: write 3ds/ctw_save/ctw.sav", C_WARN);
        put_text(10, fy + 10, 1, 1, "B: cancel", C_DIM);
    } else if (confirm == IT_IMPORT + 1) {
        put_text(10, fy, 1, 1, "A: replace save, game stops", C_WARN);
        put_text(10, fy + 10, 1, 1, "B: cancel", C_DIM);
    } else if (status[0][0]) {
        put_text(10, fy, 1, 1, status[0], C_VALUE);
        put_text(10, fy + 10, 1, 1, status[1], C_VALUE);
        put_text(10, fy + 22, 1, 1, "L/R page, A change, B back", C_DIM);
    } else {
        put_text(10, fy, 1, 1, it_hint[sel][0], C_VALUE);
        put_text(10, fy + 10, 1, 1, it_hint[sel][1], C_VALUE);
        put_text(10, fy + 22, 1, 1, "L/R page, A change, B back", C_DIM);
    }
    if (render_forced() || music_extras() < 0 || hdcars_models() < 0)
        put_text(MW - 10 - text_w("*file", 1), 8, 1, 1, "*file", C_DIM);   /* a switch file wins */
    port_barrier();
    menu_version++;
    LightLock_Unlock(&pix_lock);
}

const u32 *menu_pixels_lock(u32 *version)
{
    LightLock_Lock(&pix_lock);
    *version = menu_version;
    return pix;
}

void menu_pixels_unlock(void)
{
    LightLock_Unlock(&pix_lock);
}

/* ---- input ------------------------------------------------------------------------------------------------ */
static void change(int it, int dir)
{
    switch (it) {
    case IT_STRENGTH: {
        int i = nearest(st_max_opt, 5, port_set.st_max) + dir;
        if (i < 0 || i > 4)
            return;
        port_set.st_max = st_max_opt[i];
        port_event("menu: 3D strength %.2f\n", (double)port_set.st_max);
        break;
    }
    case IT_POP: {
        int i = nearest(st_pop_opt, 3, port_set.st_pop) + dir;
        if (i < 0 || i > 2)
            return;
        port_set.st_pop = st_pop_opt[i];
        port_event("menu: pop-out %s (%.3f)\n", st_pop_name[i], (double)port_set.st_pop);
        break;
    }
    case IT_FILTER2D: {
        int i = port_set.filter2d + dir;
        if (i < 0 || i > 2)
            return;
        port_set.filter2d = i;
        port_event("menu: 2D filter %s%s\n", f2d_name[i], render_forced() & 64 ? " (filter2d.txt keeps its mode)" : "");
        break;
    }
    case IT_NEARFADE: {
        int i = port_set.nearfade + dir;
        if (i < 0 || i > 2)
            return;
        port_set.nearfade = i;
        port_event("menu: near objects %s%s\n", nf_name[i], render_forced() & 128 ? " (nearfade.txt keeps its mode)" : "");
        break;
    }
    case IT_CONVMODE:
        port_set.convmode = (port_set.convmode + 1) & 3;   /* A / right steps up and wraps round */
        port_event("menu: screen plane %s%s\n", cm_name[port_set.convmode],
                   render_forced() & 512 ? " (convmode.txt keeps its setting)" : "");
        break;
    case IT_POPLIMIT:
        port_set.poplimit = !port_set.poplimit;
        port_event("menu: pop-out limit %s%s\n", port_set.poplimit ? "on (11 px per eye)" : "off",
                   render_forced() & 256 ? " (poplimit.txt keeps its setting)" : "");
        break;
    case IT_TEXSMOOTH:
        port_set.texsmooth = !port_set.texsmooth;
        port_event("menu: smooth textures %s%s\n", port_set.texsmooth ? "on" : "off",
                   render_forced() & 16 ? " (notexsmooth.txt keeps it off)" : "");
        break;
    case IT_HDCARS:
        port_set.hdcars = !port_set.hdcars;
        port_event("menu: PSP cars %s%s\n", port_set.hdcars ? "on" : "off",
                   hdcars_models() < 0 ? " (nohdcars.txt keeps them off)" : hdcars_models() == 0 ? " (no hdcars.bin)" : "");
        break;
    case IT_WIDE:
        port_set.wide = !port_set.wide;
        port_event("menu: wide screen %s%s\n", port_set.wide ? "on" : "off",
                   render_forced() & 1 ? " (nowide.txt keeps it off)" : "");
        break;
    case IT_CSTICK:
        port_set.cstick_cam = (port_set.cstick_cam + (dir < 0 ? 3 : 1)) % 4;      /* off -> peek -> lock -> lock+sync */
        port_event("menu: C-stick camera %s\n", cam_name[port_set.cstick_cam & 3]);
        break;
    case IT_DRIVEBY:
        port_set.driveby = !port_set.driveby;
        port_event("menu: car shooting %s\n", port_set.driveby ? "L left window, R right window, A = the car's R (manual windows)" : "the game's own (auto drive-by on A)");
        break;
    case IT_CAMSPEED: {
        int t = (int)(port_set.cam_speed * 10.f + 0.5f) + dir;
        if (t < 1 || t > 20)
            return;
        port_set.cam_speed = (float)t / 10.f;
        port_event("menu: camera speed %.1f\n", (double)port_set.cam_speed);
        break;
    }
    case IT_AIMSPEED: {
        int t = (int)(port_set.aim_speed * 10.f + 0.5f) + dir;
        if (t < 1 || t > 20)
            return;
        port_set.aim_speed = (float)t / 10.f;
        port_event("menu: aim speed %.1f\n", (double)port_set.aim_speed);
        break;
    }
    case IT_FREEAIM:
        port_set.freeaim = !port_set.freeaim;
        port_event("menu: free aim on ZR %s\n", port_set.freeaim ? "on" : "off");
        break;
    case IT_WALK:
        port_set.walk360 = !port_set.walk360;
        port_event("menu: walking %s\n", port_set.walk360 ? "360 degrees (circle pad)" : "8 ways (as on the DS)");
        break;
    case IT_XRADIO:
        port_set.xradio = !port_set.xradio;
        port_event("menu: extra radio stations %s (%d of them)\n", port_set.xradio ? "on" : "off", music_extras());
        break;
    default:
        return;
    }
}

void menu_open(void)
{
    if (!lock_ready) {
        LightLock_Init(&pix_lock);
        lock_ready = 1;
    }
    at_open = port_set;
    confirm = 0;
    status[0][0] = status[1][0] = 0;
    if (row >= page_n(page) || sel == IT_EXIT || sel == IT_BACK)
        row = 0;                                     /* the selection is kept, but never on the way out */
    redraw();
    menu_visible = 1;
    port_barrier();
    port_event("menu: opened, game paused at frame %lu\n", port.frames);
}

int menu_input(u32 down, u32 held, int touched, u32 tx, u32 ty)
{
    /* test44: a bug mark's pictures, once the render thread has them; test47 (console test44: after a mark the menu
     * stayed open with the game paused and it looked frozen): then the menu closes by itself */
    int saved = render_bug_save();
    if (mark_close && (saved || ++mark_close > 120)) {
        mark_close = 0;
        port_event("menu: closed after the bug mark%s\n", saved ? "" : " (pictures not ready in 2 s)");
        return MENU_CLOSE;
    }
    int r = MENU_STAY, dirty = 0;
    if ((down & (KEY_ZL | KEY_ZR)) && (held & (KEY_ZL | KEY_ZR)) == (KEY_ZL | KEY_ZR))
        return MENU_CLOSE;
    if (touched) {
        if ((int)ty >= 22 && (int)ty < 39) {         /* a tab */
            int p = 0, x, w;
            for (; p < NPAGES; p++) {
                tab_span(p, &x, &w);
                if ((int)tx >= x && (int)tx < x + w)
                    break;
            }
            if (p < NPAGES && p != page) {
                page = p;
                row = 0;
                confirm = 0;
                redraw();
            }
            return MENU_STAY;
        }
        int hit = -1;                                /* a row: select it and do what A does */
        for (int r = 0; r < page_n(page); r++)
            if ((int)ty >= row_y(r) - 1 && (int)ty < row_y(r) + row_h() - 1 && tx >= 4 && tx < MW - 4)
                hit = r;
        if (hit >= 0) {
            if (hit != row)
                confirm = 0;
            row = hit;
            down |= KEY_A;
            dirty = 1;
        }
    }
    if (confirm) {
        if (down & KEY_A) {
            int it = confirm - 1;
            confirm = 0;
            if (it == IT_EXIT)
                return MENU_EXIT;
            const char *why;
            if (it == IT_EXPORT) {
                char msg[32];
                why = port_save_export(msg, sizeof msg);
                snprintf(status[0], sizeof status[0], "%s", why ? "Export failed:" : "Export done.");
                snprintf(status[1], sizeof status[1], "%s", why ? why : msg);
                port_event("menu: save export %s%s\n", why ? "failed: " : "done", why ? why : "");
            } else {
                why = port_save_import();
                port_event("menu: save import %s%s\n", why ? "failed: " : "done, the game stops", why ? why : "");
                if (!why) {
                    stop_why = "Save imported from 3ds/ctw_save.\nStart the game again to play it.";
                    return MENU_EXIT;
                }
                snprintf(status[0], sizeof status[0], "Import failed:");
                snprintf(status[1], sizeof status[1], "%s", why);
            }
            redraw();
            return MENU_STAY;
        }
        if (down & (KEY_B | KEY_DUP | KEY_DDOWN | KEY_DLEFT | KEY_DRIGHT)) {
            confirm = 0;
            redraw();
        }
        return MENU_STAY;
    }
    if (down & KEY_B)
        return MENU_CLOSE;
    if (down & (KEY_L | KEY_R)) {                    /* the page */
        page = (page + (down & KEY_R ? 1 : NPAGES - 1)) % NPAGES;
        row = 0;
        status[0][0] = status[1][0] = 0;
        dirty = 1;
    }
    if (down & KEY_DUP) {
        row = (row + page_n(page) - 1) % page_n(page);
        dirty = 1;
    }
    if (down & KEY_DDOWN) {
        row = (row + 1) % page_n(page);
        dirty = 1;
    }
    if (down & (KEY_DLEFT | KEY_DRIGHT)) {
        change(sel, down & KEY_DRIGHT ? 1 : -1);
        dirty = 1;
    }
    if (down & KEY_A) {
        if (sel == IT_BACK)
            r = MENU_CLOSE;
        else if (sel == IT_MARK) {
            rt_bug_mark(++marks);
            render_bug_shot(marks);
            port_event("menu: bug mark #%d\n", marks);
            mark_close = 1;
        } else if (sel == IT_EXIT || sel == IT_EXPORT || sel == IT_IMPORT) {
            confirm = sel + 1;
            status[0][0] = status[1][0] = 0;
            port_event("menu: %s? (A again to confirm)\n", it_label[sel]);
        } else if (sel == IT_FILTER2D) {
            change(sel, port_set.filter2d == 2 ? -2 : 1);   /* A steps up and wraps round */
        } else if (sel == IT_NEARFADE) {
            change(sel, port_set.nearfade == 2 ? -2 : 1);
        } else if (sel == IT_STRENGTH || sel == IT_POP) {
            int was = sel == IT_STRENGTH ? nearest(st_max_opt, 5, port_set.st_max) : nearest(st_pop_opt, 3, port_set.st_pop);
            int last = sel == IT_STRENGTH ? 4 : 2;
            change(sel, was == last ? -last : 1);   /* A steps up and wraps round */
        } else
            change(sel, 1);
        dirty = 1;
    }
    if (dirty && r == MENU_STAY)
        redraw();
    return r;
}

void menu_close(void)
{
    menu_visible = 0;
    port_barrier();
    int changed = at_open.st_max != port_set.st_max || at_open.st_pop != port_set.st_pop ||
                  at_open.wide != port_set.wide || at_open.cstick_cam != port_set.cstick_cam ||
                  at_open.xradio != port_set.xradio || at_open.walk360 != port_set.walk360 ||
                  at_open.driveby != port_set.driveby || at_open.cam_speed != port_set.cam_speed ||
                  at_open.freeaim != port_set.freeaim || at_open.aim_speed != port_set.aim_speed ||
                  at_open.texsmooth != port_set.texsmooth || at_open.filter2d != port_set.filter2d ||
#if PORT_ST_EXPERIMENTS
                  at_open.nearfade != port_set.nearfade || at_open.poplimit != port_set.poplimit || at_open.convmode != port_set.convmode ||
#endif
                  at_open.hdcars != port_set.hdcars;
    int saved = changed && settings_save();       /* (the game is still paused: the card write costs it nothing) */
    port_event("menu: closed at frame %lu; settings %s%s%s\n", port.frames,
               !changed ? "unchanged" : saved ? "saved to " : "NOT saved (write failed)", changed && saved ? port_save_dir : "",
               changed && saved ? "/settings.txt" : "");
}
