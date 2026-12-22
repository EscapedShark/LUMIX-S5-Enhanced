"""本机：外观、设置文件、状态。"""
from .model import Action, Old, Page, Setting, T

PAGE = Page(T("本机", "Setup"), (
    Setting("ui.language", T("语言 Language", "语言 Language"), (      # 看不懂现在这种语言的人，也要找得到
        T("本菜单用哪种语言，选中后马上换。",
          "The language of this menu. It changes at once."),
        T("设置文件 S5X.TXT 里的说明也跟着换。",
          "The notes in the settings file S5X.TXT change with it."),
        T("不影响相机自己的菜单。",
          "The camera's own menus are not affected.")),
        values=(T("中文", "中文"), "English")),
    Setting("ui.theme", T("强调色", "Accent color"), (
        T("菜单里选中项的颜色。",
          "The color of the selected item in the menu."),
        T("琥珀橙、光学青蓝、翡翠绿。",
          "Amber, cyan or emerald."),
        T("只影响本菜单。",
          "This menu only.")),
        values=(T("琥珀橙", "Amber"), T("光学青蓝", "Cyan"), T("翡翠绿", "Emerald")), old=Old(0x08, 0, 3)),
    Action("save", T("保存设置", "Save settings"), T("写入存储卡", "Write to card"), (
        T("把当前设置写到存储卡上的 S5X.TXT。",
          "Writes the current settings to S5X.TXT on the card."),
        T("关闭菜单回到取景画面后也会自动保存。",
          "They are also saved automatically once you are back in Live View."),
        T("文件是普通文本，可以在电脑上直接修改。",
          "It is a plain text file that you can edit on a computer."))),
    Action("reload", T("重新读取设置", "Reload settings"), T("读取存储卡", "Read from card"), (
        T("放弃内存里的设置，改用存储卡上 S5X.TXT 的内容。",
          "Drops the settings in memory and uses S5X.TXT on the card instead."),
        T("在电脑上改过设置文件后使用。",
          "Use it after editing the file on a computer."),
        T("文件缺失或不完整时保持当前设置。",
          "If the file is missing or incomplete, nothing changes."))),
    Action("reset", T("恢复默认设置", "Restore defaults"), T("需要确认", "Asks first"), (
        T("关闭全部增强功能，把相机恢复成原厂行为。",
          "Turns every feature off and returns the camera to factory behavior."),
        T("照片、视频和其他文件不受影响。",
          "Photos, videos and other files are not touched."),
        T("设置文件也会一起重写。菜单的语言和颜色不变。",
          "The settings file is rewritten too. The language and color of the menu stay."))),
    Action("about", T("版本与状态", "Version & status"), "", (
        T("左边是程序版本，右边是当前生效的改动组数。",
          "Left: the program version. Right: how many groups of changes are active."),
        T("有改动没能生效时，屏幕上方会写明有几组。",
          "If a group could not be applied, the top of the screen says how many."),
        T("详细数据可以用电脑通过 USB 只读读取。",
          "A computer can read the details over USB, read-only."))),
))
