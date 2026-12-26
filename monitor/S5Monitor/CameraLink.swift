import Foundation
import ImageCaptureCore

/// 用苹果的 ImageCaptureCore 找相机、发命令。iPhone 和 Mac 是同一套，所以可以先在 Mac 上试通。
///
/// 系统会先打开 PTP 会话，然后才轮到我们。它本来还要把存储卡上的文件看一遍，照片多时要等很久，所以请它跳过。
final class CameraLink: NSObject {
    enum Change {
        case preparing(String)          // 看见了相机，正在做什么
        case ready(Wire, String)        // 可以发命令了
        case event(PTPEvent)
        case closed                     // 会话自己关了，线还插着
        case resumed                    // App 回到前台，系统又让发命令了
        case gone
        case problem(String)
    }

    /// 开会话时的选项“优先联机”：不看存储卡，开好就能发命令。苹果没有写进文档，系统库里有（iOS 和 macOS 的 27.0 都核对过）；
    /// 哪个版本没有它，或者用了它没有画面，就照旧等系统看完。
    static let tethering: [ICSessionOptions: Any]? = {
        let name = "ICEnumerationPrioritizeTethering", everywhere = UnsafeMutableRawPointer(bitPattern: -2)      // 在所有已载入的库里找
        return dlsym(everywhere, name) == nil ? nil : [ICSessionOptions(rawValue: name): true]
    }()
    private static let skipped = "优先联机，不看存储卡", forbidden = "没有控制相机的许可。到手机的“设置 → App → S5 监视器”里打开（iOS 17 是“设置 → S5 监视器”），再回来。"

    private let browser = ICDeviceBrowser()
    private let change: (Change) -> Void
    private let note: @Sendable (String) -> Void
    private let second: Double          // 测试里调快
    private var camera: ICCameraDevice?
    private var storage: ICDevice?      // 看见的只是一张存储卡
    private var wire: Wire?             // 交出去的那条连线
    private var allowed = true          // 用户没有拒绝控制相机
    private var handedOver = false
    private var plain = false, good: Bool?      // 这一次是不是照系统平常的办法打开的；哪种办法出过画面
    private var refusals = 0            // 连着几次打不开会话
    private var turn = 0                // 第几次打开。早先那次留下的定时器和回音认出不是自己，就不动手
    private var strange = 0             // 收到过几条认不出来的通知
    private(set) var suspended = false  // App 在后台，系统不让发命令

    init(change: @escaping (Change) -> Void, note: @escaping @Sendable (String) -> Void, second: Double = 1) {
        self.change = change
        self.note = note
        self.second = second
        super.init()
        browser.delegate = self
        browser.browsedDeviceTypeMask = ICDeviceTypeMask(rawValue: ICDeviceTypeMask.camera.rawValue | ICDeviceLocationTypeMask.local.rawValue) ?? .camera
    }

    func start() {
        browser.start()
        #if os(iOS)
        // 两种许可都问一遍。不等回答就开始找：有的系统版本要到插上相机才问，等的话就永远不开始了。
        // 模拟器里没有这两个函数，直接调用会闪退。
        guard browser.responds(to: #selector(ICDeviceBrowser.requestContentsAuthorization(completion:))) else { return note("这个系统不用问许可") }
        browser.requestContentsAuthorization { [weak self] contents in
            self?.browser.requestControlAuthorization { control in
                onMain {
                    self?.note("许可：看内容 \(contents.rawValue)，控制相机 \(control.rawValue)")
                    self?.permitted(control != .denied && control != .restricted)
                }
            }
        }
        #endif
    }

    /// 用户答应了没有。相机多半在用户回答之前就插上了，那时打开的不算数，要重来。
    func permitted(_ yes: Bool) {
        allowed = yes
        if !yes {
            turn += 1                   // 正在开的那次作废
            change(.problem(Self.forbidden))
        } else if camera != nil, !handedOver {
            reopen()
        }
    }

    /// 有画面了：记住这一次是怎么打开的，以后都这样开。
    func worked() { good = plain }

    /// 重新来过：关掉会话再打开。关的时候系统没有回音，也照样往下走。
    ///
    /// failures：连着几次没有成。从第二次起换一种办法，不用“优先联机”，照系统平常的来；已经知道哪种管用就不换：平常的办法要先看完存储卡，照片多时要等很久。
    func reopen(after failures: Int = 1) {
        guard let camera else { return }
        guard allowed else { return change(.problem(Self.forbidden)) }
        handedOver = false
        turn += 1
        let go = { [weak self, turn] in
            guard let self, self.turn == turn else { return }
            open(camera, good ?? (failures > 1))
        }
        func after(_ seconds: Double) { DispatchQueue.main.asyncAfter(deadline: .now() + seconds * second, execute: go) }
        guard camera.hasOpenSession else { return after(0.7) }
        camera.requestCloseSession(options: nil) { _ in onMain { after(0.7) } }
        after(4)
    }

    private func open(_ device: ICCameraDevice, _ plain: Bool) {
        guard device === camera, allowed else { return }
        turn += 1
        self.plain = plain
        device.delegate = self
        let options = plain ? nil : Self.tethering, old = device.hasOpenSession
        device.requestOpenSession(options: options) { [weak self, turn] error in
            onMain { if self?.turn == turn { self?.opened(device, error, quick: options != nil) } }
        }
        watch(device, turn, quick: options != nil, old: old)
    }

    /// 每秒看一眼，免得哪个回音没来就一直停在那里。用了“优先联机”，会话开着就能用。没有用，系统要先把存储卡看一遍，才轮到我们发命令：
    /// 卡上东西多就要等，看得到进展就一直等。10 秒没有动静，就不再等回音，直接试。
    ///
    /// old 为真：现在开着的还是上一次那个会话，系统正在关它，不能当成这一次的。
    private func watch(_ device: ICCameraDevice, _ mine: Int, quick: Bool, old: Bool, files: Int = 0, quiet: Int = 0) {
        DispatchQueue.main.asyncAfter(deadline: .now() + second) { [weak self] in
            guard let self, turn == mine, !handedOver else { return }
            let old = old && device.hasOpenSession
            if quick, !old, handOver(device, Self.skipped) { return }
            let now = device.mediaFiles?.count ?? 0
            if now != files { change(.preparing("系统在看相机存储卡上的文件（\(now) 个），看完就有画面")) }
            guard now == files, quiet >= 9 else { return watch(device, mine, quick: quick, old: old, files: now, quiet: now == files ? quiet + 1 : 0) }
            note("等了 10 秒没有动静。会话\(device.hasOpenSession ? "开着" : "没有打开")，目录看了 \(device.contentCatalogPercentCompleted)%")
            if handOver(device, "不等了") { return }
            change(.problem("相机没有答应连接。拔下线，关开一次相机再插。"))
            reopen(after: 2)
        }
    }

    /// 只有会话真的开着才交出去：早先那次会话迟到的通知不能算数。返回交出去了没有。
    @discardableResult
    private func handOver(_ device: ICCameraDevice, _ why: String) -> Bool {
        guard device === camera, allowed, !handedOver, device.hasOpenSession else { return false }
        handedOver = true
        refusals = 0
        note("相机准备好了（\(why)）。它会：\(device.capabilities.joined(separator: "、"))")
        let wire = Wire(second: second, note: note) { block, data, done in device.requestSendPTPCommand(block, outData: data, completion: done) }
        self.wire = wire
        change(.ready(wire, device.name ?? "相机"))
        return true
    }
}

/// 苹果说回调都在主线程，但相机发来的通知那几个没有写明，所以都过一遍。
private func onMain(_ body: @escaping () -> Void) {
    if Thread.isMainThread { body() } else { DispatchQueue.main.async(execute: body) }
}

extension CameraLink: ICDeviceBrowserDelegate, ICCameraDeviceDelegate {
    func deviceBrowser(_ browser: ICDeviceBrowser, didAdd device: ICDevice, moreComing: Bool) { onMain { self.saw(device) } }
    func deviceBrowser(_ browser: ICDeviceBrowser, didRemove device: ICDevice, moreGoing: Bool) { onMain { self.lost(device) } }
    func deviceDidBecomeReady(withCompleteContentCatalog device: ICCameraDevice) { onMain { self.handOver(device, "目录已看完") } }
    func cameraDevice(_ camera: ICCameraDevice, didReceivePTPEvent eventData: Data) { onMain { self.heard(eventData) } }

    private func saw(_ device: ICDevice) {
        let name = device.name ?? "没有名字", maker = Int(device.usbVendorID)
        // 记录会发给别人看，别的设备叫什么（常常带着人名）不写进去。存储卡没有厂商编号，名字留着：相机选成了 PC(Storage) 却没有认出来时，要靠它查。
        note("看见设备：\([0, Lumix.maker].contains(maker) ? name : "别的设备")，编号 \(String(maker, radix: 16)):\(String(device.usbProductID, radix: 16))，方式 \(device.transportType ?? "?")")
        // 别的设备也会列出来，例如插在 Mac 上的 iPhone、读卡器。
        guard maker == Lumix.maker || Lumix.named(name), camera == nil, let found = device as? ICCameraDevice else { return }
        guard allowed else { return change(.problem(Self.forbidden)) }
        if found.transportType == ICDeviceTransport.transportTypeMassStorage.rawValue {
            storage = found             // 相机选成了 PC(Storage)，或者只是 Mac 的读卡器里插着它的卡：系统给的信息一样，分不出来
            change(.problem("只看见一张存储卡，没有看见相机。相机已经接上的话，把它菜单里的“USB 模式”改成 PC(Tether)，再插一次线。"))
            return
        }
        camera = found
        refusals = 0
        change(.preparing("找到了 \(name)，正在连接"))
        open(found, good ?? false)
    }

    private func lost(_ device: ICDevice) {
        if device === storage {
            storage = nil
            if camera == nil { change(.gone) }
        }
        guard device === camera else { return }
        note("相机不见了")
        camera = nil
        handedOver = false
        turn += 1                       // 正在开的那次作废，不然过 10 秒会说相机没有答应
        wire?.cut()
        change(.gone)
    }

    /// 相机发来了通知。认不出格式的也记下，不然“拍好了”没出来时，分不清是没有来还是没认出来。只记头几条，免得把记录挤满。
    private func heard(_ block: Data) {
        if let event = PTPEvent(block) { return change(.event(event)) }
        strange += 1
        if strange <= 20 { note("相机发来的通知认不出来，\(block.count) 字节，开头是 \(block.head(40))") }
    }

    private func opened(_ device: ICCameraDevice, _ error: Error?, quick: Bool) {
        guard device === camera, !handedOver else { return }        // 已经在用了，迟到的回音不算
        if let error {
            refusals += 1
            note("会话没有打开，第 \(refusals) 次：\(error)")
            // 线刚插好、上一次会话还没收拾完，都可能打不开，过一会儿就好。连着三次才说出来，之后照样隔一阵试一次。
            if refusals >= 3 { return change(.problem("连不上相机。拔下线，关开一次相机再插。")) }
            return reopen(after: refusals)
        }
        note("会话已打开")
        if quick { handOver(device, Self.skipped) }
    }

    /// 系统暂停、恢复和相机的通信。App 切到后台过一会儿就暂停，会话还开着；这时发命令没有回音，所以要等恢复了再发。
    func suspend(_ on: Bool) {
        note(on ? "系统暂停了和相机的通信" : "系统恢复了和相机的通信")
        suspended = on
        if !on { change(.resumed) }
    }

    /// 会话关了。不是我们自己要关的，就得重新打开。
    private func closed(_ device: ICDevice, _ error: Error?) {
        let ours = device !== camera || !handedOver || device.hasOpenSession
        note("会话\(ours ? "已关闭" : "自己关了")\(error.map { "：\($0)" } ?? "")")
        guard !ours else { return }
        handedOver = false
        wire?.cut()
        change(.closed)
    }

    #if os(iOS)
    func deviceBrowserDidSuspendOperations(_ browser: ICDeviceBrowser) { onMain { self.suspend(true) } }
    func deviceBrowserDidCancelSuspendOperations(_ browser: ICDeviceBrowser) { onMain { self.suspend(false) } }
    func deviceBrowserDidResumeOperations(_ browser: ICDeviceBrowser) { onMain { self.suspend(false) } }
    #endif
    func device(_ device: ICDevice, didEncounterError error: Error?) { note("系统报告：\(error.map { "\($0)" } ?? "没有说明")") }
    func device(_ device: ICDevice, didCloseSessionWithError error: Error?) { onMain { self.closed(device, error) } }
    func device(_ device: ICDevice, didOpenSessionWithError error: Error?) {}       // 打开的结果由 requestOpenSession 直接告诉我们
    func didRemove(_ device: ICDevice) {}

    // 下面这些和存储卡上的文件有关，用不到，但苹果要求写上。
    func cameraDevice(_ camera: ICCameraDevice, didAdd items: [ICCameraItem]) {}
    func cameraDevice(_ camera: ICCameraDevice, didRemove items: [ICCameraItem]) {}
    func cameraDevice(_ camera: ICCameraDevice, didRenameItems items: [ICCameraItem]) {}
    func cameraDevice(_ camera: ICCameraDevice, didReceiveThumbnail thumbnail: CGImage?, for item: ICCameraItem, error: Error?) {}
    func cameraDevice(_ camera: ICCameraDevice, didReceiveMetadata metadata: [AnyHashable: Any]?, for item: ICCameraItem, error: Error?) {}
    func cameraDeviceDidChangeCapability(_ camera: ICCameraDevice) {}
    func cameraDeviceDidRemoveAccessRestriction(_ device: ICDevice) {}
    func cameraDeviceDidEnableAccessRestriction(_ device: ICDevice) {}
}
