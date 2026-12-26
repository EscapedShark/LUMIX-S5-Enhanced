import ImageCaptureCore

/// 假的系统相机对象，和 ImageCaptureCore 交给我们的同一种。会话怎么开、怎么关由每项测试安排；命令的字节解开以后交给假相机回答。
final class FakeDevice: ICCameraDevice {
    typealias Done = (Error?) -> Void

    let inside: FakeCamera
    var title = "DC-S5", kind = ICDeviceTransport.transportTypeUSB.rawValue, maker = Int32(Lumix.maker), files = 0
    var isOpen = false
    var opening: (FakeDevice, @escaping Done) -> Void = { $0.isOpen = true; $1(nil) }
    var closing: (FakeDevice, @escaping Done) -> Void = { $0.isOpen = false; $1(nil) }
    var busyWhenQuick = false                   // 要求了“优先联机”，系统却没有理会：还在看存储卡，命令一概不收
    private(set) var quick: [Bool] = []         // 每次打开，有没有要求“优先联机”

    init(_ inside: FakeCamera = FakeCamera()) {
        self.inside = inside
        super.init()
    }

    override var name: String? { title }
    override var transportType: String? { kind }
    override var usbVendorID: Int32 { kind == ICDeviceTransport.transportTypeUSB.rawValue ? maker : 0 }
    override var usbProductID: Int32 { 0x2382 }
    override var hasOpenSession: Bool { isOpen }
    override var capabilities: [String] { [ICDeviceCapability.cameraDeviceCanAcceptPTPCommands.rawValue] }
    override var mediaFiles: [ICCameraItem]? { (0..<files).map { _ in ICCameraItem() } }
    override var contentCatalogPercentCompleted: Int { 0 }

    override func requestOpenSession(options: [ICSessionOptions: Any]? = nil, completion: @escaping Done) {
        quick.append(options != nil)
        opening(self, completion)
    }

    override func requestCloseSession(options: [ICSessionOptions: Any]? = nil, completion: @escaping Done) { closing(self, completion) }

    override func requestSendPTPCommand(_ command: Data, outData: Data?, completion: @escaping (Data, Data, Error?) -> Void) {
        guard isOpen, !(busyWhenQuick && quick.last == true), let code = command.u16(6), let number = command.u32(8), command.u32(0) == UInt32(command.count) else {
            return completion(Data(), Data(), FakeCamera.Unplugged())
        }
        let asked = PTPCommand(code: code, parameters: stride(from: 12, to: command.count, by: 4).compactMap { command.u32($0) })
        Task { @MainActor in
            do {
                let reply = try await inside.send(asked, data: outData)
                var result = Data()
                result.add(UInt32(12)); result.add(UInt16(3)); result.add(reply.code); result.add(number)
                completion(reply.data, result, nil)
            } catch { completion(Data(), Data(), error) }
        }
    }
}
