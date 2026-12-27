#pragma once
/* 菜单的排版。画面和触摸命中用同一套尺寸。 */
#include "ui.h"

/* 一帧画面的全部内容，绘制任务自己的一份拷贝。只含字节，可以整块比较。 */
typedef struct {
    uint8_t view, page, cursor, top;
    uint8_t notice, lines, evf, missing, active, unsaved, save_failed;
    uint8_t spare;                      /* 已存到另一张卡 */
    uint8_t recording;                  /* 录像中按过保存或改过设置。不看此刻是不是在录像：录像开始时画面不会重画 */
    uint8_t later;                      /* 正在录像，改动要等停止后生效 */
    uint8_t whole;                      /* 打开的都生效了 */
    uint8_t lut_idle;                   /* 画面上没有套 LUT，是为什么 */
    uint8_t lut_always_full;            /* LUT 强度不起作用 */
    uint8_t plain;                      /* 按住 DISP 开的机，这一次一项都不打开 */
    uint8_t slot;                       /* 程序所在的卡槽，1 或 2 */
    uint8_t doubled;                    /* 屏幕把每一行重复一次，画面要纵向压一半 */
    Settings settings;
    uint8_t refused[SETTING_COUNT];     /* 这一项打开了，但没能生效 */
} Scene;
_Static_assert(sizeof(Scene) == 20 + sizeof(Settings) + SETTING_COUNT, "不能有填充字节");

/* 在 w x h 的画面里排版，记录到画布。 */
void menu_draw(const Scene *scene, int32_t w, int32_t h);
int32_t menu_rows(int32_t h);           /* 一页能放下几行 */
/* 列表从第几行开始显示：尽量不动 top，但光标总要看得见，末尾也不留空行。 */
int32_t menu_first(int32_t top, int32_t cursor, int32_t rows, int32_t count);

enum { HIT_NOTHING, HIT_PAGE, HIT_LABEL, HIT_LESS, HIT_VALUE, HIT_MORE, HIT_HELP, HIT_EXIT, HIT_CONFIRM, HIT_CANCEL, HIT_BACK };
typedef struct {
    uint8_t what, index;                /* index：页或行 */
} Hit;
Hit menu_hit(int32_t w, int32_t h, int32_t x, int32_t y);
int32_t menu_row_at(int32_t h, int32_t y);  /* 这个高度是列表的第几行；不在任何一行上时为 -1 */
int32_t menu_row_height(int32_t h);
bool row_adjustable(const Row *row);    /* 左右可以换取值 */
