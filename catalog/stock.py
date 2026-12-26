"""用到的原厂函数和变量（固件 V2.90）。生成 stock.h，C 代码里不出现裸地址。

函数第三列是开头 4 个字节，构建时与镜像核对，防止抄错地址。
"""

FUNCTIONS = (
    # 名称, 地址, 开头字节, 返回类型, 参数, 说明
    ("fs_parse", 0x06426DA6, "2de9f041", "uint32_t", "const char *path, uint32_t *drive, const char **rel, uint16_t *flag", "拆出盘符句柄与相对路径，0 为成功"),
    ("fs_open", 0x067DC0D4, "2de9ff4f", "uint32_t", "uint32_t drive, uint32_t *file, const char *rel, uint32_t mode", "0 为成功"),
    ("fs_read", 0x06432F00, "2de9ff4f", "uint32_t", "uint32_t file, void *to, uint32_t flags, uint32_t bytes, uint32_t zero, uint32_t stat[2]", "stat[1] 为实际字节数；跨扇区边界的请求会拆成多次读卡"),
    ("fs_write", 0x067302D4, "2de9ff4f", "uint32_t", "uint32_t file, const void *from, uint32_t flags, uint32_t bytes, uint32_t zero, uint32_t stat[2]", ""),
    ("fs_close", 0x067DA160, "2de9f34f", "uint32_t", "uint32_t file, uint32_t flags", ""),

    ("egl_query", 0x064C2180, "2de9f047", "uint32_t", "uint32_t display, uint32_t surface, uint32_t attribute, int32_t *value", "eglQuerySurface"),
    ("vg_seti", 0x065D93D6, "70b50c46", "void", "uint32_t parameter, int32_t value", ""),
    ("vg_geti", 0x065D9450, "10b50446", "int32_t", "uint32_t parameter", ""),
    ("vg_setfv", 0x065D93F2, "70b51446", "void", "uint32_t parameter, int32_t count, const uint32_t *floats", ""),
    ("vg_clear", 0x065D9B0C, "2de9f843", "void", "int32_t x, int32_t y, int32_t w, int32_t h", ""),
    ("vg_create_image", 0x065D9E78, "2de9fc41", "uint32_t", "uint32_t format, int32_t w, int32_t h, uint32_t quality", ""),
    ("vg_destroy_image", 0x065D9EA0, "10b50446", "void", "uint32_t image", ""),
    ("vg_image_sub_data", 0x065D9EF0, "2de9f04f", "void", "uint32_t image, const void *data, int32_t stride, uint32_t format, int32_t x, int32_t y, int32_t w, int32_t h", ""),
    ("vg_set_pixels", 0x065DA020, "2de9ff5f", "void", "int32_t dx, int32_t dy, uint32_t image, int32_t sx, int32_t sy, int32_t w, int32_t h", ""),
    ("vg_write_pixels", 0x065DA06C, "2de9ff4f", "void", "const void *data, int32_t stride, uint32_t format, int32_t dx, int32_t dy, int32_t w, int32_t h", ""),
    ("vg_get_error", 0x065D9280, "10b501f0", "uint32_t", "void", "返回并清除第一个错误"),
    ("vg_finish", 0x065D92CA, "10b501f0", "void", "void", "执行完排队的绘制，并释放它们占用的图形内存"),

    ("gui_recv", 0x067EA67A, "f8b50e46", "int", "uint32_t mailbox, void *message, int32_t timeout_ms", "0 收到，-2 超时，-1 出错"),
    ("gui_twai_sem", 0x0677BAE2, "70b50128", "int", "uint32_t id, int32_t timeout_ms", "0 为取得；超时填 0 时不等待"),
    ("gui_sig_sem", 0x066C2558, "10b50128", "int", "uint32_t id", ""),
    ("gui_pending", 0x072ED7DE, "9cf7b4b9", "int", "void", "非 0：上一帧还没翻转完"),
    ("gui_begin", 0x072ED794, "9bf7a7bb", "void", "int", "清除两层的待交换标记"),
    ("gui_end", 0x072ED798, "10b59bf7", "int", "void", "交换有标记的层，有翻转则非 0"),
    ("gui_unlock", 0x072F5186, "3c4810b5", "void", "void", ""),
    ("gui_flip_wait", 0x072ED7AA, "9bf791bf", "void", "int flipped", ""),
    ("gui_no_flip_wait", 0x0727B072, "d94941f2", "int", "void", "非 0：当前画面的帧不等翻转"),
    ("gui_redraw", 0x0727D676, "1fb50020", "void", "void", "请求重画，不阻塞，可能丢失"),

    ("gui_free_images", 0x072E1BC2, "2de9f041", "int", "uint32_t count, uint32_t kinds", "放掉缓存的图，四类各最多 count 张（kinds 为 0 表示四类都算），返回放掉几张。只在绘制任务里有效，别处调用返回 0"),

    ("refresh_quality_list", 0x0668CFAA, "2de9f047", "void", "void", "按当前制式和录制格式重建录像规格列表，并标记可选状态"),
    ("copy_menu", 0x06651F7E, "4ff6ff72", "void", "void *to, const void *from", "复制录像规格列表，连同结尾"),
    ("quality_limited", 0x066B7308, "274810b5", "uint32_t", "void", "非 0：重建列表时只放行 4 种 1080p 规格，其余都不可选"),
    ("settings_touched", 0x066B16D6, "7d490120", "void", "void", "记下设置变了：界面任务处理完手上这条消息，就把设置送给成像那边"),
    ("settings_review", 0x0645CED6, "2de9fe4f", "void", "void", "重新评估全部设置：哪些能用，最终生效的是什么。原厂每改一项都会调用"),
    ("quality_row", 0x066B2848, "0146d748", "const uint32_t *", "uint32_t quality", "录像规格表里的这一行，10 个字：[1] 录制格式，6 为 MOV；[5] 码率；[6] 0 为 ALL-I"),
    ("quality_text", 0x073331EC, "70b50646", "uint32_t", "uint32_t quality, const void *table, uint32_t column", "画质详情里某一格写什么，返回文字编号。第 2 格是码率"),
    ("full_frame", 0x06458F4C, "70b580b2", "uint32_t", "uint32_t quality", "这种录像规格能不能用全画幅"),
    ("slow_quick", 0x066B26E6, "2b490020", "uint32_t", "void", "非 0：在慢动作、快动作的档位"),
    ("encoder_settings", 0x065AF25C, "b0f5805f", "const uint32_t *", "uint32_t mode", "这种编码的参数，29 个字。mode 是录制器内部的编号"),
    ("encoder_tiles", 0x065B14D0, "b0f5805f", "const uint32_t *", "uint32_t mode", "这种编码怎样把画面分给两个编码核心，96 个字"),
    ("encoder_tuning", 0x065A3D40, "b0f5805f", "const uint32_t *", "uint32_t mode", "这种编码的细节参数，467 个字，多半是码率控制"),
    ("encoder_quant", 0x065A95F4, "b0f5805f", "const uint32_t *", "uint32_t mode", "这种编码的另一份参数，69 个字，随每个像素分到多少码率而变"),
    ("encoder_level", 0x065AC688, "b0f5805f", "const uint32_t *", "uint32_t mode", "这种编码的级别等，18 个字，[1] 是级别"),
    ("codec_size", 0x077C1816, "2de9f05f", "void", "const uint32_t *recipe, uint32_t *width, uint32_t *height", "编码器初始化用的宽高。recipe[2] 是编码的编号"),
    ("file_size", 0x0656DFDE, "f0b51446", "void", "uint32_t format, uint32_t *width, uint32_t *height", "写进文件头的宽高。format 是文件格式的编号"),
    ("format_rate", 0x0656DDAA, "08b56946", "uint32_t", "uint32_t format", "这种文件格式名义上的码率，每秒多少位"),
    ("format_codec", 0x0656DDF0, "18b50c46", "uint32_t", "uint32_t format, uint32_t pal", "这种文件格式用哪种编码，返回录制器内部的编号"),
    ("frame_size", 0x066DF830, "2de9f04f", "void", "uint32_t fixed, uint32_t kind, uint16_t *size, uint32_t *small, uint32_t *tiny", "每一帧要缩放成多大：送去编码的、两种分析用的小图。kind 是大小的编号；fixed 非 0 时一律 1920×1080"),
    ("first_line", 0x06746462, "7cb50024", "uint32_t", "uint32_t shift, uint32_t on", "11 号驱动模式从传感器的第几行开始读。shift 是离正中间几行"),
    ("crop", 0x0653D432, "2de9ff4f", "uint32_t", "const uint32_t *view, uint32_t aspect, uint32_t a, uint32_t b, uint32_t *size", "取景要裁多大，写到 size，也记在 crop_now"),
    ("settings_out", 0x06805A04, "2de9f04f", "uint32_t", "uint8_t *imaging, const void *settings", "把界面那边的设置换成成像设置"),
    ("field_ratio", 0x0659A098, "7fb50528", "uint32_t", "uint32_t kind", "写等效焦距时，画面比整个传感器窄几倍，0x400 为 1 倍。kind 2、3 是录像，这时只认得 APS-C 的几种，别的都算 1 倍"),

    ("burst_arm", 0x064A844C, "1f4870b5", "void", "void", "按 shutter_now 算出下一张之前的等待（存进 burst_frames），并通知快门。原厂关着中断调用"),
    ("burst_wait", 0x064A7FFA, "2de9f041", "uint32_t", "const uint32_t *shot, uint32_t electronic, uint32_t view, uint32_t extra", "下一张之前等几帧"),
    ("burst_hold", 0x0671F970, "70b58cb0", "void", "uint32_t shots, uint32_t flags", "需要重新对焦时，让对焦先停几帧"),
    ("burst_flags", 0x0672121A, "55485249", "uint32_t", "void", "这一轮拍摄的标志，第 3 位：每张之间重新对焦"),
    ("burst_is_high", 0x064A8870, "10b50446", "uint32_t", "const uint32_t *shot", "1：连拍的高速档"),

    ("af_brightness", 0x06605E9A, "55490020", "uint32_t", "void", "这一帧的亮度是不是正在变，变得厉害时对焦先等一等。原厂每帧进对焦的状态机之前问一次"),
    ("af_continuous", 0x065FAA14, "cd490020", "uint32_t", "void", "1：正在连续对焦，没有半按快门。拍照档位里也可能是 1"),
    ("af_locked", 0x065FE2C0, "2de9f05f", "uint32_t", "void", "锁定以后每帧问一次对焦接着做什么：4 继续锁着，0 放开"),
    ("af_depth", 0x0661329A, "8d4810b5", "uint32_t", "void", "镜头开到最大光圈时的一个焦深，用镜头的单位，最小 1。收了光圈也还是这个数：原厂用的时候，再乘现在的 f 值，除以镜头最大的"),
    ("lens_range", 0x0665D1FC, "014600b5", "int32_t", "uint32_t index", "镜头行程上的几个位置：1 无穷远，10 最近。越近数越大"),
    ("lens_step", 0x0665CE94, "10b504f0", "uint32_t", "void", "镜头自己报的：一帧里最多走多远。不知道时 0xFFFF"),
    ("lens_focal", 0x066569C2, "10b5eff6", "uint32_t", "void", "焦距，单位是 0.1 毫米"),

    ("lut_stage", 0x065251C0, "2de9f041", "void", "const uint8_t *settings, void *out", "准备图像处理里“三维 LUT”这一级的参数。settings 是这一帧的全部设置，[8] 为照片格调，[0x28] 为创意滤镜"),

    ("card_remount", 0x06427E60, "2de9fe43", "uint32_t", "uint32_t slot, uint32_t mode", "重新挂载存储卡，mode 2 为进入回放。0 为成功"),
)

VARIABLES = (
    # 名称, 地址, 类型, 说明
    ("tick_ms", 0x08AB6394, "uint32_t", "毫秒时钟，每次开机从 0 开始"),
    ("recording", 0x0B3939D8, "uint8_t", "非 0：正在录像"),
    ("display", 0x08C98790, "uint32_t", "1 后屏，2 取景器"),
    ("display_fallback", 0x08A9D664, "uint32_t", "display 为 0 时参考：1 取景器"),
    ("osd_state", 0x0B392E90, "uint8_t[0x48]", "[0..2]、[0x43..0x44] 和 +4 的半字非 0：原厂菜单或快捷菜单打开"),
    ("osd_screen", 0x0B392E98, "uint16_t", "0x1001 为取景画面"),
    ("gui_screen", 0x08A9288C, "uint16_t", "界面编号，0x1001 为取景画面"),
    ("play_mode", 0x08AA0CA7, "uint8_t", "2 为回放"),
    ("gui_swap_flags", 0x0B14BFAA, "uint8_t[2]", "两层的待交换标记"),
    ("gui_layers", 0x0B352DE8, "uint32_t[2][14]", "两层的描述，[i][11] 为表面对象"),
    ("gui_paused", 0x08AB4528, "uint8_t", "非 0：原厂暂停绘制"),
    ("gui_sem_inner", 0x06F496DC, "uint32_t", "绘制锁的两个信号量，按取得顺序"),
    ("gui_sem_outer", 0x06F496E0, "uint32_t", ""),
    ("quality", 0x08CC553A, "uint16_t", "当前选中的录像规格"),
    ("photo_style", 0x08CC1864, "uint8_t", "当前的照片格调；选了“我的照片格调”时是它的基础格调"),
    ("shot", 0x08C52AD8, "uint32_t[2]", "正在拍的这一次：[0] 拍摄方式，0x200 一族为普通连拍；[1] 连拍速度，1 低 2 中 3 高"),
    ("shutter_next", 0x08C52AA8, "uint16_t", "用户选的快门：1 为电子。每拍一张，原厂抄进 shutter_now"),
    ("shutter_now", 0x08C52848, "uint16_t", "正在拍的这一张用的快门：1 为电子"),
    ("burst_frames", 0x08AA034C, "uint32_t", "下一张之前等几帧，最终结果"),
    ("drive_dial", 0x08CC84E1, "uint8_t", "驱动拨盘：1 为连拍 I，0x0B 为连拍 II"),
    ("af_hold", 0x08AAB9BE, "uint16_t", "对焦还要停几帧；每帧减 1，从 1 减到 0 时恢复"),
    ("af_state", 0x08A94940, "uint8_t", "对焦在做什么：1 找方向，2 微动，3 从头扫一遍，4 锁定，6 等待"),
    ("af_area", 0x08B30D24, "uint16_t", "正在用的对焦区域，0x2004 为人脸"),
    ("af_sharp", 0x08B25850, "uint32_t[3]", "第 0 个区域这一帧的清晰度：[0]、[1] 是两种横向的滤镜，[2] 另有用处"),
    ("af_wobble", 0x08B30E10, "uint16_t", "这一帧微动的幅度"),
    ("af_peaks", 0x08B30E84, "int32_t[8]", "最近几次最清楚时镜头的位置：[0] 正在找的，[1] 上一次的，锁定时就回到那里。还没有时是 0xFF800000"),
    ("af_zone", 0x08B25D2A, "uint8_t", "对焦看的是第几个区域"),
    ("af_zones", 0x08B26450, "uint8_t[43216]", "74 个区域，每个 584 字节。微动时每两帧估一次距：[0x214] 离焦几格，16 位，Q10，8 为正好，0 为没有答案；[0x220] 镜头该在哪里，32 位"),
    ("lens_at", 0x08B25CE4, "int32_t", "镜头在哪里"),
    ("face_seen", 0x090C7484, "uint8_t", "非 0：认出了人脸"),
    ("face_box", 0x090C7394, "uint16_t[3]", "人脸框的横、纵位置和大小，整个画面算 320×240"),
    ("card_object", 0x08AA703C, "uint32_t[2]", "两个卡槽的驱动对象"),
    ("card_driver", 0x08AA702C, "uint32_t[2]", "两个卡槽的驱动函数表"),
    ("view_requests", 0x08AABA48, "uint32_t[20]", "谁在请求取景：0 没有，1 正在用，2 要求重新套用一次；第 0 个为平常的取景"),
    ("view_switching", 0x08AABA34, "uint32_t", "非 0：正在切换取景模式"),
    ("imaging", 0x090C9408, "uint8_t[0x190]", "成像设置：[0xA6] 非 0 为录像档位；[0xB3] 图像区域，0 全画幅、1 逐像素、2 APS-C；[0x187] 录像帧率；[0x18A] 录像尺寸"),
    ("crop_now", 0x08AB1694, "uint32_t[2]", "现在的裁切：宽、高"),
    ("encoder_4k48", 0x06A09130, "uint32_t[29]", "4K 47.95p 10bit 200M 的编码参数"),
    ("encoder_54k30", 0x06A08B4C, "uint32_t[29]", "5.4K 29.97p 的编码参数。S5 没有这个规格，每秒的像素数和 5376×2240 的 47.95p 一样"),
    ("tuning_4k48", 0x069C684C, "uint32_t[467]", "4K 47.95p 的细节参数"),
    ("encoder_4k60", 0x06A07D40, "uint32_t[2][29]", "4K 59.94p 和 50p 10bit 200M 的编码参数：[8] 宽，[9] 高，[21]、[23] 两片各多少行（每行 16），[24] 第二片从第几块开始"),
    ("tiles_4k60", 0x06A0E054, "uint32_t[2][96]", "同上，两个编码核心的分工"),
    ("tuning_4k60", 0x069B273C, "uint32_t[2][467]", "同上，细节参数。[459]-[462] 是左右两块的宽、高"),
    ("views", 0x08AABA38, "uint32_t[2]", "取景模式的描述：[0] 正要切换到的，[1] 正在用的。描述的第一个字是模式号"),
)

# 自行呈现菜单时依赖的原厂代码：每条分支都必须是原样，否则退回被动模式。
GUI_RECV_SITE = 0x0727CFDA
GUI_BRANCHES = (
    # 位置, 目标, 是否 BL
    (GUI_RECV_SITE, 0x067EA67A, True),
    (0x0727C8AC, 0x072ED7DE, True), (0x072ED7DE, 0x07289B4A, False),
    (0x0727C8C0, 0x072ED794, True), (0x0727C8C4, 0x072ED798, True), (0x0727C8C8, 0x072F5186, True),
    (0x0727C8CE, 0x072ED7AA, True), (0x0727BEFA, 0x0727B072, True), (0x0727D034, 0x0727D676, True),
    (0x0677232C, 0x0677BAE2, True),
    # 原厂的加锁与解锁过程，我们把它拆成“只试一次”
    (0x0727C8BA, 0x072F5174, True), (0x072F5176, 0x0674E71C, True), (0x072F5182, 0x066C23AC, False),
    (0x0674E726, 0x065C8E1E, True), (0x0674E732, 0x066C23AC, True), (0x066C23E0, 0x0677B9C8, False),
    (0x072F518C, 0x066C2558, True), (0x072F5194, 0x0674E73E, False), (0x0674E744, 0x066C2558, True),
)
GUI_WORDS = ((0x0674E750, 0x06F496DC), (0x072F5278, 0x06F496E0), (0x065C8E24, 0x08AB4528), (0x0677BB20, 0xE7514070))

# 任何改动都不得落在这些区间（硬件启动、存储卡与 NAND 驱动、按键叶子函数、录像限时叶子函数）。
FORBIDDEN = (
    (0x06280000, 0x063C9000), (0x063CA778, 0x063CA960), (0x06403540, 0x06433350),
    (0x066BFD22, 0x066BFD40), (0x068263CE, 0x068263D2),
)
FORBIDDEN_QUALITIES = (0xEF, 0xF0)      # 5.4K 片门：实机黑屏挂死
