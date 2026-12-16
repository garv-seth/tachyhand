"""Driver protocol: what the runtime needs from an OS backend."""
from __future__ import annotations

from typing import Protocol

from ..types import ActionReceipt, Observation, Op


class DriverError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class StaleAction(DriverError):
    pass


class Driver(Protocol):
    async def start(self) -> None: ...
    async def close(self) -> None: ...
    async def permissions(self) -> dict[str, bool]: ...
    async def launch(self, bundle_id: str) -> dict: ...
    async def subscribe(self, bundle_id: str) -> None: ...
    async def observe(self, bundle_id: str, max_nodes: int = 400, max_age_ms: int = 1000) -> Observation: ...
    async def act(self, bundle_id: str, generation: int, target: str, op: Op,
                  value: str | None = None) -> ActionReceipt: ...
    async def wait_change(self, after_generation: int, timeout_s: float,
                          quiet_s: float = 0.0) -> int | None:
        """Wait for a UI-change event newer than `after_generation`. Returns the
        event's timestamp (ns) of the FIRST such event, or None on timeout. If
        quiet_s > 0, also waits until events stop for quiet_s (settle)."""
        ...
