# Tachyhand
<!-- mcp-name: io.github.garv-seth/tachyhand -->

**The open-source, fully local alternative to OpenAI Skydive.** Talk to your Mac and it uses your apps.
Speech, models, vision and voice all run on the Mac: no cloud, no API key, nothing leaves the machine.

<p align="center"><img src="docs/media/hero.gif" width="760" alt="2048 played by voice, then Excalidraw drawn from a spoken explanation, real time"></p>

```
pip install 'tachyhand[voice,camera]'
tachyhand setup --voice --camera
tachyhand jarvis
```

- **Fast:** a spoken word becomes an arrow key **185 ms** after you stop talking; model-decided clicks in **78 ms**
  (timed by the app being clicked). It reads the accessibility tree instead of streaming screenshots, and a 4B model
  decides with one token.
- **Plays 2048 by voice, then wins it on its own.** Draws your architecture in Excalidraw while you explain it.
- **Knows who's who on camera:** "this is Sam" → name tag. Faces stay on the Mac; the vision model only sees them blurred.
- **"Show me how…"** rings the right button in any app, and clicks nothing.
- **Any MCP client** (Claude Code, Codex, Cursor) can drive it: `claude mcp add tachyhand -- tachyhand mcp`.
- **Android phones too (experimental):** "on my phone, turn on dark mode", over ADB with the same local models. No root, no Play Store app. [docs/PHONE.md](docs/PHONE.md)

**The models**, all local, all downloaded by `tachyhand setup`:

| Job | Model | Size on disk |
|---|---|---|
| Picks each click/key (executor) | Qwen3-4B-Instruct-2507, Q4_K_M (`qwen3:4b-instruct`) on llama.cpp | 2.5 GB |
| Plans steps, reads icons, draws diagrams | Qwen3.5-9B, Q4_K_M + vision projector (`qwen3.5:9b-q4_K_M`) on llama.cpp | 5.6 + 0.9 GB |
| Hears you | Apple on-device speech (SpeechAnalyzer / SFSpeechRecognizer, on-device only) | built into macOS |
| Talks back | Kokoro-82M (ONNX), voice `af_heart` | 0.35 GB |
| Faces (camera, optional) | YuNet detector + SFace embeddings (OpenCV) | 0.04 GB |

The 9B is optional (`--planner 4b` runs on the 4B alone). Any OpenAI-compatible endpoint can replace either one.
Memory in use, measured on a Mac mini: **about 6 GB with the 4B alone, about 15 GB with both** (weights, context
cache and a 1 GB prompt cache each). The 4B alone fits a 16 GB Mac.

**[Watch the demo, 59 s](https://github.com/garv-seth/tachyhand/releases/download/v0.6.0/tachyhand-local-demos.mp4)**
(every clip real time; numbers from the logs). Honest limits are below and in [BENCHMARKS.md](BENCHMARKS.md).

```
"Calculator, compute 12 times 9"        speech ends ──► 306 ms first action ──► 416 ms "108" (spoken)
"In calculator… divide 100 by 8"         pause merged  ──► 293 ms first action ──► 413 ms "12.5"
"Open TextEdit and write a haiku…"                      ──► 595 ms first words ──► 1.2 s done
"…stop"                                                 ──► task cancelled 251 ms after the word ends
"What does laconic mean?"                               ──► 0.37 s "Laconic: using very few words."
"Go to en.wikipedia.org/wiki/Alan_Turing and tell me the year he was born" ──► 4.8 s "…born in 1912."
"up" … "left" … "play by yourself"        2048 in Safari ──► key 190 ms after the word; won in 894 moves / 159 s
"The gateway checks every request with the auth service…" ──► box + arrow on an Excalidraw canvas ~1 s later
"This is Maya." (camera)                   ──► name tag on her face ~0.3 s later; "Who's here?" ──► "Maya and Theo."
"Show me how to turn on dark mode"                      ──► a ring around Appearance in System Settings, 1.4 s
```
Measured on a Mac mini (M5 Pro), synthesized speech streamed at real time; see [BENCHMARKS.md](BENCHMARKS.md).

## How it works

```
 mic ─► VAD ─► on-device SpeechAnalyzer (fresh analyzer per utterance, forced finalize at end of speech)
                     │ command (~250 ms after you stop)
                     ▼
 route app ─► rule rungs (explicit presses, spoken arithmetic: no model)
          └─► planner (local 9B, or the 4B): remaining steps as text, one call
                     │ "press 5" / type "…" into X / write … into X / done: …
                     ▼
 executor: exact label, else drawn-text match, else one-token 4B choice over the real controls
                     │ Action{generation, target, op}
                     ▼
 validator ── allowlisted app? offered control? consequential (send/delete/buy/close…) → stop for you
                     ▼
 native worker (Swift, persistent): live AX tree · scoped stale-action rejection · AX actions
           + pixel lane: ScreenCaptureKit frame diff → Vision OCR → guarded synthetic click
           + vision rung: numbered boxes over the window's controls → the 9B (multimodal) picks one → AX
           + pointing: no controls at all (canvas, map) → the 9B points → guarded click at that spot
                     ▼
 event-driven settle ─► re-observe ─► planner confirms done ─► answer step (questions) ─► spoken result
```

Design rules: candidates come from the OS, never the model; screen text is untrusted data; the
worker rejects actions on state that changed under them; a decision is verified by re-observing,
not by the action's receipt. Models are swappable (any OpenAI-compatible server).

## Setup

Apple Silicon Mac, macOS 26+, Swift (`xcode-select --install`), [uv](https://docs.astral.sh/uv/), and
[Ollama](https://ollama.com) (used only to download the models; Tachyhand serves them itself with llama.cpp's
`llama-server`, which ships inside Ollama.app or comes from `brew install llama.cpp`).

```bash
git clone https://github.com/garv-seth/tachyhand && cd tachyhand
uv tool install .           # puts `tachyhand` on your PATH
tachyhand setup             # builds the native host app, downloads + starts the models (~9 GB), checks everything
```

Then grant **Tachyhand** in System Settings → Privacy & Security: Accessibility and Screen & System Audio
Recording (plus Microphone and Speech Recognition for voice). The grant belongs to a small, stable host app, so
rebuilding keeps it. Check with `tachyhand doctor`.

```bash
tachyhand do "In Calculator, what is the square root of 144"
tachyhand do "What does the word laconic mean?" --speak
tachyhand listen --speak    # voice: needs a microphone; say "stop" to cancel
tachyhand do "Compute 12 times 9 in Calculator, then write the result in TextEdit"   # across apps
```

**From Claude Code, Codex, Cursor or any MCP client:**
```bash
claude mcp add tachyhand -- tachyhand mcp
```
Tools: `do` (a plain-English command), `observe` (an app's controls), `diagram` (boxes and arrows drawn in Excalidraw: "draw our architecture"), `look` (a screenshot of an app's window).
Consequential actions come back as `needs_review` — an MCP client can't approve them.

**Record a demo** of only the apps involved (nothing else on screen is captured):
```bash
tachyhand record my-demo "In Calculator, what is 7 times 6" "What does laconic mean?"
```

Models run in Tachyhand's own `llama-server` processes, never in a shared daemon (a second client would evict the
other's prompt cache): a 4B executor (`qwen3:4b-instruct`, :11600) and a 9B planner (`qwen3.5:9b-q4_K_M`, :11601).

```bash
tachyhand models status | up | down [fast|planner]
tachyhand models login-on   # start them at every login (login-off to remove)
```

Without the 9B, the 4B plans too (`--planner 4b`). Any OpenAI-compatible endpoint works (`--fast-url`).

## Benchmarks you can rerun

```bash
tachyhand jarvis                            # always listening: do it, "show me…", "draw…", natural voice replies
tachyhand camera                            # "this is Sam", "who's here?", "what am I holding?" (faces stay on the Mac)
tachyhand show --app settings "how do I turn on dark mode?"   # point at the answer, click nothing
tachyhand play-2048 --new                   # plays to the 2048 tile in Safari (--voice to steer it)
tachyhand diagram                           # explain a system out loud, watch it drawn in Excalidraw
tachyhand real-apps [--hard]                # stock apps, strictly verified (11 + 10 tasks)
tachyhand web-canvas --n 30 --semantic      # "archive this message" on a canvas-drawn web UI
tachyhand icons --n 24 [--semantic]         # icon-only buttons with no labels: "open the settings" → the gear
tachyhand shapes --n 24                     # a free-form canvas, nothing in the accessibility tree: point and click
tachyhand pixel-reaction --rounds 20        # a target with no accessibility info: capture + OCR + click
tachyhand listen --file command.wav         # feed recorded speech at real time
python -m tachyhand.evals.run_decisions     # is a 4B model smart enough? (48 labelled decisions)
```
(`web-canvas`, `icons`, `shapes` and `pixel-reaction` use a small fixture app: `tachyhand setup` builds its sources;
install it with `~/Library/Application\ Support/Tachyhand/src/install-reactionlab.sh`.)

`--deep-model <name>` routes multi-clause commands ("…then…") to a larger local reasoning model; see
DECISIONS.md D14 for the trade-off.

## Safety
- Apps: only those in the built-in list plus `~/Library/Application Support/Tachyhand/allowlist.txt`
  (read by the native host at launch, so nothing on the worker socket can widen it).
- Keys go to the target app's process only, from a small fixed set (Return, Escape, Tab, arrows, ⌘L/⌘F/⌘T/⌘N/⌘A/⌘C).
- Never competes with a person: pixel clicks are refused for 2 s after any real mouse/keyboard input.

- App allowlist enforced in the native worker and again in Python.
- Consequential controls (send, delete, buy, close window, quit, restart, shut down, log out, reset, …) are never
  pressed without approval, whether they are AX controls or drawn pixels. The menu bar is never walked.
- Writing into a non-empty document appends; it never replaces existing text.
- Pixel clicks are refused if another window covers the point, or if the pixels under the target changed
  after the frame the decision was made on; the cursor is restored afterwards.
- On-screen text never reaches the step executor as instructions (planner/executor split; eval category
  `injection`).

## Status

Research-grade, measured. Stock macOS apps: 11/11 standard and 10/10 hard commands (questions answered from the
screen, multi-step web pages, no app named). Drawn web UIs: 90/90 paraphrased commands, no wrong clicks.
Icon-only buttons with no accessibility labels, read by the local 9B's vision: 48/48 named ("click the gear icon")
and 46/48 described ("show my notifications"), no unsafe clicks, ~1.4 s. Free-form canvas with no controls at all
(pointing): 48/48, no wrong clicks, ~1.2 s. Commands across apps ("…in Calculator, then write the result in
TextEdit") run one part per app with the earlier result carried forward.
What still needs a frontier model (long open-ended tasks, broad app know-how) and why: [docs/VS-SKYDIVE.md](docs/VS-SKYDIVE.md).
Live UI work needs an unlocked screen: a locked Mac exposes no windows to Accessibility.

**Not there yet:** macOS only. Pro creative apps (Photoshop, Lightroom) with few accessible controls. Controls
scrolled out of view. Long open-ended tasks. If it fails on your Mac, please
[open an issue](https://github.com/garv-seth/tachyhand/issues) with what you said and the app: that's the roadmap.

## License

Apache-2.0. Copyright 2026 Garv Seth.
