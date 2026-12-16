// swift-tools-version:6.0
import PackageDescription

let v5: [SwiftSetting] = [.swiftLanguageMode(.v5)]

let package = Package(
    name: "tachyworker",
    platforms: [.macOS("26.0")],
    products: [
        .library(name: "TachyKit", type: .dynamic, targets: ["TachyKit"]),
    ],
    targets: [
        // Pure, permission-free logic: protocol types, candidates, generation guard, fixture, dispatcher.
        .target(name: "TachyCore", swiftSettings: v5),
        // AX backend + transports (stdio / unix socket). Built as a dylib so the TCC host stays stable.
        .target(name: "TachyKit", dependencies: ["TachyCore"], swiftSettings: v5),
        // Stdio worker for tests/fixtures.
        .executableTarget(name: "tachyworker", dependencies: ["TachyKit"], swiftSettings: v5),
        // Stable TCC host: dlopen()s libTachyKit.dylib. Change rarely (re-grant needed).
        .executableTarget(name: "tachyhost", swiftSettings: v5),
        // Ground-truth latency fixture app (records its own show/press timestamps).
        .executableTarget(name: "reactionlab", swiftSettings: v5),
        // Self-test runner (works with Command Line Tools; no XCTest/swift-testing needed).
        .executableTarget(name: "tachyselftest", dependencies: ["TachyCore"], swiftSettings: v5),
    ]
)
