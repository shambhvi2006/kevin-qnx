#!/usr/bin/env bash
# One-time setup for docs/video/make_video.py: a separate venv (out/tts/venv) with Playwright (drives
# your installed Google Chrome; no browser download) and Kokoro-82M TTS (Apache-2.0, ~350 MB of model
# files from the kokoro-onnx GitHub release). Everything lands under out/, which git ignores.
set -euo pipefail
cd "$(dirname "$0")/../.."
REL=https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0
mkdir -p out/tts/models
[ -x out/tts/venv/bin/python ] || python3 -m venv out/tts/venv
out/tts/venv/bin/pip install -q "kokoro-onnx==0.6.1" soundfile playwright
for f in kokoro-v1.0.onnx voices-v1.0.bin; do
  [ -s "out/tts/models/$f" ] || curl -fL --progress-bar -o "out/tts/models/$f" "$REL/$f"
done
command -v ffmpeg >/dev/null || echo "note: install ffmpeg (brew install ffmpeg)"
echo "ready: out/tts/venv/bin/python docs/video/make_video.py"
