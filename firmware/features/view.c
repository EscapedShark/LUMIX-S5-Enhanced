#include "view.h"

#include "diag.h"
#include "stock.h"

/* 补丁改的是取景模式表，正在进行的取景早已按旧参数启动，要重新套用一次才会生效。原厂的请求队列里
 * 写 2 就是这个意思（0x0666469E）：同一个模式也重新套用，然后它自己改回 1。
 *
 * 只在平常的取景正在进行、没有别人请求、也没有正在切换时写；不满足就留到下一次。读完再写之间原厂
 * 可能改掉它，所以用原子交换：不是 1 就不动。只试一次，没换成也留到下一次。 */
static bool g_pending;

/* 切换到一半时不能改表：原厂先照表提交参数（0x0666448A），过几帧再拿表核对（0x066644A4），
 * 对不上就一直等，10 秒后才放弃。没在切换时，从开始切换到提交参数至少要等传感器停下，隔着一帧，
 * 所以看过之后马上改完就不会撞上。 */
uint64_t view_hold(void) { return stock_view_switching ? VIEW_GROUPS | 1ull << G_VIEW_RATE : 0u; }

void view_refresh(void) {
    if (!g_pending || stock_view_switching) return;
    for (uint32_t i = 1; i < COUNT(stock_view_requests); ++i)
        if (stock_view_requests[i]) return;
    uint32_t in_use = 1u;
    if (!__atomic_compare_exchange_n(&stock_view_requests[0], &in_use, 2u, true, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) return;
    g_pending = false;
    COUNT_UP(view_restarts);
}

void view_changed(uint64_t groups) {
    if (groups & VIEW_GROUPS) g_pending = true;
    view_refresh();
}

/* 对焦时传感器会换成每秒 120 帧的对焦读法，完了再换回平常的取景。换帧率要请曝光那边配合，要不要请，原厂只比帧率：平常是 60，总归不同。
 * 我们把平常的也改成了 120，它就以为不用请：对焦的标记留着，曝光那边也不知道已经换走了。
 * 所以帧率一样、标记还在时，照它换帧率时的次序替它做一遍：手上那次做完，请一次，等接下来了才往下走。不等的话，取景的参数比曝光那边先到，
 * 它要多等 30 来帧才肯收尾，这期间顾不上平常的曝光。
 * 等不到也不要紧：切换满 10 秒，原厂不管这里怎么答，都往下走。 */
static bool g_owed; /* 还没有请 */

uint32_t view_rate(void) {
    enum { LIVE = 0, LIVE_12 = 0x12 };  /* 我们改过帧率的两种取景，模式表的第 0 行和第 12 行 */
    enum { RATE_120 = 0x0A, REQUEST_120 = 6, TAKEN = 5, LAST = 7 };
    if (!stock_view_rate_ready()) {     /* 帧率不同，或者正要换到对焦读法：原厂自己请 */
        g_owed = false;
        return 0;
    }
    uint32_t kind = ((const uint32_t *)(uintptr_t)stock_views[0])[1];
    if (stock_sensor_rate != RATE_120 || (kind != LIVE && kind != LIVE_12)) return 1;
    if (stock_rate_marks[3]) {
        stock_rate_marks[3] = stock_rate_marks[2] = 0;
        g_owed = true;
    }
    if (g_owed && !stock_rate_request) {
        stock_rate_request = REQUEST_120;
        g_owed = false;
        return 0;
    }
    return !g_owed && (!stock_rate_request || (stock_rate_stage >= TAKEN && stock_rate_stage <= LAST));
}
