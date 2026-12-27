#include "session.h"

#include "diag.h"
#include "features.h"
#include "lut.h"
#include "settings.h"
#include "ui.h"

enum { NOT_YET = -1 }; /* 不等于任何一次开机的编号 */
static Lock g_lock;

/* 按住 DISP 开机，这一次一项都不打开，菜单照常能用。万一有一项让相机死机，取了电池，程序会照卡上的设置再打开它，又死机；
 * 这样开机，不用电脑也能把它关掉。
 * 载入时、或者第一个回调进来时 DISP 就按着，先不决定，什么都交还原厂；按满 HOLD_MS 才算，点一下的不算。
 * 一直按着的时候不一定有回调，松开时一定有一包按键，所以记下那个时刻。 */
enum { DISP = 0x40, HOLD_MS = 1500, LATE_MS = 1000 };
static struct { uint32_t boot, since, until, gone; } g_hold; /* 哪一次开机；从什么时刻起按着，什么时刻松开，什么时刻起看到已经松开。0 表示没有 */

/* 上一次开机没等完就关了机，又没看出这是新的一次开机时，那时记下的还留着。所以又按下了，就从现在算起；
 * 没有松开的那一包，却说已经不按着了，也不再等，当作没有按。 */
void session_keys(const uint32_t *state) {
    enum { HELD, PRESSED, RELEASED = 3 };
    if (!g_hold.since) return;
    uint32_t now = clock_ms() | 1u;
    if (state[PRESSED] & DISP) {
        g_hold.since = now;
        g_hold.until = g_hold.gone = 0;
    } else if (state[RELEASED] & DISP) {
        g_hold.until = now;
    } else if (!(state[HELD] & DISP) && !g_hold.until) {
        g_hold.until = g_hold.since;
    }
}

/* 返回 true：还没定下来。 */
static bool deciding(uint32_t boot) {
    uint32_t now = clock_ms() | 1u;
    bool held = stock_keys_held & DISP;
    if (!held && stock_key_scans < 2u && now < HOLD_MS) return true; /* 刚开机，按键任务还没有扫完一遍，不知道按没按 */
    if (g_hold.boot != boot) {
        g_hold.since = held ? now : 0u;
        g_hold.until = g_hold.gone = 0;
        __atomic_store_n(&g_hold.boot, boot, __ATOMIC_RELEASE); /* 最后才写：停在中间的话，下次开机重新来 */
    }
    if (held && g_hold.gone) { /* 看到过已经松开，又按着了：是新按的，那一包还没有到 */
        g_hold.since = now;
        g_hold.gone = 0;
    }
    uint32_t until = g_hold.until ? g_hold.until : held ? now : g_hold.since;
    keep.plain = g_hold.since && (int32_t)(until - g_hold.since) >= HOLD_MS; /* 正算着，界面任务又记下一次按下的话是负数，不算 */
    if (!g_hold.since || g_hold.until || keep.plain) return false;
    if (held) return true;
    if (!g_hold.gone) g_hold.gone = now;
    return now - g_hold.gone < LATE_MS; /* 松开了，那一包还没有到，等它一会儿。一直不来，就当没有按 */
}

/* 可以被断电打断：最后才记下“整理完毕”，没做完的下次开机从头再做一遍。 */
static void start_over(void) {
    if (keep.boot != (uint32_t)NOT_YET) COUNT_UP(restarts);
    ui_restarted();
    lut_resume();
    /* 卡也许换过，也许拿到电脑上改过：两张都马上再试，写以前先看。另一张没写进的，用户多半就是关机去看它，开机还要接着提醒 */
    keep.save_failed = keep.behind ? SAVE_OTHER : keep.unsaved ? SAVE_LATE : 0;
    keep.spare = SPARE_NOT_TRIED;
    features_apply();
}

bool session_enter(void) {
    uint32_t boot = boot_number();
    if (!UNLIKELY(__atomic_load_n(&keep.boot, __ATOMIC_ACQUIRE) != boot)) return true;
    if (!lock_try(&g_lock)) {
        COUNT_UP(busy);
        return false;
    }
    bool ready = keep.boot == boot;
    if (!ready && !deciding(boot)) {
        start_over();
        __atomic_store_n(&keep.boot, boot, __ATOMIC_RELEASE);
        ready = true;
    }
    lock_release(&g_lock);
    return ready;
}

/* 刚载入时还不能动原厂的内存：加载器要等主程序返回才记下“已载入”，在那之前关机，它不会再载入，
 * 回调也不会来，改了一半的就再没人补。所以留给第一个回调，和重启走同一条路。 */
void session_start(void) {
    keep.boot = g_hold.boot = (uint32_t)NOT_YET;
    (void)deciding(boot_number()); /* 现在就按着的话，从现在算起：下一个回调也许要等到松开 */
}
