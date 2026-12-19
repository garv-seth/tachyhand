"""tachyhand CLI: doctor | observe | demo | stale-demo | benchmark"""
from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import platform
import sys
import time
import urllib.request
from pathlib import Path

from .bench import format_table, step_table, summarize
from .drivers.base import DriverError, StaleAction
from .drivers.worker import WorkerDriver, worker_path
from .models.openai_compatible import OpenAICompatible
from .policy.validator import Policy
from .runtime.session import Session
from .tasks.calculator import model_lane, rule_lane, run_calculator

CALC = "com.apple.calculator"


def _model(args) -> OpenAICompatible | None:
    if not getattr(args, "model_url", None):
        return None
    extra = json.loads(args.model_extra) if args.model_extra else None
    return OpenAICompatible(base_url=args.model_url, model=args.model, extra=extra,
                            letters=getattr(args, "letters", False))


async def cmd_doctor(args) -> int:
    print(f"python   {platform.python_version()}  macOS {platform.mac_ver()[0]}  {platform.machine()}")
    from .drivers.worker import KIT
    try:
        io = subprocess.run(["ioreg", "-n", "Root", "-d1"], capture_output=True, text=True, timeout=3).stdout
        if '"CGSSessionScreenIsLocked"=Yes' in io.replace(" ", ""):
            print("screen   LOCKED: macOS shows no app windows to Accessibility until you unlock")
    except Exception:
        pass
    app = Path.home() / "Applications/Tachyhand.app"
    print(f"host     {app} {'(installed)' if app.exists() else '(NOT INSTALLED: run  tachyhand setup)'}")
    print(f"kit      {KIT} {'(built)' if KIT.exists() else '(NOT BUILT: run  tachyhand setup)'}")
    if app.exists() and KIT.exists():
        try:
            async with WorkerDriver(backend="ax") as d:
                t0 = time.perf_counter()
                await d.ping()
                rtt = (time.perf_counter() - t0) * 1e3
                perms = await d.call("permissions_full")
            print(f"ipc      ping rtt {rtt:.3f} ms")
            for k, v in perms.items():
                if k == "microphone_devices":
                    print(f"mic      {', '.join(v) if v else 'no microphone connected (voice needs one)'}")
                    continue
                ok = v is True or v == "granted"
                print(f"perm     {k:<19}{'granted' if ok else 'NOT granted'}")
            if perms.get("accessibility") is not True or perms.get("screen_recording") is not True:
                print("         -> System Settings > Privacy & Security: enable Tachyhand under Accessibility and")
                print("            Screen & System Audio Recording.")
        except Exception as e:
            print(f"host     not responding ({e.__class__.__name__}: {e})")
    from .models import servers as sv
    for s in sv.SERVERS.values():
        print(f"model    {sv.status(s)}")
    for url in args.probe or []:
        try:
            with urllib.request.urlopen(url.rstrip("/") + "/models", timeout=3) as r:
                ids = [m["id"] for m in json.load(r).get("data", [])]
            print(f"model    {url}: {', '.join(i.split('/')[-1][:40] for i in ids)}")
        except Exception as e:
            print(f"model    {url}: unreachable ({e.__class__.__name__})")
    return 0


async def cmd_setup(args) -> int:
    from .setup_cmd import run
    if args.only_extras:
        from .setup_cmd import extras
        return extras(args.voice, args.camera)
    return run(yes=args.yes, with_models=not args.no_models, voice=args.voice, camera=args.camera)


async def cmd_models(args) -> int:
    from .models import servers as sv
    if args.action in ("login-on", "login-off"):
        import shutil, sys
        exe = shutil.which("tachyhand") or sys.argv[0]
        print(sv.install_login_item(str(Path(exe).resolve())) if args.action == "login-on" else sv.remove_login_item())
        return 0
    roles = [args.role] if args.role != "all" else list(sv.SERVERS)
    for r in roles:
        s = sv.SERVERS[r]
        print({"up": sv.up, "down": sv.down, "status": sv.status}[args.action](s))
    return 0


async def cmd_observe(args) -> int:
    async with WorkerDriver(backend=args.backend) as d:
        await d.launch(args.app)
        obs = await d.observe(args.app, max_nodes=args.max_nodes)
    print(f"generation {obs.generation}  pid {obs.pid}  nodes {len(obs.nodes)}  candidates {len(obs.candidates)}"
          f"{'  (truncated)' if obs.truncated else ''}")
    for c in obs.candidates[: args.limit]:
        print(f"  {c.id:<6}{c.op.value:<10}{c.role:<16}{c.name or ''}")
    return 0


def _session_kw(args) -> dict:
    kw = {}
    if getattr(args, "settle_ms", None) is not None: kw["settle_timeout_s"] = args.settle_ms / 1000
    if getattr(args, "quiet_ms", None) is not None: kw["settle_quiet_s"] = args.quiet_ms / 1000
    if getattr(args, "max_age_ms", None) is not None: kw["max_age_ms"] = args.max_age_ms
    return kw


async def _run_demo(backend: str, expr: str, lane: str, model, trace: Path | None, quiet=False, kw=None):
    async with WorkerDriver(backend=backend) as d:
        s = Session(driver=d, app=CALC, policy=Policy(), trace_path=trace, **(kw or {}))
        await s.open()
        timings: list[float] = []
        decide = model_lane(model, timings) if lane == "model" else rule_lane()
        res = await run_calculator(s, expr, decide)
        res.model_ms = timings
        if not quiet:
            for st in res.steps:
                t = st.trace
                print(f"  step {t.step:>2} key {t.info['instruction']:<3} -> {t.info.get('target', '-'):<5}"
                      f" obs {t.ms('observe_req', 'observe_ready') or 0:7.3f}  decide {t.ms('decide_begin', 'decide_ready') or 0:8.3f}"
                      f"  act {t.ms('dispatched', 'receipt') or 0:6.3f}  change {t.ms('dispatched', 'first_change') or float('nan'):7.3f} ms"
                      f"  {t.info.get('obs_source', '-'):4} settle={t.info.get('settle', '-')}{'  ERR ' + st.error if st.error else ''}")
        return res, s


async def cmd_demo(args) -> int:
    if args.backend == "ax" and args.app_confirm != "calculator":
        print("live mode drives the real Calculator app; pass --yes-calculator to confirm")
        return 2
    trace = Path(args.trace) if args.trace else None
    res, s = await _run_demo(args.backend, args.expr, args.lane, _model(args), trace, kw=_session_kw(args))
    v = res.verification
    total = (res.t_verified_ns - res.t_start_ns) / 1e6 if res.t_verified_ns else None
    first = (res.t_first_action_ns - res.t_start_ns) / 1e6 if res.t_first_action_ns else None
    print(f"verified: {'YES' if res.ok else 'NO'}  expected {v.expected if v else '?'}  observed {v.observed if v else '?'}"
          f"  command->first-action {first or float('nan'):.3f} ms  end-to-end {total or float('nan'):.3f} ms"
          f"  stale-rejections {s.stale_rejections}")
    return 0 if res.ok else 1


async def cmd_stale_demo(args) -> int:
    """Show native stale-action rejection: observe, an external change lands, act on the old generation."""
    async with WorkerDriver(backend="fixture") as d:
        await d.subscribe(CALC)
        obs = await d.observe(CALC)
        target = obs.candidates[0]
        await d.simulate_external_change()
        await d.wait_change(obs.generation, 1.0)
        try:
            await d.act(CALC, obs.generation, target.id, target.op)
            print("NOT rejected (bug)")
            return 1
        except StaleAction as e:
            print(f"rejected as expected -> {e}")
            return 0


async def cmd_benchmark(args) -> int:
    if args.backend == "ax" and args.app_confirm != "calculator":
        print("live mode drives the real Calculator app; pass --yes-calculator to confirm")
        return 2
    traces, totals, firsts, oks, model_ms, stale, errors = [], [], [], 0, [], 0, []
    model = _model(args)
    for i in range(args.reps):
        res, s = await _run_demo(args.backend, args.expr, args.lane, model, None, quiet=True, kw=_session_kw(args))
        traces += [st.trace for st in res.steps if st.ok]
        errors += [f"rep {i} step {st.trace.step}: {st.error}" for st in res.steps if st.error]
        if res.verification and not res.verification.ok:
            keys = " ".join(f"{st.trace.info.get('instruction')}->{st.trace.info.get('target')}" for st in res.steps)
            errors.append(f"rep {i} wrong result: observed {res.verification.observed!r} expected {res.verification.expected}; {keys}")
        oks += res.ok
        stale += s.stale_rejections
        model_ms += res.model_ms
        if res.t_verified_ns:
            totals.append((res.t_verified_ns - res.t_start_ns) / 1e6)
        if res.t_first_action_ns:
            firsts.append((res.t_first_action_ns - res.t_start_ns) / 1e6)
    report = {
        "backend": args.backend, "lane": args.lane, "model": model.model if model else None, "expr": args.expr,
        "reps": args.reps, "verified": oks, "stale_rejections": stale, "errors": errors,
        "task_end_to_end_ms": summarize(totals), "command_to_first_action_ms": summarize(firsts),
        "model_decision_ms": summarize(model_ms), "steps": step_table(traces),
    }
    print(f"{args.backend}/{args.lane}: {oks}/{args.reps} verified, {len(traces)} steps, stale rejections {stale}")
    for e in errors:
        print(f"  error: {e}")
    print(f"task end-to-end ms: {report['task_end_to_end_ms']}")
    print(f"command->first action ms: {report['command_to_first_action_ms']}")
    if model_ms:
        print(f"model decision ms: {report['model_decision_ms']}")
    print(format_table(report["steps"]))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(report, indent=2))
    return 0 if oks == args.reps else 1


async def cmd_reaction(args) -> int:
    from .tasks import reaction as R
    R.PIPELINED = args.pipelined
    from .tasks.reaction import run_reaction
    rep = await run_reaction(args.rounds, _model(args) if args.lane == "model" else None)
    out = rep.summary()
    print(json.dumps(out))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps({"lane": args.lane, "model": args.model if args.lane == "model" else None,
                                              **out, "hits_ms": rep.hits}, indent=2))
    return 0


async def cmd_tapping(args) -> int:
    from .tasks import reaction as R
    R.PIPELINED = args.pipelined
    from .policy.cache import ActionCache
    R.CACHE = ActionCache() if args.cache else None
    from .tasks.reaction import run_tapping
    rep = await run_tapping(args.presses, _model(args) if args.lane == "model" else None)
    out = rep.summary()
    if R.CACHE:
        out.update(cache_hits=R.CACHE.hits, cache_misses=R.CACHE.misses)
    print(json.dumps(out))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps({"lane": args.lane, "model": args.model if args.lane == "model" else None,
                                              "pipelined": args.pipelined, "cache": args.cache, **out}, indent=2))
    return 0


async def cmd_textedit(args) -> int:
    from .tasks.textedit import run_textedit
    extra = json.loads(args.model_extra) if args.model_extra else None
    rep = await run_textedit(args.model_url, args.model, extra)
    out = rep.summary()
    print(json.dumps(out))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps({"model": args.model, **out}, indent=2))
    return 0 if rep.verified else 1


FAST = "http://127.0.0.1:11600/v1"


PLANNER_9B = "http://127.0.0.1:11601/v1"


def _up(url: str) -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(url.removesuffix("/v1") + "/health", timeout=0.3) as r:
            return r.status == 200
    except Exception:
        return False


def planner_for(choice: str, fast_url: str, fast_model: str) -> tuple[str, str]:
    """auto: the dedicated 9B planner when its server is up (better plans, ~0.3 s), else the fast 4B."""
    if choice == "9b" or (choice == "auto" and _up(PLANNER_9B)):
        return PLANNER_9B, "qwen3.5-9b"
    return fast_url, fast_model


def _agent(d, args):
    from .agent import Agent
    from .models.decide import Decider
    deep = None
    if args.deep_model:         # opt-in: a larger reasoning model (e.g. in Ollama) for multi-clause commands
        deep = (args.deep_url, args.deep_model, {"reasoning_effort": "low", "max_tokens": 1200})
    purl, pmodel = planner_for(getattr(args, "planner", "auto"), args.fast_url, args.fast_model)
    return Agent(d, Decider(args.fast_url, args.fast_model), purl, pmodel,
                 writer_url=args.fast_url, writer_model=args.fast_model, speak=args.speak, deep=deep)


async def cmd_phone(args) -> int:
    from .phone.cli import run
    return await run(args)


async def cmd_do(args) -> int:
    from .drivers.worker import WorkerDriver
    async with WorkerDriver(backend="ax") as d:
        ag = _agent(d, args)
        r = await ag.run(args.goal)
        await ag.say(r.summary if r.status == "done" else "")
        print(json.dumps({"status": r.status, "summary": r.summary, "detail": r.detail, **r.timing(),
                          "steps": [s.step for s in r.steps]}))
        return 0 if r.status == "done" else 1


async def cmd_listen(args) -> int:
    from .drivers.worker import WorkerDriver
    from .live import VoiceSession, run_live
    async with WorkerDriver(backend="ax") as d:
        ag = _agent(d, args)
        reports = []
        for path in (args.file or [None]):
            v = VoiceSession(d, source="file" if path else "mic", path=path, hang_ms=args.hang_ms)
            turns = await run_live(d, ag, v, max_turns=args.turns)
            reports += [t.report() for t in turns]
        if args.out:
            Path(args.out).write_text(json.dumps(reports, indent=1))
    return 0


async def cmd_jarvis(args) -> int:
    """Always listening: do things, point at things ("show me…"), draw diagrams ("draw…"), with a natural voice."""
    from .drivers.worker import WorkerDriver
    from .jarvis import Jarvis
    from .live import VoiceSession, run_live
    args.speak = True
    async with WorkerDriver(backend="ax") as d:
        purl, pmodel = planner_for("auto", args.fast_url, args.fast_model)
        j = Jarvis(_agent(d, args), d, purl, pmodel)
        reports = []
        for path in (args.file or [None]):
            v = VoiceSession(d, source="file" if path else "mic", path=path, hang_ms=args.hang_ms)
            turns = await run_live(d, j, v, max_turns=args.turns, ack="")
            reports += [t.report() for t in turns]
        if args.out:
            Path(args.out).write_text(json.dumps(reports, indent=1))
    return 0


async def cmd_play_2048(args) -> int:
    """Open 2048 in Safari and play it: by voice (moves fire on partial words), or on its own."""
    from .drivers.worker import WorkerDriver
    from .games import fixture
    from .games.g2048 import Game, ModelBrain, Solver
    from .games.voice2048 import Voice2048
    url = args.url or fixture.serve()
    if not args.no_open:
        fixture.open_in("Safari", url, background=args.background)
        await asyncio.sleep(2.0)
    brain = ModelBrain(args.fast_url, args.fast_model) if args.brain == "model" else Solver()
    async with WorkerDriver(backend="ax") as d:
        g = Game(d)
        await g.sync(timeout_s=8)
        if args.new:
            await g.new_game()
        if args.voice or args.file:
            v = Voice2048(d, g, rate=args.rate or 4.0, brain=brain)
            out = {"voice": await v.run(source="file" if args.file else "mic", path=args.file,
                                        max_seconds=args.seconds), "board": g.board and __import__(
                "tachyhand.games.g2048", fromlist=["to_grid"]).to_grid(g.board)}
        else:
            rep = await g.play(brain, max_moves=args.moves, max_seconds=args.seconds, rate=args.rate,
                               target=args.target)
            out = rep.summary()
    print(json.dumps(out))
    if args.out:
        Path(args.out).write_text(json.dumps(out, indent=1))
    return 0


async def cmd_diagram(args) -> int:
    """Explain a system out loud (or pass sentences); the diagram is drawn in Excalidraw as you go."""
    from .canvas.diagram import GraphWriter, LiveDiagram
    from .drivers.worker import WorkerDriver
    from .games.fixture import open_in
    purl, pmodel = planner_for(args.planner, args.fast_url, args.fast_model)
    writer = GraphWriter(purl, pmodel)
    await asyncio.to_thread(writer.update, __import__("tachyhand.canvas.diagram", fromlist=["Graph"]).Graph(),
                            "Warm up.", "")
    if not args.no_open:
        open_in("Safari", args.url)
        await asyncio.sleep(4.0)
    B = "com.apple.Safari"
    async with WorkerDriver(backend="ax") as d:
        # the canvas needs keyboard focus once: a guarded click on empty canvas (waits for you to be idle)
        snap = await d.snapshot(B, max_width=640)
        w = snap["window"]
        await d.point_click(B, w["x"] + w["w"] * 0.85, w["y"] + w["h"] * 0.8, w, min_user_idle_s=args.idle_s)
        ld = LiveDiagram(d, B, writer)
        if args.text:
            for s in args.text:
                print(json.dumps(await ld.hear(s)))
        else:
            for e in await ld.listen(source="file" if args.file else "mic", path=args.file, max_seconds=args.seconds):
                print(json.dumps(e))
        print(json.dumps({"boxes": ld.graph.nodes, "arrows": ld.graph.edges}))
    return 0


async def cmd_camera(args) -> int:
    """Open the camera and talk: "this is Sam", "who's here?", "what am I holding?". All on-device."""
    from .camera import people
    from .camera.live import run
    from .drivers.worker import WorkerDriver
    if not all((people.DIR / f).exists() for f in people.URLS):
        await asyncio.to_thread(people.download)
    video = args.file_video if args.file_video else args.device
    async with WorkerDriver(backend="ax") as d:
        ca = await run(d, video, voice_source="file" if args.file else "mic", voice_path=args.file,
                       max_seconds=args.seconds, out_path=args.out_video, show=not args.no_window,
                       speak=not args.quiet, vision_url=PLANNER_9B)
    for e in ca.log.events:
        print(json.dumps(e))
    ms = sorted(ca.people.ms)
    if ms:
        print(json.dumps({"frames": len(ms), "frame_ms_p50": round(ms[len(ms) // 2], 1),
                          "frame_ms_p95": round(ms[int(len(ms) * 0.95)], 1)}))
    return 0


async def cmd_show(args) -> int:
    """Point at the controls that answer a question, in any app, without clicking anything."""
    from .drivers.worker import WorkerDriver
    from .guide import show
    from .games.fixture import open_in
    bundle = args.app
    if "." not in bundle:
        bundle = {"keynote": "com.apple.Keynote", "numbers": "com.apple.Numbers", "pages": "com.apple.Pages",
                  "safari": "com.apple.Safari", "textedit": "com.apple.TextEdit", "garageband": "com.apple.garageband10",
                  "imovie": "com.apple.iMovieApp", "finder": "com.apple.finder", "notes": "com.apple.Notes",
                  "music": "com.apple.Music", "settings": "com.apple.systempreferences"}.get(bundle.lower(), bundle)
    purl, pmodel = planner_for("9b", args.fast_url, args.fast_model)
    async with WorkerDriver(backend="ax") as d:
        for q in args.question:
            print(json.dumps(await show(d, bundle, q, purl, pmodel, speak=not args.quiet, ttl_s=args.ttl)))
            await asyncio.sleep(args.pause)
    return 0


async def cmd_people(args) -> int:
    """The local face book: list who's known, or forget someone."""
    from .camera.people import BOOK, Book
    b = Book()
    if args.forget:
        print("forgot" if b.forget(args.forget) else "not known", args.forget)
    elif args.forget_all:
        BOOK.unlink(missing_ok=True); print("face book deleted")
    else:
        print(json.dumps({n: len(v) for n, v in b.people.items()}), f"({BOOK})")
    return 0


async def cmd_pixel_reaction(args) -> int:
    from .tasks.pixel_reaction import run_pixel_reaction
    rep = await run_pixel_reaction(args.rounds, fps=args.fps, accurate=args.accurate)
    out = rep.summary()
    print(json.dumps(out))
    if args.out:
        Path(args.out).write_text(json.dumps(out, indent=2))
    return 0


async def cmd_icons(args) -> int:
    from .tasks.icons import run_icons
    purl, pm = (args.planner_url, args.planner_model) if args.planner_url else planner_for(args.planner, FAST, "qwen3-4b")
    out = (await run_icons(n=args.n, seed=args.seed, semantic=args.semantic,
                           planner_url=purl, planner_model=pm)).summary()
    print(json.dumps(out, indent=1)[:3000])
    if args.out:
        Path(args.out).write_text(json.dumps(out, indent=2))
    return 0


async def cmd_shapes(args) -> int:
    from .tasks.shapes import run_shapes
    purl, pm = planner_for(args.planner, FAST, "qwen3-4b")
    out = (await run_shapes(n=args.n, seed=args.seed, planner_url=purl, planner_model=pm)).summary()
    print(json.dumps(out, indent=1)[:3000])
    if args.out:
        Path(args.out).write_text(json.dumps(out, indent=2))
    return 0


async def cmd_mcp(args) -> int:
    from .mcp_server import serve
    return await serve(args.fast_url, args.fast_model, args.planner, args.min_idle_s)


async def cmd_record(args) -> int:
    """Record the screen while a command runs (or for --seconds), for demos and audits."""
    async with WorkerDriver(backend="ax") as d:
        ag = _agent(d, args)
        keep: list[str] = []
        if not args.full_screen:      # private by default: only the apps the commands use are in the picture
            from .agent import APPS, INTENTS
            from .chain import app_of
            keep = sorted({a for c in args.command if (a := app_of(c, APPS, INTENTS) or ag.route(c))})
            for a in keep:
                await d.launch(a)
            if not keep:
                print("nothing to show: name an app in the command, or pass --full-screen", file=sys.stderr)
                return 2
        await d.record_start(args.name, fps=args.fps, keep=keep)
        await asyncio.sleep(0.8)
        try:
            if args.command:
                for c in args.command:
                    r = await ag.run(c)
                    print(f"{c!r}: {r.status} {r.summary or r.detail or ''}"[:300])
                    await asyncio.sleep(args.pause)
            else:
                await asyncio.sleep(args.seconds)
        finally:
            await d.record_stop()
            await asyncio.sleep(1.5)
    print(f"~/Library/Application Support/Tachyhand/recordings/{args.name}.mov")
    return 0


async def cmd_web_canvas(args) -> int:
    from .tasks.web_canvas import run_web_canvas
    purl, pm = planner_for(args.planner, FAST, "qwen3-4b")
    out = (await run_web_canvas(args.n, semantic=args.semantic, seed=args.seed, planner_url=purl, planner_model=pm)).summary()
    print(json.dumps(out))
    if args.out:
        Path(args.out).write_text(json.dumps(out, indent=2))
    return 0


async def cmd_real_apps(args) -> int:
    from .tasks.real_apps import run_real_apps
    purl, pm = (args.planner_url, args.planner_model) if args.planner_url else planner_for(args.planner, FAST, "qwen3-4b")
    out = (await run_real_apps(planner_url=purl, planner_model=pm, only=args.only, hard=args.hard)).summary()
    for r in out["results"]:
        print(("PASS " if r["ok"] else "FAIL ") + json.dumps({k: r[k] for k in ("goal", "status", "first_action_ms", "done_ms", "steps", "detail")})[:400])
    print(json.dumps({k: v for k, v in out.items() if k != "results"}))
    if args.out:
        if not args.keep_screen_text:       # reports are shareable: keep answers, drop raw screen text (file names…)
            for r in out["results"]:
                if not str(r.get("seen", "")).startswith("answer:"):
                    r["seen"] = "(screen text omitted)"
        text = json.dumps(out, indent=2)
        if not args.keep_screen_text:
            text = text.replace(str(Path.home()), "~")          # every field, not just the steps
        Path(args.out).write_text(text)
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="tachyhand")
    sub = p.add_subparsers(dest="cmd", required=True)

    def model_args(sp):
        sp.add_argument("--lane", choices=["rule", "model"], default="rule")
        sp.add_argument("--model-url", help="OpenAI-compatible base URL, e.g. http://127.0.0.1:11500/v1")
        sp.add_argument("--model", default="local")
        sp.add_argument("--model-extra", help="JSON merged into the request body")
        sp.add_argument("--pipelined", action="store_true", help="return at action dispatch (don't block on the app's AX reply)")
        sp.add_argument("--letters", action="store_true", help="one-token lettered answers (llama.cpp grammar)")
        sp.add_argument("--settle-ms", type=float, help="max wait for a UI-change event after an action")
        sp.add_argument("--quiet-ms", type=float, help="settle quiet window after the first event")
        sp.add_argument("--max-age-ms", type=int, help="0 forces a full AX walk every observe")

    d = sub.add_parser("doctor"); d.add_argument("--probe", action="append", help="model base URL to probe")
    o = sub.add_parser("observe"); o.add_argument("--app", default=CALC); o.add_argument("--backend", default="ax")
    o.add_argument("--max-nodes", type=int, default=400); o.add_argument("--limit", type=int, default=60)
    dm = sub.add_parser("demo"); dm.add_argument("--backend", choices=["ax", "fixture"], default="fixture")
    dm.add_argument("--expr", default="789 * 36"); dm.add_argument("--trace")
    dm.add_argument("--yes-calculator", dest="app_confirm", action="store_const", const="calculator")
    model_args(dm)
    sub.add_parser("stale-demo")
    b = sub.add_parser("benchmark"); b.add_argument("--backend", choices=["ax", "fixture"], default="fixture")
    b.add_argument("--expr", default="789 * 36"); b.add_argument("--reps", type=int, default=30); b.add_argument("--out")
    b.add_argument("--yes-calculator", dest="app_confirm", action="store_const", const="calculator")
    model_args(b)
    r = sub.add_parser("reaction"); r.add_argument("--rounds", type=int, default=20); r.add_argument("--out")
    model_args(r)
    tp = sub.add_parser("tapping"); tp.add_argument("--presses", type=int, default=100); tp.add_argument("--out")
    tp.add_argument("--cache", action="store_true", help="enable the safe action cache rung")
    model_args(tp)
    te = sub.add_parser("textedit", help="Skydive demo task: fish-themed HTML page in TextEdit")
    te.add_argument("--model-url", required=True); te.add_argument("--model", required=True)
    te.add_argument("--model-extra"); te.add_argument("--out")
    pr = sub.add_parser("pixel-reaction", help="AX-invisible target: screen capture + OCR + guarded click")
    pr.add_argument("--rounds", type=int, default=20); pr.add_argument("--fps", type=float, default=120)
    pr.add_argument("--accurate", action="store_true"); pr.add_argument("--out")
    ic = sub.add_parser("icons", help="agent presses unlabeled icon buttons (vision rung)")
    ic.add_argument("--n", type=int, default=24)
    ic.add_argument("--seed", type=int, default=7)
    ic.add_argument("--semantic", action="store_true", help="say what the icon does, not how it looks")
    ic.add_argument("--planner", default="auto")
    ic.add_argument("--planner-url", default="")
    ic.add_argument("--planner-model", default="")
    ic.add_argument("--out", default="")
    wc = sub.add_parser("web-canvas", help="agent presses canvas-drawn buttons on a WebKit page (pixel lane)")
    wc.add_argument("--n", type=int, default=20); wc.add_argument("--out")
    wc.add_argument("--semantic", action="store_true", help="natural phrasings instead of exact labels")
    wc.add_argument("--seed", type=int, default=7)
    wc.add_argument("--planner", choices=["auto", "4b", "9b"], default="auto")
    su = sub.add_parser("setup", help="build/install the native host and start the models (one-time)")
    su.add_argument("--yes", action="store_true", help="download missing models without asking")
    su.add_argument("--no-models", action="store_true")
    su.add_argument("--voice", action="store_true", help="natural local voice (Kokoro-82M); needs tachyhand[voice]")
    su.add_argument("--camera", action="store_true", help="face models for `tachyhand camera`; needs tachyhand[camera]")
    su.add_argument("--only-extras", action="store_true", help="just the --voice/--camera downloads")
    mo = sub.add_parser("models", help="start/stop/inspect Tachyhand's own llama-server processes")
    mo.add_argument("action", choices=["up", "down", "status", "login-on", "login-off"],
                    help="login-on: start the model servers at every login (LaunchAgent)")
    mo.add_argument("role", nargs="?", default="all", choices=["all", "fast", "planner"])
    ra = sub.add_parser("real-apps", help="plain-English commands against stock macOS apps, AX-verified")
    ra.add_argument("--out"); ra.add_argument("--only"); ra.add_argument("--planner-url"); ra.add_argument("--planner-model")
    ra.add_argument("--planner", choices=["auto", "4b", "9b"], default="auto")
    ra.add_argument("--keep-screen-text", action="store_true", help="keep raw screen text in --out (debugging)")
    ra.add_argument("--hard", action="store_true", help="harder tier: answers, multi-step, in-page web, no app named")
    sh = sub.add_parser("shapes", help="agent clicks shapes on a free-form canvas with no controls (pointing rung)")
    sh.add_argument("--n", type=int, default=24); sh.add_argument("--seed", type=int, default=7)
    sh.add_argument("--planner", choices=["auto", "4b", "9b"], default="auto"); sh.add_argument("--out", default="")
    mc = sub.add_parser("mcp", help="MCP server on stdio for Claude Code, Codex, Cursor… "
                                    "(claude mcp add tachyhand -- tachyhand mcp)")
    mc.add_argument("--fast-url", default=FAST); mc.add_argument("--fast-model", default="qwen3-4b")
    mc.add_argument("--planner", choices=["auto", "4b", "9b"], default="auto")
    mc.add_argument("--min-idle-s", type=float, default=0.0,
                    help="refuse do/diagram until the person at the Mac has been idle this long (for background agents)")
    for name in ("do", "listen", "record", "jarvis"):
        sp = sub.add_parser(name, help="record the screen while commands run" if name == "record" else None)
        if name == "do":
            sp.add_argument("goal")
        elif name == "record":
            sp.add_argument("name", help="file name (letters, digits, - or _), saved under Tachyhand/recordings")
            sp.add_argument("command", nargs="*", help="commands to run while recording")
            sp.add_argument("--seconds", type=float, default=10, help="length when no command is given")
            sp.add_argument("--pause", type=float, default=1.5, help="seconds between commands")
            sp.add_argument("--fps", type=int, default=30)
            sp.add_argument("--full-screen", action="store_true",
                            help="record everything on screen (default: only the apps the commands use)")
        else:
            sp.add_argument("--file", action="append", help="feed a recorded command at real time instead of the mic")
            sp.add_argument("--turns", type=int, default=1000); sp.add_argument("--hang-ms", type=float, default=200)
            sp.add_argument("--out")
        sp.add_argument("--speak", action="store_true", help="spoken acknowledgements and results")
        sp.add_argument("--deep-model", default="", help="larger reasoning model for multi-clause commands "
                        "(e.g. an Ollama model name); off by default")
        sp.add_argument("--deep-url", default="http://127.0.0.1:11434/v1", help="its OpenAI-compatible endpoint")
        sp.add_argument("--fast-url", default=FAST); sp.add_argument("--fast-model", default="qwen3-4b")
        sp.add_argument("--planner", choices=["auto", "4b", "9b"], default="auto",
                        help="auto = dedicated 9B planner if running on :11601, else the fast 4B")
    for name in ("play-2048", "diagram"):
        sp = sub.add_parser(name, help="play 2048 in Safari, by voice or on its own" if name == "play-2048"
                            else "draw what you explain out loud in Excalidraw")
        sp.add_argument("--fast-url", default=FAST); sp.add_argument("--fast-model", default="qwen3-4b")
        sp.add_argument("--no-open", action="store_true", help="use the tab that's already open")
        sp.add_argument("--file", help="feed recorded speech at real time instead of the mic")
        sp.add_argument("--seconds", type=float, default=600); sp.add_argument("--out")
        if name == "play-2048":
            sp.add_argument("--url", help="default: the original game served from localhost")
            sp.add_argument("--brain", choices=["solver", "model"], default="solver")
            sp.add_argument("--rate", type=float, help="moves per second (default: as fast as the page settles)")
            sp.add_argument("--moves", type=int, default=100000); sp.add_argument("--target", type=int, default=2048)
            sp.add_argument("--voice", action="store_true", help="listen: up/down/left/right, 'by yourself', faster, stop")
            sp.add_argument("--background", action="store_true", help="open the tab without bringing Safari forward")
            sp.add_argument("--new", action="store_true", help="press New Game first")
        else:
            sp.add_argument("--url", default="https://excalidraw.com/")
            sp.add_argument("--text", action="append", help="a sentence to draw from (repeatable) instead of speech")
            sp.add_argument("--planner", choices=["auto", "4b", "9b"], default="auto")
            sp.add_argument("--idle-s", type=float, default=2.0, help="your idle time required before the focus click")
    cam = sub.add_parser("camera", help="who's who on camera, and what it sees: 'this is Sam', 'who's here?'")
    cam.add_argument("--device", type=int, default=0, help="camera index (Continuity Camera works too)")
    cam.add_argument("--file-video", help="play a video file at real time instead of the camera")
    cam.add_argument("--file", help="feed recorded speech at real time instead of the mic")
    cam.add_argument("--out-video", help="also write the tagged video here")
    cam.add_argument("--no-window", action="store_true"); cam.add_argument("--quiet", action="store_true")
    cam.add_argument("--seconds", type=float, default=600)
    so = sub.add_parser("show", help="point at the answer on screen: tachyhand show --app keynote 'how do I add a slide?'")
    so.add_argument("question", nargs="+"); so.add_argument("--app", required=True, help="app name or bundle id")
    so.add_argument("--ttl", type=float, default=6.0); so.add_argument("--pause", type=float, default=6.5)
    so.add_argument("--quiet", action="store_true")
    so.add_argument("--fast-url", default=FAST); so.add_argument("--fast-model", default="qwen3-4b")
    pe = sub.add_parser("people", help="the local face book: list, --forget NAME, --forget-all")
    pe.add_argument("--forget"); pe.add_argument("--forget-all", action="store_true")
    from .phone.cli import add_parser as _phone_parser
    _phone_parser(sub, FAST)
    args = p.parse_args(argv)
    fn = {"phone": cmd_phone, "jarvis": cmd_jarvis, "show": cmd_show, "camera": cmd_camera, "people": cmd_people, "play-2048": cmd_play_2048, "diagram": cmd_diagram, "doctor": cmd_doctor, "observe": cmd_observe, "demo": cmd_demo,
          "stale-demo": cmd_stale_demo, "benchmark": cmd_benchmark,
          "reaction": cmd_reaction, "tapping": cmd_tapping, "textedit": cmd_textedit,
          "do": cmd_do, "listen": cmd_listen,
          "pixel-reaction": cmd_pixel_reaction,
          "web-canvas": cmd_web_canvas, "icons": cmd_icons, "shapes": cmd_shapes, "record": cmd_record, "mcp": cmd_mcp,
          "real-apps": cmd_real_apps, "models": cmd_models, "setup": cmd_setup}[args.cmd]
    try:
        return asyncio.run(fn(args))
    except DriverError as e:
        print(f"error: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
