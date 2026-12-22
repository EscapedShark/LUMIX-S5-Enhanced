#pragma once
/* 录像规格：菜单列表、放行名单和传感器模式表。 */
#include "defs.h"

void video_prepare(uint64_t want);  /* 对账之前：准备好补丁表要指向的数据 */
uint64_t video_hold(uint64_t want); /* 对账时：不再需要，但取景还在用，现在不能撤的组 */
void video_changed(uint64_t groups); /* 对账之后：这些组写入过 */
void video_refresh(void);           /* 界面任务：列表或能选的图像区域变过，就让原厂重新算一遍 */

/* 代替原厂复制录像规格菜单的那一步：按“录像规格菜单”这一项筛选和排序。由补丁表接入。 */
void video_copy_menu(void *to, const void *from);

/* 全画幅的 3K 60/50p、21:9 48p 和 50p。都由补丁表接入，代替原厂的同名步骤，参数见 catalog/stock.py。
 * 哪种规格能用全画幅；录制尺寸要到六个地方去要，必须一起变；交给成像的设置、裁切、画面比例、传感器从哪一行读起；写进文件的等效焦距。 */
uint32_t video_full_frame(uint32_t quality);
const uint32_t *video_encoder(uint32_t mode);
const uint32_t *video_tiles(uint32_t mode);
const uint32_t *video_tuning(uint32_t mode);
const uint32_t *video_quant(uint32_t mode);
const uint32_t *video_level(uint32_t mode);
void video_codec_size(const uint32_t *recipe, uint32_t *width, uint32_t *height);
void video_file_size(uint32_t format, uint32_t *width, uint32_t *height);
void video_frame_size(uint32_t fixed, uint32_t kind, uint16_t *size, uint32_t *small, uint32_t *tiny);
uint32_t video_settings(uint8_t *imaging, const void *settings);
uint32_t video_crop(const uint32_t *view, uint32_t aspect, uint32_t a, uint32_t b, uint32_t *size);
void video_aspect(void);
uint32_t video_first_line(uint32_t shift, uint32_t on);
uint32_t video_field_ratio(uint32_t kind);

/* HEVC 码率。由补丁表接入：原厂换算码率时取百分比的那一步；算剩余时间时取名义上的码率；画质详情里“码率”那一格。 */
void video_rate(void);
uint32_t video_format_rate(uint32_t format);
uint32_t video_rate_text(uint32_t quality, const void *table, uint32_t column);
