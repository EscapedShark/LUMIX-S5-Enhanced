#pragma once
/* 原厂绘制任务每次交换画面之前，把菜单画到表面上。 */
#include "clock.h"
#include "defs.h"

/* 这次交换之后表面上是什么。TORN：驱动没能完整画出菜单，表面上可能留有残片。 */
typedef enum { DREW_NOTHING, DREW_TORN, DREW_MENU } Drew;

enum { SIZE_SMALL, SIZE_ASSUMED, SIZE_KNOWN };  /* 太小；有一边是默认值；两边都由 EGL 给出 */
int surface_size(uint32_t display, uint32_t surface, int32_t *w, int32_t *h);

Lock *overlay_lock(void);               /* 画布同一时间只属于一帧 */
uint32_t overlay_scene(void);           /* 画面编号，内容变一次加一 */
bool overlay_current(void);             /* 屏幕上的就是当前状态 */
uint32_t overlay_seen_ms(void);         /* 当前状态在屏幕上多久了；还没上屏为 0 */
bool overlay_aged(void);                /* 没有新的输入，但画面该更新了：短消息到时、换了显示屏 */
bool overlay_repeated(void);            /* 菜单在这一帧开始后关了，画的是之前的内容 */
bool overlay_size(int32_t *w, int32_t *h);      /* 最近一次菜单画面的大小；没有画过为 false */
void overlay_restarted(void);
