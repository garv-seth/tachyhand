"""Latency statistics. p95 is reported only with enough samples to mean something."""
from __future__ import annotations

import statistics

MIN_FOR_P95 = 20


def summarize(samples: list[float]) -> dict:
    s = sorted(x for x in samples if x is not None)
    if not s:
        return {"n": 0}
    out = {"n": len(s), "p50": round(statistics.median(s), 3), "min": round(s[0], 3), "max": round(s[-1], 3)}
    if len(s) >= MIN_FOR_P95:
        out["p95"] = round(s[min(len(s) - 1, int(round(0.95 * (len(s) - 1))))], 3)
    return out


STEP_SPANS = {
    "observe": ("observe_req", "observe_ready"),
    "decide": ("decide_begin", "decide_ready"),
    "validate": ("decide_ready", "validated"),
    "dispatch_ipc": ("validated", "dispatched"),
    "ax_action": ("dispatched", "receipt"),
    "action_to_change": ("dispatched", "first_change"),
    "settle_total": ("receipt_recv", "settled"),
    "observation_to_action": ("observe_ready", "dispatched"),
    "step_total": ("observe_req", "settled"),
}


def step_table(step_traces) -> dict[str, dict]:
    return {name: summarize([t.ms(a, b) for t in step_traces]) for name, (a, b) in STEP_SPANS.items()}


def format_table(rows: dict[str, dict]) -> str:
    lines = [f"{'span':<24}{'n':>5}{'p50 ms':>10}{'p95 ms':>10}{'min':>9}{'max':>9}"]
    for k, v in rows.items():
        if v.get("n"):
            lines.append(f"{k:<24}{v['n']:>5}{v['p50']:>10.3f}{v.get('p95', float('nan')):>10.3f}{v['min']:>9.3f}{v['max']:>9.3f}")
        else:
            lines.append(f"{k:<24}{0:>5}{'-':>10}")
    return "\n".join(lines)
