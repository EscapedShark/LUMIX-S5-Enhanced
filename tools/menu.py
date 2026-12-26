"""双击 s5.exe 时看到的菜单：找到卡，选要做什么。做事的还是 cli.py 里的那几条命令。"""
from __future__ import annotations

import re
from pathlib import Path

from . import card, cli
from .host import system

WHAT = {"1": "写卡：把程序装到卡上，原来的程序和设置先备份到电脑", "2": "放自己的 LUT：最多 8 个 .cube 文件，代替卡上原有的",
        "3": "做救砖卡：要先从松下官网下载 V2.90 固件"}


def _cards() -> list[Path]:
    return [Path(volume) for volume in card._mounted_cards()]


def _says(volume: Path) -> str:
    info = system.look(volume)
    return f"{system.quote(volume)}  {info.get('VolumeName') or '没有名字'}，{info.get('TotalSize', 0) / 1e9:.0f} GB"


def _files(line: str) -> list[str]:
    """拖进窗口的文件：有空格的带着双引号，几个之间隔着空格。"""
    return [quoted or plain for quoted, plain in re.findall(r'"([^"]+)"|(\S+)', line)]


def _which(cards: list[Path]) -> Path | None:
    """写到哪一张：只有一张也要问一声。"""
    if len(cards) == 1:
        return cards[0] if input(f"写到 {_says(cards[0])}？按回车开始，不写就输入 n：").strip().lower() in ("", "y") else None
    letter = input(f"写到哪一张？输入盘符（{'、'.join(system.quote(c) for c in cards)}）：").strip().rstrip(":\\/").upper()
    return next((c for c in cards if system.quote(c) == f"{letter}:"), None)


def _do(what: str, cards: list[Path]) -> None:
    more: list[str] = []
    if what == "2":
        more = _files(input("把 .cube 文件（可以几个一起）或者装着它们的文件夹拖进这个窗口，按回车："))
    elif what == "3":
        more = _files(input("把官方固件 S5___V29.bin 拖进这个窗口，按回车："))[:1]
    if what != "1" and not more:
        return
    volume = _which(cards)
    if not volume:
        print("没有写。")
        return
    print()
    cli.command([{"1": "card", "2": "lut", "3": "rescue"}[what], *more, str(volume)])


def run() -> int:
    print("S5 Enhanced，给松下 S5 写卡的工具\n")
    while True:
        cards = _cards()
        print("现在插着的卡：" + ("" if cards else f"没有找到。把相机的卡插进读卡器，{system.SEEN}以后按回车。"))
        for volume in cards:
            print(f"  {_says(volume)}")
        print()
        for key, what in WHAT.items():
            print(f"  {key}  {what}")
        try:
            what = input("\n输入数字，按回车。直接按回车是重新找卡，0 是退出：").strip()
            if what == "0":
                return 0
            if what in WHAT and cards:
                _do(what, cards)
                input("\n按回车回到开头：")
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        print()
