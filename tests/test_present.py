"""自行呈现，以及图形驱动不配合的时候。"""
import struct
import unittest

from catalog import stock as sym
from tests.camera import BACK, DOWN, INFO, NEXT, RIGHT, SCRATCH, UP, VAR
from tests.helpers import camera
from tools import layout, thumb

OFF, MENU = 0, 1


def ours(c, since=0):
    return sum(who == "ours" for _, who in c.frames[since:])


class Presenting(unittest.TestCase):
    def setUp(self):
        self.c = camera().open_menu()

    def fast(self, **kw):
        """眼睛贴着每秒 120 帧的取景器。"""
        return camera(prepare=lambda c: c.switch(2, 120), **kw).open_menu()

    def test_an_input_is_shown_without_a_stock_redraw(self):
        for c in (self.c, self.fast()):
            asks, n = c.redraws, len(c.frames)
            for k in (DOWN, RIGHT, INFO, INFO, NEXT, UP):
                before = c.screen()
                c.key(k)
                self.assertFalse(c.screen() == before)
            self.assertEqual(c.redraws, asks)
            self.assertEqual([w for _, w in c.frames[n:]], ["ours"] * 6, "一次输入一帧，不多画")
            self.assertLessEqual(max(c.diag("latency")), 20)

    def test_nothing_is_drawn_while_nothing_changes(self):
        n = len(self.c.frames)
        self.c.run(5000)
        self.assertEqual(len(self.c.frames), n)

    def test_stock_messages_always_come_first(self):
        c = self.c
        c.event(DOWN)
        c.mail.append("other")
        c.deadline = c.now + 1000
        target, _ = thumb.decode_branch(sym.GUI_RECV_SITE, c.r32(sym.GUI_RECV_SITE))
        n = len(c.frames)
        c.call(target, 0x101, SCRATCH + 0x9000, 0xFFFFFFFF)
        self.assertEqual((c.got, len(c.frames)), ("other", n))

    def test_closing_gives_the_screen_and_the_code_back(self):
        c = self.c
        self.assertTrue(c.hooked())
        c.key(BACK)
        self.assertFalse(c.hooked())
        self.assertEqual(c.frames[-1][1], "stock")
        self.assertEqual(set(c.shown[c.surfaces[0]][:200]), {0x55, 0xAA}, "屏幕上是原厂画面")
        self.assertEqual(c.images, {}, "图形内存已归还")
        self.assertEqual((c.diag("hooks"), c.diag("unhooks")), (1, 1))

    def test_lost_redraw_requests_do_not_go_on_for_ever(self):
        c = self.c
        c.lose_redraws = True
        n = c.redraws
        c.key(BACK)
        c.run(5000)
        self.assertLessEqual(c.redraws - n, 5)
        self.assertFalse(c.hooked())

    def test_old_picture_does_not_stay_for_ever(self):
        """翻转卡死，请求又全部丢失：麻烦一过去，不用按键也要跟上。"""
        c = self.c
        c.pending = c.lose_redraws = True
        n = c.redraws
        c.key(DOWN)
        c.run(6000)
        self.assertLessEqual(c.redraws - n, 11)
        c.pending = c.lose_redraws = False
        c.run(1200)
        there = camera().open_menu()
        there.key(DOWN)
        self.assertTrue(c.screen() == there.screen())

    def test_first_request_lost_is_asked_again_when_the_key_is_released(self):
        """菜单打开了却没显示，按键又被它吃掉：这是最糟的情形，不能等到下一次按键才恢复。"""
        c = camera()
        c.stock_screen(0x2001)
        c.lose_redraws = True
        for held in (20, 120, 900):
            with self.subTest(held=held):
                c.lose_redraws = True
                self.assertEqual(c.loader("ldr_setup_menu_handler"), 1)
                c.run(held)
                self.assertFalse(c.hooked())
                c.lose_redraws = False
                c.raw(up=0x10)
                c.run(60)
                self.assertTrue(c.hooked())
                self.assertNotIn(b"\x55\xaa" * 8, c.screen())
                asks = c.redraws
                c.raw(down=0x10), c.raw(up=0x10)
                self.assertEqual(c.redraws, asks, "已经显示了就不再请求")
                c.key(BACK)

    def test_a_taken_lock_is_never_waited_for(self):
        c = self.c
        c.sem_taken.add(0x32)
        n, t = len(c.frames), c.now
        c.event(DOWN)
        c.run(60)
        self.assertEqual(ours(c, n), 0)
        self.assertEqual(c.now - t, 60)
        c.sem_taken.discard(0x32)
        c.run(30)
        self.assertEqual(ours(c, n), 1)
        self.assertEqual(c.sem_taken, set(), "拿到的信号量都归还了")

    def test_a_lock_taken_for_long_is_left_to_the_stock_gui(self):
        c = self.c
        c.sem_taken.add(0x31)
        n = c.redraws
        c.event(DOWN)
        c.run(250)
        self.assertGreater(c.redraws, n)

    def test_paused_drawing_is_respected(self):
        c = self.c
        c.w8(VAR["gui_paused"], 1)
        n, r = len(c.frames), c.redraws
        c.event(DOWN)
        c.run(500)
        self.assertEqual((len(c.frames), c.redraws), (n, r))
        c.w8(VAR["gui_paused"], 0)
        c.run(50)
        self.assertEqual(ours(c, n), 1)

    def test_waits_for_the_flip_of_the_frame_before(self):
        c = self.c
        c.pending = True
        n = len(c.frames)
        c.event(DOWN)
        c.run(300)
        self.assertEqual(ours(c, n), 0)
        c.pending = False
        c.run(50)
        self.assertEqual(ours(c, n), 1)

    def test_a_flip_that_never_ends_is_handed_to_the_stock_gui(self):
        c = self.c
        c.pending = True
        r = c.redraws
        c.event(DOWN)
        c.run(2000)
        self.assertGreater(c.redraws, r)
        self.assertGreaterEqual(c.diag("stuck"), 1)

    def test_both_displays_show_the_same(self):
        """另一层是 HDMI。接着 HDMI 时原厂不用每秒 120 帧，所以只看平常的。"""
        c = camera(layers=2).open_menu()
        n = len(c.frames)
        c.key(DOWN)
        c.run(2000)
        self.assertEqual(sorted(s for s, _ in c.frames[n:]), sorted(c.surfaces), "各一帧，不会你追我赶")
        self.assertTrue(c.screen(layer=0) == c.screen(layer=1))
        c.key(BACK)
        self.assertFalse(c.hooked())

    def test_closed_under_a_frame_of_ours_keeps_the_surface_covered(self):
        """菜单在我们的帧开始之后被关掉：这一帧必须仍然画满，随后换回原厂画面。"""
        for c in (self.c, self.fast()):
            real, picture = c.on_gui_end, dict(c.shown)

            def close_first(a):
                rev, = struct.unpack("<I", c.read(layout.UI_AT, 4))
                c.write(layout.UI_AT, struct.pack("<IB", rev + 2, OFF))
                return real(a)
            c.on_gui_end = close_first
            n = len(c.frames)
            c.event(DOWN)
            c.lose_redraws = True
            c.run(40)
            self.assertEqual(ours(c, n), 1)
            self.assertTrue(c.shown == picture, "整个表面都是原来的内容")
            c.lose_redraws = False
            c.run(300)
            self.assertEqual(c.frames[-1][1], "stock")
            self.assertFalse(c.hooked())

    def test_unknown_stock_code_means_passive(self):
        def damage(c): c.w16(0x0727D034, 0xBF00)
        c = camera(prepare=damage).open_menu()
        self.assertFalse(c.hooked())
        self.assertEqual(c.redraws, 0, "不认识的代码一概不调用")
        c.key(DOWN)
        self.assertEqual(ours(c), 0)
        c.stock_frame()
        shown = c.screen()
        self.assertNotIn(b"\x55\xaa" * 8, shown)
        c.key(BACK)
        c.stock_frame()
        self.assertIn(b"\x55\xaa" * 8, c.screen())

    def test_failing_receive_goes_back_to_the_stock_code(self):
        c = self.c
        real, seen = c.on_gui_recv, []

        def fail(a):
            seen.append(a[2])
            return real(a) if a[2] == 0xFFFFFFFF else 0xFFFFFFFF
        c.on_gui_recv = fail
        c.run(100)
        self.assertEqual(seen, [0, 0xFFFFFFFF])
        self.assertFalse(c.hooked())
        self.assertEqual(c.diag("receive_errors"), 1)

    def test_a_clock_that_stands_still_does_not_make_us_spin(self):
        c = self.c
        real, calls = c.on_gui_recv, []

        def frozen(a):
            calls.append(a[2])
            if a[2] == 0xFFFFFFFF:
                return real(a)
            return -2                                   # 超时，但时间没有前进
        c.on_gui_recv = frozen
        c.run(100)
        self.assertLess(len(calls), 60)

    def test_surface_of_unknown_size_is_left_to_the_stock_gui(self):
        c = self.c
        c.on_egl_query = lambda a: 0
        n = len(c.frames)
        c.event(DOWN)
        c.run(200)
        self.assertEqual(ours(c, n), 0)
        self.assertGreater(len(c.frames), n)

    def test_repeated_failures_fall_back_to_requests(self):
        c = self.c
        real = c.on_gui_end
        c.on_gui_end = lambda a: 0                      # 标记了，但什么都没交换
        r = c.redraws
        c.lose_redraws = True
        for _ in range(4):
            c.event(DOWN)
            c.run(150)
        self.assertLessEqual(c.diag("present_failed"), 3)
        self.assertGreater(c.redraws, r)
        c.on_gui_end, c.lose_redraws = real, False

    def test_other_surfaces_say_nothing_about_the_menu(self):
        c = self.c
        other = 0x77770000
        c.size[other], c.back[other], c.shown[other] = (1024, 768), bytearray(1024 * 768 * 2), b""
        c.event(DOWN)
        n = len(c.frames)
        c.swap(other)
        c.run(40)
        self.assertEqual(ours(c, n), 1, "界面层还欠着这一帧")


class ShortOfMemory(unittest.TestCase):
    rate = 0                                            # 取景器每秒多少帧；0 是后屏

    def camera(self, prepare=lambda c: None):
        return camera(prepare=lambda c: (c.switch(2, self.rate) if self.rate else None, prepare(c)))

    def picture(self):
        """正常情况下应有的画面。"""
        c = self.camera().open_menu()
        c.key(DOWN)
        return c.shown

    def test_refused_image_is_painted_in_strips_and_tried_again_later(self):
        c = self.camera(lambda c: setattr(c, "no_image", True)).open_menu()
        c.key(DOWN)
        self.assertTrue(c.shown == self.picture())
        self.assertEqual(c.images, {})
        c.no_image = False
        for _ in range(8):
            c.key(DOWN)
        self.assertEqual(len(c.images), 1, "内存够了以后重新用整图")

    def test_image_that_cannot_be_drawn_is_given_back(self):
        c = self.camera(lambda c: setattr(c, "image_undrawn", True)).open_menu()
        c.key(DOWN)
        self.assertTrue(c.shown == self.picture())
        self.assertEqual(c.images, {})
        self.assertGreater(c.diag("image_lost"), 0)
        self.assertEqual(c.diag("vg_error"), 0x1002)

    def test_running_out_later_is_noticed(self):
        c = self.camera().open_menu()
        c.image_undrawn = True
        c.key(DOWN)
        self.assertTrue(c.shown == self.picture())

    def test_strips_wait_for_the_driver_to_free_memory(self):
        def tight(c): c.no_image, c.strip_room = True, 12
        c = self.camera(tight).open_menu()
        c.key(DOWN)
        self.assertTrue(c.shown == self.picture())
        self.assertGreater(c.diag("strip_retries"), 0)

    def crowded(self, free, *cached):
        """逛过原厂菜单、回放过照片的相机：图形内存几乎被原厂缓存的图占满。"""
        def fill(c): c.pool, c.cached = free, list(cached)
        return self.camera(fill)

    def test_stock_caches_make_room_for_the_menu(self):
        """放掉几张缓存的图，菜单就能照常用整图画，不必退到分条。"""
        c = self.crowded(20_000, *[40_000] * 100).open_menu()
        c.key(DOWN)
        self.assertTrue(c.shown == self.picture())
        self.assertEqual((len(c.images), c.diag("strip_retries"), c.diag("image_lost"), c.diag("torn")), (1, 0, 0, 0))
        self.assertEqual(c.diag("images_freed"), 100 - len(c.cached))
        self.assertGreater(len(c.cached), 30, "够用就停，不把原厂的缓存清空")
        c.key(BACK)
        c.stock_frame()
        self.assertEqual(c.images, {}, "关掉菜单就把内存还给原厂")

    def test_caches_filled_while_the_menu_is_open(self):
        """整图已经在用，原厂又把剩下的占满：继续用整图，不再去动原厂的缓存。"""
        c = self.camera(lambda c: setattr(c, "pool", 3_000_000)).open_menu()
        c.pool, c.cached = 0, [40_000] * 100
        for _ in range(3):
            c.key(DOWN)
        self.assertEqual((c.diag("images_freed"), c.diag("strip_retries"), len(c.images)), (0, 0, 1))

    def test_a_refused_upload_is_repeated(self):
        """往常驻图里上传时也会遇到内存不足（原厂 0x072A3488 就防着这个）。漏掉的一块不会再报错，画面却是旧的。"""
        there = self.camera().open_menu()
        there.key(DOWN)
        c = self.camera(lambda c: setattr(c, "pool", 3_000_000)).open_menu()
        c.upload_needs, c.pool, c.cached = 30_000, 0, [40_000] * 10
        c.key(DOWN)
        self.assertTrue(c.shown == there.shown)
        self.assertEqual((len(c.images), c.diag("image_lost"), c.diag("images_freed")), (1, 0, 4))
        c.pool, c.cached = 0, []                        # 再也腾不出来：不用这张图，改为分条
        c.key(UP), c.key(DOWN)
        self.assertEqual((c.images, c.diag("image_lost")), ({}, 1))
        self.assertTrue(c.shown == there.shown)

    def test_strips_when_the_caches_are_not_enough(self):
        c = self.crowded(20_000, *[40_000] * 10).open_menu()
        c.key(DOWN)
        self.assertTrue(c.shown == self.picture())
        self.assertEqual((c.images, c.cached, c.diag("torn")), ({}, [], 0))

    def test_nothing_is_taken_from_the_stock_gui_without_need(self):
        c = self.crowded(3_000_000, *[40_000] * 50).open_menu()
        c.key(DOWN)
        self.assertEqual((len(c.cached), c.diag("images_freed")), (50, 0))

    def test_other_errors_do_not_empty_the_caches(self):
        """只有内存不足才值得放缓存；别的错误放了也没用。"""
        c = self.crowded(3_000_000, *[40_000] * 50)
        real = c.on_vg_set_pixels
        c.on_vg_set_pixels = lambda a: c._fail(0x1001) if c.cached else real(a)
        c.open_menu()
        self.assertEqual((len(c.cached), c.diag("images_freed")), (50, 0))
        self.assertGreater(c.diag("image_lost"), 0)

    def test_menu_that_cannot_be_shown_closes_itself(self):
        def none(c): c.no_image, c.strip_room = True, 0
        c = self.camera(none).open_menu()
        self.assertEqual(c.ui()["view"], OFF)
        self.assertEqual(c.event(DOWN), 0, "按键已经归还原厂")
        self.assertEqual((c.diag("torn"), c.diag("torn_closed")), (1, 1))
        c.run(300)
        self.assertFalse(c.hooked())
        c.strip_room = None
        c.open_menu()
        self.assertEqual(c.ui()["view"], MENU)

    def test_no_drawing_context_is_not_a_refusal(self):
        c = self.camera(lambda c: setattr(c, "on_vg_get_error", lambda a: 0x1007)).open_menu()
        c.key(DOWN)
        self.assertEqual((c.ui()["view"], c.diag("image_lost"), c.diag("strip_retries")), (MENU, 0, 0))

    def test_stock_errors_are_left_alone_while_the_menu_is_closed(self):
        c = self.camera()
        c.vg_error = 0x1002
        c.stock_frame()
        self.assertEqual(c.vg_error, 0x1002)


class ShortOfMemoryAt120(ShortOfMemory):
    """取景器每秒 120 帧时只画上半：常驻图只有一半高，分条直接画也要落在上半，画法出什么岔子都一样。"""
    rate = 120


if __name__ == "__main__":
    unittest.main()
