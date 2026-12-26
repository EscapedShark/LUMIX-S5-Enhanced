"""macOS 上跟存储卡打交道的部分。Windows 的在 windows.py，两边做同样的几件事。"""
from __future__ import annotations

import errno
import fcntl
import os
import plistlib
import shlex
import subprocess
from pathlib import Path

from .disk import CardError, some

S5, CARD = "./s5", "/Volumes/卡名"
SPACES = "卡名里有空格的话，要用引号括起来，例如 '/Volumes/NO NAME'。别的名字也一样。"
EJECT = "在访达里推出它"
SEEN = "在访达里看到它"
ROOM = "腾出一些空间（在访达里删的，要清倒废纸篓才算）"
WHERE = "没有写全路径的，是在 ./s5 所在的文件夹里找；把文件从访达拖进终端，就是全路径"
SET_ASIDE = "在访达里把它移到废纸篓"
BIN, TRASH = ".Trashes", "插着卡时在访达里清倒废纸篓，或者在相机里格式化"
HOME = "~"                              # 屏幕上怎么写家目录
SET_UP = "  /usr/bin/python3 -m venv .venv\n  .venv/bin/pip install -r requirements.txt"
BACKUP_ROOT = Path.home() / "Library/Application Support/S5 Enhanced/card-backup"     # 不放在仓库里，免得清理仓库时一起没掉
VOLUMES = Path("/Volumes")
LETS_GO = {"mscamerad-xpc"}             # macOS 看到 DCIM 就去扫照片，扫完也一直开着；要推出卡时，它自己会放开


def encoding() -> str:
    return "utf-8"


def volume(text: str) -> Path:
    return Path(text)


def quote(path) -> str:
    return shlex.quote(str(path))


def _disk(*args) -> bytes:
    r = subprocess.run(["diskutil", *map(str, args)], capture_output=True)
    if r.returncode:
        raise CardError(f"diskutil {args[0]} 失败：{(r.stderr or r.stdout).decode().strip()}")
    return r.stdout


def look(volume: Path) -> dict:
    """系统怎么说这张卡。没有它时是空的；没有推出就拔了卡，有时会留下一个同名的空文件夹，那也是没有。"""
    try:
        return plistlib.loads(_disk("info", "-plist", volume)) if volume.is_dir() else {}
    except CardError:                           # diskutil 只认得卡本身，卡里面的、电脑上的文件夹都不认
        if volume.parent == VOLUMES:
            return {}
        right = next((p for p in volume.parents if p.parent == VOLUMES), VOLUMES / "LUMIX")
        raise CardError(f"{volume} 是一个文件夹，不是一张卡，什么也没有写。只写到卡名为止，例如 {quote(right)}") from None


def mounted() -> list[Path]:
    """现在挂着的每一个卷。"""
    return sorted(p for p in VOLUMES.iterdir() if p.is_dir() and not p.is_symlink())


def users(volume: Path) -> str:
    """谁开着卡上的文件，例如“QuickTime Player 开着卡上的 P1023974.MOV”。这时候卡推不出来。没有就是空的。"""
    r = subprocess.run(["lsof", "+c", "0", "-F", "cn", "+f", "--", str(volume)], capture_output=True, text=True, errors="replace")
    found: dict[str, list[str]] = {}
    for line in r.stdout.splitlines():          # 每个程序一行 c 名字，接着它开着的每个文件一行 n 路径
        if line.startswith("c"):
            files = found.setdefault(line[1:], [])
        elif line.startswith("n") and Path(line[1:]).name not in files:
            files.append(Path(line[1:]).name)
    return "，".join(f"{name} 开着卡上的 {some(files)}" for name, files in found.items() if files and name not in LETS_GO)


def in_use(error: OSError) -> bool:
    """删不掉，是不是因为别人还开着：macOS 上开着也删得掉。"""
    return False


def busy(volume: Path) -> str:
    """现在就不该写的理由：写完要推出再核对，有人开着卡就推不出来。"""
    return users(volume)


def space(volume: Path) -> tuple[int, int]:
    """（一簇多少字节，还空着几簇）。"""
    disk = os.statvfs(volume)
    return disk.f_frsize, disk.f_bavail


def unmount(volume: Path, device: str) -> None:
    _disk("unmount", device)


def eject(volume: Path, device: str) -> bool:
    """推出，之后就可以拔。"""
    _disk("unmount", device)
    return True


def mount_again(volume: Path, device: str) -> Path:
    """以只读方式挂回来，返回挂在哪里。不一定还是原来的位置：两张同名的卡，头一张推出以后，后一张会换用空出来的名字。"""
    try:
        _disk("mount", "readOnly", device)
        at = plistlib.loads(_disk("info", "-plist", device)).get("MountPoint")
        if not at:
            raise CardError("系统没有给出挂载位置")
    except CardError as e:
        raise CardError(f"文件已经写进卡里，只是没能重新挂上，还没有核对：{e}。把卡拔下来重新插一次，再运行一次同样的命令。") from None
    return Path(at)


def read(path: Path) -> bytes:
    """重新挂上以后，读到的就是卡上真正的内容，不是电脑记着的。"""
    return path.read_bytes()


def why(error: OSError) -> tuple[str, str] | None:
    """系统不让读写时，为什么、怎么办。说不准的给 None。"""
    if error.errno in (errno.EPERM, errno.EACCES):
        return "系统不允许", "文件在访达里锁定了就先解锁；没有锁定，就到“系统设置 → 隐私与安全 → 文件与文件夹”，让终端能访问“可移除的宗卷”"
    return None


def _short(folder: Path, home: str) -> str:
    """不写出用户名，贴到别处也没关系。"""
    return f"{home}/{folder.relative_to(Path.home())}" if Path.home() in folder.parents else str(folder)


def shown(folder: Path) -> str:
    return _short(folder, "~")


def opening(folder: Path) -> str:
    return f'打开它：open "{_short(folder, "$HOME")}"'


def lock(file, wait: bool) -> bool:
    """占住这个文件；别人占着又不等，就是 False。进程没了，系统会自己放开。"""
    try:
        fcntl.flock(file, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
    except BlockingIOError:
        return False
    return True
