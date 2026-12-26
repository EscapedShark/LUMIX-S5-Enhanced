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
            ("横屏-录像中-中途接上", wide, 0, { monitor, camera in camera.recording = true; monitor.setActive(false); monitor.setActive(true) }),
            ("横屏-点了一处", wide, 0, { monitor, _ in monitor.focus(at: corner) }),
            ("横屏-停住了", wide, 0, { _, camera in camera.inMenu = true }),
            ("横屏-断开时按了快门", wide, 0, { monitor, _ in monitor.gone(); monitor.shoot() }),
            ("横屏-正在拍", wide, 0, { monitor, _ in monitor.shoot() }),
            ("横屏-拍好了", wide, 0, { monitor, _ in monitor.shoot(); monitor.hear(PTPEvent(FakeCamera.notice(Lumix.saved))!) }),
            ("横屏-不能拍", wide, 0, { monitor, camera in camera.settings[Lumix.Item.dial] = 5; monitor.shoot() }),
            ("横屏-窄机型-录像中-点了一处", CGSize(width: 812, height: 375), 223, { monitor, _ in monitor.toggleRecording(); monitor.focus(at: corner) }),     // 刘海最宽、两边空得最少的那些机型
            ("竖屏", tall, 0, { _, _ in }),
            ("竖屏-点了一处", tall, 0, { monitor, _ in monitor.focus(at: corner) }),
            ("竖屏-不能拍", tall, 0, { monitor, camera in camera.settings[Lumix.Item.dial] = 5; monitor.shoot() }),
            ("竖屏-断开时几件没做", tall, 0, { monitor, camera in           // 要说的话最长的时候
                monitor.toggleRecording()
                Task {
                    try? await Task.sleep(for: .seconds(0.5))       // 断开以后再过 1.5 秒，才写“相机不见了”
                    camera.holding = { _ in true }
                    monitor.toggleRecording(); monitor.focus(at: corner); monitor.giveBackArea(); monitor.gone()
                }
            }),
        ] as [(String, CGSize, CGFloat, (Monitor, FakeCamera) -> Void)] {
            let (monitor, camera) = live()
            let view = MonitorView(monitor: monitor).safeAreaPadding(.horizontal, notch > 0 ? 44 : 0).overlay(alignment: .leading) { Color.gray.frame(width: 33, height: notch) }
            all.append(Task { await shoot(view, size, folder.appendingPathComponent("\(name).png")) { script(monitor, camera) } })
        }
        // 照 iPhone 15 Pro Max 让开灵动岛和底下的横线。头一张是平常拿着相机，其余是相机竖过来拍
        for (name, turn, size, shape, script) in [
            ("竖屏-灵动岛", 0, tall, 43.0 / 64, { monitor, _ in monitor.toggleRecording(); monitor.focus(at: corner) }),
            ("竖屏-灵动岛-录像中-中途接上", 0, tall, 43.0 / 64, { monitor, camera in camera.recording = true; monitor.setActive(false); monitor.setActive(true) }),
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
        for one in all { await one.value }          // 一批一批来：都挤在一起，画得太慢，秒数不对
        // 画面辅助。放得最挤的是窄机型、样样都开着的时候。V-Log 的测试图底下一排，是从 -6 档到 +6 档
        func vlog(_ assist: inout Assist) { (assist.vlog, assist.colors, assist.wave) = (true, true, true) }
        let slim = CGSize(width: 375, height: 812), zoomed = CGSize(width: 320, height: 693)        // 手机把显示放大以后，最窄的
        for (name, turn, size, shape, scale, set, state, script) in [
            ("辅助-竖屏-面板", 0, tall, 9.0 / 16, .normal, { $0.thirds = true }, (true, true, false), { _, _ in }),
            ("辅助-窄竖屏-样样都开", 0, slim, 9.0 / 16, .vlog, { vlog(&$0); ($0.ratio, $0.thirds, $0.cross) = (.scope, true, true) }, (true, true, false), { monitor, _ in monitor.toggleRecording(); monitor.focus(at: corner); monitor.calibrate() }),
            ("辅助-显示放大-面板", 0, zoomed, 9.0 / 16, .vlog, vlog, (true, true, false), { _, _ in }),
            ("辅助-窄竖屏-伪色-波形", 0, slim, 9.0 / 16, .vlog, vlog, (true, false, false), { monitor, _ in monitor.focus(at: corner) }),
            ("辅助-横屏-面板", 0, wide, 9.0 / 16, .vlog, { vlog(&$0); $0.ratio = .flat }, (true, true, false), { _, _ in }),
            ("辅助-横屏-面板-灵动岛在右边", 0, wide, 9.0 / 16, .stretched, { vlog(&$0); ($0.stretched, $0.ratio) = (true, .scope) }, (true, true, true), { monitor, _ in monitor.focus(at: corner) }),
            ("辅助-窄横屏-样样都开", 0, CGSize(width: 812, height: 375), 9.0 / 16, .vlog, { vlog(&$0); ($0.ratio, $0.cross) = (.classic, true) }, (true, true, false), { monitor, _ in monitor.toggleRecording(); monitor.focus(at: corner); monitor.calibrate() }),
            ("辅助-横屏-普通刻度", 0, wide, 9.0 / 16, .normal, { ($0.colors, $0.wave, $0.thirds) = (true, true, true) }, (true, false, false), { _, _ in }),
            ("辅助-横屏-V-Log刻度", 0, wide, 9.0 / 16, .vlog, vlog, (true, false, false), { monitor, _ in monitor.shoot(); monitor.hear(PTPEvent(FakeCamera.notice(Lumix.saved))!) }),
            ("辅助-横屏-波形", 0, wide, 43.0 / 64, .vlog, { ($0.vlog, $0.wave) = (true, true) }, (true, false, false), { _, _ in }),
            ("辅助-横屏-填满-面板", 0, wide, 43.0 / 64, .normal, { ($0.fill, $0.colors, $0.wave, $0.ratio, $0.cross) = (true, true, true, .scope, true) }, (true, true, false), { monitor, _ in monitor.focus(at: corner) }),
            ("辅助-横屏-反挤压", 0, wide, 9.0 / 16, .normal, { ($0.squeeze, $0.wave, $0.ratio, $0.thirds) = (1.33, true, .flat, true) }, (true, false, false), { monitor, _ in monitor.focus(at: corner) }),
            ("辅助-竖屏-反挤压2倍", 0, tall, 43.0 / 64, .normal, { ($0.squeeze, $0.ratio) = (2, .scope) }, (true, true, false), { monitor, _ in monitor.focus(at: corner) }),
            ("辅助-竖拍-伪色-波形", 1, tall, 9.0 / 16, .vlog, { vlog(&$0); ($0.ratio, $0.thirds) = (.post, true) }, (true, false, false), { monitor, _ in monitor.focus(at: corner) }),
            ("辅助-竖拍-面板", 3, slim, 9.0 / 16, .normal, { ($0.wave, $0.ratio) = (true, .square) }, (true, true, false), { _, _ in }),
            ("辅助-竖拍-反挤压", 3, tall, 9.0 / 16, .normal, { ($0.squeeze, $0.ratio, $0.cross) = (1.33, .tall, true) }, (true, false, false), { monitor, _ in monitor.focus(at: corner) }),
            ("辅助-竖拍-填满", 1, tall, 43.0 / 64, .normal, { ($0.fill, $0.ratio, $0.thirds) = (true, .tall, true) }, (true, false, false), { monitor, _ in monitor.focus(at: corner) }),
            ("辅助-竖拍-横着拿手机", 1, wide, 9.0 / 16, .vlog, { vlog(&$0); $0.ratio = .post }, (true, true, false), { monitor, _ in monitor.focus(at: corner) }),
            ("辅助-只看画面", 0, wide, 9.0 / 16, .vlog, { vlog(&$0); $0.ratio = .scope }, (false, false, false), { _, _ in }),
            ("辅助-停住了", 0, slim, 9.0 / 16, .vlog, vlog, (true, false, false), { _, camera in camera.inMenu = true }),
            ("辅助-显示放大-面板-停住了", 0, zoomed, 9.0 / 16, .vlog, vlog, (true, true, false), { _, camera in camera.inMenu = true }),
            ("辅助-窄横屏-面板-停住了", 0, CGSize(width: 812, height: 375), 9.0 / 16, .vlog, vlog, (true, true, false), { _, camera in camera.inMenu = true }),
            ("辅助-显示放大-横屏-样样都开", 0, CGSize(width: 693, height: 320), 9.0 / 16, .vlog, { vlog(&$0); ($0.ratio, $0.cross) = (.classic, true) }, (true, true, false), { monitor, _ in monitor.toggleRecording(); monitor.focus(at: corner); monitor.calibrate() }),
            ("辅助-竖拍-手机倒竖着", 1, wide, 9.0 / 16, .vlog, { vlog(&$0); ($0.ratio, $0.thirds) = (.wide, true) }, (true, false, false), { monitor, _ in monitor.aside = .left }),       // 界面躺着，把图往右转着看
        ] as [(String, UInt16, CGSize, Double, Scale, (inout Assist) -> Void, (controls: Bool, panel: Bool, islandOnRight: Bool), (Monitor, FakeCamera) -> Void)] {
            let (monitor, camera) = live(turn, shape, scale), upright = size.height > size.width, side = size == wide || size == tall ? 59.0 : 50
            set(&monitor.assist)
            let view = MonitorView(monitor: monitor, controls: state.controls, panel: state.panel, islandOnRight: state.islandOnRight)
                .safeAreaPadding(upright ? EdgeInsets(top: side, leading: 0, bottom: 34, trailing: 0) : EdgeInsets(top: 0, leading: side, bottom: 21, trailing: side))
                .overlay(alignment: upright ? .top : state.islandOnRight ? .trailing : .leading) { Capsule().fill(.black).stroke(.gray).frame(width: upright ? 126 : 37, height: upright ? 37 : 126).padding(11) }
            all.append(Task { await shoot(view, size, folder.appendingPathComponent("\(name).png")) { script(monitor, camera) } })
        }
        for (name, stage) in [("等相机", Monitor.Stage.waiting), ("连接中", .preparing("找到了 DC-S5，正在连接")), ("出问题", .trouble("只看见一张存储卡，没有看见相机。相机已经接上的话，把它菜单里的“USB 模式”改成 PC(Tether)，再插一次线。"))] {
            for (kind, size) in [("竖", tall), ("横", wide)] {
                let hint = stage == .waiting ? Plug(wired: true, devices: []).hint(late: true) : nil
                let view = ZStack { Color.black; Guide(stage: stage, hint: hint, log: Log()) }.preferredColorScheme(.dark)
                all.append(Task { await shoot(view, size, folder.appendingPathComponent("\(name)-\(kind).png")) {} })
            }
        }
        for one in all { await one.value }
    }

    /// 接上假相机。turn 是相机怎么拿着，shape 是画面的高比宽，scale 是画面用哪种刻度。
    static func live(_ turn: UInt16 = 0, _ shape: Double = 9.0 / 16, _ scale: Scale = .normal) -> (Monitor, FakeCamera) {
        let monitor = Monitor(), camera = FakeCamera()
        camera.picture = { n, width, _ in testPicture(n, width, Int(Double(width) * shape), turn, scale) }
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
    nonisolated static func testPicture(_ n: Int, _ width: Int, _ height: Int, _ turn: UInt16, _ scale: Scale) -> Data {
        func color(_ red: Double, _ green: Double, _ blue: Double) -> CGColor {
            let level = { (v: Double) in scale == .normal ? v : scale.level(pow(v, 2.2)) }
            return CGColor(srgbRed: level(red), green: level(green), blue: level(blue), alpha: 1)
        }
        let space = CGColorSpace(name: CGColorSpace.sRGB)!, lying = turn % 2 == 1, w = Double(lying ? height : width), h = Double(lying ? width : height)
        let page = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0, space: space, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
        page.translateBy(x: Double(width) / 2, y: Double(height) / 2)
        page.rotate(by: Double(turn) * .pi / 2)         // 这里正的角度是逆时针
        page.translateBy(x: -w / 2, y: -h / 2)
        let sky = CGGradient(colorsSpace: space, colors: [color(0.9, 0.75, 0.6), color(0.25, 0.45, 0.7)] as CFArray, locations: [0, 1])!
        page.drawLinearGradient(sky, start: CGPoint(x: 0, y: h * 0.35), end: CGPoint(x: 0, y: h), options: [])
        page.setFillColor(color(0.2, 0.27, 0.2))
        page.fill(CGRect(x: 0, y: 0, width: w, height: h * 0.36))
        page.setFillColor(color(0.95, 0.9, 0.8))
        page.fillEllipse(in: CGRect(x: w * (0.2 + 0.6 * Double(n % 120) / 120), y: h * 0.5, width: h * 0.14, height: h * 0.14))
        for i in 0..<11 {
            page.setFillColor(gray: scale == .normal ? Double(i) / 10 : scale.stops(Double(i) * 1.2 - 6), alpha: 1)
            page.fill(CGRect(x: w * Double(i) / 11, y: 0, width: w / 11 + 1, height: h * 0.06))
        }
        return NSBitmapImageRep(cgImage: page.makeImage()!).representation(using: .jpeg, properties: [.compressionFactor: 0.9])!
    }
}
