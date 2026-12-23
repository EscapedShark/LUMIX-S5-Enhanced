"""录像时的对焦。这一项放在“录像”页里。"""
from .model import ANY, Call, Group, Insert, Setting, T

GROUPS = (
    # 都在原厂每一帧的对焦过程 0x0661247A 里，见 firmware/features/focus.c
    Group("face_follow", "人脸追焦：每帧看一次人脸框和原厂估的距离，算出镜头还差多远；微动对焦时加进中心的移动里；锁定时还有要走的，或者锁在糊的地方，就放开", (
        Call(0x06605F48, 0x06605E9A, "focus_frame"),
        Call(0x06606A18, 0x065FE2C0, "focus_locked"),
        Insert(0x066114D2, 0x03A4F8A4, "focus_wobble"),         # strh.w r0,[r4,#0x3a4]：这一帧微动的中心移动多少
    )),
)

FACE_FOLLOW = Setting("focus.face", T("人脸追焦（实验）", "Face follow"), (
    T("录像连续对焦时，人脸框变大变小，镜头马上跟着往前或往后走，不等画面糊透了再找。",
      "Experimental. In video with continuous AF, the lens follows the size of the face box instead of waiting for the picture to go soft."),
    T("关：原厂。开：人走近、走远、前倾后仰时跟得更紧。细调仍由原厂来做。",
      "Off: factory. On: keeps up better when people walk or lean toward or away from you."),
    T("认出人脸才起作用，拍照和手动对焦不变。长焦、大光圈、走得快时，还是会有糊的时候。",
      "Needs a detected face. Photos and manual focus do not change. Fast moves can still go soft with long, bright lenses.")),
    needs={ANY: ("face_follow",)})
