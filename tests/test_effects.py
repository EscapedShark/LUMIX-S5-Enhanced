"""直接改原厂指令的几项功能，结果对不对：运行真实的原厂函数，比较打开和关闭，不该受影响的也要看一遍。"""
import itertools
import struct
import unittest
from fractions import Fraction

from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ

from tests.camera import SCRATCH, STACK, Camera
from tests.helpers import INDEX, SETTINGS_AT, camera
from tests.test_patches import GOLDEN, states
from tests.test_view import AGAIN, HZ_120, REQUESTS, STOCK_60
from tests.test_view import Sensor as LiveView
from tests.video import APSC, FHD, FULL, GROUPS, PIXEL, QUALITIES, SYSTEM_50, UNLOCK, Screen, Sensor, copy, words

ROWS = {row[0]: row for row in (words(QUALITIES + 40 * k, 10) for k in range(221))}     # 画质 -> 原厂规格表里的一行：[1] 封装，[2] 尺寸，[3] 帧率，[9] 1 为 10bit
MP4, MOV = 5, 6
WIDE = {0xED, 0xF1, 0xF3, 0xF4}                         # 6K 3:2 和 5.9K
PAL_RATES = (2, 6, 8)                                   # 25、50、100p
IN, STEPS, OUT, ZERO = SCRATCH + 0xA000, SCRATCH + 0xC000, SCRATCH + 0xD000, SCRATCH + 0xE000


def allowed(c, pal) -> set:
    """一种制式的放行名单，去掉裁切版本。"""
    h = struct.unpack("<200H", c.read(c.r32(0x06462C40 if pal else 0x06462C34), 400))
    return {q & 0x7FFF for q in h[:h.index(0xFFFF)]}


class Unlimited(unittest.TestCase):
    """解除录制限时。开录前原厂把这次录像的参数填好（0x06826396），其中第 4 个字是最多录多少秒，0 是不限。"""
    LIMIT, SPLIT = 3, 4                                 # 时长上限；自动分段的长度

    @classmethod
    def setUpClass(cls):
        cls.off, cls.on = camera({}), camera({"video.unlimited": 1})

    def plan(self, c, quality, slow=0, photo=0, area=0, live_crop=0, split=0):
        """整包参数，末尾加上原厂另外记着的一个时长。"""
        copy(c, 0x08AA45E0, QUALITIES, 222 * 40)
        container = ROWS[quality][1]
        c.real = [(0x06825000, 0x06827000), (0x066B0000, 0x066C2800)]
        c.answers = {0x066B492A: quality, 0x066B48DA: container, 0x066B26E6: slow, 0x066B2340: photo, 0x064502F4: area}
        for at, value in ((0x08CC4B76, container), (0x08CC563C, photo), (0x08CC5652, live_crop), (0x08CC594E, split), (0x062B5C26, 1)):
            c.w8(at, value)
        c.write(OUT, bytes(0x98))
        c.call_site(0x067C4248, OUT, quality, 0, 0)
        return (*struct.unpack("<38I", c.read(OUT, 0x98)), c.r32(0x08CC2048))

    def test_every_format_becomes_unlimited(self):
        """原厂限 30 分钟的是 4K 以上的 50/60p 和 10bit，别的本来就不限。打开以后都不限，整包参数里别的一个字都不变。"""
        for quality, (_, _, size, rate, *_, ten_bit) in ROWS.items():
            off, on = self.plan(self.off, quality), self.plan(self.on, quality)
            self.assertEqual(off[self.LIMIT], 1800 if size in (5, 6, 8) and (rate in (6, 7) or rate < 4 and ten_bit == 1) else 0, hex(quality))
            self.assertEqual(on, (*off[:self.LIMIT], 0, *off[self.LIMIT + 1:]), hex(quality))

    def test_every_other_reason_for_a_limit(self):
        for why, seconds in (({"slow": 1}, 1800), ({"area": 1}, 1799), ({"photo": 1}, 900), ({"photo": 2}, 900)):      # 慢动作、快动作；有的销售地区；6K/4K 照片的两种拍法
            off, on = self.plan(self.off, 0xBE, **why), self.plan(self.on, 0xBE, **why)
            self.assertEqual((off[self.LIMIT], on[self.LIMIT]), (seconds, 0), why)

    def test_what_is_not_a_limit_stays(self):
        """实时裁切本来就只录 20 或 40 秒；自动分段照选的长度分。"""
        for c in (self.off, self.on):
            self.assertEqual([self.plan(c, 0xBE, live_crop=n)[self.LIMIT] for n in (1, 2)], [20, 40])
            self.assertEqual([self.plan(c, 0xBE, split=n)[self.SPLIT] for n in range(5)], [0, 600, 300, 180, 60])


class Hdmi(unittest.TestCase):
    """HDMI 录制不断流。开录的时候原厂重新决定 HDMI 输出什么（0x066AD5FA）。"""
    PHOTO, VIDEO = 0, 2                                 # 模式拨盘：拍照档、创意视频
    CUT = None

    def setUp(self):
        self.off, self.on, unlocked = camera({}), camera({"video.hdmi": 1}), camera(UNLOCK)
        self.formats = sorted(allowed(unlocked, 0) | allowed(unlocked, 1))

    def prepare(self, c, quality, dial, recording):
        copy(c, 0x08AA45E0, QUALITIES, 222 * 40)
        c.w16(0x062AFABA, quality)
        for at, value in ((0x08CC54A9, dial), (0x08CC18D8, recording), (0x08CC4B76, ROWS[quality][1]), (SYSTEM_50, ROWS[quality][3] in PAL_RATES),
                          (0x08AA0CC4, 1), (0x08AA0C93, 1), (0x08AA0CDC, 1)):              # 接着显示器，正在取景
            c.w8(at, value)

    def output(self, c, quality, dial, recording):
        """交给 HDMI 硬件的整份参数，第三个字是分辨率；CUT 是切断。"""
        sent, cut = [], []
        self.prepare(c, quality, dial, recording)
        c.w8(0x08CA9751, 1)
        c.real = [(0x066AC000, 0x066C2800), (0x066416F0, 0x06641710), (0x067E6D00, 0x067E7300), (0x067FE670, 0x067FE690)]
        c.answers = {0x066B492A: quality, 0x066B48DA: ROWS[quality][1], 0x0682E594: lambda a: cut.append(a[0]), 0x0682F0A2: lambda a: sent.append(c.read(a[0], 76))}
        c.call(0x066AD5FA, 0, 1)
        self.assertEqual((len(sent), len(cut)), (1, 1))
        return self.CUT if cut[0] else struct.unpack("<19I", sent[0])

    def test_creative_video(self):
        """原厂只在用 6K 3:2 和 5.9K 时切断。打开以后开录前后一样；别的规格开不开都一样。"""
        self.assertLess(WIDE, set(self.formats))
        for quality in self.formats:
            before = self.output(self.off, quality, self.VIDEO, 0)
            self.assertIsNot(before, self.CUT)
            self.assertEqual(self.output(self.off, quality, self.VIDEO, 1), self.CUT if quality in WIDE else before, hex(quality))
            self.assertEqual([self.output(self.on, quality, self.VIDEO, recording) for recording in (0, 1)], [before, before], hex(quality))

    def test_starting_from_a_photo_mode(self):
        """在拍照档按录像键，输出从照片的 1080p 换成录像的分辨率，这一次切换不归它管。"""
        changed = set()
        for quality in self.formats:
            off, on = ([self.output(c, quality, self.PHOTO, recording) for recording in (0, 1)] for c in (self.off, self.on))
            self.assertEqual(off[0], on[0])
            self.assertEqual(off[1], self.CUT if quality in WIDE else on[1], hex(quality))
            self.assertIsNot(on[1], self.CUT, hex(quality))
            if on[0][2] != on[1][2]:
                changed.add(quality)
        self.assertEqual(changed, {q for q in self.formats if ROWS[q][2] != FHD}, "4K 以上的都会换")

    def plug_in(self, c, quality, dial, recording):
        """插上线：原厂记没记下，依次做了什么。"""
        self.prepare(c, quality, dial, recording)
        c.write(IN, b"\0\1\0\0")                        # 插上了
        c.w8(0x08CA9751, 0)                             # 原来没有插
        c.real = [(0x066441DA, 0x0664454E), (0x066B27A0, 0x066B2880), (0x066B7090, 0x066B70B4), (0x066B3B4C, 0x066B3B60), (0x066B3416, 0x066B341A), (0x066416F0, 0x06641710)]
        c.answers = {0x066B492A: quality, 0x066B48DA: ROWS[quality][1], 0x0663BBCE: 1, 0x06641332: 1, 0x066BE596: 1, 0x0681E696: 1,
                     0x067745BA: 1}                     # 准许使用 HDMI。不准的话原厂会记着，以后一直当作没有接上，开录时也就不去切断了
        c.calls.clear()
        c.call(0x066441DA, IN)
        return c.r8(0x08CA9751), [at for at, *_ in c.calls]

    def test_plugging_in_while_recording(self):
        """录到一半才插线：原厂录 6K 3:2、5.9K 时不理会，打开以后和别的规格一样接上。"""
        for case in itertools.product(self.formats, (self.PHOTO, self.VIDEO), (0, 1)):
            off, on = self.plug_in(self.off, *case), self.plug_in(self.on, *case)
            ignored = case[0] in WIDE and case[1:] == (self.VIDEO, 1)
            self.assertEqual((off[0], on[0]), (0 if ignored else 1, 1), case)
            self.assertEqual(off == on, not ignored)


def strengths(c, style, sharpness, noise, scene=0) -> dict:
    """清晰度、降噪两根滑杆照菜单里存的数给。真实的原厂代码先换算成第几档，再按档取强度，录像和照片各走各的路。"""
    def steps(site, *args):
        c.write(STEPS, bytes(0x400))
        c.call_site(site, STEPS, *args)

    def block(site):
        c.write(OUT, bytes(0x200))
        c.call_site(site, STEPS, OUT)
        return c.read(OUT, 0x200)

    def ratio(site):
        c.call_site(site, STEPS, OUT, OUT + 4)
        return Fraction(c.r16(OUT), c.r16(OUT + 4))
    c.real = [(0x06520000, 0x06530000), (0x06665000, 0x06667000), (0x067C0000, 0x067D0000)]
    c.answers = dict.fromkeys((0x06766AD0, 0x06766AF4, 0x0673CD50), ZERO)
    c.write(IN, bytes(0x1000))
    for at, value in ((0x1C4, style), (0x1D6, sharpness), (0x1D8, noise), (0x1EC, scene)):
        c.w8(IN + at, value)
    steps(0x06527974, IN)
    out = {"录像锐化": block(0x0652DDDC), "录像降噪": ratio(0x0652B6AC), "录像降噪的别的参数": block(0x0651E86A)}
    c.write(IN, bytes(0x1000))
    c.write(IN + 0x800, struct.pack("<7I", 9, ZERO, IN, IN, 0, 0, ZERO))
    for at, value in ((0x5A, style), (0x53, sharpness), (0x55, noise), (0, scene), (0x7E8, 0x16)):      # 0x16：强度由格调的滑杆决定
        c.w8(IN + at, value)
    steps(0x0652884A, IN + 0x800, ZERO)
    return {**out, "照片锐化": block(0x067CD852), "照片降噪": [ratio(at) for at in (0x067C7D26, 0x067C8602, 0x067C96AC)]}


def sharpening(block): return struct.unpack_from("<12H", block, 0x16)


class VLog(unittest.TestCase):
    """V-Log 零锐化零降噪。"""
    VLOG, LOWEST = (0x0A, 0x0B), 10                     # 原厂把这两个编号都当作 V-Log。它的滑杆存成 10 到 30，屏幕上是 0 到 +10
    OTHERS = sorted(set(range(0x28)) - set(VLOG))       # 别的格调存成 0 到 20，屏幕上是 −5 到 +5

    @classmethod
    def setUpClass(cls):
        cls.off, cls.on = camera({}), camera({"video.cinema": 1})

    def test_where_the_sliders_end(self):
        """菜单收哪些数，问原厂自己的函数：格调、哪一根（1 清晰度，3 降噪）、想改成多少。"""
        self.off.real = [(0x066A0000, 0x066A1000)]
        for style, item in itertools.product((0, 0x0A, 0x0B), (1, 3)):
            taken = [raw for raw in range(64) if self.off.call(0x066A0CB8, style, item, raw)]
            self.assertEqual(taken, list(range(10, 31) if style in self.VLOG else range(21)))

    def test_v_log_at_the_lowest(self):
        """滑杆在最低的 0：锐化原厂就是 0；降噪原厂还留着四分之一，打开以后没有了。两根滑杆各管各的。"""
        quarter = Fraction(32, 128)
        for style, sharpness in itertools.product(self.VLOG, range(10, 31)):
            off, on = (strengths(c, style, sharpness, self.LOWEST) for c in (self.off, self.on))
            for kind in ("录像锐化", "照片锐化"):
                self.assertEqual(any(sharpening(off[kind])), sharpness > self.LOWEST, (kind, sharpness))
            self.assertEqual((off["录像降噪"], off["照片降噪"]), (quarter, [quarter, quarter, 0]))
            self.assertEqual(on, {**off, "录像降噪": 0, "照片降噪": [0, 0, 0]})

    def test_v_log_above_the_lowest(self):
        """降噪滑杆一调高，就和原厂完全一样。"""
        for style, sharpness, noise in itertools.product(self.VLOG, (10, 11, 30), range(11, 31)):
            off, on = (strengths(c, style, sharpness, noise) for c in (self.off, self.on))
            self.assertGreater(min(off["录像降噪"], *off["照片降噪"]), 0)
            self.assertEqual(on, off, (style, sharpness, noise))

    def test_other_styles_do_not_change(self):
        for style, step in itertools.product(self.OTHERS, range(21)):
            off, on = (strengths(c, style, step, step) for c in (self.off, self.on))
            self.assertEqual(on, off, (style, step))
        for kind in ("录像锐化", "照片锐化"):
            self.assertTrue(any(sharpening(strengths(self.on, 0, 0, 0)[kind])), "标准格调的 −5 也不是 0，不能跟着 V-Log 变成 0")
        for style, scene in itertools.product(self.OTHERS, (0x20, 0x5E)):                               # 有的场景另有一份降噪参数，也按滑杆的档数取
            self.assertEqual(strengths(self.on, style, 0, 0, scene), strengths(self.off, style, 0, 0, scene), (style, scene))


class Temporal(unittest.TestCase):
    """关闭 3D 时域降噪。原厂把一帧的参数交给硬件以后，看强度表的第一项：是 0 就把 0x7B19D048 的第 12 位写成 1，跳过这一级。"""
    SWITCH, SKIP = 0x7B19D048, 1 << 12

    @classmethod
    def setUpClass(cls):
        cls.off, *cls.on = (cls.connect(camera(values)) for values in ({}, {"video.nr3d_off": 1}, {"video.cinema": 1}))     # V-Log 那一项也关掉 3D 降噪

    @classmethod
    def connect(cls, c):
        """接上那块硬件。"""
        c.uc.mem_map(cls.SWITCH & ~0xFFF, 0x1000)
        return c

    @classmethod
    def frame(cls, c, kind, mode, strength, before):
        """交给硬件的一帧：最后写进开关的数，以及中间交出去的每一份参数。"""
        c.real = [(0x06514F20, 0x06514FE4), (0x0675F21C, 0x0675F296)]
        c.w16(c.call(0x0675F288, kind) + 0x14C, strength)
        c.w32(cls.SWITCH, before)
        c.calls.clear()
        c.call(0x06514F20, kind, 0, mode)
        return c.r32(cls.SWITCH), list(c.calls)

    def test_it_is_always_skipped(self):
        for kind, mode, strength, before in itertools.product(range(10), range(3), (0, 1, 0xFFFF), (0, 0x12345678, 0xFFFFFFFF)):
            off, sent = self.frame(self.off, kind, mode, strength, before)
            self.assertEqual(off, before & ~self.SKIP if strength else before | self.SKIP)
            self.assertGreater(len(sent), 10)
            for c in self.on:
                self.assertEqual(self.frame(c, kind, mode, strength, before), (before | self.SKIP, sent), "别的位和别的参数都不变")

    def test_the_rest_of_the_noise_reduction_stays(self):
        """只关 3D 的那一项，不碰锐化和 2D 降噪。"""
        for style, step in ((0x0A, 10), (0x0A, 20), (0, 0), (0, 10), (0, 20)):
            self.assertEqual(strengths(self.on[0], style, step, step), strengths(self.off, style, step, step))


def usable(c, quality, pal) -> int:
    """用户选着这种画质，原厂真的去用哪一种：不能用的会换成别的。原厂从好几处去问，这里从其中一处进去。"""
    Screen(c, quality)
    c.answers.update({0x066B48DA: ROWS[quality][1], 0x066B6CFC: 0, 0x066B70B4: 0, 0x066B75F0: 1})      # 正用着它的封装；别的限制都没有
    c.w16(0x062AFABA, quality)
    c.w8(SYSTEM_50, pal)
    return c.call_site(0x0645ABCE, 0)


class FrameRates(unittest.TestCase):
    """放行 48、100、120p 的那两处帧率检查。查得不对，用户选的画质会被换成 1080p。"""
    def test_every_quality_is_answered_as_by_the_old_version(self):
        """写法和旧版不同，对每一种画质、两种制式，答案要一样。"""
        old = {int(at, 16): int(rest[1], 16) for at, kind, *rest in GOLDEN["video_unlock=1"] if 0x066B7898 <= int(at, 16) <= 0x066B78BA}
        self.assertEqual(len(old), 9)
        c = camera(UNLOCK)
        ours = {(quality, pal): usable(c, quality, pal) for quality in ROWS for pal in (0, 1)}
        for at, half in old.items():
            c.w16(at, half)
        c.uc.ctl_flush_tb()
        self.assertEqual(ours, {case: usable(c, *case) for case in ours})
        for quality, pal in ((0x9D, 0), (0xC6, 0), (0xC7, 1)):          # 4K 48p、1080p 120p、1080p 100p
            self.assertEqual((ours[quality, pal], usable(camera({}), quality, pal)), (quality, 0xBF if pal else 0xBE))


class Halfway(unittest.TestCase):
    """开和关的中途。挨着的几处一次写完；跨在两个 8 字节之间的只能写两次，别的核心这时可能正好走到那里，关机也可能停在中间。
    开、关一遍，把真的出现过的每一种样子都交给另一台相机，运行真实的原厂函数。结果只能是原厂的或者改好的；call_site() 会检查
    寄存器和栈；读过的地方只能是原厂或者改好以后本来就会读的，不能是别处。"""

    def moments(self, key, groups, count, look, prepare=lambda c: c) -> dict:
        """打开再关掉，这些组的每一种样子（一共 count 种）-> 那一刻的 {情形: (各项结果, 用到哪里)}。look(相机) 给出 (情形, 算出各项结果的函数)。
        用到哪里：读过的地方，加上执行过的那几处改动。"""
        halves = [h for name in groups for h in GROUPS[name].items]
        c, other, seen, used = camera({}), prepare(Camera(with_program=False)), {}, set()
        other.uc.hook_add(UC_HOOK_MEM_READ, lambda _, __, at, *___: None if STACK <= at < STACK + 0x40000 else used.add(at))
        for h in halves:
            other.uc.hook_add(UC_HOOK_CODE, lambda _, at, *__: used.add(at), begin=h.at, end=h.at)

        def now():
            looks = tuple(c.r16(h.at) for h in halves)
            if looks not in seen:
                c.leave_to(other, ())
                other.uc.ctl_flush_tb()                 # 内存换了，照旧内存翻译好的代码要丢掉
                seen[looks] = found = {}
                for case, run in look(other):
                    used.clear()
                    found[case] = run(), frozenset(used)
            return looks

        def turn_to(value):
            c.w8(SETTINGS_AT + INDEX[key], value)
            c.tick(2000)
            c.raw(up=1)
        for value in (1, 0):
            states(c, now, lambda: turn_to(value))
        self.stock, self.done = (tuple(getattr(h, name) for h in halves) for name in ("stock", "value"))
        self.places = {h.at for h in halves}
        self.assertLessEqual({self.stock, self.done}, set(seen))
        self.assertEqual(len(seen), count)
        return seen

    def check(self, seen, reached=True, skip=lambda looks, case: False):
        """reached：改的每一处，这些情形都真的用到过；为 False 是一处都用不到。"""
        for looks, found in seen.items():
            self.assertEqual(self.places & set().union(*(used for _, used in found.values())), self.places if reached else set(), "没有用到的话，结果对也说明不了什么")
            for case, (results, used) in found.items():
                if skip(looks, case):
                    continue
                (stock, by_stock), (done, by_done) = seen[self.stock][case], seen[self.done][case]
                for kind, value in results.items():
                    self.assertIn(value, (stock[kind], done[kind]), (kind, case, [hex(h) for h in looks]))
                self.assertLessEqual(used, by_stock | by_done, case)

    def test_hdmi(self):
        """两处在两个函数里，各管各的：只改好一处时，一处是新的，一处还是原厂的。"""
        hdmi = Hdmi()

        def look(c):
            for case in itertools.product((*sorted(WIDE), 0xBE), (Hdmi.PHOTO, Hdmi.VIDEO), (0, 1)):
                yield case, lambda: {"输出": hdmi.output(c, *case), "插线": hdmi.plug_in(c, *case)}
        seen = self.moments("video.hdmi", ("hdmi_live",), 3, look)
        cut = {case for case, (results, _) in seen[self.stock].items() if results["输出"] is Hdmi.CUT}
        self.assertEqual(cut, set(itertools.product(WIDE, (Hdmi.PHOTO, Hdmi.VIDEO), (1,))), "原厂的那一刻，开录就切断")
        self.check(seen)

    def test_v_log(self):
        def look(c):
            for case in ((0x0A, 10, 10), (0x0A, 10, 11), (0x0B, 11, 10), (0x0A, 30, 30), (0, 0, 0), (0, 10, 10), (0, 20, 20)):
                yield case, lambda: strengths(c, *case)
            for strength in (0, 1):
                yield strength, lambda: {"3D 降噪": Temporal.frame(c, 0, 0, strength, 0)}
        self.check(self.moments("video.cinema", ("cinema", "nr3d_off"), 3, look, Temporal.connect))

    def test_frame_rates(self):
        """PAL 写到一半时，25、50、100p 都答得对；别的帧率也放行了，接着由名单去查，答出来的仍是名单里有的，下一次再问就对了。"""
        rows = [row for row in ROWS.values() if row[1] in (MP4, MOV)]           # 别的封装，这台相机的菜单里没有
        sample = {quality for order in (1, -1) for quality in {(row[1], row[3]): row[0] for row in rows[::order]}.values()}     # 每种封装和帧率各挑两个

        def answer(c, quality, pal):
            got = usable(c, quality, pal)
            self.assertIn(got & 0x7FFF, allowed(c, pal), (hex(quality), pal))
            return {"画质": got}

        def look(c):
            for case in itertools.product(sorted(sample), (0, 1)):
                yield case, lambda: answer(c, *case)
        seen = self.moments("video.unlock", ("fps_ntsc", "fps_pal"), 4, look)       # NTSC 一次写完，PAL 分两次
        half = [looks for looks in seen if looks[4:] not in (self.stock[4:], self.done[4:])]
        self.assertEqual(len(half), 1)
        self.check(seen, skip=lambda looks, case: looks in half and case[1] and ROWS[case[0]][3] not in PAL_RATES)

    def test_full_frame_crop(self):
        """写到一半时宽是新的、高还是旧的。原厂有读法的各种尺寸、帧率和区域都走不到那一段，裁切一直不变。"""
        off = camera({})
        cases = [case for case in itertools.product({tuple(row[2:4]) for row in ROWS.values()}, (FULL, APSC, PIXEL)) if Sensor(off, *case[0], case[1]).mode]
        self.assertGreater(len(cases), 30)

        def look(c):
            for (size, rate), area in cases:
                yield (size, rate, area), lambda: {"裁切": Sensor(c, size, rate, area).crop}
        seen = self.moments("video.unlock", ("full60",), 3, look)
        self.check(seen, reached=False)
        self.assertEqual({case: found for case, (found, _) in seen[self.stock].items()}, {case: found for case, (found, _) in seen[self.done].items()})

    def test_live_view(self):
        """取景的模式表，第 0 行要写两次。写到一半的表，原厂照样换得过去，不用等：它提交的和核对的是同一张表。"""
        def look(c):
            for line in (0, 12):
                def start():
                    view = LiveView(c, line)
                    c.w32(REQUESTS, AGAIN)
                    self.assertTrue(view.switch())
                    return {"几帧换完": view.finish(), "读法和帧率": view.in_use[:3], "配置": view.in_use[3]}
                yield line, start
        seen = self.moments("view.hz120", ("view_120",), 4, look)
        self.check(seen)
        first = {(*found[0][0]["读法和帧率"], found[0][0]["配置"]) for found in seen.values()}
        self.assertEqual(first, {STOCK_60, HZ_120, (*HZ_120[:3], STOCK_60[3])}, "不会配置说是 120 帧、读的还是 60 帧：没有哪一行这样搭配")

    def test_a_core_stopped_inside_resumes_at_a_whole_instruction(self):
        """别的核心可能正好停在这几条中间。原厂的每条指令从哪里开始，换上的也有一条从那里开始，回来不会从半条指令执行。"""
        def starts(c, at, end):
            out = set()
            while at < end:
                out.add(at)
                at += 4 if c.r16(at) >> 11 >= 0b11101 else 2
            return out
        off, on = camera({}), camera(UNLOCK)
        for name in ("fps_ntsc", "fps_pal", "full60"):
            at = [h.at for h in GROUPS[name].items]
            self.assertLessEqual(starts(off, min(at), max(at) + 2), starts(on, min(at), max(at) + 2), name)


if __name__ == "__main__":
    unittest.main()
