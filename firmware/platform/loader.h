#pragma once
/* 底座加载器的回调表，位于 LOADER_TABLE。布局由已刷的底座决定，不能改。 */
#include "defs.h"
#include "layout.h"

typedef struct {
    uint32_t magic, abi;
    uint8_t loaded, probed, error, drive;       /* drive：0 为 A 槽，1 为 B 槽 */
    uint32_t size, crc;
    void (*on_key)(uint32_t *event);
    void (*on_swap)(uint32_t display, uint32_t surface);
    int (*on_setup_menu)(void);                 /* 返回 1 表示已处理 */
    int (*on_fn_lut)(void);
    int (*on_style_gate)(uint32_t style);
    int (*on_jpeg)(int status, uint32_t image, const uint32_t *description);
    int (*on_event)(uint32_t event, uint32_t param, uint32_t extra);
    uint8_t safe_mode, base_variant;
    uint16_t base_version;
    int (*on_touch)(uint16_t *packet);
    void (*on_raw)(uint32_t source, uint32_t *state);
    uint32_t reserved;
} LoaderTable;
_Static_assert(sizeof(LoaderTable) == 0x40 && offsetof(LoaderTable, on_raw) == 0x38, "回调表布局");

/* 主程序在 S5_MOD.BIN 里的开头。 */
typedef struct {
    uint32_t magic, size, sum, entry;           /* size 含本头部 */
} MainHead;
#define MAIN_MAGIC 0x58355335u                  /* "5S5X" */
