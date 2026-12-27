"""制作官方 V2.90 的 MC801.upd 救砖卡。和首次安装、日常升级分开。"""
from __future__ import annotations

import os
from pathlib import Path

from . import base, card, stock
from .host import PACKED, system

OFFICIAL_SIZE = 90_238_464
RIVAL = "MC801e.upd"                    # 相机救砖时先找它（固件 0x063CA84E），找到就只用它。它那种写法不收 V2.90 这份文件（0x06867CC4）
WHERE = "从松下官网的 DC-S5 固件页下载 V2.90，解压出来的就是" if PACKED else "仓库里就有一份：vendor/S5___V29.bin"


class RescueError(card.CardError):
    pass


def verify_official(path: Path, expected_sha256: str = base.OFFICIAL_SHA256,
                    expected_size: int = OFFICIAL_SIZE) -> bytes:
    """只接受与原厂 V2.90 文件逐字节相同的输入，返回它的内容。"""
    if not path.is_file():
        raise RescueError(f"没有官方固件这个文件：{path}。先写固件，再写卡，例如 {system.S5} rescue {'' if PACKED else 'vendor/'}S5___V29.bin {system.CARD}")
    try:
        size = path.stat().st_size
        if size != expected_size:
            raise RescueError(f"官方固件大小不对：{size:,} 字节，应为 {expected_size:,} 字节。{WHERE}")
        data = path.read_bytes()
    except OSError as exc:
        raise RescueError(f"读不到官方固件：{exc.strerror or exc}") from exc
    if stock.sha256(data) != expected_sha256.lower():
        raise RescueError(f"这个文件不是已核对的官方 DC-S5 V2.90 固件，没有写卡。{WHERE}")
    return data


def write_rescue_card(volume: Path, official_path: Path, *,
                      expected_sha256: str = base.OFFICIAL_SHA256,
                      expected_size: int = OFFICIAL_SIZE) -> list[str]:
    """在存储卡根目录写入 MC801.upd；不覆盖 S5_MOD.BIN、设置或照片。"""
    official = verify_official(official_path, expected_sha256, expected_size)
    if os.path.isfile(volume / RIVAL):
        raise RescueError(f"卡上有一个 {RIVAL}，什么也没有写。相机会先用它，用不成就不再看 {card.RESCUE_FILE}。把它删掉，再运行一次同样的命令。")
    out, info = card.put(volume, {card.RESCUE_FILE: official})
    out.append(card.out_now(info, "救砖卡") + "只在需要恢复时用：它把整机固件写回原厂 V2.90，底座也就没有了。\n"
               "  1. 相机换上充满的电池，关机，把卡插进卡槽 1，驱动拨盘（左肩那个）转到自拍。\n"
               "  2. 按住回放键 ▶ 和 AF-ON 开机，数到 5 再松手。\n"
               "  3. 屏幕一直是黑的，没有进度条。机背的灯慢慢地闪，就是正在写：别关机，别取电池。写完相机自己重启，别人在真机上做的时候大约 30 秒。\n"
               "两盏灯一起快闪六下，是没有写成：重新做一次卡再来。灯一直不闪，直接照常开机，是没有进去：看看拨盘、按键和卡槽。\n"
               "屏幕一直黑着，灯也一直不闪：取出电池，先把开关拨到 ON，驱动拨盘还在自拍，按住 ▶ 和 AF-ON 不放，再装上电池。"
               "这样还不行，是读这张卡要用到的那部分程序也坏了：救砖卡帮不上，只能送修。\n"
               "我们自己还没有在真机上用过。")
    return out
