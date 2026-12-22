#pragma once
/* 存储卡文件。
 *
 * 实测每条读卡命令约 2.1 毫秒，与长度几乎无关；没有对齐 512 字节扇区的请求会被原厂拆成
 * 最多 3 条命令。所以这里总是从文件开头、按整扇区、一次读到底。 */
#include "defs.h"

#define SECTOR 512u

/* 读整个文件到 to，最多 room 字节；相机不接受这么大的一次请求时，自动改为分段读。to 按 64 字节对齐，room 是扇区的整数倍。返回字节数，打不开为 -1。 */
int32_t fs_load(uint8_t drive, const char *name, void *to, uint32_t room);

/* 写整个文件（没有就新建，有就覆盖）。from 按 64 字节对齐。 */
bool fs_save(uint8_t drive, const char *name, const void *from, uint32_t bytes);
