/* 按键、拨盘和触摸。全部在原厂界面任务里运行。 */
#include "input.h"

#include "clock.h"
#include "diag.h"
#include "features.h"
#include "lut.h"
#include "menu.h"
#include "overlay.h"
#include "present.h"
#include "session.h"
#include "stock.h"
#include "ui.h"

#define SHUTTER 0x300u          /* 原始按键状态里的半按与全按 */
#define VERIFY_MS 1000u
#define RETRY_MS 10000u         /* 上次没写成功：隔这么久再试，免得每次按键都卡一下 */
#define CONFIRM_MS 500u         /* 确认页出来这么久以后才能确认：连按、连点时，最后一下本来不是冲它去的 */

enum { TAP_SLOP = 14, STEP = 34 };
enum { ON_NOTHING, ON_PAGES, ON_ROW };
enum { UNDECIDED, SIDEWAYS, UPDOWN };

static Lock g_control;
static bool g_close_soon;       /* 快门已按下，但当时没拿到修改权 */
static uint32_t g_verified_ms, g_saved_ms;
static struct {
    bool ours, direct, armed;   /* 从我们的画面开始；坐标是像素；还算一次点按 */
    uint8_t on, what, row, page, axis;
    int32_t x, y;               /* 起点；滚动时跟着手指走 */
} g_touch;

void input_restarted(void) {
    g_control = (Lock){ 0 };
    g_close_soon = false;
    g_verified_ms = clock_ms();
    g_touch.ours = g_touch.on = 0;
}

bool input_begin(void) {
    if (lock_try(&g_control)) return true;
    COUNT_UP(busy);
    return false;
}

void input_end(void) {
    lock_release(&g_control);
    if (g_close_soon && lock_try(&g_control)) {
        g_close_soon = false;
        ui_close();
        lock_release(&g_control);
    }
}

/* ---- 动作 ---- */

static const Row *current_row(void) { return &k_pages[ui.page].rows[ui.cursor]; }

static void show_view(uint8_t view) {
    ui_edit();
    ui.view = view;
    ui_edited();
}

static void go_to_page(uint8_t page) {
    if (page == ui.page) return;
    ui_edit();
    ui.page = page;
    ui.cursor = ui.top = 0;
    ui_edited();
}

static void go_to_row(uint8_t row) {
    int32_t rows = menu_rows(screen_height(evf_active())), count = k_pages[ui.page].count;
    int32_t shown = menu_first(ui.top, ui.cursor, rows, count); /* 现在从第几行开始显示。刚从取景器换到后屏时，和 top 不一样 */
    ui_edit();
    ui.cursor = row;
    ui.top = (uint8_t)menu_first(shown, row, rows, count);
    ui_edited();
}

static void change_value(uint8_t id, int32_t step) {
    uint32_t count = k_settings[id].count, value = keep.settings.v[id];
    if (id == S_COLOR_LUT) {
        value = step ? lut_step((uint8_t)value, step) : lut_next_series((uint8_t)value); /* 有几十个，SET 一组一组地跳 */
    } else {
        value = (value + (step < 0 ? count - 1u : 1u)) % count;
    }
    ui_edit();
    settings_set(id, (uint8_t)value);
    features_apply();
    ui_edited();
    features_settle();
}

/* 写卡，并显示结果。 */
static void write_card(void) {
    bool ok = settings_save();
    ui_edit();
    ui_notice(ok ? keep.save_failed ? NOTICE_OTHER_FAILED : NOTICE_SAVED : keep.spare == SPARE_SAVED ? NOTICE_SAVED_SPARE : NOTICE_SAVE_FAILED);
    ui_edited();
}

/* 录像中不读写卡，视频正往上面写。记成还没保存，录完回到取景，由 housekeeping() 补上。 */
static void save(void) {
    settings_touch();
    if (!stock_recording) {
        write_card();
        return;
    }
    ui_edit();
    features_apply(); /* 只是记着录完要再看一次，画面上的“录完会自动保存”到时候才会换掉 */
    ui_notice(NOTICE_SAVE_LATER);
    ui_edited();
}

static void reload(void) {
    if (stock_recording) {
        ui_edit();
        ui_notice(NOTICE_RELOAD_LATER);
        ui_edited();
        return;
    }
    ui_edit();
    int32_t unknown = settings_reload();
    if (unknown >= 0 || card_has(keep.drive, LUT_FILE)) lut_start(keep.drive); /* 设置没读到时，LUT 文件也可能换了；卡拿走时，已经读进来的留着 */
    features_apply();
    if (unknown > 0) ui.lines = (uint8_t)min32(unknown, 255);
    ui_notice(unknown < 0 ? NOTICE_RELOAD_FAILED : unknown ? NOTICE_UNKNOWN_LINES : NOTICE_RELOADED);
    ui_edited();
    features_settle();
}

static void reset(void) {
    ui_edit();
    settings_reset();
    ui.view = VIEW_MENU;
    features_apply();
    ui_notice(NOTICE_RESET);
    ui_edited();
    features_settle();
    if (!stock_recording && !settings_save()) write_card(); /* 再试一次，并显示结果 */
}

static void confirm(void) {
    if (overlay_seen_ms() >= CONFIRM_MS) reset();
}

/* 左右、SET 或点按当前行。step 为 0 表示确认。 */
static void activate(int32_t step) {
    const Row *row = current_row();
    if (row->kind == ROW_SETTING) {
        change_value(row->id, step);
        return;
    }
    if (step) return; /* 左右键不触发动作，避免误操作 */
    switch (row->id) {
    case A_SAVE: save(); break;
    case A_RELOAD: reload(); break;
    case A_RESET: show_view(VIEW_CONFIRM); break;
    default: break;
    }
}

/* ---- 按键 ---- */

enum { KEY_EVENT = 0x0F000002, RELEASED = 2 };

static void press(uint32_t key) {
    enum { UP = 1, DOWN, LEFT, RIGHT, OK, BACK, INFO, PREVIOUS, NEXT };
    static const uint8_t map[0x62] = {
        [3] = LEFT, [0x5E] = LEFT, [4] = RIGHT, [0x5F] = RIGHT, [5] = UP, [0x60] = UP, [6] = DOWN, [0x61] = DOWN,
        [7] = OK, [0x48] = OK, [8] = BACK, [10] = BACK, [9] = INFO,
        [0x0E] = UP, [0x0F] = DOWN,                                     /* 背面转盘 */
        [0x10] = PREVIOUS, [0x11] = NEXT, [0x1A] = PREVIOUS, [0x1B] = NEXT, /* 顶部后拨盘 */
        [0x1E] = PREVIOUS, [0x1F] = NEXT, [0x2C] = PREVIOUS, [0x2D] = NEXT, /* 前拨盘 */
    };
    uint8_t what = key < sizeof(map) ? map[key] : 0u, count = k_pages[ui.page].count;
    if (ui.view == VIEW_HELP) {
        if (what == INFO || what == OK || what == BACK) show_view(VIEW_MENU);
        return;
    }
    if (ui.view == VIEW_CONFIRM) {
        if (what == OK) confirm();
        else if (what == BACK) show_view(VIEW_MENU);
        return;
    }
    switch (what) {
    case UP: go_to_row(ui.cursor ? (uint8_t)(ui.cursor - 1u) : (uint8_t)(count - 1u)); break;
    case DOWN: go_to_row(ui.cursor + 1u < count ? (uint8_t)(ui.cursor + 1u) : 0u); break;
    case LEFT: activate(-1); break;
    case RIGHT: activate(1); break;
    case OK: activate(0); break;
    case INFO: show_view(VIEW_HELP); break;
    case PREVIOUS: go_to_page((uint8_t)((ui.page + PAGE_COUNT - 1u) % PAGE_COUNT)); break;
    case NEXT: go_to_page((uint8_t)((ui.page + 1u) % PAGE_COUNT)); break;
    case BACK: ui_close(); break;
    default: break;
    }
}

int ui_on_event(uint32_t event, uint32_t param, uint32_t extra) {
    (void)extra;
    if (!session_enter() || ui.view == VIEW_OFF || event != KEY_EVENT) return 0;
    uint32_t key = param & 0xFFu, started = clock_ms();
    if (key <= 1u) { /* 快门：立刻让开，这个键交还原厂 */
        ui_close();
        return 0;
    }
    if (param >> 16 == RELEASED) return 1;
    if (!input_begin()) return 1;
    ui.input_ms = started;
    COUNT_UP(inputs);
    press(key);
    diag_time(diag.input_max_ms, started);
    input_end();
    present_wake(false);
    return 1;
}

/* ---- 原始按键状态 ----
 * 每组按键四个字：按着的、刚按下、重复、刚松开；各组在第 0、4、8、18 个字。
 * 只有按键或拨盘有变化时才来一次。 */

static bool all_keys_up(const uint32_t *s) {
    return !(s[0] & SHUTTER) && !(s[1] | s[2] | s[5] | s[6] | s[9] | s[10] | s[19] | s[20]);
}

/* 当时要等录像停止、或等取景切换完的改动，现在补上。 */
static void catch_up(void) {
    if (!features_due()) return;
    ui_edit();
    features_apply();
    ui_edited();
    g_verified_ms = clock_ms();
}

/* 按键只在变化时才来。菜单开着时绘制任务一直在轮询，由它带动，不用等下一次按键。 */
void input_idle(void) {
    lut_resume(); /* 录像中打开的菜单，现在录完了 */
    if (!features_due() || !input_begin()) return;
    catch_up();
    input_end();
}

/* 没有按键在等着处理时，做要花时间或需要原厂菜单代码配合的事。 */
static void housekeeping(void) {
    uint32_t now = clock_ms();
    note_core(&diag.cores[0]);
    if (stock_recording) return;
    catch_up();
    features_settle();
    if (ui.view != VIEW_OFF || !in_live_view()) return;
    if (lut_unfinished()) {
        lut_start(keep.drive);
        features_apply();
    }
    if (keep.unsaved && (keep.spare == SPARE_NOT_TRIED || now - g_saved_ms >= RETRY_MS)) {
        g_saved_ms = now;
        (void)settings_save();
    }
    if (now - g_verified_ms >= VERIFY_MS) {
        g_verified_ms = now;
        features_apply(); /* 原厂有的数据会被重新载入，定期核对并补上 */
    }
}

void ui_on_raw(uint32_t source, uint32_t *state) {
    (void)source;
    if (state) session_keys(state);
    if (!session_enter() || !state) return;
    bool shutter = state[1] & SHUTTER;
    if (shutter && ui.view != VIEW_OFF) g_close_soon = true;
    if (!input_begin()) return;
    if (!shutter && all_keys_up(state)) housekeeping();
    input_end(); /* 需要关闭菜单时在这里关 */
    present_check();
}

int ui_on_setup_menu(void) {
    if (!session_enter() || !input_begin()) return 1;
    ui.input_ms = clock_ms();
    ui_open();
    input_end();
    return 1;
}

/* 松开 Fn 键，原厂正要打开这一项的列表。设成“LUT选择”，又有我们的 LUT 可切换，就只切换，不打开列表，和原厂自己那些按一下就换的功能一样。
 * 底座在列表打开以后还有一个回调（on_fn_lut），不能等到那里：按键已经归列表管，画面上却没有列表，再按 Fn 没有反应，
 * 左键和 SET 会打开原厂的 LUT 菜单。
 * 没有切换成的交还原厂，V-Log 时它会打开自己的 LUT 列表；别的格调它本来就不会打开，这里也不打开。 */
void ui_on_fn(uint32_t kind, uint32_t item) {
    if (item == FN_LUT_SELECT) {
        if (session_enter() && ui.view == VIEW_OFF && lut_toggle()) return;
        if (!stock_is_vlog(0u, stock_photo_style)) return;
    }
    stock_open_item(kind, item);
}

/* ---- 触摸 ----
 * packet：[0] 横、[1] 纵、[4] 状态（1 按下，2 抬起，3 移动，0 取消）。 */

static int32_t distance(int32_t v) { return v < 0 ? -v : v; }

static void touch_down(int32_t w, int32_t h, int32_t x, int32_t y) {
    g_touch.on = ON_NOTHING;
    if (!overlay_current()) return; /* 手指点的画面已经过时 */
    Hit hit = menu_hit(w, h, x, y);
    g_touch.x = x;
    g_touch.y = y;
    switch (hit.what) {
    case HIT_PAGE:
        g_touch.on = ON_PAGES;
        go_to_page(hit.index);
        break;
    case HIT_LABEL:
    case HIT_LESS:
    case HIT_VALUE:
    case HIT_MORE:
        g_touch.on = ON_ROW;
        g_touch.what = hit.what;
        g_touch.row = hit.index;
        g_touch.page = ui.page;
        g_touch.axis = UNDECIDED;
        /* 点名称只是选中；点已选中的行，或点取值一栏，才会改变取值。 */
        g_touch.armed = hit.what != HIT_LABEL || hit.index == ui.cursor;
        if (hit.index != ui.cursor) go_to_row(hit.index);
        break;
    case HIT_HELP: show_view(VIEW_HELP); break;
    case HIT_EXIT: ui_close(); break;
    case HIT_CONFIRM: confirm(); break;
    case HIT_CANCEL:
    case HIT_BACK: show_view(VIEW_MENU); break;
    default: break;
    }
}

static void drag_rows(int32_t h, int32_t y) {
    int32_t count = k_pages[ui.page].count, rows = menu_rows(h), dy = y - g_touch.y;
    if (count <= rows) { /* 整页都在：光标跟着手指 */
        int32_t row = menu_row_at(h, y);
        if (row >= 0 && row != ui.cursor) go_to_row((uint8_t)row);
        return;
    }
    int32_t steps = dy / STEP;
    if (!steps) return;
    g_touch.y += steps * STEP;
    int32_t row = max32(0, min32(count - 1, ui.cursor - steps));
    if (row != ui.cursor) go_to_row((uint8_t)row);
}

static void touch_move(int32_t w, int32_t h, int32_t x, int32_t y) {
    if (g_touch.on == ON_PAGES) {
        Hit hit = menu_hit(w, h, 0, y);
        if (hit.what == HIT_PAGE) go_to_page(hit.index);
        return;
    }
    int32_t dx = x - g_touch.x, dy = y - g_touch.y;
    if (g_touch.axis == UNDECIDED && (distance(dx) >= TAP_SLOP || distance(dy) >= TAP_SLOP)) {
        g_touch.armed = false;
        g_touch.axis = g_touch.what != HIT_LABEL && distance(dx) * 2 >= distance(dy) * 3 ? SIDEWAYS : UPDOWN;
    }
    if (g_touch.axis == UPDOWN) drag_rows(h, y);
    if (g_touch.axis == SIDEWAYS && distance(dx) >= STEP && ui.cursor == g_touch.row) {
        g_touch.x = x;
        if (row_adjustable(current_row())) activate(dx > 0 ? 1 : -1);
    }
}

static void touch_up(int32_t w, int32_t h, int32_t x, int32_t y, bool no_position) {
    int32_t dx = distance(x - g_touch.x), dy = distance(y - g_touch.y);
    /* 有的来源只在抬起时才给出一次大的纵向位移：那是滚动，不是点按。 */
    if (!no_position && dy >= STEP && dy >= dx && g_touch.axis != SIDEWAYS) {
        g_touch.axis = UPDOWN;
        touch_move(w, h, x, y);
        return;
    }
    if (g_touch.armed && (no_position || (dx < TAP_SLOP && dy < TAP_SLOP)) && ui.cursor == g_touch.row)
        activate(g_touch.what == HIT_LESS ? -1 : g_touch.what == HIT_MORE ? 1 : 0);
}

static void touch(const uint16_t *packet) {
    enum { DOWN = 1, UP = 2, MOVE = 3 };
    int32_t w, h, x = packet[0], y = packet[1];
    uint16_t state = packet[4];
    if (evf_active() || !overlay_size(&w, &h)) { /* 眼睛贴着取景器时不理会后屏 */
        g_touch.on = ON_NOTHING;
        return;
    }
    if (state == DOWN) g_touch.direct = x > 640 || y > 480;
    bool no_position = !x && !y;
    if (!g_touch.direct) { /* 常规坐标是 640x480 */
        x = x * w / 640;
        y = y * h / 480;
    }
    x = min32(x, w - 1);
    y = min32(y, h - 1);
    if (state == DOWN) {
        touch_down(w, h, x, y);
        return;
    }
    bool same_place = ui.view == VIEW_MENU && (g_touch.on != ON_ROW || ui.page == g_touch.page);
    if (g_touch.on != ON_NOTHING && same_place) {
        if (state == MOVE) touch_move(w, h, x, y);
        else if (state == UP && g_touch.on == ON_ROW) touch_up(w, h, x, y, no_position);
    }
    if (state != MOVE || !same_place) g_touch.on = ON_NOTHING;
}

int ui_on_touch(uint16_t *packet) {
    if (!session_enter() || !packet) return 0;
    bool shown = ui.view != VIEW_OFF, down = packet[4] == 1u;
    if (down) g_touch.ours = shown;
    if (!shown && !g_touch.ours) return 0;
    uint32_t started = clock_ms();
    if (packet[4] != 1u && packet[4] != 3u) g_touch.ours = false; /* 这一次触摸到此为止 */
    if (!input_begin()) {
        g_touch.on = ON_NOTHING; /* 被打断的手势不能再算点按 */
        return 1;
    }
    if (shown) {
        ui.input_ms = started;
        COUNT_UP(inputs);
        touch(packet);
        diag_time(diag.input_max_ms, started);
    }
    input_end();
    if (shown) present_wake(false);
    return 1;
}
