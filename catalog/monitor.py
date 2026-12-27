"""监看。"""
from .model import ANY, Call, Group, Half, Old, Page, Setting, T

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
    # 和上面那组分开：那组是关着中断换的，要尽量短。差的那一会儿没有关系：对焦的标记留着，接上以后取景会重新套用一次，那时一起收拾。
    Group("view_rate", "从对焦的读法换回拍照取景时，请曝光那边配合", (
        Call(0x06664348, 0x066642CC, "view_rate"),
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
        needs={ANY: ("view_120", "view_rate")}, old=Old(0x32, 0, 3, {1: 0, 2: 1})),
))
