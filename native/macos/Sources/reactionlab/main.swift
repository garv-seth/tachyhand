import AppKit
import WebKit

// ReactionLab: a ground-truth latency fixture. The APP records when a target
// appears and when it is pressed (CLOCK_UPTIME_RAW), so the agent's own timers
// can't flatter it.
//   Start       -> N reaction rounds: random 0.6-1.5 s delay, "Target" appears, wait for press.
//   Tap         -> increments the counter; every press timestamp is logged (clicks/min).
// Log: ~/Library/Application Support/Tachyhand/reactionlab.jsonl

func nowNs() -> UInt64 { clock_gettime_nsec_np(CLOCK_UPTIME_RAW) }

/// Canvas mode (-mode canvas): the target is drawn pixels only. The view opts out of
/// accessibility entirely, so no AX client can see it: only a pixel lane can react.
final class Canvas: NSView {
    var targetRect: NSRect? { didSet { needsDisplay = true } }
    var onHit: ((Bool) -> Void)?
    override var isFlipped: Bool { true }
    override func isAccessibilityElement() -> Bool { false }
    override func accessibilityChildren() -> [Any]? { [] }
    override func acceptsFirstMouse(for e: NSEvent?) -> Bool { true }
    override func draw(_ r: NSRect) {
        NSColor(white: 0.97, alpha: 1).setFill(); bounds.fill()
        guard let t = targetRect else { return }
        NSColor.systemRed.setFill(); NSBezierPath(roundedRect: t, xRadius: 6, yRadius: 6).fill()
        let a: [NSAttributedString.Key: Any] = [.font: NSFont.boldSystemFont(ofSize: 18), .foregroundColor: NSColor.white]
        let s = NSAttributedString(string: "HIT", attributes: a)
        let sz = s.size()
        s.draw(at: NSPoint(x: t.midX - sz.width / 2, y: t.midY - sz.height / 2))
    }
    override func mouseDown(with e: NSEvent) {
        let p = convert(e.locationInWindow, from: nil)
        onHit?(targetRect?.contains(p) ?? false)
    }
}

/// Web mode (-mode web): a real WebKit page whose toolbar is drawn on a <canvas> (invisible to AX),
/// reshuffled on every load and after every click. Clicks are reported back and logged as web_click.
let webPage = """
<!doctype html><html><body style="margin:0;font:15px -apple-system;background:#fff">
<canvas id=c width=520 height=300 aria-hidden=true style="width:520px;height:300px"></canvas>
<script>
const labels=["Save draft","Archive","Delete","Mark unread","Reply","Forward"];
let boxes=[];
function layout(){
  const c=document.getElementById('c'), d=window.devicePixelRatio||1;
  c.width=520*d; c.height=300*d; const g=c.getContext('2d'); g.scale(d,d);
  g.fillStyle='#fff'; g.fillRect(0,0,520,300);
  g.fillStyle='#222'; g.font='600 18px -apple-system'; g.fillText('Inbox (3)',16,30);
  g.font='14px -apple-system'; g.fillStyle='#555';
  ['Quarterly report draft','Lunch on Friday?','Your package has shipped'].forEach((t,i)=>g.fillText(t,16,200+i*28));
  const order=labels.slice().sort(()=>Math.random()-0.5); boxes=[];
  order.forEach((t,i)=>{const x=16+(i%3)*166+Math.floor(Math.random()*20), y=52+Math.floor(i/3)*56+Math.floor(Math.random()*8);
    g.fillStyle='#e8eefc'; g.fillRect(x,y,140,40); g.fillStyle='#1a3fb0'; g.font='15px -apple-system'; g.fillText(t,x+14,y+25);
    boxes.push({t,x,y,w:140,h:40});});
}
document.getElementById('c').addEventListener('mousedown',e=>{
  const b=boxes.find(b=>e.offsetX>=b.x&&e.offsetX<=b.x+b.w&&e.offsetY>=b.y&&e.offsetY<=b.y+b.h);
  window.webkit.messageHandlers.lab.postMessage(b?b.t:'');
  setTimeout(layout,150);
});
layout();
</script></body></html>
"""

/// Shapes mode (-mode shapes): a free-form canvas (like a map or a drawing) with shapes drawn as pixels only.
/// Nothing is exposed to accessibility, so there is no control to box: the agent has to point.
final class Shapes: NSView {
    struct Shape { let label: String; let kind: String; let color: NSColor; var rect: NSRect }
    static let palette: [(String, String, NSColor)] = [
        ("red circle", "circle", .systemRed), ("blue square", "square", .systemBlue),
        ("green triangle", "triangle", .systemGreen), ("yellow star", "star", .systemYellow),
        ("purple diamond", "diamond", .systemPurple), ("orange circle", "circle", .systemOrange),
        ("black square", "square", .black), ("pink triangle", "triangle", .systemPink)]
    var shapes: [Shape] = []
    var rng = SystemRandomNumberGenerator()
    var onClick: ((String, NSPoint) -> Void)?
    override var isFlipped: Bool { true }
    override func isAccessibilityElement() -> Bool { false }
    override func accessibilityChildren() -> [Any]? { [] }
    override func acceptsFirstMouse(for e: NSEvent?) -> Bool { true }
    func shuffle() {
        shapes = []
        for (label, kind, color) in Self.palette {
            for _ in 0..<200 {
                let s = CGFloat.random(in: 40...64, using: &rng)
                let r = NSRect(x: .random(in: 12...(bounds.width - s - 12), using: &rng),
                               y: .random(in: 12...(bounds.height - s - 12), using: &rng), width: s, height: s)
                if !shapes.contains(where: { $0.rect.insetBy(dx: -14, dy: -14).intersects(r) }) {
                    shapes.append(Shape(label: label, kind: kind, color: color, rect: r)); break
                }
            }
        }
        needsDisplay = true
    }
    func path(_ s: Shape) -> NSBezierPath {
        let r = s.rect
        switch s.kind {
        case "circle": return NSBezierPath(ovalIn: r)
        case "square": return NSBezierPath(rect: r)
        case "triangle":
            let p = NSBezierPath(); p.move(to: NSPoint(x: r.midX, y: r.minY)); p.line(to: NSPoint(x: r.maxX, y: r.maxY))
            p.line(to: NSPoint(x: r.minX, y: r.maxY)); p.close(); return p
        case "diamond":
            let p = NSBezierPath(); p.move(to: NSPoint(x: r.midX, y: r.minY)); p.line(to: NSPoint(x: r.maxX, y: r.midY))
            p.line(to: NSPoint(x: r.midX, y: r.maxY)); p.line(to: NSPoint(x: r.minX, y: r.midY)); p.close(); return p
        default:   // star
            let p = NSBezierPath()
            for i in 0..<10 {
                let a = Double(i) * .pi / 5 - .pi / 2, rad = (i % 2 == 0 ? 1.0 : 0.42) * r.width / 2
                let pt = NSPoint(x: r.midX + rad * cos(a), y: r.midY + rad * sin(a))
                if i == 0 { p.move(to: pt) } else { p.line(to: pt) }
            }
            p.close(); return p
        }
    }
    override func draw(_ dirty: NSRect) {
        NSColor(calibratedRed: 0.93, green: 0.95, blue: 0.9, alpha: 1).setFill(); bounds.fill()
        for s in shapes { s.color.setFill(); path(s).fill() }
    }
    override func mouseDown(with e: NSEvent) {
        let p = convert(e.locationInWindow, from: nil)
        let hit = shapes.first(where: { path($0).contains(p) || $0.rect.insetBy(dx: 4, dy: 4).contains(p) })
        onClick?(hit?.label ?? "miss", p)
        shuffle()
    }
}

/// Icons mode (-mode icons): a toolbar of image-only buttons with no accessibility labels, the case only vision
/// can read. Every press is logged as `icon_click` with the symbol name, then the buttons are reshuffled.
let iconSymbols = ["gearshape", "star", "bell", "trash", "heart", "magnifyingglass", "plus", "pencil", "house",
                   "envelope", "folder", "calendar"]

final class Lab: NSObject, NSApplicationDelegate, WKScriptMessageHandler {
    var iconButtons: [NSButton] = []
    var iconRng = SystemRandomNumberGenerator()

    func layoutIcons() {
        var order = iconButtons; order.shuffle(using: &iconRng)
        for (i, b) in order.enumerated() {
            b.frame = NSRect(x: 16 + (i % 6) * 56, y: 110 - (i / 6) * 56, width: 44, height: 44)
        }
    }

    @objc func onIcon(_ b: NSButton) {
        write(["event": "icon_click", "label": b.identifier?.rawValue ?? "", "t_ns": nowNs()])
        layoutIcons()
    }

    func userContentController(_ c: WKUserContentController, didReceive m: WKScriptMessage) {
        write(["event": "web_click", "label": (m.body as? String) ?? "", "t_ns": nowNs()])
    }

    var window: NSWindow!
    let target = NSButton(title: "Target", target: nil, action: nil)
    let start = NSButton(title: "Start", target: nil, action: nil)
    let tap = NSButton(title: "Tap", target: nil, action: nil)
    let status = NSTextField(labelWithString: "idle")
    let counter = NSTextField(labelWithString: "0")
    var rounds = 20, round = 0, shownAt: UInt64 = 0, taps = 0
    var canvasMode = false
    let canvas = Canvas(frame: NSRect(x: 20, y: 50, width: 320, height: 100))
    var timeout: DispatchWorkItem?
    let log: FileHandle = {
        let dir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/Tachyhand")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let url = dir.appendingPathComponent("reactionlab.jsonl")
        if !FileManager.default.fileExists(atPath: url.path) { FileManager.default.createFile(atPath: url.path, contents: nil) }
        let h = try! FileHandle(forWritingTo: url); h.seekToEndOfFile(); return h
    }()

    func write(_ obj: [String: Any]) {
        var o = obj; o["pid"] = getpid()
        let d = try! JSONSerialization.data(withJSONObject: o, options: [.sortedKeys])
        log.write(d + Data("\n".utf8))
    }

    // Never restore windows or ask to: this app is restarted between benchmark runs.
    func applicationSupportsSecureRestorableState(_ app: NSApplication) -> Bool { false }
    func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool { true }

    func applicationDidFinishLaunching(_ n: Notification) {
        let r = UserDefaults.standard.integer(forKey: "rounds"); if r > 0 { rounds = r }
        canvasMode = UserDefaults.standard.string(forKey: "mode") == "canvas"
        if UserDefaults.standard.string(forKey: "mode") == "web" {
            window = NSWindow(contentRect: NSRect(x: 200, y: 200, width: 520, height: 300),
                              styleMask: [.titled, .closable], backing: .buffered, defer: false)
            window.title = "ReactionLab Web"
            window.isRestorable = false
            let cfg = WKWebViewConfiguration()
            cfg.userContentController.add(self, name: "lab")
            let web = WKWebView(frame: window.contentView!.bounds, configuration: cfg)
            web.autoresizingMask = [.width, .height]
            window.contentView!.addSubview(web)
            web.loadHTMLString(webPage, baseURL: nil)
            write(["event": "web_ready", "t_ns": nowNs()])
            window.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
            return
        }
        if UserDefaults.standard.string(forKey: "mode") == "shapes" {
            window = NSWindow(contentRect: NSRect(x: 200, y: 200, width: 640, height: 420),
                              styleMask: [.titled, .closable], backing: .buffered, defer: false)
            window.title = "ReactionLab Shapes"
            window.isRestorable = false
            let v = Shapes(frame: window.contentView!.bounds)
            v.autoresizingMask = [.width, .height]
            v.onClick = { [weak self] label, p in
                self?.write(["event": "shape_click", "label": label, "x": p.x, "y": p.y, "t_ns": nowNs()])
            }
            window.contentView!.addSubview(v)
            v.shuffle()
            write(["event": "shapes_ready", "t_ns": nowNs()])
            window.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
            return
        }
        if UserDefaults.standard.string(forKey: "mode") == "icons" {
            window = NSWindow(contentRect: NSRect(x: 200, y: 200, width: 360, height: 180),
                              styleMask: [.titled, .closable], backing: .buffered, defer: false)
            window.title = "ReactionLab Icons"
            window.isRestorable = false
            for name in iconSymbols {
                let img = NSImage(systemSymbolName: name, accessibilityDescription: nil)!
                    .withSymbolConfiguration(NSImage.SymbolConfiguration(pointSize: 20, weight: .regular))!
                let b = NSButton(image: img, target: self, action: #selector(onIcon(_:)))
                b.bezelStyle = .regularSquare
                b.identifier = NSUserInterfaceItemIdentifier(name)
                b.setAccessibilityLabel("")        // no name, no help: only the picture says what it is
                b.setAccessibilityHelp(nil)
                b.setAccessibilityIdentifier("")
                window.contentView!.addSubview(b)
                iconButtons.append(b)
            }
            layoutIcons()
            write(["event": "icons_ready", "t_ns": nowNs()])
            window.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
            return
        }
        window = NSWindow(contentRect: NSRect(x: 200, y: 200, width: 360, height: 220),
                          styleMask: [.titled, .closable], backing: .buffered, defer: false)
        window.title = "ReactionLab"
        window.isRestorable = false
        let v = window.contentView!
        for (b, sel, f) in [(start, #selector(onStart), NSRect(x: 20, y: 160, width: 100, height: 32)),
                            (tap, #selector(onTap), NSRect(x: 130, y: 160, width: 100, height: 32)),
                            (target, #selector(onTarget), NSRect(x: 130, y: 80, width: 100, height: 40))] {
            b.target = self; b.action = sel; b.frame = f; v.addSubview(b)
        }
        status.frame = NSRect(x: 20, y: 20, width: 220, height: 20); v.addSubview(status)
        status.setAccessibilityLabel("Status")
        counter.frame = NSRect(x: 260, y: 165, width: 80, height: 20); v.addSubview(counter)
        counter.setAccessibilityLabel("Count")
        target.removeFromSuperview()   // absent from the AX tree until shown (AXCreated on show)
        if canvasMode {
            v.addSubview(canvas)
            canvas.onHit = { [weak self] inside in
                guard let self else { return }
                if inside { self.onTarget() } else { self.write(["event": "false_press", "t_ns": nowNs(), "where": "canvas"]) }
            }
        }
        window.makeKeyAndOrderFront(nil)
    }

    @objc func onStart() {
        round = 0
        write(["event": "session_start", "rounds": rounds, "t_ns": nowNs()])
        scheduleNext()
    }

    var targetShown: Bool { canvasMode ? canvas.targetRect != nil : target.superview != nil }
    func hideTarget() { target.removeFromSuperview(); canvas.targetRect = nil }

    func scheduleNext() {
        hideTarget()
        guard round < rounds else { status.stringValue = "done"; write(["event": "session_done", "t_ns": nowNs()]); return }
        round += 1
        status.stringValue = "round \(round)/\(rounds) waiting"
        let delay = Double.random(in: 0.6...1.5)
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [self] in
            if canvasMode {
                let x = CGFloat.random(in: 0...(canvas.bounds.width - 90)), y = CGFloat.random(in: 0...(canvas.bounds.height - 40))
                canvas.targetRect = NSRect(x: x, y: y, width: 90, height: 40)
                canvas.display()
            } else {
                window.contentView!.addSubview(target)
                target.display()                     // force the draw before stamping
            }
            shownAt = nowNs()
            status.stringValue = "round \(round) GO"
            let r = round
            let w = DispatchWorkItem { [self] in
                guard round == r, targetShown else { return }
                write(["event": "miss", "round": r, "t_show_ns": shownAt])
                scheduleNext()
            }
            timeout = w
            DispatchQueue.main.asyncAfter(deadline: .now() + 5, execute: w)
        }
    }

    @objc func onTarget() {
        let t = nowNs()
        guard targetShown, shownAt > 0 else { write(["event": "false_press", "t_ns": t]); return }
        timeout?.cancel()
        write(["event": "hit", "round": round, "t_show_ns": shownAt, "t_press_ns": t,
               "reaction_ms": Double(t - shownAt) / 1e6])
        shownAt = 0
        scheduleNext()
    }

    @objc func onTap() {
        taps += 1
        counter.stringValue = "\(taps)"
        write(["event": "tap", "n": taps, "t_ns": nowNs()])
    }
}

let app = NSApplication.shared
let lab = Lab()
app.delegate = lab
app.setActivationPolicy(.regular)
app.run()
