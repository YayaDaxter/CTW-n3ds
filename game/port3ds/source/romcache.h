/* romcache.h - ROM reads through a block cache with read-ahead (romcache.c) */
#ifndef ROMCACHE_H
#define ROMCACHE_H
#include <3ds.h>
#include <stdio.h>

int romcache_init(FILE *rom, const char *path);  /* 1 = cache on */
void romcache_exit(void);
int romcache_read(u32 src, void *dst, u32 len);  /* 0 = not done, read directly */
void romcache_stats(char *out, u32 size);
u32 romcache_card_count(void);                   /* game thread: its card requests / waits for the loader so far */
int romcache_loader_card(u32 *n);                /* 1 = the loader is at the card now; *n = its requests so far */

#endif
