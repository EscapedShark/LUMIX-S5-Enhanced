import SwiftUI

/// 用数据线把 S5 的取景画面送到 iPhone 上看。Mac 上也能跑，用来先确认相机这一头是通的（./s5 monitor）。
@main
struct S5MonitorApp: App {
    init() {
        #if os(macOS)
        NSApplication.shared.setActivationPolicy(.regular)      // 直接运行的程序，默认没有窗口和菜单栏
        NSApplication.shared.activate(ignoringOtherApps: true)
        #endif
    }

    var body: some Scene {
        #if os(macOS)
        Window("S5 监视器", id: "monitor") { MonitorView().frame(minWidth: 320, minHeight: 320) }       // 只能有一个：两个窗口会抢同一台相机
        #else
        WindowGroup { MonitorView() }
        #endif
    }
}
