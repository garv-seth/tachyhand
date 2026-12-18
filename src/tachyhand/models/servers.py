"""Start, stop and inspect Tachyhand's own model servers (llama-server, one process per role).

Tachyhand never loads models into a shared daemon (e.g. Ollama's): a second user of that daemon would evict
the other's prompt cache. Each role gets its own llama-server on its own port, from a GGUF that is either
an explicit path or resolved from an Ollama tag already on disk (no network).
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

LOGS = Path.home() / "Library/Logs/Tachyhand"
OLLAMA = Path(os.environ.get("OLLAMA_MODELS", Path.home() / ".ollama/models"))


@dataclass
class Server:
    role: str
    port: int
    model: str                 # an Ollama tag ("qwen3:4b-instruct") or a path to a .gguf
    ctx: int
    slots: int
    extra: list[str] = field(default_factory=list)
    alias: str = ""
    vision: bool = False       # load the model's image projector (mmproj) if it has one

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"


SERVERS = {
    # Executor/decider: one-token choices, ~30-60 ms. 3 slots: decider, writer, speculative.
    "fast": Server("fast", 11600, "qwen3:4b-instruct", 24576, 3, ["-ctk", "q8_0", "-ctv", "q8_0"], alias="qwen3-4b"),
    # Planner: one short plan per command, ~0.3 s; thinking off.
    "planner": Server("planner", 11601, "qwen3.5:9b-q4_K_M", 16384, 2, ["--reasoning-budget", "0"],
                      alias="qwen3.5-9b", vision=True),   # also the eyes: reads marked screenshots
}


def gguf_for(model: str) -> Path:
    """A .gguf path, or the model blob of an Ollama tag that is already downloaded."""
    p = Path(model).expanduser()
    if p.suffix == ".gguf" or p.exists():
        if not p.exists():
            raise FileNotFoundError(p)
        return p
    name, _, tag = model.partition(":")
    ns, _, short = name.rpartition("/")
    man = OLLAMA / "manifests/registry.ollama.ai" / (ns or "library") / short / (tag or "latest")
    if not man.exists():
        raise FileNotFoundError(f"{model}: not downloaded (run: ollama pull {model}, or pass a .gguf path)")
    for layer in json.loads(man.read_text())["layers"]:
        if layer["mediaType"] == "application/vnd.ollama.image.model":
            blob = OLLAMA / "blobs" / layer["digest"].replace(":", "-")
            with blob.open("rb") as f:
                magic = f.read(4)
            if magic != b"GGUF":
                raise ValueError(f"{model}: not a GGUF build (try a q4_K_M / q8_0 tag)")
            return blob
    raise ValueError(f"{model}: manifest has no model layer")


def projector_for(model: str) -> Path | None:
    """The image projector (mmproj) shipped with an Ollama tag, or <model>.mmproj.gguf next to a .gguf; else None."""
    p = Path(model).expanduser()
    if p.suffix == ".gguf":
        c = p.with_suffix(".mmproj.gguf")
        return c if c.exists() else None
    name, _, tag = model.partition(":")
    ns, _, short = name.rpartition("/")
    man = OLLAMA / "manifests/registry.ollama.ai" / (ns or "library") / short / (tag or "latest")
    try:
        for layer in json.loads(man.read_text())["layers"]:
            if layer["mediaType"] == "application/vnd.ollama.image.projector":
                blob = OLLAMA / "blobs" / layer["digest"].replace(":", "-")
                return blob if blob.exists() else None
    except Exception:
        pass
    return None


def llama_server() -> str:
    for c in (os.environ.get("TACHYHAND_LLAMA_SERVER"), shutil.which("llama-server"),
              "/Applications/Ollama.app/Contents/Resources/llama-server",
              str(Path.home() / "Applications/Ollama.app/Contents/Resources/llama-server")):
        if c and Path(c).exists():
            return c
    raise FileNotFoundError("llama-server not found: brew install llama.cpp, or set TACHYHAND_LLAMA_SERVER")


def healthy(port: int, timeout: float = 0.3) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def _pidfile(s: Server) -> Path:
    return LOGS / f"{s.role}.pid"


def pid_of(s: Server) -> int | None:
    try:
        pid = int(_pidfile(s).read_text())
        os.kill(pid, 0)
        return pid
    except Exception:
        return None


def command(s: Server) -> list[str]:
    return [llama_server(), "--model", str(gguf_for(s.model)), "--port", str(s.port), "--host", "127.0.0.1",
            "-c", str(s.ctx), "-np", str(s.slots), "-ngl", "99", "--flash-attn", "on",
            "--cache-ram", "1024",   # llama.cpp's default keeps up to 8 GB of prompt cache in RAM per server
            "--jinja", "--no-webui",
            *(["--alias", s.alias] if s.alias else []), *s.extra,
            *(["--mmproj", str(mp)] if s.vision and (mp := projector_for(s.model)) else [])]


def up(s: Server, wait_s: float = 120) -> str:
    if healthy(s.port):
        return f"{s.role:8} already serving on :{s.port}"
    LOGS.mkdir(parents=True, exist_ok=True)
    log = open(LOGS / f"{s.role}.log", "ab")
    p = subprocess.Popen(command(s), stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
    _pidfile(s).write_text(str(p.pid))
    t0 = time.time()
    while time.time() - t0 < wait_s:
        if p.poll() is not None:
            return f"{s.role:8} FAILED to start (see {LOGS / (s.role + '.log')})"
        if healthy(s.port):
            return f"{s.role:8} serving on :{s.port} (pid {p.pid}, {time.time() - t0:.1f} s)"
        time.sleep(0.25)
    return f"{s.role:8} still loading after {wait_s:.0f} s (pid {p.pid})"


def down(s: Server) -> str:
    pid = pid_of(s)
    if pid is None:
        return f"{s.role:8} not started by Tachyhand" + (" (port in use by another process)" if healthy(s.port) else "")
    os.kill(pid, signal.SIGTERM)
    _pidfile(s).unlink(missing_ok=True)
    return f"{s.role:8} stopped (pid {pid})"


def status(s: Server) -> str:
    try:
        src = str(gguf_for(s.model).name)[:20]
    except Exception as e:
        src = f"unavailable: {e}"
    return (f"{s.role:8} :{s.port}  {'up' if healthy(s.port) else 'down':4}  pid {pid_of(s) or '-':<6} "
            f"{s.model}  [{src}]")


AGENT_LABEL = "dev.tachyhand.models"
AGENT_PLIST = Path.home() / "Library/LaunchAgents" / f"{AGENT_LABEL}.plist"


def install_login_item(exe: str) -> str:
    """A LaunchAgent that runs `tachyhand models up` once at login (servers detach; nothing stays resident)."""
    LOGS.mkdir(parents=True, exist_ok=True)
    AGENT_PLIST.parent.mkdir(parents=True, exist_ok=True)
    AGENT_PLIST.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{AGENT_LABEL}</string>
  <key>ProgramArguments</key><array><string>{exe}</string><string>models</string><string>up</string></array>
  <key>RunAtLoad</key><true/>
  <key>AbandonProcessGroup</key><true/>
  <key>StandardOutPath</key><string>{LOGS / 'login.log'}</string>
  <key>StandardErrorPath</key><string>{LOGS / 'login.log'}</string>
</dict></plist>
""")
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{AGENT_LABEL}"], capture_output=True)
    r = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(AGENT_PLIST)], capture_output=True, text=True)
    return f"login item {AGENT_PLIST} " + ("loaded" if r.returncode == 0 else f"written (launchctl: {r.stderr.strip()})")


def remove_login_item() -> str:
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{AGENT_LABEL}"], capture_output=True)
    AGENT_PLIST.unlink(missing_ok=True)
    return "login item removed"
