/* 自行呈现。
 *
 * 原厂界面只在自己有东西要显示时才重画，而菜单会先一步拿走按键，所以改动要等到下一次
 * 不相干的重画才看得见（实测中位数 1.8 秒）。菜单打开期间，原厂绘制任务不再在消息信箱里
 * 一直睡，而是轮询；没有原厂消息在等时，就重复一遍原厂的刷新流程（0x0727C8BA），把画过
 * 整屏菜单的层再交换一次。
 *
 * 规则：
 * - EGL / OpenVG 仍然只由原厂绘制任务、在原厂绘制锁里使用。锁和翻转只试一次，从不等待别的任务。
 * - 交换之后表面内容不保留，所以只有盖满整个表面的菜单才能这样呈现。打开、关闭，以及我们的帧
 *   失败时，请求原厂重画。
 * - 等待点（一条 BL）只由绘制任务自己改、自己还原；屏幕上没有我们的东西时必须是原样。
 * - 依赖的原厂代码先逐条核对（k_gui_code），不符就退回被动模式：只在原厂重画时画菜单。 */
#include "present.h"

#include "cache.h"
#include "catalog.h"
#include "diag.h"
#include "input.h"
#include "patch.h"
#include "session.h"
#include "stock.h"
#include "ui.h"

enum {
    POLL_MS = 5,            /* 原厂按 10 毫秒的节拍取整 */
    IDLE_MS = 100,          /* 没有输入时，隔这么久才检查画面是否该更新 */
    ASK_MS = 100,           /* 请求原厂重画的最小间隔 */
    MOST_ASKS = 5,          /* 每次输入先按上面的间隔请求这么多次…… */
    ASK_AGAIN_MS = 1000,    /* ……还是没有画出来，就改为每秒一次 */
    MOST_FAILURES = 3,      /* 连续失败几次后，这次打开期间只用请求 */
    SLOW_MS = 400,
    STUCK_MS = 1500,        /* 翻转一直不完成，或原厂的等待到了时限 */
    MOST_STUCK = 2,         /* 发生几次后，本次开机只用请求 */
    MOST_SPINS = 16,        /* 连续多少次等待没有花时间，就不再轮询 */
};
enum { UNKNOWN, READY, HOOKED, PASSIVE };
enum { TIMED_OUT = -2 };

static struct {
    uint8_t mode;
    /* 请求原厂重画。请求可能丢失，所以有次数和间隔。 */
    bool asked;
    uint8_t tries;
    uint32_t ask_ms;
    /* 每一层最近一帧。第 i 位对应第 i 层。 */
    uint32_t surface[2], display[2], scene[2];
    uint8_t view;           /* 这一帧上有我们的东西，关闭后欠一次原厂重画 */
    uint8_t full;           /* 是盖满的菜单，可以重复 */
    /* 我们发起的帧。 */
    uint8_t forced, swapped, painted;
    bool sent;              /* 已送出，还没看到翻转完成 */
    uint8_t failures, stuck, late;
    uint32_t late_ms, frame_ms, chased;
} s;

typedef enum { SHOWN_NO, SHOWN_YES, LATER_BUSY, LATER_LOCKED, LATER_FLIP } Shown;

static int receive(uint32_t mailbox, void *message, int32_t timeout);

static uint32_t read_word(uint32_t at) {
    const volatile uint16_t *p = (const volatile uint16_t *)(uintptr_t)at;
    return p[0] | (uint32_t)p[1] << 16;
}

static uint32_t our_call(void) { return encode_call(STOCK_GUI_RECV_SITE, (uint32_t)(uintptr_t)&receive); }
static uint32_t stock_call(void) { return encode_call(STOCK_GUI_RECV_SITE, STOCK_GUI_RECV); }

void present_restarted(void) {
    uint32_t now = clock_ms();
    bool hooked = read_word(STOCK_GUI_RECV_SITE) == our_call();
    for (uint8_t *p = (uint8_t *)&s; p < (uint8_t *)(&s + 1); ++p) *p = 0;
    /* 上次关机时还没归还：由绘制任务自己在下一次经过时还原。 */
    s.mode = hooked ? HOOKED : UNKNOWN;
    s.ask_ms = s.late_ms = s.frame_ms = now;
}

/* 依赖的原厂代码是否都是认识的样子。 */
static bool ready(void) {
    if (s.mode == UNKNOWN) {
        uint8_t mode = READY, unknown = UNKNOWN;
        for (uint32_t i = 0; i < k_gui_code_count; ++i)
            if (read_word(k_gui_code[i].at) != k_gui_code[i].word) mode = PASSIVE;
        (void)__atomic_compare_exchange_n(&s.mode, &unknown, mode, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
    }
    return s.mode != PASSIVE;
}

/* ---- 请求原厂重画 ---- */

static bool ask(bool force) {
    uint32_t now = clock_ms();
    if (!force && s.asked && now - s.ask_ms < (s.tries < MOST_ASKS ? ASK_MS : ASK_AGAIN_MS)) return false;
    if (s.tries < MOST_ASKS) ++s.tries;
    s.asked = true;
    s.ask_ms = now;
    COUNT_UP(asks);
    stock_gui_redraw();
    return true;
}

void present_wake(bool force) {
    s.tries = 0; /* 新的输入可以重新请求 */
    if ((force || s.mode != HOOKED) && ready()) (void)ask(force); /* 已接管时，绘制任务自己会看到 */
}

/* 菜单开着，画面却不是最新的，又还没有接管（没人轮询）：之前的请求丢了。按键正被看不见的
 * 菜单吃掉，不能等到限频过去。 */
void present_check(void) {
    if (ui.view == VIEW_OFF || s.mode == HOOKED || overlay_current() || !ready()) return;
    s.tries = 0;
    (void)ask(true);
}

/* ---- 界面层 ---- */

static uint32_t layer_surface(uint32_t i) {
    uint32_t object = stock_gui_layers[i][11];
    if (object - 0x08000000u >= 0x08000000u || (object & 3u)) return 0u;
    return *(const volatile uint32_t *)(uintptr_t)(object + 4u);
}

/* 0 或 1；不属于任何一层为 -1；原厂代码不认识时为 -2。 */
static int layer_of(uint32_t surface) {
    if (!ready()) return -2;
    for (uint32_t i = 0; surface && i < 2u; ++i)
        if (layer_surface(i) == surface) return (int)i;
    return -1;
}

bool present_on_screen(uint32_t surface) { return !s.view || layer_of(surface) != -1; }

static bool still_there(uint32_t i) { return s.surface[i] && layer_surface(i) == s.surface[i]; }

/* 可以由我们重复的层：最近一帧是盖满的菜单，表面还在。 */
static uint32_t repeatable(void) {
    uint32_t use = 0;
    for (uint32_t i = 0; i < 2u; ++i)
        if ((s.full >> i & 1u) && still_there(i)) use |= 1u << i;
    return use;
}

/* 这些层里有的还停在较早的画面：一帧里两层之间来了输入。 */
static bool behind(uint32_t layers) {
    for (uint32_t i = 0; i < 2u; ++i)
        if ((layers >> i & 1u) && still_there(i) && s.scene[i] != overlay_scene()) return true;
    return false;
}

bool present_owns(uint32_t surface) {
    return surface && (((s.forced & 1u) && surface == s.surface[0]) || ((s.forced & 2u) && surface == s.surface[1]));
}

/* ---- 接管与归还等待点 ---- */

/* 只在绘制任务里、它不在等待点上时调用。模式始终跟随写入后真正在那里的指令。 */
static void hook(bool on) {
    uint32_t now = read_word(STOCK_GUI_RECV_SITE), next = on ? our_call() : stock_call(), before = on ? stock_call() : our_call();
    if (on && s.mode == PASSIVE) return;
    if (now == before) {
        poke32(STOCK_GUI_RECV_SITE, next);
        code_changed();
        now = read_word(STOCK_GUI_RECV_SITE);
        if (now == next) {
            if (on) COUNT_UP(hooks);
            else COUNT_UP(unhooks);
        }
    }
    if (s.mode != PASSIVE) s.mode = now == our_call() ? HOOKED : now == stock_call() ? READY : PASSIVE;
}

/* 每次叠加之后。whole：盖满了大小确知的表面。 */
void present_swapped(uint32_t display, uint32_t surface, Drew drew, bool whole) {
    int layer = layer_of(surface);
    bool forced = s.forced, view = drew != DREW_NOTHING || forced;
    if (layer == -2 || (!view && !s.view) || (layer < 0 && s.view)) return;
    if (layer >= 0) {
        uint8_t bit = (uint8_t)(1u << layer);
        s.surface[layer] = surface;
        s.display[layer] = display;
        s.scene[layer] = overlay_scene();
        s.full = (uint8_t)(drew == DREW_MENU && whole ? s.full | bit : s.full & ~bit);
        s.view = (uint8_t)(view ? s.view | bit : s.view & ~bit);
        if (forced) {
            s.swapped |= bit;
            if (drew == DREW_MENU) s.painted |= bit;
        }
        s.frame_ms = clock_ms();
    }
    if (!forced) {
        s.asked = s.sent = false; /* 请求的原厂重画来了 */
        if (drew == DREW_MENU) s.tries = 0;
        if (view && layer >= 0) hook(true);
    }
    /* 没有接管就没人轮询：画面已经过时的话，自己再请求一次。 */
    if (s.mode != HOOKED && drew != DREW_NOTHING && (ui.view == VIEW_OFF || !overlay_current())) (void)ask(false);
}

/* ---- 发起一帧 ---- */

/* 原厂绘制锁的“只试一次”版本。1 取得，0 原厂暂停绘制，-1 被占用。原厂的解锁会归还两个信号量。 */
static int try_gui_lock(void) {
    if (stock_gui_paused) return 0;
    if (stock_gui_twai_sem(stock_gui_sem_inner, 0) != 0) return -1;
    if (stock_gui_twai_sem(stock_gui_sem_outer, 0) != 0) {
        (void)stock_gui_sig_sem(stock_gui_sem_inner);
        return -1;
    }
    return 1;
}

static void count_stuck(void) {
    COUNT_UP(stuck);
    if (s.stuck < MOST_STUCK) ++s.stuck;
}

static bool closed(void) { return ui.view == VIEW_OFF; }

/* 原厂的刷新流程，但只标记菜单所在的层。交换钩子会在翻转之前把整个表面画满。 */
static Shown present(uint32_t use) {
    uint32_t started = clock_ms(), dropped = 0;
    if (stock_gui_pending()) return LATER_FLIP; /* 上一帧还没翻转完，原厂也不会开始新的 */
    s.sent = false;
    if (!lock_try(overlay_lock())) return LATER_BUSY;
    int lock = try_gui_lock();
    if (lock <= 0) {
        lock_release(overlay_lock());
        return lock ? LATER_LOCKED : LATER_BUSY;
    }
    stock_gui_begin(1);
    /* 只标记一定画得满的层：菜单可能刚被关掉，begin 也可能因为换屏重建了表面。 */
    bool off = closed();
    for (uint32_t i = 0; i < 2u; ++i) {
        int32_t w, h;
        if (!(use >> i & 1u)) continue;
        if (!off && still_there(i) && surface_size(s.display[i], s.surface[i], &w, &h) == SIZE_KNOWN) stock_gui_swap_flags[i] = 1u;
        else dropped |= 1u << i;
    }
    use &= ~dropped;
    s.swapped = s.painted = 0;
    s.forced = (uint8_t)use;
    int flipped = stock_gui_end();
    s.forced = 0;
    lock_release(overlay_lock());
    stock_gui_unlock();
    if (!stock_gui_no_flip_wait()) stock_gui_flip_wait(flipped != 0);

    uint32_t took = clock_ms() - started;
    COUNT_UP(presents);
    diag_time(diag.present_max_ms, started);
    /* 标记了却没有交换的层不在屏幕上；没能标记的层已经不是之前画的那个。 */
    s.full &= (uint8_t)(s.swapped | ~(use | dropped));
    if (s.swapped && s.painted == s.swapped && took < SLOW_MS) {
        s.failures = 0;
        s.sent = true;
        if (dropped && !off) (void)ask(false);
        return SHOWN_YES;
    }
    s.full = 0; /* 原厂重新画过之前，不再发起 */
    if (off) return SHOWN_NO;
    ++s.failures;
    COUNT_UP(present_failed);
    if (took >= STUCK_MS) {
        s.failures = MOST_FAILURES;
        count_stuck();
    }
    return SHOWN_NO;
}

/* 显示一直没有接受我们的帧。原厂的等待有时限，下一帧交给它。 */
static void hand_over(void) {
    s.sent = false;
    s.full = s.tries = 0;
    count_stuck();
    (void)ask(false);
}

static void check_sent(uint32_t now) {
    if (!s.sent) return;
    if (!stock_gui_pending()) s.sent = false;
    else if (now - s.frame_ms >= STUCK_MS) hand_over();
}

/* ---- 绘制任务的轮询 ---- */

/* 菜单已关。屏幕上可能还留着最后一帧：请求原厂重画，之后归还等待点。返回是否还要继续轮询。 */
static bool leave(void) {
    if (s.view && s.tries < MOST_ASKS) {
        (void)ask(false);
        return true;
    }
    s.full = s.view = s.failures = s.late = 0;
    s.sent = false;
    hook(false);
    return s.mode == HOOKED;
}

/* 有原厂消息在等，这时不发起。消息可能连续不断，等不得的事交给原厂重画。 */
static void message_first(void) {
    uint32_t now = clock_ms();
    if (closed()) {
        (void)leave();
        return;
    }
    if (!overlay_current() && now - ui.input_ms >= ASK_MS) (void)ask(false);
    if (now - s.frame_ms >= STUCK_MS) check_sent(now);
}

/* 没有原厂消息。返回 false：等待点已归还，任务可以去睡。 */
static bool idle(void) {
    if (closed()) return leave();
    input_idle();
    if (__atomic_load_n(&ui.rev, __ATOMIC_ACQUIRE) & 1u) return true; /* 状态正改到一半 */
    uint32_t now = clock_ms(), use = repeatable();
    bool able = use && s.failures < MOST_FAILURES && s.stuck < MOST_STUCK, lagging = behind(use);
    bool want = !overlay_current() || (lagging && able) || (now - s.frame_ms >= IDLE_MS && overlay_aged());
    if (!want) {
        s.late = 0;
        check_sent(now);
        if (s.asked) (void)ask(false);
        else if (lagging && s.chased != overlay_scene() && ask(false)) s.chased = overlay_scene(); /* 每个画面只追一次 */
        return true;
    }
    Shown shown = able ? present(use) : SHOWN_NO;
    if (shown >= LATER_BUSY) {
        /* 一般一帧之内就会空出来，下一轮再试。只有原厂的等待更管用时才请求它。 */
        COUNT_UP(present_later);
        if (s.late != shown) {
            s.late = (uint8_t)shown;
            s.late_ms = now;
        }
        if (shown == LATER_FLIP && now - s.late_ms >= STUCK_MS) hand_over();
        else if (shown == LATER_LOCKED && now - s.late_ms >= ASK_MS) (void)ask(false);
        return true;
    }
    s.late = 0;
    if (shown != SHOWN_YES || overlay_repeated()) (void)ask(false);
    return true;
}

/* 代替绘制任务主循环里的收消息。原来的调用永远等待、也不检查结果，所以我们的超时绝不能传出去。 */
static int receive(uint32_t mailbox, void *message, int32_t timeout) {
    if (!session_enter()) {
        __attribute__((musttail)) return stock_gui_recv(mailbox, message, timeout);
    }
    uint32_t seen = clock_ms(), spins = 0;
    while (timeout == -1 && s.mode == HOOKED) {
        int got = stock_gui_recv(mailbox, message, 0);
        if (got == 0) {
            message_first();
            return 0;
        }
        if (got == TIMED_OUT) {
            if (!idle()) break;
            got = stock_gui_recv(mailbox, message, POLL_MS);
            if (got == TIMED_OUT) {
                uint32_t now = clock_ms();
                if (now != seen) {
                    seen = now;
                    spins = 0;
                    continue;
                }
                if (++spins < MOST_SPINS) continue; /* 时钟不走时不能空转 */
            }
        }
        if (got == 0) return 0;
        COUNT_UP(receive_errors);
        s.mode = PASSIVE;
        break;
    }
    if (s.mode == PASSIVE) hook(false);
    /* 直接跳过去而不是调用：任务睡在原厂代码里时，栈上不能有我们的东西。 */
    __attribute__((musttail)) return stock_gui_recv(mailbox, message, timeout);
}
