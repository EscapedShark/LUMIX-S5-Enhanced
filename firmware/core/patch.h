#pragma once
/* 补丁引擎：给出应当生效的组，和内存比较，只写差异。
 *
 * 表里既有原厂值也有新值，内存里是什么就说明装没装，不需要另外记录。
 * 所以重复调用没有代价；原厂数据被重新载入后再调用一次，就会自动补上。 */
#include "catalog.h"
#include "defs.h"

/* 让第 i 组在 want 的第 i 位为 1 时生效，否则恢复原厂。hold 里的组现在不能动，保持原样。
 * 返回这次写入过的组。结果见 patch_on()。 */
uint64_t patch_sync(uint64_t want, uint64_t hold);

uint64_t patch_on(void);
uint64_t patch_refused(void);   /* 要求生效，但有一处内容不认识，整组没有写 */

/* 这一组现在是不是每一处都在位。对账之后原厂可能重新载入某块内存，几处必须一起生效的功能，用之前要看这个。 */
bool patch_intact(uint32_t group);

/* 写一个字：两个地址别名都写，写回数据缓存。改的是代码时，之后要调用 code_changed()。 */
void poke32(uint32_t at, uint32_t word);

/* 从 at 跳到 to 的 BL 指令。 */
uint32_t encode_call(uint32_t at, uint32_t to);
