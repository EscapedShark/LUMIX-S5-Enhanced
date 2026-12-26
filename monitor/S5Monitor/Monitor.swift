import ImageIO
import os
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
    @Published private(set) var lying = false           // 界面躺着，画面还是正的：手机倒竖着，界面没有跟着转
    @Published private(set) var rate = 0
    @Published private(set) var recording = false       // 相机在录像
    @Published private(set) var recordingSince: Date?   // 从什么时候开始录的。没有亲眼看到开始，就不知道
    @Published private var wanted: Bool?                // 按了录像键，要它录或者停，相机还没有答应
    @Published private(set) var shooting: Date?         // 按了快门，还没有听到照片存好。从这时算起
    @Published private(set) var message: String?        // 说完几秒就收走的一句话
    @Published private(set) var mark: Mark?
    @Published private(set) var areaBefore: UInt16?     // 点过画面，相机现在只看那一处，它的对焦区域原来是这个，还没有还
    @Published var assist: Assist { didSet { if assist != oldValue { follow() } } }        // 画面辅助，界面直接改它

    var switching: Bool { wanted != nil }
    /// 画面在屏幕上的宽和高，反挤压以后的。只看比例，有多少个点看 size。
    var shape: CGSize { turn.sideways ? CGSize(width: size.width, height: size.height * assist.squeeze) : CGSize(width: size.width * assist.squeeze, height: size.height) }
    /// 画面在这么大的一块地方里怎么摆。
    func fit(_ room: CGSize) -> Fit { Fit(picture: shape, room: room, turn: turn, fill: assist.fill, lying: lying) }

    let screen = Screen(), wave = Screen()              // 画面；波形
    let log = Log()
    var aside = Turn.level              // 手机倒竖着，界面却没有跟着转：画面还要多转这么多

    private var link: CameraLink?
    private var port: (any PTPPort)?
    private var session: LiveSession?
    private var work: Task<LiveSession, Never>?
    private var arrivals: [Date] = []
    private(set) var failures = 0       // 连着几次没有取到一帧就断了
    private var active = true           // App 在前台
    private var shown = Date.distantPast, begun = Date.distantPast      // 上一帧；上一次开始取画面
    private var left: Date?             // 相机什么时候不见的
    private var held = Turn.level       // 相机是怎么拿的
    private var marks = 0
    private var telling: Task<Void, Never>?
    private var last: CGImage?          // 最近的一帧，没有上过伪色的
    private let store: UserDefaults?    // 画面辅助的选择记在这里，没有就不记
    /// 解画面的那一头照这个做，不用每一帧都来问主线程。waved 是上一次画波形的时候。
    private let order: OSAllocatedUnfairLock<(assist: Assist, waved: Date)>
    private let plug: () -> Plug?
    private var plugged: Plug?, since = Date(), asked = false       // 口上现在是什么；从什么时候起是这样；这一次有没有问过系统
    private let second: Double          // 测试里调快
    private static let tries = 3
    nonisolated private static let calm = 0.06                  // 波形至少隔这么多秒才换：每秒 30 帧时隔一帧一次，15 帧时每帧都换
    private static let still = 1.5, away = 4.0, blank = 8.0, late = 5.0, develop = 4.0      // 画面停多久说一声；相机不见了等多久；一直没有画面等多久；插上了没有动静等多久；照片存好等多久。单位秒

    init(second: Double = 1, store: UserDefaults? = nil, plug: @escaping () -> Plug? = Plug.now) {
        let assist = store?.data(forKey: "assist").flatMap { try? JSONDecoder().decode(Assist.self, from: $0) } ?? Assist()
        order = OSAllocatedUnfairLock(initialState: (assist, .distantPast))
        self.assist = assist
        self.second = second
        self.store = store
        self.plug = plug
        screen.fit(fill: assist.fill, squeeze: assist.squeeze)
        wave.layer.contentsGravity = .resize
        wave.layer.backgroundColor = nil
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
        cut()
        self.port = port
        camera = name
        left = nil
        run()
    }

    /// 相机不见了：线拔了，或者相机关了。线碰一下也会这样，马上就回来，所以有画面时先停在最后一帧上等一等。
    func gone() {
        cut()
        port = nil
        failures = 0
        left = Date()
        if stage != .live { leave() }
    }

    /// 回到“接上相机”那一页，什么都不留。
    private func leave() { (stage, recording, recordingSince, mark, size, last) = (.waiting, false, nil, nil, .zero, nil) }

    private func run() {
        guard active, session == nil, let port, link?.suspended != true else { return }
        begun = Date()
        if stage != .live, failures < Self.tries { stage = .preparing("正在打开取景") }
        let log = log, session = LiveSession(port: port, pace: LiveSession.Pace(second: second), note: { log.add($0) }), before = work
        self.session = session
        work = Task.detached(priority: .userInitiated) { [weak self] in
            let last = await before?.value          // 上一次的先收完尾，两边的命令不能混在一起
            session.follow(last, areaBefore: await self?.areaBefore)
            var problem: (any Error)?
            do {
                try await session.run(news: { [weak self] in await self?.hear($0, from: session) }, picture: { [weak self] in await self?.show($0, from: session) })
            } catch { problem = error }
            await session.finish(news: { [weak self] in await self?.hear($0, from: session) })      // 出了错也收尾：相机还听得见的话，屏幕要还给它；听不见的话这几条马上就失败
            if let problem {
                log.add("取景断了：\(problem)")
                await self?.lost(session)
            }
            return session
        }
    }

    private func stop() {
        work?.cancel()
        if let area = session?.areaBefore { areaBefore = area }     // 可能正在换对焦区域，还没有说到这里：走了以后再说就没有人听了
        session = nil
        (wanted, shooting) = (nil, nil)
        arrivals = []
    }

    /// 连线断了，不能再用。还没有做成的都不做了，也要说一声。
    private func cut() {
        let waiting = session?.take { _ in true } ?? []
        stop()
        skip(waiting)
    }

    /// 已经换了一次连接的话，上一次迟到的消息不能算数。只是它收尾的时候又按的停止录像，没有人做，要说一声。
    private func lost(_ session: LiveSession) {
        if session === self.session { lost() } else { skip(session.take { $0 == .record(false) }) }
    }

    /// 取景断了，但线还插着：重新打开会话再来。一连几次都一帧没有，就告诉用户怎么办，后台照样接着试。
    private func lost() {
        cut()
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
        if active {
            (shown, recordingSince) = (Date(), nil)     // 从回来的时候起，重新算画面停了多久。不知道离开的时候录像停过没有，时间不能接着算
            return run()
        }
        stop()
        #if os(iOS)
        // 收尾还要发几条命令，请系统晚一点让 App 睡。
        let ending = work, done = DispatchSemaphore(value: 0)
        Task { _ = await ending?.value; done.signal() }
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
        if recordingSince != nil, port == nil || begun > shown, passed(shown, Self.away) { recordingSince = nil }       // 断开太久，不知道这当中停过没有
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

    /// 还没有相机时，看一眼手机的 USB 口，写在“接上相机”下面。记录会发给别人看，所以别的设备叫什么只写在界面上。
    private func lookAtPlug(_ passed: (Date, Double) -> Bool) {
        let now = stage == .waiting ? plug() : nil
        if now != plugged {
            (plugged, since, asked) = (now, Date(), false)
            if let now { log.add("手机的 USB 口：\(now.wired ? "线接通了" : "没有接通")，\(now.devices.isEmpty ? "没有认出设备" : "认出了 \(now.devices.map { Lumix.named($0) ? $0 : "别的设备" }.joined(separator: "、"))")") }
        }
        let late = passed(since, Self.late), new = now?.hint(late: late)
        if new != hint { hint = new }
        if late, !asked, now?.devices.contains(where: Lumix.named) == true {
            asked = true
            log.askSystem(since: since - 10)
        }
    }

    /// 相机发来了通知。
    func hear(_ event: PTPEvent) { session?.ask(.notice(event)) }

    /// 拍一张，存在相机的卡里。存好之前再按不算；录像的时候不拍。
    func shoot() {
        guard shooting == nil, !recording, !switching, ask(.shoot) else { return }
        shooting = Date()
    }

    /// 相机答应之前再按不算，不然会发出两次“开始”。
    func toggleRecording() {
        guard !switching, ask(.record(!recording)) else { return }
        wanted = !recording
    }

    func focus() { ask(.focus) }
    func giveBackArea() { ask(.giveBackArea) }

    /// 点了画面上的一处：对焦在那里。
    func focus(at place: CGPoint) {
        guard ask(.focusAt(place)) else { return }
        marks += 1
        let new = Mark(id: marks, place: place)
        mark = new
        Task { try? await Task.sleep(for: .seconds(4 * second)); if mark == new { mark = nil } }
    }

    /// 用户点的事都从这里交出去。返回有没有人接：没有连着就不做，不留到连上以后，那时他说不定已经不想要了。
    @discardableResult
    private func ask(_ wish: LiveSession.Wish) -> Bool {
        guard let session else { skip([wish]); return false }
        session.ask(wish)
        return true
    }

    /// 没有连着，这几件都没有做：记下来，也都说一声，没有停止录像要放在最前面。
    private func skip(_ wishes: [LiveSession.Wish]) {
        for wish in wishes { if let text = wish.text { log.add("\(text)，没有连上相机，没有做") } }
        wishes.forEach(unmark)
        var undone: [String] = []
        for text in (wishes.filter { $0 == .record(false) } + wishes).compactMap(\.undone) where !undone.contains(text) { undone.append(text) }
        if !undone.isEmpty { say((["没有连上相机"] + undone).joined(separator: "，")) }
    }

    /// 相机那一头来的消息。已经换了一次连接的话，上一次的只听收尾的结果：停下了录像、还了对焦区域、哪件事没做成。
    private func hear(_ news: LiveSession.News, from session: LiveSession) {
        let current = session === self.session
        switch news {
        case .area(let before) where before == nil || current:
            if before == nil { message = nil } else if areaBefore == nil { say("相机现在只看这一处，点“还原对焦区域”换回原来的") }
            areaBefore = before
        case .recording(let on) where !on || current:
            if current, wanted == on { wanted = nil }           // 刚接上时会先说一次现在的样子，那不是答应
            guard on != recording else { return }
            if recording { shooting = nil }                     // 停止录像也会多出一个文件，说不准照片存好没有，就不说了
            if on, let turn = session.turn { held = turn }      // 开始录之前取到的最后一帧，可能还没有显示出来
            (recording, recordingSince) = (on, on ? Date() : nil)
        case .rolling where current: recording = true           // 短暂断开以前就看着它录的，时间还在，接着算
        case .shot where current:
            shooting = nil
            say("拍好了")
        case .failed(let wish, let text):
            switch wish {                                       // 只收走这件事自己的，别的还在等相机
            case .record: if current { wanted = nil }           // 上一次连接里的也要说：没有停成的话，相机还在录
            case _ where !current: if message != nil { return }                     // 断开时说过的更要紧，不要盖住
            case .shoot: shooting = nil
            case .focusAt: unmark(wish)
            case .focus, .giveBackArea, .notice: break
            }
            say(text)
        default: break
        }
    }

    /// 这一处没有对上焦，把框收走。后来又点了别处，那个框留着。
    private func unmark(_ wish: LiveSession.Wish) {
        if case .focusAt(let place) = wish, mark?.place == place { mark = nil }
    }

    /// 画面辅助换了一样：记住，马上照新的来。
    private func follow() {
        order.withLock { [assist] in $0.assist = assist }
        store?.set(try? JSONEncoder().encode(assist), forKey: "assist")
        screen.fit(fill: assist.fill, squeeze: assist.squeeze)
        redraw()
    }

    /// 最近的一帧照现在选的重画一遍。画面停着的时候，等不来下一帧。
    private func redraw() {
        guard let last else { return }
        let luma = assist.colors || assist.wave ? Luma(last) : nil
        screen.show(assist.colors ? luma?.painted(assist.scale) ?? last : last, turn)
        if assist.wave, let luma, let drawn = Wave(luma, turn).image { wave.show(drawn, .level) }
    }

    /// 盖着镜头盖点一下：量一量黑落在哪里，记住送来的 V-Log 画面是哪一种刻度。量的就是屏幕上这一帧。
    func calibrate() {
        guard stage == .live, paused == nil, let last, let (black, even) = Luma(last)?.middle else { return say("现在没有画面，没有校准") }
        let found = Scale.of(black: black, even: even), level = String(format: "%.1f%%", black * 100)
        log.add("校准黑位：量到 \(level)，\(Int(even * 100))% 的地方和它差不多，\(found == nil ? "不像 V-Log 的黑" : found == .vlog ? "照编码的比例" : "64–940 拉满了")")
        guard let found else { return say(even < 0.9 ? "没有校准：画面不是一片黑，镜头盖没有盖好" : "没有校准：黑位在 \(level)。镜头盖没有盖好，相机不是 V‑Log，或者开着 LUT") }
        assist.stretched = found == .stretched
        say("校准好了：黑位在 \(level)")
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
        let (assist, waving) = order.withLock { order in
            let now = Date(), waving = order.assist.wave && now.timeIntervalSince(order.waved) >= Self.calm
            if waving { order.waved = now }
            return (order.assist, waving)
        }
        let luma = assist.colors || waving ? Luma(image) : nil, painted = assist.colors ? luma?.painted(assist.scale) : nil         // 两样都没有开，就什么都不多做
        let turn = await MainActor.run { () -> Turn? in
            guard session === self.session else { return nil }
            if let turn = frame.turn, !recording || size == .zero { held = turn }
            let now = Date(), turn = held + aside, new = turn.sideways ? CGSize(width: image.height, height: image.width) : CGSize(width: image.width, height: image.height)
            last = image
            screen.show(painted ?? image, turn)
            arrivals.append(now)
            arrivals.removeAll { now.timeIntervalSince($0) > 1 }
            if rate != arrivals.count { rate = arrivals.count }
            if size != new || turn != self.turn {
                (size, self.turn) = (new, turn)
                log.add("画面 \(Int(new.width))×\(Int(new.height))" + (turn == .level ? "" : "，顺时针转了 \(turn.rawValue * 90) 度"))
            }
            if lying != aside.sideways { lying = aside.sideways }       // 和画面一起换：画面停着的时候，它还是原来那个方向
            if stage != .live { stage = .live }
            if paused != nil {
                paused = nil
                if shooting != nil { shooting = now }                   // 曝光完了，照片这才去存
                log.add(String(format: "画面又来了，停了 %.1f 秒", now.timeIntervalSince(shown)))
            }
            if begun > shown { failures = 0; link?.worked() }       // 这次连接的头一帧
            shown = now
            if assist != self.assist { redraw() }                   // 上色的时候用户又换了
            return turn
        }
        if waving, let luma, let turn, let drawn = Wave(luma, turn).image {        // 画面先显示。波形要等到这时，才知道画面转了多少
            await MainActor.run { if session === self.session { wave.show(drawn, .level) } }
        }
        return image.width
    }
}
