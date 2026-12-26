import SwiftUI

/// 构图框、三分线、中心十字，画在画面上。框外变暗；开着构图框时，三分线和十字都照框里算。
struct Guides: View {
    let fit: Fit, assist: Assist

    var body: some View {
        Canvas { page, _ in
            let picture = fit.frame, box = assist.ratio.map { fit.box($0.value) } ?? picture
            var lines = Path()
            func line(_ x: Double, _ y: Double, _ x2: Double, _ y2: Double) { lines.addLines([CGPoint(x: x, y: y), CGPoint(x: x2, y: y2)]) }
            if assist.ratio != nil {
                var around = Path(picture)
                around.addRect(box)
                page.fill(around, with: .color(.black.opacity(0.6)), style: FillStyle(eoFill: true))
                lines.addRect(box)
            }
            if assist.thirds {
                for part in [1.0 / 3, 2.0 / 3] {
                    line(box.minX + box.width * part, box.minY, box.minX + box.width * part, box.maxY)
                    line(box.minX, box.minY + box.height * part, box.maxX, box.minY + box.height * part)
                }
            }
            if assist.cross {
                line(box.midX - 14, box.midY, box.midX + 14, box.midY)
                line(box.midX, box.midY - 14, box.midX, box.midY + 14)
            }
            page.stroke(lines, with: .color(.black.opacity(0.4)), lineWidth: 2.5)       // 底下垫一道暗的，亮的地方也看得清
            page.stroke(lines, with: .color(.white.opacity(0.85)), lineWidth: 1)
        }
        .allowsHitTesting(false)
    }
}

/// 色标：每种颜色是什么意思，照的是哪种刻度。伪色开着它就在，免得把上过色的画面当成真的。
struct Legend: View {
    let assist: Assist

    var body: some View {
        ViewThatFits {
            HStack(spacing: 8) { scale; zones(0..<6) }
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 8) { scale; zones(0..<3) }
                HStack(spacing: 8) { zones(3..<6) }
            }
        }
        .font(.system(size: 11, weight: .medium)).lineLimit(1).padding(.horizontal, 8).padding(.vertical, 5)
        .background(.black.opacity(0.6), in: RoundedRectangle(cornerRadius: 7)).allowsHitTesting(false)
    }

    private var scale: some View { Text(assist.vlog ? "V‑Log" : "普通").foregroundStyle(accent) }

    private func zones(_ some: Range<Int>) -> some View {
        ForEach(assist.scale.zones[some], id: \.name) { zone in
            HStack(spacing: 3) {
                RoundedRectangle(cornerRadius: 2).fill(Color(red: Double(zone.color >> 16) / 255, green: Double(zone.color >> 8 & 255) / 255, blue: Double(zone.color & 255) / 255)).frame(width: 10, height: 10)
                Text(zone.name)
            }
        }
    }
}

/// 波形的小窗：横着是画面的左右，竖着是亮度，从 0 到 100%。V-Log 的黑、18% 灰、90% 白另外标出来，和伪色照同一种刻度。
struct WaveView: View {
    let wave: Screen, assist: Assist

    var body: some View {
        ZStack {
            lines([0, 0.25, 0.5, 0.75, 1], .white.opacity(0.25))
            ScreenView(screen: wave)
            if assist.vlog { lines(marks.map(\.level), accent.opacity(0.8)) }
            ForEach([0.0, 0.5, 1], id: \.self) { label("\(Int($0 * 100))", $0, .leading).foregroundStyle(.white.opacity(0.75)) }
            if assist.vlog { ForEach(marks, id: \.name) { label($0.name, $0.level, .trailing).foregroundStyle(accent) } }
        }
        .frame(maxWidth: 200).frame(height: 108).padding(4).background(.black.opacity(0.55), in: RoundedRectangle(cornerRadius: 7)).allowsHitTesting(false)
    }

    private var marks: [(name: String, level: Double)] { [("黑", 0), ("18% 灰", 0.18), ("90% 白", 0.9)].map { ($0.0, assist.scale.level($0.1)) } }

    private func lines(_ levels: [Double], _ color: Color) -> some View {
        GeometryReader { room in
            Path { path in
                for y in levels.map({ room.size.height * (1 - $0) }) { path.addLines([CGPoint(x: 0, y: y), CGPoint(x: room.size.width, y: y)]) }
            }
            .stroke(color, lineWidth: 0.5)
        }
    }

    /// 写在线的上面。最上面那条线的写在下面，不然就出去了。
    private func label(_ text: String, _ level: Double, _ side: HorizontalAlignment) -> some View {
        GeometryReader { room in
            Text(text).font(.system(size: 9, weight: .medium)).shadow(color: .black, radius: 1)
                .frame(width: room.size.width, height: 12, alignment: Alignment(horizontal: side, vertical: .center))
                .offset(y: max(0, room.size.height * (1 - level) - 12))
        }
    }
}

/// 画面辅助的面板。点了马上就变，下次打开还在。
struct AssistPanel: View {
    @ObservedObject var monitor: Monitor

    var body: some View {
        ViewThatFits(in: .vertical) {
            rows
            ScrollView { rows }             // 屏幕小、又样样都开着的时候，放不下
        }
        .frame(minWidth: 266, maxWidth: 326).padding(12).background(.black.opacity(0.8), in: RoundedRectangle(cornerRadius: 12))
        .contentShape(Rectangle()).onTapGesture {}         // 没点准时，不要当成点了面板外面
    }

    private var rows: some View {
        VStack(alignment: .leading, spacing: 7) {
            row("显示") {
                chip("伪色", monitor.assist.colors) { monitor.assist.colors.toggle() }
                chip("波形", monitor.assist.wave) { monitor.assist.wave.toggle() }
                chip("三分线", monitor.assist.thirds) { monitor.assist.thirds.toggle() }
                chip("十字", monitor.assist.cross) { monitor.assist.cross.toggle() }
                chip("填满", monitor.assist.fill) { monitor.assist.fill.toggle() }.accessibilityLabel("填满屏幕")
            }
            row("刻度") {
                chip("普通", !monitor.assist.vlog) { monitor.assist.vlog = false }
                chip("V‑Log", monitor.assist.vlog) { monitor.assist.vlog = true }
                chip("校准黑位", false) { monitor.calibrate() }.disabled(!monitor.assist.vlog).opacity(monitor.assist.vlog ? 1 : 0.4)
            }
            Text(monitor.assist.vlog ? String(format: "盖上镜头盖再校准。现在照 %.1f%% 算", monitor.assist.scale.level(0) * 100) : "相机拍 V‑Log 时，刻度也选 V‑Log")
                .font(.system(size: 11)).foregroundStyle(.secondary).padding(.leading, 48)
            row("构图框") {
                chip("无", monitor.assist.ratio == nil) { monitor.assist.ratio = nil }
                ForEach(Assist.Ratio.allCases.prefix(3), id: \.self, content: ratio)
            }
            row("") { ForEach(Assist.Ratio.allCases.dropFirst(3), id: \.self, content: ratio) }
            row("反挤压") {
                ForEach(Assist.squeezes, id: \.self) { times in
                    chip(times == 1 ? "无" : String(format: "%g×", times), monitor.assist.squeeze == times) { monitor.assist.squeeze = times }
                }
            }
        }
    }

    private func ratio(_ ratio: Assist.Ratio) -> some View { chip(ratio.rawValue, monitor.assist.ratio == ratio) { monitor.assist.ratio = ratio } }

    private func row(_ title: String, @ViewBuilder _ chips: () -> some View) -> some View {
        HStack(spacing: 6) {
            Text(title).font(.system(size: 12)).foregroundStyle(.secondary).frame(width: 42, alignment: .leading)
            chips()
        }
    }

    private func chip(_ title: String, _ on: Bool, _ act: @escaping () -> Void) -> some View {
        Button(action: act) {
            Text(title).font(.system(size: 13, weight: .medium).monospacedDigit()).lineLimit(1).minimumScaleFactor(0.8)
                .frame(maxWidth: .infinity, minHeight: 38).foregroundStyle(on ? .black : .white)
                .background(on ? accent : .white.opacity(0.15), in: RoundedRectangle(cornerRadius: 8)).contentShape(Rectangle())
        }
        .buttonStyle(.plain).accessibilityAddTraits(on ? .isSelected : [])
    }
}
