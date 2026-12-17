"""Voice control for 2048: moves fire on the recognizer's partial text, so a tile slides while you're still talking.

  "up" "left left" "down"          -> one move per word, the moment the word shows up in a partial
  "by yourself" / "your turn"      -> the solver plays on its own
  "faster" / "slower"              -> its pace (moves per second)
  "stop" / "pause" / "wait"        -> it stops; spoken directions still work
  "new game"                       -> presses New Game

Partials can be revised, so each keyword fires once per occurrence in the running transcript and never again.
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field

from ..types import now_ns
from .g2048 import Game, GameReport, Solver

WORD = re.compile(r"[a-z]+")
# what the recognizer makes of a lone direction word; only used while a game has the floor
DIRS = {"up": "up", "down": "down", "left": "left", "right": "right",
        "done": "down", "dawn": "down", "town": "down", "write": "right", "rite": "right", "lift": "left"}
STOP = {"stop", "pause", "wait", "enough"}
AUTO_PHRASES = ("by yourself", "on your own", "your turn", "auto", "keep going", "take over")


@dataclass
class VoiceLog:
    events: list[dict] = field(default_factory=list)

    def add(self, **kw):
        kw["t"] = round(time.perf_counter(), 4)
        self.events.append(kw)

    def summary(self) -> dict:
        lat = sorted(e["heard_to_key_ms"] for e in self.events if "heard_to_key_ms" in e)
        settle = sorted(e["heard_to_settled_ms"] for e in self.events if "heard_to_settled_ms" in e)
        mid = lambda xs: round(xs[len(xs) // 2], 1) if xs else None
        # speech end -> key: each move against the end of the speech segment it was spoken in
        ends = [e["t_ns"] for e in self.events if e.get("kind") == "vad" and e.get("state") == "end" and e.get("t_ns")]
        starts = [e["t_ns"] for e in self.events if e.get("kind") == "vad" and e.get("state") == "start" and e.get("t_ns")]
        after_end = []
        for m in (e for e in self.events if e.get("kind") == "move"):
            seg_start = max((s for s in starts if s <= m["key_ns"]), default=None)
            seg_end = min((x for x in ends if seg_start is not None and x >= seg_start), default=None)
            if seg_end:
                after_end.append((m["key_ns"] - seg_end) / 1e6)
        after_end.sort()
        return {"spoken_moves": len(lat), "speech_end_to_key_ms": [round(x) for x in after_end],
                "speech_end_to_key_ms_p50": mid(after_end), "heard_to_settled_ms_p50": mid(settle),
                "heard": [e["text"] for e in self.events if e.get("kind") == "heard"],
                "commands": [e for e in self.events if e.get("kind") == "command"]}


def _tokens(text: str) -> list[str]:
    """Direction words and control words, in spoken order."""
    t = text.lower()
    out: list[tuple[int, str]] = [(m.start(), m.group()) for m in WORD.finditer(t)
                                  if m.group() in DIRS or m.group() in STOP or m.group() in ("faster", "slower")]
    for phrase in AUTO_PHRASES:
        for m in re.finditer(r"\b" + phrase + r"\b", t):
            out.append((m.start(), "auto"))
    for m in re.finditer(r"\bnew game\b|\brestart\b", t):
        out.append((m.start(), "new"))
    # "play" inside "play by yourself" counts once
    out.sort()
    dedup, last = [], None
    for pos, w in out:
        if w == "auto" and last and last[1] == "auto" and pos - last[0] < 20:
            continue
        dedup.append((pos, w))
        last = (pos, w)
    return [w for _, w in dedup]


class Voice2048:
    def __init__(self, d, game: Game, rate: float = 4.0, brain=None, log: VoiceLog | None = None, say=None):
        self.d, self.game = d, game
        self.rate = rate
        self.brain = brain or Solver()
        self.log = log or VoiceLog()
        self.say = say
        self.moves: asyncio.Queue = asyncio.Queue()
        self.auto_stop = asyncio.Event()
        self.auto_task: asyncio.Task | None = None
        self.report = GameReport()

    async def _mover(self):
        while True:
            d, t_heard = await self.moves.get()
            t_key = time.perf_counter()
            key_ns = now_ns()
            ok = await self.game.press(d, self.report)
            self.log.add(kind="move", dir=d, ok=ok, key_ns=key_ns, heard_to_key_ms=round((t_key - t_heard) * 1000, 1),
                         heard_to_settled_ms=round((time.perf_counter() - t_heard) * 1000, 1))

    def _command(self, w: str, t_heard: float):
        if w in DIRS:
            if self.auto_task and not self.auto_task.done():
                self.auto_stop.set()            # a spoken move takes over from autoplay
            self.moves.put_nowait((DIRS[w], t_heard))
            return
        self.log.add(kind="command", word=w)
        if w == "auto":
            if not self.auto_task or self.auto_task.done():
                self.auto_stop = asyncio.Event()
                self.auto_task = asyncio.create_task(self.game.play(self.brain, rate=self.rate, stop=self.auto_stop,
                                                                    max_seconds=600))
        elif w in STOP:
            self.auto_stop.set()
        elif w == "faster":
            self.rate = min(30.0, self.rate * 1.8)
            self._restart_auto()
        elif w == "slower":
            self.rate = max(0.5, self.rate / 1.8)
            self._restart_auto()
        elif w == "new":
            asyncio.create_task(self._new_game())

    def _restart_auto(self):
        if self.auto_task and not self.auto_task.done():
            self.auto_stop.set()
            self.auto_stop = asyncio.Event()
            prev = self.auto_task

            async def chain():
                await prev
                return await self.game.play(self.brain, rate=self.rate, stop=self.auto_stop, max_seconds=600)
            self.auto_task = asyncio.create_task(chain())

    async def _new_game(self):
        await self.game.new_game()

    async def run(self, source: str = "mic", path: str | None = None, max_seconds: float = 600,
                  hang_ms: float = 150) -> dict:
        await self.game.sync()
        q = self.d.listen()
        mover = asyncio.create_task(self._mover())
        finals, fired = "", 0
        params = dict(source=source, hang_ms=hang_ms)
        if path:
            params["path"] = path
        await self.d.call("voice_start", **params)
        loop = asyncio.get_running_loop()
        end = loop.time() + max_seconds
        done_at = None
        try:
            while loop.time() < end:
                if done_at and loop.time() > done_at:
                    break
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=0.2)
                except asyncio.TimeoutError:
                    continue
                ev, p = msg["event"], msg.get("params", {})
                if ev == "voice_error":
                    raise RuntimeError(p.get("message"))
                if ev == "voice_source_done":
                    # let the last words land and autoplay finish
                    done_at = loop.time() + 1.5
                    continue
                if ev == "vad":
                    self.log.add(kind="vad", state=p.get("state"), t_ns=p.get("speech_end_ns") or p.get("t_ns"))
                    continue
                if ev != "speech":
                    continue
                t_heard = time.perf_counter()
                text = (finals + " " + p["text"]).strip()
                if p["final"]:
                    finals = text
                words = _tokens(text)
                if len(words) > fired:
                    self.log.add(kind="heard", text=text[-80:], partial=not p["final"], t_ns=p.get("t_recv_ns"))
                    for w in words[fired:]:
                        self._command(w, t_heard)
                    fired = len(words)
            if self.auto_task and not self.auto_task.done():
                await self.auto_task
            while not self.moves.empty():
                await asyncio.sleep(0.05)
        finally:
            self.d.unlisten(q)
            try:
                await self.d.call("voice_stop")
            except Exception:
                pass
            mover.cancel()
        return self.log.summary()
