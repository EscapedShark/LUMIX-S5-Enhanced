"""录像。"""
from .focus import FACE_FOLLOW
from .model import ANY, OFF, ON, Call, Group, Half, Insert, Old, Page, Setting, T, Word  # noqa: F401


def _class(qid: int) -> Half:
    """录像规格类别表 0x067E6DD0：0x3FA 为隐藏，0x3FC 为 MOV。"""
    return Half(0x067E6DD0 + 4 * qid, 0x03FA, 0x03FC, f"规格 {qid:#04x} 归入 MOV")


GROUPS = (
    Group("rec_unlimited", "录制时长上限的计算结果改为 0，即不限时", (
        Half(0x068261B6, 0x4628, 0x2000, "mov r0,r5 -> movs r0,#0"),
    )),
    Group("hdmi_live", "录像开始时不再切断 HDMI", (
        Half(0x066ACC9C, 0xD1E7, 0xBF00, "bne -> nop"),
        Half(0x0664425C, 0xD17B, 0xBF00, "bne -> nop"),
    )),
    Group("nr3d_off", "跳过 3D 时域降噪", (
        Half(0x06514FBC, 0xD006, 0xE006, "beq -> b"),
    )),
    Group("cinema", "V-Log 的锐化与 2D 降噪归零", (
        Half(0x0652DA84, 0x201D, 0x200B),
        Half(0x067CD284, 0x201E, 0x200B),
        Half(0x065256B4, 0x4879, 0x2301),
        Half(0x065256B6, 0xF24D, 0xE7F9),
        Half(0x065256B8, 0x433C, 0xBF00),
        Half(0x067C936A, 0x488B, 0x2001),
        Half(0x067C936C, 0xF64D, 0xE0B5),
        Half(0x067C936E, 0x734E, 0xBF00),
        Half(0x06524AA8, 0x4891, 0x2001),
        Half(0x06524AAA, 0xF64E, 0xE006),
        Half(0x06524AAC, 0x61F4, 0xBF00),
    )),
    Group("hevc_rate", "200M 的 HEVC 录像降码率。编码照换算以后的数录；平常录像时，剩余时间照文件格式名义上的数算，所以也要改", (
        Insert(0x06547C02, 0x1278F8D5, "video_rate"),           # ldr.w r1,[r5,#0x278]：取百分比，平时是 100
        Call(0x077431B4, 0x068AF908, "video_format_rate"),      # 算剩余时间：待机时、录像中，都从这一处取名义上的码率
        Call(0x07322728, 0x073331EC, "video_rate_text"),        # 画质详情里“码率”那一格
    )),
    # 从这里起，次序有讲究：先是备好的（模式表、读法、尺寸），后是放行的（帧率检查、类别、名单）。
    # 装从前往后，撤从后往前，关机停在哪一步，都不会放行了却没有读法。
    Group("modes_ntsc", "NTSC 传感器模式表换成加了高帧率、全画幅 60p 和 21:9 48p 的副本", (
        Word(0x06FB0778, 0x06FAFCBC, "video_modes_ntsc"),
        Half(0x06FB077C, 39, 46, "条目数，必须在换表之后写、换回之前改回"),
    )),
    Group("modes_pal", "PAL 传感器模式表换成加了 100p、全画幅 50p 和 21:9 50p 的副本", (
        Word(0x06FB0780, 0x06FAFFC8, "video_modes_pal"),
        Half(0x06FB0784, 22, 27, "条目数"),
    )),
    Group("sizes", "录制尺寸由我们给。录制器有六个地方各自去要，一处不在位，整套就按原厂的尺寸走", (
        Call(0x06547BB0, 0x065AF25C, "video_encoder"),
        Call(0x06547C52, 0x065AF25C, "video_encoder"),
        Call(0x06547F64, 0x065AF25C, "video_encoder"),
        Call(0x06548060, 0x065B14D0, "video_tiles"),
        Call(0x06547C5A, 0x065A3D40, "video_tuning"),
        Call(0x06548010, 0x065A95F4, "video_quant"),
        Call(0x065480B4, 0x065AC688, "video_level"),
        Call(0x077C3A08, 0x077C1816, "video_codec_size"),
        Call(0x068C3C6C, 0x0656DFDE, "video_file_size", link=False),
        Call(0x06812164, 0x066DF830, "video_frame_size"),
        Call(0x0681314C, 0x066DF830, "video_frame_size"),
        Call(0x068138DA, 0x066DF830, "video_frame_size"),
    )),
    Group("full60", "4K 60/50p 用全画幅时，裁切 5888×3328", (
        Half(0x0653D644, 0xF640, 0xF241, "48 帧以上取的宽：movw r1,#3984 -> #5888"),
        Half(0x0653D646, 0x7190, 0x7100),
        Half(0x0653D64A, 0x00C0, 0x5000, "高：movw r0,#2240 -> #3328"),
    )),
    Group("wide_sensor", "21:9 48p 和 50p 的传感器读法。空着的读法编号 0x27、0x35 填成 11 号驱动模式；5.9K 的 47.95 帧改用空着的 0x28 行，50 帧本来就是", (
        Half(0x06FB08BC, 0xFFFF, 0x000B, "0x27：驱动模式，全宽，2460 行，逐像素"),
        Half(0x06FB09BA, 0xFFFF, 48, "帧率"),
        Half(0x06FB0A60, 0xFFFF, 4795, "帧率 × 100"),
        Half(0x06FB0BA8, 0xFFFF, 2, "和 5.9K 24p（0x26）一样，原厂同为 47.95 帧的 0x22、0x2A 也是"),
        Half(0x06FB0CF4, 0xFFFF, 0x000C, "命令号，和上面那几行一样"),
        Half(0x06FB0CF6, 0x0000, 0x4000),
        Half(0x06FB08F4, 0xFFFF, 0x000B, "0x35：驱动模式，同上"),
        Half(0x06FB09D6, 0xFFFF, 50, "帧率"),
        Half(0x06FB0A7C, 0xFFFF, 5000, "帧率 × 100"),
        Half(0x06FB0BE0, 0xFFFF, 2, "和 5.9K 25p（0x25）一样，原厂同为 50 帧的 0x21、0x29 也是"),
        Half(0x06FB0D2C, 0xFFFF, 0x000B, "命令号，和上面那几行一样"),
        Half(0x06FB0D2E, 0x0000, 0x4000),
        Half(0x0649DC52, 0x0A0A, 0x0A04, "5.9K 选行的跳转表：47.95 帧 -> 0x28 行"),
    )),
    Group("wide", "4K 47.95p 和 C4K 50p 用全画幅时，成像那边按 5.9K 对待，裁成 5840×2432 和 5120×2272，等效焦距也照这样算", (
        Call(0x0680688C, 0x06805A04, "video_settings"),
        Call(0x0653D7AA, 0x0653D432, "video_crop"),
        Call(0x0653DE74, 0x0653D432, "video_crop"),
        Insert(0x065C153C, 0x0100E9C9, "video_aspect"),         # strd r0,r1,[r9]：存下画面比例 16:9
        Call(0x06709AAC, 0x06746462, "video_first_line"),
        Call(0x067A2EBC, 0x0659A098, "video_field_ratio"),
    )),
    # ---- 放行 ----
    Group("fps_ntsc", "NTSC 帧率检查放行 48 / 120p（24.00p 也放行了，但名单里没有这种规格）", (
        Half(0x066B7898, 0xB138, 0xF240, "movw r1,#0x2BB：允许 {0,1,3,4,5,7,9}"),
        Half(0x066B789A, 0x2803, 0x21BB),
        Half(0x066B789C, 0xD005, 0x40C1, "lsrs r1,r0"),
        Half(0x066B789E, 0x2807, 0x07C9, "lsls r1,r1,#31"),
        Half(0x066B78A0, 0xD003, 0xD403, "bmi 0x066B78AA"),
    )),
    Group("fps_pal", "PAL 帧率检查放行 100p", (
        Half(0x066B78B4, 0x2802, 0xB110, "cbz r0,0x066B78BC"),
        Half(0x066B78B6, 0xD0F8, 0x21A2, "movs r1,#0xA2：允许 {2,6,8}"),
        Half(0x066B78B8, 0x2806, 0x40C1, "lsrs r1,r0"),
        Half(0x066B78BA, 0xD0F6, 0xD2F6, "bhs 0x066B78AA"),
    )),
    Group("class_hfr", "1080p 120/100p（可录音）归入 MOV", (_class(0xC6), _class(0xC7))),
    Group("class_48p", "4K 47.95p 归入 MOV", (_class(0x9D),)),
    Group("full_pick", "4K 10bit 的 60/50/48p 和 C4K 10bit 的 50p 可以选全画幅。别的都在位时才真的放行", (
        Call(0x06458FC0, 0x06458F4C, "video_full_frame"),
        Call(0x0645DB00, 0x06458F4C, "video_full_frame"),
        Call(0x066BC720, 0x06458F4C, "video_full_frame"),
        Half(0x066BC738, 0x2000, 0xE023, "装 APS-C 镜头时，“视频图像区域”和 30p 一样仍可以选"),
    )),
    Group("lists", "录像规格的菜单列表和放行名单换成我们的", (
        Word(0x06462C34, 0x06F15E30, "video_allow_ntsc"),
        Word(0x06462C40, 0x06F15E9A, "video_allow_pal"),
        Word(0x066931B8, 0x08A68B6C, "video_menu_ntsc"),
        Word(0x066931D4, 0x08A68C84, "video_menu_pal"),
    )),
    Group("menu_view", "复制录像规格菜单时筛选和排序", (Call(0x06693104, 0x06651F7E, "video_copy_menu"),)),
)

PAGE = Page(T("录像", "Video"), (
    Setting("video.unlock", T("解锁录像格式", "Unlock formats"), (
        T("“录制质量”里多出 6K 3:2、5.9K、C4K 60/50p、4K 48p、1080p 120/100p。只有 MOV 有，请用快卡。",
          "Adds 6K 3:2, 5.9K, C4K 60/50p, 4K 48p and 1080p 120/100p to Rec Quality. MOV only. Use a fast card."),
        T("“视频图像区域”选 FULL 时，10bit 的 4K 60/50p 录成 2944×1664，4K 48p 录成 5376×2240，都是整个画幅的宽度；C4K 50p 录正中间的 5120×2272。",
          "With Image Area of Video FULL, 10-bit 4K 60/50p (2944×1664) and 4K 48p (5376×2240) use the whole width. C4K 50p uses the middle 5120×2272."),
        T("屏幕上仍写 4K、C4K。60p、48p 要把系统频率设成 59.94Hz，50p 要 50.00Hz。“48p 4K”那一档，48p 录成 3840×1600。",
          "The screen still says 4K or C4K. 60p and 48p need System Frequency 59.94Hz, 50p needs 50.00Hz. “48p 4K” saves 48p as 3840×1600.")),
        values=(OFF, ON, T("开·48p 4K", "On, 48p 4K")),
        needs={ANY: ("lists", "class_hfr", "class_48p", "modes_ntsc", "modes_pal", "fps_ntsc", "fps_pal", "sizes", "full60", "wide_sensor", "wide", "full_pick")},
        old=Old(0x0A, 0, 1)),
    Setting("video.unlimited", T("解除录制限时", "No recording limit"), (
        T("取消单段录像约 30 分钟的时长限制。",
          "Removes the limit of about 30 minutes per clip."),
        T("关：原厂限时。开：一直录到存满、没电或手动停止。",
          "Off: factory limit. On: records until the card is full, the battery is empty or you stop."),
        T("长时间录制请留意机身温度和电量。",
          "On long takes, keep an eye on temperature and battery.")),
        needs={ANY: ("rec_unlimited",)}, old=Old(0x0A, 4, 1)),
    Setting("video.hevc_rate", T("HEVC 码率", "HEVC bit rate"), (
        T("让 200M 的 HEVC 规格录得更小：6K、5.9K，还有 48 帧以上的 4K。别的规格不变。",
          "Smaller files from the 200M HEVC modes: 6K, 5.9K, and 4K at 48p or more. Other modes do not change."),
        T("一分钟约占：200M（原厂）1.45GB，150M 1.1GB，100M 0.73GB。",
          "One minute takes about 1.45GB at 200M (factory), 1.1GB at 150M, 0.73GB at 100M."),
        T("水面、树叶这类又细又动的画面，码率低了容易糊，先用 150M。",
          "Water, leaves and other busy movement get soft first, so start with 150M.")),
        values=("200M", "150M", "100M"), needs={ANY: ("hevc_rate",)}),
    Setting("video.hdmi", T("HDMI 录制不断流", "Keep HDMI on"), (
        T("开始录像时保持 HDMI 输出，不再黑屏重连。",
          "Keeps the HDMI output running when recording starts, without a black screen."),
        T("关：原厂行为。开：录像时画面不中断。",
          "Off: factory behavior. On: the picture is never interrupted."),
        T("接外部监视器或采集卡时使用。",
          "For external monitors and capture cards.")),
        needs={ANY: ("hdmi_live",)}, old=Old(0x12, 0, 3, {2: 1})),
    Setting("video.cinema", T("V-Log 零锐化零降噪", "V-Log unprocessed"), (
        T("录像不做机内锐化和降噪，保留传感器原始质感。",
          "Records without in-camera sharpening or noise reduction, keeping the sensor's own texture."),
        T("关：原厂处理。开：锐化与降噪归零，同时关闭 3D 降噪。",
          "Off: factory processing. On: sharpening and noise reduction at zero, 3D NR off too."),
        T("适合后期调色。直出视频建议保持关闭。",
          "Made for color grading. Leave it off for footage you use as it is.")),
        needs={ANY: ("cinema", "nr3d_off")}, old=Old(0x14, 0, 1)),
    Setting("video.nr3d_off", T("关闭 3D 时域降噪", "Disable 3D NR"), (
        T("关闭多帧叠加的 3D 降噪，消除暗部的运动拖影。",
          "Turns off the noise reduction that blends several frames, so movement in the shadows no longer smears."),
        T("关：原厂降噪。开：停用 3D 降噪。",
          "Off: factory noise reduction. On: 3D NR is not used."),
        T("高感光度下颗粒会更明显。",
          "Grain is more visible at high ISO.")),
        needs={ANY: ("nr3d_off",)}, old=Old(0x15, 0, 1)),
    FACE_FOLLOW,
    Setting("video.menu", T("录像规格菜单", "Rec Quality list"), (
        T("整理原厂菜单里很长的“录制质量”列表。只对 MOV 生效。",
          "Tidies up the long Rec Quality list in the camera's menu. MOV only."),
        T("排序：按尺寸和帧率排好。仅原厂：不显示新增的规格。电影精选：只留 4K 以上的 10bit 和 120/100p。",
          "Sorted: by size and frame rate. Factory: hides the added modes. Cinema: keeps only 10-bit 4K and up, and 120/100p."),
        T("正在用的规格不会被筛掉。",
          "The mode in use is never hidden.")),
        values=(T("原样", "As is"), T("排序", "Sorted"), T("仅原厂", "Factory"), T("电影精选", "Cinema")),
        needs={ANY: ("lists", "menu_view")}, old=Old(0x72, 0, 3, {1: 0, 2: 1})),
))
