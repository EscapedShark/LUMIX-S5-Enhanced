"""命令入口。"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from .host import PACKED, WINDOWS, system

ROOT = Path(__file__).resolve().parent.parent
S5, CARD, SPACES = system.S5, system.CARD, system.SPACES
MAC_ONLY = {"live", "monitor", "focus"}                     # 用的是苹果的系统功能
NOT_YET = {"cam", "install", "unlock", "base"}              # Windows 上还没有做：要装 USB 驱动，要换掉只有 Mac 能用的加密工具
FOR_SOURCE = {"build", "test", "docs", "shots"}             # 改代码的人才用得上，打包好的 s5.exe 里没有
UPDATE = "只拔 USB 线，保持相机开机：MENU → 设置 → 版本显示 → 固件更新（名字也可能是“版本升级”）。\n更新完成前不要关机、取电池或拔卡。"


@contextmanager
def _one_at_a_time(folder: Path):
    """同一时间只有一个命令在构建：中间文件的名字是固定的，两边一起写，就会读到对方写了一半的。进程没了，系统会自己放开这把锁。"""
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / ".lock", "w") as lock:
        if not system.lock(lock, wait=False):
            print("另一个命令正在构建，等它做完……", flush=True)
            system.lock(lock, wait=True)
        yield


def cmd_build(args) -> int:
    """构建 build/card/S5_MOD.BIN"""
    from . import layout
    if PACKED:                      # 程序已经编好，放在包里
        i = json.loads((ROOT / "build/build.json").read_text(encoding="utf-8"))
    else:
        from . import build
        with _one_at_a_time(ROOT / "build"):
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
    files = [p for p in sorted((ROOT / "tests").glob("test_*.py")) if not args or any(a in p.stem for a in args)]
    if not files:
        print(f"没有文件名里含“{'”或“'.join(args)}”的测试", file=sys.stderr)
        return 1
    if cmd_build([]):
        return 1
    from . import base
    base.ensure(ROOT / "build/base")            # 并行之前先备好
    jobs = [c for p in files for c in _classes(p)]
    started = time.time()

    def one(name):
        """跑一组：（名字，返回值，跑了几项，跳过的每一项是为什么，输出）。

        逐项数，不用最后那行 Ran N：它算不算跳过的，每一版 Python 不一样。"""
        r = subprocess.run([sys.executable, "-m", "unittest", "-v", name], cwd=ROOT, capture_output=True, text=True, env={**os.environ, "PYTHON_COLORS": "0"})
        ended = re.findall(r"^(?:.* \.\.\. )?(ok|FAIL|ERROR|expected failure|unexpected success|skipped .*)$", r.stderr, re.M)
        skipped = [end[9:-1] for end in ended if end.startswith("skipped ")]
        return name, r.returncode, len(ended) - len(skipped), skipped, r.stderr

    total, left_out, failed = 0, 0, []
    with ThreadPoolExecutor(max(2, (os.cpu_count() or 4) - 2)) as pool:
        for name, code, n, skipped, err in pool.map(one, jobs):
            total += n
            left_out += len(skipped)
            why = "，".join(dict.fromkeys(skipped))
            if skipped and not n and not code:
                print(f"  跳过  {name.split('.', 1)[1]}（{len(skipped)}）：{why}")
            else:
                print(f"  {'失败' if code else '通过'}  {name.split('.', 1)[1]}（{n}{f'，另跳过 {len(skipped)}：{why}' if skipped else ''}）")
            if code:
                failed.append((name, err[max(0, err.find("=" * 70)):]))         # 前面逐项列的名字不用再看
    for name, err in failed:
        print(f"\n==== {name}\n{err.strip()}")
    print(f"\n跑了 {total} 项测试，跳过 {left_out} 项，{len(failed)} 组失败，{time.time() - started:.1f} 秒")
    return 1 if failed or not total + left_out else 0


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
        print(f"用法：{S5} card {CARD} [--no-backup | --wipe]\n"
              "  --no-backup  不备份卡上原来的程序和设置\n"
              "  --wipe       先清空整张卡，设置和自己的 LUT 也删掉，不备份，不能恢复。有照片、视频，或者 DCIM 里有任何文件时不清"
              + (f"\n{SPACES}" if len(names) > 1 else ""), file=sys.stderr)
        return 2
    if cmd_build([]):
        return 1
    from . import card
    volume = system.volume(names[0])
    if "--wipe" in flags:
        print("\n".join(card.wipe(volume)))
    print("\n".join(card.write(volume, backup_first=not flags)))
    return 0


def cmd_lut(args) -> int:
    """自定义 LUT：./s5 lut <.cube 文件或文件夹>… /Volumes/卡名 [--vlog | --rec709]。最多 8 个，代替卡上原有的；./s5 lut --check 用两张实拍照片核对"""
    if args[:1] == ["--check"]:
        if len(args) != 4:
            print(f"用法：{S5} lut --check <没开 LUT 的照片> <开着的照片> <LUT 的名称或 .cube>。两张要拍同一个场景，曝光和白平衡相同"
                  + (f"\n{SPACES}" if len(args) > 4 else ""), file=sys.stderr)
            return 2
        from . import lut_check
        print("\n".join(lut_check.compare(Path(args[1]), Path(args[2]), args[3])))
        return 0
    flags, names = {a for a in args if a.startswith("--")}, [system.volume(a) for a in args if not a.startswith("--")]
    if len(names) < 2 or names[-1].suffix.lower() == ".cube" or flags - {"--vlog", "--rec709"} or len(flags) > 1:
        print(f"用法：{S5} lut <.cube 文件或文件夹>… {CARD} [--vlog | --rec709]\n"
              "是不是给 V-Log 画面做的，由文件名、标题和灰阶判断；判断得不对时用后面的参数指定。\n"
              f"核对相机里的 LUT：{S5} lut --check", file=sys.stderr)
        return 2
    from . import card
    cut = len(names) > 2 and not all(map(os.path.exists, names))        # 名字在空格那里断开，就会多出不存在的来
    try:
        data, lines = card.convert_luts(names[:-1], ("--vlog" in flags) if flags else None)
        print("\n".join(lines))
        print("\n".join(card.write_luts(names[-1], data)))
    except card.CardError as e:
        if cut:
            raise card.CardError(f"{e}\n{SPACES}") from None
        raise
    return 0


def cmd_live(args) -> int:
    """实况照片：./s5 live <视频>… [照片.JPG] [--at 秒] [--android] [--to 文件夹]。最适合 6K/4K 照片的“快门前连拍”"""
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
    if missing and len(videos) == 1:
        raise live.LiveError(f"没有找到 {'、'.join(missing)}" + ("" if all(p.is_absolute() for p in files) else f"。{system.WHERE}"))
    if len(videos) > 1:                                     # 这两步不成，哪一段都做不成，不用一段一段地报
        folder.mkdir(parents=True, exist_ok=True)
        live.helper()
    left = []
    for video in videos:
        try:
            if str(video) in missing:
                raise live.LiveError("没有找到这个文件")
            print("\n".join(live.make(video, folder, photos[0] if photos else None, at, android)))
        except (live.LiveError, OSError) as e:
            if len(videos) == 1:
                raise
            why = _said(e) if isinstance(e, OSError) else str(e)
            left.append(f"{video.name}：{why.removeprefix(f'{video.name}：')}")
    if len(left) < len(videos):
        print(f"\n在 {_plain(str(folder))}。iPhone：把 JPG 和 MOV 一起选中，拖进 Mac 的“照片”，会合成一张实况照片。" + ("\n安卓：把 _MP.jpg 原样传到手机，不要经过会压缩图片的软件。" if android else ""))
    if left:
        print(_plain(f"\n有 {len(left)} 段没有做：\n  " + "\n  ".join(left)), file=sys.stderr)
    return 1 if left else 0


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
    """首次安装写卡：./s5 install /Volumes/卡名 [--no-backup]。把底座和程序写到卡上，不改设置"""
    flags, names = {a for a in args if a.startswith("--")}, [a for a in args if not a.startswith("--")]
    if len(names) != 1 or flags - {"--no-backup"}:
        print(f"用法：{S5} install {CARD} [--no-backup]" + (f"\n{SPACES}" if len(names) > 1 else ""), file=sys.stderr)
        return 2
    if cmd_build([]):
        return 1
    from . import card, install
    install.ensure_base()
    lines, card_info = card.write_install(system.volume(names[0]), backup_first="--no-backup" not in flags)
    print("\n".join(lines))
    install.save_ready(card_info)
    print("\n安装卡已就绪。接下来（细节见 docs/first-install.md）：\n"
          "  1. 把卡插回相机卡槽 1。在相机里关掉 Wi-Fi 和蓝牙，然后关机。\n"
          "  2. 驱动拨盘转到单拍，模式拨盘转到 P，按住 ▶ 和 AF-ON 开机，再接 USB 线。\n"
          "  3. 运行 ./s5 unlock。它只读检查，不改相机；通过以后，再运行 ./s5 unlock --apply。")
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
            print("\n没有修改相机：它的固件和原厂 V2.90 对不上，这里只支持 DC-S5 的 V2.90。固件版本在相机的“设置 → 版本显示”里看。")
            return 1
        if before.wireless:
            print("\n没有修改相机：先在相机里关闭 Wi-Fi 和蓝牙，再重新进入服务模式。")
            return 1
        if before.base.kind == "compatible":
            print("\n底座已经装好，不需要首次解锁。拔下 USB 线，相机正常关机，把卡插到读卡器，运行 ./s5 card /Volumes/卡名；装回相机后取一次电池，新程序才会载入。")
            return 0
        if before.base.kind != "stock":
            print("\n没有修改相机：认不出它的底座，不猜着刷。提 issue 时请附上上面这几行。")
            return 1
        if "--apply" not in flags:
            if before.unlocked:
                install.require_ready()             # 接着就要去更新了：要先知道卡上的是这台电脑写好的那一份
            print("\n只读检查通过，没有修改相机。" + (f"这次开机已经解锁了，直接去更新。{UPDATE}" if before.unlocked else "下一步：./s5 unlock --apply"))
            return 0
        install.require_ready()
        if not before.unlocked:
            print("\n开始写入本次开机的临时解锁标记（不会刷写底座）：")
        print("\n".join(install.unlock(link)))
        print(f"\n现在{UPDATE}")
    return 0


def cmd_rescue(args) -> int:
    """制作救砖卡：./s5 rescue <官方 V2.90 的 S5___V29.bin> /Volumes/卡名"""
    if len(args) != 2:
        print(f"用法：{S5} rescue <官方 V2.90 的 S5___V29.bin> {CARD}" + (f"\n{SPACES}" if len(args) > 2 else ""), file=sys.stderr)
        return 2
    from . import rescue
    print("\n".join(rescue.write_rescue_card(system.volume(args[1]), Path(args[0]))))
    return 0


def cmd_cam(args) -> int:
    """只读查看相机状态（USB 服务模式）；./s5 cam <文件>.csv 顺便存下对焦记录；./s5 cam <地址> <字节数> <文件> 另存一段内存"""
    from . import camera, focuslog, layout
    path = Path(args[0]) if len(args) == 1 else None
    try:
        at, size = (int(args[0], 16), int(args[1], 0)) if len(args) == 3 else (0, 1)
        if len(args) not in (0, 1, 3) or path and path.suffix not in (".csv", ".mem") or at < 0 or size < 1 or at + size > 0xFFFFFC00:
            raise ValueError
    except ValueError:
        print("用法：./s5 cam，或 ./s5 cam <文件>.csv，或 ./s5 cam <文件>.mem，或 ./s5 cam <十六进制地址> <字节数> <文件>\n"
              "  .csv  另存对焦记录：逐帧一份，每段一份，还有原始的内存（.mem）\n"
              "  .mem  不接相机，把以前存下的内存重新解一遍", file=sys.stderr)
        return 2
    if path and path.suffix == ".mem":
        if not path.is_file():
            raise camera.CameraError(f"没有找到 {path}")
        return _save_focus(camera.Memory.load(path), path.with_suffix(".csv"))
    if path and (taken := [p.name for p in (path, focuslog.beside(path), path.with_suffix(".mem")) if p.exists()]):
        raise camera.CameraError(f"已经有 {'、'.join(taken)}，换一个名字：以前存下的不覆盖")
    if path and not os.access(path.parent, os.W_OK):
        raise camera.CameraError(f"{path.parent} 这个文件夹不存在，或者不能往里写")
    with camera.Link() as link:
        if len(args) == 3:
            Path(args[2]).write_bytes(link.read(at, size))
            return 0
        memory = camera.Memory(link)
        if not path:
            print(camera.report(memory.read))
            return 0
        print("在读，大约十五秒。读完以前别拔线。", flush=True)
        try:                        # 我们的变量整块读下来，先原样存好：后面解得对不对，都还能重来
            memory.read(layout.LOADER_TABLE, 12)
            memory.read(layout.RAM_AT, layout.KEEP_AT + camera.BLOCK - layout.RAM_AT)
        except camera.CameraError as e:
            raise camera.CameraError(f"{e}。记录还在相机里：先别取电池，重新插上线再运行一次") from None
        memory.save(path.with_suffix(".mem"))
        try:
            camera.view(memory.read)
        except camera.CameraError:  # 只少了“取景”那一行
            pass
    memory.link = None              # 从这里起只看读下来的
    memory.save(path.with_suffix(".mem"))
    return _save_focus(memory, path, fresh=True)


def _save_focus(memory, path: Path, fresh=False) -> int:
    """内存已经在手里：打印小结，存成表格。最后几行说清楚存下了没有，存的是哪几段：看着它决定能不能取电池。fresh：内存是这一次才读下来的。"""
    from . import camera, focuslog
    print(camera.report(memory.read))
    saved = path.with_suffix(".mem")
    if not camera.readable(memory.read):
        print("\n对焦记录解不开，原因见上面。相机上还是 1.0.0 的话，那一版没有对焦记录：把卡上的程序更新到这一版，取一次电池，在菜单里打开“录像 → 对焦记录（测试用）”，再录，存的时候换一个名字。"
              f"别的版本记下的，内存已经存在 {saved.name}：换到编出那一版程序的源码，再运行 ./s5 cam {_plain(str(saved))}", file=sys.stderr)
        return 1
    log, other = focuslog.read(memory.read), camera.other_version(memory.read)
    for c in log.clips if other else ():
        c.state = b""               # 追焦的状态是照现在的源码取的，那一版里不一定是这个样子：长度一样也会错位，重算出来像是判断变了
    if not any(c.frames for c in log.clips):
        if fresh and not other:
            saved.unlink()          # 里面没有要留的，下次好用同一个名字
        print("\n没有记到任何一段，没有存表格。看看上面“设置”里，“对焦记录（测试用）”是不是开着；开着也没有，就是取过电池、电池用光过，或者关机放了半天以上，那几段要重拍"
              + (f"。不过{other}，不是同一版，也可能是没有读对。原始的内存在 {saved.name}" if other else ""), file=sys.stderr)
        return 1
    tables = focuslog.save(log, path)
    print("\n" + "\n".join([f"存好了：{'、'.join(p.name for p in tables)}，原始的内存在 {saved.name}。几个文件放在一起，不要改名。和拍的对一下：", *focuslog.roll(log)]))
    if other:
        print(f"\n注意：{other}，不是同一版，上面的数可能是错的。原始的内存没有错：换到编出那一版程序的源码，再运行 ./s5 cam {_plain(str(saved))}", file=sys.stderr)
        return 1
    return 0


def cmd_focus(args) -> int:
    """对焦记录和成片对上：./s5 focus 对焦.csv <放录像的文件夹>。逐帧找脸，一段要一两分钟"""
    if len(args) != 2 or not args[0].endswith(".csv"):
        print("用法：./s5 focus 对焦.csv <放录像的文件夹>。对焦.csv 是 ./s5 cam 存下的", file=sys.stderr)
        return 2
    from . import focusfilm, focuslog
    table, folder = map(Path, args)
    if not folder.is_dir():
        raise focusfilm.FilmError(f"没有 {folder} 这个文件夹")
    if missing := [p.name for p in (table, focuslog.beside(table)) if not p.is_file()]:
        raise focusfilm.FilmError(f"没有找到 {'、'.join(missing)}。要写的是 ./s5 cam 存下的逐帧那一份，名字后面不带“-每段”“-脸”；“-每段”那一份要放在它旁边")
    text = "\n".join(focusfilm.run(table, folder, focuslog.load(table), lambda line: print(line, flush=True)))
    result = table.with_name(f"{table.stem}-结果.txt")
    result.write_text(text.strip() + "\n", encoding="utf-8")
    print(f"{text}\n\n存在 {_plain(str(result))}")
    return 0


COMMANDS = {k[4:]: v for k, v in list(globals().items()) if k.startswith("cmd_")}


def _said(e: OSError) -> str:
    """系统的错误，连同出错的文件。"""
    return f"{e.strerror or e}" + (f"（{e.filename}）" if e.filename else "")


def _plain(text: str) -> str:
    """家目录写成 ~：屏幕上的话常常会原样贴给别人看，不带出用户名。"""
    return re.sub(re.escape(str(Path.home())) + r"(?![\w.-])", system.HOME, text, flags=re.A | (re.I if WINDOWS else 0))


def _offered() -> dict:
    """这台电脑上能用的命令。"""
    away = (MAC_ONLY | NOT_YET if WINDOWS else set()) | (FOR_SOURCE if PACKED else set())
    return {name: f for name, f in COMMANDS.items() if name not in away}


def _not_ready(e: ModuleNotFoundError) -> int:
    """有 .venv，但是没有装全：做到一半停下的，里面可能连 pip 都没有，所以从建 .venv 那一步说起，再做一遍没有坏处。"""
    print(f"没有完成：还没有装好环境，缺少 {e.name}。在 s5 所在的文件夹里依次运行下面两条，再运行一次同样的命令：\n{system.SET_UP}", file=sys.stderr)
    return 1


def main() -> int:
    for said in (sys.stdout, sys.stderr):
        if WINDOWS and said.encoding.lower() != "utf-8":    # 存进文件、接到别的程序时，Windows 用的编码多半写不出中文；真的窗口本来就是 utf-8
            said.reconfigure(encoding=system.encoding(), errors="replace")
    argv = sys.argv[1:]
    if PACKED and sys.stdin.isatty() and sys.stdout.isatty() and (not argv or argv[0] not in COMMANDS and all(map(os.path.exists, argv))):
        from . import menu                                  # 双击，或者把文件拖到了图标上
        return menu.run(argv)
    code = command(argv)
    if code == 2 and WINDOWS and any('"' in a for a in argv):       # 路径末尾多一个反斜杠，紧跟着的引号就不算数了，后面的全连成一个
        print('引号前面不要留 \\，写成 "D:\\My LUT"', file=sys.stderr)
    return code


def command(argv: list[str]) -> int:
    """运行一条命令。做不成就说明原因，不甩出 Python 的报错。"""
    offered = _offered()
    if not argv or argv[0] not in offered:
        if argv and argv[0] in COMMANDS:
            print(f"{argv[0]} 这个命令" + ("用的是苹果的系统功能，只能在 Mac 上用。" if argv[0] in MAC_ONLY else "在 Windows 上还没有做好。" if argv[0] in NOT_YET else "要用源码运行，打包好的 s5.exe 里没有。"), file=sys.stderr)
            return 1
        print(f"用法：{S5} <命令>\n")
        for k, f in offered.items():
            print(f"  {k:8s}{f.__doc__.replace('./s5', S5).replace('/Volumes/卡名', CARD)}")
        return 2
    try:
        from .camera import CameraError
        from .card import CardError
        from .focusfilm import FilmError
        from .generate import CatalogError
        from .live import LiveError
        from .lut import LutError
        from .monitor import PhoneError
        from .swift import SwiftError
        from .toolchain import BuildError
    except ModuleNotFoundError as e:
        return _not_ready(e)
    try:
        return offered[argv[0]](argv[1:])
    except (BuildError, CatalogError, CardError, CameraError, FilmError, LiveError, LutError, PhoneError, SwiftError) as e:
        print(_plain(f"没有完成：{e}"), file=sys.stderr)
        return 1
    except ModuleNotFoundError as e:                        # Pillow 用到时才载入
        return _not_ready(e)
    except OSError as e:                                    # 磁盘满了、没有权限、文件不在这一类，前面没有专门说明的
        print(_plain(f"没有完成：{_said(e)}"), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(f"\n停下了。正在写卡的话，先{system.EJECT}（已经看不到它就不用），把卡重新插一次，再运行一次同样的命令。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
