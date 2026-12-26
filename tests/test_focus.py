"""人脸追焦：每帧都运行真实的原厂对焦过程，台架见 focus.py。镜头、画面和人脸识别的样子是假设的，所以这里检查的是
“该管的时候管得对，不该管的时候和原厂逐帧一样”，不是实机上的效果。"""
import math
import struct
import unittest
from unittest import mock

from unicorn.arm_const import UC_ARM_REG_R0

from tests.camera import SCRATCH, VAR, info
from tests.focus import (ALL, ANSWERS, AWAY, DEPTH_STEP, DEPTH_WHO, FAR, FOCAL, INFINITY, LENS_STEP, LOCKED, MISSED, NEAR, NEAREST, ON_FRAME, ON_LOCK, ON_WOBBLE, SCENES, TOWARD, UPRIGHT, USABLE,
                         Desk, Shot, Tracked, between, both, estimate, film, flickering, focus, now_and_then, path, swaying, until_blurred)
from tests.helpers import camera

ON = {"focus.face": 1}
STATE, HAS_RANGE, MOVIE_DIAL, IS_CONTINUOUS = VAR["af_state"], 0x08AA9558, VAR["imaging"] + 0xA6, 0x065FAA14
COPIED_AV, EDGES, ZOOMING, DEPTH_OF_FOCUS = 0x08B26396, 0x08B26376, 0x08B30E06, 0x0661329A      # 原厂自己抄下来的光圈；它算出来的画面四边；它以为在变焦；一个焦深
FOCAL_TIMES = 0x08B261E8                                 # 焦距的若干倍。镜头说自己对着的有没有这么远，决定从头找时先往哪边
MORE_FRAMES = 0x090C638C                                 # 一格曝光除了本帧，还要多占几帧（0x066F4CA2）。快门不比一帧慢时是 0
STILL = path((0, 2.5))
LONG = dict(focal=85, f_number=1.8, nearest=7950)        # 伸出得更长，行程也更长


def another(bigger):
    """第 3 到 5 秒换了一个人：框一下子大这么多倍，脸上的细节只有六成。"""
    return dict(box=lambda t: bigger if 3 <= t < 5 else 1.0, detail=lambda t: 0.6 if 3 <= t < 5 else 1.0)


def photo_dial(c, filming=False):
    """拨盘在拍照档，选了连续对焦。这时原厂也会每帧对焦，也算“连续对焦”；按录像键就开始录。"""
    c.w8(MOVIE_DIAL, 0)
    c.w8(0x090C633D, 0)
    c.w8(0x090C9472, 2)
    c.w32(0x090C62E0, 5 if filming else 1)


class Bench(unittest.TestCase):
    """台架自己。填错了地方原厂不会报错，只是算得和相机上不一样。"""
    def test_the_stock_reads_what_a_camera_has(self):
        """光圈、画面大小、焦距，看它自己抄下来、算出来的。焦距没有变，就不会当成在变焦。人站着不动，光圈多大都该锁得住：微动的幅度跟着光圈变，清晰度也要跟着变。"""
        for f_number, av in ((1.8, 434), (2.8, 761), (5.6, 1273)):
            s, edges, times, locked = Shot({}, STILL, f_number=f_number), set(), set(), 0
            for _ in range(24 * 6):
                s.frame()
                self.assertEqual((s.c.r16(COPIED_AV), s.c.r8(ZOOMING)), (av, 0), f_number)
                edges.add(struct.unpack("<4H", s.c.read(EDGES, 8)))
                times.add(s.c.r32(FOCAL_TIMES))
                locked += s.c.r8(STATE) == 4
            self.assertEqual(edges, {(0, 0, 0, 0), (10, 3018, 0, 1692)}, "头一次算以前是 0")
            self.assertEqual(times, {50 * 12, 50 * 34})
            self.assertGreater(locked, 24, f_number)

    def test_the_lens_is_where_the_stock_thinks(self):
        """每次要估距，原厂都写明前两格画面是镜头在哪里拍的。微动时，第二格是照幅度推算的，中心的移动只算个大概，差四分之一个焦深以内；锁定时镜头没有动，就在它说的两处的正中。"""
        for fps in (24, 60):
            apart = {7: [], 9: []}

            class Asked(Shot):
                def _ask_depth(self):
                    who, first, second = struct.unpack("<I12x2i", self.uc.mem_read(self.uc.reg_read(UC_ARM_REG_R0), 24))
                    apart[who].append((first - self.past[-3][0], second - self.past[-2][0]) if who == 7 else (first + second - 2 * self.lens, 0))
                    return super()._ask_depth()
            s = Asked({}, STILL, fps=fps).run(6)
            self.assertLess(max(abs(a) for a, _ in apart[7] + apart[9]), 1, fps)
            self.assertLessEqual(max(abs(b) for _, b in apart[7]), s.call(DEPTH_OF_FOCUS) / 4 + 1, fps)

    def test_the_stock_takes_every_estimate(self):
        """答案旁边写着是谁问的，原厂只认自己问的，读过就清成 0。微动时、锁定时都问；刚好换了状态的那一份没有人读。"""
        s, asked, left = Shot({}, STILL), set(), 0
        for _ in range(24 * 6):
            due = s.asked
            s.frame()
            for i, who, there, right in due:
                asked.add(who)
                left += s.c.r32(DEPTH_WHO + 4 * i) > 0
                if who == 9:
                    self.assertEqual(there, right, "锁定时镜头没有动，两格糊得一样，只会说正好")
        self.assertEqual(asked, {7, 9})
        self.assertLessEqual(left, 2)

    def test_a_lens_that_cannot_wobble(self):
        """种类 4（适马一类）：原厂每两帧让它走一步，比走之前和走完以后的两格画面。它以为是在哪里拍的，就要真的是在那里拍的。人站着不动，就停在对的地方。"""
        for fps in (24, 50):
            apart, states = [], set()

            class Asked(Shot):
                def _ask_depth(self):
                    who, up, far, near = struct.unpack("<I8xI2i", self.uc.mem_read(self.uc.reg_read(UC_ARM_REG_R0), 24))
                    if who == 5:
                        before, after = (far, near) if up else (near, far)
                        apart.append(max(abs(before - self.past[-4][0]), abs(after - self.past[-2][0])))
                    return super()._ask_depth()
            s = Asked({}, STILL, fps=fps, kind=4, talk=0)
            for _ in range(3 * fps):
                s.frame()
                states.add(s.c.r8(STATE))
            self.assertGreater(len(apart), 10, fps)
            self.assertLess(max(apart), 1, fps)
            self.assertEqual((states, s.wobbles), ({1, 4}, []), fps)
            self.assertLess(abs(s.path[-1][2]), s.call(DEPTH_OF_FOCUS) / 2, fps)

    def test_what_the_stock_makes_of_a_missed_face(self):
        """脸认不出以后，人脸框里是什么。还有头，换成人头框；只剩身体，旧框留三分之一秒；什么都没有，留一秒半，然后主角也没有了。旧框留着的时候，
        主角的记录里脸和头都是没有，固件就是这样认出旧框的。"""
        for fps in (24, 60):
            for left, kept in (("头身", None), ("身", 1 / 3), ("", 1.5)):
                with self.subTest(left, fps=fps):
                    s, seen = Tracked({}, STILL, fps=fps, sees=between(2, 9, left), head=lambda t: 1.3, jitter=0), []
                    for _ in range(round(5 * fps)):
                        s.frame()
                        person = s.c.r8(VAR["person"])
                        face, head = s.c.read(VAR["people"] + 488 * person + 4, 2) if person < 5 else (255, 255)
                        size = s.c.r16(VAR["heads"] + 24 * head + 4) if head < 15 else None
                        seen.append((s.path[-1][0], s.c.r8(VAR["face_seen"]), s.c.r16(VAR["face_box"] + 4), face < 15, size, person))
                    box = next(b for t, _, b, *_ in seen if t > 1.5)
                    self.assertTrue(all(row[1:4] == (1, box, True) and abs(row[4] - box * 1.3) <= 1 for row in seen if 1 < row[0] < 2), "两样都认得出时，用脸")
                    after = [row for row in seen if row[0] > 2.2]
                    if left == "头身":
                        self.assertTrue(all(row[1:5] == (1, row[4], False, row[4]) and abs(row[2] - box * 1.3) <= 1 for row in after), "换成人头框，大小就是头的记录里那个数")
                        continue
                    old, gone = [row for row in after if row[1]], [row for row in after if not row[1]]
                    self.assertTrue(all(row[2:] == (box, False, None, 0) for row in old))
                    self.assertAlmostEqual(old[-1][0] - next(row[0] for row in seen if row[0] > 2 and not row[3]), kept, delta=0.05)
                    self.assertEqual({row[5] for row in gone}, {0 if left else 255}, "身体还在，主角就还在")

    def test_without_the_neural_network(self):
        """不认头、不认身体时（神经网络关着），主角的记录照样有，旧框也照样留：固件看的还是同一处。"""
        s, seen = Tracked({}, STILL, sees=between(2, 2.5, ""), jitter=0), []
        s.c.w8(0x08AA7A9C, 0)
        for _ in range(24 * 4):
            s.frame()
            seen.append((s.path[-1][0], s.c.r8(VAR["person"]), s.c.r8(VAR["face_seen"]), s.c.r16(VAR["face_box"] + 4), *s.c.read(VAR["people"] + 4, 3)))
        box = seen[-1][3]
        rows = [row[1:] for row in seen if row[0] > 1]
        self.assertEqual(set(rows), {(0, 1, box, 0, 255, 255), (0, 1, box, 255, 255, 255)}, "认得出脸时，和漏认时")
        self.assertAlmostEqual(sum(row[3] == 255 for row in rows) / 24, 0.5, delta=0.1)


class Films(unittest.TestCase):
    """场景见 focus.py，原厂和我们各录几遍，取平均。估距的误差、说话的快慢每一遍都不同，同一个场景能差出十几个百分点，
    所以门槛照几十到几百遍的分布来定：换几遍来录，每一条一百次里至少过得了九十九次，只有写明是挑出来录的除外。"""
    def better(self, scenes, seeds=range(1, 7), **more):
        """scenes：场景，原厂至多有百分之几的时间是清楚的，我们至少有百分之几。"""
        for name, stock_most, ours_least in scenes:
            with self.subTest(name):
                (stock, _), (ours, _) = both(name, seeds, **more)
                self.assertLess(stock, stock_most, "台架里的原厂本来就跟得上，这个测试就没有意义了")
                self.assertGreater(ours, max(ours_least, stock))

    def no_worse(self, names, seeds=range(1, 7), points=2, longer=0.4, **more):
        """清楚的时间至多比原厂少几个百分点；最长连着糊的一段，至多比原厂长几秒。负数是至少要多几个百分点，至少要短几秒。"""
        for name in names:
            with self.subTest(name):
                (stock, stock_blur), (ours, blur) = both(name, seeds, **more)
                self.assertGreaterEqual(ours, stock - points)
                self.assertLessEqual(blur, stock_blur + longer)


class Moving(Films):
    """有人在动。"""
    def test_walking_and_leaning(self):
        self.better((("从 5 米走到 1.5 米", 61, 78), ("从 1.5 米走到 5 米", 25, 66), ("坐着前倾 30 厘米，再靠回去", 75, 81), ("前后晃 20 厘米，两秒一次", 35, 80)))

    def test_walking_up_and_then_looking_down(self):
        """边走边认得出要跟；停下来低头，框变小，细节也少了，却不能当成又走远了。"""
        self.better((("走过来站住，低头 3 秒", 82, 85),))
        self.better((("走过来站住，低头 3 秒", 91, 86),), focal=35, f_number=1.8)

    def test_slowly(self):
        """走得慢，或者走走停停：原厂多半跟得上，我们不能反而更差。走走停停时，连着糊得最久的一段，它约 0.8 秒，我们约 0.4 秒。"""
        self.no_worse(("慢慢走近，3 米到 1.8 米",), points=1, longer=0.2)
        self.no_worse(("走两步停一下，来回",), points=1, longer=-0.2)

    def test_a_long_fast_lens(self):
        """85 毫米 f/1.8：人走同样的路，镜头要走 50 毫米时的三倍远，一个焦深却只有 f/2.8 时的三分之二。原厂几乎一直是糊的，我们也只清楚一半多。"""
        self.better((("慢慢走近，3 米到 1.8 米", 26, 46), ("走两步停一下，来回", 14, 45), ("坐着前倾 30 厘米，再靠回去", 18, 36), ("走过来站住，低头 3 秒", 5, 32)), range(1, 5), **LONG)


class HardToSee(Films):
    """有人在动，画面却不好认：噪点多，没有估距，估距是错的，锁在了糊的地方。"""
    def test_a_noisy_picture(self):
        """糊透以后，清晰度还剩四分之一：光看清晰度，分不出是不是糊了。"""
        self.better((("从 1.5 米走到 5 米", 16, 68), ("坐着前倾 30 厘米，再靠回去", 76, 78), ("走过来站住，低头 3 秒", 82, 83)), floor=0.25)

    def test_without_an_estimate(self):
        """镜头不支持估距，或者画面太暗。"""
        self.better((("从 5 米走到 1.5 米", 71, 84), ("从 1.5 米走到 5 米", 24, 86), ("走过来站住，低头 3 秒", 88, 82)), range(1, 5), depth=None)

    def test_with_a_wrong_estimate(self):
        """估距总是差三格，或者全是乱说：不信它，也跟得上。"""
        for stock_most, ours_least, wrong in ((24, 86, lambda r, off: off - 3), (31, 74, lambda r, off: r.uniform(-7, 7))):
            self.better((("从 1.5 米走到 5 米", stock_most, ours_least),), range(1, 5), depth=wrong)

    def stuck(self, name, seeds, **more):
        """锁定着，画面却是糊的：原厂和我们平均一遍各有几秒。人停下以后多看两秒。"""
        metres, others, _, end = SCENES[name]
        seconds = [0, 0]
        for i, values in enumerate(({}, ON)):
            for seed in seeds:
                s = Shot(values, metres, seed=seed, **{**others, **more})
                for _ in range(round((end + 2) * s.fps)):
                    s.frame()
                    seconds[i] += (s.c.r8(STATE) == 4 and abs(s.path[-1][2]) > s.sharp_at) / s.fps / len(seeds)
        return seconds

    def test_a_calm_picture_locked_out_of_focus_is_released(self):
        """糊透以后清晰度不再变，原厂就一直锁着。有要走的距离时放开。原厂五遍里有一遍会这样，挑的就是这样的三遍。"""
        stock, ours = self.stuck("从 1.5 米走到 5 米", (11, 15, 19), floor=0.25, depth=None)
        self.assertGreater(stock, 2)
        self.assertLess(ours, 0.4)

    def test_locked_on_a_blurred_face(self):
        """人站住低头时，镜头停在差一点的地方就锁住了。锁定时镜头不动，估距看不出糊了多少，要先放开才知道。85 毫米时，原厂两遍里有一遍就这样糊到最后。"""
        stock, ours = self.stuck("走过来站住，低头 3 秒", range(1, 7), **LONG)
        self.assertGreater(stock, 1, "一锁就是六七秒：六遍里至少要有一遍")
        self.assertLess(ours, 0.7)


class Faster(Films):
    """每秒 60 帧：原厂一秒里多看一倍半，多半自己就跟得上。"""
    def test_walking(self):
        """走近时原厂差得不多。往远处走还是跟不上：对着人脸时，估距说该往远处走，它不理会，只靠微动一小步一小步地挪。"""
        self.better((("从 5 米走到 1.5 米", 93, 90), ("从 1.5 米走到 5 米", 73, 90)), fps=60)

    def test_where_the_stock_keeps_up(self):
        self.no_worse(("坐着前倾 30 厘米，再靠回去", "前后晃 8 厘米，每秒一次", "低头 4 秒"), points=4, longer=0.3, fps=60)


class Staying(Films):
    """人没有走，只是框在变，或者画面在变。不能比原厂差。"""
    def test_swaying(self):
        self.no_worse(("前后晃 8 厘米，每秒一次",), points=0)

    def test_heads_and_shadows(self):
        self.no_worse(("站着不动", "坐着说话，头一直在动", "低头 4 秒", "低头 4 秒，脸上很暗", "光线暗了七成，3 秒"), range(1, 4))

    def test_leaning_in_and_talking_on(self):
        """往前倾一下，接着说话、转头，框一直在变。人停住了就不再跟，不然镜头会跟着头来回跑。"""
        self.no_worse(("往前倾一下，接着说话、转头",), points=5, longer=0.8)

    def test_a_noisy_picture(self):
        self.no_worse(("前后晃 8 厘米，每秒一次", "坐着说话，头一直在动", "低头 4 秒", "低头 4 秒，脸上很暗"), range(1, 4), points=3, longer=0.5, floor=0.25)

    def test_a_darker_face_and_an_estimate_gone_wrong(self):
        """人站着不动，从第 4 秒起光线暗了三成半，身后的东西又让估距偏了两格半：原厂大体稳得住，我们不能更差。"""
        for wrong in (-2.5, 2.5):
            found = []
            for values in ({}, ON):
                now = [0]
                s = Shot(values, lambda t: 2, detail=lambda t: 1 - 0.35 * max(0, min(1, (t - 4) / 0.4)), depth=lambda r, off: estimate(r, off + (wrong if now[0] > 4 and abs(off) < 20 else 0)))
                for _ in range(24 * 14):
                    now[0] = s.n / 24
                    s.frame()
                found.append(s.in_focus(4, 14))
            self.assertGreaterEqual(found[1], found[0] - 3, wrong)

    def test_with_a_wrong_estimate(self):
        """这时原厂自己也会被它带偏一点。低头时我们偶尔还会多糊一段。"""
        for wrong in (lambda r, off: off + 3, lambda r, off: r.uniform(-7, 7)):
            self.no_worse(("站着不动", "低头 4 秒"), range(1, 4), points=10, longer=1, depth=wrong)


class Worse(Films):
    """这几种我们不如原厂，多半是人没有走，我们却跟了。写下最多差到哪里，好看出有没有变得更差；哪天改好了，就把上限收紧。"""
    def test_a_hand_over_the_face(self):
        """手挡着脸，框变了，画面也变了：三遍里有一遍会当成人动了，走出去再回来。"""
        self.no_worse(("手挡着脸 2 秒",), points=4, longer=0.7)

    def test_a_wide_and_quick_sway(self):
        """晃得又宽又快：接连掉头时本该停在正中，可是停不稳，还会和人反着走几十微米，清楚的时间平均少七八个百分点。"""
        with mock.patch.dict("tests.focus.SCENES", {"前后晃 15 厘米，0.7 秒一次": swaying(1.7, 0.15, 1 / 0.7)}):
            self.no_worse(("前后晃 15 厘米，0.7 秒一次",), points=11, longer=0.6)

    def test_faster_frames(self):
        """60p 时，手挡着脸，会当成人动了，起步以后再撤回；走过来低头，说着话转头，会多跟一段。平均差几个百分点，最坏的一遍多糊一秒多。"""
        for name, points, longer in (("手挡着脸 2 秒", 7, 0.5), ("往前倾一下，接着说话、转头", 4, 0.8), ("走过来站住，低头 3 秒", 12, 1.3)):
            self.no_worse((name,), points=points, longer=longer, fps=60)


class WorseStill(Films):
    """没有估距，或者镜头又长、光圈又大：也不如原厂，多半差得更多。"""
    def test_without_an_estimate(self):
        """人动了没有，只能看框和清晰度猜，猜错了要走出去才看得出来，再撤回。手挡着脸，每一遍都会这样；往前倾以后接着说话，糊的时候平均多一成。"""
        for name, points, longer in (("手挡着脸 2 秒", 11, 0.75), ("光线暗了七成，3 秒", 5, 0.5), ("往前倾一下，接着说话、转头", 22, 1.3)):
            self.no_worse((name,), points=points, longer=longer, depth=None)

    def test_a_long_fast_lens(self):
        """85 毫米 f/1.8：一个焦深很小，说话时身子前后动几厘米就超出去了。我们跟着起步，又总是晚一点，反而更糊。一百遍里还有一两遍要多糊两秒以上，
        最坏的多了十秒：来回甩过了头，就锁在那里；或者估距还没有核对完人就动了，画面再也没有清楚到能核对，一直只照着框走。所以逐遍来比，六遍里容许一遍例外。"""
        for name, points, longer in (("坐着说话，头一直在动", 17, 2.2), ("往前倾一下，接着说话、转头", 20, 1.3), ("前后晃 8 厘米，每秒一次", 9, 0.9)):
            with self.subTest(name):
                stock, ours = [[film(name, values, seed, **LONG)[:2] for seed in range(1, 7)] for values in ({}, ON)]
                self.assertGreaterEqual(sum(b[0] - a[0] for a, b in zip(stock, ours)) / 6, -points)
                self.assertLessEqual(sorted(b[1] - a[1] for a, b in zip(stock, ours))[-2], longer, "最长连着糊的一段，比原厂多几秒")

    def test_another_person_taken_for_the_same(self):
        """换了人，框只大两成。框会抖，二十遍里有一遍量出来不到一成半，就当成是同一个人走近了；又没有估距，走出去再看一眼才撤回。"""
        with mock.patch.dict("tests.focus.SCENES", {"换了人，框大两成": (STILL, another(1.2), 2, 8)}):
            self.no_worse(("换了人，框大两成",), range(1, 13), points=2.5, longer=0.8, depth=None)

    def test_another_head_taken_for_the_same(self):
        """跟着一个只认得出头的人，一下子换成了站得一样远、头大两成的：差不到两成半，当成是同一个人走近了，镜头跟着跳过去，没有估距时要一两秒才回得来。"""
        metres, others = path((0, 4), (2, 4), (3.5, 2.8)), dict(sees=lambda t, blur: ALL if t < 2 else "头身", head=lambda t: 0.8, box=lambda t: 1.2 if t >= 3.5 else 1.0)
        with mock.patch.dict("tests.focus.SCENES", {"换了人，头大两成": (metres, others, 3.6, 7.5)}):
            self.no_worse(("换了人，头大两成",), range(1, 13), points=38, longer=2, depth=None)


class Hidden(Films):
    """人好好的，脸却时有时无。人脸框由真实的原厂跟踪代码给出，见 focus.py 的 Tracked。"""
    def test_missed_now_and_then(self):
        """每秒有 0.3 秒认不出，只剩身体，或者什么都不剩。往远处走时，再认出来框已经小了两三成，仍是同一个人。"""
        for left, least in (("身", 65), ("", 48)):
            self.better((("从 1.5 米走到 5 米", 32, least),), range(1, 5), sees=now_and_then(left))

    def test_a_head_in_place_of_the_face(self):
        """每秒有 0.3 秒只认得出头，头框折算以后比脸大三成，或者小一成半。"""
        for scene, stock_most, ours_least, size in (("从 1.5 米走到 5 米", 32, 68, 1.3), ("从 5 米走到 1.5 米", 65, 70, 0.85), ("坐着前倾 30 厘米，再靠回去", 84, 79, 1.3)):
            self.better(((scene, stock_most, ours_least),), range(1, 5), sees=now_and_then("头身"), head=lambda t: size)

    def test_missed_and_then_a_head(self):
        """什么都认不出，再认出来时总是头先回来，头框又大三成：两样一起。"""
        self.better((("从 1.5 米走到 5 米", 32, 50),), range(1, 5), sees=now_and_then(""), head=lambda t: 1.3)

    def test_the_top_of_his_head_leaves_the_picture(self):
        """走到跟前站住，脸和头顶都出了画面，只剩半个头：头框给切短，人越近反而越小，不能当成他走远了，把镜头往反方向拉。60p 时原厂自己就跟得上，不能添乱。"""
        self.better((("走到跟前，头顶出了画面", 60, 78),), range(1, 5), depth=None)
        self.no_worse(("走到跟前，头顶出了画面",), range(1, 4), points=3, longer=0.2, fps=60, depth=None)

    def test_the_camera_is_held_upright(self):
        """竖着拍：人横在画面里，头顶出画面，切掉的是框的左右。他走远，头露得越来越多，不能当成一直没有走远。"""
        self.better((("竖着拍，头顶在画面外，转身走开", 10, 75),), range(1, 5), depth=None)

    def test_blurred_beyond_recognition(self):
        """糊到清楚范围的 2.4 倍就什么都认不出。不见以前已经在跟的，照估距跟到底；还没有起步的就帮不上了，一遍好一遍坏，所以多录几遍。"""
        self.better((("从 1.5 米走到 5 米", 25, 50),), range(1, 13), sees=until_blurred(2.4))

    def test_something_in_front_of_him(self):
        """手、或者路过的人挡住了脸，镜头也给带走了。让开以后，原厂自己慢慢找回来，我们直接回到他那里。路过的人慢慢走过时，原厂要多糊大约一秒。"""
        self.better((("另一个人从前面慢慢走过", 76, 78),), range(1, 5))
        self.no_worse(("手挡住脸 1 秒",), range(1, 5), points=-0.5, longer=0.2)
        self.no_worse(("另一个人从前面走过",), range(1, 5), points=1.5, longer=0.4)

    def test_out_of_the_picture_and_back(self):
        """他走出画面两秒，原厂放掉了他，镜头跑到背景上去了。回来以后，直接回到他那里。他不在的时候不去找：对焦看到的是背景，只会跑得更快。"""
        self.better((("走出画面 2 秒，再回到原处", 64, 66),), range(1, 5))


class SomeoneElse(Films):
    """真的换了人。"""
    def test_another_person_in_his_place(self):
        """没有估距。他走了，来的人站得一样远，或者露出后面的人，镜头已经跟到那么远：脸大些或者小些，光线也暗些，镜头却正好对着，不能照前一个人的
        比例去找。"""
        self.no_worse(("换了一个人，脸小两成，细节少一半", "换了一个人，脸大两成，细节少一半", "他走开了，露出后面的人，脸小一成半", "他走开了，露出后面的人，脸大一成半"),
                      range(1, 5), points=1, longer=0.1, depth=None)

    def test_another_person_where_he_stood(self):
        """没有估距。他走了，镜头跟到了身后的背景上；另一个人来站在他原来的地方，脸小一成半。照前一个人的比例去找，差一截就停下，剩下的还要等原厂
        慢慢找，所以不如原厂。写下最多差到哪里。"""
        self.no_worse(("他走开了，另一个人来站在原处，脸小一成半",), points=24, longer=1.5, depth=None)

    def test_who_is_who(self):
        """原厂一直留着他，就还是他；它放掉了他，或者框一下子变得太多，才是另一个人。换来的人近得多，画面糊着，也不能当成他平常就这样。"""
        beside = lambda metres, x, since=0: lambda t: (metres, x, ALL) if t >= since else None
        for why, met, last, kw in (
                ("另一个人从前面走过，又走开了", 1, 2.5, MISSED["另一个人从前面走过"][1]),
                ("他走出画面，旁边还有个更远的人", 2, 4, dict(sees=between(2, 99, ""), others=[beside(4, 60)], front=lambda t: 4 if t >= 2 else None)),
                ("近得多的人走到正中，过一秒半，原厂改认他", 2, None, dict(sees=lambda t, blur: ALL, others=[beside(1.3, 190, 2)], front=lambda t: 1.3 if t >= 3.7 else None)),
                ("一下子换成近得多的人", 2, 1.5, dict(sees=between(2, 99, ""), others=[beside(1.5, 160, 2)], front=lambda t: 1.5 if t >= 2 else None))):
            for seed in (1, 2, 3):
                with self.subTest(why, seed=seed):
                    s = Tracked(ON, STILL, seed=seed, **kw).run(8)
                    self.assertEqual(s.c.diag("focus_met"), met)
                    if last:
                        self.assertLess(abs(s.path[-1][1] - focus(last)), s.sharp_at)


class Flickering(Films):
    """从一开始就一格一格地漏，每次识别有四成的机会什么都认不出。"""
    def test_walking_away_and_swaying(self):
        """原厂一直认不稳他，闪断一下就放掉，马上又认出来：那不是换了人，不然总在从头认识，一次也不会起步。
        有几遍原厂从头到尾没有认下他，那就和它一样，所以多录几遍。"""
        self.better((("从 1.5 米走到 5 米", 30, 35), ("前后晃 20 厘米，两秒一次", 36, 46)), range(1, 13), sees=flickering(0.4))


class HiddenHalfway(Films):
    """跟到一半，脸、头、身体忽然都认不出了。"""
    def test_at_sixty_frames(self):
        """他还在画面里，再走半秒才站住。60p 时估距常常还没有核对过，和镜头不支持时一样，没有它可照：照旧框拉，镜头就按在他刚才的地方，一直到原厂放掉他。"""
        self.no_worse(("走近，半路认不出，1.4 秒", "走近，半路认不出，3 秒"), range(1, 5), points=7, longer=0.4, fps=60)

    def test_without_an_estimate(self):
        """放手以后，原厂的微动要过一会儿才往他那边走，所以还是比它自己跟时差几个百分点。"""
        self.no_worse(("走近，半路认不出，3 秒",), range(1, 7), points=15, longer=1.1, depth=None)

    def test_only_his_body_is_left(self):
        """他转过身去，身体还认得出：旧框没有了，对焦还在看他。没有估距时也一样要放手，不然要按两秒。"""
        self.no_worse(("走近，半路转过身去，3 秒",), range(1, 5), points=6, longer=0.4, fps=60)
        self.no_worse(("走近，半路转过身去，3 秒",), range(1, 7), points=12, longer=0.8, depth=None)

    def test_out_of_the_picture_while_being_followed(self):
        """走着走着走出画面一秒，身后三米的背景清清楚楚，估距说的位置一动不动：那不是他停住了。他一回来，直接回到他那里。"""
        self.better((("走着走着走出画面，1 秒后回来", 51, 80),), range(1, 5))


class OnlyHisBody(Films):
    """人背过身去，或者低着头，只剩身体认得出：照估距接着找。"""
    def test_a_few_steps_with_his_back_turned(self):
        """转过身走三步，再转回来。背着身时原厂也跟，每帧至多一个焦深。"""
        self.better((("转身走三步，再转回来", 74, 76),), range(1, 5))

    def test_walking_with_his_back_turned(self):
        """一直不回头。走开的，要赶在脸刚不见、画面已经糊了的时候起步，一遍好一遍坏，所以多录几遍；走过来的，至少不比原厂差。"""
        self.better((("转身走开，1.5 米到 5 米", 26, 16),), range(1, 9))
        self.no_worse(("低着头走过来",), points=5, longer=0.6)

    def test_behind_a_hand(self):
        """手挡住脸，镜头跟着手走，画面也糊了；手让开以后，对焦看到的又是他，脸却要晚一点才认得出：不等脸，先往回走。"""
        self.better((("手挡住脸 1 秒", 82, 84),), range(1, 5))

    def test_what_it_costs(self):
        """手慢慢挡过来，对焦看到的是手，会更快地跟着手走。灯暗到只剩身体，估距又乱说，会给骗走，等脸又认得出时才回来，比原厂多糊几秒。
        长焦大光圈、每秒有 0.3 秒只剩身体，坐着说话时头晃一下就出了清楚的范围，也会去追。"""
        self.no_worse(("手慢慢挡过来，挡住脸 1 秒",), range(1, 5), points=3, longer=0.7)
        self.no_worse(("灯暗到只剩身体，2 秒",), points=26, longer=3.2)
        self.no_worse(("坐着说话，头一直在动",), points=15, longer=0.8, sees=now_and_then("身"), **LONG)


class HiddenStaying(Films):
    """脸时有时无，人却没有走。不能比原厂差多少。"""
    def test_sitting_and_talking(self):
        """说话、转头、低头，脸时有时无，头框又大三成：从头到尾都是同一个人，画面也不糊。"""
        for name, left in (("坐着说话，头一直在动", "头身"), ("低头 4 秒", "头身"), ("低头 4 秒", "身")):
            for seed in (1, 2, 3):
                with self.subTest(name, left=left, seed=seed):
                    _, blur, s = film(name, ON, seed, sees=now_and_then(left), head=lambda t: 1.3)
                    self.assertEqual(s.c.diag("focus_met"), 1)
                    self.assertLess(blur, 0.4)

    def test_leaning_in_and_talking_on(self):
        """往前倾一下，接着说话、转头：漏认不能让镜头一直跟着头跑下去。没有估距时也是。"""
        self.no_worse(("往前倾一下，接着说话、转头",), range(1, 5), points=7, longer=0.6, sees=now_and_then(""))
        self.no_worse(("往前倾一下，接着说话、转头",), range(1, 5), points=8, longer=0.6, sees=now_and_then(""), depth=None)

    def test_hidden_for_a_while(self):
        """背过身去，或者灯暗到什么都认不出、估距也乱说。"""
        self.no_worse(("转过身去 2 秒", "灯暗到认不出，2 秒"), range(1, 4), points=1, longer=0.2)


class LeaveAlone(unittest.TestCase):
    """不归我们管的时候，镜头每一帧都和原厂在同一个地方。"""
    def same_as_stock(self, metres, seconds, **kw):
        stock, ours = ((Tracked if "sees" in kw else Shot)(v, metres, **kw).run(seconds) for v in ({}, ON))
        self.assertEqual(ours.path, stock.path)
        self.assertEqual(ours.c.diag("focus_moved"), 0)
        return ours

    def test_a_box_alone_starts_nothing(self):
        """框变大变小，画面却一点没有变：人没有动。"""
        for wrong in (1.1, 0.88):
            for seed in (1, 2, 3):
                s = self.same_as_stock(STILL, 6, seed=seed, talk=0, box=lambda t: wrong if 3 < t < 4.5 else 1.0)
                self.assertEqual(s.c.diag("focus_starts"), 0)

    def test_a_box_alone_while_talking(self):
        """说话时清晰度自己就会掉一两成。这时框又恰好变了，看上去就像人动了：锁住的会多放开几次再看，偶尔还会起步，走出去又回来。画面至多糊半秒。"""
        starts = more = 0
        for wrong in (1.1, 0.88):
            for seed in range(1, 7):
                shots, opened = [Shot(v, STILL, seed=seed, box=lambda t: wrong if 3 < t < 4.5 else 1.0) for v in ({}, ON)], [0, 0]
                for _ in range(24 * 8):
                    for i, s in enumerate(shots):
                        locked = s.c.r8(STATE) == 4
                        s.frame()
                        opened[i] += locked and s.c.r8(STATE) != 4
                self.assertLessEqual(shots[1].longest_blur(2, 8), 0.6, (wrong, seed))
                starts, more = starts + shots[1].c.diag("focus_starts"), more + (opened[1] - opened[0]) / 12
        self.assertLessEqual(starts, 2)
        self.assertLessEqual(more, 2.5, "平均每遍多放开几次")

    def test_darkness_alone_starts_nothing(self):
        """画面暗下去，清晰度也会掉，可是框没有变。"""
        self.same_as_stock(STILL, 6, detail=lambda t: 0.5 if t > 3 else 1.0)

    def test_nobody_moves(self):
        for seed in (1, 2, 3):
            self.same_as_stock(STILL, 6, seed=seed)

    def test_nobody_moves_and_the_face_is_missed(self):
        """脸时有时无，头框又比脸大三成：还是同一个人，至多多放开一次锁再看看，镜头一格也不多走。"""
        for left in ("头身", "身", ""):
            for seed in (1, 2, 3):
                with self.subTest(left, seed=seed):
                    s = Tracked(ON, STILL, seed=seed, sees=now_and_then(left), head=lambda t: 1.3).run(8)
                    self.assertEqual((s.c.diag("focus_met"), s.c.diag("focus_starts"), s.c.diag("focus_moved"), s.longest_blur(0, 8)), (1, 0, 0, 0))

    def test_a_head_beside_the_face_changes_nothing(self):
        """脸一直认得出，头框多大都不管，镜头逐帧在同一处。"""
        for metres in (TOWARD, AWAY):
            small, big = (Tracked(ON, metres, sees=lambda t, blur: ALL if t > 0.5 else "脸身", head=lambda t: size).run(5.2) for size in (0.8, 1.3))
            self.assertGreater(small.c.diag("focus_moved"), 0)
            self.assertEqual(small.path, big.path)

    def test_cases_that_are_not_ours(self):
        cases = {
            "没有人脸": dict(face=lambda t: False),
            "只认得出身体": dict(sees=lambda t, blur: "身"),
            "半按着快门，手动对焦，或者关了连续对焦": dict(video=0),
            "拍照档位里的连续对焦": dict(recording=False, prepare=photo_dial),
            "慢动作，传感器每秒 120 帧（台架里，原厂这时只看不动，所以这一项说明不了多少）": dict(fps=120),
            "镜头不报行程": dict(prepare=lambda c: (c.w32(HAS_RANGE, 0), [c.w32(0x0A092458 + 4 * i, v) for i, v in {0: 0xC0000000, 1: 0xC00000C8, 10: 0x3FFFFF37, 11: 0x3FFFFFFF}.items()])),
        }
        for name, kw in cases.items():
            for metres in (TOWARD, AWAY):
                with self.subTest(name):
                    self.same_as_stock(metres, 5, **kw)

    def test_when_the_stock_takes_single_steps(self):
        """原厂不微动，一步一步地走。我们要走的都加在微动里，所以这时不起作用，也不添乱。"""
        for name, kw in {
            "不会微动的镜头": dict(kind=4),
            "不会微动的镜头，每秒 50 帧": dict(kind=4, fps=50),
            "慢动作": dict(fps=120, prepare=lambda c: c.w8(USABLE, 1)),
            "快门比一帧还慢": dict(fps=50, prepare=lambda c: (c.w8(USABLE, 1), c.w16(MORE_FRAMES, 1))),
        }.items():
            for metres in (TOWARD, AWAY):
                with self.subTest(name):
                    s = self.same_as_stock(metres, 5, **kw)
                    self.assertEqual(s.wobbles, [])
                    self.assertGreater(len({at for _, at, _ in s.path}), 15, "原厂没有在走，这一项就没有意义了")

    def test_filming_from_the_photo_dial(self):
        """拍照档位里，原厂不按快门也会连续对焦，也答“正在连续对焦”，所以要另看拨盘。按下录像键就归我们管了。"""
        for filming in (False, True):
            s = Shot(ON, TOWARD, recording=filming, prepare=lambda c: photo_dial(c, filming)).run(5)
            self.assertGreater(len(s.wobbles), 50)
            self.assertEqual((s.call(IS_CONTINUOUS), s.c.diag("focus_moved") > 0), (1, filming))

    def test_another_person_is_met_anew(self):
        """框一下子变了两三成，细节也不一样了：换了人，或者识别从脸换成了整个头。不能当成走近了。没有估距时最容易认错，只大两成的见 WorseStill。"""
        for depth, bigger in ((estimate, 1.2), (estimate, 1.3), (None, 1.3)):
            s = Shot(ON, STILL, depth=depth, **another(bigger)).run(8)
            self.assertEqual((s.c.diag("focus_starts"), s.c.diag("focus_moved")), (0, 0), (depth, bigger))
            self.assertGreater(s.in_focus(2, 8), 99)

    def test_zooming_is_not_walking(self):
        """变焦时框也会变大，画面也会糊一下。原厂自己也看得出在变焦。"""
        for depth in (estimate, None):
            s, seen = Shot(ON, STILL, depth=depth, box=lambda t: 1 + 0.5 * max(0.0, min(1.0, t - 3)), detail=lambda t: 0.6 if 3 < t < 4.5 else 1.0), 0
            for _ in range(24 * 6):
                s.focal = 50 + round(25 * max(0.0, min(1.0, s.n / 24 - 3)))
                s.frame()
                seen += s.c.r8(ZOOMING)
            self.assertEqual((s.c.diag("focus_starts"), s.c.diag("focus_moved")), (0, 0), depth)
            self.assertGreater(seen, 20, depth)


NEARER = dict(box=115, sharp=4500, fine=3600, near=3)           # 走近了：框大了，画面糊了，估距说要往近处走三格
FARTHER = dict(box=80, sharp=4500, fine=3600, near=-3)


class Rules(unittest.TestCase):
    """一条一条的规矩。每一帧的读数由测试直接给，见 focus.py 的 Desk。"""
    def starts(self, first=None, calm=2000, **to):
        """先照 first 平静一会儿，读数再在 0.3 秒里变成 to。起步了几次？"""
        return Desk(**first or {}).feed(calm).feed(300, **to).feed(300).count("starts")

    def test_with_an_estimate_everything_must_agree(self):
        for to, way in ((NEARER, 1), (FARTHER, -1)):
            for why, change, starts in (("都对得上", {}, 1), ("框没有变", dict(box=100), 0), ("画面没有变糊", dict(sharp=8000, fine=8000), 0), ("估距说往反方向走", dict(near=-3 * way), 0),
                                        ("估距说差不多正好", dict(near=0.5 * way), 0)):
                with self.subTest(why, way=way):
                    self.assertEqual(self.starts(**{**to, **change}), starts)
            for near, starts in ((0.9, 0), (3, 1)):
                with self.subTest("框说走了很远，估距说只差一点", near=near, way=way):
                    d = Desk().feed(2000).feed(300, **{**to, "box": 125 if way > 0 else 75, "near": 0}).feed(82)
                    self.assertEqual(d.feed(41, near=near * way).feed(250).count("starts"), starts)

    def test_small_changes_are_left_to_the_stock(self):
        """框变得不到 4%，或者不到一格半，或者镜头要走的不到一个焦深：微动自己就跟得上。"""
        for why, first, box, starts in (("够大了", {}, 108, 1), ("人很远，要走的不到一个焦深", dict(lens=INFINITY + 300), 108, 0), ("框很小，只变了一格", dict(box=20), 21, 0), ("框很小，变了两格", dict(box=20), 22, 1)):
            with self.subTest(why):
                self.assertEqual(self.starts(first, box=box, sharp=4500, fine=3600, near=1.6), starts)
        d = Desk().feed(2000).feed(8000, box=125)           # 慢慢地大了四分之一
        self.assertEqual(d.feed(300, box=126, sharp=4500, fine=3600, near=1.6).feed(200).count("starts"), 0)

    def test_one_answer_is_not_enough(self):
        """估距偶尔会错。框变小时又只说差一点，那也可能是转头，要说得更久。"""
        for box, near, frames in ((109, 3, 3), (109, 1.2, 3), (91, -3, 3), (91, -1.2, 5)):
            with self.subTest(box=box, near=near):
                d = Desk().feed(2000).feed(300, **{**NEARER, "box": box, "near": 0})
                d.now["near"] = near
                for k in range(1, frames + 1):
                    d.frame()
                    self.assertEqual(d.count("starts"), int(k == frames), k)

    def test_without_an_estimate_the_picture_must_say_more(self):
        for why, to, starts in (("糊了，两种滤镜掉得不一样多", dict(NEARER, near=None), 1), ("糊了，两种滤镜掉得一样多：也可能是光线", dict(NEARER, near=None, fine=4500), 0),
                                ("糊得很厉害，就不看这个", dict(NEARER, near=None, sharp=1600, fine=1600), 1), ("走得远，却只糊了一点", dict(NEARER, near=None, sharp=6500, fine=5200), 0),
                                ("框变小了：也可能是转头、低头", dict(FARTHER, near=None), 0), ("框变小了，糊得很厉害", dict(FARTHER, near=None, sharp=1500, fine=1200), 1),
                                ("框小得不可能是转头", dict(FARTHER, near=None, box=60), 1)):
            with self.subTest(why):
                self.assertEqual(self.starts(first=dict(near=None), **to), starts)

    def test_a_head_that_moves_all_the_time(self):
        """最近几秒里，框一直在 100 到 118 之间变：再变到 115 不算走近，变到 135 才算。"""
        for box, starts in ((115, 0), (135, 1)):
            d = Desk()
            for _ in range(8):
                d.feed(330, box=118).feed(330, box=100)
            self.assertEqual(d.feed(300, **{**NEARER, "box": box}).feed(300).count("starts"), starts, box)

    def test_a_new_face_is_watched_first(self):
        d = Desk().feed(2000).feed(600, face=0, near=None).feed(41, face=1, box=100, near=3)
        self.assertEqual((d.count("met"), d.row("认识")), (2, 1))
        self.assertEqual(d.feed(290, box=130, sharp=4000, fine=3000).count("starts"), 0, "还不到三分之一秒，不知道它平常的样子")
        self.assertEqual(d.feed(300, box=150).count("starts"), 1)

    def test_a_face_may_be_gone_for_a_moment(self):
        """框没有了，主角也没有了，0.4 秒以内回来的还是他：原厂没有认稳时，闪断一下就会放掉。过了 0.4 秒，下一个就是新的人，哪怕一样大。从最后一次认出来
        算起：认稳了的，旧框留了一秒半才放掉，一放掉就算他走了。"""
        for ms, met in ((380, 1), (450, 2)):
            with self.subTest(ms=ms):
                d = Desk().feed(2000).start(**NEARER)
                self.assertGreater(d.todo, 100)
                self.assertEqual(d.feed(41, face=0).todo, 0, "看不见脸的时候不走")
                self.assertEqual(d.feed(ms - 82, face=0).feed(82, face=1).count("met"), met)
                if met == 1:
                    self.assertEqual((d.row("在跟"), d.count("starts")), (1, 1), "还接着跟")
        d = Desk().feed(2000).start(**NEARER)
        self.assertEqual([d.feed(ms, **to).row("认识") for ms, to in ((1500, dict(seen="")), (41, dict(face=0)))], [1, 0])
        self.assertEqual(d.feed(41, face=1, seen="脸").count("met"), 2)

    def test_the_stock_still_holds_on_to_him(self):
        """框没有了，主角还在（只剩身体）：再久也还是他。"""
        for ms in (380, 5000):
            with self.subTest(ms=ms):
                d = Desk().feed(2000).start(**NEARER)
                self.assertEqual(d.feed(41, face=0, person=0, near=None).todo, 0, "看不见脸，也没有估距：不走")
                self.assertEqual(d.feed(ms - 41).feed(41, face=1).count("met"), 1)
        self.assertEqual(Desk().feed(2000).start(**NEARER).feed(380, face=0, person=0).feed(41, face=1).row("在跟"), 1, "还接着跟")

    def test_only_faces(self):
        for why in ("对焦看的不是脸", "没有认出脸"):
            d = Desk().feed(2000).start(**NEARER)
            if why == "没有认出脸":
                d.now["face"] = 0           # 框的位置和大小还是上一次的
            else:
                d.c.w16(VAR["af_area"], 0x2001)
            for _ in range(12):
                self.assertEqual((d.feed(41).todo, d.row("对焦区域") == "0x2004" and d.row("有人脸框") == 1), (0, False), why)
            self.assertEqual(d.row("认识"), int(why == "对焦看的不是脸"), "框和主角都没有了，才是放掉了他")

    def test_it_stops_when_it_is_not_ours(self):
        """正在跟的时候停了录像、转到了拍照档位、换成手动对焦：马上不插手，哪怕他的脸还认得出，身体还认得出，或者原厂还留着旧框。"""
        for why, change in (("不在录像", lambda c: c.w8(VAR["recording"], 0)), ("手动对焦", lambda c: c.answers.update({IS_CONTINUOUS: 0}))):
            for seen in ("脸头身", "身", ""):
                with self.subTest(why, seen=seen):
                    d = Desk(seen="脸头身").feed(2000).start(**NEARER).feed(200)
                    d.wobble()                      # 真的微动过，才谈得上放开锁
                    self.assertGreater(d.feed(410).todo, 100)
                    change(d.c)
                    d.now["seen"] = seen
                    for _ in range(12):
                        self.assertEqual((d.feed(41).todo, d.lock()), (0, 4), "还欠着的不走了，锁不锁也由原厂定")

    def test_a_jump_is_another_face(self):
        for jump, met in ((1.12, 1), (1.18, 2), (0.88, 1), (0.82, 2)):
            with self.subTest(jump=jump):
                d = Desk().feed(2000).start(**NEARER).feed(200)
                d.now["box"] *= jump
                d.frame()
                self.assertEqual((d.count("met"), d.row("在跟")), (met, int(met == 1)))
                if met == 2:
                    self.assertEqual(d.todo, 0)

    def test_a_head_box_is_rougher(self):
        """头每秒只认 10 到 12 次，人走得快，两次之间就差得多：前后两次有一次是人头折算来的，差到两成半以上才算换了人。脸接着脸，还是一成半。"""
        for before, after, jump, met in (("头", "头", 1.22, 1), ("头", "头", 0.78, 1), ("头", "头", 1.28, 2), ("头", "头", 0.72, 2), ("头", "脸头", 1.22, 1), ("脸头", "头", 1.22, 1), ("脸头", "脸头", 1.22, 2)):
            with self.subTest(before=before, after=after, jump=jump):
                d = Desk(seen="脸头").feed(2000).feed(41, seen=before)
                size = d.now["box"] * jump
                self.assertEqual(d.feed(41, seen=after, head=size, box=size).count("met"), met)
        for after, jump, met in (("头", 1.22, 1), ("头", 0.78, 1), ("脸头", 1.22, 2), ("脸头", 1.1, 1)):
            with self.subTest("还没见过脸", after=after, jump=jump):
                d = Desk(seen="头").feed(2000)
                size = d.now["box"] * jump
                self.assertEqual(d.feed(41, seen=after, head=size, box=size).count("met"), met)

    def test_the_focal_length(self):
        """报的焦距自己会跳一点，长焦跳得更多，差 2% 以内不是变焦。单位是 0.1 毫米。"""
        for at, still, zoomed in ((500, 510, 511), (240, 236, 235), (2000, 2040, 2041)):
            with self.subTest(at=at):
                d = Desk()
                d.c.answers[FOCAL] = at
                d.feed(2000)
                d.c.answers[FOCAL] = still
                self.assertEqual(d.feed(41).count("met"), 1)
                d.c.answers[FOCAL] = zoomed
                self.assertEqual([d.feed(41).count("met") for _ in range(3)], [2, 2, 2])

    def test_nothing_is_owed_while_the_stock_looks_around(self):
        """原厂自己在找方向、在从头扫的时候，不插手，这时认不认得出他都一样。锁定时还欠着，才会放开。"""
        for seen in ("脸", ""):
            for state, owed in ((1, False), (3, False), (4, True), (2, True)):
                with self.subTest(seen=seen, state=state):
                    d = Desk().feed(2000).start(**NEARER)
                    self.assertGreater(d.feed(246, seen=seen).todo, 100)
                    self.assertEqual(d.feed(41, state=state).todo > 100, owed)

    def test_a_steady_error_of_the_estimate_is_taken_off(self):
        """它总是多说一格半：没有人动时记下来，以后减掉。"""
        right = Desk().feed(6000).feed(300, **NEARER).feed(300)
        for error in (1.5, -1.5):
            with self.subTest(error=error):
                self.assertEqual(self.starts(dict(near=error), 6000, **{**NEARER, "near": error}), 0, "它说的和平常一样：没有动")
                self.assertEqual(self.starts(dict(near=error), 6000, **{**NEARER, "near": 2 + error, "box": 110}), 1)
                d = Desk(near=error).feed(6000).feed(300, **{**NEARER, "near": 3 + error}).feed(300)
                self.assertEqual((d.row("信估距"), d.count("starts")), (1, 1))
                self.assertAlmostEqual(d.todo, right.todo, delta=3)

    def test_a_darker_picture_is_soon_the_usual_one(self):
        """光线暗了，清晰度一直只有原来的一半：过几秒就按现在的算，照样核对估距。"""
        for longer, starts in ((1000, 1), (14000, 0)):
            d = Desk().feed(3000).feed(300, sharp=4000, fine=4000).feed(longer, near=1.2)
            self.assertEqual(d.feed(300, box=115, sharp=2400, fine=1900).feed(300).count("starts"), starts, longer)

    def test_an_estimate_that_is_no_good_is_not_believed(self):
        """画面清楚时，它总说差三格，或者每次都不一样。后来对了，就再信。"""
        for error in (3, -3):
            d = Desk(near=error).feed(12000)
            self.assertEqual(d.row("信估距"), 0)
            self.assertEqual(d.feed(6000, near=0).row("信估距"), 1)
        d = Desk()
        for k in range(200):
            d.now["near"] = 2 * (-1) ** k
            d.frame()
        self.assertEqual(d.row("信估距"), 0)

    def test_a_blurred_picture_is_not_an_error_of_the_estimate(self):
        """镜头停在糊的地方，画面不动，估距一直说差三格：那是真的，不能记成它偏。画面还和对准时一样清楚，才是它偏了。"""
        for sharp, believed in ((3000, 1), (8000, 0)):
            d = Desk().feed(3000).feed(41, near=3, sharp=sharp, fine=sharp)
            self.assertEqual(d.feed(9000).row("信估距"), believed, sharp)
        d = Desk().feed(3000).feed(600, face=0, near=None).feed(9000, face=1, near=3, sharp=3000, fine=3000, box=70)
        self.assertEqual((d.count("met"), d.row("信估距")), (2, 1), "刚换来的人还没有对准过")

    def test_a_darker_face_and_a_wrong_estimate(self):
        """人没有动，锁在对的地方，只是光线暗了，估距又说错了：不去放开它。"""
        for near in (1.8, -1.8, 2.5, -2.5):
            with self.subTest(near=near):
                d = Desk().feed(3000).feed(400, sharp=5200, fine=5200, near=near).feed(600)
                d.wobble()
                d.feed(1000, state=4, near=None)
                self.assertEqual((d.todo, d.lock(), d.count("starts")), (0, 4, 0))

    def test_the_chase_ends_when_the_estimate_stands_still(self):
        """走到了，接着说话、转头：框还在变，估距说的位置不变。人没有再走，不跟。"""
        d = Desk().feed(2000).start(**NEARER)
        d.feed(41, lens=2050 + 3 * DEPTH_STEP, near=0, sharp=8000, fine=8000)
        for k in range(6):
            d.feed(250, box=108 if k % 2 == 0 else 122)
        self.assertEqual((d.row("在跟"), d.todo), (0, 0))
        for k in range(8):
            d.feed(250, box=108 if k % 2 == 0 else 122)
            self.assertEqual((d.count("starts"), d.todo), (1, 0))

    def test_the_last_bit(self):
        """跟的时候，估距说还差一个焦深以内的，留给微动；人停住了，收手时才照它说的走完。"""
        d = Desk().feed(2000).start(**NEARER).feed(41, near=1.5).feed(370)
        self.assertEqual(d.row("在跟"), 1)
        self.assertAlmostEqual(d.todo, 1.5 * DEPTH_STEP - 27, delta=15)
        d.feed(600)
        self.assertEqual(d.row("在跟"), 0)
        self.assertAlmostEqual(d.todo, 1.5 * DEPTH_STEP, delta=20)

    def test_a_lock_ends_the_chase_only_if_the_picture_is_clear(self):
        """锁定以后没有估距。画面清楚，就是走到了，头再怎么动也不跟；还糊着，就不能收手，要放开再看。"""
        for sharp, on in ((8000, 0), (3000, 1)):
            with self.subTest(sharp=sharp):
                d = Desk().feed(2000).start(**NEARER)
                d.wobble()
                d.feed(41, state=4, near=None, sharp=sharp, fine=sharp, lens=2050 + 3 * DEPTH_STEP)
                for k in range(4):
                    d.feed(250, box=108 if k % 2 == 0 else 122)
                self.assertEqual(d.row("在跟"), on)
                d.owe(0)
                self.assertEqual(d.lock(), 0 if on else 4)

    def test_walking_slowly_is_still_walking(self):
        """远处的人慢慢走过来，估距说的位置每秒才变三个焦深：框也照着在变，就接着跟。"""
        d = Desk(lens=INFINITY + 300).feed(2000).start(**NEARER)
        for k in range(75):
            went = 80 * k * d.EACH / 1000
            d.now.update(lens=INFINITY + 480 + went, box=115 * (480 + went) / 480, near=0, sharp=8000, fine=8000)
            d.frame()
            self.assertEqual(d.row("在跟"), 1, k)

    def test_what_is_owed_has_limits(self):
        """最多欠 40 个焦深；再多也不出镜头的行程。镜头停在无穷远以外时，不会被拉回来。"""
        for why, lens, to, most in (("估距说得很远", 2050, dict(NEARER, near=7, goal=60000), 27 * 40), ("离最近处只有 50", NEAREST - 50, dict(NEARER, near=7, goal=60000), 50),
                                    ("离无穷远只有 150", INFINITY + 150, dict(FARTHER, near=-7, goal=0), -150)):
            with self.subTest(why):
                d = Desk(lens=lens).feed(2000).start(**to)
                owed = [d.feed(41).todo / most for _ in range(20)]
                self.assertLessEqual(max(owed), 1)
                self.assertGreater(max(owed), 0.75)
        self.assertEqual(Desk(lens=INFINITY - 40).feed(2000).todo, 0)

    def test_going_back_without_an_estimate(self):
        """没有估距时，走了一小段就停下，却比这一段里最清楚的时候糊得多：走过头了，回到最清楚的地方。走了很久的不算：那是人走到以后低了头。
        只糊了一点，两种滤镜又往变清楚的方向变，那是脸上的细节少了。"""
        blurred = dict(sharp=3500, fine=2700)
        for why, ms, more, last, undone in (("一小段", 250, 10, blurred, 1), ("走了很久", 1200, 50, blurred, 0), ("细节少了", 250, 10, dict(sharp=3500, fine=5200), 0), ("只糊了一点", 250, 10, dict(sharp=6000, fine=5000), 0)):
            with self.subTest(why):
                d = Desk(near=None).feed(2000).start(**dict(NEARER, near=None))
                d.moves = True
                d.feed(41).feed(200, sharp=7000, fine=6300, box=118)
                best = d.now["lens"]
                d.feed(ms, box=118 + more, **last).feed(400)
                self.assertEqual(d.count("undone"), undone)
                if undone:
                    self.assertAlmostEqual(d.now["lens"], best, delta=15)
                else:
                    self.assertGreater(d.now["lens"], best + 40)
        for slower, undone in ((8, 0), (0, 1)):                 # 每秒大 12%，后来大 8%：框看着像停了，人还在走
            with self.subTest("走得慢", slower=slower):
                d = Desk(near=None).feed(2000)
                d.moves = True
                d.feed(700, box=108.4, sharp=4500, fine=3600)
                self.assertEqual(d.row("在跟"), 1)
                d.feed(400, box=113.2, sharp=7000, fine=6300).feed(82, box=113.2 + slower * 0.082, **blurred).feed(250, box=113.2 + slower * 0.33)
                self.assertEqual(d.count("undone"), undone)


class Missed(unittest.TestCase):
    """脸漏认了怎么办，一条一条的规矩。原厂会把旧框再留一会儿，也会换成人头框，见 Bench。"""
    def following(self):
        """走近了，正在跟。"""
        return Desk().feed(2000).start(**NEARER).feed(200)

    def back(self, d, **to):
        """又认出他来，框一下子就是现在的大小。"""
        d.now.update(**{**dict(seen="脸", face=1, person=None), **to})
        d.frame()
        return d

    def test_an_old_box_does_not_mean_he_has_stopped(self):
        """认不出来时框一动不动，那是旧的：估距说他还在走，就接着跟。"""
        d = self.following().feed(1400, seen="", lens=2050 + 200)
        self.assertEqual(d.row("在跟"), 1)
        self.assertGreater(d.todo, 100)

    def test_without_an_estimate_an_old_box_is_no_guide(self):
        """没有估距，他又不见了：旧框说的是他刚才在哪里，原厂看着画面，自己在跟。照旧框往回拉，镜头就一直按在糊的地方，所以放手。只是闪断一下的，
        照旧跟。再认出他来，从不见以前接着算。"""
        d = Desk(near=None).feed(2000).start(**dict(NEARER, near=None, sharp=1600, fine=1200)).feed(82)
        goal = d.now["lens"] + d.todo
        self.assertGreater(d.feed(123, seen="").todo, 100)
        for went in (100, 400, 700):
            self.assertEqual({d.feed(41, lens=2050 + went).todo for _ in range(8)}, {0}, went)
        self.assertEqual(d.row("在跟"), 1)
        self.assertAlmostEqual(d.now["lens"] + self.back(d).todo, goal, delta=40)

    def test_looking_ahead_without_the_face(self):
        """估距看的是三帧以前的画面，要往前估一点。脸认不出以后，估多少看它说的位置走得多快，不照不见以前的：他走着走着停住了，掉头了，镜头都不能一直停在
        他前头；还在走，也不能落后太多。只闪断一两帧的，照旧往前估。"""
        for speed, least, most in ((0, -50, 60), (-600, 0, 100), (600, -120, 0)):       # 每秒多少微米
            with self.subTest(speed=speed):
                d = Desk(lens=3000).feed(2000).start(**NEARER).feed(400, box=170)
                d.moves, d.now["seen"], goal = True, "", 3200
                for _ in range(18):
                    goal += speed * d.EACH / 1000
                    d.now.update(near=(goal - d.now["lens"]) / DEPTH_STEP, goal=round(goal))
                    d.frame()
                self.assertTrue(least < d.now["lens"] - goal < most, d.now["lens"] - goal)
        owed = []
        for way in (1, -1):                                                             # 匀速走着，镜头一直差两格：多估三帧，少走留给微动的一个焦深
            d, goal = self.following(), 2500
            d.now["seen"] = ""
            for _ in range(30):
                goal += way * 600 * d.EACH / 1000
                d.now.update(lens=goal - way * 2 * DEPTH_STEP, near=2 * way, goal=round(goal))
                d.frame()
            owed.append(way * d.todo)
        self.assertAlmostEqual(sum(owed) / 2, 2 * DEPTH_STEP + 600 * 3 * d.EACH / 1000 - 27, delta=20)
        d = Desk(lens=3000).feed(2000).start(**NEARER).feed(400, box=170, near=1.5, sharp=3000, fine=2400)
        self.assertGreater(d.feed(123, seen="").todo, 200)

    def test_a_blink_is_nothing(self):
        """闪断一两格，再认出来以后，要走多少，和一直认得出、只是框没有变时一样。"""
        for near, blurred in ((3, {}), (None, dict(sharp=1600, fine=1200))):
            for box in (125, 105):
                for blinks in (1, 2, 3):
                    with self.subTest(near=near, box=box, blinks=blinks):
                        owed = []
                        for seen in ("", "脸"):
                            d = Desk(near=near and 0).feed(2000).start(**{**NEARER, **blurred, "near": near}).feed(287).feed(41 * blinks, seen=seen)
                            d.now.update(seen="脸", box=box)
                            owed.append([d.feed(41).todo for _ in range(6)])
                        self.assertLess(max(abs(a - b) for a, b in zip(*owed)), 4)

    def test_swaying_while_he_flickers(self):
        """慢慢地前后晃，两秒一个来回，一格一格地漏：漏掉的那几格也要算时间，不然会当成晃得很快，镜头就停在正中不跟了。原厂没有认稳，每次都放掉他，也一样。"""
        for near in (0, None):
            for gone in ((1, 5), (1, 2, 5), (1, 2, 4), (1, 2, 3, 5)):                 # 每几格里漏哪几格
                for held in (1, 0):
                    with self.subTest(near=near, gone=gone, held=held):
                        d, lens = Desk(near=near).feed(2000), []
                        d.moves = True
                        for k in range(170):
                            away = 100 * math.sin(math.pi * k * d.EACH / 1000)
                            seen, off = k % gone[-1] not in gone[:-1], 2050 + away - d.now["lens"]
                            d.now.update(box=100 + away / 10 if seen else d.now["box"], seen="脸" if seen else "", face=int(seen or held), sharp=300 + 8000 / (1 + (off / 65) ** 2),
                                         fine=300 + 8000 / (1 + (off / 100) ** 2), near=near if near is None else off / DEPTH_STEP, goal=round(2050 + away))
                            d.frame()
                            lens.append(d.now["lens"])
                        self.assertTrue(180 < max(lens[-49:]) - min(lens[-49:]) < 260, max(lens[-49:]) - min(lens[-49:]))
                        self.assertEqual(d.count("met"), 1)

    def test_a_background_stands_still(self):
        """他走出了画面，对焦看到的是背景：估距说的位置一动不动，那不是他停住了，不收手，也不把背景当成平常的样子。他一回来，镜头就回到他那里。"""
        d = self.following()
        goal = d.now["lens"] + d.todo
        d.feed(82, seen="", lens=1500, near=0, sharp=8000, fine=8000).owe(0)
        self.assertEqual((d.feed(2000).todo, d.row("在跟")), (0, 1))
        self.assertAlmostEqual(d.now["lens"] + self.back(d).todo, goal, delta=60)
        self.assertGreater(d.feed(82).todo, 500, "估距说的还是前几帧的背景，不算他停住了")

    def test_an_unchecked_estimate_gets_its_chance(self):
        """估距还没有核对过，人就走了：跟的时候不核对，头又一直在动，就一直跟着，一直不信它。漏认一阵再回来，画面清楚，不跟了，也就核对上了。"""
        for missed, following, believed in ((0, 1, 0), (246, 0, 1)):
            with self.subTest(missed=missed):
                d = Desk(near=None).feed(2000).start(**dict(NEARER, near=None))
                d.now.update(near=0, sharp=8000, fine=8000)
                for k in range(16):
                    d.feed(205, seen="脸", box=108 if k % 2 else 122)
                    if missed:
                        d.feed(missed, seen="")
                self.assertEqual((d.row("在跟"), d.row("信估距")), (following, believed))

    def test_a_clear_picture_after_a_while_means_he_has_stopped(self):
        """没有估距，头又一直在动，光看框就会一直跟下去。漏认的这一阵镜头没有再走，画面却还清楚：他早就停住了，不再跟。画面糊了，才是还在走。
        有估距时不看这个：镜头照它跟得上，画面本来就清楚，他却还在走。"""
        for sharp, following in ((8000, 0), (3000, 1)):
            for then in (dict(seen=""), dict(face=0, person=0)):
                with self.subTest(sharp=sharp, **then):
                    d = Desk(near=None).feed(2000).start(**dict(NEARER, near=None))
                    for k in range(4):
                        d.feed(205, box=108 if k % 2 else 122, sharp=8000, fine=8000)
                    self.assertEqual(d.row("在跟"), 1)
                    self.assertEqual(self.back(d.feed(246, sharp=sharp, fine=sharp, **then), box=118).row("在跟"), following)
        d = self.following().feed(300, sharp=8000, fine=8000)
        self.assertEqual(self.back(d.feed(246, seen="", lens=2150), box=120).row("在跟"), 1)

    def test_only_his_body_is_left(self):
        """脸不见以前画面就已经糊了，身体还认得出：估距看的是他，说得又稳又远，就照它起步。画面清楚时不见的，是转过身去；身体也认不出的，说不定
        已经走出画面，估距看到的是背景；差得不多的，多半是说话时晃了一下：都不跟。"""
        for why, sharp, left, near, starts in (("糊了，还有身体", 4000, "身", 3, 1), ("画面清楚", 7600, "身", 3, 0), ("只糊了一点", 7000, "身", 3, 0), ("糊了，什么都没有", 4000, "", 3, 0), ("只差一格半", 4000, "身", 1.5, 0)):
            with self.subTest(why):
                d = Desk(seen="脸身").feed(3000).feed(164, sharp=sharp, fine=sharp * 3 / 4, near=near)
                self.assertEqual(d.count("starts"), 0, "脸还认得出，框没有变：不起步")
                d.feed(246, seen=left)
                self.assertEqual((d.count("starts"), d.todo > 100), (starts, bool(starts)))
                self.assertEqual(d.row("在跟"), starts, "框早就不变了，那不是他停住了：起步以后接着看")
        d = Desk(seen="脸身").feed(3000).feed(164, sharp=4000, fine=3000, near=0).feed(246, seen="身")
        self.assertEqual([d.feed(41, near=3).count("starts") for _ in range(3)], [0, 0, 1], "估距要接连说上 80 毫秒")

    def test_a_lock_is_opened_to_look_for_him(self):
        """锁着的时候估距看不出糊了多少：画面糊着、只剩身体，就先放开。画面清楚时不见的，照原厂锁着。"""
        for sharp, lock in ((4000, 0), (7600, 4)):
            with self.subTest(sharp=sharp):
                d = Desk(seen="脸身").feed(3000)
                d.wobble()
                d.feed(164, sharp=sharp, fine=sharp * 3 / 4, state=4)
                self.assertEqual((d.feed(82, seen="身").todo, d.lock()), (0, lock))

    def test_an_erratic_estimate_is_not_followed(self):
        """灯暗了，只认得出身体，估距也在乱说：都往近处，一次远一次近。不照它起步；已经起步了才乱说的，先停下，等它说得匀了再走。
        什么都认不出、旧框还在的，照旧跟：多半是走得太快，糊得太厉害，估距也跟着晃。"""
        def erratic(d, frames):
            for k in range(frames):
                d.feed(41, near=(1, 6, 2, 7)[k // 2 % 4])
            return d
        d = erratic(Desk(seen="脸身").feed(3000).feed(82, sharp=4000, fine=3000), 6)
        d.now["seen"] = "身"
        self.assertEqual((erratic(d, 40).count("starts"), d.todo), (0, 0))
        d = Desk(seen="脸身").feed(3000).feed(164, sharp=4000, fine=3000, near=3).feed(246, seen="身")
        self.assertGreater(d.todo, 100)
        self.assertEqual((erratic(d, 12).count("starts"), d.todo), (1, 0))
        self.assertGreater(d.feed(410, near=3).todo, 100)
        d = self.following()
        d.now["seen"] = ""
        self.assertGreater(erratic(d, 12).todo, 50)

    def test_the_first_answers_are_not_enough(self):
        """只剩身体，估距停了一阵才又有答案：头几次说得匀不匀还看不出来，多听一会儿才照它起步。一直有答案的，不用等。"""
        for near, frames in ((3, 2), (None, 4)):
            with self.subTest(near=near):
                d = Desk(seen="脸身").feed(3000).feed(410, sharp=4000, fine=3000, near=near).feed(41, seen="身", near=3)
                waited = 0
                while not d.count("starts"):
                    d.frame()
                    waited += 1
                    self.assertLess(waited, 12)
                self.assertTrue(waited >= frames if near is None else waited <= frames, waited)

    def test_how_long_and_where_he_is_looked_for(self):
        """旧框也没有了，对焦还在看他的身体，就接着跟，最多两秒；从看脸换成看身体，要慢几帧，这时也算。对焦换到了别处，身体也认不出了，或者没有估距，马上停。"""
        for why, area, left, near, found in (("看着他的身体", 0x2005, "身", 3, True), ("还没有换过来", 0x2004, "身", 3, True), ("看着整个画面", 0x2001, "身", 3, False),
                                             ("身体也认不出", 0x2005, "", 3, False), ("没有估距", 0x2005, "身", None, False)):
            with self.subTest(why):
                d = self.following() if near else Desk(near=None).feed(2000).start(**dict(NEARER, near=None, sharp=1600, fine=1200)).feed(200, seen="身")
                d.c.w16(VAR["af_area"], area)
                self.assertEqual(d.feed(41, face=0, person=0, seen=left).todo > 100, found)
        d = self.following()
        d.c.w16(VAR["af_area"], 0x2005)
        self.assertGreater(d.feed(1900, face=0, person=0, seen="身", lens=2050 + 270).todo, 100)
        self.assertEqual(d.feed(164).todo, 0)
        d = self.following()
        d.c.w16(VAR["af_area"], 0x2005)
        self.assertEqual(d.feed(41, face=0, person=255, seen="身").todo, 0, "原厂放掉了他，就没有哪个是他的身体")

    def test_he_may_have_walked_on_meanwhile(self):
        """隔得越久，框变得越多仍是同一个人：每 100 毫秒再放宽 8%，到 600 毫秒为止。"""
        for missed, bigger, met in ((0, 1.18, 2), (287, 1.33, 1), (287, 1.42, 2), (287, 0.68, 1), (287, 0.58, 2), (656, 1.58, 1), (1394, 1.58, 1), (1394, 1.68, 2)):
            with self.subTest(missed=missed, bigger=bigger):
                d = self.following()
                if missed:
                    d.feed(missed, seen="")
                self.assertEqual(self.back(d, box=115 * bigger).count("met"), met)

    def test_what_the_estimate_already_did_is_not_done_twice(self):
        """没认出来的这一阵，镜头照估距走了多少都行；再认出他来，该到的地方是一样的：从不见以前算起，框变了多少就是多少。"""
        goals = []
        for went in (0, 150):
            d = self.following().feed(41, near=None)
            before = d.now["lens"] + d.todo
            self.back(d.feed(287, seen="", lens=2050 + went), box=115 * 1.2)
            goals.append(d.now["lens"] + d.todo)
        self.assertAlmostEqual(goals[0], goals[1], delta=3)
        self.assertGreater(goals[0], before + 100)

    def test_starting_over_after_a_while(self):
        """隔了一阵再认出来，停没停住要从头看。没有估距时，隔得久了他早就走开，不能再拿起步那时、不见以前最清楚的时候来比，回到那里去；只漏认一下的照旧。"""
        d = self.following().feed(328).feed(246, seen="")
        self.assertEqual(self.back(d).feed(205).row("在跟"), 1)
        for why, clear, missed, undone in (("比起步时还糊", 0, 1000, 0), ("比最清楚时糊", 200, 1000, 0), ("比最清楚时糊，只漏认了一下", 200, 246, 1)):
            with self.subTest(why):
                d = Desk(near=None).feed(2000).start(**dict(NEARER, near=None))
                d.moves = True
                d.feed(41).feed(clear + 41, box=118, **dict(sharp=7000, fine=6300) if clear else {})
                self.back(d.feed(missed, seen="", sharp=2500, fine=1900), box=128 if missed < 500 else 160)
                self.assertEqual(d.feed(700).count("undone"), undone)

    def test_the_old_box_does_not_mislead_the_estimate(self):
        """隔了一阵再认出来，框大了三成，镜头照估距快走到了，它说还差两格：往前估多少，也从现在的框算起，不能把这三成再加一遍。"""
        d = self.back(self.following().feed(1025, seen="", lens=2550, near=2, sharp=2000, fine=1500), box=150)
        self.assertLess(max(d.feed(41).todo for _ in range(5)), 2 * DEPTH_STEP + 10)

    def test_he_is_probably_still_walking(self):
        """框一样大了两成，隔得短的，走得就快：再认出他来，往前多估一点。"""
        goals = []
        for missed in (287, 1394):
            d = self.following().feed(41, near=None)
            goals.append(2050 + self.back(d.feed(missed, seen=""), box=115 * 1.2).todo)
        self.assertGreater(goals[0], goals[1] + 50)

    def test_a_short_miss_does_not_carry_the_lens_off(self):
        """只漏认了四分之一秒，镜头挪了五个焦深，画面也糊了：那是原厂自己在微动，不去找。隔了半秒以上，才是给别的东西带走了。"""
        for missed, starts in ((246, 0), (656, 1)):
            with self.subTest(missed=missed):
                d = self.back(Desk(near=None).feed(3000).feed(missed, seen="", lens=2050 - 140, sharp=1600, fine=1200))
                self.assertEqual(d.feed(1000).count("starts"), starts)

    def test_a_blurred_picture_is_not_the_usual_one(self):
        """站着的时候漏认，再认出来他已经走远了，画面也糊了：要起步。原厂放掉了他，又重新认出来的，也一样。"""
        for near in (-3, None):
            for missed, then in ((287, dict(seen="")), (1394, dict(seen="")), (2009, dict(face=0, person=0)), (2009, dict(face=0))):
                with self.subTest(near=near, **then, missed=missed):
                    d = Desk(near=near and 0).feed(2000)
                    self.back(d.feed(missed, sharp=1800, fine=1300, near=near, **then), box=60).feed(1000)
                    self.assertEqual(d.count("starts"), 1)
                    self.assertLess(d.todo, -100)

    def test_the_lens_was_carried_off(self):
        """手挡过来，镜头跟着手走了；手拿开以后，脸还是那么大，画面却糊着：回到他那里。有估距时，它也得说往那边；说正好，就是画面本来这样。"""
        for near, back in ((-6, True), (None, True), (0, False), (6, False)):
            for then in (dict(seen=""), dict(face=0, person=0), dict(face=0)):
                with self.subTest(near=near, **then):
                    d = Desk(near=None if near is None else 0).feed(3000)
                    d.feed(900, **then, lens=2050 + 400).feed(123, sharp=2000, fine=1500, near=near)
                    owed = min(self.back(d).todo for _ in range(25))
                    self.assertEqual((d.count("starts"), owed < -300), (int(back), back))

    def test_another_person_in_focus(self):
        """没有估距。他走了，来的是另一个人，镜头正好对着：站得一样远，或者露出后面的人，镜头已经跟到那么远。脸大些或者小些，细节也少些，不能照前一个人的
        比例去找。照比例差得有多远，画面就该有多糊，对得上才去：差十几个焦深，要掉七成；只差两个多，掉四成多就够。"""
        for why, box, lens, sharp, starts in (("脸小两成", 80, 2050, 4000, 0), ("脸大两成", 120, 2050, 4000, 0), ("糊得很厉害", 80, 2050, 1600, 1),
                                             ("后面的人，脸小一成半", 57, 1717, 4800, 0), ("后面的人，脸大一成半", 77, 1717, 4800, 0), ("他回来了，镜头在后面", 100, 1717, 1600, 1),
                                             ("差两个多焦深，掉了三成多", 100, 2050 - 62, 5200, 0), ("差两个多焦深，掉了五成多", 100, 2050 - 62, 3600, 1)):
            with self.subTest(why):
                d = Desk(near=None).feed(3000).feed(2009, face=0, lens=lens, sharp=sharp, fine=sharp * 0.8 if sharp < 4000 else (sharp + 8000) / 2)
                self.assertEqual(self.back(d, box=box).feed(1000).count("starts"), starts)

    def test_the_picture_takes_a_moment(self):
        """他不在时，对焦看到的背景清清楚楚；刚认出他来，平滑过的清晰度还没有掉到底。这时不能就当画面清楚，不去找了。"""
        d = Desk(near=None).feed(3000).feed(900, seen="", lens=1500, sharp=8000, fine=8000)
        d.now.update(sharp=400, fine=350)
        self.assertEqual(self.back(d).feed(246).count("starts"), 1)
        self.assertGreater(d.todo, 400)

    def test_a_wrong_guess_is_taken_back(self):
        """没有估距。来的是另一个人，站得一样远，脸大些或者小些，还在暗处，就照比例去找了：越走越糊，要回到出发的地方，那里才是最清楚的。"""
        for box in (80, 120):
            with self.subTest(box=box):
                d, lens, went = Desk(near=None).feed(3000).feed(2009, face=0, sharp=1600, fine=1280), 2050, 0
                for _ in range(48):
                    off = d.now["lens"] - 2050
                    self.back(d, box=box, sharp=1600 / (1 + (off / 65) ** 2), fine=1280 / (1 + (off / 100) ** 2))
                    d.now["lens"], lens = lens, lens + d.wobble()                       # 和相机上一样，晚一帧才报出来
                    went = max(went, abs(off))
                self.assertGreater(went, 150)
                self.assertEqual((d.count("starts"), d.count("undone")), (1, 1))
                self.assertAlmostEqual(d.now["lens"], 2050, delta=5)

    def test_a_wrong_guess_is_taken_back_to_the_clearest_place(self):
        """也是另一个人，站得一样远；镜头先给背景带走了，背景清清楚楚。照比例找过去，走过了头：退到路上经过的、更清楚的地方，不是退到出发的地方。刚认出
        他来，平滑过的清晰度里还有背景的，偏高；出发时又糊透了，两种滤镜的比值往哪边走也说不准。"""
        for box, at, detail in ((130, 1500, 1), (80, 2600, 1), (130, 1500, 0.7)):
            with self.subTest(box=box, detail=detail):
                d, lens = Desk(near=None).feed(3000).feed(900, seen="", lens=at, sharp=8000, fine=8000), at
                for _ in range(30):
                    off = d.now["lens"] - 2050
                    self.back(d, box=box, sharp=300 + 8000 * detail / (1 + (off / 65) ** 2), fine=300 + 4000 * (1 + detail) / (1 + (off / 100) ** 2))
                    d.now["lens"], lens = lens, lens + d.wobble()
                self.assertEqual((d.count("starts"), d.count("undone")), (1, 1))
                self.assertLess(abs(d.now["lens"] - 2050), abs(at - 2050) - 200)

    def test_he_is_not_looked_for_during_a_sweep(self):
        """他回来时，原厂正从头扫，或者在找方向：镜头不听我们的，清晰度也一直在变。等它找完，画面清楚就算了，还糊着才去，等了多久都行。"""
        for state in (1, 3):
            for sharp, starts in ((8000, 0), (1200, 1)):
                with self.subTest(state=state, sharp=sharp):
                    d = Desk(near=None).feed(3000).feed(2009, face=0, state=state, lens=2600, sharp=600, fine=500)
                    self.assertEqual((self.back(d).feed(2500, lens=1700).count("starts"), d.todo), (0, 0))
                    self.assertEqual(d.feed(41, state=2, sharp=sharp, fine=sharp * 0.8).feed(400).count("starts"), starts)

    def test_giving_up(self):
        """画面糊着，估距说的方向和照比例算的一直相反：过两秒就算了，现在这样就是平常，不再放开锁。这以后他走近了，照样起步。"""
        for then in (dict(face=0), dict(face=0, person=0)):
            with self.subTest(**then):
                d, opened = Desk().feed(3000).feed(900, **then, lens=2050 + 400).feed(123, sharp=2500, fine=1900, near=6), []
                for _ in range(96):
                    self.back(d).wobble()
                    opened.append(d.lock() == 0)
                self.assertEqual((all(opened[:32]), any(opened[48:]), d.count("starts")), (True, False, 0))
                self.assertEqual(d.feed(1000, near=0).feed(300, box=115, sharp=1200, fine=900, near=3).feed(300).count("starts"), 1)

    def test_nothing_to_look_for(self):
        """他回来了，画面暗了一半，照比例算镜头却就在该在的地方；刚认出来还糊着，马上就清楚了；镜头不在以前的地方，估距却说正好：都不去找，锁也不再放开。"""
        for why, near, lens, sharp, state in (("只是暗了，镜头锁着", 0, 2050, 4000, 4), ("已经清楚了", None, 2450, 8000, 2), ("估距说正好", 0, 2450, 3000, 2)):
            with self.subTest(why):
                d = Desk(near=near).feed(3000)
                d.wobble()
                d.feed(2009, face=0, lens=lens, sharp=3000, fine=2400)
                self.back(d, state=state).feed(123, sharp=sharp, fine=sharp)
                self.assertEqual((d.feed(410, state=4, near=None).lock(), d.count("starts")), (4, 0))

    def test_he_had_just_set_off(self):
        """他刚起步就漏认了一阵，镜头没有动过，或者只挪了一个多焦深：平常的样子照旧留着，再认出来时已经糊了，接着走就要起步。"""
        for lens in (2050, 2050 + 40):
            with self.subTest(lens=lens):
                d = Desk().feed(3000).feed(615, seen="", sharp=4000, fine=3000, near=2, lens=lens)
                self.assertEqual(self.back(d, box=103).feed(164).count("starts"), 0)
                self.assertEqual(d.feed(300, box=112, near=3).feed(200).count("starts"), 1)

    def test_he_came_closer_meanwhile(self):
        """隔了一阵再认出来，镜头挪了五个多焦深，画面只糊了一点：不算给带走，平常的样子照旧留着。框比那时大了，估距也说还差两格，就起步。"""
        d = self.back(Desk().feed(3000).feed(656, seen="", lens=2050 + 150, sharp=6000, fine=5200, near=2), box=115)
        self.assertEqual(d.feed(82).count("starts"), 1)

    def test_too_blurred_to_be_seen(self):
        """他走近了，糊得认不出来，估距这时才说得出还差多少：框早就变了，旧框还在，照样起步。"""
        d = Desk().feed(2000).feed(246, box=115, sharp=4500, fine=3600)
        self.assertEqual(d.count("starts"), 0, "估距还说正好")
        self.assertEqual(d.feed(246, seen="", near=3).count("starts"), 1)

    def test_missed_again_while_looking_for_him(self):
        """正在找他，又漏认了一两帧：锁照旧放开着。"""
        d = Desk().feed(3000).feed(900, face=0, lens=2050 + 400).feed(123, sharp=2500, fine=1900, near=None)
        self.back(d).wobble()
        d.feed(410, state=4).feed(41, seen="")
        self.assertEqual((d.lock(), d.count("starts")), (0, 0))

    def test_found_at_once(self):
        """估距早就核对过，又马上说得出方向：不用等认熟，照它说的过去，不照框和镜头的比例，只是要接连说上 80 毫秒。起步以后就照平常那样跟，他接着走，镜头
        也接着走。"""
        for lens, sharp in ((2050 + 400, 2500), (2050, 4000)):          # 镜头没有给带走，只糊了一半，有估距也照样去
            d = Desk().feed(3000).feed(2009, face=0, lens=lens).feed(123, sharp=sharp, fine=sharp * 0.8, near=-3)
            self.assertEqual(self.back(d, box=80).feed(82).count("starts"), 1, lens)
        d = Desk().feed(3000).feed(2009, face=0, lens=2050 + 400).feed(123, sharp=2500, fine=1900, near=None)
        self.assertEqual([self.back(d, near=-3).count("starts") for _ in range(3)], [0, 0, 1], "头两帧还不算数")
        d = self.back(Desk().feed(3000).feed(2009, face=0, lens=2050 + 400).feed(123, sharp=2500, fine=1900, near=-3)).feed(82)
        self.assertAlmostEqual(d.todo, -3 * DEPTH_STEP, delta=30)
        d.moves = True
        for _ in range(5):
            d.now.update(near=(1950 - d.now["lens"]) / DEPTH_STEP, goal=1950)
            d.frame()
        self.assertLess(d.now["lens"], 2100)

    def test_found_again_and_followed_for_a_while(self):
        """等估距等了半秒才去找他，框早就不变了：那不是他停住了，起步以后还要接着看一阵。"""
        d = Desk().feed(3000).feed(900, face=0, person=0, lens=2050 + 400).feed(123, sharp=2000, fine=1500, near=None)
        self.assertEqual(self.back(d).count("starts"), 0, "估距刚刚还有答案，先等它")
        self.assertEqual(d.start().feed(205).row("在跟"), 1)

    def test_zooming_while_he_is_missed(self):
        """旧框还留着的时候变了焦：以前记的框和镜头对不上了，不再跟；认出他来，从头认识，也不照以前的去找。"""
        d = self.following()
        d.c.answers[FOCAL] = 70
        d.feed(41, seen="")
        self.assertEqual((d.todo, d.row("认识")), (0, 0))
        d.feed(246, seen="")
        self.assertEqual(self.back(d, box=160, sharp=2000, fine=1500, near=None).feed(1000).count("starts"), 1, "只有变焦以前那一次")
        self.assertEqual((d.count("met"), d.row("认识")), (2, 1))

    def test_a_head_is_not_a_face(self):
        """脸认不出，原厂换成人头框，大两成：人没有动。头框自己再变大，才是走近了。"""
        for size in (120, 84):
            with self.subTest(size=size):
                d = self.back(Desk(head=size, seen="脸头").feed(2000), seen="头", box=size).feed(600, sharp=4500, fine=3600, near=3)
                self.assertEqual((d.count("met"), d.count("starts")), (1, 0))
                self.assertEqual(d.feed(300, head=size * 1.15, box=size * 1.15).feed(300).count("starts"), 1)

    def test_how_big_a_head_is_must_be_learned_quickly(self):
        """转过头去，头框比脸框大得越来越多，然后脸才认不出：照最后那几帧的比例折算。头一次看见他的头，哪怕只有一帧，也当场就学会。"""
        for d in (Desk(seen="脸头").feed(3000).feed(300, head=125).feed(164), Desk(head=125).feed(3000).feed(41, seen="脸头")):
            self.back(d, seen="头", box=125).feed(600, sharp=4500, fine=3600, near=3)
            self.assertEqual((d.count("met"), d.count("starts")), (1, 0))

    def test_a_head_box_as_rough_as_the_real_one(self):
        """头框约是脸框的 0.8 倍，和相机上量到的一样；每次认都抖 3.5%，比相机上抖得还厉害。只剩头以后，从头到尾仍是同一个人，近处远处都一样。"""
        for metres, focal in ((path((0, 5), (3, 5), (7, 1.5)), 50), (path((0, 1.5), (3, 1.5), (7, 5)), 35)):
            for seed in (1, 2):
                with self.subTest(focal=focal, seed=seed):
                    s = Tracked(ON, metres, focal=focal, seed=seed, sees=lambda t, blur: ALL if t < 2.5 else "头身", head=lambda t: 0.8, jitter=0.035).run(8)
                    self.assertEqual(s.c.diag("focus_met"), 1)
                    self.assertGreater(s.in_focus(3, 8), 70)

    def test_only_the_width_of_a_head_counts(self):
        """头顶出了画面，头框的高给切短，原厂的框跟着变小：人没有走远。宽在变，才是他在走。相机竖着拿、倒着拿，也一样；镜头朝着
        正下时，相机说的方向不算数。"""
        for wider, near, starts in ((1, -3, 0), (1.15, 3, 1), (0.8, -3, 1)):
            for first in ("脸头", "头"):
                for tilt in ((0, 0, 0), UPRIGHT, (1800, 0, 2), (-900, 0, 3), (900, -850, 1)):
                    with self.subTest(first, wider=wider, tilt=tilt):
                        d = Desk(seen=first, high=160, tilt=tilt).feed(2000).feed(41, seen="头")
                        d.feed(300, head=100 * wider, high=60, box=45, sharp=4500, fine=3600, near=near).feed(300)
                        self.assertEqual((d.count("met"), d.count("starts")), (1, starts))
                        self.assertEqual(d.todo > 100 if near > 0 else d.todo < -100, bool(starts))

    def test_a_head_seen_alone(self):
        """一直背对着：没有和脸比过，头框就照原样用。转过来以后，再认识一次。"""
        d = Desk(seen="头", head=120, box=120).feed(2000)
        self.assertEqual((d.count("met"), d.row("认识")), (1, 1))
        self.assertEqual(d.feed(300, **{**NEARER, "box": 140, "head": 140}).feed(300).count("starts"), 1)
        d = self.back(Desk(seen="头", head=120, box=120).feed(2000), seen="脸头", box=100).feed(500)
        self.assertEqual((d.count("met"), d.count("starts")), (2, 0))

    def test_another_person_while_the_lens_is_locked(self):
        """镜头正锁着，一下子换成近得多的人。估距早就核对过：先放开，再照它说的过去。从来没有核对过，就当他平常这样。"""
        for near, found in ((0, True), (None, False)):
            with self.subTest(near=near):
                d = Desk(near=near).feed(3000)
                d.wobble()
                self.back(d.feed(205, state=4), box=150, sharp=2000, fine=1500)
                self.assertEqual((d.count("met"), d.lock()), (2, 0 if found else 4))
                self.assertEqual(d.feed(82, state=2, near=None).feed(246, near=6 if found else None).count("starts"), int(found))

    def test_odd_readings_of_people(self):
        """主角的序号离谱，就照人脸框本来的样子用，和不知道主角时一样；头的序号离谱，就当没有认出头来。都不到别处去读。脸是第几个都算认出来了，15 以上才不算。"""
        for at, starts in ((9, 1), (14, 1), (15, 0)):
            d = Desk().feed(2000)
            with mock.patch.object(d.c, "write", lambda to, data, write=d.c.write: write(to, bytes((at, 15, 15))[:len(data)] if to == VAR["people"] + 4 else data)):
                d.feed(287).feed(300, **NEARER).feed(300)
            self.assertEqual(d.count("starts"), starts, at)
        d = Desk(person=7)
        d.c.write(VAR["people"] + 488 * 7 + 4, bytes((255, 255)))          # 那里不是人的记录
        self.assertEqual(d.feed(2000).start(**NEARER).count("met"), 1)
        for at in (10, 12, 14, 255):
            with self.subTest(head=at):
                d = self.following()
                d.c.write(VAR["head_boxes"] + 10 * at, struct.pack("<4H", 0, 80, 0, 96))
                with mock.patch.object(d.c, "write", lambda to, data, write=d.c.write: write(to, bytes((15, at)) if to == VAR["people"] + 4 else data)):
                    d.feed(287)
                self.assertEqual(self.back(d, box=115 * 1.33).count("met"), 1, "那几帧算没有认出来")
        for size, met in ((20, 2), (500, 2), (60, 1)):
            d = self.back(Desk(seen="脸头", head=size).feed(2000), seen="头", box=size)
            self.assertEqual(d.count("met"), met, "头和脸差一倍以上，那不是他的头，不能硬折算成一样大")
        for size in (1, 0xFFFF):
            d = Desk(seen="脸头", head=size).feed(2000)
            self.back(d, seen="头", box=min(size, 511)).feed(600)
            self.assertTrue(INFINITY - 2050 <= d.todo <= NEAREST - 2050, size)


class Limits(unittest.TestCase):
    def test_the_lens_is_never_asked_for_more_than_it_can_do(self):
        """每一帧，微动的幅度加上中心的移动，不超过镜头自己报的数。"""
        for step in (12, 60, 200):
            for metres in (TOWARD, AWAY):
                with self.subTest(step=step):
                    s = Shot(ON, metres, step=step).run(6)
                    self.assertGreater(s.c.diag("focus_moved"), 0)
                    self.assertLessEqual(max(wide + abs(shift) for wide, shift in s.wobbles), step)
                    self.assertTrue(all(FAR <= middle <= NEAR for _, middle, _ in s.path))

    def test_odd_readings(self):
        """清晰度是 0、框大得离谱：不出错，不越界。"""
        s = Shot(ON, TOWARD)
        s._sharpness = lambda lens, t: [0, 0] if s.n % 3 else [0xFFFF, 1]
        s._detector = lambda t: (0, 1, 511, 0xFFFF, 240)[s.n // 9 % 5]
        s.run(6)
        self.assertTrue(all(FAR <= middle <= NEAR for _, middle, _ in s.path))


class Hooks(unittest.TestCase):
    """三个接入点，单独看。"""
    def waiting(self, lens=2600):
        """正在跟，还欠着一段没有加进微动。"""
        d = Desk(lens=lens).feed(2000).start(**FARTHER)
        self.assertLess(d.todo, -100)
        return d

    def test_what_is_waiting_goes_into_the_wobble(self):
        d = self.waiting()
        before, first = d.todo, d.wobble(-3)
        self.assertLess(first, -40)
        self.assertEqual(d.todo, before - (first + 3))
        d.owe(1000)
        self.assertEqual([d.wobble(5) for _ in range(6)], [216 + 5] * 4 + [1000 - 216 * 4 + 5, 5], "一帧最多加 8 个焦深")
        d.owe(1000)
        d.c = camera({})
        self.assertEqual(d.wobble(-3), -3, "关着的时候是原厂自己的指令")

    def test_our_part_stops_at_both_ends(self):
        """原厂自己会要求走出它报的行程，由镜头停下来；我们加的那一段，连同微动的幅度，都停在里面。原厂要的照给。"""
        d = self.waiting()
        d.c.w16(VAR["af_wobble"], 10)
        for at, owed, stock_wants, whole in ((NEAREST - 30, 900, 0, 20), (NEAREST - 30, 900, 7, 20), (NEAREST - 30, 900, 50, 50), (NEAREST - 5, 900, 0, 0),
                                             (INFINITY + 30, -900, 0, -20), (INFINITY + 30, -900, -7, -20), (INFINITY + 30, -900, -50, -50), (INFINITY, -900, 0, 0)):
            with self.subTest(at=at, stock_wants=stock_wants):
                d.feed(82, lens=at)         # 上一次下的命令，要过一帧才算走完
                d.owe(owed)
                self.assertEqual(d.wobble(stock_wants), whole)

    def test_what_was_just_ordered_counts(self):
        """上一帧才下令的，镜头还没有报上来，也要算：不然会多欠一次。"""
        d = self.waiting().feed(82, lens=NEAREST - 100)
        d.owe(900)
        went = d.wobble()
        self.assertGreater(went, 50)
        d.frame()
        self.assertLessEqual(d.todo, 100 - went)

    def test_odd_estimates(self):
        """估距的区域号、结果、位置都读到离谱的数：欠着的仍然在行程以内。"""
        d = self.waiting()
        c, at, owed = d.c, info()["symbols"]["g_follow"], set()
        following = c.read(at, info()["sizes"]["g_follow"])
        for lens in (INFINITY + 50, 2000, NEAREST - 50):
            for zone in (0, 73, 200):
                for near in (7.999, 5, 0, -7, -55.99):
                    for goal in (0, 2000, 0x7FFFFFFF, -0x80000000, -1):
                        d.now.update(lens=lens, zone=zone, near=near, goal=goal, state=2)
                        c.write(at, following[:4] + struct.pack("<I", c.now) + following[8:])      # 每次都从同一刻开始；第二个字是上一帧的时刻
                        d.feed(205)
                        self.assertTrue(INFINITY - lens <= d.todo <= NEAREST - lens, (lens, zone, near, goal, d.todo))
                        owed.add(d.todo)
        self.assertGreater(len(owed), 15, "没有真的用上")

    def test_the_zone_the_stock_is_looking_at(self):
        """估距有 74 份，用原厂正在看的那一份。读到离谱的号，就用最后一份，不读到外面去。记录里的号最多 127。"""
        d = Desk().feed(2000)
        for zone, last, noted in ((5, 5, 5), (73, 73, 73), (200, 73, 127)):
            d.feed(41, zone=zone, near=2)
            self.assertEqual((d.row("第几区"), d.row("估距差几格")), (noted, -2))
            d.c.write(VAR["af_zones"] + 584 * last + 0x214, bytes(2))

    def test_the_remembered_peaks_move_along(self):
        """原厂锁定时，镜头回到它记着的“最清楚的位置”。我们把镜头挪走了多少，它们也要挪多少。"""
        none, peaks = 0xFF800000, (2000, 2100, 0xFF800000, 1900, 0xFF800000, 0xFF800000, 0xFF800000, 1)
        d = self.waiting()
        read = lambda: struct.unpack("<8I", d.c.read(VAR["af_peaks"], 32))
        d.c.write(VAR["af_peaks"], struct.pack("<8I", *peaks))
        moved = d.wobble(-3) + 3
        self.assertLess(moved, -40)
        shifted = tuple(p if p == none else p + moved & 0xFFFFFFFF for p in peaks)
        self.assertEqual(read(), shifted)
        d.owe(0)
        self.assertEqual((d.wobble(-3), read()), (-3, shifted), "没有要加的，就什么都不碰")

    def test_a_peak_the_stock_has_just_found(self):
        """它新记下的，是镜头前几帧里报过的一个位置，那以后我们加的也要补上。旧的这时往后挪一格，那几个已经移过了。"""
        for ago, missed in ((0, 10), (1, 10 + 30), (2, 10 + 30 + 40)):
            with self.subTest(ago=ago):
                d = self.waiting()
                read = lambda: list(struct.unpack("<4I", d.c.read(VAR["af_peaks"], 16)))
                d.c.write(VAR["af_peaks"], struct.pack("<8I", 2500, 2400, *[0xFF800000] * 6))
                for lens, added in ((2600, 50), (2640, 40), (2580, 30), (2655, 10)):
                    d.feed(41, lens=lens).owe(added)
                    self.assertEqual(d.wobble(), added)
                self.assertEqual(read()[:2], [2630, 2530])
                new = (2610, 2655, 2580)[ago] + 3                       # 和报的可以差一点
                d.feed(41, lens=2610).c.write(VAR["af_peaks"], struct.pack("<4I", new, *read()[:3]))
                d.owe(7)
                self.assertEqual(d.wobble(), 7)
                self.assertEqual(read()[:3], [new + missed + 7, 2637, 2537])
                d.feed(41, lens=2620).owe(0)
                d.wobble()
                self.assertEqual(read()[:3], [new + missed + 7, 2637, 2537])

    def test_the_lock_opens_once_until_the_lens_wobbles_again(self):
        """有的镜头不用微动，放开了锁定只会从头扫一遍：不能一次次地放。"""
        d = self.waiting().feed(82, sharp=8000, fine=8000)
        for _ in range(2):
            d.wobble()
            d.owe(100)
            self.assertEqual([d.lock() for _ in range(3)], [0, 4, 4])
            d.wobble()
            self.assertEqual(d.lock(), 4, "没有要走的了，画面也清楚")
        d.feed(300, sharp=3000, fine=2600).owe(0)
        self.assertEqual([d.lock() for _ in range(2)], [0, 4], "锁在了糊的地方")
        d.wobble()
        d.owe(100)
        d.c.answers[LOCKED] = 7
        self.assertEqual(d.lock(), 7, "原厂要做别的事")
        d.c.answers.update({LOCKED: 4, LENS_STEP: 0})
        d.wobble()
        self.assertEqual(d.lock(), 4, "镜头说它一帧里一步也走不了")

    def test_nothing_is_carried_over_a_restart(self):
        """关机再开，内存还在。先运行的可能是三个钩子里的任何一个。对焦停的时刻，和这次开机后头一次对焦的时刻，也可能刚好接得上。"""
        for first in ("frame", "lock", "wobble"):
            for fits in (False, True):
                with self.subTest(first, fits=fits):
                    d = self.waiting()
                    d.wobble()
                    d.feed(41).wobble()
                    d.owe(-100)
                    stopped = d.c.now
                    d.c.tick(20000)             # 对焦停了，相机还开着
                    d.c.raw(up=1)
                    d.c.restart(now=stopped + 40 if fits else 3000)
                    d.c.raw(up=1)
                    d.c.answers = dict(ANSWERS)
                    if first == "frame":
                        self.assertEqual(d.c.call_site(ON_FRAME), 1)
                    if first == "lock":
                        self.assertEqual(d.lock(), 4)
                    d.c.w32(VAR["af_peaks"], 2222)
                    self.assertEqual((d.wobble(9), d.c.r32(VAR["af_peaks"])), (9, 2222))
                    d.c.w8(VAR["recording"], 1)
                    d.now.update(box=100, sharp=8000, fine=8000, near=0)
                    self.assertLess(d.feed(2000).start(**FARTHER).wobble(), -40, "这次开机照样用得了")

    def test_nothing_is_carried_over_a_pause(self):
        """对焦停了半秒以上，中间发生了什么不知道：欠着的不算了，脸也重新认识。"""
        d = self.waiting()
        d.wobble()
        d.owe(-100)
        d.c.tick(600)
        self.assertEqual((d.lock(), d.wobble(9)), (4, 9))
        self.assertEqual((d.feed(82).count("met"), d.todo), (2, 0))

    def test_the_same_frame_counts_once(self):
        """同一帧里，原厂可能问两次。"""
        d = self.waiting()
        following = lambda: d.c.read(info()["symbols"]["g_follow"], info()["sizes"]["g_follow"])
        before = following()
        d.c.tick(1)
        self.assertEqual(d.c.call_site(ON_FRAME), 1)
        self.assertEqual(following(), before)
        d.c.tick(4)
        d.c.call_site(ON_FRAME)
        self.assertNotEqual(following(), before)


if __name__ == "__main__":
    unittest.main()
