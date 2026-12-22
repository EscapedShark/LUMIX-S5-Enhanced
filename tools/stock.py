"""原厂固件 V2.90 的解密分区，只读。所有补丁都要和它逐字节核对。"""
from __future__ import annotations

import hashlib
import struct
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "vendor"
STOCK = VENDOR / "stock"

BASE, END = 0x06280000, 0x07EE7000
PARTS = {   # 文件: (载入地址, SHA-256)
    "03_program.bin": (0x06280000, "fc496d62a91f6e9b1b84807183bb805bc546c9105d2938546b58a66ad9d132fe"),
    "05_postboot1.bin": (0x07267000, "e14b32e80c50d52e39edd6f7b725aba34b9f0a4ee12ad38987593f5cc8a8ec5f"),
    "07_postboot3.bin": (0x07707000, "435f3b6a4f2f3368107885025dc698acc333f6f048875727bed25b93d49b4dbc"),
}


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@lru_cache(maxsize=1)
def image() -> bytes:
    """三个分区按载入地址拼成的一整块，空隙填 0xFF。"""
    buf = bytearray(b"\xff" * (END - BASE))
    for name, (at, digest) in PARTS.items():
        path = STOCK / name
        if not path.exists():
            raise SystemExit(f"缺少 {path.relative_to(ROOT)}。把官方 V2.90 固件的解密分区放进 vendor/stock/。")
        data = path.read_bytes()
        if sha256(data) != digest:
            raise SystemExit(f"{name} 不是官方 V2.90 的分区，拒绝使用。")
        buf[at - BASE:at - BASE + len(data)] = data
    return bytes(buf)


def low(va: int) -> int:
    return va & 0x7FFFFFFF


def u16(va: int) -> int:
    return struct.unpack_from("<H", image(), low(va) - BASE)[0]


def u32(va: int) -> int:
    return struct.unpack_from("<I", image(), low(va) - BASE)[0]


def inside(va: int, size: int = 1) -> bool:
    return BASE <= low(va) and low(va) + size <= END
