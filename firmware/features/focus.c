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
 * 脸会漏认。原厂先换成人头框；头也认不出，就把旧框原样再留一会儿：身体还认得出时三分之一秒，什么都认不出时一秒半。所以：
 *   头框折算成脸再用，不然换一次就像走近、走远了一截。只看它的宽：人走到跟前，头顶会出画面。
 *   旧框不算数，也不丢掉：不当成人停住了，不改平常的样子。正在跟的，照估距接着跟，往前估多少也看它；它说的位置不再变了，也不收手：
 *   一动不动的可能是背景。估距没有答案的，就放手：照旧框走，只会把镜头按在他刚才的地方。
 *   零零碎碎地漏认，时间也要照实算：少算了，慢慢地前后晃就会当成晃得很快。还没有认稳时，闪断一下原厂就会放掉他，那不算他走了。
 *   隔了一阵又认出来，仍是同一个人：框变了多少，还是从不见以前算起。中间镜头给手、给路过的人带走了的，照那时“框有多大、镜头伸出
 *   多少”找回来。糊着的画面不能当成平常的样子，不然就再也不起步了。
 *   原厂放掉了他，而且已经有一会儿没有认出来，或者框一下子变得太多，才是换了人。这时框和镜头的比例不一定还对。没有估距时分不出来的是谁，
 *   只好看画面：照比例差得越远，就该糊得越厉害，对得上才去找；找错了，就回到出发的地方，或者路上经过的、更清楚的地方。
 *   只剩身体的时候，原厂把对焦放在他身上，估距看的也是他：不见以前画面就已经糊了的，照估距起步；在跟的，旧框没有了也接着跟。它说的
 *   位置要走得匀，太暗时它会乱说。什么都认不出的时候不找：他可能已经走出画面，估距看到的是背景。
 *
 * 长度都用镜头自己的单位。要不要动、最多动多少，都拿“一个焦深”来量，那是原厂按镜头最大的光圈算好的，收了光圈也不变。
 * 状态只属于对焦任务，三个钩子都在它里面依次运行，所以不需要锁。 */
enum { /* 毫秒 */
    SAME_FRAME = 4, TOO_LONG = 500,
    LEARN = 350,                /* 刚认出一张脸，先看这么久，记下平常的样子 */
    GAP = 150,                  /* 这么久没有认出来，才算隔了一阵 */
    LOST = 400,                 /* 原厂放掉了他，而且已经这么久没有认出来，才算他走了：刚认出来、还没有认稳时，闪断一下它也会放掉 */
    CARRIED = 500,              /* 隔了这么久，镜头才来得及给别的东西带走，他也才来得及走开。比这短，是原厂自己在微动 */
    GROPE = 2000,               /* 只剩身体了，照估距找他，最多找这么久 */
    ASTRAY = 1500,              /* 又认出他时画面糊着，过了这么久还不知道该往哪里走，就当他本来这样 */
    SURE = 80,                  /* 估距接连这么久都这么说，才算数：它两帧才有一次答案，偶尔会错 */
    SURE_SMALLER = 160,         /* 框在变小，它又只说差一点：也可能是转头，要说得更久 */
    SILENT = 500,               /* 微动了这么久，估距都没有答案，才当它没有。刚开始微动时，它本来就要等好几帧 */
    AGAIN = 400,                /* 起步以后，过这么久再看一眼对不对 */
    SETTLE = 100, QUIET = 400,  /* 框停了这么久：可以复核；不再跟了 */
    STOOD = 500,                /* 估距说的位置停了这么久：人停住了，不再跟 */
    SHORT = 1000,               /* 只复核比这短的一段。转头一下就过去，走路要久得多 */
    SWING = 600,                /* 两次掉头隔得比这还短，就是在来回晃 */
    DOUBT = 150,                /* 到了算出来的地方，这么久还是糊的：比例不准（镜头的无穷远不准，或者对焦时视角会变），不再往那里靠 */
    T_SHARP = 60, T_BOX = 80, T_LATE = 150, T_REST = 1000, T_RANGE = 5000, T_BACK = 60, T_PULL = 150, T_THERE = 250, T_HEAD = 150, /* 平滑的时间常数 */
    BEAT = 80,                  /* 隔这么久记一次估距说的位置，看它走得匀不匀 */
    LEAD = 200,                 /* 看到的框总是晚的：识别要时间，平滑也要时间。按它变得多快，往前估这么久 */
};
enum { FACES = 0x2004, BODIES = 0x2005, LOOKING = 1, WOBBLING = 2, SWEEPING = 3, LOCKED = 4 }; /* af_area、af_state 的取值 */
enum { INFINITY_AT = 1, NEAREST_AT = 10, MOVIE = 0xA6 };    /* lens_range 的编号；stock_imaging 里的“录像档位” */
enum { UNIT = 1 << 16, WHOLE = 1024 };                      /* 框的一格；下面的比例都是千分之几（1/1024） */
enum { ZONE = 584, ZONES = 74, WHERE = 0x214, GOAL = 0x220 }; /* stock_af_zones：一个区域几个字节，几个区域；估距的结果，算出来的镜头位置 */
enum { STEP = 1 << 10, NONE_OFF = 8 * STEP };               /* 估距的结果，Q10：8 是正好，大了要往远处走，小了往近处；0 是没有答案 */
enum { OFF = STEP * 3 / 4 };                                /* 差这么多才算没对上 */
enum { BIAS = STEP * 2, SCATTER = STEP * 5 / 4 };           /* 画面清楚的时候，它平均偏了这么多，或者每次差这么多，就不信它 */
enum { UNPROVEN = STEP * 3 / 2, CHECK = 24 };               /* 开始时就当它每次差这么多：准的话，对上几次就信了；核对它时，平滑的时间常数，帧 */
enum { APART = STEP * 3 / 2 };                              /* 和平常差这么多，也可能是真的糊着，不能就这么记成它偏 */
enum { GONE = STEP * 2 };                                   /* 只剩身体时，差这么多才照它起步：说话时人会晃两三厘米，长焦大光圈就差出一格去 */
enum { ERRATIC = 6, WILD = 12 };                            /* 它接连说的位置走得不匀，差这么多个焦深，就不照它起步；正在跟的，差到这么多就停下 */
enum { NO_PEAK = -0x800000 };                                /* stock_af_peaks：还没有 */
enum { PEOPLE = 5, FACE = 4, HEAD = 5, BODY = 6, MISSED = 15 };     /* stock_people：几个人；他的脸、头、身体是第几个，到了 15 就是这一帧没有认出来 */
enum { SAME = 1 << 12 };                                    /* 头框折算成脸，Q12：一样大 */
enum { OF_FACE, OF_HEAD, AS_IT_IS };                        /* 框是哪里来的：脸；人头折算的；人头原来的样子，还没有和脸比过大小 */
enum { STEEP = 700 };                                       /* 0.1 度。镜头抬起、低下这么多，相机是横是竖就说不准了 */
enum { FALL_LEAST = 102 };                                  /* 清晰度至少掉一成，才像是人动了 */
enum { FALL_STEP = 92, FALL_MOST = 307 };                   /* 没有估距时，要走的每多一个焦深，还要再多掉 9%，最多要求掉三成 */
enum { STRICT_STEP = 150, STRICT_MOST = 717, TURNED_BOX = 65 }; /* 也可能只是转头、低头，或者来的是另一个人，要求得更严：15%，七成。框小到最近最大时的 65% 以下，就不会是转头 */
enum { FALL_DEEP = 614, TURN = 72 };                        /* 掉了六成就不看比值；比值要变 7% 以上 */
enum { BLURRED = 45 };                                      /* 清晰度不到最清楚时的百分之几，算是糊着 */
enum { ONCE = 8, BACKLOG = 40 };                            /* 一帧最多加几个焦深；最多欠着几个 */
enum { BEFORE = 3 };                                        /* 镜头动了以后，第几帧的清晰度才看得出来 */

typedef struct {
    int32_t todo;                       /* 微动的中心还要多走多少，Q8。放在最前面，测试要看 */
    uint32_t when, boot, each;          /* 上一帧的时刻、那是第几次开机；一帧有多久，毫秒 */
    int32_t focal;                      /* 认识这张脸时的焦距 */
    uint32_t frames;                    /* 认识这张脸以后、或者这一段里的帧数 */
    int32_t seen, head;                 /* 最后一次认出来时框的大小，Q16；头框要乘多少才和脸一样大，Q12，0 是还不知道 */
    uint32_t blind, age, still;         /* 毫秒：多久没有认出脸来了，看着它多久，框停了多久 */
    uint32_t went, run, doubt;          /* 毫秒：起步多久了；这一段走了多久；到了照比例算出来的地方，却还是糊的，有多久了 */
    uint32_t since, swings;             /* 毫秒：框上次掉头以来；接连掉了几次头 */
    bool known, on, judged;             /* 有一张认识的脸；正在跟；这一段复核过了 */
    bool hazy;                          /* 最后一次认出来时，画面已经糊了 */
    uint8_t source;                     /* 最后一次认出来时，框是哪里来的：OF_FACE 这几个 */
    bool astray;                        /* 又认出他时画面糊着，要先找回来。平常的样子（calm、rest、sharp0）还是以前的 */
    bool wobbles;                       /* 上次放开锁定以后，镜头真的微动过。有的镜头不微动，放开了我们也帮不上 */
    int32_t side;                       /* 变糊时比值往哪边走：1 变大，-1 变小，0 看不出 */
    int32_t box, late;                  /* 框的大小，Q16，下面几行都是：平滑过的；更慢一拍的 */
    int32_t used, calm, box0;           /* 已经折算成移动的；平常的，和 rest 是一对；这一段开始时的 */
    int32_t least, most;                /* 最近几秒，框在多大的范围里来回变 */
    int32_t way, tip, turn, turn2;      /* 正在变大（1）还是变小（-1）；这一路最远到过哪里；上一次、再上一次在哪里掉头 */
    int32_t rest, last, past;           /* 镜头在哪里，从无穷远算起，Q8：平常；上一帧；现在的清晰度是在哪里拍的 */
    int32_t from, best;                 /* 同上：起步的地方；这一段里最清楚的地方 */
    int32_t held;                       /* 同上：最后一次认出来时，欠着的都走完以后在哪里 */
    int32_t at, flight, span;           /* 微动的中心在哪里，从无穷远算起；其中上一帧才下令、镜头还没报上来的；最近的那一头 */
    bool told, suspect, clear;          /* 估距有答案，也信得过；看着不对，锁住了就先放开再看；没有在跟，画面也清楚，可以核对估距 */
    int32_t off, goal, said;            /* 估距说：差几格，Q10；镜头该在哪里，从无穷远算起，Q8；往哪边走，1 近，-1 远，0 正好或者没有答案 */
    uint32_t sure, silent;              /* 毫秒：它一直这么说有多久了；镜头在微动，它却一直没有答案，有多久了 */
    int32_t off0, goal0, scatter;       /* 画面清楚的时候，它也不一定说“正好”：这两个数各自偏了多少；每次和平均差多少 */
    int32_t heard[2], uneven;           /* 它前两次说的位置，从无穷远算起，Q8；接连几次走得多不匀 */
    uint32_t beat;                      /* 毫秒：离上次记下有多久了 */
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

/* 原厂自己在找方向，或者从头扫：镜头在大范围地走，这时不插手。 */
static bool roaming(uint32_t state) { return state == LOOKING || state == SWEEPING; }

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

/* 核对下来，它信得过吗？ */
static bool trusted(void) { return g_follow.scatter <= SCATTER && abs32(g_follow.off0) <= BIAS; }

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

/* 估距接连三次说的位置，该走得匀：人一帧里快不了多少。太暗、没有纹理时它乱说，前后差得很远。刚开始有答案时，先当它是乱的。 */
static void listen(uint32_t dt) {
    Follow *f = &g_follow;
    f->beat += dt;
    if (!f->told) {
        if (f->beat > BEAT * 3u) f->uneven = f->depth * 256 * ERRATIC * 4;
    } else if (f->beat >= BEAT - SAME_FRAME) {
        f->uneven = f->uneven / 2 + abs32(f->goal - 2 * f->heard[0] + f->heard[1]) / 2;
        f->heard[1] = f->heard[0], f->heard[0] = f->goal;
        f->beat = 0u;
    }
}

/* 核对它，再看它说往哪边走。at 是镜头现在的位置，从无穷远（far）算起。 */
static void measure(uint32_t dt, int32_t far, int32_t at, uint32_t state) {
    Follow *f = &g_follow;
    int32_t goal, answer = focus_estimate(state, &goal), off = answer - NONE_OFF;
    goal = clamp(goal - far, 0, UINT16_MAX) * 256;
    if (answer && f->clear) check(dt, off, goal, at * 256);
    f->told = answer && trusted();
    f->off = f->told ? off - f->off0 : 0;
    f->goal = goal - f->goal0;
    if (f->known) watch(dt, state);
    listen(dt);
    int32_t way = f->off >= OFF ? -1 : f->off <= -OFF ? 1 : 0;
    f->sure = way && way == f->said ? f->sure + dt : 0u;
    f->silent = f->told ? 0u : state == WOBBLING ? f->silent + dt : f->silent;
    f->said = way;
}

/* 照估距说的，镜头还差多远，Q8。它看的是三帧以前的画面，框从那以后又变了多少，也算上。隔了一阵没认出脸，框就是旧的，改看它说的位置走得多快：
 * 人停住了，就不能再往前估。 */
static int32_t to_goal(int32_t box, int32_t at) {
    Follow *f = &g_follow;
    int32_t since = f->blind >= GAP ? (f->goal - f->there) / T_THERE * (int32_t)f->each * 3 : in_proportion(f->goal, box - f->behind, f->behind);
    return f->goal + since - at * 256;
}

/* 没有估距时，画面真的变糊了吗？清晰度掉了 fall，镜头还差 left 那么远。 */
static bool softer(int32_t fall, int32_t left, bool strict) {
    int32_t step = strict ? STRICT_STEP : FALL_STEP, most = strict ? STRICT_MOST : FALL_MOST;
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

/* 起步：镜头还差 left。不是框变了才起步的，先把 still 清掉，不然框早就停着，下一帧就不跟了。 */
static void start(int32_t box, int32_t at, int32_t left) {
    Follow *f = &g_follow;
    f->suspect = f->astray = false;
    f->on = true;
    f->went = f->doubt = f->stood = 0u;
    f->used = box;
    f->todo = left * 256;
    f->from = at * 256;
    f->first = f->sharp;
    begin(f->calm);
    COUNT_UP(focus_starts);
}

/* 没有在跟：记着平常的样子，等框变了。at 是镜头现在的位置，从无穷远算起。这一帧没有认出来时，dt 是 0：平常的样子不动。 */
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
        if (!softer(fall, left, left < 0 && f->box > f->most / 100 * TURNED_BOX)) return;
    } else {
        int32_t goal = clamp(to_goal(box, at) / 256, -BACKLOG * f->depth, BACKLOG * f->depth);
        uint32_t enough = want > 0 || abs32(f->off) >= APART ? SURE : SURE_SMALLER;
        if (!f->suspect || f->sure < enough || (f->said > 0) != (want > 0)) return;
        if (abs32(goal) * 2 < abs32(left)) return;      /* 框说走了很远，估距说只差一点：多半是转头 */
        left = goal;
    }
    start(box, at, left);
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

/* 他的身体还认得出来吗？ */
static bool body_seen(void) {
    uint32_t who = stock_person;
    return who < PEOPLE && stock_people[who][BODY] < MISSED;
}

/* 旧框也没有了，还接着找吗？身体要认得出，对焦也要还在看他：从看脸换成看身体，原厂要慢三分之一秒。 */
static bool searching(void) {
    Follow *f = &g_follow;
    return (f->on || f->hazy) && f->blind <= GROPE && body_seen() && (stock_af_area == FACES || stock_af_area == BODIES);
}

/* 脸认不出了，只剩身体，不见以前画面就已经糊了：照估距起步。 */
static void grope(int32_t at) {
    Follow *f = &g_follow;
    f->suspect = true;                  /* 锁着就先放开，估距才看得出糊了多少 */
    if (f->told && f->sure >= SURE && abs32(f->off) >= GONE && f->uneven <= f->depth * 256 * ERRATIC) {
        f->still = 0u;
        start(f->box, at, to_goal(f->box, at) / 256);
    }
}

/* 镜头不在最后一次认出他时的地方了：给别的东西带走了。 */
static bool carried(int32_t at) { return abs32(g_follow.held - at * 256) > g_follow.depth * 2 * 256; }

/* 又认出他了，画面却比以前糊得多：镜头给手、给路过的人带走了，或者他换了地方。照以前“框有多大、镜头伸出多少”算出他现在在哪里，直接
 * 过去。估距有答案时，它也得说往这边走；它说正好，就是他本来这样。没有估距时，来的可能是另一个人，脸不一样大，细节也少些，镜头却正好
 * 对着他：照比例差得有多远，画面就该有多糊，对得上才去。sharp 是这一帧的清晰度，没有平滑过。 */
static void find(int32_t at, int32_t sharp) {
    Follow *f = &g_follow;
    bool alone = f->silent >= SILENT;
    int32_t left = (f->rest + in_proportion(f->rest, f->box - f->calm, f->calm)) / 256 - at;
    f->suspect = true;
    if (roaming(stock_af_state)) {                  /* 等它找完，再看还糊不糊 */
        f->age = LEARN;
        return;
    }
    bool blurred = alone ? softer(-gain(f->sharp, f->sharp0), left, true) : f->sharp < f->sharp0 / 10 * 7;
    bool fading = f->sharp < f->sharp2 / 10 * 9;    /* 清晰度平滑过，刚认出他来时还在往下掉：等它掉到底 */
    if ((!blurred && !fading) || abs32(left) <= f->depth * 2 || f->age > LEARN + ASTRAY || (f->told && !f->said)) {
        f->astray = false;
        settle(at);
    } else if (blurred && (f->told ? f->sure >= SURE && (f->said > 0) == (left > 0) : alone)) {
        f->age = LEARN;
        f->still = 0u;
        start(f->box, at, f->told ? to_goal(f->box, at) / 256 : left);
        /* 要是找错了，出发的地方就是最清楚的地方。平滑过的清晰度里还有他不在时的背景，不能高过这一帧的；这时又糊透了，比值往哪边走说不准 */
        f->sharp1 = min32(f->sharp, sharp), f->best = f->from, f->side = 0;
    }
}

/* 在跟的时候，画面比平常、或者比这一段里最清楚时糊。 */
static bool duller(void) { return g_follow.sharp < max32(g_follow.sharp0, g_follow.sharp1) / 10 * 8; }

/* 正在跟：框变多少，就再加多少，从欠着的都走完以后的位置算起。turning 是框现在变得多快。 */
static void follow(uint32_t dt, int32_t at, int32_t turning) {
    Follow *f = &g_follow;
    int32_t box = f->swings ? f->turn / 2 + f->turn2 / 2 : by_now(), slack = f->box / 100; /* 框抖 1% 以内不理会 */
    int32_t used = clamp(f->used, box - slack, box + slack), most = BACKLOG * f->depth * 256, slight = f->depth * 256;
    bool alone = f->silent >= SILENT, blurred = f->sharp < max32(f->sharp0, f->sharp1) / 100 * BLURRED;
    /* 人停住了，框还在变也不管。隔了一阵没认出他的不算：一动不动的可能是背景 */
    if (!alone && f->blind < GAP && f->stood > STOOD && (f->told || (stock_af_state == LOCKED && !f->suspect))) {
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
    f->suspect = duller();      /* 锁定以后估距看不出糊没糊。锁住了却比刚才糊，就放开再看看 */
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

/* 头一次看见他，换了人，或者变焦了。 */
static void meet(int32_t box, int32_t at, int32_t sharp, int32_t mix, bool zoomed) {
    Follow *f = &g_follow;
    int32_t calm = f->calm, rest = f->rest, sharp0 = f->sharp0, mix0 = f->mix0;
    /* 画面比以前糊得多，就先找他在哪里。没有隔一阵就变了的，多半是另一个人，脸不一定一样大：估距信得过才找 */
    f->astray = !zoomed && calm && sharp < sharp0 / 10 * 7 && (trusted() || f->blind >= GAP);
    f->known = true;
    f->on = false;
    f->suspect = f->astray;                 /* 锁着就先放开，估距才看得出糊了多少 */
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
    if (f->astray) f->calm = calm, f->rest = rest, f->sharp0 = sharp0, f->mix0 = mix0;
    COUNT_UP(focus_met);
}

/* 隔了一阵又认出他。这一阵他可能一直在走，框一下子就变了不少：照平均的快慢接着算；停没停住，从头看。
 *   在跟：该到哪里，从不见以前算起；镜头照估距走了的，不能再照框加一遍。隔得久的，走对了没有、哪里最清楚，也从头看：以前的地方他已经离开了。
 *   可是没有估距，我们早就放了手，画面却还清楚，那是他停住了，或者原厂自己跟上了：头再怎么动也不跟。
 *   没有在跟：镜头给带走了，画面也糊了，就先找回来。 */
static void resume(int32_t box, int32_t at) {
    Follow *f = &g_follow;
    f->late = box - (box - f->box) / (int32_t)(f->blind + T_BOX) * T_LATE;
    f->box = f->behind = box;
    f->still = f->stood = 0u;
    if (f->on && f->silent >= SILENT && !duller()) {
        settle(at);
    } else if (f->on) {
        f->todo = f->held - at * 256;
        if (f->blind >= CARRIED) f->went = AGAIN, begin(box);
    } else if (f->blind >= CARRIED && f->sharp < f->sharp0 / 10 * 7 && carried(at)) {
        f->astray = true;
        f->age = LEARN;
    }
}

/* 框掉头了吗？退回来 2.5% 以上才算。掉头的地方要记着：那是它来回变的范围；接连掉两次头，就是在晃。 */
static void swing(void) {
    Follow *f = &g_follow;
    int32_t enough = max32(f->box / 40, UNIT);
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

/* 平滑过的框往 box 靠，过去了 dt 毫秒；再看它掉头没有，停了多久。每帧都走，直接展开，省一次调用。 */
static inline __attribute__((always_inline)) void glide(uint32_t dt, int32_t box) {
    Follow *f = &g_follow;
    f->box = toward(f->box, box, dt, T_BOX);
    f->late = toward(f->late, f->box, dt, T_LATE);
    f->behind = toward(f->behind, by_now(), dt, f->each * 3u);
    swing();
    f->still = abs32(f->box - f->late) <= max32(f->box / 83, UNIT / 4) ? f->still + dt : 0u;
}

/* 画面有多清楚，离上次掉头多久，认没认出脸都记着。shown 是镜头报的位置。 */
static void picture(uint32_t dt, int32_t shown, int32_t sharp, int32_t mix) {
    Follow *f = &g_follow;
    f->sharp = toward(f->sharp, sharp, dt, T_SHARP);
    f->sharp2 = toward(f->sharp2, f->sharp, dt, T_SHARP);
    f->mix = toward(f->mix, mix, dt, T_SHARP);
    f->top = max32(f->sharp, toward(f->top, f->sharp, dt, T_RANGE));
    f->past = toward(f->past, f->last, dt, T_SHARP);    /* 清晰度比镜头的位置晚一帧，又同样平滑过 */
    f->last = shown * 256;
    f->since += dt;
}

/* seen 是假：这一帧没有认出来，box 还是以前的。at 是镜头现在的位置，算上了它没来得及报的。 */
static void look(uint32_t dt, int32_t box, bool seen, int32_t at, int32_t sharp, int32_t mix) {
    Follow *f = &g_follow;
    if ((f->age += dt) < LEARN) {   /* 刚认识：取平均，第一帧的读数不能特别算数 */
        int32_t n = (int32_t)++f->frames, calm = f->calm;
        box_from(f->box + (box - f->box) / n);
        if (f->astray) {
            f->calm = calm;
            if (f->told) find(at, sharp);   /* 估距信得过，不用等认熟 */
            return;
        }
        f->rest = at * 256;
        f->sharp0 += (sharp - f->sharp0) / n;
        f->mix0 += (mix - f->mix0) / n;
        return;
    }
    if (!seen) {
        if (f->astray) return;
        bool body = body_seen();
        if (!f->on) wait(0u, at);
        else if (f->silent >= SILENT && f->blind >= GAP) f->todo = 0;   /* 没有估距，只剩旧框：放手，留给原厂 */
        else if (body && f->told && f->uneven > f->depth * 256 * WILD) f->todo = 0;     /* 只剩身体，它又在乱说：先停下 */
        else follow(dt, at, 0);
        if (!f->on && f->hazy && body) grope(at);
        return;
    }
    if (f->blind && f->blind < GAP) glide(f->blind, f->seen);   /* 刚才闪断了一两格：那几格里框没有变，把时间补上 */
    glide(dt, box);
    if (f->on) follow(dt, at, abs32(f->box - f->late));
    else if (f->astray) find(at, sharp);
    else wait(dt, at);
}

/* 一下子变了 15% 以上，不是同一个人。隔了一阵的，每 100 毫秒再放宽 8%，最多按 600 毫秒算：他走着，框也在变。
 * 有人头折算来的，放宽到 25%：认头的网络每秒只出 10 到 12 次结果，人快步走到跟前，两次之间自己就差一成半；人站得远时，差一格又是近一成。
 * 没有折算过的头和脸，本来就不一样大，不放宽。 */
static bool jumped(int32_t box, uint8_t source) {
    uint8_t before = g_follow.source;
    bool rough = (source || before) && (source == AS_IT_IS) == (before == AS_IT_IS);
    int32_t apart = abs32(box - g_follow.seen), most = rough ? 25 : 15;
    return apart > 2 * UNIT && apart / 256 * 100 > g_follow.seen / 256 * (most + min32((int32_t)g_follow.blind, 600) * 8 / 100);
}

/* 人脸框有多大。没有认出脸，或者对焦看的不是脸：0。 */
static int32_t face_box(void) { return stock_af_area == FACES && stock_face_seen ? min32(stock_face_box[2], 511) : 0; }

/* 相机是不是竖着拿。镜头朝着正下、正上时，手一抖原厂算的方向就变，不听它的。 */
bool focus_upright(void) { return (stock_tilt[2] & 1) && abs32(stock_tilt[1]) < STEEP; }

/* 第 h 个头有多大，乘过 75%，和人脸框差不多大，Q16。0 是没有这个头。原厂取的是宽、高里小的，平时就是宽；可是人走到跟前，头顶出了画面，
 * 高给切短了，人越近它越小，照它走会把镜头往远处拉。所以只看宽。相机竖着拿，人是横在画面里的，头的宽就是框的上下。 */
static int32_t head_size(uint32_t h) {
    if (h >= COUNT(stock_head_boxes)) return 0;
    const volatile uint16_t *side = &stock_head_boxes[h][focus_upright() ? 2 : 0];
    return clamp(side[1] - side[0], 0, 511) * (UNIT / 4 * 3);
}

/* 脸有多大，Q16。seen 是假：这一帧没有认出来，框是原厂留着的旧的。
 * 脸认不出、头还认得出时，原厂把框换成人头框，乘过 75%，还是不一定和脸一样大。两样都认得出时比一比，记着头要再乘多少。要学得快：
 * 脸多半是转过去才认不出的，头侧着又比正面宽，早先的比例就不对了。source 是框从哪里来的。 */
static int32_t face_size(uint32_t dt, bool *seen, uint8_t *source) {
    Follow *f = &g_follow;
    int32_t box = face_box() * UNIT;
    uint32_t who = stock_person;
    *seen = box > 0;
    if (!box || who >= PEOPLE) return box;
    const volatile uint8_t *person = stock_people[who];
    uint32_t face = person[FACE];
    int32_t head = head_size(person[HEAD]);
    *seen = face < MISSED || head;
    *source = face < MISSED ? OF_FACE : f->head ? OF_HEAD : AS_IT_IS;
    if (face < MISSED && head) {
        int32_t times = clamp(box / (head / SAME), SAME / 2, SAME * 2);
        f->head = f->head ? toward(f->head, times, dt, T_HEAD) : times;
    }
    return face < MISSED || !head ? box : head / SAME * (f->head ? f->head : SAME);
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
    f->each = dt;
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
    bool seen = false;
    uint8_t source = OF_FACE;
    int32_t box = ours ? face_size(dt, &seen, &source) : 0;
    f->depth = lens[L_DEPTH];
    measure(dt, far, at, state);
    f->clear = false;
    if (roaming(state)) f->todo = 0;
    int32_t sharp = (int32_t)(a << 12), mix = min32((int32_t)((a << 15) / (b ? b : 1u)), 16 << 15) * 32;
    picture(dt, shown, sharp, mix);
    if (!seen) {
        f->blind += dt;
        if ((stock_person >= PEOPLE && f->blind > LOST) || zoomed) f->known = false;    /* 他走了；或者变了焦，以前记的框和镜头对不上了 */
        if (!f->known || (!box && !(ours && searching()))) {
            f->todo = 0;
            f->suspect = false;
            return;
        }
    }
    if (seen && (!f->known || zoomed || jumped(box, source))) {
        meet(box, at, sharp, mix, zoomed);
        f->focal = focal;
    } else {
        if (seen && f->blind >= GAP) resume(box, at);
        look(dt, seen ? box : f->seen, seen, at, sharp, mix);
    }
    f->todo = clamp(f->todo, -at * 256, max32(near - far - at, 0) * 256);
    if (seen) f->seen = box, f->source = source, f->blind = 0u, f->held = at * 256 + f->todo, f->hazy = f->sharp < f->sharp0 / 10 * 8;
}

/* 只开了“对焦记录”时，三个钩子也都在：只记，原厂怎样就怎样。 */
static bool follows(void) { return feature_value(S_FOCUS_FACE) != 0u; }

const uint32_t *focus_state(void) { return (const uint32_t *)(const void *)&g_follow; }

/* 原厂放掉他以后，on 还留着，到再认出人才清：没有人，就不算在跟。 */
uint32_t focus_judged(void) { return follows() ? (uint32_t)g_follow.known | (uint32_t)(g_follow.known && g_follow.on) << 1 | (uint32_t)g_follow.told << 2 : 0u; }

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
    bool valid = fresh();       /* 只问一次：加进去的，和记着的“最清楚的位置”，要么一起移，要么都不动 */
    int32_t wobble = stock_af_wobble, room = min32((int32_t)(stock_lens_step() & 0xFFFFu), INT16_MAX) - wobble;
    int32_t most = ONCE * f->depth, add = valid ? clamp((f->todo + 128) >> 8, -most, most) : 0;
    int32_t up = min32(room, f->span - f->at - wobble), down = min32(room, f->at - wobble);
    f->wobbles = room > 0;
    add = add > 0 ? clamp(add, 0, max32(up - half, 0)) : clamp(add, min32(-down - half, 0), 0);
    f->flight = half + add;
    f->todo -= add * 256;
    if (valid) move_peaks(add);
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
