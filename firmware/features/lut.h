#pragma once
/* LUT：给照片、录像和取景画面套上同一套颜色。choice 是设置文件里的编号，0 是还没有选；菜单里的次序另有一张表。 */
#include "catalog_types.h"
#include "defs.h"

void lut_start(uint8_t drive);      /* 载入程序、或重新读取设置时：读存储卡上的 LUT 文件 */
bool lut_unfinished(void);          /* 上次读到一半就关机了，要再读一次 */
void lut_prepare(void);             /* 对账之前：按当前设置算好要写进硬件的数据 */
bool lut_missing(void);             /* 开关开着，选的 LUT 却不在存储卡上 */
/* 按菜单里现在的选择，画面为什么不会套上 LUT。LUT_FITS 为已经套上，或者录完就会套上。前三种是用户自己没有打开、没有选、
 * 按 Fn 停下的，不算出问题。 */
enum { LUT_FITS, LUT_SWITCHED_OFF, LUT_NOT_CHOSEN, LUT_PAUSED, LUT_WANTS_VLOG, LUT_NOT_FOR_VLOG, LUT_NOT_FOR_HLG, LUT_FILTER, LUT_GONE, LUT_REASONS };
static inline bool lut_trouble(uint8_t idle) { return idle >= LUT_WANTS_VLOG; }
uint8_t lut_idle(void);
bool lut_always_full(void);         /* 选的是给 V-Log 做的 LUT，强度不起作用 */
typedef struct {
    const Words *name;
    uint32_t at, of;                /* 这一组有 of 个，现在是第 at 个；of 为 0：还没有选 */
} LutPlace;
LutPlace lut_place(uint8_t choice);
uint8_t lut_step(uint8_t choice, int32_t step); /* 菜单里的下一个，step 为负是上一个。跳过“未选”和卡上没有的 */
uint8_t lut_next_series(uint8_t choice);    /* 下一组的第一个，最后一组之后回到第一组 */
/* 卡上 LUT 的名称，最多 room 个字节，含结尾。没有名称时返回 false。 */
bool lut_name(uint8_t choice, char *to, uint32_t room);
enum { FN_LUT_SELECT = 0xE7 };       /* Fn 键能设的功能里，“LUT选择”的编号 */
bool lut_toggle(void);              /* 暂时看原来的颜色，再调用一次恢复。没有我们的 LUT 可切换时返回 false */
void lut_resume(void);              /* 恢复，除非正在录像。每次开机、菜单开着的时候都要调用 */

/* 都由补丁表接入。前两个代替原厂准备“三维 LUT”这一级参数的函数；后一个是原厂问“LUT选择”现在能不能用时，看格调的那一步。 */
void lut_photo(const uint8_t *settings, void *out);
void lut_view(const uint8_t *settings, void *out);
void lut_key(void);
