"""断电扫描：在每一次状态变化之前断电，重启后一切都要正常。

每当我们的代码将要改动内存、或将要调用原厂函数，就把此刻的内存和存储卡交给另一台相机，
由它重启并检查，然后原来的相机接着往下跑。默认均匀抽取一部分断电点；S5_CUTS=all 检查
每条指令在每次回调里的前两次和最后一次执行。"""
import json
import os
import subprocess
import sys
import traceback
import unittest
from collections import defaultdict
from pathlib import Path

import catalog
from tests.camera import BACK, BITS, DOWN, INFO, LEFT, NEXT, OK, PREVIOUS, RIGHT, UP, Camera, program
from tests.helpers import NO_SETTINGS, Cards, camera, changed, choose, effect, flags, on_card, row_of, settings, settings_file, turn, wrong_glyphs
from tests.video import Follower
from tools import layout, lut

MENU, DISP = 1, BITS[INFO]
CUTS = os.environ.get("S5_CUTS", "150")
JOBS = max(2, (os.cpu_count() or 4) // 3)               # 几个流程同时跑


class Sweep:
    start = steps = valid = None            # 起始状态；操作；断电后允许的几种设置
    files = None                            # 卡上另外的文件

    def run_all(self, c):
        seen = [settings(c)]
        for step in self.steps:
            step(c)
            self.follow(c)
            seen.append(settings(c))
        assert all(v in seen for v in self.valid), "没有断电时，也没有走到过其中的某一种设置"

    def booted(self, c):
        """刚开机，我们的程序还没有轮到。"""

    def follow(self, c):
        """原厂的界面和成像跟着走。"""

    def trace(self):
        """所有断电点：第几个事件 -> 在哪条指令。只留每次回调里各指令的前两次和最后一次。"""
        c = self.start()
        writers = c.writers(lambda: self.run_all(c))
        touched = c.touched
        c, events, calls = self.start(), [], [0]
        real = c.call

        def counted(*a):
            calls[0] += 1
            return real(*a)
        c.call = counted
        c.watch(writers, lambda at: events.append((calls[0], at)))
        self.run_all(c)
        seen = defaultdict(list)
        for n, e in enumerate(events):
            seen[e].append(n)
        points = sorted({n for ns in seen.values() for n in (*ns[:2], ns[-1])})
        if CUTS != "all" and len(points) > int(CUTS):
            points = points[::len(points) // int(CUTS)]
        return writers, points, events, touched | c.touched

    def check(self, c):
        """断电之后。"""
        c.restart()
        self.booted(c)
        c.stock_frame()
        c.tick(6000)                        # 断在开机的第一个回调里时认不出是新的开机，要等锁过期
        c.live_view()                       # 松开按键：收尾和保存都在这里
        self.follow(c)
        c.run(100)                          # 绘制任务第一次经过：归还呈现用的挂钩
        now = settings(c)
        assert now in self.valid, f"设置既不是之前也不是之后：{now}"
        assert effect(c) == self.effects[self.valid.index(now)], "补丁与设置不一致"
        assert c.diag("groups_refused") == (0, 0)
        assert not flags(c)["unsaved"], "没有保存"
        c.open_menu()
        c.key(DOWN)
        assert (c.ui()["view"], c.ui()["cursor"]) == (MENU, 1), f"菜单不正常：{c.ui()}"
        assert b"\x1f\xf8" * 4 not in c.shown[c.surfaces[0]][::4096], "菜单没有画满"
        c.key(BACK)
        assert wrong_glyphs(c)[1] == [], "解到一半的字被当成解好了"
        assert not c.hooked(), "挂钩没有归还"
        assert c.bad_handles == 0, "用了上一次开机的图"
        assert on_card(c.card["A"]) == now, "卡上的文件与内存不一致"

    def part(self, k):
        """检查第 k 份断电点，返回 (检查了几处, [(哪里, 为什么)])。"""
        self.effects = [effect(camera(v, files=self.files)) for v in self.valid]
        writers, points, events, touched = self.trace()
        todo, failed, n, victim = set(points[k::JOBS]), [], [0], Camera()
        c = self.start()

        def on_step(at):
            i, n[0] = n[0], n[0] + 1
            if i not in todo:
                return
            c.leave_to(victim, touched | victim.touched)
            try:
                self.check(victim)
            except Exception:
                failed.append((f"第 {i} 个事件（第 {events[i][0]} 次回调，{at:#x}）", traceback.format_exc()))
        c.watch(writers, on_step)
        self.run_all(c)
        assert n[0] == len(events), "两遍走得不一样"
        return len(todo), failed

    def test_every_cut_is_recovered_from(self):
        code = f"import json; from tests.test_power_cut import {type(self).__name__} as S; print(json.dumps(S().part(%d)))"
        parts = [subprocess.Popen([sys.executable, "-c", code % k], cwd=Path(__file__).parent.parent,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for k in range(JOBS)]
        done, failed = 0, []
        for p, (out, err) in [(p, p.communicate()) for p in parts]:
            self.assertEqual(p.returncode, 0, err)
            n, bad = json.loads(out)
            done, failed = done + n, failed + bad
        self.assertGreater(done, 50)
        self.assertFalse(len(failed), f"{done} 处断电中 {len(failed)} 处没有恢复，例如" + "".join(f"\n{a}\n{b}" for a, b in failed[:3]))


def device(key):
    """在“本机”页走到某一行。"""
    def go(c):
        c.key(PREVIOUS)
        for _ in range(row_of(key)[1]):
            c.key(DOWN)
    return go


BEFORE = {**NO_SETTINGS, "video.menu": 1}
FIRST = {**BEFORE, "video.unlimited": 1}
BOTH = {**FIRST, "video.unlock": 1}
FACTORY = {**BOTH, "video.menu": 2}
EVERYTHING = {**{s.key: len(s.values) - 1 for s in catalog.SETTINGS}, "color.lut": catalog.LUTS[0].number}      # 最后一个 LUT 是卡上的，这里的卡上没有


class Changing(Sweep, unittest.TestCase):
    """打开菜单，改三项（后两项要重建画质列表），关闭，回到取景并保存。"""
    start = staticmethod(lambda: camera(BEFORE))
    steps = (lambda c: c.open_menu(), lambda c: c.key(DOWN), lambda c: c.key(RIGHT), lambda c: c.key(UP),
             lambda c: c.key(RIGHT), lambda c: c.key(UP), lambda c: c.key(RIGHT), lambda c: c.key(BACK), lambda c: c.live_view())
    valid = (BEFORE, FIRST, BOTH, FACTORY)


class Hooking(Sweep, unittest.TestCase):
    """在“连拍”页打开一项：要把三处原厂调用改到我们的函数上。"""
    start = staticmethod(lambda: camera(BEFORE).open_menu())
    steps = (lambda c: c.key(NEXT), lambda c: c.key(NEXT), lambda c: c.key(RIGHT), lambda c: c.key(BACK), lambda c: c.live_view())
    valid = (BEFORE, {**BEFORE, "burst.dial2": 1})


class Widening(Sweep, unittest.TestCase):
    """打开“解锁录像格式”，换一档，再关上：模式表、读法、裁切、二十多处调用要一起来、一起走，还要重建画质列表、请原厂重新评估设置。"""
    start = staticmethod(lambda: turn(camera(BEFORE), "video.unlock", times=0))
    steps = (lambda c: c.key(RIGHT), lambda c: c.key(BACK), lambda c: c.live_view(),
             lambda c: turn(c, "video.unlock"), lambda c: c.key(RIGHT), lambda c: c.key(BACK), lambda c: c.live_view())
    valid = tuple({**BEFORE, "video.unlock": v} for v in (0, 1, 2))


class Leaving(Sweep, unittest.TestCase):
    """正用着 21:9 48p，先换成 4K 那一档，再关掉。原厂跟着重新评估、换走取景，然后才撤改动。
    停在哪一步都一样：开机时有读法，不黑屏；最后原厂知道的，和内存里实际有的一致。"""
    QUALITY = 0x9D
    valid = tuple({**BEFORE, "video.unlock": v} for v in (1, 2, 0))
    steps = (lambda c: c.key(RIGHT), lambda c: c.key(BACK), lambda c: c.live_view(),
             lambda c: turn(c, "video.unlock"), lambda c: c.key(BACK), lambda c: c.live_view())

    def start(self):
        c = camera(self.valid[0])
        self.booted(c)
        return turn(c, "video.unlock", times=0)

    def booted(self, c):
        c.follower = Follower(c, self.QUALITY)

    def follow(self, c):
        for _ in range(2):                  # 请它评估、它换走取景、再撤
            c.follower.follow(c)
            c.tick(2000)
            c.raw(up=1)

    def check(self, c):
        super().check(c)
        assert Follower(c, self.QUALITY).now == c.follower.now, "原厂还以为是原来的样子"


class Leaving50(Leaving):
    """正用着 21:9 50p：走的是 PAL 那张表，原厂关掉以后退到 APS-C，不是换成 1080p。"""
    QUALITY = 0x8C


class Colouring(Sweep, unittest.TestCase):
    """用着卡上的 LUT：换一个，改强度，关上再打开，再重新读取设置（连同 LUT 文件）。"""
    files = {layout.LUT_FILE: lut.card_file([(f"L{n}", lut.Lut.unpack(raw)) for n, raw in enumerate(lut.builtin()[:3])])}
    CARD = catalog.color.CARD
    valid = tuple({**BEFORE, "color.on": on, "color.lut": value, "color.strength": part}
                  for on, value, part in ((1, CARD, 0), (1, CARD + 1, 0), (1, CARD + 1, 1), (0, CARD + 1, 1)))
    start = classmethod(lambda S: camera(S.valid[0], files=S.files).open_menu())
    steps = (lambda c: c.key(NEXT), lambda c: c.key(DOWN), lambda c: c.key(RIGHT), lambda c: c.key(DOWN), lambda c: c.key(RIGHT),
             lambda c: (c.key(UP), c.key(UP)), lambda c: c.key(RIGHT), lambda c: c.key(LEFT), lambda c: c.key(BACK), lambda c: c.live_view(),
             lambda c: c.open_menu(), lambda c: c.key(PREVIOUS), device("reload"), lambda c: c.key(OK), lambda c: c.key(BACK), lambda c: c.live_view())


class Recovering(Sweep, unittest.TestCase):
    """开着菜单、有没保存的改动时关机；重启后的恢复过程里再次断电。"""
    valid = (FIRST,)
    steps = (lambda c: c.stock_frame(), lambda c: c.live_view(), lambda c: c.run(100))

    @staticmethod
    def start():
        c = camera(BEFORE).open_menu()
        c.key(DOWN)
        c.key(RIGHT)
        c.restart()
        return c


class Holding(Sweep, unittest.TestCase):
    """按住 DISP 开机：等着看按得够不够久，然后把全部改动撤掉。停在哪一步，下一次开机都照旧。"""
    valid = (EVERYTHING,)
    steps = (lambda c: c.raw(down=DISP), lambda c: c.tick(1000), lambda c: c.stock_frame(), lambda c: c.tick(1000), lambda c: c.stock_frame(),
             lambda c: c.raw(up=DISP), lambda c: c.live_view())

    @staticmethod
    def start():
        c = camera(EVERYTHING)
        c.restart()
        return c

    def run_all(self, c):
        super().run_all(c)
        assert changed(c) == set(), "没有断电时，这一次应当一项都没打开"


class Loading(Sweep, unittest.TestCase):
    """装上电池后的第一次载入，所有功能都开着。底座的加载器上了锁就不再重试：断在它记下“已载入”之前，之后是一台
    原厂相机，直到再取一次电池；断在上锁之前，下次开机会自己载入。"""
    start = staticmethod(lambda: Camera({"S5X.TXT": settings_file(EVERYTHING)}))
    steps = (lambda c: c.load(),)
    valid = (EVERYTHING,)

    def check(self, c):
        c.restart()
        for _ in range(80):
            c.stock_frame()
        if c.loaded():
            super().check(c)
            return
        assert c.loader("ldr_setup_menu_handler") == 0 and c.event(DOWN) == 0 and c.touch(100, 100, 1) == 0
        assert changed(c) == set(), "没有载入完时，不会再有人来收尾，原厂内存一个字节都不能动"


class LoadingWithDispHeld(Loading):
    """取过电池，按着 DISP 时载入，按满了才松开：这一次一项都不打开，下一次照旧。"""
    steps = (lambda c: c.raw(down=DISP), lambda c: c.tick(2000), lambda c: c.raw(up=DISP))


class LoadingFromTheOther(Loading):
    """这张卡上的主程序坏了，用的是另一张上的；那张上没有设置，要从这张补过去。"""
    def start(self):
        broken = bytearray(program())
        broken[layout.SEGMENT + 5000] ^= 1
        c = Camera({"S5X.TXT": settings_file(EVERYTHING), layout.PROGRAM_FILE: bytes(broken)})
        c.card["B"][layout.PROGRAM_FILE] = program()
        return c

    def check(self, c):
        super().check(c)
        assert not c.loaded() or on_card(c.card["B"]) == EVERYTHING, "没有补过去"


class Resetting(Sweep, unittest.TestCase):
    """恢复默认。"""
    start = staticmethod(lambda: camera(BOTH).open_menu())
    steps = (device("reset"), lambda c: c.key(OK), lambda c: c.run(600), lambda c: c.key(OK), lambda c: c.key(BACK), lambda c: c.live_view())
    valid = (BOTH, NO_SETTINGS)


class Owing(Sweep, unittest.TestCase):
    """程序所在的卡写不进，先存到另一张；后来写得进了，再补上。停在哪一步，都记得还欠着。"""
    valid = (BEFORE, FIRST)
    steps = (lambda c: c.key(DOWN), lambda c: c.key(RIGHT), lambda c: c.key(BACK), lambda c: c.live_view(),
             lambda c: setattr(c.cards, "locked", ""), lambda c: c.tick(10_100), lambda c: c.live_view())

    def start(self):
        c = camera(BEFORE).open_menu()
        c.cards = Cards(c, "A")
        return c

    def check(self, c):
        """开机后那张卡还是写不进：另一张上有现在的设置，而且不说已经存好。然后才写得进。"""
        cards = Cards(c, "A")
        c.restart()
        c.stock_frame()
        c.tick(6000)
        c.live_view()
        now = settings(c)
        assert on_card(c.card["A"]) == now or flags(c)["unsaved"] and on_card(c.card["B"]) == now, "哪张卡上都没有，或者忘了还欠着"
        cards.locked = ""
        super().check(c)


class Tearing(Sweep, unittest.TestCase):
    """备份写成了，TXT 写到一半出错；过一阵补写，还是一半出错；再以后才写得进。停在哪一步，那张卡上都有一份完整的。"""
    ALL = [("A", layout.SETTINGS_BACKUP), ("A", layout.SETTINGS_FILE)]
    valid = (BEFORE, FIRST)
    steps = (lambda c: c.key(DOWN), lambda c: c.key(RIGHT), lambda c: c.key(BACK), lambda c: c.live_view(),
             lambda c: setattr(c.cards, "half", Tearing.ALL), lambda c: c.tick(10_100), lambda c: c.live_view(),
             lambda c: setattr(c.cards, "half", ()), lambda c: c.tick(10_100), lambda c: c.live_view())

    def start(self):
        c = camera(BEFORE).open_menu()
        c.cards = Cards(c, half=self.ALL[1:])
        return c

    def check(self, c):
        assert on_card(c.card["A"]) in self.valid, "两份都不完整"
        super().check(c)


class Choosing(Sweep, unittest.TestCase):
    """欠着程序所在的卡，插回来时上面的 S5X.TXT 已经在电脑上改过，用户选“重新读取设置”。停在哪一步，那个文件都没有被盖掉。"""
    EDIT = {**BEFORE, "video.nr3d_off": 1}
    valid = (FIRST, EDIT)
    steps = (lambda c: c.live_view(), lambda c: turn(c, "reload", times=0), lambda c: c.key(OK), lambda c: c.key(BACK), lambda c: c.live_view())

    def start(self):
        c = camera(BEFORE)
        card = c.card.pop("A")
        turn(c, "video.unlimited").key(BACK)
        c.live_view()
        c.card["A"] = {**card, layout.SETTINGS_BACKUP: card[layout.SETTINGS_FILE], layout.SETTINGS_FILE: settings_file(self.EDIT)}
        c.tick(10_100)
        return c

    def check(self, c):
        c.restart()
        c.stock_frame()
        c.tick(6000)
        c.live_view()
        assert c.card["A"][layout.SETTINGS_FILE] == settings_file(self.EDIT), "用户改的被盖掉了"
        assert settings(c) == self.EDIT or flags(c)["unsaved"] and on_card(c.card["B"]) == settings(c) == FIRST, "没有留住相机里的那份"
        choose(c, "reload").key(BACK)
        assert settings(c) == self.EDIT, "用不上用户改的"
        super().check(c)


if __name__ == "__main__":
    unittest.main()
