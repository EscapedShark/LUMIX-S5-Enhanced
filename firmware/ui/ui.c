#include "ui.h"

#include "canvas.h"
#include "clock.h"
#include "diag.h"
#include "input.h"
#include "lut.h"
#include "overlay.h"
#include "present.h"
#include "stock.h"

void ui_edit(void) { __atomic_add_fetch(&ui.rev, 1u, __ATOMIC_ACQ_REL); }
void ui_edited(void) { __atomic_add_fetch(&ui.rev, 1u, __ATOMIC_ACQ_REL); }

void ui_notice(uint8_t notice) {
    ui.notice = notice;
    ui.notice_ms = clock_ms();
}

void ui_open(void) {
    ui_edit();
    ui.view = VIEW_MENU;
    ui.cursor = ui.top = 0;
    ui.notice = NOTICE_NONE;
    if (keep.unknown) { /* 改完文件直接取电池的，看不到“重新读取设置”的结果：头一次打开菜单时说 */
        ui.lines = keep.unknown;
        ui_notice(NOTICE_UNKNOWN_LINES);
        keep.unknown = 0;
    }
    ui_edited();
    lut_resume(); /* 菜单里写着选了哪个 LUT，画面就该是那个样子 */
    COUNT_UP(opens);
    present_wake(true);
}

void ui_close(void) {
    if (ui.view == VIEW_OFF) return;
    ui_edit();
    ui.view = VIEW_OFF;
    ui.notice = NOTICE_NONE;
    ui_edited();
    present_wake(false); /* 屏幕上还欠一帧原厂画面 */
}

/* 原厂系统从它自己的画面开始：没有打开的菜单，没有按住的键，图形环境也是新的。 */
void ui_restarted(void) {
    ui = (Ui){ .rev = (ui.rev | 1u) + 1u, .page = ui.page < PAGE_COUNT ? ui.page : 0u };
    input_restarted();
    canvas_restarted();
    overlay_restarted();
    present_restarted();
}

bool evf_active(void) {
    uint32_t d = stock_display;
    return d == 2u || (d != 1u && stock_display_fallback == 1u);
}

/* “LVF帧率”选了 120 帧/秒，又在拍照的档位上、没有录像、不在回放、没有接 HDMI 时，取景器是这样。
 * 不查这些条件，只看原厂界面现在用哪种方式：它只在原厂重画的开头改，屏幕取表面的哪一块也在那时一起换，然后才开始画。
 * 我们画的时候都在同一个任务里、在那以后，所以它说的总是这一帧会怎样显示。那些条件变得更早，那时屏幕还没有换。 */
bool rows_doubled(void) {
    enum { EVF_120 = 12 };
    return stock_gui_panel == EVF_120;
}

bool in_live_view(void) {
    enum { LIVE = 0x1001 };
    uint16_t screen = stock_gui_screen;
    if (stock_play_mode == 2u || stock_osd_screen != LIVE || (screen && screen != LIVE)) return false;
    static const uint8_t flags[] = { 0, 1, 2, 4, 5, 0x43, 0x44 };
    for (uint32_t i = 0; i < COUNT(flags); ++i)
        if (stock_osd_state[flags[i]]) return false;
    return true;
}
