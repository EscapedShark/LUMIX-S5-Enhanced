"""相机模型。

真实的部分：底座镜像（含常驻加载器）、我们的程序，全部在 ARM 模拟器里执行。
扮演的部分：原厂系统。默认情况下，对原厂函数的调用不执行，由这里给出结果；
存储卡是一个字典，图形驱动把像素画进内存里的表面，绘制任务和界面任务由测试驱动。
时间是虚拟的，只在等待或测试要求时前进。
"""
from __future__ import annotations

import ctypes
import functools
import json
import mmap
import random
import struct
import tempfile
from pathlib import Path

from unicorn import arm_const, UC_ARCH_ARM, UC_HOOK_CODE, UC_HOOK_MEM_WRITE, UC_MODE_THUMB, UC_PROT_ALL, Uc
from unicorn.arm_const import (UC_ARM_REG_CPSR, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
                               UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10,
                               UC_ARM_REG_R11, UC_ARM_REG_R12, UC_ARM_REG_SP, UC_CPU_ARM_CORTEX_A15)

from catalog import stock as sym
from tools import base, layout, stock, thumb, toolchain

ROOT = stock.ROOT
IMG, IMG_END, RAM, RAM_END, ALIAS = 0x06280000, 0x08100000, 0x08100000, 0x10000000, 0x80000000
STACK, STOP, SCRATCH = 0x30000000, 0x30100000, 0x30200000
ARGS = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)
KEPT = (UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11)    # 被调用者要保存
FN = {name: at for name, at, *_ in sym.FUNCTIONS}
VAR = {name: at for name, at, *_ in sym.VARIABLES}
AT_FN = {at: name for name, at in FN.items()}
SECTOR = 512
MS_PER_COMMAND = 2.13                   # 相机实测
SURFACE_W, SURFACE_H = 1024, 768        # 实测的界面表面大小
REAR, FINDER, FINDER_120 = 0, 1, 12     # 原厂界面怎样显示在相机自己的屏幕上（gui_panel）：后屏、取景器、每秒 120 帧的取景器

# 菜单按键（原厂按键事件编号，原始状态里的位置）
UP, DOWN, LEFT, RIGHT, OK, BACK, INFO = 5, 6, 3, 4, 7, 8, 9
NEXT, PREVIOUS = 0x11, 0x10
HALF_PRESS, FULL_PRESS = 0x100, 0x200
BITS = {LEFT: 0x01, RIGHT: 0x02, UP: 0x04, DOWN: 0x08, OK: 0x10, BACK: 0x20, INFO: 0x40}    # 原始状态里的位
DIALS = {NEXT: 0x04000000, PREVIOUS: 0x08000000}                                            # 拨盘只有“刚按下”，没有松开


@functools.lru_cache(maxsize=1)
def base_images() -> dict:
    out = ROOT / "build/base"
    base.ensure(out)
    return {n: (out / n).read_bytes() for n in ("03_program.bin", "07_postboot3.bin")}


@functools.lru_cache(maxsize=1)
def image_bytes() -> bytes:
    buf = bytearray(b"\xff" * (IMG_END - IMG))
    buf[:stock.END - stock.BASE] = stock.image()
    for name, data in base_images().items():
        at = stock.PARTS[name][0]
        buf[at - IMG:at - IMG + len(data)] = data
    return bytes(buf)


@functools.lru_cache(maxsize=1)
def loader() -> dict:
    with tempfile.TemporaryDirectory() as t:
        return base._compile("s5_loader", base.LOADER_AT, Path(t)).symbols


@functools.lru_cache(maxsize=1)
def gui_stub() -> toolchain.Linked:
    with tempfile.TemporaryDirectory() as t:
        obj = Path(t) / "gui.o"
        toolchain.run(toolchain.LLVM / "clang", *toolchain.CPU, "-Os", "-ffreestanding", "-c", ROOT / "tests/stock_gui.c", "-o", obj)
        return toolchain.link(obj.read_bytes(), SCRATCH)


def program() -> bytes:
    return (ROOT / "build/card" / layout.PROGRAM_FILE).read_bytes()


def info() -> dict:
    return json.loads((ROOT / "build/build.json").read_text(encoding="utf-8"))


def diag_fields() -> dict:
    """诊断清单里每一项的 (字节偏移, 个数)。"""
    import re
    at, out = 32, {}
    for name, count in re.findall(r"^DIAG\((\w+), (\d+),", (ROOT / "firmware/core/diag.def").read_text(encoding="utf-8"), re.M):
        out[name] = (at, int(count))
        at += 4 * int(count)
    return out


class PowerCut(Exception):
    """断电：正在运行的任务不存在了。"""


class Camera:
    def __init__(self, files=None, with_program=True, layers=1):
        self.card = {"A": dict(files or {}), "B": {}}
        if with_program:
            self.card["A"].setdefault(layout.PROGRAM_FILE, program())
        self.uc = u = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        u.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
        self.img, self.ram, self._keep = mmap.mmap(-1, IMG_END - IMG), mmap.mmap(-1, RAM_END - RAM), []
        self.touched = set()                    # 写过的内存，每块 64 KB；只记镜像以外的
        for at, mm in ((IMG, self.img), (RAM, self.ram)):
            c = (ctypes.c_char * len(mm)).from_buffer(mm)
            self._keep.append(c)
            for alias in (0, ALIAS):            # 同一块内存的两个地址
                u.mem_map_ptr(at | alias, len(mm), UC_PROT_ALL, ctypes.addressof(c))
        self.img[:] = image_bytes()
        for at, size in ((STACK, 0x40000), (STOP, 0x1000), (SCRATCH, 0x10000)):
            u.mem_map(at, size)
        stub = gui_stub()
        self.write(SCRATCH, stub.image)
        self.gui_end = stub.symbols["gui_end"]
        for a, e in ((IMG, base.LOADER_AT), (layout.LOADER_STATE + 0x4000, IMG_END)):
            for alias in (0, ALIAS):
                u.hook_add(UC_HOOK_CODE, self._stock, begin=a | alias, end=(e | alias) - 1)

        entry = loader()["ldr_egl_swap_overlay"]
        u.hook_add(UC_HOOK_CODE, self._swapping, begin=entry, end=entry)

        self.calls: list = []                   # 其他原厂函数：(地址, 四个参数)
        self.answers: dict = {}                 # 地址 -> 返回值或函数
        self.real: list = []                    # 真正执行的原厂代码区间
        self.reads: list = []                   # (文件, 偏移, 要求, 得到)
        self.writes: list = []
        self.open_files: dict = {}
        self._next = 0x100
        self.read_limit = None                  # 一次读取超过它就失败
        self.write_fails = False
        self.cut_after_write = None             # 写到第几个字节时断电
        self.on_step = None                     # 见 watch()
        self.finder_rate = 60                   # 原厂菜单里的“LVF帧率”，关机不变
        self.limit = 5_000_000                  # 一次调用最多运行多少微秒（真实时间），防止死循环；0 不限
        self._power_on(layers, 60_000)

    # ---- 内存 ----
    def write(self, at, data):
        self.uc.mem_write(at, bytes(data))
        if RAM <= at < RAM_END:
            self.touched.add(at >> 16)
    def read(self, at, n): return bytes(self.uc.mem_read(at, n))
    def w8(self, at, v): self.write(at, bytes([v & 255]))
    def w16(self, at, v): self.write(at, struct.pack("<H", v & 0xFFFF))
    def w32(self, at, v): self.write(at, struct.pack("<I", v & 0xFFFFFFFF))
    def r8(self, at): return self.read(at, 1)[0]
    def r16(self, at): return struct.unpack("<H", self.read(at, 2))[0]
    def r32(self, at): return struct.unpack("<I", self.read(at, 4))[0]

    # ---- 原厂系统开机 ----
    def _power_on(self, layers, now=3000):
        """原厂系统从头开始：时钟从 0 走起，自己的变量是初值。我们和加载器的内存不动。"""
        self.now = now
        self.w32(VAR["tick_ms"], self.now)
        for name in ("recording", "play_mode", "gui_paused"):
            self.w8(VAR[name], 0)
        self.w32(VAR["keys_held"], 0)
        self.w32(VAR["key_scans"], now // 10)   # 按键任务每 10 毫秒扫一遍
        self.write(VAR["osd_state"], bytes(0x48))
        self.w16(VAR["osd_screen"], 0x1001)
        self.w16(VAR["gui_screen"], 0x1001)
        self.w32(VAR["display"], 1)
        self.w32(VAR["gui_panel"], REAR)
        self.write(VAR["gui_swap_flags"], b"\0\0")
        self.w32(VAR["gui_sem_inner"], 0x31)
        self.w32(VAR["gui_sem_outer"], 0x32)
        self.surfaces = [0x5A5A0010 + 16 * i if i < layers else 0 for i in range(2)]
        for i, sf in enumerate(self.surfaces):
            obj = 0x0B500000 + 0x100 * i if sf else 0
            self.w32(VAR["gui_layers"] + 56 * i + 44, obj)
            if obj:
                self.w32(obj + 4, sf)
        self.size = {sf: (SURFACE_W, SURFACE_H) for sf in self.surfaces if sf}
        self.back = {sf: bytearray(SURFACE_W * SURFACE_H * 2) for sf in self.surfaces if sf}   # 自下而上的 RGB565
        self.shown = {sf: b"" for sf in self.back}
        self.target = None                      # 正在画的表面
        self._ours = []                         # 我们发起、还没上屏的层
        # 图形驱动
        self.images, self._handle = {}, 0x22000000
        self.bad_handles = 0                    # 用不存在的句柄调用了几次
        self.vg_error = 0
        self.vg_state = {0x1131: 1, 0x1130: 0, 0x1170: 1}
        self.clear_color = (0, 0, 0, 0)
        self.no_image = self.image_undrawn = False      # 创建失败；创建成功但贴不出来
        self.strip_room = None                  # 分条绘制能排队几条；None 不限
        self.strips = 0
        self.uploads = 0
        self.pool = None                        # 图形内存还剩多少字节；None 不限
        self.cached: list = []                  # 原厂缓存的图各占多少字节，可以请它放掉
        self.stored: dict = {}                  # 句柄 -> 占用字节数
        self.queued = 0                         # 排队的绘制占着的临时图
        self.upload_needs = 0                   # 上传一块图临时要用多少图形内存，不够就失败
        # 绘制任务
        self.mail = []                          # 等在信箱里的原厂消息
        self.redraws = 0                        # 我们请求重画的次数
        self.lose_redraws = False
        self.pending = False                    # 翻转一直不完成
        self.sem_taken: set = set()
        self.no_flip_wait = 1
        self.deadline = None
        self.frames = []                        # 每次交换：(表面, "ours" 或 "stock")
        self.level = 0                          # 按着的键

    def restart(self, layers=1, now=3000):
        """用电源开关关机再开。存储卡和我们的内存都还在。now：第一个回调到来的时刻。"""
        self.open_files.clear()
        self._power_on(layers, now)

    def tick(self, ms):
        self.now += ms
        self.w32(VAR["tick_ms"], self.now)

    # ---- 执行 ----
    def call(self, at, *args):
        u = self.uc
        for reg, v in zip(ARGS, (*args, 0, 0, 0, 0)):
            u.reg_write(reg, v & 0xFFFFFFFF)
        u.reg_write(UC_ARM_REG_SP, STACK + 0x3F000)
        u.reg_write(UC_ARM_REG_LR, STOP | 1)
        u.reg_write(UC_ARM_REG_CPSR, 0x33)      # 特权级，开中断，Thumb；断电会停在条件执行块中间，要清掉
        self.cut = False
        u.emu_start(at | 1, STOP, timeout=self.limit)
        if self.cut:
            raise PowerCut
        assert u.reg_read(UC_ARM_REG_PC) == STOP, f"没有返回，停在 {u.reg_read(UC_ARM_REG_PC):#x}"
        return u.reg_read(UC_ARM_REG_R0)

    def loader(self, name, *args):
        return self.call(loader()[name], *args)

    def call_site(self, site, *args, **regs):
        """执行原厂代码里 site 处的那条 BL，回到下一条指令时停下，返回 r0。regs 指定别的寄存器，例如 r6=…，其余都是随机数：
        钩子必须像原来的函数一样，不弄坏调用者的寄存器、栈和中断状态。"""
        u, rnd = self.uc, random.Random(f"{site} {args}")
        for reg in (*ARGS, *KEPT, UC_ARM_REG_R12, UC_ARM_REG_LR):
            u.reg_write(reg, rnd.getrandbits(32))
        for reg, v in (*zip(ARGS, args), *((getattr(arm_const, f"UC_ARM_REG_{name.upper()}"), v) for name, v in regs.items())):
            u.reg_write(reg, v & 0xFFFFFFFF)
        u.reg_write(UC_ARM_REG_SP, STACK + 0x3F000)
        u.reg_write(UC_ARM_REG_CPSR, 0x33)
        before = [u.reg_read(r) for r in (*KEPT, UC_ARM_REG_SP)]
        self.real.append((site, site + 4))
        self.cut = False
        u.emu_start(site | 1, site + 4, timeout=self.limit)
        self.real.pop()
        assert u.reg_read(UC_ARM_REG_PC) == site + 4, f"没有回到调用处，停在 {u.reg_read(UC_ARM_REG_PC):#x}"
        assert [u.reg_read(r) for r in (*KEPT, UC_ARM_REG_SP)] == before, "弄坏了调用者的寄存器或栈"
        assert not u.reg_read(UC_ARM_REG_CPSR) & 0x80, "中断没有恢复"
        return u.reg_read(UC_ARM_REG_R0)

    def power_cut(self):
        self.cut = True
        self.uc.emu_stop()

    def _stack(self, n):
        return struct.unpack(f"<{n}I", self.read(self.uc.reg_read(UC_ARM_REG_SP), 4 * n))

    def _stock(self, u, pc, size, _):
        at = pc & ~ALIAS & 0xFFFFFFFF
        for lo, hi in self.real:
            if lo <= at < hi and at not in self.answers:
                return
        if self.on_step:
            self._step(at)
        name = AT_FN.get(at)
        args = [u.reg_read(r) for r in ARGS]
        handler = self.answers.get(at)
        if handler is None and name:
            handler = getattr(self, "on_" + name, None)
        if handler is None:
            self.calls.append((at, *args))
            result = 0
        else:
            result = handler(args) if callable(handler) else handler
        if self.cut:
            return
        if result == "jump":                    # 处理函数已经改好了 PC
            return
        u.reg_write(UC_ARM_REG_R0, (result or 0) & 0xFFFFFFFF)
        u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

    # ---- 存储卡 ----
    def text(self, at):
        s = b""
        while (c := self.read(at + len(s), 1)) != b"\0":
            s += c
        return s.decode("latin1")

    def on_fs_parse(self, a):
        drive, _, _ = self.text(a[0]).partition(":")
        if drive not in self.card:
            return 0xA403
        self.w32(a[1], ord(drive))
        self.w32(a[2], a[0] + 3)
        return 0

    def on_fs_open(self, a):
        files, name, mode = self.card[chr(a[0])], self.text(a[2]), a[3] & 0xFFFF
        if mode == 1 and name not in files:
            return 0xA402
        if mode == 0x0402 and name in files:
            return 0xA406
        if mode != 1:
            if self.write_fails:
                return 0xA40C
            files[name] = b""
        self._next += 1
        self.open_files[self._next] = [files, name, 0]
        self.w32(a[1], self._next)
        return 0

    def on_fs_read(self, a):
        f = self.open_files[a[0]]
        _, stat = self._stack(2)
        if self.read_limit and a[3] > self.read_limit:
            f[2] += a[3]                        # 原厂先移动文件位置再读，出错也不退回来
            return 0xA401
        data = f[0][f[1]][f[2]:f[2] + a[3]]
        if not data:
            return 0xA407
        self.write(a[1], data)
        self.reads.append((f[1], f[2], a[3], len(data)))
        f[2] += len(data)
        self.w32(stat + 4, len(data))
        return 0

    def on_fs_write(self, a):
        f = self.open_files[a[0]]
        _, stat = self._stack(2)
        data = self.read(a[1], a[3])
        if self.cut_after_write is not None:
            room = self.cut_after_write - sum(len(d) for _, d in self.writes)
            if len(data) > room:
                f[0][f[1]] += data[:room]
                self.power_cut()
                return 0
        f[0][f[1]] += data
        self.writes.append((f[1], data))
        self.w32(stat + 4, len(data))
        return 0

    def on_fs_close(self, a):
        self.open_files.pop(a[0], None)
        return 0

    def count(self, what, *args, inside=(layout.BOOT_AT, layout.LOADER_STATE)) -> int:
        """执行 what 时，我们自己的代码用了多少条指令。很慢，只用于预算和断电扫描。"""
        n = [0]
        h = self.uc.hook_add(UC_HOOK_CODE, lambda *_: n.__setitem__(0, n[0] + 1), begin=inside[0], end=inside[1] - 1)
        self.uc.ctl_flush_tb()                  # 已经翻译过的代码块不会自动带上新钩子
        limit, self.limit = self.limit, 0       # 逐条统计很慢
        try:
            what(*args)
        finally:
            self.uc.hook_del(h)
            self.uc.ctl_flush_tb()
            self.limit = limit
        return n[0]

    def on_write(self, ranges, seen) -> list:
        """ranges 里的内存将要被改时，调用 seen(指令地址, 内存地址, 新值)。返回挂上的钩子。"""
        def wrote(u, _, at, size, value, __):
            seen(u.reg_read(UC_ARM_REG_PC), at & ~ALIAS, value & 0xFFFFFFFF)
            # Unicorn 在条件执行块里调用这种钩子之后，会把块的状态留给后面的指令，让它们被误跳过
            u.reg_write(UC_ARM_REG_CPSR, u.reg_read(UC_ARM_REG_CPSR) & ~0x0600FC00)
        return [self.uc.hook_add(UC_HOOK_MEM_WRITE, wrote, begin=a, end=b - 1) for a, b in ranges]

    # ---- 断电扫描 ----
    def writers(self, what) -> dict:
        """执行 what 时，我们的哪些指令改过内存：{指令地址: 改的是不是原厂的代码和数据表}。
        条带缓冲和栈不算：它们的内容不影响以后。"""
        i = info()
        strip = i["symbols"]["g_strip"], i["symbols"]["g_strip"] + i["sizes"]["g_strip"]
        found = {}

        def wrote(pc, at, _):
            found[pc] = found.get(pc, False) or IMG <= at < layout.LOADER_TABLE or layout.LOADER_STATE + 0x4000 <= at < IMG_END
            if RAM <= at < RAM_END:
                self.touched.add(at >> 16)
        hooks = self.on_write([(IMG, strip[0]), (strip[1], RAM_END), (IMG | ALIAS, RAM_END | ALIAS)], wrote)
        hooks.append(self.uc.hook_add(UC_HOOK_CODE, lambda *_: None, begin=layout.BOOT_AT, end=layout.LOADER_STATE - 1))   # 让 PC 保持准确
        self.uc.ctl_flush_tb()
        limit, self.limit = self.limit, 0
        what()
        for h in hooks:
            self.uc.hook_del(h)
        self.uc.ctl_flush_tb()
        self.limit = limit
        return found

    def watch(self, writers, on_step):
        """从现在起，每当将要执行 writers 里的指令，或将要进入原厂函数，先调用 on_step(地址)。"""
        self.on_step, self.limit = on_step, 0
        self.bare = {pc for pc, stock_memory in writers.items() if stock_memory}
        for pc in writers:
            self.uc.hook_add(UC_HOOK_CODE, lambda u, pc, size, _: self._step(pc), begin=pc, end=pc)
        self.uc.ctl_flush_tb()

    def _step(self, at):
        """关着中断时，关机不会停在这里。但中断只管一个核心，所以改原厂内存的指令不靠它：写到一半也要能恢复。"""
        if at in self.bare or not self.uc.reg_read(UC_ARM_REG_CPSR) & 0x80:
            self.on_step(at)

    def leave_to(self, other, touched):
        """此刻关机：把留得下来的东西（内存和存储卡）交给另一台相机。"""
        ctypes.memmove(self._keep_at(other, 0), self._keep_at(self, 0), len(self.img))
        for block in touched:
            at = (block << 16) - RAM
            ctypes.memmove(self._keep_at(other, 1) + at, self._keep_at(self, 1) + at, 1 << 16)
        other.card = {slot: dict(files) for slot, files in self.card.items()}
        other.now = self.now

    @staticmethod
    def _keep_at(c, which): return ctypes.addressof(c._keep[which])

    def commands(self, since=0) -> int:
        """这些读取会变成几条读卡命令：没对齐扇区的头、尾各算一条。"""
        n = 0
        for _, off, _, got in self.reads[since:]:
            head = min(-off % SECTOR, got)
            n += (head > 0) + (got - head >= SECTOR) + ((got - head) % SECTOR > 0)
        return n

    # ---- 图形驱动 ----
    def _fail(self, code=0x1002):
        self.vg_error = self.vg_error or code

    def on_egl_query(self, a):
        size = self.size.get(a[1])
        if not size:
            return 0
        self.w32(a[3], size[a[2] == 0x3056])
        return 1

    def on_vg_geti(self, a): return self.vg_state[a[0]]
    def on_vg_seti(self, a): self.vg_state[a[0]] = a[1]
    def on_vg_setfv(self, a):
        assert a[:2] == [0x1121, 4]
        self.clear_color = struct.unpack("<4f", self.read(a[2], 16))

    def on_vg_get_error(self, _):
        e, self.vg_error = self.vg_error, 0
        return e

    def _take(self, size) -> bool:
        if self.pool is None:
            return True
        if self.pool < size:
            return False
        self.pool -= size
        return True

    def _give(self, size):
        if self.pool is not None:
            self.pool += size

    def on_vg_finish(self, _):
        self.strips = 0
        self._give(self.queued)
        self.queued = 0

    def on_gui_free_images(self, a):
        """原厂的四类缓存，每类各放掉最多 a[0] 张。"""
        freed = [self.cached.pop() for _ in range(min(4 * a[0], len(self.cached)))]
        self._give(sum(freed))
        return len(freed)

    def on_vg_create_image(self, a):
        size = a[1] * a[2] * 2
        if self.no_image or not self._take(size):
            self._fail()
            return 0
        self._handle += 1
        self.images[self._handle] = (a[1], a[2], bytearray(size))
        self.stored[self._handle] = size
        return self._handle

    def _image(self, handle):
        """驱动按句柄查表（0x065E6538、0x064F20EC）：查不到只报错，什么也不做。"""
        if handle not in self.images:
            self.bad_handles += 1
            self._fail(0x1000)
        return self.images.get(handle)

    def on_vg_destroy_image(self, a):
        if self._image(a[0]):
            del self.images[a[0]]
            self._give(self.stored.pop(a[0]))

    def _blit(self, dst, dw, dh, dx, dy, src, sw, w, h):
        assert 0 <= dx and dx + w <= dw and 0 <= dy and dy + h <= dh, (dx, dy, w, h, dw, dh)
        for r in range(h):
            d, s = ((dy + r) * dw + dx) * 2, r * sw * 2
            dst[d:d + 2 * w] = src[s:s + 2 * w]

    def on_vg_image_sub_data(self, a):
        x, y, w, h = self._stack(4)
        if not self._image(a[0]):
            return
        iw, ih, px = self.images[a[0]]
        assert a[3] == 3 and a[2] == 2 * w
        if self.pool is not None and self.pool < self.upload_needs:
            self._fail()
            return
        self.uploads += 1
        self._blit(px, iw, ih, x, y, self.read(a[1], a[2] * h), w, w, h)

    def on_vg_set_pixels(self, a):
        _, _, w, h = struct.unpack("<4I", self.read(self.uc.reg_read(UC_ARM_REG_SP) - 4, 16))
        if not self._image(a[2]):
            return
        if self.image_undrawn:
            self._fail()
            return
        iw, ih, px = self.images[a[2]]
        if self.stored[a[2]] == len(px):        # 第一次贴出去：还要一份同样大的存储
            if not self._take(len(px)):
                self._fail()
                return
            self.stored[a[2]] *= 2
        self._blit(self.back[self.target], *self.size[self.target], a[0], a[1], px, iw, iw, ih)

    def on_vg_write_pixels(self, a):
        y, w, h = self._stack(3)
        if self.strip_room is not None and self.strips >= self.strip_room:
            self._fail()
            return
        size = 4 * w * h                        # 每次调用建一张临时图，同样是两份存储
        if not self._take(size):
            self._fail()
            return
        self.queued += size
        self.strips += 1
        self._blit(self.back[self.target], *self.size[self.target], a[3], y, self.read(a[0], a[1] * h), w, w, h)

    def on_vg_clear(self, a):
        r, g, b, alpha = (round(c * 255) for c in self.clear_color)
        assert alpha == 255
        px = struct.pack("<H", r >> 3 << 11 | g >> 2 << 5 | b >> 3)
        x, y, w, h = a
        self._blit(self.back[self.target], *self.size[self.target], x, y, px * (w * h), w, w, h)

    # ---- 原厂绘制任务 ----
    def swap(self, surface, who="stock"):
        """eglSwapBuffers：先经过底座的钩子，再显示。"""
        self.loader("ldr_egl_swap_overlay", 1, surface)
        self.shown[surface] = bytes(self.back[surface])
        self.frames.append((surface, who))

    def panel(self) -> int:
        """照现在的情形，原厂该用哪种方式显示。"""
        if self.r32(VAR["display"]) != 2:
            return REAR
        return FINDER_120 if self.finder_rate == 120 and not self.r8(VAR["recording"]) else FINDER

    def switch(self, display=None, rate=None, recording=None):
        """换到另一块屏幕（1 后屏，2 取景器）、换“LVF帧率”、开始或停止录像。屏幕或显示的方式真的变了，原厂才自己请求一次重画。"""
        before = self.r32(VAR["display"]), self.panel()
        if display is not None:
            self.w32(VAR["display"], display)
        if recording is not None:
            self.w8(VAR["recording"], recording)
        self.finder_rate = rate or self.finder_rate
        if (self.r32(VAR["display"]), self.panel()) != before:
            self.mail.append("redraw")

    def stock_frame(self, surfaces=None):
        """原厂重画一帧：先换好显示的方式，画满自己的画面，再交换。"""
        self.w32(VAR["gui_panel"], self.panel())
        for sf in surfaces or [s for s in self.surfaces if s]:
            w, h = self.size[sf]
            self.back[sf][:] = b"\x55\xAA" * (w * h)
            self.swap(sf)

    def on_gui_redraw(self, _):
        self.redraws += 1
        if not self.lose_redraws and "redraw" not in self.mail:
            self.mail.append("redraw")

    def on_gui_pending(self, _): return int(self.pending)
    def on_gui_begin(self, _): self.write(VAR["gui_swap_flags"], b"\0\0")
    def on_gui_unlock(self, _): self.sem_taken -= {0x131, 0x132}
    def on_gui_no_flip_wait(self, _): return self.no_flip_wait
    def on_gui_flip_wait(self, _): self.tick(16)

    def on_gui_twai_sem(self, a):
        if a[0] in self.sem_taken or a[0] | 0x100 in self.sem_taken:
            return -50
        self.sem_taken.add(a[0] | 0x100)        # 我们自己拿着
        return 0

    def on_gui_sig_sem(self, a):
        self.sem_taken.discard(a[0] | 0x100)
        return 0

    def on_gui_end(self, _):
        """转到 ARM 写的替身：它为有标记的层调用底座钩子。"""
        table = SCRATCH + 0x8000
        self.write(table, struct.pack("<6I", loader()["ldr_egl_swap_overlay"] | 1, 1, *self.surfaces, 0, VAR["gui_swap_flags"]))
        flags = self.read(VAR["gui_swap_flags"], 2)
        order = [sf for sf, f in zip(self.surfaces, flags) if f == 1 and sf]
        for sf in order:                        # 交换后内容不保留：没画满就会露出这种颜色
            self.back[sf][:] = b"\x1F\xF8" * (len(self.back[sf]) // 2)
        self._ours = order
        self.uc.reg_write(UC_ARM_REG_R0, table)
        self.uc.reg_write(UC_ARM_REG_PC, self.gui_end | 1)
        return "jump"

    def _swapping(self, u, pc, size, _):
        """底座的交换钩子被调用：接下来的绘制都落在这个表面上。"""
        self.target = u.reg_read(UC_ARM_REG_R1)

    def _finish_ours(self):
        """我们发起的帧：交换完成，内容上屏。"""
        for sf in self._ours:
            self.shown[sf] = bytes(self.back[sf])
            self.frames.append((sf, "ours"))
        self._ours = []

    def on_gui_recv(self, a):
        self._finish_ours()
        timeout = a[2] - (1 << 32) if a[2] & 0x80000000 else a[2]
        if self.mail:
            self.got = self.mail.pop(0)
            return 0
        if timeout == -1:                       # 去睡了：这次运行到此为止
            self.got = None
            return 0
        if timeout:
            self.tick((timeout // 10 + 1) * 10)
        if self.now >= self.deadline:
            self.got = "deadline"
            return 0
        return -2

    def hooked(self) -> bool:
        return self.r32(sym.GUI_RECV_SITE) != thumb.encode_branch(sym.GUI_RECV_SITE, FN["gui_recv"], True)

    def run(self, ms=300):
        """让绘制任务运行一段虚拟时间。"""
        end = self.now + ms
        while self.now < end:
            if self.hooked():
                self.deadline = end
                target, _ = thumb.decode_branch(sym.GUI_RECV_SITE, self.r32(sym.GUI_RECV_SITE))
                self.call(target, 0x101, SCRATCH + 0x9000, 0xFFFFFFFF)
                got = self.got
            elif self.mail:
                got = self.mail.pop(0)
            else:
                self.tick(end - self.now)
                break
            if got == "redraw":
                self.stock_frame()
            elif got is None and not self.mail:         # 任务在原厂代码里睡着了
                self.tick(max(0, end - self.now))
                break
            elif got == "deadline":
                break

    # ---- 原厂界面任务 ----
    def raw(self, down=0, up=0, words=()):
        self.level = (self.level | down) & ~up
        self.w32(VAR["keys_held"], self.level)  # 按键任务先记下按着哪些键，再把这一包交给界面
        s = [self.level, down, 0, up] + [0] * 18
        for i, v in words:
            s[i] = v
        self.write(SCRATCH + 0xA000, struct.pack("<22I", *s))
        self.loader("ldr_raw_input_hook", 0, SCRATCH + 0xA000)

    def event(self, key, action=0):
        """按键事件。返回 1 表示被菜单拿走。"""
        return self.loader("ldr_ui_event_handler", 0x0F000002, action << 16 | key, 0)

    def key(self, key, hold_ms=60, settle=True):
        """按下并松开一个键，绘制任务照常运行。"""
        if key in DIALS:
            self.raw(words=((1, DIALS[key]),))
        else:
            self.raw(down=BITS[key])
        taken = self.event(key)
        self.run(hold_ms)
        if key not in DIALS:
            self.raw(up=BITS[key])
            if key != OK:                       # SET 没有松开事件
                self.event(key, 2)
        if settle:
            self.run(60)
        return taken

    def shutter(self, bits=HALF_PRESS):
        self.raw(down=bits)
        taken = self.event(0 if bits == HALF_PRESS else 1)
        self.stock_screen(0x1001)               # 原厂菜单也会让开
        self.run(40)
        return taken

    def shutter_up(self):
        self.raw(up=0x300)
        self.run(40)

    def touch(self, x, y, state):
        """一个触摸数据包。返回 1 表示被菜单拿走，0 表示交给了原厂。"""
        self.write(SCRATCH + 0xB000, struct.pack("<8H", x, y, 0, 0, state, 0, 0, 0))
        n = len(self.calls)
        self.loader("ldr_rear_touch_hook", SCRATCH + 0xB000)
        return int(not any(at == 0x0686697C for at, *_ in self.calls[n:]))

    def tap(self, x, y):
        """x、y 是菜单画面上的像素。"""
        x, y = x * 640 // 960, y * 480 // 640
        self.touch(x, y, 1)
        self.run(40)
        self.touch(x, y, 2)
        self.run(60)

    def load(self):
        """装上电池后的第一次按键：加载器从存储卡载入程序。"""
        self.w32(0x070FC044, 0)
        self.raw(down=0x40)
        self.raw(up=0x40)
        return self

    def open_menu(self):
        """原厂菜单：设置 → 控制中心。关闭之后回到的是原厂菜单，不是取景画面。"""
        self.stock_screen(0x2001)
        assert self.loader("ldr_setup_menu_handler") == 1
        self.run(100)
        return self

    def stock_screen(self, screen):
        self.w16(VAR["osd_screen"], screen)
        self.w16(VAR["gui_screen"], screen)

    def live_view(self):
        """离开原厂菜单，回到取景画面；最后一次松开按键。"""
        self.stock_screen(0x1001)
        self.raw(up=0x3F)
        return self

    # ---- 观察 ----
    def loaded(self) -> bool:
        return bool(self.r8(layout.LOADER_TABLE + 8))

    def diag(self, name):
        at, n = diag_fields()[name]
        v = struct.unpack(f"<{n}I", self.read(layout.DIAG_AT + at, 4 * n))
        return v[0] if n == 1 else v

    def ui(self) -> dict:
        rev, view, page, cursor, top, notice = struct.unpack("<I5B", self.read(layout.UI_AT, 9))
        return dict(rev=rev, view=view, page=page, cursor=cursor, top=top, notice=notice)

    def screen(self, w=960, h=640, layer=0) -> bytes:
        """后屏上看得见的部分，自上而下的 RGB565。"""
        sf = self.surfaces[layer]
        sw, sh = self.size[sf]
        px = self.shown[sf]
        return b"".join(px[(sh - 1 - y) * sw * 2:(sh - 1 - y) * sw * 2 + 2 * w] for y in range(h))

    def finder(self) -> bytes:
        """取景器里看到的 1024×768。每秒 120 帧时只有表面的上半，每一行重复一次。"""
        if self.r32(VAR["gui_panel"]) != FINDER_120:
            return self.screen(SURFACE_W, SURFACE_H)
        px, row = self.screen(SURFACE_W, SURFACE_H // 2), 2 * SURFACE_W
        return b"".join(px[i:i + row] * 2 for i in range(0, len(px), row))
