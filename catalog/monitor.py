"""监看。"""
from .model import ANY, Group, Half, Old, Page, Setting, T

GROUPS = (
    # 拍照取景的传感器模式表 0x06FAF7F8，每行 5 个字：模式、a、b、帧率、配置。原厂自己的 120 帧模式是第 1 行。
    # 第 0 行的配置在下一个 8 字节里，要另写一次，装的时候后写、撤的时候先写。中间那一刻按 120 帧读，配置却还是平常取景的，第 12 行一直就是
    # 这样搭配。关机停在这里，下次开机照样能启动取景，我们的程序一运行就写完，再重新套用一次。
    Group("view_120", "拍照取景的 60 帧模式换成原厂的 120 帧参数", (
        Half(0x06FAF800, 0, 2, "第 0 行的 b"),
        Half(0x06FAF804, 60, 120, "帧率"),
        Half(0x06FAF808, 0xC02B, 0xC04C, "配置 0x08AAC02B -> 0x08AAC04C"),
        Half(0x06FAF8F0, 0, 2, "第 12 行的 b"),
        Half(0x06FAF8F4, 60, 120, "帧率；这一行的配置不能换，换了 AF-C 会卡住"),
    )),
)

PAGE = Page(T("监看", "View"), (
    Setting("view.hz120", T("120Hz 取景", "120Hz Live View"), (
        T("拍照取景时，传感器从每秒读 60 帧提高到 120 帧，画面更跟手。",
          "For photos, the sensor is read 120 times a second instead of 60, so the view keeps up with movement better."),
        T("关：原厂。开：取景会重新启动一次，然后生效。",
          "Off: factory. On: Live View restarts once, then it takes effect."),
        T("只影响拍照取景，不影响录像。会更耗电。",
          "Photo Live View only, not video. Uses more battery.")),
        needs={ANY: ("view_120",)}, old=Old(0x32, 0, 3, {1: 0, 2: 1})),
))
