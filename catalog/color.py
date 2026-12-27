"""色彩：LUT。"""
from dataclasses import dataclass

from tools import layout

from .model import ANY, Call, Group, Page, Setting, T

CARD = 41       # “卡上 1”的编号，后面几个接着排


@dataclass(frozen=True)
class Lut:
    """一个内置 LUT。file 是 luts/ 里的 .cube，换算见 tools/lut.py。"""
    number: int             # 设置文件里记的是它，所以定了就不能改，也不能给别的用
    name: str
    file: str
    vlog: bool = False      # 按 V-Log 画面设计


# 按菜单里的次序排列：左右一个一个换，SET 跳到下一组。加一个就在它该在的位置添一行，编号从 49 起接着排，和位置无关。
# 徕卡（单色除外）、哈苏、阿莱，理光和反转片里除正片和 Velvia 以外的，以及 V-Log 里除“还原”以外的，都是 tools/looks.py 里的公式。
SERIES = (
    (T("富士", "Fuji"), (
        Lut(1, T("富士 CC", "Fuji CC"), "fuji-classic-chrome.cube"),
        Lut(2, T("富士 NC", "Fuji NC"), "fuji-classic-neg.cube"),
        Lut(3, T("富士 Eterna", "Fuji Eterna"), "fuji-eterna.cube"))),
    (T("柯达", "Kodak"), (
        Lut(4, T("柯达 Portra", "Kodak Portra"), "kodak-portra.cube"),
        Lut(5, T("柯达 Gold", "Kodak Gold"), "kodak-gold.cube"),
        Lut(6, T("柯达 2383", "Kodak 2383"), "kodak-2383.cube"))),
    (T("反转片", "Slide film"), (
        Lut(7, T("富士 Velvia", "Fuji Velvia"), "fuji-velvia.cube"),
        Lut(8, T("富士 Provia", "Fuji Provia"), "fuji-provia.cube"),
        Lut(9, T("富士 Astia", "Fuji Astia"), "fuji-astia.cube"),
        Lut(10, T("柯达 K64", "Kodak K64"), "kodak-k64.cube"),
        Lut(11, T("柯达 E100", "Kodak E100"), "kodak-e100.cube"),
        Lut(12, T("柯达 E100VS", "Kodak E100VS"), "kodak-e100vs.cube"))),
    (T("理光", "Ricoh"), (
        Lut(13, T("理光正片", "Ricoh Positive"), "ricoh-positive.cube"),
        Lut(14, T("理光负片", "Ricoh Negative"), "ricoh-negative.cube"),
        Lut(15, T("理光留银", "Ricoh Bleach"), "ricoh-bleach.cube"),
        Lut(16, T("理光怀旧", "Ricoh Retro"), "ricoh-retro.cube"),
        Lut(17, T("理光逆冲", "Ricoh Cross"), "ricoh-cross.cube"),
        Lut(18, T("理光电影黄", "Ricoh Cinema Yellow"), "ricoh-cinema-yellow.cube"),
        Lut(19, T("理光电影绿", "Ricoh Cinema Green"), "ricoh-cinema-green.cube"),
        Lut(20, T("理光黑白", "Ricoh B&W"), "ricoh-mono.cube"))),
    (T("徕卡", "Leica"), (
        Lut(21, T("徕卡经典", "Leica Classic"), "leica-classic.cube"),
        Lut(22, T("徕卡当代", "Leica Contemporary"), "leica-contemporary.cube"),
        Lut(23, T("徕卡永恒", "Leica Eternal"), "leica-eternal.cube"),
        Lut(24, T("徕卡正片", "Leica Chrome"), "leica-chrome.cube"),
        Lut(25, T("徕卡单色", "Leica Mono"), "mono-contrast.cube"))),
    (T("哈苏", "Hasselblad"), (
        Lut(26, T("哈苏自然", "Hasselblad Natural"), "hasselblad-natural.cube"),
        Lut(27, T("哈苏明艳", "Hasselblad Radiance"), "hasselblad-radiance.cube"),
        Lut(28, T("哈苏静谧", "Hasselblad Serenity"), "hasselblad-serenity.cube"),
        Lut(29, T("哈苏翡翠", "Hasselblad Emerald"), "hasselblad-emerald.cube"))),
    (T("阿莱", "ARRI"), (
        Lut(30, T("阿莱经典", "ARRI Classic"), "arri-classic.cube"),
        Lut(31, T("阿莱柔和", "ARRI Soft"), "arri-soft.cube"),
        Lut(32, T("阿莱胶片", "ARRI Film"), "arri-film.cube"))),
    (T("其他", "Other"), (
        Lut(33, T("电影暖调", "Warm Cinema"), "cinema-warm.cube"),
        Lut(34, T("青橙电影", "Teal & Orange"), "teal-orange.cube"),
        Lut(35, T("森系胶片", "Forest Film"), "forest.cube"),
        Lut(36, T("日系清透", "Light & Airy"), "airy.cube"))),
    ("V-Log", (
        Lut(37, T("V-Log 还原", "V-Log Rec.709"), "vlog-to-709.cube", vlog=True),
        Lut(38, T("V-Log 徕卡", "V-Log Leica"), "vlog-leica.cube", vlog=True),
        Lut(39, T("V-Log 哈苏", "V-Log Hasselblad"), "vlog-hasselblad.cube", vlog=True),
        Lut(40, T("V-Log 阿莱", "V-Log ARRI"), "vlog-arri.cube", vlog=True))),
)
LUTS = tuple(x for _, group in SERIES for x in group)
# 编号 -> 名称，按菜单里的次序
CHOICES = {0: T("未选", "None"), **{x.number: x.name for x in LUTS}, **{CARD + i: T(f"卡上 {i + 1}", f"Card {i + 1}") for i in range(layout.CARD_LUTS)}}

GROUPS = (
    # 前两处：原厂准备图像处理参数时，“三维 LUT”这一级的两个调用点，拍照，以及取景和录像。见 firmware/features/lut.c。
    # 后两处：Fn 键设为“LUT选择”。松开时原厂先问这一项能不能用（0x066B9768，格调不是 V-Log 就不能），再打开它的列表。
    # 先接打开的那一步（firmware/ui/input.c），再放行：装从前往后，撤从后往前，不会放行了却没有人接。
    Group("lut", "图像处理的三维 LUT 换成我们的；设为“LUT选择”的 Fn 键用来暂停、恢复它，哪种格调都行", (
        Call(0x06753920, 0x065251C0, "lut_photo"), Call(0x0651E8DA, 0x065251C0, "lut_view"),
        Call(0x0663D32A, 0x066BDDF4, "ui_on_fn"), Call(0x066BA308, 0x066B943C, "lut_key"),
    )),
)

PAGE = Page(T("色彩", "Color"), (
    Setting("color.on", T("LUT 开关", "Apply LUT"), (
        T("总开关。打开以后，下面选的 LUT 会套到取景画面上，也会直接写进 JPEG 和视频，后期去不掉。关掉时，选好的都留着。",
          "The main switch. The LUT chosen below shows in Live View and is saved into JPEGs and video; it cannot be removed later. Off keeps your choices."),
        T("拍 V-Log 想留灰片，就别打开，用相机自己的“LUT查看助手”。两样不要一起开：屏幕和 HDMI 上会转换两次。",
          "To keep flat V-Log, leave this off and use the camera's own LUT View Assist. Do not use both: the screen and HDMI would get two LUTs."),
        T("把 Fn 键设为“LUT选择”，取景时按一下就不套 LUT，再按一下恢复。中间拍的照片和录像也没有 LUT。",
          "An Fn button set to LUT Select turns the LUT off and on in Live View. Photos and video in between have no LUT.")),
        needs={ANY: ("lut",)}),
    Setting("color.lut", "LUT", (
        T("给照片、录像和取景画面套上同一套颜色，要先打开“LUT 开关”。由相机的图像处理硬件完成，连拍和录像不会变慢。",
          "One look for photos, video and Live View, done by the camera's hardware. Turn on Apply LUT first."),
        T("“卡上”几项是用电脑命令 ./s5 lut 放进存储卡的 LUT。RAW 文件本身不变，用机内“RAW处理”时会套上。",
          "Card LUTs are added with ./s5 lut on a computer. RAW files do not change, but RAW Processing in the camera applies the LUT."),
        T("给 V-Log 做的只用于 V-Log 格调，其余的只用于普通格调。格调是 HLG 或开着“滤镜效果”时都不能用。不能用时名称变红，屏幕下方写明原因。",
          "V-Log LUTs need Photo Style V-Log, the others any normal style. Not with HLG or Filter Effect. If the name turns red, the bottom line says why.")),
        values=tuple(CHOICES[n] for n in sorted(CHOICES))),
    Setting("color.strength", T("LUT 强度", "LUT strength"), (
        T("LUT 的效果有多强。",
          "How strong the LUT looks."),
        T("100% 是 LUT 原本的样子，越低越接近相机自己的颜色。",
          "100% is the LUT as it was made. Lower values are closer to the camera's own colors."),
        T("给 V-Log 做的始终是 100%。",
          "V-Log LUTs are always at 100%.")),
        values=("100%", "75%", "50%", "25%")),
))
