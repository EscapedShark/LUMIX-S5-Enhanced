import Combine
import Foundation
import ImageCaptureCore
import ImageIO
import SwiftUI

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

/// 画一张图，每个点是什么颜色，从左上角算起。颜色写成 0xRRGGBB。
func drawn(_ width: Int = 16, _ height: Int = 9, _ space: CFString = CGColorSpace.sRGB, _ color: (Int, Int) -> UInt32) -> CGImage {
    let page = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 4 * width, space: CGColorSpace(name: space)!, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
    let dots = page.data!.assumingMemoryBound(to: UInt32.self)
    for y in 0..<height { for x in 0..<width { dots[y * width + x] = UInt32(bigEndian: color(x, y) << 8) } }
    return page.makeImage()!
}
/// 一片灰。
func flat(_ level: UInt32) -> CGImage { drawn { _, _ in level * 0x010101 } }
/// 读回来，写法和 drawn 一样；最高的一个字节是透明度。
func dots(_ image: CGImage) -> [UInt32] {
    let page = CGContext(data: nil, width: image.width, height: image.height, bitsPerComponent: 8, bytesPerRow: 4 * image.width, space: image.colorSpace!, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
    page.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
    let data = page.data!.assumingMemoryBound(to: UInt32.self)
    return (0..<image.width * image.height).map { let c = UInt32(bigEndian: data[$0]); return c >> 8 | c << 24 }
}
func jpeg(_ image: CGImage) -> Data {
    let out = NSMutableData(), file = CGImageDestinationCreateWithData(out, "public.jpeg" as CFString, 1, nil)!
    CGImageDestinationAddImage(file, image, [kCGImageDestinationLossyCompressionQuality: 1] as CFDictionary)
    CGImageDestinationFinalize(file)
    return out as Data
}
func opened(_ jpeg: Data) -> CGImage { CGImageSourceCreateImageAtIndex(CGImageSourceCreateWithData(jpeg as CFData, nil)!, 0, nil)! }

/// 一张能解开的 JPEG，16×9。
let tiny = jpeg(flat(0))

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
/// 是第几帧。
@Sendable func number(_ picture: Data) -> Int { Int(String(decoding: picture, as: UTF8.self).split(separator: " ")[0].filter(\.isNumber))! }

/// 数几个数，哪个线程都能来加。
final class Counts: @unchecked Sendable {
    private let lock = NSLock()
    private var _all: [Int] = []
    var all: [Int] { lock.withLock { _all } }
    func add(_ x: Int) { lock.withLock { _all.append(x) } }
}

/// 记录里“这一阵取得快不快”的那一行。没有这一行，就全是零。
struct Tally {
    let rate, fetch, show, late, empty: Double, hold: String

    init(_ notes: [String], last: Bool = false) {
        let lines = notes.filter { $0.contains("这一阵") }, said = ((last ? lines.last : lines.first) ?? "").split(separator: "。").map(String.init)
        let numbers = (said.first ?? "").split { !$0.isNumber && $0 != "." }.compactMap { Double($0) }
        (rate, fetch, show, late, empty) = numbers.count == 5 ? (numbers[0], numbers[1], numbers[2], numbers[3], numbers[4]) : (0, 0, 0, 0, 0)
        hold = said.last ?? ""
    }
}

/// 跑到 done 成立，然后取消。返回看到的东西和抛出的错误。
@MainActor func run(_ camera: FakeCamera, pace: LiveSession.Pace = fast, areaBefore: UInt16? = nil, readable: @escaping @Sendable (Data) -> Int? = width, line: Int = #line, _ script: (LiveSession, Seen) async -> Void = { _, _ in }, until done: @escaping (Seen) -> Bool) async -> (Seen, (any Error)?) {
    let seen = Seen(), session = LiveSession(port: camera, pace: pace, note: { seen.add($0) })
    session.follow(nil, areaBefore: areaBefore)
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
        case "record": session?.ask(.record(true))
        case "stop": session?.ask(.record(false))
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
    // 问两次有一次没有画面，所以没有画面的次数和取到的一样多。取一帧至少 3 毫秒，解开至少 2 毫秒，都不会比隔多久来一帧还久
    let tally = Tally(seen.notes), got = tally.rate * pace.tally + tally.late
    let right = abs(got - tally.empty) <= max(3, tally.empty / 5) && tally.empty > 10 && tally.fetch >= 3 && tally.show >= 2 && max(tally.fetch, tally.show) <= 1000 / tally.rate
    return [("照样有画面", seen.pictures.count >= 20 && error == nil), ("不当成出错", !seen.notes.contains { $0.contains("没有取到") }), ("没有重新开始", camera.count(0x9412, 0x0D00_0010) == 1), ("记下取得快不快", right), ("记下相机怎么拿着", tally.hold == "相机的朝向 0、3，左右倾斜 -90 到 0 度")]
}

/// 解画面的那一头的一道门：关上以后，来解的那一帧就停在门口，开了才往下走。忘了开，5 秒以后也会自己走。
final class Gate: @unchecked Sendable {
    private let lock = NSLock()
    private var _shut = false, _waiting = false
    var shut: Bool { get { lock.withLock { _shut } } set { lock.withLock { _shut = newValue } } }
    var waiting: Bool { get { lock.withLock { _waiting } } set { lock.withLock { _waiting = newValue } } }

    func pass() {
        let limit = Date() + 5
        while shut, Date() < limit {
            waiting = true
            usleep(1000)
        }
        waiting = false
    }
}

await check("一边解一边取") {
    let even = FakeCamera(), behind = FakeCamera()
    even.slow = [0x9706: .milliseconds(20)]                     // 取一帧 20 毫秒，解一帧 15 毫秒：先解完再取的话，两个时间加起来正好是隔多久来一帧，不会更久
    let (a, e1) = await run(even, readable: { usleep(15_000); return width($0) }) { $0.pictures.count >= 25 }
    let both = Tally(a.notes, last: true)
    behind.slow = [0x9706: .milliseconds(4)]                    // 解一帧的工夫够取好几帧：只解最新的
    let lags = Counts()
    let (b, e2) = await run(behind, pace: LiveSession.Pace(second: 0.2), readable: { lags.add(behind.frames - number($0)); usleep(30_000); return width($0) }) { $0.pictures.count >= 15 }       // 从头到尾只记一行，才对得上总数
    let slow = Tally(b.notes, last: true), order = b.pictures.map(number)
    return [("取和解重叠着", e1 == nil && both.fetch >= 20 && both.show >= 15 && (both.fetch + both.show) * both.rate / 1000 > 1.25), ("线上一次只有一条命令", !even.tooMany && !behind.tooMany),
            ("解不过来，也不会越来越晚", e2 == nil && lags.all.max()! < 20 && order == order.sorted()), ("一共取到多少，对得上", abs(Double(b.pictures.count) + slow.late - Double(behind.frames)) <= 2 && slow.late > 30), ("两个时间不混在一起", slow.show >= 30 && slow.fetch < slow.show / 2)]
}

await check("点的操作不等画面解完") {
    let camera = FakeCamera(), gate = Gate()
    camera.delay = .milliseconds(1)
    var still = false
    let (seen, error) = await run(camera, readable: { gate.pass(); return width($0) }, { session, seen in
        await wait { seen.pictures.count >= 3 }
        gate.shut = true
        await wait { gate.waiting }
        session.ask(.focus); session.ask(.record(true))
        await wait { camera.focused == 1 && seen.news.contains(.recording(true)) }
        still = gate.waiting
        gate.shut = false
    }) { _ in true }
    return [("一帧还没有解完，已经做好了", error == nil && still && camera.focused == 1 && camera.recording), ("没有报错", !seen.failed), ("一次只有一条命令", !camera.tooMany)]
}

await check("手机忙不过来，不算没有画面") {
    let camera = FakeCamera(), gate = Gate()
    (camera.delay, camera.busyEvery) = (.milliseconds(1), 2)    // 相机不时说还没有新的
    var newest = false
    let (seen, _) = await run(camera, readable: { gate.pass(); return width($0) }, { _, seen in
        await wait { seen.pictures.count >= 3 }
        gate.shut = true
        await wait { gate.waiting }
        try? await Task.sleep(for: .seconds(4 * fast.restart))
        let n = seen.pictures.count, frames = camera.frames
        gate.shut = false
        await wait { seen.pictures.count > n + 3 }
        newest = number(seen.pictures[n]) >= frames - 3         // 接着解的是最新的，不是最早压着的那一帧
    }) { _ in true }
    let spoiled = FakeCamera(), later = Counts()                // 看过几帧以后，都解不开了
    spoiled.delay = .milliseconds(1)
    let (rubbish, _) = await run(spoiled, readable: { later.add(1); usleep(3000); return later.all.count > 5 ? nil : width($0) }) { _ in spoiled.count(0x9412, 0x0D00_0010) >= 2 }
    return [("没有重新打开取景", camera.count(0x9412, 0x0D00_0010) == 1 && !seen.notes.contains { $0.contains("秒没有画面") }), ("接着解最新的", newest), ("解不开的才算", rubbish.notes.contains { $0.contains("秒没有画面") && $0.contains("解不开") })]
}

await check("停下来以后没有迟到的画面") {
    @MainActor func stop(_ camera: FakeCamera, _ how: (Task<(any Error)?, Never>) -> Void) async -> (waited: Bool, quiet: Bool, error: (any Error)?) {
        let seen = Seen(), gate = Gate(), session = LiveSession(port: camera, pace: fast)
        camera.delay = .milliseconds(1)
        let work = Task { () -> (any Error)? in
            defer { seen.over = true }
            do { try await session.run(news: { _ in }, picture: { gate.pass(); seen.add($0.jpeg); return width($0.jpeg) }); return nil } catch { return error }
        }
        await wait { seen.pictures.count >= 3 }
        gate.shut = true
        await wait { gate.waiting }
        let n = camera.frames
        await wait { camera.frames > n + 5 }                    // 后面又压了一帧
        how(work)
        try? await Task.sleep(for: .seconds(2 * fast.broken))   // 连线一直出错，过这么久才算断了
        let waited = !seen.over, before = seen.pictures.count   // 手上的那一帧还没有解完，就还没有出来
        gate.shut = false
        let error = await work.value, after = seen.pictures.count
        try? await Task.sleep(for: .milliseconds(30))
        return (waited, after == before + 1 && seen.pictures.count == after, error)
    }
    let gone = FakeCamera(), left = await stop(FakeCamera()) { $0.cancel() }, broken = await stop(gone) { _ in gone.dead = true }
    return [("取消：等手上那一帧做完才出来", left.waited && left.error == nil), ("以后再也没有", left.quiet), ("断线也一样", broken.waited && broken.quiet && broken.error is FakeCamera.Unplugged)]
}

await check("半路没有画面了") {
    let stuck = FakeCamera()                                    // 卡着一帧：要先关一次再开
    let (_, a) = await run(stuck, { _, seen in
        await wait { seen.pictures.count >= 3 }
        stuck.stalled = true
        await wait { !stuck.stalled }
        let n = seen.pictures.count
        await wait { seen.pictures.count > n + 3 }              // 画面真的回来了再走，不然会停在重新打开的半路上
    }) { _ in true }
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

    let stern = FakeCamera()                                    // 每次都有回答，就是不肯给：一样要重新打开，记下它答的是什么
    let (told, e) = await run(stern, readable: { usleep(2000); return width($0) }, { _, seen in
        await wait { seen.pictures.count >= 3 }
        stern.deaf = [0x9706]
        await wait { stern.count(0x9412, 0x0D00_0010) >= 2 }
        stern.deaf = []
        let n = seen.pictures.count
        await wait { seen.pictures.count > n + 3 }
    }) { _ in true }

    let never = FakeCamera(), began = Date()                    // 一直没有：接着等，越等越久才重开一次
    never.inMenu = true
    let (quiet, c) = await run(never) { $0.last > 1 }
    let waited = Date().timeIntervalSince(began), opened = never.count(0x9412, 0x0D00_0010)
    let broken = FakeCamera(), (rubbish, d) = await run(broken, readable: { _ in nil }) { $0.notes.contains { $0.contains("解不开") } && broken.count(0x9412, 0x0D00_0011) > 0 }    // 先记下来，才去关
    return [("先关再开就好了", a == nil && live == [0x0001_0001, 0x0D00_0010, 0x0D00_0011, 0x0001_0001, 0x0D00_0010, 0x0D00_0011]), ("退出菜单就好了", b == nil),
            ("不肯给，也重新打开", e == nil && told.notes.contains { $0.contains("秒没有画面") && $0.contains("相机答 0x2005") }),
            ("不算断", c == nil && waited >= 1), ("重开得越来越少", (3...5).contains(opened)), ("记下原因", quiet.notes.contains { $0.contains("相机说还没有画面") }),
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

/// 问过几次在不在录。
func looks(_ camera: FakeCamera) -> Int { camera.count(0x9414, 0x1200_0013) }

let unseen = LiveSession.News.failed(.record(true), "没有看到相机录起来，看一眼它的屏幕")

await check("问状态时相机正忙") {
    let camera = FakeCamera()
    camera.busyState = .max
    let (seen, error) = await run(camera, { _, _ in await wait { looks(camera) >= 3 }; camera.recording = true; camera.busyState = 0 }) { $0.news.contains(.rolling) }
    let starting = FakeCamera()                                 // 刚按了开始，相机还没有改口，那一阵问得勤，都不肯说：以后照样问，问到没有录起来为止
    starting.lag = 60
    let (after, _) = await run(starting, pace: LiveSession.Pace(second: 0.5), { session, seen in
        await wait { !seen.pictures.isEmpty }
        session.ask(.record(true))
        await wait { seen.news.last == .recording(true) }
        starting.deaf = [0x9414]
        let n = looks(starting)
        await wait { looks(starting) > n + 6 }
        starting.deaf = []
    }) { $0.news.last == unseen }
    return [("过一会儿再问", error == nil && seen.news.contains(.rolling)), ("刚按过录像时不肯说，不算", after.news == [.recording(false), .recording(true), .recording(false), unseen])]
}

await check("录像状态不只是和否") {
    /// 相机先照平常的答，再有一阵都答 status，然后又照平常的。返回说过什么。
    func told(_ recording: Bool, _ status: UInt16) async -> [LiveSession.News] {
        let camera = FakeCamera()
        camera.recording = recording
        let (seen, _) = await run(camera, { _, _ in
            for now in [nil, status, nil] {
                camera.status = now
                let n = looks(camera)
                await wait { looks(camera) >= n + 3 }
            }
        }) { _ in true }
        return seen.news
    }
    var wrong: [UInt16] = []                                    // 回放、降噪、菜单：都不是在录
    for status: UInt16 in [0, 2, 3, 4, 5, 9] where await told(false, status) != [.recording(false)] { wrong.append(status) }
    let slider = await told(true, 3), known = await told(true, 1), ended = await told(true, 4)

    let shot = FakeCamera()                                     // 按了快门，先对焦再拍，这一阵答的是 3：照片存好了照样说
    let (f, _) = await run(shot, { session, seen in
        await wait { !seen.pictures.isEmpty }
        session.ask(.shoot)
        await wait { shot.shots == 1 }
        for now: UInt16? in [3, nil] {
            shot.status = now
            let n = looks(shot)
            await wait { looks(shot) >= n + 3 }
        }
        session.ask(.notice(saved))
    }) { $0.news.contains(.shot) }

    let camera = pictured(), monitor = await Monitor.live(camera, 0.1)  // 界面上：菜单开着、在回放，不说在录，也按得了快门
    var red = false
    for status: UInt16 in [3, 4] {
        camera.status = status
        let n = looks(camera)
        await wait { red = red || monitor.recording; return looks(camera) >= n + 3 }
    }
    monitor.shoot()
    await wait { camera.shots == 1 }
    monitor.gone()
    return [("没有在录的，都不说在录：\(wrong)", wrong.isEmpty), ("录着时调感光度，还在录", slider == [.rolling] && known == [.rolling]),
            ("回放就是停了", ended == [.rolling, .recording(false), .recording(true)]), ("拍照的时候也不是在录", f.news == [.recording(false), .shot]),
            ("界面上也一样", !red && camera.shots == 1)]
}

await check("看不出在不在录") {
    func isLook(_ command: PTPCommand) -> Bool { command.code == 0x9414 && command.parameters.first == 0x1200_0013 }
    let menu = FakeCamera(), slider = FakeCamera(), covered = FakeCamera(), later = FakeCamera(), doubt = FakeCamera()
    var quiet = false
    menu.status = 3                                             // 接上时相机就开着菜单：不知道就不说，照样取画面，退出来就知道了
    let (a, _) = await run(menu, { _, seen in
        await wait { looks(menu) >= 4 && seen.pictures.count > 3 }
        quiet = seen.news.isEmpty
        menu.status = nil
    }) { !$0.news.isEmpty }

    slider.recording = true                                     // 录着时滑条开着，按停止：马上就停，不等看清楚。停了以后还是没有在录
    let (b, _) = await run(slider, { session, seen in
        await wait { seen.news == [.rolling] }
        slider.status = 3
        let n = looks(slider)
        await wait { looks(slider) >= n + 2 }
        session.ask(.record(false))
        await wait { !slider.recording }
        try? await Task.sleep(for: .seconds(3 * quick))
        slider.status = nil
        let m = looks(slider)
        await wait { looks(slider) >= m + 2 }
    }) { _ in true }
    let asked = slider.log.prefix { $0.code != 0x940C }.reversed().prefix(while: isLook).count

    covered.status = 3                                          // 菜单一直开着，相机答应了开始，其实没有录：过一会儿就不说在录了，只说一次。后来看见在录，不知道从什么时候起
    let (c, _) = await run(covered, { session, seen in
        await wait { looks(covered) >= 2 }
        session.ask(.record(true))
        await wait { covered.recording }
        covered.recording = false
        await wait { seen.failed }
        let n = looks(covered)
        await wait { looks(covered) >= n + 3 }
        covered.recording = true
        covered.status = nil
    }) { $0.news.last == .rolling }

    let (d, _) = await run(later, { session, seen in            // 见过它在录，后来才打开滑条：过多久都还在录
        await wait { !seen.pictures.isEmpty }
        session.ask(.record(true))
        await wait { later.log.drop { $0.code != 0x940C }.filter(isLook).count >= 2 }
        later.status = 3
        let n = looks(later)
        await wait { looks(later) >= n + 5 }
    }) { _ in true }

    let (e, _) = await run(doubt, { session, seen in            // 开始没有等到回音，相机其实录起来了，又看不出来，这时要停：照样停
        await wait { !seen.pictures.isEmpty }
        doubt.status = 3
        doubt.mute = [0x940C]
        session.ask(.record(true))
        await wait { seen.failed }
        doubt.mute = []
        session.ask(.record(false))
    }) { _ in !doubt.recording && recordStops(doubt) > 0 }

    let under = FakeCamera(), perhaps = LiveSession.News.failed(.record(true), "开始录像没有成功，也可能已经在录了，看一眼相机的屏幕")
    under.status = 3                                            // 滑条先开着，再按开始：录是录了，可是看不出来。再按一次，相机不肯，不能说成一定没有录
    let (f, _) = await run(under, { session, seen in
        for said in [unseen, perhaps] {
            session.ask(.record(true))
            await wait { seen.news.last == said }
        }
        under.status = nil
    }) { $0.news.last == .rolling }

    let sudden = FakeCamera()                                   // 刚知道没有在录，机身上就开始了，又给盖住：这时按开始，相机不肯，也一样不能说死
    let (g, _) = await run(sudden, pace: LiveSession.Pace(second: 0.5), { session, seen in
        await wait { seen.news == [.recording(false)] }
        sudden.recording = true
        sudden.status = 3
        session.ask(.record(true))
    }) { $0.failed }

    let late = FakeCamera(), slow = LiveSession.Pace(second: 0.5)       // 按了开始，过了那一阵还没有再问，就按停止：停得下来，就不说没有录起来
    late.status = 3
    let (h, _) = await run(late, pace: slow, { session, seen in
        await wait { !seen.pictures.isEmpty }
        session.ask(.record(true))
        await wait { seen.news.last == .recording(true) }
        try? await Task.sleep(for: .seconds(slow.settle + 0.25 * slow.state))
        session.ask(.record(false))
    }) { $0.news.last == .recording(false) }

    let camera = pictured(), monitor = await Monitor.live(camera, 0.2)  // 界面上：红框收起来，说一声，还能再按
    camera.status = 3
    monitor.toggleRecording()
    await wait { monitor.recording && camera.recording }
    camera.recording = false
    await wait { monitor.message != nil }
    let honest = monitor.message == "没有看到相机录起来，看一眼它的屏幕" && !monitor.recording && monitor.recordingSince == nil && !monitor.switching
    monitor.gone()
    return [("刚接上时不知道就不说", quiet && a.news == [.recording(false)]),
            ("停止不用等", asked == 1 && recordStops(slider) == 1 && b.news == [.rolling, .recording(false)]),
            ("没有看到它录起来，就不说在录", c.news == [.recording(true), .recording(false), unseen, .rolling] && recordStarts(covered) == 1),
            ("见过在录就还在录", d.news == [.recording(false), .recording(true)]),
            ("说不定在录，就照停", recordStarts(doubt) == 1 && e.news.last == .recording(false)),
            ("再按时相机不肯，说也可能在录", under.recording && f.news == [.recording(true), .recording(false), unseen, perhaps, .rolling]),
            ("机身上刚开始录，也这样说", g.news == [.recording(false), perhaps] && recordStarts(sudden) == 1),
            ("停得下来，就不说没有录起来", !late.recording && h.news == [.recording(true), .recording(false)] && recordStops(late) == 1), ("界面上也一样", honest)]
}

await check("录像没有成功") {
    let refused = FakeCamera(), quiet = FakeCamera(), shaky = FakeCamera(), no = LiveSession.News.failed(.record(true), "开始录像没有成功")
    refused.deaf = [0x940C]
    quiet.lag = 60                                              // 相机答应了，可是一直说没有在录（例如卡满了）：过一会儿要改回来，再说一声
    let (a, _) = await run(refused, { session, seen in await wait { !seen.pictures.isEmpty }; session.ask(.record(true)) }) { $0.news.contains(no) }
    let back: [LiveSession.News] = [.recording(true), .recording(false), unseen]
    let (b, _) = await run(quiet, { session, seen in await wait { !seen.pictures.isEmpty }; session.ask(.record(true)) }) { $0.news.suffix(3) == back }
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
    let stuck = FakeCamera()                                    // 答应了停，过了很久还说在录：说在录，但不是刚开始的
    let (d, _) = await run(stuck, { session, seen in
        await wait { !seen.pictures.isEmpty }
        session.ask(.record(true))
        await wait { stuck.recording }
        try? await Task.sleep(for: .milliseconds(450))
        stuck.lag = 0.4
        session.ask(.record(false))
    }) { $0.news.count == 5 }
    return [("告诉用户", a.news.contains(no) && !a.news.contains(.recording(true))), ("改回没有录", b.news.suffix(3) == back), ("排着的不丢", c == nil && shaky.recording),
            ("停不下来，不当成又开始了", d.news == [.recording(false), .recording(true), .recording(false), .rolling, .recording(false)])]
}

/// 发过几次“开始录像”“停止录像”。
func recordStarts(_ camera: FakeCamera) -> Int { camera.count(0x940C, 0x0700_0011) }
func recordStops(_ camera: FakeCamera) -> Int { camera.count(0x940C, 0x0700_0012) }

await check("录像键不多按，也不少按") {
    let second = 0.2, calm = LiveSession.Pace(second: second)   // 隔 0.2 秒才看一次在不在录，所以下面这些事发生时它都还不知道
    let lost = FakeCamera(), begun = FakeCamera(), ended = FakeCamera(), hasty = FakeCamera()
    lost.lag = 1.5 * second                                     // 开始了，回音却丢了。用户又按一次：再发的话，就把刚开始的录像停掉了
    let (a, _) = await run(lost, pace: calm, { session, seen in
        await wait { !seen.pictures.isEmpty }
        lost.mute = [0x940C]
        session.ask(.record(true))
        await wait { seen.failed }
        lost.mute = []
        session.ask(.record(true))
    }) { $0.news.last == .recording(true) }
    let (b, _) = await run(begun, pace: calm, { session, seen in        // 机身上刚按了开始，手机上也按
        await wait { !seen.news.isEmpty }
        begun.recording = true
        session.ask(.record(true))
    }) { $0.news.contains(.recording(true)) }
    ended.recording = true
    let (c, _) = await run(ended, pace: calm, { session, seen in        // 机身上刚停了，手机上也按停止
        await wait { !seen.news.isEmpty }
        ended.recording = false
        session.ask(.record(false))
    }) { $0.news.contains(.recording(false)) }
    hasty.lag = 1.5 * second                                    // 按了开始马上按停止：还没有录起来，相机不理，等一下再停
    let (d, _) = await run(hasty, pace: calm, { session, seen in
        await wait { !seen.pictures.isEmpty }
        session.ask(.record(true)); session.ask(.record(false))
    }) { $0.news.suffix(2) == [.recording(true), .recording(false)] }
    return [("回音丢了，不发第二次", lost.recording && recordStarts(lost) == 1 && a.news.contains(.failed(.record(true), "开始录像没有成功"))), ("已经在录，就不用再开始", !b.failed && begun.recording && recordStarts(begun) == 0),
            ("已经停了，就不用再停", !c.failed && !ended.recording && recordStops(ended) + recordStarts(ended) == 0), ("马上又停，也停得下来", !d.failed && !hasty.recording && recordStarts(hasty) == 1 && recordStops(hasty) > 1)]
}

let area: UInt32 = 0x0200_0072, mode: UInt32 = 0x0200_0071, dial: UInt32 = 0x0200_0082, compensation: UInt32 = 0x0200_0062

await check("开始录像没有等到回音") {
    let second = 0.2, calm = LiveSession.Pace(second: second), no = LiveSession.News.failed(.record(true), "开始录像没有成功")
    /// 有了画面就按开始，没有等到回音：done 为真是相机照做了，为假是根本没有收到。
    @MainActor func press(_ camera: FakeCamera, _ session: LiveSession, _ seen: Seen, done: Bool) async {
        await wait { !seen.pictures.isEmpty }
        if done { camera.mute = [0x940C] } else { camera.failing = [0x940C] }
        session.ask(.record(true))
        await wait { seen.failed }
        (camera.mute, camera.failing) = ([], [])
    }
    let unsent = FakeCamera(), rolling = FakeCamera(), idle = FakeCamera(), leaving = FakeCamera()
    var frames = 0
    let (a, _) = await run(unsent, pace: calm, { session, seen in       // 没有收到，马上又按一次：要真的录起来才说在录。等的时候画面不停
        await press(unsent, session, seen, done: false)
        frames = seen.pictures.count
        session.ask(.record(true))
        await wait { unsent.recording }
        frames = seen.pictures.count - frames
    }) { $0.news.last == .recording(true) }
    rolling.lag = second                                        // 已经在录了，相机还没有改口，这时按了快门
    let (b, _) = await run(rolling, pace: calm, { session, seen in
        await press(rolling, session, seen, done: true)
        session.ask(.shoot)
    }) { $0.news.last == .failed(.shoot, "正在录像，没有拍照") }
    let (c, _) = await run(idle, pace: calm, { session, seen in         // 没有录起来，就照拍
        await press(idle, session, seen, done: false)
        session.ask(.shoot)
    }) { _ in idle.shots == 1 }
    leaving.lag = second                                        // 点过画面，这时走：看清楚在不在录，才还对焦区域
    _ = await run(leaving, pace: calm, { session, seen in
        session.ask(.focusAt(CGPoint(x: 0.5, y: 0.5)))
        await wait { !leaving.sharp.isEmpty }
        await press(leaving, session, seen, done: true)
    }) { _ in true }

    /// 界面上：按了开始，相机后来才答应，这当中断了又接上，界面没有听到。返回是不是一有画面就写着在录。
    @MainActor func known(_ camera: FakeCamera, _ monitor: Monitor, _ away: () -> Void) async -> Bool {
        (camera.slow, camera.lag) = ([0x940C: .milliseconds(60)], 5)
        monitor.toggleRecording()
        await wait { recordStarts(camera) == 1 }
        away()
        await wait { camera.count(0x9102) == 2 && camera.log.last?.code == 0x9706 }
        return monitor.recording && monitor.recordingSince == nil && !monitor.switching && !camera.tooMany
    }
    let left = pictured(), one = await Monitor.live(left, 3), lost = pictured(), two = await Monitor.live(lost, 3), pulled = pictured(), three = await Monitor.live(pulled, 3)
    let back = await known(left, one) { one.setActive(false); one.setActive(true) }, again = await known(pulled, three) { three.gone(); three.ready(pulled, "DC-S5") }
    lost.lag = 0.6                                              // 回音丢了
    lost.mute = [0x940C]
    two.toggleRecording()
    await wait { two.message == "开始录像没有成功" }
    let doubt = !two.recording && !two.switching                // 一改口就知道，不用等满两秒（这里是 6 秒）
    await wait { two.recording }
    let all = [one, two, three]
    all.forEach { $0.shoot() }
    let blocked = all.allSatisfy { $0.shooting == nil }
    all.forEach { $0.gone() }
    return [("没有收到，再按就再发", a.news == [.recording(false), no, .recording(true)] && recordStarts(unsent) == 2), ("等的时候画面不停", frames > 10),
            ("说不定在录，先不按快门", rolling.shots == 0 && b.news == [.recording(false), no, .recording(true), .failed(.shoot, "正在录像，没有拍照")]), ("没有录起来就照拍", c.news == [.recording(false), no]),
            ("看清楚了才还对焦区域", leaving.recording && leaving.settings[area] == 1), ("回来就写着在录", back), ("拔了又插上也一样", again), ("相机一改口就知道", doubt && two.recording), ("录着就不能拍照", blocked && left.shots + lost.shots + pulled.shots == 0)]
}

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
    let d = await press(empty) { $0.news.contains(.failed(.shoot, "相机里没有存储卡")) && $0.pictures.count > 30 }
    no.deaf = [0x9404]
    let e = await press(no) { $0.news.contains(.failed(.shoot, "相机现在不能拍照")) }
    mute.hidden = [dial]                                        // 拨盘在哪里不肯说，就当作能拍
    let f = await press(mute) { _ in mute.shots == 1 }
    let rolling = FakeCamera()                                  // 接上时已经在录，还在打开就按了：先看在不在录，所以不拍
    (rolling.recording, rolling.slow) = (true, [0x9102: .milliseconds(30)])
    let (g, _) = await run(rolling, { session, _ in session.ask(.shoot) }) { $0.failed }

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
            ("没有卡，说一声，不再按", empty.shots == 1 && shown(d) == 0), ("不能拍，说一声", e.failed), ("拨盘不肯说，照拍", !f.failed), ("已经在录就不拍", rolling.shots == 0 && g.news == [.rolling, .failed(.shoot, "正在录像，没有拍照")]), ("认得出录像的档位：" + wrong.joined(separator: "、"), wrong.isEmpty)]
}

await check("照片还没存好就录像") {
    let along = FakeCamera(), early = FakeCamera(), over = FakeCamera()
    let (a, _) = await run(along, { session, seen in
        await wait { !seen.pictures.isEmpty }
        session.ask(.shoot)
        await wait { along.shots == 1 }
        session.ask(.record(true))
        await wait { along.recording }
        session.ask(.notice(saved))
    }) { $0.news.contains(.shot) }
    early.busyState = 1
    let (b, _) = await run(early, { session, seen in            // 刚接上，头一帧还没有来，也还不知道在不在录。接着在机身上按了录像
        session.ask(.shoot)
        await wait { early.shots == 1 && seen.news.contains(.recording(false)) && seen.pictures.count > 3 }
        early.recording = true
        await wait { seen.news.contains(.recording(true)) }
        session.ask(.notice(saved))
    }) { $0.news.contains(.shot) }
    let (c, _) = await run(over, pace: LiveSession.Pace(second: 2), { session, seen in      // 没有拍成。录像开始没多久，在机身上刚停，这个文件是录像
        await wait { !seen.pictures.isEmpty }
        session.ask(.shoot)
        await wait { over.shots == 1 }
        session.ask(.record(true))
        await wait { over.log.drop { $0.code != 0x940C }.drop { $0.parameters.first != 0x1200_0013 }.count > 1 }        // 相机说过在录了，以后就都照它说的，不用等满两秒（这里是 4 秒）
        over.recording = false
        session.ask(.notice(saved)); session.ask(.focus)
    }) { _ in over.focused == 1 }

    let camera = pictured(), monitor = await Monitor.live(camera, 0.2), said = Said(monitor), slow = "还没有说拍好了"
    monitor.shoot()
    await wait { camera.shots == 1 }
    monitor.toggleRecording()
    await wait { monitor.recording }
    let pending = monitor.shooting != nil
    monitor.hear(saved)
    await wait { monitor.message == "拍好了" }
    let done = pending && monitor.shooting == nil && monitor.recording
    monitor.toggleRecording()
    await wait { !monitor.recording }
    monitor.shoot()                                             // 又拍一张，录了一小段：停下以后，说不准存好的是哪一样
    await wait { camera.shots == 2 }
    monitor.toggleRecording()
    await wait { monitor.recording }
    monitor.toggleRecording()
    await wait { !monitor.recording }
    let unsure = monitor.shooting == nil
    try await Task.sleep(for: .seconds(4.5 * 0.2))
    monitor.gone()
    return [("录着也说拍好了", a.news.contains(.shot) && !a.failed), ("刚接上就按快门也一样", b.news.contains(.shot)), ("刚录完的文件不算照片", !c.news.contains(.shot)),
            ("界面上说拍好了", done && said.all.filter { $0 == "拍好了" }.count == 1), ("分不清时不乱说", unsure && !said.all.contains { $0.contains(slow) })]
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
    let manual = FakeCamera(), magnified = FakeCamera(), blind = FakeCamera(), stubborn = FakeCamera(), dull = FakeCamera(), tapped = at(0.5, 0.5), no = LiveSession.News.failed(tapped, "相机现在不能对焦在这里")
    manual.settings[mode] = 3
    magnified.magnified = true
    blind.hidden = [area]                                       // 不知道原来是什么区域，就不能动它
    stubborn.deaf = [0x9416]
    dull.deaf = [0x9405]
    func tap(_ camera: FakeCamera) async -> (Seen, (any Error)?) { await run(camera, { session, seen in await wait { !seen.pictures.isEmpty }; session.ask(tapped) }) { $0.failed && $0.pictures.count > 10 } }
    let (a, e1) = await tap(manual), (b, e2) = await tap(magnified), (c, e3) = await tap(blind), (d, e4) = await tap(stubborn), (e, e5) = await tap(dull)
    return [("连线不断", [e1, e2, e3, e4, e5].allSatisfy { $0 == nil }), ("手动对焦", a.news.contains(.failed(tapped, "相机在手动对焦，点画面不起作用")) && manual.count(0x9403) == 0), ("相机不肯换区域", b.news.contains(no) && magnified.count(0x9416) == 0 && magnified.settings[area] == 6),
            ("读不到区域就不动", c.news.contains(no) && blind.count(0x9403) == 0 && blind.points.isEmpty), ("框没放成就马上还", stubborn.settings[area] == 6 && d.news.suffix(3) == [.area(before: 6), .area(before: nil), no]),
            ("放好了没对焦，也说一声", e.news.suffix(2) == [.area(before: 6), .failed(tapped, "相机现在不能对焦")] && dull.points.count == 1)]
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

await check("看不出在不在录，就不还对焦区域") {
    /// 上一次借了还没有还，接上以后又走。sudden：先看到没有在录，机身上刚按了开始，就盖住了。deaf：走的时候连问都问不到。
    func leave(recording: Bool, status: UInt16?, sudden: Bool = false, deaf: Bool = false) async -> UInt16? {
        let camera = FakeCamera()
        camera.settings[area] = 1
        let now = { camera.recording = recording; camera.status = status }
        if !sudden { now() }
        _ = await run(camera, areaBefore: 6, { _, seen in
            if sudden { await wait { seen.news == [.recording(false)] } }
            now()
            await wait { looks(camera) >= 2 }
            if deaf { camera.deaf = [0x9414] }
        }) { $0.pictures.count > 3 }
        return camera.settings[area]
    }
    let rolling = await leave(recording: true, status: 3), idle = await leave(recording: false, status: 3), sudden = await leave(recording: true, status: 3, sudden: true)
    let playing = await leave(recording: false, status: 4), never = await leave(recording: true, status: 3, deaf: true)
    return [("录着，看不出来", rolling == 1), ("没有录，看不出来", idle == 1), ("刚录起来就看不出来了", sudden == 1), ("看得出没有在录，就还", playing == 6), ("一直不知道，走时又问不到", never == 1)]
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

await check("按了机身的录像键就离开") {
    /// 点过画面，机身上的录像变成这样，马上就走。隔半秒才看一次在不在录，走的时候还不知道。返回对焦区域还了没有。
    @MainActor func leave(_ camera: FakeCamera, was: Bool, now: Bool, _ then: () -> Void = {}) async -> Bool {
        camera.recording = was
        _ = await run(camera, pace: LiveSession.Pace(second: 0.5), { session, seen in
            await wait { !seen.pictures.isEmpty }
            session.ask(at(0.5, 0.5))
            await wait { !camera.sharp.isEmpty }
            camera.recording = now
            then()
        }) { _ in true }
        return camera.settings[area] == 6 && camera.spot == nil
    }
    let busy = FakeCamera(), deaf = FakeCamera(), mute = FakeCamera(), shy = FakeCamera()
    let began = await leave(FakeCamera(), was: false, now: true), ended = await leave(FakeCamera(), was: true, now: false)
    let later = await leave(busy, was: false, now: true) { busy.busyState = 2 }
    let still = await leave(deaf, was: false, now: false) { deaf.deaf = [0x9414] }, rolling = await leave(mute, was: true, now: true) { mute.deaf = [0x9414] }
    shy.deaf = [0x9414]                                         // 接连五次不肯说，平时就不问了。走之前还是要问
    _ = await run(shy, { session, seen in
        await wait { seen.notes.contains { $0.contains("平时不问了") } }
        session.ask(at(0.5, 0.5))
        await wait { !shy.sharp.isEmpty }
        shy.recording = true
        shy.deaf = []
    }) { _ in true }
    return [("刚开始录，不还", !began), ("刚停下来，就还", ended), ("相机正忙，等它说", !later), ("问不到，照上次知道的", still && !rolling), ("平时不问了，这时也问", shy.spot != nil)]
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
        await wait { seen.news.last == .failed(at(0.5, 0.5), "相机现在不能对焦在这里") }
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
            ("填满时，裁掉的要加回去", near(full.place(of: .zero), 0, 0.0899)), ("还没有画面", Fit(picture: .zero, room: room).place(of: .zero) == nil),
            ("Mac 上，点击不被这一层拦下", ScreenView.Host(frame: CGRect(origin: .zero, size: room)).hitTest(CGPoint(x: 9, y: 9)) == nil)]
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

await check("构图框和反挤压") {
    // 画面分成 4×3 格，一格一种颜色。照真的图层画出来，每一格都要正好在换算出来的那个地方。
    let picture = jpeg(drawn(160, 90) { x, y in UInt32(x / 40 * 70 + 30) << 16 | UInt32(y / 30 * 90 + 30) << 8 | 0x40 }), rooms = [CGSize(width: 233, height: 108), CGSize(width: 108, height: 233)]
    let camera = pictured(), monitor = await Monitor.live(camera), host = ScreenView.Host()
    camera.picture = { _, _, _ in picture }
    host.screen = monitor.screen
    host.wantsLayer = true
    host.layer!.addSublayer(monitor.screen.layer)
    var wrong: [String] = [], seen = 0, boxed = true
    for (held, aside) in [(Turn.level, Turn.level), (.right, .level), (.over, .level), (.left, .level), (.level, .right), (.right, .left)] {       // 后两种是手机倒竖着，界面躺着
        let turn = held + aside, size = turn.sideways ? CGSize(width: 90, height: 160) : CGSize(width: 160, height: 90)
        (camera.turn, monitor.aside) = (UInt16(held.rawValue), aside)
        await wait { monitor.turn == turn && monitor.size == size && monitor.lying == aside.sideways }
        for fill in [false, true] { for squeeze in Assist.squeezes { for room in rooms {
            host.frame.size = room
            host.layout()
            (monitor.assist.fill, monitor.assist.squeeze) = (fill, squeeze)
            let page = CGContext(data: nil, width: Int(room.width), height: Int(room.height), bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
            page.translateBy(x: 0, y: room.height)
            page.scaleBy(x: 1, y: -1)
            host.layer!.render(in: page)
            let shown = dots(page.makeImage()!), fit = monitor.fit(room)
            for i in 0..<4 { for j in 0..<3 {
                let place = CGPoint(x: (Double(i) + 0.5) / 4, y: (Double(j) + 0.5) / 3), at = fit.point(of: place)
                guard CGRect(origin: .zero, size: room).insetBy(dx: 1, dy: 1).contains(at) else { continue }         // 填满时裁掉了
                let c = shown[Int(at.y) * Int(room.width) + Int(at.x)], back = fit.place(of: at)!
                seen += 1
                if abs(Int(c >> 16 & 255) - i * 70 - 30) > 6 || abs(Int(c >> 8 & 255) - j * 90 - 30) > 6 || hypot(back.x - place.x, back.y - place.y) > 0.001 { wrong.append("\(held) \(aside) \(fill) \(squeeze) \(room.width) 第 \(i) 列第 \(j) 行") }
            } }
            for ratio in Assist.Ratio.allCases {                // 构图框：眼睛看到的宽高比对，在画面正中间，不出去，有一对边挨着画面的边
                let box = fit.box(ratio.value), frame = fit.frame, seen = aside.sideways ? box.height / box.width : box.width / box.height
                boxed = boxed && abs(seen - ratio.value) < 0.001 && hypot(box.midX - frame.midX, box.midY - frame.midY) < 0.001 && frame.insetBy(dx: -0.001, dy: -0.001).contains(box)
                    && (abs(box.width - frame.width) < 0.001 || abs(box.height - frame.height) < 0.001)
            }
        } } }
    }
    let last = monitor.fit(rooms[0])                            // 画面停住以后，手机怎么转，它都还是原来那个方向，框也不能变
    camera.inMenu = true
    await wait { monitor.paused != nil }
    monitor.aside = .level
    let steady = last.lying && monitor.fit(rooms[0]) == last
    (camera.inMenu, camera.turn, monitor.assist.squeeze) = (false, 0, 2)
    await wait { monitor.turn == .level && !monitor.lying }
    let level = monitor.shape == CGSize(width: 320, height: 90) && monitor.size == CGSize(width: 160, height: 90)
    monitor.aside = .right
    await wait { monitor.turn == .right }
    let upright = monitor.shape == CGSize(width: 90, height: 320)
    monitor.gone()
    return [(wrong.first ?? "", wrong.isEmpty), ("每一格都看过", seen > 1000), ("构图框", boxed), ("宽高比", Assist.Ratio.allCases.map { ($0.value * 100).rounded() } == [239, 185, 178, 133, 100, 80, 56]), ("停着的时候不变", steady), ("拉宽的是传感器的长边", level && upright)]
}

await check("伪色的分区") {
    // 黑、18% 灰、90% 白、灰上 4 档，照 tools/lut.py 的公式算的，单位 %
    func marks(_ scale: Scale, _ right: [Double]) -> Bool { zip([scale.level(0), scale.level(0.18), scale.level(0.9), scale.stops(4)], right).allSatisfy { abs($0 * 100 - $1) < 0.01 } }
    func gray(_ c: UInt32) -> Bool { c >> 16 & 255 == c >> 8 & 255 && c >> 8 & 255 == c & 255 }
    /// 从哪一级起换一种颜色。灰的算一种。
    func edges(_ scale: Scale) -> [Int] {
        let kinds = scale.table.map { let c = UInt32(bigEndian: $0) >> 8; return gray(c) ? 0 : c }
        return (1..<256).filter { kinds[$0] != kinds[$0 - 1] }
    }
    let all = [Scale.normal, .vlog, .stretched]
    let named = all.allSatisfy { scale in
        let zones = scale.zones, table = scale.table.map { UInt32(bigEndian: $0) >> 8 }
        func at(_ level: Double) -> String { zones.first { $0.color == table[Int((level * 255).rounded())] }?.name ?? "" }
        return [-6, -4.5, -2, 0, 1, 2].map { at(scale.stops($0)) } == ["欠曝", "很暗", "", "18% 灰", "肤色", ""] && at(1) == "过曝" && zones.count == 6 && Set(zones.map(\.color)).count == 6 && !zones.contains { gray($0.color) }
    }
    let plain = all.allSatisfy { scale in (0..<256).allSatisfy { level in let c = UInt32(bigEndian: scale.table[level]) >> 8; return !gray(c) || c == UInt32(level) * 0x010101 } }
    return [("V-Log 照编码的比例", marks(.vlog, [12.5, 42.33, 58.82, 70.95])), ("V-Log 拉满", marks(.stretched, [7.29, 42.13, 61.38, 75.55])), ("普通画面", abs(Scale.normal.level(0.18) - 0.409) < 0.0001 && Scale.normal.level(0) == 0 && abs(Scale.normal.level(1) - 1) < 0.0001),
            ("在哪里换颜色：V-Log", edges(.vlog) == [40, 48, 103, 114, 117, 135, 200, 218]), ("在哪里换颜色：V-Log 拉满", edges(.stretched) == [28, 38, 101, 115, 118, 139, 215, 236]), ("在哪里换颜色：普通", edges(.normal) == [7, 13, 92, 119, 127, 182, 243, 253]),
            ("颜色和名字对得上", named), ("别的地方是灰的，亮度不变", plain)]
}

await check("画面的亮度") {
    let colors: [UInt32] = [0xFF0000, 0x00FF00, 0x0000FF, 0xFFFFFF, 0x000000, 0x336699, 0xC08040], wanted = colors.map { UInt8((0.299 * Double($0 >> 16) + 0.587 * Double($0 >> 8 & 255) + 0.114 * Double($0 & 255)).rounded()) }
    func right(_ space: CFString) -> Bool { Luma(drawn(7, 2, space) { x, y in colors[(x + y) % 7] })!.points == (0..<14).map { wanted[($0 % 7 + $0 / 7) % 7] } }
    let steps = Luma(opened(jpeg(drawn(128, 16) { x, _ in UInt32(x / 8 * 17) * 0x010101 })))!
    let decoded = steps.points.indices.allSatisfy { abs(Int(steps.points[$0]) - $0 % 128 / 8 * 17) <= 1 }
    let ramp = Luma(drawn(256, 2) { x, _ in UInt32(x) * 0x010101 })!, painted = Scale.vlog.table.map { UInt32(bigEndian: $0) >> 8 | 0xFF00_0000 }
    let image = ramp.painted(.vlog)!
    return [("照 JPEG 自己的算法", right(CGColorSpace.sRGB)), ("别的色彩空间也不换算", right(CGColorSpace.displayP3)), ("解开的 JPEG", decoded), ("换成伪色", dots(image) == painted + painted && image.width == 256 && image.height == 2)]
}

await check("波形") {
    // 送来的画面：左边一半是 50，右边一半是 200；上面四分之一换成 120
    let picture = Luma(drawn(512, 64) { x, y in (y < 16 ? 120 : x < 256 ? 50 : 200) * 0x010101 })!
    /// 从左往右，每一段里有哪几级、各有多少个点。
    func columns(_ wave: Wave) -> [[Int: UInt32]] { (0..<256).map { i in Dictionary(uniqueKeysWithValues: (0..<256).compactMap { let n = wave.counts[i * 256 + $0]; return n > 0 ? ($0, n) : nil }) } }
    func made(_ wave: Wave, _ parts: [(Range<Int>, [Int: UInt32])]) -> Bool { let all = columns(wave); return parts.allSatisfy { part in part.0.allSatisfy { all[$0] == part.1 } } && wave.counts.reduce(0, +) == 512 * 64 && wave.tall == 128 }
    let level = Wave(picture, .level), over = Wave(picture, .over), right = Wave(picture, .right), left = Wave(picture, .left)
    // 竖过来以后，送来的上面到了右边（顺时针）或者左边（逆时针）；一行 512 个点，64 行铺成 256 列，四列里有一列有点
    func lying(_ wave: Wave, _ top: Range<Int>, _ rest: Range<Int>) -> Bool {
        let all = columns(wave), some = { (part: Range<Int>, what: [Int: UInt32]) in all[part].filter { !$0.isEmpty }.count == part.count / 4 && all[part].allSatisfy { $0.isEmpty || $0 == what } }
        return some(top, [120: 512]) && some(rest, [50: 256, 200: 256])
    }
    let image = level.image!, page = dots(image), clear = { (x: Int, y: Int) in page[y * 256 + x] == 0 }
    let few = dots(Wave(Luma(drawn(256, 64) { _, y in (y == 0 ? 120 : 50) * 0x010101 })!, .level).image!)       // 64 个点里只有一个是 120
    return [("平常", made(level, [(0..<128, [50: 96, 120: 32]), (128..<256, [200: 96, 120: 32])])), ("倒过来", made(over, [(0..<128, [200: 96, 120: 32]), (128..<256, [50: 96, 120: 32])])),
            ("顺时针", lying(right, 192..<256, 0..<192)), ("逆时针", lying(left, 0..<64, 64..<256)),
            ("画出来，亮的在上", image.width == 256 && image.height == 256 && !clear(10, 205) && clear(10, 55) && !clear(200, 55) && clear(200, 205) && !clear(10, 135) && !clear(200, 135)), ("点少的也看得见，点多的更亮", few[135 * 256] >> 24 > 100 && few[205 * 256] >> 24 > few[135 * 256] >> 24 + 50)]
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
    await wait { monitor.recording }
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
    await wait { other.recording }
    late.turn = 0
    let n = late.frames
    await wait { late.frames > n + 8 }
    let joined = other.turn == .left && other.size == tall

    let sudden = pictured(), third = await Monitor.live(sudden)
    func hold(_ until: () -> Bool) { for _ in 0..<2000 where !until() { usleep(1000) } }       // 主线程忙着：解好的一帧等着显示，后面取到的都压着
    usleep(20_000)
    sudden.turn = 1
    let m = sudden.frames
    hold { sudden.frames > m + 1 }
    third.toggleRecording()                                     // 转过来的头几帧还没有显示，就开始录了
    hold { sudden.recording }
    usleep(20_000)
    await wait { third.recording }
    let k = sudden.frames
    await wait { sudden.frames > k + 8 }
    let caught = third.turn == .right
    [monitor, other, third].forEach { $0.gone() }
    return [("平常", level), ("往一边竖", right), ("往另一边竖", left), ("朝着正下方时不变", steady), ("录着的时候不变", rolling), ("录完跟上", after), ("手机一起转", together), ("接上时已经在录", joined), ("刚转过来就开始录", caught)]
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
    static func live(_ camera: FakeCamera, _ second: Double = brisk) async -> Monitor {
        let monitor = Monitor(second: second)
        monitor.ready(camera, "DC-S5")
        await wait { monitor.stage == .live }
        return monitor
    }
}

/// 界面上说过的话，一句不漏。
@MainActor final class Said {
    private(set) var all: [String] = []
    private var watching: AnyCancellable?
    init(_ monitor: Monitor) { watching = monitor.$message.sink { [weak self] in if let text = $0 { self?.all.append(text) } } }
}

await check("界面的状态") {
    let camera = pictured(), before = Monitor().stage, monitor = await Monitor.live(camera)
    let live = monitor.stage == .live && monitor.size == CGSize(width: 16, height: 9) && monitor.camera == "DC-S5"
    monitor.toggleRecording()
    monitor.toggleRecording()                   // 连按两下，只算一下
    monitor.shoot()                             // 相机还没有答应，这时不拍照
    let locked = monitor.shooting == nil
    await wait { monitor.recording && camera.recording }
    let recording = camera.recording && camera.count(0x940C) == 1 && monitor.message == nil
    monitor.toggleRecording()
    await wait { !monitor.recording && !camera.recording }
    let stopped = !camera.recording && camera.count(0x940C) == 2 && monitor.recordingSince == nil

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
            ("拍照", shot), ("没有拍成也说一声", missing), ("曝光很久就等着", long), ("录像的时候不拍照", locked && camera.shots == 3),
            ("拔线以后什么都不留", monitor.stage == .waiting && !monitor.recording && monitor.recordingSince == nil && !monitor.switching && monitor.mark == nil && monitor.paused == nil && monitor.shooting == nil && monitor.areaBefore == nil)]
}

await check("手机的 USB 口上有什么") {
    let empty = Plug(wired: false, devices: []), wire = Plug(wired: true, devices: []), found = Plug(wired: true, devices: ["DC-S5"])
    var now: Plug? = empty, said: [String] = []
    let monitor = Monitor(second: brisk) { now }, other = Monitor(second: brisk) { Plug(wired: true, devices: ["某某的 U 盘"]) }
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
    let record = other.log.recent, others = other.hint?.contains("某某的 U 盘") == true && record.contains("线接通了，认出了 别的设备") && !record.contains("某某") && !record.contains("相机框架")
    now = nil                                                   // 这部手机不让看
    await wait { monitor.hint == nil }
    let lines = monitor.log.recent.split(separator: "\n").filter { $0.contains("手机的 USB 口：") }.map { $0.split(separator: "：", maxSplits: 1).last.map(String.init) ?? "" }
    return [("五种情形五句话", Set(said).count == 5), ("不算连上", waiting), ("有画面就不说了", hidden), ("拔掉以后又说", back), ("不知道就不说", monitor.hint == nil),
            ("变了才记一次", Array(lines.prefix(3)) == ["没有接通，没有认出设备", "线接通了，没有认出设备", "线接通了，认出了 DC-S5"]), ("别的设备叫什么不记，也不去问系统", others), ("Mac 上不看", Plug.now() == nil)]
}

await check("画面辅助") {
    let camera = pictured(), one = jpeg(flat(122)), monitor = await Monitor.live(camera), plain: UInt32 = 0x7A7A7A, skin: UInt32 = 0xFF8FB3        // 122 照 V-Log 看是肤色，照普通画面看哪一种都不是
    @MainActor func seen(_ screen: Screen) -> [UInt32] { screen.layer.contents.map { dots($0 as! CGImage) } ?? [] }
    @MainActor func color() -> UInt32 { (seen(monitor.screen).first ?? 0) & 0xFF_FFFF }
    camera.picture = { _, _, _ in one }
    await wait { color() == plain }
    let still = monitor.wave.layer.contents == nil
    (monitor.assist.colors, monitor.assist.vlog) = (true, true)
    let painted = color() == skin                               // 不用等下一帧
    for _ in 0..<2 {                                            // 后面的帧自己画的。头一帧说不定是换以前就在解的，所以看两帧
        monitor.screen.layer.contents = nil
        await wait { monitor.screen.layer.contents != nil }
    }
    let stays = color() == skin && monitor.wave.layer.contents == nil
    monitor.assist.wave = true
    let waved = monitor.wave.layer.contents != nil
    monitor.assist.vlog = false
    let other = color() == plain
    monitor.assist.vlog = true
    camera.inMenu = true                                        // 停住了也能换
    await wait { monitor.paused != nil }
    monitor.assist.colors = false
    let off = color() == plain
    monitor.assist.colors = true
    let on = color() == skin
    monitor.assist.wave = false                                 // 下面要后台等着显示画面，不是等着换波形
    camera.inMenu = false
    await wait { monitor.paused == nil }

    usleep(20_000)                                              // 主线程忙着：后台照旧的选择给一帧上好了色，等着显示。后面来的都解不开
    camera.picture = { _, _, _ in Data([0xFF, 0xD8, 0xFF, 0xD9]) }
    usleep(20_000)
    monitor.assist.colors = false
    try await Task.sleep(for: .milliseconds(30))
    let latest = color() == plain

    let lying = pictured(), half = jpeg(drawn(64, 32) { _, y in y < 16 ? 0xFFFFFF : 0 }), third = await Monitor.live(lying)       // 竖着拿：送来的上面一半是白的，转正以后在右边
    lying.picture = { _, _, _ in half }
    lying.turn = 1
    await wait { third.turn == .right && third.size == CGSize(width: 32, height: 64) }
    /// 最上面一行，也就是最亮的那一级，左边和右边有没有点。
    @MainActor func top() -> [Bool] { let page = seen(third.wave); return page.isEmpty ? [] : [page[0..<128], page[128..<256]].map { $0.contains { $0 != 0 } } }
    third.assist.wave = true
    let turned = top() == [false, true]
    for _ in 0..<2 {
        third.wave.layer.contents = nil
        await wait { third.wave.layer.contents != nil }
    }
    let follows = top() == [false, true]
    [monitor, third].forEach { $0.gone() }
    return [("没有开就不画波形", still), ("伪色马上就有", painted), ("后面的帧也有", stays), ("波形马上就有", waved), ("换刻度", other), ("停住了也能关", off), ("停住了也能开", on), ("上色的时候又关掉了", latest),
            ("波形的左右和眼睛看到的一样", turned && follows)]
}

await check("波形换得不太勤") {
    let camera = pictured(), monitor = await Monitor.live(camera)
    camera.delay = .milliseconds(8)
    var changes = 0, last = Date(), old = 0, most = 0           // 换过几次；上一次什么时候；从该换的时候起，又显示了几帧
    let waves = monitor.wave.layer.observe(\.contents) { _, _ in (changes, last, old) = (changes + 1, Date(), 0) }
    try await Task.sleep(for: .milliseconds(200))
    let quiet = changes == 0
    let since = Date()
    monitor.assist.wave = true
    let frames = monitor.screen.layer.observe(\.contents) { _, _ in if Date().timeIntervalSince(last) > 0.06 { old += 1; most = max(most, old) } }
    await wait { changes >= 9 }
    let took = Date().timeIntervalSince(since)
    [waves, frames].forEach { $0.invalidate() }
    monitor.gone()
    // 打开时马上画一次，正在解的那一帧显示时再画一次，后面头一帧也画，从这以后才隔开。到了时候，正在解的那一帧不画，再来的一帧就画
    return [("没有开就不画", quiet), ("一秒最多十几次", Double(changes - 3) <= took / 0.06), ("到了时候就换", most <= 2)]
}

await check("校准黑位") {
    let camera = pictured(), monitor = await Monitor.live(camera)
    /// 相机给这样的画面，点一下校准。返回说了什么。
    @MainActor func press(_ picture: CGImage) async -> String {
        let file = jpeg(picture), plain = opened(file), shown = dots(monitor.assist.colors ? Luma(plain)!.painted(monitor.assist.scale)! : plain)
        camera.picture = { _, _, _ in file }
        await wait { dots(monitor.screen.layer.contents as! CGImage) == shown }
        monitor.calibrate()
        return monitor.message ?? ""
    }
    func noise(_ x: Int, _ y: Int) -> UInt32 { UInt32((x * 7 + y * 13) % 11) }
    monitor.assist.vlog = true
    let first = monitor.assist.scale == .vlog
    let stretched = await press(flat(19)) == "校准好了：黑位在 7.5%" && monitor.assist.scale == .stretched
    let black = await press(flat(0)).contains("0.0%") && monitor.assist.scale == .stretched        // 不像的都不改
    let dark = await press(flat(50)).hasPrefix("没有校准") && monitor.assist.scale == .stretched
    monitor.assist.colors = true                                // 屏幕上的是上过色的，量的还是相机送来的
    let painted = await press(flat(19)) == "校准好了：黑位在 7.5%"
    monitor.assist.colors = false
    let lit = await press(drawn { x, _ in x < 13 ? 0x202020 : 0x909090 }).contains("不是一片黑") && monitor.assist.scale == .stretched
    let straight = await press(drawn { x, y in (27 + noise(x, y)) * 0x010101 }).hasPrefix("校准好了") && monitor.assist.scale == .vlog      // 有噪点
    let noted = monitor.log.recent.contains("校准黑位：量到 7.5%")
    camera.inMenu = true
    await wait { monitor.paused != nil }
    monitor.calibrate()
    let paused = monitor.message == "现在没有画面，没有校准"
    monitor.gone()
    return [("默认照编码的比例", first), ("7% 是拉满的", stretched), ("12.5% 是编码的比例", straight), ("太黑", black), ("太亮", dark), ("没有盖好", lit), ("记下来", noted), ("没有画面", paused), ("伪色开着也一样", painted),
            ("别的亮度不猜", [Scale.vlog, .stretched].map { scale in (0..<256).filter { Scale.of(black: Double($0) / 255, even: 1) == scale } } == [Array(29...35), Array(17...20)] && Scale.of(black: 0.125, even: 0.89) == nil)]      // 普通画面用 16–235 的话，黑就是 16
}

await check("记住画面辅助的选择") {
    /// 只在内存里，不碰这台电脑上的设置。
    final class Memory: UserDefaults {
        var kept: [String: Data] = [:]
        override func data(forKey key: String) -> Data? { kept[key] }
        override func set(_ value: Any?, forKey key: String) { kept[key] = value as? Data }
    }
    let store = Memory(), first = Monitor(store: store)
    let fresh = first.assist == Assist() && store.kept.isEmpty
    first.assist = Assist(colors: true, wave: true, vlog: true, stretched: true, ratio: .post, thirds: true, cross: true, squeeze: 1.33, fill: true)
    let second = Monitor(store: store), same = second.assist == first.assist && second.assist.scale == .stretched && second.screen.layer.contentsGravity == .resizeAspectFill && abs(second.screen.layer.affineTransform().a - 1.33) < 0.001
    second.assist.ratio = nil
    let changed = Monitor(store: store).assist.ratio == nil
    store.kept = store.kept.mapValues { _ in Data("{\"ratio\": \"7:5\"}".utf8) }
    return [("第一次什么都没有开", fresh), ("下次打开还在", same), ("改了也记", changed), ("认不出来就从头来", Monitor(store: store).assist == Assist() && !store.kept.isEmpty)]
}

/// 照真的界面画出来的一页，不开窗口，一个点一个像素。系统的图层这样画不出来：画面和波形占着的地方，是一块黄底红圈的记号。
struct Page {
    let wide: Int, colors: [UInt32]

    @MainActor init(_ monitor: Monitor, _ screen: CGSize, _ safe: EdgeInsets = EdgeInsets(), controls: Bool = true, panel: Bool = false) {
        _ = monitor.connect()                                   // 界面一出来就会去找相机。先给它一层没有在找的，不能碰接在这台电脑上的真相机
        let view = MonitorView(monitor: monitor, controls: controls, panel: panel).safeAreaPadding(safe).frame(width: screen.width, height: screen.height)
        let image = ImageRenderer(content: view.environment(\.colorScheme, .dark)).cgImage!
        (wide, colors) = (image.width, dots(image).map { $0 & 0xFF_FFFF })
    }

    func at(_ x: Double, _ y: Double) -> UInt32 { colors[Int(y) * wide + Int(x)] }
    /// 有多少处是这种颜色。
    func count(_ color: UInt32) -> Int { colors.reduce(0) { $0 + (alike($1, color) ? 1 : 0) } }
}
/// 两种颜色差不多一样。
func alike(_ a: UInt32, _ b: UInt32) -> Bool { [16, 8, 0].allSatisfy { abs(Int(a >> $0 & 255) - Int(b >> $0 & 255)) <= 4 } }
let lit: UInt32 = 0xFFB833                                      // 按钮、刻度用的那种橙色

await check("画面辅助画在界面上") {
    let camera = pictured(), monitor = await Monitor.live(camera), screen = CGSize(width: 320, height: 240)
    /// 和什么都没有开的比：画面里、框外面变暗了，框里没有变，该有线的地方有线。都不看文字和按钮。
    @MainActor func right(_ ratio: Assist.Ratio?, frame: CGRect, box: CGRect, thirds: Bool = false, cross: Bool = false) -> Bool {
        (monitor.assist.ratio, monitor.assist.thirds, monitor.assist.cross) = (nil, false, false)
        let bare = Page(monitor, screen, controls: false), back = bare.at(1, 1), dim = [16, 8, 0].reduce(UInt32(0)) { $0 | UInt32(Double(back >> $1 & 255) * 0.4) << $1 }
        (monitor.assist.ratio, monitor.assist.thirds, monitor.assist.cross) = (ratio, thirds, cross)
        let page = Page(monitor, screen, controls: false)
        func across(_ x: Double, _ y: Double, _ width: Double) -> CGRect { CGRect(x: x, y: y, width: width, height: 0) }
        func down(_ x: Double, _ y: Double, _ height: Double) -> CGRect { CGRect(x: x, y: y, width: 0, height: height) }
        var lines = ratio == nil ? [] : [across(box.minX, box.minY, box.width), across(box.minX, box.maxY, box.width), down(box.minX, box.minY, box.height), down(box.maxX, box.minY, box.height)]
        for part in thirds ? [1.0 / 3, 2.0 / 3] : [] { lines += [across(box.minX, box.minY + box.height * part, box.width), down(box.minX + box.width * part, box.minY, box.height)] }
        if cross { lines += [across(box.midX - 14, box.midY, 28), down(box.midX, box.midY - 14, 28)] }
        let drawn = lines.allSatisfy { line in                  // 白的线，底下是黄的或者红的，所以看蓝的那一份
            [0.2, 0.45, 0.7].map { CGPoint(x: line.minX + line.width * $0, y: line.minY + line.height * $0) }.filter { CGRect(origin: .zero, size: screen).insetBy(dx: 1, dy: 1).contains($0) }
                .allSatisfy { at in [0.0, 1].contains { page.at(at.x - $0, at.y - $0) & 255 > 60 } }
        }
        var clean = true, seen = 0
        for y in stride(from: 0.5, to: 240, by: 2) { for x in stride(from: 0.5, to: 320, by: 2) where bare.at(x, y) == back {
            let here = CGPoint(x: x, y: y), edge = frame.insetBy(dx: -2, dy: -2).contains(here) != frame.insetBy(dx: 2, dy: 2).contains(here)
            if edge || lines.contains(where: { $0.insetBy(dx: -3, dy: -3).contains(here) }) { continue }
            seen += 1
            clean = clean && alike(page.at(x, y), ratio != nil && frame.contains(here) && !box.contains(here) ? dim : back)
        } }
        return drawn && clean && seen > 5000
    }
    let whole = CGRect(x: 0, y: 30, width: 320, height: 180)    // 16:9 的画面在这块屏幕上占着的地方
    let plain = right(.classic, frame: whole, box: CGRect(x: 40, y: 30, width: 240, height: 180), thirds: true, cross: true), alone = right(nil, frame: whole, box: whole, thirds: true)
    monitor.assist.fill = true
    let full = right(.square, frame: CGRect(x: -160 / 3.0, y: 0, width: 1280 / 3.0, height: 240), box: CGRect(x: 40, y: 0, width: 240, height: 240))
    (monitor.assist.fill, monitor.assist.squeeze) = (false, 2)
    let squeezed = right(.classic, frame: CGRect(x: 0, y: 75, width: 320, height: 90), box: CGRect(x: 100, y: 75, width: 120, height: 90), cross: true)
    (monitor.assist.squeeze, camera.turn) = (1, 1)
    await wait { monitor.turn == .right }
    let slim = CGRect(x: 92.5, y: 0, width: 135, height: 240), upright = right(.post, frame: slim, box: CGRect(x: 92.5, y: 35.625, width: 135, height: 168.75))
    (camera.turn, monitor.aside) = (0, .right)                  // 相机横着，手机倒竖着：界面躺着，9:16 的框在界面上是 16:9
    await wait { monitor.lying && monitor.turn == .right }
    let lying = right(.tall, frame: slim, box: CGRect(x: 92.5, y: 120 - 135 * 9 / 32.0, width: 135, height: 135 * 9 / 16.0), thirds: true)

    monitor.assist = Assist(colors: true, vlog: true)           // 收起了文字和按钮，色标和波形还在
    let zones = monitor.assist.scale.zones, painted = Page(monitor, screen, controls: false)
    monitor.assist = Assist(vlog: true)
    let bare = Page(monitor, screen, controls: false)
    monitor.assist.wave = true
    let waved = zip(Page(monitor, screen, controls: false).colors, bare.colors).filter { $0 != $1 }.count
    monitor.gone()
    return [("平常", plain), ("没有构图框的三分线", alone), ("填满", full), ("反挤压", squeezed), ("相机竖着", upright), ("界面躺着", lying), ("六种颜色都写着", zones.allSatisfy { painted.count($0.color) > 50 }), ("没有上色就没有色标", !zones.contains { bare.count($0.color) > 0 }), ("波形的小窗", waved > 5000)]
}

await check("小屏上谁也不盖住谁") {
    let camera = pictured(), monitor = await Monitor.live(camera, 0.5), big = CGSize(width: 430, height: 932)
    let small = [(CGSize(width: 320, height: 693), EdgeInsets(top: 48, leading: 0, bottom: 28, trailing: 0)), (CGSize(width: 375, height: 667), EdgeInsets(top: 20, leading: 0, bottom: 0, trailing: 0)),      // 手机把显示放大以后；没有刘海的
                 (CGSize(width: 693, height: 320), EdgeInsets(top: 0, leading: 48, bottom: 18, trailing: 48)), (CGSize(width: 812, height: 375), EdgeInsets(top: 0, leading: 50, bottom: 21, trailing: 50))]
    @MainActor func pages() -> [Page] { [Page(monitor, big)] + small.map { Page(monitor, $0.0, $0.1, panel: true) } }
    /// 白字一共有多少。黄的、红的、橙的里都没有蓝，按最少的那一份算。
    func ink(_ page: Page) -> Int { page.colors.reduce(0) { let least = min($1 >> 16 & 255, $1 >> 8 & 255, $1 & 255); return $0 + (least > 60 ? Int(least) : 0) } }
    /// 面板上亮着的几格在哪里，隔四个点看一处。字的笔画细，不算。
    func chips(_ page: Page) -> [Int] {
        let around = [0, -3, 3, -3 * page.wide, 3 * page.wide]
        return stride(from: 3 * page.wide, to: page.colors.count - 3 * page.wide - 3, by: 4).filter { i in i / page.wide % 4 == 0 && page.colors[i] == lit && around.allSatisfy { page.colors[i + $0] == lit } }
    }
    (monitor.assist.colors, monitor.assist.wave, monitor.assist.vlog) = (true, true, true)
    monitor.toggleRecording()
    monitor.focus(at: CGPoint(x: 0.3, y: 0.4))
    await wait { monitor.recording && monitor.areaBefore != nil && monitor.message == nil }
    let calm = pages(), before = calm.map(ink), places = calm.map(chips)
    var wrong = places.dropFirst().allSatisfy { $0.count > 150 } ? [] : ["没有画出面板"]
    /// 横着拿、两边放不下字的时候，左上角那一行里红的有多少：录像的时间。
    func clock(_ page: Page) -> Int { (12..<40).reduce(0) { sum, y in (60..<260).reduce(sum) { let c = page.at(Double($1), Double(y)), red = Int(c >> 16 & 255) - Int(c >> 8 & 255); return $0 + (red > 60 ? red : 0) } } }
    let roomy = clock(Page(monitor, small[2].0, small[2].1)), tight = clock(calm[3])
    if Double(tight) < 0.8 * Double(roomy) || roomy < 5000 { wrong.append("面板开着，录像的时间没有写全：\(tight)/\(roomy)") }
    /// 这时说的话在小屏上都要写全，和宽敞的屏幕上一样多；面板在原来的地方，一格也没有盖住。
    @MainActor func look(_ name: String) {
        let now = pages(), said = zip(now.map(ink), before).map { $0 - $1 }
        for (i, screen) in small.enumerated() {
            if Double(said[i + 1]) < 0.9 * Double(said[0]) || said[0] < 10_000 { wrong.append("\(name)，\(Int(screen.0.width))×\(Int(screen.0.height)) 上没有写全：\(said[i + 1])/\(said[0])") }
            if chips(now[i + 1]) != places[i + 1] { wrong.append("\(name)，\(Int(screen.0.width))×\(Int(screen.0.height)) 上盖住了面板") }
        }
    }
    monitor.calibrate()
    look("没有校准")
    camera.inMenu = true
    await wait { monitor.paused != nil && monitor.message == nil }
    look("停住了")
    camera.holding = { _ in true }                              // 要说的话最长的时候
    monitor.toggleRecording(); monitor.focus(); monitor.giveBackArea(); monitor.gone()
    await wait { monitor.paused == "相机不见了，正在等它回来" }
    look("断开时几件没做")
    camera.holding = nil
    return [(wrong.joined(separator: "；"), wrong.isEmpty)]
}

await check("断了也停在最后一帧") {
    let camera = pictured(), monitor = await Monitor.live(camera), away = "相机不见了，正在等它回来", again = "断开了，正在重新连接"
    camera.inMenu = true                        // 相机进了菜单
    await wait { monitor.paused != nil }
    let menu = monitor.stage == .live && monitor.paused?.contains("菜单") == true && monitor.rate == 0
    camera.inMenu = false
    await wait { monitor.paused == nil }
    let back = monitor.stage == .live && monitor.paused == nil

    usleep(20_000)                              // 有一帧解好了，正等着显示
    let kept = monitor.screen.layer.contents as AnyObject
    monitor.gone()                              // 线碰了一下，马上又接上
    await wait { monitor.paused == away }
    let still = monitor.screen.layer.contents as AnyObject === kept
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
    return [("相机进了菜单，不算断", menu), ("退出菜单就好", back), ("线碰一下，等它回来", waits), ("断线以前解好的那一帧不再显示", still), ("接上就好", replugged), ("断两次还在试", stages.prefix(2) == [.live, .live]), ("第三次说怎么办", stages.count == 3 && monitor.stage == .live && { if case .trouble = stages[2] { true } else { false } }()),
            ("旧连线不再用", untouched), ("好了就接着用", recovered)]
}

await check("没有连着时按按钮") {
    let camera = pictured(), monitor = await Monitor.live(camera), place = CGPoint(x: 0.3, y: 0.4)
    func sent() -> [Int] { [0x940C, 0x9404, 0x9405, 0x9403, 0x9416].map { camera.count($0) } }
    @MainActor func press(_ act: () -> Void) -> String { act(); return monitor.message ?? "" }
    @MainActor func cut() async { let n = monitor.failures; camera.dead = true; await wait { monitor.failures > n } }
    @MainActor func join() async { camera.dead = false; monitor.ready(camera, "DC-S5"); let n = camera.frames; await wait { camera.live && camera.frames > n + 10 && monitor.paused == nil } }

    monitor.focus(at: place)
    await wait { camera.sharp.count == 1 && monitor.mark == nil }
    await cut()
    let before = sent()
    let told = [press(monitor.shoot), press(monitor.toggleRecording), press(monitor.focus), press { monitor.focus(at: place) }, press(monitor.giveBackArea)]
    let idle = monitor.shooting == nil && !monitor.switching && monitor.mark == nil && monitor.areaBefore == 6
    let log = monitor.log.recent, noted = ["按了拍照", "按了录像", "按了对焦", "点了画面，横 0.30，竖 0.40", "按了还原对焦区域"].allSatisfy { log.contains("\($0)，没有连上相机，没有做") }
    await join()
    let unsent = sent() == before

    monitor.toggleRecording()
    await wait { monitor.recording }
    await cut()
    let rolling = press(monitor.toggleRecording), kept = monitor.recording && !monitor.switching && camera.recording
    await join()
    let untouched = camera.recording && recordStops(camera) == 0
    monitor.toggleRecording()                                   // 接上以后再按，就停
    await wait { !monitor.recording && !camera.recording }

    let stopped = !camera.recording && recordStops(camera) == 1
    monitor.toggleRecording()
    await wait { monitor.recording }
    camera.slow = [0x9706: .milliseconds(50)]                   // 按了停止，又按了对焦，都还没有轮到，线就拔了：全记下来，也都要说
    let n = camera.count(0x9706), focused = camera.count(0x9405)
    await wait { camera.count(0x9706) > n }
    monitor.toggleRecording()
    monitor.focus()
    monitor.gone()
    let pulled = monitor.message, both = ["按了停止录像", "按了对焦"].allSatisfy { monitor.log.recent.components(separatedBy: "\($0)，没有连上相机，没有做").count == 3 }
    await wait { !camera.open }
    return [("每样都说没有做成", told == ["没有拍照", "没有开始录像", "没有对焦", "没有对焦", "对焦区域没有换回去"].map { "没有连上相机，" + $0 }), ("不当成按了", idle), ("写进连接记录", noted), ("接上以后不补", unsent),
            ("停止录像要说还在录", rolling == "没有连上相机，没有停止录像，相机可能还在录" && kept && untouched), ("接上以后再按就停", stopped),
            ("没有轮到的也说", pulled == "没有连上相机，没有停止录像，相机可能还在录，没有对焦" && both && recordStops(camera) == 1 && camera.count(0x9405) == focused)]
}

await check("断的时候还没有做成的") {
    let place = CGPoint(x: 0.3, y: 0.4), tapped = "点了画面，横 0.30，竖 0.40"
    let pulled = pictured(), one = await Monitor.live(pulled, 1), said = Said(one)         // 点的画面正在路上，后面排着对焦和停止，线就拔了：没有停止录像要放在前面
    one.toggleRecording()
    await wait { one.recording }
    pulled.holding = { $0.code == 0x9416 }
    one.focus(at: place)
    await wait { pulled.count(0x9416) == 1 }
    one.focus()
    one.toggleRecording()
    one.gone()
    (pulled.failing, pulled.holding) = ([0x9416], nil)          // 在路上的那件这时才知道没有成，不能盖住刚说的
    await wait { !pulled.open }
    let first = said.all.last == "没有连上相机，没有停止录像，相机可能还在录，没有对焦" && recordStops(pulled) == 0 && pulled.focused == 0

    let over = pictured(), two = await Monitor.live(over), told = Said(two)      // 线还插着，相机说会话没有了：一样要说
    over.holding = { $0.code == 0x9706 }
    await wait { over.count(0x9706) > over.frames }
    two.toggleRecording()
    two.focus(at: place)
    (over.expired, over.holding) = (true, nil)
    await wait { two.failures == 1 }
    let both = told.all.last == "没有连上相机，没有开始录像，没有对焦" && two.mark == nil && !two.switching && two.log.recent.contains("按了录像，没有连上相机，没有做")
    two.gone()

    var wrong: [String] = []                                    // 对焦已经发给相机了，它还没有答应
    for (name, tap, trouble, pull) in [
        ("连线一直出错", false, { $0.dead = true }, false), ("没有回音", false, { $0.silent = [0x9405] }, false), ("框放好了，没有回音", true, { $0.silent = [0x9405] }, false),
        ("相机不理新的，线拔了", false, { $0.focusing = 99_999 }, true), ("框放好了，相机不理新的，线拔了", true, { $0.focusing = 99_999 }, true),
    ] as [(String, Bool, (FakeCamera) -> Void, Bool)] {
        let camera = pictured(), monitor = await Monitor.live(camera, pull ? 1 : brisk), said = Said(monitor)     // 要赶在它不等了以前拔
        trouble(camera)
        if tap { monitor.focus(at: place) } else { monitor.focus() }
        if pull {
            await wait { camera.count(0x9405) > 1 }
            monitor.gone()
        }
        await wait { monitor.log.recent.contains("\(tap ? tapped : "按了对焦")，没有连上相机，没有做") }
        if said.all.last != "没有连上相机，没有对焦" || monitor.mark != nil { wrong.append(name) }
        monitor.gone()
    }
    return [("没有做的都说，要紧的在前面", first), ("会话没有了也说", both), ("没有对上焦也说：" + wrong.joined(separator: "、"), wrong.isEmpty)]
}

await check("一件事没做成，别的照旧等着") {
    let camera = pictured(), monitor = await Monitor.live(camera, 0.2), place = CGPoint(x: 0.5, y: 0.5), other = CGPoint(x: 0.2, y: 0.2)
    let cannot = "相机现在不能对焦在这里", manual = "相机在手动对焦，点画面不起作用"
    camera.slow = [0x940C: .milliseconds(300)]                  // 答应得慢：看得见这时按钮还锁着没有
    camera.shifting = 99                                        // 点画面不成，要重试几次。这时按了录像
    monitor.focus(at: place)
    monitor.toggleRecording()
    await wait { monitor.message == cannot }
    let locked = monitor.switching && !monitor.recording && monitor.mark == nil
    monitor.toggleRecording()
    await wait { monitor.recording }
    let once = recordStarts(camera) == 1 && recordStops(camera) == 0 && camera.recording && !monitor.switching
    monitor.toggleRecording()
    await wait { !monitor.recording }
    camera.deaf = [0x940C]                                      // 相机不肯录：锁到它拒绝为止
    monitor.focus(at: place)
    monitor.toggleRecording()
    await wait { monitor.message == cannot }
    let waiting = monitor.switching
    await wait { monitor.message == "开始录像没有成功" }
    let released = !monitor.switching && !monitor.recording

    (camera.shifting, camera.slow, camera.settings[mode]) = (0, [:], 3)     // 照片还没有存好，点画面、录像都没有成：快门还等着
    monitor.shoot()
    await wait { camera.shots == 1 }
    monitor.focus(at: place)
    await wait { monitor.message == manual }
    monitor.toggleRecording()
    await wait { monitor.message == "开始录像没有成功" }
    let busy = monitor.shooting != nil
    monitor.shoot()
    monitor.hear(saved)
    await wait { monitor.message == "拍好了" }
    let single = camera.shots == 1 && monitor.shooting == nil

    (camera.deaf, camera.slow) = ([0x9404], [0x940C: .milliseconds(300)])   // 拍照没有成：录像还等着
    monitor.shoot()
    monitor.toggleRecording()
    await wait { monitor.message == "相机现在不能拍照" }
    let rolling = monitor.switching && monitor.shooting == nil
    await wait { monitor.recording }

    camera.slow = [0x9402: .milliseconds(100)]                  // 头一处没有成的时候，已经点了第二处
    let n = camera.count(0x9402)
    monitor.focus(at: place)
    await wait { camera.count(0x9402) > n }
    monitor.focus(at: other)
    await wait { monitor.message == manual }
    let second = monitor.mark?.place == other

    let fresh = pictured(), new = Monitor(second: 0.2)          // 刚接上就按了录像。相机头一次说“没有在录”，那不是答应
    fresh.slow = [0x940C: .milliseconds(300)]
    new.ready(fresh, "DC-S5")
    new.toggleRecording()
    await wait { recordStarts(fresh) == 1 }
    let held = new.switching
    await wait { new.recording && !new.switching }
    let firm = held && new.recording
    [monitor, new].forEach { $0.gone() }
    return [("点画面没成，录像按钮还锁着", locked), ("只开始一次", once), ("锁到相机拒绝为止", waiting && released), ("快门还等着，不多拍", busy && single), ("拍照没成，录像按钮还锁着", rolling), ("后点的框还在", second), ("听到答应才放开", firm)]
}

await check("按了停止录像就离开") {
    /// 接上，在手机上开始录像，已经录了一会儿。
    @MainActor func rolling(_ camera: FakeCamera) async -> Monitor {
        let monitor = await Monitor.live(camera, 0.1)
        monitor.toggleRecording()
        await wait { monitor.recording }
        try? await Task.sleep(for: .milliseconds(250))
        return monitor
    }
    /// 等它走完：停下来了，屏幕也还了。
    @MainActor func gone(_ camera: FakeCamera) async { await wait { !camera.recording && !camera.open && !camera.live } }
    @MainActor func stop(_ monitor: Monitor) { monitor.toggleRecording(); monitor.setActive(false) }

    let quick = pictured(), one = await rolling(quick)          // 还没有轮到，就已经走了。点过画面的话，先停下来，才能还对焦区域
    one.focus(at: CGPoint(x: 0.5, y: 0.5))
    await wait { !quick.sharp.isEmpty }
    stop(one)
    await gone(quick)
    let left = recordStops(quick) == 1 && !one.recording && quick.settings[area] == 6

    let back = pictured(), two = await rolling(back)            // 刚回来，上一次还在收尾，按了又走
    back.slow = [0x9412: .milliseconds(40)]
    two.setActive(false); two.setActive(true)
    stop(two)
    await gone(back)
    let after = back.log.map(\.code).drop { $0 != 0x9103 }.dropFirst()     // 上一次收完以后：打开、问在不在录、停下、收好
    let returned = Array(after) == [0x9102, 0x9414, 0x940C, 0x9412, 0x9103] && recordStops(back) == 1 && !back.tooMany

    let sent = pictured(), three = await rolling(sent)          // 已经发过了，相机还没有改口：回来又按一次，不再发
    sent.lag = 0.15
    stop(three)
    three.setActive(true)
    stop(three)
    await wait { sent.count(0x9103) == 2 }                      // 两次都收完了尾
    let again = recordStops(sent) == 1 && recordStarts(sent) == 1

    let over = pictured(), four = await rolling(over)           // 相机已经自己停了：不能变成开始
    over.recording = false
    stop(four)
    await gone(over)
    let idle = recordStarts(over) == 1 && recordStops(over) == 0 && !over.recording

    let hasty = pictured(), five = await Monitor.live(hasty, 0.2)       // 刚按了开始，相机还没有录起来，这时不肯停
    hasty.lag = 0.3
    five.toggleRecording()
    await wait { five.recording }
    five.toggleRecording()
    await wait { recordStops(hasty) == 1 }
    five.setActive(false)
    await gone(hasty)
    let caught = recordStarts(hasty) == 1 && (2...20).contains(recordStops(hasty))      // 隔一下试一次，走的时候也一样

    let stubborn = pictured(), six = await rolling(stubborn)    // 怎么都不肯停：要说，回来还写着在录
    stubborn.deaf = [0x940C]
    stop(six)
    await wait { six.message != nil }
    let told = six.message == "停止录像没有成功，相机可能还在录" && six.recording

    let torn = pictured(), seven = await rolling(torn)          // 连线断了，正在收尾，这时按了又走：没有人去停，也要说
    torn.holding = { $0.code == 0x9103 }
    torn.expired = true
    await wait { torn.count(0x9103) == 1 }
    stop(seven)
    torn.holding = nil
    await wait { seven.message != nil }
    let unsaid = seven.message == "没有连上相机，没有停止录像，相机可能还在录" && recordStops(torn) == 0
    return [("正在收尾时按的也说", unsaid), ("还没有轮到也停", left), ("还在等上一次收尾也停", returned), ("发过的不再发", again), ("本来没有在录，不会开始", idle), ("刚开始就停也停得下来", caught), ("停不下来就说", told)]
}

await check("刚点画面就走") {
    /// 正在录像，点了画面，这条命令刚到相机，人就走了，或者线拔了。回来录完再走。返回回来时记着的对焦区域。
    @MainActor func leave(_ camera: FakeCamera, _ code: UInt16, pulled: Bool = false) async -> UInt16? {
        let monitor = await Monitor.live(camera, 0.1)
        monitor.toggleRecording()
        await wait { monitor.recording }
        camera.holding = { $0.code == code && $0.parameters.first == area }
        monitor.focus(at: CGPoint(x: 0.5, y: 0.5))
        await wait { camera.count(code, area) == 1 }
        if pulled { monitor.gone(); camera.mute = [code] } else { monitor.setActive(false) }
        camera.holding = nil
        await wait { !camera.open }
        camera.mute = []
        if pulled { monitor.ready(camera, "DC-S5") } else { [true, false, true].forEach(monitor.setActive) }       // 回来又走、又回来：中间那次什么都没有做，也不能忘
        let n = camera.frames
        await wait { camera.open && camera.frames > n + 5 && monitor.recording }
        let known = monitor.areaBefore
        camera.recording = false
        await wait { !monitor.recording }
        monitor.setActive(false)
        await wait { !camera.open }
        return known
    }
    let left = pictured(), pulled = pictured(), early = pictured()
    let a = await leave(left, 0x9403), b = await leave(pulled, 0x9403, pulled: true), c = await leave(early, 0x9402)

    let idle = pictured(), monitor = await Monitor.live(idle)   // 没有在录。后面还排着快门和录像，就走了
    idle.holding = { $0.code == 0x9402 }
    monitor.focus(at: CGPoint(x: 0.5, y: 0.5))
    await wait { idle.count(0x9402) == 1 }
    monitor.shoot()
    monitor.toggleRecording()
    monitor.setActive(false)
    idle.holding = nil
    await wait { !idle.open }
    return [("正在换就走了，记得原来的", a == 6 && left.settings[area] == 6 && left.count(0x9403) == 2), ("正在换就拔了线，也记得", b == 6 && pulled.settings[area] == 6 && pulled.count(0x9403) == 2),
            ("走了以后就不换了", c == nil && early.settings[area] == 6 && early.count(0x9403) == 0),
            ("走了以后，排着的也不做，不用说", idle.shots == 0 && recordStarts(idle) == 0 && idle.points.isEmpty && monitor.message == nil)]
}

await check("还没有回音，线就断了") {
    /// 正在录像，按了停止，相机还没有答，就断了。返回是不是马上就说了：过几秒换成“接上相机”那一页，再说就看不见了。
    @MainActor func told(_ end: (CameraLink, FakeDevice) -> Void) async -> Bool {
        let camera = pictured(), device = FakeDevice(camera), monitor = Monitor(second: 0.2), link = monitor.connect()
        link.deviceBrowser(ICDeviceBrowser(), didAdd: device, moreComing: false)
        await wait { monitor.stage == .live }
        monitor.toggleRecording()
        await wait { monitor.recording }
        camera.holding = { $0.code == 0x940C }
        monitor.toggleRecording()
        await wait { recordStops(camera) == 1 }
        end(link, device)
        await wait(2) { monitor.message != nil }                // 等满十五秒的话，这里是 3 秒
        let said = monitor.message == "停止录像没有成功，相机可能还在录" && monitor.stage == .live
        camera.holding = nil
        monitor.gone()
        return said
    }
    return [("线拔了", await told { $0.deviceBrowser(ICDeviceBrowser(), didRemove: $1, moreGoing: false) }), ("会话自己关了", await told { $1.isOpen = false; $0.device($1, didCloseSessionWithError: nil) })]
}

await check("录像的时间") {
    let camera = pictured(), monitor = await Monitor.live(camera, 0.1)
    /// 相机又送来几帧，也说过在不在录了。
    @MainActor func settled() async { let n = camera.frames, k = camera.count(0x9414, 0x1200_0013); await wait { camera.live && camera.frames > n + 5 && camera.count(0x9414, 0x1200_0013) > k && monitor.paused == nil } }
    monitor.toggleRecording()
    await wait { monitor.recording }
    let since = monitor.recordingSince, own = since != nil
    camera.inMenu = true                                        // 连着，只是很久没有画面：接着算
    await wait { monitor.paused != nil }
    try await Task.sleep(for: .milliseconds(400))
    let still = monitor.recordingSince == since
    camera.inMenu = false
    await wait { monitor.paused == nil }
    monitor.gone()                                              // 线碰了一下，马上又接上：接着算
    await wait { !camera.open }
    monitor.ready(camera, "DC-S5")
    await settled()
    let brief = monitor.recording && monitor.recordingSince == since

    camera.dead = true                                          // 断开很久：这当中停过没有，谁也不知道
    await wait { monitor.failures == 1 }
    await wait { monitor.recordingSince == nil }
    let known = monitor.recording
    camera.dead = false
    monitor.ready(camera, "DC-S5")
    await settled()
    let long = known && monitor.recording && monitor.recordingSince == nil
    monitor.toggleRecording()
    await wait { !monitor.recording }
    await settled()                                             // 相机也说停了
    camera.recording = true                                     // 在机身上按的，看着它开始
    await wait { monitor.recording }
    let watched = monitor.recordingSince != nil

    monitor.setActive(false)                                    // 去了一趟后台
    await wait { !camera.open }
    monitor.setActive(true)
    await settled()
    let away = monitor.recording && monitor.recordingSince == nil
    monitor.setActive(false)                                    // 又去一趟，这当中停了
    await wait { !camera.open }
    camera.recording = false
    monitor.setActive(true)
    await wait { !monitor.recording }
    let ended = !monitor.recording && monitor.recordingSince == nil

    let late = pictured()                                       // 接上时已经在录
    late.recording = true
    let other = await Monitor.live(late)
    await wait { other.recording }
    other.shoot()                                               // 不知道录了多久，照样不能拍照
    let joined = other.recording && other.recordingSince == nil && other.shooting == nil
    other.toggleRecording()
    await wait { !late.recording && !other.recording }
    other.toggleRecording()
    await wait { other.recording }
    let next = other.recordingSince != nil

    let unsent = pictured(), doubt = await Monitor.live(unsent, 0.2)       // 按了开始，没有发出去，马上又重新连上：不知道录起来没有，就不说在录
    unsent.failing = [0x940C]
    doubt.toggleRecording()
    await wait { doubt.message == "开始录像没有成功" }
    unsent.failing = []
    doubt.setActive(false); doubt.setActive(true)
    let n = unsent.count(0x9412, 0x0D00_0010), k = unsent.frames
    await wait { unsent.count(0x9412, 0x0D00_0010) > n && unsent.frames > k + 5 }
    let silent = !doubt.recording
    [monitor, other, doubt].forEach { $0.gone() }
    return [("自己按的有时间", own), ("没有画面，照样算", still), ("断一下，接着算", brief), ("断开很久，只说在录", long), ("看着机身上开始的，有时间", watched), ("从后台回来，只说在录", away), ("回来时已经停了", ended), ("中途接上，只说在录", joined), ("再录一段就又有时间", next), ("不知道就不说", silent)]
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
    let opens = camera.count(0x9102), closes = camera.count(0x9103)
    monitor.setActive(false); monitor.setActive(true); monitor.setActive(false)     // 切走、切回来、又切走：中间那次没有打开过，也就不用收尾
    await wait { !camera.live && !camera.open }
    try await Task.sleep(for: .milliseconds(80))
    let settled = !camera.live && !camera.open && camera.count(0x9102) == opens && camera.count(0x9103) == closes + 1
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
    let card = FakeDevice(), phone = FakeDevice(), reader = FakeDevice(), camera = FakeDevice()
    (card.title, card.kind) = ("LUMIX", ICDeviceTransport.transportTypeMassStorage.rawValue)
    (phone.title, phone.maker) = ("某某的 iPhone", 0x05AC)
    (reader.title, reader.kind) = ("NO NAME", ICDeviceTransport.transportTypeMassStorage.rawValue)      // 可能就是相机的卡，没有认出来
    let plugged = Plugged(phone)
    plugged.see(reader)
    let ignored = plugged.changes.isEmpty, notes = plugged.said.notes
    plugged.see(card)
    let warned = plugged.changes == ["问题：只看见一张存"] && card.quick.isEmpty
    plugged.see(camera)
    await wait { plugged.ready == 1 }
    let n = plugged.changes.count
    plugged.unplug(card)
    let kept = plugged.changes.count == n
    plugged.unplug(camera)
    return [("不认识的不管", ignored), ("别人的手机叫什么不记", notes.count == 2 && notes[0].hasPrefix("看见设备：别的设备，编号 5ac:") && !notes[0].contains("某某")), ("存储卡的名字留着", notes.last?.hasPrefix("看见设备：NO NAME，编号 0:") == true),
            ("相机的名字照记", plugged.said.notes.contains { $0.hasPrefix("看见设备：DC-S5，编号 4da:") }), ("存储卡要说明", warned), ("相机照样能用", plugged.ready == 1), ("拔掉卡不影响相机", kept), ("拔掉相机", plugged.changes.last == "没了")]
}

await check("从插上线到出画面") {
    let camera = pictured(), device = FakeDevice(camera), monitor = Monitor(second: 0.2), link = monitor.connect(), browser = ICDeviceBrowser()     // 重新接上要赶在 4 秒以内，录像的时间才接着算：太快的话，电脑忙时赶不上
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
