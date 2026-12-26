"""对焦记录的台架：focus.py 的相机，加上真实的原厂认人代码和录像键。

每一帧照原厂的次序跑三步：认人（0x067031C8：人脸引擎、认人头和身体的网络各给一批框，由它配成人、选主角、写人脸框），对焦（0x0661247A），
然后是接着的那次调用，对焦记录就接在那里。引擎和网络这一次认没认出、框有多大，由这里扮演。

.venv/bin/python -m tests.focuslog 对焦.csv 把相机上记下的读数喂给现在的固件，重算一遍每帧的判断：没有改过对焦的条件时，应当和记下的一模一样；
改过以后，看它在真的素材上会怎么判断。"""
import math
import random
import struct
import sys
from pathlib import Path

from unicorn.arm_const import UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_SP

from tests.camera import SCRATCH, STACK, VAR, info
from tests.focus import EACH_FRAME, FOCAL, INFINITY, LENS_STEP, LOCKED, NETWORK_EACH, ON_FRAME, ON_LOCK, ON_LOG, ON_WOBBLE, Desk, Shot
from tests.helpers import camera
from tools import focuslog, layout
from tools.camera import diag_fields

AFTER = 0x067080B4                                          # ON_LOG 那次调用原来去哪里
SMOOTH, PEOPLE, ENGINE = 0x067B41CC, 0x067031C8, 0x0677230A # 引擎的结果先平滑；认人；它向引擎要结果
NOBODY = 0x066FB09A                                         # 原厂把主角清成“没有”
OPEN, MARKED, OPEN_DEPTH = 0x090C66C6, 0x090C66C4, 0x0665AD9C       # 镜头最大的光圈，和镜头上标的；一个焦深，照最大的光圈给
FACES, FACES_COUNT = 0x08CE6EE4, 0x08CE7010                 # 平滑以后的脸
NETWORK, NETWORK_NEW = 0x08D0E7C0, 0x08D0E6C4               # 网络的一批结果；有没有新的
LIST, BATCH = STACK + 0x800, STACK + 0x700
SIZE = 320, 180                                             # 16:9 的画面，用相机的格子算


class Take(Shot):
    """先不录，rolling 为真的那些秒才在录。face、head、body(秒, 离焦几微米) 是引擎和网络这一次认没认出来；head_size 是人头折算成脸以后，比脸大几倍；
    shoulders 是身体多宽，毫米；widest 是镜头最大的光圈，不写就是开到最大。每一格画面真的是在哪里拍的，记在 shots 里：(秒, 镜头的位置)。"""
    def __init__(self, values, metres, *, rolling=lambda t: True, face=lambda t, off: True, head=lambda t, off: True, body=lambda t, off: True, head_size=1.0, shoulders=450, widest=None, prepare=lambda c: None, **more):
        self.rolling, self.sees, self.widest = rolling, (face, head, body), widest
        self.head_size, self.shoulders, self.at, self.faces, self.batch, self.shots, self.network_at = head_size, shoulders, 0.0, [], 0, [], -1.0

        def lens(c):
            if widest:
                c.w16(OPEN, round(512 * math.log2(widest)))
            c.w16(MARKED, c.r16(OPEN))
            prepare(c)
        super().__init__(values, metres, **{**more, "recording": False, "prepare": lens})
        c = self.c
        for at, value in {AFTER: 0, ENGINE: self._engine, 0x067077FC: 0, 0x067722CE: 1, 0x067B3F20: 0}.items():
            self._answer(at, value)
        for at, value in ((0x090C5D44, 1), (0x08AA7A9C, 1), (0x090C93E0, 0), (0x08C4330C, 5), (0x08C4330D, 8), (0x08C43314, 0), (0x08C43315, 1), (0x08C43316, 1), (0x08C43312, 0)):
            c.w8(at, value)
        for at, value in ((0x08B44272, 1444), (0x08B44284, 0), (0x08C432F0, 0x80)):
            c.w16(at, value)
        c.w32(0x090C68E8, self.fps)
        super().call(NOBODY)

    def _answer(self, at, value):
        super()._answer(at, round(self.widest * 11.88) if at == OPEN_DEPTH and self.widest else value)

    def frame(self):
        super().frame()
        self.shots.append((self.n / self.fps, self.past[-1][0]))

    def _detector(self, t):
        self.at = t
        return 0                        # 人脸框由原厂的认人代码来写，见 call

    def call(self, at):
        if at != EACH_FRAME:
            return super().call(at)
        self.c.w8(VAR["recording"], self.rolling(self.at))
        self._people(self.at)
        got = super().call(at)
        self._site(ON_LOG)
        return got

    def _site(self, at):
        """执行原厂代码里 at 处的那条 BL，回到下一条指令时停下。"""
        self.uc.reg_write(UC_ARM_REG_SP, STACK + 0x3F000)
        self.uc.emu_start(at | 1, at + 4, count=1_000_000)
        assert self.uc.reg_read(UC_ARM_REG_PC) & ~1 == at + 4, "没有回到调用处"

    # ---- 认人 ----
    def _off(self, t):
        """拍这一格时离焦多少微米。"""
        k = min(max(round(t * self.fps) - 1, 0), len(self.path) - 1)
        return abs(self.path[k][2]) if self.path else 0.0

    def _engine(self, out, size):
        d = bytearray(0x890)
        struct.pack_into("<3I", d, 0, self.batch, int(self.ms), len(self.faces))
        for i, (x, y, wide) in enumerate(self.faces):
            struct.pack_into("<H", d, 68 * i + 0x10, 100)
            struct.pack_into("<5H", d, 68 * i + 0x18, x, y, x, y, wide)
        struct.pack_into("<4H", d, 0x3E, *[0xFFFF] * 4)
        self.uc.mem_write(out, bytes(d))
        self.uc.mem_write(size, struct.pack("<2H", *SIZE))
        return 0

    def _people(self, t):
        """引擎每秒最多 30 次，网络最多 12 次，都晚 late 秒。"""
        if t - self.seen_at >= 1 / 30 - 1e-6:
            then, self.seen_at, self.batch = max(0.0, t - self.late), t, self.batch + 1
            one, off, bump = self.optics / (self.metres(then) * 1000) / 36 * 320, self._off(then), lambda much: 1 + self.random.gauss(0, much)
            face = 160 * one * self.wrong(then) * (1 + self.breath * (self.middle - INFINITY) / 1700)
            sees_face, sees_head, sees_body = (sees(then, off) for sees in self.sees)
            self._smooth([(160, 60, round(face * bump(self.jitter)))] if sees_face else [])
            wide = face * self.head_size / 0.75 * bump(self.jitter)
            head = (160 - wide / 2, 60 - wide * 0.6, 160 + wide / 2, 60 + wide * 0.6) if sees_head else None
            wide, top = self.shoulders * one * bump(0.02), 60 - face * 0.8
            body = (160 - wide / 2, top, 160 + wide / 2, top + 1700 * one) if sees_body else None
            if t - self.network_at >= NETWORK_EACH - 1e-6:
                self.network_at = t
                self._network(head, body)
        self.uc.reg_write(UC_ARM_REG_R0, STACK + 0x100)
        super().call(PEOPLE)

    def _smooth(self, faces):
        self.uc.mem_write(LIST, struct.pack("<2H", len(faces), 0) + bytes(0x100))
        for i, (x, y, wide) in enumerate(faces):
            self.uc.mem_write(LIST + 20 * i + 4, struct.pack("<6HI2H", x, y, x, y, wide, 0, 0, 100, 0))
        self.uc.mem_write(BATCH, struct.pack("<2I4HI", self.batch, int(self.ms), *SIZE, 0, 0, LIST))
        self.uc.reg_write(UC_ARM_REG_R0, BATCH)
        self.uc.reg_write(UC_ARM_REG_R1, 0)
        super().call(SMOOTH)
        self.faces = [struct.unpack("<3H", self.c.read(FACES + 20 * i, 6)) for i in range(self.c.r8(FACES_COUNT))]

    def _network(self, head, body):
        """一批结果：人头在后 10 格，身体在前 10 格，各写左上角和右下角。"""
        d = bytearray(0x338)
        struct.pack_into("<2I2H", d, 0, self.batch, int(self.ms), *SIZE)
        for kind, at, box in ((1, 0, body), (2, 10, head)):
            if box:
                x1, y1, x2, y2 = (min(max(0, round(v)), SIZE[i % 2]) for i, v in enumerate(box))
                struct.pack_into("<Bx4H3B", d, 12 + 14 * at, kind, x1, y1, x2, y2, 90, 0, kind == 1)
        d[0x23C] = 1
        d[0x256:0x283] = bytes(b * 7 % 251 // 3 for b in range(45))         # 身体的样子，认是不是同一个人用
        self.c.write(NETWORK, d)
        self.c.w8(NETWORK_NEW, 1)

    def log(self): return focuslog.read(self.c.read)

    def film(self, table, start, end, *, lost=0.25, luck=0.3, across=3840, seed=5, every=1):
        """不经过画面，照每一格真的样子造一份 face.swift 那样的表，录像从第 start 秒到第 end 秒。只看得出后面算得对不对，看不出 Vision 在真人的脸上准不准。
        弥散圆超过脸宽的 lost 倍，就多半找不到脸，只有 luck 那么几成还找得到。every：传感器读几帧，录像里才有一帧。返回传感器读的每一格离对准真的有多少格，正的是太近。"""
        r, off = random.Random(seed), []
        with open(table, "w", encoding="utf-8") as f:
            print("n,t,across,x,y,w,h,conf,yaw,pitch,roll,b0,b90,b45,b135,edges,eyes,mean", file=f)
            for n, (t, lens) in enumerate((t, lens) for t, lens in self.shots if start <= t < end):
                off.append(lens - self.want(t))
                if n % every:
                    continue
                n //= every
                wide, spot = 160 * self.optics / (self.metres(t) * 1000) / 36 * across * self.wrong(t) * r.gauss(1, 0.02), abs(off[-1]) / self.sharp_at * 30 / 36000 * across
                found = self.sees[0](t, 0) and (spot < lost * wide or r.random() < luck)
                four = [math.hypot(0.45 * across / 1920, spot / 4) * r.gauss(1, 0.08) for _ in range(4)]
                turned = math.degrees(math.acos(min(1, self.wrong(t))))
                print(f"{n},{n * every / self.fps:.5f},{across}," + (f"900,400,{wide:.1f},{wide:.1f},0.90,{turned:.1f},0.0,0.0,{','.join(f'{v:.3f}' for v in four)},100,{0.4 * wide:.1f},120" if found else ",,,,0,,,,,,,,,,"), file=f)
        return off


# ---- 重算 --------------------------------------------------------------------
FOLLOW = 1, 2                                               # g_follow 里的第几个字：上一帧的时刻，那是第几次开机


def replay(clip) -> "focuslog.Clip":
    """不要镜头，也不要原厂的对焦过程：把记下的读数按次序喂给我们的钩子，判断由现在的固件重做一遍，再由对焦记录自己记下来。返回重算的那一段。

    从录下第一帧以后的状态接着算，所以第一帧不能比。没有那份状态的（追焦当时关着、开头盖掉了、固件里状态的样子变了），就当从这里起才打开：头几秒它还在认人。
    镜头的位置是当时的，不会照着重算出来的走：判断和当时一不一样，看得准；不一样以后画面会怎么变，看不出来，那要到 focus.py 的台架里去量。"""
    c, F, at = camera({"focus.face": 1, "focus.log": 1}), clip.frames, SCRATCH + 0xE000
    names, sizes, fields = info()["symbols"], info()["sizes"], {name: layout.DIAG_AT + offset for name, offset, *_ in diag_fields()}
    c.w32(fields["focus_frames"], F[0].n)                   # 编号、第几段都接着原来的
    c.w32(fields["focus_clips"], clip.number - 1)
    c.write(fields["focus_lens"], struct.pack("<5I", *clip.raw["lens"]))     # 开录时可能正半按着快门，还轮不到我们去读镜头
    c.w8(VAR["recording"], 1)
    now = {}
    c.answers = {0x0665D1FC: lambda a: {1: now["f"].far, 10: now["f"].nearest}[a[0]], 0x0661329A: lambda a: now["f"].depth, LENS_STEP: lambda a: focuslog.NO_STEP if now["f"].step is None else now["f"].step,
                 FOCAL: lambda a: now["f"].focal, 0x065FAA14: lambda a: now["f"].ours, LOCKED: 4, 0x06605E9A: 1}
    for k, f in enumerate(F):
        now["f"] = f
        c.tick(f.dt if k else Desk.EACH)
        read_back(c, f)
        if f.ran:
            c.call_site(ON_FRAME)
        if f.asked:
            c.call_site(ON_LOCK)
        if f.wobble is not None:
            c.call_site(ON_WOBBLE, f.half, r4=at)
        c.call_site(ON_LOG)
        if not k and resumable(clip):
            state = bytearray(clip.state)
            when, boot = struct.unpack_from("<2I", state, 4 * FOLLOW[0])
            struct.pack_into("<2I", state, 4 * FOLLOW[0], (c.now - (clip.start - when)) & 0xFFFFFFFF, c.r32(layout.KEEP_AT) if boot == clip.boot else 99)
            c.write(names["g_follow"], bytes(state[:sizes["g_follow"]]))
    again = focuslog.read(c.read).clips[-1]
    if resumable(clip):
        again.frames[0].on = F[0].on                        # 第一帧还没有接上：当时已经在跟的，不能当成第二帧才起步
    return again


def resumable(clip) -> bool: return bool(clip.state) and not clip.lost and clip.whole and len(clip.state) == info()["sizes"]["g_follow"]


def read_back(c, f):
    """把这一帧读到的数写回原厂内存里原来的地方。"""
    zone = min(f.zone, 73)
    c.write(VAR["af_zone_sharp"] + 12 * zone, struct.pack("<2I", f.there_sharp, f.there_fine))
    c.write(VAR["af_sharp"], struct.pack("<2I", f.sharp, f.fine))
    c.write(VAR["af_zones"] + 584 * zone + 0x214, struct.pack("<H10xi", *((0, 0) if f.off is None else (round((f.off + 8) * 1024), f.goal))))
    c.w8(VAR["af_zone"], f.zone), c.w8(VAR["af_state"], f.state), c.w16(VAR["af_area"], int(f.area, 16)), c.w32(VAR["lens_at"], f.lens), c.w8(VAR["af_zooming"], f.zooming)
    c.w16(VAR["af_wobble"], f.wobble or 0), c.w16(VAR["wobble_width"], 0 if f.narrow else f.wobble or 0), c.w8(VAR["wobble_near"], f.near or 0)
    c.w8(VAR["af_step"], f.stage or 0), c.w8(VAR["af_usable"], f.usable or 0), c.w8(VAR["af_fresh"], f.fresh or 0), c.w16(VAR["af_pace"], f.pace or 0)
    c.write(VAR["af_command"], bytes([f.order if f.ordered else 0, f.order or 0]))
    c.write(VAR["face_box"], struct.pack("<3H", f.face_x or 0, f.face_y or 0, f.box))
    c.w8(VAR["face_seen"], f.seen), c.w8(VAR["subject_face"], 0 if f.face else 255), c.w32(VAR["subject_kind"], f.kind), c.w32(VAR["network_count"], c.r32(VAR["network_count"]) + f.network)
    person = 255 if f.person is None else f.person
    c.write(VAR["subject"] + 0x38, struct.pack("<4H", f.body_x or 0, f.body_y or 0, f.body_w or 0, f.body_h or 0))
    c.w8(VAR["person"], person), c.w32(VAR["subject"] + 0x58, f.subject)
    if person < 5:
        c.write(VAR["people"] + 488 * person + 4, bytes(0 if there else 255 for there in (f.face, f.head_w, f.body_w and f.subject == 1)))       # 主角丢了，身体框还留着旧的
    wide, high, x, y = (v or 0 for v in (f.head_w, f.head_h, f.head_x, f.head_y))
    left, top = max(0, x - wide // 2), max(0, y - high // 2)
    c.write(VAR["head_boxes"], struct.pack("<4H", left, left + wide, top, top + high)), c.w16(VAR["heads"] + 4, min(wide, high) * 75 // 100)


def differences(clip, again) -> list:
    """重算出来的和记下的有哪里不一样：(第几帧, 哪一列, 记下的, 重算的)。头的位置差一格不算，那是除以二。"""
    return [(k, title, getattr(a, name), getattr(b, name)) for k, (a, b) in enumerate(zip(clip.frames, again.frames)) if k for name, title in focuslog.COLUMNS
            if name not in ("ms", "head_x", "head_y") and getattr(a, name) != getattr(b, name)]


def main(path) -> None:
    log, now = focuslog.load(Path(path)), info()["build"]
    if log.build != now and any(map(resumable, log.clips)):
        print(f"这份是 {log.build} 记下的，现在的固件是 {now}：中间动过追焦记着的状态（focus.c 的 Follow）的话，开头就接错了，重算的别信")
    for clip in log.clips:
        if len(clip.frames) < 2:
            continue
        again, wrong = replay(clip), []
        when = lambda c: "、".join(f"{c.frames[k].ms / 1000:.1f}" for k in focuslog.starts(c)) or "没有"
        print(f"第 {clip.number} 段，{len(clip.frames)} 帧：")
        if clip.follows:
            wrong = [d for d in differences(clip, again)]
            print("  每帧的判断和相机上记下的一模一样" if not wrong else f"  从第 {wrong[0][0]} 帧（第 {clip.frames[wrong[0][0]].ms / 1000:.1f} 秒）起不一样：{wrong[0][1]} 记下的是 {wrong[0][2]}，重算的是 {wrong[0][3]}；一共 {len({k for k, *_ in wrong})} 帧")
            print(f"  起步在第几秒：记下的 {when(clip)}；重算的 {when(again)}")
            if not resumable(clip):
                print("  没有开头的状态，是从头认识的，头几秒不一样是应该的")
            if wrong and clip.jumps:
                print("  焦距、行程一直在来回跳，没有逐次记下，差几帧是应该的")
        else:
            print(f"  当时没有开追焦。现在的固件在这段素材上，会在这几秒起步：{when(again)}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("用法：.venv/bin/python -m tests.focuslog 对焦.csv")
    main(sys.argv[1])
