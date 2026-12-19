"""Android backend: the phone's accessibility tree over ADB.

The phone stays a plain phone: no root, no Play Store app. uiautomator2 pushes a small test server over ADB that
keeps running, so a screen read is one HTTP call instead of a cold `uiautomator dump` (1-2 s), and a tap is ~30 ms.
The tree has real labels (text, content-desc, resource ids), so the same one-token 4B choice used on the Mac works.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

SUPPORT = Path.home() / "Library" / "Application Support" / "Tachyhand"
ADB_DIR = SUPPORT / "platform-tools"
_BOUNDS = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")
FIELD_CLASSES = ("EditText", "AutoCompleteTextView", "SearchView$SearchAutoComplete")
MAX_CONTROLS = 50                       # one-token labels A..Z a..x


def adb_path() -> str | None:
    """adb on PATH, else the copy `tachyhand setup --phone` downloaded."""
    mine = ADB_DIR / "adb"
    return shutil.which("adb") or (str(mine) if mine.exists() else None)


def _use_our_adb() -> None:
    p = adb_path()
    if p and not os.environ.get("ADBUTILS_ADB_PATH"):
        os.environ["ADBUTILS_ADB_PATH"] = p


@dataclass(frozen=True)
class Control:
    name: str
    kind: str                           # press | field | scroll
    cls: str
    rid: str
    bounds: tuple[int, int, int, int]
    checked: bool | None = None
    focused: bool = False
    value: str = ""                     # a field's current text

    @property
    def center(self) -> tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return (x1 + x2) // 2, (y1 + y2) // 2

    def option(self) -> tuple[str, str, str]:
        """(op, role, name) for the decider's option list."""
        op = "set_value" if self.kind == "field" else "press"
        role = self.cls.rsplit(".", 1)[-1] or "View"
        return op, role, self.name + (f" (on)" if self.checked else " (off)" if self.checked is False else "")


@dataclass
class Screen:
    package: str
    controls: list[Control]
    texts: list[str]                    # visible text that is not itself a control: what the planner reads
    digest: str
    ms: float = 0.0
    size: tuple[int, int] = (0, 0)
    keyboard: bool = False

    def find(self, label: str) -> Control | None:
        """Exact name, then a unique case-insensitive or contained match. Ambiguity returns None (the 4B decides)."""
        l = label.strip().strip('"').lower()
        exact = [c for c in self.controls if c.name.lower() == l]
        if len(exact) == 1:
            return exact[0]
        pool = [c for c in self.controls if c.kind != "scroll" or l.startswith("scroll")]
        starts = [c for c in pool if l and c.name.lower().startswith(l)]
        if len(starts) == 1:
            return starts[0]
        inside = [c for c in pool if l and (l in c.name.lower() or c.name.lower() in l) and len(c.name) > 1]
        return inside[0] if len(inside) == 1 else None


def _humanize_id(rid: str) -> str:
    tail = rid.rsplit("/", 1)[-1]
    tail = re.sub(r"^(btn|button|iv|img|ic|tv|txt|et|action|menu|nav)_", "", tail)
    return re.sub(r"[_\-]+", " ", re.sub(r"([a-z])([A-Z])", r"\1 \2", tail)).strip()


def _own(n: ET.Element) -> str:
    return (n.get("content-desc") or "").strip() or (n.get("text") or "").strip()


def _texts_below(n: ET.Element, limit: int = 3) -> list[str]:
    out: list[str] = []
    for c in n.iter():
        if c is n:
            continue
        t = _own(c)
        if t and t not in out:
            out.append(t)
            if len(out) >= limit:
                break
    return out


def parse(xml: str, package: str = "", size: tuple[int, int] = (0, 0)) -> Screen:
    """uiautomator hierarchy XML -> named controls plus the screen's other text.

    A clickable container usually has no text of its own (a list row, a Compose card): it is named after the text
    inside it, the way a person would describe it. Unnamed icons fall back to their resource id ("btn_send" -> send).
    """
    root = ET.fromstring(xml)
    controls: list[Control] = []
    claimed: set[int] = set()           # elements whose text already names a control
    keyboard = False
    W, H = size

    def visible(b):
        x1, y1, x2, y2 = b
        if x2 - x1 < 4 or y2 - y1 < 4:
            return False
        return not (W and H) or (x2 > 0 and y2 > 0 and x1 < W and y1 < H)

    for n in root.iter("node"):
        pkg = n.get("package") or ""
        if pkg in ("com.google.android.inputmethod.latin", "com.samsung.android.honeyboard"):
            keyboard = True
            continue
        m = _BOUNDS.match(n.get("bounds") or "")
        if not m:
            continue
        b = tuple(int(v) for v in m.groups())
        if not visible(b) or n.get("enabled") == "false":
            continue
        cls = n.get("class") or ""
        rid = n.get("resource-id") or ""
        is_field = cls.endswith(FIELD_CLASSES)
        clickable = n.get("clickable") == "true" or n.get("long-clickable") == "true" or n.get("checkable") == "true"
        scroll = n.get("scrollable") == "true"
        if not (is_field or clickable or scroll):
            continue
        own = _own(n)
        if scroll and not clickable and not is_field:
            # A scrollable list is named for itself, never for the rows inside it (they are their own controls).
            controls.append(Control(name=f"scroll {own or _humanize_id(rid) or 'list'}"[:60], kind="scroll", cls=cls,
                                    rid=rid, bounds=b))
            continue
        if is_field:
            hint = (n.get("hint") or "").strip()
            value = (n.get("text") or "").strip()
            name = (n.get("content-desc") or "").strip() or hint or _humanize_id(rid) or value or "text field"
            if value == hint:
                value = ""
        else:
            inner = [] if own else _texts_below(n)
            name = own or " ".join(inner) or _humanize_id(rid)
            value = ""
            if not name:
                continue
            for c in n.iter():
                claimed.add(id(c))
        kind = "field" if is_field else "press"
        checked = None if n.get("checkable") != "true" else n.get("checked") == "true"
        controls.append(Control(name=re.sub(r"\s+", " ", name)[:80], kind=kind, cls=cls, rid=rid, bounds=b,
                                checked=checked, focused=n.get("focused") == "true", value=value))

    # Reading order (top to bottom, then left to right); duplicate names get a position so each label is unique.
    controls.sort(key=lambda c: (c.bounds[1] // 24, c.bounds[0]))
    seen: dict[str, int] = {}
    named: list[Control] = []
    for c in controls:
        k = c.name.lower()
        seen[k] = seen.get(k, 0) + 1
        named.append(c if seen[k] == 1 else Control(**{**c.__dict__, "name": f"{c.name} ({seen[k]})"}))
    texts = []
    for n in root.iter("node"):
        t = _own(n)
        if t and id(n) not in claimed and t not in texts and (n.get("package") or "") != "com.android.systemui":
            texts.append(t[:160])
    digest = hashlib.sha1(json.dumps([[c.name, c.bounds, c.checked, c.value] for c in named] + texts).encode()).hexdigest()
    return Screen(package=package, controls=named, texts=texts[:40], digest=digest, size=size, keyboard=keyboard)


class Phone:
    """One connected Android device."""

    def __init__(self, serial: str | None = None):
        _use_our_adb()
        try:
            import uiautomator2 as u2
        except ImportError as e:
            raise RuntimeError("phone support needs: pip install 'tachyhand[phone]'") from e
        self.d = u2.connect(serial)
        self.serial = self.d.serial
        self._apps: dict[str, str] | None = None   # label (lowercase) -> package

    # -- reading -------------------------------------------------------------------------------------------
    def observe(self) -> Screen:
        t0 = time.perf_counter()
        xml = self.d.dump_hierarchy(compressed=False)
        try:
            pkg = self.d.app_current().get("package", "")
        except Exception:
            pkg = ""
        w, h = self.d.window_size()
        s = parse(xml, pkg, (w, h))
        s.ms = (time.perf_counter() - t0) * 1000
        return s

    def wait_change(self, before: str, timeout_s: float = 2.5, poll_s: float = 0.12, settle: bool = True) -> Screen:
        """Next screen whose content differs from `before`; then one more read so animations land."""
        end = time.monotonic() + timeout_s
        s = self.observe()
        while s.digest == before and time.monotonic() < end:
            time.sleep(poll_s)
            s = self.observe()
        if settle and s.digest != before:
            for _ in range(4):
                time.sleep(poll_s)
                nxt = self.observe()
                if nxt.digest == s.digest:
                    break
                s = nxt
        return s

    # -- acting --------------------------------------------------------------------------------------------
    def tap(self, c: Control) -> None:
        self.d.click(*c.center)

    def type_into(self, c: Control, text: str) -> None:
        if not c.focused:
            self.d.click(*c.center)
            time.sleep(0.15)
        self.d.send_keys(text, clear=True)

    def key(self, name: str) -> None:
        self.d.press({"return": "enter", "search": "search"}.get(name, name))

    def scroll(self, direction: str) -> None:
        # A finger moving up scrolls the content down.
        self.d.swipe_ext({"down": "up", "up": "down", "left": "right", "right": "left"}[direction], scale=0.6)

    # -- apps ----------------------------------------------------------------------------------------------
    def apps(self, refresh: bool = False) -> dict[str, str]:
        """Launchable apps by visible name. Cached per device (labels take a few seconds to read the first time)."""
        cache = SUPPORT / f"android-apps-{re.sub(r'[^A-Za-z0-9]', '_', self.serial)}.json"
        if self._apps is not None and not refresh:
            return self._apps
        if cache.exists() and not refresh:
            self._apps = json.loads(cache.read_text())
            return self._apps
        out = self.d.shell("cmd package query-activities --brief -a android.intent.action.MAIN "
                           "-c android.intent.category.LAUNCHER").output
        pkgs = sorted({l.strip().split("/")[0] for l in out.splitlines() if "/" in l})
        apps: dict[str, str] = {}
        for p in pkgs:
            try:
                label = (self.d.app_info(p) or {}).get("label") or ""
            except Exception:
                label = ""
            apps[(label or p.rsplit(".", 1)[-1]).lower()] = p
        SUPPORT.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(apps, indent=0))
        self._apps = apps
        return apps

    def resolve_app(self, name: str) -> str | None:
        n = name.lower().strip().strip('"').removeprefix("the ").removesuffix(" app").strip()
        if "." in n and " " not in n:
            return n                    # already a package name
        apps = self.apps()
        if n in apps:
            return apps[n]
        starts = [p for l, p in apps.items() if l.startswith(n)]
        if len(starts) == 1:
            return starts[0]
        inside = [p for l, p in apps.items() if n in l] or [p for p in apps.values() if n.replace(" ", "") in p]
        return inside[0] if len(inside) == 1 else (starts or inside or [None])[0]

    def open_app(self, package: str) -> None:
        self.d.app_start(package)
