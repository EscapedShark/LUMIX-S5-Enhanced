"""连拍。"""
from .model import ANY, OFF, Call, Group, Half, Old, Page, Setting, T


def _rate(at: int) -> tuple:
    """6K 照片编码表里的一项：平均和最高码率，200M -> 260M。"""
    return tuple(Half(at + i, old, new) for i, old, new in ((0, 0xC200, 0x4900), (2, 0x0BEB, 0x0F7F), (4, 0xC200, 0x4900), (6, 0x0BEB, 0x0F7F)))


GROUPS = (
    # 都在原厂“开始拍一张”的过程里，见 firmware/features/burst.c
    Group("burst", "H 档连拍：换用电子快门、两张之间少等几帧、提前恢复对焦", (
        Call(0x064A80DC, 0x064A844C, "burst_arm"), Call(0x064A847C, 0x064A7FFA, "burst_wait"), Call(0x067360E8, 0x0671F970, "burst_hold"),
    )),
    Group("photo_6k", "6K 照片码率 260M，4:3 与 3:2 的关键帧间隔 3 帧", (
        *_rate(0x06A077E8), Half(0x06A0780C, 15, 3, "4:3 关键帧间隔"),
        *_rate(0x06A079B8), Half(0x06A079DC, 15, 3, "3:2 关键帧间隔"),
        *_rate(0x06A07A2C), *_rate(0x06A07AA0),
    )),
)

SPEEDS = OFF, T("平衡", "Balanced"), T("最快", "Fastest")

PAGE = Page(T("连拍", "Burst"), (
    Setting("burst.dial2", T("拨盘 II 极速连拍", "Dial II top speed"), (
        T("驱动拨盘在 II、连拍速度为 H 时，改用电子快门并以最短间隔连拍。",
          "With the drive dial at II and the burst speed at H, uses the electronic shutter at the shortest interval."),
        T("关：原厂行为。开：只影响拨盘 II，拨盘 I 的 H 档不变。",
          "Off: factory behavior. On: changes dial II only. H on dial I stays as it is."),
        T("电子快门拍快速移动的物体会变形。请不要配合闪光灯使用。",
          "The electronic shutter distorts fast-moving subjects. Do not use it with a flash.")),
        needs={ANY: ("burst",)}, old=Old(0x1B, 4, 1)),
    Setting("burst.electronic", T("电子快门连拍提速", "E-shutter burst"), (
        T("缩短电子快门连拍两张之间的等待。",
          "Shortens the wait between shots when bursting with the electronic shutter."),
        T("关：原厂等 4 帧。平衡：等 1 帧。最快：不等。",
          "Off: waits 4 frames (factory). Balanced: 1 frame. Fastest: none."),
        T("只影响 H 档，M 和 L 档保持原厂速度。AF-C 时由下一项决定。",
          "H only. M and L keep the factory speed. With AFC, the next setting decides.")),
        values=SPEEDS, needs={ANY: ("burst",)}, old=Old(0x1B, 0, 3)),
    Setting("burst.afc", T("AF-C 连拍提速", "Faster AFC burst"), (
        T("缩短每张之后重新对焦前的停顿，让 AF-C 连拍接近 AF-S 的速度。",
          "Shortens the pause before the camera refocuses after each shot, so AFC bursts come close to AFS speed."),
        T("关：原厂停 3 帧。平衡：停 2 帧。最快：停 1 帧。",
          "Off: pauses 3 frames (factory). Balanced: 2 frames. Fastest: 1 frame."),
        T("只影响 H 档。停得越短，留给对焦的画面越少，跟焦可能变差。",
          "H only. A shorter pause leaves fewer frames for focusing, so tracking may suffer.")),
        values=SPEEDS, needs={ANY: ("burst",)}, old=Old(0x7A, 0, 3)),
    Setting("burst.photo6k", T("6K 照片短 GOP", "Sharper 6K PHOTO"), (
        T("提高 6K 照片的码率，让截取的单张更清晰。",
          "Raises the bit rate of 6K PHOTO, so the frames you pick out are cleaner."),
        T("开：码率从 200M 提高到 260M；4:3 和 3:2 的关键帧间隔从 15 帧缩短到 3 帧。",
          "On: 260M instead of 200M. In 4:3 and 3:2 there is a key frame every 3 frames instead of every 15."),
        T("只影响 6K 照片。请使用高速存储卡。",
          "6K PHOTO only. Use a fast card.")),
        needs={ANY: ("photo_6k",)}, old=Old(0x7B, 0, 1)),
))
