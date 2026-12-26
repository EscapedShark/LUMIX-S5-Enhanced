#ifndef S5_MOD_ABI_H
#define S5_MOD_ABI_H

#include <stdint.h>

/* Memory map in 03_program.bin tail cave (0x070DC95C..0x07267000, AP=011 XN=0 RWX):
 * - 0x070F8000 .. 0x070FBFBF (~16 KB): Resident s5_loader.c code (permanent in NAND)
 * - 0x070FBFC0 .. 0x070FBFFF (  64 B): Static S5BaseIdentity block (readable over USB & runtime)
 * - 0x070FC000 .. 0x070FCFFF (  4 KB): Resident S5ModTable + Telemetry + Live BaseIdentity + 2 KB DMA IO
 * - 0x07100000 .. 0x0714FFFF (320 KB): Hot-pluggable Core S5_MOD.BIN (Control Center + Plugin Manager)
 * - 0x07150000 .. 0x071F7FFF (672 KB): 8 independent SD-card .S5P plugin slots (A:\S5_MODS\*.S5P)
 * - 0x071F8000 .. 0x071FFFFF ( 32 KB): Shared plugin status / dynamic tables
 * - 0x07200000 .. 0x07203FFF ( 16 KB): Module runtime state (CcState, 100 LUT list, 0xBEEF buf, BootGuard)
 * This is how the base was planned. S5_MOD.BIN now uses 0x07100000 .. 0x071FFFFF by itself (tools/layout.py) and there are no .S5P plugins.
 */
#define S5_LOADER_CODE_ADDR       0x070F8000u
#define S5_BASE_ID_STATIC_ADDR    0x070FBFC0u  /* 64B static base version block inside 03_program */
#define S5_MOD_TABLE_ADDR         0x070FC000u
#define S5_LOADER_LOCK_ADDR       0x070FC040u
#define S5_LOADER_READY_MASK_ADDR 0x070FC044u
#define S5_LOADER_TELEM_ADDR      0x070FC050u
#define S5_BASE_ID_LIVE_ADDR      0x070FC090u  /* 64B mirrored live base version block */
#define S5_LOADER_IO_BUF_ADDR     0x070FC400u  /* 2048 B 32B-aligned DMA buffer */

#define S5_MOD_LOAD_ADDR          0x07100000u
#define S5_MOD_CORE_MAX_SIZE      0x00050000u  /* 320 KB max Core S5_MOD.BIN payload + bss */
#define S5_MOD_MAX_SIZE           0x00100000u  /* 1 MB total Core + Plugins arena */
#define S5_PLUGIN_ARENA_BASE      0x07150000u
#define S5_PLUGIN_ARENA_END       0x071F8000u
#define S5_MOD_STATE_ADDR         0x07200000u

#define S5_MOD_HDR_MAGIC          0x444D3553u  /* "S5MD" */
#define S5_MOD_TBL_MAGIC          0x544D3553u  /* "S5MT" */
#define S5_BOOT_GUARD_MAGIC       0x42473553u  /* "S5BG" */
#define S5_BASE_ID_MAGIC          0x56423553u  /* "S5BV" */
#define S5_PLUGIN_HDR_MAGIC       0x31503553u  /* "S5P1" */

#define S5_MOD_ABI_VERSION        4u
#define S5_BASE_VER_MAJOR         1u
#define S5_BASE_VER_MINOR         1u
#define S5_BASE_VER_PATCH         0u
#define S5_BASE_VER_PACKED        ((S5_BASE_VER_MAJOR << 16) | (S5_BASE_VER_MINOR << 8) | S5_BASE_VER_PATCH)

/* Base firmware variant identifiers */
#define S5_BASE_VARIANT_STOCK_ECDSA     1u  /* Standard Safe Base (stock ECDSA) */
#define S5_BASE_VARIANT_PERMANENT_ECDSA 2u  /* Permanent Bypass Base (2B ECDSA bypass) */
#define S5_BASE_VARIANT_EXTENDED_NET    3u  /* Isolated optional NET base */

/* Base capability bitmask */
#define S5_BASE_CAP_FN_CLEAN_EXIT (1u << 0) /* 0x0686A0E5 cleans 0x53 Fn UI state */
#define S5_BASE_CAP_REAR_TOUCH    (1u << 1) /* 0x06475BCC rear touch interception */
#define S5_BASE_CAP_RAW_CALLBACK  (1u << 2) /* on_raw_input callback in S5ModTable */
#define S5_BASE_CAP_MULTI_PLUGIN  (1u << 3) /* Supports Core + A:\S5_MODS\*.S5P */
#define S5_BASE_CAP_ALL_V110      (S5_BASE_CAP_FN_CLEAN_EXIT | S5_BASE_CAP_REAR_TOUCH | \
                                   S5_BASE_CAP_RAW_CALLBACK  | S5_BASE_CAP_MULTI_PLUGIN)

#define S5_BOOT_GUARD_ADDR        0x07203000u
#define S5_HEAP_SENTINEL_ADDR     0x07203040u

typedef void (*s5_on_key_fn)(uint32_t *ev);
typedef void (*s5_on_egl_swap_fn)(uint32_t dpy, uint32_t surf);
typedef int  (*s5_on_setup_menu_fn)(void);
typedef int  (*s5_on_fn_lut_fn)(void);
typedef int  (*s5_on_lv_style_gate_fn)(uint32_t style);
typedef int  (*s5_on_jpeg_image_fn)(int status, uint32_t image_id, unsigned char *description);
typedef int  (*s5_on_ui_event_fn)(uint32_t event, uint32_t param, uint32_t extra);
typedef int  (*s5_on_rear_touch_fn)(uint16_t *packet);
typedef void (*s5_on_raw_input_fn)(uint32_t source, const uint32_t *state);

/* 64-byte Base Firmware Identity block (@ 0x070FBFC0 static & 0x070FC090 live).
 * Allows Control Center, Core, and LumiDeck (via USB 0x9B) to accurately probe
 * whether the camera runs stock firmware, v1.0.x base, or v1.1.0 base + variant. */
typedef struct {
    uint32_t magic;        /* +0x00: S5_BASE_ID_MAGIC ("S5BV") */
    uint32_t abi_version;  /* +0x04: S5_MOD_ABI_VERSION (4) */
    uint32_t version_u32;  /* +0x08: (major<<16)|(minor<<8)|patch (0x00010100 = v1.1.0) */
    uint32_t variant;      /* +0x0C: S5_BASE_VARIANT_* */
    uint32_t caps_mask;    /* +0x10: S5_BASE_CAP_* */
    uint32_t loader_size;  /* +0x14: actual compiled loader payload bytes */
    uint32_t loader_crc32; /* +0x18: CRC32 over loader code */
    uint32_t reserved0;    /* +0x1C */
    char     build_tag[24];/* +0x20: NUL-terminated ASCII e.g. "AIO-v1.1.0-SAFE" */
    uint32_t header_crc32; /* +0x38: IEEE CRC32 over bytes [0..0x38) */
    uint32_t reserved1;    /* +0x3C */
} S5BaseIdentity;

_Static_assert(sizeof(S5BaseIdentity) == 64, "S5BaseIdentity must be exactly 64 bytes");

/* Resident dispatch table @ 0x070FC000 (shared by s5_loader, pb3_stub, and S5_MOD.BIN). */
typedef struct {
    uint32_t               magic;            /* +0x00: S5_MOD_TBL_MAGIC once initialized */
    uint32_t               abi_version;      /* +0x04: S5_MOD_ABI_VERSION */
    uint8_t                loaded;           /* +0x08: 1 if S5_MOD.BIN loaded & initialized */
    uint8_t                probed;           /* +0x09: 1 once boot SD probe ran */
    uint8_t                load_err;         /* +0x0A: 0=ok, 1=not_found, 2=bad_hdr, 3=bad_crc, 4=io_err, 5=safe_mode */
    uint8_t                drive_idx;        /* +0x0B: 0='A', 1='B' */
    uint32_t               mod_size;         /* +0x0C: loaded payload_size */
    uint32_t               mod_crc32;        /* +0x10: verified IEEE CRC32 */
    s5_on_key_fn           on_key;           /* +0x14 */
    s5_on_egl_swap_fn      on_egl_swap;      /* +0x18 */
    s5_on_setup_menu_fn    on_setup_menu;    /* +0x1C: return 1 if handled, 0 for stock fallback */
    s5_on_fn_lut_fn        on_fn_lut;        /* +0x20: return 1 if handled, 0 for stock fallback */
    s5_on_lv_style_gate_fn on_lv_style_gate; /* +0x24 */
    s5_on_jpeg_image_fn    on_jpeg_image;    /* +0x28 */
    s5_on_ui_event_fn      on_ui_event;      /* +0x2C: 1 consumes event, 0 passes through */
    uint8_t                safe_mode;        /* +0x30: 1 if boot-loop breaker tripped */
    uint8_t                base_variant;     /* +0x31: mirrored from S5BaseIdentity.variant */
    uint16_t               base_ver_u16;     /* +0x32: (major<<8)|minor e.g. 0x0101 = v1.1 */
    s5_on_rear_touch_fn    on_rear_touch;    /* +0x34: 1 consumes & releases packet, 0 passes to stock */
    s5_on_raw_input_fn     on_raw_input;     /* +0x38: optional lightweight raw-input observer */
    uint32_t               reserved_tail;    /* +0x3C */
} S5ModTable;

_Static_assert(sizeof(S5ModTable) <= 0x40, "Dispatch table overlaps loader lock");
_Static_assert(__builtin_offsetof(S5ModTable, on_rear_touch) == 0x34, "on_rear_touch offset mismatch");
_Static_assert(__builtin_offsetof(S5ModTable, on_raw_input)  == 0x38, "on_raw_input offset mismatch");

/* Resident telemetry @ 0x070FC050 (64 bytes, right before S5BaseIdentity @ 0x070FC090) */
typedef struct {
    uint32_t raw_input_hits;
    uint32_t phys_key_hits;
    uint32_t key_hits;
    uint32_t setup_hits;
    uint32_t fn_lut_hits;
    uint32_t egl_swap_hits;
    uint32_t boot_fail_count;
    uint8_t  safe_mode_active;
    uint8_t  last_load_err;
    uint16_t abi_ver;
    uint32_t rear_touch_hits;
} S5LoaderTelem;

_Static_assert(sizeof(S5LoaderTelem) <= 0x40, "Loader telemetry overlaps BaseIdentity");

/* Boot-loop circuit breaker @ 0x07203000 (2 consecutive entry faults -> Safe Mode) */
typedef struct {
    uint32_t magic;       /* S5_BOOT_GUARD_MAGIC */
    uint32_t last_crc32;  /* CRC32 of S5_MOD.BIN under guard */
    uint8_t  in_progress; /* 1 while entry() is executing */
    uint8_t  fail_count;  /* consecutive incomplete entries */
    uint8_t  safe_mode;   /* 1 once tripped */
    uint8_t  reserved;
} S5BootGuard;

/* 32-byte header at offset 0 of A:\S5_MOD.BIN / B:\S5_MOD.BIN */
typedef struct {
    uint32_t magic;        /* S5_MOD_HDR_MAGIC ("S5MD") */
    uint32_t abi_version;  /* S5_MOD_ABI_VERSION; base and SD module must match */
    uint32_t load_addr;    /* must equal S5_MOD_LOAD_ADDR (0x07100000) */
    uint32_t entry_addr;   /* Thumb address (|1) of s5_mod_main(S5ModTable *tbl) */
    uint32_t payload_size; /* bytes immediately following this 32B header */
    uint32_t bss_size;     /* bytes to zero at load_addr + payload_size */
    uint32_t crc32;        /* IEEE 802.3 CRC32 over payload[0..payload_size) */
    uint32_t flags;        /* [15:0]=core_ver_packed (0x0110), [31:16]=reserved */
} S5ModHeader;

typedef void (*s5_mod_entry_fn)(volatile S5ModTable *tbl);

/* ---- Independent Multi-File Plugin ABI (A:\S5_MODS\*.S5P) ---- */
#define S5_PLUGIN_COUNT 8u

#define S5_PID_VIDEO    0u /* S5_VID.S5P   @ 0x07150000 (96 KB)  */
#define S5_PID_AF       1u /* S5_AF.S5P    @ 0x07168000 (64 KB)  */
#define S5_PID_PHOTO    2u /* S5_PHOTO.S5P @ 0x07178000 (80 KB)  */
#define S5_PID_COLOR    3u /* S5_COLOR.S5P @ 0x0718C000 (112 KB) */
#define S5_PID_LIVE     4u /* S5_LIVE.S5P  @ 0x071A8000 (80 KB)  */
#define S5_PID_FLASH    5u /* S5_FLASH.S5P @ 0x071BC000 (64 KB)  */
#define S5_PID_MONITOR  6u /* S5_MON.S5P   @ 0x071CC000 (80 KB)  */
#define S5_PID_SYSTEM   7u /* S5_SYS.S5P   @ 0x071E0000 (96 KB)  */

#define S5_PSLOT_VIDEO_ADDR    0x07150000u
#define S5_PSLOT_VIDEO_SIZE    0x00018000u
#define S5_PSLOT_AF_ADDR       0x07168000u
#define S5_PSLOT_AF_SIZE       0x00010000u
#define S5_PSLOT_PHOTO_ADDR    0x07178000u
#define S5_PSLOT_PHOTO_SIZE    0x00014000u
#define S5_PSLOT_COLOR_ADDR    0x0718C000u
#define S5_PSLOT_COLOR_SIZE    0x0001C000u
#define S5_PSLOT_LIVE_ADDR     0x071A8000u
#define S5_PSLOT_LIVE_SIZE     0x00014000u
#define S5_PSLOT_FLASH_ADDR    0x071BC000u
#define S5_PSLOT_FLASH_SIZE    0x00010000u
#define S5_PSLOT_MONITOR_ADDR  0x071CC000u
#define S5_PSLOT_MONITOR_SIZE  0x00014000u
#define S5_PSLOT_SYSTEM_ADDR   0x071E0000u
#define S5_PSLOT_SYSTEM_SIZE   0x00018000u

/* Plugin runtime status codes (transparent feedback, zero black-box) */
#define S5_PSTAT_NOT_LOADED     0u /* .S5P file missing or disabled */
#define S5_PSTAT_IDLE_OFF       1u /* Loaded, all features currently OFF */
#define S5_PSTAT_ACTIVE         2u /* Loaded & actively patched/running */
#define S5_PSTAT_WAITING        3u /* Enabled, waiting for trigger condition (e.g. still mode / flash / SD mount) */
#define S5_PSTAT_CONFLICT_PAUSE 4u /* Paused due to mutual exclusion with another feature */
#define S5_PSTAT_LOAD_ERROR     5u /* Header/CRC/slot validation failed */

/* 64-byte header at offset 0 of each A:\S5_MODS\*.S5P */
typedef struct {
    uint32_t magic;        /* +0x00: S5_PLUGIN_HDR_MAGIC ("S5P1") */
    uint32_t abi_version;  /* +0x04: S5_MOD_ABI_VERSION (4) */
    uint32_t plugin_id;    /* +0x08: S5_PID_* (0..7) */
    uint32_t version_u32;  /* +0x0C: (major<<16)|(minor<<8)|patch (0x00010100 = v1.1.0) */
    uint32_t load_addr;    /* +0x10: exact slot address S5_PSLOT_*_ADDR */
    uint32_t slot_max_size;/* +0x14: max slot size */
    uint32_t entry_addr;   /* +0x18: Thumb entry (|1) of s5_plugin_entry(const S5CoreApi *api, uint32_t cmd, void *arg) */
    uint32_t payload_size; /* +0x1C: payload bytes after 64B header */
    uint32_t bss_size;     /* +0x20: bss bytes to zero after payload */
    uint32_t crc32;        /* +0x24: IEEE CRC32 over payload[0..payload_size) */
    char     short_name[16];/* +0x28: e.g. "S5_VID.S5P" */
    uint32_t flags;        /* +0x38: bit0=requires_reboot_note, etc. */
    uint32_t reserved;     /* +0x3C */
} S5PluginHeader;

_Static_assert(sizeof(S5PluginHeader) == 64, "S5PluginHeader must be 64 bytes");

/* Plugin entry commands */
#define S5_PCMD_INIT           1u /* arg = CcState* (register/probe only, respect default-all-off) */
#define S5_PCMD_APPLY          2u /* arg = CcState* (apply or rollback according to state fields) */
#define S5_PCMD_UNLOAD         3u /* arg = CcState* (rollback all hooks & restore stock) */
#define S5_PCMD_TICK           4u /* arg = CcState* (lightweight periodic / raw-input / frame tick) */
#define S5_PCMD_QUERY          5u /* arg = S5PluginLiveInfo* (fill honest live telemetry) */
#define S5_PCMD_CUSTOM         6u /* arg = plugin-specific action struct */

typedef struct {
    uint8_t  loaded;       /* 1 if binary loaded & verified */
    uint8_t  enabled;      /* 1 if enabled in plugin_enable_mask */
    uint8_t  state_code;   /* S5_PSTAT_* */
    uint8_t  reason_code;  /* 0=none, 1=mut_excl, 2=wait_still_mode, 3=wait_pb1, 4=crc_err, 5=missing_file, 6=hss_warn, 7=wait_card */
    uint32_t version_u32;  /* from S5PluginHeader */
    uint32_t payload_bytes;/* binary payload + bss size */
    uint32_t hit_count;    /* real runtime hits (e.g., skips, af clamps, live wraps, lut bakes) */
    uint32_t aux0;         /* plugin-specific metric 0 */
    uint32_t aux1;         /* plugin-specific metric 1 */
    uint32_t aux2;         /* plugin-specific metric 2 */
    char     filename[16]; /* e.g. "S5_VID.S5P" */
} S5PluginLiveInfo;

/* Stable API table exported by Core (S5_MOD.BIN) to all independent .S5P plugins */
typedef struct S5CoreApi {
    uint32_t abi_version;
    int      (*addr_is_redline)(uint32_t va, uint32_t bytes);
    int      (*hook_patch_bytes)(uint8_t mod_id, uint32_t va, const uint8_t *bytes, uint8_t len);
    int      (*hook_patch_u16)(uint8_t mod_id, uint32_t va, uint16_t val);
    int      (*hook_patch_u32)(uint8_t mod_id, uint32_t va, uint32_t val);
    int      (*hook_patch_bl)(uint8_t mod_id, uint32_t src_va, uint32_t dst_va);
    int      (*hook_patch_bw)(uint8_t mod_id, uint32_t src_va, uint32_t dst_va);
    uint32_t (*hook_rollback_module)(uint8_t mod_id);
    int      (*cas_eeprom_u32)(uint32_t va, uint32_t clear_mask, uint32_t set_mask);
    void     (*dcache_clean_inv)(uint32_t addr, uint32_t bytes);
    void     (*sync_icache)(uint32_t addr, uint32_t bytes);
    void    *(*heap_alloc)(uint32_t bytes, uint32_t align);
    void     (*heap_reset)(void);
    int      (*fs_read_file)(const char *path, uint8_t *dst, uint32_t max_len, uint32_t *out_len);
    int      (*fs_write_file)(const char *path, const uint8_t *src, uint32_t len);
    void     (*report_status)(uint32_t plugin_id, uint8_t state_code, uint8_t reason_code,
                              uint32_t hits, uint32_t aux0, uint32_t aux1, uint32_t aux2);
    volatile S5ModTable *mod_table;
    void    *cc_state;
} S5CoreApi;

typedef int (*s5_plugin_entry_fn)(const S5CoreApi *api, uint32_t cmd, void *arg);

#endif /* S5_MOD_ABI_H */
