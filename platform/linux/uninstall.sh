#!/usr/bin/env bash
# Whisper Transcriber Suite — Linux uninstaller. Removes the launchers, the desktop
# entry, and the virtualenv. Leaves the repo checkout and your user data
# (settings, models, history, logs, Live recordings) untouched.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
if [ ! -f "$REPO_ROOT/gui.py" ]; then
  echo "error: gui.py not found at $REPO_ROOT — run this script from inside the repo checkout." >&2
  exit 1
fi

# shellcheck source=launchers.sh
. "$SCRIPT_DIR/launchers.sh"
for file in "$GUI_LAUNCHER" "$CLI_LAUNCHER" "$DESKTOP_ENTRY"; do
  if owned "$file"; then rm -f -- "$file"; fi
done
rm -rf "$REPO_ROOT/.venv"

echo "[whisper] removed this checkout's launchers, desktop entry and virtualenv."
echo "[whisper] kept: the repo checkout + your settings, history, models, logs and Live recordings."
echo "[whisper] to wipe those too, recordings included: rm -rf ~/.config/WhisperTranscriberSuite ~/.cache/WhisperTranscriberSuite ~/.local/share/WhisperTranscriberSuite ~/.local/state/WhisperTranscriberSuite"
