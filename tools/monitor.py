"""iPhone 监视器在电脑上的那一半：同一份代码编成 Mac 程序，用来试连线、看界面、跑测试；再把 App 签好名装到 iPhone 上，或者把它写的连接记录取回来。

装到手机上用的是 Xcode 里登记的苹果账号。账号、团队和手机的编号都是当场问系统的，不写进仓库，也不打印出来。"""
from __future__ import annotations

import json
import plistlib
import re
import shutil
import subprocess
import tempfile
from datetime import timezone
from pathlib import Path

from . import swift

ROOT = Path(__file__).resolve().parent.parent
HOME = ROOT / "monitor"
MAC, PHONE = "arm64-apple-macos14.0", "arm64-apple-ios17.0"
APP, APP_ID = "S5 监视器", "s5-enhanced.monitor"


class PhoneError(RuntimeError):
    pass


def _app(*without: str) -> list[Path]:
    return [p for p in sorted((HOME / "S5Monitor").glob("*.swift")) if p.stem not in without]


def mac() -> Path:
    """Mac 版，整个 App。"""
    return swift.program("monitor", _app(), "-parse-as-library", "-target", MAC)


def phone() -> Path | None:
    """iPhone 版，只为确认能编译和链接；没有装 Xcode 就跳过。"""
    return swift.program("monitor-iphone", _app(), "-parse-as-library", "-target", PHONE, platform="iphoneos") if swift.sdk("iphoneos") else None


def checks() -> Path:
    """协议和状态的测试，对着假相机。不优化，编得快得多；正式的编法由上面两个试。"""
    return swift.program("monitor-checks", [*_app("S5MonitorApp"), *(HOME / f"Tests/{name}.swift" for name in ("FakeCamera", "FakeDevice", "main"))], "-Onone", "-target", MAC)


def shots(folder: Path) -> list[Path]:
    """各种状态的界面截图。"""
    folder.mkdir(parents=True, exist_ok=True)
    tool = swift.program("monitor-shots", [*_app("S5MonitorApp"), HOME / "Tests/FakeCamera.swift", HOME / "Tests/Shots.swift"], "-parse-as-library", "-target", MAC)
    r = subprocess.run([str(tool), str(folder)], capture_output=True, text=True, check=True)
    return [Path(x) for x in r.stdout.split("\n") if x]


def _devicectl(*args) -> tuple[dict, str]:
    """苹果管真机的工具。返回它给的结果，和没做成时它说的话。"""
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "out.json"
        r = subprocess.run(["xcrun", "devicectl", *map(str, args), "--timeout", "90", "--json-output", str(out)], capture_output=True, text=True, errors="replace")
        return json.loads(out.read_text(encoding="utf-8")).get("result", {}) if out.exists() else {}, "" if r.returncode == 0 else r.stderr.strip() or "没有说明"


def _iphone() -> dict:
    """接着的那部 iPhone。"""
    def of(d: dict, group: str, key: str):
        return d.get(group, {}).get(key)
    found = [d for d in _devicectl("list", "devices")[0].get("devices", [])
             if of(d, "hardwareProperties", "deviceType") == "iPhone" and of(d, "hardwareProperties", "reality") == "physical" and of(d, "connectionProperties", "tunnelState") != "unavailable"]
    found = [d for d in found if of(d, "connectionProperties", "transportType") == "wired"] or found
    if len(found) != 1:
        raise PhoneError("接着不止一部 iPhone，只留要用的那一部。" if found else "没有看到 iPhone。用线接到这台电脑上，解锁；问要不要信任这台电脑时，点“信任”。")
    if of(found[0], "deviceProperties", "developerModeStatus") != "enabled":
        raise PhoneError("手机上的开发者模式没有打开：设置 → 隐私与安全性 → 开发者模式，打开后手机会重启一次。")
    return found[0]


def record() -> Path:
    """手机上的连接记录，取一份到电脑上。手机上的不动。"""
    out = ROOT / "build/monitor/link.log"
    with tempfile.TemporaryDirectory() as folder:
        fresh = Path(folder) / out.name
        _, wrong = _devicectl("device", "copy", "from", "--device", _iphone()["identifier"], "--domain-type", "appDataContainer", "--domain-identifier", APP_ID, "--source", f"Documents/{out.name}", "--destination", fresh)
        if not fresh.exists():
            raise PhoneError(f"没有取到连接记录。先用 ./s5 monitor --phone 装好 App，在手机上打开用一次。系统说：{wrong.splitlines()[0] if wrong else '没有说明'}")
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(fresh, out)
    return out


def _team() -> str:
    """开发证书属于哪个团队。证书和账号都由 Xcode 管。"""
    def text(*command, given: str = "") -> str:
        return subprocess.run(command, input=given, capture_output=True, text=True, errors="replace").stdout
    valid = set(re.findall(r"\b[0-9A-F]{40}\b", text("security", "find-identity", "-v", "-p", "codesigning")))
    for pem in re.findall(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", text("security", "find-certificate", "-a", "-c", "Apple Development", "-p"), re.S):
        about = text("openssl", "x509", "-noout", "-subject", "-fingerprint", "-sha1", given=pem)
        print_, team = re.search(r"Fingerprint=([0-9A-F:]+)", about), re.search(r"\bOU ?= ?(\w+)", about)
        if print_ and team and print_.group(1).replace(":", "") in valid:
            return team.group(1)
    raise PhoneError("这台电脑上没有能用的开发证书。打开 Xcode → Settings → Apple Accounts，登录 Apple ID（免费的就行），再在 Manage Certificates 里加一个 Apple Development。")


def _version() -> str:
    """手机 App 现在是哪一版：最后改过它的那次提交，之后又改过、还没有提交的，后面加一个 +。"""
    def git(*args) -> str:
        return subprocess.run(["git", "-C", str(ROOT), *args, "--", "monitor/S5Monitor", "monitor/Info.plist"], capture_output=True, text=True, errors="replace").stdout.strip()
    return git("log", "-1", "--format=%h") + ("+" if git("status", "--porcelain") else "")


def install() -> list[str]:
    """编译、签名、装到接着的 iPhone 上，再打开。免费账号签的只能用 7 天，到期再来一次。"""
    if not swift.sdk("iphoneos"):
        raise PhoneError("没有装 Xcode，编不出 iPhone 的程序。")
    phone, team, build = _iphone(), _team(), ROOT / "build/monitor-phone"
    r = subprocess.run(["xcodebuild", "-project", str(HOME / "S5Monitor.xcodeproj"), "-scheme", "S5Monitor", "-configuration", "Release", "-destination", f"id={phone['hardwareProperties']['udid']}",
                        "-derivedDataPath", str(build), "-allowProvisioningUpdates", "-allowProvisioningDeviceRegistration", f"DEVELOPMENT_TEAM={team}", f"S5_BUILD={_version()}", "build"], capture_output=True, text=True, errors="replace")
    if r.returncode:
        why = list(dict.fromkeys(re.findall(r"error: (.+)", r.stdout + r.stderr))) or (r.stdout + r.stderr).strip().split("\n")[-5:]
        raise PhoneError("没有编译好，或者没有签上名：\n  " + "\n  ".join(why[:6]))
    app = build / "Build/Products/Release-iphoneos/S5Monitor.app"
    _, wrong = _devicectl("device", "install", "app", "--device", phone["identifier"], app)
    if wrong:
        raise PhoneError(f"签好了名，但没有装上：\n{wrong}")
    profile = plistlib.loads(subprocess.run(["security", "cms", "-D", "-i", str(app / "embedded.mobileprovision")], capture_output=True).stdout)
    until = profile["ExpirationDate"].replace(tzinfo=timezone.utc).astimezone()
    lines = [f"已装到 iPhone：{APP}，能用到 {until:%Y-%m-%d %H:%M}。到期以后接上手机，再运行一次同样的命令。"]
    _, wrong = _devicectl("device", "process", "launch", "--device", phone["identifier"], APP_ID)
    if "trusted" in wrong:
        lines.append("还差一步，只有第一次要做：手机上 设置 → 通用 → VPN 与设备管理 → 点“开发者 App”下面自己的账号 → 信任。然后就能打开了。")
    elif "ocked" in wrong:
        lines.append(f"手机锁着，没有替你打开。解锁以后点“{APP}”。")
    else:
        lines.append(f"没有替你打开，请在手机上点“{APP}”。系统说：{wrong.splitlines()[0]}" if wrong else "已经在手机上打开了。")
    return lines
