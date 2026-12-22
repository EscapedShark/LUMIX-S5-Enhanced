"""色彩：LUT。"""
from dataclasses import dataclass

from tools import layout

from .model import ANY, Call, Group, Page, Setting, T


@dataclass(frozen=True)
class Lut:
    """一个内置 LUT。file 是 luts/ 里的 .cube，换算见 tools/lut.py。"""
    name: str
    file: str
    vlog: bool = False      # 按 V-Log 画面设计


# 按组排列：菜单里左右一个一个换，SET 跳到下一组。徕卡（单色除外）、哈苏、阿莱，理光和反转片里除正片和 Velvia 以外的，
# 以及 V-Log 里除“还原”以外的，都是 tools/looks.py 里的公式。
SERIES = (
    (T("富士", "Fuji"), (
        Lut(T("富士 CC", "Fuji CC"), "fuji-classic-chrome.cube"), Lut(T("富士 NC", "Fuji NC"), "fuji-classic-neg.cube"), Lut(T("富士 Eterna", "Fuji Eterna"), "fuji-eterna.cube"))),
    (T("柯达", "Kodak"), (
        Lut(T("柯达 Portra", "Kodak Portra"), "kodak-portra.cube"), Lut(T("柯达 Gold", "Kodak Gold"), "kodak-gold.cube"), Lut(T("柯达 2383", "Kodak 2383"), "kodak-2383.cube"))),
    (T("反转片", "Slide film"), (
        Lut(T("富士 Velvia", "Fuji Velvia"), "fuji-velvia.cube"), Lut(T("富士 Provia", "Fuji Provia"), "fuji-provia.cube"), Lut(T("富士 Astia", "Fuji Astia"), "fuji-astia.cube"),
        Lut(T("柯达 K64", "Kodak K64"), "kodak-k64.cube"), Lut(T("柯达 E100", "Kodak E100"), "kodak-e100.cube"), Lut(T("柯达 E100VS", "Kodak E100VS"), "kodak-e100vs.cube"))),
    (T("理光", "Ricoh"), (
        Lut(T("理光正片", "Ricoh Positive"), "ricoh-positive.cube"), Lut(T("理光负片", "Ricoh Negative"), "ricoh-negative.cube"), Lut(T("理光留银", "Ricoh Bleach"), "ricoh-bleach.cube"), Lut(T("理光怀旧", "Ricoh Retro"), "ricoh-retro.cube"),
        Lut(T("理光逆冲", "Ricoh Cross"), "ricoh-cross.cube"), Lut(T("理光电影黄", "Ricoh Cinema Yellow"), "ricoh-cinema-yellow.cube"), Lut(T("理光电影绿", "Ricoh Cinema Green"), "ricoh-cinema-green.cube"), Lut(T("理光黑白", "Ricoh B&W"), "ricoh-mono.cube"))),
    (T("徕卡", "Leica"), (
        Lut(T("徕卡经典", "Leica Classic"), "leica-classic.cube"), Lut(T("徕卡当代", "Leica Contemporary"), "leica-contemporary.cube"), Lut(T("徕卡永恒", "Leica Eternal"), "leica-eternal.cube"),
        Lut(T("徕卡正片", "Leica Chrome"), "leica-chrome.cube"), Lut(T("徕卡单色", "Leica Mono"), "mono-contrast.cube"))),
    (T("哈苏", "Hasselblad"), (
        Lut(T("哈苏自然", "Hasselblad Natural"), "hasselblad-natural.cube"), Lut(T("哈苏明艳", "Hasselblad Radiance"), "hasselblad-radiance.cube"),
        Lut(T("哈苏静谧", "Hasselblad Serenity"), "hasselblad-serenity.cube"), Lut(T("哈苏翡翠", "Hasselblad Emerald"), "hasselblad-emerald.cube"))),
    (T("阿莱", "ARRI"), (
        Lut(T("阿莱经典", "ARRI Classic"), "arri-classic.cube"), Lut(T("阿莱柔和", "ARRI Soft"), "arri-soft.cube"), Lut(T("阿莱胶片", "ARRI Film"), "arri-film.cube"))),
    (T("其他", "Other"), (
        Lut(T("电影暖调", "Warm Cinema"), "cinema-warm.cube"), Lut(T("青橙电影", "Teal & Orange"), "teal-orange.cube"), Lut(T("森系胶片", "Forest Film"), "forest.cube"), Lut(T("日系清透", "Light & Airy"), "airy.cube"))),
    ("V-Log", (
        Lut(T("V-Log 还原", "V-Log Rec.709"), "vlog-to-709.cube", vlog=True), Lut(T("V-Log 徕卡", "V-Log Leica"), "vlog-leica.cube", vlog=True),
        Lut(T("V-Log 哈苏", "V-Log Hasselblad"), "vlog-hasselblad.cube", vlog=True), Lut(T("V-Log 阿莱", "V-Log ARRI"), "vlog-arri.cube", vlog=True))),
)
LUTS = tuple(x for _, group in SERIES for x in group)

GROUPS = (
    # 原厂准备图像处理参数时，“三维 LUT”这一级的两个调用点：拍照，以及取景和录像。见 firmware/features/lut.c
    Group("lut", "图像处理的三维 LUT 换成我们的", (
        Call(0x06753920, 0x065251C0, "lut_photo"), Call(0x0651E8DA, 0x065251C0, "lut_view"),
    )),
)

PAGE = Page(T("色彩", "Color"), (
    Setting("color.on", T("LUT 开关", "Apply LUT"), (
        T("总开关。打开以后，下面选的 LUT 才会套到照片、录像和取景画面上。",
          "The main switch. Photos, video and Live View get the LUT chosen below only while this is on."),
        T("关：相机原来的颜色。选好的 LUT 和强度都留着，下次打开还是它们。",
          "Off: the camera's own colors. Your LUT and strength are kept for next time."),
        T("把 Fn 键设为“LUT 选择”，取景时按一下就不套 LUT，看原来的颜色，再按一下恢复。中间拍的照片和录像也没有 LUT。",
          "With an Fn button set to LUT Select, press it in Live View to turn the LUT off, and again to bring it back. Photos and clips made in between have no LUT.")),
        needs={ANY: ("lut",)}),
    Setting("color.lut", "LUT", (
        T("给照片、录像和取景画面套上同一套颜色，要先打开“LUT 开关”。由相机的图像处理硬件完成，连拍和录像不会变慢。",
          "One look for photos, video and Live View, done by the camera's hardware. Turn on Apply LUT first."),
        T("“卡上”几项是用电脑命令 ./s5 lut 放进存储卡的 LUT。RAW 文件本身不变，在机内显影时会套上。",
          "Card LUTs are added with ./s5 lut on a computer. RAW files do not change, but RAW Processing in the camera applies the LUT."),
        T("“V-Log”开头的只用于 V-Log 格调，其余的只用于普通格调。HLG 和“滤镜效果”不能一起用。不能用时名称变红，屏幕下方写明原因。",
          "V-Log LUTs need Photo Style V-Log, the others any normal style. Not with HLG or Filter Effect. If the name turns red, the bottom line says why.")),
        values=(T("未选", "None"), *(x.name for x in LUTS), *(T(f"卡上 {i + 1}", f"Card {i + 1}") for i in range(layout.CARD_LUTS)))),
    Setting("color.strength", T("LUT 强度", "LUT strength"), (
        T("LUT 的效果有多强。",
          "How strong the LUT looks."),
        T("100% 是 LUT 原本的样子，越低越接近相机自己的颜色。",
          "100% is the LUT as it was made. Lower values are closer to the camera's own colors."),
        T("“V-Log”开头的始终是 100%。",
          "V-Log LUTs are always at 100%.")),
        values=("100%", "75%", "50%", "25%")),
))
