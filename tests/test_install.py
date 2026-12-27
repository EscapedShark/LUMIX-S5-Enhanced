"""首次安装：短帧协议、状态判断、解锁和安装卡。"""
import hashlib
import json
import io
import plistlib
import struct
import tempfile
import unittest
import zlib
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_THUMB, Uc
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_SP, UC_CPU_ARM_CORTEX_A15

from tests.camera import PowerCut
from tests.test_tether import S5
from tools import base, card, cli, install, mac, rescue, service, stock


def base_identity(variant=2, abi=4, version=0x010101, loader_size=0x870,
                  loader_crc=0x280DA92F, caps=0xF) -> bytes:
    head = struct.pack("<8I", 0x56423553, abi, version, variant, caps,
                       loader_size, loader_crc, 0) + b"AIO-v1.1.1-BETA".ljust(24, b"\0")
    return head + struct.pack("<2I", zlib.crc32(head) & 0xFFFFFFFF, 0)


def mounted_at(volume: Path) -> bytes:
    """diskutil info 的回答。"""
    return plistlib.dumps({"MountPoint": str(volume)})


def put_words(memory, address, raw):
    for offset in range(0, len(raw), 2):
        memory[address + offset] = int.from_bytes(raw[offset:offset + 2], "little")


class FakeLink:
    """足够 install.py 使用的内存相机。写操作也记录在这里，便于检查顺序和次数。"""

    def __init__(self):
        self.memory = {
            0x868C704A: 0x8B40,
            0x866924F2: 0x4A4D,
            service.MENU_INSTRUCTION_ADDR: 0x2102,
            service.ADDR_SIG_BYPASS: 0,
            service.ADDR_VER_SKIP: 0,
            service.ADDR_MENU_STATE: 0x0002,
            0x870F8000: 0xFFFF,
        }
        for address in service.VER_FIELDS:
            self.memory[address] = 0x0290
        for _name, address, mask, _target, _label in service.USB_LOCK_GATES:
            self.memory[address] = mask
        self.memory[service.CABLE_ADDR] = 0x8127         # 真机插着线时读到的
        self.writes = []
        self.stuck = set()

    def read16(self, address):
        return self.memory.get(address, 0)

    def read_identify_ascii(self):
        return "MC801"

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def write_u16_rmw(self, address, mask, target):
        if address not in service.WRITABLE_ADDRESSES:
            raise service.CameraError("测试里也不允许写白名单外的地址")
        old = self.read16(address)
        value = (old & (~mask & 0xFFFF)) | (target & mask)
        if old != value:
            self.writes.append((address, value))
            if address not in self.stuck:
                self.memory[address] = value
        readback = self.read16(address)
        if (readback & mask) != (value & mask):
            raise service.CameraError("回读不符")
        return old, readback


class Frames(unittest.TestCase):
    class Transport(service.Link):
        def __init__(self, answer):
            self.controls = []
            self.sent = []
            self.incoming = [b"\x08" + bytes(63), answer.ljust(64, b"\0")]

        def _control(self, index):
            self.controls.append(index)

        def _bulk(self, endpoint, data, size):
            if endpoint == service.EP_OUT:
                self.sent.append(bytes(data))
                return bytes(data)
            return self.incoming.pop(0)

    def test_short_frames_have_the_verified_layout(self):
        read = service.build_0x9b(0x8631801A)
        self.assertEqual(len(read), 16)
        self.assertEqual(read[:8], bytes.fromhex("0800ff9b1a803186"))
        self.assertEqual(read[14], sum(read[1:14]) & 255)
        self.assertEqual(read[15], 0)
        write = service.build_0x9c(0x8631801A, 1)
        self.assertEqual(len(write), 16)
        self.assertEqual(write[:10], bytes.fromhex("0800ff9c1a8031860100"))
        self.assertEqual(write[14], sum(write[1:14]) & 255)
        identify = service.build_0x38(0x3F80)
        self.assertEqual(identify.hex(), "0800ff38803f20000000000000001600")

    def test_short_frames_reject_bad_inputs(self):
        for address in (0x8631801B, -2):
            self.assertRaises(ValueError, service.build_0x9b, address)
        self.assertRaises(ValueError, service.build_0x9c, 0x8631801A, 0x10000)
        good = bytearray(service.build_0x9b(0x8631801A))
        good[14] ^= 1
        self.assertRaises(service.CameraError, service.check_reply, service.build_0x9b(0x8631801A), good)
        self.assertRaises(service.CameraError, service.check_reply, service.build_0x9b(0x8631801A), b"\0" * 15)

    def test_read16_uses_the_service_handshake_and_parses_the_value(self):
        reply = bytearray(16)
        reply[:4] = b"\x08\x00\xff\x36"
        struct.pack_into("<H", reply, 4, 0x8B40)
        reply[14] = sum(reply[1:14]) & 255
        transport = self.Transport(bytes(reply))
        self.assertEqual(transport.read16(0x868C704A), 0x8B40)
        self.assertEqual(transport.controls, [0, 1, 1])
        self.assertEqual(transport.sent, [service.build_0x9b(0x868C704A)])
        with self.assertRaises(service.CameraError):
            transport.exchange(service.build_0x9c(0x8631801A, 1))
        self.assertEqual(len(transport.sent), 1)

    def test_write_method_still_refuses_unknown_addresses(self):
        with self.assertRaises(service.CameraError):
            service.Link.write_u16_rmw(FakeLink(), 0x12345678, 0xFFFF, 0)

    def test_write_addresses_are_the_fixed_allowlist(self):
        expected = {*service.VER_FIELDS, service.ADDR_SIG_BYPASS, service.ADDR_VER_SKIP,
                    service.ADDR_MENU_STATE, service.ADDR_MENU_INSN,
                    *(item[1] for item in service.USB_LOCK_GATES)}
        self.assertEqual(service.WRITABLE_ADDRESSES, expected)
        self.assertEqual(len(expected), 12)
        self.assertNotIn(service.CABLE_ADDR, expected)
        cli = (Path(__file__).resolve().parent.parent / "tools/cli.py").read_text(encoding="utf-8")
        self.assertNotIn("write_u16_rmw", cli)


class BaseIdentity(unittest.TestCase):
    def test_known_base_is_compatible(self):
        status = install.parse_base_identity(base_identity())
        self.assertEqual(status.kind, "compatible")
        self.assertEqual((status.abi, status.variant, status.version), (4, 2, "1.1.1"))

    def test_only_known_loader_and_variants_are_compatible(self):
        self.assertEqual(install.parse_base_identity(base_identity(variant=1)).kind, "compatible")
        bad_crc = bytearray(base_identity())
        bad_crc[56] ^= 1
        for raw in (base_identity(variant=3), base_identity(abi=3),
                    base_identity(loader_size=0x871), base_identity(loader_crc=1),
                    base_identity(caps=7), bytes(bad_crc)):
            self.assertEqual(install.parse_base_identity(raw).kind, "unknown")

    def test_a_stock_camera_and_an_unknown_base_are_distinct(self):
        stock = FakeLink()
        self.assertEqual(install.inspect(stock).base.kind, "stock")
        unknown = FakeLink()
        unknown.memory[0x870F8000] = 0xE92D
        self.assertEqual(install.inspect(unknown).base.kind, "unknown")
        compatible = FakeLink()
        compatible.memory[0x870F8000] = 0xE92D
        put_words(compatible.memory, 0x870FBFC0, base_identity())
        self.assertEqual(install.inspect(compatible).base.kind, "compatible")

    def test_the_built_base_matches_the_recognition_constants(self):
        image = Path(__file__).resolve().parent.parent / "build/base/03_program.bin"
        if not image.is_file():
            self.skipTest("先运行 ./s5 test 准备底座")
        raw = image.read_bytes()[0x070FBFC0 - 0x06280000:0x070FBFC0 - 0x06280000 + 64]
        status = install.parse_base_identity(raw)
        self.assertEqual(status.kind, "compatible")
        self.assertEqual((status.abi, status.variant, status.version), (4, 2, "1.1.1"))


class Unlock(unittest.TestCase):
    def test_inspection_is_read_only(self):
        link = FakeLink()
        check = install.inspect(link)
        self.assertTrue(check.anchors_ok)
        self.assertFalse(check.unlocked)
        self.assertEqual(check.base.kind, "stock")
        self.assertEqual(link.writes, [])

    def test_unlock_writes_only_the_known_addresses_and_verifies(self):
        link = FakeLink()
        lines = install.unlock(link)
        after = install.inspect(link)
        self.assertTrue(after.unlocked)
        self.assertTrue(after.anchors_ok)
        self.assertEqual(after.base.kind, "stock")
        self.assertEqual({address for address, _ in link.writes}, service.WRITABLE_ADDRESSES)
        self.assertTrue(all(address in service.WRITABLE_ADDRESSES for address, _ in link.writes))
        self.assertIn("解锁已回读确认", lines[-1])
        count = len(link.writes)
        again = install.unlock(link)
        self.assertIn("已经处于解锁状态", again[0])
        self.assertEqual(len(link.writes), count)

    def test_masked_writes_keep_the_neighbouring_bits(self):
        link = FakeLink()
        link.memory.update({
            0x88AA0DE4: 0x5A01, 0x88CC0DCC: 0x7704, 0x88CC0DCA: 0x0399, 0x88CC1DA0: 0xC301, 0x88A749BE: 0x9902,
        })
        install.unlock(link)
        self.assertEqual(link.memory[0x88AA0DE4], 0x5A00)
        self.assertEqual(link.memory[0x88CC0DCC], 0x7700)
        self.assertEqual(link.memory[0x88CC0DCA], 0x0099)
        self.assertEqual(link.memory[0x88CC1DA0], 0xC300)
        self.assertEqual(link.memory[0x88A749BE], 0x9904)

    def test_the_cable_is_shown_but_never_in_the_way(self):
        """插着线时这一位一直立着，清掉也会被相机写回来：只写在报告里，不去动它，也不拿它卡关。"""
        link = FakeLink()
        self.assertIn("解锁已回读确认", install.unlock(link)[-1])
        self.assertEqual((link.memory[service.CABLE_ADDR], service.CABLE_ADDR in dict(link.writes)), (0x8127, False))
        self.assertIn("USB 线：接着，正常", install.report(install.inspect(link)))
        link.memory[service.CABLE_ADDR] = 0x8027
        self.assertIn("USB 线：相机说没有接，也不影响更新", install.report(install.inspect(link)))

    def test_the_camera_keeps_the_cable_bit_itself(self):
        """原厂的真实代码：线插着，清掉的这一位在界面任务下一次收到消息时又写回来；拔了线，它自己清。这当中不碰解锁写的那几处，拔了线“固件更新”就能选。"""
        live, used, item, entry = 0x08CA9654, *map(stock.low, (service.CABLE_ADDR, service.ADDR_MENU_STATE, service.ADDR_MENU_INSN))
        for pulled, before, after in ((False, 0x27, 0x127), (True, 0x127, 0x27)):
            cam, touched = S5(), []
            cam.uc.mem_map(0x7C015000, 0x1000)
            cam.uc.mem_write(0x7C0151F4, b"\xff" * 16)                                       # 原厂的各个分区都载入了
            cam.answers |= dict.fromkeys((0x068118FC, 0x07311604), 0)                         # 叫 USB 那边停下：系统调用
            for at in (0x06820ECC, 0x066A2904, 0x06693A5E, 0x0684D490):                       # 已经写好，后面是刷新屏幕，到此为止
                cam.answers[at] = lambda _: cam.power_cut()
            cam.w32(live, 0x27 if pulled else 0x127)                                          # 线现在插着没有
            cam.w32(used, before)
            for at, value in ((0x08AA1110, 1), (0x08AA1120, 0), (0x08AA6C98, 2)):             # 平常开着机；USB 连着
                cam.w32(at, value)
            ours = [at + alias for at in map(stock.low, service.WRITABLE_ADDRESSES) for alias in (0, 1 << 31)]
            cam.on_write([(at, at + 2) for at in ours], lambda *a: touched.append(a))
            for kind in range(4):                                                             # 插着线时原厂还看这个字节，拔了就不看
                cam.w8(0x08AA0F99, kind)
                for insn, choose in ((0x2102, pulled or kind > 1), (0x2104, True)):           # 原来的指令；解锁以后的
                    cam.w32(used, 0x27 if pulled else 0x127)
                    cam.w16(entry, insn)
                    cam.uc.ctl_flush_tb()
                    cam.call(0x066924F2)
                    self.assertEqual(cam.r8(item), 4 if choose else 2, (pulled, kind, hex(insn)))
            self.assertTrue(touched)
            touched.clear()
            cam.w8(0x08AA0F99, 2)                                                             # 真机上读到的
            cam.w32(used, before)
            with self.assertRaises(PowerCut):
                cam.call(0x06646122)
            self.assertEqual((cam.r32(used), touched), (after, []))

    def test_bad_anchor_or_active_wireless_never_writes(self):
        bad_anchor = FakeLink()
        bad_anchor.memory[0x868C704A] = 0
        self.assertFalse(install.inspect(bad_anchor).anchors_ok)
        with self.assertRaises(install.SetupError):
            install.unlock(bad_anchor)
        self.assertEqual(bad_anchor.writes, [])

        wireless = FakeLink()
        wireless.memory[service.SAFETY_WIRELESS_GATES[0][0]] = 1
        self.assertTrue(install.inspect(wireless).wireless)
        with self.assertRaises(install.SetupError):
            install.unlock(wireless)
        self.assertEqual(wireless.writes, [])

    def test_installed_or_unknown_base_is_not_unlocked(self):
        compatible = FakeLink()
        compatible.memory[0x870F8000] = 0xE92D
        put_words(compatible.memory, 0x870FBFC0, base_identity())
        with self.assertRaises(install.SetupError):
            install.unlock(compatible)
        self.assertEqual(compatible.writes, [])

        unknown = FakeLink()
        unknown.memory[0x870F8000] = 0xE92D
        with self.assertRaises(install.SetupError):
            install.unlock(unknown)
        self.assertEqual(unknown.writes, [])

    def test_a_failed_readback_stops_the_operation(self):
        link = FakeLink()
        link.stuck.add(service.USB_LOCK_GATES[-1][1])
        with self.assertRaises(install.SetupError) as caught:
            install.unlock(link)
        self.assertIn("解锁写入中断", str(caught.exception))
        self.assertIn("取出电池", str(caught.exception))
        self.assertTrue(link.writes)

    def test_it_names_what_did_not_stay(self):
        """写好、回读过，最后再看一遍时又变了：说出是哪几处。撤回时先拔线，再取电池。"""
        link, look = FakeLink(), install.inspect

        def later(link):
            if link.writes:
                link.memory.update({0x88CC1DA0: 0xC301, service.ADDR_VER_SKIP: 0})
            return look(link)
        with mock.patch.object(install, "inspect", later), self.assertRaisesRegex(
                install.SetupError, "又变了：全局更新锁定标志 @0x88cc1da0=0x0001；版本跳过=0x0000。不要执行版本更新。先拔下 USB 线，再关机，取出电池"):
            install.unlock(link)

    def test_stopped_half_way(self):
        """按了 Ctrl-C：相机的内存可能已经改了一部分，要说的和出错时一样。"""
        link = FakeLink()
        with mock.patch.object(link, "write_u16_rmw", side_effect=[(0, 0)] * 6 + [KeyboardInterrupt]), self.assertRaisesRegex(install.SetupError, "停在一半.*不要执行版本更新.*取出电池"):
            install.unlock(link)
        with mock.patch.object(install, "inspect", side_effect=[install.inspect(link), KeyboardInterrupt]), self.assertRaisesRegex(install.SetupError, "还没有检查.*不要执行版本更新.*取出电池"):
            install.unlock(link)


class CardInstall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.volume = root / "S5"
        for name, data in (("DCIM/100_PANA/P1000001.JPG", b"photo"),
                           ("S5X.TXT", b"setting = 1\nend\n"),
                           ("S5_MOD.BIN", b"old program"),
                           ("S5___V30.bin", b"old base")):
            path = self.volume / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.base = root / "base.bin"
        self.program = root / "program.bin"
        self.base.write_bytes(b"new base data")
        self.program.write_bytes(b"new program")
        self.backup = root / "backup"
        self.disk_calls = []
        self.patches = [
            mock.patch.object(card, "_check", lambda volume: {
                "VolumeName": "TEST", "FilesystemType": "exFAT", "TotalSize": 64_000_000_000,
                "DeviceNode": "disk-test", "VolumeUUID": "uuid-test",
            }),
            mock.patch.object(mac, "_disk", lambda *args: self.disk_calls.append(args) or mounted_at(self.volume)),
            mock.patch.object(card, "BACKUP_ROOT", self.backup),
        ]
        for patched in self.patches:
            patched.start()
            self.addCleanup(patched.stop)

    def call(self, expected=None):
        return card.write_install(
            self.volume, base_path=self.base, program_path=self.program,
            expected_base_sha256=expected or hashlib.sha256(self.base.read_bytes()).hexdigest())

    def test_install_writes_both_and_preserves_settings_and_photos(self):
        lines, info = self.call()
        self.assertEqual((self.volume / "S5___V30.bin").read_bytes(), b"new base data")
        self.assertEqual((self.volume / "S5_MOD.BIN").read_bytes(), b"new program")
        self.assertEqual((self.volume / "S5X.TXT").read_bytes(), b"setting = 1\nend\n")
        self.assertEqual((self.volume / "DCIM/100_PANA/P1000001.JPG").read_bytes(), b"photo")
        self.assertFalse((self.volume / "S5_BASE.NEW").exists())
        self.assertFalse((self.volume / "S5_MOD.NEW").exists())
        self.assertEqual(self.disk_calls, [("unmount", "disk-test"), ("mount", "readOnly", "disk-test"),
                                           ("info", "-plist", "disk-test"), ("unmount", "disk-test")])
        backups = {p.name for p in next(self.backup.iterdir()).iterdir()}
        self.assertEqual(backups, {"S5_MOD.BIN", "S5___V30.bin", "S5X.TXT"})
        self.assertEqual(info["volume_uuid"], "uuid-test")
        self.assertEqual(set(info["hashes"]), {"S5___V30.bin", "S5_MOD.BIN"})
        self.assertIn("S5X.TXT 和照片没有改动", lines[-1])

    def test_wrong_base_is_refused_before_touching_the_card(self):
        with self.assertRaises(card.CardError):
            self.call("0" * 64)
        self.assertEqual((self.volume / "S5_MOD.BIN").read_bytes(), b"old program")
        self.assertEqual((self.volume / "S5___V30.bin").read_bytes(), b"old base")
        self.assertEqual(self.disk_calls, [])
        self.assertFalse(self.backup.exists())


class Receipt(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.base = self.root / "build/base/S5___V30.bin"
        self.program = self.root / "build/card/S5_MOD.BIN"
        self.base.parent.mkdir(parents=True)
        self.program.parent.mkdir(parents=True)
        self.base.write_bytes(b"base")
        self.program.write_bytes(b"program")
        self.info = {
            "volume": "/Volumes/TEST", "volume_uuid": "uuid",
            "hashes": {"S5___V30.bin": hashlib.sha256(b"base").hexdigest(),
                       "S5_MOD.BIN": hashlib.sha256(b"program").hexdigest()},
            "sizes": {"S5___V30.bin": 4, "S5_MOD.BIN": 7},
        }

    def test_receipt_is_bound_to_the_written_build(self):
        install.save_ready(self.info, root=self.root)
        self.assertEqual(install.require_ready(root=self.root)["volume"], "/Volumes/TEST")
        self.program.write_bytes(b"other program")
        with self.assertRaises(install.SetupError):
            install.require_ready(root=self.root)

    def test_missing_receipt_is_refused(self):
        with self.assertRaises(install.SetupError):
            install.require_ready(root=self.root)

    def test_broken_json_is_refused(self):
        ready = self.root / "build" / install.READY_FILE
        ready.write_text("{", encoding="utf-8")
        with self.assertRaises(install.SetupError):
            install.require_ready(root=self.root)
        ready.write_text(json.dumps({"schema": 99}), encoding="utf-8")
        with self.assertRaises(install.SetupError):
            install.require_ready(root=self.root)


class CliFlow(unittest.TestCase):
    def call(self, fake, args, ready):
        output = io.StringIO()
        with mock.patch.object(service, "Link", lambda: fake), \
                mock.patch.object(install, "require_ready", ready), \
                redirect_stdout(output):
            code = cli.cmd_unlock(args)
        return code, output.getvalue()

    def test_default_is_a_read_only_check(self):
        fake = FakeLink()
        code, output = self.call(fake, [], lambda: self.fail("只读检查不该要安装凭据"))
        self.assertEqual(code, 0)
        self.assertIn("只读检查通过", output)
        self.assertEqual(fake.writes, [])

    def test_apply_will_not_write_without_a_ready_receipt(self):
        fake = FakeLink()
        with self.assertRaises(install.SetupError):
            self.call(fake, ["--apply"], mock.Mock(side_effect=install.SetupError("没有凭据")))
        self.assertEqual(fake.writes, [])

    def test_apply_uses_the_unlock_and_reports_success(self):
        fake = FakeLink()
        code, output = self.call(fake, ["--apply"], lambda: {})
        self.assertEqual(code, 0)
        self.assertTrue(install.inspect(fake).unlocked)
        self.assertIn("解锁已回读确认", output)
        self.assertIn("不要关机", output)

    def test_it_is_already_unlocked(self):
        """解锁以后又运行一次：直接叫人去更新，不说又要写。"""
        fake = FakeLink()
        install.unlock(fake)
        writes = len(fake.writes)
        for args in ([], ["--apply"]):
            code, output = self.call(fake, args, lambda: {})
            self.assertEqual((code, len(fake.writes), "固件更新" in output, "开始写入" in output, "./s5 unlock --apply" in output), (0, writes, True, False, False), output)
            with self.assertRaisesRegex(install.SetupError, "没有凭据"):                       # 关过机、换过卡再来的，也要先核对安装卡
                self.call(fake, args, mock.Mock(side_effect=install.SetupError("没有凭据")))

    def test_a_compatible_base_does_not_need_unlock(self):
        fake = FakeLink()
        fake.memory[0x870F8000] = 0xE92D
        put_words(fake.memory, 0x870FBFC0, base_identity())
        code, output = self.call(fake, ["--apply"], lambda: self.fail("已装底座不该要首装凭据"))
        self.assertEqual(code, 0)
        self.assertIn("不需要首次解锁", output)
        self.assertEqual(fake.writes, [])


class RescueCard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.volume = root / "S5"
        self.volume.mkdir()
        (self.volume / "S5_MOD.BIN").write_bytes(b"program")
        (self.volume / "S5X.TXT").write_bytes(b"settings")
        (self.volume / "DCIM").mkdir()
        (self.volume / "DCIM/photo.jpg").write_bytes(b"photo")
        self.official = root / "S5___V29.bin"
        self.official.write_bytes(b"official firmware bytes")
        self.digest = hashlib.sha256(self.official.read_bytes()).hexdigest()
        self.disk_calls = []
        for patched in (
            mock.patch.object(card, "_check", lambda volume: {
                "VolumeName": "TEST", "FilesystemType": "exFAT", "TotalSize": 1,
                "DeviceNode": "disk-test", "VolumeUUID": "uuid-test",
            }),
            mock.patch.object(mac, "_disk", lambda *args: self.disk_calls.append(args) or mounted_at(self.volume)),
        ):
            patched.start()
            self.addCleanup(patched.stop)

    def test_rescue_card_only_adds_the_rescue_file(self):
        lines = rescue.write_rescue_card(
            self.volume, self.official, expected_sha256=self.digest,
            expected_size=len(self.official.read_bytes()))
        self.assertEqual((self.volume / "MC801.upd").read_bytes(), self.official.read_bytes())
        self.assertEqual((self.volume / "S5_MOD.BIN").read_bytes(), b"program")
        self.assertEqual((self.volume / "S5X.TXT").read_bytes(), b"settings")
        self.assertEqual((self.volume / "DCIM/photo.jpg").read_bytes(), b"photo")
        self.assertFalse((self.volume / "MC801.NEW").exists())
        self.assertEqual([call[0] for call in self.disk_calls], ["unmount", "mount", "info", "unmount"])
        self.assertIn("MC801.upd", lines[1])

    def test_wrong_official_image_is_refused_before_writing(self):
        with self.assertRaises(rescue.RescueError):
            rescue.write_rescue_card(self.volume, self.official, expected_sha256="0" * 64,
                                     expected_size=len(self.official.read_bytes()))
        self.assertFalse((self.volume / "MC801.upd").exists())
        self.assertEqual(self.disk_calls, [])

    def test_the_dial_and_keys_we_tell_people_are_what_the_camera_checks(self):
        """救砖和服务模式按的键一样，只看驱动拨盘停在哪里。运行原厂开机时的那段真实代码，和说明、工具的提示对照。"""
        dial = {"单拍": 0x300, "连拍 I": 0x1EA, "连拍 II": 0x13D, "间隔拍摄": 0x9C, "自拍": 0}       # 拨盘的电压，依次转过去
        found = {(name, keys): way for name, volts in dial.items() for keys in ("▶ 和 AF-ON", "▶", "AF-ON", "") if (way := self.power_on(volts, keys))}
        self.assertEqual(found, {("单拍", "▶ 和 AF-ON"): "服务模式", ("连拍 II", "▶ 和 AF-ON"): "另一种模式", ("自拍", "▶ 和 AF-ON"): "救砖"})
        self.assertIsNone(self.power_on(dial["自拍"], "▶ 和 AF-ON", card=False), "没插卡就照常开机")
        lines = rescue.write_rescue_card(self.volume, self.official, expected_sha256=self.digest, expected_size=len(self.official.read_bytes()))
        guide = (Path(__file__).parents[1] / "docs/first-install.md").read_text(encoding="utf-8").split("## 救砖卡")[1]
        for text in (lines[-1], guide):
            self.assertIn("转到自拍", text)
            self.assertIn("▶ 和 AF-ON", text)
            for words in ("充满", "没有进度条", "先把开关拨到 ON", "再装上电池", "两盏灯一起快闪六下", "只能送修"):
                self.assertIn(words, text)

    def test_a_file_the_camera_prefers_is_refused(self):
        (self.volume / rescue.RIVAL).write_bytes(b"?")
        with self.assertRaisesRegex(rescue.RescueError, "MC801e.upd，什么也没有写.*删掉"):
            rescue.write_rescue_card(self.volume, self.official, expected_sha256=self.digest, expected_size=len(self.official.read_bytes()))
        self.assertEqual(((self.volume / "MC801.upd").exists(), self.disk_calls), (False, []))

    def test_which_file_the_camera_takes(self):
        """原厂救砖的真实代码：两种名字都有时，用哪个、怎样写；那样写收不收官方的 V2.90；什么时候才看卡槽 2。"""
        ours, rival = rf"a:\{card.RESCUE_FILE}", rf"a:\{rescue.RIVAL}"
        other = ours.replace("a:", "b:")
        self.assertEqual(self.rescued({ours})[0], (ours, 2))
        self.assertEqual(self.rescued({ours, rival})[0], (rival, 3))
        self.assertEqual(self.rescued({other}, slot1=False)[0], (other, 2), "读不到卡槽 1 的卡，才看卡槽 2")
        self.assertEqual([self.rescued({other}), self.rescued(set())], [[], []], "没有找到，灯一下都不闪。卡槽 1 里是别的卡，就不看卡槽 2")
        with base.OFFICIAL.open("rb") as f:
            head = f.read(0x400)
        self.assertEqual([self.accepted(head, way) for way in (2, 3)], [True, False])

    def test_what_it_looks_like(self):
        """没有写成时，两盏灯一起闪六下，每次 0.2 秒。写的时候别的任务都停着，没有谁去画屏幕。工具说的要一样。"""
        log = self.rescued({f"a:\\{card.RESCUE_FILE}"}, result=0x80000064)
        self.assertEqual(log[4:-2], [(3, 1), (1, 1), 200, (3, 0), (1, 0), 200] * 6)
        said = rescue.write_rescue_card(self.volume, self.official, expected_sha256=self.digest, expected_size=len(self.official.read_bytes()))[-1]
        for text in ("没有进度条", "慢慢地闪", "两盏灯一起快闪六下"):
            self.assertIn(text, said)

    def rescued(self, files, result=0, slot1=True) -> list:
        """原厂的救砖过程，写固件那一步由这里代替，结果是 result。返回依次做了什么：（写哪个文件，怎样写）、（哪盏灯，怎样亮）、等几毫秒。"""
        cam, log, clock, stopped = S5(), [], [0], []

        def tick(_):
            clock[0] -= 0x800
            return clock[0]
        cam.answers |= dict.fromkeys((0x0654911C, 0x063E5F46, 0x065D40BC), 0)                   # 放开别的任务；给卡通电；卸下
        cam.answers |= {0x06535968: lambda a: stopped.append(a[0]) or 0, 0x067FF130: self.who(cam), 0x067076D4: tick,
                        0x065D4084: lambda a: 0 if a[1] or slot1 else -1, 0x065C6C68: lambda a: int(cam.text(a[0]) in files),
                        0x066C23E8: lambda a: log.append(a[0]) or 0, 0x068604FE: lambda a: log.append((a[0], a[1])) or 0,
                        0x0686749E: lambda a: log.append((cam.text(cam.r32(a[0])), cam.r32(a[0] + 8))) or result}
        cam.call(0x063CA7A6)
        self.assertEqual((len(stopped), cam.calls), (286, []))
        return log

    def accepted(self, head, way) -> bool:
        """这样写的时候，原厂收不收开头是这样的文件。"""
        cam, file, how = S5(), 0x0C400000, 0x0C401000
        cam.answers[0x067FF130] = self.who(cam)
        cam.write(file, head)
        cam.w32(how + 8, way)
        return cam.call(0x06867CC4, file, how, 0) == 0

    @staticmethod
    def who(cam):
        """这台相机是什么型号：原厂从闪存里读。"""
        return lambda a: cam.write(a[0] + 0x20, b"MC801\0") or 0

    def power_on(self, volts, keys, card=True):
        """这样拨、这样按，开机时走哪条路；照常开机为 None。"""
        pins = {0x7F080420: "AF-ON" in keys, 0x7F080050: "▶" in keys, 0x7F080410: card, 0x7F080094: False, 0x7F082814: False, 0x7F081000: True}
        uc, way, end, mode = Uc(UC_ARCH_ARM, UC_MODE_THUMB), [], 0x30000000, 0x062B5C26
        uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
        for at, size in ((stock.BASE & ~0xFFFFF, 0x04000000), (0x7F000000, 0x100000), (end, 0x10000)):
            uc.mem_map(at, size)
        uc.mem_write(stock.BASE, stock.image())
        for at, down in pins.items():
            uc.mem_write(at, struct.pack("<H", 0 if down else 0x10))    # 低电平是按下、插着
        uc.mem_write(0x08E21132, struct.pack("<H", volts))
        uc.mem_write(mode, struct.pack("<H", 1))                        # 平时开机是 1，进服务模式改成 2
        skip = dict.fromkeys((0x06549D22, 0x06549DF8, 0x065451A0, 0x06469EAA, 0x06469E08, 0x066C23E8), None)       # 量电压、清缓存、等待
        skip.update({0x063CA7A6: "救砖", 0x067412C0: "另一种模式"})

        def step(uc, at, *_):
            if at in skip:
                way.extend(filter(None, [skip[at]]))
                uc.reg_write(UC_ARM_REG_R0, 0)
                uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        uc.hook_add(UC_HOOK_CODE, step)
        uc.reg_write(UC_ARM_REG_SP, end + 0xF000)
        uc.reg_write(UC_ARM_REG_LR, end | 1)
        uc.emu_start(0x063C8BE2 | 1, end, count=200000)
        if struct.unpack("<H", uc.mem_read(mode, 2)) == (2,):
            way.append("服务模式")
        return way[0] if way else None


if __name__ == "__main__":
    unittest.main()
