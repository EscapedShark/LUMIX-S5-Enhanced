import CoreGraphics
import Foundation

/// 画面辅助：用户开了哪几样。下次打开还在。
struct Assist: Codable, Equatable, Sendable {
    var colors = false, wave = false            // 伪色；波形
    var vlog = false                            // 这两样照哪种刻度看：V-Log，还是普通画面
    var stretched = false                       // V-Log 的 64–940 在送来的画面里拉满到了 0–255。校准黑位时量出来的
    var ratio: Ratio?, thirds = false, cross = false       // 构图框；三分线；中心十字
    var squeeze = 1.0                           // 反挤压：沿传感器的长边拉宽几倍
    var fill = false                            // 填满屏幕，裁掉多出来的边

    /// 构图框，宽比高，照眼睛看到的方向算。
    enum Ratio: String, Codable, CaseIterable, Sendable {
        case scope = "2.39:1", flat = "1.85:1", wide = "16:9", classic = "4:3", square = "1:1", post = "4:5", tall = "9:16"

        var value: Double {
            let sides = rawValue.split(separator: ":").compactMap { Double($0) }
            return sides[0] / sides[1]
        }
    }
    static let squeezes = [1, 1.33, 1.5, 1.8, 2]

    var scale: Scale { !vlog ? .normal : stretched ? .stretched : .vlog }
}

/// 亮度的刻度：多亮的东西，在送来的画面里是多少。0 是 JPEG 的 0，1 是 255。
///
/// V-Log 的曲线是松下公布的，和 tools/lut.py 的一样，算出来的是 10 位编码除以 1023。相机把它变成 8 位的 JPEG 有两种可能：照这个比例，或者把 64–940 拉满。
/// 两种在 18% 灰附近差不多，看画面分不出来；黑差得远，又好找：盖上镜头盖量一下，就知道是哪一种。
enum Scale: Sendable {
    case normal, vlog, stretched

    /// 这么亮的东西在画面里是多少。18% 灰是 0.18，白纸差不多是 0.9。
    func level(_ light: Double) -> Double {
        switch self {
        case .normal: light < 0.018 ? 4.5 * light : 1.099 * pow(light, 0.45) - 0.099
        case .vlog: light < 0.01 ? 5.6 * light + 0.125 : 0.241514 * log10(light + 0.00873) + 0.598206
        case .stretched: (Scale.vlog.level(light) * 1023 - 64) / (940 - 64)
        }
    }

    /// 比 18% 灰亮几档的地方。
    func stops(_ n: Double) -> Double { level(0.18 * exp2(n)) }

    /// 伪色的一种颜色：从多亮到多亮。
    struct Zone { let name: String, color: UInt32, range: Range<Double> }

    /// 从暗到亮。哪一种都不是的地方，照亮度画成灰的。普通画面到顶就是过曝；V-Log 到不了顶，亮出 6 档就算。
    var zones: [Zone] {
        let (near, over) = self == .normal ? (level(0.9), 0.99) : (stops(5), stops(6))
        return [Zone(name: "欠曝", color: 0x8A3FFC, range: 0..<stops(-5)), Zone(name: "很暗", color: 0x2B6CFF, range: stops(-5)..<stops(-4)), Zone(name: "18% 灰", color: 0x2FC25B, range: stops(-1 / 3)..<stops(1 / 3)),
                Zone(name: "肤色", color: 0xFF8FB3, range: stops(1 / 2)..<stops(3 / 2)), Zone(name: "快过曝", color: 0xFFD60A, range: near..<over), Zone(name: "过曝", color: 0xFF2A1F, range: over..<2)]
    }

    /// 每一级亮度画成什么颜色，照画面在内存里的排法：红、绿、蓝各一个字节，再空一个。
    var table: [UInt32] {
        let zones = zones
        return (0..<256).map { level in
            let y = UInt32(level), color = zones.first { $0.range.contains(Double(level) / 255) }?.color ?? y << 16 | y << 8 | y
            return UInt32(bigEndian: color << 8)
        }
    }

    /// 盖着镜头盖拍 V-Log，画面是一片黑位，看它落在哪里就知道是哪一种。even 是有多少地方和它差不多：不是一片，或者哪一种都不像，就没有。
    /// 拉满的那一种（7.3%）收得窄：普通画面要是用 16–235，黑在 6.3%，不能当成它。
    static func of(black: Double, even: Double) -> Scale? { even < 0.9 ? nil : [(Scale.vlog, 0.015), (.stretched, 0.009)].first { abs($0.0.level(0) - black) < $0.1 }?.0 }
}

/// 一帧画面的亮度，一个点一个字节，照 JPEG 自己的算法：红 0.299、绿 0.587、蓝 0.114。
struct Luma {
    let width: Int, height: Int, points: [UInt8]
    private let page: CGContext

    /// 画到自己的内存里。用画面自己的色彩空间，颜色一点都不换算。
    init?(_ image: CGImage) {
        let (width, height) = (image.width, image.height)
        guard let space = image.colorSpace, let page = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 4 * width, space: space, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue), let data = page.data else { return nil }
        page.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
        let colors = data.assumingMemoryBound(to: UInt32.self)
        points = Array(unsafeUninitializedCapacity: width * height) { out, count in
            for i in 0..<width * height {
                let c = UInt32(littleEndian: colors[i])
                out[i] = UInt8(truncatingIfNeeded: (19595 &* (c & 255) &+ 38470 &* (c >> 8 & 255) &+ 7471 &* (c >> 16 & 255) &+ 32768) >> 16)
            }
            count = width * height
        }
        (self.width, self.height, self.page) = (width, height, page)
    }

    /// 换成伪色的画面。
    func painted(_ scale: Scale) -> CGImage? {
        let colors = page.data!.assumingMemoryBound(to: UInt32.self)
        scale.table.withUnsafeBufferPointer { table in points.withUnsafeBufferPointer { for i in $0.indices { colors[i] = table[Int($0[i])] } } }
        return page.makeImage()
    }

    /// 居中的那个亮度，和有多少点跟它差不到 4%。
    var middle: (level: Double, even: Double) {
        var counts = [Int](repeating: 0, count: 256), below = 0
        for y in points { counts[Int(y)] += 1 }
        let half = counts.firstIndex { below += $0; return 2 * below >= points.count } ?? 0
        return (Double(half) / 255, Double(counts[max(0, half - 10)...min(255, half + 10)].reduce(0, +)) / Double(max(1, points.count)))
    }
}

/// 波形：横着是画面的左右，照眼睛看到的方向；竖着是亮度。数的是每一格里有多少个点。
struct Wave {
    static let across = 256
    let counts: [UInt32], tall: Int             // 从左到右一列接一列，一列 256 级；一列里一共有多少个点

    init(_ luma: Luma, _ turn: Turn) {
        let (width, height, across) = (luma.width, luma.height, Self.across), sideways = turn.sideways, long = sideways ? height : width
        // 送来的画面里的一列（相机竖着时是一行），转正以后在哪一列
        let columns = (0..<long).map { i in
            let at = (Double(i) + 0.5) / Double(long)
            return Int(turn.shown(sideways ? CGPoint(x: 0.5, y: at) : CGPoint(x: at, y: 0.5)).x * Double(across)) * 256
        }
        var counts = [UInt32](repeating: 0, count: across * 256)
        counts.withUnsafeMutableBufferPointer { counts in luma.points.withUnsafeBufferPointer { points in columns.withUnsafeBufferPointer { columns in
            for y in 0..<height {
                let row = y &* width
                if sideways {
                    for x in 0..<width { counts[columns[y] &+ Int(points[row &+ x])] &+= 1 }
                } else {
                    for x in 0..<width { counts[columns[x] &+ Int(points[row &+ x])] &+= 1 }
                }
            }
        } } }
        (self.counts, tall) = (counts, width * height / across)
    }

    /// 画出来：点越多越亮，没有点的地方透明。最上面一行是最亮的那一级。
    var image: CGImage? {
        guard let page = CGContext(data: nil, width: Self.across, height: 256, bitsPerComponent: 8, bytesPerRow: 4 * Self.across, space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue), let data = page.data else { return nil }
        let dots = data.assumingMemoryBound(to: UInt32.self)
        for column in 0..<Self.across {
            for level in 0..<256 {
                let count = counts[column * 256 + level], bright = count == 0 ? 0 : UInt32(255 * min(1, 0.3 + (3 * Double(count) / Double(max(1, tall))).squareRoot()))
                dots[(255 - level) * Self.across + column] = UInt32(bigEndian: (bright * 3 / 4) << 24 | bright << 16 | (bright * 4 / 5) << 8 | bright)      // 淡绿色，乘过透明度的
            }
        }
        return page.makeImage()
    }
}
