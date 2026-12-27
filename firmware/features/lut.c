#include "lut.h"

#include "diag.h"
#include "features.h"
#include "fs.h"
#include "luts.h"
#include "settings.h"
#include "stock.h"

/* 相机把传感器数据变成照片或视频画面时，中间有一级三维 LUT，原厂的创意滤镜和黑白滤镜用的就是它。每次准备
 * 参数，原厂都调用 0x065251C0 决定这一级用哪张表：拍照（和机内 RAW 显影）、取景和录像各有一处调用。我们先让它
 * 照常决定，它没有用到这一级时，再换成自己的表。之后全由硬件完成，不占处理器时间，也不影响连拍。
 *
 * 表的格式和两种含义见 tools/lut.py。选好 LUT 时就把 729 个字算好，钩子里只是复制。 */

typedef struct {
    uint32_t bank[2];                   /* 写进哪一套寄存器，由原厂决定 */
    uint8_t type, zero;                 /* 7 绝对值，15 差值；0 不用这一级 */
    uint16_t extra;                     /* 原厂的表都填 0 */
    uint32_t table;                     /* 用哪张表；7 为直接用下面的内容 */
    uint32_t node[LUT_NODES];           /* Y << 12 | Cb << 6 | Cr */
} Stage;
_Static_assert(offsetof(Stage, node) == 16, "与原厂的结构一致");
/* 标志 5 也是绝对值，但亮度绕过这一级，原厂只用在不改亮度的表上；改亮度的都用 7，下一级看到 7 会给亮度补增益。 */
enum { ABSOLUTE = 7, DIFFERENCE = 15 };
enum { OURS = 7, PLAIN = 2 };                           /* 表的编号：0 不用，1、2 几乎不改颜色，3 以上是滤镜 */
enum { STYLE = 0x08, FILTER = 0x28, NO_FILTER = 0x16 }; /* 参数里照片格调、创意滤镜的位置；没有滤镜时的编号 */
enum { PHOTO, VIEW };

typedef struct {
    uint32_t version;                   /* 正在改写时是奇数，改完加到下一个偶数 */
    uint32_t node[2][LUT_NODES];        /* 拍照、取景和录像 */
    uint8_t type[2], vlog;
} Ready;

static Ready g_ready[2];                /* 轮流使用：换 LUT 时，另一个核心可能正在读旧的那份 */
static uint32_t g_using;                /* 0 没有，1、2 为 g_ready 的第几份 */
static uint32_t g_made;                 /* 上面那份是按什么算的；0 为没有 */
static uint8_t g_paused;                /* 按了 Fn 键，暂时看原来的颜色 */
enum { TAKEN = 0x100, SEEN = 0x200 };
static uint16_t g_view;                 /* 取景最近一次的照片格调；TAKEN 开着创意滤镜或黑白滤镜；0 为打开开关之后还没有准备过画面 */

#define ROOM ((sizeof(LutFile) + SECTOR - 1u) & ~(SECTOR - 1u))
static union {
    LutFile file;
    uint8_t bytes[ROOM];
} g_card ALIGNED(64);
static uint32_t g_card_count, g_card_loads;     /* 卡上有几个可用；读过几次 */
static uint8_t g_reading;               /* 正在读；关机打断了它，下次开机还是 1 */

/* ---- 存储卡上的 LUT ---- */

static bool intact(const LutFile *f, int32_t got) {
    if (got < 16 || f->magic != LUT_FILE_MAGIC || !f->count || f->count > CARD_LUTS) return false;
    if (f->bytes != 16u + f->count * sizeof(f->item[0]) || (uint32_t)got < f->bytes) return false;
    uint32_t sum = 0;
    for (const uint32_t *w = (const uint32_t *)(const void *)f->item, *end = w + (f->bytes - 16u) / 4u; w < end; ++w) sum = (sum << 5 | sum >> 27) + *w;
    return sum == f->sum;
}

void lut_start(uint8_t drive) {
    __atomic_store_n(&g_reading, 1u, __ATOMIC_RELEASE);
    g_card_count = 0;
    ++g_card_loads;
    for (uint32_t i = 0; i < 2u; ++i) {
        int32_t got = fs_load(drive ^ (uint8_t)i, LUT_FILE, g_card.bytes, ROOM);
        if (!intact(&g_card.file, got)) continue;
        g_card_count = g_card.file.count;
        break;
    }
    diag.lut_card[0] = g_card_count;
    __atomic_store_n(&g_reading, 0u, __ATOMIC_RELEASE);
}

bool lut_unfinished(void) { return g_reading; }

/* 这个编号在菜单里是第几个。0 是“未选”，没有这个编号时也是 0。 */
static uint32_t position(uint8_t choice) {
    uint32_t at = LUT_CHOICES - 1u;
    while (at && k_lut_order[at] != choice) --at;
    return at;
}

static const Lut *find(uint8_t choice) {
    uint32_t n = position(choice) - 1u;
    if (n < LUT_BUILTIN) return &k_luts[n];
    n -= LUT_BUILTIN;
    return n < g_card_count ? &g_card.file.item[n].lut : 0;
}

/* 要套哪一个：开关关着，还没有选，或者按住 DISP 开的机，都是 0。 */
static uint8_t chosen(void) { return keep.settings.v[S_COLOR_ON] && !keep.plain ? keep.settings.v[S_COLOR_LUT] : 0u; }

/* 正在读卡，或者读到一半关机、还没有补读：卡上的 LUT 这时查不到，画面用的还是原来算好的那份。 */
static bool kept(uint8_t choice) { return g_reading && g_using && (uint8_t)g_made == choice; }

bool lut_missing(void) {
    uint8_t choice = chosen();
    return choice && !find(choice) && !kept(choice);
}

static bool for_vlog(uint8_t choice) {
    const Lut *lut = find(choice);
    uint32_t n = g_using;
    return lut ? lut->vlog : n && kept(choice) && g_ready[n - 1u].vlog;
}

LutPlace lut_place(uint8_t choice) {
    LutPlace place = { 0, 0, 0 };
    uint32_t at = find(choice) ? position(choice) : 0u;
    for (uint32_t i = 0; i < LUT_SERIES && at >= k_lut_series[i].first; ++i) {
        uint32_t first = k_lut_series[i].first, end = i + 1u < LUT_SERIES ? k_lut_series[i + 1u].first : first + g_card_count;
        place = (LutPlace){ &k_lut_series[i].name, at - first + 1u, end - first };
    }
    return place;
}

uint8_t lut_step(uint8_t choice, int32_t step) {
    uint32_t at = position(choice);
    do at = (at + (step < 0 ? LUT_CHOICES - 1u : 1u)) % LUT_CHOICES;
    while (!find(k_lut_order[at]));
    return k_lut_order[at];
}

uint8_t lut_next_series(uint8_t choice) {
    uint32_t at = position(choice);
    for (uint32_t i = 0; i < LUT_SERIES; ++i) {
        uint32_t first = k_lut_series[i].first;
        if (first > at && find(k_lut_order[first])) return k_lut_order[first];
    }
    return k_lut_order[k_lut_series[0].first];
}

bool lut_name(uint8_t choice, char *to, uint32_t room) {
    uint32_t n = position(choice) - 1u - LUT_BUILTIN, i = 0;
    if (n >= g_card_count) return false;
    for (; i + 1u < room && i < sizeof(g_card.file.item[n].name) && g_card.file.item[n].name[i]; ++i) to[i] = g_card.file.item[n].name[i];
    to[i] = 0;
    return i != 0u;
}

/* ---- 算好要写进硬件的数据 ---- */

static int32_t limit(int32_t v, int32_t low, int32_t high) { return min32(max32(v, low), high); }

/* 绝对值：亮度的每一步还要算上下一级的增益 0x83/0x80。 */
static int32_t absolute_value(int32_t to, bool luma) { return limit(luma ? (to * 0x80 + 2 * 0x83) / (4 * 0x83) : (to + 2) >> 2, 0, 63); }

/* 与 tools/lut.py 的 Table.words() 一致。 */
static void make(Ready *to, const Lut *lut, uint32_t strength) {
    static const uint16_t parts[] = { 256, 192, 128, 64 }; /* 100%、75%、50%、25% */
    uint32_t version = to->version | 1u;                   /* 上次断在半路的，本来就是奇数 */
    __atomic_store_n(&to->version, version, __ATOMIC_RELAXED);
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
    for (uint32_t k = 0; k < 2u; ++k) {
        bool absolute = lut->absolute[k] >> strength & 1u;
        for (uint32_t i = 0; i < LUT_NODES; ++i) {
            uint32_t word = 0, at = k_lut_nodes[i];
            for (uint32_t c = 0; c < 3u; ++c, at >>= 4) {
                int32_t move = (lut->move[k][i][c] * (1 << lut->shift[k]) * parts[strength] + 128) >> 8;
                int32_t v = absolute ? absolute_value((int32_t)(at & 15u) * 32 + move, c == 0u) : limit(move, -31, 31);
                word = word << 6 | ((uint32_t)v & 63u);
            }
            to->node[k][i] = word;
        }
        to->type[k] = absolute ? ABSOLUTE : DIFFERENCE;
    }
    to->vlog = lut->vlog;
    __atomic_store_n(&to->version, version + 1u, __ATOMIC_RELEASE);
}

/* 断电可能停在任意一步：先忘掉旧的记号，算完、换上，最后才记下新的，没做完的下次开机重做。 */
void lut_prepare(void) {
    uint8_t choice = chosen(), strength = keep.settings.v[S_COLOR_STRENGTH] & 3u;
    uint32_t want = choice | (uint32_t)strength << 8;
    if (!feature_value(S_COLOR_ON)) __atomic_store_n(&g_view, 0u, __ATOMIC_RELAXED); /* 开关到刚才为止都关着，没有钩子，留下的记录是很早以前的 */
    if (g_reading && choice && (uint16_t)g_made == want) return; /* 读卡被关机打断，还没补读：先沿用原来算好的 */
    const Lut *lut = find(choice);
    uint32_t made = lut ? want | g_card_loads << 16 : 0u, next = 0;
    if (made && made == g_made) return;
    __atomic_store_n(&g_made, 0u, __ATOMIC_RELEASE);
    g_paused = 0;
    if (lut) {
        next = g_using == 1u ? 2u : 1u;
        make(&g_ready[next - 1u], lut, lut->vlog ? 0u : strength); /* V-Log 只还原一部分，画面还是灰的，像没有生效 */
    }
    __atomic_store_n(&g_using, next, __ATOMIC_RELEASE);
    __atomic_store_n(&g_made, made, __ATOMIC_RELEASE);
}

/* ---- 钩子 ---- */

/* 照片格调和 LUT 配不配。V-Log 有两个编号，原厂（0x066A07F4）一样对待，菜单里能选到的是 0x0A。
 * HLG 的亮度曲线和色域都不同，LUT 套上去颜色会错。 */
static uint8_t clash(uint8_t style, bool vlog) {
    if (style == 0x0Cu || style == 0x11u || style == 0x17u) return LUT_NOT_FOR_HLG;
    if ((style == 0x0Au || style == 0x0Bu) == vlog) return LUT_FITS;
    return vlog ? LUT_WANTS_VLOG : LUT_NOT_FOR_VLOG;
}

/* 把正在用的表抄进参数。抄到一半，另一个核心可能连换两次 LUT，改写的正是这一份：抄完发现版本变了就重来。
 * 最后才写标志和编号，没抄成时这一帧照原厂的。 */
static bool copy_table(Stage *out, uint32_t which, uint8_t style) {
    for (uint32_t tries = 0; tries < 3u; ++tries) {
        uint32_t n = __atomic_load_n(&g_using, __ATOMIC_ACQUIRE);
        if (!n) return false;
        const Ready *r = &g_ready[n - 1u];
        uint32_t version = __atomic_load_n(&r->version, __ATOMIC_ACQUIRE);
        bool fits = clash(style, r->vlog) == LUT_FITS;
        uint8_t type = r->type[which];
        for (uint32_t i = 0; fits && i < LUT_NODES; ++i) out->node[i] = r->node[which][i];
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        if ((version & 1u) || version != __atomic_load_n(&r->version, __ATOMIC_RELAXED)) continue;
        if (!fits) return false;
        out->type = type;
        out->table = OURS;
        return true;
    }
    return false;
}

static void stage(const uint8_t *settings, Stage *out, uint32_t which) {
    stock_lut_stage(settings, out);
    uint8_t style = settings[STYLE];
    bool taken = out->table > PLAIN || settings[FILTER] != NO_FILTER; /* 有的滤镜不用这一级，但效果也不该叠在一起 */
    if (which == VIEW) __atomic_store_n(&g_view, (uint16_t)(SEEN | (taken ? TAKEN : 0u) | style), __ATOMIC_RELAXED);
    diag.lut_seen[which] = settings[0] | (uint32_t)style << 8 | (uint32_t)settings[FILTER] << 16 | out->table << 24;
    if (!taken && !g_paused && copy_table(out, which, style)) ++diag.lut_used[which];
    else ++diag.lut_passed[which];
}

void lut_photo(const uint8_t *settings, void *out) { stage(settings, out, PHOTO); }
void lut_view(const uint8_t *settings, void *out) { stage(settings, out, VIEW); }

/* 这样的 LUT 现在套不套得上。以真正准备画面时看到的为准；刚打开、还没有准备过，就看相机界面里当前的格调。 */
static uint8_t against(bool vlog) {
    uint32_t view = __atomic_load_n(&g_view, __ATOMIC_RELAXED);
    return view & TAKEN ? LUT_FILTER : clash(view & SEEN ? (uint8_t)view : stock_photo_style, vlog);
}

/* 说的是菜单里的选择，不是画面上正套着的那个：录像中改的，录完才换。 */
uint8_t lut_idle(void) {
    uint8_t choice = keep.settings.v[S_COLOR_LUT];
    if (!keep.settings.v[S_COLOR_ON]) return LUT_SWITCHED_OFF;
    if (!choice) return LUT_NOT_CHOSEN;
    if (keep.plain) return LUT_FITS; /* 按住 DISP 开的机，什么都没有套：标题栏说了，这里不再挑它的毛病 */
    if (lut_missing()) return LUT_GONE;
    return g_paused ? LUT_PAUSED : against(for_vlog(choice));
}

bool lut_always_full(void) { return for_vlog(chosen()); }

/* ---- Fn 键：暂时看原来的颜色 ---- */

/* 录像时不切换，免得录进去。 */
void lut_resume(void) {
    if (!stock_recording) g_paused = 0;
}

/* 有没有我们的 LUT 可切换：正套着，或者按过 Fn、暂时停着。 */
static bool switchable(void) {
    uint32_t n = g_using;
    return n && !against(g_ready[n - 1u].vlog);
}

bool lut_toggle(void) {
    if (!switchable()) return false;
    if (!stock_recording) g_paused ^= 1u;
    return true;
}

/* 原厂只在 V-Log 格调时让“LUT选择”用得了，别的格调按了 Fn 没有反应。我们的 LUT 切换得了，也算用得了；其余照它的回答，所以 V-Log 下
 * 没有套我们的 LUT 时，打开的是它自己的列表。它在同一处还问“LUT查看助手”的 HDMI、SDI 两项，那是它自己的功能，不替它放行。 */
static __attribute__((used)) uint32_t usable(uint32_t kind, uint32_t style, uint32_t item) {
    return stock_is_vlog(kind, style) || (item == FN_LUT_SELECT && switchable());
}

/* 问的是哪一项，原厂放在 r7 里。 */
__attribute__((naked)) void lut_key(void) { __asm__ volatile("mov r2, r7\n\tb.w usable"); }
