"""The original 2048 (Gabriele Cirulli, MIT) served from localhost: no ads, no welcome dialog, tiles in the DOM.
Fetched once from its public repo into Tachyhand's support folder; nothing of it ships in this package."""
from __future__ import annotations

import functools
import http.server
import subprocess
import threading
from pathlib import Path

from ..config import SUPPORT

REPO = "https://github.com/gabrielecirulli/2048.git"
DIR = SUPPORT / "fixtures" / "2048"
PORT = 8048
_server: http.server.ThreadingHTTPServer | None = None


def ensure() -> Path:
    if not (DIR / "index.html").exists():
        DIR.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "-q", "--depth", "1", REPO, str(DIR)], check=True)
    return DIR


def serve() -> str:
    """Serve the game on 127.0.0.1:8048 from a daemon thread (reuses a server already on the port)."""
    global _server
    url = f"http://127.0.0.1:{PORT}/"
    if _server:
        return url
    root = ensure()
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    handler.log_message = lambda *a, **k: None
    try:
        _server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), handler)
    except OSError:
        return url          # something already serves it (an earlier run)
    threading.Thread(target=_server.serve_forever, daemon=True).start()
    return url


def open_in(app: str = "Safari", url: str | None = None, background: bool = False) -> None:
    subprocess.run(["open", *(["-g"] if background else []), "-a", app, url or serve()], check=True)
