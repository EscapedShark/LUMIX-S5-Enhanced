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
uint64_t view_hold(void) { return stock_view_switching ? VIEW_GROUPS : 0u; }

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
