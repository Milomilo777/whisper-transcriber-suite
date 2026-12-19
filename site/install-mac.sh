#!/bin/bash
# Whisper Transcriber Suite installer for macOS
#
# Run it from Terminal:
#   curl -fsSL https://whisper-transcriber-suite.com/install-mac.sh | bash
#
# It downloads the app's disk image from this project's GitHub release, copies
# the app into Applications and opens it. It does not use sudo.
#
# The app is ad-hoc signed and not notarized by Apple. A file saved by curl does
# not get the quarantine mark that a browser adds, so macOS does not stop the
# first launch. Apple has not checked the app either way.
#
# Source: https://github.com/Milomilo777/whisper-transcriber-suite

# Everything is in main, called on the last line. If this script arrives
# incomplete, nothing runs.
main() {
  VERSION="v2.6.0"
  APP="Whisper Transcriber Suite.app"
  TARGET="/Applications/$APP"
  LOCK="/Applications/.wts-install-lock"
  BACKUP=""   # Trash folder that holds the previous app
  OWNED=""    # set once this run holds the lock

  running() {
    pgrep -x "Whisper Transcriber Suite" >/dev/null ||
      pgrep -f "^$TARGET/Contents/MacOS/" >/dev/null
  }

  if running; then
    echo "Quit Whisper Transcriber Suite before updating."
    exit 1
  fi

  # Apple silicon with macOS 14 or newer gets the arm64 build. Other Macs get x64.
  ARCH="x64"
  if [ "$(uname -m)" = "arm64" ] &&
    [ "$(sw_vers -productVersion | cut -d. -f1)" -ge 14 ]; then
    ARCH="arm64"
  fi
  URL="https://github.com/Milomilo777/whisper-transcriber-suite/releases/download/$VERSION/WhisperTranscriberSuite-$VERSION-macOS-$ARCH.dmg"

  # Prepare the new copy in a temporary folder on the same disk.
  STAGE="$(mktemp -d /Applications/.wts-update.XXXXXX)" || exit 1

  # Runs on every exit: put the previous app back if the new one did not arrive,
  # then remove the lock, the disk image and the temporary folder.
  cleanup() {
    trap "" HUP INT TERM
    if [ -n "$BACKUP" ] && [ -d "$BACKUP/$APP" ] && [ ! -e "$TARGET" ] && [ ! -L "$TARGET" ]; then
      mv "$BACKUP/$APP" "$TARGET" || echo "Restore the previous app from $BACKUP"
    fi
    if [ -n "$OWNED" ]; then
      rmdir "$LOCK"
    fi
    hdiutil detach -quiet "$STAGE/disk" 2>/dev/null
    rm -f "$STAGE/wts.dmg"
    rm -rf "$STAGE/$APP"
    rmdir "$STAGE"
  }
  trap cleanup EXIT
  trap 'exit 1' HUP INT TERM

  # Download, open the disk image and copy the app out of it.
  curl -fL -o "$STAGE/wts.dmg" "$URL" || exit 1
  hdiutil attach -nobrowse -quiet -mountpoint "$STAGE/disk" "$STAGE/wts.dmg" || exit 1
  cp -R "$STAGE/disk/$APP" "$STAGE/" || exit 1
  hdiutil detach -quiet "$STAGE/disk" || exit 1

  # Only one installer may replace the app at a time.
  mkdir "$LOCK" || {
    echo "Update locked. Check for another installer before retrying."
    exit 1
  }
  OWNED=1
  if running; then
    echo "Quit Whisper Transcriber Suite before updating."
    exit 1
  fi

  # Move the previous app to the Trash, then put the new one in its place.
  if [ -e "$TARGET" ]; then
    BACKUP="$(mktemp -d "$HOME/.Trash/wts-replaced.XXXXXX")" || exit 1
    mv "$TARGET" "$BACKUP/" || exit 1
  fi
  mv "$STAGE/$APP" "$TARGET" || exit 1
  open "$TARGET"
}

main
