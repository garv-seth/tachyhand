"""`tachyhand setup`: build and install the native host from the sources shipped in the package, then models.

Works the same from a git checkout and from `pip install tachyhand` / `pipx install tachyhand`.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

SUPPORT = Path.home() / "Library/Application Support/Tachyhand"


def native_sources() -> Path:
    here = Path(__file__).resolve().parent
    for cand in (here / "_native", here.parents[1] / "native/macos"):     # wheel, then git checkout
        if (cand / "Package.swift").exists():
            return cand
    raise FileNotFoundError("native sources not found in the package or checkout")


def build_host() -> int:
    if shutil.which("swift") is None:
        print("Swift is needed to build the native host: run  xcode-select --install  and try again.")
        return 1
    src = native_sources()
    dst = SUPPORT / "src"
    if src.resolve() != dst.resolve():
        dst.mkdir(parents=True, exist_ok=True)
        for item in ("Sources", "Package.swift", "install-host.sh", "install-reactionlab.sh"):
            s, d = src / item, dst / item
            if s.is_dir():
                shutil.copytree(s, d, dirs_exist_ok=True)
            else:
                shutil.copy2(s, d)
        (dst / "install-host.sh").chmod(0o755); (dst / "install-reactionlab.sh").chmod(0o755)
    print(f"building native host in {dst} (first build takes a minute)…")
    r = subprocess.run([str(dst / "install-host.sh")])
    if r.returncode == 0:
        subprocess.run(["pkill", "-f", "Tachyhand.app/Contents/MacOS/tachyhost"], capture_output=True)
    return r.returncode


def models(yes: bool) -> int:
    from .models import servers as sv
    missing = []
    for s in sv.SERVERS.values():
        try:
            sv.gguf_for(s.model)
        except Exception:
            missing.append(s.model)
    if missing:
        if shutil.which("ollama") is None:
            print("Models are fetched with Ollama (https://ollama.com). Install it, or point Tachyhand at your own "
                  "GGUF files / OpenAI-compatible servers (--fast-url).")
            return 1
        print("Tachyhand needs: " + ", ".join(missing) + " (about 2.5 GB and 6.6 GB).")
        if not yes and input("Download them now with Ollama? [y/N] ").strip().lower() != "y":
            return 1
        for m in missing:
            if subprocess.run(["ollama", "pull", m]).returncode != 0:
                return 1
    for s in sv.SERVERS.values():
        print(sv.up(s))
    return 0


def extras(voice: bool, camera: bool) -> int:
    """Optional local models: the natural voice (Kokoro-82M, ~350 MB) and face models (YuNet + SFace, ~40 MB)."""
    if voice:
        try:
            import kokoro_onnx  # noqa: F401
        except ImportError:
            print("natural voice needs:  pip install 'tachyhand[voice]'"); return 1
        from . import tts
        tts.download()
        print("voice    Kokoro-82M ready (set TACHYHAND_VOICE to pick another voice, e.g. am_michael)")
    if camera:
        try:
            import cv2  # noqa: F401
        except ImportError:
            print("camera needs:  pip install 'tachyhand[camera]'"); return 1
        from .camera import people
        people.download()
        print("camera   face models ready (names stay in", people.BOOK, ")")
    return 0


def run(yes: bool = False, with_models: bool = True, voice: bool = False, camera: bool = False) -> int:
    rc = build_host()
    if rc == 0 and with_models:
        rc = models(yes)
    if rc == 0 and (voice or camera):
        rc = extras(voice, camera)
    print("""
Next: System Settings > Privacy & Security: turn on "Tachyhand" under Accessibility and Screen & System Audio
Recording (and Microphone + Speech Recognition for voice). Then try:
  tachyhand doctor
  tachyhand do "In Calculator, what is the square root of 144"
  tachyhand listen --speak        # needs a microphone
""")
    return rc
