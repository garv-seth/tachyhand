import AVFoundation
import CoreMedia
import Foundation
import Speech
import TachyCore

/// Streaming voice front end, all on-device:
///   audio (mic, or a file paced at real time for tests) -> energy VAD -> SpeechAnalyzer segments
///   events: vad {start|end}, speech {text, final, seg}, voice_finalized, voice_source_done
///
/// Segmenting: each stretch of speech gets its OWN analyzer, promoted from a pre-warmed spare and fed
/// ~400 ms of pre-roll from a ring buffer. At VAD end that analyzer is finalized and finished at once,
/// so the final text arrives ~50 ms after the endpointer instead of ~1 s later. (Forcing finalization
/// on one long-lived analyzer corrupts what it transcribes next: measured, "divide 100 by 8" -> "....")
/// Plus `speak` (TTS) with half-duplex muting so it never transcribes itself.
final class VoiceEngine: NSObject, AVSpeechSynthesizerDelegate, @unchecked Sendable {
    let event: (String, [String: Any]) -> Void

    final class Segment {
        let id: Int
        let analyzer: SpeechAnalyzer
        let cont: AsyncStream<AnalyzerInput>.Continuation
        var frames: AVAudioFramePosition = 0
        var results: Task<Void, Never>?
        var cutoff = CMTime.positiveInfinity      // results that start at/after this belong to the next segment
        init(id: Int, analyzer: SpeechAnalyzer, cont: AsyncStream<AnalyzerInput>.Continuation) {
            self.id = id; self.analyzer = analyzer; self.cont = cont
        }
    }

    private let lock = NSLock()
    private var current: Segment?               // fed continuously; its results are the live transcript
    private var spare: Segment?                 // unused (kept for stop())
    private var retiring: [Segment] = []        // still fed until their forced finalize returns
    private var catchup: [AVAudioPCMBuffer] = []  // audio while the next analyzer starts up
    private var starting = false
    private var makingSpare = false
    private var segCounter = 0
    private var ring: [AVAudioPCMBuffer] = []
    private var ringFrames: AVAudioFramePosition = 0
    private var preRollFrames: AVAudioFramePosition = 6400
    private var locale = Locale(identifier: "en-US")
    private var module = "speech"
    private var running = false

    private var feedTask: Task<Void, Never>?
    private var engine: AVAudioEngine?
    private var converter: AVAudioConverter?
    private var targetFormat: AVAudioFormat?
    // VAD state (audio thread)
    private var speaking = false, lastVoiceNs: UInt64 = 0, noiseDb: Float = -60
    private var thresholdDb: Float = -42, hangNs: UInt64 = 200_000_000, adaptive = true
    // TTS
    private let synth = AVSpeechSynthesizer()
    private var muted = false
    private var voice: AVSpeechSynthesisVoice? = {
        let en = AVSpeechSynthesisVoice.speechVoices().filter { $0.language == "en-US" }
        return en.first { $0.quality == .premium } ?? en.first { $0.quality == .enhanced } ?? AVSpeechSynthesisVoice(language: "en-US")
    }()

    init(event: @escaping (String, [String: Any]) -> Void) {
        self.event = event
        super.init()
        synth.delegate = self
    }

    // MARK: segments

    private func newModule() -> (any SpeechModule, (Segment) -> Task<Void, Never>) {
        if module == "dictation" {
            let d = DictationTranscriber(locale: locale, contentHints: [.shortForm], transcriptionOptions: [],
                                         reportingOptions: [.volatileResults], attributeOptions: [])
            return (d, { seg in Task { [weak self] in
                do { for try await r in d.results where CMTimeCompare(r.range.start, seg.cutoff) < 0 {
                    self?.emitText(String(r.text.characters), r.isFinal, seg.id) } }
                catch where !(error is CancellationError) { self?.event("voice_error", ["message": "\(error)"]) } catch {} } })
        }
        let s = SpeechTranscriber(locale: locale, transcriptionOptions: [],
                                  reportingOptions: [.volatileResults, .fastResults], attributeOptions: [])
        return (s, { seg in Task { [weak self] in
            do { for try await r in s.results where CMTimeCompare(r.range.start, seg.cutoff) < 0 {
                self?.emitText(String(r.text.characters), r.isFinal, seg.id) } }
            catch where !(error is CancellationError) { self?.event("voice_error", ["message": "\(error)"]) } catch {} } })
    }

    private func makeSegment() async throws -> Segment {
        let (mod, results) = newModule()
        let an = SpeechAnalyzer(modules: [mod])
        let (stream, cont) = AsyncStream<AnalyzerInput>.makeStream()
        try await an.start(inputSequence: stream)
        let id: Int = lock.withLock { segCounter += 1; return segCounter }
        let seg = Segment(id: id, analyzer: an, cont: cont)
        seg.results = results(seg)
        return seg
    }

    private func ensureSpare() {
        let need: Bool = lock.withLock {
            if spare != nil || makingSpare || !running { return false }
            makingSpare = true; return true
        }
        guard need else { return }
        Task { [weak self] in
            guard let self else { return }
            do {
                let s = try await self.makeSegment()
                self.lock.withLock { self.spare = s; self.makingSpare = false }
            } catch {
                self.lock.withLock { self.makingSpare = false }
                self.event("voice_error", ["message": "spare: \(error)"])
            }
        }
    }

    // MARK: control

    func start(_ p: [String: Any]) throws -> Any {
        stop()
        let source = p["source"] as? String ?? "mic"
        locale = Locale(identifier: p["locale"] as? String ?? "en-US")
        module = p["module"] as? String ?? "speech"
        if let t = p["vad_db"] as? Double { thresholdDb = Float(t); adaptive = false } else { adaptive = true; thresholdDb = -42 }
        hangNs = UInt64((p["hang_ms"] as? Double ?? 200) * 1e6)
        speaking = false; lastVoiceNs = 0; noiseDb = -60
        let path = p["path"] as? String
        if source == "file" && path == nil { throw WorkerError("bad_request", "file source needs path") }
        let tStart = nowNs()
        Task { [self] in
            do {
                let (probe, _) = newModule()
                if let req = try await AssetInventory.assetInstallationRequest(supporting: [probe]) {
                    event("voice_status", ["state": "installing_assets"])
                    try await req.downloadAndInstall()
                }
                guard let fmt = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [probe]) else {
                    throw WorkerError("voice", "no audio format for speech module")
                }
                targetFormat = fmt
                preRollFrames = AVAudioFramePosition(fmt.sampleRate * 0.4)
                running = true
                let first = try await makeSegment()
                lock.withLock { current = first }
                if source == "file" { try startFile(path!, realtime: p["realtime"] as? Bool ?? true) }
                else { try startMic() }
                event("voice_status", ["state": "listening", "source": source, "module": module,
                                       "setup_ms": Double(nowNs() - tStart) / 1e6])
            } catch {
                event("voice_error", ["message": "\(error)"])
            }
        }
        return ["starting": true]
    }

    func stop() {
        running = false
        engine?.inputNode.removeTap(onBus: 0); engine?.stop(); engine = nil
        feedTask?.cancel(); feedTask = nil
        let segs: [Segment] = lock.withLock {
            let s = [current, spare].compactMap { $0 } + retiring
            current = nil; spare = nil; retiring = []; catchup = []; ring = []; ringFrames = 0; starting = false
            return s
        }
        for s in segs {
            s.cont.finish()
            Task { await s.analyzer.cancelAndFinishNow(); s.results?.cancel() }
        }
    }

    // MARK: audio sources

    private func startMic() throws {
        let eng = AVAudioEngine()
        let node = eng.inputNode
        let fmt = node.outputFormat(forBus: 0)
        guard fmt.sampleRate > 0 else { throw WorkerError("no_microphone", "no audio input device") }
        node.installTap(onBus: 0, bufferSize: 512, format: fmt) { [weak self] buf, _ in
            self?.ingest(buf, tNs: nowNs())
        }
        try eng.start()
        engine = eng
    }

    private func startFile(_ path: String, realtime: Bool) throws {
        let file = try AVAudioFile(forReading: URL(fileURLWithPath: path))
        let fmt = file.processingFormat
        let chunk = AVAudioFrameCount(fmt.sampleRate * 0.02)   // 20 ms, like a mic callback
        feedTask = Task.detached { [weak self] in
            let t0 = DispatchTime.now().uptimeNanoseconds
            var n: UInt64 = 0
            func pace() async {
                n += 1
                if realtime {
                    let due = t0 + n * 20_000_000
                    let now = DispatchTime.now().uptimeNanoseconds
                    if due > now { try? await Task.sleep(nanoseconds: due - now) }
                }
            }
            // ~0.3 s of room tone first, so the pre-roll buffer and noise floor settle.
            for _ in 0..<15 where !Task.isCancelled {
                guard let sil = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: chunk) else { break }
                sil.frameLength = chunk; await pace(); self?.ingest(sil, tNs: nowNs())
            }
            while !Task.isCancelled, file.framePosition < file.length {
                guard let buf = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: chunk) else { break }
                do { try file.read(into: buf, frameCount: chunk) } catch { break }
                await pace()
                self?.ingest(buf, tNs: nowNs())
            }
            for _ in 0..<60 where !Task.isCancelled {      // ~1.2 s trailing silence
                guard let sil = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: chunk) else { break }
                sil.frameLength = chunk; await pace(); self?.ingest(sil, tNs: nowNs())
            }
            self?.event("voice_source_done", ["t_ns": nowNs()])
        }
    }

    // MARK: per-buffer: VAD + convert + route to the current segment

    private func convert(_ buf: AVAudioPCMBuffer) -> AVAudioPCMBuffer? {
        guard let target = targetFormat else { return nil }
        if buf.format == target { return buf }
        if converter == nil || converter!.inputFormat != buf.format {
            converter = AVAudioConverter(from: buf.format, to: target)
        }
        guard let conv = converter,
              let o = AVAudioPCMBuffer(pcmFormat: target, frameCapacity:
                    AVAudioFrameCount(Double(buf.frameLength) * target.sampleRate / buf.format.sampleRate) + 64)
        else { return nil }
        var fed = false
        var err: NSError?
        conv.convert(to: o, error: &err) { _, status in
            if fed { status.pointee = .noDataNow; return nil }
            fed = true; status.pointee = .haveData; return buf
        }
        return o
    }

    private func feed(_ seg: Segment, _ b: AVAudioPCMBuffer) {
        let start = CMTime(value: seg.frames, timescale: CMTimeScale(b.format.sampleRate))
        seg.frames += AVAudioFramePosition(b.frameLength)
        seg.cont.yield(AnalyzerInput(buffer: b, bufferStartTime: start))
    }

    private func ingest(_ buf: AVAudioPCMBuffer, tNs: UInt64) {
        let isMuted = lock.withLock { muted }
        guard let out = convert(buf) else { return }
        if isMuted, let ch = out.floatChannelData {   // half duplex: don't transcribe our own TTS
            for c in 0..<Int(out.format.channelCount) { memset(ch[c], 0, Int(out.frameLength) * 4) }
        }
        let edge = vad(buf, tNs: tNs, muted: isMuted)
        var toFinalize: (Segment, CMTime)?
        var startNext = false
        lock.lock()
        for r in retiring { feed(r, out) }            // keep them in real time until finalized
        if let c = current { feed(c, out) } else { catchup.append(out) }
        if edge == .end, let c = current {
            let through = CMTime(value: c.frames, timescale: CMTimeScale(out.format.sampleRate))
            c.cutoff = through                         // later speech belongs to the next analyzer
            current = nil; retiring.append(c); toFinalize = (c, through)
            if !starting { starting = true; startNext = true }
        }
        lock.unlock()
        if let (seg, through) = toFinalize {
            let t0 = nowNs()
            Task { [weak self] in
                try? await seg.analyzer.finalize(through: through)      // final text, ~50 ms
                self?.event("voice_finalized", ["t_ns": nowNs(), "seg": seg.id, "finalize_ms": Double(nowNs() - t0) / 1e6])
                self?.lock.withLock { self?.retiring.removeAll { $0 === seg } }
                seg.cont.finish()                                         // retire it: never reused
                await seg.analyzer.cancelAndFinishNow()
                seg.results?.cancel()
            }
        }
        if startNext {
            Task { [weak self] in
                guard let self else { return }
                do {
                    let s = try await self.makeSegment()
                    self.lock.withLock {
                        for b in self.catchup { self.feed(s, b) }   // nothing heard meanwhile is lost
                        self.catchup = []; self.current = s; self.starting = false
                    }
                } catch {
                    self.lock.withLock { self.starting = false }
                    self.event("voice_error", ["message": "segment: \(error)"])
                }
            }
        }
    }

    private enum Edge { case none, start, end }

    private func vad(_ buf: AVAudioPCMBuffer, tNs: UInt64, muted: Bool) -> Edge {
        guard let ch = buf.floatChannelData, buf.frameLength > 0 else { return .none }
        var sum: Float = 0
        let n = Int(buf.frameLength)
        for i in 0..<n { let v = ch[0][i]; sum += v * v }
        let db = 10 * log10(max(sum / Float(n), 1e-10))
        if adaptive {
            if !speaking { noiseDb = db < noiseDb ? db : noiseDb * 0.995 + db * 0.005 }
            thresholdDb = max(-50, noiseDb + 14)
        }
        let voiced = !muted && db > thresholdDb
        if voiced {
            lastVoiceNs = tNs
            if !speaking { speaking = true; event("vad", ["state": "start", "t_ns": tNs, "db": db]); return .start }
        } else if speaking, tNs - lastVoiceNs >= hangNs {
            speaking = false
            event("vad", ["state": "end", "t_ns": tNs, "speech_end_ns": lastVoiceNs])
            return .end
        }
        return .none
    }

    private func emitText(_ text: String, _ final: Bool, _ seg: Int) {
        event("speech", ["text": text, "final": final, "seg": seg, "t_ns": nowNs()])
    }

    // MARK: TTS

    func speak(_ p: [String: Any]) throws -> Any {
        guard let text = p["text"] as? String, !text.isEmpty else { throw WorkerError("bad_request", "speak needs text") }
        if p["interrupt"] as? Bool ?? true { synth.stopSpeaking(at: .immediate) }
        let u = AVSpeechUtterance(string: text)
        u.voice = voice
        u.rate = Float(p["rate"] as? Double ?? 0.55)
        u.preUtteranceDelay = 0; u.postUtteranceDelay = 0
        lock.withLock { muted = true }
        let t = nowNs()
        synth.speak(u)
        return ["t_ns": t, "voice": voice?.name ?? "default"]
    }

    /// Play a rendered voice file (neural TTS made in Python). Same half-duplex muting as `speak`.
    private var player: AVAudioPlayer?
    private var playTimer: DispatchWorkItem?
    func playAudio(_ p: [String: Any]) throws -> Any {
        guard let path = p["path"] as? String else { throw WorkerError("bad_request", "play_audio needs path") }
        synth.stopSpeaking(at: .immediate)
        playTimer?.cancel(); player?.stop()
        let pl = try AVAudioPlayer(contentsOf: URL(fileURLWithPath: path))
        pl.volume = Float(p["volume"] as? Double ?? 1.0)
        lock.withLock { muted = true }
        let t = nowNs()
        pl.play(); player = pl
        event("speak_started", ["t_ns": t])
        let w = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.lock.withLock { self.muted = false }
            self.event("spoken", ["t_ns": nowNs()])
        }
        playTimer = w
        DispatchQueue.main.asyncAfter(deadline: .now() + pl.duration + 0.15, execute: w)
        return ["t_ns": t, "duration_s": pl.duration]
    }

    func speechSynthesizer(_ s: AVSpeechSynthesizer, didStart u: AVSpeechUtterance) {
        event("speak_started", ["t_ns": nowNs()])
    }
    func speechSynthesizer(_ s: AVSpeechSynthesizer, didFinish u: AVSpeechUtterance) {
        lock.withLock { muted = false }
        event("spoken", ["t_ns": nowNs()])
    }
    func speechSynthesizer(_ s: AVSpeechSynthesizer, didCancel u: AVSpeechUtterance) {
        lock.withLock { muted = false }
    }
}
