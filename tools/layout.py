"""相机内存里属于我们的部分，以及存储卡上的文件名。固件和工具共用这一份。"""
BOOT_AT = 0x07100000        # 加载器规定的载入地址，放启动段
SEGMENT = 4096              # 主程序在 S5_MOD.BIN 里的起始偏移；启动段连同文件头不能超过它
MAIN_AT = 0x07102000        # 主程序
RAM_AT = 0x07180000         # 清零区：变量和缓冲
DIAG_AT = 0x071F8000        # 诊断区，地址固定，供 USB 只读读取
KEEP_AT = 0x071F9000        # 重启后仍然有效的状态：设置等
UI_AT = 0x071F9800          # 菜单当前显示什么
LOADER_STATE = 0x07200000   # 之后是加载器自己的启动保护区，不占用
OURS = (BOOT_AT, LOADER_STATE)

LOADER_TABLE = 0x070FC000   # 底座加载器的回调表
LOADER_ABI = 4
LOADER_LIMIT = 0x50000

CARD_LUTS = 8               # 存储卡上最多几个自定义 LUT
MENU_VALUE = 300            # 菜单里取值一栏多宽，像素
MENU_VALUE_ENGLISH = 350    # 英文的名称写得短一些，让出地方给取值：LUT 的英文名称长

PROGRAM_FILE = "S5_MOD.BIN"
SETTINGS_FILE = "S5X.TXT"
SETTINGS_BACKUP = "S5X.BAK"
OLD_SETTINGS_FILE = "S5_CC.CFG"
LUT_FILE = "S5X_LUT.BIN"


def header() -> str:
    names = [k for k in globals() if k.isupper() and isinstance(globals()[k], int)]
    lines = [f"#define {k} {globals()[k]:#010x}u" for k in names]
    lines += [f"#define OURS_LO {OURS[0]:#010x}u", f"#define OURS_HI {OURS[1]:#010x}u"]
    lines += [f'#define {k} "{globals()[k]}"' for k in ("PROGRAM_FILE", "SETTINGS_FILE", "SETTINGS_BACKUP", "OLD_SETTINGS_FILE", "LUT_FILE")]
    return "\n".join(lines) + "\n"
