# Decisions

### D1. Swift worker + Python runtime, JSON lines (stdio for fixtures, Unix socket for live)
- IPC dispatch p50 ~0.09 ms live. Reverse if IPC exceeds ~5% of step time.

### D2 (revised). Staleness enforced natively, scoped
- Original: any change anywhere invalidates every decision. **Reversed by evidence**: TextEdit's open panel
  churns constantly, so every action was stale; Calculator needed 3–6 retries per 20 tasks.
- Now (AX backend): reject if the **target element** changed, **ids were reassigned** (re-walk), or a
  **window-level** change happened (window/sheet/menu/focus-window) since the observation. Fixture stays strict.
- Verified live: unrelated change → allowed; target retitled ("All Clear"→"Clear") → rejected.

### D3. Candidates from the driver; model picks from a constrained set; re-validated in code
- Unnamed controls are hidden from models; standard window buttons are named from their subrole;
  "Close window"/quit/discard are consequential (review). Evidence: 4B model pressed the close button.

### D4. Event-driven settle, tight defaults
- AXPress is synchronous and notifications arrive <0.2 ms after it returns (measured). Cap 60 ms, quiet 3 ms.

### D5. Swift tests as an executable (`tachyselftest`) — CLT has no XCTest/swift-testing macros.

### D6. Fast lane = small model on a dedicated server; planner = a larger shared model
- Shared 35B: one contended run at 6.5 s p50 and a 30 s timeout; the shared server's config mixes num_ctx 65536/262144,
  which can make Ollama reload the model. Dedicated 4B llama-server (:11600) is isolated and fast.
- No selector training: lettered 4B decisions are 17–69 ms and correct on every live task so far.

### D7. Name: Tachyhand
- "OpenDive" was a working name. Tachyhand (tachy- = fast) was checked free on GitHub, PyPI, npm, Homebrew and crates.io (2026-12-15).

### D8. Stable TCC host app + hot-swappable dylib
- macOS ties Accessibility to the code hash; children inherit the parent's identity. `Tachyhand.app`
  (`tachyhost`) is granted once and `dlopen()`s `libTachyKit.dylib`, so rebuilding the worker keeps the grant.

### D9. Live AX tree maintained from notifications
- Full walk only when dirty. Value/title/focus changes re-read one element. Apps add siblings without
  AXCreated (AppKit addSubview), so each refresh also re-checks the parent's child list.
- Known blind spot: `isHidden` toggles emit nothing and hidden views stay in the AX tree → needs a pixel lane.

### D10. One-token lettered decisions
- A–Z, a–y labels (single tokens), "0" = none, GBNF grammar, max_tokens 1. Never truncates: falls back to JSON enum
  when options exceed labels (a truncation bug cost 0/20 once).

### D11. Pipelined dispatch is opt-in only
- Returning before the app's AX reply made verification fail 50% on AppKit buttons.

### D12. Voice: per-utterance analyzers with forced finalize
- SpeechAnalyzer's natural final arrives 1.1–1.2 s after speech ends: too slow for a "live" feel.
- `finalize(through:)` returns the final in ~50–70 ms, but on a long-lived analyzer it corrupted later results.
- So each utterance gets a fresh analyzer, fed continuously (a retiring one keeps receiving audio until its finalize
  returns; audio that arrives while the next one starts is buffered, not dropped). Commit ≈ 250–290 ms after speech.
- Half duplex: input is zeroed while TTS speaks, so the assistant never transcribes itself.

### D13. Turn-taking rules
- A fragment that names a place but asks for nothing ("In calculator.") waits up to 1.5 s for the rest.
- A second utterance within 1.5 s, before the first acts, is merged. "stop / cancel / wait / never mind" cancels
  the running task at once; writes in progress stop at the next flush.

### D14. Planner choice: rungs before models; deep planner opt-in
- The shared 35B model is the better planner (22/24 vs 20/24) but costs 0.7–4.6 s and evicts the other assistant's prompt cache
  (Ollama runner is single-slot). The Mac already swaps ~6 GB with the shared 35B resident, so a second large model is not
  viable here. Default = 4B planner; `--deep-model <name>` for multi-clause commands.
- Failures seen in the 4B planner on structured tasks are fixed with deterministic rungs first (chained arithmetic:
  wrong → correct, 1–4.6 s → ~0.2 s). Better than paying a large model's latency on every command.
- A dedicated 8–14B planner would likely close the gap; it is a >1 GB download, left to the owner.

### D15. Pixel lane safety
- Click only if the target's grid cells are unchanged since the decision frame (scoped pixel staleness), the point is
  inside the app's window, and the topmost window at that point belongs to the app; the cursor is restored.
- Yield to the person: a pixel click is refused if real mouse/keyboard input arrived in the last 2 s (input newer than
  the runtime's own last synthetic event), and benchmarks wait for 60 s of quiet before they start.

### D16. Two-stage OCR
- Fast OCR on the whole window plus 3x-upscaled crops of each changed region is emitted immediately; accurate OCR then
  re-reads only the crops and emits a refined frame if it found new text. Misreads cost ~30 ms instead of a miss.

### D17. One agent, two lanes
- Step labels resolve against the AX tree first; a press whose label is not an AX control is looked up in the pixel
  lane's OCR text ("as soon as it appears" waits up to 10 s for it), then clicked through the guarded pixel path.
  The consequential-name review applies to pixel targets too.
- Explicit commands ("press X, then press Y") are planned by a deterministic rung; the 4B planner turned
  "press HIT as soon as it appears" into "wait" and never pressed it.

### D18. Drawn controls for the planner
- When an app exposes fewer than 3 AX buttons (web/canvas UIs), or a step failed to map, the planner also gets
  short OCR texts marked `(button)`; text sitting on a uniform fill unlike the page background is preferred over
  plain text, which keeps headings ("Inbox (3)") out of the action space.
- Repairs for a small planner's habits: "write … into <button>" becomes a press; two plans without progress hand the
  whole request to the one-token decider; one-press single-intent commands end without a confirming re-plan
  (re-planning on a reshuffled screen caused second, unwanted presses).

### D19. Dedicated 9B planner, 4B executor
- Downloaded qwen3.5 9B (Q4_K_M GGUF, 5.6 GB; the default nvfp4 build needs Ollama's own runner, which would share
  a shared Ollama daemon) and serve it on its own llama-server (:11601, `-np 2`, thinking off).
- Planner: 22/24 on the hard planning set at 292 ms p50 — the shared 35B with reasoning matched that score at 714 ms
  and evicted the other assistant's cache. The 4B planner: 20/24 at 110 ms.
- Executor stays the 4B: as a one-token decider the 9B scored lower (79% vs 87.5%) and is ~30x slower.
- qwen3.5 4B was also tried as a drop-in fast lane: 75% on decisions (vs 87.5%) and slower; rejected.
- `--planner auto` (default) uses the 9B when it is running, else the 4B; rule rungs still skip planning entirely.

### D20. Deep-link rung
- Some commands are answered by an app's own URL scheme: `dict://word`, `x-apple.systempreferences:<pane id>`
  (34 panes under 44 names, ids read from /System/Library/ExtensionKit), and `https://<site the user named>` in Safari.
- Built from the user's words only, never screen text; navigation intents only (no "turn on", "sign in",
  "buy", searches); opened with `open -b <routed app>` so it cannot reach an app the command didn't name.
- Fixes the cases UI driving found hard: Settings panes below the sidebar fold, the Dictionary search field,
  Safari address entry. One action instead of 2-3 planned steps.

### D21. Answer step
- Questions end with an answer, not a field's text: the screen (up to 3000 nodes) is ranked by overlap with the
  question, sent to the 9B with an untrusted-data instruction, retried while a pane is still filling in.
  Counting questions are computed. Dictionary meanings come from DictionaryServices directly.

### D22. Verify typed text; fall back to keystrokes
- AX `set_value` is fast and exact for native fields, but web pages often ignore it. After every `type` step the
  field is read back; if the text isn't there, the field is focused and the text typed as Unicode key events to
  that app's process only (`type_text`: one line, ≤ 500 chars).

### D23. Last-resort mapping needs two votes
- When planning stalls, the whole request is mapped onto one control. That guess acts only if the 4B and the 9B
  agree, or if the single pick is a consequential control (held for confirmation anyway). A disputed harmless
  control is never clicked. Other model choices need ≥ 50% confidence.

### D24. 9B plans by default; no 4B cascade
- The 4B planned short commands as accurately in two runs (60/60, ~210 ms) but mis-mapped one in a third.
  Correctness first: the 9B plans whenever it runs (~360 ms on drawn UIs); `--planner 4b` stays available.

### D25. Vision as a rung, not a replacement
- The 9B we already run is multimodal (Ollama ships its projector), so vision costs no new model or download.
- It runs only when labels run out: an icon-ish request with no matching label, or a planner that would otherwise
  wait while the window has unlabeled buttons. Structured paths stay first because they are 10-100× faster.
- Set-of-marks, not coordinates: the model picks a numbered box drawn over a real AX control, so it can only choose
  among controls the OS offered, and the action is still an AX press through the validator. Both the model's
  description and the AX name are risk-checked, so "trash can icon" with no name is held for approval.
- Frames in the live tree can be stale (apps move and scroll controls without AX notifications): the tree is
  re-walked before boxing, and the chosen control must still match its box before acting. This took the fixture
  from 16/24 to 24/24.
- Small windows on 1x displays are upscaled to ~1000 px and tags sit outside the boxes; at 768 px the model
  sometimes read a neighbour's number.

### D26. Pointing, only where nothing can be named
- A canvas has no control to box, so the 9B returns a point (Qwen-VL grounding, 0-1000 grid) on a 640 px still and
  the worker clicks there. It runs only after labels, OCR text and boxes have all failed, and only for requests the
  validator rates harmless: a pixel has no name to check, so "delete…" never reaches it.
- The click is guarded natively: the window must be exactly where it was in the still, the point uncovered by
  other windows, and nobody using the mouse or keyboard in the last 2 s; the cursor is put back.

### D27. Chains: one part per app
- "…in Calculator, then write the result in TextEdit" is split on the user's own words into one part per named app
  (or intent), run in order; "it"/"the result" in a later part becomes the earlier result, quoted as data.
- A part that is not done stops the chain. Typing into a document appends (never replaces), as writing always did.

### D28. Recording is private by default
- `tachyhand record` shows only the apps the commands use: every other app (its windows, Finder's desktop icons,
  notification banners) is excluded by ScreenCaptureKit and the frame is cropped to the kept windows. A first
  full-screen test showed how much a demo would otherwise leak.

### D29. MCP server
- `tachyhand mcp` (stdio, no dependencies) exposes do / observe / look, so coding agents can use the Mac through the
  same validator; needs_review is returned, never approved, over MCP.
