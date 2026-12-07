/* render.h - drawing the DS screens with citro3d (render.c) */
#ifndef RENDER_H
#define RENDER_H

int render_init(void);          /* 1 = ok; after this the console framebuffer is no longer shown */
int render_frame(void);         /* a DS frame boundary: draw both screens (or hand them to the render thread);
                                   0 = the GPU or the render thread is stuck */
/* draw 'frames' frames and wait for them; use_ds 0 = before the DS memory exists (test pattern); 1 = ok */
int render_selftest(const char *name, int frames, int use_ds);
void render_gpu_dump(const char *why);
extern int render_gpu_stuck;
int render_gpu_tests(void);     /* start-up probes of the real GPU (trace.txt); 1 = the frame path is usable */
extern int render_bottom_gpu;
void render_vram_changed(void); /* VRAMCNT changed: textures must be re-checked */
void render_fini(void);
void render_thread_start(void); /* after the self-tests: draw on a second core when there is one (New 3DS) */
int render_thread_stop(void);   /* before render_fini; 0 = a frame is stuck in the GPU, do not shut it down */
const char *render_failure(void);   /* why render_frame() returned 0 */
void render_stats(char *out, u32 size);
void render_late(void);         /* game thread, end of its frame: start a picture a busy VBlank had to leave */
void render_pace_stats(char *out, u32 size);   /* per-stage averages since the last call (for the log) */
/* which settings of the menu a switch file fixes (render_init): 1 nowide.txt, 2 stereo.txt strength, 4 stereo.txt
 * pop-out, 8 nostereo29.txt (the test28 rule: neither is used) */
int render_forced(void);
void render_xhair(int on, float x, float y, float w);
int render_bug_save(void);          /* (the mark number when files were written now, else 0) */         /* test44: the menu loop writes the copies taken by the render thread */
void render_bug_shot(int n);       /* test42: save the top screen and the over plane as bugN_* on the SD card */
int render_park(u32 ms);          /* test36: HOME / sleep - wait for the picture in progress; 1 = idle */
void render_resume(void);         /* ... back */   /* test35: the free-aim crosshair (DS clip space) */

#endif
