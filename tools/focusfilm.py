"""对焦记录和成片对上，算出调对焦要的数：./s5 focus 对焦.csv 录像文件夹

逐帧在录像里找脸，量脸有多大、糊多少（tools/face.swift，用苹果的 Vision）。脸越大人越近，镜头就该在越靠前的地方；镜头离那里多远，
和脸糊多少应该配得上。配上以后，每一帧离对准多少就知道了，再拿来量别的：脸清楚的时间、框晚多少、估距准不准、糊到多少还认得出脸。

录像只读，不转码。找脸要几分钟，结果存在 对焦.csv 旁边，再跑就不用重找。真人的画面还没有试过，逐帧的判断只能当大概。"""
from __future__ import annotations

import csv
import math
import os
import struct
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from . import swift
from .focuslog import WARMING, Clip, Log, answers, clear, depth, f_number, facts, gait, head_ratio, heading, lapses, median, microns, movies, runs, searching, spread, standing, starts, swing, together, walked

ROOT = Path(__file__).resolve().parent.parent
MOVIES = {".mov", ".mp4"}
WIDTH, PICTURE = 320, 1920                      # 脸有多大，和相机的人脸框一样，画面宽算 320；糊多少，换算成 1920 宽的画面上几个像素
FACE_MM, SENSOR_MM = 160, 36                    # 人脸大约多宽，只用来猜个开头，后面按画面配；整个传感器多宽
SENSOR, APSC, PIXELS = 6000, 3984, {4: 1920, 5: 3840, 6: 4096}         # 原厂裁多宽，像素：全画幅；APS-C，不管录多大；逐像素时录多大就裁多大，照尺寸的编号
SURE, TURNED = 0.5, 25                          # 找到的脸，信心要超过这么多；转头、低头超过这么多度，脸看着就小了，不能拿来量远近
BEHIND = 6                                      # 估距说得比人远这么多个焦深，就不是误差，多半是看到了背景
EASY = 3                                        # 糊得不到清楚门槛的这么多倍，脸朝着镜头就认得出来：半秒以上哪边都没有认出来，是转过身去了
APART, FIRM = 2.5, 0.6                          # 录像标记和录像的第一帧，最多差几秒；像到这个地步，才算对准了


class FilmError(RuntimeError):
    pass


@dataclass
class Film:
    """一段录像里逐帧的脸。没有找到的是 None。"""
    name: str
    fps: float
    sizes: list                                 # 脸多宽，画面宽算 320
    blurs: list                                 # 脸上糊多少：弥散的标准差，1920 宽的画面上几个像素
    turned: float                               # 找到脸的画面里，有几成是转着头、低着头的


# ---- 录像 --------------------------------------------------------------------
def _atoms(f, at, end):
    """MOV 里从 at 到 end 的各个盒子：(名称, 内容从哪里开始, 到哪里结束)。"""
    while at + 8 <= end:
        f.seek(at)
        size, kind = struct.unpack(">I4s", f.read(8))
        body = at + 8
        if size == 1:
            size, = struct.unpack(">Q", f.read(8))
            body += 8
        elif size == 0:
            size = end - at
        if size < body - at:
            return
        yield kind, body, min(at + size, end)
        at += size


def movie(path: Path) -> tuple[int, float] | None:
    """(一共几帧, 每秒几帧)，只看文件头。读不懂就是 None。"""
    try:
        with open(path, "rb") as f:
            inside = lambda kind, spans: [(b, e) for s in spans for k, b, e in _atoms(f, *s) if k == kind]
            for track in inside(b"trak", inside(b"moov", [(0, path.stat().st_size)])):
                media = inside(b"mdia", [track])
                f.seek(inside(b"hdlr", media)[0][0] + 8)
                if f.read(4) != b"vide":
                    continue
                at = inside(b"mdhd", media)[0][0]
                f.seek(at)
                wide = f.read(1)[0]                                                 # 第 1 版的时间是 64 位的
                f.seek(at + (20 if wide else 12))
                scale, long = struct.unpack(">IQ" if wide else ">II", f.read(12 if wide else 8))
                f.seek(inside(b"stts", inside(b"stbl", inside(b"minf", media)))[0][0] + 4)
                rows, = struct.unpack(">I", f.read(4))
                frames = sum(n for n, _ in struct.iter_unpack(">2I", f.read(8 * rows)))
                return frames, frames * scale / long
    except (OSError, IndexError, struct.error, ZeroDivisionError):
        pass
    return None


def pair(log: Log, folder: Path) -> list[tuple[Clip, Path | None, str]]:
    """每一段对应哪个录像文件。先认记下的文件号，再用长短核对；没有文件号的，只有一个长短对得上才配，并且说明是猜的。"""
    films = {p: movie(p) for p in sorted(folder.rglob("*")) if p.suffix.lower() in MOVIES and not p.name.startswith(".")}
    if not films:
        raise FilmError(f"{folder} 里没有录像（MOV 或 MP4）")
    out, seconds = [], lambda p: films[p][0] / films[p][1] if films[p] else 0
    for c in log.clips:
        if len(c.frames) < 2:
            out.append((c, None, "这一段的帧都被盖掉了"))
            continue
        long = (c.stop - c.start) / 1000 if c.raw["frames"][0] else c.frames[-1].ms / 1000
        near = lambda p: abs(seconds(p) - long) <= 1.5
        named = [p for name in movies(c) for p in films if p.stem[-7:] == name]
        if named and len(movies(c)) > 1:
            out.append((c, named[0], "录像分成了几个文件，只算头一个"))
        elif named and len(named) > 1:
            fits = [p for p in named if near(p)]
            out.append((c, fits[0] if len(fits) == 1 else None, "有几个同名的文件，" + ("按长短挑的" if len(fits) == 1 else "长短也分不出是哪一个")))
        elif named:
            out.append((c, named[0], "文件号对上了" + ("" if near(named[0]) else f"，但是记录长 {long:.1f} 秒，录像长 {seconds(named[0]):.1f} 秒，差得多，可能配错了")))
        else:
            like = [p for p in films if near(p)]
            out.append((c, like[0] if len(like) == 1 else None, "没有文件号，按长短猜的" if len(like) == 1 else f"找不到它的录像{'（长短差不多的有 ' + str(len(like)) + ' 个）' if like else ''}"))
    return out


def find_faces(path: Path, table: Path) -> None:
    """逐帧找脸，存成 table。"""
    try:
        helper = swift.program("face", [ROOT / "tools/face.swift"], "-suppress-warnings")
    except swift.SwiftError as e:
        raise FilmError(str(e)) from None
    fresh = table.with_name(table.name + ".new")
    with open(fresh, "w", encoding="utf-8") as f:
        r = subprocess.run([str(helper), str(path)], stdout=f, stderr=subprocess.PIPE, text=True)
    if r.returncode:
        fresh.unlink()
        raise FilmError(f"{path.name}：{r.stderr.strip() or '读不出来'}")
    os.utime(fresh, (max(time.time(), path.stat().st_mtime),) * 2)      # 相机的钟快了，录像会显得比表还新，见 found_before
    fresh.replace(table)


def found_before(table: Path, path: Path) -> Path | None:
    """已经在这个录像里找过脸，不用再找：分两次读回来的，前一次找过的也算。录像比表还新，或者帧数差得多的，是以前另一个同名的录像。"""
    for old in sorted(table.parent.glob(f"*-{path.stem}-脸.csv")):
        rows, film = len(old.read_text(encoding="utf-8").splitlines()) - 1, movie(path)
        if old.stat().st_mtime >= path.stat().st_mtime and (not film or abs(rows - film[0]) <= 5 + film[0] // 50):
            return old
    return None


def read_faces(table: Path, name: str) -> Film:
    """face.swift 的结果。四个方向分开量糊多少，取最实的两个：人往一边动，只会糊一个方向，那不是没有对上焦。"""
    with open(table, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    if len(rows) < 2:
        raise FilmError(f"{name} 里没有画面")
    sizes, blurs, turns = [], [], []
    for r in rows:
        found, across = float(r["conf"] or 0) > SURE, float(r["across"])
        four = sorted(float(r[k]) for k in ("b0", "b90", "b45", "b135") if found and r[k])
        turned = found and max(abs(float(r[k] or 0)) for k in ("yaw", "pitch")) > TURNED
        turns += [turned] if found else []
        sizes.append(float(r["w"]) / across * WIDTH if found and not turned else None)
        blurs.append((four[0] + four[1]) / 2 / across * PICTURE if len(four) == 4 and four[0] >= 0 else None)
    return Film(name, (len(rows) - 1) / (float(rows[-1]["t"]) - float(rows[0]["t"])), sizes, blurs, sum(turns) / max(1, len(turns)))


# ---- 对齐 --------------------------------------------------------------------
def smooth(v: list, reach: int) -> list:
    """前后各 reach 个里的中位。自己没有的还是没有。"""
    return [median([x for x in v[max(0, i - reach):i + reach + 1] if x is not None]) if v[i] is not None else None for i in range(len(v))]


def quick(v: list, reach: int) -> list:
    """去掉慢的起伏，只留快的。"""
    out = []
    for i, x in enumerate(v):
        near = [y for y in v[max(0, i - reach):i + reach + 1] if y is not None]
        out.append(None if x is None or len(near) < reach else x - sum(near) / len(near))
    return out


def alike(a: list, b: list, by: int) -> float:
    """a 的第 i 个配 b 的第 i + by 个，有多像。"""
    p = [(x, b[i + by]) for i, x in enumerate(a) if x is not None and 0 <= i + by < len(b) and b[i + by] is not None]
    if len(p) < 40:
        return -1.0
    ma, mb = sum(x for x, _ in p) / len(p), sum(y for _, y in p) / len(p)
    aa, bb, ab = sum((x - ma) ** 2 for x, _ in p), sum((y - mb) ** 2 for _, y in p), sum((x - ma) * (y - mb) for x, y in p)
    return ab / math.sqrt(aa * bb) if aa * bb > 0 else -1.0


def twice(clip: Clip, fps: float) -> int:
    """录像的一帧里记了几帧。录 24p 时，1080p、APS-C、逐像素的传感器每秒读 48 帧，每读一帧都对一次焦，也就记两帧。"""
    F = clip.frames
    return max(1, round(1000 * (len(F) - 1) / max(1, F[-1].ms - F[0].ms) / fps))


def places(clip: Clip, fps: float) -> list[int]:
    """记录的每一帧，从头一帧数起，是录像的第几帧。漏记的也要数进去；只是来得晚了一点、下一帧又赶回来的不算漏。"""
    each = twice(clip, fps)
    ideal = [f.ms * fps * each / 1000 for f in clip.frames]
    at, out = round(ideal[0]), []                               # 开头盖掉了的，不是从 0 数起
    for k, x in enumerate(ideal):
        if k:
            at += 1
            if x - ideal[k - 1] > 1.15:                         # 隔得久了：看后面几帧是不是一直晚着
                usual = median([a - b for a, b in zip(ideal[max(0, k - 8):k], out[-8:])])
                at += max(0, round(median([a - at - i for i, a in enumerate(ideal[k:k + 8])]) - usual))
        out.append(at)
    return [at // each for at in out]


def spread_out(clip: Clip, at: list[int], value) -> list:
    """把记录里的一项按录像的帧排开。"""
    out = [None] * (at[-1] + 1)
    for i, f in zip(at, clip.frames):
        out[i] = value(f)
    return out


def line_up(clip: Clip, film: Film) -> SimpleNamespace:
    """记录里的清晰度和录像里糊多少，说的是同一格画面：看错开几帧最像。by：记录的第 i 帧配录像的第 i + by 帧；sure：有多像。
    镜头和人都不怎么动时，清晰度看不出来，就看框和脸的大小：框比清晰度只旧一两帧，这时差这么一点不要紧。"""
    at, reach, most = places(clip, film.fps), round(1.5 * film.fps), round(APART * film.fps)

    def compare(a, b):
        a, b = quick(spread_out(clip, at, a), reach), quick(b, reach)
        return [alike(a, b, k) for k in range(-most, most + 1)]
    likes = compare(lambda f: math.log(f.there_sharp + 1) if f.seen else None, [-math.log(max(x, 0.15)) if x is not None else None for x in film.blurs])
    sure, by, way = max(likes), likes.index(max(likes)) - most, "清晰度"
    if sure < FIRM:
        other = compare(lambda f: math.log(f.box) if f.face and f.box else None, [math.log(s) if s else None for s in film.sizes])
        if max(other) >= FIRM:
            sure, by, way = max(other), other.index(max(other)) - most, "框的大小"
    if sure < 0:                                                # 两样都比不出来：就当没有错开
        by = 0
    return SimpleNamespace(clip=clip, film=film, at=at, by=by, sure=sure, way=way, like=lambda by: likes[by + most] if abs(by) <= most else -1.0)


def agree(pairs: list) -> None:
    """同样规格的录像，录像标记和第一帧差的是一样多：听对得最牢的三段的。自己对不准的用它们的；镜头一直没有动的，错开几帧都差不多像，也用它们的。"""
    firm = lambda p: sorted((q for q in pairs if q.sure >= FIRM and q.way == "清晰度" and (q.clip.rate, q.clip.size) == (p.clip.rate, p.clip.size)), key=lambda q: -q.sure)[:3]
    for p, best in [(p, [q.by for q in firm(p)]) for p in pairs]:
        if best and (p.way != "清晰度" or p.sure < FIRM):
            p.by, p.way = round(median(best)), "别的段"
        elif best and p.like(round(median(best))) > p.sure - 0.05:
            p.by = round(median(best))


# ---- 镜头该在哪里 --------------------------------------------------------------
def _nelder(f, x, step, rounds):
    """不用求导的下山法：(最小的值, 在哪里)。"""
    s = sorted((f(p), p) for p in ([list(x)] + [[v + (step[i] if i == j else 0) for i, v in enumerate(x)] for j in range(len(x))]))
    for _ in range(rounds):
        middle = [sum(p[i] for _, p in s[:-1]) / len(x) for i in range(len(x))]
        go = lambda t: [m + t * (m - w) for m, w in zip(middle, s[-1][1])]
        far = go(1)
        value = f(far)
        if value < s[0][0]:
            further = go(2)
            s[-1] = min((f(further), further), (value, far))
        elif value < s[-2][0]:
            s[-1] = value, far
        else:
            inside = go(-0.5)
            value = f(inside)
            if value < s[-1][0]:
                s[-1] = value, inside
            else:
                s = [s[0]] + [(f(q), q) for q in ([(a + b) / 2 for a, b in zip(s[0][1], p)] for _, p in s[1:])]
        s.sort(key=lambda r: r[0])
    return s[0]


def across(clip: Clip) -> float | None:
    """录进画面的这一块，在传感器上多少毫米宽。逐像素的几种尺寸里没有的，不知道。"""
    wide = {0: SENSOR, 2: APSC, 3: APSC}.get(clip.region) or PIXELS.get(clip.size)
    return wide and SENSOR_MM * wide / SENSOR


def optics(pairs: list) -> SimpleNamespace:
    """同一支镜头、同一档光圈的几段合起来配：对准时镜头该在 无穷远 + shift + slope × 脸宽；离那里 x 格，画面就多糊 blur × x。
    late 是镜头的位置比清晰度新几帧。off 是配完以后还差多少，走动过的素材在 0.5 以内。只用走动过的段，坐着说话的只会添乱。"""
    pairs = [p for p in pairs if walked(p.film.sizes)] or pairs
    clip = pairs[0].clip
    unit, number, wide = microns(clip) or 1.0, f_number(clip.aperture) if clip.aperture else 2.8, across(clip) or SENSOR_MM
    guess = clip.raw["focal"][0] * wide * 1000 / WIDTH / FACE_MM / unit                 # 每格脸宽，镜头要多伸出多少格
    round_spot = unit / number / (wide * 1000 / PICTURE) / 4                            # 离焦一格，弥散圆的标准差是几个像素
    best = None
    for late in range(-1, 4):
        rows = []
        for p in pairs:
            sizes = smooth(p.film.sizes, 2)
            for i, f in zip(p.at, p.clip.frames):
                j = i + p.by + late
                if 0 <= j < len(sizes) and sizes[j] and p.film.blurs[j] is not None:
                    rows.append((f.lens - f.far, sizes[j], p.film.blurs[j]))
        if len(rows) < 100:
            continue
        rows = rows[::max(1, len(rows) // 700)]

        def cost(x):
            shift, slope, blur, least, more = x
            if slope <= 0 or blur <= 0:
                return 1e9
            total = 0.0
            for lens, size, seen in rows:
                off = (math.sqrt(least * least + (more * size / 100) ** 2 + (blur * (lens - shift - slope * size)) ** 2) - seen) / (0.1 + 0.15 * seen)
                total += off * off / (1 + off * off / 9)                                # 离谱的不让它带偏
            return total / len(rows) + (shift * unit / 80) ** 2 * 0.1                   # 镜头报的无穷远差不了太多
        got = min((_nelder(cost, (0.0, guess * k, round_spot, 0.45, 0.1), (60 / unit, guess / 6, round_spot / 3, 0.1, 0.05), 150) for k in (0.7, 1, 1.4)), key=lambda r: r[0])
        if best is None or got[0] < best.cost:
            best = SimpleNamespace(cost=got[0], late=late, shift=got[1][0], slope=got[1][1], blur=got[1][2], least=got[1][3], more=got[1][4], rows=len(rows))
    if best:
        best.off = math.sqrt(best.cost)
    return best


def seen_microns(clip: Clip, lens: SimpleNamespace) -> float | None:
    """从画面上量：离焦一格，弥散圆大了多少，就知道镜头的一格是几微米。和照焦深推出来的互不相干，两边对得上，“清楚”的门槛才可靠。
    台架上量出来比真的小半成到一成。"""
    wide = across(clip)
    return lens.blur * 4 * f_number(clip.aperture) * wide * 1000 / PICTURE if wide and clip.aperture else None


# ---- 量 ----------------------------------------------------------------------
def fill(p, scale: float | None) -> tuple[list, list]:
    """（每一帧录像里脸有多大，这一帧有没有脸）。录像里没有找到的，相机当时认出来了就用它的人脸框，再不行用人头框；两边都没有，前后不到半秒就连起来。
    只靠人头框知道有多大的，不算有脸。"""
    sizes, shown = smooth(p.film.sizes, 2), [size is not None or blur is not None for size, blur in zip(p.film.sizes, p.film.blurs)]
    if scale:
        head = (head_ratio(p.clip) or (1.0,))[0]
        for i, f in zip(p.at, p.clip.frames):
            j = i + p.by + p.box_late
            if 0 <= j < len(sizes):
                shown[j] |= bool(f.face)
                if sizes[j] is None and f.face and f.kind == 0 and f.box:
                    sizes[j] = f.box / scale
                elif sizes[j] is None and f.head_w:
                    sizes[j] = min(f.head_w, f.head_h) * 0.75 / head / scale
    short = lambda gone: [(a, b) for value, a, b in runs(gone) if value and 0 < a and b < len(gone) and b - a <= p.film.fps / 2]
    for a, b in short([s is None for s in sizes]):
        for j in range(a, b):
            sizes[j] = sizes[a - 1] + (sizes[b] - sizes[a - 1]) * (j - a + 1) / (b - a + 1)
    for a, b in short([not s for s in shown]):
        shown[a:b] = [True] * (b - a)
    return sizes, shown


def box_late(p) -> None:
    """相机的框和录像里的脸，错开多少帧时大小最配得上：box_late 是比清晰度那一格早几帧（负数是更旧）；scale 是框比录像里的脸大几倍，loose 是配上以后还差几成。"""
    logs = [math.log(s) if s else None for s in smooth(p.film.sizes, 2)]
    boxes = [(i, math.log(f.box)) for i, f in zip(p.at, p.clip.frames) if f.face and f.kind == 0 and f.box]

    def left(by):
        low, part, d = math.floor(by), by - math.floor(by), []
        for i, box in boxes:
            j = i + p.by + low
            if 0 <= j < len(logs) - 1 and logs[j] is not None and logs[j + 1] is not None:
                d.append(box - logs[j] - (logs[j + 1] - logs[j]) * part)
        if len(d) < 48:
            return 9, 9, 0
        middle, wide = median(d), spread(d)
        return sum(min((x - middle) ** 2, 9 * wide * wide) for x in d) / len(d), wide, middle       # 离谱的不让它带偏
    per = p.film.fps / 24
    (_, p.loose, middle), p.box_part = min(((left(k * 0.2 * per), k * 0.2 * per) for k in range(-60, 16)), key=lambda r: r[0][0])
    p.scale, p.box_late = math.exp(middle) if p.loose < 9 else None, round(p.box_part)


def measure(p, lens: SimpleNamespace) -> SimpleNamespace:
    """一段录像的各项数。"""
    c, F, film = p.clip, p.clip.frames, p.film
    box_late(p)
    (sizes, shown), limit = fill(p, p.scale), clear(c)
    ms = [1000 * j / film.fps for j in range(len(sizes))]
    ways, still, moved = heading(sizes, ms), standing(sizes, ms), walked(sizes)
    where = lambda j: F[0].far + lens.shift + lens.slope * sizes[j] if 0 <= j < len(sizes) and sizes[j] else None
    if not moved:                                   # 没有走动过的，脸变大变小是头在动，拿它说不准镜头该在哪里：就当录像里认得出脸的时候，多半是对准的
        usual = median([f.lens for i, f in zip(p.at, F) if 0 <= (j := i + p.by + lens.late) < len(sizes) and film.blurs[j] is not None] or [f.lens for f in F])
        where = lambda j: usual if 0 <= j < len(sizes) else None
    off = {}                                                                            # 录像的第几帧 -> 离对准几格，正的是太近
    for i, f in zip(p.at, F):
        j = i + p.by + lens.late
        if where(j) is not None:
            off[j] = f.lens - where(j)
    counted = [j for j in off if shown[j] or abs(off[j]) > EASY * limit]                # 转过身去的没有脸，说不上清不清楚；糊得认不出来的要算
    r = SimpleNamespace(clip=c, moved=moved, name=film.name, note=p.note, sure=p.sure, way=p.way, turned=film.turned, unknown=len({j for i in p.at if 0 <= (j := i + p.by + lens.late) < len(sizes)} - set(counted)) / film.fps)
    share = lambda js: 100 * sum(abs(off[j]) <= limit for j in js) / len(js) if js else None
    toward, away = ([j for j in counted if ways[j] == way] for way in (1, -1))
    r.clear, r.moving, r.toward, r.away = share(counted), share(toward + away), share(toward), share(away)
    spot = [(x, math.sqrt(lens.least ** 2 + (lens.more * (sizes[j] or 0) / 100) ** 2 + (lens.blur * limit) ** 2)) for j, x in enumerate(smooth(film.blurs, 1)) if x is not None and p.at[0] + p.by <= j <= p.at[-1] + p.by]
    gone = sum(film.blurs[j] is None and abs(off[j]) > EASY * limit for j in counted)     # 糊得录像里也找不到脸的，也是不清楚
    r.looks = 100 * sum(x <= most for x, most in spot) / (len(spot) + gone) if spot else None        # 不管镜头在哪里，只看画面糊不糊
    r.moving_seconds = len(toward + away) / film.fps
    # 框晚多少：清晰度本身晚两帧，是照原厂代码的写法算的。这里说的是对焦的帧，录像的一帧里可能有两帧。走动不到三秒，看不准
    r.late, r.loose = ((2 / twice(c, film.fps) - p.box_part) * 1000 / film.fps if p.scale and moved and r.moving_seconds >= 3 else None), p.loose if p.scale else None
    # 估距：它说的位置，比它看的那一格画面该在的地方差多少
    best = None
    for back in range(-6, 3):
        d = [(f.goal - at, still[j]) for i, f in zip(p.at, F) if f.goal is not None and searching(f) and f.ms >= WARMING and (at := where(j := i + p.by + back)) is not None]
        if moved and len(d) >= 24 and (best is None or spread([x for x, _ in d]) < best[0]):
            best = spread([x for x, _ in d]), d
    one = depth(c)
    r.estimate = None if not best else (median([x for x, _ in best[1]]) / one, best[0] / one)
    calm = [x for x, s in best[1] if s] if best else []
    r.calm = (median(calm) / one, spread(calm) / one) if len(calm) >= 24 else None
    r.behind = 100 * sum(x < -BEHIND * one for x, _ in best[1]) / len(best[1]) if best else None
    r.answered = answers(c)
    # 糊到几倍还认得出：只看录像里找得到脸的。人走动、焦点锁着的那一段，人一直对着镜头，录像里也糊得找不到的都算
    held = moved and max((b - a for yes, a, b in runs([abs(b.lens - a.lens) <= 1 for a, b in zip(F, F[1:])]) if yes), default=0) > len(F) / 2
    r.held, faced = held, []
    for i, f in zip(p.at, F):
        j = i + p.by + p.box_late
        if moved and j in off and (held or film.sizes[j]):
            faced.append((abs(off[j]) / limit, f.face))
    r.bins = [(a, b, 100 * sum(ok for _, ok in v) / len(v), len(v)) for a, b in ((0, 1), (1, 2), (2, 3), (3, 5), (5, 8), (8, 12), (12, 99)) if len(v := [x for x in faced if a <= x[0] < b]) >= 12]
    r.lost_at = half_way(faced)
    r.swing = swing(c, [0 <= (j := i + p.by + lens.late) < len(still) and still[j] for i in p.at])
    begun = starts(c)
    r.starts, r.false_starts = [F[k].ms / 1000 for k in begun], sum(0 <= (j := p.at[k] + p.by + lens.late) < len(ways) and ways[j] == 0 for k in begun)
    r.head, r.lapses, r.off = head_ratio(c), lapses(c), off
    return r


def half_way(faced: list) -> float | None:
    """糊到几倍，认得出的不到一半。一直都认得出就是 None。"""
    v = sorted(faced)
    window = max(24, len(v) // 20)
    for k in range(len(v) - window + 1):
        part = v[k:k + window]
        if part[0][0] >= 1 and sum(ok for _, ok in part) < window / 2:
            return part[window // 2][0]
    return None


# ---- 说 ----------------------------------------------------------------------
def told(r: SimpleNamespace, lens: SimpleNamespace) -> list[str]:
    c, what = r.clip, facts(r.clip)
    pct = lambda v: "—" if v is None else f"{v:.0f}%"
    out = [f"第 {c.number} 段 ↔ {r.name}（{r.note}）：{what['规格']}，{what['光圈']}，人脸追焦{what['人脸追焦']}"]
    within = f"离对准 {clear(c):.0f} 格{f'、{30 * f_number(c.aperture):.0f} 微米' if c.aperture else ''}以内算清楚"
    out.append((f"  脸清楚的时间：整段 {pct(r.clear)}{'' if r.moving is None else f'，只算在走的那 {r.moving_seconds:.0f} 秒 {pct(r.moving)}，其中走近 {pct(r.toward)}，走远 {pct(r.away)}'}（{within}）；只看画面糊不糊，是 {pct(r.looks)}" if r.moved else
                f"  脸清楚的时间：{pct(r.looks)}（{within}），只看画面糊不糊：人没有走动，脸变大变小是头在动，说不准镜头该在哪里") + (f"；有 {r.unknown:.1f} 秒哪边都没有认出脸，像是转过身、走出了画面，没有算" if r.unknown >= 0.5 else ""))
    brief, long, looked = r.lapses
    out.append(f"  认脸：每秒漏认 {sum(brief) / looked:.2f} 秒" + (f"，另有 {len(long)} 次一秒以上，一共 {sum(long) / 1000:.1f} 秒" if long else "") if looked else "  认脸：整段没有认出来")
    if r.bins:
        out.append("  糊到几倍还认得出：" + "，".join((f"{a} 到 {b} 倍" if b < 99 else f"{a} 倍以上") + f" {share:.0f}%" for a, b, share, _ in r.bins) + (f"。到 {r.lost_at:.1f} 倍时不到一半" if r.lost_at else "。最糊的时候也还认得出一半以上"))
    late = "走动的时间太短，看不出晚多少" if r.late is None else f"晚 {r.late:.0f} 毫秒"
    out.append(f"  人脸框：{late}，抖 {100 * r.loose:.1f}%" if r.loose is not None else "  人脸框：和录像里的脸对不上，或者认出来的太少")
    if r.head:
        out.append(f"  人头框折算成脸，是人脸框的 {r.head[0]:.2f} 倍，散 {100 * r.head[1]:.0f}%")
    got, due = r.answered
    if due:
        out.append(f"  估距：{'走着' if gait(c) else '微动'}的帧里 {100 * got / due:.0f}% 有答案" + (f"；偏 {r.estimate[0]:+.1f} 个焦深（正的是说得太近），散 {r.estimate[1]:.1f} 个，说得远了 {BEHIND} 个以上、像是看到背景的占 {r.behind:.0f}%" if r.estimate else "") + (f"；人站着时偏 {r.calm[0]:+.1f}，散 {r.calm[1]:.1f}" if r.calm else ""))
    if r.swing:
        out.append(f"  人不走动的 {r.swing[2]:.0f} 秒里，镜头来回 {r.swing[0]:.1f} 个焦深，每秒走 {r.swing[1]:.1f} 个")
    if c.follows:
        out.append(f"  追焦起步 {len(r.starts)} 次" + (f"（第 {'、'.join(f'{t:.1f}' for t in r.starts)} 秒），其中人没有在走的 {r.false_starts} 次" if r.starts else ""))
    if c.lost:
        out.append(f"  注意：开头的 {c.frames[0].ms / 1000:.1f} 秒已经被盖掉了，上面只算了剩下的。前一次读回来的才是整段")
    if r.way == "别的段":
        out.append("  注意：这一段的清晰度变得太慢，和录像对不准，时刻是照别的段对的")
    elif r.sure < FIRM:
        out.append(f"  注意：记录和录像对得不牢（相关 {r.sure:.2f}），上面的数只能参考")
    if r.turned >= 0.1 and r.moved:
        out.append(f"  注意：有 {100 * r.turned:.0f}% 的画面在转头、低头，脸看着变小，像是走远了。清楚的时间以“只看画面”的为准，估距偏多少别用这一段的")
    if lens.off > 0.9:
        out.append("  注意：画面糊多少和镜头的位置配不上，清楚的时间、估距都别信")
    return out


def run(table: Path, folder: Path, log: Log, say=print) -> list[str]:
    """整个过程。say 用来说做到哪里了。返回结果，一行一句。"""
    pairs, out = [], []
    for clip, path, note in pair(log, folder):
        if not path:
            out.append(f"第 {clip.number} 段：{note}，没有算")
            continue
        cache = table.with_name(f"{table.stem}-{path.stem}-脸.csv")
        before = found_before(cache, path)
        if not before:
            say(f"在 {path.name} 里逐帧找脸……")
            find_faces(path, cache)
        p = line_up(clip, read_faces(before or cache, path.name))
        p.note = note
        pairs.append(p)
    agree(pairs)
    groups, mine = [], {id(p.clip): p for p in pairs}
    for view in dict.fromkeys((p.clip.size, p.clip.region) for p in pairs):            # 裁切不同，脸看着也不一样大
        groups += [[mine[id(c)] for c in same] for same in together([p.clip for p in pairs if (p.clip.size, p.clip.region) == view])]
    for group in groups:
        lens = optics(group)
        for p in group:
            if lens:
                out += ["", *told(measure(p, lens), lens)]
            else:
                out += ["", f"第 {p.clip.number} 段 ↔ {p.film.name}：录像里找到脸的帧太少，算不了"]
        clip = group[0].clip
        if lens and (seen := seen_microns(clip, lens)):
            fits = 0.75 <= seen / microns(clip) <= 1.25
            out += ["", f"第 {'、'.join(str(p.clip.number) for p in group)} 段合起来，从画面上量，镜头位置的一格是 {seen:.2f} 微米；照原厂的焦深推是 {microns(clip):.2f}。" + ("对得上" if fits else "对不上：“清楚”的门槛是照焦深定的，上面清楚的时间先别信")]
    return out
