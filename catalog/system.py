"""系统：存储卡。"""
from .model import ANY, Call, Group, Half, Old, Page, Setting, T

GROUPS = (
    Group("card_remount", "进入回放时，UHS-I 卡不再断电重来", (Call(0x064335AA, 0x06427E60, "card_remount"),)),
    # 原厂格式化函数先问卡是否写保护，是就走它自己的报错流程：不擦任何东西，把结果交回界面，由相机提示
    Group("card_guard", "格式化时，总当作卡已写保护", (Half(0x063EAD6C, 0xD01C, 0xE01C, "beq -> b"),)),
)

PAGE = Page(T("系统", "Card"), (
    Setting("card.fast_playback", T("回放提速", "Faster playback"), (
        T("进入回放时不再重新启动存储卡，更快看到照片。",
          "The card is no longer restarted when you enter playback, so photos appear sooner."),
        T("关：原厂行为。开：UHS-I 卡跳过这一步，约省 0.6 秒。",
          "Off: factory behavior. On: UHS-I cards skip this step, saving about 0.6 seconds."),
        T("UHS-II 卡不受影响，仍按原厂方式处理。",
          "UHS-II cards are not affected.")),
        needs={ANY: ("card_remount",)}, old=Old(0x41, 0, 1)),
    Setting("card.format_guard", T("机内格式化保护", "Format protection"), (
        T("防止在相机里误格式化，把照片、本程序和设置一起删掉。",
          "Stops you from formatting a card in the camera by mistake and losing your photos, this program and its settings."),
        T("开：格式化时，相机会像遇到写保护的卡一样拒绝。",
          "On: the camera refuses to format, as if the card were write-protected."),
        T("拍照和录像不受影响。需要格式化时，先关掉这一项。",
          "Photos and video are not affected. To format a card, turn this off first.")),
        needs={ANY: ("card_guard",)}, old=Old(0x43, 0, 1)),
))
