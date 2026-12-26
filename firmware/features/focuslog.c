#include "focuslog.h"

#include "cache.h"
#include "catalog.h"
#include "diag.h"
#include "features.h"
#include "focus.h"
#include "stock.h"

/* 每帧 30 字节，留着最后 3840 帧，放不下就盖掉最旧的；另外每段录像一份说明。诊断区只有一页，放说明和总数，逐帧的在变量里。
 *
 * 先写好内容，再加总数：关机停在哪一步，算进总数的都是完整的。正在写的那一格，盖掉的是最旧的，所以每样都多留一格，读的时候最旧的
 * 一格不算。写完就清出缓存，关机时留在缓存里的靠不住。
 *
 * 在哪里读：认人、对焦在原厂同一个函数里先后做完，才轮到 focus_log，这些数到下一帧之前不会变。对焦状态、区域、估距在对焦的
 * 过程中会变，追焦看的是变以前的，所以由 focus_frame 当时就记下；清晰度是中断里写的，两边用同一次读到的。镜头、光圈、文件号
 * 由别的任务写，都是一条指令读完的一个数；文件号有三个数，连着两帧都一样才算。
 *
 * 没有在连续对焦时也记，这时可能没有装镜头：只读固定地址上的变量，不调用问镜头的原厂函数。焦深、行程用最后一次连续对焦时读到的。
 *
 * 只有对焦任务会来，不需要锁。 */
enum { KEPT = 3841, CLIPS = 17, STATES = 9, CHANGES = 193 };    /* 各有几格，留得住的少一个 */
enum { STEPPING = 1, WOBBLING = 2 };    /* 对焦状态，见 af_state：不微动的镜头一步一步地走；微动 */
enum { FOCAL, DEPTH = 3, LENS = 5, GAP = LENS };        /* focus_change 记的是 focus_lens 的第几项；GAP 是离上一帧多少毫秒，dt 放不下的时候 */
enum { OFTEN = 8 };                     /* 一段里，同一项变过这么多次，就是它自己在来回跳 */
enum { SETTLED = 1000 };                /* 毫秒：录了这么久，设置都换好了 */
enum { AWAY = 3000 };                   /* 毫秒：这么久没有来过，是中间关掉了对焦记录。上一段什么时候停的不知道，再录就是新的一段 */
enum { BODY = 0x38, STATE = 0x58, HEAD = 5 };    /* stock_subject 里，和 stock_people 的一个人里 */
enum { BEFORE, FIRST, LAST };           /* 文件号：开始时的，头一次变成的，最后的 */

typedef struct {
#define U(name, bits, note) uint32_t name : bits;
#define S(name, bits, note) int32_t name : bits;
#include "focuslog.def"
} Frame;
_Static_assert(sizeof(Frame) == 32, "每帧 240 位");

typedef struct {
#define C(type, name, count, note) type name[count];
#include "focuslog.def"
} Clip;
_Static_assert(sizeof(Clip) * CLIPS == sizeof(diag.focus_clip) && 2u * CHANGES == COUNT(diag.focus_change) && LENS == COUNT(diag.focus_lens), "诊断清单里留的地方");

static uint32_t g_frames[KEPT][7];      /* 一帧的前 28 字节 */
static uint16_t g_places[KEPT];         /* 和最后 2 字节：连在一起的话，隔一帧就不对齐了 */
static uint32_t g_states[STATES][FOCUS_STATE / 4];      /* 最近几段，录下第一帧以后追焦的状态：从那里接着喂，电脑上能把判断原样重算一遍 */
static struct { uint32_t when; Frame f; } g_this;        /* 这一帧。对焦过程里来过的钩子先填一部分 */
static struct {
    uint32_t when, boot;                /* 上一次记的时刻，那是第几次开机 */
    bool rolling, settled;
    uint8_t changed[LENS];              /* 这一段里，focus_lens 的每一项变过几次，数到 OFTEN 为止 */
    uint32_t lens[LENS], network, slot, name;   /* 上一帧的 */
} g_before;

static int32_t clamp(int32_t v, int32_t low, int32_t high) { return min32(max32(v, low), high); }

/* 16 位的数记成 10 位：最多差百分之一点六。 */
static uint32_t rough(uint32_t v) {
    uint32_t e = v > 63u ? 26u - (uint32_t)__builtin_clz(v) : 0u;
    return e << 6 | v >> e;
}

static Clip *clip(uint32_t n) { return (Clip *)(void *)diag.focus_clip + n % CLIPS; }

/* 前面的都写完、离开了缓存，才轮到总数。 */
static void publish(uint32_t *total, uint32_t value) {
    __atomic_store_n(total, value, __ATOMIC_RELEASE);
    cache_flush(total, sizeof(*total));
}

static void look(uint32_t now, const uint16_t sharp[2], bool ran) {
    Frame *f = &g_this.f;
    uint32_t zone = stock_af_zone, area = stock_af_area, state = stock_af_state;
    const volatile uint16_t *there = stock_af_zone_sharp[min32((int32_t)zone, (int32_t)COUNT(stock_af_zone_sharp) - 1)];
    bool guesses = ran && (state == STEPPING || state == WOBBLING);     /* 一步一步走的时候也估，答案写在同一个地方。追焦只听微动时的 */
    int32_t goal, off = focus_estimate(guesses ? WOBBLING : 0u, &goal);
    g_this.when = now;
    f->ran = ran;
    f->state = state;
    f->ours = ran && stock_af_continuous() == 1u;
    f->zone = (uint32_t)min32((int32_t)zone, 127);
    f->area = (area & 15u) | area >> 13 << 4;
    f->lens = (uint32_t)clamp(stock_lens_at, 0, UINT16_MAX);
    f->off = (uint32_t)min32(off, INT16_MAX);
    f->goal = off ? (uint32_t)clamp(goal, 0, UINT16_MAX) : 0u;
    f->sharp = sharp[0];
    f->fine = sharp[1];
    f->there_sharp = rough(there[0]);
    f->there_fine = rough(there[2]);
    if (!ran) return;
    f->wobble = (uint32_t)min32(stock_af_step, 15);     /* 这一帧微动的话，下面这三格另有用处，见 focuslog_wobble */
    f->near = stock_af_fresh == 1u;
    f->narrow = stock_af_usable == 1u;
}

/* 这一帧没有微动：看它走了一步没有，走了多少。 */
static void steps(void) {
    Frame *f = &g_this.f;
    f->half = clamp(stock_af_pace, -1023, 1023);
    f->wobble |= (uint32_t)min32(stock_af_command[1], 15) << 4 | (uint32_t)(stock_af_command[0] != 0u) << 8;
}

void focuslog_look(uint32_t now, const uint16_t sharp[2]) {
    if (feature_value(S_FOCUS_LOG)) look(now, sharp, true);
}

void focuslog_lock(bool freed) {
    g_this.f.asked = true;
    g_this.f.freed = freed;
}

void focuslog_wobble(int32_t half, int32_t added) {
    Frame *f = &g_this.f;
    f->wobbled = true;
    f->half = clamp(half, -1023, 1023);
    f->added = clamp(added, -2047, 2047);
    f->wobble = (uint32_t)min32(stock_af_wobble, 511);
    f->near = stock_wobble_near != 0u;
    f->narrow = stock_wobble_width != stock_af_wobble;
}

/* 主角：认没认出脸，框是脸还是头，头和身体有多大。n 是总共的第几帧。 */
static void subject(uint32_t n) {
    Frame *f = &g_this.f;
    const volatile uint16_t *body = (const volatile uint16_t *)(const volatile void *)(stock_subject + BODY);
    uint32_t person = stock_person, head = person < COUNT(stock_people) ? stock_people[person][HEAD] : 255u;
    f->box = (uint32_t)min32(stock_face_box[2], 511);
    f->seen = stock_face_seen != 0u;
    f->kind = stock_subject_kind;
    f->subject = *(const volatile uint32_t *)(const volatile void *)(stock_subject + STATE);
    f->face = stock_subject_face != 255u;
    f->person = (uint32_t)min32((int32_t)person, 7);
    f->body_w = (uint32_t)min32(body[2], 511);
    f->body_h = (uint32_t)min32(body[3], 255);
    uint32_t x = n % 3u ? body[0] : stock_face_box[0], y = n % 3u ? body[1] : stock_face_box[1];
    uint32_t left = 0, right = 0, top = 0, bottom = 0;
    if (head < COUNT(stock_head_boxes)) left = stock_head_boxes[head][0], right = stock_head_boxes[head][1], top = stock_head_boxes[head][2], bottom = stock_head_boxes[head][3];
    int32_t across = (int32_t)(right - left), down = (int32_t)(bottom - top);
    bool lying = focus_upright();           /* 相机竖着拿，头是横在画面里的 */
    f->head_w = (uint32_t)clamp(lying ? down : across, 0, 511);
    f->head_h = (uint32_t)clamp(lying ? across : down, 0, 255);
    if (n % 3u == 2u) x = (left + right) / 2u, y = (top + bottom) / 2u;
    f->x = (uint32_t)min32((int32_t)x, 511);
    f->y = (uint32_t)min32((int32_t)y / 2, 127);
    uint32_t network = stock_network_count;
    f->network = network != g_before.network;
    g_before.network = network;
    f->zooming = stock_af_zooming == 1u;
}

/* 用的什么规格、什么镜头。 */
static void describe(Clip *c) {
    const volatile uint8_t *set = stock_imaging;
    c->speed[0] = set[0x1DA], c->sensitivity[0] = set[0x1DB];
    c->rate[0] = set[0x187], c->size[0] = set[0x18A], c->region[0] = set[0xB3], c->dial[0] = set[0xA6];
    c->areas[0] = set[0x4C], c->mode[0] = set[0x67];
    c->unit[0] = stock_lens_unit, c->lens_kind[0] = stock_lens_kind, c->protocol[0] = (uint16_t)stock_lens_protocol;
    c->exposure[0] = stock_af_exposure;
    c->quality[0] = stock_quality;
    c->estimates[0] = stock_lens_estimates;
    c->aperture[0] = c->aperture[2] = c->aperture[3] = stock_aperture, c->aperture[1] = stock_af_aperture;
    c->widest[0] = stock_aperture_open, c->widest[1] = stock_aperture_marked;
    c->focal[0] = stock_focal, c->focal[1] = stock_focal_again, c->focal[2] = stock_af_focal;
    c->focal_times[0] = stock_af_focal_times;
}

static uint8_t slot_now(void) { return (uint8_t)min32((int32_t)stock_movie_slot, 255); }

static void start(void) {
    uint32_t n = diag.focus_clips[0], follows = feature_value(S_FOCUS_FACE);
    Clip *c = clip(n);
    *c = (Clip){ .first = { diag.focus_frames[0] }, .start = { g_this.when }, .boot = { (uint8_t)boot_number() }, .follows = { (uint8_t)follows } };
    describe(c);
    g_before.settled = false;
    for (uint32_t i = 0; i < LENS; ++i) {
        c->lens[i] = g_before.lens[i] = diag.focus_lens[i];
        g_before.changed[i] = 0u;
    }
    g_before.slot = c->slot[BEFORE] = c->slot[LAST] = slot_now();
    c->name[BEFORE] = c->name[LAST] = g_before.name = (uint32_t)stock_movie_folder << 16 | stock_movie_number;
    const uint32_t *state = focus_state();
    uint32_t *to = g_states[n % STATES];
    for (uint32_t i = 0; i < COUNT(g_states[0]); ++i) to[i] = follows ? state[i] : 0u;
    cache_flush(to, sizeof(g_states[0]));
    cache_flush(c, sizeof(*c));
    publish(diag.focus_clips, n + 1u);
}

/* 录像中，说明里会变的几样。 */
static void keep_up(Clip *c) {
    uint32_t aperture = stock_aperture, slot = slot_now(), name = (uint32_t)stock_movie_folder << 16 | stock_movie_number;
    bool settled = !g_before.settled && g_this.when - c->start[0] >= SETTLED, turned = aperture < c->aperture[2] || aperture > c->aperture[3];
    bool renamed = slot == g_before.slot && name == g_before.name && (slot != c->slot[LAST] || name != c->name[LAST]);
    g_before.slot = slot, g_before.name = name;
    if (settled) {
        describe(c);
        g_before.settled = true;
    } else if (turned) {
        if (aperture < c->aperture[2]) c->aperture[2] = (uint16_t)aperture;
        if (aperture > c->aperture[3]) c->aperture[3] = (uint16_t)aperture;
    }
    if (renamed) {
        if (!c->names[0]++) c->slot[FIRST] = (uint8_t)slot, c->name[FIRST] = name;
        c->slot[LAST] = (uint8_t)slot, c->name[LAST] = name;
    }
    if (settled || turned || renamed) cache_flush(c, sizeof(*c));
}

/* 从第 frame 帧起，第 item 项变成了 value。 */
static void change(uint32_t frame, uint32_t item, uint32_t value) {
    uint32_t n = diag.focus_changes[0], *to = diag.focus_change + n % CHANGES * 2u;
    to[0] = frame << 4 | item;
    to[1] = value;
    cache_flush(to, 8u);
    publish(diag.focus_changes, n + 1u);
}

/* 变焦镜头停在两档之间，报的焦距会来回跳 0.1 毫米，行程是照焦距算的，也跟着跳。每次都记的话，几秒就把 focus_change 占满，别的段
 * 也读不准了。所以跳过几次以后，差得不多的不再记，在说明里写上是哪一项：焦距差 1% 以内，别的差一个焦深以内。 */
static bool jumping(uint32_t item, int32_t more) {
    uint32_t much = item == FOCAL ? diag.focus_lens[FOCAL] / 100u : diag.focus_lens[DEPTH];
    if (g_before.changed[item] >= OFTEN) return item != DEPTH && (uint32_t)(more < 0 ? -more : more) <= much;
    ++g_before.changed[item];
    return false;
}

static void append(uint32_t n, uint32_t dt, Clip *c) {
    if (dt >= 255u) change(n, GAP, dt);
    for (uint32_t i = 0; i < LENS; ++i) {
        int32_t more = (int32_t)(diag.focus_lens[i] - g_before.lens[i]);
        if (i == DEPTH && -8 <= more && more < 8) {
            g_this.f.depth = more;      /* 焦深是镜头每次报来的，一边对焦一边跳一两格，逐帧记差几格就够 */
        } else if (more && jumping(i, more)) {
            c->jumps[0] |= (uint8_t)(1u << i);
            cache_flush(c, sizeof(*c));
        } else if (more) {
            change(n, i, g_before.lens[i] = diag.focus_lens[i]);
        }
    }
    g_this.f.dt = (uint32_t)min32((int32_t)dt, 255);
    union { Frame f; uint32_t word[8]; } now = { g_this.f };
    uint32_t *to = g_frames[n % KEPT];
    for (uint32_t i = 0; i < COUNT(g_frames[0]); ++i) to[i] = now.word[i];
    g_places[n % KEPT] = (uint16_t)now.word[7];
    cache_flush(to, sizeof(g_frames[0]));
    cache_flush(&g_places[n % KEPT], sizeof(g_places[0]));
    publish(diag.focus_frames, n + 1u);
}

static void stopped(Clip *c) {
    c->stop[0] = clock_ms();
    c->frames[0] = diag.focus_frames[0] - c->first[0];
    cache_flush(c, sizeof(*c));
}

static void record(bool going) {
    uint32_t n = diag.focus_frames[0];
    if (!g_this.f.ran) {
        uint16_t sharp[2] = { (uint16_t)stock_af_sharp[0], (uint16_t)stock_af_sharp[1] };
        look(clock_ms(), sharp, false);
    }
    uint32_t judged = g_this.f.ran ? focus_judged() : 0u;       /* 半按着快门这类时候，追焦没有在看，那里还是以前的 */
    g_this.f.known = judged, g_this.f.on = judged >> 1, g_this.f.told = judged >> 2;
    if (g_this.f.ran && !g_this.f.wobbled) steps();
    subject(n);
    if (!going) {
        diag.focus_rings[0] = (uint32_t)(uintptr_t)g_frames, diag.focus_rings[1] = (uint32_t)(uintptr_t)g_places;
        diag.focus_rings[2] = (uint32_t)(uintptr_t)g_states, diag.focus_rings[3] = KEPT;
        cache_flush(diag.focus_rings, sizeof(diag.focus_rings));
        start();
    }
    Clip *c = clip(diag.focus_clips[0] - 1u);
    append(n, going ? g_this.when - g_before.when : 0u, c);
    keep_up(c);
    g_before.when = g_this.when;
}

void focus_log(void) {
    uint32_t boot = boot_number();
    bool rolling = stock_recording != 0u;
    bool going = g_before.rolling && g_before.boot == boot && clock_ms() - g_before.when < AWAY;    /* 录着像关了机：上一段就到那里为止 */
    if (rolling) record(going);
    else if (going) stopped(clip(diag.focus_clips[0] - 1u));
    g_before.rolling = rolling;
    g_before.boot = boot;
    g_this.f = (Frame){ 0 };
    stock_after_focus();
}
