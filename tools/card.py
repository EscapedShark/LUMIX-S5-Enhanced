"""把程序写到存储卡：先备份，再写入，最后推出再读回来、逐字节核对。这里只管步骤，跟系统打交道的在 mac.py 和 windows.py。

平常只改动 S5_MOD.BIN 一个文件；write_luts() 只改动 S5X_LUT.BIN。设置（S5X.TXT）、旧配置（S5_CC.CFG）和旧插件
（S5_MODS）都不碰，所以把备份里的 S5_MOD.BIN 和 S5X.TXT 一起拷回去就能退回原来的版本。wipe() 会先清空整张卡，不能恢复。
"""
from __future__ import annotations

import errno
import os
import shutil
import time
from contextlib import contextmanager, suppress
from pathlib import Path

from . import base as base_image, host, layout, lut, stock
from .disk import CardError, some
from .host import system

ROOT = Path(__file__).resolve().parent.parent
MEDIA = {"JPG", "JPEG", "HSP", "HIF", "HEIF", "HEIC", "AVIF", "WEBP", "PNG", "TIF", "TIFF", "MPO",
         "MP4", "MOV", "M4V", "MTS", "M2TS", "MXF", "AVI", "MPG", "MOD", "3GP", "WAV", "MP3",
         "MKV", "WEBM", "MPEG", "WMV", "FLV", "TS", "M2T", "VOB", "M4A", "AAC", "GIF", "BMP", "PSD", "CHK",      # CHK 是 Windows 修卡时找回来的
         "RW2", "RAW", "RWL", "DNG", "CR2", "CR3", "CRM", "NEF", "NRW", "NEV", "ARW", "SR2", "SRF", "RAF", "ORF", "PEF", "3FR", "FFF", "IIQ", "X3F", "SRW",
         "BRAW", "R3D", "GPR", "INSP", "INSV", "LRF", "LRV"}     # HSP 是 S5 的 HLG 照片；这张卡也许在别的相机里用过
BINS = {".Trashes": "废纸篓", "$RECYCLE.BIN": "回收站"}     # 在 Mac 上删的、在 Windows 上删的
FROM_SYSTEM = {*BINS, ".fseventsd", ".Spotlight-V100", ".TemporaryItems", ".DS_Store", "System Volume Information"}     # 插到电脑上时系统自己建的。卡会在两种电脑之间换着插
KEPT = (layout.PROGRAM_FILE, layout.SETTINGS_FILE, layout.SETTINGS_BACKUP, layout.OLD_SETTINGS_FILE, layout.LUT_FILE)
BASE_FILE, RESCUE_FILE = "S5___V30.bin", "MC801.upd"
FRESH = {layout.PROGRAM_FILE: "S5_MOD.NEW", layout.LUT_FILE: "S5X_LUT.NEW", BASE_FILE: "S5_BASE.NEW", RESCUE_FILE: "MC801.NEW"}     # 写好以前叫什么
BACKUP_ROOT = system.BACKUP_ROOT
CLOSE = "关掉它（名字认不出来的，多半是系统自己在看卡，等一会儿就好）"


def _failed(what: str, error: OSError, state: str, more: str = "") -> CardError:
    """系统说读写出错。要告诉用户三件事：哪一步出的错，卡上现在怎样，接下来怎么办。"""
    if error.errno == errno.ENOSPC:
        why, then = "卡满了", system.ROOM
    else:
        why, then = system.why(error) or (f"读写出错（{error.strerror or error}），可能是卡松了，或者拔掉了", f"先{system.EJECT}（已经看不到它就不用），把卡重新插一次")
    return CardError(f"{what}：{why}。{state}。{then}，再运行一次同样的命令。{more}")


PATIENCE = (.2, .5, 1, 2, None)         # Windows 上杀毒、缩略图、资源管理器常常还开着刚看过的，所以过一会儿再试，前后约四秒


def _patiently(do) -> None:
    """删掉、换掉一个文件。别人还开着就等一会儿再来，别的错不等。"""
    for wait in PATIENCE:
        try:
            do()
            return
        except (CardError, OSError) as e:
            why = e if isinstance(e, OSError) else e.__cause__
            if wait is None or not isinstance(why, OSError) or not system.in_use(why):
                raise
            time.sleep(wait)


def _things(volume: Path) -> list[Path]:
    return sorted(p for p in volume.iterdir() if p.name not in FROM_SYSTEM)


def _files(top: Path) -> list[Path]:
    """里面的全部文件。有读不了的文件夹就报错，不能当它是空的。"""
    def stop(error: OSError):
        raise error
    return [Path(folder, name) for folder, _, names in os.walk(top, onerror=stop) for name in names] if top.is_dir() else [top]


def _from_system(path: Path) -> bool:
    """系统自己放在各个文件夹里的小文件。"""
    return path.name.startswith("._") or path.name in (".DS_Store", "Thumbs.db", "desktop.ini")


def _mounted_cards() -> list[str]:
    """现在挂着的、像是相机用的卡。"""
    found = []
    for volume in system.mounted():
        with suppress(CardError, OSError):
            info = system.look(volume)
            if info:
                _accept(volume, info)
                found.append(str(volume))
    return found


def _check(volume: Path) -> dict:
    """确认这是相机用的卡，而不是别的磁盘。"""
    info = system.look(volume)
    if not info:
        cards = _mounted_cards()
        raise CardError(f"没有找到 {volume}，什么也没有写。" + (
            f"现在挂着的卡是 {'、'.join(map(system.quote, cards))}，{'再来一次，写到它上面' if host.IN_MENU else '请把命令里的卡名换成它'}。" if cards else
            f"现在没有挂着任何相机卡：可能没插好，也可能已经推出。把卡拔下来重新插一次，{system.SEEN}以后再试。"))
    _accept(volume, info)
    return info


def _accept(volume: Path, info: dict) -> None:
    if info.get("MountPoint") != str(volume):
        at = info.get("MountPoint")
        raise CardError(f"{volume} 不是一张已挂载的卡" + (f"，要写成 {system.quote(at)}" if at and at != "/" and os.path.samefile(at, volume) else ""))        # 大小写不对，系统也找得到
    if info.get("Internal", True) and not info.get("RemovableMediaOrExternalDevice"):
        raise CardError(f"{volume} 是电脑的内置磁盘")
    if info.get("FilesystemType") not in ("exfat", "msdos"):
        raise CardError(f"{volume} 的格式是 {info.get('FilesystemType')}，相机的卡应当是 exFAT 或 FAT32，什么也没有写。真是相机的卡，就先把要留的拷到电脑上，在相机里格式化，再运行一次同样的命令。")
    ours = {*KEPT, *FRESH, *FRESH.values(), "S5_MODS", "S5_AF", "S5X.OLD"}         # 最后一个是照我们说的改过名字的，见 windows.SET_ASIDE
    try:
        others = [p.name for p in _things(volume) if p.name not in ours and not _from_system(p)]
        if others and not (volume / "DCIM").is_dir():
            typed, wiped = ("", "") if host.IN_MENU else ("先看看卡名写错没有；", "；加了 --wipe 的，会把它们全部删掉，要留的先拷到电脑上")       # 菜单里不用打卡名，也没有清空
            raise CardError(f"{volume} 上没有 DCIM 文件夹，却有别的文件：{some(others)}。不像是相机用的卡，什么也没有写。{typed}真是相机的卡，就给它新建一个文件夹，名叫 DCIM，再运行一次同样的命令。平常写卡不动别的文件{wiped}。")
    except OSError as e:
        raise _failed(f"读不了 {volume}", e, "什么也没有写") from None


def ready(volume: Path) -> dict:
    """动手之前：是相机用的卡，写得进去，也推得出来。写完要推出再核对，所以有程序开着卡上的文件时，干脆不写。"""
    info = _check(volume)
    if not info.get("WritableVolume", True):
        raise CardError(f"{volume} 现在是只读的，什么也没有写。看看卡侧面的锁定开关，再拔下来重新插一次。")
    busy = system.busy(volume)
    if busy:
        raise CardError(f"{busy}，这样写完推不出来，没法核对，所以什么也没有写。{CLOSE}，再运行一次同样的命令。")
    return info


@contextmanager
def reread(volume: Path, info: dict, stuck: str = ""):
    """推出，再挂回来核对，交出现在的位置：这样读到的才是卡上真正的内容，不是电脑记着的。最后推出，推出了没有记在 info 里。"""
    device = info["DeviceNode"]
    try:
        system.unmount(volume, device)
    except CardError as e:
        who = system.users(volume)
        raise CardError(f"文件已经写进卡里，但卡推不出来，还没有核对：{who or e}。"
                        + (f"先别拔卡，{CLOSE}，" if who else f"{system.EJECT}，把卡重新插一次，") + "再运行一次同样的命令。") from None
    try:
        now = system.mount_again(volume, device)
        yield now
    except BaseException as e:
        with suppress(CardError):               # 要说的是前面那个错
            system.eject(volume, device)
        if isinstance(e, OSError):
            raise _failed("文件已经写进卡里，核对时却读不出来", e, "写得对不对还不知道") from None
        raise
    try:
        info["Ejected"] = system.eject(now, device)
    except CardError as e:
        who = system.users(now)
        raise CardError(f"文件写好了，也核对过了，只是卡推不出来：{who or e}。" + (f"{CLOSE}，" if who else "") + f"{system.EJECT}以后再拔卡。{stuck}") from None


def _cut_short(where, error: OSError) -> CardError:
    return _failed(f"清空到一半停下了，停在 {where}", error, "删掉的不能恢复，剩下的还在卡上")


def _unless_gone(_, path, error):
    """删掉一个文件时，macOS 会顺手删掉它的 ._ 附件，所以“已经不在”不算错。

    别的错当场就报成 CardError：还是 OSError 的话，新版 Python 的 rmtree 会接住，换成文件夹的名字再报一次。"""
    if not isinstance(error[1], FileNotFoundError):
        raise _cut_short(path, error[1]) from error[1]


def _remove(top: Path) -> None:
    """删掉一个文件，或者整个文件夹。"""
    _patiently(lambda: shutil.rmtree(top, onerror=_unless_gone) if top.is_dir() else top.unlink(missing_ok=True))


def wipe(volume: Path) -> list[str]:
    """删除卡上的全部文件，不能恢复。有照片或视频就拒绝：那种情况请先拷走，再在相机里格式化。

    DCIM 里不认识的文件也当作是拍的：名单总会漏掉几种格式，漏掉一种就会删掉照片。"""
    def in_dcim(path: Path) -> bool: return path.relative_to(volume).parts[0].upper() == "DCIM"
    ready(volume)
    who = system.users(volume)                  # Windows 上写卡不怕别人开着文件，清空怕：会删到一半停下
    if who:
        raise CardError(f"{who}，没有清空，一个文件都没有删。{CLOSE}，再运行一次同样的命令。")
    try:
        files = sorted(p for top in _things(volume) for p in _files(top))
        size = sum(p.lstat().st_size for p in files)
    except OSError as e:
        raise _failed(f"卡上的文件没有看全，{e.filename} 读不了", e, "没有清空，一个文件都没有删") from None
    media = [p.name for p in files if not _from_system(p) and (in_dcim(p) or p.suffix[1:].upper() in MEDIA)]
    if media:
        raise CardError(f"卡上有照片、视频，或者 DCIM 里不认识的文件：{some(media)}。没有清空，一个文件都没有删。要留的先拷到电脑上，再在相机里格式化。")
    try:
        for top in sorted(_things(volume), key=in_dcim):        # DCIM 留到最后：断在半路时，还认得出是相机的卡
            _remove(top)
        for wait in PATIENCE:                   # 资源管理器正停在那个文件夹里时，已经删掉了，也还要列出来一小会儿
            left = _things(volume)
            if not left or wait is None:
                break
            time.sleep(wait)
    except OSError as e:
        raise _cut_short(e.filename, e) from None
    if left:
        raise CardError(f"没有删干净，还剩 {some([p.name for p in left])}。{CLOSE}，再运行一次同样的命令。")
    return [f"已清空：删除 {len(files)} 个文件，共 {size:,} 字节", *_in_the_trash(volume)]


def _in_the_trash(volume: Path) -> list[str]:
    """在电脑上删过、废纸篓还没有清倒的文件，仍占着卡的空间。里面可能正是照片，所以只说一声，不删。"""
    out = []
    for bin, name in BINS.items():
        with suppress(OSError):                 # 没有废纸篓，或者系统不让看
            sizes = [p.lstat().st_size for p in _files(volume / bin) if not _from_system(p) and not p.name.startswith("$I")]     # Windows 每删一个，另记一个 $I 开头的说明
            if sizes:                           # 这种电脑只清得掉自己的那一个，另一种电脑留下的它看不见
                how = system.TRASH if bin == system.BIN else "先拷走要留的，再在相机里格式化"
                out.append(f"{name}里还有从这张卡删掉的 {len(sizes)} 个文件，共 {sum(sizes):,} 字节，仍占着卡的空间，没有动它们。要腾出来，{how}。")
    return out


# ---- 写入 ----

def _sweep(volume: Path) -> None:
    """删掉没写完的临时文件，和 macOS 附带的小文件（相机用不到）。删不掉就算了，下次写卡时再删。"""
    for name, fresh in FRESH.items():
        for junk in (fresh, f"._{fresh}", f"._{name}"):
            with suppress(OSError):
                (volume / junk).unlink()


def _check_room(volume: Path, files: dict[str, bytes]) -> None:
    """新的写好以前旧的不删，所以要放得下全部新文件。"""
    try:
        block, free = system.space(volume)
    except OSError as e:
        raise _failed("看不到卡上还剩多少空间", e, "什么也没有写") from None
    short = (sum(-(-len(data) // block) for data in files.values()) - free) * block
    if short > 0:
        raise CardError(f"卡上的空间不够，还差 {-(-short // 100_000) / 10:.1f} MB，什么也没有写。{system.ROOM}，再运行一次同样的命令。")


def _back_up(volume: Path, names: tuple, files: dict[str, bytes]) -> list[str]:
    """把卡上的这几个文件存一份到电脑上。没有存好就不写卡。

    和要写的 files 一样的不存：那不是上一版，多半是刚才没有核对完，又来了一次。存下来就成了日期最新的一份，想退回时会拿错。"""
    kept = {}
    for name in names:
        try:
            if (volume / name).is_file():
                kept[name] = (volume / name).read_bytes()
        except OSError as e:
            raise _failed(f"卡上的 {name} 读不出来，没法备份", e, "什么也没有写", f"一直读不出来，就{system.SET_ASIDE}，或者换一张卡。") from None
    same = [name for name in kept if kept[name] == files.get(name)]
    out = [f"卡上的 {'、'.join(same)} 已经和要写的一样，没有再备份。" + (f"以前备份过的在 {system.shown(BACKUP_ROOT)}" if BACKUP_ROOT.is_dir() else "")] if same else []
    for name in same:
        del kept[name]
    if not kept:
        return out
    try:
        BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
        while (folder := BACKUP_ROOT / time.strftime("%Y%m%d-%H%M%S")).exists():       # 同一秒里还备份过一张卡：一份都不能盖掉
            time.sleep(0.1)
        folder.mkdir()
        try:
            for name, data in kept.items():
                (folder / name).write_bytes(data)
                if (folder / name).read_bytes() != data:
                    raise OSError(errno.EIO, f"{name} 存下来的和卡上的不一样")
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)   # 只存了一半的，以后会被当成一份完整的
            raise
    except OSError as e:
        raise CardError(f"备份存不到电脑上的 {system.shown(BACKUP_ROOT)}：{e.strerror or e}。卡没有改动。看看电脑的磁盘是不是满了，那个文件夹能不能写，再运行一次同样的命令。") from None
    return [*out, *(f"已备份 {name}：{len(data):,} 字节，SHA-256 {stock.sha256(data)[:16]}…" for name, data in kept.items()),
            f"备份位置：{system.shown(folder)}", system.opening(folder)]


def _store(volume: Path, files: dict[str, bytes]) -> None:
    """全部写成临时名、落盘、读回来一样，才改成相机认得的名字：写到一半出错，旧文件都还在。"""
    old, done = [name for name in files if os.path.isfile(volume / name)], []
    try:
        for name, data in files.items():
            with open(volume / FRESH[name], "w+b") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
                f.seek(0)
                if f.read() != data:
                    raise OSError(errno.EIO, "读回来和写进去的不一样")
    except OSError as e:
        raise _failed("写到一半停下了", e, f"卡上原来的 {'、'.join(old)} 没有动" if old else "卡上别的文件没有动") from None
    try:
        for name in files:
            _patiently(lambda: os.replace(volume / FRESH[name], volume / name))
            done.append(name)
    except OSError as e:
        left = [name for name in files if name not in done]
        there = all(os.path.isfile(volume / name) for name in left)
        what, state = "写到最后一步停下了", (f"{'、'.join(done)} 已经换成新的，" if done else "") + f"{'、'.join(left)} 没有换成" + ("，原来的还在" if there else "")
        who = system.users(volume) if system.in_use(e) else ""          # 说得出是谁开着，就不用叫人去猜
        raise (CardError(f"{what}：{who}。{state}。{CLOSE}，再运行一次同样的命令。") if who else _failed(what, e, state)) from None


def put(volume: Path, files: dict[str, bytes], backup: tuple = (), stuck: str = "") -> tuple[list[str], dict]:
    """换掉卡上的几个文件：先备份 backup 里列出的，写入，推出以后再读回来、逐字节核对，最后推出。返回要告诉用户的话，和这张卡的信息。

    stuck：只差最后推不出来时，还要多说的一句。"""
    info = ready(volume)
    _sweep(volume)
    _check_room(volume, files)
    saved = _back_up(volume, backup, files)
    out = [f"卡：{info.get('VolumeName') or volume}，{'FAT32' if info['FilesystemType'] == 'msdos' else 'exFAT'}，{info['TotalSize'] / 1e9:.0f} GB", *saved]
    try:
        try:
            _store(volume, files)
        finally:
            _sweep(volume)
        with reread(volume, info, stuck) as now:
            for name, data in files.items():
                if system.read(now / name) != data:
                    raise CardError(f"核对失败：卡上的 {name} 与电脑上的不同。先别装回相机。把卡拔下来重新插一次，再运行一次同样的命令；还是核对失败，就换一张卡。")
                out.append(f"已写入并核对 {name}：{len(data):,} 字节，SHA-256 {stock.sha256(data)[:16]}…")
    except CardError as e:                      # 不管停在哪一步，都要说出上一版存在哪里
        raise CardError("\n".join([str(e), *saved])) from None
    return out, info


def out_now(info: dict, what: str = "卡") -> str:
    """最后一句的开头。系统不让我们弹出时，请用户自己来：文件已经核对过，不算没有做成。"""
    return f"{what}已推出。" if info["Ejected"] else f"{what}写好了，还没有弹出：拔卡以前，先{system.EJECT}。"


def _replace(volume: Path, name: str, data: bytes, backup: tuple, then: str) -> list[str]:
    """换一个文件。then：装回相机以后怎么做，只差最后推不出来时也要说。"""
    lines, info = put(volume, {name: data}, backup, then)
    return [*lines, out_now(info) + then]


def write(volume: Path, backup_first: bool = True) -> list[str]:
    program = (ROOT / "build/card" / layout.PROGRAM_FILE).read_bytes()
    save = "把它插进原来那张卡的卡槽，取电池以前先在“本机”页按一次“保存设置”"      # 相机里还是 1.0.0 时，只写载入程序的那个卡槽：插在另一个里，按了也没有存到这张上
    if not any(os.path.isfile(volume / name) for name in (layout.SETTINGS_FILE, layout.SETTINGS_BACKUP, layout.OLD_SETTINGS_FILE)):
        more = f"这张卡上没有设置文件：相机里调过设置的话，{save}，不然可能全部回到默认。"
    elif not os.path.isfile(volume / layout.PROGRAM_FILE):      # 格式化过又存过设置的，或者以前用过的卡
        more = f"这张卡上原来没有程序，设置文件可能是以前的：要留着相机里现在的设置，{save}。"
    else:
        more = ""
    return _replace(volume, layout.PROGRAM_FILE, program, KEPT if backup_first else (), "装回相机后，要取一次电池，新程序才会载入。" + more)


# ---- 自定义 LUT ----

def cubes(path: Path) -> list[Path]:
    """文件夹里的全部 LUT；给的就是文件，就是它自己。"""
    return sorted(p for p in path.iterdir() if p.suffix.lower() == ".cube" and not p.name.startswith("._")) if path.is_dir() else [path]


def convert_luts(paths: list[Path], for_vlog: bool | None = None) -> tuple[bytes, list[str]]:
    """把 .cube 文件（或装着它们的文件夹）换算成相机用的一个文件。for_vlog 为 None 时看文件名和标题。"""
    files = []
    for path in paths:
        found = cubes(path)
        if not found:
            raise CardError(f"{path} 里没有 .cube 文件")
        files += found
    if len(files) > layout.CARD_LUTS:
        raise CardError(f"最多放 {layout.CARD_LUTS} 个 LUT，现在有 {len(files)} 个")
    made, out = [], []
    for n, path in enumerate(files, 1):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            meant = lut.made_for(path.stem, text)
            vlog = meant == "V-Log" if for_vlog is None else for_vlog
            one = lut.convert(text, vlog)
        except FileNotFoundError:
            raise CardError(f"没有找到 {path}" + ("" if path.is_absolute() else f"。{system.WHERE}")) from None
        except OSError as e:
            raise CardError(f"读不了 {path}：{e.strerror}") from None
        except lut.LutError as e:
            raise CardError(f"{path.name}：{e}") from None
        name, lost = lut.display_name(path.stem)
        made.append((name, one))
        rms, most = (max(t.error[k] for t in one.tables) for k in (0, 1))
        out.append(f"卡上 {n}  {name}  ←  {path.name}\n"
                   f"       {'只在 V-Log 格调下生效' if vlog else '用于 V-Log 和 HLG 以外的格调'}；与原 LUT 的误差：平均 {rms:.1f} 级，95% 的颜色不超过 {most:.0f} 级（满幅 255）"
                   + ("\n       注意：它像是给 HLG 画面做的。相机在 HLG 格调下不套 LUT，在别的格调下颜色会不对" if meant.upper() == "HLG" else
                      f"\n       注意：它像是给 {meant} 画面做的，S5 拍不出那种画面，颜色会不对" if meant not in ("", "V-Log") else "")
                   + (f"\n       菜单的字库里没有“{lost}”，已略去。想看到完整的名称，请把文件改成英文名" if lost else ""))
    return lut.card_file(made), out


def write_luts(volume: Path, data: bytes) -> list[str]:
    bare = not os.path.isfile(volume / layout.PROGRAM_FILE)
    return _replace(volume, layout.LUT_FILE, data, (layout.LUT_FILE,), "装回相机，在菜单“本机 → 重新读取设置”按一下" + ("" if bare else "，或者取一次电池")
                    + "，就能在菜单的“色彩”页选到；要套用，还得打开那一页的“LUT 开关”。"
                    + (f"这张卡上没有 S5_MOD.BIN。另一张卡上也没有的话，取一次电池，相机就回到原厂行为，所以先{host.way_to_write()} 给它写上程序。" if bare else ""))


def write_install(volume: Path, backup_first: bool = True, *,
                  base_path: Path | None = None,
                  program_path: Path | None = None,
                  expected_base_sha256: str | None = None) -> tuple[list[str], dict]:
    """为原厂新机写安装卡：增强底座和程序，随后核对两份文件。

    这是首次安装专用入口，不写设置、不动照片。日常升级仍走 ``write()``，
    不会带上底座。底座按固定哈希检查，防止把别的镜像当成安装包写进去。
    """
    files = {layout.PROGRAM_FILE: (program_path or ROOT / "build/card" / layout.PROGRAM_FILE).read_bytes(),
             BASE_FILE: (base_path or ROOT / "build/base" / BASE_FILE).read_bytes()}
    if stock.sha256(files[BASE_FILE]) != (expected_base_sha256 or base_image.PINNED[BASE_FILE]):
        raise CardError("底座文件与固定哈希不符，拒绝写入安装卡")
    out, info = put(volume, files, (*KEPT, BASE_FILE) if backup_first else (), "然后重新插上，再运行一次同样的命令，解锁时才认这张卡。")
    out.append(out_now(info, "安装卡") + "卡里已有的 S5X.TXT 和照片没有改动。")
    return out, {
        "volume": str(volume),
        "volume_uuid": info.get("VolumeUUID", ""),
        "hashes": {name: stock.sha256(data) for name, data in files.items()},
        "sizes": {name: len(data) for name, data in files.items()},
    }
