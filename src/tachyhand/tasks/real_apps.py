"""Real-app suite: plain-English commands against stock macOS apps, each verified from the app's own AX tree.
Read-only or self-cleaning by design (no settings changed, nothing sent, Safari works in new tabs)."""
from __future__ import annotations

import asyncio
import re
import statistics as st
from dataclasses import dataclass, field

from ..agent import Agent
from ..drivers.worker import WorkerDriver
from ..models.decide import Decider
from ..types import Observation, now_ns


def text_of(o: Observation) -> str:
    return " ".join(x for n in o.nodes for x in (n.title, n.label, n.value) if x)


@dataclass
class Task:
    goal: str
    app: str
    check: str                      # "re:<regex>" in AX text | "selected:<tab>" | "title:<regex>" of the front window
                                    # | "answer:<regex>" in the agent's spoken answer
    reset: list[str] = field(default_factory=list)     # agent goals run first so the check starts out false
    cleanup: list[str] = field(default_factory=list)   # agent goals run afterwards (not scored)


def passes(check: str, o: Observation) -> bool:
    kind, _, arg = check.partition(":")
    if kind == "re":
        return re.search(arg, text_of(o)) is not None
    if kind == "selected":
        return any(n.role in ("AXRadioButton", "AXTab", "AXRow", "AXCell") and (n.title or n.label) == arg
                   and str(n.value) == "1" for n in o.nodes)
    if kind == "answer":
        return False                     # judged on the agent's answer, after the command
    if kind == "title":
        front = next((n for n in o.nodes if n.role == "AXWindow"), None)      # AXWindows lists the front one first
        return bool(front and front.title and re.search(arg, front.title))
    raise ValueError(check)


DICT_RESET = ["In Dictionary, look up the word table"]
TASKS = [
    Task("In Dictionary, look up serendipity", "com.apple.Dictionary", r"re:(?i)happy or beneficial way", DICT_RESET),
    Task("Look up the word ephemeral in the dictionary", "com.apple.Dictionary", r"re:(?i)very short time", DICT_RESET),
    Task("In Dictionary, show the thesaurus entry for happy", "com.apple.Dictionary", r"re:(?i)cheerful|merry|joyful",
         DICT_RESET),
    Task("In Clock, open the stopwatch", "com.apple.clock", "selected:Stopwatch", ["In Clock, open World Clock"]),
    Task("Show my timers in Clock", "com.apple.clock", "selected:Timers", ["In Clock, open World Clock"]),
    Task("In Clock, start the stopwatch", "com.apple.clock", r"re:\bStop\b", ["In Clock, open World Clock"],
         cleanup=["In Clock, stop the stopwatch", "In Clock, reset the stopwatch"]),
    Task("In Weather, show the weather in Reykjavik", "com.apple.weather", r"re:(?i)reykjav",
         cleanup=["In Weather, clear the search"]),
    Task("In System Settings, open the Displays pane", "com.apple.systempreferences", r"title:(?i)^displays",
         ["In System Settings, open General"]),
    Task("Open the Sound settings", "com.apple.systempreferences", r"title:(?i)^sound", ["In System Settings, open General"]),
    Task("In Safari, go to wikipedia.org", "com.apple.Safari", r"title:(?i)wikipedia", ["In Safari, go to example.com"]),
    Task("In Safari, search the web for Alan Turing", "com.apple.Safari", r"title:(?i)alan turing",
         ["In Safari, go to example.com"]),
]


# Harder tier: answer a question from the screen, multi-step in one app, clicking inside web pages, a command
# that names no app. These are where a frontier vision model is expected to beat small local models.
HARD = [
    Task("In Weather, what's the temperature in Tokyo right now?", "com.apple.weather", r"answer:\d+\s*°|\d+\s*degrees",
         cleanup=["In Weather, clear the search"]),
    Task("Which version of macOS is this Mac running? Check System Settings", "com.apple.systempreferences",
         r"answer:\b2[6-9]\b"),
    Task("In Calculator, what is 15 percent of 240?", "com.apple.calculator", r"answer:\b36\b"),
    Task("In Calculator, what is the square root of 144?", "com.apple.calculator", r"answer:\b12\b"),
    Task("In Finder, open the Downloads folder", "com.apple.finder", r"title:(?i)^downloads",
         ["In Finder, open the Documents folder"]),
    Task("In Safari, open wikipedia.org and search it for Ada Lovelace", "com.apple.Safari", r"title:(?i)ada lovelace",
         ["In Safari, go to example.com"]),
    Task("In Safari, go to en.wikipedia.org/wiki/Alan_Turing and tell me the year he was born", "com.apple.Safari",
         r"answer:1912"),
    Task("In Safari, go to wikipedia.org and open the English version", "com.apple.Safari",
         r"title:(?i)wikipedia, the free encyclopedia", ["In Safari, go to example.com"]),
    Task("What does the word laconic mean?", "com.apple.Dictionary", r"answer:(?i)few words"),
    Task("In TextEdit, how many words are in the front document?", "com.apple.TextEdit", r"answer:\d+"),
]


@dataclass
class SuiteReport:
    results: list[dict] = field(default_factory=list)

    def summary(self) -> dict:
        ok = [r for r in self.results if r["ok"]]
        fa = [r["first_action_ms"] for r in ok if r["first_action_ms"]]
        return {"tasks": len(self.results), "passed": len(ok),
                "inconclusive": sum(1 for r in self.results if r.get("inconclusive")),
                "first_action_p50_ms": round(st.median(fa), 1) if fa else None,
                "done_p50_ms": round(st.median([r["done_ms"] for r in ok]), 1) if ok else None,
                "results": self.results}


async def run_real_apps(fast_url: str = "http://127.0.0.1:11600/v1", fast_model: str = "qwen3-4b",
                        planner_url: str | None = None, planner_model: str | None = None,
                        only: str | None = None, hard: bool = False) -> SuiteReport:
    rep = SuiteReport()
    async with WorkerDriver(backend="ax") as d:
        ag = Agent(d, Decider(fast_url, fast_model, "llama"), planner_url or fast_url, planner_model or fast_model,
                   writer_url=fast_url, writer_model=fast_model)
        for t in (HARD if hard else TASKS):
            if only and only.lower() not in t.goal.lower():
                continue
            for g in t.reset:
                await ag.run(g)
            await d.launch(t.app)
            if passes(t.check, await d.observe(t.app, max_age_ms=0)):
                rep.results.append({"goal": t.goal, "ok": False, "inconclusive": True, "status": "skipped",
                                    "first_action_ms": None, "done_ms": None, "steps": [], "plans": [],
                                    "detail": "check already true before the command", "seen": ""})
                continue
            r = await ag.run(t.goal)
            ok, seen = False, ""
            if t.check.startswith("answer:"):
                ok = re.search(t.check[7:], r.summary or "") is not None
                tim = r.timing()
                rep.results.append({"goal": t.goal, "ok": ok and r.status == "done", "status": r.status,
                                    "first_action_ms": tim.get("first_action_ms"), "done_ms": tim.get("total_ms"),
                                    "steps": [f"{s.how}:{s.step}" for s in r.steps], "plans": r.plan_texts[:4],
                                    "detail": r.detail, "seen": "answer: " + (r.summary or "")[:200]})
                for g in t.cleanup:
                    await ag.run(g)
                continue
            for _ in range(100 if t.app == "com.apple.Safari" else 40):   # pages load over the network
                try:
                    o = await d.observe(t.app, max_age_ms=0)
                    seen = text_of(o)
                    ok = passes(t.check, o)
                except Exception:
                    ok = False
                if ok:
                    break
                await asyncio.sleep(0.1)
            tim = r.timing()
            rep.results.append({"goal": t.goal, "ok": ok and r.status in ("done", "running"), "status": r.status,
                                "first_action_ms": tim.get("first_action_ms"), "done_ms": tim.get("total_ms"),
                                "steps": [f"{s.how}:{s.step}" for s in r.steps], "plans": r.plan_texts[:3],
                                "detail": r.detail, "seen": seen[:160]})
            for g in t.cleanup:
                await ag.run(g)
    return rep
