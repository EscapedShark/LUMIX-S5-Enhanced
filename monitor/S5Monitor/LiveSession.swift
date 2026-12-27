import Foundation

/// 从接上相机到断开的整个过程：打开、一帧一帧取、换成最大的尺寸，中间插进用户点的操作。
///
/// 所有命令都从 run() 这一个循环里发，所以路上永远只有一条。相机的脾气都在这里处理：没准备好就稍等，太久没有画面就把取景关了再打开。
/// **没有画面不算断**：相机在菜单、回放里，或者正忙的时候，它一直答“还没有”，退出来自己就好。只有连线真的不通了才报错，由外面重新连接。
final class LiveSession: @unchecked Sendable {
    enum Wish: Equatable, Sendable {
        case record(Bool), shoot, focus, focusAt(CGPoint), giveBackArea
        case notice(PTPEvent)           // 不是用户点的：相机发来了通知

        /// 记在连接记录里的话。
        var text: String? {
            switch self {
            case .record(let on): on ? "按了录像" : "按了停止录像"
            case .shoot: "按了拍照"
            case .focus: "按了对焦"
            case .focusAt(let place): String(format: "点了画面，横 %.2f，竖 %.2f", place.x, place.y)
            case .giveBackArea: "按了还原对焦区域"
            case .notice: nil
            }
        }

        /// 没有连着，所以没有做：要告诉用户的话。
        var undone: String? {
            switch self {
            case .record(let on): on ? "没有开始录像" : "没有停止录像，相机可能还在录"
            case .shoot: "没有拍照"
            case .focus, .focusAt: "没有对焦"
            case .giveBackArea: "对焦区域没有换回去"
            case .notice: nil
            }
        }
    }
    enum News: Equatable, Sendable {
        case recording(Bool)            // 刚开始录，或者没有在录
        case rolling                    // 接上时已经在录了，不知道是从什么时候起的
        case shot                       // 在这里按了快门，照片存进卡里了
        case area(before: UInt16?)      // 点过画面，相机现在只看那一处，它的对焦区域原来是这个；已经还了就没有
        case failed(Wish, String)       // 用户点的这件事没做成，不影响取景
    }

    /// 等多久，单位秒。
    struct Pace: Sendable {
        let noPicture, restart, longest, glitch, broken, retry, state, settle, changing, focusing, saving, tally: Double

        /// second：一秒算多久，测试里缩短。
        init(second: Double = 1) {
            noPicture = 0.015 * second          // 相机说还没有画面，隔多久再问
            restart = 4 * second                // 这么久没有画面，把取景关了再打开。还是没有，下一次多等一倍，最多隔 longest
            longest = 30 * second
            glitch = 0.05 * second              // 连线出了错，隔多久再试
            broken = 2.5 * second               // 一直出错这么久，才算断了
            retry = 0.4 * second                // 换尺寸没换成，隔多久再试
            state = 1 * second                  // 隔多久看一次是不是在录像
            settle = 2 * second                 // 按了录像，相机要过一会儿才改口，最多等这么久
            changing = 0.12 * second            // 相机正在换画面，什么都不肯，隔多久再试；等它改口时，隔多久看一次。改了设置以后，它报出来也要过 0.1 秒
            focusing = 2 * second               // 上一次对焦还没有完，相机不理新的，最多等这么久
            saving = 20 * second                // 按下快门以后，画面走了这么久还没有听到照片存好，就是没有拍成。自拍要数 10 秒
            tally = 30 * second                 // 隔多久记一次取得快不快
        }
    }

    /// 在这里按的一次录像，相机还没有改口。
    private struct Press {
        let on: Bool
        let sure: Bool                  // 相机答应了。没有等到回音的话，不知道按下去没有
        let until: ContinuousClock.Instant      // 到这时还没有改口，就是没有按成
    }

    /// 在手机上按的一次快门，还没有听到照片存好。
    private struct Shot {
        let pressed: ContinuousClock.Instant
        var watched = Duration.zero     // 从那以后画面走了多久。曝光的时候画面停着，不算在里面
    }

    private let camera: Lumix
    private let pace: Pace
    private let note: @Sendable (String) -> Void
    private let clock = ContinuousClock()
    private let lock = NSLock()
    // 这几样界面、解画面的那一头也会来拿，所以在锁里。
    private var wishes: [Wish] = []
    private var _owed: (wish: Wish, since: ContinuousClock.Instant)?, _areaBefore: UInt16?, _turn: Turn?
    private var developed: [Developed] = [], tally = Tally()
    // 下面这些只有 run()、它之后的 finish()，和接在后面的那一次用。
    private var opened = false          // 动过相机，走之前要收好
    private var recording: Bool?        // 告诉过用户的状态。没有就是不知道
    private var pressed: Press?
    private var looked: ContinuousClock.Instant?, refusals = 0         // 上一次问录像状态；接连几次不肯说
    private var shot: Shot?
    private var excused: ContinuousClock.Instant?       // 曝光的时候没有画面是应该的，这时以前都不算

    init(port: any PTPPort, pace: Pace = Pace(), note: @escaping @Sendable (String) -> Void = { _ in }) {
        camera = Lumix(port: port)
        self.pace = pace
        self.note = note
    }

    /// 还欠一次对焦：为了哪件事，什么时候要的。
    private var owed: (wish: Wish, since: ContinuousClock.Instant)? {
        get { lock.withLock { _owed } }
        set { lock.withLock { _owed = newValue } }
    }

    /// 点过画面，相机的对焦区域原来是这个，还没有还。
    private(set) var areaBefore: UInt16? {
        get { lock.withLock { _areaBefore } }
        set { lock.withLock { _areaBefore = newValue } }
    }

    /// 最近取来的一帧，相机是怎么拿的。它可能还没有显示出来。
    private(set) var turn: Turn? {
        get { lock.withLock { _turn } }
        set { lock.withLock { _turn = newValue } }
    }

    /// 用户点了一下。下一帧之前就会做。连着在画面上点了几处，只算最后一处。
    func ask(_ wish: Wish) {
        func isPlace(_ wish: Wish) -> Bool { if case .focusAt = wish { true } else { false } }
        lock.withLock {
            if isPlace(wish) { wishes.removeAll(where: isPlace) }
            wishes.append(wish)
        }
    }

    /// 把还没有做成的这几件拿走，不做了。返回是哪些。相机还没有答应的那次对焦也算。
    func take(_ which: (Wish) -> Bool) -> [Wish] {
        lock.withLock {
            let all = (_owed.map { [$0.wish] } ?? []) + wishes
            if let _owed, which(_owed.wish) { self._owed = nil }
            wishes.removeAll(where: which)
            return all.filter(which)
        }
    }

    /// 下一件要做的。刚按过“开始”、不知道按下去没有的那一阵，再按的“开始”和快门先留着：说不定已经在录了。
    private func next() -> Wish? {
        lock.withLock {
            guard let first = wishes.first, !doubtful || ![.record(true), .shoot].contains(first) else { return nil }
            return wishes.removeFirst()
        }
    }

    /// 接在上一次连接的后面，它已经收完尾了。那时刚按过录像的话，相机可能还没有改口，要接着等，不会再发一遍；对焦区域还没有还的话，areaBefore 是原来的。
    func follow(_ last: LiveSession?, areaBefore: UInt16?) { (pressed, self.areaBefore) = (last?.pressed, areaBefore) }

    /// 取得快不快，相机怎么拿着。画面一顿一顿的时候，从记录里看得出是相机没有新画面、路上慢，还是手机解得慢；画面没有跟着转的时候，看得出相机是怎么说的。
    private struct Tally {
        var fetched = 0, shown = 0, late = 0, empty = 0, fetching = Duration.zero, showing = Duration.zero      // 取和解同时在做，所以各算各的
        var ways: Set<UInt16> = [], least = Int16.max, most = Int16.min

        mutating func fetch(_ took: Duration) {
            fetched += 1
            fetching += took
        }

        mutating func show(_ frame: Frame, _ took: Duration) {
            shown += 1
            showing += took
            if let way = frame.way { ways.insert(way) }
            if let roll = frame.roll { (least, most) = (min(least, roll), max(most, roll)) }
        }

        func text(_ took: Duration) -> String {
            func each(_ all: Duration, _ count: Int) -> Int { Int(all / .milliseconds(max(1, count))) }
            return String(format: "这一阵每秒 %.1f 帧：取一帧 %d 毫秒，解开和显示 %d 毫秒，来不及显示 %d 帧，相机说还没有 %d 次。", Double(shown) / (took / .seconds(1)), each(fetching, fetched), each(showing, shown), late, empty)
                + (ways.isEmpty || least > most ? "相机没有说怎么拿着" : "相机的朝向 \(ways.sorted().map(String.init).joined(separator: "、"))，左右倾斜 \(least / 10) 到 \(most / 10) 度")
        }
    }

    /// 解过的一帧：有多宽，解不开就没有；什么时候显示出来的。
    private struct Developed { let frame: Frame, width: Int?, at: ContinuousClock.Instant }

    /// 解开、显示一帧，记下结果，等 run() 来收。
    private func develop(_ frame: Frame, _ picture: @Sendable (Frame) async -> Int?) async {
        let began = clock.now, width = await picture(frame), now = clock.now
        lock.withLock {
            developed.append(Developed(frame: frame, width: width, at: now))
            if width != nil { tally.show(frame, now - began) }
        }
    }

    /// 一直取画面，直到任务被取消（正常返回）或者连线断了（抛出错误）。picture 要说这一帧解开以后有多宽，解不开就没有：收到了但解不开，和没有画面一样对待。
    ///
    /// 上一帧还在解开、显示，就去取下一帧。来不及解的只留最新的一帧：宁可少显示几帧，也不能越来越晚。走之前等正在解的那一帧做完，所以从这里出去以后，不会再有画面来。
    func run(news: @Sendable (News) async -> Void, picture: @Sendable (Frame) async -> Int?) async throws {
        var last = clock.now, begun: ContinuousClock.Instant?, wait = pace.restart      // 上一帧；上一次打开取景；再过多久没有画面就重新打开
        var troubled: ContinuousClock.Instant?                                          // 连线从什么时候起一直出错
        var width = 0, tries = 0, again = last                  // 画面多宽；还要试几次换成最大的，下一次在什么时候
        var unknown = 0, since = last                           // 交出去了，还不知道解不解得开的有几帧；上一次记取得快不快
        func sum() {
            let now = clock.now, tally = lock.withLock { defer { self.tally = Tally() }; return self.tally }
            if tally.shown > 0 { note(tally.text(now - since)) }
            since = now
        }
        defer { sum() }
        let (waiting, desk) = AsyncStream.makeStream(of: Frame.self, bufferingPolicy: .bufferingNewest(1))
        async let _ = { for await frame in waiting where !Task.isCancelled { await develop(frame, picture) } }()
        while !Task.isCancelled {
            var missing: String?, broken = false, fresh = false // 这一次为什么没有画面，是不是解不开；有没有新显示出来的
            do {
                if begun == nil {
                    try await begin(again: false)
                    begun = clock.now
                    try await checkArea(news)
                    try await lookAtRecording(news)             // 先知道在不在录，再做用户点的
                }
                while !Task.isCancelled, let wish = next() { try await grant(wish, news) }       // 一件一件拿：中间出了错，后面的还在
                if let owed { try await focus(for: owed.wish, since: owed.since, news) }
                try await lookAtRecording(news)
                if clock.now - since >= .seconds(pace.tally) { sum() }
                let asked = clock.now, got = try await camera.picture(), took = clock.now - asked
                troubled = nil                                  // 相机有回答，连线是好的
                switch got {
                case .frame(let frame):
                    turn = frame.turn ?? turn
                    lock.withLock { tally.fetch(took) }
                    unknown += 1
                    if width == 0 { await develop(frame, picture) }         // 头一帧等它显示出来：看到了画面才能换尺寸，换好再取，第二帧起就是大的
                    else if case .dropped = desk.yield(frame) {
                        unknown -= 1
                        lock.withLock { tally.late += 1 }
                    }
                case .busy:
                    lock.withLock { tally.empty += 1 }
                    missing = "相机说还没有画面"
                case .refused(let error): missing = "\(error)"
                case .strange(let data): missing = "相机给了 \(data.count) 字节，里面没有画面，开头是 \(data.head(32))"
                }
                for one in lock.withLock({ defer { developed = [] }; return developed }) {      // 这当中解完了的
                    unknown -= 1
                    guard let now = one.width else {
                        (broken, missing) = (true, "收到 \(one.frame.jpeg.count) 字节的画面，解不开，开头是 \(one.frame.jpeg.head(16))")
                        continue
                    }
                    watch(one.at - last)
                    (last, wait, fresh) = (one.at, pace.restart, true)
                    if now != width { (width, tries) = (now, 3) }           // 头一帧，或者相机换了模式、重新开始了取景
                }
                if fresh, tries > 0, last >= again {
                    tries = try await enlarge() ? 0 : tries - 1
                    again = clock.now + .seconds(pace.retry)
                }
            } catch {
                let since = troubled ?? clock.now
                troubled = since
                note("连线出错（\(error)）")
                // 偶尔出错不算断。没有回音、会话没了，再试也没有用。
                if error is Wire.Problem || error is LumixError || clock.now - since >= .seconds(pace.broken) { throw error }
                try? await Task.sleep(for: .seconds(pace.glitch))
                continue
            }

            guard let why = missing else { continue }
            // 有一帧还在解，就先看它解不解得开：那是手机忙不过来，不是相机没有画面
            if broken || unknown == 0, clock.now - max(last, begun ?? last, excused ?? last) >= .seconds(wait) {
                note("\(Int(wait)) 秒没有画面，把取景关了再打开。最近一次：\(why)")
                wait = min(wait * 2, pace.longest)
                do { try await begin(again: true) } catch { note("取景没有重新打开（\(error)）") }        // 连线真的不通的话，下一次取画面就知道
                begun = clock.now
            }
            try? await Task.sleep(for: .seconds(pace.noPicture))
        }
    }

    /// 走之前收好：按了停止录像、还没有轮到的，先停下来，不然相机会一直录下去；再把对焦区域和屏幕都还给相机。正在录像时对焦区域先不还，不然焦点会在录着的时候跑掉。连线已经断了也没关系。
    ///
    /// 还没有轮到打开就要走，也是这样停。这时任务多半已经取消了，在里面等不了，所以另开一个。
    func finish(news: @escaping @Sendable (News) async -> Void = { _ in }) async {
        await Task { [self] in
            let stop = !take { $0 == .record(false) }.isEmpty
            guard opened || stop else { return }
            if stop {
                try? await camera.open()
                try? await grant(.record(false), news)
            }
            if areaBefore != nil, await lookAgain(news), recording == false {   // 看不出来就先不还，免得正录着，焦点跑掉。还记着，下次接上可以再还
                try? await giveBackArea(news)
            }
            try? await camera.stopLive()
            try? await camera.close()
        }.value
    }

    /// 打开取景。相机不肯哪一步就记下来，接着做下一步：有的情况下不打开松下会话也能取景。
    ///
    /// 重来时先关再开：相机那一头可能卡着没送完的一帧，会一直说“还没有”。光说“开始”清不掉它，关一次才清（固件 0x07F6A290）。
    private func begin(again: Bool) async throws {
        opened = true
        for step in (again ? [camera.stopLive] : []) + [camera.open, camera.startLive] {
            if Task.isCancelled { return }
            do { try await step() } catch let error as LumixError where error != .closed { note("\(error)，接着试") }
        }
    }

    /// 换成相机给的最大尺寸，换完读回来看。返回是不是已经最大。没有换成时画面照取，过一会儿再试。
    private func enlarge() async throws -> Bool {
        do {
            let all = try await camera.sizes()
            guard let best = all.max(by: { $0.pixels < $1.pixels }) else { return true }
            if try await camera.size() == best { return true }
            try await camera.choose(best)
            guard try await camera.size() == best else { note("取景尺寸没有换成，相机答应了却没有换"); return false }
            note("取景尺寸：可以选 \(all.map { "\($0.width)×\($0.height)" }.joined(separator: "、"))，换成 \(best.width)×\(best.height)，每秒 \(best.rate) 帧")
            return true
        } catch let error as LumixError where error != .closed {
            note("取景尺寸没有换成（\(error)）")
            return false
        }
    }

    /// 隔一阵看一次是不是在录像。刚在这里按过，就看得勤一些。相机接连五次不肯说，平时就不问了。
    private func lookAtRecording(_ news: @Sendable (News) async -> Void) async throws {
        if recording == nil, let expected { await learn(expected, news) }       // 上一次连接里刚按过，那时没来得及说
        let fresh = fresh != nil
        guard refusals < 5, looked.map({ clock.now - $0 >= .seconds(fresh ? pace.changing : pace.state) }) ?? true else { return }
        looked = clock.now
        do {
            _ = try await look(news)
            refusals = 0
        } catch let error as LumixError where error != .closed {
            if fresh { return }                                 // 正忙着开始录、停下来，不算不肯说
            refusals += 1
            if refusals == 5 { note("读不到录像状态（\(error)），平时不问了") }
        }
    }

    /// 要紧的时候马上再问一次：上一次问可能是一秒以前，后来机身上的录像键说不定按过。看不出来就等一等再问，一共 times 次；
    /// 不知道“开始”按下去没有，就等到有结果。问不到，就照上次知道的。返回 false：相机答了，可是看不出来。
    @discardableResult
    private func lookAgain(_ news: @Sendable (News) async -> Void, times: Int = 5) async -> Bool {
        if let expected {
            await learn(expected, news)
            return true
        }
        while true {
            var clear = true
            do { try await patiently(times: times) { if try await !look(news) { throw LumixError.unclear } } } catch {
                note("\(error)")
                guard error as? LumixError == .unclear else { return true }
                clear = false
            }
            guard doubtful else { return clear }
            await rest()
        }
    }

    /// 问一次在不在录。返回看不看得出来。刚在这里按过的话，它要过一会儿才改口：还没有改就先不听，一改过来，以后都照它说的。
    private func look(_ news: @Sendable (News) async -> Void) async throws -> Bool {
        let now = try await camera.recording()
        if let fresh, now != fresh.on { return now != nil }
        if fresh == nil, let pressed, pressed.on, now != true { await missed(pressed, now, news) }
        guard let now else { return false }
        if pressed?.on == false, now { recording = nil }        // 答应了停，却还在录：不是刚开始的
        pressed = nil
        await learn(now, news)
        return true
    }

    /// 按了“开始”，过了那一阵也没有看到录起来：相机的菜单一直开着，看不出来；或者它答应了却没有录，例如卡满了。
    /// 不能接着说在录，还要说一声：没有录上的话，用户会以为录着。
    private func missed(_ press: Press, _ now: Bool?, _ news: @Sendable (News) async -> Void) async {
        pressed = nil
        if press.sure || now == nil { (recording, shot) = (now, nil) }
        note("按了开始录像，没有看到它录起来，相机\(now == nil ? "答的看不出来" : "说没有在录")")
        guard press.sure else { return }                        // 没有等到回音的，那时就说过没有成功了
        await news(.recording(false))
        await news(.failed(.record(true), "没有看到相机录起来，看一眼它的屏幕"))
    }

    /// 刚在这里按过录像，相机还没有改口的那一阵才有。
    private var fresh: Press? { pressed.flatMap { clock.now < $0.until ? $0 : nil } }
    /// 那一阵照按的算：在录，还是没有在录。
    private var expected: Bool? { fresh.flatMap { $0.sure ? $0.on : nil } }
    /// 在这里按的“开始”相机答应了，还没有看到它录起来。这时要停，就不用再问。
    private var unseen: Bool { pressed.map { $0.on && $0.sure } ?? false }
    /// 按是按了，不知道按下去没有。
    private var doubtful: Bool { fresh?.sure == false }

    /// 等一小会儿。要走了也照样等满。
    private func rest() async { await Task { try? await Task.sleep(for: .seconds(pace.changing)) }.value }

    /// 知道了在不在录。和告诉过用户的不一样，就告诉他。
    private func learn(_ now: Bool, _ news: @Sendable (News) async -> Void) async {
        guard now != recording else { return }
        if recording == true { shot = nil }                     // 停止录像也会多出一个文件，从这时起分不清是不是照片
        let joined = recording == nil && now
        recording = now
        await news(joined ? .rolling : .recording(now))
    }

    /// 做用户点的事。相机不肯，就告诉用户；连线出了错，也告诉用户，再往外报。
    private func grant(_ wish: Wish, _ news: @Sendable (News) async -> Void) async throws {
        if let text = wish.text { note(text) }
        do {
            switch wish {
            case .record(let on):
                if on {
                    if await !lookAgain(news), recording == false { recording = nil }       // 现在看不出来：机身上的录像键说不定刚按过
                } else if !unseen { await lookAgain(news, times: 1) }       // 要停就马上停，不等看清楚：没有在录时相机不理
                if recording != on { try await on ? startRecording() : stopRecording() }        // 已经是那样了，就不用再按
                if !on { shot = nil }
                recording = on
                await news(.recording(on))
            case .shoot: try await shoot(news)
            case .focus: owed = (wish, clock.now)
            case .focusAt(let place): try await focus(at: place, news)
            case .giveBackArea:
                owed = nil
                try await giveBackArea(news)
            case .notice(let event): try await hear(event, news)
            }
        } catch {
            if error is CancellationError { return }            // 要走了，还没有动相机
            note("\(error)")
            switch wish {
            case .record(false): await news(.failed(wish, "停止录像没有成功，相机可能还在录"))
            case .record(true): await news(.failed(wish, recording == nil ? "开始录像没有成功，也可能已经在录了，看一眼相机的屏幕" : "开始录像没有成功"))
            case .shoot: await news(.failed(wish, "相机现在不能拍照"))
            case .focusAt: await news(.failed(wish, "相机现在不能对焦在这里"))
            case .giveBackArea: await news(.failed(wish, "对焦区域没有换回去"))
            case .focus, .notice: break
            }
            if !(error is LumixError) || error as? LumixError == .closed { throw error }
        }
    }

    /// 开始录像，就是替人按一下录像键（固件 0x0655D212）。相机还没有录起来时再按一下，说不定又停了，所以只发一次；没有等到回音，也可能已经按下了，看清楚了才能再按。
    private func startRecording() async throws {
        do { try await camera.record(true) } catch {
            if !(error is LumixError) { press(true, sure: false) }
            throw error
        }
        press(true)
    }

    private func press(_ on: Bool, sure: Bool = true) { pressed = Press(on: on, sure: sure, until: clock.now + .seconds(pace.settle)) }

    /// 停止录像。没有在录时相机不理，不会变成开始（固件 0x0655D24A）。刚按下、还没有录起来时它也不理，所以隔一下再试；要走了也照样等，不然它会一直录下去。
    private func stopRecording() async throws {
        while true {
            do { try await camera.record(false); break } catch let error as LumixError where error != .closed {
                guard expected == true else { throw error }
                await rest()
            }
        }
        press(false)
    }

    /// 拍一张。先看一眼拨盘：在录像的档位上，按快门是开始录像。相机不肯说，就当作能拍。
    private func shoot(_ news: @Sendable (News) async -> Void) async throws {
        if recording == true { return await news(.failed(.shoot, "正在录像，没有拍照")) }       // 按的时候，界面还不知道在录
        owed = nil                                              // 按快门，相机自己会先对焦
        var movie = false
        do { movie = try await camera.isMovie() } catch let error as LumixError where error != .closed { note("\(error)") }
        if movie { return await news(.failed(.shoot, "拨盘在录像的档位，按快门会变成录像。拍照请转到 P、A、S 或 M")) }
        guard try await patiently({ try await camera.shoot() }) else { return await news(.failed(.shoot, "相机里没有存储卡")) }
        (shot, excused) = (Shot(pressed: clock.now), clock.now + .seconds(pace.longest))
    }

    /// 又来了一帧，离上一帧这么久。按了快门，画面走了很久也没有听到照片存好，就不等了：以后再来的，是用机身拍的。
    private func watch(_ gap: Duration) {
        shot?.watched += min(gap, .seconds(pace.saving / 20))
        guard let shot, shot.watched >= .seconds(pace.saving) else { return }
        self.shot = nil
        note("按下快门以后，一直没有听到照片存好，不等了")
    }

    /// 相机发来了通知。卡里多了文件，而刚在这里按过快门，就是照片存好了；RAW 和 JPEG 一起存、连拍，会来好几次，只算头一次。
    private func hear(_ event: PTPEvent, _ news: @Sendable (News) async -> Void) async throws {
        if let shot { note(String(format: "按下快门以后 %.1f 秒，相机发来通知 %04X", (clock.now - shot.pressed) / .seconds(1), event.code)) }
        if event.code == Lumix.needsReply { return try await camera.acknowledge(event) }
        guard event.code == Lumix.saved, shot != nil else { return }
        if recording == true { await lookAgain(news) }          // 还在录，存好的就是照片；已经录完了，就是那一段录像
        guard shot != nil else { return }
        (shot, excused) = (nil, clock.now)
        await news(.shot)
    }

    /// 点哪里，对哪里，和点相机自己的屏幕一样：先放框，再对焦一次。框没有放成，就马上把对焦区域还了。
    private func focus(at place: CGPoint, _ news: @Sendable (News) async -> Void) async throws {
        if try await setting(Lumix.Item.focusMode) == Lumix.manual { return await news(.failed(.focusAt(place), "相机在手动对焦，点画面不起作用")) }
        do {
            try await borrowArea(news)
            try await patiently { try await camera.aim(at: place) }
        } catch let error as LumixError where error != .closed {
            owed = nil
            try await giveBackArea(news)
            throw error
        }
        owed = (.focusAt(place), clock.now)
    }

    /// 把欠的那次对焦做了。上一次还没有对完的时候，相机不理新的（固件 0x06644E80 看 0x08AA6DBC），所以它不肯就先去取画面，下一帧再试，过了 pace.focusing 才算没有成功。
    private func focus(for wish: Wish, since: ContinuousClock.Instant, _ news: @Sendable (News) async -> Void) async throws {
        do {
            try await camera.focus()
            owed = nil
            if clock.now - since >= .seconds(pace.changing) { note(String(format: "等了 %.1f 秒，相机才答应对焦", (clock.now - since) / .seconds(1))) }
        } catch let error as LumixError where error != .closed {
            guard clock.now - since >= .seconds(pace.focusing) else { return }
            owed = nil
            note("\(error)")
            await news(.failed(wish, "相机现在不能对焦"))
        }
    }

    /// 把对焦区域换成“225 点”，记下原来的，告诉界面：万一下一刻断了线，重新连上以后还能还。
    ///
    /// 临时只看一处，相机自己只在“225 点”下才这样做，在它的屏幕上也能取消。别的区域没有试过，所以先换过去。
    private func borrowArea(_ news: @Sendable (News) async -> Void) async throws {
        let area = try await camera.value(Lumix.Item.focusArea), earlier = areaBefore
        var lost: (any Error)?
        if area != Lumix.allPoints {
            try keep(area)
            do { try await patiently { try await camera.change(Lumix.Item.focusArea, to: Lumix.allPoints) } } catch let error as LumixError where error != .closed {
                areaBefore = earlier
                throw error
            } catch { lost = error }                            // 没有等到回音，说不定已经换了，所以还记着
            note("对焦区域原来是 \(area)，换成了 225 点")
        } else if earlier == nil { try keep(area) }             // 用户自己选的就是它
        await news(.area(before: areaBefore))
        if let lost { throw lost }
    }

    /// 换之前先记下。界面走的时候先取消这里，再来看记下了什么：所以已经取消了就不能再换，换了也没有人知道原来是什么。
    private func keep(_ area: UInt16) throws {
        try lock.withLock {
            try Task.checkCancellation()
            _areaBefore = area
        }
    }

    /// 把对焦区域还给相机。写一次，临时的那一处也就没有了（固件 0x06696B96），所以原来就是“225 点”也要写。用户在相机上又改过的话，就照用户的。
    private func giveBackArea(_ news: @Sendable (News) async -> Void) async throws {
        if let areaBefore {
            if [Lumix.allPoints, areaBefore].contains(try await camera.value(Lumix.Item.focusArea)) {       // 刚换过时，报的还是原来那个
                try await patiently { try await camera.change(Lumix.Item.focusArea, to: areaBefore) }
                try? await Task.sleep(for: .seconds(pace.changing))     // 等它报新的，不然马上又点，会把“225 点”当成用户自己选的
            }
            self.areaBefore = nil
        }
        await news(.area(before: nil))
    }

    /// 相机退出菜单、换画面的那一小会儿什么都不肯，所以隔一下再试，几次都不肯才算数。
    private func patiently<T>(times: Int = 5, _ act: () async throws -> T) async throws -> T {
        for _ in 1..<times {
            do { return try await act() } catch let error as LumixError where error != .closed { try? await Task.sleep(for: .seconds(pace.changing)) }
        }
        return try await act()
    }

    /// 相机的一项设置。相机不肯说时没有。
    private func setting(_ item: UInt32) async throws -> UInt16? {
        do { return try await camera.value(item) } catch let error as LumixError where error != .closed {
            note("\(error)")
            return nil
        }
    }

    /// 重新连上以后，看看上次借的对焦区域还在不在。上次收尾时已经还了，或者用户在相机上改过，就不用再还。
    private func checkArea(_ news: @Sendable (News) async -> Void) async throws {
        guard areaBefore != nil, let area = try await setting(Lumix.Item.focusArea), area != Lumix.allPoints else { return }
        areaBefore = nil
        await news(.area(before: nil))
    }
}
