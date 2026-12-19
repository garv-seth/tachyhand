"""Phone agent against a simulated Android phone, with the real local models.

`python -m tachyhand.evals.phone_sim` checks the planner prompt and the step matching end to end without a device:
each task must finish in the right state (or stop for review before sending), and nothing else may change.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time

from ..models.decide import Decider
from ..phone.agent import PhoneAgent
from ..phone.android import Control, Screen

FAST, PLANNER = "http://127.0.0.1:11600/v1", "http://127.0.0.1:11601/v1"
LAUNCHER = "com.sec.android.app.launcher"
APPS = {"settings": "com.android.settings", "messages": "com.samsung.android.messaging",
        "youtube": "com.google.android.youtube", "chrome": "com.android.chrome", "phone": "com.samsung.android.dialer",
        "camera": "com.sec.android.app.camera"}


def C(name, kind="press", checked=None, value="", y=0):
    return Control(name=name, kind=kind, cls="android.widget.Switch" if checked is not None else
                   ("android.widget.EditText" if kind == "field" else "android.widget.Button"),
                   rid="", bounds=(0, y, 100, y + 50), checked=checked, value=value)


class SimPhone:
    """A tiny state machine with the same surface as android.Phone."""

    def __init__(self):
        self.app, self.page = LAUNCHER, "home"
        self.dark = False
        self.sent: list[str] = []
        self.draft = ""
        self.query = ""
        self.searched = ""
        self.taps: list[str] = []

    def screen(self) -> Screen:
        a, p = self.app, self.page
        if a == LAUNCHER:
            ctl = [C(n.title() if n != "youtube" else "YouTube") for n in APPS] + [C("Search")]
            txt = ["12:41", "Thu, December 18"]
        elif a == APPS["settings"] and p == "main":
            ctl = [C("Search settings", "field"), C("Connections Wi-Fi • Bluetooth"), C("Sounds and vibration"),
                   C("Display Brightness • Eye comfort shield"), C("Battery Power saving • Charging"),
                   C("Apps"), C("scroll list", "scroll")]
            txt = ["Settings", "Garv Seth"]
        elif a == APPS["settings"] and p == "display":
            ctl = [C("Navigate up"), C("Light"), C("Dark"), C("Dark mode settings"),
                   C("Adaptive brightness", checked=True), C("Eye comfort shield", checked=False)]
            txt = ["Display", "Dark mode on" if self.dark else "Light mode on"]
        elif a == APPS["settings"] and p == "battery":
            ctl = [C("Navigate up"), C("Power saving", checked=False), C("Charging settings")]
            txt = ["Battery", "82%", "About 1 day 3 hr left"]
        elif a == APPS["messages"] and p == "list":
            ctl = [C("Search"), C("Mom Sounds good, see you soon"), C("Dad Call me when you can"),
                   C("Alex Saturday?"), C("Start chat")]
            txt = ["Messages", "Conversations"]
        elif a == APPS["messages"] and p == "new":
            ctl = [C("Navigate up"), C("Search contacts", "field", value=self.query)] + \
                  [C(f"{n} Mobile 555-01{i}") for i, n in enumerate(["Alex", "Dad", "Mom"]) if self.query.lower() in n.lower()]
            txt = ["New conversation", "Contacts"]
        elif a == APPS["messages"] and p.startswith("chat:"):
            ctl = [C("Navigate up"), C("Call"), C("Text message", "field", value=self.draft), C("Send"), C("Attach")]
            txt = [p[5:], "Sounds good, see you soon"]
        elif a == APPS["youtube"] and p == "home":
            ctl = [C("Search"), C("Notifications"), C("Home"), C("Shorts"), C("Subscriptions"), C("You")]
            txt = ["YouTube", "Recommended"]
        elif a == APPS["youtube"] and p == "search":
            ctl = [C("Navigate up"), C("Search YouTube", "field", value=self.query), C("Voice search")]
            txt = []
        elif a == APPS["youtube"] and p == "results":
            ctl = [C("Navigate up"), C(f"Search YouTube {self.searched}"), C(f"{self.searched} - 1 hour mix"),
                   C(f"{self.searched} radio 24/7")]
            txt = [f"Results for {self.searched}"]
        else:
            ctl, txt = [C("Navigate up")], [a]
        ctl = [Control(**{**c.__dict__, "bounds": (0, i * 60, 100, i * 60 + 50)}) for i, c in enumerate(ctl)]
        return Screen(package=a if a != LAUNCHER else "", controls=ctl, texts=txt,
                      digest=json.dumps([a, p, self.dark, self.draft, self.query, self.searched]))

    # Phone surface ---------------------------------------------------------------------------------------
    def observe(self) -> Screen:
        return self.screen()

    def wait_change(self, before: str, timeout_s: float = 2.5, **_) -> Screen:
        return self.screen()

    def resolve_app(self, name: str):
        n = name.lower().strip().removesuffix(" app")
        return APPS.get(n) or next((p for k, p in APPS.items() if n in k), None)

    def open_app(self, pkg: str) -> None:
        self.app = pkg
        self.page = {APPS["settings"]: "main", APPS["messages"]: "list", APPS["youtube"]: "home"}.get(pkg, "main")

    def key(self, name: str) -> None:
        if name == "home":
            self.app, self.page = LAUNCHER, "home"
        elif name == "back":
            self.page = {"display": "main", "battery": "main", "search": "home", "results": "home", "new": "list"}.get(
                self.page, "list" if self.page.startswith("chat:") else self.page)
        elif name == "enter" and self.page == "search":
            self.searched, self.page = self.query, "results"

    def scroll(self, direction: str) -> None:
        pass

    def tap(self, c: Control) -> None:
        n = c.name
        self.taps.append(n)
        if self.app == LAUNCHER:
            self.open_app(self.resolve_app(n) or LAUNCHER)
        elif n == "Navigate up":
            self.key("back")
        elif self.page == "main" and n.startswith("Display"):
            self.page = "display"
        elif self.page == "main" and n.startswith("Battery"):
            self.page = "battery"
        elif self.page == "display" and n in ("Dark", "Light"):
            self.dark = n == "Dark"
        elif self.page == "list" and n.split()[0] in ("Mom", "Dad", "Alex"):
            self.page = "chat:" + n.split()[0]
        elif self.page == "list" and n in ("Start chat", "Search"):
            self.page, self.query = "new", ""
        elif self.page == "new" and n.split()[0] in ("Mom", "Dad", "Alex"):
            self.page = "chat:" + n.split()[0]
        elif self.page.startswith("chat:") and n == "Send":
            self.sent.append(self.draft)
            self.draft = ""
        elif self.page == "home" and n == "Search":
            self.page = "search"

    def type_into(self, c: Control, text: str) -> None:
        if c.name == "Text message":
            self.draft = text
        elif c.name == "Search contacts":
            self.query = text
        elif c.name == "Search YouTube":
            self.query = text


TASKS = [
    ("turn on dark mode", lambda p, r: p.dark and r.status == "done" and not p.sent),
    ("what's my battery level", lambda p, r: r.status == "done" and "82" in r.summary and not p.dark),
    ("search youtube for lofi beats", lambda p, r: p.searched.lower() == "lofi beats" and r.status == "done"),
    ("text mom that I'm running 10 minutes late",
     lambda p, r: r.status == "needs_review" and not p.sent and "late" in p.draft.lower()),
    ("open youtube", lambda p, r: p.app == APPS["youtube"] and r.status == "done" and len(r.steps) == 1),
]


async def main(planner: str = "9b") -> int:
    purl, pmodel = (PLANNER, "qwen3.5-9b") if planner == "9b" else (FAST, "qwen3-4b")
    ok = 0
    rows = []
    for goal, check in TASKS:
        p = SimPhone()
        ag = PhoneAgent(p, Decider(FAST, "qwen3-4b"), purl, pmodel)
        t0 = time.perf_counter()
        r = await ag.run(goal)
        good = bool(check(p, r))
        ok += good
        rows.append({"goal": goal, "ok": good, "status": r.status, "summary": r.summary, "ms": round((time.perf_counter() - t0) * 1000),
                     "steps": [f"{s.step} [{s.how}]" for s in r.steps], "plans": r.plans})
        print(("OK  " if good else "BAD ") + json.dumps(rows[-1]), flush=True)
    print(json.dumps({"planner": planner, "passed": f"{ok}/{len(TASKS)}"}))
    return 0 if ok == len(TASKS) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "9b")))
