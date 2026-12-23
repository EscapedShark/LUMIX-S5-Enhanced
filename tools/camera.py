"""通过 USB 服务模式读取相机内存，并解读我们的诊断区。

只读：整个文件只会构造 0x5C（读 1 KiB）这一种请求，没有任何写内存的代码。

进入服务模式：相机关机，驱动拨盘转到单拍，按住 ▶（回放）和 AF-ON 再开机，然后接 USB 线。此时相机是 04DA:2370。
平常的存储模式是 04DA:2372，读不到内存。需要系统里有 libusb（Homebrew 的 libusb 即可）。
"""
from __future__ import annotations

import ctypes
import ctypes.util
import json
import re
import struct
import time
from pathlib import Path

import catalog

from . import layout

ROOT = Path(__file__).resolve().parent.parent
VENDOR, PRODUCT, EP_OUT, EP_IN = 0x04DA, 0x2370, 0x01, 0x82
BLOCK, FRAME, TIMEOUT_MS = 1024, 1030, 1500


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
            raise CameraError("找不到 libusb-1.0")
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
            raise CameraError(f"{what}失败：{self.usb.libusb_error_name(code).decode()}")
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
SIZES = {4: "1080p", 5: "4K", 6: "C4K", 8: "4K 变形宽银幕", 10: "5.9K", 11: "6K"}
RATES = ("23.98", "24", "25", "29.97", "47.95", "48", "50", "59.94", "100", "119.88")
AREAS = ("全画幅", "APS-C", "逐像素", "逐像素")


def view(read) -> str:
    """现在的取景：成像设置里写的，和传感器实际在用的读法。录像模式表见 firmware/features/video.c。"""
    unpack = lambda form, at: struct.unpack("<" + form, read(at, struct.calcsize("<" + form)))
    at, = unpack("I", VIEW_NOW)
    if not at:
        return "取景：还没有"
    ident, = unpack("I", at)
    (area,), (rate,), (size,) = (unpack("B", IMAGING + k) for k in (0xB3, 0x187, 0x18A))
    text = f"取景：录像设为 {SIZES.get(size, f'尺寸 {size}')} {RATES[rate] if rate < len(RATES) else f'帧率 {rate} '}p、{AREAS[area] if area < 4 else f'区域 {area}'}；模式号 {ident:#x}"
    if ident >> 28 in (1, 2, 4) and not ident >> 27 & 1 and ident >> 16 & 15 < 2:
        table, count = unpack("II", MODE_TABLES + 8 * (ident >> 16 & 15))
        if ident & 255 < count:
            number, _, key, _, _ = unpack("5I", (table & 0x7FFFFFFF) + 20 * (ident & 255))
            (drive,), (fps,) = unpack("I", DRIVE_MODES + 4 * key), unpack("H", FRAME_RATES + 2 * key)
            text += f"，表里第 {ident & 255} 行（编号 {number:#04x}），传感器驱动模式 {drive}，每秒 {fps / 100:g} 帧"
    crop, source = unpack("II", CROP), unpack("II", SOURCE)
    return text + f"；裁切 {crop[0]}×{crop[1]}，送去处理 {source[0]}×{source[1]}"


FOCUS_COLUMNS = ("间隔毫秒", "人脸框", "对焦状态", "认识", "在跟", "镜头位置", "我们加的", "清晰度一", "清晰度二", "估距差几格", "估距说该在", "信估距", "第几区")


def focus_frames(read) -> list[tuple]:
    """录像时逐帧记下的对焦，从早到晚，每帧一行，各列见 FOCUS_COLUMNS。只有打开“人脸追焦”时才有。

    “估距”是相机自己估的，只有微动时才有：正数是该往远处走，负数往近处，没有答案时空着。人站着不动、画面清楚时，它该在 0 附近；
    “信估距”是我们核对以后信不信它；“第几区”是它看的那一块画面，人没动它却老在换，估距就会跟着跳。"""
    at = {name: (offset, n) for name, offset, n, _ in diag_fields()}
    (log, size), (counter, _) = at["focus_log"], at["focus_frames"]
    count, = struct.unpack("<I", read(layout.DIAG_AT + counter, 4))
    words, rows, out = struct.unpack(f"<{size}I", read(layout.DIAG_AT + log, 4 * size)), size // 4, []
    for k in range(max(0, count - rows), count):
        a, b, c, d = words[4 * (k % rows):4 * (k % rows) + 4]
        out.append((a >> 16 & 255, a & 511, a >> 9 & 7, a >> 12 & 1, a >> 13 & 1, b & 0xFFFF, (b >> 16 ^ 0x8000) - 0x8000, c & 0xFFFF, c >> 16,
                    *((round((d >> 16) / 1024 - 8, 2), d & 0xFFFF) if d else ("", "")), a >> 14 & 1, a >> 24))
    return out


def report(read) -> str:
    """read(地址, 字节数) 可以是真相机，也可以是测试里的相机模型。"""
    magic, abi, loaded, probed, error, drive = struct.unpack("<II4B", read(layout.LOADER_TABLE, 12))
    lines = [f"底座：接口版本 {abi}，程序{'已载入' if loaded else '没有载入'}（{'B' if drive else 'A'} 槽），错误：{ERRORS.get(error, hex(error))}"]
    fields = diag_fields()
    size = fields[-1][1] + 4 * fields[-1][2]
    data = read(layout.DIAG_AT, size)
    head, bytes_, build = struct.unpack_from("<II24s", data)
    if not loaded or head != 0x44355335:
        return "\n".join(lines + ["诊断区里没有内容：相机上运行的不是本项目的程序"])
    build = build.split(b"\0")[0].decode()
    try:
        local = json.loads((ROOT / "build/build.json").read_text(encoding="utf-8"))["build"]
    except OSError:
        local = "（还没有构建）"
    lines.append(f"程序：{build}" + ("，与本地构建一致" if build == local else f"，本地构建是 {local}，下面的解读可能对不上"))
    if bytes_ != size:
        return "\n".join(lines + [f"诊断区大小不同（相机 {bytes_}，本地 {size}），请切换到对应的源码版本再读"])

    lines.append(view(read))
    keep = read(layout.KEEP_AT, 8 + len(catalog.SETTINGS))
    _, _, unsaved, failed, later = struct.unpack_from("<I4B", keep)
    state = [t for on, t in ((unsaved, "有改动还没写卡"), (failed, "上次写卡失败"), (later, "等录像停止后生效")) if on]
    lines += ["", "设置" + (f"（{'，'.join(state)}）" if state else "")]
    for i, s in enumerate(catalog.SETTINGS):
        v = keep[8 + i]
        lines.append(f"  {s.label}：{s.values[v] if v < len(s.values) else f'取值 {v} 超出范围'}")

    value = {name: struct.unpack_from(f"<{n}I", data, at) for name, at, n, _ in fields}
    names = lambda bits: "、".join(g.name for i, g in enumerate(catalog.GROUPS) if (bits[0] | bits[1] << 32) >> i & 1) or "无"
    lines += ["", "诊断"]
    for name, _, n, note in fields:
        v = value[name]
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
            text = f"{v[0]} 毫米，{v[1]:,} 到 {v[2]:,}，{v[3]}，{'没有报' if v[4] == 0xFFFF else v[4]}" if v[0] else "还没有"
        elif name == "focus_log":
            rows = focus_frames(read)
            boxes = [r[1] for r in rows if r[1]]
            text = (f"有人脸框的 {len(boxes)} 帧" + (f"（{min(boxes)} 到 {max(boxes)}）" if boxes else "") + f"，在跟的 {sum(r[4] for r in rows)} 帧，有估距的 {sum(r[9] != '' for r in rows)} 帧。"
                    "逐帧另存：./s5 cam 对焦.csv") if rows else "无"
        elif name == "cores":
            text = "；".join(f"{task} " + ("、".join(str(k) for k in range(4) if seen >> k & 1) or "还没有") for task, seen in zip(("界面", "绘制", "拍摄"), v))
        elif name in ("vg_error", "refused_at", "refused_word"):
            text = " ".join(f"{x:#x}" for x in v)
        else:
            text = " ".join(f"{x:,}" for x in v)
        lines.append(f"  {note}：{text}")
    return "\n".join(lines)
