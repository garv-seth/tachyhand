# Architecture

Tachyhand is two processes and some model servers:

```
tachyhand (Python CLI / agent)  ──unix socket, JSON lines──►  Tachyhand.app (Swift host)
        │                                                          dlopens libTachyKit.dylib
        └── HTTP (OpenAI-compatible) ──► llama-server :11600 (fast 4B)  :11601 (planner 9B)
```

## Why a host app

macOS privacy grants (Accessibility, Screen Recording, Microphone, Speech) belong to a signed bundle.
`Tachyhand.app` is a tiny, stable bundle (`dev.tachyhand.host`) that loads the worker library at launch.
Rebuilding the library does not change the bundle's identity, so grants survive development. The host
also creates an `NSApplication` (accessory policy): ScreenCaptureKit needs a WindowServer connection.
The app allowlist is passed to the host on its command line (`--allow`), so nothing sent over the socket
can widen it.

## Native worker (`native/macos/Sources`)

| File | Role |
|---|---|
| `TachyCore/Dispatcher.swift` | request routing, generations, scoped stale-action rejection |
| `TachyKit/AXBackend.swift` | live AX tree: one walk, then incremental updates from AX notifications; menu bar never walked |
| `TachyKit/Pixel.swift` | ScreenCaptureKit window stream → 48×32 grid diff → Vision OCR (fast, then accurate on changed regions) → guarded click |
| `TachyKit/Snapshot.swift` | one ScreenCaptureKit window still, upscaled to ~1000 px if small, numbered boxes drawn on it (vision rung) |
| `TachyKit/Record.swift` | screen recording to .mov; keeps only chosen apps and crops to their windows |
| `TachyKit/Keys.swift` | per-process keystrokes from a fixed safe set; `type_text` (one line of real key events, for web fields that ignore AX values) |
| `TachyKit/Voice.swift` | VAD + SpeechAnalyzer, a fresh analyzer per utterance with forced finalize; TTS |
| `TachyKit/Runner.swift` | socket server and extension commands |
| `tachyselftest` | native tests against fixture windows |
| `reactionlab` | benchmark fixtures: AX buttons, canvas-drawn targets, a canvas-drawn web toolbar |

Guards on every synthetic click: target inside the window, window not occluded at that point, pixels not
stale for that region, and no real mouse/keyboard input in the last 2 s (our own events excluded).

## Agent (`src/tachyhand`)

A command climbs a ladder and stops at the first rung that can answer it:

0. **Routing** — the named app, else intent ("what does X mean" → Dictionary, "temperature" → Weather).
1. **Explicit steps** — "press HIT as soon as it appears" → executed literally.
1b. **Deep links** (`policy/deeplinks.py`) — `dict://`, Settings pane URLs, Finder folders, sites the user named;
   built from the user's words only. When the command goes on ("… and tell me …"), the link is just step one.
2. **Arithmetic** — spoken chains ("12 times 7 plus 3"), x% of y, √/x²/x³/n! (Scientific keypad) → key presses, no model.
3. **Planner** (`agent.py`, 9B or 4B) — one call returns short steps: `press X`, `type "…" into F`,
   `write … into F`, `key cmd+t`, `wait`, `done: …`.
4. **Executor** — per step: exact AX label → exact drawn text (pixel lane, can wait for it to appear) →
   one-token 4B choice over the controls actually on screen (`models/decide.py`, grammar-constrained).
4b. **Vision** (`vision.py`) — when no label fits and the window has unlabeled controls: re-walk the tree, box
   every pressable control on a window still, the 9B replies `N: what it is`; the control must still be in that box
   before it is pressed through AX. Window chrome is left out unless the request is about the window.
4c. **Pointing** — no box fits (a canvas): the 9B points on a 640 px still; `point_click` checks the window
   hasn't moved, the point isn't covered and nobody is using the mouse, then clicks. Harmless requests only.
4d. **Chains** (`chain.py`) — a command naming several apps runs one part per app, carrying the earlier result.
5. **Validator** (`policy/validator.py`) — allowlisted app, offered control, and consequential actions
   (send, delete, buy, quit, restart, reset, …) held for the user.
6. **Act → settle → re-observe**; the planner sees the new screen and continues or finishes. Typed text is read
   back and retyped as keystrokes if it didn't stick.
7. **Answer** (`answer.py`) — for questions: question-ranked screen text → 9B ("say so if it isn't shown");
   counts are computed. When planning stalls, a whole-request guess needs two models to agree (D23).

Screen text, OCR, and web content are data. Every prompt labels them untrusted and tells the model never to follow
instructions in them; the injection cases in `evals/decisions.py` check this.

## Measuring

`BENCHMARKS.md` has every number and the command that produced it. Suites:
`benchmark`, `reaction`, `pixel-reaction`, `web-canvas`, `real-apps`, `listen --file`, and the model
evals in `evals/` (decision accuracy and confidence, planning).
