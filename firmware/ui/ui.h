#pragma once
/* 菜单。底座加载器的回调从这里进来。 */
#include "defs.h"
#include "layout.h"
#include "settings.h"

enum { VIEW_OFF, VIEW_MENU, VIEW_HELP, VIEW_CONFIRM };
enum {
    NOTICE_NONE, NOTICE_SAVED, NOTICE_SAVE_FAILED, NOTICE_RESET, NOTICE_RELOADED, NOTICE_RELOAD_FAILED,
    NOTICE_SAVED_SPARE, NOTICE_SAVE_LATER, NOTICE_RELOAD_LATER, NOTICE_UNKNOWN_LINES, NOTICE_OTHER_FAILED, NOTICES
};

/* 菜单当前显示什么。界面任务修改，原厂绘制任务读取。
 * rev 在修改过程中是奇数，改完加到下一个偶数：读的一方据此判断拿到的是不是一份完整的状态。 */
typedef struct {
    uint32_t rev;
    uint8_t view, page, cursor, top;
    uint8_t notice;             /* 标题栏的短消息，显示 NOTICE_MS */
    uint8_t lines;              /* NOTICE_UNKNOWN_LINES：有几行 */
    uint32_t notice_ms;
    uint32_t input_ms;          /* 最近一次改动对应的输入到达的时刻 */
} Ui;
#define ui (*(Ui *)(uintptr_t)UI_AT)
#define NOTICE_MS 2000u

/* 所有对 ui 和设置的修改都放在这一对调用之间。 */
void ui_edit(void);
void ui_edited(void);
void ui_notice(uint8_t notice);

void ui_open(void);
void ui_close(void);
void ui_restarted(void);            /* 载入时，以及每次开机 */

bool evf_active(void);              /* 画面在取景器里 */
bool rows_doubled(void);            /* 取景器每秒 120 帧：只显示表面的上半，每一行重复一次 */
/* 界面表面是 1024x768：取景器全部显示，后屏只显示左上角的 960x640。取景器每秒 120 帧时也照 768 行排版，画好再纵向压一半。 */
static inline int32_t screen_width(bool evf) { return evf ? 1024 : 960; }
static inline int32_t screen_height(bool evf) { return evf ? 768 : 640; }
bool in_live_view(void);            /* 取景画面，没有打开原厂菜单，不在回放 */

/* 底座回调 */
void ui_on_swap(uint32_t display, uint32_t surface);
int ui_on_setup_menu(void);
int ui_on_event(uint32_t event, uint32_t param, uint32_t extra);
int ui_on_touch(uint16_t *packet);
void ui_on_raw(uint32_t source, uint32_t *state);

/* 代替原厂打开一项设置的列表那一步，参数见 catalog/stock.py。由补丁表接入。 */
void ui_on_fn(uint32_t kind, uint32_t item);
