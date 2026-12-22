"""制作官方 V2.90 的 MC801.upd 救砖卡。和首次安装、日常升级分开。"""
from __future__ import annotations

import os
from pathlib import Path

from . import base, card

OFFICIAL_SIZE = 90_238_464
RESCUE_FILE = "MC801.upd"


class RescueError(card.CardError):
    pass


def verify_official(path: Path, expected_sha256: str = base.OFFICIAL_SHA256,
                    expected_size: int = OFFICIAL_SIZE) -> tuple[int, str]:
    """只接受与原厂 V2.90 文件逐字节相同的输入。"""
    try:
        size, digest = card._file_sha256(path)
    except OSError as exc:
        raise RescueError(f"读不到官方固件：{exc}") from exc
    if size != expected_size:
        raise RescueError(f"官方固件大小不对：{size:,} 字节，应为 {expected_size:,} 字节")
    if digest != expected_sha256.lower():
        raise RescueError("这个文件不是已核对的官方 DC-S5 V2.90 固件，未写入救砖卡")
    return size, digest


def write_rescue_card(volume: Path, official_path: Path, *,
                      expected_sha256: str = base.OFFICIAL_SHA256,
                      expected_size: int = OFFICIAL_SIZE) -> list[str]:
    """在存储卡根目录写入 MC801.upd；不覆盖 S5_MOD.BIN、设置或照片。"""
    size, digest = verify_official(official_path, expected_sha256, expected_size)
    info = card.ready(volume)
    out = [f"卡：{info.get('VolumeName') or volume}，{info['FilesystemType']}，{info['TotalSize'] / 1e9:.0f} GB"]
    fresh = volume / "MC801.NEW"
    target = volume / RESCUE_FILE
    card._copy_durable(official_path, fresh)
    if card._file_sha256(fresh) != (size, digest):
        raise RescueError("救砖文件写入后的临时副本核对失败，卡上没有替换 MC801.upd")
    os.replace(fresh, target)
    for junk in (volume / "._MC801.NEW", volume / f"._{RESCUE_FILE}"):
        if junk.is_file():
            junk.unlink()

    with card.reread(volume, info["DeviceNode"]):
        if card._file_sha256(target) != (size, digest):
            raise RescueError("核对失败：卡上的 MC801.upd 与官方固件不同")
        out.append(f"已写入并核对 {RESCUE_FILE}：{size:,} 字节，SHA-256 {digest[:16]}…")
    out.append("救砖卡已推出。只在需要恢复时使用：插卡槽 1，驱动拨盘（左肩那个）转到自拍，按住 ▶ 和 AF-ON 开机，"
               "等进度条走完自动重启；全程不要断电。")
    return out
