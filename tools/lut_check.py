"""用两张实拍照片核对 LUT：同一个场景，一张没开，一张开着。

拿没开的那张算出应有的样子，和开着的那张比较。同时试几种“相机其实是另一种做法”的假设，每种都把四档强度试一遍，
哪种最吻合一看便知。两次拍摄的曝光差几个百分点不要紧，先估出来扣掉再比。
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image

import catalog

from . import lut

BLOCK, FLAT = 24, 9                 # 按 24x24 的小块取平均；两张里都平坦的块才算数，避开边缘和没对齐的地方
NUDGE, LIMIT = 0.05, 0.15           # 估两张的曝光差多少：拿亮 5% 的样子作比较；差到 15%，就不算同样曝光的两张了
PERCENT = tuple(f"{part * 100 // 256}%" for part in lut.STRENGTH)
RIGHT, BYPASS, NOTHING = "和电脑算的一样：照片按 BT.601，亮度经过 LUT", "亮度绕过了 LUT，只改了颜色", "LUT 没有生效"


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


def pick(name: str) -> list[lut.Lut]:
    """菜单里的名称，中文英文都行，或者一个 .cube 文件。
    文件给两份：先是看着像的那种，再是另一种。写卡时可以用 --vlog 或 --rec709 改过来，从文件上看不出。"""
    for item, raw in zip(catalog.LUTS, lut.builtin()):
        if name.replace(" ", "") in (n.replace(" ", "") for n in (item.name, catalog.english(item.name))):
            return [lut.Lut.unpack(raw)]
    path = Path(name)
    if not path.is_file():
        raise lut.LutError(f"没有叫“{name}”的内置 LUT，也没有这个文件。内置的有：{'、'.join(i.name for i in catalog.LUTS)}")
    text = path.read_text(encoding="utf-8", errors="replace")
    vlog = lut.made_for(path.stem, text) == "V-Log"
    return [lut.convert(text, vlog), lut.convert(text, not vlog)]


def _guesses(made: lut.Lut):
    """相机可能的做法，每种各按四档强度来一次：(说法, 第几档, 类型, 字, 系数)。给 V-Log 做的，相机不看强度，总是 100%，不写第几档。"""
    photo, video = made.tables
    for k in (None,) if made.vlog else range(len(PERCENT)):
        kind, words = photo.words(k or 0)
        yield RIGHT, k, kind, words, lut.MATRIX[0]
        yield "照片其实按 BT.709 处理", k, kind, words, lut.MATRIX[1]
        if kind == lut.ABSOLUTE:
            yield BYPASS, k, lut.CHROMA_ONLY, words, lut.MATRIX[0]
        yield "用成了录像的那一份表", k, *video.words(k or 0), lut.MATRIX[0]
    yield NOTHING, None, 0, (), lut.MATRIX[0]


def _tries(made: lut.Lut, scene: list, shot: list) -> list:
    """每种做法与实拍相差多少，从最吻合的排起：(误差, 说法, 第几档, 第二张的曝光差多少)。
    两次拍摄，曝光常会差几个百分点，25% 的 LUT 也不过改变这么多，混在一起就会认错。所以各自估出最合适的曝光差，扣掉再比。"""
    def brighter(v):                                    # V-Log 是对数，亮 5% 就是处处加同样多
        return v + lut.vlog(1 + NUDGE) - lut.vlog(1) if made.vlog else lut.shown(lut.light(v) * (1 + NUDGE))
    lit = [tuple(min(1, brighter(v)) for v in c) for c in scene]
    shot, out = [v for c in shot for v in c], []
    for text, k, *how in _guesses(made):
        plain, more = ([v for c in cells for v in lut.simulate(*how, c)] for cells in (scene, lit))
        gap, lift = ([b - a for a, b in zip(plain, other)] for other in (shot, more))
        n = sum(g * x for g, x in zip(gap, lift)) / (sum(x * x for x in lift) or 1)     # 最小二乘：差了几个“亮 5%”
        n = max(-LIMIT / NUDGE, min(LIMIT / NUDGE, n))
        e = [abs(g - n * x) * 255 for g, x in zip(gap, lift)]
        worst = list(map(max, e[::3], e[1::3], e[2::3]))                                # 每处看差得最多的那个通道
        out.append((math.sqrt(sum(x * x for x in worst) / len(worst)), text, k, round(n * NUDGE, 2)))
    return sorted(out, key=lambda t: t[0])


def compare(off: Path, on: Path, name: str) -> list[str]:
    """返回要显示的几行，最后一行是结论。"""
    (size, before), (size2, after) = _blocks(off), _blocks(on)
    if size != size2:
        raise lut.LutError("两张照片的大小不同")
    spots = sorted(set(before) & set(after))
    if len(spots) < 50:
        raise lut.LutError("能比较的平坦区域太少。请把相机放稳，拍颜色大块、对焦清楚的东西")
    spots = spots[::max(1, len(spots) // 3000)]
    scene, shot = ([photo[s] for s in spots] for photo in (before, after))

    # 文件有两份：另一份要明显更吻合，才换过去。“没有生效”两份里都有，比的时候不算它
    found = [_tries(made, scene, shot) for made in pick(name)]
    tries = min(found, key=lambda one: min(t[0] for t in one if t[1] != NOTHING) + 0.5 * (one is not found[0]))
    least, first, _, drift = tries[0]
    # 差不多一样准的，凭这两张照片分不出来。“没有生效”和最弱的一档本来就只差一点，要差得更多才算分得开
    likely = [t for t in tries if t[0] < least + max(0.5, least / 2 if NOTHING in (first, t[1]) else 0)]
    ways, fixed = {t[1] for t in likely}, all(t[2] is None for t in tries)

    lines, seen = [f"比较了 {len(spots)} 处平坦的区域。各种假设下，与实拍相差多少（均方根，满幅 255），"
                   + ("V-Log 的 LUT 固定 100% 强度，括号里是" if fixed else "括号里是最像的强度、") + "第二张的曝光比第一张高多少："], set()
    for rms, text, k, gain in tries:                    # 从最吻合的排起，每种做法只列一次，就是它最像的那一档
        if text not in seen:
            seen.add(text)
            part = "" if k is None else f"强度 {PERCENT[k]}，"
            lines.append(f"  {'→' if text in ways else ' '} {rms:5.1f}  {text}（{part}曝光 {gain + 0:+.0%}）")          # 加 0，不然会写成 -0%
    again = ("颜色越少，就越难分：请" if fixed else "强度越低、颜色越少，就越难分：请用 100% 的强度，") + "对着有鲜艳红绿蓝的场景再拍"
    def near(some):                                     # 这些做法最像的是哪几档
        return " 或 ".join(PERCENT[k] for k in sorted({t[2] for t in likely if t[1] in some} - {None}))
    strength = [] if fixed else [f"强度最像 {near(ways)}"]
    if least >= 6 or abs(drift) >= LIMIT:               # 拍摄带来的误差，扣掉曝光差以后剩不到 6
        said = "都对不上。相机里可能不是这个 LUT，或者两张照片之间场景、曝光、白平衡变了；都不是的话，说明还有没弄清楚的地方"
    elif ways == {NOTHING}:
        said = NOTHING
    elif NOTHING in ways:                               # 亮度绕过时灰色不变，也像没有生效
        on = " LUT 生效了" if fixed else f"强度 {near(ways - {BYPASS})}"
        maybe = dict.fromkeys(BYPASS if t[1] == BYPASS else on for t in likely if t[1] != NOTHING)
        said = f"分不出是{'，还是'.join(maybe)}，还是 {NOTHING}。{again}"
    elif ways == {RIGHT}:
        said = "。".join(["LUT 生效了，颜色和电脑算的一样", *strength])
    elif len(ways) == 1:
        said = "。".join(["LUT 生效了", *strength, f"但相机的做法和电脑想的不一样：{first}。请提 issue，附上上面这几行"])
    else:
        said = "，".join(["LUT 生效了", *strength, f"但打箭头的 {len(ways)} 种分不出来。{again}"])
    return [*lines, "结论：" + said]
