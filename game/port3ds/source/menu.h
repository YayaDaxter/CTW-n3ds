/* menu.h - the port's own menu on ZL+ZR (menu.c): settings of the port while the game is paused */
#ifndef MENU_H
#define MENU_H
#include <3ds.h>

enum { MENU_STAY = 0, MENU_CLOSE, MENU_EXIT };

void menu_settings_load(void);     /* main.c, before render_init: PORT_DIR/settings.txt into port_set */
int menu_enabled(void);            /* 0 = nomenu.txt: ZL+ZR stops the game at once, as until test29 */
/* game thread, the pause loop of rt_3ds.c */
void menu_open(void);
/* one VBlank of input: keys newly pressed / held (3DS HID bits), a new stylus touch at DS coordinates */
int menu_input(u32 down, u32 held, int touched, u32 tx, u32 ty);
void menu_close(void);             /* settings.txt is written when something changed */
const char *menu_stop_reason(void);   /* the stop screen's reason after MENU_EXIT (a save import says so) */
/* render side (render.c, the render thread): the 256x192 RGBA picture of the menu (as the DS planes: u32
 * A<<24 | B<<16 | G<<8 | R, row 0 at the top) */
extern volatile int menu_visible;  /* the menu is open: its picture goes over the bottom screen */
extern volatile u32 menu_version;  /* counts up with every new picture */
const u32 *menu_pixels_lock(u32 *version);
void menu_pixels_unlock(void);

#endif
