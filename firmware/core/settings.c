#include "settings.h"

#include "cache.h"
#include "diag.h"
#include "fs.h"
#include "text.h"

#define ROOM 8192u
static uint8_t g_file[ROOM] ALIGNED(64);

static void defaults(Settings *to) {
    for (uint32_t i = 0; i < SETTING_COUNT; ++i) to->v[i] = k_settings[i].fallback;
}

/* 改内存里的设置只走这里。关机会让任务停在任意一条指令上，而这块内存留得到下次开机：
 * 关着中断一次换完，就不会留下新旧各半、或者改了却没记“未保存”的状态。 */
static void replace(const Settings *next, bool unsaved) {
    uint32_t state = interrupts_off();
    keep.settings = *next;
    keep.unsaved = unsaved;
    interrupts_restore(state);
}

void settings_set(uint8_t id, uint8_t value) {
    Settings next = keep.settings;
    next.v[id] = value;
    replace(&next, true);
}

void settings_reset(void) {
    Settings next;
    defaults(&next);
    next.v[S_UI_LANGUAGE] = keep.settings.v[S_UI_LANGUAGE];
    next.v[S_UI_THEME] = keep.settings.v[S_UI_THEME];
    replace(&next, true);
}

/* ---- 读 ---- */

static bool blank(char c) { return c == ' ' || c == '\t' || c == '\r'; }

/* 一行“名称 = 数值”。返回是否采用。 */
static bool take_line(const char *s, const char *end, Settings *to) {
    const char *name = s;
    while (s < end && !blank(*s) && *s != '=') ++s;
    uint32_t length = (uint32_t)(s - name), value = 0, digits = 0;
    while (s < end && blank(*s)) ++s;
    if (s == end || *s++ != '=') return false;
    while (s < end && blank(*s)) ++s;
    for (; s < end && *s >= '0' && *s <= '9' && digits < 4u; ++s, ++digits) value = value * 10u + (uint32_t)(*s - '0');
    if (!digits || (s < end && !blank(*s) && *s != '#')) return false;
    for (uint32_t i = 0; i < SETTING_COUNT; ++i) {
        if (!text_is(k_settings[i].key, name, length)) continue;
        if (value >= k_settings[i].count) return false;
        to->v[i] = (uint8_t)value;
        return true;
    }
    return false;
}

/* 没有结束行的文本不算数。 */
static bool parse(const char *s, uint32_t bytes, Settings *to) {
    const char *end = s + bytes;
    uint32_t ignored = 0;
    defaults(to);
    if (bytes >= 3u && (uint8_t)s[0] == 0xEFu && (uint8_t)s[1] == 0xBBu && (uint8_t)s[2] == 0xBFu) s += 3;
    while (s < end) {
        const char *line = s;
        while (s < end && *s != '\n') ++s;
        const char *stop = s++;
        while (line < stop && blank(*line)) ++line;
        while (stop > line && blank(stop[-1])) --stop;
        if (line == stop || *line == '#') continue;
        if (text_is("end", line, (uint32_t)(stop - line))) {
            diag.settings_ignored[0] = ignored;
            return true;
        }
        if (!take_line(line, stop, to)) ++ignored;
    }
    return false;
}

static bool load_text(uint8_t drive, const char *name, Settings *to) {
    int32_t got = fs_load(drive, name, g_file, ROOM);
    return got > 0 && parse((const char *)g_file, (uint32_t)got, to);
}

/* 旧项目的配置：固定 128 字节，第一次启动时导入一次，不改动原文件。 */
static bool load_old(Settings *to) {
    enum { BYTES = 128, MAGIC = 0x46433553, VERSION = 6 };
    for (uint32_t i = 0; i < 2u; ++i) {
        const uint32_t *w = (const uint32_t *)(const void *)g_file;
        if (fs_load(keep.drive ^ (uint8_t)i, OLD_SETTINGS_FILE, g_file, SECTOR) != BYTES || w[0] != MAGIC || w[1] != VERSION) continue;
        uint32_t sum = 0x5A5A1234u;
        for (uint32_t k = 0; k < 31u; ++k) sum = (sum << 5 | sum >> 27) ^ w[k];
        if (sum != w[31]) continue;
        defaults(to);
        for (uint32_t k = 0; k < IMPORT_COUNT; ++k) {
            const OldField *f = &k_old_fields[k];
            uint32_t old = (uint32_t)g_file[f->offset] >> f->shift & f->mask;
            if (old < 8u) to->v[f->setting] = (uint8_t)(f->map >> (old * 4u) & 15u);
        }
        return true;
    }
    return false;
}

/* 先看程序所在的卡，再看另一张；同一张卡上先看 TXT，再看备份。 */
static uint32_t load_any(Settings *to) {
    for (uint32_t i = 0; i < 2u; ++i) {
        uint8_t drive = keep.drive ^ (uint8_t)i;
        if (load_text(drive, SETTINGS_FILE, to)) return FROM_FILE;
        if (load_text(drive, SETTINGS_BACKUP, to)) return FROM_BACKUP;
    }
    if (load_old(to)) return FROM_OLD;
    defaults(to);
    return FROM_DEFAULT;
}

void settings_start(uint8_t drive) {
    Settings loaded;
    keep = (Keep){ .drive = drive & 1u };
    uint32_t from = load_any(&loaded);
    replace(&loaded, from == FROM_BACKUP || from == FROM_OLD);
    diag.settings_from[0] = from;
}

/* 用户刚在电脑上改过文件：只认完整的 TXT。文件有问题时悄悄换成备份，会让人以为改动已经生效。 */
bool settings_reload(void) {
    Settings loaded;
    if (!load_text(keep.drive, SETTINGS_FILE, &loaded) && !load_text(keep.drive ^ 1u, SETTINGS_FILE, &loaded)) return false;
    replace(&loaded, false);
    keep.save_failed = 0;
    diag.settings_from[0] = FROM_FILE;
    return true;
}

/* ---- 写 ---- */

static uint32_t compose(void) {
    static const Words head = {
        "# S5 Enhanced 设置。每行“名称 = 数值”，井号后面是说明，最后一行 end 不能删。\n"
        "# 在电脑上改完后，到相机菜单“本机 → 重新读取设置”生效。\n\n",
        "# S5 Enhanced settings. One \"name = number\" per line, notes after the hash sign. Keep the last line, end.\n"
        "# After editing on a computer, choose Setup > Reload settings in the camera menu.\n\n",
    };
    uint32_t lang = language(&keep.settings);
    Text t = { (char *)g_file, ROOM, 0 };
    text_add(&t, head[lang]);
    for (uint32_t i = 0; i < SETTING_COUNT; ++i) {
        const SettingInfo *s = &k_settings[i];
        text_add(&t, s->key);
        text_add(&t, " = ");
        text_number(&t, keep.settings.v[i]);
        text_add(&t, "    # ");
        text_add(&t, s->label[lang]);
        for (uint32_t k = 0; k < s->count; ++k) {
            text_add(&t, lang == ENGLISH ? k ? ", " : ": " : k ? "，" : "：");
            text_number(&t, k);
            text_add(&t, " ");
            text_add(&t, s->names[k][lang]);
        }
        text_add(&t, "\n");
    }
    text_add(&t, "end\n");
    return t.used;
}

bool settings_save(void) {
    uint32_t started = clock_ms(), bytes = compose();
    bool ok = false;
    for (uint32_t i = 0; i < 2u && !ok; ++i) {
        uint8_t drive = keep.drive ^ (uint8_t)i;
        /* 先写备份：任何时刻断电，两份里至少有一份是完整的。 */
        ok = fs_save(drive, SETTINGS_BACKUP, g_file, bytes) && fs_save(drive, SETTINGS_FILE, g_file, bytes);
    }
    COUNT_UP(saves);
    if (!ok) COUNT_UP(save_errors);
    diag_time(diag.save_max_ms, started);
    keep.save_failed = !ok;
    if (ok) keep.unsaved = 0;
    return ok;
}
