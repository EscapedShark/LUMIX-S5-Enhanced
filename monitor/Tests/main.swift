import Foundation
import ImageCaptureCore
import ImageIO

// 监视器的协议部分，对着假相机跑。每一项打印一行，有不对的就以失败退出。由 tests/test_monitor.py 编译和运行。
// 有许多项是在等时间过去，分成几份同时跑快得多：参数 2/4 是说一共四份，只跑第二份。

let share = CommandLine.arguments.dropFirst().first?.split(separator: "/").compactMap { Int($0) } ?? [1, 1]
var failures = 0, turn = 0
var missed: [String] = []               // 这一项里，等了很久也没有等到的事
@MainActor func check(_ name: String, _ body: () async throws -> [(String, Bool)]) async {
    turn += 1
    guard turn % share[1] == share[0] % share[1] else { return }
    let began = Date()
    missed = []
    var wrong: [String]
    do { wrong = try await body().filter { !$0.1 }.map(\.0) } catch { wrong = ["出错 \(error)"] }
    wrong += missed
    print(wrong.isEmpty ? "通过 \(name)" : "失败 \(name)：\(wrong.joined(separator: "、"))", String(format: "%.2f 秒", Date().timeIntervalSince(began)))
    failures += wrong.isEmpty ? 0 : 1
}

/// 一张能解开的 JPEG，16×9。
let tiny: Data = {
    let page = CGContext(data: nil, width: 16, height: 9, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
    let out = NSMutableData(), file = CGImageDestinationCreateWithData(out, "public.jpeg" as CFString, 1, nil)!
    CGImageDestinationAddImage(file, page.makeImage()!, nil)
    CGImageDestinationFinalize(file)
    return out as Data
}()

/// 给的画面真的解得开的假相机。
func pictured() -> FakeCamera {
    let camera = FakeCamera()
    camera.picture = { _, _, _ in tiny }
    camera.delay = .milliseconds(2)
    return camera
}

/// 快得多的节奏，次序和真的一样：一秒算 0.02 秒。
let quick = 0.02, fast = LiveSession.Pace(second: quick)

final class Seen: @unchecked Sendable {
    private let lock = NSLock()
    private var _news: [LiveSession.News] = [], _pictures: [Data] = [], _notes: [String] = [], _over = false
    var news: [LiveSession.News] { lock.withLock { _news } }
    var pictures: [Data] { lock.withLock { _pictures } }
    var notes: [String] { lock.withLock { _notes } }
    var over: Bool { get { lock.withLock { _over } } set { lock.withLock { _over = newValue } } }        // 自己停下来了
    private let began = Date()
    /// 看了多久。
    var last: Double { Date().timeIntervalSince(began) }
    /// 有一件事没做成。
    var failed: Bool { news.contains { if case .failed = $0 { true } else { false } } }
    func add(_ x: LiveSession.News) { lock.withLock { _news.append(x) } }
    func add(_ x: Data) { lock.withLock { _pictures.append(x) } }
    func add(_ x: String) { lock.withLock { _notes.append(x) } }
}

/// 假相机的一帧上写着多宽，例如“3 1024×576”。
@Sendable func width(_ picture: Data) -> Int? { String(decoding: picture, as: UTF8.self).split(separator: " ").last?.split(separator: "×").first.flatMap { Int($0) } }

/// 跑到 done 成立，然后取消。返回看到的东西和抛出的错误。
@MainActor func run(_ camera: FakeCamera, pace: LiveSession.Pace = fast, areaBefore: UInt16? = nil, readable: @escaping @Sendable (Data) -> Int? = width, line: Int = #line, _ script: (LiveSession, Seen) async -> Void = { _, _ in }, until done: @escaping (Seen) -> Bool) async -> (Seen, (any Error)?) {
    let seen = Seen(), session = LiveSession(port: camera, pace: pace, areaBefore: areaBefore, note: { seen.add($0) })
    let work = Task { () -> (any Error)? in
        defer { seen.over = true }
        do { try await session.run(news: { seen.add($0) }, picture: { seen.add($0.jpeg); return readable($0.jpeg) }); await session.finish(); return nil } catch { return error }
    }
    await script(session, seen)
    await wait(line: line) { done(seen) || seen.over }
    work.cancel()
    return (seen, await work.value)
}
/// 等到为止。5 秒还没有等到，这一项就不通过。
@MainActor func wait(_ longest: Double = 5, line: Int = #line, _ what: () -> Bool) async {
    let limit = Date() + longest
    while !what() {
        guard Date() < limit else { return missed.append("第 \(line) 行没有等到") }
        try? await Task.sleep(for: .milliseconds(1))
    }
}
func hex(_ text: String) -> Data { Data(text.split(separator: " ").map { UInt8($0, radix: 16)! }) }
let saved = PTPEvent(FakeCamera.notice(Lumix.saved))!

/// 相机那一头是真的原厂程序，在 tests/test_tether.py 里跑：一条命令写一行，再读一行回答。回答的后面可以写着用户这时点了什么。
final class Firmware: PTPPort, @unchecked Sendable {
    var session: LiveSession?

    func send(_ command: PTPCommand, data: Data?) async throws -> PTPReply {
        print("ask", command.code, command.parameters.first ?? 0, data?.base64EncodedString() ?? "-")
        let words = (readLine() ?? "8217 - end").split(separator: " ").map(String.init)
        switch words.dropFirst(2).first {
        case "tap": session?.ask(.focusAt(CGPoint(x: Double(words[3])!, y: Double(words[4])!)))
        case "back": session?.ask(.giveBackArea)
        case "shoot": session?.ask(.shoot)
        case "end": withUnsafeCurrentTask { $0?.cancel() }
        default: break
        }
        return PTPReply(code: UInt16(words[0])!, data: Data(base64Encoded: words[1]) ?? Data())
    }
}

if CommandLine.arguments.last == "firmware" {
    setvbuf(stdout, nil, _IOLBF, 0)
    let port = Firmware(), session = LiveSession(port: port, note: { print("note", $0) })
    port.session = session
    try await Task { try await session.run(news: { print("news", $0) }, picture: { print("turn", $0.turn?.rawValue ?? -1); return 1024 }); await session.finish() }.value
    exit(0)
}

await check("命令的字节") {
    let size = LiveSize(height: 768, width: 1024, kilobytes: 290, rate: 30)
    return [("一个参数", PTPCommand(code: 0x9412, parameters: [0x0D00_0010]).block(number: 7) == hex("10 00 00 00 01 00 12 94 07 00 00 00 10 00 00 0d")),
            ("没有参数", PTPCommand(code: 0x9706).block(number: 258) == hex("0c 00 00 00 01 00 06 97 02 01 00 00")),
            ("尺寸", size.bytes == hex("00 03 00 04 22 01 1e 00") && LiveSize(size.bytes, at: 0) == size)]
}

await check("回答的两块不管哪块在前") {
    let command = PTPCommand(code: 0x9706), result = hex("0c 00 00 00 03 00 19 20 05 00 00 00"), body = hex("01 02 03"), headed = hex("0f 00 00 00 02 00 06 97 05 00 00 00 01 02 03")
    let busy = PTPReply(code: PTPReply.busy, data: body), problem = FakeCamera.Unplugged()
    func read(_ first: Data, _ second: Data, _ error: (any Error)? = nil) -> PTPReply? { try? PTPReply.read(command, first, second, error) }
    return [("数据在前", read(body, result) == busy), ("结果在前", read(result, body) == busy), ("数据带着头", read(headed, result) == busy), ("没有数据", read(Data(), result) == PTPReply(code: PTPReply.busy)),
            ("结果认不出来，当作成功", read(body, Data()) == PTPReply(code: PTPReply.ok, data: body)), ("从大块里切出来的", read((hex("ff ff") + body).dropFirst(2), (hex("ff") + result).dropFirst(1)) == busy),
            ("系统报错，但相机有回答", read(body, result, problem) == busy), ("系统报错，也没有回答", read(Data(), Data(), problem) == nil),
            ("只来了半个头", read(hex("08 00 00 00 02 00 06 97"), result)?.data.count == 8)]
}

await check("通知") {
    let event = PTPEvent(hex("10 00 00 00 04 00 01 c1 05 00 00 00 aa 00 00 00"))
    return [("编号和参数", event?.code == Lumix.needsReply && event?.parameters == [0xAA] && saved.code == 0xC108), ("不是通知", PTPEvent(hex("0c 00 00 00 03 00 01 20 05 00 00 00")) == nil), ("太短", PTPEvent(hex("04 00")) == nil)]
}

await check("从一帧里找出画面") {
    let jpeg = hex("ff d8 ff db 00 01 ff d9")
    func picture(_ data: Data) -> Data? { Lumix.frame(in: data)?.jpeg }
    var noise = SystemRandomNumberGenerator(), survived = true
    for _ in 0..<3000 {                         // 乱七八糟的数据不能崩，也不能死循环
        var data = Data((0..<Int.random(in: 0...400, using: &noise)).map { _ in UInt8.random(in: 0...255, using: &noise) })
        if Bool.random() { data = hex("01 00 00 17") + data }
        if let found = picture(data), found.u16(0) != 0xD8FF { survived = false }
    }
    return [("照说明里写的位置，里面有假的开头也不怕", picture(FakeCamera.frame(jpeg)) == jpeg), ("位置不对，自己找", picture(hex("01 00 00 17 08 00 00 00 01 00 00 00 0f 27 00 00") + jpeg) == jpeg),
            ("没有说明", picture(jpeg) == jpeg), ("没有画面", picture(hex("01 00 00 17 04 00 00 00 01 00 00 00")) == nil), ("空的", picture(Data()) == nil), ("乱数据", survived)]
}

await check("从一帧里看出相机怎么拿着") {
    let jpeg = hex("ff d8 ff db 00 01 ff d9")
    func turn(_ turn: UInt16, _ pitch: Int16 = 0) -> Turn? { Lumix.frame(in: FakeCamera.frame(jpeg, turn: turn, pitch: pitch))?.turn }
    return [("四个方向", [0, 1, 2, 3].map { turn($0) } == [.level, .right, .over, .left]), ("镜头抬着、低着都行", turn(1, 690) == .right && turn(3, -690) == .left), ("朝正上、正下时说不准", turn(1, 850) == nil && turn(1, -850) == nil),
            ("没见过的数", turn(4) == nil), ("没有写", Lumix.frame(in: jpeg) == Frame(jpeg: jpeg) && Frame(jpeg: jpeg).turn == nil)]
}

await check("从接上到有画面") {
    let camera = FakeCamera(), (seen, error) = await run(camera) { $0.pictures.count >= 20 }
    let codes = camera.log.map(\.code), widths = seen.pictures.map(width)
    return [("先打开会话", codes.first == 0x9102), ("有了画面才换尺寸", codes.firstIndex(of: 0x9706)! < codes.firstIndex(of: 0x9415)!), ("第二帧起就是最大的", widths[0] == 640 && widths.dropFirst().allSatisfy { $0 == 1024 }),
            ("一次就换成，以后不再问", camera.count(0x9415) == 1 && camera.count(0x9414, 0x0D80_0012) <= 2), ("记下来", seen.notes.contains { $0.contains("换成 1024×768") }),
            ("画面是新的", Set(seen.pictures).count == seen.pictures.count),
            ("一次只有一条命令", !camera.tooMany), ("正常结束", error == nil), ("走之前收好", !camera.live && !camera.open && Array(codes.suffix(2)) == [0x9412, 0x9103])]
}

await check("换尺寸不听话") {
    let slow = FakeCamera(), busy = FakeCamera(), never = FakeCamera(), none = FakeCamera()
    slow.ignoresSize = 2; busy.refusesSize = 2; never.refusesSize = 99; none.sizes = []
    let big: @Sendable (Seen) -> Bool = { $0.pictures.last.flatMap(width) == 1024 }
    let (_, a) = await run(slow, until: big), (_, b) = await run(busy, until: big), (_, d) = await run(none) { $0.pictures.count >= 3 }
    let (small, c) = await run(never, { _, seen in
        await wait { never.count(0x9415) == 3 }
        try? await Task.sleep(for: .milliseconds(40))           // 再过一阵，也没有第四次
    }) { $0.pictures.count >= 60 }
    return [("答应了没换，试到第三次", a == nil && slow.size.width == 1024), ("不答应，试到第三次", b == nil && busy.size.width == 1024), ("换不成就用小的，画面不停", c == nil && small.pictures.count >= 60 && never.size.width == 640),
            ("只试三次", never.count(0x9415) == 3), ("记下相机的回答", small.notes.contains { $0.contains("没有换成") && $0.contains("0x201d") }), ("没有列表", d == nil && none.count(0x9415) == 0)]
}

await check("相机自己换回小的") {
    let dial = FakeCamera(), again = FakeCamera()
    let big: @Sendable (Seen) -> Bool = { $0.pictures.last.flatMap(width) == 1024 }
    let (_, a) = await run(dial, { _, seen in await wait { big(seen) }; dial.size = dial.sizes[0]; await wait { dial.count(0x9415) == 2 } }, until: big)       // 例如拨了模式转盘
    let (_, b) = await run(again, { _, seen in await wait { big(seen) }; again.stalled = true; await wait { !again.stalled } }) { big($0) && again.count(0x9415) == 2 }
    return [("再换成大的", a == nil && dial.count(0x9415) == 2), ("重新打开取景以后也是", b == nil && again.size.width == 1024 && again.count(0x9412, 0x0D00_0010) == 2)]
}

await check("时常说忙") {
    let camera = FakeCamera()
    camera.busyEvery = 2
    camera.delay = .milliseconds(3)
    let pace = LiveSession.Pace(second: 0.08)
    let (seen, error) = await run(camera, pace: pace, readable: { usleep(2000); return width($0) }, { _, seen in await wait { seen.pictures.count >= 5 }; camera.turn = 3 }) { $0.notes.contains { $0.contains("这一阵") } }
    // 问两次有一次没有画面，所以没有画面的次数和画面一样多。取一帧至少 3 毫秒，解开至少 2 毫秒，加起来不会比隔多久来一帧还久
    let said = (seen.notes.first { $0.contains("这一阵") } ?? "").split(separator: "。").map(String.init), tally = (said.first ?? "").split { !$0.isNumber && $0 != "." }.compactMap { Double($0) }
    let right = tally.count == 4 && abs(tally[0] * pace.tally - tally[3]) <= max(3, tally[3] / 5) && tally[3] > 10 && tally[1] >= 3 && tally[2] >= 2 && tally[1] + tally[2] <= 1000 / tally[0]
    return [("照样有画面", seen.pictures.count >= 20 && error == nil), ("不当成出错", !seen.notes.contains { $0.contains("没有取到") }), ("没有重新开始", camera.count(0x9412, 0x0D00_0010) == 1), ("记下取得快不快", right), ("记下相机怎么拿着", said.last == "相机的朝向 0、3，左右倾斜 -90 到 0 度")]
}

await check("半路没有画面了") {
    let stuck = FakeCamera()                                    // 卡着一帧：要先关一次再开
    let (_, a) = await run(stuck, { _, seen in await wait { seen.pictures.count >= 3 }; stuck.stalled = true; await wait { !stuck.stalled } }) { $0.pictures.count >= 10 }
    let live = stuck.log.filter { $0.code == 0x9412 || $0.code == 0x9102 }.map { $0.parameters[0] }

    let menu = FakeCamera()                                     // 在菜单里待了很久，退出来就好
    let (_, b) = await run(menu, { _, seen in
        await wait { seen.pictures.count >= 3 }
        menu.inMenu = true
        await wait { menu.count(0x9412, 0x0D00_0010) >= 4 }
        menu.inMenu = false
        let n = seen.pictures.count
        await wait { seen.pictures.count > n + 3 }
    }) { $0.pictures.count > 10 }

    let never = FakeCamera(), began = Date()                    // 一直没有：接着等，越等越久才重开一次
    never.inMenu = true
    let (told, c) = await run(never) { $0.last > 1 }
    let waited = Date().timeIntervalSince(began), opened = never.count(0x9412, 0x0D00_0010)
    let broken = FakeCamera(), (rubbish, d) = await run(broken, readable: { _ in nil }) { $0.notes.contains { $0.contains("解不开") } }
    return [("先关再开就好了", a == nil && live == [0x0001_0001, 0x0D00_0010, 0x0D00_0011, 0x0001_0001, 0x0D00_0010, 0x0D00_0011]), ("退出菜单就好了", b == nil),
            ("不算断", c == nil && waited >= 1), ("重开得越来越少", (3...5).contains(opened)), ("记下原因", told.notes.contains { $0.contains("相机说还没有画面") }),
            ("画面解不开，和没有一样", d == nil && broken.count(0x9412, 0x0D00_0011) > 1), ("记下开头的字节", rubbish.notes.contains { $0.contains("解不开") && $0.contains("ff d8") })]
}

await check("不认某些命令") {
    let noSession = FakeCamera(), noState = FakeCamera(), noLive = FakeCamera()
    noSession.deaf = [0x9102]; noState.deaf = [0x9414]; noLive.deaf = [0x9412]
    let (a, e1) = await run(noSession) { $0.pictures.count >= 3 }, (b, e2) = await run(noState) { $0.pictures.count >= 60 && $0.last > 0.3 }
    let (c, e3) = await run(noLive, { _, _ in await wait { noLive.count(0x9412, 0x0D00_0010) >= 2 }; noLive.deaf = [] }) { $0.pictures.count >= 3 }
    return [("打不开会话也试着取景", e1 == nil && a.pictures.count >= 3), ("读不到状态照样取景", e2 == nil && b.pictures.count >= 60), ("接连五次不肯说就不问了", noState.count(0x9414, 0x1200_0013) == 5),
            ("一时不能取景，过一会儿再开", e3 == nil && c.pictures.count >= 3 && c.notes.contains { $0.contains("打开取景：相机答 0x2005") })]
}

await check("录像和对焦") {
    let camera = FakeCamera()
    camera.lag = 0.03                                           // 比 settle 短：按下以后先别信相机说的
    let (seen, error) = await run(camera, { session, seen in
        await wait { seen.pictures.count >= 2 }
        session.ask(.focus)
        session.ask(.record(true))
        await wait { camera.recording }
        let n = seen.pictures.count, began = seen.last
        await wait { seen.last > began + 0.08 && seen.pictures.count >= n + 60 }    // 录着的时候画面不停
        session.ask(.record(false))
        await wait { !camera.recording }
        let stopped = seen.last
        await wait { seen.last > stopped + 0.08 }
        camera.recording = true                                 // 有人按了相机上的录像键
    }) { $0.news.filter { $0 == .recording(true) }.count == 2 }
    let states = seen.news.filter { if case .recording = $0 { true } else { false } }
    return [("对焦一次", camera.focused == 1), ("次序", states == [.recording(false), .recording(true), .recording(false), .recording(true)]), ("没有报错", error == nil && !seen.news.contains { if case .failed = $0 { true } else { false } }),
            ("一次只有一条命令", !camera.tooMany)]
}

await check("问状态时相机正忙") {
    let camera = FakeCamera()
    camera.busyState = 3
    let (seen, error) = await run(camera, { _, _ in await wait { camera.count(0x9414, 0x1200_0013) >= 3 }; camera.recording = true }) { $0.news.contains(.recording(true)) }
    return [("过一会儿再问", error == nil && seen.news.contains(.recording(true)))]
}

await check("录像没有成功") {
    let refused = FakeCamera(), quiet = FakeCamera(), shaky = FakeCamera()
    refused.deaf = [0x940C]
    let (a, _) = await run(refused, { session, seen in await wait { !seen.pictures.isEmpty }; session.ask(.record(true)) }) { $0.news.contains(.failed("开始录像没有成功")) }
    let back: [LiveSession.News] = [.recording(true), .recording(false)]        // 相机答应了，其实没有录起来（例如卡满了）：过一会儿要改回来
    let (b, _) = await run(quiet, { session, seen in await wait { !seen.pictures.isEmpty }; session.ask(.record(true)); await wait { quiet.recording }; quiet.recording = false }) { $0.news.suffix(2) == back }
    // 前一件事正好碰上连线出错，后面排着的录像不能丢。
    let (_, c) = await run(shaky, { session, seen in
        await wait { !seen.pictures.isEmpty }
        shaky.slow = [0x9706: .milliseconds(20)]
        await wait { shaky.count(0x9706) > 3 }
        shaky.failing = [0x9404]
        session.ask(.shoot); session.ask(.record(true))
        await wait { shaky.count(0x9404) > 0 }
        shaky.failing = []
    }) { _ in shaky.recording }
    return [("告诉用户", a.news.contains(.failed("开始录像没有成功")) && !a.news.contains(.recording(true))), ("改回没有录", b.news.suffix(2) == back), ("排着的不丢", c == nil && shaky.recording)]
}

let area: UInt32 = 0x0200_0072, mode: UInt32 = 0x0200_0071, dial: UInt32 = 0x0200_0082, compensation: UInt32 = 0x0200_0062

await check("拍照") {
    /// 有了画面就按快门，然后等到 done 成立。
    @MainActor func press(_ camera: FakeCamera, _ then: (LiveSession, Seen) async -> Void = { _, _ in }, until done: @escaping (Seen) -> Bool) async -> Seen {
        let (seen, error) = await run(camera, { session, seen in await wait { !seen.pictures.isEmpty }; session.ask(.shoot); await then(session, seen) }, until: done)
        if error != nil { missed.append("断了") }
        return seen
    }
    func shown(_ seen: Seen) -> Int { seen.news.filter { $0 == .shot }.count }

    let fine = FakeCamera(), rolled = FakeCamera(), late = FakeCamera(), empty = FakeCamera(), no = FakeCamera(), mute = FakeCamera()
    let a = await press(fine, { session, seen in
        await wait { fine.shots == 1 }
        session.ask(.notice(saved)); session.ask(.notice(saved))        // RAW 和 JPEG 各来一次
        session.ask(.focus)
        await wait { fine.focused == 1 }
        session.ask(.notice(saved))                             // 没有在这里按过：在相机上拍的，不说
        session.ask(.shoot)
        await wait { fine.shots == 2 }
        session.ask(.notice(saved))
    }) { shown($0) == 2 }
    let b = await press(rolled, { session, seen in              // 没有拍成，后来录了一段：多出来的文件是录像
        await wait { rolled.shots == 1 }
        session.ask(.record(true)); session.ask(.record(false)); session.ask(.notice(saved)); session.ask(.focus)
    }) { _ in rolled.focused == 1 }
    late.shifting = 3                                           // 相机正在忙，头几次不肯
    let c = await press(late) { _ in late.shots == 1 }
    empty.card = false
    let d = await press(empty) { $0.news.contains(.failed("相机里没有存储卡")) && $0.pictures.count > 30 }
    no.deaf = [0x9404]
    let e = await press(no) { $0.news.contains(.failed("相机现在不能拍照")) }
    mute.hidden = [dial]                                        // 拨盘在哪里不肯说，就当作能拍
    let f = await press(mute) { _ in mute.shots == 1 }

    var wrong: [String] = []                                    // 拨盘在录像的档位上，按快门是开始录像，所以不能按
    for (place, most, movie) in [(1, 0x800F, false), (4, 0x800F, false), (5, 0x8009, true), (12, 0x8009, true), (4, 0x8009, false), (8, 0x800F, false), (8, 0x8009, true), (10, 0x8009, true), (0, 0x800F, false)] as [(UInt16, UInt16, Bool)] {
        let camera = FakeCamera()
        (camera.settings[dial], camera.settings[compensation]) = (place, most)
        let seen = await press(camera) { $0.failed || camera.shots > 0 }
        if seen.failed != movie || camera.shots != (movie ? 0 : 1) { wrong.append("拨盘 \(place)，\(most)") }
    }
    /// 按下以后画面照走（或者停住）这么多秒，相机才说存好了。返回说没说“拍好了”。
    /// 不说多少秒，就是画面照走，一直到它自己说不等了：电脑忙的时候帧来得慢，它数得也慢，按钟等会等不够。
    func after(_ seconds: Double? = nil, stopped: Bool = false) async -> Bool {
        let camera = FakeCamera(), second = 0.05
        let (seen, _) = await run(camera, pace: LiveSession.Pace(second: second), { session, seen in
            await wait { !seen.pictures.isEmpty }
            session.ask(.shoot)
            await wait { camera.shots == 1 }
            camera.inMenu = stopped
            if let seconds { try? await Task.sleep(for: .seconds(seconds * second)) } else { await wait(20) { seen.notes.contains { $0.contains("不等了") } } }
            camera.inMenu = false
            let n = seen.pictures.count
            await wait { seen.pictures.count > n + 1 }
            session.ask(.notice(saved)); session.ask(.focus)
            await wait { camera.focused == 1 }
        }) { _ in true }
        return shown(seen) == 1
    }
    let timer = await after(12), long = await after(40, stopped: true), much = await after()
    return [("自拍数完十秒再拍，也说一声", timer), ("曝光多久都等", long), ("过了很久才来的，是用机身拍的", !much), ("按一次拍一张，存好了只说一次", fine.shots == 2 && shown(a) == 2 && !a.failed), ("一次只有一条命令", !fine.tooMany), ("录像的文件不算", shown(b) == 0), ("一时不肯就再试", !c.failed),
            ("没有卡，说一声，不再按", empty.shots == 1 && shown(d) == 0), ("不能拍，说一声", e.failed), ("拨盘不肯说，照拍", !f.failed), ("认得出录像的档位：" + wrong.joined(separator: "、"), wrong.isEmpty)]
}

await check("曝光的时候等着") {
    let long = FakeCamera(), lost = FakeCamera()
    func starts(_ camera: FakeCamera) -> Int { camera.count(0x9412, 0x0D00_0010) }
    /// 按下快门，画面停住。返回按下以前是什么时候。
    func expose(_ camera: FakeCamera, _ session: LiveSession, _ seen: Seen) async -> Double {
        await wait { !seen.pictures.isEmpty }
        let before = seen.last
        session.ask(.shoot)
        await wait { camera.shots == 1 }
        camera.inMenu = true                                    // 曝光的时候没有画面
        return before
    }
    var patient = false, after = 0.0, second = 0.05
    _ = await run(long, pace: LiveSession.Pace(second: second), { session, seen in
        _ = await expose(long, session, seen)
        try? await Task.sleep(for: .seconds(6 * second))        // 曝光 6 秒
        patient = starts(long) == 1
        session.ask(.notice(saved))
        after = seen.last
    }) { seen in if starts(long) == 2 { after = seen.last - after; return true } else { return false } }
    var since = 0.0
    _ = await run(lost, { session, seen in since = await expose(lost, session, seen) }) { seen in if starts(lost) == 2 { since = seen.last - since; return true } else { return false } }
    return [("不去重开取景", patient), ("存好了还没有画面，才重开", after >= 3.9 * second && after < 20 * second), ("一直没有回音，久一点也重开", since >= 33 * quick)]
}

func at(_ x: Double, _ y: Double) -> LiveSession.Wish { .focusAt(CGPoint(x: x, y: y)) }

await check("点画面对焦") {
    let camera = FakeCamera()
    let (seen, error) = await run(camera, { session, seen in
        await wait { seen.pictures.count >= 2 }
        for (i, wish) in [at(0.5, 0.25), at(0, 1), at(1, 0.3336)].enumerated() {
            session.ask(wish)
            await wait { camera.sharp.count == i + 1 }
        }
        session.ask(.giveBackArea)
    }) { $0.news.last == .area(before: nil) }

    let plain = FakeCamera(), quickly = FakeCamera(), leaving = FakeCamera()
    plain.settings[area] = 1                                    // 本来就是“225 点”：不用换，但是还的时候也要写一次，不然相机一直只看那一处
    let (one, _) = await run(plain, { session, seen in
        await wait { !seen.pictures.isEmpty }
        session.ask(at(0.1, 0.2))
        await wait { plain.sharp.count == 1 }
        session.ask(.giveBackArea)
    }) { $0.news.last == .area(before: nil) }
    quickly.slow = [0x9706: .milliseconds(60)]                  // 连着点了三处，只算最后一处
    _ = await run(quickly, { session, seen in await wait { quickly.count(0x9706) == 2 }; [at(0.1, 0.1), at(0.2, 0.2), at(0.3, 0.3)].forEach(session.ask) }) { _ in !quickly.sharp.isEmpty }
    let (late, _) = await run(leaving, { session, seen in       // 相机正在退出菜单，每一步头几次都不肯
        await wait { !seen.pictures.isEmpty }
        leaving.shifting = 3
        session.ask(at(0.4, 0.4))
        await wait { !leaving.points.isEmpty }
        leaving.shifting = 3
    }) { _ in !leaving.sharp.isEmpty }
    return [("千分之几，左上角是 0，贴边的往里收", camera.points == [[1, 500, 250, 1], [1, 20, 980, 1], [1, 980, 334, 1]]), ("每次都在那一处对焦", camera.sharp == [[500, 250], [20, 980], [980, 334]]),
            ("告诉界面借了对焦区域", seen.news.filter { if case .area = $0 { true } else { false } } == [.area(before: 6), .area(before: 6), .area(before: 6), .area(before: nil)]),
            ("只换一次，还一次", camera.count(0x9403) == 2 && camera.settings[area] == 6 && camera.spot == nil), ("没有报错", error == nil && !seen.failed && !one.failed && !late.failed), ("一次只有一条命令", !camera.tooMany),
            ("本来就是 225 点", plain.points == [[1, 100, 200, 1]] && one.news.contains(.area(before: 1)) && plain.count(0x9403) == 1 && plain.settings[area] == 1 && plain.spot == nil),
            ("只算最后一处", quickly.points == [[1, 300, 300, 1]]), ("一时不肯就再试", leaving.sharp == [[400, 400]])]
}

await check("不能对焦时说一声") {
    let manual = FakeCamera(), magnified = FakeCamera(), blind = FakeCamera(), stubborn = FakeCamera(), dull = FakeCamera(), no = LiveSession.News.failed("相机现在不能对焦在这里")
    manual.settings[mode] = 3
    magnified.magnified = true
    blind.hidden = [area]                                       // 不知道原来是什么区域，就不能动它
    stubborn.deaf = [0x9416]
    dull.deaf = [0x9405]
    func tap(_ camera: FakeCamera) async -> (Seen, (any Error)?) { await run(camera, { session, seen in await wait { !seen.pictures.isEmpty }; session.ask(at(0.5, 0.5)) }) { $0.failed && $0.pictures.count > 10 } }
    let (a, e1) = await tap(manual), (b, e2) = await tap(magnified), (c, e3) = await tap(blind), (d, e4) = await tap(stubborn), (e, e5) = await tap(dull)
    return [("连线不断", [e1, e2, e3, e4, e5].allSatisfy { $0 == nil }), ("手动对焦", a.news.contains(.failed("相机在手动对焦，点画面不起作用")) && manual.count(0x9403) == 0), ("相机不肯换区域", b.news.contains(no) && magnified.count(0x9416) == 0 && magnified.settings[area] == 6),
            ("读不到区域就不动", c.news.contains(no) && blind.count(0x9403) == 0 && blind.points.isEmpty), ("框没放成就马上还", stubborn.settings[area] == 6 && d.news.suffix(3) == [.area(before: 6), .area(before: nil), no]),
            ("放好了没对焦，也说一声", e.news.suffix(2) == [.area(before: 6), .failed("相机现在不能对焦")] && dull.points.count == 1)]
}

await check("上一次对焦还没有完") {
    let slow = FakeCamera(), shaky = FakeCamera(), shot = FakeCamera(), back = FakeCamera(), second = 0.2, calm = LiveSession.Pace(second: second)
    slow.focusing = 12                                          // 相机不理新的，等它对完再补上，等的时候画面不停
    slow.slow = [0x9706: .milliseconds(3)]
    var before = 0
    let (a, _) = await run(slow, pace: calm, { session, seen in
        await wait { !seen.pictures.isEmpty }
        before = seen.pictures.count
        session.ask(at(0.4, 0.4))
    }) { _ in !slow.sharp.isEmpty }
    let (b, _) = await run(shaky, { session, seen in            // 正好碰上连线出错，也补上
        await wait { !seen.pictures.isEmpty }
        shaky.failing = [0x9405]
        session.ask(.focus)
        await wait { shaky.count(0x9405) > 0 }
        shaky.failing = []
    }) { _ in shaky.focused == 1 }
    /// 还没有补上，用户又点了别的：不用补了，也不说没有对焦。
    func then(_ camera: FakeCamera, _ wish: LiveSession.Wish, _ done: @escaping () -> Bool) async -> Bool {
        camera.focusing = 99_999
        var tried = 0
        let (seen, _) = await run(camera, pace: calm, { session, seen in
            await wait { !seen.pictures.isEmpty }
            session.ask(at(0.4, 0.4))
            await wait { camera.count(0x9405) > 1 }
            session.ask(wish)
            await wait { done() }
            tried = camera.count(0x9405)
            try? await Task.sleep(for: .seconds(2.5 * second))
        }) { _ in true }
        return !seen.failed && camera.count(0x9405) == tried && camera.focused == 0
    }
    let pressed = await then(shot, .shoot) { shot.shots == 1 }, returned = await then(back, .giveBackArea) { back.settings[area] == 6 }
    return [("对完了再补上", slow.sharp == [[400, 400]] && slow.points.count == 1 && !a.failed), ("等的时候画面不停", a.pictures.count >= before + 12), ("记下等了多久", a.notes.contains { $0.contains("相机才答应对焦") }),
            ("连线出错也补上", !b.failed), ("按了快门就不补了", pressed), ("还了对焦区域就不补了", returned)]
}

await check("对焦区域还给相机") {
    func use(_ camera: FakeCamera, _ then: () -> Void = {}) async {
        _ = await run(camera, { session, seen in await wait { !seen.pictures.isEmpty }; session.ask(at(0.5, 0.5)); await wait { !camera.sharp.isEmpty }; then() }) { _ in true }
    }
    let calm = FakeCamera(), rolling = FakeCamera(), changed = FakeCamera(), kept = FakeCamera(), done = FakeCamera(), busy = FakeCamera()
    await use(calm)
    let order = calm.log.map(\.code)
    await use(rolling) { rolling.recording = true; usleep(100_000) }            // 正在录像
    await use(changed) { changed.settings[area] = 2 }           // 用户在相机上又改了
    await use(busy) { busy.shifting = 3 }                       // 相机正好在换画面，头几次不肯
    kept.settings[area] = 1                                     // 上一次没来得及还，重新连上以后还
    let (a, _) = await run(kept, areaBefore: 14) { $0.pictures.count > 3 }
    let (b, _) = await run(done, areaBefore: 14) { $0.pictures.count > 3 }        // 上一次收尾时已经还了
    return [("走之前还", calm.settings[area] == 6 && order.lastIndex(of: 0x9403)! < order.lastIndex(of: 0x9412)!), ("录着的时候不动", rolling.settings[area] == 1 && rolling.spot != nil), ("照用户新改的", changed.settings[area] == 2), ("一时不肯就再试", busy.settings[area] == 6),
            ("重新连上再还", kept.settings[area] == 14 && !a.news.contains(.area(before: nil))), ("已经还了就不再还", done.settings[area] == 6 && b.news.contains(.area(before: nil)))]
}

await check("相机报的对焦区域是旧的") {
    let hasty = FakeCamera(), back = FakeCamera(), torn = FakeCamera()
    hasty.staleArea = 0.05                                      // 刚点完就走：这时读到的还是原来那个，也要还
    _ = await run(hasty, { session, seen in await wait { !seen.pictures.isEmpty }; session.ask(at(0.5, 0.5)); await wait { hasty.sharp.count == 1 } }) { _ in true }
    back.staleArea = 0.1 * quick                                // 刚还完又点：读到的还是“225 点”，不能当成用户自己选的
    let (seen, _) = await run(back, { session, seen in
        await wait { !seen.pictures.isEmpty }
        for n in 1...3 {
            session.ask(at(0.5, 0.5))
            await wait { back.sharp.count == n }
            session.ask(.giveBackArea)
            await wait { seen.news.filter { $0 == .area(before: nil) }.count == n }
        }
    }) { _ in true }
    torn.mute = [0x9403]                                        // 换的时候回音丢了：说不定已经换了，所以也要还
    let (c, _) = await run(torn, { session, seen in
        await wait { !seen.pictures.isEmpty }
        session.ask(at(0.5, 0.5))
        await wait { seen.news.last == .failed("相机现在不能对焦在这里") }
        torn.mute = []
    }) { _ in true }
    return [("刚点完就走，也还", hasty.settings[area] == 6), ("刚还完又点，记的还是原来的", back.settings[area] == 6 && !seen.failed && !seen.news.contains(.area(before: 1))), ("回音丢了，也还", torn.settings[area] == 6 && c.news.contains(.area(before: 6)))]
}

await check("画面摆在哪里") {
    let picture = CGSize(width: 1024, height: 576), room = CGSize(width: 932, height: 430), whole = Fit(picture: picture, room: room), full = Fit(picture: picture, room: room, fill: true), tall = Fit(picture: picture, room: CGSize(width: 430, height: 932))
    func near(_ a: CGPoint?, _ x: Double, _ y: Double) -> Bool { a.map { abs($0.x - x) < 0.001 && abs($0.y - y) < 0.001 } ?? false }
    let around = [whole, full, tall].allSatisfy { fit in [(0.0, 0.0), (0.5, 0.5), (0.2, 0.9)].allSatisfy { x, y in near(fit.place(of: fit.point(of: CGPoint(x: x, y: y))), x, y) } }
    return [("正中间", [whole, full, tall].allSatisfy { near($0.place(of: CGPoint(x: $0.room.width / 2, y: $0.room.height / 2)), 0.5, 0.5) }), ("来回换算", around),
            ("横着拿，两边的黑边不算", whole.place(of: CGPoint(x: 80, y: 200)) == nil && near(whole.place(of: CGPoint(x: 84, y: 0.1)), 0.001, 0)), ("竖着拿，上下的黑边不算", tall.place(of: CGPoint(x: 200, y: 340)) == nil && tall.place(of: CGPoint(x: 200, y: 346)) != nil),
            ("填满时，裁掉的要加回去", near(full.place(of: .zero), 0, 0.0899)), ("还没有画面", Fit(picture: .zero, room: room).place(of: .zero) == nil)]
}

await check("转过来的画面摆在哪里") {
    // 竖着的屏幕 430×932，画面占满宽度，上下各空 83.8。送来的画面的左上角，顺时针转 90 度以后在右上，逆时针转在左下。
    let room = CGSize(width: 430, height: 932), all = [Turn.level, .right, .over, .left]
    let fits = all.map { Fit(picture: $0.sideways ? CGSize(width: 576, height: 1024) : CGSize(width: 1024, height: 576), room: room, turn: $0) }
    func near(_ a: CGPoint?, _ x: Double, _ y: Double) -> Bool { a.map { abs($0.x - x) < 0.01 && abs($0.y - y) < 0.01 } ?? false }
    let around = fits.allSatisfy { fit in [(0.01, 0.01), (0.5, 0.5), (0.2, 0.9)].allSatisfy { x, y in near(fit.place(of: fit.point(of: CGPoint(x: x, y: y))), x, y) } }
    var laid = true
    for turn in all {                                           // 图层转过以后，正好还是占着那块屏幕
        let screen = Screen()
        screen.place(CGRect(origin: .zero, size: room))
        screen.show(CGImageSourceCreateImageAtIndex(CGImageSourceCreateWithData(tiny as CFData, nil)!, 0, nil)!, turn)
        let (box, angle) = (screen.layer.frame, atan2(screen.layer.affineTransform().b, screen.layer.affineTransform().a) * 180 / .pi)
        laid = laid && abs(box.minX) + abs(box.minY) + abs(box.width - 430) + abs(box.height - 932) < 0.01 && abs((angle + 360).truncatingRemainder(dividingBy: 360) - Double(turn.rawValue * 90)) < 0.01
    }
    return [("来回换算", around), ("顺时针", near(fits[1].place(of: CGPoint(x: 429, y: 85)), 0, 0)), ("倒过来", near(fits[2].place(of: CGPoint(x: 429, y: 586)), 0, 0)), ("逆时针", near(fits[3].place(of: CGPoint(x: 1, y: 847)), 0, 0)),
            ("占满宽度", fits[1].place(of: CGPoint(x: 1, y: 82)) == nil && fits[1].place(of: CGPoint(x: 1, y: 85)) != nil), ("加起来", Turn.right + .left == .level && Turn.over + .left == .right), ("图层", laid)]
}

await check("相机竖过来拍") {
    let camera = pictured(), monitor = await Monitor.live(camera), wide = CGSize(width: 16, height: 9), tall = CGSize(width: 9, height: 16)
    @MainActor func later() async { let n = camera.frames; await wait { camera.frames > n + 8 } }     // 又过了好几帧
    let level = monitor.turn == .level && monitor.size == wide
    camera.turn = 1
    await wait { monitor.turn == .right }
    let right = monitor.size == tall
    (camera.turn, camera.pitch) = (0, -850)                     // 朝正下方拍桌面，方向说不准：不变
    await later()
    let steady = monitor.turn == .right
    (camera.turn, camera.pitch) = (3, 0)
    await wait { monitor.turn == .left }
    let left = monitor.size == tall
    monitor.toggleRecording()                                   // 录着的时候怎么转都不变，录完才跟上
    await wait { monitor.recordingSince != nil }
    camera.turn = 0
    await later()
    let rolling = monitor.turn == .left && monitor.size == tall
    monitor.toggleRecording()
    await wait { monitor.turn == .level }
    let after = monitor.size == wide
    camera.turn = 1
    await wait { monitor.turn == .right }
    monitor.aside = .left                                       // 手机跟着相机一起转，界面却没有转：两样抵消
    await wait { monitor.turn == .level }
    let together = monitor.size == wide

    let late = pictured()                                       // 接上的时候已经竖着在录了
    (late.turn, late.recording) = (3, true)
    let other = await Monitor.live(late)
    await wait { other.recordingSince != nil }
    let joined = other.turn == .left && other.size == tall
    [monitor, other].forEach { $0.gone() }
    return [("平常", level), ("往一边竖", right), ("往另一边竖", left), ("朝着正下方时不变", steady), ("录着的时候不变", rolling), ("录完跟上", after), ("手机一起转", together), ("接上时已经在录", joined)]
}

await check("连接记录") {
    let folder = FileManager.default.temporaryDirectory, file = folder.appending(path: "\(UUID()).log"), small = folder.appending(path: "\(UUID()).log")
    defer { [file, small].forEach { try? FileManager.default.removeItem(at: $0) } }
    func read(_ url: URL) throws -> [String] { try String(contentsOf: url, encoding: .utf8).split(separator: "\n").map(String.init) }
    let first = Log(file: file)
    ["甲", "甲", "乙"].forEach(first.add)
    let second = Log(file: file)                                // App 关掉又打开
    second.add("丙")
    let lines = try read(file), short = Log(file: small, most: 3000)
    for i in 0..<300 { short.add("第 \(i) 句") }
    let left = try read(small), size = try Data(contentsOf: small).count
    Log(file: folder.appending(path: "没有这个文件夹/x.log")).add("写不进去也没关系")
    return [("接着上次的写", lines.count == 5 && lines.filter { $0.contains("打开 App") }.count == 2 && lines.last!.hasSuffix("丙")), ("重复的只记一次", lines.filter { $0.hasSuffix("甲") }.count == 1),
            ("写着是哪一版", Log.version(["CFBundleShortVersionString": "1.0", "S5Build": "27d8e9b+"]) == "1.0（27d8e9b+）" && Log.version(["CFBundleShortVersionString": "1.0", "S5Build": ""]) == "1.0" && Log.version([:]) == "?"),
            ("发出去的和文件里一样", second.recent == lines.joined(separator: "\n")), ("太长就丢掉早的", size <= 3000 && left.count > 20 && left.last!.hasSuffix("第 299 句") && short.recent == left.joined(separator: "\n"))]
}

await check("回一声收到") {
    let camera = FakeCamera()
    _ = await run(camera, { session, seen in [Lumix.saved, 0xC102, Lumix.needsReply].forEach { session.ask(.notice(PTPEvent(FakeCamera.notice($0))!)) } }) { _ in !camera.acknowledged.isEmpty }
    return [("带着通知里的编号，别的通知不用回", camera.acknowledged == [0xAA])]
}

await check("连线偶尔出错") {
    let camera = FakeCamera(), broken = FakeCamera(), closed = FakeCamera()
    camera.glitches = 6                                         // 每次两条命令，隔开出
    let (seen, error) = await run(camera) { $0.pictures.count >= 30 }
    let (_, lost) = await run(broken, { _, seen in await wait { seen.pictures.count >= 3 }; broken.failing = [0x9706] }) { _ in false }        // 一直出错
    let (_, over) = await run(closed, { _, seen in await wait { seen.pictures.count >= 3 }; closed.expired = true }) { _ in false }            // 相机说会话没有了
    return [("不算断", error == nil && seen.pictures.count >= 30), ("记下来", seen.notes.contains { $0.contains("连线出错") }), ("都出完了", camera.glitches == 0),
            ("一直出错就是断了", lost is FakeCamera.Unplugged), ("会话没了要重新连接", over as? LumixError == .closed)]
}

await check("真的连线") {
    let ok = hex("0c 00 00 00 03 00 01 20 05 00 00 00"), picture = PTPCommand(code: 0x9706), other = PTPCommand(code: 0x9402)
    func ask(_ wire: Wire, _ command: PTPCommand = picture) async -> Result<PTPReply, any Error> { do { return .success(try await wire.send(command, data: nil)) } catch { return .failure(error) } }
    func problem(_ result: Result<PTPReply, any Error>) -> Wire.Problem? { if case .failure(let e) = result { e as? Wire.Problem } else { nil } }
    func later(_ seconds: Double, _ body: @escaping () -> Void) { DispatchQueue.main.asyncAfter(deadline: .now() + seconds, execute: DispatchWorkItem(block: body)) }

    let notes = Seen(), good = Wire(second: 0.1, note: { notes.add($0) }) { block, _, done in block.u16(6) == 0x9706 ? done(Data([1, 2, 3]), ok, nil) : later(0.25) { done(Data(), ok, nil) } }
    let answered = try await ask(good).get() == PTPReply(code: PTPReply.ok, data: Data([1, 2, 3]))
    let slowly = problem(await ask(good, other)) == nil

    var silent = 0
    let patience: (PTPCommand) -> Double = { $0.code == 0x9706 ? 1 : 10 }
    let still = Wire(patience: patience, second: 0.1) { _, _, _ in }, since = Date(), patient = Task { (await ask(still, other), Date()) }
    try await Task.sleep(for: .milliseconds(150))               // 那一条先等着，这一条后来，却先不等了。只比先后：电脑忙的时候两条一样慢
    let mute = Wire(patience: patience, second: 0.1) { _, _, _ in silent += 1 }, start = Date(), first = await ask(mute), short = Date().timeIntervalSince(start), second = await ask(mute, other), over = Date()
    let (lost, until) = await patient.value, long = until.timeIntervalSince(since)

    var late: [Wire.Done] = []
    let slow = Wire(patience: { _ in 0.5 }, second: 0.1) { _, _, done in late.append(done) }
    let gaveUp = await ask(slow)
    late.forEach { $0(Data(), ok, nil) }                        // 不等了以后才来，不能再算一次

    var put = 0                                                 // 主线程卡住，比耐心还久
    let held = Wire(patience: { _ in 0.5 }, second: 0.1) { _, _, done in put += 1; done(Data(), ok, nil) }
    let waiting = Task.detached { await ask(held) }
    try await Task.sleep(for: .milliseconds(10))
    usleep(300_000)
    let afterwards = await waiting.value

    let asleep = Wire(patience: { _ in 2 }, second: 0.1) { _, _, done in later(0.35) { done(Data(), ok, nil) } }      // 命令发出去以后 App 睡着了，醒来才收到回答
    let dozing = Task { await ask(asleep) }
    try await Task.sleep(for: .milliseconds(20))
    usleep(400_000)
    let awake = await dozing.value
    return [("有问有答", answered), ("头几条记下来", notes.notes.contains { $0.contains("[9706] 答 2001") && $0.contains("3 和 12") }), ("答得慢也等", slowly), ("答得慢记下来", notes.notes.contains { $0.contains("命令 0x9402 过了") }),
            ("没有回音", problem(first) == .silent(0x9706) && short >= 0.09 && over < until), ("别的命令多等", problem(lost) == .silent(0x9402) && long >= 0.99), ("以后不再用它", problem(second) == .dead && silent == 1 && over < until),
            ("迟到的不算", problem(gaveUp) == .silent(0x9706)), ("发了才开始算时间", problem(afterwards) == nil && put == 1), ("睡过去的时间不算", problem(awake) == nil)]
}

await check("拔线") {
    let camera = FakeCamera(), began = Date()
    let (_, error) = await run(camera, { _, seen in await wait { seen.pictures.count >= 3 }; camera.dead = true }) { _ in false }
    return [("很快知道", error is FakeCamera.Unplugged && Date().timeIntervalSince(began) < 1)]
}

/// 界面那一层的一秒算 0.05 秒。
let brisk = 0.05
extension Monitor {
    var inTrouble: Bool { if case .trouble = stage { true } else { false } }
    /// 接上假相机，等到有画面。
    static func live(_ camera: FakeCamera) async -> Monitor {
        let monitor = Monitor(second: brisk)
        monitor.ready(camera, "DC-S5")
        await wait { monitor.stage == .live }
        return monitor
    }
}

await check("界面的状态") {
    let camera = pictured(), before = Monitor().stage, monitor = await Monitor.live(camera)
    let live = monitor.stage == .live && monitor.size == CGSize(width: 16, height: 9) && monitor.camera == "DC-S5"
    monitor.toggleRecording()
    monitor.toggleRecording()                   // 连按两下，只算一下
    await wait { monitor.recordingSince != nil && camera.recording }
    let recording = camera.recording && camera.count(0x940C) == 1 && monitor.message == nil
    monitor.toggleRecording()
    await wait { monitor.recordingSince == nil && !camera.recording }
    let stopped = !camera.recording && camera.count(0x940C) == 2

    monitor.focus(at: CGPoint(x: 0.25, y: 0.5))
    let marked = monitor.mark?.place == CGPoint(x: 0.25, y: 0.5)
    await wait { monitor.areaBefore == 6 && camera.points.count == 1 }
    let focused = camera.points == [[1, 250, 500, 1]] && monitor.message?.contains("只看这一处") == true
    await wait { monitor.mark == nil }
    let faded = monitor.mark == nil
    monitor.focus(at: CGPoint(x: 0.5, y: 0.5))
    await wait { camera.sharp.count == 2 }
    monitor.giveBackArea()
    await wait { monitor.areaBefore == nil }
    let returned = camera.settings[area] == 6 && monitor.message == nil
    camera.magnified = true
    monitor.focus(at: CGPoint(x: 0.5, y: 0.5))
    await wait { monitor.message == "相机现在不能对焦在这里" }
    let refused = monitor.message == "相机现在不能对焦在这里" && monitor.mark == nil

    monitor.shoot()
    monitor.shoot()                             // 连按两下，只算一下
    await wait { camera.shots == 1 }
    let busy = monitor.shooting != nil && monitor.message != "拍好了"
    monitor.hear(saved)
    await wait { monitor.message == "拍好了" }
    let shot = busy && camera.shots == 1 && monitor.shooting == nil
    monitor.shoot()                             // 没有对上焦，相机没有拍：过一会儿说一声，还能再按
    await wait { monitor.shooting == nil }
    let missing = monitor.message?.contains("还没有说拍好了") == true && camera.shots == 2
    monitor.shoot()
    await wait { camera.shots == 3 }
    camera.inMenu = true                        // 曝光很久，画面停着
    await wait { monitor.paused != nil }
    let exposing = monitor.paused?.contains("正在拍照") == true
    try await Task.sleep(for: .seconds(6 * brisk))
    let patient = monitor.shooting != nil
    camera.inMenu = false
    await wait { monitor.paused == nil }
    monitor.hear(saved)
    await wait { monitor.message == "拍好了" }
    let long = exposing && patient && monitor.shooting == nil

    camera.slow = [0x940C: .milliseconds(40)]
    monitor.toggleRecording()                   // 按下录像，还没答应就拔了线
    monitor.shoot()                             // 这时不拍照
    await wait { camera.count(0x940C) == 3 }
    monitor.gone()
    await wait { monitor.stage == .waiting }
    try await Task.sleep(for: .milliseconds(80))
    return [("开始时等相机", before == .waiting), ("有画面", live), ("录像", recording && stopped), ("一次只有一条命令", !camera.tooMany), ("点一下就对焦", marked && focused), ("框过一会儿收走", faded), ("还回去", returned), ("不能对焦就说", refused),
            ("拍照", shot), ("没有拍成也说一声", missing), ("曝光很久就等着", long), ("录像的时候不拍照", camera.shots == 3),
            ("拔线以后什么都不留", monitor.stage == .waiting && monitor.recordingSince == nil && !monitor.switching && monitor.mark == nil && monitor.paused == nil && monitor.shooting == nil)]
}

await check("手机的 USB 口上有什么") {
    let empty = Plug(wired: false, devices: []), wire = Plug(wired: true, devices: []), found = Plug(wired: true, devices: ["DC-S5"])
    var now: Plug? = empty, said: [String] = []
    let monitor = Monitor(second: brisk) { now }
    @MainActor func see(_ plug: Plug?, _ text: String) async {             // 口上变成这样以后，等到那一页上写着这句话
        now = plug
        await wait { monitor.hint?.contains(text) == true }
        said.append(monitor.hint ?? "没有")
    }
    await see(empty, "还没有东西")
    await see(wire, "正在等相机回应")
    await see(wire, "那头没有相机回应")
    await see(found, "正在连接")
    await see(found, "没有把它交给 App")
    let waiting = monitor.stage == .waiting
    monitor.ready(pictured(), "DC-S5")
    await wait { monitor.stage == .live && monitor.hint == nil }
    let hidden = monitor.hint == nil
    monitor.gone()
    await wait { monitor.stage == .waiting && monitor.hint != nil }
    let back = monitor.hint != nil
    await wait(40) { monitor.log.recent.contains("相机框架什么也没有说") }   // 认出了却不交过来，就去问系统。这里没有真的在找相机，它没有话说。系统翻日志要好几秒，机器忙时更久
    now = nil                                                   // 这部手机不让看
    await wait { monitor.hint == nil }
    let lines = monitor.log.recent.split(separator: "\n").filter { $0.contains("手机的 USB 口：") }.map { $0.split(separator: "：", maxSplits: 1).last.map(String.init) ?? "" }
    return [("五种情形五句话", Set(said).count == 5), ("不算连上", waiting), ("有画面就不说了", hidden), ("拔掉以后又说", back), ("不知道就不说", monitor.hint == nil),
            ("变了才记一次", Array(lines.prefix(3)) == ["没有接通，没有认出设备", "线接通了，没有认出设备", "线接通了，认出了 DC-S5"]), ("Mac 上不看", Plug.now() == nil)]
}

await check("断了也停在最后一帧") {
    let camera = pictured(), monitor = await Monitor.live(camera), away = "相机不见了，正在等它回来", again = "断开了，正在重新连接"
    camera.inMenu = true                        // 相机进了菜单
    await wait { monitor.paused != nil }
    let menu = monitor.stage == .live && monitor.paused?.contains("菜单") == true && monitor.rate == 0
    camera.inMenu = false
    await wait { monitor.paused == nil }
    let back = monitor.stage == .live && monitor.paused == nil

    monitor.gone()                              // 线碰了一下，马上又接上
    await wait { monitor.paused == away }
    let waits = monitor.stage == .live && monitor.paused == away
    monitor.ready(camera, "DC-S5")
    var texts: Set<String> = []
    await wait { if let text = monitor.paused { texts.insert(text) }; return monitor.paused == nil }
    let replugged = monitor.stage == .live && monitor.paused == nil && texts.isSubset(of: [away, again])        // 头一帧还没来时，不要说成相机在菜单里

    var stages: [Monitor.Stage] = []            // 一连上就断：停在最后一帧试两次，第三次告诉用户怎么办
    camera.dead = true
    for round in 1...3 {
        await wait { monitor.failures == round }
        if round == 1 { await wait { monitor.paused == again } }
        stages.append(monitor.stage)
        if round < 3 { monitor.ready(camera, "DC-S5") }
    }
    let n = camera.log.count
    monitor.setActive(false); monitor.setActive(true)           // 断了、还在重新连接时切走又切回来：旧连线不能再用
    try await Task.sleep(for: .milliseconds(30))
    let untouched = camera.log.count == n
    camera.dead = false
    monitor.ready(camera, "DC-S5")
    await wait { monitor.stage == .live && monitor.paused == nil }
    let recovered = monitor.stage == .live && monitor.failures == 0
    return [("相机进了菜单，不算断", menu), ("退出菜单就好", back), ("线碰一下，等它回来", waits), ("接上就好", replugged), ("断两次还在试", stages.prefix(2) == [.live, .live]), ("第三次说怎么办", stages.count == 3 && monitor.stage == .live && { if case .trouble = stages[2] { true } else { false } }()),
            ("旧连线不再用", untouched), ("好了就接着用", recovered)]
}

await check("接上时就没有画面") {
    let camera = pictured(), monitor = Monitor(second: brisk)
    camera.inMenu = true
    monitor.ready(camera, "DC-S5")
    let first = monitor.stage == .preparing("正在打开取景")
    await wait { monitor.inTrouble }
    let told = monitor.inTrouble
    camera.inMenu = false
    await wait { monitor.stage == .live }
    return [("先说在打开", first), ("等久了说怎么办", told), ("有画面就好了", monitor.stage == .live), ("没有断过", camera.count(0x9103) == 0)]
}

await check("切到后台再回来") {
    let camera = pictured(), monitor = Monitor(second: brisk)
    monitor.setActive(false)
    monitor.ready(camera, "DC-S5")              // 相机在后台时才准备好
    try await Task.sleep(for: .milliseconds(40))
    let patient = camera.log.isEmpty
    monitor.setActive(true)
    await wait { monitor.stage == .live }
    let live = monitor.stage == .live
    monitor.focus(at: CGPoint(x: 0.5, y: 0.5))
    await wait { monitor.areaBefore != nil }
    monitor.setActive(false)                    // 切走：相机的屏幕和对焦区域都要还给它
    let said = monitor.paused                   // 在后台时，过多久都不会改口说画面停了
    await wait { !camera.open }
    let rested = !camera.live && !camera.open, returned = camera.settings[area] == 6 && monitor.areaBefore == nil, quiet = camera.log.count
    try await Task.sleep(for: .milliseconds(150))
    let silent = camera.log.count == quiet, kept = monitor.stage == .live && monitor.paused == said
    monitor.setActive(true)
    await wait { camera.live && monitor.areaBefore == nil }
    let back = camera.live && monitor.areaBefore == nil
    let before = camera.count(0x9102)
    monitor.setActive(false); monitor.setActive(true)                               // 很快地切走又切回来：收尾和开始不能搅在一起
    await wait { camera.count(0x9102) > before && camera.live }
    try await Task.sleep(for: .milliseconds(80))
    let tidy = camera.live && camera.open && !camera.tooMany
    let opens = camera.count(0x9102)
    monitor.setActive(false); monitor.setActive(true); monitor.setActive(false)     // 切走、切回来、又切走
    await wait { !camera.live && !camera.open }
    try await Task.sleep(for: .milliseconds(80))
    let settled = !camera.live && !camera.open && camera.count(0x9102) == opens
    monitor.setActive(true)
    let n = camera.frames
    await wait { camera.live && camera.frames > n + 10 }
    let again = camera.live && camera.frames > n + 10
    monitor.gone()
    return [("在后台时不动相机", patient), ("回来就有画面", live), ("切走就还屏幕", rested), ("也还对焦区域", returned), ("以后不发命令", silent), ("停在最后一帧", kept), ("回来接着取", back), ("切得很快也行", tidy), ("停在后台就是停着", settled), ("还能再回来", again), ("一次只有一条命令", !camera.tooMany)]
}

await check("出了错也把屏幕还给相机") {
    let camera = pictured(), monitor = await Monitor.live(camera)
    camera.failing = [0x9706]
    await wait { monitor.failures == 1 }
    return [("松下会话关了", !camera.open && !camera.live && camera.count(0x9103) == 1)]
}

/// 连线那一层，接着假的系统相机。它的“一秒”是 0.02 秒。
@MainActor final class Plugged {
    static let second = 0.02
    let device: FakeDevice, link: CameraLink, said = Seen()      // said.notes 是写进连接记录的话
    private let heard: Heard

    /// 依次听到了什么。
    @MainActor final class Heard { var changes: [String] = [] }
    var changes: [String] { heard.changes }
    var ready: Int { changes.filter { $0 == "好了" }.count }

    init(_ device: FakeDevice = FakeDevice()) {
        let heard = Heard()
        (self.device, self.heard) = (device, heard)
        link = CameraLink(change: { change in
            MainActor.assumeIsolated {
                switch change {
                case .preparing(let text): heard.changes.append(text)
                case .ready: heard.changes.append("好了")
                case .event: heard.changes.append("通知")
                case .closed: heard.changes.append("会话自己关了")
                case .resumed: heard.changes.append("恢复了")
                case .gone: heard.changes.append("没了")
                case .problem(let text): heard.changes.append("问题：" + text.prefix(6))
                }
            }
        }, note: { [said] in said.add($0) }, second: Self.second)
        see(device)
    }

    func see(_ device: FakeDevice) { link.deviceBrowser(ICDeviceBrowser(), didAdd: device, moreComing: false) }
    func unplug(_ device: FakeDevice) { link.deviceBrowser(ICDeviceBrowser(), didRemove: device, moreGoing: false) }
    static func after(_ seconds: Double, _ body: @escaping () -> Void) { DispatchQueue.main.asyncAfter(deadline: .now() + seconds * second, execute: DispatchWorkItem(block: body)) }
    static func pause(_ seconds: Double) async { try? await Task.sleep(for: .seconds(seconds * second)) }
}

let tethered = CameraLink.tethering != nil

await check("打开会话") {
    let found = "找到了 DC-S5，正在连接"
    let plain = Plugged()                                       // 平常：马上有回音
    await wait { plain.ready > 0 }
    await Plugged.pause(3)

    let mute = FakeDevice()                                     // 会话开了，回音一直没来
    mute.opening = { device, _ in Plugged.after(3) { device.isOpen = true } }
    let quiet = Plugged(mute)
    await wait { quiet.ready > 0 }

    let twice = FakeDevice()                                    // 已经在用了，才来一个错误；又来一个成功
    var told = false
    twice.opening = { device, done in device.isOpen = true; Plugged.after(3) { done(FakeCamera.Unplugged()); done(nil); told = true } }
    let late = Plugged(twice)
    await wait { late.ready > 0 && told }
    await Plugged.pause(3)

    let shaky = FakeDevice()                                    // 说开了，再看又没开
    shaky.opening = { device, done in done(nil); Plugged.after(2) { device.isOpen = true } }
    let unsure = Plugged(shaky)
    await wait { unsure.ready > 0 }

    let closed = FakeDevice()                                   // 头两次打不开，换平常的办法再开；这时要等系统看完存储卡
    closed.opening = { device, done in
        if device.quick.count <= 2 { done(FakeCamera.Unplugged()) } else { device.isOpen = true; done(nil) }
    }
    let stubborn = Plugged(closed)
    await wait { closed.quick.count == 3 }
    closed.files = 7
    await wait { stubborn.changes.last?.contains("（7 个）") == true }
    let waited = stubborn.ready == 0
    stubborn.link.deviceDidBecomeReady(withCompleteContentCatalog: closed)

    let shut = FakeDevice(), no = "问题：连不上相机。"         // 一直打不开：第三次才说出来，之后照样接着试
    shut.opening = { device, done in if device.quick.count <= 4 { done(FakeCamera.Unplugged()) } else { device.isOpen = true; done(nil) } }
    let hopeless = Plugged(shut)
    await wait { hopeless.changes.contains(no) }
    let third = shut.quick.count == 3
    shut.files = 3
    await wait { shut.quick.count >= 5 }
    hopeless.link.deviceDidBecomeReady(withCompleteContentCatalog: shut)

    let brief = FakeDevice()                                    // 会话还没打开就拔了线：不是相机没有答应
    brief.opening = { _, _ in }
    let gone = Plugged(brief)
    await Plugged.pause(2)
    gone.unplug(brief)
    await Plugged.pause(14)
    return [("没开好就拔线，以后什么都不说", gone.changes == [found, "没了"] && gone.said.notes.last == "相机不见了"), ("马上就好", plain.changes == [found, "好了"] && plain.device.quick == [tethered]), ("没有回音也行", quiet.changes == [found, "好了"]),
            ("迟到的不算", late.changes == [found, "好了"]), ("没开稳就再看", unsure.changes == [found, "好了"]),
            ("换平常的办法", closed.quick == [tethered, tethered, false] && !stubborn.changes.contains(no)), ("看完存储卡才用", waited && stubborn.changes.last == "好了"),
            ("打不开，第三次才说", third && hopeless.changes.contains(no)), ("还接着试", hopeless.changes.last == "好了")]
}

await check("重新打开") {
    let slow = Plugged()
    var closed = false
    await wait { slow.ready == 1 }
    slow.device.closing = { device, done in Plugged.after(6) { device.isOpen = false; closed = true; done(nil) } }      // 关了很久，比我们愿意等的还久
    slow.device.opening = { device, done in Plugged.after(5) { device.isOpen = true; done(nil) } }
    slow.link.reopen()
    var early = false
    while slow.ready == 1 { early = early || closed; try await Task.sleep(for: .milliseconds(1)) }
    let old = !closed                                           // 旧会话还没关掉，就当成新的交了出去

    let stuck = Plugged()
    await wait { stuck.ready == 1 }
    stuck.device.closing = { _, _ in }                          // 关不掉，也没有回音；再开也没有回音
    stuck.device.opening = { _, _ in }
    stuck.link.reopen()
    await wait { stuck.ready == 2 }

    let known = Plugged()                                       // “优先联机”出过画面，以后一直用它：平常的办法要先看完存储卡
    await wait { known.ready == 1 }
    known.link.worked()
    known.link.reopen(after: 2)
    await wait { known.ready == 2 }
    let fresh = Plugged()
    await wait { fresh.ready == 1 }
    fresh.link.reopen(after: 2)
    await wait { fresh.device.quick.count == 2 }
    return [("等旧会话关掉", !old && early), ("一直关不掉就接着用", stuck.ready == 2), ("管用的办法不换", known.device.quick == [tethered, tethered]), ("都没有管用过才换", fresh.device.quick == [tethered, false])]
}

await check("会话自己关了") {
    let plugged = Plugged(), device = plugged.device
    await wait { plugged.ready == 1 }
    plugged.link.device(device, didCloseSessionWithError: nil)          // 其实还开着：上一次会话迟到的通知
    let late = plugged.changes.last == "好了"
    device.isOpen = false
    plugged.link.device(device, didCloseSessionWithError: FakeCamera.Unplugged())
    plugged.link.device(device, didCloseSessionWithError: nil)          // 说两遍也只算一次
    let heard = plugged.changes.suffix(2) == ["好了", "会话自己关了"]
    plugged.link.reopen()
    plugged.link.device(device, didCloseSessionWithError: nil)          // 我们自己要关的
    await wait { plugged.ready == 2 }
    return [("迟到的不算", late), ("要重新打开", heard), ("我们自己关的不算", plugged.changes.filter { $0 == "会话自己关了" }.count == 1), ("又能用了", plugged.ready == 2)]
}

await check("认不出来的通知") {
    let plugged = Plugged(), known = FakeCamera.notice(Lumix.saved), odd = Data(known.dropFirst(4)) + Data(repeating: 7, count: 60)
    @MainActor func hear(_ block: Data) { plugged.link.cameraDevice(plugged.device, didReceivePTPEvent: block) }
    for block in [known, odd, Data()] { hear(block) }
    let heard = plugged.changes.filter { $0 == "通知" }.count, notes = plugged.said.notes.filter { $0.contains("认不出来") }
    for _ in 0..<500 { hear(odd) }                              // 一直来的话，不能把记录挤满
    return [("认得出的照常", heard == 1), ("认不出的记下长短和开头", notes.count == 2 && notes[0].contains("\(odd.count) 字节") && notes[0].contains("04 00 08 c1") && !notes[0].contains(odd.head(odd.count)) && notes[1].contains("0 字节")),
            ("不把记录挤满", plugged.said.notes.filter { $0.contains("认不出来") }.count < 50)]
}

await check("许可") {
    let device = FakeDevice()
    device.opening = { device, done in Plugged.after(3) { device.isOpen = true; done(nil) } }
    let plugged = Plugged(device), no = "问题：没有控制相机"
    plugged.link.permitted(false)                               // 相机先插上了，用户才回答“不允许”
    await Plugged.pause(6)
    let refused = plugged.changes.last == no && plugged.ready == 0
    plugged.link.reopen()
    await Plugged.pause(6)
    let still = plugged.changes.last == no && device.quick.count == 1
    plugged.unplug(device)
    plugged.see(device)
    let told = plugged.changes.suffix(2) == ["没了", no]
    plugged.link.permitted(true)
    plugged.see(device)
    await wait { plugged.ready == 1 }

    let early = FakeDevice()                                    // 用户还没回答时开的那次不算数，允许以后要重开
    early.opening = { device, done in if device.quick.count > 1 { device.isOpen = true; done(nil) } }
    let waiting = Plugged(early)
    waiting.link.permitted(true)
    await wait { waiting.ready == 1 }
    return [("不允许就停下", refused), ("重连也不行", still), ("再插要说明原因", told), ("允许了就能用", plugged.ready == 1), ("允许以后马上重开", early.quick == [tethered, tethered])]
}

await check("别的设备") {
    let card = FakeDevice(), phone = FakeDevice(), camera = FakeDevice()
    (card.title, card.kind) = ("LUMIX", ICDeviceTransport.transportTypeMassStorage.rawValue)
    (phone.title, phone.kind) = ("手机", ICDeviceTransport.transportTypeMassStorage.rawValue)
    let plugged = Plugged(phone)
    let ignored = plugged.changes.isEmpty
    plugged.see(card)
    let warned = plugged.changes == ["问题：只看见一张存"] && card.quick.isEmpty
    plugged.see(camera)
    await wait { plugged.ready == 1 }
    let n = plugged.changes.count
    plugged.unplug(card)
    let kept = plugged.changes.count == n
    plugged.unplug(camera)
    return [("不认识的不管", ignored), ("存储卡要说明", warned), ("相机照样能用", plugged.ready == 1), ("拔掉卡不影响相机", kept), ("拔掉相机", plugged.changes.last == "没了")]
}

await check("从插上线到出画面") {
    let camera = pictured(), device = FakeDevice(camera), monitor = Monitor(second: brisk), link = monitor.connect(), browser = ICDeviceBrowser()
    link.deviceBrowser(browser, didAdd: device, moreComing: false)
    await wait { monitor.stage == .live && camera.size.width == 1024 }
    let live = monitor.stage == .live && monitor.camera == "DC-S5" && camera.size.width == 1024
    monitor.toggleRecording()
    await wait { monitor.recordingSince != nil }
    let recording = camera.recording, since = monitor.recordingSince
    link.cameraDevice(device, didReceivePTPEvent: FakeCamera.notice(Lumix.needsReply))
    await wait { !camera.acknowledged.isEmpty }

    device.isOpen = false                                       // 录着的时候会话自己关了：停在最后一帧，自己接上，录像的时间接着算
    link.device(device, didCloseSessionWithError: nil)
    let closed = monitor.failures == 1 && monitor.stage == .live
    await wait { monitor.failures == 0 && device.quick.count == 2 }
    try await Task.sleep(for: .milliseconds(50))
    let healed = monitor.stage == .live && device.quick == [tethered, tethered] && monitor.recordingSince == since

    monitor.setActive(false)                                    // 去了后台，系统暂停通信：回来以后，等系统恢复了再发命令
    await wait { !camera.open }
    link.suspend(true)
    let n = camera.log.count
    monitor.setActive(true)
    try await Task.sleep(for: .milliseconds(50))
    let held = camera.log.count == n
    link.suspend(false)
    await wait { camera.live }
    let resumed = camera.live
    link.deviceBrowser(browser, didRemove: device, moreGoing: false)
    await wait { monitor.stage == .waiting }

    let odd = pictured(), strange = FakeDevice(odd), other = Monitor(second: brisk), way = other.connect()
    strange.busyWhenQuick = true                                // “优先联机”反而用不了：试两次，换平常的办法
    way.deviceBrowser(browser, didAdd: strange, moreComing: false)
    await wait { other.stage == .live }
    let fallback = other.stage == .live && strange.quick == (tethered ? [true, true, false] : [false])
    way.deviceBrowser(browser, didRemove: strange, moreGoing: false)
    return [("有画面", live), ("录像", recording), ("通知要回一声", camera.acknowledged == [0xAA]), ("一次只有一条命令", !camera.tooMany && !odd.tooMany), ("会话自己关了", closed), ("自己接上", healed),
            ("系统恢复了才发命令", held && resumed), ("拔线", monitor.stage == .waiting), ("换一种办法打开", fallback)]
}

print(failures == 0 ? "全部通过" : "\(failures) 项失败")
exit(failures == 0 ? 0 : 1)
