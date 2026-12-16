import Foundation

/// Monotonic clock shared with the Python runtime (time.CLOCK_UPTIME_RAW).
public func nowNs() -> UInt64 { clock_gettime_nsec_np(CLOCK_UPTIME_RAW) }

/// One accessibility element, flattened. `id` is valid only for the
/// observation generation that produced it.
public struct UINode: Codable, Equatable, Sendable {
    public var id: String
    public var role: String
    public var subrole: String?
    public var title: String?
    public var label: String?      // AXDescription
    public var value: String?
    public var enabled: Bool
    public var focused: Bool
    public var frame: [Double]?    // x, y, w, h (screen points)
    public var actions: [String]   // raw AX action names
    public var settable: Bool      // AXValue settable
    public var parent: String?
    public var depth: Int

    public init(id: String, role: String, subrole: String? = nil, title: String? = nil,
                label: String? = nil, value: String? = nil, enabled: Bool = true,
                focused: Bool = false, frame: [Double]? = nil, actions: [String] = [],
                settable: Bool = false, parent: String? = nil, depth: Int = 0) {
        self.id = id; self.role = role; self.subrole = subrole; self.title = title
        self.label = label; self.value = value; self.enabled = enabled; self.focused = focused
        self.frame = frame; self.actions = actions; self.settable = settable
        self.parent = parent; self.depth = depth
    }

    /// Best human-readable name for matching.
    public var name: String? {
        for s in [label, title] { if let s, !s.isEmpty { return s } }
        return nil
    }
}

/// Typed operations. A model or policy can only pick from these.
public enum Op: String, Codable, CaseIterable, Sendable {
    case press, set_value, focus, increment, decrement, show_menu
}

public struct Candidate: Codable, Equatable, Sendable {
    public var id: String
    public var op: Op
    public var role: String
    public var name: String?
    public init(id: String, op: Op, role: String, name: String?) {
        self.id = id; self.op = op; self.role = role; self.name = name
    }
}

public struct Observation: Codable, Sendable {
    public var generation: Int
    public var app: String
    public var pid: Int32
    public var t_ns: UInt64
    public var nodes: [UINode]
    public var candidates: [Candidate]
    public var truncated: Bool
    public var source: String = "walk"
    public var state_seq: UInt64 = 0
    public init(generation: Int, app: String, pid: Int32, t_ns: UInt64, nodes: [UINode],
                candidates: [Candidate], truncated: Bool, source: String = "walk", state_seq: UInt64 = 0) {
        self.source = source; self.state_seq = state_seq
        self.generation = generation; self.app = app; self.pid = pid; self.t_ns = t_ns
        self.nodes = nodes; self.candidates = candidates; self.truncated = truncated
    }
}

public struct Receipt: Codable, Sendable {
    public var generation: Int        // generation the action was bound to
    public var target: String
    public var op: Op
    public var t_dispatch_ns: UInt64
    public var t_done_ns: UInt64
}

public struct AppInfo: Codable, Sendable {
    public var bundle_id: String
    public var name: String
    public var pid: Int32
    public var active: Bool
    public init(bundle_id: String, name: String, pid: Int32, active: Bool) {
        self.bundle_id = bundle_id; self.name = name; self.pid = pid; self.active = active
    }
}

public struct WorkerError: Error, Codable, Sendable {
    public var code: String      // stale | not_found | not_allowed | unsupported | ax_error | bad_request | permission
    public var message: String
    public init(_ code: String, _ message: String) { self.code = code; self.message = message }
}
