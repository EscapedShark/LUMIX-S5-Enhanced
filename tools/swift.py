"""用到苹果框架的小程序：第一次用时编译，源码没变就用上次编译好的。"""
from __future__ import annotations

import hashlib
import re
import subprocess
import uuid
from pathlib import Path

BUILD = Path(__file__).resolve().parent.parent / "build/swift"


class SwiftError(RuntimeError):
    pass


def sdk(name: str) -> str | None:
    """某个平台的开发包在哪里。没有装 Xcode 就没有 iPhone 的。"""
    r = subprocess.run(["xcrun", "--sdk", name, "--show-sdk-path"], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def program(name: str, sources: list[Path], *flags: str, platform: str = "macosx") -> Path:
    """编译成一个可执行文件。"""
    stamp = hashlib.sha256(b"\0".join([" ".join(flags).encode(), platform.encode(), *(p.name.encode() + p.read_bytes() for p in sources)])).hexdigest()[:12]
    out = BUILD / f"{name}-{stamp}"
    if out.exists():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    fresh = out.with_suffix(f".{uuid.uuid4().hex[:8]}")         # 可能有几个进程同时在编译
    try:
        r = subprocess.run(["xcrun", "--sdk", platform, "swiftc", "-O", *flags, *map(str, sources), "-o", str(fresh)], capture_output=True, text=True)
    except FileNotFoundError:
        raise SwiftError("需要 Xcode 命令行工具：xcode-select --install") from None
    if r.returncode:                                            # 有警告不算：换一版 Xcode，就可能多出几条
        fresh.unlink(missing_ok=True)
        if r.stderr.startswith("xcrun: error: "):               # 每台 Mac 都有 xcrun；没有装工具时，是它自己报错
            raise SwiftError("需要 Xcode 命令行工具：运行 xcode-select --install。已经装了完整的 Xcode，就运行 sudo xcode-select -s /Applications/Xcode.app。\n"
                             f"系统说：{r.stderr.strip()[:300]}")
        more = "\n要装完整的 Xcode：只有命令行工具，编不了 SwiftUI 的界面。已经装了，就运行 sudo xcode-select -s /Applications/Xcode.app。" if re.search(r"\w+Macros\b", r.stderr) else ""
        raise SwiftError(f"编译 {name} 失败：\n{r.stderr.strip()[-3000:]}{more}")
    fresh.replace(out)
    return out
