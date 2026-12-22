"""实况照片：改标识时不动画面；做出来的一对文件由苹果自己的框架判定。"""
import io
import shutil
import struct
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from tools import live

CLIP = Path(__file__).parent / "golden/clip.mp4"
ID = "11111111-2222-3333-4444-555555555555"


def picture(level=90) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 48), (level,) * 3).save(out, "JPEG", quality=95)
    return out.getvalue()


def with_exif(order, note=None, extra=b"") -> bytes:
    """像相机写的那样：IFD0 里有机型和 Exif 指针，Exif 里有拍摄时间，可能还有厂家的私有数据。"""
    model, when = b"DC-S5\0", b"2026:12:21 12:00:00\0"
    exif_rows = [(0x9003, 2, len(when), when)] + ([(live.MAKER_NOTE, 7, len(note), note)] if note is not None else [])
    exif_at = 8 + 2 + 12 * 2 + 4
    data_at = exif_at + 2 + 12 * len(exif_rows) + 4
    data = bytearray()

    def row(tag, kind, count, value):
        if len(value) <= 4:
            return struct.pack(order + "HHI", tag, kind, count) + value.ljust(4, b"\0")
        at = data_at + len(data)
        data.extend(value + b"\0" * (len(value) % 2))
        return struct.pack(order + "HHII", tag, kind, count, at)
    ifd0 = struct.pack(order + "H", 2) + row(0x0110, 2, len(model), model) + struct.pack(order + "HHII", live.EXIF_POINTER, 4, 1, exif_at) + bytes(4)
    exif = struct.pack(order + "H", len(exif_rows)) + b"".join(row(*r) for r in exif_rows) + bytes(4)
    tiff = (b"II*\0" if order == "<" else b"MM\0*") + struct.pack(order + "I", 8) + ifd0 + exif + bytes(data)
    plain = picture()
    return plain[:2] + struct.pack(">HH", 0xFFE1, len(tiff) + 8) + b"Exif\0\0" + tiff + extra + plain[2:]


def pixels(jpeg): return jpeg[jpeg.index(b"\xff\xda"):]


class Tag(unittest.TestCase):
    def check(self, before):
        after = live.tag_photo(before, ID)
        self.assertEqual(pixels(after), pixels(before), "画面一个字节都不能变")
        exif = Image.open(io.BytesIO(after)).getexif().get_ifd(live.EXIF_POINTER)
        note = exif[live.MAKER_NOTE]
        self.assertTrue(note.startswith(live.apple_note(ID)))
        return after, exif

    def test_the_maker_note_of_the_camera_is_replaced_in_place(self):
        for order in "<>":
            before = with_exif(order, note=b"Panasonic\0\0\0" + bytes(range(200)) * 20)
            after, exif = self.check(before)
            self.assertEqual(len(after), len(before))
            self.assertEqual(exif[0x9003], "2026:12:21 12:00:00")
            self.assertEqual(Image.open(io.BytesIO(after)).getexif()[0x0110], "DC-S5")

    def test_a_small_or_missing_maker_note(self):
        for order in "<>":
            for note in (None, b"abc", b"x" * 40):
                _, exif = self.check(with_exif(order, note))
                self.assertEqual(exif[0x9003], "2026:12:21 12:00:00")

    def test_a_photo_without_exif(self):
        self.check(picture())

    def test_what_is_not_a_photo_is_refused(self):
        for data in (b"", b"RIFF1234", picture()[:2], picture()[:30]):
            self.assertRaises((live.LiveError, struct.error, IndexError), live.tag_photo, data, ID)

    def test_android_motion_photo(self):
        """照片还能照常打开；最后若干字节正是视频，长度写在 XMP 里；原有的 XMP 不能留下两份。"""
        old = live.XMP + b"<x:xmpmeta>old</x:xmpmeta>"
        before = with_exif("<", b"P" * 900, extra=struct.pack(">HH", 0xFFE1, len(old) + 2) + old)
        video = CLIP.read_bytes()
        both = live.motion_photo(before, video, 1.5)
        self.assertEqual(both[-len(video):], video)
        self.assertEqual(both.count(live.XMP), 1)
        self.assertNotIn(b"old", both[:len(both) - len(video)])
        for part in (f'Item:Length="{len(video)}"', 'GCamera:MotionPhoto="1"', 'GCamera:MotionPhotoPresentationTimestampUs="1500000"', 'Item:Semantic="MotionPhoto"', 'Item:Mime="video/mp4"'):
            self.assertIn(part.encode(), both)
        self.assertEqual(pixels(both)[:-len(video)], pixels(before))
        self.assertEqual(Image.open(io.BytesIO(both)).size, (64, 48))
        self.assertLess(both.index(b"Exif\0\0"), both.index(live.XMP))


def delayed(mp4: bytes, seconds: float) -> bytes:
    """给视频轨加一段空白，让画面晚一点开始。moov 在文件末尾，加长它不影响别处。"""
    data = bytearray(mp4)

    def boxes(lo, hi):
        while lo < hi:
            size, kind = struct.unpack_from(">I4s", data, lo)
            if size == 1:                           # 后面跟着 64 位的长度
                size, = struct.unpack_from(">Q", data, lo + 8)
            yield kind, lo, lo + size
            lo += size

    def inside(at, kind): return next((s, e) for k, s, e in boxes(at + 8, at + struct.unpack_from(">I", data, at)[0]) if k == kind)
    moov = next(s for k, s, _ in boxes(0, len(data)) if k == b"moov")
    trak = next(s for k, s, _ in boxes(moov + 8, moov + struct.unpack_from(">I", data, moov)[0]) if k == b"trak" and b"vide" in data[s:s + 700])
    edts = inside(trak, b"edts")[0]
    elst, end = inside(edts, b"elst")
    count, = struct.unpack_from(">I", data, elst + 12)
    scale, = struct.unpack_from(">I", data, inside(moov, b"mvhd")[0] + 20)
    data[elst + 16:elst + 16] = struct.pack(">Iihh", round(seconds * scale), -1, 1, 0)
    struct.pack_into(">I", data, elst + 12, count + 1)
    for at in (elst, edts, trak, moov):
        struct.pack_into(">I", data, at, struct.unpack_from(">I", data, at)[0] + 12)
    return bytes(data)


@unittest.skipUnless(shutil.which("xcrun"), "需要 Xcode 命令行工具")
class Make(unittest.TestCase):
    def setUp(self):
        dir_ = tempfile.TemporaryDirectory()
        self.addCleanup(dir_.cleanup)
        self.out = Path(dir_.name) / "实况"

    def frame(self, path) -> int:
        """静帧是视频的第几帧。第 n 帧的灰度是 40+n；视频的亮度曲线（苹果按 1.961 次方）换算成了照片的 sRGB，
        这样按住播放时静帧和视频一样亮。"""
        level = sum(Image.open(path).convert("L").getdata()) / (160 * 128)
        return min(range(150), key=lambda n: abs(269 * ((40 + n) / 255) ** (1.961 / 2.4) - 14 - level))

    def test_the_middle_of_the_clip_is_the_still(self):
        lines = live.make(CLIP, self.out)
        self.assertIn("3.0 秒，静帧取自第 2.50 秒；已确认苹果认得", lines[0])
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["clip.JPG", "clip.MOV"])
        self.assertAlmostEqual(self.frame(self.out / "clip.JPG"), 75, delta=2)

    def test_another_moment(self):
        live.make(CLIP, self.out, at=0.5)
        self.assertAlmostEqual(self.frame(self.out / "clip.JPG"), 15, delta=2)
        with self.assertRaisesRegex(live.LiveError, "只有 5.0"):
            live.make(CLIP, self.out / "2", at=9)
        self.assertEqual(list((self.out / "2").iterdir()), [], "没做成就不留下半成品")

    def test_with_a_real_photo(self):
        photo = self.out.parent / "P1000001.JPG"
        photo.write_bytes(with_exif("<", b"Panasonic\0\0\0" + b"n" * 5000))
        lines = live.make(CLIP, self.out, photo=photo, android=True)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["P1000001.JPG", "P1000001.MOV", "P1000001_MP.jpg"])
        self.assertEqual(pixels((self.out / "P1000001.JPG").read_bytes()), pixels(photo.read_bytes()))
        both = (self.out / "P1000001_MP.jpg").read_bytes()
        size = int(both.split(b'MicroVideoOffset="')[1].split(b'"')[0])
        self.assertEqual(both[-size + 4:-size + 8], b"ftyp")
        self.assertEqual(len(lines), 2)
        before = {p.name: p.read_bytes() for p in self.out.iterdir()}
        with self.assertRaisesRegex(live.LiveError, "已经有 P1000001.JPG、P1000001.MOV"):
            live.make(CLIP, self.out, photo=photo)
        (self.out / "P1000001.JPG").unlink(), (self.out / "P1000001.MOV").unlink()
        with self.assertRaisesRegex(live.LiveError, "已经有 P1000001_MP.jpg"):
            live.make(CLIP, self.out, photo=photo, android=True)
        self.assertEqual((self.out / "P1000001_MP.jpg").read_bytes(), before["P1000001_MP.jpg"])

    def test_files_that_were_there_before_are_left_alone(self):
        """输出文件夹里原有的东西，包括输入视频本身，一个都不能动。"""
        self.out.mkdir()
        for name in ("clip.mp4", "clip.part.mp4", "A.part.mp4"):
            shutil.copy(CLIP, self.out / name)
        photo = self.out / "A.jpeg"
        photo.write_bytes(picture())
        live.make(self.out / "A.part.mp4", self.out, photo=photo)
        with self.assertRaises(live.LiveError):
            live.make(self.out / "clip.mp4", self.out, at=50)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["A.JPG", "A.MOV", "A.jpeg", "A.part.mp4", "clip.mp4", "clip.part.mp4"])
        for name in ("clip.mp4", "clip.part.mp4", "A.part.mp4"):
            self.assertEqual((self.out / name).read_bytes(), CLIP.read_bytes())

    def test_a_picture_that_starts_later_than_the_sound(self):
        """--at 从画面开始算起。"""
        late = self.out.parent / "late.mp4"
        late.write_bytes(delayed(CLIP.read_bytes(), 0.5))
        for at, frame in ((0, 0), (1, 30)):
            live.make(late, self.out / str(at), at=at)
            self.assertAlmostEqual(self.frame(self.out / f"{at}/late.JPG"), frame, delta=2)

    def test_apple_rejects_a_pair_that_does_not_match(self):
        live.make(CLIP, self.out)
        other = self.out / "other.JPG"
        other.write_bytes(live.tag_photo((self.out / "clip.JPG").read_bytes(), ID))
        self.assertFalse(live.accepted(other, self.out / "clip.MOV"))
        self.assertTrue(live.accepted(self.out / "clip.JPG", self.out / "clip.MOV"))


if __name__ == "__main__":
    unittest.main()
