"""性能预算：每条路径上我们自己的代码最多执行多少条指令。

相机主频在 1 GHz 上下，十万条约 0.1 毫秒。上限比现在的实际值高一些，多数在两成以内，超过就说明有什么变慢了。"""
import re
import unittest

import catalog
from tools import layout
from tests.camera import BACK, DOWN, INFO, NEXT, PREVIOUS, RIGHT, UC_ARM_REG_CPSR, UC_HOOK_CODE, Camera, program
from tests.focus import Shot, path
from tests.focuslog import Take
from tests.helpers import camera, settings_file, turn
from tests.video import APSC, K59, P48, P50, P60, UHD, Recorder

BUSY = {"video.unlock": 1, "video.menu": 1, "video.hdmi": 1}


def broadcasts(c: Camera, what) -> int:
    """执行 what 时，让所有核心丢弃指令缓存（ICIALLUIS）多少次。"""
    sites = [layout.MAIN_AT + m.start() - layout.SEGMENT for m in re.finditer(rb"\x07\xee\x11[\x0f\x1f\x2f\x3f\x4f\x5f\x6f\x7f\x8f\x9f\xaf\xbf\xcf\xef]", program())
             if m.start() >= layout.SEGMENT and m.start() % 2 == 0]
    assert sites
    n = [0]
    hooks = [c.uc.hook_add(UC_HOOK_CODE, lambda *_: n.__setitem__(0, n[0] + 1), begin=s, end=s) for s in sites]
    c.uc.ctl_flush_tb()
    what()
    for h in hooks:
        c.uc.hook_del(h)
    c.uc.ctl_flush_tb()
    return n[0]


def masked(c: Camera, what) -> int:
    """执行 what 时，我们最多连续关着中断跑了多少条指令。"""
    now = longest = 0

    def step(u, *_):
        nonlocal now, longest
        now = now + 1 if u.reg_read(UC_ARM_REG_CPSR) & 0x80 else 0
        longest = max(longest, now)
    c.uc.hook_add(UC_HOOK_CODE, step, begin=layout.BOOT_AT, end=layout.LOADER_STATE - 1)
    c.uc.ctl_flush_tb()
    c.limit = 0
    what()
    return longest


class Limited(unittest.TestCase):
    def within(self, limit, c, what, *args):
        used = c.count(what, *args)
        self.assertLessEqual(used, limit)
        self.assertGreater(used, limit // 3, "预算已经过宽，请收紧")


class Language(Limited):
    def test_change_of_language(self):
        """整屏的字全换掉。英文的字母大多头一次用到，要先解开。"""
        c = camera().open_menu()
        c.key(PREVIOUS)
        for limit in (2_600_000, 1_700_000, 1_700_000):
            self.within(limit, c, c.key, RIGHT)
        c.key(BACK), c.live_view()
        self.within(1_990_000, c, c.open_menu)          # 停在上次那一页，全菜单数它字最多


class Budget(Limited):
    def test_load(self):
        c = Camera()
        self.within(840_000, c, c.load)                 # 核对整个程序，每 1 KB 约 1,300 条；再把变量清零，每 1 KB 约 750 条，对焦记录要留 118 KB，清它就占了近 9 万条

    def test_closed_menu_costs_nothing_noticeable(self):
        c = camera(BUSY)
        c.stock_frame()
        self.within(220, c, c.stock_frame)
        self.within(140, c, lambda: c.raw(down=1))
        self.within(300, c, lambda: c.raw(up=1))
        c.tick(1500)
        self.within(10_800, c, lambda: c.raw(up=1))     # 每秒至多一次的对账

    def test_open_menu(self):
        """每个字第一次用到时要解压，一个约六万条，解好就一直留着。所以每样东西第一次出现时久一些。"""
        c = camera(BUSY)
        self.within(5_700_000, c, c.open_menu)          # 装上电池后头一次打开，八十多个字
        self.within(280_000, c, c.key, DOWN)
        self.within(780_000, c, c.key, RIGHT)
        self.within(780_000, c, c.key, NEXT)
        self.within(6_000_000, c, c.key, INFO)          # 说明里的生字最多
        self.within(1_160_000, c, c.key, INFO)
        self.within(22_000, c, c.run, 1000)             # 菜单开着、没有操作
        self.within(1_300, c, c.key, BACK)
        self.within(47_000, c, c.live_view)             # 对账并保存，卡上原来的文件只有三行。写的文件里列着全部 LUT，多一个约 230 条
        self.within(1_130_000, c, c.open_menu)          # 字都解好了
        self.within(2_220_000, c, c.key, INFO)
        c.key(INFO), c.key(RIGHT), c.run(1000), c.key(BACK)
        self.within(76_000, c, c.live_view)             # 平时的对账并保存：写以前先看卡上哪份完整，要读完上次写的那份

    def test_menu_in_the_fast_finder(self):
        """取景器每秒 120 帧：画好以后还要把每两行平均成一行，整屏的约多一倍，挪一下光标多三分之一。字都解好以后再数。"""
        c = camera(BUSY, lambda c: c.switch(2, 120)).open_menu()
        for key in (DOWN, INFO, INFO, BACK):
            c.key(key)
        self.within(3_600_000, c, c.open_menu)
        self.within(340_000, c, c.key, DOWN)
        self.within(2_050_000, c, c.key, INFO)
        self.within(2_350_000, c, c.key, INFO)

    def test_recording_hooks(self):
        """录制时每帧都有人来问画面尺寸，三处合计。录的不是我们加的规格时几乎不花时间。"""
        for rate, size in ((P60, UHD), (P48, K59), (P50, K59)):
            self.within(4_100, (r := Recorder({"video.unlock": 1}, rate, size=size)).c, r.frame)
        self.within(105, (r := Recorder({"video.unlock": 1}, area=APSC)).c, r.frame)

    def test_focus_hooks(self):
        """对焦任务每帧跑一次，三处合计。一帧和一帧不一样，连着看一秒。"""
        still, toward = path((0, 2.5)), path((0, 5), (1.5, 5), (4, 2))
        for limit, seconds, metres, face in ((470, 1.5, still, False), (1200, 1.5, still, True), (1250, 3.0, toward, True)):      # 没有人脸；人不动；正在跟
            s = Shot({"focus.face": 1}, metres, face=lambda t: face).run(seconds)
            for _ in range(24):
                self.within(limit, s, s.frame)
        s = Shot({}, toward).run(3.0)
        self.assertEqual(s.count(s.frame), 0, "关着的时候，原厂走不到我们这里")

    def test_focus_log(self):
        """对焦记录每帧多花的，不管追焦开没开都差不多。没有在录像时几乎不花时间。"""
        toward = path((0, 5), (1.5, 5), (4, 2))
        for values, filming, idle in (({"focus.log": 1}, 880, 385), ({"focus.face": 1, "focus.log": 1}, 2100, 1600)):
            s = Take(values, toward).run(2.0)
            for _ in range(24):
                self.within(filming, s, s.frame)
            s.rolling = lambda t: False
            s.run(0.2)
            for _ in range(6):
                self.within(idle, s, s.frame)

    def test_interrupts_are_never_off_for_long(self):
        """关着中断时，这个核心上别的任务全停着。"""
        c = Camera({layout.SETTINGS_FILE: settings_file({**{s.key: len(s.values) - 1 for s in catalog.SETTINGS}, "color.lut": catalog.LUTS[0].number})})
        self.assertLessEqual(masked(c, c.load), 400)
        c = camera({}).open_menu()                          # 先开一次，把字解好：解字不关中断，一条条数却很慢
        c.key(BACK)
        self.assertLessEqual(masked(c, c.open_menu), 400)
        for key in ("view.hz120", "video.unlock"):
            c = turn(camera({}), key, times=0)              # 走过去的路上不用数，只数按下去那一下
            self.assertIn(masked(c, lambda: c.key(RIGHT)), range(100, 401), "太短说明没有数到")

    def test_a_change_is_broadcast_once(self):
        c = camera(BUSY).open_menu()
        for _ in range(3):
            self.assertLessEqual(broadcasts(c, lambda: c.key(RIGHT)), 1)
            c.key(DOWN)
        self.assertEqual(broadcasts(c, lambda: c.key(DOWN)), 0)
        self.assertEqual(broadcasts(Camera(dict(c.card["A"])), lambda: None), 0)


if __name__ == "__main__":
    unittest.main()
