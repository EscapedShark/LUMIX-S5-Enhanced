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
    uint8_t unsaved;            /* 设置改过，还没有写卡 */
    uint8_t save_failed;
    uint8_t apply_later;        /* 正在录像，改动等录完再生效 */
    Settings settings;
} Keep;
#define keep (*(Keep *)(uintptr_t)KEEP_AT)

/* 菜单和设置文件里的说明用哪种语言。 */
static inline uint32_t language(const Settings *s) { return s->v[S_UI_LANGUAGE] == ENGLISH ? ENGLISH : CHINESE; }

enum { FROM_DEFAULT, FROM_FILE, FROM_BACKUP, FROM_OLD };

void settings_start(uint8_t drive);     /* 载入程序时调用一次：S5X.TXT → S5X.BAK → 旧配置 → 默认值 */
bool settings_reload(void);             /* 重新读 S5X.TXT；读不到完整的文件就什么都不变 */
void settings_reset(void);              /* 恢复默认值，菜单的语言和颜色保留 */
void settings_set(uint8_t id, uint8_t value);
bool settings_save(void);               /* 写卡。上面三个只改内存 */
