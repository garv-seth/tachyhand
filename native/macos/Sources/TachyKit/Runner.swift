import AppKit
import ApplicationServices
import Foundation
import TachyCore

// Worker entry point shared by the stdio executable (`tachyworker`) and the stable
// TCC host app (`tachyhost`, which dlopen()s this library so the Accessibility grant
// survives rebuilds of the worker logic).
//
//   [--backend ax|fixture] [--allow a,b] [--socket PATH] [--prompt-permissions]

final class Output: @unchecked Sendable {
    private let lock = NSLock()
    private var fd: Int32
    init(fd: Int32) { self.fd = fd }
    func set(_ fd: Int32) { lock.lock(); self.fd = fd; lock.unlock() }
    func write(_ s: String) {
        lock.lock(); defer { lock.unlock() }
        guard fd >= 0 else { return }
        var data = Array((s + "\n").utf8)
        var off = 0
        while off < data.count {
            let n = data.withUnsafeMutableBytes { Darwin.write(fd, $0.baseAddress! + off, $0.count - off) }
            if n <= 0 { return }
            off += n
        }
    }
}

func readLines(fd: Int32, _ onLine: (String) -> Void) {
    var buf = [UInt8](repeating: 0, count: 1 << 16)
    var pending = [UInt8]()
    while true {
        let n = read(fd, &buf, buf.count)
        if n <= 0 { return }
        pending.append(contentsOf: buf[0..<n])
        while let nl = pending.firstIndex(of: 10) {
            let line = String(decoding: pending[0..<nl], as: UTF8.self)
            pending.removeSubrange(0...nl)
            if !line.isEmpty { onLine(line) }
        }
    }
}

public func runWorker(_ argv: [String]) -> Never {
    var backendKind = "ax", socketPath: String? = nil, prompt = false
    var allow: Set<String> = ["com.apple.calculator", "com.apple.TextEdit", "dev.tachyhand.reactionlab"]
    var args = argv[...]
    while let a = args.popFirst() {
        switch a {
        case "--backend": backendKind = args.popFirst() ?? "ax"
        case "--allow": allow = Set((args.popFirst() ?? "").split(separator: ",").map(String.init))
        case "--socket": socketPath = args.popFirst()
        case "--prompt-permissions": prompt = true
        case "--kit": _ = args.popFirst()   // consumed by tachyhost
        default: FileHandle.standardError.write(Data("unknown arg \(a)\n".utf8)); exit(2)
        }
    }
    if prompt { _ = Permissions.request() }
    let backend: UIBackend = backendKind == "fixture" ? FixtureCalculator(asyncEvents: true) : AXBackend()
    let out = Output(fd: socketPath == nil ? STDOUT_FILENO : -1)
    let dispatcher = Dispatcher(backend: backend, allow: allow, emit: out.write)
    let voice = VoiceEngine(event: dispatcher.event)
    let overlay = MainActor.assumeIsolated { Overlay() }
    let pixel = PixelLane(event: dispatcher.event)
    let snapper = Snapshotter(event: dispatcher.event)
    let recorder = Recorder(event: dispatcher.event)
    dispatcher.extensions = [
        "permissions_full": { _ in Permissions.status() },
        "permissions_request": { _ in Permissions.request() },
        "voice_start": { try voice.start($0) },
        "voice_stop": { _ in voice.stop(); return ["stopped": true] },
        "speak": { try voice.speak($0) },
        "play_audio": { try voice.playAudio($0) },
        "overlay": { p in try MainActor.assumeIsolated { try overlay.show(p) } },
        "overlay_clear": { _ in MainActor.assumeIsolated { overlay.clear() }; return ["cleared": true] },
        "pixel_watch": { p in
            try pixel.watch(bundleId: try dispatcher.requireAllowed(p), fps: p["fps"] as? Double ?? 60,
                            accurate: p["accurate"] as? Bool ?? false) },
        "pixel_stop": { _ in pixel.stop() },
        "key": { p in try Keys.press(bundle: try dispatcher.requireAllowed(p), key: p["key"] as? String ?? "",
                                     command: p["command"] as? Bool ?? false, shift: p["shift"] as? Bool ?? false) },
        "type_text": { p in try Keys.typeText(bundle: try dispatcher.requireAllowed(p), text: p["text"] as? String ?? "") },
        "paste": { p in try Paste.paste(bundle: try dispatcher.requireAllowed(p), p) },
        "user_idle": { _ in ["seconds": pixel.humanIdleSeconds()] },
        "pixel_observe": { _ in try pixel.observe() },
        "pixel_click": { try pixel.click($0) },
        "point_click": { p in try pixel.pointClick(bundle: try dispatcher.requireAllowed(p), p) },
        "window_set": { p in try Arrange.window(bundle: try dispatcher.requireAllowed(p), p) },
        "record_start": { try recorder.start($0) },
        "record_stop": { _ in recorder.stop() },
        "snapshot": { p in try snapper.snap(bundle: try dispatcher.requireAllowed(p), p) },
    ]
    let ready = #"{"event":"ready","params":{"backend":"\#(backendKind)","pid":\#(getpid())}}"#

    if let path = socketPath {
        unlink(path)
        let srv = socket(AF_UNIX, SOCK_STREAM, 0)
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        withUnsafeMutableBytes(of: &addr.sun_path) { p in
            let b = Array(path.utf8.prefix(p.count - 1)); p.copyBytes(from: b); p[b.count] = 0
        }
        let ok = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(srv, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
        }
        guard ok == 0, listen(srv, 4) == 0 else { perror("socket"); exit(1) }
        chmod(path, 0o600)
        Thread.detachNewThread {
            while true {   // one client at a time; a new client replaces the old one
                let c = accept(srv, nil, nil)
                if c < 0 { continue }
                var on: Int32 = 1
                setsockopt(c, SOL_SOCKET, SO_NOSIGPIPE, &on, socklen_t(MemoryLayout<Int32>.size))
                out.set(c)
                out.write(ready)
                readLines(fd: c) { line in DispatchQueue.main.async { out.write(dispatcher.handle(line)) } }
                out.set(-1)
                close(c)
            }
        }
    } else {
        Thread.detachNewThread {
            readLines(fd: STDIN_FILENO) { line in DispatchQueue.main.async { out.write(dispatcher.handle(line)) } }
            DispatchQueue.main.async { exit(0) }
        }
        out.write(ready)
    }
    signal(SIGPIPE, SIG_IGN)
    RunLoop.main.run()
    exit(0)
}

@_cdecl("tachyhand_main")
public func tachyhand_main(_ argc: Int32, _ argv: UnsafeMutablePointer<UnsafeMutablePointer<CChar>?>) -> Int32 {
    let args = (1..<Int(argc)).map { String(cString: argv[$0]!) }
    // Open a WindowServer connection (no Dock icon, no menu bar): ScreenCaptureKit's window filter
    // asserts inside SkyLight in a process that never connected.
    MainActor.assumeIsolated { _ = NSApplication.shared; NSApp.setActivationPolicy(.accessory) }
    runWorker(args)
}
