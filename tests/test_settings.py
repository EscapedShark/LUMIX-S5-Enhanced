"""设置文件：读、写、导入旧配置、断电。"""
import itertools
import unittest

import catalog
from tools import layout
from tests.camera import BACK, DOWN, NEXT, OK, VAR, Camera, PowerCut, program
from tests.helpers import NO_SETTINGS, Cards, camera, choose, flags, old_config, on_card, row_of, settings, settings_file, texts, turn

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
        for says in ("最后一行 end 不能删，没有它，整份都不采用", "先在相机的“控制中心”里选“本机 → 重新读取设置”，再改别的", "只读载入程序的那张卡", "一般是卡槽 1 那张", "没认出来的行不采用，用默认值"):
            self.assertIn(says, text)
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
        for says in ("without it the whole file is ignored", "open ControlCenter on the camera and choose Setup > Reload settings before changing anything else", "Only the card the program was loaded from", "normally the one in slot 1",
                     "is not recognized is skipped, and the default is used"):
            self.assertIn(says, text)
        self.assertEqual(sum(not line.isascii() for line in text.splitlines()), 1, "只有语言那一行有汉字")
        self.assertEqual(settings(Camera({FILE: text.encode()}).load()), {**NO_SETTINGS, "color.lut": 26, "ui.language": 1})

    def test_hand_edited_text_is_tolerated(self):
        text = ("\ufeff# 注释\r\n\r\n  video.unlimited=1\r\nvideo.hdmi   =   1 # 说明\r\nvideo.hdmi2 = 1\r\nvideo.cinema = 9\r\n"
                "video.true24 = 1\r\nvideo.alli = 1\r\nvideo.full60 = 1\r\nvideo.wide48 = 2\r\n"    # 以前有、后来拿掉或并掉的
                "video.unlock = x\r\n= 1\r\nui.theme = 2\r\nvideo.nr3d_off = 1x\r\nend\r\n之后的内容不看")
        c = Camera({FILE: text.encode("utf-8")}).load()
        self.assertEqual(settings(c), {**NO_SETTINGS, "video.unlimited": 1, "video.hdmi": 1, "ui.theme": 2})
        self.assertEqual(c.diag("settings_ignored"), 5, "拿掉的名称不算没认出来")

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


class TwoCards(unittest.TestCase):
    """程序所在的卡写不进：在另一张卡上留一份，说清楚，一直记着还欠它一份。"""
    A, B = [("A", BACKUP), ("A", FILE)], [("B", BACKUP), ("B", FILE)]      # 存一次，依次写这两个文件
    SPARE, NOWHERE = "程序卡写不进，已存到另一张卡", "设置还没有保存到存储卡"

    def changed(self, key="video.hdmi", locked="A", values=None):
        """改了一项，回到取景。返回相机和两张卡的记录。"""
        c = camera(values)
        cards = Cards(c, locked)
        back_to_live_view(turn(c, key))
        return c, cards

    def owed(self, c):
        self.assertTrue(flags(c)["unsaved"] and flags(c)["save_failed"])

    def settled(self, c, card="A"):
        """存好了：卡上的就是现在的设置，之后也不再写。"""
        self.assertFalse(flags(c)["unsaved"] or flags(c)["save_failed"])
        self.assertEqual(on_card(c.card[card]), settings(c))
        saves = c.diag("saves")
        c.tick(60_000), c.raw(up=1)
        self.assertEqual(c.diag("saves"), saves)

    def test_a_copy_on_the_other_card_is_not_called_saved(self):
        c = camera({"video.hdmi": 1})
        before, cards = dict(c.card["A"]), Cards(c, "A")
        choose(c, "save")
        self.assertEqual((texts(c)[0], c.ui()["notice"]), (self.SPARE, 6))
        self.owed(c)
        self.assertEqual((cards.written, on_card(c.card["B"]), c.card["A"]), (self.B, settings(c), before))
        c.run(2300)
        self.assertEqual((texts(c)[0], c.ui()["notice"]), (self.SPARE, 6), "消息到时间了，平时的状态也这么说")
        cards.locked = ""
        c.key(OK)
        self.assertIn("设置已保存", texts(c))
        self.settled(c)

    def test_only_the_program_card_is_tried_again(self):
        """写进另一张卡的那份已经是最新的：每 10 秒只补程序卡，不论过多久，直到写进去。"""
        for missing in (False, True):               # 写保护；拿走了
            with self.subTest(missing=missing):
                c = camera()
                turn(c, "video.hdmi")
                cards, card = Cards(c, "" if missing else "A"), c.card["A"]
                if missing:
                    del c.card["A"]
                back_to_live_view(c)
                for n in range(1, 40):
                    self.assertEqual((c.diag("save_errors"), cards.written), (n, self.B))
                    c.tick(9900), c.raw(up=1)
                    self.assertEqual(c.diag("save_errors"), n, "不到 10 秒不再试")
                    c.tick(200), c.raw(up=1)
                self.owed(c)
                self.assertEqual(on_card(c.card["B"]), settings(c))
                c.card["A"], cards.locked = card, ""
                c.tick(10_100), c.raw(up=1)
                self.assertEqual(cards.written, self.B + self.A)
                self.settled(c)

    def test_a_change_meanwhile_reaches_the_other_card_at_once(self):
        c, cards = self.changed()
        for n, key in enumerate(("video.unlimited", "video.cinema"), 2):
            turn(c, key)
            self.assertIn(self.NOWHERE, texts(c), "刚改的还哪里都没有")
            back_to_live_view(c)
            self.assertEqual((cards.written, on_card(c.card["B"])), (self.B * n, settings(c)))
            self.assertIn(self.SPARE, texts(c.open_menu()))
            back_to_live_view(c)
            self.assertEqual(len(cards.written), 2 * n)
        cards.locked = ""
        c.tick(10_100), c.raw(up=1)
        self.settled(c)

    def test_nowhere_to_write(self):
        """只有一张卡，或者两张都写不进：不能说存到了另一张卡。之后哪张先好，就先写哪张。"""
        for slots in (1, 2):
            with self.subTest(slots=slots):
                c = camera({})
                if slots == 1:
                    del c.card["B"]
                cards = Cards(c, "AB")
                choose(c, "save")
                self.assertEqual((texts(c)[0], c.ui()["notice"]), ("没有保存成功，请检查存储卡", 2))
                c.run(2300)
                self.assertIn(self.NOWHERE, texts(c))
                back_to_live_view(c)
                self.owed(c)
                if slots == 2:
                    cards.locked = "A"
                    c.tick(10_100), c.raw(up=1)
                    self.assertEqual(cards.written, self.B)
                    self.assertIn(self.SPARE, texts(c.open_menu()))
                    back_to_live_view(c)
                cards.locked = ""
                c.tick(10_100), c.raw(up=1)
                self.assertEqual(cards.written[-2:], self.A)
                self.settled(c)

    def test_still_owed_after_the_power_switch(self):
        """关机时也许换过卡：开机后两张都重新试一次，之后还是只补程序卡。"""
        c, cards = self.changed()
        for n in (2, 3):
            c.card["B"] = {}
            c.restart()
            for _ in range(3):
                c.raw(up=1), c.tick(10_100)
                self.assertEqual((cards.written, on_card(c.card["B"])), (self.B * n, settings(c)))
                self.owed(c)
        cards.locked = ""
        c.restart()
        c.raw(up=1)
        self.settled(c)

    def test_restoring_defaults_writes_the_other_card_once(self):
        c, cards = self.changed()
        del cards.written[:]
        choose(c, "reset")
        c.run(500), c.key(OK)
        self.assertEqual((settings(c), cards.written, on_card(c.card["B"])), (NO_SETTINGS, self.B, NO_SETTINGS))
        self.assertIn(self.SPARE, texts(c))

    def test_settings_found_on_the_other_card_are_brought_over(self):
        """程序所在的卡上没有完整的设置，用了另一张上的：回到取景就补一份。不然另一张一拿走，再取电池就全没了。"""
        want = {**NO_SETTINGS, "video.unlimited": 1}
        for (mine, theirs), written in (("AB", self.A), ("BA", self.B)):
            for name, broken in itertools.product((FILE, BACKUP), ({}, {FILE: b"video.hdmi = 1\n"})):      # 没有；没写完
                with self.subTest(program=mine, name=name, broken=broken):
                    c = Camera(with_program=False)
                    c.card[mine], c.card[theirs] = {layout.PROGRAM_FILE: program(), **broken}, {name: settings_file({"video.unlimited": 1})}
                    cards, before = Cards(c), dict(c.card[theirs])
                    self.assertEqual(settings(c.load()), want)
                    self.assertEqual((cards.written, c.card[theirs]), (written, before))
                    self.settled(c, mine)
                    c.card[theirs], again = {}, Camera(with_program=False)
                    again.card = c.card
                    self.assertEqual((settings(again.load()), flags(again)["unsaved"]), (want, 0))
        c = Camera().load()
        self.assertEqual((settings(c), c.diag("saves")), (NO_SETTINGS, 0), "哪里都没有设置，就没有什么可补的")

    def test_pressing_save_writes_the_other_card_again(self):
        """另一张卡也许换过、清空过，程序不知道。用户按了“保存设置”，就不能只凭记着的说已经存在那里。"""
        c, _ = self.changed()
        c.card["B"] = {}
        c.tick(10_100), c.raw(up=1)
        self.assertEqual(c.card["B"], {}, "自动补写只管程序卡")
        choose(c, "save")
        self.assertEqual((on_card(c.card["B"]), texts(c)[0]), (settings(c), self.SPARE))

    def test_reloading_settles_what_was_owed(self):
        """欠着的时候改用了卡上的文件：不再欠，标题栏也不再说没有存好。"""
        c, cards = self.changed(values={"video.unlimited": 1})
        cards.locked = ""
        choose(c, "reload")
        self.assertEqual((settings(c), c.ui()["notice"]), ({**NO_SETTINGS, "video.unlimited": 1}, 4))
        c.run(2300)
        self.assertIn("已生效", texts(c))
        del cards.written[:]
        back_to_live_view(c)
        self.settled(c)
        self.assertEqual(cards.written, [])

    def test_program_on_the_second_card(self):
        """程序从 B 载入时，欠的是 B，A 是“另一张”。"""
        c = Camera(with_program=False)
        c.card["B"][layout.PROGRAM_FILE] = program()
        cards = Cards(c.load(), "B")
        back_to_live_view(turn(c, "video.hdmi"))
        self.assertEqual(cards.written, self.A)
        self.owed(c)
        cards.locked = ""
        c.tick(10_100), c.raw(up=1)
        self.assertEqual(cards.written, self.A + self.B)
        self.settled(c, "B")

    def test_power_lost_while_the_late_copy_is_written(self):
        """补写到一半断电。用电源开关：下次开机接着补。取了电池：程序卡上要么是原来的，要么是补上的，不会是坏的。"""
        before, after, seen = {**NO_SETTINGS, "video.unlimited": 1}, {**NO_SETTINGS, "video.unlimited": 1, "video.hdmi": 1}, set()
        c, cards = self.changed(values=before)
        size = len(c.card["B"][FILE])
        for at in [0, 1, *range(50, 2 * size, 397), size - 1, size, size + 1, 2 * size - 5, 2 * size - 1]:
            c, cards = self.changed(values=before)
            cards.locked = ""
            c.tick(10_100)
            c.cut_after_write = 2 * size + at                   # 另一张卡上已经写过一次
            with self.assertRaises(PowerCut):
                c.raw(up=1)
            got = settings(Camera(dict(c.card["A"])).load())
            self.assertIn(got, (before, after), f"在第 {at} 个字节断电")
            seen.add(got["video.hdmi"])
            c.cut_after_write = None
            c.restart()
            c.raw(up=1)
            self.assertEqual(settings(c), after)
            self.settled(c)
        self.assertEqual(seen, {0, 1})


class Edited(unittest.TestCase):
    """欠着程序所在的卡，它也许正在电脑上：用户改过上面的 S5X.TXT，就不能自动盖掉，要等他选留哪一份。"""
    ASK = "S5X.TXT 改过，请重新读取或保存"
    MINE, EDIT = {**NO_SETTINGS, "video.hdmi": 1, "video.cinema": 1}, {**NO_SETTINGS, "video.unlimited": 1}    # 相机里改的；电脑上改的

    def away(self, slots=2):
        """卡上存着一份，拿走以后在相机里改了一项。返回相机和拿走的卡。"""
        c = camera({"video.hdmi": 1})
        c.card["A"][BACKUP] = c.card["A"][FILE]
        if slots == 1:
            del c.card["B"]
        card = c.card.pop("A")
        back_to_live_view(turn(c, "video.cinema"))
        return c, card

    def back(self, c, card, restart=False):
        """插回来，等到该补写的时候。"""
        c.card["A"] = card
        cards = Cards(c)
        c.restart() if restart else c.tick(10_100)
        c.raw(up=1)
        return cards

    def asked(self, slots=2, restart=False):
        """拿走的卡在电脑上改过，插回来了。"""
        c, card = self.away(slots)
        card[FILE] = settings_file(self.EDIT)
        return c, self.back(c, card, restart), dict(card)

    def settled(self, c):
        self.assertFalse(flags(c)["unsaved"] or flags(c)["save_failed"])
        self.assertEqual(on_card(c.card["A"]), settings(c))

    def test_it_is_left_alone_until_the_user_chooses(self):
        for slots, restart, (choice, want, notice) in itertools.product((1, 2), (False, True), (("reload", self.EDIT, 4), ("save", self.MINE, 1))):
            with self.subTest(slots=slots, restart=restart, choice=choice):
                c, cards, before = self.asked(slots, restart)
                tries, copies = [c.diag("saves"), c.diag("save_errors")], len(cards.written)
                for _ in range(3):
                    self.assertIn(self.ASK, texts(c.open_menu()))
                    back_to_live_view(c)
                    c.tick(10_100), c.raw(up=1)
                self.assertEqual((settings(c), c.card["A"], len(cards.written)), (self.MINE, before, copies))
                self.assertEqual([c.diag("saves"), c.diag("save_errors")], tries, "只是看了一眼，不算写过")
                if slots == 2:
                    self.assertEqual(on_card(c.card["B"]), self.MINE)
                choose(c, choice)
                self.assertEqual((settings(c), c.ui()["notice"]), (want, notice))
                self.settled(c)

    def test_a_change_from_just_before_the_power_switch(self):
        """改了设置，没回到取景就关机，卡拿到电脑上改过再开机：一次也没有存过，同样不能盖掉。"""
        c = turn(camera({"video.hdmi": 1}), "video.cinema")
        c.card["A"][FILE] = edit = settings_file(self.EDIT)
        c.restart()
        self.assertIn("回到取景后自动保存", texts(c.open_menu()), "还没有试过，不必报警")
        back_to_live_view(c)
        self.assertEqual((settings(c), c.card["A"][FILE]), (self.MINE, edit))
        self.assertIn(self.ASK, texts(c.open_menu()))

    def test_a_line_that_is_not_recognized_is_an_edit_too(self):
        """名称拼错了，读出来和原来一样：盖掉它，用户就不知道自己写错了。"""
        c, card = self.away()
        card[FILE] = edit = settings_file({"video.hdmi": 1, "video.cinema2": 1})
        self.back(c, card)
        self.assertEqual((card[FILE], c.diag("settings_ignored")), (edit, 0), "只是看了一眼，没有采用")
        choose(c, "reload")
        self.assertIn("S5X.TXT 有 1 行没认出，用默认值", texts(c))

    def test_what_nobody_edited_is_written_over_without_asking(self):
        ours = {**self.EDIT, "video.hdmi2": 1}                  # 别的版本写的，里面有我们不认识的名称
        for name, files in (("没动过", {FILE: settings_file({"video.hdmi": 1})}), ("没写完", {FILE: b"video.unlimited = 1\n"}), ("没有", {}),
                            ("换了一张以前写过的卡", {FILE: settings_file(ours), BACKUP: settings_file(ours)}),
                            ("改得和现在一样", {FILE: settings_file(self.MINE), BACKUP: settings_file(self.EDIT)})):
            with self.subTest(name):
                c, _ = self.away()
                self.back(c, {layout.PROGRAM_FILE: program(), **files})
                self.assertEqual(settings(c), self.MINE)
                self.settled(c)

    def test_a_file_we_have_read_or_written_is_no_news(self):
        c = camera({"video.hdmi": 1})
        c.card["A"] |= {FILE: settings_file(self.EDIT), BACKUP: settings_file({"video.hdmi": 1})}
        choose(c, "reload")                                     # 电脑上改过，已经用上了
        cards = Cards(c)
        for key, locked, half in (("video.cinema", "A", ()), ("video.hdmi", "", [("A", BACKUP)])):      # 第二次，TXT 是我们自己写的，备份写坏了
            cards.locked, cards.half = locked, half
            back_to_live_view(turn(c, key))
            self.assertTrue(flags(c)["save_failed"])
            cards.locked, cards.half = "", ()
            c.tick(10_100), c.raw(up=1)
            self.settled(c)

    def test_changes_meanwhile_go_to_the_other_card(self):
        c, _, before = self.asked()
        back_to_live_view(turn(c, "video.nr3d_off"))
        self.assertEqual((c.card["A"], on_card(c.card["B"])), (before, {**self.MINE, "video.nr3d_off": 1}))
        self.assertIn(self.ASK, texts(c.open_menu()))

    def test_saving_and_restoring_defaults_need_no_second_question(self):
        """用户已经说了要写。录像中按的，录完也直接写。"""
        for choice, recording in itertools.product(("save", "reset"), (0, 1)):
            with self.subTest(choice=choice, recording=recording):
                c, _, before = self.asked()
                c.w8(VAR["recording"], recording)
                choose(c, choice)
                if choice == "reset":
                    c.run(500), c.key(OK)
                back_to_live_view(c)
                if recording:
                    self.assertEqual(c.card["A"], before)
                    c.w8(VAR["recording"], 0)
                    c.raw(up=1)
                self.assertEqual(settings(c), self.MINE if choice == "save" else NO_SETTINGS)
                self.settled(c)


class Hidden(unittest.TestCase):
    def test_not_saved_comes_before_not_applied(self):
        """选着的 LUT 不在卡上，标题栏平时说“没能生效”，那一行自己也是红的。设置没存好只有标题栏说，要先说。"""
        mine = {"color.on": 1, "color.lut": catalog.color.CARD}
        for slots, said in ((1, "设置还没有保存到存储卡"), (2, "程序卡写不进，已存到另一张卡")):
            with self.subTest(slots=slots):
                c = camera(mine)
                if slots == 1:
                    del c.card["B"]
                self.assertIn("选的 LUT 不在存储卡上", texts(c.open_menu()))
                back_to_live_view(c)
                cards = Cards(c, "A")
                back_to_live_view(turn(c, "video.hdmi"))
                self.assertIn(said, texts(c.open_menu()))
                back_to_live_view(c)
                cards.locked, c.card["A"][FILE] = "", settings_file({**mine, "video.cinema": 1})    # 拿到电脑上改过
                c.tick(10_100), c.raw(up=1)
                self.assertIn(Edited.ASK, texts(c.open_menu()))
                back_to_live_view(c)
                choose(c, "save")
                c.run(2300)
                self.assertIn("选的 LUT 不在存储卡上", texts(c), "存好了，就又说这一句")


class Reload(unittest.TestCase):
    """“重新读取设置”。"""
    def reload(self, files, other=None):
        """先用着一份设置，再把卡上的文件换成 files（None 表示没有），另一张卡上放 other，重新读取。"""
        c = camera({"video.hdmi": 1})
        for card, new in (("A", files), ("B", other or {})):
            c.card[card] = {k: v for k, v in {**c.card[card], **new}.items() if v is not None}
        cards = Cards(c)
        choose(c, "reload")
        return c, cards

    def test_only_the_card_the_program_came_from_is_read(self):
        """它上面没有完整的文件时保持原样，并且说明；另一张卡上有完整的也不去读。"""
        kept, other = {**NO_SETTINGS, "video.hdmi": 1}, {FILE: settings_file({"video.cinema": 1}), BACKUP: settings_file({"video.cinema": 1})}
        for mine in (None, b"video.unlimited = 1\n", b""):      # 没有；忘了 end；空的
            for theirs in ({}, other):
                c, cards = self.reload({FILE: mine, BACKUP: settings_file({"video.unlimited": 1})}, theirs)
                self.assertEqual((settings(c), c.ui()["notice"], texts(c)[0]), (kept, 5, "程序卡上没有完整的 S5X.TXT"), (mine, theirs))
                self.assertEqual([f for f in cards.read if f[1] != layout.LUT_FILE], [("A", FILE), ("A", BACKUP)], "备份只看完不完整")
                self.assertEqual(cards.written, [])
        c, _ = self.reload({FILE: settings_file({"video.unlimited": 1})}, other)
        self.assertEqual((settings(c), c.ui()["notice"]), ({**NO_SETTINGS, "video.unlimited": 1}, 4))

    def test_program_on_the_second_card(self):
        c = Camera({FILE: settings_file({"video.cinema": 1})}, with_program=False)
        c.card["B"] = {layout.PROGRAM_FILE: program(), FILE: settings_file({"video.unlimited": 1})}
        c.load()
        self.assertEqual(settings(c), {**NO_SETTINGS, "video.unlimited": 1})
        c.card["B"][FILE] = settings_file({"video.hdmi": 1})
        choose(c, "reload")
        self.assertEqual((settings(c), c.ui()["notice"]), ({**NO_SETTINGS, "video.hdmi": 1}, 4))
        del c.card["B"][FILE]
        c.key(OK)
        self.assertEqual((settings(c), c.ui()["notice"]), ({**NO_SETTINGS, "video.hdmi": 1}, 5))

    def test_lines_that_are_not_recognized_are_counted_out_loud(self):
        """名称拼错、数值超范围、不是数字：说有几行，那几项用默认值。注释、空行和以前有过的名称不算。"""
        retired = "burst.photo6k", "video.true24", "video.alli", "video.full60", "video.wide48"     # 都在用户的旧文件里出现过
        fine = "# 注释\n\nvideo.unlimited = 1\n" + "".join(f"{key} = {value}\n" for key in {*retired, *catalog.RETIRED} for value in (0, 9, "x"))
        wrong = ("video.hdmi2 = 1", "video.cinema = 9", "video.unlock = x", "video.hdmi =", "video.nr3d_off", "ui.theme = 1x", "=1", "ui.theme = -1", "Video.hdmi = 1", "video.hdmi：1")
        for n in range(len(wrong) + 1):
            text = fine + "\n".join((*wrong[:n], "end\n"))
            c, cards = self.reload({FILE: text.encode()})
            self.assertEqual((settings(c), c.diag("settings_ignored")), ({**NO_SETTINGS, "video.unlimited": 1}, n))
            notice, said = (9, f"S5X.TXT 有 {n} 行没认出，用默认值") if n else (4, "已重新读取设置")
            self.assertEqual(c.ui()["notice"], notice)
            self.assertIn(said, texts(c))
            back_to_live_view(c)
            self.assertEqual((cards.written, c.card["A"][FILE]), ([], text.encode()), "用户还要回去改，不能被我们重写")

    def test_more_lines_than_the_title_can_count(self):
        c, _ = self.reload({FILE: b"video.hdmi2 = 1\n" * 300 + b"end\n"})
        self.assertIn("S5X.TXT 有 255 行没认出，用默认值", texts(c))
        self.assertEqual(c.diag("settings_ignored"), 300)

    def test_a_file_corrected_afterwards_is_not_complained_about(self):
        c, _ = self.reload({FILE: b"video.hdmi2 = 1\nend\n"})
        self.assertIn("S5X.TXT 有 1 行没认出，用默认值", texts(c))
        c.card["A"][FILE] = settings_file({"video.hdmi": 1})
        c.key(OK)
        self.assertEqual((settings(c), c.ui()["notice"], c.diag("settings_ignored")), ({**NO_SETTINGS, "video.hdmi": 1}, 4, 0))
        self.assertIn("已重新读取设置", texts(c))


class WrongLines(unittest.TestCase):
    """在电脑上改完文件，没有“重新读取”，直接取了电池。"""
    TEXT = b"video.hdmi = 1\nvideo.cinema2 = 1\nend\n"

    def test_the_first_menu_says_so_once(self):
        for text, n in ((self.TEXT, 1), (b"nothing = 1\n" * 300 + b"end\n", 255), (settings_file({"video.hdmi": 1}), 0)):
            c = Camera({FILE: text, BACKUP: text}).load()
            said = f"S5X.TXT 有 {n} 行没认出，用默认值" in texts(c.open_menu())
            self.assertEqual((said, c.ui()["notice"]), (n > 0, 9 if n else 0))
            back_to_live_view(c)
            c.restart()
            c.open_menu()
            self.assertEqual(c.ui()["notice"], 0, "说过就不再说")

    def test_there_is_time_to_read_it(self):
        """只说这一次，比别的短消息多留一会儿。"""
        c = Camera({FILE: self.TEXT, BACKUP: self.TEXT}).load().open_menu()
        said = "S5X.TXT 有 1 行没认出，用默认值"
        c.run(5500)
        self.assertIn(said, texts(c))
        c.run(700)
        self.assertNotIn(said, texts(c))

    def test_the_file_is_left_alone_until_something_is_changed(self):
        """写错的那行还在文件里，用户可以回去改；这时按“重新读取设置”也说得出有几行。"""
        c = Camera({FILE: self.TEXT, BACKUP: settings_file({})}).load()
        for _ in range(3):
            c.tick(10_100), c.raw(up=1)
        self.assertEqual(c.card["A"][FILE], self.TEXT)
        choose(c, "reload")
        self.assertIn("S5X.TXT 有 1 行没认出，用默认值", texts(c))


class BeforeTheBatteryComesOut(unittest.TestCase):
    def test_pressing_save_is_enough_whatever_card_went_in(self):
        """换过卡，或者卡拿出去的时候改过设置，取电池以前按一次“保存设置”就行：插进来的卡上有什么、有几张卡、关没关过机，都一样。"""
        old, want = settings_file({"video.menu": 2}), {**NO_SETTINGS, "video.unlimited": 1, "video.hdmi": 1}
        for slots, new, restart in itertools.product((1, 2), (None, {}, {FILE: old, BACKUP: old}, {FILE: old}), (True, False)):
            with self.subTest(slots=slots, new=new, restart=restart):
                c = camera({"video.unlimited": 1})
                card = c.card.pop("A")
                if slots == 1:
                    del c.card["B"]
                back_to_live_view(turn(c, "video.hdmi"))
                c.card["A"] = card if new is None else {layout.PROGRAM_FILE: program(), **new}
                if restart:
                    c.restart()
                choose(c, "save")
                self.assertIn("设置已保存", texts(c))
                again = Camera(with_program=False)
                again.card = {"A": {}, "B": {}, **c.card}
                self.assertEqual(settings(again.load()), want)


    def test_two_cards_do_not_go_back_if_save_comes_first(self):
        """README 的规矩：两张卡一起用，取电池、拿出卡之前先按一次“保存设置”。格式化过、换过、拿出去一张、又插回来，取过电池都还是最后那份。"""
        def ours(menu): return {layout.PROGRAM_FILE: program(), FILE: settings_file({"video.menu": menu}), BACKUP: settings_file({"video.menu": menu})}

        def battery(cards, want=None):
            c = Camera(with_program=False)
            c.card = cards
            back_to_live_view(c.load())
            if want:
                self.assertEqual(settings(c), want)
            return c

        def save(c):
            back_to_live_view(choose(c, "save"))
            return settings(c)
        c = battery({"A": ours(0), "B": ours(2)})
        back_to_live_view(turn(c, "video.hdmi"))
        want, first = settings(c), c.card["A"]
        c = battery({"A": {}, "B": c.card["B"]})                # 忘了按：卡槽 1 的卡不在，用的是另一张上旧的
        self.assertNotEqual(settings(c), want)
        c.card["A"] = first
        c = battery(c.card, want)                               # 不要按，插回去再取一次电池，就回来了
        want = save(c)
        c = battery({"A": {}, "B": c.card["B"]}, want)          # 按过再拿出去
        back_to_live_view(turn(c, "color.on"))
        c.card["A"] = first                                     # 插回来，按过再取电池
        want = save(c)
        c = battery(c.card, want)
        for other in ({}, ours(3)):                             # 在相机里格式化过；换过一张
            c.card["A"] = other
            back_to_live_view(turn(c, "video.unlimited"))
            want = save(c)
            c = battery(c.card, want)


class EveryProgramCard(unittest.TestCase):
    """下次从哪张卡载入，要看那时候哪张上有程序：卡槽 1 的换过、在相机里格式化过，或者才插回来。"""
    OLD = settings_file({"video.menu": 2})

    def test_what_the_user_saved_is_what_the_next_battery_loads(self):
        def ours(): return {layout.PROGRAM_FILE: program(), FILE: self.OLD, BACKUP: self.OLD}
        for (first, later), choice, recording in itertools.product(((ours, dict), (dict, ours), (ours, ours)), ("save", "reset"), (0, 1)):
            with self.subTest(first=first.__name__, later=later.__name__, choice=choice, recording=recording):
                c = Camera(with_program=False)
                c.card = {"A": first(), "B": ours()}
                c.load()
                c.card["A"] = later()
                back_to_live_view(turn(c, "video.hdmi"))
                c.w8(VAR["recording"], recording)
                choose(c, choice)
                if choice == "reset":
                    c.run(500), c.key(OK)
                back_to_live_view(c)
                c.w8(VAR["recording"], 0)
                c.raw(up=1)
                again = Camera(with_program=False)
                again.card = c.card
                self.assertEqual(settings(again.load()), {**NO_SETTINGS, "video.menu": 2, "video.hdmi": 1} if choice == "save" else NO_SETTINGS)

    def test_the_other_card_that_cannot_be_written_is_mentioned(self):
        """卡槽 1 的卡取电池时不在，后来插回来，却写不进：下次从它载入，用的还是旧的，不能只说已经存好。关机去看过它，开机还要接着说，直到再存一次。"""
        said = "另一张卡写不进，请检查后再保存"
        def ours(): return {layout.PROGRAM_FILE: program(), FILE: self.OLD, BACKUP: self.OLD}
        for choice, recording, (locked, half) in itertools.product(("save", "reset"), (0, 1), (("A", ()), ("", [("A", BACKUP)]), ("", [("A", FILE)]))):
            with self.subTest(choice=choice, recording=recording, locked=locked, half=half):
                c = Camera(with_program=False)
                c.card = {"A": {}, "B": ours()}
                c.load()
                c.card["A"] = ours()
                cards = Cards(c, locked, half)
                c.w8(VAR["recording"], recording)
                choose(c, choice)
                if choice == "reset":
                    c.run(500), c.key(OK)
                elif not recording:
                    self.assertIn(said, texts(c), "按下去当场就说，不能先说“设置已保存”")
                back_to_live_view(c)
                c.w8(VAR["recording"], 0)
                c.raw(up=1)
                self.assertEqual((on_card(c.card["B"]), flags(c)["unsaved"]), (settings(c), 0))
                tries = len(cards.written)
                for step in (lambda: c.tick(10_100), c.restart):
                    self.assertIn(said, texts(c.open_menu()))
                    back_to_live_view(c)
                    step(), c.raw(up=1)
                self.assertIn(said, texts(c.open_menu()))
                self.assertEqual(len(cards.written), tries, "不自动补")
                back_to_live_view(c)
                back_to_live_view(turn(c, "burst.afc"))
                self.assertEqual(on_card(c.card["B"]), settings(c))
                self.assertIn(said, texts(c.open_menu()), "平时自动存的不写另一张，它还是旧的")
                cards.locked, cards.half = "", ()
                back_to_live_view(c)
                choose(c, "save")
                self.assertIn("设置已保存", texts(c))
                c.run(2300)
                self.assertNotIn(said, texts(c))
                self.assertEqual(on_card(c.card["A"]), settings(c))

    def test_the_reminder_outlives_a_change_and_a_failure(self):
        """提醒过以后又改了一项，没回到取景就关机；或者程序卡也有一次写不进：另一张上还是旧的，就还要提醒。"""
        said = "另一张卡写不进，请检查后再保存"
        for away in (False, True):
            with self.subTest(away=away):
                c = camera({})
                c.card["B"] = {layout.PROGRAM_FILE: program(), FILE: self.OLD}
                cards = Cards(c, "B")
                choose(c, "save")
                turn(c, "video.hdmi")
                if away:                                        # 程序卡拿走了一阵
                    card = c.card.pop("A")
                    back_to_live_view(c)
                    c.card["A"] = card
                    c.tick(10_100)
                else:
                    c.tick(1000), c.restart()
                    self.assertIn(said, texts(c.open_menu()), "还没有回到取景存过，也要提醒")
                    back_to_live_view(c)
                c.raw(up=1)
                self.assertEqual((on_card(c.card["A"]), flags(c)["unsaved"]), (settings(c), 0))
                self.assertIn(said, texts(c.open_menu()))
                back_to_live_view(c)
                cards.locked = ""
                choose(c, "save")
                c.run(2300)
                self.assertNotIn(said, texts(c))

    def test_the_reminder_goes_when_it_is_no_longer_true(self):
        """后来写进了那张（程序卡拿走时，在它上面留了一份），或者改用了文件里的：不再提醒，以后也不会又冒出来。"""
        said = "另一张卡写不进，请检查后再保存"
        for written in (True, False):
            with self.subTest(written=written):
                c = camera({})
                c.card["B"] = {layout.PROGRAM_FILE: program(), FILE: self.OLD}
                cards = Cards(c, "B")
                choose(c, "save")
                cards.locked = ""
                if written:
                    card = c.card.pop("A")
                    back_to_live_view(turn(c, "video.hdmi"))
                    self.assertEqual(on_card(c.card["B"]), settings(c))
                    c.card["A"] = card
                    c.tick(10_100), c.raw(up=1)
                else:
                    choose(c, "reload")
                    back_to_live_view(turn(c, "video.hdmi"))
                for again in (lambda: None, c.restart):
                    again(), c.raw(up=1)
                    self.assertNotIn(said, texts(c.open_menu()))
                    back_to_live_view(c)

    def test_after_the_reminder_an_edited_file_is_still_left_alone(self):
        """提醒的是另一张，用户拿去电脑上看的可能是两张：程序卡上的文件改过，自动保存也不盖掉。改用它以后，也不再提醒。"""
        c = camera({})
        c.card["B"] = {layout.PROGRAM_FILE: program(), FILE: self.OLD}
        Cards(c, "B")
        choose(c, "save")
        c.card["A"][FILE] = edit = settings_file({"video.cinema": 1})
        c.tick(1000), c.restart()
        back_to_live_view(turn(c, "video.hdmi"))
        self.assertEqual(c.card["A"][FILE], edit)
        self.assertIn(Edited.ASK, texts(c.open_menu()))
        choose(c, "save")
        c.run(2300)
        self.assertIn("另一张卡写不进，请检查后再保存", texts(c))
        choose(c, "reload")
        c.run(2300)
        self.assertNotIn("另一张卡写不进，请检查后再保存", texts(c))

    def test_reloading_takes_back_the_save(self):
        """按了“保存设置”，还没有写成（正在录像，或者程序卡写不进），又改用了文件里的：那次保存到此为止，以后自动存的还是只写程序所在的那张。"""
        for recording, locked in ((1, ""), (0, "A")):
            with self.subTest(recording=recording):
                c = camera({"video.unlimited": 1})
                c.card["B"] = {layout.PROGRAM_FILE: program(), FILE: self.OLD}
                cards = Cards(c, locked)
                c.w8(VAR["recording"], recording)
                choose(c, "save")
                c.w8(VAR["recording"], 0)
                cards.locked = ""
                choose(c, "reload")
                del cards.written[:]
                back_to_live_view(turn(c, "video.hdmi"))
                self.assertEqual(cards.written, TwoCards.A)

    def test_other_cards_and_automatic_saves_are_left_alone(self):
        """另一张上没有程序的不写；回到取景自动存的，还是只写程序所在的那张。"""
        for theirs, saved in (({}, {}), ({layout.PROGRAM_FILE: program()}, None)):
            c = camera({})
            c.card["B"] = dict(theirs)
            cards = Cards(c)
            back_to_live_view(turn(c, "video.hdmi"))
            self.assertEqual((cards.written, c.card["B"]), (TwoCards.A, theirs))
            choose(c, "save")
            back_to_live_view(c)
            back_to_live_view(turn(c, "video.cinema"))
            self.assertEqual(cards.written, TwoCards.A * 2 + (TwoCards.B if theirs else []) + TwoCards.A)


class Recording(unittest.TestCase):
    """正在录像：一次也不碰存储卡，录完再补。"""
    def start(self, values=None):
        c = camera(values)
        cards = Cards(c)
        c.w8(VAR["recording"], 1)
        return c, cards

    def untouched(self, c, cards):
        self.assertEqual((cards.read, cards.written, c.diag("saves")), ([], [], 0))

    def test_save_is_kept_for_afterwards_even_if_nothing_changed(self):
        c, cards = self.start()
        self.assertNotIn(FILE, c.card["A"])
        choose(c, "save")
        self.assertEqual((texts(c)[1], c.ui()["notice"]), ("录完会自动保存", 7))
        self.assertTrue(flags(c)["unsaved"])
        c.run(2300)
        self.assertEqual((texts(c)[1], c.ui()["notice"]), ("录完会自动保存", 7), "消息到时间了，平时的状态也这么说")
        back_to_live_view(c)
        self.untouched(c, cards)
        c.open_menu()
        c.w8(VAR["recording"], 0)
        c.run(200)
        self.assertIn("回到取景后自动保存", texts(c), "录完了，不用按键就换过来")
        self.untouched(c, cards)
        back_to_live_view(c)
        self.assertEqual((c.diag("saves"), on_card(c.card["A"]), flags(c)["unsaved"]), (1, NO_SETTINGS, 0))
        c.raw(up=1)
        self.assertEqual(c.diag("saves"), 1)

    def test_an_earlier_failure_does_not_show_through(self):
        """先前没写进去，录像中按了“保存设置”：消息到时间以后，说的还是录完会存。"""
        for locked in ("A", "AB"):                          # 存到了另一张；哪张都没写进
            with self.subTest(locked=locked):
                c = camera()
                cards = Cards(c, locked)
                back_to_live_view(turn(c, "video.hdmi"))
                self.assertTrue(flags(c)["save_failed"])
                c.w8(VAR["recording"], 1)
                choose(c, "save")
                for _ in range(2):
                    self.assertEqual(texts(c)[1], "录完会自动保存")
                    c.run(2300)
                cards.locked = ""
                c.w8(VAR["recording"], 0)
                back_to_live_view(c)
                self.assertEqual((on_card(c.card["A"]), flags(c)["unsaved"], flags(c)["save_failed"]), (settings(c), 0, 0))

    def test_the_title_does_not_depend_on_when_it_was_drawn(self):
        """改了设置，菜单开着时才开始录像：没有按键，画面不会重画。碰巧重画了，说的也要是同一句话。"""
        c = turn(camera(), "video.hdmi")
        c.run(2300)
        for recording in (1, 0):
            c.w8(VAR["recording"], recording)
            c.run(200)
            before = c.screen()
            c.stock_frame()
            self.assertTrue(c.screen() == before, texts(c)[1])

    def test_reload_waits_until_it_has_stopped(self):
        c, cards = self.start({"video.hdmi": 1})
        c.card["A"][FILE] = settings_file({"video.unlimited": 1})
        choose(c, "reload")
        self.assertEqual((texts(c)[1], c.ui()["notice"], settings(c)), ("正在录像，停止后再读取", 8, {**NO_SETTINGS, "video.hdmi": 1}))
        self.untouched(c, cards)
        self.assertFalse(flags(c)["unsaved"], "没有读，也没有改")
        c.w8(VAR["recording"], 0)
        c.key(OK)
        self.assertEqual((c.ui()["notice"], settings(c)), (4, {**NO_SETTINGS, "video.unlimited": 1}))

    def test_restoring_defaults_writes_afterwards(self):
        c, cards = self.start({"video.hdmi": 1})
        on = c.diag("groups_on")
        choose(c, "reset")
        c.run(500), c.key(OK)
        self.assertEqual((c.ui()["notice"], settings(c), c.diag("groups_on")), (3, NO_SETTINGS, on))
        back_to_live_view(c)
        self.untouched(c, cards)
        c.w8(VAR["recording"], 0)
        c.raw(up=1)
        self.assertEqual((on_card(c.card["A"]), flags(c)["unsaved"], c.diag("groups_on")), (NO_SETTINGS, 0, (0, 0)))

    def test_everything_works_again_once_it_has_stopped(self):
        """菜单一直开着，录像停了，再按就照常读写。"""
        c, cards = self.start({"video.hdmi": 1})
        choose(c, "save")
        c.w8(VAR["recording"], 0)
        c.key(OK)
        self.assertEqual((c.ui()["notice"], cards.written, flags(c)["unsaved"]), (1, [("A", BACKUP), ("A", FILE)], 0))
        choose(c, "reset")
        c.run(500), c.key(OK)
        self.assertEqual((settings(c), on_card(c.card["A"])), (NO_SETTINGS, NO_SETTINGS))


class Import(unittest.TestCase):
    def test_old_configuration_is_taken_over_once(self):
        old = old_config(x08=1, x09=0xFF, x0A=0x11, x0B=1, x0C=1, x0D=1, x0E=1, x0F=1, x10=1, x12=2, x13=1, x14=0, x15=1,
                         x1B=0x32, x32=2, x41=1, x43=1, x72=3, x7A=0x11, x7B=1)
        c = Camera({OLD: old}).load()
        self.assertEqual(settings(c), {"video.unlock": 1, "video.unlimited": 1, "video.hevc_rate": 0, "video.hdmi": 1,
                                       "video.cinema": 0, "video.nr3d_off": 1, "focus.face": 0, "focus.log": 0, "video.menu": 3, "burst.dial2": 1, "burst.electronic": 2,
                                       "burst.afc": 1, "view.hz120": 1, "card.fast_playback": 1, "card.format_guard": 1,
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


class Halfway(unittest.TestCase):
    """卡写到一半出错：上面总要留着一份完整的。"""
    def torn(self, values=None, slot="A"):
        """备份写成了，TXT 只写了一半。slot 为 B：程序所在的卡写不进，写的是另一张。"""
        c = camera(values)
        cards = Cards(c, "A" if slot == "B" else "", [(slot, FILE)])
        back_to_live_view(turn(c, "video.hdmi"))
        self.assertEqual(on_card({BACKUP: c.card[slot][BACKUP]}), settings(c))
        self.assertIsNone(on_card({FILE: c.card[slot][FILE]}))
        return c, cards

    def test_the_only_whole_file_is_left_alone(self):
        """之后每一次都写到一半出错：不管隔了多久、又改了什么、自己按了保存，还是关过机，都不去动那份备份。"""
        def wait(c): c.tick(10_100), c.raw(up=1)
        def change(c): back_to_live_view(turn(c, "video.cinema"))
        def press(c): back_to_live_view(choose(c, "save"))
        def power(c): c.restart(), c.raw(up=1)
        for slot, steps in (("A", (wait, change, press, power, wait)), ("A", (press, wait)), ("B", (change, press, power))):
            c, cards = self.torn(slot=slot)
            want, cards.half = settings(c), [(slot, BACKUP), (slot, FILE)]
            for step in steps:
                step(c)
                self.assertEqual(on_card(c.card[slot]), want, (slot, step.__name__))
            cards.locked, cards.half = "", ()
            wait(c)
            self.assertEqual((on_card(c.card["A"]), flags(c)["unsaved"]), (settings(c), 0))
            change(c)
            self.assertEqual(c.card["A"][FILE], c.card["A"][BACKUP], "好了以后，照旧两份都写")

    def test_neither_is_the_backup_that_was_loaded(self):
        """取过电池，TXT 不完整，用的是备份：第一次保存就在一半出错，备份还要在。另一张卡上的也一样。"""
        for slot in "AB":
            c = Camera()
            c.card[slot] |= {FILE: b"video.unlimited = 1\n", BACKUP: settings_file({"video.hdmi": 1})}
            Cards(c, locked="A" if slot == "B" else "", half=[(slot, BACKUP), (slot, FILE)])
            c.load()                                        # 松开按键的时候就要补写
            self.assertTrue(flags(c)["save_failed"])
            self.assertEqual(on_card(c.card[slot]), {**NO_SETTINGS, "video.hdmi": 1}, slot)

    def test_neither_is_the_backup_after_a_failed_reload(self):
        """改文件时忘了写 end，重新读取说不完整，接着按“保存设置”：第一次写就在一半出错，备份还要在。"""
        c = camera({"video.hdmi": 1})
        c.card["A"] |= {BACKUP: c.card["A"][FILE], FILE: b"video.unlimited = 1\n"}
        choose(c, "reload")
        Cards(c, half=[("A", BACKUP), ("A", FILE)])
        c.key(BACK)
        choose(c, "save")
        self.assertTrue(flags(c)["save_failed"])
        self.assertEqual(on_card(c.card["A"]), {**NO_SETTINGS, "video.hdmi": 1})

    def test_nor_a_backup_that_cannot_be_read_right_now(self):
        """接触不良：写以前看的时候，备份正好读不出来，接着写又在一半出错。先前看到过只剩它完整，它就还要在。"""
        for before, how in itertools.product(("写到一半", "取过电池", "重新读取"), ("打不开", "读出错")):
            with self.subTest(before=before, how=how):
                if before == "写到一半":
                    c, cards = self.torn()
                elif before == "取过电池":
                    c = Camera({FILE: b"", BACKUP: settings_file({"video.hdmi": 1})})
                    cards = Cards(c, "A")                       # 一载入就要补写，先让它写不进
                    c.load()
                else:
                    c = camera({"video.hdmi": 1})
                    c.card["A"] |= {BACKUP: c.card["A"][FILE], FILE: b"video.unlimited = 1\n"}
                    cards = Cards(choose(c, "reload"))
                    c.key(BACK)
                cards.locked, cards.half = "", [("A", BACKUP), ("A", FILE)]
                if how == "打不开":
                    c.on_fs_open = lambda a: 0xA40C if (c.text(a[2]), a[3] & 0xFFFF) == (BACKUP, 1) else cards.open(a)
                else:
                    c.on_fs_read = lambda a: 0xA401 if c.open_files[a[0]][1] == BACKUP else Camera.on_fs_read(c, a)
                choose(c, "save")
                self.assertTrue(flags(c)["save_failed"])
                self.assertEqual(on_card(c.card["A"]), {**NO_SETTINGS, "video.hdmi": 1})

    def test_only_what_is_on_the_card_now_counts(self):
        """插着的卡也许换过，卡槽 2 的载入时没有看过：以前的事不算数。原来有一份完整的，写到一半出错以后还有。"""
        whole, torn = settings_file({"video.hdmi": 1}), b"video.hdmi = 1\n"
        for slot, files, reload in itertools.product("AB", ({FILE: whole}, {FILE: whole, BACKUP: torn}, {FILE: torn, BACKUP: whole}), (False, True)):
            with self.subTest(slot=slot, files=files, reload=reload):
                c = camera({"video.unlimited": 1})
                if reload:                                      # 原来那张在电脑上改坏了，没有读成
                    c.card["A"] |= {BACKUP: c.card["A"][FILE], FILE: torn}
                    back_to_live_view(choose(c, "reload"))
                c.card[slot] = {layout.PROGRAM_FILE: program(), **files}
                Cards(c, half=[(slot, BACKUP), (slot, FILE)])
                choose(c, "save")
                self.assertTrue(flags(c)["save_failed"])
                self.assertEqual(on_card(c.card[slot]), {**NO_SETTINGS, "video.hdmi": 1})

    def test_a_whole_txt_is_not_torn_any_more(self):
        """只有 TXT、没有备份的卡：重新读取过，或者补写前看过，知道它是完整的，就又从备份写起。"""
        for reload in (True, False):
            with self.subTest(reload=reload):
                c, cards = self.torn({"video.unlimited": 1})
                c.card["A"] = {layout.PROGRAM_FILE: program(), FILE: settings_file({"video.unlimited": 1})}
                if reload:
                    choose(c, "reload")
                    back_to_live_view(turn(c, "video.cinema"))
                else:
                    c.tick(10_100), c.raw(up=1)
                self.assertTrue(flags(c)["save_failed"])
                self.assertEqual(on_card(c.card["A"]), settings(c))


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
