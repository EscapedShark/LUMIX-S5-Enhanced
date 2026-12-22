import SwiftUI

/// 显示画面的那一层。直接换图层的内容，不经过界面框架，每秒 30 次也不费力。
@MainActor
final class Screen {
    let layer = CALayer()
    private var room = CGRect.zero, turn = Turn.level

    init() {
        layer.contentsGravity = .resizeAspect
        layer.backgroundColor = CGColor(gray: 0, alpha: 1)
        layer.masksToBounds = true
    }

    func show(_ image: CGImage, _ turn: Turn) {
        change {
            layer.contents = image
            if turn != self.turn { self.turn = turn; lay() }
        }
    }
    func fill(_ on: Bool) { change { layer.contentsGravity = on ? .resizeAspectFill : .resizeAspect } }
    func place(_ room: CGRect) { change { self.room = room; lay() } }

    /// 转的是整个图层，不用一帧一帧地转画面：先照没转的样子摆，竖着时宽高对调，再绕着正中间转过来。
    private func lay() {
        layer.bounds.size = turn.sideways ? CGSize(width: room.height, height: room.width) : room.size
        layer.position = CGPoint(x: room.midX, y: room.midY)
        layer.setAffineTransform(CGAffineTransform(rotationAngle: Double(turn.rawValue) * .pi / 2))
    }

    private func change(_ body: () -> Void) {
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        body()
        CATransaction.commit()
    }
}

/// 画面摆在屏幕上的哪里。手指点的是屏幕上的位置，相机要的是它送来的画面里的位置，靠它来回换算。
struct Fit: Equatable {
    var picture, room: CGSize           // 画面转正以后的大小；屏幕的大小
    var turn = Turn.level               // 画面是转了多少才正的
    var fill = false                    // 填满屏幕，多出来的边在屏幕外面

    var frame: CGRect {
        guard picture.width > 0, picture.height > 0 else { return .zero }
        let across = room.width / picture.width, down = room.height / picture.height, scale = fill ? max(across, down) : min(across, down)
        let width = picture.width * scale, height = picture.height * scale
        return CGRect(x: (room.width - width) / 2, y: (room.height - height) / 2, width: width, height: height)
    }

    /// 点中了送来的画面的哪一处，左上角是 (0, 0)，右下角是 (1, 1)。点在黑边上时没有。
    func place(of point: CGPoint) -> CGPoint? {
        let frame = frame
        return frame.contains(point) ? turn.sent(CGPoint(x: (point.x - frame.minX) / frame.width, y: (point.y - frame.minY) / frame.height)) : nil
    }

    func point(of place: CGPoint) -> CGPoint {
        let frame = frame, place = turn.shown(place)
        return CGPoint(x: frame.minX + place.x * frame.width, y: frame.minY + place.y * frame.height)
    }
}

#if os(iOS)
struct ScreenView: UIViewRepresentable {
    let screen: Screen

    final class Host: UIView {
        var screen: Screen?
        override func layoutSubviews() {
            super.layoutSubviews()
            screen?.place(bounds)
        }
    }

    func makeUIView(context: Context) -> Host {
        let view = Host()
        view.screen = screen
        view.layer.addSublayer(screen.layer)
        return view
    }

    func updateUIView(_ view: Host, context: Context) {}
}
#else
struct ScreenView: NSViewRepresentable {
    let screen: Screen

    final class Host: NSView {
        var screen: Screen?
        override var isFlipped: Bool { true }       // 和 iPhone 一样从左上角算起，不然画面会往反方向转
        override func layout() {
            super.layout()
            screen?.place(bounds)
        }
    }

    func makeNSView(context: Context) -> Host {
        let view = Host()
        view.screen = screen
        view.wantsLayer = true
        view.layer?.addSublayer(screen.layer)
        return view
    }

    func updateNSView(_ view: Host, context: Context) {}
}
#endif
