"""对焦测试的台架。每一帧都运行真实的原厂对焦过程（0x0661247A 和它调用的一切），镜头、人和画面由这里扮演，首尾相接：
原厂下达的命令让镜头移动，镜头的位置决定画面有多清楚，清晰度又送回给原厂。

镜头的一格是像面上的 1 微米。命令在下一帧里执行，再过一帧报出位置，清晰度又晚一帧：原厂代码自己就是按这样的延时写的。
原厂还会估距：比较两格糊得不一样的画面，估出每一小块离焦多少、往哪边（散焦测距，DFD）。真正的计算在图像硬件里，
这里按原厂读取的格式把答案填好，答案带着误差。
清晰度随离焦怎样下降、估距有多准、人脸框抖多少、晚多少，都是假设，不是实测。所以这里只能说明“按这样的假设，跟得上、
不添乱”，不能当成实机的效果。实机上录一段，用 ./s5 cam 对焦.csv 取出逐帧记录，才能核对这些假设。
脸框抖多少，相机上只看过十几秒：人坐着不动，隔 85 毫秒的两次差近 4%，合这里的 jitter=0.03，默认的 0.015 偏小。照 0.03 量，走近、走远时清楚的时间少两个百分点。

.venv/bin/python -m tests.focus 把每个场景都录六遍，打印原厂和我们各有多少时间是清楚的：先是换镜头、换帧率，再是相机漏认脸。"""
import ctypes
import math
import random
import struct

from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_THUMB, UC_PROT_ALL, Uc
from unicorn.arm_const import (UC_ARM_REG_C1_C0_2, UC_ARM_REG_FPEXC, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_SP,
                               UC_CPU_ARM_CORTEX_A15)

from tests.camera import ALIAS, IMG, RAM, SCRATCH, STACK, STOP, VAR, info
from tests.helpers import camera
from tools import focuslog, layout, stock

EACH_FRAME, AF_START, LENS_START, LENS_STEP = 0x0661247A, 0x0661EAC8, 0x064A239C, 0x0665CE94
ON_FRAME, ON_LOCK, ON_WOBBLE = 0x06605F48, 0x06606A18, 0x066114D2           # 三个钩子接入的地方
ON_LOG = 0x065008EA                                     # 对焦做完以后，对焦记录接入的地方
FAR, INFINITY, NEAREST, NEAR = 1000, 1050, 3950, 4000   # 镜头行程：远端、无穷远、最近、近端
GO, MOVE, WOBBLE, STEP = 28, 29, 30, 31                 # 给镜头的命令
WINDOWS = 74                                            # 清晰度硬件的窗口数
USABLE = 0x090C6311                                     # 上一格画面能用。不微动、一步一步地走时，原厂等它是 1 才走
BLUR = 65, 100                                          # f/2.8 时离焦多少微米，两种滤镜各剩一半
DEPTH, DEPTH_WHO, DEPTH_NEWEST, DEPTH_ASKED = 0x08C7A6E8, 0x08C8D634, 0x08AA04B0, 0x08AA04B1       # 估距的答案，轮流放在 7 个地方；是谁问的；最新的、最后问的是第几个
DEPTH_SIZE, DEPTH_STEP, DEPTH_ERROR = 2773 * 4, 60, 0.35                                            # 一份答案多少字节；它的一格是多少微米；误差多少格
SMOOTH, TRACK = 0x067B41CC, 0x067031C8                  # 原厂的两步：平滑人脸引擎的结果；跟踪，选主角，写人脸框
SMOOTHED, NETWORK, NETWORK_NEW = 0x08CE6EE4, 0x08D0E7C0, 0x08D0E6C4      # 平滑以后的脸；神经网络认出的身体和头；有没有新的
NETWORK_EACH = 1 / 12                                   # 网络至少隔多少秒才有新的结果。相机上待机时每秒 12 次，录 50p 时 10 次
ALL = "脸头身"
UPRIGHT = 900, 0, 1                                     # 相机竖着拿：左右倾斜 90 度，俯仰 0，0.1 度；原厂照左右倾斜算的方向，1、3 是竖着


def focus(metres, focal=50):
    """这么远的人，镜头该在哪里。"""
    return INFINITY + focal * focal / (metres * 1000 - focal) * 1000


def estimate(r, off):
    """该再走 off 格的时候，估距说多少格。r 是这一遍的随机数。"""
    return off + r.gauss(0, DEPTH_ERROR)


def held_upright(_, pitch, way):
    """相机竖着拿，人就横在画面里。镜头朝着正下、正上时，原厂说的方向不算数，照横着拿的来。"""
    return way % 2 == 1 and abs(pitch) < 700


def path(*points):
    """((秒, 米), ...) 之间走直线。"""
    def at(t):
        for (a, x), (b, y) in zip(points, points[1:]):
            if t <= b:
                return x + (y - x) * max(0.0, t - a) / (b - a)
        return points[-1][1]
    return at


class Shot:
    """一台录像中的相机和它面前的人。metres(秒) 是人的距离；box(秒) 是框比按距离算出来的大几倍；detail(秒) 是脸上的细节剩几成，talk 是说话、眨眼又让它来回变多少；
    face(秒) 是认不认得出脸；nearest 是镜头最近能到哪里；infinity 是它报的无穷远错了多少；breath 是对焦从无穷远到最近，视角变几成；
    blur 是 f/2.8 时离焦多少，两种滤镜各剩一半，别的光圈按比例；floor 是糊透以后清晰度还剩几成（噪点也算细节）；depth 是估距准不准，见 estimate，None 是从来没有答案；step 是镜头报的一帧最多走多少格；video 为假时不是录像的连续对焦；
    kind 是镜头种类：5 会微动（松下自家的），4 只能一步一步地走（适马一类）；
    prepare(相机) 在开始之前再改几处内存。"""

    def __init__(self, values, metres, *, box=lambda t: 1.0, detail=lambda t: 1.0, face=lambda t: True, fps=24, focal=50, f_number=2.8, nearest=NEAREST,
                 infinity=0, breath=0.0, blur=BLUR, floor=0.0, talk=0.2, depth=estimate, step=0xFFFF, video=None, jitter=0.015, late=0.1, seed=1, recording=True, kind=5, prepare=lambda c: None):
        self.c = c = camera(values)
        self.metres, self.wrong, self.detail, self.face, self.fps, self.jitter, self.late = metres, box, detail, face, fps, jitter, late
        self.random, self.phase, self.focal, self.optics, self.sharp_at = random.Random(seed), seed * 2.4, focal, focal, 30 * f_number   # 弥散圆 0.03 毫米以内算清楚
        self.nearest, self.near, self.breath, self.floor, self.talk, self.depth, self.asked = nearest, nearest + NEAR - NEAREST, breath, floor, talk, depth, []
        self.blur = [half * f_number / 2.8 for half in blur]        # 离焦一样多，光圈越大糊得越厉害
        self.uc = u = Uc(UC_ARCH_ARM, UC_MODE_THUMB)    # 和 c 共用内存，但没有它那些逐条指令的钩子，快得多
        u.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
        for at, mm in ((IMG, c.img), (RAM, c.ram)):
            whole = (ctypes.c_char * len(mm)).from_buffer(mm)
            for alias in (0, ALIAS):
                u.mem_map_ptr(at | alias, len(mm), UC_PROT_ALL, ctypes.addressof(whole))
        u.mem_map(STACK, 0x40000)
        u.mem_map(STOP, 0x1000)
        u.reg_write(UC_ARM_REG_C1_C0_2, u.reg_read(UC_ARM_REG_C1_C0_2) | 0xF << 20)         # 浮点单元
        u.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
        c.write(0x08A67000, stock.image()[0x070879B8 - stock.BASE:][:0x54FA4])              # 原厂开机时填好的初值

        for at, value in {
            0x0665AD9C: round(f_number * 11.88), 0x066569C2: lambda: self.focal * 10, 0x0649F82C: fps,      # 光圈、焦距（0.1 毫米）、每秒帧数
            LENS_STEP: step, 0x0665AF98: 60000, 0x066C19FC: self._now, 0x06626804: self._now,                # 镜头最快每秒走多少；现在几毫秒
            0x0665C8D6: lambda: self.moving, 0x066598A4: lambda: self.moving,
            0x0665CA3A: lambda: self.lens <= FAR, 0x0665C9EE: lambda: self.lens >= self.near,
            0x0664F5BA: self._command, 0x0664F5F6: self._command,
            0x06531A86: self._window,
            0x065FDAAC: self._moment,
            0x0659C8A2: self._ask_depth if depth else 0,
            0x066544FE: 0,                                                                                  # 镜头说自己对着几毫米远，0 是不报。从头找时先往哪边，原厂看它够不够焦距的若干倍
            **dict.fromkeys((0x0649F60C, 0x0649F564, 0x066598E8, 0x0665000C, 0x06662128, 0x0665CCC8, 0x0665CD7A, 0x0665CE0C, 0x0665CDF2, 0x065D133A,
                             0x065D12AC, 0x0661E874, 0x066130B6, 0x06624316, 0x06500B76, 0x06654526), 0),
        }.items():
            self._answer(at, value)
        if video is not None:
            self._answer(0x065FAA14, video)

        self.lens = float(self.want(0))
        self.middle_at, self.moving, self.going, self.command = None, False, None, None
        self.past = [(self.lens, self.lens, False)] * 4                                     # 最近几帧：(曝光时平均在哪里, 结束时在哪里, 还在走)
        self.n, self.ms, self.seen, self.seen_at, self.path, self.wobbles = 0, 100_000.0, 0, -1.0, [], []
        self.call(AF_START)
        c.w32(0x08AA095C, 0x0F000000)
        self.call(LENS_START)
        c.w32(0x090C7B5C, 0x090C7ACC)
        for at, v in ((0x090C61DE, 1), (0x090C946F, 5), (0x090C94AE, 1), (0x090C633D, 1), (0x090C94B5, 1), (0x090C9472, 1), (0x090C9454, 8),      # 录像、连续对焦
                      (0x090C95E2, 5), (0x090C95E3, 3),                                     # 录像的对焦速度、灵敏度都在正中
                      (0x090C6130, kind), (0x090C6133, 255), (0x090C61C8, 1), (0x090C61C9, 0),              # 镜头的种类和单位
                      (USABLE, kind != 5),                                                  # 画面拍成一整格就是 1，拍照档位待机时读到的也是 1。种类 5 微动时不看它，没有填；它不微动时（每秒超过 60 帧，快门比一帧还慢），原厂就只看不动
                      (0x090C5EB0, bool(depth)), (0x08AB18AB, 0), (DEPTH_ASKED, 0), (DEPTH_NEWEST, 0),          # 估距可以用
                      (VAR["recording"], recording)):
            c.w8(at, v)
        for at, v in ((0x090C62E0, 5), (0x08AA9558, 1), (0x090C68F8, 13), (0x090C68AC, 13)):
            c.w32(at, v)
        av = round(2 * math.log2(f_number) * 256)       # 光圈，APEX 值乘 256。微动多宽、中心一次移多少，原厂都照“现在的比最大的”放大；这里总是开到最大
        for at, v in ((0x090C61C4, 0), (0x090C66C6, av), (0x090C637A, av),                      # 镜头最大的；现在的，原厂每帧都从这里抄走（0x06606014），填在它抄到的地方没有用
                      (0x08B261F4, focal), (0x08B263A2, 1)):                                    # 开始对焦时的焦距：和现在的不一样，原厂就当作在变焦
            c.w16(at, v)
        c.write(0x0A092440, struct.pack("<12H", FAR, INFINITY + infinity, *[0] * 8, self.nearest, self.near))
        prepare(c)

    # ---- 原厂问外面的事 ----
    def _answer(self, at, value):
        def hook(u, *_):
            args = [u.reg_read(UC_ARM_REG_R0 + i) for i in range(4)]
            got = value(*args[:value.__code__.co_argcount - (1 if hasattr(value, "__self__") else 0)]) if callable(value) else value
            u.reg_write(UC_ARM_REG_R0, int(got or 0) & 0xFFFFFFFF)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
        self.uc.hook_add(UC_HOOK_CODE, hook, begin=at, end=at)

    def _now(self): return self.ms

    def _window(self, _, a, b, c):
        for at in (a, b, c):            # 都在原厂的栈上，栈不和 self.c 共用
            self.uc.mem_write(at, struct.pack("<4I", 0, 0, 3008, 1692))      # 画面有多大，用清晰度硬件的单位

    def _moment(self):
        self.c.w8(0x08B30EC6, 2)        # 这一格画面是在一帧的哪一段曝光的，四段里的第几段。真机上由传感器的时序算出来
        return 0                        # 是上一帧，不是这一帧：和清晰度晚一帧对应

    def _ask_depth(self):
        """原厂要一份估距。答案下一帧才有：记下现在这格画面是在哪里拍的、那时该在哪里。"""
        c, there = self.c, self.past[-3][0]
        c.w8(DEPTH_ASKED, i := (c.r8(DEPTH_ASKED) + 1) % 7)
        who, = struct.unpack("<I", self.uc.mem_read(self.uc.reg_read(UC_ARM_REG_R0), 4))        # 请求的头一个数，算完照抄在答案旁边（0x0659C176）：原厂只认自己问的
        still = there == self.past[-2][0]       # 比的是前两格画面。锁定时原厂也问，镜头却没有动：两格糊得一样，只会说正好
        self.asked.append((i, who, there, there if still else self.aim((self.n - 2) / self.fps)))
        return 0

    def _answer_depth(self):
        c = self.c
        for i, who, there, right in self.asked:
            at, steps = DEPTH + i * DEPTH_SIZE, self.depth(self.random, (right - there) / DEPTH_STEP)
            code = 8 - round(steps) if abs(steps) <= 7.5 else 31                                    # 1 到 15，8 是正好；差得太远就估不出来
            c.write(at, bytes(100) + bytes([min(max(code, 1), 15) if code != 31 else 31]) * 1728)   # 每一小块一个数，这里都一样
            c.write(at + 0x1B64, bytes(1728))
            c.write(at + 0x2484, bytes(1728))
            c.w32(at + 44, round(there))
            for where, v in ((52, 8 << 10), (54, 8 << 10), (56, round(DEPTH_STEP * 256 * 10 / self.call(0x0661329A))), (0x2228, 24), (0x222A, 18), (0x222C, 0), (0x222E, 0)):
                c.w16(at + where, v)
            for where, v in ((58, 1), (0x2224, 1), (0x2238, 0)):
                c.w8(at + where, v)
            c.w32(at + 0x2234, 1)
            c.w32(DEPTH_WHO + 4 * i, who)
            c.w8(DEPTH_NEWEST, i)
        self.asked = []

    def _command(self, what):
        c, signed = self.c, lambda v, bits: v - (v >> bits - 1 << bits)
        if what == GO:
            self.command = "to", float(c.r32(0x090C60C0)), 60000.0
        elif what == MOVE:
            self.command = "to", float(c.r32(0x090C60C0)), float(c.r32(0x090C60CC))
        elif what == STEP:
            self.command = "by", signed(c.r16(0x090C60C6), 16), 60000.0
        elif what == WOBBLE:
            wide, shift = c.r16(0x090C60D2), signed(c.r16(0x090C60D4), 16)
            self.command = "wobble", wide * (1 if c.r8(0x090C60D6) else -1), shift              # 往两边各走一个幅度：原厂从高的一头倒推正中，减的就是一个（0x06606CDE）
            self.wobbles.append((wide, shift))
        elif what in (32, 33, 34):
            self.command = "stop", 0, 0
        return 1

    def call(self, at):
        u = self.uc
        u.reg_write(UC_ARM_REG_SP, STACK + 0x3F000)
        u.reg_write(UC_ARM_REG_LR, STOP | 1)
        u.emu_start(at | 1, STOP, count=20_000_000)
        assert u.reg_read(UC_ARM_REG_PC) & ~1 == STOP, f"没有返回，停在 {u.reg_read(UC_ARM_REG_PC):#x}"
        return u.reg_read(UC_ARM_REG_R0)

    def count(self, what, *args):
        """执行 what 时，我们自己的代码跑了多少条指令。"""
        n = [0]
        h = self.uc.hook_add(UC_HOOK_CODE, lambda *_: n.__setitem__(0, n[0] + 1), begin=layout.BOOT_AT, end=layout.LOADER_STATE - 1)
        self.uc.ctl_flush_tb()
        what(*args)
        self.uc.hook_del(h)
        self.uc.ctl_flush_tb()
        return n[0]

    # ---- 镜头和画面 ----
    def want(self, t):
        """这时镜头该在哪里。"""
        return focus(self.metres(t), self.optics)

    def _travel(self):
        """镜头在一帧里的移动。"""
        (what, a, b), self.command = self.command or ("", 0, 0), None
        limit = lambda v: min(max(v, FAR), self.near)
        if what == "wobble":
            self.middle_at = limit((self.lens if self.middle_at is None else self.middle_at) + b)
            self.lens, self.going = limit(self.middle_at + a), None
            return self.lens, self.lens, False
        if what == "by":            # 一步只有几十格，这一帧拍到的是走完以后的；原厂也这样算，清晰度记在上一帧报的位置上（0x06612246）。走多快由镜头自己报（0x0665AFF8），真机上还没有读到，按一步 5 到 30 毫秒算，成绩也差不多
            self.lens, self.middle_at, self.going = limit(self.middle + a), None, None
            return self.lens, self.lens, False
        if what:
            if self.middle_at is not None:
                self.lens, self.middle_at = self.middle_at, None        # 不再微动：回到正中
            self.going = {"to": (limit(a), b), "stop": None}[what]
        if self.going is None:
            return self.lens, self.lens, False
        (to, speed), start = self.going, self.lens
        self.lens += min(max(to - start, -speed / self.fps), speed / self.fps)
        if self.lens == to:
            self.going = None
        return (start + self.lens) / 2, self.lens, self.going is not None

    def aim(self, t):
        """对焦的那一块画面里的东西，镜头在哪里才清楚。"""
        return self.want(t)

    def _sharpness(self, lens, t):
        off, left = lens - self.aim(t), self.detail(t)
        talk = 1 + self.talk * math.sin(7 * t + self.phase) * math.sin(2.3 * t + self.phase)
        return [int(300 + 8000 * (floor + (1 - floor) * talk * part * (1 + self.random.gauss(0, 0.004)) / (1 + (off / blur) ** 2)))
                for blur, part, floor in zip(self.blur, (left, (1 + left) / 2), (self.floor, self.floor / 2))]      # 细节多少、噪点多少，都是对细的那种滤镜影响更大

    def _detector(self, t):
        """人脸框：每秒最多 30 次，晚 late 秒，大小取整，还会抖。"""
        if t - self.seen_at >= 1 / 30 - 1e-6:
            then, self.seen_at = max(0.0, t - self.late), t
            size = 160 * self.optics / (self.metres(then) * 1000) / 36 * 320 * self.wrong(then) * (1 + self.breath * (self.middle - INFINITY) / 1700)
            self.seen = round(size * (1 + self.random.gauss(0, self.jitter))) if self.face(t) else 0
        return self.seen

    def _see(self, t):
        """对焦以前先认人，把人脸框写到对焦来读的地方。"""
        box = self._detector(t)
        self.c.w8(VAR["face_seen"], box > 0)
        self.c.w8(VAR["person"], 0 if box else 255)         # 主角是第几个
        if box:
            self.c.write(VAR["face_box"], struct.pack("<3H", 160, 120, box))

    @property
    def middle(self): return self.lens if self.middle_at is None else self.middle_at

    def frame(self):
        self._answer_depth()
        c, self.n, self.ms = self.c, self.n + 1, self.ms + 1000 / self.fps
        t = self.n / self.fps
        shown, end, self.moving = self.past[-2]
        sharp = self._sharpness(self.past[-3][0], t - 2 / self.fps)
        c.write(0x08B25850, struct.pack("<3I", *sharp, 1000) * WINDOWS)
        c.w32(0x090C61E0, round(shown if self.moving else end))
        c.write(0x090C6134, struct.pack("<4i", *[round(shown)] * 4))
        c.w8(0x090C61C8, not self.moving)
        c.w8(0x090C61C9, self.moving)
        c.w32(0x090C62F8, self.n)
        c.w32(0x090C62FC, self.n)
        c.w8(0x090C7A92, 1)
        c.w32(VAR["tick_ms"], int(self.ms))
        c.w16(0x090C6700, self.focal)           # 焦距，毫米。原厂和开始对焦时的比，不一样就当作在变焦
        c.w16(0x090C61EC, self.focal)           # 也是焦距。原厂乘上几倍、几十倍（0x0661EBEA），去比镜头说自己对着多远
        self._see(t)
        self.call(EACH_FRAME)
        self.path.append((t, self.middle, self.middle - self.want(t)))
        self.past = self.past[1:] + [self._travel()]

    def run(self, seconds):
        for _ in range(round(seconds * self.fps)):
            self.frame()
        return self

    def in_focus(self, start, end):
        """这段时间里有百分之几的帧是清楚的。"""
        off = [abs(e) for t, _, e in self.path if start <= t < end]
        return 100 * sum(e <= self.sharp_at for e in off) / len(off)

    def longest_blur(self, start, end):
        """这段时间里，最长连着糊了几秒。"""
        longest = now = 0
        for t, _, e in self.path:
            now = now + 1 if start <= t < end and abs(e) > self.sharp_at else 0
            longest = max(longest, now)
        return longest / self.fps


class Tracked(Shot):
    """人脸框由真实的原厂代码算出来：平滑、跟踪、选主角，认不出以后旧框留多久。扮演的只剩识别这一次认出了什么：人脸引擎，还有认头、认身体的神经网络。
    脸丢了怎么办，都要在这里看：Shot 里的框说没有就没有了，原厂其实先换成人头框，头也没有就把旧框再留一会儿。

    sees(秒, 糊成几倍) 是那一格画面里认得出“脸头身”的哪几样，糊成几倍拿清楚的范围来量；head(秒) 是人头框折算以后比脸大几倍；
    above 是他的头比镜头高几毫米，走近了头顶就会出画面，不写就一直都在画面里；upright 是相机竖着拿，人横在画面里，头顶朝左；
    front(秒) 是对焦的那一块前面挡着多远的东西，None 是没有；others 是画面里别的人，每个是 秒 -> (米, 横的位置, 认得出哪几样)，不在时是 None。"""

    def __init__(self, values, metres, *, sees=lambda t, blur: ALL, head=lambda t: 1.0, above=None, upright=False, front=lambda t: None, others=(), **more):
        self.sees, self.head, self.above, self.upright, self.front, self.others, self.faces, self.looks, self.network_at = sees, head, above, upright, front, others, [], 0, -1.0
        super().__init__(values, metres, **more)
        self.c.write(VAR["tilt"], struct.pack("<3h", *(UPRIGHT if upright else (0, 0, 0))))
        for at, value in {0x0677230A: self._engine_says, 0x067722CE: 0, 0x067B3F20: 0, 0x067077FC: 0}.items():   # 人脸引擎的结果；后面三处都和跟踪无关：登记过的脸，平滑以后还送给谁，要不要停一停
            self._answer(at, value)
        for at, v in ((0x090C5D44, 1), (0x08C43316, 1), (0x08AA7A9C, 1)):       # 开着的：人脸识别，人脸引擎，神经网络
            self.c.w8(at, v)
        self.c.w16(0x08B44272, 1444)            # 快门，和每秒帧数一起定它数几帧才算丢
        self.c.w32(0x090C68E8, self.fps)

    def aim(self, t):
        near = self.front(t)
        return self.want(t) if near is None else focus(near, self.optics)

    def _see(self, t):
        if t - self.seen_at >= 1 / 30 - 1e-6:
            then, self.seen_at = max(0.0, t - self.late), t
            blur = abs(self.path[max(0, round(then * self.fps) - 1)][2]) / self.sharp_at if self.path else 0
            about = lambda jitter: self.random.gauss(1, jitter)
            people = [(self.metres(then), 90 if self.upright else 160, self.sees(then, blur), self.wrong(then) * about(self.jitter), self.wrong(then) * self.head(then) * about(self.jitter), about(0.03), self.above)]
            people += [(*who, 1, 1, 1, None) for other in self.others if (who := other(then))]
            faces, heads, bodies = [], [], []
            for metres, x, seen, face, head, body, above in people:             # 脸宽 160 毫米，身体宽 450、高 1700；画面是 320×180
                cell = self.optics / (metres * 1000) / 36 * 320 * (1 + self.breath * (self.middle - INFINITY) / 1700)
                y = 60 if above is None else (160 if self.upright else 90) - above * cell
                if "脸" in seen and y > 160 * cell * 0.3:                       # 切掉两成以上就算认不出：相机上切掉两成时，时有时无
                    faces.append((round(x), round(y), round(160 * cell * face)))
                if "头" in seen:
                    side = 160 / 0.75 * cell * head
                    heads.append((x - side / 2, y - side * 0.6, x + side / 2, y + side * 0.6))
                if "身" in seen:
                    bodies.append((x - 225 * cell * body, y - 128 * cell, x + 225 * cell * body, y + 1572 * cell))
            if self.upright:                                                    # 横、纵对调
                faces, heads, bodies = [(y, x, size) for x, y, size in faces], *([(y, x, y2, x2) for x, y, x2, y2 in boxes] for boxes in (heads, bodies))
            self.looks += 1
            self._engine(faces)
            if t - self.network_at >= NETWORK_EACH - 1e-6:
                self.network_at = t
                self._network(bodies, heads)
        self.uc.reg_write(UC_ARM_REG_R0, STACK + 0x100)
        self.call(TRACK)

    def _engine(self, faces):
        """人脸引擎认出的，先过原厂的平滑。"""
        given, listed = STACK + 0x700, STACK + 0x800
        self.uc.mem_write(given, struct.pack("<2I4HI", self.looks, int(self.ms), 320, 180, 0, 0, listed))
        self.uc.mem_write(listed, struct.pack("<2H", len(faces), 0) + b"".join(struct.pack("<5H2xI2H", x, y, x, y, size, 0, 100, 0) for x, y, size in faces))
        self.uc.reg_write(UC_ARM_REG_R0, given)
        self.uc.reg_write(UC_ARM_REG_R1, 0)
        self.call(SMOOTH)
        self.faces = [struct.unpack("<3H", self.c.read(SMOOTHED + 20 * i, 6)) for i in range(self.c.r8(SMOOTHED + 300))]

    def _engine_says(self, to, size):
        """跟踪来要人脸引擎的结果。"""
        out = bytearray(0x890)
        struct.pack_into("<3I", out, 0, self.looks, int(self.ms), len(self.faces))
        for i, (x, y, side) in enumerate(self.faces):
            struct.pack_into("<H6x5H", out, 68 * i + 0x10, 100, x, y, x, y, side)
        struct.pack_into("<4H", out, 0x3E, *[0xFFFF] * 4)                       # 两只眼睛在哪里：没有
        self.uc.mem_write(to, bytes(out))
        self.uc.mem_write(size, struct.pack("<2H", 320, 180))
        return 0

    def _network(self, bodies, heads):
        """神经网络的结果：每样最多十个，各有四条边和把握，满分 100。"""
        out = bytearray(0x338)
        struct.pack_into("<2I2H", out, 0, self.looks, int(self.ms), 320, 180)
        for first, kind, boxes in ((0, 1, bodies), (10, 2, heads)):
            for i, box in enumerate(boxes):
                struct.pack_into("<Bx4H3B", out, 12 + 14 * (first + i), kind, *(min(max(round(v), 0), most) for v, most in zip(box, (320, 180) * 2)), 90, 0, kind == 1)
        self.c.write(NETWORK, out)
        self.c.w8(NETWORK_NEW, 1)


# ---- 不用台架 ----
FOCAL, LOCKED = 0x066569C2, 0x065FE2C0
ANSWERS = {0x0665D1FC: lambda a: {1: INFINITY, 10: NEAREST}[a[0]], 0x0661329A: 27, LENS_STEP: 500, 0x065FAA14: 1, FOCAL: 500, LOCKED: 4, 0x06605E9A: 1}
# 依次是：行程的两头，一个焦深，一帧最多走多远，正在连续对焦，焦距，还锁着，亮度正在变


class Desk:
    """单独看三个钩子怎么判断：每一帧的读数都由测试直接给，原厂的对焦过程不运行。

    box 是框的大小，sharp、fine 是两种滤镜的清晰度，lens 是镜头在哪里，state 是对焦状态，face 是有没有人脸框，zone 是第几个区域；
    seen 是这一帧真的认出了哪几样：“脸头身”，脸和头都没有就是旧框；head 是人头框的宽，折算成脸有多大；high 是它的高，画面的格子，不写就是宽的 1.2 倍；
    tilt 是相机怎么拿着，见 UPRIGHT；person 是主角第几个，不写就是有框才有主角；
    near 是估距说还要往近处走几格，None 是没有答案；goal 是它说镜头该在哪里，不写就照 near 算。
    moves 为真时，我们加进微动的那一段会真的让镜头走。"""
    EACH = 41
    GRADUAL = "box", "sharp", "fine", "near", "lens", "head", "high"

    def __init__(self, **first):
        self.c = c = camera({"focus.face": 1, "focus.log": 1})
        c.answers = dict(ANSWERS)
        self.noted = True               # 这一帧记过了
        c.w8(VAR["recording"], 1)
        c.w16(VAR["af_area"], 0x2004)
        self.now = {**dict(box=100, sharp=8000, fine=8000, near=0, goal=None, lens=2050, state=2, face=1, seen="脸", head=100, high=None, tilt=(0, 0, 0), person=None, zone=0), **first}
        self.moves = False

    def note(self):
        """原厂做完这一帧的对焦，轮到对焦记录。"""
        if not self.noted:
            self.c.call_site(ON_LOG)
        self.noted = True

    def frame(self):
        c, r = self.c, self.now
        self.note()
        self.noted = False
        c.tick(self.EACH)
        c.write(VAR["af_sharp"], struct.pack("<2I", round(r["sharp"]), round(r["fine"])))
        c.w16(VAR["face_box"] + 4, round(r["box"]))
        c.w32(VAR["lens_at"], round(r["lens"]))
        for name in ("state", "zone"):
            c.w8(VAR["af_" + name], r[name])
        c.w8(VAR["face_seen"], r["face"])
        c.w8(VAR["person"], r["person"] if r["person"] is not None else 0 if r["face"] else 255)
        c.write(VAR["people"] + 4, bytes(0 if part in r["seen"] else 15 for part in ALL))          # 他的脸、头、身体各是第几个
        wide = min(round(r["head"] / 0.75), 0xFFFF)
        high = min(round(wide * 1.2 if r["high"] is None else r["high"]), 0xFFFF)
        c.write(VAR["tilt"], struct.pack("<3h", *r["tilt"]))
        c.write(VAR["head_boxes"], struct.pack("<4H", *((0, high, 0, wide) if held_upright(*r["tilt"]) else (0, wide, 0, high))))
        c.w16(VAR["heads"] + 4, min(wide, high) * 75 // 100)
        goal = r["goal"] if r["goal"] is not None else round(r["lens"] + (r["near"] or 0) * DEPTH_STEP)
        c.write(VAR["af_zones"] + 584 * min(r["zone"], 73) + 0x214, struct.pack("<H10xi", *((0, 0) if r["near"] is None else (round((8 - r["near"]) * 1024), goal))))
        assert c.call_site(ON_FRAME) == 1, "原厂问的是亮度"
        if self.moves:
            r["lens"] += self.wobble()

    def feed(self, ms, **to):
        """接着喂 ms 毫秒。to 里写的读数在这段时间里匀速变过去，别的不变。"""
        frames, before = max(1, round(ms / self.EACH)), dict(self.now)
        for k in range(1, frames + 1):
            for name, end in to.items():
                self.now[name] = before[name] + (end - before[name]) * k / frames if name in self.GRADUAL and None not in (before[name], end) else end
            self.frame()
        return self

    def start(self, **to):
        """让它起步：读数在 0.3 秒里变过去，再等到它真的起步。"""
        n = self.count("starts")
        self.feed(300, **to)
        for _ in range(12):
            if self.count("starts") > n:
                return self
            self.frame()
        raise AssertionError("没有起步")

    def wobble(self, half=0):
        """原厂要让微动的中心移动 half，我们加上以后是多少。"""
        at, used_next = SCRATCH + 0xE000, 0x08001234
        self.c.call_site(ON_WOBBLE, half, used_next, r4=at)
        assert self.c.uc.reg_read(UC_ARM_REG_R1) == used_next, "原厂下一步要往 r1 指的地方写，不能弄坏"
        got = self.c.r16(at + 0x3A4)
        return got - (got >> 15 << 16)

    def lock(self): return self.c.call_site(ON_LOCK)

    def owe(self, units): self.c.w32(info()["symbols"]["g_follow"], round(256 * units))

    @property
    def todo(self):
        """还要加多少。"""
        v = self.c.r32(info()["symbols"]["g_follow"])
        return (v - (v >> 31 << 32)) / 256

    def row(self, name):
        """最后一帧的记录里的一列。"""
        self.note()
        return getattr(focuslog.read(self.c.read).clips[-1].frames[-1], next(k for k, title in focuslog.COLUMNS if title == name))

    def count(self, name): return self.c.diag("focus_" + name)


# ---- 场景 ----
def there_and_back(start, rise, stay):
    """从 start 起，用 rise 秒变过去，停 stay 秒，再变回来。0 到 1。"""
    return lambda t: max(0.0, min(1.0, (t - start) / rise, (start + 2 * rise + stay - t) / rise))


def wander(seed, pace):
    """在 0 上下随便飘，大多在 -1 到 1 之间，pace 秒左右换一个样子。"""
    r, v, at = random.Random(seed), 0.0, [0.0] * 8
    for _ in range(1500):
        v += -v * 0.02 / pace + r.gauss(0, 0.5) * math.sqrt(0.04 / pace)
        at.append(min(max(v, -1.5), 1.5))
    return lambda t: sum(at[int(t / 0.02) + i] for i in range(8)) / 8


def lowered(smaller, less, stay, start=3):
    """低头或者转头：框小了 smaller，脸上的细节少了 less，停 stay 秒。"""
    part = there_and_back(start, 0.3, stay)
    return dict(box=lambda t: 1 - smaller * part(t), detail=lambda t: 1 - less * part(t))


def talking(metres, seed, turned=0.12):
    """坐着说话：头一直在转、在点，身子也前后动几厘米。"""
    head, body = wander(seed, 0.4), wander(seed + 1, 0.8)
    return lambda t: metres + 0.04 * body(t), dict(box=lambda t: 1 - turned * abs(head(t)), detail=lambda t: 1 - 0.5 * abs(head(t))), 2, 20


def leaning_in(metres, seed):
    """也是坐着说话，中间往前倾 30 厘米，就停在那里。头转得更厉害，框一直在变，人却没有再走。"""
    lean, (sway, *others) = path((0, 0.3), (2, 0.3), (2.6, 0)), talking(metres, seed, 0.2)
    return lambda t: sway(t) + lean(t), *others


def swaying(metres, far, each_second):
    return lambda t: metres + far * math.sin(2 * math.pi * each_second * max(0.0, t - 2)), {}, 2, 10


TOWARD, AWAY = path((0, 5), (2, 5), (4.9, 1.5)), path((0, 1.5), (2, 1.5), (4.9, 5))         # 1.2 米/秒
SCENES = {      # 人的距离；别的；从第几秒看到第几秒
    "从 5 米走到 1.5 米": (TOWARD, {}, 2, 5.2),
    "从 1.5 米走到 5 米": (AWAY, {}, 2, 5.2),
    "慢慢走近，3 米到 1.8 米": (path((0, 3), (2, 3), (6, 1.8)), {}, 2, 6.2),
    "走两步停一下，来回": (path((0, 3), (2, 3), (2.5, 2.6), (4, 2.6), (4.5, 2.2), (6, 2.2), (6.5, 2.6), (8, 2.6), (8.5, 3)), {}, 2, 10),
    "坐着前倾 30 厘米，再靠回去": (path((0, 2), (2, 2), (2.6, 1.7), (4, 1.7), (4.6, 2)), {}, 2, 7),
    "走过来站住，低头 3 秒": (path((0, 4), (2, 4), (3.7, 2)), lowered(0.2, 0.5, 3, start=3.6), 2, 8),
    "前后晃 8 厘米，每秒一次": swaying(1.5, 0.08, 1),
    "前后晃 20 厘米，两秒一次": swaying(2, 0.2, 0.5),
    "站着不动": (lambda t: 2.5, {}, 2, 10),
    "坐着说话，头一直在动": talking(1.5, 11),
    "往前倾一下，接着说话、转头": leaning_in(1.7, 21),
    "低头 4 秒": (lambda t: 1.5, lowered(0.25, 0.5, 4), 2, 10),
    "低头 4 秒，脸上很暗": (lambda t: 2, lowered(0.15, 0.6, 4), 2, 10),
    "手挡着脸 2 秒": (lambda t: 1.8, lowered(-0.1, 0.6, 2), 2, 8),
    "光线暗了七成，3 秒": (lambda t: 2, lowered(0.08, 0.7, 3), 2, 9),
}


# ---- 脸认不出的时候 ----
def now_and_then(left):
    """每秒有 0.3 秒，只认得出 left。"""
    return lambda t, blur: left if t % 1 < 0.3 else ALL


def flickering(part, left=""):
    """零零碎碎地漏，每次识别有 part 的机会只认得出 left。原厂还没有认稳时，闪断一下就会放掉他，再认出来又从头算起。"""
    return lambda t, blur: left if random.Random(f"1 {round(t * 30)}").random() < part else ALL


def until_blurred(times):
    """糊到清楚范围的这么多倍，就什么都认不出。"""
    return lambda t, blur: ALL if blur <= times else ""


def between(start, end, left):
    """这一段时间里只认得出 left。"""
    return lambda t, blur: left if start <= t < end else ALL


def covered(metres, by, part, stay, left="身", **more):
    """第 3 秒起前面有东西挡过来，离相机 by 米：先挡一半，脸还认得出，细节少了一半，对焦看到的已经是它；再全挡住 stay 秒，只认得出 left；再让开。"""
    whole, half = 3 + part, lambda t: 3 <= t < 3 + part or 3 + part + stay <= t < 3 + 2 * part + stay
    return lambda t: metres, dict(sees=between(whole, whole + stay, left), detail=lambda t: 0.5 if half(t) else 1.0,
                                  front=lambda t: by if 3 <= t < 3 + 2 * part + stay else None, **more), 2, 9


def turned(metres, start, end):
    """背过身去，只认得出身体，细节也少了三成。"""
    return metres, dict(sees=between(start, end, "身"), detail=lambda t: 0.7 if start <= t < end else 1.0)


def dimmed(metres, start, stay, left):
    """灯暗下来，暗到只认得出 left，估距也乱说。"""
    dark, now = there_and_back(start, 0.3, stay), [0]

    def sees(t, blur):
        now[0] = dark(t)
        return left if dark(t) >= 0.9 else ALL
    return lambda t: metres, dict(sees=sees, detail=lambda t: 1 - 0.8 * dark(t), depth=lambda r, off: r.uniform(-7, 7) if now[0] > 0.5 else estimate(r, off))


def passing(metres, start, stay):
    """另一个人横着走过，侧着脸，只认得出头和身体；start 起挡在正中 stay 秒。返回某一刻他在哪里。"""
    return lambda t: (metres, 160 + 213 * (t - start - stay / 2), "头身") if abs(t - start - stay / 2) < 0.7 else None


def replaced(metres, left, came, face, detail, second=None, wall=None):
    """left 秒他走了，came 秒来了另一个人，脸是他的 face 倍大，细节是他的 detail 倍，站在 second 米，不写就和他一样远。他走了以后，对焦看到 wall 米外的
    背景，镜头就跟过去；不写就当那里还有一样远的东西，镜头一格不动。从来的人认得出时看起。"""
    another = lambda part: lambda t: part if t >= came else 1.0
    return lambda t: second or metres if t >= came else metres, dict(sees=between(left, came, ""), box=another(face), detail=another(detail),
                                                                     front=lambda t: wall if left <= t < came else None), came + 0.2, came + 4


NEARLY = path((0, 4), (2, 4), (3.8, 1.9))           # 也是 1.2 米/秒，走到一半脸就认不出了，再走半秒才站住
MISSED = {      # 和 SCENES 一样，只是人好好的，脸却认不出了
    "手挡住脸 1 秒": covered(1.8, 1.6, 0, 1),
    "手慢慢挡过来，挡住脸 1 秒": covered(1.8, 1.6, 0.25, 1),
    "另一个人从前面走过": covered(2.5, 1.2, 0, 0.6, others=[passing(1.2, 3, 0.6)]),
    "另一个人从前面慢慢走过": covered(2.5, 1.2, 0.3, 0.8, others=[passing(1.2, 3.3, 0.8)]),
    "转过身去 2 秒": (*turned(lambda t: 2, 3, 5), 2, 9),
    "灯暗到认不出，2 秒": (*dimmed(2, 3, 2, ""), 2, 9),
    "灯暗到只剩身体，2 秒": (*dimmed(2, 3, 2, "身"), 2, 9),
    "走出画面 2 秒，再回到原处": (lambda t: 2.5, dict(sees=between(3, 5, ""), front=lambda t: 6 if 3 <= t < 5 else None), 5.1, 9),      # 他不在时，对焦看到的是 6 米外的背景
    "走着走着走出画面，1 秒后回来": (path((0, 4), (2, 4), (4, 1.8)), dict(sees=between(3.4, 4.4, ""), front=lambda t: 3 if 3.4 <= t < 4.4 else None), 4.5, 7.4),
    "走近，半路认不出，1.4 秒": (NEARLY, dict(sees=between(3.3, 4.7, "")), 3.3, 6),
    "走近，半路认不出，3 秒": (NEARLY, dict(sees=between(3.3, 6.3, "")), 3.3, 8),
    "走近，半路转过身去，3 秒": (*turned(NEARLY, 3.3, 6.3), 3.3, 8),
    "换了一个人，脸小两成，细节少一半": replaced(2, 3, 5.5, 0.8, 0.5),
    "换了一个人，脸大两成，细节少一半": replaced(2, 3, 5.5, 1.2, 0.5),
    "他走开了，露出后面的人，脸小一成半": replaced(2, 3, 5.5, 0.85, 0.6, second=3, wall=3),          # 镜头已经跟到那么远，正好对着
    "他走开了，露出后面的人，脸大一成半": replaced(2, 3, 5.5, 1.15, 0.6, second=3, wall=3),
    "他走开了，另一个人来站在原处，脸小一成半": replaced(2, 3, 5.5, 0.85, 0.6, wall=3.5),
    "低着头走过来": (*turned(TOWARD, 2, 9), 2, 5.2),
    "转身走开，1.5 米到 5 米": (*turned(AWAY, 2, 9), 2, 5.2),
    "转身走三步，再转回来": (*turned(path((0, 2), (2, 2), (3.5, 3.5)), 2, 3.8), 2, 7),
    "走到跟前，头顶出了画面": (path((0, 4.1), (2, 4.1), (4.1, 1.6)), dict(sees=lambda t, blur: ALL, head=lambda t: 0.8, above=330), 2, 6.5),
    "竖着拍，头顶在画面外，转身走开": (path((0, 1.1), (2, 1.1), (4.1, 3.4)), dict(sees=between(1.5, 9, "头身"), head=lambda t: 0.8, above=320, upright=True), 2, 5.6),
}


def film(name, values, seed=1, **more):
    """把一个场景录一遍。返回清楚的时间占百分之几、最长连着糊几秒、那台相机。写明认得出什么的，人脸框由真实的跟踪代码来算。"""
    metres, others, start, end = SCENES.get(name) or MISSED[name]
    kw = {**others, **more}
    s = (Tracked if "sees" in kw else Shot)(values, metres, seed=seed, **kw).run(end)
    return s.in_focus(start, end), s.longest_blur(start, end), s


def both(name, seeds=(1, 2, 3), **more):
    """原厂和我们各录几遍：（清楚的时间占百分之几，平均；最长连着糊几秒，最差的一遍）。"""
    shots = [[film(name, values, seed, **more)[:2] for seed in seeds] for values in ({}, {"focus.face": 1})]
    return [(sum(s[0] for s in group) / len(group), max(s[1] for s in group)) for group in shots]


KINDS = {       # 表里的几列
    "24p": {},
    "60p": dict(fps=60),
    "噪点多": dict(floor=0.25),                                     # 糊透以后，清晰度还剩四分之一
    "没有估距": dict(depth=None),
    "85 毫米 f/1.8": dict(focal=85, f_number=1.8, nearest=7950),
    "不会微动的镜头": dict(kind=4),
}


SEEN = {        # 第二张表的几列，都是 24p
    "一直认得出": dict(sees=lambda t, blur: ALL),
    "每秒 0.3 秒什么都认不出": dict(sees=now_and_then("")),
    "每秒 0.3 秒只剩身体": dict(sees=now_and_then("身")),
    "每秒 0.3 秒只剩头，大三成": dict(sees=now_and_then("头身"), head=lambda t: 1.3),
    "零零碎碎，四成认不出": dict(sees=flickering(0.4)),
    "糊到 2.4 倍就认不出": dict(sees=until_blurred(2.4)),
}


def one(job):
    name, kind, on, seed = job
    return film(name, {"focus.face": on} if on else {}, seed, **{**KINDS, **SEEN}[kind])[:2]


def table(kinds, seeds=range(1, 7)):
    from multiprocessing import Pool
    first, *_ = kinds
    jobs = [(name, kind, on, seed) for name in SCENES for kind in kinds for on in (0, 1) for seed in seeds]
    with Pool(6) as pool:
        got = dict(zip(jobs, pool.map(one, jobs, chunksize=4)))
    share = lambda names, kind, on: sum(got[n, kind, on, s][0] for n in names for s in seeds) / len(names) / len(seeds)
    blur = lambda name, on: max(got[name, first, on, s][1] for s in seeds)
    print(f"| 清楚的时间占百分之几，原厂 → 打开以后 | {' | '.join(kinds)} | {first}，最长糊几秒 |\n|---|{'---|' * (len(kinds) + 1)}")
    for title, names in (*((n, [n]) for n in SCENES), ("平均", list(SCENES))):
        cells = [f"{share(names, k, 0):.0f} → {share(names, k, 1):.0f}" for k in kinds]
        print(f"| {title} | {' | '.join(cells)} | " + (f"{blur(title, 0):.1f} → {blur(title, 1):.1f} |" if title in SCENES else " |"))


if __name__ == "__main__":
    table(KINDS)
    table(SEEN)
