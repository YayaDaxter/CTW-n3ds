/* sound.h - the DS sound driver of the port (sound.c) */
#ifndef SOUND_H
#define SOUND_H
#include <3ds.h>

void snd_init(void);                 /* tables, DSP output and the audio thread (silent driver without a DSP) */
void snd_exit(void);
void snd_fifo(u32 word);             /* a word the game wrote to the inter-processor FIFO */
int snd_alarm_take(u32 *arg);        /* a sound alarm that is due: the argument for the game's handler */
void snd_frame(void);                /* once per DS frame, game thread */
void snd_stats(char *out, u32 size);
void snd_pause(int on);              /* game thread, the port menu: hold / go on with all sound (NDSP channels 0..2) */

#endif
