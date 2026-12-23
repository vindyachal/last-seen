import AVFoundation
import CoreGraphics
import Foundation
import ImageIO

/// Pictures out of videos, and where and when a file was made. Nothing here uses the internet.
enum Media {
    static func image(_ data: Data, side: Int = 1920) -> CGImage? {
        guard let s = CGImageSourceCreateWithData(data as CFData, nil) else { return nil }
        return CGImageSourceCreateThumbnailAtIndex(s, 0, [kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true, kCGImageSourceThumbnailMaxPixelSize: side] as CFDictionary)
    }

    static func origin(photo data: Data) -> Origin {
        guard let s = CGImageSourceCreateWithData(data as CFData, nil), let p = CGImageSourceCopyPropertiesAtIndex(s, 0, nil) as? [CFString: Any] else { return Origin() }
        var o = Origin()
        if let g = p[kCGImagePropertyGPSDictionary] as? [CFString: Any], let lat = g[kCGImagePropertyGPSLatitude] as? Double, let lon = g[kCGImagePropertyGPSLongitude] as? Double, abs(lat) > 1e-4 || abs(lon) > 1e-4 {
            o.lat = (g[kCGImagePropertyGPSLatitudeRef] as? String) == "S" ? -lat : lat; o.lon = (g[kCGImagePropertyGPSLongitudeRef] as? String) == "W" ? -lon : lon
        }
        if let t = (p[kCGImagePropertyExifDictionary] as? [CFString: Any])?[kCGImagePropertyExifDateTimeOriginal] as? String {
            let f = DateFormatter(); f.locale = Locale(identifier: "en_US_POSIX"); f.dateFormat = "yyyy:MM:dd HH:mm:ss"; o.date = f.date(from: t)
        }
        return o
    }

    static func origin(video: URL) async -> Origin {
        var o = Origin(); let a = AVURLAsset(url: video)
        if let d = try? await a.load(.creationDate) { o.date = try? await d.load(.dateValue) }
        for m in (try? await a.load(.metadata)) ?? [] where m.identifier == .quickTimeMetadataLocationISO6709 || m.identifier == .quickTimeUserDataLocationISO6709 || m.commonKey == .commonKeyLocation {
            if let s = try? await m.load(.stringValue), let g = s.groups("^([+-]\\d+\\.?\\d*)([+-]\\d+\\.?\\d*)"), let lat = Double(g[1] ?? ""), let lon = Double(g[2] ?? ""), abs(lat) > 1e-4 || abs(lon) > 1e-4 { o.lat = lat; o.lon = lon }
        }
        return o
    }

    static func length(_ video: URL) async -> Double { ((try? await AVURLAsset(url: video).load(.duration))?.seconds).flatMap { $0.isFinite ? $0 : nil } ?? 0 }

    static func frame(_ video: URL, at second: Double, side: CGFloat = 1280, slack: Double = 0) async -> CGImage? {
        let g = AVAssetImageGenerator(asset: AVURLAsset(url: video)); g.appliesPreferredTrackTransform = true; g.maximumSize = CGSize(width: side, height: side)
        g.requestedTimeToleranceBefore = CMTime(seconds: slack, preferredTimescale: 600); g.requestedTimeToleranceAfter = g.requestedTimeToleranceBefore
        if let r = try? await g.image(at: CMTime(seconds: max(0, second), preferredTimescale: 600)) { return r.image }
        g.requestedTimeToleranceBefore = .positiveInfinity                       // past the last picture: take the nearest
        return try? await g.image(at: CMTime(seconds: max(0, second), preferredTimescale: 600)).image
    }

    static let step = 3.0
    /// The sharpest of four pictures from one 3-second piece of a video.
    static func moment(_ video: URL, _ n: Int, length: Double) async -> (Double, CGImage)? {
        var best: (Double, Double)?
        for k in 0..<4 {
            let t = (Double(n) + (Double(k) + 0.5) / 4) * step
            guard t < length || k == 0, let i = await frame(video, at: min(t, max(0, length - 0.05)), side: 480, slack: 0.1) else { continue }
            let s = sharpness(i); if s > best?.1 ?? -1 { best = (min(t, max(0, length - 0.05)), s) }
        }
        guard let t = best?.0, let i = await frame(video, at: t) else { return nil }
        return (t, i)
    }

    static func gray(_ i: CGImage, _ w: Int, _ h: Int) -> [UInt8] {
        var p = [UInt8](repeating: 0, count: w * h)
        p.withUnsafeMutableBytes { b in
            let c = CGContext(data: b.baseAddress, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w, space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.none.rawValue)
            c?.interpolationQuality = .medium; c?.draw(i, in: CGRect(x: 0, y: 0, width: w, height: h))
        }
        return p
    }
    static func sharpness(_ i: CGImage) -> Double {
        let w = 320, h = 180, p = gray(i, w, h); var sum = 0.0, squares = 0.0
        for y in 1..<(h - 1) { for x in 1..<(w - 1) { let k = y * w + x, v = Double(4 * Int(p[k]) - Int(p[k - 1]) - Int(p[k + 1]) - Int(p[k - w]) - Int(p[k + w])); sum += v; squares += v * v } }
        let n = Double((w - 2) * (h - 2)); return squares / n - (sum / n) * (sum / n)
    }
    /// Nothing worth another look has changed.
    static func same(_ a: [UInt8]?, _ b: [UInt8]) -> Bool {
        guard let a, a.count == b.count else { return false }
        var sum = 0, big = 0; for i in a.indices { let d = abs(Int(a[i]) - Int(b[i])); sum += d; if d > 24 { big += 1 } }
        return Double(sum) / Double(a.count) < 3 && Double(big) / Double(a.count) < 0.004
    }
}

/// Names the nearest town without internet. The list is made from GeoNames (geonames.org, CC BY 4.0).
enum Places {
    private static let all: [(name: String, lat: Double, lon: Double, people: Double)] = {
        guard let url = Bundle.main.url(forResource: "places.tsv", withExtension: "gz") ?? ProcessInfo.processInfo.environment["PLACES"].map({ URL(fileURLWithPath: $0) }),
              let z = try? Data(contentsOf: url), z.count > 18, let d = try? (z.subdata(in: 10..<(z.count - 8)) as NSData).decompressed(using: .zlib) as Data else { return [] }
        return String(decoding: d, as: UTF8.self).split(separator: "\n").compactMap { l in
            let f = l.split(separator: "\t", omittingEmptySubsequences: false)
            guard f.count == 6, let y = Double(f[3]), let x = Double(f[4]) else { return nil }
            var names: [String] = []; for n in f[0...2] where !n.isEmpty && !names.contains(String(n)) { names.append(String(n)) }
            return (names.joined(separator: ", "), y, x, Double(f[5]) ?? 0)
        }
    }()
    static func name(_ lat: Double, _ lon: Double) -> String? {
        let r = Double.pi / 180, c = cos(lat * r)
        let km = all.map { p -> Double in let a = sin((p.lat - lat) * r / 2), b = sin((p.lon - lon) * r / 2); return 12742 * asin(min(1, sqrt(a * a + c * cos(p.lat * r) * b * b))) }
        guard let near = km.min() else { return nil }
        // a big city reaches further than a village, so inside a city its name wins over a small suburb's
        let score = near < 15 ? zip(km, all).map { $0 / min(8, max(1, sqrt($1.people / 20000))) } : km
        let i = score.indices.min { score[$0] < score[$1] }!
        return km[i] < 15 ? all[i].name : "about \(Int(km[i].rounded())) km from \(all[i].name)"
    }
}
