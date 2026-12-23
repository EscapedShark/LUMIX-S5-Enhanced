"""命令入口。"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def cmd_build(args) -> int:
    """构建 build/card/S5_MOD.BIN"""
    from . import build, layout
    i = build.build()
    print(f"{i['build']}：{layout.PROGRAM_FILE} {i['file']:,} 字节（启动段 {i['boot']}，主程序 {i['main']:,}），变量 {i['variables']:,} 字节")
    print(f"SHA-256 {i['sha256']}")
    return 0


def _classes(path: Path) -> list[str]:
    """文件里的每一组测试。由 unittest 自己找：按写法去猜会漏，漏掉一组，结果还是“全部通过”。"""
    import unittest
    module = f"tests.{path.stem}"

    def kinds(suite):
        for t in suite:
            yield from kinds(t) if isinstance(t, unittest.TestSuite) else (type(t),)
    found = dict.fromkeys(kinds(unittest.defaultTestLoader.loadTestsFromName(module)))
    return [f"{module}.{c.__name__}" if c.__module__ == module else module for c in found]      # 文件本身有错时整个去跑，好看到原因


def cmd_test(args) -> int:
    """构建并运行全部测试；可以只写文件名的一部分，如 ./s5 test menu"""
    if cmd_build([]):
        return 1
    from . import base
    base.ensure(ROOT / "build/base")            # 并行之前先备好
    files = [p for p in sorted((ROOT / "tests").glob("test_*.py")) if not args or any(a in p.stem for a in args)]
    jobs = [c for p in files for c in _classes(p)]
    started = time.time()

    def one(name):
        r = subprocess.run([sys.executable, "-m", "unittest", name], cwd=ROOT, capture_output=True, text=True)
        n = re.search(r"Ran (\d+) test", r.stderr)
        return name, r.returncode, int(n.group(1)) if n else 0, r.stderr

    total, failed = 0, []
    with ThreadPoolExecutor(max(2, (os.cpu_count() or 4) - 2)) as pool:
        for name, code, n, err in pool.map(one, jobs):
            total += n
            print(f"  {'通过' if code == 0 else '失败'}  {name.split('.', 1)[1]}（{n}）")
            if code:
                failed.append((name, err))
    for name, err in failed:
        print(f"\n==== {name}\n{err.strip()}")
    print(f"\n{total} 项测试，{len(failed)} 组失败，{time.time() - started:.1f} 秒")
    return 1 if failed or not total else 0


def cmd_base(args) -> int:
    """重新生成底座固件（只在需要重刷时使用），必须与已刷版本逐字节一致"""
    from . import base
    base.build(ROOT / "build/base")
    print("build/base/S5___V30.bin 与已刷底座逐字节一致")
    return 0


def cmd_docs(args) -> int:
    """由功能目录重新生成 docs/features.md"""
    from . import docs
    (ROOT / "docs/features.md").write_text(docs.features(), encoding="utf-8")
    print("docs/features.md 已更新")
    return 0


def cmd_shots(args) -> int:
    """在相机模型里截下菜单的每个画面，放到 build/shots"""
    if cmd_build([]):
        return 1
    from . import shots
    made = shots.take(ROOT / "build/shots")
    print(f"{len(made)} 张截图在 build/shots")
    return 0


def cmd_card(args) -> int:
    """写卡：./s5 card /Volumes/卡名 [--no-backup | --wipe]。--wipe 先清空整张卡，不能恢复"""
    flags, names = {a for a in args if a.startswith("--")}, [a for a in args if not a.startswith("--")]
    if len(names) != 1 or flags - {"--no-backup", "--wipe"}:
        print("用法：./s5 card /Volumes/卡名 [--no-backup | --wipe]", file=sys.stderr)
        return 2
    if cmd_build([]):
        return 1
    from . import card
    volume = Path(names[0])
    if "--wipe" in flags:
        print("\n".join(card.wipe(volume)))
    print("\n".join(card.write(volume, backup_first=not flags)))
    return 0


def cmd_lut(args) -> int:
    """自定义 LUT：./s5 lut <.cube 文件或文件夹>… /Volumes/卡名 [--vlog | --rec709]。最多 8 个，代替卡上原有的"""
    if args[:1] == ["--check"]:
        if len(args) != 4:
            print("用法：./s5 lut --check <没开 LUT 的照片> <开着的照片> <LUT 的名称或 .cube>。两张要拍同一个场景，曝光和白平衡相同", file=sys.stderr)
            return 2
        from . import lut_check
        print("\n".join(lut_check.compare(Path(args[1]), Path(args[2]), args[3])))
        return 0
    flags, names = {a for a in args if a.startswith("--")}, [Path(a) for a in args if not a.startswith("--")]
    if len(names) < 2 or flags - {"--vlog", "--rec709"} or len(flags) > 1:
        print("用法：./s5 lut <.cube 文件或文件夹>… /Volumes/卡名 [--vlog | --rec709]\n"
              "是不是给 V-Log 画面做的，由文件名、标题和灰阶判断；判断得不对时用后面的参数指定。", file=sys.stderr)
        return 2
    from . import card
    data, lines = card.convert_luts(names[:-1], ("--vlog" in flags) if flags else None)
    print("\n".join(lines))
    print("\n".join(card.write_luts(names[-1], data)))
    return 0


def cmd_live(args) -> int:
    """实况照片：./s5 live <视频>… [照片.JPG] [--at 秒] [--android] [--to 文件夹]。最适合 6K/4K 预连拍"""
    usage = ("用法：./s5 live <视频>… [照片.JPG] [--at 秒] [--android] [--to 文件夹]\n"
             "  照片    用它做静帧，只能配一段视频；不写就从视频里取一帧\n"
             "  --at    静帧在视频的第几秒，默认正中间\n"
             "  --android  另做一份安卓动态照片\n"
             "  --to    放到哪里，默认“图片/S5 实况”")
    from . import live
    files, at, android, folder, rest = [], None, False, Path.home() / "Pictures/S5 实况", list(args)
    try:
        while rest:
            a = rest.pop(0)
            if a == "--at":
                at = float(rest.pop(0))
            elif a == "--to":
                folder = Path(rest.pop(0))
            elif a == "--android":
                android = True
            elif a.startswith("--"):
                raise ValueError
            else:
                files.append(Path(a))
        photos = [p for p in files if p.suffix.lower() in live.PHOTOS]
        videos = [p for p in files if p.suffix.lower() in live.VIDEOS]
        if not videos or len(photos) + len(videos) != len(files) or len(photos) > 1 or (photos and len(videos) > 1) or (at is not None and at < 0):
            raise ValueError
    except (ValueError, IndexError):
        print(usage, file=sys.stderr)
        return 2
    missing = [str(p) for p in files if not p.is_file()]
    if missing:
        raise live.LiveError(f"没有找到 {'、'.join(missing)}")
    for video in videos:
        print("\n".join(live.make(video, folder, photos[0] if photos else None, at, android)))
    print(f"\n在 {folder}。iPhone：把 JPG 和 MOV 一起选中，拖进 Mac 的“照片”，会合成一张实况照片。" + ("\n安卓：把 _MP.jpg 原样传到手机，不要经过会压缩图片的软件。" if android else ""))
    return 0


def cmd_monitor(args) -> int:
    """iPhone 监视器：相机接到电脑上看取景画面；--phone 把 App 装到接着的 iPhone 上；--log 取手机上的连接记录；--shots 只截界面"""
    from . import monitor
    if args == ["--shots"]:
        print("\n".join(str(p.relative_to(ROOT)) for p in monitor.shots(ROOT / "build/monitor")))
        return 0
    if args == ["--phone"]:
        print("在编译、签名、安装，大约半分钟。手机别拔，保持解锁。", flush=True)
        print("\n".join(monitor.install()))
        return 0
    if args == ["--log"]:
        path = monitor.record()
        print("\n".join(path.read_text(encoding="utf-8").splitlines()[-150:]) + f"\n\n全部记录在 {path.relative_to(ROOT)}")
        return 0
    if args:
        print("用法：./s5 monitor [--phone | --log | --shots]", file=sys.stderr)
        return 2
    app = monitor.mac()
    print("窗口已打开。相机的 USB 模式选 PC(Tether)，再插线。下面是连接记录，关掉窗口就结束。")
    return subprocess.run([str(app)]).returncode


def cmd_install(args) -> int:
    """首次安装写卡：./s5 install /Volumes/卡名 [--no-backup]。另写底座和程序，不改设置"""
    flags, names = {a for a in args if a.startswith("--")}, [a for a in args if not a.startswith("--")]
    if len(names) != 1 or flags - {"--no-backup"}:
        print("用法：./s5 install /Volumes/卡名 [--no-backup]", file=sys.stderr)
        return 2
    if cmd_build([]):
        return 1
    from . import card, install
    install.ensure_base()
    lines, card_info = card.write_install(Path(names[0]), backup_first="--no-backup" not in flags)
    print("\n".join(lines))
    install.save_ready(card_info)
    print("\n安装卡已就绪。下一步：把卡插回相机卡槽 1，进入 USB 服务模式，运行 ./s5 unlock。\n"
          "unlock 默认只读检查；确认后加 --apply 才会解锁本次开机。")
    return 0


def cmd_unlock(args) -> int:
    """首次安装解锁：./s5 unlock 只读检查；./s5 unlock --apply 临时打开本次开机的更新入口"""
    flags, names = {a for a in args if a.startswith("--")}, [a for a in args if not a.startswith("--")]
    if names or flags - {"--apply"}:
        print("用法：./s5 unlock [--apply]", file=sys.stderr)
        return 2
    from . import install, service
    with service.Link() as link:
        before = install.inspect(link)
        print(install.report(before))
        if not before.anchors_ok:
            print("\n没有修改相机：固件锚点不匹配，只支持原厂 V2.90。")
            return 1
        if before.wireless:
            print("\n没有修改相机：先在相机里关闭 Wi-Fi 和蓝牙，再重新进入服务模式。")
            return 1
        if before.base.kind == "compatible":
            print("\n底座已经兼容，不需要首次解锁。正常关机，换上 s5-enhanced 的 S5_MOD.BIN 即可。")
            return 0
        if before.base.kind != "stock":
            print("\n没有修改相机：底座状态不明，不猜着刷。")
            return 1
        if "--apply" not in flags:
            print("\n只读检查通过，没有修改相机。下一步：./s5 unlock --apply")
            return 0
        install.require_ready()
        print("\n开始写入本次开机的临时解锁标记（不会刷写底座）：")
        print("\n".join(install.unlock(link)))
        print("\n现在只拔 USB 线，保持相机开机：MENU → 设置 → 版本显示 → 固件更新（名字也可能是“版本升级”）。\n"
              "更新完成前不要关机、取电池或拔卡。")
    return 0


def cmd_rescue(args) -> int:
    """制作救砖卡：./s5 rescue <官方 V2.90 的 S5___V29.bin> /Volumes/卡名"""
    if len(args) != 2:
        print("用法：./s5 rescue <官方 V2.90 的 S5___V29.bin> /Volumes/卡名", file=sys.stderr)
        return 2
    from . import rescue
    print("\n".join(rescue.write_rescue_card(Path(args[1]), Path(args[0]))))
    return 0


def cmd_cam(args) -> int:
    """只读查看相机状态（USB 服务模式）；./s5 cam <文件>.csv 顺便存下最后几秒录像的逐帧对焦；./s5 cam <地址> <字节数> <文件> 另存一段内存"""
    from . import camera
    if len(args) not in (0, 3) and not (len(args) == 1 and args[0].endswith(".csv")):
        print("用法：./s5 cam，或 ./s5 cam <文件>.csv，或 ./s5 cam <十六进制地址> <字节数> <文件>", file=sys.stderr)
        return 2
    with camera.Link() as link:
        if len(args) == 3:
            Path(args[2]).write_bytes(link.read(int(args[0], 16), int(args[1], 0)))
            return 0
        print(camera.report(link.read))
        if args:
            rows = (camera.FOCUS_COLUMNS, *camera.focus_frames(link.read))
            Path(args[0]).write_text("".join(",".join(map(str, r)) + "\n" for r in rows), encoding="utf-8-sig")        # 带标记，表格软件才认得出中文
    return 0


COMMANDS = {k[4:]: v for k, v in list(globals().items()) if k.startswith("cmd_")}


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print("用法：./s5 <命令>\n")
        for k, f in COMMANDS.items():
            print(f"  {k:8s}{f.__doc__}")
        return 2
    from .camera import CameraError
    from .card import CardError
    from .generate import CatalogError
    from .live import LiveError
    from .lut import LutError
    from .monitor import PhoneError
    from .swift import SwiftError
    from .toolchain import BuildError
    try:
        return COMMANDS[sys.argv[1]](sys.argv[2:])
    except (BuildError, CatalogError, CardError, CameraError, LiveError, LutError, PhoneError, SwiftError) as e:
        print(f"没有完成：{e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
