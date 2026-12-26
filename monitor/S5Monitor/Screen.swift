import SwiftUI

/// 显示画面的那一层。直接换图层的内容，不经过界面框架，每秒 30 次也不费力。
@MainActor
final class Screen {
    let layer = CALayer()
    private var room = CGRect.zero, turn = Turn.level, squeeze = 1.0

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
    /// 填不填满屏幕；反挤压拉宽几倍。
    func fit(fill: Bool, squeeze: Double) {
        change {
            layer.contentsGravity = fill ? .resizeAspectFill : .resizeAspect
            self.squeeze = squeeze
            lay()
        }
    }
    func place(_ room: CGRect) { change { self.room = room; lay() } }

    /// 转的是整个图层，不用一帧一帧地转画面：先照没转的样子摆，竖着时宽高对调，再绕着正中间转过来。
    /// 反挤压也是：先摆得窄几倍，再把图层横着拉宽。图层的横向是送来的画面的横向，也就是传感器的长边，转没转都拉得对。
    private func lay() {
        let (width, height) = turn.sideways ? (room.height, room.width) : (room.width, room.height)
        layer.bounds.size = CGSize(width: width / squeeze, height: height)
        layer.position = CGPoint(x: room.midX, y: room.midY)
        layer.setAffineTransform(CGAffineTransform(rotationAngle: Double(turn.rawValue) * .pi / 2).scaledBy(x: squeeze, y: 1))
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
    var picture, room: CGSize           // 画面转正、反挤压以后的大小，只看比例；屏幕的大小
    var turn = Turn.level               // 画面是转了多少才正的
    var fill = false                    // 填满屏幕，多出来的边在屏幕外面
    var lying = false                   // 界面躺着：眼睛看到的宽，在界面上是高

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

    /// 构图框：在画面正中间，照这个宽高比能放多大放多大。宽和高照眼睛看到的方向算。
    func box(_ ratio: Double) -> CGRect {
        let frame = frame, ratio = lying ? 1 / ratio : ratio, width = min(frame.width, frame.height * ratio)
        return CGRect(x: frame.midX - width / 2, y: frame.midY - width / ratio / 2, width: width, height: width / ratio)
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
        override func hitTest(_ point: NSPoint) -> NSView? { nil }          // 点击留给外面的界面，不然点画面没有反应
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
