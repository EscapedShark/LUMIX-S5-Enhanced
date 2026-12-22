"""徕卡、哈苏、阿莱、理光和反转片风格的 LUT：一种风格一组参数，写成 luts/*.cube。

全部是模仿，不是厂商的数据，也没有和真机、真胶片对过色。每条的 says 写明依据：厂商自己的描述，或者摄影圈公认的特点。
以“标准”照片格调（或还原后的 V-Log）为起点，在 Oklab 里调：亮度、彩度、色相分开，互不牵连。

想改哪一种：改下面的参数，运行 .venv/bin/python -m tools.looks，再 ./s5 build（换算自动重做）。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace

from . import lut
from .lut import light, shown


# ---- 颜色空间 ----------------------------------------------------------------

def dot(m, v) -> tuple:
    return tuple(sum(a * b for a, b in zip(row, v)) for row in m)


CONE = ((0.4122214708, 0.5363325363, 0.0514459929), (0.2119034982, 0.6806995451, 0.1073969566), (0.0883024619, 0.2817188376, 0.6299787005))
LAB = ((0.2104542553, 0.7936177850, -0.0040720468), (1.9779984951, -2.4285922050, 0.4505937099), (0.0259040371, 0.7827717662, -0.8086757660))
CONE_BACK = ((4.0767416621, -3.3077115913, 0.2309699292), (-1.2684380046, 2.6097574011, -0.3413193965), (-0.0041960863, -0.7034186147, 1.7076147010))
LAB_BACK = ((1.0, 0.3963377774, 0.2158037573), (1.0, -0.1055613458, -0.0638541728), (1.0, -0.0894841775, -1.2914855480))


def oklab(rgb) -> tuple:
    return dot(LAB, [max(0.0, x) ** (1 / 3) for x in dot(CONE, [light(v) for v in rgb])])


def picture(lab) -> tuple:
    """回到屏幕上的 RGB。装不下的颜色向同样亮度的灰收，色相不变。"""
    rgb = dot(CONE_BACK, [x ** 3 for x in dot(LAB_BACK, lab)])
    gray = min(1.0, max(0.0, lab[0])) ** 3
    keep = 1.0
    for x in rgb:
        if x > 1.0:
            keep = min(keep, (1.0 - gray) / (x - gray))
        elif x < 0.0:
            keep = min(keep, gray / (gray - x))
    return tuple(shown(min(1.0, max(0.0, gray + (x - gray) * keep))) for x in rgb)


# ---- 风格 --------------------------------------------------------------------

RED, SKIN, YELLOW, GREEN, CYAN, BLUE, PINK = 28.0, 56.0, 103.0, 136.0, 195.0, 256.0, 345.0      # Oklab 里的色相


@dataclass(frozen=True)
class Hue:
    """对一段色相的改动，向两边平滑消失。"""
    at: float
    width: float
    turn: float = 0.0       # 转多少度：正数是 红→黄→绿→蓝→品红 的方向
    color: float = 1.0      # 彩度乘多少
    light: float = 1.0      # 亮度乘多少（只对有颜色的部分）
    gather: float = 0.0     # 向 at 收拢多少，让一段颜色更统一


@dataclass(frozen=True)
class Look:
    title: str
    says: str               # 依据
    contrast: float = 0.0   # 中间调的斜率增加多少
    gamma: float = 1.0      # 小于 1 提亮
    black: float = 0.0      # 黑抬高多少
    white: float = 1.0      # 白压到多少
    color: float = 1.0      # 彩度
    most: float = 0.30      # 彩度的上限，越接近越收
    dark: tuple = (0.0, 0.0)        # 暗部偏色：Oklab 的 a（正为品红，负为绿）、b（正为黄，负为蓝）
    bright: tuple = (0.0, 0.0)      # 亮部偏色
    hues: tuple = ()

    def tone(self, x: float) -> float:
        x = min(1.0, max(0.0, x)) ** self.gamma
        k = 2 * self.contrast
        x += k * x * (1 - x) * (2 * x - 1) * (1.0 if k > 0 else 0.8)
        x *= 1 - (1 - self.white) * x ** 4
        return x + self.black * (1 - x) ** 4

    def __call__(self, rgb) -> tuple:
        bright, a, b = oklab(rgb)
        level, chroma, hue = self.tone(bright), math.hypot(a, b), math.degrees(math.atan2(b, a))
        turn, color = 0.0, self.color
        some = chroma / (chroma + 0.03)                         # 越接近灰，色相越没有意义
        for h in self.hues:
            away = (hue - h.at + 180) % 360 - 180
            w = math.exp(-(away / h.width) ** 2)
            turn += w * (h.turn - h.gather * away)
            color *= 1 + w * (h.color - 1)
            level *= 1 + w * (h.light - 1) * some
        chroma *= color * (level / bright if bright > 0.05 and level < bright else 1.0) ** 0.5      # 压暗的地方颜色跟着收一点
        chroma /= (1 + (chroma / self.most) ** 4) ** 0.25
        hue = math.radians(hue + turn)
        a, b = chroma * math.cos(hue), chroma * math.sin(hue)
        x = min(1.0, max(0.0, level))
        low, high = (1 - x) ** 2 * min(1.0, x / 0.12), x * x * (1 - 0.75 * x ** 6)                 # 纯黑和纯白保持干净
        a += low * self.dark[0] + high * self.bright[0]
        b += low * self.dark[1] + high * self.bright[1]
        return picture((level, a, b))


@dataclass(frozen=True)
class Mono:
    """高反差黑白：亮度先按三色加权，再过一条陡的 S 形曲线。"""
    title: str
    says: str
    weights: tuple          # 红、绿、蓝各占多少
    steep: float
    middle: float

    def __call__(self, rgb) -> tuple:
        def s(x): return 1 / (1 + math.exp(-self.steep * (x - self.middle)))
        x = sum(w * v for w, v in zip(self.weights, rgb))
        return ((s(x) - s(0)) / (s(1) - s(0)),) * 3


LEICA_CLASSIC = Look(
    "Leica Classic style", "徕卡对 Leica Classic 的描述：高反差、柔和的饱和度、暖色、略微褪色",
    contrast=0.17, gamma=1.02, black=0.035, white=0.975, color=0.84, dark=(-0.005, -0.004), bright=(0.004, 0.014),
    hues=(Hue(RED, 22, turn=-1, color=1.08, light=0.97), Hue(SKIN, 22, color=1.08, light=1.01), Hue(GREEN, 36, turn=-5, color=0.88, light=0.96), Hue(BLUE, 36, turn=-9, color=0.88, light=0.95)))
HASSELBLAD_NATURAL = Look(
    "Hasselblad Natural style", "哈苏对 HNCS 的描述：真实的反差、充实的饱和度，肤色一类细微的过渡从亮到暗都平滑",
    contrast=0.06, gamma=0.98, white=0.985, color=1.04, most=0.28, bright=(0.0, 0.002),
    hues=(Hue(RED, 18, turn=-2), Hue(SKIN, 18, color=0.96, light=1.015, gather=0.3), Hue(YELLOW, 22, color=0.94), Hue(GREEN, 36, turn=1, color=0.90, light=0.97), Hue(BLUE, 34, turn=-7, color=1.02, light=0.96)))
ARRI_CLASSIC = Look(
    "ARRI Classic 709 style", "模仿 ALEXA Classic 709（K1S1）：反差柔和、高光慢慢收、浓艳的颜色收敛、肤色偏暖",
    contrast=-0.07, gamma=0.99, black=0.012, white=0.95, color=0.90, most=0.215, dark=(-0.002, -0.003), bright=(0.002, 0.006),
    hues=(Hue(RED, 22, turn=2, color=0.98), Hue(SKIN, 22, color=1.06, light=1.01), Hue(YELLOW, 22, turn=-4, color=0.90), Hue(GREEN, 38, turn=-6, color=0.80, light=0.96), Hue(BLUE, 36, turn=-10, color=0.88, light=0.96), Hue(PINK, 30, color=0.86)))

LOOKS = {
    "leica-classic": LEICA_CLASSIC,
    "leica-contemporary": Look(
        "Leica Contemporary style", "徕卡对 Leica Contemporary 的描述：明亮的暗部、自然的颜色、轻微偏红，适合柔和的人像",
        contrast=0.05, gamma=0.88, black=0.012, white=0.985, color=0.98, dark=(0.005, 0.001), bright=(0.006, 0.002),
        hues=(Hue(SKIN, 24, turn=-3, color=0.95, light=1.015), Hue(GREEN, 36, turn=-1, color=0.88), Hue(BLUE, 34, turn=-3, color=0.94))),
    "leica-eternal": Look(
        "Leica Eternal style", "徕卡对 Leica Eternal 的描述：强烈的反差、大胆的饱和度，带品红",
        contrast=0.25, color=1.17, dark=(0.008, -0.007), bright=(0.010, -0.002),
        hues=(Hue(RED, 24, turn=-4, color=1.05), Hue(SKIN, 24, color=0.88), Hue(GREEN, 36, turn=2, color=0.92, light=0.95), Hue(BLUE, 36, turn=5, color=1.04, light=0.95))),
    "leica-chrome": Look(
        "Leica Chrome style", "徕卡对 Leica Chrome 的描述：收敛的色彩，突出细微的反差",
        contrast=0.13, gamma=1.05, black=0.018, white=0.965, color=0.66, dark=(-0.003, -0.007), bright=(0.0, 0.004),
        hues=(Hue(RED, 24, turn=-1, color=1.22), Hue(SKIN, 22, color=1.10), Hue(GREEN, 36, turn=-4, color=0.90, light=0.96), Hue(BLUE, 36, turn=-8, color=0.94, light=0.94))),
    "hasselblad-natural": HASSELBLAD_NATURAL,
    "hasselblad-radiance": Look(
        "Hasselblad Radiance style", "哈苏大师滤镜“明艳”的描述：明亮的糖果色，浓郁的蓝天和建筑",
        contrast=0.06, gamma=0.89, color=1.20, bright=(0.004, 0.001),
        hues=(Hue(SKIN, 24, color=0.84, light=1.01), Hue(GREEN, 36, color=0.90), Hue(BLUE, 38, turn=-6, color=1.14, light=0.98), Hue(PINK, 40, color=1.06, light=1.02))),
    "hasselblad-serenity": Look(
        "Hasselblad Serenity style", "哈苏大师滤镜“静谧”的描述：东方人像，带禅意",
        contrast=-0.10, gamma=0.92, black=0.045, white=0.965, color=0.72, dark=(-0.007, -0.006), bright=(-0.003, 0.002),
        hues=(Hue(SKIN, 26, color=1.14, light=1.015, gather=0.2), Hue(GREEN, 38, turn=8, color=0.84), Hue(BLUE, 36, turn=-12, color=0.90))),
    "hasselblad-emerald": Look(
        "Hasselblad Emerald style", "哈苏大师滤镜“翡翠”的描述：自然风光，浓烈鲜活的色调",
        contrast=0.17, gamma=1.02, color=1.10, dark=(-0.009, -0.002), bright=(-0.001, 0.005),
        hues=(Hue(SKIN, 24, color=0.92), Hue(GREEN, 42, turn=9, color=1.06, light=0.94), Hue(BLUE, 38, turn=-14, color=1.05, light=0.94))),
    "arri-classic": ARRI_CLASSIC,
    "arri-soft": replace(
        ARRI_CLASSIC, title="ARRI Soft style", says="在“阿莱经典”的基础上反差再低一些、暗部再亮一些，接近 ALEXA 35 宽容度大的观感",
        contrast=-0.16, gamma=0.93, black=0.022, white=0.955, color=0.93),
    "arri-film": replace(
        ARRI_CLASSIC, title="ARRI Film Print style", says="“阿莱经典”的颜色，加上电影拷贝片的反差：暗部偏青、亮部偏琥珀色",
        contrast=0.15, gamma=1.02, black=0.018, white=0.96, color=0.94, dark=(-0.012, -0.011), bright=(0.006, 0.017)),
}

LOOKS.update({
    # 理光 GR 的影像控制。正片是旧项目的公式，在 luts/ricoh-positive.cube
    "ricoh-negative": Look(
        "Ricoh Negative Film style", "公认的特点：反差柔和、颜色偏淡，整体带一点黄绿，肤色温和",
        contrast=-0.05, gamma=0.95, black=0.035, white=0.965, color=0.80, dark=(-0.005, 0.001), bright=(-0.003, 0.012),
        hues=(Hue(RED, 22, turn=0, color=1.02), Hue(SKIN, 22, color=1.10, light=1.01), Hue(GREEN, 38, turn=-5, color=0.88), Hue(BLUE, 38, turn=-14, color=0.84, light=0.98))),
    "ricoh-bleach": Look(
        "Ricoh Bleach Bypass style", "理光对 Bleach Bypass 的描述：降低鲜艳度，提高反差",
        contrast=0.28, gamma=1.0, white=0.99, color=0.44, dark=(-0.002, -0.005), bright=(-0.001, 0.003),
        hues=(Hue(RED, 26, color=1.10), Hue(SKIN, 24, color=1.15), Hue(BLUE, 36, turn=-6, light=0.95))),
    "ricoh-retro": Look(
        "Ricoh Retro style", "公认的特点：像褪了色的老照片，发黄、反差低、黑色浮起来",
        contrast=-0.12, gamma=0.97, black=0.075, white=0.935, color=0.62, dark=(0.004, 0.006), bright=(0.003, 0.030),
        hues=(Hue(RED, 26, turn=4, color=1.08), Hue(SKIN, 24, color=1.05), Hue(GREEN, 38, turn=-10, color=0.86), Hue(BLUE, 40, turn=-18, color=0.72))),
    "ricoh-cross": Look(
        "Ricoh Cross Process style", "理光对 Cross Process 的描述：颜色与实际相差很大。按最常见的样子：亮部黄绿，暗部蓝紫，反差强",
        contrast=0.24, color=1.10, dark=(0.010, -0.055), bright=(-0.032, 0.044),
        hues=(Hue(SKIN, 24, color=0.94), Hue(GREEN, 38, color=1.08), Hue(BLUE, 38, turn=-10, color=0.95))),
    "ricoh-cinema-yellow": Look(
        "Ricoh Cinema Yellow style", "理光对 Cinema (Yellow) 的描述：庄重的感觉。按黄调电影的样子：琥珀色的亮部，颜色收敛",
        contrast=0.08, gamma=1.04, black=0.020, white=0.95, color=0.76, dark=(0.002, 0.005), bright=(0.005, 0.030),
        hues=(Hue(RED, 22, turn=0, color=1.08), Hue(SKIN, 22, color=1.08), Hue(GREEN, 38, turn=-9, color=0.86, light=0.97), Hue(BLUE, 38, turn=-14, color=0.80, light=0.95))),
    "ricoh-cinema-green": Look(
        "Ricoh Cinema Green style", "理光对 Cinema (Green) 的描述：偏冷的效果。按绿调电影的样子：整体泛青绿，颜色收敛",
        contrast=0.06, gamma=1.01, black=0.025, white=0.955, color=0.76, dark=(-0.018, -0.005), bright=(-0.015, 0.006),
        hues=(Hue(RED, 24, color=0.96), Hue(SKIN, 24, color=1.06), Hue(GREEN, 38, turn=5, color=0.94), Hue(BLUE, 38, turn=-14, color=0.90, light=0.96))),
    "ricoh-mono": Mono("Ricoh Hi-Contrast B&W style", "理光的 Hi-Contrast B&W：黑白，反差极强，灰很少", (0.34, 0.54, 0.12), 8.5, 0.50),

    # 反转片。Velvia 是旧项目的公式，在 luts/fuji-velvia.cube
    "fuji-provia": Look(
        "Fujichrome Provia 100F style", "富士对 Provia 100F 的描述：饱和度和反差居中，适合各种题材",
        contrast=0.13, color=1.08, dark=(0.0, -0.006), bright=(0.0, -0.001),
        hues=(Hue(RED, 22, color=1.03), Hue(SKIN, 22, color=0.94, light=1.01), Hue(GREEN, 36, turn=3, color=0.96, light=0.97), Hue(BLUE, 36, turn=-2, color=1.08, light=0.95))),
    "fuji-astia": Look(
        "Fujichrome Astia 100F style", "富士对 Astia 100F 的描述：100F 系列里颜色最收敛、影调最柔和，肤色过渡平滑自然",
        contrast=-0.02, gamma=0.95, black=0.006, white=0.985, color=0.94, dark=(0.002, -0.002), bright=(0.003, 0.001),
        hues=(Hue(RED, 18, turn=-2, color=1.04), Hue(SKIN, 18, turn=-2, color=0.94, light=1.02, gather=0.25), Hue(GREEN, 36, color=0.92), Hue(BLUE, 34, turn=-3, color=1.02, light=0.98))),
    "kodak-k64": Look(
        "Kodachrome 64 style", "公认的特点：反差高但颜色不浮夸，红色深而厚，黄色暖，蓝天偏青偏暗，暗部发冷",
        contrast=0.20, gamma=1.04, white=0.975, color=0.93, dark=(-0.003, -0.011), bright=(0.004, 0.010),
        hues=(Hue(RED, 24, turn=-1, color=1.17, light=0.94), Hue(SKIN, 22, color=1.03), Hue(YELLOW, 22, turn=-5, color=1.10), Hue(GREEN, 36, turn=-3, color=0.80, light=0.93), Hue(BLUE, 36, turn=-9, color=0.98, light=0.91))),
    "kodak-e100": Look(
        "Ektachrome E100 style", "使用者的描述：颜色中性，反差柔和，微微偏品红，亮部和暗部都留得住细节",
        contrast=0.05, gamma=0.97, white=0.99, color=1.05, dark=(0.005, -0.008), bright=(0.002, -0.002),
        hues=(Hue(SKIN, 22, turn=-2, color=0.93, light=1.01), Hue(GREEN, 36, turn=2, color=0.92), Hue(BLUE, 36, color=1.06, light=0.97))),
    "kodak-e100vs": Look(
        "Ektachrome E100VS style", "柯达对 E100VS 的描述：适合要求鲜亮、有戏剧性的颜色；白、灰和肤色仍然干净",
        contrast=0.18, color=1.24, bright=(0.0, 0.003),
        hues=(Hue(RED, 22, color=1.05), Hue(SKIN, 24, color=0.80), Hue(YELLOW, 22, color=1.05), Hue(GREEN, 36, color=0.98, light=0.95), Hue(BLUE, 36, turn=-3, color=1.10, light=0.92))),
})


# ---- 给 V-Log 画面用的 ---------------------------------------------------------

TO_709 = lut._inverse4([[*row, 0.0] for row in lut.GAMUT] + [[0.0, 0.0, 0.0, 1.0]])             # V-Gamut -> BT.709，线性
WIDE = ((1.09200165, -0.10067378, 0.00867213), (-0.07265852, 0.98377351, 0.08888500), (-0.01494548, 0.05342590, 0.96151959))   # V-Gamut -> ARRI 广色域 3
WIDE_TO_709 = ((1.617523, -0.537287, -0.080237), (-0.070573, 1.334613, -0.264040), (-0.021102, -0.226954, 1.248056))          # 阿莱公开的矩阵


def scene(v: float) -> float:
    """V-Log 的数值 → 场景里的光，18% 灰为 0.18。"""
    return (v - 0.125) / 5.6 if v < 0.181 else 10 ** ((v - 0.598206) / 0.241514) - 0.00873


def film(x: float, middle: float, slope: float) -> float:
    """场景里的光 → 屏幕上的数值。灰卡在 middle 左右；slope 越小反差越柔和，高光收得越慢。
    这样的曲线没有陡的地方，硬件每个轴只有 9 个点也跟得上。"""
    y = 1 / (1 + math.exp(math.log(1 / middle - 1) - slope * math.log2(max(1e-6, x) / 0.18)))
    return min(1.0, max(0.0, y - 0.012) / 0.97)


def develop(rgb, middle=0.47, slope=0.70) -> tuple:
    """换到 BT.709 再过曲线。逐个通道过，亮的肤色会发黄，所以一半按整体亮度过，色相不变。"""
    x = [max(1e-6, v) for v in dot([row[:3] for row in TO_709[:3]], [scene(v) for v in rgb])]
    y = 0.2126 * x[0] + 0.7152 * x[1] + 0.0722 * x[2]
    whole = light(film(y, middle, slope))
    return tuple(shown(min(1.0, 0.5 * light(film(v, middle, slope)) + 0.5 * whole * v / y)) for v in x)


def alexa(rgb) -> tuple:
    """阿莱的次序：在自己的广色域里逐个通道过曲线，再换到 BT.709。"""
    wide = [light(film(x, 0.45, 0.60)) for x in dot(WIDE, [scene(v) for v in rgb])]
    return tuple(shown(min(1.0, max(0.0, x))) for x in dot(WIDE_TO_709, wide))


V_LOG = {
    "vlog-leica": ("V-Log to Leica Classic style", LEICA_CLASSIC, develop),
    "vlog-hasselblad": ("V-Log to Hasselblad Natural style", HASSELBLAD_NATURAL, develop),
    "vlog-arri": ("V-Log to ARRI Classic 709 style", replace(ARRI_CLASSIC, contrast=0.0, gamma=1.0, black=0.0, white=1.0), alexa),
}


# ---- 写文件 ------------------------------------------------------------------

def cube(title, note, look, side, low=0.0, high=1.0) -> str:
    at = [low + (high - low) * i / (side - 1) for i in range(side)]
    rows = ["%.5f %.5f %.5f" % look((r, g, b)) for b in at for g in at for r in at]
    limits = [f"DOMAIN_MIN {low} {low} {low}", f"DOMAIN_MAX {high} {high} {high}"] if (low, high) != (0.0, 1.0) else []
    return "\n".join([f'TITLE "{title}"', f"# 来源：tools/looks.py 的公式。{note}", f"LUT_3D_SIZE {side}", *limits, *rows, ""])


def main() -> None:
    for name, look in LOOKS.items():
        (lut.BUILTIN / f"{name}.cube").write_text(cube(look.title, look.says, look, 13), encoding="utf-8")
    for name, (title, look, first) in V_LOG.items():
        (lut.BUILTIN / f"{name}.cube").write_text(cube(title, look.says, lambda c, a=look, b=first: a(b(c)), 25, 0.1, 0.95), encoding="utf-8")
    print(f"写好 {len(LOOKS) + len(V_LOG)} 个")


if __name__ == "__main__":
    main()
