# Why Skydive could and Tachyhand couldn't (and what changed)

Skydive (OpenAI, 2026-12-14) runs one frontier vision model over a live video of the screen. It sees everything a
person sees, knows how most apps work, and turns a question into an answer as a matter of course. Tachyhand stands
in for that one model with small local models (a 4B executor, a 9B planner) and a lot of structure: the
accessibility tree, OCR of changed regions, rules, and deep links. That works where the structure is complete, and
every hole in the structure shows up as a failure that the big model would never have had.

We measured the holes with a hard tier of ten stock-app tasks (`tachyhand real-apps --hard`). v0.1 passed **1/10**.

| What failed | Example | Kind of gap | Fix (v0.2) |
|---|---|---|---|
| A shortcut answered half the command | "go to … and tell me the year he was born" opened the page and said "done" | ours | a deep link is step one when the command goes on; the rest is planned or read |
| No answering step | Weather/Settings questions ended with a field's text | ours (missing piece) | answer step: question-ranked screen text → 9B, told the text is untrusted and to say when the answer isn't shown |
| Web pages flood the chooser | Wikipedia: 300+ links; the one-token chooser overflowed | design | shortlist by similarity to the step; planner sees every field plus the closest controls |
| Text set via accessibility ignored by web pages | Wikipedia searched for nothing | perception/actuation | read the field back; if it didn't stick, focus and type real keystrokes (`type_text`) |
| No app named → last app | "What does laconic mean?" went to Safari | ours | intent routing (meaning → Dictionary, temperature → Weather, …) |
| App know-how | √ needs the Scientific keypad (⌘2); macOS version lives in General › About | knowledge | per-app notes, a unary-function rule, About deep link |
| Sidebar rows aren't buttons | Finder "open Downloads" | perception | folder deep links |
| Counting | "how many words" | reasoning | computed from the document, not estimated |
| Planner judged a page done before it loaded | "open the English version" | timing + judgment | wait for a real page title; planner rule: an asked-for control that is listed gets pressed |

v0.2 passes **10/10** on that tier and **11/11** on the standard tier, with drawn-UI accuracy unchanged (90/90
paraphrased, 0 wrong clicks).

Two safety findings came out of the same work:
- Under a stale window stack, a whole-sentence guess by the 4B clicked **Forward** for "throw this in the trash".
  Now that last-resort path needs two models to agree, unless the pick is a consequential control (which is held
  for the user anyway); other model choices need ≥50% confidence.
- Notification Center keeps a display-sized overlay window; the occlusion guard now treats it as covering only
  the top-right banner area.

## What still separates them

- **General vision (narrowed in v0.3).** The 9B planner now runs with its vision projector. When labels run out,
  Tachyhand draws numbered boxes over the window's controls and the 9B picks one by what it depicts; the press still
  goes through AX and the validator (a nameless trash icon is held for approval). Questions whose answer is only in
  a picture fall back to the screenshot. Measured on unlabeled icon buttons: 48/48 named, 46/48 described (two seeds), 0 unsafe
  clicks. Free-form canvases with no controls at all are handled by pointing (48/48 on the shapes fixture).
  Still open: dense charts and fine-grained drags (drawing, sliders on canvases).
- **Open-ended, long tasks (narrowed in v0.4).** Commands spanning apps run as chains with the result carried
  forward; truly open-ended work ("file last month's receipts") still wants a frontier planner.
- **Live, continuous tasks (narrowed in v0.5).** Skydive's own launch demos now run here: 2048 played by voice and
  on its own to the 2048 tile (894 moves, 159 s, board read from the accessibility tree, no screenshots), and an
  Excalidraw diagram drawn while someone explains a system (each sentence on the canvas ~1 s after it's heard). The
  pattern: a perception adapter per app (tiles, canvas), a brain that fits the job (a search for 2048, the 9B for
  language → graph), and the app's own interchange (arrow keys, Excalidraw's clipboard format). What still needs a
  frontier model: apps we haven't written an adapter for and don't expose structure (pro creative tools).
- **Coverage.** Every app quirk we fixed is one a frontier model already knew. The structure has to grow app by app.

Where Tachyhand is ahead: everything runs on the Mac (no screen, audio or transcript leaves it), no hourly caps,
and on structured UIs it acts in tens to hundreds of milliseconds, with every action validated and verified.
