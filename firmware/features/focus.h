#pragma once
/* 人脸追焦。三个钩子都在原厂每一帧的对焦过程里，由补丁表一起接入；设置关闭时原厂代码一个字节都不变。 */
#include "defs.h"

uint32_t focus_frame(void);
uint32_t focus_locked(void);
void focus_wobble(void);
