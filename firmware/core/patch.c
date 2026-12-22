#include "patch.h"

#include "cache.h"
#include "diag.h"
#include "layout.h"

#define UNCACHED 0x80000000u

static uint16_t peek16(uint32_t at) { return *(const volatile uint16_t *)(uintptr_t)at; }
static uint32_t peek32(uint32_t at) { return peek16(at) | (uint32_t)peek16(at + 2u) << 16; }

static void poke16(uint32_t at, uint16_t half) {
    volatile uint16_t *to = (volatile uint16_t *)(uintptr_t)at;
    *to = half;
    cache_flush(to, 2u);
    *(volatile uint16_t *)(uintptr_t)(at | UNCACHED) = half;
    barrier(); /* 表的指针和长度分两次写，别的核心必须按顺序看到 */
}

/* 一条指令写完 4 个字节：关机时任务可能停在任意一条指令上，而这块内存留得到下次开机，不能留下半条 BL。
 * BL 只保证 2 字节对齐。没有对齐到 4 字节的，连同两边没变的内容一起用 strd 写；跨在两个 8 字节之间的
 * 没法一次写完，生成器不接受那种位置。 */
static void store32(uint32_t at, uint32_t word) {
    if (at & 2u) {
        volatile uint16_t *to = (volatile uint16_t *)(uintptr_t)at;
        uint32_t low = to[-1] | word << 16, high = word >> 16 | (uint32_t)to[2] << 16;
        __asm__ volatile("strd %0, %1, [%2]" ::"r"(low), "r"(high), "r"(at - 2u) : "memory");
    } else {
        *(volatile uint32_t *)(uintptr_t)at = word;
    }
}

void poke32(uint32_t at, uint32_t word) {
    uint32_t state = interrupts_off(); /* 两个别名之间不要被打断 */
    store32(at, word);
    cache_flush((const volatile void *)(uintptr_t)at, 4u);
    store32(at | UNCACHED, word);
    barrier();
    interrupts_restore(state);
}

uint32_t encode_call(uint32_t at, uint32_t to) {
    uint32_t u = (to & ~1u) - (at + 4u), s = u >> 24 & 1u;
    uint32_t j1 = (u >> 23 ^ 1u ^ s) & 1u, j2 = (u >> 22 ^ 1u ^ s) & 1u;
    return (0xF000u | s << 10 | (u >> 12 & 0x3FFu)) | (0xD000u | j1 << 13 | j2 << 11 | (u >> 1 & 0x7FFu)) << 16;
}

static bool in_ours(uint32_t at) { return (at & ~UNCACHED) - OURS_LO < OURS_HI - OURS_LO; }

#define BL_NOT_B (1u << 30) /* BL 和 B.W 的编码只差这一位 */

/* BL 或 B.W 是否跳到我们的内存里：换了新版程序后，旧版留下的也认得。 */
static bool goes_to_ours(uint32_t at, uint32_t word) {
    if ((word & 0x9000F800u) != 0x9000F000u) return false;
    uint32_t a = word & 0xFFFFu, b = word >> 16, s = a >> 10 & 1u;
    uint32_t i1 = (b >> 13 ^ s ^ 1u) & 1u, i2 = (b >> 11 ^ s ^ 1u) & 1u;
    uint32_t off = s << 24 | i1 << 23 | i2 << 22 | (a & 0x3FFu) << 12 | (b & 0x7FFu) << 1;
    return in_ours(at + 4u + off - (s << 25));
}

/* 链接项应当写入的值；数据还没准备好时为 0。 */
static uint32_t link_value(const Link *l) {
    if (l->kind == LINK_WORD) return *(const uint32_t *)l->to;
    uint32_t call = encode_call(l->at, (uint32_t)(uintptr_t)l->to);
    return l->kind == LINK_CALL ? call : call & ~BL_NOT_B;
}

static bool link_known(const Link *l, uint32_t now, uint32_t value) {
    return now == l->stock || now == value || (l->kind == LINK_WORD ? in_ours(now) : goes_to_ours(l->at, now));
}

static bool refuse(uint32_t at, uint32_t now) {
    diag.refused_at[0] = at;
    diag.refused_word[0] = now;
    return false;
}

/* 整组先看一遍，全都认得才动手。 */
static bool group_known(const Group *g, bool on) {
    for (uint32_t i = 0; i < g->links; ++i) {
        const Link *l = &g->link[i];
        uint32_t now = peek32(l->at), value = link_value(l);
        if (on && !value) return refuse(l->at, 0u);
        if (!link_known(l, now, value)) return refuse(l->at, now);
    }
    for (uint32_t i = 0; i < g->patches; ++i) {
        const Patch *p = &g->patch[i];
        uint16_t now = peek16(p->at);
        if (now != p->stock && now != p->value) return refuse(p->at, now);
    }
    return true;
}

static uint32_t set_link(const Link *l, uint32_t word) {
    if (peek32(l->at) == word) return 0u;
    poke32(l->at, word);
    return 1u;
}

static uint32_t set_patch(const Patch *p, uint16_t half) {
    if (peek16(p->at) == half) return 0u;
    poke16(p->at, half);
    return 1u;
}

/* 装的时候先换指针再改长度，撤的时候反过来：中间任何时刻都不会按新长度读旧表。 */
static uint32_t group_write(const Group *g, bool on) {
    uint32_t n = 0;
    if (on) {
        for (uint32_t i = 0; i < g->links; ++i) n += set_link(&g->link[i], link_value(&g->link[i]));
        for (uint32_t i = 0; i < g->patches; ++i) n += set_patch(&g->patch[i], g->patch[i].value);
    } else {
        for (uint32_t i = g->patches; i--;) n += set_patch(&g->patch[i], g->patch[i].stock);
        for (uint32_t i = g->links; i--;) n += set_link(&g->link[i], g->link[i].stock);
    }
    return n;
}

uint64_t patch_sync(uint64_t want, uint64_t hold) {
    uint32_t writes = 0;
    uint64_t on = patch_on() & hold, refused = patch_refused() & hold, changed = 0;
    for (uint32_t wanted = 0; wanted < 2u; ++wanted) { /* 先撤后装 */
        /* 装从前往后，撤从后往前：目录里先是备好的，后是放行的，见 catalog/video.py。
         * 直接跳到要管的那几组：取景的那组是关着中断换的，不能把时间花在别的组上。 */
        for (uint64_t left = (wanted ? want : ~want) & ~hold & ((1ull << GROUP_COUNT) - 1u), bit; left; left &= ~bit) {
            uint32_t i = wanted ? (uint32_t)__builtin_ctzll(left) : 63u - (uint32_t)__builtin_clzll(left);
            const Group *g = &k_groups[i];
            bit = 1ull << i;
            if (!group_known(g, wanted)) {
                if (wanted) refused |= bit;
                continue;
            }
            uint32_t n = group_write(g, wanted);
            writes += n;
            if (n) changed |= bit;
            if (wanted) on |= bit;
        }
    }
    if (writes) code_changed();
    diag.patch_writes[0] += writes;
    diag.groups_on[0] = (uint32_t)on;
    diag.groups_on[1] = (uint32_t)(on >> 32);
    diag.groups_refused[0] = (uint32_t)refused;
    diag.groups_refused[1] = (uint32_t)(refused >> 32);
    return changed;
}

bool patch_intact(uint32_t group) {
    const Group *g = &k_groups[group];
    for (uint32_t i = 0; i < g->links; ++i)
        if (peek32(g->link[i].at) != link_value(&g->link[i])) return false;
    for (uint32_t i = 0; i < g->patches; ++i)
        if (peek16(g->patch[i].at) != g->patch[i].value) return false;
    return true;
}

uint64_t patch_on(void) { return diag.groups_on[0] | (uint64_t)diag.groups_on[1] << 32; }
uint64_t patch_refused(void) { return diag.groups_refused[0] | (uint64_t)diag.groups_refused[1] << 32; }
