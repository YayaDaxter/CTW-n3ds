/* splash.h - the boot screen: the game's briefcase picture on both screens until the game starts (splash.c) */
#ifndef SPLASH_H
#define SPLASH_H
#include <3ds.h>

extern int splash_on;                   /* the screens show the splash (no text console, no swaps) */
extern u32 splash_bytes;                /* size of romfs:/splash.bin once loaded */
extern char splash_why[];               /* why splash_show returned 0 ("" = it did not) */

int splash_show(int picture);           /* the briefcase (1) or black (0) into both buffers of both screens; 1 = shown */
void splash_release(void);              /* before present_init: trace that it held, give the swaps back */
void splash_drop(void);                 /* an early error: the text console takes the top screen over */

#endif
