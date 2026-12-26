import Foundation

/// 手机的 USB 口上插着什么。系统没有报告相机的时候看它，分得清是线没有接通、那头没有回应，还是手机认出了相机、系统却没有交给 App。
///
/// 用的是苹果公开的 IOKit，只看名字，不打开设备。iPhone 的开发包里它没有给 Swift 的入口，所以从库里按名字找函数；找不到，或者系统不让看，就当不知道。
/// 在 iPhone 15 Pro Max、iOS 27.2 上对过：线接通了，“IOPortTransportState”里才有 USB2、USB3；认出了设备，“IOUSBHostDevice”里才有它的名字。
struct Plug: Equatable {
    let wired: Bool             // 线接通了，能传数据
    let devices: [String]       // 认出来的设备

    /// 写在“接上相机”下面的话。late：这样已经有一会儿了。
    func hint(late: Bool) -> String {
        if let camera = devices.first(where: Lumix.named) { return late ? "手机认出了 \(camera)，系统却没有把它交给 App。关开一次相机，再插一次线。" : "手机认出了 \(camera)，正在连接" }
        if let other = devices.first { return "手机上接着 \(other)，还没有看到相机。看看相机开机没有，“USB 模式”是不是 PC(Tether)。" }
        if wired { return late ? "线接通了，那头没有相机回应。看看相机开机没有，“USB 模式”是不是 PC(Tether)。" : "线接通了，正在等相机回应" }
        return "手机的 USB 口上还没有东西。已经插着线的话，拔下来，把插头翻个面再插。"
    }

    #if os(iOS)
    static func now() -> Plug? {
        guard let lines = names("IOPortTransportState"), !lines.isEmpty, let devices = names("IOUSBHostDevice") else { return nil }      // 什么都不插也有几样。一样都没有，就是这部手机不一样，不能算数
        return Plug(wired: lines.contains { $0.hasPrefix("USB") }, devices: devices)
    }

    private static let library = dlopen("/System/Library/Frameworks/IOKit.framework/IOKit", RTLD_LAZY)
    private static func find<T>(_ name: String, as type: T.Type) -> T? { dlsym(library, name).map { unsafeBitCast($0, to: type) } }
    private static let matching = find("IOServiceMatching", as: (@convention(c) (UnsafePointer<CChar>) -> Unmanaged<CFMutableDictionary>?).self)
    private static let search = find("IOServiceGetMatchingServices", as: (@convention(c) (UInt32, Unmanaged<CFMutableDictionary>?, UnsafeMutablePointer<UInt32>) -> Int32).self)
    private static let next = find("IOIteratorNext", as: (@convention(c) (UInt32) -> UInt32).self)
    private static let name = find("IORegistryEntryGetName", as: (@convention(c) (UInt32, UnsafeMutablePointer<CChar>) -> Int32).self)
    private static let release = find("IOObjectRelease", as: (@convention(c) (UInt32) -> Int32).self)

    /// 某一类东西现在有哪些。
    private static func names(_ kind: String) -> [String]? {
        guard let matching, let search, let next, let name, let release else { return nil }
        var all: UInt32 = 0
        guard search(0, matching(kind), &all) == 0 else { return nil }
        defer { _ = release(all) }
        var found: [String] = []
        while case let one = next(all), one != 0 {
            var text = [CChar](repeating: 0, count: 128)
            if name(one, &text) == 0 { found.append(text.withUnsafeBufferPointer { String(cString: $0.baseAddress!) }) }
            _ = release(one)
        }
        return found
    }
    #else
    static func now() -> Plug? { nil }      // Mac 上插着一大堆别的东西，看终端里“看见设备”那几行就够了
    #endif
}
