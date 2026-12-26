"""手机上点画面对焦、按快门、录像、相机竖过来时画面跟着转：命令由 App 真正的取景循环发出，由真正的原厂程序（V2.90 的联机层和主程序）在模拟器里收下照做。

假相机（monitor/Tests/FakeCamera.swift）就是照这里看到的样子写的。
"""
import base64
import functools
import struct
import subprocess
import time
import unittest

from PIL import Image, ImageOps
from unicorn.arm_const import UC_ARM_REG_PC, UC_ARM_REG_R0

from tests.camera import VAR, Camera
from tools import base, monitor, stock

USB = 0x07F07000                            # 第 9 个分区 postboot5：和电脑、手机联机的那一层
OK, REFUSED, WRONG, BUSY = 0x2001, 0x2002, 0x201D, 0x2019
NAMES = {0: 0x06, 1: 0x08, 2: 0x09, 3: 0x0B, 6: 0x0D, 14: 0x11, 15: 0x12, 16: 0x13, 17: 0x14, 18: 0x15}      # 对焦区域：联机时的编号 -> 相机里的编号
ASPECTS = {"3:2": (0x200, 0, 14, 320, 212), "16:9": (0x300, 0, 30, 320, 180), "1:1": (0x400, 40, 0, 240, 240), "4:3": (0x100, 0, 0, 320, 240)}      # 编号；画面在相机 320×240 的坐标里占哪一块
SINGLE, CONTINUOUS, FLEXIBLE, MANUAL = 4, 5, 6, 3
ROLLING = 0x08CC18D8                        # 正在录像

usb = functools.lru_cache(maxsize=1)(lambda: base.part(9))


class S5(Camera):
    """开着机、装着镜头、停在取景、接着电脑的相机。"""

    def __init__(self, area=6, mode=CONTINUOUS, movie=False, rolling=False, aspect="3:2", dial=None):
        super().__init__(with_program=False)
        self.write(USB, usb())
        for at in range(0x062800FC, 0x0628013C, 16):                                # 原厂开机时搬初值的表
            src, dst, size, _ = struct.unpack("<4I", self.read(at, 16))
            self.write(dst, self.read(src, size))
        self.real = [(USB, USB + len(usb())), (0x0782B000, 0x0782D000), (stock.BASE, 0x07267000), (0x0731186C, 0x07311870), (0x07311CF0, 0x07311D00)]
        for at in (0x066C261C, 0x0782BD38, 0x066C2238):
            self.answers[at] = lambda a: self.write(a[0], bytes(a[1])) or a[0]      # 清零和复制用了 NEON，模拟器里没有开
        for at in (0x066C259C, 0x066C22B4):
            self.answers[at] = lambda a: self.write(a[0], self.read(a[1], a[2])) or a[0]
        self.answers |= dict.fromkeys((0x0668076C, 0x066807E4, 0x065B628C, 0x065B62C8), 0)      # 锁
        self.answers |= dict.fromkeys((0x066A91B0, 0x067FCF6C), 0)                              # 画相机自己的屏幕
        self.answers[0x065D2710] = self.hand_over
        self.answers[0x06644EFE] = self.start_focus
        self.answers[0x066435A0] = lambda a: self.pressed.append(tuple(a[:2])) or 0             # 按下、松开机身上的一个键
        self.answers[0x066C192A] = lambda a: self.timers.append(tuple(a[:2])) or 0              # 过多久以后做一件事
        self.focused, self.pressed, self.timers, self.changing, self.focusing, self.starting, self.copied = [], [], [], 0, 0, 0, 0.0
        for at in (0x08CC57B8, 0x08CC1854):
            self.w8(at, NAMES[area])
        for at in (0x08CC84DD, 0x08CC5E1B):
            self.w8(at, mode)
        self.w8(0x08CA96BA, dial or (0x0D if movie else 0x10))                                  # 拨盘
        self.w8(0x08CB0EF6, movie)                                                              # 现在是录像的档位：主程序里有两份
        self.w8(0x08CC5488, 4 if movie else 0)
        self.w8(0x08AA0AAE, 1)                                                                  # 卡槽 1 里有卡
        self.w8(ROLLING, rolling)
        for at in (0x08CC182E, 0x08CC1B98):
            self.w16(at, ASPECTS[aspect][0])
        for at, value in ((0x08CB0F64, 1), (0x08AA1038, 1), (0x08CC553C, 1), (0x08CA8173, 1), (0x062AFA66, 1), (0x08AAC4A4, 1)):     # 装着镜头；停在取景；可以对焦
            self.w8(at, value)
        self.w32(0x08AA1124, 0xFF)                                                              # 没有在换画面
        for off, value in ((0x10, 720), (0x14, 480), (0x1C, 720), (0x20, 480)):                 # 画面在相机屏幕上有多大
            self.w32(0x08CA8078 + off, value)
        for at in (0x08CC54C8, 0x08CC54D0):
            self.w16(at, 50)                                                                    # 对焦框现在的大小；上次触摸时的大小

    def hand_over(self, _):
        """联机层把活交给界面任务，等它做完。这里没有别的任务，就地做。"""
        self.uc.reg_write(UC_ARM_REG_PC, 0x065D2742 | 1)
        return "jump"

    def start_focus(self, _):
        """原厂程序看过现在能对焦（和按 AF ON 是同一个函数），要动镜头了。这里没有镜头，记下来就回去。"""
        self.focused.append(self.spot())
        self.uc.reg_write(UC_ARM_REG_R0, 1)
        self.uc.reg_write(UC_ARM_REG_PC, 0x06644EFC | 1)
        return "jump"

    def area(self) -> tuple:
        return self.r8(0x08CC57B8), self.r8(0x08CC1854)

    def spot(self):
        """临时只看的那一处；没有就是 None。"""
        return (self.r16(0x08CC54C4), self.r16(0x08CC54C6)) if self.r8(0x08CC1B9E) else None

    def hold(self, roll, pitch=0):
        """这样拿着相机：左右倾斜、俯仰，单位 0.1 度。算横的还是竖的，由原厂程序自己判断。"""
        way = self.call(0x0671CE86, roll & 0xFFFFFFFF, 0)
        self.w8(0x08A93978, 1)                                                                  # 传感器有读数了
        self.write(VAR["tilt"], struct.pack("<hhI", roll, pitch, way))

    def in_the_photo(self) -> int:
        """这样拿着拍一张，照片文件里写的是哪个方向。"""
        self.call(0x0651FECC)
        return self.r8(0x090C7C70)

    def frame(self, jpeg) -> bytes:
        """取景画面的一帧：原厂程序拼的说明，后面接着画面。"""
        room, out = 0x0C305000, 0x0C310000
        self.write(room, struct.pack("<II", 180 + len(jpeg), out) + bytes(0x48))
        self.write(out, bytes(12 + 180))
        self.call(0x07F6A1E4, room)
        return self.read(out + 12, 180) + jpeg

    # ---- 联机的命令 ----
    def answer(self, code, item, data) -> tuple[int, bytes]:
        """相机收到一条命令，返回应答码和数据。只管取景和会话的几条由这里回答，其余都是原厂程序。"""
        room, out, size, copy = 0x0C300000, 0x0C301000, 0x0C302000, 0x0C303000
        if self.starting:                                                                       # 按下录像键以后，再来几条命令才真的录起来
            self.starting -= 1
            self.w8(ROLLING, not self.starting)
        if code in (0x9403, 0x9404, 0x9405, 0x9416):
            self.w32(0x08AA1124, 0x10 if self.changing else 0xFF)
            self.changing = max(0, self.changing - 1)
        self.write(room, data + bytes(16))
        if code == 0x9402:
            if time.monotonic() - self.copied > 0.1:                                            # 界面任务隔这么久，才把设置抄一份给联机层看
                self.write(copy, bytes(0x80))
                self.call(0x065562F2, copy)
                self.copied = time.monotonic()
            self.write(room, bytes(0x700))
            ok = self.call(0x07F5992C, item, room) and self.call(0x07F5D6FA, item, room, out, size)
            return (OK, self.read(out, self.r32(size))) if ok else (REFUSED, b"")
        if code == 0x9403:
            return self.call(0x07F5DC84, room), b""
        if code == 0x9404:
            return self.call(0x07F606CE, item, 0, 0), b""
        if code == 0x9405:
            self.w8(0x08AA6DBC, self.focusing > 0)                                              # 上一次对焦还没有完
            self.focusing = max(0, self.focusing - 1)
            return OK if self.call(0x07F6070A, item, 0, 0) else REFUSED, b""
        if code == 0x940C:
            return OK if self.call(0x07F60BF0, item, 0) else REFUSED, b""
        if code == 0x9416:
            return OK if self.call(0x07F613EA, room, out) else WRONG, b""
        if code == 0x9414 and item == 0x12000013:
            return OK, struct.pack("<IIH", item, 2, self.r8(ROLLING))
        return (OK, self.frame(b"\xff\xd8\xff\xdb")) if code == 0x9706 else (OK if code in (0x9102, 0x9103, 0x9412) else REFUSED, b"")

    def use(self, *steps) -> str:
        """接上 App。它每取一帧画面，用户就做下一步，每一步做完时的样子记在 seen 里；最后关掉 App。返回它说的话。"""
        app = subprocess.Popen([str(monitor.checks()), "firmware"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        said, todo, self.seen = [], [*steps, "end"], []
        with app:
            for line in app.stdout:
                kind, _, rest = line.strip().partition(" ")
                if kind != "ask":
                    said.append(line)
                    continue
                code, item, data = rest.split(" ")
                code, reply = self.answer(int(code), int(item), b"" if data == "-" else base64.b64decode(data))
                step = todo.pop(0) if todo and reply.endswith(b"\xff\xd8\xff\xdb") else ""
                if step and len(todo) < len(steps):
                    self.seen.append((self.area(), self.spot()))
                app.stdin.write(f"{code} {base64.b64encode(reply).decode() or '-'} {step}\n")
                app.stdin.flush()
        assert app.returncode == 0, said
        return "".join(said)


class Focus(unittest.TestCase):
    def test_a_tap_focuses_there_and_the_area_comes_back(self):
        for area, mode, movie, rolling in ((6, CONTINUOUS, True, False), (6, CONTINUOUS, True, True), (0, SINGLE, False, False), (1, CONTINUOUS, True, False), (2, FLEXIBLE, True, False),
                                           (3, SINGLE, False, False), (14, CONTINUOUS, False, False), (15, SINGLE, True, False), (17, FLEXIBLE, False, False), (18, CONTINUOUS, True, True)):
            with self.subTest(area=area, mode=mode, movie=movie, rolling=rolling):
                cam = S5(area, mode, movie, rolling, "16:9" if movie else "3:2")
                said = cam.use("tap 0.25 0.5", "tap 0.75 0.5", "back")
                self.assertNotIn("failed", said)
                self.assertEqual(cam.focused, [(80, 120), (240, 120)])
                self.assertEqual(cam.seen, [((0x08, 0x08), (80, 120)), ((0x08, 0x08), (240, 120)), ((NAMES[area],) * 2, None)])

    def test_the_frame_lands_where_the_finger_did(self):
        places = [(0.5, 0.5), (0.25, 0.25), (0.7, 0.8), (0.0, 1.0), (1.0, 0.0)]
        for name, (_, left, top, wide, high) in ASPECTS.items():
            with self.subTest(name):
                cam = S5(aspect=name)
                cam.use(*(f"tap {x} {y}" for x, y in places))
                self.assertEqual(len(cam.focused), len(places))
                for (x, y), spot in zip(places, cam.focused):
                    half = 18                                                       # 框有 36 格大，要整个放在画面里
                    want = min(max(left + wide * x, left + half), left + wide - half), min(max(top + high * y, top + half), top + high - half)
                    self.assertTrue(all(abs(a - b) <= 1 for a, b in zip(spot, want)), f"点 {x}, {y}，该在 {want}，却在 {spot}")

    def test_when_the_camera_will_not(self):
        lens, magnified = {0x08CB0F64: 0}, {0x08AA0A1F: 1}
        for name, mode, state, changing, message in (("手动对焦", MANUAL, {}, 0, "相机在手动对焦"), ("没装镜头", SINGLE, lens, 0, "现在不能对焦"), ("画面放大着", SINGLE, magnified, 0, "现在不能对焦"), ("一直在换画面", SINGLE, {}, 99, "现在不能对焦")):
            with self.subTest(name):
                cam = S5(mode=mode)
                for at, value in state.items():
                    cam.w8(at, value)
                cam.changing = changing
                self.assertIn(message, cam.use("tap 0.5 0.5"))
                self.assertEqual((cam.seen, cam.area(), cam.focused), ([((0x0D, 0x0D), None)], (0x0D, 0x0D), []))
        cam = S5()
        cam.changing = 3                                                            # 正在退出菜单：过一小会儿就肯了
        self.assertNotIn("failed", cam.use("tap 0.5 0.5"))
        self.assertEqual(cam.focused, [(160, 120)])

    def test_a_tap_before_the_last_focus_is_done(self):
        """上一次还没有对完，原厂程序不理新的；App 等它对完再补上。用真相机时遇到过。"""
        cam = S5()
        cam.focusing = 8
        said = cam.use("tap 0.5 0.5", *["wait"] * 12)
        self.assertNotIn("failed", said)
        self.assertEqual((cam.focused, cam.focusing), ([(160, 120)], 0))

    def test_leaving(self):
        """直接关掉 App：平时把对焦区域还了再走；正在录像就先不还，免得焦点跑掉。"""
        for rolling, area, spot in ((False, NAMES[6], None), (True, NAMES[1], (160, 120))):
            with self.subTest(rolling=rolling):
                cam = S5(movie=True, rolling=rolling, aspect="16:9")
                cam.use("tap 0.5 0.5")
                self.assertEqual((cam.area(), cam.spot()), ((area, area), spot))


class Shutter(unittest.TestCase):
    SHUTTER, RELEASE = 0x200, 0x11C             # 机身的快门键；松开它的定时器

    def test_the_button_presses_the_shutter_and_lets_go(self):
        for dial in (0x10, 0x11, 0x12, 9, 0x13, 0x16, 0x17, 0x18, 0x1A):            # P、A、S、M、智能自动这些，和存着照片档的 C1 到 C3
            with self.subTest(dial=hex(dial)):
                cam = S5(dial=dial)
                self.assertNotIn("failed", cam.use("shoot", "wait", "shoot"))
                self.assertEqual((cam.pressed, cam.timers), ([(self.SHUTTER, 0)] * 2, [(self.RELEASE, 200)] * 2))

    def test_it_stays_off_where_the_shutter_starts_a_recording(self):
        for dial in (0x0D, 0x24, 0x17, 0x18, 0x1A):                                 # 创意视频、慢动作和快动作，和存着录像档的 C1 到 C3
            with self.subTest(dial=hex(dial)):
                cam = S5(movie=True, dial=dial)
                self.assertIn("拨盘在录像的档位", cam.use("shoot"))
                self.assertEqual(cam.pressed, [])

    def test_when_there_is_no_card_or_no_time(self):
        cam = S5()
        cam.w8(0x08AA0AAE, 0)
        self.assertIn("没有存储卡", cam.use("shoot"))
        self.assertEqual(len(cam.pressed), 1)                                       # 相机照样按下，所以不能再试
        cam = S5()
        cam.changing = 3                                                            # 正在退出菜单：过一小会儿就肯了
        self.assertNotIn("failed", cam.use("shoot"))
        self.assertEqual(len(cam.pressed), 1)
        cam = S5()
        cam.changing = 99
        self.assertIn("现在不能拍照", cam.use("shoot"))
        self.assertEqual(cam.pressed, [])


class Record(unittest.TestCase):
    KEY, START, STOP = (0x800, 3), 0x07000011, 0x07000012       # 机身的录像键；手机发的两条命令

    @staticmethod
    def camera(late=1, rolling=False) -> S5:
        """能录像的相机。late：按下录像键以后，再来几条命令才真的录起来。"""
        cam = S5(movie=True, rolling=rolling, aspect="16:9")
        cam.stopped = 0
        cam.answers |= dict.fromkeys((0x066A7C14, 0x0664BD94, 0x0664B570), 1)       # 原厂开始之前要看的几样（卡、画质这些），当作都好

        def press(a):
            cam.pressed.append(tuple(a[:2]))
            cam.starting = late
            return 0

        def stop(_):
            cam.stopped += 1
            cam.w8(ROLLING, 0)
            return 0
        cam.answers |= {0x066435A0: press, 0x066B2D80: stop}
        return cam

    def test_the_button_presses_the_key_once_and_the_stop_stops(self):
        for late in (1, 5):                                                         # 按停止时已经录起来了；还没有，相机先不理，App 等一下再停
            with self.subTest(late=late):
                cam = self.camera(late)
                self.assertNotIn("failed", cam.use("record", "stop", "wait"))
                self.assertEqual((cam.pressed, cam.stopped, cam.starting, cam.r8(ROLLING)), ([self.KEY], 1, 0, 0))

    def test_what_the_camera_does_with_the_wrong_one(self):
        """App 靠的是这几条：停止不会变成开始；正在录时开始不算；刚按下、还没有录起来时再说开始，会再按一下键，所以只能发一次。"""
        cam = self.camera()
        self.assertEqual((cam.answer(0x940C, self.STOP, b"")[0], cam.pressed, cam.stopped), (REFUSED, [], 0))
        cam = self.camera(rolling=True)
        self.assertEqual((cam.answer(0x940C, self.START, b"")[0], cam.pressed, cam.r8(ROLLING)), (REFUSED, [], 1))
        cam = self.camera(late=9)
        self.assertEqual(([cam.answer(0x940C, self.START, b"")[0] for _ in range(2)], cam.pressed), ([OK, OK], [self.KEY] * 2))

    def test_when_the_body_was_first_or_it_cannot(self):
        cam = self.camera(rolling=True)                                             # 机身上已经在录了，手机上才按：什么都不用发
        said = cam.use("record", "wait")
        self.assertNotIn("failed", said)
        self.assertEqual((cam.pressed, cam.r8(ROLLING)), ([], 1))
        cam = S5(movie=True, aspect="16:9")                                         # 原厂看过，说不能录
        self.assertIn("开始录像没有成功", cam.use("record", "wait"))
        self.assertEqual(cam.pressed, [])


class Held(unittest.TestCase):
    @staticmethod
    def viewer(way) -> int:
        """看图软件见到照片里写着这个方向，会把照片顺时针转几个 90 度：看左上角那一点去了哪里。"""
        photo = Image.new("L", (3, 2))
        photo.putpixel((0, 0), 255)
        photo.getexif()[0x0112] = way
        shown = ImageOps.exif_transpose(photo)
        w, h = shown.size
        return [shown.getpixel(at) for at in ((0, 0), (w - 1, 0), (w - 1, h - 1), (0, h - 1))].index(255)

    def test_the_picture_turns_as_the_photo_would(self):
        for roll in (0, 300, 900, 1800, -900, -300):
            with self.subTest(roll=roll):
                cam = S5()
                cam.hold(roll)
                want = self.viewer(cam.in_the_photo())
                self.assertEqual(want, round(roll / 900) % 4)
                said = cam.use("wait")
                self.assertIn(f"turn {want}\n", said)
                self.assertIn(f"相机的朝向 {want}，左右倾斜 {roll // 10} 到 {roll // 10} 度", said)

    def test_pointing_straight_down_says_nothing(self):
        for pitch in (-900, 900):
            cam = S5()
            cam.hold(900, pitch)
            said = cam.use("wait")
            self.assertIn("turn -1\n", said)
            self.assertNotIn("turn 1\n", said)


if __name__ == "__main__":
    unittest.main()
