"""电脑端工具：只读 USB 协议、诊断解读、写卡、命令行。"""
import errno
import fcntl
import functools
import io
import itertools
import os
import plistlib
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout, suppress
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import catalog
from tools import camera as usb
from tools import base, build, card, cli, docs, install, layout, live, lut, mac, rescue, stock, swift, thumb, toolchain
from tests.camera import BACK, DOWN, RIGHT, SCRATCH, Camera, PowerCut, program
from tests.helpers import Cards, camera, choose, settings_file, turn
from tests.video import FHD, P30, UHD, Sensor

BACKUP_ROOT, RUN = card.BACKUP_ROOT, subprocess.run        # 下面会换成假的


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
        for part in ("已载入（卡槽 1），错误：无", "和电脑上的源码是同一版", "有改动还没写卡", "解除录制限时：开", "V-Log 零锐化零降噪：开", "打开菜单次数：1", "自行呈现的帧数：2"):
            self.assertIn(part, text)

    def test_why_the_settings_are_not_on_the_card(self):
        def state(c): return re.search(r"\n设置（(.*)）\n", usb.report(c.read))[1]

        def change(c):
            """改一项，回到取景：这时写卡。"""
            turn(c, "video.hdmi").key(BACK)
            c.live_view()
        for locked, says in (("A", "程序所在的卡写不进，另一张卡上留了一份"), ("AB", "程序所在的卡写不进，另一张卡也没有写成")):
            c = camera()
            Cards(c, locked)
            change(c)
            self.assertEqual(state(c), f"有改动还没写卡，{says}")
        c = camera()
        card = c.card.pop("A")
        change(c)
        c.card["A"] = {**card, layout.SETTINGS_FILE: settings_file({"video.cinema": 1})}
        c.tick(10_100), c.raw(up=1)
        self.assertEqual(state(c), "有改动还没写卡，程序所在的卡上的 S5X.TXT 在电脑上改过，等用户选留哪一份，另一张卡上留了一份")
        c = camera({})
        c.card["B"] = {layout.PROGRAM_FILE: program()}
        Cards(c, "B")
        choose(c, "save")
        self.assertEqual(state(c), "另一张卡上也有程序，设置却没有写进")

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
                           (0x10000000 | 41, "，表里第 41 行（编号 0x0e），传感器驱动模式 16，每秒 120 帧"),
                           (0x10010000 | 22, "，表里第 22 行（编号 0x0e），传感器驱动模式 16，每秒 100 帧"),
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
        c.w8(usb.IMAGING + 0x187, 0)
        for aspect, name in ((0x200, "6K 3:2"), (0x300, "5.9K")):               # 尺寸是同一个编号
            c.w16(usb.IMAGING + 0x188, aspect)
            self.assertIn(f"\n取景：录像设为 {name} 23.98p、全画幅；", usb.report(c.read))

    def test_the_name_of_each_area(self):
        """区域叫什么，照原厂代码真正裁多大来定：逐像素裁的就是要录的大小，APS-C 不管录多大都裁那么宽。值是 3 时原厂当 2 用。"""
        named = lambda size: [(usb.AREAS[area], Sensor({}, size, P30, area).crop) for area in range(4)]
        whole, small = ("全画幅", (6000, 3368)), ("APS-C", (3984, 2240))
        self.assertEqual(named(FHD), [whole, ("逐像素", (1920, 1080)), small, small])
        self.assertEqual(named(UHD), [whole, ("逐像素", (3840, 2160)), small, small])

    def test_reading_a_camera_that_does_not_run_us(self):
        self.assertRegex(usb.report(Camera(with_program=False).load().read), "程序没有载入，错误：没有找到或打不开程序文件$")
        self.assertRegex(usb.report(lambda at, size: stock.image()[at - stock.BASE:][:size]), "^没有底座：相机还是原厂固件.*没有成功")
        for slot in "AB":                               # 两张卡都试过，加载器不记是哪一张上的不对，就不能说是卡槽 1
            c = Camera(with_program=False)
            c.card[slot] = {layout.PROGRAM_FILE: b"\0" * 100}
            self.assertRegex(usb.report(c.load().read), "程序没有载入，错误：文件头不正确$")

    def test_it_never_got_as_far_as_an_error(self):
        """载入到一半用开关关了机，加载器来不及记下错误，取电池以前也不会再来：进不了菜单，最常见的就是这一种，要说得出来。"""
        self.assertRegex(usb.report(Camera().read), "^程序没有载入：取过电池，或者关机放了半天以上，之后还没有插着卡按过键")
        for nth, missed in itertools.product(range(3), (False, True)):
            c, reads = Camera(with_program=False), []
            if missed:                                  # 更早那一次，卡上还没有程序：记下的是那时的错误
                c.load()
            c.card["A"][layout.PROGRAM_FILE] = program()

            def read(a):
                reads.append(a)
                return c.power_cut() if len(reads) > nth else Camera.on_fs_read(c, a)
            c.on_fs_read = read
            self.assertRaises(PowerCut, c.load)
            del c.on_fs_read
            c.restart()
            c.raw(down=0x40), c.raw(up=0x40)
            self.assertFalse(c.loaded())
            self.assertRegex(usb.report(c.read), "^程序没有载入：载入到一半停下了.*取出电池")

    def test_only_the_boot_segment_is_loaded(self):
        """加载器只管启动段；主程序坏了，它也记着“已载入”。"""
        whole = program()
        for data, why in ((whole[:9000] + bytes([whole[9000] ^ 1]) + whole[9001:], "主程序校验不符"), (whole[:20000], "主程序没有读完")):
            self.assertRegex(usb.report(Camera({layout.PROGRAM_FILE: data}).load().read), f"程序没有载入（卡槽 1），错误：{why}$")

    def test_the_program_was_just_replaced(self):
        """升级以后来看，版本对不上，多半是还没有取电池，或者载入程序的那个卡槽里还是旧的：先说这两样，不能只叫人去换源码。"""
        for slot, size in itertools.product("AB", (None, 3608)):            # 诊断区一样大；1.0.0 的小一些，解不开
            c = Camera(with_program=False)
            c.card[slot] = {layout.PROGRAM_FILE: program()}
            self.assertNotIn("刚换过程序的话", usb.report(c.load().read))
            if size:
                c.w32(layout.DIAG_AT + 4, size)
            with mock.patch.object(build, "build_id", lambda: "9.9"):
                self.assertRegex(usb.report(c.read), rf"不是同一版，.*\n刚换过程序的话，先看两样：取过电池没有（先拔下 USB 线，取出约 10 秒再装上），卡槽 {'AB'.index(slot) + 1} 那张卡换了没有\n")

    def test_which_groups_are_on(self):
        """哪一位是哪一组，每一版不一样：不是同一版，就只说几组。"""
        c = camera({"card.fast_playback": 1, "card.format_guard": 1})
        self.assertIn("已生效的改动组，每位一组：card_remount、card_guard\n", usb.report(c.read))
        with mock.patch.object(build, "build_id", lambda: "9.9"):
            self.assertIn("已生效的改动组，每位一组：2 组，不是同一版，认不出是哪几组\n", usb.report(c.read))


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
            with mock.patch.object(mac, "VOLUMES", volumes), mock.patch.object(mac, "_disk", lambda *a: plistlib.dumps(infos[str(a[-1])])):
                with self.assertRaises(card.CardError) as e:
                    card.write_luts(volumes / "LUMIX", b"")
            return str(e.exception).replace(t, "")

    def test_nothing_is_mounted(self):
        text = self.complaint(("Recovery", {"Internal": True, "FilesystemType": "apfs"}, "x"), ("Backup", {}, "Documents"))
        self.assertIn("没有找到 /LUMIX，什么也没有写", text)
        self.assertIn("重新插一次", text)
        self.assertNotIn("Backup", text, "不是相机的盘不能拿来推荐")

    def test_the_card_has_another_name(self):
        self.assertIn("现在挂着的卡是 /EOS", self.complaint(("EOS", {}, "DCIM")))

    def test_the_case_is_wrong(self):
        """大小写不对，系统也找得到，给回来的是正确的写法。"""
        with tempfile.TemporaryDirectory() as t:
            right, wrong = Path(t) / "LUMIX", Path(t) / "lumix"
            right.mkdir()
            if not wrong.exists():
                self.skipTest("这个磁盘分大小写")
            with mock.patch.object(mac, "_disk", lambda *a: plistlib.dumps({"MountPoint": str(right)})):
                self.assertRaisesRegex(card.CardError, f"要写成 {right}$", card._check, wrong)

    def test_a_folder_is_not_a_card(self):
        """真的 diskutil 对着文件夹时，把错误写在标准输出里，是一整段 XML；标准错误是空的。"""
        said = plistlib.dumps({"Error": True, "ErrorMessage": "Could not find disk", "ExitCode": 1})
        with tempfile.TemporaryDirectory() as t, mock.patch.object(mac, "VOLUMES", Path(t)), mock.patch.object(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout=said, stderr=b"")):
            (Path(t) / "NO NAME/DCIM").mkdir(parents=True)
            for folder, right in ((Path(t) / "NO NAME/DCIM", f"'{t}/NO NAME'"), (Path("/usr"), f"{t}/LUMIX")):
                with self.assertRaises(card.CardError) as e:
                    card._check(folder)
                self.assertEqual(str(e.exception), f"{folder} 是一个文件夹，不是一张卡，什么也没有写。只写到卡名为止，例如 {right}")

    def test_a_folder_left_behind(self):
        """没有推出就拔卡，/Volumes 里有时会留下一个空文件夹；再插上，卡的名字后面会多一个 1。"""
        disks = Disks(self)
        (disks.volumes / "LUMIX").mkdir(parents=True)
        self.assertRaisesRegex(card.CardError, "没有找到 .*/LUMIX，什么也没有写。现在没有挂着任何相机卡", card._check, disks.volumes / "LUMIX")
        self.assertRaisesRegex(card.CardError, f"现在挂着的卡是 '{disks.insert('LUMIX', OLD)}'，请把命令里的卡名换成它", card._check, disks.volumes / "LUMIX")

    def test_a_disk_in_another_format(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.object(mac, "_disk", lambda *a: plistlib.dumps({"MountPoint": t, "Internal": False, "FilesystemType": "apfs"})):
            self.assertRaisesRegex(card.CardError, "格式是 apfs.*什么也没有写.*先把要留的拷到电脑上，在相机里格式化，再运行一次同样的命令", card._check, Path(t))

    def test_a_name_with_a_space_can_be_pasted(self):
        self.assertIn("现在挂着的卡是 /EOS、'/NO NAME'，", self.complaint(("NO NAME", {}, "DCIM"), ("EOS", {}, "DCIM")))


class BusyCard(unittest.TestCase):
    """有程序开着卡上的文件：卡推不出来，就没法核对。一开始就说清楚是谁，不要写到一半才停。"""
    OPEN = "QuickTime Player 开着卡上的 P1023974.MOV"

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.card, self.calls, self.stuck, self.busy, self.asked = Path(self.dir.name) / "LUMIX", [], (), [""], []
        self.again = self.card                              # 重新挂上以后在哪里
        (self.card / "DCIM").mkdir(parents=True)
        (self.card / layout.PROGRAM_FILE).write_bytes(b"old")
        self.info = {"FilesystemType": "msdos", "TotalSize": 1, "DeviceNode": "disk9s1"}

        def disk(*args):
            self.calls.append(args[0])
            if self.calls.count("unmount") in self.stuck and args[0] == "unmount":
                raise card.CardError("diskutil unmount 失败：dissented")
            return plistlib.dumps({"MountPoint": str(self.again)}) if args[0] == "info" else b""

        def users(volume):
            self.asked.append(volume)
            return self.busy.pop(0) if len(self.busy) > 1 else self.busy[0]
        for thing, name, new in ((card, "_check", lambda volume: self.info), (mac, "_disk", disk), (card, "ROOT", Path(self.dir.name)),
                                 (card, "BACKUP_ROOT", Path(self.dir.name) / "backup"), (mac, "users", users)):
            patched = mock.patch.object(thing, name, new)
            patched.start()
            self.addCleanup(patched.stop)

    def refused(self, what=lambda c: card.put(c, {layout.PROGRAM_FILE: b"new"}, card.KEPT)):
        with self.assertRaises(card.CardError) as e:
            what(self.card)
        return str(e.exception)

    def test_nothing_is_touched_when_a_file_is_open(self):
        self.busy = [self.OPEN]
        for what in (lambda c: card.put(c, {layout.PROGRAM_FILE: b"new"}, card.KEPT), card.wipe):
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
        self.busy, self.stuck, self.again = ["", self.OPEN], (2,), self.card.with_name("LUMIX 1")
        self.again.symlink_to(self.card)
        text = self.refused()
        self.assertTrue("核对过了" in text and self.OPEN in text and "在访达里推出" in text and "备份位置" in text, text)
        self.assertEqual(self.asked, [self.card, self.again], "要到现在的位置去看是谁")

    def test_an_unknown_reason_is_passed_on(self):
        for self.stuck in ((1,), (2,)):
            self.calls.clear()
            text = self.refused()
            self.assertIn("dissented", text)
            self.assertNotIn("关掉它", text, "不知道是谁，就不能叫人去关")

    def test_a_bad_copy_is_what_gets_reported(self):
        self.stuck = (2,)
        with mock.patch.object(Path, "read_bytes", lambda path: b"rotten"), mock.patch.object(card, "_back_up", lambda *a: []):
            self.assertIn("核对失败", self.refused())
        self.assertEqual(self.calls, ["unmount", "mount", "info", "unmount"])

    def test_a_locked_card(self):
        self.info["WritableVolume"] = False
        self.assertRegex(self.refused(), "只读的，什么也没有写.*锁定开关")


class WhoHasItOpen(unittest.TestCase):
    def said(self, text):
        with mock.patch.object(mac.subprocess, "run", lambda *a, **k: mock.Mock(stdout=text)):
            return mac.users(Path("/Volumes/LUMIX"))

    def test_the_program_and_the_file(self):
        """lsof 在真的卡上的输出：QuickTime 正放着一段视频。"""
        clip = "p45394\ncQuickTime Player\nf4\nn/Volumes/LUMIX/DCIM/102_PANA/P1023974.MOV\n"
        self.assertEqual(self.said(clip), "QuickTime Player 开着卡上的 P1023974.MOV")
        self.assertEqual(self.said(clip + "f5\nn/Volumes/LUMIX/DCIM/102_PANA/P1023974.MOV\np9\nczsh\nfcwd\nn/Volumes/LUMIX/DCIM\n"),
                         "QuickTime Player 开着卡上的 P1023974.MOV，zsh 开着卡上的 DCIM")
        self.assertEqual(self.said("p1\ncPreview\n" + "".join(f"f{i}\nn/Volumes/LUMIX/{i}.JPG\n" for i in range(5))), "Preview 开着卡上的 0.JPG、1.JPG、2.JPG 等 5 个文件")
        self.assertEqual(self.said(""), "")

    def test_the_system_looking_for_photos_is_not_in_the_way(self):
        """卡一插上，macOS 自己就会打开 DCIM，用户关不掉它；推出时它会放开。"""
        scan = "p63777\ncmscamerad-xpc\nf5\nn/Volumes/LUMIX/DCIM\nf6\nn/Volumes/LUMIX/DCIM/100_PANA\n"
        self.assertEqual(self.said(scan), "")
        self.assertEqual(self.said(scan + "p9\ncPreview\nf4\nn/Volumes/LUMIX/DCIM/100_PANA/P1.JPG\n"), "Preview 开着卡上的 P1.JPG")


NEW = {layout.PROGRAM_FILE: b"new program", layout.LUT_FILE: b"new luts", card.BASE_FILE: b"new base", card.RESCUE_FILE: b"official V2.90"}
OLD = {name: b"old " + name.encode() for name in NEW}
WRITES = {                                                  # 会写卡的四处：写哪几个文件，怎样写
    "程序": ((layout.PROGRAM_FILE,), card.write),
    "LUT": ((layout.LUT_FILE,), lambda volume: card.write_luts(volume, NEW[layout.LUT_FILE])),
    "安装卡": ((layout.PROGRAM_FILE, card.BASE_FILE), lambda volume: card.write_install(volume, expected_base_sha256=stock.sha256(NEW[card.BASE_FILE]))[0]),
    "救砖卡": ((card.RESCUE_FILE,), lambda volume: rescue.write_rescue_card(volume, card.ROOT / "S5___V29.bin", expected_sha256=stock.sha256(NEW[card.RESCUE_FILE]),
                                                                          expected_size=len(NEW[card.RESCUE_FILE]))),
}


def put(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def inside(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def failing(error: int, nth: int = 1, before=lambda: None, real=lambda *a, **k: None):
    """换掉一个系统调用：第 nth 次出错，其余照常。"""
    calls = []

    def call(*args, **kw):
        calls.append(args)
        if len(calls) == nth:
            before()
            raise OSError(error, os.strerror(error))
        return real(*args, **kw)
    return call


class Disks:
    """假的 diskutil 和 lsof。一张卡是一个文件夹：挂上就挪进 volumes，推出就挪走；名字被占了，后挂的叫“名字 1”，和 macOS 一样。"""
    def __init__(self, test: unittest.TestCase):
        folder = tempfile.TemporaryDirectory()
        test.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.volumes, self.backup = self.root / "Volumes", self.root / "backup"
        self.cards, self.calls, self.fails = {}, [], ()     # 设备 → 卷名和现在的位置；用过哪些命令；哪些命令要出错
        seconds = itertools.count(120000)                   # 每次看表都过了一秒，不用真的等
        for name, data in {"build/card/" + layout.PROGRAM_FILE: NEW[layout.PROGRAM_FILE], "build/base/" + card.BASE_FILE: NEW[card.BASE_FILE],
                           "S5___V29.bin": NEW[card.RESCUE_FILE]}.items():
            put(self.root / name, data)
        for thing, name, new in ((mac, "VOLUMES", self.volumes), (card, "BACKUP_ROOT", self.backup), (card, "ROOT", self.root), (subprocess, "run", self.run),
                                 (time, "strftime", lambda form: f"20261225-{next(seconds)}")):
            patched = mock.patch.object(thing, name, new)
            patched.start()
            test.addCleanup(patched.stop)

    def insert(self, name: str, files: dict[str, bytes]) -> Path:
        """插上一张卡，返回它挂在哪里。"""
        device = f"/dev/disk{8 + len(self.cards)}s1"
        self.cards[device] = c = SimpleNamespace(name=name, at=self.root / device[5:])
        c.at.mkdir()
        for path, data in files.items():
            put(c.at / path, data)
        return self.mount(device)

    def mount(self, device: str) -> Path:
        name, c = self.cards[device].name, self.cards[device]
        places = (self.volumes / f"{name} {n}".removesuffix(" 0") for n in range(9))
        return self.move(c, next(p for p in places if not p.exists()))

    def move(self, c, to: Path) -> Path:
        to.parent.mkdir(exist_ok=True)
        c.at = c.at.rename(to)
        return to

    def pull(self) -> None:
        """拔掉全部的卡。"""
        for device, c in self.cards.items():
            self.move(c, self.root / "pulled" / device[5:])

    def run(self, cmd, **_):
        if cmd[0] == "lsof":
            return SimpleNamespace(stdout="")
        assert cmd[0] == "diskutil", cmd
        what, which = cmd[1], str(cmd[-1])
        self.calls.append(what)
        device, c = next(((d, c) for d, c in self.cards.items() if which in (d, str(c.at)) and c.at.parent.name != "pulled"), ("", None))
        if not c or what in self.fails:
            return SimpleNamespace(returncode=1, stdout=b"", stderr=f"{which} failed to {what}".encode())
        if what == "unmount":
            self.move(c, self.root / device[5:])
        elif what == "mount" and "silently" not in self.fails:
            self.mount(device)
        about = {"DeviceNode": device, "VolumeName": c.name, "MountPoint": str(c.at) if c.at.parent == self.volumes else "",
                 "FilesystemType": "exfat", "TotalSize": 64_000_000_000, "Internal": False}
        return SimpleNamespace(returncode=0, stdout=plistlib.dumps(about) if what == "info" else b"", stderr=b"")


class EveryWrite(unittest.TestCase):
    """写程序、写 LUT、首次安装卡、救砖卡：遇到同样的麻烦，四处都要应付得了。卡没有 DCIM，是最容易被认错的一种。"""
    def every(self, check, files=OLD, only=tuple(WRITES)):
        """每一处都用一张新的卡试一遍：check(假的 diskutil, 卡挂在哪里, 写哪几个文件, 怎样写, 写好以后卡上该有什么)。"""
        for name in only:
            with self.subTest(name):
                disks, (names, write) = Disks(self), WRITES[name]
                check(disks, disks.insert("LUMIX", files), names, write, {**OLD, **{n: NEW[n] for n in names}})

    def refused(self, write, volume, *parts):
        with self.assertRaises(card.CardError) as e:
            write(volume)
        for part in (*parts, "再运行一次同样的命令"):
            self.assertIn(part, str(e.exception))
        return str(e.exception)

    def test_two_cards_with_the_same_name(self):
        """头一张写完就推出了，后一张重新挂上时，会换用空出来的名字：要到新的位置去核对。"""
        def check(disks, first, names, write, wanted):
            second = disks.insert("LUMIX", OLD)
            self.assertEqual((first.name, second.name), ("LUMIX", "LUMIX 1"))
            for volume in (first, second):
                self.assertEqual(sum("已写入并核对" in line for line in write(volume)), len(names))
            for c in disks.cards.values():
                self.assertEqual((c.at.parent, inside(c.at)), (disks.root, wanted))
        self.every(check)

    def test_a_bad_copy_is_found_and_the_old_one_is_not_lost(self):
        def check(disks, volume, names, write, wanted):
            real = disks.mount

            def rotten(device):
                put(disks.cards[device].at / names[-1], b"rotten")
                return real(device)
            with mock.patch.object(disks, "mount", rotten):
                text = self.refused(write, volume, f"核对失败：卡上的 {names[-1]} 与电脑上的不同", "先别装回相机", "重新插一次")
            if disks.backup.exists():                       # 救砖文件哪里都有，不备份
                folder, = disks.backup.iterdir()
                self.assertEqual({n: d for n, d in inside(folder).items() if n in names}, {n: OLD[n] for n in names})
                self.assertIn(str(folder), text)
        self.every(check)

    def test_a_retry_does_not_bury_the_previous_version(self):
        """新文件写进去以后才出的错：当场说出上一版存在哪里；照着再来一次，不会把新文件也当成上一版存下来。"""
        def check(disks, volume, names, write, wanted):
            disks.fails = fails
            text = self.refused(write, volume, "已经写进卡里")
            for folder in disks.backup.glob("*"):
                self.assertIn(f"备份位置：{folder}\n", text)
            disks.fails = ()
            said = "\n".join(write(volume if volume.exists() else disks.mount("/dev/disk8s1")))
            previous = [(n, OLD[n]) for n in names if n != card.RESCUE_FILE]            # 救砖文件哪里都有，不备份
            self.assertEqual(sorted((Path(p).name, d) for p, d in inside(disks.backup).items() if Path(p).name in names), sorted(previous))
            self.assertEqual(f"没有再备份。以前备份过的在 {disks.backup}\n" in said, bool(previous))
        for fails in ({"unmount"}, {"mount"}, {"silently"}):
            self.every(check)

    def test_what_an_interrupted_write_left_behind(self):
        """写到一半断掉会留下 .NEW：认得出是自己写的，照常写，顺手删掉。"""
        def check(disks, volume, names, write, wanted):
            write(volume)
            self.assertEqual(inside(disks.cards["/dev/disk8s1"].at), wanted)
        files = {**OLD, **{f"{mac}{name}": b"half" for name in ("S5_MOD.NEW", "S5X_LUT.NEW", "S5_BASE.NEW", "MC801.NEW") for mac in ("", "._")}}
        self.every(check, files)
        volume = Disks(self).insert("LUMIX", files)
        card.wipe(volume)
        self.assertEqual(inside(volume), {})

    def test_a_disk_that_is_not_a_card_is_refused_by_naming_the_files(self):
        def check(disks, volume, names, write, wanted):
            with self.assertRaisesRegex(card.CardError, "没有 DCIM 文件夹，却有别的文件：a.txt、b.txt、报告.docx 等 4 个文件。.*什么也没有写.*名叫 DCIM.*加了 --wipe 的，会把它们全部删掉"):
                write(volume)
            self.assertEqual((inside(volume), disks.calls), (files, ["info"]))
        files = {**OLD, **dict.fromkeys(("a.txt", "b.txt", "报告.docx", "账单.xlsx", "._a.txt", ".DS_Store"), b"mine")}
        self.every(check, files)

    def test_not_enough_room(self):
        """写之前就看剩余空间，不够就不写，说出差多少。文件的零头也占一整簇；上次没写完的先删掉，不算占着地方。"""
        def check(disks, volume, names, write, wanted):
            free = len(names) - 1
            with mock.patch.object(os, "statvfs", lambda at: SimpleNamespace(f_bavail=free - (at / "MC801.NEW").exists(), f_frsize=131072)):
                self.refused(write, volume, "空间不够，还差 0.2 MB，什么也没有写", "清倒废纸篓")
                self.assertEqual((inside(volume), disks.backup.exists(), disks.calls), (OLD, False, ["info"]))
                free += 1
                write(volume)
        self.every(check, {**OLD, "MC801.NEW": b"half"})

    def test_an_error_half_way(self):
        """旧文件都还在，没写完的不留下；说清楚是什么错、接下来怎么办。照着做，再运行一次就好。"""
        def check(disks, volume, names, write, wanted):
            for error, why, then in ((errno.ENOSPC, "卡满了", "清倒废纸篓"), (errno.EIO, "Input/output error", "重新插一次"), (errno.EPERM, "系统不允许", "可移除的宗卷")):
                for nth in range(1, len(names) + 1):
                    with mock.patch.object(os, "fsync", failing(error, nth)):
                        self.refused(write, volume, why, f"卡上原来的 {'、'.join(names)} 没有动", then)
                    self.assertEqual(inside(volume), OLD)
            with mock.patch.object(os, "fsync", failing(errno.EIO)), mock.patch.object(Path, "unlink", lambda path: failing(errno.EIO)()):
                self.refused(write, volume, "写到一半停下了")             # .NEW 也删不掉：要说的还是前面那个错
            write(volume)
            self.assertEqual(inside(disks.cards["/dev/disk8s1"].at), wanted)
            with mock.patch.object(os, "fsync", failing(errno.EIO)):
                self.assertNotIn("原来的", self.refused(write, disks.insert("EMPTY", {}), "卡上别的文件没有动"))
        self.every(check)

    def test_what_is_read_back_must_be_the_same(self):
        """写进卡里的先读回来比过，才换掉旧文件；存到电脑上的也读回来比过，才动卡。"""
        def check(disks, volume, names, write, wanted):
            with mock.patch.object(os, "fsync", lambda file: os.pwrite(file, b"?", 0)):
                self.refused(write, volume, "写到一半停下了", "读回来和写进去的不一样", "没有动")
            self.assertEqual(inside(volume), OLD)
            if names != (card.RESCUE_FILE,):
                shutil.rmtree(disks.backup)
                with mock.patch.object(Path, "write_bytes", lambda path, data, real=Path.write_bytes: real(path, data + b"?")):
                    self.refused(write, volume, "存下来的和卡上的不一样", "卡没有改动")
                self.assertEqual((inside(volume), inside(disks.backup)), (OLD, {}))
        self.every(check)

    def test_the_card_is_pulled(self):
        def check(disks, volume, names, write, wanted):
            for step, state in (("fsync", "没有动"), ("replace", f"{'、'.join(names)} 没有换成。")):    # 看不到卡了，就不能说旧的还在
                with mock.patch.object(os, step, failing(errno.ENXIO, before=disks.pull)):
                    self.refused(write, volume, "可能是卡松了，或者拔掉了", state, "重新插一次")
                volume = disks.mount("/dev/disk8s1")
                self.assertEqual({n: d for n, d in inside(volume).items() if n in OLD}, OLD)
            real = card._store
            with mock.patch.object(card, "_store", lambda *a: (real(*a), disks.pull())):
                self.refused(write, volume, "已经写进卡里", "还没有核对", "重新插一次")
            write(disks.mount("/dev/disk8s1"))
            self.assertEqual(inside(disks.cards["/dev/disk8s1"].at), wanted)
        self.every(check)

    def test_only_one_of_two_files_is_replaced(self):
        def check(disks, volume, names, write, wanted):
            with mock.patch.object(os, "replace", failing(errno.EIO, 2, real=os.replace)):
                self.refused(write, volume, "S5_MOD.BIN 已经换成新的，S5___V30.bin 没有换成，原来的还在")
            self.assertEqual(inside(volume), {**OLD, layout.PROGRAM_FILE: NEW[layout.PROGRAM_FILE]})
            write(volume)
            self.assertNotIn(NEW[layout.PROGRAM_FILE], inside(disks.backup).values(), "已经换好的那个不是上一版")
        self.every(check, only=("安装卡",))

    def test_it_does_not_come_back(self):
        """推出以后没能重新挂上：要说新文件已经写进去了，只是没有核对。"""
        def check(disks, volume, names, write, wanted):
            for disks.fails in ({"mount"}, {"silently"}):
                self.refused(write, volume, "已经写进卡里", "还没有核对", "重新插一次")
                self.assertEqual(inside(disks.cards["/dev/disk8s1"].at), wanted)
                volume = disks.mount("/dev/disk8s1")
        self.every(check)

    def test_it_cannot_be_read_back(self):
        def check(disks, volume, names, write, wanted):
            real = Path.read_bytes
            with mock.patch.object(Path, "read_bytes", lambda path: failing(errno.EIO)() if "mount" in disks.calls else real(path)):
                self.refused(write, volume, "已经写进卡里", "读不出来", "重新插一次")
            self.assertEqual(disks.calls[-1], "unmount")
        self.every(check)

    def test_without_a_backup_nothing_is_written(self):
        """备份没有存好就不写卡。只存了一半的要删掉，免得以后当成一份完整的；早先的备份不受影响。"""
        def check(disks, volume, names, write, wanted):
            put(disks.backup / "20261224-120000/S5_MOD.BIN", b"older")
            with mock.patch.object(Path, "write_bytes", failing(errno.ENOSPC, len(names), real=Path.write_bytes)):
                self.refused(write, volume, f"备份存不到电脑上的 {disks.backup}", "卡没有改动")
            self.assertEqual((inside(disks.backup), inside(volume)), ({"20261224-120000/S5_MOD.BIN": b"older"}, OLD))
            shutil.rmtree(disks.backup)
            disks.backup.write_bytes(b"")                   # 占着文件夹的位置
            self.refused(write, volume, "备份存不到电脑上的", "卡没有改动")
            with mock.patch.object(Path, "read_bytes", lambda p, real=Path.read_bytes: failing(errno.EIO)() if p == volume / layout.LUT_FILE else real(p)):
                self.refused(write, volume, "卡上的 S5X_LUT.BIN 读不出来，没法备份", "什么也没有写", "移到废纸篓")
            self.assertEqual((inside(volume), "unmount" in disks.calls), (OLD, False))
        self.every(check, only=("程序", "LUT", "安装卡"))


class Backup(unittest.TestCase):
    """写卡前的备份：想退回上一版，靠的就是它。"""
    def setUp(self):
        self.disks = Disks(self)
        self.home = self.disks.root / "home"
        for thing, name, new in ((Path, "home", lambda: self.home), (card, "BACKUP_ROOT", self.home / BACKUP_ROOT.relative_to(Path.home()))):
            patched = mock.patch.object(thing, name, new)
            patched.start()
            self.addCleanup(patched.stop)

    def test_it_is_not_in_the_repository(self):
        """清理仓库、删掉 build 都碰不到它；以前放在 build 里的，原样留着。"""
        self.assertEqual(BACKUP_ROOT, Path("~/Library/Application Support/S5 Enhanced/card-backup").expanduser())
        put(self.disks.root / "build/card-backup/20261201-080000/S5_MOD.BIN", b"older")
        before = inside(self.disks.root / "build")
        card.write(self.disks.insert("LUMIX", OLD))
        self.assertEqual(inside(self.disks.root / "build"), before)
        folder, = card.BACKUP_ROOT.iterdir()
        self.assertEqual(inside(folder), {name: OLD[name] for name in (layout.PROGRAM_FILE, layout.LUT_FILE)})

    def test_where_it_is_can_be_pasted_into_a_terminal(self):
        lines = card.write(self.disks.insert("LUMIX", OLD))
        self.assertNotIn(str(self.home), "\n".join(lines), "贴到别处时不带用户名")
        at, command = (line.split("：", 1)[1] for line in lines if line.startswith(("备份位置", "打开它")))
        self.assertRegex(at, r"^~/Library/Application Support/S5 Enhanced/card-backup/\d{8}-\d{6}$")
        said = RUN(["/bin/zsh", "-fc", 'open() { ls "$@"; }; ' + command], env={"HOME": str(self.home), "PATH": "/bin"}, capture_output=True, text=True)
        self.assertEqual((said.stdout.split(), said.stderr), ([layout.LUT_FILE, layout.PROGRAM_FILE], ""))

    def test_the_same_version_twice(self):
        """日期最新的、里面有 S5_MOD.BIN 的那份，总是上一版。设置每次都存：相机可能改过。"""
        card.write(self.disks.insert("LUMIX", {layout.PROGRAM_FILE: b"previous", layout.SETTINGS_FILE: b"1"}))
        volume = self.disks.mount("/dev/disk8s1")
        put(volume / layout.SETTINGS_FILE, b"2")
        card.write(volume)
        first, second = sorted(card.BACKUP_ROOT.iterdir())
        self.assertEqual((inside(first), inside(second)), ({layout.PROGRAM_FILE: b"previous", layout.SETTINGS_FILE: b"1"}, {layout.SETTINGS_FILE: b"2"}))

    def test_a_card_that_would_lose_the_settings_is_pointed_out(self):
        """照着最后一句去取电池：没有设置文件的卡，会让全部设置回到默认；刚写上程序的卡，会用回上面以前的设置。平常升级的不啰嗦。
        从 1.0.0 升级的，插在另一个卡槽里按“保存设置”，也说“设置已保存”，却没有存到这张上，所以要说插在哪里。"""
        for files, said in (((), "没有设置文件"), ((layout.PROGRAM_FILE,), "没有设置文件"), ((layout.SETTINGS_FILE,), "原来没有程序"), ((layout.SETTINGS_BACKUP,), "原来没有程序"),
                            ((layout.OLD_SETTINGS_FILE,), "原来没有程序"), ((layout.PROGRAM_FILE, layout.SETTINGS_FILE), "")):
            with self.subTest(files):
                last = card.write(self.disks.insert("LUMIX", dict.fromkeys(files, b"1")))[-1]
                self.assertEqual(("把它插进原来那张卡的卡槽，取电池以前先在“本机”页按一次“保存设置”" in last, said in last), (bool(said), True), last)

    def test_nothing_was_ever_backed_up(self):
        lines = card.write(self.disks.insert("LUMIX", {layout.PROGRAM_FILE: NEW[layout.PROGRAM_FILE]}))
        self.assertIn("卡上的 S5_MOD.BIN 已经和要写的一样，没有再备份。", lines)

    def test_two_cards_in_the_same_second(self):
        with mock.patch.object(time, "strftime", mock.Mock(side_effect=["20261225-120000"] * 3 + ["20261225-120001"])), mock.patch.object(time, "sleep"):
            for name in (b"first", b"second"):
                card.write(self.disks.insert("LUMIX", {layout.PROGRAM_FILE: name}))
        self.assertEqual(inside(card.BACKUP_ROOT), {"20261225-120000/S5_MOD.BIN": b"first", "20261225-120001/S5_MOD.BIN": b"second"})


class Card(unittest.TestCase):
    """清空卡的那一步。"""
    FILES = ("DCIM/100_PANA/._P1000001.JPG", "PRIVATE/PANA_GRP/A.CPC", "S5_MODS/S5_AF.S5P", "S5_MOD.BIN", "S5_CC.CFG", ".fseventsd/log")

    def setUp(self):
        self.disks = Disks(self)
        self.card = self.disks.insert("LUMIX", dict.fromkeys(self.FILES, b"12345"))

    def refused(self, *parts):
        with self.assertRaises(card.CardError) as e:
            card.wipe(self.card)
        for part in parts:
            self.assertIn(part, str(e.exception))

    def test_wipe_leaves_nothing_of_ours_or_the_camera(self):
        self.assertEqual(card.wipe(self.card), ["已清空：删除 5 个文件，共 25 字节"])
        self.assertEqual([p.name for p in self.card.iterdir()], [".fseventsd"])

    def test_wipe_refuses_as_soon_as_there_is_a_picture_or_a_clip(self):
        """DCIM 里不认识的也算；放在别处的，靠格式名单认。"""
        for name in ("DCIM/100_PANA/P1000001.JPG", "DCIM/100_PANA/p1000002.rw2", "PRIVATE/AVCHD/BDMV/STREAM/00001.MTS", "clip.MOV",
                     "DCIM/100CANON/IMG_0001.CR3", "DCIM/100NIKON/DSC_0001.NEF", "DCIM/100MSDCF/DSC00001.ARW", "DCIM/100_FUJI/DSCF0001.RAF",
                     "DCIM/100_PANA/P1000003.HSP", "DCIM/100_PANA/P1000005.NEW", "DCIM/100_PANA/P1000006", "DCIM/notes.txt",
                     "拷贝/P1000001.JPG", "拷贝/p1000002.rw2", "拷贝/P1000003.HSP", "拷贝/P1000004.MP4", "拷贝/IMG_0001.CR3", "拷贝/IMG_0002.HEIC",
                     "拷贝/DSC_0001.NEF", "拷贝/DSC00001.ARW", "拷贝/DSCF0001.RAF", "拷贝/DJI_0001.dng",
                     "拷贝/a.mkv", "拷贝/a.webm", "拷贝/a.mpeg", "拷贝/a.wmv", "拷贝/a.flv", "拷贝/a.ts", "拷贝/a.m2t", "拷贝/a.vob", "拷贝/a.m4a", "拷贝/a.aac",
                     "拷贝/a.gif", "拷贝/a.bmp", "拷贝/a.psd", "FOUND.000/FILE0000.CHK"):
            with self.subTest(name):
                self.setUp()
                put(self.card / name, b"photo")
                self.refused(f"：{Path(name).name}。", "没有清空，一个文件都没有删", "在相机里格式化")
                self.assertEqual(len(inside(self.card)), len(self.FILES) + 1, "一个文件都不能少")
        lower = self.disks.insert("LUMIX", {"dcim/100_PANA/P1000007": b"photo"})
        with mock.patch.object(card, "_check", lambda volume: {}):              # 卡不分大小写，电脑上的临时文件夹不一定
            self.assertRaisesRegex(card.CardError, "P1000007", card.wipe, lower)

    def test_many_pictures_are_not_all_listed(self):
        for i in range(5):
            put(self.card / f"DCIM/100_PANA/P100000{i}.XYZ", b"")
        self.refused("P1000000.XYZ、", " 等 5 个文件")

    def test_a_wipe_that_was_cut_short_can_be_repeated(self):
        """有文件在访达里锁定了，就停在那里，说出是哪一个。DCIM 最后才删：没有它，剩下的文件看起来就不像相机的卡了。"""
        def rmtree(top, onerror, real=shutil.rmtree):       # 新版 Python 会接住 onerror 抛出的 OSError，换成文件夹的名字再报一次
            try:
                real(top, onerror=onerror)
            except OSError:
                onerror(os.scandir, str(top), sys.exc_info())
        names = ("PRIVATE/PANA_GRP/A.CPC", "S5_MODS/S5_AF.S5P", "DCIM/100_PANA/._P1000001.JPG")
        for nth, name in enumerate(names):
            with self.subTest(name):
                self.setUp()
                os.chflags(self.card / name, stat.UF_IMMUTABLE)
                try:
                    with mock.patch.object(shutil, "rmtree", rmtree):
                        self.refused(f"清空到一半停下了，停在 {self.card / name}：系统不允许", "剩下的还在卡上", "锁定了就先解锁", "再运行一次同样的命令")
                finally:
                    os.chflags(self.card / name, 0)
                self.assertEqual([n for n in names if (self.card / n).exists()], list(names[nth:]))
                self.assertTrue(card.wipe(self.card)[0].startswith("已清空"))
                self.assertEqual([p.name for p in self.card.iterdir()], [".fseventsd"])

    def test_a_companion_file_that_is_already_gone(self):
        """删掉一个文件，macOS 会顺手删掉它的 ._ 附件，轮到附件时已经不在：不算错。"""
        def unlink(path, *, dir_fd=None, real=os.unlink):
            real(path, dir_fd=dir_fd)
            if dir_fd is not None:                          # 先删哪一个不一定，所以两个方向都算上
                with suppress(FileNotFoundError):
                    real(path[2:] if path.startswith("._") else f"._{path}", dir_fd=dir_fd)
        put(self.card / "PRIVATE/PANA_GRP/._A.CPC", b"12345")
        with mock.patch.object(os, "unlink", unlink):
            self.assertEqual(card.wipe(self.card), ["已清空：删除 6 个文件，共 30 字节"])
        self.assertEqual([p.name for p in self.card.iterdir()], [".fseventsd"])

    def test_the_card_is_pulled(self):
        with mock.patch.object(shutil, "rmtree", lambda *a, **k: self.disks.pull() if self.card.exists() else None):
            self.refused("清空到一半停下了", "可能是卡松了，或者拔掉了", "重新插一次")

    def test_what_cannot_be_read_is_not_taken_for_empty(self):
        for folder, state in ((self.card / "S5_MODS", "没有清空，一个文件都没有删"), (self.card, "什么也没有写")):
            folder.chmod(0)
            try:
                self.refused(str(folder), "系统不允许", state, "可移除的宗卷")
            finally:
                folder.chmod(0o755)
            self.assertEqual(len(inside(self.card)), len(self.FILES))

    def test_the_trash_is_mentioned_but_left_alone(self):
        """在访达里删过、废纸篓没有清倒的照片还在卡上，占着空间。"""
        for name, data in (("501/P1000001.RW2", b"r" * 5000), ("501/旅行/P1000002.MOV", b"m" * 7000), ("501/.DS_Store", b"x"), ("501/._P1000001.RW2", b"x")):
            put(self.card / ".Trashes" / name, data)
        _, line = card.wipe(self.card)
        for part in ("2 个文件，共 12,000 字节", "清倒废纸篓", "在相机里格式化"):
            self.assertIn(part, line)
        self.assertEqual(len(inside(self.card / ".Trashes")), 4)
        for name, data in (("S-1-5-21/$RABC.JPG", b"p" * 300), ("S-1-5-21/$IABC.JPG", b"i"), ("S-1-5-21/desktop.ini", b"x")):      # 在 Windows 上删的，访达清不掉
            put(self.card / "$RECYCLE.BIN" / name, data)
        _, _, line = card.wipe(self.card)
        self.assertIn("回收站里还有从这张卡删掉的 1 个文件，共 300 字节", line)
        self.assertNotIn("访达", line)
        shutil.rmtree(self.card / "$RECYCLE.BIN")
        (self.card / ".Trashes").chmod(0)
        try:
            self.assertEqual(len(card.wipe(self.card)), 1, "系统不让看，就不提")
        finally:
            (self.card / ".Trashes").chmod(0o755)


class CustomLuts(unittest.TestCase):
    """把 .cube 换算成卡上的文件。写卡那一步四处共用，见 EveryWrite。"""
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

    def test_made_for_another_picture(self):
        """HLG 格调 S5 有，只是那时不套 LUT；别家的 Log 它根本拍不出来。"""
        text = (self.folder / "Soft.cube").read_text(encoding="utf-8")
        for name, said in (("HLG look", "相机在 HLG 格调下不套 LUT"), ("SLog3 to 709", "S5 拍不出那种画面")):
            (self.folder / f"{name}.cube").write_text(text, encoding="utf-8")
            self.assertIn(said, card.convert_luts([self.folder / f"{name}.cube"])[1][0])

    def test_the_camera_takes_the_file(self):
        c = camera({"color.on": 1, "color.lut": catalog.color.CARD + 1}, files={layout.LUT_FILE: card.convert_luts([self.folder])[0]})
        self.assertEqual((c.diag("lut_card"), c.diag("groups_refused")), (2, (0, 0)))

    def test_what_goes_wrong_is_said_plainly(self):
        (self.folder / "bad.cube").write_text("LUT_3D_SIZE 2\n0 0 0\n", encoding="utf-8")
        (self.folder / "V-Log.vlt").write_text("LUT_3D_SIZE 2\n" + "0 2048 4095\n" * 8, encoding="utf-8")
        for paths, why in (([self.folder / "bad.cube"], "bad.cube：不是完整的三维 .cube"), ([self.folder / "V-Log.vlt"], "V-Log.vlt：数值最大到 4095.*换算成 .cube"), ([self.folder / "none.cube"], "没有找到[^。]*$"), ([Path("none.cube")], "没有找到 none.cube。没有写全路径的"),
                           ([self.folder / "Soft.cube"] * 9, "最多放 8 个 LUT"), ([Path(tempfile.mkdtemp(dir=self.folder))], "没有 .cube 文件")):
            with self.assertRaisesRegex(card.CardError, why):
                card.convert_luts(paths)


CONVERT = functools.cache(lut.convert)                     # 换算一次要半秒
OFFICIAL = rescue.verify_official                          # 下面会换成假的


def s5(*argv) -> tuple[int, str, str]:
    """像在终端里那样运行一次：（返回值，印出来的，报错）。"""
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(sys, "argv", ["s5", *map(str, argv)]), redirect_stdout(out), redirect_stderr(err):
        code = cli.main()
    return code, out.getvalue(), err.getvalue()


class Commands(unittest.TestCase):
    """命令行：做不成就说明原因，返回 1；写法不对就给出用法，返回 2。"""
    def setUp(self):
        self.disks = Disks(self)
        self.card = self.disks.insert("NO NAME", OLD)
        self.official, self.cube = self.disks.root / "S5___V29.bin", lut.BUILTIN / "fuji-eterna.cube"
        self.writes = (("card", self.card), ("card", self.card, "--no-backup"), ("card", self.card, "--wipe"), ("install", self.card),
                       ("install", self.card, "--no-backup"), ("rescue", self.official, self.card), ("lut", self.cube, self.card))
        for patched in (mock.patch.object(cli, "cmd_build", lambda args: 0), mock.patch.object(lut, "convert", CONVERT),
                        mock.patch.object(install, "ensure_base"), mock.patch.object(install, "save_ready"),
                        mock.patch.dict(base.PINNED, {card.BASE_FILE: stock.sha256(NEW[card.BASE_FILE])}),
                        mock.patch.object(rescue, "verify_official", lambda path, *_: path.read_bytes())):
            patched.start()
            self.addCleanup(patched.stop)

    def test_writing_a_card(self):
        """该清空的清空，该备份的备份，并且说出来。"""
        for nth in range(len(self.writes)):
            self.setUp()                                    # 各用一张新的卡
            args = self.writes[nth]
            wiped, saved = "--wipe" in args, args[0] != "rescue" and args[-1] not in ("--wipe", "--no-backup")
            with self.subTest(args):
                code, out, err = s5(*args)
                self.assertEqual((code, err), (0, ""))
                self.assertIn("已写入并核对", out)
                self.assertEqual(("已清空" in out, "备份位置" in out, self.disks.backup.exists()), (wiped, saved, saved))
                self.assertEqual("先在“本机”页按一次“保存设置”" in out, args[0] == "card")
                self.assertEqual(set(inside(self.disks.cards["/dev/disk8s1"].at)), {layout.PROGRAM_FILE} if wiped else set(OLD))

    def test_what_goes_wrong_is_said_without_a_traceback(self):
        for step, why in (("statvfs", "看不到卡上还剩多少空间"), ("fsync", "写到一半停下了"), ("replace", "写到最后一步停下了")):
            for args in self.writes:
                with self.subTest((step, args[0])), mock.patch.object(os, step, failing(errno.EIO)):
                    code, _, err = s5(*args)
                    self.assertEqual((code, err.startswith(f"没有完成：{why}：")), (1, True), err)

    def test_wrong_arguments(self):
        """写错了就说怎么写，不去连相机，也不去构建。"""
        with mock.patch.object(usb, "Link", mock.Mock(side_effect=AssertionError)), mock.patch.object(cli, "cmd_build", mock.Mock(side_effect=AssertionError)):
            for args in (("zz", "16"), ("07100000", "十六"), ("-1", "16"), ("FFFFFFFF", "16"), ("07100000", "0")):
                code, _, err = s5("cam", *args, "x.bin")
                self.assertEqual((code, err.startswith("用法：./s5 cam")), (2, True), args)
            self.assertEqual(s5("test", "nothing"), (1, "", "没有文件名里含“nothing”的测试\n"))

    def test_the_card_is_left_out(self):
        """最后一个还是 .cube，就是忘了写卡名：不能叫人把它换成卡名。"""
        self.assertEqual(s5("lut", self.cube, self.cube)[0], 2)

    def test_a_name_without_its_folder(self):
        """./s5 先进到自己所在的文件夹，别处的相对路径都找不到：说清楚怎么写全。"""
        for args in (("live", "没有.mov"), ("lut", "没有.cube", self.card)):
            code, _, err = s5(*args)
            self.assertEqual((code, "把文件从访达拖进终端，就是全路径" in err, "Traceback" in err), (1, True, False), err)

    def test_no_user_name_in_what_goes_wrong(self):
        code, _, err = s5("lut", Path.home() / "Downloads/没有.cube", self.card)
        self.assertEqual((code, err), (1, "没有完成：没有找到 ~/Downloads/没有.cube\n"))
        self.assertEqual(cli._plain(f"（{Path.home()}）{Path.home()}2 {Path.home()}/a"), f"（~）{Path.home()}2 ~/a")

    def test_no_user_name_in_where_things_are(self):
        """做好的放在哪里、哪几段没有做、系统说哪个文件不行，也一样。"""
        home, clip = self.disks.root / "home", Path(__file__).parent / "golden/clip.mp4"
        put(home / "file", b"")
        with mock.patch.object(Path, "home", lambda: home), mock.patch.object(live, "helper"), mock.patch.object(live, "make", lambda video, folder, *_: ["做好了"]):
            for args, said in (([clip, "--to", home / "a"], (0, "做好了\n\n在 ~/a。", "")), ([clip, home / "没有/b.mp4", "--to", home / "a"], (1, "做好了\n\n在 ~/a。", "\n有 1 段没有做：\n  b.mp4：没有找到这个文件\n")),
                               ([clip, clip, "--to", home / "file"], (1, "", "没有完成：File exists（~/file）\n"))):
                code, out, err = s5("live", *args)
                self.assertEqual((code, out[:len(said[1])], err), said)
            with mock.patch.object(live, "make", mock.Mock(side_effect=live.LiveError(f"{home}/a 里已经有 b.JPG"))):
                self.assertIn("  clip.mp4：~/a 里已经有 b.JPG", s5("live", clip, clip, "--to", home / "a")[2])

    def test_luts_on_a_card_without_the_program(self):
        """照着去取一次电池，相机就回到原厂了。"""
        for files, said in (({}, True), (OLD, False)):
            out = s5("lut", self.cube, self.disks.insert("LUMIX", files))[1]
            self.assertEqual(("先用 ./s5 card 给它写上程序" in out, "或者取一次电池" in out), (said, not said))

    def test_without_the_environment(self):
        """没有 .venv，或者有了却没有装包：说接下来做什么，不甩出一段 Python 报错。"""
        with tempfile.TemporaryDirectory() as t:
            shutil.copy(usb.ROOT / "s5", t)
            said = RUN([f"{t}/s5", "card"], capture_output=True, text=True)
        self.assertEqual((said.returncode, said.stdout), (1, ""))
        self.assertRegex(said.stderr, r"(?s)^没有完成：还没有装好环境。.*\n  \.venv/bin/pip install -r requirements\.txt\n$")
        for lacks, args in (("capstone", ["s5", "card"]), ("PIL", ["s5", "lut", "--check", "a.JPG", "b.JPG", "c"])):       # Pillow 用到时才载入
            code = f"import sys\nsys.modules[{lacks!r}], sys.argv = None, {args}\nfrom tools import cli\nsys.exit(cli.main())"
            said = RUN([sys.executable, "-c", code], cwd=usb.ROOT, capture_output=True, text=True)
            self.assertEqual((said.returncode, said.stdout), (1, ""))
            self.assertRegex(said.stderr, rf"^没有完成：还没有装好环境，缺少 {lacks}。.*\n  /usr/bin/python3 -m venv \.venv\n  \.venv/bin/pip install -r requirements\.txt\n$")

    def test_the_official_firmware_is_not_there(self):
        """名字写错，或者两个参数写反了。"""
        for path in (self.disks.root / "没有.bin", self.card):
            self.assertRaisesRegex(card.CardError, "没有官方固件这个文件：.*先写固件，再写卡", OFFICIAL, path)

    def test_stopped_from_the_keyboard(self):
        with mock.patch.object(os, "fsync", mock.Mock(side_effect=KeyboardInterrupt)):
            for args in self.writes:
                self.assertEqual(s5(*args)[::2], (130, "\n停下了。正在写卡的话，先在访达里推出它（已经看不到它就不用），把卡重新插一次，再运行一次同样的命令。\n"))

    def test_only_the_last_eject_fails(self):
        """解锁只认做完了的安装卡：只差最后推不出来，也要说再来一次。别的卡这时已经能用了，只说装回相机以后怎么做。"""
        for args, again, then in ((("install", self.card), True, "解锁时才认这张卡"), (("card", self.card), False, "要取一次电池"), (("lut", self.cube, self.card), False, "“LUT 开关”")):
            real, count = mac._disk, itertools.count(1)

            def disk(*args):
                if args[0] == "unmount" and next(count) == 2:
                    raise card.CardError("dissented")
                return real(*args)
            with mock.patch.object(mac, "_disk", disk):
                code, _, err = s5(*args)
            self.assertEqual((code, "只是卡推不出来" in err, "再运行一次同样的命令" in err, then in err), (1, True, again, True), err)
        install.save_ready.assert_not_called()

    def test_what_nobody_foresaw_is_said_without_a_traceback(self):
        """例如把文件当成了文件夹。"""
        self.assertEqual(s5("live", Path(__file__).parent / "golden/clip.mp4", "--to", self.official), (1, "", f"没有完成：File exists（{self.official}）\n"))

    def test_a_name_with_a_space_needs_quotes(self):
        for args in self.writes:
            code, _, err = s5(*(word for a in args for word in (str(a).split(" ") if a == self.card else [a])))
            self.assertEqual(code, 1 if args[0] == "lut" else 2)
            self.assertIn("卡名里有空格的话，要用引号括起来", err)
        self.assertIn("要用引号括起来", s5("lut", "--check", "a.JPG", "b.JPG", "My", "Look")[2])
        for args in (["card"], ["install"], ["rescue", self.official], ["lut", self.cube], ["lut", self.cube, self.disks.volumes / "LUMIX"], ["lut", "--check"]):
            self.assertNotIn("空格", s5(*args)[2])
        self.assertEqual(inside(self.card), OLD)


class Building(unittest.TestCase):
    """中间文件的名字是固定的，所以同一时间只能有一个命令在构建。"""
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_the_second_waits_for_the_first(self):
        log, started, go, said = [], threading.Event(), threading.Event(), io.StringIO()

        def slow():
            log.append("开始"), started.set(), go.wait(20), log.append("做完")
            return dict.fromkeys(("file", "boot", "main", "variables", "build", "sha256"), 0)
        with mock.patch.object(build, "build", slow), mock.patch.object(cli, "ROOT", self.root), redirect_stdout(said):
            first, second = (threading.Thread(target=cli.cmd_build, args=([],)) for _ in range(2))
            first.start(), started.wait(20), second.start()
            while second.is_alive() and "等它做完" not in said.getvalue() and len(log) < 2:
                time.sleep(0.01)
            go.set(), first.join(), second.join()
        self.assertEqual(log, ["开始", "做完"] * 2)
        self.assertEqual(said.getvalue().count("另一个命令正在构建"), 1)

    def test_a_reader_never_gets_half_a_file(self):
        """写卡的命令读程序时不等锁。"""
        path = self.root / "S5_MOD.BIN"
        path.write_bytes(b"old")
        with path.open("rb") as reading:
            build._put(path, b"newer")
            self.assertEqual((reading.read(), path.read_bytes(), os.listdir(self.root)), (b"old", b"newer", [path.name]))
        self.assertEqual(Path(build.__file__).read_text(encoding="utf-8").count(".write_"), 1, "成品都经过 _put 写")

    def test_a_killed_build_does_not_keep_the_others_waiting(self):
        """它启动的编译器还没退出，也一样放开。"""
        code = ("import subprocess, sys, time\nfrom pathlib import Path\nfrom tools import cli\n"
                "with cli._one_at_a_time(Path(sys.argv[1])):\n    print(subprocess.Popen(['/bin/sleep', '60']).pid, flush=True)\n    time.sleep(60)")
        with subprocess.Popen([sys.executable, "-c", code, str(self.root)], cwd=usb.ROOT, stdout=subprocess.PIPE, text=True) as killed:
            compiler = int(killed.stdout.readline())
            try:
                with open(self.root / ".lock") as lock:
                    self.assertRaises(BlockingIOError, fcntl.flock, lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    killed.kill(), killed.wait()
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                killed.kill(), os.kill(compiler, signal.SIGKILL)


class Compilers(unittest.TestCase):
    """固件用 LLVM，电脑和手机上的小程序用 Swift。"""
    def test_llvm_is_found_whatever_homebrew_calls_the_revision(self):
        env = {k: v for k, v in os.environ.items() if k != "S5_LLVM"}
        said = subprocess.run([sys.executable, "-c", "from tools import toolchain; print(toolchain.LLVM)"], cwd=usb.ROOT, env=env, capture_output=True, text=True)
        self.assertEqual(said.stdout, "/opt/homebrew/opt/llvm@22/bin\n")

    def test_llvm_must_be_the_pinned_version(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.object(toolchain, "LLVM", Path(t)):
            self.assertRaisesRegex(toolchain.BuildError, "找不到.*brew install llvm@22", toolchain.check_compiler)
            clang = Path(t) / "clang"
            for version in ("22.1.9", "21.1.8", toolchain.LLVM_VERSION):
                clang.write_text(f"#!/bin/sh\necho Homebrew clang version {version}\n")
                clang.chmod(0o755)
                if version != toolchain.LLVM_VERSION:
                    self.assertRaisesRegex(toolchain.BuildError, "版本必须是 22.1.8", toolchain.check_compiler)
            toolchain.check_compiler()

    def swift(self, code: int, said: str) -> bytes:
        """编译器返回 code、说了 said，得到什么。"""
        def run(cmd, **_):
            if code == 0:
                Path(cmd[-1]).write_bytes(b"program")
            return SimpleNamespace(returncode=code, stdout="", stderr=said)
        with tempfile.TemporaryDirectory() as t, mock.patch.object(swift, "BUILD", Path(t)), mock.patch.object(subprocess, "run", run):
            return swift.program("a", [Path(__file__)]).read_bytes()

    def test_a_swift_warning_is_not_a_failure(self):
        self.assertEqual(self.swift(0, "a.swift:1:5: warning: variable 'x' was never mutated; consider changing to 'let' constant"), b"program")
        self.assertRaisesRegex(swift.SwiftError, "cannot find 'x' in scope$", self.swift, 1, "a.swift:1:1: error: cannot find 'x' in scope")

    def test_without_the_command_line_tools(self):
        """每台 Mac 都有 xcrun，没有装工具时是它自己报错。"""
        self.assertRaisesRegex(swift.SwiftError, "(?s)xcode-select --install.*系统说：xcrun: error: invalid", self.swift, 1, "xcrun: error: invalid active developer path (/Library/Developer/CommandLineTools)")

    def test_swiftui_needs_the_whole_xcode(self):
        """只有命令行工具时，编译器真正说的话。"""
        said = "error: external macro implementation type 'SwiftUIMacros.StateMacro' could not be found for macro 'State()'; plugin for module 'SwiftUIMacros' not found"
        self.assertRaisesRegex(swift.SwiftError, "(?s)StateMacro.*要装完整的 Xcode", self.swift, 1, said)


class Running(unittest.TestCase):
    """./s5 test：跳过的不能说成通过。"""
    GROUPS = {"test_sample_some": """
class Whole(unittest.TestCase):
    def test_a(self): print("说点什么", file=sys.stderr)
    def test_b(self): pass

@unittest.skip("没有装 Xcode")
class Gone(unittest.TestCase):
    def test_a(self): pass
    def test_b(self): pass

class Later(unittest.TestCase):
    @classmethod
    def setUpClass(cls): raise unittest.SkipTest("没有底座")
    def test_a(self): pass

class Partly(unittest.TestCase):
    def test_a(self): pass
    @unittest.skip("先准备底座")
    def test_b(self): pass
    def test_c(self): self.skipTest("先准备底座")
""", "test_sample_bad": """
class Bad(unittest.TestCase):
    def test_a(self): self.fail("坏了")
    def test_b(self): pass
"""}

    def test_what_is_skipped_is_said(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.object(cli, "ROOT", Path(t)), mock.patch.object(cli, "cmd_build", lambda args: 0), \
                mock.patch.object(base, "ensure"), mock.patch.object(sys, "path", [t, *sys.path]), mock.patch.dict(sys.modules):
            for name, text in self.GROUPS.items():
                put(Path(t) / f"tests/{name}.py", f"import sys, unittest\n{text}".encode())
            code, some, _ = s5("test", "some")
            self.assertEqual(code, 0)
            self.assertEqual(some.splitlines()[:-1], ["  跳过  test_sample_some.Gone（2）：没有装 Xcode", "  跳过  test_sample_some.Later（1）：没有底座",
                                                      "  通过  test_sample_some.Partly（1，另跳过 2：先准备底座）", "  通过  test_sample_some.Whole（2）", ""])
            self.assertRegex(some.splitlines()[-1], r"^跑了 3 项测试，跳过 5 项，0 组失败，")
            code, every, _ = s5("test")
            self.assertEqual(code, 1)
            self.assertIn("  失败  test_sample_bad.Bad（2）\n", every)
            self.assertIn("AssertionError: 坏了", every)
            self.assertRegex(every.splitlines()[-1], r"^跑了 5 项测试，跳过 5 项，1 组失败，")
            self.assertEqual(s5("test", "nothing")[0], 1, "一组都没有找到，不能算通过")


class Docs(unittest.TestCase):
    def test_feature_list_is_up_to_date(self):
        self.assertEqual((usb.ROOT / "docs/features.md").read_text(encoding="utf-8"), docs.features(), "请运行 ./s5 docs")

    def test_the_version_is_the_same_everywhere(self):
        for name in ("README.md", "README.en.md"):
            self.assertIn(f"\n`v{build.VERSION}` · ", (usb.ROOT / name).read_text(encoding="utf-8"), name)
        project = (usb.ROOT / "monitor/S5Monitor.xcodeproj/project.pbxproj").read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r"MARKETING_VERSION = (.+);", project)), {build.VERSION}, "手机 App 的，写在连接记录的开头")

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
