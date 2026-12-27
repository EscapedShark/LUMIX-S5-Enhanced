#pragma once
/* 取景：120Hz。 */
#include "catalog.h"

#define VIEW_GROUPS (1ull << G_VIEW_120)
uint64_t view_hold(void);           /* 对账时：现在不能动的组 */
void view_changed(uint64_t groups); /* 对账之后：这些组写入过，让原厂重新启动取景 */
void view_refresh(void);            /* 当时没能启动的，再试一次 */

/* 代替原厂的“帧率对了没有”，切换取景时每帧问一次。由补丁表接入。 */
uint32_t view_rate(void);
