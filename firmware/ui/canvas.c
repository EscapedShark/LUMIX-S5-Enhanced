#include "canvas.h"

#include "cache.h"
#include "diag.h"
#include "glyph.h"
#include "stock.h"

_Static_assert(TEXT_HEIGHT == FONT_TALL, "排版按字库的高度来");

/* ---- 记录 ---- */

#define MOST_COMMANDS 256u
#define MOST_GLYPHS 1024u
#define GLYPH_END 0xFFFFu

typedef struct {
    int16_t x, y, w, h;
    uint16_t ink, glyphs;       /* glyphs：文字在字形表里的位置；矩形为 GLYPH_END */
    uint16_t back, solid;       /* 文字下面是一整块纯色时，它的颜色 */
} Command;
typedef struct {
    Command command[MOST_COMMANDS];
    uint16_t glyph[MOST_GLYPHS];
    uint32_t commands, glyphs;
} List;

static List g_list[2];          /* 这一帧和上一帧 */
static uint32_t g_now;
#define NOW (&g_list[g_now])
#define BEFORE (&g_list[g_now ^ 1u])

static struct {
    int32_t w, h;               /* 这一帧的大小 */
    int32_t half;               /* 1：放到表面上时纵向压一半；平常是 0 */
    uint32_t image;             /* 常驻图，0 为没有 */
    int32_t image_w, image_h;
    bool drawn;                 /* 图里是上一帧的完整内容 */
    uint8_t failures, wait;     /* 连续被拒绝的次数；还要等几帧再试 */
} s;

const char *text_next(const char *utf8, uint32_t *code) {
    const uint8_t *p = (const uint8_t *)utf8;
    uint32_t c = *p++;
    if (c >= 0xE0u && p[0] && p[1]) {
        c = (c & 0x0Fu) << 12 | (p[0] & 0x3Fu) << 6 | (p[1] & 0x3Fu);
        p += 2;
    } else if (c >= 0xC0u && p[0]) {
        c = (c & 0x1Fu) << 6 | (p[0] & 0x3Fu);
        p += 1;
    }
    *code = c;
    return (const char *)p;
}

/* 字形编号。开头 95 个是 ASCII，其余二分查找；没有的字显示为问号。 */
static uint16_t find_glyph(uint32_t code) {
    if (code - 0x20u < 95u) return (uint16_t)(code - 0x20u);
    uint32_t low = 95u, high = FONT_COUNT;
    while (low < high) {
        uint32_t mid = (low + high) / 2u;
        if (k_font_codes[mid] < code) low = mid + 1u;
        else high = mid;
    }
    return low < FONT_COUNT && k_font_codes[low] == code ? (uint16_t)low : '?' - 0x20u;
}

int32_t text_width(const char *utf8) {
    int32_t w = 0;
    while (*utf8) {
        uint32_t code;
        utf8 = text_next(utf8, &code);
        w += k_font_width[find_glyph(code)];
    }
    return w;
}

void canvas_begin(int32_t w, int32_t h) {
    g_now ^= 1u;
    NOW->commands = NOW->glyphs = 0;
    s.w = w;
    s.h = h;
}

static void record(int32_t x, int32_t y, int32_t w, int32_t h, uint16_t ink, uint32_t glyphs) {
    List *l = NOW;
    if (w <= 0 || h <= 0 || l->commands == MOST_COMMANDS) return;
    Command c = { (int16_t)x, (int16_t)y, (int16_t)w, (int16_t)h, ink, (uint16_t)glyphs, INK_BACK, 1u };
    for (uint32_t i = l->commands; glyphs != GLYPH_END && i--;) {
        const Command *a = &l->command[i];
        if (a->x + a->w <= x || a->x >= x + w || a->y + a->h <= y || a->y >= y + h) continue;
        c.solid = a->glyphs == GLYPH_END && a->x <= x && a->y <= y && a->x + a->w >= x + w && a->y + a->h >= y + h;
        c.back = a->ink;
        break;
    }
    l->command[l->commands++] = c;
}

void canvas_rect(int32_t x, int32_t y, int32_t w, int32_t h, uint16_t ink) { record(x, y, w, h, ink, GLYPH_END); }

void canvas_text(int32_t x, int32_t y, const char *utf8, uint16_t ink) {
    List *l = NOW;
    uint32_t start = l->glyphs;
    int32_t w = 0;
    while (*utf8 && l->glyphs + 1u < MOST_GLYPHS) {
        uint32_t code;
        utf8 = text_next(utf8, &code);
        uint16_t glyph = find_glyph(code);
        l->glyph[l->glyphs++] = glyph;
        w += k_font_width[glyph];
    }
    l->glyph[l->glyphs] = GLYPH_END;
    if (l->glyphs + 1u < MOST_GLYPHS) l->glyphs++;
    record(x, y, w, TEXT_HEIGHT, ink, start);
}

/* ---- 哪里变了 ---- */

typedef struct {
    int32_t l, t, r, b;
} Box;
#define MOST_DAMAGE 32u
static Box g_damage[MOST_DAMAGE];
static uint32_t g_damages;

static int32_t area(Box b) { return (b.r - b.l) * (b.b - b.t); }

static bool add_damage(const Command *c) {
    /* 左右按偶数像素取整：一次写两个像素。压一半时上下也取偶数行：要平均的两行总在同一块里，局部重画才和整屏重画一样。 */
    Box b = { max32(0, c->x) & ~1, max32(0, c->y) & ~s.half, min32(s.w, (c->x + c->w + 1) & ~1), min32(s.h, (c->y + c->h + s.half) & ~s.half) };
    if (b.l >= b.r || b.t >= b.b) return true;
    for (uint32_t i = 0; i < g_damages;) {
        Box a = g_damage[i], u = { min32(a.l, b.l), min32(a.t, b.t), max32(a.r, b.r), max32(a.b, b.b) };
        if (area(u) > area(a) + area(b) + 256) {
            ++i;
            continue;
        }
        b = u; /* 合并不比分开画更贵 */
        g_damage[i] = g_damage[--g_damages];
        i = 0;
    }
    if (g_damages == MOST_DAMAGE) return false;
    g_damage[g_damages++] = b;
    return true;
}

static bool same(const Command *a, const Command *b) {
    if (a->x != b->x || a->y != b->y || a->w != b->w || a->h != b->h || a->ink != b->ink) return false;
    if (a->glyphs == GLYPH_END || b->glyphs == GLYPH_END) return a->glyphs == b->glyphs;
    const uint16_t *p = NOW->glyph + a->glyphs, *q = BEFORE->glyph + b->glyphs;
    while (*p == *q && *p != GLYPH_END) ++p, ++q;
    return *p == *q;
}

#define STRIP_ROWS 16           /* 要是偶数，见 add_damage() */
#define STRIP_PIXELS (1024 * STRIP_ROWS)

/* 这么宽的一块，一次画几行。 */
static int32_t strip_rows(int32_t w) { return STRIP_PIXELS / w & ~s.half; }

/* 按顺序比较两帧的记录，多出、消失或改变的都算损坏区域。漏配只会多画，不会画错。
 * 返回 false：局部重画不比整帧便宜。 */
static bool find_damage(void) {
    const Command *a = NOW->command, *a_end = a + NOW->commands, *b = BEFORE->command, *b_end = b + BEFORE->commands;
    g_damages = 0;
    while (a < a_end && b < b_end) {
        if (same(a, b)) {
            ++a, ++b;
            continue;
        }
        /* 中间插入或去掉了几条时重新对齐。 */
        uint32_t k = 1;
        bool more = false, less = false;
        for (; k <= 4u; ++k) {
            more = a + k < a_end && same(a + k, b);
            less = !more && b + k < b_end && same(a, b + k);
            if (more || less) break;
        }
        if (!more && !less) {
            if (!add_damage(a++) || !add_damage(b++)) return false;
        } else {
            while (k--)
                if (!add_damage(more ? a++ : b++)) return false;
        }
    }
    while (a < a_end)
        if (!add_damage(a++)) return false;
    while (b < b_end)
        if (!add_damage(b++)) return false;
    int32_t uploads = 0, pixels = 0;
    for (uint32_t i = 0; i < g_damages; ++i) {
        int32_t rows = strip_rows(g_damage[i].r - g_damage[i].l), h = g_damage[i].b - g_damage[i].t;
        uploads += (h + rows - 1) / rows;
        pixels += area(g_damage[i]);
    }
    return uploads <= (s.h + STRIP_ROWS - 1) / STRIP_ROWS && pixels < s.w * s.h;
}

/* ---- 光栅化：把一块区域画进条带缓冲 ---- */

static uint16_t g_strip[STRIP_PIXELS] ALIGNED(64); /* 自下而上，OpenVG 的行序 */

typedef uint32_t __attribute__((may_alias)) pair;
static NOINLINE void fill(uint16_t *to, int32_t n, uint32_t ink) {
    if (n > 0 && ((uintptr_t)to & 2u)) *to++ = (uint16_t)ink, --n;
    uint32_t two = ink | ink << 16;
    pair *p = (pair *)(void *)to;
    for (; n >= 64; n -= 64, p += 32) {
#pragma clang loop unroll(full)
        for (int k = 0; k < 32; ++k) p[k] = two;
    }
    for (; n >= 2; n -= 2) *p++ = two;
    if (n > 0) *(uint16_t *)(void *)p = (uint16_t)ink;
}

/* 2 位灰度混合。掩码把绿色挪到高半字，三个通道一次算完。 */
#define SPREAD 0x07E0F81Fu
static uint16_t blend(uint32_t back, uint32_t ink, uint32_t level) {
    if (level == 0u) return (uint16_t)back;
    if (level == 3u) return (uint16_t)ink;
    uint32_t b = (back | back << 16) & SPREAD, f = (ink | ink << 16) & SPREAD;
    uint32_t v = level == 2u ? f * 5u + b * 3u : f * 3u + b * 5u;
    v = (v + 0x00802004u) >> 3 & SPREAD;
    return (uint16_t)(v | v >> 16);
}

/* 半个字节是相邻两个像素。底色单一时，它们混合后的颜色事先算好，一次写两个。 */
typedef struct {
    uint32_t key, two[16];
} Tint;
static Tint g_tint[16];
static uint32_t g_tint_next;

static const Tint *tint_for(uint32_t back, uint32_t ink) {
    uint32_t key = ink << 16 | back;
    for (uint32_t i = 0; i < COUNT(g_tint); ++i)
        if (g_tint[i].key == key) return &g_tint[i];
    Tint *t = &g_tint[g_tint_next++ % COUNT(g_tint)];
    for (uint32_t i = 0; i < 16u; ++i) t->two[i] = blend(back, ink, i >> 2) | (uint32_t)blend(back, ink, i & 3u) << 16;
    t->key = key;
    return t;
}

/* 一个字形落在 [top, top+rows) 行内的部分。x 可以越过左右边界。 */
static void draw_glyph(int32_t w, int32_t top, int32_t rows, int32_t x, int32_t y, uint32_t glyph, uint16_t ink, const Tint *tint) {
    enum { bytes = FONT_WIDE / 4 };
    const Glyph *bits = glyph_bits(glyph);
    int32_t from = max32(0, top - y), to = min32(TEXT_HEIGHT, top + rows - y);
    bool inside = x >= 0 && x + FONT_WIDE <= w;
    for (int32_t r = from; r < to; ++r) {
        uint16_t *line = g_strip + (rows - 1 - (y + r - top)) * w;
        const uint8_t *src = (*bits)[r];
        for (int32_t b = 0; b < bytes; ++b) {
            uint32_t v = src[b];
            if (!v) continue;
            int32_t at = x + b * 4;
            if (inside && tint) {
                uint32_t left = tint->two[v >> 4], right = tint->two[v & 15u];
                pair *p = (pair *)(void *)(line + at);
                if (((uintptr_t)p & 2u) == 0u) {
                    p[0] = left;
                    p[1] = right;
                } else {
                    line[at] = (uint16_t)left, line[at + 1] = (uint16_t)(left >> 16);
                    line[at + 2] = (uint16_t)right, line[at + 3] = (uint16_t)(right >> 16);
                }
                continue;
            }
            for (int32_t k = 0; k < 4; ++k) {
                uint32_t level = v >> (6 - 2 * k) & 3u;
                if (level && at + k >= 0 && at + k < w) line[at + k] = blend(line[at + k], ink, level);
            }
        }
    }
}

static void raster(int32_t x, int32_t y, int32_t w, int32_t h) {
    /* 从最后一块完全盖住这个区域的矩形开始画。 */
    uint32_t start = 0;
    uint16_t back = INK_BACK;
    for (uint32_t i = NOW->commands; i--;) {
        const Command *c = &NOW->command[i];
        if (c->glyphs == GLYPH_END && c->x <= x && c->y <= y && c->x + c->w >= x + w && c->y + c->h >= y + h) {
            start = i + 1u;
            back = c->ink;
            break;
        }
    }
    fill(g_strip, w * h, back);
    for (uint32_t i = start; i < NOW->commands; ++i) {
        const Command *c = &NOW->command[i];
        if (c->x + c->w <= x || c->x >= x + w || c->y + c->h <= y || c->y >= y + h) continue;
        if (c->glyphs == GLYPH_END) {
            int32_t l = max32(c->x, x) - x, r = min32(c->x + c->w, x + w) - x;
            for (int32_t v = max32(c->y, y); v < min32(c->y + c->h, y + h); ++v) fill(g_strip + (h - 1 - (v - y)) * w + l, r - l, c->ink);
            continue;
        }
        int32_t at = c->x - x;
        const Tint *tint = c->solid ? tint_for(c->back, c->ink) : 0;
        for (const uint16_t *g = NOW->glyph + c->glyphs; *g != GLYPH_END && at < w; ++g) {
            if (at + FONT_WIDE > 0) draw_glyph(w, y, h, at, c->y, *g, c->ink, tint);
            at += k_font_width[*g];
        }
    }
}

/* 条带里每两行平均成一行，就地收紧，返回剩下几行。条带自下而上，从头数的两行就是画面上挨着的两行。
 * 一次算两个像素：相同的位，加上不同的位的一半；掩码去掉每个通道的最低位，免得移进旁边的通道。 */
static NOINLINE int32_t squeeze(int32_t w, int32_t h) {
    pair *to = (pair *)(void *)g_strip;
    const pair *a = to;
    for (int32_t y = 0; y < h; y += 2) {
        const pair *b = a + w / 2;
        for (int32_t n = w / 2; n; --n) {
            uint32_t p = *a++, q = *b++;
            *to++ = (p & q) + (((p ^ q) & 0xF7DEF7DEu) >> 1);
        }
        a = b;
    }
    return h / 2;
}

/* ---- 交给原厂图形驱动 ---- */

enum { VG_RGB565 = 3, VG_NO_SMOOTHING = 1, VG_CLEAR_COLOR = 0x1121, VG_OUT_OF_MEMORY = 0x1002, VG_NO_CONTEXT = 0x1007 };

/* 驱动画不了的时候调用照常返回，只能从这里知道。一张图第一次被贴出去时才申请第二份存储，
 * 所以创建成功不代表能显示。没有绘图环境时永远返回 VG_NO_CONTEXT，那不算拒绝。 */
static uint32_t vg_error(void) {
    uint32_t e = stock_vg_get_error();
    return e == VG_NO_CONTEXT ? 0u : e;
}

/* 图形内存是和原厂界面共用的（全部图加起来约 5.5 MiB，整张菜单要两份 1.26 MB）。逛过原厂菜单、回放过
 * 照片之后，它会被原厂缓存的图占满。原厂自己遇到这个错误时（0x072A3308 等处）先放掉几张缓存的图再试，
 * 直到没有可放的；这里照做。返回是否值得再试。 */
static bool make_room(uint32_t error) {
    if (error != VG_OUT_OF_MEMORY) return false;
    int freed = stock_gui_free_images(1u, 0u);
    if (freed <= 0) return false;
    diag.images_freed[0] += (uint32_t)freed;
    return true;
}

/* 被拒绝后等 1、3、7……63 帧再试：短暂不足能马上恢复，长期不足也不会每帧白费。 */
static void image_refused(void) {
    if (s.failures < 6u) s.failures++;
    s.wait = (uint8_t)((1u << s.failures) - 1u);
}

static void drop_image(void) {
    if (s.image) stock_vg_destroy_image(s.image);
    s.image = 0;
    s.drawn = false;
}

static bool succeeded(uint32_t error) {
    if (error) diag.vg_error[0] = error;
    return !error;
}

/* 把条带上传到常驻图。原厂上传图块时同样会遇到内存不足，也是放掉缓存再传一次（0x072A3488）。
 * 必须每次都看结果：漏掉一块，图里那里就是旧画面，贴出去也不会再报错。 */
static bool upload(int32_t x, int32_t y, int32_t w, int32_t h) {
    uint32_t e;
    do {
        stock_vg_image_sub_data(s.image, g_strip, w * 2, VG_RGB565, x, y, w, h);
        e = vg_error();
    } while (make_room(e));
    return succeeded(e);
}

/* 这一帧放到表面上有多高。 */
static int32_t tall(void) { return s.h >> s.half; }

/* 把整图贴到表面。 */
static bool blit(int32_t base) {
    uint32_t e;
    do {
        stock_vg_set_pixels(0, base, s.image, 0, 0, s.w, tall());
        e = vg_error();
    } while (make_room(e));
    return succeeded(e);
}

/* 条带直接画到表面。驱动为每次调用建一张临时图，直到排队的绘制执行完才释放；
 * 整屏重画可能中途用光：先执行完队列，还不够就请原厂放掉缓存的图。 */
static bool write_strip(int32_t x, int32_t y, int32_t w, int32_t h) {
    for (bool finished = false;; finished = true) {
        stock_vg_write_pixels(g_strip, w * 2, VG_RGB565, x, y, w, h);
        uint32_t e = vg_error();
        if (succeeded(e)) return true;
        if (finished && !make_room(e)) return false;
        COUNT_UP(strip_retries);
        stock_vg_finish();
        (void)vg_error();
    }
}

/* 画一块区域：to_image 时画进常驻图，否则直接画到表面，base 是菜单底边在表面上的高度。 */
static bool paint(Box b, int32_t rows, bool to_image, int32_t base) {
    int32_t w = b.r - b.l;
    for (int32_t y = b.t; y < b.b; y += rows) {
        int32_t h = min32(rows, b.b - y);
        raster(b.l, y, w, h);
        int32_t vg_y = (s.h - y - h) >> s.half, kept = s.half ? squeeze(w, h) : h;
        cache_flush(g_strip, (uint32_t)(w * kept) * 2u);
        if (!(to_image ? upload(b.l, vg_y, w, kept) : write_strip(b.l, base + vg_y, w, kept))) return false;
    }
    return true;
}

/* 表面可能比菜单画面大（后屏只显示左上角 960x640，压一半时只用上半），多出来的部分涂成背景色。 */
static void fill_rest(int32_t surface_w, int32_t surface_h) {
    int32_t h = tall();
    if (s.w >= surface_w && h >= surface_h) return;
    static const uint32_t back[4] = { 0x3D008081, 0x3D40C0C1, 0x3D008081, 0x3F800000 }; /* INK_BACK 经 RGB565 之后的 8、12、8 */
    stock_vg_setfv(VG_CLEAR_COLOR, 4, back);
    if (h < surface_h) stock_vg_clear(0, 0, surface_w, surface_h - h);
    if (s.w < surface_w) stock_vg_clear(s.w, surface_h - h, surface_w - s.w, h);
    /* 放回初始的全透明：原厂在 0x07292822 处不设颜色就清屏，留着我们的底色会盖住它的画面。 */
    static const uint32_t none[4] = { 0u, 0u, 0u, 0u };
    stock_vg_setfv(VG_CLEAR_COLOR, 4, none);
}

bool canvas_show(int32_t surface_w, int32_t surface_h, bool half) {
    s.half = half;
    int32_t h = tall(), base = surface_h - h;
    fill_rest(surface_w, surface_h);
    if (s.image && (s.image_w != s.w || s.image_h != h)) drop_image();
    (void)vg_error(); /* 之前没人读的错误与这一帧无关 */
    if (!s.image) {
        if (s.wait) {
            s.wait--;
        } else {
            do s.image = stock_vg_create_image(VG_RGB565, s.w, h, VG_NO_SMOOTHING);
            while (!s.image && make_room(vg_error()));
            s.image_w = s.w;
            s.image_h = h;
            s.drawn = false;
            if (!s.image) {
                image_refused();
                (void)vg_error();
            }
        }
    }
    Box whole = { 0, 0, s.w, s.h };
    if (s.image) {
        bool ok = true;
        if (s.drawn && find_damage()) {
            for (uint32_t i = 0; ok && i < g_damages; ++i) ok = paint(g_damage[i], strip_rows(g_damage[i].r - g_damage[i].l), true, 0);
        } else {
            ok = paint(whole, STRIP_ROWS, true, 0);
        }
        if (ok && blit(base)) {
            s.drawn = true;
            s.failures = 0;
            return true;
        }
        /* 没画出来，下一帧也不会更好：图还给原厂界面，这一帧改为分条。 */
        COUNT_UP(image_lost);
        drop_image();
        image_refused();
    }
    return paint(whole, STRIP_ROWS, false, base);
}

bool canvas_repeat(int32_t surface_w, int32_t surface_h) {
    if (!s.image || !s.drawn || s.image_w != s.w || s.image_h != tall()) return false;
    fill_rest(surface_w, surface_h);
    (void)vg_error();
    if (blit(surface_h - tall())) return true;
    s.drawn = false;
    return false;
}

void canvas_release(void) {
    drop_image();
    s.failures = s.wait = 0;
}

void canvas_restarted(void) {
    s.image = 0; /* 不能销毁：这个编号在新的图形环境里可能属于原厂界面 */
    s.drawn = false;
    s.failures = s.wait = 0;
}
