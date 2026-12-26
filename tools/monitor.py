"""iPhone 监视器在电脑上的那一半：同一份代码编成 Mac 程序，用来试连线、看界面、跑测试；再把 App 签好名装到 iPhone 上，或者把它写的连接记录取回来。

装到手机上用的是 Xcode 里登记的苹果账号。账号、团队和手机的编号都是当场问系统的，不写进仓库，也不打印出来；只有要用户选一个团队，或者 S5_TEAM 写得不对时，才列出团队号。"""
from __future__ import annotations

import json
import os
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
APP, APP_ID = "S5 监视器", "s5-enhanced.monitor"       # 标识后面还要接上团队号：一个标识只归一个团队，不接的话别人签不上名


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
    listed, wrong = _devicectl("list", "devices")
    if wrong.startswith("xcrun: error: "):              # 每台 Mac 都有 xcrun，管手机的工具在 Xcode 里：找不到时，是 xcrun 自己报错
        raise PhoneError("找不到管手机的工具，它在 Xcode 里。没有装 Xcode 的话，从 App Store 装好，打开一次，按提示装完附加组件；"
                         "已经装了，就运行 sudo xcode-select -s /Applications/Xcode.app。")
    found = [d for d in listed.get("devices", [])
             if of(d, "hardwareProperties", "deviceType") == "iPhone" and of(d, "hardwareProperties", "reality") == "physical" and of(d, "connectionProperties", "tunnelState") != "unavailable"]
    found = [d for d in found if of(d, "connectionProperties", "transportType") == "wired"] or found
    if len(found) != 1:
        raise PhoneError("看到不止一部 iPhone。用线接上要用的那一部，别的先拔掉。" if found else "没有看到 iPhone。用线接到这台电脑上，解锁；问要不要信任这台电脑时，点“信任”。")
    if of(found[0], "deviceProperties", "developerModeStatus") != "enabled":
        raise PhoneError("手机上的开发者模式没有打开：设置 → 隐私与安全（旧一点的系统叫“隐私与安全性”）→ 开发者模式，打开后手机会重启一次。")
    return found[0]


def record() -> Path:
    """手机上的连接记录，取一份到电脑上。手机上的不动。"""
    out, phone, team = ROOT / "build/monitor/link.log", _iphone(), _owner()
    check = "核对一下 S5_TEAM 写的是不是装它时用的团队号" if _wanted() else "是在别的电脑上装的，就写上那时用的团队号：S5_TEAM=团队号 ./s5 monitor --log"
    with tempfile.TemporaryDirectory() as folder:
        fresh = Path(folder) / out.name

        def copy(app: str) -> str:
            return _devicectl("device", "copy", "from", "--device", phone["identifier"], "--domain-type", "appDataContainer", "--domain-identifier", app, "--source", f"Documents/{out.name}", "--destination", fresh)[1]
        why = "这台电脑上没有开发证书，不知道它属于哪个团队"
        if team:
            why = "系统说：" + (_hide(copy(f"{APP_ID}.{team}"), team, phone) or "没有说明").splitlines()[0]
        if old := not fresh.exists():
            copy(APP_ID)                                # 旧的 App，标识里还没有团队号
            out = out.with_name("link-old.log")         # 以前取到的新的还留着
        if not fresh.exists():
            raise PhoneError(f"没有取到连接记录。先用 ./s5 monitor --phone 装好 App，在手机上打开用一次；{check}。{why}")
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(fresh, out)
    if old:
        raise PhoneError(f"新的 App 没有取到（{why}），取到的是旧 App 的记录，在 {out.relative_to(ROOT)}。\n"
                         f"App 换过标识。手机上还没有新的：先把旧的从手机上删掉（装好以后两个长得一样），运行 ./s5 monitor --phone 装上，打开用一次，再来取。\n已经有新的：再取一次；{check}。")
    return out


def _hide(said: str, team: str, phone: dict | None = None) -> str:
    """系统的报错里会带上 App 的标识，也就带上了团队号；签名、安装出错时，还有证书上的名字、账号的邮箱、手机的名字和编号。都抹掉：报错常常会原样贴给别人看。"""
    phone = phone or {}
    said = re.sub(r"((?:Apple|iPhone) (?:Development|Developer): )[^\"\n]*", r"\1<名字>", said)
    said = re.sub(r"[\w.+-]+@(?!\dx\b)[\w-]+\.[\w.-]+", "<邮箱>", said, flags=re.A)     # Icon60@2x.png 不是
    known = {team: "<团队号>", phone.get("identifier"): "<手机编号>", phone.get("hardwareProperties", {}).get("udid"): "<手机编号>", phone.get("deviceProperties", {}).get("name"): "<手机名>"}
    for secret, name in known.items():
        if secret and secret != "iPhone":               # 没有起过名字的手机就叫 iPhone。名字很短的，不能把别的词里的那一段也换掉
            said = re.sub(rf"(?<![A-Za-z0-9]){re.escape(secret)}(?![A-Za-z0-9])", name, said)
    return said


def _teams() -> tuple[set[str], set[str]]:
    """这台电脑上的开发证书属于哪些团队：有效的，和已经不能用的。证书和账号都由 Xcode 管。"""
    def text(*command, given: str = "") -> str:
        return subprocess.run(command, input=given, capture_output=True, text=True, errors="replace").stdout
    valid = set(re.findall(r"\b[0-9A-F]{40}\b", text("security", "find-identity", "-v", "-p", "codesigning")))
    good, bad = set(), set()
    for pem in re.findall(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", text("security", "find-certificate", "-a", "-c", "Apple Development", "-p"), re.S):
        about = text("openssl", "x509", "-noout", "-subject", "-fingerprint", "-sha1", given=pem)
        print_, team = re.search(r"Fingerprint=([0-9A-F:]+)", about), re.search(r"\bOU ?= ?(\w+)", about)
        if print_ and team:
            (good if print_.group(1).replace(":", "") in valid else bad).add(team.group(1))
    return good, bad


def _wanted() -> str:
    """用户指定的团队。"""
    return os.environ.get("S5_TEAM", "").strip()


def _only(teams: set[str]) -> str | None:
    """只有一个就是它，有几个要用户选。"""
    if len(teams) > 1:
        raise PhoneError(f"这台电脑上有几个团队的开发证书：{'、'.join(sorted(teams))}。\n要用哪一个，写在命令前面，例如 S5_TEAM={min(teams)} ./s5 monitor --phone；用 --log 取记录时也要写同一个。\n分不清的话，在“钥匙串访问”里打开证书，“组织单位”就是团队号。")
    return next(iter(teams), None)


def _owner() -> str | None:
    """手机上的 App 属于哪个团队，不知道就没有。取记录不用签名，证书过期了也认得出来；用户指定了就照他的，App 说不定是在别的电脑上装的。"""
    if wanted := _wanted():
        return wanted
    good, bad = _teams()
    return _only(good or bad)


def _team() -> str:
    """用哪个团队签名：看有效的开发证书属于谁。"""
    (teams, _), wanted = _teams(), _wanted()
    if not teams:
        raise PhoneError("这台电脑上没有能用的开发证书。打开 Xcode → Settings → Apple Accounts，登录 Apple ID（免费的就行），再在 Manage Certificates 里加一个 Apple Development。")
    if wanted and wanted not in teams:
        raise PhoneError(f"S5_TEAM 写的是 {wanted}，这台电脑上没有这个团队的有效开发证书。有的是：{'、'.join(sorted(teams))}。")
    return wanted or _only(teams)


def _version() -> str:
    """手机 App 现在是哪一版：最后改过它的那次提交，之后又改过、还没有提交的，后面加一个 +。"""
    def git(*args) -> str:
        return subprocess.run(["git", "-C", str(ROOT), *args, "--", "monitor/S5Monitor", "monitor/Info.plist"], capture_output=True, text=True, errors="replace").stdout.strip()
    return git("log", "-1", "--format=%h") + ("+" if git("status", "--porcelain") else "")


def install() -> list[str]:
    """编译、签名、装到接着的 iPhone 上，再打开。免费账号签的只能用 7 天，到期再来一次。"""
    if not swift.sdk("iphoneos"):
        raise PhoneError("找不到 iPhone 的开发包，编不出手机上的程序。没有装 Xcode 的话，从 App Store 装好，打开一次，按提示装完附加组件；"
                         "已经装了，就运行 sudo xcode-select -s /Applications/Xcode.app。")
    phone, team, build = _iphone(), _team(), ROOT / "build/monitor-phone"
    app_id = f"{APP_ID}.{team}"
    r = subprocess.run(["xcodebuild", "-project", str(HOME / "S5Monitor.xcodeproj"), "-scheme", "S5Monitor", "-configuration", "Release", "-destination", f"id={phone['hardwareProperties']['udid']}",
                        "-derivedDataPath", str(build), "-allowProvisioningUpdates", "-allowProvisioningDeviceRegistration", f"DEVELOPMENT_TEAM={team}", f"PRODUCT_BUNDLE_IDENTIFIER={app_id}", f"S5_BUILD={_version()}", "build"], capture_output=True, text=True, errors="replace")
    if r.returncode:
        said = _hide(r.stdout + r.stderr, team, phone)
        why = list(dict.fromkeys(re.findall(r"error: (.+)", said))) or said.strip().split("\n")[-5:]
        raise PhoneError("没有编译好，或者没有签上名：\n  " + "\n  ".join(why[:6]))
    app = build / "Build/Products/Release-iphoneos/S5Monitor.app"
    _, wrong = _devicectl("device", "install", "app", "--device", phone["identifier"], app)
    if wrong:
        raise PhoneError(f"签好了名，但没有装上：\n{_hide(wrong, team, phone)}")
    profile = plistlib.loads(subprocess.run(["security", "cms", "-D", "-i", str(app / "embedded.mobileprovision")], capture_output=True).stdout)
    until = profile["ExpirationDate"].replace(tzinfo=timezone.utc).astimezone()
    lines = [f"已装到 iPhone：{APP}，能用到 {until:%Y-%m-%d %H:%M}。到期以后接上手机，再运行一次同样的命令。"]
    _, wrong = _devicectl("device", "process", "launch", "--device", phone["identifier"], app_id)
    if "trusted" in wrong:
        lines.append("还差一步，只有第一次要做：手机上 设置 → 通用 → VPN 与设备管理 → 点“开发者 App”下面自己的账号 → 信任。然后就能打开了。")
    elif "ocked" in wrong:
        lines.append(f"手机锁着，没有替你打开。解锁以后点“{APP}”。")
    else:
        lines.append(f"没有替你打开，请在手机上点“{APP}”。系统说：{_hide(wrong, team, phone).splitlines()[0]}" if wrong else "已经在手机上打开了。")
    return lines
