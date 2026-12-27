"""120Hz 取景：改完参数表，还要请原厂把平常的取景重新套用一次；从对焦的读法换回来，要替原厂请曝光那边配合。

取景的切换运行真实的原厂代码（请求队列、状态机、查模式表、提交和核对参数），传感器由模型扮演。"""
import itertools
import struct
import unittest

from unicorn import UC_HOOK_MEM_READ
from unicorn.arm_const import UC_ARM_REG_CPSR

from tests.camera import ALIAS, BACK, FN, RIGHT, VAR, Camera, info
from tests.helpers import INDEX, SETTINGS_AT, camera, turn
from tools import thumb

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


class Focusing:
    """拍照取景，偶尔要一阵对焦的读法。取景的切换、曝光那边怎样挑活干、每一步做什么，全是真的原厂代码，每帧各走一步；
    扮演的是传感器和镜头：镜头收到命令，过 reply 帧才回话。对焦的读法在模式表第 3 行，一直是 120 帧。"""
    MODES = {0: 0x10000, 5: 0x10003, 8: 0x10000017, 0xF: 0x10001, 0x11: 0x1000B, 0x12: 0x1000C}    # 哪种取景 -> 模式号，低 8 位是在表里第几行。0 和 5 的是从相机里读出来的
    MARKS, WORKING = VAR["rate_marks"], 0x08AB174C                                              # 曝光那边在不在干活：4 在

    def __init__(self, values, reply=1, in_time=True):
        self.c = c = live(values if isinstance(values, Camera) else camera(values))
        self.reply, self.in_time, self.now, self.lens, self.later = reply, in_time, 0, [], []
        c.real = [(0x06664000, 0x06665000), (0x0649D700, 0x0649FB00), (0x065A2100, 0x065A2B14), (0x06717000, 0x06719440), (0x06721500, 0x06721610),
                  (0x06680752, 0x0668076C), (0x066807D4, 0x066807E4), (0x0672D660, 0x0672D6E0), (0x066C19E8, 0x066C19FC)]
        c.answers = {0x066C19E2: lambda a: -c.now * 54000 // 32, 0x0649DF88: lambda a: self.MODES[a[0]],     # 倒着走的计数器；这种取景的模式号
                     0x066C261C: lambda a: c.write(a[0], bytes(a[1])) or a[0],                              # 清零
                     0x06505592: lambda a: not self.in_time,                                                # 这一帧来不来得及换读法，来不及就等下一帧
                     0x0664F5BA: lambda a: self.lens.append((self.now + self.reply, a[1])) or 0,            # 给镜头的命令：做完了叫谁
                     0x0671909C: lambda a: self.later.append(a[0]) or 0}                                    # 等一会儿再做
        for kind, mode in self.MODES.items():
            c.write(VIEWS + 0x40 * kind, struct.pack("<9I", mode, kind, 0x0649F1B5, *[0x0649F327] * 6))     # 0x0649F1B5 总是让换，0x0649F327 什么也不做
            c.w32(NAMES + 4 * kind, VIEWS + 0x40 * kind)
        c.write(MACHINE, struct.pack("<2B2xHHH2x6I", 0, 1, 0, 0, 0, 0, 0, 0, 0, VIEWS, VIEWS))
        c.write(self.MARKS, bytes([1, 0, 0, 0, 0, 1]) + bytes(26))
        c.w32(VAR["rate_stage"], 0), c.w32(self.WORKING, 4)
        c.w32(VAR["sensor_rate"], 0x0A if row(c, 0)[3] == 120 else 8)
        c.call(0x0649F9F2, self.MODES[0])
        self.apply()

    apply = Sensor.apply

    def frame(self):
        c = self.c
        self.now += 1
        c.tick(16)
        done, self.later = self.later, []
        done += [call for at, call in self.lens if at <= self.now]
        self.lens = [job for job in self.lens if job[0] > self.now]
        for call in done:
            c.call(call & ~1)
        c.call(0x065A2978), c.call(0x0671881A)                              # 曝光那边
        c.call(TAKE_REQUEST, c.call(0x0666471C)), c.call(STEP)              # 该用哪种取景；切换往前走一步
        self.apply()

    def focus(self, on):
        """对焦那边要，或者不要了。要的时候当场就开始换，同一帧里曝光也再走一步。"""
        if not on:
            self.c.call(0x06664774, 5, 0)
        elif self.c.call(0x066648FE, 5, 1):
            self.c.call(0x0671881A)

    def leave_live_view(self):
        """按了回放等：不管切换到哪里，取景都当作已经回到平常的。过一会儿再回来，平常的取景重新套用一次。"""
        self.c.call(0x0672152E)
        self.apply()
        self.c.tick(3000)
        self.c.w32(REQUESTS, AGAIN)

    def settled(self) -> bool:
        c = self.c
        return not (c.r32(SWITCHING) or c.r32(MACHINE + 0x18) or c.r32(VAR["rate_stage"]) or c.r32(VAR["rate_request"]) or self.lens or self.later)

    def back(self, most=1000):
        """回到平常的取景、曝光那边也收了尾，用了几帧。"""
        for n in range(1, most):
            self.frame()
            if self.settled() and self.c.r32(MACHINE + 0x1C) == VIEWS:
                return n
        raise AssertionError("一直没有回来")

    def left(self) -> tuple:
        """留下了什么：（对焦的标记，对焦读法进行到哪一步，传感器用的是哪种读法）。都是 0 才对。"""
        return self.c.r8(self.MARKS + 3), self.c.r32(self.MARKS + 0x18), self.c.r32(SENSOR + 0x20)


def unhooked(values):
    """只改表、没有接上调用的相机。"""
    c = camera(values)
    c.w32(0x06664348, thumb.encode_branch(0x06664348, FN["view_rate_ready"], True))
    return c


class LeavingTheFocusReadout(unittest.TestCase):
    """对完焦，从 120 帧的对焦读法换回平常的取景。平常的也是 120 帧时，走过的每一步都要和原厂 60 帧的表一样。"""
    REPLIES, HOLDS = (1, 2, 5), (0, 1, 3, 6, 9, 20)

    def after_focusing(self, values, reply, in_time, hold):
        s = Focusing(values, reply, in_time)
        s.focus(True)
        for _ in range(hold):
            s.frame()
        s.in_time = True
        s.focus(False)
        return s.back(), s.left()

    def test_it_takes_the_same_steps_as_the_stock_table(self):
        for case in itertools.product(self.REPLIES, (True, False), self.HOLDS):
            stock_way = self.after_focusing({}, *case)
            self.assertEqual(stock_way[1], (0, 0, 0))
            self.assertEqual(self.after_focusing(ON, *case), stock_way, case)

    def test_without_the_hook_nobody_asks(self):
        """说明为什么要接这一处：这是原厂代码自己的行为。"""
        for reply in self.REPLIES:
            frames, left = self.after_focusing(unhooked(ON), reply, True, 20)
            self.assertLess(frames, self.after_focusing({}, reply, True, 20)[0], "没有等曝光那边")
            self.assertEqual(left, (1, 0, 0), "对焦的标记留着")

    def test_turned_off_halfway(self):
        """关掉时先换回表，后撤调用：中间那一刻，和原厂一样。"""
        c = camera({})
        c.w32(0x06664348, camera(ON).r32(0x06664348))
        self.assertEqual(self.after_focusing(c, 1, True, 20), self.after_focusing({}, 1, True, 20))

    def test_turned_on_halfway(self):
        """打开时先改表，后接调用。正好这时候从对焦换回来的话，标记留着；接上以后，取景重新套用的那一次一起收拾掉。"""
        s = Focusing(unhooked(ON))
        s.focus(True)
        for _ in range(20):
            s.frame()
        s.focus(False)
        s.back()
        self.assertEqual(s.left(), (1, 0, 0))
        s.c.w32(0x06664348, camera(ON).r32(0x06664348))
        s.c.uc.ctl_flush_tb()                           # 这一处刚才执行过，照旧内容翻译好的要丢掉
        s.c.w32(REQUESTS, AGAIN)
        self.assertLess(s.back(), 20)
        self.assertEqual(s.left(), (0, 0, 0))

    def test_live_view_left_and_entered_again_halfway(self):
        """对焦读法进行到哪一步都一样：回来以后，用的是平常的读法，什么也没有留下。"""
        for reply, in_time, hold in itertools.product(self.REPLIES, (True, False), range(8)):
            s = Focusing(ON, reply, in_time)
            s.focus(True)
            for _ in range(hold):
                s.frame()
            s.leave_live_view()
            s.in_time = True
            self.assertLess(s.back(), 100)
            self.assertEqual(s.left(), (0, 0, 0), (reply, in_time, hold))

    def test_power_off_while_a_request_is_owed(self):
        """还欠着一次的时候关机：下次开机，取景刚启动时总是原厂自己请，不会跟着再请一次。"""
        def started(c):
            """开机后，平常的取景第一次启动用几帧。曝光那边还不知道传感器是哪种帧率。"""
            s = Focusing(c)
            c.w32(VAR["sensor_rate"], 0x11)
            c.w32(REQUESTS, AGAIN)
            return s.back(), s.left()
        c, owed = camera(ON), info()["symbols"]["g_owed"]
        s = Focusing(c, reply=5, in_time=False)
        s.focus(True)
        for _ in range(6):
            s.frame()
        s.focus(False)
        while not c.r8(owed):
            s.frame()
        c.restart()
        self.assertEqual(started(c), started(camera(ON)))

    def test_it_never_waits_longer_than_the_stock(self):
        """曝光那边停着，谁请它都没有用：原厂切换满 10 秒就往下走，我们也一样。"""
        waited = []
        for values in ({}, ON):
            s = Focusing(values)
            s.focus(True)
            for _ in range(20):
                s.frame()
            s.c.w32(s.WORKING, 0)
            s.focus(False)
            n = 0
            while s.c.r32(MACHINE + 0x1C) != VIEWS or s.c.r32(SWITCHING):
                s.frame()
                n += 1
            waited.append(n)
            s.c.w32(s.WORKING, 4)
            s.back()
            self.assertEqual(s.left(), (0, 0, 0))
        self.assertEqual(waited[0], waited[1])
        self.assertIn(waited[0] * 16, range(10_000, 10_100))

    def test_only_the_views_we_changed(self):
        """录像、录像待机、原厂自己的 120 帧取景，标记还在也不插手。"""
        def asked(kind):
            s = Focusing(ON)
            s.c.w32(MACHINE + 0x18, VIEWS + 0x40 * kind), s.c.w32(MACHINE + 0x1C, VIEWS + 0x40 * 5)
            s.c.answers[FN["view_rate_ready"]] = 1      # 原厂说帧率已经对了
            s.c.w8(s.MARKS + 2, 1), s.c.w8(s.MARKS + 3, 1)
            return s.c.call_site(0x06664348), s.c.r32(VAR["rate_request"]), s.c.read(s.MARKS + 2, 2)
        for kind in (8, 0xF, 0x11):
            self.assertEqual(asked(kind), (1, 0, b"\1\1"), hex(kind))
        for kind in (0, 0x12):
            self.assertEqual(asked(kind), (0, 6, b"\0\0"), hex(kind))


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
