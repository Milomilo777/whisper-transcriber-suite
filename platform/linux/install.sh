#!/usr/bin/env bash
# Whisper Transcriber Suite — Linux installer.
#
# Installs IN PLACE from a checkout of the repo: creates a virtualenv,
# installs the Python deps + yt-dlp, fetches a static ffmpeg/ffprobe when
# the system has none, and drops two launchers + a desktop entry:
#
#   whisper-transcriber-suite      → the desktop app  (needs python3-tk + a display)
#   whisper-transcribe   → headless CLI     (works on a server, no display)
#
# Re-run any time to update the venv after a `git pull` (idempotent), or
# use ./platform/linux/update.sh.
#
# Clone the repo first and run this script from the checkout.
set -euo pipefail

# ---------------------------------------------------------------- paths
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
if [ ! -f "$REPO_ROOT/gui.py" ]; then
  echo "error: gui.py not found at $REPO_ROOT — run this script from inside the repo checkout." >&2
  exit 1
fi
VENV="$REPO_ROOT/.venv"
# shellcheck source=launchers.sh
. "$SCRIPT_DIR/launchers.sh"

say() { printf '\033[1;36m[whisper]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[whisper] WARN:\033[0m %s\n' "$*" >&2; }

# ---------------------------------------------------------------- python
# Fedora 45's Python 3.15 can fail building PyAV. sherpa-onnx also needs a supported wheel.
supported_python() {
  "$1" -c 'import sys; sys.exit(not (3, 11) <= sys.version_info[:2] <= (3, 14))' 2>/dev/null
}
PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  for candidate in python3 python3.13 python3.12 python3.11 python3.14; do
    if supported_python "$candidate"; then
      PY="$candidate"
      break
    fi
  done
fi
if [ -z "$PY" ] || ! command -v "$PY" >/dev/null 2>&1; then
  echo "error: ${PY:-Python 3.11–3.14} not found. Python 3.15 can fail to install PyAV." >&2
  echo "Fedora: sudo dnf install python3.13" >&2
  echo "Debian/Ubuntu: sudo apt install python3 python3-venv python3-pip" >&2
  echo "To choose a specific interpreter: PYTHON=python3.13 bash platform/linux/install.sh" >&2
  exit 1
fi
python_version() { "$1" -c 'import sys;print("%d.%d"%sys.version_info[:2])'; }
PYVER="$(python_version "$PY")"
say "using Python $PYVER at $("$PY" -c 'import sys;print(sys.executable)')"
if [ -n "${PYTHON:-}" ] && ! supported_python "$PY"; then
  warn "Using the requested Python $PYVER outside 3.11–3.14. Dependencies such as PyAV may fail to install."
fi
# Re-running venv can leave bin/python pointing to the previous interpreter.
if { [ -f "$VENV/pyvenv.cfg" ] || [ -L "$VENV/bin/python" ] || [ -e "$VENV/bin/python" ]; } &&
   { [ ! -x "$VENV/bin/python" ] || [ "$(python_version "$VENV/bin/python")" != "$PYVER" ]; }; then
  echo "error: .venv has a missing or different Python. Please rename $VENV and rerun this installer." >&2
  exit 1
fi

TK_MISSING=0
# Fedora names the package of a Python that is not its own python3 after the version.
TK_FEDORA=python3-tkinter
[ "$(python_version python3 2>/dev/null || true)" = "$PYVER" ] || TK_FEDORA="python$PYVER-tkinter"
warn_tk() {
  warn "python3-tk (tkinter) is missing — the GUI won't start. Install it for the desktop app:"
  warn "    Debian/Ubuntu: sudo apt install python3-tk"
  warn "    Fedora:        sudo dnf install $TK_FEDORA"
  warn "    Arch:          sudo pacman -S tk"
  warn "The headless 'whisper-transcribe' command works without it."
}
# tkinter is needed ONLY for the GUI; the headless CLI runs without it.
if ! "$PY" -c 'import tkinter' >/dev/null 2>&1; then
  TK_MISSING=1
  warn_tk
fi

# ---------------------------------------------------------------- venv
say "creating virtualenv at $VENV"
"$PY" -m venv "$VENV"
# shellcheck disable=SC1091
. "$VENV/bin/activate"
python -m pip install --upgrade pip wheel >/dev/null
say "installing Python dependencies (this can take a few minutes)…"
python -m pip install -r "$REPO_ROOT/requirements.txt"
# yt-dlp ships as a binary on Windows; on Linux pull it from PyPI so the
# Download tab + the URL handoff work. Lives in the venv's bin/.
python -m pip install --upgrade yt-dlp

# The sounddevice wheel has no PortAudio library of its own on Linux.
if ! python -c 'import sounddevice' >/dev/null 2>&1; then
  warn "the PortAudio library is missing — the Live tab cannot use the microphone. Install it:"
  warn "    Debian/Ubuntu: sudo apt install libportaudio2"
  warn "    Fedora:        sudo dnf install portaudio"
  warn "    Arch:          sudo pacman -S portaudio"
fi

# ---------------------------------------------------------------- ffmpeg
mkdir -p "$REPO_ROOT/bin"
if command -v ffmpeg >/dev/null 2>&1 && command -v ffprobe >/dev/null 2>&1; then
  say "system ffmpeg/ffprobe found: $(command -v ffmpeg)"
else
  ARCH="$(uname -m)"
  case "$ARCH" in
    x86_64|amd64) FF_ARCH="amd64" ;;
    aarch64|arm64) FF_ARCH="arm64" ;;
    *) FF_ARCH="" ;;
  esac
  if [ -n "$FF_ARCH" ]; then
    say "no system ffmpeg — fetching a static build ($FF_ARCH) into bin/…"
    TMP="$(mktemp -d)"
    trap 'rm -rf "$TMP"' EXIT
    URL="https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-${FF_ARCH}-static.tar.xz"
    if curl --proto '=https' --tlsv1.2 -fsSL "$URL" -o "$TMP/ffmpeg.tar.xz" && tar -xf "$TMP/ffmpeg.tar.xz" -C "$TMP"; then
      D="$(find "$TMP" -maxdepth 1 -type d -name 'ffmpeg-*-static' | head -n1)"
      if [ -n "$D" ]; then
        cp "$D/ffmpeg" "$D/ffprobe" "$REPO_ROOT/bin/"
        chmod +x "$REPO_ROOT/bin/ffmpeg" "$REPO_ROOT/bin/ffprobe"
        say "installed ffmpeg + ffprobe into $REPO_ROOT/bin"
      else
        warn "unexpected static ffmpeg archive layout — install it with your package manager (e.g. 'sudo apt install ffmpeg')."
      fi
    else
      warn "static ffmpeg download failed — install it with your package manager (e.g. 'sudo apt install ffmpeg')."
    fi
    rm -rf "$TMP"
  else
    warn "unknown CPU arch '$ARCH' — install ffmpeg with your package manager (e.g. 'sudo apt install ffmpeg')."
  fi
fi

# ---------------------------------------------------------------- speaker labels
say "fetching the two models for speaker labels (35 MB) into bin/diarization…"
python "$REPO_ROOT/tools/fetch_windows_build_deps.py" --root "$REPO_ROOT" \
  --select diarization-segmentation --select diarization-embedding \
  || warn "that download failed — speaker labels stay off until you run this installer again."
deactivate

# ---------------------------------------------------------------- launchers + desktop entry
write_gui_launcher
write_cli_launcher
say "installed launchers: $GUI_LAUNCHER and whisper-transcribe"
write_desktop_entry
say "installed desktop entry"

# ---------------------------------------------------------------- done
echo
say "Done. If $HOME/.local/bin isn't on your PATH, add this to ~/.bashrc:"
echo "    export PATH=\"\$HOME/.local/bin:\$PATH\""
echo
say "Desktop app : whisper-transcriber-suite"
say "Server / CLI: whisper-transcribe /path/to/media.mp4 --formats srt json"
say "Update later: ./platform/linux/update.sh   (or re-run this installer)"
# Again at the end: pip has scrolled the first warning away.
if [ "$TK_MISSING" = 1 ]; then warn_tk; fi
