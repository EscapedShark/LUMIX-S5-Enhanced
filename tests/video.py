"""录像测试的台架：界面、成像、录制三段，都运行真实的原厂代码。"""
import struct

import catalog
from catalog.model import Call, Insert
from tests.camera import SCRATCH, STACK, VAR, Camera
from tests.helpers import camera
from tools import stock

FULL, PIXEL, APSC = 0, 1, 2                             # 图像区域。1 是一个像素对一个像素，2 是 APS-C；原厂菜单里的次序是 0、2、1
FHD, UHD, C4K, K59 = 4, 5, 6, 10                        # 尺寸
ASPECT = {C4K: 0x600, 11: 0x200}                        # 画面比例的编号，跟着尺寸走：17:9、3:2，别的是 16:9 的 0x300
P24, P25, P30, P48, P50, P60, P100, P120 = 0, 2, 3, 4, 6, 7, 8, 9       # 帧率。P48 是 47.95
QUALITIES = 0x070C4F98                                  # 原厂的录像规格表：221 条，每条 10 个字，第 3、4 个是尺寸和帧率
CHOICE, IMAGING, OUT = 0x062AFA05, 0x090C9408, SCRATCH + 0xD000         # 用户选的区域；成像设置；放结果的地方
SYSTEM_50, SLOW_QUICK = 0x08CC59EC, 0x08CC5617                          # 界面那边的：1 为系统频率 50.00Hz；1 为慢动作、快动作
DRIVE, RATE, WINDOW = 0x06FB0820, 0x06FB0A12, 0x06FC0C1C                # 传感器读法 -> 驱动模式、每秒帧数 × 100；驱动模式 -> 有效画面
MODES, ROOM = 0x06FB0778, 8                             # 两张录像模式表的指针和条目数
GROUPS = {g.name: g for g in catalog.GROUPS}
SITES: dict[str, list[int]] = {}                        # 钩子 -> 原厂从哪里调用它
for _group in catalog.GROUPS:
    for _it in _group.items:
        if isinstance(_it, (Call, Insert)):
            SITES.setdefault(_it.hook, []).append(_it.at)
BLOCKS = {"video_encoder": 29, "video_tiles": 96, "video_tuning": 467}  # 录制的三份参数各多少个字
UNLOCK = {"video.unlock": 1}                            # “解锁录像格式”：几种全画幅规格都跟着它开
PARTS = ("modes_ntsc", "modes_pal", "sizes", "full60", "wide_sensor", "wide")           # 要全都在位，才录成我们的尺寸；放行还要加上 full_pick


def copy(c, at, image, size):
    """原厂开机时从镜像拷到内存的一块初值。"""
    c.write(at, bytes(stock.image()[image - stock.BASE:image - stock.BASE + size]))


def words(at, n):
    return list(struct.unpack(f"<{n}I", stock.image()[at - stock.BASE:at - stock.BASE + 4 * n]))


FILE_FORMAT = 0x06825296                                # 原厂的函数：画质 -> 文件格式的编号
FILE_FORMATS = {row[0]: row for row in (words(0x06E3B1BC + 60 * k, 15) for k in range(242))}      # 编号 -> [1] 种类，[2] 帧率，[4] 编码，[11][12] NTSC、PAL 用哪个编码编号


class Screen:
    """界面这一段：哪些区域能用，最终生效的是哪个。values 是一份设置，或者一台已经开着的相机。"""
    def __init__(self, values, quality, small_lens=0, slow=0):
        self.c = c = values if isinstance(values, Camera) else camera(values)
        self.quality = quality
        copy(c, 0x08AA45E0, QUALITIES, 222 * 40)                        # 录像规格表，连同结尾
        c.real = [(0x06450000, 0x066C0000)]
        c.answers = {0x066B492A: quality, 0x0668642E: small_lens, 0x06806F7C: 1, 0x066B26E6: slow,      # 当前规格；装着 APS-C 镜头；不在自定义模式里；在慢动作、快动作的档位
                     **dict.fromkeys((0x066B7308, 0x066B720A, 0x066B2340, 0x066B2332, 0x066B501E, 0x066BA4D8, 0x066C1958), 0)}

    @property
    def allowed(self):
        return [a for a in (FULL, APSC, PIXEL) if self.c.call(0x06458FA2, a)]

    @property
    def in_effect(self):
        """依次选三种区域，各自最终生效的是哪一种。界面有两条路去算，说法要一致。"""
        out = []
        for choice in (FULL, APSC, PIXEL):
            self.c.w8(CHOICE, choice)
            out.append(self.c.call(0x06459032))
            assert self.c.call(0x0645DB1C, self.quality) == out[-1], "两条路说法不一"
        return out

    @property
    def greyed(self):
        """菜单里“视频图像区域”（0xC2）因为哪几条原因变灰。"""
        return [n for n in range(0x33) if self.c.call(0x066BBE60, n, 0xC2, SCRATCH)]


def imaging(c, size, rate, area=FULL, state=2):
    """成像设置。state 2 是录像档或正在录像，0 是拍照档。"""
    c.write(IMAGING, bytes(0x300))
    c.w16(IMAGING + 0x188, ASPECT.get(size, 0x300))
    for at, v in ((0xB3, area), (0x187, rate), (0x18A, size), (0x18B, rate), (0x18C, size), (0xAC, state), (0x144, 30), (0x13, 3)):
        c.w8(IMAGING + at, v)


class Sensor:
    """成像这一段：按生效的尺寸、帧率和区域，用哪一行、传感器怎样读、裁多大。values 是一份设置，或者一台已经开着的相机。"""
    def __init__(self, values, size, rate, area=FULL):
        self.c = c = values if isinstance(values, Camera) else camera(values)
        copy(c, 0x08AABDB8, 0x070CC770, 34 * 33)                        # 每一行的“尺寸和区域”标志
        imaging(c, size, rate, area)
        c.real = [(0x06490000, 0x06800000)]
        c.answers = dict.fromkeys((0x066647B2, 0x066649C2, 0x0671699C, 0x0666451C), 0)  # 没有别的取景事件
        c.answers[0x06666240] = self.complain
        c.answers[0x066C261C] = lambda a: c.write(a[0], bytes(a[1]))    # 清零一块内存
        self.complaints = []
        self.row, self.mode = c.call(0x0649DEE4), c.call(0x0649DF88, 8)
        c.call(0x0649E09A, self.mode, OUT)
        self.size, self.key, self.rate, _, self.flags = struct.unpack("<I28x4I", c.read(OUT, 0x30))
        self.drive = c.r32(DRIVE + 4 * self.key), c.r16(RATE + 2 * self.key)
        self.crop = self.crop_now()

    def crop_now(self):
        """裁多大，从原厂的两处调用点进去；原厂还会记在 0x08AB1694，别处也看它。"""
        got = set()
        for site in SITES["video_crop"]:
            self.c.w32(STACK + 0x3F000, OUT + 0x100)                    # 第五个参数在栈顶
            self.c.call_site(site, OUT, 2, 0, 0)                        # 2：16:9
            got |= {struct.unpack("<II", self.c.read(at, 8)) for at in (OUT + 0x100, 0x08AB1694)}
        size, = got
        return size

    def complain(self, a):
        """原厂查不到时会记一条错误。"""
        self.complaints.append(a[0])

    def equivalent(self, kind=2, view=None):
        """装着 50 毫米的镜头，写进文件的等效焦距是多少毫米：算它的原厂函数真的跑一遍。kind 2 是录像，1 是照片；view 是正在用的取景。"""
        c = self.c
        use_view(c, self.mode if view is None else view)
        c.w16(0x090C5D30 + 0x4BC, 500)                                  # 镜头自己报的焦距，单位 0.1 毫米
        c.answers.update({0x06658286: 0, 0x065CF7F6: 1000, 0x065C8DB4: 0x400, 0x0659A1DA: 0})      # 焦距以镜头报的为准；没有增距镜；没有数码变焦
        return c.call(0x067A2E2A, kind, IMAGING) / 10


class Recorder:
    """录制这一段：六个地方各自问到的画面尺寸，都从原厂的调用点进去。"""
    CODES = {(UHD, P60): (0x1024, 0x2BC), (UHD, P50): (0x1025, 0x2BC), **dict.fromkeys(((UHD, P48), (K59, P48)), (0x1061, 0x2BE)),
             **dict.fromkeys(((C4K, P50), (K59, P50)), (0x104A, 0x2AF))}                    # 成像那边的尺寸和帧率 -> 编码的编号、文件格式的编号
    FRAMES = {UHD: (3,), C4K: (8,), K59: (0x0F, 0x0D)}                  # 原厂对“送去编码的画面有多大”的编号

    def __init__(self, values, rate=P60, area=FULL, state=2, size=UHD):
        self.c = c = camera(values)
        self.mode, self.kind = self.CODES[size, rate]
        self.frames = self.FRAMES[size]
        imaging(c, size, rate, area, state)
        c.real = [(0x065A3000, 0x065B3000), (0x0656D000, 0x0656F000), (0x066DF830, 0x066DF98E), (0x077C1000, 0x077C3000), (0x068C3C6C, 0x068C3C70)]

    def table(self, hook, mode=None):
        """一份参数：在哪里、是什么。几处调用要给出同一份。"""
        at, = {self.c.call_site(site, mode or self.mode) for site in SITES[hook]}
        n = BLOCKS[hook]
        return at, list(struct.unpack(f"<{n}I", self.c.read(at, 4 * n)))

    def codec(self, mode=None):
        self.c.w32(OUT + 8, mode or self.mode)
        self.c.call_site(SITES["video_codec_size"][0], OUT, OUT + 0x20, OUT + 0x24)
        return struct.unpack("<II", self.c.read(OUT + 0x20, 8))

    def file(self, kind=None):
        self.c.call(SITES["video_file_size"][0], kind or self.kind, OUT + 0x30, OUT + 0x34)
        return struct.unpack("<II", self.c.read(OUT + 0x30, 8))

    def frame(self, kind=None, fixed=0):
        kind, got = self.frames[0] if kind is None else kind, set()
        for site in SITES["video_frame_size"]:
            self.c.w32(STACK + 0x3F000, OUT + 0x60)                     # 第五个参数在栈顶
            self.c.call_site(site, fixed, kind, OUT + 0x40, OUT + 0x50)
            got.add(struct.unpack("<HH", self.c.read(OUT + 0x40, 4)))
        size, = got
        return size

    @property
    def sizes(self):
        """六个地方问到的，应该只有一个数。"""
        encoder, tiles, tuning = (self.table(hook)[1] for hook in BLOCKS)
        return {tuple(encoder[8:10]), (tiles[56], tiles[57]), (tiles[66], tiles[67]), (tiles[54] + tiles[64], tiles[55]), (tiles[88] + tiles[90], tiles[89]),
                (tuning[459] + tuning[461], tuning[460]), (tuning[459] + tuning[461], tuning[462]), self.codec(), self.file(), *map(self.frame, self.frames)}


def hand_over(c, size, rate, area, slow=0):
    """界面把整包设置换成成像设置：原厂的转换函数真的跑一遍，从它的调用点进去。slow 为 1 是慢动作、快动作。"""
    context, ui, other = SCRATCH + 0x8000, 0x08CC0DA0, SCRATCH + 0x9000
    c.real = [(0x06805A00, 0x06806F80), (0x066C2000, 0x066C3000)]
    c.write(OUT, bytes(0x300))
    c.write(context, struct.pack("<I", other) * 0x140)                  # 别的指针都指到一块空内存
    c.write(other, bytes(0x400))
    c.w32(context + 0x47C, ui)
    c.w8(ui + 0x1076, rate)
    c.w8(ui + 0x1078, size)
    c.w16(ui + 0x107A, ASPECT.get(size, 0x300))
    c.w8(SLOW_QUICK, slow)
    c.w8(other + 0x51, area)
    c.call_site(SITES["video_settings"][0], OUT, context)
    return bytearray(c.read(OUT, 0x300))


class Follower:
    """原厂的界面和成像跟着走的样子：画质选着 quality（4K 47.95p），图像区域选着 FULL。开机时，以及有人请它重新评估时，照当时
    内存里的样子算出用哪种规格、哪个区域，交给成像，换到那个取景。每一步都由真实的原厂代码算；查不到读法就是黑屏。"""
    REVIEW, CHOSEN = 0x0645CED6, 0x062AFABA                             # 请它重新评估的函数；用户选的画质存在哪里
    FORMATS = {row[0]: row[2:4] for row in (words(QUALITIES + 40 * k, 4) for k in range(221))}         # 画质 -> 尺寸、帧率

    def __init__(self, c, quality=0x9D):
        self.quality = quality
        self.now, self.asked = self.evaluate(c), self.reviews(c)

    def reviews(self, c): return sum(at == self.REVIEW for at, *_ in c.calls)

    def evaluate(self, c):
        real, answers, chosen, area, on_step = c.real, c.answers, c.r16(self.CHOSEN), c.r8(CHOICE), c.on_step
        c.on_step = on_step and (lambda at: None)                       # 断电扫描只停在我们的代码里
        try:
            c.w16(self.CHOSEN, self.quality)
            c.w8(SYSTEM_50, self.FORMATS[self.quality][1] in (P25, P50, P100))
            screen = Screen(c, self.quality)
            c.answers.update({0x066B48DA: 6, 0x066B6CFC: 0, 0x066B70B4: 0, 0x066B75F0: 1})     # 6 = MOV；别的限制都没有
            quality = c.call(0x066B777E, 0)                             # 选的画质这时不能用的话，原厂会换成别的
            size, rate = self.FORMATS[quality]
            screen.quality = c.answers[0x066B492A] = quality
            told = hand_over(c, size, rate, screen.in_effect[0])
            sensor = Sensor(c, told[0x18A], told[0x187], told[0xB3])
            assert sensor.mode and not sensor.complaints, f"没有读法，会黑屏：规格 {quality:#x}，尺寸 {told[0x18A]}，区域 {told[0xB3]}"
            use_view(c, sensor.mode)
            return quality, told[0x18A], told[0xB3], sensor.mode, sensor.drive, sensor.crop
        finally:
            c.real, c.answers, c.on_step = real, answers, on_step
            c.w16(self.CHOSEN, chosen)
            c.w8(CHOICE, area)

    def follow(self, c):
        """有人请它重新评估过，就照现在的样子再走一遍。"""
        if self.reviews(c) != self.asked:
            self.now, self.asked = self.evaluate(c), self.reviews(c)


def use_view(c, now, target=0):
    """正在用的和正要切换到的取景模式。"""
    for at, mode, slot in ((0x0B700000, target, 0), (0x0B700040, now, 1)):
        c.w32(at, mode)
        c.w32(VAR["views"] + 4 * slot, at if mode else 0)


def window(drive):
    """这种驱动模式实际给出多大的画面（一对像素算一个），横竖各缩小几倍。"""
    at = next(stock.u32(WINDOW + 8 * k + 4) for k in range(24) if stock.u32(WINDOW + 8 * k) == drive)
    return (stock.u16(at + 2 * 27), stock.u16(at + 2 * 28)), (stock.u16(at + 2 * 14), stock.u16(at + 2 * 15))


def break_one(c, it):
    """把一处改动换回原厂的，好像原厂刚重新载入了那块内存。"""
    if hasattr(it, "value"):
        c.w16(it.at, it.stock)
    else:
        c.w32(it.at, stock.u32(it.at))
