import Foundation

/// Turns raw AX nodes into the bounded action space. Generic: no app-specific rules.
public enum CandidateMapper {
    static let textRoles: Set<String> = ["AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"]

    /// Standard window controls have no label, only a subrole. Name them so neither a
    /// model nor the risk policy has to guess what an anonymous button does.
    static let subroleNames = ["AXCloseButton": "Close window", "AXMinimizeButton": "Minimize window",
                               "AXZoomButton": "Zoom window", "AXFullScreenButton": "Full screen"]

    public static func candidates(_ nodes: [UINode]) -> [Candidate] {
        var out: [Candidate] = []
        for var n in nodes where n.enabled {
            if n.name == nil, let sr = n.subrole, let named = subroleNames[sr] { n.label = named }
            let acts = Set(n.actions)
            if acts.contains("AXPress") { out.append(.init(id: n.id, op: .press, role: n.role, name: n.name)) }
            if n.settable && textRoles.contains(n.role) {
                out.append(.init(id: n.id, op: .set_value, role: n.role, name: n.name))
            }
            if acts.contains("AXIncrement") { out.append(.init(id: n.id, op: .increment, role: n.role, name: n.name)) }
            if acts.contains("AXDecrement") { out.append(.init(id: n.id, op: .decrement, role: n.role, name: n.name)) }
            if acts.contains("AXShowMenu") && !acts.contains("AXPress") {
                out.append(.init(id: n.id, op: .show_menu, role: n.role, name: n.name))
            }
        }
        return out
    }

    /// AX action name for a typed op (nil = attribute write, not an action).
    public static func axAction(for op: Op) -> String? {
        switch op {
        case .press: return "AXPress"
        case .increment: return "AXIncrement"
        case .decrement: return "AXDecrement"
        case .show_menu: return "AXShowMenu"
        case .set_value, .focus: return nil
        }
    }
}

/// Generation counter. Any observed UI change or executed action bumps it;
/// an action bound to an older generation is rejected before dispatch.
public struct GenerationGuard: Sendable {
    public private(set) var current = 0
    public init() {}
    public mutating func bump() -> Int { current += 1; return current }
    public func check(_ requested: Int) throws {
        if requested != current {
            throw WorkerError("stale", "action bound to generation \(requested), current is \(current)")
        }
    }
}
