import AppKit
import CoreGraphics
import CoreText
import Foundation
import ImageIO
import ScreenCaptureKit
import TachyCore
import UniformTypeIdentifiers

/// One still image of an app's main window for the vision model, with numbered boxes ("marks") drawn over the
/// controls the agent may act on. The model answers with a number; the agent then acts on that control through
/// Accessibility, so the image never becomes a click target by itself.
///
/// Capture is async (ScreenCaptureKit) and request handlers run on the main thread, which the capture also
/// needs, so `snapshot` returns at once and the image arrives as a `snapshot` event carrying the same `req`.
final class Snapshotter: @unchecked Sendable {
    let event: (String, [String: Any]) -> Void
    init(event: @escaping (String, [String: Any]) -> Void) { self.event = event }

    static let colors: [CGColor] = [
        CGColor(red: 0.95, green: 0.10, blue: 0.10, alpha: 1), CGColor(red: 0.05, green: 0.45, blue: 0.95, alpha: 1),
        CGColor(red: 0.00, green: 0.65, blue: 0.25, alpha: 1), CGColor(red: 0.85, green: 0.35, blue: 0.00, alpha: 1),
        CGColor(red: 0.60, green: 0.10, blue: 0.80, alpha: 1), CGColor(red: 0.00, green: 0.55, blue: 0.60, alpha: 1),
    ]

    func snap(bundle: String, _ p: [String: Any]) throws -> Any {
        guard CGPreflightScreenCaptureAccess() else {
            throw WorkerError("permission", "Screen Recording is not granted to Tachyhand")
        }
        guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: bundle).first else {
            throw WorkerError("not_running", "\(bundle) is not running")
        }
        let req = p["req"] as? Int ?? 0
        let marks = (p["marks"] as? [[Double]] ?? []).filter { $0.count == 4 }.prefix(99)
        let maxWidth = max(320, min(p["max_width"] as? Double ?? 1280, 3000))
        let quality = p["quality"] as? Double ?? 0.8
        let pid = app.processIdentifier
        let t0 = nowNs()
        Task.detached { [self] in
            do {
                let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
                guard let win = content.windows
                    .filter({ $0.owningApplication?.processID == pid && $0.windowLayer == 0 })
                    .max(by: { $0.frame.width * $0.frame.height < $1.frame.width * $1.frame.height }) else {
                    throw WorkerError("no_window", "\(bundle) has no on-screen window")
                }
                // SkyLight asserts if this display lookup runs off the main thread in a background-only host.
                let filter = await MainActor.run { SCContentFilter(desktopIndependentWindow: win) }
                let cfg = SCStreamConfiguration()
                let capScale = min(Double(filter.pointPixelScale), maxWidth / Double(win.frame.width))
                // Small windows (and 1x displays) are upscaled to ~1000 px so icons cover enough vision patches.
                let scale = max(capScale, min(2.0, 1000 / Double(win.frame.width), maxWidth / Double(win.frame.width)))
                cfg.width = Int(Double(win.frame.width) * capScale)
                cfg.height = Int(Double(win.frame.height) * capScale)
                cfg.showsCursor = false
                let shot = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: cfg)
                let tCap = nowNs()
                guard let jpeg = Self.render(shot, window: win.frame, scale: scale, marks: Array(marks),
                                             quality: quality) else {
                    throw WorkerError("encode", "could not encode the snapshot")
                }
                self.event("snapshot", ["req": req, "jpeg_b64": jpeg.base64EncodedString(),
                                        "width": Int(Double(win.frame.width) * scale), "height": Int(Double(win.frame.height) * scale), "window": rectJSON(win.frame),
                                        "scale": scale, "marks": marks.count,
                                        "capture_ms": Double(tCap - t0) / 1e6, "ms": Double(nowNs() - t0) / 1e6])
            } catch {
                self.event("snapshot", ["req": req, "error": (error as? WorkerError)?.message ?? "\(error)"])
            }
        }
        return ["pending": req]
    }

    /// Draws each mark as a colored outline with its number (1-based) in a filled tag at the top-left corner.
    /// Marks are [x, y, w, h] in global screen points (top-left origin), like AX frames.
    static func render(_ img: CGImage, window: CGRect, scale: Double, marks: [[Double]], quality: Double) -> Data? {
        let w = Int(window.width * scale), h = Int(window.height * scale)
        guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                                  space: CGColorSpaceCreateDeviceRGB(),
                                  bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return nil }
        ctx.interpolationQuality = .high
        ctx.draw(img, in: CGRect(x: 0, y: 0, width: w, height: h))
        let font = CTFontCreateWithName("Helvetica-Bold" as CFString, max(11, 13 * min(scale, 2)), nil)
        for (i, m) in marks.enumerated() {
            let x = (m[0] - window.minX) * scale, yTop = (m[1] - window.minY) * scale
            let bw = m[2] * scale, bh = m[3] * scale
            let r = CGRect(x: x, y: Double(h) - yTop - bh, width: bw, height: bh)   // CG origin is bottom-left
            guard r.intersects(CGRect(x: 0, y: 0, width: w, height: h)) else { continue }
            let color = colors[i % colors.count]
            ctx.setStrokeColor(color)
            ctx.setLineWidth(2)
            ctx.stroke(r.insetBy(dx: 1, dy: 1))
            let label = NSAttributedString(string: "\(i + 1)", attributes: [
                NSAttributedString.Key(kCTFontAttributeName as String): font,
                NSAttributedString.Key(kCTForegroundColorAttributeName as String): CGColor(gray: 1, alpha: 1)])
            let line = CTLineCreateWithAttributedString(label)
            let tb = CTLineGetBoundsWithOptions(line, .useOpticalBounds)
            // Tag just above the box's top-left corner, so it doesn't cover the icon; inside if there is no room.
            let th = tb.height + 6
            let ty = r.maxY + th <= Double(h) ? r.maxY : min(r.maxY, Double(h)) - th
            let tag = CGRect(x: r.minX, y: ty, width: tb.width + 6, height: th)
            ctx.setFillColor(color)
            ctx.fill(tag)
            ctx.textPosition = CGPoint(x: tag.minX + 3 - tb.minX, y: tag.minY + 3 - tb.minY)
            CTLineDraw(line, ctx)
        }
        guard let out = ctx.makeImage() else { return nil }
        let data = NSMutableData()
        guard let dest = CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil) else { return nil }
        CGImageDestinationAddImage(dest, out, [kCGImageDestinationLossyCompressionQuality: quality] as CFDictionary)
        return CGImageDestinationFinalize(dest) ? data as Data : nil
    }
}
