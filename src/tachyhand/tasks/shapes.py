"""Free-form canvas benchmark: shapes drawn as pixels with nothing exposed to Accessibility (like a map, a drawing
or a game board). There is no control to box, so only the pointing rung can succeed. The fixture logs which shape
each click landed on and reshuffles the canvas after every click, so a remembered position is never right."""
from __future__ import annotations

import asyncio
import json
import random
import statistics as st
from dataclasses import dataclass, field

from ..agent import Agent
from ..drivers.worker import WorkerDriver
from ..models.decide import Decider
from ..types import now_ns
from .reaction import LOG, fresh_lab

SHAPES = ["red circle", "blue square", "green triangle", "yellow star", "purple diamond", "orange circle",
          "black square", "pink triangle"]
SAY = ["click the {}", "tap the {}", "click on the {}"]


@dataclass
class ShapeReport:
    trials: list[dict] = field(default_factory=list)

    def summary(self) -> dict:
        ok = [t for t in self.trials if t["ok"]]
        lat = [t["done_ms"] for t in ok]
        return {"trials": len(self.trials), "correct": len(ok),
                "wrong_clicks": sum(1 for t in self.trials if any(x != t["want"] for x in t["all_clicked"])),
                "done_p50_ms": round(st.median(lat), 1) if lat else None,
                "done_max_ms": round(max(lat), 1) if lat else None,
                "failures": [t for t in self.trials if not t["ok"]][:6]}


def _clicks(offset: int) -> list[dict]:
    return [e for e in (json.loads(l) for l in LOG.read_text()[offset:].splitlines() if l.strip())
            if e.get("event") == "shape_click"]


async def run_shapes(n: int = 24, seed: int = 7,
                     fast_url: str = "http://127.0.0.1:11600/v1", fast_model: str = "qwen3-4b",
                     planner_url: str | None = None, planner_model: str | None = None) -> ShapeReport:
    rng = random.Random(seed)
    rep = ShapeReport()
    await fresh_lab(1, mode="shapes")
    await asyncio.sleep(0.6)
    async with WorkerDriver(backend="ax") as d:
        ag = Agent(d, Decider(fast_url, fast_model, "llama"), planner_url or fast_url, planner_model or fast_model,
                   writer_url=fast_url, writer_model=fast_model)
        for _ in range(n):
            want = rng.choice(SHAPES)
            said = rng.choice(SAY).format(want)
            off = LOG.stat().st_size
            t0 = now_ns()
            r = await ag.run(f"In ReactionLab, {said}")
            await asyncio.sleep(0.15)
            got = [c["label"] for c in _clicks(off)]
            rep.trials.append({"said": said, "want": want, "all_clicked": got, "status": r.status,
                               "ok": got == [want], "done_ms": round((now_ns() - t0) / 1e6 - 150, 1),
                               "how": [s.how for s in r.steps], "targets": [s.target for s in r.steps],
                               "detail": r.detail})
    return rep
