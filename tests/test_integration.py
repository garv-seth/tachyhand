"""Python <-> Swift worker over real stdio IPC, using the worker's fixture backend
(no Accessibility permission needed). Live desktop tests are marked `live`."""
import asyncio
import json

import pytest

from tachyhand.drivers.base import DriverError, StaleAction
from tachyhand.drivers.worker import WorkerDriver, worker_path
from tachyhand.policy.validator import Policy
from tachyhand.runtime.session import Session
from tachyhand.tasks.calculator import rule_lane, run_calculator

CALC = "com.apple.calculator"
needs_worker = pytest.mark.skipif(not worker_path().exists(), reason="swift worker not built")


def run(coro):
    return asyncio.run(coro)


@needs_worker
def test_fixture_round_trip_and_events():
    async def go():
        async with WorkerDriver(backend="fixture") as d:
            assert (await d.ping())["backend"] == "fixture"
            await d.subscribe(CALC)
            o = await d.observe(CALC)
            seven = next(c for c in o.candidates if c.name == "7")
            r = await d.act(CALC, o.generation, seven.id, seven.op)
            assert r.t_done_ns >= r.t_dispatch_ns
            t = await d.wait_change(r.generation + 1, 1.0)
            assert t is not None
            o2 = await d.observe(CALC)
            assert any(n.value == "7" for n in o2.nodes)
    run(go())


@needs_worker
def test_stale_action_rejected_natively():
    async def go():
        async with WorkerDriver(backend="fixture") as d:
            await d.subscribe(CALC)
            o = await d.observe(CALC)
            await d.simulate_external_change()
            await d.wait_change(o.generation, 1.0)
            with pytest.raises(StaleAction):
                await d.act(CALC, o.generation, o.candidates[0].id, o.candidates[0].op)
    run(go())


@needs_worker
def test_worker_allowlist_is_enforced():
    async def go():
        async with WorkerDriver(backend="fixture", allow=[]) as d:
            with pytest.raises(DriverError) as e:
                await d.observe(CALC)
            assert e.value.code == "not_allowed"
    run(go())


@needs_worker
def test_end_to_end_calculator_with_trace(tmp_path):
    trace = tmp_path / "t.jsonl"

    async def go():
        async with WorkerDriver(backend="fixture") as d:
            s = Session(driver=d, app=CALC, policy=Policy(), trace_path=trace)
            await s.open()
            return await run_calculator(s, "789 * 36", rule_lane())
    res = run(go())
    assert res.ok, res.verification
    recs = [json.loads(l) for l in trace.read_text().splitlines()]
    assert len(recs) == 8
    required = {"observe_req", "observe_ready", "decide_begin", "decide_ready", "validated",
                "dispatched", "receipt", "first_change", "settled"}
    for r in recs:
        assert required <= set(r["marks_ns"]), r
        m = r["marks_ns"]
        assert m["observe_req"] <= m["observe_ready"] <= m["decide_begin"] <= m["validated"] <= m["dispatched"] <= m["settled"]


@pytest.mark.live
def test_live_calculator():
    async def go():
        async with WorkerDriver(backend="ax") as d:
            if not (await d.permissions())["accessibility"]:
                pytest.skip("Accessibility not granted")
            s = Session(driver=d, app=CALC)
            await s.open()
            return await run_calculator(s, "789 * 36", rule_lane())
    assert run(go()).ok
