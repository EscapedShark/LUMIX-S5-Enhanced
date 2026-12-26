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
        T("把设置写到 S5X.TXT，可以在电脑上直接改。写的是载入程序的那张卡（程序卡，一般在卡槽 1），另一张也有程序就一起写。",
          "Writes S5X.TXT, editable on a computer, to the card the program came from (program card, normally slot 1), and to the other if it has the program too."),
        T("程序卡写不进时先存到另一张，之后自动补上，除非上面的 S5X.TXT 在电脑上改过。",
          "If the program card fails, the other one is used, and the first is retried unless its S5X.TXT was edited."),
        T("回到取景画面后也会自动保存，只写程序卡；录像中等录完再存。取电池、拿出卡之前，先按一次。",
          "Also saved in Live View when not recording, to the program card only. Save before you take out the battery or a card."))),
    Action("reload", T("重新读取设置", "Reload settings"), T("读取卡槽 ", "Read from slot "), (
        T("在电脑上改过 S5X.TXT 后，先做这一步，再改别的设置：内存里的设置会换成文件里的。要留内存里的，就按“保存设置”。",
          "After editing S5X.TXT on a computer, do this before changing anything else: the file replaces the settings in memory. To keep those, save instead."),
        T("只读载入程序的那张卡，一般在卡槽 1。文件缺失或不完整时保持当前设置；录像中不能读。",
          "Reads only the card the program was loaded from. If the file is missing or incomplete, nothing changes. Not while recording."),
        T("没认出来的行用默认值，屏幕上方会写明有几行。卡上的 LUT 也会重新读。",
          "Lines not recognized get the default; the top says how many. LUTs on the card are read again too."))),
    Action("reset", T("恢复默认设置", "Restore defaults"), T("需要确认", "Asks first"), (
        T("关闭全部增强功能，把相机恢复成原厂行为。",
          "Turns every feature off and returns the camera to factory behavior."),
        T("照片、视频和其他文件不受影响。",
          "Photos, videos and other files are not touched."),
        T("设置文件也会一起重写，正在录像就等录完。菜单的语言和颜色不变。",
          "The settings file is rewritten too, once any recording has stopped. The language and color of the menu stay."))),
    Action("about", T("版本与状态", "Version & status"), "", (
        T("左边是程序版本，右边是当前生效的改动组数，一项功能可能有好几组。",
          "Left: the program version. Right: how many groups of changes are active; one feature can have several."),
        T("有改动没能生效时，屏幕上方会写明有几组，那一项也变红。取一次电池还是这样，请到 GitHub 提 issue。",
          "If a group could not be applied, the top of the screen says how many, and that feature turns red. Take the battery out once; if it comes back, report it on GitHub."),
        T("在电脑上运行 ./s5 cam 可以看到详细数据，只读不写。相机要先进服务模式。",
          "On a computer, ./s5 cam shows the details, read-only, with the camera in service mode."))),
))
