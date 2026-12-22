#pragma once
/* 让相机和当前设置一致。 */
#include "defs.h"

void features_apply(void);              /* 对账。正在录像时推迟；界面任务里调用后要接 features_settle() */
bool features_due(void);                /* 当时要等录像停止、或等取景切换完的改动，现在可以做了 */
void features_settle(void);             /* 只在界面任务里：需要原厂代码配合的收尾 */
bool features_waiting(void);            /* 有没有录像中改了、要等录完才生效的设置 */
uint8_t feature_value(uint8_t setting); /* 已经生效的取值。钩子只看它：录像中改的设置，要等录完才算数 */
bool feature_missing(uint8_t setting);  /* 设置已打开，但有改动没能生效 */
uint32_t features_missing(void);        /* 没能生效的有几处：改动组，和不在卡上的 LUT */
uint32_t features_active(void);         /* 已生效的改动组数 */
