#include "burst.h"

#include "cache.h"
#include "catalog.h"
#include "diag.h"
#include "features.h"
#include "stock.h"

/* 原厂每拍一张都从 0x067360B4 开始：
 *   1. 关中断，把用户选的快门方式抄成这一张的，然后
 *        burst_arm    按这一张的快门方式通知快门，其中
 *        burst_wait   算出下一张之前等几帧；
 *   2. burst_hold     需要重新对焦时，让对焦先停几帧，等取景画面恢复。
 * 前两个运行时关着中断，这里只能做几条指令的事，不能等待，也不能调用会等待的原厂函数。
 *
 * 只动普通连拍（方式 0x200 一族）的高速档。原厂用同一个函数给低、中、高三档算等待，低速档等得久是
 * 用户自己选的；包围曝光等别的拍摄方式也经过这里，同样不动。“每张之间重新对焦”的标志，低速和中速总是有，
 * 高速只有 AF-C 才有（0x064A8960），所以在这里它就是 AF-C。
 *
 * 原厂在 burst_wait 之后还有一道：一次连拍到第 999 张时，把等待换成 117 帧（0x064A849E）。那是它自己的
 * 保护，仍然有效。 */
enum { BURST = 0x200, FAMILY = 0xFF00, DIAL_2 = 0x0B, REFOCUS = 1u << 3, ELECTRONIC = 1 };
enum { BALANCED = 1, FASTEST = 2 }; /* 目录里“平衡”“最快”的取值 */

#define SHOT ((const uint32_t *)(uintptr_t)&stock_shot)

static bool high_speed(const uint32_t *shot) { return (shot[0] & FAMILY) == BURST && stock_burst_is_high(shot) == 1u; }

static bool dial_2(const uint32_t *shot) {
    return feature_value(S_BURST_DIAL2) && stock_drive_dial == DIAL_2 && high_speed(shot);
}

/* 每一张记两个字。开机编号也记下：电源开关一关一开，时钟从头开始，两张之间就不能相减。 */
static uint32_t g_noted; /* burst_wait 记下的一半，burst_arm 接着用 */

static void record(void) {
    uint32_t *log = diag.burst_log + diag.burst_shots[0]++ % (COUNT(diag.burst_log) / 2u) * 2u;
    log[0] = clock_ms();
    log[1] = boot_number() << 24 | (SHOT[0] >> 8 & 15u) << 20 | (SHOT[1] & 3u) << 18 | g_noted | min32((int32_t)stock_burst_frames, 255);
    note_core(&diag.cores[2]);
}

void burst_arm(void) {
    if (dial_2(SHOT)) stock_shutter_now = ELECTRONIC; /* 只换这一张的，用户选的不变 */
    stock_burst_arm();
    record();
}

/* 最多等几帧。电子快门原厂等 4 帧，机械快门等 1 帧；AF-C 有时还要多等 9 或 17 帧。 */
static uint32_t most_frames(const uint32_t *shot, bool electronic, bool refocus) {
    if (!high_speed(shot)) return UINT32_MAX;
    if (electronic && dial_2(shot)) return 0u;
    uint32_t level = refocus ? feature_value(S_BURST_AFC) : electronic ? feature_value(S_BURST_ELECTRONIC) : 0u;
    return level ? (electronic ? 2u : 3u) - level : UINT32_MAX;
}

uint32_t burst_wait(const uint32_t *shot, uint32_t electronic, uint32_t view, uint32_t extra) {
    uint32_t frames = stock_burst_wait(shot, electronic, view, extra);
    bool refocus = stock_burst_flags() & REFOCUS;
    g_noted = (electronic ? 1u << 17 : 0u) | (uint32_t)refocus << 16 | (frames & 0xFFu) << 8;
    uint32_t most = most_frames(shot, electronic != 0u, refocus);
    return frames > most ? most : frames;
}

/* 原厂把计数写进 af_hold，之后每帧减 1，在从 1 减到 0 的那一刻才恢复对焦。所以最少只能留 1：
 * 直接写 0，它就再也等不到那一刻，对焦会一直停着。
 *
 * 减数的是另一个任务，可能在别的核心上和这里同时进行，所以用原子交换：它刚把计数减到 0、恢复了对焦的话，
 * 这里就不再写。反过来，它已经读了旧的计数、还没写回，就会盖掉我们改小的值：这一张和原厂停得一样久。 */
void burst_hold(uint32_t shots, uint32_t flags) {
    stock_burst_hold(shots, flags);
    if (!shots || !(flags & REFOCUS) || !high_speed(SHOT)) return;
    uint32_t level = dial_2(SHOT) ? FASTEST : feature_value(S_BURST_AFC);
    if (level < BALANCED) return;
    uint16_t most = (uint16_t)(3u - level), now = stock_af_hold;
    uint32_t state = interrupts_off();
    for (uint32_t tries = 0; now > most && tries < 4u; ++tries)
        if (__atomic_compare_exchange_n(&stock_af_hold, &now, most, true, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) break;
    interrupts_restore(state);
}
