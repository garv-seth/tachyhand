"""Skydive-style demo: 'write a fish-themed HTML page in TextEdit'.

The planner model streams the page; the runtime writes it into the document WHILE
tokens arrive (set_value on the text area every flush interval), so the first
visible effect lands at ~TTFT instead of after the whole generation. The final
document text is verified against the generated text.
"""
from __future__ import annotations

import asyncio
import json
import threading
import urllib.request
from dataclasses import dataclass, field

from ..drivers.worker import WorkerDriver
from ..policy.validator import Policy, validate
from ..types import Action, Observation, Op, now_ns

TEXTEDIT = "com.apple.TextEdit"
PROMPT = ("Write a short, complete, fish-themed HTML page (under 40 lines) with inline CSS. "
          "Output only the HTML, no explanations, no code fences.")


@dataclass
class TextEditReport:
    t_command_ns: int
    t_doc_ready_ns: int = 0
    t_first_token_ns: int = 0
    t_first_visible_ns: int = 0
    t_gen_done_ns: int = 0
    t_verified_ns: int = 0
    writes: int = 0
    chars: int = 0
    tokens: int = 0
    verified: bool = False
    notes: list[str] = field(default_factory=list)

    def summary(self) -> dict:
        ms = lambda t: round((t - self.t_command_ns) / 1e6, 1) if t else None
        return {"doc_ready_ms": ms(self.t_doc_ready_ns), "first_token_ms": ms(self.t_first_token_ns),
                "first_visible_text_ms": ms(self.t_first_visible_ns), "generation_done_ms": ms(self.t_gen_done_ns),
                "verified_complete_ms": ms(self.t_verified_ns), "verified": self.verified, "writes": self.writes,
                "chars": self.chars, "stream_chunks": self.tokens, "notes": self.notes}


def _stream(base_url: str, model: str, extra: dict | None, q: asyncio.Queue, loop) -> None:
    body = {"model": model, "stream": True, "temperature": 0.3, "max_tokens": 900,
            "messages": [{"role": "user", "content": PROMPT}]}
    if extra:
        body.update(extra)
    req = urllib.request.Request(base_url.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            for raw in r:
                line = raw.decode().strip()
                if not line.startswith("data:") or line == "data: [DONE]":
                    continue
                delta = json.loads(line[5:])["choices"][0].get("delta", {}).get("content")
                if delta:
                    loop.call_soon_threadsafe(q.put_nowait, delta)
    finally:
        loop.call_soon_threadsafe(q.put_nowait, None)


def _find(obs: Observation, name: str | None = None, role: str | None = None, op: Op = Op.PRESS):
    return next((c for c in obs.candidates if c.op is op and (name is None or c.name == name)
                 and (role is None or c.role == role)), None)


async def _ensure_document(d: WorkerDriver, rep: TextEditReport) -> Observation:
    """Get an editable text area: TextEdit may open with an Open panel instead of a document."""
    await d.launch(TEXTEDIT)
    await d.subscribe(TEXTEDIT)
    for _ in range(40):
        obs = await d.observe(TEXTEDIT, max_age_ms=0)
        if _find(obs, role="AXTextArea", op=Op.SET_VALUE):
            return obs
        new_doc = _find(obs, name="New Document")
        if new_doc:
            validate(Action(obs.generation, new_doc.id, new_doc.op), obs, Policy())
            try:
                await d.act(TEXTEDIT, obs.generation, new_doc.id, new_doc.op)
                rep.notes.append("pressed New Document in the open panel")
            except Exception as e:
                if getattr(e, "code", "") != "stale":
                    raise
                rep.notes.append("stale on New Document; re-observed")
                continue
        await d.wait_change(obs.generation, 0.25)
    raise RuntimeError("no editable TextEdit document found")


async def run_textedit(base_url: str, model: str, extra: dict | None = None, flush_ms: float = 120) -> TextEditReport:
    rep = TextEditReport(t_command_ns=now_ns())
    q: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_running_loop()
    # Start generation immediately: perception/setup and generation overlap.
    gen_thread = threading.Thread(target=_stream, args=(base_url, model, extra, q, loop), daemon=True)
    gen_thread.start()
    async with WorkerDriver(backend="ax") as d:
        obs = await _ensure_document(d, rep)
        rep.t_doc_ready_ns = now_ns()
        text, last_flush, done = "", 0, False
        while not done:
            try:
                piece = await asyncio.wait_for(q.get(), timeout=flush_ms / 1000)
                if piece is None:
                    done = True
                else:
                    if not rep.t_first_token_ns:
                        rep.t_first_token_ns = now_ns()
                    text += piece
                    rep.tokens += 1
            except asyncio.TimeoutError:
                pass
            due = (now_ns() - last_flush) / 1e6 >= flush_ms
            if text and (due or done):
                obs = await d.observe(TEXTEDIT)
                area = _find(obs, role="AXTextArea", op=Op.SET_VALUE)
                a = Action(obs.generation, area.id, Op.SET_VALUE, value=text)
                validate(a, obs, Policy())
                try:
                    await d.act(TEXTEDIT, a.generation, a.target, a.op, value=text)
                except Exception as e:   # stale: re-observe on next flush
                    if getattr(e, "code", "") != "stale":
                        raise
                    continue
                rep.writes += 1
                last_flush = now_ns()
                if not rep.t_first_visible_ns:
                    rep.t_first_visible_ns = last_flush
        rep.t_gen_done_ns = now_ns()
        final = await d.observe(TEXTEDIT, max_age_ms=0)
        area_node = next(n for n in final.nodes if n.role == "AXTextArea")
        rep.verified = (area_node.value or "").strip() == text.strip() and "<html" in text.lower()
        rep.t_verified_ns = now_ns()
        rep.chars = len(text)
    return rep
