"""三维 LUT：读 .cube，换算成相机图像处理硬件用的格式。

硬件就是原厂创意滤镜用的那一级，在 YCbCr 里工作：Y、Cb、Cr 各取 9 个点，一共 729 个，中间按三线性插值。
每个点存三个 6 位数，有两种含义：
  差值（标志 15）   输出 = 输入 + 差，单位是满幅的 1/256，最多 ±31：很细，但改动的幅度有限；
  绝对值（标志 7）  输出 = 值 × 4/256：什么都能表示，但每一步是 4/256。最大 63 × 4 = 252 到不了满幅，所以看到标志 7，
                   原厂在下一级把亮度乘 0x83/0x80 补回来，这里一起算进去。
还有标志 5，也是绝对值，但亮度绕过这一级：原厂只用在不改亮度的表上（单点色彩），我们不用。
照片（JPEG）和录像从 RGB 换算到 YCbCr 的系数不同，所以每个 LUT 算两份。哪一种误差小就用哪一种。
"""
from __future__ import annotations

import math
import random
import re
import struct
import zlib
from dataclasses import dataclass
from functools import lru_cache
from itertools import product
from pathlib import Path

from . import font, layout

ROOT = Path(__file__).resolve().parent.parent
BUILTIN = ROOT / "luts"                         # 内置 LUT 的 .cube
STORE = ROOT / "firmware/features/luts.bin"     # 换算好的结果，随源码入库，构建时不必重算
VERSION = 5                                     # 改了换算方法就加一，让 STORE 重算

SIDE, NODES, STEP = 9, 729, 32                  # 每个轴 9 个点，相隔 32/256
BANKS = (125, 100, 100, 80, 100, 80, 80, 64)    # 硬件分 8 组存放
ORDER_AT = 0x070C7A82                           # 原厂打包函数用的次序表：每组 125 个半字，值为 (Y*9 + Cb)*9 + Cr
MATRIX = ((0.299, 0.114), (0.2126, 0.0722))     # 照片为 BT.601，录像和取景为 BT.709：R 和 B 占亮度的比例
STRENGTH = (256, 192, 128, 64)                  # 菜单里的强度档：100%、75%、50%、25%
LEAST, MOST = -31, 31                           # 原厂的差值表只用到这个范围
CHROMA_ONLY, ABSOLUTE, DIFFERENCE = 5, 7, 15    # 标志
LUMA = 4 * 0x83 / 0x80                          # 绝对值里，亮度每一步是多少（1/256），已含下一级的增益
RECORD = struct.Struct(f"<BBBBB5s{2 * NODES * 3}b")
CARD_HEAD, CARD_MAGIC, CARD_NAME = struct.Struct("<4I"), 0x4C355335, 32      # "5S5L"


class LutError(RuntimeError):
    pass


@lru_cache(maxsize=1)
def nodes() -> tuple:
    """硬件存放次序里，每个位置对应哪个点 (Y, Cb, Cr)，各为 0..8。

    按三个数的奇偶分成 8 组，这样插值用到的 8 个点总在不同的组里，一次就能都取出来。每组里先放三个数都不到 8 的，再放有 8 的：
    先是只有一个的，次序是 Y、Cb、Cr，再是有两个的、三个的。测试拿它和原厂镜像里的次序表（ORDER_AT）比过，一个不差。"""
    def place(p):
        edge = [v == SIDE - 1 for v in p]
        return [v % 2 for v in p], sum(edge), [not e for e in edge], p
    return tuple(sorted(product(range(SIDE), repeat=3), key=place))


def _add(numbers) -> float:
    """从左到右一个一个加。不用 sum()：Python 3.12 起它换了加法，最后一位不一样，同一个 LUT 换算出来会差一格。"""
    total = 0.0
    for x in numbers:
        total += x
    return total


# ---- .cube -----------------------------------------------------------------

@dataclass(frozen=True)
class Cube:
    size: int
    data: tuple                                 # R 变化最快；每项 (r, g, b)
    low: tuple = (0.0, 0.0, 0.0)
    high: tuple = (1.0, 1.0, 1.0)

    def at(self, rgb) -> tuple:
        """三线性插值。输入输出都是 0..1。"""
        n, base, part = self.size, 0, []
        for v, lo, hi, stride in zip(rgb, self.low, self.high, (1, n, n * n)):
            x = min(1.0, max(0.0, (v - lo) / (hi - lo))) * (n - 1)
            k = min(n - 2, int(x))
            base += k * stride
            part.append((x - k, stride))
        out = [0.0, 0.0, 0.0]
        (fr, sr), (fg, sg), (fb, sb) = part
        for wb, ob in ((1 - fb, 0), (fb, sb)):
            for wg, og in ((1 - fg, 0), (fg, sg)):
                for wr, o in ((1 - fr, 0), (fr, sr)):
                    w = wb * wg * wr
                    if w:
                        c = self.data[base + ob + og + o]
                        out[0] += w * c[0]
                        out[1] += w * c[1]
                        out[2] += w * c[2]
        return tuple(min(1.0, max(0.0, v)) for v in out)


def _lines(text: str):
    """去掉文件开头的 BOM 和注释之后，每个有内容的行：(行号, 内容)。"""
    for number, raw in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        line = raw.split("#")[0].strip()
        if line:
            yield number, line


def parse(text: str) -> Cube:
    size, low, high, data = 0, (0.0,) * 3, (1.0,) * 3, []
    for number, line in _lines(text):
        word, *rest = line.split()
        if word.upper().startswith("TITLE"):
            continue
        try:
            if word == "LUT_3D_SIZE":
                size = int(rest[0])
            elif word == "DOMAIN_MIN":
                low = tuple(map(float, rest))
            elif word == "DOMAIN_MAX":
                high = tuple(map(float, rest))
            elif word == "LUT_3D_INPUT_RANGE":
                low, high = (float(rest[0]),) * 3, (float(rest[1]),) * 3
            elif word == "LUT_1D_SIZE":
                raise LutError("只有一维曲线，或者一维和三维混合，不支持")
            elif re.match(r"[-+.\d]", word):
                data.append((float(word), float(rest[0]), float(rest[1])))
        except (ValueError, IndexError):
            raise LutError(f"第 {number} 行看不懂：{line[:40]}") from None
    if not 2 <= size <= 129 or len(data) != size ** 3:
        raise LutError(f"不是完整的三维 .cube：LUT_3D_SIZE 是 {size}，有 {len(data)} 行数据")
    most = max(map(max, data))
    if most > 16:                               # 别的格式也写 LUT_3D_SIZE：相机的“LUT查看助手”用的 .vlt，数值到 4095
        raise LutError(f"数值最大到 {most:g}，.cube 里应当是 0 到 1。像是 .vlt 这类别的格式，请先换算成 .cube")
    numbers = (*low, *high, *(x for c in data for x in c))
    if len(low) != 3 or len(high) != 3 or not all(map(math.isfinite, numbers)) or not all(0 < b - a < math.inf for a, b in zip(low, high)):
        raise LutError("输入范围或数据有误")
    return Cube(size, tuple(data), low, high)


# ---- 颜色 ------------------------------------------------------------------

def to_ycc(rgb, matrix):
    kr, kb = matrix
    r, g, b = rgb
    y = kr * r + (1 - kr - kb) * g + kb * b
    return y, (b - y) / (2 - 2 * kb) + 0.5, (r - y) / (2 - 2 * kr) + 0.5


def to_rgb(ycc, matrix):
    kr, kb = matrix
    y, cb, cr = ycc
    r, b = y + (cr - 0.5) * (2 - 2 * kr), y + (cb - 0.5) * (2 - 2 * kb)
    return r, (y - kr * r - kb * b) / (1 - kr - kb), b


def corners(ycc) -> list:
    """硬件插值用到的 8 个点和各自的权。点的编号为 (Y*9 + Cb)*9 + Cr。"""
    base, part = 0, []
    for v, stride in zip(ycc, (81, 9, 1)):
        x = min(1.0, max(0.0, v)) * (SIDE - 1)
        k = min(SIDE - 2, int(x))
        base += k * stride
        part.append(((0, 1 - x + k), (stride, x - k)))
    return [(base + a + b + c, p * q * r) for a, p in part[0] for b, q in part[1] for c, r in part[2] if p * q * r > 0]


# V-Log 的定义（松下公开的公式），以及 V-Gamut 与 BT.709 之间的换算
GAMUT = ((0.585196, 0.322642, 0.092162), (0.078588, 0.819627, 0.101784), (0.022794, 0.114217, 0.862989))     # 709 -> V-Gamut，线性


def vlog(x: float) -> float:
    return 5.6 * x + 0.125 if x < 0.01 else 0.241514 * math.log10(x + 0.00873) + 0.598206


def light(v: float) -> float:
    """屏幕上的数值 → 光。"""
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def shown(x: float) -> float:
    return 12.92 * x if x <= 0.0031308 else 1.055 * x ** (1 / 2.4) - 0.055


# 真实画面里到处都是、差一点就看得出来的颜色，以及它们的分量
COMMON = (
    ((230, 185, 155), 4.0), ((190, 140, 110), 4.0), ((110, 72, 52), 4.0),                                   # 肤色
    ((110, 155, 205), 2.0), ((60, 105, 170), 2.0), ((170, 200, 228), 2.0), ((50, 100, 120), 2.0),           # 天空、水
    ((85, 115, 50), 2.0), ((45, 70, 35), 2.0), ((120, 150, 65), 2.0),                                       # 草木
    ((190, 35, 45), 2.0), ((235, 195, 40), 2.0), ((175, 150, 120), 2.0),                                    # 花、沙土
)


def _near(rnd, spread):
    """中间多、两边少的随机数，不用数学库，各平台结果一致。"""
    return (rnd.random() + rnd.random() + rnd.random() - 1.5) * 2 * spread


def _scene(rnd, spread) -> tuple:
    """V-Log 画面里的一个颜色：场景亮度跨越 10 档，spread 为饱和的程度。"""
    light = 2 ** (rnd.random() * 10 - 7.5)
    c = [max(0.0, light * (1 + _near(rnd, spread))) for _ in range(3)]
    return tuple(min(1.0, vlog(_add(k * x for k, x in zip(row, c)))) for row in GAMUT)


def _picture(rnd) -> tuple:
    """普通画面里的一个颜色。"""
    light = rnd.random()
    return tuple(min(1.0, max(0.0, light + _near(rnd, 0.14))) for _ in range(3))


def _common(rnd, for_vlog: bool, each: int) -> list:
    """常见颜色在不同曝光下的样子：比正常暗 3 档到亮 2 档，每次略有不同。"""
    out = []
    for color, weight in COMMON:
        for _ in range(each):
            bright = 2 ** (rnd.random() * 5 - 3)
            c = [light(v / 255) * bright * (1 + _near(rnd, 0.06)) for v in color]
            if for_vlog:
                out.append((tuple(min(1.0, vlog(_add(k * x for k, x in zip(row, c)))) for row in GAMUT), weight))
            elif max(c) <= 1:
                out.append((tuple(shown(x) for x in c), weight))
    return out


@lru_cache(maxsize=4)
def samples(for_vlog: bool, seed: int) -> tuple:
    """拿来拟合（seed 为 1）和打分的颜色，每项 (颜色, 权)。说了算的是灰、低饱和的颜色和 COMMON 里的颜色；
    非常饱和的颜色也要有，权小一些：9 个点顾不过来时，宁可让它们差一点。"""
    rnd, n = random.Random(seed), 5000 if seed == 1 else 1200
    common = _common(random.Random(seed + 100), for_vlog, n // 25)
    if for_vlog:
        grays = [((v / 64,) * 3, 8.0) for v in range(8, 59)]
        return tuple(grays + common + [(_scene(rnd, 0.2 if k % 2 else 0.35), 1.0) for k in range(n)] + [(_scene(rnd, 0.6), 0.15) for _ in range(n // 5)])
    side = 13 if seed == 1 else 7
    grays = [((v / 64,) * 3, 6.0) for v in range(65)]
    cube = [((r / (side - 1), g / (side - 1), b / (side - 1)), 0.15) for r in range(side) for g in range(side) for b in range(side)]
    return tuple(grays + common + [(_picture(rnd), 1.0) for _ in range(n)] + cube)


# ---- 拟合 ------------------------------------------------------------------

class Fitter:
    """最小二乘：729 个点取什么值，插值出来的颜色最接近目标。单位为 1/256。

    先拟合一个整体的线性变化（例如饱和度减半），再拟合剩下的部分。硬件的点有一大半落在色域以外，那里没有样本，
    剩下的部分由相邻的点平滑地延伸过去；整体的变化已经在线性部分里，所以黑白 LUT 的角落也是纯灰。"""
    SMOOTH = 0.02

    def __init__(self, matrix, for_vlog: bool):
        self.matrix = matrix
        self.colors = [(c, weight, corners(to_ycc(c, matrix))) for c, weight in samples(for_vlog, 1)]
        rows = [{} for _ in range(NODES)]
        for _, weight, spots in self.colors:
            for n, a in spots:
                for m, b in spots:
                    rows[n][m] = rows[n].get(m, 0.0) + weight * a * b
        for n in range(NODES):
            for stride, at in ((81, n // 81), (9, n // 9 % 9), (1, n % 9)):
                for m in ([n - stride] if at > 0 else []) + ([n + stride] if at < SIDE - 1 else []):
                    rows[n][n] = rows[n].get(n, 0.0) + self.SMOOTH
                    rows[n][m] = rows[n].get(m, 0.0) - self.SMOOTH
        self.own = [rows[n].pop(n) for n in range(NODES)]
        self.others = [tuple(r.items()) for r in rows]
        self.places = [(1.0, *(_place(c, n) / 256 for c in range(3))) for n in range(NODES)]
        self.inputs = [(1.0, *to_ycc(c, matrix)) for c, _, _ in self.colors]
        self.inverse = _inverse4([[_add(w * v[i] * v[j] for (_, w, _), v in zip(self.colors, self.inputs)) for j in range(4)] for i in range(4)])

    def split(self, look) -> tuple:
        """（线性部分在各个点上的值，剩下的部分投到各个点上），每个通道一份。"""
        moves = [[(b - a) * 256 for a, b in zip(v[1:], to_ycc(look(c), self.matrix))] for (c, _, _), v in zip(self.colors, self.inputs)]
        lines, wanted = [], [[0.0] * NODES for _ in range(3)]
        for c in range(3):
            right = [_add(w * v[i] * d[c] for (_, w, _), v, d in zip(self.colors, self.inputs, moves)) for i in range(4)]
            k = [_add(a * b for a, b in zip(row, right)) for row in self.inverse]
            lines.append([_add(a * b for a, b in zip(k, p)) for p in self.places])
            for (_, weight, spots), v, d in zip(self.colors, self.inputs, moves):
                rest = (d[c] - _add(a * b for a, b in zip(k, v))) * weight
                for n, w in spots:
                    wanted[c][n] += w * rest
        return lines, wanted

    def solve(self, lines, wanted, allow=None, start=None, sweeps=30) -> list:
        """逐点改进，返回每个点总共要移动多少。allow(通道, 点, 值) 给出最近的允许值，用来直接在整数里求解。"""
        out = []
        for c, (line, want) in enumerate(zip(lines, wanted)):
            v = [a - b for a, b in zip(start[c], line)] if start else [0.0] * NODES
            for _ in range(sweeps):
                for n in range(NODES):
                    x = (want[n] - _add(w * v[m] for m, w in self.others[n])) / self.own[n]
                    v[n] = allow(c, n, x + line[n]) - line[n] if allow else x
            out.append([a + b for a, b in zip(v, line)])
        return out


def _inverse4(m) -> list:
    """4x4 矩阵求逆，高斯消元。"""
    rows = [list(r) + [float(i == j) for j in range(4)] for i, r in enumerate(m)]
    for i in range(4):
        best = max(range(i, 4), key=lambda r: abs(rows[r][i]))
        rows[i], rows[best] = rows[best], rows[i]
        rows[i] = [x / rows[i][i] for x in rows[i]]
        for r in range(4):
            if r != i:
                rows[r] = [a - rows[r][i] * b for a, b in zip(rows[r], rows[i])]
    return [r[4:] for r in rows]


@lru_cache(maxsize=4)
def fitter(matrix, for_vlog) -> Fitter:
    return Fitter(matrix, for_vlog)


def _place(c, n) -> int:
    """第 n 个点在通道 c 上的位置，单位 1/256。"""
    return (n // 81, n // 9 % 9, n % 9)[c] * STEP


def _small(c, n, x) -> int:
    return max(LEAST, min(MOST, round(x)))


def _coarse(c, n, x) -> float:
    at, step = _place(c, n), 4 if c else LUMA
    return max(0, min(63, round((at + x) / step))) * step - at


@dataclass(frozen=True)
class Table:
    """一套系数下的 729 个点。move 按硬件的存放次序，每项 (Y, Cb, Cr) 要移动多少 << shift。"""
    shift: int
    absolute: int                               # 第 k 位为 1：强度档 k 用绝对值
    move: tuple
    error: tuple = ()                           # 满强度时的误差（均方根、95%），0..255 的刻度

    def words(self, strength: int) -> tuple:
        """相机写进硬件的 729 个字，与 firmware/features/lut.c 的算法一致。返回 (类型, 字)。"""
        absolute, out = self.absolute >> strength & 1, []
        for node, move in zip(nodes(), self.move):
            word = 0
            for c, (at, d) in enumerate(zip(node, move)):
                d = ((d << self.shift) * STRENGTH[strength] + 128) >> 8
                if absolute:
                    to = at * STEP + d
                    v = max(0, min(63, (to + 2) >> 2 if c else (to * 0x80 + 2 * 0x83) // (4 * 0x83)))
                else:
                    v = max(LEAST, min(MOST, d)) & 63
                word = word << 6 | v
            out.append(word)
        return (ABSOLUTE if absolute else DIFFERENCE), tuple(out)


def simulate(kind: int, words, matrix, rgb) -> tuple:
    """硬件会输出什么颜色：最后一级按 0..1 截断。"""
    if kind == 0:
        return tuple(rgb)
    ycc = to_ycc(rgb, matrix)
    values = _unpacked(tuple(words), kind)
    out = list(ycc) if kind == DIFFERENCE else [0.0, 0.0, 0.0]
    for n, w in corners(ycc):
        v = values[n]
        for c in range(3):
            out[c] += w * v[c]
    if kind == CHROMA_ONLY:
        out[0] = ycc[0]
    return tuple(min(1.0, max(0.0, x)) for x in to_rgb([min(1.0, max(0.0, x)) for x in out], matrix))


@lru_cache(maxsize=64)
def _unpacked(words, kind) -> tuple:
    out = [None] * NODES
    for (y, b, r), word in zip(nodes(), words):
        v = word >> 12 & 63, word >> 6 & 63, word & 63
        out[(y * 9 + b) * 9 + r] = tuple(((x ^ 32) - 32) / 256 for x in v) if kind == DIFFERENCE else (v[0] * LUMA / 256, v[1] / 64, v[2] / 64)
    return tuple(out)


def errors(kind, words, matrix, look, colors) -> tuple:
    """每个颜色取三个通道里最大的误差，返回（均方根、95% 的颜色不超过多少），0..255 的刻度。"""
    e = sorted((max(abs(a - b) for a, b in zip(simulate(kind, words, matrix, c), look(c))) * 255, w) for c, w in colors)
    total, so_far = _add(w for _, w in e), 0.0
    for most, w in e:
        so_far += w
        if so_far >= 0.95 * total:
            break
    return math.sqrt(_add(w * x * x for x, w in e) / total), most


def _table(cube: Cube, matrix, for_vlog: bool) -> Table:
    f, test = fitter(matrix, for_vlog), samples(for_vlog, 2)
    lines, wanted = f.split(cube.at)
    exact = f.solve(lines, wanted)
    order = [(y * 9 + b) * 9 + r for y, b, r in nodes()]
    best = None
    for allow, shift, absolute in ((_small, 0, 0), (_coarse, 2, 15)):
        start = [[allow(c, n, x) for n, x in enumerate(v)] for c, v in enumerate(exact)]
        v = f.solve(lines, wanted, allow, start, sweeps=4)
        table = Table(shift, absolute, tuple(tuple(round(v[c][n] / (1 << shift)) for c in range(3)) for n in order))
        table = Table(shift, absolute, table.move, errors(*table.words(0), matrix, cube.at, test))
        if best is None or table.error[0] < best.error[0]:
            best = table
    if not best.absolute:
        return best
    # 强度低一些时改动变小，可能又放得进差值的范围：逐档挑误差小的
    absolute = 0
    for k, strength in enumerate(STRENGTH):
        def look(c, part=strength / 256): return tuple(a + (b - a) * part for a, b in zip(c, cube.at(c)))
        coarse, fine = (errors(*Table(best.shift, mask, best.move).words(k), matrix, look, test) for mask in (15, 0))
        absolute |= (coarse[0] <= fine[0]) << k
    return Table(best.shift, absolute, best.move, best.error)


@dataclass(frozen=True)
class Lut:
    vlog: bool
    tables: tuple                               # 照片、录像

    def pack(self) -> bytes:
        a, b = self.tables
        return RECORD.pack(self.vlog, a.shift, b.shift, a.absolute, b.absolute, b"", *(d for t in self.tables for move in t.move for d in move))

    @staticmethod
    def unpack(raw: bytes) -> "Lut":
        flag, s0, s1, a0, a1, _, *d = RECORD.unpack(raw)
        moves = [tuple(tuple(d[(k * NODES + i) * 3 + c] for c in range(3)) for i in range(NODES)) for k in range(2)]
        return Lut(bool(flag), (Table(s0, a0, moves[0]), Table(s1, a1, moves[1])))


def convert(text: str, for_vlog: bool) -> Lut:
    cube = parse(text)
    return Lut(for_vlog, tuple(_table(cube, m, for_vlog) for m in MATRIX))


# ---- 内置 LUT --------------------------------------------------------------

def _key(raw: bytes, for_vlog: bool) -> bytes:
    return struct.pack("<I", zlib.crc32(raw, VERSION * 2 + for_vlog))


def builtin() -> list[bytes]:
    """目录里每个内置 LUT 换算好的数据。源文件没变就用入库的结果，变了才重算并写回。"""
    import catalog
    step = 4 + RECORD.size
    old = STORE.read_bytes() if STORE.exists() else b""
    have = {old[i:i + 4]: old[i + 4:i + step] for i in range(0, len(old) - step + 1, step)}
    out = []
    for item in catalog.LUTS:
        raw = (BUILTIN / item.file).read_bytes()
        key = _key(raw, item.vlog)
        out.append((key, have.get(key) or convert(raw.decode("utf-8"), item.vlog).pack()))
    new = b"".join(k + r for k, r in out)
    if new != old:
        STORE.write_bytes(new)
    return [r for _, r in out]


def order(luts) -> tuple:
    """菜单里第几个是哪个编号：先是“未选”，再是内置的，最后是卡上的。编号写错，别人存着的选择会变成另一个，所以在这里核对。"""
    from catalog.color import CARD
    numbers, card = [x.number for x in luts], range(CARD, CARD + layout.CARD_LUTS)
    for x in luts:
        if x.number in card:
            raise LutError(f"“{x.name}”的编号 {x.number} 是留给卡上的")
        if numbers.count(x.number) > 1:
            raise LutError(f"“{x.name}”的编号 {x.number} 用了不止一次")
        if not 0 < x.number < 255:      # 连“未选”在内，取值的个数在固件里也是一个字节
            raise LutError(f"“{x.name}”的编号 {x.number} 不在 1 到 254 之间")
    missing = {*range(1, max([CARD, *numbers]))} - {*numbers, *card}
    if missing:
        raise LutError(f"没有编号为 {min(missing)} 的 LUT：已有的不能去掉，新加的要接着排")
    return (0, *numbers, *card)


def write(out: Path) -> None:
    """生成 luts.h 和 luts.c。"""
    import catalog
    choices, records, series, first = order(catalog.LUTS), builtin(), [], 1
    for name, group in (*catalog.SERIES, (catalog.T("卡上", "Card"), ())):
        series.append(f'{{ {{ "{name}", "{catalog.english(name)}" }}, {first} }}')
        first += len(group)
    header = f"""#pragma once
/* 内置 LUT，由 tools/lut.py 换算。 */
#include "catalog_types.h"
#include "layout.h"
#define LUT_NODES {NODES}u
#define LUT_BUILTIN {len(records)}u
#define LUT_CHOICES {len(choices)}u
#define LUT_SERIES {len(series)}u
#define LUT_FILE_MAGIC {CARD_MAGIC:#010x}u
typedef struct {{
    uint8_t vlog;                           /* 1：按 V-Log 画面设计 */
    uint8_t shift[2], absolute[2];          /* 照片、录像：move 要左移几位；第 k 位为 1 时强度档 k 用绝对值 */
    uint8_t zero[5];
    int8_t move[2][LUT_NODES][3];           /* 每个点的 Y、Cb、Cr 移动多少，单位 1/256，按硬件的存放次序 */
}} Lut;
typedef struct {{
    uint32_t magic, count, bytes, sum;      /* bytes 含这个头；sum 是它之后全部内容的校验 */
    struct {{
        char name[{CARD_NAME}];
        Lut lut;
    }} item[CARD_LUTS];
}} LutFile;
_Static_assert(sizeof(Lut) == {RECORD.size} && sizeof(Lut) % 4 == 0, "与 tools/lut.py 的 RECORD 一致");
typedef struct {{
    Words name;
    uint32_t first;                         /* 这一组的第一个在菜单里是第几个 */
}} LutSeries;
extern const uint8_t k_lut_order[LUT_CHOICES];  /* 菜单里第几个是哪个编号：先是“未选”，再是内置的，最后是存储卡上的 */
extern const Lut k_luts[LUT_BUILTIN];       /* 按菜单里的次序 */
extern const LutSeries k_lut_series[LUT_SERIES];    /* 最后一组是存储卡上的 */
extern const uint16_t k_lut_nodes[LUT_NODES];   /* 每个位置是哪个点：Y | Cb << 4 | Cr << 8，各为 0..8 */
"""
    rows = []
    for r in records:
        moves = [struct.iter_unpack("<3b", r[10 + 3 * NODES * k:10 + 3 * NODES * (k + 1)]) for k in range(2)]
        text = ", ".join("{ " + ", ".join("{ %d, %d, %d }" % m for m in half) + " }" for half in moves)
        rows.append("    { %d, { %d, %d }, { %d, %d }, { 0 }, { %s } }," % (*r[:5], text))
    source = "\n".join([
        '#include "luts.h"', "const uint16_t k_lut_nodes[LUT_NODES] = { " + ", ".join(str(y | b << 4 | r << 8) for y, b, r in nodes()) + " };",
        f"const uint8_t k_lut_order[LUT_CHOICES] = {{ {', '.join(map(str, choices))} }};",
        f"const LutSeries k_lut_series[LUT_SERIES] = {{ {', '.join(series)} }};", "const Lut k_luts[LUT_BUILTIN] = {", *rows, "};", ""])
    for name, text in (("luts.h", header), ("luts.c", source)):
        path = out / name
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")


# ---- 存储卡上的 LUT --------------------------------------------------------

def made_for(name: str, text: str) -> str:
    """这个 LUT 是给什么画面做的："V-Log"、别家的对数格式，或者空（普通画面）。
    先看文件名和标题；没写的，看灰阶：V-Log 的黑在 12.5%，给它做的 LUT 会把这里压到全黑，又把 60% 提到很亮。"""
    title = next((line[5:] for _, line in _lines(text) if line.upper().startswith("TITLE")), "")
    words = f"{name} {title}"
    if re.search(r"v[-_ ]?log", words, re.I):
        return "V-Log"
    other = re.search(r"(?<![a-z])([scnfdl][-_ ]?log[-_ ]?[23]?|log[-_ ]?c[34]?|hlg|bmd ?film|redlog)(?![a-z])", words, re.I)
    if other:
        return other.group(1)
    black, bright = (_add(parse(text).at((v,) * 3)) / 3 for v in (0.125, 0.6))
    return "V-Log" if black < 0.03 and bright > 0.75 else ""


def display_name(stem: str) -> tuple[str, str]:
    """（菜单里显示的名称，字库里没有而略去的字）。太长就截断；什么都不剩时为空，菜单显示“卡上 1”这样的编号。"""
    width = font.widths()
    out, lost, room = "", "", layout.MENU_VALUE
    for ch in re.sub(r"[_\s]+", " ", stem).strip():
        if ch not in width:
            lost += ch
        elif width[ch] > room or len((out + ch).encode()) >= CARD_NAME:
            break
        else:
            out, room = out + ch, room - width[ch]
    return out.strip(), lost


def checksum(data: bytes) -> int:
    s = 0
    for (w,) in struct.iter_unpack("<I", data):
        s = ((s << 5 | s >> 27) + w) & 0xFFFFFFFF
    return s


def card_file(luts: list[tuple[str, Lut]]) -> bytes:
    """存储卡上的 S5X_LUT.BIN。"""
    if not 0 < len(luts) <= layout.CARD_LUTS:
        raise LutError(f"一张卡上放 1 到 {layout.CARD_LUTS} 个 LUT，现在是 {len(luts)} 个")
    body = b"".join(name.encode().ljust(CARD_NAME, b"\0") + lut.pack() for name, lut in luts)
    return CARD_HEAD.pack(CARD_MAGIC, len(luts), CARD_HEAD.size + len(body), checksum(body)) + body
