#include "features.h"

#include "cache.h"
#include "diag.h"
#include "lut.h"
#include "patch.h"
#include "settings.h"
#include "video.h"
#include "view.h"

enum { EVERY = 0xFF };
static uint64_t g_want, g_held; /* 上次对账想要的组；其中想改、但当时不能动的 */
static Settings g_applied;  /* 已经生效的设置 */

uint8_t feature_value(uint8_t setting) { return g_applied.v[setting]; }

/* 某个设置（或全部设置）按当前取值需要哪些改动组。按住 DISP 开的机，一组都不要。 */
static uint64_t wanted(uint8_t setting) {
    uint64_t want = 0;
    if (keep.plain) return 0;
    for (const Want *w = k_wants; w < k_wants + k_want_count; ++w)
        if ((setting == EVERY || w->setting == setting) && (w->values >> min32(keep.settings.v[w->setting], 31) & 1u)) want |= 1ull << w->group;
    return want;
}

void features_apply(void) {
    /* 录像中不动任何表和代码，编码器正在用。 */
    keep.apply_later = stock_recording != 0u;
    if (keep.apply_later) return;
    uint32_t started = clock_ms();
    uint64_t want = g_want = wanted(EVERY);
    video_prepare(want);
    lut_prepare();
    uint32_t state = interrupts_off(); /* 看一眼是不是正在切换取景，马上改完，中间不能被打断 */
    uint64_t hold = view_hold(), changed = patch_sync(want, ~VIEW_GROUPS | hold);
    interrupts_restore(state);
    hold |= video_hold(want);
    changed |= patch_sync(want, VIEW_GROUPS | hold);
    g_held = (want ^ patch_on()) & hold;
    g_applied = keep.plain ? (Settings){ { 0 } } : keep.settings; /* 最后才换：钩子装齐了，才轮到它们看新的取值 */
    video_changed(changed);
    view_changed(changed);
    COUNT_UP(applies);
    diag_time(diag.apply_max_ms, started);
}

bool features_due(void) {
    if ((!keep.apply_later && !g_held) || stock_recording) return false;
    return keep.apply_later || (g_held & ~(view_hold() | video_hold(g_want)));
}

void features_settle(void) {
    if (keep.apply_later) return;
    video_refresh();
    view_refresh();
}

/* 语言和颜色是画菜单时现看的，马上就变；开关关着时，选哪个 LUT 都一样；改了又改回来的也不用等。按住 DISP 开的机，录完也不生效。 */
bool features_waiting(void) {
    const uint8_t *now = keep.settings.v, *was = g_applied.v;
    for (uint32_t i = 0; keep.apply_later && !keep.plain && i < SETTING_COUNT; ++i) {
        bool aside = i == S_UI_LANGUAGE || i == S_UI_THEME || (!now[S_COLOR_ON] && (i == S_COLOR_LUT || i == S_COLOR_STRENGTH));
        if (now[i] != was[i] && !aside) return true;
    }
    return false;
}

static uint32_t bits(uint64_t x) {
    uint32_t n = 0;
    for (; x; x &= x - 1u) ++n;
    return n;
}

bool feature_missing(uint8_t setting) {
    return !features_waiting() && ((wanted(setting) & patch_refused()) || (setting == S_COLOR_LUT && lut_missing()));
}
uint32_t features_missing(void) { return features_waiting() ? 0u : bits(patch_refused()) + lut_missing(); }
uint32_t features_active(void) { return bits(patch_on()); }
