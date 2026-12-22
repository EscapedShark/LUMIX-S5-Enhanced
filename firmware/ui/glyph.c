#include "glyph.h"

static Glyph g_glyphs[FONT_COUNT];
static uint8_t g_have[FONT_COUNT];

typedef struct {
    const uint8_t *from;
    uint32_t range, code;
} Reader;

/* 算术解码：答案是不是“是”。odds 是它有多大可能，满分 256。 */
static inline bool ask(Reader *r, uint32_t odds) {
    uint32_t part = (r->range >> 8) * odds;
    bool yes = r->code < part;
    if (yes) {
        r->range = part;
    } else {
        r->range -= part;
        r->code -= part;
    }
    for (; r->range < 1u << 24; r->range <<= 8) r->code = r->code << 8 | *r->from++;
    return yes;
}

/* 编码见 tools/font.py。 */
static void unpack(Glyph *to, uint32_t glyph) {
    enum { ACROSS = FONT_WIDE / 4 };
    static const uint8_t nothing[ACROSS];
    Reader r = { k_font_data + k_font_at[glyph], 0xFFFFFFFFu, 0 };
    for (uint32_t i = 0; i < 4u; ++i) r.code = r.code << 8 | *r.from++;
    const uint8_t *above = nothing;
    for (uint32_t y = 0; y < FONT_TALL; ++y) {
        uint8_t *row = (*to)[y];
        uint32_t left = 0;
        for (uint32_t x = 0; x * 4u < k_font_width[glyph]; ++x) {
            /* 上一行正对着的 4 个像素，连同两边各一个 */
            uint32_t near = (x ? above[x - 1u] & 3u : 0u) << 10 | (uint32_t)above[x] << 2 | (x + 1u < ACROSS ? above[x + 1u] >> 6 : 0u), four = 0;
            if ((near | left) || !ask(&r, FONT_BLANK)) {
                for (int32_t shift = 6; shift >= 0; shift -= 2) {
                    const uint8_t *odds = k_font_odds[left << 6 | (near >> shift & 63u)];
                    for (left = 0; left < 3u && !ask(&r, odds[left]); ++left) {}
                    four = four << 2 | left;
                }
            }
            row[x] = (uint8_t)four;
        }
        above = row;
    }
}

NOINLINE const Glyph *glyph_bits(uint32_t glyph) {
    if (!g_have[glyph]) {
        unpack(&g_glyphs[glyph], glyph);
        __atomic_store_n(&g_have[glyph], 1u, __ATOMIC_RELEASE); /* 解到一半关机，下次重新解 */
    }
    return &g_glyphs[glyph];
}
