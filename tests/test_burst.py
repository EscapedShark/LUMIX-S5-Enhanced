"""连拍提速。等待、对焦停顿和快门提交都运行真实的原厂代码（0x067360B4 用到的那几个函数），
只有取景检查、对焦通知这类外围调用由模型给出结果。"""
import itertools
import struct
import unittest

from unicorn import UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_CPSR

from tests.camera import VAR, info
from tests.helpers import INDEX, SETTINGS_AT, camera

START = 0x067360B6                                              # 原厂开始拍一张：里面依次经过 burst_arm 和 burst_wait
WAIT, HOLD = 0x064A847C, 0x067360E8                             # 另外两个调用点
STOCK_WAIT, EACH_FRAME = 0x064A7FFA, 0x0671FA2E
VIEW_CHECK, FLAGS, RESUME = 0x06664A16, 0x0672121A, 0x0648BB1E
CHOSEN, IN_USE, FRAMES = VAR["shutter_next"], VAR["shutter_now"], 0x08AA034C
SHOTS = 0x08AAC3DC                                              # 原厂数的：这一次连拍拍了几张
SHOT, DIAL, AF_HOLD = VAR["shot"], VAR["drive_dial"], VAR["af_hold"]
LOW, MEDIUM, HIGH = 1, 2, 3
BURST, BRACKET, AE_SERIES = 0x200, 0x600, 0x500
REFOCUS = 8


def shooting(values, mode=BURST, speed=HIGH, dial=1, refocus=False, view_check=0):
    c = camera(values)
    c.real = [(0x064A7FFA, 0x064A8900), (0x0671F970, 0x0671FA60), (0x06680752, 0x0668076C), (0x066807D4, 0x066807E4), (0x066DFE04, 0x066DFE30)]
    c.answers = {VIEW_CHECK: view_check, FLAGS: REFOCUS if refocus else 0}
    c.write(SHOT, struct.pack("<4I", mode, speed, 0, 0))
    c.w8(DIAL, dial)
    c.w16(AF_HOLD, 0)
    c.w32(SHOTS, 0)
    return c


def shoot(c, chosen=0):
    """原厂开始拍一张：定下快门方式，并算出等待。返回 (这一张的快门, 最终等几帧)。"""
    c.w16(CHOSEN, chosen)
    c.call_site(START)
    return c.r16(IN_USE), c.r32(FRAMES)


class Wait(unittest.TestCase):
    """两张之间等几帧。"""
    def both(self, c, electronic, view=0, extra=0):
        """(原厂的结果, 经过调用点得到的结果)"""
        return c.call(STOCK_WAIT, SHOT, electronic, view, extra), c.call_site(WAIT, SHOT, electronic, view, extra)

    def test_electronic_shutter(self):
        for value, want in ((1, 1), (2, 0)):
            c = shooting({"burst.electronic": value})
            self.assertEqual(self.both(c, electronic=1), (4, want))
            self.assertEqual(self.both(c, electronic=0), (1, 1), "机械快门不变")

    def test_focus_between_shots_has_its_own_setting(self):
        for value, want in ((1, (1, 2)), (2, (0, 1))):
            c = shooting({"burst.afc": value}, refocus=True, view_check=1)
            for electronic, frames in ((1, want[0]), (0, want[1])):
                self.assertEqual(self.both(c, electronic, view=1), (9, frames))
                self.assertEqual(self.both(c, electronic, view=1, extra=1), (17, frames))
        c = shooting({"burst.electronic": 2}, refocus=True)
        self.assertEqual(self.both(c, electronic=1), (4, 4), "AF-C 由它自己的那一项决定")
        c = shooting({"burst.afc": 2})
        self.assertEqual(self.both(c, electronic=1), (4, 4), "不重新对焦时，AF-C 那一项不起作用")

    def test_only_the_fast_speed_of_a_plain_burst_is_touched(self):
        """旧版不分档位：选了低速也被提成高速。"""
        everything = {"burst.dial2": 1, "burst.electronic": 2, "burst.afc": 2}
        for mode, speed, refocus, check in itertools.product((BURST, AE_SERIES, BRACKET), (LOW, MEDIUM, HIGH), (False, True), (0, 1)):
            if (mode, speed) == (BURST, HIGH):
                continue
            c = shooting(everything, mode, speed, dial=0x0B, refocus=refocus, view_check=check)
            for electronic, view, extra in itertools.product((0, 1), repeat=3):
                stock, ours = self.both(c, electronic, view, extra)
                self.assertEqual(ours, stock, (hex(mode), speed, refocus, check, electronic, view, extra))

    def test_never_longer_than_the_stock_wait(self):
        for es, afc, dial2, refocus, check in itertools.product((0, 1, 2), (0, 1, 2), (0, 1), (False, True), (0, 1)):
            values = {"burst.dial2": dial2, "burst.electronic": es, "burst.afc": afc}
            if not any(values.values()):
                continue
            c = shooting(values, refocus=refocus, view_check=check)
            for electronic, view, extra in itertools.product((0, 1), repeat=3):
                if es or afc or dial2:
                    stock, ours = self.both(c, electronic, view, extra)
                    self.assertLessEqual(ours, stock)

    def test_it_does_not_wear_out(self):
        """旧版自己累计张数，不管拍了几次，到 1000 张就不再提速。"""
        c = shooting({"burst.electronic": 2})
        for n in range(1200):
            c.w32(SHOTS, n % 100)
            self.assertEqual(shoot(c, chosen=1), (1, 0))

    def test_the_stock_limit_of_one_burst_still_applies(self):
        """原厂在一次连拍的第 999 张把等待换成 117 帧。这一步在我们的钩子之后，照样有效。"""
        for shots, stock, ours in ((998, 4, 0), (999, 117, 117), (1500, 117, 117)):
            for values, frames in (({}, stock), ({"burst.electronic": 2}, ours), ({"burst.dial2": 1}, ours)):
                c = shooting(values, dial=0x0B)
                c.w32(SHOTS, shots)
                self.assertEqual(shoot(c, chosen=1), (1, frames), (shots, values))


class Dial2(unittest.TestCase):
    def test_uses_the_electronic_shutter_without_waiting(self):
        c = shooting({"burst.dial2": 1}, dial=0x0B)
        self.assertEqual(shoot(c), (1, 0))
        self.assertEqual(c.r16(CHOSEN), 0, "用户选的快门方式不变")

    def test_the_choice_is_never_touched_even_for_a_moment(self):
        """别的核心随时可能来读用户选的快门方式。"""
        c = shooting({"burst.dial2": 1}, dial=0x0B)
        c.w16(CHOSEN, 0)
        written = []
        c.on_write([(CHOSEN, CHOSEN + 2)], lambda *a: written.append(a))
        c.call_site(START)
        self.assertEqual((c.r16(IN_USE), written), (1, []))


class Pending(unittest.TestCase):
    def test_settings_changed_while_recording_count_only_afterwards(self):
        """录像中改的设置要等录完才生效。停录后、对账之前就按下快门：整张照片都按原来的设置拍。"""
        old = {"burst.electronic": 1, "burst.afc": 1}
        for key, value in (("burst.dial2", 1), ("burst.electronic", 2), ("burst.afc", 2)):
            for refocus, chosen in itertools.product((False, True), (0, 1)):
                got = []
                for pending in (False, True):
                    c = shooting(old, dial=0x0B, refocus=refocus)
                    if pending:
                        c.w8(SETTINGS_AT + INDEX[key], value)
                    seen = shoot(c, chosen)
                    c.call_site(HOLD, 1, REFOCUS if refocus else 0)
                    got.append((*seen, c.r16(AF_HOLD)))
                self.assertEqual(*got, (key, refocus, chosen))

    def test_everything_else_stays_as_chosen(self):
        for why, args in (("拨盘 I", {"dial": 1}), ("单拍", {"dial": 0}), ("中速", {"dial": 0x0B, "speed": MEDIUM}), ("低速", {"dial": 0x0B, "speed": LOW}),
                          ("包围", {"dial": 0x0B, "mode": BRACKET}), ("别的方式", {"dial": 0x0B, "mode": AE_SERIES})):
            for chosen in (0, 1):
                with self.subTest(why, chosen=chosen):
                    stock = shooting({}, **args)
                    ours = shooting({"burst.dial2": 1}, **args)
                    self.assertEqual(shoot(ours, chosen), shoot(stock, chosen))
                    self.assertEqual(ours.r16(CHOSEN), chosen)

    def test_interrupts_stay_off_inside_the_stock_critical_section(self):
        """等待函数是在原厂关着中断时调用的，钩子不能把中断打开。"""
        c = shooting({"burst.dial2": 1, "burst.afc": 2}, dial=0x0B, refocus=True)
        seen = []
        c.answers[VIEW_CHECK] = lambda a: 0
        c.answers[FLAGS] = lambda a: seen.append(c.uc.reg_read(UC_ARM_REG_CPSR) & 0x80) or REFOCUS
        shoot(c)
        self.assertEqual(seen, [0x80])


class Focus(unittest.TestCase):
    """每张之后对焦停几帧。"""
    def frames_until_focus_resumes(self, c, shots=1, flags=REFOCUS):
        c.calls.clear()
        c.call_site(HOLD, shots, flags)
        for n in range(1, 40):
            c.call(EACH_FRAME)
            if any(at == RESUME and a[0] == 0 for at, *a in c.calls):
                return n
        return None

    def test_shorter_but_always_released(self):
        """旧版把计数写成 0，原厂从此不再恢复对焦。"""
        for values, frames in (({}, 3), ({"burst.electronic": 2}, 3), ({"burst.afc": 1}, 2), ({"burst.afc": 2}, 1), ({"burst.dial2": 1}, 3)):
            with self.subTest(values):
                self.assertEqual(self.frames_until_focus_resumes(shooting(values, refocus=True)), frames)
        c = shooting({"burst.dial2": 1}, dial=0x0B, refocus=True)
        shoot(c)
        self.assertEqual(self.frames_until_focus_resumes(c), 1)

    def test_a_frame_on_another_core_cannot_upset_the_count(self):
        """每帧减数的是另一个任务，可能在别的核心上和我们同时进行。让它的读和写落在我们任意两条指令之间：
        它恢复了对焦，计数就停在 0，下一张照常；否则从这一帧算起，不会停得比原厂久。
        forced：它不减数、直接恢复的那条路（0x0671FA38）。"""
        c = shooting({"burst.afc": 2}, refocus=True)
        ours = sorted(at & ~1 for at in info()["symbols"].values())
        start = info()["symbols"]["burst_hold"] & ~1
        step, plan, got = [0], [0, 0, False], {}

        def between(*_):
            if not c.r16(AF_HOLD) and not step[0]:
                return                                  # 原厂还没有写计数
            if step[0] == plan[0]:
                got["read"] = 1 if plan[2] else c.r16(AF_HOLD)
            if step[0] == plan[1]:
                c.w16(AF_HOLD, max(got["read"] - 1, 0))
                got["resumed"] = got["read"] <= 1
            step[0] += 1
        c.uc.hook_add(UC_HOOK_CODE, between, begin=start, end=next(at for at in ours if at > start) - 1)
        c.uc.ctl_flush_tb()
        c.call_site(HOLD, 1, REFOCUS)
        length = step[0]
        self.assertGreater(length, 5)
        for forced in (False, True):
            for first in range(length):
                for second in range(first, length):
                    step[0], plan[:] = 0, (first, second, forced)
                    c.w16(AF_HOLD, 0)
                    got.clear()
                    c.call_site(HOLD, 1, REFOCUS)
                    if got["resumed"]:
                        self.assertEqual(c.r16(AF_HOLD), 0, (forced, first, second))
                    else:
                        self.assertIn(c.r16(AF_HOLD), (1, 2), (forced, first, second))      # 加上正在进行的这一帧，至多 3 帧

    def test_a_zero_count_would_never_be_released(self):
        """说明上面为什么最少留 1：这是原厂代码自己的行为。"""
        c = shooting({}, refocus=True)
        c.call_site(HOLD, 1, REFOCUS)
        self.assertEqual(c.r16(AF_HOLD), 3)
        c.w16(AF_HOLD, 0)
        c.calls.clear()
        for _ in range(50):
            c.call(EACH_FRAME)
        self.assertFalse([1 for at, *a in c.calls if at == RESUME and a[0] == 0])

    def test_other_speeds_and_the_first_shot_keep_the_stock_pause(self):
        for args in ({"speed": MEDIUM}, {"speed": LOW}, {"mode": BRACKET}):
            self.assertEqual(self.frames_until_focus_resumes(shooting({"burst.afc": 2}, refocus=True, **args)), 3)
        c = shooting({"burst.afc": 2}, refocus=True)
        self.assertEqual(self.frames_until_focus_resumes(c, shots=0, flags=REFOCUS | 2), 3)

    def test_nothing_is_paused_when_the_stock_does_not_ask(self):
        c = shooting({"burst.afc": 2})
        c.call_site(HOLD, 1, 0)
        self.assertEqual(c.r16(AF_HOLD), 0)


class Log(unittest.TestCase):
    def test_shots_are_recorded_for_the_usb_report(self):
        from tools import camera as usb
        c = shooting({"burst.electronic": 1})
        for _ in range(20):
            c.tick(150)
            shoot(c, chosen=1)
        text = usb.report(c.read)
        self.assertIn("经过连拍钩子的拍摄次数：20", text)
        self.assertIn("拍摄 0", text)
        self.assertEqual(text.count("方式 0x200，H 档，电子快门，等 4 → 1 帧"), 16)
        self.assertEqual(text.count("间隔 150 毫秒"), 15)
        c.w32(SHOTS, 999)
        shoot(c, chosen=1)
        self.assertIn("等 4 → 117 帧", usb.report(c.read), "写的是原厂最后采用的值")

    def test_no_interval_across_a_restart(self):
        """关机再开，时钟从 0 走起。"""
        from tools import camera as usb
        c = shooting({"burst.electronic": 1})
        for wait in (100, 150):
            c.tick(wait)
            shoot(c)
        for restarts, later in ((1, 1000), (1, 200_000), (4, 400_000)):     # 重启后时钟可能比上次小，也可能已经走过了它
            for _ in range(restarts):
                c.restart()
                c.raw(up=1)
                c.tick(5000)
                c.raw(up=1)
            c.tick(later)
            shoot(c)
        text = usb.report(c.read)
        self.assertEqual((text.count("方式 0x200"), text.count("间隔")), (5, 1))


if __name__ == "__main__":
    unittest.main()
