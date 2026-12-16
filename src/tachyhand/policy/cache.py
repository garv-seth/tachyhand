"""Safe action cache: the 'cache' rung of rule -> cache -> model -> planner.

Key = (instruction, the offered action space as (name, role, op) triples). Value =
the (name, role, op) the model picked, re-resolved to the CURRENT observation's id.
Cached decisions still go through the validator and the verifier; a failed
verification evicts the entry. Unnamed controls are never cached.
"""
from __future__ import annotations

from ..types import Action, Candidate, Observation


def _sig(c: Candidate) -> tuple:
    return (c.name, c.role, c.op.value)


class ActionCache:
    def __init__(self, max_entries: int = 4096):
        self._d: dict[tuple, tuple | None] = {}
        self.hits = 0
        self.misses = 0
        self.max = max_entries

    @staticmethod
    def key(instruction: str, obs: Observation) -> tuple:
        return (instruction, tuple(sorted(_sig(c) for c in obs.candidates if c.name)))

    def get(self, instruction: str, obs: Observation) -> tuple[bool, Action | None]:
        k = self.key(instruction, obs)
        if k not in self._d:
            self.misses += 1
            return False, None
        self.hits += 1
        sig = self._d[k]
        if sig is None:                       # cached "do nothing"
            return True, None
        c = next((c for c in obs.candidates if _sig(c) == sig), None)
        if c is None:
            self._d.pop(k, None)
            return False, None
        return True, Action(obs.generation, c.id, c.op, source="cache")

    def put(self, instruction: str, obs: Observation, action: Action | None) -> None:
        if len(self._d) >= self.max:
            self._d.pop(next(iter(self._d)))
        if action is None:
            self._d[self.key(instruction, obs)] = None
            return
        c = next((c for c in obs.candidates if c.id == action.target and c.op == action.op), None)
        if c and c.name:
            self._d[self.key(instruction, obs)] = _sig(c)

    def evict(self, instruction: str, obs: Observation) -> None:
        self._d.pop(self.key(instruction, obs), None)
