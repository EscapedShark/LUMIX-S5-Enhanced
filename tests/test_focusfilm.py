"""对焦记录和成片对上。不压视频：记录来自台架，“逐帧的脸”照台架里每一格真的样子造，看算出来的数对不对得上真的。Vision 在真人的脸上准不准，这里看不出来。"""
import json
import math
import os
import random
import struct
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.focus import estimate, path, talking
from tests.focuslog import Take
from tests.test_focuslog import BOTH, LOG, STEPS, Watched, made
from tests.video import C4K, FHD, P24, UHD, Sensor
from tools import camera as usb
from tools import cli, focusfilm, focuslog, swift

ROOT = Path(__file__).resolve().parent.parent
WALK = path((0, 5), (4, 5), (5.1, 4), (8.1, 4), (9.4, 2.5), (12.4, 2.5), (13.3, 1.5), (16.3, 1.5), (19.4, 5), (23, 5))       # 5 米走到 1.5 米，每个记号停 3 秒，再倒着走回去
BEGIN, EARLY = 2, 6                             # 第几秒开始录；录像的第一帧比录像标记早几帧


def box(kind, *inside) -> bytes: return struct.pack(">I4s", 8 + sum(map(len, inside)), kind) + b"".join(inside)


def movie(frames, scale=24000, tick=1001) -> bytes:
    """只有文件头的录像：先是声音那一轨，画面在后，前面还有一大块画面数据。"""
    track = lambda kind, scale, long, *more: box(b"trak", box(b"mdia", box(b"mdhd", struct.pack(">6I", 0, 0, 0, scale, long, 0)), box(b"hdlr", struct.pack(">2I4s12x", 0, 0, kind)), *more))
    times = box(b"minf", box(b"stbl", box(b"stts", struct.pack(">4I", 0, 1, frames, tick))))
    return box(b"ftyp", b"qt  ") + struct.pack(">I4sQ", 1, b"mdat", 16 + 1000) + bytes(1000) + box(b"moov", box(b"mvhd", bytes(100)), track(b"soun", 48000, 48000), track(b"vide", scale, frames * tick, times))


class Shoot:
    """拍几段：记录合成一份，存成表格；每段一个录像文件（只有文件头），和造出来的逐帧的脸。off 是每段每一帧离对准真的有几格。every：传感器读几帧，录像里才有一帧。film 是造脸时别的几样，见 Take.film。"""
    def __init__(self, folder, *takes, seed=1, every=1, **film):
        self.folder, self.off, self.takes, clips = Path(folder), [], [], []
        for i, (cls, values, metres, end, more) in enumerate(takes):
            s = cls(values, metres, rolling=lambda t: BEGIN <= t < end, seed=seed + i, **more)
            if cls is Watched:                  # 对准以后一直按着 AF LOCK
                s.held(3, 99)
            s.run(end + 0.3)
            (clip,) = s.log().clips
            clip.number, name = i + 1, f"P100{i + 1:04d}"
            clip.raw["names"], clip.raw["name"] = (1,), (100 << 16, 100 << 16 | i + 1, 100 << 16 | i + 1)
            for f in clip.frames:
                f.clip = clip.number
            off = s.film(self.folder / f"对焦-{name}-脸.csv", BEGIN - EARLY / s.fps, end + 3 / s.fps, seed=seed + i, every=every, **film)
            (self.folder / f"{name}.MOV").write_bytes(movie((len(off) + every - 1) // every, 24000, 24000 // s.fps * every))
            (self.folder / f"对焦-{name}-脸.csv").touch()           # 先有录像，后找的脸
            self.off.append(off[EARLY:EARLY + len(clip.frames)])
            self.takes.append(s)
            clips.append(clip)
        self.table = self.folder / "对焦.csv"
        focuslog.save(focuslog.Log("1.0.0-test", clips, sum(len(c.frames) for c in clips), len(clips)), self.table)

    def ways(self, i):
        """每一帧时人真的在往哪边走：1 走近，-1 走远，0 站着。和算的时候一样，每秒近了、远了不到一成算站着。"""
        s = self.takes[i]
        speed = [(math.log(s.metres(t - 0.05)) - math.log(s.metres(t + 0.05))) / 0.1 for t in (BEGIN + k / s.fps for k in range(len(self.off[i])))]
        return [0 if abs(v) < 0.1 else 1 if v > 0 else -1 for v in speed]

    def facing(self, i):
        """每一帧时脸朝着镜头没有。一闪就回来的，是漏认，不是转过身去。"""
        s, out = self.takes[i], []
        for yes, a, b in focuslog.runs([bool(s.sees[0](BEGIN + k / s.fps, 0)) for k in range(len(self.off[i]))]):
            out += [yes or b - a <= s.fps / 2] * (b - a)
        return out

    def true(self, i, *ways):
        """真的清楚的时间占百分之几，只算脸朝着镜头的。ways：只算往这几边走着的。"""
        ok = [abs(x) <= self.takes[i].sharp_at for x, way, yes in zip(self.off[i], self.ways(i), self.facing(i)) if yes and (not ways or way in ways)]
        return 100 * sum(ok) / len(ok)

    def estimates(self, i, still=False):
        """估距说的，比那一格画面真的该在哪里差多少个焦深：（偏多少，散多少）。它说的是几帧以前的画面，照散得最少的那个延时算。"""
        s, F = self.takes[i], focuslog.load(self.table).clips[i].frames
        best = min(([f.goal - s.want(BEGIN + (k - late) / s.fps) for k, (f, way) in enumerate(zip(F, self.ways(i))) if f.goal is not None and focuslog.searching(f) and f.ms >= 2000 and not (still and way)] for late in range(8)), key=focuslog.spread)
        return focuslog.median(best) / 27.5, focuslog.spread(best) / 27.5

    def swung(self, i):
        """人站着时，微动的中心真的来回了几个焦深。"""
        s, clip = self.takes[i], focuslog.load(self.table).clips[i]
        first = next(k for k, (t, *_) in enumerate(s.path) if t >= BEGIN)
        with mock.patch.object(focuslog, "middles", lambda c: [at for _, at, _ in s.path[first:first + len(c.frames)]]):
            return focuslog.swing(clip, [not way for way in self.ways(i)])[0]

    def results(self) -> list:
        got = []
        with mock.patch.object(focusfilm, "told", lambda r, lens: got.append((r, lens)) or []):
            self.said = "\n".join(focusfilm.run(self.table, self.folder, focuslog.load(self.table)))
        return got


class Measured(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def test_a_shoot(self):
        """走一段，开着追焦再走一段，坐着说话，最后按着 AF LOCK 走。"""
        sitting, turning, *_ = talking(2, 12)
        slow, gone = path((0, 5), (4, 5), (10, 1.5), (11, 1.5), (17, 5), (19, 5)), 5.5
        shoot = Shoot(self.folder, (Take, LOG, WALK, 22, {}), (Take, BOTH, WALK, 22, {}), (Take, LOG, sitting, 24, turning), (Watched, LOG, slow, 19, dict(face=lambda t, off: off < gone * 84)))
        walk, follow, sat, held = [r for r, _ in shoot.results()]
        for i, r in enumerate((walk, follow, held)):
            self.assertAlmostEqual(r.clear, shoot.true(i if i < 2 else 3), delta=3)
            self.assertAlmostEqual(r.looks, shoot.true(i if i < 2 else 3), delta=3)
        self.assertLess(walk.moving, walk.clear - 15, "停在记号上的不算，会差得多")
        self.assertAlmostEqual(walk.moving_seconds, sum(map(abs, shoot.ways(0))) / 24, delta=1)
        for i, r in enumerate((walk, follow)):
            self.assertAlmostEqual(r.moving, shoot.true(i, 1, -1), delta=8)
            self.assertAlmostEqual(r.toward, shoot.true(i, 1), delta=11)
            self.assertAlmostEqual(r.away, shoot.true(i, -1), delta=7)
            for got, want in ((r.estimate, shoot.estimates(i)), (r.calm, shoot.estimates(i, still=True))):
                self.assertAlmostEqual(got[0], want[0], delta=0.3)
                self.assertAlmostEqual(got[1], want[1], delta=0.25)
            self.assertAlmostEqual(r.loose, 0.019, delta=0.006, msg="台架里框抖 1.5%，还有取整")
            self.assertAlmostEqual(r.swing[0], shoot.swung(i), delta=0.6)
            self.assertEqual(r.unknown, 0)
        self.assertGreater(sat.looks, 96, "一直是清楚的")
        self.assertGreater(sat.swing[2], 8, "坐着的也看得出镜头来回多少")
        self.assertEqual((sat.moved, sat.estimate, sat.calm, sat.bins), (False, None, None, []), "头在动，脸忽大忽小，说不准镜头该在哪里")
        self.assertGreater(sat.turned, 0.05)
        self.assertAlmostEqual(held.lost_at, gone, delta=0.7)
        self.assertTrue(held.held)
        self.assertEqual((held.bins[0][2] > 80, held.bins[-1][2]), (True, 0))
        for r in (walk, follow):
            self.assertAlmostEqual(r.late, 100, delta=45)
            self.assertLess(abs(r.estimate[0]), 1)
            self.assertAlmostEqual(r.head[0], 1, delta=0.03)
        self.assertTrue(follow.starts)
        self.assertEqual((walk.starts, sat.starts), ([], []))
        self.assertEqual((sat.way, follow.way), ("别的段", "清晰度"), "坐着说话的，清晰度变得太慢，时刻是照别的段对的")
        self.assertIsNone(sat.late, "没有走动，看不出框晚多少")

    def test_turning_away(self):
        """走回去以后转过身再走几步，再转回来：背着镜头的几秒没有脸，不算进清楚的时间，也不算走远。那几秒离得远、本来就不糊，算进去的话，走远的会好看一大截。"""
        way, back = path((0, 5), (4, 5), (7, 1.5), (10, 1.5), (13, 5), (15, 5), (16.5, 6.8), (22, 6.8)), lambda t, off: not 15 < t < 18.5
        shoot = Shoot(self.folder, (Take, LOG, way, 22, dict(face=back)), (Take, LOG, way, 22, dict(face=back)))
        for i, (r, lens) in enumerate(shoot.results()):
            self.assertAlmostEqual(r.unknown, 3.5, delta=0.5)
            self.assertAlmostEqual(r.clear, shoot.true(i), delta=3)
            self.assertAlmostEqual(r.away, shoot.true(i, -1), delta=7)
            self.assertAlmostEqual(r.moving_seconds, 6, delta=0.8)

    def test_a_short_walk(self):
        """只走了两秒：走得清不清楚照样算，框晚多少看不准，不说。"""
        ((r, _),) = Shoot(self.folder, (Take, LOG, path((0, 4), (4, 4), (6, 1.8), (10, 1.8)), 10, {})).results()
        self.assertEqual((r.moved, r.late, r.loose < 0.04), (True, None, True))
        self.assertAlmostEqual(r.moving_seconds, 2, delta=0.4)

    def test_too_blurred_to_recognise(self):
        """一直对着镜头，只是糊得两边都认不出来：那是糊，不是转过身去，照样算没有对准，几倍时还认得出也照样数。"""
        slow, gone = path((0, 5), (4, 5), (10, 1.5), (11, 1.5), (17, 5), (19, 5)), 5.5
        shoot = Shoot(self.folder, (Take, LOG, WALK, 22, {}), (Watched, LOG, slow, 19, dict(face=lambda t, off: off < gone * 84)), lost=0.04, luck=0)
        r, lens = shoot.results()[1]
        self.assertAlmostEqual(r.clear, shoot.true(1), delta=3)
        self.assertAlmostEqual(r.looks, shoot.true(1), delta=4, msg="录像里找不到脸的，不能当作没有这几帧")
        self.assertLess(r.unknown, 0.5)
        self.assertTrue(r.held)
        self.assertAlmostEqual(r.lost_at, gone, delta=0.7)
        for (low, high, _, n) in r.bins:
            self.assertAlmostEqual(n, sum(low <= abs(x) / 84 < high for x in shoot.off[1]), delta=12, msg=(low, high))

    def test_sitting_and_out_of_focus(self):
        """坐着说话，大半段焦点跑到背景上，糊得两边都认不出脸：那些秒算不清楚。转过头去、镜头没有动的两秒没有脸，不算。"""
        sitting, turning, *_ = talking(2, 12)
        shoot = Shoot(self.folder, (Take, LOG, WALK, 22, {}), (Take, LOG, sitting, 24, turning))
        before = shoot.results()[1][0]
        log, table = focuslog.load(shoot.table), Path(self.folder) / "对焦-P1000002-脸.csv"
        rows = table.read_text(encoding="utf-8").splitlines()
        for first, last, far in ((160, 460, -600), (100, 148, 0)):
            for k in range(first, last):
                f, row = log.clips[1].frames[k], rows[1 + EARLY + k].split(",")
                f.lens, f.face, f.head_w, f.head_h = f.lens + far, 0, None, None
                rows[1 + EARLY + k] = ",".join(row[:3] + [""] * 4 + ["0"] + [""] * 10)
        table.write_text("\n".join(rows) + "\n", encoding="utf-8")
        focuslog.save(log, shoot.table)
        after = shoot.results()[1][0]
        self.assertEqual((before.moved, after.moved), (False, False))
        self.assertAlmostEqual(after.looks, before.looks * (528 - 48 - 300) / (528 - 48), delta=2.5)
        self.assertAlmostEqual(after.unknown, 2, delta=0.4)

    def test_what_is_wrong_with_the_camera_shows(self):
        """脸每秒闪断 0.3 秒，换成头框时大一成半，框晚 0.2 秒，估距总偏一格半：都量得出来，还说得出往哪边偏。光圈开到最大、收了两档都一样。"""
        for f_number, bias in ((2.8, 1.5), (5.6, -1.5)):
            with self.subTest(f_number=f_number), tempfile.TemporaryDirectory() as d:
                shoot = Shoot(d, (Take, LOG, WALK, 22, dict(f_number=f_number, widest=2.8, face=lambda t, off: t % 1 > 0.3, head_size=1.15, late=0.2, depth=lambda r, off: estimate(r, off) + bias)), seed=3)
                ((r, lens),) = shoot.results()
                self.assertAlmostEqual(r.clear, shoot.true(0), delta=3)
                self.assertAlmostEqual(r.late, 200, delta=45)
                self.assertAlmostEqual(r.head[0], 1.15, delta=0.04)
                brief, long, looked = r.lapses
                self.assertAlmostEqual(sum(brief) / looked, 0.3, delta=0.05)
                self.assertEqual(long, [])
                self.assertAlmostEqual(r.estimate[0] * focuslog.depth(r.clip), bias * 60, delta=15)
                self.assertAlmostEqual(focuslog.clear(r.clip), 30 * f_number, delta=4, msg="清楚的门槛跟着现在的光圈走，镜头给的焦深却不变")
                self.assertRegex(shoot.said, "对得上$")

    def test_an_estimate_that_sees_the_background(self):
        """三成的答案说的是身后的书架：说得出占几成，也不会把别的数带偏。离得太远的那些，原厂当作没有答案，所以数出来少一点。"""
        shoot = Shoot(self.folder, (Take, LOG, WALK, 22, dict(depth=lambda r, off: estimate(r, off) - (5 if r.random() < 0.3 else 0))), (Take, LOG, WALK, 22, {}), seed=4)
        seen, not_seen = [r for r, _ in shoot.results()]
        self.assertTrue(18 < seen.behind < 34, seen.behind)
        self.assertLess(not_seen.behind, 2)
        self.assertLess(abs(seen.estimate[0]), 2)
        self.assertAlmostEqual(seen.clear, shoot.true(0), delta=3)

    def test_a_lens_that_counts_in_other_units(self):
        """镜头位置的一格是多少微米，每支镜头不一样：全都放大 1.56 倍，算出来的一个数也不变。锁住焦点时，连续对焦可能还在跑，只是镜头不动。"""
        slow, gone = path((0, 5), (4, 5), (10, 1.5), (11, 1.5), (17, 5), (19, 5)), 5.5
        shoot, times = Shoot(self.folder, (Take, LOG, WALK, 22, {}), (Watched, LOG, slow, 19, dict(face=lambda t, off: off < gone * 84)), seed=5), 1.56
        before = [r for r, _ in shoot.results()]
        self.assertRegex(shoot.said, "从画面上量，镜头位置的一格是 0.9[0-9] 微米；照原厂的焦深推是 1.02。对得上")
        log = focuslog.load(shoot.table)
        for clip in log.clips:
            clip.raw["lens"] = (clip.raw["lens"][0], *(round(v * times) for v in clip.raw["lens"][1:4]), clip.raw["lens"][4])
            for f in clip.frames:
                f.depth = 43                                    # 28 微米，一格 0.64 微米，去掉零头
                for name in ("lens", "goal", "far", "nearest", "half", "added", "wobble"):
                    setattr(f, name, None if getattr(f, name) is None else round(getattr(f, name) * times))
                f.state, f.ran = f.state if f.ran else 4, 1
        focuslog.save(log, shoot.table)
        after = [r for r, _ in shoot.results()]
        self.assertRegex(shoot.said, "从画面上量，镜头位置的一格是 0.[56][0-9] 微米；照原厂的焦深推是 0.64。对得上")
        for a, b in zip(before, after):
            self.assertAlmostEqual(a.clear, b.clear, delta=1.5)
            self.assertAlmostEqual(a.moving, b.moving, delta=3)
            self.assertAlmostEqual(a.late, b.late, delta=1)
        self.assertAlmostEqual(before[0].estimate[0], after[0].estimate[0], delta=0.1)
        self.assertAlmostEqual(before[0].swing[0], after[0].swing[0], delta=0.15)
        self.assertTrue(after[1].held)
        self.assertAlmostEqual(before[1].lost_at, after[1].lost_at, delta=0.4)
        self.assertAlmostEqual(after[1].lost_at, gone, delta=0.7)
        for clip in log.clips:                                  # 镜头报的焦深不是我们以为的意思
            for f in clip.frames:
                f.depth = 27
        focuslog.save(log, shoot.table)
        shoot.results()
        self.assertRegex(shoot.said, "照原厂的焦深推是 1.02。对不上：“清楚”的门槛是照焦深定的，上面清楚的时间先别信")

    def test_twice_the_frame_rate(self):
        shoot = Shoot(self.folder, (Take, LOG, WALK, 22, dict(fps=48)))
        ((r, _),) = shoot.results()
        self.assertAlmostEqual(r.clear, shoot.true(0), delta=3)
        self.assertAlmostEqual(r.late, 100, delta=45)

    def test_a_sensor_that_reads_twice_as_often(self):
        """录 1080p 24p 时，传感器每秒读 48 帧，对焦也跑 48 次：记录里两帧配录像的一帧。"""
        shoot = Shoot(self.folder, (Take, LOG, WALK, 22, dict(fps=48)), (Take, BOTH, WALK, 22, dict(fps=48)), every=2)
        for i, (r, lens) in enumerate(shoot.results()):
            self.assertGreater(r.sure, 0.8)
            self.assertAlmostEqual(r.clear, shoot.true(i), delta=3)
            self.assertAlmostEqual(r.looks, shoot.true(i), delta=3)
            self.assertAlmostEqual(r.moving, shoot.true(i, 1, -1), delta=6)
            self.assertAlmostEqual(r.late, 100, delta=45)
            self.assertLess(lens.off, 0.5)

    def test_a_lens_that_steps(self):
        """不微动、一步一步走的镜头，28 毫米：走得近，一样配得上。估距是走着的时候记的。"""
        way = path((0, 3), (4, 3), (5.3, 1.5), (8.3, 1.5), (8.9, 1), (11.9, 1), (12.3, 0.7), (15.3, 0.7), (17.7, 3), (21, 3))
        shoot = Shoot(self.folder, (Take, LOG, way, 21, STEPS), (Take, LOG, way, 21, STEPS))
        for i, (r, lens) in enumerate(shoot.results()):
            self.assertAlmostEqual(r.clear, shoot.true(i), delta=3)
            self.assertAlmostEqual(r.moving, shoot.true(i, 1, -1), delta=6)
            self.assertAlmostEqual(r.moving_seconds, sum(map(abs, shoot.ways(i))) / 24, delta=0.6)
            self.assertGreater(r.toward, r.away + 20, "往远处走时原厂差得多")
            self.assertAlmostEqual(r.late, 100, delta=80)
            want = shoot.estimates(i)
            self.assertAlmostEqual(r.estimate[0], want[0], delta=0.3)
            self.assertAlmostEqual(r.estimate[1], want[1], delta=0.25)
            self.assertGreater(r.answered[0], 100)
            self.assertIn("  估距：走着的帧里 ", "\n".join(focusfilm.told(r, lens)))
        log = focuslog.load(shoot.table)
        for f in log.clips[0].frames[60:320]:                   # 走到第 7 步以前，那里放的还是以前的答案
            f.stage, f.goal = 3, 5000
        focuslog.save(log, shoot.table)
        self.assertAlmostEqual(shoot.results()[0][0].estimate[0], shoot.estimates(0)[0], delta=0.6)

    def test_starting_without_a_reason(self):
        """追焦在人站着的时候起步，和走着的时候起步，分得开；哪边都没有认出脸的几秒，不算进清楚的时间，说出来有多久。"""
        gone = lambda t, off: not 9 < t < 12
        shoot = Shoot(self.folder, (Take, BOTH, WALK, 22, dict(face=gone, head=gone, body=gone)))
        log = focuslog.load(shoot.table)
        for k, f in enumerate(log.clips[0].frames):
            f.on = int(24 <= k < 34 or 60 <= k < 70 or 340 <= k < 350)         # 第 3 秒站着，第 4.5 秒在走，第 16.2 秒站着
        focuslog.save(log, shoot.table)
        ((r, lens),) = shoot.results()
        self.assertEqual(([round(t) for t in r.starts], r.false_starts), ([1, 2, 14], 2))
        self.assertIn("  追焦起步 3 次（第 1.0、2.5、14.2 秒），其中人没有在走的 2 次", focusfilm.told(r, lens))
        self.assertAlmostEqual(r.unknown, 3, delta=0.4)
        self.assertRegex("\n".join(focusfilm.told(r, lens)), r"；有 (2\.[6-9]|3\.[0-4]) 秒哪边都没有认出脸，像是转过身、走出了画面，没有算\n")


class Said(unittest.TestCase):
    """每个数印在它自己那句话里；不能信的时候说不能信。"""
    def result(self, **more):
        return SimpleNamespace(**{**dict(clip=made(24, off=0.5), moved=True, name="P1.MOV", note="文件号对上了", sure=0.9, way="清晰度", turned=0.0, unknown=0.0, clear=71.0, moving=42.0, toward=53.0, away=14.0, moving_seconds=8.0, looks=70.0,
                                       lapses=([300, 200], [1500], 5000), bins=[(0, 1, 99.0, 30), (12, 99, 3.0, 30)], lost_at=6.5, late=110.0, loose=0.017, head=(1.12, 0.03, 99), answered=(40, 50), estimate=(0.3, 1.2), behind=4.0, calm=(-0.2, 0.9),
                                       swing=(2.1, 3.4, 11.0), starts=[1.5, 12.0], false_starts=1), **more})

    def test_every_number_is_in_its_place(self):
        lens = SimpleNamespace(off=0.2)
        self.assertEqual(focusfilm.told(self.result(), lens), [
            "第 1 段 ↔ P1.MOV（文件号对上了）：4K 24p 全画幅，f/2.8，人脸追焦关",
            "  脸清楚的时间：整段 71%，只算在走的那 8 秒 42%，其中走近 53%，走远 14%（离对准 82 格、84 微米以内算清楚）；只看画面糊不糊，是 70%",
            "  认脸：每秒漏认 0.10 秒，另有 1 次一秒以上，一共 1.5 秒",
            "  糊到几倍还认得出：0 到 1 倍 99%，12 倍以上 3%。到 6.5 倍时不到一半",
            "  人脸框：晚 110 毫秒，抖 1.7%",
            "  人头框折算成脸，是人脸框的 1.12 倍，散 3%",
            "  估距：微动的帧里 80% 有答案；偏 +0.3 个焦深（正的是说得太近），散 1.2 个，说得远了 6 个以上、像是看到背景的占 4%；人站着时偏 -0.2，散 0.9",
            "  人不走动的 11 秒里，镜头来回 2.1 个焦深，每秒走 3.4 个"])
        clip = made(24)
        clip.raw["follows"] = (1,)
        self.assertEqual(focusfilm.told(self.result(clip=clip, moved=False, swing=None, estimate=None, calm=None, head=None, bins=[], answered=(0, 0), late=None, loose=None, lapses=([], [], 0)), lens)[1:], [
            "  脸清楚的时间：70%（离对准 82 格、84 微米以内算清楚），只看画面糊不糊：人没有走动，脸变大变小是头在动，说不准镜头该在哪里",
            "  认脸：整段没有认出来", "  人脸框：和录像里的脸对不上，或者认出来的太少", "  追焦起步 2 次（第 1.5、12.0 秒），其中人没有在走的 1 次"])
        self.assertEqual(focusfilm.told(self.result(clip=clip, starts=[]), lens)[-1], "  追焦起步 0 次")
        brief = focusfilm.told(self.result(late=None, moving=None, moving_seconds=0.0), lens)
        self.assertIn("  脸清楚的时间：整段 71%（离对准 82 格、84 微米以内算清楚）；只看画面糊不糊，是 70%", brief)
        self.assertIn("  人脸框：走动的时间太短，看不出晚多少，抖 1.7%", brief)

    def test_what_cannot_be_trusted(self):
        rest = focuslog.Clip(1, made(24).raw, made(24).frames[12:], 12)
        for more, off, want in ((dict(sure=0.4), 0.2, "记录和录像对得不牢（相关 0.40）"), (dict(clip=rest), 0.2, "开头的 0.5 秒已经被盖掉了，上面只算了剩下的"), (dict(way="别的段"), 0.2, "时刻是照别的段对的"), (dict(turned=0.23), 0.2, "有 23% 的画面在转头、低头"), ({}, 1.1, "画面糊多少和镜头的位置配不上")):
            text = "\n".join(focusfilm.told(self.result(**more), SimpleNamespace(off=off)))
            self.assertEqual((text.count("注意："), want in text), (1, True), want)
        self.assertNotIn("注意", "\n".join(focusfilm.told(self.result(), SimpleNamespace(off=0.2))))
        self.assertNotIn("注意", "\n".join(focusfilm.told(self.result(moved=False, turned=0.5), SimpleNamespace(off=0.2))), "坐着的本来就只看画面")

    def test_how_blurred_is_half_way(self):
        faced = [(k / 100, k < 700 or k % 5 == 0) for k in range(1000)]            # 糊到 7 倍以后，五帧里只认得出一帧
        self.assertAlmostEqual(focusfilm.half_way(faced), 7, delta=0.3)
        self.assertIsNone(focusfilm.half_way([(k / 100, k % 5 != 0) for k in range(1000)]), "一直认得出多半")

    def test_reading_the_faces(self):
        """往一边动，只糊一个方向：取最实的两个方向。信心不够的、转着头的，不拿来量大小。"""
        with tempfile.TemporaryDirectory() as d:
            table = Path(d) / "脸.csv"
            row = lambda n, conf, yaw, *four: f"{n},{n / 24:.5f},3840,1,1,384,384,{conf},{yaw},0,0,{','.join(map(str, four))},100,1,120"
            table.write_text("n,t,across,x,y,w,h,conf,yaw,pitch,roll,b0,b90,b45,b135,edges,eyes,mean\n" + "\n".join([row(0, 0.9, 0, 2, 9, 4, 8), row(1, 0.4, 0, 2, 2, 2, 2), row(2, 0.9, -30, 2, 2, 2, 2), row(3, 0.9, 10, 6, 6, 6, 6)]) + "\n", encoding="utf-8")
            film = focusfilm.read_faces(table, "P1.MOV")
        self.assertEqual((film.sizes, film.blurs, round(film.fps, 2)), ([32.0, None, None, 32.0], [1.5, None, 1.0, 3.0], 24))
        self.assertAlmostEqual(film.turned, 1 / 3)

    def test_how_wide_the_picture_is(self):
        """每种图像区域叫什么、裁多宽，照真实的原厂代码来：逐像素裁的就是要录的大小，APS-C 不管录多大都裁那么宽。"""
        for size in (FHD, UHD, C4K):
            for region, name in enumerate(("全画幅", "逐像素", "APS-C")):
                clip = made(2)
                clip.raw["size"], clip.raw["region"] = (size,), (region,)
                wide = Sensor({}, size, P24, region).crop[0]
                self.assertAlmostEqual(focusfilm.across(clip), 36 * wide / 6000, delta=1, msg=(size, name))
                self.assertEqual((usb.AREAS[region], name in focuslog.facts(clip)["规格"]), (name, True))
                self.assertAlmostEqual(focusfilm.seen_microns(clip, SimpleNamespace(blur=0.0134)), 0.0134 * 4 * 2.8 * wide * 6 / 1920, delta=0.1)
        clip.raw["size"], clip.raw["region"] = (99,), (1,)
        self.assertIsNone(focusfilm.seen_microns(clip, SimpleNamespace(blur=1.0)), "没有见过的尺寸，不知道多宽")


class Aligned(unittest.TestCase):
    """记录的第几帧是录像的第几帧。"""
    def test_late_frames_and_lost_ones(self):
        """对焦任务来得有早有晚：来晚了又赶回来的不算漏，真漏了的要数进去，三分钟里不能越攒越偏。"""
        r = random.Random(3)
        for fps in (23.976, 47.952, 59.94):
            lost = {500, 501, 1700, 3000}
            real = [n for n in range(4000) if n not in lost]
            when = [round((n + min(0.7, max(0, r.gauss(0.2, 0.25)))) * 1000 * 1.00003 / fps) for n in real]
            frames = [mock.Mock(ms=t - when[0]) for t in when]
            got = focusfilm.places(mock.Mock(frames=frames), fps)
            wrong = [k for k, (a, b) in enumerate(zip(got, real)) if a != b]
            self.assertLessEqual(len(wrong), 12, (fps, wrong))
            self.assertLessEqual(max(abs(a - b) for a, b in zip(got, real)), 2, "漏掉的地方，前后几帧里会认错")
            self.assertEqual(got[-1], real[-1])

    def test_two_records_to_a_picture(self):
        r = random.Random(4)
        lost = {500, 501, 1700, 3000}
        real = [n for n in range(4000) if n not in lost]
        frames = [mock.Mock(ms=round((n + min(0.7, max(0, r.gauss(0.2, 0.25)))) * 1000 / 47.952)) for n in real]
        got = focusfilm.places(mock.Mock(frames=frames), 23.976)
        self.assertLessEqual(max(abs(a - b / 2) for a, b in zip(got, real)), 1.5)
        self.assertLessEqual(abs(got[-1] - real[-1] / 2), 1, "三分钟里不能越攒越偏")

    def test_clips_agree(self):
        """录像标记和第一帧差几帧，同样规格的都一样：听对得最牢的三段的。自己明明对出了别的数、对得又牢的，不改。"""
        def pair(by, sure, way="清晰度", rate=1, like=lambda by: 0.1): return SimpleNamespace(by=by, sure=sure, way=way, like=like, clip=SimpleNamespace(rate=rate, size=5))
        flat, odd, unsure, other = pair(7, 0.7, like=lambda by: 0.68), pair(8, 0.9), pair(-20, 0.4), pair(5, 0.3, rate=4)
        pairs = [pair(3, 0.95), pair(3, 0.94), pair(4, 0.93), pair(9, 0.61), flat, odd, unsure, pair(1, 0.8, way="框的大小"), other]
        focusfilm.agree(pairs)
        self.assertEqual([(p.by, p.way) for p in pairs], [(3, "清晰度"), (3, "清晰度"), (4, "清晰度"), (9, "清晰度"), (3, "清晰度"), (8, "清晰度"), (3, "别的段"), (3, "别的段"), (5, "清晰度")])

    def test_how_late_the_box_is(self):
        """框的大小取整、会抖，还有一成离谱的：晚几帧照样找得准。"""
        for seed in range(6):
            r = random.Random(seed)
            wide = lambda k: 60 * math.exp(0.35 * (math.sin(k / 24) + min(max(k / 24 - 5, 0), 3)))
            frames = [SimpleNamespace(face=1, kind=0, box=round(wide(k - 5.5) * r.gauss(1, 0.02) * (1.5 if r.random() < 0.1 else 1))) for k in range(300)]
            p = SimpleNamespace(clip=SimpleNamespace(frames=frames), film=SimpleNamespace(fps=24, sizes=[wide(k) * r.gauss(1, 0.02) for k in range(300)]), at=list(range(300)), by=0)
            focusfilm.box_late(p)
            self.assertAlmostEqual(p.box_part, -5.5, delta=0.5, msg=seed)
            self.assertAlmostEqual(p.scale, 1, delta=0.02)
        p.film.sizes = [size * r.gauss(1, 0.05) for size in p.film.sizes]
        focusfilm.box_late(p)
        self.assertLess(p.loose, 0.045, "录像里量出来的大小自己也抖，不能都算成人脸框在抖")

    def test_by_the_size_of_the_box(self):
        """清晰度配不上的时候，看框和脸的大小：说得出是照什么对的。清晰度配得上，就不看。"""
        r = random.Random(1)
        wide, sharp = (lambda k: 60 * math.exp(0.3 * math.sin(k / 9))), [r.gauss(0, 0.2) for _ in range(320)]
        for plain, way in ((False, "框的大小"), (True, "清晰度")):
            clip = made(300, box=lambda k: round(wide(k)), there_sharp=lambda k: 8000 * math.exp(-sharp[k + 7]))
            film = focusfilm.Film("P1.MOV", 24, [wide(k - 7) for k in range(320)], [math.exp(sharp[k] if plain else r.gauss(0, 0.2)) for k in range(320)], 0)
            p = focusfilm.line_up(clip, film)
            self.assertEqual((p.way, p.by, p.sure > 0.9), (way, 7, True))

    def test_where_the_size_comes_from(self):
        """每一帧脸有多大、有没有脸：先看录像里找到的，再看相机的人脸框，再看人头框；两边都没有，半秒以内连起来，更久的就不知道。只有人头框的，不算有脸。"""
        face, head = lambda k: k < 60 or 68 <= k < 80 or k >= 200, lambda k: k < 120 or 126 <= k < 150 or k >= 200
        clip = made(240, face=lambda k: int(face(k)), box=99, head_w=lambda k: (128 if face(k) or k < 80 else 140) if head(k) else None, head_h=lambda k: 90 if head(k) else None)
        found = [60.0 if k < 50 or k >= 200 else None for k in range(240)]
        p = SimpleNamespace(clip=clip, film=focusfilm.Film("P1.MOV", 24, found, [1.0 if size else None for size in found], 0), at=list(range(240)), by=0, box_late=0)
        sizes, shown = focusfilm.fill(p, 1.5)
        head = 105 * 99 / 96 / 1.5                              # 人头框折算以后，比人脸框小 3%：先学会这个比例
        for (a, b), want in {(0, 50): 60, (50, 60): 66, (60, 68): 66, (68, 80): 66, (80, 150): head, (200, 240): 60}.items():
            for k in range(a, b):
                self.assertAlmostEqual(sizes[k], want, delta=0.01, msg=k)
        self.assertEqual((set(sizes[150:200]), [k for k in range(240) if not shown[k]]), ({None}, list(range(80, 200))))
        self.assertEqual(focusfilm.fill(p, None)[0][50:200], [None] * 150, "人脸框和录像里的脸对不上，就不拿来补")

    def test_the_beginning_is_gone(self):
        frames = [mock.Mock(ms=10_000 + round(k * 1000 / 24)) for k in range(50)]
        self.assertEqual(focusfilm.places(mock.Mock(frames=frames), 24), list(range(240, 290)))


class Paired(unittest.TestCase):
    """哪一段记录是哪一个录像。"""
    def clip(self, number, name, seconds, names=1, lost=0):
        raw = {n: (0,) * k for n, k in focuslog._clip_format()[1]}
        code = lambda n: int(n[:3]) << 16 | int(n[3:]) if n else 0
        raw.update(name=(code("1000001"), code(name), code(name)), names=(names if name else 0,), start=(5000,), stop=(5000 + round(seconds * 1000),), frames=(10,))
        if not name:
            raw["name"] = (0, 0, 0)
        frames = [mock.Mock(ms=k * 42, n=k) for k in range(0 if lost else 10)]
        return focuslog.Clip(number, raw, frames, lost)

    def test_by_name_then_by_length(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "a").mkdir(), (d / "b").mkdir()
            for name, seconds in (("a/P1000123.MOV", 10), ("a/P1000124.MOV", 30), ("a/P1000125.MP4", 20), ("b/P1000124.MOV", 12), ("a/P1000126.MOV", 7), ("a/._P1000126.MOV", 7)):
                (d / name).write_bytes(movie(round(seconds * 24000 / 1001)))
            (d / "a/P1000199.MOV").write_bytes(b"not a movie")
            self.assertEqual(focusfilm.movie(d / "a/P1000123.MOV"), (240, 24000 / 1001))
            self.assertIsNone(focusfilm.movie(d / "a/P1000199.MOV"))
            clips = [self.clip(1, "1000123", 10), self.clip(2, "1000124", 12), self.clip(3, "1000125", 9), self.clip(4, "", 7), self.clip(5, "", 55), self.clip(6, "1000777", 10.2), self.clip(7, "1000123", 10, lost=3)]
            got = [(p and str(p.relative_to(d)), note) for _, p, note in focusfilm.pair(focuslog.Log("x", clips), d)]
        self.assertEqual([p for p, _ in got], ["a/P1000123.MOV", "b/P1000124.MOV", "a/P1000125.MP4", "a/P1000126.MOV", None, "a/P1000123.MOV", None])
        for (_, note), want in zip(got, ("文件号对上了", "按长短挑的", "可能配错了", "按长短猜的", "找不到它的录像", "按长短猜的", "都被盖掉了")):
            self.assertIn(want, note)

    def test_a_movie_in_parts(self):
        """录得长，分成了两个文件：只算头一个，说出来。"""
        with tempfile.TemporaryDirectory() as d:
            for name in ("P1000001", "P1000002"):
                (Path(d) / f"{name}.MOV").write_bytes(movie(240))
            clip = self.clip(1, "1000001", 20, names=2)
            clip.raw["name"] = (0, 100 << 16 | 1, 100 << 16 | 2)
            ((_, path, note),) = focusfilm.pair(focuslog.Log("x", [clip]), Path(d))
            self.assertEqual((path.name, note), ("P1000001.MOV", "录像分成了几个文件，只算头一个"))

    def test_an_empty_folder(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(focusfilm.FilmError, "里没有录像"):
                focusfilm.pair(focuslog.Log("x"), Path(d))


class Command(unittest.TestCase):
    def test_faces_are_looked_for_once(self):
        """整条命令：找脸的结果留着，第二次直接用，下一次读回来的记录里又有这一段也直接用；结果另存一份。"""
        with tempfile.TemporaryDirectory() as d:
            shoot = Shoot(d, (Take, BOTH, WALK, 20, {}))
            (d / Path("P1000999.MOV")).write_bytes(movie(5))
            table = Path(d) / "对焦-P1000001-脸.csv"
            made, looked = table.read_bytes(), []
            table.unlink()
            again, film = Path(d) / "对焦-2.csv", Path(d) / "P1000001.MOV"
            again.write_bytes(shoot.table.read_bytes()), focuslog.beside(again).write_bytes(focuslog.beside(shoot.table).read_bytes())
            for name in (again, shoot.table, shoot.table):
                with mock.patch.object(focusfilm, "find_faces", lambda path, to: looked.append(path.name) or to.write_bytes(made)), mock.patch("builtins.print") as said:
                    self.assertEqual(cli.cmd_focus([str(name), d]), 0)
            self.assertEqual(looked, ["P1000001.MOV"])
            self.assertEqual(focusfilm.found_before(table, film), Path(d) / "对焦-2-P1000001-脸.csv")
            os.utime(film, (time.time() + 60,) * 2)
            self.assertIsNone(focusfilm.found_before(table, film), "录像比找到的脸还新：取下卡重拍过，编号又从头来，一样长也要重新找")
            film.write_bytes(movie(500)), os.utime(film, (0, 0))
            self.assertIsNone(focusfilm.found_before(table, film), "换了一个同名的录像，要重新找")
            text = (Path(d) / "对焦-结果.txt").read_text(encoding="utf-8")
        for want in ("第 1 段 ↔ P1000001.MOV（文件号对上了）", "脸清楚的时间：整段", "只算在走的那", "人脸框：晚", "追焦起步", "离对准 82 格、84 微米以内算清楚"):
            self.assertIn(want, text)
        self.assertIn(text.strip(), said.call_args[0][0])

    def test_it_says_what_is_missing(self):
        with mock.patch("sys.stderr"):
            self.assertEqual([cli.cmd_focus(a) for a in ([], ["a.csv"], ["a.bin", "b"])], [2, 2, 2])
        with self.assertRaisesRegex(focusfilm.FilmError, "没有 /nowhere 这个文件夹"):
            cli.cmd_focus(["a.csv", "/nowhere"])
        with tempfile.TemporaryDirectory() as d:                # 三种表格的名字开头都一样，容易拿错
            for name in ("对焦-每段.csv", "对焦-P1000001-脸.csv"):
                (Path(d) / name).touch()
            for name, lacks in (("对焦-每段.csv", "对焦-每段-每段.csv"), ("对焦-P1000001-脸.csv", "对焦-P1000001-脸-每段.csv"), ("没有.csv", "没有.csv、没有-每段.csv")):
                with self.assertRaisesRegex(focusfilm.FilmError, f"^没有找到 {lacks}。要写的是 ./s5 cam 存下的逐帧那一份，"):
                    cli.cmd_focus([f"{d}/{name}", d])

    def test_the_face_finder_reads_a_real_movie(self):
        """编译 face.swift，拿一小段真的录像跑通。里面没有人脸，所以每一帧都是没有找到。"""
        with tempfile.TemporaryDirectory() as d:
            table, path = Path(d) / "a-P1000001-脸.csv", Path(d) / "P1000001.mp4"
            path.write_bytes((ROOT / "tests/golden/clip.mp4").read_bytes()), os.utime(path, (time.time() + 7200,) * 2)
            focusfilm.find_faces(path, table)
            self.assertEqual(focusfilm.found_before(table, path), table, "相机的钟快了两小时，下一次也不用重找")
            film = focusfilm.read_faces(table, "clip")
            self.assertEqual((len(film.sizes), round(film.fps), set(film.sizes), set(film.blurs)), (150, 30, {None}, {None}))
            self.assertEqual(focusfilm.movie(ROOT / "tests/golden/clip.mp4"), (150, 30))
            with self.assertRaisesRegex(focusfilm.FilmError, "坏的.MOV"):
                (Path(d) / "坏的.MOV").write_bytes(b"x" * 100)
                focusfilm.find_faces(Path(d) / "坏的.MOV", table)

    def test_how_blurred_a_picture_is(self):
        """face.swift 量糊多少：一堆圆盘，哪个方向的边都有。糊了几个像素，四个方向就都量出几个；只往一边糊的，只有那个方向大；有噪点、糊得又厉害的，少算不到三成。"""
        functions, _ = (ROOT / "tools/face.swift").read_text(encoding="utf-8").split("guard CommandLine.arguments.count == 2")
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "blur.swift").write_text(functions + """
                let w = 360, h = 360
                var seed: UInt64 = 7
                func random() -> Float { seed = seed &* 6364136223846793005 &+ 1442695040888963407; return Float(seed >> 40) / Float(1 << 24) }
                var plain = [Float](repeating: 90, count: w * h)
                for _ in 0..<60 {
                    let x = random() * Float(w), y = random() * Float(h), r = 8 + random() * 25, v = 40 + random() * 170
                    for j in 0..<h { for i in 0..<w where hypot(Float(i) - x, Float(j) - y) < r { plain[j * w + i] = v } }
                }
                func smear(_ dx: Int, _ dy: Int, _ s: Float) -> [Float] {
                    let p = gauss(plain, w, h, 0.6), step = Float(dx * dx + dy * dy).squareRoot(), reach = Int(3 * s / step) + 1
                    let k = (-reach...reach).map { exp(-Float($0 * $0) * step * step / (2 * s * s)) }, sum = k.reduce(0, +)
                    return (0..<w * h).map { at in (-reach...reach).reduce(Float(0)) { $0 + k[$1 + reach] * p[min(max(at / w + $1 * dy, 0), h - 1) * w + min(max(at % w + $1 * dx, 0), w - 1)] } / sum }
                }
                for s in [Float(2), 4, 8] { print(blur(gauss(plain, w, h, s), w, h, 2).0) }
                for (dx, dy) in [(1, 0), (0, 1), (1, 1), (1, -1)] { print(blur(smear(dx, dy, 5), w, h, 2).0) }
                print(blur([Float](repeating: 90, count: w * h), w, h, 2).0)
                print(blur(gauss(plain, w, h, 16).map { ($0 + (random() - 0.5) * 6).rounded() }, w, h, 2).0)
                """, encoding="utf-8")
            said = subprocess.run([str(swift.program("blur", [Path(d) / "blur.swift"], "-suppress-warnings"))], capture_output=True, text=True, check=True).stdout
        two, four, eight, *smeared, flat, noisy = [json.loads(line) for line in said.splitlines()]
        for got, want in ((two, 2), (four, 4), (eight, 8)):
            for v in got:
                self.assertAlmostEqual(v, want, delta=0.1 * want)
        across = 1, 0, 3, 2                                     # 和它垂直的是第几个：横和纵，两条斜的
        for k, got in enumerate(smeared):
            self.assertEqual((max(got), got[k] > 3.8, got[across[k]] < 1.8), (got[k], True, True), (k, got))
        self.assertEqual(flat, [-1] * 4, "没有边，量不出来")
        self.assertGreater(min(noisy), 0.7 * 16)


if __name__ == "__main__":
    unittest.main()
