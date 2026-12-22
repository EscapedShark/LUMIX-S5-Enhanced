#pragma once
/* 存储卡：回放提速。由补丁表接入。机内格式化保护只改一条原厂指令，见 catalog/system.py。 */
#include "defs.h"

uint32_t card_remount(uint32_t slot, uint32_t mode);
