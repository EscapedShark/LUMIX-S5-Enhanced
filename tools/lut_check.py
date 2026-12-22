"""用两张实拍照片核对 LUT：同一个场景，一张没开，一张开着。

拿没开的那张算出应有的样子，和开着的那张比较。同时试几种“相机其实是另一种做法”的假设，哪种最吻合一看便知。
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image

import catalog

from . import lut

BLOCK, FLAT = 24, 9                 # 按 24x24 的小块取平均；两张里都平坦的块才算数，避开边缘和没对齐的地方


def _blocks(path: Path) -> tuple:
    try:
        with Image.open(path) as image:
            image = image.convert("RGB")
    except OSError:
        raise lut.LutError(f"读不了照片 {path}") from None
    size = image.width // BLOCK, image.height // BLOCK
    image = image.crop((0, 0, size[0] * BLOCK, size[1] * BLOCK))
    mean = image.resize(size, Image.BOX)
    # 小块内部的起伏：再细一倍取平均，看四个小格相差多少
    fine = image.resize((size[0] * 2, size[1] * 2), Image.BOX)
    fine, mean, w = fine.load(), mean.load(), size[0]
    out = {}
    for y in range(size[1]):
        for x in range(w):
            four = [fine[2 * x + i, 2 * y + j] for i in (0, 1) for j in (0, 1)]
            if max(max(c) - min(c) for c in zip(*four)) <= FLAT:
                out[x, y] = tuple(v / 255 for v in mean[x, y])
    return size, out


def pick(name: str) -> lut.Lut:
    """菜单里的名称，中文英文都行，或者一个 .cube 文件。"""
    for item, raw in zip(catalog.LUTS, lut.builtin()):
        if name.replace(" ", "") in (n.replace(" ", "") for n in (item.name, catalog.english(item.name))):
            return lut.Lut.unpack(raw)
    path = Path(name)
    if not path.is_file():
        raise lut.LutError(f"没有叫“{name}”的内置 LUT，也没有这个文件。内置的有：{'、'.join(i.name for i in catalog.LUTS)}")
    text = path.read_text(encoding="utf-8", errors="replace")
    return lut.convert(text, lut.made_for(path.stem, text) == "V-Log")


def compare(off: Path, on: Path, name: str, strength: int = 0) -> list[str]:
    (size, before), (size2, after) = _blocks(off), _blocks(on)
    if size != size2:
        raise lut.LutError("两张照片的大小不同")
    spots = sorted(set(before) & set(after))
    if len(spots) < 50:
        raise lut.LutError("能比较的平坦区域太少。请把相机放稳，拍颜色大块、对焦清楚的东西")
    spots = spots[::max(1, len(spots) // 3000)]
    photo, video = pick(name).tables
    kind, words = photo.words(strength)
    guesses = [("和电脑算的一样：照片按 BT.601，亮度经过 LUT", kind, words, lut.MATRIX[0]),
               ("照片其实按 BT.709 处理", kind, words, lut.MATRIX[1]),
               ("亮度绕过了 LUT，只改了颜色", lut.CHROMA_ONLY, words, lut.MATRIX[0]) if kind == lut.ABSOLUTE else None,
               ("用成了录像的那一份表", *video.words(strength), lut.MATRIX[0]),
               ("LUT 没有生效", 0, (), lut.MATRIX[0])]
    out = []
    for text, k, w, matrix in filter(None, guesses):
        e = [max(abs(a - b) for a, b in zip(lut.simulate(k, w, matrix, before[s]), after[s])) * 255 for s in spots]
        out.append((math.sqrt(sum(x * x for x in e) / len(e)), text))
    best = min(out)
    close = [text for rms, text in out if rms < best[0] + 0.5]          # 差不多一样准的，凭这两张照片分不出来
    lines = [f"比较了 {len(spots)} 处平坦的区域。各种假设下，与实拍相差多少（均方根，满幅 255）："]
    lines += [f"  {'→' if text in close else ' '} {rms:5.1f}  {text}" for rms, text in out]
    if best[0] < 8 and len(close) > 1:
        return lines + [f"结论：有 {len(close)} 种分不出来，照片里的颜色太少。请换一个颜色更丰富、有鲜艳红绿蓝的场景再拍"]
    lines.append("结论：" + (best[1] if best[0] < 8 else "都对不上。两张照片之间，场景、曝光或白平衡可能变了；没有变的话，说明还有没弄清楚的地方"))
    return lines
