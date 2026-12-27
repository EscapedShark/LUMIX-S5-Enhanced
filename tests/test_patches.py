"""补丁：引擎的行为，以及和旧版逐字节对照。"""
import json
import struct
import unittest
from unittest import mock

from unicorn import UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_CPSR, UC_ARM_REG_R0

import catalog
from catalog import stock as sym
from catalog.model import Call, Group, Half, Insert
from tools import layout, stock, thumb
from tests.camera import ALIAS, BACK, IMG_END, IMG, LEFT, RIGHT, ROOT, SCRATCH, STACK, VAR, base_images, info
from tests.helpers import INDEX, SETTINGS_AT, camera, changed, turn
from tests.video import APSC, FULL, PIXEL, QUALITIES, copy

GOLDEN = json.loads((ROOT / "tests/golden/old_firmware.json").read_text(encoding="utf-8"))
CALLS = [(g.name, it) for g in catalog.GROUPS for it in g.items if isinstance(it, (Call, Insert))]


def setting_for(group):
    """打开哪一项会用到这个改动组。"""
    return next({s.key: len(s.values) - 1} for s in catalog.SETTINGS for groups in s.needs.values() if group in groups)


def together(group) -> list:
    """一组里同在一个对齐的 8 字节里的几处；只有一处的不算。"""
    blocks = {}
    for it in group.items:
        if isinstance(it, Half):
            blocks.setdefault(it.at // 8, []).append(it)
    return [halves for halves in blocks.values() if len(halves) > 1]


def states(c, look, change) -> list:
    """change 期间，我们的每条指令执行之前，look() 依次是什么；连着一样的只记一次。关机可能停在其中任何一刻。"""
    seen = [look()]

    def step(*_):
        if (now := look()) != seen[-1]:
            seen.append(now)
    h = c.uc.hook_add(UC_HOOK_CODE, step, begin=layout.BOOT_AT, end=layout.LOADER_STATE - 1)
    c.uc.ctl_flush_tb()                                 # 已经翻译过的代码块不会自动带上新钩子
    c.limit = 0
    change()
    c.uc.hook_del(h)
    c.uc.ctl_flush_tb()
    step()
    return seen

# 新设置的取值 -> 旧版里等价的取值
SAME_AS_OLD = {
    ("video.unlock", 1): "video_unlock=1", ("video.unlimited", 1): "video_unlimit_rec=1",
    ("video.hdmi", 1): "video_hdmi_mode=1", ("video.cinema", 1): "cinema_mode=1",
    ("video.nr3d_off", 1): "video_3dnr_off=1", ("video.menu", 1): "video_menu_preset=2", ("video.menu", 3): "video_menu_preset=3",
    ("view.hz120", 1): "flash120_mode=2", ("card.fast_playback", 1): "sd_playback_fix=1",
}
# 没有可比的：旧版的 LUT 只改显示，现在改的是图像处理（test_lut）；旧版的“仅官方”并不筛选；旧版没有降码率（test_rate），也没有 48p 的两种尺寸可选（test_wide）；
# 格式化保护和连拍的钩子换了位置，运行真实的原厂代码来检查（test_storage、test_burst）；旧版也没有人脸追焦和对焦记录（test_focus、test_focuslog）。
NOT_AS_OLD = {("video.menu", 2), ("video.unlock", 2), ("video.hevc_rate", 1), ("video.hevc_rate", 2), ("card.format_guard", 1), ("burst.dial2", 1), ("burst.electronic", 1), ("burst.electronic", 2), ("burst.afc", 1), ("burst.afc", 2),
              ("color.on", 1), ("focus.face", 1), ("focus.log", 1)}
# 有意与旧版不同的地方：“解锁录像格式”还带着旧版没有的 4K 47.95p 和几种全画幅规格（test_full60、test_wide）；真 24.00p 和 ALL-I 拿掉了，原因写在 firmware/features/video.c 开头。
# 120Hz 取景多接一处调用，管从对焦读法换回来（test_view）。
FULL_FRAME, NEW_QUALITY = ("class_48p", "sizes", "full60", "wide_sensor", "wide", "full_pick"), 0x9D
ADDED = {("video.unlock", 1): {at for g in catalog.GROUPS if g.name in FULL_FRAME for it in g.items for at in ((it.at,) if isinstance(it, Half) else (it.at, it.at + 2))},
         ("video.cinema", 1): {0x065255F2}, ("view.hz120", 1): {0x06664348, 0x0666434A}}
# 旧版改过、现在写法不同或者不改了的地方，结果由 test_effects 用真实的原厂代码核对。两处帧率检查换了写法，写到一半时也不会答错；
# V-Log 只换跳转表里的一格，旧版的另外几处，有的原厂本来就是 0，有的别的格调也在用。
REWRITTEN = {("video.unlock", 1): {0x066B7898, 0x066B789A, 0x066B789C, 0x066B789E, 0x066B78A0, 0x066B78B4, 0x066B78B6, 0x066B78B8, 0x066B78BA},
             ("video.cinema", 1): {0x06524AA8, 0x06524AAA, 0x06524AAC, 0x065256B4, 0x065256B6, 0x065256B8, 0x0652DA84, 0x067C936A, 0x067C936C, 0x067C936E, 0x067CD284}}
# 传感器模式表后面各多出两行：全画幅 60/50p，21:9 48p 和 50p。所以条目数大一些；前面的内容照样逐字节比较。
LONGER = {0x06FB077C: 2, 0x06FB0784: 2}


class AgainstOldFirmware(unittest.TestCase):
    def table(self, c, at, text):
        """我们的指针指向的内容，写成和答案同样的形式。旧版没有的那一种规格略过。"""
        to = c.r32(at) & ~ALIAS & 0xFFFFFFFF
        self.assertTrue(layout.OURS[0] <= to < layout.OURS[1])
        if ":" in text:
            rows = struct.iter_unpack("<4H", c.read(to, 8 * 100))
            out = []
            for q, f, *_ in rows:
                if q == 0xFFFF:
                    break
                if q & 0x7FFF != NEW_QUALITY:
                    out.append(f"{q:04x}:{f:04x}")
            return " ".join(out)
        if " " in text:
            h = struct.unpack("<200H", c.read(to, 400))
            return " ".join(f"{q:04x}" for q in h[:h.index(0xFFFF)] if q & 0x7FFF != NEW_QUALITY)
        return c.read(to, len(text) // 2).hex()

    def stock_first(self, at, text):
        """旧版的放行名单把新增的规格排在原厂的前面，现在排在后面（为什么见 test_wide）：原厂的照原厂的次序，新增的照旧版的次序。别的表不变。"""
        if ":" in text or " " not in text:
            return text
        start, own, old = stock.u32(at), [], text.split()
        while (q := stock.u16(start + 2 * len(own))) != 0xFFFF:
            own.append(f"{q:04x}")
        self.assertLessEqual(set(own), set(old))
        return " ".join(own + [q for q in old if q not in own])

    def same_menu(self, c, at, text):
        """旧版直接改列表本身；我们的列表不动，在原厂复制它的时候筛选。比较复制出来的结果：规格相同，
        旧目录里有的那些次序也相同（旧目录漏了 12 种，排在最后；1080p 120/100p 也排在最后）。"""
        c.real = [(0x06651F7E, 0x06651FA0)]
        to = SCRATCH + 0xD000
        c.call_site(0x06693104, to, c.r32(at))
        ours = [q for q, *_ in struct.iter_unpack("<4H", c.read(to, 8 * 100))]
        ours, theirs = ours[:ours.index(0xFFFF)], [int(x[:4], 16) for x in text.split()]
        self.assertEqual(sorted(ours), sorted(theirs))
        known = {0x92, 0x93, 0x94, 0xFE, 0x96, 0x9B, 0x9C, 0x9F, 0xA0, 0xA1, 0xA2, 0xA8, 0xBE, 0xBF, 0xCC, 0xCD}
        self.assertEqual([q for q in ours if q & 0xFF in known], [q for q in theirs if q & 0xFF in known])

    def test_every_value_changes_what_it_changed_before(self):
        covered = {(s.key, v) for s in catalog.SETTINGS for v in range(1, len(s.values)) if s.needs}
        self.assertEqual(covered, set(SAME_AS_OLD) | NOT_AS_OLD, "每个会改动相机的取值都要有对照")
        for (key, value), old in SAME_AS_OLD.items():
            with self.subTest(key=key, value=value):
                c, rewritten = camera({key: value}), REWRITTEN.get((key, value), set())
                now, expected = changed(c), set()
                self.assertLessEqual(rewritten, {int(at, 16) for at, *_ in GOLDEN[old]})
                for at, kind, *rest in GOLDEN[old]:
                    at = int(at, 16)
                    if at in rewritten:
                        continue
                    if kind == "half":
                        expected.add(at)
                        self.assertEqual(c.r16(at) - LONGER.get(at, 0), int(rest[1], 16), hex(at))
                    elif kind == "data":
                        if key == "video.menu" and ":" in rest[1]:
                            self.same_menu(c, at, rest[1])
                        else:
                            self.assertEqual(self.table(c, at, rest[1]), self.stock_first(at, rest[1]), hex(at))
                        expected |= {h for h in (at, at + 2) if h in now}
                    elif kind == "call":
                        to, link = thumb.decode_branch(at, c.r32(at))
                        self.assertTrue(link and layout.OURS[0] <= to < layout.OURS[1], hex(at))
                        self.assertEqual(stock.u32(at), thumb.encode_branch(at, int(rest[1], 16), True), "原厂目标")
                        expected |= {h for h in (at, at + 2) if h in now}
                    else:
                        self.fail(f"引擎还不支持 {kind}")
                self.assertLessEqual(now - expected, ADDED.get((key, value), set()) | rewritten)
                self.assertEqual(expected - now, set())

    def test_uncached_alias_sees_the_same(self):
        c = camera({"video.cinema": 1})
        for g in catalog.GROUPS:
            if g.name == "cinema":
                for h in g.items:
                    self.assertEqual(c.r16(h.at | ALIAS), h.value)


class Engine(unittest.TestCase):
    def set(self, c, key, value):
        """像菜单那样改一个设置，再让程序对账（取景画面里定期核对）。"""
        c.w8(SETTINGS_AT + INDEX[key], value)
        c.tick(2000)
        c.raw(up=1)

    def test_everything_off_is_the_stock_firmware(self):
        c = camera({})
        img = bytearray(c.img)
        at = VAR["gui_sem_inner"] - IMG                 # 原厂自己在运行时填的两个信号量编号
        img[at:at + 8] = base_images()["03_program.bin"][at:at + 8]
        for name, start in (("03_program.bin", 0x06280000), ("07_postboot3.bin", 0x07707000)):
            data = base_images()[name]
            n = layout.LOADER_TABLE - start if name.startswith("03") else len(data)
            self.assertTrue(img[start - IMG:start - IMG + n] == data[:n], name)
        self.assertEqual(c.diag("patch_writes"), 0)

    def test_on_and_off_again_leaves_nothing_behind(self):
        c = camera({s.key: len(s.values) - 1 for s in catalog.SETTINGS})
        self.assertTrue(changed(c))
        self.assertEqual(c.diag("groups_refused"), (0, 0))
        for s in catalog.SETTINGS:
            self.set(c, s.key, 0)
        self.assertEqual(changed(c), set())
        self.assertEqual(c.diag("groups_on"), (0, 0))

    def test_only_the_difference_is_written(self):
        c = camera({"video.unlock": 1, "video.menu": 1})
        before = c.diag("patch_writes")
        self.set(c, "video.unlimited", 1)
        self.assertEqual(c.diag("patch_writes") - before, 1)
        self.set(c, "video.unlimited", 1)
        self.assertEqual(c.diag("patch_writes") - before, 1, "没有变化就不写")

    def test_ready_before_allowed(self):
        """先备好模式表、读法和尺寸，再放行；先不放行，再撤。关机停在中间，也不会放行了却没有读法。"""
        words = lambda *names: {it.at & ~3 for g in catalog.GROUPS if g.name in names for it in g.items}
        ready = words("modes_ntsc", "modes_pal", "sizes", "full60", "wide_sensor", "wide")
        allowed = words("fps_ntsc", "fps_pal", "class_hfr", "class_48p", "full_pick", "lists")
        c, order = camera({}), []
        hooks = c.on_write([(IMG, IMG_END), (IMG | ALIAS, IMG_END | ALIAS)], lambda pc, at, value: order.append(at & ~3))
        for value, first, second in ((1, ready, allowed), (0, allowed, ready)):
            order.clear()
            c.w8(SETTINGS_AT + INDEX["video.unlock"], value)
            c.tick(2000)
            c.raw(up=1)
            self.assertLessEqual(first | second, set(order))
            self.assertLess(max(i for i, at in enumerate(order) if at in first), min(i for i, at in enumerate(order) if at in second), value)
        for hook in hooks:
            c.uc.hook_del(hook)

    def test_a_block_is_written_at_once(self):
        """挨着的几处多半是同一段代码。同在一个对齐的 8 字节里的，装和撤的每一刻都是全旧或者全新。"""
        for s in catalog.SETTINGS:
            needs = {name for names in s.needs.values() for name in names}
            blocks = [halves for g in catalog.GROUPS if g.name in needs for halves in together(g)]
            if not blocks:
                continue
            c = camera({})
            look = lambda: [tuple(c.r16(h.at) for h in halves) for halves in blocks]
            seen = states(c, look, lambda: self.set(c, s.key, len(s.values) - 1)) + states(c, look, lambda: self.set(c, s.key, 0))
            for halves, now in zip(blocks, zip(*seen)):
                self.assertEqual(set(now), {tuple(h.stock for h in halves), tuple(h.value for h in halves)}, f"{s.key} {halves[0].at:#x}")

    def test_every_core_gets_to_see_it(self):
        """四个核心各有各的缓存。每一处都关着中断写：写进缓存，把这一行赶出去，再绕过缓存写一遍，等它写到；一批都写完，
        才让所有核心丢掉旧指令。少一步，别的核心就可能一直执行旧的，或者先看到后写的。"""
        c, steps = camera({}), []
        needs = next(names for s in catalog.SETTINGS if s.key == "video.unlock" for names in s.needs.values())
        places = {it.at // 8 for g in catalog.GROUPS if g.name in needs for it in g.items}
        wait, forget = ("等写到",), ("丢掉旧指令",)
        masked = lambda: bool(c.uc.reg_read(UC_ARM_REG_CPSR) & 0x80)

        def step(*now):
            if steps[-1:] != [now]:                     # 一条指令写两个字，会报两次
                steps.append(now)

        def instruction(uc, at, size, _):
            code = int.from_bytes(uc.mem_read(at, size), "little")
            if code == 0x8F4FF3BF:                      # dsb sy
                step(*wait)
            elif code & 0x0FFFFFFF == 0x0F3EEE07:       # mcr p15, 0, rN, c7, c14, 1
                step("赶出缓存", uc.reg_read(UC_ARM_REG_R0 + (code >> 28)) // 32, masked())
            elif code & 0x0FFFFFFF == 0x0F11EE07:       # mcr p15, 0, rN, c7, c1, 0
                step(*forget)
        c.uc.hook_add(UC_HOOK_CODE, instruction, begin=layout.BOOT_AT, end=layout.LOADER_STATE - 1)
        for what, alias in (("写", 0), ("绕过缓存写", ALIAS)):
            c.on_write([(IMG | alias, IMG_END | alias)], lambda _, at, __, what=what: at // 8 in places and step(what, at // 8, masked()))
        c.uc.ctl_flush_tb()
        for value in (1, 0):
            steps.clear()
            self.set(c, "video.unlock", value)
            order = [s[1] for s in steps if s[0] == "写"]
            self.assertEqual(set(order), places)
            begin = steps.index(("写", order[0], True))
            self.assertEqual(steps[begin:steps.index(forget, begin) + 1],
                             [s for at in order for s in (("写", at, True), wait, ("赶出缓存", at // 4, True), wait, ("绕过缓存写", at, True), wait)] + [forget])

    # 离得这么近，却跨在两个对齐的 8 字节之间，只能分两次写：4K 全画幅的裁切、PAL 帧率检查、取景的模式表。
    # 中间那一刻为什么无害，写在目录里，test_effects.Halfway 用真实的原厂代码跑过。
    TWO_WRITES = {0x0653D64A, 0x066B78B8, 0x06FAF808}

    def test_what_takes_two_writes_is_known(self):
        found = set()
        for g in catalog.GROUPS:
            at = sorted(it.at for it in g.items if isinstance(it, Half))
            found |= {b for a, b in zip(at, at[1:]) if b - a < 8 and a // 8 != b // 8}
        self.assertEqual(found, self.TWO_WRITES, "新加的要先弄清中间那一刻有没有害")
        self.assertFalse([at for at in found if at % 32 == 0], "不在同一条指令缓存行里，别的核心还会看到别的搭配")

    def test_shared_groups_stay_while_someone_needs_them(self):
        c = camera({"video.cinema": 1, "video.nr3d_off": 1})
        at = 0x06514FBC
        self.set(c, "video.cinema", 0)
        self.assertEqual(c.r16(at), 0xE006)
        self.set(c, "video.nr3d_off", 0)
        self.assertEqual(c.r16(at), 0xD006)

    def test_a_group_with_an_unknown_word_is_not_touched(self):
        c, at = camera({}), 0x066B78B6
        c.w16(at, 0x1234)
        self.set(c, "video.unlock", 1)
        group = next(i for i, g in enumerate(catalog.GROUPS) if g.name == "fps_pal")
        self.assertTrue(c.diag("groups_refused")[0] >> group & 1)
        self.assertEqual(c.diag("refused_at"), at)
        self.assertEqual(c.diag("refused_word"), 0x1234)
        for h in catalog.GROUPS[group].items:
            self.assertEqual(c.r16(h.at), 0x1234 if h.at == at else h.stock, "整组都没有写")
        self.assertEqual(c.r16(0x067E6DD0 + 4 * 0xC6), 0x03FC, "别的组照常生效")

    def test_reloaded_stock_data_is_made_good(self):
        c = camera({"video.unlock": 1})
        at = 0x067E6DD0 + 4 * 0x9D
        c.w16(at, 0x03FA)                               # 原厂把这张表重新载入了
        c.tick(2000)
        c.raw(up=1)
        self.assertEqual(c.r16(at), 0x03FC)

    def test_nothing_changes_while_recording(self):
        c = camera({})
        c.w8(VAR["recording"], 1)
        self.set(c, "video.unlimited", 1)
        self.assertEqual(changed(c), set())
        c.w8(VAR["recording"], 0)
        c.tick(2000)
        c.raw(up=1)
        self.assertEqual(changed(c), {0x068261B6})

    def test_pointer_is_written_before_the_longer_count(self):
        """模式表：装的时候先换指针再加长，撤的时候先改短再换回，别的核心任何时刻都不会读过界。"""
        c = camera({})
        log = []
        c.on_write([(0x06FB0778 | a, 0x06FB0788 | a) for a in (0, ALIAS)], lambda _, at, __: log.append(at))
        order = lambda: list(dict.fromkeys(log))
        self.set(c, "video.unlock", 1)
        self.assertEqual(order(), [0x06FB0778, 0x06FB077C, 0x06FB0780, 0x06FB0784])
        log.clear()
        self.set(c, "video.unlock", 0)
        self.assertLess(order().index(0x06FB077C), order().index(0x06FB0778))
        self.assertLess(order().index(0x06FB0784), order().index(0x06FB0780))


class CallSites(unittest.TestCase):
    """把原厂的一条 BL 换成我们的函数。"""
    ARGS = {"burst_arm": (), "burst_wait": (VAR["shot"], 1, 0, 0), "burst_hold": (1, 8), "card_remount": (0, 0),
            "video_copy_menu": (SCRATCH + 0xD000, SCRATCH + 0xC000), "video_field_ratio": (2,),
            "video_full_frame": (0x9B,), "video_encoder": (0x1024,), "video_tiles": (0x1024,), "video_tuning": (0x1024,), "video_quant": (0x1061,), "video_level": (0x1061,),
            "video_settings": (SCRATCH + 0xC000, SCRATCH + 0xD000), "video_crop": (SCRATCH + 0xC000, 2, 0, 0), "video_aspect": (), "video_first_line": (0, 1), "video_file_size": (0x2BC, SCRATCH + 0xD000, SCRATCH + 0xD004),
            "video_codec_size": (SCRATCH + 0xC000, SCRATCH + 0xD000, SCRATCH + 0xD004), "video_frame_size": (0, 3, SCRATCH + 0xC000, SCRATCH + 0xD000),
            "video_rate": (1, 2, 3, 4), "video_format_rate": (0x2BC,), "video_rate_text": (0x9B, SCRATCH + 0xD000, 2),
            "lut_photo": (SCRATCH + 0xD000, SCRATCH + 0xE000), "lut_view": (SCRATCH + 0xD000, SCRATCH + 0xE000), "ui_on_fn": (0x12, 0xE7), "lut_key": (0, 0),
            "focus_frame": (), "focus_locked": (), "focus_wobble": (3,), "focus_log": (), "view_rate": ()}

    REGS = {"video_aspect": {"r9": SCRATCH + 0xE000}, "video_rate": {"r4": SCRATCH + 0xE000, "r5": SCRATCH + 0xE000},
            "focus_wobble": {"r4": SCRATCH + 0xE000}, "lut_key": {"r7": 0xE7}}      # 那一处用到的别的寄存器

    def test_every_hook_runs_from_its_call_site(self):
        """每个钩子都真的从原厂的调用点进去一次，call_site() 会检查寄存器、栈和中断。新增钩子时在 ARGS 里补上参数。"""
        self.assertEqual({it.hook for _, it in CALLS}, set(self.ARGS))
        for group, it in CALLS:
            with self.subTest(it.hook):
                c, entered = camera(setting_for(group)), []
                at = info()["symbols"][it.hook] & ~1
                c.uc.hook_add(UC_HOOK_CODE, lambda *_: entered.append(it.hook), begin=at, end=at)
                c.w32(STACK + 0x3F000, SCRATCH + 0xD000)            # video_crop 的第五个参数在栈顶
                if getattr(it, "link", True):
                    c.call_site(it.at, *self.ARGS[it.hook], **self.REGS.get(it.hook, {}))
                else:                                           # 中转：我们的函数直接回到最初的调用者
                    c.real = [(it.at, it.at + 4)]
                    c.call(it.at, *self.ARGS[it.hook])
                self.assertEqual(entered, [it.hook])

    def test_a_call_is_written_by_a_single_instruction(self):
        """关机可能停在任意一条指令上：任何时候看，那条 BL 要么是原厂的，要么是我们的。"""
        for group, it in CALLS:
            on = setting_for(group)
            c = camera({})
            key, value = next(iter(on.items()))

            def flip(to):
                c.w8(SETTINGS_AT + INDEX[key], to)
                c.tick(2000)
                c.raw(up=1)
            seen = states(c, lambda: c.r32(it.at), lambda: flip(value)) + states(c, lambda: c.r32(it.at), lambda: flip(0))
            self.assertEqual(set(seen), {stock.u32(it.at), camera(on).r32(it.at)}, it.hook)
            self.assertEqual(thumb.decode_branch(it.at, camera(on).r32(it.at)), (info()["symbols"][it.hook] & ~1, getattr(it, "link", True)), "换过去的还是同一种指令")

    def test_what_an_older_version_left_is_recognised(self):
        """换了新版程序后，原厂内存里还是跳到旧版函数的指令：打开就换成新的，关掉就换回原厂的。别处的跳转不碰。"""
        for hook in ("video_copy_menu", "video_file_size"):             # 一处 BL，一处 B.W
            group, it = next((g, it) for g, it in CALLS if it.hook == hook)
            (key, value), = setting_for(group).items()
            for to, known in ((layout.MAIN_AT + 0x100, True), (it.to + 0x100, False)):
                for wanted in (value, 0):
                    with self.subTest(hook, to=hex(to), wanted=wanted):
                        c = camera({})
                        left = thumb.encode_branch(it.at, to, it.link)
                        c.w32(it.at, left)
                        c.w8(SETTINGS_AT + INDEX[key], wanted)
                        c.tick(2000)
                        c.raw(up=1)
                        ours = thumb.encode_branch(it.at, info()["symbols"][hook], it.link)
                        self.assertEqual(c.r32(it.at), left if not known else ours if wanted else stock.u32(it.at))

    def test_a_call_that_cannot_be_written_at_once_is_rejected(self):
        from tools import generate
        across = Group("across", "", (Call(0x063EAD66, 0x064272F0, "burst_arm"),))
        with mock.patch.object(catalog, "GROUPS", (*catalog.GROUPS, across)), self.assertRaisesRegex(generate.CatalogError, "没法一次写完"):
            generate.check()

    def test_two_short_instructions_are_never_replaced(self):
        """换掉的那一刻，别的核心可能正好停在两条 2 字节的指令中间，回来就从新指令的后一半开始执行。"""
        from tools import generate
        halves = Group("halves", "", (Insert(0x065C1538, 0x21092010, "video_aspect"),))      # movs r0,#16；movs r1,#9
        with mock.patch.object(catalog, "GROUPS", (*catalog.GROUPS, halves)), self.assertRaisesRegex(generate.CatalogError, "两条 2 字节"):
            generate.check()

    def test_the_drawing_task_never_sees_half_a_call(self):
        """绘制任务一开机就会执行这条 BL，更不能停在一半。"""
        c = camera({}).open_menu()
        at, seen = sym.GUI_RECV_SITE, set()
        start = info()["symbols"]["poke32"] & ~1                # 这里面写；之后的每条指令都会看到写的结果
        c.uc.hook_add(UC_HOOK_CODE, lambda *_: seen.add(c.r32(at)), begin=start, end=layout.LOADER_STATE - 1)
        c.uc.ctl_flush_tb()
        c.limit = 0
        ours = c.r32(at)
        c.key(BACK)
        self.assertEqual(seen, {ours, thumb.encode_branch(at, 0x067EA67A, True)})
        self.assertFalse(c.hooked())


class QualityList(unittest.TestCase):
    """录像规格菜单由原厂代码自己重建。这里真正执行原厂的那几个函数。"""
    REFRESH, REBUILD, LIVE = 0x0668CFAA, 0x066930B6, 0x08A6836C

    def rows(self, c):
        out = []
        for q, state, *_ in struct.iter_unpack("<HB5s", c.read(self.LIVE, 8 * 100)):
            if q == 0xFFFF:
                return out
            out.append((q, state))
        self.fail("列表没有结尾")

    def prepared(self, values, pal=False, container=6, area=FULL, in_use=0, limited=0, small_lens=0):
        def setup(c):
            c.w16(VAR["quality"], in_use)
            c.real = [(0x0668CF00, 0x0668D260), (0x06692F80, 0x06693240), (0x06651E00, 0x06652000), (0x06462800, 0x06462D00), (0x0645DC00, 0x0645DE00), (0x0645D7C4, 0x0645D7C6),
                      (0x066B2800, 0x066B2900), (0x066B709C, 0x066B70B4), (0x067E6D00, 0x067E7200)]
            c.answers = {0x066B48DA: container, 0x066B7308: limited, 0x0668642E: small_lens, 0x066B75F0: 1}    # 6 = MOV；是否只放行 1080p；装着 APS-C 镜头；没有筛选
            c.w8(0x08CC59EC, int(pal))
            c.w8(0x08CC5485, area)
            copy(c, 0x08AA45E0, QUALITIES, 222 * 40)    # 录像规格表
            for at, menu in ((0x08A68B6C, (0x92, 0x94, 0x95, 0x96)), (0x08A68C84, (0x93, 0xFE, 0xFF))):     # 原厂开机时建好的模板
                c.write(at, b"".join(struct.pack("<4H", q, 0x0101, 0, 0) for q in menu) + struct.pack("<4H", 0xFFFF, 0, 0, 0))
        return camera(values, setup)

    def test_new_qualities_appear_and_can_be_chosen(self):
        c = self.prepared({"video.unlock": 1})
        rows = dict(self.rows(c))
        for q in (0xED, 0xF1, 0x8B, 0xC6, 0x92):
            self.assertEqual(rows.get(q), 4, f"{q:#x} 应在列表里并且可选")
        self.assertIn(0x80ED, rows)
        rows = dict(self.rows(self.prepared({"video.unlock": 1}, area=PIXEL)))
        self.assertEqual([rows.get(q) for q in (0x808B, 0x8092, 0xED, 0xC6)], [4, 4, 4, 4], "PIXEL/PIXEL 时放行的是另一份；6K、5.9K 和 120/100p 没有另一份，照旧")
        self.assertFalse({q & 0x7FFF for q in rows} & set(sym.FORBIDDEN_QUALITIES), "5.4K 片门绝不能出现")

    def test_what_a_small_lens_rules_out(self):
        """README 写着的：装 APS-C 镜头时，6K 3:2 和 5.9K 在列表里是灰的（2），别的照样能选（4）。图像区域选哪一种，都不影响我们加的规格。"""
        for pal, ours, large in ((False, {0xED, 0xF4, 0xF1, 0x8B, 0xC6, 0x9D}, {0xED, 0xF4, 0xF1}), (True, {0xF3, 0x8C, 0xC7}, {0xF3})):
            for area in (FULL, APSC, PIXEL):
                for small_lens in (0, 1):
                    rows = dict(self.rows(self.prepared({"video.unlock": 1}, pal=pal, area=area, small_lens=small_lens)))
                    self.assertEqual({q: max(rows[q], rows.get(q | 0x8000, 0)) for q in ours}, {q: 2 if small_lens and q in large else 4 for q in ours}, (pal, area, small_lens))

    def test_forbidden_qualities_never_get_in(self):
        """在相机上会黑屏挂死的规格，菜单里不能有，两种制式的放行名单里也不能有。"""
        for pal in (False, True):
            for unlock in range(3):
                for menu in range(4):
                    c = self.prepared({"video.unlock": unlock, "video.menu": menu}, pal=pal)
                    c.call(self.REFRESH)                    # 都关着时没有人请原厂重建
                    found = {q & 0x7FFF for q, _ in self.rows(c)}
                    for pointer in (0x06462C34, 0x06462C40):
                        h = struct.unpack("<200H", c.read(c.r32(pointer) & ~ALIAS & 0xFFFFFFFF, 400))
                        allowed = {q & 0x7FFF for q in h[:h.index(0xFFFF)]}
                        self.assertGreater(len(allowed), 10)
                        found |= allowed
                    self.assertFalse(found & set(sym.FORBIDDEN_QUALITIES), (pal, unlock, menu))

    def test_pal_gets_its_own_list(self):
        c = self.prepared({"video.unlock": 1}, pal=True)
        rows = dict(self.rows(c))
        self.assertEqual({q for q in (0xF3, 0x8C, 0xC7, 0x93) if rows.get(q) == 4}, {0xF3, 0x8C, 0xC7, 0x93})
        self.assertNotIn(0xED, rows)

    def test_turning_it_off_restores_the_stock_list(self):
        c = self.prepared({"video.unlock": 1})
        self.assertIn(0xED, dict(self.rows(c)))
        c.w8(SETTINGS_AT + INDEX["video.unlock"], 0)
        c.tick(2000)
        c.raw(up=1)
        c.raw(up=1)
        self.assertEqual([q for q, _ in self.rows(c)], [0x92, 0x94, 0x95, 0x96])

    def test_every_setting_takes_effect_at_once(self):
        """列表已经在用时，再打开或关掉哪一项，都要重建一份。"""
        for key, quality in (("video.unlock", 0xED), ("video.unlock", 0x9D)):
            c = self.prepared({"video.menu": 1})
            for value in (1, 0):
                c.w8(SETTINGS_AT + INDEX[key], value)
                c.tick(2000)
                c.raw(up=1)
                c.raw(up=1)
                self.assertEqual(quality in dict(self.rows(c)), bool(value), (key, value))

    EVERY = {"video.unlock": 1}

    def menu(self, mode, values=None, **kw):
        return [q for q, _ in self.rows(self.prepared({**(self.EVERY if values is None else values), "video.menu": mode}, **kw))]

    def test_sorted_menu_has_the_same_rows_in_order(self):
        for pal in (False, True):
            plain, tidy = self.menu(0, pal=pal), self.menu(1, pal=pal)
            self.assertNotEqual(plain, tidy)
            self.assertEqual(sorted(plain), sorted(tidy))
            for q in {q & 0xFF for q in tidy}:                          # 裁切版本紧跟在后面
                if q | 0x8000 in tidy:
                    self.assertEqual(tidy.index(q | 0x8000), tidy.index(q) + 1)
        tidy = self.menu(1)
        groups = [(0xED,), (0xF4, 0xF1), (0x8B, 0x92), (0x94, 0x95), (0x96, 0x97), (0x9B, 0x9F), (0x9D,),
                  (0xA1, 0xA5), (0xA8, 0xA7), (0xC6,), (0xBE, 0xC0), (0xCC, 0xCE), (0xD1, 0xD2)]
        self.assertEqual([q for q in tidy if not q & 0x8000], [q for g in groups for q in g])

    def test_stock_only_menu_hides_everything_we_added(self):
        for pal, stock_rows in ((False, {0x92, 0x94, 0x95, 0x96, 0x97, 0x9B, 0x9F, 0xA1, 0xA5, 0xA8, 0xA7, 0xBE, 0xC0, 0xCC, 0xCE, 0xD1, 0xD2}),
                                (True, {0x93, 0xFE, 0xFF, 0x9C, 0xA0, 0xA2, 0xA6, 0xBF, 0xC1, 0xCD, 0xCF})):
            rows = self.menu(2, pal=pal)
            self.assertEqual({q & 0xFF for q in rows}, stock_rows)
            self.assertEqual(len(rows), 2 * len(stock_rows))

    def test_cinema_menu_matches_the_stock_description_of_each_quality(self):
        """“电影精选”：4K 以上的 10bit 和 120/100p。按镜像里原厂自己的规格表核对。"""
        table, end = {}, 0x070C7220                                     # 每条 10 个字，以 0x8100 结尾
        for at in range(end - 220 * 40, end, 40):
            quality, _, size, rate, _, _, _, _, _, ten_bit = struct.unpack("<10I", b"".join(stock.u32(at + 4 * i).to_bytes(4, "little") for i in range(10)))
            table[quality] = (size >= 5 and ten_bit) or rate in (8, 9)                          # 尺寸 4 为 1080p；帧率 100、119.88
        for pal in (False, True):
            rows = {q & 0xFF for q in self.menu(0, pal=pal)}
            self.assertGreater(len(rows), 10)
            self.assertEqual({q & 0xFF for q in self.menu(3, pal=pal)}, {q for q in rows if table[q]})

    def test_when_the_stock_limits_the_choice_nothing_is_filtered_away(self):
        """有的场合原厂只放行 4 种 1080p 规格，而“电影精选”里一种都没有。"""
        for pal, allowed in ((False, {0xC0, 0xCC, 0xBE, 0xCE}), (True, {0xC1, 0xBF, 0xCD, 0xCF})):
            for mode in (0, 1, 2, 3):
                rows = self.rows(self.prepared({**self.EVERY, "video.menu": mode}, pal=pal, limited=1))
                self.assertEqual({q for q, state in rows if state == 4}, allowed, (pal, mode))

    def test_the_filter_changes_only_after_recording(self):
        """录像中改的设置要等录完才生效，这期间原厂可能重建列表。"""
        c = turn(self.prepared({**self.EVERY, "video.menu": 1}), "video.menu", times=0)
        c.w8(VAR["recording"], 1)
        c.key(RIGHT)
        c.call(self.REFRESH)
        self.assertEqual([q for q, _ in self.rows(c)], self.menu(1))
        c.w8(VAR["recording"], 0)
        c.raw(up=1)
        self.assertEqual([q for q, _ in self.rows(c)], self.menu(2))
        c.w8(VAR["recording"], 1)                                       # 改了又改回来
        c.key(RIGHT)
        c.call(self.REFRESH)
        c.key(LEFT)
        c.w8(VAR["recording"], 0)
        c.raw(up=1)
        self.assertEqual([q for q, _ in self.rows(c)], self.menu(2))

    def test_the_quality_in_use_is_never_hidden(self):
        for mode in (1, 2, 3):
            for in_use in (0xED, 0x80F1, 0xC6, 0x8092, 0xD2):
                self.assertIn(in_use, self.menu(mode, in_use=in_use))

    def test_filtered_rows_can_still_be_chosen(self):
        rows = dict(self.rows(self.prepared({**self.EVERY, "video.menu": 3})))
        self.assertEqual([rows.get(q) for q in (0xED, 0x8B, 0xC6, 0x94)], [4, 4, 4, 4])

    def test_other_containers_are_copied_as_they_are(self):
        template = [0x21, 0x8021, 0x23, 0x8023]

        def fill(c): c.write(0x08A68AE4, b"".join(struct.pack("<4H", q, 0x0101, 0, 0) for q in template) + struct.pack("<4H", 0xFFFF, 0, 0, 0))
        for mode in (0, 1, 2, 3):
            c = self.prepared({**self.EVERY, "video.menu": mode}, container=5)
            fill(c)
            c.call(self.REFRESH)
            self.assertEqual([q for q, _ in self.rows(c)], template)

    def test_menu_follows_the_setting_at_once(self):
        c = turn(self.prepared({**self.EVERY, "video.menu": 0}), "video.menu", times=0)
        for mode in (1, 2, 3, 0):
            c.key(RIGHT)
            self.assertEqual([q for q, _ in self.rows(c)], self.menu(mode))

    def test_refresh_is_asked_for_once(self):
        c = camera({"video.unlock": 1})
        c.raw(up=1)
        self.assertEqual(sum(at == self.REFRESH for at, *_ in c.calls), 1)


class Catalog(unittest.TestCase):
    def test_every_item_is_checked_against_the_stock_image(self):
        from tools import generate
        generate.check()
        for g in catalog.GROUPS:
            for it in g.items:
                if isinstance(it, Half):
                    self.assertEqual(stock.u16(it.at), it.stock)


if __name__ == "__main__":
    unittest.main()
