#!/usr/bin/env bash
# Run inside a fresh Ubuntu container without Python, FUSE or the checkout.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
source /etc/os-release
export VERSION_CODENAME
# Ubuntu renamed these packages in 24.04 (64-bit time_t).
audio=libasound2t64
gtk=libgtk-3-0t64
if [[ $VERSION_CODENAME == jammy ]]; then
    audio=libasound2
    gtk=libgtk-3-0
fi
apt-get update -qq
apt-get install -y --no-install-recommends xvfb xauth xdotool imagemagick fonts-dejavu-core \
  libgl1 libxft2 libxss1 libxext6 libxrender1 libxinerama1 libxrandr2 libxcomposite1 \
  libxcursor1 libxfixes3 libxdamage1 libxi6 "$gtk" "$audio" libpulse0 ca-certificates
export WTS_PROFILE_DIR=/tmp/wts-profile
save_logs() {
    mkdir -p "/out/$VERSION_CODENAME-logs"
    install -m644 "$WTS_PROFILE_DIR"/logs/*.log* "/out/$VERSION_CODENAME-logs/"
}
trap save_logs EXIT
/suite --appimage-extract-and-run --help
xvfb-run -a bash -eu <<'GUI'
/bundle/AppRun &
pid=$!
trap 'kill "$pid" || true' EXIT
timeout 150 xdotool search --sync --onlyvisible --name "Whisper Transcriber Suite v"
# The class that StartupWMClass in the .desktop file names.
xdotool search --onlyvisible --class '^Whispertranscribersuite$'
sleep 5
import -window root "/out/$VERSION_CODENAME.png"
kill -0 "$pid"
GUI
