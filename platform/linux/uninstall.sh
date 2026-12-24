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

# These paths are shared by all checkouts. Match a complete generated line
# without sourcing the file. Older launchers embedded the paths directly.
remove_owned() {
  local file="$1" line
  shift
  [ -f "$file" ] && [ ! -L "$file" ] || return 0
  for line in "$@"; do
    # A newline would turn one ownership check into several grep patterns.
    [[ "$line" != *$'\n'* ]] || continue
    if grep -Fxq -- "$line" "$file"; then
      rm -f -- "$file"
      return
    fi
  done
}
# New launchers have byte-wise quoting. Also accept the old locale-dependent
# form for existing installations, without evaluating launcher contents.
LC_ALL=C printf -v owner 'REPO_ROOT=%q' "$REPO_ROOT"
printf -v local_owner 'REPO_ROOT=%q' "$REPO_ROOT"
utf8_owner="$(LC_ALL=C.UTF-8 printf 'REPO_ROOT=%q' "$REPO_ROOT")"
legacy="exec \"$REPO_ROOT/.venv/bin/python\" \"$REPO_ROOT/gui.py\""
remove_owned "$HOME/.local/bin/whisper-transcriber-suite" "$owner" "$local_owner" "$utf8_owner" "$legacy \"\$@\""
remove_owned "$HOME/.local/bin/whisper-transcribe" "$owner" "$local_owner" "$utf8_owner" "$legacy transcribe \"\$@\""
remove_owned "$HOME/.local/share/applications/whisper-transcriber-suite.desktop" \
  "Icon=$REPO_ROOT/assets/whisper.png"
rm -rf "$REPO_ROOT/.venv"

echo "[whisper] removed this checkout's launchers, desktop entry and virtualenv."
echo "[whisper] kept: the repo checkout + your settings, history, models, logs and Live recordings."
echo "[whisper] to wipe those too, recordings included: rm -rf ~/.config/WhisperTranscriberSuite ~/.cache/WhisperTranscriberSuite ~/.local/share/WhisperTranscriberSuite ~/.local/state/WhisperTranscriberSuite"
