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
    }
    enum News: Equatable, Sendable {
        case recording(Bool)
        case shot                       // 在这里按了快门，照片存进卡里了
        case area(before: UInt16?)      // 点过画面，相机现在只看那一处，它的对焦区域原来是这个；已经还了就没有
        case failed(String)             // 用户点的一件事没做成，不影响取景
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
            settle = 2 * second                 // 刚按下录像，相机要过一会儿才算数，这段时间里不看
            changing = 0.12 * second            // 相机正在换画面，什么都不肯，隔多久再试。改了设置以后，它报出来也要过 0.1 秒
            focusing = 2 * second               // 上一次对焦还没有完，相机不理新的，最多等这么久
            saving = 20 * second                // 按下快门以后，画面走了这么久还没有听到照片存好，就是没有拍成。自拍要数 10 秒
            tally = 30 * second                 // 隔多久记一次取得快不快
        }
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
    private var wishes: [Wish] = []
    // 下面这些只有 run() 和它之后的 finish() 用。
    private var recording: Bool?        // 告诉过用户的状态
    private var trusts: ContinuousClock.Instant?
    private var looked: ContinuousClock.Instant?, refusals = 0         // 上一次问录像状态；接连几次不肯说
    private var areaBefore: UInt16?     // 点过画面，相机的对焦区域原来是这个，还没有还
    private var shot: Shot?
    private var excused: ContinuousClock.Instant?       // 曝光的时候没有画面是应该的，这时以前都不算
    private var owed: ContinuousClock.Instant?          // 还欠一次对焦：什么时候要的

    init(port: any PTPPort, pace: Pace = Pace(), areaBefore: UInt16? = nil, note: @escaping @Sendable (String) -> Void = { _ in }) {
        camera = Lumix(port: port)
        self.pace = pace
        self.areaBefore = areaBefore
        self.note = note
    }

    /// 用户点了一下。下一帧之前就会做。连着在画面上点了几处，只算最后一处。
    func ask(_ wish: Wish) {
        func isPlace(_ wish: Wish) -> Bool { if case .focusAt = wish { true } else { false } }
        lock.withLock {
            if isPlace(wish) { wishes.removeAll(where: isPlace) }
            wishes.append(wish)
        }
    }

    /// 取得快不快，相机怎么拿着。画面一顿一顿的时候，从记录里看得出是相机没有新画面、路上慢，还是手机解得慢；画面没有跟着转的时候，看得出相机是怎么说的。
    private struct Tally {
        var since: ContinuousClock.Instant, frames = 0, empty = 0, fetching = Duration.zero, showing = Duration.zero
        var ways: Set<UInt16> = [], least = Int16.max, most = Int16.min

        mutating func add(_ frame: Frame, fetching: Duration, showing: Duration) {
            frames += 1
            self.fetching += fetching
            self.showing += showing
            if let way = frame.way { ways.insert(way) }
            if let roll = frame.roll { (least, most) = (min(least, roll), max(most, roll)) }
        }

        func text(_ took: Duration) -> String {
            func each(_ all: Duration) -> Int { Int(all / .milliseconds(max(1, frames))) }
            return String(format: "这一阵每秒 %.1f 帧：取一帧 %d 毫秒，解开和显示 %d 毫秒，相机说还没有 %d 次。", Double(frames) / (took / .seconds(1)), each(fetching), each(showing), empty)
                + (ways.isEmpty || least > most ? "相机没有说怎么拿着" : "相机的朝向 \(ways.sorted().map(String.init).joined(separator: "、"))，左右倾斜 \(least / 10) 到 \(most / 10) 度")
        }
    }

    /// 一直取画面，直到任务被取消（正常返回）或者连线断了（抛出错误）。picture 要说这一帧解开以后有多宽，解不开就没有：收到了但解不开，和没有画面一样对待。
    func run(news: @Sendable (News) async -> Void, picture: @Sendable (Frame) async -> Int?) async throws {
        var last = clock.now, begun: ContinuousClock.Instant?, wait = pace.restart      // 上一帧；上一次打开取景；再过多久没有画面就重新打开
        var troubled: ContinuousClock.Instant?                                          // 连线从什么时候起一直出错
        var width = 0, tries = 0, again = last                  // 画面多宽；还要试几次换成最大的，下一次在什么时候
        var tally = Tally(since: last)
        func sum() {
            if tally.frames > 0 { note(tally.text(clock.now - tally.since)) }
            tally = Tally(since: clock.now)
        }
        defer { sum() }
        while !Task.isCancelled {
            let missing: String                                 // 这一次为什么没有画面
            do {
                if begun == nil {
                    try await begin(again: false)
                    begun = clock.now
                    try await checkArea(news)
                }
                while let wish = lock.withLock({ wishes.isEmpty ? nil : wishes.removeFirst() }) { try await grant(wish, news) }       // 一件一件拿：中间出了错，后面的还在
                if let owed { try await focus(since: owed, news) }
                try await lookAtRecording(news)
                if clock.now - tally.since >= .seconds(pace.tally) { sum() }
                let asked = clock.now, got = try await camera.picture(), arrived = clock.now
                troubled = nil
                switch got {
                case .frame(let frame):
                    if let now = await picture(frame) {
                        let shown = clock.now
                        tally.add(frame, fetching: arrived - asked, showing: shown - arrived)
                        watch(shown - last)
                        last = shown
                        wait = pace.restart
                        if now != width { (width, tries) = (now, 3) }       // 头一帧，或者相机换了模式、重新开始了取景
                        if tries > 0, last >= again {
                            tries = try await enlarge() ? 0 : tries - 1
                            again = clock.now + .seconds(pace.retry)
                        }
                        continue
                    }
                    missing = "收到 \(frame.jpeg.count) 字节的画面，解不开，开头是 \(frame.jpeg.head(16))"
                case .busy:
                    tally.empty += 1
                    missing = "相机说还没有画面"
                case .strange(let data): missing = "相机给了 \(data.count) 字节，里面没有画面，开头是 \(data.head(32))"
                }
            } catch let error as LumixError where error != .closed {
                troubled = nil                                  // 相机有回答，连线是好的
                missing = "\(error)"
            } catch {
                let since = troubled ?? clock.now
                troubled = since
                note("连线出错（\(error)）")
                // 偶尔出错不算断。没有回音、会话没了，再试也没有用。
                if error is Wire.Problem || error is LumixError || clock.now - since >= .seconds(pace.broken) { throw error }
                try? await Task.sleep(for: .seconds(pace.glitch))
                continue
            }

            if clock.now - max(last, begun ?? last, excused ?? last) >= .seconds(wait) {
                note("\(Int(wait)) 秒没有画面，把取景关了再打开。最近一次：\(missing)")
                wait = min(wait * 2, pace.longest)
                do { try await begin(again: true) } catch { note("取景没有重新打开（\(error)）") }        // 连线真的不通的话，下一次取画面就知道
                begun = clock.now
            }
            try? await Task.sleep(for: .seconds(pace.noPicture))
        }
    }

    /// 走之前收好：对焦区域和屏幕都还给相机。正在录像时对焦区域先不还，不然焦点会在录着的时候跑掉。连线已经断了也没关系。
    ///
    /// 这时任务多半已经取消了，在里面等不了，所以另开一个。
    func finish(news: @escaping @Sendable (News) async -> Void = { _ in }) async {
        await Task { [self] in
            if recording != true, areaBefore != nil { try? await giveBackArea(news) }
            try? await camera.stopLive()
            try? await camera.close()
        }.value
    }

    /// 打开取景。相机不肯哪一步就记下来，接着做下一步：有的情况下不打开松下会话也能取景。
    ///
    /// 重来时先关再开：相机那一头可能卡着没送完的一帧，会一直说“还没有”。光说“开始”清不掉它，关一次才清（固件 0x07F6A290）。
    private func begin(again: Bool) async throws {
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

    /// 隔一阵看一次是不是在录像。相机接连五次不肯说，以后就不问了。
    private func lookAtRecording(_ news: @Sendable (News) async -> Void) async throws {
        guard refusals < 5, looked.map({ clock.now - $0 >= .seconds(pace.state) }) ?? true, trusts.map({ clock.now >= $0 }) ?? true else { return }
        looked = clock.now
        do {
            if let now = try await camera.recording(), now != recording {
                (recording, shot) = (now, nil)
                await news(.recording(now))
            }
            refusals = 0
        } catch let error as LumixError where error != .closed {
            refusals += 1
            if refusals == 5 { note("读不到录像状态（\(error)），以后不问了") }
        }
    }

    /// 做用户点的事。相机不肯，就告诉用户；连线出了错，也告诉用户，再往外报。
    private func grant(_ wish: Wish, _ news: @Sendable (News) async -> Void) async throws {
        if let text = wish.text { note(text) }
        do {
            switch wish {
            case .record(let on):
                try await camera.record(on)
                (recording, shot, trusts) = (on, nil, clock.now + .seconds(pace.settle))
                await news(.recording(on))
            case .shoot: try await shoot(news)
            case .focus: owed = clock.now
            case .focusAt(let place): try await focus(at: place, news)
            case .giveBackArea: try await giveBackArea(news)
            case .notice(let event): try await hear(event, news)
            }
        } catch {
            note("\(error)")
            switch wish {
            case .record(let on): await news(.failed(on ? "开始录像没有成功" : "停止录像没有成功"))
            case .shoot: await news(.failed("相机现在不能拍照"))
            case .focusAt: await news(.failed("相机现在不能对焦在这里"))
            case .giveBackArea: await news(.failed("对焦区域没有换回去"))
            case .focus, .notice: break
            }
            if !(error is LumixError) || error as? LumixError == .closed { throw error }
        }
    }

    /// 拍一张。先看一眼拨盘：在录像的档位上，按快门是开始录像。相机不肯说，就当作能拍。
    private func shoot(_ news: @Sendable (News) async -> Void) async throws {
        owed = nil                                              // 按快门，相机自己会先对焦
        var movie = false
        do { movie = try await camera.isMovie() } catch let error as LumixError where error != .closed { note("\(error)") }
        if movie { return await news(.failed("拨盘在录像的档位，按快门会变成录像。拍照请转到 P、A、S 或 M")) }
        guard try await patiently({ try await camera.shoot() }) else { return await news(.failed("相机里没有存储卡")) }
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
        (shot, excused) = (nil, clock.now)
        await news(.shot)
    }

    /// 点哪里，对哪里，和点相机自己的屏幕一样：先放框，再对焦一次。框没有放成，就马上把对焦区域还了。
    private func focus(at place: CGPoint, _ news: @Sendable (News) async -> Void) async throws {
        if try await setting(Lumix.Item.focusMode) == Lumix.manual { return await news(.failed("相机在手动对焦，点画面不起作用")) }
        do {
            try await borrowArea(news)
            try await patiently { try await camera.aim(at: place) }
        } catch let error as LumixError where error != .closed {
            try await giveBackArea(news)
            throw error
        }
        owed = clock.now
    }

    /// 把欠的那次对焦做了。上一次还没有对完的时候，相机不理新的（固件 0x06644E80 看 0x08AA6DBC），所以它不肯就先去取画面，下一帧再试，过了 pace.focusing 才算没有成功。
    private func focus(since: ContinuousClock.Instant, _ news: @Sendable (News) async -> Void) async throws {
        do {
            try await camera.focus()
            owed = nil
            if clock.now - since >= .seconds(pace.changing) { note(String(format: "等了 %.1f 秒，相机才答应对焦", (clock.now - since) / .seconds(1))) }
        } catch let error as LumixError where error != .closed {
            guard clock.now - since >= .seconds(pace.focusing) else { return }
            owed = nil
            note("\(error)")
            await news(.failed("相机现在不能对焦"))
        }
    }

    /// 把对焦区域换成“225 点”，记下原来的，马上告诉界面：万一下一刻断了线，重新连上以后还能还。
    ///
    /// 临时只看一处，相机自己只在“225 点”下才这样做，在它的屏幕上也能取消。别的区域没有试过，所以先换过去。
    private func borrowArea(_ news: @Sendable (News) async -> Void) async throws {
        let area = try await camera.value(Lumix.Item.focusArea)
        var lost: (any Error)?
        if area != Lumix.allPoints {
            do { try await patiently { try await camera.change(Lumix.Item.focusArea, to: Lumix.allPoints) } } catch let error as LumixError where error != .closed { throw error } catch { lost = error }
            note("对焦区域原来是 \(area)，换成了 225 点")
            areaBefore = area                                   // 没有等到回音，说不定已经换了，所以也记下
        } else if areaBefore == nil { areaBefore = area }       // 用户自己选的就是它
        await news(.area(before: areaBefore))
        if let lost { throw lost }
    }

    /// 把对焦区域还给相机。写一次，临时的那一处也就没有了（固件 0x06696B96），所以原来就是“225 点”也要写。用户在相机上又改过的话，就照用户的。
    private func giveBackArea(_ news: @Sendable (News) async -> Void) async throws {
        owed = nil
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
    private func patiently<T>(_ act: () async throws -> T) async throws -> T {
        for _ in 0..<4 {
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
