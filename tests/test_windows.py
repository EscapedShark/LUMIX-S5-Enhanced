"""Windows 上的写卡：认卡的判断、说的话、双击 exe 时的菜单，在哪种电脑上都能测；真的写卡只在 Windows 上测，用虚拟磁盘当存储卡。

真的写卡要管理员身份（建虚拟磁盘用），还要用环境变量 S5_DISKS 指定一个放虚拟磁盘的文件夹；S5_EXE 指定打包好的 s5.exe，也走一遍。
"""
import errno
import io
import itertools
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tools import card, cli, layout, lut, menu, rescue, windows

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
        for text in ("E:", "e:", "E:\\", "e:/", "E:\\\\"):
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

    def test_no_card(self):
        for kind in (windows.UNKNOWN, windows.NO_ROOT):
            self.assertEqual(self.look(kind), {})
        for code in (21, 3, 1167):                          # 读卡器在，里面没有卡；刚拔掉
            self.assertEqual(self.look(about=win_error(code)), {}, code)

    def test_a_card_that_cannot_be_read(self):
        self.assertEqual(self.look(about=win_error(1005))["FilesystemType"], "认不出来的")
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
            for about, writable, code in ((None, True, 5), (None, False, 19), (win_error(21), True, 21)):
                with mock.patch.object(windows, "_about", mock.Mock(side_effect=about)), mock.patch.object(windows, "_writable", lambda letter: writable):
                    self.assertEqual(windows._code(PermissionError(errno.EACCES, "Permission denied", name)), code)
        self.assertEqual(windows.why(win_error(19))[0], "卡是写保护的")
        self.assertIsNone(windows.why(OSError(errno.EIO, "x")), "说不准的，由 card.py 说“可能是卡松了”")

    def test_where_the_backup_is(self):
        """不写出用户名，粘贴到资源管理器的地址栏就能打开。"""
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(os.environ, {"LOCALAPPDATA": t}):
            self.assertEqual(windows.shown(Path(t) / "S5 Enhanced"), "%LOCALAPPDATA%\\S5 Enhanced")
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

    def test_every_command_is_accounted_for(self):
        self.assertLessEqual(cli.MAC_ONLY | cli.NOT_YET | cli.FOR_SOURCE, set(cli.COMMANDS))


class Menu(unittest.TestCase):
    def run_menu(self, *answers, cards=("E:\\",)):
        """照次序回答每一问，返回（运行了哪些命令，屏幕上的话）。答完就当作关掉窗口。"""
        ran, out, left = [], io.StringIO(), iter(answers)

        def ask(question):
            out.write(question)
            try:
                return next(left)
            except StopIteration:
                raise EOFError from None
        info = {"VolumeName": "LUMIX", "TotalSize": 32e9}
        with mock.patch.object(menu, "_cards", lambda: [Path(c) for c in cards]), mock.patch.object(menu, "system", windows), mock.patch.object(windows, "look", lambda volume: info), \
                mock.patch.object(cli, "command", lambda argv: ran.append(argv) or 0), mock.patch("builtins.input", ask), redirect_stdout(out):
            self.assertEqual(menu.run(), 0)
        return ran, out.getvalue()

    def test_writing_a_card(self):
        ran, said = self.run_menu("1", "", "", "0")
        self.assertEqual(ran, [["card", "E:\\"]])
        self.assertIn("E:  LUMIX，32 GB", said)

    def test_changing_your_mind(self):
        self.assertEqual(self.run_menu("1", "n", "", "0")[0], [])
        self.assertEqual(self.run_menu("2", "", "", "0")[0], [], "没有拖文件进来")
        self.assertEqual(self.run_menu("1")[0], [], "关掉窗口")

    def test_two_cards(self):
        for answer, wanted in (("f", [["card", "F:\\"]]), ("F:", [["card", "F:\\"]]), ("G", []), ("", [])):
            self.assertEqual(self.run_menu("1", answer, "", "0", cards=("E:\\", "F:\\"))[0], wanted, answer)

    def test_files_dragged_in(self):
        ran, _ = self.run_menu("2", '"D:\\My LUT\\a b.cube" D:\\c.cube', "", "", "3", "D:\\S5___V29.bin", "", "", "0")
        self.assertEqual(ran, [["lut", "D:\\My LUT\\a b.cube", "D:\\c.cube", "E:\\"], ["rescue", "D:\\S5___V29.bin", "E:\\"]])

    def test_no_card_yet(self):
        ran, said = self.run_menu("1", "", "0", cards=())
        self.assertEqual(ran, [])
        self.assertIn("没有找到。把相机的卡插进读卡器", said)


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

    def test_no_room(self):
        volume = self.new(files={"DCIM/a.JPG": b"1", "S5_MODS/big": bytes(50_000_000)})
        with mock.patch.object(rescue, "verify_official", lambda path, *_: bytes(30_000_000)):
            self.assertIn("空间不够", self.refused(rescue.write_rescue_card, volume, Path("x")))

    def test_someone_has_a_file_open(self):
        """照样写、照样核对，只是弹不出来，说出是谁。"""
        volume = self.new()
        code = f"import sys, time; f = open(r'{self.letter}:\\DCIM\\100_PANA\\P1000001.JPG', 'rb'); print('ok', flush=True); time.sleep(120)"
        with subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True) as other:
            try:
                self.assertEqual(other.stdout.readline().strip(), "ok")
                text = self.refused(card.write, volume)
            finally:
                other.kill()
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
        r = subprocess.run([EXE, *map(str, args)], capture_output=True, encoding="utf-8", stdin=subprocess.DEVNULL, timeout=300, env={**os.environ, "LOCALAPPDATA": str(self.backup.parent)})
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
        from PyInstaller.archive.readers import CArchiveReader
        inside = {name.replace("\\", "/") for name, (*_, kind) in CArchiveReader(EXE).toc.items() if kind == "x"}
        ours = {name for name in inside if not name.startswith(("capstone/", "PIL/", "base_library", "pillow-", "capstone-", "luts/"))}
        self.assertEqual(ours, {"build/card/S5_MOD.BIN", "build/build.json", "firmware/ui/glyphs.bin", "firmware/features/luts.bin"})
        self.assertLess(Path(EXE).stat().st_size, 40e6)


@unittest.skipUnless(ON_WINDOWS, "只有 Windows 上才是这一种锁")
class Lock(unittest.TestCase):
    def test_only_one_at_a_time(self):
        with tempfile.TemporaryDirectory() as t, open(Path(t) / ".lock", "w") as a, open(Path(t) / ".lock", "w") as b:
            self.assertTrue(windows.lock(a, wait=False))
            self.assertFalse(windows.lock(b, wait=False))


if __name__ == "__main__":
    unittest.main()
