"""21:9 48p 和 50p：界面选的是 4K 47.95p、C4K 50p 全画幅，成像那边按 5.9K 对待，录成宽银幕。全部由真实的原厂代码回答。

和 3K 60p 不同，这里没有原厂的同类可以照抄，所以每一步都另外找依据：传感器读多少行，看驱动模式自己的说明；
录多大才跑得动，看同一代处理器官方的 5.4K 30p，和这台相机上录成过的。"""
import struct
import unittest
from fractions import Fraction
from typing import NamedTuple

import catalog
from tests.camera import info
from tests.helpers import INDEX, SETTINGS_AT, camera, changed
from tests.video import (APSC, BLOCKS, C4K, DRIVE, FHD, FILE_FORMAT, FILE_FORMATS, FULL, GROUPS, K59, MODES, P25, P30, OUT, P24, P48, P50, P60, P100, P120, PARTS, PIXEL, QUALITIES, ROOM, SITES, UHD, UNLOCK,
                         Follower, Recorder, Screen, Sensor, break_one, hand_over, imaging, use_view, window, words)
from tools import stock


class Wide(NamedTuple):
    values: dict
    quality: int
    size: int               # 界面那边的尺寸
    rate: int
    view: int               # 我们的取景
    drive: tuple            # 传感器的驱动模式，每秒帧数 × 100
    crop: tuple
    aspect: tuple
    saved: tuple            # 录成多大
    left: int               # 左边一块多宽


LARGE = Wide(UNLOCK, 0x9D, UHD, P48, 0x10000000 | 45, (11, 4795), (5840, 2432), (12, 5), (5376, 2240), 2688)
SMALL = LARGE._replace(values={"video.unlock": 2}, saved=(3840, 1600), left=1920)
FIFTY = Wide(UNLOCK, 0x8C, C4K, P50, 0x10010000 | 26, (11, 5000), (5120, 2272), (160, 71), (5120, 2272), 2560)
MF_ASSIST = 0x10000000 | 38                             # 别的取景
PHOTO_4K = 0x10000014                                   # 拍 4K 照片用的取景
NTSC, HALF = Fraction(48000, 1001), Fraction(30000, 1001)               # 47.952 帧、29.970 帧
CODEC_48, CODEC_50, CODEC_54K, CODEC_59K = 0x1061, 0x104A, 0x1054, 0x1056


class Choosing(unittest.TestCase):
    def test_full_frame_becomes_available(self):
        for quality in (0x9D, 0x809D, 0x8C, 0x808C):
            off, on = Screen({}, quality), Screen(UNLOCK, quality)
            self.assertEqual((off.allowed, off.in_effect), ([APSC, PIXEL], [APSC, APSC, PIXEL]))
            self.assertEqual((on.allowed, on.in_effect), ([FULL, APSC, PIXEL], [FULL, APSC, PIXEL]))

    def test_a_smaller_lens_still_gets_a_choice(self):
        for quality in (0x9D, 0x8C):
            off, on = Screen({}, quality, 1), Screen(UNLOCK, quality, 1)
            self.assertEqual((on.allowed, on.in_effect, on.greyed), (off.allowed, off.in_effect, off.greyed))

    def test_slow_and_quick_motion_is_as_before(self):
        """在慢动作、快动作的档位，成像用的是另一套读法，录不成我们的尺寸，界面也就不能说可以。"""
        for quality in (0x9B, 0x9C, 0x9D, 0x8C):
            off, on = Screen({}, quality, slow=1), Screen(UNLOCK, quality, slow=1)
            self.assertEqual((on.allowed, on.in_effect), (off.allowed, off.in_effect), hex(quality))
            self.assertNotIn(FULL, on.in_effect)

    def test_these_are_the_numbers_the_recorder_uses(self):
        """画质 -> 文件格式 -> 编码的编号，照原厂的表查：我们认的就是这几个。"""
        c = Screen(UNLOCK, 0x9D).c
        c.real = [(0x06820000, 0x06830000), (0x066B0000, 0x066C0000)]
        for quality, size, rate, pal in ((0x9B, UHD, P60, 0), (0x9C, UHD, P50, 1), (0x9D, UHD, P48, 0), (0x8C, C4K, P50, 1)):
            kind = c.call(FILE_FORMAT, quality)
            self.assertEqual((FILE_FORMATS[kind][11 + pal], kind), Recorder.CODES[size, rate], hex(quality))


class HandingOver(unittest.TestCase):
    """界面把整包设置换成成像设置：原厂的转换函数真的跑一遍。"""
    def test_only_these_two_are_told_differently(self):
        off, on, told = camera({}), camera(UNLOCK), []
        for size in range(16):
            for rate in range(12):
                for area in range(4):
                    a, b = hand_over(off, size, rate, area), hand_over(on, size, rate, area)
                    self.assertEqual((a[0x187], a[0x18A], a[0xB3]), (rate, size, area), "原厂照抄界面的")
                    if a != b:
                        a[0x18A], a[0x188:0x18A] = K59, struct.pack("<H", 0x300)
                        self.assertEqual(a, b, "只有尺寸和画面比例不同：C4K 是 17:9，5.9K 是 16:9")
                        told.append((size, rate, area))
        self.assertEqual(told, [(UHD, P48, FULL), (C4K, P50, FULL)])

    ALL = ((UHD, P60), (UHD, P50), (UHD, P48), (C4K, P50))              # 我们的四种，界面那边的说法

    def test_never_left_without_a_reading(self):
        """界面以为能用全画幅，实际却缺了东西：换成 APS-C，那一行表里有。"""
        for part in ("sizes", "wide_sensor", "full60"):
            c = camera(UNLOCK)
            break_one(c, GROUPS[part].items[0])
            for size, rate in self.ALL:
                told = hand_over(c, size, rate, FULL)
                self.assertEqual((told[0x187], told[0x18A], told[0xB3]), (rate, size, APSC))
                self.assertNotEqual(Sensor(c, size, rate, APSC).mode, 0)

    def test_slow_and_quick_motion_is_left_to_the_stock(self):
        """慢动作、快动作有自己的一套读法。交给成像的若还是全画幅，取景是原厂的，录制却按我们的尺寸。"""
        off, on = camera({}), camera(UNLOCK)
        for size, rate in self.ALL:
            same = hand_over(off, size, rate, APSC, slow=1)
            self.assertEqual(hand_over(on, size, rate, FULL, slow=1), same, "和选了 APS-C 一样")
            self.assertEqual(hand_over(on, size, rate, APSC, slow=1), same)


class Reading(unittest.TestCase):
    def test_the_whole_width_is_read(self):
        for f in (LARGE, FIFTY):
            s, half = Sensor(f.values, K59, f.rate), Sensor({}, K59, P24)
            self.assertEqual((s.mode, s.drive, s.rate, s.crop, s.complaints), (f.view, f.drive, -(-f.drive[1] // 100), f.crop, []))
            self.assertEqual(s.flags, info()["symbols"]["k_wide_flags"])
            self.assertEqual((s.size, s.c.read(s.flags, 33)), (half.size, half.c.read(half.flags, 33)), "行里别的内容和 5.9K 的一样")

    def test_the_new_readings_are_filled_in_like_the_stock_ones(self):
        """我们填的两种读法，各张表里的数都和原厂同样帧率的一样，只有驱动模式不同。
        还有两张表我们有意不填：它们跟着驱动模式走，原厂自己用 11 号驱动模式的 6 种读法，那里也是空的，或者就是查不到时用的第 0 组。"""
        c = camera(UNLOCK)
        for key, same_rate, same_class in ((0x27, (0x22, 0x2A), (0x22, 0x26, 0x2A)), (0x35, (0x21, 0x29), (0x21, 0x25, 0x29))):
            for table, size, like in ((0x06FB096C, 2, same_rate), (0x06FB0A12, 2, same_rate), (0x06FB0B0C, 4, same_class), (0x06FB0C58, 4, same_class)):
                self.assertEqual({c.read(table + size * k, size) for k in like}, {c.read(table + size * key, size)}, (hex(key), hex(table)))
        for key in (0x08, 0x09, 0x0C, 0x0E, 0x0F, 0x12, 0x27, 0x35):    # 前 6 种是原厂的
            group, groups = c.r16(0x06FB14D8 + 2 * key), c.r16(0x06FB1580)
            self.assertEqual((c.r32(DRIVE + 4 * key), c.read(0x06FB103C + 8 * key, 8), group if group < groups else c.r16(0x06FB1582)), (11, bytes(8), 0), hex(key))

    def test_the_screen_keeps_in_step_at_50p(self):
        """屏幕的刷新照读法编号定。编号要挑原厂当 50 帧认的，屏幕才会和传感器同步；挑错了，它按 60 帧自己走，画面会一顿一顿。"""
        c = camera(UNLOCK)
        c.real = [(0x06490000, 0x06800000)]
        c.write(0x08AA0220, bytes(16))
        c.answers = {0x0659126E: 5, 0x06664AE4: 0, 0x06664B06: 0}       # 屏幕现在就是 50 帧；没有正在切换
        def in_step(key):
            c.call(0x0649EBF6, key, OUT, OUT + 4)
            return struct.unpack("<II", c.read(OUT, 8))                 # 屏幕是不是自己走；告诉它的制式：0 是 59.94，1 是 50，2 是 60.00
        self.assertEqual([in_step(key) for key in (0x21, 0x25, 0x29, 0x35)], [(0, 1)] * 4, "和原厂的 4K 50p、25p、5.9K 25p 一样")
        self.assertEqual([c.call(0x0649E9F6, key) for key in (0x21, 0x25, 0x29, 0x35)], [1] * 4, "都在 50 帧的名单里")

    def test_the_focal_length_in_the_file_counts_our_crop(self):
        """写进文件的等效焦距。原厂的 5.9K 当作整个宽度；我们裁掉多少，就比它长多少。"""
        whole = Sensor({}, K59, P24).equivalent()
        for f in (LARGE, FIFTY):
            on, off = Sensor(f.values, K59, f.rate), Sensor({}, K59, f.rate)
            self.assertAlmostEqual(on.equivalent() / whole, 6000 / f.crop[0], 2)
            self.assertEqual(on.equivalent(kind=1), off.equivalent(kind=1), "照片不变")
            self.assertEqual(on.equivalent(view=PHOTO_4K), off.equivalent(view=PHOTO_4K), "设置停在我们的规格上，拍的却是 4K 照片")

    def test_the_crop_fits_what_the_sensor_gives(self):
        """裁得比传感器给的还大，图像处理会一直等不存在的行。所有我们加的取景都查一遍。"""
        c, seen = camera(UNLOCK), set()
        for size in (FHD, UHD, C4K, K59):
            for rate in (P48, P50, P60, P100, P120):
                for area in (FULL, APSC, PIXEL):
                    s = Sensor(c, size, rate, area)
                    if not s.mode or s.mode & 0xFF < (39, 22)[s.mode >> 16 & 1]:
                        continue
                    (width, height), (h, v) = window(s.drive[0])
                    self.assertTrue(s.crop[0] <= width * h and s.crop[1] <= height * v, (size, rate, area, s.crop, (width * h, height * v)))
                    seen.add(s.mode & 0xF00FF)
        self.assertEqual(len(seen), 7 + 5, "两张表里我们加的行都走到了")

    def test_the_picture_is_the_middle_of_the_sensor(self):
        """11 号驱动模式从第几行读起，原厂跟着放大对焦的位置走，而且一直记着。"""
        site = SITES["video_first_line"][0]
        c = camera(UNLOCK)
        c.real = [(0x06746462, 0x067464E6), (0x06745E04, 0x06745E32)]
        middle = c.call_site(site, 0, 1)
        self.assertEqual(middle, (4040 - 2460) // 2 + 59, "上下各留 790 行；寄存器里的数要加上前面 59 行")
        self.assertNotEqual(c.call_site(site, 300, 1), middle, "放大对焦时照旧跟着走")
        for view in (LARGE.view, FIFTY.view):
            for now, target in ((view, 0), (MF_ASSIST, view), (view, MF_ASSIST)):
                use_view(c, now, target)
                self.assertEqual(c.call_site(site, 300, 1), middle)
        use_view(c, MF_ASSIST)
        self.assertNotEqual(c.call_site(site, 300, 1), middle)

    def test_everything_else_is_as_before(self):
        """原厂规格表里的每一种尺寸和帧率，加上 5.9K 的全部 12 种帧率，配三种图像区域：原厂查得到的，读法、裁切、等效焦距都不变；
        查不到的，只多出我们加的几行。"""
        off, on, added, different = camera({}), camera(UNLOCK), set(), set()
        look = lambda s: (s.row, s.mode, s.drive, s.crop, s.flags, s.equivalent())
        for size, rate in sorted({tuple(words(QUALITIES + 40 * k + 8, 2)) for k in range(221)} | {(K59, rate) for rate in range(12)}):
            for area in (FULL, APSC, PIXEL):
                a, b = Sensor(off, size, rate, area), Sensor(on, size, rate, area)
                if a.mode and look(a) != look(b):
                    different.add((size, rate))
                elif b.mode and not a.mode:
                    added.add((size, rate, area))
        self.assertEqual(different, {(K59, P48)}, "原厂没有这种规格，会当成 29.97p。48.00p 用的是同一行，不能跟着变")
        every = lambda size, *rates: {(size, rate, area) for rate in rates for area in (FULL, APSC, PIXEL)}
        self.assertEqual(added, {(UHD, P60, FULL), (UHD, P50, FULL), (UHD, P48, APSC), (UHD, P48, PIXEL)} | every(FHD, P100, P120) | every(K59, P50, P60),
                         "5.9K 59.94p 也会找到 48p 那一行，但没有哪种规格会走到这里")

    def test_the_crop_goes_with_the_view(self):
        """切换的一瞬间，设置已经换成别的了，取景还是我们的：裁切看取景。"""
        for f in (LARGE, FIFTY):
            s = Sensor(f.values, K59, f.rate)
            for size, rate in ((UHD, P24), (K59, P24), (f.size, f.rate), (FHD, P60), (K59, P48), (K59, P50)):
                imaging(s.c, size, rate)
                self.assertEqual(s.crop_now(), f.crop, (size, rate))

    def test_the_aspect_is_only_for_our_view(self):
        """原厂刚把 16 和 9 放进 r0、r1，正要存到 r9 指的地方，换成由我们存。"""
        site = SITES["video_aspect"][0]
        self.assertEqual([stock.u16(site - 4), stock.u16(site - 2)], [0x2010, 0x2109], "movs r0,#16；movs r1,#9")
        for now, aspect in ((0, (16, 9)), (MF_ASSIST, (16, 9)), (LARGE.view, LARGE.aspect), (FIFTY.view, FIFTY.aspect), (0x30000000, (16, 9))):
            c = camera(UNLOCK)
            use_view(c, now)
            c.call_site(site, 16, 9, r9=OUT)
            self.assertEqual(struct.unpack("<II", c.read(OUT, 8)), aspect)
        self.assertEqual(camera({}).r32(site), stock.u32(site), "没有打开时一个字节都不动")

    def reaches_the_recorder(self, f):
        """图像处理出来多大；录制再按画面比例从里面取哪一块。"""
        c = Sensor(f.values, K59, f.rate).c
        frame, source, out = OUT + 0x200, OUT + 0x300, OUT + 0x400
        c.write(frame, bytes(0x80))
        c.w32(frame + 0x0C, OUT)
        c.write(source, struct.pack("<II", *f.crop))
        c.call(0x06794E60, out, source, frame)
        width, height = struct.unpack("<II", c.read(out, 8))
        c.write(source, struct.pack("<4H", 0, 0, width, height))
        c.call(0x0679F9C8, source, width | height << 16, f.aspect[0] | f.aspect[1] << 16, out)
        return (width, height), struct.unpack("<4H", c.read(out, 8))

    def test_48p_is_only_scaled_at_the_last_step(self):
        """图像处理来多大就出多大，最后一级再缩成要录的尺寸，和 5.4K 的走法一样。"""
        for f in (LARGE, SMALL):
            size, (x, y, width, height) = self.reaches_the_recorder(f)
            self.assertEqual(size, f.crop)
            self.assertTrue(x + width <= size[0] and y + height <= size[1])
            self.assertLess(abs(Fraction(width, height) / Fraction(*f.saved) - 1), Fraction(1, 1000), "比例差不到千分之一")

    def test_50p_is_point_to_point(self):
        """传感器上的一个像素就是录下来的一个像素：逐像素读，裁多大、处理多大、取多大、录多大，都是同一个数。"""
        self.assertEqual(window(FIFTY.drive[0])[1], (1, 1), "11 号驱动模式不合并也不跳行")
        self.assertEqual(self.reaches_the_recorder(FIFTY), (FIFTY.crop, (0, 0, *FIFTY.crop)))
        self.assertEqual(FIFTY.saved, FIFTY.crop)
        self.assertEqual(Fraction(*FIFTY.aspect), Fraction(*FIFTY.saved), "比例写得不准的话，会少取几列再放大回来")


class Recording(unittest.TestCase):
    @staticmethod
    def recorder(f, **kw):
        return Recorder(f.values, f.rate, size=K59, **kw)

    def test_every_place_gives_the_same_size(self):
        for f in (LARGE, SMALL, FIFTY, FIFTY._replace(values=SMALL.values)):                # 最后一档只管 48p
            self.assertEqual(self.recorder(f).sizes, {f.saved})
            r = self.recorder(f, state=0)
            self.assertEqual((r.file(), r.codec()), (f.saved, f.saved), "拍照档按红键录像，停下来时取景先切回照片，文件还在收尾")

    def test_the_other_areas_are_the_stock_ones(self):
        for f, size in ((LARGE, (3840, 2160)), (FIFTY, (4096, 2160))):
            for area in (APSC, PIXEL):
                on, off = Recorder(UNLOCK, f.rate, area, size=f.size), Recorder({}, f.rate, area, size=f.size)
                self.assertEqual(on.sizes, {size})
                self.assertEqual([on.table(hook) for hook in BLOCKS], [off.table(hook) for hook in BLOCKS])

    def test_other_formats_are_untouched(self):
        for f in (LARGE, FIFTY):
            on, off = self.recorder(f), Recorder({}, f.rate, size=K59)
            for mode in {0x1024, 0x1025, 0x1049, 0x1050, CODEC_54K, CODEC_59K, 0x1060, 0x1066, 0x0F3, CODEC_48, CODEC_50} - {on.mode}:
                self.assertEqual([on.table(hook, mode) for hook in BLOCKS] + [on.codec(mode)], [off.table(hook, mode) for hook in BLOCKS] + [off.codec(mode)], hex(mode))
            for kind in {0x2BC, 0x2BE, 0x2BF, 0x2AF, 0x2AC, 0x2AA, 0x26C} - {on.kind}:
                self.assertEqual(on.file(kind), off.file(kind), hex(kind))
            for kind in (0, 1, 2, 3, 4, 5, 6, 7, 8):
                self.assertEqual(on.frame(kind), off.frame(kind), "分析、监看用的和别的规格的画面不变")

    def test_real_59k_is_recorded_in_full(self):
        """同一个开关放出来的 5.9K 和 6K，也从同样几处问尺寸，不能跟着变小。"""
        r = self.recorder(LARGE)
        for rate in (P24, 1, P25, P30):
            for size in (K59, 11):
                imaging(r.c, size, rate)
                self.assertEqual((r.frame(0xF), r.frame(0xD)), ((5888, 3312), (5952, 3968)), (size, rate))

    def test_all_or_nothing(self):
        """录制器退回原厂那种画质的尺寸，送去编码的每一帧也跟着。"""
        for f, size in ((LARGE, (3840, 2160)), (FIFTY, (4096, 2160))):
            for part in PARTS:
                for it in GROUPS[part].items:
                    if it.at in SITES["video_frame_size"]:
                        continue                                # 三处都在主程序里，和别处一起在、一起不在
                    with self.subTest(part, at=hex(it.at), size=size):
                        r = self.recorder(f)
                        break_one(r.c, it)
                        self.assertEqual(r.sizes, {size})

    # ---- 参数 ----
    def test_48p_is_as_much_work_as_the_official_54k(self):
        """5376×2240 的 47.95p 与 S1H 官方的 5.4K（5376×3584）29.97p：每秒的行数、像素数完全相同，裁切那一侧还少一些。"""
        c = Recorder({}).c
        official = struct.unpack("<29I", c.read(c.call(0x065AF25C, CODEC_54K), 116))
        self.assertEqual(official[8:10], (5376, 3584))
        self.assertEqual((LARGE.saved[0], LARGE.saved[1] * NTSC), (official[8], official[9] * HALF))
        self.assertLess(LARGE.crop[0] * LARGE.crop[1] * NTSC, 6000 * 4000 * HALF)

    def test_50p_is_no_more_work_than_what_has_been_recorded(self):
        """画面左右分给两个编码核心，按 32×32 的格子编。每个核心每秒的格数，夹在这台相机录成过的 5376×2240 47.95p 和 5.9K 29.97p 中间；
        图像处理每秒的像素比 48p 少。"""
        off = Recorder({}, P48, size=K59)
        (width, height), left = off.table("video_encoder", CODEC_59K)[1][8:10], off.table("video_tiles", CODEC_59K)[1][54]
        self.assertEqual((width, height, left), (5888, 3312, 2944))
        blocks = lambda left, height, rate: left // 32 * -(-height // 32) * rate
        self.assertTrue(blocks(LARGE.left, LARGE.saved[1], NTSC) < blocks(FIFTY.left, FIFTY.saved[1], 50) < blocks(left, height, HALF))
        self.assertLess(FIFTY.crop[0] * FIFTY.crop[1] * 50, LARGE.crop[0] * LARGE.crop[1] * NTSC)

    def test_the_large_ones_follow_the_official_54k(self):
        for f, pace in ((LARGE, (5, 24, 1001)), (FIFTY, (3, 24, 1000))):
            r, off = self.recorder(f), Recorder({}, f.rate, size=K59)
            ours, official, own = r.table("video_encoder")[1], off.table("video_encoder", CODEC_54K)[1], off.table("video_encoder")[1]
            width, height = f.saved
            official[8:10], official[21], official[23], official[24] = f.saved, height // 32, height // 32, width // 16 * (height // 32)
            official[10], official[15], official[19] = own[10], own[15], own[19]        # 帧率、GOP、一帧的时长，用这种画质自己的
            self.assertEqual(ours, official)
            self.assertEqual((own[10], own[15], own[19]), pace)
            for hook, get in (("video_quant", 0x065A95F4), ("video_level", 0x065AC688)):
                self.assertEqual(r.c.call_site(SITES[hook][0], r.mode), r.c.call(get, CODEC_54K), hook)
                self.assertEqual(r.c.call_site(SITES[hook][0], 0x1024), r.c.call(get, 0x1024), hook)
            tuning, theirs = r.table("video_tuning")[1], off.table("video_tuning", CODEC_48)[1]
            theirs[459:463] = f.left, height, width - f.left, height
            self.assertEqual(tuning, theirs, "细节参数都照 4K 47.95p：原厂 48 帧以下用的那一套")

    def test_the_small_one_follows_4k_48p(self):
        r, off = self.recorder(SMALL), Recorder({}, P48, size=K59)
        ours, own = r.table("video_encoder")[1], off.table("video_encoder")[1]
        width, height = SMALL.saved
        own[9], own[21], own[23], own[24] = height, height // 32, height // 32, width // 16 * (height // 32)
        self.assertEqual(ours, own)
        for hook, get in (("video_quant", 0x065A95F4), ("video_level", 0x065AC688)):
            self.assertEqual(r.c.call_site(SITES[hook][0], CODEC_48), r.c.call(get, CODEC_48), hook)

    def test_the_split_follows_the_rule(self):
        from tests.test_full60 import Recording as Rule
        for f in (LARGE, SMALL, FIFTY):
            width, height = f.saved
            self.assertEqual((f.left % 128, width % 128, height % 32), (0, 0, 0))
            self.assertEqual(self.recorder(f).table("video_tiles")[1], Rule.tiles_for(width, height, f.left, -(-height // 32 // 4)))


class Switching(unittest.TestCase):
    def set(self, c, value):
        c.w8(SETTINGS_AT + INDEX["video.unlock"], value)
        c.tick(2000)
        c.raw(up=1)

    def reviews(self, c):
        """请原厂重新评估过几次。"""
        return sum(at == Follower.REVIEW for at, *_ in c.calls)

    def test_nothing_is_taken_away_while_in_use(self):
        for f in (LARGE, FIFTY):
            c = camera(UNLOCK)
            use_view(c, f.view)
            self.set(c, 0)
            self.assertEqual([c.r32(MODES + 4), c.r32(MODES + ROOM + 4), Sensor(c, K59, f.rate).crop], [46, 27, f.crop], "相机还没换走，先留着")
            self.assertEqual(c.r32(SITES["video_full_frame"][0]), stock.u32(SITES["video_full_frame"][0]), "但马上不让选")
            use_view(c, MF_ASSIST)
            imaging(c, f.size, f.rate, APSC)                # 原厂重新评估以后，设置和取景都换走了
            c.real.clear()
            c.raw(up=1)
            self.assertEqual(changed(c), set())

    def test_held_from_the_moment_the_settings_are_handed_over(self):
        """设置已经交给成像，它还在算新取景的编号，两个取景都还是旧的：这时候也不能撤。"""
        for size, rate, held in ((K59, P48, True), (K59, P50, True), (UHD, P60, True), (UHD, P50, True), (UHD, P48, False), (C4K, P50, False), (K59, P24, False)):
            c = camera(UNLOCK)
            use_view(c, MF_ASSIST)
            c.w8(SETTINGS_AT + INDEX["video.unlock"], 0)
            imaging(c, size, rate)
            c.tick(2000)
            c.raw(up=1)
            self.assertEqual(changed(c) != set(), held, (size, rate))
            imaging(c, UHD, P24)
            c.tick(2000)
            c.raw(up=1)
            self.assertEqual(changed(c), set())

    def test_the_size_does_not_jump_while_it_is_put_away(self):
        """关掉以后取景还没有换走：48p 选过 4K 的，仍是 3840×1600，不能跳到 5.4K。"""
        for f in (SMALL, FIFTY):
            r = self.recorder_at_work(f)
            r.c.real, real = [], r.c.real
            self.set(r.c, 0)
            r.c.real = real
            self.assertEqual(r.sizes, {f.saved})

    @staticmethod
    def recorder_at_work(f):
        r = Recorder(f.values, f.rate, size=K59)
        r.c.raw(up=1)
        use_view(r.c, f.view)
        return r

    def test_changing_the_size_needs_nothing_else(self):
        """48p 从 5.4K 换成 4K：读法、裁切都一样，只有录成多大不同，立刻生效。50p 不受影响。"""
        for f, saved in ((LARGE, SMALL.saved), (FIFTY, FIFTY.saved)):
            r = self.recorder_at_work(f)
            before, writes = changed(r.c), r.c.diag("patch_writes")
            r.c.real, real = [], r.c.real
            self.set(r.c, 2)
            self.assertEqual((changed(r.c), r.c.diag("patch_writes")), (before, writes))
            r.c.real = real
            self.assertEqual(r.sizes, {saved})

    def test_the_stock_reviews_its_settings(self):
        """放行的规格变了，就请原厂重新评估一遍；只换 48p 的尺寸不用。"""
        c = camera({"video.menu": 1})
        c.raw(up=1)
        n = self.reviews(c)
        for value, more in ((1, 1), (2, 1), (0, 2), (0, 2)):
            self.set(c, value)
            c.raw(up=1)
            self.assertEqual(self.reviews(c) - n, more, value)

    def test_the_stock_follows_all_the_way(self):
        """画质选着哪一种、区域选着 FULL，在我们的菜单里打开、换档、关掉：原厂跟着换过去、换回来，任何时候都有读法。"""
        for quality, size, view, without in ((0x9D, K59, LARGE.view, (0xBE, FHD, FULL)), (0x8C, K59, FIFTY.view, (0x8C, C4K, APSC)),
                                             (0x9B, UHD, 0x10000000 | 44, (0x9B, UHD, APSC)), (0x9C, UHD, 0x10010000 | 25, (0x9C, UHD, APSC))):
            with self.subTest(hex(quality)):
                c = camera({})
                f = Follower(c, quality)
                self.assertEqual(f.now[:3], without, "没有我们的程序时，原厂自己换成 1080p（4K 48p 不在它的名单里），或者换成 APS-C，不会黑屏")
                seen = []
                for value in (1, 2, 0):
                    self.set(c, value)
                    for _ in range(3):
                        c.tick(2000)
                        c.raw(up=1)
                        f.follow(c)
                    seen.append(f.now[:4])
                self.assertEqual(seen[:2], [(quality, size, FULL, view)] * 2)
                self.assertEqual(seen[2][:3], without)
                self.assertEqual(changed(c), set(), "换走以后就撤干净了")

    def test_a_format_that_is_taken_away_is_replaced_by_a_stock_one(self):
        """选着我们放出来的规格，再把放行它的那一项关掉，别的项开着哪些都一样：原厂从放行名单里从头找一种顶上。顶上的要是原厂的规格，
        而且查得到读法。我们加的排在前面的话，顶上的可能是没有读法的那几种，屏幕就黑了。"""
        def allowed(c):
            """两种制式的放行名单。"""
            out = set()
            for at in (0x06462C34, 0x06462C40):
                at = c.r32(at)
                while c.r16(at) != 0xFFFF:
                    out.add(c.r16(at) & 0xFFF)
                    at += 2
            return out
        keys = [s.key for s in catalog.SETTINGS if any("lists" in names for names in s.needs.values())]
        original, tried = allowed(camera({})), 0
        for key in keys:
            added, others = allowed(camera({key: 1})) - original, [k for k in keys if k != key]
            for some in range(1 << len(others) if added else 0):
                values = {k: 1 for n, k in enumerate(others) if some >> n & 1}
                c = camera(values)
                for quality in sorted(added - allowed(c)):
                    with self.subTest(hex(quality), off=key, on=values):
                        self.assertIn(Follower(c, quality).now[0], original)
                        tried += 1
        self.assertGreater(tried, 0, "一种都没有试到")

    def test_reviewed_again_after_a_repair(self):
        """原厂重新载入某块内存，冲掉了一处改动；补回来之前它要是问过，已经退到别的区域了，所以补完要请它再评估一遍。"""
        def after(values, part):
            c = camera(values)
            c.raw(up=1)
            n = self.reviews(c)
            break_one(c, GROUPS[part].items[-1])
            for _ in range(2):
                c.tick(2000)
                c.raw(up=1)
            return self.reviews(c) - n
        for part in (*PARTS, "full_pick"):
            self.assertEqual(after(UNLOCK, part), 1, part)
        self.assertEqual(after({"video.menu": 1}, "lists"), 0, "没有放行全画幅，就不用麻烦它")


if __name__ == "__main__":
    unittest.main()
