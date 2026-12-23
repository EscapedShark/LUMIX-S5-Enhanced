"""人脸追焦：每帧都运行真实的原厂对焦过程，台架见 focus.py。镜头、画面和人脸识别的样子是假设的，所以这里检查的是
“该管的时候管得对，不该管的时候和原厂逐帧一样”，不是实机上的效果。"""
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from unicorn.arm_const import UC_ARM_REG_R1

from tests.camera import SCRATCH, VAR, info
from tests.focus import (ANSWERS, AWAY, DEPTH_STEP, FAR, FOCAL, INFINITY, LENS_STEP, LOCKED, NEAR, NEAREST, ON_FRAME, ON_LOCK, ON_WOBBLE, TOWARD, Desk, Shot,
                         both, estimate, path, swaying)
from tests.helpers import camera
from tools import camera as usb
from tools import cli

ON = {"focus.face": 1}
STATE, HAS_RANGE, MOVIE_DIAL, IS_CONTINUOUS = VAR["af_state"], 0x08AA9558, VAR["imaging"] + 0xA6, 0x065FAA14
STILL = path((0, 2.5))


def photo_dial(c, filming=False):
    """拨盘在拍照档，选了连续对焦。这时原厂也会每帧对焦，也算“连续对焦”；按录像键就开始录。"""
    c.w8(MOVIE_DIAL, 0)
    c.w8(0x090C633D, 0)
    c.w8(0x090C9472, 2)
    c.w32(0x090C62E0, 5 if filming else 1)


class Moving(unittest.TestCase):
    """有人在动。场景见 focus.py，原厂和我们各录几遍。"""
    def better(self, scenes, seeds=(1, 2), **more):
        """scenes：场景，原厂至多有百分之几的时间是清楚的，我们至少有百分之几。"""
        for name, stock_most, ours_least in scenes:
            with self.subTest(name):
                (stock, _), (ours, _) = both(name, seeds, **more)
                self.assertLess(stock, stock_most, "台架里的原厂本来就跟得上，这个测试就没有意义了")
                self.assertGreater(ours, ours_least)

    def test_walking_and_leaning(self):
        self.better((("从 5 米走到 1.5 米", 30, 70), ("从 1.5 米走到 5 米", 10, 72), ("慢慢走近，3 米到 1.8 米", 70, 88), ("走两步停一下，来回", 50, 76),
                     ("坐着前倾 30 厘米，再靠回去", 65, 78)), seeds=(1, 2, 3))

    def test_walking_up_and_then_looking_down(self):
        """边走边认得出要跟；停下来低头，框变小，细节也少了，却不能当成又走远了。"""
        self.better((("走过来站住，低头 3 秒", 75, 80),), seeds=(1, 2, 3))

    def test_locked_on_a_blurred_face(self):
        """35 毫米 f/1.8，人站住低头时，镜头停在差一点的地方就锁住了。锁住以后不再估距，要先放开，才知道糊着。"""
        self.better((("走过来站住，低头 3 秒", 80, 82),), seeds=(5,), focal=35, f_number=1.8)

    def test_faster_frames(self):
        self.better((("从 5 米走到 1.5 米", 75, 85), ("从 1.5 米走到 5 米", 10, 82)), fps=60)

    def test_a_noisy_picture(self):
        """糊透以后，清晰度还剩四分之一：光看清晰度，分不出是不是糊了。"""
        self.better((("从 1.5 米走到 5 米", 10, 75), ("坐着前倾 30 厘米，再靠回去", 60, 72), ("走过来站住，低头 3 秒", 75, 78)), floor=0.25)

    def test_without_an_estimate(self):
        """镜头不支持估距，或者画面太暗。"""
        self.better((("从 5 米走到 1.5 米", 30, 74), ("从 1.5 米走到 5 米", 10, 80), ("走过来站住，低头 3 秒", 20, 78)), depth=None)

    def test_with_a_wrong_estimate(self):
        """估距总是差三格，或者全是乱说：不信它，也跟得上。"""
        for wrong in (lambda r, off: off - 3, lambda r, off: r.uniform(-7, 7)):
            self.better((("从 1.5 米走到 5 米", 12, 60),), depth=wrong)

    def test_a_calm_picture_locked_out_of_focus_is_released(self):
        """糊透以后清晰度不再变，原厂就一直锁着。有要走的距离时放开。"""
        stuck = [0, 0]
        for i, values in enumerate(({}, ON)):
            for seed in (1, 2, 3):
                s = Shot(values, TOWARD, seed=seed, depth=None)
                for _ in range(24 * 7):
                    s.frame()
                    stuck[i] += s.c.r8(STATE) == 4 and abs(s.path[-1][2]) > 84
        self.assertGreater(stuck[0], 60)
        self.assertLess(stuck[1], stuck[0] // 4)


class Staying(unittest.TestCase):
    """人没有走，只是框在变，或者画面在变。不能比原厂差。"""
    def no_worse(self, names, seeds=(1, 2), points=3, longer=0.6, **more):
        """清楚的时间至多比原厂少几个百分点；最长连着糊的一段，至多比原厂长几秒。"""
        for name in names:
            with self.subTest(name):
                (stock, stock_blur), (ours, blur) = both(name, seeds, **more)
                self.assertGreaterEqual(ours, stock - points)
                self.assertLessEqual(blur, stock_blur + longer)

    def test_swaying(self):
        self.no_worse(("前后晃 8 厘米，每秒一次", "前后晃 20 厘米，两秒一次"), (1, 2, 3), points=0)

    def test_heads_hands_and_shadows(self):
        self.no_worse(("站着不动", "坐着说话，头一直在动", "低头 4 秒", "低头 4 秒，脸上很暗", "手挡着脸 2 秒", "光线暗了七成，3 秒"), (1, 2, 3))

    def test_a_wide_and_quick_sway(self):
        """晃得又宽又快：接连掉头时不跟着晃，停在正中。"""
        with mock.patch.dict("tests.focus.SCENES", {"前后晃 15 厘米，0.7 秒一次": swaying(1.7, 0.15, 1 / 0.7)}):
            self.no_worse(("前后晃 15 厘米，0.7 秒一次",), (1, 2, 3), points=0)

    def test_leaning_in_and_talking_on(self):
        """往前倾一下，接着说话、转头，框一直在变。人停住了就不再跟，不然镜头会跟着头来回跑。"""
        self.no_worse(("往前倾一下，接着说话、转头",), (1, 2, 3), points=6)
        self.no_worse(("往前倾一下，接着说话、转头",), points=6, fps=60)

    def test_faster_frames(self):
        self.no_worse(("前后晃 8 厘米，每秒一次", "低头 4 秒", "手挡着脸 2 秒"), fps=60, points=4)

    def test_a_noisy_picture(self):
        self.no_worse(("前后晃 8 厘米，每秒一次", "坐着说话，头一直在动", "低头 4 秒", "低头 4 秒，脸上很暗"), points=4, floor=0.25)

    def test_a_darker_face_and_an_estimate_gone_wrong(self):
        """人站着不动，从第 4 秒起光线暗了三成半，身后的东西又让估距偏了两格半：原厂稳得住，我们也要稳得住。"""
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
        """这时原厂自己也会被它带偏：总说该往近处走三格时，低头的 4 秒里原厂也只有八成多是清楚的。我们至多再差一成。"""
        for wrong in (lambda r, off: off + 3, lambda r, off: r.uniform(-7, 7)):
            self.no_worse(("站着不动", "低头 4 秒"), points=12, longer=1, depth=wrong)


class LeaveAlone(unittest.TestCase):
    """不归我们管的时候，镜头每一帧都和原厂在同一个地方。"""
    def same_as_stock(self, metres, seconds, **kw):
        stock, ours = (Shot(v, metres, **kw).run(seconds) for v in ({}, ON))
        self.assertEqual(ours.path, stock.path)
        self.assertEqual(ours.c.diag("focus_moved"), 0)
        return ours

    def test_a_box_alone_starts_nothing(self):
        """框变大变小，画面却没有变糊：人没有动。"""
        for wrong in (1.1, 0.88):
            s = self.same_as_stock(STILL, 6, box=lambda t: wrong if 3 < t < 4.5 else 1.0)
            self.assertEqual(s.c.diag("focus_starts"), 0)

    def test_darkness_alone_starts_nothing(self):
        """画面暗下去，清晰度也会掉，可是框没有变。"""
        self.same_as_stock(STILL, 6, detail=lambda t: 0.5 if t > 3 else 1.0)

    def test_nobody_moves(self):
        for seed in (1, 2, 3):
            self.same_as_stock(STILL, 6, seed=seed)

    def test_cases_that_are_not_ours(self):
        cases = {
            "没有人脸": dict(face=lambda t: False),
            "半按着快门，手动对焦，或者关了连续对焦": dict(video=0),
            "拍照档位里的连续对焦": dict(recording=False, prepare=photo_dial),
            "慢动作，传感器每秒 120 帧（台架里，原厂这时只看不动，所以这一项说明不了多少）": dict(fps=120),
            "镜头不报行程": dict(prepare=lambda c: (c.w32(HAS_RANGE, 0), [c.w32(0x0A092458 + 4 * i, v) for i, v in {0: 0xC0000000, 1: 0xC00000C8, 10: 0x3FFFFF37, 11: 0x3FFFFFFF}.items()])),
        }
        for name, kw in cases.items():
            for metres in (TOWARD, AWAY):
                with self.subTest(name):
                    self.same_as_stock(metres, 5, **kw)

    def test_filming_from_the_photo_dial(self):
        """拍照档位里，原厂不按快门也会连续对焦，也答“正在连续对焦”，所以要另看拨盘。按下录像键就归我们管了。"""
        for filming in (False, True):
            s = Shot(ON, TOWARD, recording=filming, prepare=lambda c: photo_dial(c, filming)).run(5)
            self.assertGreater(len(s.wobbles), 50)
            self.assertEqual((s.call(IS_CONTINUOUS), s.c.diag("focus_moved") > 0), (1, filming))

    def test_another_person_is_met_anew(self):
        """框一下子变了两三成，细节也不一样了：换了人，或者识别从脸换成了整个头。不能当成走近了。没有估距时最容易认错。"""
        for depth in (estimate, None):
            for bigger in (1.2, 1.3):
                s = Shot(ON, STILL, depth=depth, box=lambda t: bigger if 3 <= t < 5 else 1.0, detail=lambda t: 0.6 if 3 <= t < 5 else 1.0).run(8)
                self.assertEqual((s.c.diag("focus_starts"), s.c.diag("focus_moved")), (0, 0), (depth, bigger))
                self.assertGreater(s.in_focus(2, 8), 99)

    def test_zooming_is_not_walking(self):
        """变焦时框也会变大，画面也会糊一下。"""
        for depth in (estimate, None):
            s = Shot(ON, STILL, depth=depth, box=lambda t: 1 + 0.5 * max(0.0, min(1.0, t - 3)), detail=lambda t: 0.6 if 3 < t < 4.5 else 1.0)
            for _ in range(24 * 6):
                s.focal = 50 + round(25 * max(0.0, min(1.0, s.n / 24 - 3)))
                s.frame()
            self.assertEqual((s.c.diag("focus_starts"), s.c.diag("focus_moved")), (0, 0), depth)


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
        for ms, met in ((380, 1), (450, 2)):
            with self.subTest(ms=ms):
                d = Desk().feed(2000).start(**NEARER)
                self.assertGreater(d.todo, 100)
                self.assertEqual(d.feed(41, face=0).todo, 0, "看不见脸的时候不走")
                self.assertEqual(d.feed(ms - 82, face=0).feed(82, face=1).count("met"), met)
                self.assertEqual(d.row("在跟"), int(met == 1))

    def test_only_faces(self):
        for why in ("对焦看的不是脸", "没有认出脸"):
            d = Desk().feed(2000).start(**NEARER)
            if why == "没有认出脸":
                d.now["face"] = 0           # 框的位置和大小还是上一次的
            else:
                d.c.w16(VAR["af_area"], 0x2001)
            self.assertEqual((d.feed(41).todo, d.row("人脸框")), (0, 0), why)
            self.assertEqual(d.feed(500).row("认识"), 0, why)

    def test_a_jump_is_another_face(self):
        for jump, met in ((1.12, 1), (1.18, 2), (0.88, 1), (0.82, 2)):
            with self.subTest(jump=jump):
                d = Desk().feed(2000).start(**NEARER).feed(200)
                d.now["box"] *= jump
                d.frame()
                self.assertEqual((d.count("met"), d.row("在跟")), (met, int(met == 1)))
                if met == 2:
                    self.assertEqual(d.todo, 0)

    def test_the_focal_length(self):
        """报的焦距自己会跳一毫米，长焦跳得更多，那不是变焦。"""
        for at, still, zoomed in ((50, 51, 52), (24, 23, 22), (200, 204, 205)):
            with self.subTest(at=at):
                d = Desk()
                d.c.answers[FOCAL] = at
                d.feed(2000)
                d.c.answers[FOCAL] = still
                self.assertEqual(d.feed(41).count("met"), 1)
                d.c.answers[FOCAL] = zoomed
                self.assertEqual([d.feed(41).count("met") for _ in range(3)], [2, 2, 2])

    def test_nothing_is_owed_while_the_stock_looks_around(self):
        """原厂自己在找方向、在从头扫的时候，不插手。锁定时还欠着，才会放开。"""
        for state, owed in ((1, False), (3, False), (4, True), (2, True)):
            d = Desk().feed(2000).start(**NEARER)
            self.assertGreater(d.todo, 100)
            self.assertEqual(d.feed(41, state=state).todo > 100, owed, state)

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
        """估距有 74 份，用原厂正在看的那一份。读到离谱的号，就用最后一份，不读到外面去。"""
        d = Desk().feed(2000)
        for zone, last in ((5, 5), (73, 73), (200, 73)):
            d.feed(41, zone=zone, near=2)
            self.assertEqual((d.row("第几区"), d.row("估距差几格")), (zone, -2))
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
        frames, before = d.count("frames"), d.todo
        d.c.tick(1)
        self.assertEqual(d.c.call_site(ON_FRAME), 1)
        self.assertEqual((d.count("frames"), d.todo), (frames, before))


class Log(unittest.TestCase):
    def test_frames_are_recorded_while_filming(self):
        s = Shot(ON, TOWARD).run(9)
        rows = usb.focus_frames(s.c.read)
        self.assertEqual(len(rows), 192)
        self.assertEqual({r[0] for r in rows}, {41, 42})
        self.assertEqual([r[1] for r in rows][-1], s.seen)
        before = s.c.r8(STATE)
        s.frame()
        rows = usb.focus_frames(s.c.read)
        self.assertEqual(rows[-1][2], before, "记的是这一帧开始时的状态")
        self.assertTrue(any(r[4] for r in rows))
        self.assertTrue(all(FAR <= r[5] <= NEAR for r in rows))
        self.assertEqual(rows[-1][7:9], tuple(s.c.r32(VAR["af_sharp"] + 4 * i) for i in range(2)))
        self.assertEqual(rows[-1][12], s.c.r8(VAR["af_zone"]))
        moved = sum(abs(r[6]) for r in usb.focus_frames(Shot(ON, TOWARD, seed=2).run(7.9).c.read))
        self.assertGreater(moved, 400)
        text = usb.report(s.c.read)
        self.assertIn("人脸追焦起步次数：1", text)
        self.assertIn(f"镜头：焦距、无穷远和最近的位置、一个焦深、一帧最多走多远：50 毫米，{INFINITY:,} 到 {NEAREST:,}，", text)
        self.assertIn("有人脸框的 192 帧", text)

    def test_the_estimate_is_recorded_even_when_it_is_not_believed(self):
        """头一次上机，最要紧的就是看它准不准。人站着不动、画面清楚时，应当在 0 附近。"""
        for wrong, believed in ((0, True), (3, False), (-3, False)):
            with self.subTest(wrong):
                rows = usb.focus_frames(Shot(ON, STILL, depth=lambda r, off: estimate(r, off) - wrong).run(3).c.read)
                said = [r for r in rows if r[9] != ""]
                self.assertGreater(len(said), 10)
                self.assertAlmostEqual(sum(r[9] for r in said[:4]) / 4, wrong, delta=0.8)        # 后面的，原厂已经照它的走了
                self.assertTrue(all(r[2] == 2 and FAR <= r[10] <= NEAR for r in said))
                self.assertEqual(said[-1][11], believed)

    def test_nothing_is_recorded_otherwise(self):
        c = Shot(ON, TOWARD, recording=False).run(4).c
        self.assertEqual((usb.focus_frames(c.read), c.diag("focus_frames")), ([], 0))
        self.assertGreater(c.diag("focus_moved"), 0, "没有在录也照样跟")
        d = Desk().feed(2000).start(**NEARER)
        d.c.w8(VAR["recording"], 0)
        self.assertGreater(d.wobble(), 0)
        d.feed(41).c.w8(VAR["recording"], 1)
        self.assertEqual(d.feed(41).row("我们加的"), 0, "开录以前加的，不记在第一帧上")
        c = Shot({}, TOWARD).run(4).c
        self.assertEqual(usb.focus_frames(c.read), [])
        self.assertIn("最后 192 帧的对焦：无", usb.report(c.read))

    def test_frames_can_be_saved_for_a_spreadsheet(self):
        c = Shot(ON, TOWARD).run(3).c
        with tempfile.TemporaryDirectory() as d, mock.patch.object(usb, "Link") as link, mock.patch("builtins.print"):
            link.return_value.__enter__.return_value.read = c.read
            self.assertEqual(cli.cmd_cam([f"{d}/a.csv"]), 0)
            lines = (Path(d) / "a.csv").read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual((lines[0], len(lines)), (",".join(usb.FOCUS_COLUMNS), 1 + 71))
        self.assertEqual(lines[-1], ",".join(map(str, usb.focus_frames(c.read)[-1])))


if __name__ == "__main__":
    unittest.main()
