#!/usr/bin/env bash
# Run inside a fresh Jammy container without Python, FUSE or the checkout.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y --no-install-recommends xvfb xauth xdotool imagemagick fonts-dejavu-core \
  libgl1 libxft2 libxss1 libxext6 libxrender1 libxinerama1 libxrandr2 libxcomposite1 \
  libxcursor1 libxfixes3 libxdamage1 libxi6 libgtk-3-0 libasound2 libpulse0 ca-certificates
/suite --appimage-extract-and-run --help
xvfb-run -a bash -eu <<'GUI'
/bundle/AppRun &
pid=$!
trap 'kill "$pid" || true' EXIT
timeout 150 xdotool search --sync --onlyvisible --name "Whisper Transcriber Suite v"
sleep 5
import -window root /out/jammy.png
kill -0 "$pid"
GUI
