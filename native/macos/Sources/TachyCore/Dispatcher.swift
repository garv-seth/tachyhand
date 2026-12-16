import Foundation

/// JSON-lines request dispatcher. Transport-agnostic: takes a line, returns a line;
/// asynchronous events go through `emit`. Must be called on one thread (main).
public final class Dispatcher {
    let backend: UIBackend
    let allow: Set<String>
    var gen = GenerationGuard()
    var observedApp: String?
    var subscribed: Set<String> = []
    public let emit: (String) -> Void
    /// Methods contributed by other modules (voice, pixel lane, permissions). Same thread rules.
    public var extensions: [String: ([String: Any]) throws -> Any] = [:]

    public init(backend: UIBackend, allow: Set<String>, emit: @escaping (String) -> Void) {
        self.backend = backend; self.allow = allow; self.emit = emit
    }

    static let enc: JSONEncoder = { let e = JSONEncoder(); e.outputFormatting = [.sortedKeys]; return e }()

    public func handle(_ line: String) -> String {
        var reqId: Int? = nil
        do {
            guard let data = line.data(using: .utf8),
                  let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let method = obj["method"] as? String else {
                throw WorkerError("bad_request", "expected {id, method, params}")
            }
            reqId = obj["id"] as? Int
            let params = obj["params"] as? [String: Any] ?? [:]
            let result = try call(method, params)
            return Self.frame(["id": Self.idv(reqId), "result": result])
        } catch let e as WorkerError {
            return Self.frame(["id": Self.idv(reqId), "error": ["code": e.code, "message": e.message]])
        } catch {
            return Self.frame(["id": Self.idv(reqId), "error": ["code": "internal", "message": "\(error)"]])
        }
    }

    public func requireAllowed(_ params: [String: Any]) throws -> String {
        guard let b = params["bundle_id"] as? String else { throw WorkerError("bad_request", "bundle_id required") }
        guard allow.contains(b) else { throw WorkerError("not_allowed", "\(b) is not in the worker allowlist") }
        return b
    }

    func call(_ method: String, _ p: [String: Any]) throws -> Any {
        switch method {
        case "ping":
            return ["backend": backend.kind, "t_ns": nowNs(), "generation": gen.current]
        case "permissions":
            return backend.permissions()
        case "list_apps":
            return try jsonValue(backend.listApps())
        case "launch":
            return try jsonValue(backend.launch(bundleId: try requireAllowed(p)))
        case "subscribe":
            let b = try requireAllowed(p)
            // Backend subscriptions are idempotent per *process*: an app relaunch
            // gets a fresh observer (keying by bundle id alone missed restarts).
            try backend.subscribe(bundleId: b) { [weak self] name in
                DispatchQueue.main.async { self?.onChange(app: b, name: name) }
            }
            subscribed.insert(b)
            return ["subscribed": b, "generation": gen.current]
        case "observe":
            let b = try requireAllowed(p)
            let maxNodes = p["max_nodes"] as? Int ?? 400
            let maxAge = p["max_age_ms"] as? Int ?? 1000
            let snap = try backend.snapshot(bundleId: b, maxNodes: maxNodes, maxAgeMs: maxAge)
            observedApp = b
            let g = gen.bump()   // new ids => new generation
            let obs = Observation(generation: g, app: b, pid: snap.pid, t_ns: nowNs(), nodes: snap.nodes,
                                  candidates: CandidateMapper.candidates(snap.nodes), truncated: snap.truncated,
                                  source: backend.lastSource, state_seq: backend.seq)
            return try jsonValue(obs)
        case "act":
            let b = try requireAllowed(p)
            guard b == observedApp else { throw WorkerError("stale", "no current observation for \(b)") }
            guard let g = p["generation"] as? Int, let target = p["target"] as? String,
                  let opRaw = p["op"] as? String, let op = Op(rawValue: opRaw) else {
                throw WorkerError("bad_request", "act needs generation, target, op")
            }
            // Stale-action rejection, enforced natively. With a state_seq (AX backend) the check is
            // scoped to the target + id validity + window-level changes; otherwise strict global.
            if let since = (p["state_seq"] as? NSNumber)?.uint64Value, since > 0, backend.seq > 0 {
                if let why = backend.staleReason(id: target, since: since) {
                    throw WorkerError("stale", why)
                }
            } else {
                try gen.check(g)
            }
            let t0 = nowNs()
            if (p["wait"] as? Bool) == false {
                // Pipelined: return at dispatch; the app may still be animating (AppKit's
                // AXPress blocks ~100 ms on the highlight). Completion arrives as an event.
                try backend.performAsync(id: target, op: op, value: p["value"] as? String) { [weak self] err in
                    var params: [String: Any] = ["generation": g, "target": target, "t_ns": nowNs(), "ok": err == nil]
                    if let err { params["error"] = ["code": err.code, "message": err.message] }
                    self?.emit(Self.frame(["event": "action_done", "params": params]))
                }
                _ = gen.bump()
                return try jsonValue(Receipt(generation: g, target: target, op: op, t_dispatch_ns: t0, t_done_ns: 0))
            }
            try backend.perform(id: target, op: op, value: p["value"] as? String)
            let t1 = nowNs()
            _ = gen.bump()                        // our own action changes state
            return try jsonValue(Receipt(generation: g, target: target, op: op, t_dispatch_ns: t0, t_done_ns: t1))
        case "simulate_external_change":
            try backend.simulateExternalChange()
            return ["generation": gen.current]
        default:
            if let ext = extensions[method] { return try ext(p) }
            throw WorkerError("bad_request", "unknown method \(method)")
        }
    }

    func onChange(app: String, name: String) {
        let g = gen.bump()
        emit(Self.frame(["event": "ui_changed", "params": ["app": app, "notification": name, "generation": g, "t_ns": nowNs()]]))
    }

    func jsonValue<T: Encodable>(_ v: T) throws -> Any {
        try JSONSerialization.jsonObject(with: Self.enc.encode(v))
    }

    static func idv(_ i: Int?) -> Any { if let i { return i } else { return NSNull() } }

    public func event(_ name: String, _ params: [String: Any]) {
        emit(Self.frame(["event": name, "params": params]))
    }

    static func frame(_ obj: [String: Any]) -> String {
        let data = (try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys])) ?? Data("{}".utf8)
        return String(decoding: data, as: UTF8.self)
    }
}
