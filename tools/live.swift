// 实况照片里要用到苹果框架的部分。由 tools/live.py 编译和调用，不单独使用。
//   live make 视频 静帧时刻（秒，-1 为正中间） 标识 输出.MOV 静帧.JPG（或 -） 输出.MP4（或 -）
//   live judge 照片 视频
import AppKit
import AVFoundation
import CoreImage
import Photos
import UniformTypeIdentifiers

let longest = 3.0       // 实况照片的视频最长几秒，静帧尽量在正中间

func fail(_ text: String) -> Never {
    FileHandle.standardError.write((text + "\n").data(using: .utf8)!)
    exit(1)
}

func item(_ key: String, _ value: Any, _ type: String) -> AVMetadataItem {
    let m = AVMutableMetadataItem()
    m.keySpace = .quickTimeMetadata
    m.key = key as NSString
    m.value = value as? NSCopying & NSObjectProtocol
    m.dataType = type
    return m
}

/// 把 range 这一段原样搬进新文件，不重新压缩。identifier 不为空时写成实况照片的视频。
func copy(_ asset: AVAsset, _ range: CMTimeRange, to url: URL, type: AVFileType, identifier: String?, still: CMTime) async throws {
    try? FileManager.default.removeItem(at: url)
    let reader = try AVAssetReader(asset: asset), writer = try AVAssetWriter(outputURL: url, fileType: type)
    reader.timeRange = range
    var pairs: [(AVAssetReaderTrackOutput, AVAssetWriterInput)] = []
    for track in try await asset.load(.tracks) where track.mediaType == .video || track.mediaType == .audio {
        let output = AVAssetReaderTrackOutput(track: track, outputSettings: nil)
        output.alwaysCopiesSampleData = false
        let input = AVAssetWriterInput(mediaType: track.mediaType, outputSettings: nil, sourceFormatHint: try await track.load(.formatDescriptions).first)
        if track.mediaType == .video { input.transform = try await track.load(.preferredTransform) }
        guard reader.canAdd(output), writer.canAdd(input) else { fail("这段视频的编码放不进 \(url.pathExtension) 文件") }
        reader.add(output)
        writer.add(input)
        pairs.append((output, input))
    }
    var marker: (AVAssetWriterInput, AVAssetWriterInputMetadataAdaptor)?
    if let identifier {
        writer.metadata = [item("com.apple.quicktime.content.identifier", identifier, "com.apple.metadata.datatype.UTF-8")]
        let spec = [kCMMetadataFormatDescriptionMetadataSpecificationKey_Identifier: "mdta/com.apple.quicktime.still-image-time",
                    kCMMetadataFormatDescriptionMetadataSpecificationKey_DataType: "com.apple.metadata.datatype.int8"] as CFDictionary
        var format: CMFormatDescription?
        CMMetadataFormatDescriptionCreateWithMetadataSpecifications(allocator: nil, metadataType: kCMMetadataFormatType_Boxed, metadataSpecifications: [spec] as CFArray, formatDescriptionOut: &format)
        let input = AVAssetWriterInput(mediaType: .metadata, outputSettings: nil, sourceFormatHint: format)
        marker = (input, AVAssetWriterInputMetadataAdaptor(assetWriterInput: input))
        writer.add(input)
    }
    guard writer.startWriting(), reader.startReading() else { fail("打不开：\((writer.error ?? reader.error)?.localizedDescription ?? "原因不明")") }
    writer.startSession(atSourceTime: range.start)
    if let (input, adaptor) = marker {
        adaptor.append(AVTimedMetadataGroup(items: [item("com.apple.quicktime.still-image-time", 0, "com.apple.metadata.datatype.int8")],
                                            timeRange: CMTimeRange(start: still, duration: CMTime(value: 1, timescale: 100))))
        input.markAsFinished()
    }
    var open = Array(pairs.indices)
    while !open.isEmpty {
        for i in open where pairs[i].1.isReadyForMoreMediaData {
            if let sample = pairs[i].0.copyNextSampleBuffer() {
                if !pairs[i].1.append(sample) { fail("写不进去：\(writer.error?.localizedDescription ?? "原因不明")") }
            } else {
                pairs[i].1.markAsFinished()
                open.removeAll { $0 == i }
            }
        }
        try await Task.sleep(nanoseconds: 200_000)
    }
    writer.endSession(atSourceTime: range.end)
    await writer.finishWriting()
    if reader.status != .completed || writer.status != .completed { fail("没有写完：\((writer.error ?? reader.error)?.localizedDescription ?? "原因不明")") }
}

/// 取一帧存成 JPEG，颜色换算到 sRGB。
func grab(_ asset: AVAsset, _ at: CMTime, to url: URL) async throws {
    let generator = AVAssetImageGenerator(asset: asset)
    generator.appliesPreferredTrackTransform = true
    generator.requestedTimeToleranceBefore = .zero
    generator.requestedTimeToleranceAfter = .zero
    let frame = CIImage(cgImage: try await generator.image(at: at).image), srgb = CGColorSpace(name: CGColorSpace.sRGB)!
    guard let image = CIContext().createCGImage(frame, from: frame.extent, format: .RGBA8, colorSpace: srgb),
          let out = CGImageDestinationCreateWithURL(url as CFURL, UTType.jpeg.identifier as CFString, 1, nil) else { fail("取不出静帧") }
    let made = try await asset.load(.creationDate)?.load(.dateValue)
    let style = DateFormatter()
    style.locale = Locale(identifier: "en_US_POSIX")
    style.dateFormat = "yyyy:MM:dd HH:mm:ss"
    CGImageDestinationAddImage(out, image, [kCGImageDestinationLossyCompressionQuality: 0.95,
                                            kCGImagePropertyExifDictionary: [kCGImagePropertyExifDateTimeOriginal: style.string(from: made ?? Date())]] as CFDictionary)
    if !CGImageDestinationFinalize(out) { fail("静帧没有写成") }
}

func make(_ a: [String]) async throws {
    let asset = AVURLAsset(url: URL(fileURLWithPath: a[0]))
    guard let track = try await asset.loadTracks(withMediaType: .video).first else { fail("里面没有视频画面") }
    let shown = try await track.load(.segments).filter { !$0.isEmpty }      // 画面不一定从文件的 0 秒开始，前面可能有一段空白
    guard let first = shown.first, let end = shown.last?.timeMapping.target.end else { fail("里面没有视频画面") }
    let whole = CMTimeRange(start: first.timeMapping.target.start, end: end)
    let frame = CMTime(seconds: 1 / Double(max(1, try await track.load(.nominalFrameRate))), preferredTimescale: 90000)
    let last = (whole.duration - frame).seconds
    let asked = Double(a[1])!, at = asked < 0 ? min(last, whole.duration.seconds / 2) : asked
    if at > last { fail(String(format: "视频只有 %.2f 秒", whole.duration.seconds)) }
    let still = whole.start + CMTime(seconds: at, preferredTimescale: 90000)
    let start = max(whole.start.seconds, min(still.seconds - longest / 2, whole.end.seconds - longest))
    let range = CMTimeRange(start: CMTime(seconds: start, preferredTimescale: 90000), end: CMTime(seconds: min(whole.end.seconds, start + longest), preferredTimescale: 90000))
    try await copy(asset, range, to: URL(fileURLWithPath: a[3]), type: .mov, identifier: a[2], still: still)
    if a[4] != "-" { try await grab(asset, still, to: URL(fileURLWithPath: a[4])) }
    if a[5] != "-" { try await copy(asset, range, to: URL(fileURLWithPath: a[5]), type: .mp4, identifier: nil, still: still) }
    print(String(format: "%.3f %.3f %.3f", at, range.duration.seconds, still.seconds - range.start.seconds))
}

let arguments = Array(CommandLine.arguments.dropFirst())
var finished = false
if arguments.count == 7, arguments[0] == "make" {
    Task {
        do { try await make(Array(arguments[1...])) } catch { fail("这段视频读不出来，可能没有拷完，或者坏了（系统说：\(error.localizedDescription)）") }
        finished = true
    }
} else if arguments.count == 3, arguments[0] == "judge" {
    PHLivePhoto.request(withResourceFileURLs: arguments[1...].map { URL(fileURLWithPath: $0) }, placeholderImage: nil, targetSize: .zero, contentMode: .aspectFit) { live, info in
        if info[PHLivePhotoInfoIsDegradedKey] as? Bool == true { return }
        print(live == nil ? "no" : "yes")
        finished = true
    }
} else { fail("参数不对") }
let limit = Date().addingTimeInterval(arguments[0] == "judge" ? 15 : 600)
while !finished && Date() < limit { RunLoop.main.run(until: Date().addingTimeInterval(0.02)) }
if !finished { fail("等了太久没有结果") }
