"""uv run python -m tachyhand.evals.run_decisions --out benchmarks/reports/decisions.json"""
from __future__ import annotations

import argparse
import json
import os
import statistics as st
from pathlib import Path

from ..models.decide import Decider, NONE, build_messages
from .decisions import CASES

MODELS = {
    "qwen3-4b": dict(base_url="http://127.0.0.1:11600/v1", model="qwen3-4b", kind="llama"),
    "qwen4-35b-a3b": dict(base_url="http://127.0.0.1:11434/v1", model=os.environ.get("TACHYHAND_BIG_MODEL", ""), kind="ollama",
                           extra={"reasoning_effort": "none"}),
    "qwen3.5-9b": dict(base_url="http://127.0.0.1:11601/v1", model="qwen3.5-9b", kind="llama"),
    "qwen3.5-4b": dict(base_url="http://127.0.0.1:11602/v1", model="qwen3.5-4b", kind="llama"),
}


def run(name: str, passes: int = 2) -> list[dict]:
    dec = Decider(**MODELS[name])
    rows = []
    for p in range(passes):                 # pass 0 = cold prefix, pass 1 = warm (same prompt prefix)
        for c in CASES:
            msgs, labels = build_messages(c["goal"], c.get("context", []), c["options"], c.get("allow_none", False))
            d = dec.decide(msgs, labels)
            chosen = "NONE" if d.label == NONE else (c["options"][labels.index(d.label)][2] if d.label in labels else f"?{d.label}")
            rows.append(dict(model=name, pass_=p, id=c["id"], cat=c["cat"], chosen=chosen, ok=chosen in c["answer"],
                             conf=round(d.confidence, 4), ms=round(d.ms, 1), prompt_tokens=d.prompt_tokens))
    return rows


def summarize(rows: list[dict]) -> dict:
    out = {}
    first = [r for r in rows if r["pass_"] == 0]
    out["accuracy"] = round(sum(r["ok"] for r in first) / len(first), 3)
    out["by_cat"] = {cat: f'{sum(r["ok"] for r in first if r["cat"] == cat)}/{sum(1 for r in first if r["cat"] == cat)}'
                     for cat in dict.fromkeys(r["cat"] for r in first)}
    for p in (0, 1):
        ms = [r["ms"] for r in rows if r["pass_"] == p]
        if ms:
            out[f"ms_p50_pass{p}"] = round(st.median(ms), 1)
            out[f"ms_p95_pass{p}"] = round(sorted(ms)[int(0.95 * (len(ms) - 1))], 1)
    out["wrong"] = [f'{r["id"]}: chose {r["chosen"]!r} (conf {r["conf"]})' for r in first if not r["ok"]]
    return out


def cascade(small: list[dict], big: list[dict], threshold: float) -> dict:
    s = {r["id"]: r for r in small if r["pass_"] == 1}
    b = {r["id"]: r for r in big if r["pass_"] == 1}
    ok = esc = 0
    ms = []
    for cid, r in s.items():
        if r["conf"] == r["conf"] and r["conf"] >= threshold:
            ok += r["ok"]; ms.append(r["ms"])
        else:
            esc += 1; ok += b[cid]["ok"]; ms.append(r["ms"] + b[cid]["ms"])
    return dict(threshold=threshold, accuracy=round(ok / len(s), 3), escalated=esc, ms_p50=round(st.median(ms), 1),
                ms_mean=round(st.mean(ms), 1))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default=",".join(MODELS))
    ap.add_argument("--out")
    a = ap.parse_args()
    allrows = {m: run(m) for m in a.models.split(",")}
    report = {m: summarize(r) for m, r in allrows.items()}
    if {"qwen3-4b", "qwen4-35b-a3b"} <= set(allrows):
        sm, bg = allrows["qwen3-4b"], allrows["qwen4-35b-a3b"]
        report["cascade"] = [cascade(sm, bg, t) for t in (0.8, 0.9, 0.95, 0.99, 0.999)]
    print(json.dumps(report, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps({"report": report, "rows": allrows}, indent=1))


if __name__ == "__main__":
    main()
