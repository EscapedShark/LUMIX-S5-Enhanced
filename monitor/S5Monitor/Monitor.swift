import ImageIO
import SwiftUI

/// 界面看到的全部状态。连上相机以后，在后台跑 LiveSession。
///
/// 出过画面以后，断了也停在最后一帧上自己重新连，只在画面上写一句为什么停。相机真的走了、怎么也连不上，才换成说明那一页。
@MainActor
final class Monitor: ObservableObject {
    enum Stage: Equatable {
        case waiting                    // 还没有相机
        case preparing(String)          // 在连，写着正在做什么
        case live                       // 有画面，或者停在最后一帧
        case trouble(String)            // 出了问题，写着怎么办
    }

    /// 刚点的一处，照相机送来的画面算，和怎么转没有关系。左上角是 (0, 0)，右下角是 (1, 1)。
    struct Mark: Equatable { let id: Int, place: CGPoint }

    @Published private(set) var stage = Stage.waiting
    @Published private(set) var paused: String?         // 画面停住了，写着为什么
    @Published private(set) var hint: String?           // 还没有相机时，手机的 USB 口上是什么情况
    @Published private(set) var camera = ""
    @Published private(set) var size = CGSize.zero      // 画面转正以后的大小。还没有画面时是零
    @Published private(set) var turn = Turn.level       // 画面转了多少
    @Published private(set) var rate = 0
    @Published private(set) var recordingSince: Date?
    @Published private(set) var switching = false       // 按了录像键，相机还没有答应
    @Published private(set) var shooting: Date?         // 按了快门，还没有听到照片存好。从这时算起
    @Published private(set) var message: String?        // 说完几秒就收走的一句话
    @Published private(set) var mark: Mark?
    @Published private(set) var areaBefore: UInt16?     // 点过画面，相机现在只看那一处，它的对焦区域原来是这个，还没有还

    let screen = Screen()
    let log = Log()
    var aside = Turn.level              // 手机倒竖着，界面却没有跟着转：画面还要多转这么多

    private var link: CameraLink?
    private var port: (any PTPPort)?
    private var session: LiveSession?
    private var work: Task<Void, Never>?
    private var arrivals: [Date] = []
    private(set) var failures = 0       // 连着几次没有取到一帧就断了
    private var active = true           // App 在前台
    private var shown = Date.distantPast, begun = Date.distantPast      // 上一帧；上一次开始取画面
    private var left: Date?             // 相机什么时候不见的
    private var held = Turn.level       // 相机是怎么拿的
    private var marks = 0
    private var telling: Task<Void, Never>?
    private let plug: () -> Plug?
    private var plugged: Plug?, since = Date(), asked = false       // 口上现在是什么；从什么时候起是这样；这一次有没有问过系统
    private let second: Double          // 测试里调快
    private static let tries = 3
    private static let still = 1.5, away = 4.0, blank = 8.0, late = 5.0, develop = 4.0      // 画面停多久说一声；相机不见了等多久；一直没有画面等多久；插上了没有动静等多久；照片存好等多久。单位秒

    init(second: Double = 1, plug: @escaping () -> Plug? = Plug.now) {
        self.second = second
        self.plug = plug
        Task { [weak self] in
            while self?.look() != nil { try? await Task.sleep(for: .seconds(0.25 * second)) }
        }
    }

    /// 开始找相机。
    func start() {
        if link == nil, port == nil { connect().start() }
    }

    /// 准备好找相机的那一层，还没有开始找。测试从这里接上假的系统相机。
    func connect() -> CameraLink {
        let log = log, link = CameraLink(change: { [weak self] change in MainActor.assumeIsolated { self?.handle(change) } }, note: { log.add($0) }, second: second)
        self.link = link
        return link
    }

    private func handle(_ change: CameraLink.Change) {
        switch change {
        case .preparing(let text):
            left = nil
            if stage != .live, failures < Self.tries { stage = .preparing(text) }
        case .ready(let port, let name): ready(port, name)
        case .event(let event): hear(event)
        case .closed: lost()
        case .resumed: run()
        case .problem(let text): stage = .trouble(text)
        case .gone: gone()
        }
    }

    /// 相机可以用了。只看取景和界面的测试从这里接上假相机。
    func ready(_ port: any PTPPort, _ name: String) {
        stop()
        self.port = port
        camera = name
        left = nil
        run()
    }

    /// 相机不见了：线拔了，或者相机关了。线碰一下也会这样，马上就回来，所以有画面时先停在最后一帧上等一等。
    func gone() {
        stop()
        port = nil
        work = nil                      // 线已经拔了，不用等它收尾
        failures = 0
        left = Date()
        if stage != .live { leave() }
    }

    /// 回到“接上相机”那一页，什么都不留。
    private func leave() { (stage, recordingSince, mark, size) = (.waiting, nil, nil, .zero) }

    private func run() {
        guard active, session == nil, let port, link?.suspended != true else { return }
        begun = Date()
        if stage != .live, failures < Self.tries { stage = .preparing("正在打开取景") }
        let log = log, session = LiveSession(port: port, pace: LiveSession.Pace(second: second), areaBefore: areaBefore, note: { log.add($0) }), before = work
        self.session = session
        work = Task.detached(priority: .userInitiated) { [weak self] in
            await before?.value         // 上一次的先收完尾，两边的命令不能混在一起
            if Task.isCancelled { return }
            var problem: (any Error)?
            do {
                try await session.run(news: { [weak self] in await self?.hear($0, from: session) }, picture: { [weak self] in await self?.show($0, from: session) })
            } catch { problem = error }
            await session.finish(news: { [weak self] in await self?.hear($0, from: session) })      // 出了错也收尾：相机还听得见的话，屏幕要还给它；听不见的话这几条马上就失败
            if let problem {
                log.add("取景断了：\(problem)")
                await self?.lost(session)
            }
        }
    }

    private func stop() {
        work?.cancel()
        session = nil
        (switching, shooting) = (false, nil)
        arrivals = []
    }

    /// 已经换了一次连接的话，上一次迟到的消息不能算数。
    private func lost(_ session: LiveSession) {
        if session === self.session { lost() }
    }

    /// 取景断了，但线还插着：重新打开会话再来。一连几次都一帧没有，就告诉用户怎么办，后台照样接着试。
    private func lost() {
        stop()
        port = nil                      // 这条连线不能再用，等新的
        failures += 1
        if failures >= Self.tries {
            stage = .trouble("相机一连上就断开。换一根线，或者关开一次相机，再插一次。")
        } else if stage != .live {
            stage = .preparing("断开了，正在重新连接")
        }
        link?.reopen(after: failures)
    }

    /// App 切到后台时系统不让用 USB，先收好；回来再接着取。相机可能正好在后台时准备好，那也等回来再说。
    func setActive(_ active: Bool) {
        guard active != self.active else { return }
        self.active = active
        log.add(active ? "App 回到前台" : "App 去了后台")
        if active { shown = Date(); return run() }      // 从回来的时候起，重新算画面停了多久
        stop()
        #if os(iOS)
        // 收尾还要发几条命令，请系统晚一点让 App 睡。
        let ending = work, done = DispatchSemaphore(value: 0)
        Task { await ending?.value; done.signal() }
        ProcessInfo.processInfo.performExpiringActivity(withReason: "把屏幕还给相机") { expired in
            if expired { done.signal() } else { done.wait() }
        }
        #endif
    }

    /// 隔一会儿看一眼：画面停住了就写上为什么，等得太久就换成说明那一页。
    private func look() {
        func passed(_ since: Date, _ seconds: Double) -> Bool { -since.timeIntervalSinceNow > seconds * second }
        guard active else { return }
        lookAtPlug(passed)
        var why: String?
        if stage == .live, let left, passed(left, Self.away) {
            leave()
        } else if stage == .live, passed(shown, Self.still) {
            let again = port == nil || begun > shown && !passed(begun, Self.blank)      // 还没有重新连上，或者连上了，头一帧还在路上
            why = left != nil ? "相机不见了，正在等它回来" : again ? "断开了，正在重新连接" : shooting != nil ? "正在拍照，拍完画面就回来" : "相机暂时没有给画面。它在菜单或者回放里的话，退出来就好。"
        } else if case .preparing = stage, port != nil, passed(begun, Self.blank) {
            stage = .trouble("连上了相机，但是没有画面。看看“USB 模式”是不是 PC(Tether)；相机在菜单或者回放里的话，退出来。还不行就关开一次相机，再插一次线。")
        }
        if let shooting, why == nil, passed(shooting, Self.develop) {       // 自拍要数好几秒，那样的话晚一点还会说拍好了
            self.shooting = nil
            say("相机还没有说拍好了。没有对上焦时，它不会拍")
        }
        guard why != paused else { return }
        paused = why
        if let why { rate = 0; log.add("画面停住了（手机发热程度 \(ProcessInfo.processInfo.thermalState.rawValue)）：\(why)") }
    }

    /// 还没有相机时，看一眼手机的 USB 口，写在“接上相机”下面。
    private func lookAtPlug(_ passed: (Date, Double) -> Bool) {
        let now = stage == .waiting ? plug() : nil
        if now != plugged {
            (plugged, since, asked) = (now, Date(), false)
            if let now { log.add("手机的 USB 口：\(now.wired ? "线接通了" : "没有接通")，\(now.devices.isEmpty ? "没有认出设备" : "认出了 \(now.devices.joined(separator: "、"))")") }
        }
        let late = passed(since, Self.late), new = now?.hint(late: late)
        if new != hint { hint = new }
        if late, !asked, now?.devices.isEmpty == false {
            asked = true
            log.askSystem(since: since - 10)
        }
    }

    /// 相机发来了通知。
    func hear(_ event: PTPEvent) { session?.ask(.notice(event)) }

    /// 拍一张，存在相机的卡里。存好之前再按不算；录像的时候不拍。
    func shoot() {
        guard let session, shooting == nil, recordingSince == nil, !switching else { return }
        shooting = Date()
        session.ask(.shoot)
    }

    /// 相机答应之前再按不算，不然会发出两次“开始”。
    func toggleRecording() {
        guard let session, !switching else { return }
        switching = true
        session.ask(.record(recordingSince == nil))
    }

    func focus() { session?.ask(.focus) }
    func giveBackArea() { session?.ask(.giveBackArea) }

    /// 点了画面上的一处：对焦在那里。
    func focus(at place: CGPoint) {
        guard let session else { return }
        marks += 1
        let new = Mark(id: marks, place: place)
        mark = new
        session.ask(.focusAt(place))
        Task { try? await Task.sleep(for: .seconds(4 * second)); if mark == new { mark = nil } }
    }

    private func hear(_ news: LiveSession.News, from session: LiveSession) {
        if case .area(let before) = news, before == nil || session === self.session {               // 收尾时还的也要知道，那时已经不是现在这一次了
            if before == nil { message = nil } else if areaBefore == nil { say("相机现在只看这一处，点“还原对焦区域”换回原来的") }
            areaBefore = before
        }
        guard session === self.session else { return }
        switch news {
        case .area: break
        case .recording(let on):
            switching = false
            if on != (recordingSince != nil) { recordingSince = on ? Date() : nil }
        case .shot:
            shooting = nil
            say("拍好了")
        case .failed(let text):
            (switching, shooting, mark) = (false, nil, nil)
            say(text)
        }
    }

    private func say(_ text: String) {
        message = text
        telling?.cancel()
        telling = Task { try? await Task.sleep(for: .seconds(3 * second)); if !Task.isCancelled { message = nil } }
    }

    /// 在后台解开 JPEG，再交给屏幕，照相机拿着的方向转正。返回送来的画面多宽，解不开就没有。
    ///
    /// 录着的时候不跟着转：一段录像从头到尾是一个方向，开始时怎么拿就是怎么样。
    nonisolated private func show(_ frame: Frame, from session: LiveSession) async -> Int? {
        let options = [kCGImageSourceShouldCacheImmediately: true] as CFDictionary
        guard let source = CGImageSourceCreateWithData(frame.jpeg as CFData, nil), let image = CGImageSourceCreateImageAtIndex(source, 0, options) else { return nil }
        await MainActor.run {
            guard session === self.session else { return }
            if let turn = frame.turn, recordingSince == nil || size == .zero { held = turn }
            let now = Date(), turn = held + aside, new = turn.sideways ? CGSize(width: image.height, height: image.width) : CGSize(width: image.width, height: image.height)
            screen.show(image, turn)
            arrivals.append(now)
            arrivals.removeAll { now.timeIntervalSince($0) > 1 }
            if rate != arrivals.count { rate = arrivals.count }
            if size != new || turn != self.turn {
                (size, self.turn) = (new, turn)
                log.add("画面 \(Int(new.width))×\(Int(new.height))" + (turn == .level ? "" : "，顺时针转了 \(turn.rawValue * 90) 度"))
            }
            if stage != .live { stage = .live }
            if paused != nil {
                paused = nil
                if shooting != nil { shooting = now }                   // 曝光完了，照片这才去存
                log.add(String(format: "画面又来了，停了 %.1f 秒", now.timeIntervalSince(shown)))
            }
            if begun > shown { failures = 0; link?.worked() }       // 这次连接的头一帧
            shown = now
        }
        return image.width
    }
}
