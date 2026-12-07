/* radioicon.h - the icons of the extra radio stations on the in-car HUD (test30, radioicon.c) */
#ifndef RADIOICON_H
#define RADIOICON_H
#include <3ds.h>

void ricon_init(void);               /* render_init: switches, PORT_DIR/audio/iconNN.bin */
void ricon_note(void);               /* game thread, right after hw_snapshot(): the HUD's icon sprite and the station */
void ricon_before(void);             /* the job of engine B, before c2d_render(1): which OAM entries to hide */
void ricon_after(u32 *plane);        /* ... after c2d_render(1), before plane_scan(2): our icon onto the plane */
void ricon_stats(char *out, u32 size);

#endif
