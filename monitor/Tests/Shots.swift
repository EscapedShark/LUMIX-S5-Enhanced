import SwiftUI

/// 用假相机把界面跑起来，各种大小、各种状态各截一张图。只在电脑上看排版用：./s5 monitor --shots
@main
@MainActor
struct Shots {
    static func main() async {
        NSApplication.shared.setActivationPolicy(.accessory)
        let folder = URL(fileURLWithPath: CommandLine.arguments[1]), wide = CGSize(width: 932, height: 430), tall = CGSize(width: 430, height: 932), corner = CGPoint(x: 0.3, y: 0.4)
        var all: [Task<Void, Never>] = []       // 每张都要等一会儿才画好，一起等
        for (name, size, notch, script) in [
            ("横屏", wide, 0, { _, _ in }),
            ("横屏-录像中", wide, 0, { monitor, _ in monitor.toggleRecording() }),
            ("横屏-点了一处", wide, 0, { monitor, _ in monitor.focus(at: corner) }),
            ("横屏-停住了", wide, 0, { _, camera in camera.inMenu = true }),
            ("横屏-正在拍", wide, 0, { monitor, _ in monitor.shoot() }),
            ("横屏-拍好了", wide, 0, { monitor, _ in monitor.shoot(); monitor.hear(PTPEvent(FakeCamera.notice(Lumix.saved))!) }),
            ("横屏-不能拍", wide, 0, { monitor, camera in camera.settings[Lumix.Item.dial] = 5; monitor.shoot() }),
            ("横屏-窄机型-录像中-点了一处", CGSize(width: 812, height: 375), 223, { monitor, _ in monitor.toggleRecording(); monitor.focus(at: corner) }),     // 刘海最宽、两边空得最少的那些机型
            ("竖屏", tall, 0, { _, _ in }),
            ("竖屏-点了一处", tall, 0, { monitor, _ in monitor.focus(at: corner) }),
            ("竖屏-不能拍", tall, 0, { monitor, camera in camera.settings[Lumix.Item.dial] = 5; monitor.shoot() }),
        ] as [(String, CGSize, CGFloat, (Monitor, FakeCamera) -> Void)] {
            let (monitor, camera) = live()
            let view = MonitorView(monitor: monitor).safeAreaPadding(.horizontal, notch > 0 ? 44 : 0).overlay(alignment: .leading) { Color.gray.frame(width: 33, height: notch) }
            all.append(Task { await shoot(view, size, folder.appendingPathComponent("\(name).png")) { script(monitor, camera) } })
        }
        // 照 iPhone 15 Pro Max 让开灵动岛和底下的横线。头一张是平常拿着相机，其余是相机竖过来拍
        for (name, turn, size, shape, script) in [
            ("竖屏-灵动岛", 0, tall, 43.0 / 64, { monitor, _ in monitor.toggleRecording(); monitor.focus(at: corner) }),
            ("竖拍", 1, tall, 9.0 / 16, { _, _ in }),
            ("竖拍-录像中-点了一处", 3, tall, 9.0 / 16, { monitor, _ in monitor.toggleRecording(); monitor.focus(at: corner) }),
            ("竖拍-3比2", 3, tall, 43.0 / 64, { monitor, _ in monitor.shoot() }),
            ("竖拍-横着拿手机", 1, wide, 9.0 / 16, { monitor, _ in monitor.focus(at: corner) }),
        ] as [(String, UInt16, CGSize, Double, (Monitor, FakeCamera) -> Void)] {
            let (monitor, camera) = live(turn, shape), upright = size.height > size.width
            let view = MonitorView(monitor: monitor).safeAreaPadding(upright ? EdgeInsets(top: 59, leading: 0, bottom: 34, trailing: 0) : EdgeInsets(top: 0, leading: 59, bottom: 21, trailing: 59))
                .overlay(alignment: upright ? .top : .leading) { Capsule().fill(.black).stroke(.gray).frame(width: upright ? 126 : 37, height: upright ? 37 : 126).padding(11) }
            all.append(Task { await shoot(view, size, folder.appendingPathComponent("\(name).png")) { script(monitor, camera) } })
        }
        for (name, stage) in [("等相机", Monitor.Stage.waiting), ("连接中", .preparing("找到了 DC-S5，正在连接")), ("出问题", .trouble("相机现在是 PC(Storage) 模式，只能读卡。把相机菜单里的“USB 模式”改成 PC(Tether)，再插一次线。"))] {
            for (kind, size) in [("竖", tall), ("横", wide)] {
                let hint = stage == .waiting ? Plug(wired: true, devices: []).hint(late: true) : nil
                let view = ZStack { Color.black; Guide(stage: stage, hint: hint, log: Log()) }.preferredColorScheme(.dark)
                all.append(Task { await shoot(view, size, folder.appendingPathComponent("\(name)-\(kind).png")) {} })
            }
        }
        for one in all { await one.value }
    }

    /// 接上假相机。turn 是相机怎么拿着，shape 是画面的高比宽。
    static func live(_ turn: UInt16 = 0, _ shape: Double = 9.0 / 16) -> (Monitor, FakeCamera) {
        let monitor = Monitor(), camera = FakeCamera()
        camera.picture = { n, width, _ in testPicture(n, width, Int(Double(width) * shape), turn) }
        camera.turn = turn
        camera.delay = .milliseconds(15)
        monitor.ready(camera, "DC-S5")
        return (monitor, camera)
    }

    static func shoot(_ view: some View, _ size: CGSize, _ file: URL, _ script: () -> Void) async {
        let host = NSHostingView(rootView: view.frame(width: size.width, height: size.height).environment(\.colorScheme, .dark))
        let window = NSWindow(contentRect: CGRect(origin: CGPoint(x: -5000, y: -5000), size: size), styleMask: [.borderless], backing: .buffered, defer: false)
        window.appearance = NSAppearance(named: .darkAqua)
        window.isReleasedWhenClosed = false
        window.contentView = host
        window.orderBack(nil)
        try? await Task.sleep(for: .seconds(2))
        script()
        try? await Task.sleep(for: .seconds(2.6))
        host.layoutSubtreeIfNeeded()
        let scale = 2.0, space = CGColorSpace(name: CGColorSpace.sRGB)!
        let page = CGContext(data: nil, width: Int(size.width * scale), height: Int(size.height * scale), bitsPerComponent: 8, bytesPerRow: 0, space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        page.translateBy(x: 0, y: size.height * scale)
        page.scaleBy(x: scale, y: -scale)           // 界面的坐标从左上角算起
        host.layer!.render(in: page)
        let rep = NSBitmapImageRep(cgImage: page.makeImage()!)
        try! rep.representation(using: .png, properties: [:])!.write(to: file)
        print(file.path)
        window.close()
    }

    /// 一张会动的测试图：天空、地面、一个走过去的圆，还有灰阶。相机竖着时，景物在送来的画面里是躺着的。
    nonisolated static func testPicture(_ n: Int, _ width: Int, _ height: Int, _ turn: UInt16) -> Data {
        let space = CGColorSpace(name: CGColorSpace.sRGB)!, lying = turn % 2 == 1, w = Double(lying ? height : width), h = Double(lying ? width : height)
        let page = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0, space: space, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
        page.translateBy(x: Double(width) / 2, y: Double(height) / 2)
        page.rotate(by: Double(turn) * .pi / 2)         // 这里正的角度是逆时针
        page.translateBy(x: -w / 2, y: -h / 2)
        let sky = CGGradient(colorsSpace: space, colors: [CGColor(srgbRed: 0.9, green: 0.75, blue: 0.6, alpha: 1), CGColor(srgbRed: 0.25, green: 0.45, blue: 0.7, alpha: 1)] as CFArray, locations: [0, 1])!
        page.drawLinearGradient(sky, start: CGPoint(x: 0, y: h * 0.35), end: CGPoint(x: 0, y: h), options: [])
        page.setFillColor(CGColor(srgbRed: 0.2, green: 0.27, blue: 0.2, alpha: 1))
        page.fill(CGRect(x: 0, y: 0, width: w, height: h * 0.36))
        page.setFillColor(CGColor(srgbRed: 0.95, green: 0.9, blue: 0.8, alpha: 1))
        page.fillEllipse(in: CGRect(x: w * (0.2 + 0.6 * Double(n % 120) / 120), y: h * 0.5, width: h * 0.14, height: h * 0.14))
        for i in 0..<11 {
            page.setFillColor(gray: Double(i) / 10, alpha: 1)
            page.fill(CGRect(x: w * Double(i) / 11, y: 0, width: w / 11 + 1, height: h * 0.06))
        }
        return NSBitmapImageRep(cgImage: page.makeImage()!).representation(using: .jpeg, properties: [.compressionFactor: 0.9])!
    }
}
