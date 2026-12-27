/* 主程序入口。启动段把整个程序读进内存后调用一次；之后全靠原厂系统的回调。 */
#include "diag.h"
#include "loader.h"
#include "lut.h"
#include "session.h"
#include "settings.h"
#include "ui.h"

extern uint8_t __bss_start[], __bss_end[];

__attribute__((section(".text.entry"))) void main_entry(LoaderTable *table);
void main_entry(LoaderTable *table) {
    uint32_t started = clock_ms();
    for (uint32_t *p = (uint32_t *)(void *)__bss_start; p < (uint32_t *)(void *)__bss_end; ++p) *p = 0u;
    diag_start();
    settings_start(table->drive);
    lut_start(table->drive);
    session_start();
    ui.page = 0u; /* 取过电池，这里的内容不确定 */

    table->on_swap = ui_on_swap;
    table->on_setup_menu = ui_on_setup_menu;
    table->on_event = ui_on_event;
    table->on_touch = ui_on_touch;
    table->on_raw = ui_on_raw;
    table->on_fn_lut = 0; /* 到这里时原厂的列表已经打开，太晚了，见 input.c 的 ui_on_fn() */
    table->on_jpeg = 0; /* 相机拍照不经过这里，LUT 走图像处理硬件，见 lut.c */
    table->on_key = 0;
    table->on_style_gate = 0;
    diag.load_ms[0] = clock_ms() - started;
}
