import Foundation

/// 取景画面的一种尺寸。相机报的都是 4:3，送来的画面是按画面比例裁过的，例如 1024×768 送来 1024×576。
struct LiveSize: Equatable, Sendable {
    var height, width: UInt16
    var kilobytes: UInt16               // 一帧最多大约多少 KB。S5 给三种尺寸配的是 32、190、290
    var rate: UInt16

    var pixels: Int { Int(width) * Int(height) }

    init(height: UInt16, width: UInt16, kilobytes: UInt16, rate: UInt16) {
        (self.height, self.width, self.kilobytes, self.rate) = (height, width, kilobytes, rate)
    }

    init?(_ data: Data, at: Int) {
        guard let height = data.u16(at), let width = data.u16(at + 2), let kilobytes = data.u16(at + 4), let rate = data.u16(at + 6) else { return nil }
        self.init(height: height, width: width, kilobytes: kilobytes, rate: rate)
    }

    var bytes: Data {
        var data = Data()
        for value in [height, width, kilobytes, rate] { data.add(value) }
        return data
    }
}

/// 画面要转多少才是正的。相机竖过来拍，送来的画面还是横的，每一帧的说明里写着它是怎么拿的，和写进照片文件的方向是同一个数。
///
/// 数字正好是顺时针转几个 90 度。
enum Turn: Int, Sendable {
    case level, right, over, left       // 不用转；顺时针 90 度；180 度；逆时针 90 度

    /// 转过以后，宽和高对调了。
    var sideways: Bool { self == .right || self == .left }

    static func + (one: Turn, other: Turn) -> Turn { Turn(rawValue: (one.rawValue + other.rawValue) % 4)! }

    /// 送来的画面上的一处，转过以后在哪里。左上角是 (0, 0)，右下角是 (1, 1)。
    func shown(_ place: CGPoint) -> CGPoint { Self.turned(place, rawValue) }
    /// 反过来：转过的画面上的一处，在送来的画面上是哪里。
    func sent(_ place: CGPoint) -> CGPoint { Self.turned(place, (4 - rawValue) % 4) }

    private static func turned(_ place: CGPoint, _ times: Int) -> CGPoint { (0..<times).reduce(place) { at, _ in CGPoint(x: 1 - at.y, y: at.x) } }
}

/// 相机给的一帧。
struct Frame: Equatable, Sendable {
    let jpeg: Data
    var way: UInt16?, roll: Int16?, pitch: Int16?       // 相机说自己怎么拿着：朝向；左右倾斜、俯仰，单位 0.1 度

    /// 要转多少才是正的。镜头差不多朝着正下、正上的时候，相机说的方向没有意义，手一抖就变，所以不听它的。
    var turn: Turn? { abs(Int(pitch ?? 0)) < 700 ? way.flatMap { Turn(rawValue: Int($0)) } : nil }
}

enum LumixError: Error, Equatable, CustomStringConvertible {
    case refused(String, UInt16)        // 做什么的时候，相机回答了什么。连线是好的
    case unclear                        // 问在不在录像，相机答了，可是看不出来
    case closed                         // 相机那一头的会话已经没有了，要重新连接

    var description: String {
        switch self {
        case .refused(let what, let code): "\(what)：相机答 0x\(String(code, radix: 16))"
        case .unclear: "看不出在不在录像，相机正忙，或者别的画面盖着"
        case .closed: "相机说会话没有打开"
        }
    }
}

/// 松下相机“PC(Tether)”模式的协议。编号和格式出自 libgphoto2、Tethr 和 lumix-USB-tether-monitor-android 三个开源项目，
/// 后者在 S5 上实测过。“对焦框放到画面的这一处”这几个项目里都没有，是从 S5 V2.90 固件里读出来的。对焦、拍照和录像的命令，在不在录像，tests/test_tether.py 都交给原厂程序跑过。
///
/// 只负责把一件事翻译成命令。什么时候做、出错怎么办，由 LiveSession 决定。
struct Lumix: Sendable {
    let port: any PTPPort

    enum Command {
        static let acknowledge: UInt16 = 0x9401, open: UInt16 = 0x9102, close: UInt16 = 0x9103
        static let get: UInt16 = 0x9402, set: UInt16 = 0x9403, shutter: UInt16 = 0x9404, focus: UInt16 = 0x9405, record: UInt16 = 0x940C, control: UInt16 = 0x9416
        static let live: UInt16 = 0x9412, read: UInt16 = 0x9414, write: UInt16 = 0x9415, picture: UInt16 = 0x9706
    }

    enum Item {
        static let session: UInt32 = 0x0001_0001, press: UInt32 = 0x0300_0011, focusOnce: UInt32 = 0x0300_0024
        static let recordStart: UInt32 = 0x0700_0011, recordStop: UInt32 = 0x0700_0012, recordState: UInt32 = 0x1200_0013
        static let liveStart: UInt32 = 0x0D00_0010, liveStop: UInt32 = 0x0D00_0011
        static let sizeNow: UInt32 = 0x0D80_0011, sizes: UInt32 = 0x0D80_0012
        static let aim: UInt32 = 0x0300_0026
        static let focusMode: UInt32 = 0x0200_0071, focusArea: UInt32 = 0x0200_0072, dial: UInt32 = 0x0200_0082, compensation: UInt32 = 0x0200_0062      // 相机上的设置：对焦方式、对焦区域、拨盘、曝光补偿能调多少
    }

    static let maker = 0x04DA                       // 松下的 USB 厂商编号
    /// 叫这样的名字，就是松下的相机。
    static func named(_ name: String) -> Bool { name.hasPrefix("DC-") || ["lumix", "panasonic"].contains(where: name.localizedCaseInsensitiveContains) }
    static let needsReply: UInt16 = 0xC101, saved: UInt16 = 0xC108      // 相机的通知：要回一声的；卡里多了一个文件
    static let manual: UInt16 = 3                   // 对焦方式：手动
    static let allPoints: UInt16 = 1                // 对焦区域：225 点
    static let noCard: UInt16 = 0x2013              // 相机的回答：没有存储卡

    /// 这条命令最多等多久，单位秒。取画面，相机最多想 0.3 秒就答。别的命令要等它的界面忙完才做、做完才答，正在存文件、切换模式时会晚好几秒；等不到就只能重新连接，所以宁可多等。
    static func patience(_ command: PTPCommand) -> Double { command.code == Command.picture ? 5 : 15 }

    @discardableResult
    private func ask(_ what: String, _ code: UInt16, _ item: UInt32? = nil, data: Data? = nil, accept: Set<UInt16> = []) async throws -> PTPReply {
        let reply = try await port.send(PTPCommand(code: code, parameters: item.map { [$0] } ?? []), data: data)
        if reply.code == PTPReply.notOpen { throw LumixError.closed }
        guard reply.code == PTPReply.ok || accept.contains(reply.code) else { throw LumixError.refused(what, reply.code) }
        return reply
    }

    /// 带着数据的命令，格式都一样：编号 4、长度 4、内容。
    private func send(_ what: String, _ code: UInt16, _ item: UInt32, _ content: Data) async throws {
        var data = Data()
        data.add(item)
        data.add(UInt32(content.count))
        try await ask(what, code, item, data: data + content)
    }

    /// 打开松下自己的那一层会话。PTP 本身的会话由系统负责。
    func open() async throws { try await ask("连接相机", Command.open, Item.session, accept: [PTPReply.alreadyOpen]) }
    func close() async throws { try await ask("断开相机", Command.close, Item.session) }

    func startLive() async throws { try await ask("打开取景", Command.live, Item.liveStart) }
    func stopLive() async throws { try await ask("关闭取景", Command.live, Item.liveStop) }

    /// 相机愿意给的取景尺寸。格式：编号 4、长度 4、几条 2、每条几个字节 2，然后一条一条。
    func sizes() async throws -> [LiveSize] {
        let data = try await ask("读取景尺寸", Command.read, Item.sizes).data
        guard let count = data.u16(8), let step = data.u16(10), step >= 8 else { return [] }
        return (0..<Int(count)).compactMap { LiveSize(data, at: 12 + $0 * Int(step)) }
    }

    func size() async throws -> LiveSize? {
        LiveSize(try await ask("读取景尺寸", Command.read, Item.sizeNow).data, at: 8)
    }

    /// 要等有了画面才能换。取景关着，或者刚打开、第一帧还没有来，相机一概答 0x201D（S5 上试过）。
    func choose(_ size: LiveSize) async throws { try await send("换取景尺寸", Command.write, Item.sizeNow, size.bytes) }

    enum Picture: Equatable, Sendable {
        case frame(Frame)
        case busy                       // 相机说还没有
        case refused(LumixError)        // 相机不肯给，说了为什么
        case strange(Data)              // 给了东西（也可能是空的），但里面没有画面
    }

    /// 最新的一帧。
    func picture() async throws -> Picture {
        do {
            let reply = try await ask("取画面", Command.picture, accept: [PTPReply.busy])
            if reply.code == PTPReply.busy { return .busy }
            return Self.frame(in: reply.data).map(Picture.frame) ?? .strange(reply.data)
        } catch let error as LumixError where error != .closed { return .refused(error) }
    }

    /// 一帧前面有几段说明，每段是编号 4、长度 4、内容，内容的前 4 个字节是版本（固件 0x07F6A1E4）。用到三段：
    /// 1 是画面从哪里开始，对不上时就找 JPEG 的开头标记；4 是相机怎么拿着；5 是倾斜的角度，先左右后俯仰。
    static func frame(in data: Data) -> Frame? {
        func starts(_ at: Int) -> Bool { data.u16(at) == 0xD8FF }
        func signed(_ at: Int) -> Int16? { data.u16(at).map(Int16.init(bitPattern:)) }
        var at = 0, start: Int?, frame = Frame(jpeg: data)
        while let id = data.u32(at), let length = data.u32(at + 4), id >> 16 == 0x1700 {
            switch id & 0xFFFF {
            case 1: start = data.u32(at + 12).map(Int.init)
            case 4: frame.way = data.u16(at + 12)
            case 5: (frame.roll, frame.pitch) = (signed(at + 12), signed(at + 14))
            default: break
            }
            at += 8 + Int(length)
        }
        if let place = start, !starts(place) { start = nil }
        guard let start = start ?? (0..<min(data.count, 4096)).first(where: starts) else { return nil }
        return Frame(jpeg: data.from(start), way: frame.way, roll: frame.roll, pitch: frame.pitch)
    }

    func record(_ on: Bool) async throws { try await ask(on ? "开始录像" : "停止录像", Command.record, on ? Item.recordStart : Item.recordStop) }

    /// 是不是正在录像。看不出来时没有。
    ///
    /// 相机答的不只是和否（固件 0x0655541A，发出来时 3 和 4 对调）：0 是取景，1 在录，2、4 在回放，5 在做长曝光降噪。3 是别的画面盖着，或者正忙：
    /// 没有录时打开的菜单是它，录着时打开的感光度、白平衡这些设置也是它，还没有对完焦的时候也是，所以看不出来。
    func recording() async throws -> Bool? {
        switch try await ask("读录像状态", Command.read, Item.recordState, accept: [PTPReply.busy]).data.u16(8) {
        case 1: true
        case 0, 2, 4, 5: false
        default: nil
        }
    }

    /// 按一下快门，相机过一会儿自己松开，和手按机身上的一样：先对焦再拍，自拍、连拍照相机上的设置来，照片存进相机的卡里。
    /// 返回有没有卡：没有卡，相机照样按下，只是说一声。
    func shoot() async throws -> Bool { try await ask("拍照", Command.shutter, Item.press, accept: [Self.noCard]).code != Self.noCard }

    /// 拨盘是不是在录像的档位上，那里按快门是开始录像：创意视频（5）、慢动作和快动作（12）。C1 到 C3（8、9、10）里存的两种都有可能，
    /// 看曝光补偿最多能调多少：录像 ±3 档，拍照 ±5 档。
    func isMovie() async throws -> Bool {
        switch try await value(Item.dial) {
        case 5, 12: true
        case 8, 9, 10: try await value(Item.compensation) == 0x8009
        default: false
        }
    }

    /// 对焦一次，和按一下相机的 AF ON 一样。
    func focus() async throws { try await ask("对焦", Command.focus, Item.focusOnce, accept: [PTPReply.busy]) }

    /// 把对焦框放到画面的这一处，和点相机自己的屏幕一样：从这时起相机只看这一处，直到对焦区域那项设置再写一次。左上角是 (0, 0)，右下角是 (1, 1)。
    ///
    /// 相机要的是千分之几，按送来的画面算，什么画幅都一样。贴着边的它不肯，所以往里收一点；框本来就有大小，它自己还会再收。末尾的 1 是框的大小，相机平常用的那一档。
    func aim(at place: CGPoint) async throws {
        var content = Data()
        for value in [Self.thousandth(place.x), Self.thousandth(place.y), 1] { content.add(value) }
        try await send("把对焦框放到这一处", Command.control, Item.aim, content)
    }

    private static func thousandth(_ part: CGFloat) -> UInt16 { UInt16(min(0.98, max(0.02, part)) * 1000 + 0.5) }

    /// 相机上的一项设置，都是两个字节。格式：编号 4、长度 4、内容。相机给的是它隔 0.1 秒才抄一次的副本，刚改过时还是原来那个（固件 0x065581A0）。
    func value(_ item: UInt32) async throws -> UInt16 {
        let data = try await ask("读设置", Command.get, item).data
        guard data.u32(0) == item, let value = data.u16(8) else { throw LumixError.refused("读设置，得到 \(data.head(24))", PTPReply.ok) }
        return value
    }

    func change(_ item: UInt32, to value: UInt16) async throws {
        var content = Data()
        content.add(value)
        try await send("改设置", Command.set, item, content)
    }

    /// 回一声“收到”。相机答什么都不要紧。
    func acknowledge(_ event: PTPEvent) async throws {
        _ = try await port.send(PTPCommand(code: Command.acknowledge, parameters: Array(event.parameters.prefix(1))), data: nil)
    }
}
