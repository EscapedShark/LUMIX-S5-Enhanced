"""Windows 上的写卡：认卡的判断、说的话、双击 exe 时的菜单，在哪种电脑上都能测；真的写卡只在 Windows 上测，用虚拟磁盘当存储卡。

真的写卡要管理员身份（建虚拟磁盘用），还要用环境变量 S5_DISKS 指定一个放虚拟磁盘的文件夹；S5_EXE 指定打包好的 s5.exe，也走一遍。
"""
import errno
import io
import itertools
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager, nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tools import card, cli, host, layout, lut, menu, rescue, windows

ON_WINDOWS, DISKS, EXE = os.name == "nt", os.environ.get("S5_DISKS"), os.environ.get("S5_EXE")
MAC_WORDS = ("访达", "废纸篓", "/Volumes", "./s5", "diskutil", "系统设置")


def win_error(code: int, name=None, number=errno.EACCES) -> OSError:
    """系统的错误，带着 Windows 自己的错误号。"""
    e = OSError(number, "系统说不行", name)
    if not ON_WINDOWS:
        e.winerror = code
        return e
    return OSError(number, "系统说不行", name, code)


class Names(unittest.TestCase):
    def test_a_drive_letter_is_the_whole_drive(self):
        """Path("E:") 在 Windows 上是“E 盘上现在的文件夹”，不是 E 盘。"""
        for text in ("E:", "e:", "E:\\", "e:/", "E:\\\\", "E", "e"):
            self.assertEqual((str(windows.volume(text)), windows.quote(windows.volume(text))), ("E:\\", "E:"), text)
        for text in ("E:\\DCIM", "a.cube", "\\\\server\\share"):
            self.assertEqual(windows.volume(text), Path(text))
        self.assertEqual((windows.quote("D:\\My LUT"), windows.quote("D:\\LUT")), ('"D:\\My LUT"', "D:\\LUT"))

    def test_no_words_that_only_a_mac_has(self):
        said = [getattr(windows, name) for name in ("S5", "CARD", "SPACES", "EJECT", "SEEN", "ROOM", "WHERE", "SET_ASIDE", "TRASH", "SET_UP")]
        said += [windows.opening(Path("x"))] + [" ".join(windows.why(win_error(code))) for code in (5, 19, 32, 33, 112)]
        for text in said:
            self.assertFalse([word for word in MAC_WORDS if word in text], text)

    def test_both_systems_offer_the_same_things(self):
        """disk.py 开头列的那些，两边都要有。mac.py 要用 fcntl，Windows 上载入不了，所以只比名字。"""
        listed = (Path(windows.__file__).with_name("disk.py")).read_text(encoding="utf-8").split('"""')[1].split("两边都有的：")[1]
        names = [n for n in listed.replace("\n", "、").replace("，以及", "、").replace(" 这几句话，", "、").rstrip("。、").split("、") if n]
        self.assertGreater(len(names), 25)
        mac = Path(windows.__file__).with_name("mac.py").read_text(encoding="utf-8")
        for name in names:
            self.assertTrue(hasattr(windows, name), name)
            self.assertRegex(mac, rf"(?m)^(def {name}\(|(.*, )?{name}(, .*)? = )", name)


class Look(unittest.TestCase):
    """系统怎么说这个盘 → 是不是相机的卡。"""
    def look(self, kind=windows.REMOVABLE, about=("LUMIX", "exFAT"), bus=7, writable=True, volume="E:\\"):
        def said():
            if isinstance(about, Exception):
                raise about
            return about
        with mock.patch.object(windows, "_kernel", lambda: SimpleNamespace(GetDriveTypeW=lambda root: kind)), mock.patch.object(windows, "_about", lambda letter: said()), \
                mock.patch.object(windows, "_clusters", lambda letter: (32768, 10, 1000)), mock.patch.object(windows, "_bus", lambda letter: bus), \
                mock.patch.object(windows, "_writable", lambda letter: writable):
            return windows.look(Path(volume))

    def test_a_card(self):
        self.assertEqual(self.look(), {"MountPoint": "E:\\", "DeviceNode": "E:", "Internal": True, "RemovableMediaOrExternalDevice": True, "VolumeName": "LUMIX",
                                       "FilesystemType": "exfat", "TotalSize": 32768000, "WritableVolume": True})
        self.assertEqual([self.look(about=("", name))["FilesystemType"] for name in ("FAT32", "FAT", "exFAT", "NTFS")], ["msdos", "msdos", "exfat", "NTFS"])
        self.assertFalse(self.look(writable=False)["WritableVolume"])

    def test_which_disks_are_outside(self):
        """有的读卡器说自己是固定磁盘，要看它接在哪里；电脑自己的硬盘不能写。"""
        for kind, bus, outside in ((windows.REMOVABLE, 0, True), (windows.FIXED, 7, True), (windows.FIXED, 12, True), (windows.FIXED, 17, False), (windows.FIXED, 11, False), (windows.FIXED, 0, False),
                                   (4, 7, False), (5, 7, False)):
            self.assertEqual(self.look(kind, bus=bus)["RemovableMediaOrExternalDevice"], outside, (kind, bus))

    def test_a_network_drive_is_not_asked(self):
        """断开的网络盘要等几十秒才回答，它反正不会是卡。"""
        self.assertNotIn("FilesystemType", self.look(4, about=AssertionError("不该去问")))

    def test_no_card(self):
        for kind in (windows.UNKNOWN, windows.NO_ROOT):
            self.assertEqual(self.look(kind), {})
        for code in (21, 3, 1167):                          # 读卡器在，里面没有卡；刚拔掉
            self.assertEqual(self.look(about=win_error(code)), {}, code)

    def test_a_card_that_cannot_be_read(self):
        for code in (1005, 1392, 1393):                     # 照片可能都还在：不能一上来就叫人格式化
            with self.assertRaisesRegex(card.CardError, "读不出 E: 里的东西，什么也没有写.*有要紧的照片，就先别格式化"):
                self.look(about=win_error(code))
        with self.assertRaisesRegex(card.CardError, "读不了 E:.*什么也没有写.*右键它的盘符"):
            self.look(about=win_error(1117))

    def test_a_folder_is_not_a_card(self):
        with self.assertRaisesRegex(card.CardError, "不是一张卡，什么也没有写。只写到盘符为止，例如 E:$"):
            self.look(volume="E:\\DCIM" if ON_WINDOWS else "/tmp")


class Why(unittest.TestCase):
    def test_what_the_c_library_hides(self):
        """open() 出错时只有一个“不允许”，要自己看一眼是写保护、没有卡，还是真的不允许。"""
        name = "E:\\S5_MOD.NEW"
        with mock.patch.object(windows, "_letter", lambda text: "E"):
            for about, writable, opened, code in ((None, True, None, 5), (None, False, None, 19), (win_error(21), True, None, 21), (None, True, win_error(32), 32), (None, True, win_error(5), 5)):
                with mock.patch.object(windows, "_about", mock.Mock(side_effect=about)), mock.patch.object(windows, "_writable", lambda letter: writable), \
                        mock.patch.object(windows, "_open", mock.Mock(side_effect=opened, return_value=nullcontext())):
                    self.assertEqual(windows._code(PermissionError(errno.EACCES, "Permission denied", name)), code)
        self.assertEqual(windows.why(win_error(19))[0], "卡是写保护的")
        self.assertIsNone(windows.why(OSError(errno.EIO, "x")), "说不准的，由 card.py 说“可能是卡松了”")
        for code in (5, 80, 183):                           # 要换掉的文件设成了只读，FAT 上说的是“已经存在”
            self.assertIn("去掉“只读”", windows.why(win_error(code))[1])

    def test_where_the_backup_is(self):
        """不写出用户名，粘贴到资源管理器的地址栏就能打开。"""
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(os.environ, {"LOCALAPPDATA": t}):
            self.assertEqual(windows.shown(Path(t) / "S5 Enhanced"), "%LOCALAPPDATA%\\S5 Enhanced")
            real = os.path.realpath(t)                      # 微软商店里的 Python：写进去的其实在 Packages 底下
            with mock.patch.object(os.path, "realpath", lambda path: str(path).replace(t, os.path.join(real, "Packages"))), mock.patch.dict(os.environ, {"LOCALAPPDATA": real}):
                self.assertEqual(windows.shown(Path(t) / "S5 Enhanced"), "%LOCALAPPDATA%\\" + os.path.join("Packages", "S5 Enhanced"))
        self.assertEqual(windows.shown(Path.home() / "a"), "%USERPROFILE%\\a")


class Flow(unittest.TestCase):
    """card.py 的步骤配上 Windows 的那几样：一个文件夹当卡，只有跟系统打交道的几处是假的。"""
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.card, self.calls, self.stuck, self.who = self.root / "E", [], None, ""
        (self.card / "DCIM").mkdir(parents=True)
        (self.card / layout.PROGRAM_FILE).write_bytes(b"old")
        (self.root / "build/card").mkdir(parents=True)
        (self.root / "build/card" / layout.PROGRAM_FILE).write_bytes(b"new")

        def eject(volume, device):
            self.calls.append("eject")
            if isinstance(self.stuck, Exception):
                raise self.stuck
            return self.stuck is None
        for thing, name, new in ((card, "system", windows), (card, "ROOT", self.root), (card, "BACKUP_ROOT", self.root / "backup"),
                                 (windows, "look", lambda volume: {"MountPoint": str(volume), "RemovableMediaOrExternalDevice": True, "FilesystemType": "msdos", "TotalSize": 32e9, "DeviceNode": "E:"}),
                                 (windows, "space", lambda volume: (32768, 1000)), (windows, "unmount", lambda *a: self.calls.append("unmount")),
                                 (windows, "read", lambda path: self.calls.append("read") or path.read_bytes()), (windows, "eject", eject), (windows, "users", lambda volume: self.who)):
            patched = mock.patch.object(thing, name, new)
            patched.start()
            self.addCleanup(patched.stop)

    def test_it_is_read_back_before_it_is_ejected(self):
        said = "\n".join(card.write(self.card))
        self.assertEqual((self.calls, (self.card / layout.PROGRAM_FILE).read_bytes()), (["unmount", "read", "eject"], b"new"))
        for part in ("FAT32，32 GB", "已备份 S5_MOD.BIN", "已写入并核对", "卡已推出", "粘贴到资源管理器的地址栏"):
            self.assertIn(part, said)
        self.assertFalse([word for word in MAC_WORDS if word in said], said)

    def test_we_may_not_eject(self):
        """没有权限弹出：文件已经核对过，不算没有做成，请用户自己弹出。"""
        self.stuck = False
        last = card.write(self.card)[-1]
        self.assertRegex(last, "^卡写好了，还没有弹出：拔卡以前，先在资源管理器里右键它的盘符，选“弹出”。装回相机后")

    def test_someone_else_is_using_it(self):
        self.stuck, self.who = card.CardError("还有程序在用它"), "照片 开着卡上的文件"
        with self.assertRaisesRegex(card.CardError, "文件写好了，也核对过了，只是卡推不出来：照片 开着卡上的文件。关掉它.*选“弹出”以后再拔卡"):
            card.write(self.card)
        self.assertEqual((self.card / layout.PROGRAM_FILE).read_bytes(), b"new")

    def test_a_bad_copy(self):
        with mock.patch.object(windows, "read", lambda path: b"rotten"), self.assertRaisesRegex(card.CardError, "核对失败"):
            card.write(self.card)
        self.assertEqual(self.calls[-1], "eject")

    def test_the_old_program_is_open(self):
        """换上新的那一刻，杀毒软件常常正开着旧的：等它放开再换。一直不放的，说出是谁，旧的还在。"""
        real, held, waited = os.replace, [win_error(5), win_error(32)], []

        def replace(new, old):
            if held:
                raise held.pop()
            real(new, old)
        with mock.patch.object(os, "replace", replace), mock.patch.object(time, "sleep", waited.append):
            card.write(self.card, backup_first=False)
        self.assertEqual(((self.card / layout.PROGRAM_FILE).read_bytes(), len(waited)), (b"new", 2))
        (self.card / layout.PROGRAM_FILE).write_bytes(b"old")
        for self.who, part in (("照片 开着卡上的文件", "照片 开着卡上的文件。S5_MOD.BIN 没有换成，原来的还在。关掉它"), ("", "系统不允许。S5_MOD.BIN 没有换成，原来的还在。.*去掉“只读”")):
            with mock.patch.object(os, "replace", mock.Mock(side_effect=win_error(5))), mock.patch.object(time, "sleep"), self.assertRaisesRegex(card.CardError, f"写到最后一步停下了：{part}.*再运行一次同样的命令"):
                card.write(self.card, backup_first=False)
            self.assertEqual((self.card / layout.PROGRAM_FILE).read_bytes(), b"old")

    def test_wiping_while_someone_is_looking(self):
        """有人开着文件就一个都不删；只是杀毒、缩略图看一眼的，等它放开再删。"""
        for name in ("S5_MODS/a", "S5_MODS/b"):
            (self.card / name).parent.mkdir(exist_ok=True)
            (self.card / name).write_bytes(b"1")
        self.who = "照片 开着卡上的文件"
        with self.assertRaisesRegex(card.CardError, "照片 开着卡上的文件，没有清空，一个文件都没有删"):
            card.wipe(self.card)
        self.assertEqual(sorted(p.name for p in self.card.rglob("*") if p.is_file()), [layout.PROGRAM_FILE, "a", "b"])
        self.who, real, left, waited = "", os.unlink, [win_error(32), win_error(145), win_error(5)], []

        def unlink(path, *args, **kw):
            if str(path).endswith("a") and left:
                raise left.pop()
            real(path, *args, **kw)
        with mock.patch.object(os, "unlink", unlink), mock.patch.object(time, "sleep", waited.append):
            self.assertIn("已清空：删除 3 个文件", card.wipe(self.card)[0])
        self.assertEqual((list(self.card.iterdir()), len(waited)), ([], 3))
        (self.card / "S5_MOD.BIN").write_bytes(b"1")
        with mock.patch.object(Path, "unlink", mock.Mock(side_effect=win_error(1117, number=errno.EIO))), mock.patch.object(time, "sleep", waited.append), \
                self.assertRaisesRegex(card.CardError, "清空到一半停下了"):
            card.wipe(self.card)
        self.assertEqual(len(waited), 3, "别的错不用等")

        things = iter([[self.card / "DCIM"], [self.card / "DCIM"], [self.card / "DCIM"], []])       # 删掉了，还要列出来一小会儿
        with mock.patch.object(card, "_things", lambda volume: next(things)), mock.patch.object(card, "_accept"), mock.patch.object(time, "sleep", waited.append):
            (self.card / "DCIM").mkdir(exist_ok=True)
            self.assertIn("已清空", card.wipe(self.card)[0])
        self.assertEqual(len(waited), 4)
        (self.card / "x").write_bytes(b"1")
        with mock.patch.object(card, "_things", lambda volume: [self.card / "x"]), mock.patch.object(card, "_accept"), mock.patch.object(card, "_remove"), mock.patch.object(time, "sleep"), \
                self.assertRaisesRegex(card.CardError, "没有删干净，还剩 x。.*再运行一次同样的命令"):
            card.wipe(self.card)

class Commands(unittest.TestCase):
    def test_what_is_offered(self):
        """Windows 上不能用的命令不列出来；硬要用，就说为什么。"""
        with mock.patch.object(cli, "WINDOWS", True), mock.patch.object(cli, "PACKED", True):
            self.assertEqual(sorted(cli._offered()), ["card", "lut", "rescue"])
            for name, why in (("monitor", "只能在 Mac 上用"), ("install", "Windows 上还没有做好"), ("build", "要用源码运行")):
                err = io.StringIO()
                with redirect_stderr(err):
                    self.assertEqual(cli.command([name]), 1)
                self.assertIn(why, err.getvalue())
        with mock.patch.object(cli, "WINDOWS", True), mock.patch.object(cli, "PACKED", False):
            self.assertEqual(sorted(cli._offered()), ["build", "card", "docs", "lut", "rescue", "shots", "test"])
        with mock.patch.object(cli, "WINDOWS", False), mock.patch.object(cli, "PACKED", False):
            self.assertEqual(cli._offered(), cli.COMMANDS)

    def test_both_lists_of_packages_agree(self):
        """requirements-windows.txt 锁定到文件，版本要和 requirements.txt 里的一样。"""
        def pins(name): return {n.lower(): v for n, v in re.findall(r"(?m)^([\w-]+)==(\S+)", (card.ROOT / name).read_text(encoding="utf-8"))}
        both = pins("requirements-windows.txt")
        self.assertEqual(pins("requirements.txt"), {name: both.get(name) for name in pins("requirements.txt")})
        for name in ("requirements.txt", "requirements-windows.txt"):
            self.assertTrue((card.ROOT / name).read_bytes().startswith(b"# -*- coding: utf-8 -*-"), "旧一点的 pip 在中文 Windows 上要靠它才读得懂")

    def test_every_command_is_accounted_for(self):
        self.assertLessEqual(cli.MAC_ONLY | cli.NOT_YET | cli.FOR_SOURCE, set(cli.COMMANDS))


class Menu(unittest.TestCase):
    CARD = {"VolumeName": "LUMIX", "TotalSize": 32e9, "FilesystemType": "exfat", "Internal": True, "RemovableMediaOrExternalDevice": True}

    def run_menu(self, *answers, disks=None, files=(), command=None, things=()):
        """照次序回答每一问，返回（运行了哪些命令，屏幕上的话）。答完就当作关掉窗口。disks：盘符 → 系统怎么说它，或者读它时出的错。"""
        ran, out, left = [], io.StringIO(), iter(answers)
        disks = {"E:\\": self.CARD} if disks is None else disks

        def ask(question):
            out.write(question)
            try:
                return next(left)
            except StopIteration:
                raise EOFError from None

        def look(volume):
            said = disks.get(str(volume))
            if callable(said):
                said = said()
            if isinstance(said, Exception):
                raise said
            return {**said, "MountPoint": str(volume)} if said else {}
        with mock.patch.object(card, "system", windows), mock.patch.object(menu, "system", windows), mock.patch.object(windows, "mounted", lambda: [Path(d) for d in disks]), \
                mock.patch.object(windows, "look", look), mock.patch.object(card, "_things", lambda volume: [volume / name for name in things]), \
                mock.patch.object(cli, "command", command or (lambda argv: ran.append(argv) or 0)), mock.patch("builtins.input", ask), redirect_stdout(out), redirect_stderr(out):
            self.assertEqual(menu.run(files), 0)
        self.assertFalse(host.IN_MENU)
        return ran, out.getvalue()

    def test_writing_a_card(self):
        ran, said = self.run_menu("1", "", "", "0")
        self.assertEqual(ran, [["card", "E:\\"]])
        for part in ("E:  LUMIX，32 GB", "相机要先装过底座"):
            self.assertIn(part, said)
        self.assertEqual(self.run_menu("１", "", "", "０")[0], ran, "中文输入法打的全角数字")

    def test_changing_your_mind(self):
        self.assertEqual(self.run_menu("1", "n", "", "0")[0], [])
        self.assertEqual(self.run_menu("2", "", "", "0")[0], [], "没有拖文件进来")
        self.assertEqual(self.run_menu("1")[0], [], "关掉窗口")

    def test_two_cards(self):
        two = {"E:\\": self.CARD, "F:\\": self.CARD}
        for answer, wanted in (("f", [["card", "F:\\"]]), ("F:", [["card", "F:\\"]]), ("Ｆ：", [["card", "F:\\"]]), ("G", []), ("", [])):
            ran, said = self.run_menu("1", answer, "", "0", disks=two)
            self.assertEqual((ran, "没有 G: 这张卡" in said), (wanted, answer == "G"), answer)

    def test_files_dragged_in(self):
        """老一点的窗口一次只进来一个，接着再拖，两个就连在一起；写以前说出一共几个，少了看得出来。"""
        with tempfile.TemporaryDirectory() as t:
            bin = Path(t) / "S5___V29" / menu.FIRMWARE
            bin.parent.mkdir()
            bin.write_bytes(b"1")
            ran, said = self.run_menu("2", '"D:\\My LUT\\a b.cube" D:\\c.cube', "D:\\d.cubeE:\\我的　LUT\\e.cube", "", "", "", "3", str(bin.parent), "", "", "3", str(bin), "", "", "0")
            self.assertEqual(ran, [["lut", "D:\\My LUT\\a b.cube", "D:\\c.cube", "D:\\d.cube", "E:\\我的　LUT\\e.cube", "E:\\"], ["rescue", str(bin), "E:\\"], ["rescue", str(bin), "E:\\"]])
            self.assertIn("4 个 LUT：", said)
            (Path(t) / "我的 LUT").mkdir()
            for name in ("甲.cube", "乙.CUBE", "说明.txt"):
                (Path(t) / "我的 LUT" / name).write_bytes(b"")
            for folder in (f'"{t}/我的 LUT"', f"{t}/我的 LUT"):                      # 自己打的，忘了引号也认
                self.assertIn("2 个 LUT：", self.run_menu("2", folder, "", "n", "", "0")[1])
        ran, said = self.run_menu("3", "D:\\没有", "", "0")
        self.assertEqual((ran, "没有找到 D:\\没有。要拖的是松下官网下载" in said), ([], True))

    def test_files_dropped_on_the_icon(self):
        with tempfile.TemporaryDirectory() as t:
            for name, wanted in (("a.cube", "lut"), (menu.FIRMWARE, "rescue")):
                file = Path(t) / name
                file.write_bytes(b"1")
                self.assertEqual(self.run_menu("", "", "0", files=[str(file)])[0], [[wanted, str(file), "E:\\"]])
            file, looks = str(Path(t) / "a.cube"), itertools.count()
            ran, said = self.run_menu("", "0", disks={}, files=[file])
            self.assertEqual((ran, "没有找到能写的" in said), ([], True))
            ran, said = self.run_menu("2", "", "", "", "0", disks={"E:\\": lambda: self.CARD if next(looks) else {}}, files=[file])
            self.assertEqual(ran, [["lut", file, "E:\\"]], "先选了 2 才想起来插卡，拖来的文件还在")
            ran, said = self.run_menu("n", "", "0", files=[file])
            self.assertEqual((ran, said.count("写到 E:")), ([], 1), "说了不写，就不再追着问")
            looks = itertools.count()
            ran, said = self.run_menu("1", "", "", "", "", "0", disks={"E:\\": lambda: self.CARD if next(looks) else {}}, files=[file])
            self.assertEqual(ran, [["card", "E:\\"], ["lut", file, "E:\\"]], "先写了程序，拖来的 LUT 接着写")

    def test_what_was_dropped(self):
        """看是什么，不只看后缀：S5_MOD.BIN 当成了松下的固件，就会叫人去白下载一次。要写的是什么，问的时候就说出来。"""
        with tempfile.TemporaryDirectory() as t:
            def file(name):
                (Path(t) / name).parent.mkdir(exist_ok=True)
                (Path(t) / name).write_bytes(b"1")
                return str(Path(t) / name)
            firmware, cube, empty = file("S5___V29/S5___V29.bin"), file("LUT/a.cube"), str(Path(file("空/说明.txt")).parent)
            for dropped, wanted, question in ((firmware, "rescue", "做救砖卡。写到 E:"), (str(Path(firmware).parent), "rescue", "做救砖卡。写到 E:"), (file("s5___v29 (1).bin"), "rescue", "做救砖卡。写到 E:"),
                                              (str(Path(cube).parent), "lut", "1 个 LUT：a。写到 E:")):
                ran, said = self.run_menu("", "", "0", files=[dropped])
                self.assertEqual([r[0] for r in ran], [wanted], dropped)
                self.assertIn(question, said)
            ran, said = self.run_menu("f", "", "0", files=[cube], disks={"E:\\": self.CARD, "F:\\": self.CARD})
            self.assertEqual((ran, said[:said.index("写到哪一张")].count("现在插着的卡")), ([["lut", cube, "F:\\"]], 1))
            for dropped, ours in (([file("S5_MOD.BIN")], True), ([file("S5X.TXT"), file("S5_MOD.BIN")], True), ([cube, file("S5_MOD.BIN")], True), ([cube, firmware], False), ([file("a.zip")], False)):
                ran, said = self.run_menu("0", files=dropped)
                self.assertEqual((ran, "没有用上" in said, "直接拷到卡的根目录" in said, "写到" in said), ([], True, ours, False), dropped)
            ran, said = self.run_menu("", "0", files=[empty])
            self.assertEqual((ran, "里面没有 .cube 文件" in said, "写到" in said), ([], True, False))

    def test_why_a_card_is_not_offered(self):
        """卡明明插着，不能只说没有找到。电脑自己的硬盘不提。"""
        inside = {**self.CARD, "RemovableMediaOrExternalDevice": False, "FilesystemType": "NTFS"}
        for disk, part in (({**self.CARD, "FilesystemType": "NTFS"}, "的格式是 NTFS"), (card.CardError("读不了 E:。再运行一次同样的命令。"), "读不了 E:")):
            ran, said = self.run_menu("1", "", "0", disks={"C:\\": inside, "E:\\": disk})
            self.assertEqual(ran, [])
            for each in (part, "没有找到能写的", "刚推出过的，要拔下来重新插一次", "没有能写的卡，什么也没有写"):
                self.assertIn(each, said)
            self.assertNotIn("C:", said)
            self.assertNotIn("命令", said)
        said = self.run_menu("0", things=["账本.xlsx"])[1]
        self.assertIn("上没有 DCIM 文件夹，却有别的文件：账本.xlsx", said)
        for typed in ("--wipe", "卡名写错", "命令"):
            self.assertNotIn(typed, said)
        self.assertNotIn("NTFS", self.run_menu("0", disks={"E:\\": self.CARD, "F:\\": {**self.CARD, "FilesystemType": "NTFS"}})[1], "有能写的，就不啰嗦别的盘")

    def test_the_card_goes_bad_meanwhile(self):
        """列出来以后、写以前，卡读不出来了，或者拔掉了：说出来，回到开头，不能连窗口一起没了。"""
        for later, part in ((card.CardError("读不了 E:。再运行一次同样的命令。"), "没有找到能写的。[^\n]*\n  读不了 E:。再来一次。\n什么也没有写。"), ({}, "没有找到能写的。[^\n]*\n什么也没有写。")):
            looks = itertools.count()
            ran, said = self.run_menu("1", "", "0", disks={"E:\\": lambda: later if next(looks) else self.CARD})
            self.assertEqual(ran, [])
            self.assertRegex(said, part)

    def test_a_card_put_in_after_the_list(self):
        """列出来以后才插上的也要认；几张一起插上的，问以前先说出哪个盘符是哪一张。"""
        for disks, answers, wanted in (("E", ("1", ""), "E:\\"), ("EF", ("1", "f"), "F:\\")):
            looks = itertools.count()
            ran, said = self.run_menu(*answers, "", "0", disks={f"{d}:\\": lambda: self.CARD if next(looks) >= len(disks) else {} for d in disks})
            self.assertEqual(ran, [["card", wanted]])
            self.assertNotIn("没有能写的卡", said)
            for d in disks:
                self.assertLess(said.index(f"{d}:  LUMIX"), said.index("？"))

    def test_our_own_mistake(self):
        """程序自己出错，窗口也要留住，不然一闪就没了，什么也看不到。"""
        _, said = self.run_menu("1", "", "", "0", command=mock.Mock(side_effect=ValueError("糟糕")))
        self.assertRegex(said, "ValueError: 糟糕\n没有完成：程序自己出错了")
        self.assertEqual(said.count("输入数字，按回车"), 2, "回到了开头")

    def test_no_command_line_words(self):
        """双击进来的人没有敲过命令。"""
        def moved(argv):                                    # 换算 LUT 的那几秒里，卡换了个卡槽
            try:
                card.ready(Path("Q:\\"))
            except card.CardError as e:
                print(f"没有完成：{e}")
        self.assertRegex(self.run_menu("1", "", "", "0", command=moved)[1], "没有完成：没有找到 Q:.*现在挂着的卡是 E:，再来一次，写到它上面。\n")

        def command(argv):
            print(f"没有完成：某处。再运行一次同样的命令。所以先{host.way_to_write()} 给它写上程序。")
            return 1
        _, said = self.run_menu("1", "", "", "0", command=command)
        self.assertIn("没有完成：某处。再来一次。所以先在菜单里选 1 给它写上程序。", said)


# ---- 真的写卡 ----

def diskpart(*lines: str) -> str:
    script = Path(DISKS) / "diskpart.txt"
    script.write_text("\n".join(lines) + "\n", encoding="ascii")
    r = subprocess.run(["diskpart", "/s", str(script)], capture_output=True, text=True, errors="replace")
    if r.returncode:
        raise RuntimeError(f"diskpart {lines}：{r.stdout}")
    return r.stdout


class VirtualCard(unittest.TestCase):
    """用虚拟磁盘当存储卡。弹出以后重新接上，就能看到卡上到底写了什么。"""
    numbers, letter = itertools.count(1), "R"

    @classmethod
    def setUpClass(cls):
        cls.turn = open(Path(DISKS) / ".lock", "w")         # ./s5 test 会几组一起跑，盘符只有一个
        cls.addClassCleanup(cls.turn.close)
        windows.lock(cls.turn, wait=True)

    def setUp(self):
        self.vhd = None
        folder = tempfile.TemporaryDirectory(dir=DISKS, ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.backup = Path(folder.name) / "backup"
        patched = mock.patch.object(card, "BACKUP_ROOT", self.backup)
        patched.start()
        self.addCleanup(patched.stop)

    def new(self, system="fat32", size=64, files=()) -> Path:
        """插上一张新的卡。"""
        self.vhd = Path(DISKS) / f"card{os.getpid()}-{next(self.numbers)}.vhd"
        diskpart(f'create vdisk file="{self.vhd}" maximum={size} type=expandable', f'select vdisk file="{self.vhd}"', "attach vdisk", "create partition primary",
                 f"format fs={system} label=LUMIX quick", f"assign letter={self.letter}")
        self.addCleanup(self.pull)
        root = Path(f"{self.letter}:\\")
        for name, data in dict(files or {"DCIM/100_PANA/P1000001.JPG": b"photo", layout.PROGRAM_FILE: b"old", layout.SETTINGS_FILE: b"a = 1\nend\n"}).items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(data)
        return root

    def pull(self):
        try:
            diskpart(f'select vdisk file="{self.vhd}"', "detach vdisk")
        except RuntimeError:                                # 已经弹出了
            pass

    def back(self, *how) -> dict:
        """拔下来重新插上，看卡上真正有什么。"""
        self.pull()
        diskpart(f'select vdisk file="{self.vhd}"', " ".join(("attach vdisk", *how)))
        root = Path(f"{self.letter}:\\")
        for _ in range(50):
            if root.is_dir():
                break
            time.sleep(0.1)
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file() and "System Volume Information" not in p.parts}

    @contextmanager
    def someone_opens(self, name: str):
        """另一个程序开着卡上的这个文件。"""
        code = f"import time; f = open(r'{self.letter}:/{name}', 'rb'); print('ok', flush=True); time.sleep(120)"
        with subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True) as other:
            try:
                self.assertEqual(other.stdout.readline().strip(), "ok")
                yield other
            finally:
                other.kill()

    def refused(self, what, *args) -> str:
        with self.assertRaises(card.CardError) as e:
            what(*args)
        self.assertFalse([word for word in MAC_WORDS if word in str(e.exception)], str(e.exception))
        return str(e.exception)


NEEDS = "要在 Windows 上用管理员身份运行，并用 S5_DISKS 指定放虚拟磁盘的文件夹"


@unittest.skipUnless(ON_WINDOWS and DISKS, NEEDS)
class RealDisk(VirtualCard):
    """真的 FAT32 和 exFAT 卷。"""
    def test_writing(self):
        program = (card.ROOT / "build/card" / layout.PROGRAM_FILE).read_bytes()
        for system, name in (("fat32", "FAT32"), ("exfat", "exFAT")):
            with self.subTest(system):
                volume = self.new(system)
                self.assertEqual({k: windows.look(volume)[k] for k in ("VolumeName", "RemovableMediaOrExternalDevice", "WritableVolume")},
                                 {"VolumeName": "LUMIX", "RemovableMediaOrExternalDevice": True, "WritableVolume": True})
                self.assertIn(str(volume), card._mounted_cards())
                said = "\n".join(card.write(volume))
                self.assertIn(f"卡：LUMIX，{name}，0 GB", said)
                self.assertIn("卡已推出。装回相机后", said)
                self.assertEqual(self.back(), {"DCIM/100_PANA/P1000001.JPG": b"photo", layout.PROGRAM_FILE: program, layout.SETTINGS_FILE: b"a = 1\nend\n"})
                folder = max(self.backup.iterdir())
                self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, {layout.PROGRAM_FILE: b"old", layout.SETTINGS_FILE: b"a = 1\nend\n"})
                self.pull()

    def test_luts_and_the_rescue_card(self):
        data, _ = card.convert_luts([lut.BUILTIN / "fuji-eterna.cube"])
        card.write_luts(self.new(), data)
        self.assertEqual(self.back()[layout.LUT_FILE], data)
        self.pull()
        official = card.ROOT / "vendor/S5___V29.bin"
        self.assertRegex(rescue.write_rescue_card(self.new(size=300), official)[-1], "^救砖卡已推出。")
        self.assertEqual(self.back()[card.RESCUE_FILE], official.read_bytes())

    def test_wiping(self):
        volume = self.new(files={"S5_MODS/a.S5P": b"1", layout.PROGRAM_FILE: b"old", "DCIM/100_PANA/._x": b"1"})
        self.assertIn("已清空：删除 3 个文件", card.wipe(volume)[0])
        self.pull()
        self.assertIn("没有清空，一个文件都没有删", self.refused(card.wipe, self.new()))
        self.pull()
        volume = self.new(files={"S5_MODS/a.S5P": b"1", layout.PROGRAM_FILE: b"old"})
        with self.someone_opens("S5_MODS/a.S5P"):
            self.assertRegex(self.refused(card.wipe, volume), "[Pp]ython.* 开着卡上的文件，没有清空，一个文件都没有删")
        self.assertEqual(self.back(), {"S5_MODS/a.S5P": b"1", layout.PROGRAM_FILE: b"old"})

    def test_every_length_is_read_whole(self):
        """绕过缓存读，长度不是整扇区的也不能多、不能少。"""
        volume = self.new()
        for size in (0, 1, 511, 512, 513, 4096, (1 << 20) - 1, 1 << 20, (1 << 20) + 1, 3_000_000):
            data = bytes(i * 7 & 255 for i in range(256)) * (size // 256 + 1)
            (volume / "x.bin").write_bytes(data[:size])
            self.assertEqual(windows.read(volume / "x.bin"), data[:size], size)

    def test_a_protected_card(self):
        self.new()
        self.back("readonly")
        text = self.refused(card.write, Path(f"{self.letter}:\\"))
        self.assertRegex(text, "只读的，什么也没有写|写保护")
        self.assertIn("锁定开关", text)
        with self.assertRaises(OSError) as e:
            open(f"{self.letter}:\\new.txt", "wb")
        self.assertEqual(windows.why(e.exception)[0], "卡是写保护的")

    def test_the_old_program_is_read_only(self):
        """不替用户去掉只读：说清楚是哪一回事，旧的还在。"""
        for system in ("fat32", "exfat"):
            with self.subTest(system):
                volume = self.new(system)
                (volume / layout.PROGRAM_FILE).chmod(0o444)
                text = self.refused(card.write, volume)
                self.assertRegex(text, "写到最后一步停下了：系统不允许。S5_MOD.BIN 没有换成，原来的还在。.*去掉“只读”")
                self.assertEqual({n: d for n, d in self.back().items() if n.startswith("S5_MOD")}, {layout.PROGRAM_FILE: b"old"})
                self.pull()

    def test_the_old_program_is_open(self):
        """一直开着的，说出是谁，旧的还在；等着的时候放开了，就接着换。"""
        volume, real, waited = self.new(), time.sleep, []
        with self.someone_opens(layout.PROGRAM_FILE):
            self.assertRegex(self.refused(card.write, volume), "写到最后一步停下了：.*[Pp]ython.* 开着卡上的文件。S5_MOD.BIN 没有换成，原来的还在")
        self.assertEqual(self.back()[layout.PROGRAM_FILE], b"old")
        with self.someone_opens(layout.PROGRAM_FILE) as other:
            def let_go(wait):
                waited.append(wait)
                other.kill()
                other.wait()
                real(wait)
            with mock.patch.object(time, "sleep", let_go):
                card.write(volume)
        self.assertEqual(waited[0], card.PATIENCE[0], "换的时候没有等过，这一项就没有测到")
        self.assertEqual(self.back()[layout.PROGRAM_FILE], (card.ROOT / "build/card" / layout.PROGRAM_FILE).read_bytes())

    def test_no_room(self):
        volume = self.new(files={"DCIM/a.JPG": b"1", "S5_MODS/big": bytes(50_000_000)})
        with mock.patch.object(rescue, "verify_official", lambda path, *_: bytes(30_000_000)):
            self.assertIn("空间不够", self.refused(rescue.write_rescue_card, volume, Path("x")))

    def test_someone_has_a_file_open(self):
        """照样写、照样核对，只是弹不出来，说出是谁。"""
        volume = self.new()
        with self.someone_opens("DCIM/100_PANA/P1000001.JPG"):
            text = self.refused(card.write, volume)
        self.assertRegex(text, "文件写好了，也核对过了，只是卡推不出来：.*[Pp]ython.* 开着卡上的文件")
        self.assertEqual(self.back()[layout.PROGRAM_FILE], (card.ROOT / "build/card" / layout.PROGRAM_FILE).read_bytes())

    def test_things_that_are_not_a_card(self):
        self.assertRegex(self.refused(card.write, Path(os.environ["SystemDrive"] + "\\")), "内置磁盘|格式是 NTFS")
        self.assertIn("没有找到", self.refused(card.write, Path("Q:\\")))
        self.assertIn("只写到盘符为止，例如 C:", self.refused(card.write, Path("C:\\Windows")))
        self.assertIn("格式是 NTFS", self.refused(card.write, self.new("ntfs")))
        self.pull()
        self.assertIn("没有 DCIM 文件夹，却有别的文件：账单.xlsx", self.refused(card.write, self.new(files={"账单.xlsx": b"1"})))

    def test_the_card_is_pulled_half_way(self):
        volume = self.new()
        real = card._store
        with mock.patch.object(card, "_store", lambda *a: (real(*a), self.pull())):
            self.assertRegex(self.refused(card.write, volume), "已经写进卡里.*重新插一次")


@unittest.skipUnless(ON_WINDOWS and DISKS and EXE, f"{NEEDS}，用 S5_EXE 指定 s5.exe")
class Packed(VirtualCard):
    """打包好的 s5.exe，像用户那样运行。"""
    def s5(self, *args, code=0) -> str:
        r = subprocess.run([EXE, *map(str, args)], capture_output=True, encoding="utf-8", input="", timeout=300, env={**os.environ, "LOCALAPPDATA": str(self.backup.parent)})
        said = r.stdout + r.stderr
        self.assertEqual(r.returncode, code, said)
        self.assertFalse([word for word in (*MAC_WORDS, "Traceback") if word in said], said)
        return said

    def test_writing(self):
        built = json.loads((card.ROOT / "build/build.json").read_text(encoding="utf-8"))
        self.new()
        said = self.s5("card", f"{self.letter}:")
        for part in (built["build"], built["sha256"], "已写入并核对 S5_MOD.BIN", "备份位置：%LOCALAPPDATA%\\S5 Enhanced\\card-backup\\", "卡已推出"):
            self.assertIn(part, said)
        self.assertEqual(self.back()[layout.PROGRAM_FILE], (card.ROOT / "build/card" / layout.PROGRAM_FILE).read_bytes())

    def test_luts(self):
        self.new()
        folder = self.backup.parent / "我的 LUT"
        folder.mkdir()
        (folder / "Soft Look.cube").write_bytes((lut.BUILTIN / "fuji-eterna.cube").read_bytes())
        self.assertIn("卡上 1  Soft Look  ←  Soft Look.cube", self.s5("lut", folder, f"{self.letter}:"))
        self.assertEqual(self.back()[layout.LUT_FILE], card.convert_luts([folder])[0])

    def test_a_rescue_card(self):
        self.new(size=300)
        self.s5("rescue", card.ROOT / "vendor/S5___V29.bin", f"{self.letter}:")
        self.assertEqual(self.back()[card.RESCUE_FILE], (card.ROOT / "vendor/S5___V29.bin").read_bytes())

    def test_what_goes_wrong(self):
        self.assertIn("没有找到 Q:", self.s5("card", "Q:", code=1))
        self.assertIn("从松下官网的 DC-S5 固件页下载", self.s5("rescue", __file__, "Q:", code=1))
        self.assertIn("Windows 上还没有做好", self.s5("cam", code=1))
        self.assertEqual([line.split()[0] for line in self.s5(code=2).splitlines()[2:]], ["card", "lut", "rescue"])

    def test_nothing_of_panasonic_is_inside(self):
        """包里除了 Python 的东西，只有编好的程序、它的版本、字宽和内置的 LUT。"""
        from PyInstaller.archive.readers import pkg_archive_contents
        inside = {name.replace("\\", "/") for name in pkg_archive_contents(EXE, recursive=False)}
        ours = {name for name in inside if "/" in name and (card.ROOT / name.split("/")[0]).is_dir()}         # 仓库里也有这个文件夹的
        self.assertEqual({name for name in ours if not name.startswith("luts/")}, {"build/card/S5_MOD.BIN", "build/build.json", "firmware/ui/glyphs.bin", "firmware/features/luts.bin"}, sorted(inside))
        self.assertEqual({name for name in ours if name.startswith("luts/")}, {f"luts/{p.name}" for p in lut.BUILTIN.iterdir()})
        self.assertLess(Path(EXE).stat().st_size, 40e6)


@unittest.skipUnless(ON_WINDOWS, "只有 Windows 上才有")
class System(unittest.TestCase):
    def test_no_box_that_asks_for_a_disk(self):
        """读卡器里没有卡时，Windows 会弹一个框叫人插入磁盘，程序就停在那里等。要在第一次碰卡以前关掉它，所以一载入就关。"""
        code = "import ctypes, tools.host; print(ctypes.windll.kernel32.GetErrorMode() & 1)"
        said = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=card.ROOT, creationflags=subprocess.CREATE_DEFAULT_ERROR_MODE)
        self.assertEqual(said.stdout.strip(), "1", said.stderr)

    def test_a_lock_is_for_one_at_a_time(self):
        with tempfile.TemporaryDirectory() as t, open(Path(t) / ".lock", "w") as a, open(Path(t) / ".lock", "w") as b:
            self.assertTrue(windows.lock(a, wait=False))
            self.assertFalse(windows.lock(b, wait=False))


if __name__ == "__main__":
    unittest.main()
