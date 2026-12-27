"""对焦记录：只看不动，记下的每一列都是原厂内存里当时的数，关机、盖掉、写到一半都说得清楚；存成表格、按段的小结；拿记录重算出来的判断和当时一样。
台架见 focuslog.py：认人和对焦都是真实的原厂代码。"""
import copy
import math
import random
import re
import struct
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ
from unicorn.arm_const import UC_ARM_REG_R0

from tests.camera import RIGHT, VAR, info
from tests.focus import ANSWERS, AWAY, FOCAL, NEAREST, ON_FRAME, ON_LOCK, ON_LOG, ON_WOBBLE, STEP, TOWARD, UPRIGHT, Desk, estimate, held_upright, lowered, path, swaying, talking, there_and_back
from tests.focuslog import Take, differences, main, read_back, replay, resumable
from tests.helpers import INDEX, SETTINGS_AT, camera, turn
from tools import camera as usb
from tools import build, cli, focuslog, layout

LOG, BOTH = {"focus.log": 1}, {"focus.face": 1, "focus.log": 1}
STEPS = dict(kind=4, focal=28)                  # 不微动、一步一步走的镜头。28 毫米伸出得少，人要走得更近才糊得开
CLOSER = path((0, 3), (3, 3), (5, 1), (7, 1), (9, 3))
STILL = path((0, 2.5))
HELD = 0x090C6344                               # 2：半按着快门这一类。这时原厂不走连续对焦，也就走不到追焦的三个钩子
WALK = path((0, 4), (4, 4), (6, 2), (9, 2), (11.5, 4.5), (20, 4.5))


def lapsing(t, off): return not 0.3 < t % 1.5 < 0.7


def tilted(upright):
    """相机竖着拿，还是横着拿。"""
    return lambda c: c.write(VAR["tilt"], struct.pack("<3h", *(UPRIGHT if upright else (0, 0, 0))))


def in_menu(c, key, value):
    """在菜单里改一项。录像中改的，录完才生效。"""
    c.w8(VAR["recording"], 0)
    c.w8(SETTINGS_AT + INDEX[key], value)
    c.tick(2000)
    c.raw(up=1)


class Watched(Take):
    """每帧另外从原厂内存里抄一份，和记录比。抄的地方：连续对焦正要看这一帧，下微动的命令前后，原厂答完还锁不锁，这一帧的对焦做完以后。"""
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.copied, self.now = [], {}
        for at, note in ((ON_FRAME, self._looking), (ON_WOBBLE, self._ordering), (ON_WOBBLE + 4, self._ordered), (ON_LOCK + 4, self._locked), (ON_LOG, self._done)):
            self.uc.hook_add(UC_HOOK_CODE, lambda u, at, size, note: note(), user_data=note, begin=at, end=at)

    def _signed(self, at): return struct.unpack("<h", self.c.read(at, 2))[0]

    def _readings(self, ran):
        c = self.c
        zone, state, area = c.r8(0x08B25D2A), c.r8(0x08A94940), c.r16(0x08B30D24)
        off, goal = struct.unpack("<H10xi", c.read(0x08B26450 + 584 * min(zone, 73) + 0x214, 16)) if ran and state in (1, 2) else (0, 0)
        sharp, there = (struct.unpack("<HxxH", c.read(0x08B25850 + 12 * z, 6)) for z in (0, zone))
        steps = dict(stage=c.r8(0x08A94941), usable=int(c.r8(0x090C6311) == 1), fresh=int(c.r8(0x090C7A92) == 1)) if ran else {}
        return dict(ran=int(ran), state=state, zone=zone, area=f"{area:#06x}", lens=c.r32(0x08B25CE4), off=off / 1024 - 8 if off else None, goal=goal if off else None,
                    sharp=sharp[0], fine=sharp[1], there=there, **steps)

    def _looking(self): self.now = self._readings(True)

    def _ordering(self):
        half = self.uc.reg_read(UC_ARM_REG_R0)
        self.now["half"] = half - (half >> 31 << 32)

    def _ordered(self):
        c = self.c
        self.now.update(added=self._signed(0x090C60D4) - self.now["half"], wobble=c.r16(0x08B30E10), near=c.r8(0x090C60D6), narrow=int(c.r16(0x090C60D2) != c.r16(0x08B30E10)))

    def _locked(self): self.now["lock"] = self.uc.reg_read(UC_ARM_REG_R0)

    def _done(self):
        c, now = self.c, self.now
        if "ran" not in now:
            now.update(self._readings(False))
        if "half" in now:                       # 微动的帧，那几格记的是微动
            for name in ("stage", "usable", "fresh"):
                del now[name]
        elif now["ran"]:
            sent, order = c.r8(0x08B261F7), c.r8(0x08B261F8)
            now.update(ordered=int(sent != 0), order=order, pace=self._signed(0x090C60C6) if sent == 3 else None)
        person, (x, y, wide, high) = c.r8(0x090C79F5), struct.unpack("<4H", c.read(0x090C79D8, 8))
        head = c.r8(0x08C43F7C + 488 * person + 5) if person < 5 else 255
        left, right, top, bottom = struct.unpack("<4H", c.read(0x08C43F0C + 10 * head, 8)) if head < 10 else (0, 0, 0, 0)
        across, down = (bottom - top, right - left) if held_upright(*struct.unpack("<3h", c.read(0x08B18D88, 6))) else (right - left, bottom - top)     # 相机竖着拿，头是横在画面里的
        face = struct.unpack("<3H", c.read(0x090C7394, 6))
        now.update(box=face[2], seen=int(c.r8(0x090C7484) > 0), face=int(c.r8(0x090C74BF) != 255), kind=c.r32(0x090C74B8), subject=c.r32(0x090C79F8), person=person if person < 5 else None,
                   body_w=wide or None, body_h=high if wide else None, head_w=across or None, head_h=down if across else None, zooming=c.r8(0x08B30E06), batch=c.r32(0x090C7988),
                   parts=[v < 15 for v in c.read(0x08C43F7C + 488 * person + 4, 3)] if person < 5 else None,          # 脸、头、身体这一帧各认出来没有
                   places=(face[:2] if now["ran"] is not None and c.r8(0x090C7484) else None, (x, y) if wide else None, ((left + right) // 2, (top + bottom) // 2) if right > left else None), ms=int(self.ms))
        if c.r8(VAR["recording"]):
            self.copied.append(now)
        self.now = {}

    def held(self, start, end):
        """这几秒里半按着快门。"""
        real = self.rolling
        self.rolling = lambda t: (self.c.w32(HELD, 2 if start <= t < end else 0), real(t))[1]
        return self


def made(n, kind=5, **columns):
    """不用台架，直接造一段 24p 的记录：平常的样子，人站着、在微动、认得出脸。columns 里写的改成别的，可以是一个数，或者 (第几帧) 的函数。"""
    raw = {name: (0,) * k for name, k in focuslog._clip_format()[1]}
    raw.update(frames=(n,), stop=(round(n * 1000 / 24),), speed=(5,), sensitivity=(3,), rate=(1,), size=(5,), areas=(8,), mode=(5,), lens_kind=(kind,), protocol=(1,), exposure=(1,), estimates=(1,), aperture=(761,) * 4, widest=(761,) * 2, focal=(50,) * 3, focal_times=(600,), lens=(500, 1050, 3950, 27, 0xFFFF))
    usual = dict(clip=1, n=lambda k: k, ms=lambda k: round(k * 1000 / 24), dt=lambda k: 42 if k else 0, box=60, seen=1, face=1, kind=0, subject=1, lens=2000, ran=1, state=2, added=0, known=0, on=0, told=0, asked=0, sharp=8000, fine=8000, zone=0,
                 there_sharp=8000, there_fine=8000, area="0x2004", person=0, network=1, ours=1, zooming=0, focal=500, far=1050, nearest=3950, depth=27)
    columns = {**dict.fromkeys(name for name, _ in focuslog.COLUMNS), **usual, **columns}
    return focuslog.Clip(1, raw, [SimpleNamespace(**{name: v(k) if callable(v) else v for name, v in columns.items()}) for k in range(n)])


class Exact(unittest.TestCase):
    """记下来的每一列都是对的。"""
    def compare(self, s, rows):
        self.assertEqual(len(rows), len(s.copied))
        before = None
        for k, (f, now) in enumerate(zip(rows, s.copied)):
            for name in ("ran", "state", "zone", "area", "lens", "off", "goal", "sharp", "fine", "box", "seen", "face", "kind", "subject", "person", "body_w", "body_h", "head_w", "head_h", "zooming"):
                self.assertEqual(getattr(f, name), now[name], (k, name))
            for name in ("half", "wobble", "near", "narrow", "stage", "usable", "fresh", "ordered", "order", "pace"):
                self.assertEqual(getattr(f, name), now.get(name), (k, name))
            self.assertEqual(f.added, now.get("added", 0), k)
            for got, want in zip((f.there_sharp, f.there_fine), now["there"]):
                self.assertAlmostEqual(got, want, delta=want / 60, msg=k)
            answer = now.get("lock")
            self.assertEqual((f.asked, f.freed), (1, 0) if answer == 4 else (f.asked, 1 if f.asked else None), k)
            if answer is None or answer not in (0, 4):
                self.assertEqual(f.asked, 0, k)
            for i, who in enumerate(focuslog.SOURCES):
                want = now["places"][i] if f.n % 3 == i else None
                got = getattr(f, who + "_x"), getattr(f, who + "_y")
                self.assertEqual(got, (None, None) if want is None else (want[0], want[1] // 2 * 2), (k, who))
            self.assertEqual(f.dt, now["ms"] - before if k else 0, k)
            if k:
                self.assertEqual(f.network, now["batch"] != s.copied[k - 1]["batch"], k)
            self.assertEqual(f.ms, now["ms"] - s.copied[0]["ms"], k)
            before = now["ms"]

    def test_every_column_is_what_the_stock_had(self):
        """人走近、走远；脸一会儿认不出、只剩身体、全都没有；中间半按着快门两秒。相机横着拿、竖着拿都看。"""
        there = lambda t: (t < 6 or t > 13, t < 9 or t > 13, t < 11 or t > 13)          # 脸、头、身体
        kinds, subjects, states, zones = set(), set(), set(), set()
        for fps in (24, 48, 60):
            for values in (LOG, BOTH):
                with self.subTest(fps=fps, values=values):
                    s = Watched(values, WALK, fps=fps, rolling=lambda t: t > 1, face=lambda t, off: there(t)[0] and lapsing(t, off), head=lambda t, off: there(t)[1],
                                body=lambda t, off: there(t)[2], head_size=1.15, seed=fps, prepare=tilted(values == BOTH)).held(15, 17).run(19)
                    (clip,) = s.log().clips
                    self.compare(s, clip.frames)
                    self.assertEqual({f.step for f in clip.frames}, {None})
                    self.assertEqual({(f.focal, f.far, f.nearest, f.depth) for f in clip.frames}, {(500, 1050, NEAREST, 27)})
                    self.assertEqual(sum(not f.ran for f in clip.frames), 2 * fps, "半按着快门的时候照样每帧都记")
                    kinds |= {f.kind for f in clip.frames}
                    subjects |= {f.subject for f in clip.frames}
                    states |= {f.state for f in clip.frames}
                    zones |= {f.zone for f in clip.frames}
                    self.assertEqual({f.network for f in clip.frames[1:]}, {0, 1}, "网络隔几帧才有新的结果")
        self.assertEqual((kinds, subjects), ({0, 1, 3}, {0, 1, 2}))
        self.assertLessEqual({2, 4}, states)
        self.assertGreater(len(zones), 1, "没有换过区，就看不出记的是不是选中的那一区")

    def test_a_lens_that_steps(self):
        """不微动的镜头：估距照样记；没有微动的命令，那几格改记它怎么走。走一步的那一帧、走几格，另外和台架收到的命令比。"""
        class Stepped(Watched):
            sent = ()

            def _command(self, what):
                got = super()._command(what)
                if what == STEP and self.c.r8(VAR["recording"]):
                    self.sent += (len(self.copied), self.command[1]),
                return got
        for fps, values, kind in ((24, LOG, 4), (24, BOTH, 4), (50, BOTH, 4), (24, LOG, 6)):
            with self.subTest(fps=fps, values=values, kind=kind):
                s = Stepped(values, CLOSER, fps=fps, rolling=lambda t: t > 1, seed=fps, **{**STEPS, "kind": kind}).held(8, 8.5).run(10)
                (clip,) = s.log().clips
                self.compare(s, clip.frames)
                F = clip.frames
                self.assertEqual([(k, f.pace) for k, f in enumerate(F) if f.pace is not None], list(s.sent))
                self.assertGreater(len(s.sent), 2 * fps, "几乎没有走，说明不了什么")
                self.assertEqual((s.wobbles, {f.half for f in F}), ([], {None}))
                self.assertLessEqual({(1, 7), (1, 8), (4, 1)}, {(f.state, f.stage) for f in F})
                self.assertLessEqual({1, 3}, {f.order for f in F})
                self.assertGreater(sum(f.off is not None and f.state == 1 for f in F), 2 * fps, "这时原厂也估")
                self.assertEqual([f for f in F if f.off is not None and f.state != 1], [])

    def test_it_says_what_really_happened(self):
        """和台架里真的样子比：脸认没认出来，框里是脸还是头，头和身体各有多大。原厂要等上两三帧才认账。"""
        size = lambda t, mm: mm * 50 / (WALK(max(0, t - 0.1)) * 1000) / 36 * 320
        for name, sees, kind, face in (("都认得出", (1, 1, 1), 0, 1), ("脸认不出，头还在", (0, 1, 1), 1, 0), ("只剩身体", (0, 0, 1), 3, 0), ("都没有", (0, 0, 0), 0, 0)):
            with self.subTest(name):
                when = lambda i: lambda t, off: t < 4 or bool(sees[i])
                s = Take(LOG, WALK, face=when(0), head=when(1), body=when(2), head_size=1.2, jitter=0.0).run(5.4)
                rows = s.log().clips[0].frames
                before, after = rows[60:90], rows[-9:]
                self.assertEqual({(f.kind, f.face, f.subject) for f in before}, {(0, 1, 1)})
                self.assertEqual({(f.kind, f.face) for f in after}, {(kind, face)})
                for f in before:
                    t = f.ms / 1000 + 1 / 24
                    self.assertAlmostEqual(f.box, size(t, 160), delta=1.1)
                    self.assertAlmostEqual(f.head_w, size(t, 160) * 1.2 / 0.75, delta=2.1)
                    self.assertAlmostEqual(f.body_w, size(t, 450), delta=size(t, 450) * 0.08 + 2)
                if kind == 1:
                    self.assertEqual([f.box for f in after], [min(f.head_w, f.head_h) * 75 // 100 for f in after], "头框记的是没有折算过的")
                if name == "都没有":
                    self.assertEqual({(f.subject, f.head_w, f.body_w) for f in after}, {(2, None, None)})
                    self.assertEqual(len({f.box for f in after}), 1, "旧框还留着，和有脸时一样大，光看框看不出来")

    def test_the_estimate_is_recorded_even_when_it_is_not_believed(self):
        """要看的正是它准不准。人站着不动、画面清楚时，应当在 0 附近。"""
        for values in (LOG, BOTH):
            for wrong, believed in ((0, True), (3, False), (-3, False)):
                with self.subTest(wrong, values=values):
                    rows = Take(values, STILL, depth=lambda r, off: estimate(r, off) - wrong).run(3).log().clips[0].frames
                    said = [f for f in rows if f.off is not None]
                    self.assertGreater(len(said), 10)
                    self.assertAlmostEqual(sum(f.off for f in said[:4]) / 4, wrong, delta=0.8)        # 后面的，原厂已经照它的走了
                    self.assertEqual({f.state for f in said}, {2})
                    self.assertEqual(said[-1].told, believed and values is BOTH)

    def test_what_was_added_before_filming_is_not_on_the_first_frame(self):
        d = Desk()
        d.c.w8(VAR["imaging"] + 0xA6, 1)                # 录像档位：没有按录像键也照样跟
        d.feed(2000).start(box=115, sharp=4500, fine=3600, near=3)
        d.note()
        d.c.w8(VAR["recording"], 0)
        self.assertGreater(d.feed(41).wobble(), 0)
        d.note()
        d.c.w8(VAR["recording"], 1)
        self.assertEqual(d.feed(41).row("我们加的"), 0)
        d.feed(41)
        added = d.wobble()
        self.assertGreater(added, 0)
        self.assertEqual(d.row("我们加的"), added)

    def test_the_sharpness_is_read_once(self):
        """清晰度是中断里写的，再读一遍可能就不一样了：追焦用的和记下的，要是同一次读到的。选中的是别的区，免得把读那一区的也数进去。"""
        for values in (LOG, BOTH):
            t, reads = Tape(values).roll(3), []
            t.c.w8(VAR["af_zone"], 1), t.c.w8(VAR["recording"], 1), t.c.tick(41)
            t.c.uc.hook_add(UC_HOOK_MEM_READ, lambda u, _, at, size, *__: reads.append((at, size)), begin=VAR["af_sharp"], end=VAR["af_sharp"] + 7)
            t.c.uc.ctl_flush_tb()
            t.c.call_site(ON_FRAME), t.c.call_site(ON_LOG)
            self.assertEqual(sorted(at for at, _ in reads), [VAR["af_sharp"], VAR["af_sharp"] + 4], values)

    def test_what_is_not_being_judged(self):
        """正在跟的时候按住 AF LOCK：连续对焦不跑，追焦也就没有在看，那几帧不能还记着在跟。松开以后接着跟，不算又起步一次。"""
        def shoot(start, end): return Watched(BOTH, WALK, seed=3, rolling=lambda t: t < 9).held(start, end).run(9.2).log().clips[0]
        F = shoot(99, 99).frames
        following = next(k for k, f in enumerate(F) if f.on and F[k + 6].on)
        clip = shoot(following / 24 + 0.2, following / 24 + 2.2)
        idle = [f for f in clip.frames if not f.ran]
        self.assertEqual(len(idle), 48)
        self.assertEqual({(f.known, f.on, f.told) for f in idle}, {(0, 0, 0)})
        self.assertTrue(clip.frames[clip.frames.index(idle[0]) - 1].on, "按下的时候没有在跟，说明不了什么")
        d = Desk().feed(2000).start(box=115, sharp=4500, fine=3600, near=3)
        d.note()
        for _ in range(3):
            d.c.tick(41), d.c.call_site(ON_LOG)
        d.feed(41 * 3).note()
        (clip,) = focuslog.read(d.c.read).clips
        self.assertEqual([f.on for f in clip.frames][-7:], [1, 0, 0, 0, 1, 1, 1])
        self.assertEqual((len(focuslog.starts(clip)), d.count("starts")), (1, 1))

    def test_he_has_left(self):
        """跟着他，他走出了画面：原厂还留着他的一秒半里算在跟，放掉以后就不算了。"""
        there = lambda t, off: t < 3.6
        F = Take(BOTH, lambda t: TOWARD(t) if t < 3.6 else 7, seed=2, face=there, head=there, body=there).run(6).log().clips[0].frames
        let = next(k for k, f in enumerate(F) if f.ms > 3700 and f.person is None)
        self.assertEqual({(f.known, f.on) for f in F[let - 24:let]}, {(1, 1)}, "放掉以前没有在跟，说明不了什么")
        self.assertEqual({(f.known, f.on) for f in F[let:]}, {(0, 0)})

    def test_the_same_frame_is_looked_at_once(self):
        """同一帧里原厂可能问两次，其间中断又写了新的清晰度、镜头又报了一次：两次都照头一次的算，追焦用的和记下的是同一份。"""
        for values in (LOG, BOTH):
            t = Tape(values).roll(3)
            t.c.w8(VAR["recording"], 1), t.c.tick(41)
            for asked in (1000, 2000):
                t.c.w32(VAR["af_sharp"], asked), t.c.w32(VAR["lens_at"], asked)
                t.c.answers[0x0661329A] = asked // 100
                self.assertEqual(t.c.call_site(ON_FRAME), 1)
                t.c.tick(1)
            t.c.w32(VAR["af_sharp"], 3000)
            t.c.call_site(ON_LOG)
            f = t.log().clips[0].frames[-1]
            self.assertEqual((f.sharp, f.lens, f.depth), (1000, 1000, 10))

    def test_odd_readings(self):
        """原厂内存里是离谱的数：取最接近的，不写坏别的列，也不读到表外面去。"""
        r, d = random.Random(4), Desk()
        near = lambda v, low, high: min(max(v, low), high)
        for i in range(10, 256):                        # 人头的表后面不是空的：编号离谱时照着去读，就会记下一个假的
            d.c.write(0x08C43F0C + 10 * i, struct.pack("<4H", 10, 210, 10, 110))
        for k in range(300):
            c = d.c
            wild = lambda bits: r.choice((0, 1, (1 << bits) - 1, 1 << bits - 1, r.getrandbits(bits)))
            area, zone, state, sharp, lens, face, seen, kind, subject, person, hard, zooming = (wild(16), wild(8), wild(3), [wild(16) for _ in range(4)], wild(32) - (1 << 31) if k % 2 else wild(16),
                                                                                             [wild(16) for _ in range(3)], wild(8), r.choice((0, 1, 3)), wild(2), wild(8), wild(8), wild(1))
            head, body, corner, half, wobble = wild(8), [wild(16) for _ in range(4)], [wild(16) for _ in range(4)], r.randint(-3000, 3000), wild(16)
            off, goal, stage, usable, fresh, sent, order, pace, tilt = wild(16), wild(32) - (1 << 31), *(wild(8) for _ in range(5)), r.randint(-3000, 3000), (0, r.choice((0, -699, 700, -32768)), wild(2))
            c.tick(41)
            c.answers[0x065FAA14] = k % 4
            c.w8(0x08A94941, stage), c.w8(0x090C6311, usable), c.w8(0x090C7A92, fresh), c.write(0x08B18D88, struct.pack("<3h", *tilt))
            c.w16(0x08B30D24, area), c.w8(0x08B25D2A, zone), c.w8(0x08A94940, state)
            c.write(0x08B25850 + 12 * min(zone, 73), struct.pack("<2I", *sharp[2:]))
            c.write(0x08B25850, struct.pack("<2I", *sharp[:2]))
            c.w32(0x08B25CE4, lens), c.write(0x090C7394, struct.pack("<3H", *face)), c.w8(0x090C7484, seen), c.w8(0x090C74BF, hard), c.w32(0x090C74B8, kind), c.w32(0x090C79F8, subject), c.w8(0x090C79F5, person)
            c.write(0x090C79D8, struct.pack("<4H", *body)), c.w8(0x08B30E06, zooming), c.w16(0x08B30E10, wobble), c.w16(0x090C60D2, 0), c.w8(0x090C60D6, k % 2)
            if person < 5:
                c.w8(0x08C43F7C + 488 * person + 5, head)
            c.write(0x08C43F0C, bytes(100))
            if head < 10:
                c.write(0x08C43F0C + 10 * head, struct.pack("<4H", *corner))
            c.write(VAR["af_zones"] + 584 * min(zone, 73) + 0x214, struct.pack("<H10xi", off, goal))
            c.call_site(ON_FRAME)
            c.w8(0x08B261F7, sent), c.w8(0x08B261F8, order), c.w16(0x090C60C6, pace)
            wobbled = k % 3 != 0
            if wobbled:
                d.wobble(half)
            c.call_site(ON_LOG)
            log = focuslog.read(c.read)
            f = log.clips[0].frames[-1]
            off = min(off, 0x7FFF) if state in (1, 2) else 0
            self.assertEqual((f.zone, f.state, f.area, f.lens, f.sharp, f.fine), (min(zone, 127), state, f"{area & 0xE00F:#06x}", near(lens, 0, 65535), *sharp[:2]), k)
            self.assertEqual((f.off, f.goal), (round(off / 1024 - 8, 4), near(goal, 0, 65535)) if off else (None, None), k)
            self.assertEqual((f.box, f.seen, f.face, f.kind, f.subject, f.person, f.zooming), (min(face[2], 511), seen > 0, hard != 255, kind, subject, None if person >= 7 else person, zooming), k)
            self.assertEqual((f.body_w, f.body_h), (min(body[2], 511), min(body[3], 255)) if body[2] else (None, None), k)
            across, down = corner[1] - corner[0], corner[3] - corner[2]
            across, down = (down, across) if held_upright(*tilt) else (across, down)
            wide, high = (near(across, 0, 511), near(down, 0, 255)) if person < 5 and head < 10 else (0, 0)
            self.assertEqual((f.head_w, f.head_h), (wide, high) if wide else (None, None), k)
            self.assertEqual(f.ours, k % 4 == 1, k)
            order = min(order, 15)
            self.assertEqual((f.half, f.wobble, f.near, f.narrow), (near(half, -1023, 1023), min(wobble, 511), k % 2, wobble != 0) if wobbled else (None,) * 4, k)
            self.assertEqual((f.stage, f.usable, f.fresh, f.ordered, f.order, f.pace), (None,) * 6 if wobbled else
                             (min(stage, 15), usable == 1, fresh == 1, sent != 0, order, near(pace, -1023, 1023) if sent and order == 3 else None), k)
            for got, want in zip((f.there_sharp, f.there_fine), sharp[2:] if zone else sharp[:2]):
                self.assertAlmostEqual(got, want, delta=want / 60, msg=k)
        self.assertEqual(len(log.clips[0].frames), 300)


class NeverMoves(unittest.TestCase):
    """开不开记录，镜头每一帧都在同一个地方，原厂的内存一个字节都不差。"""
    SCENES = {
        "走近": (TOWARD, 6, {}), "走远": (AWAY, 6, {}), "每秒晃一次": (swaying(1.5, 0.08, 1)[0], 6, {}),
        "低头，脸一会儿认不出": (path((0, 4), (2, 4), (3.7, 2)), 7, dict(lowered(0.2, 0.5, 3, start=3.6), face=lapsing)),
        "转过身去，再转回来": (WALK, 9, dict(face=lambda t, off: not 5 < t < 8, head=lambda t, off: not 6 < t < 8, head_size=1.2)),
        "不微动的镜头": (CLOSER, 9, STEPS), "没有估距": (TOWARD, 6, dict(depth=None)), "85 毫米 f/1.8，镜头一帧走不远": (WALK, 9, dict(focal=85, f_number=1.8, nearest=7950, step=80)),
    }

    def same(self, off, on):
        for name, (metres, seconds, more) in self.SCENES.items():
            for fps in (24, 60) if name in ("走近", "走远") else (24, 48) if "转" in name else (24, 50) if "不微动" in name else (24,):
                with self.subTest(name, fps=fps):
                    rolling = lambda t: 1.5 < t < 4 or t > 4.5
                    without, with_log = (Take(v, metres, fps=fps, rolling=rolling, seed=5, **more).run(seconds) for v in (off, on))
                    self.assertEqual([k for k, (a, b) in enumerate(zip(with_log.path, without.path)) if a != b][:5], [], "这几帧镜头不在同一个地方")
                    self.assertEqual(len(with_log.path), len(without.path))
                    self.assertGreater(len({at for _, at, _ in without.path}), 15, "镜头没有在动，比不出什么")
                    self.assertEqual(with_log.wobbles, without.wobbles)
                    self.assertTrue(with_log.c.ram[:] == without.c.ram[:], "原厂的内存变了")
                    self.assertEqual(len(with_log.log().clips), 2)
                    self.assertEqual(without.c.diag("focus_clips"), 0)

    def test_with_the_factory_focus(self):
        self.same({}, LOG)

    def test_with_face_follow(self):
        self.same({"focus.face": 1}, BOTH)

    def test_face_follow_really_follows_in_these(self):
        """不然上面那一条说明不了什么。"""
        moved = [Take(BOTH, metres, seed=5, **more).run(seconds).c.diag("focus_moved") for metres, seconds, more in self.SCENES.values()]
        self.assertGreaterEqual(sum(m > 100 for m in moved), 5, moved)

    def test_what_was_owed_is_not_paid_out_later(self):
        """追焦还欠着一段时把它关掉，只留着记录：欠的不能再加进去，锁住的也不放开。再打开时从头认识。"""
        def change(key, value):
            d.note()
            in_menu(d.c, key, value)
            d.c.w8(VAR["recording"], 1)
        d = Desk().feed(2000).feed(300, box=80, sharp=4500, fine=3600, near=-3).feed(300)
        self.assertLess(d.todo, -40)
        self.assertLess(d.wobble(-3), -40)
        d.owe(-300)
        change("focus.face", 0)
        self.assertEqual((d.wobble(-3), d.lock()), (-3, 4))
        d.feed(400)
        self.assertEqual((d.wobble(5), d.lock()), (5, 4))
        self.assertEqual([d.row(name) for name in ("认识", "在跟", "信估距", "我们加的", "原厂加的")], [0, 0, 0, 0, 5])
        change("focus.face", 1)
        d.feed(400)
        self.assertEqual((d.count("met"), d.wobble(5)), (2, 5))


    def test_switched_off_between_two_frames(self):
        """在菜单里按下去的那一刻就生效，钩子还在，追焦欠着的也还新鲜：马上就不加、不放开。"""
        for off in (False, True):
            d = Desk()
            c = d.c
            c.w8(VAR["recording"], 0), c.w8(VAR["imaging"] + 0xA6, 1)          # 录像档位，没有在录：录像中改的要等录完
            turn(c, "focus.face", times=0)
            d.feed(2000).feed(300, box=80, sharp=4500, fine=3600, near=-3).feed(300)
            d.owe(-300)
            self.assertLess(d.wobble(-3), -40)
            d.owe(-300)
            if off:
                c.key(RIGHT, settle=False)
            self.assertEqual(c.r8(info()["symbols"]["g_applied"] + INDEX["focus.face"]), not off)
            self.assertEqual(d.lock(), 4 if off else 0)
            self.assertEqual(d.wobble(-3) == -3, off)


class Tape:
    """只有对焦记录：不跑原厂的对焦，每帧直接从接入的两处进来，快得多。镜头的位置每帧加 1，好认是哪一帧。"""
    def __init__(self, values=LOG):
        self.c, self.lens = camera(values), 0
        self.c.answers = dict(ANSWERS)

    def roll(self, frames, ms=41, on=1, each=None):
        c = self.c
        c.w8(VAR["recording"], on)
        for k in range(frames):
            c.tick(ms)
            self.lens += 1
            c.w32(VAR["lens_at"], self.lens)
            if each:
                each(k)
            c.call_site(ON_FRAME)
            c.call_site(ON_LOG)
        return self

    def stop(self, frames=5): return self.roll(frames, on=0)

    def log(self): return focuslog.read(self.c.read)

    def named(self, slot, folder, number):
        self.c.w32(0x0B3CAAE4, slot), self.c.w16(0x0B3CAADA, folder), self.c.w16(0x0B3CAADC, number)
        return self


class Kept(unittest.TestCase):
    """留得住多少，段和段分得清，关机以后还在。"""
    def assertSame(self, got, want, msg=None):
        """比几千个数的列表。只说头几处不同：整个拼出来要好几分钟。"""
        self.assertEqual((len(got), [(k, a, b) for k, (a, b) in enumerate(zip(got, want)) if a != b][:5]), (len(want), []), msg)

    def test_the_oldest_are_overwritten(self):
        t, begins = Tape(), []
        for frames in (1500, 2000, 1200):
            begins.append(t.lens + 1)
            t.roll(frames, each=lambda k, first=len(begins) == 1: t.c.answers.__setitem__(0x0661329A, 60 if first and k >= 300 else 27)).stop()
        log = t.log()
        self.assertEqual((log.total, log.made, sum(len(c.frames) for c in log.clips)), (4700, 3, 3840))
        self.assertEqual([(c.lost, len(c.frames), c.raw["frames"][0]) for c in log.clips], [(860, 640, 1500), (0, 2000, 2000), (0, 1200, 1200)])
        for c, begin in zip(log.clips, begins):
            self.assertSame([f.lens for f in c.frames], range(begin + c.lost, begin + c.lost + len(c.frames)))
            self.assertSame([f.ms for f in c.frames], [41 * (c.lost + k) for k in range(len(c.frames))], "开头盖掉了，剩下的时刻也要对")
            self.assertEqual((c.stop - c.start, {f.clip for f in c.frames}), (41 * c.raw["frames"][0], {c.number}))
            self.assertEqual({f.depth for f in c.frames}, {60 if c.lost else 27}, "盖掉的那几帧里变了的，剩下的也要跟着变")
        said = "\n".join(focuslog.summary(log))
        self.assertIn("一共 3 段，4,700 帧，最早的 860 帧已经被盖掉了", said)
        self.assertIn("开头的 860 帧已经被后面的盖掉了", said)
        self.assertRegex(focuslog.roll(log)[0], "^  第 1 段  61.5 秒  不知道  开头的 35.3 秒已经盖掉了")
        self.assertNotIn("盖掉", "".join(focuslog.roll(log)[1:]))
        t.roll(3000).stop()
        self.assertEqual(["全部盖掉了" in line for line in focuslog.roll(t.log())], [True, True, False, False])

    def test_many_clips(self):
        t = Tape(BOTH)
        for k in range(20):
            t.roll(10 + k).stop()
        log = t.log()
        self.assertEqual([(c.number, len(c.frames)) for c in log.clips], [(k + 1, 10 + k) for k in range(4, 20)])
        self.assertEqual([bool(c.state) for c in log.clips], [False] * 8 + [True] * 8, "只有最近 8 段能重算")
        self.assertIn("只留着最后 16 段", "\n".join(focuslog.summary(log)))

    def test_switching_off_keeps_it(self):
        """电源开关不清我们的内存。录着像关了机的那一段，到关机为止。"""
        t = Tape().roll(30).stop().roll(20)
        t.c.restart(now=1000)
        before = t.log()
        self.assertEqual([len(c.frames) for c in before.clips], [30, 20])
        t.stop(3).roll(40).stop()
        log = t.log()
        self.assertEqual([len(c.frames) for c in log.clips], [30, 20, 40])
        self.assertEqual([bool(c.raw["frames"][0]) for c in log.clips], [True, False, True])
        self.assertNotEqual(log.clips[1].boot, log.clips[2].boot)
        self.assertIn("没有看到它停", "\n".join(focuslog.summary(log)))

    def test_switched_off_and_on_again_while_filming(self):
        """关机前后都在录，中间没有看到停：也是两段。开机后的时刻碰巧接得上，也一样。"""
        for later in (0, 200):
            t = Tape().roll(30)
            before = t.c.now
            t.c.restart(now=1000)
            t.c.raw(up=1)
            t.c.tick(before + later - 1000 if later else 0)
            self.assertEqual([len(c.frames) for c in t.roll(20).stop().log().clips], [30, 20])

    def test_switched_off_right_after_filming(self):
        """刚停就在菜单里关掉，过一会儿再打开：上一段什么时候停的没有看到，不能记成现在；再录的是新的一段。"""
        t = Tape().roll(30)
        in_menu(t.c, "focus.log", 0)
        t.c.tick(60_000)
        t.stop()
        in_menu(t.c, "focus.log", 1)
        first, second = t.stop().roll(20).stop().log().clips
        self.assertEqual([(len(c.frames), c.raw["frames"][0]) for c in (first, second)], [(30, 0), (20, 20)])
        self.assertIn("1.2 秒，没有看到它停", focuslog.facts(first)["多长"])
        self.assertEqual(second.stop - second.start, 20 * 41)

    def test_nothing_else_is_recorded(self):
        """没有在录、没有打开的时候，什么都不记。"""
        for values, on in ((LOG, 0), ({}, 1), ({"focus.face": 1}, 1)):
            s = Take(values, STILL, rolling=lambda t: bool(on)).run(2)
            self.assertEqual((s.c.diag("focus_frames"), s.log().clips), (0, []), values)
        self.assertTrue(focuslog.summary(s.log())[0].startswith("对焦记录：没有。"))

    def test_a_long_gap_is_exact(self):
        t = Tape().roll(3).roll(1, ms=254).roll(1, ms=255).roll(1, ms=2900).roll(2)
        self.assertEqual([f.dt for f in t.stop().log().clips[0].frames], [0, 41, 41, 254, 255, 2900, 41, 41])

    def test_the_depth_jitters(self):
        """焦深是镜头每次报来的，一边对焦一边跳几格：每一帧都是准的，也不把别的变化挤掉。"""
        r = random.Random(6)
        t, said = Tape(), [max(1, 45 + round(12 * math.sin(k / 90)) + r.choice((-1, 0, 0, 1))) for k in range(3000)]
        (c,) = t.roll(3000, each=lambda k: t.c.answers.__setitem__(0x0661329A, said[k])).stop().log().clips
        self.assertSame([f.depth for f in c.frames], said)
        self.assertTrue(c.whole)
        self.assertLess(t.c.diag("focus_changes"), 100)

    def test_the_lens_changes_at_the_right_frame(self):
        """焦深、焦距从哪一帧起变了，就从哪一帧起是新的。变得太多，前面的盖掉了，要说出来。"""
        t, c = Tape(), None
        def each(k):
            t.c.answers[0x0661329A] = 27 if k < 7 else 56 if k < 12 else 27
            t.c.answers[FOCAL] = 500 if k != 9 else 501
        (c,) = t.roll(20, each=each).stop().log().clips
        self.assertEqual([f.depth for f in c.frames], [27] * 7 + [56] * 5 + [27] * 8)
        self.assertEqual([f.focal for f in c.frames], [500] * 9 + [501] + [500] * 10)
        self.assertTrue(c.whole)
        t.roll(200, each=lambda k: t.c.answers.__setitem__(0x0661329A, 27 + 20 * (k % 2))).stop()
        first, second = t.log().clips
        self.assertEqual((first.whole, second.whole), (False, False))
        t.roll(5).stop()
        self.assertEqual([c.whole for c in t.log().clips], [False, False, True])
        self.assertIn("焦深、焦距、行程那几列前面的数不准", "\n".join(focuslog.troubles(second)[1]))

    def test_the_focal_length_jitters(self):
        """变焦镜头停在两档之间：焦距一直跳 0.1 毫米，照它算的行程也跟着跳。不能把别的段的变化挤掉；这一段里也只差那么一点，真的变了还是记得准，还要说出来。"""
        t, real, shaking = Tape(BOTH), [], [False]
        def each(k):
            shake = k % 2 if shaking[0] else len(real) >= 900       # 第三段从第 100 帧起只变了一次，那要一格不差
            focal, depth = (560 if k >= 300 and shaking[0] else 500) + shake, 28 if k < 60 else 45
            real.append((focal, 1050 + 9 * shake, 3950 + 14 * shake, depth))
            t.c.answers[FOCAL], t.c.answers[0x0661329A], t.c.answers[0x0665D1FC] = focal, depth, lambda a, now=real[-1]: {1: now[1], 10: now[2]}[a[0]]
        for on in (False, True, False):
            shaking[0] = on
            t.roll(400, each=each).stop()
        clips, at = t.log().clips, 0
        for clip, on in zip(clips, (False, True, False)):
            self.assertEqual((clip.whole, clip.jumps, resumable(clip)), (True, 0b111 if on else 0, True))
            for k, f in enumerate(clip.frames):
                focal, far, nearest, depth = real[at + k]
                self.assertEqual(f.depth, depth, (clip.number, k))
                self.assertLessEqual((abs(f.focal - focal), abs(f.far - far), abs(f.nearest - nearest)), (1, 9, 14) if on else (0, 0, 0), (clip.number, k))
            at += 400
        self.assertLess(t.c.diag("focus_changes"), 40)
        self.assertEqual([("焦距、无穷远、最近一直在来回跳" in "".join(focuslog.troubles(c)[1])) for c in clips], [False, True, False])

    def test_which_movie_it_is(self):
        """原厂建好文件才知道编号，比录像标记亮起来晚一点。三个数分三次写，写到一半时读到的不算。"""
        for name, steps, want in (("晚一点才变", {8: (0, 100, 123)}, ["1000123"]), ("开始以前就定了", {}, ["1000122"]),
                                  ("换到另一张卡、另一个文件夹，写到一半", {8: (1, 100, 122), 9: (1, 101, 122), 10: (1, 101, 1)}, ["1010001"]),
                                  ("录得长，换了两次文件", {8: (0, 100, 123), 20: (0, 100, 124), 30: (0, 100, 125)}, ["1000123", "1000125"])):
            with self.subTest(name):
                t = Tape().named(0, 100, 122)
                t.roll(40, each=lambda k: steps.get(k) and t.named(*steps[k])).stop()
                self.assertEqual(focuslog.movies(t.log().clips[0]), want)

    def test_the_settings_are_read_again_when_they_have_settled(self):
        """在拍照档按下录像键，头几帧还是拍照的设置。"""
        def each(k):
            c.w8(0x090C9408 + 0x18A, 5 if k >= 10 else 0), c.w8(0x090C9408 + 0x187, 9 if k == 38 else 1), c.w16(0x090C637A, 0 if k < 10 else 761 if k < 30 else 800)
        t = Tape()
        c = t.c
        (clip,) = t.roll(40, each=each).stop().log().clips
        self.assertEqual((clip.size, clip.rate, clip.raw["aperture"]), (5, 1, (761, 0, 761, 800)))

    def test_without_a_lens(self):
        """没有装镜头、手动对焦时录像：连续对焦不会走到，问镜头的那几个原厂函数一个也不能调用，它们要查的表可能还没有填。"""
        t, asked = Tape(BOTH).roll(3), []
        for at in (0x066569C2, 0x0665D1FC, 0x0661329A, 0x0665CE94, 0x065FAA14):
            t.c.answers[at] = lambda a, at=at: asked.append(hex(at)) or 1
        t.c.w8(VAR["recording"], 1)
        for _ in range(5):
            t.c.tick(41)
            t.c.call_site(ON_LOG)
        self.assertEqual(asked, [])
        self.assertEqual([(f.ran, f.depth) for f in t.log().clips[0].frames], [(1, 27)] * 3 + [(0, 27)] * 5, "焦深是最后一次读到的")
        never = Tape()
        never.c.w8(VAR["recording"], 1)
        for _ in range(60):
            never.c.tick(41)
            never.c.call_site(ON_LOG)
        text = "\n".join(focuslog.summary(never.stop().log()))
        self.assertIn("要改：整段连续对焦都没有在跑，焦深、行程是开录以前读到的", text)
        (clip,) = never.log().clips
        clip.raw["aperture"] = (761,) * 4
        self.assertAlmostEqual(focuslog.depth(clip), 28, delta=0.1, msg="从来没有读到过焦深：一格当成 1 微米，不能是半格")
        t.roll(1)
        self.assertEqual(len(asked), 6)


class PowerCut(unittest.TestCase):
    def test_at_any_instruction(self):
        """关机可能停在任意一条指令上：停在哪里，读出来的都是一帧一帧、一段一段写完了的，前面的一个数也不变。每段的说明、追焦的状态，也是写完了才算数。"""
        def tape():
            t = Tape(BOTH).named(0, 100, 7).roll(4).stop().roll(3)
            t.c.answers[0x0661329A] = 60
            return t
        steps = ("又一帧，焦深也变了", lambda t: t.roll(1)), ("停下", lambda t: t.stop(1)), ("停下，再开始一段", lambda t: t.stop(1).roll(2))
        frames = lambda log: [[vars(f) for f in c.frames] for c in log.clips]
        begun = lambda log: [(c.state, *(c.raw[k] for k in ("first", "start", "boot", "follows", "lens", "lens_kind", "aperture", "widest", "focal"))) for c in log.clips]        # 开始时写一次，后面不再变的
        for name, step in steps:
            with self.subTest(name):
                t = tape()
                before = frames(t.log())
                writers = t.c.writers(lambda: step(t))
                after, whole = frames(t.log()), begun(t.log())
                self.assertTrue(all(state for state, *_ in whole))
                t, seen = tape(), []
                t.c.watch(writers, lambda at: seen.append((frames(t.log()), begun(t.log()))))
                step(t)
                self.assertGreater(len(seen), 10)
                for now, told in seen + [(frames(t.log()), begun(t.log()))]:
                    self.assertEqual(told, whole[:len(told)])
                    for i, clip in enumerate(now):
                        self.assertEqual(clip, after[i][:len(clip)])
                        self.assertGreaterEqual(len(clip), len(before[i]) if i < len(before) else 0)

    def test_when_the_oldest_are_being_overwritten(self):
        """转满以后，新的一帧、一段、一份状态、一次变化，盖掉的都是最旧的。写到一半关了机，还算数的每一个都是原来的样子。"""
        where = {name: layout.DIAG_AT + offset for name, offset, *_ in usb.diag_fields()}

        def frames():
            """一段录像，最后 3840 帧里有开头的几帧。"""
            t = Tape(BOTH).roll(8)
            t.c.w32(where["focus_frames"], 3840)
            return t

        def clips():
            """录过 20 段；变化也正好转满，下一次盖掉的是最旧的。"""
            t = Tape(BOTH)
            for k in range(20):
                t.named(0, 100, k + 1).roll(3).stop(1)
            t.c.w32(where["focus_changes"], 192)
            for k in range(192):                                    # 一帧变一次，最早的一次在第 5 段的第 2 帧
                t.c.write(where["focus_change"] + 8 * k, struct.pack("<2I", max(13, k - 145) << 4 | 3, 1000 + k))
            return t

        def seen(t):
            """还算数的都是什么样。旧的会一个个不算数，那不要紧。"""
            log = t.log()
            return {**{("段", c.number): (c.raw, c.state) for c in log.clips[:-1]}, **{("帧", f.n): (f.lens, f.dt, f.depth if c.whole else None) for c in log.clips for f in c.frames}}

        def step(t): t.named(0, 100, 99).roll(3, each=lambda k: t.c.answers.__setitem__(0x0661329A, 77 + 20 * k)).stop(1)
        for name, tape, most in (("帧", frames, 3840), ("段", clips, 16)):
            with self.subTest(name):
                t = tape()
                before = seen(t)
                writers = t.c.writers(lambda: step(t))
                after = seen(t)
                self.assertEqual(sum(what == name for what, _ in after), most - (name == "段"))
                t, wrong, looked = tape(), [], []

                def look(at):
                    looked.append(at)
                    wrong.extend((hex(at), key, value, before.get(key), after.get(key)) for key, value in seen(t).items() if value not in (before.get(key), after.get(key)))
                t.c.watch(writers, look)
                step(t)
                self.assertEqual((wrong[:3], len(looked) > 100), ([], True))

    def test_filming_again_after_the_cut(self):
        """录着像关了机，正好停在焦深、焦距的变化已经记下，这一帧还没有记完的时候：开机后再录的一段，编号接着那一帧，不能把那次变化算到自己头上。"""
        for name, change in (("焦深和焦距都变了", lambda t: (t.c.answers.__setitem__(0x0661329A, 60), t.c.answers.__setitem__(FOCAL, 700), t.roll(1))), ("隔了很久才来", lambda t: t.roll(1, ms=700))):
            with self.subTest(name):
                t = Tape(BOTH).roll(4)
                writers = t.c.writers(lambda: change(t))
                t = Tape(BOTH).roll(4)
                t.c.watch(writers, lambda at: t.c.diag("focus_changes") and t.c.power_cut())
                with self.assertRaisesRegex(AssertionError, "没有回到调用处"):
                    change(t)
                self.assertGreater(t.c.diag("focus_changes"), 0)
                t.c.on_step = lambda at: None
                t.c.restart(now=1000)
                t.c.raw(up=1)
                t.c.answers[0x0661329A], t.c.answers[FOCAL] = 27, 500
                old, new = t.stop(1).roll(5).stop().log().clips
                self.assertEqual((len(old.frames), [(f.depth, f.focal, f.dt) for f in new.frames]), (4, [(27, 500, 0)] + [(27, 500, 41)] * 4))

    def test_everything_leaves_the_cache(self):
        """每帧写过的地方，这一帧里就都清出缓存；几个总数最后才写，写的时候前面的已经清完了。"""
        t = Tape(BOTH).named(0, 100, 7).roll(3)
        i = info()
        ours = [(i["symbols"][n], i["symbols"][n] + i["sizes"][n]) for n in ("g_frames", "g_places", "g_states")]
        at = {name: layout.DIAG_AT + offset for name, offset, *_ in usb.diag_fields()}
        name, offset, words, _ = usb.diag_fields()[-1]
        self.assertEqual(name, "focus_change")
        ours.append((at["focus_frames"], layout.DIAG_AT + offset + 4 * words))
        totals, dirty, wrong = {at[n] for n in ("focus_frames", "focus_clips", "focus_changes")}, set(), []
        code = (Path(__file__).parent.parent / "build/card" / layout.PROGRAM_FILE).read_bytes()
        flushes = {layout.MAIN_AT + k - layout.SEGMENT: code[k + 3] >> 4 for k in range(layout.SEGMENT, len(code) - 4, 2) if code[k:k + 2] == b"\x07\xee" and code[k + 2] == 0x3E and code[k + 3] & 0xF == 0xF}

        def wrote(pc, where, value):
            if any(a <= where < b for a, b in ours):
                if where in totals and dirty:
                    wrong.append([hex(line * 32) for line in dirty])
                dirty.add(where // 32)
        t.c.on_write(ours, wrote)
        for pc, register in flushes.items():
            t.c.uc.hook_add(UC_HOOK_CODE, lambda u, *_, r=register: dirty.discard((u.reg_read(UC_ARM_REG_R0 + r) & 0x7FFFFFFF) // 32), begin=pc, end=pc)
        t.c.uc.ctl_flush_tb()
        self.assertTrue(flushes)
        jumping = lambda k: t.c.answers.__setitem__(FOCAL, 501 + k % 2)
        for name, step in (("又一帧", lambda: t.roll(1)), ("停下", lambda: t.stop(1)), ("再开始一段", lambda: t.roll(1)), ("文件号变了", lambda: t.named(0, 100, 8).roll(3)), ("录满一秒，设置再记一遍", lambda: t.roll(25)),
                           ("光圈变了", lambda: (t.c.w16(0x090C637A, 800), t.roll(1))), ("焦距来回跳", lambda: t.roll(12, each=jumping)), ("停下", lambda: t.stop(1))):
            step()
            self.assertEqual((dirty, wrong), (set(), []), name)
            t.c.raw(up=1)
        clip = t.log().clips[-1]
        self.assertEqual((clip.names, clip.raw["aperture"][3], clip.jumps, clip.raw["frames"][0]), (1, 800, 1, 42), "这几样都真的变过，才说明得了什么")


class Again(unittest.TestCase):
    """拿着记录，在电脑上把判断原样重算一遍。"""
    def test_the_same_judgements(self):
        """各种帧率；中间有认不出脸的时候，半按着快门的时候，也有估距信不过、只好看清晰度的时候。存成表格再读回来的也一样。"""
        opened = 0
        for fps, more in ((24, {}), (48, {}), (60, {}), (24, dict(depth=None)), (24, dict(focal=85, f_number=1.8, nearest=7950, step=90, head_size=1.3)), (24, dict(depth=lambda r, off: estimate(r, off) - 3))):
            with self.subTest(fps=fps, **more):
                s = Watched(BOTH, WALK, fps=fps, rolling=lambda t: 1 < t < 5 or t > 5.5, face=lambda t, off: lapsing(t, off) or t < 6, head=lambda t, off: t < 11, seed=fps, **more).held(14, 14.8).run(17)
                clips = s.log().clips
                with tempfile.TemporaryDirectory() as d:
                    focuslog.save(s.log(), Path(d) / "a.csv")
                    self.assertEqual(focuslog.load(Path(d) / "a.csv").clips, clips)
                for clip in clips:
                    self.assertTrue(resumable(clip))
                    self.assertEqual(differences(clip, replay(clip)), [])
                self.assertGreater(sum(f.on and abs(f.added) > 0 for f in clips[1].frames), 15, "几乎没有跟，说明不了什么")
                opened += sum(f.freed or 0 for c in clips for f in c.frames)
        self.assertGreater(opened, 3, "没有放开过锁定")

    def test_when_the_face_is_missed(self):
        """脸漏认的时候，追焦还看主角的头有多大、身体认没认出来：换成大小不同的头框、只剩身体、什么都没有，喂回去判断都一样。竖着拍时记的也是头的宽，不是框的宽。"""
        def left(parts):
            return dict(face=lambda t, off: not 0.4 < t % 1.5 < 0.9, **{part: lambda t, off, stays=part in parts: stays or not 0.4 < t % 1.5 < 0.9 for part in ("head", "body")})
        for fps, size, parts, upright in ((24, 1.3, ("head", "body"), 0), (24, 0.8, ("head", "body"), 0), (24, 0.8, ("head", "body"), 1), (24, 1.0, ("body",), 0), (24, 1.0, (), 0), (60, 0.8, ("head",), 0),
                                          (60, 1.0, ("body",), 0)):
            with self.subTest(parts, fps=fps, head=size, upright=upright):
                (clip,) = Take(BOTH, WALK, fps=fps, seed=fps, head_size=size, prepare=tilted(upright), **left(parts)).run(12).log().clips
                missed = [f for f in clip.frames if f.seen and not f.face]
                self.assertGreater(len(missed), fps)
                self.assertEqual(Counter((f.head_w is not None, f.body_w is not None) for f in missed).most_common(1)[0][0], ("head" in parts, "body" in parts))
                self.assertTrue(resumable(clip))
                self.assertEqual(differences(clip, replay(clip)), [])
                self.assertTrue(any(f.on for f in missed), "漏认的时候没有在跟，说明不了什么")

    def test_a_body_box_that_is_left_behind(self):
        """最后只认得出头和身体，或者只剩身体，再什么都认不出：主角还留着的一秒半里，身体框是旧的。喂回去的脸、头、身体，每一帧都要和当时认没认出来一样。"""
        for left in ("头身", "身"):
            with self.subTest(left):
                now = lambda t: "脸头身" if t < 5 or t > 7.1 else left if t < 5.5 else ""
                s = Watched(BOTH, WALK, seed=2, **{part: lambda t, off, name=name: name in now(t) for part, name in (("face", "脸"), ("head", "头"), ("body", "身"))}).run(8)
                (clip,), c = s.log().clips, camera(BOTH)
                self.assertGreater(sum(f.body_w is not None and not then["parts"][2] for f, then in zip(clip.frames, s.copied) if then["parts"]), 24, "没有留下旧的身体框，说明不了什么")
                for k, (f, then) in enumerate(zip(clip.frames, s.copied)):
                    read_back(c, f)
                    self.assertEqual([v < 15 for v in c.read(VAR["people"] + 488 * f.person + 4, 3)] if f.person is not None else None, then["parts"], k)
                self.assertEqual(differences(clip, replay(clip)), [])

    def test_a_lens_that_steps(self):
        """不微动的镜头，那时的估距也记下了，喂回去判断还是一样：追焦只听微动时的，一次都不起步。"""
        for fps in (24, 50):
            (clip,) = Watched(BOTH, CLOSER, fps=fps, seed=fps, **STEPS).held(4, 4.5).run(9).log().clips
            self.assertGreater(sum(f.off is not None for f in clip.frames), 2 * fps)
            self.assertTrue(resumable(clip))
            again = replay(clip)
            self.assertEqual((differences(clip, again), focuslog.starts(again), {f.told for f in again.frames}), ([], [], {0}))

    def test_from_the_very_first_frame(self):
        """开录时正半按着快门，或者已经在跟：镜头的几个数、在不在跟，都接着当时的，不会多出几帧不一样，也不会多起步一次。"""
        for name, start, held, at_first in (("半按着快门", 5.2, (5, 6), (0, 0)), ("已经在跟", 5, (99, 99), (1, 1))):
            with self.subTest(name):
                clip = Watched(BOTH, WALK, seed=3, rolling=lambda t: start < t < 9).held(*held).run(9.2).log().clips[0]
                self.assertEqual(((clip.frames[0].ran, clip.frames[0].on), resumable(clip)), (at_first, True))
                again = replay(clip)
                self.assertEqual((differences(clip, again), focuslog.starts(again)), ([], focuslog.starts(clip)))

    def test_a_changed_rule_shows(self):
        """读数改了一点，判断就不一样：真的在重算，不是把记下的抄了一遍。"""
        (clip,) = Take(BOTH, WALK, seed=2).run(9).log().clips
        start = focuslog.starts(clip)[0]
        for f in clip.frames[start - 12:]:
            f.sharp = f.fine = 8000
        again = replay(clip)
        self.assertNotIn(start, focuslog.starts(again))
        self.assertTrue(any(title == "在跟" for _, title, *_ in differences(clip, again)))

    def test_what_it_would_have_done(self):
        """当时没有开追焦：看现在的固件会在哪里起步。没有开头的状态，从头认识。"""
        (clip,) = Take(LOG, WALK, seed=2).run(9).log().clips
        self.assertFalse(resumable(clip))
        first = focuslog.starts(replay(clip))[0]
        self.assertTrue(4000 < clip.frames[first].ms < 5500, "第 4 秒开始走")

    def test_the_command(self):
        shots = [Take(v, WALK, seed=2, rolling=lambda t: t < 7).run(7.2).log() for v in (BOTH, LOG)]
        shots.append(focuslog.Log("9.9", shots[0].clips, shots[0].total, shots[0].made))
        with tempfile.TemporaryDirectory() as d, mock.patch("builtins.print") as said:
            for name, log in zip("abc", shots):
                focuslog.save(log, Path(d) / f"{name}.csv")
                main(Path(d) / f"{name}.csv")
        text = "\n".join(str(c.args[0]) for c in said.call_args_list)
        self.assertIn("每帧的判断和相机上记下的一模一样", text)
        self.assertIn("当时没有开追焦。现在的固件在这段素材上，会在这几秒起步：", text)
        self.assertEqual(text.count("现在的固件是"), 1, "是同一版的不用说")
        self.assertIn(f"这份是 9.9 记下的，现在的固件是 {info()['build']}：", text)


class Told(unittest.TestCase):
    """按段的小结：说得出数，不对劲的直接说；没有不对劲的，就一句“注意”都没有。"""
    @staticmethod
    def clip(values=LOG, metres=WALK, seconds=9, cls=Take, **more):
        """录 seconds 秒，停下。"""
        return cls(values, metres, **{**dict(seed=2, rolling=lambda t: t < seconds), **more}).run(seconds + 0.2).log().clips[0]

    @staticmethod
    def text(clip): return "\n".join(focuslog.summary(focuslog.Log("x", [clip], len(clip.frames), 1)))

    MOVIE = lambda c, rate=1: (c.w8(0x090C9408 + 0x187, rate), c.w8(0x090C9408 + 0x18A, 5))         # 4K，帧率的编号见 tools/camera.py 的 RATES：1 是 24p，5 是 48p

    def test_nothing_is_wrong(self):
        for values, fps, rate in ((LOG, 24, 1), (BOTH, 48, 5)):
            clip = self.clip(values, fps=fps, prepare=lambda c, rate=rate: Told.MOVIE(c, rate))
            self.assertEqual((focuslog.troubles(clip), focuslog.stuck(clip)), (([], []), []))
            text = self.text(clip)
            for bad in ("注意", "要改", "！", "一步一步"):
                self.assertNotIn(bad, text)
            for want in (f"第 1 段：9.0 秒，{9 * fps - 1} 帧，", f"4K {fps}p 全画幅", "50 毫米，种类 5（通信方式 1），f/2.8，一个焦深 28 格，28 微米", "认脸：每秒漏认 0.00 秒", "微动的帧里", "人脸追焦开" if values is BOTH else "人脸追焦关",
                         "核对电脑上模拟时的假设，50 毫米，种类 5（通信方式 1）、f/2.8，第 1 段合起来看：", "微动幅度：人站着时", "光圈：镜头报的和对焦抄走的是 761 和 761，合 f/2.80", "焦距：三处是 50/50/50 毫米", "没有当作在变焦"):
                self.assertIn(want, text)

    def test_the_trial_clip(self):
        """先试的几秒：人站着，对好了焦才录，整段都锁着。这样很平常，不能说镜头不能用。"""
        for kind in (5, 4):
            clip = self.clip(metres=STILL, seed=1, kind=kind, rolling=lambda t: 6 <= t < 11, seconds=11, prepare=Told.MOVIE)
            self.assertEqual(({f.state for f in clip.frames}, focuslog.troubles(clip)), ({4}, ([], [])))
            self.assertIn("对焦状态：锁定 100%\n", self.text(clip))

    def test_a_lens_that_steps(self):
        """不微动的镜头：说它怎么走，追焦不起作用，微动的那几条不核对，也不当成不对劲。"""
        class Stepped(Take):
            steps = ()

            def _command(self, what):
                got = super()._command(what)
                if what == STEP:
                    self.steps += abs(self.command[1]),
                return got
        s = Stepped(BOTH, path((0, 3), (4, 3), (6.4, .7), (10, .7), (12.4, 3), (16, 3)), seed=3, rolling=lambda t: t < 16, prepare=Told.MOVIE, **STEPS).run(16.2)
        (clip,) = s.log().clips
        self.assertEqual((focuslog.troubles(clip), focuslog.starts(clip)), (([], []), []))
        typical, most, apart = focuslog.gait(clip)
        steps = [v / 27.5 for v in s.steps if v]
        self.assertAlmostEqual(typical, focuslog.median(steps), delta=0.05)
        self.assertAlmostEqual(most, max(steps), delta=0.01)
        self.assertEqual(apart, 2)
        text = self.text(clip)
        for want in ("28 毫米，种类 4（通信方式 1），f/2.8", "对焦状态：一步一步走 ", "这一种镜头不微动，一步一步地走。人脸追焦对它不起作用，开不开都一样", f"一步多半是 {typical:.1f} 个焦深，最大 {most:.1f} 个，隔 2 帧走一步",
                     "估距：走着的帧里 ", "人不走动时，说的地方比镜头停的偏 ", "追焦起步 0 次", "清晰度掉一半：离焦 ", "光圈：镜头报的和对焦抄走的是 761 和 761"):
            self.assertIn(want, text)
        for bad in ("微动幅度", "注意", "要改", "！"):
            self.assertNotIn(bad, text)
        clip.lens_kind = 6
        self.assertIn("这一种镜头不微动", self.text(clip))

    def test_a_lens_that_should_not_wobble_does(self):
        """种类 4 不微动，依据是代码，和相机上看过的一小段。录像时真的微动过的话，大声说出来，别的话也不能再照着“不微动”说。"""
        clip = self.clip(BOTH, CLOSER, 10, seed=3, **STEPS)
        self.assertNotIn("！", self.text(clip))
        for f in clip.frames[40:60]:
            f.state = 2
        text = self.text(clip)
        self.assertEqual(text.split("\n")[2], "！！！第 1 段：种类 4 的镜头录像时微动了（20 帧）。照原厂代码推，它从来不微动：这一条推错了，人脸追焦对它也起作用，开着追焦的几段要补拍")
        self.assertNotIn("开不开都一样", text)
        self.assertNotIn("！", self.text(self.clip(seconds=5)), "种类 5 本来就微动")

    def test_a_lens_that_does_not_get_going(self):
        """停在哪一步，在等什么。"""
        clip = self.clip(LOG, CLOSER, 5, kind=4, focal=28, prepare=lambda c: c.w8(0x090C6311, 0))
        self.assertIn("对焦停在第 0 步不走，最长 4.9 秒：原厂一直说上一格画面不能用", self.text(clip))
        for stage, usable, fresh, order, why in ((0, 1, 1, 3, "在等镜头把上一条命令做完"), (8, 1, 0, 3, "没有等到新的画面"), (5, 1, 1, 6, "不知道在等什么")):
            c = made(120, state=1, stage=lambda k: stage if 20 <= k < 80 else 7 + k % 2, usable=usable, fresh=fresh, order=order, kind=4)
            self.assertEqual(focuslog.halted(c), f"对焦停在第 {stage} 步不走，最长 2.5 秒：{why}")
        self.assertIsNone(focuslog.halted(made(120, state=1, stage=lambda k: 7 + k % 2, kind=4)))

    def test_why_there_was_no_wobble(self):
        """会微动的镜头整段没有微动：能改的说怎么改。"""
        slow = self.clip(LOG, WALK, 5, fps=50, prepare=lambda c: (Told.MOVIE(c, 6), c.w8(0x090C6311, 1), c.w16(0x090C638C, 1)))
        self.assertEqual(slow.exposure, 2)
        fast = self.clip(LOG, WALK, 3, fps=120, prepare=lambda c: (Told.MOVIE(c, 9), c.w8(0x090C6311, 1)))
        odd = made(120, state=1)
        for clip, kind, want in ((slow, 0, "整段没有微动过：快门比一帧还慢"), (fast, 0, "整段没有微动过：传感器每秒读超过 60 帧"), (odd, 1, "整段没有微动过：对焦状态是 1，原厂对这支镜头用的是别的办法")):
            self.assertEqual([want in "".join(lines) for lines in focuslog.troubles(clip)], [kind == 0, kind == 1], want)

    def test_every_item_of_a_clip(self):
        """每段的说明里，每一项都来自它该来的地方：各放一个不同的数，读回来要一样。"""
        t = Tape(BOTH)
        c = t.c
        for write, at, value in ((c.w8, 0x090C95E2, 7), (c.w8, 0x090C95E3, 2), (c.w8, 0x090C958F, 5), (c.w8, 0x090C9592, 6), (c.w8, 0x090C94BB, 2), (c.w8, 0x090C94AE, 1), (c.w8, 0x090C9454, 0x19), (c.w8, 0x090C946F, 4), (c.w8, 0x090C6133, 200), (c.w8, 0x090C6130, 6),
                                 (c.w32, 0x08AA9558, 3), (c.w16, 0x08B263A2, 9), (c.w16, 0x08CC553A, 0x8C), (c.w16, 0x090C5EB0, 0x31), (c.w16, 0x090C637A, 794), (c.w16, 0x08B26396, 790), (c.w16, 0x090C66C6, 433), (c.w16, 0x090C66C4, 435), (c.w16, 0x090C6700, 50), (c.w16, 0x090C61EC, 51), (c.w16, 0x08B261F4, 52), (c.w32, 0x08B261E8, 70_000)):
            write(at, value)
        c.answers.update({FOCAL: 503, 0x0661329A: 29, 0x0665CE94: 480})
        (clip,) = t.named(1, 101, 7).roll(40).stop().log().clips
        want = dict(first=(0,), frames=(40,), boot=(clip.boot,), follows=(1,), speed=(7,), sensitivity=(2,), rate=(5,), size=(6,), region=(2,), dial=(1,), areas=(0x19,), mode=(4,), unit=(200,), lens_kind=(6,), slot=(1, 0, 1), jumps=(0,), quality=(0x8C,), estimates=(0x31,),
                    aperture=(794, 790, 794, 794), widest=(433, 435), focal=(50, 51, 52), protocol=(3,), exposure=(9,), names=(0,), focal_times=(70_000,), lens=(503, 1050, NEAREST, 29, 480), name=(101 << 16 | 7, 0, 101 << 16 | 7))
        self.assertEqual({k: v for k, v in clip.raw.items() if k not in ("start", "stop")}, want)
        self.assertEqual({(f.focal, f.far, f.nearest, f.depth, f.step) for f in clip.frames}, {(503, 1050, NEAREST, 29, 480)})
        told = focuslog.facts(clip)
        self.assertEqual({k: told[k] for k in ("规格", "人脸追焦", "录像文件", "镜头", "行程", "给不给估距", "对焦速度、灵敏度")},
                         {"规格": "C4K 48p APS-C", "人脸追焦": "开", "录像文件": "P1010007", "镜头": "50 毫米，种类 6（通信方式 3）", "行程": "1050 到 3950", "给不给估距": "给", "对焦速度、灵敏度": "+2、-1"})
        self.assertIn("焦距：三处是 50/51/52 毫米，它的若干倍是 70000（1372.55 倍）", "\n".join(focuslog.checks([clip])))

    def test_the_wobble_is_checked(self):
        """台架里微动往两边各走命令的一个幅度。真机上要是只走半个，看得出来，还说得出是一半。"""
        class Half(Take):
            def _travel(self):
                if self.command and self.command[0] == "wobble":
                    self.command = "wobble", self.command[1] / 2, self.command[2]
                return super()._travel()
        for f_number, wide in ((2.8, (18, 30)), (5.6, (40, 60))):
            for cls, times, said in ((Take, 1, "和模拟的一样"), (Half, 0.5, "只有模拟的一半")):
                with self.subTest(f_number=f_number, times=times):
                    clip = self.clip(cls=cls, f_number=f_number)
                    fit, line = focuslog.wobble([clip]), focuslog.checks([clip])[0]
                    self.assertAlmostEqual(fit.wide, times, delta=0.06)
                    self.assertAlmostEqual(fit.middle, 1, delta=0.06)
                    self.assertEqual(fit.late, 2)
                    self.assertIn(said, line)
                    apart = float(line.split("相邻两帧差 ")[1].split(" 格")[0])
                    self.assertTrue(wide[0] <= apart <= wide[1] if times == 1 else apart < wide[0], apart)

    def test_the_sharpness_is_checked(self):
        """清晰度掉一半时离焦多少：台架里填多少，量出来约多 15 微米，那是估距粗，近处说不准往哪边偏。同一档光圈的几段合起来算。"""
        way = path((0, 5), (3, 5), (5.9, 1.5), (9, 1.5), (11.9, 5), (15, 5))
        for f_number, blur in ((2.8, (65, 100)), (2.8, (110, 170)), (5.6, (65, 100))):
            clips = [self.clip(metres=way, seconds=15, f_number=f_number, blur=blur, seed=seed) for seed in (2, 3)]
            for name, half in zip(("sharp", "fine"), blur):
                got = focuslog.half_sharp(clips, name) * focuslog.microns(clips[0])
                self.assertAlmostEqual(got, half * f_number / 2.8 + 15, delta=half * f_number / 2.8 * 0.15, msg=(f_number, blur, name))
            told = focuslog.checks(clips)[-1]
            self.assertIn("照模拟时的假设，这样量出来应当是 " + {2.8: "80、115", 5.6: "145、215"}[f_number], told)
        self.assertIn("清晰度掉一半：没有糊到那么多", self.text(self.clip(metres=STILL, seconds=5)))

    def test_the_units_of_the_lens(self):
        """镜头位置的一格是多少微米，每支镜头不一样，从原厂的焦深反推。这几个数是一支 16-28 毫米镜头在 19.6 毫米、f/2.8 时报的：一格 0.64 微米。"""
        clip = self.clip(seconds=3, prepare=lambda c: (c.w16(0x090C637A, 794), c.w16(0x090C66C6, 790), c.w16(0x090C6700, 20)))
        for f in clip.frames:
            f.depth, f.focal = 45, 196
        self.assertAlmostEqual(focuslog.microns(clip), 0.64, delta=0.01)
        self.assertAlmostEqual(focuslog.clear(clip) * focuslog.microns(clip), 30 * focuslog.f_number(794), delta=0.01)
        clip.raw["aperture"] = (0, 0, 0, 0)
        self.assertEqual((focuslog.microns(clip), focuslog.clear(clip)), (None, 136.5), "光圈没有读到，照样知道多少格以内算清楚")
        clip.raw["lens_kind"], clip.raw["aperture"] = (1,), (761,) * 4
        self.assertAlmostEqual(focuslog.clear(clip), 84, delta=0.1)

    def test_a_lens_that_is_stopped_down(self):
        """原厂给的焦深，照的是镜头最大的光圈，收了光圈也不变：f/1.8 的镜头收到 f/2.8，和 f/2.8 的镜头开到最大，核对出来要一样。"""
        way = path((0, 5), (3, 5), (5.9, 1.5), (9, 1.5), (11.9, 5), (15, 5))
        for widest, f_number, read, said in ((1.8, 2.8, 17, "f/2.8（镜头最大 f/1.8），一个焦深 27 格，28 微米"), (2.8, 5.6, 27, "f/5.6（镜头最大 f/2.8），一个焦深 55 格，56 微米"), (2.8, 2.9, 27, "f/2.9，一个焦深 28 格，29 微米")):
            with self.subTest(widest=widest, f_number=f_number):
                clips = [self.clip(metres=way, seconds=15, f_number=f_number, widest=widest, seed=seed, prepare=Told.MOVIE) for seed in (2, 3)]
                self.assertEqual({f.depth for c in clips for f in c.frames}, {read})
                self.assertAlmostEqual(focuslog.microns(clips[0]), 1, delta=0.04)
                self.assertAlmostEqual(focuslog.clear(clips[0]), 30 * f_number, delta=0.04 * 30 * f_number)
                self.assertEqual(focuslog.troubles(clips[0])[0], [])
                self.assertIn(said, self.text(clips[0]))
                wobble, aperture, _, half = focuslog.checks(clips)
                self.assertTrue(0.7 <= float(wobble.split(" 格，")[1].split(" ")[0]) <= 1.1, wobble)
                self.assertIn("和模拟的一样", wobble)
                self.assertIn(f"合 f/{f_number:.2f}，两个一样才对；镜头最大的是 {round(512 * math.log2(widest))}，合 f/{widest:.2f}", aperture)
                for got, blur in zip(map(float, re.findall("([0-9]+) 微米", half)), (65, 100)):
                    self.assertAlmostEqual(got, blur * f_number / 2.8 + 15, delta=blur * f_number / 2.8 * 0.15)

    def test_which_clips_belong_together(self):
        """同一支镜头、同一档光圈的合起来核对。光圈报的数自己会跳一点。"""
        clip, clips = self.clip(seconds=3), []
        for focal, av, depth in ((50, 761, 27), (50, 765, 27), (50, 1273, 27), (28, 761, 27), (50, 750, 27), (50, 761, 40)):
            c = copy.deepcopy(clip)
            c.raw["focal"], c.raw["aperture"] = (focal,) * 3, (av,) * 4
            for f in c.frames:
                f.depth = depth
            clips.append(c)
        self.assertEqual([[clips.index(c) for c in g] for g in focuslog.together(clips)], [[0, 1, 4], [2], [3], [5]])
        clip.raw["aperture"] = (761, 761, 755, 770)
        self.assertNotIn("光圈中途变过", self.text(clip))

    def said(self, clip, want, fix):
        """want 在“要改”里，或者在“注意”里，只在一处。"""
        self.assertEqual([want in "\n".join(lines) for lines in focuslog.troubles(clip)], [fix, not fix], want)
        self.assertRegex(self.text(clip), f"\n  {'要改' if fix else '注意'}：.*{re.escape(want)}")

    def test_what_is_wrong_is_said(self):
        """台架里真的弄出这样的情形。改一下设置就好的说“要改”，别的说“注意”。"""
        nobody = lambda t, off: False
        cases = ((1, "光圈读到 0", dict(prepare=lambda c: c.w16(0x090C637A, 0))), (0, "这支镜头不给估距", dict(depth=None)), (1, "整段没有人脸框", dict(face=nobody, head=nobody, body=nobody)),
                 (1, "有人脸框，却没有一帧是当时认出来的脸", dict(face=nobody)), (1, "对焦区域不是人脸识别（编号 1）", dict(prepare=lambda c: c.w8(0x090C9454, 1))), (1, "不是 0，是 +2 和 -1", dict(prepare=lambda c: (c.w8(0x090C95E2, 7), c.w8(0x090C95E3, 2)))),
                 (0, "规格却是 59.94", dict(prepare=lambda c: c.w8(0x090C9408 + 0x187, 7))), (1, "传感器每秒读 48 帧，是录像的两倍，每读一帧都对一次焦：相机只留得住最后 80 秒", dict(fps=48, prepare=lambda c: c.w8(0x090C9408 + 0x187, 1))),
                 (0, "镜头不报行程", dict(prepare=lambda c: (c.w32(0x08AA9558, 0), [c.w32(0x0A092458 + 4 * i, v) for i, v in {0: 0xC0000000, 1: 0xC00000C8, 10: 0x3FFFFF37, 11: 0x3FFFFFFF}.items()]))))
        for fix, want, more in cases:
            with self.subTest(want):
                clip = self.clip(seconds=5, **more)
                self.said(clip, want, bool(fix))
                if "行程" in want:
                    self.assertEqual({(f.far, f.nearest) for f in clip.frames}, {(0xC00000C8 - (1 << 32), 0x3FFFFF37)}, "有正有负的数")
                self.assertEqual("有漏掉的" in self.text(clip), "规格却是" in want)
        s = Watched(LOG, STILL, seed=2).held(2, 3.5).run(5)
        self.said(s.log().clips[0], "有 36 帧（1.5 秒）连续对焦没有在跑：锁着焦点、半按着快门，或者在手动对焦", False)
        s = Take(LOG, STILL, seed=2)
        for _ in range(24 * 5):
            s.focal = 50 if s.n < 60 else 60
            s.frame()
        self.assertRegex(self.text(s.log().clips[0]), "注意：有 [0-9]+ 帧原厂当作正在变焦")

    def test_the_other_things_that_are_said(self):
        """别的几句：各改一处就该出来，不改就没有。"""
        def files(c): c.raw["name"], c.raw["names"] = (0, 100 << 16 | 1, 100 << 16 | 2), (2,)
        def raw(**values): return lambda c: c.raw.update({k: v if isinstance(v, tuple) else (v,) for k, v in values.items()})
        def frames(start, **values): return lambda c: [setattr(f, k, v) for f in c.frames[start:] for k, v in values.items()]
        self.assertEqual(focuslog.troubles(made(120)), ([], []))
        for fix, want, change in ((1, "光圈中途变过", raw(aperture=(761, 761, 700, 761))), (1, "对焦方式不是 AFC（编号 4）", raw(mode=4)), (0, "镜头最大的光圈读到 0", raw(widest=(0, 0))), (0, "镜头最大的光圈读到 f/4.0，比现在的 f/2.8 还小", raw(widest=(1024, 1024))), (0, "认人头和身体的网络没有在跑", frames(0, network=0)), (0, "对焦看的有 67% 不是第 0 区", frames(40, zone=3)),
                                  (0, "中间断过，最长 0.7 秒", lambda c: setattr(c.frames[50], "dt", 700)), (0, "没有看到它停", raw(frames=0)), (0, "录像分成了几个文件", files), (0, "这种镜头原厂不算焦深", raw(lens_kind=1)), (0, "这支镜头是种类 7，电脑上没有模拟过", raw(lens_kind=7)),
                                  (0, "开头的 5 帧已经被后面的盖掉了", lambda c: setattr(c, "lost", 5)), (0, "无穷远、一帧最多走一直在来回跳", raw(jumps=0b10010)), (0, "焦深、焦距、行程那几列前面的数不准", lambda c: setattr(c, "whole", False)),
                                  (0, "估距的答案 99 帧里只换了 1 次", lambda c: [setattr(f, k, v) for n, f in enumerate(c.frames[20:]) for k, v in dict(off=0.5, goal=2000 + n // 60).items()]),
                                  (1, "整段连续对焦都没有在跑", frames(0, ran=0)), (0, "有 60 帧（2.5 秒）连续对焦没有在跑", frames(60, ran=0))):
            clip = made(120)
            change(clip)
            self.said(clip, want, bool(fix))
        self.said(made(240, zone=lambda k: 3 if k < 5 else 0), "对焦看的有 2% 不是第 0 区", False)
        self.assertEqual(focuslog.troubles(made(240, zone=lambda k: 3 if k < 2 else 0)), ([], []), "只有一两帧，不用说")
        clip = made(120, state=lambda k: 3 if 30 <= k < 40 or 60 <= k < 70 else 2)
        self.assertIn("对焦状态：微动 83%、从头扫 17%，从头扫过 2 次", self.text(clip))

    def test_a_clip_of_one_frame(self):
        """刚按下录像键就关了机，只有一两帧，或者一帧都没有留下：也要说得出话来。"""
        for n in (0, 1, 2, 3):
            clip = made(n)
            clip.raw["frames"] = (0,)
            self.assertIn(f"秒，没有看到它停，{n} 帧，", self.text(clip))
            self.assertEqual(len(focuslog.roll(focuslog.Log("x", [clip], n, 1))), 1)
        self.assertIn("第 1 段：", self.text(made(48, ms=lambda k: 42 * k + k // 16 * 100_000, dt=lambda k: 42 if k % 16 else 100_042)), "两帧隔得离谱，也不能停在半路")
        for step in (lambda t: t.roll(1), lambda t: t.roll(1).stop(1), lambda t: t.roll(2)):
            t = Tape(BOTH).roll(3).stop()
            step(t)
            self.assertIn("第 2 段：", "\n".join(focuslog.summary(t.log())))

    def test_the_numbers(self):
        """小结里的几个数，拿造出来的帧直接算一遍。"""
        F = lambda **more: made(240, **more)
        due = F(off=lambda k: None if k % 4 == 0 else 0.5, goal=lambda k: None if k % 4 == 0 else 2000, state=lambda k: 4 if k >= 200 else 2)
        self.assertEqual(focuslog.answers(due), (114, 152), "开头两秒、锁定的 40 帧不算")
        self.assertEqual(focuslog.renewed(F(off=0.5, goal=lambda k: 2000 + k // 2, state=lambda k: 4 if k >= 200 else 2)), (99, 199))
        walking = F(kind=4, state=1, stage=lambda k: 7 + k % 2 if k >= 100 else 3, off=1.0, goal=2000)
        self.assertEqual(focuslog.answers(walking), (140, 140), "走到第 7、8 步以前，那里放的还是以前的答案")
        self.assertEqual(focuslog.farthest(F(lens=lambda k: 2000 + (90 if k == 77 else 7 * (k % 2)))), 90)
        width, each_second, seconds = focuslog.swing(F(lens=lambda k: 2000 + 55 * (k // 4 % 2)), [k < 120 or k >= 130 for k in range(240)])
        self.assertAlmostEqual(width, 2, delta=0.01)
        self.assertAlmostEqual(each_second, 2 * 24 / 4, delta=0.7)
        self.assertAlmostEqual(seconds, 5 + 110 / 24 - 1, delta=0.1, msg="刚停下的头一秒不算")
        self.assertIsNone(focuslog.swing(F(), [100 <= k < 150 for k in range(240)]), "刚停下的一秒去掉，剩下的只有一秒，太短")
        leaning = F(lens=lambda k: 2000 + 55 * (k // 4 % 2) + (220 if 100 <= k < 130 else 0))
        self.assertAlmostEqual(focuslog.swing(leaning, [True] * 240)[0], 2, delta=0.01, msg="中间前倾一下，镜头跟着走的那一趟不算")
        shaking = F(half=lambda k: k // 40 % 2, wobble=30, near=lambda k: k // 2 % 2, narrow=0, lens=lambda k: 2000 + sum(j // 40 % 2 for j in range(k - 1)) + 30 * ((k - 2) // 2 % 2 * 2 - 1))
        self.assertLess(focuslog.swing(shaking, [k < 40 for k in range(240)])[0], 0.1, "微动自己来回的不算，只看它的中心")
        ratio, loose, n = focuslog.head_ratio(F(box=60, head_w=lambda k: 100 if k % 2 else 96, head_h=lambda k: 130 if k % 2 else 88, face=lambda k: k < 100))
        self.assertEqual((round(ratio, 6), n), (1.225, 100), "只看宽，乘 75%：75 和 72，各一半")
        self.assertAlmostEqual(loose, 1.4826 * 0.025, delta=0.001)
        bias, scatter = focuslog.calm(F(off=0.1, goal=lambda k: 2000 + 27.5 * (1 + (k % 3 - 1) * 0.5), lens=2000), [True] * 240)
        self.assertAlmostEqual(bias, 1, delta=0.01)
        self.assertAlmostEqual(scatter, 1.4826 * 0.5, delta=0.01)
        self.assertEqual(focuslog.gait(F(kind=4, state=1, pace=lambda k: None if k % 3 else 55 if k % 2 else -110)), (3.0, 4.0, 3))
        self.assertEqual(focuslog.starts(F(on=lambda k: k < 10 or 50 <= k < 60 or 90 <= k)), [50, 90], "开录时已经在跟的，不是这一段里起步的")
        following = F(on=lambda k: k < 10 or 50 <= k, off=0.1, goal=2000, told=lambda k: k >= 180, lens=lambda k: 2000 + (55 if k == 77 else 0))
        following.raw["follows"] = (1,)
        text = self.text(following)
        self.assertIn("  追焦起步 1 次（第 2.1 秒），信得过估距的有 25% 的帧", text)
        self.assertIn("这一段里最快的一帧走了 55 格，2.0 个焦深\n", text)
        text = self.text(F(off=0.1, goal=2027, kind=4, state=1, stage=lambda k: 7 + k % 2, pace=lambda k: 55 if k % 2 else None))
        self.assertIn("  估距：走着的帧里 100% 有答案；人不走动时，说的地方比镜头停的偏 +1.0 个焦深（正的是更近），散 0.0 个\n", text)
        self.assertIn("  一步一步走：一步多半是 2.0 个焦深，最大 2.0 个，隔 2 帧走一步\n", text)

    def test_the_two_ways_a_long_fast_lens_goes_wrong(self):
        """来回甩过了头，锁在糊的地方；估距一直没有核对完，只照着框走。"""
        clip = self.clip(BOTH, seconds=9)
        F = clip.frames
        for k in range(100, 180):
            F[k].state, F[k].sharp = 4, 900
        for k in range(88, 100):
            F[k].added = 200 * (-1) ** (k // 2)
        self.assertRegex("\n".join(focuslog.stuck(clip)), "第 4.2 秒起，锁在糊的地方 3.3 秒，在那以前追焦来回推了 [0-9]+ 次：是甩过了头")
        for f in F[145:180]:
            f.sharp = 8000
        self.assertEqual(focuslog.stuck(clip), [], "不到两秒就清楚了，不算")
        for f in F[145:180]:
            f.sharp = 900
        for k in range(88, 100):
            F[k].added = 0
        self.assertEqual(focuslog.stuck(clip), [], "没有甩过，只是锁得不对，不算这一种")
        for k, f in enumerate(F):
            f.on, f.told = int(20 <= k < 120), 0
        self.assertEqual(focuslog.stuck(clip), ["第 0.8 秒起，追了 4.2 秒，估距一直没有核对完，只照着框走"])
        for k, f in enumerate(F):
            f.face, f.head_w = int(k % 10 < 3), 60 + k % 7 if k % 10 < 8 else None
        self.assertEqual(focuslog.stuck(clip), ["第 0.8 秒起，追了 3.3 秒，估距一直没有核对完，只照着框走"], "脸时有时无，头框一直在变，偶尔什么都认不出：还是同一种")

    def test_nobody_to_follow(self):
        """他背过身去以后，还算在跟，可是没有框带着走，追焦已经放手：不能说成“只照着框走”。"""
        gone = lambda t, off: t < 3.6
        for depth in (estimate, None):
            with self.subTest(depth=depth):
                clip = self.clip(BOTH, TOWARD, 11, face=gone, head=gone, depth=depth)
                self.assertGreater(sum(f.on and not f.told and f.ms > 3700 for f in clip.frames), 72, "没有三秒，说明不了什么")
                self.assertEqual(focuslog.stuck(clip), [])

    def test_standing_and_walking(self):
        """站着的时候镜头来回多少，不把走动、刚停下还在追的那一秒算进去。"""
        clip = self.clip(seconds=14)
        still = focuslog.standing([f.box or None for f in clip.frames], [f.ms for f in clip.frames])
        at = lambda t: still[round(t * 24)]
        self.assertEqual([at(t) for t in (2, 3, 4.8, 5.5, 7, 8, 10, 11, 12.5, 13)], [True, True, False, False, True, True, False, False, True, True])
        ways = focuslog.heading([f.box for f in clip.frames], [f.ms for f in clip.frames])
        for t, before, after in ((4, 0, 1), (6, 1, 0), (9, 0, -1), (11.5, -1, 0)):         # 框晚 0.1 秒，所以往后挪一点看
            self.assertEqual((ways[round((t - 0.15) * 24)], ways[round((t + 0.35) * 24)]), (before, after), f"第 {t} 秒起步或者停下，要认得准")
        width, each_second, seconds = focuslog.swing(clip, still)
        self.assertLess(width, 2.4)
        self.assertTrue(5.5 < seconds < 7.5, "刚停下还在追的一秒也算进去，就有 9 秒，来回也大一倍")

    def test_sitting_and_talking(self):
        """坐着说话：头一直在动，框也就一直在变，照样看得出镜头来回多少；中间前倾一下，镜头跟着走的那一趟不算在里面。"""
        (sway, turning, *_), lean = talking(2, 105), there_and_back(11, 0.6, 2.4)
        clip = self.clip(metres=lambda t: sway(t) - 0.3 * lean(t), seconds=25, **turning)
        ms, sizes, at = [f.ms for f in clip.frames], [f.box or None for f in clip.frames], sorted(focuslog.middles(clip))
        self.assertGreater((at[-30] - at[30]) / 27.5, 5, "前倾时镜头真的走过一趟")
        width, _, seconds = focuslog.swing(clip, focuslog.standing(sizes, ms))
        self.assertGreater(seconds, 10)
        self.assertTrue(0.5 < width < 3, width)
        self.assertIsNotNone(focuslog.calm(clip, focuslog.standing(sizes, ms)))

    def test_lapses(self):
        """一闪就回来的，和一秒以上的分开；头尾认不出的不算。"""
        clip = self.clip(seconds=5)
        for k, f in enumerate(clip.frames):
            f.face = int(not (k < 10 or 20 <= k < 28 or 50 <= k < 80 or k >= 110))
        brief, long, looked = focuslog.lapses(clip)
        self.assertEqual((len(brief), len(long)), (1, 1))
        self.assertAlmostEqual(brief[0], 8 * 41.7, delta=2)
        self.assertAlmostEqual(long[0], 30 * 41.7, delta=2)
        self.assertAlmostEqual(looked, 70 * 41.7, delta=45)


class Saved(unittest.TestCase):
    """./s5 cam 对焦.csv。"""
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def cam(self, c, *args, read=None):
        """接着相机 c 运行 ./s5 cam，返回（返回值，打印的全部内容，那条连线）。连线关了以后再读就是错。"""
        read, open_ = read or c and c.read, [True]

        def reading(at, size):
            self.assertTrue(open_[0], "已经断开了还在读")
            return read(at, size)
        with mock.patch.object(usb, "Link") as link, mock.patch("builtins.print") as said:
            link.return_value.__enter__.return_value.read = reading
            link.return_value.__exit__.side_effect = lambda *_: open_.__setitem__(0, False)
            code = cli.cmd_cam([str(self.folder / a) for a in args])
            return code, "\n".join(str(a) for call in said.call_args_list for a in call[0]), link

    def test_everything_is_kept(self):
        t = Take(BOTH, WALK, rolling=lambda t: t < 3 or 4 < t < 8, face=lapsing, seed=3).run(8.2)
        code, text, _ = self.cam(t.c, "对焦.csv")
        self.assertEqual((code, sorted(p.name for p in self.folder.iterdir())), (0, ["对焦-每段.csv", "对焦.csv", "对焦.mem"]))
        for want in ("对焦记录：一共 2 段，166 帧，都还在", "第 1 段：", "第 2 段：", "微动幅度：", "和电脑上的源码是同一版", "存好了：对焦.csv、对焦-每段.csv，原始的内存在 对焦.mem", "人脸追焦起步次数：1", "对焦记录（测试用）：开",
                     "镜头：焦距、无穷远和最近的位置、一个焦深、一帧最多走多远：50 毫米，1,050 到 3,950，27，没有报"):
            self.assertIn(want, text)
        self.assertRegex(text, "和拍的对一下：\n  第 1 段  [0-9.]+ 秒  不知道.*\n  第 2 段  [0-9.]+ 秒  不知道[^\n]*$", "最后几行是每段多长、是哪个文件")
        log = t.log()
        back = focuslog.load(self.folder / "对焦.csv")
        self.assertEqual((back.build, back.clips, back.total, back.made), (log.build, log.clips, log.total, log.made))
        lines = (self.folder / "对焦.csv").read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual((lines[0], len(lines)), (",".join(title for _, title in focuslog.COLUMNS), 1 + 166))
        told = (self.folder / "对焦-每段.csv").read_text(encoding="utf-8-sig")
        for want in ("第几段,1,2\n", "规格,", "光圈,f/2.8,f/2.8\n", "人脸追焦,开,开\n"):
            self.assertIn(want, told)

    def test_nothing_is_overwritten(self):
        """拍完一批读一次，再拍再读：前一次存下的不能盖掉，那几段可能已经不在相机里了。"""
        t = Tape().roll(30).stop()
        self.cam(t.c, "a.csv")
        with self.assertRaisesRegex(usb.CameraError, "已经有 a.csv、a-每段.csv、a.mem，换一个名字"):
            self.cam(t.c, "a.csv")

    def test_the_memory_can_be_read_again_without_the_camera(self):
        t = Tape(BOTH).roll(30).stop().roll(50).stop()
        self.cam(t.c, "a.csv")
        before = {p.name: p.read_bytes() for p in self.folder.iterdir()}
        for name in ("a.csv", "a-每段.csv"):
            (self.folder / name).unlink()
        code, text, link = self.cam(None, "a.mem")
        self.assertEqual((code, link.called, {p.name: p.read_bytes() for p in self.folder.iterdir()}), (0, False, before))
        self.assertIn("一共 2 段，80 帧", text)
        (self.folder / "b.mem").write_bytes(b"S5MEMORY123")
        with self.assertRaisesRegex(usb.CameraError, "不完整"):
            self.cam(None, "b.mem")
        with self.assertRaisesRegex(usb.CameraError, "^没有找到 .*/没有.mem$"):
            self.cam(None, "没有.mem")

    def test_another_version_in_the_camera(self):
        """相机上的程序和电脑上的源码对不上：解不开就整块存下来，说清楚怎么办，不拿错的格式去解。"""
        t = Tape().roll(30).stop()
        t.c.w32(layout.DIAG_AT + 4, 4000)
        code, text, _ = self.cam(t.c, "a.csv")
        self.assertEqual((code, [p.name for p in self.folder.iterdir()]), (1, ["a.mem"]))
        self.assertIn("换到编出那一版程序的源码，再运行 ./s5 cam", text)
        self.assertIn("相机上还是 1.0.0 的话，那一版没有对焦记录：把卡上的程序更新到这一版，取一次电池，在菜单里打开“录像 → 对焦记录（测试用）”，再录，存的时候换一个名字", text,
                      "1.0.0 的 ./s5 cam 不认 .mem，换到它的源码也读不出来；它存下的设置里没有这一项，更新以后是关着的")
        with mock.patch.object(Path, "home", lambda: self.folder):
            self.assertTrue(self.cam(None, "a.mem")[1].endswith("再运行 ./s5 cam ~/a.mem"), "贴到别处时不带用户名")
        memory = usb.Memory.load(self.folder / "a.mem")
        self.assertEqual(memory.read(layout.RAM_AT, layout.KEEP_AT - layout.RAM_AT), t.c.read(layout.RAM_AT, layout.KEEP_AT - layout.RAM_AT))
        rings = layout.DIAG_AT + next(offset for name, offset, *_ in usb.diag_fields() if name == "focus_rings")
        for k, value in ((0, 0x08000000), (1, layout.DIAG_AT), (2, 0), (3, 0)):         # 诊断区一样大，里面说的地方却不在我们的内存里
            t = Tape().roll(30).stop()
            t.c.w32(rings + 4 * k, value)
            with self.assertRaisesRegex(usb.CameraError, "对焦记录的开头对不上"):
                t.log()

    def test_the_source_has_changed_since(self):
        """电脑上的源码后来改过，还没有重新编：诊断区一样大，看不出来，格式却可能已经变了。最上面说，最后一行再说；原始的内存留着，可以重来。"""
        t = Tape().roll(30).stop()
        there = info()["build"]
        with mock.patch.object(build, "build_id", lambda: "9.9"):
            code, text, _ = self.cam(t.c, "c.csv")
            again = self.cam(None, "c.mem")
        self.assertIn(f"程序：{there}，相机上的程序是 {there}，电脑上的源码编出来是 9.9：不是同一版，下面的解读可能对不上", text)
        self.assertRegex(text.splitlines()[-1], f"^注意：相机上的程序是 {there}，电脑上的源码编出来是 9.9，不是同一版，上面的数可能是错的。原始的内存没有错")
        self.assertEqual((code, again[0], (self.folder / "c.mem").exists()), (1, 1, True))
        self.assertEqual(self.cam(None, "c.mem")[0], 0, "换回那一版源码就好了")
        self.assertIsNone(usb.other_version(t.c.read))

    def test_the_state_is_not_taken_from_another_version(self):
        """追焦的状态，每一版的样子不一定相同，长度一样也可能错位。不是同一版就不存它，重算时从头认识；换回那一版再读，就有了。"""
        t, taken = Tape(BOTH).roll(30).stop(), lambda: [len(c.state) for c in focuslog.load(self.folder / "a.csv").clips]
        with mock.patch.object(build, "build_id", lambda: "9.9"):
            self.assertEqual((self.cam(t.c, "a.csv")[0], taken()), (1, [0]))
        self.assertEqual((self.cam(None, "a.mem")[0], taken()), (0, [info()["sizes"]["g_follow"]]))

    def test_the_program_was_not_loaded(self):
        """加载器只管启动段：主程序没有读好时它也记着“已载入”，那块内存是乱的，不能去解。"""
        c = camera(LOG)
        self.assertTrue(usb.readable(c.read))
        c.w8(layout.LOADER_TABLE + 10, 0x82)
        self.assertFalse(usb.readable(c.read))

    def test_nothing_was_recorded(self):
        """忘了打开，或者取过电池：不能说“存好了”，也不留下空的表格，下次好用同一个名字。"""
        code, text, _ = self.cam(camera(LOG), "a.csv")
        self.assertEqual((code, list(self.folder.iterdir())), (1, []))
        self.assertNotIn("存好了", text)
        self.assertTrue(text.splitlines()[-1].startswith("没有记到任何一段，没有存表格"))
        self.assertEqual(self.cam(Tape().roll(30).stop().c, "a.csv")[0], 0)
        c = camera(LOG)
        with mock.patch.object(build, "build_id", lambda: "9.9"):
            code, text, _ = self.cam(c, "b.csv")
        self.assertEqual((code, (self.folder / "b.mem").exists()), (1, True), "不是同一版，也可能是没有读对：原始的内存要留着")
        self.assertIn("也可能是没有读对。原始的内存在 b.mem", text)
        (self.folder / "c.mem").write_bytes((self.folder / "b.mem").read_bytes())
        self.assertEqual((self.cam(None, "c.mem")[0], (self.folder / "c.mem").exists()), (1, True), "以前存下的不能删")

    def test_it_is_not_mentioned_to_those_who_never_used_it(self):
        """平常的 ./s5 cam 是看程序有没有载入的：没有用过对焦记录，就不提它，更不说到取电池。开着的，关掉以前录过的，才说。"""
        text = self.cam(camera({}))[1]
        self.assertIn("对焦记录（测试用）：关", text)
        self.assertNotIn("\n对焦记录：", text)
        self.assertNotIn("取过电池", text)
        self.assertRegex(self.cam(camera(LOG))[1], "\n\n对焦记录：没有。打开以后录像才会记；读出来以前取过电池，或者关机放了半天以上，也就没有了$")
        t = Tape().roll(30).stop()
        in_menu(t.c, "focus.log", 0)
        text = self.cam(t.c)[1]
        self.assertIn("对焦记录（测试用）：关", text)
        self.assertIn("\n对焦记录：一共 1 段，30 帧", text)

    def test_what_has_to_be_changed_is_repeated_at_the_end(self):
        """小结很长，先试的那一段有要改的，最后几行里也看得到是哪一段。"""
        t = Tape()
        t.c.w16(0x090C637A, 761), t.c.w8(0x090C946F, 4)
        t.roll(30).stop()
        t.c.w8(0x090C946F, 5)
        text = self.cam(t.named(0, 100, 7).roll(48).stop().c, "a.csv")[1]
        first, second = text.splitlines()[-2:]
        self.assertRegex(first, "^  第 1 段  1.2 秒  不知道  要改 [0-9] 处，见上面$")
        self.assertIn("第 2 段  2.0 秒  P1000007", second)
        self.assertEqual(int(first.split("要改 ")[1][0]) - 1, int(second.split("要改 ")[1][0]), "第二段改好了一处")

    def test_a_folder_that_is_not_there(self):
        with self.assertRaisesRegex(usb.CameraError, "没有的 这个文件夹不存在"):
            self.cam(None, "没有的/a.csv")

    def test_a_broken_connection(self):
        """读到一半断了：说清楚记录还在，先别取电池。什么都不留，好用同一个名字再来。"""
        t, n = Tape().roll(3000).stop(), [0]

        def read(at, size):
            n[0] += 1
            if n[0] > 40:
                raise usb.CameraError("数据传输失败")
            return t.c.read(at, size)
        with self.assertRaisesRegex(usb.CameraError, "数据传输失败。记录还在相机里：先别取电池，重新插上线再运行一次"):
            self.cam(t.c, "a.csv", read=read)
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertEqual(self.cam(t.c, "a.csv")[0], 0)

    def test_a_connection_broken_at_the_very_end(self):
        """我们的变量已经读完存好了，后面断了也不要紧。"""
        t = Tape().roll(300).stop()

        def read(at, size):
            if at >= layout.KEEP_AT + usb.BLOCK:
                raise usb.CameraError("数据传输失败")
            return t.c.read(at, size)
        code, text, _ = self.cam(t.c, "a.csv", read=read)
        self.assertEqual((code, len(focuslog.load(self.folder / "a.csv").clips[0].frames)), (0, 300))
        self.assertIn("取景：存下来的内存里没有", text)

    def test_nothing_is_read_twice(self):
        t, blocks = Tape().roll(4200).stop(), []
        self.cam(t.c, "a.csv", read=lambda at, size: blocks.append((at, size)) or t.c.read(at, size))
        self.assertEqual((len(blocks), {size for _, size in blocks}), (len(set(blocks)), {usb.BLOCK}))
        self.assertLess(len(blocks), 520, "一块约 25 毫秒")

    def test_the_memory_is_safe_before_anything_is_decoded(self):
        """解读出了错，原始的内存也已经在电脑上了。"""
        t = Tape().roll(30).stop()
        for where, what, name in ((focuslog, "read", "a"), (usb, "view", "b")):
            with mock.patch.object(where, what, side_effect=ZeroDivisionError), self.assertRaises(ZeroDivisionError):
                self.cam(t.c, f"{name}.csv")
            self.assertEqual([p.name for p in self.folder.glob(f"{name}*")], [f"{name}.mem"])
            self.assertEqual(self.cam(None, f"{name}.mem")[0], 0)

    def test_tables_that_were_changed(self):
        t = Tape().roll(30).stop()
        path = self.folder / "a.csv"
        focuslog.save(t.log(), path)
        whole = path.read_text(encoding="utf-8-sig")
        for text in ("", "a,b\n1,2\n", whole.replace("人脸框", "脸", 1), whole.replace("\n1,", "\n9,", 1), whole.replace(",41,", ",x,", 1)):
            path.write_text(text, encoding="utf-8")
            with self.assertRaisesRegex(usb.CameraError, "a.csv"):
                focuslog.load(path)
        with self.assertRaises(OSError):
            focuslog.load(self.folder / "没有.csv")


if __name__ == "__main__":
    unittest.main()
