"""启动：底座里真实的加载器载入我们的单文件。"""
import unittest

from tools import layout
from tests.camera import BACK, DOWN, IMG, MS_PER_COMMAND, RIGHT, Camera, image_bytes, program
from tests.helpers import camera, settings

ERROR = layout.LOADER_TABLE + 10


class Boot(unittest.TestCase):
    def untouched(self, c):
        """相机是原厂行为：没有改动，进设置菜单时走原厂的在线手册。"""
        a, b = image_bytes(), bytes(c.img)
        n = layout.LOADER_TABLE - IMG
        self.assertTrue(a[:0x06F496DC - IMG] == b[:0x06F496DC - IMG] and a[0x06F496E4 - IMG:n] == b[0x06F496E4 - IMG:n])
        self.assertEqual(c.loader("ldr_setup_menu_handler"), 0)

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


if __name__ == "__main__":
    unittest.main()
