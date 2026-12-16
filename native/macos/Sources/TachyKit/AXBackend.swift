import AppKit
import ApplicationServices
import TachyCore

/// Real macOS Accessibility backend. Reads only the allowlisted app's tree.
public final class AXBackend: UIBackend {
    public let kind = "ax"
    public init() {}
    private var handles: [String: AXUIElement] = [:]
    private var observers: [String: AXObserver] = [:]
    private var callbacks: [String: @Sendable (String) -> Void] = [:]

    static let attrs = ["AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXValue",
                        "AXEnabled", "AXFocused", "AXPosition", "AXSize", "AXChildren"] as CFArray

    static let notifications = ["AXValueChanged", "AXFocusedUIElementChanged", "AXUIElementDestroyed",
                                "AXCreated", "AXWindowCreated", "AXTitleChanged", "AXLayoutChanged",
                                "AXSelectedChildrenChanged", "AXMenuOpened", "AXMenuClosed",
                                "AXFocusedWindowChanged", "AXSheetCreated", "AXDrawerCreated", "AXWindowMiniaturized"]
    /// Changes that can put something modal/new in front of every element: invalidate all decisions.
    static let windowLevel: Set<String> = ["AXWindowCreated", "AXFocusedWindowChanged", "AXSheetCreated",
                                           "AXDrawerCreated", "AXMenuOpened", "AXMenuClosed", "AXWindowMiniaturized"]

    public func permissions() -> [String: Bool] {
        ["accessibility": AXIsProcessTrusted(), "screen_recording": CGPreflightScreenCaptureAccess()]
    }

    public func listApps() -> [AppInfo] {
        NSWorkspace.shared.runningApplications
            .filter { $0.activationPolicy == .regular }
            .map { AppInfo(bundle_id: $0.bundleIdentifier ?? "", name: $0.localizedName ?? "",
                           pid: $0.processIdentifier, active: $0.isActive) }
    }

    private func running(_ bundleId: String) -> NSRunningApplication? {
        NSRunningApplication.runningApplications(withBundleIdentifier: bundleId).first
    }

    public func launch(bundleId: String) throws -> AppInfo {
        if running(bundleId) == nil {
            guard let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: bundleId) else {
                throw WorkerError("not_found", "no app for \(bundleId)")
            }
            let cfg = NSWorkspace.OpenConfiguration()
            cfg.activates = true   // many apps create no window until activated
            let sem = DispatchSemaphore(value: 0)
            NSWorkspace.shared.openApplication(at: url, configuration: cfg) { _, _ in sem.signal() }
            // Spin the run loop while waiting so we don't deadlock main.
            let deadline = Date().addingTimeInterval(10)
            while sem.wait(timeout: .now()) == .timedOut && Date() < deadline {
                RunLoop.current.run(until: Date().addingTimeInterval(0.02))
            }
        }
        guard let app = running(bundleId) else { throw WorkerError("not_found", "\(bundleId) did not start") }
        // Ensure a window exists: activate and wait briefly for AXWindows to populate.
        let root = AXUIElementCreateApplication(app.processIdentifier)
        let deadline = Date().addingTimeInterval(3)
        while Date() < deadline {
            var w: CFTypeRef?
            AXUIElementCopyAttributeValue(root, "AXWindows" as CFString, &w)
            if let ws = w as? [AXUIElement], !ws.isEmpty { break }
            app.activate()
            RunLoop.current.run(until: Date().addingTimeInterval(0.05))
        }
        return AppInfo(bundle_id: bundleId, name: app.localizedName ?? "", pid: app.processIdentifier, active: app.isActive)
    }

    // MARK: live tree
    // The tree is walked once, then kept current from AXObserver notifications:
    // value/title/focus changes re-read just that element; creation/destruction
    // (or anything unrecognised) marks it dirty so the next snapshot re-walks.
    struct ElKey: Hashable {
        let el: AXUIElement
        func hash(into h: inout Hasher) { h.combine(CFHash(el)) }
        static func == (a: ElKey, b: ElKey) -> Bool { CFEqual(a.el, b.el) }
    }
    struct Static { let actions: [String]; let settable: Bool }
    private var staticCache: [ElKey: Static] = [:]
    private var idOf: [ElKey: Int] = [:]
    private var childKeys: [Int: [ElKey]] = [:]      // node index -> its children at walk time
    private var parentIdx: [Int: Int] = [:]
    private var nodes: [UINode] = []
    private var treeApp: String?
    private var treeMaxNodes = 0
    private var truncated = false
    private var dirty = true
    private var walkedAt = Date.distantPast
    public private(set) var lastSource = "walk"
    // Scoped staleness bookkeeping (all on main).
    public private(set) var seq: UInt64 = 1
    private var walkSeq: UInt64 = 0          // ids were (re)assigned at this seq
    private var windowSeq: UInt64 = 0        // last window-level change
    private var nodeSeq: [Int: UInt64] = [:] // last change of each node

    public func staleReason(id: String, since: UInt64) -> String? {
        guard let idx = Int(id.dropFirst()) else { return "bad id" }
        if walkSeq > since { return "element ids reassigned since the observation (re-walk)" }
        if windowSeq > since { return "a window/sheet/menu changed since the observation" }
        if let n = nodeSeq[idx], n > since { return "target \(id) changed since the observation" }
        return nil
    }
    public private(set) var stats = ["walks": 0, "live": 0, "refreshes": 0, "invalidations": 0]

    static let dynAttrs = ["AXTitle", "AXDescription", "AXValue", "AXEnabled", "AXFocused", "AXPosition", "AXSize"] as CFArray
    static let refreshOn: Set<String> = ["AXValueChanged", "AXTitleChanged", "AXFocusedUIElementChanged",
                                         "AXLayoutChanged", "AXSelectedChildrenChanged"]

    public func snapshot(bundleId: String, maxNodes: Int, maxAgeMs: Int) throws -> (pid: Int32, nodes: [UINode], truncated: Bool) {
        guard AXIsProcessTrusted() else { throw WorkerError("permission", "Accessibility permission not granted to this process") }
        guard let app = running(bundleId) else { throw WorkerError("not_found", "\(bundleId) not running") }
        let fresh = !dirty && treeApp == bundleId && treePid == app.processIdentifier
            && treeMaxNodes == maxNodes && !nodes.isEmpty
            && observerPid[bundleId] == app.processIdentifier && Date().timeIntervalSince(walkedAt) * 1000 < Double(maxAgeMs)
        if fresh {
            lastSource = "live"; stats["live", default: 0] += 1
            return (app.processIdentifier, nodes, truncated)
        }
        walk(app: app, bundleId: bundleId, maxNodes: maxNodes)
        return (app.processIdentifier, nodes, truncated)
    }

    private func walk(app: NSRunningApplication, bundleId: String, maxNodes: Int) {
        let root = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(root, 0.5)
        var windows: CFTypeRef?
        AXUIElementCopyAttributeValue(root, "AXWindows" as CFString, &windows)
        let starts = (windows as? [AXUIElement]) ?? []
        handles = [:]; idOf = [:]; nodes = []; childKeys = [:]; parentIdx = [:]
        var queue: [(AXUIElement, String?, Int)] = starts.map { ($0, nil, 0) }
        truncated = false
        var i = 0
        var visited = Set<ElKey>()
        while i < queue.count {
            if nodes.count >= maxNodes { truncated = true; break }
            let (el, parent, depth) = queue[i]; i += 1
            let key = ElKey(el: el)
            guard visited.insert(key).inserted else { continue }      // some apps expose cycles (app inside app)
            var values: CFArray?
            guard AXUIElementCopyMultipleAttributeValues(el, Self.attrs, [], &values) == .success,
                  let v = values as? [AnyObject], v.count == 10 else { continue }
            let role = Self.str(v[0]) ?? ""
            // The menu bar is not part of a window's UI (and holds Restart/Log Out/Quit): never walk it.
            if role == "AXMenuBar" || role == "AXMenuBarItem" { continue }
            if role == "AXApplication" && depth > 0 { continue }        // e.g. Clock nests the app inside itself
            let st: Static
            if let cached = staticCache[key] { st = cached } else {
                var actionNames: CFArray?
                AXUIElementCopyActionNames(el, &actionNames)
                var settable = DarwinBoolean(false)
                AXUIElementIsAttributeSettable(el, "AXValue" as CFString, &settable)
                st = Static(actions: (actionNames as? [String]) ?? [], settable: settable.boolValue)
                staticCache[key] = st
            }
            let idx = nodes.count
            let id = "e\(idx)"
            handles[id] = el
            idOf[key] = idx
            nodes.append(UINode(
                id: id, role: Self.str(v[0]) ?? "AXUnknown", subrole: Self.str(v[1]),
                title: Self.str(v[2]), label: Self.str(v[3]), value: Self.valueString(v[4]),
                enabled: (v[5] as? Bool) ?? true, focused: (v[6] as? Bool) ?? false,
                frame: Self.frame(v[7], v[8]), actions: st.actions,
                settable: st.settable, parent: parent, depth: depth))
            if let p = parent, let pi = Int(p.dropFirst()) { parentIdx[idx] = pi }
            if let kids = v[9] as? [AXUIElement] {
                childKeys[idx] = kids.map { ElKey(el: $0) }
                queue += kids.map { ($0, id, depth + 1) }
            }
        }
        if staticCache.count > 20_000 { staticCache = [:] }
        treeApp = bundleId; treePid = app.processIdentifier; treeMaxNodes = maxNodes; dirty = false; walkedAt = Date()
        seq += 1; walkSeq = seq; nodeSeq = [:]
        lastSource = "walk"; stats["walks", default: 0] += 1
    }

    /// Apply one notification to the live tree. Called on the main run loop.
    func apply(notification: String, element: AXUIElement) {
        seq += 1
        if Self.windowLevel.contains(notification) { windowSeq = seq }
        if let idx = idOf[ElKey(el: element)] { nodeSeq[idx] = seq }   // target-scoped staleness
        guard !dirty else { return }
        if Self.refreshOn.contains(notification), let idx = idOf[ElKey(el: element)] {
            var values: CFArray?
            guard AXUIElementCopyMultipleAttributeValues(element, Self.dynAttrs, [], &values) == .success,
                  let v = values as? [AnyObject], v.count == 7 else { dirty = true; return }
            var n = nodes[idx]
            n.title = Self.str(v[0]); n.label = Self.str(v[1]); n.value = Self.valueString(v[2])
            n.enabled = (v[3] as? Bool) ?? true; n.focused = (v[4] as? Bool) ?? false
            n.frame = Self.frame(v[5], v[6])
            if notification == "AXFocusedUIElementChanged" {
                for j in nodes.indices where nodes[j].focused && j != idx { nodes[j].focused = false }
            }
            nodes[idx] = n
            stats["refreshes", default: 0] += 1
            // Apps often add/remove siblings without posting AXCreated/AXUIElementDestroyed
            // (e.g. AppKit addSubview). Re-check the changed element's parent child list.
            if let pi = parentIdx[idx], let pel = handles["e\(pi)"] {
                var kids: CFTypeRef?
                if AXUIElementCopyAttributeValue(pel, "AXChildren" as CFString, &kids) != .success
                    || ((kids as? [AXUIElement]) ?? []).map({ ElKey(el: $0) }) != (childKeys[pi] ?? []) {
                    dirty = true
                    stats["invalidations", default: 0] += 1
                }
            }
        } else {
            dirty = true          // structural or unknown element: re-walk on next snapshot
            stats["invalidations", default: 0] += 1
        }
    }

    private let actionQueue = DispatchQueue(label: "tachyhand.ax-actions")   // serial: preserves action order

    public func performAsync(id: String, op: Op, value: String?, completion: @escaping (WorkerError?) -> Void) throws {
        guard let el = handles[id] else { throw WorkerError("not_found", "unknown element \(id)") }
        if op == .set_value && value == nil { throw WorkerError("bad_request", "set_value needs value") }
        actionQueue.async {
            let err = Self.run(el, op, value)
            let we = err == .success ? nil : WorkerError("ax_error", "\(op.rawValue) on \(id) failed: AXError \(err.rawValue)")
            DispatchQueue.main.async { completion(we) }
        }
    }

    static func run(_ el: AXUIElement, _ op: Op, _ value: String?) -> AXError {
        switch op {
        case .set_value: return AXUIElementSetAttributeValue(el, "AXValue" as CFString, (value ?? "") as CFString)
        case .focus: return AXUIElementSetAttributeValue(el, "AXFocused" as CFString, kCFBooleanTrue)
        default: return AXUIElementPerformAction(el, CandidateMapper.axAction(for: op)! as CFString)
        }
    }

    public func perform(id: String, op: Op, value: String?) throws {
        guard let el = handles[id] else { throw WorkerError("not_found", "unknown element \(id)") }
        let err: AXError
        switch op {
        case .set_value:
            guard let value else { throw WorkerError("bad_request", "set_value needs value") }
            err = AXUIElementSetAttributeValue(el, "AXValue" as CFString, value as CFString)
        case .focus:
            err = AXUIElementSetAttributeValue(el, "AXFocused" as CFString, kCFBooleanTrue)
        default:
            err = AXUIElementPerformAction(el, CandidateMapper.axAction(for: op)! as CFString)
        }
        guard err == .success else { throw WorkerError("ax_error", "\(op.rawValue) on \(id) failed: AXError \(err.rawValue)") }
    }

    public func subscribe(bundleId: String, onChange: @escaping @Sendable (String) -> Void) throws {
        guard let app = running(bundleId) else { throw WorkerError("not_found", "\(bundleId) not running") }
        if observerPid[bundleId] == app.processIdentifier { return }          // already observing this process
        if let old = observers[bundleId] {
            CFRunLoopRemoveSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(old), .defaultMode)
        }
        var obs: AXObserver?
        let cb: AXObserverCallback = { _, element, notification, refcon in
            guard let refcon else { return }
            let box = Unmanaged<CallbackBox>.fromOpaque(refcon).takeUnretainedValue()
            box.backend?.apply(notification: notification as String, element: element)
            box.fn(notification as String)
        }
        guard AXObserverCreate(app.processIdentifier, cb, &obs) == .success, let obs else {
            throw WorkerError("ax_error", "AXObserverCreate failed")
        }
        let boxObj = CallbackBox(onChange); boxObj.backend = self
        let box = Unmanaged.passRetained(boxObj).toOpaque()  // lives for process lifetime
        let root = AXUIElementCreateApplication(app.processIdentifier)
        for n in Self.notifications { AXObserverAddNotification(obs, root, n as CFString, box) }
        CFRunLoopAddSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(obs), .defaultMode)
        observers[bundleId] = obs
        observerPid[bundleId] = app.processIdentifier
        subscribedApps.insert(bundleId)
        dirty = true
        callbacks[bundleId] = onChange
    }

    // MARK: helpers
    final class CallbackBox {
        let fn: @Sendable (String) -> Void
        weak var backend: AXBackend?
        init(_ f: @escaping @Sendable (String) -> Void) { fn = f }
    }
    private var subscribedApps: Set<String> = []
    private var observerPid: [String: pid_t] = [:]
    private var treePid: pid_t = 0

    static func str(_ o: AnyObject) -> String? { (o as? String).flatMap { $0.isEmpty ? nil : $0 } }

    static func valueString(_ o: AnyObject) -> String? {
        if let s = o as? String { return s.count > 2000 ? String(s.prefix(2000)) : s }
        if let n = o as? NSNumber { return n.stringValue }
        return nil
    }

    static func frame(_ pos: AnyObject, _ size: AnyObject) -> [Double]? {
        guard CFGetTypeID(pos) == AXValueGetTypeID(), CFGetTypeID(size) == AXValueGetTypeID() else { return nil }
        var p = CGPoint.zero, s = CGSize.zero
        AXValueGetValue(pos as! AXValue, .cgPoint, &p)
        AXValueGetValue(size as! AXValue, .cgSize, &s)
        let v = [p.x, p.y, s.width, s.height].map(Double.init)
        return v.allSatisfy(\.isFinite) ? v : nil     // some apps report infinite sizes; JSON can't carry them
    }
}
