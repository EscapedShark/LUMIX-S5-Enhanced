#pragma once
/* 诊断区。地址固定，可以用电脑通过 USB 只读读取；只在内存里，从不写卡。 */
#include "clock.h"
#include "layout.h"

typedef struct {
    uint32_t magic, bytes;
    char build[24];
#define DIAG(name, count, note) uint32_t name[count];
#include "diag.def"
#undef DIAG
} Diag;
#define DIAG_MAGIC 0x44355335u /* "5S5D" */
_Static_assert(sizeof(Diag) <= KEEP_AT - DIAG_AT, "诊断区超出一页");

#define diag (*(Diag *)(uintptr_t)DIAG_AT)
#define COUNT_UP(name) ((void)++diag.name[0])

/* 记录一段用时的最大值。 */
static inline void diag_time(uint32_t *worst, uint32_t started) {
    uint32_t took = clock_ms() - started;
    if (took > *worst) *worst = took;
}

/* 记下当前任务在哪个核心上，每个核心一位。 */
static inline void note_core(uint32_t *seen) {
    uint32_t id;
    __asm__ volatile("mrc p15, 0, %0, c0, c0, 5" : "=r"(id));
    *seen |= 1u << (id & 3u);
}

void diag_start(void);
extern const char k_build[24];
