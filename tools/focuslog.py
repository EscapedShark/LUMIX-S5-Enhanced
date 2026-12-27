"""对焦记录：从相机内存里取出来，存成表格。每段录像另写几行看得懂的，不对劲的直接说。

格式在 firmware/features/focuslog.def，和固件共用一份。存成表格以后，和成片对上的 focusfilm.py、重算判断的 tests/focuslog.py
都从表格读，不用再接相机。"""
from __future__ import annotations

import bisect
import csv
import math
import re
import struct
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from . import layout
from .camera import AREAS, RATES, SIZES, CameraError, diag_fields

ROOT = Path(__file__).resolve().parent.parent
LENS = "focal", "far", "nearest", "depth", "step"               # diag.def 里 focus_lens 的次序
GAP, NO_STEP = len(LENS), 0xFFFF                                # focus_change 里的“隔了多久”；镜头不报一帧最多走多远
SOURCES = "face", "body", "head"                                # 位置轮流记：编号除以 3 的余数

# 表格的每一列：(在这里叫什么, 标题)。None 存成空格子
COLUMNS = (
    ("clip", "第几段"), ("n", "编号"), ("ms", "第几毫秒"), ("dt", "间隔毫秒"),
    ("box", "人脸框"), ("seen", "有人脸框"), ("face", "认出脸"), ("kind", "框是什么"), ("subject", "主角"),
    ("lens", "镜头位置"), ("ran", "连续对焦在跑"), ("state", "对焦状态"), ("half", "原厂加的"), ("added", "我们加的"), ("wobble", "微动幅度"), ("near", "微动往近处"), ("narrow", "没照幅度走"),
    ("stage", "走到第几步"), ("order", "最近的命令"), ("ordered", "这一帧下了命令"), ("pace", "这一步走几格"), ("usable", "上一格能用"), ("fresh", "有新画面"),
    ("off", "估距差几格"), ("goal", "估距说该在"), ("known", "认识"), ("on", "在跟"), ("told", "信估距"), ("asked", "锁着"), ("freed", "放开了"),
    ("sharp", "清晰度一"), ("fine", "清晰度二"), ("zone", "第几区"), ("there_sharp", "那一区清晰度一"), ("there_fine", "那一区清晰度二"), ("area", "对焦区域"),
    ("head_w", "人头框宽"), ("head_h", "人头框高"), ("body_w", "身体框宽"), ("body_h", "身体框高"),
    *((f"{who}_{way}", f"{name}框{title}") for who, name in zip(SOURCES, ("人脸", "身体", "人头")) for way, title in (("x", "横"), ("y", "纵"))),
    ("person", "主角是第几个"), ("network", "网络有新结果"), ("ours", "原厂说在连续对焦"), ("zooming", "当作在变焦"),
    ("focal", "焦距，0.1 毫米"), ("far", "无穷远"), ("nearest", "最近"), ("depth", "最大光圈时的焦深"), ("step", "一帧最多走"),
)


@dataclass
class Clip:
    """一段录像。raw 是 focuslog.def 里 C(...) 的那些，名称 -> 几个数。"""
    number: int                     # 第几段，从 1 数起
    raw: dict
    frames: list                    # 还在的帧，每帧各项见 COLUMNS
    lost: int = 0                   # 开头盖掉了几帧
    whole: bool = True              # 焦距、焦深这些的变化都还在。不在的话，那几列前面的数不准，也重算不了
    state: bytes = b""              # 录下第一帧以后追焦的状态；追焦关着、或者太早的没有

    def __getattr__(self, name):    # 只有一个数的直接用
        raw = self.__dict__.get("raw", {})
        if name not in raw:
            raise AttributeError(name)
        return raw[name][0]


@dataclass
class Log:
    build: str                      # 相机上的程序是哪一版
    clips: list = field(default_factory=list)       # 还留着的几段，从早到晚
    total: int = 0                  # 一共记过几帧、几段，连同盖掉的
    made: int = 0


# ---- 格式 --------------------------------------------------------------------
def _bits() -> list:
    """每帧的各项：(名称, 第几个字, 从第几位起, 几位, 有没有正负)。"""
    text, at, out = (ROOT / "firmware/features/focuslog.def").read_text(encoding="utf-8"), 0, []
    for sign, name, bits in re.findall(r"^([US])\((\w+), (\d+), ", text, re.M):
        out.append((name, at // 32, at % 32, int(bits), sign == "S"))
        at += int(bits)
    return out


def _clip_format() -> tuple[struct.Struct, list]:
    """一段的说明：怎么拆，依次是什么。"""
    text = (ROOT / "firmware/features/focuslog.def").read_text(encoding="utf-8")
    items = re.findall(r"^C\((\w+), (\w+), (\d+), ", text, re.M)
    return struct.Struct("<" + "".join(n + {"uint8_t": "B", "uint16_t": "H", "uint32_t": "I"}[kind] for kind, _, n in items)), [(name, int(n)) for _, name, n in items]


def _states() -> tuple[int, int]:
    """追焦的状态有几格，每份几个字节。"""
    number = lambda name, file: int(re.search(rf"{name} = (\d+)", (ROOT / "firmware/features" / file).read_text(encoding="utf-8"))[1])
    return number("STATES", "focuslog.c"), number("FOCUS_STATE", "focus.h")


# ---- 从内存 ------------------------------------------------------------------
def _frame(bits, n, words) -> SimpleNamespace:
    v = {}
    for name, word, shift, size, signed in bits:
        x = words[word] >> shift & (1 << size) - 1
        v[name] = x - (1 << size) if signed and x >> size - 1 else x
    v["n"] = n
    v["area"] = f"{(v['area'] & 15) | v['area'] >> 4 << 13:#06x}"
    for name in ("there_sharp", "there_fine"):              # 高 4 位是指数。去掉的几位，算它在正中
        e, x = v[name] >> 6, v[name] & 63
        v[name] = (x << e) + (1 << e >> 1)
    v["off"], v["goal"] = (round(v["off"] / 1024 - 8, 4), v["goal"]) if v["off"] else (None, None)
    if not v["wobbled"]:                                    # 没有微动：这几格记的是它怎么一步一步地走
        if v["ran"]:
            v.update(stage=v["wobble"] & 15, order=v["wobble"] >> 4 & 15, ordered=v["wobble"] >> 8, usable=v["narrow"], fresh=v["near"])
            v["pace"] = v["half"] if v["ordered"] and v["order"] == ONE_STEP else None
        v.update(dict.fromkeys(("half", "wobble", "near", "narrow")))
    if not v["asked"]:
        v["freed"] = None
    for who in SOURCES:
        there = v["seen"] if who == "face" else v[f"{who}_w"]
        mine = SOURCES[n % 3] == who and there
        v[f"{who}_x"], v[f"{who}_y"] = (v["x"], 2 * v["y"]) if mine else (None, None)
        if who != "face" and not there:
            v[f"{who}_w"] = v[f"{who}_h"] = None
    v["person"] = None if v["person"] == 7 else v["person"]
    return SimpleNamespace(**{k: v.get(k) for k, _ in COLUMNS})


def _timed(clip: Clip, changes: list) -> None:
    """填上每帧的时刻和当时的镜头。开头盖掉了的，时刻从停的那一刻往回推。"""
    now, at = dict(zip(LENS, clip.raw["lens"])), {}
    for frame, item, value in changes:
        if frame <= clip.first:                                 # 第一帧时的，说明里已经有了。编号和它一样的，是以前录着像关了机，那一帧没有写完
            continue
        if frame >= clip.first + clip.lost:
            at.setdefault(frame, []).append((item, value))
        elif item != GAP:
            now[LENS[item]] = value
    ms = 0
    for k, f in enumerate(clip.frames):
        for item, value in at.get(f.n, ()):
            if item == GAP:
                f.dt = value
            else:
                now[LENS[item]] = value
        ms += f.dt if k else 0
        f.clip, f.ms, more = clip.number, ms, f.depth           # 逐帧只记焦深多了几格
        for name, value in now.items():
            setattr(f, name, value - (value >> 31 << 32) if name in ("far", "nearest") else value)
        f.depth += more
        if f.step == NO_STEP:
            f.step = None
    if clip.lost and clip.frames:
        ended = clip.stop if clip.raw["frames"][0] else clip.start + ms
        behind = max(0, ended - clip.start - ms - clip.frames[-1].dt)
        for f in clip.frames:
            f.ms += behind


def read(read) -> Log:
    """read(地址, 字节数) 可以是真相机，也可以是存下来的内存、测试里的相机模型。"""
    where = {name: (at, n) for name, at, n, _ in diag_fields()}
    get = lambda name: struct.unpack(f"<{where[name][1]}I", read(layout.DIAG_AT + where[name][0], 4 * where[name][1]))
    build = read(layout.DIAG_AT + 8, 24).split(b"\0")[0].decode("ascii", "replace")
    (total,), (made,), (frames_at, places_at, states_at, kept) = get("focus_frames"), get("focus_clips"), get("focus_rings")
    if not made:
        return Log(build)
    held = min(total, kept - 1)                             # 每样都多留了一格：正在写的那一格盖掉的是最旧的，写到一半关了机，那一格就是坏的
    if not kept or any(not layout.RAM_AT <= a < layout.DIAG_AT for a in (frames_at, places_at, states_at)):
        raise CameraError("对焦记录的开头对不上，相机上的程序和这份源码不是同一版")
    (form, items), bits, (states, size) = _clip_format(), _bits(), _states()
    slots = 4 * where["focus_clip"][1] // form.size
    table = read(layout.DIAG_AT + where["focus_clip"][0], form.size * slots)
    raws = {}
    for k in range(max(0, made - slots + 1), made):
        values = list(form.unpack_from(table, k % slots * form.size))
        raws[k] = {name: tuple(values.pop(0) for _ in range(n)) for name, n in items}
    used = min(total, kept)
    data, places = read(frames_at, 28 * used), struct.unpack(f"<{used}H", read(places_at, 2 * used))
    noted, times = get("focus_change"), get("focus_changes")[0]
    room = len(noted) // 2
    changes = [(noted[2 * (k % room)] >> 4, noted[2 * (k % room)] & 15, noted[2 * (k % room) + 1]) for k in range(max(0, times - room + 1), times)]
    out = Log(build, [], total, made)
    for k, raw in raws.items():
        first, end = raw["first"][0], raws[k + 1]["first"][0] if k + 1 in raws else total
        kept_from = max(first, total - held)
        clip = Clip(k + 1, raw, [_frame(bits, n, (*struct.unpack_from("<7I", data, n % kept * 28), places[n % kept])) for n in range(kept_from, end)], min(kept_from, end) - first)
        clip.whole = times < room or changes[0][0] <= first
        if raw["follows"][0] and k > made - states:
            clip.state = read(states_at + k % states * size, size)
        _timed(clip, changes)
        out.clips.append(clip)
    return out


# ---- 表格 --------------------------------------------------------------------
def beside(path: Path) -> Path:
    """每段的说明另存一份：对焦.csv 旁边是 对焦-每段.csv。"""
    return path.with_name(f"{path.stem}-每段{path.suffix}")


def save(log: Log, path: Path) -> list[Path]:
    """逐帧的一份，每行一帧；每段的一份，每列一段，上面是给人看的，下面是原始的数。"""
    text = lambda v: "" if v is None else str(int(v)) if isinstance(v, bool) else str(v)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:            # 带标记，表格软件才认得出中文
        out = csv.writer(f, lineterminator="\n")
        out.writerow([title for _, title in COLUMNS])
        out.writerows([text(getattr(r, name)) for name, _ in COLUMNS] for c in log.clips for r in c.frames)
    told = [facts(c) for c in log.clips]
    rows = [["第几段"] + [c.number for c in log.clips]]
    rows += [[title] + [t[title] for t in told] for title in (told[0] if told else ())]
    rows += [["盖掉的帧"] + [c.lost for c in log.clips], ["变化都在"] + [int(c.whole) for c in log.clips]]
    for name, values in (log.clips[0].raw.items() if log.clips else ()):
        rows += [[f"{name}.{k}"] + [c.raw[name][k] for c in log.clips] for k in range(len(values))]
    rows += [["state"] + [c.state.hex() for c in log.clips], ["程序", log.build], ["一共记过几帧", log.total], ["一共几段", log.made]]
    with open(beside(path), "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows(rows)
    return [path, beside(path)]


def load(path: Path) -> Log:
    """从 save 存下的两份表格读回来，和直接从相机读的一样。"""
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            titles, *lines = csv.reader(f)
        with open(beside(path), encoding="utf-8-sig", newline="") as f:
            table = {row[0]: row[1:] for row in csv.reader(f) if row}
        names, value = {title: name for name, title in COLUMNS}, lambda v: None if v == "" else v if v[:2] == "0x" else float(v) if "." in v else int(v)
        log = Log(table["程序"][0], [], int(table["一共记过几帧"][0]), int(table["一共几段"][0]))
        for i, number in enumerate(table["第几段"]):
            raw = {name: tuple(int(table[f"{name}.{k}"][i]) for k in range(n)) for name, n in _clip_format()[1]}
            log.clips.append(Clip(int(number), raw, [], int(table["盖掉的帧"][i]), table["变化都在"][i] == "1", bytes.fromhex(table["state"][i])))
        clips = {c.number: c for c in log.clips}
        for line in lines:
            f = SimpleNamespace(**{names[title]: value(v) for title, v in zip(titles, line) if title in names})
            clips[f.clip].frames.append(f)
        missing = [title for name, title in COLUMNS if title not in titles]
        if missing:
            raise CameraError(f"{path.name} 里没有“{'”“'.join(missing)}”这几列，不是这一版存下来的")
    except (KeyError, ValueError, IndexError, AttributeError) as e:
        raise CameraError(f"{path.name} 或者 {beside(path).name} 不是 ./s5 cam 存下来的，或者改过了（{type(e).__name__}：{e}）") from None
    return log


# ---- 算 ----------------------------------------------------------------------
STEPPING, WOBBLING, SWEEPING, LOCKED = 1, 2, 3, 4               # 对焦状态
DOING = {0: "还没开始", STEPPING: "一步一步走", WOBBLING: "微动", SWEEPING: "从头扫", LOCKED: "锁定", 6: "等待"}
ONE_STEP, ROUND = 3, (7, 8)                                     # 一步一步走：给镜头的命令是哪一种；来回的是哪两步，走一步，看清不清楚
MODELLED, STEPPERS = 5, (4, 6)                                  # 镜头的种类，见 lens_kind：会微动的，台架照它做；从来不微动的，台架也走得起来
BRIEF = 1000                                                    # 毫秒。漏认比这短的才算闪断，更久的多半是转过身、走出了画面
WARMING = 2000                                                  # 毫秒。刚开录这么久，估距本来就没有答案
HALVES, MORE = (65, 100), 15                                    # 微米。台架假设 f/2.8 时离焦这么多，两种滤镜的清晰度各掉一半；half_sharp 在台架上量出来的，约多这么多
STEADY = 43                                                     # 光圈读到的数差这么多以内，算没有变：六分之一档。镜头报的数自己会跳
KEPT = 3840                                                     # 相机留得住最后几帧


def f_number(aperture: int) -> float: return 2 ** (aperture / 512)


def stopped_down(clip: Clip) -> float:
    """光圈值是镜头最大光圈时的几倍。没有读到，就当一直开到最大。"""
    return f_number(clip.aperture) / f_number(clip.widest) if clip.aperture and clip.widest else 1.0


def depth(clip: Clip) -> float:
    """现在这档光圈，一个焦深是镜头位置的几格。原厂（0x0665AD9C、0x06611414）照光圈 × 10 微米算，再除以镜头报的一格多少微米，去掉零头：这里补上半格。
    它照的是镜头最大的光圈，收了光圈也还是那个数；用的时候再按现在的光圈放大（0x0659B98C、0x06607A1A），这里也一样。"""
    one = median([f.depth for f in clip.frames]) if clip.frames else clip.raw["lens"][3]
    if clip.lens_kind == 1 or one < 1:                          # 这种镜头原厂不算，一律当作 1 格；或者从来没有连续对焦过，没有读到
        return 10 * f_number(clip.aperture or 761)
    return (one + 0.5) * stopped_down(clip)


def microns(clip: Clip) -> float | None:
    """镜头位置的一格，是像面上的多少微米。每支镜头不一样，只能从焦深反推；光圈没有读到就不知道。"""
    return 10 * f_number(clip.aperture) / depth(clip) if clip.aperture else None


def clear(clip: Clip) -> float:
    """离对准多少格以内算清楚：弥散圆 0.03 毫米，也就是离焦光圈 × 30 微米，正好三个焦深。"""
    return 3 * depth(clip)


def together(clips: list) -> list[list]:
    """同一支镜头、同一个焦距、同一档光圈的几段放在一起。"""
    out = []
    for c in clips:
        same = lambda a: (a.lens_kind, a.protocol) == (c.lens_kind, c.protocol) and abs(a.raw["focal"][0] - c.raw["focal"][0]) <= 1 and abs(a.aperture - c.aperture) <= STEADY and abs(depth(a) - depth(c)) <= 0.1 * depth(c)
        group = next((g for g in out if same(g[0])), None)
        if group:
            group.append(c)
        else:
            out.append([c])
    return out


def runs(values) -> list[tuple]:
    """接连一样的合成一段：(值, 从第几个, 到第几个之前)。"""
    out = []
    for k, v in enumerate(values):
        if out and out[-1][0] == v:
            out[-1][2] = k + 1
        else:
            out.append([v, k, k + 1])
    return [tuple(r) for r in out]


def length(frames, start, end) -> int:
    """第 start 帧到第 end 帧之前，一共多少毫秒。"""
    return frames[end].ms - frames[start].ms if end < len(frames) else frames[-1].ms - frames[start].ms + frames[-1].dt


def lapses(clip: Clip) -> tuple[list, list, int]:
    """漏认脸：（一闪就回来的，很久没有回来的，各几毫秒；一共看了几毫秒，不算很久的那些）。头一次认出以前、最后一次认出以后不算。"""
    F, seen = clip.frames, [k for k, f in enumerate(clip.frames) if f.face]
    if not seen:
        return [], [], 0
    gone = [length(F, a + seen[0], b + seen[0]) for face, a, b in runs([f.face for f in F[seen[0]:seen[-1] + 1]]) if not face]
    brief, long = [g for g in gone if g <= BRIEF], [g for g in gone if g > BRIEF]
    return brief, long, length(F, seen[0], seen[-1] + 1) - sum(long)


def searching(f) -> bool:
    """这一帧在找对准的地方：微动，或者一步一步地走。这时原厂才估距。刚开始走的头几步，那里放的还是以前的答案。"""
    return bool(f.ran) and (f.state == WOBBLING or f.state == STEPPING and f.stage in ROUND)


def answers(clip: Clip) -> tuple[int, int]:
    """找着的帧里，估距有答案的几帧，一共几帧。锁定的、刚开录的不算，那时本来就没有。"""
    due = [f for f in clip.frames if searching(f) and f.ms >= WARMING]
    return sum(f.off is not None for f in due), len(due)


def renewed(clip: Clip) -> tuple[int, int]:
    """估距的答案换过几次，一共看了几帧接连有答案的。原厂只认自己问的那一份，没有新的就留着旧的：真的在估，两三帧就换一个。"""
    kept = [((a.off, a.goal), (b.off, b.goal)) for a, b in zip(clip.frames, clip.frames[1:]) if searching(a) and searching(b) and a.off is not None and b.off is not None]
    return sum(a != b for a, b in kept), len(kept)


def head_size(f) -> float:
    """人头框折算成脸有多大。和追焦里一样只看宽：人走到跟前，头顶出了画面，高会给切短。"""
    return f.head_w * 0.75


def head_ratio(clip: Clip) -> tuple[float, float, int] | None:
    """人头框折算成脸，是人脸框的几倍：（中位，散多少，几帧）。只看两样都是当时认出来的帧。"""
    got = [head_size(f) / f.box for f in clip.frames if f.face and f.kind == 0 and f.box and f.head_w]
    return (median(got), spread(got), len(got)) if len(got) >= 24 else None


def median(v) -> float:
    v = sorted(v)
    return (v[len(v) // 2] + v[(len(v) - 1) // 2]) / 2


def spread(v) -> float:
    """离中位多远，合成标准差：几个离谱的带不动它。"""
    middle = median(v)
    return 1.4826 * median([abs(x - middle) for x in v])


def heading(sizes: list, ms: list, reach=400) -> list[int | None]:
    """每帧时人在往哪边走：1 走近，-1 走远，0 站着，None 看不出来。sizes 是框或者脸有多大，没有的填 None。
    拿前后各 reach 毫秒的大小配一条直线，变得比每秒一成还慢，就算站着。起步的那一刻，配出来的正好是走起来以后的一半快：不到附近最快的一半，也还站着。"""
    known = [(t, math.log(s)) for t, s in zip(ms, sizes) if s]
    times, pace = [t for t, _ in known], []
    for t in ms:
        near = known[bisect.bisect_left(times, t - reach):bisect.bisect_right(times, t + reach)]
        if len(near) < 6 or not near[0][0] <= t <= near[-1][0]:
            pace.append(None)
            continue
        x, y = sum(a for a, _ in near) / len(near), sum(b for _, b in near) / len(near)
        pace.append(1000 * sum((a - x) * (b - y) for a, b in near) / sum((a - x) ** 2 for a, _ in near))
    out = []
    for t, v in zip(ms, pace):
        most = max((abs(w) for w in pace[bisect.bisect_left(ms, t - reach):bisect.bisect_right(ms, t + reach)] if w is not None), default=0)
        out.append(None if v is None else 0 if abs(v) < max(0.1, most / 2) else 1 if v > 0 else -1)
    return out


def standing(sizes: list, ms: list) -> list[bool]:
    """每帧时人站着没有。看不出来的算没有站着。整段没有走动过的是坐着说话：头一直在动，半秒里框就能变一成，前后各看一秒才看得出人动没动。"""
    return [way == 0 for way in heading(sizes, ms, 400 if walked(sizes) else 1000)]


def side(f) -> int:
    """这一帧命令镜头离开微动的中心多远。"""
    return f.wobble if f.near else -f.wobble


def wobble(clips) -> SimpleNamespace | None:
    """镜头照命令走了没有。每帧命令它：中心移 half + added，再往一边走 wobble。拿命令去配它报的位置，看晚几帧、各走了命令的几倍。
    台架假设两样都是 1 倍：微动往两边各走一个幅度，相邻两帧就差两个。"""
    best = None
    for late in range(5):
        rows = []
        for F in (c.frames for c in clips):
            for k in range(1, len(F) - late):
                if all(f.wobble for f in F[k - 1:k + late + 1]):
                    a, b = F[k - 1:k + 1]
                    rows.append((b.half + b.added, side(b) - side(a), F[k + late].lens - F[k + late - 1].lens))
        xx, yy, xy = sum(x * x for x, *_ in rows), sum(y * y for _, y, _ in rows), sum(x * y for x, y, _ in rows)
        if len(rows) < 24 or not xx * yy - xy * xy:
            continue
        xz, yz = sum(x * z for x, _, z in rows), sum(y * z for _, y, z in rows)
        middle, wide = (xz * yy - yz * xy) / (xx * yy - xy * xy), (yz * xx - xz * xy) / (xx * yy - xy * xy)
        off = sum(abs(z - middle * x - wide * y) for x, y, z in rows) / len(rows)
        if best is None or off < best.off:
            best = SimpleNamespace(late=late, middle=middle, wide=wide, off=off)
    return best


def middles(clip: Clip) -> list[float]:
    """每帧时微动的中心在哪里：从镜头报的位置里去掉微动。"""
    F, fit = clip.frames, wobble([clip]) or SimpleNamespace(late=2, wide=1.0)
    return [f.lens - (fit.wide * side(g) if g.wobble else 0) for g, f in zip(F[:1] * fit.late + F, F)]


def stands(clip: Clip, still: list[bool]) -> list[tuple[int, int]]:
    """人不走动的几段：（从第几帧，到第几帧之前）。刚停下的头一秒不算，那是镜头还在追；剩下不到一秒半的也不算。长的切成三秒左右一段。"""
    F, out = clip.frames, []
    for yes, a, b in runs(still):
        if yes and a:
            a = next((k for k in range(a, b) if F[k].ms >= F[a].ms + 1000), b)
        if yes and a < b and length(F, a, b) >= 1500:
            parts = min(b - a, max(1, round(length(F, a, b) / 3000)))
            out += [(a + (b - a) * i // parts, a + (b - a) * (i + 1) // parts) for i in range(parts)]
    return out


def swing(clip: Clip, still: list[bool]) -> tuple[float, float, float] | None:
    """人不走动时，镜头三秒里来回多少个焦深（去掉最远的一成，取几段里中间的）、每秒一共走多少个，看了多少秒。身子前倾一下，镜头本来就该动，所以不拿整段来量。"""
    F, at, one, got = clip.frames, middles(clip), depth(clip), []
    for a, b in stands(clip, still):
        v = sorted(at[a:b])
        cut = len(v) // 20
        got.append((length(F, a, b) / 1000, (v[-1 - cut] - v[cut]) / one, sum(abs(y - x) for x, y in zip(at[a:b], at[a + 1:b])) / one))
    seconds = sum(s for s, *_ in got)
    return (median([w for _, w, _ in got]), sum(p for *_, p in got) / seconds, seconds) if got else None


def calm(clip: Clip, still: list[bool]) -> tuple[float, float] | None:
    """人不走动时，估距说的地方比镜头停的地方偏多少个焦深（正的是更近），散多少个。镜头停的地方，是原厂自己找到的最清楚处；真的对没对准，要和成片对上才知道。"""
    at, one, got = middles(clip), depth(clip), []
    for a, b in stands(clip, still):
        got += [f.goal - median(at[a:b]) for f in clip.frames[a:b] if searching(f) and f.goal is not None]
    return (median(got) / one, spread(got) / one) if len(got) >= 24 else None


def gait(clip: Clip) -> tuple[float, float, float] | None:
    """一步一步走的镜头怎么走：一步的中位、最大是几个焦深，隔几帧走一步。"""
    F, one = clip.frames, depth(clip)
    at = [k for k, f in enumerate(F) if f.pace]
    size, apart = [abs(F[k].pace) / one for k in at], [b - a for a, b in zip(at, at[1:]) if b - a <= 8]        # 隔得更久的，是中间锁定过
    return (median(size), max(size), median(apart)) if len(apart) >= 12 else None


def halted(clip: Clip) -> str | None:
    """不微动的时候，在同一步上停了一秒以上：停在哪里，在等什么。"""
    F = clip.frames
    longest = max(((length(F, a, b), stage, F[a:b]) for stage, a, b in runs([f.stage if f.ran and f.state == STEPPING else None for f in F]) if stage is not None), key=lambda r: r[0], default=(0, 0, []))
    ms, stage, held = longest
    if ms < 1000:
        return None
    most = lambda yes: sum(map(yes, held)) > len(held) / 2
    why = "原厂一直说上一格画面不能用" if most(lambda f: not f.usable) else "没有等到新的画面" if most(lambda f: not f.fresh) else "在等镜头把上一条命令做完" if most(lambda f: f.order in (1, ONE_STEP)) else "不知道在等什么"
    return f"对焦停在第 {stage} 步不走，最长 {ms / 1000:.1f} 秒：{why}"


def farthest(clip: Clip) -> int:
    """镜头走得最快的那一帧，走了几格。"""
    return max((abs(b.lens - a.lens) for a, b in zip(clip.frames, clip.frames[1:])), default=0)


def said(frames, reach=250, late=3) -> dict:
    """照估距说的，每帧时镜头该在哪里：它的一格很粗，拿前后四分之一秒里的答案配一条直线。它说的是 late 帧以前的画面。"""
    got, out = [(frames[k - late].ms, f.goal) for k, f in enumerate(frames) if f.goal is not None and searching(f) and k >= late], {}
    ms = [t for t, _ in got]
    for k, f in enumerate(frames):
        near = got[bisect.bisect_left(ms, f.ms - reach):bisect.bisect_right(ms, f.ms + reach)]
        if len(near) >= 5:
            x, y = sum(t for t, _ in near) / len(near), sum(g for _, g in near) / len(near)
            wide = sum((t - x) ** 2 for t, _ in near)
            out[k] = y + (sum((t - x) * (g - y) for t, g in near) / wide * (f.ms - x) if wide else 0)
    return out


def walked(sizes: list) -> bool:
    """这一段里人走动过：脸的大小差过一半以上。坐着说话、转头、前倾，都差不到这么多。"""
    known = sorted(s for s in sizes if s)
    return len(known) >= 48 and known[len(known) * 9 // 10] > 1.5 * known[len(known) // 10]


def half_sharp(clips, name: str) -> float | None:
    """清晰度掉一半时，离焦几格。微动让相邻两帧离焦不一样：看清晰度跟着变多少，就是这里的坡度；从对准的地方一段段加起来，加到一半。
    这样光线、脸上的细节慢慢变都不要紧。估距本身有误差，越靠近对准的地方越说不准往哪边偏，所以量出来偏大，见 MORE。只用人走动过、没有追焦的段，
    别的段糊得不够，偏得更多。没有走到那么糊就是 None。"""
    moved = [c for c in clips if walked([f.face and f.box for f in c.frames])]
    clips = [c for c in moved if not c.follows] or moved or clips
    best, right = None, [said(c.frames) for c in clips]
    for late in range(4):                                       # 清晰度说的是几帧以前的画面，挑最配得上的
        rows = []
        for F, there in zip((c.frames for c in clips), right):
            for k in range(late + 1, len(F)):
                a, b, x, y = F[k - 1], F[k], k - 1 - late, k - late
                if searching(a) and searching(b) and x in there and y in there and min(getattr(a, name), getattr(b, name)) >= 50:
                    before, after = F[x].lens - there[x], F[y].lens - there[y]
                    if abs(after - before) >= 1:
                        rows.append(((before + after) / 2, after - before, math.log(getattr(b, name) / getattr(a, name))))
        if len(rows) < 100:
            continue
        u, v = [-x * d for x, d, _ in rows], [r for *_, r in rows]
        p, q = sum(u) / len(u), sum(v) / len(v)
        fits = sum((a - p) * (b - q) for a, b in zip(u, v)) / math.sqrt(sum((a - p) ** 2 for a in u) * sum((b - q) ** 2 for b in v) or 1)
        if best is None or fits > best[0] * 1.1:
            best = fits, rows
    if not best or best[0] < 0.1:
        return None
    wide, parts, total, slope = max(6, depth(clips[0]) / 2), {}, 0.0, None
    for x, d, r in best[1]:
        parts.setdefault(int(abs(x) // wide), []).append((-r if x > 0 else r, d))
    for k in range(80):
        part = parts.get(k, ())
        if len(part) >= 6:
            slope = max(0.0, sum(r * d for r, d in part) / sum(d * d for _, d in part))
        elif slope is None or not any(len(parts.get(i, ())) >= 6 for i in range(k, k + 5)):
            return None
        if total + slope * wide >= math.log(2):
            return (k + (math.log(2) - total) / (slope * wide)) * wide
        total += slope * wide
    return None


def starts(clip: Clip) -> list[int]:
    """追焦在第几帧起步。开录时已经在跟的不算；半按一下快门，那几帧它没有在看，松开以后接着跟的也不算。"""
    ran = [k for k, f in enumerate(clip.frames) if f.ran]
    return [k for before, k in zip(ran, ran[1:]) if clip.frames[k].on and not clip.frames[before].on]


def stuck(clip: Clip) -> list[str]:
    """追焦长时间糊着的两种样子，各在第几秒、多久：来回甩过了头，就锁在那里；估距一直没有核对完，只照着框走。"""
    F, out, one = clip.frames, [], depth(clip)
    if not clip.follows:
        return out
    usual = sorted(f.sharp for f in F)[len(F) * 9 // 10]
    for yes, a, b in runs([f.state == LOCKED and f.sharp < usual / 2 for f in F]):
        if yes and length(F, a, b) >= 2000:
            gave = [f.added for f in F[max(0, a - 48):a] if abs(f.added) >= one]
            swung = sum((x > 0) != (y > 0) for x, y in zip(gave, gave[1:]))
            if swung >= 3:
                out.append(f"第 {F[a].ms / 1000:.1f} 秒起，锁在糊的地方 {length(F, a, b) / 1000:.1f} 秒，在那以前追焦来回推了 {swung + 1} 次：是甩过了头")
    for yes, a, b in runs([f.on and not f.told for f in F]):
        led = sum(length(F, k, k + 1) for k in range(a, b) if F[k].face or F[k].head_w)     # 脸和头都认不出时也还算在跟，可是没有框带着走，追焦已经放手，在等他回来
        if yes and led >= 3000:
            out.append(f"第 {F[a].ms / 1000:.1f} 秒起，追了 {led / 1000:.1f} 秒，估距一直没有核对完，只照着框走")
    return out


# ---- 说 ----------------------------------------------------------------------
def movies(clip: Clip) -> list[str]:
    """录像的文件名里那 7 位数字，P1000123.MOV 是 1000123。开始录像以后才变过来的才是它；一直没有变，就是开始以前已经定了。录得长会分成几个文件，只知道头尾两个。"""
    names = clip.raw["name"][:1] if not clip.names else clip.raw["name"][1:]
    return list(dict.fromkeys(f"{v >> 16}{v & 0xFFFF:04d}" for v in names if 100 <= v >> 16 <= 999 and 0 < v & 0xFFFF <= 9999))


def facts(clip: Clip) -> dict:
    """这一段是怎么录的，一项一句。"""
    F, (av, _, low, high), rate = clip.frames, clip.raw["aperture"], RATES[clip.rate] if clip.rate < len(RATES) else f"帧率 {clip.rate} "
    seconds, ended = (clip.stop - clip.start) / 1000 if clip.raw["frames"][0] else (F[-1].ms if F else 0) / 1000, bool(clip.raw["frames"][0])
    return {
        "多长": f"{seconds:.1f} 秒" + ("" if ended else "，没有看到它停"),
        "还在的帧": len(F),
        "规格": f"{SIZES.get(clip.size, f'尺寸 {clip.size}')} {rate}p {AREAS[clip.region] if clip.region < 4 else f'区域 {clip.region}'}",
        "人脸追焦": "开" if clip.follows else "关",
        "录像文件": "、".join(f"P{n}" for n in movies(clip)) or "不知道",
        "镜头": f"{clip.raw['focal'][0]} 毫米，种类 {clip.lens_kind}（通信方式 {clip.protocol}）",
        "光圈": f"f/{f_number(av):.1f}" + ("" if high - low <= STEADY else f"（f/{f_number(low):.1f} 到 f/{f_number(high):.1f}）") + (f"（镜头最大 f/{f_number(clip.widest):.1f}）" if clip.widest and av - clip.widest > STEADY else "") if av else "读到 0",
        "一个焦深": f"{depth(clip):.0f} 格" + (f"，{10 * f_number(av):.0f} 微米" if av else ""),
        "行程": f"{clip.raw['lens'][1]} 到 {clip.raw['lens'][2]}",
        "一帧最多走": ("镜头没有报" if clip.raw["lens"][4] == NO_STEP else f"{clip.raw['lens'][4]} 格") + f"，这一段里最快的一帧走了 {farthest(clip)} 格，{farthest(clip) / depth(clip):.1f} 个焦深",
        "给不给估距": "给" if clip.estimates & 1 else "不给",
        "对焦速度、灵敏度": f"{clip.speed - 5:+d}、{clip.sensitivity - 3:+d}".replace("+0", "0"),
    }


def checks(clips: list) -> list[str]:
    """台架里照原厂代码推的几件事，拿同一支镜头、同一档光圈的几段合起来核对。微动的幅度，只有会微动的镜头才有。"""
    av, one = clips[0].aperture, depth(clips[0])
    steps, seen, out = [], lambda pick: "、".join(dict.fromkeys(str(pick(c)) for c in clips)), []
    for F in (c.frames for c in clips):
        still = standing([f.box or None for f in F], [f.ms for f in F])
        steps += [abs(b.lens - a.lens) for a, b, s in zip(F, F[1:], still) if s and a.wobble and b.wobble]
    fit = wobble(clips)
    if fit and len(steps) >= 24:
        kind = "和模拟的一样" if 0.8 <= fit.wide <= 1.2 else "只有模拟的一半，模拟里的微动要减半，门槛全部重定" if 0.35 <= fit.wide <= 0.65 else "和模拟的对不上"
        out.append(f"微动幅度：人站着时相邻两帧差 {median(steps):.0f} 格，{median(steps) / one:.1f} 个焦深" + (f"，{median(steps) * microns(clips[0]):.0f} 微米" if av else "")
                   + f"；往两边各走命令的 {fit.wide:.2f} 倍（1 倍对，0.5 倍是只走半个），{kind}。中心照命令走 {fit.middle:.2f} 倍，晚 {fit.late} 帧")
    elif clips[0].lens_kind not in STEPPERS:
        out.append("微动幅度：站着微动的帧太少，看不出来")
    used = seen(lambda c: f"{c.aperture} 和 {c.raw['aperture'][1]}")
    widest = clips[0].widest
    out.append(f"光圈：镜头报的和对焦抄走的是 {used}，合 f/{f_number(av):.2f}，两个一样才对；镜头最大的是 {widest}，合 f/{f_number(widest):.2f}。都和镜头上的差不到一成才对" if av else "光圈：读到 0")
    three, zoomed = seen(lambda c: "/".join(map(str, c.raw["focal"]))), sum(f.zooming for c in clips for f in c.frames)
    times = seen(lambda c: f"{c.focal_times}（{c.focal_times / max(1, c.raw['focal'][1]):g} 倍）")
    out.append(f"焦距：三处是 {three} 毫米，它的若干倍是 {times}，{f'有 {zoomed} 帧当作在变焦' if zoomed else '没有当作在变焦'}。三处一样、整数倍、没有变焦才对")
    half = [half_sharp(clips, name) for name in ("sharp", "fine")]
    if any(half) and av:
        out.append("清晰度掉一半：离焦 " + "、".join(f"{h * microns(clips[0]):.0f} 微米" if h else "没有糊到那么多" for h in half) + "，两种滤镜。照模拟时的假设，这样量出来应当是 " + "、".join(f"{b * f_number(av) / 2.8 + MORE:.0f}" for b in HALVES) + " 上下")
    else:
        out.append("清晰度掉一半：没有糊到那么多，或者估距的答案太少，看不出来")
    return out


def troubles(clip: Clip) -> tuple[list[str], list[str]]:
    """不对劲的，直接说：（改一下设置、换个拍法就好的，只是告诉你的）。"""
    F, fix, note = clip.frames, [], []

    def say(wrong, text, to=note):
        if wrong:
            to.append(text)
    say(clip.lost, f"开头的 {clip.lost} 帧已经被后面的盖掉了")
    if not F:
        return fix, note
    _, _, low, high = clip.raw["aperture"]
    ran, boxes = [f for f in F if f.ran], sum(1 for f in F if f.seen)
    fps, idle = 1000 * (len(F) - 1) / max(1, F[-1].ms - F[0].ms), len(F) - len(ran)
    named = float(RATES[clip.rate]) if clip.rate < len(RATES) else 0
    double = len(F) > 48 and named and abs(fps / named - 2) < 0.1
    say(double, f"传感器每秒读 {fps:.0f} 帧，是录像的两倍，每读一帧都对一次焦：相机只留得住最后 {KEPT / max(1, fps):.0f} 秒。画质改成 4K，图像区域改成全画幅，就是每秒 {named:.0f} 帧（1080p、APS-C、逐像素都会读两倍）", fix)
    say(not clip.aperture, "光圈读到 0：镜头没有报光圈，原厂对焦时就当它是 f/1.0，不能拿来和电脑上的模拟比。关机，把镜头取下来重新装一次再试；还是 0 也照拍", fix)
    say(clip.aperture and not clip.widest, "镜头最大的光圈读到 0：焦深只好当成现在这档光圈的，光圈没有开到最大的话，“清楚”的门槛就偏严")
    say(clip.aperture and clip.widest - clip.aperture > STEADY, f"镜头最大的光圈读到 f/{f_number(clip.widest):.1f}，比现在的 f/{f_number(clip.aperture):.1f} 还小：读错了地方，焦深、“清楚”的门槛都别信")
    say(clip.aperture and high - low > STEADY, "光圈中途变过：曝光改用 M 档，光圈才固定得住", fix)
    say(not boxes, "整段没有人脸框：打开人脸识别，让人面对镜头", fix)
    say(boxes and not any(f.face for f in F), "有人脸框，却没有一帧是当时认出来的脸：人走近一点，脸朝着镜头，灯亮一点", fix)
    say(clip.areas not in (8, 0x19), f"对焦区域不是人脸识别（编号 {clip.areas}）：改成人脸识别", fix)
    say(clip.mode != 5, f"对焦方式不是 AFC（编号 {clip.mode}）：拨到 AFC", fix)
    say(not ran, "整段连续对焦都没有在跑，焦深、行程是开录以前读到的。有意锁住焦点拍的，就是这样；不然把“连续AF”打开，拨到 AFC，松开 AF LOCK", fix)
    say(clip.speed != 5 or clip.sensitivity != 3, f"录像的对焦速度、灵敏度不是 0，是 {clip.speed - 5:+d} 和 {clip.sensitivity - 3:+d}：在“AF 自定义设置（视频）”里都改成 0，电脑上是按 0 模拟的", fix)
    if clip.lens_kind not in STEPPERS and sum(f.state != LOCKED for f in ran) >= 24 and not any(f.state == WOBBLING for f in ran):
        why = "快门比一帧还慢，原厂就不微动，追焦也不起作用。快门调到 1/100 这样快" if clip.exposure > 1 else "传感器每秒读超过 60 帧，原厂就不微动，追焦也不起作用。换成 24p" if fps > 62 else ""
        say(True, "整段没有微动过：" + (why or f"对焦状态是 {'、'.join(str(s) for s in sorted({f.state for f in ran}))}，原厂对这支镜头用的是别的办法，追焦帮不上"), fix if why else note)
    say(not clip.estimates & 1, "这支镜头不给估距：整段都没有估距不是它不准，换一支给估距的才看得出来")
    changed, kept = renewed(clip)
    say(kept >= 48 and changed < kept / 10, f"估距的答案 {kept} 帧里只换了 {changed} 次：多半是以前留下的旧答案，没有真的在估，这一段的估距别信")
    say(not any(f.network for f in F[1:]), "认人头和身体的网络没有在跑，人头框和身体框靠不住")
    say(idle and ran, f"有 {idle} 帧（{sum(f.dt for f in F if not f.ran) / 1000:.1f} 秒）连续对焦没有在跑：锁着焦点、半按着快门，或者在手动对焦")
    say(ran and clip.raw["lens"][1] >= clip.raw["lens"][2], "镜头不报行程，追焦用不了")
    say(any(f.zooming for f in F), f"有 {sum(f.zooming for f in F)} 帧原厂当作正在变焦")
    elsewhere = sum(bool(f.zone) for f in ran) / max(1, len(ran))
    say(elsewhere >= 0.01 and clip.lens_kind not in STEPPERS, f"对焦看的有 {100 * elsewhere:.0f}% 不是第 0 区，追焦却只看第 0 区的清晰度")
    say(len(F) > 48 and named and not double and abs(fps / named - 1) > 0.1, f"每秒记了 {fps:.1f} 帧，规格却是 {named:g}：不是每一帧都对焦，或者有漏掉的")
    say(any(f.dt >= 255 for f in F[1:]), f"中间断过，最长 {max(f.dt for f in F[1:] or F) / 1000:.1f} 秒")
    say(clip.lens_kind not in (MODELLED, *STEPPERS), f"这支镜头是种类 {clip.lens_kind}，电脑上没有模拟过，下面的核对不一定成立")
    say(clip.lens_kind == 1, "这种镜头原厂不算焦深，一格当成 1 微米来算，下面的焦深、微米都靠不住")
    say(halt := halted(clip), halt)
    say(not clip.whole, "焦距、焦深变得太多，前面的变化盖掉了：这一段里，焦深、焦距、行程那几列前面的数不准，“清楚”的门槛也可能不对，判断重算不了")
    jumps = "、".join(name for i, name in enumerate(("焦距", "无穷远", "最近", "焦深", "一帧最多走")) if clip.jumps >> i & 1)
    say(jumps, f"{jumps}一直在来回跳：头几次以后，差得不多的没有再记，这几列只准到一个焦深以内，判断重算出来可能差几帧")
    say(not clip.raw["frames"][0], "没有看到它停：录着像就关了机，或者刚停就关掉了对焦记录。最后几帧可能不全")
    say(len(movies(clip)) > 1, "录像分成了几个文件，或者录像时又拍了照片")
    return fix, note


def share(values) -> str:
    """各占几成，多的在前：一步一步走 71%、锁定 29%。"""
    return "、".join(f"{DOING.get(v, f'状态 {v}')} {100 * n / len(values):.0f}%" for v, n in Counter(values).most_common())


def roll(log: Log) -> list[str]:
    """每段一行：多长、是哪个文件、盖掉了多少、有没有要改的。"""
    out = []
    for c in log.clips:
        told, fix = facts(c), troubles(c)[0]
        gone = f"  开头的 {c.frames[0].ms / 1000:.1f} 秒已经盖掉了" if c.lost and c.frames else "  已经全部盖掉了" if c.lost else ""
        out.append(f"  第 {c.number} 段  {told['多长']}  {told['录像文件']}{gone}" + (f"  要改 {len(fix)} 处，见上面" if fix else ""))
    return out


def summary(log: Log) -> list[str]:
    """每段几行。"""
    if not log.made:
        return ["对焦记录：没有。打开以后录像才会记；读出来以前取过电池，或者关机放了半天以上，也就没有了"]
    held = sum(len(c.frames) for c in log.clips)
    gone = f"最早的 {log.total - held:,} 帧已经被盖掉了" if log.total > held else "都还在"
    out = [f"对焦记录：一共 {log.made} 段，{log.total:,} 帧，{gone}"]
    if log.made > len(log.clips):
        out.append(f"  只留着最后 {len(log.clips)} 段")
    wrong = [c for c in log.clips if c.lens_kind in STEPPERS and any(f.state == WOBBLING for f in c.frames)]
    if wrong:                                                   # 依据是代码，和相机上看过的一小段，所以大声说
        out += ["", f"！！！第 {'、'.join(str(c.number) for c in wrong)} 段：种类 {wrong[0].lens_kind} 的镜头录像时微动了（{sum(f.state == WOBBLING for c in wrong for f in c.frames)} 帧）。照原厂代码推，它从来不微动：这一条推错了，人脸追焦对它也起作用，开着追焦的几段要补拍"]
    for c in log.clips:
        F, told = c.frames, facts(c)
        out += ["", f"第 {c.number} 段：{told['多长']}，{len(F):,} 帧，{told['规格']}，人脸追焦{told['人脸追焦']}，录像文件 {told['录像文件']}"]
        out.append(f"  {told['镜头']}，{told['光圈']}，一个焦深 {told['一个焦深']}，镜头一帧最多走多远：{told['一帧最多走']}")
        if F:
            brief, long, looked = lapses(c)
            if looked:
                out.append(f"  认脸：每秒漏认 {sum(brief) / looked:.2f} 秒，最长一次 {max(brief, default=0) / 1000:.1f} 秒" + (f"；另有 {len(long)} 次一秒以上认不出，一共 {sum(long) / 1000:.1f} 秒" if long else ""))
            ran, step = [f.state for f in F if f.ran], gait(c)
            if ran:
                out.append(f"  对焦状态：{share(ran)}" + (f"，从头扫过 {n} 次" if (n := sum(s == SWEEPING for s, *_ in runs(ran))) else ""))
            if c.lens_kind in STEPPERS:
                out.append("  这一种镜头不微动，一步一步地走。人脸追焦对它不起作用，开不开都一样" if c not in wrong else "  这一种镜头本来应当不微动，这一段里却有，见最上面")
            if step:
                out.append(f"  一步一步走：一步多半是 {step[0]:.1f} 个焦深，最大 {step[1]:.1f} 个，隔 {step[2]:g} 帧走一步")
            (got, due), still = answers(c), standing([f.box or None for f in F], [f.ms for f in F])
            quiet, sway = calm(c, still), swing(c, still)
            out.append((f"  估距：{'走着' if step else '微动'}的帧里 {100 * got / due:.0f}% 有答案" if due else "  估距：微动、走着的帧太少，看不出有几成答案")
                       + (f"；人不走动时，说的地方比镜头停的偏 {quiet[0]:+.1f} 个焦深（正的是更近），散 {quiet[1]:.1f} 个" if quiet else ""))
            head = head_ratio(c)
            if head:
                out.append(f"  人头框折算成脸，是人脸框的 {head[0]:.2f} 倍，散 {100 * head[1]:.0f}%")
            if sway:
                out.append(f"  人不走动的 {sway[2]:.0f} 秒里，镜头来回 {sway[0]:.1f} 个焦深")
            if c.follows:
                begun = "、".join(f"{F[k].ms / 1000:.1f}" for k in starts(c))
                out.append(f"  追焦起步 {len(starts(c))} 次{f'（第 {begun} 秒）' if begun else ''}，信得过估距的有 {100 * sum(f.told for f in F) / len(F):.0f}% 的帧")
        fix, note = troubles(c)
        out += [f"  要改：{line}" for line in fix] + [f"  注意：{line}" for line in (*note, *(stuck(c) if F else ()))]
    for clips in together([c for c in log.clips if c.frames]):
        told = facts(clips[0])
        out += ["", f"核对电脑上模拟时的假设，{told['镜头']}、{told['光圈'] if clips[0].aperture else '光圈读到 0'}，第 {'、'.join(str(c.number) for c in clips)} 段合起来看：", *(f"  {line}" for line in checks(clips))]
    return out
