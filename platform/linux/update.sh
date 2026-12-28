#!/usr/bin/env bash
# Whisper Transcriber Suite — Linux updater. Pulls the latest source (if this is a
# git checkout), refreshes the virtualenv and this checkout's launchers and desktop
# entry. The embeddable-style layout means an update needs no reinstall.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
VENV="$REPO_ROOT/.venv"
cd "$REPO_ROOT"

if [ -e .git ]; then
  echo "[whisper] updating source (git pull)…"
  git pull --ff-only
fi

if [ -x "$VENV/bin/python" ]; then
  # shellcheck disable=SC1091
  . "$VENV/bin/activate"
  python -m pip install --upgrade pip wheel >/dev/null
  python -m pip install --upgrade -r "$REPO_ROOT/requirements.txt" yt-dlp
  python "$REPO_ROOT/tools/fetch_windows_build_deps.py" --root "$REPO_ROOT" \
    --select diarization-segmentation --select diarization-embedding \
    || echo "[whisper] the speaker label models could not be downloaded; speaker labels stay off." >&2
  deactivate
  # Read after the pull, so that they get the new form.
  # shellcheck source=launchers.sh
  . "$SCRIPT_DIR/launchers.sh"
  refresh_launcher "$GUI_LAUNCHER"
  refresh_launcher "$CLI_LAUNCHER" transcribe
  if matches_generated "$DESKTOP_ENTRY" desktop_text previous; then
    replace_generated "$DESKTOP_ENTRY" desktop_text previous desktop_text current
  elif matches_generated "$DESKTOP_ENTRY" desktop_text legacy; then
    replace_generated "$DESKTOP_ENTRY" desktop_text legacy desktop_text current
  fi
  echo "[whisper] dependencies updated. Launch with: whisper-transcriber-suite"
else
  echo "[whisper] no virtualenv found — run platform/linux/install.sh first." >&2
  exit 1
fi
