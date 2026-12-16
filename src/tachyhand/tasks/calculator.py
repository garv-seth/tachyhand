"""End-to-end calculator task: plan keys, execute each via a decider, verify the display."""
from __future__ import annotations

from dataclasses import dataclass, field

from ..models.openai_compatible import OpenAICompatible
from ..policy.calculator import expected_result, plan_keys, rule_decide
from ..policy.verifier import verify_display
from ..runtime.session import Session, StepResult
from ..types import Action, Observation, VerificationResult, now_ns


@dataclass
class TaskResult:
    expression: str
    verification: VerificationResult | None
    steps: list[StepResult] = field(default_factory=list)
    t_start_ns: int = 0
    t_first_action_ns: int | None = None
    t_verified_ns: int | None = None
    model_ms: list[float] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.verification and self.verification.ok)


def rule_lane():
    async def decide(key: str, obs: Observation) -> Action | None:
        return rule_decide(key, obs)
    return decide


def model_lane(model: OpenAICompatible, timings: list[float]):
    async def decide(key: str, obs: Observation) -> Action | None:
        label = {"*": "multiply (×)", "/": "divide (÷)", "+": "add (+)", "-": "subtract (−)",
                 "=": "equals (=)", "AC": "all clear (AC)", ".": "decimal point"}.get(key, f"digit {key}")
        action, t, _ = await model.choose(f"Press the calculator button for {label}.", obs)
        timings.append((t.t_done_ns - t.t_request_ns) / 1e6)
        return action
    return decide


async def run_calculator(session: Session, expression: str, decide) -> TaskResult:
    res = TaskResult(expression=expression, verification=None, t_start_ns=now_ns())
    expected = expected_result(expression)
    for key in plan_keys(expression):
        step = await session.step(key, decide)
        res.steps.append(step)
        if res.t_first_action_ns is None and "dispatched" in step.trace.marks:
            res.t_first_action_ns = step.trace.marks["dispatched"]
        if not step.ok:
            return res
    obs = await session.observe()
    res.verification = verify_display(obs, expected)
    res.t_verified_ns = now_ns()
    return res
