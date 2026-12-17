"""Natural local voice: Kokoro-82M (Apache-2.0) through ONNX, ~8x faster than real time on Apple silicon.

Optional (`pip install 'tachyhand[voice]'` + `tachyhand setup --voice`). Falls back to the system voice when the
model files aren't there. Audio is rendered here and played by the native host, which mutes the mic meanwhile
(half duplex), so the assistant never hears itself.
"""
from __future__ import annotations

import os
import tempfile
import threading
import urllib.request
from pathlib import Path

from .config import SUPPORT

DIR = SUPPORT / "models" / "kokoro"
FILES = {
    "kokoro-v1.0.onnx": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx",
    "voices-v1.0.bin": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
}
VOICE = os.environ.get("TACHYHAND_VOICE", "af_heart")
_lock = threading.Lock()
_engine = None


def installed() -> bool:
    try:
        import kokoro_onnx  # noqa: F401
    except Exception:
        return False
    return all((DIR / f).exists() for f in FILES)


def download(progress=print) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    for name, url in FILES.items():
        p = DIR / name
        if p.exists():
            continue
        progress(f"downloading {name}…")
        tmp = p.with_suffix(".part")
        urllib.request.urlretrieve(url, tmp)
        tmp.rename(p)


def engine():
    global _engine
    with _lock:
        if _engine is None:
            from kokoro_onnx import Kokoro
            _engine = Kokoro(str(DIR / "kokoro-v1.0.onnx"), str(DIR / "voices-v1.0.bin"))
        return _engine


def render(text: str, path: str | Path, voice: str = VOICE, speed: float = 1.05) -> float:
    """Write `text` as a WAV; returns its duration in seconds."""
    import soundfile as sf
    audio, sr = engine().create(text, voice=voice, speed=speed, lang="en-us")
    sf.write(str(path), audio, sr)
    return len(audio) / sr


def render_tmp(text: str, voice: str = VOICE, speed: float = 1.05) -> str:
    fd, path = tempfile.mkstemp(prefix="tachy-say-", suffix=".wav")
    os.close(fd)
    render(text, path, voice, speed)
    return path
