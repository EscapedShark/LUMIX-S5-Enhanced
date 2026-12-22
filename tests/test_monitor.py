"""iPhone 监视器：协议、取景循环和界面状态对着假相机跑一遍；两种平台都能编译；Xcode 工程里写的东西都在；装到手机上时该问的都问，该说的都说。"""
import json
import plistlib
import re
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest import mock

from PIL import Image

from tools import monitor, swift


class Protocol(unittest.TestCase):
    SHARES = 7                      # 多半是在等时间过去，分成几份同时跑

    def test_against_a_camera_that_answers_like_an_s5(self):
        tool = str(monitor.checks())

        def share(n: int) -> subprocess.CompletedProcess:
            return subprocess.run([tool, f"{n}/{self.SHARES}"], capture_output=True, text=True, timeout=60)

        with ThreadPoolExecutor(self.SHARES) as pool:
            done = list(pool.map(share, range(1, self.SHARES + 1)))
        said = "".join(r.stdout for r in done)
        self.assertEqual([r.returncode for r in done], [0] * self.SHARES, said)
        self.assertGreaterEqual(said.count("通过 "), 42, said)


class Phone(unittest.TestCase):
    def test_it_builds_for_the_iphone(self):
        if not swift.sdk("iphoneos"):
            self.skipTest("没有装 Xcode")
        self.assertTrue(monitor.phone().exists())


class Mac(unittest.TestCase):
    def test_it_builds_for_the_mac(self):
        self.assertTrue(monitor.mac().exists())


class Project(unittest.TestCase):
    def test_what_the_project_names_is_there(self):
        project = (monitor.HOME / "S5Monitor.xcodeproj/project.pbxproj").read_text(encoding="utf-8")
        info = plistlib.loads((monitor.HOME / "Info.plist").read_bytes())
        self.assertIn("path = S5Monitor;", project)                             # 整个文件夹都算在内，加文件不用改工程
        self.assertEqual(set(re.findall(r"INFOPLIST_FILE = (.+);", project)), {"Info.plist"})
        self.assertEqual(set(re.findall(r"IPHONEOS_DEPLOYMENT_TARGET = (.+);", project)), {monitor.PHONE.split("ios")[1]})
        self.assertTrue(info["NSCameraUsageDescription"], "没有这句说明，一连相机 App 就会被系统关掉")
        self.assertEqual(info["S5Build"], "$(S5_BUILD)")                        # 装的时候写进来，连接记录的开头用它
        icons = {}
        for p in (monitor.HOME / "S5Monitor").glob("Icon*.png"):
            with Image.open(p) as im:
                icons[p.name] = im.size
        self.assertEqual(icons, {"Icon60@2x.png": (120, 120), "Icon60@3x.png": (180, 180), "Icon76@2x~ipad.png": (152, 152)})
        self.assertEqual({name.split("@")[0] for name in icons}, set(info["CFBundleIcons"]["CFBundlePrimaryIcon"]["CFBundleIconFiles"]))


class Install(unittest.TestCase):
    """系统的几个工具换成假的，手机和账号都不碰。"""
    TEAM, PRINT = "TEAM123456", "AB" * 20

    def install(self, **answers):
        """照这些回答装一次。返回打印的几行，和问过的命令。"""
        lines, asked = self.pretend(monitor.install, **answers)
        return "\n".join(lines), asked

    def pretend(self, act, phones=None, valid=PRINT, build=(0, ""), put="", launch="", kept=None, changed=""):
        """系统的工具都照这些回答，做一件事。返回它的结果，和问过的命令。"""
        asked = []

        def run(command, **_):
            asked.append(command)
            code, out, err = 0, "", ""
            if command[:2] == ["xcrun", "devicectl"]:
                err = put if "install" in command else launch if "launch" in command else "ERROR: 没有这个文件\n第二行" if "copy" in command and kept is None else ""
                if "copy" in command and kept is not None:
                    Path(command[command.index("--destination") + 1]).write_text(kept, encoding="utf-8")
                Path(command[command.index("--json-output") + 1]).write_text(json.dumps({"result": {"devices": [self.phone()] if phones is None else phones}}), encoding="utf-8")
                code = 1 if err else 0
            elif command[0] == "xcodebuild":
                code, out = build
            elif command[0] == "git":
                out = "27d8e9b\n" if "log" in command else changed
            elif "find-identity" in command:
                out = f'  1) {valid} "Apple Development: 某人"'
            elif "find-certificate" in command:
                out = "-----BEGIN CERTIFICATE-----\nx\n-----END CERTIFICATE-----\n"
            elif command[0] == "openssl":
                out = f"subject=UID = 1, CN = Apple Development: 某人, OU = {self.TEAM}, C = US\nSHA1 Fingerprint={':'.join([self.PRINT[i:i + 2] for i in range(0, 40, 2)])}\n"
            elif command[:2] == ["security", "cms"]:
                out = plistlib.dumps({"ExpirationDate": datetime(2026, 12, 29, 4, 21)})
            return subprocess.CompletedProcess(command, code, out, err)

        with mock.patch.object(swift, "sdk", lambda _: "/sdk"), mock.patch.object(monitor.subprocess, "run", run):
            return act(), asked

    @staticmethod
    def phone(kind="iPhone", reality="physical", state="connected", developer="enabled", way="wired"):
        return {"identifier": "手机编号一", "hardwareProperties": {"deviceType": kind, "reality": reality, "udid": "手机编号二"},
                "connectionProperties": {"transportType": way, "tunnelState": state}, "deviceProperties": {"developerModeStatus": developer}}

    def test_it_signs_installs_and_opens(self):
        text, asked = self.install()
        build = next(c for c in asked if c[0] == "xcodebuild")
        self.assertIn(f"DEVELOPMENT_TEAM={self.TEAM}", build)
        self.assertIn("id=手机编号二", build)
        self.assertIn("S5_BUILD=27d8e9b", build)
        self.assertEqual([c[3:5] for c in asked if c[:2] == ["xcrun", "devicectl"]][1:], [["install", "app"], ["process", "launch"]])
        self.assertIn("能用到 2026-12-", text)
        self.assertIn("已经在手机上打开了", text)
        for secret in (self.TEAM, "手机编号", "某人"):
            self.assertNotIn(secret, text)

    def test_it_says_when_the_app_was_changed_since(self):
        asked = self.install(changed=" M monitor/S5Monitor/Log.swift\n")[1]
        self.assertIn("S5_BUILD=27d8e9b+", next(c for c in asked if c[0] == "xcodebuild"))
        for command in (c for c in asked if c[0] == "git"):                     # 只看 App 自己的文件：别的会话在改别处，和它无关
            self.assertEqual(command[command.index("--") + 1:], ["monitor/S5Monitor", "monitor/Info.plist"])

    def test_it_brings_back_the_record(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(monitor, "ROOT", Path(folder)):
            path, asked = self.pretend(monitor.record, kept="12-22 16:00:00.000  相机不见了\n")
            self.assertEqual(path.read_text(encoding="utf-8"), "12-22 16:00:00.000  相机不见了\n")
        copy = asked[-1]
        self.assertEqual(copy[2:5], ["device", "copy", "from"])                 # 只取，不往手机上写
        self.assertIn('static let home = URL.documentsDirectory.appending(path: "link.log")', (monitor.HOME / "S5Monitor/Log.swift").read_text(encoding="utf-8"))
        self.assertEqual(copy[copy.index("--source") + 1], "Documents/link.log")

    def test_what_is_left_for_the_person(self):
        for wrong, said in (("its profile has not been explicitly trusted by the user", "VPN 与设备管理"), ("the device was not, or could not be, unlocked (Locked)", "手机锁着"), ("别的问题\n第二行", "系统说：别的问题")):
            self.assertIn(said, self.install(launch=wrong)[0])

    def test_why_it_could_not_be_installed(self):
        others = [self.phone(reality="simulated"), self.phone(kind="iPad"), self.phone(state="unavailable")]
        for given, said in (({"phones": others}, "没有看到 iPhone"), ({"phones": [self.phone(), self.phone()]}, "不止一部"), ({"phones": [self.phone(developer="disabled")]}, "开发者模式"), ({"valid": "CD" * 20}, "开发证书"),
                            ({"build": (65, "x.swift:1: error: 编不过\nx.swift:1: error: 编不过\n")}, "编不过"), ({"build": (70, "一行\n最后一行")}, "最后一行"), ({"put": "装不下"}, "装不下")):
            with self.subTest(said), self.assertRaisesRegex(monitor.PhoneError, said):
                self.install(**given)
        self.assertRaisesRegex(monitor.PhoneError, "没有这个文件$", self.pretend, monitor.record)
        wireless = self.phone(way="localNetwork")
        self.assertIn("已装到", self.install(phones=[*others, wireless])[0])
        self.assertIn("已装到", self.install(phones=[wireless, self.phone()])[0], "有接着线的就用接着线的那部")


if __name__ == "__main__":
    unittest.main()
