"""Windows：从 LLVM 的官方发布里取出构建要用的三个程序，放到 build/llvm。

安装包（LLVM-…-win64.exe）里没有 opt 和 llvm-link，所以用完整的压缩包：下载 862 MB，只留下用得到的，约 300 MB。
"""
from __future__ import annotations

import hashlib
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

from .toolchain import LLVM_VERSION

NAME = f"clang+llvm-{LLVM_VERSION}-x86_64-pc-windows-msvc"
URL = f"https://github.com/llvm/llvm-project/releases/download/llvmorg-{LLVM_VERSION}/{NAME.replace('+', '%2B')}.tar.xz"
SHA256 = "d96c2cc1736f4eb7fa43cb9bbdf56d93551a9ae0a9aadb9c99c3c3b2b712a234"
TOOLS = {f"{NAME}/bin/{tool}.exe" for tool in ("clang", "opt", "llvm-link")}
HEADERS = f"{NAME}/lib/clang/"          # stdint.h 这些，跟着编译器走


def main(out: Path) -> int:
    with tempfile.TemporaryFile() as archive:
        print(f"下载 {URL}", flush=True)
        digest = hashlib.sha256()
        with urllib.request.urlopen(URL) as web:
            while block := web.read(1 << 20):
                digest.update(block)
                archive.write(block)
        if digest.hexdigest() != SHA256:
            print(f"下载的文件不对：SHA-256 是 {digest.hexdigest()}，应当是 {SHA256}。再运行一次", file=sys.stderr)
            return 1
        archive.seek(0)
        print("解压，要一两分钟", flush=True)
        left = set(TOOLS)
        with tarfile.open(fileobj=archive, mode="r|xz") as tar:
            for member in tar:
                if member.isfile() and (member.name in TOOLS or member.name.startswith(HEADERS) and "/include/" in member.name):
                    target = out / member.name.split("/", 1)[1]
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(tar.extractfile(member).read())
                    left.discard(member.name)
    if left:
        print(f"压缩包里没有 {'、'.join(sorted(left))}", file=sys.stderr)
        return 1
    print(f"好了，在 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(__file__).resolve().parent.parent / "build/llvm"))
