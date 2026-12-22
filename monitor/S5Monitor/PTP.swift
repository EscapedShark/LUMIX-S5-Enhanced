import Foundation

/// 小端读写。位置从这一段的开头算起，越界时读不到。
extension Data {
    func u16(_ at: Int) -> UInt16? {
        guard at >= 0, at + 2 <= count else { return nil }
        return UInt16(self[startIndex + at]) | UInt16(self[startIndex + at + 1]) << 8
    }

    func u32(_ at: Int) -> UInt32? {
        guard let low = u16(at), let high = u16(at + 2) else { return nil }
        return UInt32(low) | UInt32(high) << 16
    }

    mutating func add(_ value: UInt16) {
        append(UInt8(truncatingIfNeeded: value))
        append(UInt8(truncatingIfNeeded: value >> 8))
    }

    mutating func add(_ value: UInt32) {
        add(UInt16(truncatingIfNeeded: value))
        add(UInt16(truncatingIfNeeded: value >> 16))
    }

    /// 从 at 到结尾。
    func from(_ at: Int) -> Data { Data(self[(startIndex + at)...]) }
}

/// USB 上的相机命令（PTP）：一个编号，最多五个参数，可能带着数据。
struct PTPCommand: Equatable, Sendable {
    var code: UInt16
    var parameters: [UInt32] = []

    /// 系统要的整块命令：长度、类型 1、编号、第几条、参数。
    func block(number: UInt32) -> Data {
        var block = Data()
        block.add(UInt32(12 + 4 * parameters.count))
        block.add(UInt16(1))
        block.add(code)
        block.add(number)
        parameters.forEach { block.add($0) }
        return block
    }
}

/// 相机的回答：结果，以及它给的数据。
struct PTPReply: Equatable, Sendable {
    static let ok: UInt16 = 0x2001, notOpen: UInt16 = 0x2003, notSupported: UInt16 = 0x2005, busy: UInt16 = 0x2019, alreadyOpen: UInt16 = 0x201E

    var code: UInt16
    var data = Data()

    init(code: UInt16, data: Data = Data()) {
        self.code = code
        self.data = data
    }

    /// 把系统交回来的两块东西变成回答：相机的数据，和一小块结果。哪块在前，苹果的文档没写清楚，所以看哪块长得像结果（类型 3，长度也对）。
    ///
    /// 相机答“忙”的时候，系统可能同时报错，所以有结果就以结果为准；没有结果才看系统报没报错。
    static func read(_ command: PTPCommand, _ first: Data, _ second: Data, _ error: (any Error)?) throws -> PTPReply {
        func isResult(_ block: Data) -> Bool { (12...32).contains(block.count) && block.u32(0) == UInt32(block.count) && block.u16(4) == 3 }
        let (result, data) = isResult(second) ? (second, first) : isResult(first) ? (first, second) : (Data(), first.count >= second.count ? first : second)
        if result.isEmpty, let error { throw error }
        // 数据前面可能还带着 12 字节的头。
        let headed = data.count >= 12 && data.u32(0) == UInt32(data.count) && data.u16(4) == 2 && data.u16(6) == command.code
        return PTPReply(code: result.u16(6) ?? ok, data: headed ? data.from(12) : data)
    }
}

/// 相机主动发来的通知。
struct PTPEvent: Equatable, Sendable {
    var code: UInt16
    var parameters: [UInt32]

    init?(_ block: Data) {
        guard let code = block.u16(6), block.u16(4) == 4 else { return nil }
        self.code = code
        parameters = stride(from: 12, to: block.count, by: 4).compactMap { block.u32($0) }
    }
}

/// 能和相机一问一答的东西：真的 USB 连线，或者测试里的假相机。一次只能有一条命令在路上。
protocol PTPPort: AnyObject, Sendable {
    func send(_ command: PTPCommand, data: Data?) async throws -> PTPReply
}
