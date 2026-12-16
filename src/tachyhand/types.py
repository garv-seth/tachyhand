"""Core domain types. These cross the IPC boundary as JSON; keep them flat."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum


def now_ns() -> int:
    """Monotonic clock shared with the Swift worker (CLOCK_UPTIME_RAW)."""
    return time.clock_gettime_ns(time.CLOCK_UPTIME_RAW)


class Op(str, Enum):
    PRESS = "press"
    SET_VALUE = "set_value"
    FOCUS = "focus"
    INCREMENT = "increment"
    DECREMENT = "decrement"
    SHOW_MENU = "show_menu"


@dataclass(frozen=True)
class UINode:
    id: str
    role: str
    title: str | None = None
    label: str | None = None
    value: str | None = None
    enabled: bool = True
    focused: bool = False
    actions: tuple[str, ...] = ()
    settable: bool = False
    parent: str | None = None
    depth: int = 0
    subrole: str | None = None
    frame: tuple[float, ...] | None = None

    @property
    def name(self) -> str | None:
        return self.label or self.title or None

    @classmethod
    def from_json(cls, d: dict) -> "UINode":
        return cls(id=d["id"], role=d["role"], title=d.get("title"), label=d.get("label"),
                   value=d.get("value"), enabled=d.get("enabled", True), focused=d.get("focused", False),
                   actions=tuple(d.get("actions", ())), settable=d.get("settable", False),
                   parent=d.get("parent"), depth=d.get("depth", 0), subrole=d.get("subrole"),
                   frame=tuple(d["frame"]) if d.get("frame") else None)


@dataclass(frozen=True)
class Candidate:
    """A legal (target, operation) pair produced by the driver, never by a model."""
    id: str
    op: Op
    role: str
    name: str | None = None

    @classmethod
    def from_json(cls, d: dict) -> "Candidate":
        return cls(id=d["id"], op=Op(d["op"]), role=d["role"], name=d.get("name"))


@dataclass(frozen=True)
class Observation:
    generation: int
    app: str
    pid: int
    t_ns: int
    nodes: tuple[UINode, ...]
    candidates: tuple[Candidate, ...]
    truncated: bool = False
    source: str = "walk"          # walk = full AX traversal, live = event-maintained tree
    state_seq: int = 0            # backend change sequence; enables target-scoped staleness

    @classmethod
    def from_json(cls, d: dict) -> "Observation":
        return cls(generation=d["generation"], app=d["app"], pid=d["pid"], t_ns=d["t_ns"],
                   nodes=tuple(UINode.from_json(n) for n in d["nodes"]),
                   candidates=tuple(Candidate.from_json(c) for c in d["candidates"]),
                   truncated=d.get("truncated", False), source=d.get("source", "walk"),
                   state_seq=d.get("state_seq", 0))

    def node(self, node_id: str) -> UINode | None:
        return next((n for n in self.nodes if n.id == node_id), None)


@dataclass(frozen=True)
class Action:
    """A decision bound to the observation generation it was made against."""
    generation: int
    target: str
    op: Op
    value: str | None = None
    source: str = "rule"          # rule | cache | model:<name> | planner
    confidence: float | None = None


@dataclass(frozen=True)
class ActionReceipt:
    """Proof of dispatch, NOT proof of success."""
    generation: int
    target: str
    op: Op
    t_dispatch_ns: int
    t_done_ns: int


@dataclass(frozen=True)
class VerificationResult:
    ok: bool
    expected: str
    observed: str | None
    detail: str = ""


@dataclass
class StepTrace:
    """Monotonic timestamps (ns) for one observe->decide->act->verify step."""
    step: int
    marks: dict[str, int] = field(default_factory=dict)
    info: dict = field(default_factory=dict)

    def mark(self, name: str, t: int | None = None) -> None:
        self.marks[name] = t if t is not None else now_ns()

    def ms(self, a: str, b: str) -> float | None:
        if a in self.marks and b in self.marks:
            return (self.marks[b] - self.marks[a]) / 1e6
        return None
