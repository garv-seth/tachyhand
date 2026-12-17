"""Client for the persistent Swift worker (framed JSON lines over stdio).

The transport is deliberately small so a Unix-socket transport can replace it
without touching domain types.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from ..types import ActionReceipt, Observation, Op, now_ns
from .base import DriverError, StaleAction

REPO = Path(__file__).resolve().parents[3]
DEFAULT_WORKER = REPO / "native" / "macos" / ".build" / "release" / "tachyworker"


SUPPORT = Path.home() / "Library" / "Application Support" / "Tachyhand"
HOST_APP = Path.home() / "Applications" / "Tachyhand.app"
SOCKET = SUPPORT / "worker.sock"
KIT = SUPPORT / "libTachyKit.dylib"


def worker_path() -> Path:
    return Path(os.environ.get("TACHYHAND_WORKER", DEFAULT_WORKER))


async def ensure_host(socket_path: Path = SOCKET, prompt: bool = False, timeout_s: float = 8.0) -> None:
    """Start the persistent TCC host app (if not already listening). It owns the
    Accessibility grant, so live AX work runs there, not in a child of this process."""
    try:
        _, w = await asyncio.open_unix_connection(str(socket_path))
        w.close()
        return
    except OSError:
        pass
    if not HOST_APP.exists() or not KIT.exists():
        raise DriverError("missing_host", "run native/macos/install-host.sh")
    from ..config import allowed_apps
    args = ["open", "-g", "-a", str(HOST_APP), "--args", "--kit", str(KIT), "--socket", str(socket_path),
            "--allow", ",".join(sorted(allowed_apps()))]
    if prompt:
        args.append("--prompt-permissions")
    p = await asyncio.create_subprocess_exec(*args)
    await p.wait()
    deadline = now_ns() + int(timeout_s * 1e9)
    while now_ns() < deadline:
        await asyncio.sleep(0.05)
        try:
            _, w = await asyncio.open_unix_connection(str(socket_path))
            w.close()
            return
        except OSError:
            continue
    raise DriverError("host_timeout", f"host did not open {socket_path}")


class WorkerDriver:
    def __init__(self, backend: str = "ax", allow: list[str] | None = None, path: Path | None = None,
                 transport: str | None = None):
        self.backend = backend
        # Live AX goes through the persistent host app (owns the TCC grant); fixture uses stdio.
        self.transport = transport or ("socket" if backend == "ax" else "stdio")
        self._r = self._w = None
        self.allow = allow
        self.path = path or worker_path()
        self._proc: asyncio.subprocess.Process | None = None
        self._pending: dict[int, asyncio.Future] = {}
        self._next_id = 0
        self._reader: asyncio.Task | None = None
        self._ready = asyncio.Event()
        self._changed = asyncio.Condition()
        self.events: list[dict] = []          # bounded log of recent change events
        self.last_event_gen = 0
        self._seq_by_gen: dict[int, int] = {}   # observation generation -> backend state_seq
        self.action_done: list[dict] = []      # completions of pipelined actions (errors surface here)
        self._listeners: list[asyncio.Queue] = []

    def listen(self) -> asyncio.Queue:
        """Queue of every worker event (voice, pixel, ui) as {"event", "params"}; stamped t_recv_ns."""
        q: asyncio.Queue = asyncio.Queue()
        self._listeners.append(q)
        return q

    def unlisten(self, q: asyncio.Queue) -> None:
        if q in self._listeners:
            self._listeners.remove(q)

    async def start(self) -> None:
        if self.transport == "socket":
            await ensure_host()
            self._r, self._w = await asyncio.open_unix_connection(str(SOCKET), limit=16 * 1024 * 1024)
            self._reader = asyncio.create_task(self._read_loop())
            await asyncio.wait_for(self._ready.wait(), timeout=10)
            return
        if not self.path.exists():
            raise DriverError("missing_worker", f"{self.path} not built; run: swift build -c release --package-path native/macos")
        args = [str(self.path), "--backend", self.backend]
        if self.allow is not None:
            args += ["--allow", ",".join(self.allow)]
        self._proc = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=16 * 1024 * 1024)
        self._r, self._w = self._proc.stdout, self._proc.stdin
        self._reader = asyncio.create_task(self._read_loop())
        await asyncio.wait_for(self._ready.wait(), timeout=10)

    async def close(self) -> None:
        if self.transport == "socket" and self._w:
            self._w.close()   # host stays running and warm
        if self._proc and self._proc.returncode is None:
            self._proc.stdin.close()
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=2)
            except asyncio.TimeoutError:
                self._proc.kill()
        if self._reader:
            self._reader.cancel()

    async def __aenter__(self):
        await self.start()
        return self

    async def __aexit__(self, *exc):
        await self.close()

    async def _read_loop(self) -> None:
        while line := await self._r.readline():
            msg = json.loads(line)
            if "event" in msg:
                if self._listeners and msg["event"] != "ready":
                    msg.setdefault("params", {})["t_recv_ns"] = now_ns()
                    for q in self._listeners:
                        q.put_nowait(msg)
                if msg["event"] == "ready":
                    self._ready.set()
                elif msg["event"] == "action_done":
                    self.action_done.append(msg["params"])
                    del self.action_done[:-256]
                elif msg["event"] == "ui_changed":
                    p = msg["params"]
                    p["t_recv_ns"] = now_ns()
                    async with self._changed:
                        self.last_event_gen = max(self.last_event_gen, p["generation"])
                        self.events.append(p)
                        del self.events[:-256]
                        self._changed.notify_all()
                continue
            fut = self._pending.pop(msg.get("id"), None)
            if fut and not fut.done():
                fut.set_result(msg)
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(DriverError("worker_exit", "worker exited"))

    async def call(self, method: str, **params):
        assert self._w, "driver not started"
        self._next_id += 1
        rid = self._next_id
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        self._w.write((json.dumps({"id": rid, "method": method, "params": params}) + "\n").encode())
        await self._w.drain()
        msg = await asyncio.wait_for(fut, timeout=15)
        if err := msg.get("error"):
            cls = StaleAction if err["code"] == "stale" else DriverError
            raise cls(err["code"], err["message"])
        return msg["result"]

    # --- Driver protocol ---
    async def ping(self) -> dict:
        return await self.call("ping")

    async def permissions(self) -> dict[str, bool]:
        return await self.call("permissions")

    async def list_apps(self) -> list[dict]:
        return await self.call("list_apps")

    async def launch(self, bundle_id: str) -> dict:
        return await self.call("launch", bundle_id=bundle_id)

    async def subscribe(self, bundle_id: str) -> None:
        await self.call("subscribe", bundle_id=bundle_id)

    async def observe(self, bundle_id: str, max_nodes: int = 400, max_age_ms: int = 1000) -> Observation:
        obs = Observation.from_json(await self.call("observe", bundle_id=bundle_id, max_nodes=max_nodes,
                                                    max_age_ms=max_age_ms))
        if obs.state_seq:
            self._seq_by_gen[obs.generation] = obs.state_seq
            if len(self._seq_by_gen) > 512:
                for k in sorted(self._seq_by_gen)[:256]:
                    del self._seq_by_gen[k]
        return obs

    async def act(self, bundle_id: str, generation: int, target: str, op: Op,
                  value: str | None = None, wait: bool = True) -> ActionReceipt:
        """wait=False pipelines: returns at dispatch, completion arrives as an action_done event."""
        params = dict(bundle_id=bundle_id, generation=generation, target=target, op=Op(op).value, wait=wait)
        if seq := self._seq_by_gen.get(generation):
            params["state_seq"] = seq      # scoped staleness (target / re-walk / window-level)
        if value is not None:
            params["value"] = value
        r = await self.call("act", **params)
        return ActionReceipt(generation=r["generation"], target=r["target"], op=Op(r["op"]),
                             t_dispatch_ns=r["t_dispatch_ns"], t_done_ns=r["t_done_ns"] or r["t_dispatch_ns"])

    async def snapshot(self, bundle_id: str, marks: list[list[float]] | None = None, max_width: int = 1280,
                       timeout_s: float = 6.0) -> dict:
        """JPEG of the app's main window with numbered boxes over `marks` ([x, y, w, h] screen points).
        Returns {"jpeg_b64", "width", "height", "window", "scale", "ms"}; raises DriverError on failure."""
        self._snap_req = getattr(self, "_snap_req", 0) + 1
        req = self._snap_req
        q = self.listen()
        try:
            await self.call("snapshot", bundle_id=bundle_id, req=req, marks=marks or [], max_width=max_width)
            loop = asyncio.get_running_loop()
            end = loop.time() + timeout_s
            while (left := end - loop.time()) > 0:
                msg = await asyncio.wait_for(q.get(), left)
                p = msg.get("params", {})
                if msg.get("event") == "snapshot" and p.get("req") == req:
                    if "error" in p:
                        raise DriverError("snapshot", p["error"])
                    return p
            raise asyncio.TimeoutError
        except asyncio.TimeoutError:
            raise DriverError("snapshot_timeout", f"no snapshot of {bundle_id} within {timeout_s} s") from None
        finally:
            self.unlisten(q)

    async def point_click(self, bundle_id: str, x: float, y: float, window: dict, min_user_idle_s: float = 2.0) -> dict:
        """Guarded click at a screen point inside the app's window as it was when `window` was captured."""
        return await self.call("point_click", bundle_id=bundle_id, x=x, y=y, window=window,
                               min_user_idle_s=min_user_idle_s)

    async def record_start(self, name: str, fps: int = 30, max_width: int = 1920,
                           keep: list[str] | None = None, pad: float = 24) -> dict:
        """Record the main display to ~/Library/Application Support/Tachyhand/recordings/<name>.mov.
        keep: bundle ids to show; everything else is left out and the frame is cropped to their windows."""
        return await self.call("record_start", name=name, fps=fps, max_width=max_width, keep=keep or [], pad=pad)

    async def window_set(self, bundle_id: str, x: float | None = None, y: float | None = None,
                         w: float | None = None, h: float | None = None, raise_: bool = True,
                         minimize_others: bool = False) -> dict:
        """Move/resize an allowlisted app's main window through Accessibility; returns its frame."""
        params = {k: v for k, v in dict(x=x, y=y, w=w, h=h).items() if v is not None}
        return await self.call("window_set", bundle_id=bundle_id, raise_=raise_, minimize_others=minimize_others, **params)

    async def record_stop(self) -> dict:
        return await self.call("record_stop")

    async def simulate_external_change(self) -> None:
        await self.call("simulate_external_change")

    async def wait_change(self, after_generation: int, timeout_s: float, quiet_s: float = 0.0) -> int | None:
        def first_after():
            return next((e for e in self.events if e["generation"] > after_generation), None)

        async with self._changed:
            try:
                await asyncio.wait_for(self._changed.wait_for(lambda: first_after() is not None), timeout_s)
            except asyncio.TimeoutError:
                return None
            first = first_after()
        if quiet_s > 0:   # settle: wait until no new events for quiet_s (bounded by timeout)
            deadline = now_ns() + int(timeout_s * 1e9)
            while now_ns() < deadline:
                seen = self.last_event_gen
                await asyncio.sleep(quiet_s)
                if self.last_event_gen == seen:
                    break
        return first["t_ns"]


class _Borrowed:
    def __init__(self, d): self.d = d
    async def __aenter__(self): return self.d
    async def __aexit__(self, *exc): return False


def shared(d: "WorkerDriver | None" = None, backend: str = "ax"):
    """`async with shared(d) as d:` reuses an open driver (the host serves one client at a time) or opens one."""
    return _Borrowed(d) if d is not None else WorkerDriver(backend=backend)
