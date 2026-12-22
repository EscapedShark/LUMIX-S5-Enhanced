#pragma once
/* 缓存维护。相机有 4 个 Cortex-A7 核心，改代码后要通知所有核心。 */
#include "defs.h"

#define LINE 32u

/* 写回并作废数据缓存。DMA 读写前后、改过代码或给硬件看的数据之后使用。 */
static inline void cache_flush(const volatile void *p, uint32_t bytes) {
    uint32_t at = (uint32_t)(uintptr_t)p & ~(LINE - 1u), end = (uint32_t)(uintptr_t)p + bytes;
    barrier();
    for (; at < end; at += LINE) __asm__ volatile("mcr p15, 0, %0, c7, c14, 1" ::"r"(at) : "memory");
    barrier();
}

/* 关中断的几条指令之间，任务不会被停在半路。只管当前核心。 */
static inline uint32_t interrupts_off(void) {
    uint32_t before;
    __asm__ volatile("mrs %0, cpsr\n\tcpsid i" : "=r"(before)::"memory");
    return before;
}
static inline void interrupts_restore(uint32_t before) { __asm__ volatile("msr cpsr_c, %0" ::"r"(before) : "memory"); }

/* 让所有核心丢弃旧指令。代价大，一批改动只做一次。 */
static inline void code_changed(void) {
    uint32_t zero = 0;
    __asm__ volatile("dsb sy\n\t"
                     "mcr p15, 0, %0, c7, c1, 0\n\t" /* ICIALLUIS，广播 */
                     "mcr p15, 0, %0, c7, c5, 0\n\t" /* ICIALLU */
                     "mcr p15, 0, %0, c7, c5, 6\n\t" /* BPIALL */
                     "dsb sy\n\t"
                     "isb" ::"r"(zero) : "memory");
}
