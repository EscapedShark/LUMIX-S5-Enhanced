"""通过 USB 服务模式读取相机内存，并解读我们的诊断区。

只读：整个文件只会构造 0x5C（读 1 KiB）这一种请求，没有任何写内存的代码。

进入服务模式：相机关机，驱动拨盘转到单拍，按住 ▶（回放）和 AF-ON 再开机，然后接 USB 线。此时相机是 04DA:2370。
平常的存储模式是 04DA:2372，读不到内存。需要系统里有 libusb（Homebrew 的 libusb 即可）。
"""
from __future__ import annotations

import ctypes
import ctypes.util
import re
import struct
import time
from pathlib import Path

import catalog

from . import layout

ROOT = Path(__file__).resolve().parent.parent
VENDOR, PRODUCT, EP_OUT, EP_IN = 0x04DA, 0x2370, 0x01, 0x82
BLOCK, FRAME, TIMEOUT_MS = 1024, 1030, 1500
MAGIC = 0x44355335                              # 诊断区的开头


class CameraError(RuntimeError):
    pass


def request(at: int) -> bytes:
    """读 [at, at + 1024) 的请求。"""
    if at % BLOCK or not 0 <= at <= 0xFFFFFFFF - BLOCK:
        raise ValueError(f"地址 {at:#x} 要按 1024 对齐")
    f = bytearray(FRAME)
    f[:12] = struct.pack("<4BII", 0x01, 0x00, 0xFF, 0x5C, at, at + BLOCK)
    f[1028] = sum(f[1:1028]) & 0xFF
    return bytes(f)


def answer(at: int, f: bytes) -> bytes:
    if len(f) != FRAME or f[:4] != b"\x01\x00\xff\x05" or f[1028] != sum(f[1:1028]) & 0xFF or f[1029]:
        raise CameraError(f"读取 {at:#x} 的应答不正确（{len(f)} 字节）")
    return f[4:4 + BLOCK]


class Link:
    """到相机的连接。with Link() as camera: camera.read(地址, 字节数)"""

    def __enter__(self):
        for name in ("/opt/homebrew/lib/libusb-1.0.dylib", "/usr/local/lib/libusb-1.0.dylib", ctypes.util.find_library("usb-1.0")):
            try:
                self.usb = ctypes.CDLL(name) if name else None
            except OSError:
                self.usb = None
            if self.usb:
                break
        else:
            raise CameraError("找不到 libusb。运行 brew install libusb 装上，再运行一次同样的命令")
        u, void, integer = self.usb, ctypes.c_void_p, ctypes.c_int
        u.libusb_open_device_with_vid_pid.argtypes, u.libusb_open_device_with_vid_pid.restype = [void, ctypes.c_uint16, ctypes.c_uint16], void
        u.libusb_claim_interface.argtypes = u.libusb_release_interface.argtypes = [void, integer]
        u.libusb_close.argtypes, u.libusb_close.restype = [void], None
        u.libusb_error_name.restype = ctypes.c_char_p
        u.libusb_control_transfer.argtypes = [void, ctypes.c_uint8, ctypes.c_uint8, ctypes.c_uint16, ctypes.c_uint16, void, ctypes.c_uint16, ctypes.c_uint]
        u.libusb_bulk_transfer.argtypes = [void, ctypes.c_ubyte, void, integer, ctypes.POINTER(integer), ctypes.c_uint]
        self._check(u.libusb_init(None), "初始化 libusb")
        self.device = u.libusb_open_device_with_vid_pid(None, VENDOR, PRODUCT)
        if not self.device:
            raise CameraError("没有找到处于服务模式的相机：关机，驱动拨盘转到单拍，按住 ▶ 和 AF-ON 开机，再接 USB 线")
        self._check(u.libusb_claim_interface(self.device, 0), "占用接口")
        return self

    def __exit__(self, *_):
        self.usb.libusb_release_interface(self.device, 0)
        self.usb.libusb_close(self.device)

    def _check(self, code, what):
        if code < 0:
            raise CameraError(f"{what}失败（{self.usb.libusb_error_name(code).decode()}）。关掉别的连着相机的软件，拔下 USB 线，相机关机，重新进入服务模式，接上线再试")
        return code

    def _control(self, index):
        self._check(self.usb.libusb_control_transfer(self.device, 0x40, 0, 0, index, None, 0, TIMEOUT_MS), "控制传输")

    def _bulk(self, endpoint, data, size) -> bytes:
        buf, done = ctypes.create_string_buffer(data or b"", size), ctypes.c_int(0)
        self._check(self.usb.libusb_bulk_transfer(self.device, endpoint, buf, size, ctypes.byref(done), TIMEOUT_MS), "数据传输")
        return buf.raw[:done.value]

    def _block(self, at) -> bytes:
        self._control(0)
        if len(self._bulk(EP_OUT, request(at), FRAME)) != FRAME:
            raise CameraError("请求没有发完")
        time.sleep(0.02)
        self._control(1)
        if self._bulk(EP_IN, None, 1) != b"\x01":
            raise CameraError("相机没有接受请求")
        self._control(1)
        return answer(at, self._bulk(EP_IN, None, FRAME))

    def read(self, at: int, size: int) -> bytes:
        first = at - at % BLOCK
        data = b"".join(self._block(a) for a in range(first, at + size, BLOCK))
        return data[at - first:at - first + size]


class Memory:
    """读过的内存都留一份：同一处不读第二遍；也能存成文件，以后不接相机再解。"""
    MAGIC = b"S5MEMORY"

    def __init__(self, link=None):
        self.link, self.blocks = link, {}

    def read(self, at: int, size: int) -> bytes:
        first = at - at % BLOCK
        for a in range(first, at + size, BLOCK):
            if a not in self.blocks:
                if not self.link:
                    raise CameraError(f"存下来的内存里没有 {a:#x} 这一处")
                self.blocks[a] = self.link.read(a, BLOCK)
        return b"".join(self.blocks[a] for a in range(first, at + size, BLOCK))[at - first:at - first + size]

    def save(self, path: Path) -> None:
        path.write_bytes(self.MAGIC + b"".join(struct.pack("<I", a) + data for a, data in sorted(self.blocks.items())))

    @classmethod
    def load(cls, path: Path) -> "Memory":
        data, one = path.read_bytes(), 4 + BLOCK
        if data[:8] != cls.MAGIC or (len(data) - 8) % one:
            raise CameraError(f"{path.name} 不是存下来的内存，或者不完整")
        m = cls()
        m.blocks = {struct.unpack_from("<I", data, k)[0]: data[k + 4:k + one] for k in range(8, len(data), one)}
        return m


# ---- 解读 --------------------------------------------------------------------

def diag_fields() -> list[tuple[str, int, int, str]]:
    """诊断清单里每一项的 (名称, 字节偏移, 个数, 说明)。"""
    at, out = 32, []
    for name, count, note in re.findall(r'^DIAG\((\w+), (\d+), "(.*)"\)$', (ROOT / "firmware/core/diag.def").read_text(encoding="utf-8"), re.M):
        out.append((name, at, int(count), note))
        at += 4 * int(count)
    return out


ERRORS = {0: "无", 1: "没有找到或打不开程序文件", 2: "文件头不正确", 3: "启动段校验不符", 4: "启动段没有读完",
          5: "连续两次没有启动成功，进入安全模式", 0x81: "主程序没有读完", 0x82: "主程序校验不符"}


IMAGING, VIEW_NOW, CROP, SOURCE = 0x090C9408, 0x08AABA3C, 0x08AB1694, 0x08C4F3D8     # 成像设置；正在用的取景；裁切；送去处理的尺寸
MODE_TABLES, DRIVE_MODES, FRAME_RATES = 0x06FB0778, 0x06FB0820, 0x06FB0A12
SIZES = {4: "1080p", 5: "4K", 6: "C4K", 8: "4K 变形宽银幕", 10: "5.9K", 11: "5.4K"}
RATES = ("23.98", "24", "25", "29.97", "47.95", "48", "50", "59.94", "100", "119.88")
AREAS = ("全画幅", "逐像素", "APS-C", "APS-C")                                 # 原厂菜单里的次序是 0、2、1；3 原厂当 2 用


def view(read) -> str:
    """现在的取景：成像设置里写的，和传感器实际在用的读法。录像模式表见 firmware/features/video.c。"""
    unpack = lambda form, at: struct.unpack("<" + form, read(at, struct.calcsize("<" + form)))
    at, = unpack("I", VIEW_NOW)
    if not at:
        return "取景：还没有"
    ident, = unpack("I", at)
    (area,), (rate,), (size,), (aspect,) = (unpack(form, IMAGING + k) for form, k in (("B", 0xB3), ("B", 0x187), ("B", 0x18A), ("H", 0x188)))
    name = "6K 3:2" if (size, aspect) == (10, 0x200) else SIZES.get(size, f"尺寸 {size}")              # 和 5.9K 是同一个编号，靠画面比例区分
    text = f"取景：录像设为 {name} {RATES[rate] if rate < len(RATES) else f'帧率 {rate} '}p、{AREAS[area] if area < 4 else f'区域 {area}'}；模式号 {ident:#x}"
    if ident >> 28 in (1, 2, 4) and not ident >> 27 & 1 and ident >> 16 & 15 < 2:
        table, count = unpack("II", MODE_TABLES + 8 * (ident >> 16 & 15))
        if ident & 255 < count:
            number, _, key, own, _ = unpack("5I", (table & 0x7FFFFFFF) + 20 * (ident & 255))
            (drive,), (fps,) = unpack("I", DRIVE_MODES + 4 * key), unpack("H", FRAME_RATES + 2 * key)
            text += f"，表里第 {ident & 255} 行（编号 {number:#04x}），传感器驱动模式 {drive}，每秒 {own if fps == 0xFFFF else fps / 100:g} 帧"          # 0xFFFF：同一种读法有几种帧率，看行里写的
    crop, source = unpack("II", CROP), unpack("II", SOURCE)
    return text + f"；裁切 {crop[0]}×{crop[1]}，送去处理 {source[0]}×{source[1]}"


def readable(read) -> bool:
    """相机上跑着的是本项目的程序，诊断区也和这份源码一样大，解得开。"""
    fields, (loaded, _, error) = diag_fields(), read(layout.LOADER_TABLE + 8, 3)
    head, bytes_ = struct.unpack("<II", read(layout.DIAG_AT, 8))
    return bool(loaded) and error < 0x81 and head == MAGIC and bytes_ == fields[-1][1] + 4 * fields[-1][2]       # 0x81 起是主程序没有读好


def other_version(read) -> str | None:
    """相机上的程序和电脑上的源码不是同一版：说清楚是哪两版。拿现在的源码去算，不看上次编出来的是什么：源码更新过、还没有重新编的时候，格式也可能已经变了。"""
    from .build import build_id
    there, here = read(layout.DIAG_AT + 8, 24).split(b"\0")[0].decode("ascii", "replace"), build_id()
    return None if there == here else f"相机上的程序是 {there}，电脑上的源码编出来是 {here}"


def report(read) -> str:
    """read(地址, 字节数) 可以是真相机，也可以是测试里的相机模型。"""
    table = read(layout.LOADER_TABLE, 0x44)     # 见 base/loader/s5_mod_abi.h；最后一个字是锁，载入到一半停下，取电池以前就一直锁着，不会再来
    magic, abi, loaded, probed, error, drive = struct.unpack_from("<II4B", table)
    if abi == 0xFFFFFFFF:                       # 原厂固件里这一段是空的
        return ("没有底座：相机还是原厂固件，不会载入 S5_MOD.BIN。还没有装过的，照 docs/first-install.md 从头做；"
                "刚做过版本更新的，是更新没有成功，从第 2 步重来。")
    if not loaded and any(table[0x40:]):        # 来不及记下错误；记着的错误，是更早一次的
        return "程序没有载入：载入到一半停下了，多半是那时关了机。拔下 USB 线，关机，取出电池约 10 秒再装上，开机按一个键，等一两秒再关"
    if not loaded and not error:                # 还没有轮到加载器
        return "程序没有载入：取过电池，或者关机放了半天以上，之后还没有插着卡按过键。第一次按键时才载入"
    where = f"（卡槽 {2 if drive else 1}）" if loaded else ""         # 启动段都没有载入的话，两张卡都试过，加载器不记是哪一张
    loaded = loaded and error < 0x81            # 加载器只管启动段；主程序没读好时它也记着“已载入”
    lines = [f"底座：接口版本 {abi}，程序{'已载入' if loaded else '没有载入'}{where}，错误：{ERRORS.get(error, hex(error))}"]
    fields = diag_fields()
    size = fields[-1][1] + 4 * fields[-1][2]
    data = read(layout.DIAG_AT, size)
    head, bytes_, build = struct.unpack_from("<II24s", data)
    if not loaded:
        return lines[0]
    if head != MAGIC:
        return "\n".join(lines + ["诊断区里没有内容：相机上运行的不是本项目的程序"])
    build = build.split(b"\0")[0].decode()
    other = other_version(read)
    lines.append(f"程序：{build}，" + (f"{other}：不是同一版，下面的解读可能对不上" if other else "和电脑上的源码是同一版"))
    if other:                                   # 升级以后来看的，多半是这两样，用不着换源码
        lines.append(f"刚换过程序的话，先看两样：取过电池没有（先拔下 USB 线，取出约 10 秒再装上），卡槽 {2 if drive else 1} 那张卡换了没有")
    if bytes_ != size:
        return "\n".join(lines + [f"诊断区大小不同（相机 {bytes_}，本地 {size}），解不开。真要看这一版，再切换到对应的源码版本来读"])

    try:
        lines.append(view(read))
    except CameraError as e:                                                    # 存下来的内存里可能没有
        lines.append(f"取景：{e}")
    count = len(catalog.SETTINGS)
    keep = read(layout.KEEP_AT, 15 + 2 * count)                                 # firmware/core/settings.h 的 Keep，最后一个是 plain
    _, _, unsaved, failed, later = struct.unpack_from("<I4B", keep)
    failed = {1: "程序所在的卡写不进", 2: "程序所在的卡上的 S5X.TXT 在电脑上改过，等用户选留哪一份", 4: "另一张卡上也有程序，设置却没有写进"}.get(failed)
    spare, plain = {1: "另一张卡上留了一份", 2: "另一张卡也没有写成"}.get(keep[8 + count]), keep[-1]
    if plain:
        lines += ["", "这次开机按住了 DISP：下面的设置一项都没有打开，关机再开就照旧"]
    state = [t for on, t in ((unsaved, "有改动还没写卡"), (failed, failed), (unsaved and failed and spare, spare), (later and not plain, "等录像停止后生效")) if on]
    lines += ["", "设置" + (f"（{'，'.join(state)}）" if state else "")]
    for i, s in enumerate(catalog.SETTINGS):
        v = keep[8 + i]
        lines.append(f"  {s.label}：{s.values[v] if v < len(s.values) else f'取值 {v} 超出范围'}")

    from . import focuslog
    value = {name: struct.unpack_from(f"<{n}I", data, at) for name, at, n, _ in fields}

    def names(bits):
        on = bits[0] | bits[1] << 32
        if on and other:                        # 哪一位是哪一组，每一版不一样
            return f"{bin(on).count('1')} 组，不是同一版，认不出是哪几组"
        return "、".join(g.name for i, g in enumerate(catalog.GROUPS) if on >> i & 1) or "无"
    lines += ["", "诊断"]
    for name, _, n, note in fields:
        v = value[name]
        if note.startswith("对焦记录："):            # 逐帧的，后面按段说
            continue
        if name.startswith("groups_"):
            text = names(v)
        elif name == "latency":
            seen = sorted(v[:min(n, value["latency_at"][0])])
            text = f"中位 {seen[len(seen) // 2]}，最长 {seen[-1]}（{len(seen)} 次）" if seen else "还没有"
        elif name == "lut_seen":
            text = "；".join("还没有" if not w else f"格调 {w >> 8 & 255:#x}，滤镜 {'无' if w >> 16 & 255 == 0x16 else hex(w >> 16 & 255)}，原厂用的表 {w >> 24}" for w in v)
        elif name == "burst_log":
            shots, rows, last = value["burst_shots"][0], [], (None, 0)
            for k in range(max(0, shots - 16), shots):
                at, w = v[2 * (k % 16):2 * (k % 16) + 2]
                boot = w >> 24                                          # 关机再开，时钟从 0 走起：两张之间就没有间隔可算
                gap = f"，间隔 {at - last[1]} 毫秒" if boot == last[0] and at >= last[1] else ""
                rows.append(f"\n    方式 {(w >> 20 & 15) << 8:#x}，{'?LMH'[w >> 18 & 3]} 档，{'电子' if w >> 17 & 1 else '机械'}快门，等 {w >> 8 & 255} → {w & 255} 帧"
                            + ("，重新对焦" if w >> 16 & 1 else "") + gap)
                last = boot, at
            text = "".join(rows) or "无"
        elif name == "focus_lens":
            text = f"{v[0] / 10:g} 毫米，{v[1]:,} 到 {v[2]:,}，{v[3]}，{'没有报' if v[4] == 0xFFFF else v[4]}" if v[0] else "还没有"
        elif name == "cores":
            text = "；".join(f"{task} " + ("、".join(str(k) for k in range(4) if seen >> k & 1) or "还没有") for task, seen in zip(("界面", "绘制", "拍摄"), v))
        elif name in ("vg_error", "refused_at", "refused_word"):
            text = " ".join(f"{x:#x}" for x in v)
        else:
            text = " ".join(f"{x:,}" for x in v)
        lines.append(f"  {note}：{text}")
    log, on = focuslog.read(read), keep[8 + [s.key for s in catalog.SETTINGS].index("focus.log")]
    if on or log.made:                                                          # 平时不开它，没有用过的人不用知道
        lines += ["", *focuslog.summary(log)]
    return "\n".join(lines)
