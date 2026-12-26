#pragma once
/* 人脸追焦。三个钩子都在原厂每一帧的对焦过程里，由补丁表一起接入；设置关闭时原厂代码一个字节都不变。
 * 只开“对焦记录”时它们也在，但只记录，原厂怎样就怎样。 */
#include "defs.h"

uint32_t focus_frame(void);
uint32_t focus_locked(void);
void focus_wobble(void);

/* 给对焦记录看的。 */
enum { FOCUS_STATE = 316 };             /* 全部状态有几个字节 */
const uint32_t *focus_state(void);      /* 从这里接着算，后面每一帧的判断都一样 */
uint32_t focus_judged(void);            /* 第 0 位：有一张认识的脸；第 1 位：在跟；第 2 位：信得过估距 */
int32_t focus_estimate(uint32_t state, int32_t *goal);  /* 对焦状态是 state 时，估距说差几格，0 是没有答案；goal 是镜头该在哪里 */
bool focus_upright(void);               /* 相机竖着拿：人横在画面里，头的宽是框的上下 */
