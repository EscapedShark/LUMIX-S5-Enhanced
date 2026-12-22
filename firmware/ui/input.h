#pragma once
#include "defs.h"

void input_restarted(void);
void input_idle(void);      /* 绘制任务轮询时：补上当时没能生效的设置 */

/* 修改菜单状态的权利。只试一次，从不等待。 */
bool input_begin(void);
void input_end(void);
