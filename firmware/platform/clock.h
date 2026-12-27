#pragma once
/* 时钟、开机次数和锁。
 *
 * 电源开关不清空我们所在的内存：关机再开，变量、补丁都还在，但原厂系统和它的任务是全新的。
 * 只有取下电池，或者关机约 12 小时、原厂不再给内存供电以后，才会重新载入程序。所以凡是只属于“这一次开机”的状态，都要在新的一次开机里清零；
 * 上一次开机里没来得及释放的锁，要能自动打开。
 *
 * 靠原厂的毫秒时钟区分：它每次开机从 0 开始，内核之外没有谁改它。读到比上次小的值，
 * 就说明原厂系统重新启动过（49.7 天回绕一次的情况另行排除）。 */
#include "defs.h"
#include "stock.h"

static inline uint32_t clock_ms(void) { return stock_tick_ms; }

/* 当前是第几次开机（0..255 循环）。任何任务都可以调用，从不等待。 */
uint32_t boot_number(void);

/* 只试一次的锁，记着是哪次开机、什么时刻取得的。换了一次开机，或者过了 5 秒还没有释放，
 * 就说明持有它的任务已经不在了，锁视为空闲。 */
typedef struct { uint32_t since; } Lock;
bool lock_try(Lock *lock);
static inline void lock_release(Lock *lock) { __atomic_store_n(&lock->since, 0u, __ATOMIC_RELEASE); }
