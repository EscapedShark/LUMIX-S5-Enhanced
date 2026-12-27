"""首次安装的判断和执行：识别原厂相机、临时解锁，以及安装卡凭据。

这里不写底座，也不改固件。USB 写入只做“让原厂 V2.90 的版本更新菜单在
本次开机内可用”，改的都在内存里，取出电池就没有了。真正的固件更新仍由用户在相机菜单确认。
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
import time
import zlib
from dataclasses import dataclass
from pathlib import Path

from . import base, layout, service, stock
from .camera import CameraError

ROOT = stock.ROOT
BASE_FILE = "S5___V30.bin"
PROGRAM_FILE = layout.PROGRAM_FILE
TARGET_VERSION = 0x0200

BASE_ID_AT = 0x870FBFC0
BASE_LOADER_AT = 0x870F8000
BASE_MAGIC = 0x56423553
BASE_VARIANTS = {1, 2}                       # stock_ecdsa / permanent_ecdsa
BASE_LOADER_SIZE = 0x870
BASE_LOADER_CRC32 = 0x280DA92F
BASE_REQUIRED_CAPS = 0xF
READY_FILE = "install-ready.json"
READY_SCHEMA = 1
# 有几处改在原厂程序自己的内存里：电源开关不清空它，只有取出电池才会重新载入
UNDO = ("不要执行版本更新。先拔下 USB 线，再关机，取出电池约 10 秒后装上：改动写在相机的内存里，只拨电源开关清不干净；"
        "有人报告过，线插着时取电池，内存里的也还在。要再试，从进入服务模式重新开始。")


class SetupError(CameraError):
    """首次安装前置条件不满足，或者解锁后回读不完整。"""


@dataclass(frozen=True)
class BaseStatus:
    kind: str                                # stock / compatible / unknown
    summary: str
    abi: int = 0
    variant: int = 0
    version: str = ""


@dataclass(frozen=True)
class Check:
    identify: str
    anchors_ok: bool
    anchor_failures: tuple[str, ...]
    wireless: tuple[str, ...]
    blocking: tuple[str, ...]
    left: tuple[str, ...]                    # 解锁要写的那几处，还不是要的值的，连同 blocking
    cable: bool                              # 相机知道 USB 线插着
    base: BaseStatus

    @property
    def unlocked(self) -> bool:
        return not self.left


def _version_text(value: int) -> str:
    return f"{(value >> 16) & 0xFF}.{(value >> 8) & 0xFF}.{value & 0xFF}"


def parse_base_identity(raw: bytes) -> BaseStatus:
    """解析 64 字节底座身份块；只认识加载器完全对得上的 ABI v4 底座。"""
    if len(raw) != 64:
        return BaseStatus("unknown", f"底座身份块长度不对（{len(raw)} 字节）")
    (magic, abi, version, variant, caps, loader_size, loader_crc,
     _reserved) = struct.unpack_from("<8I", raw)
    header_crc, _reserved = struct.unpack_from("<2I", raw, 56)
    version_text = _version_text(version)
    if magic != BASE_MAGIC:
        return BaseStatus("unknown", "没有可识别的 S5BV 底座身份块", abi, variant, version_text)
    if (zlib.crc32(raw[:56]) & 0xFFFFFFFF) != header_crc:
        return BaseStatus("unknown", "底座身份块校验和不符，不能确认底座", abi, variant, version_text)
    if abi != layout.LOADER_ABI or loader_size != BASE_LOADER_SIZE or loader_crc != BASE_LOADER_CRC32:
        return BaseStatus("unknown", f"底座加载器不匹配（ABI {abi}，加载器 {loader_size} 字节）",
                          abi, variant, version_text)
    if (caps & BASE_REQUIRED_CAPS) != BASE_REQUIRED_CAPS:
        return BaseStatus("unknown", f"底座能力不完整（{caps:#x}），不能确认兼容", abi, variant, version_text)
    if variant not in BASE_VARIANTS:
        return BaseStatus("unknown", f"不认识的底座分支 {variant}，不能确认兼容", abi, variant, version_text)
    summary = f"兼容底座 v{version_text}，ABI {abi}，分支 {variant}"
    return BaseStatus("compatible", summary, abi, variant, version_text)


def read_base(link) -> BaseStatus:
    """区分原厂空机、兼容底座和未知底座。"""
    if link.read16(BASE_LOADER_AT) == 0xFFFF:
        return BaseStatus("stock", "原厂 V2.90，尚未刷入增强底座")
    raw = bytearray()
    for offset in range(0, 64, 2):
        raw += struct.pack("<H", link.read16(BASE_ID_AT + offset))
    return parse_base_identity(bytes(raw))


def inspect(link) -> Check:
    """只读检查当前服务模式相机。不会发送写指令。"""
    identify = link.read_identify_ascii()
    anchor_failures = []
    for address, expected, label in service.V29_ANCHORS:
        got = link.read16(address)
        if got != expected:
            anchor_failures.append(f"{label} @{address:#x}：读到 {got:#06x}，应为 {expected:#06x}")
    menu_insn = link.read16(service.MENU_INSTRUCTION_ADDR)
    if menu_insn not in service.MENU_INSTRUCTION_VALUES:
        anchor_failures.append(f"版本更新菜单指令 @{service.MENU_INSTRUCTION_ADDR:#x}：读到 {menu_insn:#06x}")

    wireless = []
    for address, label in service.SAFETY_WIRELESS_GATES:
        value = link.read16(address)
        if value != 0:
            wireless.append(f"{label} @{address:#x}={value:#06x}")
    wireless = tuple(wireless)
    blocking = []
    for _name, address, mask, target, label in service.USB_LOCK_GATES:
        value = link.read16(address)
        if (value & mask) != (target & mask):
            blocking.append(f"{label} @{address:#x}={value & mask:#06x}")
    blocking = tuple(blocking)
    others = [(f"版本字段 @{address:#x}", link.read16(address), TARGET_VERSION) for address in service.VER_FIELDS]
    others += [("签名校验绕过", link.read16(service.ADDR_SIG_BYPASS), 1), ("版本跳过", link.read16(service.ADDR_VER_SKIP), 1),
               ("更新菜单状态", link.read16(service.ADDR_MENU_STATE) & 0x00FF, 0x0004), ("更新菜单入口", menu_insn, 0x2104)]
    left = (*blocking, *(f"{name}={value:#06x}" for name, value, wanted in others if value != wanted))
    return Check(
        identify=identify or "未读到机型名",
        anchors_ok=not anchor_failures,
        anchor_failures=tuple(anchor_failures),
        wireless=wireless,
        blocking=blocking,
        left=left,
        cable=bool(link.read16(service.CABLE_ADDR) & service.CABLE_MASK),
        base=read_base(link),
    )


def report(check: Check) -> str:
    """把只读检查的结果排成终端文字。"""
    lines = [
        f"服务模式识别：{check.identify}",
        f"版本锚点：{'通过（仅接受 MC801 V2.90）' if check.anchors_ok else '不匹配，不能写入'}",
        f"底座：{check.base.summary}",
        "无线安全门：" + ("安全（Wi-Fi、蓝牙已关闭）" if not check.wireless else "未关闭：" + "；".join(check.wireless)),
        "更新阻断位：" + ("已清除" if not check.blocking else "仍有：" + "；".join(check.blocking)),
        "USB 线：" + ("接着，正常，不影响更新" if check.cable else "相机说没有接，也不影响更新"),
        f"临时解锁：{'本次开机已生效' if check.unlocked else '未生效'}",
    ]
    if check.anchor_failures:
        lines += ["  " + text for text in check.anchor_failures]
    return "\n".join(lines)


def _require_camera(check: Check) -> None:
    if not check.anchors_ok:
        raise SetupError("固件锚点不匹配：只支持 DC-S5 原厂 V2.90，没有修改相机。")
    if check.wireless:
        raise SetupError("Wi-Fi 或蓝牙仍在活动，先在相机里关闭它们，没有修改相机。")
    if check.base.kind == "compatible":
        raise SetupError("这台相机已经装有兼容底座，不需要首次解锁；拔下 USB 线，用 ./s5 card 写新的 S5_MOD.BIN，再取一次电池。")
    if check.base.kind != "stock":
        raise SetupError(f"底座状态不明（{check.base.summary}），没有修改相机。")


def unlock(link) -> list[str]:
    """在原厂 V2.90 上打开本次开机的临时更新窗口。

    写入前重新检查，写入后整体回读。任何一步没有达到目标值都会抛出
    ``SetupError``；这时不要继续执行相机菜单里的版本更新。
    """
    first = inspect(link)
    _require_camera(first)
    if first.unlocked:
        return ["相机本次开机已经处于解锁状态，没有重写。直接拔 USB 线，保持开机去执行版本更新。"]

    lines = []
    try:
        for address in service.VER_FIELDS:
            old, new = link.write_u16_rmw(address, 0xFFFF, TARGET_VERSION)
            lines.append(f"版本字段 @{address:#x}：{old:#06x} → {new:#06x}")
        old, new = link.write_u16_rmw(service.ADDR_SIG_BYPASS, 0xFFFF, 1)
        lines.append(f"签名校验绕过：{old} → {new}")
        old, new = link.write_u16_rmw(service.ADDR_VER_SKIP, 0xFFFF, 1)
        lines.append(f"版本跳过：{old} → {new}")
        for _name, address, mask, target, label in service.USB_LOCK_GATES:
            old, new = link.write_u16_rmw(address, mask, target)
            lines.append(f"{label} @{address:#x}：{old & mask:#06x} → {new & mask:#06x}")
        old, new = link.write_u16_rmw(service.ADDR_MENU_STATE, 0x00FF, 0x0004)
        lines.append(f"更新菜单状态：{old & 0xFF:#04x} → {new & 0xFF:#04x}")
        old, new = link.write_u16_rmw(service.ADDR_MENU_INSN, 0xFFFF, 0x2104)
        lines.append(f"更新菜单入口 @{service.ADDR_MENU_INSN:#x}：{old:#06x} → {new:#06x}")
    except CameraError as exc:
        raise SetupError(f"解锁写入中断：{str(exc).split('。')[0]}。{UNDO}") from exc
    except KeyboardInterrupt:
        raise SetupError(f"解锁停在一半，可能已经写了一部分。{UNDO}") from None

    try:
        after = inspect(link)
    except CameraError as exc:
        raise SetupError(f"解锁后的整体检查失败：{str(exc).split('。')[0]}。{UNDO}") from exc
    except KeyboardInterrupt:
        raise SetupError(f"写完了，还没有检查就停下了。{UNDO}") from None
    if not after.anchors_ok or after.wireless:
        raise SetupError(f"解锁后锚点或无线安全检查失败。{UNDO}")
    if after.base.kind != "stock":
        raise SetupError(f"解锁后底座状态改变。{UNDO}")
    if not after.unlocked:
        raise SetupError(f"解锁没有成功，写好以后又变了：{'；'.join(after.left)}。{UNDO}")
    lines.append("解锁已回读确认。不要关机：只拔 USB 线，保持开机，进入“设置 → 版本显示 → 固件更新”（名字也可能是“版本升级”）。")
    return lines


# ---- 安装卡凭据 ---------------------------------------------------------------

def artifact_paths(root: Path = ROOT) -> tuple[Path, Path]:
    return root / "build/base" / BASE_FILE, root / "build/card" / PROGRAM_FILE


def _file_sha256(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as f:
        while True:
            block = f.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
            size += len(block)
    return size, digest.hexdigest()


def ensure_base(root: Path = ROOT) -> Path:
    """准备底座容器；已有文件且哈希相符时不重新编译。"""
    base_file, _program = artifact_paths(root)
    wanted = base.PINNED[BASE_FILE]
    if not base_file.is_file() or _file_sha256(base_file)[1] != wanted:
        base.build(base_file.parent)
    if _file_sha256(base_file)[1] != wanted:
        raise SetupError("生成的底座与固定哈希不符，拒绝写安装卡。")
    return base_file


def _ready_path(root: Path = ROOT) -> Path:
    return root / "build" / READY_FILE


def save_ready(card_info: dict, root: Path = ROOT) -> dict:
    """写安装卡成功后保存本机凭据，防止解锁与写卡不是同一份构建。"""
    base_file, program = artifact_paths(root)
    files = card_info.get("hashes", {})
    wanted = {
        "schema": READY_SCHEMA,
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "volume": card_info.get("volume", ""),
        "volume_uuid": card_info.get("volume_uuid", ""),
        "hashes": {
            BASE_FILE: files.get(BASE_FILE, ""),
            PROGRAM_FILE: files.get(PROGRAM_FILE, ""),
        },
        "sizes": {
            BASE_FILE: card_info.get("sizes", {}).get(BASE_FILE, 0),
            PROGRAM_FILE: card_info.get("sizes", {}).get(PROGRAM_FILE, 0),
        },
    }
    for path, name in ((base_file, BASE_FILE), (program, PROGRAM_FILE)):
        if not wanted["hashes"][name] or _file_sha256(path) != (
                wanted["sizes"][name], wanted["hashes"][name]):
            raise SetupError("安装卡写入后构建文件发生了变化，不能签发就绪凭据；请重新运行 ./s5 install。")
    target = _ready_path(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    fresh = target.with_name(target.name + f".{os.getpid()}")
    fresh.write_text(json.dumps(wanted, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(fresh, target)
    return wanted


def require_ready(root: Path = ROOT) -> dict:
    """确认本机有与当前构建一致、且已经成功写到卡的安装凭据。"""
    path = _ready_path(root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SetupError("没有可用的安装卡凭据：先把卡插进读卡器，运行 ./s5 install /Volumes/卡名。") from exc
    if data.get("schema") != READY_SCHEMA:
        raise SetupError("安装卡凭据的格式不对；请重新运行 ./s5 install。")
    base_file, program = artifact_paths(root)
    for file, name in ((base_file, BASE_FILE), (program, PROGRAM_FILE)):
        try:
            got = _file_sha256(file)
        except OSError as exc:
            raise SetupError(f"缺少当前构建的 {name}；请重新运行 ./s5 install。") from exc
        if got != (data.get("sizes", {}).get(name), data.get("hashes", {}).get(name)):
            raise SetupError(f"{name} 在写卡后变过。相机关机，取出卡，运行 ./s5 install /Volumes/卡名 重新写一次，再从进入服务模式开始。")
    return data
