import AppKit
import CoreGraphics
import TachyCore

/// Keystrokes delivered to one app's process (CGEvent.postToPid), never to whatever is frontmost.
/// Deliberately small vocabulary: navigation/submit keys and a few non-destructive shortcuts.
enum Keys {
    static let codes: [String: CGKeyCode] = ["return": 36, "enter": 76, "escape": 53, "tab": 48, "space": 49,
                                             "down": 125, "up": 126, "left": 123, "right": 124, "delete": 51]
    // address bar, find, tab, new, select all, copy; ⌘1-⌘4 switch views/modes (Calculator Basic/Scientific, Finder views)
    static let safeCommand: Set<String> = ["l", "f", "t", "n", "a", "c", "1", "2", "3", "4"]
    static let letters: [String: CGKeyCode] = ["a": 0, "c": 8, "f": 3, "l": 37, "n": 45, "t": 17,
                                               "1": 18, "2": 19, "3": 20, "4": 21]

    // shift+digit: view shortcuts in drawing apps (Excalidraw ⇧1 zoom to fit, ⇧2 zoom to selection)
    static let shiftDigits: [String: CGKeyCode] = ["1": 18, "2": 19, "3": 20, "4": 21]

    static func press(bundle: String, key: String, command: Bool, shift: Bool = false) throws -> Any {
        guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: bundle).first else {
            throw WorkerError("not_running", "\(bundle) is not running")
        }
        let k = key.lowercased()
        let code: CGKeyCode
        if shift && !command {
            guard let c = shiftDigits[k] else { throw WorkerError("blocked", "⇧\(key) is not an allowed shortcut") }
            code = c
        } else if command {
            guard safeCommand.contains(k), let c = letters[k] else {
                throw WorkerError("blocked", "⌘\(key) is not an allowed shortcut")
            }
            code = c
        } else {
            guard let c = codes[k] else { throw WorkerError("blocked", "key '\(key)' is not allowed") }
            code = c
        }
        let src = CGEventSource(stateID: .privateState)
        for down in [true, false] {
            guard let e = CGEvent(keyboardEventSource: src, virtualKey: code, keyDown: down) else { continue }
            if command { e.flags = .maskCommand } else if shift { e.flags = .maskShift }
            e.postToPid(app.processIdentifier)
        }
        return ["key": k, "command": command, "shift": shift, "pid": app.processIdentifier, "t_ns": nowNs()]
    }

    /// Types text into the target app's focused element as real keystrokes (Unicode key events to its pid).
    /// Web pages ignore values set through accessibility; typed characters fire their input events.
    static func typeText(bundle: String, text: String) throws -> Any {
        guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: bundle).first else {
            throw WorkerError("not_running", "\(bundle) is not running")
        }
        guard text.count <= 500, !text.contains(where: { $0.isNewline }) else {
            throw WorkerError("blocked", "type_text takes one line of at most 500 characters")
        }
        let src = CGEventSource(stateID: .privateState)
        let units = Array(text.utf16)
        var i = 0
        while i < units.count {
            let chunk = Array(units[i..<min(i + 16, units.count)])
            for down in [true, false] {
                guard let e = CGEvent(keyboardEventSource: src, virtualKey: 0, keyDown: down) else { continue }
                chunk.withUnsafeBufferPointer { e.keyboardSetUnicodeString(stringLength: $0.count, unicodeString: $0.baseAddress) }
                e.postToPid(app.processIdentifier)
            }
            i += 16
            usleep(2000)
        }
        return ["typed": units.count, "pid": app.processIdentifier, "t_ns": nowNs()]
    }
}
