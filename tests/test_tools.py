"""电脑端工具：只读 USB 协议、诊断解读、写卡前的检查。"""
import plistlib
import re
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import catalog
from tools import camera as usb
from tools import base, card, cli, docs, layout, lut, thumb
from tests.camera import BACK, DOWN, RIGHT, SCRATCH, Camera
from tests.helpers import camera


class Usb(unittest.TestCase):
    def test_request_is_a_read_and_nothing_else(self):
        f = usb.request(0x071F8000)
        self.assertEqual((len(f), f[3]), (1030, 0x5C))
        self.assertEqual(struct.unpack_from("<II", f, 4), (0x071F8000, 0x071F8400))
        self.assertEqual((f[1028], f[1029]), (sum(f[1:1028]) & 255, 0))
        for bad in (0x071F8001, -1024, 0xFFFFFC00 + 1024):
            self.assertRaises(ValueError, usb.request, bad)

    def test_answers_are_checked(self):
        good = bytearray(b"\x01\x00\xff\x05" + bytes(range(256)) * 4 + b"\0\0")
        good[1028] = sum(good[1:1028]) & 255
        self.assertEqual(usb.answer(0, bytes(good)), bytes(range(256)) * 4)
        for at in (0, 3, 500, 1028, 1029):
            bad = bytearray(good)
            bad[at] ^= 1
            self.assertRaises(usb.CameraError, usb.answer, 0, bytes(bad))
        self.assertRaises(usb.CameraError, usb.answer, 0, bytes(good[:-1]))

    def test_the_tool_cannot_write(self):
        text = (usb.ROOT / "tools/camera.py").read_text(encoding="utf-8")
        self.assertNotIn("0x9C", text)


class Report(unittest.TestCase):
    def test_reading_a_running_camera(self):
        c = camera({"video.cinema": 1}).open_menu()
        c.key(DOWN), c.key(RIGHT), c.key(BACK)
        text = usb.report(c.read)
        for part in ("已载入（A 槽），错误：无", "与本地构建一致", "有改动还没写卡", "解除录制限时：开", "V-Log 零锐化零降噪：开", "打开菜单次数：1", "自行呈现的帧数：2"):
            self.assertIn(part, text)

    def test_the_view_in_use(self):
        """正在用哪一行、传感器怎样读：全画幅 60p 和 21:9 有没有真的换上，看这一行就知道。"""
        c = camera({"video.unlock": 1})
        self.assertIn("取景：还没有", usb.report(c.read))
        view = 0x0B700000
        c.w32(usb.VIEW_NOW, view)
        for at, v in ((0xB3, 0), (0x187, 7), (0x18A, 5)):
            c.w8(usb.IMAGING + at, v)
        c.write(usb.CROP, struct.pack("<II", 5888, 3328))
        c.write(usb.SOURCE, struct.pack("<II", 2944, 1664))
        for mode, part in ((0x10000000 | 44, "，表里第 44 行（编号 0x0f），传感器驱动模式 18，每秒 59.94 帧"),
                           (0x10010000 | 25, "，表里第 25 行（编号 0x0f），传感器驱动模式 18，每秒 50 帧"),
                           (0x10000000 | 23, "，表里第 23 行（编号 0x8f），传感器驱动模式 13，每秒 59.94 帧"),
                           (0x10000000 | 99, ""), (0x18000000 | 2, ""), (0x30000000, "")):
            c.w32(view, mode)
            self.assertIn(f"\n取景：录像设为 4K 59.94p、全画幅；模式号 {mode:#x}{part}；裁切 5888×3328，送去处理 2944×1664\n", usb.report(c.read))
        for mode, rate, width, height, part in ((0x10000000 | 45, 4, 5840, 2432, "5.9K 47.95p、全画幅；模式号 0x1000002d，表里第 45 行（编号 0x28），传感器驱动模式 11，每秒 47.95 帧"),
                                                (0x10010000 | 26, 6, 5120, 2272, "5.9K 50p、全画幅；模式号 0x1001001a，表里第 26 行（编号 0x28），传感器驱动模式 11，每秒 50 帧")):
            for at, v in ((view, mode), (usb.CROP, width), (usb.CROP + 4, height), (usb.SOURCE, width), (usb.SOURCE + 4, height)):
                c.w32(at, v)
            for at, v in ((0x187, rate), (0x18A, 10)):
                c.w8(usb.IMAGING + at, v)
            self.assertIn(f"\n取景：录像设为 {part}；裁切 {width}×{height}，送去处理 {width}×{height}\n", usb.report(c.read))

    def test_reading_a_camera_that_does_not_run_us(self):
        self.assertIn("没有载入", usb.report(Camera(with_program=False).load().read))
        c = Camera({layout.PROGRAM_FILE: b"\0" * 100}).load()
        self.assertIn("没有载入", usb.report(c.read))


class Jpeg(unittest.TestCase):
    """底座里留有一处 JPEG 回调。相机拍照不经过它，我们也不用它。"""
    def bridge(self, c):
        """底座改过的调用点（0x877537A2）现在通向哪里；那段桥接代码要真正执行。"""
        c.real.append((base.PB3_STUB_AT & 0x7FFFFFFF, (base.PB3_STUB_AT & 0x7FFFFFFF) + 0x100))
        target, _ = thumb.decode_branch(base.PB3_CALL, c.r32(base.PB3_CALL & 0x7FFFFFFF))
        self.assertEqual(target, base.PB3_STUB_AT)
        return target

    def test_the_flashed_bridge_hands_the_result_back(self):
        for c in (camera({}), Camera(with_program=False).load()):
            bridge = self.bridge(c)
            for result in (0, 5, -7):
                c.answers[0x07864ACC] = result
                self.assertEqual(c.call(bridge, 1, SCRATCH + 0xC000), result & 0xFFFFFFFF)


class MissingCard(unittest.TestCase):
    """卡没插好、已经推出，或者名字写错：说清楚该怎么办，不甩出 diskutil 的原话。"""
    def complaint(self, *mounted):
        """mounted：现在挂着的卷，(名字, 磁盘信息, 里面的文件夹)。"""
        with tempfile.TemporaryDirectory() as t:
            volumes = Path(t)
            infos = {}
            for name, info, folder in mounted:
                (volumes / name / folder).mkdir(parents=True)
                infos[str(volumes / name)] = {"MountPoint": str(volumes / name), "Internal": False, "FilesystemType": "exfat", **info}
            with mock.patch.object(card, "VOLUMES", volumes), mock.patch.object(card, "_disk", lambda *a: plistlib.dumps(infos[str(a[-1])])):
                with self.assertRaises(card.CardError) as e:
                    card.write(volumes / "LUMIX")
            return str(e.exception).replace(t, "")

    def test_nothing_is_mounted(self):
        text = self.complaint(("Recovery", {"Internal": True, "FilesystemType": "apfs"}, "x"), ("Backup", {}, "Documents"))
        self.assertIn("没有找到 /LUMIX，什么也没有写", text)
        self.assertIn("重新插一次", text)
        self.assertNotIn("Backup", text, "不是相机的盘不能拿来推荐")

    def test_the_card_has_another_name(self):
        self.assertIn("现在挂着的卡是 /EOS", self.complaint(("EOS", {}, "DCIM")))


class BusyCard(unittest.TestCase):
    """有程序开着卡上的文件：卡推不出来，就没法核对。一开始就说清楚是谁，不要写到一半才停。"""
    OPEN = "QuickTime Player 开着卡上的 P1023974.MOV"

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.card, self.calls, self.stuck, self.busy = Path(self.dir.name) / "LUMIX", [], (), [""]
        (self.card / "DCIM").mkdir(parents=True)
        (self.card / layout.PROGRAM_FILE).write_bytes(b"old")
        self.info = {"FilesystemType": "msdos", "TotalSize": 1, "DeviceNode": "disk9s1"}

        def disk(*args):
            self.calls.append(args[0])
            if self.calls.count("unmount") in self.stuck and args[0] == "unmount":
                raise card.CardError("diskutil unmount 失败：dissented")
            return b""
        for name, new in (("_check", lambda volume: self.info), ("_disk", disk), ("ROOT", Path(self.dir.name)), ("BACKUP_ROOT", Path(self.dir.name) / "backup"),
                          ("_users", lambda volume: self.busy.pop(0) if len(self.busy) > 1 else self.busy[0])):
            patched = mock.patch.object(card, name, new)
            patched.start()
            self.addCleanup(patched.stop)

    def refused(self, what=lambda c: card._replace(c, layout.PROGRAM_FILE, b"new", card.KEPT)):
        with self.assertRaises(card.CardError) as e:
            what(self.card)
        return str(e.exception)

    def test_nothing_is_touched_when_a_file_is_open(self):
        self.busy = [self.OPEN]
        for what in (lambda c: card._replace(c, layout.PROGRAM_FILE, b"new", card.KEPT), card.wipe):
            text = self.refused(what)
            self.assertTrue(text.startswith(self.OPEN) and "什么也没有写" in text and "再运行一次" in text, text)
            self.assertEqual((self.calls, (self.card / layout.PROGRAM_FILE).read_bytes()), ([], b"old"))
            self.assertFalse((Path(self.dir.name) / "backup").exists())

    def test_opened_while_we_were_writing(self):
        self.busy, self.stuck = ["", self.OPEN], (1,)
        text = self.refused()
        self.assertTrue("已经写进卡里" in text and "还没有核对" in text and "先别拔卡" in text and self.OPEN in text, text)
        self.assertNotIn("diskutil", text)

    def test_checked_but_cannot_be_ejected(self):
        self.busy, self.stuck = ["", self.OPEN], (2,)
        text = self.refused()
        self.assertTrue("核对过了" in text and self.OPEN in text and "在访达里推出" in text, text)

    def test_an_unknown_reason_is_passed_on(self):
        self.stuck = (1,)
        self.assertIn("dissented", self.refused())

    def test_a_bad_copy_is_what_gets_reported(self):
        self.stuck = (2,)
        with mock.patch.object(Path, "read_bytes", lambda path: b"rotten"), mock.patch.object(card, "_back_up", lambda *a: []):
            self.assertIn("核对失败", self.refused())
        self.assertEqual(self.calls, ["unmount", "mount", "unmount"])

    def test_a_locked_card(self):
        self.info["WritableVolume"] = False
        self.assertRegex(self.refused(), "只读的，什么也没有写.*锁定开关")


class WhoHasItOpen(unittest.TestCase):
    def said(self, text):
        with mock.patch.object(card.subprocess, "run", lambda *a, **k: mock.Mock(stdout=text)):
            return card._users(Path("/Volumes/LUMIX"))

    def test_the_program_and_the_file(self):
        """lsof 在真的卡上的输出：QuickTime 正放着一段视频。"""
        clip = "p45394\ncQuickTime Player\nf4\nn/Volumes/LUMIX/DCIM/102_PANA/P1023974.MOV\n"
        self.assertEqual(self.said(clip), "QuickTime Player 开着卡上的 P1023974.MOV")
        self.assertEqual(self.said(clip + "f5\nn/Volumes/LUMIX/DCIM/102_PANA/P1023974.MOV\np9\nczsh\nfcwd\nn/Volumes/LUMIX/DCIM\n"),
                         "QuickTime Player 开着卡上的 P1023974.MOV，zsh 开着卡上的 DCIM")
        self.assertEqual(self.said("p1\ncPreview\n" + "".join(f"f{i}\nn/Volumes/LUMIX/{i}.JPG\n" for i in range(5))), "Preview 开着卡上的 0.JPG、1.JPG、2.JPG 等 5 个文件")
        self.assertEqual(self.said(""), "")


class Card(unittest.TestCase):
    """清空卡的那一步。确认是不是相机的卡、写入和核对要用真的卷，在磁盘映像上演练过。"""
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.card = Path(self.dir.name)
        self.addCleanup(self.dir.cleanup)
        for name in ("DCIM/100_PANA/x.tmp", "PRIVATE/PANA_GRP/A.CPC", "S5_MODS/S5_AF.S5P", "S5_MOD.BIN", "S5_CC.CFG", ".fseventsd/log"):
            (self.card / name).parent.mkdir(parents=True, exist_ok=True)
            (self.card / name).write_bytes(b"12345")
        patched = mock.patch.object(card, "_check", lambda volume: {})
        patched.start()
        self.addCleanup(patched.stop)

    def test_wipe_leaves_nothing_of_ours_or_the_camera(self):
        self.assertEqual(card.wipe(self.card), ["已清空：删除 5 个文件，共 25 字节"])
        self.assertEqual([p.name for p in self.card.iterdir()], [".fseventsd"])

    def test_wipe_refuses_as_soon_as_there_is_a_picture_or_a_clip(self):
        for name in ("DCIM/100_PANA/P1000001.JPG", "DCIM/100_PANA/p1000002.rw2", "PRIVATE/AVCHD/BDMV/STREAM/00001.MTS", "clip.MOV",
                     "DCIM/100CANON/IMG_0001.CR3", "DCIM/100NIKON/DSC_0001.NEF", "DCIM/100MSDCF/DSC00001.ARW", "DCIM/100_FUJI/DSCF0001.RAF"):
            with self.subTest(name):
                self.setUp()
                (self.card / name).parent.mkdir(parents=True, exist_ok=True)
                (self.card / name).write_bytes(b"photo")
                self.assertRaises(card.CardError, card.wipe, self.card)
                self.assertTrue((self.card / "S5_CC.CFG").exists() and (self.card / name).exists(), "一个文件都不能少")


class CustomLuts(unittest.TestCase):
    """把 .cube 换算成卡上的文件。写卡那一步和程序共用，在磁盘映像上演练过。"""
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.folder = Path(self.dir.name)
        text = (lut.BUILTIN / "fuji-eterna.cube").read_text(encoding="utf-8")
        for name in ("Soft.cube", "VLog 9.CUBE", "._Soft.cube", "说明.txt"):
            (self.folder / name).write_text(text if name != "说明.txt" else "x", encoding="utf-8")

    def flags(self, data): return [data[16 + k * (lut.CARD_NAME + lut.RECORD.size) + lut.CARD_NAME] for k in range(struct.unpack_from("<I", data, 4)[0])]

    def test_a_folder_and_what_each_file_is_for(self):
        data, lines = card.convert_luts([self.folder])
        self.assertEqual(self.flags(data), [0, 1])
        self.assertIn("卡上 1  Soft  ←  Soft.cube", lines[0])
        self.assertIn("只在 V-Log 格调下生效", lines[1])
        self.assertEqual(self.flags(card.convert_luts([self.folder], False)[0]), [0, 0])
        c = camera({"color.on": 1, "color.lut": len(catalog.LUTS) + 2}, files={layout.LUT_FILE: data})
        self.assertEqual((c.diag("lut_card"), c.diag("groups_refused")), (2, (0, 0)))

    def test_what_goes_wrong_is_said_plainly(self):
        (self.folder / "bad.cube").write_text("LUT_3D_SIZE 2\n0 0 0\n", encoding="utf-8")
        for paths, why in (([self.folder / "bad.cube"], "bad.cube：不是完整的三维 .cube"), ([self.folder / "none.cube"], "读不了"),
                           ([self.folder / "Soft.cube"] * 9, "最多放 8 个 LUT"), ([Path(tempfile.mkdtemp(dir=self.folder))], "没有 .cube 文件")):
            with self.assertRaisesRegex(card.CardError, why):
                card.convert_luts(paths)


class Docs(unittest.TestCase):
    def test_feature_list_is_up_to_date(self):
        self.assertEqual((usb.ROOT / "docs/features.md").read_text(encoding="utf-8"), docs.features(), "请运行 ./s5 docs")

    def test_both_readmes_say_the_same(self):
        """README 有中文和英文两份：功能表里每一项都在，叫法和相机菜单里的一样；命令、链接和章节两边对得上。"""
        texts = [(usb.ROOT / name).read_text(encoding="utf-8") for name in ("README.md", "README.en.md")]
        for text, lang in zip(texts, ("zh", "en")):
            for s in catalog.SETTINGS:
                if not s.key.startswith("ui.") and s.key not in ("color.on", "color.strength"):     # 语言和颜色不算功能，LUT 的三行算一项
                    self.assertIn(f"| {getattr(s.label, lang, s.label)} |", text)
        for what, pattern in (("命令", r"\./s5 (\w+)"), ("链接", r"\]\((?!README)([^)#]+)\)"), ("章节", r"(?m)^(#+) ")):
            zh, en = (sorted(re.findall(pattern, text)) for text in texts)
            self.assertEqual(zh, en, what)
            if what == "命令":
                self.assertEqual(set(zh), set(cli.COMMANDS))


if __name__ == "__main__":
    unittest.main()
