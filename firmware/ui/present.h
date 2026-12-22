#pragma once
/* 不等原厂重画，自己把菜单送上屏幕。 */
#include "overlay.h"

void present_wake(bool force);              /* 内容变了。force：一定要请求原厂重画 */
void present_check(void);                   /* 每次按下或松开按键时：该显示的没显示就再请求一次 */
bool present_owns(uint32_t surface);        /* 正在进行的这一帧由我们发起，画的是这个表面 */
bool present_on_screen(uint32_t surface);   /* 这个表面属于界面层；还分不清时也算 */
void present_swapped(uint32_t display, uint32_t surface, Drew drew, bool whole);
void present_restarted(void);
