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
  libxcursor1 libxfixes3 libxdamage1 libxi6 "$gtk" "$audio" libpulse0 ca-certificates \
  libstdc++6 libgcc-s1 libx11-6 libfontconfig1 libfreetype6 libexpat1 libuuid1 zlib1g
# Whatever a file of the image needs of the libraries it leaves to the desktop has to be there.
left_out=$(grep -v '^#' /host_libraries.txt | grep .)
needs=$(find /bundle/usr/bin -name '*.so*' -type f -exec env LD_LIBRARY_PATH=/bundle/usr/bin ldd {} + 2>&1 || true)
grep -q 'libportaudio.so.2:' <<< "$needs"  # the check has looked at the image
if grep 'not found' <<< "$needs" | grep -F "$left_out"; then
    echo "The libraries above are neither in the image nor on this system" >&2
    exit 1
fi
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
