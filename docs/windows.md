# 在 Windows 上写卡

适用：64 位的 Windows 10、11。相机要已经装好底座；没有装过的，[首次安装](first-install.md)现在还要用 Mac。

| 能做 | 不能做 |
|---|---|
| 写卡、放自己的 LUT、做救砖卡 | 首次安装、读相机状态（还没有做，要装 USB 驱动）；iPhone 监视器、实况照片、录像的对焦分析（用的是苹果的系统功能） |

## 用 s5.exe

1. 解压 `s5-windows.zip`，双击里面的 `s5.exe`。它没有签名，第一次打开时 Windows 可能说“已保护你的电脑”：点“更多信息”，再点“仍要运行”。
2. 把相机的卡插进读卡器，按回车，等它列出这张卡。
3. 输入数字选要做什么，照着提示走。LUT 和固件文件直接拖进窗口就行。
4. 看到“卡已推出”再拔卡。写着“还没有弹出”的，先在资源管理器里右键它的盘符，选“弹出”。

写卡时只换 `S5_MOD.BIN`，照片、视频和设置都不动；写完会绕过系统的缓存，从卡上重新读一遍来核对。之后怎么装进相机，和 Mac 上一样，见 [README](../README.md#快速开始)。

也可以在命令行里用，盘符换成你的：

```text
s5.exe card E:                          写卡；加 --wipe 会先清空整张卡，不能恢复
s5.exe lut "D:\My LUT" E:               放 LUT，文件或者文件夹都行
s5.exe rescue D:\S5___V29.bin E:        做救砖卡，要官方的 V2.90 固件
```

## 退回上一版

写卡以前，原来的程序和设置会存一份到电脑上。在资源管理器的地址栏里粘贴下面这个位置，按回车：

```text
%LOCALAPPDATA%\S5 Enhanced\card-backup
```

从日期最新的文件夹往前找，第一个里面有 `S5_MOD.BIN` 的就是上一版。把它和同一个文件夹里的 `S5X.TXT` 一起拷回卡的根目录，再取一次相机的电池。

## 自己构建和打包

要 Python 3.9 到 3.14 和 git。在仓库的文件夹里运行：

```text
py -3 -m venv .venv
.venv\Scripts\pip install -r requirements.txt pyinstaller==6.22.3
.venv\Scripts\python -m tools.get_llvm
.\s5.cmd build
.venv\Scripts\python -m tools.pack
```

`tools.get_llvm` 从 LLVM 的官方发布下载 862 MB，只留下构建要用的三个程序。编出来的程序和 Mac 上编的逐字节相同。打包好的在 `build\windows\s5-windows.zip`，里面没有松下的固件。

## 试到哪一步

在 GitHub 的 Windows 机器上自动跑：编出程序，用虚拟磁盘当存储卡写 FAT32 和 exFAT，写保护、空间不够、别的程序开着文件、写到一半拔掉也都试，再拿打包好的 `s5.exe` 走一遍。**真的读卡器和存储卡还没有试过。**
