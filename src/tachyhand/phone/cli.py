"""`tachyhand phone …`: connect an Android phone and drive it with the Mac's local models."""
from __future__ import annotations

import io
import json
import platform
import subprocess
import time
import urllib.request
import zipfile

from .android import ADB_DIR, SUPPORT, adb_path

TOOLS_URL = "https://dl.google.com/android/repository/platform-tools-latest-darwin.zip"   # Google's official adb

PAIR_HELP = """\
On the phone (one time):
  1. Settings > About phone > Software information: tap "Build number" 7 times (developer options on).
  2. Settings > Developer options: turn on "USB debugging" and "Wireless debugging".
Then either
  USB:   plug the phone in and tap "Allow" on the phone.
  Wi-Fi: Developer options > Wireless debugging > "Pair device with pairing code", then on the Mac:
           "{adb}" pair <ip:port shown on the phone>      (type the 6-digit code yourself)
           "{adb}" connect <ip:port shown under "IP address & Port">
         Over Tailscale, use the phone's Tailscale IP instead.
Check with: tachyhand phone devices"""


def ensure_adb() -> str:
    p = adb_path()
    if p:
        return p
    if platform.system() != "Darwin":
        raise SystemExit("install Android platform-tools (adb) and put it on PATH")
    print(f"downloading Android platform-tools (adb) from Google: {TOOLS_URL}")
    with urllib.request.urlopen(TOOLS_URL, timeout=120) as r:
        data = r.read()
    SUPPORT.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for m in z.namelist():
            if m.startswith("platform-tools/"):
                z.extract(m, SUPPORT)
    for name in ("adb", "fastboot"):
        f = ADB_DIR / name
        if f.exists():
            f.chmod(0o755)
    return str(ADB_DIR / "adb")


def devices(adb: str) -> list[tuple[str, str]]:
    out = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=15).stdout
    return [tuple(l.split("\t")[:2]) for l in out.splitlines()[1:] if "\t" in l]


async def run(args) -> int:
    from ..agent import Agent  # noqa: F401  (import check: the shared runtime is available)
    act = args.action
    if act == "setup":
        adb = ensure_adb()
        try:
            import uiautomator2  # noqa: F401
        except ImportError:
            print("also run: pip install 'tachyhand[phone]'")
        devs = devices(adb)
        print(f"adb: {adb}")
        if not devs:
            print(PAIR_HELP.format(adb=adb))
            return 1
        for serial, state in devs:
            print(f"device {serial}: {state}")
        return 0
    adb = ensure_adb()
    if act == "devices":
        devs = devices(adb)
        print(json.dumps([{"serial": s, "state": st} for s, st in devs]))
        if not devs:
            print(PAIR_HELP.format(adb=adb))
        return 0 if devs else 1

    from .android import Phone
    ph = Phone(args.serial)
    if act == "apps":
        apps = ph.apps(refresh=args.refresh)
        print(json.dumps(apps, indent=1, sort_keys=True))
        return 0
    if act == "look":
        times = []
        for _ in range(max(1, args.repeat)):
            s = ph.observe()
            times.append(round(s.ms, 1))
        print(json.dumps({"package": s.package, "observe_ms": times, "size": s.size, "keyboard": s.keyboard,
                          "controls": [{"name": c.name, "kind": c.kind, "checked": c.checked, "value": c.value}
                                       for c in s.controls],
                          "text": s.texts}, indent=1))
        return 0
    if act == "do":
        from ..cli import FAST, planner_for
        from ..models.decide import Decider
        from .agent import PhoneAgent
        goal = " ".join(args.goal)
        purl, pmodel = planner_for(args.planner, args.fast_url, args.fast_model)
        ag = PhoneAgent(ph, Decider(args.fast_url, args.fast_model), purl, pmodel, approve=args.yes)
        r = await ag.run(goal)
        print(json.dumps({"status": r.status, "summary": r.summary, "detail": r.detail, "app": r.app, **r.timing(),
                          "steps": [{"step": s.step, "target": s.target, "how": s.how,
                                     "decide_ms": round(s.ms_decide, 1), "act_ms": round(s.ms_act, 1)} for s in r.steps],
                          "plans": r.plan_texts}, indent=1))
        return 0 if r.status == "done" else 1
    raise SystemExit(f"unknown phone action {act}")


def add_parser(sub, fast_url: str) -> None:
    ph = sub.add_parser("phone", help="drive an Android phone with the Mac's local models (ADB, no root)")
    ph.add_argument("action", choices=["setup", "devices", "look", "apps", "do"])
    ph.add_argument("goal", nargs="*", help="for do: what to do, in plain English")
    ph.add_argument("--serial", help="which device (from `tachyhand phone devices`)")
    ph.add_argument("--yes", action="store_true", help="allow send/buy/delete-type steps without stopping to ask")
    ph.add_argument("--planner", choices=["auto", "4b", "9b"], default="auto")
    ph.add_argument("--fast-url", default=fast_url,
                    help="decider endpoint; any OpenAI-compatible server, on the Mac or on the phone")
    ph.add_argument("--fast-model", default="qwen3-4b")
    ph.add_argument("--repeat", type=int, default=1, help="for look: read the screen N times (timing)")
    ph.add_argument("--refresh", action="store_true", help="for apps: re-read the app list")
