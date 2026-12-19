"""One voice, every skill: `tachyhand jarvis`.

Each utterance is routed before the agent sees it:
  "show me how to…", "where is…", "how do I…"  → point at it on screen (guide.show), nothing clicked
  "draw…", "diagram…"                          → Excalidraw (canvas.diagram)
  "on my phone, …"                             → the connected Android phone (phone.agent)
  anything else                                → the agent (do it: apps, web, answers)
Camera mode ("this is Sam", "who's here") runs as `tachyhand camera`, which owns the camera.
"""
from __future__ import annotations

import re
import subprocess

from .agent import AgentResult
from .types import now_ns

SHOW = re.compile(r"^\s*(?:(?:hey|ok(?:ay)?|so)[, ]+)?(show me|where(?:'s| is| do i| can i)|how do i|how can i|point (?:at|to))\b", re.I)
PHONE = re.compile(r"^\s*(?:(?:hey|ok(?:ay)?|so)[, ]+)?(?:on|in|with|using|from) (?:my|the) "
                   r"(?:phone|android|fold|galaxy)\b[,:]?\s*", re.I)
DRAW = re.compile(r"^\s*(?:(?:hey|ok(?:ay)?|so)[, ]+)?(draw|diagram|sketch)\b", re.I)
APPS = {"keynote": "com.apple.Keynote", "numbers": "com.apple.Numbers", "pages": "com.apple.Pages",
        "safari": "com.apple.Safari", "textedit": "com.apple.TextEdit", "garageband": "com.apple.garageband10",
        "imovie": "com.apple.iMovieApp", "finder": "com.apple.finder", "notes": "com.apple.Notes",
        "music": "com.apple.Music", "calculator": "com.apple.calculator", "mail": "com.apple.mail",
        "system settings": "com.apple.systempreferences", "settings": "com.apple.systempreferences"}


def frontmost_bundle() -> str | None:
    try:
        asn = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True, timeout=1).stdout.strip()
        out = subprocess.run(["lsappinfo", "info", "-only", "bundleid", asn], capture_output=True, text=True,
                             timeout=1).stdout
        m = re.search(r'"CFBundleIdentifier"="([^"]+)"', out)
        return m.group(1) if m else None
    except Exception:
        return None


def app_in(text: str) -> str | None:
    t = text.lower()
    for name, b in APPS.items():
        if re.search(rf"\b{re.escape(name)}\b", t):
            return b
    return None


class Jarvis:
    """Wraps an Agent: same run()/say() surface, so the live voice loop (acks, stop, merges) is unchanged."""

    def __init__(self, agent, d, planner_url: str, planner_model: str):
        self.agent, self.d = agent, d
        self.url, self.model = planner_url, planner_model
        self.diagram = None
        self.phone = None              # PhoneAgent, connected on the first "on my phone, …"

    def __getattr__(self, k):          # current, speak, … come from the agent
        return getattr(self.agent, k)

    async def say(self, text: str) -> None:
        await self.agent.say(text)

    async def run(self, text: str) -> AgentResult:
        if PHONE.search(text):
            goal = PHONE.sub("", text, count=1).strip(" ,.")
            r = AgentResult(goal=goal, t_start_ns=now_ns())
            if self.phone is None:
                try:
                    import asyncio
                    from .phone.agent import PhoneAgent
                    from .phone.android import Phone
                    ph = await asyncio.to_thread(Phone)
                    self.phone = PhoneAgent(ph, self.agent.fast, self.url, self.model)
                except Exception as e:
                    r.status, r.summary, r.detail = "failed", "No phone is connected.", str(e)
                    r.t_end_ns = now_ns()
                    return r
            return await self.phone.run(goal)
        if SHOW.search(text):
            from .guide import show
            bundle = app_in(text) or frontmost_bundle()
            r = AgentResult(goal=text, app=bundle or "", t_start_ns=now_ns())
            if not bundle:
                r.status, r.summary = "failed", "Which app?"
                return r
            out = await show(self.d, bundle, text, self.url, self.model, speak=False)
            r.t_first_action_ns = r.t_end_ns = now_ns()
            r.status = "done" if out["ok"] else "failed"
            r.summary, r.detail = out["say"], str(out)
            return r
        if DRAW.search(text):
            from .canvas.diagram import GraphWriter, LiveDiagram
            r = AgentResult(goal=text, app="com.apple.Safari", t_start_ns=now_ns())
            if self.diagram is None:
                from .games.fixture import open_in
                import asyncio
                open_in("Safari", "https://excalidraw.com/")
                await asyncio.sleep(4.0)
                snap = await self.d.snapshot("com.apple.Safari", max_width=640)
                w = snap["window"]
                await self.d.point_click("com.apple.Safari", w["x"] + w["w"] * 0.85, w["y"] + w["h"] * 0.8, w,
                                         min_user_idle_s=2.0)
                self.diagram = LiveDiagram(self.d, "com.apple.Safari", GraphWriter(self.url, self.model))
            body = DRAW.sub("", text, count=1).strip(" ,.:")
            await self.diagram.hear(body or text)
            r.t_first_action_ns = r.t_end_ns = now_ns()
            r.status, r.summary = "done", "Drawn."
            return r
        return await self.agent.run(text)
