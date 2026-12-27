#include "menu.h"

#include "canvas.h"
#include "diag.h"
#include "lut.h"
#include "text.h"

/* ---- 尺寸 ---- */

enum {
    MARGIN = 24, GAP = 24,              /* 离屏幕边多远；并排的两段文字隔多远 */
    HEAD = 70, FOOT = 66, LIST_TOP = HEAD + 1,
    ARROW_W = 56, TAB_MOST = 90,
    LINE = TEXT_HEIGHT + 8,             /* 说明的行距 */
};
static const Words k_name = { "S5 增强", "S5 Enhanced" }, k_help = { "DISP 说明", "DISP Help" }, k_exit = { "退出", "Exit" };

/* 同一句话的两种语言，挑出要用的。 */
static const char *pick(uint32_t lang, const char *chinese, const char *english) { return lang == ENGLISH ? english : chinese; }

static int32_t side_width(int32_t w) { return w >= 1000 ? 140 : 118; }
static int32_t tab_height(int32_t h) { return min32(TAB_MOST, (h - LIST_TOP - FOOT) / (int32_t)PAGE_COUNT); }
int32_t menu_rows(int32_t h) { return h >= 740 ? 7 : 6; }
int32_t menu_row_height(int32_t h) { return (h - LIST_TOP - FOOT) / menu_rows(h); }
static int32_t foot_text(int32_t h) { return h - FOOT + (FOOT - TEXT_HEIGHT) / 2; }

/* 标题栏右边的两个按钮，从哪里开始。 */
static int32_t exit_left(int32_t w, uint32_t lang) { return w - MARGIN - text_width(k_exit[lang]); }
static int32_t help_left(int32_t w, uint32_t lang) { return exit_left(w, lang) - 36 - text_width(k_help[lang]); }

int32_t menu_first(int32_t top, int32_t cursor, int32_t rows, int32_t count) {
    top = max32(min32(top, cursor), cursor - rows + 1);
    return max32(0, min32(top, count - rows));
}

/* 取值一栏：左箭头、文字、右箭头，再往右是滚动条。 */
static int32_t value_width(uint32_t lang) { return (int32_t)(lang == ENGLISH ? MENU_VALUE_ENGLISH : MENU_VALUE); }
static int32_t value_right(int32_t w) { return w - 16 - ARROW_W; }
static int32_t value_left(int32_t w, uint32_t lang) { return value_right(w) - value_width(lang); }

bool row_adjustable(const Row *row) { return row->kind == ROW_SETTING; }

/* 确认框的两个按钮。要在“恢复默认设置”那一行的下面：手指在那一行上多点了一下，不能正好点中“确认”。 */
enum { BUTTON_W = 270, BUTTON_H = 96, BUTTON_DOWN = 192, BUTTON_OFF = 165 };

/* ---- 触摸命中 ---- */

static bool inside(int32_t v, int32_t from, int32_t size) { return v >= from && v < from + size; }

int32_t menu_row_at(int32_t h, int32_t y) {
    int32_t rows = menu_rows(h), count = k_pages[ui.page].count, row = (y - LIST_TOP) / menu_row_height(h);
    if (y < LIST_TOP || row >= rows) return -1;
    row += menu_first(ui.top, ui.cursor, rows, count);
    return row < count ? row : -1;
}

Hit menu_hit(int32_t w, int32_t h, int32_t x, int32_t y) {
    uint32_t lang = language(&keep.settings);
    if (ui.view == VIEW_HELP) return (Hit){ HIT_BACK, 0 };
    if (ui.view == VIEW_CONFIRM) {
        if (!inside(y, h / 2 + BUTTON_DOWN, BUTTON_H)) return (Hit){ 0, 0 };
        if (inside(x, w / 2 - BUTTON_OFF - BUTTON_W / 2, BUTTON_W)) return (Hit){ HIT_CONFIRM, 0 };
        if (inside(x, w / 2 + BUTTON_OFF - BUTTON_W / 2, BUTTON_W)) return (Hit){ HIT_CANCEL, 0 };
        return (Hit){ 0, 0 };
    }
    if (y < HEAD) return (Hit){ x >= exit_left(w, lang) - 18 ? HIT_EXIT : x >= help_left(w, lang) - 18 ? HIT_HELP : HIT_NOTHING, 0 };
    if (x < side_width(w)) {
        int32_t page = (y - LIST_TOP) / tab_height(h);
        return page < PAGE_COUNT ? (Hit){ HIT_PAGE, (uint8_t)page } : (Hit){ 0, 0 };
    }
    int32_t row = menu_row_at(h, y);
    if (row < 0) return (Hit){ 0, 0 };
    int32_t left = value_left(w, lang);
    uint8_t what = x < left - ARROW_W ? HIT_LABEL : x < left ? HIT_LESS : x < value_right(w) ? HIT_VALUE : HIT_MORE;
    if (what != HIT_LABEL && !row_adjustable(&k_pages[ui.page].rows[row])) what = HIT_VALUE;
    return (Hit){ what, (uint8_t)row };
}

/* ---- 绘制 ---- */

static const uint16_t k_accents[] = { RGB(255, 184, 38), RGB(48, 214, 255), RGB(46, 222, 142) };

static void centered(int32_t x, int32_t y, const char *text, uint16_t ink) { canvas_text(x - text_width(text) / 2, y, text, ink); }

/* 标题栏左边：名称和一句状态。放不下两样时只留状态。 */
static void draw_status(const Scene *s, int32_t w, uint16_t accent) {
    static const Words notices[NOTICES] = {
        [NOTICE_SAVED] = { "设置已保存", "Settings saved" },
        [NOTICE_SAVE_FAILED] = { "没有保存成功，请检查存储卡", "Not saved. Check the card" },
        [NOTICE_RESET] = { "已恢复默认设置", "Defaults restored" },
        [NOTICE_RELOADED] = { "已重新读取设置", "Settings reloaded" },
        [NOTICE_RELOAD_FAILED] = { "程序卡上没有完整的 S5X.TXT", "Program card: no complete S5X.TXT" },
        [NOTICE_SAVED_SPARE] = { "程序卡写不进，已存到另一张卡", "Saved to the other card only" },
        [NOTICE_OTHER_FAILED] = { "另一张卡写不进，请检查后再保存", "Other card not saved. Check & retry" },
        [NOTICE_SAVE_LATER] = { "录完会自动保存", "Will be saved after recording" },
        [NOTICE_RELOAD_LATER] = { "正在录像，停止后再读取", "Stop recording, then reload" },
    };
    uint32_t lang = language(&s->settings);
    char buffer[48];
    const char *text = buffer;
    uint16_t ink = INK_DIM;
    Text t = { buffer, sizeof(buffer), 0 };
    text_add(&t, "");
    if (s->notice == NOTICE_UNKNOWN_LINES) {
        text_add(&t, pick(lang, "S5X.TXT 有 ", "S5X.TXT bad lines: "));
        text_number(&t, s->lines);
        text_add(&t, pick(lang, " 行没认出，用默认值", ". Defaults used"));
        ink = INK_ALERT;
    } else if (s->notice) {
        bool good = s->notice == NOTICE_SAVED || s->notice == NOTICE_RESET || s->notice == NOTICE_RELOADED || s->notice == NOTICE_SAVE_LATER;
        text = notices[s->notice][lang];
        ink = good ? accent : INK_ALERT;
    } else if (s->later) {
        text = pick(lang, "正在录像，停止后生效", "Takes effect after recording");
        ink = INK_ALERT;
    } else if (s->save_failed == SAVE_EDITED) { /* 没存好的只有这里说；没生效的，那一行自己也是红的 */
        text = pick(lang, "S5X.TXT 改过，请重新读取或保存", "S5X.TXT was edited. Reload or save");
        ink = INK_ALERT;
    } else if (s->save_failed == SAVE_FAILED) {
        text = s->spare ? notices[NOTICE_SAVED_SPARE][lang] : pick(lang, "设置还没有保存到存储卡", "Settings not saved to card");
        ink = INK_ALERT;
    } else if (s->save_failed == SAVE_OTHER) {
        text = notices[NOTICE_OTHER_FAILED][lang];
        ink = INK_ALERT;
    } else if (s->plain) {
        text = pick(lang, "这次开机一项都没打开，下次照旧", "Everything is off until restart");
        ink = INK_ALERT;
    } else if (s->missing == 1u && s->lut_idle == LUT_GONE) { /* 只是卡上没有那个 LUT，不是哪一组改动出了问题 */
        text = pick(lang, "选的 LUT 不在存储卡上", "Chosen LUT is not on the card");
        ink = INK_ALERT;
    } else if (s->missing) {
        text_number(&t, s->missing);
        text_add(&t, pick(lang, " 组改动没能生效", " change(s) not applied"));
        ink = INK_ALERT;
    } else if (s->unsaved) {
        text = s->recording ? notices[NOTICE_SAVE_LATER][lang] : pick(lang, "回到取景后自动保存", "Will save in Live View");
    } else if (s->whole) {
        text = pick(lang, "已生效", "Active");
    }
    int32_t y = (HEAD - TEXT_HEIGHT) / 2, after = MARGIN + text_width(k_name[lang]) + GAP;
    bool both = after + text_width(text) + GAP <= help_left(w, lang);
    if (both) canvas_text(MARGIN, y, k_name[lang], INK_TEXT);
    canvas_text(both ? after : MARGIN, y, text, ink);
}

/* 取值一栏的文字。返回是否高亮（功能打开）。 */
static bool value_text(const Scene *s, const Row *row, Text *t) {
    uint32_t lang = language(&s->settings);
    if (row->kind == ROW_SETTING) {
        const SettingInfo *k = &k_settings[row->id];
        uint8_t v = s->settings.v[row->id];
        char own[32];
        bool named = row->id == S_COLOR_LUT && lut_name(v, own, sizeof(own)); /* 卡上的 LUT 显示它自己的名称 */
        text_add(t, named ? own : k->names[v < k->count ? v : 0u][lang]);
        bool idle = !s->settings.v[S_COLOR_ON] && (row->id == S_COLOR_LUT || row->id == S_COLOR_STRENGTH); /* 开关没有打开 */
        return v != k->fallback && !idle;
    }
    if (row->id == A_ABOUT) {
        text_add(t, k_build);
        text_add(t, " · ");
        text_number(t, s->active);
        text_add(t, pick(lang, " 组", " active"));
        return true;
    }
    text_add(t, row->value[lang]);
    if (row->id == A_RELOAD) text_number(t, s->slot); /* 两张卡时，看得出读的是哪张 */
    return false;
}

/* 去掉末尾的字，直到放得下。 */
static void shorten(Text *t, int32_t most) {
    while (t->used && text_width(t->to) > most) {
        do --t->used;
        while (t->used && ((uint8_t)t->to[t->used] & 0xC0u) == 0x80u);
        t->to[t->used] = 0;
    }
}

static void draw_list(const Scene *s, int32_t w, int32_t h, uint16_t accent) {
    const PageInfo *page = &k_pages[s->page];
    uint32_t lang = language(&s->settings);
    int32_t side = side_width(w), rows = menu_rows(h), step = menu_row_height(h);
    int32_t left = value_left(w, lang), right = value_right(w), room = value_width(lang), first = menu_first(s->top, s->cursor, rows, page->count);
    for (int32_t i = 0; i < rows && first + i < page->count; ++i) {
        const Row *row = &page->rows[first + i];
        bool chosen = first + i == s->cursor;
        int32_t above = LIST_TOP + i * step, y = above + (step - TEXT_HEIGHT) / 2;
        char buffer[64];
        Text t = { buffer, sizeof(buffer), 0 };
        bool lit = value_text(s, row, &t);
        if (chosen) canvas_rect(side, above + 8, 6, step - 16, accent);
        canvas_text(side + 26, y, row->label[lang], chosen ? accent : INK_TEXT);
        if (chosen && row_adjustable(row)) {
            centered(left - ARROW_W / 2, y, "<", accent);
            centered(right + ARROW_W / 2, y, ">", accent);
        }
        bool refused = row->kind == ROW_SETTING && s->refused[row->id];
        const char *mark = pick(lang, " 未生效", ", inactive");
        if (refused && text_width(buffer) + text_width(mark) <= room) text_add(&t, mark); /* 放不下就只写名称：总要看得出选的是哪个，它是红的 */
        if (row_adjustable(row)) shorten(&t, room);
        int32_t size = text_width(buffer); /* 没有箭头的可以长一些，但不能超出屏幕 */
        canvas_text(min32((left + right - size) / 2, w - MARGIN - size), y, buffer, refused ? INK_ALERT : chosen ? accent : lit ? INK_TEXT : INK_DIM);
    }
    if (page->count > rows) {
        int32_t track = rows * step, size = max32(24, track * rows / page->count);
        canvas_rect(w - 7, LIST_TOP + (track - size) * first / (page->count - rows), 5, size, INK_DIM);
    }
}

/* 屏幕下方的一行：平时是按键提示；光标在 LUT 这几行上、画面却没有套，就写明为什么、该怎么办。 */
static void draw_foot(const Scene *s, int32_t h) {
    static const Words why[LUT_REASONS] = {
        [LUT_SWITCHED_OFF] = { "“LUT 开关”还没有打开", "Apply LUT is off" },
        [LUT_NOT_CHOSEN] = { "还没有选 LUT，请先选一个", "No LUT chosen yet. Pick one first" },
        [LUT_PAUSED] = { "按过 Fn，这一段没有套 LUT", "Fn pressed: clip has no LUT" },
        [LUT_WANTS_VLOG] = { "这个 LUT 只用于 V-Log，请先换格调", "This LUT needs Photo Style V-Log" },
        [LUT_NOT_FOR_VLOG] = { "格调是 V-Log，请选给 V-Log 做的 LUT", "Photo Style is V-Log: pick a V-Log LUT" },
        [LUT_NOT_FOR_HLG] = { "HLG 不能套 LUT，请换格调，或关掉“HLG照片”", "HLG: change Photo Style or turn off HLG Photo" },
        [LUT_FILTER] = { "请先关掉“滤镜效果”", "Turn off Filter Effect first" },
        [LUT_GONE] = { "存储卡上没有这个 LUT，请换一个", "This LUT is not on the card. Pick another" },
    };
    uint32_t lang = language(&s->settings);
    const Row *row = &k_pages[s->page].rows[s->cursor];
    bool setting = row->kind == ROW_SETTING, on = s->settings.v[S_COLOR_ON];
    bool which = setting && row->id == S_COLOR_LUT, strength = setting && row->id == S_COLOR_STRENGTH;
    const char *say = which || (setting && row->id == S_COLOR_ON && on) || (strength && !on) ? why[s->lut_idle][lang] : 0;
    uint16_t ink = !say ? INK_DIM : lut_trouble(s->lut_idle) ? INK_ALERT : INK_TEXT;
    if (strength && s->refused[row->id]) {
        say = pick(lang, "V-Log 用的 LUT 强度始终是 100%", "V-Log LUTs are always at 100%");
        ink = INK_ALERT;
    }
    char buffer[128];
    Text t = { buffer, sizeof(buffer), 0 };
    text_add(&t, "");
    LutPlace place = lut_place(s->settings.v[S_COLOR_LUT]);
    if (which && place.of && ink != INK_ALERT) {
        text_add(&t, (*place.name)[lang]);
        text_add(&t, " ");
        text_number(&t, place.at);
        text_add(&t, "/");
        text_number(&t, place.of);
        text_add(&t, "    ");
    }
    text_add(&t, say ? say : which ? pick(lang, "左右 换一个    SET 换一组", "◀▶ Change    SET Next group")
                         : setting ? pick(lang, "拨盘 换页    上下 选择    左右或 SET 调整", "Dial Page    ▲▼ Row    ◀▶ or SET Change")
            : row->id == A_ABOUT ? pick(lang, "拨盘 换页    上下 选择", "Dial Page    ▲▼ Row") /* 这一行只是给人看的 */
                                   : pick(lang, "拨盘 换页    上下 选择    SET 确认", "Dial Page    ▲▼ Row    SET OK"));
    canvas_text(MARGIN, foot_text(h), buffer, ink);
}

static void draw_menu(const Scene *s, int32_t w, int32_t h, uint16_t accent) {
    int32_t side = side_width(w), tab = tab_height(h), y = (HEAD - TEXT_HEIGHT) / 2;
    uint32_t lang = language(&s->settings);
    draw_status(s, w, accent);
    canvas_text(help_left(w, lang), y, k_help[lang], INK_TEXT);
    canvas_text(exit_left(w, lang), y, k_exit[lang], INK_TEXT);
    canvas_rect(0, HEAD, w, 1, INK_LINE);
    canvas_rect(0, LIST_TOP, side, h - LIST_TOP - FOOT, INK_PANEL);
    for (int32_t p = 0; p < PAGE_COUNT; ++p)
        centered(side / 2, LIST_TOP + p * tab + (tab - TEXT_HEIGHT) / 2, k_pages[p].title[lang], p == s->page ? accent : INK_DIM);
    draw_list(s, w, h, accent);
    canvas_rect(0, h - FOOT, w, 1, INK_LINE);
    draw_foot(s, h);
    char buffer[16];
    Text t = { buffer, sizeof(buffer), 0 };
    text_number(&t, s->cursor + 1u);
    text_add(&t, "/");
    text_number(&t, k_pages[s->page].count);
    canvas_text(w - MARGIN - text_width(buffer), foot_text(h), buffer, INK_DIM);
}

/* 这两个字之间能不能换行：数字和西文单词不拆开，标点不放在行首，前括号和前引号不留在行尾。 */
static bool may_break(uint32_t before, uint32_t after) {
    static const uint16_t closing[] = { 0x3001, 0x3002, 0xFF0C, 0xFF1A, 0xFF1B, 0xFF01, 0xFF1F, 0xFF09, 0x201D }; /* 、。，：；！？）” */
    for (uint32_t i = 0; i < COUNT(closing); ++i)
        if (after == closing[i]) return false;
    if (before == 0xFF08u || before == 0x201Cu) return false; /* （“ */
    bool word = (before > ' ' && before < 0x80u) || before == 0xD7u; /* 尺寸里的乘号 */
    return !(word && ((after > ' ' && after < 0x80u) || after == 0xD7u));
}

/* 一段说明，自动换行。返回下一段从哪里开始。 */
static int32_t paragraph(int32_t x, int32_t y, int32_t w, const char *text, uint16_t ink) {
    char line[160];
    while (*text) {
        uint32_t used = 0, cut = 0, before = 0;
        while (text[used]) {
            uint32_t code, next = (uint32_t)(text_next(text + used, &code) - text);
            if (used && may_break(before, code)) cut = used;
            if (next >= sizeof(line)) break;
            for (uint32_t i = used; i < next; ++i) line[i] = text[i];
            line[next] = 0;
            if (text_width(line) > w) break;
            used = next;
            before = code;
        }
        if (text[used] && cut) used = cut;
        if (!used) break; /* 连一个字都放不下 */
        line[used] = 0;
        canvas_text(x, y, line, ink);
        y += LINE;
        text += used;
        while (*text == ' ') ++text;
    }
    return y;
}

static void draw_help(const Scene *s, int32_t w, int32_t h, uint16_t accent) {
    const Row *row = &k_pages[s->page].rows[s->cursor];
    uint32_t lang = language(&s->settings);
    int32_t x = 28, room = w - 2 * x, y = 92;
    char buffer[64];
    Text t = { buffer, sizeof(buffer), 0 };
    (void)value_text(s, row, &t);
    shorten(&t, room - text_width(row->label[lang]) - GAP); /* 卡上的 LUT 用文件里的名称，可能很长 */
    canvas_text(x, 18, row->label[lang], accent);
    canvas_text(w - x - text_width(buffer), 18, buffer, INK_TEXT);
    canvas_rect(x, 74, room, 1, INK_LINE);
    for (uint32_t i = 0; i < COUNT(row->help); ++i) y = paragraph(x, y, room, row->help[i][lang], i ? INK_DIM : INK_TEXT) + 14;
    canvas_text(x, foot_text(h), pick(lang, "DISP、SET 或触屏  关闭说明", "DISP, SET or tap to close"), INK_DIM);
}

static void button(int32_t x, int32_t y, const char *text, uint16_t ink) {
    canvas_rect(x - BUTTON_W / 2, y, BUTTON_W, BUTTON_H, INK_PANEL);
    centered(x, y + (BUTTON_H - TEXT_HEIGHT) / 2, text, ink);
}

static void draw_confirm(const Scene *s, int32_t w, int32_t h, uint16_t accent) {
    uint32_t lang = language(&s->settings);
    int32_t y = h / 2;
    centered(w / 2, y - 120, pick(lang, "恢复默认设置？", "Restore defaults?"), accent);
    centered(w / 2, y - 46, pick(lang, "全部增强功能会关闭，设置文件也会重写。", "This turns off every feature and resets S5X.TXT."), INK_TEXT);
    centered(w / 2, y + 10, pick(lang, "照片、视频和其他文件不受影响。", "Photos, videos and other files are not touched."), INK_TEXT);
    button(w / 2 - BUTTON_OFF, y + BUTTON_DOWN, pick(lang, "SET 确认", "SET Restore"), accent);
    button(w / 2 + BUTTON_OFF, y + BUTTON_DOWN, pick(lang, "BACK 取消", "BACK Cancel"), INK_TEXT);
}

void menu_draw(const Scene *s, int32_t w, int32_t h) {
    uint16_t accent = k_accents[s->settings.v[S_UI_THEME] % COUNT(k_accents)];
    canvas_begin(w, h);
    if (s->view == VIEW_HELP) draw_help(s, w, h, accent);
    else if (s->view == VIEW_CONFIRM) draw_confirm(s, w, h, accent);
    else draw_menu(s, w, h, accent);
}
