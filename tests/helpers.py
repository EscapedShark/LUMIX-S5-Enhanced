"""测试共用的小工具。"""
from __future__ import annotations

import struct

import catalog
from catalog.model import Word
from tools import font, layout
from tests.camera import ALIAS, BITS, DOWN, IMG, INFO, NEXT, OK, RIGHT, Camera, info

INDEX = {s.key: i for i, s in enumerate(catalog.SETTINGS)}
PAGES = [p.title for p in catalog.PAGES]
SETTINGS_AT = layout.KEEP_AT + 8                        # Keep 里设置数组的位置
NO_SETTINGS = {s.key: s.default for s in catalog.SETTINGS}


def settings_file(values: dict) -> bytes:
    return ("".join(f"{k} = {v}\n" for k, v in values.items()) + "end\n").encode()


def camera(values=None, prepare=None, files=None, **kw) -> Camera:
    """带着一份设置文件装上电池并载入程序。prepare 在载入之前调整相机。"""
    card = dict(files or {})
    if values is not None:
        card[layout.SETTINGS_FILE] = settings_file(values)
    c = Camera(card, **kw)
    if prepare:
        prepare(c)
    return c.load()


def let_go(c: Camera, ms=2000, drawing=True) -> Camera:
    """DISP 已经按着，再过 ms 毫秒松开。drawing：这期间原厂一直在重画，每次重画都会经过我们。"""
    for _ in range(ms // 100):
        c.tick(100)
        if drawing:
            c.stock_frame()
    c.raw(up=BITS[INFO])
    return c


def hold_disp(c: Camera, ms=2000, drawing=True) -> Camera:
    """关机，按住 DISP 再开，过 ms 毫秒松开。"""
    c.restart()
    c.raw(down=BITS[INFO])
    return let_go(c, ms, drawing)


def settings(c: Camera) -> dict:
    raw = c.read(SETTINGS_AT, len(catalog.SETTINGS))
    return {s.key: raw[i] for i, s in enumerate(catalog.SETTINGS)}


def on_card(files: dict):
    """卡上的文件会给出什么设置：先看 TXT，再看 BAK；都不完整时为 None。"""
    for name in (layout.SETTINGS_FILE, layout.SETTINGS_BACKUP):
        text = files.get(name, b"").decode("utf-8", "replace")      # 写到一半的，可能断在一个字中间
        if text.endswith("\nend\n"):
            found = dict(line.split("#")[0].split(" = ") for line in text.splitlines() if " = " in line and not line.startswith("#"))
            return {**NO_SETTINGS, **{k: int(v) for k, v in found.items()}}
    return None


def flags(c: Camera) -> dict:
    boot, drive, unsaved, failed, later = struct.unpack("<I4B", c.read(layout.KEEP_AT, 8))
    return dict(boot=boot, drive=drive, unsaved=unsaved, save_failed=failed, apply_later=later)


class Cards:
    """从现在起，记下在哪张卡上打开了哪个文件来读、来写。locked 里的卡槽写不进（写保护），读照常；half 里的文件写到一半出错。"""
    def __init__(self, c: Camera, locked="", half=()):
        self.c, self.locked, self.half, self.read, self.written = c, locked, half, [], []
        c.on_fs_open, c.on_fs_write = self.open, self.write

    def open(self, a):
        file, reading = (chr(a[0]), self.c.text(a[2])), a[3] & 0xFFFF == 1
        if reading:
            self.read.append(file)              # 没有这个文件也算读过
        elif file[0] in self.locked:
            return 0xA601
        failed = Camera.on_fs_open(self.c, a)
        if not reading and not failed:
            self.written.append(file)
        return failed

    def write(self, a):
        files, name, _ = self.c.open_files[a[0]]
        slot = next(k for k, v in self.c.card.items() if v is files)
        if (slot, name) not in self.half:
            return Camera.on_fs_write(self.c, a)
        files[name] += self.c.read(a[1], a[3] // 2)
        return 0xA40C


def wrong_glyphs(c: Camera) -> tuple[int, list]:
    """（已经解开几个字，其中和字库不一样的）。"""
    names, every = info()["symbols"], font.glyphs()
    have, bits = c.read(names["g_have"], len(every)), c.read(names["g_glyphs"], len(every) * font.BYTES)
    return sum(have), [ch for n, (ch, _, right) in enumerate(every) if have[n] and bits[n * font.BYTES:(n + 1) * font.BYTES] != right]


def _frame(c: Camera) -> tuple[int, list]:
    """（最近一帧的记录在哪里，里面的每一条：左、上、宽、高、颜色、文字从哪里开始……）。"""
    names, one = info()["symbols"], info()["sizes"]["g_list"] // 2
    at = names["g_list"] + one * c.r32(names["g_now"])
    return at, list(struct.iter_unpack("<4h4H", c.read(at, 16 * c.r32(at + one - 8))))


def drawn(c: Camera) -> list[tuple[str, int, int, int]]:
    """最近一帧画的每一段文字，按画的次序：(文字, 左, 上, 宽)。"""
    at, commands = _frame(c)
    codes, glyphs = [ch for ch, _, _ in font.glyphs()], struct.unpack("<1024H", c.read(at + 256 * 16, 2048))
    return [("".join(codes[g] for g in glyphs[start:glyphs.index(0xFFFF, start)]), x, y, w)
            for x, y, w, _, _, start, _, _ in commands if start != 0xFFFF]


def boxes(c: Camera) -> list[tuple[int, int, int, int]]:
    """最近一帧画的每一个矩形：(左, 上, 宽, 高)。"""
    return [command[:4] for command in _frame(c)[1] if command[5] == 0xFFFF]


def texts(c: Camera) -> list[str]: return [text for text, *_ in drawn(c)]


def halved(px: bytes, width: int) -> bytes:
    """一幅 RGB565 的画面，每两行平均成一行：红、绿、蓝各算各的，除不尽的舍去。"""
    keep = int.from_bytes(b"\xde\xf7" * width, "little")        # 去掉每个颜色的最低位，除以 2 时才不会串到旁边
    rows = [int.from_bytes(px[i:i + 2 * width], "little") for i in range(0, len(px), 2 * width)]
    return b"".join(((a & b) + ((a ^ b) & keep) // 2).to_bytes(2 * width, "little") for a, b in zip(rows[::2], rows[1::2]))


def row_of(key: str) -> tuple[int, int]:
    for p, page in enumerate(catalog.PAGES):
        for r, row in enumerate(page.rows):
            if getattr(row, "key", getattr(row, "name", None)) == key:
                return p, r
    raise KeyError(key)


def turn(c: Camera, key: str, times=1) -> Camera:
    """打开菜单，走到那一行，按几次右键。"""
    page, row = row_of(key)
    c.open_menu()
    while c.ui()["page"] != page:
        c.key(NEXT)
    while c.ui()["cursor"] != row:
        c.key(DOWN)
    for _ in range(times):
        c.key(RIGHT)
    return c


def choose(c: Camera, key: str) -> Camera:
    """打开菜单，走到那一行，按 SET。"""
    turn(c, key, times=0).key(OK)
    return c


def old_config(**fields) -> bytes:
    """旧项目的 128 字节配置。fields 用十六进制偏移命名，如 x0A=0x11。"""
    b = bytearray(128)
    struct.pack_into("<II", b, 0, 0x46433553, 6)
    for k, v in fields.items():
        b[int(k[1:], 16)] = v
    s = 0x5A5A1234
    for (w,) in struct.iter_unpack("<I", bytes(b[:124])):
        s = ((s << 5 | s >> 27) & 0xFFFFFFFF) ^ w
    struct.pack_into("<I", b, 124, s)
    return bytes(b)


class Base:
    """不带任何改动时的原厂内存，每个测试进程只算一次。"""
    image = None

    @classmethod
    def get(cls):
        if cls.image is None:
            cls.image = bytes(camera({}).img)
        return cls.image


OURS = (layout.LOADER_TABLE - IMG, layout.LOADER_STATE + 0x4000 - IMG)      # 加载器的计数和我们自己的内存


def changed(c: Camera) -> set:
    """原厂镜像里变了的半字地址。"""
    a, b, out, big = Base.get(), bytes(c.img), set(), 1 << 20
    for m in range(0, len(a), big):
        if a[m:m + big] == b[m:m + big]:
            continue
        for i in range(m, min(m + big, len(a)), 4096):
            if a[i:i + 4096] != b[i:i + 4096] and not OURS[0] <= i < OURS[1]:
                out |= {IMG + j for j in range(i, i + 4096, 2) if a[j:j + 2] != b[j:j + 2]}
    return out


POINTERS = {it.at: it.symbol for g in catalog.GROUPS for it in g.items if isinstance(it, Word)}


def effect(c: Camera) -> dict:
    """相机现在的样子：改动的每个半字是什么内容，每个换过的指针指向什么内容，钩子看到的是哪些取值。
    录像列表有两份轮换，放在哪一份都一样，所以比较内容，不比较指针。"""
    out, sizes = {}, info()["sizes"]
    for at in changed(c):
        word = at & ~3
        if word not in POINTERS:
            out[at] = c.r16(at)
            continue
        name, to = POINTERS[word], c.r32(word) & ~ALIAS & 0xFFFFFFFF
        if name.startswith("video_modes"):
            out[word] = c.read(to, sizes["g_modes_" + name[-4:].strip("_")])
            continue
        step = 8 if name.startswith("video_menu") else 2            # 以 0xFFFF 结尾的列表
        n = next(n for n in range(200) if c.r16(to + step * n) == 0xFFFF)
        out[word] = c.read(to, step * n)
    names = info()["symbols"]
    out["applied"] = c.read(names["g_applied"], len(catalog.SETTINGS))
    using, one = c.r32(names["g_using"]), sizes["g_ready"] // 2             # 有两份轮换，比较正在用的那份；开头的版本号不算
    out["lut"] = c.read(names["g_ready"] + one * (using - 1) + 4, one - 4) if using else None
    return out
