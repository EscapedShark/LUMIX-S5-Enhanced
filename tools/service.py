"""相机 USB 服务模式：读取状态，并在固定地址上做首次安装解锁。

这些命令只在 04DA:2370 服务模式里有效。写操作只允许 ``WRITABLE_ADDRESSES``
里的地址；不提供任意地址写入命令。真正的安装判断和写入顺序在 ``install.py``。
"""
from __future__ import annotations

import struct
import time

from .camera import CameraError, Link as ReadLink


# 和 LumiPrism 在真机上验证过的协议保持一致。0x9B 是读 2 字节，0x9C 是写 2 字节。
REQUEST_KIND = 0x08
SHORT_FRAME = 16
EP_OUT, EP_IN = 0x01, 0x82

V29_ANCHORS = (
    (0x868C704A, 0x8B40, "更新校验锚点"),
    (0x866924F2, 0x4A4D, "版本更新菜单入口"),
)
MENU_INSTRUCTION_ADDR = 0x866924F4
MENU_INSTRUCTION_VALUES = (0x2102, 0x2104)

VER_FIELDS = (0x863B0000, 0x863B0002, 0x863181E2, 0x863181E4)
ADDR_SIG_BYPASS = 0x8631801A
ADDR_VER_SKIP = 0x8631801C
ADDR_MENU_STATE = 0x88A749BE
ADDR_MENU_INSN = 0x866924F4

# 每项：(名称, 地址, 掩码, 需要写成的值, 给人看的说明)。
USB_LOCK_GATES = (
    ("usb_service", 0x88AA0DE4, 0x00FF, 0x0000, "USB/服务模式更新拦截位"),
    ("flag_2c", 0x88CC0DCC, 0x00FF, 0x0000, "USB/外设状态 2C"),
    ("flag_2b", 0x88CC0DCA, 0xFF00, 0x0000, "USB/外设状态 2B"),
    ("flag_da0", 0x88CC1DA0, 0x00FF, 0x0000, "全局更新锁定标志"),
)
# 只说明 USB 线插着，所以只看，不写，也不算阻断：线还插着就清掉它，原厂的界面任务下一次收到消息又会写回来（0x06646122 → 0x06642056 → 0x0664171A）；
# 拔了线，相机自己清。“固件更新”能不能选（0x066924F2），线拔了以后和它无关。
CABLE_ADDR, CABLE_MASK = 0x88CA96AC, 0x0300
SAFETY_WIRELESS_GATES = (
    (0x88CC1C80, "Wi-Fi 活动状态"),
    (0x88CC1C82, "Wi-Fi 活动高位"),
    (0x88CC1C7C, "蓝牙活动状态"),
    (0x88CC1C7E, "蓝牙活动高位"),
)

WRITABLE_ADDRESSES = frozenset({
    *VER_FIELDS,
    ADDR_SIG_BYPASS,
    ADDR_VER_SKIP,
    ADDR_MENU_STATE,
    ADDR_MENU_INSN,
    *(item[1] for item in USB_LOCK_GATES),
})


def _checksum(frame: bytes) -> int:
    return sum(frame[1:14]) & 0xFF


def _frame(opcode: int, address: int | None = None, value: int | None = None,
           index: int | None = None) -> bytes:
    if opcode == 0x38:
        if not 0 <= index <= 0xFFFF:
            raise ValueError("0x38 的序号超出范围")
        body = struct.pack("<H", index) + bytes((0x20,)) + bytes(9)
    else:
        if address is None or not 0 <= address <= 0xFFFFFFFF or address & 1:
            raise ValueError("0x9B/0x9C 需要 2 字节对齐的地址")
        if opcode == 0x9B:
            body = struct.pack("<I", address) + bytes(8)
        elif opcode == 0x9C:
            body = struct.pack("<IH", address, value) + bytes(6)
        else:
            raise ValueError(f"不认识的短帧指令 {opcode:#x}")
    frame = bytearray((REQUEST_KIND, 0x00, 0xFF, opcode)) + body
    frame[14] = _checksum(frame)
    frame[15] = 0
    return bytes(frame)


def build_0x38(index: int) -> bytes:
    """读机型识别字的请求。"""
    return _frame(0x38, index=index)


def build_0x9b(address: int) -> bytes:
    """读一个 16 位字的请求。"""
    return _frame(0x9B, address=address)


def build_0x9c(address: int, value: int) -> bytes:
    """写一个 16 位字的请求。只供 ``Link.write_u16_rmw`` 使用。"""
    if not 0 <= value <= 0xFFFF:
        raise ValueError("0x9C 只写 16 位值")
    return _frame(0x9C, address=address, value=value)


def check_reply(frame: bytes, reply: bytes) -> bytes:
    """按 LumiPrism 已实机验证的规则检查应答，返回前 16 字节。"""
    if len(reply) < SHORT_FRAME:
        raise CameraError(f"USB 应答只有 {len(reply)} 字节")
    reply = reply[:SHORT_FRAME]
    if reply[0] != frame[0]:
        raise CameraError("USB 应答的类型不对")
    if reply[14] != _checksum(reply):
        raise CameraError("USB 应答的校验和不对")
    return reply


class Link(ReadLink):
    """在只读 USB 连接上增加短帧读写。

    0x5C 的 1 KiB 读取仍由父类负责。``exchange`` 只接受 0x38、0x9B 和带
    ``allow_write=True`` 的 0x9C；任何写入地址还要经过 ``WRITABLE_ADDRESSES``。
    """

    def exchange(self, frame: bytes, allow_write: bool = False) -> bytes:
        if len(frame) != SHORT_FRAME:
            raise CameraError(f"短帧长度应为 16，实际 {len(frame)}")
        opcode = frame[3]
        if opcode == 0x9C and not allow_write:
            raise CameraError("安全拦截：只读路径不能发送 0x9C")
        if opcode not in (0x38, 0x9B, 0x9C):
            raise CameraError(f"安全拦截：未允许的短帧指令 {opcode:#x}")
        if frame[14] != _checksum(frame) or frame[15] != 0:
            raise CameraError("短帧自身的校验和不对")

        self._control(0)
        if len(self._bulk(EP_OUT, frame, SHORT_FRAME)) != SHORT_FRAME:
            raise CameraError("USB 短帧没有发完")
        time.sleep(0.005)
        self._control(1)
        kind = self._bulk(EP_IN, None, 64)       # WinUSB 需要按 64 字节请求
        if not kind or kind[0] != frame[0]:
            raise CameraError("相机没有接受短帧请求")
        self._control(1)
        return check_reply(frame, self._bulk(EP_IN, None, 64))

    def read16(self, address: int) -> int:
        if address & 1:
            raise ValueError(f"读取地址 {address:#x} 没有按 2 字节对齐")
        reply = self.exchange(build_0x9b(address))
        if reply[3] != 0x36:
            raise CameraError(f"读取 {address:#x} 的应答类型不对")
        return struct.unpack_from("<H", reply, 4)[0]

    def read_identify_ascii(self) -> str:
        chars = []
        for index in range(0x3F80, 0x3F90):
            reply = self.exchange(build_0x38(index))
            if reply[3] == 0x36:
                chars.extend(chr(b) for b in reply[4:6] if 32 <= b < 127)
        return "".join(chars).strip()

    def write_u16_rmw(self, address: int, mask: int, target: int) -> tuple[int, int]:
        """在固定白名单内读改写一个 16 位字，写完必须按掩码回读。"""
        if address not in WRITABLE_ADDRESSES:
            raise CameraError(f"安全拦截：{address:#x} 不在可写地址表里")
        if not 0 <= mask <= 0xFFFF or not 0 <= target <= 0xFFFF:
            raise ValueError("掩码和目标值必须是 16 位")
        old = self.read16(address)
        value = (old & (~mask & 0xFFFF)) | (target & mask)
        if old != value:
            self.exchange(build_0x9c(address, value), allow_write=True)
            time.sleep(0.004)
        readback = self.read16(address)
        if (readback & mask) != (value & mask):
            raise CameraError(
                f"回读不符 @{address:#x}：写入 {value:#06x}，读回 {readback:#06x}（掩码 {mask:#06x}）"
            )
        return old, readback
