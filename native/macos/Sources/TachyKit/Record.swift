import AppKit
import ScreenCaptureKit
import TachyCore

/// Screen recording for demos and audits: the main display to a .mov, written only under
/// ~/Library/Application Support/Tachyhand/recordings (the caller picks a file name, not a path).
final class Recorder: NSObject, SCStreamDelegate, SCRecordingOutputDelegate {
    private var stream: SCStream?
    private var output: SCRecordingOutput?
    private var url: URL?
    private var started: UInt64 = 0
    private var starting = false
    private var stopRequested = false
    private let event: (String, [String: Any]) -> Void

    init(event: @escaping (String, [String: Any]) -> Void) { self.event = event }

    static var dir: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/Tachyhand/recordings", isDirectory: true)
    }

    func start(_ p: [String: Any]) throws -> Any {
        guard CGPreflightScreenCaptureAccess() else { throw WorkerError("permission", "Screen Recording not granted") }
        guard stream == nil, !starting else { throw WorkerError("busy", "already recording") }
        let raw = (p["name"] as? String) ?? "recording"
        let name = String(raw.unicodeScalars.filter { CharacterSet.alphanumerics.contains($0) || "-_".unicodeScalars.contains($0) }
                          .map(Character.init).prefix(60))
        guard !name.isEmpty else { throw WorkerError("bad_request", "name must be letters, digits, - or _") }
        try FileManager.default.createDirectory(at: Self.dir, withIntermediateDirectories: true)
        let file = Self.dir.appendingPathComponent(name + ".mov")
        try? FileManager.default.removeItem(at: file)
        let fps = max(10, min(p["fps"] as? Double ?? 30, 60))
        let maxWidth = max(640, min(p["max_width"] as? Double ?? 1920, 3840))
        url = file
        let keepApps = (p["keep"] as? [String]) ?? []
        let pad = max(0, min(p["pad"] as? Double ?? 24, 600))
        starting = true; stopRequested = false
        Task.detached { [self] in
            defer { self.starting = false }
            do {
                let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
                guard let display = content.displays.first(where: { $0.displayID == CGMainDisplayID() }) ?? content.displays.first
                else { throw WorkerError("no_display", "no display") }
                // Privacy: with `keep`, every other running app is left out of the picture (their windows,
                // Finder's desktop icons, notification banners), and the frame is cropped to the kept apps' windows.
                let keep = Set(keepApps)
                let drop = keep.isEmpty ? [] : content.applications.filter { !keep.contains($0.bundleIdentifier) }
                let filter = await MainActor.run {
                    SCContentFilter(display: display, excludingApplications: drop, exceptingWindows: [])
                }
                let cfg = SCStreamConfiguration()
                var area = CGRect(x: 0, y: 0, width: display.width, height: display.height)
                if !keep.isEmpty {
                    let wins = content.windows.filter { $0.windowLayer == 0 && $0.isOnScreen
                        && keep.contains($0.owningApplication?.bundleIdentifier ?? "") }
                    if let first = wins.first {
                        let u = wins.dropFirst().reduce(first.frame) { $0.union($1.frame) }.insetBy(dx: -pad, dy: -pad)
                        area = u.intersection(display.frame).offsetBy(dx: -display.frame.minX, dy: -display.frame.minY)
                    }
                    cfg.sourceRect = area
                }
                let scale = min(2.0, maxWidth / Double(area.width))
                cfg.width = Int(Double(area.width) * scale) & ~1
                cfg.height = Int(Double(area.height) * scale) & ~1
                cfg.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(fps))
                cfg.showsCursor = true
                let s = SCStream(filter: filter, configuration: cfg, delegate: self)
                let rc = SCRecordingOutputConfiguration()
                rc.outputURL = file
                rc.outputFileType = .mov
                rc.videoCodecType = .h264
                let out = SCRecordingOutput(configuration: rc, delegate: self)
                try s.addRecordingOutput(out)
                try await s.startCapture()
                self.stream = s; self.output = out; self.started = nowNs()
                if self.stopRequested {   // a stop arrived while the capture was still starting
                    self.stopRequested = false; _ = self.stop(); return
                }
                self.event("record", ["state": "started", "file": file.lastPathComponent,
                                      "width": cfg.width, "height": cfg.height])
            } catch {
                self.stream = nil
                self.event("record", ["state": "error", "error": (error as? WorkerError)?.message ?? "\(error)"])
            }
        }
        return ["file": file.lastPathComponent, "pending": true]
    }

    func stop() -> Any {
        guard let s = stream else {
            if starting { stopRequested = true; return ["stopping": true, "deferred": true] }
            return ["stopped": false]
        }
        let secs = Double(nowNs() - started) / 1e9
        stream = nil
        Task.detached { [self] in
            try? await s.stopCapture()
            self.event("record", ["state": "stopped", "file": self.url?.lastPathComponent ?? "", "seconds": secs])
        }
        return ["stopping": true, "seconds": secs]
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        self.stream = nil
        event("record", ["state": "error", "error": "\(error)"])
    }
    func recordingOutputDidFinishRecording(_ o: SCRecordingOutput) {
        event("record", ["state": "finished", "file": url?.lastPathComponent ?? ""])
    }
    func recordingOutput(_ o: SCRecordingOutput, didFailWithError error: Error) {
        event("record", ["state": "error", "error": "\(error)"])
    }
}
