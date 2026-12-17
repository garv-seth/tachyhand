"""Voice turn-taking on top of the worker's on-device speech pipeline.

End of turn = the endpointer heard >= hang_ms of silence. At that moment the worker forces the
recognizer to finalize what it has heard, and we commit the command on that final text, or on the
latest stable partial if the final is slow. We never wait for the recognizer's own ~1 s finalization.
While the user is still talking, `on_partial` lets the caller pre-warm a model with the partial
command (prompt prefix caching), so prefill is mostly done by the time they stop.
"""
from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from typing import Awaitable, Callable

from .drivers.worker import WorkerDriver
from .types import now_ns

# A command that ends on one of these is almost never finished: treat the silence as a pause.
DANGLING = {"and", "the", "a", "an", "in", "to", "of", "with", "for", "or", "on", "at", "into", "then", "my"}


FILLER = {"in", "on", "open", "the", "calculator", "calc", "textedit", "text", "edit", "reaction", "lab",
          "please", "hey", "ok", "okay", "um", "uh", "so", "go", "to", "app", "now"}


def is_fragment(text: str) -> bool:
    """'In calculator.' / 'Open TextEdit,' — names a place but asks for nothing yet."""
    words = [w.strip(".,!?;:").lower() for w in text.split()]
    return bool(words) and all(w in FILLER or not w for w in words)


def looks_unfinished(text: str) -> bool:
    words = text.lower().rstrip(" ,").split()
    return bool(words) and words[-1] in DANGLING


@dataclass
class Utterance:
    text: str = ""
    t_speech_start_ns: int = 0
    t_speech_end_ns: int = 0        # last voiced audio: the moment the user stopped talking
    t_commit_ns: int = 0
    committed_on: str = ""          # final | stable_partial | timeout
    partials: int = 0

    @property
    def commit_after_speech_ms(self) -> float:
        return (self.t_commit_ns - self.t_speech_end_ns) / 1e6 if self.t_speech_end_ns else float("nan")


async def listen_once(d: WorkerDriver, source: str = "mic", path: str | None = None, hang_ms: float = 250,
                      module: str = "speech", timeout_s: float = 30,
                      on_partial: Callable[[str], Awaitable[None]] | None = None,
                      max_wait_after_end_ms: float = 400, keep_running: bool = False) -> Utterance:
    q = d.listen()
    loop = asyncio.get_running_loop()
    u = Utterance()
    finals = ""          # finalized segments so far
    volatile = ""        # current volatile segment
    ended_at = None      # loop time when the endpointer last said "end" (None while talking)
    try:
        params = dict(source=source, hang_ms=hang_ms, module=module)
        if path:
            params["path"] = path
        await d.call("voice_start", **params)
        deadline = loop.time() + timeout_s
        while loop.time() < deadline:
            text = (finals + " " + volatile).strip()
            if ended_at is not None and text:
                waited = (loop.time() - ended_at) * 1000
                if not volatile and not looks_unfinished(text):
                    u.committed_on = "final"; break
                if waited >= max_wait_after_end_ms and not looks_unfinished(text):
                    u.committed_on = "stable_partial"; break
            timeout = deadline - loop.time()
            if ended_at is not None:
                timeout = min(timeout, max(0.005, max_wait_after_end_ms / 1000 - (loop.time() - ended_at)))
            try:
                msg = await asyncio.wait_for(q.get(), timeout=timeout)
            except asyncio.TimeoutError:
                if ended_at is not None and looks_unfinished(text):
                    ended_at = loop.time()     # dangling word: give them more time
                continue
            ev, p = msg["event"], msg.get("params", {})
            if ev == "voice_error":
                raise RuntimeError(p.get("message"))
            if ev == "speech":
                if p["final"]:
                    finals = (finals + " " + p["text"]).strip(); volatile = ""
                else:
                    volatile = p["text"]; u.partials += 1
                    if on_partial and ended_at is None:
                        asyncio.create_task(on_partial((finals + " " + volatile).strip()))
            elif ev == "vad" and p["state"] == "start":
                ended_at = None
                u.t_speech_start_ns = u.t_speech_start_ns or p["t_ns"]
            elif ev == "vad" and p["state"] == "end":
                ended_at = loop.time()
                u.t_speech_end_ns = p["speech_end_ns"]
        else:
            u.committed_on = "timeout"
        u.text = (finals + " " + volatile).strip()
        u.t_commit_ns = now_ns()
        return u
    finally:
        d.unlisten(q)
        if not keep_running:
            try:
                await d.call("voice_stop")
            except Exception:
                pass


async def say(d: WorkerDriver, text: str) -> None:
    """Non-blocking spoken feedback (half duplex: the mic ignores our own voice).

    Uses the local neural voice when it's installed (rendered off the event loop, ~0.1 s for a short line),
    else the system voice."""
    from . import tts
    if tts.installed() and os.environ.get("TACHYHAND_SYSTEM_VOICE") != "1":
        try:
            path = await asyncio.to_thread(tts.render_tmp, text)
            await d.call("play_audio", path=path)
            return
        except Exception:
            pass
    await d.call("speak", text=text)
