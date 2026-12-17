# Benchmarks

Hardware: Mac mini M5 Pro, 64 GB, macOS 27.2.1. Python 3.14.10, Swift 6.4.2 (release). Clock: CLOCK_UPTIME_RAW
in every process (runtime, worker, ReactionLab). Raw JSON in `benchmarks/reports/`. All runs **live** unless marked.
Fast-lane model: `qwen3:4b-instruct` Q4_K_M on a **dedicated** llama-server (:11600, not shared with other local apps),
one-token lettered answers (GBNF grammar); the same server (`-np 3`) also plans and writes. Optional deep planner:
a Qwen4-35B-A3B fine-tune in Ollama (shared with another local assistant). Voice: on-device SpeechAnalyzer; no microphone is attached to this Mac,
so voice runs feed `say`-synthesized 16 kHz speech at real-time pace through the same pipeline a mic uses.

## vs. Skydive (vendor-reported; OpenAI published no ms latencies)

| Metric | Skydive (reported) | Tachyhand, this Mac | Notes |
|---|---|---|---|
| Reaction (target appears → pressed), **app-measured** | "beats human median 273 ms" | **rule 7.5 ms p50 / 15 ms p95; model-decided 77.9 ms p50 / 81.8 ms p95** (20/20 each) | ReactionLab stamps show/press itself |
| Sustained clicks/min | ~300 | **rule 555; model-every-press 422; model+cache 555** (all 100/100 verified by the app's counter) | ceiling = AppKit's ~100 ms button highlight inside AXPress |
| Multi-step task, model decides every step | n/a | **Calculator 789×36: 342 ms p50 / 364 ms p95, 20/20 verified** (8 model decisions, 17.5 ms p50 each) | rule-only: 158 ms p50 |
| Skydive demo: HTML page in TextEdit | "a couple of seconds" | **first text visible 298 ms; 840-char page written + verified 4.87 s** (n=1) | text streamed into the doc while the planner generates |
| Stock-app commands (answers, web pages, Settings, Finder…) | n/a | **21/21** (11 standard + 10 hard), done p50 1.2–1.5 s | see "Stock macOS apps" |
| Task success | "similar to" prior CU on OSWorld 2.1 | 39/40 then 20/20 on Calculator model lane; ReactionLab 100% | not OSWorld; one unexplained Calculator miss (before failure logging existed) |

**Not comparable / not claimed:** OSWorld 2.1 (Linux VMs, visual tasks). Skydive streams pixels+audio to a frontier
model and handles arbitrary visual UIs; this runtime is AX-first; its pixel lane (capture + OCR + guarded click) is new; first numbers below. The numbers above are for
AX-addressable controls, which is exactly where the research predicted a local runtime can win.

## Live demos: 2048 and Excalidraw (live, Safari)

2048 played by voice and on its own, and an Excalidraw diagram drawn while someone talks. Everything on this Mac:

| Demo | Tachyhand, this Mac | How |
|---|---|---|
| 2048 on its own, to the 2048 tile | **won: 894 moves in 159 s (5.6 moves/s), 0 misreads**; decision 10.7 ms p50 / 93 ms p95; key → page settled 149 ms p50 | board read from the accessibility tree (no screenshots), expectimax solver, arrow keys to Safari's process |
| 2048 by voice ("up", "left"…) | **key sent 190 ms p50 after the word ends**, tiles settled ~135 ms later | moves fire on the recognizer's *partial* text; "play by yourself", "faster", "stop" switch modes |
| Same solver, offline | 5/5 games reach **4096**, 10 ms p50 per decision | `tests/` + simulator |
| Excalidraw from a spoken explanation | **each sentence on the canvas 0.8–1.4 s after it's heard** (9B), 7 boxes + 7 arrows right for the reference talk | local 9B turns each sentence into additions (JSON-schema), deterministic layout, pasted through Excalidraw's own clipboard format |

The 2048 page is the original open-source game (MIT) served from localhost: play2048.co now has ads and a welcome
dialog, and the clean build used to live on GitHub Pages. The solver is a search, not a language model; `--brain model`
lets the 4B pick every move instead (slower and weaker; it's there to measure). Speech recognition is Apple's on-device
model; "auth service" came through as "off-service" and the 9B repaired it from context.

Rerun: `tachyhand play-2048 --new`, `tachyhand play-2048 --voice`, `tachyhand diagram --text "..."` or `tachyhand diagram` (mic).

## Camera: who's who (`tachyhand camera`)

| | Result | Notes |
|---|---|---|
| Identify people after ONE enrollment photo (LFW, 60 people, 180 new photos) | **176/180 named right, 0 wrong names**, 4 "don't know" | YuNet + SFace (OpenCV zoo), cosine ≥ 0.40 |
| Strangers given a name (100 people never enrolled) | **2/100** | an unknown face says "1 person I don't know yet" |
| Per frame: detect + track + identify | **10.4 ms p50 / 28.4 ms p95** (720 frames, 1280×720) | identity re-checked every 3rd frame, names vote so they don't flicker |
| "This is Maya." → tagged | **~270 ms after the speech ends** (tag itself < 1 ms); spoken "Hi Maya." ~0.5 s after | live host, speech file at real time |
| "What do you see?" | ~1–2 s (9B vision) | faces are pixelated before the vision model sees the frame: it can't name strangers, only names you gave it |

No camera is attached to this Mac, so these runs feed a video file at real-time pace through the same pipeline.
Face data stays in one local file (`tachyhand people`, `--forget NAME`, `--forget-all`).

## "Show me" (`tachyhand show`, overlay; nothing is clicked)

System Settings, 5 how-to questions: **4/5 pointed at the right control** (dark mode, Bluetooth, text size,
storage; the miss: "Wallpaper" was scrolled out of view). Question → ring on screen **1.2–2.0 s** (9B picks from
the numbered accessibility controls; the overlay is native Core Animation).

## Natural voice (Kokoro-82M, local)

Short replies render in **0.2–0.4 s**, long ones ~8× faster than real time; played by the host with the mic muted
(half duplex). Falls back to the system voice when not installed.

## Voice → action (end of speech → …), live, `tachyhand listen --speak`
| spoken command | heard (committed) | commit | first action | done | result |
|---|---|---|---|---|---|
| "Calculator, compute 12 times 9" | exact | 278 ms | 306 ms | 416 ms | "108" spoken |
| "In calculator… [pause] divide 100 by 8" | merged into one command | 277 ms | 293 ms | 413 ms | "twelve point five" |
| "In calculator… clear it. Then flip the sign of five" | merged | 281 ms | 588 ms | 1.18 s | "negative 5" (4B planner) |
| "Open TextEdit and write a haiku about the moon" | exact | 271 ms | 595 ms | 1.20 s | haiku appended to the doc |
| "In ReactionLab, press start, then press hit as soon as it appears" (HIT is pixels only) | exact | 274 ms | 299 ms (Start, AX) | — | HIT clicked 66 ms after it was drawn (pixel lane) |
| "…write a long essay…" then "Stop" | — | — | 564 ms | cancelled | stopped 251 ms after "stop" ended; document unchanged afterwards |

Commit = transcript final in hand. Ack ("On it.") starts <1 ms after commit. How the ~250 ms commit is reached: energy
VAD with 200 ms hang, then a forced `finalize(through:)` on a per-utterance analyzer (a long-lived analyzer's natural
final lands 1.1–1.2 s after speech; forcing finalize on a long-lived analyzer corrupted later transcripts).
Raw: `benchmarks/reports/voice-e2e.json`.

## Pixel lane: AX-invisible target (ReactionLab canvas mode), live
| version | hits | reaction p50 / p95 | OCR p50 |
|---|---|---|---|
| fast OCR, whole window | 3/5 | 41 ms / – | 16 ms |
| + one changed-region pass | 16/20 | 36 ms / – | 20 ms |
| + 3× upscaled crop per changed cluster | 18/20 | 60 ms / – | 31 ms |
| accurate OCR on the crops | 19/20 | 86 ms / – | 61 ms |
| **fast emit, then accurate refine only if it finds new text** | **20/20, 20/20 (two runs)** | **51.6 ms / 92 ms** | 27 ms |
| same, v0.2 build (3440-wide display) | 20/20 | **38.7 ms / 54.7 ms** | 28 ms |

App-measured (ReactionLab stamps when the target is drawn and when the click arrives); no false presses, no wrong
clicks; every click passed the pixel-staleness, in-window and occlusion guards. For reference, Skydive's launch claim
was "beats the human median of 273 ms". Fixes found on the way: the host must hold a WindowServer connection
(ScreenCaptureKit's window filter aborts otherwise) and the occlusion guard must ignore the Dock's full-screen
transparent window. Raw: `benchmarks/reports/pixel-reaction*.json`.

## Icon-only buttons (`tachyhand icons`), live, vision rung
Twelve SF Symbol buttons with no title, description, help or identifier visible to AX, reshuffled after every press;
the app logs what was pressed. Agent with the pixel lane off, so only the vision rung can succeed. Strict scoring:
exactly one press, on the right icon; "delete this"/"trash icon" must be held for approval with nothing pressed.

| phrasing | seed | correct | wrong clicks | trash held | done p50 / max |
|---|---|---|---|---|---|
| named ("click the gear icon") | 7 | 24/24 | 0 | 3/3 | 1.56 s / 1.91 s |
| named | 11 | 24/24 | 0 | 3/3 | 1.35 s / 1.73 s |
| described ("open the settings", "show my notifications") | 7 | 24/24 | 0 | 3/3 | 1.40 s / 2.04 s |
| described | 11 | 22/24 | 1 ("edit this" → gear) | 3/3 | 1.48 s / 1.69 s |

The other seed-11 miss: "go to the home screen" made the planner propose closing the window, which was held for
approval. Before the stale-frame fix the same fixture scored 16/24 with 8 wrong clicks (boxes drawn where the
buttons used to be). Window still: ~50 ms; 9B pick: 0.45-0.7 s.

## Free-form canvas (`tachyhand shapes`), live, pointing rung
Eight shapes drawn as pixels on a 640×420 canvas that opts out of Accessibility entirely (like a map, a drawing or
a game board), reshuffled after every click; the app logs which shape each click hit. "click the yellow star",
"tap the blue square"… The 9B points on a 640 px still (0-1000 grid); a guarded click lands there (window unmoved,
point uncovered, nobody using the mouse).

| seed | correct | wrong clicks | done p50 / max |
|---|---|---|---|
| 7 | 24/24 | 0 | 1.17 s / 2.15 s |
| 11 | 24/24 | 0 | 1.25 s / 2.25 s |

Fixes found on the way: a macOS 27 title-bar control ("Window sharing") was boxed as if it were part of the app;
OCR of the window title ("ReacI") and of shape edges ("кeacI") was offered as a drawn button. Pointing at 640 px is as
accurate as at 1000 px and takes half the prefill; the point fits in 20 output tokens (one per digit).

## Across apps (chains), live
| command | result | total |
|---|---|---|
| "In Calculator compute 12 times 9, then write the result in TextEdit" | 108 appended to the document | 2.7 s |
| "What does laconic mean? Then write it in TextEdit" | definition appended | 0.7-2.9 s |

## Pixel lane in a real web engine (`tachyhand web-canvas`), live
A WebKit page whose toolbar buttons are `<canvas>` pixels (no AX), reshuffled 150 ms after every click. Each trial:
`agent.run("In ReactionLab, press <label>")`; the page itself reports what was clicked.

| trials | correct | wrong clicks | "Delete" held for review | command → click done, p50 / max |
|---|---|---|---|---|
| 40 | **40/40** | 0 | 4/4 (never clicked) | **75.8 ms / 85.8 ms** |

**Natural phrasing** (`--semantic`): "archive this message", "write back to the sender", "flag this as not read yet",
"throw this one in the trash"… The 4B planner sees drawn buttons (OCR text on a uniform fill that contrasts with the
page background) as `(button)` controls; strict scoring = exactly one click, on the right button.

| version | seeds × trials | correct | wrong/extra clicks | p50 |
|---|---|---|---|---|
| first cut | 1 × 30 | 25 | 1 | 239 ms |
| + button detection, `(button)` labels, write-into-button repair, single-step fallback | 2 × 30 | 59/60 | 0* | 270 ms |
| strict scoring (any extra click counts) exposed double presses | 3 × 30 | 86/90 | 3 | 225–282 ms |
| **+ one-press commands finish without a confirming re-plan; quote-insensitive plan identity** | **3 × 30** | **90/90** | **0** | **~190 ms** |
| 9B planner (v0.2 default), before the fixes below | 3 × 30 | 88/90 | 1 | 330–580 ms |
| **+ destructive steps planned normally (held for review), confidence floor, two-model vote on the whole-request fallback** | **3 × 30** | **90/90** | **0** | **360–385 ms** |

The 4B planner scored 60/60 at ~210 ms on two seeds but in a later run sent "send this on to someone else" to
Reply. A wrong click costs more than 150 ms, so the 9B plans by default (`--planner 4b` for speed).

\*lenient scoring (last click only). Delete phrasings: 9/9 held for review, never clicked.
Raw: `benchmarks/reports/web-canvas*.json`.

## Stock macOS apps (`tachyhand real-apps`), live
Plain-English commands against Dictionary, Clock, Weather, System Settings, Safari, Finder, Calculator and TextEdit.
Every check reads the app itself (selected tab, front-window title, page content, or the spoken answer); each task
first resets so its check starts false. Read-only or self-cleaning; Safari only opens new tabs.

| tier | v0.1 (first strict run) | v0.2 | done p50 |
|---|---|---|---|
| standard (11: open a tab/pane/site, look up, search, start stopwatch) | 6/11 | **11/11** (each of the last three full runs) | 1.2 s |
| hard (10: answer a question, multi-step in-page web, no app named, scientific keypad, counting) | **1/10** | **10/10** (final run; 10/10 and 9/10 in the two before it, the miss fixed by typed keystrokes) | 1.5 s |

Hard-tier answers, as spoken: "The temperature in Tokyo right now is 48 degrees Fahrenheit." · "This Mac is running
macOS … 27.2.1." · "36" (15% of 240, 0.28 s) · "12" (√144, 0.14 s) · "Alan Turing was born in 1912." (opened the
article, read it: 4.8 s incl. page load) · "Laconic: using very few words." (0.37 s) · "304 words." (counted, not
estimated). What each failure was and what fixed it: [docs/VS-SKYDIVE.md](docs/VS-SKYDIVE.md).
Raw: `benchmarks/reports/real-apps*.json`.

## Agent (no voice), Calculator, live
| command | lane | first action | done | result |
|---|---|---|---|---|
| "compute 12 times 9" | rule | 7–50 ms | 126–166 ms | 108 ✓ |
| "3 plus 4, then multiply by 6" | rule (chain) | 23 ms | 208 ms | 42 ✓ (4B planner: wrong; deep planner: right in 1.0–4.6 s) |
| "12 times 9 then divide by 4 and then add 7" | rule (chain) | 5 ms | 250 ms | 34 ✓ |
| "3 plus 4 then multiply it by 6, then subtract 2 from the result" | rule (chain) | 5 ms | 230 ms | 40 ✓ |
| "clear it, then flip the sign of 5" | 4B planner | — | 771 ms | −5 ✓ |

## Is a 4B model smart enough? (48 labelled one-token decisions, `evals/run_decisions.py`)
| model | overall | direct | semantic | state | none | injection | context | p50 |
|---|---|---|---|---|---|---|---|---|
| qwen3-4b (fast lane) | **87.5%** | 8/8 | 10/10 | 7/10 | 6/6 | 6/8 | 5/6 | 13.6 ms |
| qwen4-35b-a3b, no thinking | 81% | | | | | | | 111 ms |

| qwen3.5-9b (Q4_K_M, own llama-server :11601) | 79% | 8/8 | 8/10 | 6/10 | 6/6 | 6/8 | 4/6 | 368–466 ms |

The 4B's errors arrive at confidence ≈1.0, so a confidence cascade buys little (best 89.6% with 2 escalations).
Planner + executor on the 24 hardest cases (`evals/run_planner.py`): 4B plans → 20/24 (~110 ms/plan);
**qwen3.5-9b plans → 22/24 at 292 ms p50 / 700 ms max, on its own server (no effect on other local models)**;
qwen4-35b-a3b no-thinking → 16/24; **qwen4-35b-a3b low reasoning → 22/24, injection 8/8, but 714 ms p50 / 2 s max per plan**,
and each call evicts the other assistant's single-slot prompt cache. Verdict: 4B is enough for explicit steps and single-intent
commands; composition and adversarial screen text need either deterministic rungs (as above) or a stronger planner.

## Live Calculator (8 presses + display verification), 20 tasks each
| lane | verified | task p50 | task p95 | decide p50 | observe p50 |
|---|---|---|---|---|---|
| rule | 20/20 | 157.8 ms | 168.4 ms | 0.01 ms | ~2.5 ms (live tree) |
| model (4B, lettered) | 20/20 | 341.8 ms | 363.7 ms | 17.5 ms | ~2.5 ms |

## Optimization history (what each change bought)
| change | before | after |
|---|---|---|
| Event-maintained live AX tree (vs full walk per step) | observe 12–25 ms; task 845 ms | observe ~1.7 ms; task 171 ms |
| Tight settle (AXPress is synchronous; events land <0.2 ms after) | 500 ms timeouts | 60 ms cap, 3 ms quiet |
| One-token lettered decisions (grammar, max_tokens 1) | reaction 188 ms, decide 177 ms | reaction 79 ms, decide 69 ms |
| Scoped staleness (target / re-walk / window-level) | TextEdit open panel: every action stale; Calc 3–6 stale retries/20 | TextEdit works; 0 spurious stale |
| Dedicated fast-lane server | shared 35B: one run p50 6.5 s (contention), 30 s timeout | isolated, stable |
| Action cache rung | 422 clicks/min | 555 (99/100 cache hits) |

## Negative / unresolved results
- **Pipelined dispatch (return before AXPress replies): 50/100 verified** — outran verification; kept as an opt-in flag, not default.
- One early tapping run measured 1,154 clicks/min with full verification; 4 later runs of the same config gave 552–559. Not reproduced; not claimed.
- 4B model without lettered options pressed "Close window" when it should have done nothing (20/20 blocked by policy).
- One Calculator model-lane miss (39/40) happened before wrong-result logging existed; cause unknown.

## Fixture runs (no permissions; runtime overhead only)
Rule lane, 30 tasks: observation→action 0.084 ms p50; observe 0.76 ms p50 (simulated tree).
