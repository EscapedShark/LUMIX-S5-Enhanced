"""重新生成底座固件。底座已冻结：结果必须与相机里已刷的版本逐字节一致。"""
from __future__ import annotations

import os
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

from . import stock, toolchain
from .thumb import encode_branch

ROOT = stock.ROOT
OFFICIAL = stock.VENDOR / "S5___V29.bin"
AES_TOOL = stock.VENDOR / "panasonic-aes5"
AES_KEY = "194364775255595d04e48de2b15e5c2c"        # 容器格式的公开常量，不是私钥
OFFICIAL_SHA256 = "b2ec4aeec209693b874df8dfdf11fc85b38fa4675b44ec554b7a167f430827e1"

PINNED = {
    "03_program.bin": "cde4505673fd32c90deb7c38e0a0de088066736c824ea4b23481279a1457cee1",
    "07_postboot3.bin": "74ca57f436c45d3e00a2504aad60a6269523e9eaf49374159140fcf5d505e979",
    "20_osdover.bin": "2c7066d39b0c0a1a215e29f1eef16502d09bc34ac9e342c32f22e0f786938f43",
    "S5___V30.bin": "d160b760a96191cf24d3eb1230ed8f946448160c4519427568f4e70fe895cf79",
}
FLAGS = [*toolchain.CPU, "-Os", "-ffreestanding", "-fno-builtin", "-fno-stack-protector", "-fno-exceptions",
         "-fdata-sections", "-ffunction-sections", "-Wall", "-Wextra"]

LOADER_AT, IDENTITY_AT, TABLE_AT, STATE_AT = 0x070F8000, 0x070FBFC0, 0x070FC000, 0x07200000
PB3_CALL, PB3_GETTER, PB3_STUB_AT = 0x877537A2, 0x87864ACC, 0x879F7900
PROLOGUE = bytes.fromhex("2de9f041")
# 调用点: (原厂目标或原指令, 加载器里的函数, 是否 BL)
HOOKS = {
    0x064759BE: (0x06642D22, "ldr_raw_input_hook", True),
    0x06642F5C: (0x066BFD22, "ldr_phys_key_hook", True),
    0x064759C6: (0x06643680, "ldr_key_hook", True),
    0x066BEEA6: (PROLOGUE, "ldr_ui_event_trampoline", False),
    0x0685942A: (0x068A35A6, "ldr_setup_menu_trampoline", False),
    0x0686A074: (0x06465A02, "ldr_fn_lut_trampoline", False),
    0x066AE7C4: (0x066A07F4, "ldr_lv_style_gate", True),
    0x064C3CDA: (PROLOGUE, "ldr_egl_swap_trampoline", False),
    0x06475BCC: (0x0686697C, "ldr_rear_touch_hook", True),
}
HALFWORDS = {0x0681E9A2: (0xD100, 0xBF00), 0x0681E9DE: (0xD009, 0xE00A), 0x068C704E: (0xD021, 0xE023)}
LABELS = ((0x880208, "在线使用手册", "控制中心\0\0"), (0x938072, "線上手冊", "控制中心"), (0x56CEB0, "Online Manual", "ControlCenter"))


def _compile(name: str, at: int, tmp: Path) -> toolchain.Linked:
    obj = tmp / (name + ".o")
    toolchain.run(toolchain.LLVM / "clang", *FLAGS, "-I", ROOT / "base/loader", "-c", ROOT / f"base/loader/{name}.c", "-o", obj)
    out = toolchain.link(obj.read_bytes(), at)
    assert out.bss == 0
    return out


def _put(buf: bytearray, off: int, old: bytes, new: bytes) -> None:
    assert len(old) == len(new) and buf[off:off + len(old)] == old, f"底座偏移 {off:#x} 的原内容不符"
    buf[off:off + len(new)] = new


def _bl(at, to, link=True) -> bytes:
    return struct.pack("<I", encode_branch(at, to, link))


def program(tmp: Path) -> bytes:
    base = stock.PARTS["03_program.bin"][0]
    buf = bytearray((stock.STOCK / "03_program.bin").read_bytes())
    ldr = _compile("s5_loader", LOADER_AT, tmp)
    _put(buf, LOADER_AT - base, b"\xff" * len(ldr.image), ldr.image)
    ident = struct.pack("<8I", 0x56423553, 4, 0x00010101, 2, 0xF, len(ldr.image), zlib.crc32(ldr.image), 0) + b"AIO-v1.1.1-BETA".ljust(24, b"\0")
    ident += struct.pack("<2I", zlib.crc32(ident), 0)
    _put(buf, IDENTITY_AT - base, b"\xff" * 64, ident)
    for at, size in ((TABLE_AT, 0x1000), (STATE_AT, 0x4000)):
        _put(buf, at - base, b"\xff" * size, bytes(size))
    for at, (old, name, link) in HOOKS.items():
        _put(buf, at - base, old if isinstance(old, bytes) else _bl(at, old), _bl(at, ldr.symbols[name], link))
    for at, (old, new) in HALFWORDS.items():
        _put(buf, at - base, struct.pack("<H", old), struct.pack("<H", new))
    return bytes(buf)


def postboot3(tmp: Path) -> bytes:
    base = stock.PARTS["07_postboot3.bin"][0] | 0x80000000
    buf = bytearray((stock.STOCK / "07_postboot3.bin").read_bytes())
    stub = _compile("pb3_stub", PB3_STUB_AT, tmp)
    _put(buf, PB3_CALL - base, _bl(PB3_CALL, PB3_GETTER), _bl(PB3_CALL, stub.symbols["pb3_image_bridge"]))
    _put(buf, PB3_STUB_AT - base, b"\xff" * len(stub.image), stub.image)
    return bytes(buf)


def osdover() -> bytes:
    buf = bytearray((stock.STOCK / "20_osdover.bin").read_bytes())
    for off, old, new in LABELS:
        _put(buf, off, old.encode("utf-16le"), new.encode("utf-16le"))
    return bytes(buf)


def _aes(src: Path, dst: Path, iv: str, off: int, size: int, encrypt: bool) -> bytes:
    cmd = [AES_TOOL, *(["--encrypt"] if encrypt else []), src, dst, AES_KEY, iv, off, size]
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=90)
    assert r.returncode == 0 and dst.stat().st_size == size, r.stderr
    return dst.read_bytes()


def _entry(pkg: bytes, n: int) -> tuple[int, int, int, str]:
    """包里第 n 个分区：说明在哪里，内容从哪里开始，多大，加密用的 IV。"""
    at = 0x2EC + n * 0x5C
    off, size = struct.unpack_from("<II", pkg, at + 0x0C)
    return at, off + 0x200, size, pkg[at + 0x3C:at + 0x4C].hex()


def part(n: int) -> bytes:
    """从官方包里解出第 n 个分区。"""
    pkg = OFFICIAL.read_bytes()
    at, start, size, iv = _entry(pkg, n)
    with tempfile.TemporaryDirectory() as t:
        plain = _aes(OFFICIAL, Path(t) / "plain", iv, start, size, False)
    assert stock.sha256(plain) == pkg[at + 0x1C:at + 0x3C].hex(), f"第 {n} 个分区解出来不对"
    return plain


def container(parts: dict[str, bytes], tmp: Path) -> bytes:
    pkg = bytearray(OFFICIAL.read_bytes())
    assert stock.sha256(pkg) == OFFICIAL_SHA256, "vendor/S5___V29.bin 不是官方文件"
    for off in (0x01C, 0x01E, 0x2BC, 0x2BE):
        _put(pkg, off, struct.pack("<H", 0x0290), struct.pack("<H", 0x0300))
    for name, plain in parts.items():
        entry, start, size, iv = _entry(pkg, int(name[:2]))
        assert len(plain) == size
        src, enc, dec = (tmp / f"{name}.{x}" for x in ("plain", "enc", "dec"))
        src.write_bytes(plain)
        pkg[start:start + size] = _aes(src, enc, iv, 0, size, True)
        assert _aes(enc, dec, iv, 0, size, False) == plain
        pkg[entry + 0x1C:entry + 0x3C] = bytes.fromhex(stock.sha256(plain))
    struct.pack_into("<I", pkg, 0x40, zlib.crc32(pkg[0x200:]))
    return bytes(pkg)


def build(out: Path, pack: bool = True) -> dict[str, bytes]:
    toolchain.check_compiler()
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        files = {"03_program.bin": program(tmp), "07_postboot3.bin": postboot3(tmp), "20_osdover.bin": osdover()}
        if pack:
            files["S5___V30.bin"] = container(dict(files), tmp)
    for name, data in files.items():
        if stock.sha256(data) != PINNED[name]:
            raise SystemExit(f"{name} 与已刷底座不一致，拒绝输出。")
    out.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():            # 别的进程可能正在读：写好再改名
        fresh = out / f"{name}.{os.getpid()}"
        fresh.write_bytes(data)
        fresh.replace(out / name)
    return files


def ensure(out: Path) -> None:
    """测试要用的两个镜像不在或不对时才重新生成。"""
    names = ("03_program.bin", "07_postboot3.bin")
    if not all((out / n).exists() and stock.sha256((out / n).read_bytes()) == PINNED[n] for n in names):
        build(out, pack=False)
