"""iPhone 监视器：协议、取景循环和界面状态对着假相机跑一遍；两种平台都能编译；Xcode 工程里写的东西都在；装到手机上时该问的都问，该说的都说。"""
import json
import math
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

from tools import lut, monitor, swift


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
        self.assertGreaterEqual(said.count("通过 "), 67, said)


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
        app = (monitor.HOME / "S5Monitor/S5MonitorApp.swift").read_text(encoding="utf-8")
        self.assertEqual(app.count("MonitorView(monitor: Monitor(store: Self.store))"), app.count("MonitorView("))     # 不给它地方记，画面辅助的选择下次打开就没有了

    def test_the_curve_is_the_one_the_luts_use(self):
        text = (monitor.HOME / "S5Monitor/Assist.swift").read_text(encoding="utf-8")
        low, high = re.search(r"case \.vlog: light < 0\.01 \? (.+) : (.+)", text).groups()
        for x in (0, 0.001, 0.0099, 0.01, 0.18, 0.9, 3, 11.5):
            self.assertAlmostEqual(eval(low if x < 0.01 else high, {"log10": math.log10, "light": x}), lut.vlog(x), places=12)


class Install(unittest.TestCase):
    """系统的几个工具换成假的，手机和账号都不碰。"""
    TEAM, OTHER = "TEAM123456", "TEAM654321"

    def install(self, **answers):
        """照这些回答装一次。返回打印的几行，和问过的命令。"""
        lines, asked = self.pretend(monitor.install, **answers)
        return "\n".join(lines), asked

    def pretend(self, act, phones=None, certificates=(TEAM,), expired=(), wanted="", build=(0, ""), put="", launch="", kept=None, old=None, changed=""):
        """系统的工具都照这些回答，做一件事。返回它的结果，和问过的命令。certificates 是每张开发证书属于哪个团队；kept、old 是手机上现在的、旧的那个 App 的记录。"""
        asked = []

        def run(command, input="", **_):
            asked.append(command)
            code, out, err = 0, "", ""
            if command[:2] == ["xcrun", "devicectl"]:
                err = put if "install" in command else launch if "launch" in command else ""
                if "copy" in command:
                    app = command[command.index("--domain-identifier") + 1]
                    record = {f"s5-enhanced.monitor.{self.TEAM}": kept, "s5-enhanced.monitor": old}.get(app)
                    if record is None:
                        err = f"ERROR: {app} 没有这个文件\n第二行"
                    else:
                        Path(command[command.index("--destination") + 1]).write_text(record, encoding="utf-8")
                Path(command[command.index("--json-output") + 1]).write_text(json.dumps({"result": {"devices": [self.phone()] if phones is None else phones}}), encoding="utf-8")
                code = 1 if err else 0
            elif command[0] == "xcodebuild":
                code, out = build
            elif command[0] == "git":
                out = "27d8e9b\n" if "log" in command else changed
            elif "find-identity" in command:
                out = "".join(f'  {i + 1}) {i:040X} "Apple Development: 某人"\n' for i, team in enumerate(certificates) if team not in expired)
            elif "find-certificate" in command:
                out = "".join(f"-----BEGIN CERTIFICATE-----\n{i}\n-----END CERTIFICATE-----\n" for i in range(len(certificates)))
            elif command[0] == "openssl":
                i = int(input.split("\n")[1])
                out = f"subject=UID = 1, CN = Apple Development: 某人, OU = {certificates[i]}, C = US\nSHA1 Fingerprint={bytes.fromhex(f'{i:040X}').hex(':').upper()}\n"
            elif command[:2] == ["security", "cms"]:
                out = plistlib.dumps({"ExpirationDate": datetime(2026, 12, 29, 4, 21)})
            return subprocess.CompletedProcess(command, code, out, err)

        with mock.patch.object(swift, "sdk", lambda _: "/sdk"), mock.patch.object(monitor.subprocess, "run", run), mock.patch.dict(monitor.os.environ, {"S5_TEAM": wanted}):
            return act(), asked

    @staticmethod
    def phone(kind="iPhone", reality="physical", state="connected", developer="enabled", way="wired"):
        return {"identifier": "手机编号一", "hardwareProperties": {"deviceType": kind, "reality": reality, "udid": "手机编号二"},
                "connectionProperties": {"transportType": way, "tunnelState": state}, "deviceProperties": {"developerModeStatus": developer}}

    def test_it_signs_installs_and_opens(self):
        text, asked = self.install()
        build = next(c for c in asked if c[0] == "xcodebuild")
        self.assertIn(f"DEVELOPMENT_TEAM={self.TEAM}", build)
        self.assertIn(f"PRODUCT_BUNDLE_IDENTIFIER=s5-enhanced.monitor.{self.TEAM}", build)     # 一个标识只归一个团队，各人的要不一样
        self.assertIn(f"s5-enhanced.monitor.{self.TEAM}", asked[-1])            # 打开的是刚装上的那个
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
        for command in (c for c in asked if c[0] == "git"):                     # 只看 App 自己的文件：别处改了什么，和手机上的是哪一版无关
            self.assertEqual(command[command.index("--") + 1:], ["monitor/S5Monitor", "monitor/Info.plist"])

    def test_it_brings_back_the_record(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(monitor, "ROOT", Path(folder)):
            path, asked = self.pretend(monitor.record, kept="12-22 16:00:00.000  相机不见了\n")
            self.assertEqual(path.read_text(encoding="utf-8"), "12-22 16:00:00.000  相机不见了\n")
        copy = asked[-1]
        self.assertEqual(copy[2:5], ["device", "copy", "from"])                 # 只取，不往手机上写
        self.assertEqual(copy[copy.index("--domain-identifier") + 1], f"s5-enhanced.monitor.{self.TEAM}")
        self.assertIn('static let home = URL.documentsDirectory.appending(path: "link.log")', (monitor.HOME / "S5Monitor/Log.swift").read_text(encoding="utf-8"))
        self.assertEqual(copy[copy.index("--source") + 1], "Documents/link.log")

    def test_the_record_of_the_old_app(self):
        """新的 App 没有取到，就取标识里没有团队号的旧 App，说清楚是为什么、怎么办；以前取到的新的留着。"""
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(monitor, "ROOT", Path(folder)):
            path, asked = self.pretend(monitor.record, kept="新的\n", old="旧的\n")
            self.assertEqual((path.read_text(encoding="utf-8"), sum("copy" in c for c in asked)), ("新的\n", 1), "有新的就不看旧的")
            other = r"别的电脑上装的.+S5_TEAM=团队号 \./s5 monitor --log"
            for given, why, check in (({}, "系统说：ERROR: s5-enhanced.monitor.<团队号> 没有这个文件", other), ({"certificates": ()}, "这台电脑上没有开发证书", other), ({"wanted": self.OTHER}, "系统说：", "核对一下 S5_TEAM")):
                with self.subTest(**given), self.assertRaisesRegex(monitor.PhoneError, rf"没有取到（{why}.*），取到的是旧 App 的记录，在 build/monitor/link-old\.log。\n.+先把旧的从手机上删掉.+\./s5 monitor --phone.+\n.+{check}"):
                    self.pretend(monitor.record, old="旧的\n", **given)
            self.assertEqual([(path.parent / name).read_text(encoding="utf-8") for name in ("link.log", "link-old.log")], ["新的\n", "旧的\n"])

    def test_whose_record_it_is(self):
        """取记录不用签名：证书过期了，或者 App 是在别的电脑上装的，也取得到。"""
        both = (self.OTHER, self.TEAM)
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(monitor, "ROOT", Path(folder)):
            for given in ({"certificates": both, "wanted": self.TEAM}, {"certificates": both, "expired": (self.OTHER,)}, {"expired": (self.TEAM,)}, {"certificates": (self.OTHER,), "wanted": self.TEAM}, {"certificates": (), "wanted": f" {self.TEAM} "}):
                with self.subTest(**given):
                    self.assertEqual(self.pretend(monitor.record, kept="新的", **given)[0].read_text(encoding="utf-8"), "新的")
            choose = f"{self.TEAM}、{self.OTHER}(.|\n)+S5_TEAM={self.TEAM} "
            for given, said in (({"certificates": both}, choose), ({"certificates": both, "expired": both}, choose), ({"certificates": ()}, r"没有取到.+S5_TEAM=团队号 \./s5 monitor --log。这台电脑上没有开发证书"), ({"wanted": self.OTHER}, "没有取到.+核对一下 S5_TEAM")):
                with self.subTest(**given), self.assertRaisesRegex(monitor.PhoneError, said):
                    self.pretend(monitor.record, **given)

    def test_which_team_signs(self):
        def signed(**given) -> str:
            return next(x for c in self.install(**given)[1] if c[0] == "xcodebuild" for x in c if x.startswith("DEVELOPMENT_TEAM=")).split("=")[1]
        both = (self.OTHER, self.TEAM)
        self.assertEqual(signed(certificates=(self.TEAM, self.TEAM)), self.TEAM, "一个团队有几张证书，不用问")
        self.assertEqual(signed(certificates=both, expired=(self.OTHER,)), self.TEAM, "过期的不算")
        self.assertEqual([signed(certificates=both, wanted=team) for team in (*both, f" {self.TEAM} ")], [*both, self.TEAM])
        for given, said in (({"certificates": both}, f"{self.TEAM}、{self.OTHER}(.|\n)+S5_TEAM={self.TEAM} "), ({"certificates": both, "wanted": "TEAM000000"}, f"TEAM000000.+没有.+{self.TEAM}、{self.OTHER}"),
                            ({"wanted": self.OTHER}, f"{self.OTHER}.+没有.+{self.TEAM}"), ({"certificates": both, "expired": (self.OTHER,), "wanted": self.OTHER}, f"{self.OTHER}.+没有.+有的是：{self.TEAM}。"),
                            ({"expired": (self.TEAM,)}, "没有能用的开发证书"), ({"certificates": ()}, "没有能用的开发证书")):
            with self.subTest(**given), self.assertRaisesRegex(monitor.PhoneError, said):
                self.install(**given)

    def test_the_team_is_not_in_what_it_says(self):
        """报错常常会原样贴给别人看，里面的 App 标识带着团队号。"""
        name = f"s5-enhanced.monitor.{self.TEAM}"
        self.assertIn("系统说：打不开 s5-enhanced.monitor.<团队号>", self.install(launch=f"打不开 {name}")[0])
        for act, given in ((monitor.install, {"build": (65, f"error: No profiles for '{name}' were found\n")}), (monitor.install, {"build": (70, name)}), (monitor.install, {"put": f"装不下 {name}"}), (monitor.record, {})):
            with self.subTest(act=act.__name__, **given), self.assertRaises(monitor.PhoneError) as caught:
                self.pretend(act, **given)
            self.assertIn("s5-enhanced.monitor.<团队号>", str(caught.exception))
            self.assertNotIn(self.TEAM, str(caught.exception))

    def test_nobody_is_named_in_what_it_says(self):
        """签名出错时，Xcode 会写出证书和账号上的名字、邮箱，还有手机的名字。"""
        phone = self.phone()
        phone["deviceProperties"]["name"] = "张三的 iPhone"
        said = 'error: Provisioning profile "x" doesn\'t include signing certificate "Apple Development: 张三 (ABCDE12345)".\nerror: Unable to log in with account "zhang.san@example.com".\nerror: Device "张三的 iPhone" isn\'t registered.\n'
        with self.assertRaises(monitor.PhoneError) as caught:
            self.install(phones=[phone], build=(65, said))
        for secret in ("张三", "example.com", "ABCDE12345"):
            self.assertNotIn(secret, str(caught.exception))
        self.assertIn("Apple Development: <名字>", str(caught.exception))
        self.assertIn("打不开 <手机编号>、<手机编号>", self.install(launch="打不开 手机编号一、手机编号二")[0])
        for name, said, hidden in (("iPhone", "iPhone 锁屏了", "iPhone 锁屏了"), ("e", 'error: "e" 找不到 Icon60@2x.png', 'error: "<手机名>" 找不到 Icon60@2x.png')):       # 没有起过名字的；名字只有一个字母的
            self.assertEqual(monitor._hide(said, self.TEAM, {"deviceProperties": {"name": name}}), hidden)

    def test_without_xcode(self):
        """只有命令行工具，或者没有选中 Xcode：不是没有看到手机。"""
        said = subprocess.CompletedProcess([], 72, "", 'xcrun: error: unable to find utility "devicectl", not a developer tool or in PATH\n')
        with mock.patch.object(monitor.subprocess, "run", lambda *_, **__: said):
            self.assertRaisesRegex(monitor.PhoneError, "它在 Xcode 里.*xcode-select -s", monitor.record)

    def test_what_is_left_for_the_person(self):
        for wrong, said in (("its profile has not been explicitly trusted by the user", "VPN 与设备管理"), ("the device was not, or could not be, unlocked (Locked)", "手机锁着"), ("别的问题\n第二行", "系统说：别的问题")):
            self.assertIn(said, self.install(launch=wrong)[0])

    def test_why_it_could_not_be_installed(self):
        others = [self.phone(reality="simulated"), self.phone(kind="iPad"), self.phone(state="unavailable")]
        for given, said in (({"phones": others}, "没有看到 iPhone"), ({"phones": [self.phone(), self.phone()]}, "不止一部"), ({"phones": [self.phone(developer="disabled")]}, "开发者模式"), ({"expired": (self.TEAM,)}, "开发证书"),
                            ({"build": (65, "x.swift:1: error: 编不过\nx.swift:1: error: 编不过\n")}, "编不过"), ({"build": (70, "一行\n最后一行")}, "最后一行"), ({"put": "装不下"}, "装不下")):
            with self.subTest(said), self.assertRaisesRegex(monitor.PhoneError, said):
                self.install(**given)
        self.assertRaisesRegex(monitor.PhoneError, "没有这个文件$", self.pretend, monitor.record)
        wireless = self.phone(way="localNetwork")
        self.assertIn("已装到", self.install(phones=[*others, wireless])[0])
        self.assertIn("已装到", self.install(phones=[wireless, self.phone()])[0], "有接着线的就用接着线的那部")


if __name__ == "__main__":
    unittest.main()
