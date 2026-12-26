"""随机操作：两台相机收到同样的操作，一台不断遇到麻烦，另一台一切正常。

麻烦解除之后，两台的状态和画面必须一致；任何时候都不能有残留的挂钩、信号量、图形句柄或对不上的改动。
S5_RANDOM=次数 可以多跑一些。"""
import os
import random
import unittest

from tests.camera import BACK, DOWN, FULL_PRESS, HALF_PRESS, INFO, LEFT, NEXT, OK, PREVIOUS, RIGHT, UP, VAR
from tests.helpers import camera, changed, flags, on_card, settings

OFF, MENU, HELP, CONFIRM = range(4)
KEYS = [UP, DOWN, DOWN, DOWN, LEFT, RIGHT, RIGHT, OK, INFO, NEXT, PREVIOUS, BACK]
RUNS = int(os.environ.get("S5_RANDOM", "4"))


class Pair:
    def __init__(self, seed):
        self.rnd = random.Random(seed)
        self.a, self.b = camera({}), camera({}, prepare=lambda c: setattr(c, "no_image", True))
        self.log = []
        self.troubled = False

    def both(self, name, act):
        self.log.append(name)
        act(self.a)
        act(self.b)

    def trouble(self):
        a, r = self.a, self.rnd
        self.troubled = True
        kind = r.choice(("redraw", "flip", "lock", "image", "undrawn", "paused", "full", "view"))
        self.log.append(f"[{kind}]")
        if kind == "redraw":
            a.lose_redraws = True
        elif kind == "flip":
            a.pending = True
        elif kind == "lock":
            a.sem_taken.add(r.choice((0x31, 0x32)))
        elif kind == "image":
            a.no_image = True
        elif kind == "undrawn":
            a.image_undrawn = True
        elif kind == "full":                    # 原厂缓存的图占满了图形内存；有时放光了也不够整图
            a.pool, a.cached, a.upload_needs = 150_000, [30_000] * r.randrange(0, 140), r.choice((0, 0, 200_000))
        elif kind == "view":                    # 原厂正在切换取景模式：120Hz 那一项要等
            a.w32(VAR["view_switching"], 4)
        else:
            a.w8(VAR["gui_paused"], 1)

    def calm(self):
        a = self.a
        self.troubled = False
        a.lose_redraws = a.pending = a.no_image = a.image_undrawn = False
        a.pool, a.cached, a.upload_needs = None, [], 0
        a.sem_taken.clear()
        a.w8(VAR["gui_paused"], 0)
        a.w32(VAR["view_switching"], 0)

    def step(self):
        r, view = self.rnd, self.b.ui()["view"]
        x = r.random()
        if view == CONFIRM and not self.troubled:
            self.both("等 600", lambda c: c.run(600))       # 确认页出来半秒后才能确认，两台上屏有先后
        if view == OFF and x < 0.5:
            self.both("打开", lambda c: c.open_menu())
        elif x < 0.62:
            key = INFO if view == HELP and r.random() < 0.5 else r.choice(KEYS)
            if view == CONFIRM and key == OK and self.troubled:
                return                          # 确认页还没画出来时，按设计不能确认
            self.both(f"键 {key}", lambda c: c.key(key))
        elif x < 0.80:
            if self.troubled:
                return                          # 画面过时的时候，触摸按设计不起作用
            at = r.choice((60, 300, 650, 780, 920)), r.randrange(0, 640)
            self.both(f"点 {at}", lambda c: c.tap(*at))
        elif x < 0.84:
            to = r.choice((1, 2))
            self.both(f"显示 {to}", lambda c: (c.w32(VAR["display"], to), c.run(300)))
        elif x < 0.88:
            on = r.random() < 0.4
            self.both(f"录像 {on}", lambda c: c.w8(VAR["recording"], on))
        elif x < 0.92:
            bits = r.choice((HALF_PRESS, FULL_PRESS))
            self.both("快门", lambda c: (c.shutter(bits), c.shutter_up()))
        elif x < 0.95:
            self.both("回到取景", lambda c: c.live_view())
        elif x < 0.97:
            self.calm()
            self.both("关机再开", lambda c: (c.tick(1000), c.stock_frame(), c.restart(), c.stock_frame(), c.tick(1000)))
            self.b.no_image = True
        else:
            ms = r.choice((10, 90, 700, 2500))
            self.both(f"等 {ms}", lambda c: c.run(ms))


class Random(unittest.TestCase):
    def play(self, seed, steps=140):
        p = Pair(seed)
        a, b = p.a, p.b
        for n in range(steps):
            if p.rnd.random() < 0.25:
                p.trouble()
            p.step()
            if p.rnd.random() < 0.35:
                p.calm()
                p.both("松开按键，等 2600", lambda c: (c.raw(), c.run(2600)))       # 短消息也已经消失
                state = [{k: v for k, v in c.ui().items() if k not in ("rev", "notice")} for c in (a, b)]
                self.assertEqual(*state, p.log)
                self.assertEqual(settings(a), settings(b), p.log)
                self.assertEqual(a.sem_taken, set(), p.log)
                self.assertEqual((a.bad_handles, a.diag("receive_errors"), a.diag("groups_refused")), (0, 0, (0, 0)), p.log)
                self.assertLessEqual(len(a.images), 1, p.log)
                if state[0]["view"] == OFF:
                    self.assertFalse(a.hooked() or b.hooked(), p.log)
                else:
                    evf = a.r32(VAR["display"]) == 2
                    size = (1024, 768) if evf else (960, 640)
                    self.assertTrue(a.screen(*size) == b.screen(*size), p.log)
        p.calm()
        p.both("收尾", lambda c: (c.w8(VAR["recording"], 0), c.w32(VAR["display"], 1)))
        if a.ui()["view"] != OFF:
            p.both("快门", lambda c: (c.shutter(), c.shutter_up()))
        for _ in range(2):
            p.both("回到取景", lambda c: (c.live_view(), c.tick(1100), c.run(400)))
        for c in (a, b):
            now = settings(c)
            self.assertFalse(c.hooked(), p.log)
            self.assertFalse(flags(c)["unsaved"] or flags(c)["apply_later"], p.log)
            self.assertEqual(changed(c), changed(camera(now)), p.log)
            if "S5X.TXT" in c.card["A"]:
                self.assertEqual({**now, **on_card(c.card["A"])}, now, p.log)
            c.stock_frame()
            self.assertEqual(c.images, {}, p.log)
        self.assertGreater(a.diag("opens"), 3)

    def test_troubles_leave_no_trace(self):
        for seed in range(RUNS):
            with self.subTest(seed=seed):
                self.play(seed)


if __name__ == "__main__":
    unittest.main()
