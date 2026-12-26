"""录像时的对焦。这一项放在“录像”页里。"""
from .model import ANY, Call, Group, Insert, Setting, T

GROUPS = (
    # 都在原厂每一帧的对焦过程 0x0661247A 里，见 firmware/features/focus.c
    Group("face_follow", "人脸追焦：每帧看一次人脸框和原厂估的距离，算出镜头还差多远；微动对焦时加进中心的移动里；锁定时还有要走的，或者锁在糊的地方，就放开", (
        Call(0x06605F48, 0x06605E9A, "focus_frame"),
        Call(0x06606A18, 0x065FE2C0, "focus_locked"),
        Insert(0x066114D2, 0x03A4F8A4, "focus_wobble"),         # strh.w r0,[r4,#0x3a4]：这一帧微动的中心移动多少
    )),
    # 上面三处只在连续对焦时才走得到；半按快门、锁住焦点、手动对焦时也要记，所以另接一处，在 0x0661247A 返回以后，见 firmware/features/focuslog.c
    Group("focus_log", "对焦记录：每帧对焦做完以后，把这一帧记进内存", (
        Call(0x065008EA, 0x067080B4, "focus_log"),
    )),
)

FACE_FOLLOW = Setting("focus.face", T("人脸追焦（实验）", "Face follow (beta)"), (
    T("录像连续对焦时，人脸框变大变小，镜头马上跟着往前或往后走，不等画面糊透了再找。",
      "Experimental. In video with continuous AF, the lens follows the size of the face box instead of waiting for the picture to go soft."),
    T("开：人走近、走远、前倾后仰时跟得更紧。要认出人脸；85mm f/1.8 这类镜头，坐着说话时建议关掉。",
      "On: keeps up better when people walk or lean. Needs a detected face. With an 85mm f/1.8 or similar, turn it off for sitting and talking."),
    T("只对松下自家的 L 卡口镜头有用，适马等镜头开了也没有变化。120/100p、拍照、手动对焦时也不起作用。",
      "Panasonic L-mount lenses only; no effect with Sigma and others, at 120/100p, in photos or in manual focus.")),
    needs={ANY: ("face_follow",)})

FOCUS_LOG = Setting("focus.log", T("对焦记录（测试用）", "Focus log (test)"), (
    T("录像时把每一帧的对焦记在相机内存里，不写存储卡。只是用来测试人脸追焦，平时请关着。",
      "For testing Face follow. Keeps a record of the focus of every video frame in memory, not on the card. Normally leave it off."),
    T("只记录，不动镜头：人脸追焦关着时，记的就是原厂自己的对焦。",
      "It only records and never moves the lens. With Face follow off, it records the factory focus."),
    T("24p 能放最后 80 秒，全画幅 4K 以上 160 秒。关机以后还在，取出电池就没有了，请先接电脑读出来。",
      "Holds the last 80 seconds at 24p, 160 in full-frame 4K or larger. Turning the camera off keeps it, taking the battery out erases it, so read it out over USB first.")),
    needs={ANY: ("face_follow", "focus_log")})
