"""120Hz 取景：改完参数表，还要请原厂把平常的取景重新套用一次。

取景的切换运行真实的原厂代码（请求队列、状态机、查模式表、提交和核对参数），传感器由模型扮演。"""
import struct
import unittest

from unicorn import UC_HOOK_MEM_READ
from unicorn.arm_const import UC_ARM_REG_CPSR

from tests.camera import ALIAS, BACK, RIGHT, VAR, Camera
from tests.helpers import INDEX, SETTINGS_AT, camera, turn

REQUESTS, SWITCHING = VAR["view_requests"], VAR["view_switching"]
ON = {"view.hz120": 1}
NONE, IN_USE, AGAIN = 0, 1, 2
MACHINE = 0x08AABA20                            # 状态机：+0x14 状态，+0x18 目标，+0x1C 当前
SENSOR = 0x08AAC214                             # 参数：+4 和 +0x10 是提交的，+8 和 +0x20 是传感器正在用的
STEP, TAKE_REQUEST = 0x066643E2, 0x0666469E
NAMES, VIEWS, DO_NOTHING = 0x08AABD68, 0x0B700000, 0x06300040       # 原厂的取景描述；这里放两个替身
WAITING = 4                                     # 参数已经提交，等传感器用上
STOCK_60, HZ_120 = (0, 0, 60, 0x08AAC02B), (0, 2, 120, 0x08AAC04C)      # 模式表第 0 行除编号以外的 4 个字


def live(c, first=IN_USE, others=()):
    """原厂的取景请求队列。others：正在请求的其他几家。"""
    c.write(REQUESTS, struct.pack("<20I", first, *(int(i in others) for i in range(1, 20))))
    return c


def row(c, n):
    return struct.unpack("<5I", c.read(0x06FAF7F8 + 20 * n, 20))


class Sensor:
    """正在进行平常取景的相机。values 是一份设置，或者一台已经开着的相机；重新套用时查模式表第 line 行。"""
    def __init__(self, values, line=0):
        self.c = c = live(values if isinstance(values, Camera) else camera(values))
        c.real = [(0x066642B8, 0x06664544), (0x066645A2, 0x0666471C), (0x06664DC2, 0x06664DF2),              # 状态机与请求队列
                  (0x0649DFA4, 0x0649E190), (0x0649E40C, 0x0649E618), (0x0649F1AC, 0x0649F1B4),                    # 查模式表
                  (0x0649F8FE, 0x0649F930), (0x0649F976, 0x0649FA32), (0x0672D660, 0x0672D6E0),             # 提交、核对
                  (0x066C19E8, 0x066C19FC), (0x06680752, 0x0668076C), (0x066807D4, 0x066807E4)]
        c.answers = {0x066C19E2: lambda a: -c.now * 54000 // 32,        # 倒着走的计数器
                     0x065A254E: 1, 0x065A2654: 1, 0x0651FBA4: 0, DO_NOTHING: 0,       # 传感器已经停下；新画面已经稳定
                     0x0649DF88: line}
        for i in (0, 1):
            c.write(VIEWS + 0x40 * i, struct.pack("<9I", 0, 0, *[DO_NOTHING | 1] * 7))
        c.w32(NAMES, VIEWS)
        c.write(MACHINE, struct.pack("<2B2xHHH2x4I", 0, 1, 0, 0, 0, 0, 0, 0, 0))
        c.w32(MACHINE + 0x1C, VIEWS + 0x40)
        a, b, fps, name = STOCK_60
        c.write(SENSOR, struct.pack("<8I", 0, b, 0, 0, a, fps, 0, name))
        self.apply()

    def apply(self):
        """传感器换用已经提交的参数。"""
        self.c.call(0x0649F8FE, self.c.r32(SENSOR + 4), SENSOR)
        self.c.call(0x0649F90E, self.c.r32(SENSOR + 4))

    @property
    def state(self): return self.c.r32(SWITCHING)

    @property
    def in_use(self):
        a, fps, _, name = struct.unpack("<4I", self.c.read(SENSOR + 0x20, 16))
        return a, self.c.r32(SENSOR + 8), fps, name

    def frame(self):
        self.apply()
        self.c.tick(16)
        self.c.call(STEP)

    def switch(self):
        """原厂看一眼请求队列，需要时开始切换。返回有没有开始。"""
        return bool(self.c.call(TAKE_REQUEST, 0))

    def until(self, done, most=2000):
        """一帧一帧往下走，返回用了几帧。"""
        for n in range(1, most):
            self.frame()
            if done():
                return n
        raise AssertionError(f"一直没有等到，停在状态 {self.state}")

    def submitted(self): return self.until(lambda: self.state == WAITING, 50)
    def finish(self): return self.until(lambda: not self.state and not self.c.r32(MACHINE + 0x18))


class Table(unittest.TestCase):
    def test_table_takes_the_stock_120_frame_parameters(self):
        c = camera(ON)
        self.assertEqual(row(c, 0)[2:], row(c, 1)[2:], "和原厂自己的 120 帧模式一样")
        self.assertEqual(row(c, 0)[:2], (0, 0))
        self.assertEqual(row(c, 12), (0x12, 0, 2, 120, 0x08AAC1D8))


class Restart(unittest.TestCase):
    def test_the_sensor_really_changes_over(self):
        s = Sensor({})
        turn(s.c, "view.hz120")
        self.assertEqual(s.in_use, STOCK_60, "正在进行的取景还是旧参数")
        self.assertTrue(s.switch(), "请求队列里的 2：同一个模式也重新套用")
        self.assertLess(s.finish(), 20)
        self.assertEqual((s.in_use, s.c.r32(REQUESTS)), (HZ_120, IN_USE))
        self.assertFalse(s.switch(), "只重新套用一次")
        s.c.key(RIGHT)
        self.assertTrue(s.switch())
        s.finish()
        self.assertEqual(s.in_use, STOCK_60)

    def test_changing_the_table_halfway_would_stall_the_stock_code(self):
        """说明下一项为什么要等：这是原厂代码自己的行为。"""
        s = Sensor({})
        turn(s.c, "view.hz120")
        s.switch()
        s.submitted()
        s.c.w16(0x06FAF804, 60)
        self.assertGreater(s.finish(), 600, "表和已经提交的参数对不上，要等满 10 秒")

    def test_nothing_is_changed_halfway(self):
        """连按两下：第一下引起的切换还没结束，第二下又改了回来。"""
        s = Sensor({})
        turn(s.c, "view.hz120")
        s.switch()
        s.submitted()
        s.c.key(RIGHT)
        self.assertEqual(row(s.c, 0)[3], 120, "表先不动")
        self.assertLess(s.finish(), 20)
        self.assertEqual(s.in_use, HZ_120)
        s.c.run(30)                                     # 不用再按键：菜单开着，绘制任务一直在轮询
        self.assertEqual(row(s.c, 0)[1:], STOCK_60)
        self.assertTrue(s.switch())
        s.finish()
        self.assertEqual((s.in_use, s.c.diag("view_restarts")), (STOCK_60, 2))

    def test_the_change_also_catches_up_after_the_menu_was_closed(self):
        c = live(camera({}))
        c.w32(SWITCHING, WAITING)
        turn(c, "view.hz120")
        c.key(BACK)
        c.live_view()
        self.assertEqual(row(c, 0)[1:], STOCK_60)
        c.w32(SWITCHING, 0)
        c.raw(up=1)
        self.assertEqual((row(c, 0)[1:], c.r32(REQUESTS)), (HZ_120, AGAIN))

    def test_a_change_that_was_undone_in_the_meantime_needs_nothing(self):
        s = Sensor({})
        s.c.w32(SWITCHING, WAITING)
        turn(s.c, "view.hz120", times=2)
        s.c.w32(SWITCHING, 0)
        s.c.run(30)
        s.c.raw(up=1)
        self.assertEqual((row(s.c, 0)[1:], s.c.r32(REQUESTS), s.c.diag("view_restarts")), (STOCK_60, IN_USE, 0))

    def test_a_table_left_half_written_is_put_right_at_the_next_start(self):
        """关机停在第 0 行的两次写之间：下次开机，取景先照这张表启动；我们的程序一运行就写完（或者撤完），再请原厂重新套用。"""
        for value, after in ((1, HZ_120), (0, STOCK_60)):
            s = Sensor({})
            c = s.c
            c.w8(SETTINGS_AT + INDEX["view.hz120"], value)
            c.write(0x06FAF800, struct.pack("<2I", *HZ_120[1:3]))
            c.restart()
            self.assertTrue(live(c, AGAIN) and s.switch())
            s.finish()
            self.assertEqual(s.in_use, (*HZ_120[:3], STOCK_60[3]))
            c.stock_frame()
            self.assertEqual((row(c, 0)[1:], c.r32(REQUESTS)), (after, AGAIN))
            s.switch()
            s.finish()
            self.assertEqual(s.in_use, after)

    def test_looking_and_changing_happen_in_one_go(self):
        """看过“没有在切换”之后就关着中断一口气改完：中间被打断的话，切换可能趁机开始。"""
        c, seen = live(camera({})), []
        masked = lambda: bool(c.uc.reg_read(UC_ARM_REG_CPSR) & 0x80)
        c.uc.hook_add(UC_HOOK_MEM_READ, lambda *_: seen.append(("看", masked())), begin=SWITCHING, end=SWITCHING + 3)
        c.on_write([(0x06FAF800 | a, 0x06FAF900 | a) for a in (0, ALIAS)], lambda *_: seen.append(("改", masked())))
        c.uc.ctl_flush_tb()
        turn(c, "view.hz120")
        changing = [k for k, (what, _) in enumerate(seen) if what == "改"]
        self.assertEqual(len(changing), 10, "5 个半字，两个地址别名")
        first, last = changing[0] - 1, changing[-1]
        self.assertEqual(seen[first:last + 1], [("看", True)] + [("改", True)] * 10)

    def test_other_settings_do_not_wait_for_the_view(self):
        c = live(camera({}))
        c.w32(SWITCHING, WAITING)
        turn(c, "video.unlimited")
        self.assertEqual(c.r16(0x068261B6), 0x2000)


class Asking(unittest.TestCase):
    """什么时候去请原厂重新套用。"""
    def test_once(self):
        c = live(camera(ON))
        c.raw(up=1)
        self.assertEqual(c.r32(REQUESTS), AGAIN)
        c.w32(REQUESTS, IN_USE)                         # 原厂套用之后自己改回来
        for _ in range(3):
            c.tick(2000)
            c.raw(up=1)
        self.assertEqual((c.r32(REQUESTS), c.diag("view_restarts")), (IN_USE, 1))

    def test_it_waits_until_nobody_else_is_using_the_sensor(self):
        c = live(camera(ON), others=(8,))
        c.raw(up=1)
        self.assertEqual(c.r32(REQUESTS), IN_USE)
        live(c)
        c.w32(SWITCHING, 3)
        c.raw(up=1)
        self.assertEqual(c.r32(REQUESTS), IN_USE)
        c.w32(SWITCHING, 0)
        live(c, first=NONE)
        c.raw(up=1)
        self.assertEqual(c.r32(REQUESTS), NONE, "没有平常的取景时什么也不写")
        live(c)
        c.raw(up=1)
        self.assertEqual(c.r32(REQUESTS), AGAIN, "条件满足了再补上")

    def test_other_changes_leave_live_view_alone(self):
        c = live(camera({"video.unlock": 1, "burst.afc": 2}))
        c.raw(up=1)
        self.assertEqual((c.r32(REQUESTS), c.diag("view_restarts")), (IN_USE, 0))


if __name__ == "__main__":
    unittest.main()
