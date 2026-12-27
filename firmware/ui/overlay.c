#include "overlay.h"

#include "canvas.h"
#include "diag.h"
#include "features.h"
#include "input.h"
#include "lut.h"
#include "menu.h"
#include "present.h"
#include "session.h"
#include "stock.h"
#include "ui.h"

static Lock g_render;
static Scene g_scene;           /* 最近画的内容 */
static struct {
    uint32_t rev, since;        /* 屏幕上的是哪一次改动之后的状态；从什么时候开始 */
    uint32_t number;
    int32_t w, h;               /* 菜单画面大小；0 为没有画过 */
    bool repeated;
} s;

Lock *overlay_lock(void) { return &g_render; }
uint32_t overlay_scene(void) { return s.number; }
bool overlay_repeated(void) { return s.repeated; }

bool overlay_current(void) {
    return s.w && s.rev == __atomic_load_n(&ui.rev, __ATOMIC_ACQUIRE);
}

uint32_t overlay_seen_ms(void) {
    if (!overlay_current()) return 0;
    barrier(); /* 先看到新的状态，再取时刻 */
    return clock_ms() - s.since;
}

bool overlay_size(int32_t *w, int32_t *h) {
    *w = s.w;
    *h = s.h;
    return s.w != 0;
}

static bool notice_over(void) { return clock_ms() - ui.notice_ms >= (ui.notice == NOTICE_UNKNOWN_LINES ? 3u : 1u) * NOTICE_MS; } /* 有几行没认出来，只说这一次，要看得清 */

/* 没有人按键，画面也该换了：换了一块屏幕或显示的方式、短消息到时间了、LUT 套不套得上变了。 */
bool overlay_aged(void) {
    return g_scene.evf != evf_active() || g_scene.doubled != rows_doubled() || (g_scene.notice && notice_over()) || g_scene.lut_idle != lut_idle();
}

void overlay_restarted(void) {
    g_render = (Lock){ 0 };
    s.rev = 0;
    s.w = s.h = 0;
    s.repeated = false;
    ++s.number;
}

/* 取得一份完整一致的状态。界面任务正改到一半时返回 false。 */
static bool take_scene(Scene *to, uint32_t *rev) {
    *rev = __atomic_load_n(&ui.rev, __ATOMIC_ACQUIRE);
    if (*rev & 1u) return false;
    uint8_t rows = k_pages[ui.page].count;
    *to = (Scene){
        .view = ui.view, .page = ui.page, .cursor = ui.cursor < rows ? ui.cursor : 0u, .top = ui.top < rows ? ui.top : 0u,
        .notice = ui.notice && !notice_over() ? ui.notice : NOTICE_NONE, .lines = ui.lines, .evf = evf_active(),
        .missing = (uint8_t)features_missing(), .active = (uint8_t)features_active(),
        .unsaved = keep.unsaved, .save_failed = keep.save_failed, .spare = keep.spare == SPARE_SAVED,
        .recording = keep.apply_later, .later = features_waiting(),
        .lut_idle = lut_idle(), .lut_always_full = lut_always_full(), .plain = keep.plain, .slot = keep.drive + 1u, .doubled = rows_doubled(),
        .settings = keep.settings,
    };
    for (uint32_t i = 0; to->missing && i < SETTING_COUNT; ++i) to->refused[i] = feature_missing((uint8_t)i);
    if (lut_trouble(to->lut_idle)) to->refused[S_COLOR_LUT] = 1;
    if (to->lut_always_full && to->settings.v[S_COLOR_STRENGTH]) to->refused[S_COLOR_STRENGTH] = 1;
    to->whole = to->active && !to->missing && !to->refused[S_COLOR_STRENGTH] && (to->lut_idle == LUT_FITS || to->lut_idle == LUT_SWITCHED_OFF);
    __atomic_thread_fence(__ATOMIC_ACQUIRE);
    return __atomic_load_n(&ui.rev, __ATOMIC_RELAXED) == *rev;
}

static bool differs(const Scene *a, const Scene *b) {
    const uint8_t *p = (const uint8_t *)a, *q = (const uint8_t *)b;
    for (uint32_t i = 0; i < sizeof(Scene); ++i)
        if (p[i] != q[i]) return true;
    return false;
}

int surface_size(uint32_t display, uint32_t surface, int32_t *w, int32_t *h) {
    enum { WIDTH = 0x3057, HEIGHT = 0x3056 };
    int32_t v = 0, known = 0;
    *w = 960;
    *h = 640;
    if (display && surface) {
        if (stock_egl_query(display, surface, WIDTH, &v) && v >= 320 && v <= 1920) *w = v, ++known;
        if (stock_egl_query(display, surface, HEIGHT, &v) && v >= 240 && v <= 1200) *h = v, ++known;
    }
    if (*w < 640 || *h < 480) return SIZE_SMALL;
    return known == 2 ? SIZE_KNOWN : SIZE_ASSUMED;
}

static bool paint_scene(const Scene *next, int32_t surface_w, int32_t surface_h) {
    int32_t w = min32(surface_w, screen_width(next->evf)), h = min32(surface_h, screen_height(next->evf));
    bool same_size = w == s.w && h == s.h;
    if (differs(next, &g_scene)) {
        g_scene = *next;
        ++s.number;
    } else if (same_size && canvas_repeat(surface_w, surface_h)) {
        return true;
    }
    s.w = w;
    s.h = h;
    menu_draw(&g_scene, w, h);
    return canvas_show(surface_w, surface_h, g_scene.doubled);
}

/* 菜单没能画完整，它就不在屏幕上，但按键还会被它吃掉。关掉它，把按键还给原厂。
 * 输入处理正在进行时先不动，那次输入会带来下一帧。 */
static void close_torn(void) {
    COUNT_UP(torn);
    if (!input_begin()) return;
    if (ui.view != VIEW_OFF) {
        COUNT_UP(torn_closed);
        ui_close();
    }
    input_end();
}

static Drew paint(uint32_t display, uint32_t surface, bool ours, bool on_screen, bool *whole) {
    enum { SCISSOR = 0x1131, MASK = 0x1130, COLOR_TRANSFORM = 0x1170 };
    static const uint32_t states[] = { SCISSOR, MASK, COLOR_TRANSFORM };
    int32_t w, h, saved[COUNT(states)];
    s.repeated = false;
    if (ui.view == VIEW_OFF && !ours) {
        canvas_release(); /* 图形内存还给原厂菜单 */
        return DREW_NOTHING;
    }
    int size = surface_size(display, surface, &w, &h);
    if (size == SIZE_SMALL || (ours && size != SIZE_KNOWN)) return DREW_NOTHING;

    Scene next;
    uint32_t rev;
    bool fresh = take_scene(&next, &rev) && next.view != VIEW_OFF;
    if (!fresh) {
        /* 我们发起的帧下面没有原厂画面，必须画满：菜单刚关，或状态正在改，就重复上一次的内容。 */
        if (!s.w || (!ours && ui.view == VIEW_OFF)) return DREW_NOTHING;
        next = g_scene;
        next.doubled = rows_doubled(); /* 内容照旧，但要照屏幕现在的方式放上去 */
        s.repeated = true;
    }
    uint32_t started = clock_ms();
    note_core(&diag.cores[1]);
    for (uint32_t i = 0; i < COUNT(states); ++i) {
        saved[i] = stock_vg_geti(states[i]);
        stock_vg_seti(states[i], 0);
    }
    bool ok = paint_scene(&next, w, h);
    for (uint32_t i = 0; i < COUNT(states); ++i) stock_vg_seti(states[i], saved[i]);
    COUNT_UP(paints);
    diag_time(diag.paint_max_ms, started);
    if (!ok) {
        close_torn();
        return DREW_TORN;
    }
    if (fresh && on_screen && rev != s.rev) {
        s.since = clock_ms();
        barrier(); /* 按键在别的核心上处理：看到新的状态时，时刻已经写好 */
        s.rev = rev;
        diag.latency[diag.latency_at[0]++ % COUNT(diag.latency)] = clock_ms() - ui.input_ms;
    }
    *whole = size == SIZE_KNOWN;
    return DREW_MENU;
}

void ui_on_swap(uint32_t display, uint32_t surface) {
    if (!session_enter()) return;
    bool ours = present_owns(surface), whole = false;
    if (!ours && !lock_try(&g_render)) {
        COUNT_UP(busy);
        return;
    }
    Drew drew = paint(display, surface, ours, present_on_screen(surface), &whole);
    present_swapped(display, surface, drew, whole);
    if (!ours) lock_release(&g_render);
}
