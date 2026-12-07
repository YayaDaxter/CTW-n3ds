/* splash.c - the boot screen (test33): the game's own briefcase picture (romfs:/splash.bin, made from the user's
 * ROM by builder/ctw.py splash) on both screens from the first moment until the game starts, instead of the text
 * console.
 *
 * The picture goes into BOTH libctru framebuffers of each screen (draw the back buffer, swap, draw the other), so
 * whichever is shown holds it.  While splash_on, present.c drops citro3d's libctru swaps (present_splash_hold):
 * the GPU probes and self-tests still render and display-transfer into the back buffer, which is never shown, and
 * the front buffer keeps the picture - the probes' event counts are those of a run without the splash.
 * Top screen: centred, mono (3D off).  Bottom: the picture at +32,+24 as on the DS.
 * The user after test33: the picture is for the CIA's HOME menu banner, and the game should start like a game - no
 * text, no GPU test patterns.  So by default the same mechanism holds plain BLACK screens until the game's first
 * picture (splash_show(0)); splash.txt shows the briefcase instead; nosplash.txt = the text console as until test32.
 * Any early error still brings the text console (splash_drop).  splashdump.txt: PPMs of the shown pictures (splash_top.ppm,
 * splash_bot.ppm when drawn; *_end.ppm when released) on the SD card.
 * splash.bin is made from the game's data: private, like ctw_prep.bin. */
#include <3ds.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "port.h"
#include "present.h"
#include "splash.h"

#define SPL_W 256
#define SPL_H 192
#define SPL_HEAD 16

int splash_on;
u32 splash_bytes;
char splash_why[96];                    /* why splash_show said no (main.c's trace line; log.txt starts with the build) */
static u8 *spl_pix;                     /* SPL_W x SPL_H palette indices, rows from the top */
static u8 spl_bgr[256][3];              /* the palette as the framebuffer stores it: B, G, R */
static u8 *shown[2];                    /* the buffers on screen after the last splash_show: top (left), bottom */
static u32 shown_crc[2];
static int dump_on;

static u32 crc32(const u8 *p, u32 n)
{
    static u32 tab[256];
    if (!tab[1])
        for (u32 i = 0; i < 256; i++) {
            u32 c = i;
            for (int k = 0; k < 8; k++)
                c = c & 1 ? 0xEDB88320u ^ (c >> 1) : c >> 1;
            tab[i] = c;
        }
    u32 c = ~0u;
    while (n--)
        c = tab[(c ^ *p++) & 0xFF] ^ (c >> 8);
    return ~c;
}

static int load(void)
{
    if (spl_pix)
        return 1;
    FILE *f = fopen("romfs:/splash.bin", "rb");
    if (!f) {
        snprintf(splash_why, sizeof splash_why, "romfs:/splash.bin missing");
        return 0;
    }
    u8 head[SPL_HEAD];
    u32 body_n = 512 + SPL_W * SPL_H;
    u8 *body = malloc(body_n);
    int ok = body && fread(head, 1, sizeof head, f) == sizeof head && fread(body, 1, body_n, f) == body_n;
    fclose(f);
    u32 ver = 0, crc = 0;
    u16 w = 0, h = 0;
    if (ok) {
        memcpy(&ver, head + 4, 4);
        memcpy(&w, head + 8, 2);
        memcpy(&h, head + 10, 2);
        memcpy(&crc, head + 12, 4);
        ok = memcmp(head, "CTWS", 4) == 0 && ver == 1 && w == SPL_W && h == SPL_H && crc32(body, body_n) == crc;
    }
    if (!ok) {
        snprintf(splash_why, sizeof splash_why, "romfs:/splash.bin unreadable or not version 1 %ux%u", w, h);
        free(body);
        return 0;
    }
    for (int i = 0; i < 256; i++) {
        u16 c = (u16)(body[2 * i] | body[2 * i + 1] << 8);   /* BGR555 */
        u8 r = c & 31, g = c >> 5 & 31, b = c >> 10 & 31;
        spl_bgr[i][0] = (u8)(b << 3 | b >> 2);
        spl_bgr[i][1] = (u8)(g << 3 | g >> 2);
        spl_bgr[i][2] = (u8)(r << 3 | r >> 2);
    }
    spl_pix = body + 512;                                   /* (the block stays for the redraw after render_init) */
    splash_bytes = SPL_HEAD + body_n;
    dump_on = port_switch_off("splashdump.txt");
    return 1;
}

/* a BGR8 framebuffer is column-major: screen x selects a 240-pixel column, stored from the bottom row up */
static int spl_blank;                   /* this splash is plain black (the default boot) */

static void draw(u8 *fb, int scr_w, int x0, int y0)
{
    memset(fb, 0, (u32)scr_w * 240 * 3);
    if (spl_blank)
        return;
    for (int x = 0; x < SPL_W; x++) {
        u8 *col = fb + (u32)(x0 + x) * 240 * 3;
        for (int y = 0; y < SPL_H; y++) {
            const u8 *c = spl_bgr[spl_pix[y * SPL_W + x]];
            u8 *p = col + (u32)(239 - (y0 + y)) * 3;
            p[0] = c[0];
            p[1] = c[1];
            p[2] = c[2];
        }
    }
}

static void dump(const u8 *fb, int scr_w, const char *name)
{
    char path[64];
    snprintf(path, sizeof path, PORT_DIR "/%s", name);
    FILE *f = fopen(path, "wb");
    if (!f)
        return;
    fprintf(f, "P6\n%d 240\n255\n", scr_w);
    static u8 row[400 * 3];
    for (int y = 0; y < 240; y++) {
        for (int x = 0; x < scr_w; x++) {
            const u8 *p = fb + ((u32)x * 240 + (u32)(239 - y)) * 3;
            row[3 * x] = p[2];
            row[3 * x + 1] = p[1];
            row[3 * x + 2] = p[0];
        }
        fwrite(row, 3, (size_t)scr_w, f);
    }
    fclose(f);
}

int splash_show(int picture)
{
    spl_blank = !picture;
    if (picture && !load())
        return 0;
    if (gfxGetScreenFormat(GFX_TOP) != GSP_BGR8_OES || gfxGetScreenFormat(GFX_BOTTOM) != GSP_BGR8_OES) {
        snprintf(splash_why, sizeof splash_why, "the screens are not BGR8");
        return 0;
    }
    static u8 *pair[2];                /* the top screen's two buffers when last drawn */
    u8 *old0 = pair[0], *old1 = pair[1];
    present_splash_hold = 0;           /* (our own swap below is a real one in any case: gfxSwapBuffers is libctru's) */
    for (int k = 0; k < 2; k++) {
        u8 *top = gfxGetFramebuffer(GFX_TOP, GFX_LEFT, NULL, NULL);
        u8 *bot = gfxGetFramebuffer(GFX_BOTTOM, GFX_LEFT, NULL, NULL);
        pair[k] = top;
        draw(top, 400, (400 - SPL_W) / 2, (240 - SPL_H) / 2);
        draw(bot, 320, (320 - SPL_W) / 2, (240 - SPL_H) / 2);
        gfxFlushBuffers();
        if (k == 0) {                  /* this pair goes on screen; the other pair is drawn next */
            shown[0] = top;
            shown[1] = bot;
            gfxSwapBuffers();
            gspWaitForVBlank();
        }
    }
    shown_crc[0] = crc32(shown[0], 400 * 240 * 3);
    shown_crc[1] = crc32(shown[1], 320 * 240 * 3);
    if (old0)
        port_trace("splash: drawn again after graphics setup (top framebuffers %s)\n",
                   (old0 == pair[0] && old1 == pair[1]) || (old0 == pair[1] && old1 == pair[0]) ? "kept" : "moved");
    else if (dump_on && picture) {
        dump(shown[0], 400, "splash_top.ppm");
        dump(shown[1], 320, "splash_bot.ppm");
    }
    splash_on = 1;
    present_splash_hold = 1;
    return 1;
}

/* the picture block is not needed once the swaps are given back (49 KB) */
static void unload(void)
{
    if (spl_pix)
        free(spl_pix - 512);
    spl_pix = NULL;
}

void splash_release(void)
{
    if (!splash_on)
        return;
    /* the GPU writes behind the CPU's cache: drop stale lines, so the check reads what the screen shows */
    GSPGPU_InvalidateDataCache(shown[0], 400 * 240 * 3);
    GSPGPU_InvalidateDataCache(shown[1], 320 * 240 * 3);
    u32 c0 = crc32(shown[0], 400 * 240 * 3), c1 = crc32(shown[1], 320 * 240 * 3);
    if (dump_on) {
        dump(shown[0], 400, "splash_top_end.ppm");
        dump(shown[1], 320, "splash_bot_end.ppm");
    }
    present_splash_hold = 0;
    splash_on = 0;
    port_trace("splash: held through self-tests (%lu libctru swaps skipped; shown picture %s, CRC32 %08lX %08lX)\n",
               present_splash_skipped, c0 == shown_crc[0] && c1 == shown_crc[1] ? "unchanged" : "CHANGED", c0, c1);
    unload();
}

void splash_drop(void)
{
    present_splash_hold = 0;
    splash_on = 0;
    unload();
}
