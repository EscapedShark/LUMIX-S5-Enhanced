// 逐帧在录像里找脸，量脸上糊多少。由 tools/focusfilm.py 编译和调用，不单独使用。只解码，不压缩。
//   face 视频  → 表格：帧，秒，画面宽，脸的左、上、宽、高，信心，转头、点头、歪头几度，横、纵、两条斜的方向上各糊多少像素，用了多少条边，两眼距离，眼睛一带的亮度
//
// 糊多少和画面的反差无关：同一块画面再糊一次，看边缘的坡度变缓几成。四个方向分开量：没有对上焦，四个方向一样糊；人往一边动，只糊那一个方向。
import AVFoundation
import Accelerate
import Foundation
import Vision

func fail(_ text: String) -> Never {
    FileHandle.standardError.write((text + "\n").data(using: .utf8)!)
    exit(1)
}

/// 高斯模糊。s 是标准差，像素。
func gauss(_ picture: [Float], _ w: Int, _ h: Int, _ s: Float) -> [Float] {
    let reach = Int(ceil(3 * s))
    var kernel = (-reach...reach).map { exp(-Float($0 * $0) / (2 * s * s)) }
    let sum = kernel.reduce(0, +)
    kernel = kernel.map { $0 / sum }
    var out = [Float](repeating: 0, count: w * h)
    picture.withUnsafeBufferPointer { from in
        out.withUnsafeMutableBufferPointer { to in
            var a = vImage_Buffer(data: UnsafeMutableRawPointer(mutating: from.baseAddress!), height: vImagePixelCount(h), width: vImagePixelCount(w), rowBytes: w * 4)
            var b = vImage_Buffer(data: to.baseAddress!, height: vImagePixelCount(h), width: vImagePixelCount(w), rowBytes: w * 4)
            vImageSepConvolve_PlanarF(&a, &b, nil, 0, 0, kernel, UInt32(kernel.count), kernel, UInt32(kernel.count), 0, 0, vImage_Flags(kvImageEdgeExtend))
        }
    }
    return out
}

/// 一块画面里最实的那些边有多糊：四个方向各一个标准差，边太少是 -1；和用了多少条边。
/// 糊了 sigma 的边，再用 s 糊一次，最陡的地方正比于 1/sqrt(sigma² + s²)。用两个 s 各量一次，一除，反差就约掉了。unit 是尺子的大小。
func blur(_ picture: [Float], _ w: Int, _ h: Int, _ unit: Float) -> ([Float], Int) {
    let fine = blur(picture, w, h, ruler: unit), good = fine.0.filter { $0 >= 0 }
    if good.isEmpty || good.min()! < 0.9 * unit { return fine }
    let wide = blur(picture, w, h, ruler: unit * 2)             // 糊得多时，换大一倍的尺子再量
    return wide.0.contains(-1) ? fine : (zip(fine.0, wide.0).map { max($0, $1) }, wide.1)
}

func blur(_ picture: [Float], _ w: Int, _ h: Int, ruler unit: Float) -> ([Float], Int) {
    let s1 = unit, s2 = 2.2 * unit, edge = Int(ceil(s2)) + 2
    if w < 4 * edge || h < 4 * edge { return ([-1, -1, -1, -1], 0) }
    let p = gauss(picture, w, h, s1), q = gauss(picture, w, h, s2)
    var out = [Float](), used = 0
    for (dx, dy) in [(1, 0), (0, 1), (1, 1), (1, -1)] {
        let apart = Float(dx * dx + dy * dy).squareRoot() * 2, step = dy * w + dx
        var slopes = [(Float, Float)]()
        for y in edge..<(h - edge) {
            for x in edge..<(w - edge) {
                let i = y * w + x, slope = q[i + step] - q[i - step], steep = abs(slope)
                if steep < abs(q[i + 2 * step] - q[i]) || steep < abs(q[i] - q[i - 2 * step]) { continue }      // 只取这个方向上最陡的一点。挑边用糊得多的那一份，噪点不容易混进来
                var sharp: Float = 0
                for k in -1...1 {
                    let v = p[i + (k + 1) * step] - p[i + (k - 1) * step]
                    if (v > 0) == (slope > 0) { sharp = max(sharp, abs(v)) }
                }
                slopes.append((steep / apart, sharp / apart))
            }
        }
        slopes.sort { $0.0 > $1.0 }
        let top = slopes.prefix(max(24, slopes.count / 10)).filter { $0.0 > 0.8 }
        if top.count < 16 { out.append(-1); continue }
        let spots = top.map { steep, sharp -> Float in
            let r = max(sharp / steep, 1.002), r2 = r * r
            return max(0, (s2 * s2 - r2 * s1 * s1) / (r2 - 1)).squareRoot()
        }.sorted()
        out.append(spots[spots.count * 2 / 5])
        used = max(used, top.count)
    }
    return (out, used)
}

guard CommandLine.arguments.count == 2 else { fail("用法：face 视频") }
let asset = AVURLAsset(url: URL(fileURLWithPath: CommandLine.arguments[1]))
let ready = DispatchSemaphore(value: 0)
var track: AVAssetTrack?
asset.loadTracks(withMediaType: .video) { tracks, _ in
    track = tracks?.first
    ready.signal()
}
ready.wait()
guard let track else { fail("里面没有画面") }
guard let reader = try? AVAssetReader(asset: asset) else { fail("打不开") }
let output = AVAssetReaderTrackOutput(track: track, outputSettings: [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr8BiPlanarFullRange])
output.alwaysCopiesSampleData = false
reader.add(output)
guard reader.startReading() else { fail(reader.error?.localizedDescription ?? "解不开") }

let finder = VNSequenceRequestHandler()
var last = CGRect.null
var n = 0
print("n,t,across,x,y,w,h,conf,yaw,pitch,roll,b0,b90,b45,b135,edges,eyes,mean")
while let sample = output.copyNextSampleBuffer() {
    guard let picture = CMSampleBufferGetImageBuffer(sample) else { continue }
    autoreleasepool {
        let t = CMSampleBufferGetPresentationTimeStamp(sample).seconds
        CVPixelBufferLockBaseAddress(picture, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(picture, .readOnly) }
        let w = CVPixelBufferGetWidthOfPlane(picture, 0), h = CVPixelBufferGetHeightOfPlane(picture, 0), row = CVPixelBufferGetBytesPerRowOfPlane(picture, 0)
        let light = CVPixelBufferGetBaseAddressOfPlane(picture, 0)!.assumingMemoryBound(to: UInt8.self)
        let request = VNDetectFaceLandmarksRequest()
        request.revision = VNDetectFaceLandmarksRequestRevision3
        try? finder.perform([request], on: picture)
        // 有几张脸时，跟着上一帧那张；头一次取最大的
        func apart(_ r: CGRect) -> CGFloat { last.isNull ? -r.width : hypot(r.midX - last.midX, r.midY - last.midY) }
        guard let face = (request.results ?? []).min(by: { apart($0.boundingBox) < apart($1.boundingBox) }) else {
            print("\(n),\(String(format: "%.5f", t)),\(w),,,,,0,,,,,,,,,,")
            return
        }
        last = face.boundingBox
        let size = CGSize(width: w, height: h)
        let box = CGRect(x: last.minX * size.width, y: (1 - last.maxY) * size.height, width: last.width * size.width, height: last.height * size.height)
        // 只量眼睛一带：以两眼的距离为准，往外放一点。找不到眼睛就取脸的上半部
        var part = CGRect(x: box.minX + box.width * 0.1, y: box.minY + box.height * 0.2, width: box.width * 0.8, height: box.height * 0.32), eyes = 0.0
        if let left = face.landmarks?.leftEye?.pointsInImage(imageSize: size), let right = face.landmarks?.rightEye?.pointsInImage(imageSize: size), !left.isEmpty, !right.isEmpty {
            let middle = { (p: [CGPoint]) in CGPoint(x: p.map(\.x).reduce(0, +) / CGFloat(p.count), y: size.height - p.map(\.y).reduce(0, +) / CGFloat(p.count)) }
            let a = middle(left), b = middle(right), d = hypot(a.x - b.x, a.y - b.y)
            eyes = Double(d)
            part = CGRect(x: min(a.x, b.x) - d * 0.45, y: min(a.y, b.y) - d * 0.4, width: abs(a.x - b.x) + d * 0.9, height: abs(a.y - b.y) + d * 0.8)
        }
        part = part.intersection(CGRect(origin: .zero, size: size)).integral
        var gray = [Float](), sum: Float = 0
        let wide = part.isNull ? 0 : min(Int(part.width), w - Int(part.minX)), high = part.isNull ? 0 : min(Int(part.height), h - Int(part.minY))
        if wide > 0 && high > 0 {
            gray.reserveCapacity(wide * high)
            for y in Int(part.minY)..<Int(part.minY) + high {
                for x in Int(part.minX)..<Int(part.minX) + wide {
                    let v = Float(light[y * row + x])
                    gray.append(v)
                    sum += v
                }
            }
        }
        let (four, used) = blur(gray, wide, high, Float(w) / 1920)
        let degrees = { (v: NSNumber?) in v.map { String(format: "%.1f", $0.doubleValue * 180 / .pi) } ?? "" }
        let columns = ["\(n)", String(format: "%.5f", t), "\(w)", "\(Int(box.minX))", "\(Int(box.minY))", String(format: "%.1f", box.width), String(format: "%.1f", box.height), String(format: "%.2f", face.confidence),
                       degrees(face.yaw), degrees(face.pitch), degrees(face.roll)] + four.map { String(format: "%.3f", $0) } + ["\(used)", String(format: "%.1f", eyes), String(format: "%.1f", sum / Float(max(1, wide * high)))]
        print(columns.joined(separator: ","))
    }
    n += 1
}
if reader.status == .failed { fail(reader.error?.localizedDescription ?? "读到一半出错") }
