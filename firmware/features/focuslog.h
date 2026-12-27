#pragma once
/* 对焦记录（测试用）：录像时每帧记下原厂读到的、算出来的和我们判断的，留在内存里。只看，不碰镜头，也不写卡。
 * 关机再开还在，取出电池、关机约 12 小时以后就没有了。用 ./s5 cam 读出来，每一位是什么见 focuslog.def，tools/focuslog.py 照着解。 */
#include "defs.h"

/* 下面三个由 focus.c 的钩子调用，说的是这一帧里发生了什么。 */
void focuslog_look(uint32_t now, const uint16_t sharp[2]);  /* 连续对焦正要看这一帧。now 是它看的时刻，sharp 是它读到的清晰度 */
void focuslog_lock(bool freed);                             /* 原厂说接着锁住；freed 是我们放开了 */
void focuslog_wobble(int32_t half, int32_t added);          /* 原厂让微动的中心移 half，我们又加了 added */

void focus_log(void);                                       /* 钩子：每帧对焦做完以后 */
