"""电源开关：我们的内存还在，原厂系统从头开始。"""
import unittest

from tests.camera import BACK, DOWN, HALF_PRESS, RIGHT, Camera
from tests.helpers import camera, changed, flags, settings

OFF, MENU = 0, 1


class Restart(unittest.TestCase):
    def test_settings_and_patches_stay(self):
        c = camera({"video.cinema": 1, "video.unlock": 1})
        want, writes = changed(c), c.diag("patch_writes")
        for n in range(1, 4):
            c.restart()
            c.live_view()
            c.tick(1000)
            c.stock_frame()
            self.assertEqual(c.diag("restarts"), n)
        self.assertEqual((settings(c)["video.cinema"], changed(c), c.diag("patch_writes")), (1, want, writes))

    def test_power_off_with_the_menu_open(self):
        c = camera().open_menu()
        c.key(DOWN)
        self.assertTrue(c.hooked())
        c.restart()
        self.assertEqual(c.event(DOWN), 0, "按键归原厂")
        self.assertEqual(c.ui()["view"], OFF)
        c.run(100)
        self.assertFalse(c.hooked(), "绘制任务第一次经过时就归还")
        c.open_menu()
        c.key(DOWN)
        self.assertEqual((c.ui()["view"], c.ui()["cursor"]), (MENU, 1))
        self.assertEqual(c.bad_handles, 0, "上一次开机的图已经不存在，不能再用")

    def test_stock_tables_loaded_again_at_boot_are_patched_again(self):
        c = camera({"video.unlock": 1})
        at = 0x067E6DD0 + 4 * 0x9D
        c.restart()
        c.w16(at, 0x03FA)
        lists = (0x06462C34, 0x06462C40, 0x066931B8, 0x066931D4)
        ours = [c.r32(p) for p in lists]
        for p, word in zip(lists, (0x06F15E30, 0x06F15E9A, 0x08A68B6C, 0x08A68C84)):
            c.w32(p, word)
        c.calls.clear()
        c.stock_frame()
        self.assertEqual(c.r16(at), 0x03FC)
        self.assertEqual([c.r32(p) for p in lists], ours)
        self.assertNotIn(0x0668CFAA, [a for a, *_ in c.calls], "菜单只能由界面任务重建")
        c.live_view()
        self.assertIn(0x0668CFAA, [a for a, *_ in c.calls], "原厂开机时按旧指针建的画质菜单要重建")
        c.calls.clear()
        c.live_view()
        self.assertNotIn(0x0668CFAA, [a for a, *_ in c.calls])

    def test_unsaved_changes_are_saved_after_the_restart(self):
        c = camera().open_menu()
        c.key(DOWN)
        c.key(RIGHT)
        c.restart()
        c.live_view()
        self.assertFalse(flags(c)["unsaved"])
        self.assertEqual(settings(Camera(dict(c.card["A"])).load())["video.unlimited"], 1)

    def test_the_first_call_of_a_boot_can_be_any_of_them(self):
        firsts = (lambda c: c.stock_frame(), lambda c: c.raw(down=1), lambda c: c.event(DOWN), lambda c: c.touch(100, 100, 1),
                  lambda c: c.run(50), lambda c: c.shutter(HALF_PRESS), lambda c: c.open_menu())
        for i, first in enumerate(firsts):
            with self.subTest(i):
                c = camera().open_menu()
                c.key(DOWN)
                c.restart()
                first(c)
                self.assertEqual(c.diag("restarts"), 1)
                c.run(100)
                c.open_menu()
                c.key(DOWN)
                self.assertEqual((c.ui()["view"], c.ui()["cursor"]), (MENU, 1))

    def test_many_restarts(self):
        """开机编号只有 8 位，会循环。"""
        c = camera().open_menu()
        for n in range(520):
            c.restart()
            c.stock_frame()
            c.tick(1000)
            c.stock_frame()
        self.assertEqual(c.diag("restarts"), 520)
        c.open_menu()
        c.key(DOWN)
        self.assertEqual(c.ui()["cursor"], 1)

    def test_restart_that_looks_like_more_of_the_same_boot(self):
        """唯一认不出的情形：这次开机的第一个回调，比上次关机的时刻还晚。菜单若开着就继续开着，
        图形句柄失效后自动改用别的画法，按返回键照常关闭。"""
        c = camera().open_menu()
        c.key(DOWN)
        want = c.screen()
        c.restart(now=c.now + 500)
        c.stock_frame()
        self.assertEqual((c.diag("restarts"), c.ui()["view"]), (0, MENU))
        self.assertTrue(c.screen() == want)
        c.key(RIGHT)
        self.assertEqual(settings(c)["video.unlimited"], 1)
        c.key(BACK)
        self.assertEqual((c.ui()["view"], c.hooked()), (OFF, False))

    def test_the_clock_wrapping_round_is_no_restart(self):
        c = camera()
        for now in (0x7FFFFFFF, 0xFFFFFE00, 0x100, 0x2000):
            c.now = now
            c.tick(0)
            c.stock_frame()
        self.assertEqual(c.diag("restarts"), 0)


if __name__ == "__main__":
    unittest.main()
