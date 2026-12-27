"""菜单：画面、按键、触摸。"""
import random
import re
import struct
import unittest
from unittest import mock

import catalog
from catalog.model import T
from unicorn.arm_const import UC_ARM_REG_C1_C0_2, UC_ARM_REG_FPEXC

from tests.camera import (BACK, DOWN, FINDER, FINDER_120, FN, FULL_PRESS, HALF_PRESS, INFO, LEFT, NEXT, OK, PREVIOUS, REAR, RIGHT, UP, SURFACE_H, SURFACE_W,
                          VAR, Camera, PowerCut, info)
from tests.helpers import NO_SETTINGS, PAGES, boxes, camera, choose, drawn, flags, halved, row_of, settings, texts, turn, wrong_glyphs
from tools import font, generate, layout, lut, stock, thumb
from tools.build import FW

OFF, MENU, HELP, CONFIRM = range(4)
VIDEO, DEVICE = PAGES.index("录像"), PAGES.index("本机")
ROWS = [len(p.rows) for p in catalog.PAGES]


HEAD, STEP, FOOT = 71, 83, 574                          # 后屏上：列表从哪里开始，每行多高，底部提示从哪里开始
TEXT = font.TALL                                        # 一行字多高


def row_y(i): return HEAD + STEP * i + STEP // 2        # 第 i 行的中间，左边的页名也一样高
tab_y = row_y


LABEL_X, LESS_X, VALUE_X, MORE_X = 300, 560, 738, 916
CONFIRM_AT, CANCEL_AT = (315, 560), (645, 560)          # 确认页的两个按钮
CONFIRM_MS = 500                                        # 确认页出来多久以后才能确认

CODE = (FW / "ui/menu.c").read_text(encoding="utf-8")
SAID = dict(re.findall(r'"([^"\n]+)", "([^"\n]+)"', CODE))         # 界面自己的话：中文 -> 英文
HAN = re.compile("[\u3000-\u9fff\uff00-\uffef]")


def table(name):
    """menu.c 里一张表的中文。"""
    return re.findall(r'\{ "([^"\n]+)", "', CODE.split(name)[1].split("};")[0])


def say(text, lang):
    """菜单里的这段中文，用第 lang 种语言怎么说。目录里的自己带着英文。"""
    return text if not lang or text.isascii() else text.en if isinstance(text, T) else SAID[text]


NOTICES = range(1, 11)                                  # ui.h 里的短消息
TITLES = [dict(failed=1), dict(failed=2), dict(plain=1), *(dict(notice=n) for n in NOTICES)]      # 1 写不进，2 等用户选留哪一份；按住 DISP 开的机


def title(c, notice=0, failed=0, lines=255, plain=0):
    """让标题栏改说这句话：一条短消息，或者没有短消息时，为什么没有保存、为什么一项都没打开。"""
    c.w8(layout.UI_AT + 8, notice)
    c.w8(layout.UI_AT + 9, lines)
    c.w32(layout.UI_AT + 12, c.now)
    c.w8(layout.KEEP_AT + 6, failed)
    c.w8(layout.KEEP_AT + 14 + 2 * len(catalog.SETTINGS), plain)
    c.w32(layout.UI_AT, c.ui()["rev"] + 2)                  # 改完是偶数
    c.run(100)


class Keys(unittest.TestCase):
    def setUp(self):
        self.c = camera().open_menu()

    def at(self, **want):
        got = self.c.ui()
        self.assertEqual({k: got[k] for k in want}, want)

    def test_cursor_wraps_and_the_list_follows(self):
        n = ROWS[VIDEO]
        self.c.key(UP)
        self.at(cursor=n - 1, top=n - 6)
        self.c.key(DOWN)
        self.at(cursor=0, top=0)
        for i in range(1, n):
            self.c.key(DOWN)
            self.at(cursor=i, top=max(0, i - 5))

    def test_dials_change_the_page(self):
        self.c.key(DOWN)
        self.c.key(NEXT)
        self.at(page=1, cursor=0, top=0)
        for _ in range(len(PAGES) - 1):
            self.c.key(NEXT)
        self.at(page=0)
        self.c.key(PREVIOUS)
        self.at(page=len(PAGES) - 1)

    def test_values_go_round_in_both_directions(self):
        self.c.key(PREVIOUS)
        self.c.key(DOWN)
        self.at(page=DEVICE, cursor=row_of("ui.theme")[1])
        seen = []
        for k in (RIGHT, RIGHT, RIGHT, LEFT, LEFT, OK):
            self.c.key(k)
            seen.append(settings(self.c)["ui.theme"])
        self.assertEqual(seen, [1, 2, 0, 2, 1, 2])
        self.assertTrue(flags(self.c)["unsaved"])

    def test_every_row_changes_only_its_own_setting(self):
        for s in catalog.SETTINGS:
            page, row = row_of(s.key)
            with self.subTest(s.key):
                c = camera().open_menu()
                for _ in range(page):
                    c.key(NEXT)
                for _ in range(row):
                    c.key(DOWN)
                c.key(RIGHT)
                self.assertEqual(settings(c), {**NO_SETTINGS, s.key: catalog.LUTS[0].number if s.key == "color.lut" else 1})

    def test_the_hint_says_what_set_does(self):
        """SET 在设置行上是换到下一个取值，在“保存设置”这些行上才是确认：底部要照实说。"""
        for key, says in (("video.unlimited", "拨盘 换页    上下 选择    左右或 SET 调整"), ("save", "拨盘 换页    上下 选择    SET 确认"), ("about", "拨盘 换页    上下 选择")):
            self.assertIn(says, texts(turn(self.c, key, times=0)))
        c = turn(camera(), "video.unlimited")
        c.key(OK)
        self.assertEqual(settings(c), NO_SETTINGS)

    def test_help_opens_and_closes(self):
        self.c.key(DOWN)
        for close in (INFO, OK, BACK):
            self.c.key(INFO)
            self.at(view=HELP)
            self.c.key(DOWN)
            self.at(view=HELP, cursor=1)
            self.c.key(close)
            self.at(view=MENU, cursor=1)

    def test_back_leaves_and_keys_are_stock_again(self):
        self.assertEqual(self.c.key(BACK), 1)
        self.at(view=OFF)
        self.assertEqual(self.c.key(DOWN), 0)

    def test_shutter_closes_at_once_and_is_passed_on(self):
        for bits in (HALF_PRESS, FULL_PRESS):
            c = camera().open_menu()
            c.key(INFO)
            self.assertEqual(c.shutter(bits), 0, "快门键必须交还原厂")
            self.assertEqual(c.ui()["view"], OFF)

    def test_other_keys_do_nothing_but_do_not_leak(self):
        before = self.c.ui()
        for key in (2, 0x17, 0x33, 0x61 + 5, 0xFF):
            self.assertEqual(self.c.event(key), 1)
        self.assertEqual(self.c.ui(), before)
        self.assertEqual(self.c.loader("ldr_ui_event_handler", 0x0F000001, 5, 0), 0, "别的界面事件不拦")

    def test_reset_needs_a_confirmation(self):
        c = camera({"video.cinema": 1, "ui.theme": 2, "ui.language": 1}).open_menu()
        page, row = row_of("reset")
        for _ in range(page):
            c.key(NEXT)
        for _ in range(row):
            c.key(DOWN)
        c.key(RIGHT)
        self.assertEqual(c.ui()["view"], MENU, "左右键不触发动作")
        c.key(OK)
        self.assertEqual(c.ui()["view"], CONFIRM)
        c.key(BACK)
        self.assertEqual((c.ui()["view"], settings(c)["video.cinema"]), (MENU, 1))
        c.key(OK)
        c.run(CONFIRM_MS)
        c.key(OK)
        self.assertEqual(settings(c), {**NO_SETTINGS, "ui.theme": 2, "ui.language": 1}, "菜单的颜色和语言保留")
        self.assertEqual((c.ui()["view"], c.ui()["notice"]), (MENU, 3))
        self.assertIn(b"video.cinema = 0", c.card["A"]["S5X.TXT"])
        self.assertEqual(c.diag("groups_on"), (0, 0))

    def test_change_while_recording_waits(self):
        self.c.w8(VAR["recording"], 1)
        self.c.key(DOWN)
        self.c.key(RIGHT)
        self.assertTrue(flags(self.c)["apply_later"])
        for _ in range(2):
            self.assertIn("正在录像，停止后生效", texts(self.c), "一直说到录像停止")
            self.c.run(2300)
        self.assertEqual(self.c.diag("groups_on"), (0, 0))
        self.c.w8(VAR["recording"], 0)
        self.c.raw(up=1)
        self.assertFalse(flags(self.c)["apply_later"])
        self.assertNotEqual(self.c.diag("groups_on"), (0, 0))
        self.c.run(100)
        self.assertNotIn("正在录像，停止后生效", texts(self.c), "已经生效了，马上就不说")

    def test_only_what_has_to_wait_is_said_to_wait(self):
        """录像中：语言和颜色马上就变，改了又改回来的、开关关着时选的 LUT 也没什么可等。这时别的话照说，例如哪一组没能生效。"""
        c = camera({"video.cinema": 1}, lambda c: c.w16(0x065255F2, 0x1234)).open_menu()     # 有一组和原厂对不上
        c.w8(VAR["recording"], 1)
        said = [("正在录像，停止后生效", "1 组改动没能生效"), ("Takes effect after recording", "1 change(s) not applied")]
        for key, waits in (("ui.theme", 0), ("color.lut", 0), ("color.strength", 0), ("video.hdmi", 1), ("video.hdmi", 0), ("ui.language", 0), ("video.unlock", 1), ("ui.language", 1)):
            turn(c, key)
            wait, broken = said[settings(c)["ui.language"]]
            self.assertEqual((wait in texts(c), broken in texts(c)), (bool(waits), not waits), key)
        c.w8(VAR["recording"], 0)
        c.run(200)
        self.assertFalse(flags(c)["apply_later"])
        self.assertIn(said[0][1], texts(c))

    def test_a_missing_lut_does_not_hide_the_others(self):
        """选的 LUT 不在卡上，另外还有一组没能生效：标题说一共几组，不能只说 LUT。"""
        gone = {"color.on": 1, "color.lut": catalog.color.CARD}
        for values, says in ((gone, "选的 LUT 不在存储卡上"), ({**gone, "video.cinema": 1}, "2 组改动没能生效"), ({"video.cinema": 1}, "1 组改动没能生效")):
            self.assertIn(says, texts(camera(values, lambda c: c.w16(0x065255F2, 0x1234)).open_menu()))

    def test_reset_while_recording_waits_too(self):
        c = camera({"video.cinema": 1})
        on = c.diag("groups_on")
        c.w8(VAR["recording"], 1)
        choose(c, "reset")
        c.run(CONFIRM_MS), c.key(OK)
        self.assertIn("已恢复默认设置", texts(c))
        c.run(2300)
        self.assertEqual(("正在录像，停止后生效" in texts(c), c.diag("groups_on")), (True, on), "还用着原来的设置，不能说已经生效")
        c.w8(VAR["recording"], 0)
        c.run(300)
        self.assertEqual(("正在录像，停止后生效" in texts(c), c.diag("groups_on")), (False, (0, 0)))

    def test_set_pressed_again_in_a_hurry_does_not_confirm(self):
        """连按两下 SET：确认页出来半秒以内的不算。之后再按照常确认；取消不用等。"""
        used = {**NO_SETTINGS, "video.cinema": 1}
        for display in (1, 2):
            for gap, key, want in ((30, OK, (CONFIRM, used)), (150, OK, (CONFIRM, used)), (400, OK, (CONFIRM, used)), (490, OK, (CONFIRM, used)),
                                   (520, OK, (MENU, NO_SETTINGS)), (3000, OK, (MENU, NO_SETTINGS)), (0, BACK, (MENU, used)), (100, BACK, (MENU, used))):
                with self.subTest(display=display, gap=gap, key=key):
                    c = turn(camera({"video.cinema": 1}, lambda c: c.w32(VAR["display"], display)), "reset", times=0)
                    c.event(OK)
                    c.run(gap)
                    c.event(key)
                    self.assertEqual((c.ui()["view"], settings(c)), want)
                    if want[0] == CONFIRM:
                        c.run(CONFIRM_MS), c.event(OK)
                        self.assertEqual((c.ui()["view"], settings(c)), (MENU, NO_SETTINGS), "没算数的那一下，不影响后面的")

    def test_the_wait_starts_when_the_question_is_on_the_screen(self):
        """画面来得晚，半秒也跟着往后：没有看见的问题不能算已经确认。"""
        c = turn(camera({"video.cinema": 1}), "reset", times=0)
        c.pending = True                                # 上一帧一直没有翻转完
        for _ in range(3):
            c.event(OK)
            c.run(400)
        self.assertNotIn("恢复默认设置？", texts(c))
        c.pending = False
        c.run(300)
        self.assertIn("恢复默认设置？", texts(c))
        c.event(OK)
        self.assertEqual((c.ui()["view"], settings(c)["video.cinema"]), (CONFIRM, 1))
        c.run(300)
        c.event(OK)
        self.assertEqual((c.ui()["view"], settings(c)), (MENU, NO_SETTINGS))


class Touch(unittest.TestCase):
    def setUp(self):
        self.c = camera().open_menu()

    def test_first_tap_selects_second_changes(self):
        self.c.tap(LABEL_X, row_y(2))
        self.assertEqual((self.c.ui()["cursor"], settings(self.c)), (2, NO_SETTINGS))
        self.c.tap(LABEL_X, row_y(2))
        self.assertEqual(settings(self.c)["video.hevc_rate"], 1)

    def test_value_column_changes_at_once(self):
        self.c.tap(VALUE_X, row_y(1))
        self.assertEqual(settings(self.c)["video.unlimited"], 1)
        self.c.tap(60, tab_y(DEVICE))
        theme = row_y(row_of("ui.theme")[1])
        self.c.tap(LESS_X, theme)
        self.assertEqual(settings(self.c)["ui.theme"], 2)
        self.c.tap(MORE_X, theme)
        self.assertEqual(settings(self.c)["ui.theme"], 0)

    def test_tabs_and_header(self):
        self.c.tap(60, tab_y(DEVICE))
        self.assertEqual(self.c.ui()["page"], DEVICE)
        self.c.tap(740, 28)
        self.assertEqual(self.c.ui()["view"], HELP)
        self.c.tap(400, 400)
        self.assertEqual(self.c.ui()["view"], MENU)
        self.c.tap(920, 28)
        self.assertEqual(self.c.ui()["view"], OFF)

    def test_rows_and_tabs_answer_up_to_their_edges(self):
        """点在一行的最上面、最下面，和点在中间一样；左边的页名也是。"""
        for off in (3, STEP - 3):
            for i in reversed(range(6)):
                self.c.tap(LABEL_X, HEAD + STEP * i + off)
                self.assertEqual(self.c.ui()["cursor"], i, off)
        self.assertEqual(settings(self.c), NO_SETTINGS)
        for off in (3, STEP - 3):
            for page in reversed(range(len(PAGES))):
                self.c.tap(60, HEAD + STEP * page + off)
                self.assertEqual(self.c.ui()["page"], page, off)

    def test_the_empty_space_below_a_short_list_does_nothing(self):
        page = next(i for i, n in enumerate(ROWS) if n < 5)
        self.c.tap(60, tab_y(page))
        for x in (LABEL_X, LESS_X, VALUE_X, MORE_X):
            self.c.tap(x, row_y(5))
        self.drag([(LABEL_X, row_y(0)), (LABEL_X, row_y(ROWS[page])), (LABEL_X, row_y(5))])
        self.assertEqual((self.c.ui()["page"], self.c.ui()["cursor"], settings(self.c)), (page, 0, NO_SETTINGS))

    def test_finger_can_slide_over_the_tabs(self):
        self.c.touch(40, tab_y(0) * 3 // 4, 1)
        self.c.run(40)
        self.c.touch(40, tab_y(1) * 3 // 4, 3)
        self.assertEqual(self.c.ui()["page"], 1)
        self.c.touch(40, tab_y(1) * 3 // 4, 2)

    def drag(self, points, last=2):
        for i, (x, y) in enumerate(points):
            self.c.touch(x * 640 // 960, y * 480 // 640, 1 if i == 0 else 3)
            self.c.run(20)
        x, y = points[-1]
        self.c.touch(x * 640 // 960, y * 480 // 640, last)
        self.c.run(40)

    def test_drag_scrolls_and_never_changes_a_value(self):
        self.drag([(VALUE_X, row_y(5)), (VALUE_X, row_y(4)), (VALUE_X, row_y(2)), (VALUE_X, row_y(0))])
        self.assertEqual(settings(self.c), NO_SETTINGS)
        self.assertEqual((self.c.ui()["cursor"], self.c.ui()["top"]), (ROWS[VIDEO] - 1, ROWS[VIDEO] - 6))

    def test_sideways_drag_on_the_value_steps_through_it(self):
        self.c.tap(60, tab_y(DEVICE))
        theme = row_y(row_of("ui.theme")[1])
        self.drag([(VALUE_X, theme), (VALUE_X + 40, theme), (VALUE_X + 80, theme)])
        self.assertEqual(settings(self.c)["ui.theme"], 2)
        self.drag([(VALUE_X, theme), (VALUE_X - 40, theme)])
        self.assertEqual(settings(self.c)["ui.theme"], 1)

    def test_actions_are_not_triggered_by_dragging(self):
        self.c.tap(60, tab_y(DEVICE))
        row = row_of("reset")[1]
        self.drag([(VALUE_X, row_y(row)), (VALUE_X + 60, row_y(row))])
        self.assertEqual(self.c.ui()["view"], MENU)
        self.c.tap(VALUE_X, row_y(row))
        self.assertEqual(self.c.ui()["view"], CONFIRM)
        self.c.tap(*CANCEL_AT)
        self.assertEqual(self.c.ui()["view"], MENU)

    def reset_row(self, c):
        """“恢复默认设置”现在显示在第几行。"""
        return next((y - HEAD) // STEP for text, _, y, _ in drawn(c) if text == "恢复默认设置")

    def test_tapping_again_and_again_does_not_confirm(self):
        """在“恢复默认设置”上连点：第一下选中，第二下出来确认页，后面的不论快慢都不算。"""
        for x in (200, LABEL_X, 370, 440):
            for gap in (0, 100, 200, 600, 3000):
                with self.subTest(x=x, gap=gap):
                    c = camera({"video.cinema": 1}).open_menu()
                    c.tap(60, tab_y(DEVICE))
                    y = row_y(self.reset_row(c))
                    for _ in range(5):
                        c.tap(x, y)
                        c.run(gap)
                    self.assertEqual((c.ui()["view"], settings(c)["video.cinema"]), (CONFIRM, 1))

    def test_the_whole_row_is_clear_of_the_buttons(self):
        """确认页出来以后，原来那一行的任何地方都点不中按钮。"""
        c = turn(camera({"video.cinema": 1}), "reset", times=0)
        top = HEAD + STEP * self.reset_row(c)
        c.key(OK), c.run(600)
        for y in (*range(top, top + STEP, 9), top + STEP - 1):
            for x in range(120, 960, 40):
                c.tap(x, y)
                self.assertEqual(c.ui()["view"], CONFIRM, (x, y))
        self.assertEqual(settings(c)["video.cinema"], 1)

    def test_a_tap_on_confirm_counts_after_half_a_second(self):
        for wait, at, want in ((0, CONFIRM_AT, (CONFIRM, 1)), (300, CONFIRM_AT, (CONFIRM, 1)), (600, CONFIRM_AT, (MENU, 0)), (0, CANCEL_AT, (MENU, 1)), (600, CANCEL_AT, (MENU, 1))):
            with self.subTest(wait=wait, at=at):
                c = choose(camera({"video.cinema": 1}), "reset")    # 走到这里，确认页已经出来 100 毫秒左右
                c.run(wait)
                c.tap(*at)
                self.assertEqual((c.ui()["view"], settings(c)["video.cinema"]), want)

    def test_release_without_a_position_counts_where_it_began(self):
        self.c.touch(VALUE_X * 2 // 3, row_y(1) * 3 // 4, 1)
        self.c.run(20)
        self.c.touch(0, 0, 2)
        self.assertEqual(settings(self.c)["video.unlimited"], 1)

    def test_late_vertical_jump_scrolls_instead_of_tapping(self):
        self.c.touch(VALUE_X * 2 // 3, row_y(4) * 3 // 4, 1)
        self.c.run(20)
        self.c.touch(VALUE_X * 2 // 3, row_y(1) * 3 // 4, 2)
        self.assertEqual(settings(self.c), NO_SETTINGS)
        self.assertEqual(self.c.ui()["cursor"], ROWS[VIDEO] - 1)

    def test_cancelled_contact_does_nothing(self):
        self.c.touch(VALUE_X * 2 // 3, row_y(1) * 3 // 4, 1)
        self.c.touch(VALUE_X * 2 // 3, row_y(1) * 3 // 4, 0)
        self.assertEqual(settings(self.c), NO_SETTINGS)

    def test_picture_that_is_out_of_date_is_not_acted_on(self):
        self.c.event(NEXT)                              # 页已经换了，画面还没有
        self.c.touch(VALUE_X * 2 // 3, row_y(1) * 3 // 4, 1)
        self.c.touch(VALUE_X * 2 // 3, row_y(1) * 3 // 4, 2)
        self.assertEqual((settings(self.c), self.c.ui()["view"]), (NO_SETTINGS, MENU))

    def test_a_contact_belongs_to_whoever_got_its_first_touch(self):
        self.c.touch(920 * 2 // 3, 28 * 3 // 4, 1)      # 点“退出”，手指还没抬起
        self.assertEqual(self.c.ui()["view"], OFF)
        self.assertEqual(self.c.touch(920 * 2 // 3, 28 * 3 // 4, 3), 1)
        self.assertEqual(self.c.touch(920 * 2 // 3, 28 * 3 // 4, 2), 1)
        self.assertEqual(self.c.touch(300, 200, 1), 0, "之后的触摸归原厂")

    def test_eye_at_the_viewfinder_blocks_the_rear_screen(self):
        self.c.w32(VAR["display"], 2)
        self.c.run(200)
        self.assertEqual(self.c.touch(VALUE_X * 2 // 3, row_y(1) * 3 // 4, 1), 1)
        self.c.touch(VALUE_X * 2 // 3, row_y(1) * 3 // 4, 2)
        self.assertEqual(settings(self.c), NO_SETTINGS)


class Picture(unittest.TestCase):
    def test_partial_repaint_equals_a_full_one(self):
        """同样的操作，一台只重画变化的部分，另一台每次整屏重画：画面必须逐像素相同。"""
        a = camera().open_menu()
        b = camera(prepare=lambda c: setattr(c, "no_image", True)).open_menu()
        rnd = random.Random(7)
        for step in range(120):
            key = INFO if a.ui()["view"] == HELP else rnd.choice((UP, DOWN, DOWN, DOWN, LEFT, RIGHT, RIGHT, INFO, NEXT, PREVIOUS))
            if a.ui()["view"] == MENU and rnd.random() < 0.15:
                x, y = rnd.choice((60, LABEL_X, VALUE_X)), rnd.randrange(60, 560)
                a.tap(x, y), b.tap(x, y)
            else:
                a.key(key), b.key(key)
            self.assertEqual({**a.ui(), "rev": 0}, {**b.ui(), "rev": 0})
            self.assertTrue(a.screen() == b.screen(), f"第 {step} 步之后画面不同")
        self.assertGreater(len(a.frames), 60)

    def test_whole_surface_is_covered(self):
        c = camera().open_menu()
        px = struct.unpack(f"<{SURFACE_W * SURFACE_H}H", c.shown[c.surfaces[0]])
        self.assertFalse({0xAA55, 0xF81F} & set(px), "没有画到的地方会露出原厂画面或残留")
        back = px[0]
        for y in range(SURFACE_H):                      # 自下而上：后屏之外的部分
            row = px[y * SURFACE_W:(y + 1) * SURFACE_W]
            self.assertEqual(set(row if y < SURFACE_H - 640 else row[960:]), {back})

    def test_viewfinder_uses_its_whole_size(self):
        c = camera(prepare=lambda c: c.w32(VAR["display"], 2)).open_menu()
        c.key(UP)
        self.assertEqual((c.ui()["cursor"], c.ui()["top"]), (ROWS[VIDEO] - 1, ROWS[VIDEO] - 7), "取景器一页 7 行")
        px = struct.unpack(f"<{SURFACE_W * SURFACE_H}H", c.shown[c.surfaces[0]])
        self.assertGreater(len({px[SURFACE_W * 40 + x] for x in range(0, 400)}), 1, "底部有提示文字")

    def test_switching_between_screen_and_viewfinder_redraws(self):
        c = camera().open_menu()
        c.key(DOWN)
        lcd = c.screen()
        c.w32(VAR["display"], 2)
        c.run(250)
        self.assertFalse(c.screen() == lcd)
        c.w32(VAR["display"], 1)
        c.run(250)
        self.assertTrue(c.screen() == lcd)

    def test_cursor_stays_visible_when_the_screen_gets_shorter(self):
        """取景器 7 行，后屏 6 行：光标在最后一行时离开取景器，不能落到屏幕外。"""
        c = camera(prepare=lambda c: c.w32(VAR["display"], 2)).open_menu()
        for _ in range(6):
            c.key(DOWN)
        self.assertEqual((c.ui()["cursor"], c.ui()["top"]), (6, 0))
        c.w32(VAR["display"], 1)
        c.run(250)
        there = camera().open_menu()
        for _ in range(6):
            there.key(DOWN)
        self.assertTrue(c.screen() == there.screen())
        c.tap(LABEL_X, row_y(0))                        # 点名称只是选中，列表不能跟着跳
        self.assertEqual((c.ui()["cursor"], c.ui()["top"]), (1, 1))
        c.tap(VALUE_X, row_y(5))                        # 点的是画面上看到的那一行
        self.assertEqual(settings(c)[catalog.PAGES[0].rows[6].key], 1)
        c.w32(VAR["display"], 2)
        c.run(250)
        self.assertEqual(c.ui()["cursor"], 6)

    def test_moving_the_cursor_uploads_little(self):
        c = camera().open_menu()
        c.key(DOWN)
        before = c.uploads
        c.key(DOWN)
        self.assertLessEqual(c.uploads - before, 12)

    def test_notice_goes_away_by_itself(self):
        c = camera().open_menu()
        page, row = row_of("save")
        for _ in range(page):
            c.key(NEXT)
        for _ in range(row):
            c.key(DOWN)
        plain = c.screen()
        c.key(OK)
        self.assertFalse(c.screen() == plain)
        c.run(2300)
        self.assertTrue(c.screen() == plain)

    def test_every_character_has_a_glyph(self):
        have = {c for c, _, _ in font.glyphs()}
        self.assertEqual(set(font.needed()) - have, set())

    def test_the_stored_characters_are_what_the_font_gives(self):
        """换了字体或大小，却忘了删掉 glyphs.bin 重画，会在这里发现。"""
        every = font.glyphs()
        self.assertEqual({c: (width, bits) for c, width, bits in every}, font.draw([c for c, _, _ in every]))

    def test_every_character_is_unpacked_exactly(self):
        """字库是压缩的：相机解出来的每一个字，都要和画好的一模一样。"""
        c, count = camera(), len(font.glyphs())
        self.assertEqual(wrong_glyphs(c), (0, []))
        for n in range(count):
            c.call(info()["symbols"]["glyph_bits"], n)
        self.assertEqual(wrong_glyphs(c), (count, []))

    def test_a_character_cut_off_halfway_is_unpacked_again(self):
        """正在解一个字时关机：没解完的不能算解好了，不然以后一直缺笔画，直到取电池。"""
        at, size = info()["symbols"]["g_glyphs"], len(font.glyphs()) * font.BYTES
        for stop in (1, 2, 300, 443, 5000, 20_000):     # 一个字最多写 440 次
            c, writes = camera(), [0]

            def wrote(*_):
                writes[0] += 1
                if writes[0] == stop:
                    c.power_cut()
            hooks = c.on_write([(at, at + size)], wrote)
            with self.assertRaises(PowerCut):
                c.open_menu()
            for h in hooks:
                c.uc.hook_del(h)
            c.uc.ctl_flush_tb()
            c.restart()
            c.stock_frame()
            c.tick(6000)
            c.live_view()
            c.open_menu()
            done, wrong = wrong_glyphs(c)
            self.assertEqual((done > 60, wrong), (True, []), stop)

    def test_row_that_could_not_take_effect_says_so(self):
        """原厂代码和认识的不一样时，那一组不写入；菜单要指出是哪一项。"""
        c = camera({"video.unlimited": 1, "video.hdmi": 1}, prepare=lambda c: c.w16(0x068261B6, 0x1234)).open_menu()
        alert = struct.pack("<H", 0xF249)

        def alerts():
            px = c.screen()
            lines = [px[y * 1920:(y + 1) * 1920] for y in range(640)]
            red = [y for y, line in enumerate(lines) if any(line[i:i + 2] == alert for i in range(0, 1920, 2))]
            return {(y - HEAD) // STEP if y >= HEAD else -1 for y in red}
        self.assertEqual(alerts(), {-1, 1}, "标题栏和第 2 行")
        c.key(DOWN)
        c.key(RIGHT)
        self.assertEqual((alerts(), settings(c)["video.unlimited"]), (set(), 0))
        self.assertEqual(c.r16(0x068261B6), 0x1234, "不认识的代码始终不碰")

    def test_stock_drawing_state_is_put_back(self):
        c = camera().open_menu()
        c.key(DOWN)
        self.assertEqual(c.vg_state, {0x1131: 1, 0x1130: 0, 0x1170: 1})
        self.assertEqual(c.clear_color, (0, 0, 0, 0), "原厂有一处不设颜色就清屏")

    def test_text_fits_its_place(self):
        """名称不会碰到取值，取值不会碰到箭头，标题栏和底部的话不会碰到右边的字。"""
        w = font.widths()
        size = lambda t: sum(w[ch] for ch in t)
        why, notices = table("why[LUT_REASONS]"), table("notices[NOTICES]")
        self.assertEqual((len(why), len(notices)), (8, 9))
        for lang, value in enumerate((layout.MENU_VALUE, layout.MENU_VALUE_ENGLISH)):
            for p in catalog.PAGES:
                self.assertLessEqual(size(say(p.title, lang)), 118 - 2 * 10)
                for r in p.rows:
                    self.assertLess(size(say(r.label, lang)), 960 - 72 - value - 56 - 144 - 12, r.label)
                    for v in getattr(r, "values", None) or (r.value,):
                        self.assertLessEqual(size(say(v, lang) + (say(" 未生效", lang) if getattr(r, "needs", None) else "")), value, v)
            foot = [*why, "拨盘 换页    上下 选择    左右或 SET 调整", "拨盘 换页    上下 选择    SET 确认", "V-Log 用的 LUT 强度始终是 100%"]
            foot = [say(t, lang) for t in foot] + [f"{say(name, lang)} {len(group)}/{len(group)}    {say(more, lang)}" for name, group in catalog.SERIES
                                                   for more in ("左右 换一个    SET 换一组", "“LUT 开关”还没有打开", "按过 Fn，这一段没有套 LUT")]
            for text in foot:
                self.assertLess(24 + size(text), 960 - 24 - size("99/99") - 24, text)
            buttons = 960 - 24 - size(say("退出", lang)) - 36 - size(say("DISP 说明", lang))
            for text in (*notices, " 组改动没能生效", "选的 LUT 不在存储卡上", "设置还没有保存到存储卡", "S5X.TXT 改过，请重新读取或保存", "回到取景后自动保存", "正在录像，停止后生效",
                         "这次开机一项都没打开，下次照旧"):
                self.assertLessEqual(24 + size("99" * (text[0] == " ") + say(text, lang)) + 24, buttons, text)
            self.assertLessEqual(24 + size(say("S5X.TXT 有 ", lang) + "255" + say(" 行没认出，用默认值", lang)) + 24, buttons)

    def test_names_written_by_an_older_version_can_be_read(self):
        """卡上的 LUT 名称是写它的那一版照自己的字库留下的：以后的字库里少一个字，菜单上就多一个问号。"""
        self.assertEqual({*"们作修候圈外它宽幅弃归截才采集"} - {*font.widths()}, set())

    def screens(self, values=None, files=None):
        """两种语言，后屏和取景器，各开一次菜单，连同一个检查：真正画出来的每一段文字都在屏幕里，同一行的两段隔得开。"""
        for lang in range(2):
            for display, width, height in ((1, 960, 640), (2, 1024, 768)):
                given = values(lang) if callable(values) else values or {}
                c = camera({**given, "ui.language": lang}, lambda c: c.w32(VAR["display"], display), files).open_menu()

                def check():
                    have = drawn(c)
                    for i, (text, x, y, size) in enumerate(have):
                        self.assertTrue(10 <= x and x + size <= width - 24 and 0 <= y <= height - TEXT, (display, text, x, y, size))
                        for other, x2, y2, size2 in have[:i]:
                            self.assertTrue(abs(y - y2) >= TEXT or x + size + 6 <= x2 or x2 + size2 + 6 <= x, (display, text, other))
                    return [text for text, *_ in have]
                yield lang, c, check

    def test_texts_stay_apart_and_on_the_screen(self):
        """每一项都取最长的值，一样长就取打开的（“版本与状态”那行要写生效了几组）；光标停在每一行上各看一次。"""
        w = font.widths()

        def longest(lang):
            return {s.key: max(range(len(s.values)), key=lambda v: (sum(w[ch] for ch in say(s.values[v], lang)), v)) for s in catalog.SETTINGS}
        build = info()["symbols"]["k_build"]
        for lang, c, check in self.screens(longest):
            c.write(build, re.sub(b"[0-9a-f]{8}$", b"0" * 8, c.read(build, 32).split(b"\0")[0]))    # 校验码里数字比字母宽
            for page in catalog.PAGES:
                for row in page.rows:
                    self.assertIn(say(row.label, lang), check())
                    c.key(DOWN)
                c.key(NEXT)

    def test_the_question_and_its_buttons_are_whole(self):
        """确认页：两个按钮都在屏幕里，一样大，各有一句话完整地写在里面；其余的话都在按钮外面。"""
        for lang, c, check in self.screens():
            choose(c, "reset")
            said, (w, h) = check(), (1024, 768) if c.r32(VAR["display"]) == 2 else (960, 640)
            self.assertEqual(said, [say(text, lang) for text in ("恢复默认设置？", "全部增强功能会关闭，设置文件也会重写。", "照片、视频和其他文件不受影响。", "SET 确认", "BACK 取消")])
            buttons = boxes(c)
            self.assertEqual(len(buttons), 2)
            (left, top, wide, tall), other = buttons
            self.assertEqual(other[1:], (top, wide, tall))
            self.assertTrue(24 <= left and left + wide + 24 <= other[0] and other[0] + wide <= w - 24 and top + tall <= h - 24, buttons)
            for text, x, y, size in drawn(c):
                inside = [left <= x and x + size <= left + wide and top <= y and y + TEXT <= top + tall for left, top, wide, tall in buttons]
                apart = [y + TEXT <= top or y >= top + tall or x + size <= left or x >= left + wide for left, top, wide, tall in buttons]
                self.assertEqual((sum(inside), sum(apart)), (1, 1) if text in said[-2:] else (0, 2), text)

    def test_messages_stay_clear_of_the_buttons(self):
        """标题栏的每一句话：和名称一起放不下时让出名称，不能压到右边的按钮。"""
        beside = set()
        for lang, c, check in self.screens({"video.cinema": 1}):
            name, seen = say("S5 增强", lang), set()
            for says in TITLES:
                title(c, **says)
                have = check()
                seen.add(have[have[0] == name])
                beside.add(have[0] == name)
            self.assertEqual(len(seen), len(TITLES))
        self.assertEqual(beside, {True, False}, "短的和名称并排，长的单独放")

    def test_only_what_went_wrong_is_red(self):
        c = camera({"video.cinema": 1}).open_menu()
        fine = [dict(), dict(failed=3), *(dict(notice=n) for n in (1, 3, 4, 7))]      # 没有事；关机以前没来得及存；存好了、恢复了、读好了、录完会存
        for says in (*fine, *TITLES):
            title(c, **says)
            wrong = says not in fine
            head = struct.iter_unpack("<H", c.screen()[:HEAD * 960 * 2])
            self.assertEqual(any(v >> 11 > 25 and (v >> 5 & 63) < 25 for (v,) in head), wrong, (says, texts(c)[0]))

    def test_every_help_text_fits_the_screen(self):
        """说明的正文和底部的提示之间总要空出一段；每一行都不超出右边。"""
        for _, c, check in self.screens():
            h = 768 if c.r32(VAR["display"]) == 2 else 640
            for page in catalog.PAGES:
                for row in page.rows:
                    c.key(INFO)
                    self.assertEqual(c.ui()["view"], HELP)
                    check()
                    self.assertLessEqual(max(y for _, _, y, _ in drawn(c)[:-1]) + TEXT, h - 88, row.label)
                    c.key(INFO), c.key(DOWN)
                c.key(NEXT)

    def test_a_long_name_stays_clear_of_the_title_of_its_help(self):
        """卡上的 LUT 用文件里的名称，最长 31 个字节：说明页里也不能盖住左边的标题。"""
        w = font.widths()
        for name in ("W" * 31, "中" * 10, "Teal 7"):
            for _, c, check in self.screens({"color.on": 1, "color.lut": catalog.color.CARD}, {layout.LUT_FILE: lut.card_file([(name, lut.Lut.unpack(lut.STORE.read_bytes()[4:4 + lut.RECORD.size]))])}):
                turn(c, "color.lut", times=0)
                c.key(INFO)
                label, value, *_ = check()
                self.assertEqual(label, "LUT")
                self.assertTrue(value and name.startswith(value), (name, value))

    def test_lines_are_broken_where_a_reader_expects(self):
        """说明里的尺寸、规格和单词不拆成两行，标点不落在行首。用真正的排版代码，看它把每一行断在哪里。"""
        for lang in range(2):
            lines, c = [], camera({"ui.language": lang}).open_menu()
            for page in catalog.PAGES:
                for row in page.rows:
                    c.key(INFO)
                    label, _, *body, hint = texts(c)
                    text = "".join(say(h, lang) for h in row.help)
                    self.assertEqual((label, "".join(body).replace(" ", "")), (say(row.label, lang), text.replace(" ", "")), "一个字也不能少")
                    lines += [(label, text) for text in body]
                    c.key(INFO), c.key(DOWN)
                c.key(NEXT)
            self.assertGreater(len(lines), 90)
            whole = " ".join(say(h, lang) for p in catalog.PAGES for r in p.rows for h in r.help)
            for label, text in lines:
                self.assertNotIn(text[0], "，。、；：！？）”.,:;)", (label, text))
                self.assertNotIn(text[-1], "（“(", (label, text))
            for (label, before), (other, after) in zip(lines, lines[1:]):
                if label == other and before[-1].isascii() and after[0].isascii():
                    self.assertIn(f"{before.split()[-1]} {after.split()[0]}", whole)


class Finder120(unittest.TestCase):
    """“LVF帧率”选 120 帧/秒时的取景器：只显示表面的上半，每一行重复一次。照旧排版，画好以后每两行平均成一行，放在上半。"""
    def on(self, display, rate, strips=False, **kw):
        """在这块屏幕上打开菜单。strips：建不了常驻图，每次整屏分条画。"""
        return camera(prepare=lambda c: (c.switch(display, rate), setattr(c, "no_image", strips)), **kw).open_menu()

    def same(self, a, b, what=None):
        self.assertTrue(a.shown == b.shown, what)

    def test_two_rows_become_one(self):
        """红、绿、蓝各自平均，条带宽窄高矮都一样。"""
        c, names, rnd = camera(), info()["symbols"], random.Random(3)
        for w, h in ((1024, 16), (2, 2), (6, 4), (958, 16), (30, 540)):
            rows = [[rnd.choice((0, 0xFFFF, rnd.getrandbits(16))) for _ in range(w)] for _ in range(h)]
            raw = b"".join(struct.pack(f"<{w}H", *row) for row in rows)
            want = [(p >> 11) + (q >> 11) >> 1 << 11 | (p >> 5 & 63) + (q >> 5 & 63) >> 1 << 5 | (p & 31) + (q & 31) >> 1
                    for a, b in zip(rows[::2], rows[1::2]) for p, q in zip(a, b)]
            c.write(names["g_strip"], raw)
            self.assertEqual(c.call(names["squeeze"], w, h), h // 2)
            self.assertEqual(list(struct.unpack(f"<{w * h // 2}H", c.read(names["g_strip"], w * h))), want)
            self.assertEqual(halved(raw, w), struct.pack(f"<{w * h // 2}H", *want), "下面几条测试用它当答案")

    def test_it_is_the_whole_picture_with_every_two_rows_averaged(self):
        """走遍各页、每一段说明、确认框，每一项都改一次（语言、颜色也在内）。局部重画的，也和每次整屏重画的一模一样。"""
        whole, half, strips = self.on(2, 60), self.on(2, 120), self.on(2, 120, strips=True)
        page, row = row_of("reset")
        keys = [key for p in catalog.PAGES for key in (*(RIGHT, INFO, INFO, DOWN) * len(p.rows), NEXT)] + [*[NEXT] * page, *[DOWN] * row, OK, BACK, UP, LEFT]
        back = whole.shown[whole.surfaces[0]][:2]                   # 左下角是底色
        views = set()
        for n, key in enumerate(keys):
            for c in (whole, half, strips):
                c.key(key)
            views.add(half.ui()["view"])
            self.assertTrue(half.screen(SURFACE_W, SURFACE_H // 2) == halved(whole.screen(SURFACE_W, SURFACE_H), SURFACE_W), (n, key))
            self.assertTrue(half.shown[half.surfaces[0]].startswith(back * (SURFACE_W * SURFACE_H // 2)), "看不见的下半也要填满")
            self.same(half, strips, (n, key))
        self.assertEqual(views, {MENU, HELP, CONFIRM})
        self.assertEqual({(w, h) for w, h, _ in half.images.values()}, {(SURFACE_W, SURFACE_H // 2)}, "常驻图也只要一半大")
        before = half.uploads
        half.key(UP)
        self.assertLessEqual(half.uploads - before, 12, "挪一下光标，只重画变了的地方")

    def test_switching_while_the_menu_is_open(self):
        """两种帧率、取景器和后屏、开始和停止录像，来回换：原厂换好以后自己重画的那一帧就是对的，不用我们再补一帧。"""
        there = {way: self.on(*way) for way in ((1, 60), (2, 60), (2, 120))}
        c = self.on(2, 60)

        def to(way, **kw):
            n = len(c.frames)
            c.switch(**kw)
            c.run(10)
            self.assertEqual([who for _, who in c.frames[n:]], ["stock"])
            self.same(c, there[way], kw)
        for display, rate in ((2, 120), (2, 60), (2, 120), (1, 120), (2, 120), (1, 60), (2, 60), (2, 120)):
            to((display, rate) if display == 2 else (1, 60), display=display, rate=rate)
        to((2, 60), recording=1)
        to((2, 120), recording=0)
        n = len(c.frames)
        c.run(3000)
        self.assertEqual(len(c.frames), n, "换好以后就不再重画")
        c.key(DOWN)
        there[2, 120].key(DOWN)
        self.same(c, there[2, 120])

    def test_it_follows_even_without_a_stock_redraw(self):
        c, there = self.on(2, 60), {FINDER: self.on(2, 60), FINDER_120: self.on(2, 120)}
        for panel in (FINDER_120, FINDER, FINDER_120):
            c.w32(VAR["gui_panel"], panel)
            c.run(150)
            self.assertEqual(c.frames[-1][1], "ours")
            self.same(c, there[panel])

    def test_the_screen_changes_before_the_way_it_is_shown(self):
        """眼睛离开 120 帧的取景器：原厂先记下换成了后屏，到它重画时才换显示的方式。这中间我们自己补的一帧，照后屏排版，照旧压一半，别处都是底色。"""
        rear = self.on(1, 60)
        back, rows = rear.shown[rear.surfaces[0]][:2], halved(rear.screen(960, 640), 960)
        want = b"".join(rows[i:i + 1920] + back * 64 for i in range(0, len(rows), 1920)) + back * (SURFACE_W * (SURFACE_H - 320))
        for strips in (False, True):
            c = self.on(2, 120, strips=strips)
            c.w32(VAR["display"], 1)
            c.run(150)
            self.assertEqual(c.frames[-1][1], "ours")
            self.assertTrue(c.screen(SURFACE_W, SURFACE_H) == want, strips)
            c.stock_frame()
            self.same(c, rear, strips)

    def test_a_redraw_in_the_middle_of_a_change(self):
        """界面任务正改到一半，例如还在读卡，原厂这时换了方式重画：内容照旧，但要照新的方式放上去。"""
        c, there, rev = self.on(2, 60), self.on(2, 120), layout.UI_AT
        c.w32(rev, c.r32(rev) + 1)
        c.finder_rate = 120
        c.stock_frame()
        self.same(c, there)
        c.w32(rev, c.r32(rev) + 1)
        c.key(DOWN), there.key(DOWN)
        self.same(c, there)

    def test_power_off_and_on(self):
        c = self.on(2, 120)
        c.key(DOWN)
        c.restart()
        self.assertEqual(c.r32(VAR["gui_panel"]), REAR)
        c.switch(display=2)
        c.open_menu(), c.key(DOWN)
        there = self.on(2, 120)
        there.key(DOWN)
        self.same(c, there)
        self.assertEqual(c.bad_handles, 0)

    def test_the_stock_code_shows_the_upper_half(self):
        """跑真实的原厂代码：重画的开头选哪种方式，屏幕取表面的哪一块，它自己画的东西落在哪里。菜单和相机模型用的数都从这里来。"""
        c, at = Camera(with_program=False), VAR["gui_layers"]
        c.uc.reg_write(UC_ARM_REG_C1_C0_2, c.uc.reg_read(UC_ARM_REG_C1_C0_2) | 0xF << 20)      # 浮点单元
        c.uc.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
        c.real = [(0x07267000, 0x076E7000)]                                                         # 界面的整个分区
        planes, ways = [], []
        c.answers |= {0x066C259C: lambda a: c.write(a[0], c.read(a[1], a[2])),                      # 复制用了 NEON，模拟器里没有开
                      0x072A323A: 1, 0x072E1C1A: 0,                                                 # 选定要画的表面，成功；放掉缓存的图，这里还没有
                      0x06495B96: lambda a: planes.append(struct.unpack("<9I", c.read(a[0], 36))),  # 让屏幕取表面的哪一块
                      0x065D9306: lambda a: ways.append(struct.unpack("<9f", c.read(a[0], 36)))}    # vgLoadMatrix：版面上的位置怎样变成表面上的
        buffer = 0x0D000000
        c.write(c.r32(at + 44) + 8, struct.pack("<4H2I", SURFACE_W, SURFACE_H, 2 * SURFACE_W, 0, buffer, buffer))
        other = c.read(at + 56, 56)
        shapes = {REAR: (960, 640), FINDER: (1024, 768), FINDER_120: (1024, 384)}
        for finder, fast, panel in ((1, 0, FINDER), (1, 1, FINDER_120), (0, 1, REAR), (1, 1, FINDER_120), (1, 0, FINDER)):
            w, h = shapes[panel]
            with self.subTest(finder=finder, fast=fast):
                c.w8(0x0B392EC4, finder)
                c.w8(0x0B39334E, fast)
                c.call(0x0734E362)
                self.assertEqual(c.r32(VAR["gui_panel"]), panel)
                layer = struct.unpack("<14I", c.read(at, 56))
                self.assertEqual((layer[6:8], layer[12:14]), ((w, h), (SURFACE_W, SURFACE_H)), "看得见多大，整个表面多大")
                self.assertEqual(planes[-1][2:8], (buffer, 2 * SURFACE_W, 0, 0, w, h), "从表面最上面一行取起")
                c.call(0x072E0AE6)
                across, _, _, _, down, _, left, top, _ = ways[-1]
                self.assertEqual((left, top), (0, SURFACE_H), "OpenVG 的纵坐标自下而上，版面从最上面往下画")
                self.assertEqual((round(across * layer[8], 2), round(top + down * layer[9], 2)), (w, SURFACE_H - h), "整个版面正好落在看得见的那一块里")
        self.assertEqual(c.read(at + 56, 56), other, "HDMI 那一层不跟着变")
        order = [thumb.decode_branch(site, stock.u32(site))[0] for site in (0x0727BE1A, 0x0727BE30, 0x0727BECE)]
        self.assertEqual(order, [0x0734E362, FN["gui_begin"], FN["gui_end"]], "一次重画里，先换方式，再开始画，最后交换")


class English(unittest.TestCase):
    """菜单换成英文。"""
    def test_two_presses_from_the_first_page(self):
        """不认得中文的人也找得到：最后一页的第一行，中英文都写着。"""
        c = camera().open_menu()
        c.key(PREVIOUS)
        self.assertIn("语言 Language", texts(c))
        c.key(RIGHT)
        self.assertEqual(settings(c), {**NO_SETTINGS, "ui.language": 1})
        have = texts(c)
        for text in ("S5 Enhanced", "DISP Help", "Exit", "Video", "Setup", "English", "Restore defaults"):
            self.assertIn(text, have)
        c.key(RIGHT)
        self.assertIn("恢复默认设置", texts(c))
        self.assertEqual(settings(c), NO_SETTINGS)

    def test_nothing_is_left_in_chinese(self):
        """逛遍每一页、每一段说明、确认框和各种提示：除了语言那一行，一个汉字也没有。界面自己的每句话都要真的出现过。"""
        c = camera({"ui.language": 1, "color.on": 1, "color.lut": catalog.LUTS[0].number}).open_menu()
        seen = set()

        def look(key):
            c.key(key)
            seen.update(texts(c))
        for page in catalog.PAGES:
            for row in page.rows:
                look(INFO), look(INFO), look(DOWN)
            look(NEXT)
        turn(c, "reset", times=0)
        for key in (OK, OK):
            look(key)
            c.run(CONFIRM_MS)
        for says in TITLES:
            title(c, **says)
            seen.update(texts(c))
        seen.update(texts(camera({"ui.language": 1, "video.cinema": 1}, lambda c: c.w16(0x065255F2, 0x1234)).open_menu()))     # 有一组和原厂对不上
        gone, vlog = catalog.color.CARD, next(item.number for item in catalog.LUTS if item.vlog)
        for values in ({"color.on": 0, "video.hdmi": 1}, {"color.lut": gone}, {"color.lut": vlog, "color.strength": 1}):
            c = camera({"ui.language": 1, "color.on": 1, **values})
            c.w8(VAR["photo_style"], 0x0A)                  # V-Log
            for key, times in (("color.lut", 0), ("color.strength", 0), ("ui.theme", 1)):
                seen.update(texts(turn(c, key, times)))
        c.w8(VAR["recording"], 1)
        seen.update(texts(turn(c, "video.hdmi")))
        self.assertEqual({t for t in seen if HAN.search(t)}, {"语言 Language"})
        spoken = {en for en in SAID.values() if any(en in t for t in seen)}
        self.assertEqual(set(SAID.values()) - spoken - {SAID[t] for t in table("why[LUT_REASONS]")}, set(), "为什么没有套 LUT 的那几句，在 test_lut 里看")
        for text in ("Restore defaults?", "Defaults restored", "Takes effect after recording", "Settings not saved to card", "S5X.TXT was edited. Reload or save",
                     "Saved to the other card only", "Program card: no complete S5X.TXT",
                     f"{say(catalog.SERIES[0][0], 1)} 1/{len(catalog.SERIES[0][1])}    ◀▶ Change    SET Next group"):
            self.assertIn(text, seen)

    def test_every_lut_name_is_shown_in_full(self):
        for lang in range(2):
            c = turn(camera({"ui.language": lang}), "color.lut", times=0)
            for item in catalog.LUTS:
                c.key(RIGHT)
                self.assertIn(say(item.name, lang), texts(c))

    def test_every_text_has_a_translation(self):
        for text in (*catalog.texts(), *(x.name for x in catalog.LUTS)):
            if text not in ("语言 Language", "中文"):
                self.assertFalse(HAN.search(catalog.english(text)), text)
        self.assertGreater(len(SAID), 25)
        for chinese, english in SAID.items():
            self.assertTrue(HAN.search(chinese) and not HAN.search(english), (chinese, english))
        bare = catalog.model.Page("新的一页", ())
        with mock.patch.object(catalog, "PAGES", (*catalog.PAGES, bare)), self.assertRaisesRegex(generate.CatalogError, "“新的一页”没有写英文"):
            generate.check()

    def test_touch_goes_by_what_is_drawn(self):
        """两种语言的按钮和箭头位置不同：点在画出来的字上、箭头那一格的边上，都要对。"""
        for lang in range(2):
            c = camera({"ui.language": lang, "burst.afc": 1}).open_menu()
            at = {text: (x, x + w) for text, x, _, w in drawn(c)}
            exits = at[say("退出", lang)]
            for x in (*at[say("DISP 说明", lang)], exits[0] - 22):   # 两个按钮之间的空隙从中间分开
                c.tap(x, 28)
                self.assertEqual(c.ui()["view"], HELP)
                c.tap(400, 400)
            c.tap(60, tab_y(PAGES.index("连拍")))
            row = row_of("burst.afc")[1]
            c.tap(LABEL_X, row_y(row))
            arrow = next(x + w // 2 for text, x, _, w in drawn(c) if text == "<")
            for off, want in ((-31, 2), (-25, 1), (25, 0), (31, 1)):    # 箭头那一格宽 56：外面是名称和取值，都是换下一个
                c.tap(arrow + off, row_y(row))
                self.assertEqual(settings(c)["burst.afc"], want, (lang, off))
            for x in (exits[0] - 14, *exits):
                c.tap(x, 28)
                self.assertEqual(c.ui()["view"], OFF)
                c.open_menu()


if __name__ == "__main__":
    unittest.main()
