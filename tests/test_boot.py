"""启动：底座里真实的加载器载入我们的单文件。"""
import itertools
import struct
import unittest
import zlib

from tools import build, layout, lut
from tests.camera import BACK, DOWN, IMG, MS_PER_COMMAND, RIGHT, Camera, image_bytes, program
from tests.helpers import NO_SETTINGS, Cards, camera, flags, settings, settings_file, texts, turn

FILE, BACKUP, PROGRAM = layout.SETTINGS_FILE, layout.SETTINGS_BACKUP, layout.PROGRAM_FILE
ERROR, DRIVE = layout.LOADER_TABLE + 10, layout.LOADER_TABLE + 11


class Loader(unittest.TestCase):
    def untouched(self, c):
        """相机是原厂行为：没有改动，进设置菜单时走原厂的在线手册。"""
        a, b = image_bytes(), bytes(c.img)
        n = layout.LOADER_TABLE - IMG
        self.assertTrue(a[:0x06F496DC - IMG] == b[:0x06F496DC - IMG] and a[0x06F496E4 - IMG:n] == b[0x06F496E4 - IMG:n])
        self.assertEqual(c.loader("ldr_setup_menu_handler"), 0)


class Boot(Loader):
    def test_program_is_read_in_a_handful_of_commands(self):
        c = Camera().load()
        self.assertTrue(c.loaded())
        self.assertEqual(c.r8(ERROR), 0)
        reads = [r for r in c.reads if r[0] == layout.PROGRAM_FILE]
        self.assertEqual(reads[-1][1:], (0, len(program()), len(program())), "主程序一次读完")
        self.assertLessEqual(c.commands(), 6)
        self.assertLess(c.commands() * MS_PER_COMMAND, 13)

    def test_big_read_refused_falls_back_to_pieces(self):
        c = Camera()
        c.read_limit = 0x8000
        c.load()
        self.assertEqual(c.open_menu().ui()["view"], 1)
        pieces = [r[2] for r in c.reads if r[0] == layout.PROGRAM_FILE and r[2] > 4096]
        self.assertTrue(pieces and max(pieces) <= 0x8000)

    def test_damaged_program_leaves_the_camera_stock(self):
        data = bytearray(program())
        data[layout.SEGMENT + 5000] ^= 1
        c = Camera({layout.PROGRAM_FILE: bytes(data)}).load()
        self.assertEqual(c.r8(ERROR), 0x82)
        self.untouched(c)

    def test_truncated_program_leaves_the_camera_stock(self):
        c = Camera({layout.PROGRAM_FILE: program()[:20000]}).load()
        self.assertEqual(c.r8(ERROR), 0x81)
        self.untouched(c)

    def test_no_card_no_change(self):
        c = Camera(with_program=False).load()
        self.assertFalse(c.loaded())
        self.untouched(c)

    def test_program_on_the_second_card(self):
        c = Camera(with_program=False)
        c.card["B"][layout.PROGRAM_FILE] = program()
        c.load()
        self.assertEqual(c.open_menu().ui()["view"], 1)
        self.assertEqual(c.r8(layout.KEEP_AT + 4), 1, "设置也跟着第二张卡走")

    def test_memory_full_of_rubbish_after_the_battery_was_out(self):
        c = Camera()
        for at in range(layout.BOOT_AT, layout.LOADER_STATE, 4096):
            c.write(at, b"\xA7" * 4096)
        c.load().open_menu()
        self.assertEqual({**c.ui(), "rev": 0}, {**camera({}).open_menu().ui(), "rev": 0})
        c.key(DOWN), c.key(RIGHT), c.key(BACK)
        c.live_view()
        self.assertEqual((settings(c)["video.unlimited"], c.diag("saves"), c.diag("refused_at"), c.bad_handles), (1, 1, 0, 0))

    def test_loads_while_the_stock_gui_draws(self):
        """没有按键时，由绘制任务里的画面交换触发载入。"""
        c = Camera()
        for _ in range(80):
            c.stock_frame()
        self.assertTrue(c.loaded())
        self.assertEqual(c.open_menu().ui()["view"], 1)


def damaged(at: int, bit=1) -> bytes:
    """第 at 个字节错了一位的程序文件。"""
    data = bytearray(program())
    data[at] ^= bit
    return bytes(data)


def longer(extra: int) -> bytes:
    """另一个版本的程序文件：主程序多 extra 字节，别的都对得上。"""
    old, head = program(), [*build.HEAD.unpack_from(program())]
    magic, size = struct.unpack_from("<2I", old, layout.SEGMENT)
    rest = old[layout.SEGMENT + 12:layout.SEGMENT + size] + b"\x5A" * extra
    main = struct.pack("<3I", magic, 12 + len(rest), build._checksum(rest)) + rest
    total = layout.SEGMENT + -(-len(main) // 512) * 512
    start = old[build.HEAD.size:build.HEAD.size + head[4]].replace(struct.pack("<I", len(old)), struct.pack("<I", total))
    head[6] = zlib.crc32(start)
    return (build.HEAD.pack(*head) + start).ljust(layout.SEGMENT, b"\0") + main.ljust(total - layout.SEGMENT, b"\0")


class Retry(Loader):
    """主程序没有读好：这张卡一共读三遍，还不行就用另一张卡上的，设置和 LUT 也跟着从那张读。"""
    ON = {**NO_SETTINGS, "video.hdmi": 1}, {**NO_SETTINGS, "video.cinema": 1}       # 两张卡上各自的设置

    def cards(self, a, b) -> Camera:
        """两张卡上各放什么程序，None 为没有。"""
        c = Camera(with_program=False)
        c.card = {slot: {FILE: settings_file(values), **({PROGRAM: data} if data else {})} for slot, values, data in zip("AB", self.ON, (a, b))}
        return c

    def spoil(self, c, how, times):
        """读主程序的头 times 遍出错。加载器自己每次最多读 2048 字节，不受影响。返回一共读了几遍。"""
        real, tries = c.on_fs_read, [0]

        def read(a):
            _, name, at = c.open_files[a[0]]
            if name != PROGRAM or a[3] <= 2048:
                return real(a)
            tries[0] += a[3] > 0x8000 and not at        # 一遍从要整个文件开始；要不到再分段要的，还是这一遍
            if tries[0] > times:
                return real(a)
            if how == "读不出" or how == "读到一半" and at:
                return 0xA401
            error = real([*a[:3], 0x10000] if how == "读到一半" else a)
            if how == "错一位" and not at:
                c.w8(a[1] + 20000, c.r8(a[1] + 20000) ^ 1)
            return error
        c.on_fs_read = read
        return tries

    def works(self, c, drive, data):
        """用的是这张卡上的程序和设置。"""
        size = struct.unpack_from("<I", data, layout.SEGMENT + 4)[0]
        self.assertTrue(c.read(layout.MAIN_AT, size) == data[layout.SEGMENT:layout.SEGMENT + size])
        self.assertEqual((c.r8(ERROR), c.r8(DRIVE), flags(c)["drive"], settings(c)), (0, drive, drive, self.ON[drive]))
        self.assertEqual(c.open_menu().ui()["view"], 1)

    def test_read_again_when_it_went_wrong(self):
        for how, error in (("读不出", 0x81), ("读到一半", 0x81), ("错一位", 0x82)):
            for times, two in itertools.product(range(8), (False, True)):
                with self.subTest(how=how, times=times, two=two):
                    c, most = self.cards(program(), program() if two else None), 6 if two else 3
                    tries = self.spoil(c, how, times)
                    c.load()
                    self.assertEqual(tries[0], min(times + 1, most))
                    if times < most:
                        self.works(c, times >= 3, program())
                    else:
                        self.assertEqual(c.r8(ERROR), error)
                        self.untouched(c)

    def test_every_pair_of_cards(self):
        """加载器用第一张文件头和启动段都对的卡。主程序先从这张读，不行再用另一张上的，哪怕那张的启动段是坏的。"""
        what = {"好": program(), "别的版本": longer(1000), "主程序坏": damaged(layout.SEGMENT + 5000), "不完整": program()[:20000],
                "启动段坏": damaged(100), "没有": None}
        for pair in itertools.product(what, repeat=2):
            with self.subTest(pair=pair):
                c = self.cards(*(what[kind] for kind in pair)).load()
                starts = [n for n in (0, 1) if pair[n] not in ("启动段坏", "没有")]
                self.assertEqual(c.loaded(), bool(starts))
                use = [n for n in (*starts[:1], *(1 - n for n in starts[:1])) if pair[n] in ("好", "别的版本", "启动段坏")]
                if use:
                    self.works(c, use[0], what[pair[use[0]]])
                    continue
                self.untouched(c)
                if starts:
                    self.assertEqual(c.r8(ERROR), 0x82 if pair[starts[0]] == "主程序坏" else 0x81, "说的是加载器用的那张卡")

    def test_a_damaged_head_is_never_used(self):
        """标志、大小、校验和、入口地址，错哪一位都不能用：入口错了，会跳到别处去执行。
        只有一种例外：大小错成多出一截，多算进去的正好都是文件尾部补齐用的零。那样程序本身没有错。"""
        for bit in range(128):
            field = ("标志", "大小", "校验和", "入口")[bit // 32]
            with self.subTest(field=field, bit=bit % 32):
                data = damaged(layout.SEGMENT + bit // 8, 1 << bit % 8)
                c = self.cards(data, None).load()
                if field == "大小" and not c.r8(ERROR):
                    self.works(c, 0, data)
                    continue
                self.assertEqual(c.r8(ERROR), 0x82)
                self.untouched(c)
                self.works(self.cards(data, program()).load(), 1, program())

    def test_a_file_cut_short(self):
        """文件尾部补齐用的零可以没有，主程序少一个字节也不行。"""
        whole = layout.SEGMENT + struct.unpack_from("<I", program(), layout.SEGMENT + 4)[0]
        for size in (0, 31, 32, 4095, 4096, 4097, 4096 + 15, 4096 + 16, 4096 + 512, whole // 2, whole - 1, whole, len(program())):
            with self.subTest(size=size):
                c = self.cards(program()[:size], None).load()
                self.assertEqual(c.loaded(), size >= build.HEAD.size + build.HEAD.unpack_from(program())[4])
                if size >= whole:
                    self.works(c, 0, program())
                else:
                    self.untouched(c)

    def test_everything_follows_the_card_that_worked(self):
        """改用另一张卡以后，设置和 LUT 从那张读，也存到那张；关机再开还是那张。"""
        c = self.cards(damaged(layout.SEGMENT + 5000), program())
        for n, card in enumerate(c.card.values()):
            card[layout.LUT_FILE] = lut.card_file([(f"L{n}", lut.Lut.unpack(lut.builtin()[n]))])
        cards, before = Cards(c), dict(c.card["A"])
        c.load()
        self.works(c, 1, program())
        self.assertEqual([file for file in cards.read if file[1] != PROGRAM], [("B", FILE), ("B", layout.LUT_FILE)])
        self.assertIn("读取卡槽 2", texts(turn(c, "reload", times=0)))
        c.key(BACK), c.live_view()
        for key in ("video.unlimited", "video.hdmi"):
            turn(c, key).key(BACK)
            c.live_view()
            self.assertEqual((cards.written, c.card["A"], flags(c)["unsaved"]), ([("B", BACKUP), ("B", FILE)], before, 0))
            del cards.written[:]
            c.restart()
            c.live_view()
        again = self.cards(None, c.card["B"][PROGRAM])
        again.card["B"][FILE] = c.card["B"][FILE]
        self.assertEqual(settings(again.load()), {**self.ON[1], "video.unlimited": 1, "video.hdmi": 1})


if __name__ == "__main__":
    unittest.main()
