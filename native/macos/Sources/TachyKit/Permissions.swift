import ApplicationServices
import AVFoundation
import CoreGraphics
import Foundation
import Speech

/// All TCC state lives with the host app (the responsible process), so prompts must come from here.
enum Permissions {
    static func status() -> [String: Any] {
        let mic: String = {
            switch AVCaptureDevice.authorizationStatus(for: .audio) {
            case .authorized: return "granted"; case .denied: return "denied"
            case .restricted: return "restricted"; default: return "not_asked" }
        }()
        let speech: String = {
            switch SFSpeechRecognizer.authorizationStatus() {
            case .authorized: return "granted"; case .denied: return "denied"
            case .restricted: return "restricted"; default: return "not_asked" }
        }()
        return ["accessibility": AXIsProcessTrusted(), "screen_recording": CGPreflightScreenCaptureAccess(), "post_events": CGPreflightPostEventAccess(),
                "microphone": mic, "speech_recognition": speech,
                "microphone_devices": AVCaptureDevice.DiscoverySession(deviceTypes: [.microphone, .external],
                                                                     mediaType: .audio, position: .unspecified).devices.map(\.localizedName)]
    }

    /// Shows every missing system prompt once. The user still decides in System Settings.
    static func request() -> [String: Any] {
        if !AXIsProcessTrusted() {
            _ = AXIsProcessTrustedWithOptions(["AXTrustedCheckOptionPrompt": true] as CFDictionary)
        }
        if !CGPreflightScreenCaptureAccess() { _ = CGRequestScreenCaptureAccess() }
        if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
            AVCaptureDevice.requestAccess(for: .audio) { _ in }
        }
        if SFSpeechRecognizer.authorizationStatus() == .notDetermined {
            SFSpeechRecognizer.requestAuthorization { _ in }
        }
        return status()
    }
}
