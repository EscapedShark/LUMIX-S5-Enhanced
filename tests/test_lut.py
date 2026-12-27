"""LUT：换算是否准确；钩子是否只改该改的；最后写进硬件寄存器的是不是我们要的。
准备参数和写寄存器的都是真实的原厂代码，只有寄存器由模型扮演。"""
import functools
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from PIL import Image
from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_WRITE
from unicorn.arm_const import UC_ARM_REG_C1_C0_2, UC_ARM_REG_FPEXC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2

import catalog
from tests import camera as model, helpers
from tests.camera import ALIAS, BACK, DOWN, LEFT, OK, RIGHT, SCRATCH, UP, VAR, Camera, info
from tests.helpers import effect, settings, texts, turn
from tests.test_tether import ROLLING, S5
from tools import base, layout, lut, lut_check, stock, thumb, toolchain

STAGE = 0x065251C0
PHOTO, VIEW = 0, 1
SITE = 0x06753920, 0x0651E8DA                       # 拍照、取景和录像
ASKING, OPENING, OPEN, SELECT = 0x066BA308, 0x0663D32A, 0x066BDDF4, 0xE7     # Fn 键：原厂问这一项能不能用时看格调；要打开它的列表时；打开列表的函数；“LUT选择”的编号
IS_VLOG = 0x066B7BD8, 0x066B9458                    # 原厂判断格调是不是 V-Log 的代码在这一段的末尾，收尾和前面的函数共用
BUILD = 0x06753570, 0x0651E720                      # 准备全部图像参数的原厂函数
SIZE, AT = (0x3088, 0x210C), (0x24F0, 0x1570)       # 它们的输出有多长；这一级在哪里
LOAD = 0x06514888, 0x06514418                       # 把这一级写进寄存器的原厂函数
COPY, MOVE, CLEAR = 0x066C259C, 0x066C22B4, 0x066C261C
SETTINGS, OUT, CUSTOM = 0x0B700000, 0x0B710000, 0x0B720000
REGISTERS = 0x7C180000, 0x20000
V_LOG, HLG, MONO, NO_FILTER, BYTES = 0x0A, (0x0C, 0x11, 0x17), 3, 0x16, 16 + 4 * lut.NODES + 8
NUMBERS = [item.number for item in catalog.LUTS]    # 内置的编号，按菜单里的次序
CARD = catalog.color.CARD                           # “卡上 1”的编号
STYLE = {n: V_LOG if item.vlog else 0 for n, item in enumerate(catalog.LUTS)}
RESTORE = next(item.number for item in catalog.LUTS if item.vlog)      # “V-Log 还原”
LAST = NUMBERS[-1]                                  # 最后一个内置的，也是给 V-Log 用的
ON = {"color.on": 1}
FOOT = 574                                          # 后屏上，底部那行提示从哪里开始


def camera(values=None, *args, **kw):
    """写了用哪个 LUT，又没有特别说明的，开关都是打开的。"""
    return helpers.camera({**ON, **values} if values and "color.lut" in values else values, *args, **kw)


def record(n: int) -> lut.Lut:
    """菜单里第 n 个内置 LUT 换算好的数据，从 0 数起。"""
    step = 4 + lut.RECORD.size
    return lut.Lut.unpack(lut.STORE.read_bytes()[n * step + 4:(n + 1) * step])


def place(number: int, lang=0) -> str:
    """屏幕下方写的“哪一组、第几个/共几个”。"""
    return next(f"{catalog.english(name) if lang else name} {at}/{len(group)}" for name, group in catalog.SERIES for at, x in enumerate(group, 1) if x.number == number)


def cube(look, n=17, title="") -> str:
    rows = [look((r / (n - 1), g / (n - 1), b / (n - 1))) for b in range(n) for g in range(n) for r in range(n)]
    return f"TITLE \"{title}\"\nLUT_3D_SIZE {n}\n" + "".join("%.6f %.6f %.6f\n" % tuple(c) for c in rows)


def same(c): return c
def warm(c): return min(1, c[0] * 1.06), c[1], c[2] * 0.9
def strong(c):
    """去掉大半饱和度，提亮中间调。"""
    y = 0.3 * c[0] + 0.6 * c[1] + 0.1 * c[2]
    return tuple((y + 0.3 * (x - y)) ** 0.6 for x in c)


def frame(which, style=0, creative=NO_FILTER, **more) -> bytes:
    """原厂交给图像参数总控的那份设置，只填用得到的。"""
    p = bytearray(0x300)
    p[0], p[8], p[9], p[0xB], p[0x28] = 1 - which, style, style in (0xA, 0xB), style, creative
    struct.pack_into("<I", p, 4, 2 - which)
    p[0x0C:0x13] = bytes([10] * 7)
    struct.pack_into("<I", p, 0x2B0, 0x15)
    for at in (0x24A, 0x24C, 0x24E, 0x250):
        struct.pack_into("<H", p, at, 0x100)
    for k, v in more.items():
        p[int(k[1:], 16)] = v
    return bytes(p)


class Convert(unittest.TestCase):
    def test_reads_what_other_programs_write(self):
        plain = lut.parse(cube(warm, 5))
        messy = "\ufeff# 注释\r\nTITLE \"x\"\r\n\r\nLUT_3D_SIZE 5\r\nDOMAIN_MIN 0 0 0\r\nDOMAIN_MAX 1.0 1.0 1.0\r\n" + "".join(
            "  %g\t%g %g  # 点\r\n" % c for c in plain.data)
        self.assertEqual(lut.parse(messy).size, 5)
        for a, b in zip(lut.parse(messy).data, plain.data):
            for x, y in zip(a, b):
                self.assertAlmostEqual(x, y, 5)
        wide = lut.parse(cube(lambda c: c, 3).replace("LUT_3D_SIZE 3", "LUT_3D_SIZE 3\nLUT_3D_INPUT_RANGE 0.25 0.75"))
        self.assertEqual([round(v, 6) for v in wide.at((0.5, 0.25, 1.0))], [0.5, 0.0, 1.0])

    def test_refuses_what_it_cannot_use(self):
        good = cube(same, 3)
        for text, why in (("", "不是完整的"), (good + "0 0 0\n", "不是完整的"), (good.rsplit("\n", 2)[0], "不是完整的"), ("LUT_1D_SIZE 2\n0 0 0\n1 1 1\n", "一维"),
                          (good.replace("0.500000", "0.5x", 1), "看不懂"), (good.replace("0.500000", "nan", 1), "看不懂|不是完整的"), (good + "DOMAIN_MAX 0 1 1\n", "范围"), (good + "DOMAIN_MAX nan 1 1\n", "范围"),
                          (good + "DOMAIN_MAX 1e309 1 1\n", "范围"), (good + "LUT_3D_INPUT_RANGE -inf 1\n", "范围")):
            with self.assertRaisesRegex(lut.LutError, why):
                lut.parse(text)

    def test_nodes_and_fields_match_the_stock_tables(self):
        """用原厂自己的表核对点位次序、字段位置和两种含义：编号 1 是绝对值，除了灰色旁边 5 个点都是原色；0x12 是全零的差值表。"""
        def words(number):
            table = stock.u32(0x06FD0850 + 12 * number + 4)
            out = []
            for bank, count in enumerate(lut.BANKS):
                self.assertEqual(stock.u16(table + 12 * bank), count)
                high, low = stock.u32(table + 12 * bank + 4), stock.u32(table + 12 * bank + 8)
                out += [(stock.image()[high + i - stock.BASE] & 63) << 12 | stock.u16(low + 2 * i) for i in range(count)]
            return stock.u32(0x06FD0850 + 12 * number + 8) & 0xFF, out
        order = [stock.u16(lut.ORDER_AT + 250 * bank + 2 * i) for bank, count in enumerate(lut.BANKS) for i in range(count)]
        self.assertEqual([(y * 9 + b) * 9 + r for y, b, r in lut.nodes()], order, "点位的次序是算出来的，要和原厂的表一样")
        kind, table = words(1)
        self.assertEqual(kind, 5)
        plain = [w == sum(min(63, 8 * at) << s for at, s in zip(node, (12, 6, 0))) for node, w in zip(lut.nodes(), table)]
        self.assertEqual(plain.count(False), 5)
        self.assertEqual(words(0x12), (15, [0] * lut.NODES))
        self.assertEqual(stock.u32(0x06FD0850 + 12 * 7 + 8) & 0xFF, 5, "单点色彩不改亮度")
        for number in range(0x17, 0x1B):                    # 黑白滤镜改亮度，用标志 7：灰阶是原样的，补上增益后白还是白
            kind, table = words(number)
            self.assertEqual(kind, 7)
            for matrix in lut.MATRIX:
                self.assertEqual(lut.simulate(kind, table, matrix, (1, 1, 1)), (1, 1, 1))
                self.assertAlmostEqual(lut.simulate(kind, table, matrix, (0.5, 0.5, 0.5))[1], 0.5 * 0x83 / 0x80, 6)

    def test_brightness_goes_through_the_table(self):
        """标志 5 时亮度绕过这一级，标志 7 才经过：改影调的 LUT 用错标志，在相机上就只变颜色、不变明暗。"""
        look = lambda c: tuple(0.9 * x ** 0.45 for x in c)
        table, matrix = lut.convert(cube(look, 33), False).tables[1], lut.MATRIX[1]
        kind, words = table.words(0)
        self.assertEqual(kind, 7)
        gray = (0.25,) * 3
        self.assertAlmostEqual(lut.simulate(kind, words, matrix, gray)[1], look(gray)[1], delta=0.02)
        self.assertAlmostEqual(lut.simulate(5, words, matrix, gray)[1], 0.25, delta=0.01)

    def test_a_lut_that_changes_nothing(self):
        for table, matrix in zip(lut.convert(cube(same), False).tables, lut.MATRIX):
            self.assertEqual(set(table.move), {(0, 0, 0)})
            self.assertEqual(table.words(0), (15, (0,) * lut.NODES))

    def test_gentle_and_strong_looks_come_out_right(self):
        """温和的用差值，浓烈的用绝对值；每一档强度都是原色与目标之间的比例。"""
        for look, kind, limit in ((warm, 15, 1.2), (strong, 7, 3.5)):
            made = lut.convert(cube(look, 33), False)
            for table, matrix in zip(made.tables, lut.MATRIX):
                self.assertEqual(table.words(0)[0], kind)
                for k, part in enumerate(lut.STRENGTH):
                    def part_way(c, part=part / 256): return tuple(a + (b - a) * part for a, b in zip(c, look(c)))
                    rms, most = lut.errors(*table.words(k), matrix, part_way, lut.samples(False, 2))
                    self.assertLess(rms, limit, (look.__name__, k))
                    self.assertLess(most, 2.5 * limit, (look.__name__, k))

    def test_photo_and_video_give_the_same_colour(self):
        """两份表的系数不同，但同一个颜色应当得到同一个结果。用错一份，饱和的颜色会明显不同。"""
        photo, video = record(NUMBERS.index(1)).tables      # 富士 CC。改得温和的 LUT 用错了也差不多，测不出来
        def far(a, b, m, n): return max(max(abs(x - y) for x, y in zip(lut.simulate(*a.words(0), m, c), lut.simulate(*b.words(0), n, c))) * 255 for c in COLORS)
        COLORS = [(0.8, 0.2, 0.2), (0.2, 0.7, 0.3), (0.2, 0.3, 0.8), (0.8, 0.7, 0.2), (0.75, 0.55, 0.45), (0.5, 0.5, 0.5)]
        self.assertLess(far(photo, video, *lut.MATRIX), 8)
        self.assertGreater(far(photo, video, lut.MATRIX[0], lut.MATRIX[0]), 10)

    def test_built_in_luts_are_up_to_date_and_accurate(self):
        before = lut.STORE.read_bytes()
        self.assertEqual(len(lut.builtin()), len(catalog.LUTS))
        self.assertEqual(lut.STORE.read_bytes(), before, "luts/ 里的文件变了，请重新构建并提交 luts.bin")
        for n, item in enumerate(catalog.LUTS):
            look = lut.parse((lut.BUILTIN / item.file).read_text(encoding="utf-8")).at
            for table, matrix in zip(record(n).tables, lut.MATRIX):
                rms, most = lut.errors(*table.words(0), matrix, look, lut.samples(item.vlog, 2))
                self.assertLess(rms, 8 if item.vlog else 3.5, item.name)
                self.assertLess(most, 14 if item.vlog else 7, item.name)

    def test_skies_do_not_turn_purple(self):
        """V-Log 里蓝天的红色又暗又陡，拟合时不看重它，天空就会发紫。肤色、草木也一样要看得准。"""
        for n, item in enumerate(catalog.LUTS):
            look = lut.parse((lut.BUILTIN / item.file).read_text(encoding="utf-8")).at
            for table, matrix in zip(record(n).tables, lut.MATRIX):
                for rgb, _ in lut.COMMON:
                    c = tuple(v / 255 for v in rgb)
                    if item.vlog:
                        c = tuple(lut.vlog(sum(k * lut.light(x) for k, x in zip(row, c))) for row in lut.GAMUT)
                    off = [255 * (b - a) for a, b in zip(look(c), lut.simulate(*table.words(0), matrix, c))]
                    self.assertLess(max(map(abs, off)), 15 if item.vlog else 11, (item.name, rgb))
                    if rgb[2] > rgb[1] > rgb[0]:
                        self.assertLess(off[0] - off[1], 11, (item.name, rgb))

    def test_the_stored_results_are_what_the_converter_gives(self):
        """改了算法却忘了改版本号，入库的就还是旧结果。挑三个从头算一遍。
        别的系统数学库的最后一位也许不一样，正好在两格中间的可能会差一格；入库的是在 Mac 上算的，在 Mac 上要一个不差。"""
        for n in (0, 3, len(catalog.LUTS) - 1):
            item = catalog.LUTS[n]
            fresh, kept = (struct.unpack(f"{lut.RECORD.size}b", x.pack()) for x in (lut.convert((lut.BUILTIN / item.file).read_text(encoding="utf-8"), item.vlog), record(n)))
            off = [abs(a - b) for a, b in zip(fresh, kept)]
            self.assertEqual((fresh[:10], max(off) <= 1, sum(off) <= (0 if sys.platform == "darwin" else 9)), (kept[:10], True, True), (item.name, sum(off)))

    def test_a_v_log_lut_is_usable(self):
        """V-Log 转 709：反差很大，9 个点表示不了那么准，但要在可用的范围内。"""
        inverse = ((1.806576, -0.695697, -0.110879), (-0.170090, 1.305955, -0.135865), (-0.025206, -0.154468, 1.179674))
        def light(v): return (v - 0.125) / 5.6 if v < 0.181 else 10 ** ((v - 0.598206) / 0.241514) - 0.00873
        def show(x):
            x = max(0.0, x)
            return min(1.0, x * (2.51 * x + 0.03) / (x * (2.43 * x + 0.59) + 0.14)) ** (1 / 2.2)
        def look(c): return tuple(show(0.8 * sum(m * light(v) for m, v in zip(row, c))) for row in inverse)
        self.assertAlmostEqual(light(lut.vlog(0.18)), 0.18, 5)
        for row, back in zip(lut.GAMUT, range(3)):
            self.assertAlmostEqual(sum(row), 1, 5)
        made = lut.convert(cube(look, 33), True)
        self.assertTrue(made.vlog)
        for table, matrix in zip(made.tables, lut.MATRIX):
            rms, most = lut.errors(*table.words(0), matrix, look, lut.samples(True, 2))
            self.assertLess(rms, 8.5)
            self.assertLess(most, 14)
            for scene, name in (((0.45, 0.28, 0.2), "肤色"), ((0.18, 0.18, 0.18), "中灰"), ((0.1, 0.2, 0.05), "草地")):
                c = tuple(lut.vlog(sum(k * x for k, x in zip(row, scene))) for row in lut.GAMUT)
                for a, b in zip(lut.simulate(*table.words(0), matrix, c), look(c)):
                    self.assertAlmostEqual(a, b, delta=12 / 255, msg=name)

    def test_what_kind_of_picture_a_lut_is_made_for(self):
        plain = cube(same, 2)
        for name, title in (("Lumix VLog Teal", ""), ("V-Log_to_709", ""), ("x", "Panasonic V-Log L")):
            self.assertEqual(lut.made_for(name, cube(same, 2, title)), "V-Log")
        self.assertEqual(lut.made_for("x", "\ufeffTITLE \"V-Log\"\n" + plain), "V-Log", "文件开头的 BOM")
        self.assertEqual(lut.made_for("x", "TITLE \"Rec709\" # not V-Log\n" + cube(same, 2).split("\n", 1)[1]), "", "注释不算")
        for name in ("SLog3 to 709", "S-Log2", "Canon_C-Log3", "LogC4", "HLG look"):
            self.assertNotIn(lut.made_for(name, plain), ("", "V-Log"), name)
        for name in ("Fuji", "Clogged drain", "Blog look", "Analog 5"):
            self.assertEqual(lut.made_for(name, plain), "", name)
        for item in catalog.LUTS:                           # 名字里没写的，靠灰阶判断
            self.assertEqual(lut.made_for("x", re.sub("TITLE.*", "", (lut.BUILTIN / item.file).read_text(encoding="utf-8"))), "V-Log" if item.vlog else "", item.name)

    def test_only_letters_the_menu_can_draw(self):
        self.assertEqual(lut.display_name("Kodak_2383  D65"), ("Kodak 2383 D65", ""))
        self.assertEqual(lut.display_name("鼷 7"), ("7", "鼷"))
        self.assertLessEqual(len(lut.display_name("W" * 60)[0]), 20)


class Real(unittest.TestCase):
    """运行真实的原厂代码：参数总控、这一级的选择、写寄存器。"""
    def camera(self, values, **kw):
        c = camera(values, **kw)
        c.uc.mem_map(*REGISTERS)
        c.real = [(0x06480000, 0x06900000)]
        c.answers.update({COPY: lambda a: c.write(a[0], c.read(a[1], a[2])) or a[0], MOVE: lambda a: c.write(a[0], c.read(a[1], a[2])) or a[0],
                          CLEAR: lambda a: c.write(a[0], bytes(a[1])) or a[0]})
        return c

    def stage(self, c, which, settings) -> bytes:
        """经过原厂那条 BL，得到这一级的参数。没有写过的地方是 0xEE。"""
        c.write(SETTINGS, settings)
        c.write(OUT, b"\xEE" * BYTES)
        c.call_site(SITE[which], SETTINGS, OUT)
        return c.read(OUT, BYTES)

    def loaded(self, c, which):
        """把 OUT 里的参数写进寄存器，返回 (控制位, 729 个字)。"""
        select, window, control = ((0x7C18A00C, 0x7C18BC00, 0x7C18900C), (0x7C195008, 0x7C196600, 0x7C195004))[which]
        bank, words, seen = [0], {}, []

        def wrote(u, _, at, size, value, __):
            if at == select:
                bank[0] = value >> 4 & 7
            elif window <= at < window + 500:
                words[bank[0], (at - window) // 4] = value & 0xFFFFFFFF
            seen.append((at, value & 0xFFFFFFFF))
        h = c.uc.hook_add(UC_HOOK_MEM_WRITE, wrote, begin=REGISTERS[0], end=sum(REGISTERS) - 1)
        c.call(LOAD[which], OUT)
        c.uc.hook_del(h)
        order = [(b, i) for b, count in enumerate(lut.BANKS) for i in range(count)]
        return [v for at, v in seen if at == control], [words[k] for k in order]

    def test_the_hardware_gets_exactly_the_table_of_the_converter(self):
        """每个内置 LUT、每档强度：固件算出来的、经原厂代码写进寄存器的，与电脑端模拟误差时用的完全相同。"""
        c = self.camera({"color.lut": NUMBERS[0]})
        for n, item in enumerate(catalog.LUTS):
            for strength in range(4) if n in (0, 2, 9) else (0,):
                c = self.camera({"color.lut": item.number, "color.strength": strength}) if n or strength else c
                for which in (PHOTO, VIEW):
                    kind, words = record(n).tables[which].words(strength)
                    got = self.stage(c, which, frame(which, STYLE[n]))
                    bank, bank2, seen_kind, _, extra, table = struct.unpack_from("<IIBBHI", got)
                    self.assertEqual((bank, bank2, seen_kind, extra, table), (1 - which, 1 - which, kind, 0, 7), item.name)
                    self.assertEqual(struct.unpack_from(f"<{lut.NODES}I", got, 16), words, item.name)
                    control, loaded = self.loaded(c, which)
                    self.assertEqual(tuple(loaded), words, item.name)
                    self.assertEqual(control[0] & 15, kind)
        self.assertGreater(min(c.diag("lut_used")), 0)

    def test_nothing_else_in_the_picture_changes(self):
        """跑完整个参数总控：开和关之间，只有三维 LUT 这一级不同。"""
        off, on = self.camera({}), self.camera({"color.lut": 3})
        for which in (PHOTO, VIEW):
            for style, extra in ((0, {}), (3, {}), (0x1C, {"x1FE": 5}), (9, {"x24B": 2})):
                out = []
                for c in (off, on):
                    c.write(SETTINGS, frame(which, style, **extra))
                    c.write(OUT, bytes(SIZE[which]))
                    c.call(BUILD[which], *((SETTINGS, 0, OUT) if which == PHOTO else (SETTINGS, OUT)))
                    out.append(c.read(OUT, SIZE[which]))
                stock_out, ours = out
                self.assertGreater(sum(x != 0 for x in stock_out), 300)
                at = AT[which]
                self.assertEqual((stock_out[:at], stock_out[at + BYTES - 8:]), (ours[:at], ours[at + BYTES - 8:]))
                self.assertEqual(struct.unpack_from("<I", ours, at + 12)[0], 7)

    def test_the_stock_makes_up_for_the_brightness(self):
        """绝对值的表，原厂在下一级把亮度乘 0x83/0x80；换算时已经算进去了，所以它必须真的发生。其余仍然一个字节都不变。"""
        off, on = self.camera({}), self.camera({"color.lut": 1})
        for which, gain in ((PHOTO, 0x24DC + 4), (VIEW, 0x155C + 4)):
            out = []
            for c in (off, on):
                c.write(SETTINGS, frame(which))
                c.write(OUT, bytes(SIZE[which]))
                c.call(BUILD[which], *((SETTINGS, 0, OUT) if which == PHOTO else (SETTINGS, OUT)))
                out.append(bytearray(c.read(OUT, SIZE[which])))
            self.assertEqual([struct.unpack_from("<H", o, gain)[0] for o in out], [0x80, 0x83])
            self.assertEqual(out[1][AT[which] + 8], 7)
            for o in out:
                o[gain:gain + 2] = bytes(2)
                o[AT[which]:AT[which] + BYTES - 8] = bytes(BYTES - 8)
            self.assertEqual(out[0], out[1])

    def untouched(self, values, which, settings, **kw):
        stock_way, ours = self.stage(self.camera({}), which, settings), self.stage(self.camera(values, **kw), which, settings)
        self.assertEqual(stock_way, ours)
        return struct.unpack_from("<I", ours, 12)[0]

    def test_other_users_of_the_same_stage_come_first(self):
        """创意滤镜和黑白滤镜也用这一级：开着它们时照原厂的来。单点色彩的自定义表也不能盖掉。"""
        for which in (PHOTO, VIEW):
            for creative in (0x0B, 0x0E, 0x10):
                self.assertGreater(self.untouched({"color.lut": 1}, which, frame(which, creative=creative)), 2)
            for creative in {*range(0x16)} - {0x0B, 0x0C, 0x0E, 0x10}:      # 不用这一级的滤镜，效果也不叠在一起
                self.assertEqual(self.untouched({"color.lut": 1}, which, frame(which, creative=creative)), 0)
            for kind in (1, 2, 3, 4):
                self.assertEqual(self.untouched({"color.lut": 1}, which, frame(which, MONO, x11=kind)), 0x16 + kind)
            got = {}
            for name, values in (("stock", {}), ("ours", {"color.lut": 1})):
                c = self.camera(values)
                c.write(CUSTOM + 0x100, bytes(range(256)) * 12)
                c.write(CUSTOM, b"".join(struct.pack("<HHI", n, 0, CUSTOM + 0x100) for n in lut.BANKS))
                settings = bytearray(frame(which, creative=0x0C))
                struct.pack_into("<I", settings, 0x2C4, CUSTOM)
                got[name] = self.stage(c, which, bytes(settings))
            self.assertEqual(got["stock"], got["ours"])
            self.assertEqual(struct.unpack_from("<I", got["ours"], 12)[0], 7)

    def test_v_log_and_hlg_are_left_alone(self):
        for which in (PHOTO, VIEW):
            for style in (V_LOG, 0x0B, *HLG):
                self.assertEqual(self.untouched({"color.lut": 1}, which, frame(which, style)), 0)

    def test_a_v_log_lut_works_only_with_v_log(self):
        card = {layout.LUT_FILE: lut.card_file([("A", lut.Lut(True, record(0).tables))])}
        for which in (PHOTO, VIEW):
            self.assertEqual(self.untouched({"color.lut": CARD}, which, frame(which), files=card), 0)
            self.assertEqual(self.untouched({"color.lut": CARD}, which, frame(which, 0x0C), files=card), 0)
            for style in (V_LOG, 0x0B):
                got = self.stage(self.camera({"color.lut": CARD}, files=card), which, frame(which, style))
                self.assertEqual(struct.unpack_from(f"<{lut.NODES}I", got, 16), record(0).tables[which].words(0)[1])

    def test_v_log_is_what_the_stock_menu_takes_for_v_log(self):
        """原厂界面里有一处只在格调不是 V-Log 时返回 1：用它核对变量的地址，以及哪些编号算 V-Log。"""
        c = self.camera({"color.lut": RESTORE})
        c.real.append((0x06454000, 0x06456000))
        c.w8(0x08CB0EFD, 0x10)
        logs = []
        for style in range(0x1E):
            c.w8(VAR["photo_style"], style)
            logs += [style] * (not c.call(0x06455994))
            for which in (PHOTO, VIEW):
                used = struct.unpack_from("<I", self.stage(c, which, frame(which, style)), 12)[0] == 7
                self.assertEqual(used, logs[-1:] == [style], hex(style))
        self.assertEqual(logs, [V_LOG, 0x0B])

    def test_the_almost_neutral_stock_table_gives_way(self):
        """有时原厂会用一张只微调灰色附近的表（编号 1、2），它不是用户选的效果。"""
        c = self.camera({"color.lut": 1})
        for kind in (1, 2):
            settings = frame(VIEW, x27A=1, x27C=kind)
            self.assertEqual(struct.unpack_from("<I", self.stage(self.camera({}), VIEW, settings), 12)[0], kind)
            self.assertEqual(struct.unpack_from("<I", self.stage(c, VIEW, settings), 12)[0], 7)


class Choose(unittest.TestCase):
    """菜单、快捷键、存储卡。"""
    def words(self, c, which=VIEW, style=0):
        """钩子现在会给出什么：没有套 LUT 时为 None。原厂函数由模型扮演，什么都不写。"""
        c.write(SETTINGS, frame(which, style))
        c.write(OUT, bytes(BYTES))
        if thumb.decode_branch(SITE[which], c.r32(SITE[which]))[0] == STAGE:
            return None
        c.call_site(SITE[which], SETTINGS, OUT)
        return struct.unpack(f"<{lut.NODES}I", c.read(OUT + 16, 4 * lut.NODES)) if c.r32(OUT + 12) == 7 else None

    def expected(self, value, strength=0, which=VIEW, luts=None):
        source = record(NUMBERS.index(value)) if value in NUMBERS else luts[value - CARD]
        return source.tables[which].words(strength)[1]

    def luts(self, *numbers): return [record(n) for n in numbers]

    def card(self, *numbers, names=None):
        return {layout.LUT_FILE: lut.card_file([(names[i] if names else f"L{n}", record(n)) for i, n in enumerate(numbers)])}

    def fn(self, c) -> bool:
        """按一下设为“LUT选择”的 Fn 键。返回原厂的 LUT 列表打开了没有。按键怎样走到这里，见 FnKey。"""
        before, c.real = c.real, [*c.real, IS_VLOG]
        c.calls.clear()
        c.call_site(OPENING, 0x12, SELECT)
        c.real = before
        return OPEN in [at for at, *_ in c.calls]

    def test_off_means_the_stock_code(self):
        sites = [it for g in catalog.GROUPS if g.name == "lut" for it in g.items]
        self.assertLess({*SITE, OPENING}, {it.at for it in sites})
        for values in ({}, {"color.on": 0, "color.lut": 5, "color.strength": 1}, {"color.on": 0, "color.lut": CARD}):
            c = camera(values)
            self.assertEqual([c.r32(it.at) for it in sites], [stock.u32(it.at) for it in sites], "开关没有打开，选了哪个都不套，Fn 键也照原厂的")
            self.assertEqual(c.diag("groups_on"), (0, 0))

    def test_the_switch_decides_and_the_choice_stays(self):
        """只有打开开关才套；关掉马上恢复原来的颜色，选好的 LUT 和强度都还在。"""
        c = turn(camera({"color.on": 0, "color.lut": 5, "color.strength": 1}), "color.on", times=0)
        kept = {"color.lut": 5, "color.strength": 1}
        for on in (0, 1, 0, 1):
            self.assertEqual({k: settings(c)[k] for k in (*ON, *kept)}, {"color.on": on, **kept})
            for which in (PHOTO, VIEW):
                self.assertEqual(self.words(c, which), self.expected(5, 1, which) if on else None)
            c.key(RIGHT)
        c.key(BACK), c.live_view(), c.raw(up=1)
        self.assertIn(b"color.on = 0", c.card["A"][layout.SETTINGS_FILE])
        c = camera({"color.on": 1})
        self.assertIsNone(self.words(c), "开着但还没有选")

    def test_the_help_names_the_view_assist_as_the_camera_does(self):
        """相机自己的 V-Log 查看也开着，屏幕和 HDMI 上会转换两次。说明里要写，叫法和原厂菜单里的一字不差，用户才找得到。"""
        about, menus = next(s for s in catalog.SETTINGS if s.key == "color.on").help, base.osdover()
        for text, name, items in (("".join(about), "LUT查看助手", ("(监视器)", "(HDMI)")), (" ".join(map(catalog.english, about)), "LUT View Assist", (" (Monitor)", " (HDMI)"))):
            self.assertIn(name, text)
            for item in items:
                self.assertIn(f"{name}{item}\0".encode("utf-16-le"), menus)

    def test_choosing_while_switched_off_changes_nothing(self):
        c = turn(camera({}), "color.lut", times=3)
        c.key(DOWN), c.key(RIGHT)
        self.assertEqual((settings(c)["color.lut"], settings(c)["color.strength"], self.words(c)), (NUMBERS[2], 1, None))
        c.key(UP), c.key(UP), c.key(RIGHT)
        self.assertEqual(self.words(c), self.expected(NUMBERS[2], 1), "打开时，用的是先前选好的")

    def test_a_settings_file_from_before_the_switch(self):
        """旧版存下的设置里没有开关这一行：LUT 不套，选过的还记着。"""
        c = helpers.camera({"color.lut": 26, "color.strength": 3})
        self.assertEqual({k: settings(c)[k] for k in ("color.on", "color.lut", "color.strength")}, {"color.on": 0, "color.lut": 26, "color.strength": 3})
        self.assertEqual((self.words(c), c.diag("settings_ignored")), (None, 0))

    def test_the_menu_says_when_nothing_is_applied(self):
        """没有打开、没有选，是用户自己的选择，不用红字，但下方要写清楚。"""
        c, plain = turn(camera({}), "color.on", times=0), camera({}).open_menu()
        self.assertEqual(self.foot(c), self.foot(plain), "开关关着，光标在开关上：平常的按键提示")
        c.key(RIGHT)
        self.assertEqual(self.foot(c), "还没有选 LUT，请先选一个")
        c.key(LEFT), c.key(DOWN)
        self.assertEqual(self.foot(c), off := "“LUT 开关”还没有打开")
        c.key(RIGHT)
        self.assertEqual(self.foot(c), f"{place(NUMBERS[0])}    {off}")
        c.key(DOWN)
        self.assertEqual(self.foot(c), off, "改强度时也要提醒")
        self.assertEqual(self.red(c), 0)

    def test_the_menu_changes_the_picture_at_once(self):
        c, (first, second) = turn(camera(ON), "color.lut", times=1), NUMBERS[:2]
        self.assertEqual(self.words(c), self.expected(first))
        c.key(RIGHT)
        self.assertEqual(self.words(c), self.expected(second))
        c.key(DOWN), c.key(RIGHT), c.key(RIGHT)
        self.assertEqual(self.words(c), self.expected(second, strength=2))
        self.assertEqual(self.words(c, PHOTO), self.expected(second, strength=2, which=PHOTO))

    def test_empty_slots_are_skipped(self):
        for card, there in (({}, NUMBERS), (self.card(3, 4), [*NUMBERS, CARD, CARD + 1])):
            c = turn(camera({}, files=card), "color.lut", times=0)
            c.key(LEFT)
            self.assertEqual(settings(c)["color.lut"], there[-1])
            seen = []
            for _ in range(len(there) + 1):
                c.key(RIGHT)
                seen.append(settings(c)["color.lut"])
            self.assertEqual(seen, [*there, there[0]], "选过以后，不再回到“未选”")
            c.key(LEFT)
            self.assertEqual(settings(c)["color.lut"], there[-1])

    def test_luts_from_the_card(self):
        made = self.luts(3, 9)
        for slot in "AB":
            c = camera({"color.lut": CARD + 1, "color.strength": 1}, lambda c: c.card[slot].update(self.card(3, 9)))
            self.assertEqual(c.diag("lut_card"), 2)
            for which in (PHOTO, VIEW):
                self.assertEqual(self.words(c, which), self.expected(CARD + 1, 1, which, made))

    def test_the_file_is_read_with_few_commands(self):
        full = {layout.LUT_FILE: lut.card_file([(f"L{n}", record(n)) for n in range(layout.CARD_LUTS)])}
        c = camera({}, files=full)
        self.assertEqual(c.diag("lut_card"), layout.CARD_LUTS)
        reads = [r for r in c.reads if r[0] == layout.LUT_FILE]
        c.reads = reads
        self.assertLessEqual(c.commands(), 2)

    def test_a_damaged_file_is_ignored(self):
        good = self.card(3, 4)[layout.LUT_FILE]
        for name, data in (("空的", b""), ("只有头", good[:16]), ("写到一半", good[:-600]), ("改了一个字节", good[:2000] + bytes([good[2000] ^ 1]) + good[2001:]),
                           ("个数太多", good[:4] + struct.pack("<I", 200) + good[8:]), ("个数为零", good[:4] + bytes(4) + good[8:]), ("别的文件", b"\xFF" * 40000)):
            with self.subTest(name):
                c = camera({"color.lut": CARD}, files={layout.LUT_FILE: data})
                self.assertEqual(c.diag("lut_card"), 0)
                self.assertIsNone(self.words(c))

    def test_a_chosen_lut_that_is_missing_is_reported(self):
        """换了一张没有 LUT 的卡：不套任何颜色，菜单里要看得出来。"""
        plain, missing = camera({"color.lut": 1}).open_menu(), camera({"color.lut": CARD}).open_menu()
        for c in (plain, missing):
            while c.ui()["page"] != 1:
                c.key(0x11)
        self.assertIsNone(self.words(missing))
        self.assertEqual(self.red(plain), 0)
        self.assertGreater(self.red(missing), 50)
        missing.key(RIGHT)
        self.assertEqual((settings(missing)["color.on"], self.red(missing)), (0, 0), "开关关着，就不算问题")

    def test_the_menu_shows_the_name_from_the_file(self):
        shots = []
        for name in ("Teal 7", "Warm 9", ""):
            c = camera({"color.lut": CARD}, files=self.card(3, names=[name])).open_menu()
            c.key(0x11)
            shots.append(c.screen())
        self.assertEqual(len(set(shots)), 3)
        c = camera({"color.lut": CARD}, files=self.card(3, names=["m" * 31]))
        self.build(c, V_LOG)
        c.open_menu()
        c.key(0x11)
        px = struct.unpack("<614400H", c.screen())
        columns = {i % 960 for i, v in enumerate(px[:FOOT * 960]) if v >> 11 > 25 and (v >> 5 & 63) < 25}
        self.assertTrue(columns and 588 <= min(columns) and max(columns) < 888, "名称再长，也不能压到两边的箭头")
        c = camera({"color.lut": CARD}, files=self.card(3, names=["m" * 31])).open_menu()
        plain = camera({"color.lut": 1}).open_menu()
        for one in (c, plain):
            one.key(0x11)
        pixels = [struct.unpack("<614400H", one.screen()) for one in (c, plain)]
        differ = {i % 960 for i, (a, b) in enumerate(zip(*pixels)) if a != b and i < FOOT * 960}
        self.assertTrue(differ and 588 <= min(differ) and max(differ) < 888, "旧的 LUT 文件里名称可能更长，多出来的字去掉")
        name = "电影胶片颜色还原经典"
        shown = [t for t in texts(turn(camera({"color.lut": CARD}, files=self.card(3, names=[name])), "color.lut", times=0)) if t[:2] == "电影"]
        self.assertTrue(len(shown) == 1 and name.startswith(shown[0]) and 5 < len(shown[0]) < len(name), (shown, "整个字地去掉"))

    def test_a_lut_that_does_not_fit_can_still_be_read(self):
        """不能用的也要看得出选的是哪一个：放得下就注明没有生效，放不下就只写名称，都是红的。"""
        for lang, mark in enumerate((" 未生效", ", inactive")):
            c, marked = camera({"color.on": 1, "ui.language": lang}), []
            self.build(c, 0x0C)                             # HLG：哪一个都不能用
            turn(c, "color.lut", times=0)
            for item in catalog.LUTS:
                c.key(RIGHT)
                name = catalog.english(item.name) if lang else str(item.name)
                shown = [t for t in texts(c) if t in (name, name + mark)]
                self.assertEqual((len(shown), self.red(c, 71) > self.red(c, FOOT) + 50), (1, True), name)
                marked.append(shown[0] != name)
            self.assertEqual(set(marked), {True, False})

    def test_a_new_file_is_used_after_reading_again(self):
        c = turn(camera({"color.lut": CARD}, files=self.card(3)), "reload", times=0)
        c.card["A"].update(self.card(5))
        c.key(7)
        self.assertEqual(self.words(c), self.expected(CARD, luts=self.luts(5)))

    def test_a_file_that_got_shorter_is_not_mistaken_for_the_old_one(self):
        """重新读取时，内存里还留着上一次的完整内容。"""
        c = turn(camera({"color.lut": CARD}, files=self.card(3)), "reload", times=0)
        c.card["A"][layout.LUT_FILE] = c.card["A"][layout.LUT_FILE][:-700]
        c.key(7)
        self.assertEqual(c.diag("lut_card"), 0)
        self.assertIsNone(self.words(c))

    def test_the_table_in_use_is_never_written(self):
        """别的核心随时可能正在读：新的算好了才换过去。"""
        c = turn(camera({"color.lut": 1}), "color.lut", times=0)
        names, one = info()["symbols"], info()["sizes"]["g_ready"] // 2
        written = []

        def wrote(_, at, __):
            half, inside = divmod(at - names["g_ready"], one)
            if inside:                                      # 第一个字是版本号
                written.append((half + 1, c.r32(names["g_using"]), c.r32(at - inside) & 1))
        c.on_write([(names["g_ready"], names["g_ready"] + 2 * one)], wrote)
        c.key(RIGHT), c.key(RIGHT)
        self.assertGreater(len(written), 2 * 2 * lut.NODES)
        self.assertEqual({into for into, _, _ in written}, {1, 2})
        self.assertFalse([1 for into, using, _ in written if into == using])
        self.assertTrue(all(busy for _, _, busy in written), "改写期间版本必须是奇数，正在抄的一方才认得出来")

    def test_a_table_rewritten_while_it_is_copied(self):
        """抄到一半，别的核心连换了两次 LUT，改写的正是这一份：不能把两张表拼在一起，标志也要是新表的。"""
        names, size = info()["symbols"], info()["sizes"]["g_ready"]
        for left_unfinished in (False, True):
            c = turn(camera({"color.lut": NUMBERS[0]}), "color.lut", times=0)
            later = turn(camera({"color.lut": NUMBERS[0]}), "color.lut", times=2)       # 同样的操作，再多换两次
            self.assertEqual(c.r32(names["g_using"]), later.r32(names["g_using"]), "又轮到了同一份")
            copied = []

            def switch(_, at, __):
                copied.append(at)
                if len(copied) == 300:
                    c.write(names["g_ready"], later.read(names["g_ready"], size))
                    if left_unfinished:                                                 # 对方还在改写：版本是奇数
                        at = names["g_ready"] + size // 2 * (c.r32(names["g_using"]) - 1)
                        c.w32(at, c.r32(at) | 1)
            c.write(SETTINGS, frame(VIEW))
            c.write(OUT, bytes(BYTES))
            c.on_write([(OUT + 16, OUT + 16 + 4 * lut.NODES)], switch)
            c.call_site(SITE[VIEW], SETTINGS, OUT)
            if left_unfinished:
                self.assertEqual((c.r32(OUT + 12), c.r8(OUT + 8)), (0, 0), "没有完整的表，这一帧照原厂的")
            else:
                self.assertEqual(struct.unpack(f"<{lut.NODES}I", c.read(OUT + 16, 4 * lut.NODES)), self.expected(NUMBERS[2]))
                self.assertEqual((c.r32(OUT + 12), c.r8(OUT + 8)), (7, record(2).tables[VIEW].words(0)[0]))
                self.assertGreater(len(copied), lut.NODES + 200)

    def test_opening_the_menu_does_not_change_a_recording(self):
        c = camera({"color.lut": 4})
        self.fn(c)                                          # 先暂停，再开始录像
        c.w8(VAR["recording"], 1)
        c.open_menu()
        self.assertIsNone(self.words(c))
        c.key(BACK)
        c.w8(VAR["recording"], 0)
        c.open_menu()
        self.assertEqual(self.words(c), self.expected(4))

    def test_reading_again_without_a_settings_file(self):
        """只有 LUT 文件换了、设置读不到：菜单里的名称和画面要一起换，不能一个新一个旧。"""
        c = turn(camera({"color.lut": CARD}, files=self.card(3)), "reload", times=0)
        c.card["A"] = self.card(5)
        c.key(7)
        self.assertEqual(self.words(c), self.expected(CARD, luts=self.luts(5)))
        self.assertEqual(c.ui()["notice"], 5, "仍然要说设置没有读到")

    def test_reading_again_while_the_card_is_out(self):
        """什么都读不到：设置保持原样，已经读进来的 LUT 也留着，不然画面上的颜色没了，卡插回来也不恢复。"""
        for other in ({}, self.card(5)):
            c = turn(camera({"color.lut": CARD}, files=self.card(3)), "reload", times=0)
            c.card = {"B": other}
            c.key(7)
            self.assertEqual((c.ui()["notice"], self.words(c)), (5, self.expected(CARD, luts=self.luts(3))))

    def test_a_camera_that_refuses_long_reads(self):
        full = {layout.LUT_FILE: lut.card_file([(f"L{n}", record(n)) for n in range(layout.CARD_LUTS)])}
        for files, count in ((self.card(3), 1), (full, layout.CARD_LUTS)):
            c = camera({}, lambda c: setattr(c, "read_limit", 0x8000), files=files)
            self.assertEqual(c.diag("lut_card"), count)

    def test_not_during_recording(self):
        c = turn(camera({"color.lut": NUMBERS[0]}), "color.lut", times=0)
        c.w8(VAR["recording"], 1)
        c.key(RIGHT)
        self.assertEqual(self.words(c), self.expected(NUMBERS[0]), "录像中改的，录完才换")
        c.w8(VAR["recording"], 0)
        c.run(200)
        self.assertEqual(self.words(c), self.expected(NUMBERS[1]))

    def test_switching_on_during_a_recording(self):
        """录像中打开开关，录完才套上。这期间屏幕下方不能说成“还没有选”；真没有选、卡上没有，还是要说。"""
        hint = self.foot(camera({}).open_menu())
        for value, on_the_switch, on_the_lut, red in ((5, hint, f"{place(5)}    左右 换一个    SET 换一组", 0), (0, none := "还没有选 LUT，请先选一个", none, 0),
                                                      (CARD, gone := "存储卡上没有这个 LUT，请换一个", gone, 1)):
            c = turn(camera({"color.on": 0, "color.lut": value}), "color.on", times=0)
            c.w8(VAR["recording"], 1)
            c.key(RIGHT)
            self.assertEqual((self.words(c), self.foot(c)), (None, on_the_switch), value)
            c.key(DOWN)
            self.assertEqual((self.foot(c), min(1, self.red(c, FOOT))), (on_the_lut, red), value)
            c.w8(VAR["recording"], 0)
            c.run(200)
            self.assertEqual(self.words(c), self.expected(5) if value == 5 else None)

    def test_the_menu_speaks_of_the_new_choice(self):
        """录像中换 LUT：画面录完才换，菜单说的是新选的这个，不能把旧的那个的毛病安到它头上；反过来，新选的不合适也要马上说。"""
        WAITING, (first, second) = "正在录像，停止后生效", NUMBERS[:2]
        for style, before, after, wrong in ((0, RESTORE, first, False), (V_LOG, RESTORE, first, True), (0, first, second, False), (V_LOG, first, second, True)):
            c = camera({"color.lut": before, "color.strength": 3})
            self.build(c, style)
            turn(c, "color.lut", times=0)
            c.w8(VAR["recording"], 1)
            c.key(OK if before == RESTORE else RIGHT)
            c.run(2300)
            self.assertEqual((settings(c)["color.lut"], WAITING in texts(c)), (after, True), "一直写着要等，不是过两秒就没了")
            self.assertEqual((self.red(c, 71) > 50, self.red(c, FOOT) > 50), (wrong, wrong), (style, before))
            c.key(DOWN)
            self.assertNotIn("100%", self.foot(c), "旧的是 V-Log 用的，新的不是")
            c.w8(VAR["recording"], 0)
            c.run(200)
            self.build(c, style)
            c.stock_frame()
            self.assertEqual((WAITING in texts(c), self.red(c, 71) > 50), (False, wrong), "录完马上换，说法不变")

    def test_in_effect_is_only_said_when_it_is(self):
        """标题栏的“已生效”：打开的里面有一样没有生效，就不说。"""
        for values, style, said in (({"color.lut": 1}, 0, True), ({"color.on": 1}, 0, False), ({"color.lut": 1}, V_LOG, False), ({"color.lut": 1}, 0x0C, False),
                                    ({"color.lut": RESTORE, "color.strength": 1}, V_LOG, False), ({"color.on": 0, "color.lut": 1, "video.hdmi": 1}, 0x0C, True)):
            c = camera(values)
            self.build(c, style)
            turn(c, "color.lut", times=0)
            self.assertEqual("已生效" in texts(c), said, (values, style))

    def test_a_place_that_no_longer_exists_is_not_shown(self):
        """开关关着时换了一个 LUT 更少的文件：不能写成“卡上 8/1”。"""
        c = camera({"color.on": 0, "color.lut": CARD + 1}, files=self.card(3))
        turn(c, "color.lut", times=0)
        self.assertEqual(self.foot(c), "“LUT 开关”还没有打开")

    def test_the_filter_is_known_before_the_first_choice(self):
        """开关开着、还没有选时，钩子已经在了：选下第一个的那一刻，就该知道滤镜占着。"""
        c = camera({"color.on": 1})
        self.build(c, 0, table=0x17)
        turn(c, "color.lut", times=1)
        self.assertEqual(self.foot(c), "请先关掉“滤镜效果”")
        c = camera({"color.on": 1})                         # 滤镜是很早以前的事：中间关过开关，那段时间没有钩子
        self.build(c, 0, table=0x17)
        turn(c, "color.on", times=2)
        c.key(DOWN), c.key(RIGHT)
        self.assertEqual(self.foot(c), f"{place(NUMBERS[0])}    左右 换一个    SET 换一组")

    def test_a_take_without_the_lut_is_not_called_in_effect(self):
        """按 Fn 看着原来的颜色时开始录像：这一段录的是原来的颜色，打开菜单要说清楚；录完就恢复，不用关菜单。"""
        c = camera({"color.lut": 4})
        self.build(c, 0)
        self.assertFalse(self.fn(c))
        c.w8(VAR["recording"], 1)
        turn(c, "color.on", times=0)
        for where in ("", f"{place(4)}    "):
            self.assertEqual((self.words(c), self.foot(c), "已生效" in texts(c), self.red(c)), (None, f"{where}按过 Fn，这一段没有套 LUT", False, 0))
            c.key(DOWN)
        c.key(UP)
        c.w8(VAR["recording"], 0)
        c.run(300)                                          # 没有人按键
        self.assertEqual(self.words(c), self.expected(4))
        self.assertEqual(("已生效" in texts(c), self.foot(c)), (True, f"{place(4)}    左右 换一个    SET 换一组"))

    def test_fn_key_shows_the_original_for_a_while(self):
        c = camera({"color.lut": 4})
        self.assertEqual((self.fn(c), self.words(c)), (False, None))
        self.assertEqual((self.fn(c), self.words(c)), (False, self.expected(4)))
        self.fn(c)
        c.open_menu()
        self.assertEqual(self.words(c), self.expected(4), "打开菜单就恢复")
        self.assertEqual((self.fn(c), self.words(c)), (False, self.expected(4)), "菜单开着时不管")
        c.key(BACK)
        c.live_view()
        c.w8(VAR["recording"], 1)
        self.assertEqual((self.fn(c), self.words(c)), (False, self.expected(4)), "录像时不切换")
        c.w8(VAR["recording"], 0)
        self.fn(c)
        c.restart()
        c.raw(up=1)
        self.assertEqual(self.words(c), self.expected(4), "关机再开就恢复")

    def test_fn_key_belongs_to_the_camera_when_no_lut_is_shown(self):
        """没有我们的 LUT 可切换：V-Log 时由原厂打开它的列表。别的格调原厂走不到这里；万一画面刚好在这一刻变了，也不打开。"""
        for values, style, table, opens in (({}, V_LOG, 0, True), (ON, V_LOG, 0, True), ({"color.lut": CARD}, V_LOG, 0, True),
                                            ({"color.lut": 1}, V_LOG, 0, True), ({"color.lut": RESTORE}, V_LOG, 0, False),
                                            ({"color.lut": 1}, 0, 0x17, False), (ON, 0, 0, False), ({"color.lut": RESTORE}, 0, 0, False)):
            c = camera(values)
            c.w8(VAR["photo_style"], style)
            if values:
                self.build(c, style, table)
            self.assertEqual(self.fn(c), opens, (values, style, table))
            self.assertEqual(c.r8(info()["symbols"]["g_paused"]), int(style == V_LOG and not opens), "只有切换得了的才停下")

    def build(self, c, style, table=0):
        """取景准备一次参数；原厂想用第 table 张表。"""
        c.answers[STAGE] = lambda a: c.w32(a[1] + 12, table) or 0
        c.write(SETTINGS, frame(VIEW, style))
        c.write(OUT, bytes(BYTES))
        c.call_site(SITE[VIEW], SETTINGS, OUT)

    def test_the_menu_says_when_the_style_does_not_match(self):
        """选了 LUT 画面却没变：要看得出是这一项没有生效。换到相配的 LUT 或格调就好了。"""
        why = {}
        for value, style, table, idle in ((1, 0, 0, 0), (1, V_LOG, 0, 1), (RESTORE, V_LOG, 0, 0), (RESTORE, 0, 0, 2), (1, 0x11, 0, 3), (RESTORE, 0x0C, 0, 3), (1, MONO, 0x17, 4), (1, MONO, 2, 0)):
            c = camera({"color.lut": value})
            self.build(c, style, table)
            c.open_menu()
            c.key(0x11)
            for row in ("开关", "LUT"):
                self.assertEqual(self.red(c) > 50, bool(idle), (value, style, table))
                self.assertEqual(self.red(c, FOOT) > 50, bool(idle), f"光标在“{row}”上，屏幕下方写明原因")
                if idle:
                    self.assertEqual(why.setdefault(idle, self.foot(c)), self.foot(c))
                c.key(DOWN)
            self.assertEqual(self.red(c, FOOT), 0, "光标移到别的行，下方就是平常的按键提示")
        self.assertEqual(len(set(why.values())), 4, "四种原因各说各的")
        for values, style, table, says in (({"color.on": 0}, 0, 0, f"{place(1, lang=1)}    Apply LUT is off"), ({"color.lut": 0}, 0, 0, "No LUT chosen yet. Pick one first"),
                                           ({}, V_LOG, 0, "Photo Style is V-Log: pick a V-Log LUT"), ({"color.lut": RESTORE}, 0, 0, "This LUT needs Photo Style V-Log"),
                                           ({}, 0x0C, 0, "HLG: change Photo Style or turn off HLG Photo"), ({}, MONO, 0x17, "Turn off Filter Effect first"),
                                           ({"color.lut": CARD}, 0, 0, "This LUT is not on the card. Pick another"), ({}, 0, 0, f"{place(1, lang=1)}    ◀▶ Change    SET Next group")):
            c = camera({"color.lut": 1, "ui.language": 1, **values})
            self.build(c, style, table)
            self.assertEqual(self.foot(turn(c, "color.lut", times=0)), says)
        self.assertEqual(c.diag("groups_refused"), (0, 0))

    def test_set_jumps_from_series_to_series(self):
        """有几十个 LUT：左右一个一个换，SET 跳到下一组的第一个，最后回到第一组。卡上的算最后一组，没有就跳过。"""
        firsts = [group[0].number for _, group in catalog.SERIES]
        for files, jumps in (({}, [*firsts, firsts[0]]), (self.card(2), [*firsts, CARD, firsts[0]])):
            c, feet = turn(camera(ON, files=files), "color.lut", times=0), set()
            for want in jumps:
                c.key(OK)
                self.assertEqual(settings(c)["color.lut"], want)
                feet.add(self.foot(c))
            self.assertEqual(len(feet), len(jumps) - 1, "下方写着现在是哪一组、第几个")
            for key, want in ((RIGHT, NUMBERS[1]), (RIGHT, NUMBERS[2]), (LEFT, NUMBERS[1]), (OK, firsts[1]), (LEFT, catalog.SERIES[0][1][-1].number), (OK, firsts[1])):
                c.key(key)
                self.assertEqual(settings(c)["color.lut"], want)

    def test_a_lut_that_is_gone_from_the_card_says_so(self):
        c = turn(camera({"color.lut": CARD}), "color.lut", times=0)
        self.assertEqual((self.red(c) > 50, self.red(c, FOOT) > 50), (True, True))
        c.key(OK)
        self.assertEqual((settings(c)["color.lut"], self.red(c)), (NUMBERS[0], 0))

    def test_v_log_luts_are_never_weakened(self):
        """只还原 25%，画面还是灰的，看着就像没有生效。普通 LUT 用过的强度会留着，所以这里不看它。"""
        c = camera({"color.lut": RESTORE, "color.strength": 3})
        c.write(SETTINGS, frame(VIEW, V_LOG))
        c.call_site(SITE[VIEW], SETTINGS, OUT)
        self.assertEqual(struct.unpack(f"<{lut.NODES}I", c.read(OUT + 16, 4 * lut.NODES)), self.expected(RESTORE))
        self.build(c, V_LOG)
        c.open_menu()
        c.key(0x11)
        self.assertEqual((self.red(c) > 50, self.red(c, FOOT)), (True, 0), "“强度”这一行标出来")
        c.key(DOWN), c.key(DOWN)
        self.assertGreater(self.red(c, FOOT), 50, "下方写明原因")
        c.key(RIGHT)
        self.assertEqual((settings(c)["color.strength"], self.red(c)), (0, 0))

    def test_the_menu_is_right_from_the_moment_of_choosing(self):
        """开关关着时没有钩子，不知道画面用的是什么格调：刚打开就按相机当前的格调判断，不能误报，也不能沿用以前的。"""
        for style, value, idle in ((V_LOG, LAST, False), (0, LAST, True), (V_LOG, 1, True), (0, 1, False), (0x0C, 1, True)):
            for before in (None, 0, V_LOG):
                c = camera({"color.on": int(before is not None), "color.lut": value})
                if before is not None:                      # 上次开着 LUT 时是别的格调，后来关掉了
                    self.build(c, before)
                turn(c, "color.on", times=0)
                if before is not None:
                    c.key(LEFT)
                self.assertEqual(settings(c)["color.on"], 0)
                c.w8(VAR["photo_style"], style)
                c.key(RIGHT)
                self.assertEqual(settings(c)["color.on"], 1)
                self.assertEqual(self.red(c) > 50, idle, (style, value, before))
                self.build(c, style)
                c.stock_frame()
                self.assertEqual(self.red(c) > 50, idle, "画面准备好以后，说法不变")

    @staticmethod
    def red(c, top=0): return sum(1 for (v,) in struct.iter_unpack("<H", c.screen()[top * 1920:]) if v >> 11 > 25 and (v >> 5 & 63) < 25)

    @staticmethod
    def foot(c): return texts(c)[-2]                        # 屏幕下方那句话；最后一段是“第几行/共几行”

    def test_a_card_not_read_again_yet_is_not_called_missing(self):
        """读到一半关机，再开机后、补读之前打开菜单：画面还套着原来的，不能说它不在卡上，它配哪种格调也还记得。"""
        restore = NUMBERS.index(RESTORE)
        for number, style, says in ((3, 0, None), (3, V_LOG, "格调是 V-Log，请选给 V-Log 做的 LUT"), (restore, V_LOG, None), (restore, 0, "这个 LUT 只用于 V-Log，请先换格调")):
            c = camera({"color.lut": CARD}, files=self.card(number))
            c.w32(info()["symbols"]["g_card_count"], 0)
            c.w8(info()["symbols"]["g_reading"], 1)
            c.restart()
            self.build(c, style)
            turn(c, "color.lut", times=0)
            self.assertEqual((self.foot(c), self.red(c) > 50), (says or "左右 换一个    SET 换一组", says is not None), (number, style))
            if not says:
                self.assertEqual(self.words(c, style=style), self.expected(CARD, luts=self.luts(number)))

    def test_a_cut_while_reading_the_file_heals(self):
        """正在重新读取时关机：再开机后，选中的 LUT 要么照旧，要么补读回来。"""
        c = turn(camera({"color.lut": CARD}, files=self.card(3)), "reload", times=0)
        before = effect(c)
        c.w32(info()["symbols"]["g_card_count"], 0)
        c.w8(info()["symbols"]["g_reading"], 1)
        c.restart()
        c.stock_frame()                                     # 开机后的第一个回调，还没有按过键
        self.assertEqual(self.words(c), self.expected(CARD, luts=self.luts(3)), "补读之前先沿用原来的，开机就拍也有 LUT")
        c.live_view()
        c.raw(up=1)
        self.assertEqual(effect(c), before)
        self.assertEqual(self.words(c), self.expected(CARD, luts=self.luts(3)))
        self.assertEqual(c.diag("lut_card"), 1)


class Body(S5):
    """停在取景画面的相机，装着我们的程序，Fn1 设为“LUT选择”。按键从底座的钩子进去，后面都是真的原厂主程序：挑哪条路、
    能不能用、打开列表，都由它自己判断。"""
    FN1, HALF, LIVE, LIST = 0x80000, 0x100, 1, 0x53
    STATE, LAST, BUTTONS, ITEMS = 0x08A928B4, 0x08CA967C, 0x08CC54EC, 0x08A6C7C4    # 界面停在哪里：LIVE 取景，LIST 一项设置的列表；上一包按键；每个键设成什么；能设的功能

    def __init__(self, values, **kw):
        super().__init__(linked=False, **kw)
        self.card["A"] = {layout.PROGRAM_FILE: model.program(), layout.SETTINGS_FILE: helpers.settings_file({**ON, **values})}
        real, self.real = self.real, []                     # 载入程序的那一次按键，原厂的部分由模型扮演
        self.load()
        self.real = real
        self.uc.reg_write(UC_ARM_REG_C1_C0_2, self.uc.reg_read(UC_ARM_REG_C1_C0_2) | 0xF << 20)     # 原厂的界面代码要用浮点
        self.uc.reg_write(UC_ARM_REG_FPEXC, 1 << 30)
        self.uc.mem_map(0x7C015000, 0x1000)                 # 寄存器：各部分启动好了没有，一位一样
        self.uc.mem_write(0x7C0151F4, b"\xff" * 16)
        # 桩：记流水账；把这一包按键占的内存还回去；内核上锁、开锁；是不是在中断里，不是
        self.answers |= dict.fromkeys((0x0675DACE, 0x0670EB14, 0x068F8CB4, 0x068F8D44, 0x068F8DB8, 0x068F8DE4), 0)
        for at, value in ((self.STATE, self.LIVE), (0x08AA1110, 1), (0x08AA1120, 0)):       # 界面在取景画面；在拍摄，不在回放
            self.w32(at, value)
        for at, value in ((0x08AA0C60, 1), (0x08AA0F9B, 0)):                                # 界面已经打开；开机后的头一包按键早就来过了
            self.w8(at, value)
        self.stock_screen(0x1001)
        self.assign(SELECT)
        self.opened = []
        self.uc.hook_add(UC_HOOK_CODE, self._event, begin=0x066BEEA6, end=0x066BEEA6)
        self.uc.ctl_flush_tb()
        self.kept = bytes(self.ram[:1 << 26]), bytes(self.img)

    def _event(self, u, *_):
        """界面收到一件事：0x0F000003 是要打开什么，后面跟着从哪里来的、哪一项。"""
        if u.reg_read(UC_ARM_REG_R0) == 0x0F000003:
            self.opened.append((u.reg_read(UC_ARM_REG_R1), u.reg_read(UC_ARM_REG_R2)))

    def fresh(self):
        """回到刚准备好的样子。"""
        self.ram[:1 << 26], self.img[:] = self.kept
        return self

    def assign(self, what, button=0): self.w16(self.BUTTONS + 2 * button, what)

    def press(self, down=0, up=0, held=0):
        """原厂的按键任务送来一包：照上一包（里面还有拨盘停在哪里），只改按着的、刚按下的、刚松开的。held：另外一直按着的。"""
        packet = bytearray(self.read(self.LAST, 88))
        struct.pack_into("<4I", packet, 0, held | down, down, 0, up)
        self.write(SCRATCH + 0xA000, packet)
        self.loader("ldr_raw_input_hook", 0, SCRATCH + 0xA000)

    def fn(self, held=0) -> tuple:
        """按一下 Fn1，松开。返回原厂打开了什么、界面停在哪里。"""
        self.opened.clear()
        self.press(down=self.FN1, held=held)
        self.press(up=self.FN1, held=held)
        return [*self.opened], self.r32(self.STATE)

    def look(self, style, creative=NO_FILTER):
        """换成这种格调，取景准备一次参数。返回画面上套着的表，没有就是 None。"""
        for at in (0x08CC185A, VAR["photo_style"]):         # 用户选的；它的基础格调
            self.w8(at, style)
        self.write(SETTINGS, frame(VIEW, style, creative))
        self.write(OUT, bytes(BYTES))
        self.call_site(SITE[VIEW], SETTINGS, OUT)
        return struct.unpack(f"<{lut.NODES}I", self.read(OUT + 16, 4 * lut.NODES)) if self.r32(OUT + 12) == 7 else None


class FnKey(unittest.TestCase):
    """Fn 键设为“LUT选择”：按一下不套 LUT，再按恢复。"""
    NOTHING, LISTED = ([], Body.LIVE), ([(0x12, SELECT)], Body.LIST)       # 没有打开什么，还在取景；原厂打开了自己的 LUT 列表
    ANY = 1                                                 # 普通的 LUT，RESTORE 是给 V-Log 用的

    @staticmethod
    def table(number): return record(NUMBERS.index(number)).tables[VIEW].words(0)[1]

    def test_every_style(self):
        """每种格调连按四次。套得上我们的 LUT：按一次切换一次，原厂的界面一直留在取景画面，不然再按就到不了这里。
        套不上、没有选、没有打开：V-Log 时由原厂打开它自己的列表，别的格调和原厂一样没有反应。"""
        for values, fits in (({"color.on": 0, "color.lut": self.ANY}, ()), ({}, ()), ({"color.lut": CARD}, ()),
                             ({"color.lut": self.ANY}, {*range(0x18)} - {V_LOG, 0x0B, *HLG}), ({"color.lut": RESTORE}, (V_LOG, 0x0B))):
            c = Body(values)
            for style in range(0x18):
                with self.subTest(values=values, style=hex(style)):
                    ours = self.table(values["color.lut"]) if style in fits else None
                    self.assertEqual(c.fresh().look(style), ours)
                    if not ours:
                        self.assertEqual(c.fn(), self.LISTED if style == V_LOG else self.NOTHING)
                        self.assertEqual(c.r16(VAR["gui_screen"]), 0x70B0 if style == V_LOG else 0x1001, "列表真的在屏幕上")
                        self.assertIsNone(c.look(style))
                        continue
                    for want in (None, ours, None, ours):
                        self.assertEqual((c.fn(), c.look(style)), (self.NOTHING, want))
                    self.assertEqual(c.r16(VAR["gui_screen"]), 0x1001)

    def test_a_filter_takes_the_place_of_the_lut(self):
        """开着“滤镜效果”时套不上，也就没有东西可切换。"""
        c = Body({"color.lut": self.ANY})
        c.look(0, creative=0x0B)
        self.assertEqual((c.fn(), c.look(0)), (self.NOTHING, self.table(self.ANY)))

    def test_not_while_recording(self):
        """录像时原厂自己就不理这个键：不切换，也不打开列表。停下的也不恢复，一段录像里不会变。"""
        for number, movie in ((self.ANY, False), (self.ANY, True), (RESTORE, True)):
            c = Body({"color.lut": number}, movie=movie)
            for style in range(0x18):
                for paused in (False, True):
                    before = c.fresh().look(style)
                    if paused and before:
                        self.assertEqual((c.fn(), c.look(style)), (self.NOTHING, None))
                        before = None
                    for at in (ROLLING, VAR["recording"]):          # 原厂的界面看的；我们看的
                        c.w8(at, 1)
                    self.assertEqual((c.fn(), c.look(style)), (self.NOTHING, before), (number, movie, hex(style), paused))
        c = Body({"color.lut": self.ANY})
        c.w8(VAR["recording"], 1)                                   # 刚开始录，原厂的界面还没有改口
        self.assertEqual((c.look(0), c.fn(), c.look(0)), (self.table(self.ANY), self.NOTHING, self.table(self.ANY)))

    def test_when_the_camera_does_not_take_the_key(self):
        """原厂不理它，或者另有用处的时候：我们也不切换，也不打开列表。"""
        for number, style in ((self.ANY, 0), (RESTORE, V_LOG), (self.ANY, V_LOG)):
            c = Body({"color.lut": number})
            for name, at, value in (("正在拍", 0x08AA6DE0, 1), ("拍下的还没有做完", 0x08AA6DE4, 1), ("正在换画面", 0x08AA1124, 0x10), ("在回放", 0x08AA1110, 2),
                                    ("“HDMI RAW数据输出”开着", 0x08CC59E6, 1)):
                before = c.fresh().look(style)
                c.w8(at, value)
                self.assertEqual((c.fn(), c.look(style)), (self.NOTHING, before), (name, number, style))
            before = c.fresh().look(style)
            c.press(down=c.HALF)
            self.assertEqual((c.fn(held=c.HALF), c.look(style)), (self.NOTHING, before), "半按着快门")
            c.press(up=c.HALF)
            self.assertEqual(c.fn(), self.NOTHING if before else self.LISTED, "放开以后就可以了")
            self.assertIsNone(c.look(style))

    def test_our_menu_keeps_the_key(self):
        c = Body({"color.lut": self.ANY})
        c.look(0)
        real, c.real = c.real, []                           # 菜单怎样画出来不在这里看
        c.stock_screen(0x2001)
        self.assertEqual(c.loader("ldr_setup_menu_handler"), 1)
        c.real = real
        c.w32(c.STATE, 2)
        self.assertEqual((c.fn(), c.look(0), c.ui()["view"]), (([], 2), self.table(self.ANY), 1))

    def test_the_touch_buttons(self):
        """屏幕上的触摸 Fn 键，点下去和按键走同一条路。图标能不能点（4）、灰不灰（2），问的也是同一处。"""
        for number, style, state, opens in ((self.ANY, 0, 4, self.NOTHING), (RESTORE, V_LOG, 4, self.NOTHING),
                                            (RESTORE, 0, 2, self.NOTHING), (self.ANY, V_LOG, 4, self.LISTED)):
            c = Body({"color.lut": number})
            before = c.look(style)
            for icon in range(5):
                with self.subTest(number=number, style=style, icon=icon):
                    c.fresh().look(style)
                    c.assign(0x4F)                          # 机身上的键：没有设置
                    c.assign(SELECT, 2 + icon)
                    c.call(0x065F7A9C)                      # 重画取景画面以前，看每个图标的状态
                    self.assertEqual([c.r8(at + 2) for at in range(0x08A74AF4, 0x08A74D9C, 8) if c.r16(at) == 0x1126 + icon], [state])
                    c.write(SCRATCH + 0xB000, struct.pack("<12H", *[0] * 8, 0x1126 + icon, 0, 0, 0))
                    c.call(0x06835038, SCRATCH + 0xB000, 0)         # 点中了这个图标
                    self.assertEqual(([*c.opened], c.r32(c.STATE)), opens)
                    self.assertEqual(c.look(style), None if state == 4 else before)
                    c.opened.clear()

    def test_the_other_functions_are_left_alone(self):
        """别的功能，开不开我们的 LUT 都一样：打开什么、界面停在哪里、原厂的内存变成什么样。
        “LUT查看助手”的 HDMI、SDI 两项（0xB3、0x10C）和“LUT选择”在同一处问格调，不能跟着放行。
        “触摸AE”和“亮度点测光表”（0x40、0xF7）要成像在跑才走得完，不在这里比。"""
        for style, number in ((0, self.ANY), (V_LOG, RESTORE)):
            off, on = Body({"color.on": 0, "color.lut": number}), Body({"color.lut": number})
            items = {off.r16(at) for at in range(off.ITEMS, off.ITEMS + 95 * 8, 8)}
            self.assertLessEqual({SELECT, 0xB2, 0xB3}, items)
            opened = 0
            for item in sorted(items - {SELECT, 0x40, 0xF7} | {0x10C}):
                seen = []
                for c in (off, on):
                    c.fresh().look(style)
                    c.assign(item)
                    seen.append((c.fn(), c.read(0x08A00000, 0x300000)))
                self.assertTrue(seen[0] == seen[1], (hex(style), hex(item), seen[0][0], seen[1][0]))
                opened += seen[0][0] != self.NOTHING
                if item in (0xB3, 0x10C):
                    self.assertEqual(seen[1][0], ([(0x12, item)], Body.LIST) if style == V_LOG else self.NOTHING)
            self.assertGreater(opened, 10)                  # 真的打开了十几种

    def test_it_can_be_assigned_in_every_style(self):
        """“Fn按钮设置”里，“LUT选择”哪种格调都选得到（状态 4），和 LUT 开关也没有关系：原厂在那里只看相机有没有 V-Log。"""
        for on in (0, 1):
            c = Body({"color.on": on, "color.lut": self.ANY})
            for style in range(0x18):
                c.fresh().look(style)
                c.call(0x0668F212, 0)                       # 打开“Fn按钮设置”，准备能选的功能
                self.assertEqual([c.r8(at + 2) for at in range(c.ITEMS, c.ITEMS + 95 * 8, 8) if c.r16(at) == SELECT], [4], (on, hex(style)))

    def test_taken_before_it_is_let_through(self):
        """先接下打开列表的那一步，再放行；撤的时候反过来。不管停在哪里，都不会放行了却没有人接。"""
        c, order = camera({"color.on": 0, "color.lut": 1}), []
        c.on_write([(at & ~7 | alias, (at & ~7 | alias) + 8) for at in (ASKING, OPENING) for alias in (0, ALIAS)], lambda _, at, __: order.append(at & ~7))
        turn(c, "color.on", times=1)
        self.assertEqual(list(dict.fromkeys(order)), [OPENING & ~7, ASKING & ~7])
        order.clear()
        c.key(LEFT)
        self.assertEqual(list(dict.fromkeys(order)), [ASKING & ~7, OPENING & ~7])


# 设置文件里的编号。别人的卡上已经存着这些：只能往后添，改了哪一个，他们选的就变成另一个
SAVED = {0: "未选", 1: "富士 CC", 2: "富士 NC", 3: "富士 Eterna", 4: "柯达 Portra", 5: "柯达 Gold", 6: "柯达 2383", 7: "富士 Velvia", 8: "富士 Provia",
         9: "富士 Astia", 10: "柯达 K64", 11: "柯达 E100", 12: "柯达 E100VS", 13: "理光正片", 14: "理光负片", 15: "理光留银", 16: "理光怀旧", 17: "理光逆冲",
         18: "理光电影黄", 19: "理光电影绿", 20: "理光黑白", 21: "徕卡经典", 22: "徕卡当代", 23: "徕卡永恒", 24: "徕卡正片", 25: "徕卡单色", 26: "哈苏自然",
         27: "哈苏明艳", 28: "哈苏静谧", 29: "哈苏翡翠", 30: "阿莱经典", 31: "阿莱柔和", 32: "阿莱胶片", 33: "电影暖调", 34: "青橙电影", 35: "森系胶片",
         36: "日系清透", 37: "V-Log 还原", 38: "V-Log 徕卡", 39: "V-Log 哈苏", 40: "V-Log 阿莱", 41: "卡上 1", 42: "卡上 2", 43: "卡上 3", 44: "卡上 4",
         45: "卡上 5", 46: "卡上 6", 47: "卡上 7", 48: "卡上 8"}


class Numbers(unittest.TestCase):
    """设置文件里存的是编号，和菜单里排第几个是两回事。"""
    def test_the_numbers_people_have_saved(self):
        names = next(s for s in catalog.SETTINGS if s.key == "color.lut").values
        self.assertEqual({n: names[n] for n in SAVED}, SAVED)
        self.assertEqual([names[n] for n in lut.order(catalog.LUTS)], ["未选", *(x.name for x in catalog.LUTS), *(f"卡上 {n + 1}" for n in range(layout.CARD_LUTS))])

    def test_wrong_numbers_stop_the_build(self):
        """编号写错，别人存着的选择会变成另一个，或者菜单里的名称对不上：构建时就停下，说清楚是哪一个。"""
        old = [x for x in catalog.LUTS if x.number < CARD]
        def new(*numbers): return [*old[:5], *(catalog.color.Lut(n, "新的", "airy.cube") for n in numbers), *old[5:]]
        self.assertEqual(lut.order(new(50, 49))[4:9], (4, 5, 50, 49, 6))
        for luts, why in ((new(5), "“柯达 Gold”的编号 5 用了不止一次"), (new(49, 49), "“新的”的编号 49 用了不止一次"), (new(41), "“新的”的编号 41 是留给卡上的"),
                          (new(48), "“新的”的编号 48 是留给卡上的"), (new(0), "“新的”的编号 0 不在 1 到 254 之间"), (new(255), "“新的”的编号 255 不在 1 到 254 之间"),
                          (new(50), "没有编号为 49 的 LUT"), (old[1:], "没有编号为 1 的 LUT"), (old[:-1], "没有编号为 40 的 LUT")):
            with tempfile.TemporaryDirectory() as t, mock.patch.object(catalog, "LUTS", tuple(luts)), mock.patch.object(lut, "builtin", list):     # 没拦住也不改写 luts.bin
                with self.assertRaisesRegex(lut.LutError, why):
                    lut.write(Path(t))
                self.assertEqual(list(Path(t).iterdir()), [])


class Inserted(unittest.TestCase):
    """在中间和最前面各加一个：目录里只各添一行，菜单里就出现在那里，别人存着的选择一个都不变。用添过的目录真的构建一份来看。"""
    AFTER, NEW = 5, max(CARD + layout.CARD_LUTS - 1, *NUMBERS) + 1      # 中间那个加在谁后面，编号是几
    FIRST = NEW + 1                                         # 排在最前面的，编号反而最大
    ADDED = {NEW: (catalog.T("柯达胶片", "Kodak Film"), 17), FIRST: (catalog.T("富士胶片", "Fuji Film"), 12)}      # 名称；颜色借用谁的
    NAMES = {**SAVED, **{x.number: str(x.name) for x in catalog.LUTS}, **{n: str(name) for n, (name, _) in ADDED.items()}}
    CARDS = {CARD: ("Teal 7", record(2)), CARD + 1: ("Warm 9", record(8))}
    words, foot = Choose.words, staticmethod(Choose.foot)

    @classmethod
    def setUpClass(cls):
        c = turn(camera({"color.lut": 26}), "color.strength", times=2)
        c.key(BACK), c.live_view(), c.raw(up=1)
        cls.saved = c.card["A"][layout.SETTINGS_FILE]       # 添之前的程序存下的

        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name)
        for name in ("catalog", "firmware", "tools"):
            shutil.copytree(lut.ROOT / name, cls.root / name)
        for name in ("luts", "vendor"):
            (cls.root / name).symlink_to(lut.ROOT / name)
        path = cls.root / "catalog/color.py"
        text = path.read_text(encoding="utf-8")
        def line(number):
            name, like = cls.ADDED[number]
            return rf'\1Lut({number}, T("{name}", "{name.en}"), "{catalog.LUTS[NUMBERS.index(like)].file}"),\n'
        for beside, to in ((cls.AFTER, r"\g<0>" + line(cls.NEW)), (NUMBERS[0], line(cls.FIRST) + r"\g<0>")):
            text, count = re.subn(rf"(?m)^( *)Lut\({beside}, .*\n", to, text)
            assert count == 1, beside
        path.write_text(text, encoding="utf-8")
        cls.run_there("-m", "tools.cli", "build")

        cls.groups = [(name, [x.number for x in group]) for name, group in catalog.SERIES] + [("卡上", [*cls.CARDS])]
        cls.mine = next(n for n, (_, group) in enumerate(cls.groups) if cls.AFTER in group)
        group = cls.groups[cls.mine][1]
        group.insert(group.index(cls.AFTER) + 1, cls.NEW)
        cls.groups[0][1].insert(0, cls.FIRST)
        cls.order = [n for _, group in cls.groups for n in group]

    @classmethod
    def run_there(cls, *args) -> str:
        r = subprocess.run([sys.executable, *args], cwd=cls.root, capture_output=True, encoding="utf-8", env={**os.environ, "S5_LLVM": str(toolchain.LLVM)})
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout

    def setUp(self):
        there = mock.patch.object(model, "ROOT", self.root)     # 相机里装的是那一份程序
        there.start()
        self.addCleanup(there.stop)
        self.files = {layout.LUT_FILE: lut.card_file([*self.CARDS.values()])}

    def look(self, number) -> lut.Lut:
        return self.CARDS[number][1] if number in self.CARDS else record(NUMBERS.index(self.ADDED[number][1] if number in self.ADDED else number))

    def shows(self, c, number, strength=0):
        """画面上套着的就是这一个。"""
        look = self.look(number)
        return self.words(c, style=V_LOG if look.vlog else 0) == look.tables[VIEW].words(0 if look.vlog else strength)[1]

    def test_the_menu_goes_through_it_in_its_place(self):
        """一个一个换过去：编号、画面上的颜色、名称、第几个，每一个都对得上。"""
        c = turn(camera({"color.lut": self.order[0]}, files=self.files), "color.lut", times=0)
        for series, group in self.groups:
            for at, number in enumerate(group, 1):
                self.assertEqual((settings(c)["color.lut"], self.shows(c, number)), (number, True))
                c.stock_frame()                             # 画面刚按相配的格调准备过一次
                self.assertIn(self.CARDS[number][0] if number in self.CARDS else self.NAMES[number], texts(c))
                self.assertEqual(self.foot(c), f"{series} {at}/{len(group)}    左右 换一个    SET 换一组")
                c.key(RIGHT)
        for number in reversed(self.order):
            c.key(LEFT)
            self.assertEqual(settings(c)["color.lut"], number)

    def test_set_goes_on_to_the_next_group(self):
        """卡上只有一个也要停一下，一个都没有就跳过；最后回到排在最前面的那个，不是编号最小的。"""
        firsts, one = [group[0] for _, group in self.groups], {layout.LUT_FILE: lut.card_file([self.CARDS[CARD]])}
        for files, there in ((one, firsts), ({}, firsts[:-1])):
            c = turn(camera({"color.lut": self.NEW}, files=files), "color.lut", times=0)
            for number in (*there[self.mine + 1:], *there[:self.mine + 2]):
                c.key(OK)
                self.assertEqual(settings(c)["color.lut"], number)

    def test_choices_saved_before_it_was_added(self):
        """设置文件是添之前的程序写的：选的还是原来那个，强度也在。"""
        for number in self.order:
            if number not in self.ADDED:
                text = self.saved.replace(b"color.lut = 26 ", b"color.lut = %d " % number)
                c = Camera({layout.SETTINGS_FILE: text, **self.files}).load()
                self.assertEqual(settings(c), {**helpers.NO_SETTINGS, **ON, "color.lut": number, "color.strength": 2})
                self.assertTrue(self.shows(c, number, 2), number)

    def test_every_list_is_in_the_order_of_the_menu(self):
        """设置文件里的说明、功能清单都一样；核对照片时按名称找到的，也还是那一个。"""
        built_in = self.order[:-len(self.CARDS)]
        wanted = [f"{n} {self.NAMES[n]}" for n in (0, *built_in, *range(CARD, CARD + layout.CARD_LUTS))]
        c = turn(camera({"color.lut": self.AFTER}), "color.lut", times=1)
        c.key(BACK), c.live_view(), c.raw(up=1)
        line = re.search(rf"(?m)^color.lut = {self.NEW} .*：(.*)$", c.card["A"][layout.SETTINGS_FILE].decode())
        self.assertEqual(line[1].split("，"), wanted)
        out = self.run_there("-c", "import catalog, zlib\nfrom tools import docs, lut, lut_check\nprint(docs.features())\n"
                                   "lut.Lut.unpack = lambda raw: print('核对', zlib.crc32(raw))\n"       # 只看它取的是哪一份
                                   "for x in catalog.LUTS: lut_check.pick(x.name)")
        self.assertEqual(re.search("`color.lut`，取值 (.*)", out)[1].replace("（默认）", "").split("、"), wanted)
        self.assertEqual(re.findall("(?m)^核对 (.*)", out), [str(zlib.crc32(self.look(n).pack())) for n in built_in])


class Check(unittest.TestCase):
    """用照片核对：相机要是有别的做法，得认得出来；相机里选的是哪一档强度、两次拍摄的曝光差一点，都不要紧。"""
    PATCHES = [(r / 5, g / 5, b / 5) for r in range(1, 5) for g in range(1, 5) for b in range(1, 5)]
    GRAYS = [(v / 64,) * 3 for v in range(64)]
    DULL = [(v / 80, v / 82, v / 85) for v in range(8, 72)]
    PARTS = "100%", "75%", "50%", "25%"

    def check(self, name, how, patches=PATCHES, gain=1.0) -> list:
        """拍两张色块，第二张的曝光是第一张的 gain 倍，颜色按 how 变过，拿去核对。"""
        with tempfile.TemporaryDirectory() as t:
            photos = Path(t) / "off.jpg", Path(t) / "on.jpg"
            for to, look in zip(photos, (same, lambda c: how(tuple(min(1, lut.shown(lut.light(v) * gain)) for v in c)))):
                with Image.new("RGB", (8 * 60, 8 * 60)) as image:
                    for n, c in enumerate(patches):
                        image.paste(tuple(round(255 * v) for v in look(c)), (n % 8 * 60, n // 8 * 60, n % 8 * 60 + 60, n // 8 * 60 + 60))
                    image.save(to, quality=97, subsampling=0)
            return lut_check.compare(*photos, name)

    @staticmethod
    def applied(name, strength=0, which=PHOTO, matrix=lut.MATRIX[0], kind=None, other=0):
        """相机套上这个 LUT 以后的颜色。后面几个参数用来假装相机是别的做法，或者写卡时把 .cube 改成了另一种（other=1）。"""
        own, words = lut_check.pick(name)[other].tables[which].words(strength)
        return lambda c: lut.simulate(kind or own, words, matrix, c)

    def test_tells_the_possible_behaviours_apart(self):
        self.assertEqual(record(NUMBERS.index(1)).tables[PHOTO].words(0)[0], 7)
        name = "富士 CC"
        for how, says in ((self.applied(name), "和电脑算的一样"), (self.applied(name, matrix=lut.MATRIX[1]), "BT.709 处理"), (self.applied(name, kind=5), "亮度绕过"),
                          (self.applied(name, which=VIEW), "录像的那一份表"), (same, "没有生效"), (lambda c: (c[1], c[2], c[0]), "都对不上")):
            self.assertIn(says, self.check(name, how)[-1])
        self.assertIn("分不出来", self.check(name, self.applied(name), self.GRAYS)[-1], "只有灰色：系数是哪一套都一样")
        self.assertIn("分不出是亮度绕过了 LUT，只改了颜色，还是 LUT 没有生效", self.check(name, same, self.GRAYS)[-1], "只改颜色的话，灰色也看不出来")
        with self.assertRaisesRegex(lut.LutError, "没有叫“x”的内置 LUT"):
            lut_check.pick("x")
        self.assertEqual(lut_check.pick("Fuji CC"), lut_check.pick("富士 CC"), "菜单里哪种语言的名称都认得")
        with self.assertRaisesRegex(lut.LutError, "读不了照片"):
            lut_check.compare(Path("/没有.jpg"), Path("/没有.jpg"), "富士 CC")

    def test_any_strength_will_do(self):
        """正常的 LUT，不管是哪一档，都不能说成没有生效、用错了表或者对不上；结论里写明最像哪一档。"""
        for name in ("富士 CC", "柯达 Portra", "富士 Velvia", "日系清透", "理光黑白"):
            for k, part in enumerate(self.PARTS):
                *lines, said = self.check(name, self.applied(name, k))
                marked = "".join(x for x in lines if "→" in x)
                self.assertIn(f"和电脑算的一样：照片按 BT.601，亮度经过 LUT（强度 {part}，曝光 +0%）", marked, name)
                self.assertNotIn("没有生效", marked + said, (name, part))
                self.assertRegex(said, f"强度最像 {part}(。|$|，但打箭头的)", name)
                if k < 2:                                   # 再低，几种做法之间的差别也跟着变小，可以说分不出是哪种
                    self.assertTrue(said.startswith("结论：LUT 生效了，颜色和电脑算的一样"), (name, part, said))
                self.assertEqual(len(lines), 6 if "亮度绕过" in "".join(lines) else 5, "每种做法只列一行")

    def test_other_behaviours_at_lower_strengths(self):
        for name, k, how, says in (("富士 CC", 2, dict(matrix=lut.MATRIX[1]), "照片其实按 BT.709 处理"), ("理光黑白", 1, dict(kind=5), "亮度绕过了 LUT，只改了颜色"),
                                   ("富士 NC", 1, dict(which=VIEW), "用成了录像的那一份表")):
            self.assertEqual(self.check(name, self.applied(name, k, **how))[-1], f"结论：LUT 生效了。强度最像 {self.PARTS[k]}。但相机的做法和电脑想的不一样：{says}。请提 issue，附上上面这几行")

    def test_two_strengths_equally_close(self):
        """只是强度说不准，做法认得出：不能说成分不出来，叫人重拍。"""
        full = self.applied("富士 Velvia")
        said = self.check("富士 Velvia", lambda c: tuple(a + (b - a) * 0.625 for a, b in zip(c, full(c))))[-1]
        self.assertEqual(said, "结论：LUT 生效了，颜色和电脑算的一样。强度最像 75% 或 50%")

    def test_the_exposure_may_differ(self):
        """两次拍摄，曝光常会差几个百分点，和 25% 的 LUT 改变的一样多。得先扣掉，不然没有生效会说成生效，生效的又说成没有。"""
        for name in ("青橙电影", "徕卡当代", "哈苏明艳"):
            *lines, said = self.check(name, same, gain=1.05)
            self.assertRegex(lines[1], r"LUT 没有生效（曝光 \+[456]%）")
            self.assertEqual(said, "结论：LUT 没有生效", name)
            *lines, said = self.check(name, self.applied(name, 3), gain=0.95)
            self.assertRegex("".join(x for x in lines if "→" in x), "和电脑算的一样：照片按 BT.601，亮度经过 LUT（强度 25%，曝光 -[456]%）", name)
            self.assertRegex(said, "强度最像 25%(。|$|，但打箭头的)", name)
        lines = self.check("富士 CC", same, self.DULL[:32] + [(1, 1, 1)] * 32, gain=1.05)
        self.assertRegex(lines[1], r"LUT 没有生效（曝光 \+[456]%）", "过曝的地方已经到顶，亮不上去")

    def test_the_white_balance_may_differ_a_little(self):
        """白平衡差一点，每种做法都不太准，差得不多的就不算数：不然没有生效会说成只改了颜色，25% 会说成没有生效。"""
        for name, k, warm, says in (("柯达 E100VS", None, 1.03, "亮度绕过了 LUT，只改了颜色"), ("理光电影黄", 3, 0.97, "强度 25%")):
            how = same if k is None else self.applied(name, k)
            said = self.check(name, lambda c: how((min(1, c[0] * warm), c[1], min(1, c[2] / warm))), self.DULL)[-1]
            self.assertIn(f"结论：分不出是{says}，还是 LUT 没有生效。", said, name)

    def test_only_a_small_difference_in_exposure_is_taken_out(self):
        """差得多了，就不是同样的两张，不能硬凑出一个结论。"""
        *lines, said = self.check("富士 CC", same, gain=1.2)
        self.assertIn("LUT 没有生效（曝光 +15%）", lines[1])
        self.assertIn("都对不上", said)

    def test_another_lut_does_not_fit(self):
        """名称写错了，或者相机里选的是另一个：剩下的差别比拍摄带来的大，不能说成是哪一档强度。"""
        self.assertIn("都对不上", self.check("徕卡当代", self.applied("柯达 E100"))[-1])

    def test_the_weakest_strength_can_look_like_nothing(self):
        """25% 本来就接近没开。颜色少的时候，两边差不多一样准，最吻合的常常不是真的那一个，得说分不出来，不能硬选。"""
        for how in (same, self.applied("柯达 E100", 3)):
            for gain in (0.95, 1, 1.05):
                self.assertIn("结论：分不出是强度 25%，还是 LUT 没有生效。", self.check("柯达 E100", how, self.DULL, gain)[-1], gain)
        self.assertEqual(self.check("柯达 E100", same)[-1], "结论：LUT 没有生效", "颜色够多就说得清")
        dark = [(v / 160,) * 3 for v in range(8, 72)]
        for how, says in ((same, "亮度绕过了 LUT，只改了颜色，还是强度 25%"), (self.applied("哈苏明艳", 3), "强度 75% 或 50% 或 25%，还是亮度绕过了 LUT，只改了颜色")):
            self.assertIn(f"结论：分不出是{says}，还是 LUT 没有生效。", self.check("哈苏明艳", how, dark)[-1])

    def test_v_log_luts_are_always_at_full_strength(self):
        """相机对它们不看强度：不提哪一档，也不叫人改用 100%。画面只变了一半就是对不上，不能说成 50%。"""
        name = "V-Log 还原"
        full = self.applied(name)
        brighter = lut.vlog(1.05) - lut.vlog(1)             # V-Log 是对数，亮 5% 就是处处加同样多
        *lines, said = self.check(name, lambda c: full(tuple(v + brighter for v in c)))
        self.assertIn("固定 100% 强度", lines[0])
        self.assertIn("亮度经过 LUT（曝光 +5%）", lines[1])
        self.assertEqual(said, "结论：LUT 生效了，颜色和电脑算的一样")
        said = self.check(name, full, self.GRAYS)[-1]
        self.assertIn("LUT 生效了，但打箭头的", said)
        self.assertTrue(said.endswith("请对着有鲜艳红绿蓝的场景再拍"), said)
        self.assertNotIn("强度", said)
        lines = self.check(name, self.applied(name, 2))
        self.assertIn("都对不上", lines[-1])
        self.assertNotIn("50%", "".join(lines))

    def test_a_file_may_be_written_as_the_other_kind(self):
        """写卡时可以用 --vlog、--rec709 改过判断，从文件上看不出来，所以两种都得试。"""
        right = "LUT 生效了，颜色和电脑算的一样"
        with tempfile.TemporaryDirectory() as t, mock.patch.object(lut, "convert", functools.lru_cache(None)(lut.convert)):       # 换算一次要一秒
            for title, file, k, patches, says in (("V-Log Travel", "kodak-e100", 3, self.DULL, "分不出是强度 25%，还是 LUT 没有生效"),
                                                  ("V-Log Travel", "hasselblad-radiance", 2, self.PATCHES, f"{right}。强度最像 50%"),
                                                  ("Travel", "hasselblad-radiance", 0, self.PATCHES, right)):
                path = Path(t) / f"{title}.cube"
                path.write_bytes((lut.BUILTIN / f"{file}.cube").read_bytes())
                looks, other = (self.applied(str(path), k, other=n) for n in (0, 1))
                said = self.check(str(path), other, patches)[-1]
                self.assertRegex(said, f"^结论：{says}(。强度越低|$)", (title, file))
            lines = self.check(str(path), lambda c: tuple((a + b) / 2 for a, b in zip(looks(c), other(c))))
            self.assertIn("最像的强度", lines[0], "两种差不多时，按看着像的那种算")


class Credits(unittest.TestCase):
    OWNERS = {"ybh8341/SongxiaImage-lut": "LumixLutSearch", "LumiMod/Lumix_Tool": "LumixTool"}

    def test_community_luts_come_with_the_notice_of_their_authors(self):
        """.cube 里写着数据来自社区的，luts/LICENSE.md 要列出来源和版权；许可全文与仓库的 LICENSE 一样。"""
        notice = (lut.BUILTIN / "LICENSE.md").read_text(encoding="utf-8")
        listed, community = dict(re.findall(r"(?m)^\| `(\S+)` \| (.+)$", notice)), {}
        for item in catalog.LUTS:
            found = re.search(r"社区的 (\S+)（(\S+)）", (lut.BUILTIN / item.file).read_text(encoding="utf-8"))
            if found:
                mine = f"Copyright (c) 2026 {self.OWNERS[found[2]]} contributors"
                self.assertIn(f"\n{mine}\n", notice, "许可全文前面要有这一行")
                community[item.file] = f"{item.name} / {catalog.english(item.name)} | {found[2]}: `{found[1]}` | {mine} |"
        self.assertEqual(len(community), 4)
        self.assertEqual(listed, community)
        mit = (lut.ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn(mit[mit.index("Permission is hereby granted"):].strip(), notice)


class Cost(unittest.TestCase):
    def test_the_hook_only_copies(self):
        """原厂每准备一次参数就调用一次，取景时一秒几十次。"""
        c = camera({"color.lut": 1})
        c.write(SETTINGS, frame(VIEW))
        n = c.count(c.call_site, SITE[VIEW], SETTINGS, OUT)
        self.assertLess(n, 5 * lut.NODES + 200)

    def test_choosing_a_lut(self):
        c = turn(camera(ON), "color.lut", times=1)
        c.key(LEFT)                                         # 名称里的字都已经解过
        self.assertLess(c.count(c.key, RIGHT), 400_000)


if __name__ == "__main__":
    unittest.main()
