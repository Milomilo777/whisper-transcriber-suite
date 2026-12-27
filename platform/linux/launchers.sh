#!/usr/bin/env bash
# The two launchers and the desktop entry: written by install.sh, refreshed by update.sh,
# removed by uninstall.sh. Source this file with REPO_ROOT set.
GUI_LAUNCHER="$HOME/.local/bin/whisper-transcriber-suite"
CLI_LAUNCHER="$HOME/.local/bin/whisper-transcribe"
DESKTOP_ENTRY="$HOME/.local/share/applications/whisper-transcriber-suite.desktop"

# Put the venv + repo bin on PATH so yt-dlp / ffmpeg resolve, then run the app.
launcher_text() {
  printf '#!/usr/bin/env bash\nREPO_ROOT=%q\nVENV=%q\n' "$REPO_ROOT" "$REPO_ROOT/.venv"
  printf '%s\n' 'export PATH="$REPO_ROOT/bin:$VENV/bin:$PATH"' \
    "exec \"\$VENV/bin/python\" \"\$REPO_ROOT/gui.py\" ${1:+$1 }\"\$@\""
}

write_launcher() {
  mkdir -p "$(dirname "$1")"
  # The same byte-wise path quoting at install and uninstall, even after a locale change.
  LC_ALL=C launcher_text "${2:-}" > "$1"
  chmod +x "$1"
}
write_gui_launcher() { write_launcher "$GUI_LAUNCHER"; }
# Headless CLI launcher for servers: whisper-transcribe FILE [--language ..]
write_cli_launcher() { write_launcher "$CLI_LAUNCHER" transcribe; }

desktop_text() {
  cat <<EOF
[Desktop Entry]
Type=Application
Name=Whisper Transcriber Suite
Comment=Offline transcription + subtitle downloader
EOF
  if [ "$1" = current ]; then
    echo "Exec=\"$GUI_LAUNCHER\" %F"
    echo "MimeType=audio/mpeg;audio/x-wav;audio/flac;audio/ogg;audio/mp4;video/mp4;video/webm;video/x-matroska;video/quicktime;"
  else
    echo "Exec=\"$GUI_LAUNCHER\""
  fi
  cat <<EOF
Icon=$REPO_ROOT/assets/whisper.png
EOF
  if [ "$1" != legacy ]; then echo 'StartupWMClass=Whispertranscribersuite'; fi
  cat <<EOF
Terminal=false
Categories=AudioVideo;Audio;Utility;
EOF
}

write_desktop_entry() {
  mkdir -p "$(dirname "$DESKTOP_ENTRY")"
  desktop_text current > "$DESKTOP_ENTRY"
}

# The installer through v2.5.1 embedded absolute paths directly.
legacy_launcher_text() {
  cat <<EOF
#!/usr/bin/env bash
export PATH="$REPO_ROOT/bin:$REPO_ROOT/.venv/bin:\$PATH"
exec "$REPO_ROOT/.venv/bin/python" "$REPO_ROOT/gui.py" ${1:+$1 }"\$@"
EOF
}

utf8_launcher_text() { LC_ALL=C.UTF-8 launcher_text "$1"; }

matches_generated() {
  [ -f "$1" ] && [ ! -L "$1" ] && "$2" "$3" | cmp -s - "$1"
}

# replace_generated FILE OLD_TEMPLATE OLD_ARG NEW_TEMPLATE NEW_ARG
# Stage in the same directory so failed writes leave the original intact and
# replacing the launcher cannot truncate another name for the same inode.
replace_generated() (
  local file="$1" tmp
  if [ ! -w "$(dirname -- "$file")" ]; then
    echo "[whisper] cannot write to $(dirname -- "$file"), kept $file as it is." >&2
    exit 0
  fi
  tmp="$(mktemp -- "$file.XXXXXXXX")"
  trap 'rm -f -- "$tmp"' EXIT
  LC_ALL=C "$4" "$5" > "$tmp"
  chmod --reference="$file" "$tmp"
  # The user may have edited or replaced the file during staging.
  matches_generated "$file" "$2" "$3" || exit 0
  mv -fT -- "$tmp" "$file"
  trap - EXIT
)

# A matching owner line does not mean a launcher is safe to overwrite. Compare
# the entire file to the template for its specific path, without executing it.
refresh_launcher() {
  local file="$1" arg="${2:-}" old
  # v2.7.0 already has the current form. Earlier builds also used local quoting.
  if LC_ALL=C matches_generated "$file" launcher_text "$arg"; then return 0; fi
  for old in legacy_launcher_text launcher_text utf8_launcher_text; do
    if matches_generated "$file" "$old" "$arg"; then
      replace_generated "$file" "$old" "$arg" launcher_text "$arg"
      return
    fi
  done
}

# owned FILE: does FILE belong to this checkout? The paths above are shared by all checkouts.
# Match a complete generated line without sourcing the file.
owned() {
  local file="$1" line owner local_owner utf8_owner legacy
  [ -f "$file" ] && [ ! -L "$file" ] || return 1
  # New launchers have byte-wise quoting. Also accept the old locale-dependent form and the
  # older launchers that embedded the paths directly.
  LC_ALL=C printf -v owner 'REPO_ROOT=%q' "$REPO_ROOT"
  printf -v local_owner 'REPO_ROOT=%q' "$REPO_ROOT"
  utf8_owner="$(LC_ALL=C.UTF-8 printf 'REPO_ROOT=%q' "$REPO_ROOT")"
  legacy="exec \"$REPO_ROOT/.venv/bin/python\" \"$REPO_ROOT/gui.py\""
  for line in "$owner" "$local_owner" "$utf8_owner" "$legacy \"\$@\"" "$legacy transcribe \"\$@\"" \
              "Icon=$REPO_ROOT/assets/whisper.png"; do
    # A newline would turn one ownership check into several grep patterns.
    [[ "$line" != *$'\n'* ]] || continue
    if grep -Fxq -- "$line" "$file"; then return 0; fi
  done
  return 1
}
