import Foundation

/// 一条真的 USB 连线。只管三件事：从主线程发、限时等回答、有一次没有回音就再也不用。
///
/// 没有回音时，不知道相机到底做没做。再往下发只会越来越乱，所以要重新打开会话，换一条新的连线。
final class Wire: PTPPort, @unchecked Sendable {
    typealias Done = @Sendable (Data, Data, (any Error)?) -> Void
    enum Problem: Error, Equatable, CustomStringConvertible {
        case silent(UInt16), dead

        var description: String {
            switch self {
            case .silent(let code): "命令 0x\(String(code, radix: 16)) 没有回音"
            case .dead: "连线已经不用了"
            }
        }
    }

    private let put: (_ block: Data, _ data: Data?, _ done: @escaping Done) -> Void
    private let patience: (PTPCommand) -> Double
    private let second: Double              // 测试里调快
    private let note: @Sendable (String) -> Void
    private var sent: UInt32 = 0            // 这三个只在主线程里用
    private var dead = false
    private var asked: Once?                // 最近发的那一条，等着它的回答
    private static let told = 14            // 头几条命令一来一回的样子都记下来：第一次接真相机时，只有靠它看出问题
    private static let step = 0.5           // 隔多久看一眼有没有回答，单位秒

    init(patience: @escaping (PTPCommand) -> Double = Lumix.patience, second: Double = 1, note: @escaping @Sendable (String) -> Void = { _ in },
         put: @escaping (_ block: Data, _ data: Data?, _ done: @escaping Done) -> Void) {
        (self.patience, self.second, self.note, self.put) = (patience, second, note, put)
    }

    func send(_ command: PTPCommand, data: Data?) async throws -> PTPReply {
        try await withCheckedThrowingContinuation { continuation in
            let answer = Once(continuation)
            // 从主线程发：苹果说回调在发出命令的那个线程上。
            DispatchQueue.main.async { [self] in
                guard !dead else { answer.give(.failure(Problem.dead)); return }
                sent &+= 1
                asked = answer
                let number = sent, note = note, second = second, began = Date()
                put(command.block(number: number), data) { first, last, error in
                    let reply = Result { try PTPReply.read(command, first, last, error) }, took = Date().timeIntervalSince(began)
                    if number <= Self.told { note(Self.describe(command, first, last, error, reply)) }
                    if took > second { note(String(format: "命令 0x%x 过了 %.1f 秒才答", command.code, took)) }
                    answer.give(reply)
                }
                // 从真正发出去的时候算起，所以不会有“已经不等了，命令才发出去”的事。
                watch(command, answer, Int((patience(command) / Self.step).rounded(.up)))
            }
        }
    }

    /// 线拔了，或者会话关了，不会再有回音：正在等的那条马上算没有成，不用等满。在主线程里用。
    func cut() {
        dead = true
        asked?.give(.failure(Problem.dead))
    }

    /// 一小段一小段地等，数的是 App 醒着的时间：在后台睡过去的那段不算，不然一醒来就会以为相机不理人了。
    private func watch(_ command: PTPCommand, _ answer: Once, _ left: Int) {
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.step * second) { [self] in
            guard answer.waiting else { return }
            if left > 1 { return watch(command, answer, left - 1) }
            guard answer.give(.failure(Problem.silent(command.code))) else { return }
            dead = true
            note("\(Problem.silent(command.code))")
        }
    }

    private static func describe(_ command: PTPCommand, _ first: Data, _ second: Data, _ error: (any Error)?, _ reply: Result<PTPReply, any Error>) -> String {
        let asked = ([UInt32(command.code)] + command.parameters).map { String($0, radix: 16) }.joined(separator: " ")
        let small = first.count < second.count ? first : second
        let result = (try? reply.get()).map { "答 \(String($0.code, radix: 16))" } ?? "没有认出回答"
        return "[\(asked)] \(result)，两块 \(first.count) 和 \(second.count) 字节，小的是 \(small.head(16))\(error.map { "，系统说 \($0)" } ?? "")"
    }
}

extension Data {
    /// 开头几个字节，写成十六进制。
    func head(_ n: Int) -> String { isEmpty ? "空" : prefix(n).map { String(format: "%02x", $0) }.joined(separator: " ") }
}

/// 只回答一次：谁先到算谁的。
private final class Once: @unchecked Sendable {
    private let lock = NSLock()
    private var continuation: CheckedContinuation<PTPReply, any Error>?

    init(_ continuation: CheckedContinuation<PTPReply, any Error>) { self.continuation = continuation }

    var waiting: Bool { lock.withLock { continuation != nil } }

    /// 是不是头一个。
    @discardableResult
    func give(_ result: Result<PTPReply, any Error>) -> Bool {
        let waiting = lock.withLock { defer { continuation = nil }; return continuation }
        waiting?.resume(with: result)
        return waiting != nil
    }
}
