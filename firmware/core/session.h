#pragma once
/* 每个从原厂系统进来的回调，第一件事都是调用它。
 *
 * 电源开关重启原厂系统，但不会重新载入我们，变量都还是上次关机时的样子。新的一次开机里
 * 第一个进来的回调在这里把状态整理好；整理期间其他任务进来的回调得到 false，原样交还原厂。
 * 按住 DISP 开机时，决定之前的回调也都得到 false。 */
#include "defs.h"

bool session_enter(void);
void session_keys(const uint32_t *state);   /* 收到一包按键，在 session_enter() 之前调用 */
void session_start(void);                   /* 载入程序后调用一次 */
