/* hdcars.h - PSP car models in place of the DS ones (hdcars.c) */
#ifndef HDCARS_H
#define HDCARS_H
#include <3ds.h>

void hdcars_init(void);             /* after the settings: load sdmc:/3ds/ctw/hdcars.bin, else romfs:/hdcars.bin */
int hdcars_models(void);            /* -1 nohdcars.txt, 0 no pack, else the models loaded */
const u8 *hdcars_atlas(u32 id);     /* atlas id (1-based) -> 128x128 I4 texels, NULL = none (render.c) */
/* game thread, pal_gx_fifo_block: a block of a display list sent by DMA.  0 = feed it as it is; 1 = feed
 * (*words, *count) instead and then tail[0..*ntail-1]; -1 = drop it (the rest of a replaced list) */
int hdcars_block(const u32 **words, u32 *count, u32 *tail, u32 *ntail);
void hdcars_swap(void);             /* game thread: a SWAP_BUFFERS port write (a 3D frame ends) */
void hdcars_stats(char *out, u32 size);   /* once a second: "hd X.Y/frame max M skipped S" */

#endif
