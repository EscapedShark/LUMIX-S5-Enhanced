#include "focus.h"

#include "catalog.h"
#include "diag.h"
#include "features.h"
#include "focuslog.h"
#include "stock.h"

/* 原厂录像时的连续对焦靠“微动”：镜头每帧前后各挪一点，比较哪边更清楚，再把中心往那边移一小步。画面还只是有点糊时
 * 这很准，可是人一走动，一小步一小步就追不上了；糊透以后两边看起来一样糊，更不知道该往哪边走，还会锁在那里不动。
 * 微动时它也估距：比较两格糊得不一样的画面，算出镜头该在哪里。但它只拿来决定往哪边挪，每帧最多一个焦深；对着人脸时，
 * 估出来要往远处走的，一律不理会（0x06607186，大概是怕跑到背景上）。所以人往远处走时，它只能靠微动一小步一小步地挪。
 *
 * 这里给它加一个线索：人脸框的大小。人离得越近，框越大；镜头从无穷远往前伸出的长度，也一样和距离成反比。所以框大了
 * 百分之几，微动的中心就该从无穷远算起也远出百分之几。我们只在原厂要移动的量上再加一段，微动照旧，细调还是它来做。
 *
 *   focus_frame   每帧一次，在原厂的状态机之前：看框、看估距、看清晰度，算出还要加多少（todo）；
 *   focus_locked  原厂锁定以后问还锁不锁时：有要加的，或者看着不对（像是人动了，或者锁在了糊的地方），就放开，它才会接着
 *                 微动，估距也才看得出糊了多少；
 *   focus_wobble  原厂正要下达这一帧的微动时：把 todo 加进中心的移动里，一次加不完就分几帧。原厂记着的“最清楚的位置”
 *                 也一起移，不然它一锁定，镜头就跳回我们加之前的地方。
 *
 * 框会骗人：转头、低头，框也会变小；识别本来就会抖，还会晚。所以：
 *   起步要有证据。框要变到最近几秒没有到过的大小：说话时头一直在动，框就一直在变，人却没有走。清晰度也要掉下来。
 *   估距有答案时听它的。它也说该往这边走，差的也有框说的一半以上，才起步。走的时候照框的变化往前赶，照估距来校正；
 *   走错了，它会说回来。差在一个焦深以内不管，留给微动。
 *   人停住没有，也看估距：它说的位置不再变了，就走到那里，不再跟。不然说话时头一直在动，就会一直跟下去。
 *   估距也要先核对。脸后面的东西可能被它看进去，镜头的数据也可能不准。画面和最近几秒最清楚的时候差不多时，它该说
 *   “正好”：总偏一点，就记下来减掉；偏得太多，或者说得太乱，就当它没有答案。一开始不信，核对过几次才信。信了以后，它忽然
 *   说差很远，画面又没有对准时清楚，那是真的糊着，不能算它偏。
 *   估距没有答案时（太暗、糊得太厉害、镜头不支持，或者信不过），只好更多地看清晰度：要走得越远，要求掉得越多；框变小时
 *   要求更严，因为转头、低头都会让框变小、细节变少，看起来就像走远了。清晰度会掉，也可能只是光线暗了，所以还要看两种
 *   滤镜的比值：画面变糊时，粗细不同的两种滤镜掉得不一样多，比值会变。哪种更细并不知道，只记下它往哪边变。糊透以后两种
 *   都掉到底，比值又回来了，这时只看清晰度。
 *   这时落下了也要补：起步时已经落后了一截，照比例加下去，这一截一直都在。画面糊着，就照起步前“镜头伸出多少、框有多大”的
 *   比例，直接算出现在该在哪里，往那里靠；到了还是糊的，就不再拉着，听微动的。
 *   这时走错了，也要靠清晰度看出来。起步以后很快再看一眼，比起步时还糊，就回到起步的地方；框变了一下又停住，就和这一段里
 *   最清楚的时候比，糊得多就回到最清楚的地方。框一直在变时不比：人还在走，镜头落在后面，糊是正常的。
 *   前后晃的时候不要跟着晃。框总是晚的，跟着晃会越跟越反，所以想停在正中。晃得又宽又快时其实停不稳，还不如原厂。
 *
 * 长度都用镜头自己的单位。要不要动、最多动多少，都拿“一个焦深”来量，那是原厂按镜头最大的光圈算好的，收了光圈也不变。
 * 状态只属于对焦任务，三个钩子都在它里面依次运行，所以不需要锁。 */
enum { /* 毫秒 */
    SAME_FRAME = 4, TOO_LONG = 500,
    LEARN = 350,                /* 刚认出一张脸，先看这么久，记下平常的样子 */
    LOST = 400,                 /* 脸不见了这么久才算换人 */
    SURE = 80,                  /* 估距接连这么久都这么说，才算数：它两帧才有一次答案，偶尔会错 */
    SURE_SMALLER = 160,         /* 框在变小，它又只说差一点：也可能是转头，要说得更久 */
    SILENT = 500,               /* 微动了这么久，估距都没有答案，才当它没有。刚开始微动时，它本来就要等好几帧 */
    AGAIN = 400,                /* 起步以后，过这么久再看一眼对不对 */
    SETTLE = 100, QUIET = 400,  /* 框停了这么久：可以复核；不再跟了 */
    STOOD = 500,                /* 估距说的位置停了这么久：人停住了，不再跟 */
    SHORT = 1000,               /* 只复核比这短的一段。转头一下就过去，走路要久得多 */
    SWING = 600,                /* 两次掉头隔得比这还短，就是在来回晃 */
    DOUBT = 150,                /* 到了算出来的地方，这么久还是糊的：比例不准（镜头的无穷远不准，或者对焦时视角会变），不再往那里靠 */
    T_SHARP = 60, T_BOX = 80, T_LATE = 150, T_REST = 1000, T_RANGE = 5000, T_BACK = 60, T_PULL = 150, T_THERE = 250, /* 平滑的时间常数 */
    LEAD = 200,                 /* 看到的框总是晚的：识别要时间，平滑也要时间。按它变得多快，往前估这么久 */
};
enum { FACES = 0x2004, LOOKING = 1, WOBBLING = 2, SWEEPING = 3, LOCKED = 4 }; /* af_area、af_state 的取值 */
enum { INFINITY_AT = 1, NEAREST_AT = 10, MOVIE = 0xA6 };    /* lens_range 的编号；stock_imaging 里的“录像档位” */
enum { UNIT = 1 << 16, WHOLE = 1024 };                      /* 框的一格；下面的比例都是千分之几（1/1024） */
enum { ZONE = 584, ZONES = 74, WHERE = 0x214, GOAL = 0x220 }; /* stock_af_zones：一个区域几个字节，几个区域；估距的结果，算出来的镜头位置 */
enum { STEP = 1 << 10, NONE_OFF = 8 * STEP };               /* 估距的结果，Q10：8 是正好，大了要往远处走，小了往近处；0 是没有答案 */
enum { OFF = STEP * 3 / 4 };                                /* 差这么多才算没对上 */
enum { BIAS = STEP * 2, SCATTER = STEP * 5 / 4 };           /* 画面清楚的时候，它平均偏了这么多，或者每次差这么多，就不信它 */
enum { UNPROVEN = STEP * 3 / 2, CHECK = 24 };               /* 开始时就当它每次差这么多：准的话，对上几次就信了；核对它时，平滑的时间常数，帧 */
enum { APART = STEP * 3 / 2 };                              /* 和平常差这么多，也可能是真的糊着，不能就这么记成它偏 */
enum { NO_PEAK = -0x800000 };                                /* stock_af_peaks：还没有 */
enum { FALL_LEAST = 102 };                                  /* 清晰度至少掉一成，才像是人动了 */
enum { FALL_STEP = 92, FALL_MOST = 307 };                   /* 没有估距时，要走的每多一个焦深，还要再多掉 9%，最多要求掉三成 */
enum { TURNED_STEP = 150, TURNED_MOST = 717, TURNED_BOX = 65 }; /* 也可能只是转头、低头时，要求得更严：15%，七成。框小到最近最大时的 65% 以下，就不会是 */
enum { FALL_DEEP = 614, TURN = 72 };                        /* 掉了六成就不看比值；比值要变 7% 以上 */
enum { BLURRED = 45 };                                      /* 清晰度不到最清楚时的百分之几，算是糊着 */
enum { ONCE = 8, BACKLOG = 40 };                            /* 一帧最多加几个焦深；最多欠着几个 */
enum { BEFORE = 3 };                                        /* 镜头动了以后，第几帧的清晰度才看得出来 */

typedef struct {
    int32_t todo;                       /* 微动的中心还要多走多少，Q8。放在最前面，测试要看 */
    uint32_t when, boot;                /* 上一帧的时刻、那是第几次开机 */
    int32_t focal;                      /* 认识这张脸时的焦距 */
    uint32_t seen, frames;              /* 上一帧框的大小；认识这张脸以后、或者这一段里的帧数 */
    uint32_t lost, age, still;          /* 毫秒：脸不见了多久，看着它多久，框停了多久 */
    uint32_t went, run, doubt;          /* 毫秒：起步多久了；这一段走了多久；到了照比例算出来的地方，却还是糊的，有多久了 */
    uint32_t since, swings;             /* 毫秒：框上次掉头以来；接连掉了几次头 */
    bool known, on, judged;             /* 有一张认识的脸；正在跟；这一段复核过了 */
    bool wobbles;                       /* 上次放开锁定以后，镜头真的微动过。有的镜头不微动，放开了我们也帮不上 */
    int32_t side;                       /* 变糊时比值往哪边走：1 变大，-1 变小，0 看不出 */
    int32_t box, late;                  /* 框的大小，Q16，下面几行都是：平滑过的；更慢一拍的 */
    int32_t used, calm, box0;           /* 已经折算成移动的；平常的，和 rest 是一对；这一段开始时的 */
    int32_t least, most;                /* 最近几秒，框在多大的范围里来回变 */
    int32_t way, tip, turn, turn2;      /* 正在变大（1）还是变小（-1）；这一路最远到过哪里；上一次、再上一次在哪里掉头 */
    int32_t rest, last, past;           /* 镜头在哪里，从无穷远算起，Q8：平常；上一帧；现在的清晰度是在哪里拍的 */
    int32_t from, best;                 /* 同上：起步的地方；这一段里最清楚的地方 */
    int32_t at, flight, span;           /* 微动的中心在哪里，从无穷远算起；其中上一帧才下令、镜头还没报上来的；最近的那一头 */
    bool told, suspect, clear;          /* 估距有答案，也信得过；看着不对，锁住了就先放开再看；没有在跟，画面也清楚，可以核对估距 */
    int32_t off, goal, said;            /* 估距说：差几格，Q10；镜头该在哪里，从无穷远算起，Q8；往哪边走，1 近，-1 远，0 正好或者没有答案 */
    uint32_t sure, silent;              /* 毫秒：它一直这么说有多久了；镜头在微动，它却一直没有答案，有多久了 */
    int32_t off0, goal0, scatter;       /* 画面清楚的时候，它也不一定说“正好”：这两个数各自偏了多少；每次和平均差多少 */
    int32_t behind;                     /* 估距看的那格画面拍下时，框有多大，Q16 */
    int32_t there, there2;              /* 估距说的位置，从无穷远算起，Q8：平滑过的；再慢一拍的。两个差得多，人就还在走 */
    int32_t wide, wide2;                /* 那时的框，Q16，同样平滑过 */
    uint32_t stood;                     /* 毫秒：照估距看，人停住多久了 */
    int32_t top, right;                 /* 清晰度，Q12：最近几秒最清楚时；估距说“正好”时，这张脸还没有对准过时是 0 */
    int32_t sharp, sharp0, sharp1;      /* 清晰度，Q12：现在，平常，这一段里最清楚时 */
    int32_t sharp2, first;              /* 同上：再晚一拍的，和框的时刻对得上；起步时 */
    int32_t mix, mix0, mix1;            /* 两种滤镜的比值，Q20：现在，平常，这一段里最清楚时 */
    int32_t depth;                      /* 一个焦深 */
    int32_t moved;                      /* 这一段加了多少 */
    int32_t gave[4], shown[3];          /* 这一帧、前几帧：各加了多少；镜头报的位置 */
    int32_t left[2];                    /* 原厂记着的头两个位置，上次我们改完是多少 */
} Follow;
static Follow g_follow;
_Static_assert(sizeof(Follow) == FOCUS_STATE, "记录里给它留的地方");
static uint16_t g_sharp[2];                 /* 这一帧的清晰度。是中断里写的，两次读到的可能不一样，所以每帧只读一次 */

static int32_t abs32(int32_t v) { return v < 0 ? -v : v; }
static int32_t clamp(int32_t v, int32_t low, int32_t high) { return min32(max32(v, low), high); }

/* 用 tau 毫秒的时间常数往 goal 靠，过去了 dt 毫秒。 */
static int32_t toward(int32_t now, int32_t goal, uint32_t dt, uint32_t tau) {
    int32_t k = min32((int32_t)((dt << 17) / (2u * tau + dt)), 1 << 16);
    return now + (int32_t)((int64_t)(goal - now) * k >> 16);
}

/* 框从 of 变了 change，whole 该跟着变多少，最多四倍。 */
static int32_t in_proportion(int32_t whole, int32_t change, int32_t of) {
    int32_t ratio = clamp(change * 16 / (of >> 10), -(4 << 14), 4 << 14); /* Q14 */
    return (int32_t)((int64_t)whole * ratio >> 14);
}

/* 框现在该有多大。变小得再快，也不能估成没有了。 */
static int32_t by_now(void) {
    int32_t box = g_follow.box;
    return max32(box + (box - g_follow.late) / T_LATE * LEAD, box / 2);
}

/* now 比 before 多了千分之几。 */
static int32_t gain(int32_t now, int32_t before) { return (now - before) / max32(before / WHOLE, 1); }

/* 原厂上一帧估出来的：差几格，0 是没有答案；镜头该在哪里。只看微动时的：锁定时它也估，可是镜头不动，前后两格糊得一样，
 * 只会说正好。 */
int32_t focus_estimate(uint32_t state, int32_t *goal) {
    const volatile uint8_t *zone = stock_af_zones + ZONE * (uint32_t)min32(stock_af_zone, ZONES - 1);
    *goal = *(const volatile int32_t *)(zone + GOAL);
    return state == WOBBLING ? *(const volatile uint16_t *)(zone + WHERE) : 0;
}

/* 画面清楚：核对它。off 是它说差几格，goal 是它说的位置，at 是镜头现在的位置，都从无穷远算起，Q8。 */
static void check(uint32_t dt, int32_t off, int32_t goal, int32_t at) {
    Follow *f = &g_follow;
    bool usual = abs32(off - f->off0) < APART;
    if (usual) f->right = f->sharp;
    /* 已经信了它，它却说差很远：现在和对准时一样清楚，才是它偏了；不然多半是真的糊着，已经糊了几秒 */
    if (!usual && f->scatter <= SCATTER && (!f->right || f->sharp < f->right / 10 * 8)) return;
    f->scatter = toward(f->scatter, abs32(off - f->off0), dt, dt * CHECK);
    f->off0 = toward(f->off0, off, dt, dt * CHECK);
    f->goal0 = toward(f->goal0, goal - at, dt, dt * CHECK);
}

/* 照估距看，人还在走吗？它说的位置还在变；变得慢的，框也要跟着变才算，不然只是它的误差。 */
static bool walking(void) {
    Follow *f = &g_follow;
    int32_t gone = f->there - f->there2, slight = f->depth * 256;
    if (abs32(gone) > slight) return true;
    int32_t said = in_proportion(f->there2, f->wide - f->wide2, f->wide2);
    return abs32(said) > slight / 2 && (gone > 0) == (said > 0) && abs32(gone) * 2 > abs32(said);
}

/* 记着估距说的位置和那时的框，看人停住了没有。锁定是因为画面没有变，也算停着。 */
static void watch(uint32_t dt, uint32_t state) {
    Follow *f = &g_follow;
    if (!f->told) {
        if (state == LOCKED) f->stood += dt;
        return;
    }
    f->there = toward(f->there, f->goal, dt, T_THERE);
    f->there2 = toward(f->there2, f->there, dt, T_THERE);
    f->wide = toward(f->wide, f->behind, dt, T_THERE);
    f->wide2 = toward(f->wide2, f->wide, dt, T_THERE);
    f->stood = walking() ? 0u : f->stood + dt;
}

/* 核对它，再看它说往哪边走。at 是镜头现在的位置，从无穷远（far）算起。 */
static void measure(uint32_t dt, int32_t far, int32_t at, uint32_t state) {
    Follow *f = &g_follow;
    int32_t goal, answer = focus_estimate(state, &goal), off = answer - NONE_OFF;
    goal = clamp(goal - far, 0, UINT16_MAX) * 256;
    if (answer && f->clear) check(dt, off, goal, at * 256);
    f->told = answer && f->scatter <= SCATTER && abs32(f->off0) <= BIAS;
    f->off = f->told ? off - f->off0 : 0;
    f->goal = goal - f->goal0;
    if (f->known) watch(dt, state);
    int32_t way = f->off >= OFF ? -1 : f->off <= -OFF ? 1 : 0;
    f->sure = way && way == f->said ? f->sure + dt : 0u;
    f->silent = f->told ? 0u : state == WOBBLING ? f->silent + dt : f->silent;
    f->said = way;
}

/* 照估距说的，镜头还差多远，Q8。它看的是三帧以前的画面，框从那以后又变了多少，也算上。 */
static int32_t to_goal(int32_t box, int32_t at) {
    return g_follow.goal + in_proportion(g_follow.goal, box - g_follow.behind, g_follow.behind) - at * 256;
}

/* 没有估距时，画面真的变糊了吗？清晰度掉了 fall，镜头还差 left 那么远。 */
static bool softer(int32_t fall, int32_t left) {
    bool head = left < 0 && g_follow.box > g_follow.most / 100 * TURNED_BOX;
    int32_t step = head ? TURNED_STEP : FALL_STEP, most = head ? TURNED_MOST : FALL_MOST;
    if (fall < min32(FALL_LEAST + step * abs32(left) / g_follow.depth, most)) return false;
    int32_t turn = gain(g_follow.mix, g_follow.mix0);
    bool turned = abs32(turn) > max32(TURN, fall / 4);
    g_follow.side = !turned ? 0 : turn > 0 ? 1 : -1;
    return turned || fall > FALL_DEEP;
}

/* 从这里开始算新的一段。box 是这一段开始时的框。 */
static void begin(int32_t box) {
    g_follow.frames = g_follow.run = 0u;
    g_follow.judged = false;
    g_follow.moved = 0;
    g_follow.sharp1 = 0;
    g_follow.box0 = box;
}

/* 没有在跟：记着平常的样子，等框变了。at 是镜头现在的位置，从无穷远算起。 */
static void wait(uint32_t dt, int32_t at) {
    Follow *f = &g_follow;
    f->used = toward(f->used, f->box, dt, T_REST);
    f->calm = toward(f->calm, f->box, dt, T_REST);
    f->rest = toward(f->rest, at * 256, dt, T_REST);
    f->sharp0 = toward(f->sharp0, f->sharp, dt, T_REST);
    f->mix0 = toward(f->mix0, f->mix, dt, T_REST);
    f->least = toward(f->least, f->box, dt, T_RANGE);
    f->most = toward(f->most, f->box, dt, T_RANGE);
    f->suspect = false;
    f->clear = f->sharp >= f->top / 10 * 8;
    int32_t box = by_now(), spare = f->box / 25, want = in_proportion(f->rest, box - f->calm, f->calm) / 256;
    if (abs32(box - f->used) <= max32(spare, UNIT * 3 / 2) || abs32(want) <= f->depth) return;
    if (f->least - spare < box && box < f->most + spare) return;
    int32_t fall = -gain(f->sharp2, f->sharp0);
    int32_t left = clamp(f->rest / 256 + want - at, min32(want, 0), max32(want, 0)); /* 除去原厂自己已经走了的 */
    f->suspect = fall >= FALL_LEAST;
    if (f->silent >= SILENT) {
        if (!softer(fall, left)) return;
    } else {
        int32_t goal = clamp(to_goal(box, at) / 256, -BACKLOG * f->depth, BACKLOG * f->depth);
        uint32_t enough = want > 0 || abs32(f->off) >= APART ? SURE : SURE_SMALLER;
        if (!f->suspect || f->sure < enough || (f->said > 0) != (want > 0)) return;
        if (abs32(goal) * 2 < abs32(left)) return;      /* 框说走了很远，估距说只差一点：多半是转头 */
        left = goal;
    }
    f->suspect = false;
    f->on = true;
    f->went = f->doubt = f->stood = 0u;
    f->used = box;
    f->todo = left * 256;
    f->from = at * 256;
    f->first = f->sharp;
    begin(f->calm);
    COUNT_UP(focus_starts);
}

/* 走错了：回到 place，重新等着。 */
static void go_back(int32_t place, int32_t at) {
    g_follow.todo = place - at * 256;
    g_follow.on = false;
    g_follow.used = g_follow.box;
    COUNT_UP(focus_undone);
}

/* 框停稳了。现在比这一段里最清楚的时候糊得多，就说明走错了，或者走过了头：回到最清楚的地方。
 * 只糊了一点、比值又往变糊的反方向走，那是脸上的细节少了，不是离焦。 */
static void judge(int32_t at) {
    Follow *f = &g_follow;
    f->judged = true;
    if (f->run >= SHORT || abs32(f->moved) <= f->depth * 2) return;
    if (f->sharp >= f->sharp1 / 10 * 7 || (f->sharp >= f->sharp1 / 10 * 4 && (f->mix - f->mix1) * f->side < 0)) return;
    go_back(f->best, at);
    f->rest = f->best;
    f->calm = f->box;
}

/* 走完了，不再跟：现在这样就是平常的样子。 */
static void settle(int32_t at) {
    Follow *f = &g_follow;
    f->on = f->suspect = false;
    f->used = f->calm = f->least = f->most = f->box;
    f->rest = at * 256 + f->todo;
    f->sharp0 = f->sharp;
    f->mix0 = f->mix;
}

/* 正在跟：框变多少，就再加多少，从欠着的都走完以后的位置算起。turning 是框现在变得多快。 */
static void follow(uint32_t dt, int32_t at, int32_t turning) {
    Follow *f = &g_follow;
    int32_t box = f->swings ? f->turn / 2 + f->turn2 / 2 : by_now(), slack = f->box / 100; /* 框抖 1% 以内不理会 */
    int32_t used = clamp(f->used, box - slack, box + slack), most = BACKLOG * f->depth * 256, slight = f->depth * 256;
    bool alone = f->silent >= SILENT, blurred = f->sharp < max32(f->sharp0, f->sharp1) / 100 * BLURRED;
    if (!alone && f->stood > STOOD && (f->told || (stock_af_state == LOCKED && !f->suspect))) {     /* 人停住了，框还在变也不管 */
        int32_t left = f->told ? f->there - at * 256 : 0;
        f->todo = abs32(left) > slight ? clamp(left, -most, most) : 0;
        settle(at);
        return;
    }
    f->todo = clamp(f->todo + in_proportion(at * 256 + f->todo, used - f->used, f->used), -most, most);
    f->used = used;
    if (!alone) {                                       /* 差在一个焦深以内不管，留给微动 */
        int32_t left = to_goal(box, at);
        if (f->sure >= SURE && abs32(left) > slight) f->todo = toward(f->todo, clamp(left > 0 ? left - slight : left + slight, -most, most), dt, blurred ? T_BACK : T_PULL);
    } else if (blurred) {
        int32_t left = f->rest + in_proportion(f->rest, box - f->calm, f->calm) - at * 256;
        f->doubt = abs32(left) < f->depth * 256 * 2 ? f->doubt + dt : 0u;
        if (f->doubt < DOUBT) f->todo = toward(f->todo, clamp(left, -most, most), dt, T_BACK);
    }
    f->run += dt;
    if (++f->frames >= BEFORE && f->sharp > f->sharp1) {
        f->sharp1 = f->sharp;
        f->mix1 = f->mix;
        f->best = f->past;
    }
    f->suspect = f->sharp < max32(f->sharp0, f->sharp1) / 10 * 8;       /* 锁定以后估距看不出糊没糊。锁住了却比刚才糊，就放开再看看 */
    bool early = f->went < AGAIN;
    f->went += dt;
    if (!alone) {               /* 走错了，估距会说，就照它说的补回来了 */
    } else if (early && f->went >= AGAIN && f->sharp < f->first / 5 * 4) {
        go_back(f->from, at);   /* 平常的样子（calm、rest、sharp0）还留着：真是在走的话，框再变一点就会重新起步，一次补齐 */
        return;
    } else if (f->judged) {
        if (!f->still) begin(f->box); /* 框又变了，另算一段 */
    } else if (f->still >= SETTLE && f->frames > BEFORE + 3u && abs32(f->todo) < f->depth * 256) {
        /* 走得慢的人，框也像是停着：和这一段平均的快慢比，不到三分之一才算真的停了 */
        if (f->run >= SHORT || turning / 256 * (int32_t)f->run < abs32(f->box - f->box0) / 256 * (T_LATE * 35 / 100)) judge(at);
    }
    if (f->on && f->still > QUIET) settle(at);
}

/* 框从现在这么大重新算起。 */
static void box_from(int32_t box) {
    Follow *f = &g_follow;
    f->box = f->late = f->used = f->calm = f->least = f->most = f->tip = f->turn = f->turn2 = f->behind = box;
}

static void meet(int32_t box, int32_t at, int32_t sharp, int32_t mix) {
    Follow *f = &g_follow;
    f->known = true;
    f->on = f->suspect = false;
    f->age = f->still = f->swings = 0u;
    f->since = SWING;
    f->frames = 1u;
    f->todo = 0;
    f->way = 1;
    box_from(box);
    f->rest = f->last = f->past = f->there = f->there2 = at * 256;
    f->wide = f->wide2 = box;
    f->stood = 0u;
    f->right = 0;
    f->sharp = f->sharp0 = f->sharp2 = f->top = sharp;
    f->mix = f->mix0 = mix;
    COUNT_UP(focus_met);
}

/* 框掉头了吗？退回来 2.5% 以上才算。掉头的地方要记着：那是它来回变的范围；接连掉两次头，就是在晃。 */
static void swing(uint32_t dt) {
    Follow *f = &g_follow;
    int32_t enough = max32(f->box / 40, UNIT);
    f->since += dt;
    if ((f->box - f->tip) * f->way >= 0) {
        f->tip = f->box;
    } else if (abs32(f->box - f->tip) > enough) {
        f->swings = f->since < SWING ? f->swings + 1u : 0u;
        f->since = 0u;
        f->turn2 = f->turn;
        f->turn = f->tip;
        f->tip = f->box;
        f->way = -f->way;
        f->least = min32(f->least, f->turn);
        f->most = max32(f->most, f->turn);
        if (f->on) begin(f->turn);
    }
    bool outside = f->box > max32(f->turn, f->turn2) + enough || f->box < min32(f->turn, f->turn2) - enough;
    if (f->since >= SWING || outside) f->swings = 0u;
}

/* shown 是镜头报的位置，at 还算上了它没来得及报的。 */
static void look(uint32_t dt, int32_t box, int32_t shown, int32_t at, int32_t sharp, int32_t mix) {
    Follow *f = &g_follow;
    f->sharp = toward(f->sharp, sharp, dt, T_SHARP);
    f->sharp2 = toward(f->sharp2, f->sharp, dt, T_SHARP);
    f->mix = toward(f->mix, mix, dt, T_SHARP);
    f->top = max32(f->sharp, toward(f->top, f->sharp, dt, T_RANGE));
    f->past = toward(f->past, f->last, dt, T_SHARP);    /* 清晰度比镜头的位置晚一帧，又同样平滑过 */
    f->last = shown * 256;
    if ((f->age += dt) < LEARN) {   /* 刚认识：取平均，第一帧的读数不能特别算数 */
        int32_t n = (int32_t)++f->frames;
        box_from(f->box + (box - f->box) / n);
        f->rest = at * 256;
        f->sharp0 += (sharp - f->sharp0) / n;
        f->mix0 += (mix - f->mix0) / n;
        return;
    }
    f->box = toward(f->box, box, dt, T_BOX);
    f->late = toward(f->late, f->box, dt, T_LATE);
    f->behind = toward(f->behind, by_now(), dt, dt * 3u);
    swing(dt);
    int32_t turning = abs32(f->box - f->late);
    f->still = turning <= max32(f->box / 83, UNIT / 4) ? f->still + dt : 0u;
    if (f->on) follow(dt, at, turning);
    else wait(dt, at);
}

/* 一下子变了 15% 以上，不是同一个人，或者识别从脸换成了整个头。 */
static bool jumped(uint32_t box, uint32_t before) {
    uint32_t apart = box > before ? box - before : before - box;
    return apart > 2u && apart * 100u > before * 15u;
}

/* 脸有多大。没有认出脸，或者对焦看的不是脸：0。 */
static uint32_t face_size(void) {
    return stock_af_area == FACES && stock_face_seen ? (uint32_t)min32(stock_face_box[2], 511) : 0u;
}

/* 镜头的几个数，每帧读一次，次序见 diag.def。只在连续对焦时读：没有镜头时，原厂的这几个函数会去查还没有填好的表。 */
enum { L_FOCAL, L_FAR, L_NEAR, L_DEPTH, L_STEP };
static void read_lens(void) {
    uint32_t *lens = diag.focus_lens;
    lens[L_FOCAL] = stock_lens_focal();
    lens[L_FAR] = (uint32_t)stock_lens_range(INFINITY_AT), lens[L_NEAR] = (uint32_t)stock_lens_range(NEAREST_AT);
    lens[L_DEPTH] = (uint32_t)max32((int32_t)stock_af_depth(), 1);
    lens[L_STEP] = stock_lens_step();
}

static void frame(uint32_t dt) {
    Follow *f = &g_follow;
    const int32_t *lens = (const int32_t *)diag.focus_lens;
    int32_t far = lens[L_FAR], near = lens[L_NEAR];
    int32_t shown = clamp(stock_lens_at - far, 0, UINT16_MAX), at = clamp(shown + f->flight, 0, UINT16_MAX);
    f->at = at;
    f->flight = 0;
    f->span = near - far;
    for (uint32_t k = COUNT(f->gave) - 1u; k; k--) f->gave[k] = f->gave[k - 1u];
    for (uint32_t k = COUNT(f->shown) - 1u; k; k--) f->shown[k] = f->shown[k - 1u];
    f->gave[0] = 0;
    f->shown[0] = stock_lens_at;
    uint32_t a = g_sharp[0], b = g_sharp[1], state = stock_af_state;
    int32_t focal = lens[L_FOCAL];
    bool usable = 0 < far && far < near && near <= UINT16_MAX;     /* 有的镜头不报行程，那里是很大的数 */
    bool movie = stock_recording || stock_imaging[MOVIE];          /* 拍照档位里也会连续对焦，那时不管；按下录像键就算录像 */
    bool ours = usable && movie && stock_af_continuous() == 1u;
    bool zoomed = abs32(focal - f->focal) > max32(f->focal / 50, 1);   /* 变焦也会让框变大变小。差 2% 以内是报的数自己在跳，不算 */
    uint32_t box = ours ? face_size() : 0u;
    f->depth = lens[L_DEPTH];
    measure(dt, far, at, state);
    f->clear = false;
    if (!box || state == LOOKING || state == SWEEPING) f->todo = 0; /* 原厂自己在大范围地找，这时不插手 */
    if (!box) {
        f->suspect = false;
        if ((f->lost += dt) > LOST) f->known = false;
        return;
    }
    int32_t sharp = (int32_t)(a << 12), mix = min32((int32_t)((a << 15) / (b ? b : 1u)), 16 << 15) * 32;
    if (!f->known || zoomed || jumped(box, f->seen)) {
        meet((int32_t)box * UNIT, at, sharp, mix);
        f->focal = focal;
    } else {
        look(dt, (int32_t)box * UNIT, shown, at, sharp, mix);
    }
    f->seen = box;
    f->lost = 0u;
    f->todo = clamp(f->todo, -at * 256, max32(near - far - at, 0) * 256);
}

/* 只开了“对焦记录”时，三个钩子也都在：只记，原厂怎样就怎样。 */
static bool follows(void) { return feature_value(S_FOCUS_FACE) != 0u; }

const uint32_t *focus_state(void) { return (const uint32_t *)(const void *)&g_follow; }

uint32_t focus_judged(void) { return follows() ? (uint32_t)g_follow.known | (uint32_t)g_follow.on << 1 | (uint32_t)g_follow.told << 2 : 0u; }

uint32_t focus_frame(void) {
    static uint32_t looked;
    uint32_t answer = stock_af_brightness(), now = clock_ms();
    if (now - looked < SAME_FRAME) return answer;   /* 同一帧里原厂可能问两次，只看头一次 */
    looked = now;
    g_sharp[0] = (uint16_t)stock_af_sharp[0], g_sharp[1] = (uint16_t)stock_af_sharp[1];
    read_lens();
    focuslog_look(now, g_sharp);
    if (!follows()) return answer;
    uint32_t boot = boot_number(), dt = now - g_follow.when;
    if (boot != g_follow.boot || dt > TOO_LONG) {   /* 头一次、关机重开、停了很久：以前看到的都不算数 */
        g_follow = (Follow){ .when = now, .boot = boot, .scatter = UNPROVEN };
    } else {
        g_follow.when = now;
        frame(dt);
    }
    return answer;
}

/* 只认刚算出来的：关机再开以后，先运行的可能是下面这两个钩子。 */
static bool fresh(void) { return g_follow.boot == boot_number() && clock_ms() - g_follow.when < TOO_LONG; }

/* 还要加多少，Q8。 */
static int32_t pending(void) { return fresh() ? g_follow.todo : 0; }

/* 原厂只看清晰度变没变：糊透以后不再变了，就一直锁着；灵敏度设得低时，变了也要等很久。 */
uint32_t focus_locked(void) {
    uint32_t next = stock_af_locked();
    if (next != LOCKED) return next;
    focuslog_lock(false);
    if (!follows() || !g_follow.wobbles) return next;
    if (abs32(pending()) <= g_follow.depth * 256 && !(fresh() && g_follow.suspect)) return next;
    g_follow.wobbles = false;
    focuslog_lock(true);
    return 0u;
}

/* 原厂新记下的位置，是镜头前几帧里报过的一个：看它和哪一帧报的最接近。从那以后我们加的，还有那时刚下令、镜头没来得及
 * 报的，都要补上。 */
static int32_t given_since(int32_t place) {
    int32_t nearest = INT32_MAX, sum = 0, since = 0;
    for (uint32_t k = 0; k < COUNT(g_follow.shown); k++) {
        int32_t apart = abs32(place - g_follow.shown[k]);
        sum += g_follow.gave[k + 1u];
        if (apart < nearest) nearest = apart, since = sum;
    }
    return since;
}

/* 原厂记着的“最清楚的位置”，我们加了 add，它们也要移 add。它记下新的时，旧的往后挪了一格，那些以前已经移过了。
 * 从后往前改：认第二个时，还要知道第一个原来是多少。 */
static void move_peaks(int32_t add) {
    Follow *f = &g_follow;
    for (uint32_t i = COUNT(stock_af_peaks); i--;) {
        int32_t place = stock_af_peaks[i];
        bool newly = i < COUNT(f->left) && place != f->left[0] && (!i || place != f->left[1]);
        int32_t more = add + (newly ? given_since(place) : 0);
        if (more && place != NO_PEAK) stock_af_peaks[i] = place += more;
        if (i < COUNT(f->left)) f->left[i] = place;
    }
}

/* half 是原厂要让微动的中心移动多少。镜头一帧里走不了太远，原厂自己守的规矩是“幅度加上中心的移动”不超过
 * 镜头报的数，我们加上以后也要守；也不把它往行程的两头外面送。 */
static __attribute__((used)) int32_t focus_middle(int32_t half) {
    Follow *f = &g_follow;
    if (!follows()) {
        focuslog_wobble(half, 0);
        return half;
    }
    int32_t wobble = stock_af_wobble, room = min32((int32_t)(stock_lens_step() & 0xFFFFu), INT16_MAX) - wobble;
    int32_t most = ONCE * f->depth, add = clamp((pending() + 128) >> 8, -most, most);
    int32_t up = min32(room, f->span - f->at - wobble), down = min32(room, f->at - wobble);
    f->wobbles = room > 0;
    add = add > 0 ? clamp(add, 0, max32(up - half, 0)) : clamp(add, min32(-down - half, 0), 0);
    f->flight = half + add;
    f->todo -= add * 256;
    if (fresh()) move_peaks(add);
    f->gave[0] += add;
    f->moved += add;
    diag.focus_moved[0] += (uint32_t)abs32(add);
    focuslog_wobble(half, add);
    return half + add;
}

/* 代替 strh.w r0,[r4,#0x3a4]。r1 里是后面还要用的地址。 */
__attribute__((naked)) void focus_wobble(void) {
    __asm__ volatile("push {r1, lr}\n\tbl focus_middle\n\tstrh.w r0, [r4, #0x3a4]\n\tpop {r1, pc}");
}
