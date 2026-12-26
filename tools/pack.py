"""把写卡工具打包成 s5.exe，连同许可放进 build/windows/s5-windows.zip。要在 Windows 上运行：

  .venv\\Scripts\\pip install --require-hashes --only-binary :all: -r requirements-windows.txt
  .venv\\Scripts\\python -m tools.pack

包里只有我们自己的东西：编好的程序、内置的 LUT、菜单字库里每个字多宽、这些 Python 代码。没有松下的固件。
"""
from __future__ import annotations

import json
import os
import re
import sys
import zipfile
from importlib import metadata
from pathlib import Path

from . import font, layout, lut

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "build/windows"
INSIDE = ("capstone", "pillow", "pyinstaller")              # 一起打进去的别人的包
READ_ME = """S5 Enhanced，给松下 S5 写卡的工具（Windows）

怎么用
1. 把相机的卡插进读卡器。
2. 双击 s5.exe，照着提示选。第一次打开时，Windows 可能说“已保护你的电脑”：点“更多信息”，再点“仍要运行”。
   没有“仍要运行”的，是开着“智能应用控制”，它不让没有签名的程序运行：换一台电脑。

它能做：写卡、放自己的 LUT、做救砖卡。相机要先装过底座，没有装过的，首次安装现在还要用 Mac。
也可以在命令行里用：.\\s5.exe card E:

源码、说明和许可：https://github.com/EscapedShark/LUMIX-S5-Enhanced
"""


def _licenses() -> dict[str, bytes]:
    """要一起给人的许可：我们的、LUT 的、字体的、Python 和一起打进去的包的。"""
    out = {"LICENSE": ROOT / "LICENSE", "LUT.md": ROOT / "luts/LICENSE.md", "字体.txt": ROOT / "vendor/fonts/LICENSE", "Python.txt": Path(sys.base_prefix) / "LICENSE.txt"}
    for name in INSIDE:
        found = [f for f in metadata.distribution(name).files or () if re.search(r"(?i)licen[cs]e|copying", f.name)]
        out.update({f"{name}{'' if len(found) == 1 else f'-{i}'}.txt": Path(f.locate()) for i, f in enumerate(found, 1)})
    return {f"许可/{name}": path.read_bytes() for name, path in out.items()}


def main() -> int:
    import PyInstaller.__main__
    work = OUT / "work"
    work.mkdir(parents=True, exist_ok=True)
    built = json.loads((ROOT / "build/build.json").read_text(encoding="utf-8"))
    about = work / "build.json"
    about.write_text(json.dumps({k: v for k, v in built.items() if k not in ("symbols", "sizes")}), encoding="utf-8")
    start = work / "s5.py"
    start.write_text("import sys\nfrom tools.cli import main\nsys.exit(main())\n", encoding="utf-8")
    data = ((ROOT / "build/card" / layout.PROGRAM_FILE, "build/card"), (about, "build"), (font.STORE, "firmware/ui"), (lut.STORE, "firmware/features"), (lut.BUILTIN, "luts"))
    PyInstaller.__main__.run([str(start), "--name", "s5", "--onefile", "--console", "--noconfirm", "--clean", "--paths", str(ROOT),
                              "--distpath", str(OUT), "--workpath", str(work), "--specpath", str(work), "--exclude-module", "unicorn", "--exclude-module", "tkinter",
                              *(x for path, place in data for x in ("--add-data", f"{path}{os.pathsep}{place}"))])
    with zipfile.ZipFile(OUT / "s5-windows.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.write(OUT / "s5.exe", "s5.exe")
        z.writestr("说明.txt", READ_ME.replace("\n", "\r\n").encode("utf-8-sig"))
        for name, text in _licenses().items():
            z.writestr(name, text)
    print(f"{built['build']} 打包好了：{OUT / 's5-windows.zip'}，{(OUT / 's5-windows.zip').stat().st_size / 1e6:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
