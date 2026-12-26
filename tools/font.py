"""菜单字库：每个字 44 行高、最宽 40 像素，每像素 2 位灰度，压缩后放进程序。

只收用到的字。字形存在 firmware/ui/glyphs.bin 里随源码入库；目录或界面里出现新字时，用 vendor/fonts 里的思源黑体
（Noto Sans SC，SIL 开放字体许可）补画并写回，不用本机的字体，在哪台电脑上画出来都一样。想换字体或大小，改下面几个数，删掉
glyphs.bin 再构建。
"""
from __future__ import annotations

import re
import struct
import unicodedata
import zlib
from collections import Counter
from pathlib import Path

import catalog

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "firmware/ui/glyphs.bin"         # zlib 压缩；每个字：编码 2 字节、宽度 1 字节、点阵
WIDE, TALL, BASELINE = 40, 44, 35               # 点阵的宽和高；基线在第几行
HAN = 39                                        # 汉字占多宽
BYTES = WIDE * TALL // 4
RECORD = struct.Struct(f"<HB{BYTES}s")
ASCII = [chr(c) for c in range(0x20, 0x7F)]
SCALE = 4
FONT = ROOT / "vendor/fonts/NotoSansSC-Medium.otf"
LATIN, CHINESE = 34, 38                         # 西文和汉字各画多大
OLDER = "们作修候圈外它宽幅弃归截才采集"          # 以前的字库里有、菜单现在用不到的：卡上那些 LUT 的名称可能是那时写的，拿掉会变成问号


def needed() -> list[str]:
    """目录里的全部文字，加上界面源码里的字符串，还有 OLDER。"""
    text = [OLDER, *(t for both in catalog.texts() for t in (both, catalog.english(both)))]
    for src in sorted((ROOT / "firmware/ui").glob("*.c")):
        code = re.sub(r"/\*.*?\*/|//[^\n]*", "", src.read_text(encoding="utf-8"), flags=re.S)
        text += re.findall(r'"((?:[^"\\\n]|\\.)*)"', code)
    wide = sorted({c for t in text for c in t if ord(c) >= 0x80})
    too_big = [c for c in wide if ord(c) > 0xFFFF]
    if too_big:
        raise SystemExit(f"字库不支持这些字符：{too_big}")
    return wide


# ---- 画字 --------------------------------------------------------------------
def _han(ch: str) -> bool:
    """汉字和全角标点。弯引号、乘号、间隔点不算。"""
    return unicodedata.east_asian_width(ch) in "WF"


def _render(font, ch: str, digit: float) -> tuple[int, bytes]:
    """返回 (宽度, 点阵)。放大 4 倍画好再缩小，量化成 4 级灰度。"""
    from PIL import Image, ImageDraw
    big = Image.new("L", (3 * WIDE * SCALE, 3 * TALL * SCALE), 0)
    at = WIDE * SCALE, (TALL + BASELINE) * SCALE            # 四周都留足空白，看得出笔画到底多大
    ImageDraw.Draw(big).text(at, ch, fill=255, font=font, anchor="ls")
    left, top, right, bottom = big.getbbox() or (at[0], at[1], at[0], at[1])
    length = font.getlength(ch)
    ends, deep = None, 2 * TALL + (ch == "|")               # 竖线比格子高一行，切掉也看不出来
    if _han(ch) and unicodedata.category(ch)[0] == "P":     # 全角标点只留半个字宽：前括号靠右，其余靠左
        ends = (8, 3) if unicodedata.category(ch) == "Ps" else (3, 9)
    elif not _han(ch) and length >= font.size:              # 弯引号、乘号、箭头在这个字体里也占一个字宽。中英文都用，两边留得一样窄
        ends = 3, 3
    if ends:
        width, start = round((right - left) / SCALE) + sum(ends), left - ends[0] * SCALE
    else:                                                   # 数字等宽，数值变化时不跳动
        width = HAN if _han(ch) else round((digit if ch.isdigit() else length) / SCALE)
        start = min(left, round(at[0] - (width * SCALE - length) / 2))      # j 的钩会伸到左边去，f 的会伸到右边去
        width = max(width, -((start - right) // SCALE))
    if width > WIDE or right > start + width * SCALE or top < TALL * SCALE or bottom > deep * SCALE:
        raise SystemExit(f"“{ch}”放不进 {WIDE}×{TALL} 的格子")
    px = big.crop((start, TALL * SCALE, start + WIDE * SCALE, 2 * TALL * SCALE)).resize((WIDE, TALL), Image.BOX).load()
    out = bytearray()
    for r in range(TALL):
        for c in range(0, WIDE, 4):
            b = 0
            for k in range(4):
                v = px[c + k, r] if c + k < width else 0
                b = b << 2 | (3 if v >= 176 else 2 if v >= 104 else 1 if v >= 42 else 0)
            out.append(b)
    return width, bytes(out)


def _load() -> dict[str, tuple[int, bytes]]:
    raw = zlib.decompress(STORE.read_bytes()) if STORE.exists() else b""
    return {chr(c): (w, g) for c, w, g in RECORD.iter_unpack(raw)}


def widths() -> dict[str, int]:
    """字库里有哪些字，各多宽。"""
    return {c: w for c, (w, _) in _load().items()}


def draw(chars: list[str]) -> dict[str, tuple[int, bytes]]:
    """照字体文件画这些字。"""
    from PIL import ImageFont
    out = {}
    for points, group in ((LATIN, [c for c in chars if not _han(c)]), (CHINESE, [c for c in chars if _han(c)])):
        font = ImageFont.truetype(str(FONT), points * SCALE)
        digit = max(font.getlength(d) for d in "0123456789")
        out.update({c: _render(font, c, digit) for c in group})
    return out


def glyphs() -> list[tuple[str, int, bytes]]:
    """按编码排序。补齐缺字，去掉不再使用的字。"""
    have, want = _load(), ASCII + needed()
    missing = [c for c in want if c not in have]
    if missing:
        have.update(draw(missing))
    out = [(c, *have[c]) for c in sorted(want)]
    if {c: (w, g) for c, w, g in out} != _load():
        STORE.write_bytes(zlib.compress(b"".join(RECORD.pack(ord(c), w, g) for c, w, g in out), 9))
    return out


# ---- 压缩 --------------------------------------------------------------------
# 从上到下、从左到右，4 个像素一组。左边和上面挨着的都空着时，先问“这一组全空吗”；不是的话，再一个像素一个像素地问“是 0 吗”
# “是 1 吗”“是 2 吗”，都不是就是 3。每一问答“是”的可能性，按左、左上、上、右上四个邻点分开，事先在整个字库上统计好，照它
# 做算术编码。每个字单独一段，用到哪个解哪个。解码见 firmware/ui/glyph.c。
BLANK = 256 * 3                                 # “全空吗”排在按邻点分的 256 × 3 问之后


def _walk(width: int, bits: bytes):
    """依次给出 (第几种问题, 答案)。"""
    across, above = WIDE // 4, bytes(WIDE // 4)
    for y in range(TALL):
        row, left = bits[y * across:(y + 1) * across], 0
        for x in range(-(-width // 4)):
            near = (above[x - 1] & 3 if x else 0) << 10 | above[x] << 2 | (above[x + 1] >> 6 if x + 1 < across else 0)
            if not near | left:
                yield BLANK, not row[x]
                if not row[x]:
                    continue
            for shift in (6, 4, 2, 0):
                v, which = row[x] >> shift & 3, (left << 6 | near >> shift & 63) * 3
                for ask in range(min(v, 2) + 1):
                    yield which + ask, ask == v
                left = v
        above = row


def _odds(font) -> list[int]:
    seen = Counter(q for _, width, bits in font for q in _walk(width, bits))
    def one(which):
        yes, no = seen[which, True], seen[which, False]
        return min(255, max(1, round(256 * yes / (yes + no)))) if yes + no else 128
    return [one(which) for which in range(BLANK + 1)]


def _encode(odds, width: int, bits: bytes) -> bytes:
    low, span, more = 0, 0xFFFFFFFF, 0          # 解码时先读 4 字节，之后又读了 more 字节
    for which, yes in _walk(width, bits):
        part = (span >> 8) * odds[which]
        if yes:
            span = part
        else:
            low, span = low + part, span - part
        while span < 1 << 24:
            low, span, more = low << 8, span << 8, more + 1
    for spare in range(4 + more, -1, -1):       # 末尾能省几个字节：后面接着什么都解得对
        tail = (1 << 8 * spare) - 1
        value = (low + tail) & ~tail
        if value + tail < low + span:
            return value.to_bytes(4 + more, "big")[:4 + more - spare]
    raise AssertionError


def pack(font) -> tuple[list[int], list[int], bytes]:
    """(每一问有多大可能答“是”, 每个字从哪里开始, 数据)。"""
    odds, starts, data = _odds(font), [], bytearray()
    for _, width, bits in font:
        starts.append(len(data))
        data += _encode(odds, width, bits)
    return odds, starts, bytes(data) + bytes(4)     # 最后一个字也会多读几个字节


def write(out: Path) -> None:
    font = glyphs()
    odds, starts, data = pack(font)
    if len(data) > 0xFFFF:
        raise SystemExit("字库超过 64 KB，k_font_at 要改成 32 位")
    def table(values, per=24): return ",\n    ".join(",".join(map(str, values[i:i + per])) for i in range(0, len(values), per))
    header = f"""#pragma once
#include <stdint.h>
#define FONT_COUNT {len(font)}u
enum {{ FONT_WIDE = {WIDE}, FONT_TALL = {TALL} }};
extern const uint16_t k_font_codes[FONT_COUNT];         /* 从小到大，开头是 95 个 ASCII */
extern const uint8_t k_font_width[FONT_COUNT];
extern const uint16_t k_font_at[FONT_COUNT];            /* 压缩的点阵从 k_font_data 的哪里开始 */
#define FONT_BLANK {odds[BLANK]}u                          /* “这 4 个像素全空吗”有多大可能答“是”，满分 256 */
extern const uint8_t k_font_odds[256][3];               /* 按四个邻点查：“是 0 吗”“是 1 吗”“是 2 吗” */
extern const uint8_t k_font_data[{len(data)}];
"""
    source = f"""#include "font.h"
const uint16_t k_font_codes[FONT_COUNT] = {{
    {table([ord(c) for c, _, _ in font])} }};
const uint8_t k_font_width[FONT_COUNT] = {{
    {table([w for _, w, _ in font])} }};
const uint16_t k_font_at[FONT_COUNT] = {{
    {table(starts)} }};
const uint8_t k_font_odds[256][3] = {{
    {table(["{" + ",".join(map(str, odds[i:i + 3])) + "}" for i in range(0, BLANK, 3)], 8)} }};
const uint8_t k_font_data[{len(data)}] = {{
    {table(list(data), 40)} }};
"""
    for name, text in (("font.h", header), ("font.c", source)):
        path = out / name
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")
