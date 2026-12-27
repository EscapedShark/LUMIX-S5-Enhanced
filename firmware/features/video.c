#include "video.h"

#include "cache.h"
#include "catalog.h"
#include "features.h"
#include "patch.h"
#include "settings.h"
#include "stock.h"

/* 原厂用 16 位编号表示一种录像规格，最高位是同一规格的另一种裁切。
 * 一种规格要能用，需要：出现在菜单列表里、在放行名单里、类别表归入 MOV（补丁组 class_*）。 */
#define CROPPED 0x8000u
#define END 0xFFFFu
#define UNCACHED 0x80000000u

enum { NTSC, PAL };
enum { MENU_PAIR = 1, ALLOW_PAIR = 2, PAIR = 3 };
typedef struct {
    uint8_t setting, region, pairs;
    uint16_t quality;
} Extra;

/* 新增规格，按菜单里出现的顺序。5.4K 片门 0xEF / 0xF0 会让相机黑屏挂死，永远不能加进来。
 * 24.00p（0xEE、0xF2、0x9A、0xAB、0xAC、0xBB、0xD3、0xD4）也不能直接加：传感器每秒读 24.00 次的时序原厂有（0x06FC0248 里 1 号驱动
 * 模式的 0x06FB6758），缺的是照尺寸和帧率找到它的那一步，找不到就落到拍照取景的那一种。
 * ALL-I（0x90、0x98、0xA3、0xA9、0xB5、0xB8、0xBC、0xCA、0xD0）查得到读法，可录过的唯一一段画面是花的，上机查清以前不加。
 * 加回来时用 ALLOW_PAIR：旧版没有把它们的裁切版本放进菜单。 */
static const Extra k_extras[] = {
    { S_VIDEO_UNLOCK, NTSC, PAIR, 0xED },       /* 6K 3:2 23.98p */
    { S_VIDEO_UNLOCK, NTSC, PAIR, 0xF4 },       /* 5.9K 29.97p */
    { S_VIDEO_UNLOCK, NTSC, PAIR, 0xF1 },       /* 5.9K 23.98p */
    { S_VIDEO_UNLOCK, NTSC, PAIR, 0x8B },       /* C4K 59.94p */
    { S_VIDEO_UNLOCK, NTSC, 0, 0xC6 },          /* 1080p 119.88p，可录音 */
    { S_VIDEO_UNLOCK, NTSC, PAIR, 0x9D },       /* 4K 47.95p 10bit */
    { S_VIDEO_UNLOCK, PAL, PAIR, 0xF3 },        /* 5.9K 25p */
    { S_VIDEO_UNLOCK, PAL, PAIR, 0x8C },        /* C4K 50p */
    { S_VIDEO_UNLOCK, PAL, 0, 0xC7 },           /* 1080p 100p，可录音 */
};

/* 原厂 MOV 菜单里的规格，每种都带裁切版本。原厂的放行名单直接从相机里读。 */
static const uint8_t k_menu_ntsc[] = { 0x92, 0x94, 0x95, 0x96, 0x97, 0x9B, 0x9F, 0xA1, 0xA5, 0xA8, 0xA7, 0xBE, 0xC0, 0xCC, 0xCE, 0xD1, 0xD2 };
static const uint8_t k_menu_pal[] = { 0x93, 0xFE, 0xFF, 0x9C, 0xA0, 0xA2, 0xA6, 0xBF, 0xC1, 0xCD, 0xCF };
#define STOCK_ALLOW_NTSC 0x06F15E30u
#define STOCK_ALLOW_PAL 0x06F15E9Au

/* ---- 列表 ---- */

#define MENU_ROOM 93u
#define ALLOW_ROOM 128u
typedef struct {
    uint16_t quality, flags, zero[2];
} MenuRow;
typedef struct {
    MenuRow menu[2][MENU_ROOM];
    uint16_t allow[2][ALLOW_ROOM];
} Lists;

/* 两份轮换：原厂正在用的那份不改，写好另一份再换指针。 */
static Lists g_lists[2] ALIGNED(64);
enum { WANTED = 1, BANK = 2 };
static volatile uint32_t g_built; /* 建好的是哪一种，BANK 位是放在哪一份里。都准备好了才写：半路关机的话，下次从头再来 */
enum { REVIEW_SETTINGS = 1, REBUILD_LIST = 2 };
static uint8_t g_todo; /* 要请原厂代码做的 */
uint32_t video_menu_ntsc, video_menu_pal, video_allow_ntsc, video_allow_pal; /* 补丁表引用 */

static uint32_t menu_add(MenuRow *rows, uint32_t n, uint16_t quality) {
    for (uint32_t i = 0; i < n; ++i)
        if (rows[i].quality == quality) return n;
    if (n >= MENU_ROOM - 1u) return n;
    rows[n] = (MenuRow){ quality, 0x0101u, { 0u, 0u } };
    return n + 1u;
}

static uint32_t allow_add(uint16_t *list, uint32_t n, uint16_t quality) {
    for (uint32_t i = 0; i < n; ++i)
        if (list[i] == quality) return n;
    if (n >= ALLOW_ROOM - 1u) return n;
    list[n] = quality;
    return n + 1u;
}

/* 放行名单里原厂的排在前面：正在用的规格不能用了（例如刚关掉解锁），原厂会从头找，换成第一种能用的，那时应当换成原厂的规格。 */
static void build_region(Lists *to, uint32_t region) {
    MenuRow *menu = to->menu[region];
    uint16_t *allow = to->allow[region];
    uint32_t m = 0, a = 0;
    const uint16_t *stock_allow = (const uint16_t *)(uintptr_t)(region == NTSC ? STOCK_ALLOW_NTSC : STOCK_ALLOW_PAL);
    for (uint32_t i = 0; i < ALLOW_ROOM && stock_allow[i] != END; ++i) a = allow_add(allow, a, stock_allow[i]);
    for (uint32_t i = 0; i < COUNT(k_extras); ++i) {
        const Extra *e = &k_extras[i];
        if (e->region != region || !keep.settings.v[e->setting]) continue;
        m = menu_add(menu, m, e->quality);
        if (e->pairs & MENU_PAIR) m = menu_add(menu, m, e->quality | CROPPED);
        a = allow_add(allow, a, e->quality);
        if (e->pairs & ALLOW_PAIR) a = allow_add(allow, a, e->quality | CROPPED);
    }
    const uint8_t *stock_menu = region == NTSC ? k_menu_ntsc : k_menu_pal;
    for (uint32_t i = 0; i < (region == NTSC ? COUNT(k_menu_ntsc) : COUNT(k_menu_pal)); ++i) {
        m = menu_add(menu, m, stock_menu[i]);
        m = menu_add(menu, m, stock_menu[i] | CROPPED);
    }
    menu[m] = (MenuRow){ END, 0u, { 0u, 0u } };
    allow[a] = END;
}

static uint32_t uncached(const void *p) { return (uint32_t)(uintptr_t)p | UNCACHED; }

static void prepare_lists(bool wanted) {
    uint32_t key = 0, bank = g_built & BANK;
    if (wanted) key = WANTED | (keep.settings.v[S_VIDEO_UNLOCK] ? 1u << 8 : 0u) |
                      (uint32_t)keep.settings.v[S_VIDEO_MENU] << 20;
    if (g_built == (key | bank)) return;
    if (wanted) {
        bank ^= BANK;
        Lists *l = &g_lists[bank ? 1 : 0];
        build_region(l, NTSC);
        build_region(l, PAL);
        cache_flush(l, sizeof(*l));
        video_menu_ntsc = uncached(l->menu[NTSC]);
        video_menu_pal = uncached(l->menu[PAL]);
        video_allow_ntsc = uncached(l->allow[NTSC]);
        video_allow_pal = uncached(l->allow[PAL]);
        barrier();
    }
    g_built = key | bank;
}

/* 几种全画幅规格（k_formats）要用到的改动。 */
#define ROWS (1ull << G_MODES_NTSC | 1ull << G_MODES_PAL | 1ull << G_SIZES | 1ull << G_FULL60 | 1ull << G_WIDE_SENSOR | 1ull << G_WIDE)

static bool offered(void);
static bool g_offered;     /* 上次对账后有没有放行 */
static uint8_t g_unlock;   /* “解锁录像格式”上次开着时是哪一档 */

/* 换了列表指针：可能是用户改了设置，也可能是重启时原厂数据被重新载入，刚补回来。
 * 放行靠的改动刚补过，也要请原厂重新评估：补之前它问过的话，得到的是“不能用全画幅”，已经退到别的区域了。 */
void video_changed(uint64_t groups) {
    if (groups >> G_LISTS & 1u) g_todo |= REBUILD_LIST;
    if (feature_value(S_VIDEO_UNLOCK)) g_unlock = feature_value(S_VIDEO_UNLOCK);
    bool now = offered();
    if (now != g_offered || (now && (groups & (ROWS | 1ull << G_FULL_PICK)))) g_todo |= REVIEW_SETTINGS;
    g_offered = now;
}

/* 由界面任务调用：原厂菜单代码也在这个任务里，不会同时读写列表。
 * 原厂自己会按当前制式和录制格式选列表、标记哪些可选。
 * 全画幅能不能选变了，生效的图像区域也要跟着变：用原厂改完任何一项设置之后的那两步。 */
void video_refresh(void) {
    uint32_t todo = g_todo;
    if (!todo) return;
    g_todo = 0;
    if (todo & REVIEW_SETTINGS) {
        stock_settings_touched();
        stock_settings_review();
    }
    if (todo & REBUILD_LIST) stock_refresh_quality_list();
}

/* ---- 菜单的筛选和排序 ---- */

/* 全部规格，按尺寸、帧率、编码从高到低；同一种规格的裁切版本紧跟在后面。带 CINEMA 的是“电影精选”：
 * 4K 以上的 10bit 和 120/100p。测试按原厂自己的规格表核对。 */
#define CINEMA 0x100u
static const uint16_t k_order[] = {
    0xED | CINEMA,                                                                          /* 6K 3:2 */
    0xF4 | CINEMA, 0xF3 | CINEMA, 0xF1 | CINEMA,                                            /* 5.9K */
    0x8B | CINEMA, 0x8C | CINEMA, 0x92, 0x93,                                               /* C4K 60/50p */
    0x94 | CINEMA, 0x95, 0xFE | CINEMA, 0xFF,                                               /* C4K 30/25p */
    0x96 | CINEMA, 0x97,                                                                    /* C4K 24p */
    0x9B | CINEMA, 0x9C | CINEMA, 0x9F, 0xA0,                                               /* 4K 60/50p */
    0x9D | CINEMA,                                                                          /* 4K 48p */
    0xA1 | CINEMA, 0xA5, 0xA2 | CINEMA, 0xA6,                                               /* 4K 30/25p */
    0xA8 | CINEMA, 0xA7,                                                                    /* 4K 24p */
    0xC6 | CINEMA, 0xC7 | CINEMA,                                                           /* 1080p 120/100p */
    0xBE, 0xC0, 0xBF, 0xC1,                                                                 /* 1080p 60/50p */
    0xCC, 0xCE, 0xCD, 0xCF, 0xD1, 0xD2,                                                     /* 1080p 30/25/24p */
};

enum { AS_IS, SORTED, STOCK_ONLY, CINEMA_ONLY }; /* 目录里 video.menu 的取值 */

static bool in_stock_menu(uint16_t quality) {
    for (uint32_t i = 0; i < COUNT(k_menu_ntsc); ++i)
        if (k_menu_ntsc[i] == quality) return true;
    for (uint32_t i = 0; i < COUNT(k_menu_pal); ++i)
        if (k_menu_pal[i] == quality) return true;
    return false;
}

/* 原厂每次重建菜单都会经过这里，所以“正在用的规格”总是当时的那一个：把它筛掉的话，
 * 用户就不知道自己在录什么。别的录制格式（MP4 等）用的不是我们的列表，原样复制。
 *
 * 有的场合原厂只放行 4 种 1080p 规格。它是在复制之后逐个标记的，筛掉的就没得选了，所以那时只排序。 */
void video_copy_menu(void *to, const void *from) {
    stock_copy_menu(to, from);
    uint32_t inside = ((uint32_t)(uintptr_t)from & ~UNCACHED) - (uint32_t)(uintptr_t)g_lists;
    uint8_t mode = feature_value(S_VIDEO_MENU);
    if (mode == AS_IS || inside >= sizeof(g_lists)) return;
    if (stock_quality_limited()) mode = SORTED;

    const MenuRow *rows = from;
    MenuRow *out = to;
    uint8_t place[MENU_ROOM]; /* 每一行排在 k_order 的第几位；表里没有的排在最后，0xFF 为不显示 */
    uint32_t count = 0;
    uint16_t in_use = stock_quality & (uint16_t)~CROPPED;
    for (; count < MENU_ROOM - 1u && rows[count].quality != END; ++count) {
        uint16_t quality = rows[count].quality & (uint16_t)~CROPPED;
        uint32_t k = 0;
        while (k < COUNT(k_order) && (k_order[k] & 0xFFu) != quality) ++k;
        bool wanted = mode == SORTED || quality == in_use || (mode == STOCK_ONLY && in_stock_menu(quality)) ||
                      (mode == CINEMA_ONLY && k < COUNT(k_order) && (k_order[k] & CINEMA));
        place[count] = wanted ? (uint8_t)k : 0xFFu;
    }
    for (uint32_t k = 0; k <= COUNT(k_order); ++k)
        for (uint32_t i = 0; i < count; ++i)
            if (place[i] == k) *out++ = rows[i];
    *out = rows[count];
}

/* ---- 传感器模式表 ---- */

typedef struct {
    uint32_t mode, a, b, fps, name;
} SensorMode;
#define STOCK_MODES_NTSC ((const SensorMode *)(uintptr_t)0x06FAFCBCu)
#define STOCK_MODES_PAL ((const SensorMode *)(uintptr_t)0x06FAFFC8u)
enum { NTSC_STOCK = 39, NTSC_ALL = 46, PAL_STOCK = 22, PAL_ALL = 27 }; /* 与 catalog/video.py 的条目数一致 */

/* 全画幅 60/50p：原厂的代码认得 0x0F 这个编号（4K、60 帧、全画幅），只是表里没有。
 * b 是传感器的读法，0x2C / 0x2D 就是原厂 1080p 60/50p 全画幅用的那种：整个宽度，两两合并，约 3000×1684。 */
enum { FULL_4K_60 = 0x0F };

/* 21:9 48p 和 50p：原厂的代码认得 0x28（5.9K、60/50 帧），表里没有，S5 也没有这个规格。NTSC 的拿来放 47.95 帧（选行的跳转表见
 * wide_sensor），PAL 的就是 50 帧。0x27、0x35 是我们填的读法编号：整个宽度、逐像素，只读中间 2460 行。相机全程按 5.9K 对待它们，
 * 内存也就按大画面准备。两行都在各自那张表的最后。
 * 编号不能随便挑：原厂按编号认是不是 50 帧（0x0649E9F6），屏幕照它定刷新，0x35 在它认的那些里面。 */
enum { WIDE_59K = 0x28, KEY_48 = 0x27, KEY_50 = 0x35, WIDE_NTSC = NTSC_ALL - 1, WIDE_PAL = PAL_ALL - 1 };
static const uint8_t k_wide_flags[33] = { [13] = 1 }; /* 和 5.9K 的标志一样。单独一份，凭指针就能认出是我们的取景 */
static const SensorMode k_more_ntsc[NTSC_ALL - NTSC_STOCK] = {
    { 0x62, 0x11, 0x22, 48, 0x08AABE9F }, { 0x92, 0x11, 0x42, 48, 0x08AABF65 }, /* 4K 48p：APS-C、逐像素 */
    { 0x0E, 16, 73, 120, 0x08AABE1B }, { 0x5E, 16, 73, 120, 0x08AABEC0 }, { 0x8E, 16, 73, 120, 0x08AABF86 },
    { FULL_4K_60, 0x11, 0x2C, 60, 0x08AABDFA },
    { WIDE_59K, 0x11, KEY_48, 48, 0u }, /* 0：标志用 k_wide_flags */
};
static const SensorMode k_more_pal[PAL_ALL - PAL_STOCK] = {
    { 0x0E, 16, 73, 100, 0x08AABE1B }, { 0x5E, 16, 73, 100, 0x08AABEC0 }, { 0x8E, 16, 73, 100, 0x08AABF86 },
    { FULL_4K_60, 0x11, 0x2D, 50, 0x08AABDFA },
    { WIDE_59K, 0x11, KEY_50, 50, 0u },
};
static SensorMode g_modes_ntsc[NTSC_ALL] ALIGNED(64), g_modes_pal[PAL_ALL] ALIGNED(64);
uint32_t video_modes_ntsc, video_modes_pal; /* 补丁表引用；为 0 表示还没准备好 */

static uint32_t extend(SensorMode *to, const SensorMode *stock_modes, uint32_t n, const SensorMode *more, uint32_t extra) {
    if (stock_modes[0].mode != 0x29u || stock_modes[0].a != 0x11u) return 0u; /* 不是认识的表 */
    for (uint32_t i = 0; i < n; ++i) to[i] = stock_modes[i];
    for (uint32_t i = 0; i < extra; ++i) {
        to[n + i] = more[i];
        if (!more[i].name) to[n + i].name = (uint32_t)(uintptr_t)k_wide_flags;
    }
    cache_flush(to, (n + extra) * sizeof(*to));
    return (uint32_t)(uintptr_t)to;
}

static void prepare_shapes(void);

void video_prepare(uint64_t want) {
    prepare_lists(want >> G_LISTS & 1u);
    prepare_shapes();
    if (!video_modes_ntsc) video_modes_ntsc = extend(g_modes_ntsc, STOCK_MODES_NTSC, NTSC_STOCK, k_more_ntsc, COUNT(k_more_ntsc));
    if (!video_modes_pal) video_modes_pal = extend(g_modes_pal, STOCK_MODES_PAL, PAL_STOCK, k_more_pal, COUNT(k_more_pal));
}

/* 取景的模式号里带着“表里第几行”，相机之后都凭它查尺寸和帧率。正用着我们加的行时撤掉这张表，它就查不到了，
 * 所以先留着，等它换到别的模式再撤。模式号：最高 4 位是种类，1、2、4 查的是录像模式表，但第 27 位为 1 时是慢动作，
 * 用别的表；第 16-19 位是制式；最低 8 位是第几行。 */
static bool on_row(uint32_t view, uint32_t region, uint32_t first, uint32_t last) {
    uint32_t id = view ? *(const volatile uint32_t *)(uintptr_t)view : 0u, row = id & 0xFFu;
    return (0x16u >> (id >> 28) & 1u) && !(id >> 27 & 1u) && (id >> 16 & 15u) == region && row >= first && row <= last;
}
static bool on_our_row(uint32_t view) { return on_row(view, NTSC, NTSC_STOCK, 0xFFu) || on_row(view, PAL, PAL_STOCK, 0xFFu); }

/* 两种 21:9 的取景：裁多大，画面比例是多少。48p 裁 5840×2432，再缩成要录的尺寸；50p 裁多大就录多大，一个像素对一个像素。 */
typedef struct {
    uint16_t width, height, across, down;
} Wide;
static const Wide k_wide[] = { [NTSC] = { 5840, 2432, 12, 5 }, [PAL] = { 5120, 2272, 160, 71 } };
static const Wide *wide_view(uint32_t view) {
    return on_row(view, NTSC, WIDE_NTSC, WIDE_NTSC) ? &k_wide[NTSC] : on_row(view, PAL, WIDE_PAL, WIDE_PAL) ? &k_wide[PAL] : 0;
}

/* ---- 我们加的几种全画幅规格 ---- */

/* 录成哪一种尺寸，见 k_shapes。 */
enum { SHAPE_3K_60, SHAPE_3K_50, SHAPE_WIDE_54K, SHAPE_WIDE_4K, SHAPE_WIDE_51K, SHAPES, AS_STOCK = SHAPES };

/* 成像设置里用到的几项。SLOW_QUICK 非 0 为慢动作、快动作。画面比例占两个字节：5.9K 和 6K 3:2 的尺寸是同一个编号，靠它区分。 */
enum { AREA = 0xB3, SLOW_QUICK = 0x143, RATE = 0x187, ASPECT = 0x188, SIZE = 0x18A, FULL = 0, APSC = 2, UHD = 5, C4K = 6, K59 = 10, P48 = 4, P50 = 6, P60 = 7, WIDE_16_9 = 0x300 };

/* 用户选的是原厂的画质，图像区域选全画幅，录成的就是我们的规格。原厂这几种画质用不了全画幅，所以不会和原厂的混淆。
 * like 是同样尺寸的 30/25/24p，全画幅能不能用照它的来；told 是交给成像的尺寸：21:9 的两种要它按 5.9K 对待，界面自己仍然当它是 4K、C4K。 */
typedef struct {
    uint8_t quality, like, size, rate, told, shape;
} Format;
static const Format k_formats[] = {
    { 0x9B, 0xA1, UHD, P60, UHD, SHAPE_3K_60 },     /* 4K 59.94p 10bit */
    { 0x9C, 0xA2, UHD, P50, UHD, SHAPE_3K_50 },     /* 4K 50p 10bit */
    { 0x9D, 0xA8, UHD, P48, K59, SHAPE_WIDE_54K },  /* 4K 47.95p 10bit；另一档是 SHAPE_WIDE_4K */
    { 0x8C, 0xFE, C4K, P50, K59, SHAPE_WIDE_51K },  /* C4K 50p 10bit */
};

/* 成像设置要的是其中哪一种。 */
static const Format *asked(void) {
    if (stock_imaging[AREA] != FULL) return 0;
    for (uint32_t i = 0; i < COUNT(k_formats); ++i)
        if (stock_imaging[SIZE] == k_formats[i].told && stock_imaging[RATE] == k_formats[i].rate) return &k_formats[i];
    return 0;
}

/* 设置已经交给成像、取景还没有换过来的那一小会儿也算正用着。 */
uint64_t video_hold(uint64_t want) {
    return on_our_row(stock_views[0]) || on_our_row(stock_views[1]) || asked() ? ROWS & ~want : 0u;
}

/* ---- 换一种尺寸录制 ---- */

/* 录制器内部的编号：4K、C4K 10bit 200M 的编码和文件格式；最后一个是 5.4K 29.97p 的编码，S5 没有这个规格，但参数都在。 */
enum { CODEC_4K_60 = 0x1024, CODEC_4K_50 = 0x1025, CODEC_4K_48 = 0x1061, CODEC_C4K_50 = 0x104A, FILE_4K_60 = 0x2BC, FILE_4K_48 = 0x2BE, FILE_C4K_60 = 0x2AF,
       CODEC_54K_30 = 0x1054 };

/* 原厂录像用过的宽度都是 64 的倍数，高是 16 的倍数；画面左右分给两个编码核心，左边一块的宽是 128 的倍数。
 *
 * 全画幅 3K 60p：传感器给到约 3000×1684。裁切取 5888×3328（宽和原厂 5.9K 一样），两两合并后正好是 2944×1664，一一对应，不缩放。
 * 21:9 48p：裁切 5840×2432，缩成 2.4:1。5376×2240 在 47.95 帧下每秒的行数和像素数，与同一代处理器上官方的 5.4K 29.97p
 * （5376×3584）完全相同。
 * 21:9 50p：5120×2272，不缩放。每个编码核心每秒 28.4 万格，夹在实机录过的 5376×2240 47.95p（28.2 万）和 5.9K 29.97p（28.7 万）中间。 */
typedef struct {
    uint16_t codec, file, width, height, left;
} Shape;
static const Shape k_shapes[SHAPES] = {
    [SHAPE_3K_60] = { CODEC_4K_60, FILE_4K_60, 2944, 1664, 1536 },
    [SHAPE_3K_50] = { CODEC_4K_50, FILE_4K_60, 2944, 1664, 1536 },
    [SHAPE_WIDE_54K] = { CODEC_4K_48, FILE_4K_48, 5376, 2240, 2688 },
    [SHAPE_WIDE_4K] = { CODEC_4K_48, FILE_4K_48, 3840, 1600, 1920 },
    [SHAPE_WIDE_51K] = { CODEC_C4K_50, FILE_C4K_60, 5120, 2272, 2560 },
};

static struct {
    uint32_t encoder[COUNT(stock_encoder_4k60[0])], tiles[COUNT(stock_tiles_4k60[0])], tuning[COUNT(stock_tuning_4k60[0])];
} g_params[SHAPES];
static bool g_fitted; /* 上面的参数都改好了 */

static void copy_words(uint32_t *to, const volatile uint32_t *from, uint32_t n) {
    for (uint32_t i = 0; i < n; ++i) to[i] = from[i];
}

/* 照原厂的参数改尺寸。每个字段怎样由宽高算出来，是比较原厂的各种尺寸得出的，见 test_full60。base 是 encoder 原来的宽。 */
static bool fit(uint32_t shape, const volatile uint32_t *encoder, uint32_t base, const volatile uint32_t *tuning) {
    enum { GRID = 32, PARTS = 4 }; /* 编码按 32 行一格，上下分 4 段 */
    uint32_t *e = g_params[shape].encoder, *t = g_params[shape].tiles, *d = g_params[shape].tuning;
    copy_words(e, encoder, COUNT(stock_encoder_4k60[0]));
    copy_words(t, stock_tiles_4k60[0], COUNT(stock_tiles_4k60[0]));
    copy_words(d, tuning, COUNT(stock_tuning_4k60[0]));
    if (e[8] != base || t[0] != (1920u / GRID << 16 | 2u) || d[459] != 1920u || d[462] != 2160u) return false; /* 不是认识的内容 */

    uint32_t width = k_shapes[shape].width, height = k_shapes[shape].height, left = k_shapes[shape].left, right = width - left;
    uint32_t rows = (height + GRID - 1u) / GRID, part = (rows + PARTS - 1u) / PARTS;
    e[8] = width, e[9] = height;
    e[21] = height / GRID, e[23] = rows;        /* 上下两片各多少行（每行 16） */
    e[24] = width / 16u * (height / GRID);      /* 第二片从第几块开始 */
    t[0] = left / GRID << 16 | 2u;              /* 左边一块占几格；一共两块 */
    t[17] = part * 0x10001u, t[18] = part;      /* 前三段每段几格，最后一段是剩下的 */
    t[54] = t[62] = t[88] = d[459] = left;
    t[64] = t[90] = d[461] = right;
    t[56] = t[66] = width;
    t[55] = t[57] = t[65] = t[67] = t[89] = t[91] = d[460] = d[462] = height;
    return true;
}

/* 帧率、GOP 和一帧的时长，用另一份参数里的。 */
static void take_rate(uint32_t shape, const volatile uint32_t *from) {
    enum { FPS = 10, GOP = 15, TICK = 19 };
    uint32_t *e = g_params[shape].encoder;
    e[FPS] = from[FPS], e[GOP] = from[GOP], e[TICK] = from[TICK];
}

static void prepare_shapes(void) {
    if (g_fitted) return;
    /* 比 4K 大的照 5.4K 29.97p 的来：级别、内存用量都是给大画面的，只把帧率换掉。
     * 细节参数原厂分两套，48 帧以下一套，50 帧以上一套。5120×2272 用前一套：同样多的工作量，这台相机用它录过。 */
    if (!fit(SHAPE_3K_60, stock_encoder_4k60[0], 3840u, stock_tuning_4k60[0]) || !fit(SHAPE_3K_50, stock_encoder_4k60[1], 3840u, stock_tuning_4k60[1]) ||
        !fit(SHAPE_WIDE_54K, stock_encoder_54k30, 5376u, stock_tuning_4k48) || !fit(SHAPE_WIDE_4K, stock_encoder_4k48, 3840u, stock_tuning_4k48) ||
        !fit(SHAPE_WIDE_51K, stock_encoder_54k30, 5376u, stock_tuning_4k48)) return;
    take_rate(SHAPE_WIDE_54K, stock_encoder_4k48);
    take_rate(SHAPE_WIDE_51K, stock_encoder_4k60[1]);
    g_fitted = true;
}

/* 要动的地方是不是全都在位。编码器初始化的那处调用在另一个分区里，万一被原厂重新载入冲掉，就整套都按原厂的走，不能一半一半；
 * 所以每次都现查，不靠对账时的记录。 */
static bool ready(void) {
    return g_fitted && patch_intact(G_MODES_NTSC) && patch_intact(G_MODES_PAL) && patch_intact(G_SIZES) && patch_intact(G_FULL60) &&
           patch_intact(G_WIDE_SENSOR) && patch_intact(G_WIDE);
}

/* 现在录成哪一种尺寸。
 *
 * 看的是设置，不是当时的取景：在拍照档按红键录像，停下来时取景马上切回照片，而文件还在收尾。 */
static uint32_t recording(void) {
    const Format *f = asked();
    if (!f || !ready()) return AS_STOCK;
    uint32_t value = feature_value(S_VIDEO_UNLOCK); /* 刚关掉、取景还没有换走时是 0，照原来那一档 */
    return f->shape == SHAPE_WIDE_54K && (value ? value : g_unlock) == 2u ? SHAPE_WIDE_4K : f->shape;
}

/* 录制器问的是不是正在录的这种编码。 */
static const Shape *shape_of(uint32_t mode) {
    uint32_t shape = recording();
    return shape < SHAPES && k_shapes[shape].codec == mode ? &k_shapes[shape] : 0;
}

const uint32_t *video_encoder(uint32_t mode) {
    const Shape *s = shape_of(mode);
    return s ? g_params[s - k_shapes].encoder : stock_encoder_settings(mode);
}

const uint32_t *video_tiles(uint32_t mode) {
    const Shape *s = shape_of(mode);
    return s ? g_params[s - k_shapes].tiles : stock_encoder_tiles(mode);
}

const uint32_t *video_tuning(uint32_t mode) {
    const Shape *s = shape_of(mode);
    return s ? g_params[s - k_shapes].tuning : stock_encoder_tuning(mode);
}

/* 比 4K 大的，这两份照 5.4K 29.97p 的来。 */
static uint32_t as_54k(uint32_t mode) {
    const Shape *s = shape_of(mode);
    return s && s->width > 4096u ? (uint32_t)CODEC_54K_30 : mode;
}
const uint32_t *video_quant(uint32_t mode) { return stock_encoder_quant(as_54k(mode)); }
const uint32_t *video_level(uint32_t mode) { return stock_encoder_level(as_54k(mode)); }

void video_codec_size(const uint32_t *recipe, uint32_t *width, uint32_t *height) {
    stock_codec_size(recipe, width, height);
    const Shape *s = shape_of(recipe[2]);
    if (s) *width = s->width, *height = s->height;
}

void video_file_size(uint32_t format, uint32_t *width, uint32_t *height) {
    stock_file_size(format, width, height);
    uint32_t shape = recording();
    if (shape < SHAPES && k_shapes[shape].file == format) *width = k_shapes[shape].width, *height = k_shapes[shape].height;
}

/* 送去编码的那一帧：3K 时原厂给的是 4K，21:9 时是 5.9K 或 6K。分析用的两张小图不动。
 * 要看编号，不能看尺寸：16:9 的 4K 照片也是 3840×2160（编号 6），拍它的时候，设置里还是录像用的画质。
 * 缺了东西时，录制器别处问到的都是原厂那种画质的尺寸，这里也跟着给，不能一半一半：画面会变形，但不会把编码器搞乱。 */
void video_frame_size(uint32_t fixed, uint32_t kind, uint16_t *size, uint32_t *small, uint32_t *tiny) {
    enum { VIDEO_4K = 3, VIDEO_6K = 13, VIDEO_59K = 15 };
    stock_frame_size(fixed, kind, size, small, tiny);
    bool large = kind == VIDEO_59K || kind == VIDEO_6K;
    const Format *f = !fixed && (large || kind == VIDEO_4K) ? asked() : 0;
    if (!f || large != (f->told == K59)) return;
    uint32_t shape = recording();
    size[0] = shape < SHAPES ? k_shapes[shape].width : f->size == C4K ? 4096u : 3840u;
    size[1] = shape < SHAPES ? k_shapes[shape].height : 2160u;
}

/* ---- 放行全画幅 ---- */

/* 都在位才放行：没备好就让用户选到的话，相机查不到读法，会黑屏。
 * 放行的那几处调用自己也要齐：界面有几条路去问，不能有的说行、有的说不行。 */
static bool offered(void) { return feature_value(S_VIDEO_UNLOCK) && patch_intact(G_FULL_PICK) && ready(); }

/* 这几种画质能不能用全画幅，和同样尺寸的 30/25/24p 一样；别的画质照旧，慢动作、快动作也照旧。 */
uint32_t video_full_frame(uint32_t quality) {
    for (uint32_t i = 0; i < COUNT(k_formats); ++i)
        if (k_formats[i].quality == (quality & ~CROPPED)) return stock_full_frame(offered() && !stock_slow_quick() ? k_formats[i].like : quality);
    return stock_full_frame(quality);
}

/* 界面把整包设置交给成像时：21:9 的两种，告诉成像这是 5.9K。C4K 的画面是 17:9，也要一起改成 5.9K 的 16:9。
 * 界面以为能用全画幅、实际却缺了东西（例如某处改动刚被原厂冲掉）时，换成 APS-C：成像查不到读法的话会黑屏。
 * 慢动作、快动作也换：它们有自己的一套读法，对不上我们的尺寸。成像看的就是这一项，和界面的说法万一不一致，以它为准。 */
uint32_t video_settings(uint8_t *imaging, const void *settings) {
    uint32_t r = stock_settings_out(imaging, settings);
    if (imaging[AREA] != FULL) return r;
    for (uint32_t i = 0; i < COUNT(k_formats); ++i) {
        const Format *f = &k_formats[i];
        if (imaging[SIZE] != f->size || imaging[RATE] != f->rate) continue;
        if (!offered() || imaging[SLOW_QUICK]) imaging[AREA] = APSC;
        else if (f->told != f->size) imaging[SIZE] = f->told, imaging[ASPECT] = WIDE_16_9 & 0xFFu, imaging[ASPECT + 1] = WIDE_16_9 >> 8;
        break;
    }
    return r;
}

/* ---- 21:9 ---- */

/* 裁多大。view 是取景的描述：第 9 个字是传感器的读法，第 12 个字指向标志。原厂的 5.9K 取 5888×3312，传感器这时只给 2460 行，
 * 它会等比缩小，宽度就只剩 4373 了。认的是取景本身，不是设置：换画质的一瞬间，设置已经是新的，取景还是我们的。 */
uint32_t video_crop(const uint32_t *view, uint32_t aspect, uint32_t a, uint32_t b, uint32_t *size) {
    uint32_t r = stock_crop(view, aspect, a, b, size);
    if (view[11] == (uint32_t)(uintptr_t)k_wide_flags) {
        const Wide *w = &k_wide[view[8] == KEY_50 ? PAL : NTSC];
        size[0] = stock_crop_now[0] = w->width;
        size[1] = stock_crop_now[1] = w->height;
    }
    return r;
}

/* 每一帧的画面比例：低 32 位是宽，高 32 位是高。取景和回放照它加黑边，送去编码时也照它取画面。
 * 拍照档选 16:9 时也会走到这里，所以要看正在用的是不是我们的取景。 */
static __attribute__((used)) uint64_t frame_aspect(void) {
    const Wide *w = wide_view(stock_views[1]);
    return w ? (uint64_t)w->down << 32 | w->across : 9ull << 32 | 16u;
}

/* 替掉原厂的 strd r0, r1, [r9]，那之前刚把 16 和 9 放进 r0、r1。
 * 不换前面那两条：它们各占 2 个字节，别的核心可能正好停在中间，换成一条 4 字节的调用以后，会从半截开始执行。 */
__attribute__((naked)) void video_aspect(void) {
    __asm__ volatile("push {r4, lr}\n\tbl frame_aspect\n\tstrd r0, r1, [r9]\n\tpop {r4, pc}");
}

/* 11 号驱动模式原厂只用来放大对焦，读哪一段跟着对焦框走，而且会一直记着。录像要正中间那一段。 */
uint32_t video_first_line(uint32_t shift, uint32_t on) {
    return stock_first_line(wide_view(stock_views[0]) || wide_view(stock_views[1]) ? 0u : shift, on);
}

/* ---- 等效焦距 ---- */

/* 写进文件的等效焦距要乘上裁掉了多少。原厂录像时只认得 APS-C 的几种，别的都当作整个宽度；我们的 21:9 取景照实际裁的算，
 * 整个传感器宽 6000。3K 60p 和原厂的全画幅一样宽，不用管。 */
uint32_t video_field_ratio(uint32_t kind) {
    enum { MOVIE = 2, FRAME = 3, WHOLE = 0x400, SENSOR = 6000 };
    const Wide *w = kind == MOVIE || kind == FRAME ? wide_view(stock_views[1]) : 0;
    return w ? (uint32_t)(SENSOR * WHOLE) / w->width : stock_field_ratio(kind);
}

/* ---- HEVC 码率 ---- */

/* 原厂自己就会换算：平均码率 = 9600 万 × 核心数 × 百分比，不超过参数里写的；最大码率和码率控制的两个数按同样的比例变。
 * 百分比平时是 100，慢动作不到 100，快动作超过 100。200M 的几种乘上 75% 和 50%，得到的正是原厂自己 150M、100M 那两档的数，见 test_rate。 */
static const uint8_t k_share[] = { 100, 75, 50 };   /* 目录里 video.hevc_rate 的三个取值 */

/* 这种编码现在降到百分之几，不降的是 100。encoder 是它的参数。编号比 0x1024 小的 200M 是 6K 照片用的，不动。 */
static uint32_t share_of(uint32_t mode, const uint32_t *encoder) {
    enum { AVERAGE = 18, RATE_200M = 192000000, FIRST_VIDEO = 0x1024 };
    return mode < FIRST_VIDEO || encoder[AVERAGE] != RATE_200M ? 100u : k_share[feature_value(S_VIDEO_HEVC_RATE)];
}

/* context 是录制器给这一路编码记的东西。超过 100 的百分比，原厂也当 100，所以先封顶再打折；往上取整，不会变成 0。 */
static __attribute__((used)) uint32_t rate_percent(const uint32_t *context, const uint32_t *encoder) {
    enum { MODE = 1, PERCENT = 0x1278 / 4 };
    uint32_t percent = context[PERCENT], share = share_of(context[MODE], encoder);
    return share == 100u ? percent : ((percent < 100u ? percent : 100u) * share + 99u) / 100u;
}

/* 替掉原厂的 ldr.w r1, [r5, #0x278]。这时 r5 = context + 0x1000，r4 = encoder；r0、r2、r3 是算到一半的，后面还要用。 */
__attribute__((naked)) void video_rate(void) {
    __asm__ volatile("push {r0, r2, r3, lr}\n\tsub.w r0, r5, #0x1000\n\tmov r1, r4\n\tbl rate_percent\n\tmov r1, r0\n\tpop {r0, r2, r3, pc}");
}

/* 还能录多久，原厂只在慢动作、快动作时照实际的码率算；平常录像照文件格式名义上的算，待机时、录像中都是。 */
uint32_t video_format_rate(uint32_t format) {
    uint32_t rate = stock_format_rate(format), mode = stock_format_codec(format, 0);
    uint32_t share = share_of(mode, stock_encoder_settings(mode));
    return share == 100u ? rate : rate / 100u * share;
}

/* 原厂照一张固定的表写码率，降过的换成实际的。200M 的 MOV 里，不是 ALL-I 的就是 HEVC。 */
uint32_t video_rate_text(uint32_t quality, const void *table, uint32_t column) {
    enum { FORMAT = 1, GOP = 6, MOV = 6, ALL_INTRA = 0 };
    static const uint16_t k_text[] = { 0x2624, 0x2620, 0x2621 };    /* 200M、150M、100M */
    uint32_t text = stock_quality_text(quality, table, column);
    if (text != k_text[0]) return text;
    const uint32_t *row = stock_quality_row(quality);
    return row[FORMAT] == MOV && row[GOP] != ALL_INTRA ? k_text[feature_value(S_VIDEO_HEVC_RATE)] : text;
}
