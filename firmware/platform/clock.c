#include "clock.h"

/* 高 8 位：第几次开机。低 24 位：见过的最晚时刻，单位 256 毫秒。
 * 两者放在一个字里，一次原子交换就能把“重启了”记下来，不会被断电打断在中间。 */
static uint32_t g_clock;
#define SEEN 0x00FFFFFFu
#define ONE_BOOT 0x01000000u
#define WRAP 0x1000u /* 回绕点两侧各 17.5 分钟 */

static uint32_t clock_word(void) {
    uint32_t word = __atomic_load_n(&g_clock, __ATOMIC_ACQUIRE);
    for (uint32_t tries = 0; tries < 4u; ++tries) {
        uint32_t seen = word & SEEN, now = clock_ms() >> 8;
        if (now == seen) break;
        uint32_t next = (word & ~SEEN) | now;
        if (now < seen && !(seen > SEEN - WRAP && now < WRAP)) next += ONE_BOOT;
        if (__atomic_compare_exchange_n(&g_clock, &word, next, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) return next;
    }
    return word;
}

uint32_t boot_number(void) { return clock_word() / ONE_BOOT; }

bool lock_try(Lock *lock) {
    enum { LONGEST = 5000 / 256 };
    uint32_t now = clock_word() | 1u; /* 0 表示空闲 */
    uint32_t since = __atomic_load_n(&lock->since, __ATOMIC_ACQUIRE);
    for (uint32_t tries = 0; tries < 2u; ++tries) {
        bool held = since && since / ONE_BOOT == now / ONE_BOOT && ((now - since) & SEEN) <= LONGEST;
        if (held) return false;
        if (__atomic_compare_exchange_n(&lock->since, &since, now, false, __ATOMIC_ACQUIRE, __ATOMIC_ACQUIRE)) return true;
    }
    return false;
}
