#!/bin/sh
# Render the launchd template with paths from the current checkout.
# Nothing is loaded automatically; pass --load to install and start it.
set -eu

ROOT=${DUCK_TTS_HOME:-$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)}
PYTHON=${DUCK_PYTHON:-"$ROOT/.venv/bin/python"}
LOG_DIR=${DUCK_LOG_DIR:-"$ROOT/logs"}
DEVICE=${DUCK_TTS_DEVICE:-cpu}
PORT=${DUCK_TTS_PORT:-1181}
DEST=${DUCK_LAUNCH_AGENT:-"$HOME/Library/LaunchAgents/com.duck.tts.plist"}
TEMPLATE="$ROOT/com.duck.tts.plist.template"

if [ ! -x "$PYTHON" ]; then
    echo "python not executable: $PYTHON" >&2
    echo "create the venv first or set DUCK_PYTHON" >&2
    exit 1
fi
mkdir -p "$LOG_DIR" "$(dirname -- "$DEST")"

python3 - "$TEMPLATE" "$DEST" "$ROOT" "$PYTHON" "$LOG_DIR" "$DEVICE" "$PORT" <<'PY'
import sys
from pathlib import Path

template, dest, root, python, log_dir, device, port = sys.argv[1:]
text = Path(template).read_text(encoding="utf-8")
for key, value in {
    "__TTS_ROOT__": root,
    "__PYTHON__": python,
    "__LOG_DIR__": log_dir,
    "__DUCK_TTS_DEVICE__": device,
    "__DUCK_TTS_PORT__": port,
}.items():
    text = text.replace(key, value)
Path(dest).write_text(text, encoding="utf-8")
PY

echo "wrote $DEST"
if [ "${1:-}" = "--load" ]; then
    launchctl unload "$DEST" 2>/dev/null || true
    launchctl load "$DEST"
    echo "loaded com.duck.tts"
else
    echo "load it with: launchctl load $DEST"
fi
