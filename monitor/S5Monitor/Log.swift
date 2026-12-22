import Foundation
import OSLog

/// 连接记录：断开的那一刻发生了什么，事后全靠它看。写进文件，App 被系统关掉也还在；电脑上用 ./s5 monitor --log 取。
final class Log: @unchecked Sendable {
    /// 手机上放在 App 自己的文件夹里。Mac 上是从终端打开的，直接写在终端里。
    #if os(iOS)
    static let home = URL.documentsDirectory.appending(path: "link.log")
    #else
    static let home: URL? = nil
    #endif

    private let lock = NSLock(), clock = DateFormatter(), file: URL?, most: Int
    private var lines: [String], size: Int, last = ""

    init(file: URL? = Log.home, most: Int = 200_000) {
        (self.file, self.most) = (file, most)
        clock.locale = Locale(identifier: "en_US_POSIX")
        clock.dateFormat = "MM-dd HH:mm:ss.SSS"
        lines = (file.flatMap { try? String(contentsOf: $0, encoding: .utf8) } ?? "").split(separator: "\n").map(String.init)
        size = lines.reduce(0) { $0 + $1.utf8.count + 1 }
        add("—— 打开 App \(Self.version(Bundle.main.infoDictionary ?? [:]))，系统 \(ProcessInfo.processInfo.operatingSystemVersionString)")
    }

    /// 现在是哪一版：版本号，后面是装的时候写进来的提交号（tools/monitor.py）。几版的记录会混在一份里，靠它分清。
    static func version(_ about: [String: Any]) -> String {
        let build = about["S5Build"] as? String ?? ""
        return (about["CFBundleShortVersionString"] as? String ?? "?") + (build.isEmpty ? "" : "（\(build)）")
    }

    /// 和上一句一样的不重复记。
    func add(_ line: String) {
        lock.withLock {
            guard line != last else { return }
            last = line
            lines.append("\(clock.string(from: Date()))  \(line)")
            size += lines.last!.utf8.count + 1
            #if os(macOS)
            FileHandle.standardError.write(Data((lines.last! + "\n").utf8))
            #endif
            guard let file else { return }
            if size <= most, let end = try? FileHandle(forWritingTo: file) {
                defer { try? end.close() }
                _ = try? end.seekToEnd()
                try? end.write(contentsOf: Data((lines.last! + "\n").utf8))
            } else {
                if size > most { lines.removeFirst(lines.count / 2) }       // 太长了，丢掉早的一半
                size = lines.reduce(0) { $0 + $1.utf8.count + 1 }
                try? Data((lines.joined(separator: "\n") + "\n").utf8).write(to: file)
            }
        }
    }

    /// 把苹果的相机框架自己说的话抄进来。读一次要好几秒，所以只在手机认出了相机、系统却不交给 App 时才用；用的时候有人在等，不要排在别的事后面。
    func askSystem(since: Date) {
        DispatchQueue.global(qos: .userInitiated).async { [self] in
            let store = try? OSLogStore(scope: .currentProcessIdentifier)
            let said = try? store?.getEntries(at: store?.position(date: since), matching: NSPredicate(format: "subsystem == 'com.apple.imagecapture'")).prefix(60).map(\.composedMessage)
            guard let said, !said.isEmpty else { return add("系统的相机框架什么也没有说") }
            for one in said { add("系统的相机框架：" + one.split(whereSeparator: \.isWhitespace).joined(separator: " ").prefix(300)) }
        }
    }

    /// 最近的一段，拿来发给别人看。
    var recent: String { lock.withLock { lines.suffix(400).joined(separator: "\n") } }
}
