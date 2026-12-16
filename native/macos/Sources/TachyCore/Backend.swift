import Foundation

/// What the worker needs from a UI source. The real implementation is AX;
/// the fixture implementation lets IPC/protocol tests run without permissions.
public protocol UIBackend: AnyObject {
    var kind: String { get }
    func permissions() -> [String: Bool]
    func listApps() -> [AppInfo]
    func launch(bundleId: String) throws -> AppInfo
    /// Current tree. A backend may serve a live (event-maintained) tree younger than
    /// maxAgeMs instead of re-walking; ids stay valid until the next full walk.
    func snapshot(bundleId: String, maxNodes: Int, maxAgeMs: Int) throws -> (pid: Int32, nodes: [UINode], truncated: Bool)
    /// "walk" or "live" for the last snapshot.
    var lastSource: String { get }
    func perform(id: String, op: Op, value: String?) throws
    /// Dispatch without blocking the caller; completion runs on main with nil or an error.
    func performAsync(id: String, op: Op, value: String?, completion: @escaping (WorkerError?) -> Void) throws
    /// Deliver UI-change notifications (name) for this app until the process exits.
    func subscribe(bundleId: String, onChange: @escaping @Sendable (String) -> Void) throws
    /// Monotonic change sequence (backend-owned). 0 = backend has no scoped tracking.
    var seq: UInt64 { get }
    /// Why acting on `id` would be stale relative to state seen at `since`, or nil if still valid.
    func staleReason(id: String, since: UInt64) -> String?
    /// Fixture-only hook to simulate an external UI change.
    func simulateExternalChange() throws
}

extension UIBackend {
    public var seq: UInt64 { 0 }
    public func staleReason(id: String, since: UInt64) -> String? { nil }
    public func performAsync(id: String, op: Op, value: String?, completion: @escaping (WorkerError?) -> Void) throws {
        try perform(id: id, op: op, value: value)
        DispatchQueue.main.async { completion(nil) }
    }

    public func simulateExternalChange() throws {
        throw WorkerError("unsupported", "simulate_external_change is fixture-only")
    }
}

/// A deterministic in-memory calculator. It is deliberately shaped like the real
/// macOS Calculator AX tree (window > group > buttons + display static text).
public final class FixtureCalculator: UIBackend {
    public let kind = "fixture"
    public let lastSource = "walk"
    public static let bundleId = "com.apple.calculator"
    public private(set) var display = "0"
    var acc: Double? = nil
    var pendingOp: String? = nil
    var fresh = true
    var idMap: [String: String] = [:]   // id -> button key
    var onChange: (@Sendable (String) -> Void)?
    let asyncEvents: Bool

    public static let buttons: [(String, String)] = [
        ("AC", "All Clear"), ("7", "7"), ("8", "8"), ("9", "9"), ("/", "Divide"),
        ("4", "4"), ("5", "5"), ("6", "6"), ("*", "Multiply"),
        ("1", "1"), ("2", "2"), ("3", "3"), ("-", "Subtract"),
        ("0", "0"), (".", "Point"), ("=", "Equals"), ("+", "Add"),
    ]

    public init(asyncEvents: Bool = false) { self.asyncEvents = asyncEvents }

    public func permissions() -> [String: Bool] { ["accessibility": true, "screen_recording": false] }
    public func listApps() -> [AppInfo] { [AppInfo(bundle_id: Self.bundleId, name: "Calculator", pid: 4242, active: true)] }
    public func launch(bundleId: String) throws -> AppInfo {
        guard bundleId == Self.bundleId else { throw WorkerError("not_found", "fixture only has Calculator") }
        return listApps()[0]
    }

    public func snapshot(bundleId: String, maxNodes: Int, maxAgeMs: Int = 0) throws -> (pid: Int32, nodes: [UINode], truncated: Bool) {
        guard bundleId == Self.bundleId else { throw WorkerError("not_found", "no such app in fixture") }
        var nodes = [UINode(id: "e0", role: "AXWindow", title: "Calculator", depth: 0),
                     UINode(id: "e1", role: "AXGroup", parent: "e0", depth: 1),
                     UINode(id: "e2", role: "AXStaticText", label: "Result", value: display, parent: "e1", depth: 2)]
        idMap = [:]
        for (i, (key, label)) in Self.buttons.enumerated() {
            let id = "e\(i + 3)"
            idMap[id] = key
            nodes.append(UINode(id: id, role: "AXButton", label: label, actions: ["AXPress"], parent: "e1", depth: 2))
        }
        let truncated = nodes.count > maxNodes
        return (4242, Array(nodes.prefix(maxNodes)), truncated)
    }

    public func perform(id: String, op: Op, value: String?) throws {
        guard let key = idMap[id] else { throw WorkerError("not_found", "unknown element \(id)") }
        guard op == .press else { throw WorkerError("unsupported", "\(op.rawValue) not supported on button") }
        press(key)
        fire("AXValueChanged")
    }

    public func subscribe(bundleId: String, onChange: @escaping @Sendable (String) -> Void) throws {
        self.onChange = onChange
    }

    public func simulateExternalChange() throws { fire("AXLayoutChanged") }

    func fire(_ name: String) {
        guard let cb = onChange else { return }
        if asyncEvents { DispatchQueue.main.asyncAfter(deadline: .now() + 0.005) { cb(name) } } else { cb(name) }
    }

    public func press(_ key: String) {
        switch key {
        case "AC": display = "0"; acc = nil; pendingOp = nil; fresh = true
        case "+", "-", "*", "/":
            if let a = acc, let op = pendingOp, !fresh { display = Self.fmt(Self.apply(op, a, Double(display) ?? 0)) }
            acc = Double(display); pendingOp = key; fresh = true
        case "=":
            if let a = acc, let op = pendingOp { display = Self.fmt(Self.apply(op, a, Double(display) ?? 0)) }
            acc = nil; pendingOp = nil; fresh = true
        default:
            if fresh { display = key == "." ? "0." : key; fresh = false } else { display += key }
        }
    }

    static func apply(_ op: String, _ a: Double, _ b: Double) -> Double {
        switch op { case "+": return a + b; case "-": return a - b; case "*": return a * b; default: return b == 0 ? .nan : a / b }
    }
    static func fmt(_ v: Double) -> String {
        if v.isNaN { return "Error" }
        return v == v.rounded() && abs(v) < 1e15 ? String(Int64(v)) : String(v)
    }
}
