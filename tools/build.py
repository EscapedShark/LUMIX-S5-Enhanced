"""构建 S5_MOD.BIN。"""
from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path

from . import font, generate, layout, lut, stock, toolchain

ROOT = stock.ROOT
FW = ROOT / "firmware"
OUT = ROOT / "build"
GEN = OUT / "gen"
VERSION = "2.0.0"
FAST = {"canvas", "glyph"}              # 逐像素的代码用 -O2，其余 -Os
INCLUDES = [GEN, FW / "platform", FW / "core", FW / "ui", FW / "features"]
HEAD = struct.Struct("<8I")             # 底座加载器要求的文件头
MAIN_HEAD = struct.Struct("<4I")


def build_id() -> str:
    """版本号加源码指纹。只算会影响程序内容的文件：改电脑端的工具，程序的版本号不变。"""
    crc = 0
    shaping = [ROOT / f"tools/{name}.py" for name in ("build", "font", "generate", "layout", "lut", "thumb", "toolchain")]
    for p in sorted([*FW.rglob("*"), *(ROOT / "catalog").glob("*.py"), *shaping], key=lambda p: p.relative_to(ROOT).parts):
        if p.is_file() and p.suffix in (".c", ".h", ".def", ".py", ".bin"):
            crc = zlib.crc32(p.read_bytes(), zlib.crc32(p.relative_to(ROOT).as_posix().encode(), crc))      # 在哪种电脑上算都一样
    return f"{VERSION}-{crc:08x}"


def _compile(sources: list[Path], entry: str, work: Path, build: str) -> bytes:
    items = [(s, "-O2" if s.stem in FAST else "-Os") for s in sources]
    bitcode = toolchain.compile_bitcode(items, INCLUDES, work, [f'BUILD_ID="{build}"'])
    return toolchain.whole_program(bitcode, [entry], work)


def _checksum(data: bytes) -> int:
    s = 0
    for (w,) in struct.iter_unpack("<I", data):
        s = ((s << 5 | s >> 27) + w) & 0xFFFFFFFF
    return s


def _put(path: Path, data: bytes) -> None:
    """写好一整份再换上去：写卡的命令正好来读，也不会读到写了一半的。"""
    fresh = path.with_name(path.name + ".new")
    fresh.write_bytes(data)
    fresh.replace(path)


def build() -> dict:
    toolchain.check_compiler()
    generate.write(GEN)
    font.write(GEN)
    lut.write(GEN)
    build = build_id()

    # 主程序：头部 16 字节之后是代码和数据，变量放在另一块内存
    mains = sorted([*FW.glob("platform/*.c"), *FW.glob("core/*.c"), *FW.glob("ui/*.c"), *FW.glob("features/*.c"), GEN / "catalog.c", GEN / "font.c", GEN / "luts.c"])
    obj = _compile(mains, "main_entry", OUT / "main", build)
    main = toolchain.link(obj, layout.MAIN_AT + MAIN_HEAD.size, layout.RAM_AT, layout.RAM_AT - layout.MAIN_AT - MAIN_HEAD.size)
    if main.bss > layout.DIAG_AT - layout.RAM_AT:
        raise toolchain.BuildError(f"变量 {main.bss} 字节，放不下")
    entry = main.symbols["main_entry"] | 1
    checksum = _checksum(struct.pack("<I", entry) + main.image)     # 入口地址错一位也会跑飞，要算进去
    body = MAIN_HEAD.pack(0x58355335, MAIN_HEAD.size + len(main.image), checksum, entry) + main.image

    # 启动段
    boot_obj = _compile([FW / "boot/boot.c", FW / "platform/fs.c", FW / "platform/mem.c"], "boot_entry", OUT / "boot", build)
    boot = toolchain.link(boot_obj, layout.BOOT_AT)
    total = layout.SEGMENT + -(-len(body) // 512) * 512
    mark = struct.pack("<I", 0xDEAD5135)
    if boot.bss or boot.image.count(mark) != 1 or HEAD.size + len(boot.image) > layout.SEGMENT:
        raise toolchain.BuildError("启动段不符合要求")
    seg = boot.image.replace(mark, struct.pack("<I", total))
    head = HEAD.pack(0x444D3553, layout.LOADER_ABI, layout.BOOT_AT, boot.symbols["boot_entry"] | 1, len(seg), 0, zlib.crc32(seg), 0)
    blob = (head + seg).ljust(layout.SEGMENT, b"\0") + body.ljust(total - layout.SEGMENT, b"\0")

    dist = OUT / "card"
    dist.mkdir(parents=True, exist_ok=True)
    _put(dist / layout.PROGRAM_FILE, blob)
    info = dict(build=build, sha256=stock.sha256(blob), file=len(blob), main=len(body), boot=len(seg), variables=main.bss,
                symbols=main.symbols, sizes=main.sizes)
    _put(OUT / "build.json", json.dumps(info, indent=1, ensure_ascii=False).encode())
    return info
