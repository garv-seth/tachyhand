import AppKit
import QuartzCore
import TachyCore

/// "Show me": rings and labels drawn over any app, in a click-through window above everything.
/// Rects arrive in global top-left screen points (the AX frame space). Nothing here clicks or types.
@MainActor
final class Overlay {
    private var window: NSWindow?
    private var hideWork: DispatchWorkItem?
    private var lastPoint: CGPoint?
    static let accent = NSColor(srgbRed: 1.0, green: 0.357, blue: 0.122, alpha: 1)

    private func ensureWindow() -> NSWindow {
        if let w = window { return w }
        let frame = NSScreen.screens.reduce(NSRect.zero) { $0.union($1.frame) }
        let w = NSWindow(contentRect: frame, styleMask: .borderless, backing: .buffered, defer: false)
        w.isOpaque = false; w.backgroundColor = .clear; w.hasShadow = false
        w.level = .screenSaver; w.ignoresMouseEvents = true
        w.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle, .fullScreenAuxiliary]
        let v = NSView(frame: NSRect(origin: .zero, size: frame.size)); v.wantsLayer = true
        w.contentView = v
        window = w
        return w
    }

    /// Global top-left point → the overlay view's bottom-left coordinates.
    private func toView(_ r: CGRect, _ w: NSWindow) -> CGRect {
        let primaryH = NSScreen.screens.first?.frame.height ?? 0
        let flipped = CGRect(x: r.minX, y: primaryH - r.maxY, width: r.width, height: r.height)
        return flipped.offsetBy(dx: -w.frame.minX, dy: -w.frame.minY)
    }

    func show(_ p: [String: Any]) throws -> Any {
        guard let items = p["items"] as? [[String: Any]], !items.isEmpty else {
            throw WorkerError("bad_request", "overlay needs items [{x,y,w,h,label}]")
        }
        let w = ensureWindow()
        guard let root = w.contentView?.layer else { throw WorkerError("internal", "no layer") }
        if !(p["keep"] as? Bool ?? false) { root.sublayers?.forEach { $0.removeFromSuperlayer() } }
        let accent = Overlay.accent.cgColor
        var drawn = 0
        for (i, it) in items.enumerated() {
            guard let x = it["x"] as? Double, let y = it["y"] as? Double,
                  let ww = it["w"] as? Double, let hh = it["h"] as? Double else { continue }
            let pad = it["pad"] as? Double ?? 6
            let r = toView(CGRect(x: x - pad, y: y - pad, width: ww + 2 * pad, height: hh + 2 * pad), w)
            let ring = CAShapeLayer()
            ring.path = CGPath(roundedRect: CGRect(origin: .zero, size: r.size), cornerWidth: 10, cornerHeight: 10, transform: nil)
            ring.frame = r
            ring.fillColor = Overlay.accent.withAlphaComponent(0.10).cgColor
            ring.strokeColor = accent; ring.lineWidth = 4
            ring.shadowColor = accent; ring.shadowOpacity = 0.9; ring.shadowRadius = 12; ring.shadowOffset = .zero
            root.addSublayer(ring)
            // pop in, then breathe
            let pop = CASpringAnimation(keyPath: "transform.scale")
            pop.fromValue = 1.35; pop.toValue = 1.0; pop.damping = 11; pop.initialVelocity = 4
            pop.duration = pop.settlingDuration; pop.beginTime = CACurrentMediaTime() + Double(i) * 0.12
            pop.fillMode = .backwards
            ring.add(pop, forKey: "pop")
            let pulse = CABasicAnimation(keyPath: "lineWidth")
            pulse.fromValue = 4; pulse.toValue = 7; pulse.autoreverses = true; pulse.duration = 0.7
            pulse.repeatCount = .infinity; pulse.beginTime = CACurrentMediaTime() + 0.6
            ring.add(pulse, forKey: "pulse")
            if let label = it["label"] as? String, !label.isEmpty {
                let t = CATextLayer()
                let font = NSFont.systemFont(ofSize: 15, weight: .semibold)
                let size = (label as NSString).size(withAttributes: [.font: font])
                t.string = NSAttributedString(string: label, attributes: [.font: font, .foregroundColor: NSColor.white])
                t.contentsScale = w.backingScaleFactor; t.alignmentMode = .center
                let bw = size.width + 22, bh = size.height + 10
                // beside the ring (never over neighbouring controls) when there's room, else above/below it
                var bf = CGRect(x: r.maxX + 22, y: r.midY - bh / 2, width: bw, height: bh)
                if bf.maxX > root.bounds.maxX - 4 {
                    var by = r.maxY + 8
                    if by + bh > root.bounds.maxY - 4 { by = r.minY - bh - 8 }
                    bf = CGRect(x: max(4, min(r.midX - bw / 2, root.bounds.maxX - bw - 4)), y: by, width: bw, height: bh)
                }
                let bg = CALayer()
                bg.frame = bf
                bg.backgroundColor = accent; bg.cornerRadius = bh / 2
                bg.shadowColor = NSColor.black.cgColor; bg.shadowOpacity = 0.35; bg.shadowRadius = 8; bg.shadowOffset = .zero
                t.frame = CGRect(x: 0, y: (bh - size.height) / 2 - 1, width: bw, height: size.height + 2)
                bg.addSublayer(t)
                root.addSublayer(bg)
                let fade = CABasicAnimation(keyPath: "opacity")
                fade.fromValue = 0; fade.toValue = 1; fade.duration = 0.25
                fade.beginTime = CACurrentMediaTime() + Double(i) * 0.12 + 0.1; fade.fillMode = .backwards
                bg.add(fade, forKey: "fade")
            }
            // a pointer dot that flies from where it last pointed (Skydive-style "I'm looking here")
            let target = CGPoint(x: r.maxX + 1, y: r.midY)     // on the ring's edge: never covers the control
            let dot = CALayer()
            dot.bounds = CGRect(x: 0, y: 0, width: 18, height: 18); dot.cornerRadius = 9
            dot.backgroundColor = accent; dot.borderColor = NSColor.white.cgColor; dot.borderWidth = 2.5
            dot.shadowColor = accent; dot.shadowOpacity = 1; dot.shadowRadius = 10; dot.shadowOffset = .zero
            dot.position = target
            root.addSublayer(dot)
            if let from = lastPoint {
                let fly = CABasicAnimation(keyPath: "position")
                fly.fromValue = NSValue(point: from); fly.toValue = NSValue(point: target)
                fly.duration = 0.35; fly.timingFunction = CAMediaTimingFunction(controlPoints: 0.2, 0.9, 0.3, 1)
                dot.add(fly, forKey: "fly")
            }
            lastPoint = target
            drawn += 1
        }
        w.orderFrontRegardless()
        hideWork?.cancel()
        let ttl = p["ttl_s"] as? Double ?? 4.0
        if ttl > 0 {
            let work = DispatchWorkItem { [weak self] in self?.clear() }
            hideWork = work
            DispatchQueue.main.asyncAfter(deadline: .now() + ttl, execute: work)
        }
        return ["drawn": drawn, "t_ns": nowNs()]
    }

    func clear() {
        window?.contentView?.layer?.sublayers?.forEach { $0.removeFromSuperlayer() }
        window?.orderOut(nil)
    }
}
