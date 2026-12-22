#pragma once
/* 整个固件共用的基本定义。 */
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define COUNT(a) ((uint32_t)(sizeof(a) / sizeof((a)[0])))
#define ALIGNED(n) __attribute__((aligned(n)))
#define NOINLINE __attribute__((noinline))
#define UNLIKELY(x) __builtin_expect(!!(x), 0)

static inline int32_t min32(int32_t a, int32_t b) { return a < b ? a : b; }
static inline int32_t max32(int32_t a, int32_t b) { return a > b ? a : b; }

/* 内存屏障：前面的写先于后面的写被其他核心看到。 */
static inline void barrier(void) { __asm__ volatile("dsb sy" ::: "memory"); }
