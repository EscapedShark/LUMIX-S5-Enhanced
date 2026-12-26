"""Windows 上跟存储卡打交道的部分，和 mac.py 做同样的几件事。

只用系统自带的接口（kernel32，和查“谁开着文件”的 Restart Manager），不用另装东西，也不用管理员身份。
和 macOS 不同的一点：有程序开着卡上的文件，也照样能写、能核对，因为读的时候绕过系统的缓存；只是最后弹不出来。
"""
from __future__ import annotations

import ctypes
import errno
import mmap
import os
import re
import struct
import sys
import time
from contextlib import contextmanager, suppress
from functools import lru_cache
from itertools import islice
from pathlib import Path

from .disk import CardError

S5, CARD = ".\\s5" if getattr(sys, "frozen", False) else ".\\s5.cmd", "E:"      # PowerShell 里也认得的写法
SPACES = "名字里有空格的话，要用英文的双引号括起来，例如 \"D:\\My LUT\"。"
EJECT = "在资源管理器里右键它的盘符，选“弹出”"
SEEN = "在资源管理器里看到它的盘符"
ROOM = "腾出一些空间"
WHERE = f"没有写全路径的，是在{'现在这个' if getattr(sys, 'frozen', False) else ' s5.cmd 所在的'}文件夹里找；把文件拖进这个窗口，就是全路径"
SET_ASIDE = "在资源管理器里给它改个名字（例如 S5X.OLD），别删：从卡上删掉的找不回来"
BIN, TRASH = "$RECYCLE.BIN", "插着卡时清空回收站，或者在相机里格式化"
HOME = "%USERPROFILE%"                  # 屏幕上怎么写家目录：粘贴到资源管理器的地址栏也认得
SET_UP = "  py -3.14 -m venv .venv\n  .venv\\Scripts\\pip install -r requirements.txt"
BACKUP_ROOT = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "S5 Enhanced/card-backup"

READ, WRITE = 0x80000000, 0x40000000
SHARE_ALL, EXISTING, NOT_CACHED = 7, 3, 0x20000000
NOWHERE = ctypes.c_void_p(-1).value     # 打不开时得到的句柄
LOCK, DISMOUNT = 0x00090018, 0x00090020                         # FSCTL_LOCK_VOLUME、FSCTL_DISMOUNT_VOLUME
IS_WRITABLE, ABOUT_DEVICE = 0x00070024, 0x002D1400              # IOCTL_DISK_IS_WRITABLE、IOCTL_STORAGE_QUERY_PROPERTY
LET_GO, EJECT_MEDIA = 0x002D4804, 0x002D4808                    # IOCTL_STORAGE_MEDIA_REMOVAL、IOCTL_STORAGE_EJECT_MEDIA
UNKNOWN, NO_ROOT, REMOVABLE, FIXED = range(4)                   # GetDriveType
OUTSIDE = {4, 7, 12, 13, 14, 15}                                # 接在外面的总线：1394、USB、SD、MMC，还有自己挂上的虚拟磁盘（macOS 的磁盘映像也这样算）
ACCESS_DENIED, WRITE_PROTECTED, NOT_READY, SHARING, LOCKED, DISK_FULL = 5, 19, 21, 32, 33, 112
READ_ONLY = {80, 183}                                           # FAT 上要换掉的那个文件设成了只读时，系统说的是“已经存在”
GONE = {2, 3, 15, NOT_READY, 31, 55, 433, 1167}                 # 没有这个盘、没有插卡、设备拔掉了
UNREADABLE = {1005, 1392, 1393}                                 # 文件系统坏了，或者没有格式化过
IN_USE = {ACCESS_DENIED, SHARING, LOCKED, 145}                  # 删的时候别人还开着；145 是文件夹里刚删的文件，别人还没有放开


@lru_cache(maxsize=1)
def _kernel():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    text, number, handle, yes = ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int
    for name, result, *args in (
            ("GetLogicalDrives", number), ("GetDriveTypeW", number, text), ("SetErrorMode", number, number), ("GetConsoleOutputCP", number),
            ("GetVolumeInformationW", yes, text, handle, number, handle, handle, handle, handle, number),
            ("GetDiskFreeSpaceW", yes, text, handle, handle, handle, handle),
            ("CreateFileW", handle, text, number, number, handle, number, number, handle),
            ("DeviceIoControl", yes, handle, number, handle, number, handle, number, handle, handle),
            ("ReadFile", yes, handle, handle, number, handle, handle), ("GetFileSizeEx", yes, handle, handle),
            ("FlushFileBuffers", yes, handle), ("CloseHandle", yes, handle)):
        f = getattr(k, name)
        f.restype, f.argtypes = result, args
    k.SetErrorMode(1)                   # 读卡器里没有卡时，别弹出“请插入磁盘”
    return k


if os.name == "nt":                     # 上面那一句要赶在第一次碰卡以前
    _kernel()


def encoding() -> str:
    """不是写到窗口里时用哪种编码。PowerShell 和 more 照窗口的代码页来读：中文 Windows 是 936，就照它的；别的写不出中文，用 utf-8。"""
    return "cp936" if _kernel().GetConsoleOutputCP() in (936, 54936) else "utf-8"


def _done(ok) -> None:
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())


@contextmanager
def _open(name: str, access: int = 0, flags: int = 0):
    k = _kernel()
    h = k.CreateFileW(name, access, SHARE_ALL, None, EXISTING, flags, None)
    _done(h not in (None, NOWHERE))
    try:
        yield h
    finally:
        k.CloseHandle(h)


def _ask(h, what: int, send: bytes = b"", room: int = 0) -> bytes:
    """DeviceIoControl：给设备一个命令，拿回它的回答。"""
    back, got = ctypes.create_string_buffer(room or 1), ctypes.c_uint32(0)
    _done(_kernel().DeviceIoControl(h, what, send or None, len(send), back if room else None, room, ctypes.byref(got), None))
    return back.raw[:got.value]


def _letter(volume) -> str:
    """整个盘的盘符，例如 E。盘里面的文件夹、别的路径都是空的。"""
    found = re.fullmatch(r"([A-Za-z]):[\\/]*", str(volume))
    return found[1].upper() if found else ""


def volume(text: str) -> Path:
    """E:、e:\\、E 都是 E 盘。Path("E:") 不行：那是“E 盘上现在的文件夹”。"""
    if re.fullmatch("[A-Za-z]", text) and not os.path.exists(text):
        text += ":"
    return Path(f"{_letter(text)}:\\") if _letter(text) else Path(text)


def quote(path) -> str:
    return f"{_letter(path)}:" if _letter(path) else f'"{path}"' if " " in str(path) else str(path)


def _about(letter: str) -> tuple[str, str]:
    """（卷名，文件系统）。"""
    name, kind = ctypes.create_unicode_buffer(261), ctypes.create_unicode_buffer(261)
    _done(_kernel().GetVolumeInformationW(f"{letter}:\\", name, 261, None, None, None, kind, 261))
    return name.value, kind.value


def _clusters(letter: str) -> tuple[int, int, int]:
    """（一簇多少字节，空着几簇，一共几簇）。"""
    sectors, size, free, total = (ctypes.c_uint32(0) for _ in range(4))
    _done(_kernel().GetDiskFreeSpaceW(f"{letter}:\\", *map(ctypes.byref, (sectors, size, free, total))))
    return sectors.value * size.value, free.value, total.value


def _bus(letter: str) -> int:
    """这个盘接在什么总线上，问不出来是 0。"""
    with suppress(OSError), _open(rf"\\.\{letter}:") as h:
        about = _ask(h, ABOUT_DEVICE, bytes(12), 1024)
        if len(about) >= 32:
            return struct.unpack_from("<I", about, 28)[0]
    return 0


def _writable(letter: str) -> bool:
    try:
        with _open(rf"\\.\{letter}:") as h:
            _ask(h, IS_WRITABLE)
    except OSError as e:
        return e.winerror != WRITE_PROTECTED
    return True


def look(volume: Path) -> dict:
    """系统怎么说这张卡，写法和 diskutil 的一样，card.py 两边通用。没有这个盘、没有插卡时是空的。"""
    letter = _letter(volume)
    if not letter:
        raise CardError(f"{volume} 不是一张卡，什么也没有写。只写到盘符为止，例如 {quote(Path(volume.anchor)) if _letter(volume.anchor) else CARD}")
    kind = _kernel().GetDriveTypeW(f"{letter}:\\")
    if kind in (UNKNOWN, NO_ROOT):
        return {}
    info = {"MountPoint": str(volume), "DeviceNode": f"{letter}:", "Internal": True,
            "RemovableMediaOrExternalDevice": kind == REMOVABLE or kind == FIXED and _bus(letter) in OUTSIDE}
    if not info["RemovableMediaOrExternalDevice"]:      # 不会是卡，不用再问：断开的网络盘要等几十秒才回答
        return info
    try:
        info["VolumeName"], system = _about(letter)
        size, _, count = _clusters(letter)
    except OSError as e:
        if e.winerror in GONE:
            return {}
        if e.winerror in UNREADABLE:        # 照片可能都还在，只是这台电脑读不出来：不能一上来就叫人格式化
            raise CardError(f"这台电脑读不出 {quote(volume)} 里的东西，什么也没有写。可能是卡上的文件系统坏了，也可能从来没有格式化过。上面有要紧的照片，就先别格式化：放回相机看看，"
                            "或者换个读卡器、换台电脑试试。没有要留的，就在相机里格式化，再运行一次同样的命令。") from None
        raise CardError(f"读不了 {quote(volume)}（{e.strerror}），什么也没有写。{EJECT}，把卡重新插一次，再运行一次同样的命令。") from None
    return {**info, "FilesystemType": {"FAT32": "msdos", "FAT": "msdos", "EXFAT": "exfat"}.get(system.upper(), system),
            "TotalSize": size * count, "WritableVolume": _writable(letter)}


def mounted() -> list[Path]:
    """现在有盘符的每一个盘。"""
    drives = _kernel().GetLogicalDrives()
    return [Path(f"{chr(65 + i)}:\\") for i in range(26) if drives >> i & 1]


def space(volume: Path) -> tuple[int, int]:
    """（一簇多少字节，还空着几簇）。"""
    return _clusters(_letter(volume))[:2]


# ---- 谁开着卡上的文件 ----

class _Program(ctypes.Structure):       # RM_PROCESS_INFO
    _fields_ = [("process", ctypes.c_uint32 * 3), ("name", ctypes.c_wchar * 256), ("service", ctypes.c_wchar * 64), ("rest", ctypes.c_uint32 * 4)]


def users(volume: Path) -> str:
    """谁开着卡上的文件，例如“照片 开着卡上的文件”。只在弹不出来、要清空时才问；问不出来就是空的。"""
    files = [str(Path(folder, name)) for folder, _, names in islice(os.walk(volume), 500) for name in names][:5000]
    if not files:
        return ""
    r, session, key = ctypes.WinDLL("rstrtmgr"), ctypes.c_uint32(0), ctypes.create_unicode_buffer(33)
    if r.RmStartSession(ctypes.byref(session), 0, key):
        return ""
    try:
        programs, need, got, reason = (_Program * 32)(), ctypes.c_uint32(0), ctypes.c_uint32(32), ctypes.c_uint32(0)
        if (r.RmRegisterResources(session, len(files), (ctypes.c_wchar_p * len(files))(*files), 0, None, 0, None)
                or r.RmGetList(session, ctypes.byref(need), ctypes.byref(got), programs, ctypes.byref(reason))):
            return ""
        names = dict.fromkeys(p.name for p in programs[:got.value] if p.name)
        return "、".join(names) + " 开着卡上的文件" if names else ""
    finally:
        r.RmEndSession(session)


def in_use(error: OSError) -> bool:
    """删不掉，是不是因为别人还开着：等一会儿多半就好。"""
    return getattr(error, "winerror", None) in IN_USE


def busy(volume: Path) -> str:
    """现在就不该写的理由。这里没有：读回来核对不靠推出，见文件开头。"""
    return ""


# ---- 推出、读回来 ----

def _alone(h) -> bool:
    """把卷锁住：只有没有别的程序开着它时才成。刚写完时杀毒、索引常常会来看一眼，所以多试几次，前后约三秒。"""
    for wait in (0, .1, .2, .3, .5, .8, 1.2):
        time.sleep(wait)
        with suppress(OSError):
            _ask(h, LOCK)
            return True
    return False


def unmount(volume: Path, device: str) -> None:
    """让系统把写的都落到卡上，再忘掉它记着的，下一次就重新从卡上读。做不到也不要紧：read() 本来就绕过缓存。"""
    with suppress(OSError), _open(rf"\\.\{device}", READ | WRITE) as h:
        _kernel().FlushFileBuffers(h)
        if _alone(h):
            _ask(h, DISMOUNT)


def mount_again(volume: Path, device: str) -> Path:
    """卸下来的卷，用到时系统会自己再挂上，盘符不变。"""
    return volume


def read(path: Path) -> bytes:
    """绕过系统的缓存，读卡上真正的内容。这样读，每次的长度和放的位置都要对齐，所以用整页的内存。"""
    k, step, size, got, out = _kernel(), 1 << 20, ctypes.c_int64(0), ctypes.c_uint32(0), bytearray()
    page = mmap.mmap(-1, step)
    with _open(str(path), READ, NOT_CACHED) as h:
        _done(k.GetFileSizeEx(h, ctypes.byref(size)))
        while len(out) < size.value:
            _done(k.ReadFile(h, ctypes.addressof(ctypes.c_char.from_buffer(page)), step, ctypes.byref(got), None))
            if not got.value:
                break
            out += page[:got.value]
    return bytes(out)


def eject(volume: Path, device: str) -> bool:
    """弹出，之后就可以拔。有的读卡器不会弹出，卸下来就行：没有写了一半的东西留在外面。系统不许我们动这个盘时是 False，请用户自己弹出。"""
    try:
        with _open(rf"\\.\{device}", READ | WRITE) as h:
            if not _alone(h):
                raise CardError("还有程序在用它")
            _ask(h, DISMOUNT)
            with suppress(OSError):
                _ask(h, LET_GO, b"\0")
                _ask(h, EJECT_MEDIA)
    except OSError as e:
        if e.winerror == ACCESS_DENIED:
            return False
        raise CardError(f"系统说：{e.strerror}") from None
    return True


# ---- 出错时怎么说 ----

def _code(error: OSError) -> int:
    """系统的错误号。经过 C 运行库的只剩一个“不允许”，写保护、卡拔掉了、别人开着都是它，要自己看一眼是哪一种。"""
    if getattr(error, "winerror", None):
        return error.winerror
    letter = _letter(Path(str(error.filename or "")).anchor)
    if error.errno != errno.EACCES or not letter:
        return 0
    try:
        _about(letter)
    except OSError as e:
        return e.winerror
    if not _writable(letter):
        return WRITE_PROTECTED
    try:
        with _open(str(error.filename), READ):
            return ACCESS_DENIED
    except OSError as e:
        return e.winerror if e.winerror in (SHARING, LOCKED) else ACCESS_DENIED


def why(error: OSError) -> tuple[str, str] | None:
    """系统不让读写时，为什么、怎么办。说不准的给 None。"""
    code = _code(error)
    if code == DISK_FULL:
        return "卡满了", ROOM
    if code == WRITE_PROTECTED:
        return "卡是写保护的", "看看卡侧面的锁定开关，再拔下来重新插一次"
    if code in (SHARING, LOCKED):
        return "有别的程序正开着它", "关掉那个程序"
    if code == ACCESS_DENIED or code in READ_ONLY:
        return "系统不允许", "文件设成了只读的话，右键它 → 属性，去掉“只读”；不是的话，看看是不是别的程序正开着它，或者杀毒软件拦住了"
    return None


def _short(folder: Path) -> str:
    """不写出用户名，贴到别处也没关系。微软商店里的 Python 会把写进 AppData 的悄悄放到别处，所以要写出真正的位置。"""
    folder = Path(os.path.realpath(folder))
    for place, name in ((os.environ.get("LOCALAPPDATA"), "%LOCALAPPDATA%"), (Path.home(), HOME)):
        for start in (Path(place), Path(os.path.realpath(place))) if place else ():     # 先照原样比：那个 Python 眼里，连 AppData 本身都可能指到别处
            if start in folder.parents:
                return f"{name}\\{folder.relative_to(start)}"
    return str(folder)


def shown(folder: Path) -> str:
    return _short(folder)


def opening(folder: Path) -> str:
    return "打开它：把上面这个位置粘贴到资源管理器的地址栏，按回车"


def lock(file, wait: bool) -> bool:
    """占住这个文件；别人占着又不等，就是 False。进程没了，系统会自己放开。"""
    import msvcrt
    while True:
        file.seek(0)
        with suppress(OSError):
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        if not wait:
            return False
        time.sleep(0.2)
