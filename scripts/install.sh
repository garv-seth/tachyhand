#!/bin/bash
# One-step setup on a Mac: native host + Python CLI + model servers.
#   scripts/install.sh            # build and install everything, start the models
#   scripts/install.sh --no-models
set -euo pipefail
cd "$(dirname "$0")/.."
command -v swift >/dev/null || { echo "need Swift (xcode-select --install)"; exit 1; }
command -v uv >/dev/null || { echo "need uv (https://docs.astral.sh/uv/)"; exit 1; }
echo "== native host"; native/macos/install-host.sh
echo "== CLI";         uv tool install --force --editable . >/dev/null && echo "tachyhand -> $(command -v tachyhand || echo ~/.local/bin/tachyhand)"
if [[ "${1:-}" != "--no-models" ]]; then
  echo "== models (own llama-server processes; never a shared daemon)"
  for m in qwen3:4b-instruct qwen3.5:9b-q4_K_M; do
    uv run tachyhand models status | grep -q "${m}.*unavailable" && { command -v ollama >/dev/null && ollama pull "$m" || echo "download $m (ollama pull $m) or set a .gguf path"; }
  done
  uv run tachyhand models up
fi
echo "== check";       uv run tachyhand doctor
cat <<MSG

Next: open System Settings > Privacy & Security and enable "Tachyhand" under Accessibility and
Screen Recording (and Microphone / Speech Recognition for voice). Then:  tachyhand do "In Calculator, 12 times 7"
MSG
