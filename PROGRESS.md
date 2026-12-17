# Progress

## Done (live on this Mac)
- Stable TCC host app (`~/Applications/Tachyhand.app`, Accessibility granted) + hot-swappable worker dylib
- Live AX tree, scoped native staleness, event-driven settle, separate verification, traces
- Model lanes: OpenAI-compatible adapter (JSON enum, or one-token lettered with grammar), action cache rung
- Dedicated fast-lane llama-server on :11600 (qwen3-4b) — started manually, NOT a LaunchAgent
- Tasks: Calculator (rule/model), ReactionLab reaction + tapping (app-measured), TextEdit HTML demo (planner streaming)
- Voice loop: mic/file → VAD → per-utterance SpeechAnalyzer → agent → spoken reply; fragment merge; spoken stop
- Agent: rule rungs (incl. chained arithmetic) → 4B planner → one-token executor → validator → act → re-plan confirms
- Pixel lane (ScreenCaptureKit + Vision OCR + guarded CGEvent click) and `pixel-reaction` benchmark (canvas target)
- Evals: 48 one-token decisions; planner/executor on the 24 hardest
- Tests: 36 Python + 6 Swift

## Real apps
- `tachyhand real-apps`: 11/11 standard, `--hard`: 10/10 (answers, multi-step web, no app named, Scientific keypad,
  counting). Gap analysis and fixes: docs/VS-SKYDIVE.md.
- Live UI needs an unlocked session (a locked Mac exposes no windows to AX).

## Released
- v0.6.0: `jarvis` (one voice for everything), `camera` (who's who, on-device face tags; vision never sees faces),
  `show` (native overlay points at the answer), natural local voice (Kokoro-82M), `setup --voice --camera`.
- v0.5.0: Skydive's launch demos locally: `play-2048` (voice + solver, won live in 894 moves / 159 s), `diagram`
  (speech → Excalidraw), MCP `diagram` tool, native `paste` (restores your clipboard) and ⇧digit view keys.
- v0.4.0: pointing on canvases, multi-app chains, MCP server, private screen recording, CI + PyPI workflows.
- v0.3.0: vision rung (set-of-marks on window stills, read by the 9B's own projector), vision answers, icons benchmark.
- v0.2.0: answer step, typed-keystroke fallback, two-model vote, intent routing, Finder/About links.
- v0.1.0 (GitHub release, private repo): wheel + sdist, `scripts/install.sh`, `tachyhand models up|down|status`.

## To finish by hand
- PyPI: a pending trusted publisher (project tachyhand, workflow release.yml, environment pypi) at
  pypi.org/manage/account/publishing; then every `v*` tag publishes.

## Next (highest value first)
1. Vision beyond the fixture: icon-only toolbars in third-party apps; free-form canvases (maps, drawing).
2. Mic input on real hardware (no microphone on this Mac mini today).
3. More deterministic rungs from planner failures; a dedicated mid-size planner if the owner approves the download.
4. Task suite mirroring Skydive demos (Calendar, Mail compose-without-send, Finder) with consequential-action review.
5. A signed .app / DMG for people who don't use the terminal; an on-screen HUD showing what it heard and did.

## Resume
```bash
native/macos/install-host.sh            # rebuild worker dylib (host grant survives)
pkill -f Tachyhand.app/Contents/MacOS/tachyhost   # host reloads the new dylib on next use
uv sync --python 3.14 && uv run pytest
uv run tachyhand reaction --rounds 20 --lane model --letters --model-url http://127.0.0.1:11600/v1 --model qwen3-4b
```
