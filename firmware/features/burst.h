#pragma once
/* 连拍提速。三个钩子由补丁表一起接入，设置全部关闭时原厂代码一个字节都不变。 */
#include "defs.h"

void burst_arm(void);
uint32_t burst_wait(const uint32_t *shot, uint32_t electronic, uint32_t view, uint32_t extra);
void burst_hold(uint32_t shots, uint32_t flags);
