"""每一种选得到的录像规格，都要查得到传感器读法；传感器的帧率、菜单上写的和写进文件的，三个要一致。

查不到时原厂不报错：它退到拍照取景的那种读法，画面对不上，可能黑屏。界面、设置转换、成像、取时序、选文件格式，都运行真实的原厂代码。"""
import struct
import unittest

from catalog.focus import FOCUS_LOG
from tests.camera import STACK
from tests.helpers import camera
from tests.video import FHD, FILE_FORMAT, FILE_FORMATS, OUT, P24, QUALITIES, SYSTEM_50, Follower, Screen, Sensor, hand_over, words
from tools.focuslog import KEPT

ALLOW_NTSC, ALLOW_PAL = 0x06462C34, 0x06462C40          # 放行名单的指针
TIMING = 0x06720560                                     # 这种读法一帧的时序：行周期、另一个行周期、每帧行数
FPS = {0: 24000 / 1001, 1: 24, 2: 25, 3: 30000 / 1001, 4: 48000 / 1001, 5: 48, 6: 50, 7: 60000 / 1001, 8: 100, 9: 120000 / 1001}
FORMATS = {row[0]: row[1:4] for row in (words(QUALITIES + 40 * k, 10) for k in range(221))}       # 画质 -> 录制格式、尺寸、帧率
IN_FILE = {0: 0, 1: 8, 2: 1, 3: 1, 4: 2, 5: 9, 6: 3, 7: 3, 8: 4, 9: 4}  # 菜单上的帧率 -> 文件格式里的帧率。25 和 29.97 合用一个，由系统频率区分
EVERYTHING = {"video.unlock": 1}
ALL_INTRA = (0x90, 0x98, 0xA3, 0xA9, 0xB5, 0xB8, 0xBC, 0xCA, 0xD0)


class Readout(unittest.TestCase):
    def offered(self, c, pal):
        """放行名单里的每一种画质，裁切版本和它是同一种。"""
        at, out = c.r32(ALLOW_PAL if pal else ALLOW_NTSC), []
        while (q := c.r16(at)) != 0xFFFF:
            if not q & 0x8000:
                out.append(q)
            at += 2
        return out

    def readout(self, c, quality):
        """依次选三种图像区域：各自生效的区域、成像用的模式和帧率、传感器每秒几帧。"""
        _, size, rate = FORMATS[quality]
        for area in sorted(set(Screen(c, quality).in_effect)):
            told = hand_over(c, size, rate, area)
            s = Sensor(c, told[0x18A], told[0x187], told[0xB3])
            c.call(0x0649E09A, s.mode, OUT)
            c.call(TIMING, OUT, OUT + 0x100)
            line, _, lines = struct.unpack("<3H", c.read(OUT + 0x100, 6))
            yield area, s, 81e6 / (line * lines)

    def written(self, c, quality):
        """写进文件的帧率：文件格式由原厂自己选。"""
        c.real, c.answers = [(0x06800000, 0x06830000), (0x066B0000, 0x066C0000)], {}
        c.w32(STACK + 0x3F000, 0)                       # 第五个参数在栈顶
        return FILE_FORMATS[c.call(FILE_FORMAT, quality, 0, 0, 0)][2]

    def check(self, values):
        for pal in (0, 1):
            c = camera(values)
            c.w8(SYSTEM_50, pal)
            for quality in self.offered(c, pal):
                rate = FPS[FORMATS[quality][2]]
                with self.subTest(f"{quality:#x}", pal=pal, values=values):
                    self.assertEqual(self.written(c, quality), IN_FILE[FORMATS[quality][2]], f"菜单上是 {rate:.3f} 帧，写进文件的不是")
                for area, s, fps in self.readout(c, quality):
                    with self.subTest(f"{quality:#x}", area=area, pal=pal, values=values):
                        self.assertTrue(s.mode and not s.complaints, "没有读法")
                        self.assertLess(min(abs(fps / rate - n) for n in (1, 2)), 2e-4, f"传感器每秒 {fps:.3f} 帧，菜单上写 {rate:.3f}")

    def test_everything_we_offer_can_be_read(self):
        self.check(EVERYTHING)

    def test_stock_formats_keep_their_rate(self):
        """关着时原厂的每一种也过得了这一关，说明上面查的是对的。"""
        self.check({})

    def test_how_long_the_focus_log_lasts(self):
        """对焦记录的说明写着 24p 能放多久：传感器每读一次记一帧，而 24p 时有的规格每秒读 48 次。"""
        c, lasts = camera(EVERYTHING), {}
        c.w8(SYSTEM_50, 0)
        for quality in self.offered(c, 0):
            _, size, rate = FORMATS[quality]
            for area, _, fps in self.readout(c, quality) if rate == P24 else ():
                lasts.setdefault(not area and size != FHD, set()).add(round(KEPT / fps))
        self.assertEqual(lasts, {True: {160}, False: {80}})
        self.assertIn("24p 能放最后 80 秒，全画幅 4K 以上 160 秒。", FOCUS_LOG.help[2])

    def test_a_wrong_file_format_would_be_noticed(self):
        """旧版的“真 24.00p”把 6K 23.98p 的文件格式换成了 24.00 帧的那一种，菜单上看不出来。"""
        for word, rate in ((0x20A9, 0), (0x20AA, 1)):
            c = camera({}, prepare=lambda c: c.w16(0x06825ABE, word))
            self.assertEqual(self.written(c, 0xED), IN_FILE[rate])

    def test_exactly_24_frames_has_a_timing_that_nothing_leads_to(self):
        """24.00p 的几种：传感器每秒读 24.00 次的时序原厂有，照尺寸和帧率却找不到它，落到拍照取景的那一种。所以只在菜单里放行不够。"""
        self.assertIn([1, 2400, 0x06FB6758], [words(0x06FC0248 + 12 * k, 3) for k in range(71)])
        for quality in (0xEE, 0xF2, 0x9A, 0xAB, 0xAC, 0xBB, 0xD3, 0xD4):
            _, size, rate = FORMATS[quality]
            with self.subTest(f"{quality:#x}"):
                self.assertEqual(FPS[rate], 24)
                s = Sensor({}, size, rate)
                found = [(s.c.call(0x0649E09A, mode, OUT), s.c.read(OUT, 0x30))[1] for mode in (s.mode, 0x10000)]     # 0x10000 是拍照取景
                self.assertEqual(*found)

    def test_an_old_choice_is_replaced(self):
        """旧版列出过整数 24 帧和 ALL-I 的规格。相机里还留着这个选择的话，原厂会换成别的；换成的那种没有读法，Follower 会报错。"""
        for values in (EVERYTHING, {"video.menu": 3}, {}):
            for quality in (0xEE, 0xF2, 0x9A, 0xAB, 0xAC, 0xBB, 0xD3, 0xD4, *ALL_INTRA):
                with self.subTest(f"{quality:#x}", values=values):
                    self.assertNotEqual(Follower(camera(values), quality).now[0], quality)


if __name__ == "__main__":
    unittest.main()
