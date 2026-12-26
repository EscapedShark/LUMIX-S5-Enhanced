"""把相机拍的一段短视频（最好是 6K/4K 照片的“快门前连拍”）做成实况照片。

苹果的实况照片是一张照片加一段 MOV：两个文件里写着同一个标识，MOV 里另有一条元数据轨标出静帧在哪一刻。
安卓的动态照片是一个 JPEG：文件尾部接着 MP4，XMP 里写明长度和静帧的时刻。
视频都不重新压缩；照片只改标识，不动画面。
"""
from __future__ import annotations

import struct
import subprocess
import tempfile
import uuid
from pathlib import Path

from . import swift

ROOT = Path(__file__).resolve().parent.parent
HELPER = ROOT / "tools/live.swift"
PHOTOS, VIDEOS = {".jpg", ".jpeg"}, {".mp4", ".mov"}
MAKER_NOTE, EXIF_POINTER = 0x927C, 0x8769
XMP = b"http://ns.adobe.com/xap/1.0/\0"


class LiveError(RuntimeError):
    pass


# ---- 照片 ------------------------------------------------------------------

def _segments(jpeg: bytes) -> list[tuple[int, int, int]]:
    """压缩数据之前的各段：(标记, 开始, 结束)。"""
    if jpeg[:2] != b"\xff\xd8":
        raise LiveError("不是 JPEG 照片")
    at, out = 2, []
    while len(jpeg) >= at + 4 and jpeg[at] == 0xFF and jpeg[at + 1] != 0xDA:
        size, = struct.unpack_from(">H", jpeg, at + 2)
        out.append((jpeg[at + 1], at, at + 2 + size))
        at += 2 + size
    if not out or len(jpeg) < at + 4 or jpeg[at] != 0xFF:
        raise LiveError("JPEG 照片不完整")
    return out


def apple_note(identifier: str) -> bytes:
    """苹果相机写在 Exif 里的一小段私有数据，第 17 项是配对用的标识。偏移从这一段的开头算起。"""
    text = identifier.encode("ascii") + b"\0"
    return b"Apple iOS\0\0\1MM" + struct.pack(">HHHIII", 1, 0x11, 2, len(text), 32, 0) + text


def tag_photo(jpeg: bytes, identifier: str) -> bytes:
    """在照片的 Exif 里写上标识，代替相机厂家自己的私有数据。其余内容和画面都不变。"""
    note = apple_note(identifier)
    for mark, start, end in _segments(jpeg):
        if mark == 0xE1 and jpeg[start + 4:start + 10] == b"Exif\0\0":
            try:
                tiff = _set_note(bytearray(jpeg[start + 10:end]), note)
            except struct.error:                    # 里面写的位置超出了这一段
                raise LiveError("照片的 Exif 坏了，写不进标识") from None
            break
    else:                                           # 没有 Exif：建一个最小的，放在最前面
        start = end = 2
        tiff = struct.pack(">2sHIHHHIII", b"MM", 42, 8, 1, EXIF_POINTER, 4, 1, 26, 0) + struct.pack(">HHHIII", 1, MAKER_NOTE, 7, len(note), 44, 0) + note
    if len(tiff) + 8 > 0xFFFF:
        raise LiveError("照片的 Exif 已经满了，写不进标识")
    return jpeg[:start] + struct.pack(">HH", 0xFFE1, len(tiff) + 8) + b"Exif\0\0" + tiff + jpeg[end:]


def _set_note(tiff: bytearray, note: bytes) -> bytes:
    order = "<" if tiff[:2] == b"II" else ">"
    def entries(at): return at + 2, struct.unpack_from(order + "H", tiff, at)[0]
    first, count = entries(struct.unpack_from(order + "I", tiff, 4)[0])
    pointer = next((first + 12 * k for k in range(count) if struct.unpack_from(order + "H", tiff, first + 12 * k)[0] == EXIF_POINTER), None)
    if pointer is None:
        raise LiveError("照片的 Exif 里没有拍摄信息，写不进标识")
    exif, = struct.unpack_from(order + "I", tiff, pointer + 8)
    first, count = entries(exif)
    for k in range(count):
        at = first + 12 * k
        tag, _, size, where = struct.unpack_from(order + "HHII", tiff, at)
        if tag != MAKER_NOTE:
            continue
        if size < len(note):                        # 原来的地方不够大：接在后面
            tiff += b"\0" * (len(tiff) % 2)
            where = len(tiff)
            tiff += note
        elif where + size > len(tiff):
            raise LiveError("照片的 Exif 坏了，写不进标识")
        else:
            tiff[where:where + len(note)] = note
        struct.pack_into(order + "HHII", tiff, at, MAKER_NOTE, 7, len(note), where)
        return bytes(tiff)
    old = [bytes(tiff[first + 12 * k:first + 12 * k + 12]) for k in range(count)]
    after = bytes(tiff[first + 12 * count:first + 12 * count + 4])
    tiff += b"\0" * (len(tiff) % 2)
    start = len(tiff)                               # 多出一项，原来的目录放不下：整个抄到后面
    new = struct.pack(order + "HHII", MAKER_NOTE, 7, len(note), start + 2 + 12 * (count + 1) + 4)
    rows = sorted(old + [new], key=lambda e: struct.unpack_from(order + "H", e)[0])
    tiff += struct.pack(order + "H", count + 1) + b"".join(rows) + after + note
    struct.pack_into(order + "I", tiff, pointer + 8, start)
    return bytes(tiff)


def motion_photo(jpeg: bytes, video: bytes, still: float) -> bytes:
    """安卓的动态照片：照片在前，MP4 紧跟在后，直到文件末尾。旧名称（MicroVideo）给还不认识新规范的相册。"""
    at = round(still * 1e6)
    text = f"""<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description rdf:about=""
 xmlns:GCamera="http://ns.google.com/photos/1.0/camera/" xmlns:Container="http://ns.google.com/photos/1.0/container/" xmlns:Item="http://ns.google.com/photos/1.0/container/item/"
 GCamera:MotionPhoto="1" GCamera:MotionPhotoVersion="1" GCamera:MotionPhotoPresentationTimestampUs="{at}"
 GCamera:MicroVideo="1" GCamera:MicroVideoVersion="1" GCamera:MicroVideoOffset="{len(video)}" GCamera:MicroVideoPresentationTimestampUs="{at}">
<Container:Directory><rdf:Seq>
<rdf:li rdf:parseType="Resource"><Container:Item Item:Mime="image/jpeg" Item:Semantic="Primary" Item:Length="0" Item:Padding="0"/></rdf:li>
<rdf:li rdf:parseType="Resource"><Container:Item Item:Mime="video/mp4" Item:Semantic="MotionPhoto" Item:Length="{len(video)}" Item:Padding="0"/></rdf:li>
</rdf:Seq></Container:Directory></rdf:Description></rdf:RDF></x:xmpmeta>"""
    body = XMP + text.encode()
    keep = [(mark, start, end) for mark, start, end in _segments(jpeg) if not (mark == 0xE1 and jpeg[start + 4:].startswith(XMP))]
    head = [(m, s, e) for m, s, e in keep if m == 0xE0 or jpeg[s + 4:s + 10] == b"Exif\0\0"]
    rest = [k for k in keep if k not in head]
    cut = _segments(jpeg)[-1][2]
    part = lambda ks: b"".join(jpeg[s:e] for _, s, e in ks)
    return jpeg[:2] + part(head) + struct.pack(">HH", 0xFFE1, len(body) + 2) + body + part(rest) + jpeg[cut:] + video


# ---- 视频和静帧 --------------------------------------------------------------

def helper() -> Path:
    """用到苹果框架的部分，是一个单独的小程序。"""
    try:
        return swift.program("live", [HELPER], "-suppress-warnings")
    except swift.SwiftError as e:
        raise LiveError(str(e)) from None


def _run(*args) -> str:
    r = subprocess.run([str(helper()), *map(str, args)], capture_output=True, text=True)
    if r.returncode:
        raise LiveError(r.stderr.strip() or "原因不明")
    return r.stdout.strip()


def accepted(photo: Path, video: Path) -> bool:
    """苹果自己的框架认不认这一对。"""
    return _run("judge", photo, video) == "yes"


def make(video: Path, folder: Path, photo: Path | None = None, at: float | None = None, android: bool = False) -> list[str]:
    """做一张实况照片，返回要告诉用户的话。没有照片时，静帧取自视频；at 是静帧在视频里的第几秒。

    全部在一个临时文件夹里做好、确认过，才挪到 folder；已有的文件一个都不覆盖。"""
    folder.mkdir(parents=True, exist_ok=True)
    name, identifier = (photo or video).stem, str(uuid.uuid4()).upper()
    names = [f"{name}.JPG", f"{name}.MOV"] + ([f"{name}_MP.jpg"] if android else [])
    taken = [n for n in names if (folder / n).exists()]
    if taken:
        raise LiveError(f"{folder} 里已经有 {'、'.join(taken)}，没有覆盖。先把它们挪走，或者用 --to 放到别的文件夹")
    with tempfile.TemporaryDirectory(prefix=".s5-live-", dir=folder) as t:
        still, movie, both = (Path(t) / n for n in (names + [""])[:3])
        clip = Path(t) / "clip.mp4"
        try:
            told = _run("make", video.resolve(), -1 if at is None else at, identifier, movie, "-" if photo else still, clip if android else "-")
        except LiveError as e:
            raise LiveError(f"{video.name}：{e}") from None
        when, length, inside = map(float, told.split())
        picture = (photo or still).read_bytes()
        still.write_bytes(tag_photo(picture, identifier))
        if not accepted(still, movie):
            raise LiveError(f"{name} 做好了，但苹果的框架不认")
        if android:
            both.write_bytes(motion_photo(picture, clip.read_bytes(), inside))
        for n in names:
            (Path(t) / n).rename(folder / n)
    out = [f"{name}.JPG + {name}.MOV：{length:.1f} 秒，静帧" + (f"用 {photo.name}" if photo else f"取自第 {when:.2f} 秒") + "；已确认苹果认得"]
    return out + ([f"{name}_MP.jpg：安卓动态照片，一个文件"] if android else [])
