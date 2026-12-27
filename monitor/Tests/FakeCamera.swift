import Foundation

/// 假的 S5：照真相机的样子回答，也会照着使坏。取景、尺寸和对焦在真的 S5 上对过；拍照、录像、读写设置照原厂固件写的（tests/test_tether.py 里跑的就是那几段）。
/// 测试脚本和取景循环在不同的线程上用它，所以所有状态都在一把锁里。
@dynamicMemberLookup
final class FakeCamera: PTPPort, @unchecked Sendable {
    struct State {
        var log: [PTPCommand] = []
        var tooMany = false                     // 同时来了两条命令
        var open = false, live = false, focused = 0, acknowledged: [UInt32] = []
        var points: [[UInt16]] = []             // 对焦框放过哪里：那时的对焦区域、横、纵、大小
        var spot: [UInt16]?                     // 现在只看这一处（横、纵）。对焦区域一写就没有了，写的和原来一样也算
        var sharp: [[UInt16]?] = []             // 每次对焦，看的是哪一处
        var shots = 0, card = true              // 快门按过几次；有没有存储卡
        /// 对焦方式、对焦区域、拨盘、曝光补偿能调多少。
        var settings: [UInt32: UInt16] = [0x0200_0071: 5, 0x0200_0072: 6, 0x0200_0082: 1, 0x0200_0062: 0x800F] { didSet { if settings[0x0200_0072] != oldValue[0x0200_0072] { (switched, areaWas, spot) = (Date(), oldValue[0x0200_0072], nil) } } }
        var hidden: Set<UInt32> = []            // 这几项设置不肯说
        var magnified = false                   // 画面放大着：不肯换对焦区域
        var shifting = 0                        // 正在换画面：改设置、放框、对焦、拍照，头几次都不肯
        var focusing = 0                        // 上一次对焦还没有完：再叫它对焦，头几次不理
        var staleArea = 0.0                     // 换了对焦区域以后，过几秒才报新的。真相机隔 0.1 秒才把设置抄一次给电脑看
        var recording = false { willSet { (stale, changed) = (reported, Date()) } }
        var lag = 0.0                           // 按下录像键以后，过几秒才算数：报告新的状态，也照新的状态理不理“开始”和“停止”
        var reported: Bool { Date().timeIntervalSince(changed) < lag ? stale : recording }
        var sizes = [LiveSize(height: 480, width: 640, kilobytes: 32, rate: 30), LiveSize(height: 624, width: 832, kilobytes: 190, rate: 30), LiveSize(height: 768, width: 1024, kilobytes: 290, rate: 30)]
        var size = LiveSize(height: 480, width: 640, kilobytes: 32, rate: 30)
        var flowing = false                     // 取景打开以后给过画面了，这时才能换尺寸
        var busyEvery = 0                       // 每隔几次说一次“忙”
        var busyState = 0                       // 问录像状态时，头几次说“忙”
        var status: UInt16?                     // 问录像状态时就这样答，不管在不在录：回放是 2、4，长曝光降噪是 5，菜单、滑条盖着或者正在对焦是 3
        var deaf: Set<UInt16> = []              // 这些命令一概不认
        var failing: Set<UInt16> = []           // 发这些命令时，连线出错
        var mute: Set<UInt16> = []              // 这些命令照做，但是回音丢了
        var silent: Set<UInt16> = []            // 这些命令没有回音，连线从此不能再用
        var holding: ((PTPCommand) -> Bool)?    // 这样的命令到了先压着，放开了才往下走
        var stalled = false                     // 卡着一帧没送完，一直说忙。光说“开始”不管用，要先关一次
        var inMenu = false                      // 在菜单、回放里：一直说忙，退出来就好
        var ignoresSize = 0, refusesSize = 0    // 前几次换尺寸答应了却没有换，或者不答应
        var dead = false                        // 线断了
        var expired = false                     // 相机说会话没有打开
        var glitches = 0                        // 取画面时出几次错：接连两次，然后好一阵
        var turn: UInt16 = 0, pitch: Int16 = 0  // 相机怎么拿着：0 平常，1 和 3 竖着，2 倒着；镜头抬起多少，单位 0.1 度
        var frames = 0
        var picture: (Int, Int, Int) -> Data = { n, width, height in        // 第几帧、宽、高。平常给的只有开头和结尾像 JPEG，中间写着宽高
            Data([0xFF, 0xD8, 0xFF, 0xDB]) + Data("\(n) \(width)×\(height)".utf8) + Data([0xFF, 0xD9])
        }
        var delay: Duration = .zero             // 每条命令要多久
        var slow: [UInt16: Duration] = [:]      // 某几条命令要更久

        fileprivate var stale = false, changed = Date.distantPast, switched = Date.distantPast, areaWas: UInt16?, asked = 0, inside = 0
    }

    struct Unplugged: Error {}

    private let lock = NSLock()
    private var state = State()

    subscript<T>(dynamicMember key: WritableKeyPath<State, T>) -> T {
        get { lock.withLock { state[keyPath: key] } }
        _modify {                               // 改其中一项（如 settings[…] = 3）时，读和写之间不能插进别人
            lock.lock()
            defer { lock.unlock() }
            yield &state[keyPath: key]
        }
    }

    func count(_ code: UInt16, _ parameter: UInt32? = nil) -> Int { lock.withLock { state.log.filter { $0.code == code && (parameter == nil || $0.parameters.first == parameter) }.count } }

    func send(_ command: PTPCommand, data: Data?) async throws -> PTPReply {
        let delay = lock.withLock {
            state.inside += 1
            if state.inside > 1 { state.tooMany = true }
            state.log.append(command)
            return state.slow[command.code] ?? state.delay
        }
        defer { lock.withLock { state.inside -= 1 } }
        if delay > .zero { await Self.pause(delay) } else { await Task.yield() }
        while lock.withLock({ state.holding?(command) == true }) { await Self.pause(.milliseconds(1)) }
        return try lock.withLock {
            if state.dead { throw Unplugged() }
            if state.silent.contains(command.code) { throw Wire.Problem.silent(command.code) }
            if state.failing.contains(command.code) || command.code == 0x9706 && state.glitch() { throw Unplugged() }
            if state.expired { return PTPReply(code: PTPReply.notOpen) }
            let answer = state.deaf.contains(command.code) ? PTPReply(code: PTPReply.notSupported) : state.answer(command, data)
            if state.mute.contains(command.code) { throw Unplugged() }
            return answer
        }
    }

    /// 真的 USB 不会因为任务被取消就提前回来。
    private static func pause(_ time: Duration) async {
        let seconds = Double(time.components.seconds) + Double(time.components.attoseconds) / 1e18
        await withCheckedContinuation { done in DispatchQueue.global().asyncAfter(deadline: .now() + seconds) { done.resume() } }
    }

    /// 相机主动发来的一条通知。
    static func notice(_ code: UInt16) -> Data {
        var block = Data()
        block.add(UInt32(16)); block.add(UInt16(4)); block.add(code); block.add(UInt32(5)); block.add(UInt32(0xAA))
        return block
    }

    /// 一帧的样子：六段说明，然后是 JPEG。照原厂程序拼的（tests/test_tether.py 里有它拼出来的）。
    static func frame(_ jpeg: Data, turn: UInt16 = 0, pitch: Int16 = 0) -> Data {
        var head = Data()
        func block(_ id: UInt32, _ content: [UInt16], _ more: Int = 0) {
            head.add(0x1700_0000 + id); head.add(UInt32(4 + 2 * content.count + more)); head.add(UInt32(0x10001))
            content.forEach { head.add($0) }
            head.append(Data(count: more))
        }
        block(0, [])
        block(1, [180, 0])                                                                          // 画面从哪里开始
        block(2, [UInt16(truncatingIfNeeded: jpeg.count), UInt16(truncatingIfNeeded: jpeg.count >> 16)])
        block(3, [1, 0, 0xD8FF, 0, 64, 0], 64)                                                      // 直方图。里面也可能碰巧有画面的开头标记
        block(4, [turn])
        block(5, [[0, 900, 1800, -900][Int(turn) % 4], pitch].map { UInt16(bitPattern: $0) })
        return head + Data(count: 180 - head.count) + jpeg
    }
}

private extension FakeCamera.State {
    mutating func glitch() -> Bool {
        asked += 1
        guard glitches > 0, asked % 6 < 2 else { return false }
        glitches -= 1
        return true
    }

    mutating func answer(_ command: PTPCommand, _ data: Data?) -> PTPReply {
        let ok = PTPReply(code: PTPReply.ok), wrong = PTPReply(code: 0x201D)
        func reply(_ item: UInt32, _ content: Data) -> PTPReply {
            var all = Data()
            all.add(item)
            all.add(UInt32(content.count))
            return PTPReply(code: PTPReply.ok, data: all + content)
        }
        if shifting > 0, [0x9403, 0x9404, 0x9405, 0x9416].contains(command.code) { shifting -= 1; return PTPReply(code: 0x2002) }
        switch (command.code, command.parameters.first) {
        case (0x9102, 0x0001_0001?):
            defer { open = true }
            return open ? PTPReply(code: PTPReply.alreadyOpen) : ok
        case (0x9103, 0x0001_0001?): open = false; return ok
        case (0x9401, let id?): acknowledged.append(id); return ok
        case (0x9404, 0x0300_0011?): shots += 1; return card ? ok : PTPReply(code: 0x2013)
        case (0x9405, 0x0300_0024?):
            if focusing > 0 { focusing -= 1; return PTPReply(code: 0x2002) }
            focused += 1; sharp.append(spot)
            return ok
        case (0x9402, let item?):
            guard let value = settings[item], !hidden.contains(item) else { return PTPReply(code: 0x2002) }
            var now = Data()
            now.add(item == 0x0200_0072 && Date().timeIntervalSince(switched) < staleArea ? areaWas ?? value : value)
            return reply(item, now)
        case (0x9403, let item?):
            guard let data, data.count == 10, data.u32(0) == item, data.u32(4) == 2, let value = data.u16(8), settings[item] != nil else { return PTPReply(code: 0x2002) }
            if item == 0x0200_0072 {            // 手动对焦、画面放大着，一概不肯；精确对焦（3）只在单次对焦时肯
                guard settings[0x0200_0071] != 3, !magnified, [0, 1, 2, 6].contains(value) || (14...20).contains(value) || value == 3 && settings[0x0200_0071] == 4 else { return PTPReply(code: 0x2002) }
                spot = nil
            }
            settings[item] = value
            return ok
        case (0x9416, 0x0300_0026?):
            guard let data, data.count == 14, data.u32(0) == 0x0300_0026, data.u32(4) == 6, let x = data.u16(8), let y = data.u16(10), let size = data.u16(12), (13...987).contains(x), (13...987).contains(y), size <= 5 else { return wrong }
            points.append([settings[0x0200_0072] ?? 0, x, y, size])
            spot = [x, y]
            return ok
        case (0x940C, 0x0700_0011?): guard !reported else { return PTPReply(code: 0x2002) }; recording.toggle(); return ok       // 只是按一下录像键。还不算数的时候再按，照最坏的算：又停了
        case (0x940C, 0x0700_0012?): guard reported else { return PTPReply(code: 0x2002) }; recording = false; return ok
        case (0x9412, 0x0D00_0010?): (live, flowing) = (true, false); size = sizes.first ?? size; return ok
        case (0x9412, 0x0D00_0011?): (live, stalled, flowing) = (false, false, false); return ok
        case (0x9414, 0x0D80_0012?):
            var list = Data()
            list.add(UInt16(sizes.count)); list.add(UInt16(8))
            return reply(0x0D80_0012, sizes.reduce(list) { $0 + $1.bytes })
        case (0x9414, 0x0D80_0011?): return reply(0x0D80_0011, size.bytes)
        case (0x9414, 0x1200_0013?):
            if busyState > 0 { busyState -= 1; return PTPReply(code: PTPReply.busy) }
            var now = Data()
            now.add(status ?? UInt16(reported ? 1 : 0))
            return reply(0x1200_0013, now)
        case (0x9415, 0x0D80_0011?):
            guard let data, data.count == 16, data.u32(0) == 0x0D80_0011, data.u32(4) == 8, let new = LiveSize(data, at: 8), sizes.contains(new) else { return wrong }
            guard flowing else { return wrong }
            if refusesSize > 0 { refusesSize -= 1; return wrong }
            if ignoresSize > 0 { ignoresSize -= 1 } else { size = new }
            return ok
        case (0x9706, nil):
            frames += 1
            guard live, !stalled, !inMenu, busyEvery == 0 || frames % busyEvery != 0 else { return PTPReply(code: PTPReply.busy) }
            flowing = true
            return PTPReply(code: PTPReply.ok, data: FakeCamera.frame(picture(frames, Int(size.width), Int(size.width) * 9 / 16), turn: turn, pitch: pitch))
        default: return PTPReply(code: 0x2002)
        }
    }
}
