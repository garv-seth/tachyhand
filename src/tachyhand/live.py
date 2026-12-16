"""The live loop: always listening, acting while you talk, interruptible.

  speech end -> commit (~250 ms) -> spoken ack + agent starts at once
  "stop"/"cancel"/"wait" while it works -> cancels the task immediately
  a second utterance within MERGE_S of a command that hasn't acted yet -> merged into one command
     (natural pauses: "In Calculator, ... divide 100 by 8")
  any other utterance while busy -> queued as the next command
"""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass

from .agent import Agent, AgentResult
from .drivers.worker import WorkerDriver
from .types import now_ns
from .voice import Utterance, is_fragment, looks_unfinished

STOP = re.compile(r"^\W*(stop|cancel|wait|hold on|never ?mind|abort)\W*$", re.I)
MERGE_S = 1.5


class VoiceSession:
    """Continuous recognizer; yields committed utterances. Same commit rule as voice.listen_once."""

    def __init__(self, d: WorkerDriver, source: str = "mic", path: str | None = None, hang_ms: float = 200,
                 max_wait_after_end_ms: float = 400, on_partial=None):
        self.d, self.source, self.path, self.hang_ms = d, source, path, hang_ms
        self.max_wait = max_wait_after_end_ms / 1000
        self.on_partial = on_partial
        self.q: asyncio.Queue | None = None
        self.source_done = False

    async def start(self) -> None:
        self.q = self.d.listen()
        p = dict(source=self.source, hang_ms=self.hang_ms)
        if self.path:
            p["path"] = self.path
        await self.d.call("voice_start", **p)

    async def stop(self) -> None:
        if self.q:
            self.d.unlisten(self.q)
        try:
            await self.d.call("voice_stop")
        except Exception:
            pass

    async def next(self, timeout_s: float = 3600) -> Utterance | None:
        loop = asyncio.get_running_loop()
        u, finals, volatile, ended_at = Utterance(), "", "", None
        deadline = loop.time() + timeout_s
        while loop.time() < deadline:
            text = (finals + " " + volatile).strip()
            if ended_at is not None and text and is_fragment(text) and loop.time() - ended_at < MERGE_S:
                pass        # "In calculator." -> give them a moment to say what to do there
            elif ended_at is not None and text and not looks_unfinished(text):
                if not volatile or loop.time() - ended_at >= self.max_wait:
                    u.committed_on = "final" if not volatile else "stable_partial"
                    u.text, u.t_commit_ns = text, now_ns()
                    return u
            if self.source_done and ended_at is None and not text:
                return None
            t = deadline - loop.time()
            if ended_at is not None:
                window = MERGE_S if is_fragment(text) else self.max_wait
                t = min(t, max(0.005, window - (loop.time() - ended_at)))
            try:
                msg = await asyncio.wait_for(self.q.get(), timeout=t)
            except asyncio.TimeoutError:
                if ended_at is not None and looks_unfinished(text):
                    ended_at = loop.time()
                continue
            ev, p = msg["event"], msg.get("params", {})
            if ev == "voice_error":
                raise RuntimeError(p.get("message"))
            if ev == "voice_source_done":
                self.source_done = True
                if ended_at is None and text:
                    ended_at = loop.time()
            elif ev == "speech":
                if p["final"]:
                    finals, volatile = (finals + " " + p["text"]).strip(), ""
                else:
                    volatile = p["text"]; u.partials += 1
                    if self.on_partial and ended_at is None:
                        asyncio.create_task(self.on_partial((finals + " " + volatile).strip()))
            elif ev == "vad" and p["state"] == "start":
                ended_at = None
                u.t_speech_start_ns = u.t_speech_start_ns or p["t_ns"]
            elif ev == "vad" and p["state"] == "end":
                ended_at, u.t_speech_end_ns = loop.time(), p["speech_end_ns"]
        return None


@dataclass
class Turn:
    text: str
    t_speech_end_ns: int
    t_commit_ns: int
    t_ack_ns: int = 0
    result: AgentResult | None = None

    def report(self) -> dict:
        r = self.result
        ms = lambda t: round((t - self.t_speech_end_ns) / 1e6, 1) if t and self.t_speech_end_ns else None
        return {"heard": self.text, "commit_ms": ms(self.t_commit_ns), "ack_ms": ms(self.t_ack_ns),
                "first_action_ms": ms(r.t_first_action_ns) if r else None, "done_ms": ms(r.t_end_ns) if r else None,
                "status": r.status if r else "none", "summary": r.summary if r else "", "detail": r.detail if r else ""}


async def run_live(d: WorkerDriver, agent: Agent, voice: VoiceSession, max_turns: int = 1000,
                   ack: str = "On it.", log=print) -> list[Turn]:
    turns: list[Turn] = []
    await voice.start()
    pending: asyncio.Queue[Turn] = asyncio.Queue()
    current: tuple[Turn, asyncio.Task] | None = None

    async def listener():
        nonlocal current
        while True:
            u = await voice.next()
            if u is None:
                await pending.put(None); return
            t = Turn(u.text, u.t_speech_end_ns, u.t_commit_ns)
            if STOP.match(u.text):
                was_busy = bool(current and not current[1].done())
                if was_busy:
                    current[1].cancel()
                    await asyncio.sleep(0)
                    await agent.say("Stopped.")
                log(json.dumps({"interrupt": u.text, "was_busy": was_busy,
                                "cancel_ms_after_speech_end": round((now_ns() - u.t_speech_end_ns) / 1e6, 1)}))
                continue
            if current and not current[1].done() and current[0].result is None \
                    and (u.t_commit_ns - current[0].t_commit_ns) / 1e9 < MERGE_S and not agent_has_acted(current):
                current[1].cancel()          # merge a fragment with its continuation
                t.text = f"{current[0].text.rstrip('.')} {u.text}"
                t.t_speech_end_ns = u.t_speech_end_ns
                log(json.dumps({"merged": t.text}))
            await pending.put(t)

    def agent_has_acted(cur) -> bool:
        cr = getattr(agent, "current", None)
        return bool(cr and cr.goal == cur[0].text and cr.t_first_action_ns)

    lt = asyncio.create_task(listener())
    try:
        while len(turns) < max_turns:
            t = await pending.get()
            if t is None:
                break
            await agent.say(ack)
            t.t_ack_ns = now_ns()

            async def work(turn=t):
                try:
                    turn.result = await agent.run(turn.text)
                except asyncio.CancelledError:
                    turn.result = getattr(agent, "current", None)    # keep timings of a cancelled turn
                    raise
                if turn.result.status == "done":
                    await agent.say(turn.result.summary if turn.result.summary not in ("Done.", "") else "Done.")
                elif turn.result.status == "needs_review":
                    pass
                else:
                    await agent.say("Sorry, I couldn't do that.")
            task = asyncio.create_task(work())
            current = (t, task)
            try:
                await task
            except asyncio.CancelledError:
                if lt.done():
                    raise
            turns.append(t)
            log(json.dumps(t.report()))
    finally:
        lt.cancel()
        await voice.stop()
    return turns
