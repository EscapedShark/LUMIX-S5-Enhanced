#pragma once
/* 全屏画面。
 *
 * 一帧先记录成一串矩形和文字，与上一帧比较，只重画变了的地方，存进一张常驻的图里，
 * 再把整张图贴到屏幕表面。图形内存不够时改为分条直接画到表面。
 * 只在原厂绘制任务里、画面交换之前使用。 */
#include "defs.h"

#define RGB(r, g, b) ((uint16_t)(((r) & 0xF8) << 8 | ((g) & 0xFC) << 3 | (b) >> 3))
enum {
    INK_BACK = RGB(10, 12, 14), INK_PANEL = RGB(26, 28, 30), INK_LINE = RGB(64, 68, 72),
    INK_TEXT = RGB(244, 245, 246), INK_DIM = RGB(174, 180, 184), INK_ALERT = RGB(242, 72, 72),
};
enum { TEXT_HEIGHT = 44 };      /* 一行字占多高 */

void canvas_begin(int32_t w, int32_t h);
void canvas_rect(int32_t x, int32_t y, int32_t w, int32_t h, uint16_t ink);
void canvas_text(int32_t x, int32_t y, const char *utf8, uint16_t ink);
int32_t text_width(const char *utf8);
const char *text_next(const char *utf8, uint32_t *code);    /* 取一个字，返回下一个字的位置 */

/* 画到表面。surface 比画面大的部分填背景色。返回 false：原厂图形驱动没能完整画出来。
 * half：屏幕只显示表面的上半，每一行重复一次。画面照旧画好，每两行平均成一行，放在上半。 */
bool canvas_show(int32_t surface_w, int32_t surface_h, bool half);

/* 内容没变，把上一帧再贴一次。返回 false：贴不了，要重新画。 */
bool canvas_repeat(int32_t surface_w, int32_t surface_h);

void canvas_release(void);      /* 菜单关了，把图形内存还给原厂界面 */
void canvas_restarted(void);    /* 新的一次开机：图属于上一次开机，忘掉它 */
