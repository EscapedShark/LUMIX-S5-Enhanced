#pragma once
/* 字形。程序里的字库是压缩的，每个字第一次用到时解开，之后一直留着。只在原厂绘制任务里使用。 */
#include "defs.h"
#include "font.h"

typedef uint8_t Glyph[FONT_TALL][FONT_WIDE / 4]; /* 每像素 2 位灰度，高位在左 */

const Glyph *glyph_bits(uint32_t glyph);
