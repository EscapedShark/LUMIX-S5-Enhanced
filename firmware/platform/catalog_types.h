#pragma once
/* 功能目录生成的表用到的类型。表本身在 build/gen/catalog.c。 */
#include <stdint.h>

enum { CHINESE, ENGLISH, LANGUAGES };   /* 和设置 ui.language 的取值一致 */
typedef const char *Words[LANGUAGES];   /* 同一句话，每种语言一份 */

typedef struct {
    const char *key;                    /* 设置文件里的名称 */
    Words label;                        /* 菜单里的名称 */
    const Words *names;                 /* 每个取值的显示文字 */
    uint8_t count, fallback;            /* 取值个数；默认值 */
} SettingInfo;

enum { ROW_SETTING, ROW_ACTION };
typedef struct {
    uint8_t kind, id;                   /* ROW_*；S_* 或 A_* */
    Words label, value, help[3];
} Row;

typedef struct {
    Words title;
    const Row *rows;
    uint8_t count;
} PageInfo;

/* 对原厂内存的改动。一组里只要有一处对不上原厂，整组不写。 */
typedef struct {
    uint32_t at;
    uint16_t stock, value;
} Patch;

enum { LINK_CALL, LINK_JUMP, LINK_WORD }; /* BL 到 to（原来是什么都行）；B.W 到 to；写入变量 *to 里存的地址 */
typedef struct {
    uint32_t at, stock;
    const void *to;
    uint32_t kind;
} Link;

typedef struct {
    const Patch *patch;
    const Link *link;
    uint16_t patches, links;
} Group;

typedef struct {
    uint8_t setting, group;
    uint32_t values;                    /* 第 v 位为 1：取值为 v 时需要这一组；31 和更大的取值共用第 31 位 */
} Want;

typedef struct {
    uint8_t setting, offset, shift, mask;
    uint32_t map;                       /* 每 4 位对应一个旧取值 */
} OldField;

typedef struct {
    uint32_t at, word;
} Known;
