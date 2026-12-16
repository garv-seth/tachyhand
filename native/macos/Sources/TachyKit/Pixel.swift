import AppKit
import CoreGraphics
import CoreMedia
import Foundation
import ScreenCaptureKit
import TachyCore
import Vision
import CoreImage

/// Pixel lane: what the AX tree can't show (canvas, web content, hidden-but-present views).
///   ScreenCaptureKit window stream -> grid diff per frame -> Vision OCR on change -> `pixel_changed` events.
///   Clicks are synthetic mouse events at an OCR box center, guarded natively:
///     * stale if any grid cell under the target changed after the frame the decision was based on
///     * refused unless the target app owns the topmost window at that point (no click-through)
///     * the user's cursor is put back afterwards.
final class PixelLane: NSObject, SCStreamOutput, SCStreamDelegate, @unchecked Sendable {
    static let gw = 48, gh = 32

    struct Text { let text: String; let rect: CGRect; let conf: Float; var boxed = false }
    struct Frame { let seq: UInt64; let tNs: UInt64; let texts: [Text]; let windowFrame: CGRect }

    let event: (String, [String: Any]) -> Void
    private let q = DispatchQueue(label: "tachyhand.pixel")
    private var stream: SCStream?
    private var pid: pid_t = 0
    private var bundle = ""
    private var windowFrame = CGRect.zero
    private var prevGrid: [Float] = []
    private var cellSeq: [UInt64] = Array(repeating: 0, count: PixelLane.gw * PixelLane.gh)
    private(set) var seq: UInt64 = 0
    private var ocrBusy = false
    private var lastOwnInputNs: UInt64 = 0
    private var pendingOCR: (CVPixelBuffer, UInt64, UInt64, [CGRect])?
    private var latest: Frame?
    private let lock = NSLock()
    var level: VNRequestTextRecognitionLevel = .fast
    var stats: [String: Double] = [:]

    init(event: @escaping (String, [String: Any]) -> Void) { self.event = event }

    // MARK: stream

    func watch(bundleId: String, fps: Double, accurate: Bool) throws -> Any {
        guard CGPreflightScreenCaptureAccess() else {
            throw WorkerError("permission", "Screen Recording is not granted to Tachyhand")
        }
        guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: bundleId).first else {
            throw WorkerError("not_running", "\(bundleId) is not running")
        }
        level = accurate ? .accurate : .fast
        let t0 = nowNs()
        Task.detached { [self] in
            do {
                self.event("pixel_progress", ["stage": "shareable_content", "ms": Double(nowNs() - t0) / 1e6])
                let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
                guard let win = content.windows
                    .filter({ $0.owningApplication?.processID == app.processIdentifier && $0.windowLayer == 0 })
                    .max(by: { $0.frame.width * $0.frame.height < $1.frame.width * $1.frame.height }) else {
                    throw WorkerError("no_window", "\(bundleId) has no on-screen window")
                }
                self.event("pixel_progress", ["stage": "start_stream", "windows": content.windows.count, "ms": Double(nowNs() - t0) / 1e6])
                self.lock.withLock { self.pid = app.processIdentifier; self.bundle = bundleId; self.windowFrame = win.frame }
                try await self.startStream(win, fps: fps)
                self.event("pixel_watching", ["app": bundleId, "window": rectJSON(win.frame),
                                              "setup_ms": Double(nowNs() - t0) / 1e6])
            } catch {
                self.event("pixel_error", ["message": (error as? WorkerError)?.message ?? "\(error)"])
            }
        }
        return ["starting": bundleId, "level": accurate ? "accurate" : "fast"]
    }

    private func startStream(_ win: SCWindow, fps: Double) async throws {
        if let s = stream { try? await s.stopCapture(); stream = nil }
        // SkyLight asserts (abort) if this display lookup runs off the main thread in a background-only host.
        let filter = await MainActor.run { SCContentFilter(desktopIndependentWindow: win) }
        let cfg = SCStreamConfiguration()
        let scale = CGFloat(filter.pointPixelScale)
        cfg.width = Int(win.frame.width * scale); cfg.height = Int(win.frame.height * scale)
        cfg.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(max(1, min(fps, 120))))
        cfg.pixelFormat = kCVPixelFormatType_32BGRA
        cfg.queueDepth = 4
        cfg.showsCursor = false
        cfg.capturesAudio = false
        let s = SCStream(filter: filter, configuration: cfg, delegate: self)
        try s.addStreamOutput(self, type: .screen, sampleHandlerQueue: q)
        try await s.startCapture()
        prevGrid = []; seq = 0
        cellSeq = Array(repeating: 0, count: Self.gw * Self.gh)
        stream = s
    }

    func stop() -> Any {
        if let s = stream { Task { try? await s.stopCapture() } }
        stream = nil
        return ["stopped": true]
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        event("pixel_error", ["message": "\(error)"])
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sb: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, sb.isValid,
              let att = (CMSampleBufferGetSampleAttachmentsArray(sb, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]])?.first,
              let raw = att[.status] as? Int, SCFrameStatus(rawValue: raw) == .complete,
              let px = sb.imageBuffer else { return }
        let tNs = nowNs()
        let grid = Self.grid(px)
        var changed = 0
        var minX = Self.gw, minY = Self.gh, maxX = -1, maxY = -1
        lock.lock()
        if prevGrid.count == grid.count {
            for i in 0..<grid.count where abs(grid[i] - prevGrid[i]) > 2.0 {
                changed += 1; cellSeq[i] = seq + 1
                let x = i % Self.gw, y = i / Self.gw
                minX = min(minX, x); maxX = max(maxX, x); minY = min(minY, y); maxY = max(maxY, y)
            }
        } else { changed = grid.count; for i in 0..<grid.count { cellSeq[i] = seq + 1 } }
        // Each separate cluster of changed cells (4-connected, grown by one cell) becomes a Vision ROI.
        var rois: [CGRect] = []
        if maxX >= 0 && prevGrid.count == grid.count {
            var seen = [Bool](repeating: false, count: grid.count)
            for start in 0..<grid.count where cellSeq[start] == seq + 1 && !seen[start] {
                var stack = [start]; seen[start] = true
                var bx0 = Self.gw, by0 = Self.gh, bx1 = -1, by1 = -1
                while let i = stack.popLast() {
                    let x = i % Self.gw, y = i / Self.gw
                    bx0 = min(bx0, x); bx1 = max(bx1, x); by0 = min(by0, y); by1 = max(by1, y)
                    for (dx, dy) in [(1, 0), (-1, 0), (0, 1), (0, -1)] {
                        let nx = x + dx, ny = y + dy
                        guard nx >= 0, ny >= 0, nx < Self.gw, ny < Self.gh else { continue }
                        let j = ny * Self.gw + nx
                        if !seen[j] && cellSeq[j] == seq + 1 { seen[j] = true; stack.append(j) }
                    }
                }
                let x0 = max(0, bx0 - 2), x1 = min(Self.gw, bx1 + 3), y0 = max(0, by0 - 2), y1 = min(Self.gh, by1 + 3)
                let r = CGRect(x: Double(x0) / Double(Self.gw), y: 1 - Double(y1) / Double(Self.gh),
                               width: Double(x1 - x0) / Double(Self.gw), height: Double(y1 - y0) / Double(Self.gh))
                if r.width * r.height < 0.35 { rois.append(r) }
            }
            rois = Array(rois.sorted { $0.width * $0.height > $1.width * $1.height }.prefix(4))
        }
        prevGrid = grid
        if changed > 0 { seq += 1 }
        let s = seq
        lock.unlock()
        guard changed > 0 else { return }
        event("pixel_frame", ["seq": s, "t_ns": tNs, "changed_cells": changed])
        // OCR the newest changed frame; coalesce if OCR is busy.
        if ocrBusy { pendingOCR = (px, s, tNs, rois); return }
        runOCR(px, s, tNs, rois)
    }

    private func runOCR(_ px: CVPixelBuffer, _ s: UInt64, _ tFrame: UInt64, _ rois: [CGRect]) {
        ocrBusy = true
        let t0 = nowNs()
        func request(_ region: CGRect?) -> VNRecognizeTextRequest {
            let r = VNRecognizeTextRequest()
            r.recognitionLevel = level
            r.usesLanguageCorrection = false
            if let region { r.regionOfInterest = region }
            return r
        }
        // Whole window, plus the changed region on its own: small new text (a button that just appeared)
        // fills more of the ROI pass's input and is read far more reliably by the fast recognizer.
        let full = request(nil), locals = rois.map { _ in request(nil) }
        let handler = VNImageRequestHandler(cvPixelBuffer: px, options: [:])
        try? handler.perform([full])
        // Close-ups: crop each changed region and scale it up 3x so small labels have enough pixels.
        let img = CIImage(cvPixelBuffer: px), W = img.extent.width, H = img.extent.height
        let crops: [CIImage] = rois.map { roi in
            let r = CGRect(x: roi.minX * W, y: roi.minY * H, width: roi.width * W, height: roi.height * H).integral
            let k = min(3.0, 1600 / max(r.width, 1))
            return img.cropped(to: r)
                .transformed(by: CGAffineTransform(translationX: -r.minX, y: -r.minY))
                .transformed(by: CGAffineTransform(scaleX: k, y: k))
        }
        for (req, crop) in zip(locals, crops) { try? VNImageRequestHandler(ciImage: crop, options: [:]).perform([req]) }
        lock.lock(); let wf = windowFrame; lock.unlock()
        func convert(_ obs: [VNRecognizedTextObservation], in region: CGRect) -> [Text] {
            obs.compactMap { o in
                guard let c = o.topCandidates(1).first else { return nil }
                let n = o.boundingBox   // normalized to the region, bottom-left origin
                let b = CGRect(x: region.minX + n.minX * region.width, y: region.minY + n.minY * region.height,
                               width: n.width * region.width, height: n.height * region.height)
                let r = CGRect(x: wf.minX + b.minX * wf.width, y: wf.minY + (1 - b.maxY) * wf.height,
                               width: b.width * wf.width, height: b.height * wf.height)
                return Text(text: c.string, rect: r, conf: c.confidence)
            }
        }
        var texts = convert(full.results ?? [], in: CGRect(x: 0, y: 0, width: 1, height: 1))
        for (local, roi) in zip(locals, rois) {
            for t in convert(local.results ?? [], in: roi)
            where !texts.contains(where: { $0.rect.intersects(t.rect) && $0.text == t.text }) {
                texts.append(t)      // keep both reads: a garbled close-up must not erase a good full read
            }
        }
        Self.markBoxed(&texts, px, wf)
        let t1 = nowNs()
        let f = Frame(seq: s, tNs: tFrame, texts: texts, windowFrame: wf)
        lock.lock(); latest = f; lock.unlock()
        event("pixel_changed", ["seq": s, "t_frame_ns": tFrame, "t_ocr_ns": t1, "ocr_ms": Double(t1 - t0) / 1e6,
                                "rois": rois.map { rectJSON($0) }, "roi_texts": locals.map { ($0.results ?? []).compactMap { $0.topCandidates(1).first?.string } },
                                "texts": texts.map { ["text": $0.text, "rect": rectJSON($0.rect), "conf": $0.conf, "boxed": $0.boxed] }])
        // Refine: accurate reads of the small crops. Emitted only when they find text the fast pass missed,
        // so a misread costs ~30 ms extra instead of a miss.
        if !rois.isEmpty {
            let acc = rois.map { _ -> VNRecognizeTextRequest in let r = request(nil); r.recognitionLevel = .accurate; return r }
            for (req, crop) in zip(acc, crops) { try? VNImageRequestHandler(ciImage: crop, options: [:]).perform([req]) }
            var extra: [Text] = []
            for (req, roi) in zip(acc, rois) {
                for t in convert(req.results ?? [], in: roi) where !texts.contains(where: { $0.text == t.text }) { extra.append(t) }
            }
            if !extra.isEmpty {
                Self.markBoxed(&extra, px, wf)
                texts += extra
                let t2 = nowNs()
                lock.lock(); if latest?.seq == s { latest = Frame(seq: s, tNs: tFrame, texts: texts, windowFrame: wf) }; lock.unlock()
                event("pixel_changed", ["seq": s, "t_frame_ns": tFrame, "t_ocr_ns": t2, "ocr_ms": Double(t2 - t0) / 1e6,
                                        "refined": true, "texts": texts.map { ["text": $0.text, "rect": rectJSON($0.rect), "conf": $0.conf, "boxed": $0.boxed] }])
            }
        }
        ocrBusy = false
        if let p = pendingOCR { pendingOCR = nil; runOCR(p.0, p.1, p.2, p.3) }
    }

    /// Mean luminance per grid cell, sampled sparsely (cheap enough for every frame).
    static func grid(_ px: CVPixelBuffer) -> [Float] {
        CVPixelBufferLockBaseAddress(px, .readOnly); defer { CVPixelBufferUnlockBaseAddress(px, .readOnly) }
        let w = CVPixelBufferGetWidth(px), h = CVPixelBufferGetHeight(px), bpr = CVPixelBufferGetBytesPerRow(px)
        guard let base = CVPixelBufferGetBaseAddress(px)?.assumingMemoryBound(to: UInt8.self) else { return [] }
        var g = [Float](repeating: 0, count: gw * gh)
        let cw = max(1, w / gw), ch = max(1, h / gh), step = 3
        for gy in 0..<gh { for gx in 0..<gw {
            var sum = 0, n = 0
            var y = gy * ch
            while y < min(h, (gy + 1) * ch) {
                var x = gx * cw
                let row = base + y * bpr
                while x < min(w, (gx + 1) * cw) {
                    let p = row + x * 4
                    sum += Int(p[0]) + 2 * Int(p[1]) + Int(p[2]); n += 4
                    x += step
                }
                y += step
            }
            g[gy * gw + gx] = n > 0 ? Float(sum) / Float(n) : 0
        } }
        return g
    }

    // MARK: observe / click

    func observe() throws -> Any {
        lock.lock(); let f = latest; let b = bundle; lock.unlock()
        guard let f else { throw WorkerError("no_frame", "no pixel frame yet (call pixel_watch)") }
        return ["app": b, "seq": f.seq, "t_ns": f.tNs, "window": rectJSON(f.windowFrame),
                "candidates": f.texts.enumerated().map { i, t in
                    ["id": "p\(f.seq).\(i)", "role": "OCRText", "name": t.text, "op": "click",
                     "rect": rectJSON(t.rect), "conf": t.conf, "boxed": t.boxed] as [String: Any] }]
    }

    /// Idle time of the person, not counting our own synthetic input.
    func humanIdleSeconds() -> Double {
        let idle = PixelLane.userIdleSeconds(), sinceOwn = Double(nowNs() &- lastOwnInputNs) / 1e9
        return idle >= sinceOwn - 0.3 ? 1e9 : idle      // finite: JSON has no infinity
    }

    func click(_ p: [String: Any]) throws -> Any {
        guard let id = p["target"] as? String, id.hasPrefix("p"),
              let dot = id.firstIndex(of: "."), let fs = UInt64(id[id.index(after: id.startIndex)..<dot]),
              let idx = Int(id[id.index(after: dot)...]) else { throw WorkerError("bad_request", "target must be p<seq>.<i>") }
        lock.lock(); let f = latest; let wf = windowFrame; let targetPid = pid; let cells = cellSeq; lock.unlock()
        guard let f, f.seq == fs, idx < f.texts.count else {
            throw WorkerError("stale", "frame \(fs) is no longer the latest OCR frame")
        }
        let r = f.texts[idx].rect
        // Scoped pixel staleness: did anything under the target change after frame fs?
        let x0 = Int((r.minX - wf.minX) / wf.width * CGFloat(Self.gw)), x1 = Int((r.maxX - wf.minX) / wf.width * CGFloat(Self.gw))
        let y0 = Int((r.minY - wf.minY) / wf.height * CGFloat(Self.gh)), y1 = Int((r.maxY - wf.minY) / wf.height * CGFloat(Self.gh))
        for gy in max(0, y0)...min(Self.gh - 1, max(0, y1)) { for gx in max(0, x0)...min(Self.gw - 1, max(0, x1)) {
            if cells[gy * Self.gw + gx] > fs { throw WorkerError("stale", "pixels under \(id) changed after frame \(fs)") }
        } }
        let pt = CGPoint(x: r.midX, y: r.midY)
        guard wf.contains(pt) else { throw WorkerError("out_of_window", "point outside the target window") }
        // Yield to a person: never move the real cursor while someone is using the mouse or keyboard.
        let minIdle = (p["min_user_idle_s"] as? Double) ?? 2.0
        let sinceOwn = Double(nowNs() &- lastOwnInputNs) / 1e9
        let idle = PixelLane.userIdleSeconds()
        // Input newer than our own last click (with slack for event delivery) came from a person.
        if idle < minIdle && idle < sinceOwn - 0.3 {
            throw WorkerError("user_active", "a person used the mouse or keyboard in the last \(minIdle) s")
        }
        guard topmostOwner(at: pt) == targetPid else {
            throw WorkerError("occluded", "another window covers the target point")
        }
        let t0 = nowNs()
        let back = CGEvent(source: nil)?.location ?? pt
        let src = CGEventSource(stateID: .privateState)
        for type in [CGEventType.mouseMoved, .leftMouseDown, .leftMouseUp] {
            let e = CGEvent(mouseEventSource: src, mouseType: type, mouseCursorPosition: pt, mouseButton: .left)
            e?.setIntegerValueField(.mouseEventClickState, value: 1)
            e?.post(tap: .cghidEventTap)
            lastOwnInputNs = nowNs()
        }
        CGWarpMouseCursorPosition(back); lastOwnInputNs = nowNs()
        CGAssociateMouseAndMouseCursorPosition(1)
        return ["target": id, "frame_seq": fs, "point": ["x": pt.x, "y": pt.y], "t_dispatch_ns": t0, "t_done_ns": nowNs()]
    }

    /// Click a point the vision rung chose on a window still (free-form canvases: maps, drawings, games).
    /// Guards: the app is the allowlisted target, its window has not moved or resized since the still was taken,
    /// the point is inside that window and not covered by another window, and no person is using the input devices.
    func pointClick(bundle: String, _ p: [String: Any]) throws -> Any {
        guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: bundle).first else {
            throw WorkerError("not_running", "\(bundle) is not running")
        }
        guard let x = p["x"] as? Double, let y = p["y"] as? Double,
              let w = p["window"] as? [String: Double], let wx = w["x"], let wy = w["y"], let ww = w["w"], let wh = w["h"]
        else { throw WorkerError("bad_request", "x, y and window {x,y,w,h} required") }
        let expected = CGRect(x: wx, y: wy, width: ww, height: wh)
        let pid = app.processIdentifier
        guard let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]]
        else { throw WorkerError("no_window", "window list unavailable") }
        let wins = list.compactMap { w -> CGRect? in
            guard (w[kCGWindowOwnerPID as String] as? pid_t) == pid, (w[kCGWindowLayer as String] as? Int) == 0,
                  let b = w[kCGWindowBounds as String] as? [String: CGFloat] else { return nil }
            return CGRect(x: b["X"] ?? 0, y: b["Y"] ?? 0, width: b["Width"] ?? 0, height: b["Height"] ?? 0)
        }
        guard wins.contains(where: { abs($0.minX - expected.minX) <= 2 && abs($0.minY - expected.minY) <= 2
                                     && abs($0.width - expected.width) <= 2 && abs($0.height - expected.height) <= 2 }) else {
            throw WorkerError("stale", "the window moved or resized since the snapshot")
        }
        let pt = CGPoint(x: x, y: y)
        guard expected.insetBy(dx: 1, dy: 1).contains(pt) else { throw WorkerError("out_of_window", "point outside the window") }
        let minIdle = (p["min_user_idle_s"] as? Double) ?? 2.0
        let sinceOwn = Double(nowNs() &- lastOwnInputNs) / 1e9
        let idle = PixelLane.userIdleSeconds()
        if idle < minIdle && idle < sinceOwn - 0.3 {
            throw WorkerError("user_active", "a person used the mouse or keyboard in the last \(minIdle) s")
        }
        guard topmostOwner(at: pt) == pid else { throw WorkerError("occluded", "another window covers the point") }
        let t0 = nowNs()
        let back = CGEvent(source: nil)?.location ?? pt
        let src = CGEventSource(stateID: .privateState)
        for type in [CGEventType.mouseMoved, .leftMouseDown, .leftMouseUp] {
            let e = CGEvent(mouseEventSource: src, mouseType: type, mouseCursorPosition: pt, mouseButton: .left)
            e?.setIntegerValueField(.mouseEventClickState, value: 1)
            e?.post(tap: .cghidEventTap)
            lastOwnInputNs = nowNs()
        }
        CGWarpMouseCursorPosition(back); lastOwnInputNs = nowNs()
        CGAssociateMouseAndMouseCursorPosition(1)
        return ["point": ["x": x, "y": y], "t_dispatch_ns": t0, "t_done_ns": nowNs()]
    }

    private func topmostOwner(at pt: CGPoint) -> pid_t {
        guard let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else { return -1 }
        for w in list {   // front to back
            guard let b = w[kCGWindowBounds as String] as? [String: CGFloat],
                  let alpha = w[kCGWindowAlpha as String] as? CGFloat, alpha > 0.01 else { continue }
            // The Dock owns a transparent, click-through window spanning the whole display; desktop-level
            // windows (negative layers) sit below apps. Neither covers anything.
            if (w[kCGWindowOwnerName as String] as? String) == "Dock" { continue }
            if let layer = w[kCGWindowLayer as String] as? Int, layer < 0 { continue }
            let r = CGRect(x: b["X"] ?? 0, y: b["Y"] ?? 0, width: b["Width"] ?? 0, height: b["Height"] ?? 0)
            // Notification Center also keeps a display-sized overlay; its banners only ever appear in the
            // top-right corner, so the overlay counts as covering there and nowhere else.
            if (w[kCGWindowOwnerName as String] as? String) == "Notification Center", r.width >= 1000 {
                let banners = CGRect(x: r.maxX - 440, y: r.minY, width: 440, height: 700)
                if !banners.contains(pt) { continue }
            }
            if r.contains(pt) { return (w[kCGWindowOwnerPID as String] as? pid_t) ?? -1 }
        }
        return -1
    }
}

extension PixelLane {
    /// "Boxed" = the text sits on a uniform fill that contrasts with what is around it, the usual look of a
    /// button. Ring 1 hugs the text (fill), ring 2 is well outside it (surroundings).
    static func markBoxed(_ texts: inout [Text], _ px: CVPixelBuffer, _ wf: CGRect) {
        CVPixelBufferLockBaseAddress(px, .readOnly); defer { CVPixelBufferUnlockBaseAddress(px, .readOnly) }
        guard let base = CVPixelBufferGetBaseAddress(px)?.assumingMemoryBound(to: UInt8.self), wf.width > 0 else { return }
        let W = CVPixelBufferGetWidth(px), H = CVPixelBufferGetHeight(px), bpr = CVPixelBufferGetBytesPerRow(px)
        let k = Double(W) / Double(wf.width)
        func ring(_ r: CGRect, _ pad: Double) -> [(Double, Double, Double)] {
            let x0 = (Double(r.minX - wf.minX) - pad) * k, x1 = (Double(r.maxX - wf.minX) + pad) * k
            let y0 = (Double(r.minY - wf.minY) - pad) * k, y1 = (Double(r.maxY - wf.minY) + pad) * k
            var out: [(Double, Double, Double)] = []
            for i in 0..<12 {
                let f = (Double(i) + 0.5) / 12
                for (x, y) in [(x0 + f * (x1 - x0), y0), (x0 + f * (x1 - x0), y1), (x0, y0 + f * (y1 - y0)), (x1, y0 + f * (y1 - y0))] {
                    let xi = Int(x), yi = Int(y)
                    guard xi >= 0, yi >= 0, xi < W, yi < H else { continue }
                    let p = base + yi * bpr + xi * 4
                    out.append((Double(p[2]), Double(p[1]), Double(p[0])))
                }
            }
            return out
        }
        func stats(_ v: [(Double, Double, Double)]) -> (mean: (Double, Double, Double), spread: Double)? {
            guard v.count >= 12 else { return nil }
            let n = Double(v.count)
            let m = (v.map(\.0).reduce(0, +) / n, v.map(\.1).reduce(0, +) / n, v.map(\.2).reduce(0, +) / n)
            let sd = v.map { max(abs($0.0 - m.0), abs($0.1 - m.1), abs($0.2 - m.2)) }.reduce(0, +) / n
            return (m, sd)
        }
        // Page background = the most common (quantized) color over a coarse grid of the frame.
        var counts: [Int: Int] = [:]
        for gy in 0..<24 { for gx in 0..<32 {
            let p = base + (gy * H / 24 + H / 48) * bpr + (gx * W / 32 + W / 64) * 4
            counts[(Int(p[2]) >> 4) << 8 | (Int(p[1]) >> 4) << 4 | (Int(p[0]) >> 4), default: 0] += 1
        } }
        guard let bgKey = counts.max(by: { $0.value < $1.value })?.key else { return }
        let bg = (Double((bgKey >> 8) & 15) * 16 + 8, Double((bgKey >> 4) & 15) * 16 + 8, Double(bgKey & 15) * 16 + 8)
        for i in texts.indices {
            guard let fill = stats(ring(texts[i].rect, 3)) else { continue }
            let contrast = max(abs(fill.mean.0 - bg.0), abs(fill.mean.1 - bg.1), abs(fill.mean.2 - bg.2))
            texts[i].boxed = fill.spread < 10 && contrast > 14
        }
    }

    /// Seconds since the last hardware input event (our own clicks use a private event source).
    static func userIdleSeconds() -> Double {
        let types: [CGEventType] = [.mouseMoved, .leftMouseDown, .rightMouseDown, .keyDown, .scrollWheel, .leftMouseDragged]
        return types.map { CGEventSource.secondsSinceLastEventType(.hidSystemState, eventType: $0) }.min() ?? 1e9
    }
}

func rectJSON(_ r: CGRect) -> [String: Double] {
    ["x": Double(r.minX), "y": Double(r.minY), "w": Double(r.width), "h": Double(r.height)]
}
