import Foundation
import TachyCore
var failures = 0
func expect(_ ok: Bool, _ what: String, line: Int = #line) {
    if !ok { failures += 1; print("FAIL line \(line): \(what)") }
}


func json(_ s: String) -> [String: Any] {
    try! JSONSerialization.jsonObject(with: Data(s.utf8)) as! [String: Any]
}

func candidateMappingIsGeneric() throws {
    let nodes = [
        UINode(id: "e0", role: "AXButton", label: "Save", actions: ["AXPress"]),
        UINode(id: "e1", role: "AXTextField", settable: true),
        UINode(id: "e2", role: "AXButton", label: "Off", enabled: false, actions: ["AXPress"]),
        UINode(id: "e3", role: "AXSlider", actions: ["AXIncrement", "AXDecrement"]),
        UINode(id: "e4", role: "AXStaticText", value: "hi", settable: true),
    ]
    let c = CandidateMapper.candidates(nodes)
    expect(c.map { "\($0.id):\($0.op.rawValue)" } == ["e0:press", "e1:set_value", "e3:increment", "e3:decrement"], #"c.map { "\($0.id):\($0.op.rawValue)" } == ["e0:press", "e1:s"#)
}

func generationGuardRejectsStale() throws {
    var g = GenerationGuard()
    let a = g.bump()
    try g.check(a)
    _ = g.bump()
    expect((try? g.check(a)) == nil, "stale check should throw")
}

func observationSerializationRoundTrips() throws {
    let obs = Observation(generation: 3, app: "x", pid: 1, t_ns: 5,
                          nodes: [UINode(id: "e0", role: "AXButton", label: "7", actions: ["AXPress"])],
                          candidates: [Candidate(id: "e0", op: .press, role: "AXButton", name: "7")], truncated: false)
    let back = try JSONDecoder().decode(Observation.self, from: JSONEncoder().encode(obs))
    expect(back.nodes == obs.nodes && back.candidates == obs.candidates && back.generation == 3, #"back.nodes == obs.nodes && back.candidates == obs.candidates"#)
}

func dispatcherEndToEndOnFixture() throws {
    var events: [String] = []
    let d = Dispatcher(backend: FixtureCalculator(), allow: [FixtureCalculator.bundleId]) { events.append($0) }
    let obs = json(d.handle(#"{"id":1,"method":"observe","params":{"bundle_id":"com.apple.calculator"}}"#))["result"] as! [String: Any]
    let g = obs["generation"] as! Int
    let seven = (obs["candidates"] as! [[String: Any]]).first { $0["name"] as? String == "7" }!["id"] as! String
    let ok = json(d.handle(#"{"id":2,"method":"act","params":{"bundle_id":"com.apple.calculator","generation":\#(g),"target":"\#(seven)","op":"press"}}"#))
    expect(ok["error"] is NSNull || ok["error"] == nil, #"ok["error"] is NSNull || ok["error"] == nil"#)
    // Same generation again is now stale: our own press bumped it.
    let stale = json(d.handle(#"{"id":3,"method":"act","params":{"bundle_id":"com.apple.calculator","generation":\#(g),"target":"\#(seven)","op":"press"}}"#))
    expect((stale["error"] as? [String: Any])?["code"] as? String == "stale", #"(stale["error"] as? [String: Any])?["code"] as? String == "s"#)
}

func dispatcherEnforcesAllowlist() throws {
    let d = Dispatcher(backend: FixtureCalculator(), allow: []) { _ in }
    let r = json(d.handle(#"{"id":1,"method":"observe","params":{"bundle_id":"com.apple.calculator"}}"#))
    expect((r["error"] as? [String: Any])?["code"] as? String == "not_allowed", #"(r["error"] as? [String: Any])?["code"] as? String == "not_a"#)
}

func fixtureComputes() throws {
    let f = FixtureCalculator()
    for k in ["7", "8", "9", "*", "3", "6", "="] { f.press(k) }
    expect(f.display == "28404", #"f.display == "28404""#)
}

let tests: [(String, () throws -> Void)] = [
    ("candidateMappingIsGeneric", candidateMappingIsGeneric),
    ("generationGuardRejectsStale", generationGuardRejectsStale),
    ("observationSerializationRoundTrips", observationSerializationRoundTrips),
    ("dispatcherEndToEndOnFixture", dispatcherEndToEndOnFixture),
    ("dispatcherEnforcesAllowlist", dispatcherEnforcesAllowlist),
    ("fixtureComputes", fixtureComputes),
]
for (name, t) in tests {
    let before = failures
    do { try t() } catch { failures += 1; print("FAIL \(name): threw \(error)") }
    print(failures == before ? "ok   \(name)" : "FAIL \(name)")
}
print("\(tests.count) tests, \(failures) failures")
exit(failures == 0 ? 0 : 1)
