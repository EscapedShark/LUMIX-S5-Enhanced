"""双击 s5.exe 时看到的菜单：找到卡，选要做什么。做事的还是 cli.py 里的那几条命令。把文件拖到 s5.exe 的图标上，也从这里走。"""
from __future__ import annotations

import io
import os
import re
import sys
import traceback
import unicodedata
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from . import card, cli, host
from .host import system

WHAT = {"1": "写卡：把程序装到卡上，原来的程序和设置先备份到电脑", "2": "放自己的 LUT：最多 8 个 .cube 文件，代替卡上原有的",
        "3": "做救砖卡：要先从松下官网下载 V2.90 固件"}
COMMAND = {"1": "card", "2": "lut", "3": "rescue"}
FIRMWARE = "S5___V29.bin"


def _plain(text: str) -> str:
    """双击进来的人没有敲过命令：把命令行才有的说法换掉。"""
    return text.replace("再运行一次同样的命令", "再来一次")


class _Plainly(io.TextIOBase):
    """命令印出来的话，换过说法再写到窗口里。"""
    def __init__(self, window):
        self.window = window

    def write(self, text):
        return self.window.write(_plain(text))

    def flush(self):
        self.window.flush()


def _ask(question: str) -> str:
    """中文输入法打出来的全角数字、字母和冒号也认。问文件时不能用它：文件名里的全角字要留着。"""
    return unicodedata.normalize("NFKC", input(question)).strip()


def _cards() -> tuple[dict[Path, str], list[str]]:
    """（能写的卡 → 怎么称呼它，插着却不能写的为什么不能）。电脑自己的硬盘不提。"""
    good, why = {}, []
    for volume in system.mounted():
        try:
            info = system.look(volume)
            if info and info["RemovableMediaOrExternalDevice"]:
                card._accept(volume, info)
                good[volume] = _says(volume, info)
        except (card.CardError, OSError) as e:
            why.append(str(e))
    return good, why


def _says(volume: Path, info: dict) -> str:
    return f"{system.quote(volume)}  {info.get('VolumeName') or '没有名字'}，{info.get('TotalSize', 0) / 1e9:.0f} GB"


def _list(cards: dict[Path, str], why: list[str]) -> None:
    """插着哪些卡。没有能写的，就说插着的为什么不能写；有能写的，就不啰嗦别的盘。"""
    print("现在插着的卡：" + ("" if cards else f"没有找到能写的。把相机的卡插进读卡器，{system.SEEN}以后按回车；刚推出过的，要拔下来重新插一次。"))
    for line in cards.values() if cards else why:
        print(f"  {_plain(line)}")


def _which(about: str) -> Path | None:
    """写到哪一张：只有一张也要问一声。上次列出来以后，可能才插上，也可能换过，所以问的时候再看一遍。"""
    cards, why = _cards()
    if len(cards) == 1:
        [(only, says)] = cards.items()
        return only if _ask(f"{about}写到 {says}？按回车开始，不写就输入 n：").lower() in ("", "y") else None
    _list(cards, why)
    if not cards:
        return None
    letter = _ask(f"{about}写到哪一张？输入盘符（{'、'.join(map(system.quote, cards))}）：").rstrip(":\\/").upper()
    found = next((c for c in cards if system.quote(c) == f"{letter}:"), None)
    if letter and not found:
        print(f"没有 {letter}: 这张卡。")
    return found


def _files(line: str) -> list[str]:
    """拖进窗口的文件：有空格的带着双引号。有的窗口一次只进来一个；接着再拖，后一个就紧挨着前一个，中间没有空格。"""
    whole = line.strip().strip('"')
    if whole and os.path.exists(whole):
        return [whole]
    found = []
    for quoted, plain in re.findall(r'"([^"]+)"|([^ \t"]+)', line):         # 只在普通的空格处断开：全角空格是文件名的一部分
        found += [quoted] if quoted else re.split(r"(?<=.)(?=[A-Za-z]:\\)", plain)
    return found


def _luts() -> list[str]:
    print("把 .cube 文件，或者装着它们的文件夹，拖进这个窗口，按回车。一次拖一个，可以接着拖；拖完了直接按回车。")
    files: list[str] = []
    while more := _files(input(f"  第 {len(files) + 1} 个：")):
        files += more
    return files


def _firmware() -> list[str]:
    return _files(input(f"把官方固件 {FIRMWARE} 拖进这个窗口，按回车："))[:1]


def _cubes(files: list[str]) -> list[Path]:
    """一共是哪几个 LUT，文件夹里的也算。"""
    return [p for f in files for p in card.cubes(Path(f))]


def _checked(what: str, files: list[str]) -> list[str]:
    """拖进来的能不能用。固件拖成了它的文件夹，就找里面的。不能用就说为什么，返回空的。"""
    if what == "2" and files and not _cubes(files):
        print("里面没有 .cube 文件。")
        return []
    if what == "3" and files:
        path = Path(files[0])
        path = path / FIRMWARE if path.is_dir() else path
        if not path.is_file():
            print(f"没有找到 {path}。要拖的是松下官网下载、解压出来的 {FIRMWARE}。")
            return []
        return [str(path)]
    return files


def _meant(files: list[str]) -> str:
    """拖到图标上的是什么，就知道要做什么。认不出的是空的，不猜：S5_MOD.BIN 也是 .bin，当成固件就会叫人白下载一次。"""
    if len(files) == 1 and (os.path.isfile(Path(files[0], FIRMWARE)) or re.fullmatch(r"(?i)S5___V29.*\.bin", Path(files[0]).name)):
        return "3"
    return "2" if files and all(os.path.isdir(f) or f.lower().endswith(".cube") for f in files) else ""


def _do(what: str, files: list[str]) -> None:
    """files：拖到图标上的。没有就在这里问。"""
    if what == "1":
        volume = _which("")
    else:
        files = _checked(what, files or (_luts() if what == "2" else _firmware()))
        names = [p.stem for p in _cubes(files)] if what == "2" else []          # 说出一共几个：少进来一个，在这里看得出来
        volume = _which(f"{len(names)} 个 LUT：{'、'.join(names)}。" if names else "做救砖卡。") if files else None
    if not volume:
        print("什么也没有写。")
        return
    print()
    with redirect_stdout(_Plainly(sys.stdout)), redirect_stderr(_Plainly(sys.stderr)):
        try:
            cli.command([COMMAND[what], *files, str(volume)])
        except Exception:                                           # 程序自己的错。不接住，窗口一下就没了，什么也看不到
            traceback.print_exc()
            print(f"没有完成：程序自己出错了，出错的地方写在上面。先{system.EJECT}（已经看不到它就不用），把卡重新插一次，再来一次。")


def run(files: list[str] = ()) -> int:
    """files：拖到图标上的那些。"""
    host.IN_MENU, files, meant = True, list(files), _meant(files)
    print("S5 Enhanced，给松下 S5 写卡的工具\n相机要先装过底座：它的“设置”菜单里有“控制中心”，就是装过。没有装过的，首次安装现在还要用 Mac。\n")
    if files and not meant:
        names = [Path(f).name for f in files]
        print(f"拖进来的 {'、'.join(names)} 没有用上：拖到图标上的，只认 .cube 文件、装着它们的文件夹，和官方固件 {FIRMWARE}，一次只拖一种。")
        if {n.upper() for n in names} & {*card.KEPT}:
            print("备份里的 S5_MOD.BIN、S5X.TXT 这些不用经过这里，在资源管理器里直接拷到卡的根目录；下面的 1 写的是 s5.exe 自己带的这一版。")
        print()
        files = []
    try:
        while True:
            cards, why = _cards()
            if files and cards:                                     # 拖来的是什么已经知道，直接去问写到哪一张
                what = meant
            else:
                _list(cards, why)
                print()
                for key, text in WHAT.items():
                    print(f"  {key}  {text}")
                what = _ask("\n输入数字，按回车。直接按回车是重新找卡，0 是退出：")
            if what == "0":
                return 0
            if what in WHAT:
                if cards or _cards()[0]:                            # 列出来以后才插上的也算
                    dropped, files = (files, []) if what == meant else ([], files)
                    try:
                        _do(what, dropped)
                    except (card.CardError, OSError) as e:
                        print(f"\n没有完成：{_plain(str(e))}")
                else:
                    print("\n没有能写的卡，什么也没有写。")
                input("\n按回车回到开头：")
            print()
    except (EOFError, KeyboardInterrupt):                           # 关掉窗口、按了 Ctrl+C
        print()
        return 0
    finally:
        host.IN_MENU = False
