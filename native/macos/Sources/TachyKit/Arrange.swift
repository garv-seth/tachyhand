import AppKit
import ApplicationServices
import TachyCore

/// Place an allowlisted app's main window (demos, recordings, tidy layouts). Accessibility only: no Apple Events.
enum Arrange {
    static func window(bundle: String, _ p: [String: Any]) throws -> Any {
        guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: bundle).first else {
            throw WorkerError("not_running", "\(bundle) is not running")
        }
        let ax = AXUIElementCreateApplication(app.processIdentifier)
        var v: CFTypeRef?
        AXUIElementCopyAttributeValue(ax, kAXWindowsAttribute as CFString, &v)
        guard let wins = v as? [AXUIElement], !wins.isEmpty else { throw WorkerError("no_window", "\(bundle) has no window") }
        // The largest standard window is the main one.
        func size(_ w: AXUIElement) -> CGSize {
            var s: CFTypeRef?; var out = CGSize.zero
            if AXUIElementCopyAttributeValue(w, kAXSizeAttribute as CFString, &s) == .success, let s {
                AXValueGetValue(s as! AXValue, .cgSize, &out)
            }
            return out
        }
        // The app's main window (the newest document after Cmd-N), else the largest.
        var mv: CFTypeRef?
        let main: AXUIElement? = AXUIElementCopyAttributeValue(ax, kAXMainWindowAttribute as CFString, &mv) == .success ? (mv as! AXUIElement) : nil
        let w = main ?? wins.max(by: { size($0).width * size($0).height < size($1).width * size($1).height })!
        if p["minimize_others"] as? Bool ?? false {   // tidy demos: other windows go to the Dock (reversible, nothing closed)
            for o in wins where !CFEqual(o, w) {
                AXUIElementSetAttributeValue(o, kAXMinimizedAttribute as CFString, kCFBooleanTrue)
            }
        }
        if let x = p["x"] as? Double, let y = p["y"] as? Double {
            var pt = CGPoint(x: x, y: y)
            if let val = AXValueCreate(.cgPoint, &pt) { AXUIElementSetAttributeValue(w, kAXPositionAttribute as CFString, val) }
        }
        if let ww = p["w"] as? Double, let hh = p["h"] as? Double {
            var sz = CGSize(width: ww, height: hh)
            if let val = AXValueCreate(.cgSize, &sz) { AXUIElementSetAttributeValue(w, kAXSizeAttribute as CFString, val) }
        }
        if p["raise_"] as? Bool ?? true {
            AXUIElementPerformAction(w, kAXRaiseAction as CFString)
            app.activate()
        }
        var pos: CFTypeRef?; var pt = CGPoint.zero
        if AXUIElementCopyAttributeValue(w, kAXPositionAttribute as CFString, &pos) == .success, let pos {
            AXValueGetValue(pos as! AXValue, .cgPoint, &pt)
        }
        let s = size(w)
        return ["x": pt.x, "y": pt.y, "w": s.width, "h": s.height]
    }
}
