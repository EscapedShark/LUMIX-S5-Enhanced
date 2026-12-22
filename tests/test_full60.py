"""全画幅 3K 60p：界面让不让选、传感器用哪种读法、裁切多大、录成多大，全部由真实的原厂代码回答。

原厂把这件事分成三段。界面任务判断哪些图像区域能用，算出最终生效的；成像那边按它去录像模式表里找一行，
行里写着传感器的读法，再算裁切；录制时有六个地方各自去要画面尺寸。这里把三段都跑一遍，和原厂的 30p 全画幅对照。"""
import struct
import unittest

import catalog
from catalog.model import Half, Word
from tests.camera import SCRATCH, STACK, VAR
from tests.helpers import INDEX, SETTINGS_AT, camera, changed
from tests.video import (APSC, BLOCKS, FHD, FULL, GROUPS, K59, MODES, OUT, P25, P30, P48, P50, P60, PARTS, PIXEL, ROOM, SITES, UHD, UNLOCK as ON,
                         Recorder, Screen, Sensor, break_one, imaging, use_view, words)
from tools import stock, thumb

SIZE, LEFT, SOURCE = (2944, 1664), 1536, (5888, 3328)   # 录成多大；左边一块多宽；裁切
NTSC_FULL, NTSC_120, PAL_FULL = 0x10000000 | 44, 0x10000000 | 41, 0x10010000 | 25       # 我们加的几行的模式号
STOCK_ROW, SLOW = 0x10000000 | 38, 0x18000000 | 44      # 原厂的最后一行；慢动作用的是别的表


class Choosing(unittest.TestCase):
    def test_full_frame_becomes_available(self):
        for quality in (0x9B, 0x9C, 0x809B, 0x809C):                    # 4K 10bit 60p、50p；最高位是同一规格的 APS-C 版
            off, on = Screen({}, quality), Screen(ON, quality)
            self.assertEqual((off.allowed, off.in_effect), ([APSC, PIXEL], [PIXEL, APSC, PIXEL]), "原厂选了全画幅也会换成逐像素")
            self.assertEqual((on.allowed, on.in_effect), ([FULL, APSC, PIXEL], [FULL, APSC, PIXEL]))

    def test_other_qualities_are_as_before(self):
        """4K 8bit、C4K、MP4 的 60/50p，C4K 48p，4K 30p、24p，1080p，5.9K，6K，变形宽银幕。4K 48p 和 C4K 50p 见 test_wide。"""
        for quality in (0x9F, 0x809F, 0xA0, 0x8B, 0x808B, 0x93, 0x8D, 0xF9, 0xFA, 0x9E, 0xA1, 0xA2, 0xA8, 0xBE, 0xC6, 0xCC, 0xF1, 0xF4, 0xED, 0xB5):
            off, on = Screen({}, quality), Screen(ON, quality)
            self.assertEqual((on.allowed, on.in_effect), (off.allowed, off.in_effect), hex(quality))

    def test_a_smaller_lens_still_gets_a_choice(self):
        """APS-C 镜头盖不满全画幅，用不了；但和原厂一样，菜单不变灰，仍能在 APS-C 和逐像素之间选。"""
        for quality in (0x9B, 0x9C):
            off, on = Screen({}, quality, 1), Screen(ON, quality, 1)
            self.assertEqual((on.allowed, on.in_effect, on.greyed), (off.allowed, off.in_effect, off.greyed))
            self.assertNotIn(FULL, on.allowed)

    def test_not_offered_while_anything_is_missing(self):
        """表里没有那一行却让用户选到的话，相机查不到读法，会黑屏。所以缺任何一处，四种全画幅规格都不放行，关机停在哪一步都一样。"""
        for part in (*PARTS, "full_pick"):
            for it in GROUPS[part].items:
                c = camera(ON)
                break_one(c, it)
                for quality in (0x9B, 0x9C, 0x9D, 0x8C):
                    with self.subTest(part, at=hex(it.at), quality=hex(quality)):
                        s = Screen(c, quality)
                        self.assertEqual((s.allowed, s.in_effect), ([APSC, PIXEL], [PIXEL, APSC, PIXEL]))


class Reading(unittest.TestCase):
    def test_the_whole_width_is_read(self):
        for rate, slow, fps in ((P60, P30, 60), (P50, P25, 50)):
            with self.subTest(fps=fps):
                s, half = Sensor(ON, UHD, rate), Sensor({}, UHD, slow)
                self.assertEqual((s.rate, s.crop, s.complaints), (fps, SOURCE, []))
                self.assertEqual((s.size, s.flags), (half.size, half.flags), "尺寸和区域的标志与一半帧率的全画幅一样")
                self.assertEqual(s.drive, Sensor({}, FHD, rate).drive, "传感器的读法就是 1080p 60/50p 全画幅的那种")
                self.assertEqual(s.drive[0], 18)
                self.assertEqual(s.equivalent(), half.equivalent(), "等效焦距也和 30p 一样")
                self.assertTrue(all(half.crop[k] * 0.98 < s.crop[k] <= half.crop[k] for k in (0, 1)), "没有超出原厂的裁切，也几乎一样宽")
                self.assertEqual(Sensor(ON, UHD, rate, PIXEL).equivalent(), Sensor({}, UHD, rate, PIXEL).equivalent(), "逐像素仍按中间 3984 宽算")

    def test_without_it_the_stock_finds_nothing(self):
        """原厂认得这个编号，只是表里没有：所以没备好之前绝不能放行。"""
        s = Sensor({}, UHD, P60)
        self.assertEqual((s.row, s.mode, s.complaints[-1]), (0x0F, 0, 0x1F0F))

    def test_nothing_is_scaled(self):
        """两两合并后正好是要录的尺寸，图像处理来多大就出多大。原厂 4K 60p 先处理成 3272×1844 再放大。"""
        self.assertEqual(tuple(n // 2 for n in SOURCE), SIZE)
        c = Sensor(ON, UHD, P60).c
        frame, source = OUT + 0x200, OUT + 0x300
        for size, out in (((3984, 2240), (3272, 1844)), (SIZE, SIZE)):
            c.write(frame, bytes(0x80))
            c.w32(frame + 0x0C, OUT)
            c.write(source, struct.pack("<II", *size))
            c.call(0x06794E60, OUT + 0x400, source, frame)
            self.assertEqual(struct.unpack("<II", c.read(OUT + 0x400, 8)), out)


class Recording(unittest.TestCase):
    def test_every_place_gives_the_same_size(self):
        for rate in (P60, P50):
            self.assertEqual(Recorder(ON, rate).sizes, {SIZE})
            self.assertEqual(Recorder({}, rate).sizes, {(3840, 2160)}, "原厂")

    def test_other_areas_are_still_4k(self):
        for area in (APSC, PIXEL):
            on, off = Recorder(ON, area=area), Recorder({}, area=area)
            self.assertEqual(on.sizes, {(3840, 2160)})
            for hook in BLOCKS:
                self.assertEqual(on.table(hook), off.table(hook), "连指针都是原厂的")

    def test_other_formats_are_untouched(self):
        on, off = Recorder(ON), Recorder({})
        for mode in (0x0F3, 0x1049, 0x104A, 0x1050, 0x1060, 0x1061, 0x1066, 0x2006):    # H.264、C4K 60p、5.9K、4K 48p、MP4 的 4K 60p、ALL-I
            self.assertEqual([*(on.table(hook, mode) for hook in BLOCKS), on.codec(mode)], [*(off.table(hook, mode) for hook in BLOCKS), off.codec(mode)], hex(mode))
        for kind in (0x26C, 0x2A2, 0x2AF, 0x2BD, 0x2BE, 0x2BF):
            self.assertEqual(on.file(kind), off.file(kind), hex(kind))

    def test_photos_are_left_alone(self):
        """录像停在我们的规格上，再去拍 4K 照片、6K 照片：设置里还是那种录像，问的却是照片的画面。只有正在录的那一种编号该变。
        16:9 的 4K 照片和 4K 录像一样大，只能靠编号分清；分错了，画面按 3K 缩好，文件却照 4K 编，照片就坏了。"""
        video, photo = 3, 6
        for size, rate in ((UHD, P60), (UHD, P50), (K59, P48), (K59, P50)):
            for state in (0, 2):                                        # 拍照档、录像
                on, off = Recorder(ON, rate, size=size, state=state), Recorder({}, rate, size=size, state=state)
                self.assertEqual((off.frame(video), off.frame(photo)), ((3840, 2160), (3840, 2160)), "原厂两种一样大")
                changed_kinds = {kind for kind in range(0x20) if on.frame(kind) != off.frame(kind)}
                self.assertEqual(changed_kinds, set(on.frames), (size, rate, state))
                self.assertEqual({on.frame(kind, fixed=1) for kind in range(0x20)}, {(1920, 1080)}, "有一处只要 1080p，不看编号")

    def test_only_in_full_frame_at_these_rates(self):
        """尺寸、图像区域、帧率的所有组合里，只有这几种录成我们的尺寸：4K 60/50p，还有成像那边当作 5.9K 的 48p 和 50p（见 test_wide）。"""
        r, ours = Recorder(ON), {0x2BC: [], 0x2BE: [], 0x2AF: []}
        for size in range(13):                                          # 原厂规格表里出现过的全部尺寸和帧率
            for rate in range(10):
                for area in (FULL, APSC, PIXEL):
                    imaging(r.c, size, rate, area)
                    for kind, found in ours.items():
                        if r.file(kind) != ((4096, 2160) if kind == 0x2AF else (3840, 2160)):
                            found.append((size, rate, area))
        self.assertEqual(ours, {0x2BC: [(UHD, P50, FULL), (UHD, P60, FULL)], 0x2BE: [(K59, P48, FULL)], 0x2AF: [(K59, P50, FULL)]})

    def test_all_or_nothing(self):
        """编码器初始化在另一个分区里，万一那处调用被原厂重新载入冲掉，几处也不能一半 3K 一半 4K。别的地方同理。"""
        for it in (it for part in PARTS for it in GROUPS[part].items):
            with self.subTest(hex(it.at)):
                r = Recorder(ON)
                break_one(r.c, it)
                self.assertEqual(r.sizes, {(3840, 2160)})
                r.c.tick(2000)
                r.c.raw(up=1)
                self.assertEqual(r.sizes, {SIZE}, "下一次核对就补回来")

    def test_the_file_is_finished_as_it_was_started(self):
        """在拍照档按红键录像：停下来时取景马上切回照片，而文件还在收尾。"""
        self.assertEqual(Recorder(ON, state=0).sizes, {SIZE})

    # ---- 参数怎样由宽高算出来 ----
    ENCODER, TILES, TUNING = 0x065AF25C, 0x065B14D0, 0x065A3D40
    SPLIT = {0x1024: (1920, 17), 0x1049: (2048, 17), 0x1062: (1664, 20), 0x1050: (2944, 26), 0x1052: (3072, 31), 0x1054: (2688, 28)}   # 编号 -> 左边一块多宽，每段几格

    @staticmethod
    def tiles_for(width, height, left, part):
        """照 4K 60p 的分块参数改成别的尺寸。"""
        t = words(0x06A0E054, 96)
        t[0], t[17], t[18] = left // 32 << 16 | 2, part << 16 | part, part
        for k, v in ((54, left), (62, left), (88, left), (64, width - left), (90, width - left), (56, width), (66, width)):
            t[k] = v
        for k in (55, 57, 65, 67, 89, 91):
            t[k] = height
        return t

    @staticmethod
    def halves(width, height):
        """分成上下两片时：各多少行（每行 16），第二片从第几块开始。"""
        first = height // 32
        return first, -(-height // 32), width // 16 * first

    def test_the_rule_reproduces_the_stock_tables(self):
        """用原厂其他尺寸证明这套算法：改完和原厂自己的逐字相同。"""
        off, sizes = Recorder({}), set()
        for mode, (left, part) in self.SPLIT.items():
            encoder, tiles, tuning = (off.table(hook, mode)[1] for hook in BLOCKS)
            width, height = encoder[8:10]
            sizes.add((width, height))
            self.assertEqual(tiles, self.tiles_for(width, height, left, part), (width, height))
            self.assertEqual(tuning[459:463], [left, height, width - left, height], (width, height))
            self.assertEqual(part, -(-height // 32 // 4), "上下分 4 段")
            if (width, height) != (3328, 2496):                         # 原厂这一条留着 2160 行的数，说明 H.265 不看它们
                self.assertEqual((encoder[21], encoder[23], encoder[24]), self.halves(width, height), (width, height))
            self.assertEqual((left % 128, width % 64, height % 16), (0, 0, 0))
        self.assertEqual(len(sizes), 6)

    def test_our_tables_follow_the_rule(self):
        self.assertEqual((LEFT % 128, SIZE[0] % 128, SIZE[1] % 128), (0, 0, 0))
        for rate in (P60, P50):
            on, off = Recorder(ON, rate), Recorder({}, rate)
            self.assertEqual(on.table("video_tiles")[1], self.tiles_for(*SIZE, LEFT, SIZE[1] // 32 // 4))
            ours, theirs = on.table("video_encoder")[1], off.table("video_encoder")[1]
            first, second, start = self.halves(*SIZE)
            theirs[8:10], theirs[21], theirs[23], theirs[24] = SIZE, first, second, start
            self.assertEqual(ours, theirs, "除了尺寸，码率、级别、GOP 都和原厂 4K 60p 一样")
            ours, theirs = on.table("video_tuning")[1], off.table("video_tuning")[1]
            theirs[459:463] = LEFT, SIZE[1], SIZE[0] - LEFT, SIZE[1]
            self.assertEqual(ours, theirs)

    def test_no_size_parameter_is_forgotten(self):
        """录制器按编码的编号取 15 份参数。拿帧率和码率相同、只有尺寸不同的两种原厂编码逐字比较，不同的字就是跟着尺寸走的，正好是我们改的那些。"""
        getters = set()
        for at in range(0x06547BA4, 0x06548142, 2):                     # 录制器取参数的那一段代码
            jump = thumb.decode_branch(at, stock.u32(at)) if stock.u16(at) & 0xF800 == 0xF000 else None
            if jump and 0x065A0000 <= jump[0] < 0x065B4000:
                getters.add(jump[0])
        self.assertEqual(len(getters), 15)
        lengths = {self.TUNING: 467, 0x065A4E00: 436, 0x065A57B2: 1, 0x065A6742: 3, 0x065A76BC: 1, 0x065A862E: 13, 0x065A95F4: 69, 0x065AA474: 2, self.TILES: 96,
                   0x065AB5B2: 5, 0x065AC688: 18, 0x065AE180: 16, self.ENCODER: 29, 0x065B04D2: 3}
        self.assertEqual(getters - set(lengths), {0x065AD7B6}, "这一个只返回一个数，下面单独比")
        ours = {(self.TILES, k) for k in (0, 17, 18, 54, 55, 56, 57, 62, 64, 65, 66, 67, 88, 89, 90, 91)}
        ours |= {(self.ENCODER, k) for k in (8, 9, 21, 23, 24)} | {(self.TUNING, k) for k in (459, 460, 461, 462)}
        memory, gop = {(self.ENCODER, 3), (0x065B04D2, 2)}, {(0x065AB5B2, 3)}   # 内存用量，变小时不用改；GOP 长度表的地址，内容一样
        c = Recorder({}).c
        read = lambda get, mode: struct.unpack(f"<{lengths[get]}I", c.read(c.call(get, mode), 4 * lengths[get]))
        found = set()
        for one, other in ((0x1054, 0x1056), (0x1024, 0x1049)):         # 5.4K 和 5.9K 30p；4K 和 C4K 60p
            self.assertEqual(c.call(0x065AD7B6, one), c.call(0x065AD7B6, other))
            for get in lengths:
                found |= {(get, k) for k, (a, b) in enumerate(zip(read(get, one), read(get, other))) if a != b}
        self.assertEqual(found - memory - gop, ours)


class Switching(unittest.TestCase):
    """开和关：取景正用着我们加的行时不撤，但马上不让选。"""
    REVIEW = (0x066B16D6, 0x0645CED6)
    FAR = SITES["video_codec_size"][0]                  # 在另一个分区里的那处

    def set(self, c, values):
        for key, v in values.items():
            c.w8(SETTINGS_AT + INDEX[key], v)
        c.tick(2000)
        c.raw(up=1)

    def installed(self, c, group):
        """这一组每一处都不是原厂的了。"""
        return all(c.r16(it.at) == it.value if isinstance(it, Half) else c.r32(it.at) != stock.u32(it.at) for it in GROUPS[group].items)

    def untouched(self, c, group):
        return all(c.r16(it.at) == it.stock if isinstance(it, Half) else c.r32(it.at) == stock.u32(it.at) for it in GROUPS[group].items)

    def ready(self, c):
        """两张表都加长了，读法、裁切、尺寸也都改了。"""
        return [c.r32(MODES + ROOM * k + 4) for k in (0, 1)] == [46, 27] and all(self.installed(c, g) for g in PARTS)

    def test_a_part_that_is_not_loaded_yet(self):
        """编码器那个分区还没载入：内容不认识，那一组不写，也不放行。载入以后自己补上。"""
        s = Screen({}, 0x9B)
        c = s.c
        c.real.clear()
        word = c.r32(self.FAR)
        c.w32(self.FAR, 0)
        self.set(c, ON)
        refused = c.diag("groups_refused")
        self.assertEqual({g.name for k, g in enumerate(catalog.GROUPS) if refused[k // 32] >> k % 32 & 1}, {"sizes"})
        c.real.append((0x06450000, 0x066C0000))
        self.assertNotIn(FULL, s.allowed)
        c.real.clear()
        c.w32(self.FAR, word)
        self.set(c, {})
        self.assertTrue(self.ready(c) and self.installed(c, "full_pick"))
        self.assertEqual(c.diag("groups_refused"), (0, 0))
        c.real.append((0x06450000, 0x066C0000))
        self.assertIn(FULL, s.allowed)

    def test_the_stock_reviews_its_settings_once(self):
        c = camera({})
        count = lambda: [sum(at == f for at, *_ in c.calls) for f in self.REVIEW]
        for value, times in ((1, 1), (1, 1), (0, 2), (0, 2)):
            self.set(c, {"video.unlock": value})
            c.raw(up=1)
            self.assertEqual(count(), [times] * 2)
        self.set(c, {"video.menu": 1})
        c.raw(up=1)
        self.assertEqual(count(), [2, 2], "别的功能用不着")

    def test_nothing_is_taken_away_while_in_use(self):
        for now, target in ((NTSC_FULL, 0), (PAL_FULL, 0), (NTSC_120, 0), (STOCK_ROW, NTSC_FULL), (NTSC_FULL, STOCK_ROW)):
            with self.subTest(now=hex(now), target=hex(target)):
                c = camera(ON)
                use_view(c, now, target)
                self.set(c, {"video.unlock": 0})
                self.assertTrue(self.untouched(c, "full_pick"), "马上不让选")
                self.assertTrue(self.ready(c), "但相机还没换走，先留着")
                c.raw(up=1)
                self.assertTrue(self.ready(c))
                use_view(c, STOCK_ROW)
                c.raw(up=1)
                self.assertEqual(changed(c), set(), "换走之后的下一次按键就撤掉")

    def test_it_can_be_turned_on_again_while_waiting(self):
        c = camera(ON)
        use_view(c, NTSC_FULL)
        self.set(c, {"video.unlock": 0})
        self.set(c, ON)
        self.assertTrue(self.ready(c) and self.installed(c, "full_pick"))

    def test_only_our_rows_hold_it(self):
        for mode in (0, STOCK_ROW, SLOW, 0x10010000 | 21, 0x30000000 | 44):
            c = camera(ON)
            use_view(c, mode)
            self.set(c, {"video.unlock": 0})
            self.assertEqual(changed(c), set(), hex(mode))


if __name__ == "__main__":
    unittest.main()
