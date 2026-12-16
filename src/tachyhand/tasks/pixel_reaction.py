"""Pixel-lane reaction benchmark: ReactionLab canvas mode draws the target as pixels only
(the view opts out of accessibility), so AX cannot see it. Loop:
  ScreenCaptureKit frame change -> Vision OCR -> "HIT" box -> guarded synthetic click -> app logs the hit.
Needs Screen Recording for Tachyhand.app. ReactionLab must stay frontmost and uncovered (the click guard
refuses occluded points), and the cursor is restored after each click.
"""
from __future__ import annotations

import asyncio
import statistics as st
from dataclasses import dataclass, field

from ..drivers.worker import WorkerDriver
from ..types import Op, now_ns
from .reaction import LAB, LOG, _read_log, fresh_lab, wait_for_candidate


@dataclass
class PixelReport:
    rounds: int
    hits: int = 0
    misses: int = 0
    false_presses: int = 0
    stale: int = 0
    refused: int = 0
    reactions_ms: list[float] = field(default_factory=list)
    ocr_ms: list[float] = field(default_factory=list)
    detect_ms: list[float] = field(default_factory=list)   # frame -> OCR result in hand
    refusals: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def summary(self) -> dict:
        q = lambda xs, p: round(sorted(xs)[int(p * (len(xs) - 1))], 2) if xs else None
        return {"rounds": self.rounds, "hits": self.hits, "misses": self.misses, "false_presses": self.false_presses,
                "stale": self.stale, "refused": self.refused, "refusal_samples": self.refusals[:3], "notes": self.notes,
                "reaction_p50_ms": round(st.median(self.reactions_ms), 2) if self.reactions_ms else None,
                "reaction_p95_ms": q(self.reactions_ms, 0.95) if len(self.reactions_ms) >= 20 else None,
                "ocr_p50_ms": round(st.median(self.ocr_ms), 2) if self.ocr_ms else None,
                "frame_to_ocr_p50_ms": round(st.median(self.detect_ms), 2) if self.detect_ms else None}


async def run_pixel_reaction(rounds: int = 20, fps: float = 120, accurate: bool = False,
                             quiet_s: float = 60) -> PixelReport:
    rep = PixelReport(rounds=rounds)
    async with WorkerDriver(backend="ax") as d:
        while (await d.call("user_idle"))["seconds"] < quiet_s:     # never compete with a person for the mouse
            await asyncio.sleep(5)
    await fresh_lab(rounds, mode="canvas")
    offset = LOG.stat().st_size if LOG.exists() else 0
    async with WorkerDriver(backend="ax") as d:
        await d.launch(LAB)
        await d.subscribe(LAB)
        q = d.listen()
        await d.call("pixel_watch", bundle_id=LAB, fps=fps, accurate=accurate)
        while True:                                   # wait for the stream to be up
            try:
                m = await asyncio.wait_for(q.get(), 10)
            except asyncio.TimeoutError:
                raise RuntimeError("ScreenCaptureKit did not answer in 10 s: look for a macOS 'Screen Recording' "
                                   "dialog for Tachyhand and allow it (then restart the host)") from None
            if m["event"] == "pixel_error":
                raise RuntimeError(m["params"]["message"])
            if m["event"] == "pixel_watching":
                break
        obs, start = await wait_for_candidate(d, LAB, "Start")
        await d.act(LAB, obs.generation, start.id, Op.PRESS)   # Start is a normal AX button
        deadline = now_ns() + int((rounds * 7 + 5) * 1e9)
        clicked_seq = -1
        try:
            while now_ns() < deadline:
                try:
                    m = await asyncio.wait_for(q.get(), 1.0)
                except asyncio.TimeoutError:
                    if any(e.get("event") == "session_done" for e in _read_log(offset)):
                        break
                    continue
                if m["event"] == "pixel_error":
                    raise RuntimeError(m["params"]["message"])
                if m["event"] != "pixel_changed":
                    continue
                p = m["params"]
                rep.ocr_ms.append(p["ocr_ms"])
                rep.detect_ms.append((p["t_ocr_ns"] - p["t_frame_ns"]) / 1e6)
                idx = next((i for i, t in enumerate(p["texts"]) if t["text"].strip().upper() == "HIT"), None)
                if idx is None or p["seq"] == clicked_seq:
                    continue
                try:
                    await d.call("pixel_click", target=f'p{p["seq"]}.{idx}')
                    clicked_seq = p["seq"]
                except Exception as e:
                    code = getattr(e, "code", "")
                    if code == "stale":
                        rep.stale += 1
                    elif code == "user_active":
                        rep.notes.append("stopped: a person started using the Mac")
                        break
                    else:
                        rep.refused += 1
                        rep.refusals.append(f"{code}: {e}")
        finally:
            d.unlisten(q)
            await d.call("pixel_stop")
    for e in _read_log(offset):
        if e["event"] == "hit":
            rep.hits += 1; rep.reactions_ms.append(e["reaction_ms"])
        elif e["event"] == "miss":
            rep.misses += 1
        elif e["event"] == "false_press":
            rep.false_presses += 1
    return rep
