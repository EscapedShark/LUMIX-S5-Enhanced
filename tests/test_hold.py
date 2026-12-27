"""按住 DISP 开机：这一次一项都不打开，菜单照常能用。

前一半由模型扮演按键；后一半从拨开关起，按键这一路全是真的：原厂的按键任务照传感器的读数发一包一包的按键，原厂界面收，
底座的加载器照它自己的规矩载入我们的程序。"""
import functools
import itertools
import struct
import unittest

import catalog
from catalog import stock as sym
from tests.camera import BACK, BITS, DOWN, FN, HALF_PRESS, INFO, OK, VAR, Camera, info
from tests.helpers import Cards, camera, changed, choose, effect, flags, hold_disp, let_go, settings, settings_file, texts, turn
from tests.test_lut import OPEN, OPENING, OUT, SELECT, SETTINGS, SITE, V_LOG, VIEW, frame
from tests.video import Follower
from tools import base, camera as usb, layout, lut

ON = {"video.cinema": 1, "video.unlock": 1, "view.hz120": 1}
SAYS = "这次开机一项都没打开，下次照旧"
OFF, MENU = 0, 1
DISP = BITS[INFO]
WAITING = {sym.GUI_RECV_SITE, sym.GUI_RECV_SITE + 2}    # 菜单开着时，绘制任务等消息的那一处归我们
NAMES = info()["symbols"]


def another_start(c: Camera) -> Camera:
    """照常关机再开。"""
    c.restart()
    c.stock_frame()
    return c


class Hold(unittest.TestCase):
    def test_everything_is_off_for_this_start_only(self):
        for drawing in (True, False):                       # 按着的时候没有重画，就要到松开时才定下来
            c = camera(ON)
            want, before, card = changed(c), settings(c), dict(c.card["A"])
            self.assertTrue(want)
            hold_disp(c, drawing=drawing).live_view()
            self.assertEqual(effect(c), effect(camera({})), "和一项都没有打开的相机一样")
            for _ in range(3):
                c.tick(2000), c.raw(up=1)
            self.assertEqual(changed(c), set(), "定期核对也不会补上")
            self.assertEqual((settings(c), c.card["A"], flags(c)["unsaved"]), (before, card, 0), "设置还在，卡没有动")
            self.assertEqual(changed(another_start(c)), want, "下一次开机照旧")

    def test_a_short_press_does_not_count(self):
        for ms, drawing in itertools.product((0, 200, 700, 1400), (True, False)):
            with self.subTest(ms=ms, drawing=drawing):
                c = camera(ON)
                want = changed(c)
                self.assertEqual(changed(hold_disp(c, ms, drawing)), want)
                c.tick(5000)
                c.stock_frame()
                self.assertEqual(changed(c), want)

    def test_only_the_press_that_started_it_counts(self):
        """松开了再按，或者开机以后才按，按多久都不算。"""
        c = camera(ON)
        want = changed(c)
        for start in (lambda: hold_disp(c, 300), lambda: another_start(c)):
            start()
            for _ in range(2):
                c.raw(down=DISP)
                self.assertEqual(changed(let_go(c, 3000)), want)

    def test_let_go_while_another_task_is_deciding(self):
        """松开的那一包到的时候，锁正被别的任务拿着，没能当场定下来；过了很久才又有人来，也不会当成一直按着。"""
        c = camera(ON)
        want = changed(c)
        c.restart()
        c.raw(down=DISP)
        c.tick(100)
        busy = c.diag("busy")
        c.w32(NAMES["g_lock"], c.r32(NAMES["g_clock"]) | 1)
        c.raw(up=DISP)
        self.assertEqual(c.diag("busy"), busy + 1)
        c.w32(NAMES["g_lock"], 0)
        c.tick(4000)
        c.stock_frame()
        self.assertEqual(changed(c), want)

    def test_a_redraw_comes_before_the_release_does(self):
        """松开了，那一包还没有交到界面，先来了一次重画：不抢着决定，等那一包说是什么时候松开的。一直不来，1 秒以后就不等了，也不算。"""
        c = camera(ON)
        want = changed(c)
        for ms, arrives, off in ((2000, True, True), (300, True, False), (2000, False, False)):
            before = c.diag("restarts")
            c.restart()
            c.raw(down=DISP)
            c.tick(ms)
            c.w32(VAR["keys_held"], 0)
            for _ in range(2):
                c.stock_frame()
                self.assertEqual(c.diag("restarts"), before, "还没有定")
                c.tick(100)
            if arrives:
                c.raw(up=DISP)
            else:
                c.tick(1000)
                c.stock_frame()
            self.assertEqual((changed(c), c.diag("restarts")), (set() if off else want, before + 1), (ms, arrives))

    def test_nobody_has_looked_at_the_keys_yet(self):
        """刚开机，绘制任务可能比按键任务先到：不知道按没按，等知道了再说。"""
        for down in (True, False):
            c = camera(ON)
            want = changed(c)
            c.restart(now=200)
            c.w32(VAR["key_scans"], 0)
            c.stock_frame()
            self.assertEqual(c.diag("restarts"), 0, "还没有定")
            c.tick(100)
            c.w32(VAR["key_scans"], 12)
            c.raw(down=DISP) if down else c.stock_frame()
            let_go(c)
            self.assertEqual((changed(c), c.diag("restarts")), (set() if down else want, 1))
        c.restart(now=2000)
        c.w32(VAR["key_scans"], 0)
        c.stock_frame()
        self.assertEqual(c.diag("restarts"), 2, "按键任务一直不来，也不会一直等")

    def test_until_then_everything_goes_to_the_stock(self):
        """等的时候，每一种回调都原样交还原厂。上次关机时菜单开着，也一样。"""
        for opened in (False, True):
            c = camera({**ON, "color.on": 1, "color.lut": next(item.number for item in catalog.LUTS if item.vlog)})
            c.w8(VAR["photo_style"], V_LOG)
            c.answers[FN["is_vlog"]] = lambda a: a[1] == V_LOG
            c.write(SETTINGS, frame(VIEW, V_LOG))
            c.call_site(SITE[VIEW], SETTINGS, OUT)          # 取景准备一次参数，套上了我们的 LUT
            for paused in (1, 0):
                c.call_site(OPENING, 0x12, SELECT)
                self.assertEqual(c.r8(NAMES["g_paused"]), paused, "平常按 Fn 是暂停、恢复它")
            if opened:
                c.open_menu()
                c.key(DOWN)
            hooked, before = c.hooked(), changed(c)
            c.restart()
            c.raw(down=DISP)
            for _ in range(3):
                c.tick(100)
                c.stock_frame()
                self.assertEqual(set(c.shown[c.surfaces[0]][:2000]), {0x55, 0xAA}, "屏幕上是原厂自己的画面")
                self.assertEqual((c.event(DOWN), c.event(DOWN, 2), c.touch(300, 200, 1), c.touch(300, 200, 2)), (0,) * 4)
                c.call_site(OPENING, 0x12, SELECT)
                self.assertEqual((c.calls[-1][:3], c.r8(NAMES["g_paused"])), ((OPEN, 0x12, SELECT), 0), "Fn 键打开原厂自己的列表")
                c.raw(down=HALF_PRESS), c.raw(up=HALF_PRESS)
                c.mail.append("原厂的消息")
                c.run(20)
                self.assertEqual((c.mail, c.hooked(), changed(c)), ([], hooked, before))
            self.assertEqual(c.loader("ldr_setup_menu_handler"), 1, "进“控制中心”：菜单还不能开，也不该弹出原厂的在线手册")
            self.assertEqual((c.redraws, c.diag("restarts")), (0, 0))
            let_go(c, 1500)
            c.run(100)
            self.assertEqual((c.ui()["view"], c.hooked(), changed(c)), (OFF, False, set()))
            self.assertEqual(c.open_menu().ui()["view"], MENU)

    def test_our_own_format_was_in_use(self):
        """上次关机时正用着 21:9：开机时原厂还会照它启动取景。先不让选，等取景换走了，才撤读法，中间不会黑屏。"""
        for quality in (0x9D, 0x8C):
            c = camera({"video.unlock": 1})
            c.restart()
            c.follower = Follower(c, quality)
            ours = c.follower.now
            c.raw(down=DISP)
            let_go(c)
            for _ in range(3):
                c.follower.follow(c)
                c.tick(2000), c.raw(up=1)
            self.assertNotEqual(c.follower.now, ours)
            self.assertEqual((changed(c), c.follower.now), (set(), Follower(camera({}), quality).now))

    def test_turn_the_culprit_off_and_go_on(self):
        c = hold_disp(camera(ON))
        turn(c, "video.unlock", times=2)
        self.assertEqual((settings(c)["video.unlock"], changed(c) - WAITING), (0, set()), "在菜单里改设置，也不会打开别的")
        c.key(BACK), c.live_view()
        self.assertFalse(flags(c)["unsaved"], "存回卡上了")
        want = {**ON, "video.unlock": 0}
        self.assertEqual(changed(another_start(c)), changed(camera(want)))
        self.assertEqual(settings(Camera(dict(c.card["A"])).load()), settings(camera(want)))

    def test_power_off_while_waiting(self):
        """等着的时候关机，下一次照旧：都打开，菜单进得去，点一下 DISP 也不算。下一次的第一个回调来得晚、看不出是新的一次开机，也一样：
        碰一下哪个键就定下来，都不碰的话等 1 秒。"""
        taps = lambda c, key: (c.raw(down=key), c.tick(120), c.raw(up=key))
        for ms, late, first in itertools.product((0, 700, 1400), (0, 30, 3000), (None, HALF_PRESS, DISP)):
            with self.subTest(ms=ms, late=late, first=first):
                c = camera(ON)
                want = changed(c)
                c.restart(now=620)
                c.raw(down=DISP)
                c.tick(ms)
                c.stock_frame()
                c.restart(now=c.now + late if late else 500)
                c.stock_frame()
                if first:
                    taps(c, first)
                else:
                    c.tick(1000), c.stock_frame()
                self.assertEqual((changed(c), c.diag("restarts")), (want, 1))
                taps(c, DISP)
                self.assertEqual((changed(c), c.diag("restarts")), (want, 1))
                self.assertEqual(c.open_menu().ui()["view"], MENU)

    def test_a_redraw_comes_before_the_press_does(self):
        """上一次等着时关了机，这一次看不出是新的一次开机。点一下 DISP，那一包还没有交到界面，先来了一次重画：不拿上一次按下的时刻来算。"""
        c = camera(ON)
        want = changed(c)
        c.restart(now=620)
        c.raw(down=DISP)
        c.restart(now=2600)
        c.stock_frame()                                     # 看到没有按着
        c.tick(50)
        c.w32(VAR["keys_held"], DISP)
        c.stock_frame()                                     # 按键任务已经记下按着了
        c.raw(down=DISP), c.tick(120), c.raw(up=DISP)
        self.assertEqual((changed(c), c.diag("restarts")), (want, 1))

    def test_the_report_says_so(self):
        c = camera(ON)
        self.assertNotIn("DISP", usb.report(c.read))
        text = usb.report(hold_disp(c).read)
        self.assertIn("\n这次开机按住了 DISP：下面的设置一项都没有打开，关机再开就照旧\n", text)
        self.assertIn("120Hz 取景：开", text)
        self.assertNotIn("DISP", usb.report(another_start(c).read))


class Told(unittest.TestCase):
    """菜单怎么说。"""
    def title(self, c):
        c.run(100)
        have = texts(c)
        return have[have[0] == "S5 增强"]

    def test_the_title(self):
        c = hold_disp(camera(ON)).open_menu()
        self.assertEqual(self.title(c), SAYS)
        c.key(BACK)
        self.assertEqual(self.title(another_start(c).open_menu()), "已生效")
        self.assertIn("Everything is off until restart", texts(hold_disp(camera({**ON, "ui.language": 1})).open_menu()))

    def test_what_was_not_saved_comes_first(self):
        """设置没有存好比它要紧；“回到取景后自动保存”排在它后面。"""
        c = turn(hold_disp(camera(ON)), "video.hdmi")
        self.assertEqual((self.title(c), flags(c)["unsaved"]), (SAYS, 1))
        cards = Cards(c, "AB")
        choose(c, "save")
        c.run(2300)
        self.assertEqual(self.title(c), "设置还没有保存到存储卡")
        cards.locked = ""
        c.key(OK)
        c.run(2300)
        self.assertEqual(self.title(c), SAYS)

    def test_a_change_while_recording_will_not_take_effect(self):
        """平常说“停止后生效”。这次开机停止了也不生效，不能这样说。"""
        c = hold_disp(camera(ON)).open_menu()
        c.w8(VAR["recording"], 1)
        turn(c, "video.unlimited")
        self.assertEqual((flags(c)["apply_later"], self.title(c)), (1, SAYS))
        c.w8(VAR["recording"], 0)
        c.raw(up=1)
        self.assertEqual((self.title(c), flags(c)["apply_later"], changed(c) - WAITING), (SAYS, 0, set()))

    def test_no_lut(self):
        """LUT 也没有套，设为“LUT选择”的 Fn 键也照原厂的；选的 LUT 不在卡上、和格调不配，这时都不提。"""
        card = {layout.LUT_FILE: lut.card_file([("L", lut.Lut.unpack(lut.builtin()[0]))])}
        gone, vlog = catalog.color.CARD + 1, next(item.number for item in catalog.LUTS if item.vlog)
        for number in (catalog.LUTS[0].number, catalog.color.CARD, gone, vlog):
            c = hold_disp(camera({"color.on": 1, "color.lut": number, "color.strength": 1}, files=card))
            self.assertEqual((changed(c), c.r32(NAMES["g_using"])), (set(), 0))
            turn(c, "color.lut", times=0)
            self.assertEqual(self.title(c), SAYS)
            self.assertFalse([text for text in texts(c) if "未生效" in text or "请" in text], number)
            c.key(BACK)
            self.assertEqual(bool(another_start(c).r32(NAMES["g_using"])), number != gone, "下一次照旧")


@functools.lru_cache(maxsize=1)
def adjustments() -> bytes:
    """官方固件里的一份调整值：每一路读到多少，算按下了哪个键。"""
    return base.part(14)


class Switch(Camera):
    """从拨开关起。按键任务、界面收按键的那个函数、底座的加载器都在模拟器里真的跑；界面和存储卡各在什么时候准备好，由测试定。"""
    SCAN, SEND, HANDLE = 0x06544F6A, 0x06543CFE, 0x06642D22
    DISP_CHANNEL, HALF_PRESS_PIN, PACKET = 0x1A, 0x7F08103C, 0x0C300000

    def __init__(self, files, card_ms=900, ui_ms=600):
        super().__init__(files)
        self.card_ms, self.ui_ms, self.channels, self.packets = card_ms, ui_ms, {}, []
        for at, size in ((0x20000, 0x50000), (0x7F080000, 0x3000), (0x7C30A000, 0x1000)):
            self.uc.mem_map(at, size)
        self.real = [(0x06543C00, 0x06548000), (self.HANDLE, 0x06643096), (0x0672D660, 0x0672D6E0), (0x0642C1CA, 0x0642C1D0)]
        copy = lambda a: self.write(a[0], self.read(a[1], a[2])) or a[0]
        self.answers = {0x066C259C: copy, 0x066C22B4: copy, 0x065444D0: 0, 0x0659ED98: self.convert, self.SEND: self.sent,
                        0x0681DEF4: lambda a: self.now >= self.ui_ms,                                   # 界面理不理会按键
                        0x06842AA6: lambda a: self.timers.append((self.now + a[1], a[3])),              # 过多久叫谁
                        0x0668794A: lambda a: 0 if self.now >= self.card_ms else 0xA502}                # 这张卡能不能用

    def switch_on(self, disp=False):
        """关着机按住（或者不按）DISP，拨开关。原厂的变量从初值开始，我们的内存不动。"""
        for at in range(0x062800FC, 0x0628013C, 16):
            src, dst, size, _ = struct.unpack("<4I", self.read(at, 16))
            self.write(dst, self.read(src, size))
        self.write(0x08E20F00, bytes(0x400))                # 按键任务的变量，开机时清零
        self.write(0x06300000, adjustments())
        self.write(0x7F080000, b"\xff" * 0x3000)
        self.write(0x7C30A000, b"\xff" * 0x1000)
        self.w32(0x08AA0974, 0xFFFFFFFF)
        self._power_on(1, 0)
        self.mailbox, self.timers = [], []
        self.disp(disp), self.half_press(False)
        return self

    def disp(self, down): self.channels[self.DISP_CHANNEL] = 100 if down else 512
    def half_press(self, down): self.w16(self.HALF_PRESS_PIN, 0x10 if down else 0)

    def convert(self, a):
        """模数转换：从第 a[0] 路起，连着读 a[1] 路。"""
        self.write(a[2], struct.pack(f"<{a[1]}H", *(self.channels.get(a[0] + k, 0x3FF) for k in range(a[1]))))
        return 0

    def sent(self, a):
        self.mailbox.append(self.read(a[0], 88))
        self.packets.append((self.now, *struct.unpack("<4I", self.mailbox[-1][:16])))
        return 1

    def wait(self, ms, drawing=0):
        """每 10 毫秒扫一遍按键；界面收到就处理，定了时的到时间再处理。drawing：原厂每隔这么多毫秒重画一次。"""
        for _ in range(ms // 10):
            self.tick(10)
            self.call(self.SCAN, 0)
            for at, call in [timer for timer in self.timers if timer[0] <= self.now]:
                self.timers.remove((at, call))
                self.call(call & ~1)
            while self.mailbox:
                self.write(self.PACKET, self.mailbox.pop(0))
                self.loader("ldr_raw_input_hook", 0, self.PACKET)
            if drawing and self.now % drawing == 0:
                self.stock_frame()
        return self

    def tap_shutter(self, drawing=0):
        self.half_press(True), self.wait(200, drawing)
        self.half_press(False), self.wait(50, drawing)


class FromTheSwitch(unittest.TestCase):
    """取没取过电池、先按哪个键，会发哪几包按键，程序在哪一包载入，那时 DISP 还算不算按着。"""
    @classmethod
    def setUpClass(cls):
        cls.want = changed(camera(ON))

    def fresh(self, **ready): return Switch({layout.SETTINGS_FILE: settings_file(ON)}, **ready)

    def all_off(self, c) -> bool:
        """松开 DISP 以后，这一次是不是一项都没有打开。"""
        c.disp(False)
        c.wait(100)
        c.stock_frame()
        self.assertTrue(c.loaded())
        got = changed(c) & self.want                        # 原厂的按键程序自己也往这块内存里记东西，不算
        self.assertIn(got, (set(), self.want), "只有一部分")
        return not got

    def test_what_the_key_task_sends(self):
        """DISP 从开机起一直按着：第一遍扫描就看得到，发一包“刚按下”。以后没有重复的，下一次说到它是松开。"""
        c = self.fresh().switch_on(disp=True)
        c.wait(10)
        self.assertEqual((c.packets, c.r32(VAR["keys_held"]), c.r32(VAR["key_scans"])), ([(10, DISP, DISP, 0, 0)], DISP, 1))
        c.wait(3000)
        self.assertEqual(c.packets[1:], [(20, DISP, 0, 0, 0)], "这一包说的是别的，不是按键")
        c.disp(False)
        c.wait(100)
        (at, *words), = c.packets[2:]
        self.assertEqual((words, at - 3010 <= 30), ([0, 0, 0, DISP], True))

    def test_the_battery_was_not_out(self):
        """没取电池，按住 DISP 开机，画面出来后再过两秒松开。中间半不半按快门都一样。"""
        c = self.fresh().switch_on()
        c.wait(1500)
        c.disp(True), c.wait(100)
        self.assertFalse(self.all_off(c), "平常那一次，都打开了")
        for shutter, drawing in ((False, 0), (True, 100)):
            c.switch_on(disp=True)
            c.wait(1500, drawing)
            if shutter:
                c.tap_shutter(drawing)
            c.wait(2000, drawing)
            self.assertTrue(self.all_off(c), (shutter, drawing))
            c.switch_on()
            c.wait(1000, 100)
            self.assertFalse(self.all_off(c), "下一次照旧")

    def test_the_battery_was_out_and_the_shutter_is_half_pressed(self):
        """取过电池，按住 DISP 开机，画面出来后 DISP 不放，半按一下快门，过两秒再松开。"""
        for card_ms, ui_ms, drawing in ((900, 600, 0), (900, 600, 100), (300, 600, 0), (900, 100, 0)):
            c = self.fresh(card_ms=card_ms, ui_ms=ui_ms).switch_on(disp=True)
            c.wait(1500, drawing)
            c.tap_shutter(drawing)
            self.assertTrue(c.loaded())
            c.wait(2000, drawing)
            self.assertTrue(self.all_off(c), (card_ms, ui_ms, drawing))

    def test_the_way_the_readme_says(self):
        """README 说的做法：取过电池，按住 DISP 开机，画面出来后 DISP 不放，把快门半按三下，两下之间隔一秒，再数两秒松开。
        存储卡还没准备好时，半按那一下就白按了，所以要三下。"""
        for card_ms, drawing in itertools.product((300, 900, 1600, 2000, 2500, 3300), (0, 100, 20)):
            c = self.fresh(card_ms=card_ms).switch_on(disp=True)
            c.wait(1500, drawing)
            for _ in range(3):
                c.tap_shutter(drawing)
                c.wait(750, drawing)
            c.wait(2000, drawing)
            self.assertTrue(self.all_off(c), (card_ms, drawing))
        c = self.fresh(card_ms=2500).switch_on(disp=True)
        c.wait(1500)
        c.tap_shutter()
        c.wait(3000)
        self.assertFalse(c.loaded(), "只半按一下的话，卡慢就不行")

    def test_let_go_too_soon_after_the_half_press(self):
        """取过电池，程序是半按快门时才载入的：从那时起不到 1.5 秒就松开，不算。"""
        c = self.fresh().switch_on(disp=True)
        c.wait(2000)
        c.tap_shutter()
        c.wait(1000)
        self.assertFalse(self.all_off(c))

    def test_disp_is_the_first_key_after_a_normal_start(self):
        """取过电池，照常开机，画面出来后第一个键就按 DISP，按住两秒。点一下的不算；那以前程序已经载入的，也不算：先碰过别的键，
        或者画面重画得多（见下一项）。所以这样也不可靠。"""
        for ms, other_key, drawing, counts in ((2000, False, 0, True), (2000, False, 100, True), (200, False, 0, False), (1000, False, 100, False),
                                               (2000, True, 0, False), (2000, False, 20, False)):
            c = self.fresh().switch_on()
            c.wait(1500, drawing)
            if other_key:
                c.tap_shutter()
            self.assertEqual(c.loaded(), other_key or drawing == 20)
            c.disp(True)
            c.wait(ms, drawing)
            self.assertEqual(self.all_off(c), counts, (ms, other_key, drawing))

    def test_disp_alone_after_a_battery_pull_is_not_reliable(self):
        """取过电池，从开机起一直按着 DISP，别的键都不碰。程序要等一包按键才载入，按下的那一包来得太早：界面等到自己准备好才处理它，
        那时卡已经能用，就在这里载入，算数。卡更慢的话，下一包就是松开的那一包，DISP 已经不算按着，全都照常打开。
        画面重画得多，也会载入：加载器从第 64 次起，每 32 次看一回。"""
        for card_ms, ui_ms, drawing, counts in ((300, 600, 0, True), (900, 600, 0, False), (900, 100, 100, False), (900, 600, 20, True)):
            c = self.fresh(card_ms=card_ms, ui_ms=ui_ms).switch_on(disp=True)
            c.wait(3500, drawing)
            self.assertEqual(c.loaded(), counts)
            self.assertEqual(self.all_off(c), counts, (card_ms, ui_ms, drawing))


if __name__ == "__main__":
    unittest.main()
