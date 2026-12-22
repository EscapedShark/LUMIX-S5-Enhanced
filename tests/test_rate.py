"""HEVC 码率：200M 的几种降到 150M、100M。换算、剩余时间、界面上的字都由真实的原厂代码回答；
降下来的数，要和原厂自己 150M、100M 那两档一模一样。

剩余时间要从屏幕真正用的入口进去查：平常录像和慢动作、快动作走的不是同一条路，前者不看编码实际的码率。"""
import functools
import struct
import unittest

from unicorn.arm_const import UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3

from tests.camera import SCRATCH, STACK, VAR
from tests.helpers import INDEX, SETTINGS_AT, camera, changed
from tests.video import FILE_FORMAT, FULL, K59, OUT, P48, P50, P60, QUALITIES, SITES, UHD, copy, imaging, words
from tests.video import FILE_FORMATS as FORMATS
from tools import stock

SHARE = {0: 100, 1: 75, 2: 50}                          # 三个取值各降到百分之几
OWN = {1: 0x105A, 2: 0x1066}                            # 原厂自己 150M、100M 的 HEVC
MOV, HEVC = 8, 2                                        # 种类；编码
MOST, AVERAGE = 6, 18                                   # 编码参数里，最大和平均码率是第几个
MODE, PERCENT = 4, 0x1278                               # 一路编码的记录里，编号和百分比在哪里


class Coder:
    """录制器问“这一路按多大的码率录”：打开一路、给百分比、取参数，次序和原厂一样。"""
    REAL = [(0x06547A00, 0x06548200), (0x065A3000, 0x065B3000), (0x066C1E00, 0x066C2700)]

    def __init__(self, value, others=None):
        self.c = c = camera({"video.hevc_rate": value, **(others or {})})
        copy(c, 0x08A7F3B0, 0x0709FD68, 8)                              # 开机初值：百分比是 100
        copy(c, 0x08A9D938, 0x070BE2F0, 8)                              # 开机初值：在录像，不是在拍 6K 连拍
        copy(c, 0x08AA45E0, QUALITIES, 222 * 40)                        # 录像规格表
        c.answers = {0x066C23AC: 0, 0x066C2558: 0, 0x066C261C: lambda a: c.write(a[0], bytes(a[1]))}     # 信号量；清零一块内存

    def __call__(self, mode, percent=None):
        """编码参数（29 个字）和码率控制的两个数。"""
        c = self.c
        c.real = self.REAL
        handle = c.call(0x06547A84, mode)
        if percent is not None:
            c.w32(OUT, percent)
            c.call(0x06548142, handle, OUT)
        at = c.call(0x06547BA4, handle)
        out = c.read(at, 116) if at else b""
        at = c.call(0x06547F4C, handle)
        out += c.read(at, 8) if at else b""
        c.call(0x06547B12, handle)
        c.real = []
        return struct.unpack(f"<{len(out) // 4}I", out)

    def rate(self, mode, percent=None):
        """最大码率、平均码率、码率控制的两个数。"""
        got = self(mode, percent)
        return got[MOST], got[AVERAGE], *got[29:]


@functools.lru_cache(maxsize=1)
def untouched():
    return Coder(0)


@functools.lru_cache(maxsize=None)
def was(mode, percent=None):
    """不降码率时的样子。"""
    return untouched()(mode, percent)


@functools.lru_cache(maxsize=1)
def lowered():
    """该降的：装进 MOV 的 HEVC 录像，平均码率是 200M 那一档的。和 6K 照片（装进 MP4）共用编号的三个不算，没有哪种画质用它们录 MOV。"""
    used = lambda mov: {mode for row in FORMATS.values() if row[4] == HEVC and (row[1] == MOV) == mov for mode in row[11:13] if was(mode)[AVERAGE] == 192_000_000}
    return used(True) - used(False)


class Encoder(unittest.TestCase):
    def test_which_ones(self):
        self.assertEqual(lowered(), {0x1024, 0x1025, 0x1049, 0x104A, *range(0x1052, 0x105A), *range(0x105E, 0x1066)})

    def test_the_numbers_are_the_makers_own(self):
        for value, own in OWN.items():
            coder, expected = Coder(value), untouched().rate(own)
            self.assertEqual(expected[:2], (2_000_000 * SHARE[value], 1_920_000 * SHARE[value]))
            for mode in sorted(lowered()):
                self.assertEqual(coder.rate(mode), expected, hex(mode))

    def test_nothing_but_the_rate_changes(self):
        """尺寸、帧率、GOP、分块都不动；别的规格（H.264、6K 照片、原厂自己低一档的）一个数都不变。"""
        every = {mode for row in FORMATS.values() for mode in row[11:13]}
        for value in OWN:
            coder = Coder(value)
            for mode in sorted(every):
                before, now = list(was(mode)), list(coder(mode))
                if mode in lowered():
                    for k in (MOST, AVERAGE, 29, 30):
                        self.assertLess(now[k], before[k])
                        now[k] = before[k]
                self.assertEqual(now, before, hex(mode))

    def test_slow_and_quick_motion(self):
        """慢动作给的百分比不到 100，快动作超过 100（原厂这时当 100）：都在原厂的基础上打折，多出来的不到 200M 的百分之一。"""
        for value in OWN:
            coder = Coder(value)
            for percent in (1, 10, 40, 41, 50, 80, 99, 100, 125, 200, 240, 2400):
                before, now = was(0x1056, percent), coder(0x1056, percent)
                for k in (MOST, AVERAGE):
                    exact, step = before[k] * SHARE[value] // 100, was(0x1056)[k] // 100
                    self.assertTrue(exact <= now[k] < exact + step, (value, percent, k))
                self.assertEqual(coder(0x105A, percent), was(0x105A, percent))

    def test_the_formats_we_make_ourselves(self):
        """全画幅 3K 60/50p、21:9 48p 和 50p 用的是我们自己的一份参数，也跟着降。"""
        for value, mode, size, rate in ((1, 0x1024, UHD, P60), (1, 0x1025, UHD, P50), (1, 0x1061, K59, P48), (2, 0x1061, K59, P48), (1, 0x104A, K59, P50)):
            others = {"video.unlock": value}
            whole, coder = Coder(0, others), Coder(1, others)
            for each in (whole, coder):
                imaging(each.c, size, rate, FULL)
            self.assertNotEqual(whole(mode)[8:10], was(mode)[8:10], "用上了我们那一份")
            self.assertEqual(coder(mode)[8:10], whole(mode)[8:10])
            self.assertEqual(coder.rate(mode)[:2], (150_000_000, 144_000_000))

    def test_the_replaced_instruction(self):
        """原来只是一条取数的指令，放进 r1；算到一半的 r0、r2、r3 不能动。"""
        site = SITES["video_rate"][0]
        self.assertEqual(stock.u32(site), 0x1278F8D5, "ldr.w r1,[r5,#0x278]")
        c, record, encoder = Coder(2).c, SCRATCH + 0xC000, SCRATCH + 0xE000
        for mode, average, percent, result in ((0x1056, 192_000_000, 100, 50), (0x1056, 192_000_000, 40, 20), (0x1003, 192_000_000, 100, 100), (0x105A, 144_000_000, 70, 70)):
            c.w32(record + MODE, mode)
            c.w32(record + PERCENT, percent)
            c.w32(encoder + 4 * AVERAGE, average)
            r0 = c.call_site(site, 0x11111111, 0, 0x22222222, 0x33333333, r4=encoder, r5=record + 0x1000)
            self.assertEqual((r0, *(c.uc.reg_read(r) for r in (UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3))), (0x11111111, result, 0x22222222, 0x33333333))

    def test_a_change_during_a_recording_waits(self):
        """编码的、写文件的、算剩余时间的都会来问，一段录像里必须一直是同一个数。"""
        coder = Coder(1)
        c = coder.c

        def choose(value):
            c.w8(SETTINGS_AT + INDEX["video.hevc_rate"], value)
            c.tick(2000)
            c.raw(up=1)
            return coder.rate(0x1056)[0]
        c.w8(VAR["recording"], 1)
        self.assertEqual([choose(2), choose(0)], [150_000_000] * 2)
        c.w8(VAR["recording"], 0)
        self.assertEqual([choose(2), choose(1), choose(0)], [100_000_000, 150_000_000, 200_000_000])
        self.assertEqual(changed(c), set())


class Screens(unittest.TestCase):
    """界面上看到的，和实际录的要一致。"""
    TEXTS = {0x261F: 400, 0x2624: 200, 0x2620: 150, 0x2621: 100, 0x262B: 72, 0x262A: 50}
    ROWS = [words(QUALITIES + 40 * k, 10) for k in range(221)]

    def text(self, coder, quality):
        coder.c.real = [(0x066B0000, 0x066C0000), (0x07330000, 0x07340000)]
        return coder.c.call_site(SITES["video_rate_text"][0], quality, 0x07502766, 2)

    def format(self, coder, quality):
        coder.c.real = [(0x06820000, 0x06830000), (0x066B0000, 0x066C0000)]
        return FORMATS.get(coder.c.call(FILE_FORMAT, quality))

    def test_the_details_page_says_the_real_rate(self):
        checked = {value: 0 for value in SHARE}
        for value in SHARE:
            coder = Coder(value)
            for quality, *_ in self.ROWS:
                row, text = self.format(untouched(), quality), self.text(coder, quality)
                self.assertEqual(self.text(coder, quality | 0x8000), self.text(untouched(), quality | 0x8000))
                if row and row[4] == HEVC and text in self.TEXTS:
                    self.assertNotIn(row[0], (0x2ED, 0x2EE), "用 6K 照片的编号录 MOV 的两种格式，没有哪种画质会用到")
                    for mode in row[11:13]:
                        self.assertEqual(coder.rate(mode)[0], 1_000_000 * self.TEXTS[text], (value, hex(quality), hex(mode)))
                        checked[value] += 1
                else:
                    self.assertEqual(text, self.text(untouched(), quality), "别的规格写什么都照旧")
        self.assertGreater(min(checked.values()), 50)

    def test_the_other_columns_are_as_before(self):
        on, off, site = Coder(2), untouched(), SITES["video_rate_text"][0]
        for column in (0, 1, 3, 4):
            for quality in (0x9B, 0xF4, 0xED, 0x9D, 0xA1, 0xF9):
                on.c.real = off.c.real = [(0x066B0000, 0x066C0000), (0x07330000, 0x07340000)]
                self.assertEqual(on.c.call_site(site, quality, 0x07502766, column), off.c.call_site(site, quality, 0x07502766, column))


class Remaining(unittest.TestCase):
    """屏幕上的“还能录多久”，单位秒。只有卡上的空间是我们给的，其余都是原厂代码算的。"""
    FREE = 64 * 10**9
    NOW, STATE, TIMES, CARDS = 0x0B3C9724, 0x0B3C94E8, 0x0B3C9568, 0x0B592200   # 录制器记着的：正在录什么；报到哪里了；时间；每张卡还有多少空间
    REAL = [*Coder.REAL, (0x0656D000, 0x0656F000), (0x0675D9E0, 0x0675DA00), (0x068A0000, 0x068F0000), (0x07730000, 0x07750000),
            (0x0782B000, 0x0782C000), (0x07860000, 0x07870000), (0x07888000, 0x07893000)]
    ROWS = [(row, pal) for row in FORMATS.values() if row[1] in (7, MOV) and row[4] == HEVC for pal in (0, 1)]

    def standby(self, coder, row, pal, frames=0):
        """待机时界面来问。frames 是慢动作、快动作的每秒格数，0 是平常录像。"""
        c, settings = coder.c, SCRATCH + 0xA000
        c.real = self.REAL
        c.answers[0x0773AEDC] = lambda a: c.write(a[0], struct.pack("<II", self.FREE >> 32, self.FREE & 0xFFFFFFFF)) or 0      # 卡上还剩多少
        c.write(settings, bytes(0x80))
        for at, v in ((0, row[0]), (0x70, frames > 0), (0x74, frames)):
            c.w32(settings + at, v)
        c.w32(self.NOW + 0x50, pal)
        c.write(STACK + 0x3F000, bytes(12))                             # 第 5 到第 7 个参数
        return c.call(0x07889FFE, settings, 1)

    def recording(self, coder, row, pal, frames=0):
        """录像中，录制器每半秒给界面发一条消息，第 2 个数是剩余时间。录像种类由原厂自己定。"""
        c, sent = coder.c, []
        c.real = self.REAL
        c.answers[0x07864854] = lambda a: sent.append((a[0], *struct.unpack("<7I", c.read(a[2], 28)))) or 0
        c.answers[0x0681E64C] = 0
        for at, v in ((0x28, 0), (0x3C, row[0]), (0x50, pal), (0x6C, frames > 0), (0x70, frames)):
            c.w32(self.NOW + at, v)
        c.w32(self.NOW + 0x40, c.call(0x07863ED4, row[0], self.NOW + 0x6C))
        c.write(self.CARDS, struct.pack("<6I", 0, 1, self.FREE & 0xFFFFFFFF, self.FREE >> 32, 0, 0))
        c.w32(self.TIMES + 0x30, 0xFFFFFFFF)
        c.w32(self.STATE + 0x58, 0x7FFFFFFF)                            # 一段最长能录多久
        c.w32(self.STATE + 0x5C, 0)                                     # 上一次报到第几个半秒
        c.call(0x077431BC, 10 * 90000, 0)                               # 已经录了 10 秒
        (what, _, left, *_), = sent
        self.assertEqual(what, 0x227)
        return left

    def everywhere(self, coder, row, pal):
        """平常录像时用到剩余时间的三处：待机、录像中，还有录像中另外看一眼是不是快满了（不到 2 秒就停）。"""
        standby, recording = self.standby(coder, row, pal), self.recording(coder, row, pal)
        coder.c.w16(OUT, self.FREE >> 32)
        coder.c.w32(OUT + 4, self.FREE & 0xFFFFFFFF)
        return standby, recording, coder.c.call(0x07745E98, OUT)

    def test_an_ordinary_recording(self):
        """降过的，三处都和原厂自己 150M、100M 的格式一模一样；别的一秒都不差。"""
        own = {mode: next(row for row in FORMATS.values() if mode in row[11:13]) for mode in (0x1056, *OWN.values())}
        was = [self.everywhere(untouched(), row, pal) for row, pal in self.ROWS]
        for value, mode in {0: 0x1056, **OWN}.items():
            seconds = int(self.FREE / (2_000_000 * SHARE[value] / 8))
            expected = self.everywhere(untouched(), own[mode], 0)
            self.assertEqual(expected, (seconds - 2, seconds - 2, seconds))
            coder = Coder(value)
            for before, (row, pal) in zip(was, self.ROWS):
                self.assertEqual(self.everywhere(coder, row, pal), expected if row[11 + pal] in lowered() else before, (value, hex(row[0]), pal))

    def test_slow_and_quick_motion(self):
        """慢动作、快动作原厂照实际的码率算，另加每秒 125000 字节的声音之类。"""
        rows = [(row, pal, frames) for row, pal in self.ROWS if row[1] == MOV for frames in (24, 60)]
        was = [(self.standby(untouched(), *each), self.recording(untouched(), *each)) for each in rows]
        for value in OWN:
            coder = Coder(value)
            for before, (row, pal, frames) in zip(was, rows):
                now = self.standby(coder, row, pal, frames), self.recording(coder, row, pal, frames)
                if row[11 + pal] not in lowered():
                    self.assertEqual(now, before)
                    continue
                for a, b in zip(before, now):
                    self.assertAlmostEqual((self.FREE / b - 125_000) / (self.FREE / a - 125_000), SHARE[value] / 100, delta=0.03, msg=(value, hex(row[0]), pal, frames))

    def test_only_what_the_encoder_really_does(self):
        """名义上降了的，和编码器真的降了的，必须是同一批，降得也一样多。表里没有的格式，照原厂的回答。"""
        def told(coder, number):
            """原厂问一种格式名义上每秒多少字节，算剩余时间用的。"""
            coder.c.real = self.REAL
            return coder.c.call(0x077431B2, number)
        for value in OWN:
            coder = Coder(value)
            for row in FORMATS.values():
                for mode in row[11:13]:
                    self.assertEqual(told(coder, row[0]), row[6] * (SHARE[value] if mode in lowered() else 100) // 100 // 8, (value, hex(row[0]), hex(mode)))
            for number in {0, 0x3FF, 0xFFFF, 0xFFFFFFFF} - set(FORMATS):
                self.assertEqual(told(coder, number), told(untouched(), number))


if __name__ == "__main__":
    unittest.main()
