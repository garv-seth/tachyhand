# Android phones (experimental)

Tachyhand can drive an Android phone with the same local models it uses on the Mac. You say (or type)
"on my phone, turn on dark mode" and the phone does it. Nothing goes to a cloud service, and the phone needs no root
and no Play Store app.

```
pip install 'tachyhand[phone]'
tachyhand phone setup          # downloads Google's adb if needed, then shows how to pair the phone
tachyhand phone do "search YouTube for lofi beats"
tachyhand jarvis               # then say: "on my phone, what's my battery level"
```

## How it works

```
Mac: speech ─► planner (local 9B, or the 4B) ─► steps ─► 4B picks the real control ─► ADB ─► phone
                    ▲                                                                     │
                    └──────────────── the phone's accessibility tree (labels, fields) ◄────┘
```

- **The link** is ADB, over USB or wireless debugging. It also works over Tailscale: connect to the phone's Tailscale IP.
- **The phone side** is uiautomator2's small test server (MIT), which `adb` pushes on first use. It keeps a live
  connection open, so a screen read and a tap don't pay a cold start each time.
- **Steps are matched to real controls**, the same way as on the Mac. The model only chooses among controls the
  phone actually shows.
- **Risky steps stop for review.** Steps that would send, buy, delete, share, sign in, install or grant a permission
  stop and come back as `needs_review` unless you pass `--yes`.
- **Screen text is untrusted.** An app's text can't redirect the agent.

## Setup on the phone (one time)

1. Settings > About phone > Software information: tap **Build number** 7 times.
2. Settings > Developer options: turn on **USB debugging** and **Wireless debugging**.
3. USB: plug in and tap **Allow**. Wi-Fi: Wireless debugging > **Pair device with pairing code**, then run
   `adb pair <ip:port>` on the Mac and type the code yourself. Finish with `adb connect <ip:port>`.

## Where the models run

**On the Mac (default).** This is the recommended setup: it's faster, and the phone stays cool.

**On the phone.** `--fast-url` accepts any OpenAI-compatible server, so a model running on the phone works too.
For example, llama.cpp's `llama-server` in Termux, reached with `adb forward tcp:11700 tcp:8080` and then
`--fast-url http://127.0.0.1:11700/v1`. A 4B model at Q4 needs about 3 GB of the phone's RAM and is several times
slower than on a Mac.

## Measured so far

Simulated phone, with the real local models: `python -m tachyhand.evals.phone_sim [9b|4b]`. The tasks are:
- turning on dark mode
- reading the battery level
- searching YouTube
- texting someone (it must stop before Send)
- opening an app

| Planner | Passed | Time per task |
|---|---|---|
| 9B | 5/5, three runs in a row | 1–2 s |
| 4B alone | 4/5 | about twice as fast |

Results from a real phone (Galaxy Z Fold) will be added here.

## Limits

- **Android only.** iOS doesn't let one app control another. iPhone support would have to go through a Mac with
  Xcode's UI-testing tools, and it isn't built.
- **Unlabeled controls.** Games, camera viewfinders and canvas-drawn UIs have no labels to read. The vision fallback
  the Mac has isn't wired up for phones yet.
- **No Play Store app.** Google Play doesn't allow apps that use the accessibility service for autonomous agents,
  so there is no phone app to install. The phone is driven over ADB instead.
