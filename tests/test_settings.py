"""设置文件：读、写、导入旧配置、断电。"""
import unittest

import catalog
from tools import layout
from tests.camera import BACK, DOWN, NEXT, OK, RIGHT, Camera, PowerCut
from tests.helpers import NO_SETTINGS, camera, flags, old_config, row_of, settings, settings_file, turn

FILE, BACKUP, OLD = layout.SETTINGS_FILE, layout.SETTINGS_BACKUP, layout.OLD_SETTINGS_FILE


def back_to_live_view(c):
    c.key(BACK)
    c.live_view()


class File(unittest.TestCase):
    def test_a_change_survives_taking_the_battery_out(self):
        c = camera()
        turn(c, "video.hdmi")
        back_to_live_view(c)
        again = Camera(dict(c.card["A"])).load()
        self.assertEqual(settings(again), {**NO_SETTINGS, "video.hdmi": 1})
        self.assertEqual(again.diag("settings_from"), 1)
        self.assertFalse(flags(again)["unsaved"])

    def test_every_setting_and_value_is_written_and_read_back(self):
        for step in range(1, max(len(s.values) for s in catalog.SETTINGS)):
            want = {s.key: min(step, len(s.values) - 1) for s in catalog.SETTINGS}
            c = camera(want)
            self.assertEqual(settings(c), want)
            page, row = row_of("save")
            c.open_menu()
            while c.ui()["page"] != page:
                c.key(NEXT)
            for _ in range(row):
                c.key(DOWN)
            c.key(OK)
            self.assertEqual(settings(Camera({FILE: c.card["A"][FILE]}).load()), want)

    def test_file_is_readable_and_explains_itself(self):
        c = camera()
        turn(c, "video.unlimited")
        back_to_live_view(c)
        text = c.card["A"][FILE].decode("utf-8")
        self.assertIn("video.unlimited = 1    # 解除录制限时：0 关，1 开\n", text)
        self.assertTrue(text.endswith("\nend\n"))
        self.assertEqual(c.card["A"][FILE], c.card["A"][BACKUP])
        self.assertLess(len(text.encode()), 8192 * 3 // 4, "缓冲区要留有余量")

    def test_file_is_written_in_the_language_of_the_menu(self):
        c = turn(camera({"color.lut": 26}), "ui.language")
        back_to_live_view(c)
        text = c.card["A"][FILE].decode("utf-8")
        self.assertIn("video.unlimited = 0    # No recording limit: 0 Off, 1 On\n", text)
        self.assertIn("ui.language = 1    # 语言 Language: 0 中文, 1 English\n", text)
        self.assertTrue(text.startswith("# S5 Enhanced settings. One \"name = number\" per line") and text.endswith("\nend\n"))
        self.assertEqual(sum(not line.isascii() for line in text.splitlines()), 1, "只有语言那一行有汉字")
        self.assertEqual(settings(Camera({FILE: text.encode()}).load()), {**NO_SETTINGS, "color.lut": 26, "ui.language": 1})

    def test_hand_edited_text_is_tolerated(self):
        text = ("\ufeff# 注释\r\n\r\n  video.unlimited=1\r\nvideo.hdmi   =   1 # 说明\r\nvideo.hdmi2 = 1\r\nvideo.cinema = 9\r\n"
                "video.true24 = 1\r\nvideo.alli = 1\r\nvideo.full60 = 1\r\nvideo.wide48 = 2\r\n"    # 以前有、后来拿掉或并掉的
                "video.unlock = x\r\n= 1\r\nui.theme = 2\r\nvideo.nr3d_off = 1x\r\nend\r\n之后的内容不看")
        c = Camera({FILE: text.encode("utf-8")}).load()
        self.assertEqual(settings(c), {**NO_SETTINGS, "video.unlimited": 1, "video.hdmi": 1, "ui.theme": 2})
        self.assertEqual(c.diag("settings_ignored"), 9)

    def test_reload_takes_the_file_from_the_card(self):
        c = camera({"video.hdmi": 1})
        c.card["A"][FILE] = settings_file({"video.unlimited": 1})
        page, row = row_of("reload")
        c.open_menu()
        while c.ui()["page"] != page:
            c.key(NEXT)
        for _ in range(row):
            c.key(DOWN)
        c.key(OK)
        self.assertEqual(settings(c), {**NO_SETTINGS, "video.unlimited": 1})
        self.assertEqual(c.ui()["notice"], 4)
        c.card["A"][BACKUP] = settings_file({"video.cinema": 1})
        for broken in (b"video.hdmi = 1\n", None):    # 忘了 end；文件不见了
            c.card["A"][FILE] = broken
            if broken is None:
                del c.card["A"][FILE]
            c.key(OK)
            self.assertEqual(settings(c), {**NO_SETTINGS, "video.unlimited": 1}, "保持原样，也不悄悄改用备份")
            self.assertEqual(c.ui()["notice"], 5)

    def test_card_that_cannot_be_written_is_reported_and_tried_again(self):
        c = camera()
        turn(c, "video.hdmi")
        c.write_fails = True
        back_to_live_view(c)
        self.assertEqual(c.diag("save_errors"), 1)
        self.assertTrue(flags(c)["unsaved"] and flags(c)["save_failed"])
        c.write_fails = False
        c.tick(9000)
        c.raw(up=1)
        self.assertEqual(c.diag("save_errors"), 1, "写不进的卡不会让每次按键都卡一下")
        c.tick(1100)
        c.raw(up=1)
        self.assertFalse(flags(c)["unsaved"] or flags(c)["save_failed"])
        self.assertIn(b"video.hdmi = 1", c.card["A"][FILE])

    def test_second_card_is_used_when_the_first_fails(self):
        c = camera()
        del c.card["A"]
        turn(c, "video.hdmi")
        back_to_live_view(c)
        self.assertIn(b"video.hdmi = 1", c.card["B"][FILE])

    def test_program_card_comes_first_even_with_only_a_backup(self):
        c = Camera({BACKUP: settings_file({"video.unlimited": 1})})
        c.card["B"] = {FILE: settings_file({"video.hdmi": 1})}
        self.assertEqual(settings(c.load()), {**NO_SETTINGS, "video.unlimited": 1})
        c = Camera()
        c.card["B"] = {FILE: settings_file({"video.hdmi": 1})}
        self.assertEqual(settings(c.load()), {**NO_SETTINGS, "video.hdmi": 1})

    def test_nothing_is_written_while_recording_or_with_the_shutter_down(self):
        c = camera()
        turn(c, "video.hdmi")
        c.shutter()                                     # 半按：菜单让开，还按着
        self.assertEqual(c.diag("saves"), 0)
        c.w8(0x0B3939D8, 1)
        c.shutter_up()
        self.assertEqual(c.diag("saves"), 0)
        c.w8(0x0B3939D8, 0)
        c.raw(up=1)
        self.assertEqual(c.diag("saves"), 1)


class Import(unittest.TestCase):
    def test_old_configuration_is_taken_over_once(self):
        old = old_config(x08=1, x09=0xFF, x0A=0x11, x0B=1, x0C=1, x0D=1, x0E=1, x0F=1, x10=1, x12=2, x13=1, x14=0, x15=1,
                         x1B=0x32, x32=2, x41=1, x43=1, x72=3, x7A=0x11, x7B=1)
        c = Camera({OLD: old}).load()
        self.assertEqual(settings(c), {"video.unlock": 1, "video.unlimited": 1, "video.hevc_rate": 0, "video.hdmi": 1,
                                       "video.cinema": 0, "video.nr3d_off": 1, "focus.face": 0, "video.menu": 3, "burst.dial2": 1, "burst.electronic": 2,
                                       "burst.afc": 1, "burst.photo6k": 1, "view.hz120": 1, "card.fast_playback": 1, "card.format_guard": 1,
                                       "color.on": 0, "color.lut": 0, "color.strength": 0, "ui.language": 0, "ui.theme": 1})
        self.assertEqual(c.diag("settings_from"), 3)
        c.raw(up=1)
        self.assertEqual(c.card["A"][OLD], old, "旧文件不改动")
        c.card["A"][OLD] = old_config(x0A=0)
        self.assertEqual(settings(Camera(dict(c.card["A"])).load())["video.unlock"], 1, "之后只认新文件")

    def test_old_choices_that_were_not_taken_over_become_the_nearest_or_off(self):
        for fields, key, want in (({"x72": 0}, "video.menu", 0),        # 仅官方：旧版其实不筛选
                                  ({"x72": 1}, "video.menu", 0),        # 仅收藏：还没有迁移
                                  ({"x72": 2}, "video.menu", 1),        # 智能全显 -> 排序
                                  ({"x32": 1}, "view.hz120", 0),        # 挂灯时才 120Hz：没有迁移
                                  ({"x1B": 0x23}, "burst.electronic", 0), ({"x1B": 0x20}, "burst.dial2", 0), ({"x7A": 0x10}, "burst.afc", 0)):
            with self.subTest(fields):
                self.assertEqual(settings(Camera({OLD: old_config(**fields)}).load())[key], want)

    def test_damaged_old_configuration_is_ignored(self):
        good = old_config(x0A=1)
        for bad in (good[:-1] + b"\0", good[:100], bytes(128), good[:4] + b"\5" + good[5:]):
            self.assertEqual(settings(Camera({OLD: bad}).load()), NO_SETTINGS)


class Interrupted(unittest.TestCase):
    def test_power_lost_at_every_byte_of_a_save(self):
        """两份文件里至少一份是完整的：取下电池再装上，要么是改之前，要么是改之后。"""
        before = {**NO_SETTINGS, "video.unlimited": 1}
        after = {**before, "video.hdmi": 1}
        c = camera(before)
        turn(c, "video.hdmi")
        back_to_live_view(c)
        size = len(c.card["A"][FILE])
        seen = set()
        for at in [0, 1, 7, *range(50, 2 * size, 97), size - 5, size - 1, size, size + 1, 2 * size - 5, 2 * size - 4, 2 * size - 1]:
            c = camera(before)
            turn(c, "video.hdmi")
            c.key(BACK)
            c.cut_after_write = at
            with self.assertRaises(PowerCut):
                c.live_view()
            got = settings(Camera(dict(c.card["A"])).load())
            self.assertIn(got, (before, after), f"在第 {at} 个字节断电")
            seen.add(got["video.hdmi"])
        self.assertEqual(seen, {0, 1})

    def test_power_switch_in_the_middle_of_a_save_finishes_it_next_time(self):
        c = camera({"video.unlimited": 1})
        turn(c, "video.hdmi")
        c.key(BACK)
        c.cut_after_write = 100
        with self.assertRaises(PowerCut):
            c.live_view()
        c.cut_after_write = None
        c.restart()
        c.raw(up=1)
        self.assertEqual(settings(Camera(dict(c.card["A"])).load()), {**NO_SETTINGS, "video.unlimited": 1, "video.hdmi": 1})


if __name__ == "__main__":
    unittest.main()
