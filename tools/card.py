"""把程序写到存储卡：先备份，再写入，最后以只读方式重新挂载、逐字节核对。

平常只改动 S5_MOD.BIN 一个文件；write_luts() 只改动 S5X_LUT.BIN。设置（S5X.TXT）、旧配置（S5_CC.CFG）和旧插件
（S5_MODS）都不碰，所以把备份里的 S5_MOD.BIN 和 S5X.TXT 一起拷回去就能退回原来的版本。wipe() 会先清空整张卡，不能恢复。
"""
from __future__ import annotations

import hashlib
import os
import plistlib
import shutil
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from . import base as base_image, layout, lut, stock

ROOT = Path(__file__).resolve().parent.parent
MEDIA = {"JPG", "JPEG", "HIF", "HEIF", "HEIC", "AVIF", "PNG", "TIF", "TIFF", "MPO", "MP4", "MOV", "M4V", "MTS", "M2TS", "MXF", "AVI", "WAV", "MP3",
         "RW2", "RAW", "RWL", "DNG", "CR2", "CR3", "CRM", "NEF", "NRW", "NEV", "ARW", "SR2", "SRF", "RAF", "ORF", "PEF", "3FR", "FFF", "IIQ", "X3F",
         "BRAW", "R3D", "GPR", "INSP", "INSV", "LRF", "LRV"}     # 这张卡也许在别的相机里用过
FROM_MAC = {".fseventsd", ".Spotlight-V100", ".Trashes", ".TemporaryItems", ".DS_Store"}     # macOS 挂载时自己建的
KEPT = (layout.PROGRAM_FILE, layout.SETTINGS_FILE, layout.SETTINGS_BACKUP, layout.OLD_SETTINGS_FILE, layout.LUT_FILE)
BASE_FILE = "S5___V30.bin"
BACKUP_ROOT = ROOT / "build/card-backup"
VOLUMES = Path("/Volumes")


class CardError(RuntimeError):
    pass


def _disk(*args) -> bytes:
    r = subprocess.run(["diskutil", *map(str, args)], capture_output=True)
    if r.returncode:
        raise CardError(f"diskutil {args[0]} 失败：{(r.stderr or r.stdout).decode().strip()}")
    return r.stdout


def _things(volume: Path) -> list[Path]:
    return sorted(p for p in volume.iterdir() if p.name not in FROM_MAC)


def _mounted_cards() -> list[str]:
    """现在挂着的、像是相机用的卡。"""
    found = []
    for volume in sorted(p for p in VOLUMES.iterdir() if p.is_dir() and not p.is_symlink()):
        try:
            _check(volume)
        except (CardError, OSError):
            continue
        found.append(str(volume))
    return found


def _check(volume: Path) -> dict:
    """确认这是相机用的卡，而不是别的磁盘。"""
    if not volume.is_dir():
        cards = _mounted_cards()
        raise CardError(f"没有找到 {volume}，什么也没有写。" + (
            f"现在挂着的卡是 {'、'.join(cards)}，请把命令里的卡名换成它。" if cards else
            "现在没有挂着任何相机卡：可能没插好，也可能已经推出。把卡拔下来重新插一次，在访达里看到它以后再试。"))
    info = plistlib.loads(_disk("info", "-plist", volume))
    if info.get("MountPoint") != str(volume):
        raise CardError(f"{volume} 不是一张已挂载的卡")
    if info.get("Internal", True) and not info.get("RemovableMediaOrExternalDevice"):
        raise CardError(f"{volume} 是电脑的内置磁盘")
    if info.get("FilesystemType") not in ("exfat", "msdos"):
        raise CardError(f"{volume} 的格式是 {info.get('FilesystemType')}，相机的卡应当是 exFAT 或 FAT32")
    ours = {*KEPT, BASE_FILE, "S5_MODS", "S5_AF"}
    if not (volume / "DCIM").is_dir() and any(p.name not in ours and not p.name.startswith("._") for p in _things(volume)):
        raise CardError(f"{volume} 上没有 DCIM 文件夹，却有别的文件，不像是相机用的卡")
    return info


def _users(volume: Path) -> str:
    """谁开着卡上的文件，例如“QuickTime Player 开着卡上的 P1023974.MOV”。这时候卡推不出来。没有就是空的。"""
    r = subprocess.run(["lsof", "+c", "0", "-F", "cn", "+f", "--", str(volume)], capture_output=True, text=True, errors="replace")
    found: dict[str, list[str]] = {}
    for line in r.stdout.splitlines():          # 每个程序一行 c 名字，接着它开着的每个文件一行 n 路径
        if line.startswith("c"):
            files = found.setdefault(line[1:], [])
        elif line.startswith("n") and Path(line[1:]).name not in files:
            files.append(Path(line[1:]).name)
    return "，".join(f"{name} 开着卡上的 {'、'.join(files[:3])}{f' 等 {len(files)} 个文件' if len(files) > 3 else ''}" for name, files in found.items() if files)


def ready(volume: Path) -> dict:
    """动手之前：是相机用的卡，写得进去，也推得出来。写完要推出再核对，所以有程序开着卡上的文件时，干脆不写。"""
    info = _check(volume)
    if not info.get("WritableVolume", True):
        raise CardError(f"{volume} 现在是只读的，什么也没有写。看看卡侧面的锁定开关，再拔下来重新插一次。")
    busy = _users(volume)
    if busy:
        raise CardError(f"{busy}，这样写完推不出来，没法核对，所以什么也没有写。关掉它，再运行一次同样的命令。")
    return info


@contextmanager
def reread(volume: Path, device: str):
    """推出，再以只读方式挂回来核对：这样读到的才是卡上真正的内容，不是电脑记着的。最后推出。"""
    def why(error: CardError) -> str:
        return _users(volume) or str(error)
    try:
        _disk("unmount", device)
    except CardError as e:
        raise CardError(f"文件已经写进卡里，但卡推不出来，还没有核对：{why(e)}。先别拔卡，关掉它，再运行一次同样的命令。") from None
    _disk("mount", "readOnly", device)
    try:
        yield
    except BaseException:
        try:
            _disk("unmount", device)
        except CardError:
            pass                                # 要说的是前面那个错
        raise
    try:
        _disk("unmount", device)
    except CardError as e:
        raise CardError(f"文件写好了，也核对过了，只是卡推不出来：{why(e)}。关掉它，在访达里推出以后再拔卡。") from None


def _unless_gone(_, path, error):
    if not isinstance(error[1], FileNotFoundError):
        raise CardError(f"删不掉 {path}：{error[1]}")


def wipe(volume: Path) -> list[str]:
    """删除卡上的全部文件，不能恢复。有照片或视频就拒绝：那种情况请先拷走，再在相机里格式化。"""
    ready(volume)
    files = [p for top in _things(volume) for p in ([top] if top.is_file() else top.rglob("*")) if p.is_file()]
    media = [p for p in files if p.suffix[1:].upper() in MEDIA and not p.name.startswith("._")]
    if media:
        raise CardError(f"卡上有 {len(media)} 个照片或视频文件，没有清空")
    size = sum(p.stat().st_size for p in files)
    for top in _things(volume):         # 删掉一个文件时，macOS 会顺手删掉它的 ._ 附件，所以“已经不在”不算错
        if top.is_dir():
            shutil.rmtree(top, onerror=_unless_gone)
        else:
            top.unlink(missing_ok=True)
    left = _things(volume)
    if left:
        raise CardError(f"没有删干净，还剩 {', '.join(p.name for p in left)}")
    return [f"已清空：删除 {len(files)} 个文件，共 {size:,} 字节"]


def _replace(volume: Path, name: str, data: bytes, backup: tuple) -> list[str]:
    """换掉卡上的一个文件：先备份 backup 里列出的，写入，再以只读方式重新挂载、逐字节核对，最后推出。"""
    info = ready(volume)
    out = [f"卡：{info.get('VolumeName') or volume}，{info['FilesystemType']}，{info['TotalSize'] / 1e9:.0f} GB"]
    out += _back_up(volume, backup)
    target, fresh = volume / name, volume / f"{Path(name).stem}.NEW"
    with open(fresh, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(fresh, target)
    for junk in (volume / f"._{name}", volume / f"._{fresh.name}"):     # macOS 附带的小文件，相机用不到
        if junk.is_file():
            junk.unlink()

    with reread(volume, info["DeviceNode"]):
        if target.read_bytes() != data:
            raise CardError("核对失败：卡上的文件与电脑上的不同")
        out.append(f"已写入并核对 {name}：{len(data):,} 字节，SHA-256 {stock.sha256(data)[:16]}…")
    return out


def _back_up(volume: Path, names: tuple) -> list[str]:
    out, backup = [], BACKUP_ROOT / time.strftime("%Y%m%d-%H%M%S")
    for name in names:
        if (volume / name).is_file():
            data = (volume / name).read_bytes()
            backup.mkdir(parents=True, exist_ok=True)
            (backup / name).write_bytes(data)
            if (backup / name).read_bytes() != data:
                raise CardError(f"备份 {name} 失败，卡没有改动")
            out.append(f"已备份 {name}：{len(data):,} 字节，SHA-256 {stock.sha256(data)[:16]}…")
    if backup.is_dir():
        out.append(f"备份位置：{backup.relative_to(ROOT)}")
    return out


def write(volume: Path, backup_first: bool = True) -> list[str]:
    program = (ROOT / "build/card" / layout.PROGRAM_FILE).read_bytes()
    out = _replace(volume, layout.PROGRAM_FILE, program, KEPT if backup_first else ())
    return out + ["卡已推出。装回相机后，要取一次电池，新程序才会载入。"]


# ---- 自定义 LUT ----

def convert_luts(paths: list[Path], for_vlog: bool | None = None) -> tuple[bytes, list[str]]:
    """把 .cube 文件（或装着它们的文件夹）换算成相机用的一个文件。for_vlog 为 None 时看文件名和标题。"""
    files = []
    for path in paths:
        found = sorted(p for p in path.iterdir() if p.suffix.lower() == ".cube" and not p.name.startswith("._")) if path.is_dir() else [path]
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
        except OSError as e:
            raise CardError(f"读不了 {path}：{e.strerror}") from None
        except lut.LutError as e:
            raise CardError(f"{path.name}：{e}") from None
        name, lost = lut.display_name(path.stem)
        made.append((name, one))
        rms, most = (max(t.error[k] for t in one.tables) for k in (0, 1))
        out.append(f"卡上 {n}  {name}  ←  {path.name}\n"
                   f"       {'只在 V-Log 格调下生效' if vlog else '用于 V-Log 和 HLG 以外的格调'}；与原 LUT 的误差：平均 {rms:.1f} 级，95% 的颜色不超过 {most:.0f} 级（满幅 255）"
                   + (f"\n       注意：它像是给 {meant} 画面做的，S5 拍不出那种画面，颜色会不对" if meant not in ("", "V-Log") else "")
                   + (f"\n       菜单的字库里没有“{lost}”，已略去。想看到完整的名称，请把文件改成英文名" if lost else ""))
    return lut.card_file(made), out


def write_luts(volume: Path, data: bytes) -> list[str]:
    out = _replace(volume, layout.LUT_FILE, data, (layout.LUT_FILE,))
    return out + ["卡已推出。装回相机，在菜单“本机 → 重新读取设置”按一下，或者取一次电池，就能在菜单的“色彩”页选到；要套用，还得打开那一页的“LUT 开关”。"]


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


def _copy_durable(source: Path, target: Path) -> None:
    """复制到同一目录的临时文件并落盘；调用方检查后再改名。"""
    with source.open("rb") as src, target.open("wb") as dst:
        shutil.copyfileobj(src, dst, 1024 * 1024)
        dst.flush()
        os.fsync(dst.fileno())


def write_install(volume: Path, backup_first: bool = True, *,
                  base_path: Path | None = None,
                  program_path: Path | None = None,
                  expected_base_sha256: str | None = None) -> tuple[list[str], dict]:
    """为原厂新机写安装卡：增强底座和程序，随后核对两份文件。

    这是首次安装专用入口，不写设置、不动照片。日常升级仍走 ``write()``，
    不会带上底座。底座按固定哈希检查，防止把别的镜像当成安装包写进去。
    """
    base_path = base_path or ROOT / "build/base" / BASE_FILE
    program_path = program_path or ROOT / "build/card" / layout.PROGRAM_FILE
    expected_base = expected_base_sha256 or base_image.PINNED[BASE_FILE]
    base_size, base_sha = _file_sha256(base_path)
    program_size, program_sha = _file_sha256(program_path)
    if base_sha != expected_base:
        raise CardError("底座文件与固定哈希不符，拒绝写入安装卡")

    info = ready(volume)
    out = [f"卡：{info.get('VolumeName') or volume}，{info['FilesystemType']}，{info['TotalSize'] / 1e9:.0f} GB"]
    backup = BACKUP_ROOT / time.strftime("%Y%m%d-%H%M%S")
    for name in (*KEPT, BASE_FILE) if backup_first else ():
        source = volume / name
        if source.is_file():
            backup.mkdir(parents=True, exist_ok=True)
            target = backup / name
            _copy_durable(source, target)
            if _file_sha256(target) != _file_sha256(source):
                raise CardError(f"备份 {name} 失败，卡没有改动")
            out.append(f"已备份 {name}：{source.stat().st_size:,} 字节")
    if backup.is_dir():
        try:
            out.append(f"备份位置：{backup.relative_to(ROOT)}")
        except ValueError:
            out.append(f"备份位置：{backup}")

    # 两份文件都落入临时名、落盘并核对以后，才替换相机看得到的文件名。
    # 多文件替换不能一次原子完成，所以最后还要在只读挂载下逐份再核对。
    base_tmp, program_tmp = volume / "S5_BASE.NEW", volume / "S5_MOD.NEW"
    _copy_durable(base_path, base_tmp)
    _copy_durable(program_path, program_tmp)
    if _file_sha256(base_tmp) != (base_size, base_sha):
        raise CardError("底座临时文件写入后核对失败，卡上没有替换正式文件")
    if _file_sha256(program_tmp) != (program_size, program_sha):
        raise CardError("程序临时文件写入后核对失败，卡上没有替换正式文件")
    os.replace(program_tmp, volume / layout.PROGRAM_FILE)
    os.replace(base_tmp, volume / BASE_FILE)
    for junk in (volume / f"._{BASE_FILE}", volume / "._S5_BASE.NEW",
                 volume / f"._{layout.PROGRAM_FILE}", volume / "._S5_MOD.NEW"):
        if junk.is_file():
            junk.unlink()

    with reread(volume, info["DeviceNode"]):
        if _file_sha256(volume / BASE_FILE) != (base_size, base_sha):
            raise CardError("核对失败：卡上的底座与构建产物不同")
        if _file_sha256(volume / layout.PROGRAM_FILE) != (program_size, program_sha):
            raise CardError("核对失败：卡上的程序与构建产物不同")
        out.append(f"已写入并核对 {BASE_FILE}：{base_size:,} 字节，SHA-256 {base_sha[:16]}…")
        out.append(f"已写入并核对 {layout.PROGRAM_FILE}：{program_size:,} 字节，SHA-256 {program_sha[:16]}…")

    out.append("安装卡已推出。卡里已有的 S5X.TXT 和照片没有改动。")
    return out, {
        "volume": str(volume),
        "volume_uuid": info.get("VolumeUUID", ""),
        "hashes": {BASE_FILE: base_sha, layout.PROGRAM_FILE: program_sha},
        "sizes": {BASE_FILE: base_size, layout.PROGRAM_FILE: program_size},
    }
