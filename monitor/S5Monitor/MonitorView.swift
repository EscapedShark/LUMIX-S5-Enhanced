import SwiftUI

let accent = Color(red: 1, green: 0.72, blue: 0.2)      // 和相机里的菜单同一种颜色

struct MonitorView: View {
    @StateObject var monitor = Monitor()
    @Environment(\.scenePhase) private var phase
    @State var controls = true                                  // 文字和按钮显示着；收起来时只留一个淡淡的眼睛
    @State var panel = false                                    // 画面辅助的面板开着
    @State var islandOnRight = false                            // 横着拿时，灵动岛在右边

    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()
            if monitor.stage == .live {
                GeometryReader { room in
                    let safe = room.safeAreaInsets, all = CGSize(width: room.size.width + safe.leading + safe.trailing, height: room.size.height + safe.top + safe.bottom)
                    let band = band(all, safe)
                    picture(CGSize(width: all.width, height: band.height)).padding(.top, band.top).frame(width: all.width, height: all.height, alignment: .top).ignoresSafeArea()
                    if monitor.recording { Rectangle().strokeBorder(.red, lineWidth: 4).ignoresSafeArea().allowsHitTesting(false) }
                    if panel { Color.clear.contentShape(Rectangle()).onTapGesture { panel = false }.ignoresSafeArea() }        // 点面板外面就收起来，不当成点了画面
                    overlay(room.size, all, safe)
                }
            } else {
                Guide(stage: monitor.stage, hint: monitor.hint, log: monitor.log)
            }
        }
        .preferredColorScheme(.dark)
        .persistentSystemOverlays(.hidden)      // 屏幕底下那条横线也不要
        .onAppear {
            monitor.start()
            #if os(iOS)
            UIApplication.shared.isIdleTimerDisabled = true     // 当监视器用，屏幕不能自己熄
            UIDevice.current.beginGeneratingDeviceOrientationNotifications()
            islandOnRight = interface == .landscapeLeft         // 打开时已经横着：那时不会有通知
            #endif
        }
        #if os(iOS)
        .onReceive(NotificationCenter.default.publisher(for: UIDevice.orientationDidChangeNotification)) { _ in
            let now = UIDevice.current.orientation              // 说的是手机顶端朝哪边。平放着的时候不用管
            if now.isLandscape { islandOnRight = now == .landscapeRight }
            if now.isLandscape || now.isPortrait { monitor.aside = now == .portraitUpsideDown ? upsideDown : .level }
        }
        #endif
        .onChange(of: phase) { _, phase in
            if phase != .inactive { monitor.setActive(phase == .active) }
        }
    }

    #if os(iOS)
    private var interface: UIInterfaceOrientation? { (UIApplication.shared.connectedScenes.first as? UIWindowScene)?.effectiveGeometry.interfaceOrientation }

    /// 手机顶端朝下时，全面屏的 iPhone 不让界面倒过来，它还停在原来的方向上。手机固定在相机上、一起竖过来，就可能这样：按钮和字躺着没关系，画面要正。
    private var upsideDown: Turn {
        guard UIDevice.current.userInterfaceIdiom == .phone else { return .level }
        return interface == .landscapeRight ? .right : interface == .landscapeLeft ? .left : .over
    }
    #endif

    /// 点画面上的一处，相机就对焦在那里。两个手指张开填满屏幕，捏拢看完整画面。
    private func picture(_ room: CGSize) -> some View {
        let fit = monitor.fit(room)
        return ScreenView(screen: monitor.screen)
            .opacity(monitor.paused == nil ? 1 : 0.4)
            .contentShape(Rectangle())
            .onTapGesture { point in
                if let place = fit.place(of: point) { monitor.focus(at: place) }
            }
            .simultaneousGesture(MagnifyGesture().onEnded { if abs($0.magnification - 1) > 0.1 { monitor.assist.fill = $0.magnification > 1 } })
            .overlay { if monitor.assist.ratio != nil || monitor.assist.thirds || monitor.assist.cross { Guides(fit: fit, assist: monitor.assist) } }
            .overlay { if let mark = monitor.mark { Target().id(mark.id).position(fit.point(of: mark.place)) } }
            .frame(width: room.width, height: room.height)
    }

    /// 画面摆在屏幕的哪一段里，从上往下算。相机和手机都竖着的时候，画面差不多和屏幕一样高：往上挪一点，底下正好放得下按钮，但是不挪到灵动岛后面去。
    /// 反挤压以后更高，躲不开灵动岛了，就缩到它和按钮之间。
    private func band(_ all: CGSize, _ safe: EdgeInsets) -> (top: CGFloat, height: CGFloat) {
        let spare = (all.height - all.width * monitor.shape.height / max(1, monitor.shape.width)) / 2, bottom = 64 + safe.bottom + gap(safe)     // 上下各空多高；按钮占多高
        if monitor.assist.fill || all.width > all.height { return (0, all.height) }
        return safe.top >= 40 && spare < safe.top ? (safe.top, all.height - safe.top - bottom) : (0, all.height - 2 * max(0, min(bottom - spare, spare - safe.top)))
    }

    /// 竖着拿时，按钮底下再空多少。全面屏底下那条横线已经让开了，就不用再空。
    private func gap(_ safe: EdgeInsets) -> CGFloat { safe.bottom > 0 ? 0 : 12 }

    /// 尽量不挡画面。竖着拿：文字在灵动岛或刘海的两边，按钮在下。横着拿：手机比画面宽，两边空着，按钮放一边，文字放另一边。灵动岛或刘海占着一边的正中间，
    /// 按钮在它对面，文字分在它的上下两头。填满屏幕、画面本身很宽，或者手机没有刘海时，才压在画面上。
    ///
    /// 色标、波形、画面为什么停住和说的话在当中一列，画面辅助的面板夹在这一列和按钮之间，谁也不盖住谁。色标和波形是用户自己开了要看的，收起文字和按钮时还留着；
    /// 色标还得让人知道画面的颜色不是真的。放不下的时候先收起波形，字要写全。
    ///
    /// room 是让开了灵动岛和圆角的那一块，里面的位置从它的左上角算起；all 是整个屏幕。
    @ViewBuilder private func overlay(_ room: CGSize, _ all: CGSize, _ safe: EdgeInsets) -> some View {
        let shape = panel ? monitor.size : monitor.shape        // 面板开着时，照没有填满、没有反挤压的样子排：不能一点，面板就从手指底下跑开
        let spare = monitor.assist.fill && !panel ? 0 : (all.width - all.height * shape.width / max(1, shape.height)) / 2      // 两边各空多宽
        let upright = all.width <= all.height, ears = upright && safe.top >= 40, sides = !upright && spare >= 72
        let above = upright && (panel || shape.width > shape.height)      // 波形平常在底下。竖着拿手机、相机横着拍时，画面上面空着，放那里；面板占了底下时也是
        let lines = { (wave: Bool) in VStack(alignment: .leading, spacing: 10) {
            if controls, !ears, !sides {
                ViewThatFits(in: .horizontal) { HStack(spacing: 10) { status; detail }; HStack(spacing: 10) { status } }.lineLimit(1).modifier(Tag()).allowsHitTesting(false)
            }
            if monitor.assist.colors { Legend(assist: monitor.assist) }
            if wave, above { WaveView(wave: monitor.wave, assist: monitor.assist) }
            if controls, !sides { giveBack("还原对焦区域") }
            Spacer(minLength: 0)
            if let paused = monitor.paused {
                Paused(why: paused).frame(maxWidth: .infinity)
                Spacer(minLength: 0)
            }
            if let message = monitor.message { Text(message).fixedSize(horizontal: false, vertical: true).modifier(Tag()).allowsHitTesting(false).frame(maxWidth: sides ? .infinity : nil) }
            if wave, !above { WaveView(wave: monitor.wave, assist: monitor.assist) }
        } }
        let column = ViewThatFits(in: .vertical) { lines(monitor.assist.wave); lines(false) }.frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        let across = HStack(spacing: 12) {
            if panel, islandOnRight { AssistPanel(monitor: monitor) }
            column.frame(minHeight: 0, maxHeight: .infinity, alignment: .top)       // 还是放不下，就往下多出一点，不把旁边的面板顶开
            if panel, !islandOnRight { AssistPanel(monitor: monitor) }
        }
        if sides {
            let reach = min(spare, 146) / 2, left = -safe.leading, right = room.width + safe.trailing, middle = all.height / 2 - safe.top     // 画面很窄时，按钮也要在手边
            buttons(AnyLayout(VStackLayout(spacing: between(all.height)))).position(x: islandOnRight ? left + reach : right - reach, y: middle)
            if controls {
                VStack(alignment: .leading, spacing: 3) {
                    status
                    Spacer()
                    giveBack("还原\n对焦区域")
                    if monitor.areaBefore == nil || all.height >= 390 { detail.padding(.top, 2) }       // 窄机型上，刘海下面只放得下一样
                }
                    .modifier(Small())
                    .frame(width: 2 * reach - 16, height: all.height - 66, alignment: .leading)         // 上下各让开屏幕的圆角
                    .position(x: islandOnRight ? right - reach : left + reach, y: middle)
            }
            across.padding(.vertical, 12).frame(width: all.width - 4 * reach - 16, height: room.height).position(x: all.width / 2 - safe.leading, y: room.height / 2)
        } else {
            Group {
                if upright {
                    VStack(spacing: 12) {
                        column
                        if panel { AssistPanel(monitor: monitor).layoutPriority(1) }
                        buttons(AnyLayout(HStackLayout(spacing: between(room.width))))
                    }
                } else {
                    HStack(spacing: 12) {
                        if !islandOnRight { across }
                        buttons(AnyLayout(VStackLayout(spacing: between(room.height))))
                        if islandOnRight { across }
                    }
                }
            }
            .padding([.top, .horizontal], 12).padding(.bottom, upright ? gap(safe) : 12)
            if controls, ears {
                VStack(spacing: 3) { status }.modifier(Small()).position(x: all.width * 0.16, y: -safe.top / 2)
                VStack(spacing: 3) { detail }.modifier(Small()).position(x: all.width * 0.84, y: -safe.top / 2)
            }
        }
    }

    /// 五个按钮排在这么长的地方，中间隔多远。手机把显示放大以后，要挤一点才放得下。
    private func between(_ length: CGFloat) -> CGFloat { min(20, (length - 24 - 3 * 46 - 2 * 60) / 4) }

    private func buttons(_ layout: AnyLayout) -> some View {
        layout {
            Group {
                Button { monitor.focus() } label: { Image(systemName: "viewfinder").modifier(Round()) }.accessibilityLabel("对焦")
                shutterButton
                recordButton
                Button { panel.toggle() } label: { Image(systemName: "slider.horizontal.3").foregroundStyle(panel ? accent : .white).modifier(Round()) }.accessibilityLabel(panel ? "收起画面辅助" : "画面辅助")
            }
            .opacity(controls ? 1 : 0).allowsHitTesting(controls).accessibilityHidden(!controls)
            Button { withAnimation(.easeOut(duration: 0.15)) { (controls, panel) = (!controls, false) } } label: {
                Image(systemName: controls ? "eye.slash" : "eye").modifier(Round()).opacity(controls ? 1 : 0.35)     // 只能淡图案：整个按钮淡过一半，iOS 27 就不让它收点击了
            }.accessibilityLabel(controls ? "只看画面" : "显示按钮")
        }
        .buttonStyle(.plain)
        .background { if controls { Color.clear.padding(-12).contentShape(Rectangle()).onTapGesture {} } }      // 没点准按钮时，不要当成点了画面。按钮收起来以后，这里也是画面
    }

    /// 点过画面以后，相机只看那一处。点这里换回原来的对焦区域。
    @ViewBuilder private func giveBack(_ title: String) -> some View {
        if monitor.areaBefore != nil {
            Button { monitor.giveBackArea() } label: { Text(title).lineLimit(2).multilineTextAlignment(.center).modifier(Tag()) }
                .buttonStyle(.plain).foregroundStyle(accent).accessibilityLabel("还原对焦区域")
        }
    }

    @ViewBuilder private var status: some View {
        if let since = monitor.recordingSince {
            TimelineView(.periodic(from: since, by: 1)) { now in
                let s = max(0, Int(now.date.timeIntervalSince(since)))
                Text(String(format: "● %02d:%02d", s / 60, s % 60)).foregroundStyle(.red)
            }
        } else if monitor.recording {
            Text("● 录像中").foregroundStyle(.red)
        }
        Text(verbatim: monitor.camera)
    }

    @ViewBuilder private var detail: some View {
        Text(verbatim: "\(Int(monitor.size.width))×\(Int(monitor.size.height))")
        Text(verbatim: "\(monitor.rate) 帧/秒")
    }

    /// 白的拍照，红的录像。录像的时候不能拍照。
    private var shutterButton: some View {
        let busy = monitor.shooting != nil, off = monitor.recording || monitor.switching
        return Button { monitor.shoot() } label: {
            ZStack {
                Circle().strokeBorder(.white, lineWidth: 3).frame(width: 60, height: 60)
                if busy { ProgressView().tint(.white) } else { Circle().fill(.white).frame(width: 46, height: 46) }
            }
            .opacity(off ? 0.3 : 1).contentShape(Circle())
        }
        .disabled(off)
        .accessibilityLabel(busy ? "正在拍照" : "拍照")
    }

    private var recordButton: some View {
        let on = monitor.recording
        return Button { monitor.toggleRecording() } label: {
            ZStack {
                Circle().strokeBorder(.white, lineWidth: 3).frame(width: 60, height: 60)
                RoundedRectangle(cornerRadius: on ? 5 : 23).fill(.red).frame(width: on ? 25 : 46, height: on ? 25 : 46)
            }
            .contentShape(Circle())
        }
        .disabled(monitor.switching)
        .accessibilityLabel(on ? "停止录像" : "开始录像")
    }
}

/// 点过的地方画一个框：先大一点再收拢，过一会儿变淡。
private struct Target: View {
    @State private var settled = false
    @State private var faint = false

    var body: some View {
        Rectangle().strokeBorder(accent, lineWidth: 1.5).frame(width: 72, height: 72).shadow(color: .black.opacity(0.6), radius: 1)
            .scaleEffect(settled ? 1 : 1.5).opacity(faint ? 0.45 : 1).allowsHitTesting(false)
            .onAppear {
                withAnimation(.easeOut(duration: 0.2)) { settled = true }
                withAnimation(.easeOut(duration: 0.4).delay(1.2)) { faint = true }
            }
    }
}

/// 画面停住了：最后一帧变暗，上面写着为什么。
private struct Paused: View {
    let why: String

    var body: some View {
        HStack(spacing: 12) {
            ProgressView().controlSize(.small)
            Text(why).font(.system(size: 15, weight: .medium)).fixedSize(horizontal: false, vertical: true)
        }
        .padding(.horizontal, 16).padding(.vertical, 12).background(.black.opacity(0.7), in: RoundedRectangle(cornerRadius: 10))
        .frame(maxWidth: 340).allowsHitTesting(false)
    }
}

/// 压在画面上的小字。
private struct Tag: ViewModifier {
    func body(content: Content) -> some View {
        content.font(.system(size: 13, weight: .medium).monospacedDigit()).padding(.horizontal, 10).padding(.vertical, 6)
            .background(.black.opacity(0.5), in: RoundedRectangle(cornerRadius: 7))
    }
}

/// 黑边里的小字。填满屏幕时底下是画面，靠暗边看清。
private struct Small: ViewModifier {
    func body(content: Content) -> some View { content.font(.system(size: 12, weight: .medium).monospacedDigit()).lineLimit(1).minimumScaleFactor(0.7).shadow(color: .black, radius: 2) }
}

/// 圆形的小按钮。
private struct Round: ViewModifier {
    func body(content: Content) -> some View {
        content.font(.system(size: 19, weight: .medium)).frame(width: 46, height: 46).background(.black.opacity(0.5), in: Circle()).contentShape(Circle())
    }
}

/// 点了发送才取记录，那时才是最新的。
private struct Record: Transferable {
    let log: Log
    static var transferRepresentation: some TransferRepresentation { ProxyRepresentation(exporting: \.log.recent) }
}

/// 还没有画面时：现在到哪一步了，要做什么。
struct Guide: View {
    let stage: Monitor.Stage
    var hint: String?
    let log: Log

    private static let steps = [
        "相机菜单“设置 → IN/OUT → USB”：USB 模式选 PC(Tether)，USB供电关掉。只要改一次。",
        "相机开机，拨盘转到要用的模式。",
        "用两头都是 USB‑C 的数据线接上相机。只能充电的线不行。",
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(spacing: 12) {
                if case .trouble = stage { Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(accent) } else { ProgressView().controlSize(.small) }
                Text(title).font(.title3.weight(.semibold)).fixedSize(horizontal: false, vertical: true)
            }
            if let hint { Text(hint).foregroundStyle(accent).fixedSize(horizontal: false, vertical: true) }
            VStack(alignment: .leading, spacing: 12) {
                ForEach(Array(Self.steps.enumerated()), id: \.offset) { i, step in
                    HStack(alignment: .firstTextBaseline, spacing: 10) {
                        Text("\(i + 1)").font(.body.weight(.semibold).monospacedDigit()).foregroundStyle(accent)
                        Text(step).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            ShareLink(item: Record(log: log), preview: SharePreview("S5 监视器的连接记录")) { Label("把连接记录发出去", systemImage: "square.and.arrow.up") }.font(.footnote).tint(accent).padding(.top, 6)
        }
        .frame(maxWidth: 520, alignment: .leading)
        .padding(28)
    }

    private var title: String {
        switch stage {
        case .waiting: "接上相机"
        case .preparing(let text), .trouble(let text): text
        case .live: ""
        }
    }
}
