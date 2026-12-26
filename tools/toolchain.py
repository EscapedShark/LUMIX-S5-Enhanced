"""编译与链接。

每个模块先各自编译成 LLVM 位码，合并后只留下入口，再整体优化，最后按固定的内存布局链接。
只用本机已有的 LLVM；版本固定，保证同样的源码得到逐字节相同的产物。
"""
from __future__ import annotations

import os
import struct
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from capstone import CS_ARCH_ARM, CS_MODE_THUMB, Cs

from .thumb import encode_branch

LLVM_VERSION = "22.1.8"
WINDOWS = os.name == "nt"
LLVM = Path(os.environ.get("S5_LLVM") or (Path(__file__).resolve().parent.parent / "build/llvm/bin" if WINDOWS else "/opt/homebrew/opt/llvm@22/bin"))
GET_LLVM = "运行 .venv\\Scripts\\python -m tools.get_llvm" if WINDOWS else "brew install llvm@22"

# 相机任务不保存浮点寄存器，所以禁止任何 VFP / NEON 指令。原厂是否允许非对齐访问没有证据，所以也不用。
CPU = ["--target=armv7-none-eabi", "-mcpu=cortex-a7", "-mthumb", "-mno-movt", "-mfpu=none", "-mfloat-abi=soft",
       "-mno-unaligned-access", "-fno-vectorize", "-fno-slp-vectorize"]
LANG = ["-std=gnu2x", "-ffreestanding", "-fno-builtin", "-fno-stack-protector", "-fno-exceptions",
        "-fno-unwind-tables", "-fno-asynchronous-unwind-tables", "-fno-common", "-Wall", "-Wextra", "-Werror",
        "-Wshadow", "-Wmissing-prototypes", "-Wstrict-prototypes"]


class BuildError(RuntimeError):
    pass


def tool(name: str) -> Path:
    return LLVM / (f"{name}.exe" if WINDOWS else name)


def run(*cmd) -> str:
    r = subprocess.run([str(c) for c in cmd], capture_output=True, encoding="utf-8", errors="replace")
    if r.returncode or r.stderr.strip():
        raise BuildError(f"{Path(str(cmd[0])).name} 失败：\n{r.stderr.strip()}")
    return r.stdout


def check_compiler() -> None:
    clang = tool("clang")
    if not clang.exists():
        raise BuildError(f"找不到 {clang}。需要 LLVM {LLVM_VERSION}：{GET_LLVM}。装在别处的话，用环境变量 S5_LLVM 指定它的 bin 目录。")
    if f"version {LLVM_VERSION}" not in run(clang, "--version"):
        raise BuildError(f"编译器版本必须是 {LLVM_VERSION}：别的版本编出来的程序，和核对过的不一样。装好以后，用环境变量 S5_LLVM 指定它的 bin 目录。")


def compile_bitcode(sources: list[tuple[Path, str]], includes: list[Path], out: Path, defines=()) -> list[Path]:
    """sources: (源文件, 优化级别)。并行编译。"""
    out.mkdir(parents=True, exist_ok=True)
    inc = [x for i in includes for x in ("-I", i)]

    def one(item):
        src, opt = item
        bc = out / (src.stem + ".bc")
        run(tool("clang"), *CPU, *LANG, opt, *inc, *(f"-D{d}" for d in defines), "-emit-llvm", "-c", src, "-o", bc)
        return bc

    names = [s.stem for s, _ in sources]
    if len(set(names)) != len(names):
        raise BuildError("源文件重名")
    with ThreadPoolExecutor() as pool:
        return list(pool.map(one, sources))


def whole_program(bitcode: list[Path], keep: list[str], out: Path) -> bytes:
    """合并、把其余符号转为内部、整体优化、生成一个目标文件。"""
    merged, small, obj = out / "all.bc", out / "opt.bc", out / "image.o"
    run(tool("llvm-link"), "-o", merged, *bitcode)
    run(tool("opt"), "-passes=internalize,default<O2>", f"-internalize-public-api-list={','.join(keep)}", "-o", small, merged)
    run(tool("clang"), *CPU, "-O2", "-c", small, "-o", obj)
    return obj.read_bytes()


# ---- 链接 ------------------------------------------------------------------

@dataclass
class Linked:
    image: bytes            # 代码、只读数据、初值数据
    bss: int                # 清零区字节数
    symbols: dict           # 名称 -> 地址（函数不带 Thumb 位）
    sizes: dict             # 名称 -> 字节数


def _elf(raw: bytes):
    assert raw[:6] == b"\x7fELF\x01\x01", "不是 32 位小端 ELF"
    shoff, = struct.unpack_from("<I", raw, 32)
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", raw, 46)
    secs = []
    for i in range(shnum):
        name, typ, flags, _, off, size, link, info, align, _ = struct.unpack_from("<10I", raw, shoff + i * shentsize)
        secs.append(dict(i=i, name=name, type=typ, flags=flags, size=size, link=link, info=info, align=max(1, align),
                         data=b"" if typ == 8 else raw[off:off + size]))
    names = secs[shstrndx]["data"]
    for s in secs:
        s["name"] = names[s["name"]:names.index(b"\0", s["name"])].decode()
    symtab = next(s for s in secs if s["type"] == 2)
    strings = secs[symtab["link"]]["data"]
    syms = []
    for o in range(0, symtab["size"], 16):
        name, value, size, info, _, shndx = struct.unpack_from("<IIIBBH", symtab["data"], o)
        syms.append(dict(name=strings[name:strings.index(b"\0", name)].decode(), value=value, size=size, type=info & 15, sec=shndx))
    return secs, syms


def _check_no_float(secs, syms) -> None:
    """只反汇编代码区间（$t 到下一个 $d），不会把字面量当成指令。"""
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    md.skipdata = True
    for s in secs:
        if not s["flags"] & 4 or not s["size"]:
            continue
        marks = sorted((y["value"], y["name"][:2]) for y in syms if y["sec"] == s["i"] and y["name"][:2] in ("$t", "$d", "$a"))
        for n, (start, kind) in enumerate(marks):
            if kind == "$a":
                raise BuildError(f"{s['name']} 里有 ARM 状态代码")
            if kind != "$t":
                continue
            end = marks[n + 1][0] if n + 1 < len(marks) else s["size"]
            for insn in md.disasm(s["data"][start:end], start):
                if insn.mnemonic.startswith("v"):
                    raise BuildError(f"禁止浮点/向量指令：{insn.mnemonic} {insn.op_str}（{s['name']}+{insn.address:#x}）")


def link(obj: bytes, base: int, bss_base: int | None = None, limit: int | None = None) -> Linked:
    """把一个目标文件放到 base。清零区默认紧跟其后，也可以放到别处。"""
    secs, syms = _elf(obj)
    _check_no_float(secs, syms)

    def order(s):
        n = s["name"]
        return (0 if n == ".text.entry" else 1 if n.startswith(".text") else 2 if n.startswith(".rodata") else 3, s["i"])

    alloc = [s for s in secs if s["flags"] & 2 and s["size"] and not s["name"].startswith((".ARM.exidx", ".ARM.extab"))]
    image, where = bytearray(), {}
    for s in sorted((s for s in alloc if s["type"] != 8), key=order):
        image.extend(b"\0" * (-(base + len(image)) % max(4, s["align"])))
        where[s["i"]] = base + len(image)
        image.extend(s["data"])
    image.extend(b"\0" * (-len(image) % 4))
    start = bss_base if bss_base is not None else base + len(image)
    at = start
    for s in sorted((s for s in alloc if s["type"] == 8), key=lambda s: (-s["align"], s["i"])):
        at += -at % max(4, s["align"])
        where[s["i"]] = at
        at += s["size"]
    bss = at - start
    if limit is not None and len(image) > limit:
        raise BuildError(f"映像 {len(image)} 字节，超过上限 {limit}")

    extern = {"__bss_start": start, "__bss_end": at}

    def address(sym):
        if sym["sec"] in where:
            return where[sym["sec"]] + sym["value"]
        if sym["name"] in extern:
            return extern[sym["name"]]
        raise BuildError(f"未定义的符号：{sym['name']}")

    for r in secs:
        if r["type"] not in (4, 9) or r["info"] not in where or secs[r["info"]]["type"] == 8:
            continue
        sec_off = where[r["info"]] - base
        step = 12 if r["type"] == 4 else 8
        for o in range(0, r["size"], step):
            off, info = struct.unpack_from("<II", r["data"], o)
            sym, kind, pos = syms[info >> 8], info & 0xFF, sec_off + off
            target = address(sym)
            if kind in (2, 38):                                  # ABS32 / TARGET1
                addend, = struct.unpack_from("<I", image, pos)
                struct.pack_into("<I", image, pos, (target + addend) & 0xFFFFFFFF)
            elif kind in (10, 30):                               # THM_CALL / THM_JUMP24
                struct.pack_into("<I", image, pos, encode_branch(base + pos, target, kind == 10))
            else:
                raise BuildError(f"不支持的重定位类型 {kind}：{sym['name']}")

    named = [y for y in syms if y["name"] and y["sec"] in where and not y["name"].startswith("$") and y["type"] in (1, 2)]
    return Linked(bytes(image), bss, {y["name"]: where[y["sec"]] + (y["value"] & ~1 if y["type"] == 2 else y["value"]) for y in named},
                  {y["name"]: y["size"] for y in named})
