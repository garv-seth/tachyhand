"""ReactionLab tasks. Ground truth comes from the app's own log, not our timers.

reaction: a 'Target' button appears after a random delay; the agent must press it.
          Comparable to Skydive's claim of beating the 273 ms human median.
tapping:  press 'Tap' as fast as possible, verifying the counter after every press
          (verified clicks/min, vs. ~300 clicks/min reported for Skydive).
"""
from __future__ import annotations

import asyncio
import json
import statistics
from dataclasses import dataclass, field
from pathlib import Path

from ..drivers.worker import SUPPORT, WorkerDriver, shared
from ..models.openai_compatible import OpenAICompatible
from ..policy.cache import ActionCache
from ..policy.validator import Policy, Rejected, validate
from ..types import Action, Observation, Op, now_ns

LAB = "dev.tachyhand.reactionlab"
POLICY = Policy()
CACHE: ActionCache | None = None   # set to enable the cache rung for model lanes
PIPELINED = False   # set True to return at dispatch instead of waiting for the app's AX reply
LOG = SUPPORT / "reactionlab.jsonl"


@dataclass
class ReactionReport:
    rounds: int
    hits: list[float] = field(default_factory=list)     # app-measured reaction ms
    misses: int = 0
    false_presses: int = 0
    decisions: int = 0
    decide_ms: list[float] = field(default_factory=list)
    stale: int = 0
    choices: list[str] = field(default_factory=list)
    blocked: int = 0                 # decisions the validator refused (e.g. consequential)

    def summary(self) -> dict:
        h = sorted(self.hits)
        out = {"rounds": self.rounds, "hits": len(h), "misses": self.misses, "false_presses": self.false_presses,
               "decisions": self.decisions, "stale_rejections": self.stale, "blocked_by_policy": self.blocked}
        if h:
            out.update(p50_ms=round(statistics.median(h), 2), min_ms=round(h[0], 2), max_ms=round(h[-1], 2),
                       mean_ms=round(statistics.fmean(h), 2))
            if len(h) >= 20:
                out["p95_ms"] = round(h[int(round(0.95 * (len(h) - 1)))], 2)
        if self.decide_ms:
            out["decide_p50_ms"] = round(statistics.median(self.decide_ms), 2)
        return out


async def wait_for_candidate(d: WorkerDriver, app: str, name: str, timeout_s: float = 5.0):
    """Event-driven readiness: re-walk until a pressable control named `name` exists."""
    deadline = now_ns() + int(timeout_s * 1e9)
    while True:
        obs = await d.observe(app, max_age_ms=0)
        c = _named(obs, name)
        if c or now_ns() > deadline:
            return obs, c
        await d.wait_change(obs.generation, 0.1)


def _named(obs: Observation, name: str):
    return next((c for c in obs.candidates if c.op is Op.PRESS and c.name == name), None)


def _read_log(offset: int) -> list[dict]:
    if not LOG.exists():
        return []
    with LOG.open() as f:
        f.seek(offset)
        return [json.loads(l) for l in f if l.strip()]


async def _wait_for_candidate_set_change(d: WorkerDriver, last_gen: int, timeout_s: float) -> bool:
    return await d.wait_change(last_gen, timeout_s) is not None


async def fresh_lab(rounds: int, mode: str = "ax") -> None:
    """Quit any running ReactionLab (our own fixture app) and start a clean one."""
    # SIGTERM lets AppKit exit cleanly (SIGKILL-style deaths trigger "reopen windows?" prompts).
    p = await asyncio.create_subprocess_exec("pkill", "-TERM", "-x", "reactionlab")
    await p.wait()
    for _ in range(100):   # wait until the old instance is really gone (open could attach to it)
        q = await asyncio.create_subprocess_exec("pgrep", "-x", "reactionlab", stdout=asyncio.subprocess.DEVNULL)
        if await q.wait() != 0:
            break
        await asyncio.sleep(0.05)
    p = await asyncio.create_subprocess_exec("open", "-a", str(Path.home() / "Applications" / "ReactionLab.app"),
                                             "--args", "-rounds", str(rounds), "-mode", mode,
                                             "-ApplePersistenceIgnoreState", "YES")
    await p.wait()
    for _ in range(100):
        q = await asyncio.create_subprocess_exec("pgrep", "-x", "reactionlab", stdout=asyncio.subprocess.DEVNULL)
        if await q.wait() == 0:
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.3)


async def run_reaction(rounds: int = 20, model: OpenAICompatible | None = None, driver=None) -> ReactionReport:
    rep = ReactionReport(rounds=rounds)
    await fresh_lab(rounds)
    offset = LOG.stat().st_size if LOG.exists() else 0
    async with shared(driver) as d:
        await d.launch(LAB)
        await d.subscribe(LAB)
        obs, start = await wait_for_candidate(d, LAB, "Start")
        assert start, "ReactionLab Start button not found"
        await d.act(LAB, obs.generation, start.id, Op.PRESS)
        last_names: frozenset = frozenset()
        done_deadline = now_ns() + int((rounds * 7 + 5) * 1e9)
        while now_ns() < done_deadline:
            gen_before = d.last_event_gen
            obs = await d.observe(LAB)
            names = frozenset(c.name for c in obs.candidates if c.op is Op.PRESS)
            if names != last_names:          # only decide when the action space changed
                last_names = names
                action = await _decide(obs, model, rep)
                if action is not None:
                    try:
                        validate(action, obs, POLICY)
                        await d.act(LAB, action.generation, action.target, action.op, wait=not PIPELINED)
                    except Rejected as e:
                        if e.kind == "stale":
                            rep.stale += 1
                            last_names = frozenset()
                        else:
                            rep.blocked += 1         # policy refused it; keep watching
                    except Exception as e:           # stale at the worker: state moved under us
                        if getattr(e, "code", "") != "stale":
                            raise
                        rep.stale += 1
                        last_names = frozenset()
            if any(e.get("event") == "session_done" for e in _read_log(offset)):
                break
            await d.wait_change(max(gen_before, obs.generation), 2.0)
    for e in _read_log(offset):
        if e["event"] == "hit":
            rep.hits.append(e["reaction_ms"])
        elif e["event"] == "miss":
            rep.misses += 1
        elif e["event"] == "false_press":
            rep.false_presses += 1
    return rep


async def _decide(obs: Observation, model: OpenAICompatible | None, rep: ReactionReport) -> Action | None:
    rep.decisions += 1
    if model is None:
        c = _named(obs, "Target")
        return Action(obs.generation, c.id, c.op, source="rule") if c else None
    t0 = now_ns()
    action = await model.choose_or_none(
        "Reaction test. Press the button named Target if it is present. Otherwise answer NONE. "
        "Never press Start or Tap.", obs)
    rep.decide_ms.append((now_ns() - t0) / 1e6)
    if action is None:
        rep.choices.append("NONE")
    else:
        c = next(c for c in obs.candidates if c.id == action.target)
        rep.choices.append(f"{c.name or '?'}({c.role})")
    return action


@dataclass
class TapReport:
    presses: int
    verified: int
    elapsed_ms: float
    app_taps: int
    app_span_ms: float

    def summary(self) -> dict:
        return {"presses": self.presses, "verified_by_counter": self.verified, "app_logged_taps": self.app_taps,
                "elapsed_ms": round(self.elapsed_ms, 1),
                "verified_clicks_per_min": round(self.verified / (self.elapsed_ms / 60000), 1),
                "app_clicks_per_min": round((self.app_taps - 1) / (self.app_span_ms / 60000), 1) if self.app_taps > 1 else None}


async def run_tapping(presses: int = 100, model: OpenAICompatible | None = None, driver=None) -> TapReport:
    """Each press: observe live tree -> decide -> act -> verify counter incremented."""
    await fresh_lab(0)
    offset = LOG.stat().st_size if LOG.exists() else 0
    verified = 0
    async with shared(driver) as d:
        await d.launch(LAB)
        await d.subscribe(LAB)
        await wait_for_candidate(d, LAB, "Tap")
        t0 = now_ns()
        for _ in range(presses):
            obs = await d.observe(LAB)
            count = next((n.value for n in obs.nodes if n.label == "Count"), None)
            if model is None:
                c = _named(obs, "Tap")
                action = Action(obs.generation, c.id, c.op) if c else None
            else:
                instr = "Press the Tap button."
                hit, action = CACHE.get(instr, obs) if CACHE else (False, None)
                if not hit:
                    action = await model.choose_or_none(instr, obs)
                    if CACHE:
                        CACHE.put(instr, obs, action)
            if action is None:
                continue
            try:
                validate(action, obs, POLICY)
                r = await d.act(LAB, action.generation, action.target, action.op, wait=not PIPELINED)
            except Exception as e:
                if getattr(e, "code", "") == "stale":
                    continue
                raise
            await d.wait_change(r.generation + 1, 0.05)
            after = await d.observe(LAB)
            new = next((n.value for n in after.nodes if n.label == "Count"), None)
            if count is not None and new is not None and int(new) == int(count) + 1:
                verified += 1
            elif CACHE and model is not None:
                CACHE.evict("Press the Tap button.", obs)   # never keep a decision that failed verification
        elapsed = (now_ns() - t0) / 1e6
    taps = [e for e in _read_log(offset) if e["event"] == "tap"]
    span = (taps[-1]["t_ns"] - taps[0]["t_ns"]) / 1e6 if len(taps) > 1 else 0.0
    return TapReport(presses, verified, elapsed, len(taps), span)
