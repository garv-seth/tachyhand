"""The observe -> decide -> validate -> act -> settle loop, with timestamps at every edge."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

from ..drivers.base import Driver, StaleAction
from ..policy.validator import Policy, Rejected, validate
from ..types import Action, Observation, StepTrace, now_ns

# A decider maps (instruction, observation) -> Action (or None = cannot decide).
Decider = Callable[[str, Observation], Awaitable[Action | None]]


@dataclass
class StepResult:
    ok: bool
    action: Action | None
    trace: StepTrace
    error: str | None = None


@dataclass
class Session:
    driver: Driver
    app: str
    policy: Policy = field(default_factory=Policy)
    # Measured on real Calculator: AXPress returns after the app handled it, and all
    # notifications land within ~0.2 ms. Slow/async apps need larger values.
    settle_timeout_s: float = 0.06
    settle_quiet_s: float = 0.003
    max_age_ms: int = 1000          # serve the live tree if no full walk needed and younger than this
    max_stale_retries: int = 3
    trace_path: Path | None = None
    stale_rejections: int = 0
    _step: int = 0

    async def open(self) -> None:
        if self.app not in self.policy.allowed_apps:
            raise Rejected("not_allowed_app", self.app)
        await self.driver.launch(self.app)
        await self.driver.subscribe(self.app)

    async def observe(self, max_age_ms: int | None = None) -> Observation:
        return await self.driver.observe(self.app, max_age_ms=self.max_age_ms if max_age_ms is None else max_age_ms)

    async def step(self, instruction: str, decide: Decider) -> StepResult:
        """One verified-dispatch step. Retries on stale state; never retries a validated
        consequential action without re-validation."""
        self._step += 1
        tr = StepTrace(step=self._step, info={"instruction": instruction})
        for attempt in range(self.max_stale_retries + 1):
            tr.mark("observe_req")
            obs = await self.driver.observe(self.app, max_age_ms=self.max_age_ms)
            tr.mark("observe_ready")
            tr.info.update(generation=obs.generation, n_nodes=len(obs.nodes), n_candidates=len(obs.candidates),
                           obs_source=obs.source)
            tr.mark("decide_begin")
            try:
                action = await decide(instruction, obs)
            except Exception as e:  # model errors are data, not crashes
                tr.mark("decide_ready")
                return self._finish(StepResult(False, None, tr, f"decide_error: {e}"))
            tr.mark("decide_ready")
            if action is None:
                return self._finish(StepResult(False, None, tr, "no_decision"))
            try:
                risk = validate(action, obs, self.policy)
            except Rejected as e:
                return self._finish(StepResult(False, action, tr, f"rejected:{e.kind}: {e}"))
            tr.mark("validated")
            tr.info.update(risk=risk.value, source=action.source, target=action.target, op=action.op.value)
            try:
                receipt = await self.driver.act(self.app, action.generation, action.target, action.op, action.value)
            except StaleAction:
                self.stale_rejections += 1
                tr.info["stale_retries"] = attempt + 1
                await self.driver.wait_change(action.generation, self.settle_timeout_s, self.settle_quiet_s)
                continue
            tr.mark("dispatched", receipt.t_dispatch_ns)
            tr.mark("receipt", receipt.t_done_ns)
            tr.mark("receipt_recv")
            # Event-driven settle: first UI-change event after our action, then a short quiet window.
            t_change = await self.driver.wait_change(receipt.generation + 1, self.settle_timeout_s, self.settle_quiet_s)
            if t_change is not None:
                tr.mark("first_change", t_change)
                tr.info["settle"] = "event"
            else:
                tr.info["settle"] = "timeout"
            tr.mark("settled")
            return self._finish(StepResult(True, action, tr))
        return self._finish(StepResult(False, None, tr, "stale_retries_exhausted"))

    def _finish(self, r: StepResult) -> StepResult:
        if self.trace_path:
            self.trace_path.parent.mkdir(parents=True, exist_ok=True)
            rec = {"step": r.trace.step, "ok": r.ok, "error": r.error, "marks_ns": r.trace.marks,
                   "info": r.trace.info, "t_written_ns": now_ns()}
            with self.trace_path.open("a") as f:
                f.write(json.dumps(rec) + "\n")
        return r
