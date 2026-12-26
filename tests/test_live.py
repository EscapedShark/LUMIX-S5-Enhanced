"""实况照片：改标识时不动画面；做出来的一对文件由苹果自己的框架判定。"""
import errno
import io
import os
import random
import shutil
import struct
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from PIL import Image

from tools import cli, live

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
            self.assertRaises(live.LiveError, live.tag_photo, data, ID)

    def test_a_damaged_photo(self):
        """断在哪里、坏了哪个字节都一样：要么照常做，要么说照片坏了，不能冒出别的错误。"""
        def refused(data):
            errors = 0
            for work in (lambda: live.tag_photo(data, ID), lambda: live.motion_photo(data, b"video", 1)):
                try:
                    work()
                except live.LiveError:
                    errors += 1
            return errors
        rng = random.Random(1)
        for order in "<>":
            for note in (None, b"abc", b"P" * 100):          # 没有、放不下、放得下
                photo = with_exif(order, note)
                head = photo.index(b"\xff\xda") + 4         # 从这里往后是画面
                for size in range(len(photo)):
                    self.assertEqual(refused(photo[:size]), 2 if size < head else 0, size)
                for _ in range(2000):
                    bad = bytearray(photo)
                    for _ in range(rng.choice((1, 1, 2, 5))):
                        bad[rng.randrange(head)] = rng.randrange(256)
                    refused(bytes(bad))

    def test_an_offset_beyond_the_end_is_refused(self):
        """厂家数据的位置写到了 Exif 外面：照着写会接错地方，做出一张坏照片。"""
        photo = with_exif("<", b"P" * 100)
        row = photo.index(struct.pack("<HHI", live.MAKER_NOTE, 7, 100)) + 8
        for where in (len(photo), 0xFFFFFFFF, struct.unpack_from("<I", photo, row)[0] + 1):
            self.assertRaisesRegex(live.LiveError, "Exif 坏了", live.tag_photo, photo[:row] + struct.pack("<I", where) + photo[row + 4:], ID)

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


class Several(unittest.TestCase):
    """一次给几段视频：做不成的一段跳过，接着做后面的，最后说清楚哪些没做。"""
    def setUp(self):
        dir_ = tempfile.TemporaryDirectory()
        self.addCleanup(dir_.cleanup)
        self.folder, self.out = Path(dir_.name), Path(dir_.name) / "实况"
        self.asked = []

    def ask(self, *names, **broken):
        """./s5 live 1.mp4 2.mp4 …。broken 里的几段做不成。返回（返回值，印出来的，报错）。"""
        for name in names:
            if name != "missing":
                (self.folder / f"{name}.mp4").write_bytes(b"video")

        def make(video, folder, *_):
            self.asked.append(video.stem)
            if video.stem in broken:
                raise broken[video.stem]
            return [f"{video.stem} 做好了"]
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(live, "make", make), mock.patch.object(live, "helper"), redirect_stdout(out), redirect_stderr(err):
            code = cli.cmd_live([*(str(self.folder / f"{name}.mp4") for name in names), "--to", str(self.out)])
        return code, out.getvalue(), err.getvalue()

    def test_the_rest_are_still_made(self):
        code, out, err = self.ask("a", "b", "missing", "c", "d", a=live.LiveError("里已经有 a.JPG"), b=OSError(errno.ENOSPC, os.strerror(errno.ENOSPC)),
                                  c=live.LiveError("c.mp4：没有画面"))
        self.assertEqual((code, self.asked), (1, ["a", "b", "c", "d"]))
        self.assertIn("d 做好了\n\n在 ", out)
        self.assertEqual(err, "\n有 4 段没有做：\n  a.mp4：里已经有 a.JPG\n  b.mp4：No space left on device\n  missing.mp4：没有找到这个文件\n  c.mp4：没有画面\n")

    def test_all_or_none(self):
        code, out, err = self.ask("a", "b")
        self.assertEqual((code, err, out.count("做好了")), (0, "", 2))
        code, out, _ = self.ask("a", "b", a=live.LiveError("坏"), b=live.LiveError("坏"))
        self.assertEqual((code, out), (1, ""), "一段都没有做成，就不说在哪里")

    def test_a_single_one_just_fails(self):
        self.assertEqual(self.ask("a")[0], 0)
        with self.assertRaisesRegex(live.LiveError, "^坏$"):
            self.ask("a", a=live.LiveError("坏"))
        with self.assertRaisesRegex(live.LiveError, "没有找到 .*missing.mp4"):
            self.ask("missing")

    def test_what_stops_them_all_is_said_once(self):
        with mock.patch.object(live.swift, "program", side_effect=live.swift.SwiftError("编译 live 失败")), self.assertRaisesRegex(live.LiveError, "^编译 live 失败$"):
            cli.cmd_live([str(CLIP), str(CLIP), "--to", str(self.out)])
        self.out.rmdir(), self.out.write_bytes(b"")
        with self.assertRaises(FileExistsError):
            self.ask("a", "b")
        self.assertEqual(self.asked, [])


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

    def test_a_broken_clip_among_good_ones(self):
        clips = [self.out.parent / f"{name}.mp4" for name in "abc"]
        for clip in clips:
            shutil.copy(CLIP, clip)
        clips[1].write_bytes(b"not a video" * 100)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(cli.cmd_live([*map(str, clips), "--to", str(self.out)]), 1)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["a.JPG", "a.MOV", "c.JPG", "c.MOV"])
        self.assertRegex(err.getvalue(), r"^\n有 1 段没有做：\n  b.mp4：(?!b.mp4).+")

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
