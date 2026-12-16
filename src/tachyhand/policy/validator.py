"""Pre-dispatch validation: the gate between any decider (rule or model) and the executor."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum

from ..types import Action, Observation


class Risk(str, Enum):
    LOW = "low"
    REVIEW = "review"   # needs human confirmation
    BLOCK = "block"


# Consequential-action vocabulary, matched against the target's visible name.
# Conservative on purpose: a false REVIEW costs a click, a false LOW can cost data.
_REVIEW = re.compile(r"\b(send|post|publish|submit|delete|remove|erase|trash|buy|purchase|pay|checkout|"
                     r"upload|share|install|grant|allow|sign ?in|log ?in|password|transfer|empty|"
                     r"close window|quit|discard|don'?t save|revert|restart|shut ?down|log ?out|sign ?out|"
                     r"force quit|sleep|lock screen|reset|erase|format|uninstall|move to trash|replace|overwrite|"
                     r"turn off|disable|factory|bin|garbage|wastebasket)\b", re.I)


@dataclass
class Policy:
    allowed_apps: frozenset[str] = field(default_factory=lambda: __import__("tachyhand.config", fromlist=["x"]).allowed_apps())
    mode: str = "review"          # review: REVIEW-risk actions need approval; auto: only LOW allowed
    approved: set[tuple[int, str]] = field(default_factory=set)  # (generation, target) approved by a human


class Rejected(Exception):
    def __init__(self, kind: str, detail: str):
        super().__init__(f"{kind}: {detail}")
        self.kind = kind   # stale | out_of_set | not_allowed_app | needs_review | blocked | malformed


def classify(name: str | None) -> Risk:
    return Risk.REVIEW if name and _REVIEW.search(name) else Risk.LOW


def validate(action: Action, obs: Observation, policy: Policy) -> Risk:
    if obs.app not in policy.allowed_apps:
        raise Rejected("not_allowed_app", obs.app)
    if action.generation != obs.generation:
        raise Rejected("stale", f"action gen {action.generation} != observation gen {obs.generation}")
    cand = next((c for c in obs.candidates if c.id == action.target and c.op == action.op), None)
    if cand is None:
        raise Rejected("out_of_set", f"({action.target}, {action.op.value}) is not an offered candidate")
    if action.op.value == "set_value" and action.value is None:
        raise Rejected("malformed", "set_value without value")
    risk = classify(cand.name)
    if risk is Risk.REVIEW and (action.generation, action.target) not in policy.approved:
        raise Rejected("needs_review", f"'{cand.name}' is consequential; human approval required")
    return risk
