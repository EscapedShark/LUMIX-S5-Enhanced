#pragma once
/* 设置：内存里的一份，和存储卡上的 S5X.TXT。
 *
 * 文件是普通文本，每行“名称 = 数值”，在电脑上可以直接改。最后一行必须是 end：
 * 写到一半断电的文件没有这一行，会改用上一次保存的 S5X.BAK。 */
#include "catalog.h"
#include "defs.h"
#include "layout.h"

typedef struct {
    uint8_t v[SETTING_COUNT];
} Settings;

/* 电源开关不清除的状态。取下电池后由 settings_start() 重新建立。 */
typedef struct {
    uint32_t boot;              /* 哪一次开机已经整理完毕 */
    uint8_t drive;              /* 程序所在的卡槽 */
    uint8_t unsaved;            /* 程序所在的卡上还不是现在这份设置 */
    uint8_t save_failed;        /* 上一次没有存好，是哪一种：SAVE_… */
    uint8_t apply_later;        /* 正在录像，改动等录完再生效 */
    Settings settings;
    uint8_t spare;              /* 写不进时，现在这份设置存到另一张卡了没有 */
    uint8_t torn[2];            /* 上次看到的：这张卡上只有备份是完整的，S5X.TXT 没有写完 */
    Settings there;             /* 上一次从卡上读到的，或者写进程序所在的卡的 */
    uint8_t unknown;            /* 载入时有几行没认出来，还没有告诉用户 */
    uint8_t all;                /* 用户自己要存的：有程序的卡都写 */
    uint8_t behind;             /* 用户存的时候，另一张有程序的卡写不进，它还是旧的。用户再存一次、重新读取设置，或者后来写进了，才清掉 */
    uint8_t plain;              /* 按住 DISP 开的机：这一次开机一项都不打开。见 session.c */
} Keep;
/* 不管是哪一种，程序所在的卡都可能拿到电脑上去过，自动保存以前要先看一眼。 */
enum {
    SAVE_FAILED = 1,            /* 写不进 */
    SAVE_EDITED,                /* 上面的 S5X.TXT 在电脑上改过，等用户选留哪一份 */
    SAVE_LATE,                  /* 还没有试过：关机以前没来得及写，或者刚载入就欠着 */
    SAVE_OTHER,                 /* 程序所在的卡存好了，另一张上也有程序，却写不进：下次从它载入，用的就是旧的 */
};
enum { SPARE_NOT_TRIED, SPARE_SAVED, SPARE_FAILED };
#define keep (*(Keep *)(uintptr_t)KEEP_AT)

/* 菜单和设置文件里的说明用哪种语言。 */
static inline uint32_t language(const Settings *s) { return s->v[S_UI_LANGUAGE] == ENGLISH ? ENGLISH : CHINESE; }

enum { FROM_DEFAULT, FROM_FILE, FROM_BACKUP, FROM_OLD };

void settings_start(uint8_t drive);     /* 载入程序时调用一次：S5X.TXT → S5X.BAK → 旧配置 → 默认值 */
bool card_has(uint8_t drive, const char *name); /* 这张卡上有没有这个文件。要用读设置的那块缓冲，别在写设置的中途问 */
int32_t settings_reload(void);          /* 重新读程序所在那张卡上的 S5X.TXT，返回有几行没认出来；没有完整的文件就什么都不变，返回 -1 */
void settings_reset(void);              /* 恢复默认值，菜单的语言和颜色保留 */
void settings_set(uint8_t id, uint8_t value);
void settings_touch(void);              /* 用户要存：没有改过也算还没保存，卡上的文件在电脑上改过也照写 */
bool settings_save(void);               /* 写卡，返回程序所在的卡写成了没有。上面几个只改内存 */
