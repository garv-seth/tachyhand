"""Deep-link rung: commands that an app's own URL scheme answers directly, with no UI steps.

Only the user's words are used to build a URL (never screen text), and only for read/navigate intents:
look up a word, open a Settings pane, go to a site the user named. Each URL is opened in the app the
command already routed to; anything else falls through to the planner.
"""
from __future__ import annotations

import re
import urllib.parse

# System Settings pane → extension id (x-apple.systempreferences:<id>), from /System/Library/ExtensionKit.
SETTINGS_PANES = {
    "about": "com.apple.SystemProfiler.AboutExtension",
    "about this mac": "com.apple.SystemProfiler.AboutExtension",
    "accessibility": "com.apple.Accessibility-Settings.extension",
    "airdrop": "com.apple.AirDrop-Handoff-Settings.extension",
    "appearance": "com.apple.Appearance-Settings.extension",
    "battery": "com.apple.Battery-Settings.extension",
    "energy": "com.apple.Battery-Settings.extension",
    "bluetooth": "com.apple.BluetoothSettings",
    "control center": "com.apple.ControlCenter-Settings.extension",
    "date & time": "com.apple.Date-Time-Settings.extension",
    "date and time": "com.apple.Date-Time-Settings.extension",
    "desktop & dock": "com.apple.Desktop-Settings.extension",
    "desktop and dock": "com.apple.Desktop-Settings.extension",
    "displays": "com.apple.Displays-Settings.extension",
    "display": "com.apple.Displays-Settings.extension",
    "focus": "com.apple.Focus-Settings.extension",
    "general": "com.apple.systempreferences.GeneralSettings",
    "keyboard": "com.apple.Keyboard-Settings.extension",
    "language & region": "com.apple.Localization-Settings.extension",
    "language and region": "com.apple.Localization-Settings.extension",
    "lock screen": "com.apple.Lock-Screen-Settings.extension",
    "login items": "com.apple.LoginItems-Settings.extension",
    "mouse": "com.apple.Mouse-Settings.extension",
    "network": "com.apple.Network-Settings.extension",
    "notifications": "com.apple.Notifications-Settings.extension",
    "printers & scanners": "com.apple.Print-Scan-Settings.extension",
    "printers and scanners": "com.apple.Print-Scan-Settings.extension",
    "privacy & security": "com.apple.settings.PrivacySecurity.extension",
    "privacy and security": "com.apple.settings.PrivacySecurity.extension",
    "privacy": "com.apple.settings.PrivacySecurity.extension",
    "screen time": "com.apple.Screen-Time-Settings.extension",
    "sharing": "com.apple.Sharing-Settings.extension",
    "siri": "com.apple.Siri-Settings.extension",
    "software update": "com.apple.Software-Update-Settings.extension",
    "sound": "com.apple.Sound-Settings.extension",
    "spotlight": "com.apple.Spotlight-Settings.extension",
    "startup disk": "com.apple.Startup-Disk-Settings.extension",
    "storage": "com.apple.settings.Storage",
    "time machine": "com.apple.Time-Machine-Settings.extension",
    "touch id": "com.apple.Touch-ID-Settings.extension",
    "trackpad": "com.apple.Trackpad-Settings.extension",
    "users & groups": "com.apple.Users-Groups-Settings.extension",
    "users and groups": "com.apple.Users-Groups-Settings.extension",
    "wallpaper": "com.apple.Wallpaper-Settings.extension",
    "wi-fi": "com.apple.wifi-settings-extension",
    "wifi": "com.apple.wifi-settings-extension",
}

_OPEN = r"(?:open|show|go to|take me to|bring up|pull up|navigate to|switch to)"
_DOMAIN = r"((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24})(/[^\s\"']*)?"


def _spoken_domain(g: str) -> str:
    return re.sub(r"\s+dot\s+", ".", g)          # "wikipedia dot org" (speech) -> "wikipedia.org"


def deeplink(goal: str, app: str) -> tuple[str, str] | None:
    """(url, description) when the command maps onto the app's URL scheme, else None."""
    g = goal.lower().strip().rstrip(".!?")
    if app == "com.apple.Dictionary":
        if re.search(r"thesaurus|synonym|antonym|wikipedia", g):
            return None                           # those need a source tab, not the default definition
        w = r"[\"“']?([a-z][a-z'-]{1,40})[\"”']?"
        for pat in (rf"(?:meaning|definition) of (?:the word )?{w}", rf"what does (?:the word )?{w} mean",
                    rf"(?:look up|define|search for|find) (?:the word )?{w}"):
            m = re.search(pat, g)
            if m and m.group(1) not in {"the", "a", "an", "word", "dictionary", "it", "this", "that"}:
                return f"dict://{urllib.parse.quote(m.group(1))}", f"Here is {m.group(1)}."
        return None
    if app == "com.apple.systempreferences":
        if re.search(r"\b(version of macos|macos version|which macos|what macos|serial number|which chip|what chip|"
                     r"how much (?:memory|ram)|model of (?:this|my) mac|mac model)\b", g):
            return "x-apple.systempreferences:com.apple.SystemProfiler.AboutExtension", "Opened About."
        if not re.search(rf"{_OPEN}|settings|pane|preferences", g) or \
                re.search(r"\b(turn|enable|disable|set|change|toggle|increase|decrease|raise|lower|mute|unmute|"
                          r"connect|disconnect|add|remove|delete|reset|allow|deny)\b", g):
            return None                           # changing a setting is not navigation: leave it to the planner
        g2 = re.sub(r"\b(system settings|settings|preferences|pane|panel|page|section)\b", " ", g)
        for name in sorted(SETTINGS_PANES, key=len, reverse=True):    # longest first: "lock screen" before "screen"
            if re.search(rf"(?<![a-z]){re.escape(name)}(?![a-z])", g2):
                return f"x-apple.systempreferences:{SETTINGS_PANES[name]}", f"Opened {name.title()} settings."
        return None
    if app == "com.apple.finder":
        m = re.search(r"\b(downloads|documents|desktop|applications|pictures|music|movies|home)\b(?:\s+folder)?", g)
        if m and re.search(rf"{_OPEN}|\bin finder\b|folder", g):
            from pathlib import Path
            p = Path.home() if m.group(1) == "home" else (Path("/Applications") if m.group(1) == "applications"
                                                          else Path.home() / m.group(1).capitalize())
            return p.as_uri(), f"Opened {m.group(1).capitalize()}."
        return None
    if app == "com.apple.Safari":
        m = re.search(rf"{_OPEN}\s+(?:the\s+)?(?:site\s+|website\s+|page\s+)?(?:https?://)?{_DOMAIN}",
                      _spoken_domain(goal.strip().rstrip(".!?")), re.I)       # original case: paths are case-sensitive
        if m and not re.search(r"\b(log ?in|sign ?in|buy|order|pay|checkout)\b", g) and \
                (has_followup(goal) or not re.search(r"\bsearch\b", g)):
            return f"https://{m.group(1).lower()}{m.group(2) or ''}", f"Opened {m.group(1).lower()}."
    return None


def has_followup(goal: str) -> bool:
    """Does the command go on after the navigation ("… and tell me the year", "…, then open X")?"""
    g = _rest(goal)
    return re.search(r"(?:\band\b|\bthen\b|,)\s*(?:then\s+)?(?:tell|say|read|what|which|how|who|when|where|find|"
                     r"search|open|click|press|show|look|scroll|go|select|choose|play|start)\b", g) is not None


def only_asks(goal: str) -> bool:
    """The part after the navigation only asks for information ("… and tell me the year he was born")."""
    m = re.search(r"(?:\band\b|\bthen\b|,)\s*(?:then\s+)?(.*)$", _rest(goal))
    return bool(m) and re.match(r"(?:tell|say|read|what|which|how|who|when|where|find out)\b", m.group(1)) is not None


def _rest(goal: str) -> str:
    """The command without a leading "In Safari," / "Using System Settings," (its comma is not a follow-up)."""
    return re.sub(r"^\s*(?:in|using|with|on)\s+[a-z][a-z ]{1,30}?,\s*", "", goal.lower())
