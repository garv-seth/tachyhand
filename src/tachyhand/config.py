"""User-editable runtime config. The app allowlist lives in a file the user owns; the native host reads it
only at launch (via --allow), so nothing talking to the worker socket can widen it."""
from __future__ import annotations

from pathlib import Path

SUPPORT = Path.home() / "Library" / "Application Support" / "Tachyhand"
ALLOWLIST = SUPPORT / "allowlist.txt"
DEFAULT_APPS = ("com.apple.calculator", "com.apple.TextEdit", "dev.tachyhand.reactionlab")


def allowed_apps() -> frozenset[str]:
    """Defaults plus one bundle id per line of allowlist.txt ('#' starts a comment)."""
    extra: set[str] = set()
    if ALLOWLIST.exists():
        for line in ALLOWLIST.read_text().splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                extra.add(line)
    return frozenset(DEFAULT_APPS) | extra
