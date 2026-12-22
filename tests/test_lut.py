"""LUT：换算是否准确；钩子是否只改该改的；最后写进硬件寄存器的是不是我们要的。
准备参数和写寄存器的都是真实的原厂代码，只有寄存器由模型扮演。"""
import re
import struct
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from unicorn import UC_HOOK_MEM_WRITE

import catalog
from tests import helpers
from tests.camera import BACK, DOWN, LEFT, OK, RIGHT, SCRATCH, UP, VAR, info
from tests.helpers import INDEX, effect, settings, texts, turn
from tools import layout, lut, lut_check, stock, thumb

STAGE = 0x065251C0
PHOTO, VIEW = 0, 1
SITE = 0x06753920, 0x0651E8DA                       # 拍照、取景和录像
BUILD = 0x06753570, 0x0651E720                      # 准备全部图像参数的原厂函数
SIZE, AT = (0x3088, 0x210C), (0x24F0, 0x1570)       # 它们的输出有多长；这一级在哪里
LOAD = 0x06514888, 0x06514418                       # 把这一级写进寄存器的原厂函数
COPY, MOVE, CLEAR = 0x066C259C, 0x066C22B4, 0x066C261C
SETTINGS, OUT, CUSTOM = 0x0B700000, 0x0B710000, 0x0B720000
REGISTERS = 0x7C180000, 0x20000
V_LOG, HLG, MONO, NO_FILTER, BYTES = 0x0A, (0x0C, 0x11, 0x17), 3, 0x16, 16 + 4 * lut.NODES + 8
CARD = 1 + len(catalog.LUTS)                        # “卡上 1”的取值
STYLE = {n: V_LOG if item.vlog else 0 for n, item in enumerate(catalog.LUTS)}
RESTORE = next(n + 1 for n, item in enumerate(catalog.LUTS) if item.vlog)      # “V-Log 还原”
LAST = len(catalog.LUTS)                            # 最后一个内置的，也是给 V-Log 用的
ON = {"color.on": 1}
FOOT = 574                                          # 后屏上，底部那行提示从哪里开始


def camera(values=None, *args, **kw):
    """写了用哪个 LUT，又没有特别说明的，开关都是打开的。"""
    return helpers.camera({**ON, **values} if values and "color.lut" in values else values, *args, **kw)


def record(n: int) -> lut.Lut:
    step = 4 + lut.RECORD.size
    return lut.Lut.unpack(lut.STORE.read_bytes()[n * step + 4:(n + 1) * step])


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
        photo, video = record(0).tables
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
        """改了算法却忘了改版本号，入库的就还是旧结果。挑三个从头算一遍。"""
        for n in (0, 3, len(catalog.LUTS) - 1):
            item = catalog.LUTS[n]
            fresh = lut.convert((lut.BUILTIN / item.file).read_text(encoding="utf-8"), item.vlog)
            self.assertEqual(fresh.pack(), record(n).pack(), item.name)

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
        c = self.camera({"color.lut": 1})
        for n, item in enumerate(catalog.LUTS):
            for strength in range(4) if n in (0, 2, 9) else (0,):
                c = self.camera({"color.lut": n + 1, "color.strength": strength}) if n or strength else c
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
        source = record(value - 1) if value < CARD else luts[value - CARD]
        return source.tables[which].words(strength)[1]

    def luts(self, *numbers): return [record(n) for n in numbers]

    def card(self, *numbers, names=None):
        return {layout.LUT_FILE: lut.card_file([(names[i] if names else f"L{n}", record(n)) for i, n in enumerate(numbers)])}

    def test_off_means_the_stock_code(self):
        stock_code = [thumb.encode_branch(at, STAGE, True) for at in SITE]
        for values in ({}, {"color.on": 0, "color.lut": 5, "color.strength": 1}, {"color.on": 0, "color.lut": CARD}):
            c = camera(values)
            self.assertEqual([c.r32(at) for at in SITE], stock_code, "开关没有打开，选了哪个都不套")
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

    def test_choosing_while_switched_off_changes_nothing(self):
        c = turn(camera({}), "color.lut", times=3)
        c.key(DOWN), c.key(RIGHT)
        self.assertEqual((settings(c)["color.lut"], settings(c)["color.strength"], self.words(c)), (3, 1, None))
        c.key(UP), c.key(UP), c.key(RIGHT)
        self.assertEqual(self.words(c), self.expected(3, 1), "打开时，用的是先前选好的")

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
        self.assertEqual(self.foot(c), f"富士 1/3    {off}")
        c.key(DOWN)
        self.assertEqual(self.foot(c), off, "改强度时也要提醒")
        self.assertEqual(self.red(c), 0)

    def test_the_menu_changes_the_picture_at_once(self):
        c = turn(camera(ON), "color.lut", times=1)
        self.assertEqual(self.words(c), self.expected(1))
        c.key(RIGHT)
        self.assertEqual(self.words(c), self.expected(2))
        c.key(DOWN), c.key(RIGHT), c.key(RIGHT)
        self.assertEqual(self.words(c), self.expected(2, strength=2))
        self.assertEqual(self.words(c, PHOTO), self.expected(2, strength=2, which=PHOTO))

    def test_empty_slots_are_skipped(self):
        for card, last in (({}, CARD - 1), (self.card(3, 4), CARD + 1)):
            c = turn(camera({}, files=card), "color.lut", times=0)
            c.key(LEFT)
            self.assertEqual(settings(c)["color.lut"], last)
            seen = []
            for _ in range(last + 1):
                c.key(RIGHT)
                seen.append(settings(c)["color.lut"])
            self.assertEqual(seen, [*range(1, last + 1), 1], "选过以后，不再回到“未选”")
            c.key(LEFT)
            self.assertEqual(settings(c)["color.lut"], last)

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
            c = turn(camera({"color.lut": 1}), "color.lut", times=0)
            later = turn(camera({"color.lut": 1}), "color.lut", times=2)                # 同样的操作，再多换两次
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
                self.assertEqual(struct.unpack(f"<{lut.NODES}I", c.read(OUT + 16, 4 * lut.NODES)), self.expected(3))
                self.assertEqual((c.r32(OUT + 12), c.r8(OUT + 8)), (7, record(2).tables[VIEW].words(0)[0]))
                self.assertGreater(len(copied), lut.NODES + 200)

    def test_opening_the_menu_does_not_change_a_recording(self):
        c = camera({"color.lut": 4})
        c.loader("ldr_fn_lut_handler")                      # 先暂停，再开始录像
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

    def test_a_camera_that_refuses_long_reads(self):
        full = {layout.LUT_FILE: lut.card_file([(f"L{n}", record(n)) for n in range(layout.CARD_LUTS)])}
        for files, count in ((self.card(3), 1), (full, layout.CARD_LUTS)):
            c = camera({}, lambda c: setattr(c, "read_limit", 0x8000), files=files)
            self.assertEqual(c.diag("lut_card"), count)

    def test_not_during_recording(self):
        c = turn(camera({"color.lut": 1}), "color.lut", times=0)
        c.w8(VAR["recording"], 1)
        c.key(RIGHT)
        self.assertEqual(self.words(c), self.expected(1), "录像中改的，录完才换")
        c.w8(VAR["recording"], 0)
        c.run(200)
        self.assertEqual(self.words(c), self.expected(2))

    def test_switching_on_during_a_recording(self):
        """录像中打开开关，录完才套上。这期间屏幕下方不能说成“还没有选”；真没有选、卡上没有，还是要说。"""
        hint = self.foot(camera({}).open_menu())
        for value, on_the_switch, on_the_lut, red in ((5, hint, "柯达 2/3    左右 换一个    SET 换一组", 0), (0, none := "还没有选 LUT，请先选一个", none, 0),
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
        WAITING = "正在录像，停止后生效"
        for style, before, after, wrong in ((0, RESTORE, 1, False), (V_LOG, RESTORE, 1, True), (0, 1, 2, False), (V_LOG, 1, 2, True)):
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
        self.assertEqual(self.foot(c), "富士 1/3    左右 换一个    SET 换一组")

    def test_a_take_without_the_lut_is_not_called_in_effect(self):
        """按 Fn 看着原来的颜色时开始录像：这一段录的是原来的颜色，打开菜单要说清楚；录完就恢复，不用关菜单。"""
        c = camera({"color.lut": 4})
        self.build(c, 0)
        self.assertEqual(c.loader("ldr_fn_lut_handler"), 1)
        c.w8(VAR["recording"], 1)
        turn(c, "color.on", times=0)
        for place in ("", "柯达 1/3    "):
            self.assertEqual((self.words(c), self.foot(c), "已生效" in texts(c), self.red(c)), (None, f"{place}按过 Fn，这一段没有套 LUT", False, 0))
            c.key(DOWN)
        c.key(UP)
        c.w8(VAR["recording"], 0)
        c.run(300)                                          # 没有人按键
        self.assertEqual(self.words(c), self.expected(4))
        self.assertEqual(("已生效" in texts(c), self.foot(c)), (True, "柯达 1/3    左右 换一个    SET 换一组"))

    def test_fn_key_shows_the_original_for_a_while(self):
        c = camera({"color.lut": 4})
        fn = lambda: c.loader("ldr_fn_lut_handler")
        self.assertEqual((fn(), self.words(c)), (1, None))
        self.assertEqual((fn(), self.words(c)), (1, self.expected(4)))
        fn()
        c.open_menu()
        self.assertEqual(self.words(c), self.expected(4), "打开菜单就恢复")
        self.assertEqual(fn(), 0, "菜单开着时不管")
        c.key(BACK)
        c.live_view()
        c.w8(VAR["recording"], 1)
        self.assertEqual((fn(), self.words(c)), (1, self.expected(4)), "录像时不切换")
        c.w8(VAR["recording"], 0)
        fn()
        c.restart()
        c.raw(up=1)
        self.assertEqual(self.words(c), self.expected(4), "关机再开就恢复")

    def test_fn_key_belongs_to_the_camera_when_no_lut_is_shown(self):
        self.assertEqual(camera({}).loader("ldr_fn_lut_handler"), 0)
        self.assertEqual(camera({"color.lut": CARD}).loader("ldr_fn_lut_handler"), 0)
        c = camera({"color.lut": 1})
        for style, taken in ((V_LOG, 0), (0, 1), (0, 0)):
            self.build(c, style, table=0x17 if taken else 0)
            self.assertEqual(c.loader("ldr_fn_lut_handler"), 0 if style or taken else 1)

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
        for values, style, table, says in (({"color.on": 0}, 0, 0, "Fuji 1/3    Apply LUT is off"), ({"color.lut": 0}, 0, 0, "No LUT chosen yet. Pick one first"),
                                           ({}, V_LOG, 0, "Photo Style is V-Log: pick a V-Log LUT"), ({"color.lut": RESTORE}, 0, 0, "This LUT needs Photo Style V-Log"),
                                           ({}, 0x0C, 0, "No LUT with HLG. Change Photo Style"), ({}, MONO, 0x17, "Turn off Filter Effect first"),
                                           ({"color.lut": CARD}, 0, 0, "This LUT is not on the card. Pick another"), ({}, 0, 0, "Fuji 1/3    ◀▶ Change    SET Next group")):
            c = camera({"color.lut": 1, "ui.language": 1, **values})
            self.build(c, style, table)
            self.assertEqual(self.foot(turn(c, "color.lut", times=0)), says)
        self.assertEqual(c.diag("groups_refused"), (0, 0))

    def test_set_jumps_from_series_to_series(self):
        """有几十个 LUT：左右一个一个换，SET 跳到下一组的第一个，最后回到第一组。卡上的算最后一组，没有就跳过。"""
        firsts, at = [], 1
        for name, group in catalog.SERIES:
            firsts.append(at)
            at += len(group)
        for files, jumps in (({}, [*firsts, 1]), (self.card(2), [*firsts, CARD, 1])):
            c, feet = turn(camera(ON, files=files), "color.lut", times=0), set()
            for want in jumps:
                c.key(OK)
                self.assertEqual(settings(c)["color.lut"], want)
                feet.add(self.foot(c))
            self.assertEqual(len(feet), len(jumps) - 1, "下方写着现在是哪一组、第几个")
            for key, want in ((RIGHT, 2), (RIGHT, 3), (LEFT, 2), (OK, firsts[1]), (LEFT, firsts[1] - 1), (OK, firsts[1])):
                c.key(key)
                self.assertEqual(settings(c)["color.lut"], want)

    def test_a_lut_that_is_gone_from_the_card_says_so(self):
        c = turn(camera({"color.lut": CARD}), "color.lut", times=0)
        self.assertEqual((self.red(c) > 50, self.red(c, FOOT) > 50), (True, True))
        c.key(OK)
        self.assertEqual((settings(c)["color.lut"], self.red(c)), (1, 0))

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
        for number, style, says in ((3, 0, None), (3, V_LOG, "格调是 V-Log，请选“V-Log”开头的"), (RESTORE - 1, V_LOG, None), (RESTORE - 1, 0, "这个 LUT 只用于 V-Log，请先换格调")):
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


class Check(unittest.TestCase):
    """用照片核对：相机要是有别的做法，得认得出来。"""
    def test_tells_the_possible_behaviours_apart(self):
        patches = [(r / 5, g / 5, b / 5) for r in range(1, 5) for g in range(1, 5) for b in range(1, 5)]
        table = record(0).tables[PHOTO]
        kind, words = table.words(0)
        self.assertEqual(kind, 7)

        def shoot(to, how):
            with Image.new("RGB", (8 * 60, 8 * 60)) as image:
                for n, c in enumerate(patches):
                    image.paste(tuple(round(255 * v) for v in how(c)), (n % 8 * 60, n // 8 * 60, n % 8 * 60 + 60, n // 8 * 60 + 60))
                image.save(to, quality=97, subsampling=0)
        with tempfile.TemporaryDirectory() as t:
            off, on = Path(t) / "off.jpg", Path(t) / "on.jpg"
            shoot(off, same)
            for how, says in ((lambda c: lut.simulate(kind, words, lut.MATRIX[0], c), "和电脑算的一样"), (lambda c: lut.simulate(kind, words, lut.MATRIX[1], c), "BT.709 处理"),
                              (lambda c: lut.simulate(5, words, lut.MATRIX[0], c), "亮度绕过"), (same, "没有生效"), (lambda c: (c[1], c[2], c[0]), "都对不上")):
                shoot(on, how)
                self.assertIn(says, lut_check.compare(off, on, "富士 CC")[-1])
            patches[:] = [(v / 64,) * 3 for v in range(64)]                 # 只有灰色：系数是哪一套都一样
            shoot(off, same), shoot(on, lambda c: lut.simulate(kind, words, lut.MATRIX[0], c))
            self.assertIn("分不出来", lut_check.compare(off, on, "富士 CC")[-1])
        with self.assertRaisesRegex(lut.LutError, "没有叫“x”的内置 LUT"):
            lut_check.pick("x")
        self.assertEqual(lut_check.pick("Fuji CC"), lut_check.pick("富士 CC"), "菜单里哪种语言的名称都认得")
        with self.assertRaisesRegex(lut.LutError, "读不了照片"):
            lut_check.compare(Path("/没有.jpg"), Path("/没有.jpg"), "富士 CC")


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
