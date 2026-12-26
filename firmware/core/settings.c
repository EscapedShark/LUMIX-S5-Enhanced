#include "settings.h"

#include "cache.h"
#include "diag.h"
#include "fs.h"
#include "luts.h"
#include "text.h"

#define ROOM 8192u
static uint8_t g_file[ROOM] ALIGNED(64);

static void defaults(Settings *to) {
    for (uint32_t i = 0; i < SETTING_COUNT; ++i) to->v[i] = k_settings[i].fallback;
}

static bool equal(const Settings *a, const Settings *b) {
    for (uint32_t i = 0; i < SETTING_COUNT; ++i)
        if (a->v[i] != b->v[i]) return false;
    return true;
}

/* 改内存里的设置只走这里。关机会让任务停在任意一条指令上，而这块内存留得到下次开机：
 * 关着中断一次换完，就不会留下新旧各半、或者改了却没记“未保存”的状态。 */
static void replace(const Settings *next, bool unsaved) {
    uint32_t state = interrupts_off();
    keep.settings = *next;
    keep.unsaved = unsaved;
    keep.spare = SPARE_NOT_TRIED;
    interrupts_restore(state);
}

void settings_touch(void) {
    Settings same = keep.settings;
    replace(&same, true);
    keep.save_failed = 0;
    keep.all = 1;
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
    keep.save_failed = 0;
    keep.all = 1;
}

/* ---- 读 ---- */

bool card_has(uint8_t drive, const char *name) { return fs_load(drive, name, g_file, SECTOR) > 0; }

static bool blank(char c) { return c == ' ' || c == '\t' || c == '\r'; }

/* 一行“名称 = 数值”的数值；写得不对为 -1。 */
static int32_t line_value(const char *s, const char *end) {
    int32_t value = 0, digits = 0;
    while (s < end && blank(*s)) ++s;
    if (s == end || *s++ != '=') return -1;
    while (s < end && blank(*s)) ++s;
    for (; s < end && *s >= '0' && *s <= '9' && digits < 4; ++s, ++digits) value = value * 10 + (*s - '0');
    return digits && (s == end || blank(*s) || *s == '#') ? value : -1;
}

/* 采用一行。返回认不认得；以前有、后来拿掉的名称也算认得，不管写着什么数值。 */
static bool take_line(const char *s, const char *end, Settings *to) {
    const char *name = s;
    while (s < end && !blank(*s) && *s != '=') ++s;
    uint32_t length = (uint32_t)(s - name);
    int32_t value = line_value(s, end);
    for (uint32_t i = 0; i < SETTING_COUNT; ++i) {
        if (value < 0 || value >= k_settings[i].count || !text_is(k_settings[i].key, name, length)) continue;
        to->v[i] = (uint8_t)value;
        return true;
    }
    for (uint32_t i = 0; i < RETIRED_COUNT; ++i)
        if (text_is(k_retired[i], name, length)) return true;
    return false;
}

/* 返回有几行没认出来。没有结束行的文本不算数，返回 -1。 */
static int32_t parse(const char *s, uint32_t bytes, Settings *to) {
    const char *end = s + bytes;
    int32_t unknown = 0;
    defaults(to);
    if (bytes >= 3u && (uint8_t)s[0] == 0xEFu && (uint8_t)s[1] == 0xBBu && (uint8_t)s[2] == 0xBFu) s += 3;
    while (s < end) {
        const char *line = s;
        while (s < end && *s != '\n') ++s;
        const char *stop = s++;
        while (line < stop && blank(*line)) ++line;
        while (stop > line && blank(stop[-1])) --stop;
        if (line == stop || *line == '#') continue;
        if (text_is("end", line, (uint32_t)(stop - line))) return unknown;
        if (!take_line(line, stop, to)) ++unknown;
    }
    return -1;
}

/* 读一张卡上的 TXT 或者备份，返回有几行没认出来。没有、不完整、读不出来，都返回 -1。
 * 读到完整的，顺便记下这张卡是不是只剩备份完整：两份都读时，要么先读备份，要么 TXT 不完整才读它。 */
static int32_t load_text(uint8_t drive, bool backup, Settings *to) {
    int32_t got = fs_load(drive, backup ? SETTINGS_BACKUP : SETTINGS_FILE, g_file, ROOM);
    int32_t unknown = got > 0 ? parse((const char *)g_file, (uint32_t)got, to) : -1;
    if (unknown >= 0) keep.torn[drive] = backup;
    return unknown;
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

/* 先看程序所在的卡，再看另一张；同一张卡上先看 TXT，再看备份。
 * owed：程序所在的卡上没有完整的 TXT，要补一份。不补的话，另一张卡一拿走，再取电池就什么都读不到了。 */
static uint32_t load_any(Settings *to, bool *owed) {
    for (uint32_t i = 0; i < 4u; ++i) {
        int32_t unknown = load_text(keep.drive ^ (uint8_t)(i >> 1), i & 1u, to);
        if (unknown < 0) continue;
        diag.settings_ignored[0] = (uint32_t)unknown;
        *owed = i;
        return i & 1u ? FROM_BACKUP : FROM_FILE;
    }
    *owed = load_old(to);
    if (*owed) return FROM_OLD;
    defaults(to);
    return FROM_DEFAULT;
}

void settings_start(uint8_t drive) {
    Settings loaded;
    bool owed;
    keep = (Keep){ .drive = drive & 1u };
    diag.settings_from[0] = load_any(&loaded, &owed);
    replace(&loaded, owed);
    keep.there = loaded;
    keep.unknown = (uint8_t)min32((int32_t)diag.settings_ignored[0], 255);
}

/* 用户刚在电脑上改过文件：只认这张卡上完整的 TXT。文件有问题时悄悄换成备份，或者另一张卡上的，会让人以为改动已经生效。 */
int32_t settings_reload(void) {
    Settings loaded;
    int32_t unknown = load_text(keep.drive, false, &loaded);
    if (unknown < 0) {
        (void)load_text(keep.drive, true, &loaded); /* 只剩备份完整的话先记下来：接着多半会按“保存设置”，那时万一读不出来，也不先动它 */
        return unknown;
    }
    replace(&loaded, false);
    keep.there = loaded;
    keep.save_failed = keep.all = keep.behind = 0;
    diag.settings_from[0] = FROM_FILE;
    diag.settings_ignored[0] = (uint32_t)unknown;
    return unknown;
}

/* 程序所在的卡上，S5X.TXT 是不是用户在电脑上改过的。两份一样的是我们写的，也许换了一张卡；
 * 和上次读到、写进去的一样，或者就是现在这份，盖掉也不丢东西。 */
static bool edited(void) {
    Settings backup, file;
    int32_t whole = load_text(keep.drive, true, &backup), unknown = load_text(keep.drive, false, &file);
    if (unknown < 0 || (unknown == whole && equal(&file, &backup))) return false;
    return unknown || !(equal(&file, &keep.there) || equal(&file, &keep.settings));
}

/* ---- 写 ---- */

static uint32_t compose(void) {
    static const Words head = {
        "# S5 Enhanced 设置。每行“名称 = 数值”，井号后面是说明。最后一行 end 不能删，没有它，整份都不采用。\n"
        "# 在电脑上改完后，先在相机的“控制中心”里选“本机 → 重新读取设置”，再改别的。只读载入程序的那张卡，两张都有 S5_MOD.BIN 时一般是卡槽 1 那张。\n"
        "# 没认出来的行不采用，用默认值。\n\n",
        "# S5 Enhanced settings. One \"name = number\" per line, notes after the hash sign. Keep the last line, end: without it the whole file is ignored.\n"
        "# After editing on a computer, open ControlCenter on the camera and choose Setup > Reload settings before changing anything else.\n"
        "# Only the card the program was loaded from is read, normally the one in slot 1 if both have S5_MOD.BIN.\n"
        "# A line that is not recognized is skipped, and the default is used.\n\n",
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
            uint32_t value = i == S_COLOR_LUT ? k_lut_order[k] : k; /* LUT 按菜单里的次序列 */
            text_add(&t, lang == ENGLISH ? k ? ", " : ": " : k ? "，" : "：");
            text_number(&t, value);
            text_add(&t, " ");
            text_add(&t, s->names[value][lang]);
        }
        text_add(&t, "\n");
    }
    text_add(&t, "end\n");
    return t.used;
}

/* 先写备份：断电也好，写到一半出错也好，两份里至少有一份是完整的。只剩备份完整的，就从 TXT 写起，不去动仅有的一份。
 * 是不是这样，每次都现看：卡也许换过，另一张卡载入时也没有看过。两份都没读到完整的，照上次记下的：也许只是这一次接触不良。 */
static bool save_to(uint8_t drive) {
    Settings any;
    if (load_text(drive, false, &any) < 0) (void)load_text(drive, true, &any);
    uint32_t bytes = compose(); /* 和上面用同一块缓冲，要看完再拼 */
    if (!keep.torn[drive] && !fs_save(drive, SETTINGS_BACKUP, g_file, bytes)) return false;
    keep.torn[drive] = 1;
    if (!fs_save(drive, SETTINGS_FILE, g_file, bytes)) return false;
    keep.torn[drive] = 0;
    return true;
}

/* 取过电池，设置先从程序所在的卡读，所以写进那张才算存好。写不进，或者上面的文件在电脑上改过、要等用户选，就在另一张卡上
 * 留一份：同一份设置只写一次，之后只补那张。
 * 下次从哪张载入，要看那时候哪张上有程序：卡槽 1 的也许换过、格式化过，或者刚插回来。所以用户自己要存的，另一张上有程序也写；
 * 只有它写不进的话不自动补，标题栏请用户看过卡以后再存一次。 */
bool settings_save(void) {
    uint32_t started = clock_ms();
    bool wait = keep.save_failed && edited();
    bool both = keep.all && card_has(keep.drive ^ 1u, PROGRAM_FILE);
    bool ok = !wait && save_to(keep.drive);
    if ((!ok || both) && keep.spare != SPARE_SAVED) keep.spare = save_to(keep.drive ^ 1u) ? SPARE_SAVED : SPARE_FAILED;
    if (keep.all || keep.spare == SPARE_SAVED) keep.behind = both && keep.spare != SPARE_SAVED; /* 自动存的不写另一张：上回没写进的，现在还是旧的 */
    keep.save_failed = !ok ? wait ? SAVE_EDITED : SAVE_FAILED : keep.behind ? SAVE_OTHER : 0;
    if (!wait) COUNT_UP(saves);
    if (keep.save_failed == SAVE_FAILED) COUNT_UP(save_errors);
    diag_time(diag.save_max_ms, started);
    if (ok) {
        keep.there = keep.settings;
        keep.unsaved = keep.all = 0;
    }
    return ok;
}
