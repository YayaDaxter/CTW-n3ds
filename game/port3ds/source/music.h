/* music.h - the PSP recordings in place of the DS music streams (music.c) */
#ifndef MUSIC_H
#define MUSIC_H
#include <3ds.h>

int music_init(void);               /* after ndspInit: which files exist; 0 = none (the DS streams play) */
int music_start_thread(void);
void music_exit(void);
int music_update(int stream_on, u32 starts, s32 gl, s32 gr);   /* sound thread; 1 = mute DS channel 0 */
void music_stats(char *out, u32 size);
int music_radio_step(int dir, u32 index, u32 vehicle);   /* game thread: a station button; 1 = handled here */
int music_extras(void);             /* extra radio stations loaded (a30..); -1 = noxradio.txt */
void music_pause(int on);           /* game thread, the port menu: hold / go on with channels 1 and 2 */
int music_extra_selected(void);    /* any thread: file number 30..49 of the extra station selected in the player's car, 0 */
int music_vehicle_radio(u32 veh, u32 model, u32 cur, int pending);   /* game thread, test33: byte for the car, -1 */
int music_card(u32 *n);             /* 1 = the music thread is at the card now; *n = its card requests so far */
/* (rt_3ds.c) an event line: to trace.txt and, with the frame number, to log.txt - the short log keeps these */
void port_event(const char *fmt, ...) __attribute__((format(printf, 1, 2)));

#endif
