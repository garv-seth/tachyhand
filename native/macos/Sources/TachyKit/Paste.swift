import AppKit
import CoreGraphics
import TachyCore

/// Puts text on the general pasteboard, sends ⌘V to one app's process (never to whatever is frontmost),
/// then puts the user's pasteboard back. The restore is skipped if anything else wrote the pasteboard in between.
/// ⌘V stays out of Keys.safeCommand: this is the only way the worker pastes, and only what it just placed.
enum Paste {
    static func paste(bundle: String, _ p: [String: Any]) throws -> Any {
        guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: bundle).first else {
            throw WorkerError("not_running", "\(bundle) is not running")
        }
        guard let text = p["text"] as? String, !text.isEmpty else { throw WorkerError("bad_params", "text required") }
        guard text.utf8.count <= 4_000_000 else { throw WorkerError("blocked", "paste is limited to 4 MB") }
        let restoreAfter = min(5.0, max(0.1, p["restore_after_s"] as? Double ?? 0.6))

        let pb = NSPasteboard.general
        let saved: [[(NSPasteboard.PasteboardType, Data)]] = (pb.pasteboardItems ?? []).map { item in
            item.types.compactMap { t in item.data(forType: t).map { (t, $0) } }
        }
        pb.clearContents()
        pb.setString(text, forType: .string)
        let ours = pb.changeCount

        let src = CGEventSource(stateID: .privateState)
        for down in [true, false] {
            guard let e = CGEvent(keyboardEventSource: src, virtualKey: 9, keyDown: down) else { continue }   // v
            e.flags = .maskCommand
            e.postToPid(app.processIdentifier)
        }
        let t = nowNs()
        DispatchQueue.global().asyncAfter(deadline: .now() + restoreAfter) {
            guard pb.changeCount == ours else { return }
            pb.clearContents()
            let items: [NSPasteboardItem] = saved.map { pairs in
                let it = NSPasteboardItem()
                for (type, data) in pairs { it.setData(data, forType: type) }
                return it
            }
            if !items.isEmpty { pb.writeObjects(items) }
        }
        return ["pasted": text.utf8.count, "pid": app.processIdentifier, "t_ns": t, "restores_in_s": restoreAfter]
    }
}
