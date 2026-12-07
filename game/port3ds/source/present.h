/* present.h - showing finished pictures at a planned VBlank (present.c) */
#ifndef PRESENT_H
#define PRESENT_H
#include <3ds.h>

int present_init(void);                 /* after the self-tests; 1 = on */
void present_stop(void);                /* before the screens go back to the text console */
u32 present_vblanks(void);              /* VBlanks counted so far */
void present_vblank(void);
void present_suspend(void);           /* test36: HOME menu / sleep - show nothing */
void present_resume(void);            /* ... back: the queued pictures are dropped */              /* GSP thread, at every top-screen VBlank */
int present_begin(u32 trig, u32 screens);   /* render thread, before C3D_FrameEnd: screens 1 top, 2 bottom */
const u8 *present_last(gfxScreen_t screen, gfx3dSide_t side);
void present_stats(char *out, u32 size);
extern volatile int present_splash_hold;     /* splash.c: drop libctru swaps while the boot screen is up */
extern volatile u32 present_splash_skipped;  /* how many were dropped */

#endif
